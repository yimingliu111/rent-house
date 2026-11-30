"""Regressions found by exercising the real tenant chat with the configured model."""
from tests.support import DialogCase, create, lookup, roster, scripted, tomorrow


class TenantDialogueTests(DialogCase):
    def tickets(self):
        return self.store.dashboard("resident")["tickets"]

    def test_unlisted_refrigerator_files_once_after_repeated_filing_commands(self):
        self.store = self.store.for_room("B栋501")
        self.say("我的冰箱坏了", "具体是什么情况？")
        self.say("不制冷", "冷藏和冷冻都不冷吗？")
        self.say("都不冷了你喊人来修吧", "你希望什么时候上门？")
        self.say("今晚，允许师傅上门", "已记下你提出的时间。")
        self.assertFalse(self.tickets())
        saved = self.say("允许请你上报吧")
        ticket, = self.tickets()
        self.assertEqual((ticket["category"], ticket["status"], ticket["worker_id"], ticket["slot"]),
                         ("general", "pending", "", ""))
        self.assertIn("不制冷", ticket["description"])
        self.assertIn("今晚", ticket["assessment"]["dispatch"])
        self.assertIsNone(ticket["assessment"]["asset"])
        self.assertIn(ticket["id"], saved["reply"])
        self.assertIn(ticket["id"], self.say("请你生成工单")["reply"])
        self.assertEqual(self.tickets(), [ticket])

    def test_unverified_worker_proposal_falls_back_to_dispatch_review(self):
        self.store = self.store.for_room("B栋501")
        report = "冰箱冷藏和冷冻都不凉，请报修。明晚七点允许师傅上门。"
        result = self.say(report, roster("electrical"), create("冰箱不制冷", "electrical", worker_id="W01", slot=tomorrow(19)),
                          "张师傅可以来。")
        ticket, = self.tickets()
        self.assertEqual((ticket["category"], ticket["worker_id"], ticket["slot"]), ("general", "", ""))
        self.assertIn(ticket["id"], result["reply"])
        self.assertNotIn("张师傅可以来", result["reply"])

    def test_empty_filing_command_keeps_the_conversation_open_without_a_ticket(self):
        self.store = self.store.for_room("B栋501")
        for previous in ("", "我的冰箱坏了", "今天天气不错", "我只是想问冰箱维修多少钱"):
            with self.subTest(previous=previous):
                self.history = []
                if previous:
                    self.say(previous, "你可以继续说。")
                reply = self.say("请你生成工单", create("维修"), "哪个设备或位置出了什么问题？")
                self.assertIn("哪个设备", reply["reply"])
                self.assertFalse(self.tickets())

    def test_conditional_filing_never_substitutes_an_unbooked_refrigerator_ticket(self):
        self.store = self.store.for_room("B栋501")
        report = "冰箱冷藏和冷冻都不制冷。只有今晚能来才登记。"
        answer = self.say(report, create("冰箱不制冷"), "今晚能否上门还需要核对。")
        self.assertTrue(answer["context"]["conditional_slot"])
        self.assertEqual(answer["trace"][-1]["result"]["code"], "permission_required")
        self.say("请你生成工单", create("冰箱不制冷"), "今晚的时段仍未核实。")
        self.assertFalse(self.tickets())

    def test_observed_mode_uses_the_matched_handbook_then_accepts_recovery(self):
        self.store = self.store.for_room("B栋401")
        text = "客厅空调只吹风不凉，遥控器上写着送风。先教我怎么调，我想自己试试。"
        answer = self.say(text, "选太阳图标。")
        self.assertIn("COOL", answer["reply"])
        self.assertNotIn("太阳", answer["reply"])
        lookup_call, = answer["trace"]
        self.assertEqual(lookup_call["args"], {"kind":"manuals", "model":"HT-A01"})
        self.say("切回制冷，开始凉了，不用报修了。")
        self.assertFalse(self.tickets())

    def test_observed_water_level_and_no_overflow_are_enough_to_file(self):
        self.store = self.store.for_room("B栋402")
        self.say("卫生间的马桶堵了。", "是完全冲不下去，还是下水慢？")
        self.assertIn("数字", self.say("1", "我没看到这个数字对应的选项。你是说完全冲不下去吗？")["reply"])
        self.say("完全冲不下去。", "水漫到地上了吗？")
        self.say("水位退下来了，没有漫到地上。请只登记给管家，不要上门。", create("马桶堵塞"))
        ticket, = self.tickets()
        self.assertEqual((ticket["status"], ticket["slot"]), ("pending", ""))
        self.assertIn("没有漫到地上", ticket["assessment"]["facts"])

    def test_unknown_model_handoff_remembers_washing_machine_symptom(self):
        self.store = self.store.for_room("B栋501")
        msg = "阳台洗衣机甩干时晃得厉害，我不在家，型号也不知道。能让管家核实吗？不要派人上门。"
        reply = self.say(msg, "甩干时晃得厉害，我可以把情况交给管家核实。要我先登记吗？")
        self.assertTrue(reply["context"]["awaiting_filing"])
        self.assertFalse(self.tickets())
        self.say("可以。", create("洗衣机甩干时晃得厉害"))
        ticket, = self.tickets()
        self.assertIsNone(ticket["assessment"]["asset"])
        self.assertEqual((ticket["assessment"]["warranty"], ticket["slot"]), ("待核对", ""))
        self.assertIn("甩干时晃得厉害", ticket["assessment"]["facts"])

    def test_danger_amends_the_known_outlet_ticket_without_entry(self):
        self.store = self.store.for_room("B栋402")
        self.say("客厅插座没冒烟，但台灯插上去没反应。请登记，不要上门。", create("插座没反应"))
        first, = self.tickets()
        self.assertEqual(first["priority"], "normal")
        self.say("刚才那处插座现在冒烟了，我已走开，先别进屋。", "没有什么要处理。")
        after, = self.tickets()
        self.assertEqual((after["id"], after["status"], after["worker_id"]), (first["id"], "urgent", ""))
        self.assertIn("现在冒烟", after["assessment"]["facts"])
        self.assertIn("不得入户", after["constraints"])

    def test_disputed_fee_is_written_and_stops_dispatch(self):
        self.store = self.store.for_room("B栋501")
        self.say("厨房龙头被我撞坏，关上还在滴水，水都在盆里。请报修。", create("厨房龙头滴水"))
        first, = self.tickets()
        self.assertEqual(first["assessment"]["fee_state"], "awaiting")
        self.say("我对这笔费用有异议，先别派人，麻烦交给管家复核。", "已转给管家。")
        ticket, = self.tickets()
        self.assertEqual((ticket["id"], ticket["assignee"], ticket["assessment"]["fee_state"], ticket["slot"]),
                         (first["id"], "管家费用复核", "disputed", ""))

    def test_correction_moves_current_order_to_other_same_model_device(self):
        self.store = self.store.for_room("B栋502")
        self.say("客厅 HT-A01 空调开制冷仍吹热风，请先登记，不用上门。", create("客厅空调不制冷"))
        before, = self.tickets()
        self.say("刚才把位置说错了，从客厅更正为卧室，别上门。")
        updated, = self.tickets()
        self.assertEqual((before["assessment"]["asset"]["id"], updated["assessment"]["asset"]["id"]),
                         ("D-502-01", "D-502-02"))
        self.assertEqual((updated["id"], updated["location"]), (before["id"], "B栋502 卧室"))

    def test_public_outage_reads_then_links_without_individual_visit(self):
        self.store = self.store.for_room("B栋404")
        result = self.say("卫生间只出冷水，隔壁也一样。看下楼里是不是在检修。")
        self.assertIn("P-1001", result["reply"])
        self.assertFalse(self.tickets())
        self.say("帮我登记到这次公共故障上，别派师傅进屋。")
        self.say("请登记到这次公共故障上，别派人。")
        ticket, = self.tickets()
        self.assertEqual((ticket["incident_id"], ticket["worker_id"], ticket["assignee"]),
                         ("P-1001", "", "公共设施跟进队列"))

    def test_ordinal_uses_displayed_slots_after_an_invalid_choice(self):
        self.store = self.store.for_room("B栋502")
        text = "卧室空调遥控器失灵，换新电池也没反应。我想让师傅上门，看看明天有哪些时段。"
        answer = self.say(text, roster("hvac"), "明天上午九点和下午两点，你选哪个？")
        slots = [tomorrow(9), tomorrow(14)]
        self.assertEqual(answer["context"]["slot_menu"], slots)
        self.assertIn("序号", self.say("第九个。", "这个序号不在选项里，你想选上午还是下午？")["reply"])
        self.assertFalse(self.tickets())
        self.say("第二个。", create("空调遥控器失灵，换新电池也没反应", "hvac"))
        ticket, = self.tickets()
        self.assertEqual((ticket["slot"], ticket["worker_id"]), (slots[1], "W02"))

    def test_gas_followup_uses_the_colloquial_observation_and_confirms_filing(self):
        self.store = self.store.for_room("B栋501")
        self.say("厨房的燃气灶坏了", "现在能闻到燃气味吗？")
        self.say("没有", "燃气灶是点不着，还是松手后火就灭了？")
        offer = "知道了，灶具点不着。要我开一张维修单交给管家吗？"
        with scripted("你试试点火看看。", offer) as model:
            reply = self.send("打不着火")
        self.assertEqual(model.call_count, 2)
        messages, tools = model.call_args.args
        self.assertEqual(messages[-1]["content"], "打不着火")
        self.assertIn("租客已经确认的现场安全情况：没有闻到燃气味", messages[0]["content"])
        self.assertNotIn("create_ticket", [item["function"]["name"] for item in tools])
        self.assertEqual(reply["reply"], offer)
        self.assertTrue(reply["context"]["awaiting_filing"])
        self.assertFalse(self.tickets())
        self.say("好", "先确认一下，现在有没有闻到燃气味？", create("燃气灶打不着火，未闻到燃气味", "gas"))
        ticket, = self.tickets()
        self.assertEqual((ticket["category"], ticket["status"], ticket["slot"]), ("gas", "pending", ""))
        self.assertIn("打不着火", ticket["assessment"]["facts"])

    def test_failed_ignition_then_a_real_gas_report_changes_the_manager_room_state(self):
        self.store = self.store.for_room("B栋501")
        self.say("厨房的燃气灶打不着火", "燃气灶附近有没有闻到异味或者燃气味？")
        reply = self.say("没有", "灶具点火时是什么情况？")
        self.assertIn("没有闻到燃气味", reply["context"]["case_notes"])
        self.say("就是我们的打火打不着，我怀疑可能是电池没电了", "我可以帮你登记燃气灶无法点火的情况。")
        self.assertFalse(self.tickets())
        self.say("厨房现在闻到天然气味了怎么办？")
        ticket, = self.tickets()
        dashboard = self.store.dashboard("manager")
        room = next(row for row in dashboard["room_statuses"] if row["room"] == "B栋501")
        self.assertEqual((room["status"], room["urgent_count"], ticket["status"]), ("urgent", 1, "urgent"))
        self.assertTrue(any(row["id"] == ticket["id"] for row in dashboard["tickets"]))

    def test_short_confirmation_records_the_hazard_that_was_asked_about(self):
        self.store = self.store.for_room("B栋501")
        self.say("厨房的燃气灶点不着。", "现在有没有闻到煤气味？")
        self.say("有的。")
        ticket, = self.tickets()
        self.assertEqual(ticket["status"], "urgent")
        self.assertIn("闻到燃气味", ticket["assessment"]["facts"])
        self.assertNotIn("水靠近带电设备", ticket["assessment"]["facts"])

    def test_new_phenomenon_is_stored_as_a_plain_string_in_both_portals(self):
        self.store = self.store.for_room("B栋402")
        phenomenon = "阳台晾衣杆拉到一半会自己缩回去，拉绳转空圈。"
        self.say(phenomenon + "请只登记给管家，先不要上门。", create(phenomenon, location="B栋402 阳台"))
        ticket, = self.tickets()
        manager = next(row for row in self.store.dashboard("manager")["tickets"] if row["id"] == ticket["id"])
        self.assertEqual(ticket["description"], phenomenon)
        self.assertEqual(manager["description"], phenomenon)
        self.assertIn(phenomenon, ticket["assessment"]["facts"])
        self.assertEqual((ticket["category"], ticket["worker_id"], ticket["slot"]), ("handyman", "", ""))

    def test_unconfirmed_diagnosis_is_omitted_from_the_phenomenon(self):
        self.store = self.store.for_room("B栋402")
        phenomenon = "晾衣杆拉到一半会自己缩回去，没碰到窗框。"
        self.say(phenomenon + "请只登记给管家。", create(phenomenon + "电机烧坏了。"))
        ticket, = self.tickets()
        self.assertIn("自己缩回去", ticket["description"])
        self.assertIn("没碰到窗框", ticket["description"])
        self.assertNotIn("电机烧坏了", ticket["description"])
        self.assertIn(phenomenon, ticket["assessment"]["facts"])

    def test_inquiry_keeps_existing_booking_then_explicit_time_replaces_it(self):
        msg = "R-1001 是明天来吗？如果我晚上才在家，可以改时间吗？先别动原来的预约。"
        reply = self.say(msg, lookup("tickets", ticket_id="R-1001"), roster("plumbing"), "明晚可以。")
        self.assertEqual(reply["context"]["slot_menu"], [tomorrow(19)])
        self.assertEqual(next(t["slot"] for t in self.tickets() if t["id"] == "R-1001"), tomorrow(9))
        self.say("那就把 R-1001 改到明晚七点，我那时在家。", "工单未核实。")
        updated = next(t for t in self.tickets() if t["id"] == "R-1001")
        self.assertEqual((updated["slot"], updated["worker_id"]), (tomorrow(19), "W01"))
        self.assertEqual(len(self.tickets()), 2)
