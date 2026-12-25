# -*- coding: utf-8 -*-
"""簇稳定性报告（Task 25 · 核心差异化 M3）。

在真实形态因素图（三簇强共现 + 弱桥）上跑三类扰动（顺序打乱 / 10% 抽样
剔除 / 同义替换）× 漂移度量 + 稳定性判定，落 reports/cluster-stability.json。

纪律：只测鲁棒性与切分可信度，不参与准确率声明；不稳定切分阻断自动命名
（信号供 Task 9/29 命名与 Task 47 窗口消费）。

用法：python scripts/cluster_stability_report.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.cluster_stability import (  # noqa: E402
    run_stability_analysis,
    stability_report_dict,
)
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction  # noqa: E402

REPORT_PATH = PROJECT_DIR / "reports" / "cluster-stability.json"

#: 合成抽取的因素组合（三簇强共现 + 弱桥，与阈值/层级报告同图）。
COMBOS = [
    ("R1", "R2", "R3"),
    ("R4", "R5", "R6"),
    ("R7", "R8", "R9"),
    ("R2", "R3"),
    ("R4", "R6"),
    ("R3", "R7"),
]


def _extraction(no: str, rules: tuple[str, ...]) -> EventExtraction:
    return EventExtraction(
        incident_no=no,
        batch_ref="stability-report",
        source_file="synthetic",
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
            for rule_id in rules
        ),
        signal="asserted",
    )


def _synthetic_extractions(count: int, seed: int) -> list[EventExtraction]:
    rng = random.Random(seed)
    return [_extraction(f"E{i:04d}", rng.choice(COMBOS)) for i in range(count)]


def main() -> int:
    extractions = _synthetic_extractions(400, seed=20260901)
    report = run_stability_analysis(extractions, drift_threshold=0.7, seed=20260901)
    payload = stability_report_dict(report)
    payload["graph"] = "三簇强共现 + 弱桥（合成真实形态，400 事件）"
    payload["seed"] = 20260901

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"簇稳定性报告：{len(payload['perturbations'])} 类扰动 → {REPORT_PATH}")
    print(f"  总体稳定：{payload['overall_stable']}（阈值 {payload['drift_threshold']}）")
    for p in payload["perturbations"]:
        print(f"  {p['name']}: 一致性={p['consistency']} 可比对={p['comparable_pairs']} "
              f"簇数变化={p['cluster_count_delta']} 稳定={p['stable']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
