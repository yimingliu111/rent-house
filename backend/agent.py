"""One model-driven conversation turn with audited business tools."""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from time import monotonic

from . import assessment, booking, domain, equipment, followup, intake_skill, llm, outages, permissions
from .receipts import WRITE_TOOLS, ground_reply, snapshot, write_summary
from .tool_schemas import OFFER_REPAIR, TOOL_SCHEMAS


PROMPT = Path(__file__).parent / "prompts" / "system.zh.md"
INTAKE_INSTRUCTIONS = Path(__file__).parent / "skills" / "intake.md"
TOOLS = {item["function"]["name"] for item in TOOL_SCHEMAS}
READ_TOOLS = TOOLS - WRITE_TOOLS
LOCATION_PREFIX = re.compile(r"^【报修位置：(厨房|卫生间|客厅|卧室|公共区域)】\n")
INQUIRY = re.compile(r"查询|查一下|查查|进度|进展|公共故障|热水故障|工单状态")
TICKET_STATUS = re.compile(r"进度|进展|状态|谁(?:来|接单|负责)|什么时候来|几点(?:来|上门)|预约.{0,5}几点|预约时间|修好.{0,2}[吗么？?]|接单.{0,2}[吗么？?]")


def case_history(history):
    """Old offline conversations and previous cases cannot grant consent for this case."""
    for i in range(len(history) - 1, -1, -1):
        ctx = history[i].get("context") or {}
        if "draft" in ctx or "intake" in ctx or history[i].get("mode") == "demo":
            return history[i + 1:]
        if ctx.get("case_started"):
            return history[max(0, i - 1):]
    return history


def prior_context(history):
    for message in reversed(history):
        if message.get("role") == "assistant" and isinstance(message.get("context"), dict):
            ctx = message["context"]
            return {key: ctx[key] for key in (
                "active_ticket", "case_area", "case_category", "selected_place", "read_only", "no_visit",
                "filing_consent", "conditional_slot", "awaiting_filing", "offered_slots", "requested_time",
                "pending_reschedule", "auto_dispatch", "choose_time", "case_notes", "clarification", "ended_intake", "slot_menu",
                "outage_report") if key in ctx}
    return {}


def accepted_offer(history, pending, message):
    """Resolve a typed offer or recover its meaning from an older saved reply."""
    if not history or not permissions.confirms_offer(message):
        return ""
    previous = history[-1]
    if previous.get("role") != "assistant":
        return ""
    if isinstance(pending, dict):
        return pending.get("scope", "") if isinstance(pending.get("description"), str) else ""
    if pending in ("file", "visit"):
        return pending
    # Old conversations have either a boolean or no offer metadata. A tenant may
    # also repeat their yes immediately after an old, unsuccessful update.
    writes = [call for call in previous.get("trace", []) if call["tool"] in WRITE_TOOLS]
    if writes:
        if (len(history) < 3 or history[-2].get("role") != "user" or history[-3].get("role") != "assistant"
                or not permissions.AGREEMENT.fullmatch(history[-2]["content"].strip())
                or not all(c["tool"] == "update_ticket" and c["result"].get("code") == "not_found" for c in writes)):
            return ""
        previous = history[-3]
    if previous.get("error") or any(c["tool"] in WRITE_TOOLS for c in previous.get("trace", [])):
        return ""
    return permissions.confirmation_offer(previous.get("content", "")) or ("file" if pending is True else "")


def starts_new_case(ctx, message, category, area):
    """Keep continuations on the original case; clear draft permissions for a distinct request."""
    named = booking.ID.search(message)
    if named:
        return named.group().upper() != ctx.get("active_ticket")
    if booking.REFERENCE.search(message) or permissions.RESCHEDULE.search(message):
        return False
    if re.search(r"另[一个件张]+(?:问题|报修|工单)|新(?:问题|报修|工单)|另报|再报一[个件单]|还有一[件个]", message):
        return True
    previous = ctx.get("case_category")
    # A named device with its own fault can start a case even in a polite question.
    if (previous and category != "general" and category != previous
            and re.search(r"(?:空调|水槽|龙头|门锁|洗手池|电灯|燃气灶|煤气灶|燃气炉|煤气炉).{0,8}(?:坏|漏|不亮|松动|不制冷|不着|打不开|不启动)", message)):
        return True
    filing = permissions.filing_requested(message)
    if not filing:
        return False
    if previous and category != "general" and category != previous:
        return True
    if area and ctx.get("case_area") and area != ctx["case_area"]:
        return True
    return bool("另外" in message and re.search("裂|响|坏|松|掉|破|湿|滴水|漏水", message))


class Turn:
    def __init__(self, store, history, message, request_id):
        self.store = store
        self.history = case_history(history)
        location = LOCATION_PREFIX.match(message)
        self.explicit_place = location[1] if location else None
        if location:
            message = message[location.end():]
        self.raw_message = message
        message = booking.ID.sub(lambda match: booking.normalize_id(match[0]), message)
        self.request_id = request_id
        self.context = prior_context(self.history)
        menu = self.context.pop("slot_menu", [])
        choice = intake_skill.choice_number(message)
        original = message
        self.retry_menu = []
        self.selected_offer = False
        self.offered_menu = None
        if choice and menu:
            index = booking.number(choice[1]) - 1
            if 0 <= index < len(menu):
                message = menu[index]
                self.selected_offer = True
            else:
                self.retry_menu = menu
                self.context["slot_menu"] = menu
        else:
            message = intake_skill.resolve_reply(self.history, message)
        self.unresolved_choice = bool(choice and message == original and not self.selected_offer)
        self.trace = []
        self._writes = {}
        self._created_ticket = None
        self.message = message
        self.permission_text = message
        previous = self.history[-1] if self.history and self.history[-1].get("role") == "assistant" else {}
        last_reply = previous.get("content", "")
        if (booking.ID.fullmatch(message.strip()) and ("哪" in last_reply or "请回复单号" in last_reply)
                and message.strip() in {booking.normalize_id(i) for i in booking.ID.findall(last_reply)}):
            if len(self.history) >= 2 and self.history[-2].get("role") == "user":
                self.permission_text = self.history[-2]["content"] + " " + message
        category = booking.category_of(message)
        mentioned_areas = equipment.areas_in(message)
        area = self.explicit_place or (next(iter(mentioned_areas)) if len(mentioned_areas) == 1 else "")
        if (self.context.pop("ended_intake", False) or starts_new_case(self.context, message, category, area)
                or intake_skill.changes_subject(self.history, message)):
            self.context = {"case_started": True}
            if self.permission_text == message:
                self.history = []
            named = booking.ID.search(message)
            if named:
                records = store.execute("lookup_records", {"kind": "tickets", "ticket_id": named.group().upper()})
                if records.get("records"):
                    ticket = records["records"][0]
                    self.context.update(active_ticket=ticket["id"], case_category=ticket["category"])
                    if domain.NO_VISIT_NOTICE in ticket["constraints"]:
                        self.context["no_visit"] = True
        if category != "general":
            self.context.setdefault("case_category", category)
        if area:
            self.context.setdefault("case_area", area)
        if self.explicit_place:
            self.context["selected_place"] = self.explicit_place
        safety_answer = intake_skill.confirmed_observation(self.history, message)
        self.danger_report = safety_answer if safety_answer != message else self.permission_text
        self.danger = permissions.reported_danger(self.danger_report, self.context.get("case_category"))
        pending_offer = self.context.pop("awaiting_filing", None)
        self.confirmed_scope = accepted_offer(self.history, pending_offer, self.permission_text)
        if self.confirmed_scope == "visit" and (self.context.get("no_visit") or self.context.get("choose_time")):
            self.confirmed_scope = ""
        self.confirmed_description = (pending_offer["description"]
                                      if self.confirmed_scope and isinstance(pending_offer, dict) else "")
        self.visit_inquiry = permissions.apply_intent(self.context, self.permission_text, self.confirmed_scope)
        pending_outage = self.context.pop("outage_report", "")
        confirms_outage = self.confirmed_scope == "file" or permissions.FILING_COMMAND.fullmatch(message.strip())
        self.outage_report = pending_outage if pending_outage and confirms_outage else message
        self.outage_kind = outages.reported_kind(self.outage_report)
        self.device_query = (equipment.RECORD_QUERY.search(message) and not self.danger and not booking.ID.search(message)
                             and not permissions.filing_requested(message) and not permissions.explicit_booking(message)
                             and not self.visit_inquiry)
        offers = self.context.get("offered_slots") or []
        if (offers and booking.CLOCK.search(message) and not permissions.READ_REQUEST.search(message)
                and not self.context.get("no_visit") and not permissions.is_question(message)
                and not permissions.DECLINE_SLOT.search(message)
                and not permissions.HYPOTHESIS.search(message) and not permissions.NO_WRITE.search(message)
                and len(booking.time_filter(message, offers)) == 1):
            self.selected_offer = True
            self.context["filing_consent"] = True
            self.context.pop("read_only", None)
        if permissions.RESCHEDULE.search(message) or (
            self.context.get("active_ticket") and (booking.ID.search(message) or booking.REFERENCE.search(message))
            and permissions.explicit_booking(message)
        ):
            self.context["pending_reschedule"] = True
        automatic = self.confirmed_scope == "visit" or permissions.requests_dispatch(self.permission_text)
        timing = permissions.time_preference(message)
        if permissions.ASK_BEFORE_DISPATCH.search(self.permission_text) or permissions.BROWSE_FIRST.search(self.permission_text):
            self.context["choose_time"] = True
        elif self.selected_offer or (automatic and permissions.explicit_booking(self.permission_text)
                                     and permissions.FLEXIBLE_TIME.search(self.permission_text)):
            self.context.pop("choose_time", None)
        if (self.confirmed_scope == "file" or self.context.get("no_visit") or self.context.get("read_only") or self.selected_offer
                or self.context.get("choose_time")
                or permissions.ASK_BEFORE_DISPATCH.search(self.permission_text)
                or permissions.BROWSE_FIRST.search(self.permission_text)
                or (not automatic and booking.CLOCK.search(timing))):
            self.context.pop("auto_dispatch", None)
        elif automatic and self.visit_authorized and (
            self.context.get("filing_consent") or self.context.get("pending_reschedule")
            or self.context.get("active_ticket") and permissions.explicit_booking(self.permission_text)
        ):
            self.context["auto_dispatch"] = True
        if timing and (self.context.get("auto_dispatch") or (
                permissions.AVAILABILITY_STATEMENT.search(timing) and not permissions.is_question(message)
                and not permissions.HYPOTHESIS.search(message))):
            self.context["requested_time"] = timing
        elif self.context.get("auto_dispatch") and permissions.ANY_TIME.search(message):
            self.context.pop("requested_time", None)
        if ((booking.CLOCK.search(message) or booking.TIME_WORDS.search(message))
                and (self.visit_authorized or self.context.get("pending_reschedule"))
                and not self.visit_inquiry and not permissions.DECLINE_SLOT.search(message)
                and not self.context.get("auto_dispatch") and timing):
            self.context["requested_time"] = timing

        self.observations = safety_answer
        if not self.context.get("active_ticket"):
            save = not (self.confirmed_scope or self.unresolved_choice or self.device_query or permissions.SMALL_TALK.fullmatch(message)
                        or permissions.AGREEMENT.fullmatch(safety_answer))
            remembered = intake_skill.remember_observations(self.history, self.context, safety_answer if save else "")
            self.observations = remembered or message
        else:
            self.context.pop("clarification", None)
        place = self.context.get("selected_place") or self.context.get("case_area", "")
        self.equipment = equipment.identify(store.room_devices(), self.observations, place)
        if self.equipment.candidates:
            trades = {device["category"] for device in self.equipment.candidates}
            self.context["case_category"] = trades.pop() if len(trades) == 1 else "general"
        elif self.equipment.status == "unlisted":
            self.context["case_category"] = equipment.unlisted_trade(self.observations)
        elif fit := self.dispatch_category():
            self.context["case_category"] = fit
        self.filing_command = bool(permissions.FILING_COMMAND.fullmatch(message.strip()))
        self.needs_report_detail = (self.filing_command and not self.context.get("active_ticket")
                                    and not self.report_description(model_ready=True))

    def report_description(self, *, model_ready):
        notes = self.context.get("case_notes", [])
        repair_context = (self.equipment.status != "inapplicable" or bool(self.context.get("case_category"))
                          or any(intake_skill.FAULT.search(note) for note in notes)
                          or any((entry.get("context") or {}).get("awaiting_filing") for entry in self.history))
        return intake_skill.filing_description(notes, model_ready=model_ready and repair_context)

    @property
    def visit_authorized(self):
        ctx = self.context
        return not ctx.get("no_visit") and (ctx.get("no_visit") is False or self.selected_offer
                                            or bool(ctx.get("conditional_slot")))

    @property
    def automatic_dispatch(self):
        return (self.context.get("auto_dispatch") and self.visit_authorized
                and not (self.context.get("read_only") or self.unresolved_choice or self.visit_inquiry
                         or self.danger or self.outage_kind or permissions.SMALL_TALK.fullmatch(self.message)
                         or permissions.ASK_BEFORE_DISPATCH.search(self.permission_text)))

    def named_workers(self):
        source = " ".join((self.observations, self.permission_text, self.context.get("requested_time", "")))
        return booking.named_workers(source, self.store.workers)

    def dispatch_category(self):
        return equipment.dispatch_category(self.equipment.status, self.equipment.asset, self.observations)

    def dispatch_plan(self, category):
        """Use verified shifts and only timing constraints carried by this repair."""
        source = self.context.get("requested_time", "")
        required = bool(self.context.get("conditional_slot"))
        preference = f"租客提出的时间要求：{source}。" if source else ""
        if not category:
            return booking.DispatchPlan([], preference + "维修工种或设备待管家核实。", required)
        preference_text = self.observations + "。" + self.permission_text
        if re.search(r"(?:不要|不想|别找|不找|别叫|别安排|不接受|换掉)[^，。；]{0,8}师傅", preference_text):
            return booking.DispatchPlan([], preference + "师傅人选需要重新核对。", required)
        result = self.roster_for(category)
        if not result.get("ok"):
            return booking.DispatchPlan([], preference + result["error"], required)
        options = booking.worker_slots(result["workers"], source, self.named_workers())
        options.sort(key=lambda match: (match[1], bool(match[0].get("backup_for"))))
        reason = "没有找到符合租客要求的同工种师傅和班次。" if not options else "符合要求的班次刚被占用，请重新协调。"
        return booking.DispatchPlan([(worker["id"], slot) for worker, slot in options], preference + reason, required)

    def slot_selected(self, proposed):
        """Resolve a selection from the user's text, never from LLM-generated arguments."""
        if not isinstance(proposed, str):
            return False
        if self.automatic_dispatch:
            return bool(booking.time_filter(self.context.get("requested_time", ""), [proposed]))
        ordinal = permissions.ORDINAL.fullmatch(self.message.strip())
        if ordinal:
            offered = self.context.get("offered_slots", [])
            i = booking.number(ordinal[1]) - 1
            return 0 <= i < len(offered) and offered[i] == proposed
        source = permissions.time_preference(self.message) or self.context.get("requested_time", "")
        if source:
            if not booking.time_filter(source, [proposed]):
                return False
            # A bare clock with multiple dates, or a day with several remaining
            # slots, is a choice for the resident unless any match was authorized.
            matches = booking.time_filter(source, sorted(self.available_slots()))
            if self.context.get("conditional_slot"):
                return proposed in matches
            return len(matches) == 1
        if self.context.get("conditional_slot") or re.search("最早|任一|任意|都行|都可以", self.message):
            return True
        return None

    def available_slots(self):
        return {slot for call in self.trace if call["tool"] == "find_workers" and call["result"].get("ok")
                for worker in call["result"]["workers"] for slot in worker["slots"]}

    def roster_for(self, category):
        for call in reversed(self.trace):
            args = call["args"]
            if (call["tool"] == "find_workers" and isinstance(args, dict)
                    and args.get("category") == category and not args.get("slot")):
                return call["result"]
        return self.tool("find_workers", {"category": category})

    def file_report(self, *, model_ready=False):
        """Execute an authorized filing from tenant evidence, keeping unverified visits pending."""
        ctx = self.context
        if (not ctx.get("filing_consent") or ctx.get("read_only")
                or (ctx.get("conditional_slot") and not self.automatic_dispatch)
                or self.unresolved_choice or self.visit_inquiry or self.danger or booking.ID.search(self.message)):
            return None
        if ctx.get("active_ticket"):
            if not self.filing_command:
                return None
            existing = self.tool("lookup_records", {"kind": "tickets", "ticket_id": ctx["active_ticket"]})
            rows = existing.get("records") or []
            return snapshot(rows[0]) if rows else "暂时无法核实原工单，请先核对单号。"
        offered_filing = self.history and (self.history[-1].get("context") or {}).get("awaiting_filing")
        description = self.confirmed_description or self.report_description(model_ready=model_ready or offered_filing)
        if not description:
            return None
        category = ctx.get("case_category", "general")
        args = {"title": description[:60], "description": description, "category": category}
        if not self.equipment.asset and self.visit_authorized and ctx.get("requested_time"):
            args["schedule_note"] = f"租客提出的上门时间：{ctx['requested_time']}。维修工种和可约师傅待管家核实。"
        result = self.tool("create_ticket", args, allow_pending=True)
        if not result.get("ok"):
            return result["error"]
        ticket = result["ticket"]
        reply = snapshot(ticket)
        if (ticket.get("assessment") or {}).get("dispatch") and not ticket["slot"]:
            reply += " " + ticket["assessment"]["dispatch"]
        return reply

    def offer_repair(self, args):
        """Make the next short answer unambiguous without creating or editing any ticket."""
        if not isinstance(args, dict) or args.get("scope") not in ("visit", "file"):
            return {"ok": False, "error": "请指定是只登记还是安排上门。"}
        scope = args["scope"]
        if (self.unresolved_choice or self.device_query or self.visit_inquiry or self.danger or self.outage_kind
                or self.context.get("active_ticket") or self.context.get("filing_consent")
                or permissions.READ_REQUEST.search(self.permission_text)
                or permissions.DECLINE_FILING.search(self.permission_text) or permissions.PAUSE.search(self.permission_text)
                or any(call["tool"] in WRITE_TOOLS for call in self.trace)):
            return {"ok": False, "error": "请先处理租客本轮的询问或已明确的请求。"}
        if scope == "visit" and (self.context.get("no_visit") or self.context.get("choose_time")
                                 or not self.dispatch_category()):
            return {"ok": False, "error": "请先明确设备或上门安排；也可以单独征求登记给管家的同意。"}
        description = intake_skill.filing_description(self.context.get("case_notes", []), model_ready=True)
        quote = args.get("observation")
        if not isinstance(quote, str) or quote.strip(" 。！") not in permissions.clauses(description):
            return {"ok": False, "error": "请根据租客原话引用一个具体故障现象，信息不足时先追问。"}
        self.context["awaiting_filing"] = {"scope": scope, "description": description}
        item = f"{self.equipment.asset['name']}的情况已了解。" if self.equipment.asset else "你描述的情况已了解。"
        question = "需要我安排符合你要求的师傅上门检查吗？" if scope == "visit" else "需要我先登记给管家跟进吗？"
        return {"ok": True, "question": item + question}

    def needs_booking_check(self):
        return (self.confirmed_scope != "file" and self.dispatch_category() and self.visit_authorized
                and self.context.get("requested_time") and self.context.get("filing_consent")
                and not (self.context.get("active_ticket") or self.context.get("read_only") or self.visit_inquiry
                         or self.danger))

    def requested_booking(self):
        """Find the authorized time in this turn's live roster, preserving a conditional request."""
        category = self.dispatch_category()
        result = self.roster_for(category)
        if not result.get("ok"):
            return {}, result["error"]
        named = self.named_workers()
        options = booking.worker_slots(result["workers"], self.context["requested_time"], named)
        if not options:
            if self.context.get("conditional_slot") or named:
                return {}, "这个时段没有符合要求的师傅。你方便换个时间或师傅吗？"
            return {"schedule_note": "租客所选时段没有可用的同工种师傅，已转管家调度。"}, ""
        for worker, slot in options:
            if self.slot_selected(slot):
                return {"worker_id": worker["id"], "slot": slot}, ""
        times = "、".join(sorted({slot for _, slot in options}))
        return {}, "可以安排的时段有 " + times + "。你想选哪个时段？"

    def tool_arguments(self, name, proposed):
        """Supply evidence, location and entry restrictions from the resident's actual conversation."""
        if not isinstance(proposed, dict):
            return proposed
        args = proposed.copy()
        if isinstance(args.get("ticket_id"), str):
            args["ticket_id"] = booking.normalize_id(args["ticket_id"])
        match = self.equipment
        asset = match.asset if match else None
        case_trade = self.context.get("case_category")
        if case_trade and name in {"create_ticket", "find_workers"}:
            if (match.status != "inapplicable" or self.dispatch_category()
                    or (name == "find_workers" and self.context.get("active_ticket"))):
                args["category"] = case_trade
        if name == "create_ticket":
            description = args.get("description")
            if isinstance(description, str) and description.strip():
                args["description"] = intake_skill.grounded_phenomenon(description, self.observations)
            args["observations"] = self.observations
            place = (asset or {}).get("area") or self.context.get("selected_place") or self.context.get("case_area")
            if place:
                resident = self.store.resident
                address = resident["building"] if place == "公共区域" else resident["location"]
                args["location"] = address + " " + place
            elif match and match.status != "inapplicable":
                args["location"] = self.store.resident["location"]
        if name == "lookup_records" and args.get("kind") == "manuals" and asset:
            args["model"] = asset["model"]
        action = args.get("action") if name == "update_ticket" else None
        args.pop("allow_backup", None)
        if (name == "create_ticket" and args.get("worker_id")) or action == "reschedule":
            args["allow_backup"] = not self.named_workers()
        if action == "escalate":
            args["note"] = self.danger_report
        elif action in ("append", "reopen"):
            args["note"] = self.permission_text
        # The model cannot add or lift a resident's entry restriction on its own.
        args.pop("no_visit", None)
        if self.context.get("no_visit") and (name == "create_ticket" or action in ("append", "escalate", "reopen")):
            args["no_visit"] = True
        elif action == "reschedule" and self.context.get("no_visit") is False:
            args["no_visit"] = False
        return args

    def tool(self, name, args, *, allow_pending=False, dispatch=None):
        args = self.tool_arguments(name, args)
        is_write = name in WRITE_TOOLS
        if name == "create_ticket" and self._created_ticket is not None:
            # All create proposals in this turn refer to the same set of tenant observations.
            result = {**self._created_ticket, "reused": True}
            self.trace.append({"tool": name, "args": args, "result": result})
            return result
        booking_question = ""
        if (name == "create_ticket" and isinstance(args, dict) and self.automatic_dispatch
                and not (args.get("urgent") or args.get("incident_id") or self.context.get("active_ticket")
                         or self.needs_report_detail or not self.context.get("filing_consent"))):
            dispatch = self.dispatch_plan(self.dispatch_category())
            for key in ("worker_id", "slot", "schedule_note", "allow_backup"):
                args.pop(key, None)
            contact = [part for part in permissions.clauses(self.observations + "。" + self.permission_text)
                       if permissions.VISIT_CONTACT.search(part)]
            if contact:
                args["constraints"] = "；".join(dict.fromkeys(contact))
        elif (name == "create_ticket" and isinstance(args, dict) and not any(args.get(key) for key in
                ("worker_id", "slot", "urgent", "incident_id")) and self.needs_booking_check()):
            plan, booking_question = self.requested_booking()
            args.pop("schedule_note", None)
            args.update(plan)
            if plan.get("worker_id"):
                args["allow_backup"] = not booking.named_workers(self.observations, self.store.workers)
            if booking_question and allow_pending and not self.context.get("conditional_slot"):
                args["schedule_note"] = "已记录租客希望上门的时间：" + self.context["requested_time"] + "。师傅和时段待管家核实。"
                booking_question = ""
        checked = args
        if dispatch and dispatch.options:
            worker, slot = dispatch.options[0]
            checked = dict(args, worker_id=worker, slot=slot)
        signature = (name, json.dumps(args, ensure_ascii=False, sort_keys=True), dispatch is not None)
        if booking_question:
            result = {"ok": False, "code": "booking_unconfirmed", "error": booking_question}
        elif (name in ("find_workers", "create_ticket") and isinstance(args, dict)
                and self.context.get("case_category") == "gas" and args.get("category") != "gas"):
            result = {"ok": False, "error": "本次报修的是燃气具，请使用 gas 工种并核对排班。"}
        elif name not in TOOLS:
            result = {"ok": False, "error": "未提供此工具。"}
        elif not isinstance(args, dict):
            result = {"ok": False, "error": "工具参数必须为对象。"}
        elif name == "update_ticket" and not isinstance(args.get("action"), str):
            result = {"ok": False, "error": "工单更新动作必须为文本。"}
        elif is_write and (denial := permissions.mutation_denial(self, name, checked, automatic=dispatch is not None)):
            result = {"ok": False, "code": "permission_required", "error": denial}
        elif name == "find_workers" and self.unresolved_choice:
            result = {"ok": False, "code": "choice_unresolved", "error": "该序号没有对应选项，请先向租客确认含义。"}
        elif is_write and signature in self._writes:
            result = self._writes[signature]
        else:
            logical_id = f"{self.request_id}:{len(self._writes) + 1}" if is_write else ""
            result = self.store.execute(name, args, request_id=logical_id, dispatch=dispatch)
            if is_write:
                self._writes[signature] = result
            ticket = result.get("ticket") if result.get("ok") else None
            if ticket:
                if name == "create_ticket":
                    self._created_ticket = result
                self.context["active_ticket"] = ticket["id"]
                self.context["case_category"] = ticket["category"]
        self.trace.append({"tool": name, "args": args, "result": result})
        return result

    def response(self, text, **extra):
        # Scope the selected area to this request. A booking clarification can
        # legitimately contain a roster lookup and must retain the user's pick.
        saved = any(call["result"].get("ok") and call["result"].get("ticket") for call in self.trace)
        answered_query = (self.context.get("read_only") or INQUIRY.search(self.message)) and (
            self.trace and all(call["tool"] in READ_TOOLS for call in self.trace)
            and not text.rstrip().endswith(("？", "?"))
        )
        if saved:
            last_write = next(c for c in reversed(self.trace) if c["result"].get("ticket"))
            receipt = last_write["result"]["ticket"]
            review = receipt.get("assessment") or {}
            if review.get("fee_state") == "awaiting" and receipt["priority"] != "urgent":
                cause = "自行改装" if re.search("改装|拆改", review.get("facts", "")) else "外力损坏"
                text += f" 按你描述的{cause}情况，模拟维修费为 80 元。你可以在工单里确认，也可以告诉我有异议。确认前不安排上门。"
            elif (receipt["priority"] != "urgent" and review and not receipt.get("incident_id")
                  and (last_write["tool"] == "create_ticket" or last_write["args"].get("action") == "append")):
                if review.get("fee_state") == "disputed":
                    text += " 复核前暂停派单。"
                elif review.get("rule") == "F04" and receipt.get("assignee") != outages.QUEUE:
                    text += " 费用要等管家核实原因后才能确定。"
                else:
                    text += " 按设备保修记录和你描述的情况，费用初判为" + review["payer"] + "。"
            if domain.NO_VISIT_NOTICE in receipt.get("constraints", "") and not receipt.get("slot"):
                text += " 没有安排上门。"
            for key in ("pending_reschedule", "requested_time", "offered_slots", "conditional_slot", "filing_consent", "auto_dispatch",
                        "awaiting_filing", "case_notes"):
                self.context.pop(key, None)
        elif ("awaiting_filing" not in self.context and not extra.get("error")
              and (offer := permissions.confirmation_offer(text))):
            self.context["awaiting_filing"] = offer
        if not saved and any(call["tool"] == "find_workers" and call["result"].get("ok") for call in self.trace):
            preference = permissions.time_preference(self.message)
            if preference and not permissions.DECLINE_SLOT.search(self.message):
                self.context["requested_time"] = preference
            available = self.available_slots()
            dates = re.findall(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text)
            self.context["offered_slots"] = (self.offered_menu if self.offered_menu is not None
                                             else list(dict.fromkeys(slot for slot in dates if slot in available)))
            if self.offered_menu:
                self.context["slot_menu"] = self.offered_menu
        elif not self.retry_menu:
            self.context.pop("offered_slots", None)
        if saved or answered_query:
            self.context.pop("selected_place", None)
        # Chat bubbles are plain text. Preserve numbered instructions and device labels.
        text = re.sub(r"(\*\*|__)([^\n]+?)\1", r"\2", text)
        return {"reply": text, "trace": self.trace, "mode": llm.mode(), "context": self.context, **extra}


def _history_messages(history):
    messages = []
    for item in history[-16:]:
        if item.get("role") not in {"user", "assistant"} or not item.get("content"):
            continue
        text = item["content"]
        if item["role"] == "user":
            text = LOCATION_PREFIX.sub("", text, count=1)
        messages.append({"role": item["role"], "content": text})
    return messages


def _read_ticket_status(turn):
    """Answer a factual progress inquiry from current records, including when the model skipped the read."""
    ids = set(booking.ID.findall(turn.message))
    reads = [c for c in turn.trace if c["tool"] == "lookup_records" and c["result"].get("ok")
             and c["args"].get("kind") == "tickets"]
    has_subject = ids or reads or turn.context.get("active_ticket") or "工单" in turn.message
    list_requested = re.search(r"(?:查|看|列).{0,6}(?:我的|本房间|本户|所有|全部)工单|(?:我|本房间).{0,4}有哪些工单", turn.message)
    if not (list_requested or (has_subject and TICKET_STATUS.search(turn.message)) or (ids and INQUIRY.search(turn.message))):
        return None
    if turn.context.get("conditional_slot") or permissions.RESCHEDULE.search(turn.message) or re.search(
        r"公共故障|公共事件|手册|故障码|有空|能来|能上门", turn.message
    ):
        return None
    if not turn.context.get("read_only") and permissions.WRITE_REQUEST.search(turn.message):
        return None
    if not ids and booking.REFERENCE.search(turn.message) and turn.context.get("active_ticket"):
        ids.add(turn.context["active_ticket"])
    lookup = {"kind": "tickets"}
    if len(ids) == 1:
        lookup["ticket_id"] = next(iter(ids))
    result = next((c["result"] for c in reversed(reads)
                   if c["args"] == lookup or c["args"] == {"kind": "tickets"}), None)
    if result is None:
        result = turn.tool("lookup_records", lookup)
    if not result.get("ok"):
        return "暂时未能核实工单进度，请稍后再查。"
    records = [row for row in result["records"] if not ids or row["id"] in ids]
    if not records:
        return "当前住户记录中没有找到对应工单，请核对单号。" if ids else "你这个房间目前没有工单记录。"
    if len(records) == 1:
        turn.context["active_ticket"] = records[0]["id"]
    lines = ["系统当前记录显示，" + snapshot(row) for row in records]
    for missing in sorted(ids - {row["id"] for row in records}):
        lines.append(f"未查到工单 {missing}。")
    return "\n".join(lines)


def _read_equipment(turn):
    room = turn.store.resident["location"]
    for building, number in re.findall(r"(?<![A-Za-z0-9-])([A-Za-z])栋?\s*(\d{3,4})(?!\d)", turn.message):
        if building.upper() + "栋" + number != room:
            return f"你当前登录的是{room}，可以查看本房间的设备资料。"
    rows = turn.tool("lookup_records", {"kind": "devices"})["records"]
    place = turn.explicit_place or (turn.context.get("case_area", "") if "这台" in turn.message else "")
    match = equipment.identify(rows, turn.message, place)
    if match.status in {"conflict", "unlisted"}:
        return f"{room}没有与这段描述相符的设备记录，保修状态待核对。"
    areas = equipment.areas_in(place or turn.message)
    records = match.candidates or [r for r in rows if not areas or r["area"] in areas]
    if not records:
        return f"{room}这个位置暂无设备台账。"
    return f"{room}的设备台账显示：\n" + "\n".join(
        f"{d['area']} · {d['name']}（{d['id']}），型号 {d['model']}，{d['warranty']}，保修至 {d['warranty_until']}。"
        + (d["service_record"] if "记录" in turn.message else "") for d in records)


def _read_requested_availability(turn, model_reply=""):
    """A time inquiry can be answered from the roster even when the model omits the read."""
    if (turn.unresolved_choice or turn.context.get("filing_consent")
            or not (turn.visit_inquiry or intake_skill.AVAILABILITY.search(turn.message))):
        return None
    category = turn.context.get("case_category")
    if not category:
        return "你想查哪一类维修的上门时间？我可以按对应工种查当班师傅。"
    result = turn.roster_for(category)
    if not result.get("ok"):
        return result.get("error") or "暂时没有查到排班。"
    options = {}
    for worker, slot in booking.worker_slots(result["workers"], permissions.time_preference(turn.message)):
        options.setdefault(slot, []).append(worker["name"])
    if not options:
        prefix = "当前没有可约的燃气具维修师傅。" if category == "gas" and not result["workers"] else "目前没有符合这个条件的空位。"
        return prefix + ("需要我帮你登记给管家吗？" if not turn.context.get("no_visit") else "")
    # If the model offered a verified subset with full dates, preserve the order the tenant saw.
    shown = list(dict.fromkeys(s for s in booking.SLOT.findall(model_reply) if s in options)) or sorted(options)
    turn.offered_menu = shown
    rows = [f"{n}. {slot}（{'、'.join(options[slot])}）" for n, slot in enumerate(shown, 1)]
    lead = "目前可以约这些时段。"
    if turn.context.get("active_ticket") and (permissions.KEEP_BOOKING.search(turn.message)
                                              or permissions.RESCHEDULE.search(turn.message)):
        current = turn.tool("lookup_records", {"kind": "tickets", "ticket_id": turn.context["active_ticket"]})
        ticket = next(iter(current.get("records", [])), {})
        if ticket.get("slot"):
            lead = f"你原来的预约是 {ticket['slot']}，由{ticket['assignee']}跟进。可改约的时段如下。"
    ask = " 想预约可以回复序号。" if not turn.context.get("no_visit") else " 这次只查空位。"
    return lead + "\n" + "\n".join(rows) + "\n" + ask.strip()


def _model_turn(turn):
    resident = turn.store.resident
    now = datetime.now(booking.TZ).isoformat(timespec="minutes")
    instructions = PROMPT.read_text(encoding="utf-8") + "\n\n" + INTAKE_INSTRUCTIONS.read_text(encoding="utf-8")
    instructions += "\n\n当前身份为租客。公寓当地时间 " + now
    instructions += "\n系统已核对的房间：" + resident["location"]
    instructions += "\n当前使用的模型 ID：" + os.environ.get("LLM_MODEL", "")
    instructions += "\n本轮保留的约束：" + json.dumps(
        {key: turn.context[key] for key in ("read_only", "no_visit", "active_ticket", "selected_place",
                                          "filing_consent") if key in turn.context},
        ensure_ascii=False,
    )
    if turn.raw_message != turn.message:
        instructions += "\n系统核实的本轮简短回复含义：" + json.dumps(turn.message, ensure_ascii=False)
    can_file = (turn.context.get("filing_consent") and not turn.context.get("read_only")
                and not turn.unresolved_choice and not turn.needs_report_detail)
    if can_file:
        instructions += "\n本次登记已获租客同意。现有情况足以登记时直接调用 create_ticket，型号未知可留待管家核实。"
    elif turn.needs_report_detail:
        instructions += "\n租客已同意登记，目前缺少具体故障现象。结合租客说过的设备或位置，问一个能补全现场情况的问题。"
    else:
        instructions += "\n本轮无新建工单授权。需要登记时先向租客确认。"
    match = turn.equipment
    if match.asset:
        asset = match.asset
        facts = {k: asset[k] for k in ("id", "location", "name", "category", "model", "warranty_until")}
        facts["warranty"] = equipment.warranty_on(asset, now[:10])
        instructions += "\n本轮已从登录房间台账核实的设备：" + json.dumps(facts, ensure_ascii=False)
        guides = assessment.manuals_for(turn.store.fixture["manuals"], asset, turn.observations)
        instructions += "\n已按型号和现场现象检索到的手册条目：" + json.dumps(guides, ensure_ascii=False)
        instructions += "。手册未收录的故障码保留待核。"
    elif match.status == "unlisted":
        instructions += ("\n本房间台账未收录租客所报的设备，型号、品牌和保修均以租客实际提供的信息为限。"
                         "取得授权即可登记待管家核实。只查询对应工种，无匹配师傅时由管家调度。")
    elif match.status in {"ambiguous", "conflict"}:
        instructions += "\n本次设备与台账尚未唯一对应。取得授权可登记待管家核对，保修待核。"
        if match.candidates:
            candidates = [{k: d[k] for k in ("id", "area", "name", "model")} for d in match.candidates]
            instructions += " 台账候选：" + json.dumps(candidates, ensure_ascii=False)
    if safety := intake_skill.known_safety_facts(turn.observations):
        instructions += ("\n租客已经确认的现场安全情况：" + "、".join(safety) +
                         "。沿用这些回答，只有租客补充了新的情况才重新核对。")
    is_gas = turn.context.get("case_category") == "gas"
    if is_gas:
        instructions += ("\n当前处理燃气灶报修。可以引用已知现象，未知型号和原因可交管家核实。"
                         "只登记给管家时，可把未知项留在记录里。不要让租客试点火或靠近检查设备。")
    allowed_tools = TOOLS
    if turn.unresolved_choice:
        allowed_tools = {"lookup_records"}
        instructions += ("\n本轮的数字无法对应上一轮的选项、数量或故障码。请直接问这个数字指什么，"
                         "可以结合上一问换个说法。用户还没有回答那个问题，请保留原来的未知状态，"
                         "不要猜它代表哪种现象，不要据此给出诊断或预约。")
        if turn.retry_menu:
            instructions += " 可选的预约时段：" + json.dumps(turn.retry_menu, ensure_ascii=False)
    elif not can_file:
        allowed_tools = TOOLS - {"create_ticket"}
    awaiting_decision = not (can_file or turn.unresolved_choice or turn.visit_inquiry or turn.device_query
                             or turn.context.get("active_ticket") or turn.outage_kind or turn.danger)
    if awaiting_decision and not intake_skill.AVAILABILITY.search(turn.message):
        allowed_tools -= {"find_workers"}
    offered_tools = [schema for schema in TOOL_SCHEMAS if schema["function"]["name"] in allowed_tools]
    if awaiting_decision:
        offered_tools.append(OFFER_REPAIR)
        instructions += ("\n故障已清楚且需要再次向租客取得授权时，调用 offer_repair 提出一个待确认的操作。"
                         "租客已提供的到访时间范围会保留。取得上门同意后由系统核对排班并办理。")
    history = _history_messages(turn.history)
    if history and turn.observations != turn.message:
        history.insert(0, {"role": "user", "content": "本次报修中已经提供的情况：" + turn.observations})
    messages = [{"role": "system", "content": instructions}, *history,
                {"role": "user", "content": turn.raw_message}]
    recovered_empty = False
    corrected_reply = False
    deadline = monotonic() + 100
    for _ in range(7):
        if monotonic() >= deadline:
            raise llm.ProviderError("本轮等待模型超时，请稍后重试。")
        try:
            answer = llm.complete(messages, offered_tools)
            calls = answer.get("tool_calls") or []
            reply = answer.get("content")
            if not calls and (not isinstance(reply, str) or not reply.strip()):
                raise llm.EmptyReply("模型未提供可用回复。")
        except llm.EmptyReply:
            receipt = write_summary(turn.trace)
            if receipt:
                return turn.response(receipt)
            next_reply = _read_ticket_status(turn) or _read_requested_availability(turn)
            if next_reply:
                return turn.response(next_reply)
            if recovered_empty:
                if turn.context.get("filing_consent") or turn.context.get("pending_reschedule"):
                    return turn.response("这次没有取得办理回执，工单或预约还没有确认。可以再发一次刚才的办理要求。")
                return turn.response("刚才没收到完整回复。你可以接着补充情况，或再发一次刚才的消息。")
            # Retry generating the next step with the existing tool results, never replay the turn.
            recovered_empty = True
            messages[0]["content"] += "\n上一条没有可显示的答复。请依据本轮工具结果和租客要求继续处理。"
            continue
        if not calls:
            attempted_write = any(c["tool"] in WRITE_TOOLS for c in turn.trace)
            failed_visit = any(c["tool"] == "create_ticket" and isinstance(c["args"], dict) and c["args"].get("worker_id")
                               and c["result"].get("code") == "permission_required" for c in turn.trace)
            if (failed_visit and not turn._created_ticket and can_file and turn.equipment.status == "unlisted"
                    and turn.visit_authorized and (receipt := turn.file_report(model_ready=True))):
                return turn.response(receipt)
            if not attempted_write:
                status = _read_ticket_status(turn)
                if status:
                    return turn.response(status)
                availability = _read_requested_availability(turn, reply)
                if availability:
                    return turn.response(availability)
            expects_write = (bool(permissions.WRITE_REQUEST.search(turn.message))
                             and not turn.context.get("read_only") and not turn.visit_inquiry)
            text = reply.strip()
            grounded = ground_reply(turn.trace, text, expects_write)
            new_report = not (turn.context.get("active_ticket") or booking.ID.search(turn.message))
            unsafe = intake_skill.gas_reply_issue(grounded, safety) if is_gas else ""
            unsupported = grounded != text and not attempted_write and (can_file or new_report)
            if (unsafe or unsupported) and not corrected_reply:
                corrected_reply = True
                messages[0]["content"] += "\n" + (unsafe or "刚才的回复提到尚无工具回执的办理结果。")
                if can_file:
                    messages[0]["content"] += ("若已判断可以登记，请现在调用 create_ticket。只登记时省略师傅和时段。"
                                               "如果缺少会影响办理的事实，请自然地向租客追问。")
                else:
                    messages[0]["content"] += ("请回应租客刚说的内容和接下来可以做什么。"
                                               "可以询问是否需要登记，不能声称已经办理或安排上门。")
                continue
            if unsafe:
                if can_file:
                    return turn.response("情况已收到。工单还未生成，你可以重试登记。请先停用有故障的燃气具。")
                return turn.response("情况已收到。请先停用有故障的燃气具。需要我把情况登记给管家吗？")
            if unsupported and can_file and (receipt := turn.file_report(model_ready=True)):
                return turn.response(receipt)
            if not attempted_write and match.status == "unlisted":
                grounded = equipment.ground_unlisted_reply(grounded, turn.observations)
            return turn.response(grounded)
        if not isinstance(calls, list) or len(calls) > 10:
            raise llm.ProviderError("模型工具调用数量或格式异常。")
        batch = []
        for call in calls:
            if (not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"]
                    or not isinstance(call.get("function"), dict) or not isinstance(call["function"].get("name"), str)):
                raise llm.ProviderError("模型返回的工具调用格式无效。")
            batch.append({"id": call["id"], "type": "function", "function": call["function"]})
        assistant = {"role": "assistant", "content": answer.get("content"), "tool_calls": batch}
        if isinstance(answer.get("reasoning_content"), str):
            assistant["reasoning_content"] = answer["reasoning_content"]
        messages.append(assistant)
        for call in batch:
            function = call["function"]
            name = function.get("name", "")
            try:
                args = json.loads(function.get("arguments") or "{}")
            except (ValueError, TypeError):
                args = None
            if name == OFFER_REPAIR["function"]["name"] and OFFER_REPAIR in offered_tools:
                result = turn.offer_repair(args)
                if result["ok"]:
                    return turn.response(result["question"])
            else:
                result = turn.tool(name, args)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)})
    raise llm.ProviderError("已达到单轮工具调用上限。请根据现有工单继续处理。")


def _known_reply(turn):
    """Handle a verified business branch before asking the model to compose or use tools."""
    if turn.danger:
        return followup.urgent(turn)
    handlers = (followup.outage_report, followup.amend, followup.public_incident, followup.dispatch_pending_ticket,
                followup.reschedule, followup.confirm_repair)
    for handler in handlers:
        if reply := handler(turn):
            return reply
    if (turn.filing_command or turn.confirmed_description) and (receipt := turn.file_report()):
        return receipt
    if (turn.automatic_dispatch and turn.equipment.status not in {"ambiguous", "conflict"}
            and (receipt := turn.file_report())):
        return receipt
    text = turn.message
    if turn.context.get("active_ticket") and TICKET_STATUS.search(text):
        if status := _read_ticket_status(turn):
            return status
    if (turn.visit_inquiry or intake_skill.AVAILABILITY.search(text)) and booking.TIME_WORDS.search(text):
        if availability := _read_requested_availability(turn):
            return availability
    if guidance := intake_skill.guided_self_check(turn):
        return guidance
    pauses = permissions.PAUSE.search(text) or permissions.DECLINE_FILING.search(text)
    if (pauses and not turn.context.get("active_ticket") and not permissions.is_question(text)
            and not re.search("查|教我|怎么|帮我看", text) and not permissions.filing_requested(text)):
        turn.context = {"ended_intake": True}
        if re.search("凉了|扣牢了|修好了|恢复了|解决了", text):
            return "好，既然已经恢复，这次就不报修了。"
        return ("好的，这次就到这里。需要维修时再告诉我。" if "不用了" in text
                else "好的，这次不用登记，也没有安排上门。")
    if turn.device_query:
        return _read_equipment(turn)
    return None


def run_turn(store, history, message, request_id):
    turn = Turn(store, history, message, request_id)
    try:
        if llm.mode() == "model" and (reply := _known_reply(turn)):
            return turn.response(reply)
        return _model_turn(turn)
    except llm.ProviderError as exc:
        receipt = write_summary(turn.trace)
        if not receipt:
            receipt = "本轮尚未确认业务变更。"
        return turn.response(str(exc) + "\n" + receipt, error=str(exc))
