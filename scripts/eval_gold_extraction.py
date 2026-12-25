# -*- coding: utf-8 -*-
"""金标准上的因素抽取质量评测（Task 6 验收口径）。

在 `tests/gold/cases.jsonl` 60 例人工标注底稿上跑确定性因素抽取内核，
计算：

* **precision**：抽取内核 asserted 的 (例, 条款) 中，落在该例真值允许集
  （首选族 ∪ 次选族）内的比例。门槛 ≥ 0.90（spec.md M2 行）。
* **recall**：真值为 R1–R9 的例中，首选族被 asserted 的比例（参考值，
  门槛在判定评测 Task 33 统一收口）。
* **拒判纪律**：真值为 reject 的例中，抽取内核**没有**assert 任何条款
  的比例（宁可拒判不可误判；门槛 ≥ 0.90）。

产物：`reports/extraction-quality.json`（含逐例明细，可复核）。

纪律：本脚本只读 tests/gold/，**不得**回写夹具；stress 集不参与本评测。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.extraction import extract_event  # noqa: E402
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel  # noqa: E402

GOLD_PATH = PROJECT_DIR / "tests" / "gold" / "cases.jsonl"
REPORT_PATH = PROJECT_DIR / "reports" / "extraction-quality.json"

PRECISION_THRESHOLD = 0.90
REJECT_DISCIPLINE_THRESHOLD = 0.90


def _load_gold() -> list[dict]:
    rows: list[dict] = []
    with GOLD_PATH.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _event_for(case: dict) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="gold-eval",
        incident_no=case["case_id"],
        dept_code="评测科",
        dept_dict_version="",
        reported_at="2026-03-01",
        narrative=case["input"],
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
        source_file="cases.jsonl",
        source_line=0,
    )


def evaluate() -> dict:
    cases = _load_gold()
    details: list[dict] = []
    asserted_total = 0
    asserted_correct = 0
    positive_total = 0
    positive_primary_hit = 0
    reject_total = 0
    reject_clean = 0

    for case in cases:
        result = extract_event(_event_for(case))
        asserted = sorted({factor.rule_id for factor in result.factors})
        expected = case["expected_verdict"]
        secondary = case.get("secondary_verdict", "")
        allowed = {expected}
        if secondary and secondary != "reject":
            allowed.add(secondary)

        correct = [rule for rule in asserted if rule in allowed]
        wrong = [rule for rule in asserted if rule not in allowed]

        asserted_total += len(asserted)
        asserted_correct += len(correct)

        if expected != "reject":
            positive_total += 1
            if expected in asserted:
                positive_primary_hit += 1

        if expected == "reject":
            reject_total += 1
            if not asserted:
                reject_clean += 1

        details.append(
            {
                "case_id": case["case_id"],
                "expected_verdict": expected,
                "secondary_verdict": secondary,
                "negative_type": case.get("negative_type", ""),
                "signal": result.signal,
                "asserted_rules": asserted,
                "correct": correct,
                "wrong": wrong,
                "missing_ratio": round(result.missing_ratio, 3),
                "undecidable_reason": result.undecidable_reason,
            }
        )

    precision = asserted_correct / asserted_total if asserted_total else 0.0
    recall = positive_primary_hit / positive_total if positive_total else 0.0
    reject_discipline = reject_clean / reject_total if reject_total else 0.0

    return {
        "fixture": "tests/gold/cases.jsonl（按条款人工撰写的标注底稿，非院内真实材料）",
        "guide_version": cases[0].get("guide_version", "") if cases else "",
        "frozen_at": cases[0].get("frozen_at", "") if cases else "",
        "n_cases": len(cases),
        "precision": round(precision, 4),
        "precision_threshold": PRECISION_THRESHOLD,
        "precision_ok": precision >= PRECISION_THRESHOLD,
        "recall_reference": round(recall, 4),
        "reject_discipline": round(reject_discipline, 4),
        "reject_discipline_threshold": REJECT_DISCIPLINE_THRESHOLD,
        "reject_discipline_ok": reject_discipline >= REJECT_DISCIPLINE_THRESHOLD,
        "asserted_pairs": {"correct": asserted_correct, "total": asserted_total},
        "positive_cases": {"primary_hit": positive_primary_hit, "total": positive_total},
        "reject_cases": {"clean": reject_clean, "total": reject_total},
        "details": details,
    }


def main() -> int:
    report = evaluate()
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"金标准因素抽取评测：{report['n_cases']} 例")
    print(f"  precision = {report['precision']}（门槛 ≥ {report['precision_threshold']}）"
          f" → {'达标' if report['precision_ok'] else '未达标'}")
    print(f"  recall（参考） = {report['recall_reference']}")
    print(f"  拒判纪律 = {report['reject_discipline']}"
          f"（门槛 ≥ {report['reject_discipline_threshold']}）"
          f" → {'达标' if report['reject_discipline_ok'] else '未达标'}")
    wrongs = [item for item in report["details"] if item["wrong"]]
    for item in wrongs:
        print(f"  误抽 {item['case_id']}：asserted={item['asserted_rules']} "
              f"expected={item['expected_verdict']}+{item['secondary_verdict']}")
    print(f"报告：{REPORT_PATH}")
    return 0 if (report["precision_ok"] and report["reject_discipline_ok"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
