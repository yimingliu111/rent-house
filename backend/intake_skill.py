"""Preserve tenant evidence and resolve short replies to explicit questions."""
import re
import unicodedata

from . import assessment, booking, permissions


# A numbered list of questions is not a list of answers. A real choice must have
# one meaning and, for an appointment, match a slot actually offered by the tool.
BARE_NUMBER = re.compile(r"(?:选(?:择)?\s*)?([0-9]{1,4}|[一二两三四五六七八九十]{1,3})[。.!！ ]*")
MARKER = re.compile(r"(?:^|(?<=[\s，,；;：:。？?]))[（(]?([1-9]\d?|[一二三四五六七八九十]{1,2})[）).、](?!\d)\s*")
OPTION_QUESTION = re.compile(r"[？?]|还是|是否|有无|有没有|能不能|会不会|什么|哪个|请问")
AVAILABILITY = re.compile(r"(?:查|看看|哪些|什么|哪个|有没有|还有|可用|可约).{0,12}(?:档期|时段|排班|空位)|(?:档期|时段|排班).{0,6}(?:有哪些|有吗|可选|有空)")
AFFIRM = re.compile(r"(?:有|有的|是|是的|对|是这样|闻到了|有一点|有点)[。！! ]*")
NEGATE = re.compile(r"(?:没有|没|没呢|没有的|没发现|并没有|否|不是|没看到|没闻到)[。！! ]*")
SAFETY_QUESTIONS = (
    (r"(?:闻到|有|有无|有没有|是否有).{0,9}(?:天然气|燃气|煤气)(?:的)?(?:味|气味)",
     "闻到燃气味", "没有闻到燃气味"),
    (r"水.{0,20}(?:靠近|接近|挨着|流到|流进|碰到|漫到|到了).{0,12}(?:插座|带电|电器|电源|插排)",
     "水靠近带电设备", "水没有靠近插座或带电设备"),
    (r"溢|漫出|漫到地|返水|污水.{0,5}地", "有污水溢出", "没有污水溢出"),
)
GAS_ACTION = re.compile(r"(?:试试|尝试|重新|再|可以|先|建议|请).{0,8}(?:点火|打火|更换电池|换电池|检查电池|拆开|拆卸)")
NO_ACTION = re.compile(r"不要|别|不能|请勿|禁止|不宜|不建议|不必|不用|无需|回忆|先前|之前|刚才")
LOCATION_PREFIX = re.compile(r"^【报修位置：[^】]+】\s*")
FAULT = re.compile(r"坏|故障|异常|有(?:点|些)?问题|不.{0,4}(?:制冷|启动|着火|点火)|不亮|不凉|不冷|吹(?:热|暖)风|漏|滴水|渗水|响|"
                   r"松|裂|断了|断开|不退|掉|翘|歪|垂下来|卡|锈|脱落|破|失灵|打不开|关不严|关不上|合不上|堵|没反应|无法|用不了")


# Only nouns which the resident describes as faulty identify a new subject.
# Nearby outlets, a second room, or a device mentioned in a safety answer do not.
EQUIPMENT = re.compile(
    r"马桶|坐便器|蹲便器|水龙头|龙头|水槽|洗手池|水管|花洒|空调|遥控器|燃气灶|煤气灶|门锁|"
    r"窗框|窗户|柜门|门框|抽屉|窗帘杆|椅子|床架|家具|插座|插排|灯泡|顶灯|吸顶灯|冰箱|洗衣机|热水器|抽油烟机"
)
SUBJECT_GROUP = {"坐便器": "马桶", "蹲便器": "马桶", "水龙头": "龙头", "遥控器": "空调",
                 "煤气灶": "燃气灶", "窗户": "窗框"}


def _subject(text):
    for match in EQUIPMENT.finditer(text):
        after = re.split(r"[，。；,;？?]", text[match.end():], maxsplit=1)[0][:12]
        if FAULT.search(after) and not re.match(r"(?:附近|旁边|旁的|周围)", after):
            return SUBJECT_GROUP.get(match[0], match[0])
    # For less common fixtures, use the noun the resident introduced with an area.
    # This avoids treating a short follow-up such as “完全冲不下去” as a new device.
    generic = re.search(r"(?:厨房|卫生间|客厅|卧室|书房|洗手间|阳台|房间|走廊)(?:里|的|里的)?"
                        r"([\u4e00-\u9fff]{2,8}?)(?:坏了|松动|失灵|无法启动|不工作|卡死|关不上|脱落)", text)
    return generic[1] if generic else None


def changes_subject(history, message):
    """Identify an independent fault, including a new fixture of the same trade."""
    if (booking.REFERENCE.search(message) or booking.ID.search(message)
            or permissions.reported_danger(message)):
        return False
    new = _subject(message)
    if not new:
        return False
    for entry in reversed(history):
        context = entry.get("context") or {}
        notes = context.get("case_notes") or [(context.get("clarification") or {}).get("report", "")]
        previous = (_subject(entry.get("content", "")) if entry.get("role") == "user"
                    else next((found for note in reversed(notes) if (found := _subject(note))), None))
        if previous:
            return new != previous
    return False


def choice_number(message):
    value = unicodedata.normalize("NFKC", message.strip())
    return BARE_NUMBER.fullmatch(value) or permissions.ORDINAL.fullmatch(value)


def _safety_question(text, negative=False):
    if len(re.findall(r"[?？]", text)) != 1:
        return None
    question = re.split(r"[。！!\n]", re.split(r"[?？]", text, maxsplit=1)[0])[-1]
    if negative:
        # “没有” to either smell rules out gas odor. “有” leaves the smell unidentified.
        question = re.sub(r"异味(?:或者|或是|或)(?=(?:天然气|燃气|煤气)味)", "", question)
    if re.search(r"还是|或者|或是|异味或", question):
        return None
    matches = [(yes, no) for pattern, yes, no in SAFETY_QUESTIONS if re.search(pattern, question)]
    return matches[0] if len(matches) == 1 else None


def confirmed_observation(history, message):
    """Give a clear yes/no safety answer its meaning in the evidence record."""
    if history and history[-1].get("role") == "assistant":
        answer = message.strip()
        if AFFIRM.fullmatch(answer) or NEGATE.fullmatch(answer):
            labels = _safety_question(history[-1].get("content", ""), negative=bool(NEGATE.fullmatch(answer)))
            if labels:
                return labels[0 if AFFIRM.fullmatch(answer) else 1]
    return message


def known_safety_facts(observations):
    clauses = permissions.clauses(observations)
    known = []
    for _, yes, no in SAFETY_QUESTIONS:
        answer = next((clause for clause in reversed(clauses) if clause in (yes, no)), None)
        if answer:
            known.append(answer)
    return known


def gas_reply_issue(text, known):
    for part in permissions.clauses(text):
        if GAS_ACTION.search(part) and not NO_ACTION.search(part):
            return "请删除让租客动手试火、换电池或拆灶的建议，只使用已经观察到的现象。"
        if "没有闻到燃气味" in known and _safety_question(part) == ("闻到燃气味", "没有闻到燃气味"):
            return "本次会话已明确回答没有闻到燃气味。请沿用这个事实，继续处理当前要求。"
    return ""


def resolve_reply(history, message):
    numeric = choice_number(message)
    if not numeric or not history or history[-1].get("role") != "assistant":
        return message
    previous = history[-1]
    # Keep circled option numbers meaningful when normalizing punctuation.
    text = previous.get("content", "")
    for n, marker in enumerate("①②③④⑤⑥⑦⑧⑨", 1):
        text = text.replace(marker, f" {n}. ")
    text = unicodedata.normalize("NFKC", text)
    if len(re.findall(r"[?？]", text)) == 1 and not MARKER.search(text):
        code = re.search(r"(?:故障码|错误代码|故障代码).{0,8}(?:什么|多少|几)", text)
        if code:
            return "显示的故障码是" + numeric[1]
        count = re.search(r"(?:几|多少)\s*(分钟|小时|天|次|台|盏|处|层)", text)
        if count:
            return numeric[1] + count[1]
    marks = list(MARKER.finditer(text))
    if len(marks) < 2:
        return message
    header = text[:marks[0].start()]
    asks_choice = re.search(r"请选择|选择|选一|回复(?:对应)?(?:数字|序号|编号)|哪(?:一)?(?:种|项|个)|还是", text)
    yes_no_question = len(re.findall(r"[?？]", header)) == 1 and re.search(r"吗|是否|有没有|有无", header)
    if not (asks_choice or yes_no_question):
        return message
    options = {}
    for i, mark in enumerate(marks):
        n = booking.number(mark[1])
        entry = text[mark.end():marks[i + 1].start() if i + 1 < len(marks) else None]
        label = re.split(r"\n|[;；]|[。]?请(?:选|回复|告诉)|[，,](?:回复|选)", entry, 1)[0].strip(" 。、，,：:")
        if n in options or not label or OPTION_QUESTION.search(label) or len(label) > 80:
            return message
        options[n] = label
    if not asks_choice and not all(AFFIRM.fullmatch(x) or NEGATE.fullmatch(x) for x in options.values()):
        return message
    label = options.get(booking.number(numeric[1]))
    if not label:
        return message
    if AFFIRM.fullmatch(label) or NEGATE.fullmatch(label):
        labels = _safety_question(header)
        if labels:
            return labels[0 if AFFIRM.fullmatch(label) else 1]
    dates = booking.SLOT.findall(label)
    if dates or booking.CLOCK.search(label) or booking.TIME_WORDS.search(label):
        offered = (previous.get("context") or {}).get("offered_slots") or []
        return dates[0] if len(dates) == 1 and dates[0] in offered else message
    return label


def remember_observations(history, context, message=""):
    """Keep verbatim observations for the current case across history windows."""
    notes = context.get("case_notes")
    legacy = context.pop("clarification", None) or {}
    if notes is None:
        notes = [legacy.get("report"), *(legacy.get("notes") or []), *(legacy.get("answers") or {}).values()]
        notes.extend(LOCATION_PREFIX.sub("", entry["content"], count=1) for entry in history
                     if entry.get("role") == "user")
    kept = []
    size = 0
    quotes = list(dict.fromkeys(q for q in (*notes, message) if q and not choice_number(q)))
    for quote in reversed(quotes):
        added = len(quote) + bool(kept)
        if size + added <= 3000:
            kept.append(quote)
            size += added
    if kept:
        context["case_notes"] = kept[::-1]
    return "。".join(reversed(kept))


def grounded_phenomenon(description, observations):
    """Accept free-form tenant quotes while retaining negation and conditions."""
    source = set(permissions.clauses(observations))
    proposed = permissions.clauses(description)
    if proposed and all(part in source for part in proposed):
        return description
    quotes = list(dict.fromkeys(part for part in proposed if part in source))
    return "。".join(quotes) if quotes else observations


def filing_description(notes, *, model_ready=False):
    """Use tenant statements and omit standalone authorization, dates and filler from the fault."""
    facts = []
    observed_fault = False
    detail = False
    for note in notes:
        for part in permissions.clauses(note):
            if (permissions.FILING_COMMAND.fullmatch(part) or permissions.AGREEMENT.fullmatch(part)
                    or permissions.SMALL_TALK.fullmatch(part) or permissions.NO_VISIT.search(part)
                    or permissions.explicit_booking(part) or permissions.is_question(part) or choice_number(part)
                    or permissions.HYPOTHESIS.search(part)
                    or (permissions.AVAILABILITY_STATEMENT.search(part) and not FAULT.search(part)
                        and permissions.time_preference(part))
                    or re.search(r"^(?:请)?(?:上门前|入户前).{0,10}(?:联系|通知|打电话)"
                                 r"|^(?:不要|不想|别找|别叫|别安排|不接受).{0,8}师傅", part)
                    or permissions.READ_REQUEST.search(part) or re.search(r"询价|报价|多少钱|费用多少|价格|收费标准", part)):
                continue
            remainder = booking.CLOCK.sub("", booking.TIME_WORDS.sub("", part))
            if not remainder or re.fullmatch(r"(?:允许|同意|没有限制|没有|有|是|好|行|尽快|坏了|上门|就行|可以|来修|[\s。！!])+", remainder):
                continue
            facts.append(part)
            # Broad "it broke" reports identify the subject but still need an observation.
            vague = re.search(r"(?:坏(?:掉)?了?|有(?:点|些)?问题|出(?:了)?问题|有故障|故障了?|有异常)(?:[啊呀呢啦吧]?[。！!]?)$", part)
            if not vague:
                detail = True
                observed_fault |= bool(FAULT.search(part))
    return "。".join(dict.fromkeys(facts))[:3000] if detail and (observed_fault or model_ready) else ""


def guided_self_check(turn):
    match = turn.equipment
    if (not match.asset or turn.context.get("filing_consent")
            or not re.search("教我|自己(?:先)?(?:试|调|排查)|怎么调|怎样切换", turn.message)
            or re.search("漏水|滴水|异响|发烫|异味|故障码|已经试|试过|切回|切过|切到.{0,8}制冷", turn.observations)):
        return None
    asset = match.asset
    result = turn.tool("lookup_records", {"kind": "manuals", "model": asset["model"]})
    guides = assessment.manuals_for(result.get("records", []), asset, turn.observations)
    if any(guide.get("code") for guide in guides):
        return None
    for guide in guides:
        check = guide.get("self_check")
        if not check:
            continue
        for cue in check["observations"]:
            # Only an affirmative observation of the current setting starts this check.
            for part in permissions.clauses(turn.message):
                if (cue.casefold() in part.casefold() and not permissions.is_question(part)
                        and not re.search("不是|并非|没有|没显示|不显示|之前|原来|已经|如果|假如", part)):
                    return check["reply"]
    return None
