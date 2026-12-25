"""边权阈值敏感性分析（M3 · 核心差异化 · Task 24）。

对边权阈值做扫描（≥5 档，粗 → 细），每档跑完整分区（标签传播 + 模块度
改进）并统计四项指标，产出「阈值 → 簇数 / 同簇平均相似度 / 跨簇平均相似度
/ 未归属事件数」对照表，选出既不过度合并也不碎成单点的阈值区间。

四项指标（spec / Task 24 验收口径）：

* `cluster_count` —— 该阈值下的簇数；
* `avg_intra_similarity` —— 同簇内**已存在边**（权重 > 0）的平均权重
  （criterion 口径）：同簇高相似是行为契约的正向指标；
* `avg_inter_similarity` —— **跨簇**已存在边的平均权重：跨簇低相似是
  行为契约的反向指标；
* `unassigned_event_count` —— 所有涉事因素在阈值图中都零度（孤立）的
  事件数：阈值过高把图切碎时，这些事件失去聚类上下文，进「待人工归并」
  （Task 27 unmatched 的前身信号）。

稳定性判定 `find_stable_region`：同簇相似度随阈值变化的**拐点**（首次
进入高相似平台）与**平台区**（同簇相似度 ≥ ratio × 峰值的连续阈值档）；
推荐区间 = 平台区覆盖的阈值范围（取扫描档位中的实际值，落在档位内）。

产物：`reports/cluster-threshold-sensitivity.json`（scripts/
cluster_threshold_report.py 生成），含四项指标 × 阈值档位矩阵 + 推荐区间。

纪律：本分析只测**鲁棒性与切分依据**（「这个切分凭什么这么切」），不参与
准确率声明；与 tests/gold/ 物理分开。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .clustering import (
    DEFAULT_MAX_ITER,
    WEIGHT_JACCARD,
    FactorCooccurrenceGraph,
    ModularityOptimizer,
    label_propagation,
    partition_from_lp,
    weights_from_graph,
)

#: 默认阈值扫描档位（≥5 档，粗 → 细）。Jaccard 口径 0–1；cooccurrence
#: 口径可传更大值。扫描器对任意单调阈值序列都适用。
DEFAULT_SCAN_THRESHOLDS = (0.0, 0.1, 0.2, 0.3, 0.5, 0.7)

#: 平台区判定：同簇相似度 ≥ 该比例 × 峰值即视为「高相似平台」。
DEFAULT_PLATEAU_RATIO = 0.9


@dataclass(frozen=True)
class ScanPoint:
    """一个阈值档的扫描结果（四项指标 + 分区）。"""

    threshold: float
    cluster_count: int
    avg_intra_similarity: float
    avg_inter_similarity: float
    unassigned_event_count: int
    partition: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class StabilityRegion:
    """稳定性判定结果：推荐区间 + 拐点 + 平台档 + 理由。"""

    recommended_interval: tuple[float, float] | None
    inflection: float | None
    plateau_thresholds: tuple[float, ...]
    reason: str


def _event_factors(graph: FactorCooccurrenceGraph) -> dict[str, set[str]]:
    """反转 factor→events 为 event→factors（未归属事件计数用）。"""

    event_to_factors: dict[str, set[str]] = {}
    for factor in graph.nodes:
        for event_id in graph.factor_events(factor):
            event_to_factors.setdefault(event_id, set()).add(factor)
    return event_to_factors


def _unassigned_event_count(
    graph: FactorCooccurrenceGraph, adjacency: dict[str, dict[str, float]]
) -> int:
    """所有涉事因素都零度（孤立）的事件数。"""

    event_to_factors = _event_factors(graph)
    unassigned = 0
    for event_id, factors in event_to_factors.items():
        if all(not adjacency.get(factor) for factor in factors):
            unassigned += 1
    return unassigned


def _average_similarity(
    adjacency: dict[str, dict[str, float]],
    partition: dict[str, str],
    same_cluster: bool,
) -> float:
    """同簇 / 跨簇已存在边（权重 > 0）的平均权重。

    `same_cluster=True` 统计同簇内边（正向契约），`False` 统计跨簇边
    （反向契约）。无边可统计时返回 0.0（不除零）。
    """

    total = 0.0
    count = 0
    nodes = sorted(adjacency)
    for i, node_a in enumerate(nodes):
        for node_b in nodes[i + 1 :]:
            weight = adjacency[node_a].get(node_b, 0.0)
            if weight <= 0:
                continue
            cluster_a = partition.get(node_a, node_a)
            cluster_b = partition.get(node_b, node_b)
            is_same = cluster_a == cluster_b
            if is_same == same_cluster:
                total += weight
                count += 1
    return total / count if count else 0.0


def threshold_scan(
    graph: FactorCooccurrenceGraph,
    criterion: str = WEIGHT_JACCARD,
    thresholds: Sequence[float] = DEFAULT_SCAN_THRESHOLDS,
    max_iter: int = DEFAULT_MAX_ITER,
) -> list[ScanPoint]:
    """阈值扫描：每档跑完整分区（LP + 模块度改进）并统计四项指标。"""

    scan: list[ScanPoint] = []
    for threshold in thresholds:
        adjacency = graph.adjacency(criterion, threshold)
        lp = label_propagation(graph, criterion=criterion, threshold=threshold, max_iter=max_iter)
        lp_partition = partition_from_lp(lp)
        weights = weights_from_graph(graph, criterion=criterion, threshold=threshold)
        optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
        improved = optimizer.improve(lp_partition)
        partition = improved.partition

        scan.append(
            ScanPoint(
                threshold=threshold,
                cluster_count=len(set(partition.values())),
                avg_intra_similarity=_average_similarity(adjacency, partition, same_cluster=True),
                avg_inter_similarity=_average_similarity(adjacency, partition, same_cluster=False),
                unassigned_event_count=_unassigned_event_count(graph, adjacency),
                partition=partition,
            )
        )
    return scan


def find_stable_region(
    scan: Sequence[ScanPoint], plateau_ratio: float = DEFAULT_PLATEAU_RATIO
) -> StabilityRegion:
    """稳定性判定：同簇相似度曲线的拐点与平台区 → 推荐阈值区间。

    * 平台档：`avg_intra_similarity ≥ plateau_ratio × 峰值` 的阈值档；
    * 拐点：平台区中最低的阈值档（同簇相似度首次进入高相似平台）；
    * 推荐区间：平台档覆盖的 [最低, 最高] 阈值（取扫描档位实际值，
      保证落在扫描档位内）；
    * 空扫描 / 无平台 → 推荐区间 None + 理由。
    """

    if not scan:
        return StabilityRegion(None, None, (), "扫描为空，无推荐区间")

    max_intra = max(point.avg_intra_similarity for point in scan)
    if max_intra <= 0:
        return StabilityRegion(None, None, (), "所有档同簇相似度均为 0（图过稀），无推荐区间")

    plateau = [point.threshold for point in scan if point.avg_intra_similarity >= plateau_ratio * max_intra]
    if not plateau:
        return StabilityRegion(None, None, (), "无档达到平台阈值，无推荐区间")

    plateau_sorted = sorted(plateau)
    recommended = (plateau_sorted[0], plateau_sorted[-1])
    return StabilityRegion(
        recommended_interval=recommended,
        inflection=plateau_sorted[0],
        plateau_thresholds=tuple(plateau_sorted),
        reason=(
            f"平台区：同簇相似度 ≥ {plateau_ratio:.0%} × 峰值 {max_intra:.4f} 的阈值档 "
            f"{tuple(plateau_sorted)}；推荐区间 {recommended}（拐点 {plateau_sorted[0]}）"
        ),
    )


def sensitivity_report(
    graph: FactorCooccurrenceGraph,
    criterion: str = WEIGHT_JACCARD,
    thresholds: Sequence[float] = DEFAULT_SCAN_THRESHOLDS,
    plateau_ratio: float = DEFAULT_PLATEAU_RATIO,
) -> dict:
    """四项指标 × 阈值档位矩阵 + 推荐区间（落 reports/ 的结构）。"""

    scan = threshold_scan(graph, criterion=criterion, thresholds=thresholds)
    region = find_stable_region(scan, plateau_ratio=plateau_ratio)
    matrix = {
        "thresholds": [point.threshold for point in scan],
        "cluster_count": [point.cluster_count for point in scan],
        "avg_intra_similarity": [round(point.avg_intra_similarity, 6) for point in scan],
        "avg_inter_similarity": [round(point.avg_inter_similarity, 6) for point in scan],
        "unassigned_event_count": [point.unassigned_event_count for point in scan],
    }
    return {
        "criterion": criterion,
        "plateau_ratio": plateau_ratio,
        "node_count": len(graph.nodes),
        "event_count": len(graph.event_ids),
        "matrix": matrix,
        "recommended_interval": list(region.recommended_interval) if region.recommended_interval else None,
        "inflection": region.inflection,
        "plateau_thresholds": list(region.plateau_thresholds),
        "reason": region.reason,
        "discipline": "阈值敏感性只测切分依据与鲁棒性，不参与准确率声明",
    }
