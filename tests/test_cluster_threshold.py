"""边权阈值敏感性分析验收（Task 24 · 核心差异化 M3）。

覆盖：阈值扫描 ≥5 档、四项指标齐备、扫描可复现、推荐区间落在扫描档位
内、极端阈值不崩、行为契约（推荐区间同簇相似度 > 跨簇相似度）、报告
矩阵结构。只测切分依据与鲁棒性，不参与准确率声明。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.cluster_threshold import (
    DEFAULT_PLATEAU_RATIO,
    DEFAULT_SCAN_THRESHOLDS,
    ScanPoint,
    find_stable_region,
    sensitivity_report,
    threshold_scan,
)
from nursing_incident_pattern.clustering import WEIGHT_COOCURRENCE, WEIGHT_JACCARD, FactorCooccurrenceGraph


def _realistic_graph() -> FactorCooccurrenceGraph:
    graph = FactorCooccurrenceGraph()
    for i in range(6):
        graph.add_event(f"A{i}", ["R1", "R2", "R3"])
    for i in range(5):
        graph.add_event(f"B{i}", ["R4", "R5", "R6"])
    for i in range(4):
        graph.add_event(f"C{i}", ["R7", "R8", "R9"])
    graph.add_event("X1", ["R3", "R4"])
    graph.add_event("X2", ["R6", "R7"])
    return graph


# -- 扫描档位与四项指标 ------------------------------------------------------


def test_default_scan_has_at_least_five_thresholds():
    assert len(DEFAULT_SCAN_THRESHOLDS) >= 5, "默认扫描须 ≥5 档"


def test_scan_produces_four_metrics_per_point():
    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    assert len(scan) == len(DEFAULT_SCAN_THRESHOLDS)
    for point in scan:
        assert isinstance(point, ScanPoint)
        assert point.cluster_count >= 1
        assert point.avg_intra_similarity >= 0.0
        assert point.avg_inter_similarity >= 0.0
        assert point.unassigned_event_count >= 0
        assert point.partition, "每档须有分区"


def test_extreme_threshold_fragments_graph():
    """极端高阈值（过滤全部边）→ 碎成单点簇 + 全部事件未归属 + 相似度归零。"""

    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 999.0))
    extreme = scan[-1]
    assert extreme.cluster_count == len(graph.nodes), "极端高阈值应碎成单点簇"
    assert extreme.unassigned_event_count == len(graph.event_ids), "全部事件失归属"
    assert extreme.avg_intra_similarity == 0.0, "无边可统计 → 同簇相似度 0（不除零）"
    assert extreme.avg_inter_similarity == 0.0
    # 低阈值档有边 → 同簇相似度 > 0
    assert scan[0].avg_intra_similarity > 0.0


# -- 扫描可复现 --------------------------------------------------------------


def test_scan_is_deterministic():
    graph = _realistic_graph()
    first = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    second = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    assert len(first) == len(second)
    for p1, p2 in zip(first, second):
        assert p1.threshold == p2.threshold
        assert p1.cluster_count == p2.cluster_count
        assert p1.avg_intra_similarity == pytest.approx(p2.avg_intra_similarity)
        assert p1.avg_inter_similarity == pytest.approx(p2.avg_inter_similarity)
        assert p1.unassigned_event_count == p2.unassigned_event_count
        assert p1.partition == p2.partition


def test_scan_cooccurrence_criterion():
    """cooccurrence 口径同样可扫描（权重是整数共现次数）。"""

    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_COOCURRENCE, thresholds=(0, 1, 2, 3, 5))
    assert len(scan) == 5
    assert all(point.cluster_count >= 1 for point in scan)


# -- 极端阈值不崩 ------------------------------------------------------------


@pytest.mark.parametrize(
    "extreme",
    [
        (0.0,),
        (999.0,),
        (0.0, 999.0),
        (-1.0, 0.0, 1.0, 999.0),  # 负阈值（不过滤任何边）+ 极端高
    ],
)
def test_extreme_thresholds_do_not_crash(extreme):
    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=extreme)
    assert len(scan) == len(extreme)
    for point in scan:
        assert point.cluster_count >= 1
        assert point.avg_intra_similarity >= 0.0
        # 未归属事件数不超过总事件数
        assert point.unassigned_event_count <= len(graph.event_ids)


def test_empty_graph_scan():
    """空图扫描不崩（无节点无边）。"""

    graph = FactorCooccurrenceGraph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.5))
    assert len(scan) == 2
    assert all(point.cluster_count == 0 for point in scan)


# -- 稳定性判定与推荐区间 ----------------------------------------------------


def test_recommended_interval_within_scan_thresholds():
    """推荐区间的端点必须是扫描档位中的实际值（落在档位内）。"""

    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    region = find_stable_region(scan)
    assert region.recommended_interval is not None, "真实形态图应给出推荐区间"
    lo, hi = region.recommended_interval
    threshold_set = {point.threshold for point in scan}
    assert lo in threshold_set and hi in threshold_set, "推荐区间端点须落在扫描档位内"
    assert lo <= hi
    # 拐点与平台档一致
    assert region.inflection == min(region.plateau_thresholds)
    assert region.plateau_thresholds


def test_stable_region_behavior_contract():
    """推荐区间内：同簇相似度 > 跨簇相似度（行为契约正向）。"""

    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    region = find_stable_region(scan)
    lo, hi = region.recommended_interval
    in_region = [point for point in scan if lo <= point.threshold <= hi]
    assert in_region, "推荐区间内须有扫描档"
    for point in in_region:
        assert point.avg_intra_similarity >= point.avg_inter_similarity, (
            f"阈值 {point.threshold}：同簇相似度应 ≥ 跨簇相似度"
        )


def test_find_stable_region_empty_scan():
    region = find_stable_region([])
    assert region.recommended_interval is None
    assert "空" in region.reason


def test_find_stable_region_all_zero_intra():
    """所有档同簇相似度为 0（图过稀）→ 无推荐区间 + 理由。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E0", ["R1"])  # 单因素事件，无边
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=(0.0, 0.5))
    region = find_stable_region(scan)
    assert region.recommended_interval is None
    assert "0" in region.reason or "稀" in region.reason


def test_plateau_ratio_affects_region():
    """平台比例越高，平台档越严（推荐区间越窄或为空）。"""

    graph = _realistic_graph()
    scan = threshold_scan(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    loose = find_stable_region(scan, plateau_ratio=0.5)
    strict = find_stable_region(scan, plateau_ratio=0.99)
    loose_count = len(loose.plateau_thresholds)
    strict_count = len(strict.plateau_thresholds)
    assert strict_count <= loose_count, "更严比例平台档不应更多"


# -- 报告矩阵结构 ------------------------------------------------------------


def test_sensitivity_report_matrix_structure():
    graph = _realistic_graph()
    report = sensitivity_report(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    matrix = report["matrix"]
    # 四项指标 × 阈值档位矩阵
    for key in ("cluster_count", "avg_intra_similarity", "avg_inter_similarity", "unassigned_event_count"):
        assert key in matrix, f"矩阵缺指标 {key}"
        assert len(matrix[key]) == len(DEFAULT_SCAN_THRESHOLDS)
    assert matrix["thresholds"] == list(DEFAULT_SCAN_THRESHOLDS)
    # 推荐区间 + 拐点 + 平台档 + 理由 + 纪律声明
    assert report["recommended_interval"] is not None
    assert report["inflection"] is not None
    assert report["plateau_thresholds"]
    assert report["reason"]
    assert "不参与" in report["discipline"] and "准确率" in report["discipline"]
    assert report["node_count"] == len(graph.nodes)
    assert report["event_count"] == len(graph.event_ids)


def test_report_recommended_interval_in_matrix_thresholds():
    graph = _realistic_graph()
    report = sensitivity_report(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    interval = report["recommended_interval"]
    assert interval[0] in report["matrix"]["thresholds"]
    assert interval[1] in report["matrix"]["thresholds"]
