"""Persist room-owned conversations, their agent state, and retry-safe replies."""
from contextlib import closing, contextmanager
import json
import re
import sqlite3
import threading
from uuid import uuid4

from .agent import run_turn
from .domain import LEGACY_ROOM, room_request_key, timestamp
from .receipts import TOOL_TEXT, ground_reply


DEFAULT_TITLE = "新对话"
TITLE_LIMIT = 60
ROOM_LOCATION_PREFIX = re.compile(r"^【报修位置：[^】]+】\s*")


def _stored_reply(raw):
    reply = json.loads(raw)
    # Older model replies could echo a tool-result block as ordinary chat text.
    # Recover the displayed outcome from the saved trace on both reload and retry.
    if TOOL_TEXT.search(reply["reply"]):
        reply["reply"] = ground_reply(reply.get("trace", []), reply["reply"])
    return reply


class ConversationNotFound(LookupError):
    pass


class ChatLog:
    """Serialize conversation mutations with the existing per-room turn lock."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.room_locks = {}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_conversations (
                id TEXT PRIMARY KEY, room TEXT NOT NULL, title TEXT NOT NULL,
                title_locked INTEGER NOT NULL DEFAULT 0, is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS chat_default_room
                          ON chat_conversations(room) WHERE is_default=1""")
            db.execute("""CREATE INDEX IF NOT EXISTS chat_conversations_room
                          ON chat_conversations(room, updated_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_turns (
                seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                message TEXT NOT NULL, response TEXT NOT NULL, room TEXT NOT NULL,
                conversation_id TEXT NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT ''
            )""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(chat_turns)")}
            if "room" not in columns:
                db.execute("ALTER TABLE chat_turns ADD COLUMN room TEXT NOT NULL DEFAULT 'B栋403'")
            if "conversation_id" not in columns:
                db.execute("""ALTER TABLE chat_turns ADD COLUMN conversation_id
                              TEXT REFERENCES chat_conversations(id) ON DELETE CASCADE""")
                self._migrate_history(db)
            if "created_at" not in columns:
                db.execute("ALTER TABLE chat_turns ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            db.execute("""CREATE INDEX IF NOT EXISTS chat_turns_conversation_seq
                          ON chat_turns(conversation_id, seq)""")

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def _migrate_history(self, db):
        rooms = [row["room"] for row in db.execute("SELECT DISTINCT room FROM chat_turns")]
        can_link = "source_conversation_id" in {r["name"] for r in db.execute("PRAGMA table_info(tickets)")}
        for room in rooms:
            conversation_id = uuid4().hex
            db.execute("""INSERT INTO chat_conversations(id,room,title,title_locked,is_default,created_at,updated_at)
                          VALUES(?,?,'历史报修',1,1,'','')""", (conversation_id, room))
            db.execute("UPDATE chat_turns SET conversation_id=? WHERE room=?", (conversation_id, room))
            if not can_link:
                continue
            for row in db.execute("SELECT response FROM chat_turns WHERE room=? ORDER BY seq", (room,)):
                for call in json.loads(row["response"]).get("trace", []):
                    if call.get("tool") != "create_ticket" or call.get("result", {}).get("ok") is not True:
                        continue
                    ticket = call["result"].get("ticket") or {}
                    db.execute("""UPDATE tickets SET source_conversation_id=?
                                  WHERE id=? AND resident=? AND source_conversation_id=''""",
                               (conversation_id, ticket.get("id"), ticket.get("resident")))

    def _room_lock(self, room):
        with self.lock:
            return self.room_locks.setdefault(room, threading.Lock())

    @staticmethod
    def _summary(row):
        return {field: row[field] for field in ("id", "title", "created_at", "updated_at")} if row else None

    @staticmethod
    def _find(db, room, conversation_id):
        if conversation_id is None:
            return db.execute("SELECT * FROM chat_conversations WHERE room=? AND is_default=1", (room,)).fetchone()
        if not isinstance(conversation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", conversation_id):
            raise ConversationNotFound("找不到这条对话。")
        row = db.execute("SELECT * FROM chat_conversations WHERE id=? AND room=?", (conversation_id, room)).fetchone()
        if not row:
            raise ConversationNotFound("找不到这条对话。")
        return row

    @staticmethod
    def _create(db, room, *, default=False):
        conversation_id = uuid4().hex
        stamp = timestamp()
        db.execute("""INSERT INTO chat_conversations(id,room,title,is_default,created_at,updated_at)
                      VALUES(?,?,?,?,?,?)""", (conversation_id, room, DEFAULT_TITLE, int(default), stamp, stamp))
        return conversation_id

    def create(self, room):
        with self._connect() as db:
            conversation_id = self._create(db, room)
            return self._summary(self._find(db, room, conversation_id))

    def list(self, room):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM chat_conversations WHERE room=? ORDER BY updated_at DESC,rowid DESC",
                              (room,)).fetchall()
        return [self._summary(row) for row in rows]

    def rename(self, room, conversation_id, title):
        if not isinstance(conversation_id, str):
            raise ConversationNotFound("找不到这条对话。")
        if not isinstance(title, str) or not 0 < len(title.strip()) <= TITLE_LIMIT:
            raise ValueError(f"请输入 1 至 {TITLE_LIMIT} 字的对话名称。")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._find(db, room, conversation_id)
            db.execute("UPDATE chat_conversations SET title=?,title_locked=1 WHERE id=?",
                       (" ".join(title.split()), row["id"]))
            return self._summary(self._find(db, room, conversation_id))

    def delete(self, room, conversation_id):
        if not isinstance(conversation_id, str):
            raise ConversationNotFound("找不到这条对话。")
        with self._room_lock(room), self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._find(db, room, conversation_id)
            db.execute("DELETE FROM chat_conversations WHERE id=?", (row["id"],))

    @staticmethod
    def _messages(db, conversation_id, limit=None):
        if limit is None:
            rows = db.execute("""SELECT message,response,created_at FROM chat_turns
                                 WHERE conversation_id=? ORDER BY seq""", (conversation_id,)).fetchall()
        else:
            rows = db.execute("""SELECT message,response,created_at FROM chat_turns
                                 WHERE conversation_id=? ORDER BY seq DESC LIMIT ?""",
                              (conversation_id, limit)).fetchall()[::-1]
        messages = []
        for row in rows:
            reply = _stored_reply(row["response"])
            sent_at = {"created_at": row["created_at"]} if row["created_at"] else {}
            messages.append({"role": "user", "content": row["message"], **sent_at})
            messages.append({"role": "assistant", "content": reply["reply"], **sent_at,
                             **{k: reply[k] for k in ("trace", "mode", "context", "error") if k in reply}})
        return messages

    def detail(self, room, conversation_id=None, limit=None):
        with self._connect() as db:
            db.execute("BEGIN")
            row = self._find(db, room, conversation_id)
            return {"conversation": self._summary(row), "messages": self._messages(db, row["id"], limit) if row else []}

    def messages(self, limit=None, room=LEGACY_ROOM):
        return self.detail(room, limit=limit)["messages"]

    def respond(self, store, message, request_id, conversation_id=None):
        room = store.resident["location"]
        with self._room_lock(room):
            with self._connect() as db:
                if conversation_id is None:
                    db.execute("BEGIN IMMEDIATE")
                conversation = self._find(db, room, conversation_id)
                if conversation is None:
                    conversation = self._find(db, room, self._create(db, room, default=True))
                conversation_id = conversation["id"]
                scoped_id = f"{conversation_id}:{request_id}"
                # Imported transcripts keep their original receipts, including pre-upgrade retries.
                business_id = scoped_id if conversation["created_at"] else request_id
                row_key = room_request_key(room, scoped_id)
                legacy_key = room_request_key(room, business_id)
                row = db.execute("""SELECT message,response FROM chat_turns
                                    WHERE conversation_id=? AND request_id IN (?,?)""",
                                 (conversation_id, row_key, legacy_key)).fetchone()
                if row:
                    if row["message"] != message:
                        raise ValueError("相同请求编号不能用于另一条消息")
                    return {**_stored_reply(row["response"]), "conversation": self._summary(conversation)}
                history = self._messages(db, conversation_id, limit=24)
            result = run_turn(store.for_conversation(conversation_id), history, message, business_id)
            with self._connect() as db:
                stamp = timestamp()
                db.execute("""INSERT INTO chat_turns(request_id,message,response,room,conversation_id,created_at)
                              VALUES(?,?,?,?,?,?)""",
                           (row_key, message, json.dumps(result, ensure_ascii=False), room, conversation_id, stamp))
                title = " ".join(ROOM_LOCATION_PREFIX.sub("", message).split())
                title = (title[:28] + "…") if len(title) > 28 else (title or DEFAULT_TITLE)
                db.execute("""UPDATE chat_conversations SET updated_at=?,
                              title=CASE WHEN title_locked=0 AND title=? THEN ? ELSE title END,
                              title_locked=1 WHERE id=?""",
                           (stamp, DEFAULT_TITLE, title, conversation_id))
                saved = self._find(db, room, conversation_id)
            return {**result, "conversation": self._summary(saved)}
