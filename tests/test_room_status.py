from tests.support import RepairCase


class RoomStatusTests(RepairCase):
    def rooms(self):
        return {row["room"]: row for row in self.store.dashboard("manager")["room_statuses"]}

    def test_manager_sees_seeded_and_empty_rooms(self):
        rooms = self.rooms()
        self.assertEqual(set(rooms), {row["location"] for row in self.store.fixture["rooms"]})
        # B栋403 has one assigned and one closed ticket.
        self.assertEqual(rooms["B栋403"]["open_count"], 1)
        self.assertEqual(rooms["B栋403"]["status"], "repair")
        self.assertTrue(all(row["status"] == "normal" for room, row in rooms.items() if room != "B栋403"))
        self.assertNotIn("room_statuses", self.store.dashboard("resident"))
        self.assertNotIn("room_statuses", self.store.dashboard("worker"))

    def test_room_counts_repairs_and_completed_work_awaiting_review_separately(self):
        flat = self.store.for_room("B栋402")
        ordinary = flat.execute("create_ticket", {
            "title": "走廊灯不亮", "description": "门外灯不亮", "location": "B栋 公共区域",
        })["ticket"]
        urgent = flat.execute("create_ticket", {
            "title": "插座冒烟", "description": "卧室插座正在冒烟", "urgent": True,
        })["ticket"]

        def check(status, open_count, urgent_count, review_count):
            row = self.rooms()["B栋402"]
            self.assertEqual((row["status"], row["open_count"], row["urgent_count"], row["review_count"]),
                             (status, open_count, urgent_count, review_count))
            self.assertEqual(row["resident_id"], ordinary["resident"])

        check("urgent", 2, 1, 0)
        self.assertTrue(flat.action("manager", urgent["id"], "take")["ok"])
        check("urgent", 2, 1, 0)
        self.assertTrue(flat.action("manager", urgent["id"], "complete")["ok"])
        check("repair", 1, 0, 1)
        self.assertTrue(flat.action("manager", ordinary["id"], "take")["ok"])
        self.assertTrue(flat.action("manager", ordinary["id"], "complete")["ok"])
        check("normal", 0, 0, 2)
        self.assertTrue(flat.action("resident", urgent["id"], "reopen", note="仍有烟味")["ok"])
        check("urgent", 1, 1, 1)
        self.assertTrue(flat.action("manager", urgent["id"], "take")["ok"])
        self.assertTrue(flat.action("manager", urgent["id"], "complete")["ok"])
        check("normal", 0, 0, 2)
        self.assertTrue(flat.action("resident", urgent["id"], "confirm")["ok"])
        check("normal", 0, 0, 1)
        self.assertTrue(flat.action("resident", ordinary["id"], "confirm")["ok"])
        check("normal", 0, 0, 0)
        self.assertEqual(self.rooms()["B栋403"]["open_count"], 1)
