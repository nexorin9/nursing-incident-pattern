"""错误语义分类 + 可审计调用元数据 + 模型不可达降级（M8 · Task 44）。

**错误语义五类**（各自分流：哪些重试、哪些直接失败并记原因）：

* `timeout` —— 超时（可重试，退避）；
* `connection` —— 连接失败（可重试，退避）；
* `http_4xx` —— 客户端错误 401/403/429 等（**不重试**，直接失败记原因；
  凭据问题要人看得见，429 由限流中间件 Task 41 处理）；
* `http_5xx` —— 服务端错误（**重试**，指数退避）；
* `schema_invalid` —— 响应不合 schema（**不重试**，Task 19 重试一次后转人工）。

**可审计调用元数据**（`CallMetadata`）：模型名、耗时、重试次数、缓存命中、
限流等待、调用来源批次与族 id，**不含明文密钥**（落 model_calls 表的
metadata_json 与审计日志一律脱敏；打印配置走 `config.mask_secret`）。

**模型不可达降级**（`degrade_on_unreachable`）：走确定性基线——仍出候选簇
（因素共现图 + 标签传播 + 模块度，无模型）、事件计数、科室归集与可判定
条款（R1/R3/R4/R6/R7 确定性算子）；**命名与说明标「未生成（模型不可达）」**，
**状态停在 draft 不推进**（与 Task 12 状态机同纪律：机器/模型产出的唯一
允许状态是 draft），**窗口顶栏红条提示**（topbar_alert），**不静默改数据**。
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Sequence

# -- 错误语义五类 ------------------------------------------------------------

ERROR_TIMEOUT = "timeout"
ERROR_CONNECTION = "connection"
ERROR_HTTP_4XX = "http_4xx"
ERROR_HTTP_5XX = "http_5xx"
ERROR_SCHEMA_INVALID = "schema_invalid"

#: 可重试错误类型（5xx/超时/连接是瞬态，退避重试；4xx/schema 不重试）。
RETRYABLE_ERRORS = frozenset({ERROR_TIMEOUT, ERROR_CONNECTION, ERROR_HTTP_5XX})

#: 可判定条款（确定性算子，无需模型）——降级基线仍产出这些条款的候选。
DETERMINABLE_CLAUSES: tuple[str, ...] = ("R1", "R3", "R4", "R6", "R7")

#: 模型不可达时命名/说明的标注。
NOT_GENERATED = "未生成（模型不可达）"


def classify_error(exc: BaseException) -> str:
    """把模型调用错误分类为五类之一（timeout/connection/http_4xx/http_5xx/
    schema_invalid）。兼容 httpx 原始异常与 Task 11 网关异常层次。"""

    import httpx

    from ..errors import (
        ModelAuthError,
        ModelRateLimitedError,
        ModelSchemaError,
        ModelUnreachableError,
    )

    if isinstance(exc, httpx.TimeoutException):
        return ERROR_TIMEOUT
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return ERROR_CONNECTION
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status >= 500:
            return ERROR_HTTP_5XX
        return ERROR_HTTP_4XX
    if isinstance(exc, (ModelAuthError, ModelRateLimitedError)):
        # 401/403 凭据 + 429 限流都是 4xx（不重试；429 由限流中间件处理）
        return ERROR_HTTP_4XX
    if isinstance(exc, ModelSchemaError):
        return ERROR_SCHEMA_INVALID
    if isinstance(exc, ModelUnreachableError):
        # ModelUnreachableError 打包了超时/连接/5xx；按 cause 细分
        cause = exc.__cause__
        if cause is not None and cause is not exc:
            return classify_error(cause)
        return ERROR_CONNECTION  # 无 cause 时默认连接失败（可重试）
    if isinstance(exc, json.JSONDecodeError):
        return ERROR_SCHEMA_INVALID
    return ERROR_CONNECTION  # 兜底：连接类（可重试）


def is_retryable(error_type: str) -> bool:
    """该错误类型是否可重试（5xx/超时/连接可重试；4xx/schema 不重试）。"""

    return error_type in RETRYABLE_ERRORS


# -- 可审计调用元数据 --------------------------------------------------------


@dataclass(frozen=True)
class CallMetadata:
    """一次模型调用的可审计元数据（**不含明文密钥**）。"""

    model_name: str
    purpose: str  # chat | embeddings | naming | extraction | scoring | ...
    batch_ref: str
    pattern_id: str
    latency_ms: float = 0.0
    retries: int = 0
    cache_hit: bool = False
    rate_limit_wait: float = 0.0
    error_type: str = ""  # 失败时的错误语义分类

    def to_audit_dict(self) -> dict:
        """审计字典（落 model_calls.metadata_json / 日志；无明文密钥）。

        只含模型名、耗时、重试、缓存命中、限流等待、批次与族 id、错误类型；
        **绝不含 api_key/token**（凭据只进请求头，审计面脱敏）。
        """

        return {
            "model": self.model_name,
            "purpose": self.purpose,
            "batch_ref": self.batch_ref,
            "pattern_id": self.pattern_id,
            "latency_ms": round(self.latency_ms, 3),
            "retries": self.retries,
            "cache_hit": self.cache_hit,
            "rate_limit_wait": round(self.rate_limit_wait, 3),
            "error_type": self.error_type,
        }

    def to_model_call_row(self, namespace: str = "default") -> dict:
        """映射到 model_calls 表行（Task 18 storage；metadata_json 无密钥）。"""

        return {
            "namespace": namespace,
            "batch_ref": self.batch_ref,
            "pattern_id": self.pattern_id,
            "model": self.model_name,
            "purpose": self.purpose,
            "latency_ms": self.latency_ms,
            "retries": self.retries,
            "cache_hit": 1 if self.cache_hit else 0,
            "rate_limit_wait": self.rate_limit_wait,
            "metadata_json": json.dumps(self.to_audit_dict(), ensure_ascii=False),
        }


# -- 模型不可达降级 ----------------------------------------------------------


@dataclass(frozen=True)
class DegradedResult:
    """模型不可达时的降级输出（确定性基线，状态停 draft）。"""

    candidate_clusters: tuple  # 候选簇（确定性聚类，无模型）
    event_count: int  # 事件计数
    dept_aggregation: dict  # 科室归集（dept_code → 事件数）
    determinable_clauses: tuple[str, ...]  # 命中的可判定条款（R1/R3/R4/R6/R7）
    naming_status: str  # 「未生成（模型不可达）」
    description_status: str  # 「未生成（模型不可达）」
    state: str  # draft（不推进）
    topbar_alert: dict  # 窗口顶栏红条提示


def degrade_on_unreachable(events: Sequence) -> DegradedResult:
    """模型不可达降级：确定性基线出候选簇/事件计数/科室归集/可判定条款。

    `events` 是 `IncidentEvent` 序列。命名与说明标「未生成（模型不可达）」，
    状态停 draft（不推进），顶栏红条提示，不静默改数据。
    """

    from ..clustering import (
        WEIGHT_JACCARD,
        ModularityOptimizer,
        build_factor_graph,
        clusters_from_partition,
        label_propagation,
        partition_from_lp,
        weights_from_graph,
    )
    from ..extraction import extract_event
    from ..state import PatternState
    from ..verdict_operators import verdict_event

    # 确定性聚类（候选簇，无模型）
    extractions = [extract_event(e) for e in events]
    graph = build_factor_graph(extractions)
    clusters: tuple = ()
    if graph.nodes:
        lp = label_propagation(graph, criterion=WEIGHT_JACCARD, threshold=0.0)
        partition = partition_from_lp(lp)
        weights = weights_from_graph(graph, criterion=WEIGHT_JACCARD, threshold=0.0)
        optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
        improved = optimizer.improve(partition)
        clusters = clusters_from_partition(graph, improved.partition, prefix="DG")

    # 事件计数 + 科室归集
    event_count = len(events)
    dept_counter = Counter(getattr(e, "dept_code", "") or "«未知科室»" for e in events)
    dept_aggregation = dict(sorted(dept_counter.items()))

    # 可判定条款命中（R1/R3/R4/R6/R7 确定性算子）
    determinable: set[str] = set()
    for extraction in extractions:
        verdict = verdict_event(extraction)
        for rule_id in verdict.hit_rules():
            if rule_id in DETERMINABLE_CLAUSES:
                determinable.add(rule_id)

    return DegradedResult(
        candidate_clusters=clusters,
        event_count=event_count,
        dept_aggregation=dept_aggregation,
        determinable_clauses=tuple(sorted(determinable)),
        naming_status=NOT_GENERATED,
        description_status=NOT_GENERATED,
        # 状态停 draft（机器/模型产出的唯一允许状态，不推进）
        state=PatternState.DRAFT.value,
        topbar_alert={
            "level": "error",
            "message": (
                f"模型不可达，已降级确定性基线：仍出候选簇 {len(clusters)} 个、"
                f"事件 {event_count} 起、可判定条款 {sorted(determinable) or '无'}；"
                f"命名与说明{NOT_GENERATED}；状态停 draft 不推进，不静默改数据"
            ),
        },
    )
