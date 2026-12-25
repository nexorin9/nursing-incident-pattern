"""A4 写回契约测试（Task 39 · 核心差异化 M6）。

用本地协议替身（tests/fake_servers/writeback_server.py，httpx.MockTransport
脚本化，**只出现在 tests/ 数据层，不是最终对接面**）验证四种响应的处理
路径与落库状态：

* **200** → written_back，落库（WritebackStore 存一份报告）；
* **409** → idempotent_hit 幂等命中不重发（client 只调一次）；
* **422** → rejected 落库状态「驳回」并**保留原 body**（不落报告，待人工）；
* **5xx** → 指数退避 ≤3 超次落 pending_writeback + 顶栏告警（不落报告，待重试）；
* **超时** → 同 5xx 口径退避超次落 pending_writeback；
* **401/403** → 凭据显式报错不重试。

请求头/体逐字段经替身记录断言（URL / Authorization / Idempotency-Key /
spec 2.3 body）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "tests"))

from fake_servers.writeback_server import (  # noqa: E402
    auth_error_response,
    idempotent_conflict_response,
    scripted_writeback_transport,
    server_error_response,
    validation_rejected_response,
    written_back_response,
)
from nursing_incident_pattern.models import ErrorCode  # noqa: E402
from nursing_incident_pattern.writeback import (  # noqa: E402
    STATUS_IDEMPOTENT_HIT,
    STATUS_PENDING_WRITEBACK,
    STATUS_REJECTED,
    STATUS_WRITTEN_BACK,
    WRITEBACK_PATH,
    EvidenceRowPayload,
    WritebackClient,
    WritebackCoordinator,
    WritebackRequest,
    WritebackStore,
    idempotency_key,
)

BASE_URL = "https://qc.hospital.local"
TOKEN = "fake-token"


def _request(batch_ref: str = "2026Q1", pattern_id: str = "PAT-R1-001") -> WritebackRequest:
    return WritebackRequest(
        batch_ref=batch_ref,
        pattern_id=pattern_id,
        pattern_fid="PF-abc123",
        pattern_name="身份查对缺失族",
        involved_departments=("心内科",),
        event_count=3,
        evidence_rows=(EvidenceRowPayload("E001", 2, "以床号核对身份"),),
        rule_refs=("R1",),
        reviewer="护理部主任",
        reviewed_at="2026-03-01T10:00:00",
    )


def _client(responses, **kwargs) -> tuple[WritebackClient, list, list, list]:
    record: list[httpx.Request] = []
    bodies: list[dict] = []
    headers: list[dict] = []
    transport = scripted_writeback_transport(responses, record, bodies, headers)
    client = WritebackClient(BASE_URL, TOKEN, client=httpx.Client(transport=transport), **kwargs)
    return client, record, bodies, headers


# -- 200 写回成功 + 落库 -----------------------------------------------------


def test_200_written_back_and_stored():
    client, record, bodies, headers = _client([written_back_response()])
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)
    result = coordinator.write_back(_request())
    assert result.status == STATUS_WRITTEN_BACK
    assert result.http_status == 200
    # 落库：报告唯一
    assert store.report_count() == 1
    assert store.get("2026Q1", "PAT-R1-001") is not None


def test_request_recorded_fields():
    """替身记录的请求：URL + Authorization + Idempotency-Key + spec 2.3 body。"""

    client, record, bodies, headers = _client([written_back_response()])
    client.write_back(_request())
    assert len(record) == 1
    assert record[0].url.path == WRITEBACK_PATH
    req_headers = {k.lower(): v for k, v in record[0].headers.items()}
    assert req_headers["authorization"] == f"Bearer {TOKEN}"
    assert req_headers["idempotency-key"] == idempotency_key("2026Q1", "PAT-R1-001")
    body = bodies[0]
    assert body["batch_ref"] == "2026Q1"
    assert body["pattern_id"] == "PAT-R1-001"
    assert body["evidence_rows"][0]["source_line"] == 2


# -- 409 幂等命中不重发 ------------------------------------------------------


def test_409_idempotent_hit_no_resend():
    client, record, _bodies, _headers = _client([idempotent_conflict_response()])
    result = client.write_back(_request())
    assert result.status == STATUS_IDEMPOTENT_HIT
    assert result.error_code == ErrorCode.DUPLICATE_IDEMPOTENCY.value
    assert len(record) == 1, "409 不重发（只调一次）"


# -- 422 落 rejected 保留原 body --------------------------------------------


def test_422_rejected_preserves_body():
    client, _record, _bodies, _headers = _client([validation_rejected_response(["evidence_rows"])])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.http_status == 422
    assert result.error_code == ErrorCode.VALIDATION_REJECTED.value
    # 保留原 body（供人工核对缺哪字段）
    assert result.body["error"] == "validation_failed"
    assert result.body["missing_fields"] == ["evidence_rows"]


def test_422_not_stored():
    """422 驳回不落库（待人工补字段后重投）。"""

    client, _r, _b, _h = _client([validation_rejected_response()])
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)
    result = coordinator.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert store.report_count() == 0, "驳回不产生报告"


# -- 5xx 退避超次落 pending_writeback + 告警 --------------------------------


def test_5xx_backoff_pending_with_alert():
    slept: list[float] = []
    alerts = []
    client, record, _b, _h = _client(
        [server_error_response(503) for _ in range(4)],
        backoff_base=0.5,
        sleeper=slept.append,
        alert_listener=alerts.append,
    )
    result = client.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    assert result.error_code == ErrorCode.PENDING_WRITEBACK.value
    assert result.attempts == 4
    assert len(record) == 4, "退避重试 3 次 + 初始 1 次"
    assert slept == [0.5, 1.0, 2.0], "指数退避 ≤3"
    assert result.alert is not None and len(alerts) == 1
    assert result.alert.code == ErrorCode.PENDING_WRITEBACK.value


def test_5xx_not_stored_pending():
    """pending_writeback 不落库（待人工/自动重试）。"""

    client, _r, _b, _h = _client(
        [server_error_response(500) for _ in range(4)], sleeper=lambda s: None
    )
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)
    result = coordinator.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    assert store.report_count() == 0, "pending 不产生报告"


# -- 超时同口径退避 ----------------------------------------------------------


def test_timeout_backoff_pending():
    client, record, _b, _h = _client(
        [httpx.ConnectTimeout("boom") for _ in range(4)], sleeper=lambda s: None
    )
    result = client.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    assert len(record) == 4


# -- 401/403 凭据显式报错不重试 ---------------------------------------------


def test_401_auth_error_no_retry():
    client, record, _b, _h = _client([auth_error_response(401)])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.error_code == ErrorCode.AUTH_UNAUTHORIZED.value
    assert len(record) == 1, "凭据问题不重试"


def test_403_forbidden_no_retry():
    client, record, _b, _h = _client([auth_error_response(403)])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.error_code == ErrorCode.AUTH_FORBIDDEN.value
    assert len(record) == 1


# -- 脚本耗尽回退 500 -------------------------------------------------------


def test_script_exhausted_falls_to_500():
    """脚本耗尽后替身回 500（不崩，走 5xx 退避口径）。"""

    client, _r, _b, _h = _client([written_back_response()], sleeper=lambda s: None)
    # 第一次 200 成功
    assert client.write_back(_request()).status == STATUS_WRITTEN_BACK
    # 新 client 脚本耗尽 → 500 退避
    client2, _r2, _b2, _h2 = _client([], sleeper=lambda s: None, max_retries=1)
    result = client2.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
