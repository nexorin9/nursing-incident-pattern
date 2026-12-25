"""跨季度 pattern_fid 复用匹配验收（Task 34 · 核心差异化 M3）。

覆盖：同义模式族沿用既有 fid（复用而非新建）、冲突族并列 + 人工判定提示
（不强行归并）、低相似不判定（不给结论）、fid 生成规则（稳定/批次内唯一/
跨季度可复用/不含季度号）、只对已确认族匹配、**同义族复用后跨季度族数不
膨胀**、判定确定性。支撑「本季度整改与模式库复用」。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.pattern_fid import (
    DECISION_CONFLICT,
    DECISION_INSUFFICIENT,
    DECISION_REUSE,
    ClusterInput,
    PatternFam,
    factor_similarity,
    generate_pattern_fid,
    match_cross_quarter,
    reconcile,
)


# -- fid 生成规则 ------------------------------------------------------------


def test_fid_stable_for_same_content():
    """同一模式内容（因素集 + 条款）跨季度得到同一 fid（可复用）。"""

    fid_a = generate_pattern_fid(("R1", "R2", "R3"), "R1")
    fid_b = generate_pattern_fid(("R3", "R1", "R2"), "R1")  # 因素排序无关
    assert fid_a == fid_b, "同内容同 fid（跨季度可复用）"


def test_fid_unique_for_different_content():
    """不同内容 → 不同 fid（批次内唯一）。"""

    fid1 = generate_pattern_fid(("R1", "R2"), "R1")
    fid2 = generate_pattern_fid(("R1", "R3"), "R1")
    fid3 = generate_pattern_fid(("R1", "R2"), "R2")
    assert len({fid1, fid2, fid3}) == 3


def test_fid_does_not_contain_quarter():
    """fid 不含季度号（跨季度复用同一 fid，而非每季度新建）。"""

    fid = generate_pattern_fid(("R1", "R2", "R3"))
    assert fid.startswith("PF-")
    assert "2026" not in fid and "Q1" not in fid


# -- 相似度 ------------------------------------------------------------------


def test_factor_similarity_jaccard():
    assert factor_similarity(("R1", "R2", "R3"), ("R1", "R2", "R3")) == 1.0
    assert factor_similarity(("R1", "R2"), ("R2", "R3")) == pytest.approx(1 / 3)
    assert factor_similarity(("R1",), ("R2",)) == 0.0
    assert factor_similarity((), ("R1",)) == 0.0  # 空集不判相似


# -- 同义族沿用 fid（复用）--------------------------------------------------


def test_synonym_family_reuses_existing_fid():
    """本季度簇与上季度已确认族同义（相似度达标且唯一最优）→ 沿用既有 fid。"""

    existing = PatternFam(
        pattern_fid=generate_pattern_fid(("R1", "R2", "R3"), "R1"),
        factors=("R1", "R2", "R3"), rule_id="R1", name="身份查对族", quarter="2025Q4", confirmed=True,
    )
    cluster = ClusterInput(cluster_id="C-this", factors=("R1", "R2", "R3"), rule_id="R1")
    decision = match_cross_quarter(cluster, [existing])
    assert decision.decision == DECISION_REUSE
    assert decision.matched_fid == existing.pattern_fid, "沿用既有 fid（复用而非新建）"
    assert decision.similarity == 1.0
    assert "沿用既有 fid" in decision.hint


def test_partial_overlap_reuses_above_threshold():
    """部分因素重叠但相似度 ≥ 阈值 → 复用。"""

    existing = PatternFam(
        pattern_fid="PF-existing", factors=("R1", "R2", "R3"), confirmed=True,
    )
    # 簇 (R1,R2,R3,R4) 与 existing Jaccard = 3/4 = 0.75 ≥ 0.5
    cluster = ClusterInput(cluster_id="C", factors=("R1", "R2", "R3", "R4"))
    decision = match_cross_quarter(cluster, [existing])
    assert decision.decision == DECISION_REUSE
    assert decision.matched_fid == "PF-existing"


# -- 冲突族并列（不强行归并）------------------------------------------------


def test_conflict_family_parallel_with_hint():
    """两个候选族相似度接近（top2 差 < 裕度）→ 冲突并列 + 人工判定提示。"""

    existing = [
        PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True),
        PatternFam(pattern_fid="PF-B", factors=("R2", "R3", "R4"), confirmed=True),
    ]
    # 簇 (R2,R3) 与 A、B 相似度都 = 2/3（top2 差 0 < 裕度 0.1）→ 冲突
    cluster = ClusterInput(cluster_id="C", factors=("R2", "R3"))
    decision = match_cross_quarter(cluster, existing)
    assert decision.decision == DECISION_CONFLICT
    assert decision.matched_fid is None, "冲突不强行归并（不给单一 fid）"
    assert len(decision.candidates) == 2, "并列两个候选"
    cand_fids = {fid for fid, _sim in decision.candidates}
    assert cand_fids == {"PF-A", "PF-B"}
    assert "人工判定" in decision.hint or "并列" in decision.hint


# -- 低相似不判定 ------------------------------------------------------------


def test_low_similarity_no_conclusion():
    """最高相似度 < 阈值 → 不判定（不给结论，建议新建或待人工）。"""

    existing = [PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True)]
    cluster = ClusterInput(cluster_id="C", factors=("R7", "R8", "R9"))  # 相似度 0
    decision = match_cross_quarter(cluster, existing)
    assert decision.decision == DECISION_INSUFFICIENT
    assert decision.matched_fid is None
    assert "不判定" in decision.hint or "阈值" in decision.hint


def test_empty_existing_families_insufficient():
    """无上季度模式库（空）→ 不判定（新建）。"""

    cluster = ClusterInput(cluster_id="C", factors=("R1", "R2"))
    decision = match_cross_quarter(cluster, [])
    assert decision.decision == DECISION_INSUFFICIENT
    assert decision.similarity == 0.0


def test_only_confirmed_families_matched():
    """待确认/草稿族不作为复用基准（只匹配已确认族）。"""

    existing = [
        PatternFam(pattern_fid="PF-draft", factors=("R1", "R2", "R3"), confirmed=False),
    ]
    cluster = ClusterInput(cluster_id="C", factors=("R1", "R2", "R3"))
    decision = match_cross_quarter(cluster, existing)
    # 唯一的族未确认 → 无复用基准 → 不判定
    assert decision.decision == DECISION_INSUFFICIENT


# -- 跨季度族数不膨胀 --------------------------------------------------------


def test_reconcile_synonym_reuse_does_not_inflate():
    """同义族复用后跨季度族数不膨胀（reused 不新增 fid）。"""

    existing = [
        PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True, quarter="2025Q4"),
    ]
    clusters = [ClusterInput(cluster_id="C1", factors=("R1", "R2", "R3"))]  # 复用 PF-A
    result = reconcile(clusters, existing)
    assert result.reused == 1
    assert result.new == 0
    assert result.conflict == 0
    assert result.total_families == result.baseline_families == 1, "复用不膨胀族数"


def test_reconcile_mixed_reuse_new_conflict():
    """混合簇：复用 + 新建 + 冲突，统计正确，复用不膨胀。"""

    existing = [
        PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True),
        PatternFam(pattern_fid="PF-B", factors=("R2", "R3", "R4"), confirmed=True),
    ]
    clusters = [
        ClusterInput(cluster_id="C-reuse", factors=("R1", "R2", "R3")),  # 复用 PF-A（唯一最优）
        ClusterInput(cluster_id="C-new", factors=("R7", "R8", "R9")),  # 新建（低相似）
        ClusterInput(cluster_id="C-conflict", factors=("R2", "R3")),  # 冲突（PF-A/PF-B 接近）
    ]
    result = reconcile(clusters, existing)
    assert result.reused == 1
    assert result.new == 1
    assert result.conflict == 1
    decisions = {d.cluster_id: d.decision for d in result.decisions}
    assert decisions["C-reuse"] == DECISION_REUSE
    assert decisions["C-new"] == DECISION_INSUFFICIENT
    assert decisions["C-conflict"] == DECISION_CONFLICT


def test_reconcile_conflict_counted_separately():
    """冲突族并列待人工，单独计数（不混入复用或新建）。"""

    existing = [
        PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True),
        PatternFam(pattern_fid="PF-B", factors=("R2", "R3", "R4"), confirmed=True),
    ]
    clusters = [ClusterInput(cluster_id="C", factors=("R2", "R3"))]
    result = reconcile(clusters, existing)
    assert result.conflict == 1
    assert result.reused == 0 and result.new == 0


# -- 确定性 ------------------------------------------------------------------


def test_match_deterministic():
    existing = [
        PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3"), confirmed=True),
        PatternFam(pattern_fid="PF-B", factors=("R2", "R3", "R4"), confirmed=True),
    ]
    cluster = ClusterInput(cluster_id="C", factors=("R2", "R3"))
    first = match_cross_quarter(cluster, existing)
    second = match_cross_quarter(cluster, existing)
    assert first.decision == second.decision
    assert first.matched_fid == second.matched_fid
    assert first.candidates == second.candidates


def test_threshold_configurable():
    """复用阈值可配：阈值调高 → 原本复用的变不判定。"""

    existing = [PatternFam(pattern_fid="PF-A", factors=("R1", "R2", "R3", "R4"), confirmed=True)]
    cluster = ClusterInput(cluster_id="C", factors=("R1", "R2", "R3"))  # Jaccard 3/4=0.75
    assert match_cross_quarter(cluster, existing, reuse_threshold=0.5).decision == DECISION_REUSE
    assert match_cross_quarter(cluster, existing, reuse_threshold=0.9).decision == DECISION_INSUFFICIENT
