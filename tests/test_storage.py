"""SQLite 持久化验收（Task 18 · M9）。

覆盖：十二类表落盘、child(namespace) 批次隔离（两批次并存互不污染）、
事务回滚、幂等键唯一约束、批次元数据含 dept_dict_version、用 tests/samples
重建事件表后行数与去重事件数一致、复核/审计/更正记录持久化（接 Task 12
领域对象）、模型调用账。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel
from nursing_incident_pattern.review import ReviewLedger
from nursing_incident_pattern.state import PatternState, PatternStateMachine
from nursing_incident_pattern.storage import TABLES, Database, Repository, idempotency_key
from nursing_incident_pattern.ingest.file_reader import CsvFileReader

PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_DIR / "tests" / "samples"


def _event(incident_no: str, batch_ref: str = "b", dept: str = "心内科", narrative: str = "以床号核对身份。") -> IncidentEvent:
    return IncidentEvent(
        batch_ref=batch_ref,
        incident_no=incident_no,
        dept_code=dept,
        dept_dict_version="2026Q1",
        reported_at="2026-03-01",
        narrative=narrative,
        source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
        source_file="test.csv",
        source_line=2,
    )


# -- schema：十二类表 --------------------------------------------------------


def test_twelve_tables_created(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        rows = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        tables = {row[0] for row in rows}
        for table in TABLES:
            assert table in tables, f"缺表 {table}"
        assert len(TABLES) == 12


def test_idempotency_unique_index(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        # idempotency_key 上有 UNIQUE 索引
        indexes = db.execute("PRAGMA index_list(idempotency)").fetchall()
        unique_indexes = [idx for idx in indexes if idx[2] == 1]  # origin=1 → UNIQUE
        assert unique_indexes, "idempotency 应有唯一索引"


# -- child(namespace) 批次隔离 -----------------------------------------------


def test_two_batches_coexist_without_contamination(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo_a = db.child("2026Q1-心内")
        repo_b = db.child("2026Q1-骨科")

        repo_a.insert_event(_event("A-001", batch_ref="2026Q1-心内"))
        repo_a.insert_event(_event("A-002", batch_ref="2026Q1-心内"))
        repo_b.insert_event(_event("B-001", batch_ref="2026Q1-骨科", dept="骨科"))

        # 各查各的，互不污染
        a_events = repo_a.events()
        b_events = repo_b.events()
        assert {e.incident_no for e in a_events} == {"A-001", "A-002"}
        assert {e.incident_no for e in b_events} == {"B-001"}
        assert all(e.dept_code == "心内科" for e in a_events)
        assert all(e.dept_code == "骨科" for e in b_events)
        # 计数隔离
        assert repo_a.count_events() == 2
        assert repo_b.count_events() == 1
        # 命名空间不同
        assert repo_a.namespace != repo_b.namespace
        assert repo_a.namespace == "2026Q1-心内"


def test_child_derives_scoped_repository(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("batch1")
        sub = repo.child("batch2")
        assert isinstance(sub, Repository)
        assert sub.namespace == "batch2"
        sub.insert_event(_event("S-001", batch_ref="batch2"))
        # batch1 看不到 batch2 的事件
        assert repo.events() == []
        assert len(sub.events()) == 1


def test_empty_namespace_rejected(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        with pytest.raises(ValueError):
            db.child("")


# -- 事务回滚 ----------------------------------------------------------------


def test_transaction_rollback(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("batchX")
        with pytest.raises(RuntimeError):
            with db.transaction():
                repo.insert_event(_event("X-001", batch_ref="batchX"))
                repo.upsert_batch("batchX", dept_dict_version="v1")
                raise RuntimeError("boom")
        # 回滚后事件与批次元数据都不在
        assert repo.events() == []
        assert repo.batch("batchX") is None


def test_transaction_commit(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("batchY")
        with db.transaction():
            repo.insert_event(_event("Y-001", batch_ref="batchY"))
            repo.upsert_batch("batchY", dept_dict_version="v2")
        assert len(repo.events()) == 1
        assert repo.batch("batchY")["dept_dict_version"] == "v2"


# -- 幂等键唯一约束 ----------------------------------------------------------


def test_idempotency_key_unique_constraint(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        key = repo.record_writeback("P001", receipt_no="WB-001")
        assert key == idempotency_key("2026Q1", "P001")
        # 同一批次同一模式族重复登记 → UNIQUE 约束抛错（不产生第二条）
        with pytest.raises(sqlite3.IntegrityError):
            repo.record_writeback("P001", receipt_no="WB-001")
        # 读回唯一一条
        wb = repo.get_writeback("P001")
        assert wb["receipt_no"] == "WB-001"
        assert wb["status"] == "pending"


def test_idempotency_key_is_batch_scoped(tmp_path):
    """sha256(batch_ref|pattern_id)：不同批次同模式族 → 不同键，互不冲突。"""

    with Database(tmp_path / "nip.db") as db:
        repo_a = db.child("batchA")
        repo_b = db.child("batchB")
        key_a = repo_a.record_writeback("P001")
        key_b = repo_b.record_writeback("P001")  # 不抛错（键不同）
        assert key_a != key_b
        assert key_a == idempotency_key("batchA", "P001")


def test_update_writeback_receipt(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.record_writeback("P001")
        repo.update_writeback_receipt("P001", receipt_no="WB-999", status="confirmed")
        wb = repo.get_writeback("P001")
        assert wb["receipt_no"] == "WB-999"
        assert wb["status"] == "confirmed"


# -- 批次元数据含 dept_dict_version -----------------------------------------


def test_batch_metadata_carries_dict_version(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.upsert_batch("2026Q1", dept_dict_version="DEPT-DICT-2026Q1", events_read=320, rejected=3)
        meta = repo.batch("2026Q1")
        assert meta is not None
        assert meta["dept_dict_version"] == "DEPT-DICT-2026Q1"
        assert meta["events_read"] == 320
        assert meta["rejected"] == 3


def test_batch_upsert_is_idempotent_on_key(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.upsert_batch("2026Q1", dept_dict_version="v1", events_read=10)
        repo.upsert_batch("2026Q1", dept_dict_version="v2", events_read=20)  # 同键更新
        meta = repo.batch("2026Q1")
        assert meta["dept_dict_version"] == "v2"
        assert meta["events_read"] == 20


def test_batch_coverage_incomplete_persisted(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.upsert_batch("2026Q1", coverage_incomplete=True, missing_pages=[2, 3])
        meta = repo.batch("2026Q1")
        assert meta["coverage_incomplete"] is True
        assert meta["missing_pages"] == [2, 3]


# -- 用 tests/samples 重建事件表 --------------------------------------------


def test_rebuild_event_table_from_samples(tmp_path):
    """读真实形态样例 → 落事件表 → 行数与去重事件数一致。"""

    reader = CsvFileReader(batch_ref="2026Q1-rebuild")
    result = reader.read_batch(SAMPLES, "2026Q1-rebuild")

    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1-rebuild")
        repo.insert_events(result.events)
        repo.upsert_batch(
            "2026Q1-rebuild",
            dept_dict_version="",
            events_read=len(result.events),
            rejected=result.bad_rows,
        )
        # 行数 == 去重事件数（样例 incident_no 唯一）
        assert repo.count_events() == repo.count_distinct_events()
        assert repo.count_distinct_events() == len(result.events)
        # 读回的事件与样例一致
        stored = repo.events()
        assert {e.incident_no for e in stored} == {ev.incident_no for ev in result.events}
        meta = repo.batch("2026Q1-rebuild")
        assert meta["events_read"] == len(result.events)


# -- 复核 / 审计 / 更正记录持久化（接 Task 12）------------------------------


def test_persist_review_and_audit(tmp_path):
    from nursing_incident_pattern.state import PatternStateMachine

    sm = PatternStateMachine()
    sm.create("P001")
    ledger = ReviewLedger(sm)
    ledger.submit_for_review("P001", actor="护理部安全管理员")
    ledger.confirm("P001", actor="护理部主任", reason="季度审定通过")

    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        # 人工动作账 + 状态审计都持久化
        for entry in ledger.entries:
            repo.insert_review(entry)
        for audit in sm.audit:
            repo.insert_audit(audit)

        reviews = repo.reviews("P001")
        assert len(reviews) == 2
        assert {r["action"] for r in reviews} == {"submit_for_review", "confirm"}
        audits = repo.audits("P001")
        assert len(audits) >= 3  # create + submit + confirm
        assert any(a["outcome"] == "accepted" for a in audits)


def test_persist_correction_keeps_original(tmp_path):
    from nursing_incident_pattern.state import PatternStateMachine

    sm = PatternStateMachine()
    sm.create("P002")
    ledger = ReviewLedger(sm)
    ledger.submit_for_review("P002", actor="管理员")
    ledger.confirm("P002", actor="主任")
    ledger.record_correction(
        "P002",
        original_snapshot={"pattern_id": "P002", "state": "confirmed", "receipt_no": "WB-002"},
        corrected_snapshot={"pattern_id": "P002", "state": "pending_review"},
        actor="护理部主任",
        reason="改判到 R7 族",
    )

    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        for entry in ledger.entries:
            repo.insert_review(entry)
        for correction in ledger.corrections:
            repo.insert_correction(correction)

        reviews = repo.reviews("P002")
        corrections = [r for r in reviews if r["action"] == "correction"]
        assert len(corrections) == 1
        assert corrections[0]["original"]["receipt_no"] == "WB-002", "原记录（回执号）保留"
        assert corrections[0]["corrected"]["state"] == "pending_review"


# -- 模型调用账 --------------------------------------------------------------


def test_persist_model_call(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.record_model_call("P001", model="qwen", purpose="naming", latency_ms=120.5, retries=1, cache_hit=False)
        calls = repo.model_calls()
        assert len(calls) == 1
        assert calls[0]["purpose"] == "naming"
        assert calls[0]["latency_ms"] == 120.5
        assert calls[0]["retries"] == 1


# -- 文本单元 / 因素 / 关系 / 证据行 / 说明 ---------------------------------


def test_persist_pipeline_artifacts(tmp_path):
    with Database(tmp_path / "nip.db") as db:
        repo = db.child("2026Q1")
        repo.insert_text_unit("E1", 0, "以床号核对身份。", 0, 9)
        repo.insert_factor("E1", "R1", "身份查对方式", elements_missing=["身份查对"], evidence_sentence="以床号核对身份。", decidability="可判定")
        repo.insert_relation("R1", "R3", cooccurrence=2, jaccard=0.5, event_ids=["E1", "E2"])
        repo.insert_pattern("P001", name="身份查对缺失", status="draft", pattern_fid="FID-R1")
        repo.insert_evidence("P001", "E1", "R1", "events.csv", 3, "以床号核对身份。")
        repo.insert_description("P001", {"name": "身份查对缺失", "factor_sentence": "本族集中于身份查对。", "departments": ["心内科"], "rule_candidates": ["R1"], "impact_scope": "季度通报", "confidence": "high", "generated": True, "prompt_version": "1.0.0"})

        assert repo.text_units("E1")[0]["text"] == "以床号核对身份。"
        assert repo.factors("E1")[0]["rule_id"] == "R1"
        assert repo.relations()[0]["cooccurrence"] == 2
        assert repo.patterns()[0]["pattern_fid"] == "FID-R1"
        assert repo.evidence("P001")[0]["source_line"] == 3
        desc = repo.description("P001")
        assert desc["departments"] == ["心内科"]
        assert desc["generated"] is True
