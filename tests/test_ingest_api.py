"""A2 取数适配层验收（Task 14）：EMR 正式接口分页取数 + 失败路径。

覆盖：正常两页游标遍历、401/403 显式报错（不静默）、超时退避重试 ≤2、
部分页失败记缺页 + 覆盖不全标记、字典版本漂移「无法归属」、凭据缺失显式
报错、请求 URL/头/游标参数逐字段断言、坏行计数、非 JSON 响应 schema 错。

协议替身（httpx.MockTransport）只在 tests/ 数据层；真实端点按 spec 2.1 A2
接入时走同一 ApiEMRReader（spec 第 10 节：对端本轮未实连）。
"""

from __future__ import annotations

import httpx
import pytest

from nursing_incident_pattern.ingest.api_reader import (
    INCIDENTS_PATH,
    ApiAuthError,
    ApiEMRReader,
    ApiPageError,
    IngestApiError,
)
from nursing_incident_pattern.models import ErrorCode, IngestStatus, SourceChannel

BASE_URL = "http://emr.internal.example"
TOKEN = "emr-test-token"


class FakeEMR:
    """脚本化 EMR 协议替身：按 cursor 应答，支持超时/状态码注入与请求记录。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.pages: dict[str | None, object] = {}
        self.call_count = 0
        self.fail_first_n = 0
        self.slept: list[float] = []

    def add_page(self, cursor, spec) -> None:
        self.pages[cursor] = spec

    def _handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.call_count += 1
        if self.call_count <= self.fail_first_n:
            raise httpx.ConnectTimeout("injected timeout")
        cursor = request.url.params.get("cursor") or None
        spec = self.pages.get(cursor)
        if spec is None:
            return httpx.Response(200, json={"incidents": [], "next_cursor": None, "page_size": 0})
        if isinstance(spec, Exception):
            raise spec
        if isinstance(spec, int):
            return httpx.Response(spec, json={"error": "fake"})
        return httpx.Response(200, json=spec)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handler))

    def sleep_recorder(self, seconds: float) -> None:
        self.slept.append(seconds)


def _incident(no: str, dept: str = "心内科", when: str = "2026-03-01", narrative: str = "以床号核对身份。", dict_version: str = "2026Q1") -> dict:
    return {
        "incident_no": no,
        "dept_code": dept,
        "reported_at": when,
        "narrative": narrative,
        "dept_dict_version": dict_version,
    }


def _reader(fake: FakeEMR, **kwargs) -> ApiEMRReader:
    return ApiEMRReader(
        batch_ref="2026Q1",
        base_url=BASE_URL,
        api_token=TOKEN,
        client=fake.client(),
        sleep=fake.sleep_recorder,
        **kwargs,
    )


# -- 正常两页游标遍历 --------------------------------------------------------


def test_two_page_cursor_traversal():
    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>"), _incident("<EX-002>")], "next_cursor": "P2", "page_size": 2, "dept_dict_version": "2026Q1"})
    fake.add_page("P2", {"incidents": [_incident("<EX-003>")], "next_cursor": None, "page_size": 2, "dept_dict_version": "2026Q1"})

    result = _reader(fake).fetch_batch("2026Q1")

    assert len(result.events) == 3
    assert {e.incident_no for e in result.events} == {"<EX-001>", "<EX-002>", "<EX-003>"}
    assert all(e.source_channel is SourceChannel.API for e in result.events)
    assert all(e.ingest_status is IngestStatus.OK for e in result.events)
    # 分页元数据落批次
    assert result.pages_fetched == 2
    assert result.page_size == 2
    assert result.coverage_incomplete is False
    # 第二页带游标参数
    assert fake.requests[1].url.params.get("cursor") == "P2"
    assert fake.requests[0].url.params.get("cursor") is None


def test_request_url_headers_and_batch_param():
    fake = FakeEMR()
    fake.add_page(None, {"incidents": [], "next_cursor": None})
    _reader(fake).fetch_batch("2026Q1")

    request = fake.requests[0]
    assert request.url.path == INCIDENTS_PATH
    assert request.url.params.get("batch") == "2026Q1"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_date_normalized_from_api():
    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>", when="2026/03/05")], "next_cursor": None})
    result = _reader(fake).fetch_batch("2026Q1")
    assert result.events[0].reported_at == "2026-03-05"


# -- 401 / 403 显式报错（不静默跳过）----------------------------------------


@pytest.mark.parametrize("status,code", [(401, ErrorCode.AUTH_UNAUTHORIZED), (403, ErrorCode.AUTH_FORBIDDEN)])
def test_auth_errors_are_distinct_and_explicit(status: int, code: ErrorCode):
    fake = FakeEMR()
    fake.add_page(None, status)
    with pytest.raises(ApiAuthError) as excinfo:
        _reader(fake).fetch_batch("2026Q1")
    assert excinfo.value.code is code
    assert "EMR_API_TOKEN" in excinfo.value.message, "鉴权错误要提示配置项"


def test_missing_credentials_raise_explicitly():
    """凭据未配置 → 显式报错，不静默跳过、不降级。"""

    fake = FakeEMR()
    reader = ApiEMRReader(batch_ref="b", base_url="", api_token="", client=fake.client(), sleep=fake.sleep_recorder)
    with pytest.raises(ApiAuthError) as excinfo:
        reader.fetch_batch("2026Q1")
    assert "EMR_BASE_URL" in excinfo.value.message

    reader2 = ApiEMRReader(batch_ref="b", base_url=BASE_URL, api_token="", client=fake.client(), sleep=fake.sleep_recorder)
    with pytest.raises(ApiAuthError) as excinfo:
        reader2.fetch_batch("2026Q1")
    assert "EMR_API_TOKEN" in excinfo.value.message


# -- 超时退避重试 ≤2 ---------------------------------------------------------


def test_timeout_retries_then_succeeds():
    """前两次超时、第三次成功 → 取到数据，退避重试发生（≤2 次）。"""

    fake = FakeEMR()
    fake.fail_first_n = 2
    fake.add_page(None, {"incidents": [_incident("<EX-001>")], "next_cursor": None})

    result = _reader(fake, max_retries=2).fetch_batch("2026Q1")

    assert len(result.events) == 1
    assert fake.call_count == 3, "应重试到第三次成功"
    assert len(fake.slept) == 2, "两次退避"
    assert fake.slept == [0.5, 1.0], "指数退避（基数 0.5：0.5s、1.0s）"


def test_persistent_timeout_marks_coverage_incomplete():
    """持续超时（重试超次）→ 不静默：覆盖不全 + 记缺页，批次被标记阻断。"""

    fake = FakeEMR()
    fake.fail_first_n = 99  # 全部超时
    result = _reader(fake, max_retries=2).fetch_batch("2026Q1")
    assert result.coverage_incomplete is True
    assert result.missing_pages == [1]
    assert len(result.events) == 0
    assert fake.call_count == 3, "max_retries=2 应共尝试 3 次"


def test_retry_capped_at_max_retries():
    """max_retries=1 → 最多 1 次重试（共 2 次尝试），不无限重试。"""

    fake = FakeEMR()
    fake.fail_first_n = 99
    result = _reader(fake, max_retries=1).fetch_batch("2026Q1")
    assert fake.call_count == 2, "max_retries=1 应只尝试 2 次"
    assert result.coverage_incomplete is True


# -- 部分页失败：记缺页 + 覆盖不全 ------------------------------------------


def test_partial_page_failure_records_missing_page():
    """第 1 页成功、第 2 页持续失败 → 第 1 页事件保留，覆盖不全，缺页=[2]。"""

    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>"), _incident("<EX-002>")], "next_cursor": "P2", "page_size": 2})
    fake.add_page("P2", httpx.ConnectTimeout("page2 down"))

    result = _reader(fake, max_retries=2).fetch_batch("2026Q1")

    assert len(result.events) == 2, "第 1 页事件应保留"
    assert result.coverage_incomplete is True, "部分页失败必须置覆盖不全"
    assert result.missing_pages == [2], "缺页页码可见"
    assert result.pages_fetched == 1


def test_coverage_incomplete_blocks_analysis_via_cli_guard():
    """覆盖不全的批次不得直接进分析：cmd_index 的闸门标记存在（断言字段语义）。"""

    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>")], "next_cursor": "P2"})
    fake.add_page("P2", httpx.ConnectTimeout("down"))
    result = _reader(fake, max_retries=1).fetch_batch("2026Q1")
    # 覆盖不全标记 + 缺页清单同时置位，供 CLI/窗口闸门消费
    assert result.coverage_incomplete and result.missing_pages


# -- 字典版本漂移：无法归属候选 ---------------------------------------------


def test_dict_version_drift_marks_unattributable():
    fake = FakeEMR()
    fake.add_page(
        None,
        {
            "incidents": [
                _incident("<EX-001>", dict_version="2026Q1"),  # 与批次一致
                _incident("<EX-002>", dict_version="2026Q2"),  # 漂移
            ],
            "next_cursor": None,
            "dept_dict_version": "2026Q1",
        },
    )
    result = _reader(fake).fetch_batch("2026Q1")

    by_no = {e.incident_no: e for e in result.events}
    assert by_no["<EX-001>"].dept_unattributable is False
    assert by_no["<EX-002>"].dept_unattributable is True, "字典版本漂移标无法归属"
    assert result.unattributable == ["<EX-002>"], "无法归属候选单独列出"
    assert by_no["<EX-002>"].dept_dict_version == "2026Q2"


def test_explicit_dict_version_drift():
    """构造时指定批次字典版本 → 与该版本不一致的事件标漂移。"""

    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>", dict_version="OLD")], "next_cursor": None})
    result = _reader(fake, dict_version="NEW").fetch_batch("2026Q1")
    assert result.events[0].dept_unattributable is True


# -- 坏行与 schema 错误 ------------------------------------------------------


def test_incident_without_no_is_bad_row():
    fake = FakeEMR()
    fake.add_page(None, {"incidents": [{"dept_code": "x"}, _incident("<EX-001>")], "next_cursor": None})
    result = _reader(fake).fetch_batch("2026Q1")
    assert len(result.events) == 1
    assert result.bad_rows == 1


def test_empty_narrative_is_unparsable():
    fake = FakeEMR()
    fake.add_page(None, {"incidents": [_incident("<EX-001>", narrative="")], "next_cursor": None})
    result = _reader(fake).fetch_batch("2026Q1")
    assert result.events[0].ingest_status is IngestStatus.UNPARSABLE
    assert result.events[0].reject_reason == "事件经过为空"


def test_non_json_response_is_schema_invalid():
    fake = FakeEMR()

    def handler(request):
        fake.requests.append(request)
        return httpx.Response(200, text="<html>not json</html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    reader = ApiEMRReader(batch_ref="b", base_url=BASE_URL, api_token=TOKEN, client=client, sleep=fake.sleep_recorder)
    with pytest.raises(IngestApiError) as excinfo:
        reader.fetch_batch("2026Q1")
    assert excinfo.value.code is ErrorCode.SCHEMA_INVALID


def test_unexpected_4xx_is_hard_error_not_page_failure():
    """400/404 等客户端错 → 硬报错传播，不当作「部分页失败」静默记缺页。"""

    fake = FakeEMR()
    fake.add_page(None, 404)
    with pytest.raises(IngestApiError) as excinfo:
        _reader(fake).fetch_batch("2026Q1")
    assert not isinstance(excinfo.value, ApiPageError)
    assert fake.requests  # 确实发了请求


def test_read_batch_misuse_raises():
    fake = FakeEMR()
    reader = _reader(fake)
    with pytest.raises(IngestApiError):
        reader.read_batch("some/inbox", "2026Q1")


# -- 覆盖不全闸门（cmd_index 阻断直接进分析）--------------------------------


class _FakeIncompleteReader:
    """返回覆盖不全结果的假读取器（验 cmd_index 闸门）。"""

    def __init__(self, result) -> None:
        self._result = result

    def read_batch(self, inbox, batch_ref):
        return self._result

    @property
    def counters(self):
        return {"blank_rows": 0, "bad_rows": 0}

    def missing_columns(self):
        return {}


def test_cli_index_blocks_on_coverage_incomplete(tmp_path, monkeypatch):
    """覆盖不全的批次：cmd_index 默认阻断（返回 3）并提示人工；
    --allow-incomplete 才显式继续。"""

    import argparse

    from nursing_incident_pattern import cli
    from nursing_incident_pattern.models import BatchReadResult

    result = BatchReadResult(
        batch_ref="2026Q1", events=[], coverage_incomplete=True, missing_pages=[2]
    )
    monkeypatch.setattr(cli, "CsvFileReader", lambda **kw: _FakeIncompleteReader(result))

    inbox = tmp_path / "inbox"
    inbox.mkdir()

    blocked = argparse.Namespace(
        inbox=str(inbox), out=str(tmp_path / "blocked.csv"), batch="2026Q1", allow_incomplete=False
    )
    assert cli.cmd_index(blocked) == 3, "覆盖不全应阻断进分析"
    assert not (tmp_path / "blocked.csv").exists(), "阻断时不应产出判定表"

    allowed = argparse.Namespace(
        inbox=str(inbox), out=str(tmp_path / "allowed.csv"), batch="2026Q1", allow_incomplete=True
    )
    assert cli.cmd_index(allowed) == 0, "--allow-incomplete 显式继续"
