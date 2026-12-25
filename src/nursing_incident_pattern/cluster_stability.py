"""簇稳定性扰动评估（M3 · 核心差异化 · Task 25）。

对同一批输入做扰动重跑，度量簇结构漂移（同一对事件的同簇一致性变化 +
簇数变化）；稳定性低于阈值的切分**不得直接进入命名**，必须先人工看或
先降级为退化档。

三类扰动算子（各可独立开关）：

* `order_shuffle` —— 事件顺序打乱：聚类对输入顺序不变，漂移应≈0
  （检验确定性/顺序无关）；
* `sampling_drop` —— 10% 事件抽样剔除：重建图重跑，度量簇结构漂移；
* `synonym_substitution` —— 因素表述同义替换：模拟同义写法被抽取成
  相关但不同的因素（抽取噪声），度量簇对这种噪声的稳定性。

漂移度量 `pair_consistency`：两次运行的**同簇对一致性** = 在两次分区里
都同簇的因素对 / 可比因素对（两运行共有的节点对），附**簇数变化**。

稳定性门：同簇一致性 < `drift_threshold` 即标 `unstable`——该信号供
命名（Task 9/29）与窗口（Task 47）消费：**不稳定切分阻断自动命名**，
转人工看或降级退化档（Task 8 基线）。

产物：`reports/cluster-stability.json`（scripts/cluster_stability_report.py）。
纪律：本分析只测**鲁棒性与切分可信度**，不参与准确率声明。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Sequence

from .clustering import (
    DEFAULT_MAX_ITER,
    WEIGHT_JACCARD,
    ModularityOptimizer,
    build_factor_graph,
    label_propagation,
    partition_from_lp,
    weights_from_graph,
)
from .extraction import EventExtraction

#: 易混因素同义组（spec 金标准负样本③的易混对：R2↔R3 级别调整/标识、
#: R4↔R6 交接班/值班、R3↔R7 标识/危急值）。同义替换在这些相关因素间进行，
#: 模拟「同一子模式不同写法」被抽取成相邻因素噪声。
SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"R2", "R3"}),
    frozenset({"R4", "R6"}),
    frozenset({"R3", "R7"}),
)

#: 三类扰动算子名。
PERTURBATION_OPS = ("order_shuffle", "sampling_drop", "synonym_substitution")

#: 默认稳定性阈值：同簇一致性低于它即 unstable。
DEFAULT_DRIFT_THRESHOLD = 0.7

#: 默认抽样剔除比例。
DEFAULT_SAMPLE_FRACTION = 0.10

#: 默认同义替换比例。
DEFAULT_SYNONYM_RATE = 0.15


@dataclass(frozen=True)
class PerturbationResult:
    """一类扰动的漂移度量 + 稳定性判定。"""

    name: str
    enabled: bool
    consistency: float  # 同簇对一致性（0–1，1=完全稳定）
    comparable_pairs: int  # 可比因素对数
    cluster_count_baseline: int
    cluster_count_perturbed: int
    cluster_count_delta: int
    stable: bool  # consistency >= drift_threshold
    detail: str = ""


@dataclass(frozen=True)
class StabilityReport:
    """稳定性评估报告：三类扰动 × 漂移指标 + 总体判定。"""

    perturbations: tuple[PerturbationResult, ...]
    overall_stable: bool
    drift_threshold: float
    baseline_cluster_count: int
    node_count: int
    event_count: int


def _cluster_partition(
    extractions: Sequence[EventExtraction],
    criterion: str = WEIGHT_JACCARD,
    threshold: float = 0.0,
    max_iter: int = DEFAULT_MAX_ITER,
) -> dict[str, str]:
    """从抽取结果建图 → LP + 模块度改进 → {因素: 簇 id} 分区。"""

    graph = build_factor_graph(extractions)
    if not graph.nodes:
        return {}
    lp = label_propagation(graph, criterion=criterion, threshold=threshold, max_iter=max_iter)
    lp_partition = partition_from_lp(lp)
    weights = weights_from_graph(graph, criterion=criterion, threshold=threshold)
    optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
    return optimizer.improve(lp_partition).partition


def pair_consistency(baseline: dict[str, str], perturbed: dict[str, str]) -> tuple[float, int]:
    """同簇对一致性 = 关系保持的因素对 / 可比因素对（共有节点对）。

    一对节点 (a,b) 「关系保持」= 在两次分区里**同簇**或**异簇**的关系
    一致（同→同 或 异→异）。一致性 = 关系保持的对数 / 可比对数：
    两次分区完全相同 → 1.0（顺序打乱应得此值）；结构漂移越大 → 越低。
    共有节点不足一对时 consistency=0.0（退化，视为最大漂移）+ comparable=0。
    """

    common = sorted(set(baseline) & set(perturbed))
    comparable = 0
    consistent = 0
    for i, node_a in enumerate(common):
        for node_b in common[i + 1 :]:
            comparable += 1
            same_baseline = baseline[node_a] == baseline[node_b]
            same_perturbed = perturbed[node_a] == perturbed[node_b]
            if same_baseline == same_perturbed:  # 关系保持（同→同 或 异→异）
                consistent += 1
    consistency = consistent / comparable if comparable else 0.0
    return consistency, comparable


# -- 扰动算子 ----------------------------------------------------------------


def perturb_order_shuffle(extractions: Sequence[EventExtraction], seed: int) -> list[EventExtraction]:
    """事件顺序打乱（图结构不变，检验顺序无关性）。"""

    shuffled = list(extractions)
    random.Random(seed).shuffle(shuffled)
    return shuffled


def perturb_sampling_drop(
    extractions: Sequence[EventExtraction], seed: int, fraction: float = DEFAULT_SAMPLE_FRACTION
) -> list[EventExtraction]:
    """抽样剔除 fraction 比例的事件（保留 (1-fraction)）。"""

    if not extractions:
        return []
    rng = random.Random(seed)
    keep = max(1, round(len(extractions) * (1.0 - fraction)))
    indices = list(range(len(extractions)))
    rng.shuffle(indices)
    kept_indices = sorted(indices[:keep])
    return [extractions[i] for i in kept_indices]


def _synonym_partner(factor: str, rng: random.Random) -> str | None:
    """从该因素的同义组里随机选一个替换因素（无同义组返回 None）。"""

    groups = [group for group in SYNONYM_GROUPS if factor in group]
    if not groups:
        return None
    group = rng.choice(groups)
    partners = sorted(group - {factor})
    return rng.choice(partners) if partners else None


def perturb_synonym_substitution(
    extractions: Sequence[EventExtraction], seed: int, rate: float = DEFAULT_SYNONYM_RATE
) -> list[EventExtraction]:
    """同义替换：对 rate 比例的事件，把其中一个因素换成同义组伙伴。

    模拟同义写法被抽取成相关但不同的因素（抽取噪声）。返回新的抽取
    列表（不改原对象——EventExtraction 冻结，重建受扰事件的 factors）。
    """

    rng = random.Random(seed)
    perturbed: list[EventExtraction] = []
    for extraction in extractions:
        if rng.random() >= rate or not extraction.factors:
            perturbed.append(extraction)
            continue
        # 选一个可替换的因素
        replaceable = [
            (idx, factor.rule_id)
            for idx, factor in enumerate(extraction.factors)
            if _synonym_partner(factor.rule_id, rng) is not None
        ]
        if not replaceable:
            perturbed.append(extraction)
            continue
        idx, rule_id = rng.choice(replaceable)
        partner = _synonym_partner(rule_id, rng)
        if partner is None:
            perturbed.append(extraction)
            continue
        new_factors = tuple(
            factor if position != idx else _relabel(factor, partner)
            for position, factor in enumerate(extraction.factors)
        )
        perturbed.append(
            EventExtraction(
                incident_no=extraction.incident_no,
                batch_ref=extraction.batch_ref,
                source_file=extraction.source_file,
                source_line=extraction.source_line,
                narrative=extraction.narrative,
                factors=new_factors,
                pending=extraction.pending,
                triggered_domains=extraction.triggered_domains,
                missing_key_elements=extraction.missing_key_elements,
                missing_ratio=extraction.missing_ratio,
                signal=extraction.signal,
                undecidable_reason=extraction.undecidable_reason,
            )
        )
    return perturbed


def _relabel(factor, new_rule_id: str):
    """把因素的 rule_id/factor 换成同义伙伴（其余证据字段保留）。"""

    from dataclasses import replace

    return replace(factor, rule_id=new_rule_id, factor=new_rule_id)


def apply_perturbation(
    name: str, extractions: Sequence[EventExtraction], seed: int, **kwargs
) -> list[EventExtraction]:
    """按算子名应用扰动。"""

    if name == "order_shuffle":
        return perturb_order_shuffle(extractions, seed)
    if name == "sampling_drop":
        return perturb_sampling_drop(extractions, seed, kwargs.get("fraction", DEFAULT_SAMPLE_FRACTION))
    if name == "synonym_substitution":
        return perturb_synonym_substitution(extractions, seed, kwargs.get("rate", DEFAULT_SYNONYM_RATE))
    raise ValueError(f"未知扰动算子：{name}（可选 {PERTURBATION_OPS}）")


# -- 稳定性分析 --------------------------------------------------------------


def run_stability_analysis(
    extractions: Sequence[EventExtraction],
    drift_threshold: float = DEFAULT_DRIFT_THRESHOLD,
    ops: Sequence[str] = PERTURBATION_OPS,
    seed: int = 20260901,
    criterion: str = WEIGHT_JACCARD,
    synonym_rate: float = DEFAULT_SYNONYM_RATE,
    sample_fraction: float = DEFAULT_SAMPLE_FRACTION,
) -> StabilityReport:
    """对三类扰动各重跑分区，度量漂移 + 稳定性判定。

    `synonym_rate` / `sample_fraction` 调扰动强度（默认 0.15 / 0.10）；
    稳定性门：某扰动同簇一致性 < `drift_threshold` 即标 unstable，
    `overall_stable` 为所有启用扰动都 stable 的合取。
    """

    baseline = _cluster_partition(extractions, criterion=criterion)
    baseline_count = len(set(baseline.values())) if baseline else 0

    results: list[PerturbationResult] = []
    for name in ops:
        perturbed_extractions = apply_perturbation(
            name,
            extractions,
            seed,
            fraction=sample_fraction,
            rate=synonym_rate,
        )
        perturbed = _cluster_partition(perturbed_extractions, criterion=criterion)
        consistency, comparable = pair_consistency(baseline, perturbed)
        perturbed_count = len(set(perturbed.values())) if perturbed else 0
        stable = comparable > 0 and consistency >= drift_threshold
        results.append(
            PerturbationResult(
                name=name,
                enabled=True,
                consistency=round(consistency, 6),
                comparable_pairs=comparable,
                cluster_count_baseline=baseline_count,
                cluster_count_perturbed=perturbed_count,
                cluster_count_delta=perturbed_count - baseline_count,
                stable=stable,
                detail=(
                    f"同簇对一致性 {consistency:.4f}（可比 {comparable} 对）"
                    f"{'≥' if stable else '<'} 阈值 {drift_threshold}"
                    + ("，稳定" if stable else "，不稳定——阻断自动命名，转人工或降级退化档")
                ),
            )
        )

    overall_stable = all(result.stable for result in results) if results else False
    return StabilityReport(
        perturbations=tuple(results),
        overall_stable=overall_stable,
        drift_threshold=drift_threshold,
        baseline_cluster_count=baseline_count,
        node_count=len({factor.rule_id for e in extractions for factor in e.factors}),
        event_count=len(extractions),
    )


def stability_report_dict(report: StabilityReport) -> dict:
    """StabilityReport → 可落 JSON 的字典（三类扰动 × 漂移指标 + 判定）。"""

    return {
        "drift_threshold": report.drift_threshold,
        "overall_stable": report.overall_stable,
        "baseline_cluster_count": report.baseline_cluster_count,
        "node_count": report.node_count,
        "event_count": report.event_count,
        "perturbations": [
            {
                "name": p.name,
                "enabled": p.enabled,
                "consistency": p.consistency,
                "comparable_pairs": p.comparable_pairs,
                "cluster_count_baseline": p.cluster_count_baseline,
                "cluster_count_perturbed": p.cluster_count_perturbed,
                "cluster_count_delta": p.cluster_count_delta,
                "stable": p.stable,
                "detail": p.detail,
            }
            for p in report.perturbations
        ],
        "discipline": "簇稳定性只测鲁棒性与切分可信度，不参与准确率声明；不稳定切分阻断自动命名",
    }
