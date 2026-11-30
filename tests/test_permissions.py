"""Check the tool gate against tenant consent and scheduling requests."""
from backend import agent
from tests.support import DialogCase, create, lookup, roster, tomorrow, update


class MutationConsentTest(DialogCase):
    def setUp(self):
        super().setUp()
        self.slot = tomorrow()

    def test_booking_question_then_conditional_grant(self):
        start = len(self.store.dashboard("resident")["tickets"])
        inquiry = self.say("卧室空调无法启动，明天下午两点能来修吗？", roster("hvac"), self.slot + " 可以预约，是否需要登记？")
        self.assertIn(self.slot, inquiry["reply"])
        self.assertEqual(start, len(self.store.dashboard("resident")["tickets"]))
        booked = self.say("如果有就约", roster("hvac"), create("空调报修", "hvac", worker_id="W02", slot=self.slot))
        ticket = booked["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["slot"], ticket["status"]), (self.slot, "assigned"))

    def test_reschedule_inquiry_and_selected_followup(self):
        before = self.store.execute("lookup_records", {"kind":"tickets", "ticket_id":"R-1001"})["records"][0]
        self.say("R-1001 能改到明晚七点吗？", roster("plumbing"), tomorrow(19) + " 有空。")
        actual = self.store.execute("lookup_records", {"kind":"tickets", "ticket_id":"R-1001"})["records"][0]
        self.assertEqual(before["slot"], actual["slot"])
        after = self.say("有空就改到这个时间", roster("plumbing"), update("reschedule", "R-1001", worker_id="W01", slot=tomorrow(19)))["trace"][-1]["result"]["ticket"]
        self.assertEqual(after["id"], before["id"])
        self.assertTrue(after["slot"].endswith("19:00"))

    def test_explicit_danger_after_read_only_escalates_without_visit(self):
        self.say("请先查一下 R-1001 的进度，不要上门", lookup("tickets", ticket_id="R-1001"), "当前状态。")
        result = self.say("刚才那单现在水已经流到插座旁了", update("escalate", "R-1001", note="积水流到插座旁"))
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["id"], ticket["status"], ticket["worker_id"], ticket["slot"]),
                         ("R-1001", "urgent", "", ""))
        self.assertTrue(result["context"]["no_visit"])
        self.assertTrue(result["context"]["read_only"])

    def test_model_cannot_grant_itself_visit_or_close_permissions(self):
        args = {"title":"空调报修", "description":"空调异常", "category":"hvac", "worker_id":"W02", "slot":self.slot}
        question = agent.Turn(self.store, [], "明天下午两点能来修空调吗？", "q")
        question.tool("find_workers", {"category":"hvac"})
        self.assertFalse(question.tool("create_ticket", args)["ok"])
        consent = agent.Turn(self.store, [], "卧室空调无法启动，明天下午两点，请帮我预约", "yes")
        self.assertFalse(consent.tool("create_ticket", args)["ok"])  # Must check the current roster.
        consent.tool("find_workers", {"category":"hvac"})
        self.assertFalse(consent.tool("create_ticket", {**args, "slot":self.slot.replace("14:00","09:00")})["ok"])
        self.assertTrue(consent.tool("create_ticket", args)["ok"])
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        uncertain = agent.Turn(self.store, [], "R-1001 已经修好了吗？", "closed")
        self.assertFalse(uncertain.tool("update_ticket", {"ticket_id":"R-1001","action":"close","confirmed":True})["ok"])

    def test_only_internal_urgent_action_allowed_with_read_only_permission(self):
        self.say("先查一下本栋热水故障，别安排上门")
        later = agent.Turn(self.store, self.history, "门口的插座正在冒烟", "urgent")
        args = {"title":"插座冒烟", "description":"租客报告烟雾", "urgent": True, "category":"electrical"}
        self.assertFalse(later.tool("create_ticket", {**args, "worker_id":"W01", "slot":self.slot})["ok"])
        self.assertFalse(later.tool("create_ticket", {**args, "urgent":False})["ok"])
        ticket = later.tool("create_ticket", args)["ticket"]
        self.assertEqual((ticket["status"], ticket["worker_id"]), ("urgent", ""))

    def test_audit_phrase_targets_selected_review_even_after_another_ticket(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        other = self.say("卧室有异响，请登记给管家", create("卧室异响"))["trace"][-1]["result"]["ticket"]
        self.assertNotEqual(other["id"], "R-1001")
        reopened = self.say("仍然渗水，师傅需要再来", lookup("tickets"), update("reopen", "R-1001"))["trace"][-1]["result"]["ticket"]
        self.assertEqual((reopened["id"], reopened["status"]), ("R-1001", "pending"))
        self.assertIn("渗水", reopened["events"][-1]["text"])

    def test_reopen_uses_named_id_instead_of_stale_active_id(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        other = self.say("卧室异响，请登记给管家", create("卧室异响"))["trace"][-1]["result"]["ticket"]
        turn = agent.Turn(self.store, self.history, "R-1001 仍然渗水，师傅需要再来", "named")
        wrong = turn.tool("update_ticket", {"ticket_id": other["id"], "action":"reopen", "note":turn.message})
        self.assertEqual(wrong["code"], "permission_required")
        reply = self.say("R-1001 仍然渗水，师傅需要再来", update("reopen", "R-1001"))
        self.assertEqual(reply["trace"][-1]["result"]["ticket"]["id"], "R-1001")

    def test_conditional_recovery_and_hypothetical_smoke_do_not_mutate(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        for text in ("如果已经修好就不用上门了", "R-1001 还在冒烟吗？", "万一冒烟了怎么办？"):
            result = self.say(text)
            self.assertTrue(all(c["tool"] in agent.READ_TOOLS for c in result["trace"]))
        self.assertEqual(self.store.execute("lookup_records", {"kind":"tickets","ticket_id":"R-1001"})["records"][0]["status"], "review")
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_unresolved_statement_reopens_but_question_does_not(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        for text in ("R-1001 还没修好吗？", "R-1001 不是没修好，先别关单"):
            result = self.say(text)
            self.assertTrue(all(c["tool"] in agent.READ_TOOLS for c in result["trace"]))
            self.assertNotIn("09:00", result["reply"])
        result = self.say("R-1001 还没修好，接头还是在渗水", update("reopen", "R-1001"))
        call = result["trace"][-1]
        self.assertEqual(call["args"]["action"], "reopen")
        self.assertEqual(call["result"]["ticket"]["status"], "pending")
        self.assertIn("接头还是在渗水", call["result"]["ticket"]["events"][-1]["text"])

    def test_no_danger_cannot_cancel_a_booking_by_model_escalation(self):
        before = self.store.execute("lookup_records", {"kind":"tickets","ticket_id":"R-1001"})["records"][0]
        for message in ("补充 R-1001：我明天下午两点在家。", "如果以后冒烟怎么办？"):
            turn = agent.Turn(self.store, [], message, "ordinary")
            for name, args in (
                ("update_ticket", {"ticket_id":"R-1001", "action":"escalate", "note":"臆测险情"}),
                ("create_ticket", {"title":"误报", "description":"没有观察到险情", "urgent":True}),
            ):
                self.assertEqual(turn.tool(name,args)["code"], "permission_required")
        after = self.store.execute("lookup_records", {"kind":"tickets","ticket_id":"R-1001"})["records"][0]
        self.assertEqual(after, before)
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_model_cannot_book_from_chitchat_or_descriptions_of_the_service(self):
        args = {"title":"待处理", "description":"未经用户要求"}
        for message in ("你好，辛苦了。", "知道了", "报修服务挺好的，谢谢", "好的", "我不想报修"):
            turn = agent.Turn(self.store, [], message, message)
            self.assertFalse(turn.tool("create_ticket",args)["ok"], message)
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)

    def test_affirmative_filing_after_request_for_consent(self):
        self.assertIn("登记", self.say("卧室夜间有不明响声", "需要帮你登记吗？")["reply"])
        accepted = self.say("好的", create("卧室夜间有不明响声"))
        self.assertEqual(accepted["trace"][-1]["result"]["ticket"]["status"], "pending")
        self.assertEqual(self.say("辛苦了")["trace"], [])

    def test_new_case_and_same_case_with_additional_information_have_separate_permissions(self):
        first = self.say("卧室空调开机后有异响，先别上门，只登记给管家。", create("卧室空调异响", "hvac"))["trace"][-1]["result"]["ticket"]
        continued = self.say("另外，刚才那张补充一下，我明晚能在群里回复。", update("append", first["id"]))
        self.assertTrue(continued["context"]["no_visit"])
        self.assertEqual(continued["trace"][-1]["result"]["ticket"]["id"], first["id"])
        second = self.say("厨房水管滴水，水没有靠近插座，请给我约明晚七点的水工。", roster("plumbing"), create("厨房水管滴水", "plumbing", worker_id="W01", slot=tomorrow(19)))["trace"][-1]["result"]["ticket"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["status"], "assigned")
        old = agent.Turn(self.store,self.history,first["id"] + " 再查一下进度","back")
        self.assertTrue(old.context["no_visit"])

    def test_named_tool_receives_string_id_and_normalizes_fullwidth(self):
        turn = agent.Turn(self.store, [], "R－1001，补充一下：我下午在家。", "id")
        args = {"action":"append", "note":"下午在家"}
        self.assertEqual(turn.tool("update_ticket", {**args, "ticket_id": 1001})["code"],"permission_required")
        self.assertEqual(turn.tool("update_ticket", {**args, "ticket_id":"R－1002"})["code"],"permission_required")
        self.assertTrue(turn.tool("update_ticket", {**args,"ticket_id":"R－1001"})["ok"])

    def _prepare_two_tickets(self, for_review):
        other = self.store.execute("create_ticket", {"title":"客厅异响", "description":"固定的异响"})["ticket"]
        if for_review:
            self.store.action("worker","R-1001","accept")
            self.store.action("worker","R-1001","complete")
            self.store.action("manager",other["id"],"take")
            self.store.action("manager",other["id"],"complete")
        return other["id"]

    def test_ambiguous_originals_do_not_delay_a_room_emergency(self):
        other = self._prepare_two_tickets(False)
        result = self.say("刚才那单，插座冒烟了")
        alert = result["trace"][-1]["result"]["ticket"]
        self.assertEqual(alert["status"], "urgent")
        self.assertNotIn(alert["id"], ("R-1001", other))
        self.assertIn(other, alert["constraints"])
        dashboard = self.store.dashboard("manager")
        originals = [t for t in dashboard["tickets"] if t["id"] in ("R-1001", other)]
        self.assertTrue(all(t["priority"] != "urgent" for t in originals))
        room = next(r for r in dashboard["room_statuses"] if r["room"] == self.store.resident["location"])
        self.assertEqual(room["status"], "urgent")

    def test_bare_id_completes_ambiguous_reopen(self):
        other = self._prepare_two_tickets(True)
        self.say("刚才那单，还是没修好", lookup("tickets"), f"请问是哪张工单，R-1001 或 {other}？")
        result = self.say(other, update("reopen", other, note="还是没修好"))
        self.assertEqual(result["trace"][-1]["result"]["ticket"]["status"], "pending")

    def test_confirm_only_review_from_fresh_chat_and_retry_without_another_event(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        first = self.say("我试过了，问题解决了，不用再修了。")
        ticket = first["trace"][-1]["result"]["ticket"]
        self.assertEqual((ticket["id"], ticket["status"]), ("R-1001", "closed"))
        self.assertIn("已关闭", self.say("确认已解决。")["reply"])
        repeat = self.store.execute("update_ticket", {"ticket_id": ticket["id"], "action": "close", "confirmed": True})
        self.assertEqual(repeat["ticket"]["events"], ticket["events"])
        self.assertEqual(self.store.action("resident", ticket["id"], "confirm")["ticket"]["events"], ticket["events"])

    def test_pick_one_of_two_review_tickets_then_archive_only_that_one(self):
        other = self._prepare_two_tickets(True)
        prompt = self.say("问题已经修好了。")
        self.assertTrue(all(call["tool"] in agent.READ_TOOLS for call in prompt["trace"]))
        self.assertIn(other, prompt["reply"])
        self.assertIn("R-1001", prompt["reply"])
        resumed = self.say(other)
        self.assertEqual(resumed["trace"][-1]["result"]["ticket"]["status"], "closed")
        rows = {t["id"]: t["status"] for t in self.store.dashboard("manager")["tickets"]}
        self.assertEqual((rows[other], rows["R-1001"]), ("closed", "review"))

    def test_urgent_review_accepts_resolved_hazard_but_active_work_requires_completion(self):
        self.store = self.store.for_room("B栋501")
        created = self.say("客厅插座在冒烟")["trace"][-1]["result"]["ticket"]
        self.assertIn("提交完工后", self.say("问题解决了")["reply"])
        self.store.action("manager", created["id"], "take")
        self.store.action("manager", created["id"], "complete")
        for phrase in ("插座是不是修好了？", "好像修好了。", "修好了，但先别关工单。"):
            result = self.say(phrase, update("close", created["id"], confirmed=True), "我先保留工单。")
            self.assertTrue(all(not c["result"].get("ticket") for c in result["trace"]))
        result = self.say("插座冒烟的问题已经解决了。")
        ticket = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((created["id"], ticket["id"], ticket["status"]), (created["id"], created["id"], "closed"))

    def test_an_unlisted_or_different_fixture_cannot_confirm_the_only_review(self):
        self.store.action("worker", "R-1001", "accept")
        self.store.action("worker", "R-1001", "complete")
        for text in ("电视修好了。", "马桶修好了。", "晾衣杆修好了。"):
            with self.subTest(text=text):
                self.history = []
                result = self.say(text)
                self.assertIn("请回复单号", result["reply"])
                self.assertTrue(all(call["tool"] in agent.READ_TOOLS for call in result["trace"]))
        self.assertEqual(self.say("R-1001")["trace"][-1]["result"]["ticket"]["status"], "closed")

    def test_original_conversation_can_confirm_an_unlisted_tv(self):
        self.store = self.store.for_room("B栋404")
        report = "客厅电视只有声音没有图像，型号是 ABC-1。"
        filed = self.say(report + "请登记给管家，先别上门。", create(report))
        original = filed["trace"][-1]["result"]["ticket"]["id"]
        self.store.action("manager", original, "take")
        self.store.action("manager", original, "complete")
        different = self.say("卧室电视已经修好了。")
        self.assertTrue(all(call["tool"] in agent.READ_TOOLS for call in different["trace"]))
        receipt = self.say("客厅电视可以正常用了，确认已解决。")
        closed = receipt["trace"][-1]["result"]["ticket"]
        self.assertEqual((closed["id"], closed["status"]), (original, "closed"))

    def test_user_can_choose_a_real_offer_by_date_without_extra_command_words(self):
        offered = self.say("卧室的空调遥控器不通电，帮我查一下可预约的上门时段。",
                           roster("hvac"), self.slot + " 有空，请选择。")["context"]["offered_slots"]
        denied = self.say("不要选第一个", roster("hvac"),
                          create("遥控器不通电", "hvac", worker_id="W02", slot=offered[0]))
        self.assertEqual(denied["trace"][-1]["result"]["code"], "permission_required")
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 2)
        self.say("那现在有哪些时段？", roster("hvac"), self.slot + " 有空，请选择。")
        result = self.say(offered[0], roster("hvac"), create("遥控器不通电", "hvac", worker_id="W02", slot=offered[0]))
        self.assertEqual(result["trace"][-1]["result"]["ticket"]["slot"], offered[0])

    def test_bare_number_selects_a_numbered_verified_appointment(self):
        morning, afternoon = tomorrow(9), tomorrow(14)
        offer = f"请回复序号选择上门时段：\n1. {morning}\n2. {afternoon}"
        self.say("卧室空调遥控器失灵，请帮我预约上门，先看看有哪些时段。", roster("hvac"), offer)
        before = len(self.store.dashboard("resident")["tickets"])
        result = self.say("2", roster("hvac"),
                          create("卧室空调遥控器失灵", "hvac", worker_id="W02", slot=afternoon))
        saved = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((saved["slot"], saved["worker_id"]), (afternoon, "W02"))
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), before + 1)
