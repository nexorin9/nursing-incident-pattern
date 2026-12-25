"""退化档基线聚类（M3 · 核心差异化 · 对照实现）。

按**因素实体重合度**聚合的确定性退化档：不建模、不迭代、可解释，
作为核心分区（Task 21–23 标签传播 + 模块度改进）的**下限对照**。

算法（单趟贪心，确定性）：

1. 事件按 `incident_no` 排序（保证两次运行结果一致）；
2. 无因素事件进「无法归属」桶（`unassigned_events`），**不猜不并**
   ——与 spec 第 4 节「字典对不上 → 标无法归属单独列出」同纪律；
3. 每个事件与已有簇的**因素原型**（簇内因素并集）算 Jaccard 重合度，
   取最高者；≥ `merge_threshold`（默认 0.5）并入该簇，否则自立新簇；
4. 每个簇记录并入依据（`diagnostics["merge_evidence"]`：事件 → 并入时
   与簇原型的 Jaccard 值），可解释、可回看。

输出与核心分区**同一内部结构**（`PartitionResult`：簇 id、成员事件
编号、簇内因素集合），Task 26 直接读取做五项指标对照。

对照纪律（Task 8 验收）：若退化档在某些批次上表现更好，报告须如实
记录，**不得为衬托核心而压低对照**——基线参数（阈值）公开、可复跑。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .clustering import FactorCluster, PartitionResult
from .extraction import EventExtraction

#: 默认并入阈值：事件因素集与簇原型的 Jaccard 重合度下限。
DEFAULT_MERGE_THRESHOLD = 0.5


def _jaccard(set_a: set[str], set_b: set[str]) -> float:
    union = set_a | set_b
    if not union:
        return 0.0
    return len(set_a & set_b) / len(union)


@dataclass
class _MutableCluster:
    cluster_id: str
    prototype: set[str] = field(default_factory=set)
    members: list[str] = field(default_factory=list)
    #: 事件 → 并入时与簇原型的 Jaccard（可解释输出）。
    merge_scores: dict[str, float] = field(default_factory=dict)


def baseline_partition(
    extractions: list[EventExtraction],
    merge_threshold: float = DEFAULT_MERGE_THRESHOLD,
) -> PartitionResult:
    """退化档基线分区：按因素重合度聚合，输出与核心分区同构。"""

    if not 0.0 < merge_threshold <= 1.0:
        raise ValueError(f"并入阈值必须在 (0, 1]：{merge_threshold}")

    clusters: list[_MutableCluster] = []
    unassigned: list[str] = []

    # 确定性顺序：按事件编号排序，与输入顺序无关
    for extraction in sorted(extractions, key=lambda item: item.incident_no):
        factors = {
            factor.rule_id
            for factor in extraction.factors
            if extraction.signal == "asserted"
        }
        if not factors:
            unassigned.append(extraction.incident_no)
            continue

        # 找重合度最高的簇原型
        best_index = -1
        best_score = 0.0
        for index, cluster in enumerate(clusters):
            score = _jaccard(factors, cluster.prototype)
            if score > best_score or (score == best_score and best_index == -1):
                best_score = score
                best_index = index

        if best_index >= 0 and best_score >= merge_threshold:
            cluster = clusters[best_index]
            cluster.prototype |= factors
            cluster.members.append(extraction.incident_no)
            cluster.merge_scores[extraction.incident_no] = best_score
        else:
            clusters.append(
                _MutableCluster(
                    cluster_id=f"B{len(clusters) + 1:03d}",
                    prototype=set(factors),
                    members=[extraction.incident_no],
                    merge_scores={extraction.incident_no: 1.0},
                )
            )

    member_map = _member_map(extractions)
    result_clusters = tuple(
        FactorCluster(
            cluster_id=cluster.cluster_id,
            factors=tuple(sorted(cluster.prototype)),
            event_ids=tuple(sorted(cluster.members)),
            event_overlap={
                event_id: sum(
                    1
                    for factor in cluster.prototype
                    if factor in _event_factors(member_map[event_id])
                )
                for event_id in cluster.members
            },
        )
        for cluster in clusters
    )

    diagnostics = {
        "implementation": "baseline_factor_overlap",
        "merge_threshold": merge_threshold,
        "merge_evidence": {
            cluster.cluster_id: dict(cluster.merge_scores) for cluster in clusters
        },
        "cluster_sizes": {cluster.cluster_id: len(cluster.members) for cluster in clusters},
    }
    return PartitionResult(
        clusters=result_clusters,
        unassigned_events=tuple(sorted(unassigned)),
        diagnostics=diagnostics,
    )


def _event_factors(extraction: EventExtraction) -> set[str]:
    return {
        factor.rule_id
        for factor in extraction.factors
        if extraction.signal == "asserted"
    }


def _member_map(extractions: list[EventExtraction]) -> dict[str, EventExtraction]:
    return {extraction.incident_no: extraction for extraction in extractions}
