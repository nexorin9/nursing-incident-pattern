"""模块度改进验收（Task 22 · 核心差异化 M3）。

覆盖：Q 计算（加权图 + 自环口径）、ΔQ 增量公式与贪心单点移动（只接受
ΔQ>0）、Q 单调不降、空簇防护（结果无空簇）、每轮 Q 值与移动留痕可复现、
全同质图从单点收敛到一簇、孤立节点不迁移、标签传播初值上改进、自环边界。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.clustering import (
    WEIGHT_COOCURRENCE,
    ModularityOptimizer,
    FactorCooccurrenceGraph,
    label_propagation,
    partition_from_lp,
    weights_from_graph,
)


def _weights_from_edges(edges: list[tuple[str, str, float]], self_loops: dict[str, float] | None = None) -> dict[str, dict[str, float]]:
    """手工权重矩阵（测试自环与自定义权重用）。"""

    nodes: set[str] = set()
    for a, b, _ in edges:
        nodes.add(a)
        nodes.add(b)
    for node in (self_loops or {}):
        nodes.add(node)
    w = {node: {} for node in nodes}
    for a, b, weight in edges:
        w[a][b] = w[a].get(b, 0.0) + weight
        w[b][a] = w[b].get(a, 0.0) + weight
    for node, weight in (self_loops or {}).items():
        w[node][node] = weight
    return w


# -- Q 计算与 ΔQ 公式 --------------------------------------------------------


def test_modularity_two_node_edge():
    """两节点一边：单点分区 Q=-0.5，合并 Q=0（公式核对）。"""

    opt = ModularityOptimizer(_weights_from_edges([("A", "B", 1.0)]))
    q_singletons = opt.modularity({"A": "A", "B": "B"})
    q_merged = opt.modularity({"A": "AB", "B": "AB"})
    assert q_singletons == pytest.approx(-0.5)
    assert q_merged == pytest.approx(0.0)
    # ΔQ 移 A 入 B 簇 = 0.5
    assert opt.delta_q("A", "B", {"A": "A", "B": "B"}) == pytest.approx(0.5)


def test_modularity_self_loop_counted_once_in_degree():
    """自环计入节点度一次（k_i 含 W_ii），Q 计算不崩。"""

    w = _weights_from_edges([("A", "B", 1.0)], self_loops={"A": 2.0})
    opt = ModularityOptimizer(w)
    assert opt.k["A"] == pytest.approx(3.0)  # W_AB=1 + W_AA=2
    assert opt.k["B"] == pytest.approx(1.0)
    q = opt.modularity({"A": "AB", "B": "AB"})
    assert isinstance(q, float)


def test_delta_q_zero_for_same_cluster():
    opt = ModularityOptimizer(_weights_from_edges([("A", "B", 1.0)]))
    assert opt.delta_q("A", "A", {"A": "A", "B": "B"}) == 0.0


# -- 贪心改进：只接受 ΔQ>0 + Q 单调不降 ------------------------------------


def test_improve_only_accepts_positive_delta_q():
    """每条被接受的移动 ΔQ 必须 > 0（不接受无改进/负改进移动）。"""

    # A-B-C 链 + A-C 边：从单点出发，贪心应合并出正 ΔQ 的簇
    w = _weights_from_edges([("A", "B", 1.0), ("B", "C", 1.0), ("A", "C", 1.0)])
    opt = ModularityOptimizer(w)
    result = opt.improve({"A": "A", "B": "B", "C": "C"})
    for round_moves in result.moves:
        for (_node, _from, _to, delta_q) in round_moves:
            assert delta_q > 0, f"接受了非正 ΔQ 的移动：{delta_q}"


def test_q_monotonic_nondecreasing():
    """每轮 Q 值单调不降（贪心只接受正改进）。"""

    w = _weights_from_edges(
        [("A", "B", 2.0), ("B", "C", 2.0), ("C", "D", 1.0), ("A", "D", 1.0), ("B", "D", 1.0)]
    )
    opt = ModularityOptimizer(w)
    result = opt.improve({"A": "A", "B": "B", "C": "C", "D": "D"})
    q_values = result.q_values
    for previous, current in zip(q_values, q_values[1:]):
        assert current >= previous - 1e-9, f"Q 下降：{previous} → {current}"
    # 至少比初始有改进（图有结构）
    assert q_values[-1] >= q_values[0]


def test_improve_merges_fully_homogeneous_to_one_cluster():
    """全同质图（K5）从单点出发：模块度把它合并成一簇（Q 从 -1/5 升到 0）。"""

    nodes = ["R1", "R2", "R3", "R4", "R5"]
    edges = [(a, b, 1.0) for i, a in enumerate(nodes) for b in nodes[i + 1 :]]
    opt = ModularityOptimizer(_weights_from_edges(edges))
    initial_q = opt.modularity({node: node for node in nodes})
    result = opt.improve({node: node for node in nodes})
    final_q = result.q_values[-1]
    assert final_q > initial_q, "全同质图应从单点合并提 Q"
    assert final_q == pytest.approx(0.0)
    # 所有节点进同一簇
    assert len(set(result.partition.values())) == 1


def test_isolated_nodes_do_not_move():
    """孤立节点（无边）无候选簇 → 不迁移、保持单点。"""

    w = _weights_from_edges([("A", "B", 1.0)])
    w["ISO"] = {}
    opt = ModularityOptimizer(w, nodes=["A", "B", "ISO"])
    result = opt.improve({"A": "A", "B": "B", "ISO": "ISO"})
    assert result.partition["ISO"] == "ISO", "孤立节点不迁移"


# -- 空簇防护 ----------------------------------------------------------------


def test_no_empty_clusters_after_improve():
    """改进后结果无空簇：每个簇 id 至少映射一个节点，节点不丢。"""

    w = _weights_from_edges([("A", "B", 1.0), ("B", "C", 1.0), ("D", "E", 2.0)])
    opt = ModularityOptimizer(w)
    result = opt.improve({"A": "A", "B": "B", "C": "C", "D": "D", "E": "E"})
    # 从分区构建簇：每个簇成员数 ≥ 1
    clusters: dict[str, list[str]] = {}
    for node, cluster_id in result.partition.items():
        clusters.setdefault(cluster_id, []).append(node)
    for cluster_id, members in clusters.items():
        assert len(members) >= 1, f"簇 {cluster_id} 为空"
    # 节点总数守恒（不丢节点）
    assert sum(len(m) for m in clusters.values()) == 5


def test_sole_member_move_dissolves_not_empties():
    """单成员簇被迁出：该簇 id 从分区消失（溶解），不留下空簇。"""

    w = _weights_from_edges([("A", "B", 1.0), ("B", "C", 1.0)])
    opt = ModularityOptimizer(w)
    # 初始 A、C 各为单点且与 B 相连；B 单独一簇
    result = opt.improve({"A": "A", "B": "B", "C": "C"})
    # 结果分区里不存在映射到零节点的簇
    referenced = set(result.partition.values())
    clusters: dict[str, int] = {c: 0 for c in referenced}
    for node, cluster_id in result.partition.items():
        clusters[cluster_id] += 1
    assert all(count >= 1 for count in clusters.values()), "不得有空簇"


# -- 每轮留痕与可复现 --------------------------------------------------------


def test_q_values_and_moves_logged_per_round():
    w = _weights_from_edges([("A", "B", 1.0), ("B", "C", 1.0), ("A", "C", 1.0)])
    opt = ModularityOptimizer(w)
    result = opt.improve({"A": "A", "B": "B", "C": "C"})
    # q_values 长度 = 轮数 + 1（含初始 Q）
    assert len(result.q_values) == result.rounds + 1
    # moves 每轮一条记录
    assert len(result.moves) == result.rounds
    # 初始 Q 在 q_values[0]
    assert result.q_values[0] == pytest.approx(opt.modularity({"A": "A", "B": "B", "C": "C"}))


def test_improve_is_deterministic():
    w = _weights_from_edges([("A", "B", 2.0), ("B", "C", 1.0), ("C", "D", 1.0), ("A", "D", 1.0)])
    opt = ModularityOptimizer(w)
    first = opt.improve({"A": "A", "B": "B", "C": "C", "D": "D"})
    second = opt.improve({"A": "A", "B": "B", "C": "C", "D": "D"})
    assert first.partition == second.partition
    assert first.q_values == second.q_values
    assert first.moves == second.moves


# -- 标签传播初值上改进（Task 22 主路径）------------------------------------


def test_improve_on_lp_partition():
    """在标签传播初值上做模块度改进：Q 不低于 LP 初值，分区有效。"""

    graph = FactorCooccurrenceGraph()
    # R1-R2-R3 强共现，R4-R5 强共现，两组弱连接
    for i in range(5):
        graph.add_event(f"E{i}", ["R1", "R2", "R3"])
    for i in range(3):
        graph.add_event(f"F{i}", ["R4", "R5"])
    graph.add_event("G0", ["R3", "R4"])  # 弱桥

    lp = label_propagation(graph, criterion=WEIGHT_COOCURRENCE, max_iter=50)
    lp_partition = partition_from_lp(lp)
    weights = weights_from_graph(graph, criterion=WEIGHT_COOCURRENCE, threshold=0.0)
    opt = ModularityOptimizer(weights)

    lp_q = opt.modularity(lp_partition)
    result = opt.improve(lp_partition)
    # 用全精度 Q 比对（q_values 留痕是 6 位小数，比较不依赖留痕精度）
    final_q = opt.modularity(result.partition)
    assert final_q >= lp_q - 1e-9, "模块度改进后 Q 不低于 LP 初值"
    # 分区覆盖所有节点
    assert set(result.partition) == set(graph.nodes)
    # 无空簇
    clusters: dict[str, int] = {}
    for cluster_id in result.partition.values():
        clusters[cluster_id] = clusters.get(cluster_id, 0) + 1
    assert all(count >= 1 for count in clusters.values())


def test_improve_no_worse_than_initial_partition():
    """改进不会让 Q 变差（即使初始分区已较优）。"""

    graph = FactorCooccurrenceGraph()
    for i in range(4):
        graph.add_event(f"E{i}", ["R1", "R2"])
    weights = weights_from_graph(graph, criterion=WEIGHT_COOCURRENCE)
    opt = ModularityOptimizer(weights)
    initial = {"R1": "X", "R2": "X"}  # 已在一簇
    initial_q = opt.modularity(initial)
    result = opt.improve(initial)
    assert opt.modularity(result.partition) >= initial_q - 1e-9
