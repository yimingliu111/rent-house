"""Carry out a small set of unambiguous tenant instructions against live records."""
import re

from . import assessment, booking, equipment, outages, permissions
from .receipts import snapshot, write_summary


PUBLIC_REQUEST = re.compile(r"(?:关联|登记到|挂到|并入|挂在).{0,18}(?:公共|公告|楼里.{0,4}故障|" + outages.ID.pattern + ")", re.I)
PUBLIC_LOOKUP = re.compile(r"(?:楼里|楼栋|本栋|整栋).{0,12}(?:检修|公告)|(?:查|看).{0,8}(?:楼栋公告|公共故障|停水|停电|供水|供电)"
                           r"|(?:停水|停电|供电|供水).{0,12}(?:进度|何时|什么时候|预计|恢复了[吗没])")


def _tickets(turn, target=""):
    args = {"kind": "tickets"}
    if target:
        args["ticket_id"] = target
    result = turn.tool("lookup_records", args)
    return [row for row in result.get("records", []) if row["status"] != "closed"]


def _choose(rows):
    choices = "、".join(f"{r['id']}（{r['title']}）" for r in rows)
    return f"你指的是哪张工单？{choices}。回复单号就可以。"


def urgent(turn):
    """Escalation needs observed danger, never a visit or an invented ticket ID."""
    named = booking.ID.findall(turn.permission_text)
    referring = bool(named or booking.REFERENCE.search(turn.permission_text))
    active = turn.context.get("active_ticket", "")
    rows = _tickets(turn, named[0] if len(named) == 1 else active if referring and not named else "")
    rows = [row for row in rows if row["assignee"] not in {outages.EMERGENCY_QUEUE, outages.REPAIR_TEAM}]
    if not referring:
        category = booking.category_of(turn.permission_text)
        if category == "general":
            category = turn.context.get("case_category", category)
        areas = equipment.areas_in(turn.permission_text) or equipment.areas_in(turn.context.get("case_area", ""))
        rows = [r for r in rows if r["category"] == category and areas.intersection(equipment.areas_in(r["location"]))]
    if not named and active and any(row["id"] == active for row in rows):
        rows = [row for row in rows if row["id"] == active]
    if len(rows) == 1:
        turn.tool("update_ticket", {"action": "escalate", "ticket_id": rows[0]["id"]})
    else:
        args = {"urgent": True, "category": turn.context.get("case_category", "general"),
                "title": ("紧急报修：" + turn.danger_report)[:80], "description": turn.observations}
        if len(rows) > 1:
            args["constraints"] = "请管家核对关联工单：" + "、".join(row["id"] for row in rows)[:400]
        turn.tool("create_ticket", args)
    return write_summary(turn.trace)


def amend(turn):
    if not permissions.requests_amendment(turn.permission_text):
        return None
    named = booking.ID.findall(turn.permission_text)
    if len(set(named)) > 1:
        return None
    target = named[0] if named else turn.context.get("active_ticket", "")
    dispute = assessment.disputes_charge(turn.permission_text)
    if not target and not (dispute or booking.REFERENCE.search(turn.permission_text)):
        return None
    rows = _tickets(turn, target)
    if dispute and not target:
        rows = [r for r in rows if (r["assessment"] or {}).get("fee_state") in {"awaiting", "accepted", "disputed"}]
    if not rows:
        return "我还没找到要修改的工单。方便告诉我单号吗？"
    if len(rows) > 1:
        return _choose(rows)
    turn.tool("update_ticket", {"action": "append", "ticket_id": rows[0]["id"], "note": turn.permission_text})
    return write_summary(turn.trace)


def _review_subject_matches(turn, ticket):
    """With no exact ticket ID, accept a generic confirmation or a verified asset match."""
    text = turn.permission_text
    match = equipment.identify(turn.store.room_devices(), text, turn.explicit_place or "")
    if match.asset:
        return match.asset["id"] == ((ticket["assessment"] or {}).get("asset") or {}).get("id")
    if match.status == "unlisted" and turn.context.get("active_ticket") == ticket["id"]:
        # A tenant can confirm an unlisted appliance in its original conversation.
        devices = set(equipment.APPLIANCE.findall(text))
        place = equipment.areas_in(turn.explicit_place or text)
        facts = ticket["location"] + " " + ticket["description"]
        return (len(devices) == 1 and devices == set(equipment.APPLIANCE.findall(ticket["title"]))
                and place <= equipment.areas_in(facts)
                and set(equipment.identifiers(text)) <= set(equipment.identifiers(facts)))
    if match.status != "inapplicable":
        return False
    # Unrecognized descriptions may refer to equipment absent from the ledger.
    return bool(re.fullmatch(
        r"(?:[，,。！!\s]|我(?:们)?|试过|这(?:个|次|张)|问题|故障|工单|报修|维修|已经?|确实|现在|确认|"
        r"验收|通过|合格|关单|结单|解决|处理好|修好|恢复|正常|没问题|可以|不用|再|修|用|好了|了|谢谢)+", text))


def confirm_repair(turn):
    if not permissions.confirmed_recovery(turn.permission_text):
        return None
    named = set(booking.ID.findall(turn.message))
    target = turn.context.get("active_ticket", "")
    if named:
        target = next(iter(named)) if len(named) == 1 else ""
    if not target and not named and turn.history and not re.search(r"验收|工单|关单|结单", turn.permission_text):
        # Recovery during an unrelated, unfiled self-check cannot close an older order.
        return None
    query = {"kind": "tickets"}
    if target:
        query["ticket_id"] = target
    result = turn.tool("lookup_records", query)
    if not result.get("ok"):
        return "暂时无法核对待验收工单，请稍后再试。"
    rows = result["records"]
    if target:
        if not rows:
            return "本房间没有找到这张工单，请核对单号。"
        if rows[0]["status"] != "review":
            return snapshot(rows[0]) + ("" if rows[0]["status"] == "closed" else "提交完工后就可以验收。")
    else:
        rows = [row for row in rows if row["status"] == "review" and (not named or row["id"] in named)]
        if not rows:
            turn.context = {"ended_intake": True}
            return "收到，既然已经恢复，这次就到这里。你这个房间目前没有符合条件的待验收工单。"
        if len(rows) > 1 or named:
            return _choose(rows)
    target = rows[0]["id"]
    if not named and not _review_subject_matches(turn, rows[0]):
        return f"我查到的待验收工单是 {target}（{rows[0]['title']}）。如果是这张，请回复单号确认。"
    turn.context["active_ticket"] = target
    turn.tool("update_ticket", {"action": "close", "ticket_id": target, "confirmed": True})
    return write_summary(turn.trace)


def public_incident(turn):
    link = PUBLIC_REQUEST.search(turn.message) and permissions.filing_requested(turn.message)
    wanted = set(outages.ID.findall(turn.message.upper()))
    if not link and not ((wanted or PUBLIC_LOOKUP.search(turn.message)) and not permissions.filing_requested(turn.message)):
        return None
    result = turn.tool("lookup_records", {"kind": "incidents"})
    evidence = turn.observations
    active = turn.context.get("active_ticket", "")
    orders = _tickets(turn, active) if active and link else []
    if orders:
        evidence = (orders[0].get("assessment") or {}).get("facts", orders[0]["description"]) + "。" + evidence
    kind = outages.reported_kind(evidence)
    matching_terms = {"power": r"停电|断电|供电|电力", "water": r"停水|断水|供水"}
    query_kinds = {key for key, terms in matching_terms.items() if not link and re.search(terms, turn.message)}
    rows = [r for r in result.get("records", []) if (not wanted or r["id"] in wanted)
            and ((r.get("kind") and (r["id"] in wanted or r["kind"] == kind or r["kind"] in query_kinds)
                  and (not link or r["status"] in {"alert", "responding"}))
                 or (r["status"] == "confirmed" and ((r["id"] in wanted and not link)
                     or any(term in evidence for term in r.get("matches", ())))))]
    if not link:
        if rows:
            return "\n".join(f"{r['description']}（公告 {r['id']}）" for r in rows)
        if result.get("records") and not wanted and not query_kinds:
            return "本栋目前的公告有：" + "、".join(f"{r['title']}（{r['id']}）" for r in result["records"]) + "。"
        return "暂时没查到对应的本栋公告。"
    if len(rows) != 1:
        return "还没能把你家的情况和本栋公告对应起来。你碰到的是哪项设施出了什么问题？"
    incident = rows[0]
    if incident.get("kind"):
        turn.observations = evidence
    if not active:
        orders = _tickets(turn)
    linked = next((r for r in orders if r["incident_id"] == incident["id"]), None)
    if linked:
        return f"你家已有工单 {linked['id']} 跟进这条公共故障。{incident['description']}"
    if active and orders:
        turn.tool("update_ticket", {"action": "link", "ticket_id": active, "incident_id": incident["id"]})
    else:
        turn.tool("create_ticket", {"title": incident["title"], "description": evidence,
                                 "category": incident["category"], "incident_id": incident["id"]})
    return write_summary(turn.trace)


def outage_report(turn):
    """Get filing consent before a whole-home outage can contribute to a building alert."""
    if not turn.outage_kind or permissions.DECLINE_FILING.search(turn.message):
        return None
    report = turn.outage_report
    kind = turn.outage_kind
    if not permissions.filing_requested(turn.message) and not (
            report != turn.message and turn.context.get("filing_consent")):
        if PUBLIC_LOOKUP.search(turn.message):
            return public_incident(turn)
        turn.context["outage_report"] = report
        failure = outages.KINDS[kind][0]
        return f"你这户现在{failure}了。需要我帮你登记给管家核实影响范围吗？"
    turn.observations = report
    failure, _, category = outages.KINDS[kind]
    turn.tool("create_ticket", {"title": f"住户报告{failure}", "description": report, "category": category})
    return write_summary(turn.trace)


def dispatch_pending_ticket(turn):
    """Use the existing ticket when the current case already has a work order."""
    active = turn.context.get("active_ticket")
    if not turn.automatic_dispatch or not active:
        return None
    if len(set(booking.ID.findall(turn.permission_text))) > 1:
        return "这次提到了多张工单。请逐张确认要安排上门的单号。"
    result = turn.tool("lookup_records", {"kind": "tickets", "ticket_id": active})
    rows = result.get("records", [])
    if not rows:
        return "没有找到这张工单，请先核对单号。"
    ticket = rows[0]
    changes_appointment = permissions.RESCHEDULE.search(turn.permission_text)
    if (ticket["incident_id"] or ticket["priority"] == "urgent"
            or ticket["status"] not in {"pending", "assigned", "accepted"}
            or ticket["status"] != "pending" and not changes_appointment):
        return snapshot(ticket)
    record = ticket.get("assessment") or {}
    if record.get("fee_state") in {"awaiting", "disputed"}:
        return snapshot(ticket)
    category = equipment.dispatch_category(record.get("equipment_status"), record.get("asset"),
                                           record.get("facts") or ticket["description"])
    plan = turn.dispatch_plan(category)
    if not plan.options:
        return snapshot(ticket) + " " + plan.fallback
    turn.context["pending_reschedule"] = True
    result = turn.tool("update_ticket", {"action": "reschedule", "ticket_id": active}, dispatch=plan)
    if result.get("ok"):
        return snapshot(result["ticket"])
    return snapshot(ticket) + " 这次未能更新预约。" + result["error"]


def reschedule(turn):
    ctx = turn.context
    if (not ctx.get("pending_reschedule") or ctx.get("read_only") or turn.visit_inquiry
            or ctx.get("no_visit") or permissions.is_question(turn.permission_text)):
        return None
    text = turn.permission_text
    if not (permissions.RESCHEDULE.search(text) or turn.selected_offer
            or (turn.message in ctx.get("offered_slots", []) and booking.CLOCK.search(turn.message))):
        return None
    source = permissions.time_preference(text) or ctx.get("requested_time", "")
    if not booking.CLOCK.search(source):
        return None
    target = booking.ID.search(text)
    rows = _tickets(turn, target[0] if target else ctx.get("active_ticket", ""))
    if not rows:
        return "没找到你要改约的工单。可以告诉我原单号吗？"
    if len(rows) > 1:
        return _choose(rows)
    ticket = rows[0]
    if not (turn.selected_offer or ctx.get("conditional_slot") or booking.TIME_WORDS.search(source)
            or re.search(r"\d{4}-\d{2}-\d{2}", source)):
        return None
    if (ticket.get("assessment") or {}).get("fee_state") in {"awaiting", "disputed"}:
        return "这张工单的费用还在确认或复核中，处理完才能预约上门。"
    result = turn.roster_for(ticket["category"])
    if not result.get("ok"):
        return "暂时查不到实时排班，原预约没有变动。"
    named = booking.named_workers(text, turn.store.workers)
    matches = [(slot, worker["id"]) for worker, slot in booking.worker_slots(result["workers"], source, named)
               if turn.slot_selected(slot)]
    if len({slot for slot, _ in matches}) != 1:
        return "这个时间还没有可确认的新预约，原来的安排保留。你方便换一个具体日期和时间吗？"
    slot, worker = next((m for m in matches if m[1] == ticket["worker_id"]), matches[0])
    turn.tool("update_ticket", {"action": "reschedule", "ticket_id": ticket["id"], "worker_id": worker, "slot": slot})
    return write_summary(turn.trace)
