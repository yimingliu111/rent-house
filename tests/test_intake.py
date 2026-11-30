"""Exercise intake through the same multi-turn interface used by the workbench."""
from unittest.mock import patch

from backend import llm
from backend.conversation import ChatLog
from tests.support import DialogCase, create, lookup, roster, scripted, tomorrow


class IntakeTests(DialogCase):
    def test_empty_reply_to_a_clear_roster_query_reads_real_availability(self):
        before = self.store.dashboard("resident")["tickets"]
        with patch.object(llm, "complete", side_effect=llm.EmptyReply("没有正文")):
            result = self.send("明天下午两点有没有水工？只查时间，先不要预约。")
        self.assertIn(tomorrow(), result["reply"])
        self.assertEqual([c["tool"] for c in result["trace"]], ["find_workers"])
        self.assertEqual(self.store.dashboard("resident")["tickets"], before)

    def test_number_after_numbered_questions_keeps_diagnosing_instead_of_offering_slots(self):
        self.history = [
            {"role": "user", "content": "【报修位置：卫生间】\n马桶堵了"},
            {"role": "assistant", "content": "请问：\n1. 现在是完全冲不下去，还是冲得慢？\n2. 有没有污水溢到地面上？",
             "context": {"case_category": "plumbing", "case_area": "卫生间", "selected_place": "卫生间"}},
        ]
        def provider(messages, tools):
            if messages[-1]["role"] == "user":
                self.assertEqual(messages[-1]["content"], "1")
                self.assertEqual([item["function"]["name"] for item in tools], ["lookup_records"])
                return roster("plumbing")  # A provider may still propose a tool it wasn't offered.
            return {"content": "我没弄明白这个数字。马桶的水是冲不下去，还是下得慢？"}

        with patch.object(llm, "complete", side_effect=provider):
            answer = self.send("1")
        self.assertRegex(answer["reply"], "冲|下水|下不去|退|溢|水位")
        self.assertNotIn("哪个时段", answer["reply"])
        self.assertFalse(any(c["tool"] == "find_workers" and c["result"].get("ok") for c in answer["trace"]))
        self.assertFalse(answer["context"].get("offered_slots"))

        with patch.object(llm, "complete", side_effect=[llm.EmptyReply("空内容"), {"content": "地上有没有溢出的污水？"}]):
            followup = self.send("完全冲不下去")
        self.assertRegex(followup["reply"], "溢|漫|地面|水位")
        self.assertNotIn("本轮尚未确认业务变更", followup["reply"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_number_after_single_question_with_labeled_answers_is_meaningful(self):
        self.history = [
            {"role": "user", "content": "卫生间的马桶堵了"},
            {"role": "assistant", "content": "目前是哪种情况？\n1. 完全冲不下去\n2. 能冲下去但很慢\n请回复对应数字。",
             "context": {"case_category": "plumbing", "case_area": "卫生间"}},
        ]
        with scripted("水有漫到地上吗？") as model:
            answer = self.send("1")
        messages, _ = model.call_args.args
        self.assertEqual(messages[-1]["content"], "1")
        self.assertIn("本轮简短回复含义：\"完全冲不下去\"", messages[0]["content"])
        self.assertRegex(answer["reply"], "溢|漫|地面|水位")
        saved = self.say("没有溢水，只登记给管家，不要上门。", create("马桶堵塞", "plumbing"))
        facts = saved["trace"][-1]["result"]["ticket"]["assessment"]["facts"]
        self.assertIn("完全冲不下去", facts)
        self.assertNotIn("能冲下去但很慢", facts)

    def test_tenant_can_continue_older_diagnosis_after_wrong_scheduling_reply(self):
        old_context = {"case_category": "plumbing", "selected_place": "卫生间", "offered_slots": []}
        self.history = [
            {"role": "user", "content": "【报修位置：卫生间】\n马桶堵了"},
            {"role": "assistant", "content": "1. 完全冲不下去，还是冲得慢？\n2. 有没有溢水？", "context": old_context},
            {"role": "user", "content": "1"},
            {"role": "assistant", "content": "排班已查到，请问想约哪个时段？", "context": old_context},
            {"role": "user", "content": "完全冲不下去"},
            {"role": "assistant", "content": "模型返回空消息。本轮尚未确认业务变更。",
             "error": "模型返回空消息。", "context": old_context},
        ]
        saved = self.say("地上没有溢水，请只登记给管家，不用上门。", create("马桶堵塞", "plumbing"))
        ticket = saved["trace"][-1]["result"]["ticket"]
        self.assertIn("完全冲不下去", ticket["assessment"]["facts"])
        self.assertIn("没有溢水", ticket["assessment"]["facts"])
        self.assertEqual((ticket["status"], ticket["slot"]), ("pending", ""))

    def test_clarification_survives_repeated_nonanswers_and_reopening_conversation(self):
        flat = self.store.for_room("B栋402")
        log = ChatLog(self.path)
        with scripted("是完全冲不下去，还是冲得慢？"):
            log.respond(flat, "【报修位置：卫生间】\n马桶堵了", "first")
        # Cross the window of raw chat history as well as the old three-round target.
        for count in range(26):
            with scripted("能说一下马桶排水时的情况吗？"):
                pending = ChatLog(self.path).respond(flat, "99", f"try-{count}")
            self.assertIn("排水", pending["reply"])
            self.assertIn("马桶堵了", "".join(pending["context"]["case_notes"]))
            self.assertFalse(pending["context"].get("offered_slots"))
        self.assertEqual(flat.dashboard("resident")["tickets"], [])
        with scripted(create("需要维修", "plumbing")):
            answer = ChatLog(self.path).respond(
                flat, "完全冲不下去，没有溢水。请登记给管家，不用预约上门。", "complete",
            )
        ticket = answer["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["status"], ticket["worker_id"], ticket["slot"]), ("pending", "", ""))
        self.assertIn("马桶堵了", ticket["assessment"]["facts"])
        self.assertIn("没有溢水", ticket["assessment"]["facts"])
        self.assertEqual(len(flat.dashboard("resident")["tickets"]), 1)

    def test_specific_non_appliance_request_can_be_filed_immediately(self):
        answer = self.say("书房推拉窗的锁扣断了，现在关不上窗。请只登记给管家，不用上门。",
                          create("书房推拉窗锁扣断了", location="B栋403 书房"))
        ticket = answer["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["location"], ticket["status"], ticket["slot"]), ("B栋403 书房", "pending", ""))
        self.assertIn(ticket["id"], answer["reply"])

    def test_filing_requires_the_model_to_call_the_tool(self):
        report = "书房推拉窗的锁扣断了，现在关不上窗。请只登记给管家，不用上门。"
        before = len(self.store.dashboard("resident")["tickets"])
        reply = "我了解了。也可以补充锁扣是在窗框上还是在把手旁边。"
        self.assertEqual(self.say(report, reply)["reply"], reply)
        with patch.object(llm, "complete", side_effect=llm.EmptyReply("没有正文")):
            answer = self.send(report)
        self.assertIn("没有确认", answer["reply"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), before)

        answer = self.say(report, "已经给你开了一张维修单。", create("推拉窗锁扣断了，无法关窗"))
        ticket = answer["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["status"], ticket["slot"]), ("pending", ""))
        self.assertIn(ticket["id"], answer["reply"])
        self.assertIn("锁扣断了", ticket["assessment"]["facts"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), before + 1)

    def test_vague_then_known_location_and_impact_saved_on_same_ticket(self):
        start = len(self.store.dashboard("resident")["tickets"])
        first = self.say("我想报修", lookup("devices"), "问题发生在哪个房间？")
        self.assertIn("哪个房间", first["reply"])
        self.assertEqual([(c["tool"], c["args"]["kind"]) for c in first["trace"]], [("lookup_records", "devices")])
        second = self.say("卧室的空调坏了", "是否影响使用？")
        self.assertIn("使用", second["reply"])
        self.assertNotIn("哪个房间", second["reply"])
        last = self.say("完全不能用，一开机就自动关掉，请登记给管家", create("一开机就自动关掉", "hvac", location="B栋403 卧室"))
        ticket = last["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["category"], "hvac")
        self.assertIn("卧室", ticket["location"])
        self.assertIn("一开机就自动关掉", ticket["description"])
        self.assertIn("卧室的空调坏了", ticket["assessment"]["facts"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), start + 1)

    def test_picked_room_and_urgent_answer_in_model_mode(self):
        q = self.say("【报修位置：卫生间】\n地上漏水了，请报修，别安排上门", "水是否靠近带电设备？")
        self.assertNotIn("哪个房间", q["reply"])
        last = self.say("有", create("卫生间积水靠近带电设备", "plumbing", urgent=True))
        ticket = last["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["status"], "urgent")
        self.assertEqual(ticket["slot"], "")
        self.assertIn("卫生间", ticket["location"])
        self.assertIn("不得入户", ticket["constraints"])

    def test_model_receives_completed_intake_and_saves_the_residents_description(self):
        def provider(messages, tools):
            if messages[-1]["role"] == "tool":
                return {"content": "已登记。"}
            if messages[-1]["content"] == "请帮我报修":
                return {"content": "哪里出了什么问题？"}
            self.assertIn("请帮我报修", [m["content"] for m in messages if m["role"] == "user"])
            self.assertIn("窗框松动", messages[-1]["content"])
            return create(messages[-1]["content"], location="B栋403 书房")
        with patch.object(llm, "complete", side_effect=provider) as model:
            self.send("请帮我报修")
            self.assertEqual(model.call_count, 1)
            result = self.send("书房窗框松动，关不上了")
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertIn("书房", ticket["location"])
        self.assertIn("书房窗框松动，关不上了", ticket["description"])

    def test_uncertain_risk_routes_to_manager_with_original_observations(self):
        self.say("厨房水管漏水，请报修", "水是否接近插座？")
        last = self.say("不在现场，我不确定", create("厨房水管漏水，租客不确定是否接近电源", "plumbing"))
        ticket = last["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["status"], ticket["worker_id"], ticket["slot"]), ("pending", "", ""))
        self.assertIn("厨房水管漏水", ticket["description"])
        self.assertIn("不确定", ticket["assessment"]["facts"])

    def test_negative_risk_answer_then_location_avoids_repeating_risk(self):
        first = self.say("家里漏水，请报修", "水是否靠近带电设备？")
        self.assertIn("带电设备", first["reply"])
        second = self.say("没有", "在哪个房间？")
        self.assertIn("哪个房间", second["reply"])
        last = self.say("阳台，登记给管家就好", create("阳台漏水，水没有靠近插座", "plumbing", location="B栋403 阳台"))
        ticket = last["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["status"], "pending")
        self.assertIn("阳台", ticket["location"])
        self.assertIn("没有靠近插座", ticket["description"])

    def test_cancel_and_query_do_not_create_a_ticket(self):
        self.say("门锁坏了，帮我报修", "能正常进出吗？")
        self.assertNotIn("intake", self.say("先不报了", "好的。")["context"])
        status = self.say("查一下 R-1001 进度", lookup("tickets", ticket_id="R-1001"), "请看工单状态。")
        self.assertTrue(all(c["tool"] == "lookup_records" for c in status["trace"]))
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_unknown_risk_without_filing_consent_can_be_handed_off_later(self):
        self.say("厨房水槽漏水了", "水靠近电器吗？")
        uncertain = self.say("不清楚", "是否登记给管家？")
        self.assertEqual(uncertain["trace"], [])
        result = self.say("好的", create("水槽漏水，风险不清楚", "plumbing"))
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["category"], ticket["status"], ticket["slot"]), ("plumbing", "pending", ""))
        self.assertIn("不清楚", ticket["description"])

    def test_actual_entrapment_during_intake_changes_priority(self):
        self.say("门锁出了问题", "是否有人被困？")
        last = self.say("我被困在屋里，出不去", create("被困在屋里", "lock", urgent=True))
        self.assertEqual(last["trace"][-1]["result"]["ticket"]["status"], "urgent")
