"""灰度骨架样例数据。

**这不是真实批次**——是视觉骨架阶段用来把界面撑起来、让七态能被渲染出来
的占位数据。真实批次由第 13 条从聚类与判定结果接进来，样例届时退场。

样例内容按院内口径写：模式族名是护理部能听懂的说法（「腕带与身份查对」、
「交接班记录不完整」），事件摘要是脱敏后的事件经过，不含姓名、住院号等
可识别信息。
"""

from __future__ import annotations

from .event_table_model import EventRow
from .pattern_list_model import PatternRow

#: 骨架阶段的模式族样例。
SAMPLE_PATTERNS = [
    PatternRow("P-001", "腕带与身份查对不到位", 14, 5, "pending_review"),
    PatternRow("P-002", "交接班记录要素缺失", 11, 4, "pending_review"),
    PatternRow("P-003", "危急值通知与复核未闭环", 8, 3, "draft"),
    PatternRow("P-004", "护理级别调整未同步标识", 7, 3, "draft"),
    PatternRow("P-005", "值班离岗期间处置空档", 5, 2, "draft"),
    PatternRow("P-006", "抢救记录补记超时", 2, 1, "draft"),
]

#: 骨架阶段的事件明细样例（脱敏、虚构）。
SAMPLE_EVENTS = [
    EventRow(
        incident_no="事件编号样例 001",
        dept_code="内一科",
        reported_at="2026-03-10",
        summary="转运前未复核腕带，患者身份核对环节缺少第二人签字。",
        source_file="events_dirty.csv",
        source_line=3,
    ),
    EventRow(
        incident_no="事件编号样例 002",
        dept_code="内一科",
        reported_at="2026-03-11",
        summary="交接班记录缺少上一班护士签字与交接时间。",
        source_file="events_dirty.csv",
        source_line=4,
    ),
    EventRow(
        incident_no="事件编号样例 003",
        dept_code="外科",
        reported_at="2026-03-12",
        summary="危急值送达后未在规定时限内完成医师签收记录。",
        source_file="events_dirty.csv",
        source_line=5,
    ),
    EventRow(
        incident_no="事件编号样例 004",
        dept_code="外科",
        reported_at="2026-03-12",
        summary="护理级别由一级调整为二级后，床头标识与护理单未同步。",
        source_file="events_dirty.csv",
        source_line=6,
    ),
    EventRow(
        incident_no="事件编号样例 005",
        dept_code="骨科",
        reported_at="2026-03-13",
        summary="夜间值班期间离岗处置他事，处置空档时段未交接。",
        source_file="events_dirty.csv",
        source_line=7,
    ),
]


def sample_patterns() -> list[PatternRow]:
    """模式族样例（拷贝一份，调用方随便改）。"""

    return list(SAMPLE_PATTERNS)


def sample_events() -> list[EventRow]:
    """事件明细样例。"""

    return list(SAMPLE_EVENTS)


def sample_factor_sentence() -> str:
    """共同因素句样例。"""

    return (
        "13 条事件集中在身份查对环节：转运、换床、输液三处均缺少第二人复核签字，"
        "且腕带信息与床头标识不一致时无人叫停。"
    )


def sample_rule_text() -> str:
    """制度依据条样例。"""

    return (
        "R1 · 身份识别与查对制度 —— 「严格执行患者身份识别制度，"
        "床旁核对时应当由两名医务人员共同完成，并签名确认。」"
    )
