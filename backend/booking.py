"""Parse repair categories, risk reports and the time authorized by a resident."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
CLOCK = re.compile(r"(?<!\d)(?:(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)|(?:[零一二两三四五六七八九十]{1,3}|\d{1,2})[点时](?!间|长)(?:半)?)")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}|今天|今日|今晚|明天|明早|明晚|后天")
PERIOD = re.compile(r"明早|早上(?!门)|上午|中午|下午|明晚|今晚|晚上(?!门)|傍晚|晚间|下班后")
TIME_WORDS = re.compile(DATE.pattern + "|" + PERIOD.pattern)
DAY_OFFSET = dict.fromkeys(("今天", "今日", "今晚"), 0) | dict.fromkeys(("明天", "明早", "明晚"), 1) | {"后天": 2}
PERIOD_HOURS = dict.fromkeys(("明早", "早上", "上午"), (0, 12)) | {"中午": (11, 14), "下午": (12, 18)} | dict.fromkeys(
    ("明晚", "今晚", "晚上", "傍晚", "晚间", "下班后"), (18, 24))
TIME_RANGE = re.compile(r"\s*(?:到|至|[-~～—])\s*(?:" + PERIOD.pattern + r")?\s*")
TIME_CHOICE = re.compile(r"或者|或是|或|、")
UNRESOLVED_TIME = re.compile(
    r"(?:下|这|本)?(?:周末|周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天]|下周)"
    r"|大后天|下个月|工作日|月底|月初|节假日|[0-9一二三四五六七八九十]+[号日](?![A-Za-z0-9])"
    r"|避开|错开|(?:别|不要|不能|不想).{0,8}(?:太早|太晚|来访|过来)|(?:回来|下班|下课|放学|到家)(?:时|后|再)"
    r"|(?:今天|明天|后天)(?:之前|之后|以后|起)(?![一二三四五六七八九十\d])"
    r"|凌晨|深夜|半夜|清晨|饭点|午休|(?:半|[0-9一二两三四五六七八九十]+)(?:个)?小时(?:后|以后|内)"
)
TIME_UNAVAILABLE = re.compile(r"不在家|没(?:有)?人在家|没(?:有)?空|不方便|不能上门|不能来|没时间|要出门|不要来|别来")
DECLINED_TIME = re.compile(r"不行|不可以|不约")
SLOT = re.compile(r"\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d")
ID = re.compile(r"(?<![A-Z0-9])R[-－][0-9A-F]{4,}", re.I)
REFERENCE = re.compile(r"那[张个]?单|刚才|刚刚|原单|之前那|这[张个]?单|上次|昨天报|补充|追加")
GAS_APPLIANCE = re.compile(r"燃气灶|煤气灶|燃气炉|煤气炉")
SMALL_FITTING = re.compile(
    r"柜门|衣柜|橱柜|鞋柜|书柜|抽屉|家具|桌腿|椅腿|桌椅|椅子|餐桌|床板|床架|床腿|沙发"
    r"|合页|铰链|滑轨|窗框|窗户|纱窗|窗扇|窗扣|窗锁扣|窗帘杆|窗帘轨道|晾衣杆|门吸|门框|门板|门把手|踢脚线"
)
ELECTRICAL_SOURCE = re.compile(r"插座|插头|插排|电线|电源|电表|配电箱|接线板|墙壁开关")
ELECTRICAL_WATER = (r"(?:水|积水)[^，,。；;！!？?]{0,9}(?:流到|流进|漫到|碰到|淹到|淹了|到了|到|靠近|接近|挨着)"
                    r"了?(?:(?:厨房|卫生间|浴室|客厅|卧室|阳台|走廊|附近|墙上|地上|带电)的?)*"
                    r"(?:电源|电器|插座|插排|电线|配电箱|带电设备)")
DANGER = re.compile(r"冒烟|起火|(?<!点)(?<!打)着火|火花|(?:冒|迸|蹦)出?火星|打火|烧焦味|焦糊味|漏电|"
                    r"(?:天然气|燃气|煤气)(?:的?气?味|泄漏|泄露)|被困在(?:电梯|屋里|房间里)|" + ELECTRICAL_WATER)
NEGATED_RISK = re.compile(r"(?:没(?:有)?|未|无|不(?:是)?|别|排除|有没有|是否|[闻看听]不到)"
                          r"(?:人|任何人|任何|发现|出现|看到|闻到|发生|再|明火或|烟或|烟也没有|烟和)?"
                          r"(?:明显的?|异味(?:或者|或是|或|和))?$")
RISK_LIST_CONNECTOR = r"(?:、|或者|或是|或|以及|和|及|与|跟)"
NEGATED_RISK_LIST = re.compile(
    r"(?:没(?:有)?|未|无)(?:发现|出现|检测到|看到|看见|闻到|观察到|明显的?)*\s*"
    r"(?:(?:异味|异响|烟|烟雾|冒烟|明火|火花|火星|漏电|烧焦味|焦糊味|燃气味|天然气味|煤气味)\s*"
    + RISK_LIST_CONNECTOR + r"\s*)+$"
)
RISK_LIST_END = re.compile(r"^(?:[，,。；;！!？?]|$|等|迹象|现象|情况|" + RISK_LIST_CONNECTOR + ")")


def normalize_id(value):
    return value.upper().replace("－", "-")


def has_risk(text, category=None):
    for match in DANGER.finditer(text):
        clause_prefix = re.split(r"[，,。；;！!？?]", text[:match.start()])[-1]
        prefix = clause_prefix.rsplit("、", 1)[-1][-9:]
        if NEGATED_RISK_LIST.search(clause_prefix) and RISK_LIST_END.search(text[match.end():].lstrip()):
            continue
        if re.match(r"的?(?:问题|险情|现象|情况)?(?:现在)?(?:已(?:经)?|确认)?(?:解决|排除|消失|停止)(?:了|$)", text[match.end():]):
            continue
        if match[0] == "打火":
            electrical = ELECTRICAL_SOURCE.search(prefix) or category == "electrical" and not GAS_APPLIANCE.search(text)
            if not electrical or re.match(r"(?:打)?不着|没(?:有)?反应", text[match.end():]):
                continue  # An ignition attempt alone is not evidence of an electrical arc.
        if re.search(r"没有|未(?:曾)?|并不|(?:没|不)(?:到|碰|靠|有|流|漫|淹|接近|挨)|是否|有没有", match.group()):
            continue
        if not NEGATED_RISK.search(prefix):
            return True
    return False


def category_of(text):
    if GAS_APPLIANCE.search(text):
        return "gas"
    if re.search("空调|暖气|暖通|冷气机|制冷模式|(?:开|切回|试过)制冷", text):
        return "hvac"
    if re.search("龙头|下水|水槽|水管|管道|水工|马桶|热水|停水|断水|只(?:有|出|流)冷水|淋浴|水池", text):
        return "plumbing"
    if re.search("电工|电灯|灯泡|照明|插座|跳闸|电路|灯不亮|停电|断电|没电", text):
        return "electrical"
    if re.search("门锁|钥匙|密码锁|指纹锁|(?<!柜)(?<!窗)门打不开", text):
        return "lock"
    if SMALL_FITTING.search(text):
        return "handyman"
    if re.search("滴水|漏水", text):
        return "plumbing"
    return "general"


def named_workers(text, workers):
    return {worker["id"] for worker in workers.values() if worker["name"] in text}


def number(term):
    if term.isdigit():
        return int(term)
    digits = dict(zip("零一二三四五六七八九", range(10)))
    digits["两"] = 2
    if "十" in term:
        left, right = term.split("十", 1)
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    return digits.get(term, -1)


def _period_start_end(text):
    periods = PERIOD.findall(text)
    return PERIOD_HOURS[periods[-1]] if periods else (0, 24)


def _minutes(raw, hours):
    raw = raw.replace("：", ":")
    if ":" in raw:
        hour, minute = map(int, raw.split(":"))
    else:
        hour = number(re.split("[点时]", raw)[0])
        minute = 30 if "半" in raw else 0
    if hours[0] >= 12 and 0 <= hour < 12:
        hour += 12
    return hour * 60 + minute if 0 <= hour < 24 else -1


def _day(text, today):
    token = DATE.search(text)
    if not token:
        return ""
    offset = DAY_OFFSET.get(token[0])
    return (today + timedelta(days=offset)).isoformat() if offset is not None else token[0]


def _time_window(text):
    """Resolve a clock, a bounded range, or a whole part of the day."""
    clocks = list(CLOCK.finditer(text))
    if not clocks:
        if re.search(r"\d[:：]\d", text):
            return None
        first, last = _period_start_end(text)
        return first * 60, last * 60 - 1
    start = clocks[0]
    hours = _period_start_end(text[:start.start()])
    earliest = _minutes(start[0], hours)
    if earliest < 0:
        return None
    if len(clocks) == 2:
        stop = clocks[1]
        between = text[start.end():stop.start()]
        if TIME_RANGE.fullmatch(between):
            ending_hours = _period_start_end(between) if PERIOD.search(between) else hours
            return earliest, _minutes(stop[0], ending_hours)
    if len(clocks) != 1:
        return None
    suffix = text[start.end():].lstrip()
    if suffix.startswith(("之前", "以前", "前")):
        return hours[0] * 60, earliest - 1
    if suffix.startswith(("之后", "以后", "后")):
        return earliest, hours[1] * 60 - 1
    return earliest, earliest


def time_filter(text, slots):
    if UNRESOLVED_TIME.search(text):
        return []
    if TIME_UNAVAILABLE.search(text) or any(
        DECLINED_TIME.search(part) and (CLOCK.search(part) or TIME_WORDS.search(part))
        for part in re.split(r"[，,。；;！!？?\n]", text)
    ):
        return []
    today = datetime.now(TZ).date()
    default_day = _day(text, today)
    windows = []
    # Keep the day and time of each alternative together.
    parts = TIME_CHOICE.split(text)
    if len(parts) > 1 and all(CLOCK.search(part) or TIME_WORDS.search(part) for part in parts):
        inherited_day = default_day
        for part in parts:
            inherited_day = _day(part, today) or inherited_day
            window = _time_window(part)
            if window:
                windows.append((inherited_day, *window))
    else:
        days = {_day(token, today) for token in DATE.findall(text)}
        periods = {PERIOD_HOURS[p] for p in PERIOD.findall(text)}
        if len(days) > 1 or (not CLOCK.search(text) and len(periods) > 1):
            return []
        window = _time_window(text)
        if window:
            windows.append((default_day, *window))
    return [slot for slot in slots if SLOT.fullmatch(slot) and any(
        (not day or slot.startswith(day)) and first <= _minutes(slot[-5:], (0, 24)) <= last
        for day, first, last in windows
    )]


def worker_slots(workers, text, named=()):
    return [(worker, slot) for worker in workers if not named or worker["id"] in named
            for slot in time_filter(text, worker["slots"])]


@dataclass
class DispatchPlan:
    """Candidates from the live roster, ordered by the earliest authorized slot."""
    options: list[tuple[str, str]]
    fallback: str
    required: bool = False
