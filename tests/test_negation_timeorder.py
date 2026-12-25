"""否定与时间序前置判定验收（Task 20 · 核心差异化）。

覆盖：否定句 / 时间序颠倒 / 「已补记」补救表述 / 含糊表述四类用例；
polarity 与 time_order 写进因素抽取证据结构可复核；含糊表述进待补证据
不硬判命中；证据句逐字不改写原文；R2 肯定（已调整）与 R9 及时不命中。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.extraction import extract_event
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel
from nursing_incident_pattern.negation_timeorder import (
    analyze_polarity_time_order,
    judge_r2,
    judge_r9,
)


def _event(narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t20",
        incident_no="E1",
        dept_code="心内科",
        dept_dict_version="",
        reported_at="2026-03-01",
        narrative=narrative,
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
        source_file="test.csv",
        source_line=2,
    )


# -- 前置判定：polarity + time_order ----------------------------------------


def test_negation_sentence_polarity():
    pol_to = analyze_polarity_time_order("患者病情好转，护理级别未随之调整。")
    assert pol_to.polarity == "negated"
    assert "未" in pol_to.negation_hits


def test_affirmed_polarity():
    pol_to = analyze_polarity_time_order("护理级别已按病情调整。")
    assert pol_to.polarity == "affirmed"


def test_ambiguous_polarity():
    pol_to = analyze_polarity_time_order("护理级别有些问题。")
    assert pol_to.polarity == "ambiguous"
    assert pol_to.negation_hits == ()


def test_time_order_delayed():
    pol_to = analyze_polarity_time_order("执行记录三天后才补记入病历。")
    assert pol_to.time_order == "delayed"
    assert pol_to.time_hits  # 延迟/补救标记命中


def test_time_order_timely():
    pol_to = analyze_polarity_time_order("护理记录及时记入病历。")
    assert pol_to.time_order == "timely"


def test_remediation_is_delayed_not_timely():
    """「已补记」补救表述＝延迟标记，不当作「及时」放行。"""

    pol_to = analyze_polarity_time_order("抢救记录已补记完成。")
    assert pol_to.time_order == "delayed", "补记是延迟标记"
    assert "补记" in pol_to.time_hits


# -- R2 判定路径 -------------------------------------------------------------


def test_judge_r2_negated_hits():
    """否定句：域内 + 级别未调整 → 命中 R2。"""

    verdict = judge_r2("患者病情好转，护理级别未随之调整。")
    assert verdict.rule_id == "R2"
    assert verdict.hit is True
    assert verdict.polarity == "negated"
    assert verdict.evidence_sentence in "患者病情好转，护理级别未随之调整。"


def test_judge_r2_affirmed_no_hit():
    """肯定句：级别已调整 → 不命中 R2。"""

    verdict = judge_r2("护理级别已按病情变化调整。")
    assert verdict.hit is False
    assert verdict.polarity == "affirmed"


def test_judge_r2_ambiguous_goes_pending():
    """含糊表述：域内但无明确否定/肯定 → 待补证据（hit=None），不硬判命中。"""

    verdict = judge_r2("护理级别有些问题。")
    assert verdict.hit is None
    assert "待补证据" in verdict.reason or "含糊" in verdict.reason


def test_judge_r2_no_domain():
    verdict = judge_r2("值班护士擅自离岗。")
    assert verdict.hit is None
    assert "无 R2 域词" in verdict.reason


# -- R9 判定路径 -------------------------------------------------------------


def test_judge_r9_time_reversal_hits():
    """时间序颠倒：记录隔日才补记 → 不及时，命中 R9。"""

    verdict = judge_r9("夜班病情变化及处置情况仅记录在笔记本上，次日才转入病历。")
    assert verdict.rule_id == "R9"
    assert verdict.hit is True
    assert verdict.time_order == "delayed"


def test_judge_r9_remediation_hits():
    """「已补记」补救表述：记录确实发生但不及时 → 命中 R9。"""

    verdict = judge_r9("抢救记录已补记，未按时效记入病历。")
    assert verdict.hit is True
    assert verdict.time_order == "delayed"


def test_judge_r9_timely_no_hit():
    verdict = judge_r9("护理记录及时记入病历，无延迟。")
    # 「无延迟」的否定作用域：剔除被否定延迟短语后，time_order=timely
    assert verdict.time_order == "timely"
    assert verdict.hit is False


def test_judge_r9_ambiguous_goes_pending():
    verdict = judge_r9("病历书写有待改进。")
    assert verdict.hit is None, "无明确时间序标记 → 待补证据"


def test_judge_r9_no_domain():
    verdict = judge_r9("值班护士擅自离岗。")
    assert verdict.hit is None
    assert "无 R9 域词" in verdict.reason


# -- polarity / time_order 写进因素抽取证据结构 ------------------------------


def test_extraction_carries_polarity_time_order_for_r2():
    """R2 因素抽取结果带 polarity（写进证据结构，供判定算子消费）。"""

    result = extract_event(_event("患者病情好转，护理级别未随之调整。"))
    r2 = next((f for f in result.factors if f.rule_id == "R2"), None)
    assert r2 is not None, "R2 应被抽取命中"
    assert r2.polarity == "negated"
    assert r2.decidability == "需模型辅助"


def test_extraction_carries_time_order_for_r9():
    """R9 因素抽取结果带 time_order=delayed。"""

    result = extract_event(_event("护理执行记录三天后才补记入病历。"))
    r9 = next((f for f in result.factors if f.rule_id == "R9"), None)
    assert r9 is not None
    assert r9.time_order == "delayed"


def test_non_r2_r9_factors_have_empty_polarity():
    """非 R2/R9 条款的 polarity/time_order 为空串（不滥用字段）。"""

    result = extract_event(_event("夜间以床号核对身份后发药。"))
    r1 = next((f for f in result.factors if f.rule_id == "R1"), None)
    assert r1 is not None
    assert r1.polarity == "" and r1.time_order == ""


def test_evidence_sentence_verbatim_not_rewritten():
    """判定证据句是原文逐字片段，不改写。"""

    narrative = "患者病情好转，护理级别未随之调整，连续三天仍按特级护理。"
    verdict = judge_r2(narrative)
    assert verdict.evidence_sentence in narrative
    assert verdict.hit is True


# -- 判定算子可消费（与 Task 30 的接口约定）---------------------------------


def test_verdict_hit_tristate_is_consumable():
    """hit 三态（True/False/None）语义明确：命中 / 不命中 / 待补证据。"""

    assert judge_r2("护理级别未随病情调整。").hit is True
    assert judge_r2("护理级别已调整。").hit is False
    assert judge_r2("护理级别情况待定。").hit is None
