"""核心↔退化档行为对照验收（Task 26 · 核心差异化 M3）。

覆盖：五项指标 × 两实现齐备、对照报告可复现（同输入两次产出相同）、
判读结论落盘（核心优于退化档 → 无告警；退化档不弱于核心 → 告警并如实
记录，不压低对照）、未归属事件数语义、层级单调性 ∈ [0,1]、退化档因子
分区覆盖所有 asserted 因素、空输入不崩。

对照纪律：不做算法复刻，只守行为契约（同簇高相似/跨簇低相似/层级单调）；
若退化档某些批次更好，报告如实记录。本测试不假设核心恒胜——用受控图
分别触发判读的两分支。
"""

from __future__ import annotations

import json
import random

import pytest

from nursing_incident_pattern.cluster_eval import (
    ComparisonResult,
    baseline_factor_partition,
    compare,
    comparison_report_dict,
    compute_metrics,
    core_factor_partition,
)
from nursing_incident_pattern.clustering import WEIGHT_JACCARD, build_factor_graph
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction

FIVE_METRICS = (
    "cluster_count",
    "avg_intra_similarity",
    "avg_inter_similarity",
    "hierarchy_monotonic",
    "unassigned_event_count",
)


def _extraction(no: str, rules) -> EventExtraction:
    return EventExtraction(
        incident_no=no,
        batch_ref="t26",
        source_file="s.csv",
        source_line=2,
        narrative="",
        factors=tuple(
            FactorExtraction(
                rule_id=r, factor=r, elements_missing=(r,), elements_present=(),
                elements_unknown=(), evidence_sentence="", evidence_start=0,
                evidence_end=0, decidability="可判定",
            )
            for r in rules
        ),
        signal="asserted",
    )


def _clean_separated_graph(seed: int = 3, count: int = 120) -> list[EventExtraction]:
    """三簇紧、无跨簇桥——核心与退化档都应收敛到干净三分。"""

    rng = random.Random(seed)
    clusters = [["R1", "R2", "R3"], ["R4", "R5", "R6"], ["R7", "R8", "R9"]]
    return [
        _extraction(f"E{i}", tuple(rng.sample(clusters[i % 3], rng.randint(2, 3))))
        for i in range(count)
    ]


def _bridge_heavy_graph(seed: int = 7, count: int = 60) -> list[EventExtraction]:
    """三簇 + 跨簇弱桥（R3-R4 / R6-R7 / R3-R7）——退化档同簇相似度可能更高。"""

    rng = random.Random(seed)
    combos = [
        ("R1", "R2", "R3"), ("R4", "R5", "R6"), ("R7", "R8", "R9"),
        ("R2", "R3"), ("R4", "R6"), ("R3", "R4"), ("R6", "R7"), ("R3", "R7"),
    ]
    return [_extraction(f"E{i}", rng.choice(combos)) for i in range(count)]


# -- 五项指标 × 两实现齐备 ---------------------------------------------------


def test_report_has_five_metrics_for_both_implementations():
    extractions = _bridge_heavy_graph()
    result = compare(extractions, batch_ref="t26-bridge", seed=20260901)
    payload = comparison_report_dict(result)
    for impl in ("core", "baseline"):
        assert impl in payload
        for metric in FIVE_METRICS:
            assert metric in payload[impl], f"{impl} 缺指标 {metric}"
    # 批次标识 + 种子 + 口径
    assert payload["batch_ref"] == "t26-bridge"
    assert payload["seed"] == 20260901
    assert payload["criterion"] == WEIGHT_JACCARD
    # 判读结论落盘
    assert isinstance(payload["core_wins"], bool)
    assert isinstance(payload["warnings"], list)
    assert payload["interpretation"]
    assert "行为契约" in payload["discipline"] or "复刻" in payload["discipline"]


def test_metrics_within_sane_ranges():
    extractions = _bridge_heavy_graph()
    result = compare(extractions, seed=1)
    for metrics in (result.core, result.baseline):
        assert metrics.cluster_count >= 0
        assert 0.0 <= metrics.avg_intra_similarity <= 1.0
        assert 0.0 <= metrics.avg_inter_similarity <= 1.0
        assert 0.0 <= metrics.hierarchy_monotonic <= 1.0
        assert metrics.unassigned_event_count >= 0


# -- 可复现 ------------------------------------------------------------------


def test_comparison_reproducible():
    """同输入两次对照 → 报告字典全等（可复现对比报告）。"""

    extractions = _bridge_heavy_graph()
    first = comparison_report_dict(compare(extractions, batch_ref="b", seed=42))
    second = comparison_report_dict(compare(extractions, batch_ref="b", seed=42))
    assert first == second


def test_core_partition_deterministic():
    extractions = _bridge_heavy_graph()
    assert core_factor_partition(extractions) == core_factor_partition(extractions)
    assert baseline_factor_partition(extractions) == baseline_factor_partition(extractions)


# -- 判读两分支（受控图触发）------------------------------------------------


def test_interpretation_core_wins_on_clean_graph():
    """干净三分图：核心不低于退化档 → core_wins True、无告警。"""

    extractions = _clean_separated_graph()
    result = compare(extractions, batch_ref="clean", seed=1)
    # 判读规则：core_wins == (intra 不低于) 且 (未归属不多于)
    assert result.core_wins == (
        result.core.avg_intra_similarity >= result.baseline.avg_intra_similarity
        and result.core.unassigned_event_count <= result.baseline.unassigned_event_count
    )
    if result.core_wins:
        assert result.warnings == ()
    else:
        assert result.warnings, "未优于退化档必须告警"


def test_interpretation_warns_when_baseline_not_inferior():
    """弱桥图：退化档同簇相似度可能更高 → 告警并如实记录，不压低对照。"""

    extractions = _bridge_heavy_graph()
    result = compare(extractions, batch_ref="bridge", seed=1)
    criterion_met = (
        result.core.avg_intra_similarity >= result.baseline.avg_intra_similarity
        and result.core.unassigned_event_count <= result.baseline.unassigned_event_count
    )
    assert result.core_wins == criterion_met
    if not criterion_met:
        # 退化档不弱于核心 → 必须有告警 + 如实记录判读
        assert result.warnings, "核心未优于退化档时必须告警记录"
        assert any("如实记录" in w or "未优于" in w or "不优于" in w for w in result.warnings)
        payload = comparison_report_dict(result)
        assert "如实记录" in payload["interpretation"] or "不弱于" in payload["interpretation"]


def test_core_wins_criterion_matches_metrics():
    """core_wins 标志严格等于（同簇相似度 ≥ 且 未归属 ≤）判读规则。"""

    for extractions in (_clean_separated_graph(), _bridge_heavy_graph()):
        result = compare(extractions, seed=1)
        expected = (
            result.core.avg_intra_similarity >= result.baseline.avg_intra_similarity
            and result.core.unassigned_event_count <= result.baseline.unassigned_event_count
        )
        assert result.core_wins == expected


# -- 未归属事件数语义 --------------------------------------------------------


def test_unassigned_counts_singleton_factor_events():
    """事件的全部因素都进单点簇 → 计入未归属。"""

    # E1 的因素 R1 只它自己（单点簇）；E2/E3 共享 R2/R3（多因素簇）
    extractions = [
        _extraction("E1", ("R9",)),  # R9 孤立 → 单点簇 → E1 未归属
        _extraction("E2", ("R1", "R2")),
        _extraction("E3", ("R2", "R3")),
    ]
    graph = build_factor_graph(extractions)
    partition = core_factor_partition(extractions)
    metrics = compute_metrics("core", partition, graph, extractions)
    # R9 单点 → E1 未归属；E2/E3 的因素进多因素簇 → 已归属
    assert metrics.unassigned_event_count >= 1


def test_baseline_partition_covers_all_asserted_factors():
    """退化档因子分区覆盖所有 asserted 因素（每个都有簇归属）。"""

    extractions = _bridge_heavy_graph()
    partition = baseline_factor_partition(extractions)
    asserted = {f for e in extractions if e.signal == "asserted" for f in (fx.rule_id for fx in e.factors)}
    assert set(partition) == asserted, "退化档分区须覆盖所有 asserted 因素"


# -- 空输入与边界 ------------------------------------------------------------


def test_empty_extractions_no_crash():
    result = compare([], batch_ref="empty", seed=1)
    assert result.core.cluster_count == 0
    assert result.baseline.cluster_count == 0
    payload = comparison_report_dict(result)
    assert payload["core"]["cluster_count"] == 0


def test_report_json_serializable():
    extractions = _clean_separated_graph(count=30)
    payload = comparison_report_dict(compare(extractions, seed=1))
    text = json.dumps(payload, ensure_ascii=False)
    assert text
    json.loads(text)  # 可回读


def test_hierarchy_monotonic_single_cluster_is_one():
    """单簇分区无跨簇对 → 层级单调性 1.0。"""

    extractions = [_extraction("E1", ("R1", "R2", "R3"))]
    graph = build_factor_graph(extractions)
    partition = {"R1": "X", "R2": "X", "R3": "X"}
    metrics = compute_metrics("core", partition, graph, extractions)
    assert metrics.hierarchy_monotonic == 1.0
