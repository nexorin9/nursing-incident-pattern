"""核心↔退化档行为对照（M3 · 核心差异化 · Task 26）。

核心分区（标签传播 + 模块度改进，Task 21/22）与退化档基线（因素重合度
聚合，Task 8）在**同一批输入**上跑**同一套指标**，产出可复现对比报告
`reports/cluster-compare.json`。这是本项目「凭什么比现有做法强」的核心
证据——**不做算法复刻，只守行为契约**（同簇高相似 / 跨簇低相似 / 层级
单调）。

五项指标（每个实现各算一套，逐字段对照）：

1. `cluster_count` —— 簇数；
2. `avg_intra_similarity` —— 同簇已存在边的平均 Jaccard 相似度（正向契约，
   越高越好）；
3. `avg_inter_similarity` —— 跨簇已存在边的平均 Jaccard 相似度（反向契约，
   越低越好）；
4. `hierarchy_monotonic` —— 层级单调性 / 分离度：簇对 (C1,C2) 中跨簇平均
   相似度 ≤ min(C1 同簇, C2 同簇) 的簇对占比（1.0 = 完全分离，簇内比簇间
   更相似）；
5. `unassigned_event_count` —— 未归属事件数：该实现的因素分区把事件的全部
   因素都放进单点簇（无模式同伴）的事件数——越低越好（事件都归进了模式族）。

对照判读（Task 26 验收）：**核心须在同簇相似度（更高）与未归属事件数
（更少）上优于退化档**，否则告警并记录。**若退化档在某些批次表现更好，
报告如实记录，不为衬托核心而压低对照**（Task 8 纪律）。

两个实现都产出 {因素: 簇 id} 分区，指标在同一张因素共现图上计算，保证
对照公平。随机性：聚类本身确定性；`seed` 仅记入报告标识输入批次。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .baseline_cluster import DEFAULT_MERGE_THRESHOLD, baseline_partition
from .clustering import (
    DEFAULT_MAX_ITER,
    WEIGHT_JACCARD,
    FactorCooccurrenceGraph,
    ModularityOptimizer,
    build_factor_graph,
    label_propagation,
    partition_from_lp,
    weights_from_graph,
)
from .extraction import EventExtraction


@dataclass(frozen=True)
class ImplementationMetrics:
    """一个实现（核心 / 退化档）的五项指标。"""

    name: str
    cluster_count: int
    avg_intra_similarity: float
    avg_inter_similarity: float
    hierarchy_monotonic: float
    unassigned_event_count: int
    partition: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ComparisonResult:
    """对照结果：两实现五指标 + 判读结论。"""

    core: ImplementationMetrics
    baseline: ImplementationMetrics
    core_wins: bool  # 核心是否在同簇相似度与未归属事件数上均优于退化档
    warnings: tuple[str, ...]
    batch_ref: str
    seed: int
    criterion: str = WEIGHT_JACCARD


def _asserted_event_factors(extractions: Sequence[EventExtraction]) -> dict[str, set[str]]:
    """event →  asserted 因素集合。"""

    event_factors: dict[str, set[str]] = {}
    for extraction in extractions:
        if extraction.signal != "asserted":
            continue
        factors = {factor.rule_id for factor in extraction.factors}
        if factors:
            event_factors[extraction.incident_no] = factors
    return event_factors


# -- 两个实现的因素分区 ------------------------------------------------------


def core_factor_partition(
    extractions: Sequence[EventExtraction],
    criterion: str = WEIGHT_JACCARD,
    threshold: float = 0.0,
) -> dict[str, str]:
    """核心分区：建图 → 标签传播 → 模块度改进 → {因素: 簇 id}。"""

    graph = build_factor_graph(extractions)
    if not graph.nodes:
        return {}
    lp = label_propagation(graph, criterion=criterion, threshold=threshold, max_iter=DEFAULT_MAX_ITER)
    partition = partition_from_lp(lp)
    weights = weights_from_graph(graph, criterion=criterion, threshold=threshold)
    optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
    return optimizer.improve(partition).partition


def baseline_factor_partition(
    extractions: Sequence[EventExtraction],
    merge_threshold: float = DEFAULT_MERGE_THRESHOLD,
) -> dict[str, str]:
    """退化档基线分区：因素重合度聚合 → 把因素映射到 {因素: 簇 id}。

    基线簇是事件簇（prototype = 簇内事件因素并集），一个因素可能落在
    多个 prototype 里；按「该因素所在事件数最多的簇」确定性归属
    （平票按 cluster_id 字典序），保证得到干净的因子分区供同套指标计算。
    """

    result = baseline_partition(extractions, merge_threshold=merge_threshold)
    # 因素 → [(所属簇事件数, cluster_id)]
    factor_candidates: dict[str, list[tuple[int, str]]] = {}
    for cluster in result.clusters:
        size = len(cluster.event_ids)
        for factor in cluster.factors:
            factor_candidates.setdefault(factor, []).append((size, cluster.cluster_id))

    partition: dict[str, str] = {}
    # 所有 asserted 因素都要有归属（不在任何 prototype 的 → 单点簇）
    all_factors = sorted(
        {factor for factors in _asserted_event_factors(extractions).values() for factor in factors}
    )
    for index, factor in enumerate(all_factors):
        candidates = factor_candidates.get(factor)
        if candidates:
            best = sorted(candidates, key=lambda item: (-item[0], item[1]))[0][1]
            partition[factor] = best
        else:
            partition[factor] = f"SINGLETON-{factor}"
    return partition


# -- 五项指标 ----------------------------------------------------------------


def _avg_edge_similarity(
    adjacency: dict[str, dict[str, float]],
    partition: dict[str, str],
    same_cluster: bool,
) -> float:
    """同簇 / 跨簇已存在边（权重 > 0）的平均权重。"""

    total = 0.0
    count = 0
    nodes = sorted(adjacency)
    for i, node_a in enumerate(nodes):
        for node_b in nodes[i + 1 :]:
            weight = adjacency[node_a].get(node_b, 0.0)
            if weight <= 0:
                continue
            is_same = partition.get(node_a, node_a) == partition.get(node_b, node_b)
            if is_same == same_cluster:
                total += weight
                count += 1
    return total / count if count else 0.0


def _cluster_intra_similarity(
    adjacency: dict[str, dict[str, float]], partition: dict[str, str]
) -> dict[str, float]:
    """每个簇的同簇平均相似度（层级单调性用）。"""

    clusters: dict[str, list[str]] = {}
    for node, cluster_id in partition.items():
        clusters.setdefault(cluster_id, []).append(node)
    intra: dict[str, float] = {}
    for cluster_id, members in clusters.items():
        total = 0.0
        count = 0
        member_set = set(members)
        for i, node_a in enumerate(members):
            for node_b in members[i + 1 :]:
                weight = adjacency.get(node_a, {}).get(node_b, 0.0)
                if weight > 0:
                    total += weight
                    count += 1
        intra[cluster_id] = total / count if count else 0.0
    return intra


def _hierarchy_monotonic(
    adjacency: dict[str, dict[str, float]], partition: dict[str, str]
) -> float:
    """层级单调性 / 分离度：跨簇平均相似度 ≤ min(两簇同簇) 的簇对占比。"""

    clusters: dict[str, list[str]] = {}
    for node, cluster_id in partition.items():
        clusters.setdefault(cluster_id, []).append(node)
    intra = _cluster_intra_similarity(adjacency, partition)
    cluster_ids = sorted(clusters)
    if len(cluster_ids) < 2:
        return 1.0  # 单簇无跨簇对，视为完全单调
    monotonic_pairs = 0
    total_pairs = 0
    for i, cluster_a in enumerate(cluster_ids):
        members_a = set(clusters[cluster_a])
        for cluster_b in cluster_ids[i + 1 :]:
            members_b = set(clusters[cluster_b])
            # 跨簇平均相似度
            total = 0.0
            count = 0
            for node_a in members_a:
                for node_b in members_b:
                    weight = adjacency.get(node_a, {}).get(node_b, 0.0)
                    if weight > 0:
                        total += weight
                        count += 1
            inter = total / count if count else 0.0
            total_pairs += 1
            if inter <= min(intra[cluster_a], intra[cluster_b]) + 1e-12:
                monotonic_pairs += 1
    return monotonic_pairs / total_pairs if total_pairs else 1.0


def _unassigned_event_count(
    partition: dict[str, str], event_factors: dict[str, set[str]]
) -> int:
    """未归属事件数：全部因素都被该实现放进单点簇的事件数。"""

    # 单点簇 = 该簇 id 只映射一个因素
    cluster_sizes: dict[str, int] = {}
    for cluster_id in partition.values():
        cluster_sizes[cluster_id] = cluster_sizes.get(cluster_id, 0) + 1
    unassigned = 0
    for event_id, factors in event_factors.items():
        event_factors_in_partition = [f for f in factors if f in partition]
        if not event_factors_in_partition:
            unassigned += 1
            continue
        # 全部因素都在单点簇 → 无模式同伴 → 未归属
        if all(cluster_sizes.get(partition[f], 0) <= 1 for f in event_factors_in_partition):
            unassigned += 1
    return unassigned


def compute_metrics(
    name: str,
    partition: dict[str, str],
    graph: FactorCooccurrenceGraph,
    extractions: Sequence[EventExtraction],
    criterion: str = WEIGHT_JACCARD,
) -> ImplementationMetrics:
    """在因素共现图上计算一个实现分区的五项指标。"""

    adjacency = graph.adjacency(criterion, 0.0)  # 指标用全图（不滤边），对照公平
    event_factors = _asserted_event_factors(extractions)
    return ImplementationMetrics(
        name=name,
        cluster_count=len(set(partition.values())) if partition else 0,
        avg_intra_similarity=round(_avg_edge_similarity(adjacency, partition, same_cluster=True), 6),
        avg_inter_similarity=round(_avg_edge_similarity(adjacency, partition, same_cluster=False), 6),
        hierarchy_monotonic=round(_hierarchy_monotonic(adjacency, partition), 6),
        unassigned_event_count=_unassigned_event_count(partition, event_factors),
        partition=partition,
    )


# -- 对照与判读 --------------------------------------------------------------


def compare(
    extractions: Sequence[EventExtraction],
    batch_ref: str = "cluster-compare",
    seed: int = 20260901,
    criterion: str = WEIGHT_JACCARD,
    merge_threshold: float = DEFAULT_MERGE_THRESHOLD,
) -> ComparisonResult:
    """核心 vs 退化档：同一输入跑两套五指标 + 判读结论。"""

    graph = build_factor_graph(extractions)
    core_partition = core_factor_partition(extractions, criterion=criterion)
    baseline_partition_map = baseline_factor_partition(extractions, merge_threshold=merge_threshold)

    core = compute_metrics("core", core_partition, graph, extractions, criterion)
    baseline = compute_metrics("baseline", baseline_partition_map, graph, extractions, criterion)

    warnings: list[str] = []
    # 判读：核心须在同簇相似度（更高）与未归属事件数（更少）上优于退化档
    intra_better = core.avg_intra_similarity >= baseline.avg_intra_similarity
    unassigned_better = core.unassigned_event_count <= baseline.unassigned_event_count
    if not intra_better:
        warnings.append(
            f"核心同簇相似度 {core.avg_intra_similarity} 未优于退化档 "
            f"{baseline.avg_intra_similarity}——如实记录，不压低对照"
        )
    if not unassigned_better:
        warnings.append(
            f"核心未归属事件 {core.unassigned_event_count} 未少于退化档 "
            f"{baseline.unassigned_event_count}——如实记录"
        )
    core_wins = intra_better and unassigned_better

    return ComparisonResult(
        core=core,
        baseline=baseline,
        core_wins=core_wins,
        warnings=tuple(warnings),
        batch_ref=batch_ref,
        seed=seed,
        criterion=criterion,
    )


def comparison_report_dict(result: ComparisonResult) -> dict:
    """ComparisonResult → 可落 JSON 的字典（五指标 × 两实现 + 判读 + 批次/种子）。"""

    def metrics_dict(metrics: ImplementationMetrics) -> dict:
        return {
            "cluster_count": metrics.cluster_count,
            "avg_intra_similarity": metrics.avg_intra_similarity,
            "avg_inter_similarity": metrics.avg_inter_similarity,
            "hierarchy_monotonic": metrics.hierarchy_monotonic,
            "unassigned_event_count": metrics.unassigned_event_count,
        }

    return {
        "batch_ref": result.batch_ref,
        "seed": result.seed,
        "criterion": result.criterion,
        "core": metrics_dict(result.core),
        "baseline": metrics_dict(result.baseline),
        "core_wins": result.core_wins,
        "warnings": list(result.warnings),
        "interpretation": (
            "核心在同簇相似度与未归属事件数上均优于退化档"
            if result.core_wins
            else "退化档在某些指标上不弱于核心——如实记录（见 warnings），不压低对照"
        ),
        "discipline": "行为对照只守同簇高相似/跨簇低相似/层级单调契约，不做算法复刻，不参与准确率声明",
    }
