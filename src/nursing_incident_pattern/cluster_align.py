"""簇→模式族贪心最大重叠对齐 + unmatched 报告（M3 · 核心差异化 · Task 27）。

这是「**聚簇是提案、指派才是判定**」之间的桥：聚类产出的因素簇（提案）
用贪心最大重叠匹配对齐到模式族（条款族 R1–R10），输出 matched /
unmatched，并写明 unmatched 原因；**未匹配簇不静默丢弃**，进入「待人工
归并」清单。

对齐口径：

* **模式族** = 条款族 R1–R10（标注指南的十类模式族标签）。每个族的事件
  集 = 本批次 asserted 因素里含该族 rule_id 的事件。
* **重叠度** = 簇的事件集 ∩ 族的事件集（共享事件数）。
* **贪心最大重叠 + 一对一约束**：所有 (簇, 族) 对按重叠度降序（平票按
  簇 id / 族 rule_id 字典序，确定性）排序，依次配对；一个簇至多配一个
  族、一个族至多配一个簇。

unmatched 三分类（各写明原因与证据）：

* `no_overlap` —— 与所有族重叠度为 0（无重叠簇）；
* `low_overlap` —— 最高重叠度 > 0 但 < `min_overlap` 阈值（簇过小 / 重叠
  过低簇）；
* `conflict` —— 最高重叠度 ≥ 阈值，但达标族已被别的簇占用（一对一冲突簇）。

待人工归并清单：每个 unmatched 簇带 cluster_id、事件数、建议归属候选
（重叠度 top 族），落盘供人工判读——不自动生效（人工确认门在 Task 28）。

**未归属事件**：不落在任何 matched 簇事件集里的事件单独列出（进待补证据 /
待人工归并，不静默丢）。matched + unmatched 计数之和 == 簇总数（测试断言，
不丢簇）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .clustering import FactorCluster
from .extraction import EventExtraction
from .rules import RULES

#: 默认最低重叠度阈值（簇与族至少共享多少事件才允许配对）。
DEFAULT_MIN_OVERLAP = 1

#: unmatched 状态。
STATUS_MATCHED = "matched"
STATUS_NO_OVERLAP = "no_overlap"
STATUS_LOW_OVERLAP = "low_overlap"
STATUS_CONFLICT = "conflict"


@dataclass(frozen=True)
class PatternFamily:
    """一个模式族（条款族）及其事件集。"""

    rule_id: str
    name: str
    event_ids: frozenset[str]


@dataclass(frozen=True)
class Alignment:
    """一个簇的对齐结果。"""

    cluster_id: str
    cluster_event_count: int
    pattern_family: str | None  # 配到的族 rule_id；unmatched 为 None
    overlap: int  # 与所配族（或最高重叠族）的共享事件数
    status: str  # matched | no_overlap | low_overlap | conflict
    reason: str
    candidates: tuple[str, ...] = ()  # 建议归属候选（重叠度 top 族，供人工归并）


@dataclass(frozen=True)
class AlignResult:
    """对齐总结果。"""

    alignments: tuple[Alignment, ...]
    unmatched_clusters: tuple[Alignment, ...]  # 待人工归并清单
    unaffiliated_events: tuple[str, ...]  # 未归属事件
    total_clusters: int
    matched_count: int

    @property
    def unmatched_count(self) -> int:
        return len(self.unmatched_clusters)


def build_pattern_families(extractions: Sequence[EventExtraction]) -> tuple[PatternFamily, ...]:
    """从抽取结果建条款族 R1–R10 的事件集（asserted 因素含该族 rule_id 的事件）。"""

    # rule_id → 事件集
    family_events: dict[str, set[str]] = {rule_id: set() for rule_id in RULES}
    for extraction in extractions:
        if extraction.signal != "asserted":
            continue
        for factor in extraction.factors:
            if factor.rule_id in family_events:
                family_events[factor.rule_id].add(extraction.incident_no)
    return tuple(
        PatternFamily(
            rule_id=rule_id,
            name=RULES[rule_id].name,
            event_ids=frozenset(family_events[rule_id]),
        )
        for rule_id in sorted(family_events)
    )


def _overlap_ranking(
    cluster: FactorCluster, families: Sequence[PatternFamily]
) -> list[tuple[int, str]]:
    """簇与各族的重叠度降序（平票按 rule_id 字典序，确定性）。"""

    cluster_events = set(cluster.event_ids)
    ranked = [
        (len(cluster_events & set(family.event_ids)), family.rule_id)
        for family in families
    ]
    ranked = [(overlap, rule_id) for overlap, rule_id in ranked if overlap > 0]
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return ranked


def align_clusters(
    clusters: Sequence[FactorCluster],
    families: Sequence[PatternFamily],
    min_overlap: int = DEFAULT_MIN_OVERLAP,
) -> AlignResult:
    """贪心最大重叠对齐（一对一约束）+ unmatched 三分类 + 待人工归并清单。"""

    if min_overlap < 0:
        raise ValueError(f"min_overlap 不能为负：{min_overlap}")

    # 候选配对（重叠度 > 0），按重叠度降序 + 确定性平票序
    pairs: list[tuple[int, int, int]] = []  # (overlap, cluster_idx, family_idx)
    family_index = {family.rule_id: idx for idx, family in enumerate(families)}
    for ci, cluster in enumerate(clusters):
        for overlap, rule_id in _overlap_ranking(cluster, families):
            pairs.append((overlap, ci, family_index[rule_id]))
    pairs.sort(key=lambda p: (-p[0], clusters[p[1]].cluster_id, families[p[2]].rule_id))

    cluster_to_family: dict[int, int] = {}
    family_to_cluster: dict[int, int] = {}
    for overlap, ci, fi in pairs:
        if overlap < min_overlap:
            continue
        if ci in cluster_to_family or fi in family_to_cluster:
            continue  # 一对一约束
        cluster_to_family[ci] = fi
        family_to_cluster[fi] = ci

    alignments: list[Alignment] = []
    matched_event_ids: set[str] = set()
    for ci, cluster in enumerate(clusters):
        ranking = _overlap_ranking(cluster, families)
        best_overlap, best_rule = ranking[0] if ranking else (0, "")
        candidates = tuple(rule_id for _overlap, rule_id in ranking[:3])

        if ci in cluster_to_family:
            fi = cluster_to_family[ci]
            family = families[fi]
            overlap = len(set(cluster.event_ids) & set(family.event_ids))
            matched_event_ids.update(cluster.event_ids)
            alignments.append(
                Alignment(
                    cluster_id=cluster.cluster_id,
                    cluster_event_count=len(cluster.event_ids),
                    pattern_family=family.rule_id,
                    overlap=overlap,
                    status=STATUS_MATCHED,
                    reason=f"贪心最大重叠配对到 {family.rule_id}（共享 {overlap} 事件）",
                    candidates=candidates,
                )
            )
            continue

        # unmatched 三分类
        if best_overlap == 0:
            status = STATUS_NO_OVERLAP
            reason = "与所有模式族无事件重叠（无重叠簇）"
        elif best_overlap < min_overlap:
            status = STATUS_LOW_OVERLAP
            reason = f"最高重叠 {best_overlap} < 阈值 {min_overlap}（簇过小 / 重叠过低）"
        else:
            status = STATUS_CONFLICT
            reason = (
                f"最高重叠 {best_overlap} ≥ 阈值 {min_overlap}，但达标族 "
                f"{best_rule} 已被其他簇占用（一对一冲突）"
            )
        alignments.append(
            Alignment(
                cluster_id=cluster.cluster_id,
                cluster_event_count=len(cluster.event_ids),
                pattern_family=None,
                overlap=best_overlap,
                status=status,
                reason=reason,
                candidates=candidates,
            )
        )

    unmatched = tuple(a for a in alignments if a.status != STATUS_MATCHED)

    # 未归属事件：不在任何 matched 簇事件集里的事件
    all_events: set[str] = set()
    for cluster in clusters:
        all_events.update(cluster.event_ids)
    unaffiliated = tuple(sorted(all_events - matched_event_ids))

    return AlignResult(
        alignments=tuple(alignments),
        unmatched_clusters=unmatched,
        unaffiliated_events=unaffiliated,
        total_clusters=len(clusters),
        matched_count=len(cluster_to_family),
    )


def manual_merge_list(result: AlignResult) -> list[dict]:
    """待人工归并清单（cluster_id、事件数、建议归属候选、原因）——落盘用。"""

    return [
        {
            "cluster_id": alignment.cluster_id,
            "event_count": alignment.cluster_event_count,
            "suggested_families": list(alignment.candidates),
            "best_overlap": alignment.overlap,
            "status": alignment.status,
            "reason": alignment.reason,
        }
        for alignment in result.unmatched_clusters
    ]
