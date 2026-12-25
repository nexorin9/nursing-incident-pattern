"""异步标签传播验收（Task 21 · 核心差异化 M3）。

覆盖：收敛判据（标签变化率）、震荡检测（标签回退→终止留痕，不死循环）、
五类边界（零度图 / 孤立因素节点 / 全同质图 / 单边连通 / 标签震荡）、
簇非空且迭代次数在上限内、确定性可复现。

震荡边界用例的图与初始标签来自固定种子搜索（seed=42 trial=2573）的
真实震荡实例，重建后两次运行结果全等——不是伪造的震荡。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.clustering import (
    WEIGHT_COOCURRENCE,
    FactorCooccurrenceGraph,
    detect_label_oscillation,
    label_propagation,
)

# -- 震荡实例图（seed=42 trial=2573 真实搜索所得，确定性重建）---------------

_OSC_EDGES = [
    ("N0", "N2", 1), ("N5", "N9", 1), ("N1", "N3", 3), ("N1", "N5", 2),
    ("N10", "N4", 2), ("N3", "N6", 1), ("N0", "N5", 1), ("N5", "N6", 1),
    ("N5", "N8", 2), ("N10", "N9", 1), ("N0", "N1", 1), ("N6", "N7", 1),
    ("N1", "N8", 1), ("N6", "N9", 2), ("N7", "N8", 2), ("N0", "N8", 1),
    ("N2", "N8", 1), ("N3", "N5", 1), ("N3", "N8", 1), ("N0", "N10", 1),
    ("N0", "N4", 1), ("N2", "N4", 1), ("N2", "N7", 1), ("N7", "N9", 1),
    ("N2", "N6", 1), ("N2", "N9", 1),
]
_OSC_INIT = {
    "N0": "3", "N1": "4", "N10": "4", "N2": "4", "N3": "4", "N4": "3",
    "N5": "4", "N6": "3", "N7": "1", "N8": "4", "N9": "2",
}


def _osc_graph() -> FactorCooccurrenceGraph:
    graph = FactorCooccurrenceGraph()
    eid = 0
    for a, b, count in _OSC_EDGES:
        for _ in range(count):
            eid += 1
            graph.add_edge(a, b, f"E{eid}")
    return graph


def _complete_graph(nodes: list[str]) -> FactorCooccurrenceGraph:
    """全同质图：所有节点两两共现（每个事件含全部节点）。"""

    graph = FactorCooccurrenceGraph()
    for i in range(3):
        graph.add_event(f"E{i}", nodes)
    return graph


# -- 震荡检测器单元 ----------------------------------------------------------


def test_detector_catches_label_revert():
    history = [{"n": "1"}, {"n": "2"}, {"n": "1"}, {"n": "2"}]
    oscillated, nodes, count = detect_label_oscillation(history, window=1)
    assert oscillated is True
    assert nodes == ["n"]
    assert count >= 1, "回退事件须计数"


def test_detector_stable_history_no_oscillation():
    history = [{"n": "1"}, {"n": "1"}, {"n": "1"}, {"n": "1"}]
    oscillated, nodes, count = detect_label_oscillation(history, window=1)
    assert oscillated is False
    assert nodes == [] and count == 0


def test_detector_too_short_history():
    """历史深度不足 window+1 不判震荡（避免首几轮正常赋值误报）。"""

    history = [{"n": "1"}, {"n": "2"}]
    oscillated, nodes, count = detect_label_oscillation(history, window=3)
    assert oscillated is False


def test_detector_only_oscillating_nodes_listed():
    history = [
        {"a": "1", "b": "1"},
        {"a": "2", "b": "1"},
        {"a": "1", "b": "1"},  # a 回退 1→2→1
        {"a": "2", "b": "1"},
    ]
    oscillated, nodes, count = detect_label_oscillation(history, window=1)
    assert oscillated is True
    assert nodes == ["a"], "只列震荡节点，稳定节点 b 不在内"


# -- 标签传播：收敛与边界 ----------------------------------------------------


def test_fully_homogeneous_converges_to_one_cluster():
    graph = _complete_graph(["R1", "R2", "R3", "R4", "R5"])
    result = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    assert result.converged is True
    assert len(result.clusters) == 1, "全同质图应收敛到一簇"
    assert set(result.clusters[0].factors) == {"R1", "R2", "R3", "R4", "R5"}
    assert result.iterations <= 50


def test_zero_degree_graph_all_isolated_single_clusters():
    """零度图：无跨因素边 → 每节点单独成桶，不崩、不产生空簇。"""

    graph = FactorCooccurrenceGraph()
    for i in range(4):
        graph.add_event(f"E{i}", [f"R{i}"])  # 单因素事件，无边
    result = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    assert len(result.clusters) == 4, "零度图每节点单独成簇"
    assert all(len(cluster.factors) == 1 for cluster in result.clusters)
    assert result.iterations <= 50


def test_isolated_node_alongside_connected():
    """孤立因素节点单独成簇，不影响相连节点的聚类。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E1", ["R1", "R2"])
    graph.add_event("E2", ["R1", "R2"])
    graph.add_event("E3", ["R9"])  # R9 孤立
    result = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    # R1、R2 共现 → 一簇；R9 孤立 → 单点簇
    cluster_sizes = sorted(len(c.factors) for c in result.clusters)
    assert cluster_sizes == [1, 2]
    isolated = [c for c in result.clusters if c.factors == ("R9",)]
    assert isolated, "孤立节点 R9 应单独成簇"


def test_single_edge_connects_two_nodes():
    """单边连通：两节点一边 → 聚成一簇。"""

    graph = FactorCooccurrenceGraph()
    graph.add_edge("R1", "R2", "E1")
    result = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    assert len(result.clusters) == 1
    assert set(result.clusters[0].factors) == {"R1", "R2"}


def test_label_oscillation_produces_mark_not_infinite_loop():
    """标签震荡：产出震荡标记 + 震荡节点，迭代在上限内终止（不死循环）。"""

    result = label_propagation(
        _osc_graph(),
        criterion=WEIGHT_COOCURRENCE,
        threshold=0,
        max_iter=20,
        convergence_rate=0.0,  # 永不因变化率收敛，逼出震荡/上限分支
        oscillation_window=2,
        initial_labels=dict(_OSC_INIT),
    )
    assert result.oscillated is True, "应检出震荡标记"
    assert "N0" in result.oscillation_nodes, "震荡节点应被记录"
    assert result.oscillation_count >= 1
    assert result.iterations <= 20, "迭代在上限内终止，不死循环"
    assert result.change_rates, "应留逐轮变化率痕迹"
    # 震荡时未收敛
    assert result.converged is False


def test_oscillation_is_deterministic():
    """震荡实例两次运行结果全等（确定性）。"""

    first = label_propagation(
        _osc_graph(), criterion=WEIGHT_COOCURRENCE, threshold=0, max_iter=20,
        convergence_rate=0.0, oscillation_window=2, initial_labels=dict(_OSC_INIT),
    )
    second = label_propagation(
        _osc_graph(), criterion=WEIGHT_COOCURRENCE, threshold=0, max_iter=20,
        convergence_rate=0.0, oscillation_window=2, initial_labels=dict(_OSC_INIT),
    )
    assert first.oscillated == second.oscillated
    assert first.oscillation_nodes == second.oscillation_nodes
    assert first.iterations == second.iterations
    assert first.change_rates == second.change_rates


def test_max_iter_cap_terminates():
    """convergence_rate=0 且无震荡 → 在 max_iter 上限内终止（兜底）。"""

    graph = _complete_graph(["R1", "R2", "R3"])
    result = label_propagation(
        graph, criterion=WEIGHT_COOCURRENCE, max_iter=5, convergence_rate=0.0, oscillation_window=100
    )
    assert result.iterations <= 5, "max_iter 兜底生效"
    assert result.oscillation_nodes == ()


def test_clusters_never_empty_and_deterministic():
    """簇非空（不产生空桶）+ 同输入两次运行确定性全等。"""

    graph = _complete_graph(["R1", "R2", "R3", "R4"])
    graph.add_event("E9", ["R9"])  # 孤立
    first = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    second = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    assert all(cluster.factors for cluster in first.clusters), "不得产生空簇"
    assert all(cluster.event_ids or cluster.factors for cluster in first.clusters)
    assert first.labels == second.labels
    assert first.iterations == second.iterations
    assert [c.factors for c in first.clusters] == [c.factors for c in second.clusters]


def test_lp_result_consumes_graph_events():
    """簇结构带事件并集与重叠度（Task 27 对齐的原料）。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E1", ["R1", "R2"])
    graph.add_event("E2", ["R1", "R2"])
    graph.add_event("E3", ["R3"])
    result = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    total_events = set()
    for cluster in result.clusters:
        total_events.update(cluster.event_ids)
        assert cluster.event_overlap, "簇应带逐事件重叠度"
    assert {"E1", "E2", "E3"} <= total_events
