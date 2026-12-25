"""簇→模式族贪心最大重叠对齐验收（Task 27 · 核心差异化 M3）。

覆盖：贪心最大重叠配对、一对一约束、unmatched 三分类（无重叠 / 重叠过低 /
一对一冲突）各写明原因、待人工归并清单（cluster_id + 事件数 + 建议候选）、
未归属事件单独列出、matched + unmatched == 簇总数（不丢簇）、确定性、
从抽取结果建条款族事件集。

「聚簇是提案、指派才是判定」的桥：未匹配簇进待人工归并清单，不静默丢弃、
不自动生效（人工确认门在 Task 28）。
"""

from __future__ import annotations

import random

import pytest

from nursing_incident_pattern.cluster_align import (
    STATUS_CONFLICT,
    STATUS_LOW_OVERLAP,
    STATUS_MATCHED,
    STATUS_NO_OVERLAP,
    AlignResult,
    PatternFamily,
    align_clusters,
    build_pattern_families,
    manual_merge_list,
)
from nursing_incident_pattern.clustering import FactorCluster
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction
from nursing_incident_pattern.rules import RULES


def _cluster(cluster_id: str, factors: tuple[str, ...], event_ids: tuple[str, ...]) -> FactorCluster:
    return FactorCluster(
        cluster_id=cluster_id,
        factors=factors,
        event_ids=event_ids,
        event_overlap={event: len(factors) for event in event_ids},
    )


def _family(rule_id: str, event_ids: tuple[str, ...]) -> PatternFamily:
    return PatternFamily(rule_id=rule_id, name=RULES[rule_id].name, event_ids=frozenset(event_ids))


# -- 基本配对 + 计数守恒 -----------------------------------------------------


def test_matched_and_unmatched_sum_to_total():
    """matched + unmatched == 簇总数（不丢簇）。"""

    families = [_family("R1", ("E1", "E2")), _family("R2", ("E3", "E4")), _family("R9", ("E9",))]
    clusters = [
        _cluster("C1", ("R1",), ("E1", "E2")),  # 配 R1
        _cluster("C2", ("R2",), ("E3", "E4")),  # 配 R2
        _cluster("C3", ("R5",), ("E5", "E6")),  # 与所有族无重叠 → unmatched
    ]
    result = align_clusters(clusters, families)
    assert result.total_clusters == 3
    assert result.matched_count + result.unmatched_count == 3
    assert result.matched_count == 2
    assert result.unmatched_count == 1


def test_greedy_max_overlap_wins_family():
    """重叠度最高的簇优先配到该族（贪心最大重叠）。"""

    # R1 与 C_big 重叠 3，与 C_small 重叠 1 → C_big 配 R1
    families = [_family("R1", ("E1", "E2", "E3", "E4"))]
    clusters = [
        _cluster("C_small", ("R2",), ("E4",)),  # 重叠 R1 = 1
        _cluster("C_big", ("R1",), ("E1", "E2", "E3")),  # 重叠 R1 = 3
    ]
    result = align_clusters(clusters, families, min_overlap=1)
    c_big = next(a for a in result.alignments if a.cluster_id == "C_big")
    c_small = next(a for a in result.alignments if a.cluster_id == "C_small")
    assert c_big.status == STATUS_MATCHED and c_big.pattern_family == "R1"
    # C_small 的最高重叠族 R1 已被 C_big 占用 → 一对一冲突
    assert c_small.status == STATUS_CONFLICT


# -- 一对一约束 --------------------------------------------------------------


def test_one_to_one_constraint():
    """一个族至多配一个簇，一个簇至多配一个族。"""

    families = [_family("R1", ("E1", "E2"))]
    clusters = [
        _cluster("C1", ("R1",), ("E1",)),
        _cluster("C2", ("R1",), ("E2",)),
    ]
    result = align_clusters(clusters, families, min_overlap=1)
    matched = [a for a in result.alignments if a.status == STATUS_MATCHED]
    assert len(matched) == 1, "单族只能配一个簇"
    assert matched[0].pattern_family == "R1"
    # 配到的簇与族都唯一
    assert sum(1 for a in result.alignments if a.pattern_family == "R1") == 1


# -- unmatched 三分类 --------------------------------------------------------


def test_no_overlap_cluster():
    """与所有族无事件重叠 → no_overlap，建议候选为空。"""

    families = [_family("R1", ("E1", "E2"))]
    clusters = [_cluster("C1", ("R5",), ("E5", "E6"))]  # E5/E6 不在任何族
    result = align_clusters(clusters, families)
    alignment = result.alignments[0]
    assert alignment.status == STATUS_NO_OVERLAP
    assert alignment.pattern_family is None
    assert alignment.overlap == 0
    assert alignment.candidates == (), "无重叠簇无建议候选"
    assert "无重叠" in alignment.reason or "无事件重叠" in alignment.reason


def test_low_overlap_cluster():
    """最高重叠 > 0 但 < 阈值 → low_overlap（簇过小 / 重叠过低）。"""

    families = [_family("R1", ("E1", "E2"))]
    clusters = [_cluster("C1", ("R1",), ("E1", "E2"))]  # 重叠 2
    # min_overlap=3 → 重叠 2 < 3 → low_overlap
    result = align_clusters(clusters, families, min_overlap=3)
    alignment = result.alignments[0]
    assert alignment.status == STATUS_LOW_OVERLAP
    assert alignment.overlap == 2
    assert alignment.candidates == ("R1",), "低重叠簇仍给建议候选"
    assert "阈值" in alignment.reason


def test_conflict_cluster():
    """最高重叠 ≥ 阈值但达标族被占 → conflict（一对一冲突）。"""

    families = [_family("R1", ("E1", "E2", "E3"))]
    clusters = [
        _cluster("C1", ("R1",), ("E1", "E2", "E3")),  # 重叠 3
        _cluster("C2", ("R1",), ("E1", "E2")),  # 重叠 2，但 R1 被 C1 占
    ]
    result = align_clusters(clusters, families, min_overlap=2)
    by_id = {a.cluster_id: a for a in result.alignments}
    assert by_id["C1"].status == STATUS_MATCHED
    assert by_id["C2"].status == STATUS_CONFLICT
    assert by_id["C2"].overlap == 2
    assert "冲突" in by_id["C2"].reason or "占用" in by_id["C2"].reason


# -- 待人工归并清单 + 未归属事件 --------------------------------------------


def test_manual_merge_list_fields():
    """待人工归并清单：cluster_id + 事件数 + 建议候选 + 原因（落盘用）。"""

    families = [_family("R1", ("E1",))]
    clusters = [
        _cluster("C1", ("R1",), ("E1",)),
        _cluster("C2", ("R5",), ("E5", "E6")),  # 无重叠 → 待人工归并
    ]
    result = align_clusters(clusters, families)
    merge_list = manual_merge_list(result)
    assert len(merge_list) == 1
    entry = merge_list[0]
    assert entry["cluster_id"] == "C2"
    assert entry["event_count"] == 2
    assert entry["status"] == STATUS_NO_OVERLAP
    assert entry["reason"]
    assert "suggested_families" in entry


def test_unaffiliated_events_listed():
    """未归属事件：不在任何 matched 簇事件集里的事件单独列出。"""

    families = [_family("R1", ("E1", "E2"))]
    clusters = [
        _cluster("C1", ("R1",), ("E1",)),  # 配 R1，覆盖 E1
        _cluster("C2", ("R5",), ("E7",)),  # 无重叠 → unmatched，E7 未归属
    ]
    result = align_clusters(clusters, families)
    # E1 在 matched 簇 C1；E7 在 unmatched 簇 C2 → E7 未归属
    assert "E7" in result.unaffiliated_events
    assert "E1" not in result.unaffiliated_events


def test_unmatched_clusters_not_dropped():
    """未匹配簇不静默丢弃：全部进 unmatched_clusters 清单。"""

    families = [_family("R1", ("E1",))]
    clusters = [
        _cluster("C1", ("R1",), ("E1",)),
        _cluster("C2", ("R2",), ("E2",)),  # 无重叠
        _cluster("C3", ("R3",), ("E3",)),  # 无重叠
    ]
    result = align_clusters(clusters, families)
    unmatched_ids = {a.cluster_id for a in result.unmatched_clusters}
    assert unmatched_ids == {"C2", "C3"}
    assert result.matched_count + result.unmatched_count == result.total_clusters == 3


# -- 确定性 ------------------------------------------------------------------


def test_alignment_deterministic():
    families = [_family("R1", ("E1", "E2")), _family("R2", ("E2", "E3"))]
    clusters = [
        _cluster("C1", ("R1", "R2"), ("E1", "E2")),
        _cluster("C2", ("R2",), ("E2", "E3")),
    ]
    first = align_clusters(clusters, families)
    second = align_clusters(clusters, families)
    assert [(a.cluster_id, a.pattern_family, a.status, a.overlap) for a in first.alignments] == [
        (a.cluster_id, a.pattern_family, a.status, a.overlap) for a in second.alignments
    ]
    assert first.unaffiliated_events == second.unaffiliated_events


def test_min_overlap_negative_raises():
    with pytest.raises(ValueError):
        align_clusters([], [], min_overlap=-1)


# -- 从抽取结果建条款族 ------------------------------------------------------


def _extraction(no: str, rules) -> EventExtraction:
    return EventExtraction(
        incident_no=no, batch_ref="t27", source_file="s.csv", source_line=2, narrative="",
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


def test_build_pattern_families_event_sets():
    """条款族事件集 = asserted 因素含该族 rule_id 的事件。"""

    extractions = [
        _extraction("E1", ("R1", "R2")),
        _extraction("E2", ("R1",)),
        _extraction("E3", ("R3",)),
    ]
    families = build_pattern_families(extractions)
    by_rule = {family.rule_id: family for family in families}
    # R1–R10 十类标签齐备
    assert set(by_rule) == set(RULES)
    assert set(by_rule["R1"].event_ids) == {"E1", "E2"}
    assert set(by_rule["R2"].event_ids) == {"E1"}
    assert set(by_rule["R3"].event_ids) == {"E3"}
    assert set(by_rule["R9"].event_ids) == set()  # 本批未触及


def test_build_pattern_families_ignores_non_asserted():
    """pending / undecidable 事件不进族事件集（待补证据不是聚类素材）。"""

    pending = EventExtraction(
        incident_no="E9", batch_ref="t27", source_file="s.csv", source_line=2, narrative="",
        factors=(), signal="pending_only",
    )
    families = build_pattern_families([_extraction("E1", ("R1",)), pending])
    by_rule = {family.rule_id: family for family in families}
    assert set(by_rule["R1"].event_ids) == {"E1"}
    assert "E9" not in by_rule["R1"].event_ids
