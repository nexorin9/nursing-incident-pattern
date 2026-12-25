"""因素抽取内核验收（Task 6 · 核心差异化 M2）。

覆盖：切分（句块偏移 / 滑窗 / 超长段不丢内容）、九类因素词表的正例、
要素缺失驱动 R10 拒判、R5/R8 缺字段待补证据、证据句逐字性、确定性，
以及金标准集上的抽取质量门槛（precision ≥ 0.90、拒判纪律 ≥ 0.90）。

金标准夹具冻结于本内核之前（tests/gold/README.md）；本测试只读夹具，
不回写。夹具为按条款人工撰写的标注底稿，门槛数字在其上的含义见报告。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from nursing_incident_pattern import extraction as ex
from nursing_incident_pattern.chunking import (
    TextChunk,
    chunk_narrative,
    covered_text,
    normalize_whitespace,
    slide_window,
    split_sentences,
)
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel

PROJECT_DIR = Path(__file__).resolve().parents[1]
GOLD_PATH = PROJECT_DIR / "tests" / "gold" / "cases.jsonl"


def _event(incident_no: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t6-batch",
        incident_no=incident_no,
        dept_code="测试科",
        dept_dict_version="",
        reported_at="2026-03-01",
        narrative=narrative,
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
        source_file="test.csv",
        source_line=2,
    )


def _rules(result: ex.EventExtraction) -> set[str]:
    return {factor.rule_id for factor in result.factors}


# -- 切分：句块与偏移 --------------------------------------------------------


def test_split_sentences_keeps_verbatim_offsets():
    text = "第一句。第二句！」尾句无标点"
    chunks = split_sentences(text)
    assert len(chunks) == 3
    for chunk in chunks:
        assert text[chunk.start_char : chunk.end_char] == chunk.text, "偏移必须逐字对准原文"
    # 句末标点与其后的收束引号归前句
    assert chunks[1].text == "第二句！」"


def test_slide_window_advances_by_size_minus_overlap():
    text = "甲" * 100
    chunks = slide_window(text, size=40, overlap=10)
    assert len(chunks) >= 3
    assert chunks[0].start_char == 0 and chunks[0].end_char == 40
    assert chunks[1].start_char == 30, "第二轮 start 前进 size − overlap"
    assert chunks[-1].end_char == 100
    # 滑窗并集覆盖原文（内容不丢）
    assert covered_text(chunks, text) == text


def test_slide_window_rejects_degenerate_params():
    with pytest.raises(ValueError):
        slide_window("abc", size=10, overlap=10)
    with pytest.raises(ValueError):
        slide_window("abc", size=0, overlap=0)


def test_chunk_narrative_long_paragraph_loses_nothing():
    """超长单段（无句末标点）回落滑窗，内容不丢。"""

    long_text = "护理记录书写延迟" * 200  # 1600 字无标点
    chunks = chunk_narrative(long_text, max_chunk=240, overlap=40)
    assert len(chunks) > 1
    assert covered_text(chunks, long_text) == long_text
    for chunk in chunks:
        assert len(chunk.text) <= 240 + 1  # 滑窗块不超块长（重叠区除外）


def test_chunk_narrative_short_text_single_sentence():
    text = "值班护士擅自离岗。"
    chunks = chunk_narrative(text)
    assert len(chunks) == 1
    assert chunks[0].text == text


def test_chunk_narrative_empty():
    assert chunk_narrative("   ") == []


# -- 因素抽取：正例 ----------------------------------------------------------


@pytest.mark.parametrize(
    ("narrative", "expected_rule"),
    [
        ("夜间以床号核对身份后发药，未使用两种查对方式。", "R1"),
        ("患者病情好转，护理级别未随之调整。", "R2"),
        ("患者床头未悬挂护理级别标识。", "R3"),
        ("交接班仅口头交代，未在专册记录，双方均未签字。", "R4"),
        ("值班护士擅自离岗外出，电话无人接听。", "R6"),
        ("危急值仅单人核对，且未及时通知医师。", "R7"),
        ("护理执行记录隔日才补记入病历。", "R9"),
    ],
)
def test_positive_extraction_per_factor(narrative: str, expected_rule: str):
    result = ex.extract_event(_event("T-001", narrative))
    assert result.signal == "asserted"
    assert expected_rule in _rules(result)
    factor = next(f for f in result.factors if f.rule_id == expected_rule)
    assert factor.elements_missing, "违反因素必须带缺失要素"
    assert factor.evidence_sentence in narrative, "证据句必须是原文逐字片段"
    assert factor.evidence_start >= 0


def test_multi_factor_event_asserts_both():
    result = ex.extract_event(_event("T-002", "值班护士擅自离岗，期间交接班专册也未记录。"))
    assert _rules(result) == {"R6", "R4"}
    assert result.signal == "asserted"


def test_r4_two_elements_reported_separately():
    result = ex.extract_event(_event("T-003", "交接班专册已填写，但只有交班人员签字。"))
    r4 = next(f for f in result.factors if f.rule_id == "R4")
    assert "交接班签字" in r4.elements_missing
    assert "交接班记录" in r4.elements_present


def test_r7_elements_and_decidability_annotation():
    result = ex.extract_event(_event("T-004", "危急值报告后未执行双人核对，两小时后才通知医师。"))
    r7 = next(f for f in result.factors if f.rule_id == "R7")
    assert "危急值双人核对" in r7.elements_missing
    assert "通知医师" in r7.elements_missing
    # R2/R9 的确定性候选标注「需模型辅助」，语义复核在 Task 20
    r2_result = ex.extract_event(_event("T-005", "患者自理能力下降，护理级别未复评。"))
    r2 = next(f for f in r2_result.factors if f.rule_id == "R2")
    assert r2.decidability == "需模型辅助"


# -- 要素缺失与拒判（R10 / R5 / R8）-----------------------------------------


def test_empty_narrative_is_undecidable():
    result = ex.extract_event(_event("T-006", ""))
    assert result.signal == "undecidable"
    assert "为空" in result.undecidable_reason
    assert result.missing_ratio == 1.0


def test_vague_narrative_without_domain_words_is_undecidable():
    result = ex.extract_event(_event("T-007", "患者状态不佳，未妥善处理。"))
    assert result.signal == "undecidable"
    assert not result.factors


def test_domain_mentioned_but_elements_unknown_drives_r10():
    """提到因素域但无任何要素证据 → 缺失率超阈值 → R10 拒判。"""

    result = ex.extract_event(_event("T-008", "交接班存在问题。"))
    assert result.signal == "undecidable"
    assert result.missing_ratio > ex.R10_MISSING_RATIO_THRESHOLD
    assert any("交接班" in domain for domain in result.triggered_domains)


def test_r5_missing_field_goes_pending_not_asserted():
    """R5 依赖住院级别字段：触发词命中也只进待补证据，不产出判定。"""

    result = ex.extract_event(_event("T-009", "急危重患者交班时未在床旁交接。"))
    assert result.signal == "pending_only"
    assert not result.factors
    assert {item.rule_id for item in result.pending} == {"R5"}


def test_r8_missing_timestamp_goes_pending_not_asserted():
    result = ex.extract_event(_event("T-010", "抢救记录书写延迟，主持抢救人员未按时审核签字。"))
    assert result.signal == "pending_only"
    assert {item.rule_id for item in result.pending} == {"R8"}


def test_compliant_narrative_is_no_violation_not_undecidable():
    """域内表述合规（要素在场、无违反）→ no_violation（待确认候选），不拒判。"""

    result = ex.extract_event(_event("T-011", "交接班内容已专册记录，双方签字确认。"))
    assert result.signal == "no_violation"
    assert not result.factors
    assert result.missing_ratio <= ex.R10_MISSING_RATIO_THRESHOLD


# -- 确定性与不改写原文 ------------------------------------------------------


def test_extraction_is_deterministic():
    event = _event("T-012", "值班护士擅自离岗，危急值单人核对未通知医师。")
    first = ex.extract_event(event)
    second = ex.extract_event(event)
    assert first == second


def test_extraction_does_not_modify_narrative():
    narrative = "  护理级别未调整。  "
    event = _event("T-013", narrative)
    result = ex.extract_event(event)
    assert result.narrative == narrative, "原文不得被改写"
    for factor in result.factors:
        assert factor.evidence_sentence in narrative


def test_extract_events_batch():
    events = [_event("T-014", "以床号查对身份。"), _event("T-015", "")]
    results = ex.extract_events(events)
    assert len(results) == 2
    assert results[0].signal == "asserted"
    assert results[1].signal == "undecidable"


# -- 金标准门槛（实算，不写死数字）------------------------------------------


def _load_gold_report() -> dict:
    spec = importlib.util.spec_from_file_location(
        "eval_gold_extraction", PROJECT_DIR / "scripts" / "eval_gold_extraction.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluate()


def test_gold_extraction_precision_threshold():
    """金标准 60 例上因素抽取 precision ≥ 0.90（spec.md M2 验收）。"""

    report = _load_gold_report()
    assert report["precision"] >= 0.90, f"precision={report['precision']} 未达 0.90"
    assert report["asserted_pairs"]["total"] > 0, "抽取内核没有产出任何断言，评测无意义"


def test_gold_reject_discipline_threshold():
    """真值为 reject 的例上，抽取内核不得硬凑条款（拒判纪律 ≥ 0.90）。"""

    report = _load_gold_report()
    assert report["reject_discipline"] >= 0.90, (
        f"拒判纪律={report['reject_discipline']} 未达 0.90"
    )


def test_gold_report_fixture_is_the_frozen_one():
    """评测消费的夹具必须是带冻结标记的 cases.jsonl。"""

    with GOLD_PATH.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    assert rows, "金标准夹具为空"
    assert all(row.get("frozen_at") for row in rows)
    assert all(row.get("guide_version") for row in rows)
