"""Model-facing repair tool contracts and the service category vocabulary."""

CATEGORIES = {
    "plumbing": {"水工", "水暖", "水电", "水管", "热水", "漏水"},
    "electrical": {"电工", "照明", "电气", "电路"},
    "hvac": {"空调", "制冷", "暖通"},
    "lock": {"门锁", "锁具"},
    "gas": {"燃气灶", "煤气灶", "燃气具"},
    "handyman": {"杂修", "综合小修", "家具五金", "门窗小修"},
    "general": {"其他", "待排查", "综合", "未知"},
}


def string(description, choices=None):
    field = {"type": "string", "description": description}
    if choices:
        field["enum"] = choices
    return field


def schema(name, description, fields, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": fields,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


CATEGORY = string("工种；原因未知可填 general。", list(CATEGORIES))
SLOT = string("查询返回的准确上门时段，格式 YYYY-MM-DD HH:MM，时区 UTC+8。")
NO_VISIT = {
    "type": "boolean",
    "description": "租客有入户限制时传 true，供管家持续核对。改约时须另行核实本次预约的上门授权。",
}
OFFER_REPAIR = schema(
    "offer_repair",
    "故障已经说清、下一步需要征得租客同意时，提出一个明确选项。工具会展示确认问题，本轮不会登记或派单。",
    {
        "scope": string("visit 表示授权安排最早符合要求的上门班次；file 表示只登记给管家。", ["visit", "file"]),
        "observation": string("引用租客提供的一条现场现象，完整分句，保留否定词。"),
    },
    ["scope", "observation"],
)
TOOL_SCHEMAS = [
    schema(
        "lookup_records",
        "查询当前租客的工单、设备、本栋公共事件或适配型号的模拟手册；空列表与失败不同。",
        {
            "kind": string("记录类型", ["tickets", "devices", "manuals", "incidents"]),
            "query": string("可选关键词，如‘热水’、‘空调’、‘E1’。"),
            "model": string("查询手册时必填准确的设备型号。"),
            "ticket_id": string("按具体工单编号查询。"),
            "request_id": string("按写入请求编号核对结果。"),
        },
        ["kind"],
    ),
    schema(
        "find_workers",
        "查询负责本楼栋的对应工种师傅和未来三个自然日内可预约时段，返回结果不代表已预约。",
        {"category": CATEGORY, "slot": SLOT},
        ["category"],
    ),
    schema(
        "create_ticket",
        "建立本户工单。没有合适师傅时省略 worker_id 和 slot 转人工；二者同时指定才会实际派单。门锁先交管家核验。",
        {
            "title": string("基于现象的简短标题"),
            "description": string("自由文本的故障现象。直接引用租客说过的完整句子或分句，保留发生条件和否定词。"),
            "location": string("本户或本栋公共位置"),
            "category": CATEGORY,
            "constraints": string("用户对时段、入户等的限制"),
            "no_visit": NO_VISIT,
            "urgent": {"type": "boolean", "description": "明确危险时立即升级到值班管家"},
            "worker_id": string("find_workers 返回的师傅编号"),
            "slot": SLOT,
            "incident_id": string("已确认适用于该故障的本楼公共事件编号"),
        },
        ["title", "description"],
    ),
    schema(
        "update_ticket",
        "更新本户已有工单。待确认时，租客反馈未解决可用 reopen 在原单继续维修；仅在明确确认解决后关闭。",
        {
            "ticket_id": string("当前住户的工单编号"),
            "action": string("操作", ["append", "escalate", "reschedule", "link", "close", "reopen"]),
            "note": string("租客新增信息、明确授权或操作原因；reopen 须填写未解决的现象。"),
            "no_visit": NO_VISIT,
            "worker_id": string("改约使用的师傅编号；省略沿用原师傅"),
            "slot": SLOT,
            "incident_id": string("关联的已确认公共事件"),
            "confirmed": {"type": "boolean", "description": "租客已明确确认问题解决"},
        },
        ["ticket_id", "action"],
    ),
]
