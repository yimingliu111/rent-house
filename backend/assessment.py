"""Evidence and cost decisions under the simulated apartment service handbook."""
import re

from .equipment import AREA, identify, warranty_on
DAMAGE = re.compile(
    r"(?:是我|被我|我)(?:(?:自己|不小心|之前|刚才|亲手|搬(?:家|东西|家具)(?:的时候|时)?|把[^。；，]{1,12}?)){0,4}"
    r"(?:撞坏|砸坏|摔坏|弄断|弄坏|碰坏|拆坏|撞断|扯断|撞裂|摔裂|碰裂|自行改装|改装|拆改)"
)
UNCERTAIN = re.compile(r"可能|也许|猜测|假如|如果|假设|要是|打算|计划|准备自行|不确定|不清楚|不是我|是不是|是我[^。；，]{0,22}[吗么？?]|"
                       r"并非|没(?:有)?(?:自己|自行)?改装|不是.{0,6}改装|看错|说错")
WEAR = re.compile(r"正常(?:使用|损耗)|自然(?:老化|磨损)|用久了|老化")
INABILITY = re.compile(r"(?:无法|没法|不能|不(?:能|再)?|没有办法|难以|影响|妨碍|是否|能否|能不能)(?:再|继续)?\s*$")
FEE_OBJECTION = re.compile(
    r"费用.{0,4}异议|不同意.{0,5}(?:费用|收费|自费)|不是我|没有改装|并非我"
    r"|(?:我|本人)(?:没有|没|未)(?:自己|自行)?(?:撞坏|砸坏|摔坏|弄坏|改装|拆改)"
)
SYMPTOMS = ("漏水", "不制冷", "门锁", "热水", "插座", "堵塞")


def disputes_charge(text):
    return bool(FEE_OBJECTION.search(text) and re.search("费用|收费|自费|撞|砸|摔|弄坏|改装|拆改", text))


def confirmed_damage(text):
    """Use an explicit admission and ignore uncertain or disputed accounts of the cause."""
    cause = re.sub(r"(?:我)?(?:之前|刚才)?(?:说|看)错了", "", text)
    return bool(DAMAGE.search(cause) and not (disputes_charge(cause) or UNCERTAIN.search(cause)))


def confirmed_wear(text):
    """A fault that prevents normal use is not evidence of how a device was used."""
    for match in WEAR.finditer(text):
        if INABILITY.search(text[max(0, match.start() - 12):match.start()]):
            continue
        if re.match(r"\s*(?:不了|不成|[吗么？?])", text[match.end():]):
            continue
        return True
    return False


def _manual_matches(manual, facts):
    if manual["code"]:
        code = re.escape(manual["code"])
        return bool(re.search(rf"(?<![a-z0-9]){code}(?![a-z0-9])", facts, re.IGNORECASE))
    query = re.sub("滴水|渗水", "漏水", manual["query"])
    return query in facts or any(term in facts and term in query for term in SYMPTOMS)


def manuals_for(entries, asset, facts):
    if not asset:
        return []
    symptoms = re.sub("滴水|渗水", "漏水", facts)
    symptoms = re.sub("堵了|冲不下去|下水慢", "堵塞", symptoms)
    if re.search(r"不降温|凉不下来|不(?:开|吹|出)冷风|(?:只吹风|出风|送风).{0,6}不(?:太|够)?凉|制冷.{0,16}(?:热风|暖风|只吹风|只送风)", symptoms):
        symptoms += " 不制冷"
    return [entry for entry in entries if entry["model"] == asset["model"] and _manual_matches(entry, symptoms)]


def assess(fixture, devices, facts, location, today, cause=None):
    match = identify(devices, facts, location)
    asset = match.asset
    warranty = warranty_on(asset, today)
    cause = facts if cause is None else cause
    rule, payer = "F04", "待管家核定"
    if match.status in {"matched", "inapplicable"}:
        if confirmed_damage(cause):
            rule, payer = "F03", "租客承担（待确认）"
        elif asset and warranty != "待核对" and confirmed_wear(cause) and not UNCERTAIN.search(cause):
            rule, payer = ("F01", "保修免费（待维保核验）") if warranty == "在保" else ("F02", "房东承担")

    manuals = manuals_for(fixture["manuals"], asset, facts)
    return dict(facts=facts, asset=asset, warranty=warranty, rule=rule, payer=payer,
                basis=fixture["fee_rules"][rule], manuals=[entry["id"] for entry in manuals],
                preparation=[entry["text"] for entry in manuals],
                equipment_status=match.status, reported_model=match.reported,
                fee_state="awaiting" if rule == "F03" else "", assessed_on=today)


def assess_outage(fixture, facts, today):
    return dict(facts=facts, asset=None, warranty="待核对", rule="F04", payer="公共设施，待物业核实",
                basis=fixture["fee_rules"]["F04"], manuals=[], preparation=[], equipment_status="inapplicable",
                reported_model="", fee_state="", assessed_on=today)


def supplement(fixture, devices, ticket, note, today):
    previous = ticket["assessment"] or {}
    facts = (previous.get("facts") or ticket["description"]) + "；补充：" + note
    # A later location can identify an asset left ambiguous at intake.
    corrected = re.search(r"(?:更正为|改成|改为|实际(?:上)?在|说错了[，, ]*是)\s*(" + AREA.pattern + ")", note)
    location = corrected[1] if corrected else note if AREA.search(note) else ticket["location"]
    new_cause = bool(DAMAGE.search(note) or confirmed_wear(note) or FEE_OBJECTION.search(note))
    record = assess(fixture, devices, facts, location, today, cause=note if new_cause else facts)
    old_state = previous.get("fee_state")
    if old_state in {"waived", "disputed"} or (
        not new_cause and previous.get("rule") and previous["rule"] != "F04"
        and record["asset"] == previous.get("asset")
    ):
        for field in ("rule", "payer", "basis", "fee_state"):
            record[field] = previous[field]
    elif previous.get("rule") == "F03" and (record["rule"] != "F03" or FEE_OBJECTION.search(note)):
        record.update(fee_state="disputed", payer="费用有异议，待管家复核",
                      rule="F04", basis=fixture["fee_rules"]["F04"])
    elif old_state == "accepted" and record["rule"] == "F03":
        record.update(fee_state="accepted", payer=previous["payer"])
    if previous.get("dispatch") and record["fee_state"] not in {"awaiting", "disputed"}:
        record["dispatch"] = previous["dispatch"]
    if "allow_backup" in previous:
        record["allow_backup"] = previous["allow_backup"]
    return record
