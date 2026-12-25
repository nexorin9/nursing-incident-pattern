"""增量对拍验收（Task 35 · 核心差异化 M3）。

覆盖：按事件指纹识别新增行、新增行只重嵌入（嵌入调用数 ≤ 新增行数 × 层
数）、已确认模式族只读不改写、埋点计数（嵌入/模型/重算簇/新增行）、
**增量与全量在本批次事件归属逐条一致**、确定性。增量是优化路径不是分叉
路径。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.incremental import (
    EMBEDDING_LAYERS,
    CountingEmbeddingBackend,
    IncrementalRunner,
    event_fingerprint,
    known_fingerprints,
    run_full,
    verify_alignment,
)
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel
from nursing_incident_pattern.pattern_fid import PatternFam


def _event(no: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t35", incident_no=no, dept_code="D01", dept_dict_version="v1",
        reported_at="2026-01-05", narrative=narrative, source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )


# 本批事件：R1 命中 + reject（空经过）+ 一条已处理（指纹在基准里）
NEW_R1 = _event("E-new-1", "腕带未佩戴，呼叫床号给药")
NEW_REJECT = _event("E-new-2", "")
PROCESSED = _event("E-old-1", "交接班仅口头交代，记录未签字")


@pytest.fixture
def confirmed_families() -> list[PatternFam]:
    """上季度已确认模式族（只读区）。"""

    return [
        PatternFam(
            pattern_fid="PF-R4-confirmed", factors=("R4",), rule_id="R4",
            name="交接班记录与签字", quarter="2025Q4", confirmed=True,
        ),
        PatternFam(
            pattern_fid="PF-draft", factors=("R1",), rule_id="R1",
            name="草稿族", quarter="2026Q1", confirmed=False,  # 未确认，不进只读区
        ),
    ]


# -- 事件指纹识别新增行 ------------------------------------------------------


def test_event_fingerprint_stable():
    """指纹稳定：同事件号+经过 → 同指纹；不同 → 不同。"""

    assert event_fingerprint("E1", "经过A") == event_fingerprint("E1", "经过A")
    assert event_fingerprint("E1", "经过A") != event_fingerprint("E1", "经过B")
    assert event_fingerprint("E1", "经过A") != event_fingerprint("E2", "经过A")


def test_identify_new_events_by_fingerprint(confirmed_families):
    """按指纹识别新增行：已处理事件不重跑。"""

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    processed = known_fingerprints([PROCESSED])  # E-old-1 已处理
    events = [NEW_R1, NEW_REJECT, PROCESSED]
    new_events = runner.identify_new_events(events, processed)
    new_ids = {e.incident_no for e in new_events}
    assert new_ids == {"E-new-1", "E-new-2"}, "只识别新增行"
    assert "E-old-1" not in new_ids, "已处理事件不重跑"


def test_known_fingerprints_covers_processed():
    processed = known_fingerprints([PROCESSED, NEW_R1])
    assert event_fingerprint(PROCESSED.incident_no, PROCESSED.narrative) in processed
    assert len(processed) == 2


# -- 嵌入调用数 ≤ 新增行数 × 层数 -------------------------------------------


def test_embedding_calls_bounded_by_new_rows_times_layers(confirmed_families):
    """嵌入调用数 ≤ 新增行数 × 层数（新增行只重嵌入，已确认族不重嵌入）。"""

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    processed = known_fingerprints([PROCESSED])
    events = [NEW_R1, NEW_REJECT, PROCESSED]
    result = runner.run(events, confirmed_families, processed)

    assert result.counters.new_rows == 2
    # 嵌入调用 ≤ 新增行数 × 层数（3）
    assert result.counters.embedding_calls <= result.counters.new_rows * EMBEDDING_LAYERS
    # 新增行重嵌入 text_units + factors 两层 = 2 × 2 = 4
    assert result.counters.embedding_calls == result.counters.new_rows * 2
    assert backend.call_count == result.counters.embedding_calls


def test_patterns_layer_not_reembedded_for_confirmed(confirmed_families):
    """patterns 层属已确认族（只读），增量运行不重嵌入 → 调用数低于满层。"""

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    processed = known_fingerprints([])
    result = runner.run([NEW_R1], confirmed_families, processed)
    # 1 新增行 × 2 层（text_units+factors）= 2 < 1 × 3（patterns 层不重嵌入）
    assert result.counters.embedding_calls == 2
    assert result.counters.embedding_calls < result.counters.new_rows * EMBEDDING_LAYERS


# -- 已确认模式族只读不改写 --------------------------------------------------


def test_confirmed_families_not_modified(confirmed_families):
    """已确认模式族进入只读区：fid/因素/名称/证据不被改写。"""

    import copy

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    snapshot = copy.deepcopy(confirmed_families)
    processed = known_fingerprints([PROCESSED])
    result = runner.run([NEW_R1, NEW_REJECT, PROCESSED], confirmed_families, processed)

    # 已确认族原样不动
    assert confirmed_families == snapshot, "已确认族未被改写"
    # 只读区含已确认族 fid（不含草稿族）
    assert "PF-R4-confirmed" in result.readonly_families
    assert "PF-draft" not in result.readonly_families, "草稿族不进只读区"


def test_readonly_families_only_confirmed(confirmed_families):
    runner = IncrementalRunner(embedding_backend=CountingEmbeddingBackend())
    result = runner.run([NEW_R1], confirmed_families, known_fingerprints([]))
    assert result.readonly_families == ("PF-R4-confirmed",)


# -- 埋点计数 ----------------------------------------------------------------


def test_counters_recorded(confirmed_families):
    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    result = runner.run([NEW_R1, NEW_REJECT], confirmed_families, known_fingerprints([]))
    counters = result.counters
    assert counters.new_rows == 2
    assert counters.embedding_calls == 4  # 2 行 × 2 层
    assert counters.model_calls == 0, "确定性判定路径，模型未接入"
    assert counters.recomputed_clusters >= 0


def test_assignments_per_event(confirmed_families):
    """新增行逐事件归属（判定内核管道）。"""

    runner = IncrementalRunner(embedding_backend=CountingEmbeddingBackend())
    result = runner.run([NEW_R1, NEW_REJECT], confirmed_families, known_fingerprints([]))
    assert result.assignments["E-new-1"] == "R1"  # 腕带未佩戴 → R1
    assert result.assignments["E-new-2"] == "reject"  # 空经过 → 拒判
    assert set(result.new_event_ids) == {"E-new-1", "E-new-2"}


# -- 增量与全量对齐 ----------------------------------------------------------


def test_incremental_aligns_with_full_on_batch(confirmed_families):
    """本批次事件在增量运行与全量重跑中的族归属逐条一致。"""

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    processed = known_fingerprints([PROCESSED])
    events = [NEW_R1, NEW_REJECT, PROCESSED]

    inc_result = runner.run(events, confirmed_families, processed)
    full = run_full(events)  # 全量重跑参照

    ok, mismatches = verify_alignment(inc_result.assignments, full, inc_result.new_event_ids)
    assert ok, f"增量与全量归属应一致，不一致：{mismatches}"
    assert mismatches == []
    # 逐条核对新增事件归属
    for eid in inc_result.new_event_ids:
        assert inc_result.assignments[eid] == full[eid]


def test_alignment_detects_divergence():
    """对齐校验能发现分叉（不一致事件被列出）。"""

    inc = {"E1": "R1", "E2": "reject"}
    full = {"E1": "R1", "E2": "R4"}  # E2 分叉
    ok, mismatches = verify_alignment(inc, full, ["E1", "E2"])
    assert ok is False
    assert mismatches == ["E2"]


def test_alignment_full_batch_subset():
    """对齐只校验本批次（新增）事件，不要求全量集。"""

    inc = {"E1": "R1"}
    full = {"E1": "R1", "E2": "R4"}  # E2 不在本批次
    ok, mismatches = verify_alignment(inc, full, ["E1"])
    assert ok is True
    assert mismatches == []


# -- 边界与确定性 ------------------------------------------------------------


def test_no_new_events_no_embedding():
    """全部已处理（无新增行）→ 不嵌入、归属空。"""

    backend = CountingEmbeddingBackend()
    runner = IncrementalRunner(embedding_backend=backend)
    processed = known_fingerprints([PROCESSED])
    result = runner.run([PROCESSED], [], processed)
    assert result.counters.new_rows == 0
    assert result.counters.embedding_calls == 0
    assert backend.call_count == 0
    assert result.assignments == {}


def test_incremental_deterministic(confirmed_families):
    events = [NEW_R1, NEW_REJECT]
    processed = known_fingerprints([])
    first = IncrementalRunner(embedding_backend=CountingEmbeddingBackend()).run(events, confirmed_families, processed)
    second = IncrementalRunner(embedding_backend=CountingEmbeddingBackend()).run(events, confirmed_families, processed)
    assert first.assignments == second.assignments
    assert first.counters == second.counters
    assert first.new_event_ids == second.new_event_ids
