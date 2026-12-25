"""簇稳定性扰动评估验收（Task 25 · 核心差异化 M3）。

覆盖：三类扰动算子（顺序打乱 / 抽样剔除 / 同义替换）各可独立开关、
漂移度量（同簇对一致性 + 簇数变化）、扰动可复现（固定种子）、稳定性门
（一致性 < 阈值 → unstable 阻断自动命名）、极端抽样不崩、报告结构。
只测鲁棒性与切分可信度，不参与准确率声明。
"""

from __future__ import annotations

import random

import pytest

from nursing_incident_pattern import cluster_stability as cs
from nursing_incident_pattern.cluster_stability import (
    PERTURBATION_OPS,
    PerturbationResult,
    pair_consistency,
    perturb_order_shuffle,
    perturb_sampling_drop,
    perturb_synonym_substitution,
    run_stability_analysis,
    stability_report_dict,
)
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction

COMBOS = [
    ("R1", "R2", "R3"),
    ("R4", "R5", "R6"),
    ("R7", "R8", "R9"),
    ("R2", "R3"),
    ("R4", "R6"),
    ("R3", "R7"),
]


def _extraction(no: str, rules) -> EventExtraction:
    return EventExtraction(
        incident_no=no,
        batch_ref="t25",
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


def _synthetic(count: int = 40, seed: int = 7) -> list[EventExtraction]:
    rng = random.Random(seed)
    return [_extraction(f"E{i}", rng.choice(COMBOS)) for i in range(count)]


# -- 漂移度量 pair_consistency ----------------------------------------------


def test_pair_consistency_identical_is_one():
    """两次分区完全相同 → 一致性 1.0（顺序打乱应得此值）。"""

    partition = {"R1": "A", "R2": "A", "R3": "B", "R4": "B"}
    consistency, comparable = pair_consistency(partition, partition)
    assert consistency == 1.0
    assert comparable == 6  # C(4,2)


def test_pair_consistency_divergent_is_low():
    """结构漂移大 → 一致性低（关系保持的对少）。"""

    baseline = {"R1": "A", "R2": "A", "R3": "B", "R4": "B"}
    perturbed = {"R1": "A", "R2": "B", "R3": "A", "R4": "B"}
    consistency, comparable = pair_consistency(baseline, perturbed)
    assert consistency < 0.5
    assert comparable == 6


def test_pair_consistency_degenerate_no_common_nodes():
    """共有节点不足一对 → 一致性 0.0（退化=最大漂移）+ comparable 0。"""

    consistency, comparable = pair_consistency({"R1": "A"}, {"R2": "B"})
    assert consistency == 0.0
    assert comparable == 0


# -- 三类扰动算子 ------------------------------------------------------------


def test_order_shuffle_preserves_multiset():
    """顺序打乱：事件集合不变（只换顺序）。"""

    extractions = _synthetic()
    shuffled = perturb_order_shuffle(extractions, seed=42)
    assert len(shuffled) == len(extractions)
    assert {e.incident_no for e in shuffled} == {e.incident_no for e in extractions}


def test_order_shuffle_yields_identical_partition():
    """顺序打乱 → 图结构不变 → 分区与基线全等 → 一致性 1.0。"""

    extractions = _synthetic()
    baseline = cs._cluster_partition(extractions)
    shuffled = perturb_order_shuffle(extractions, seed=42)
    perturbed = cs._cluster_partition(shuffled)
    assert baseline == perturbed, "顺序无关：分区应全等"
    consistency, _ = pair_consistency(baseline, perturbed)
    assert consistency == 1.0


def test_sampling_drop_reduces_events():
    extractions = _synthetic(40)
    dropped = perturb_sampling_drop(extractions, seed=1, fraction=0.10)
    assert len(dropped) == 36  # 40 × 0.9
    assert {e.incident_no for e in dropped} <= {e.incident_no for e in extractions}


def test_synonym_substitution_changes_factors():
    """同义替换：高强度下受扰事件的因素集发生变化（抽取噪声）。"""

    extractions = _synthetic(40)
    perturbed = perturb_synonym_substitution(extractions, seed=1, rate=0.8)
    changed = sum(
        1 for base, pert in zip(extractions, perturbed)
        if {f.rule_id for f in base.factors} != {f.rule_id for f in pert.factors}
    )
    assert changed > 0, "高替换率下应有事件因素被替换"
    # 替换只在同义组内：新增因素必是某原因素的同义伙伴
    for base, pert in zip(extractions, perturbed):
        base_rules = {f.rule_id for f in base.factors}
        pert_rules = {f.rule_id for f in pert.factors}
        for added in pert_rules - base_rules:
            assert any(
                added in group and (base_rules & group)
                for group in cs.SYNONYM_GROUPS
            ), f"新增因素 {added} 不是原因素的同义伙伴（越组替换）"


def test_perturbation_reproducible():
    """固定种子 → 同一命令两次扰动结果一致。"""

    extractions = _synthetic()
    a = perturb_synonym_substitution(extractions, seed=99, rate=0.5)
    b = perturb_synonym_substitution(extractions, seed=99, rate=0.5)
    assert [e.incident_no for e in a] == [e.incident_no for e in b]
    assert all(
        {f.rule_id for f in x.factors} == {f.rule_id for f in y.factors} for x, y in zip(a, b)
    )
    c = perturb_order_shuffle(extractions, seed=99)
    d = perturb_order_shuffle(extractions, seed=99)
    assert [e.incident_no for e in c] == [e.incident_no for e in d]


# -- 稳定性分析 + 门 ---------------------------------------------------------


def test_stability_gate_blocks_unstable():
    """高强度同义替换 + 高阈值 → 一致性 < 阈值 → unstable，阻断自动命名。"""

    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(
        extractions, drift_threshold=0.9, ops=("synonym_substitution",), seed=1, synonym_rate=0.8
    )
    result = report.perturbations[0]
    assert result.consistency < 0.9, "高强度同义替换应产生漂移"
    assert result.stable is False, "一致性低于阈值应标不稳定"
    assert report.overall_stable is False
    assert "阻断自动命名" in result.detail


def test_stability_gate_passes_stable():
    """顺序打乱（一致性 1.0）+ 常规阈值 → stable。"""

    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(
        extractions, drift_threshold=0.7, ops=("order_shuffle",), seed=1
    )
    result = report.perturbations[0]
    assert result.consistency == 1.0
    assert result.stable is True
    assert report.overall_stable is True


def test_stable_flag_follows_threshold_rule():
    """每个扰动的 stable 标志 == (comparable>0 且 consistency>=阈值) 规则。"""

    extractions = _synthetic(40, seed=7)
    threshold = 0.85
    report = run_stability_analysis(extractions, drift_threshold=threshold, seed=3)
    for result in report.perturbations:
        expected = result.comparable_pairs > 0 and result.consistency >= threshold
        assert result.stable == expected, f"{result.name} stable 标志与阈值规则不符"
    assert report.overall_stable == all(r.stable for r in report.perturbations)


def test_ops_independently_toggleable():
    """算子可独立开关：ops 子集 → 只跑选中的扰动。"""

    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(extractions, ops=("order_shuffle", "sampling_drop"), seed=1)
    names = {p.name for p in report.perturbations}
    assert names == {"order_shuffle", "sampling_drop"}
    assert "synonym_substitution" not in names
    assert all(p.enabled for p in report.perturbations)


def test_all_three_ops_run_by_default():
    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(extractions, seed=1)
    assert {p.name for p in report.perturbations} == set(PERTURBATION_OPS)
    assert len(report.perturbations) == 3


# -- 极端抽样不崩 ------------------------------------------------------------


def test_extreme_sampling_no_crash():
    """剔除 99% 事件 → 图近空 → 不崩，一致性 ∈ [0,1]，报告有效。"""

    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(
        extractions, ops=("sampling_drop",), seed=1, sample_fraction=0.99
    )
    result = report.perturbations[0]
    assert 0.0 <= result.consistency <= 1.0
    assert result.comparable_pairs >= 0


def test_empty_extractions_no_crash():
    """空输入 → 不崩，overall_stable False（无扰动可判）。"""

    report = run_stability_analysis([], seed=1)
    assert report.overall_stable is False
    assert report.baseline_cluster_count == 0


# -- 报告结构 ----------------------------------------------------------------


def test_report_structure():
    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(extractions, drift_threshold=0.7, seed=1)
    payload = stability_report_dict(report)
    # 三类扰动 × 漂移指标
    assert len(payload["perturbations"]) == 3
    for p in payload["perturbations"]:
        for key in ("name", "consistency", "comparable_pairs", "cluster_count_delta", "stable", "detail"):
            assert key in p, f"扰动结果缺字段 {key}"
        assert 0.0 <= p["consistency"] <= 1.0
    # 总体判定 + 阈值 + 纪律
    assert isinstance(payload["overall_stable"], bool)
    assert payload["drift_threshold"] == 0.7
    assert "不参与" in payload["discipline"] and "准确率" in payload["discipline"]
    assert payload["node_count"] > 0 and payload["event_count"] == 40


def test_report_json_serializable():
    import json

    extractions = _synthetic(40, seed=7)
    report = run_stability_analysis(extractions, seed=1)
    payload = stability_report_dict(report)
    text = json.dumps(payload, ensure_ascii=False)  # 不抛错
    assert text
