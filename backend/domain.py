"""Apartment repair tools. Each write and its event / retry receipt commit together."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager, nullcontext
from copy import copy
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock

from . import assessment, booking, completion, equipment, outages, roster
from .tool_schemas import CATEGORIES

FIXTURES = Path(__file__).with_name("fixtures.json")
MANAGER = "陈管家"
DEMO_WORKER = "W01"
NO_VISIT_NOTICE = "未经租客同意不得入户"
# This room's original receipts predate room prefixes.
LEGACY_ROOM = "B栋403"


def room_request_key(room, request_id):
    return request_id if not request_id or room == LEGACY_ROOM else f"{room}:{request_id}"


class DomainError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def retain_entry_restriction(constraints, no_visit):
    if not isinstance(no_visit, bool):
        raise DomainError("invalid_field", "no_visit 必须是布尔值。")
    if not no_visit or NO_VISIT_NOTICE in constraints:
        return constraints
    return "；".join(filter(None, [constraints, NO_VISIT_NOTICE]))


def now():
    return datetime.now(booking.TZ)


def timestamp():
    return now().isoformat(timespec="seconds")


def text_field(value, name, required=False, limit=3000):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit:
        raise DomainError("invalid_field", f"{name}必须是长度不超过 {limit} 的文本。")
    value = value.strip()
    if required and not value:
        raise DomainError("missing_field", f"请提供{name}。")
    return value


def category_key(raw):
    value = text_field(raw, "工种", limit=50).lower()
    return next((key for key, aliases in CATEGORIES.items() if value == key or value in aliases), "general")


def proposed_slots(hours, start=None):
    start = start or now()
    slots = []
    for offset in range(3):
        date = (start + timedelta(days=offset)).strftime("%Y-%m-%d")
        for hour in hours:
            slot = f"{date} {hour}"
            if slot > start.strftime("%Y-%m-%d %H:%M"):
                slots.append(slot)
    return slots


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.roster_port = None
        self.source_conversation_id = ""
        self._memory_db = None
        self._connection_lock = nullcontext()
        if self.path == ":memory:":
            # Room views share this connection and lock. File databases use SQLite's own locks.
            self._memory_db = sqlite3.connect(":memory:", check_same_thread=False)
            self._connection_lock = Lock()
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.fixture = json.loads(FIXTURES.read_text(encoding="utf-8"))
        self.resident = next(room for room in self.fixture["rooms"] if room["location"] == self.fixture["default_room"])
        self.workers = {w["id"]: w for w in self.fixture["workers"]}
        self._initialize()

    def for_room(self, room):
        if not room or room == self.resident["location"]:
            return self
        resident = next((r for r in self.fixture["rooms"] if r["location"] == room), None)
        if not resident:
            raise DomainError("invalid_room", "未找到所选演示房源。")
        view = copy(self)
        view.resident = resident
        return view

    def room_devices(self):
        return [d for d in self.fixture["devices"] if d["room"] == self.resident["location"]]

    def for_conversation(self, conversation_id):
        view = copy(self)
        view.source_conversation_id = conversation_id
        return view

    def set_duty(self, role, worker_id, available):
        if role != "manager" or not isinstance(worker_id, str) or worker_id not in self.workers or not isinstance(available, bool):
            raise DomainError("invalid_duty", "请选择管家身份、有效师傅和在岗状态。")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO duty VALUES(?,?)", (worker_id, int(available)))
            moved, pending = (0, 0) if available else self._reassign_on_leave(db, worker_id)
        return {"ok": True, "reassigned": moved, "pending": pending}

    def _reassign_on_leave(self, db, worker_id):
        due = now().strftime("%Y-%m-%d %H:%M")
        jobs = db.execute(
            "SELECT id,resident FROM tickets WHERE worker_id=? AND status='assigned' AND slot>? ORDER BY slot",
            (worker_id, due),
        ).fetchall()
        rooms = {r["id"]: r["location"] for r in self.fixture["rooms"]}
        old_name = self.workers[worker_id]["name"]
        reassigned = waiting = 0
        for row in jobs:
            room = self.for_room(rooms.get(row["resident"]))
            tid = row["id"]
            item = room._ticket(db, tid)
            record = item["assessment"] or assessment.assess(room.fixture, room.room_devices(),
                                                            item["description"], item["location"], due[:10])
            allow = record.setdefault("allow_backup", not booking.named_workers(record["facts"], self.workers))
            available = {w["id"] for w in room._available(db, item["category"], item["slot"], tid)}
            replacement = self._backup_worker(worker_id, available) if allow else None
            if replacement:
                worker = self.workers[replacement]
                note = f"{old_name}请假，已改派同技能的{worker['name']}，保留 {item['slot']} 上门时段。"
                db.execute("UPDATE tickets SET worker_id=?,assignee=? WHERE id=?", (replacement, worker["name"], tid))
                reassigned += 1
            else:
                note = f"{old_name}请假，原上门时段 {item['slot']} 已释放，交管家重新协调。"
                db.execute("UPDATE tickets SET status='pending',worker_id='',slot='',assignee='管家调度队列' WHERE id=?",
                           (tid,))
                waiting += 1
            record["dispatch"] = note
            self._save_assessment(db, tid, record)
            self._event(db, tid, note)
        return reassigned, waiting

    def _backup_worker(self, primary, available):
        if primary not in self.workers:
            return None
        paired = self.workers[primary].get("backup_for")
        if paired in available:
            return paired
        return next((w["id"] for w in self.workers.values() if w.get("backup_for") == primary and w["id"] in available),
                    None)

    @contextmanager
    def _connect(self):
        with self._connection_lock:
            connection = (nullcontext(self._memory_db) if self._memory_db is not None
                          else closing(sqlite3.connect(self.path, timeout=10)))
            with connection as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                yield db

    def _initialize(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tickets (
                    id TEXT PRIMARY KEY, resident TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
                    category TEXT NOT NULL, location TEXT NOT NULL, constraints_text TEXT NOT NULL DEFAULT '',
                    priority TEXT NOT NULL DEFAULT 'normal', status TEXT NOT NULL, worker_id TEXT DEFAULT '',
                    assignee TEXT NOT NULL, slot TEXT NOT NULL DEFAULT '', incident_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    source_conversation_id TEXT NOT NULL DEFAULT ''
                );
                CREATE UNIQUE INDEX IF NOT EXISTS booked_slots ON tickets(worker_id,slot)
                    WHERE worker_id != '' AND slot != '' AND status IN ('assigned','accepted');
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id),
                    time TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, ticket_id TEXT NOT NULL,
                    result TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assessments (
                    ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS duty (worker_id TEXT PRIMARY KEY, available INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS fixture_versions (version INTEGER PRIMARY KEY);
            """ + outages.SCHEMA + completion.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            completion.migrate(db)
            if "source_conversation_id" not in {r["name"] for r in db.execute("PRAGMA table_info(tickets)")}:
                db.execute("ALTER TABLE tickets ADD COLUMN source_conversation_id TEXT NOT NULL DEFAULT ''")
            if db.execute("SELECT 1 FROM fixture_versions WHERE version=1").fetchone():
                return
            db.execute("INSERT INTO fixture_versions VALUES(1)")
            day = (now() + timedelta(days=1)).strftime("%Y-%m-%d")
            self._insert(
                db,
                "R-1001",
                "厨房龙头渗水",
                "关闭龙头后接头处仍有少量水滴，已确认附近没有电器。",
                "plumbing",
                self.resident["location"] + " 厨房",
                "请上门前联系",
                "assigned",
                self.workers[DEMO_WORKER]["name"],
                worker_id=DEMO_WORKER,
                slot=day + " 09:00",
                event="已提交报修，已派给张师傅，等待接单。",
            )
            seeded = self._ticket(db, "R-1001")
            record = assessment.assess(self.fixture, self.room_devices(), seeded["description"],
                                       seeded["location"], seeded["created_at"][:10])
            record["dispatch"] = f"模拟初始排班，张师傅（水电维修）负责 {seeded['slot']}。"
            self._save_assessment(db, seeded["id"], record)
            self._insert(
                db,
                "R-1002",
                "走廊顶灯更换",
                "四楼东侧走廊灯具已修复，住户已确认恢复。",
                "electrical",
                "B栋四楼东侧走廊",
                "",
                "closed",
                "张师傅",
                worker_id=DEMO_WORKER,
                event="住户已确认照明恢复，工单已关闭。",
            )

    def _insert(
        self,
        db,
        ticket_id,
        title,
        description,
        category,
        location,
        constraints,
        status,
        assignee,
        worker_id="",
        slot="",
        incident_id="",
        priority="normal",
        event="已记录报修。",
    ):
        stamp = timestamp()
        db.execute(
            """INSERT INTO tickets(id,resident,title,description,category,location,constraints_text,
                   status,assignee,worker_id,slot,incident_id,priority,created_at,updated_at,source_conversation_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ticket_id,
                self.resident["id"],
                title,
                description,
                category,
                location,
                constraints,
                status,
                assignee,
                worker_id,
                slot,
                incident_id,
                priority,
                stamp,
                stamp,
                self.source_conversation_id,
            ),
        )
        self._event(db, ticket_id, event)

    def _event(self, db, ticket_id, note):
        stamp = timestamp()
        db.execute("INSERT INTO events(ticket_id,time,text) VALUES (?,?,?)", (ticket_id, stamp, note))
        db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (stamp, ticket_id))

    def _ticket(self, db, ticket_id, role="resident", worker_id=DEMO_WORKER):
        row = db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if (
            not row
            or (role == "resident" and row["resident"] != self.resident["id"])
            or (role == "worker" and row["worker_id"] != worker_id)
        ):
            raise DomainError("not_found", "没有可访问的对应工单。")
        item = dict(row)
        item["constraints"] = item.pop("constraints_text")
        if role == "resident" and item["source_conversation_id"]:
            item["source_conversation_available"] = bool(db.execute(
                "SELECT 1 FROM chat_conversations WHERE id=? AND room=?",
                (item["source_conversation_id"], self.resident["location"]),
            ).fetchone())
        item["events"] = [
            dict(e)
            for e in db.execute("SELECT time,text FROM events WHERE ticket_id=? ORDER BY seq", (ticket_id,))
        ]
        saved = db.execute("SELECT payload FROM assessments WHERE ticket_id=?", (ticket_id,)).fetchone()
        item["assessment"] = json.loads(saved[0]) if saved else None
        reports = completion.reports_for(db, ticket_id)
        if reports:
            item["repair_reports"] = reports
        actions = []
        if role == "manager":
            if item["priority"] == "urgent" and item["assignee"] in {outages.EMERGENCY_QUEUE, outages.REPAIR_TEAM}:
                # The building alert owns this repair. Its linked room reports move together.
                pass
            elif item["status"] in ("pending", "urgent"):
                actions = ["take"]
            elif item["worker_id"] and item["status"] == "assigned":
                actions = ["record_accept"]
            elif item["worker_id"] and item["status"] == "accepted":
                actions = ["record_complete"]
            elif item["status"] == "accepted" and item["assignee"] == MANAGER:
                actions = ["complete"]
        elif role == "worker" and item["worker_id"] == worker_id:
            if item["status"] == "assigned":
                actions = ["accept"]
            elif item["status"] == "accepted":
                actions = ["complete"]
        elif role == "resident" and item["status"] == "review":
            actions = ["confirm", "reopen"]
        if item["priority"] != "urgent":
            fee_state = (item["assessment"] or {}).get("fee_state")
            if fee_state == "awaiting":
                actions = ["accept_fee"] if role == "resident" else []
            elif fee_state == "disputed":
                actions = ["waive_fee"] if role == "manager" else []
        if role == "manager":
            if "record_complete" in actions or "complete" in actions:
                actions.append("share_completion")
            if reports and reports[0]["stage"] == "review":
                actions.append("set_responsibility")
        elif role == "resident" and reports and completion.can_respond(reports[0], "resident"):
            actions.append("responsibility_response")
        item["actions"] = actions
        return item

    def local_roster(self, category, slot):
        with self._connect() as db:
            db.execute("BEGIN")
            return {"ok": True, "workers": self._available(db, category_key(category), slot)}

    def _schedule(self, db, start, ignore_ticket=""):
        reserved = {
            (r["worker_id"], r["slot"]): r["id"]
            for r in db.execute(
                "SELECT id,worker_id,slot FROM tickets WHERE status IN ('assigned','accepted') AND id<>?",
                (ignore_ticket,),
            )
        }
        absent = {r[0] for r in db.execute("SELECT worker_id FROM duty WHERE available=0")}
        schedule = []
        for worker in self.workers.values():
            available = worker["id"] not in absent
            slots = []
            for stamp in proposed_slots(worker["hours"], start):
                ticket = reserved.get((worker["id"], stamp))
                state = "booked" if ticket else "available" if available else "leave"
                slots.append({"time": stamp, "state": state, "ticket_id": ticket})
            schedule.append(dict(worker, available=available, slots=slots))
        return schedule

    def _available(self, db, category, slot="", ignore_ticket=""):
        out = []
        for worker in sorted(self._schedule(db, now(), ignore_ticket), key=lambda w: bool(w.get("backup_for"))):
            if not worker["available"] or (category and category not in worker["skills"]):
                continue
            if worker["building"] != self.resident["building"]:
                continue
            slots = [s["time"] for s in worker["slots"] if s["state"] == "available" and (not slot or slot == s["time"])]
            if slots:
                out.append(dict(worker, slots=slots))
        return out

    def reference_data(self, role):
        if role != "manager":
            raise DomainError("forbidden", "仅管理员可查看整栋业务资料。")
        stamp = now()
        day = stamp.date().isoformat()
        with self._connect() as db:
            db.execute("BEGIN")
            return {
                "as_of": stamp.isoformat(timespec="seconds"),
                "rooms": sorted(r["location"] for r in self.fixture["rooms"]),
                "devices": [dict(d, warranty=equipment.warranty_on(d, day)) for d in self.fixture["devices"]],
                "manuals": self.fixture["manuals"], "fee_rules": self.fixture["fee_rules"],
                "roster": self._schedule(db, stamp), "scenarios": self.fixture["scenarios"],
            }

    def _incidents(self, db):
        building = self.resident["building"]
        recent = (now() - timedelta(days=1)).isoformat(timespec="seconds")
        alerts = [outages.payload(db, row) for row in outages.entries(db, building)
                  if row["state"] != "resolved" or row["resolved_at"] >= recent]
        return alerts + [r for r in self.fixture["public_incidents"] if r["location"] == building]

    def _validate_persona(self, role, worker_id):
        if role not in ("resident", "worker", "manager"):
            raise DomainError("invalid_role", "未知的演示角色。")
        if role == "worker" and (not isinstance(worker_id, str) or worker_id not in self.workers):
            raise DomainError("invalid_worker", "未知的演示师傅。")

    def _room_statuses(self, tickets):
        rooms = {
            r["id"]: {"room": r["location"], "resident_id": r["id"], "status": "normal",
                      "open_count": 0, "urgent_count": 0, "review_count": 0}
            for r in self.fixture["rooms"]
        }
        for ticket in tickets:
            room = rooms.get(ticket["resident"])
            if room is None or ticket["status"] == "closed":
                continue
            if ticket["status"] == "review":
                room["review_count"] += 1
                continue
            room["open_count"] += 1
            if ticket["priority"] == "urgent" or ticket["status"] == "urgent":
                room["urgent_count"] += 1
            room["status"] = "urgent" if room["urgent_count"] else "repair"
        return list(rooms.values())

    def dashboard(self, role, worker_id=DEMO_WORKER):
        self._validate_persona(role, worker_id)
        with self._connect() as db:
            db.execute("BEGIN")
            filters, params = {
                "resident": ("WHERE resident=?", (self.resident["id"],)),
                "worker": ("WHERE worker_id=?", (worker_id,)),
                "manager": ("", ()),
            }[role]
            ids = db.execute(
                "SELECT id FROM tickets " + filters + " ORDER BY updated_at DESC,rowid DESC", params
            ).fetchall()
            absent = {r[0] for r in db.execute("SELECT worker_id FROM duty WHERE available=0")}
            dashboard = {
                "rooms": [r["location"] for r in self.fixture["rooms"]],
                "devices": self.room_devices(),
                "fee_rules": self.fixture["fee_rules"],
                "tickets": [self._ticket(db, r[0], role, worker_id) for r in ids],
                "worker_id": worker_id if role == "worker" else None,
                "worker_directory": [
                    {"id": w["id"], "name": w["name"], "skill": w["skill"], "role": "worker",
                     "available": w["id"] not in absent}
                    for w in self.workers.values()
                ],
                "workers": self._available(db, ""),
                "public_incidents": self._incidents(db),
                "resident": dict(self.resident),
            }
            if role == "manager":
                dashboard["room_statuses"] = self._room_statuses(dashboard["tickets"])
                cutoff = (now() - timedelta(days=1)).isoformat(timespec="seconds")
                rooms = {r["id"]: r["location"] for r in self.fixture["rooms"]}
                alerts = [outages.payload(db, row, manager=True) for row in outages.entries(db)
                          if row["state"] != "resolved" or row["resolved_at"] >= cutoff]
                for alert in alerts:
                    alert["rooms"] = sorted(rooms[id_] for id_ in alert.pop("reported_residents") if id_ in rooms)
                dashboard["building_alerts"] = alerts
            return dashboard

    def _receipt_key(self, key):
        return room_request_key(self.resident["location"], key)

    def execute(self, name, args, request_id="", *, dispatch=None):
        if not isinstance(args, dict):
            return {"ok": False, "code": "invalid_args", "error": "工具参数应为对象。"}
        try:
            if name == "find_workers":
                category = category_key(args.get("category"))
                slot = text_field(args.get("slot"), "时段")
                if self.roster_port is not None:
                    return roster.fetch(self.roster_port, self.resident["location"], category, slot)
                return self.local_roster(category, slot)
            with self._connect() as db:
                if name == "lookup_records":
                    db.execute("BEGIN")
                    return self._lookup(db, args)
                if name not in {"create_ticket", "update_ticket"}:
                    raise DomainError("unknown_tool", "未知工具。")
                db.execute("BEGIN IMMEDIATE")
                request_id = self._receipt_key(text_field(request_id, "请求编号", limit=300))
                intent = [name, args] if dispatch is None else [name, args, "earliest"]
                fingerprint = hashlib.sha256(json.dumps(intent, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if request_id:
                    saved = db.execute(
                        """SELECT r.fingerprint,r.result,t.resident FROM receipts r
                           JOIN tickets t ON t.id=r.ticket_id WHERE r.request_id=?""", (request_id,)
                    ).fetchone()
                    if saved:
                        if saved["resident"] != self.resident["id"] or saved["fingerprint"] != fingerprint:
                            raise DomainError("request_conflict", "该请求编号已用于另一项操作。")
                        return json.loads(saved["result"])
                ticket_id = self._create(db, args, dispatch) if name == "create_ticket" else self._update(db, args, dispatch)
                result = {"ok": True, "ticket": self._ticket(db, ticket_id)}
                if request_id:
                    db.execute(
                        "INSERT INTO receipts VALUES(?,?,?,?)",
                        (request_id, fingerprint, ticket_id, json.dumps(result, ensure_ascii=False)),
                    )
                return result
        except DomainError as exc:
            return {"ok": False, "code": exc.code, "error": str(exc)}
        except sqlite3.IntegrityError:
            return {"ok": False, "code": "write_conflict", "error": "写入冲突，原有记录已保留，请重新查询。"}

    def _lookup(self, db, a):
        kind = text_field(a.get("kind"), "记录类型", True)
        if kind == "tickets":
            t_id = text_field(a.get("ticket_id"), "工单号")
            key = self._receipt_key(text_field(a.get("request_id"), "请求编号"))
            if key:
                receipt = db.execute("SELECT ticket_id FROM receipts WHERE request_id=?", (key,)).fetchone()
                if not receipt or (t_id and t_id != receipt[0]):
                    return {"ok": True, "records": []}
                t_id = receipt[0]
            if t_id:
                try:
                    rows = [self._ticket(db, t_id)]
                except DomainError:
                    rows = []
            else:
                ids = db.execute(
                    "SELECT id FROM tickets WHERE resident=? ORDER BY updated_at DESC,rowid DESC",
                    (self.resident["id"],),
                ).fetchall()
                rows = [self._ticket(db, r[0]) for r in ids]
        elif kind == "devices":
            today = now().date().isoformat()
            rows = [dict(d, warranty=equipment.warranty_on(d, today)) for d in self.room_devices()]
        elif kind == "incidents":
            rows = self._incidents(db)
        elif kind == "manuals":
            model = text_field(a.get("model"), "设备型号", True)
            rows = [r for r in self.fixture["manuals"] if r["model"].casefold() == model.casefold()]
        else:
            raise DomainError("invalid_kind", "未知记录类型。")
        query = text_field(a.get("query"), "关键词").casefold()
        if query:
            rows = [
                r
                for r in rows
                if any(
                    query in str(v).casefold()
                    for k, v in r.items()
                    if k
                    in (
                        "id",
                        "title",
                        "description",
                        "name",
                        "model",
                        "location",
                        "text",
                        "code",
                        "query",
                        "category", "aliases", "area",
                    )
                )
            ]
        return {"ok": True, "records": rows}

    def _incident(self, db, incident_id, category, facts):
        found = next(
            (r for r in self._incidents(db) if r["id"] == incident_id
             and r["status"] in {"confirmed", "alert", "responding"}), None
        )
        if not found or category not in (found["category"], "general"):
            raise DomainError("incident_mismatch", "公共事件与本栋及报修工种不匹配。")
        if found.get("kind"):
            relevant = outages.reported_kind(facts) == found["kind"]
        else:
            relevant = any(term in facts for term in found.get("matches", []))
        if not relevant:
            raise DomainError("incident_mismatch", "现有事实没有指向该公共设施，请核实后再关联。")
        return found

    def _book(self, db, category, worker_id, slot, record, ignore_ticket=""):
        if record.get("equipment_status") in {"ambiguous", "conflict", "unlisted"}:
            raise DomainError("equipment_unverified", "设备尚未核实，请先补充位置或型号，由管家核对后再预约。")
        asset = record.get("asset")
        if asset and asset["category"] != category:
            raise DomainError("trade_mismatch", "台账设备与所选工种不符，请按设备工种重新查询排班。")
        if category == "lock":
            raise DomainError("verification_required", "门锁维修需要管家先核验身份。")
        if category == "handyman" and equipment.dispatch_category(
            record.get("equipment_status"), asset, record["facts"]
        ) != "handyman":
            raise DomainError("trade_mismatch", "综合维修师傅仅处理已核实的家具、门窗五金等小修。")
        if not worker_id or not slot:
            raise DomainError("incomplete_booking", "派单需要同时指定师傅和时段。")
        available = {w["id"] for w in self._available(db, category, slot, ignore_ticket)}
        selected = worker_id if worker_id in available else None
        if not selected and record.get("allow_backup"):
            selected = self._backup_worker(worker_id, available)
        if not selected:
            raise DomainError("slot_conflict", "该师傅、工种或时段不可用，请重新查询。")
        worker = self.workers[selected]
        reason = f"{worker['name']}具备{worker['skill']}资质，排班核实可接 {slot}。"
        primary = worker_id if selected != worker_id else worker.get("backup_for")
        if primary and primary not in available:
            reason += f"首选{self.workers[primary]['name']}该时段不可用，已匹配同技能备班。"
        return selected, worker["name"], reason

    def _book_from_plan(self, db, category, record, dispatch, ignore_ticket=""):
        if not dispatch.options:
            return None
        if equipment.dispatch_category(record.get("equipment_status"), record.get("asset"), record["facts"]) != category:
            return None
        available = {(w["id"], slot) for w in self._available(db, category, ignore_ticket=ignore_ticket)
                     for slot in w["slots"]}
        selected = next((pair for pair in dispatch.options if pair in available), None)
        if selected is None:
            return None
        worker, slot = selected
        worker, owner, reason = self._book(db, category, worker, slot, record, ignore_ticket)
        return worker, slot, owner, "按租客授权自动选择最早可用班次。" + reason

    def _create(self, db, a, dispatch=None):
        title = text_field(a.get("title"), "标题", True, 160)
        description = text_field(a.get("description"), "故障现象", True)
        category = category_key(a.get("category"))
        location = text_field(a.get("location"), "位置", limit=160) or self.resident["location"]
        for building in re.findall(r"([A-Za-z0-9一二三四五六七八九十]+)\s*[栋幢座]", location):
            if building.upper() != self.resident["building"][:-1]:
                raise DomainError("location_mismatch", "当前住户仅能为关联房间和本栋公共区域报修。")
        room_numbers = re.findall(
            r"(?:[栋幢座楼层]\s*|房间\s*|^)(\d{3,5})(?!\d)|(?<!\d)(\d{3,5})\s*(?:室|号房)", location
        )
        own_room = re.search(r"\d+$", self.resident["location"])[0]
        if any((after_label or before_label) != own_room for after_label, before_label in room_numbers):
            raise DomainError("location_mismatch", "该房间与当前住户不匹配。")
        no_visit = a.get("no_visit", False)
        constraints = retain_entry_restriction(text_field(a.get("constraints"), "租客约束"), no_visit)
        worker = text_field(a.get("worker_id"), "师傅编号")
        slot = text_field(a.get("slot"), "时段")
        incident_id = text_field(a.get("incident_id"), "公共事件编号")
        urgent = a.get("urgent", False)
        if not isinstance(urgent, bool):
            raise DomainError("invalid_field", "urgent 必须是布尔值。")
        status, owner, event = "pending", "管家调度队列", "已受理，等待管家调度。"
        facts = text_field(a.get("observations"), "取证摘要") or description
        outage_kind = outages.reported_kind(facts) if not urgent else None
        stamp = now()
        if outage_kind and incident_id:
            self._incident(db, incident_id, category, facts)
        if outage_kind:
            building = self.resident["building"]
            existing = outages.open_report(db, self.resident["id"], building, outage_kind)
            if existing:
                tid = existing["id"]
                item = self._ticket(db, tid)
                restriction = retain_entry_restriction(item["constraints"], no_visit)
                db.execute("UPDATE tickets SET constraints_text=? WHERE id=?", (restriction, tid))
                record = item["assessment"]
                record["facts"] += "；本户补充：" + facts
                self._save_assessment(db, tid, record)
                self._event(db, tid, "本户补充公共设施报修：" + facts)
                self._record_outage(db, tid, outage_kind, stamp)
                return tid
            category = outages.KINDS[outage_kind][2]
            owner, event = outages.QUEUE, "已登记本户报修，等待管家核实公共设施影响范围。"
            worker = slot = incident_id = ""
            location = self.resident["location"]
        if outage_kind:
            record = assessment.assess_outage(self.fixture, facts, stamp.date().isoformat())
        else:
            record = assessment.assess(self.fixture, self.room_devices(), facts, location, stamp.date().isoformat())
            if record["asset"] and (category == "general" or not (worker or slot)):
                category = record["asset"]["category"]
            elif record["equipment_status"] == "unlisted":
                category = equipment.unlisted_trade(facts)
            elif record["equipment_status"] == "inapplicable":
                category = equipment.dispatch_category(record["equipment_status"], None, facts) or category
            if a.get("schedule_note") and not worker and not urgent:
                record["dispatch"] = text_field(a["schedule_note"], "排班核对")
        if urgent:
            status, owner, event, worker, slot, incident_id = (
                "urgent",
                "紧急值班队列",
                "险情已升级到紧急值班队列。",
                "",
                "",
                "",
            )
        elif record["fee_state"] == "awaiting":
            owner, event = "租客费用确认", "已暂停派单，等待租客确认模拟自费维修 80 元。"
            worker, slot, incident_id = "", "", ""
        elif incident_id:
            self._incident(db, incident_id, category, facts if a.get("observations") else title + " " + description)
            if worker or slot:
                raise DomainError("conflicting_action", "关联公共事件和派上门单须分别判断。")
            owner, event = "公共设施跟进队列", f"已关联本栋公共事件 {incident_id}，等待物业更新。"
        elif dispatch is not None and not outage_kind:
            if no_visit:
                raise DomainError("visit_not_allowed", "租客已限制入户，不能直接预约上门。")
            record["allow_backup"] = not booking.named_workers(facts, self.workers)
            planned = self._book_from_plan(db, category, record, dispatch)
            if planned:
                worker, slot, owner, record["dispatch"] = planned
                status, event = "assigned", f"已派给{owner}，预约 {slot}，等待师傅接单。"
            elif dispatch.required:
                raise DomainError("slot_conflict", dispatch.fallback or "该时段已不可用，请选择其他时间。")
            else:
                record["dispatch"] = dispatch.fallback or "可用班次已变更，交管家调度。"
        elif worker or slot:
            if no_visit:
                raise DomainError("visit_not_allowed", "租客已限制入户，不能直接预约上门。")
            record["allow_backup"] = a.get("allow_backup", not booking.named_workers(facts, self.workers))
            if not isinstance(record["allow_backup"], bool):
                raise DomainError("invalid_field", "allow_backup 必须是布尔值。")
            worker, owner, record["dispatch"] = self._book(db, category, worker, slot, record)
            status, event = "assigned", f"已派给{owner}，预约 {slot}，等待师傅接单。"
        elif category == "lock":
            owner, event = "管家核验队列", "已转交值班管家进行身份与房间关联核验。"
        event += f" 费用初判为{record['payer']}（{record['rule']}）。"
        if record.get("dispatch"):
            event += " " + record["dispatch"]
        ticket_id = "R-" + uuid.uuid4().hex[:10].upper()
        self._insert(
            db,
            ticket_id,
            title,
            description,
            category,
            location,
            constraints,
            status,
            owner,
            worker,
            slot,
            incident_id,
            "urgent" if urgent else "normal",
            event,
        )
        self._save_assessment(db, ticket_id, record)
        if outage_kind:
            self._record_outage(db, ticket_id, outage_kind, stamp)
        return ticket_id

    def _record_outage(self, db, ticket_id, kind, stamp):
        alert, to_link = outages.record(db, ticket_id, self.resident["building"], kind, stamp)
        if alert is None:
            return
        queue = outages.REPAIR_TEAM if alert["state"] == "responding" else outages.EMERGENCY_QUEUE
        for tid in to_link:
            db.execute("""UPDATE tickets SET incident_id=?,priority='urgent',status='urgent',
                          assignee=?,worker_id='',slot='' WHERE id=?""", (alert["id"], queue, tid))
            self._event(db, tid, "已关联楼栋紧急检修告警 " + alert["id"] + "，由物业统一处理。")

    def incident_action(self, role, incident_id, action):
        if role != "manager":
            return {"ok": False, "code": "forbidden", "error": "仅管理员可处理楼栋告警。"}
        if not isinstance(incident_id, str) or not outages.ID.fullmatch(incident_id) or action not in ("acknowledge", "resolve"):
            return {"ok": False, "code": "invalid_action", "error": "告警编号或动作无效。"}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM building_outages WHERE id=?", (incident_id,)).fetchone()
            if not row:
                return {"ok": False, "code": "not_found", "error": "未找到楼栋告警。"}
            before, after, column = (("alert", "responding", "acknowledged_at") if action == "acknowledge"
                                     else ("responding", "resolved", "resolved_at"))
            if row["state"] == after:
                return {"ok": True, "incident": outages.payload(db, row, manager=True)}
            if row["state"] != before:
                return {"ok": False, "code": "invalid_state", "error": "请刷新告警，按当前状态操作。"}
            db.execute(f"UPDATE building_outages SET state=?,{column}=? WHERE id=?", (after, timestamp(), incident_id))
            linked = db.execute("SELECT id FROM tickets WHERE incident_id=? AND status='urgent'", (incident_id,)).fetchall()
            for order in linked:
                tid = order["id"]
                if after == "responding":
                    db.execute("UPDATE tickets SET assignee=? WHERE id=?", (outages.REPAIR_TEAM, tid))
                    self._event(db, tid, "物业已接手楼栋紧急检修 " + incident_id + "。")
                else:
                    db.execute("UPDATE tickets SET status='review',priority='normal',assignee=? WHERE id=?",
                               (outages.REPAIR_TEAM, tid))
                    self._event(db, tid, "物业已登记公共设施恢复，等待租客核对本户情况。")
            row = db.execute("SELECT * FROM building_outages WHERE id=?", (incident_id,)).fetchone()
            return {"ok": True, "incident": outages.payload(db, row, manager=True)}

    def _save_assessment(self, db, tid, record):
        db.execute("INSERT OR REPLACE INTO assessments VALUES(?,?)", (tid, json.dumps(record, ensure_ascii=False)))

    def _return_for_repair(self, db, item, note, no_visit=False):
        if item["status"] != "review":
            raise DomainError("invalid_state", "只有待租客确认的工单可以申请继续维修。")
        feedback = text_field(note, "仍需维修的情况", required=True)
        status, queue = (
            ("urgent", "紧急值班队列") if item["priority"] == "urgent" else ("pending", "管家调度队列")
        )
        if db.execute("SELECT 1 FROM outage_reports WHERE ticket_id=?", (item["id"],)).fetchone():
            status, queue = "pending", outages.QUEUE
        # A completed visit released its slot. Keep the history and constraints but
        # never re-reserve that appointment when a resident disputes the outcome.
        db.execute(
            "UPDATE tickets SET status=?,assignee=?,worker_id='',slot='',constraints_text=? WHERE id=?",
            (status, queue, retain_entry_restriction(item["constraints"], no_visit), item["id"]),
        )
        return f"租客反馈仍需维修：{feedback}。原工单已转回{queue}继续处理。"

    def _append_report(self, db, item, note, no_visit):
        tid = item["id"]
        if not note:
            raise DomainError("missing_note", "请提供新增情况。")
        constraints = retain_entry_restriction(item["constraints"], no_visit)
        if constraints != item["constraints"]:
            db.execute("UPDATE tickets SET constraints_text=? WHERE id=?", (constraints, tid))
        old = item["assessment"] or {}
        if db.execute("SELECT 1 FROM outage_reports WHERE ticket_id=?", (tid,)).fetchone():
            record = {**old, "facts": old.get("facts", item["description"]) + "；补充：" + note}
        else:
            record = assessment.supplement(self.fixture, self.room_devices(), item, note, now().date().isoformat())
        event = "租客补充：" + note
        asset = record.get("asset")
        if asset and not item["incident_id"]:
            db.execute("UPDATE tickets SET category=?,location=? WHERE id=?", (asset["category"], asset["location"], tid))
        if record["payer"] != old.get("payer") or record["rule"] != old.get("rule"):
            if old:
                event += f"。原判为{old['payer']}（{old['rule']}）"
            event += "。费用复核：" + record["payer"] + "（" + record["rule"] + "）。"
        fee_queue = {"awaiting": "租客费用确认", "disputed": "管家费用复核"}.get(record.get("fee_state"))
        paused_queue = fee_queue
        if item["worker_id"] and item["status"] in {"assigned", "accepted"}:
            asset_changed = (
                record["equipment_status"] in {"ambiguous", "unlisted", "conflict"}
                or (old.get("asset") and asset and old["asset"]["id"] != asset["id"])
            )
            if asset_changed or no_visit:
                paused_queue = fee_queue or "管家调度队列"
                event += ("。补充的设备信息改变了派单依据，交管家核对。" if asset_changed
                          else "。租客要求暂停入户。")
            if paused_queue and item["slot"] and item["priority"] != "urgent":
                event += " 原上门预约已释放。"
                if fee_queue:
                    event += "费用确认或复核前暂停派单。"
        if paused_queue and item["priority"] != "urgent":
            db.execute(
                """UPDATE tickets SET status='pending',worker_id='',slot='',incident_id='',assignee=?
                   WHERE id=?""", (paused_queue, tid)
            )
            record.pop("dispatch", None)
        self._save_assessment(db, tid, record)
        return event

    def _reschedule(self, db, item, a, dispatch=None):
        tid = item["id"]
        constraints = item["constraints"]
        had_restriction = NO_VISIT_NOTICE in constraints.split("；")
        if a.get("no_visit", False) or (had_restriction and a.get("no_visit") is not False):
            raise DomainError("visit_not_allowed", "租客已限制入户，不能直接预约上门。")
        if (item["assessment"] or {}).get("fee_state") in {"awaiting", "disputed"}:
            raise DomainError("fee_required", "请先完成原单的费用确认或争议复核，再选择上门时段。")
        if (
            item["status"] not in ("assigned", "pending", "accepted")
            or item["priority"] == "urgent"
            or item["incident_id"]
            or db.execute("SELECT 1 FROM outage_reports WHERE ticket_id=?", (tid,)).fetchone()
        ):
            raise DomainError("invalid_state", "当前工单不能改约。")
        record = item["assessment"] or assessment.assess(
            self.fixture, self.room_devices(), item["description"], item["location"], now().date().isoformat())
        if "equipment_status" not in record and not record.get("asset"):
            record["equipment_status"] = equipment.identify(
                self.room_devices(), record.get("facts") or item["description"], item["location"]).status
        record["allow_backup"] = a.get("allow_backup", record.get("allow_backup",
                                                                  not booking.named_workers(record["facts"], self.workers)))
        if not isinstance(record["allow_backup"], bool):
            raise DomainError("invalid_field", "allow_backup 必须是布尔值。")
        category = item["category"]
        if dispatch is None:
            worker = text_field(a.get("worker_id"), "师傅编号") or item["worker_id"]
            slot = text_field(a.get("slot"), "新的预约时段", True)
            worker, owner, reason = self._book(db, category, worker, slot, record, tid)
        else:
            verified = equipment.dispatch_category(record.get("equipment_status"), record.get("asset"), record["facts"])
            if not verified:
                raise DomainError("equipment_unverified", "还不能确定对应工种，请管家核对后再约。")
            category = verified
            planned = self._book_from_plan(db, category, record, dispatch, tid)
            if planned is None:
                raise DomainError("slot_conflict", dispatch.fallback or "可用班次已变更。")
            worker, slot, owner, reason = planned
        record["dispatch"] = reason
        self._save_assessment(db, tid, record)
        if had_restriction:
            constraints = "；".join(part for part in constraints.split("；") if part != NO_VISIT_NOTICE)
        db.execute(
            "UPDATE tickets SET status='assigned',worker_id=?,assignee=?,slot=?,constraints_text=?,category=? WHERE id=?",
            (worker, owner, slot, constraints, category, tid),
        )
        event = f"已预约 {slot}，由{owner}跟进，等待接单。"
        if had_restriction:
            event += "租客已同意本次预约上门。"
        return event

    def _update(self, db, a, dispatch=None):
        tid = text_field(a.get("ticket_id"), "工单号", True)
        item = self._ticket(db, tid)
        op = text_field(a.get("action"), "动作", True)
        note = text_field(a.get("note"), "备注")
        if item["status"] == "closed":
            if op == "close" and a.get("confirmed") is True:
                return tid
            raise DomainError("closed", "工单已关闭；如有新的问题请建立新工单。")
        if op == "append":
            event = self._append_report(db, item, note, a.get("no_visit", False))
        elif op == "escalate":
            if item["assignee"] in {outages.EMERGENCY_QUEUE, outages.REPAIR_TEAM} and item["incident_id"]:
                raise DomainError("building_alert", "楼栋告警由物业统一处置。新出现的独立险情需要单独登记。")
            db.execute(
                """UPDATE tickets SET priority='urgent',status='urgent',assignee='紧急值班队列',
                          worker_id='',slot='',incident_id='',constraints_text=? WHERE id=?""",
                (retain_entry_restriction(item["constraints"], a.get("no_visit", False)), tid),
            )
            event = "已升级至紧急值班队列，原安排已暂停。"
            if note:
                record = assessment.supplement(self.fixture, self.room_devices(), item, note, now().date().isoformat())
                record.pop("dispatch", None)
                self._save_assessment(db, tid, record)
        elif op == "reschedule":
            event = self._reschedule(db, item, a, dispatch)
        elif op == "link":
            if (item["assessment"] or {}).get("fee_state") in {"awaiting", "disputed"}:
                raise DomainError("fee_required", "费用待确认或复核，请先处理原单费用。")
            if item["priority"] == "urgent" or item["status"] not in ("pending", "assigned"):
                raise DomainError("invalid_state", "该工单正在处置或等待确认，不能自动关联。")
            incident = self._incident(
                db,
                text_field(a.get("incident_id"), "公共事件编号", True),
                item["category"],
                item["title"] + " " + item["description"] + " " + note,
            )
            if incident.get("kind"):
                stamp = now()
                facts = (item["assessment"] or {}).get("facts", item["description"])
                self._save_assessment(db, tid, assessment.assess_outage(self.fixture, facts, stamp.date().isoformat()))
                self._record_outage(db, tid, incident["kind"], stamp)
                return tid
            db.execute(
                """UPDATE tickets SET incident_id=?,worker_id='',slot='',status='pending',
                          assignee='公共设施跟进队列' WHERE id=?""",
                (incident["id"], tid),
            )
            event = "已关联本楼公共事件 " + incident["id"] + "。"
        elif op == "close":
            if a.get("confirmed") is not True or item["status"] != "review":
                raise DomainError("confirmation_required", "须先完成处理并由租客确认解决。")
            db.execute("UPDATE tickets SET status='closed' WHERE id=?", (tid,))
            event = "租客确认问题已解决，工单关闭。"
        elif op == "reopen":
            event = self._return_for_repair(db, item, note, a.get("no_visit", False))
        else:
            raise DomainError("invalid_action", "未知的工单更新动作。")
        self._event(db, tid, event + (" " + note if note and op not in ("append", "reopen") else ""))
        return tid

    def assess_next_completion(self):
        with self._connect() as db:
            report = completion.pending(db)
        if report is None:
            return False
        assessment_data = json.loads(report["payload"]) if report["payload"] else {}
        original = report["resident_description"]
        facts = assessment_data.get("facts") or original
        evidence = facts if original in facts else original + "\n" + facts
        owner = (assessment_data.get("asset") or {}).get("owner", "")
        recommendation = completion.recommend(evidence, report["technician_description"], owner)
        with self._connect() as db:
            updated = db.execute(
                """UPDATE repair_reports SET agent_analysis=? WHERE id=? AND agent_analysis='' AND party=''
                   AND (SELECT payload FROM assessments WHERE ticket_id=repair_reports.ticket_id) IS ?""",
                (json.dumps(recommendation, ensure_ascii=False), report["id"], report["payload"]))
            if updated.rowcount:
                label = recommendation["label"]
                message = "，待租客和师傅反馈。" if recommendation["shares"] else "，已转管家复核。"
                self._event(db, report["ticket_id"], f"Agent 责任初判：{label}{message}")
        return True

    def _responsibility_response(self, db, report, actor, choice, note):
        if choice not in ("accepted", "disputed"):
            raise DomainError("invalid_field", "请选择认同或提出异议。")
        note = text_field(note, "异议说明", required=True) if choice == "disputed" else ""
        response = {"choice": choice, "note": note}
        stage = completion.view(report)
        if stage["responses"][actor] == response:
            return
        if not completion.can_respond(stage, actor) or (choice == "accepted" and not completion.can_accept(stage)):
            raise DomainError("action_unavailable", "当前责任记录已更新，请刷新后查看。")
        field = completion.RESPONSES[actor]
        db.execute(f"UPDATE repair_reports SET {field}=? WHERE id=?",
                   (json.dumps(response, ensure_ascii=False), report["id"]))
        label = "租客" if actor == "resident" else "维修师傅"
        if choice == "disputed":
            event = f"{label}提交责任异议，已转管家复核。"
        elif any(answer.get("choice") == "accepted" for answer in stage["responses"].values()):
            event = "租客和维修师傅已认同 Agent 的责任初判。"
        else:
            event = f"{label}已认同 Agent 的责任初判。"
        self._event(db, report["ticket_id"], event)

    def completion_report(self, token, *, submit=False, description=None, response=None):
        if not isinstance(token, str) or not completion.TOKEN.fullmatch(token):
            raise DomainError("not_found", "完工链接无效，请联系管家重新获取。")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE" if submit or response is not None else "BEGIN")
            report = db.execute("SELECT * FROM repair_reports WHERE token_hash=?",
                                (completion.token_hash(token),)).fetchone()
            stamp = timestamp()
            if not report or report["expires_at"] <= stamp:
                raise DomainError("not_found", "完工链接已过期或失效，请联系管家重新获取。")
            submitted = bool(report["submitted_at"])
            if submit:
                note = text_field(description, "完工描述", required=True)
                if submitted and report["description"] != note:
                    raise DomainError("already_submitted", "完工描述已提交。需要补充时请联系管家。")
                if not submitted:
                    tid = report["ticket_id"]
                    expires = (now() + timedelta(days=7)).isoformat(timespec="seconds")
                    db.execute("UPDATE repair_reports SET description=?,submitted_at=?,expires_at=? WHERE id=?",
                               (note, stamp, expires, report["id"]))
                    updated = db.execute("UPDATE tickets SET status='review' WHERE id=? AND status='accepted'", (tid,))
                    if updated.rowcount != 1:
                        raise DomainError("not_found", "工单状态已变更，请联系管家核对。")
                    self._event(db, tid, report["technician"] + "通过完工链接提交了描述，等待租客验收。")
                    submitted = True
            result = {"ticket_id": report["ticket_id"], "technician": report["technician"], "submitted": submitted}
            if submitted:
                latest_id = db.execute("SELECT MAX(id) FROM repair_reports WHERE ticket_id=? AND submitted_at<>''",
                                       (report["ticket_id"],)).fetchone()[0]
                if response is not None:
                    if latest_id != report["id"]:
                        raise DomainError("report_changed", "该次完工已有更新记录，请联系管家核对。")
                    self._responsibility_response(db, report, "technician", response.get("choice"), response.get("note"))
                    report = db.execute("SELECT * FROM repair_reports WHERE id=?", (report["id"],)).fetchone()
                verdict = completion.view(report, "technician")
                verdict["can_respond"] = latest_id == report["id"] and completion.can_respond(verdict, "technician")
                result["verdict"] = verdict
            elif response is not None:
                raise DomainError("action_unavailable", "请先提交维修完工描述。")
            return result

    def action(self, role, ticket_id, action, worker_id=DEMO_WORKER, note="", *,
               party=None, report_id=None, choice=None, shares=None):
        try:
            self._validate_persona(role, worker_id)
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                item = self._ticket(db, ticket_id, role, worker_id)
                if role == "resident" and action == "confirm" and item["status"] == "closed":
                    return {"ok": True, "ticket": item}
                if action == "responsibility_response" and role == "resident":
                    reports = item.get("repair_reports", [])
                    if not reports or type(report_id) is not int or report_id != reports[0]["id"]:
                        raise DomainError("report_changed", "请刷新工单并核对最新责任初判。")
                    report = db.execute("SELECT * FROM repair_reports WHERE id=?", (report_id,)).fetchone()
                    self._responsibility_response(db, report, "resident", choice, note)
                    return {"ok": True, "ticket": self._ticket(db, ticket_id, role, worker_id)}
                if action not in item["actions"]:
                    raise DomainError("action_unavailable", "当前角色或工单状态不允许此操作。")
                if action == "share_completion":
                    if worker_id != (item["worker_id"] or ""):
                        raise DomainError("worker_changed", "工单负责师傅已变更，请刷新后核对。")
                    technician = (item["assignee"] if item["worker_id"] else
                                  text_field(note, "实际维修师傅姓名", required=True, limit=60))
                    return {"ok": True, "link": completion.issue(db, ticket_id, technician, now())}
                if action == "set_responsibility":
                    report = item["repair_reports"][0]
                    if type(report_id) is not int or report_id != report["id"]:
                        raise DomainError("report_changed", "请刷新工单，按最新完工描述划分责任。")
                    if shares is None and isinstance(party, str) and party in completion.PARTIES:
                        shares = {party: 100} if party != "unclear" else {}
                    try:
                        shares = completion.allocation(shares)
                    except ValueError as exc:
                        raise DomainError("invalid_field", str(exc)) from None
                    if not shares and party != "unclear":
                        raise DomainError("invalid_field", "请填写合计为 100% 的责任比例，或登记为待核实。")
                    party = "unclear" if not shares else next(iter(shares)) if len(shares) == 1 else "split"
                    basis = text_field(note, "责任划分依据", required=True)
                    if (party, shares, basis) == (report["party"], report["shares"], report["basis"]):
                        return {"ok": True, "ticket": item}
                    db.execute("UPDATE repair_reports SET party=?,allocation=?,basis=?,decided_at=? WHERE id=?",
                               (party, json.dumps(shares), basis, timestamp(), report_id))
                    event = f"{MANAGER}复核维修责任为「{completion.allocation_label(shares)}」。依据：{basis}"
                elif action == "waive_fee":
                    record = item["assessment"]
                    record.update(fee_state="waived", payer="管家确认本单免收租客费用", rule="F04",
                                  basis="租客对费用有异议，管家复核后同意本次免收租客费用。")
                    self._save_assessment(db, ticket_id, record)
                    db.execute("UPDATE tickets SET assignee='管家调度队列' WHERE id=?", (ticket_id,))
                    event = "管家复核费用争议，免收租客费用，原单回到待调度。"
                elif action == "accept_fee":
                    record = item["assessment"]
                    record.update(fee_state="accepted", payer="租客已确认模拟费用 80 元")
                    self._save_assessment(db, ticket_id, record)
                    db.execute("UPDATE tickets SET assignee='管家调度队列' WHERE id=?", (ticket_id,))
                    event = "租客二次确认模拟费用 80 元。原单待调度，尚未预约上门。"
                elif action == "take":
                    db.execute(
                        "UPDATE tickets SET status='accepted',assignee=? WHERE id=?", (MANAGER, ticket_id)
                    )
                    event = MANAGER + "已认领并跟进处理。"
                elif action in ("record_accept", "record_complete"):
                    if worker_id != item["worker_id"]:
                        raise DomainError("worker_changed", "工单负责师傅已变更，请刷新后核对。")
                    accepting = action == "record_accept"
                    status = "accepted" if accepting else "review"
                    db.execute("UPDATE tickets SET status=? WHERE id=?", (status, ticket_id))
                    event = "管理员登记：" + item["assignee"] + ("已接单。" if accepting else "已完工，等待租客确认。")
                elif action == "accept":
                    db.execute("UPDATE tickets SET status='accepted' WHERE id=?", (ticket_id,))
                    event = self.workers[worker_id]["name"] + "已接单。"
                elif action == "complete":
                    db.execute("UPDATE tickets SET status='review' WHERE id=?", (ticket_id,))
                    event = item["assignee"] + "已提交处理完成，等待租客确认。"
                elif action == "reopen":
                    event = self._return_for_repair(db, item, note)
                else:
                    db.execute("UPDATE tickets SET status='closed' WHERE id=?", (ticket_id,))
                    event = "租客确认问题已解决，工单关闭。"
                self._event(db, ticket_id, event)
                return {"ok": True, "ticket": self._ticket(db, ticket_id, role, worker_id)}
        except DomainError as exc:
            return {"ok": False, "code": exc.code, "error": str(exc)}
