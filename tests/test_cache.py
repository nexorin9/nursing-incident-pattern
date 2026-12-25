"""网关响应缓存验收（Task 42 · 核心差异化 M8）。

覆盖：**坏条目即弃**（UnicodeDecodeError / JSONDecodeError 损坏条目删 +
计数 + 返回 None，不当命中）、**注入损坏后重跑结果与无缓存一致**、
**child(namespace) 命名空间隔离**（批次与季度互不串味、切换后不互相命中）、
损坏计数断言、损坏条目删除后重算、与 Task 41 管道集成（ResponseCache 实现
CacheStore 协议）。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.gateway.cache import (
    CacheStats,
    ResponseCache,
    batch_cache,
    quarter_cache,
)
from nursing_incident_pattern.gateway.middleware import (
    CountingRetrier,
    ModelMiddlewarePipeline,
    build_pipeline,
)


class ScriptedModel:
    """脚本化模型替身（缓存未命中/损坏时重算）。"""

    def __init__(self, response: str = "model-response"):
        self.response = response
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return f"{self.response}-{request}"


# -- 基本读写 + 指标 ---------------------------------------------------------


def test_basic_hit_miss_sets():
    cache = ResponseCache()
    assert cache.get("x") is None
    assert cache.stats.misses == 1
    cache.set("x", "value")
    assert cache.stats.sets == 1
    assert cache.get("x") == "value"
    assert cache.stats.hits == 1


def test_stats_defaults():
    stats = CacheStats()
    assert stats.hits == 0 and stats.misses == 0
    assert stats.corrupted == 0 and stats.sets == 0


# -- 坏条目即弃：JSONDecodeError --------------------------------------------


def test_corrupted_json_decode_error_discarded():
    """损坏 JSON 条目 → 删 + 计数 + 返回 None（不当命中）。"""

    cache = ResponseCache()
    cache.inject_corrupted("req", "{invalid json")  # 非法 JSON
    result = cache.get("req")
    assert result is None, "脏缓存不当命中"
    assert cache.stats.corrupted == 1
    assert cache.stats.hits == 0


def test_corrupted_entry_deleted_then_recompute():
    """损坏条目删除后，后续 get 是 miss（重算），损坏只计一次。"""

    cache = ResponseCache()
    cache.inject_corrupted("req", "{bad")
    assert cache.get("req") is None  # 损坏 → 删 + 计数
    assert len(cache) == 0, "损坏条目已删"
    # 第二次 get：条目已不在 → miss（不再 corrupted）
    assert cache.get("req") is None
    assert cache.stats.corrupted == 1, "损坏计数只一次"
    assert cache.stats.misses == 1


# -- 坏条目即弃：UnicodeDecodeError -----------------------------------------


def test_corrupted_unicode_decode_error_discarded():
    """非法 UTF-8 字节条目 → UnicodeDecodeError → 删 + 计数 + None。"""

    cache = ResponseCache()
    cache.inject_corrupted("req", b"\xff\xfe\x00invalid-utf8")  # 非法 UTF-8 字节
    result = cache.get("req")
    assert result is None
    assert cache.stats.corrupted == 1


# -- 注入损坏后重跑结果与无缓存一致（管道集成）-------------------------------


def test_corrupt_cache_rerun_matches_no_cache():
    """注入损坏缓存条目 → 管道重算 → 结果与无缓存一致（Task 42 验收）。"""

    # 无缓存基线
    model_base = ScriptedModel()
    baseline = model_base("req")

    # 有缓存但条目损坏 → 重算
    model = ScriptedModel()
    cache = ResponseCache()
    cache.inject_corrupted("req", "{broken")
    pipeline = build_pipeline(model, cache=cache, retrier=CountingRetrier())
    result = pipeline("req")

    assert result == baseline, "重跑结果与无缓存一致"
    assert cache.stats.corrupted == 1
    assert model.calls == 1, "损坏 miss → 重算调模型"


def test_corrupt_then_valid_cache_hit():
    """损坏重算后存有效缓存 → 第二次命中（不再调模型）。"""

    model = ScriptedModel()
    cache = ResponseCache()
    cache.inject_corrupted("req", "{broken")
    pipeline = build_pipeline(model, cache=cache)
    r1 = pipeline("req")  # 损坏 → 重算 → 存缓存
    r2 = pipeline("req")  # 命中缓存
    assert r1 == r2
    assert model.calls == 1, "第二次命中缓存不调模型"
    assert cache.stats.hits == 1


# -- child(namespace) 命名空间隔离 ------------------------------------------


def test_namespace_isolation_batch():
    """批次命名空间隔离：batch1 写的缓存 batch2 不命中（互不串味）。"""

    base = ResponseCache()
    batch_q1 = batch_cache(base, "2026Q1")
    batch_q2 = batch_cache(base, "2026Q2")

    batch_q1.set("req", "resp-q1")
    # batch_q2 切换后不互相命中
    assert batch_q2.get("req") is None, "命名空间切换后缓存不互相命中"
    assert batch_q2.stats.misses == 1
    # batch_q1 命中自己的
    assert batch_q1.get("req") == "resp-q1"
    assert batch_q1.stats.hits == 1


def test_namespace_isolation_quarter():
    """季度命名空间隔离。"""

    base = ResponseCache()
    q1 = quarter_cache(base, "2026Q1")
    q2 = quarter_cache(base, "2026Q2")
    q1.set("req", "q1-resp")
    assert q2.get("req") is None
    assert q1.get("req") == "q1-resp"


def test_child_shares_store_but_isolates_keys():
    """child 共享底层 store 但键带命名空间前缀隔离。"""

    base = ResponseCache()
    child_a = base.child("ns-a")
    child_b = base.child("ns-b")
    child_a.set("same-request", "value-a")
    # 同一请求，不同命名空间 → 不同键 → 不互相命中
    assert child_b.get("same-request") is None
    assert child_a.get("same-request") == "value-a"
    # 底层 store 共享（两个命名空间的条目都在）
    assert len(child_a) == 1 and len(child_b) == 0


def test_clear_per_namespace():
    """clear 只清本命名空间，不动其它。"""

    base = ResponseCache()
    b1 = batch_cache(base, "Q1")
    b2 = batch_cache(base, "Q2")
    b1.set("a", 1)
    b1.set("b", 2)
    b2.set("a", 3)
    assert len(b1) == 2 and len(b2) == 1
    b1.clear()
    assert len(b1) == 0
    assert len(b2) == 1, "clear 不影响其它命名空间"


def test_corrupted_isolated_per_namespace():
    """一个命名空间的损坏条目不影响其它命名空间。"""

    base = ResponseCache()
    b1 = batch_cache(base, "Q1")
    b2 = batch_cache(base, "Q2")
    b2.set("req", "valid-q2")
    b1.inject_corrupted("req", "{broken")  # b1 的 req 损坏
    assert b1.get("req") is None
    assert b1.stats.corrupted == 1
    # b2 的 req 完好（不同命名空间）
    assert b2.get("req") == "valid-q2"
    assert b2.stats.corrupted == 0


# -- ResponseCache 实现 CacheStore 协议（Task 41 管道）---------------------


def test_response_cache_satisfies_pipeline_protocol():
    """ResponseCache 有 get/set，可直接喂给 ModelMiddlewarePipeline。"""

    model = ScriptedModel()
    cache = ResponseCache()
    pipeline = ModelMiddlewarePipeline(model, cache=cache)
    assert pipeline("x") == "model-response-x"
    assert cache.stats.sets == 1
    # 第二次命中
    assert pipeline("x") == "model-response-x"
    assert model.calls == 1
    assert cache.stats.hits == 1
