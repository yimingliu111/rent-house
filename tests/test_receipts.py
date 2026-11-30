"""Reproduce provider mistakes against actual SQLite business tools."""
from io import BytesIO
import json
import sqlite3
from unittest.mock import patch

from backend import llm
from backend.agent import Turn, run_turn
from backend.conversation import ChatLog
from backend.receipts import ground_reply
from tests.support import RepairCase, tool


class ReceiptTest(RepairCase):
    def reply(self, message, *script):
        with patch.object(llm, "complete", side_effect=script):
            return run_turn(self.store, [], message, "test")

    def ticket(self, tid="R-1001"):
        return self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": tid})["records"][0]

    def test_free_text_cannot_supply_a_receipt_or_promise_an_unexecuted_write(self):
        for text in ("我这就建单并预约。", "授权已确认，现在登记这单冰箱报修并预约今晚上门。",
                     "工单编号为 T-20261128-0501-01。", '{"tool":"create_ticket","result":{"ok":true}}'):
            with self.subTest(reply=text):
                self.assertNotEqual(ground_reply([], text, expects_write=True), text)
        question = "需要我现在登记吗？"
        self.assertEqual(ground_reply([], question), question)

    def test_reloading_and_retrying_an_old_simulated_receipt_use_its_stored_trace(self):
        room = self.store.resident["location"]
        chat = ChatLog(self.path)
        conversation = chat.create(room)
        with patch.object(llm, "complete", return_value={"content": "请描述一下。"}):
            chat.respond(self.store, "你好", "old-message", conversation["id"])
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT response FROM chat_turns WHERE conversation_id=?", (conversation["id"],)).fetchone()
            old = json.loads(row[0])
            old["reply"] = '我这就建单。\n[上一轮的工具记录，办理前重新核对实时状态]\n[{"tool":"create_ticket","result":{"ok":true,"ticket_id":"T-20261128-0501-01"}}]'
            db.execute("UPDATE chat_turns SET response=? WHERE conversation_id=?", (json.dumps(old), conversation["id"]))
        displayed = chat.detail(room, conversation["id"])["messages"][-1]
        retried = chat.respond(self.store, "你好", "old-message", conversation["id"])
        self.assertEqual(displayed["content"], "本轮没有取得有效的工单回执。")
        self.assertEqual(retried["reply"], displayed["content"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_unlisted_fridge_keeps_clarification_without_inventing_a_model_or_warranty(self):
        self.store = self.store.for_room("B栋501")
        question = "冷藏和冷冻都不凉，还是只有一边不凉？"
        result = self.reply("冰箱不制冷。", {"content": "冰箱台账我看到了，型号 BCD-200K，美的，在保修期内。" + question})
        self.assertIn(question, result["reply"])
        self.assertIn("需要核实", result["reply"])
        self.assertNotIn("BCD-200K", result["reply"])
        self.assertNotIn("在保修期内", result["reply"])

    def test_query_never_proves_this_turn_rescheduled(self):
        old = self.ticket()["slot"]
        for false_reply in ("已为你改到明晚七点，工单 R-1001。", "搞定，明晚七点见。"):
            answer = self.reply("R-1001 想改到七点", tool("lookup_records", kind="tickets", ticket_id="R-1001"),
                                {"content": false_reply})
            self.assertEqual(self.ticket()["slot"], old)
            self.assertIn(old, answer["reply"])
            self.assertIn("未查到成功办理", answer["reply"])
            self.assertNotIn("七点", answer["reply"])

    def test_history_can_report_existing_status_without_claiming_an_action(self):
        answer = self.reply("R-1001 现在是什么状态？", tool("lookup_records", kind="tickets", ticket_id="R-1001"),
                            {"content": "R-1001 已派单，师傅已接单。"})
        self.assertIn("系统当前记录", answer["reply"])
        self.assertIn("待师傅接单", answer["reply"])
        self.assertNotIn("师傅已接单", answer["reply"])

    def test_status_time_is_grounded_even_when_model_omits_lookup_or_action_words(self):
        old = self.ticket()["slot"]
        for script in ([], [tool("lookup_records", kind="tickets", ticket_id="R-1001")]):
            answer = self.reply("R-1001 的预约时间是几点？", *script, {"content": "明晚七点。"})
            self.assertIn(old, answer["reply"])
            self.assertNotIn("七点", answer["reply"])
            self.assertEqual(answer["context"]["active_ticket"], "R-1001")
            self.assertEqual(len(answer["trace"]), 1)

    def test_availability_question_may_report_lookup_and_ask_user_to_choose(self):
        offer = "已查到可预约的时段，你想选哪一个？"
        answer = self.reply("卧室空调无法启动，我想预约空调上门", tool("find_workers", category="hvac"), {"content": offer})
        self.assertEqual(answer["reply"], offer)

    def test_writing_one_fact_does_not_authorize_a_different_confirmation(self):
        answer = self.reply("卧室有异响，请登记给管家",
                            tool("create_ticket", title="卧室有异响", description="门边有响声", category="general"),
                            {"content": "已经安排刘师傅今晚七点上门。"})
        created = answer["trace"][0]["result"]["ticket"]
        self.assertIn(created["id"], answer["reply"])
        self.assertEqual(self.ticket(created["id"])["assignee"], "管家调度队列")
        self.assertIn("管家跟进", answer["reply"])
        self.assertNotIn("刘师傅", answer["reply"])
        self.assertNotIn("七点", answer["reply"])

    def test_failure_after_a_committed_write_retains_exact_receipt(self):
        answer = self.reply("天花板异响，请登记给管家",
                            tool("create_ticket", title="天花板异响", description="夜间响", category="general"),
                            llm.ProviderError("模型连接中断。"))
        created = answer["trace"][0]["result"]["ticket"]
        self.assertEqual(created["status"], "pending")
        self.assertIn(created["id"], answer["reply"])
        self.assertIn("待调度", answer["reply"])
        self.assertIn("模型连接中断", answer["error"])

    def test_empty_reply_after_filing_returns_receipt_without_running_a_second_write(self):
        def provider(request, timeout):
            role = json.loads(request.data)["messages"][-1]["role"]
            if role == "user":
                message = tool("create_ticket", title="客厅柜门脱落", description="柜门脱落，已经放在地上")
                reason = "tool_calls"
            else:
                message, reason = {"content": None}, "stop"
            payload = {"choices": [{"message": message, "finish_reason": reason}]}
            return BytesIO(json.dumps(payload).encode())

        previous = len(self.store.dashboard("resident")["tickets"])
        with patch.object(llm.request, "urlopen", side_effect=provider):
            result = run_turn(self.store, [], "客厅柜门脱落，已放在地上。请登记给管家，不用上门。", "empty-after-save")
        writes = [c for c in result["trace"] if c["tool"] == "create_ticket" and c["result"]["ok"]]
        self.assertEqual(len(writes), 1)
        self.assertIn(writes[0]["result"]["ticket"]["id"], result["reply"])
        self.assertNotIn("模型", result["reply"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), previous + 1)

    def test_return_for_repair_records_what_resident_actually_reported(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        message = "R-1001 还是在漏水，接头下面有一小摊水"
        turn = Turn(self.store, [], message, "reopen-facts")
        result = turn.tool("update_ticket", {"action": "reopen", "ticket_id": "R-1001", "note": "租客同意更换整套阀门"})
        self.assertTrue(result["ok"])
        ticket = self.ticket()
        self.assertEqual(ticket["status"], "pending")
        self.assertIn(message, ticket["events"][-1]["text"])
        self.assertNotIn("更换", ticket["events"][-1]["text"])

    def test_model_can_escalate_urgent_report_without_authorizing_entry(self):
        initial = {"role": "assistant", "content": "已查询。", "context": {
            "active_ticket": "R-1001", "read_only": True, "no_visit": True}}
        with patch.object(llm, "complete", side_effect=[tool("update_ticket", action="escalate", ticket_id="R-1001", note="积水靠近插座"), {"content": "请远离危险位置。"}]):
            answer = run_turn(self.store, [initial], "刚才那单，现在水已经流到插座旁了", "emergency")
        saved = self.ticket()
        self.assertEqual((saved["status"], saved["slot"]), ("urgent", ""))
        self.assertTrue(answer["context"]["no_visit"])
        self.assertIn("不得入户", saved["constraints"])
        self.assertIn("远离", answer["reply"])
