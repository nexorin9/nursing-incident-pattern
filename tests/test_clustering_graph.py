"""因素共现图验收（Task 7 · 核心差异化 M3 前半）。

覆盖：双口径边权（共现次数 / Jaccard）、自环边、多重边、零度图、
孤立因素节点、全同质图、阈值过滤、簇结构重叠度、从抽取结果建图、
400 条规模建图不崩。只测鲁棒性与结构正确性，不做准确率声明。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "scripts"))

from nursing_incident_pattern.clustering import (  # noqa: E402
    WEIGHT_COOCURRENCE,
    WEIGHT_JACCARD,
    EdgeWeight,
    FactorCooccurrenceGraph,
    build_factor_graph,
)
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction  # noqa: E402


def _graph_from(events: dict[str, list[str]]) -> FactorCooccurrenceGraph:
    graph = FactorCooccurrenceGraph()
    for event_id, factors in events.items():
        graph.add_event(event_id, factors)
    return graph


# -- 双口径边权 --------------------------------------------------------------


def test_dual_weight_criteria():
    """共现次数与 Jaccard 各算各的：R1-R3 共现 2 次，Jaccard=2/4=0.5。"""

    graph = _graph_from(
        {
            "E1": ["R1", "R3"],
            "E2": ["R1", "R3"],
            "E3": ["R1"],
            "E4": ["R3"],
        }
    )
    assert graph.cooccurrence_count("R1", "R3") == 2
    assert graph.jaccard("R1", "R3") == pytest.approx(0.5)
    # 无序性：R3-R1 与 R1-R3 同一条边
    assert graph.cooccurrence_count("R3", "R1") == 2
    edge = next(
        edge for edge in graph.edges() if {edge.factor_a, edge.factor_b} == {"R1", "R3"}
    )
    assert edge.cooccurrence == 2 and edge.jaccard == pytest.approx(0.5)
    assert edge.event_ids == ("E1", "E2"), "边要保留共现事件编号（可解释）"


def test_jaccard_without_any_cooccurrence():
    """两因素都出现过但从不共现 → 无边、Jaccard 记 0（不是除零错误）。"""

    graph = _graph_from({"E1": ["R1"], "E2": ["R2"]})
    assert graph.cooccurrence_count("R1", "R2") == 0
    assert graph.jaccard("R1", "R2") == 0.0
    assert graph.edges() == []


def test_unknown_criterion_raises():
    edge = EdgeWeight("R1", "R2", cooccurrence=1, jaccard=0.5)
    with pytest.raises(ValueError):
        edge.weight("manhattan")


# -- 自环边 ------------------------------------------------------------------


def test_self_loop_recorded_but_not_part_of_pairwise_similarity():
    """自环不计入跨因素相似度：记录在 self_loops，edges() 里没有它。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E1", ["R1", "R3"])
    graph.add_edge("R1", "R1", "E2")  # 显式自环
    assert "R1" in graph.self_loop_nodes()
    assert all(
        {edge.factor_a, edge.factor_b} != {"R1"}
        for edge in graph.edges()
    ), "自环不应出现在跨因素边里"
    assert graph.edge_records("R1", "R1") == ()
    # 自环节点仍是图节点
    assert "R1" in graph.nodes


# -- 多重边与可解释性 --------------------------------------------------------


def test_multi_event_edges_accumulate_with_provenance():
    """同一因素对多次共现 → 计数累积、事件编号逐条可回看。"""

    graph = _graph_from(
        {
            "E1": ["R4", "R6"],
            "E2": ["R4", "R6"],
            "E3": ["R4", "R6"],
            "E4": ["R4"],
        }
    )
    assert graph.cooccurrence_count("R4", "R6") == 3
    assert graph.edge_records("R4", "R6") == ("E1", "E2", "E3")
    assert graph.jaccard("R4", "R6") == pytest.approx(3 / 4), "并集是 {E1..E4}"


# -- 零度图 / 孤立节点 / 全同质图 --------------------------------------------


def test_zero_degree_graph_all_nodes_isolated():
    """零度图：每条事件只有一个因素 → 无跨因素边，全部节点零度。"""

    graph = _graph_from({f"E{i}": [rule] for i, rule in enumerate(["R1", "R2", "R3"])})
    assert graph.edges() == []
    assert set(graph.isolated_nodes()) == {"R1", "R2", "R3"}
    assert graph.stats()["edges"] == 0


def test_isolated_node_alongside_connected_ones():
    """孤立因素节点单独成桶，不影响其余节点的边。"""

    graph = _graph_from(
        {
            "E1": ["R1", "R2"],
            "E2": ["R1", "R2"],
            "E3": ["R9"],  # R9 从未共现
        }
    )
    assert graph.isolated_nodes() == ("R9",)
    assert graph.cooccurrence_count("R1", "R2") == 2
    assert "R1" not in graph.isolated_nodes() and "R2" not in graph.isolated_nodes()


def test_fully_homogeneous_graph():
    """全同质图：所有事件同一因素集 → 单条边、共现=事件数、Jaccard=1。"""

    graph = _graph_from({f"E{i}": ["R3", "R4"] for i in range(20)})
    edges = graph.edges()
    assert len(edges) == 1
    assert edges[0].cooccurrence == 20
    assert edges[0].jaccard == pytest.approx(1.0)
    assert graph.isolated_nodes() == ()


# -- 阈值过滤与邻接 ----------------------------------------------------------


def test_threshold_filter_on_both_criteria():
    graph = _graph_from(
        {
            "E1": ["R1", "R2"],
            "E2": ["R1", "R2"],
            "E3": ["R1", "R3"],
            "E4": ["R2", "R3"],
            "E5": ["R1", "R4"],
        }
    )
    # 因素事件集：R1={E1,E2,E3,E5} R2={E1,E2,E4} R3={E3,E4} R4={E5}
    # R1-R2：共现 2，Jaccard 2/5=0.4；R1-R4：共现 1，Jaccard 1/4=0.25；
    # R1-R3：共现 1，Jaccard 1/5=0.2；R2-R3：共现 1，Jaccard 1/4=0.25；
    # R2-R4 / R3-R4：无边
    strong = graph.edges_at_least(WEIGHT_COOCURRENCE, 2)
    assert {(e.factor_a, e.factor_b) for e in strong} == {("R1", "R2")}
    assert graph.jaccard("R1", "R4") == pytest.approx(0.25)
    loose = graph.edges_at_least(WEIGHT_JACCARD, 0.3)
    assert {(e.factor_a, e.factor_b) for e in loose} == {("R1", "R2")}
    looser = graph.edges_at_least(WEIGHT_JACCARD, 0.2)
    assert len(looser) == 4, "阈值降到 0.2 应纳入 R1-R3 / R1-R4 / R2-R3"
    adjacency = graph.adjacency(WEIGHT_JACCARD, 0.3)
    assert set(adjacency) == {"R1", "R2", "R3", "R4"}
    # 邻接对称
    for node, neighbours in adjacency.items():
        for neighbour in neighbours:
            assert node in adjacency[neighbour]


# -- 簇结构 ------------------------------------------------------------------


def test_cluster_from_factors_reports_overlap():
    graph = _graph_from(
        {
            "E1": ["R1", "R2"],
            "E2": ["R1"],
            "E3": ["R3"],
        }
    )
    clusters = graph.cluster_from_factors([["R1", "R2"], ["R3"]])
    assert len(clusters) == 2
    first, second = clusters
    assert first.factors == ("R1", "R2")
    assert first.event_ids == ("E1", "E2")
    assert first.event_overlap == {"E1": 2, "E2": 1}, "E1 落在簇内的因素数是 2"
    assert second.event_ids == ("E3",)


# -- 从抽取结果建图 ----------------------------------------------------------


def _extraction(incident_no: str, rule_ids: tuple[str, ...], signal: str = "asserted") -> EventExtraction:
    return EventExtraction(
        incident_no=incident_no,
        batch_ref="t7",
        source_file="test.csv",
        source_line=2,
        narrative="",
        factors=tuple(
            FactorExtraction(
                rule_id=rule_id,
                factor=rule_id,
                elements_missing=(rule_id,),
                elements_present=(),
                elements_unknown=(),
                evidence_sentence="",
                evidence_start=0,
                evidence_end=0,
                decidability="可判定",
            )
            for rule_id in rule_ids
        ),
        signal=signal,
    )


def test_build_factor_graph_only_takes_asserted_events():
    """pending / undecidable 的事件不进图（待补证据不是聚类素材）。"""

    extractions = [
        _extraction("E1", ("R1", "R3")),
        _extraction("E2", ("R1", "R3")),
        _extraction("E3", (), signal="pending_only"),
        _extraction("E4", (), signal="undecidable"),
        _extraction("E5", ("R9",)),
    ]
    graph = build_factor_graph(extractions)
    assert graph.cooccurrence_count("R1", "R3") == 2
    assert "E3" not in graph.event_ids and "E4" not in graph.event_ids
    assert graph.isolated_nodes() == ("R9",)


def test_graph_build_is_deterministic():
    extractions = [_extraction(f"E{i}", ("R1", "R3") if i % 2 else ("R2", "R4")) for i in range(30)]
    first = build_factor_graph(extractions).stats()
    second = build_factor_graph(extractions).stats()
    assert first == second


# -- 400 条规模（鲁棒性与耗时，不做准确率声明）------------------------------


def test_400_event_scale_build_does_not_crash():
    from cluster_scale_report import _synthetic_extractions

    extractions = _synthetic_extractions(400, seed=20260901)
    started = time.perf_counter()
    graph = build_factor_graph(extractions)
    elapsed = time.perf_counter() - started
    stats = graph.stats()
    assert stats["events"] == 400
    assert stats["nodes"] <= 9  # 因素节点不超过 R1–R9
    assert stats["edges"] >= 1
    assert elapsed < 5.0, f"400 条建图耗时 {elapsed:.2f}s 超出预算"
    # 阈值扫描入口在规模图上可用
    assert len(graph.edges_at_least(WEIGHT_JACCARD, 0.3)) >= 0
