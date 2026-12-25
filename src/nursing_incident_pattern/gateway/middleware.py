"""网关中间件管道：计数 → 缓存 → 重试 → 限流 → 指标（M8 · Task 41）。

按源产品 `github_ref/graphrag/.../middleware/with_middleware_pipeline.py`
的管道形状装配单一 ModelGateway 的模型调用路径。**顺序固定**为：

    计数(count) → 缓存(cache) → 重试(retry) → 限流(rate_limit) → 指标(metrics) → 模型调用

顺序写进单测断言（`STAGE_ORDER` + `PipelineTrace`），防止后来者调乱。

**重试与限流的先后关系**（源产品注释同语义）：重试中间件在限流**之外**
（执行顺序上 retry 包着 rate_limit），所以**重试发生后必须重新排限流**
（退避后再等额度）——避免线程对着端点快速重试、加剧限流冷却。每次重试
尝试都重新进入 rate_limit 阶段（trace 里 rate_limit 出现多次即此证据）。

各阶段指标采集（`PipelineMetrics`）：调用次数（count）、缓存命中（cache）、
重试次数（retry）、**限流等待时长进指标**（rate_limit）、耗时（metrics）。

凭据/异常语义复用 `errors.py`：可重试瞬态错误默认
`ModelUnreachableError`（超时/5xx/连接失败）与 `ModelRateLimitedError`
（429）；`ModelAuthError`（401/403 凭据问题）**不重试**（显式报错给人看，
重试无益）；`ModelSchemaError` 不在默认重试集（Task 19 重试一次后转人工，
语义不同）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence

from ..errors import ModelRateLimitedError, ModelUnreachableError

#: 固定管道顺序（写进单测断言，防止后来者调乱）。
STAGE_ORDER: tuple[str, ...] = ("count", "cache", "retry", "rate_limit", "metrics")

#: 默认可重试瞬态错误（超时/5xx/连接失败 + 429 限流）。
DEFAULT_RETRY_ON: tuple[type[BaseException], ...] = (
    ModelUnreachableError,
    ModelRateLimitedError,
)


class TransientError(RuntimeError):
    """触发重试的瞬态错误基类（与 errors 层次兼容；默认重试集见 DEFAULT_RETRY_ON）。"""


class CacheStore(Protocol):
    """缓存协议：按 request 取/存响应。"""

    def get(self, request: object) -> object | None:  # pragma: no cover - 协议
        ...

    def set(self, request: object, response: object) -> None:  # pragma: no cover - 协议
        ...


class RateLimiter(Protocol):
    """限流协议：acquire 等待额度，返回等待秒数（进指标）。"""

    def acquire(self) -> float:  # pragma: no cover - 协议
        ...


class Retrier(Protocol):
    """重试协议：最大重试次数 + 退避（退避后重新排限流）。"""

    @property
    def max_retries(self) -> int:  # pragma: no cover - 协议
        ...

    def backoff(self, attempt: int) -> None:  # pragma: no cover - 协议
        ...


@dataclass
class PipelineMetrics:
    """各阶段指标采集。"""

    calls: int = 0  # 调用次数（count）
    cache_hits: int = 0  # 缓存命中（cache）
    retries: int = 0  # 重试次数（retry）
    rate_limit_wait_s: float = 0.0  # 限流等待时长（rate_limit，进指标）
    elapsed_s: float = 0.0  # 模型调用耗时（metrics）


@dataclass
class PipelineTrace:
    """管道阶段轨迹（顺序断言用）：每次进入一个阶段记一名。"""

    stages: list[str] = field(default_factory=list)

    def record(self, stage: str) -> None:
        self.stages.append(stage)

    @property
    def rate_limit_entries(self) -> int:
        """rate_limit 阶段进入次数（>1 即重试后重新排限流的证据）。"""

        return self.stages.count("rate_limit")


@dataclass
class DictCache:
    """简单字典缓存（CacheStore 默认实现；测试/轻量场景用）。"""

    _store: dict = field(default_factory=dict)

    def get(self, request: object) -> object | None:
        return self._store.get(request)

    def set(self, request: object, response: object) -> None:
        self._store[request] = response


@dataclass
class FixedRateLimiter:
    """固定等待限流器（acquire 返回固定等待秒数；测试/退避口径用）。"""

    wait_s: float = 0.0

    def acquire(self) -> float:
        return self.wait_s


@dataclass
class CountingRetrier:
    """计数重试器：固定最大重试次数，backoff 记录尝试（不真等待，测试用）。"""

    max_retries: int = 3
    backoff_attempts: list[int] = field(default_factory=list)

    def backoff(self, attempt: int) -> None:
        self.backoff_attempts.append(attempt)


class ModelMiddlewarePipeline:
    """固定顺序管道：计数 → 缓存 → 重试 → 限流 → 指标 → 模型调用。

    `model_fn(request)` 是模型调用（ModelGateway.chat/embed 或测试替身）。
    重试在限流之外：每次重试尝试（退避后）重新进入 rate_limit 阶段。
    """

    def __init__(
        self,
        model_fn: Callable[[object], object],
        cache: CacheStore | None = None,
        rate_limiter: RateLimiter | None = None,
        retrier: Retrier | None = None,
        retry_on: Sequence[type[BaseException]] = DEFAULT_RETRY_ON,
    ) -> None:
        self._model_fn = model_fn
        self._cache = cache
        self._rate_limiter = rate_limiter
        self._retrier = retrier
        self._retry_on = tuple(retry_on)
        self.metrics = PipelineMetrics()
        self.trace = PipelineTrace()

    def __call__(self, request: object) -> object:
        return self._stage_count(request)

    # -- 各阶段（固定顺序，进入即记 trace）----------------------------------

    def _stage_count(self, request: object) -> object:
        self.trace.record("count")
        self.metrics.calls += 1
        return self._stage_cache(request)

    def _stage_cache(self, request: object) -> object:
        self.trace.record("cache")
        if self._cache is not None:
            cached = self._cache.get(request)
            if cached is not None:
                # 缓存命中：短路返回，不进入 retry/rate_limit/metrics
                self.metrics.cache_hits += 1
                return cached
            response = self._stage_retry(request)
            self._cache.set(request, response)
            return response
        return self._stage_retry(request)

    def _stage_retry(self, request: object) -> object:
        self.trace.record("retry")
        max_retries = self._retrier.max_retries if self._retrier is not None else 0
        attempt = 0
        while True:
            try:
                # 每次尝试（含退避后的重试）都重新进入 rate_limit
                return self._stage_rate_limit(request)
            except self._retry_on:
                attempt += 1
                if attempt > max_retries:
                    raise
                self.metrics.retries += 1
                if self._retrier is not None:
                    self._retrier.backoff(attempt)

    def _stage_rate_limit(self, request: object) -> object:
        self.trace.record("rate_limit")
        if self._rate_limiter is not None:
            wait = self._rate_limiter.acquire()
            if wait:
                # 限流等待时长进指标
                self.metrics.rate_limit_wait_s += wait
        return self._stage_metrics(request)

    def _stage_metrics(self, request: object) -> object:
        self.trace.record("metrics")
        start = time.perf_counter()
        try:
            return self._model_fn(request)
        finally:
            self.metrics.elapsed_s += time.perf_counter() - start


def build_pipeline(
    model_fn: Callable[[object], object],
    cache: CacheStore | None = None,
    rate_limiter: RateLimiter | None = None,
    retrier: Retrier | None = None,
    retry_on: Sequence[type[BaseException]] = DEFAULT_RETRY_ON,
) -> ModelMiddlewarePipeline:
    """装配固定顺序管道（计数 → 缓存 → 重试 → 限流 → 指标 → 模型调用）。"""

    return ModelMiddlewarePipeline(model_fn, cache, rate_limiter, retrier, retry_on)
