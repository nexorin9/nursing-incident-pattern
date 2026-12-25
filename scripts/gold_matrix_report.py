# -*- coding: utf-8 -*-
"""金标准判定内核评测报告（Task 33 · 核心差异化 M2）。

在 tests/gold/ 60 例人工标注集上跑最终判定管道（抽取 → 三态判定 → 主模式族），
产出多分类混淆矩阵 + precision/recall/拒判率三指标 + 误判清单 + 拒判分流，
落 reports/gold-matrix.csv / reports/gold-matrix.json / reports/gold-errors.md。

纪律：金标准评测只用 tests/gold/（人工标注真值），tests/stress/ 压力集结果
**不得混入**本报告；本脚本只读 cases.jsonl，**不回写** tests/gold/。

用法：python scripts/gold_matrix_report.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.gold_eval import (  # noqa: E402
    PRECISION_THRESHOLD,
    RECALL_THRESHOLD,
    REJECT_RATE_FLOOR,
    evaluate_gold,
    gold_errors_md,
    gold_matrix_csv,
    gold_matrix_json,
    load_gold_cases,
)

REPORTS = PROJECT_DIR / "reports"


def main() -> int:
    cases = load_gold_cases()
    result = evaluate_gold(cases)
    payload = gold_matrix_json(result)

    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "gold-matrix.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (REPORTS / "gold-matrix.csv").write_text(gold_matrix_csv(result), encoding="utf-8")
    (REPORTS / "gold-errors.md").write_text(gold_errors_md(result), encoding="utf-8")

    correct = sum(1 for p in result.predictions if p.correct)
    print(f"金标准判定内核评测：{len(cases)} 例 → reports/gold-matrix.{{json,csv}} + gold-errors.md")
    print(f"  判对 {correct}/{len(result.predictions)}")
    print(f"  micro precision/recall = {result.micro_precision}/{result.micro_recall}"
          f"（门槛 ≥{PRECISION_THRESHOLD}/≥{RECALL_THRESHOLD}）")
    print(f"  macro precision/recall = {result.macro_precision}/{result.macro_recall}")
    print(f"  拒判率 = {result.reject_rate}（下限 ≥{REJECT_RATE_FLOOR}）")
    met = result.threshold_met
    print(f"  三指标达标：precision={met['precision']} recall={met['recall']} reject_rate={met['reject_rate']}")
    print(f"  误判 {len(result.errors)} 例（归因争议，需人工仲裁）："
          f"{[p.case_id for p in result.errors]}")
    print(f"  拒判分流：待补证据 {len(result.pending_evidence)} 例，误判清单 {len(result.errors)} 例（分开统计）")
    if not (met["precision"] and met["recall"] and met["reject_rate"]):
        print("  [未达标说明] 见 reports/gold-matrix.json thresholds 与 progress.txt 下一步")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
