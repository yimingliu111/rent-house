"""Recognize and aggregate shared utility outages from authenticated room reports."""
from datetime import timedelta
import re
import uuid


WINDOW = timedelta(minutes=15)
ROOM_THRESHOLD = 3
QUEUE = "公共设施核查队列"
EMERGENCY_QUEUE = "楼栋紧急检修队列"
REPAIR_TEAM = "物业公共设施检修"
ID = re.compile(r"P-[0-9A-F]+", re.I)
KINDS = {"power": ("停电", "电力", "electrical"), "water": ("停水", "供水", "plumbing")}
PATTERNS = {
    "power": re.compile(r"停电|断电|没(?:有)?电|不供电|(?:灯|照明).{0,8}(?:插座|电器).{0,8}(?:都|全).{0,3}(?:不工作|没反应|不亮)"),
    "water": re.compile(r"停水|断水|没(?:有)?水|不出水|不供水|一滴水也没有"),
}
WIDE = re.compile(r"全屋|全家|整套|整户|整栋|全栋|全楼|[整全]层|[各每多]个房间|"
                  r"(?:所有|全部)(?:的)?(?:水龙头|龙头|灯|插座)|(?:灯|照明).{0,4}(?:和|、).{0,4}插座")
SCOPE = re.compile(r"我家|我们家|家里|家中|屋里|本户|[我这]屋|" + WIDE.pattern)
LOCAL = re.compile(r"空调|冰箱|洗衣机|热水器|水箱|热水|水龙头|水槽|洗手池|电池|电器|"
                   r"单个|就这|只有这|插座|灯泡|顶灯|厨房|卫生间|浴室|卧室|客厅")
EXCLUDED = re.compile(r"如果|假[如设]|万一|要是|会不会|是不是|有无|是否|有没有|[吗么]|"
                      r"不确定|不清楚|不知[道晓]|没听说|不是|没有发生|并未|不会|不会再|没(?:有)?停[水电]|"
                      r"公告|计划|通知|听说|据说|上[次周月]|昨[天晚]|前天|已恢复|恢复了|"
                      r"^(?:(?:请|帮我|先|可以)\s*)*查|(?:查询|查看).{0,6}记录")
RESTORED = re.compile(r"(?:已经|刚刚|现在|刚才|已).{0,10}(?:恢复|来[水电]了)|恢复(?:供[水电]|正常)了|"
                      r"(?:水|电)(?:已经|现在|又)?来了")

SCHEMA = """
    CREATE TABLE IF NOT EXISTS building_outages (
        id TEXT PRIMARY KEY, building TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
        created_at TEXT NOT NULL, acknowledged_at TEXT NOT NULL DEFAULT '', resolved_at TEXT NOT NULL DEFAULT ''
    );
    CREATE UNIQUE INDEX IF NOT EXISTS active_building_outage
        ON building_outages(building, kind) WHERE state != 'resolved';
    CREATE TABLE IF NOT EXISTS outage_reports (
        ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), building TEXT NOT NULL,
        kind TEXT NOT NULL, reported_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS recent_outage_reports ON outage_reports(building, kind, reported_at);
"""


def reported_kind(text):
    """Return one presently observed outage, excluding local appliances and hypotheticals."""
    found = set()
    for part in re.split(r"[，,。；;！!\n]+|(?<=[？?])", text):
        if EXCLUDED.search(part):
            continue
        if re.search("隔壁|邻居|别家|他家|朋友家", part) and not SCOPE.search(part):
            continue
        for kind, pattern in PATTERNS.items():
            match = pattern.search(part)
            if not match or (kind == "water" and "热水" in part):
                continue
            if LOCAL.search(part) and not WIDE.search(part):
                continue
            if match[0] in {"没电", "没有电", "没水", "没有水", "不出水"} and not SCOPE.search(part):
                if not re.fullmatch(r"(?:突然)?(?:没(?:有)?[电水]|不出水)(?:了|啦)?[？?]*", part.strip()):
                    continue
            if re.search(r"(?:没(?:有)?|未|不曾|否认)$", part[:match.start()]):
                continue
            found.add(kind)
    return next(iter(found)) if len(found) == 1 and not RESTORED.search(text) else None


def active(db, building, kind):
    return db.execute(
        "SELECT * FROM building_outages WHERE building=? AND kind=? AND state!='resolved'",
        (building, kind),
    ).fetchone()


def open_report(db, resident, building, kind):
    return db.execute(
        """SELECT t.id FROM outage_reports r JOIN tickets t ON t.id=r.ticket_id
           LEFT JOIN building_outages o ON o.id=t.incident_id
           WHERE t.resident=? AND r.building=? AND r.kind=?
             AND t.status IN ('pending','accepted','urgent') AND (o.state IS NULL OR o.state!='resolved')
           ORDER BY r.reported_at DESC,t.rowid DESC LIMIT 1""",
        (resident, building, kind),
    ).fetchone()


def record(db, ticket_id, building, kind, stamp):
    """Persist the report and return the active alert and ticket IDs that must join it."""
    current = stamp.isoformat(timespec="seconds")
    db.execute("INSERT OR REPLACE INTO outage_reports VALUES(?,?,?,?)", (ticket_id, building, kind, current))
    alert = active(db, building, kind)
    if alert:
        linked = db.execute("SELECT incident_id FROM tickets WHERE id=?", (ticket_id,)).fetchone()[0]
        return alert, ([] if linked == alert["id"] else [ticket_id])
    recent = db.execute(
        """SELECT r.ticket_id,t.resident FROM outage_reports r JOIN tickets t ON t.id=r.ticket_id
           WHERE r.building=? AND r.kind=? AND r.reported_at BETWEEN ? AND ?
             AND t.incident_id='' AND t.status IN ('pending','accepted','urgent')""",
        (building, kind, (stamp - WINDOW).isoformat(timespec="seconds"), current),
    ).fetchall()
    if len({row["resident"] for row in recent}) < ROOM_THRESHOLD:
        return None, []
    alert_id = "P-" + uuid.uuid4().hex[:10].upper()
    db.execute("INSERT INTO building_outages(id,building,kind,state,created_at) VALUES(?,?,?,'alert',?)",
               (alert_id, building, kind, current))
    return active(db, building, kind), [r["ticket_id"] for r in recent]


def entries(db, building=None):
    return db.execute(
        "SELECT * FROM building_outages " + ("WHERE building=? " if building else "")
        + "ORDER BY created_at DESC,rowid DESC",
        (building,) if building else (),
    ).fetchall()


def payload(db, alert, *, manager=False):
    kind, building, state = alert["kind"], alert["building"], alert["state"]
    failure, utility, category = KINDS[kind]
    descriptions = {
        "alert": f"已收到多户{failure}报告，已转楼栋紧急检修，物业将核实影响范围。",
        "responding": f"物业已接手，正在排查楼栋{utility}故障。",
        "resolved": f"物业已登记{utility}恢复。如仍受影响，可在原工单反馈。",
    }
    item = {"id": alert["id"], "location": building, "category": category, "kind": kind, "status": state,
            "title": f"{building}{failure} · 楼栋紧急检修", "description": descriptions[state],
            "created_at": alert["created_at"]}
    if manager:
        reports = db.execute("SELECT DISTINCT resident FROM tickets WHERE incident_id=?", (alert["id"],)).fetchall()
        item.update(report_count=len(reports), reported_residents=[r["resident"] for r in reports],
                    acknowledged_at=alert["acknowledged_at"], resolved_at=alert["resolved_at"],
                    actions={"alert": ["acknowledge"], "responding": ["resolve"], "resolved": []}[state])
    return item
