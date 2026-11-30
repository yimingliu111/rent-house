"""Check resident consent before executing model-proposed changes."""
import re

from . import assessment, booking

READ_REQUEST = re.compile(r"只.{0,3}(?:查|想知道|咨询)|(?:先|帮我|请).{0,3}查(?:一?下|询|查)|(?:别|不要|不用|暂不|不必).{0,4}(?:报修|建单|登记)")
QUESTION = re.compile(r"[吗么？?]|是否|能否|可否|能不能|可不可以|有没有|有无|什么时候|如何|怎么办|能.{0,8}不能")
NO_VISIT = re.compile(r"(?:先别|别|不要|不用|暂不|不许|不准|不必|不想|无需|不同意)(?!动|改动|更改|变更|取消)"
                      r"[^。！!？?\n]{0,7}(?:入户|进屋|上门|来修|派人|派单|派.{0,2}师傅|预约|改约)")
REGISTER_ONLY = re.compile(r"(?:只|仅)(?:帮我|给我)?(?:登记|建单|开单|报修|转管家)")
KEEP_BOOKING = re.compile(r"(?:别|不要|不用|暂不)(?:动|改动|更改|变更|取消).{0,8}(?:预约|安排|时段)")
NO_WRITE = re.compile(r"(?:先别|别|不要|不用|暂不|不必).{0,4}(?:报修|建单|登记|约|派单)")
ALLOW_VISIT = re.compile(r"(?:可以|同意|允许|就|请|需要|帮我|给我)(?:安排|师傅)?(?:入户|进屋|上门|预约|约(?!束|等))")
DISPATCH_REQUEST = re.compile(
    r"(?:^|请|麻烦|帮我|给我|替我|我想|我要|希望)(?:你|您|帮我|尽快|赶紧|现在|直接|就|重新){0,5}"
    r"(?:安排(?:最早的?|就近|尽快)?(?:上门|维修上门)|(?:安排|叫|喊|找|派|请|预约)(?:一个|一位|一名|个|位)?"
    r"(?:维修人员|维修师傅|[\u4e00-\u9fff]{0,3}师傅|水工|电工|人(?=来|上门)))"
    r"|(?:请|麻烦|帮我|给我)(?:帮我|你|您)?(?:直接|尽快)?预约(?:上门|维修|就行|吧|$)"
    r"|(?:尽快|赶紧|马上|直接)(?:上门|过来|来)(?:修|维修)"
    r"|(?:请|麻烦|让)(?:维修)?师傅(?:尽快|早点|直接)?(?:上门|过来修|来修)"
)
FLEXIBLE_TIME = re.compile(
    r"最早|尽快|越快越好|有空就来|有空(?:就|直接)约|随时|任意|都行|都可以|都在家"
    r"|(?:时间|时段|档期)(?:不限|无所谓|你(?:们|来)?定|你决定|你安排|听你的)"
    r"|(?:你|帮我)(?:来)?(?:选|挑)(?:个|一个)?(?:时间|时段|档期)"
)
ANY_TIME = re.compile(r"随时|时间不限|时间无所谓|(?:几点|什么时间|哪个时段)都(?:行|可以)")
AVAILABILITY_STATEMENT = re.compile(r"在家|(?:有|没)空|方便|有时间|没时间|要出门|有人接待|不行")
VISIT_CONTACT = re.compile(r"上门前|入户前|进门前|入户时|先联系|先打电话|电话联系|短信联系|别敲门")
ASK_BEFORE_DISPATCH = re.compile(
    r"等我.{0,8}(?:确认|通知|回复|回家).{0,8}(?:再|以后|之后)|先.{0,8}(?:问我|跟我确认|与我确认|和我确认|报价).{0,10}(?:再|才能)"
    r"|先.{0,8}(?:确认(?:具体)?时间|联系我).{0,8}(?:再约|再安排|再派|再定)"
    r"|(?:不要|别|不用|不能|先不|暂不)(?:替我|帮我|直接)?(?:自动|自行)?(?:选|定|安排)(?:时间|时段|上门)"
    r"|只(?:能|接受|约)(?:在)?[\s。！!]*$"
)
BROWSE_FIRST = re.compile(
    r"(?:(?:先|只|仅)(?:给我|帮我)?(?:看(?:看|一下)?|查(?:查|一下|询)?)|看看|查查|查一下)"
    r".{0,12}(?:档期|时段|排班|空位)|(?:有哪些|还有什么|有没有).{0,7}(?:档期|时段|排班|空位)"
    r"|(?:让我|我想|我来)(?:先|自己)?(?:选|挑)(?:一个|个)?(?:时间|时段|档期)"
)
WRITE_REQUEST = re.compile(r"(?:报修|登记|建单|派单|转管家|改约|改到|改成|改为|约到|约在|就约|请约|帮我约|给我约|安排上门|可以上门|预约|确认关单|重新处理|继续维修)")
CONDITIONAL_BOOK = re.compile(r"(?:如果|要是|假如|若)?(?:有(?:空位?|人|师傅|可用时段|时间)?|可以|能约|可约|能来)(?:的?话)?[，、, ]*(?:就|请直接|直接)(?:帮我|给我|为我)?(?:约|预订|预约|安排|派单|改约|改到|改成)")
CONDITIONAL_FILING = re.compile(r"(?:只有|只在|仅在|如果|要是).{1,40}?才(?:能|可以|同意|允许|帮我|给我)?(?:登记|建单|报修|开单|生成工单|上报)")
RESCHEDULE = re.compile(r"改约|改到|改成|改为|重新预约|换个?(?:时间|时段)|改.{0,3}时间")
RECOVERY = re.compile(r"(?:已经|已|确认).{0,4}(?:恢复|修好|解决|排除|好了)|(?:确实|现在)好了|"
                      r"(?:修好|解决|恢复正常|处理好|正常|没问题)了|可以正常用(?:了|啦)|"
                      r"(?:确认|验收)(?:关单|结单|通过)|验收合格")
UNRESOLVED = re.compile(r"还没(?:有)?(?:修好|解决|恢复|处理好)|仍(?:然)?(?:没好|未修复|未解决|不行)|(?:仍然|还是|依然|继续)(?:在)?(?:渗水|漏水|滴水|打不开|不制冷|响个不停)|(?:仍然?|师傅|维修人员).{0,3}(?:需要|得|要)再来|还是(?:没好|不行|漏水|坏的)|没有(?:修好|解决|恢复)|没修好|未修复|尚未修好|需要(?:返修|继续维修)|请(?:重开|返修|重新处理)")
NEGATED_RECOVERY = re.compile(r"(?:未|还?没(?:有)?|没能|还不能|不能|不敢|尚不|不确定).{0,5}(?:确认|修好|恢复|解决|正常)")
NEGATED_REOPEN = re.compile(r"(?:不(?:是|需要|用|要)|没有说|先别|别|暂不).{0,4}(?:没修好|没有修好|没好|重开|返修|继续维修|重新处理)|(?:不用|无需|不要)(?:再)?(?:返修|重开)")
HYPOTHESIS = re.compile(r"如果|假设|假如|万一|要是")
ORDINAL = re.compile(r"^(?:(?:好的?|那|就|我想|我要|我|麻烦你|请|帮我|给我|选择|选|约|定)[，, ]*)*第?([一二三四五六七八九十\d]+)(?:个|项|档)(?:时段|时间)?(?:吧|就行)?[。！! ]*$")
DECLINE_SLOT = re.compile(r"(?:不要|不用|先别|不想|不选|不约|别选|别约).{0,6}(?:第[一二三四五六七八九十\d]+|[点时]|\d[:：])")
FILING = re.compile(
    r"(?:请|帮我|帮忙|给我|替我|为我|我想|我要|需要|麻烦|可以|同意|确认|直接|先|只|就)"
    r"(?:你们|帮我|给我|替我|安排|直接|先|再|重新)?(?:报修|登记|建单|开单|派单|转(?:交给?)?管家|交给管家|上报|上门|预约|约|关联)"
    r"|(?:请|帮我|给我|我要|我想).{0,6}(?:开|建|提交|发起|提)(?:一[张条份])?(?:维修|报修)?(?:工单|维修单|报修单)"
    r"|(?:请你?|你|帮我|麻烦)(?:喊|叫|找)(?:一?[个位])?(?:人|师傅)(?:过)?来(?:修|维修)"
    r"|^(?:报修|登记|建单|派单|转管家|申请维修|安排上门|预约|约到|约在)(?!服务|流程|页面|系统)"
    r"|(?:报修|登记|建单|上报|预约)(?:一?下|吧|给管家|即可|$)"
)
DECLINE_FILING = re.compile(r"(?:撤销|取消|暂缓|先别|别|不想|不要|不必|不用|暂不|不同意).{0,3}(?:建单|报修|登记)|^算了[。，！! ]*$")
PAUSE = re.compile(r"先不报了?|不报了|先不修|不(?:用|要)?修了|先不用了|先自己.{0,6}(?:试试|找找)|别登记")
CORRECTION = re.compile(r"更正|纠正|说错了|写错了|记错了|(?:位置|房间|设备).{0,4}(?:改一下|改为|改成|改到)")
AGREEMENT = re.compile(r"(?:需要|要|好的?|行|可以|确认|同意|是的|嗯(?:嗯)?|麻烦了)(?:呀|啊|的)?"
                       r"(?:[，, ]*(?:麻烦(?:你|您)?了|谢谢(?:你|您)?))?[，,。！! ]*")
OFFER_AGREEMENT = re.compile(r"(?:(?:那就|就|麻烦(?:你|您)?|请|帮我|行|好(?:的)?)[，, ]*)*"
                             r"(?:这么办|按[你您]说的办|办理|安排)(?:一下|吧|就行)?[。！! ]*")
SMALL_TALK = re.compile(r"^(?:(?:您好|你好|嗨|谢谢(?:你)?|辛苦(?:了)?|没事了|再见|知道了)[，,。！!\s]*)+$")
FILING_OFFER = re.compile(r"登记|建单|开单|报修|报给管家|(?:转交给?|交给|交由|转给|转)管家"
                          r"|(?:创建|开|建|提交|发起|提).{0,9}(?:工单|维修单|报修单)")
FILING_COMMAND = re.compile(
    r"(?:(?:请|麻烦)(?:你|您)?|允许|同意|帮我|给我|替我|我想|我要|现在|直接|就|先|只|那就)*"
    r"(?:登记|报修|上报|开单|建单|(?:生成|创建|提交|开|建)(?:一[张个])?(?:维修|报修)?工单)"
    r"(?:给管家|一下|吧|就行|了|[。！!\s])*")


def confirmation_offer(text):
    """Record which single action a short affirmative would authorize."""
    questions = re.findall(r"[？?]", text)
    if len(questions) != 1:
        return ""
    question = re.split(r"[。！!\n]", re.split(r"[？?]", text, maxsplit=1)[0])[-1].strip()
    if (not re.search(r"要不要|需要|是否|可以|要|帮[你您]|给[你您]|[吗么]$", question)
            or re.search(r"还是|或|[吗么][，,]|取消|关闭|已有|(?<!检)查(?:看|询|一下|查)|已经|是否已", question)):
        return ""
    if re.search(r"上门|来修|派单|(?:师傅|维修人员)(?:过)?来", question):
        # Only an offer to dispatch can authorize the earliest available visit.
        # A particular slot, price, alternative or diagnostic question needs its own answer.
        if (booking.CLOCK.search(question) or booking.TIME_WORDS.search(question) or booking.UNRESOLVED_TIME.search(question)
                or re.search(r"时段|时间|档期|排班|费|报价|核实|核对|询问|如果|假如|要是|仅|只是|暂不|先不|不用|(?<!要)不要|之前|之后", question)):
            return ""
        visit = re.search(r"(?:安排|登记|预约|派|请|找|叫|让|联系|需要|要)(?:一[位名个]|个)?"
                          r"(?:(?:维修人员|维修师傅|师傅)?(?:来)?上门|(?:维修人员|维修师傅|师傅)(?:过)?来)"
                          r"(?:来|帮[你您]|检查|看看|检修|排查|处理|维修|修理|修|一下|服务)*"
                          r"(?:[，, ]*(?:[您你](?:觉得)?)?(?:好吗|可以吗|行吗|好不好|需要吗)|[吗么呢])?$", question)
        return "visit" if visit else ""
    return "file" if FILING_OFFER.search(question) else ""


def filing_requested(text):
    """A new filing needs its own grant. Status queries and appointments on an old order are distinct."""
    if RESCHEDULE.search(text) or DECLINE_FILING.search(text):
        return False
    if FILING_COMMAND.fullmatch(text.strip()):
        return True
    for part in clauses(text):
        allowed = NO_VISIT.split(part, maxsplit=1)[0]
        if ((FILING.search(allowed) or DISPATCH_REQUEST.search(allowed))
                and not is_question(allowed) and not HYPOTHESIS.search(allowed)
                and not READ_REQUEST.search(allowed) and not NO_WRITE.search(allowed)
                and not re.search(r"怎么|如何|流程|已经(?:报修|登记)|(?:之前|刚才)报修", allowed)):
            return True
    return False


def clauses(text):
    return [part.strip() for part in re.split(r"[，,；;。！!\n]+|(?<=[？?])", text) if part.strip()]


def is_question(text):
    return bool(QUESTION.search(text))


def confirmed_recovery(text):
    if (HYPOTHESIS.search(text) or UNRESOLVED.search(text) or NEGATED_RECOVERY.search(text)
            or re.search(r"还没好|好像|似乎|可能|不确定|说不准|不正常|不是.{0,3}(?:修好|解决)|"
                         r"没(?:有)?(?:处理好|验收)|(?:别|不要|不必|暂不).{0,6}(?:关(?:闭|单|工单)|结单|归档)", text)):
        return False
    return any(RECOVERY.search(part) and not is_question(part) and not HYPOTHESIS.search(part)
               for part in clauses(text))


def needs_reopen(text):
    if HYPOTHESIS.search(text) or NEGATED_REOPEN.search(text):
        return False
    return any(UNRESOLVED.search(part) and not is_question(part) for part in clauses(text))


def reported_danger(text, category=None):
    for part in clauses(text):
        if HYPOTHESIS.search(part) or re.search(r"查.{0,8}(?:记录|历史)|上次|会不会|有没有|是否|是不是|不确定|不清楚|不知道|吗|(?<!怎)么[？?]?$", part):
            continue
        if re.search(r"[？?]", part) and not re.search("怎么办|怎么处理|该怎么", part):
            continue
        if booking.has_risk(part, category):
            return True
    return False


def explicit_booking(text):
    return any((ALLOW_VISIT.search(part) or DISPATCH_REQUEST.search(part)) and not (
        is_question(part) or NO_VISIT.search(part) or NO_WRITE.search(part)
        or HYPOTHESIS.search(part) or READ_REQUEST.search(part)
    ) for part in clauses(text))


def requests_dispatch(text):
    """An imperative asking for a visit, or explicit delegation of the visit time."""
    if (ASK_BEFORE_DISPATCH.search(text) or BROWSE_FIRST.search(text) or NO_VISIT.search(text) or NO_WRITE.search(text)
            or READ_REQUEST.search(text) or PAUSE.search(text) or DECLINE_SLOT.search(text)
            or KEEP_BOOKING.search(text)):
        return False
    if HYPOTHESIS.search(text) and not (CONDITIONAL_BOOK.search(text) or CONDITIONAL_FILING.search(text)):
        return False
    eligible = [part for part in clauses(text) if not (
        is_question(part) or HYPOTHESIS.search(part)
        or re.search(r"不是|不想|不需要|不必|不要|不能|无需|并非|已经(?:约|派|安排)", part)
    )]
    if any(FLEXIBLE_TIME.search(part) for part in eligible):
        return True
    if booking.CLOCK.search(time_preference(text)):
        return False  # The resident chose a particular time. Keep the regular exact-slot flow.
    return any(DISPATCH_REQUEST.search(part) for part in eligible)


def time_preference(text):
    """Keep timing clauses and leave fault onset/duration in the evidence only."""
    parts = clauses(text)
    times = [part for part in parts if booking.CLOCK.search(part) or booking.TIME_WORDS.search(part)
             or booking.UNRESOLVED_TIME.search(part) or booking.TIME_UNAVAILABLE.search(part)]
    return "，".join(part for part in times if (
        re.search(r"上门|来修|过来|可[以约]|来[都就]|有空|在家|方便|安排|选|就行|都行|只能|不能|不行|约", part)
        or not re.search(r"故障|损坏|开始|坏了|漏水|滴水|吹热风|不制冷|不亮|试过|检查|出现|响|松动|脱落|才发现|持续", part)
    ))


def confirms_offer(text):
    if AGREEMENT.fullmatch(text.strip()) or OFFER_AGREEMENT.fullmatch(text.strip()):
        return True
    parts = clauses(text)
    if (len(parts) < 2 or not (AGREEMENT.fullmatch(parts[0]) or OFFER_AGREEMENT.fullmatch(parts[0]))
            or re.search(r"再说|再确认|再联系|再看看|再考虑|待定|等我|可能|不确定|说不准", text)
            or NO_VISIT.search(text) or ASK_BEFORE_DISPATCH.search(text)
            or HYPOTHESIS.search(text) or READ_REQUEST.search(text)):
        return False
    return all(not is_question(part) and (time_preference(part) or VISIT_CONTACT.search(part))
               for part in parts[1:])


def requests_amendment(text):
    if (booking.REFERENCE.search(text) or booking.ID.search(text)) and assessment.confirmed_damage(text):
        return True
    return any((CORRECTION.search(part) or assessment.disputes_charge(part)) and
               not (is_question(part) or HYPOTHESIS.search(part) or NO_WRITE.search(part)) for part in clauses(text))


def apply_intent(ctx, text, accepted_offer=""):
    parts = clauses(text)
    asks_permission = re.search(r"(?:可以吗|行吗|好吗|可不可以|行不行)[？?。 ]*$", text)
    conditional = ((any(CONDITIONAL_BOOK.search(p) and not is_question(p) for p in parts)
                    or CONDITIONAL_FILING.search(text) and not is_question(text))
                   and not NO_WRITE.search(text) and not asks_permission)
    permitted_parts = [NO_VISIT.split(p, maxsplit=1)[0] for p in parts]
    visit_granted = explicit_booking(text) or (accepted_offer == "visit" and not ctx.get("no_visit"))
    explicit = any((WRITE_REQUEST.search(p) or DISPATCH_REQUEST.search(p)) and not is_question(p)
                   and not NO_WRITE.search(p) and not HYPOTHESIS.search(p) for p in permitted_parts)
    offered = ctx.get("offered_slots")
    ordinal = bool(offered and ORDINAL.fullmatch(text.strip()))
    accepted = bool(accepted_offer)
    if conditional or filing_requested(text) or ordinal or accepted or (explicit and visit_granted):
        ctx["filing_consent"] = True
    elif DECLINE_FILING.search(text) or NO_WRITE.search(text) or READ_REQUEST.search(text) or is_question(text):
        ctx.pop("filing_consent", None)
    if NO_VISIT.search(text) or REGISTER_ONLY.search(text) and not visit_granted:
        ctx["no_visit"] = True
    elif visit_granted:
        ctx["no_visit"] = False
    restrictive_question = any(is_question(part) or READ_REQUEST.search(part) for part in parts)
    if conditional or explicit or confirmed_recovery(text) or needs_reopen(text) or ordinal or accepted or requests_amendment(text):
        ctx.pop("read_only", None)
    elif restrictive_question or HYPOTHESIS.search(text) or NO_VISIT.search(text):
        ctx["read_only"] = True
    if conditional:
        ctx["conditional_slot"] = text
    elif (explicit and not FILING_COMMAND.fullmatch(text.strip())) or (restrictive_question and not ordinal):
        ctx.pop("conditional_slot", None)
    booking_question = any(is_question(part) and re.search(
        r"上门|来修|能来|来吗|可约|可用|师傅|预约|改约|改到|改成|改为|档期|时段|[点时]|\d+:\d+|有空", part
    ) for part in parts)
    if DECLINE_SLOT.search(text):
        ctx["read_only"] = True
        for key in ("conditional_slot", "requested_time", "filing_consent"):
            ctx.pop(key, None)
    if KEEP_BOOKING.search(text):
        ctx["read_only"] = True
        ctx.pop("conditional_slot", None)
    if BROWSE_FIRST.search(text) and not conditional:
        ctx["read_only"] = True
        ctx.pop("filing_consent", None)
        return True
    return booking_question and not (conditional or visit_granted)


def visit_denial(turn, args, is_reschedule):
    """Check a proposed appointment against time supplied or selected by the resident."""
    if turn.visit_inquiry:
        return "租客正在询问档期，请查询可用时段。"
    if turn.context.get("no_visit") or ASK_BEFORE_DISPATCH.search(turn.permission_text):
        return "租客尚未允许安排上门。"
    if not is_reschedule and not turn.visit_authorized:
        return "请先确认租客是否同意预约上门。"
    text = turn.message
    if is_reschedule and not (RESCHEDULE.search(text) or turn.context.get("pending_reschedule")):
        return "本次没有要求更改原预约。"
    if not is_reschedule and RESCHEDULE.search(text):
        return "租客要求修改已有预约，请先查询并更新原单。"
    slot, worker = args.get("slot"), args.get("worker_id")
    if not slot or not worker:
        return "上门安排需要有效的师傅和时段。"
    named = turn.named_workers()
    if named and worker not in named:
        return "请先征求租客同意，才能更换其指定的师傅。"
    selected = turn.slot_selected(slot)
    if selected is False:
        return "该时段与租客选择或提出的时间不符。"
    if not selected:
        return "请让租客选择具体时段，或明确授权安排可用时段。"
    if not any(
        c["tool"] == "find_workers" and c["result"].get("ok") and
        any(w.get("id") == worker and slot in w.get("slots", []) for w in c["result"].get("workers", []))
        for c in turn.trace
    ):
        return "请先查询排班，核实这位师傅和这个时段均可用。"
    return ""


def mutation_denial(turn, name, args, automatic=False):
    if turn.unresolved_choice:
        return "这条回复中的序号没有对应选项，请先向租客确认含义。"
    op = args.get("action") if name == "update_ticket" else None
    if name == "update_ticket":
        target = args.get("ticket_id")
        if not isinstance(target, str):
            return "请提供有效的工单编号。"
        named = booking.ID.findall(turn.message)
        if named and target not in named:
            return "请核对租客本轮指定的工单编号。"
        active = turn.context.get("active_ticket")
        if op == "append" and AGREEMENT.fullmatch(turn.permission_text.strip()):
            return "租客在回答上一问，本轮没有要追加到工单的故障描述。"
        if not named and target != active and not any(
            c["tool"] == "lookup_records" and c["result"].get("ok") and c["args"].get("kind") == "tickets"
            and any(row["id"] == target for row in c["result"]["records"]) for c in turn.trace
        ):
            return "请先查到租客所指的原工单，再办理更新。"
        if (not named and not active and turn.context.get("filing_consent") and not turn.danger
                and not booking.REFERENCE.search(turn.message) and not requests_amendment(turn.message)
                and not RESCHEDULE.search(turn.message)):
            return "租客正在登记本次故障，请先核实是否确有对应的原单。"
        if not named and active and booking.REFERENCE.search(turn.message) and target != active:
            return "请在租客指代的原工单上办理。"
        if SMALL_TALK.fullmatch(turn.message.strip()):
            return "本轮没有要求更改工单。"
    visit = bool(args.get("worker_id") or args.get("slot") or op == "reschedule")
    urgent = (name == "create_ticket" and args.get("urgent") is True) or (name == "update_ticket" and op == "escalate")
    if urgent:
        if not turn.danger:
            return "本轮没有已报告的现实险情，不能升级为紧急工单。"
        if visit:
            return "险情只授权转交紧急值班队列，不能同时安排入户。"
        return ""
    if name == "create_ticket" and not turn.outage_kind and (
        booking.ID.search(turn.message) or (turn.context.get("active_ticket") and booking.REFERENCE.search(turn.message))
    ):
        return "租客在处理已有工单，请使用原单。"
    # A request to suspend entry on a known ticket may be recorded immediately.
    if (op == "append" and not visit and args.get("no_visit") and NO_VISIT.search(turn.message)
            and (named or active == target) and not READ_REQUEST.search(turn.message)
            and not is_question(turn.message) and not HYPOTHESIS.search(turn.message)):
        return ""
    if turn.context.get("read_only"):
        return "租客仅授权查询，请先取得办理授权。"
    if op == "close":
        if not confirmed_recovery(turn.permission_text):
            return "本轮租客未明确确认已解决。"
        if len(set(named)) > 1 or (not named and target != active):
            return "请先核对租客要验收的工单编号。"
    if name == "update_ticket" and op == "reopen" and not needs_reopen(turn.permission_text):
        return "本轮租客未明确报告仍未修好或要求返修。"
    if name == "create_ticket" and turn.needs_report_detail:
        return "租客同意登记，但还没有可入单的故障现象，请先询问现场情况。"
    if name == "create_ticket" and (not turn.context.get("filing_consent")
                                     or SMALL_TALK.fullmatch(turn.message.strip())):
        return "尚未取得本次建单授权，请先询问租客是否需要登记。"
    if name == "create_ticket" and visit and turn.equipment.status == "unlisted" and turn.context.get("case_category") == "general":
        return "设备未在本房间台账中匹配，无法核实这位师傅是否适修。可先登记给管家核对。"
    if visit:
        return visit_denial(turn, args, op == "reschedule")
    if name == "create_ticket" and turn.context.get("conditional_slot") and not urgent and not automatic:
        return "仅在租客要求的时段可约时才办理。"
    return ""
