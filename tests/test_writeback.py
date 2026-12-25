"""A4 出站写回客户端验收（Task 38 · 核心差异化 M6）。

覆盖：请求头与 body 逐字段断言（spec 2.3 + Idempotency-Key sha256(batch_ref|
pattern_id)）、409 幂等命中不重发、422 落 rejected 保留原 body、5xx 指数
退避 ≤3 后落 pending_writeback + 顶栏告警、超时退避、401/403 凭据显式报错、
**日志与审计中检索不到明文令牌**、from_env 环境变量装配。

凭据一律从环境变量读，不硬编码；测试用协议替身只在 tests/ 数据层。
"""

from __future__ import annotations

import hashlib
import logging

import httpx
import pytest

from nursing_incident_pattern.models import ErrorCode
from nursing_incident_pattern.writeback import (
    STATUS_IDEMPOTENT_HIT,
    STATUS_PENDING_WRITEBACK,
    STATUS_REJECTED,
    STATUS_WRITTEN_BACK,
    WRITEBACK_PATH,
    EvidenceRowPayload,
    WritebackAlert,
    WritebackClient,
    WritebackError,
    WritebackRequest,
    idempotency_key,
)

TOKEN = "SECRET_NURSING_QC_TOKEN_XYZ"
BASE_URL = "https://qc.hospital.local"


class FakeResponse:
    def __init__(self, status_code: int, json_body=None, text: str = ""):
        self.status_code = status_code
        self._json = json_body
        self.text = text

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json


class FakeClient:
    """按脚本返回响应/抛异常的协议替身（只在 tests/ 数据层）。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if not self._responses:
            return FakeResponse(500, text="exhausted")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def _request() -> WritebackRequest:
    return WritebackRequest(
        batch_ref="2026Q1",
        pattern_id="PAT-R1-001",
        pattern_fid="PF-abc123",
        pattern_name="身份查对缺失族",
        involved_departments=("心内科", "神经外科"),
        event_count=12,
        evidence_rows=(
            EvidenceRowPayload("E001", 2, "以床号核对身份，未用腕带"),
            EvidenceRowPayload("E007", 9, "腕带未佩戴"),
        ),
        rule_refs=("R1",),
        reviewer="护理部主任",
        reviewed_at="2026-03-01T10:00:00",
    )


def _client(responses, **kwargs) -> tuple[WritebackClient, FakeClient]:
    fake = FakeClient(responses)
    client = WritebackClient(BASE_URL, TOKEN, client=fake, **kwargs)
    return client, fake


# -- 幂等键 ------------------------------------------------------------------


def test_idempotency_key_sha256_of_batch_and_pattern():
    """Idempotency-Key = sha256(batch_ref|pattern_id)。"""

    expected = hashlib.sha256("2026Q1|PAT-R1-001".encode("utf-8")).hexdigest()
    assert idempotency_key("2026Q1", "PAT-R1-001") == expected
    # 不同批次/模式 → 不同键
    assert idempotency_key("2026Q1", "PAT-R1-001") != idempotency_key("2026Q2", "PAT-R1-001")


# -- 请求头与 body 逐字段断言 -----------------------------------------------


def test_request_headers_and_body_fields():
    """出站请求带规范头（Authorization/Idempotency-Key/Content-Type）与 spec 2.3 body。"""

    client, fake = _client([FakeResponse(200, json_body={"ok": True})])
    result = client.write_back(_request())
    assert result.status == STATUS_WRITTEN_BACK

    call = fake.calls[0]
    # URL
    assert call["url"] == f"{BASE_URL}{WRITEBACK_PATH}"
    # 请求头
    headers = call["headers"]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Idempotency-Key"] == idempotency_key("2026Q1", "PAT-R1-001")
    assert headers["Content-Type"] == "application/json"
    # body 逐字段（spec 2.3）
    body = call["json"]
    assert body["batch_ref"] == "2026Q1"
    assert body["pattern_id"] == "PAT-R1-001"
    assert body["pattern_fid"] == "PF-abc123"
    assert body["pattern_name"] == "身份查对缺失族"
    assert body["involved_departments"] == ["心内科", "神经外科"]
    assert body["event_count"] == 12
    assert body["rule_refs"] == ["R1"]
    assert body["reviewer"] == "护理部主任"
    assert body["reviewed_at"] == "2026-03-01T10:00:00"
    # evidence_rows：事件编号 + 原文行号 + 原文句
    assert len(body["evidence_rows"]) == 2
    assert body["evidence_rows"][0] == {
        "incident_no": "E001", "source_line": 2, "evidence_sentence": "以床号核对身份，未用腕带"
    }
    assert body["evidence_rows"][1]["source_line"] == 9


# -- 409 幂等命中不重发 ------------------------------------------------------


def test_409_idempotent_hit_no_resend():
    """409 视为幂等命中：不重发（只调一次），状态 idempotent_hit。"""

    client, fake = _client([FakeResponse(409, text="duplicate")])
    result = client.write_back(_request())
    assert result.status == STATUS_IDEMPOTENT_HIT
    assert result.http_status == 409
    assert result.error_code == ErrorCode.DUPLICATE_IDEMPOTENCY.value
    assert len(fake.calls) == 1, "409 不重发"
    assert result.alert is None


# -- 422 落 rejected 保留原 body --------------------------------------------


def test_422_rejected_preserves_body():
    """422 字段校验失败：落 rejected 并保留原 body（供人工核对缺哪字段）。"""

    error_body = {"error": "validation_failed", "missing": ["evidence_rows"]}
    client, fake = _client([FakeResponse(422, json_body=error_body)])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.http_status == 422
    assert result.error_code == ErrorCode.VALIDATION_REJECTED.value
    assert result.body == error_body, "422 保留原 body"
    assert len(fake.calls) == 1, "422 不重试"


# -- 5xx 指数退避 ≤3 后落 pending_writeback + 告警 --------------------------


def test_5xx_backoff_then_pending_writeback():
    """5xx 指数退避 ≤3 次后超次 → pending_writeback + 顶栏告警事件。"""

    slept: list[float] = []
    alerts: list[WritebackAlert] = []
    client, fake = _client(
        [FakeResponse(503, text="err") for _ in range(4)],
        backoff_base=0.5,
        sleeper=slept.append,
        alert_listener=alerts.append,
    )
    result = client.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    assert result.error_code == ErrorCode.PENDING_WRITEBACK.value
    assert result.attempts == 4, "1 初始 + 3 重试"
    assert len(fake.calls) == 4
    # 指数退避 0.5 / 1.0 / 2.0（≤3 次）
    assert slept == [0.5, 1.0, 2.0]
    # 顶栏告警事件（供界面订阅）
    assert result.alert is not None
    assert result.alert.code == ErrorCode.PENDING_WRITEBACK.value
    assert "pending_writeback" in result.alert.message
    assert len(alerts) == 1 and alerts[0] is result.alert


def test_5xx_success_after_retry():
    """5xx 退避后重试成功 → written_back（未超次）。"""

    slept: list[float] = []
    client, fake = _client(
        [FakeResponse(500, text="err"), FakeResponse(200, json_body={"ok": True})],
        sleeper=slept.append,
    )
    result = client.write_back(_request())
    assert result.status == STATUS_WRITTEN_BACK
    assert result.attempts == 2
    assert slept == [0.5], "第一次退避 0.5 秒"


# -- 超时退避 ----------------------------------------------------------------


def test_timeout_backoff_then_pending():
    """超时按 5xx 同口径退避，超次落 pending_writeback。"""

    slept: list[float] = []
    client, fake = _client(
        [httpx.ConnectTimeout("timeout") for _ in range(4)],
        sleeper=slept.append,
    )
    result = client.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    assert result.attempts == 4
    assert len(slept) == 3


# -- 401/403 凭据显式报错不重试 ---------------------------------------------


def test_401_auth_error_no_retry():
    client, fake = _client([FakeResponse(401, text="unauthorized")])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.error_code == ErrorCode.AUTH_UNAUTHORIZED.value
    assert len(fake.calls) == 1, "凭据问题不重试"


def test_403_forbidden_no_retry():
    client, fake = _client([FakeResponse(403, text="forbidden")])
    result = client.write_back(_request())
    assert result.status == STATUS_REJECTED
    assert result.error_code == ErrorCode.AUTH_FORBIDDEN.value
    assert len(fake.calls) == 1


# -- 明文令牌不泄漏 ----------------------------------------------------------


def test_no_plaintext_token_in_repr(caplog):
    """repr 脱敏：令牌只报存在与否 + 长度档位，不报明文。"""

    client, _ = _client([FakeResponse(200, json_body={})])
    repr_text = repr(client)
    assert TOKEN not in repr_text
    assert "«已配置" in repr_text or "mask" in repr_text.lower() or "字符" in repr_text


def test_no_plaintext_token_in_logs(caplog):
    """日志与审计中检索不到明文令牌（写回全程）。"""

    client, _ = _client([FakeResponse(200, json_body={"ok": True})])
    with caplog.at_level(logging.DEBUG):
        client.write_back(_request())
    all_logs = caplog.text
    assert TOKEN not in all_logs, "日志不得含明文令牌"
    # 幂等键前缀可记，令牌不可记
    assert idempotency_key("2026Q1", "PAT-R1-001")[:8] in all_logs


def test_no_plaintext_token_in_result_and_alert(caplog):
    """WritebackResult 与告警事件不含明文令牌（含 pending_writeback 路径）。"""

    alerts: list[WritebackAlert] = []
    client, _ = _client(
        [FakeResponse(500, text="err") for _ in range(4)],
        sleeper=lambda s: None,
        alert_listener=alerts.append,
    )
    with caplog.at_level(logging.DEBUG):
        result = client.write_back(_request())
    assert result.status == STATUS_PENDING_WRITEBACK
    # 结果与告警的字符串表示都不含令牌
    assert TOKEN not in repr(result)
    assert TOKEN not in repr(result.alert)
    assert TOKEN not in caplog.text


# -- from_env 环境变量装配 ---------------------------------------------------


def test_from_env_reads_environment(monkeypatch):
    """凭据从 NURSING_QC_BASE_URL / NURSING_QC_TOKEN 环境变量读。"""

    monkeypatch.setenv("NURSING_QC_BASE_URL", BASE_URL)
    monkeypatch.setenv("NURSING_QC_TOKEN", TOKEN)
    fake = FakeClient([FakeResponse(200, json_body={})])
    client = WritebackClient.from_env(client=fake)
    assert client._base_url == BASE_URL
    assert client._token == TOKEN
    result = client.write_back(_request())
    assert result.status == STATUS_WRITTEN_BACK
    # 请求头带令牌（出站必需），但 repr 脱敏
    assert fake.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in repr(client)


def test_from_env_missing_credentials_raises(monkeypatch):
    """缺凭据 → 显式报错（不静默）。"""

    monkeypatch.delenv("NURSING_QC_BASE_URL", raising=False)
    monkeypatch.delenv("NURSING_QC_TOKEN", raising=False)
    with pytest.raises(WritebackError):
        WritebackClient.from_env()


def test_empty_base_url_raises():
    with pytest.raises(WritebackError):
        WritebackClient("", TOKEN)
    with pytest.raises(WritebackError):
        WritebackClient(BASE_URL, "")
