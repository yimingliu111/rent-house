"""Conversation migration, ownership, isolation and work-order evidence."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from backend.conversation import ChatLog, ConversationNotFound
from tests.support import RepairCase, create, scripted


class ConversationTests(RepairCase):
    def setUp(self):
        super().setUp()
        self.room = self.store.resident["location"]
        self.log = ChatLog(self.path)

    def new(self):
        return self.log.create(self.room)["id"]

    def test_turns_and_retry_ids_are_independent_between_conversations(self):
        a, b = self.new(), self.new()
        with scripted("是完全冲不下去，还是下水慢？"):
            first = self.log.respond(self.store, "卫生间马桶堵了。", "turn", a)
        with scripted("你想报修哪个位置或设备？", "你是想说马桶的水位没有下降吗？") as model:
            alone = self.log.respond(self.store, "1", "turn", b)
            continued = self.log.respond(self.store, "1", "bad", a)
        first_context, second_context = (call.args[0] for call in model.call_args_list)
        self.assertFalse(any("马桶" in entry["content"] for entry in first_context[1:]))
        self.assertTrue(any("马桶" in entry["content"] for entry in second_context[1:]))
        self.assertIn("位置或设备", alone["reply"])
        self.assertIn("水位", continued["reply"])
        reopened = ChatLog(self.path)
        self.assertEqual(reopened.respond(self.store, "卫生间马桶堵了。", "turn", a), {
            **first, "conversation": reopened.detail(self.room, a)["conversation"]
        })
        self.assertEqual(reopened.detail(self.room, b)["messages"][0]["content"], "1")
        self.assertEqual(len(reopened.detail(self.room, a)["messages"]), 4)
        with self.assertRaises(ValueError):
            reopened.respond(self.store, "不同的正文", "turn", b)

    def test_rename_and_delete_keep_original_work_order_and_evidence(self):
        a = self.new()
        self.log.rename(self.room, a, "卧室窗户维修")
        report = "卧室窗框松动，关不上了，请登记给管家，先别上门。"
        with scripted(create("卧室窗框松动")):
            done = self.log.respond(self.store, report, "file", a)
        ticket = done["trace"][-1]["result"]["ticket"]
        self.assertEqual(ticket["source_conversation_id"], a)
        self.assertTrue(ticket["source_conversation_available"])
        self.assertEqual(done["conversation"]["title"], "卧室窗户维修")
        self.log.delete(self.room, a)
        self.assertEqual(ChatLog(self.path).list(self.room), [])
        with self.assertRaises(ConversationNotFound):
            self.log.respond(self.store, report, "file", a)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chat_turns").fetchone()[0], 0)
        saved = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": ticket["id"]})["records"][0]
        self.assertFalse(saved["source_conversation_available"])
        self.assertEqual(saved["assessment"], ticket["assessment"])
        self.assertIn("关不上了", saved["assessment"]["facts"])
        self.assertEqual(saved["assessment"]["basis"], self.store.fixture["fee_rules"]["F04"])

    def test_a_conversation_can_only_be_managed_from_its_own_room(self):
        a = self.new()
        other = self.store.for_room("B栋402")
        room = other.resident["location"]
        calls = (lambda: self.log.detail(room, a), lambda: self.log.rename(room, a, "无权限"),
                 lambda: self.log.delete(room, a), lambda: self.log.respond(other, "我想报修", "other", a))
        for call in calls:
            with self.assertRaises(ConversationNotFound):
                call()
        self.assertEqual(self.log.list(room), [])
        self.assertEqual(self.log.detail(self.room, a)["messages"], [])

    def test_duplicate_send_in_same_conversation_commits_a_single_receipt(self):
        a = self.new()
        report = "卧室窗框松动，关不上了，请登记给管家，先别上门。"
        with scripted(create(report)), ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: self.log.respond(self.store, report, "click", a), range(2))
        self.assertEqual(first, second)
        self.assertEqual(len(self.log.detail(self.room, a)["messages"]), 2)
        self.assertEqual(len([t for t in self.store.dashboard("resident")["tickets"]
                              if t["source_conversation_id"] == a]), 1)


class LegacyHistoryTests(RepairCase):
    def test_import_preserves_turn_order_receipts_and_work_order_source(self):
        ticket = self.store.execute("create_ticket", {"title": "卧室窗户", "description": "卧室窗户关不上"})["ticket"]
        previous = {"reply": "已登记 " + ticket["id"], "context": {"active_ticket": ticket["id"]},
                    "trace": [{"tool": "create_ticket", "result": {"ok": True, "ticket": ticket}}]}
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE chat_turns (seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                          message TEXT NOT NULL, response TEXT NOT NULL, room TEXT NOT NULL)""")
            db.executemany("INSERT INTO chat_turns(request_id,message,response,room) VALUES (?,?,?,?)", (
                ("backup-id", "卧室窗户关不上", json.dumps(previous), "B栋403"),
                ("later-id", "谢谢", json.dumps({"reply": "已保存。"}), "B栋403"),
                ("B栋402:backup-id", "其他房间", json.dumps({"reply": "其他回复"}), "B栋402"),
            ))
        log = ChatLog(self.path)
        migrated, = log.list("B栋403")
        self.assertEqual(migrated["title"], "历史报修")
        self.assertNotEqual(migrated["id"], log.list("B栋402")[0]["id"])
        history = log.detail("B栋403", migrated["id"])["messages"]
        self.assertEqual([turn["content"] for turn in history[::2]], ["卧室窗户关不上", "谢谢"])
        self.assertEqual(history[1]["context"], previous["context"])
        self.assertEqual(log.respond(self.store, "卧室窗户关不上", "backup-id")["reply"], previous["reply"])
        saved = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": ticket["id"]})["records"][0]
        self.assertEqual(saved["source_conversation_id"], migrated["id"])
        self.assertTrue(saved["source_conversation_available"])
        log.delete("B栋403", migrated["id"])
        self.assertEqual(ChatLog(self.path).list("B栋403"), [])
        self.assertEqual(log.messages(room="B栋402")[0]["content"], "其他房间")
