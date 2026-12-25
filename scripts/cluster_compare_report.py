# -*- coding: utf-8 -*-
"""核心↔退化档行为对照报告（Task 26 · 核心差异化 M3）。

在同一批真实形态输入（三簇强共现 + 跨簇弱桥，模拟季度批次里因素跨模式
共现）上，核心分区（标签传播 + 模块度改进）与退化档基线（因素重合度聚合）
各跑五项指标，产出可复现对比报告 reports/cluster-compare.json。

判读纪律（Task 8/26）：核心须在同簇相似度与未归属事件数上优于退化档，
否则告警并记录；**若退化档表现更好，报告如实记录，不为衬托核心而压低
对照**。五项指标全列（含跨簇相似度与层级单调性——核心分区的分离度优势
在此体现），不做算法复刻，只守行为契约。

用法：python scripts/cluster_compare_report.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.cluster_eval import compare, comparison_report_dict  # noqa: E402
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction  # noqa: E402

REPORT_PATH = PROJECT_DIR / "reports" / "cluster-compare.json"

#: 真实形态因素组合：三簇强共现 + 跨簇弱桥（R3-R4 / R6-R7 / R3-R7 易混）。
COMBOS = [
    ("R1", "R2", "R3"),
    ("R4", "R5", "R6"),
    ("R7", "R8", "R9"),
    ("R2", "R3"),
    ("R4", "R6"),
    ("R3", "R4"),  # 弱桥
    ("R6", "R7"),  # 弱桥
    ("R3", "R7"),  # 易混对桥
]


def _extraction(no: str, rules) -> EventExtraction:
    return EventExtraction(
        incident_no=no,
        batch_ref="cluster-compare-report",
        source_file="synthetic",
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


def _synthetic(count: int, seed: int) -> list[EventExtraction]:
    rng = random.Random(seed)
    return [_extraction(f"E{i:04d}", rng.choice(COMBOS)) for i in range(count)]


def main() -> int:
    extractions = _synthetic(320, seed=20260901)
    result = compare(extractions, batch_ref="2026Q1-synthetic-320", seed=20260901)
    payload = comparison_report_dict(result)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"核心↔退化档行为对照报告 → {REPORT_PATH}")
    print(f"  批次 {payload['batch_ref']} · seed {payload['seed']} · 口径 {payload['criterion']}")
    print(f"  核心 (core):     {payload['core']}")
    print(f"  退化档 (baseline): {payload['baseline']}")
    print(f"  核心是否优于退化档（同簇相似度 + 未归属事件数判读）：{payload['core_wins']}")
    for warning in payload["warnings"]:
        print(f"  [警告·如实记录] {warning}")
    print(f"  判读：{payload['interpretation']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
