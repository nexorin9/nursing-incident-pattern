"""增量对拍：新增批次只重嵌入、已确认模式库不重算（M3 · 核心差异化 · Task 35）。

跨季度增量运行**只重算新增事件行**——按事件指纹识别新增行，已确认模式族
进入**只读区**（不重算、不改名、不改证据）。埋点计数核对：嵌入调用数 ≤
新增行数 × 层数（三层嵌入字段见 Task 36：text_units / factors / patterns）；
模型调用数、重算簇数与新增行数一并记录。

**增量与全量对齐**：本轮只跑新增批次时，产出仍能与全量重跑在本批次事件上
对齐（逐事件归属一致）——增量是优化路径，不是分叉路径。判定归属用判定内核
管道（`gold_eval.final_family_assignment`：抽取 → 三态判定 → 主模式族），
逐事件确定性，故增量与全量对本批次事件的归属逐条一致。

只读区纪律：已确认模式族（confirmed=True）的 pattern_fid / 因素 / 名称 /
证据在增量运行中**不被改写**；新事件匹配既有族沿用 fid（Task 34），不
新建即不膨胀。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Protocol, Sequence

from .gold_eval import REJECT_LABEL, final_family_assignment
from .models import IncidentEvent
from .pattern_fid import PatternFam

#: 嵌入层数（三层嵌入字段：text_units / factors / patterns，Task 36）。
#: 新增行只重嵌入 text_units + factors 两层；patterns 层属已确认族（只读，
#: 不重嵌入），故嵌入调用数 ≤ 新增行数 × 3。
EMBEDDING_LAYERS = 3

#: 新增行重嵌入的层（patterns 层不重嵌入）。
_NEW_ROW_LAYERS = ("text_units", "factors")


class EmbeddingBackend(Protocol):
    """可注入嵌入后端（Task 35 计数用；真实三层嵌入在 Task 36）。"""

    @property
    def call_count(self) -> int:  # pragma: no cover - 协议定义
        ...

    def embed(self, text: str, layer: str) -> list[float]:  # pragma: no cover
        ...


@dataclass
class CountingEmbeddingBackend:
    """计数嵌入后端：记录调用次数，返回确定性占位向量（测试/埋点核对用）。"""

    call_count: int = 0
    dim: int = 8

    def embed(self, text: str, layer: str) -> list[float]:
        self.call_count += 1
        # 确定性占位向量（Task 36 接真实三层嵌入前，增量框架只核对调用数）
        seed = abs(hash((text[:16], layer))) % (self.dim or 1)
        return [float(seed + i) / (self.dim + 1) for i in range(self.dim)]


@dataclass(frozen=True)
class IncrementalCounters:
    """埋点计数：嵌入调用 / 模型调用 / 重算簇 / 新增行数。"""

    embedding_calls: int
    model_calls: int
    recomputed_clusters: int
    new_rows: int


@dataclass(frozen=True)
class IncrementalResult:
    """增量运行结果：新增事件归属 + 埋点计数 + 只读区。"""

    new_event_ids: tuple[str, ...]
    assignments: dict[str, str]  # 事件号 → 主模式族（rule_id 或 reject）
    counters: IncrementalCounters
    readonly_families: tuple[str, ...]  # 已确认族 fid（只读区，未改写）


def event_fingerprint(incident_no: str, narrative: str) -> str:
    """事件指纹（识别新增行）：事件号 + 经过的稳定哈希。"""

    payload = f"{incident_no}|{narrative.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def known_fingerprints(events: Sequence[IncidentEvent]) -> set[str]:
    """一批事件的指纹集（已处理行的基准）。"""

    return {event_fingerprint(e.incident_no, e.narrative) for e in events}


class IncrementalRunner:
    """增量运行入口：只重算新增行，已确认模式族只读。"""

    def __init__(self, embedding_backend: EmbeddingBackend | None = None) -> None:
        self._backend = embedding_backend if embedding_backend is not None else CountingEmbeddingBackend()

    def identify_new_events(
        self, events: Sequence[IncidentEvent], processed: set[str]
    ) -> list[IncidentEvent]:
        """按事件指纹识别新增行（指纹不在已处理集里的事件）。"""

        return [
            e for e in events
            if event_fingerprint(e.incident_no, e.narrative) not in processed
        ]

    def run(
        self,
        events: Sequence[IncidentEvent],
        confirmed_families: Sequence[PatternFam],
        processed_fingerprints: set[str],
    ) -> IncrementalResult:
        """增量运行：新增行重嵌入 + 判定归属；已确认族只读不改写。"""

        new_events = self.identify_new_events(events, processed_fingerprints)
        # 只读区：已确认族 fid（增量运行不重算、不改名、不改证据）
        readonly = tuple(f.pattern_fid for f in confirmed_families if f.confirmed)
        confirmed_rule_ids = {f.rule_id for f in confirmed_families if f.confirmed and f.rule_id}

        assignments: dict[str, str] = {}
        new_families: set[str] = set()
        embedding_calls_before = self._backend.call_count
        for event in new_events:
            # 新增行重嵌入（text_units + factors 两层；patterns 层属已确认族，不重嵌入）
            for layer in _NEW_ROW_LAYERS:
                self._backend.embed(event.narrative, layer)
            # 判定归属（判定内核管道，逐事件确定性）
            family, _hits, _signal = final_family_assignment(event.narrative)
            assignments[event.incident_no] = family
            if family != REJECT_LABEL and family not in confirmed_rule_ids:
                new_families.add(family)

        embedding_calls = self._backend.call_count - embedding_calls_before
        counters = IncrementalCounters(
            embedding_calls=embedding_calls,
            model_calls=0,  # 确定性判定路径，模型未接入（ai_role=core 降级）
            recomputed_clusters=len(new_families),
            new_rows=len(new_events),
        )
        return IncrementalResult(
            new_event_ids=tuple(e.incident_no for e in new_events),
            assignments=assignments,
            counters=counters,
            readonly_families=readonly,
        )


def run_full(events: Sequence[IncidentEvent]) -> dict[str, str]:
    """全量重跑参照：所有事件的判定归属（对齐校验用）。"""

    return {
        e.incident_no: final_family_assignment(e.narrative)[0]
        for e in events
    }


def verify_alignment(
    incremental_assignments: dict[str, str],
    full_assignments: dict[str, str],
    batch_event_ids: Sequence[str],
) -> tuple[bool, list[str]]:
    """增量与全量对齐校验：本批次事件归属逐条比对。

    返回 (是否全对齐, 不一致事件清单)。增量是优化路径，本批次归属须与
    全量重跑逐条一致（不一致即增量分叉，须排查）。
    """

    mismatches = [
        eid for eid in batch_event_ids
        if incremental_assignments.get(eid) != full_assignments.get(eid)
    ]
    return (not mismatches, mismatches)
