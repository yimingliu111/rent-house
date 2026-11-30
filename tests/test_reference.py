"""Keep the business directory, the intake skill and the saved dispatch in agreement."""
from datetime import date
from unittest.mock import patch

from backend import agent, assessment, equipment, llm
from backend.conversation import ChatLog
from backend.domain import DomainError, Store
from tests.support import DialogCase, create, lookup, scripted, tomorrow


class ReferenceTests(DialogCase):
    def test_unlisted_fridge_does_not_borrow_air_conditioning_or_electrical_staff(self):
        self.store = self.store.for_room("B栋501")
        self.say("我的冰箱坏了", "是冷藏还是冷冻不冷？")
        turn = agent.Turn(self.store, self.history, "冷藏和冷冻都不制冷，请报修。", "fridge")
        self.assertEqual((turn.equipment.status, turn.context["case_category"]), ("unlisted", "general"))
        devices = self.store.room_devices()
        self.assertEqual(equipment.identify(devices, "冰箱不制冷，检查过了，插座有电。").status, "unlisted")
        self.assertEqual(equipment.identify(devices, "冰箱的插座松动了").asset["category"], "electrical")
        for proposed in ("hvac", "electrical"):
            self.assertEqual(turn.tool("find_workers", {"category": proposed})["workers"], [])
            self.assertEqual(turn.trace[-1]["args"]["category"], "general")
        ticket = turn.tool("create_ticket", {
            "title": "冰箱整机不冷", "description": "冰箱冷藏和冷冻都不制冷", "category": "electrical"
        })["ticket"]
        self.assertEqual((ticket["category"], ticket["status"], ticket["worker_id"], ticket["slot"]),
                         ("general", "pending", "", ""))
        self.assertIsNone(ticket["assessment"]["asset"])
        self.assertEqual(ticket["assessment"]["warranty"], "待核对")
        saved = turn.response("已登记。")
        history = [*self.history, {"role": "user", "content": turn.message},
                   {"role": "assistant", "content": saved["reply"], "context": saved["context"]}]
        followup = agent.Turn(self.store, history, "这张单能改到明晚吗？", "fridge-reschedule")
        self.assertEqual(followup.tool("find_workers", {"category": "electrical"})["workers"], [])
        self.assertEqual(followup.trace[-1]["args"]["category"], "general")
        denied = self.store.execute("update_ticket", {
            "action": "reschedule", "ticket_id": ticket["id"], "worker_id": "W01", "slot": tomorrow()
        })
        self.assertEqual(denied["code"], "equipment_unverified")

    def test_fixture_lookup_by_asset_id_and_manual_symptom(self):
        fixture = self.store.fixture
        for item in fixture["devices"]:
            with self.subTest(device=item["id"]):
                devices = self.store.for_room(item["room"]).room_devices()
                match = equipment.identify(devices, item["id"], item["area"])
                self.assertEqual(match.asset["id"], item["id"])
        for entry in fixture["manuals"]:
            with self.subTest(manual=entry["id"]):
                facts = entry["query"] + " " + entry["code"]
                matches = assessment.manuals_for(fixture["manuals"], {"model": entry["model"]}, facts)
                self.assertEqual([m["id"] for m in matches], [entry["id"]])

    def test_fixture_relations_and_warranty_boundary(self):
        ref = self.store.reference_data("manager")
        rooms = set(ref["rooms"])
        self.assertTrue(5 <= len(rooms) <= 8)
        self.assertEqual(rooms, {d["room"] for d in ref["devices"]})
        self.assertEqual({"F01", "F02", "F03", "F04"}, set(ref["fee_rules"]))
        for key in ("devices", "manuals", "roster", "scenarios"):
            self.assertEqual(len(ref[key]), len({item["id"] for item in ref[key]}))
        models = {d["model"] for d in ref["devices"]}
        self.assertEqual(models, {m["model"] for m in ref["manuals"]})
        for d in ref["devices"]:
            self.assertTrue(d["location"].startswith(d["room"]) and d["area"] in d["location"])
            end = date.fromisoformat(d["warranty_until"])
            self.assertEqual(d["warranty"], "在保" if ref["as_of"][:10] <= end.isoformat() else "过保")
            self.assertEqual(equipment.warranty_on(d, end.isoformat()), "在保")
        workers = {w["id"]: w for w in ref["roster"]}
        for w in workers.values():
            if w.get("backup_for"):
                self.assertTrue(set(w["skills"]) & set(workers[w["backup_for"]]["skills"]))
        self.assertTrue(3 <= len(ref["scenarios"]) <= 5)
        self.assertTrue(all(s["room"] in rooms and s["turns"] and s["expected"] for s in ref["scenarios"]))
        with self.assertRaises(DomainError):
            self.store.reference_data("resident")
        self.assertTrue(all(d["room"] == "B栋403" for d in self.store.dashboard("resident")["devices"]))

    def test_two_equal_models_need_location_despite_specific_symptom_and_permission(self):
        self.store = self.store.for_room("B栋402")
        with scripted("你说的是卧室还是客厅那台空调？") as model:
            q = self.send("HT-A02 空调制冷半小时还是吹热风，请报修，明天下午两点可以上门。")
        system = model.call_args.args[0][0]["content"]
        self.assertIn("D-402-01", system)
        self.assertIn("D-402-02", system)
        self.assertIn("卧室", q["reply"])
        self.assertIn("客厅", q["reply"])
        self.assertFalse(self.store.dashboard("resident")["tickets"])
        r = self.say("是卧室的那台。", create("空调制冷半小时还是吹热风", "hvac"))
        t = r["trace"][-1]["result"]["ticket"]
        self.assertEqual((t["assessment"]["asset"]["id"], t["slot"]), ("D-402-02", tomorrow()))

    def test_model_can_ask_for_missing_observations_even_when_filing_is_authorized(self):
        question = "方便说一下要修什么，或者它现在有什么表现吗？"
        for text in ("客厅 HT-A01 空调坏了，请报修，明天下午两点可以上门。",
                     "请给我约明天下午两点的水工。"):
            with self.subTest(text=text):
                self.history = []
                r = self.say(text, question)
                self.assertEqual(r["reply"], question)
                self.assertTrue(r["context"]["filing_consent"])
                self.assertEqual(r["trace"], [])
        self.history = []
        self.say("客厅空调坏了，帮我报修。", "你看到什么现象？")
        reminder = "型号已经记下了。空调是开不了，还是打开了但不凉？"
        self.assertEqual(self.say("型号是 HT-A01。", reminder)["reply"], reminder)

    def test_correction_and_unlisted_label_never_borrow_another_warranty(self):
        self.store = self.store.for_room("B栋402")
        report = "客厅 HT-A01 空调运行半小时仍不制冷。请只登记给管家。"
        q = self.say(report, "这个型号和客厅的台账对不上，方便核对下铭牌吗？")
        self.assertIn("对不上", q["reply"])
        r = self.say("更正，铭牌上是 ht-a02。", create("客厅空调不制冷"))
        self.assertEqual(r["trace"][-1]["result"]["ticket"]["assessment"]["asset"]["id"], "D-402-01")
        self.history = []
        self.say(report, "这个型号和客厅的台账对不上，方便核对下铭牌吗？")
        same = self.say("看过铭牌，确实是 HT-A01。", create("客厅空调型号和台账不一致", "hvac"))
        t = same["trace"][-1]["result"]["ticket"]
        self.assertIsNone(t["assessment"]["asset"])
        self.assertEqual((t["assessment"]["reported_model"], t["assessment"]["rule"]), ("HT-A01", "F04"))
        self.assertEqual(t["assessment"]["manuals"], [])
        attempt = self.store.execute("update_ticket", {"action": "reschedule", "ticket_id": t["id"],
                                                      "worker_id": "W02", "slot": tomorrow(), "no_visit": False})
        self.assertEqual(attempt["code"], "equipment_unverified")
        self.history = []
        r = self.say("厨房洗碗机型号 DW-110，面板显示 E4，不排水，请报修。", create("洗碗机显示 E4，不排水"))
        record = r["trace"][-1]["result"]["ticket"]["assessment"]
        self.assertEqual((record["reported_model"], record["warranty"]), ("DW-110", "待核对"))

    def test_grounded_trade_and_model_manual(self):
        self.store = self.store.for_room("B栋402")
        question = self.say("客厅空调开制冷后面板显示 E1。我该怎么处理？",
                            lookup("manuals", model="HT-A01", query="E1"), "请把显示码留给管家核实。")
        self.assertEqual(question["trace"][0]["args"]["model"], "HT-A02")
        self.assertEqual(question["trace"][0]["result"]["records"], [])
        self.history = []
        with patch.object(llm, "complete", side_effect=[llm.EmptyReply("空回复"), create("客厅空调不制冷"),
                                                       {"content": "请查看办理结果。"}]):
            r = self.send("客厅空调不制冷，我不知道型号，请报修，明天下午两点可以上门。")
        t = r["trace"][-1]["result"]["ticket"]
        self.assertEqual((t["assessment"]["asset"]["id"], t["category"], t["worker_id"]),
                         ("D-402-01", "hvac", "W02"))

    def test_live_equipment_inquiry_uses_room_warranties_without_opening_a_repair(self):
        before = self.store.dashboard("resident")["tickets"]
        with patch.object(llm, "complete", side_effect=AssertionError("台账查询应直接读取")):
            answer = self.send("帮我看看两台空调的保修。")
            for label in ("D-403-01", "D-403-02", "在保", "过保"):
                self.assertIn(label, answer["reply"])
            self.assertEqual([c["tool"] for c in answer["trace"]], ["lookup_records"])
            foreign = self.send("查一下B栋401的空调保修。")
            self.assertNotIn("D-401-", foreign["reply"])
            self.assertEqual(self.store.dashboard("resident")["tickets"], before)

    def test_sample_dispatch_is_visible_in_both_portals_and_releases_its_slot(self):
        self.store.set_duty("manager", "W02", False)
        sample = next(s for s in self.store.fixture["scenarios"] if s["id"] == "S02")
        log = ChatLog(self.path)
        # The provider tries to file a plumbing job without supplying the technician or time.
        with scripted(create("卧室空调漏水", "plumbing", location="B栋403 客厅")):
            answer = log.respond(self.store.for_room(sample["room"]), sample["turns"][0], "sample")
        self.assertEqual(log.respond(self.store, sample["turns"][0], "sample"), answer)
        t = answer["trace"][-1]["result"]["ticket"]
        self.assertEqual((t["location"], t["category"], t["worker_id"], t["slot"]),
                         ("B栋403 卧室", "hvac", "W04", tomorrow()))
        self.assertEqual((t["assessment"]["asset"]["id"], t["assessment"]["rule"]), ("D-403-02", "F02"))
        self.assertIn("M-AC-03", t["assessment"]["manuals"])
        self.assertIn("备班", t["assessment"]["dispatch"])
        reopened = Store(self.path)

        def slot():
            backup = next(w for w in reopened.reference_data("manager")["roster"] if w["id"] == "W04")
            return next(s for s in backup["slots"] if s["time"] == tomorrow())

        self.assertEqual(slot(), {"time": t["slot"], "state": "booked", "ticket_id": t["id"]})
        manager = next(item for item in reopened.dashboard("manager")["tickets"] if item["id"] == t["id"])
        self.assertEqual(manager["assessment"], t["assessment"])
        self.assertTrue(reopened.action("manager", t["id"], "record_accept", "W04")["ok"])
        self.assertTrue(reopened.action("manager", t["id"], "record_complete", "W04")["ok"])
        self.assertEqual(slot()["state"], "available")
        closed = reopened.action("resident", t["id"], "confirm")["ticket"]
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(len(closed["events"]), 4)
        self.assertEqual(Store(self.path).execute("lookup_records", {"kind": "tickets", "ticket_id": t["id"]})
                         ["records"][0]["events"], closed["events"])
