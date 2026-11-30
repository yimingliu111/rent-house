"""Verify delegated scheduling against the tenant's actual permission and live shifts."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend import agent, booking, llm, permissions
from tests.support import DialogCase, create, scripted, tomorrow, tool


class AutomaticDispatchTests(DialogCase):
    furniture = "卧室衣柜柜门开合时往下垂，两处合页松动。"

    def ticket(self, result):
        return next(call["result"]["ticket"] for call in reversed(result["trace"])
                    if call["result"].get("ticket"))

    def test_b404_short_yes_to_visit_creates_one_assigned_bedroom_ac_ticket(self):
        self.store = self.store.for_room("B栋404")
        self.say("我的空调坏了", "哪一台空调，使用时有什么现象？")
        offer = self.say("卧室的空调不制冷", "卧室空调目前还在保修期内。\n\n要登记维修师傅上门检查吗？")
        self.assertEqual(offer["context"]["awaiting_filing"], "visit")
        self.assertEqual(self.store.dashboard("resident")["tickets"], [])
        with patch.object(llm, "complete", side_effect=AssertionError("Execute the confirmed visit directly")):
            receipt = self.send("需要")
        self.assertEqual([c["tool"] for c in receipt["trace"]], ["find_workers", "create_ticket"])
        ticket, = self.store.dashboard("resident")["tickets"]
        self.assertEqual((ticket["status"], ticket["worker_id"], ticket["assessment"]["asset"]["area"]),
                         ("assigned", "W02", "卧室"))
        self.assertIn("卧室的空调不制冷", ticket["description"])
        self.assertNotIn("需要", ticket["description"])
        self.assertIn(ticket["slot"], receipt["reply"])
        self.assertEqual(ticket["id"], self.ticket(receipt)["id"])

    def test_short_yes_in_persisted_failed_conversation_can_retry_the_same_offer(self):
        self.store = self.store.for_room("B栋404")
        self.say("卧室的空调不制冷", "要登记维修师傅上门检查吗？")
        self.history[-1]["context"].pop("awaiting_filing")
        self.history.extend([
            {"role": "user", "content": "需要"},
            {"role": "assistant", "content": "本次操作未确认成功。没有可访问的对应工单。",
             "context": dict(self.history[-1]["context"]),
             "trace": [{"tool": "update_ticket", "args": {"action": "append", "ticket_id": "B404-20261128-001"},
                        "result": {"ok": False, "code": "not_found"}}]},
        ])
        receipt = self.send("需要")
        self.assertEqual(self.ticket(receipt)["status"], "assigned")
        with patch.object(llm, "complete", return_value={"content": "可以在工单里查看安排。"}):
            self.send("需要")
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 1)

    def test_confirmation_scope_and_visit_limits_survive_short_replies(self):
        self.store = self.store.for_room("B栋404")
        self.say("卧室的空调不制冷，明天下午我在家。", "需要我帮您安排师傅上门检查吗？")
        booked = self.ticket(self.send("可以，麻烦你了。"))
        self.assertEqual(booked["slot"], tomorrow(14))
        self.history = []
        self.say("卧室空调不制冷。", "需要我帮你登记给管家吗？")
        registered = self.ticket(self.say("需要", create("卧室空调不制冷", "hvac")))
        self.assertEqual((registered["status"], registered["slot"]), ("pending", ""))
        for question in ("需要安排维修人员上门吗？", "我帮您叫一位师傅过来看看，您觉得可以吗？",
                         "要不要我帮你安排师傅上门检查一下？"):
            with self.subTest(question=question):
                self.assertEqual(permissions.confirmation_offer(question), "visit")
        for question in ("需要先查询师傅上门的时间吗？", "只登记还是安排师傅上门？", "空调有异响吗？",
                         "你同意自费 80 元安排师傅上门吗？", "需要我帮你登记给管家核实是否需要上门吗？"):
            with self.subTest(question=question):
                self.assertNotEqual(permissions.confirmation_offer(question), "visit")
        for reply in ("不用了", "只登记，别上门", "1"):
            with self.subTest(reply=reply):
                self.history = []
                self.say("卧室空调不制冷。", "要不要我帮您安排师傅上门检查？")
                self.assertFalse(agent.Turn(self.store, self.history, reply, "negative").automatic_dispatch)

    def test_intake_cannot_append_to_an_unverified_ticket(self):
        turn = agent.Turn(self.store, [], "卧室空调不制冷", "new")
        for target in ("B404-20261128-001", "R-1001"):
            result = turn.tool("update_ticket", {"ticket_id": target, "action": "append"})
            self.assertEqual(result["code"], "permission_required")

    def test_structured_offer_dispatches_by_fault_across_trades_and_reply_styles(self):
        self.store = self.store.for_room("B栋404")
        for report, consent, trade, worker in (
            ("卧室空调开机制冷模式下只吹暖风", "好，明天下午两点。进门前先打电话。", "hvac", "W02"),
            ("卫生间地漏一下水就往反方向涌", "那就这么办吧。", "plumbing", "W01"),
            ("走廊顶灯拨动墙壁开关后依旧是黑的", "可以，麻烦您了", "electrical", "W01"),
            ("窗扣转下来时整块从螺丝孔滑出来", "按你说的办吧", "handyman", "W05"),
        ):
            with self.subTest(report=report):
                self.history = []
                before = len(self.store.dashboard("resident")["tickets"])
                with scripted(tool("offer_repair", scope="visit", observation=report)) as model:
                    offered = self.send(report)
                available = [s["function"]["name"] for s in model.call_args.args[1]]
                self.assertIn("offer_repair", available)
                self.assertNotIn("find_workers", available)
                self.assertEqual(offered["context"]["awaiting_filing"]["scope"], "visit")
                self.assertEqual(len(self.store.dashboard("resident")["tickets"]), before)
                with patch.object(llm, "complete", side_effect=AssertionError("No model needed after explicit consent")):
                    result = self.send(consent)
                self.assertEqual([c["tool"] for c in result["trace"]], ["find_workers", "create_ticket"])
                ticket = self.ticket(result)
                self.assertEqual((ticket["category"], ticket["worker_id"], ticket["status"]), (trade, worker, "assigned"))
                self.assertEqual(ticket["description"], report)
                if trade == "hvac":
                    self.assertEqual(ticket["slot"], tomorrow())
                    self.assertIn("先打电话", ticket["constraints"])

    def test_structured_offer_respects_unverified_equipment_and_keeps_registration_separate(self):
        self.store = self.store.for_room("B栋404")
        report = "厨房的冰箱一关门就开始抖"
        response = self.say(report, tool("offer_repair", scope="visit", observation=report),
                            tool("offer_repair", scope="file", observation=report))
        self.assertEqual(response["context"]["awaiting_filing"]["scope"], "file")
        self.assertEqual(self.store.dashboard("resident")["tickets"], [])
        result = self.send("行")
        ticket = self.ticket(result)
        self.assertEqual((ticket["status"], ticket["worker_id"], ticket["slot"]), ("pending", "", ""))
        self.assertEqual([c["tool"] for c in result["trace"]], ["create_ticket"])

    def test_structured_visit_keeps_technician_and_contact_preferences(self):
        self.store = self.store.for_room("B栋404")
        report = "卧室空调开机后一直吹热风"
        text = report + "。不要安排刘师傅。上门前请联系我。"
        self.say(text, tool("offer_repair", scope="visit", observation=report))
        ticket = self.ticket(self.send("好的"))
        self.assertEqual(ticket["status"], "pending")
        self.assertIn("师傅人选", ticket["assessment"]["dispatch"])
        self.assertIn("上门前请联系我", ticket["constraints"])

    def test_a_list_of_denied_hazards_does_not_escalate_the_repair(self):
        self.store = self.store.for_room("B栋404")
        report = "走廊顶灯打开开关后仍是黑的"
        self.say(report + "，没有异味、火花或烟。", tool("offer_repair", scope="visit", observation=report))
        ticket = self.ticket(self.send("麻烦安排吧"))
        self.assertEqual((ticket["status"], ticket["category"]), ("assigned", "electrical"))
        self.history = []
        urgent = self.ticket(self.send("客厅插座没有异味、火花从开关里迸出来了。"))
        self.assertEqual(urgent["status"], "urgent")

    def test_structured_offer_requires_actual_observations_and_respects_tenant_scheduling_choice(self):
        self.store = self.store.for_room("B栋404")
        missing = self.say("卧室空调坏了，明天下午我在家", tool("offer_repair", scope="visit", observation="明天下午我在家"),
                           "开机后是吹热风，还是没有反应？")
        self.assertNotIn("awaiting_filing", missing["context"])
        reply = self.say("开机只吹热风，等我确认时间后再安排。", tool("offer_repair", scope="visit", observation="开机只吹热风"),
                         "收到，等你确认时间。")
        self.assertNotIn("awaiting_filing", reply["context"])
        next_reply = self.say("没看到故障码", "需要我帮你安排师傅上门检查吗？")
        self.assertTrue(next_reply["context"]["choose_time"])
        result = self.say("好的", create("开机只吹热风", "hvac"), "等你选好时间再约。")
        self.assertFalse(any(c["result"].get("ticket") for c in result["trace"]))
        self.assertEqual(self.store.dashboard("resident")["tickets"], [])

    def test_qualified_handyman_gets_earliest_shift_in_authorized_window(self):
        with patch.object(llm, "complete", side_effect=AssertionError("A clear delegated visit can be booked directly")):
            result = self.send(self.furniture + "明天下午都在家，请安排最早上门。上门前请联系我。")
        ticket = self.ticket(result)
        self.assertEqual((ticket["category"], ticket["worker_id"], ticket["slot"], ticket["status"]),
                         ("handyman", "W05", tomorrow(), "assigned"))
        self.assertIn("最早可用", ticket["assessment"]["dispatch"])
        self.assertIn("上门前请联系我", ticket["constraints"])
        office = next(t for t in self.store.dashboard("manager")["tickets"] if t["id"] == ticket["id"])
        self.assertEqual((office["assignee"], office["slot"]), ("林师傅", tomorrow()))
        self.assertIn(ticket["id"], result["reply"])

    def test_tenant_can_delegate_without_naming_a_time_and_dispatch_on_original_ticket(self):
        first = self.ticket(self.say(self.furniture + "请只登记给管家，先别上门。", create(self.furniture)))
        earliest = self.store.local_roster("handyman", "")["workers"][0]["slots"][0]
        self.assertEqual((first["status"], first["slot"]), ("pending", ""))
        later = self.ticket(self.send(f"{first['id']} 现在请安排师傅上门，时间你定。"))
        self.assertEqual((later["id"], later["worker_id"], later["slot"]), (first["id"], "W05", earliest))
        self.assertNotIn("未经租客同意不得入户", later["constraints"])
        repeated = self.send("麻烦尽快派师傅来修。")
        self.assertIn(first["id"], repeated["reply"])
        self.assertEqual(len([t for t in self.store.dashboard("resident")["tickets"] if t["category"] == "handyman"]), 1)

    def test_earliest_same_trade_backup_precedes_later_primary(self):
        other = self.store.for_room("B栋401")
        blocked = other.execute("create_ticket", {
            "title": "客厅空调滴水", "description": "客厅空调正常使用，接水盘滴水",
            "category": "hvac", "worker_id": "W02", "slot": tomorrow(9)
        })
        self.assertTrue(blocked["ok"])
        result = self.send("卧室空调切到制冷半小时还吹热风。明天都在家，麻烦安排师傅上门维修。")
        ticket = self.ticket(result)
        self.assertEqual((ticket["worker_id"], ticket["slot"]), ("W04", tomorrow(9)))
        self.assertIn("同技能备班", ticket["assessment"]["dispatch"])

    def test_no_handyman_keeps_report_pending_and_respects_conditional_filing(self):
        self.store.set_duty("manager", "W05", False)
        result = self.send(self.furniture + "请尽快安排师傅上门维修。")
        ticket = self.ticket(result)
        self.assertEqual((ticket["status"], ticket["slot"], ticket["worker_id"]), ("pending", "", ""))
        self.assertIn("没有找到符合租客要求", result["reply"])
        self.history = []
        before = len(self.store.dashboard("resident")["tickets"])
        result = self.send(self.furniture + "只有明天上午能来才登记。帮我安排师傅上门，时间你定。")
        self.assertIn("没有找到符合", result["reply"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), before)

    def test_other_trade_and_negative_time_do_not_get_a_handyman(self):
        report = "厨房冷藏柜的冰箱通电后，冷藏和冷冻都不制冷。"
        unlisted = self.ticket(self.send(report + "请安排师傅上门维修。"))
        self.assertEqual((unlisted["worker_id"], unlisted["slot"]), ("", ""))
        self.history = []
        result = self.send(self.furniture + "今天不行，帮我安排师傅上门。")
        unavailable = self.ticket(result)
        self.assertEqual((unavailable["worker_id"], unavailable["slot"]), ("", ""))
        self.assertIn("今天不行", result["reply"])
        self.history = []
        self.say(self.furniture + "这会儿我不在家。", "了解，你方便时我可以帮你安排。")
        later = self.ticket(self.send("帮我请个师傅上门修。"))
        self.assertEqual((later["status"], later["slot"]), ("pending", ""))
        self.history = []
        fee = self.ticket(self.send("是我撞坏卧室衣柜柜门的，门板开裂了。请派师傅上门维修。"))
        self.assertEqual((fee["assessment"]["fee_state"], fee["worker_id"]), ("awaiting", ""))

    def test_booking_keeps_earliest_valid_candidate_when_another_room_books_first(self):
        rooms = [self.store.for_room(room) for room in ("B栋402", "B栋404")]
        args = {"title": "衣柜合页松动", "description": self.furniture, "category": "handyman"}
        plan = booking.DispatchPlan([("W05", tomorrow(9)), ("W05", tomorrow(14))], "班次已被占用。")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda room: room.execute("create_ticket", args, "visit", dispatch=plan), rooms))
        self.assertTrue(all(result["ok"] for result in results))
        self.assertEqual({r["ticket"]["slot"] for r in results}, {tomorrow(9), tomorrow(14)})
        shifted = booking.DispatchPlan([], "班次已被占用。")
        self.assertEqual(rooms[0].execute("create_ticket", args, "visit", dispatch=shifted), results[0])
