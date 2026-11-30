"""Render authoritative work-order facts from this turn's tool results."""
import re

from .booking import ID, normalize_id
from .outages import QUEUE, EMERGENCY_QUEUE, REPAIR_TEAM

WRITE_TOOLS = {"create_ticket", "update_ticket"}
STATES = {
    "pending": "待调度", "assigned": "已派单，待师傅接单", "accepted": "处理中",
    "review": "待租客确认", "urgent": "紧急待处理", "closed": "已关闭",
}
EVENTS = {
    "create_ticket": "已创建", "reschedule": "已改约", "reopen": "已退回续修",
    "escalate": "已升级", "link": "已关联公共故障", "append": "已追加情况",
    "close": "已关闭",
}
# A model can describe a proposed next step freely. A claimed booking, mutation,
# or staff commitment must instead be reported from the matching business data.
ACTION = r"(?:创建|建单|开单|开.{0,6}(?:工单|维修单|报修单)|建立|生成|提交|受理|登记|派单|指派|安排|分配|预约|预订|约到|约好|改约|改到|改为|改成|调整|升级|转交|转至|转入|关联|续修|返修|重新打开|追加|确认接单|接单|完工|关闭|关单|结单|处理完毕)"
COMMITMENT = re.compile(
    rf"(?:已经|已|成功|刚刚|现已)[^，,。！？!?；;\n]{{0,8}}{ACTION}"
    rf"|正在(?:帮[你您]|为[你您])?{ACTION}"
    rf"|{ACTION}.{{0,4}}(?:成功|好了|完成|完毕|为[您你]办理)"
    r"|(?:已|已为你|已经|刚)(?:转|交给|交由).{0,8}(?:管家|物业|值班|复核|审核)"
    r"|(?:工单|预约|报修).{0,8}(?:搞定|办妥|生效)"
    r"|(?:^|[。！!\n])(?:搞定|办妥|安排好了)(?:[，,。！!\n]|$)"
    r"|(?:师傅|维修人员).{0,14}(?:将|会|准时|定于|确定|将在|已经).{0,14}(?:到场|到达|上门)"
    r"|(?:师傅|维修人员).{0,10}(?:明早|明晚|今晚|明天|今天|点钟|点).{0,8}(?:到|来修|上门)"
    r"|(?:预约|上门)(?:时间|时段)?(?:已)?(?:确定为|定为|改为|改到|是|为)"
    r"|(?:booked|rescheduled|dispatched|ticket (?:created|closed|reopened))", re.I,
)
PAST_LOOKUP = re.compile(r"(?:已经|已)(?:帮[你您]|为[你您])?(?:查到|查过|查询到|查好|查明|查了|核实|核对)")
IMMEDIATE_ACTION = re.compile(
    rf"(?:我(?:们)?(?:这就|现在就?|马上|立即)|这就|现在)(?:帮[你您]|为[你您]|给[你您])?{ACTION}")
TOOL_TEXT = re.compile(
    r"\[上一轮的工具记录|[\"'](?:tool_calls|tool_call_id)[\"']\s*:"
    r"|[\"'](?:tool|name)[\"']\s*:\s*[\"'](?:create_ticket|update_ticket|lookup_records|find_workers)[\"']"
    r"|<tool_call>")
TICKET_LABEL = re.compile(r"(?:工单|报修单|维修单)(?:编号|单号|号)(?:为|是)?[\s：:#]*([a-z][a-z0-9]*[-－][a-z0-9－-]+)", re.I)


def snapshot(ticket):
    if ticket["status"] == "closed":
        return f"工单 {ticket['id']} 已关闭。"
    if ticket["status"] == "review":
        return f"工单 {ticket['id']} 已登记完工，待租客确认。你可以确认已解决，也可以申请返修。"
    fee = (ticket.get("assessment") or {}).get("fee_state")
    if ticket["status"] == "pending" and fee in {"awaiting", "disputed"}:
        state = "等你确认费用" if fee == "awaiting" else "等待管家复核费用"
        return f"工单 {ticket['id']} {state}。"
    if ticket.get("incident_id"):
        if ticket["assignee"] in {EMERGENCY_QUEUE, REPAIR_TEAM} and ticket["status"] == "urgent":
            return f"工单 {ticket['id']} 已并入楼栋紧急检修告警 {ticket['incident_id']}，由物业统一处置。"
        return f"你家的工单 {ticket['id']} 已关联公共单 {ticket['incident_id']}，由物业统一跟进。"
    if ticket["assignee"] == QUEUE:
        return f"工单 {ticket['id']} 已登记，管家会核实{('供电' if ticket['category'] == 'electrical' else '供水')}影响范围。"
    if ticket["status"] == "pending" and ticket.get("assignee") == "管家调度队列":
        return f"工单 {ticket['id']} 已登记，正等管家跟进（待调度）。"
    parts = [f"工单 {ticket['id']}，{STATES.get(ticket['status'], ticket['status'])}"]
    if ticket.get("assignee"):
        parts.append("由" + ticket["assignee"] + "跟进")
    if ticket.get("slot") and ticket["status"] in {"assigned", "accepted"}:
        parts.append("预约时段为 " + ticket["slot"])
    return "，".join(parts) + "。"


def write_summary(trace):
    """Retain each actual outcome, including failed attempts in a partial batch."""
    lines = []
    for call in trace:
        if call["tool"] not in WRITE_TOOLS:
            continue
        result = call["result"]
        ticket = result.get("ticket")
        if result.get("ok") is True and ticket and ticket.get("id"):
            action = (call["args"] or {}).get("action", call["tool"])
            prefix = "" if action == "create_ticket" else EVENTS.get(action, "已更新") + "。"
            if action == "append":
                record = ticket.get("assessment") or {}
                asset = record.get("asset")
                if record.get("fee_state") == "disputed":
                    prefix = "你的费用异议已记入原单。"
                elif asset and re.search(r"说错|更正|纠正|位置.{0,3}改", call["args"].get("note", "")):
                    name = asset["name"] if asset["name"].startswith(asset["area"]) else asset["area"] + "的" + asset["name"]
                    prefix = f"原单已更正为{name}（{asset['id']}）。"
                else:
                    prefix = "补充情况已记入原单。"
                events = ticket.get("events", [])
                if events and "原上门预约已释放" in events[-1]["text"]:
                    prefix += "原上门预约已取消。"
            if action == "close":
                prefix = "收到你的验收确认，"
            line = prefix + snapshot(ticket)
            if ticket["status"] == "urgent" and not ticket.get("incident_id"):
                line = "请远离危险位置。 " + line
        else:
            line = "本次操作未确认成功。" + str(result.get("error") or "未取得工单回执。")
        if line not in lines:
            lines.append(line)
    return "\n".join(lines)


def ground_reply(trace, text, expects_write=False):
    promised = any(IMMEDIATE_ACTION.search(part) and not re.search("是否|要不要|可以吗|好吗|吗$", part)
                   for part in re.split(r"[。！？!?\n]", text))
    claimed_write = promised or COMMITMENT.search(PAST_LOOKUP.sub("查询", text))
    writes = [call for call in trace if call["tool"] in WRITE_TOOLS]
    if TOOL_TEXT.search(text):
        return write_summary(writes) or "本轮没有取得有效的工单回执。"
    # A permission denial can lead to a natural next question. Actual outcomes
    # and any claims of a completed action must be backed by a receipt.
    if writes and (claimed_write or any(call["result"].get("code") != "permission_required" for call in writes)):
        return write_summary(writes)

    tickets = {}
    incidents = {}
    for call in trace:
        if call["tool"] != "lookup_records" or call["result"].get("ok") is not True:
            continue
        kind = (call.get("args") or {}).get("kind")
        records = call["result"].get("records", [])
        if kind == "tickets":
            tickets.update((row["id"].upper(), row) for row in records)
        elif kind == "incidents":
            incidents.update((row["id"], row) for row in records)
    cited = {normalize_id(value) for value in [*ID.findall(text), *TICKET_LABEL.findall(text)]}
    if cited - tickets.keys():
        return "这条回复提到的工单号还未核实。请提供要查询的工单号或报修现象。"
    if not claimed_write:
        return text
    lines = []
    for tid, ticket in tickets.items():
        if tid in cited or (not cited and len(tickets) == 1):
            lines.append("系统当前记录显示，" + snapshot(ticket))
    for incident_id, row in incidents.items():
        if incident_id in text:
            lines.append(f"物业公告 {incident_id}：{row['title']}。{row['description']}")
    if expects_write or not lines:
        lines.insert(0, "本轮未查到成功办理的回执。")
    return "\n".join(lines)
