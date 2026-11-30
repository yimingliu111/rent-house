"""Check the three exception boundaries against the same tools and SQLite state as chat."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from backend import domain, llm, outages
from backend.conversation import ChatLog
from tests.support import DialogCase, RepairCase, create, roster, tomorrow


class FeeReversalTests(DialogCase):
    def test_confirmed_new_evidence_pauses_original_booking_before_resuming(self):
        slot = tomorrow()
        start = self.say("客厅空调正常使用，开机后持续滴水，附近没有电器。请报修，明天下午两点可以上门。",
                         roster("hvac"), create("空调漏水", "hvac", worker_id="W02", slot=slot))
        original = start["trace"][-1]["result"]["ticket"]
        tid = original["id"]
        self.assertEqual(original["assessment"]["rule"], "F01")
        self.say("如果刚才那单是我自己改装导致的，费用怎么算？", "需要根据证据核对。")
        with patch.object(llm, "complete", side_effect=AssertionError("明确补证应由框架追加原单")):
            result = self.send("刚才那单补充，我刚才说错了，是我自己把排水管改装后才开始漏水。")
        changed = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((changed["id"], changed["status"], changed["slot"]), (tid, "pending", ""))
        self.assertEqual((changed["assessment"]["rule"], changed["assessment"]["fee_state"]), ("F03", "awaiting"))
        self.assertIn("80 元", result["reply"])
        self.assertIn("原上门预约已释放", changed["events"][-1]["text"])
        blocked = self.say(tid + " 改约到明天下午两点。")
        self.assertIn("费用", blocked["reply"])
        self.assertFalse(self.store.action("manager", tid, "accept_fee")["ok"])
        confirmed = self.store.action("resident", tid, "accept_fee")["ticket"]
        self.assertEqual((confirmed["assessment"]["fee_state"], confirmed["slot"]), ("accepted", ""))
        with patch.object(llm, "complete", side_effect=AssertionError("明确改约应复核排班后直接办理")):
            rescheduled = self.send(tid + " 改约到明天下午两点。")
        assigned = rescheduled["trace"][-1]["result"]["ticket"]
        self.assertEqual((assigned["id"], assigned["worker_id"], assigned["slot"]), (tid, "W02", slot))


class BackupTests(RepairCase):
    def book(self, room, *, hour=14, description="卧室空调正常使用时有异响。", **kwargs):
        return self.store.for_room(room).execute("create_ticket", {
            "title": "卧室空调异响", "description": description, "location": room + " 卧室",
            "category": "hvac", "worker_id": "W02", "slot": tomorrow(hour), **kwargs,
        })

    def test_primary_taken_between_lookup_and_booking_uses_backup_in_same_slot(self):
        slot = tomorrow()
        offered = self.store.execute("find_workers", {"category": "hvac", "slot": slot})
        self.assertEqual(offered["workers"][0]["id"], "W02")
        primary = self.book("B栋401")["ticket"]
        backup = self.book("B栋402")["ticket"]
        self.assertEqual((primary["worker_id"], backup["worker_id"], backup["slot"]), ("W02", "W04", slot))
        self.assertIn("同技能备班", backup["assessment"]["dispatch"])
        self.assertEqual(self.book("B栋403")["code"], "slot_conflict")

    def test_leave_preserves_unaccepted_visit_using_eligible_backup(self):
        pending_acceptance = self.book("B栋401")["ticket"]
        started = self.book("B栋402", hour=9)["ticket"]
        self.assertTrue(self.store.action("manager", started["id"], "record_accept", "W02")["ok"])
        moved = self.store.set_duty("manager", "W02", False)
        self.assertEqual((moved["reassigned"], moved["pending"]), (1, 0))
        jobs = {t["id"]: t for t in self.store.dashboard("manager")["tickets"]}
        rerouted = jobs[pending_acceptance["id"]]
        self.assertEqual((rerouted["worker_id"], rerouted["slot"]), ("W04", pending_acceptance["slot"]))
        self.assertIn("刘师傅请假", rerouted["events"][-1]["text"])
        self.assertEqual((jobs[started["id"]]["worker_id"], jobs[started["id"]]["status"]), ("W02", "accepted"))
        self.assertFalse(self.store.action("manager", rerouted["id"], "record_accept", "W02")["ok"])

    def test_leave_respects_named_technician_and_releases_uncovered_slots(self):
        scheduled = self.book("B栋401", description="卧室空调有异响，只请刘师傅上门。")["ticket"]
        self.assertFalse(scheduled["assessment"]["allow_backup"])
        state = self.store.set_duty("manager", "W02", False)
        self.assertEqual((state["reassigned"], state["pending"]), (0, 1))
        updated = next(t for t in self.store.dashboard("manager")["tickets"] if t["id"] == scheduled["id"])
        self.assertEqual((updated["status"], updated["worker_id"], updated["slot"]), ("pending", "", ""))
        self.assertIn("交管家重新协调", updated["assessment"]["dispatch"])
        self.assertEqual(self.book("B栋402", allow_backup=False)["code"], "slot_conflict")


class BuildingOutageTests(RepairCase):
    POWER = "我家全屋停电了，灯和插座都不能用。请登记给管家。"
    WATER = "我家突然停水了，所有水龙头都不出水。请登记给管家。"

    def report(self, room, text, key):
        result = ChatLog(self.path).respond(self.store.for_room(room), text, key)
        return result

    def normal(self, room, text, key):
        result = self.report(room, text, key)
        return result["trace"][-1]["result"]["ticket"]

    def alerts(self):
        return self.store.dashboard("manager")["building_alerts"]

    def test_three_distinct_rooms_yield_one_alert_and_operator_recovery(self):
        one = self.normal("B栋401", self.POWER, "a")
        same = self.normal("B栋401", "我家还是全屋停电，请再登记下。", "b")
        two = self.normal("B栋402", self.POWER, "c")
        self.assertEqual(one["id"], same["id"])
        self.assertEqual((two["status"], two["assignee"]), ("pending", outages.QUEUE))
        self.assertFalse(self.alerts())
        three = self.normal("B栋403", self.POWER, "d")
        self.assertEqual(three["status"], "urgent")
        alert, = self.alerts()
        pid = alert["id"]
        self.assertEqual((alert["location"], alert["kind"], alert["report_count"]), ("B栋", "power", 3))
        self.assertEqual(alert["rooms"], ["B栋401", "B栋402", "B栋403"])
        board = self.store.dashboard("manager")
        linked = [t for t in board["tickets"] if t["incident_id"] == pid]
        self.assertEqual({t["id"] for t in linked}, {one["id"], two["id"], three["id"]})
        self.assertTrue(all((t["status"], t["worker_id"], t["slot"], t["actions"]) == ("urgent", "", "", []) for t in linked))
        self.assertEqual(sum(r["status"] == "urgent" for r in board["room_statuses"]), 3)
        bulletin = next(r for r in self.store.for_room("B栋404").dashboard("resident")["public_incidents"] if r["id"] == pid)
        self.assertNotIn("rooms", bulletin)
        lookup = self.report("B栋404", "帮我查一下本栋停电进度。", "lookup")
        self.assertIn(pid, lookup["reply"])
        self.assertFalse(self.store.for_room("B栋404").dashboard("resident")["tickets"])
        self.assertEqual(self.store.incident_action("resident", pid, "acknowledge")["code"], "forbidden")
        self.assertEqual(self.store.incident_action("manager", pid, "resolve")["code"], "invalid_state")
        self.assertTrue(self.store.incident_action("manager", pid, "acknowledge")["ok"])
        fourth = self.normal("B栋404", self.POWER, "e")
        self.assertEqual((fourth["incident_id"], fourth["assignee"]), (pid, outages.REPAIR_TEAM))
        self.assertEqual(len(self.alerts()), 1)
        self.assertTrue(self.store.incident_action("manager", pid, "resolve")["ok"])
        self.assertTrue(self.store.incident_action("manager", pid, "resolve")["ok"])
        rooms = {r["room"]: r for r in self.store.dashboard("manager")["room_statuses"]}
        for room in ("B栋401", "B栋402", "B栋403", "B栋404"):
            expected = "repair" if room == "B栋403" else "normal"  # 403 also has a separate tap repair.
            self.assertEqual((rooms[room]["status"], rooms[room]["urgent_count"], rooms[room]["review_count"]),
                             (expected, 0, 1))
        updated = self.store.for_room("B栋401").dashboard("resident")["tickets"][0]
        self.assertEqual((updated["status"], updated["priority"], updated["actions"]), ("review", "normal", ["confirm", "reopen"]))
        progress = self.report("B栋401", one["id"] + " 现在是什么状态？", "check-restored")
        self.assertIn("待租客确认", progress["reply"])
        self.assertEqual(sum("已登记公共设施恢复" in event["text"] for event in updated["events"]), 1)
        self.assertEqual(self.store.for_room("B栋401").action("resident", one["id"], "confirm")["ticket"]["status"], "closed")
        self.assertEqual(domain.Store(self.path).dashboard("manager")["building_alerts"][0]["status"], "resolved")

    def test_water_power_building_and_time_are_independent(self):
        stamp = domain.now()
        self.store.fixture["rooms"].append({"id": "R-A101", "name": "测试租客", "location": "A栋101", "building": "A栋"})
        with patch.object(domain, "now", return_value=stamp - outages.WINDOW - timedelta(minutes=1)):
            self.normal("B栋401", self.WATER, "old")
        with patch.object(domain, "now", return_value=stamp):
            self.normal("A栋101", self.WATER, "A")
            self.normal("B栋402", self.POWER, "power")
            self.normal("B栋403", self.WATER, "water-1")
            self.normal("B栋404", self.WATER, "water-2")
            self.assertFalse(self.alerts())
            self.normal("B栋501", self.WATER, "water-3")
            alert, = self.alerts()
            self.assertEqual((alert["kind"], alert["rooms"]), ("water", ["B栋403", "B栋404", "B栋501"]))
            self.assertNotIn(alert["id"], {r["id"] for r in self.store.for_room("A栋101").dashboard("resident")["public_incidents"]})

    def test_simultaneous_reports_share_one_alert(self):
        rooms = ("B栋401", "B栋402", "B栋403", "B栋404")
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda r: self.normal(r, self.WATER, "concurrent"), rooms))
        self.assertEqual(len({r["id"] for r in replies}), 4)
        alert, = self.alerts()
        self.assertEqual(alert["report_count"], 4)
        self.assertEqual(sum(t["incident_id"] == alert["id"] for t in self.store.dashboard("manager")["tickets"]), 4)

    def test_outage_confirmation_preserves_the_report_across_replies(self):
        for room, reply in (("B栋401", "可以。"), ("B栋402", "那就这么办吧。"), ("B栋404", "请登记。")):
            with self.subTest(reply=reply):
                response = self.report(room, "我家突然停水了。", "ask")
                self.assertIn("需要我帮你登记", response["reply"])
                self.assertFalse(self.store.for_room(room).dashboard("resident")["tickets"])
                ticket = self.normal(room, reply, "approve")
                self.assertEqual(ticket["slot"], "")
                self.assertIn("突然停水", ticket["assessment"]["facts"])
        alert, = self.alerts()
        self.assertEqual((alert["kind"], alert["rooms"]), ("water", ["B栋401", "B栋402", "B栋404"]))

    def test_single_device_and_unconfirmed_signals_do_not_count_as_outages(self):
        cases = ["我家厨房的水龙头不出水，其他卫生间正常。", "客厅插座没电，厨房的电器正常。",
                 "我家热水器没水。", "如果停电该找谁？", "没停水，先查停水公告。",
                 "隔壁邻居停电了。", "刚才全屋停电，现在电已经来了。"]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(outages.reported_kind(text))
