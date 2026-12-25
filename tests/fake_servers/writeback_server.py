"""A4 写回协议替身（httpx.MockTransport 脚本化响应）（Task 39）。

只用于写回契约测试（tests/ 数据层）：按脚本顺序返回 409/422/5xx/超时
或抛异常，并记录收到的请求（URL / 头 / 体）供逐字段断言。**不是**最终
对接面；真实端点按 spec.md 2.3 接入时走同一个 WritebackClient。
"""

from __future__ import annotations

import json
from typing import Sequence

import httpx


def written_back_response(report_id: str = "WB-001") -> httpx.Response:
    """合法的写回 200 响应。"""

    return httpx.Response(200, json={"ok": True, "report_id": report_id})


def idempotent_conflict_response() -> httpx.Response:
    """409 幂等命中（既有记录已存在）。"""

    return httpx.Response(409, json={"error": "duplicate_idempotency_key", "message": "报告已存在"})


def validation_rejected_response(missing: Sequence[str] = ("evidence_rows",)) -> httpx.Response:
    """422 字段校验失败（带原 body 供保留断言）。"""

    return httpx.Response(
        422,
        json={"error": "validation_failed", "missing_fields": list(missing)},
    )


def server_error_response(status: int = 503) -> httpx.Response:
    """5xx 服务端错误（500/502/503/504）。"""

    return httpx.Response(status, json={"error": "server_error", "message": "upstream unavailable"})


def auth_error_response(status: int = 401) -> httpx.Response:
    """401/403 凭据错误。"""

    return httpx.Response(status, json={"error": "auth", "message": "unauthorized"})


def scripted_writeback_transport(
    responses: Sequence[object],
    record: list[httpx.Request] | None = None,
    bodies: list[dict] | None = None,
    headers: list[dict] | None = None,
) -> httpx.MockTransport:
    """按脚本顺序应答的 MockTransport。

    `responses` 每一项要么是 `httpx.Response`，要么是要抛出的异常实例
    （如 `httpx.ConnectTimeout("boom")`）；脚本耗尽后回 500。`record` /
    `bodies` / `headers` 传入列表时记录请求对象、请求体与请求头（逐字段断言用）。
    """

    iterator = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if record is not None:
            record.append(request)
        if bodies is not None:
            try:
                bodies.append(json.loads(request.content.decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                bodies.append({"_raw": repr(request.content)})
        if headers is not None:
            headers.append(dict(request.headers))
        try:
            item = next(iterator)
        except StopIteration:
            return server_error_response(500)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.MockTransport(handler)


def writeback_client_with_transport(
    responses: Sequence[object], base_url: str = "https://qc.hospital.local", **kwargs
) -> tuple[object, httpx.Client]:
    """带脚本替身 transport 的 WritebackClient（测试直接喂给协调器/客户端）。

    返回 (WritebackClient, httpx.Client)；client 供断言调用次数后关闭。
    """

    from nursing_incident_pattern.writeback import WritebackClient

    http_client = httpx.Client(transport=scripted_writeback_transport(responses))
    client = WritebackClient(base_url, "fake-token", client=http_client, **kwargs)
    return client, http_client
