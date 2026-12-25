"""OpenAI-compatible 协议替身（httpx.MockTransport 脚本化响应）。

只用于网关契约测试（tests/ 数据层）：按脚本顺序返回响应或抛异常，
并记录收到的请求（URL / 头 / 体）供逐字段断言。**不是**最终对接面；
真实端点按 spec.md 2.x 的协议接入时走同一个 ModelGateway。
"""

from __future__ import annotations

import json
from typing import Sequence

import httpx


def chat_response(content: str, model: str = "fake-model") -> httpx.Response:
    """合法的 /v1/chat/completions 200 响应。"""

    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        },
    )


def embed_response(vectors: Sequence[Sequence[float]], model: str = "fake-embed") -> httpx.Response:
    """合法的 /v1/embeddings 200 响应。"""

    return httpx.Response(
        200,
        json={
            "object": "list",
            "model": model,
            "data": [
                {"object": "embedding", "index": index, "embedding": list(vector)}
                for index, vector in enumerate(vectors)
            ],
        },
    )


def error_response(status: int, message: str = "fake error") -> httpx.Response:
    """错误响应（401/403/429/5xx 等）。"""

    return httpx.Response(status, json={"error": {"message": message, "type": "fake"}})


def scripted_transport(
    responses: Sequence[object],
    record: list[httpx.Request] | None = None,
    bodies: list[dict] | None = None,
) -> httpx.MockTransport:
    """按脚本顺序应答的 MockTransport。

    `responses` 的每一项要么是 `httpx.Response`，要么是要抛出的异常
    实例（如 `httpx.ConnectTimeout("boom")`）；脚本耗尽后回 500。
    `record` / `bodies` 传入列表时记录请求对象与请求体（逐字段断言用）。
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
        try:
            item = next(iterator)
        except StopIteration:
            return error_response(500, "scripted responses exhausted")
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.MockTransport(handler)


def gateway_client(responses: Sequence[object], **kwargs) -> httpx.Client:
    """带脚本替身 transport 的 httpx.Client（测试直接喂给 ModelGateway）。"""

    return httpx.Client(transport=scripted_transport(responses), **kwargs)
