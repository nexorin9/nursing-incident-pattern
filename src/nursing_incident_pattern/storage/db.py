"""SQLite 持久化：schema + 连接 + 事务（M9 · Task 18）。

十二类表（spec.md 第 10 节状态目录 / Task 18）：事件、批次元数据、文本
单元、因素、关系、模式族、模式说明、证据行、复核、审计、幂等、模型调用
账。向量派生索引（Task 36）另建，不在本十二类内。

`child(namespace)` 命名空间隔离（照参考 `FileStorage.child` 的形状）：
每张表带 `namespace` 列，child 仓储的读写都按 namespace 过滤——按
batch_ref / 季度隔离，两批次并存互不污染。

事务边界：连接用 SQLite autocommit（`isolation_level=None`），单条写入
即时落盘；`Database.transaction()` 上下文管理器显式 BEGIN/COMMIT/
ROLLBACK，供「一批要么全进要么全不进」的原子写（回滚有专门测试）。

幂等键唯一索引：`idempotency.idempotency_key` 上 UNIQUE——键为
`sha256(batch_ref|pattern_id)`（spec 2.3），重复投递同一批次同一模式族
不会产生第二条写回记录（Task 38/39 消费）。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

#: 十二类表名（向量索引 Task 36 另建）。
TABLES = (
    "events",
    "batches",
    "text_units",
    "factors",
    "relations",
    "patterns",
    "pattern_descriptions",
    "evidence_rows",
    "reviews",
    "audits",
    "idempotency",
    "model_calls",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    batch_ref TEXT NOT NULL,
    incident_no TEXT NOT NULL,
    dept_code TEXT NOT NULL DEFAULT '',
    dept_dict_version TEXT NOT NULL DEFAULT '',
    reported_at TEXT NOT NULL DEFAULT '',
    narrative TEXT NOT NULL DEFAULT '',
    source_channel TEXT NOT NULL,
    ingest_status TEXT NOT NULL,
    reject_reason TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    source_line INTEGER NOT NULL DEFAULT 0,
    dept_unattributable INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_ns_incident ON events(namespace, incident_no);
CREATE INDEX IF NOT EXISTS idx_events_ns_batch ON events(namespace, batch_ref);

CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    batch_ref TEXT NOT NULL,
    dept_dict_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    events_read INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    coverage_incomplete INTEGER NOT NULL DEFAULT 0,
    missing_pages TEXT NOT NULL DEFAULT '',
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    page_size INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(namespace, batch_ref)
);

CREATE TABLE IF NOT EXISTS text_units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    incident_no TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    start_char INTEGER NOT NULL DEFAULT 0,
    end_char INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_units_ns_incident ON text_units(namespace, incident_no);

CREATE TABLE IF NOT EXISTS factors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    incident_no TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    factor TEXT NOT NULL,
    elements_missing_json TEXT NOT NULL DEFAULT '[]',
    elements_present_json TEXT NOT NULL DEFAULT '[]',
    evidence_sentence TEXT NOT NULL DEFAULT '',
    evidence_start INTEGER NOT NULL DEFAULT 0,
    evidence_end INTEGER NOT NULL DEFAULT 0,
    decidability TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_factors_ns_incident ON factors(namespace, incident_no);

CREATE TABLE IF NOT EXISTS relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    factor_a TEXT NOT NULL,
    factor_b TEXT NOT NULL,
    cooccurrence INTEGER NOT NULL DEFAULT 0,
    jaccard REAL NOT NULL DEFAULT 0.0,
    event_ids_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_relations_ns ON relations(namespace);

CREATE TABLE IF NOT EXISTS patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    pattern_fid TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(namespace, pattern_id)
);

CREATE TABLE IF NOT EXISTS pattern_descriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    factor_sentence TEXT NOT NULL DEFAULT '',
    departments_json TEXT NOT NULL DEFAULT '[]',
    rule_candidates_json TEXT NOT NULL DEFAULT '[]',
    impact_scope TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT '',
    generated INTEGER NOT NULL DEFAULT 0,
    degradation_reason TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_descriptions_ns_pattern ON pattern_descriptions(namespace, pattern_id);

CREATE TABLE IF NOT EXISTS evidence_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    incident_no TEXT NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    source_line INTEGER NOT NULL DEFAULT 0,
    evidence_sentence TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_evidence_ns_pattern ON evidence_rows(namespace, pattern_id);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    action TEXT NOT NULL,
    from_state TEXT NOT NULL DEFAULT '',
    to_state TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL DEFAULT '',
    original_json TEXT NOT NULL DEFAULT '',
    corrected_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reviews_ns_pattern ON reviews(namespace, pattern_id);

CREATE TABLE IF NOT EXISTS audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    from_state TEXT NOT NULL DEFAULT '',
    to_state TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audits_ns_pattern ON audits(namespace, pattern_id);

CREATE TABLE IF NOT EXISTS idempotency (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    namespace TEXT NOT NULL,
    pattern_id TEXT NOT NULL,
    batch_ref TEXT NOT NULL,
    receipt_no TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    batch_ref TEXT NOT NULL DEFAULT '',
    pattern_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    latency_ms REAL NOT NULL DEFAULT 0.0,
    retries INTEGER NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    rate_limit_wait REAL NOT NULL DEFAULT 0.0,
    timestamp TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_model_calls_ns ON model_calls(namespace);
"""


class Database:
    """SQLite 连接 + schema + 事务边界。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None → autocommit；单条写入即时落盘，事务显式 BEGIN
        self._conn = sqlite3.connect(str(self._path), isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._create_schema()

    def _create_schema(self) -> None:
        self._conn.executescript(_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def child(self, namespace: str) -> "Repository":
        """取得命名空间限定的仓储（批次 / 季度隔离）。

        局部导入 repo 避免 db↔repo 循环依赖（repo 模块级依赖 db）。
        """

        from .repo import Repository

        return Repository(self, namespace)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """显式事务：块内异常即回滚（一批要么全进要么全不进）。"""

        self._conn.execute("BEGIN")
        try:
            yield self._conn
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, params)

    def executescript(self, sql: str) -> None:
        self._conn.executescript(sql)

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
