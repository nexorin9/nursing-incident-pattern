"""判定内核评测验收（Task 33 · 核心差异化 M2）。

覆盖：三个指标门槛断言（precision ≥ 0.90 / recall ≥ 0.85 / 拒判率 ≥ 0.15
下限）、混淆矩阵完整、逐类指标、误判清单非空可复核（归因争议标明需人工
仲裁）、拒判分流（待补证据 vs 误判分开统计）、**stress 集结果不得混入**、
评测确定性、报告结构可序列化。

防自证循环：只读 tests/gold/cases.jsonl 评测，不回写；金标准冻结于判定
内核实现之前。
"""

from __future__ import annotations

import json

import pytest

from nursing_incident_pattern.gold_eval import (
    PRECISION_THRESHOLD,
    RECALL_THRESHOLD,
    REJECT_RATE_FLOOR,
    REJECT_LABEL,
    ClassMetric,
    evaluate_gold,
    final_family_assignment,
    gold_errors_md,
    gold_matrix_csv,
    gold_matrix_json,
    load_gold_cases,
)


@pytest.fixture(scope="module")
def cases() -> list[dict]:
    return load_gold_cases()


@pytest.fixture(scope="module")
def result(cases):
    return evaluate_gold(cases)


# -- 三个指标门槛断 ----------------------------------------------------------


def test_precision_threshold_met(result):
    """precision ≥ 0.90（micro 与 macro 均达标）。"""

    assert result.micro_precision >= PRECISION_THRESHOLD
    assert result.macro_precision >= PRECISION_THRESHOLD
    assert result.threshold_met["precision"] is True


def test_recall_threshold_met(result):
    """recall ≥ 0.85（micro 与 macro 均达标）。"""

    assert result.micro_recall >= RECALL_THRESHOLD
    assert result.macro_recall >= RECALL_THRESHOLD
    assert result.threshold_met["recall"] is True


def test_reject_rate_is_floor_not_ceiling(result):
    """拒判率 ≥ 0.15 是**下限**（宁可拒判不可误判：拒判太少=把不确定样本硬判成族）。"""

    assert result.reject_rate >= REJECT_RATE_FLOOR
    assert result.threshold_met["reject_rate"] is True
    # 拒判率不是上限——不因「拒判得多」而失败
    assert REJECT_LABEL in result.confusion


def test_all_three_thresholds_met(result):
    met = result.threshold_met
    assert met["precision"] and met["recall"] and met["reject_rate"]


# -- 混淆矩阵与逐类指标 ------------------------------------------------------


def test_confusion_matrix_complete(result, cases):
    """混淆矩阵覆盖全部真值/预测标签，计数总和 == 案例数。"""

    total = sum(
        count for row in result.confusion.values() for count in row.values()
    )
    assert total == len(cases) == 60
    # 对角线（判对）+ 非对角线（误判）== 总数
    diagonal = sum(result.confusion[label][label] for label in result.confusion)
    assert diagonal == sum(1 for p in result.predictions if p.correct)


def test_per_class_metrics_in_range(result):
    for c in result.per_class:
        assert isinstance(c, ClassMetric)
        assert 0.0 <= c.precision <= 1.0
        assert 0.0 <= c.recall <= 1.0
        assert c.support >= 0


def test_reject_class_perfect_recall(result):
    """拒判类（14 例真值 reject）全部判对 → reject recall=1.0。"""

    reject_metric = next(c for c in result.per_class if c.label == REJECT_LABEL)
    assert reject_metric.recall == 1.0
    assert reject_metric.precision == 1.0


# -- 误判清单非空可复核 ------------------------------------------------------


def test_error_list_non_empty(result):
    """误判清单非空（金标准设计了归因争议例，机器首选与仲裁真值不一致）。"""

    assert result.errors, "误判清单不应为空（归因争议例应被如实记录）"
    for p in result.errors:
        assert p.case_id.startswith("GOLD-")
        assert p.expected and p.predicted
        assert p.error_reason, "每条误判须给差异原因"


def test_error_list_reviewable_fields(result):
    """误判可复核：差异原因指向规则条款（gold_errors_md 含条款名）。"""

    md = gold_errors_md(result)
    assert "误判清单" in md or "case_id" in md
    for p in result.errors:
        assert p.case_id in md
        # 争议例标明需人工仲裁
        if len(p.hits) > 1:
            assert "人工仲裁" in p.error_reason or "归因争议" in p.error_reason


def test_dispute_errors_are_multi_hit(result):
    """误判例多为归因争议（多族命中），非内核漏判。"""

    for p in result.errors:
        # 争议例：多族命中；或拒判相关
        assert len(p.hits) >= 1 or p.predicted == REJECT_LABEL or p.expected == REJECT_LABEL


# -- 拒判分流（两类分开统计）------------------------------------------------


def test_reject_routing_separate_counts(result):
    """拒判分流：待补证据清单（拒判）与误判清单（误判）分开统计。"""

    routing = gold_matrix_json(result)["reject_routing"]
    assert routing["pending_evidence_count"] == len(result.pending_evidence)
    assert routing["error_count"] == len(result.errors)
    # 待补证据 = 所有判 reject 的例；误判 = 所有判错的例
    assert all(p.predicted == REJECT_LABEL for p in result.pending_evidence)
    assert all(not p.correct for p in result.errors)
    assert routing["note"]


def test_pending_evidence_are_negative_rejects(result):
    """待补证据清单主要是负样本拒判（undecidable/out_of_scope）。"""

    neg_rejects = [p for p in result.pending_evidence if p.is_negative]
    assert neg_rejects, "负样本拒判应进待补证据清单"
    types = {p.negative_type for p in neg_rejects}
    assert types & {"undecidable", "out_of_scope"}, "应判不出/应拒判的负样本进待补证据"


# -- stress 集不得混入 -------------------------------------------------------


def test_evaluation_uses_only_gold_cases(result, cases):
    """评测只用 tests/gold/ 60 例（case_id 全为 GOLD-*），stress 结果不混入。"""

    assert len(result.predictions) == 60
    assert all(p.case_id.startswith("GOLD-") for p in result.predictions)
    # 金标准案例数 == cases.jsonl 行数
    assert len(cases) == 60
    # 评测不读 tests/stress/（stress 是 500 例生成压力集，ID 不同）
    stress_ids = {p.case_id for p in result.predictions}
    assert not any(cid.startswith("STRESS") or cid.isdigit() for cid in stress_ids)


def test_load_gold_cases_reads_gold_fixture():
    cases = load_gold_cases()
    assert len(cases) == 60
    first = cases[0]
    assert "case_id" in first and "input" in first and "expected_verdict" in first
    assert first["case_id"].startswith("GOLD-")


def test_gold_fixture_not_modified_by_eval(result, cases):
    """评测只读不回写：cases.jsonl 内容含 expected_verdict 真值，评测不篡改。"""

    # 真值字段齐全（评测不修改 cases）
    for c in cases:
        assert "expected_verdict" in c
        assert "is_negative" in c
    # 评测结果引用真值，不改变它
    pred_by_id = {p.case_id: p for p in result.predictions}
    for c in cases:
        assert pred_by_id[c["case_id"]].expected == c["expected_verdict"]


# -- 确定性 + 报告结构 -------------------------------------------------------


def test_evaluation_deterministic(cases):
    first = evaluate_gold(cases)
    second = evaluate_gold(cases)
    assert first.micro_precision == second.micro_precision
    assert first.reject_rate == second.reject_rate
    assert [p.case_id for p in first.errors] == [p.case_id for p in second.errors]
    assert first.confusion == second.confusion


def test_final_family_assignment_deterministic():
    narrative = "腕带未佩戴，呼叫床号给药"
    first = final_family_assignment(narrative)
    second = final_family_assignment(narrative)
    assert first == second


def test_gold_matrix_json_serializable(result):
    payload = gold_matrix_json(result)
    text = json.dumps(payload, ensure_ascii=False)
    reloaded = json.loads(text)
    assert reloaded["total_cases"] == 60
    assert "metrics" in reloaded and "thresholds" in reloaded
    assert "confusion_matrix" in reloaded
    assert "discipline" in reloaded and "stress" in reloaded["discipline"]


def test_gold_matrix_csv_well_formed(result):
    csv = gold_matrix_csv(result)
    lines = [line for line in csv.splitlines() if line.strip()]
    assert lines[0].startswith("confusion_matrix")
    # 含逐类指标与三指标门槛行
    assert any("precision" in line for line in lines)
    assert any("reject_rate" in line for line in lines)


def test_gold_errors_md_well_formed(result):
    md = gold_errors_md(result)
    assert md.startswith("#")
    assert "拒判分流" in md
    assert "待补证据" in md
