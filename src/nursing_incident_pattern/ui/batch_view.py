"""真实批次数据接入层（Task 13 · M10 主屏接真实数据）。

把流水线产物（`IncidentEvent` / `RuleHit`）转成主窗口消费的表现行结构
（`PatternRow` / `EventRow`），并提供 `MainWindow.load_batch()` 的一站式
装载与「点行 → 详情」联动。

**模式族分组源（当前）**：按事件首条命中条款分组——确定性、在聚类任务
（Task 21–28）落地前即可用真实数据撑起主屏。聚类落地后分组源替换为
`PartitionResult`（Task 27 簇→族对齐），本层接口不变：
`group_events_by_rule` 换成 `groups_from_partition` 即可，`PatternGroup`
与表现行结构不动。

三条纪律：

* **不静默丢事件**：拒判（R10）与待确认（no_basis）的事件进「待补证据 /
  待确认」桶单独成组，计数可见；
* **状态停 draft**：分组是机器产出，`PatternGroup.status` 一律 `draft`，
  推进只由人工复核动作经状态机（Task 12）完成；
* **摘要脱敏**：事件摘要取脱敏后的事件经过（入库前脱敏扫描在 Task 40），
  本层只截断展示，不落患者可识别明细。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import IncidentEvent, RuleHit, VerdictStatus
from ..rules import get_rule
from .event_table_model import EventRow
from .pattern_list_model import PatternRow

#: 摘要截断长度（展示用；全文回原文抽屉 Task 45）。
SUMMARY_LIMIT = 160

#: 「待补证据 / 待确认」桶的固定 pattern_id（不进条款分组）。
UNASSIGNED_PATTERN_ID = "__unassigned__"


@dataclass(frozen=True)
class PatternGroup:
    """一个模式族（机器产出的草稿分组）。"""

    pattern_id: str
    pattern_name: str
    rule_id: str  # 空串表示「待补证据 / 待确认」桶
    events: tuple[IncidentEvent, ...] = ()
    hits: tuple[RuleHit, ...] = ()
    status: str = "draft"  # 机器产出一律 draft（Task 12 状态机推进）
    note: str = ""


def _truncate(text: str, limit: int = SUMMARY_LIMIT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def group_events_by_rule(events: list[IncidentEvent], hits: list[RuleHit]) -> list[PatternGroup]:
    """按事件首条命中条款分组（聚类落地前的确定性分组源）。

    * 命中条款的事件 → 按 `rule_id` 分组（同事件多条款命中时归首条，
      确定性：按 rule_id 排序取首）；
    * 拒判（R10 / undecidable）与待确认（no_basis）→ `UNASSIGNED_PATTERN_ID`
      桶，单独成组、计数可见，不静默丢；
    * 没有任何命中的事件（理论上不该出现，anchoring 兜底 no_basis）也进
      未归属桶。
    """

    hits_by_event: dict[str, list[RuleHit]] = {}
    for hit in hits:
        hits_by_event.setdefault(hit.incident_no, []).append(hit)

    # 可变累加器：rule_id → (events, hits)
    matched_groups: dict[str, tuple[list[IncidentEvent], list[RuleHit]]] = {}
    unassigned_events: list[IncidentEvent] = []
    unassigned_hits: list[RuleHit] = []

    for event in events:
        event_hits = hits_by_event.get(event.incident_no, [])
        matched = [
            hit
            for hit in event_hits
            if hit.verdict_status is VerdictStatus.MATCHED and hit.rule_id
        ]
        if matched:
            matched.sort(key=lambda hit: hit.rule_id)  # 确定性取首条
            rule_id = matched[0].rule_id
            bucket = matched_groups.setdefault(rule_id, ([], []))
            bucket[0].append(event)
            bucket[1].extend(matched)
        else:
            unassigned_events.append(event)
            unassigned_hits.extend(event_hits)

    groups: list[PatternGroup] = []
    for rule_id, (group_events, group_hits) in matched_groups.items():
        rule = get_rule(rule_id)
        groups.append(
            PatternGroup(
                pattern_id=rule_id,
                pattern_name=rule.name,
                rule_id=rule_id,
                events=tuple(group_events),
                hits=tuple(group_hits),
                status="draft",
            )
        )

    if unassigned_events:
        groups.append(
            PatternGroup(
                pattern_id=UNASSIGNED_PATTERN_ID,
                pattern_name="待补证据 / 待确认",
                rule_id="",
                events=tuple(unassigned_events),
                hits=tuple(unassigned_hits),
                status="pending_info",
                note="拒判（R10）与待确认（no_basis）事件单独成桶，不静默丢、不硬凑条款",
            )
        )

    # 稳定顺序：条款组按 rule_id，未归属桶排最后
    groups.sort(key=lambda group: (1 if group.pattern_id == UNASSIGNED_PATTERN_ID else 0, group.rule_id))
    return groups


def to_pattern_rows(groups: list[PatternGroup]) -> list[PatternRow]:
    """模式族 → 左栏清单行（族名 / 事件数 / 涉及科室数 / 状态）。"""

    rows: list[PatternRow] = []
    for group in groups:
        dept_count = len({event.dept_code for event in group.events if event.dept_code})
        rows.append(
            PatternRow(
                pattern_id=group.pattern_id,
                pattern_name=group.pattern_name,
                event_count=len(group.events),
                dept_count=dept_count,
                status=group.status,
            )
        )
    return rows


def to_event_rows(group: PatternGroup) -> list[EventRow]:
    """模式族 → 右栏事件明细行（编号 / 科室 / 日期 / 脱敏摘要 + 行号锚点）。"""

    return [
        EventRow(
            incident_no=event.incident_no,
            dept_code=event.dept_code,
            reported_at=event.reported_at,
            summary=_truncate(event.narrative),
            source_file=event.source_file,
            source_line=event.source_line,
        )
        for event in group.events
    ]


def factor_sentence_for(group: PatternGroup) -> str:
    """共同因素句（确定性草稿；模型命名/说明在网关接入后替换）。"""

    if group.pattern_id == UNASSIGNED_PATTERN_ID:
        return (
            f"本桶 {len(group.events)} 起事件拒判或待确认："
            f"证据不足进待补证据清单，未匹配条款的待人工判读，不自动定性。"
        )
    factors = sorted({hit.factor for hit in group.hits if hit.factor})
    dept_count = len({event.dept_code for event in group.events if event.dept_code})
    factor_text = "、".join(factors) if factors else group.pattern_name
    return (
        f"本族 {len(group.events)} 起事件、涉及 {dept_count} 个科室，"
        f"集中于条款 {group.rule_id} 的「{factor_text}」因素。"
    )


def rule_text_for(group: PatternGroup) -> str:
    """制度依据条：条款 ID + 名称 + 文号条款号 + 原文摘录（条款表是真源）。"""

    if not group.rule_id:
        return "待补证据 / 待确认：本桶事件未匹配到 R1–R9 任一条款，供人工判读。"
    rule = get_rule(group.rule_id)
    return f"{rule.rule_id} · {rule.name} —— {rule.citation}：「{rule.excerpt}」"


def batches_summary(groups: list[PatternGroup]) -> dict[str, int]:
    """批次汇总计数（状态栏与运行摘要共用口径）。"""

    total_events = sum(len(group.events) for group in groups)
    pending = sum(
        1 for group in groups if group.status in ("pending_review", "pending_info")
    )
    undetermined = sum(
        1
        for group in groups
        if group.pattern_id == UNASSIGNED_PATTERN_ID
        for _ in group.events
    )
    return {
        "pattern_count": len(groups),
        "event_count": total_events,
        "pending_groups": pending,
        "undetermined_events": undetermined,
    }
