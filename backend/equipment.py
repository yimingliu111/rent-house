"""Resolve a resident's description against the equipment registered in their room."""
from dataclasses import dataclass
import re
import unicodedata
from . import booking


AREA = re.compile(r"厨房|卫生间|洗手间|浴室|客厅|卧室|入户门|门口|走廊|阳台|公共区域|书房|洗衣房")
AREA_ALIASES = {"洗手间": "卫生间", "浴室": "卫生间", "门口": "入户门"}
APPLIANCE = re.compile(r"空调|冷气机|冰箱|冰柜|电视机?|洗衣机|烘干机|热水器|油烟机|洗碗机|微波炉|燃气灶|煤气灶|燃气炉|煤气炉|电磁炉")
TAG = re.compile(r"(?<![A-Z0-9])(?:[A-Z][A-Z0-9]*(?:[-/][A-Z0-9]+)+|[A-Z]{2,8}\d{2,}[A-Z0-9]*)(?![A-Z0-9/-])")
LABELED = re.compile(r"(?:型号|机型|铭牌)(?:上)?(?:显示|写着|写的|标注|印着|标的是|是|为)?[\s:：]*([A-Z][A-Z0-9/-]*\d[A-Z0-9/-]*)")
ERROR_LABEL = re.compile(r"(?:故障码|代码|错误码|报错(?:为|是)?|(?:屏幕|面板).{0,5}(?:显示|报出|提示))[\s:：是为]*$")
SHORT_CODE = re.compile(r"[A-Z]{1,2}[-/]?\d{1,4}")
NEARBY = re.compile(r"(?:附近|旁边|远离|靠近|接近|没有|没到|流到|漫到|碰到).{0,6}?(?:电器|带电设备|电源|插座|插排)")
WORKING_CHECK = re.compile(r"(?:是|也|仍然|供电|工作|通电)?(?:正常|有电|能用|没问题)(?=[，,。；;！？!?、\s]|$)")
RECORD_QUERY = re.compile(r"(?:查|看|列出|核对).{0,12}(?:台账|设备清单|型号|保修|维保记录|维修记录)"
                          r"|(?:什么|哪个)型号|型号(?:是|为)(?:什么|多少)|(?:还|是否|是不是|在不在)在?保[吗么？?]"
                          r"|(?:过保|在保|有保修)(?:了)?[吗么没？?]|保修(?:期)?(?:到|至|还有)(?:哪|什么|几|多久|多少)")
FIXTURE_TRADES = {
    "plumbing": re.compile(r"龙头|马桶|坐便器|花洒|水槽|洗手池|排水管|下水管|进水管|水管|地漏|阀门"),
    "electrical": re.compile(r"电灯|灯泡|吸顶灯|顶灯|墙壁开关|插座|墙内电线|配电箱"),
    "handyman": booking.SMALL_FITTING,
}


def areas_in(text):
    return {AREA_ALIASES.get(area, area) for area in AREA.findall(text)}


def unlisted_trade(facts):
    """An appliance's symptoms alone cannot give a contractor the relevant trade."""
    trades = {booking.category_of(name) for name in APPLIANCE.findall(facts)}
    return trades.pop() if len(trades) == 1 else "general"


def dispatch_category(status, asset, facts):
    if asset:
        return asset["category"] if asset["category"] not in ("lock", "general") else ""
    if (status == "inapplicable" and not APPLIANCE.search(facts)
            and not booking.GAS_APPLIANCE.search(facts) and booking.category_of(facts) != "lock"):
        # Fixed fittings need a known trade even when they have no appliance model.
        trades = [trade for trade, matches in FIXTURE_TRADES.items() if matches.search(NEARBY.sub("", facts))]
        if len(trades) == 1:
            return trades[0]
    return ""


def warranty_on(asset, day):
    end = (asset or {}).get("warranty_until")
    return ("在保" if end >= day else "过保") if end else "待核对"


def identifiers(text):
    """Use the last label provided. An error code or a work-order ID is not a model."""
    for part in reversed(re.split(r"[。；;\n]", unicodedata.normalize("NFKC", text).upper())):
        tags = [m[0] for m in TAG.finditer(part) if any(c.isdigit() for c in m[0])
                and not m[0].startswith(("R-", "M-", "P-"))
                and not ERROR_LABEL.search(part[:m.start()])
                and not (SHORT_CODE.fullmatch(m[0]) and re.search(r"显示(?:了)?[\s:：]*$", part[:m.start()]))]
        tags.extend(LABELED.findall(part))
        if tags:
            return list(dict.fromkeys(tags))
    return []


def ground_unlisted_reply(text, observations):
    """Keep the model's follow-up question while correcting unsupported equipment details."""
    reported = set(identifiers(observations))
    sentences = re.findall(r"[^。！？!?\n]+[。！？!?]?", text)
    questions = []
    unsupported = False
    for sentence in sentences:
        question = sentence.endswith(("？", "?"))
        unknown_model = set(identifiers(sentence)) - reported
        positive_record = re.search(r"台账.{0,10}(?:查到|看到|看到了|显示|确认|表明)|"
                                    r"(?:还在|仍在|是在|属于|已过|没过)保修期|在保(?:修期内|范围|中)|已过保", sentence)
        qualified = re.search(r"未|没有|没查到|没看到|待核|不确定|无法|不能确认|你(?:说|提到|提供)|如果|是否", sentence)
        if unknown_model or (positive_record and not question and not qualified):
            unsupported = True
        elif question:
            questions.append(sentence.strip())
    if not unsupported:
        return text
    return "\n".join(["本房间台账里没有这台设备的登记记录，型号和保修需要核实。", *questions])


@dataclass
class EquipmentMatch:
    status: str
    candidates: list
    reported: str = ""

    @property
    def asset(self):
        return self.candidates[0] if self.status == "matched" else None


def identify(devices, facts, location=""):
    subject = NEARBY.sub("", facts)
    areas = areas_in(location) or areas_in(subject)
    named = [d for d in devices if any(term in subject for term in (d["name"], *d["aliases"]))]
    appliance = APPLIANCE.search(subject)
    if appliance and not any(appliance[0] in (d["name"], *d["aliases"]) for d in named):
        # A working outlet can be evidence for a fridge report without being the repair target.
        def needs_check(device):
            names = "|".join(map(re.escape, (device["name"], *device["aliases"])))
            return any(not WORKING_CHECK.match(subject, m.end()) for m in re.finditer(names, subject))
        named = [d for d in named if needs_check(d)]
    local = [d for d in named or devices if not areas or d["area"] in areas]
    labels = identifiers(facts)
    if labels:
        if not named and APPLIANCE.search(subject):
            return EquipmentMatch("unlisted", [], " / ".join(labels))
        matches = [d for d in local if all(label in (d["model"].upper(), d["id"].upper()) for label in labels)]
        if not matches:
            return EquipmentMatch("conflict", local if named else [], " / ".join(labels))
    elif named:
        matches = local
    elif APPLIANCE.search(subject):
        return EquipmentMatch("unlisted", [])
    else:
        return EquipmentMatch("inapplicable", [])
    status = "matched" if len(matches) == 1 else "ambiguous" if matches else "unlisted"
    return EquipmentMatch(status, matches, " / ".join(labels))
