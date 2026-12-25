"""错误语义 + 审计元数据 + 模型不可达降级验收（Task 44 · 核心差异化 M8）。

覆盖：**五类错误分类**（timeout/connection/http_4xx 不重试/http_5xx 重试/
schema_invalid）、重试策略、**可审计调用元数据无明文密钥**（模型名/耗时/
重试/缓存命中/限流等待/批次与族 id）、**模型不可达降级**（确定性基线出
候选簇/事件计数/科室归集/可判定条款 R1/R3/R4/R6/R7，命名与说明标「未生成
（模型不可达）」）、**状态停 draft 不推进**、顶栏红条提示、审计/日志无明文
密钥。
"""

from __future__ import annotations

import json

import httpx
import pytest

from nursing_incident_pattern.errors import (
    ModelAuthError,
    ModelRateLimitedError,
    ModelSchemaError,
    ModelUnreachableError,
)
from nursing_incident_pattern.gateway.degradation import (
    DETERMINABLE_CLAUSES,
    ERROR_CONNECTION,
    ERROR_HTTP_4XX,
    ERROR_HTTP_5XX,
    ERROR_SCHEMA_INVALID,
    ERROR_TIMEOUT,
    NOT_GENERATED,
    RETRYABLE_ERRORS,
    CallMetadata,
    classify_error,
    degrade_on_unreachable,
    is_retryable,
)
from nursing_incident_pattern.models import (
    IncidentEvent,
    IngestStatus,
    SourceChannel,
    VerdictStatus,
)
from nursing_incident_pattern.state import PatternState, PatternStateMachine


def _event(no: str, dept: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t44", incident_no=no, dept_code=dept, dept_dict_version="v1",
        reported_at="2026-01-05", narrative=narrative, source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://qc.hospital.local/v1/chat/completions")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


# -- 五类错误分类 ------------------------------------------------------------


def test_classify_timeout():
    assert classify_error(httpx.ConnectTimeout("t")) == ERROR_TIMEOUT
    assert classify_error(httpx.ReadTimeout("t")) == ERROR_TIMEOUT


def test_classify_connection():
    assert classify_error(httpx.ConnectError("c")) == ERROR_CONNECTION


def test_classify_http_5xx():
    assert classify_error(_status_error(500)) == ERROR_HTTP_5XX
    assert classify_error(_status_error(503)) == ERROR_HTTP_5XX


def test_classify_http_4xx():
    assert classify_error(_status_error(404)) == ERROR_HTTP_4XX
    assert classify_error(ModelAuthError("401")) == ERROR_HTTP_4XX
    assert classify_error(ModelRateLimitedError("429")) == ERROR_HTTP_4XX


def test_classify_schema_invalid():
    assert classify_error(ModelSchemaError("bad schema")) == ERROR_SCHEMA_INVALID
    assert classify_error(json.JSONDecodeError("x", "doc", 0)) == ERROR_SCHEMA_INVALID


def test_classify_unreachable_no_cause_defaults_connection():
    """ModelUnreachableError 无 cause → 默认 connection（可重试）。"""

    assert classify_error(ModelUnreachableError("unreachable")) == ERROR_CONNECTION


def test_classify_unreachable_with_cause():
    """ModelUnreachableError 按 cause 细分（超时 cause → timeout）。"""

    exc = ModelUnreachableError("unreachable")
    exc.__cause__ = httpx.ConnectTimeout("t")
    assert classify_error(exc) == ERROR_TIMEOUT


def test_five_error_types_are_distinct():
    """五类错误语义齐备且互异。"""

    types = {ERROR_TIMEOUT, ERROR_CONNECTION, ERROR_HTTP_4XX, ERROR_HTTP_5XX, ERROR_SCHEMA_INVALID}
    assert len(types) == 5
    assert types == {"timeout", "connection", "http_4xx", "http_5xx", "schema_invalid"}


# -- 重试策略 ----------------------------------------------------------------


def test_retryable_policy():
    """5xx/超时/连接可重试；4xx/schema 不重试（直接失败记原因）。"""

    assert is_retryable(ERROR_HTTP_5XX) is True
    assert is_retryable(ERROR_TIMEOUT) is True
    assert is_retryable(ERROR_CONNECTION) is True
    assert is_retryable(ERROR_HTTP_4XX) is False, "4xx 不重试"
    assert is_retryable(ERROR_SCHEMA_INVALID) is False, "schema 不重试"
    assert RETRYABLE_ERRORS == {ERROR_TIMEOUT, ERROR_CONNECTION, ERROR_HTTP_5XX}


# -- 可审计调用元数据（无明文密钥）------------------------------------------


def test_call_metadata_audit_fields_complete():
    """审计元数据含模型名/耗时/重试/缓存命中/限流等待/批次与族 id/错误类型。"""

    meta = CallMetadata(
        model_name="qwen2.5-72b", purpose="naming", batch_ref="2026Q1", pattern_id="PAT-R1-001",
        latency_ms=1234.5, retries=2, cache_hit=False, rate_limit_wait=0.5, error_type=ERROR_HTTP_5XX,
    )
    audit = meta.to_audit_dict()
    assert audit["model"] == "qwen2.5-72b"
    assert audit["purpose"] == "naming"
    assert audit["batch_ref"] == "2026Q1"
    assert audit["pattern_id"] == "PAT-R1-001"
    assert audit["latency_ms"] == 1234.5
    assert audit["retries"] == 2
    assert audit["cache_hit"] is False
    assert audit["rate_limit_wait"] == 0.5
    assert audit["error_type"] == ERROR_HTTP_5XX


def test_call_metadata_no_plaintext_secret():
    """审计字典与 model_calls 行**不含明文密钥**（凭据只进请求头）。"""

    meta = CallMetadata(model_name="m", purpose="chat", batch_ref="b", pattern_id="p")
    audit = meta.to_audit_dict()
    row = meta.to_model_call_row(namespace="batch:2026Q1")
    serialized = json.dumps(audit, ensure_ascii=False) + row["metadata_json"]
    low = serialized.lower()
    for secret_kw in ("api_key", "apikey", "token", "secret", "bearer", "password"):
        assert secret_kw not in low, f"审计面泄漏密钥字段 {secret_kw}"
    # model_calls 行字段映射正确
    assert row["namespace"] == "batch:2026Q1"
    assert row["model"] == "m"
    assert row["batch_ref"] == "b"
    assert row["pattern_id"] == "p"


def test_audit_log_no_secret_even_with_key_present(caplog):
    """即便网关持有密钥，审计/日志面也检索不到明文（CallMetadata 不收录密钥）。"""

    import logging

    secret = "sk-SECRET-PLAINTOKEN-999"
    meta = CallMetadata(model_name="m", purpose="naming", batch_ref="b", pattern_id="p")
    with caplog.at_level(logging.INFO):
        audit_json = json.dumps(meta.to_audit_dict(), ensure_ascii=False)
        logging.getLogger("nursing_incident_pattern.audit").info("审计元数据落库：%s", audit_json)
    assert secret not in caplog.text
    assert secret not in audit_json
    # CallMetadata 根本没有密钥字段
    assert "api_key" not in meta.to_audit_dict()


# -- 模型不可达降级 ----------------------------------------------------------


def test_degrade_deterministic_baseline():
    """降级确定性基线：候选簇 + 事件计数 + 科室归集 + 可判定条款。"""

    events = [
        _event("E1", "D01", "腕带未佩戴，呼叫床号给药"),  # R1 命中
        _event("E2", "D02", "交接班仅口头交代，记录未签字"),  # R4 命中
        _event("E3", "D01", ""),  # 空经过 → 拒判
    ]
    result = degrade_on_unreachable(events)
    # 事件计数 + 科室归集
    assert result.event_count == 3
    assert result.dept_aggregation == {"D01": 2, "D02": 1}
    # 可判定条款（R1/R3/R4/R6/R7 中命中的）
    assert "R1" in result.determinable_clauses
    assert "R4" in result.determinable_clauses
    assert set(result.determinable_clauses) <= set(DETERMINABLE_CLAUSES)
    # 候选簇（确定性聚类，无模型）
    assert isinstance(result.candidate_clusters, tuple)


def test_degrade_naming_description_not_generated():
    """命名与说明标「未生成（模型不可达）」。"""

    result = degrade_on_unreachable([_event("E1", "D01", "腕带未佩戴")])
    assert result.naming_status == NOT_GENERATED == "未生成（模型不可达）"
    assert result.description_status == NOT_GENERATED


def test_degrade_state_stays_draft_not_advanced():
    """**状态停 draft 不推进**（机器/模型产出的唯一允许状态，与 Task 12 同纪律）。"""

    result = degrade_on_unreachable([_event("E1", "D01", "腕带未佩戴")])
    assert result.state == PatternState.DRAFT.value == "draft"
    # 状态机联动：新建模式族落 draft；降级输出状态与之一致，不推进
    sm = PatternStateMachine()
    created = sm.create("PAT-DG-001")
    assert created == PatternState.DRAFT
    assert result.state == created.value, "降级不越过 draft"
    # 降级不触发任何状态迁移（仍 draft，非 pending_review/confirmed）
    assert result.state != PatternState.PENDING_REVIEW.value
    assert result.state != PatternState.CONFIRMED.value


def test_degrade_topbar_alert():
    """窗口顶栏红条提示（level=error + 降级说明）。"""

    result = degrade_on_unreachable([_event("E1", "D01", "腕带未佩戴")])
    alert = result.topbar_alert
    assert alert["level"] == "error"
    assert "模型不可达" in alert["message"] or "降级" in alert["message"]
    assert "draft" in alert["message"], "提示状态停 draft 不推进"


def test_degrade_does_not_silently_modify_data():
    """降级不静默改数据：原始事件经过不被改写（只读基线）。"""

    events = [_event("E1", "D01", "腕带未佩戴，呼叫床号给药")]
    original_narrative = events[0].narrative
    result = degrade_on_unreachable(events)
    assert events[0].narrative == original_narrative, "事件经过未被改写"
    assert result.event_count == 1


def test_degrade_empty_events():
    """空批次降级不崩（事件计数 0、无候选簇、状态 draft）。"""

    result = degrade_on_unreachable([])
    assert result.event_count == 0
    assert result.candidate_clusters == ()
    assert result.state == "draft"
    assert result.naming_status == NOT_GENERATED


def test_determinable_clauses_constant():
    """可判定条款集 = R1/R3/R4/R6/R7（确定性算子，无需模型）。"""

    assert DETERMINABLE_CLAUSES == ("R1", "R3", "R4", "R6", "R7")
