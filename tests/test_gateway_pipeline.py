"""网关中间件管道验收（Task 41 · 核心差异化 M8）。

覆盖：**固定顺序断言**（计数 → 缓存 → 重试 → 限流 → 指标，写进单测防
后来者调乱）、**重试后重新排限流**（退避后再等额度，rate_limit 多次进入）、
限流等待时长进指标、缓存命中短路、指标采集（调用/命中/重试/等待/耗时）、
凭据错误不重试、重试封顶后抛错。

管道形状照源产品 with_middleware_pipeline.py；重试在限流之外，每次重试
尝试重新进入 rate_limit。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.errors import (
    ModelAuthError,
    ModelRateLimitedError,
    ModelUnreachableError,
)
from nursing_incident_pattern.gateway.middleware import (
    DEFAULT_RETRY_ON,
    STAGE_ORDER,
    CountingRetrier,
    DictCache,
    FixedRateLimiter,
    ModelMiddlewarePipeline,
    PipelineMetrics,
    build_pipeline,
)


class ScriptedModel:
    """脚本化模型替身：前 N 次抛指定瞬态错误，之后成功。"""

    def __init__(self, failures: int = 0, error_factory=None):
        self.failures_remaining = failures
        self._error_factory = error_factory or (lambda: ModelUnreachableError("transient"))
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        if self.failures_remaining > 0:
            self.failures_remaining -= 1
            raise self._error_factory()
        return f"response-{request}"


# -- 固定顺序断言 ------------------------------------------------------------


def test_stage_order_constant_is_fixed():
    """管道顺序固定写进常量（防后来者调乱）。"""

    assert STAGE_ORDER == ("count", "cache", "retry", "rate_limit", "metrics")
    assert DEFAULT_RETRY_ON == (ModelUnreachableError, ModelRateLimitedError)


def test_pipeline_executes_in_fixed_order():
    """单次成功调用：trace 严格按 计数→缓存→重试→限流→指标 顺序。"""

    model = ScriptedModel(failures=0)
    pipeline = build_pipeline(model, retrier=CountingRetrier())
    result = pipeline("req")
    assert result == "response-req"
    assert pipeline.trace.stages == list(STAGE_ORDER), "执行顺序须与 STAGE_ORDER 一致"


def test_order_holds_under_changes():
    """顺序断言在改动下仍成立（多次调用、带限流/缓存配置顺序不变）。"""

    model = ScriptedModel(failures=0)
    pipeline = ModelMiddlewarePipeline(
        model, cache=DictCache(), rate_limiter=FixedRateLimiter(wait_s=0.01),
        retrier=CountingRetrier(max_retries=2),
    )
    pipeline("a")
    pipeline("b")
    # 前 5 个阶段顺序固定（count→cache→retry→rate_limit→metrics）
    assert pipeline.trace.stages[:5] == list(STAGE_ORDER)
    assert pipeline.metrics.calls == 2


# -- 重试后重新排限流 --------------------------------------------------------


def test_retry_reenters_rate_limit():
    """重试发生后重新排限流：rate_limit 多次进入（退避后再等额度）。"""

    model = ScriptedModel(failures=2)  # 失败 2 次，第 3 次成功
    retrier = CountingRetrier(max_retries=3)
    pipeline = build_pipeline(
        model, rate_limiter=FixedRateLimiter(wait_s=0.1), retrier=retrier
    )
    result = pipeline("req")
    assert result == "response-req"
    # rate_limit 进入 3 次（1 初始 + 2 重试）——重试重新排限流的证据
    assert pipeline.trace.rate_limit_entries == 3
    assert pipeline.metrics.retries == 2
    assert retrier.backoff_attempts == [1, 2], "退避后再重试"
    # trace 前缀固定顺序，之后 rate_limit/metrics 随重试重复
    assert pipeline.trace.stages[:5] == ["count", "cache", "retry", "rate_limit", "metrics"]
    assert pipeline.trace.stages[5:] == ["rate_limit", "metrics", "rate_limit", "metrics"]


def test_retry_on_rate_limited_error():
    """429 限流错误（ModelRateLimitedError）也在重试集内。"""

    model = ScriptedModel(failures=1, error_factory=lambda: ModelRateLimitedError("429"))
    retrier = CountingRetrier(max_retries=3)
    pipeline = build_pipeline(model, retrier=retrier)
    result = pipeline("req")
    assert result == "response-req"
    assert pipeline.metrics.retries == 1


def test_retries_capped_then_raise():
    """重试封顶（max_retries）后抛错，不无限重试。"""

    model = ScriptedModel(failures=99)  # 一直失败
    retrier = CountingRetrier(max_retries=2)
    pipeline = build_pipeline(model, retrier=retrier)
    with pytest.raises(ModelUnreachableError):
        pipeline("req")
    assert pipeline.metrics.retries == 2, "重试 2 次后封顶"
    assert model.calls == 3, "1 初始 + 2 重试"


# -- 凭据错误不重试 ----------------------------------------------------------


def test_auth_error_not_retried():
    """ModelAuthError（401/403 凭据问题）不重试：显式报错给人看，重试无益。"""

    model = ScriptedModel(failures=99, error_factory=lambda: ModelAuthError("bad token"))
    retrier = CountingRetrier(max_retries=3)
    pipeline = build_pipeline(model, retrier=retrier)
    with pytest.raises(ModelAuthError):
        pipeline("req")
    assert pipeline.metrics.retries == 0, "凭据错误不重试"
    assert model.calls == 1, "只调一次"
    assert retrier.backoff_attempts == [], "无退避"


def test_auth_error_not_in_default_retry_set():
    assert ModelAuthError not in DEFAULT_RETRY_ON


# -- 限流等待进指标 ----------------------------------------------------------


def test_rate_limit_wait_in_metrics():
    """限流等待时长进指标（rate_limit_wait_s 累加）。"""

    model = ScriptedModel(failures=0)
    pipeline = build_pipeline(model, rate_limiter=FixedRateLimiter(wait_s=0.25))
    pipeline("req")
    assert pipeline.metrics.rate_limit_wait_s == pytest.approx(0.25)


def test_rate_limit_wait_accumulates_across_retries():
    """重试重新排限流 → 等待时长累加进指标。"""

    model = ScriptedModel(failures=1)
    retrier = CountingRetrier(max_retries=3)
    pipeline = build_pipeline(
        model, rate_limiter=FixedRateLimiter(wait_s=0.1), retrier=retrier
    )
    pipeline("req")
    # 2 次进入 rate_limit（1 初始 + 1 重试）→ 等待累加 0.2
    assert pipeline.trace.rate_limit_entries == 2
    assert pipeline.metrics.rate_limit_wait_s == pytest.approx(0.2)


# -- 缓存命中短路 ------------------------------------------------------------


def test_cache_hit_short_circuits():
    """缓存命中：短路返回，不进入 retry/rate_limit/metrics，模型不调用。"""

    model = ScriptedModel(failures=0)
    cache = DictCache()
    cache.set("req", "cached-response")
    pipeline = build_pipeline(model, cache=cache)
    result = pipeline("req")
    assert result == "cached-response"
    assert pipeline.metrics.cache_hits == 1
    assert model.calls == 0, "缓存命中模型不调用"
    assert pipeline.trace.stages == ["count", "cache"], "命中短路（无 retry/rate_limit/metrics）"


def test_cache_miss_stores_then_hit():
    """缓存未命中 → 调模型 → 存缓存；第二次命中。"""

    model = ScriptedModel(failures=0)
    cache = DictCache()
    pipeline = build_pipeline(model, cache=cache)
    r1 = pipeline("req")
    r2 = pipeline("req")
    # 第一次未命中调模型并存缓存，第二次命中返回缓存值
    assert r1 == "response-req"
    assert r2 == "response-req"
    assert model.calls == 1, "第二次命中缓存不再调模型"
    assert pipeline.metrics.cache_hits == 1


# -- 指标采集 ----------------------------------------------------------------


def test_metrics_calls_and_elapsed():
    model = ScriptedModel(failures=0)
    pipeline = build_pipeline(model)
    pipeline("req1")
    pipeline("req2")
    assert pipeline.metrics.calls == 2
    assert pipeline.metrics.elapsed_s > 0, "模型调用耗时进指标"


def test_metrics_defaults():
    metrics = PipelineMetrics()
    assert metrics.calls == 0 and metrics.cache_hits == 0 and metrics.retries == 0
    assert metrics.rate_limit_wait_s == 0.0 and metrics.elapsed_s == 0.0


def test_no_optional_stages_still_ordered():
    """无缓存/限流/重试配置时，顺序仍为 count→cache→retry→rate_limit→metrics。"""

    model = ScriptedModel(failures=0)
    pipeline = ModelMiddlewarePipeline(model)  # 全 None
    pipeline("req")
    assert pipeline.trace.stages == list(STAGE_ORDER)


def test_build_pipeline_returns_pipeline():
    pipeline = build_pipeline(ScriptedModel())
    assert isinstance(pipeline, ModelMiddlewarePipeline)
