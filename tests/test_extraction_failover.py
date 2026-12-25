"""抽取失败分流验收（Task 19 · 核心差异化）。

覆盖：schema 校验四分类（缺字段/类型错/枚举越界/要素为空）、结构错重试
一次后成功、两次失败转人工待办、网络错不重试走降级、失败不静默丢弃
（计数 + 待补证据清单）、绝不静默填空（空要素被拦下而非补默认）、绝不
改写原文（证据句非逐字子串被拦）。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.errors import ModelUnreachableError
from nursing_incident_pattern.extraction_failover import (
    ERR_EMPTY_ELEMENT,
    ERR_ENUM_OUT_OF_RANGE,
    ERR_MISSING_FIELD,
    ERR_TYPE_ERROR,
    BatchFailoverSummary,
    extract_batch_with_failover,
    extract_with_failover,
    validate_extraction_result,
)

NARRATIVE = "护士以床号核对身份后发药，未使用两种查对方式。"


def _valid_payload(narrative: str = NARRATIVE) -> dict:
    return {
        "factors": [
            {
                "factor": "身份查对方式",
                "rule_id": "R1",
                "elements_missing": ["身份查对"],
                "elements_present": [],
                "evidence_sentence": narrative,
                "source_line": 3,
                "decidability": "可判定",
            }
        ]
    }


# -- schema 校验四分类 --------------------------------------------------------


def test_valid_payload_passes():
    validation = validate_extraction_result(_valid_payload(), narrative=NARRATIVE)
    assert validation.valid
    assert validation.errors == ()


def test_missing_field_category():
    payload = _valid_payload()
    del payload["factors"][0]["rule_id"]
    validation = validate_extraction_result(payload)
    assert not validation.valid
    assert ERR_MISSING_FIELD in validation.categories
    assert any("rule_id" in e.field_path for e in validation.errors)


def test_type_error_category():
    payload = _valid_payload()
    payload["factors"][0]["source_line"] = "3"  # 字符串而非整数
    validation = validate_extraction_result(payload)
    assert not validation.valid
    assert ERR_TYPE_ERROR in validation.categories


def test_enum_out_of_range_category():
    payload = _valid_payload()
    payload["factors"][0]["rule_id"] = "R99"  # 不在条款表
    payload["factors"][0]["decidability"] = "也许"  # 不在三态
    validation = validate_extraction_result(payload)
    assert not validation.valid
    assert ERR_ENUM_OUT_OF_RANGE in validation.categories


def test_empty_element_category():
    payload = _valid_payload()
    payload["factors"][0]["evidence_sentence"] = "  "  # 空证据句
    payload["factors"][0]["elements_missing"] = []
    payload["factors"][0]["elements_present"] = []  # 要素均空
    validation = validate_extraction_result(payload)
    assert not validation.valid
    assert ERR_EMPTY_ELEMENT in validation.categories


def test_top_level_not_object():
    validation = validate_extraction_result(["not", "a", "dict"])
    assert not validation.valid
    assert ERR_TYPE_ERROR in validation.categories


def test_missing_factors_key():
    validation = validate_extraction_result({})
    assert not validation.valid
    assert ERR_MISSING_FIELD in validation.categories


# -- 绝不改写原文（证据句逐字校验）------------------------------------------


def test_evidence_must_be_verbatim_substring():
    payload = _valid_payload()
    payload["factors"][0]["evidence_sentence"] = "护士用床号核对了身份"  # 改写过的「证据句」
    validation = validate_extraction_result(payload, narrative=NARRATIVE)
    assert not validation.valid
    assert any("逐字子串" in e.detail for e in validation.errors), "改写原文应被拦下"


def test_evidence_verbatim_passes():
    payload = _valid_payload()  # evidence_sentence == NARRATIVE 的子串
    validation = validate_extraction_result(payload, narrative=NARRATIVE)
    assert validation.valid


# -- 重试一次 → 人工待办 ------------------------------------------------------


def test_schema_error_retries_then_succeeds():
    """结构错重试一次后成功 → retried_ok，attempts=2。"""

    calls = {"n": 0}

    def flaky_extract():
        calls["n"] += 1
        if calls["n"] == 1:
            return {"factors": [{"rule_id": "R1"}]}  # 缺字段 → schema_invalid
        return _valid_payload()

    outcome = extract_with_failover(flaky_extract, "E1", narrative=NARRATIVE, max_retries=1)
    assert outcome.status == "retried_ok"
    assert outcome.attempts == 2
    assert calls["n"] == 2
    assert outcome.payload == _valid_payload()


def test_two_failures_go_to_manual_todo():
    """两次都结构错 → manual_todo，errors 落清单，attempts=2（不无限重试）。"""

    calls = {"n": 0}

    def always_bad():
        calls["n"] += 1
        payload = _valid_payload()
        payload["factors"][0]["rule_id"] = "R99"  # 字段齐但条款 ID 越界
        return payload

    outcome = extract_with_failover(always_bad, "E2", narrative=NARRATIVE, max_retries=1)
    assert outcome.status == "manual_todo"
    assert outcome.attempts == 2, "max_retries=1 → 共 2 次尝试"
    assert calls["n"] == 2
    assert outcome.errors, "manual_todo 必须带分类错误"
    assert ERR_ENUM_OUT_OF_RANGE in {e.category for e in outcome.errors}


def test_network_error_not_retried():
    """网络错（ModelUnreachableError）不重试 → unreachable（走降级，不空转）。"""

    calls = {"n": 0}

    def unreachable():
        calls["n"] += 1
        raise ModelUnreachableError("connection refused")

    outcome = extract_with_failover(unreachable, "E3", narrative=NARRATIVE, max_retries=1)
    assert outcome.status == "unreachable"
    assert calls["n"] == 1, "网络错只调一次，不重试"
    assert outcome.attempts == 1


def test_first_try_ok_no_retry():
    outcome = extract_with_failover(lambda: _valid_payload(), "E4", narrative=NARRATIVE, max_retries=1)
    assert outcome.status == "ok"
    assert outcome.attempts == 1


# -- 绝不静默填空 / 不静默丢弃 ------------------------------------------------


def test_empty_elements_not_filled_with_defaults():
    """要素为空被拦下转人工待办，而不是用空值/默认值填补后放行。"""

    def empty_elements():
        payload = _valid_payload()
        payload["factors"][0]["elements_missing"] = []
        payload["factors"][0]["elements_present"] = []
        return payload

    outcome = extract_with_failover(empty_elements, "E5", narrative=NARRATIVE, max_retries=1)
    assert outcome.status == "manual_todo", "空要素应转人工待办而非填空放行"
    assert any(e.category == ERR_EMPTY_ELEMENT for e in outcome.errors)


def test_failures_counted_and_listed_not_dropped():
    """失败计数 + 待补证据清单：失败样本不静默丢弃。"""

    def good():
        return _valid_payload()

    def bad():
        return {"factors": [{"rule_id": "R1"}]}  # 缺字段

    narratives = [("E-good", NARRATIVE), ("E-bad", NARRATIVE), ("E-bad2", NARRATIVE)]
    fns = [good, bad, bad]
    outcomes, summary = extract_batch_with_failover(narratives, fns, max_retries=1)

    assert summary.failed_extract_count == 2, "两条结构错应计数"
    assert summary.pending_evidence == ["E-bad", "E-bad2"], "待补证据清单可见"
    assert summary.ok_count == 1
    assert len(outcomes) == 3, "逐事件结果不丢"
    # 失败计数与清单条数相等（Task 19 验收）
    assert summary.failed_extract_count == len(summary.pending_evidence)


def test_batch_summary_meta_view():
    summary = BatchFailoverSummary(failed_extract_count=2, pending_evidence=["a", "b"], unreachable_count=1, ok_count=5)
    meta = summary.as_meta()
    assert meta["failed_extract_count"] == 2
    assert meta["unreachable_count"] == 1
    assert "pending_evidence" not in meta  # meta 只放计数，清单单独落盘


def test_batch_length_mismatch_raises():
    with pytest.raises(ValueError):
        extract_batch_with_failover([("E1", NARRATIVE)], [lambda: _valid_payload(), lambda: _valid_payload()])


def test_original_narrative_never_modified():
    """抽取分流不改写事件原文（narrative 原样传入校验，结果不含改写）。"""

    original = NARRATIVE
    outcome = extract_with_failover(lambda: _valid_payload(), "E6", narrative=original, max_retries=1)
    assert outcome.status == "ok"
    # 原文未被改动
    assert original == NARRATIVE
    # 证据句是原文子串（未被改写）
    assert outcome.payload["factors"][0]["evidence_sentence"] in original
