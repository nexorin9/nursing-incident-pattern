"""模型网关验收（Task 11 · M8 底座）。

覆盖：配置读取与脱敏、请求体/响应体结构化校验、协议替身联通
（200/401/403/429/5xx/超时/连接错）、业务层隔离（无厂商 SDK、核心
模块不碰 httpx）、NamingBackend 协议与真实网关的接线、日志无明文密钥。

协议替身只在 tests/fake_servers/ 数据层；真实端点按 OpenAI-compatible
协议接入时走同一个 ModelGateway（spec.md 第 10 节）。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import httpx
import pytest

from nursing_incident_pattern.config import ModelConfig, load_model_config, mask_secret
from nursing_incident_pattern.errors import (
    GatewayError,
    ModelAuthError,
    ModelRateLimitedError,
    ModelSchemaError,
    ModelUnreachableError,
)
from nursing_incident_pattern.gateway import ModelGateway

from fake_servers.openai_compat import (
    chat_response,
    embed_response,
    error_response,
    gateway_client,
    scripted_transport,
)

PROJECT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_DIR / "src" / "nursing_incident_pattern"

FAKE_KEY = "sk-fake-token-0123456789abcdef"
FAKE_CONFIG = ModelConfig(
    base_url="http://model.internal.example",
    api_key=FAKE_KEY,
    model="fake-chat-model",
    embed_model="fake-embed-model",
    timeout_s=5.0,
)


def _gateway(responses, record=None, bodies=None) -> ModelGateway:
    client = httpx.Client(transport=scripted_transport(responses, record, bodies), timeout=5.0)
    return ModelGateway(FAKE_CONFIG, client=client)


# -- 配置读取与脱敏 ----------------------------------------------------------


def test_load_model_config_reads_env(monkeypatch):
    monkeypatch.setenv("MODEL_BASE_URL", "http://env-model.example/v1")
    monkeypatch.setenv("MODEL_API_KEY", "env-key")
    monkeypatch.setenv("MODEL_NAME", "env-chat")
    monkeypatch.setenv("MODEL_EMBED_NAME", "env-embed")
    monkeypatch.setenv("MODEL_TIMEOUT_S", "12")
    config = load_model_config()
    assert config.base_url == "http://env-model.example/v1"
    assert config.api_key == "env-key"
    assert config.model == "env-chat"
    assert config.embed_model == "env-embed"
    assert config.timeout_s == 12.0


def test_load_model_config_defaults(monkeypatch):
    for name in ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME", "MODEL_EMBED_NAME", "MODEL_TIMEOUT_S"):
        monkeypatch.delenv(name, raising=False)
    config = load_model_config()
    assert config.base_url == "" and config.api_key == ""
    assert config.timeout_s == 30.0, "超时缺省 30s"
    # 非法超时回退默认，不崩
    monkeypatch.setenv("MODEL_TIMEOUT_S", "abc")
    assert load_model_config().timeout_s == 30.0
    monkeypatch.setenv("MODEL_TIMEOUT_S", "-3")
    assert load_model_config().timeout_s == 30.0


def test_masked_view_never_contains_plaintext_key():
    config = ModelConfig("http://x/v1", FAKE_KEY, "m", "e", 5.0)
    masked = json.dumps(config.masked, ensure_ascii=False)
    assert FAKE_KEY not in masked
    assert "已配置" in masked
    assert mask_secret("") == "«未配置»"


def test_gateway_repr_is_masked():
    gateway = _gateway([chat_response("ok")])
    assert FAKE_KEY not in repr(gateway)
    assert "fake-chat-model" in repr(gateway)


def test_missing_config_raises_with_env_name():
    gateway = ModelGateway(ModelConfig("", "", "", "", 5.0), client=httpx.Client(transport=scripted_transport([])))
    with pytest.raises(GatewayError) as excinfo:
        gateway.chat("hi")
    assert "MODEL_NAME" in str(excinfo.value)
    with pytest.raises(GatewayError) as excinfo:
        ModelGateway(ModelConfig("", "k", "m", "", 5.0), client=httpx.Client(transport=scripted_transport([]))).chat("hi")
    assert "MODEL_BASE_URL" in str(excinfo.value)


# -- 协议替身联通：chat ------------------------------------------------------


def test_chat_roundtrip_with_request_assertions():
    record: list[httpx.Request] = []
    bodies: list[dict] = []
    gateway = _gateway([chat_response("这是草稿内容")], record, bodies)
    assert gateway.chat("请起草模式说明") == "这是草稿内容"

    request = record[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    body = bodies[0]
    assert body["model"] == "fake-chat-model"
    assert body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": "请起草模式说明"}]


def test_chat_messages_multiturn():
    record: list[httpx.Request] = []
    bodies: list[dict] = []
    gateway = _gateway([chat_response("ok")], record, bodies)
    gateway.chat_messages(
        [
            {"role": "system", "content": "你是协办起草助手"},
            {"role": "user", "content": "起草"},
        ]
    )
    assert len(bodies[0]["messages"]) == 2


# -- 协议替身联通：embeddings ------------------------------------------------


def test_embed_roundtrip():
    record: list[httpx.Request] = []
    bodies: list[dict] = []
    gateway = _gateway([embed_response([[0.1, 0.2], [0.3, 0.4]])], record, bodies)
    vectors = gateway.embed(["事件甲", "事件乙"])
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]
    assert record[0].url.path == "/v1/embeddings"
    assert bodies[0]["model"] == "fake-embed-model"
    assert bodies[0]["input"] == ["事件甲", "事件乙"]


def test_embed_falls_back_to_chat_model():
    config = ModelConfig(FAKE_CONFIG.base_url, FAKE_CONFIG.api_key, "chat-m", "", 5.0)
    bodies: list[dict] = []
    client = httpx.Client(transport=scripted_transport([embed_response([[1.0]])], None, bodies), timeout=5.0)
    gateway = ModelGateway(config, client=client)
    gateway.embed(["x"])
    assert bodies[0]["model"] == "chat-m"


def test_embed_empty_input_raises():
    gateway = _gateway([])
    with pytest.raises(GatewayError):
        gateway.embed([])


# -- 错误语义映射 ------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_explicit_not_silent(status: int):
    gateway = _gateway([error_response(status)])
    with pytest.raises(ModelAuthError) as excinfo:
        gateway.chat("hi")
    assert "MODEL_API_KEY" in str(excinfo.value), "凭据错误要提示配置项"


def test_rate_limited_maps_to_dedicated_error():
    gateway = _gateway([error_response(429)])
    with pytest.raises(ModelRateLimitedError):
        gateway.chat("hi")


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_errors_map_to_unreachable(status: int):
    gateway = _gateway([error_response(status)])
    with pytest.raises(ModelUnreachableError):
        gateway.chat("hi")


def test_timeout_maps_to_unreachable():
    gateway = _gateway([httpx.ConnectTimeout("boom")])
    with pytest.raises(ModelUnreachableError) as excinfo:
        gateway.chat("hi")
    assert "超时" in str(excinfo.value)


def test_connection_error_maps_to_unreachable():
    gateway = _gateway([httpx.ConnectError("refused")])
    with pytest.raises(ModelUnreachableError):
        gateway.chat("hi")


# -- 响应 schema 校验 --------------------------------------------------------


def test_non_json_body_is_schema_invalid():
    gateway = _gateway([httpx.Response(200, text="not json at all")])
    with pytest.raises(ModelSchemaError):
        gateway.chat("hi")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": "not-a-list"},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": 42}}]},
        {"choices": [{}]},
    ],
)
def test_malformed_chat_envelope_is_schema_invalid(payload):
    gateway = _gateway([httpx.Response(200, json=payload)])
    with pytest.raises(ModelSchemaError):
        gateway.chat("hi")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": []},
        {"data": [{}]},
        {"data": [{"embedding": []}]},
        {"data": [{"embedding": ["a", "b"]}]},
    ],
)
def test_malformed_embed_envelope_is_schema_invalid(payload):
    gateway = _gateway([httpx.Response(200, json=payload)])
    with pytest.raises(ModelSchemaError):
        gateway.embed(["x"])


# -- 日志无明文密钥 ----------------------------------------------------------


def test_logs_never_contain_plaintext_key(caplog):
    gateway = _gateway([chat_response("ok"), embed_response([[0.1]])])
    with caplog.at_level(logging.DEBUG):
        gateway.chat("请起草")
        gateway.embed(["y"])
    assert FAKE_KEY not in caplog.text
    assert "sk-fake" not in caplog.text


# -- 业务层隔离 --------------------------------------------------------------

#: 厂商 SDK 黑名单：src/ 里出现任何一个即违反「不耦合厂商 SDK」。
VENDOR_SDKS = ("openai", "anthropic", "zhipuai", "dashscope", "cohere", "mistralai", "google.generativeai")

#: 允许 import httpx 的**集成层**模块（各做各的 HTTP 协议对接）：
#: 模型网关、A2 正式接口取数、A3 只读视图取数、A4 出站写回。
#: 业务/判定层（naming / extraction / clustering / rules / anchoring /
#: state / review）一律不许——它们只依赖 ModelGateway 抽象与 errors 语义。
HTTPX_ALLOWED_PREFIXES = (
    "gateway",
    "ingest/api_reader",
    "ingest/view_reader",
    "writeback",
)


def _module_files() -> list[Path]:
    return sorted(p for p in SRC_DIR.rglob("*.py") if "__pycache__" not in str(p))


def test_no_vendor_sdk_imports_in_src():
    offenders = []
    pattern = re.compile(r"^\s*(?:import|from)\s+(openai|anthropic|zhipuai|dashscope|cohere|mistralai)\b", re.MULTILINE)
    for path in _module_files():
        text = path.read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            offenders.append(f"{path.relative_to(SRC_DIR)}:{match.group(1)}")
    assert not offenders, f"业务层耦合了厂商 SDK：{offenders}"
    assert VENDOR_SDKS, "黑名单非空（防呆）"


def test_core_business_modules_do_not_import_httpx():
    """业务/判定层只依赖 ModelGateway 抽象，不碰 httpx 细节；
    集成层（网关 / A2/A3 取数 / A4 写回）各做各的 HTTP 对接，允许 httpx。"""

    offenders = []
    pattern = re.compile(r"^\s*(?:import|from)\s+httpx\b", re.MULTILINE)
    for path in _module_files():
        relative = path.relative_to(SRC_DIR).as_posix()
        if relative.startswith(HTTPX_ALLOWED_PREFIXES):
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(relative)
    assert not offenders, f"业务/判定层不得直接 import httpx：{offenders}"
    # 防呆：naming / extraction 确在「不许」名单里（不是漏写）
    assert not any(o.startswith(("naming", "extraction", "clustering")) for o in offenders)


def test_gateway_satisfies_naming_backend_protocol():
    """NamingBackend 协议接线：真实网关能直接当命名后端用。"""

    from nursing_incident_pattern import naming

    payload = json.dumps(
        {
            "name": "测试族名",
            "factor_sentence": "共同因素句。",
            "departments": ["心内科"],
            "rule_candidates": ["R3"],
            "impact_scope": "影响范围。",
            "confidence": "high",
        },
        ensure_ascii=False,
    )
    gateway = _gateway([chat_response(payload)])
    backend: naming.NamingBackend = gateway  # 协议满足（chat(prompt)->str）
    result = naming.name_pattern(
        "P001",
        {
            "pattern_id": "P001",
            "batch_ref": "2026Q1",
            "quarter": "2026年第一季度",
            "event_count": 3,
            "factors": ("R3",),
            "departments": ("心内科",),
            "rule_candidates": ("R3",),
        },
        backend=backend,
    )
    assert result.generated is True
    assert result.name == "测试族名"


def test_gateway_unreachable_flows_into_naming_degradation():
    """网关不可达 → 命名降级标记（状态不推进的语义在 Task 12/44 断言）。"""

    from nursing_incident_pattern import naming

    gateway = _gateway([httpx.ConnectError("refused")])
    result = naming.name_pattern(
        "P002",
        {
            "pattern_id": "P002",
            "batch_ref": "2026Q1",
            "quarter": "2026年第一季度",
            "event_count": 1,
            "factors": ("R1",),
            "departments": ("骨科",),
            "rule_candidates": ("R1",),
        },
        backend=gateway,
    )
    assert result.generated is False
    assert result.name == naming.UNGENERATED_MARK
