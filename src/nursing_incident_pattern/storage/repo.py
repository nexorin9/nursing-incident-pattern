"""仓储读写接口 + child(namespace) 命名空间（M9 · Task 18）。

`Repository` 绑定一个 namespace（= batch_ref / 季度隔离键）；十二类表的
读写都按 namespace 过滤与打标——`child("2026Q1-心内")` 与
`child("2026Q1-骨科")` 两个批次并存互不污染（有专门测试）。

幂等键：`record_writeback(pattern_id)` 计算 `sha256(namespace|pattern_id)`
（spec 2.3 的 `sha256(batch_ref|pattern_id)`），落 `idempotency` 表；该表
键上 UNIQUE，重复投递同一批次同一模式族不会产生第二条写回记录。

复核 / 审计 / 更正记录直接持久化 `state.AuditEntry` / `review.ReviewEntry`
/ `review.CorrectionRecord`（Task 12 的领域对象），账本只增不改的语义在
存储层延续：没有更新/删除接口。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from dataclasses import asdict
from typing import Iterable, Sequence

from ..models import IncidentEvent, IngestStatus, SourceChannel
from .db import Database


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def idempotency_key(namespace: str, pattern_id: str) -> str:
    """幂等键 = sha256(batch_ref|pattern_id)（spec 2.3）。"""

    return hashlib.sha256(f"{namespace}|{pattern_id}".encode("utf-8")).hexdigest()


class Repository:
    """命名空间限定的仓储（child() 隔离批次 / 季度）。"""

    def __init__(self, db: Database, namespace: str) -> None:
        if not namespace:
            raise ValueError("namespace 不能为空（用 child(batch_ref) 取得限定仓储）")
        self._db = db
        self._namespace = namespace

    @property
    def namespace(self) -> str:
        return self._namespace

    def child(self, namespace: str) -> "Repository":
        """派生子命名空间（批次 / 季度隔离）。"""

        return Repository(self._db, namespace)

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db._conn  # noqa: SLF001 - 同包内部协作

    # -- 事件 ----------------------------------------------------------------

    def insert_event(self, event: IncidentEvent) -> None:
        self._conn.execute(
            """INSERT INTO events
               (namespace, batch_ref, incident_no, dept_code, dept_dict_version,
                reported_at, narrative, source_channel, ingest_status, reject_reason,
                source_file, source_line, dept_unattributable)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                event.batch_ref,
                event.incident_no,
                event.dept_code,
                event.dept_dict_version,
                event.reported_at,
                event.narrative,
                event.source_channel.value,
                event.ingest_status.value,
                event.reject_reason,
                event.source_file,
                event.source_line,
                int(event.dept_unattributable),
            ),
        )

    def insert_events(self, events: Iterable[IncidentEvent]) -> int:
        count = 0
        for event in events:
            self.insert_event(event)
            count += 1
        return count

    def events(self, incident_no: str | None = None) -> list[IncidentEvent]:
        sql = "SELECT batch_ref, incident_no, dept_code, dept_dict_version, reported_at, narrative, source_channel, ingest_status, reject_reason, source_file, source_line, dept_unattributable FROM events WHERE namespace=?"
        params: list = [self._namespace]
        if incident_no is not None:
            sql += " AND incident_no=?"
            params.append(incident_no)
        sql += " ORDER BY id"
        rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [
            IncidentEvent(
                batch_ref=row[0],
                incident_no=row[1],
                dept_code=row[2],
                dept_dict_version=row[3],
                reported_at=row[4],
                narrative=row[5],
                source_channel=SourceChannel(row[6]),
                ingest_status=IngestStatus(row[7]),
                reject_reason=row[8],
                source_file=row[9],
                source_line=row[10],
                dept_unattributable=bool(row[11]),
            )
            for row in rows
        ]

    def count_events(self) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE namespace=?", (self._namespace,)
        ).fetchone()[0]

    def count_distinct_events(self) -> int:
        """按 incident_no 去重计数（spec：事件数永远按 incident_no 去重）。"""

        return self._conn.execute(
            "SELECT COUNT(DISTINCT incident_no) FROM events WHERE namespace=?",
            (self._namespace,),
        ).fetchone()[0]

    # -- 批次元数据 ----------------------------------------------------------

    def upsert_batch(
        self,
        batch_ref: str,
        dept_dict_version: str = "",
        events_read: int = 0,
        rejected: int = 0,
        coverage_incomplete: bool = False,
        missing_pages: Sequence[int] = (),
        pages_fetched: int = 0,
        page_size: int = 0,
        meta: dict | None = None,
    ) -> None:
        self._conn.execute(
            """INSERT INTO batches
               (namespace, batch_ref, dept_dict_version, created_at, events_read,
                rejected, coverage_incomplete, missing_pages, pages_fetched, page_size, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(namespace, batch_ref) DO UPDATE SET
                 dept_dict_version=excluded.dept_dict_version,
                 events_read=excluded.events_read,
                 rejected=excluded.rejected,
                 coverage_incomplete=excluded.coverage_incomplete,
                 missing_pages=excluded.missing_pages,
                 pages_fetched=excluded.pages_fetched,
                 page_size=excluded.page_size,
                 meta_json=excluded.meta_json""",
            (
                self._namespace,
                batch_ref,
                dept_dict_version,
                _now(),
                events_read,
                rejected,
                int(coverage_incomplete),
                ",".join(str(p) for p in missing_pages),
                pages_fetched,
                page_size,
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )

    def batch(self, batch_ref: str) -> dict | None:
        row = self._conn.execute(
            """SELECT namespace, batch_ref, dept_dict_version, created_at, events_read,
                      rejected, coverage_incomplete, missing_pages, pages_fetched, page_size, meta_json
               FROM batches WHERE namespace=? AND batch_ref=?""",
            (self._namespace, batch_ref),
        ).fetchone()
        if row is None:
            return None
        return {
            "namespace": row[0],
            "batch_ref": row[1],
            "dept_dict_version": row[2],
            "created_at": row[3],
            "events_read": row[4],
            "rejected": row[5],
            "coverage_incomplete": bool(row[6]),
            "missing_pages": [int(p) for p in row[7].split(",") if p],
            "pages_fetched": row[8],
            "page_size": row[9],
            "meta": json.loads(row[10]),
        }

    # -- 幂等（写回账）------------------------------------------------------

    def record_writeback(self, pattern_id: str, receipt_no: str = "", status: str = "pending") -> str:
        """登记写回幂等键；键 UNIQUE，重复登记同键抛 IntegrityError。"""

        key = idempotency_key(self._namespace, pattern_id)
        self._conn.execute(
            """INSERT INTO idempotency
               (idempotency_key, namespace, pattern_id, batch_ref, receipt_no, status, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (key, self._namespace, pattern_id, self._namespace, receipt_no, status, _now()),
        )
        return key

    def get_writeback(self, pattern_id: str) -> dict | None:
        key = idempotency_key(self._namespace, pattern_id)
        row = self._conn.execute(
            "SELECT idempotency_key, namespace, pattern_id, batch_ref, receipt_no, status, created_at FROM idempotency WHERE idempotency_key=?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        return {
            "idempotency_key": row[0],
            "namespace": row[1],
            "pattern_id": row[2],
            "batch_ref": row[3],
            "receipt_no": row[4],
            "status": row[5],
            "created_at": row[6],
        }

    def update_writeback_receipt(self, pattern_id: str, receipt_no: str, status: str = "confirmed") -> None:
        key = idempotency_key(self._namespace, pattern_id)
        self._conn.execute(
            "UPDATE idempotency SET receipt_no=?, status=? WHERE idempotency_key=?",
            (receipt_no, status, key),
        )

    # -- 模式族 --------------------------------------------------------------

    def insert_pattern(self, pattern_id: str, name: str = "", status: str = "draft", pattern_fid: str = "") -> None:
        self._conn.execute(
            """INSERT INTO patterns (namespace, pattern_id, pattern_fid, name, status, created_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(namespace, pattern_id) DO UPDATE SET name=excluded.name, status=excluded.status""",
            (self._namespace, pattern_id, pattern_fid, name, status, _now()),
        )

    def patterns(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT pattern_id, pattern_fid, name, status, created_at FROM patterns WHERE namespace=? ORDER BY id",
            (self._namespace,),
        ).fetchall()
        return [
            {"pattern_id": r[0], "pattern_fid": r[1], "name": r[2], "status": r[3], "created_at": r[4]}
            for r in rows
        ]

    def set_pattern_status(self, pattern_id: str, status: str) -> None:
        self._conn.execute(
            "UPDATE patterns SET status=? WHERE namespace=? AND pattern_id=?",
            (status, self._namespace, pattern_id),
        )

    # -- 文本单元 / 因素 / 关系 / 证据行 / 说明 / 模型调用账 ------------------

    def insert_text_unit(self, incident_no: str, seq: int, text: str, start_char: int = 0, end_char: int = 0) -> None:
        self._conn.execute(
            "INSERT INTO text_units (namespace, incident_no, seq, text, start_char, end_char) VALUES (?,?,?,?,?,?)",
            (self._namespace, incident_no, seq, text, start_char, end_char),
        )

    def text_units(self, incident_no: str | None = None) -> list[dict]:
        sql = "SELECT incident_no, seq, text, start_char, end_char FROM text_units WHERE namespace=?"
        params: list = [self._namespace]
        if incident_no is not None:
            sql += " AND incident_no=?"
            params.append(incident_no)
        sql += " ORDER BY id"
        return [
            {"incident_no": r[0], "seq": r[1], "text": r[2], "start_char": r[3], "end_char": r[4]}
            for r in self._conn.execute(sql, tuple(params)).fetchall()
        ]

    def insert_factor(
        self,
        incident_no: str,
        rule_id: str,
        factor: str,
        elements_missing: Sequence[str] = (),
        elements_present: Sequence[str] = (),
        evidence_sentence: str = "",
        evidence_start: int = 0,
        evidence_end: int = 0,
        decidability: str = "",
    ) -> None:
        self._conn.execute(
            """INSERT INTO factors
               (namespace, incident_no, rule_id, factor, elements_missing_json, elements_present_json,
                evidence_sentence, evidence_start, evidence_end, decidability)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                incident_no,
                rule_id,
                factor,
                json.dumps(list(elements_missing), ensure_ascii=False),
                json.dumps(list(elements_present), ensure_ascii=False),
                evidence_sentence,
                evidence_start,
                evidence_end,
                decidability,
            ),
        )

    def factors(self, incident_no: str | None = None) -> list[dict]:
        sql = """SELECT incident_no, rule_id, factor, elements_missing_json, elements_present_json,
                        evidence_sentence, evidence_start, evidence_end, decidability
                 FROM factors WHERE namespace=?"""
        params: list = [self._namespace]
        if incident_no is not None:
            sql += " AND incident_no=?"
            params.append(incident_no)
        sql += " ORDER BY id"
        return [
            {
                "incident_no": r[0],
                "rule_id": r[1],
                "factor": r[2],
                "elements_missing": json.loads(r[3]),
                "elements_present": json.loads(r[4]),
                "evidence_sentence": r[5],
                "evidence_start": r[6],
                "evidence_end": r[7],
                "decidability": r[8],
            }
            for r in self._conn.execute(sql, tuple(params)).fetchall()
        ]

    def insert_relation(self, factor_a: str, factor_b: str, cooccurrence: int, jaccard: float, event_ids: Sequence[str] = ()) -> None:
        self._conn.execute(
            "INSERT INTO relations (namespace, factor_a, factor_b, cooccurrence, jaccard, event_ids_json) VALUES (?,?,?,?,?,?)",
            (self._namespace, factor_a, factor_b, cooccurrence, jaccard, json.dumps(list(event_ids), ensure_ascii=False)),
        )

    def relations(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT factor_a, factor_b, cooccurrence, jaccard, event_ids_json FROM relations WHERE namespace=? ORDER BY id",
            (self._namespace,),
        ).fetchall()
        return [
            {"factor_a": r[0], "factor_b": r[1], "cooccurrence": r[2], "jaccard": r[3], "event_ids": json.loads(r[4])}
            for r in rows
        ]

    def insert_evidence(self, pattern_id: str, incident_no: str, rule_id: str, source_file: str, source_line: int, evidence_sentence: str) -> None:
        self._conn.execute(
            """INSERT INTO evidence_rows
               (namespace, pattern_id, incident_no, rule_id, source_file, source_line, evidence_sentence)
               VALUES (?,?,?,?,?,?,?)""",
            (self._namespace, pattern_id, incident_no, rule_id, source_file, source_line, evidence_sentence),
        )

    def evidence(self, pattern_id: str | None = None) -> list[dict]:
        sql = "SELECT pattern_id, incident_no, rule_id, source_file, source_line, evidence_sentence FROM evidence_rows WHERE namespace=?"
        params: list = [self._namespace]
        if pattern_id is not None:
            sql += " AND pattern_id=?"
            params.append(pattern_id)
        sql += " ORDER BY id"
        return [
            {"pattern_id": r[0], "incident_no": r[1], "rule_id": r[2], "source_file": r[3], "source_line": r[4], "evidence_sentence": r[5]}
            for r in self._conn.execute(sql, tuple(params)).fetchall()
        ]

    def insert_description(self, pattern_id: str, description: dict) -> None:
        self._conn.execute(
            """INSERT INTO pattern_descriptions
               (namespace, pattern_id, name, factor_sentence, departments_json, rule_candidates_json,
                impact_scope, confidence, generated, degradation_reason, prompt_version)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                pattern_id,
                description.get("name", ""),
                description.get("factor_sentence", ""),
                json.dumps(list(description.get("departments", ())), ensure_ascii=False),
                json.dumps(list(description.get("rule_candidates", ())), ensure_ascii=False),
                description.get("impact_scope", ""),
                description.get("confidence", ""),
                int(description.get("generated", False)),
                description.get("degradation_reason", ""),
                description.get("prompt_version", ""),
            ),
        )

    def description(self, pattern_id: str) -> dict | None:
        row = self._conn.execute(
            """SELECT name, factor_sentence, departments_json, rule_candidates_json, impact_scope,
                      confidence, generated, degradation_reason, prompt_version
               FROM pattern_descriptions WHERE namespace=? AND pattern_id=? ORDER BY id DESC LIMIT 1""",
            (self._namespace, pattern_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "name": row[0],
            "factor_sentence": row[1],
            "departments": json.loads(row[2]),
            "rule_candidates": json.loads(row[3]),
            "impact_scope": row[4],
            "confidence": row[5],
            "generated": bool(row[6]),
            "degradation_reason": row[7],
            "prompt_version": row[8],
        }

    def record_model_call(self, pattern_id: str, model: str, purpose: str, latency_ms: float = 0.0, retries: int = 0, cache_hit: bool = False, rate_limit_wait: float = 0.0, metadata: dict | None = None) -> None:
        self._conn.execute(
            """INSERT INTO model_calls
               (namespace, batch_ref, pattern_id, model, purpose, latency_ms, retries,
                cache_hit, rate_limit_wait, timestamp, metadata_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                self._namespace,
                pattern_id,
                model,
                purpose,
                latency_ms,
                retries,
                int(cache_hit),
                rate_limit_wait,
                _now(),
                json.dumps(metadata or {}, ensure_ascii=False),
            ),
        )

    def model_calls(self) -> list[dict]:
        rows = self._conn.execute(
            """SELECT pattern_id, model, purpose, latency_ms, retries, cache_hit, rate_limit_wait, timestamp, metadata_json
               FROM model_calls WHERE namespace=? ORDER BY id""",
            (self._namespace,),
        ).fetchall()
        return [
            {"pattern_id": r[0], "model": r[1], "purpose": r[2], "latency_ms": r[3], "retries": r[4], "cache_hit": bool(r[5]), "rate_limit_wait": r[6], "timestamp": r[7], "metadata": json.loads(r[8])}
            for r in rows
        ]

    # -- 复核 / 审计 / 更正记录（Task 12 领域对象持久化）--------------------

    def insert_review(self, entry) -> None:
        """entry: review.ReviewEntry（人工动作账，只增不改）。"""

        self._conn.execute(
            """INSERT INTO reviews
               (namespace, pattern_id, action, from_state, to_state, actor, reason, timestamp, original_json, corrected_json)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                entry.pattern_id,
                entry.action,
                entry.from_state,
                entry.to_state,
                entry.actor,
                entry.reason,
                entry.timestamp,
                "",
                "",
            ),
        )

    def insert_correction(self, record) -> None:
        """record: review.CorrectionRecord（更正记录，原记录保留）。"""

        self._conn.execute(
            """INSERT INTO reviews
               (namespace, pattern_id, action, from_state, to_state, actor, reason, timestamp, original_json, corrected_json)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                record.pattern_id,
                "correction",
                record.original_snapshot.get("state", ""),
                record.corrected_snapshot.get("state", ""),
                record.actor,
                record.reason,
                record.timestamp,
                json.dumps(record.original_snapshot, ensure_ascii=False),
                json.dumps(record.corrected_snapshot, ensure_ascii=False),
            ),
        )

    def reviews(self, pattern_id: str | None = None) -> list[dict]:
        sql = "SELECT pattern_id, action, from_state, to_state, actor, reason, timestamp, original_json, corrected_json FROM reviews WHERE namespace=?"
        params: list = [self._namespace]
        if pattern_id is not None:
            sql += " AND pattern_id=?"
            params.append(pattern_id)
        sql += " ORDER BY id"
        return [
            {
                "pattern_id": r[0],
                "action": r[1],
                "from_state": r[2],
                "to_state": r[3],
                "actor": r[4],
                "reason": r[5],
                "timestamp": r[6],
                "original": json.loads(r[7]) if r[7] else None,
                "corrected": json.loads(r[8]) if r[8] else None,
            }
            for r in self._conn.execute(sql, tuple(params)).fetchall()
        ]

    def insert_audit(self, entry) -> None:
        """entry: state.AuditEntry（状态审计，含被拒尝试，只增不改）。"""

        self._conn.execute(
            """INSERT INTO audits
               (namespace, pattern_id, from_state, to_state, actor, action, reason, outcome, note, timestamp)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                self._namespace,
                entry.pattern_id,
                entry.from_state,
                entry.to_state,
                entry.actor,
                entry.action,
                entry.reason,
                entry.outcome,
                entry.note,
                entry.timestamp,
            ),
        )

    def audits(self, pattern_id: str | None = None) -> list[dict]:
        sql = "SELECT pattern_id, from_state, to_state, actor, action, reason, outcome, note, timestamp FROM audits WHERE namespace=?"
        params: list = [self._namespace]
        if pattern_id is not None:
            sql += " AND pattern_id=?"
            params.append(pattern_id)
        sql += " ORDER BY id"
        return [
            {"pattern_id": r[0], "from_state": r[1], "to_state": r[2], "actor": r[3], "action": r[4], "reason": r[5], "outcome": r[6], "note": r[7], "timestamp": r[8]}
            for r in self._conn.execute(sql, tuple(params)).fetchall()
        ]
