# -*- coding: utf-8 -*-
"""400 条规模输入的因素共现图建图报告（Task 7 验收 · 只测鲁棒性与耗时）。

纪律：本报告的数字**只用于鲁棒性与耗时**，不参与任何准确率声明
（spec.md 第 6 节数据集隔离）。事件因素集由固定种子的合成分布生成
（模拟季度批次的因素共现结构），不依赖网络与模型。

用法：python scripts/cluster_scale_report.py [--events 400] [--seed 20260901]
产物：reports/cluster-graph-scale.json
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.clustering import (  # noqa: E402
    WEIGHT_JACCARD,
    build_factor_graph,
)
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction  # noqa: E402

REPORT_PATH = PROJECT_DIR / "reports" / "cluster-graph-scale.json"

#: 合成因素分布：模拟季度批次里「哪些因素经常一起出现」。
#: 键＝因素族组合，值＝权重（相对频率）。
FACTOR_COMBOS: list[tuple[tuple[str, ...], int]] = [
    (("R3",), 14),
    (("R4",), 12),
    (("R1",), 10),
    (("R6",), 10),
    (("R7",), 9),
    (("R2",), 6),
    (("R9",), 6),
    (("R3", "R4"), 8),
    (("R1", "R6"), 5),
    (("R6", "R7"), 4),
    (("R2", "R3"), 4),
    (("R4", "R6"), 3),
    (("R7", "R9"), 3),
    (("R1", "R3"), 2),
    (("R3", "R9"), 2),
]


def _synthetic_extractions(count: int, seed: int) -> list[EventExtraction]:
    """按固定种子生成 count 条 asserted 事件抽取结果。"""

    rng = random.Random(seed)
    weight_list = [weight for _, weight in FACTOR_COMBOS]
    extractions: list[EventExtraction] = []
    for index in range(count):
        factors = rng.choices(FACTOR_COMBOS, weights=weight_list, k=1)[0][0]
        rule_ids = tuple(sorted(set(factors)))
        extractions.append(
            EventExtraction(
                incident_no=f"<SCALE-{index:04d}>",
                batch_ref="scale-report",
                source_file="synthetic",
                source_line=index + 2,
                narrative="",  # 建图只消费 factors，不读经过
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
                signal="asserted",
            )
        )
    return extractions


def main() -> int:
    parser = argparse.ArgumentParser(description="因素共现图规模报告")
    parser.add_argument("--events", type=int, default=400, help="事件条数（默认 400）")
    parser.add_argument("--seed", type=int, default=20260901, help="随机种子（默认 20260901）")
    args = parser.parse_args()

    extractions = _synthetic_extractions(args.events, args.seed)
    started = time.perf_counter()
    graph = build_factor_graph(extractions)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    stats = graph.stats()
    jaccard_edges = graph.edges(WEIGHT_JACCARD)
    top5 = [
        {
            "factors": [edge.factor_a, edge.factor_b],
            "cooccurrence": edge.cooccurrence,
            "jaccard": round(edge.jaccard, 4),
        }
        for edge in jaccard_edges[:5]
    ]
    threshold_03 = len(graph.edges_at_least(WEIGHT_JACCARD, 0.3))

    report = {
        "purpose": "鲁棒性与耗时（不参与准确率声明）",
        "events": args.events,
        "seed": args.seed,
        "build_ms": round(elapsed_ms, 2),
        "stats": stats,
        "edges_at_jaccard_0.3": threshold_03,
        "top5_edges_by_jaccard": top5,
        "isolated_nodes": list(graph.isolated_nodes()),
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{args.events} 条事件建图耗时 {elapsed_ms:.1f} ms：{json.dumps(stats, ensure_ascii=False)}")
    print(f"Jaccard≥0.3 的边：{threshold_03} 条；报告：{REPORT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
