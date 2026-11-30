"""Exercise transactional business tools, authorization and conflicts."""
import concurrent.futures

from backend.domain import Store
from tests.support import RepairCase


class RepairToolsTest(RepairCase):
    def create(self, key="test-1", **fields):
        return self.store.execute(
            "create_ticket", {"title": "墙内夜间异响", "description": "睡前听到持续嗡鸣。", **fields}, key
        )

    def test_pending_case_round_trips_and_manager_can_take(self):
        ticket = self.create(constraints="禁止安排入户")["ticket"]
        self.assertEqual(ticket["category"], "general")
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(ticket["constraints"], "禁止安排入户")
        reopened = Store(self.path)
        self.assertEqual(
            reopened.execute("lookup_records", {"kind": "tickets", "request_id": "test-1"})["records"][0][
                "id"
            ],
            ticket["id"],
        )
        self.assertNotIn(ticket["id"], {t["id"] for t in reopened.dashboard("worker")["tickets"]})
        self.assertFalse(reopened.action("worker", ticket["id"], "accept")["ok"])
        self.assertEqual(reopened.action("manager", ticket["id"], "take")["ticket"]["status"], "accepted")
        self.assertEqual(reopened.action("manager", ticket["id"], "complete")["ticket"]["status"], "review")
        self.assertEqual(reopened.action("resident", ticket["id"], "confirm")["ticket"]["status"], "closed")

    def test_idempotency_and_key_reuse(self):
        original = self.create()
        self.assertEqual(self.create(), original)
        self.assertEqual(self.create(title="different")["code"], "request_conflict")
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), 3)

    def test_simultaneous_booking_and_conflicted_reschedule(self):
        slots = self.store.execute("find_workers", {"category": "plumbing"})["workers"][0]["slots"]
        fields = {"category": "plumbing", "worker_id": "W01", "slot": slots[0]}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda key: self.create(key, **fields), ["sim-1", "sim-2"]))
        self.assertEqual(sum(r["ok"] for r in results), 1)
        self.assertEqual(next(r["code"] for r in results if not r["ok"]), "slot_conflict")
        already_booked = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": "R-1001"})[
            "records"
        ][0]["slot"]
        ticket = next(r["ticket"] for r in results if r["ok"])
        changed = self.store.execute(
            "update_ticket", {"ticket_id": ticket["id"], "action": "reschedule", "slot": already_booked}
        )
        self.assertEqual(changed["code"], "slot_conflict")
        self.assertEqual(
            self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": ticket["id"]})["records"][
                0
            ]["slot"],
            slots[0],
        )
        changed = self.store.execute(
            "update_ticket", {"ticket_id": ticket["id"], "action": "reschedule", "slot": slots[1]}
        )
        self.assertEqual(changed["ticket"]["slot"], slots[1])
        self.assertFalse(self.store.action("resident", ticket["id"], "accept")["ok"])
        self.assertEqual(self.store.action("worker", ticket["id"], "accept")["ticket"]["status"], "accepted")
        self.assertEqual(self.store.action("worker", ticket["id"], "complete")["ticket"]["status"], "review")
        self.assertFalse(
            self.store.execute(
                "update_ticket", {"ticket_id": ticket["id"], "action": "close", "confirmed": False}
            )["ok"]
        )
        self.assertTrue(
            self.store.execute(
                "update_ticket", {"ticket_id": ticket["id"], "action": "close", "confirmed": True}
            )["ok"]
        )

    def test_manager_records_assigned_workers_progress_until_resident_review(self):
        slot = self.store.execute("find_workers", {"category": "hvac"})["workers"][0]["slots"][0]
        ticket = self.create(category="hvac", worker_id="W02", slot=slot)["ticket"]
        tid = ticket["id"]
        self.assertFalse(self.store.action("resident", tid, "record_accept", "W02")["ok"])
        self.assertFalse(self.store.action("manager", tid, "record_complete", "W02")["ok"])
        self.assertFalse(self.store.action("manager", tid, "record_accept", "W01")["ok"])
        for action, status in (("record_accept", "accepted"), ("record_complete", "review")):
            result = self.store.action("manager", tid, action, "W02")["ticket"]
            self.assertEqual((result["status"], result["worker_id"], result["slot"]), (status, "W02", slot))
            self.assertIn("管理员登记：" + ticket["assignee"], result["events"][-1]["text"])
            self.assertFalse(self.store.action("manager", tid, action, "W02")["ok"])
        self.assertFalse(self.store.action("manager", tid, "confirm")["ok"])
        self.assertEqual(self.store.action("resident", tid, "confirm")["ticket"]["status"], "closed")

    def test_select_technician_and_verify_scope(self):
        slot = self.store.execute("find_workers", {"category": "hvac"})["workers"][0]["slots"][0]
        ticket = self.create(title="空调维护", category="hvac", worker_id="W02", slot=slot)["ticket"]
        view = self.store.dashboard("worker", worker_id="W02")
        self.assertEqual(view["worker_id"], "W02")
        self.assertEqual({w["id"] for w in view["worker_directory"]}, {"W01", "W02", "W03", "W04", "W05"})
        self.assertEqual([t["id"] for t in view["tickets"]], [ticket["id"]])
        self.assertFalse(self.store.action("worker", ticket["id"], "accept", "W01")["ok"])
        self.assertEqual(
            self.store.action("worker", ticket["id"], "accept", "unknown")["code"], "invalid_worker"
        )
        self.assertTrue(self.store.action("worker", ticket["id"], "accept", "W02")["ok"])
        self.assertEqual(
            self.store.action("worker", ticket["id"], "complete", "W02")["ticket"]["status"], "review"
        )

    def test_escalation_releases_booking_and_requires_manager(self):
        original = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": "R-1001"})[
            "records"
        ][0]
        result = self.store.execute(
            "update_ticket", {"ticket_id": "R-1001", "action": "escalate", "note": "水接近插座"}
        )
        self.assertEqual(result["ticket"]["status"], "urgent")
        self.assertEqual(result["ticket"]["slot"], "")
        self.assertFalse(self.store.action("worker", "R-1001", "accept")["ok"])
        self.assertTrue(self.store.action("manager", "R-1001", "take")["ok"])
        self.assertEqual(
            self.store.execute("find_workers", {"category": "plumbing", "slot": original["slot"]})["workers"][
                0
            ]["id"],
            "W01",
        )

    def test_scope_incident_and_manual_matching(self):
        def lookup(**filters):
            return self.store.execute("lookup_records", filters)

        self.assertEqual(lookup(kind="manuals", model="HT-H02", query="E1")["records"], [])
        self.assertEqual(lookup(kind="manuals", model="HT-A01", query="E1")["records"][0]["id"], "M-AC-02")
        self.assertEqual(lookup(kind="incidents", query="A栋")["records"], [])
        self.assertFalse(self.create(location="B栋404厨房")["ok"])
        self.assertFalse(self.create(location="A栋公共楼梯")["ok"])
        self.assertFalse(self.create(incident_id="P-1001", category="plumbing", title="水管漏水")["ok"])
        self.assertTrue(self.create(incident_id="P-1001", category="plumbing", title="集中热水异常")["ok"])
        self.assertFalse(self.create("lock", category="lock", worker_id="W03", slot="明天")["ok"])

    def test_reopen_original_ticket_without_taking_a_rebooked_slot(self):
        self.store.action("worker", "R-1001", "accept")
        reviewed = self.store.action("worker", "R-1001", "complete")["ticket"]
        other = self.create("next-visit", category="plumbing", worker_id="W01", slot=reviewed["slot"])[
            "ticket"
        ]
        self.assertFalse(self.store.action("manager", "R-1001", "reopen", note="仍渗水")["ok"])
        self.assertFalse(self.store.action("resident", "R-1001", "reopen", note=" ")["ok"])

        returned = self.store.action("resident", "R-1001", "reopen", note="接头还在渗水")["ticket"]
        self.assertEqual((returned["id"], returned["status"]), ("R-1001", "pending"))
        self.assertEqual((returned["worker_id"], returned["slot"]), ("", ""))
        self.assertEqual(returned["constraints"], reviewed["constraints"])
        self.assertEqual(returned["events"][:-1], reviewed["events"])
        self.assertIn("接头还在渗水", returned["events"][-1]["text"])
        worker_ids = [t["id"] for t in self.store.dashboard("worker")["tickets"]]
        self.assertIn(other["id"], worker_ids)
        self.assertNotIn("R-1001", worker_ids)
        self.assertTrue(self.store.action("manager", "R-1001", "take")["ok"])

    def test_reopen_urgent_via_tool_preserves_risk_and_no_visit_on_retry(self):
        ticket = self.create(urgent=True, constraints="先别安排入户")["ticket"]
        tid = ticket["id"]
        args = {"ticket_id": tid, "action": "reopen", "note": "现场问题仍未排除"}
        self.assertFalse(self.store.execute("update_ticket", args)["ok"])
        self.store.action("manager", tid, "take")
        self.store.action("manager", tid, "complete")
        response = self.store.execute("update_ticket", args, "same-reopen")
        self.assertEqual(self.store.execute("update_ticket", args, "same-reopen"), response)
        returned = response["ticket"]
        self.assertEqual(
            (returned["status"], returned["priority"], returned["assignee"]),
            ("urgent", "urgent", "紧急值班队列"),
        )
        self.assertEqual(returned["constraints"], "先别安排入户")
        current = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": tid})["records"][0]
        self.assertEqual(sum("仍需维修" in event["text"] for event in current["events"]), 1)
        self.assertFalse(self.store.execute("update_ticket", {**args, "ticket_id": "R-1002"})["ok"])

    def test_confirm_and_reopen_are_mutually_exclusive(self):
        self.store.action("worker", "R-1001", "accept")
        reviewed = self.store.action("worker", "R-1001", "complete")["ticket"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            calls = [
                pool.submit(self.store.action, "resident", "R-1001", op, note="待复查")
                for op in ("reopen", "confirm")
            ]
        self.assertEqual(sum(call.result()["ok"] for call in calls), 1)
        ticket = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": "R-1001"})["records"][
            0
        ]
        self.assertIn(ticket["status"], ["pending", "closed"])
        self.assertEqual(len(ticket["events"]), len(reviewed["events"]) + 1)

    def test_entry_notice_survives_repeat_escalation_and_later_false(self):
        notice = "未经租客同意不得入户"
        new = self.create(urgent=True, no_visit=True, constraints="晚间勿扰")["ticket"]
        self.assertEqual(new["constraints"], "晚间勿扰；" + notice)
        self.assertFalse(self.create("invalid", no_visit="false")["ok"])
        self.assertFalse(
            self.create("blocked", no_visit=True, category="plumbing", worker_id="W01", slot="明天 14:00")[
                "ok"
            ]
        )
        base = {"ticket_id": "R-1001", "action": "escalate", "note": "发现新险情"}
        for flag in (True, True, False):
            updated = self.store.execute("update_ticket", {**base, "no_visit": flag})["ticket"]
            self.assertEqual(updated["constraints"], "请上门前联系；" + notice)
        persisted = Store(self.path).dashboard("manager")["tickets"]
        self.assertTrue(all(notice in t["constraints"] for t in persisted if t["status"] == "urgent"))

    def test_reopen_records_new_restriction_and_false_cannot_clear_it(self):
        ticket = self.create(constraints="请先在工单留言")["ticket"]
        args = {"ticket_id": ticket["id"], "action": "reopen", "note": "仍有异响"}
        for flag in (True, False):
            self.store.action("manager", ticket["id"], "take")
            self.store.action("manager", ticket["id"], "complete")
            result = self.store.execute("update_ticket", {**args, "no_visit": flag})["ticket"]
            self.assertEqual(result["constraints"], "请先在工单留言；未经租客同意不得入户")
