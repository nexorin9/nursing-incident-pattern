# -*- coding: utf-8 -*-
"""边权阈值敏感性报告（Task 24 · 核心差异化 M3）。

在真实形态因素图（三簇强共现 + 弱桥）上跑阈值扫描（≥5 档），产出
「阈值 → 簇数 / 同簇平均相似度 / 跨簇平均相似度 / 未归属事件数」四项
指标矩阵 + 推荐阈值区间，落 reports/cluster-threshold-sensitivity.json。

纪律：只测切分依据与鲁棒性（「这个切分凭什么这么切」），不参与准确率
声明；与 tests/gold/ 物理分开。

用法：python scripts/cluster_threshold_report.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.cluster_threshold import (  # noqa: E402
    DEFAULT_SCAN_THRESHOLDS,
    WEIGHT_JACCARD,
    sensitivity_report,
)
from nursing_incident_pattern.clustering import FactorCooccurrenceGraph  # noqa: E402

REPORT_PATH = PROJECT_DIR / "reports" / "cluster-threshold-sensitivity.json"


def _realistic_graph() -> FactorCooccurrenceGraph:
    """三簇强共现（R1-R3 / R4-R6 / R7-R9）+ 弱桥（R3-R4 / R6-R7）。"""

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


def main() -> int:
    graph = _realistic_graph()
    report = sensitivity_report(graph, criterion=WEIGHT_JACCARD, thresholds=DEFAULT_SCAN_THRESHOLDS)
    report["graph"] = "三簇强共现 + 弱桥（合成真实形态）"
    report["seed"] = "deterministic（无随机源）"

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"阈值敏感性报告：{len(report['matrix']['thresholds'])} 档 → {REPORT_PATH}")
    print(f"  簇数（粗→细）：{report['matrix']['cluster_count']}")
    print(f"  同簇相似度：{report['matrix']['avg_intra_similarity']}")
    print(f"  跨簇相似度：{report['matrix']['avg_inter_similarity']}")
    print(f"  未归属事件：{report['matrix']['unassigned_event_count']}")
    print(f"  推荐区间：{report['recommended_interval']}（拐点 {report['inflection']}）")
    print(f"  {report['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
