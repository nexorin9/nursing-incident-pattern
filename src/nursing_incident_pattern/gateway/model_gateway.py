"""OpenAI-compatible 单一模型网关（M8 底座）。

业务层只依赖本模块的 `ModelGateway` 抽象与 `errors.py` 的异常语义，
**不直接依赖任何厂商 SDK 或 httpx 细节**。院内自建端点（vLLM /
Xinference / 采购网关）、本地模型与云服务共用同一 `base_url`——换
厂商只换配置，不换代码。

协议面（只选一种：OpenAI-compatible）：

* `POST {base_url}/v1/chat/completions` —— 命名 / 因素抽取 / map-reduce
  中间点评分（Task 9/19/29 消费）；
* `POST {base_url}/v1/embeddings` —— 三层嵌入（Task 36 消费）。

错误语义（映射到 `errors.py` 共享异常层次，业务层只认这几个）：

* 连接失败 / 超时 / 5xx → `ModelUnreachableError`（降级：命名标
  「未生成（模型不可达）」，模式族状态停在 draft 不推进）；
* 401/403 → `ModelAuthError`（**显式报错**：凭据问题要人看得见，
  不静默、不混同为「不可达」）；
* 429 → `ModelRateLimitedError`（Task 41 限流中间件消费）；
* 响应体不合约定 schema → `ModelSchemaError`（Task 19 重试一次 →
  人工待办分流消费）。

凭据纪律：`api_key` 只进请求头；`repr` / 日志 / 异常消息一律走
`config.mask_secret` 脱敏（doctor 与结构化日志在 Task 44/50 复用）。
"""

from __future__ import annotations

import logging
from typing import Sequence

import httpx

from ..config import ModelConfig, load_model_config
from ..errors import (
    GatewayError,
    ModelAuthError,
    ModelRateLimitedError,
    ModelSchemaError,
    ModelUnreachableError,
)

logger = logging.getLogger(__name__)

#: 默认超时（秒）：配置缺失或非法时兜底。
DEFAULT_TIMEOUT_S = 30.0


class ModelGateway:
    """单一 OpenAI-compatible 网关客户端（chat + embeddings）。"""

    def __init__(self, config: ModelConfig, client: httpx.Client | None = None) -> None:
        self._config = config
        timeout = config.timeout_s if config.timeout_s and config.timeout_s > 0 else DEFAULT_TIMEOUT_S
        self._client = client if client is not None else httpx.Client(timeout=timeout)

    # -- 构造 ---------------------------------------------------------------

    @classmethod
    def from_env(cls) -> "ModelGateway":
        """从环境变量装配（MODEL_BASE_URL / MODEL_API_KEY / MODEL_NAME /
        MODEL_EMBED_NAME / MODEL_TIMEOUT_S）。"""

        return cls(load_model_config())

    @property
    def config(self) -> ModelConfig:
        return self._config

    def __repr__(self) -> str:
        # 脱敏视图：密钥只报「存在与否 + 长度档位」
        return f"ModelGateway(base_url={self._config.masked['base_url']!r}, api_key={self._config.masked['api_key']!r}, model={self._config.masked['model']!r})"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ModelGateway":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- 对外动作 -----------------------------------------------------------

    def chat(self, prompt: str) -> str:
        """单轮用户消息 → 文本。实现 `naming.NamingBackend` 协议。"""

        return self.chat_messages([{"role": "user", "content": prompt}])

    def chat_messages(self, messages: Sequence[dict]) -> str:
        """多轮消息 → 文本（map-reduce 的中间点评分用得到）。"""

        model = self._require(self._config.model, "MODEL_NAME")
        base_url = self._require(self._config.base_url, "MODEL_BASE_URL")
        body = {"model": model, "messages": [dict(message) for message in messages], "stream": False}
        self._validate_chat_request(body)
        payload = self._post(f"{base_url}/v1/chat/completions", body, call="chat")
        return self._parse_chat_response(payload)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """文本批量 → 向量（三层嵌入索引的原料）。"""

        model = self._require(
            self._config.embed_model or self._config.model, "MODEL_EMBED_NAME（或 MODEL_NAME）"
        )
        base_url = self._require(self._config.base_url, "MODEL_BASE_URL")
        if not texts:
            raise GatewayError("embed 输入为空文本列表")
        body = {"model": model, "input": list(texts)}
        self._validate_embed_request(body)
        payload = self._post(f"{base_url}/v1/embeddings", body, call="embeddings")
        return self._parse_embed_response(payload)

    # -- 请求校验与出站 -----------------------------------------------------

    @staticmethod
    def _require(value: str, env_name: str) -> str:
        if not value:
            raise GatewayError(f"{env_name} 未配置：请先设置该环境变量（见 .env.example）")
        return value

    @staticmethod
    def _validate_chat_request(body: dict) -> None:
        if not body.get("model"):
            raise GatewayError("chat 请求体缺 model")
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise GatewayError("chat 请求体缺 messages（非空数组）")
        for message in messages:
            if not isinstance(message, dict) or "role" not in message or "content" not in message:
                raise GatewayError("chat 请求体 messages 元素必须是含 role/content 的对象")

    @staticmethod
    def _validate_embed_request(body: dict) -> None:
        if not body.get("model"):
            raise GatewayError("embeddings 请求体缺 model")
        if not isinstance(body.get("input"), list) or not body["input"]:
            raise GatewayError("embeddings 请求体 input 必须是非空数组")

    def _post(self, url: str, body: dict, call: str) -> dict:
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
        }
        logger.debug("模型调用 %s → %s", call, url)
        try:
            response = self._client.post(url, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            # 异常消息只带类型名，不带可能回显请求内容的细节
            raise ModelUnreachableError(
                f"模型调用超时（{call}，{type(exc).__name__}）"
            ) from exc
        except httpx.HTTPError as exc:
            raise ModelUnreachableError(
                f"模型连接失败（{call}，{type(exc).__name__}）"
            ) from exc

        status = response.status_code
        if status in (401, 403):
            raise ModelAuthError(
                f"模型凭据缺失或无权（HTTP {status}）：请检查 MODEL_API_KEY 与端点授权"
            )
        if status == 429:
            raise ModelRateLimitedError(f"模型限流（HTTP 429）：{call}")
        if status >= 500:
            raise ModelUnreachableError(f"模型服务端错误（HTTP {status}）：{call}")
        if status != 200:
            raise GatewayError(f"模型调用返回意外状态码 HTTP {status}：{call}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ModelSchemaError(f"模型响应不是合法 JSON：{exc}") from exc
        if not isinstance(payload, dict):
            raise ModelSchemaError("模型响应顶层不是 JSON 对象")
        return payload

    # -- 响应 schema 校验 ---------------------------------------------------

    @staticmethod
    def _parse_chat_response(payload: dict) -> str:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ModelSchemaError("chat 响应缺 choices（非空数组）")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ModelSchemaError("chat 响应缺 choices[0].message.content（字符串）")
        return content

    @staticmethod
    def _parse_embed_response(payload: dict) -> list[list[float]]:
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            raise ModelSchemaError("embeddings 响应缺 data（非空数组）")
        vectors: list[list[float]] = []
        for item in data:
            embedding = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(embedding, list) or not embedding:
                raise ModelSchemaError("embeddings 响应 data 元素缺 embedding（非空数组）")
            if not all(isinstance(value, (int, float)) for value in embedding):
                raise ModelSchemaError("embeddings 响应 embedding 含非数值元素")
            vectors.append([float(value) for value in embedding])
        return vectors
