"""网关响应缓存：坏条目即弃 + child() 命名空间（M8 · Task 42）。

ModelGateway 模型调用的响应缓存（实现 Task 41 管道的 `CacheStore` 协议）：

* **读写**：`set` 序列化存入、`get` 反序列化返回；
* **坏条目即弃**：`get` 遇到条目损坏（`UnicodeDecodeError` / `JSONDecodeError`，
  模拟磁盘/序列化损坏）时**删条目 + 计数 + 返回 None**，不把脏缓存当命中；
  调用方拿到 None 即重算，**重跑结果与无缓存时一致**；
* **child(namespace) 命名空间隔离**：键带命名空间前缀（按 `batch_ref` 与
  季度隔离），**批次与季度互不串味**，命名空间切换后缓存不互相命中。

`CacheStats` 采集 hits / misses / corrupted / sets，损坏计数供断言与可观测。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

#: 命名空间前缀与请求之间的分隔符（Unit Separator，不可见、不会出现在请求里）。
_NS_SEP = "\x1f"


@dataclass
class CacheStats:
    """缓存指标：命中 / 未命中 / 损坏即弃 / 写入。"""

    hits: int = 0
    misses: int = 0
    corrupted: int = 0  # 坏条目即弃计数（删条目 + 返回 None）
    sets: int = 0


class ResponseCache:
    """网关响应缓存（坏条目即弃 + child 命名空间隔离）。

    实现 Task 41 `CacheStore` 协议（`get` / `set`），可直接喂给
    `ModelMiddlewarePipeline(cache=...)`。
    """

    def __init__(self, store: dict | None = None, namespace: str = "default") -> None:
        # store 跨命名空间共享（child 复用底层 dict），键带命名空间前缀隔离
        self._store: dict = store if store is not None else {}
        self._namespace = namespace
        self.stats = CacheStats()

    def child(self, namespace: str) -> "ResponseCache":
        """按 `child(namespace)` 隔出一个命名空间（批次 / 季度互不串味）。"""

        return ResponseCache(store=self._store, namespace=namespace)

    @property
    def namespace(self) -> str:
        return self._namespace

    def _key(self, request: object) -> str:
        return f"{self._namespace}{_NS_SEP}{request}"

    def get(self, request: object):
        """读缓存；坏条目即弃（删 + 计数 + 返回 None，不当命中）。"""

        key = self._key(request)
        if key not in self._store:
            self.stats.misses += 1
            return None
        raw = self._store[key]
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            # 损坏条目：删条目 + 计数 + 返回 None（调用方重算，结果与无缓存一致）
            del self._store[key]
            self.stats.corrupted += 1
            return None
        self.stats.hits += 1
        return value

    def set(self, request: object, response: object) -> None:
        """写缓存（序列化存入）。"""

        key = self._key(request)
        self._store[key] = json.dumps(response, ensure_ascii=False)
        self.stats.sets += 1

    def inject_corrupted(self, request: object, corrupted_raw: object) -> None:
        """注入损坏缓存条目（测试用：模拟磁盘/序列化损坏的脏数据）。"""

        self._store[self._key(request)] = corrupted_raw

    def __len__(self) -> int:
        """本命名空间下的条目数。"""

        prefix = f"{self._namespace}{_NS_SEP}"
        return sum(1 for key in self._store if key.startswith(prefix))

    def clear(self) -> None:
        """清空本命名空间条目（不动其它命名空间）。"""

        prefix = f"{self._namespace}{_NS_SEP}"
        for key in [k for k in self._store if k.startswith(prefix)]:
            del self._store[key]


def batch_cache(base: ResponseCache, batch_ref: str) -> ResponseCache:
    """按批次号隔出缓存命名空间（`batch:{batch_ref}`）。"""

    return base.child(f"batch:{batch_ref}")


def quarter_cache(base: ResponseCache, quarter: str) -> ResponseCache:
    """按季度隔出缓存命名空间（`quarter:{quarter}`）。"""

    return base.child(f"quarter:{quarter}")
