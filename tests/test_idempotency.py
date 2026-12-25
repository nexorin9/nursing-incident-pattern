"""批次级幂等与并发防护验收（Task 39 · 核心差异化 M6）。

覆盖：重复投递同一 batch_ref 不产生第二份报告（批次指纹 sha256(batch_ref|
pattern_id) 唯一约束）、协调器二次写回幂等命中不重发、**多线程并发写同一
批次报告唯一**、审计留痕完整（只增不改）、不同批次/模式各自成报告。

并发防护用线程锁保证 check-and-set 原子性；替身只在 tests/ 数据层。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import httpx
import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "tests"))

from fake_servers.writeback_server import (  # noqa: E402
    scripted_writeback_transport,
    written_back_response,
)
from nursing_incident_pattern.writeback import (  # noqa: E402
    STATUS_IDEMPOTENT_HIT,
    STATUS_WRITTEN_BACK,
    EvidenceRowPayload,
    WritebackClient,
    WritebackCoordinator,
    WritebackRequest,
    WritebackStore,
    idempotency_key,
)

BASE_URL = "https://qc.hospital.local"
TOKEN = "fake-token"


def _request(batch_ref: str = "2026Q1", pattern_id: str = "PAT-R1-001") -> WritebackRequest:
    return WritebackRequest(
        batch_ref=batch_ref, pattern_id=pattern_id, pattern_fid="PF-abc123",
        pattern_name="身份查对缺失族", involved_departments=("心内科",), event_count=3,
        evidence_rows=(EvidenceRowPayload("E001", 2, "以床号核对身份"),),
        rule_refs=("R1",), reviewer="护理部主任", reviewed_at="2026-03-01T10:00:00",
    )


def _client(responses) -> tuple[WritebackClient, list]:
    record: list[httpx.Request] = []
    transport = scripted_writeback_transport(responses, record)
    return WritebackClient(BASE_URL, TOKEN, client=httpx.Client(transport=transport)), record


# -- 批次指纹唯一约束 --------------------------------------------------------


def test_fingerprint_is_sha256_of_batch_and_pattern():
    """批次指纹 = sha256(batch_ref|pattern_id)（与出站幂等键同口径）。"""

    fp = WritebackStore.fingerprint("2026Q1", "PAT-R1-001")
    assert fp == idempotency_key("2026Q1", "PAT-R1-001")
    # 不同批次/模式 → 不同指纹
    assert fp != WritebackStore.fingerprint("2026Q2", "PAT-R1-001")
    assert fp != WritebackStore.fingerprint("2026Q1", "PAT-R1-002")


def test_store_if_absent_first_stores_rest_idempotent():
    """首次写入成功，重复写入幂等（不产生第二份报告）。"""

    store = WritebackStore()
    ok1, report1 = store.store_if_absent("2026Q1", "PAT-R1-001", {"b": 1}, STATUS_WRITTEN_BACK)
    ok2, report2 = store.store_if_absent("2026Q1", "PAT-R1-001", {"b": 1}, STATUS_WRITTEN_BACK)
    assert ok1 is True and ok2 is False
    assert report1.fingerprint == report2.fingerprint
    assert store.report_count() == 1, "重复投递不产生第二份报告"
    assert store.get("2026Q1", "PAT-R1-001") is report1


def test_different_batch_pattern_separate_reports():
    """不同批次/模式各自成报告（指纹唯一键不撞）。"""

    store = WritebackStore()
    store.store_if_absent("2026Q1", "PAT-R1-001", {"b": 1}, STATUS_WRITTEN_BACK)
    store.store_if_absent("2026Q1", "PAT-R4-002", {"b": 2}, STATUS_WRITTEN_BACK)
    store.store_if_absent("2026Q2", "PAT-R1-001", {"b": 3}, STATUS_WRITTEN_BACK)
    assert store.report_count() == 3


# -- 协调器二次写回幂等不重发 ------------------------------------------------


def test_coordinator_repeated_write_idempotent_no_resend():
    """协调器：首次写回落库，二次同请求幂等命中**不再出站**。"""

    client, record = _client([written_back_response(), written_back_response()])
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)
    req = _request()

    r1 = coordinator.write_back(req)
    assert r1.status == STATUS_WRITTEN_BACK
    assert store.report_count() == 1

    r2 = coordinator.write_back(req)
    assert r2.status == STATUS_IDEMPOTENT_HIT
    assert len(record) == 1, "二次写回幂等命中，不重发（store 已有指纹）"
    assert store.report_count() == 1, "不产生第二份报告"


# -- 多线程并发防护 ----------------------------------------------------------


def test_concurrent_store_same_batch_unique_report():
    """20 线程并发写同一批次指纹 → 只一份报告成功写入（锁保证原子）。"""

    store = WritebackStore()
    outcomes: list[bool] = []
    barrier = threading.Barrier(20)

    def worker():
        barrier.wait()  # 对齐起跑，最大化竞争
        ok, _report = store.store_if_absent("2026Q1", "PAT-R1-001", {"b": 1}, STATUS_WRITTEN_BACK)
        outcomes.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert outcomes.count(True) == 1, "只一个线程成功写入"
    assert outcomes.count(False) == 19
    assert store.report_count() == 1, "并发写同一批次报告唯一"


def test_concurrent_store_audit_complete():
    """并发写入后审计留痕完整（只记成功写入的那一份，只增不改）。"""

    store = WritebackStore()
    barrier = threading.Barrier(10)

    def worker():
        barrier.wait()
        store.store_if_absent("2026Q1", "PAT-R1-001", {"b": 1}, STATUS_WRITTEN_BACK)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    audit = store.audit_trail()
    stored = [entry for entry in audit if entry["action"] == "stored"]
    assert len(stored) == 1, "审计只记成功写入的一份"
    assert stored[0]["batch_ref"] == "2026Q1"
    assert stored[0]["pattern_id"] == "PAT-R1-001"
    assert store.report_count() == 1


def test_concurrent_coordinator_write_back_unique():
    """多线程并发经协调器写同一批次 → 报告唯一（store 锁兜底）。"""

    # 替身给足响应（并发下可能多次出站，store 锁保证只落一份）
    client, _record = _client([written_back_response() for _ in range(20)])
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)
    barrier = threading.Barrier(10)

    def worker():
        barrier.wait()
        coordinator.write_back(_request())

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert store.report_count() == 1, "并发写同一批次报告唯一"


def test_concurrent_different_batches_all_stored():
    """并发写不同批次 → 各自成报告（不互相挤占）。"""

    store = WritebackStore()
    barrier = threading.Barrier(8)

    def worker(idx: int):
        barrier.wait()
        store.store_if_absent("2026Q1", f"PAT-{idx:03d}", {"b": idx}, STATUS_WRITTEN_BACK)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert store.report_count() == 8, "不同批次/模式各自成报告"


# -- 落库状态与重试 ----------------------------------------------------------


def test_pending_writeback_not_stored_allows_retry():
    """pending_writeback 不落库 → 重试成功后才落一份报告（不重复）。"""

    from fake_servers.writeback_server import server_error_response

    store = WritebackStore()
    # 第一次：5xx 退避超次 → pending（协调器不存储）
    client_fail = WritebackClient(
        BASE_URL, TOKEN,
        client=httpx.Client(transport=scripted_writeback_transport(
            [server_error_response(500) for _ in range(4)])),
        sleeper=lambda s: None,
    )
    coordinator = WritebackCoordinator(client_fail, store)
    r1 = coordinator.write_back(_request())
    assert r1.status == "pending_writeback"
    assert store.report_count() == 0, "pending 不落库"

    # 第二次：重试成功 → 落一份报告
    client_ok, _rec2 = _client([written_back_response()])
    coordinator2 = WritebackCoordinator(client_ok, store)
    r2 = coordinator2.write_back(_request())
    assert r2.status == STATUS_WRITTEN_BACK
    assert store.report_count() == 1, "重试成功落一份报告"
    # 第三次：已落库 → 幂等命中不重发
    r3 = coordinator2.write_back(_request())
    assert r3.status == STATUS_IDEMPOTENT_HIT
    assert store.report_count() == 1, "仍只一份报告"
