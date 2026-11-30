"""Exercise the same turn interface and SQLite state as the HTTP service."""
import os
from unittest.mock import patch

from backend import llm
from tests.support import DialogCase, create, lookup, roster, tomorrow, update


class AgentTests(DialogCase):
    def test_booking_and_upgrade_original(self):
        result = self.say("厨房水槽下滴水，附近没有电器，明天下午两点可以上门", roster("plumbing"), create("厨房水槽滴水", "plumbing", worker_id="W01", slot=tomorrow()))
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["status"], "assigned")
        self.assertTrue(ticket["slot"].endswith("14:00"))
        self.assertEqual(self.say("刚才那单进度如何", lookup("tickets", ticket_id=ticket["id"]), "请看工单当前进度。")["trace"][-1]["tool"], "lookup_records")
        urgent = self.say("刚刚那单现在积水已经流到插座旁", update("escalate", ticket["id"], note="积水流到插座旁"))
        updated = urgent["trace"][-1]["result"]["ticket"]
        self.assertEqual((updated["id"], updated["status"]), (ticket["id"], "urgent"))

    def test_no_visit_and_later_explicit_record(self):
        start = len(self.store.dashboard("resident")["tickets"])
        self.say("卧室墙里半夜嗡嗡响，先查查，别安排上门", lookup("tickets"), "是否需要登记给管家？")
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), start)
        result = self.say("请登记给管家，还是不要上门", create("卧室墙里半夜嗡嗡响", constraints="不安排入户"))
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["status"], "pending")
        self.assertIn("嗡嗡", ticket["description"])
        self.assertIn("不安排入户", ticket["constraints"])
        new = self.say("另外，厨房水槽滴水，附近没有电器，明晚七点可以上门", roster("plumbing"), create("水槽滴水", "plumbing", worker_id="W01", slot=tomorrow(19)))
        self.assertEqual(new["trace"][-1]["result"]["ticket"]["status"], "assigned")

    def test_plan_pick_survives_clarification_and_is_written_once(self):
        self.say("【报修位置：厨房】\n水槽在漏水", "水是否靠近插座？")
        result = self.say("附近没有电器，明天下午两点可以上门", roster("plumbing"), create("厨房水槽漏水", "plumbing", worker_id="W01", slot=tomorrow()))
        call = result["trace"][-1]
        self.assertEqual(call["args"]["location"], "B栋403 厨房")
        self.assertEqual(call["result"]["ticket"]["location"], "B栋403 厨房")
        self.assertNotIn("selected_place", result["context"])
        self.assertNotIn("报修位置", call["result"]["ticket"]["description"])

    def test_plan_public_area_and_scope_reset(self):
        self.say("【报修位置：公共区域】\n石材地面有条裂纹", "需要帮你登记吗？")
        call = self.say("请登记给管家", create("石材地面裂纹"))["trace"][-1]
        self.assertEqual(call["result"]["ticket"]["location"], "B栋 公共区域")
        query = self.say("【报修位置：卧室】\n只查一下本栋热水故障", lookup("incidents"), "本栋集中热水供应异常。")
        self.assertNotIn("selected_place", query["context"])
        self.say("【报修位置：厨房】\n有奇怪的震动声", "什么时候开始的？")
        call = self.say("另外，有一块玻璃开裂了，请登记给管家", create("玻璃开裂"))["trace"][-1]
        self.assertNotIn("location", call["args"])
        self.assertEqual(call["result"]["ticket"]["location"], "B栋403")

    def test_existing_ticket_keeps_location_on_update(self):
        tickets = self.store.execute("lookup_records", {"kind":"tickets", "ticket_id":"R-1001"})
        initial = tickets["records"][0]["location"]
        result = self.say("【报修位置：客厅】\nR-1001补充：水已经流到插座了", update("escalate", "R-1001", note="水已流到插座"))
        call = result["trace"][-1]
        self.assertEqual(call["tool"], "update_ticket")
        self.assertNotIn("location", call["args"])
        self.assertEqual(call["result"]["ticket"]["location"], initial)

    def test_model_tool_round_trip(self):
        observed = []
        def provider(messages, tools):
            observed.append(messages[-1]["role"])
            if len(observed) == 1:
                return {"role": "assistant", "tool_calls": [{"id": "call1", "type": "function",
                        "function":{"name":"lookup_records","arguments":'{"kind":"incidents"}'}}]}
            self.assertIn("P-1001", messages[-1]["content"])
            return {"role":"assistant","content":"本栋已有公共热水故障 P-1001。"}
        with patch.object(llm, "complete", provider):
            result = self.send("本栋热水有问题吗？")
        self.assertEqual(observed, ["user", "tool"])
        self.assertEqual(result["mode"], "model")

    def test_authorized_filing_uses_a_real_pending_receipt_if_model_only_claims_a_visit(self):
        with patch.object(
            llm, "complete", return_value={"role": "assistant", "content": "已经为您安排上门。"}
        ):
            result = self.send("卧室的柜门松动了，请帮我报修")
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["status"], ticket["worker_id"], ticket["slot"]), ("pending", "", ""))
        self.assertIn(ticket["id"], result["reply"])
        self.assertNotIn("已经为您安排上门", result["reply"])

    def test_no_silent_fallback_on_provider_failure(self):
        with patch.object(
            llm, "complete", side_effect=llm.ProviderError("服务暂时不可用。")
        ):
            result = self.send("卧室的柜门松动了，请报修")
        self.assertEqual(result["mode"], "model")
        self.assertIn("error", result)

    def test_no_model_configuration_cannot_create_work_orders(self):
        with patch.dict(os.environ, {"LLM_MODEL": "", "LLM_BASE_URL": "", "LLM_API_KEY": ""}):
            before = self.store.dashboard("resident")["tickets"]
            result = self.send("请登记给管家")
            self.assertEqual(result["mode"], "unconfigured")
            self.assertIn("配置", result["error"])
            self.assertEqual(result["trace"], [])
            self.assertEqual(before, self.store.dashboard("resident")["tickets"])

    def test_old_offline_context_cannot_authorize_or_bias_new_messages(self):
        self.history = [{"role": "user", "content": "旧空调报修"},
                        {"role": "assistant", "content": "先办理空调预约", "mode": "model",
                         "context": {"draft": {"category": "hvac"}, "filing_consent": True}}]
        with patch.object(llm, "complete", return_value={"content": "请问燃气灶的具体故障？"}) as model:
            response = self.send("我的燃气灶坏了")
        messages, tools = model.call_args.args
        self.assertTrue(tools)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertNotIn("filing_consent", response["context"])
        self.assertNotIn("draft", response["context"])
        self.assertIn("燃气", response["reply"])
        self.assertNotIn("空调", response["reply"])

    def test_model_can_offer_registration_without_reporting_a_write(self):
        question = "当前没有可约的燃气具维修师傅。需要我帮你登记给管家吗？"
        result = self.say("厨房燃气灶不点火，没有燃气味。可以帮我查查师傅上门的时段吗？", roster("gas"), question)
        self.assertEqual(result["reply"], question)
        self.assertEqual(result["trace"][0]["result"]["workers"], [])
        self.assertTrue(result["context"]["awaiting_filing"])

    def test_negation_and_time_constraints_across_clarification(self):
        self.say("厨房漏水，明天下午两点可以上门", "水是否接近插座？")
        result = self.say("水没流到插座，附近没有电器", roster("plumbing"), create("厨房漏水", "plumbing", worker_id="W01", slot=tomorrow()))
        self.assertEqual(result["trace"][-1]["result"]["ticket"]["status"], "assigned")
        self.assertTrue(result["trace"][-1]["result"]["ticket"]["slot"].endswith("14:00"))
