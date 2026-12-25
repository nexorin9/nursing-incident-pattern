"""模式说明生成验收（Task 9 · 核心差异化 M4）。

覆盖：结构化输出（正例）、缺键报错（不产出半截提示词）、不可达降级
标记（不静默留空、不编造族名）、同名/高重合合并候选（不自动合并）、
schema 校验（编造条款 ID 拒收）、提示词资产版本与边界文案。
"""

from __future__ import annotations

import json

import pytest

from nursing_incident_pattern import naming
from nursing_incident_pattern.naming import (
    MERGE_CANDIDATE_JACCARD,
    PROMPT_VERSION,
    UNGENERATED_MARK,
    MergeCandidate,
    ModelUnreachableError,
    NamingBackend,
    PatternDescription,
    PatternSchemaError,
    find_merge_candidates,
    load_prompt_template,
    name_pattern,
    parse_pattern_description,
    render_pattern_description_prompt,
)

BASE_CONTEXT = {
    "pattern_id": "P001",
    "batch_ref": "2026Q1",
    "quarter": "2026年第一季度",
    "event_count": 47,
    "factors": ("R3", "R4"),
    "departments": ("心内科", "呼吸科"),
    "rule_candidates": ("R3", "R4"),
}

VALID_PAYLOAD = {
    "name": "护理级别标识与交接班记录缺失",
    "factor_sentence": "本族 47 起事件集中在护理级别标识未挂或交接班未专册记录未签字两类因素。",
    "departments": ["心内科", "呼吸科"],
    "rule_candidates": ["R3", "R4"],
    "impact_scope": "波及两个病区的季度安全分析，提示标识管理与交接班流程需整改。",
    "confidence": "high",
}


class FakeBackend:
    """测试替身（只在 tests/ 数据层）：按脚本返回固定文本或抛不可达。"""

    def __init__(self, response: str | None = None, raises: Exception | None = None):
        self.response = response
        self.raises = raises
        self.calls: list[str] = []

    def chat(self, prompt: str) -> str:
        self.calls.append(prompt)
        if self.raises is not None:
            raise self.raises
        return self.response or json.dumps(VALID_PAYLOAD, ensure_ascii=False)


# -- 结构化输出 --------------------------------------------------------------


def test_structured_output_is_complete_draft():
    backend = FakeBackend()
    result = name_pattern("P001", BASE_CONTEXT, backend)
    assert isinstance(result, PatternDescription)
    assert result.generated is True
    assert result.is_ungenerated is False
    assert result.name == VALID_PAYLOAD["name"]
    assert result.factor_sentence
    assert result.departments == ("心内科", "呼吸科")
    assert result.rule_candidates == ("R3", "R4")
    assert result.impact_scope
    assert result.confidence == "high"
    assert result.prompt_version == PROMPT_VERSION
    assert len(backend.calls) == 1


def test_prompt_contains_facts_and_boundaries():
    """提示词带上族事实，并写死「草稿/不代签/不给诊断」边界。"""

    prompt = render_pattern_description_prompt(BASE_CONTEXT)
    assert "P001" in prompt and "2026Q1" in prompt and "47" in prompt
    assert "心内科" in prompt and "呼吸科" in prompt
    assert "R3" in prompt and "R4" in prompt
    # 候选条款要带原文摘录（条款表是真源）
    assert "护理级别应当明确标识" in prompt
    assert "草稿" in prompt
    assert "不输出诊断或治疗建议" in prompt
    assert "不得编造条款 ID" in prompt
    # 渲染后不许残留占位符
    assert "$" not in prompt


def test_prompt_asset_is_versioned():
    template = load_prompt_template()
    assert f"版本 {PROMPT_VERSION}" in template
    assert naming.PROMPT_PATH.is_file()


# -- 缺键即报错 --------------------------------------------------------------


@pytest.mark.parametrize("missing_key", list(naming.REQUIRED_CONTEXT_KEYS))
def test_missing_context_key_raises_with_key_name(missing_key: str):
    context = dict(BASE_CONTEXT)
    del context[missing_key]
    with pytest.raises(KeyError) as excinfo:
        render_pattern_description_prompt(context)
    assert missing_key in str(excinfo.value), "报错必须带缺失键名"


def test_missing_key_does_not_produce_half_prompt():
    """缺键报错发生在调用模型之前——不存在「半截提示词已发出去」。"""

    context = dict(BASE_CONTEXT)
    del context["departments"]
    backend = FakeBackend()
    with pytest.raises(KeyError):
        name_pattern("P001", context, backend)
    assert backend.calls == [], "缺键时不得调用模型"


def test_unknown_rule_candidate_id_raises():
    """候选条款 ID 不在条款表 → get_rule 抛错，不静默产出。"""

    context = dict(BASE_CONTEXT, rule_candidates=("R3", "R99"))
    with pytest.raises(KeyError):
        render_pattern_description_prompt(context)


# -- 不可达降级标记 ----------------------------------------------------------


def test_unreachable_backend_marks_ungenerated():
    backend = FakeBackend(raises=ModelUnreachableError("connection refused"))
    result = name_pattern("P001", BASE_CONTEXT, backend)
    assert result.generated is False
    assert result.name == UNGENERATED_MARK
    assert "模型不可达" in result.degradation_reason
    assert result.factor_sentence == "" and result.rule_candidates == ()
    assert result.prompt_version == PROMPT_VERSION


def test_no_backend_marks_ungenerated():
    result = name_pattern("P001", BASE_CONTEXT, backend=None)
    assert result.generated is False
    assert result.name == UNGENERATED_MARK
    assert "无模型后端" in result.degradation_reason


def test_ungenerated_does_not_fabricate_name():
    """降级标记的族名就是固定文案，不是编造的「某某族」。"""

    result = name_pattern("P002", BASE_CONTEXT, backend=FakeBackend(raises=ModelUnreachableError("timeout")))
    assert result.name == UNGENERATED_MARK
    assert result.name not in ("P002", "未知族", "临时族")


# -- schema 校验 -------------------------------------------------------------


def test_non_json_response_raises_schema_error():
    with pytest.raises(PatternSchemaError):
        parse_pattern_description("我觉得这族应该叫护理安全族。", "P001")


def test_missing_field_raises_schema_error():
    payload = dict(VALID_PAYLOAD)
    del payload["factor_sentence"]
    with pytest.raises(PatternSchemaError) as excinfo:
        parse_pattern_description(json.dumps(payload, ensure_ascii=False), "P001")
    assert "factor_sentence" in str(excinfo.value)


def test_invalid_confidence_raises_schema_error():
    payload = dict(VALID_PAYLOAD, confidence="很高")
    with pytest.raises(PatternSchemaError):
        parse_pattern_description(json.dumps(payload, ensure_ascii=False), "P001")


def test_fabricated_rule_id_in_response_rejected():
    """模型编造条款 ID → 拒收（PatternSchemaError），不静默保留。"""

    payload = dict(VALID_PAYLOAD, rule_candidates=["R3", "R42"])
    with pytest.raises(PatternSchemaError):
        parse_pattern_description(json.dumps(payload, ensure_ascii=False), "P001")


def test_fenced_json_response_is_parsed():
    raw = "```json\n" + json.dumps(VALID_PAYLOAD, ensure_ascii=False) + "\n```"
    result = parse_pattern_description(raw, "P001")
    assert result.generated is True
    assert result.name == VALID_PAYLOAD["name"]


# -- 命名去重与合并候选 ------------------------------------------------------


def _desc(pattern_id: str, name: str, rules: tuple[str, ...]) -> PatternDescription:
    return PatternDescription(
        pattern_id=pattern_id,
        name=name,
        factor_sentence="",
        departments=(),
        rule_candidates=rules,
        impact_scope="",
        confidence="medium",
        generated=True,
    )


def test_same_name_produces_merge_candidate():
    descriptions = [
        _desc("P001", "护理级别标识缺失", ("R3",)),
        _desc("P002", "护理级别标识 缺失！", ("R4",)),  # 归一化后同名
    ]
    candidates = find_merge_candidates(descriptions)
    assert len(candidates) == 1
    assert isinstance(candidates[0], MergeCandidate)
    assert {candidates[0].pattern_a, candidates[0].pattern_b} == {"P001", "P002"}
    assert "相同" in candidates[0].reason


def test_high_factor_overlap_produces_merge_candidate():
    descriptions = [
        _desc("P001", "甲族", ("R3", "R4")),
        _desc("P002", "乙族", ("R3", "R4", "R5")),  # J = 2/3 ≈ 0.67 < 0.8
        _desc("P003", "丙族", ("R3", "R4")),        # J(P001,P003) = 1.0 ≥ 0.8
    ]
    candidates = find_merge_candidates(descriptions)
    pairs = {(item.pattern_a, item.pattern_b) for item in candidates}
    assert ("P001", "P003") in pairs
    assert ("P001", "P002") not in pairs, "0.67 低于阈值不应报候选"
    assert any(f"{MERGE_CANDIDATE_JACCARD}" in item.reason or "重合度" in item.reason for item in candidates)


def test_merge_candidate_does_not_auto_merge():
    """候选只进待办：两个族的描述原样保留，没有任何归属被改写。"""

    descriptions = [
        _desc("P001", "交接班记录缺失", ("R4",)),
        _desc("P002", "交接班记录缺失", ("R4",)),
    ]
    before = list(descriptions)
    candidates = find_merge_candidates(descriptions)
    assert candidates, "应给出候选"
    assert descriptions == before, "不得自动合并/改写"
    assert all(item.pattern_a != item.pattern_b for item in candidates)


def test_ungenerated_descriptions_excluded_from_dedup():
    """未生成的族没有族名可判，不参与同名判定。"""

    ungenerated = PatternDescription(
        pattern_id="P009",
        name=UNGENERATED_MARK,
        factor_sentence="",
        departments=(),
        rule_candidates=(),
        impact_scope="",
        confidence="",
        generated=False,
        degradation_reason="模型不可达",
    )
    descriptions = [ungenerated, _desc("P001", "甲族", ("R1",))]
    assert find_merge_candidates(descriptions) == []


def test_naming_backend_protocol_satisfied_by_gateway_shape():
    """FakeBackend 满足 NamingBackend 协议（Task 11 网关同形接入）。"""

    backend: NamingBackend = FakeBackend()
    assert callable(backend.chat)
