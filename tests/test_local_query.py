"""局部检索验收（Task 29 · 核心差异化 M4 · local 路）。

覆盖：按模式族 id 取证、返回**簇内事件文本单元 + 原文行号 + 原文句**、
上下文装配（族信息 + 事件清单 + 证据行 + 待补提示）、非 asserted 事件
不进证据、**共同接口——缺上下文键即报错不产出半截结果**、确定性、
证据行排序。局部检索是确定性取数，不走模型。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction
from nursing_incident_pattern.global_query import QueryContextError
from nursing_incident_pattern.local_query import LocalQueryEngine


def _factor(rule_id: str, sentence: str) -> FactorExtraction:
    return FactorExtraction(
        rule_id=rule_id,
        factor=rule_id,
        elements_missing=(rule_id,),
        elements_present=(),
        elements_unknown=(),
        evidence_sentence=sentence,
        evidence_start=0,
        evidence_end=len(sentence),
        decidability="可判定",
    )


def _event(no: str, line: int, factors: tuple[FactorExtraction, ...], signal: str = "asserted",
           narrative: str = "") -> EventExtraction:
    return EventExtraction(
        incident_no=no,
        batch_ref="lq-test",
        source_file="incidents.csv",
        source_line=line,
        narrative=narrative or "".join(f.evidence_sentence for f in factors),
        factors=factors,
        signal=signal,
    )


def _extractions() -> list[EventExtraction]:
    return [
        _event("E001", 2, (_factor("R1", "护士未执行双人核对即给药"),),
               narrative="2026-01-05 静推时未双人核对，剂量正确"),
        _event("E002", 3, (_factor("R1", "腕带查对缺失"), _factor("R4", "交接班遗漏危重患者")),
               narrative="夜班交接漏查腕带，危及重患者"),
        _event("E003", 4, (_factor("R7", "危急值报告延迟 2 小时"),)),
        # 非 asserted 事件不进证据索引
        _event("E004", 5, (), signal="pending_only"),
        _event("E005", 6, (_factor("R2", "护理级别标识不符"),), signal="undecidable"),
    ]


# -- 取证回指原文行（文本单元 + 行号 + 原文句）------------------------------


def test_local_evidence_has_source_line_anchors():
    """证据行含原文行号锚点（source_file + source_line）+ 原文句。"""

    engine = LocalQueryEngine(_extractions())
    rows = engine.evidence_for("R1")
    assert rows, "R1 应有证据"
    for row in rows:
        assert row.source_file == "incidents.csv"
        assert isinstance(row.source_line, int) and row.source_line >= 1
        assert row.evidence_sentence, "原文句非空"
        assert row.pattern_family == "R1"
    lines = {row.incident_no: row.source_line for row in rows}
    assert lines["E001"] == 2
    assert lines["E002"] == 3


def test_local_evidence_includes_event_text_unit():
    """证据行带簇内事件文本单元（事件叙述），供原文抽屉回显。"""

    engine = LocalQueryEngine(_extractions())
    rows = engine.evidence_for("R1")
    by_incident = {row.incident_no: row for row in rows}
    assert "双人核对" in by_incident["E001"].event_text
    assert by_incident["E001"].event_text == "2026-01-05 静推时未双人核对，剂量正确"


def test_local_families_lists_evidence_rules():
    engine = LocalQueryEngine(_extractions())
    families = engine.families()
    assert set(families) == {"R1", "R4", "R7"}  # asserted 事件触及的族
    assert list(families) == sorted(families), "族列表确定性排序"


def test_local_skips_non_asserted():
    """pending_only / undecidable 事件不作为已判定模式的证据。"""

    engine = LocalQueryEngine(_extractions())
    assert engine.evidence_for("R2") == (), "undecidable 事件的 R2 不进证据"
    all_rows = [row for fid in engine.families() for row in engine.evidence_for(fid)]
    assert all(row.incident_no not in {"E004", "E005"} for row in all_rows)


# -- 上下文装配 --------------------------------------------------------------


def test_local_context_assembly():
    """装配：族信息 + 事件清单 + 证据行（文本单元/行号/原文句）+ 待补提示。"""

    engine = LocalQueryEngine(_extractions())
    context = engine.context_assembly("R1")
    assert context.rule_id == "R1"
    assert context.family_name, "条款族名（来自 rules 表）"
    assert context.basis_file and context.doc_number, "条款依据 + 文号"
    assert set(context.events) == {"E001", "E002"}
    assert len(context.evidence_rows) == 2
    for row in context.evidence_rows:
        assert row.source_line >= 1
        assert row.event_text, "证据行带事件文本单元"


def test_local_context_flags_non_decidable():
    """需模型辅助/部分不可判定的族 → 上下文标注需人工复核。"""

    engine = LocalQueryEngine([_event("E010", 2, (_factor("R2", "护理级别标识不符"),))])
    context = engine.context_assembly("R2")  # R2 需模型辅助
    assert context.missing_elements
    assert any("人工复核" in m for m in context.missing_elements)


def test_local_unknown_family_empty_context():
    """未知但非空的模式族 id → 空上下文（不报错，区别于缺键）。"""

    engine = LocalQueryEngine(_extractions())
    assert engine.evidence_for("R99") == ()
    context = engine.context_assembly("R99")
    assert context.events == ()
    assert context.evidence_rows == ()


# -- 共同接口：缺上下文键即报错，不产出半截结果 ------------------------------


def test_empty_rule_id_raises():
    engine = LocalQueryEngine(_extractions())
    with pytest.raises(QueryContextError):
        engine.evidence_for("")
    with pytest.raises(QueryContextError):
        engine.evidence_for("   ")
    with pytest.raises(QueryContextError):
        engine.context_assembly("")


def test_empty_extractions_raises_on_assembly():
    """抽取产物为空（无证据可取）→ context_assembly 报错，不产出半截结果。"""

    engine = LocalQueryEngine([])
    with pytest.raises(QueryContextError):
        engine.context_assembly("R1")


# -- 确定性 + 排序 -----------------------------------------------------------


def test_local_deterministic():
    extractions = _extractions()
    first = LocalQueryEngine(extractions)
    second = LocalQueryEngine(extractions)
    assert first.families() == second.families()
    for fid in first.families():
        assert first.evidence_for(fid) == second.evidence_for(fid)


def test_local_evidence_sorted_by_incident_and_line():
    """证据行按 (incident_no, source_line) 确定性排序。"""

    engine = LocalQueryEngine(_extractions())
    rows = engine.evidence_for("R1")
    keys = [(row.incident_no, row.source_line) for row in rows]
    assert keys == sorted(keys)


def test_local_multi_factor_event_appears_in_each_family():
    """一个事件多因素 → 在每个触及的族下都有一条证据行。"""

    engine = LocalQueryEngine(_extractions())
    # E002 触及 R1 与 R4
    r1_incidents = {row.incident_no for row in engine.evidence_for("R1")}
    r4_incidents = {row.incident_no for row in engine.evidence_for("R4")}
    assert "E002" in r1_incidents
    assert "E002" in r4_incidents
