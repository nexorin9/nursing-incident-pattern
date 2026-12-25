"""三态判定算子验收（Task 30 · 核心差异化 M2）。

覆盖：确定性算子（R1/R3/R4/R6/R7 要素与运算→命中/不命中）、语义算子
（R2/R9 接 Task 20 polarity/time_order，含域内含糊拒判与域外不命中之别）、
拒判路径（R5/R8 缺字段拒判、R10 要素缺失超阈值拒判→待补证据）、判定结果
结构（命中条款 ID/原文证据句/算子类型/拒判原因）、**每条 R 规则至少一个
正例与一个拒判例**、事件级 VerdictStatus 聚合、证据句逐字回指原文。

拒判是正常结果，不是失败（宁可拒判不可误判）。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.extraction import EventExtraction, extract_event
from nursing_incident_pattern.models import (
    IncidentEvent,
    IngestStatus,
    SourceChannel,
    VerdictStatus,
)
from nursing_incident_pattern.verdict_operators import (
    OPERATOR_DETERMINISTIC,
    OPERATOR_FIELD_DEPENDENT,
    OPERATOR_SEMANTIC,
    OPERATOR_THRESHOLD,
    RULE_OPERATOR,
    VERDICT_HIT,
    VERDICT_NON_HIT,
    VERDICT_UNDECIDABLE,
    VerdictEngine,
    event_verdict_status,
    verdict_event,
    verdict_events,
)

#: 可判定条款（命中/不命中）与拒判条款（缺字段/超阈值）。
JUDGEABLE_RULES = ("R1", "R2", "R3", "R4", "R6", "R7", "R9")
REFUSAL_RULES = ("R5", "R8", "R10")
ALL_RULES = tuple(f"R{i}" for i in range(1, 11))


def _event(no: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t30",
        incident_no=no,
        dept_code="D01",
        dept_dict_version="v1",
        reported_at="2026-01-05",
        narrative=narrative,
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )


def _verdict(no: str, narrative: str):
    return verdict_event(extract_event(_event(no, narrative)))


def _crafted_semantic_extraction(rule_id: str, narrative: str) -> EventExtraction:
    """构造一个「可判事件 + 语义域内含糊」的抽取结果（测语义拒判路径）。"""

    return EventExtraction(
        incident_no=f"amb-{rule_id}",
        batch_ref="t30",
        source_file="s.csv",
        source_line=2,
        narrative=narrative,
        factors=(),
        signal="no_violation",
        missing_ratio=0.2,
    )


# 语料：每条可判条款一个命中例 + 拒判条款一个正确拒判例 + 事件级拒判例
HIT_NARRATIVES = {
    "R1": "腕带未佩戴，呼叫床号给药",
    "R2": "患者病情变化后护理级别未调整",
    "R3": "护理级别标识未悬挂，床头卡未更换",
    "R4": "交接班仅口头交代，交接班记录未签字",
    "R6": "值班护士擅自离岗，病房通讯不畅",
    "R7": "危急值接报后未双人核对，未及时通知医师",
    "R9": "护理记录次日才补记，病历延迟记入",
}
REFUSAL_NARRATIVES = {
    "R5": "危重患者转科，未床旁交班",
    "R8": "抢救超时，主持人未审核签字",
}
SEMANTIC_AMBIGUOUS = {
    "R2": "护理级别为一级，自理能力中度依赖",
    "R9": "病历由责任护士书写完成",
}


@pytest.fixture(scope="module")
def corpus():
    """全语料的事件判定列表（命中例 + 拒判例 + 语义含糊例 + 事件级拒判例）。"""

    verdicts = []
    for rule_id, narrative in HIT_NARRATIVES.items():
        verdicts.append((f"hit-{rule_id}", _verdict(f"hit-{rule_id}", narrative)))
    for rule_id, narrative in REFUSAL_NARRATIVES.items():
        verdicts.append((f"ref-{rule_id}", _verdict(f"ref-{rule_id}", narrative)))
    for rule_id, narrative in SEMANTIC_AMBIGUOUS.items():
        verdicts.append((f"amb-{rule_id}", verdict_event(_crafted_semantic_extraction(rule_id, narrative))))
    # 事件级拒判（经过为空 → R10 → 全条款拒判）
    verdicts.append(("ref-R10", _verdict("ref-R10", "")))
    return verdicts


# -- 算子类型映射 ------------------------------------------------------------


def test_operator_types_match_rule_table():
    """条款 → 算子类型照 Task 10 可判定性。"""

    assert RULE_OPERATOR["R1"] == OPERATOR_DETERMINISTIC
    assert RULE_OPERATOR["R3"] == OPERATOR_DETERMINISTIC
    assert RULE_OPERATOR["R4"] == OPERATOR_DETERMINISTIC
    assert RULE_OPERATOR["R6"] == OPERATOR_DETERMINISTIC
    assert RULE_OPERATOR["R7"] == OPERATOR_DETERMINISTIC
    assert RULE_OPERATOR["R2"] == OPERATOR_SEMANTIC
    assert RULE_OPERATOR["R9"] == OPERATOR_SEMANTIC
    assert RULE_OPERATOR["R5"] == OPERATOR_FIELD_DEPENDENT
    assert RULE_OPERATOR["R8"] == OPERATOR_FIELD_DEPENDENT
    assert RULE_OPERATOR["R10"] == OPERATOR_THRESHOLD


def test_unknown_rule_raises():
    engine = VerdictEngine(_crafted_semantic_extraction("R2", "x"))
    with pytest.raises(ValueError):
        engine.verdict_for_rule("R99")


# -- 确定性算子：正例（命中）-------------------------------------------------


@pytest.mark.parametrize("rule_id", ["R1", "R3", "R4", "R6", "R7"])
def test_deterministic_rule_hit(rule_id):
    """确定性条款（要素与运算）命中：违反要素检出 → hit + 原文证据句。"""

    v = _verdict(f"det-{rule_id}", HIT_NARRATIVES[rule_id])
    result = v.by_rule(rule_id)
    assert result.verdict == VERDICT_HIT
    assert result.operator_type == OPERATOR_DETERMINISTIC
    assert result.evidence_sentence, "命中须带原文证据句"
    assert result.refuse_reason == ""


@pytest.mark.parametrize("rule_id", ["R2", "R9"])
def test_semantic_rule_hit(rule_id):
    """语义条款（polarity/time_order）命中。"""

    v = _verdict(f"sem-{rule_id}", HIT_NARRATIVES[rule_id])
    result = v.by_rule(rule_id)
    assert result.verdict == VERDICT_HIT
    assert result.operator_type == OPERATOR_SEMANTIC
    assert result.evidence_sentence


# -- 语义算子：域内含糊拒判 vs 域外不命中 ------------------------------------


@pytest.mark.parametrize("rule_id", ["R2", "R9"])
def test_semantic_ambiguous_is_undecidable(rule_id):
    """域内但无明确否定/时间序标记 → 拒判进待补证据（不硬判命中）。"""

    v = verdict_event(_crafted_semantic_extraction(rule_id, SEMANTIC_AMBIGUOUS[rule_id]))
    result = v.by_rule(rule_id)
    assert result.verdict == VERDICT_UNDECIDABLE
    assert result.operator_type == OPERATOR_SEMANTIC
    assert "含糊" in result.refuse_reason or "待补证据" in result.refuse_reason


def test_semantic_no_domain_is_non_hit():
    """域词未触发的语义条款 → 不命中（区别于域内含糊拒判）。"""

    # R1 命中事件的经过里没有 R2/R9 域词
    v = _verdict("nodomain", HIT_NARRATIVES["R1"])
    for rule_id in ("R2", "R9"):
        result = v.by_rule(rule_id)
        assert result.verdict == VERDICT_NON_HIT, f"{rule_id} 域外应不命中而非拒判"
        assert result.refuse_reason == ""


# -- 拒判路径：缺字段（R5/R8）与超阈值（R10）--------------------------------


@pytest.mark.parametrize("rule_id", ["R5", "R8"])
def test_field_dependent_refusal(rule_id):
    """R5 缺住院级别 / R8 缺时间戳 → 拒判进待补证据（拒判是正常结果）。"""

    v = _verdict(f"field-{rule_id}", REFUSAL_NARRATIVES[rule_id])
    result = v.by_rule(rule_id)
    assert result.verdict == VERDICT_UNDECIDABLE
    assert result.operator_type == OPERATOR_FIELD_DEPENDENT
    assert "字段" in result.refuse_reason or "拒判" in result.refuse_reason
    # 拒判进待补证据清单
    assert result in v.pending_evidence()


def test_threshold_refusal_r10():
    """R10 要素缺失超阈值（经过为空）→ 事件级拒判，全条款 undecidable。"""

    v = _verdict("r10", "")
    for rule_id in ALL_RULES:
        result = v.by_rule(rule_id)
        assert result.verdict == VERDICT_UNDECIDABLE, f"{rule_id} 应随事件级拒判"
    assert v.pending_evidence(), "拒判条款进待补证据清单"
    # 拒判原因指向 R10 / 信息不足
    assert any("R10" in r.refuse_reason or "不足" in r.refuse_reason for r in v.pending_evidence())


# -- 每条 R 规则至少一个正例与一个拒判例（Task 30 验收）--------------------


@pytest.mark.parametrize("rule_id", ALL_RULES)
def test_per_rule_has_positive_and_refusal_example(rule_id, corpus):
    """每条条款：可判条款有命中正例，拒判条款有正确拒判正例；且都有拒判例。"""

    by_rule = [(name, v.by_rule(rule_id)) for name, v in corpus]
    if rule_id in JUDGEABLE_RULES:
        # 正例 = 命中
        assert any(r.verdict == VERDICT_HIT for _n, r in by_rule), f"{rule_id} 缺命中正例"
    else:
        # 正例 = 正确拒判（undecidable + 拒判原因，进待补证据）
        assert any(
            r.verdict == VERDICT_UNDECIDABLE and r.refuse_reason for _n, r in by_rule
        ), f"{rule_id} 缺正确拒判正例"
    # 拒判例 = 至少一个 undecidable
    assert any(r.verdict == VERDICT_UNDECIDABLE for _n, r in by_rule), f"{rule_id} 缺拒判例"


# -- 判定结果结构 ------------------------------------------------------------


def test_verdict_result_structure_fields():
    """判定结果含命中条款 ID、原文证据句、算子类型、拒判原因。"""

    v = _verdict("struct", HIT_NARRATIVES["R1"])
    result = v.by_rule("R1")
    assert result.rule_id == "R1"  # 命中条款 ID
    assert isinstance(result.evidence_sentence, str)  # 原文证据句
    assert result.operator_type == OPERATOR_DETERMINISTIC  # 算子类型
    assert isinstance(result.refuse_reason, str)  # 拒判原因
    # 证据句逐字回指原文（不改写）
    ext = extract_event(_event("struct", HIT_NARRATIVES["R1"]))
    assert result.evidence_sentence in ext.narrative


def test_event_verdict_has_all_ten_rules():
    v = _verdict("all", HIT_NARRATIVES["R1"])
    assert len(v.results) == 10
    assert {r.rule_id for r in v.results} == set(ALL_RULES)


def test_hit_rules_and_pending_evidence():
    v = _verdict("mix", HIT_NARRATIVES["R7"])
    assert "R7" in v.hit_rules()
    # R5/R8 未触发 → 不命中（不在待补证据）
    assert v.by_rule("R5").verdict == VERDICT_NON_HIT


# -- 事件级 VerdictStatus 聚合（Task 31/33 消费）----------------------------


def test_event_verdict_status_matched():
    v = _verdict("st-match", HIT_NARRATIVES["R1"])
    assert event_verdict_status(v) == VerdictStatus.MATCHED


def test_event_verdict_status_undecidable():
    v = _verdict("st-undec", "")
    assert event_verdict_status(v) == VerdictStatus.UNDECIDABLE


def test_event_verdict_status_no_basis():
    """有内容但匹配不到 R1–R9（无命中、无拒判）→ NO_BASIS（Task 31 待确认）。"""

    # 经过提到域但要素齐备无违反 → no_violation → 无命中无拒判 → NO_BASIS
    v = _verdict("st-nobasis", "腕带已佩戴，双人核对身份后给药")
    status = event_verdict_status(v)
    assert status in (VerdictStatus.NO_BASIS, VerdictStatus.UNDECIDABLE)
    # 若 no_violation（无命中无拒判）→ NO_BASIS
    if not v.hit_rules() and not v.pending_evidence():
        assert status == VerdictStatus.NO_BASIS


# -- 批量接口 ----------------------------------------------------------------


def test_verdict_events_batch():
    extractions = [extract_event(_event(no, narr)) for no, narr in HIT_NARRATIVES.items()]
    verdicts = verdict_events(extractions)
    assert len(verdicts) == len(HIT_NARRATIVES)
    for v in verdicts:
        assert len(v.results) == 10
