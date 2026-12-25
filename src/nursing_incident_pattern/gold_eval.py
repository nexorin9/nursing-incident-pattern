"""判定内核评测：混淆矩阵 + precision/recall/拒判率 + 误判清单 + 拒判分流
（M2 · 核心差异化 · Task 33）。

在 `tests/gold/` 的 60 例人工标注集上评测**最终判定**（模式族经人工确认
命名后把事件指派到该族，即多分类），产出：

* 多分类混淆矩阵（真值 expected_verdict × 预测 family/reject）；
* 三个指标：**precision ≥ 0.90、recall ≥ 0.85、拒判率 ≥ 0.15**（拒判率
  是下限：宁可拒判不可误判——拒判太少说明把不确定样本硬判成了族）；
* 误判清单 `reports/gold-errors.md`：逐条 case_id / 真值 / 判定 / 差异
  原因 / 指向的规则条款；
* 拒判分流：负样本上的拒判进**待补证据清单**，误判进**误判清单**，两类
  分开统计。

判定内核管道：事件经过 → `extract_event`（Task 6 要素抽取）→
`verdict_event`（Task 30 三态判定）→ 主模式族指派。多族命中时按
**严重度优先**（缺失要素最多者为主模式族，平票按 rule_id 升序确定性）
选主——归因争议例（多族命中、仲裁真值与机器首选不一致）如实落误判清单，
标明需人工仲裁，不为凑指标硬调选择规则。

**防自证循环**：金标准夹具冻结于判定内核实现之前（tests/gold/README.md
frozen_at）；本模块只读 cases.jsonl 评测，**不回写** tests/gold/。
**stress 集物理分开**：本评测只用 tests/gold/，tests/stress/ 的结果
**不得混入**本报告（test_gold_matrix.py 断言）。
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .extraction import extract_event
from .models import IncidentEvent, IngestStatus, SourceChannel
from .rules import RULES
from .verdict_operators import verdict_event

#: 三个指标的门槛（spec 第 6 节）。
PRECISION_THRESHOLD = 0.90
RECALL_THRESHOLD = 0.85
REJECT_RATE_FLOOR = 0.15

#: 真值里的拒判标签。
REJECT_LABEL = "reject"


@dataclass(frozen=True)
class GoldCasePrediction:
    """一例金标准案例的判定结果。"""

    case_id: str
    expected: str  # 真值（expected_verdict）
    predicted: str  # 判定（family 或 reject）
    hits: tuple[str, ...]  # 命中的条款（多族命中时 len>1）
    signal: str  # 抽取信号
    is_negative: bool
    negative_type: str
    secondary: str  # 争议次选族（dispute 例）
    correct: bool
    error_reason: str = ""


@dataclass(frozen=True)
class ClassMetric:
    """逐类 precision / recall / support。"""

    label: str
    precision: float
    recall: float
    support: int  # 真值该类例数
    predicted_count: int  # 预测该类例数


@dataclass(frozen=True)
class GoldMatrixResult:
    """评测总结果。"""

    predictions: tuple[GoldCasePrediction, ...]
    confusion: dict[str, dict[str, int]]  # expected → predicted → count
    per_class: tuple[ClassMetric, ...]
    micro_precision: float
    micro_recall: float
    macro_precision: float
    macro_recall: float
    reject_rate: float
    errors: tuple[GoldCasePrediction, ...]  # 误判清单
    pending_evidence: tuple[GoldCasePrediction, ...]  # 拒判分流：待补证据清单
    threshold_met: dict = field(default_factory=dict)


def final_family_assignment(narrative: str) -> tuple[str, tuple[str, ...], str]:
    """判定内核管道：经过 → 抽取 → 三态判定 → 主模式族（或 reject）。

    返回 (predicted_family, hits, signal)。多族命中按严重度优先（缺失要素
    最多者为主，平票 rule_id 升序）；无命中（拒判/无依据）返回 reject。
    """

    event = IncidentEvent(
        batch_ref="gold-eval",
        incident_no="GOLD",
        dept_code="D01",
        dept_dict_version="v1",
        reported_at="2026-01-01",
        narrative=narrative,
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )
    extraction = extract_event(event)
    verdict = verdict_event(extraction)
    hits = verdict.hit_rules()
    if not hits:
        return REJECT_LABEL, hits, extraction.signal

    # 严重度优先：缺失要素最多者为主模式族；平票按 rule_id 升序（确定性）
    def missing_count(rule_id: str) -> int:
        factor = next((f for f in extraction.factors if f.rule_id == rule_id), None)
        return len(factor.elements_missing) if factor else 0

    primary = sorted(hits, key=lambda r: (-missing_count(r), r))[0]
    return primary, hits, extraction.signal


def _error_reason(pred: GoldCasePrediction) -> str:
    """差异原因（误判清单用）。"""

    if pred.predicted == REJECT_LABEL and pred.expected != REJECT_LABEL:
        return f"应判 {pred.expected} 却拒判（漏判）"
    if pred.expected == REJECT_LABEL and pred.predicted != REJECT_LABEL:
        return f"应拒判却判成 {pred.predicted}（误判，宁可拒判不可误判被破）"
    if len(pred.hits) > 1:
        return (
            f"归因争议：多族命中 {list(pred.hits)}，机器首选 {pred.predicted}，"
            f"仲裁真值 {pred.expected}"
            + (f"（次选 {pred.secondary}）" if pred.secondary else "")
            + "——需人工仲裁"
        )
    return f"判成 {pred.predicted}，真值 {pred.expected}"


def evaluate_gold(cases: Sequence[dict]) -> GoldMatrixResult:
    """在金标准案例集上评测最终判定，出混淆矩阵 + 三指标 + 误判/拒判分流。"""

    predictions: list[GoldCasePrediction] = []
    for case in cases:
        predicted, hits, signal = final_family_assignment(case["input"])
        expected = case["expected_verdict"]
        correct = predicted == expected
        pred = GoldCasePrediction(
            case_id=case["case_id"],
            expected=expected,
            predicted=predicted,
            hits=hits,
            signal=signal,
            is_negative=bool(case.get("is_negative", False)),
            negative_type=case.get("negative_type", ""),
            secondary=case.get("secondary_verdict", ""),
            correct=correct,
            error_reason="" if correct else _error_reason(
                GoldCasePrediction(
                    case_id=case["case_id"], expected=expected, predicted=predicted,
                    hits=hits, signal=signal, is_negative=False, negative_type="",
                    secondary=case.get("secondary_verdict", ""), correct=False,
                )
            ),
        )
        predictions.append(pred)

    # 混淆矩阵
    labels = sorted({p.expected for p in predictions} | {p.predicted for p in predictions})
    confusion = {exp: {pred: 0 for pred in labels} for exp in labels}
    for p in predictions:
        confusion[p.expected][p.predicted] += 1

    # 逐类 precision / recall
    per_class: list[ClassMetric] = []
    for label in labels:
        tp = confusion[label][label]
        actual = sum(confusion[label].values())  # 真值该类
        predicted_count = sum(confusion[exp][label] for exp in labels)  # 预测该类
        precision = tp / predicted_count if predicted_count else 0.0
        recall = tp / actual if actual else 0.0
        per_class.append(
            ClassMetric(label=label, precision=round(precision, 6), recall=round(recall, 6),
                        support=actual, predicted_count=predicted_count)
        )

    # micro（=准确率，单标签多分类）与 macro（逐类平均）
    correct_count = sum(1 for p in predictions if p.correct)
    total = len(predictions)
    micro_precision = correct_count / total if total else 0.0
    micro_recall = micro_precision
    macro_precision = sum(c.precision for c in per_class) / len(per_class) if per_class else 0.0
    macro_recall = sum(c.recall for c in per_class) / len(per_class) if per_class else 0.0

    # 拒判率
    reject_predicted = sum(1 for p in predictions if p.predicted == REJECT_LABEL)
    reject_rate = reject_predicted / total if total else 0.0

    # 误判清单 + 拒判分流（两类分开统计）
    errors = tuple(p for p in predictions if not p.correct)
    pending_evidence = tuple(p for p in predictions if p.predicted == REJECT_LABEL)

    threshold_met = {
        "precision": micro_precision >= PRECISION_THRESHOLD,
        "recall": micro_recall >= RECALL_THRESHOLD,
        "reject_rate": reject_rate >= REJECT_RATE_FLOOR,
        "micro_precision": round(micro_precision, 6),
        "micro_recall": round(micro_recall, 6),
        "macro_precision": round(macro_precision, 6),
        "macro_recall": round(macro_recall, 6),
        "reject_rate_value": round(reject_rate, 6),
        "precision_threshold": PRECISION_THRESHOLD,
        "recall_threshold": RECALL_THRESHOLD,
        "reject_rate_floor": REJECT_RATE_FLOOR,
    }

    return GoldMatrixResult(
        predictions=tuple(predictions),
        confusion=confusion,
        per_class=tuple(per_class),
        micro_precision=round(micro_precision, 6),
        micro_recall=round(micro_recall, 6),
        macro_precision=round(macro_precision, 6),
        macro_recall=round(macro_recall, 6),
        reject_rate=round(reject_rate, 6),
        errors=errors,
        pending_evidence=pending_evidence,
        threshold_met=threshold_met,
    )


def load_gold_cases(gold_dir: Path | None = None) -> list[dict]:
    """加载 tests/gold/cases.jsonl（60 例人工标注）。"""

    path = (gold_dir or Path(__file__).resolve().parents[2] / "tests" / "gold") / "cases.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def gold_matrix_json(result: GoldMatrixResult) -> dict:
    """评测结果 → reports/gold-matrix.json 结构。"""

    return {
        "total_cases": len(result.predictions),
        "correct": sum(1 for p in result.predictions if p.correct),
        "confusion_matrix": result.confusion,
        "per_class": [
            {"label": c.label, "precision": c.precision, "recall": c.recall,
             "support": c.support, "predicted_count": c.predicted_count}
            for c in result.per_class
        ],
        "metrics": {
            "micro_precision": result.micro_precision,
            "micro_recall": result.micro_recall,
            "macro_precision": result.macro_precision,
            "macro_recall": result.macro_recall,
            "reject_rate": result.reject_rate,
        },
        "thresholds": {
            "precision": {"required": PRECISION_THRESHOLD, "value": result.micro_precision,
                          "met": result.threshold_met["precision"]},
            "recall": {"required": RECALL_THRESHOLD, "value": result.micro_recall,
                       "met": result.threshold_met["recall"]},
            "reject_rate": {"floor": REJECT_RATE_FLOOR, "value": result.reject_rate,
                            "met": result.threshold_met["reject_rate"]},
        },
        "reject_routing": {
            "pending_evidence_count": len(result.pending_evidence),
            "pending_evidence_case_ids": [p.case_id for p in result.pending_evidence],
            "error_count": len(result.errors),
            "error_case_ids": [p.case_id for p in result.errors],
            "note": "拒判分流：负样本拒判进待补证据清单，误判进误判清单（gold-errors.md），两类分开统计",
        },
        "discipline": "金标准评测只用 tests/gold/，stress 集结果不得混入；不回写 cases.jsonl",
    }


def gold_matrix_csv(result: GoldMatrixResult) -> str:
    """评测结果 → reports/gold-matrix.csv（混淆矩阵 + 逐类指标）。"""

    labels = sorted(result.confusion)
    lines = ["confusion_matrix(expected\\predicted)," + ",".join(labels)]
    for exp in labels:
        lines.append(exp + "," + ",".join(str(result.confusion[exp][pred]) for pred in labels))
    lines.append("")
    lines.append("label,precision,recall,support,predicted_count")
    for c in result.per_class:
        lines.append(f"{c.label},{c.precision},{c.recall},{c.support},{c.predicted_count}")
    lines.append("")
    lines.append("metric,value,threshold,met")
    lines.append(f"micro_precision,{result.micro_precision},{PRECISION_THRESHOLD},{result.threshold_met['precision']}")
    lines.append(f"micro_recall,{result.micro_recall},{RECALL_THRESHOLD},{result.threshold_met['recall']}")
    lines.append(f"reject_rate,{result.reject_rate},>={REJECT_RATE_FLOOR},{result.threshold_met['reject_rate']}")
    return "\n".join(lines) + "\n"


def gold_errors_md(result: GoldMatrixResult) -> str:
    """误判清单 → reports/gold-errors.md（逐条 case_id/真值/判定/差异原因/条款）。"""

    lines = [
        "# 金标准误判清单（reports/gold-errors.md）",
        "",
        f"评测集：tests/gold/cases.jsonl（{len(result.predictions)} 例人工标注）。",
        f"判对 {sum(1 for p in result.predictions if p.correct)} 例，误判 {len(result.errors)} 例。",
        f"micro precision/recall = {result.micro_precision}/{result.micro_recall}，"
        f"拒判率 = {result.reject_rate}（下限 {REJECT_RATE_FLOOR}）。",
        "",
        "> 归因争议例（多族命中、机器首选与仲裁真值不一致）如实记录，标明需人工仲裁，",
        "> 不为凑指标硬调主模式族选择规则。拒判分流：待补证据清单见 gold-matrix.json。",
        "",
        "| case_id | 真值 | 判定 | 命中条款 | 差异原因 | 指向条款 |",
        "|---|---|---|---|---|---|",
    ]
    for p in result.errors:
        clause = "、".join(
            f"{r}（{RULES[r].name}）" for r in p.hits if r in RULES
        ) if p.hits else "（拒判/无依据）"
        lines.append(
            f"| {p.case_id} | {p.expected} | {p.predicted} | {','.join(p.hits) or '—'} "
            f"| {p.error_reason} | {clause} |"
        )
    lines.append("")
    lines.append("## 拒判分流（待补证据清单）")
    lines.append("")
    lines.append(f"负样本上的拒判 {len(result.pending_evidence)} 例进待补证据清单（与误判清单分开统计）：")
    lines.append("")
    for p in result.pending_evidence:
        lines.append(f"- {p.case_id}（{p.negative_type or '拒判'}）：真值 {p.expected}，判定 {p.predicted}")
    lines.append("")
    return "\n".join(lines) + "\n"
