"""多层级构建 + 层级单调性校验验收（Task 23 · 核心差异化 M3）。

覆盖：阈值序列逐级收紧构建（粗 → 细）、层数上限、可复现、有效层划分
节点集、单调性校验（细层簇 ⊆ 粗层簇；跨越即拒绝该层并留痕）、层间簇数
约束诊断（有效细化下簇数单调不减）、单层级单次调用。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.clustering import (
    DEFAULT_THRESHOLD_SEQUENCE,
    MAX_HIERARCHY_LEVELS,
    WEIGHT_COOCURRENCE,
    WEIGHT_JACCARD,
    FactorCluster,
    FactorCooccurrenceGraph,
    HierarchyLevel,
    build_hierarchy,
    verify_hierarchy,
)


def _realistic_graph() -> FactorCooccurrenceGraph:
    """三簇强共现 + 弱桥的因素图（Jaccard 阈值收紧时逐级细化）。"""

    graph = FactorCooccurrenceGraph()
    for i in range(6):
        graph.add_event(f"A{i}", ["R1", "R2", "R3"])
    for i in range(5):
        graph.add_event(f"B{i}", ["R4", "R5", "R6"])
    for i in range(4):
        graph.add_event(f"C{i}", ["R7", "R8", "R9"])
    graph.add_event("X1", ["R3", "R4"])  # 弱桥
    graph.add_event("X2", ["R6", "R7"])
    return graph


def _level(threshold: float, partition: dict[str, str], criterion: str = WEIGHT_JACCARD) -> HierarchyLevel:
    """手工构造一个层级（测试单调性校验用）。"""

    groups: dict[str, list[str]] = {}
    for node in sorted(partition):
        groups.setdefault(partition[node], []).append(node)
    clusters = tuple(
        FactorCluster(cluster_id=cid, factors=tuple(members), event_ids=(), event_overlap={})
        for cid, members in sorted(groups.items())
    )
    return HierarchyLevel(threshold=threshold, criterion=criterion, clusters=clusters, partition=dict(partition))


# -- 构建：层数上限与可复现 --------------------------------------------------


def test_build_hierarchy_level_cap():
    """阈值序列超过 max_levels 时截断到上限（粗到细共 ≤4 层）。"""

    graph = _realistic_graph()
    result = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.3, 0.6, 0.9, 1.2, 1.5))
    assert len(result.valid_levels) + len(result.rejected_levels) <= MAX_HIERARCHY_LEVELS
    assert len(result.threshold_sequence) <= MAX_HIERARCHY_LEVELS
    assert result.threshold_sequence == (0.0, 0.3, 0.6, 0.9, 1.2, 1.5)[:MAX_HIERARCHY_LEVELS]


def test_build_hierarchy_default_sequence():
    graph = _realistic_graph()
    result = build_hierarchy(graph)
    assert result.threshold_sequence == DEFAULT_THRESHOLD_SEQUENCE[:MAX_HIERARCHY_LEVELS]
    assert result.criterion == WEIGHT_JACCARD


def test_build_hierarchy_reproducible():
    """同输入两次构建结果一致（阈值序列 + 各层簇数 + 有效/被拒划分）。"""

    graph = _realistic_graph()
    first = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.5, 1.0, 2.0))
    second = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.5, 1.0, 2.0))
    assert first.threshold_sequence == second.threshold_sequence
    assert first.cluster_counts == second.cluster_counts
    assert len(first.valid_levels) == len(second.valid_levels)
    assert len(first.rejected_levels) == len(second.rejected_levels)
    assert [c.factors for c in first.valid_levels[-1].clusters] == [c.factors for c in second.valid_levels[-1].clusters]


def test_build_hierarchy_coarse_to_fine_refinement():
    """Jaccard 阈值收紧：簇数粗 → 细单调不减（有效细化），且全层有效。"""

    graph = _realistic_graph()
    result = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.5, 1.0, 2.0))
    assert not result.rejected_levels, "嵌套图不应有被拒层"
    counts = result.cluster_counts
    assert list(counts) == sorted(counts), f"簇数应单调不减（粗→细）：{counts}"
    assert counts[-1] > counts[0], "细层应比粗层更细（簇更多）"


def test_valid_levels_partition_nodes():
    """每个有效层的簇划分全部节点（每节点恰属一簇，不丢不重）。"""

    graph = _realistic_graph()
    result = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 1.0, 2.0))
    all_nodes = set(graph.nodes)
    for level in result.valid_levels:
        seen: set[str] = set()
        for cluster in level.clusters:
            assert not (seen & set(cluster.factors)), "节点不得属两簇"
            seen.update(cluster.factors)
        assert seen == all_nodes, "有效层须划分全部节点"


# -- 单调性校验：拒绝跨越层 --------------------------------------------------


def test_verify_rejects_crossing_level():
    """细层簇跨越粗层簇（非子集）→ 拒绝该层 + 记录违反样本。"""

    coarse = _level(0.0, {"R1": "C1", "R2": "C1", "R3": "C2", "R4": "C2"})
    # 细层 D1={R1,R3} 跨越 C1 与 C2；D2={R2,R4} 同样跨越
    fine = _level(1.0, {"R1": "D1", "R3": "D1", "R2": "D2", "R4": "D2"})
    valid, rejected, violations = verify_hierarchy([coarse, fine])
    assert valid == [coarse], "粗层有效，细层被拒"
    assert len(rejected) == 1
    assert len(violations) == 2, "两个细层簇都跨越 → 两条违反"
    for violation in violations:
        assert set(violation.spanning_coarse_clusters) == {"C1", "C2"}
        assert violation.fine_threshold == 1.0
        assert violation.coarse_threshold == 0.0
        assert violation.detail


def test_verify_rejected_level_not_in_valid():
    """被拒层不进有效层序列（不照常输出），但留痕在 rejected_levels。"""

    coarse = _level(0.0, {"R1": "C1", "R2": "C1", "R3": "C2", "R4": "C2"})
    fine = _level(1.0, {"R1": "D1", "R3": "D1", "R2": "D2", "R4": "D2"})
    valid, rejected, _ = verify_hierarchy([coarse, fine])
    assert fine not in valid
    assert rejected[0].level is fine
    assert rejected[0].violations


def test_verify_accepts_nested_levels():
    """细层簇都是粗层簇子集（细化）→ 全层有效。"""

    coarse = _level(0.0, {"R1": "C1", "R2": "C1", "R3": "C1", "R4": "C2", "R5": "C2"})
    # 细层把 C1 拆成 {R1,R2} 与 {R3}，C2 保持 {R4,R5}——都是子集
    fine = _level(1.0, {"R1": "D1", "R2": "D1", "R3": "D2", "R4": "D3", "R5": "D3"})
    valid, rejected, violations = verify_hierarchy([coarse, fine])
    assert len(valid) == 2
    assert rejected == []
    assert violations == []


def test_verify_single_level_always_valid():
    """只有一个层（最粗）时无更早层可比 → 直接有效。"""

    only = _level(0.0, {"R1": "C1", "R2": "C1"})
    valid, rejected, violations = verify_hierarchy([only])
    assert valid == [only]
    assert rejected == [] and violations == []


def test_verify_rejected_level_still_chains_to_last_valid():
    """某细层被拒后，后续层以最近有效粗层为基准继续校验。"""

    coarse = _level(0.0, {"R1": "C1", "R2": "C1", "R3": "C2", "R4": "C2"})
    crossing = _level(1.0, {"R1": "D1", "R3": "D1", "R2": "D2", "R4": "D2"})  # 跨越 → 被拒
    nested = _level(2.0, {"R1": "E1", "R2": "E1", "R3": "E2", "R4": "E2"})  # 相对 coarse 嵌套
    valid, rejected, violations = verify_hierarchy([coarse, crossing, nested])
    assert valid == [coarse, nested], "crossing 被拒，nested 以 coarse 为基准有效"
    assert len(rejected) == 1 and rejected[0].level is crossing
    assert violations


def test_count_constraint_diagnostic():
    """层间簇数约束：有效细化下 cluster_counts 单调不减（诊断可核对）。"""

    graph = _realistic_graph()
    result = build_hierarchy(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 1.0, 2.0))
    counts = result.cluster_counts
    assert list(counts) == sorted(counts), f"有效层簇数应单调不减：{counts}"
    # 无跨层合并：细层簇都是粗层簇子集（由 verify 保证），簇数不减即不合并
    assert counts[-1] >= counts[0]
