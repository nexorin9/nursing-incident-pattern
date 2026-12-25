"""全局检索验收（Task 29 · 核心差异化 M4 · global 路）。

覆盖：整批 map-reduce 归并、map 阶段带评分中间点、**每个 top 模式回指
簇内事件编号**、模型不可达/不合 schema 降级确定性打分、未接入标注、
**共同接口——缺上下文键即报错不产出半截结果**、确定性、map 提示词与
返回解析。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.errors import ModelSchemaError, ModelUnreachableError
from nursing_incident_pattern.global_query import (
    FamilySummary,
    GlobalQueryEngine,
    QueryContextError,
    _build_map_prompt,
    _parse_map_response,
)


class _FakeGateway:
    """返回固定 {score, summary} 的模型替身（只在 tests/ 数据层）。"""

    def __init__(self, score: float = 0.8, summary: str = "中间摘要"):
        self._score = score
        self._summary = summary
        self.calls: list[str] = []

    def chat(self, prompt: str) -> str:
        self.calls.append(prompt)
        return f'{{"score": {self._score}, "summary": "{self._summary}"}}'


class _UnreachableGateway:
    def chat(self, prompt: str) -> str:
        raise ModelUnreachableError("模型服务不可达（测试）")


class _BadSchemaGateway:
    def chat(self, prompt: str) -> str:
        return "这不是 JSON"


def _families() -> list[FamilySummary]:
    return [
        FamilySummary("R1", "身份查对缺失", event_count=3, dept_count=2,
                      factor_sentence="未执行双人核对", event_ids=("E001", "E002", "E003")),
        FamilySummary("R4", "交接班遗漏", event_count=2, dept_count=1,
                      factor_sentence="接班未核查", event_ids=("E002", "E004")),
        FamilySummary("R7", "危急值未及时报告", event_count=1, dept_count=1,
                      factor_sentence="危急值延迟", event_ids=("E005",)),
    ]


# -- map-reduce + 中间点分数 + top 模式回指事件 ------------------------------


def test_global_query_map_reduce_with_model():
    gateway = _FakeGateway(score=0.9)
    engine = GlobalQueryEngine(backend=gateway, top_n=2)
    result = engine.query("本季度最集中的模式及关系？", _families())
    # map 阶段：每族一个带评分中间点
    assert len(result.intermediate_points) == 3
    for point in result.intermediate_points:
        assert 0.0 <= point.score <= 1.0
        assert point.source == "model"
        assert point.rule_id and point.summary
    assert result.degraded is False
    assert result.model_status == "可达"
    assert len(gateway.calls) == 3, "map 阶段每族调一次模型"


def test_top_pattern_references_cluster_event_ids():
    """每个 top 模式可回指簇内事件编号（中间点带 event_ids + 答案可核对）。"""

    engine = GlobalQueryEngine(backend=_FakeGateway(score=0.9), top_n=3)
    result = engine.query("问题？", _families())
    by_rule = {p.rule_id: p for p in result.intermediate_points}
    # 中间点携带簇内事件编号
    assert by_rule["R1"].event_ids == ("E001", "E002", "E003")
    assert by_rule["R4"].event_ids == ("E002", "E004")
    # reduce 答案里 top 模式回指事件编号（可核对凭什么说它集中）
    assert "E001" in result.answer or "回指簇内事件" in result.answer
    assert "回指簇内事件" in result.answer


def test_global_query_top_n_limits_answer():
    engine = GlobalQueryEngine(backend=_FakeGateway(), top_n=2)
    result = engine.query("问题？", _families())
    listed = [line for line in result.answer.splitlines() if line[:1].isdigit()]
    assert len(listed) <= 2


# -- 降级路径（ai_role=core）------------------------------------------------


def test_global_query_degrades_when_unreachable():
    """模型不可达 → 降级确定性打分，degraded=True，状态标注，不抛错。"""

    engine = GlobalQueryEngine(backend=_UnreachableGateway())
    result = engine.query("问题？", _families())
    assert result.degraded is True
    assert "不可达" in result.model_status
    for point in result.intermediate_points:
        assert point.source == "deterministic"
        assert 0.0 <= point.score <= 1.0
        assert point.event_ids, "降级中间点仍带事件编号（回指不丢）"
    assert result.answer


def test_global_query_degrades_on_bad_schema():
    engine = GlobalQueryEngine(backend=_BadSchemaGateway())
    result = engine.query("问题？", _families())
    assert result.degraded is True
    assert all(point.source == "deterministic" for point in result.intermediate_points)


def test_global_query_no_backend_marked_unconnected():
    """无后端（未接入模型）→ model_status=未接入，确定性打分，degraded=False。"""

    engine = GlobalQueryEngine(backend=None)
    result = engine.query("问题？", _families())
    assert result.model_status == "未接入"
    assert result.degraded is False
    assert all(point.source == "deterministic" for point in result.intermediate_points)


def test_deterministic_score_favors_concentration():
    """确定性打分：事件数多的族分数不低于事件数少的族（集中度信号）。"""

    engine = GlobalQueryEngine(backend=None)
    result = engine.query("本季度最集中的模式？", _families())
    by_rule = {p.rule_id: p for p in result.intermediate_points}
    assert by_rule["R1"].score >= by_rule["R7"].score  # R1 事件 3 > R7 事件 1


# -- 共同接口：缺上下文键即报错，不产出半截结果 ------------------------------


def test_empty_question_raises():
    engine = GlobalQueryEngine(backend=None)
    with pytest.raises(QueryContextError):
        engine.query("", _families())
    with pytest.raises(QueryContextError):
        engine.query("   ", _families())


def test_empty_families_raises():
    engine = GlobalQueryEngine(backend=None)
    with pytest.raises(QueryContextError):
        engine.query("问题？", [])


def test_event_count_without_ids_raises():
    """事件数非零却无事件编号（top 模式无法回指）→ 报错，不产出半截结果。"""

    engine = GlobalQueryEngine(backend=None)
    broken = [FamilySummary("R1", "身份查对缺失", event_count=5, dept_count=2, event_ids=())]
    with pytest.raises(QueryContextError):
        engine.query("问题？", broken)


def test_empty_rule_id_raises():
    engine = GlobalQueryEngine(backend=None)
    broken = [FamilySummary("", "空族", event_count=1, dept_count=1, event_ids=("E1",))]
    with pytest.raises(QueryContextError):
        engine.query("问题？", broken)


def test_negative_event_count_raises():
    engine = GlobalQueryEngine(backend=None)
    broken = [FamilySummary("R1", "族", event_count=-1, dept_count=0, event_ids=())]
    with pytest.raises(QueryContextError):
        engine.query("问题？", broken)


# -- 确定性 + 提示词 + 解析 --------------------------------------------------


def test_global_query_deterministic():
    engine = GlobalQueryEngine(backend=None)
    first = engine.query("问题？", _families())
    second = engine.query("问题？", _families())
    assert first.answer == second.answer
    assert [p.score for p in first.intermediate_points] == [p.score for p in second.intermediate_points]


def test_map_prompt_includes_family_info():
    prompt = _build_map_prompt("本季度问题？", _families()[0])
    assert "本季度问题？" in prompt
    assert "R1" in prompt
    assert "身份查对缺失" in prompt
    assert "3" in prompt  # 事件数
    assert "JSON" in prompt


def test_parse_map_response_rejects_non_json():
    with pytest.raises(ModelSchemaError):
        _parse_map_response("完全不是 JSON")


def test_parse_map_response_rejects_out_of_range():
    with pytest.raises(ModelSchemaError):
        _parse_map_response('{"score": 1.5, "summary": "x"}')


def test_parse_map_response_rejects_missing_score():
    with pytest.raises(ModelSchemaError):
        _parse_map_response('{"summary": "x"}')
