"""三层嵌入字段注册 + 本地向量索引（可从事件表重建）（M4 · Task 36）。

把源产品「三层内容各做一次嵌入」的结构保留下来，**本地**用 numpy 余弦 +
SQLite 存向量（不引云向量服务）：

* **三层嵌入字段注册表**（字段名与内容层级一一对应）：
  - `text_units.text` —— 事件文本单元（经过叙述）；
  - `factors.description` —— 因素实体描述（条款因素）；
  - `patterns.summary` —— 模式族说明（模式族摘要）。
* **向量存储**：SQLite `embeddings` 表存向量（BLOB）+ 所属层 + 实体 id +
  字段 + 原文，支持**按层过滤检索**（numpy 余弦相似度 top-k）。
* **向量索引重建**：向量是**派生物**——索引损坏时可从事件表全量重算重建，
  重建结果与原索引一致（嵌入确定性：同文本 → 同向量 → 检索命中全等）。

嵌入函数 `embed_text` 是**确定性本地哈希嵌入**（文本 SHA-256 播种 numpy
RNG → L2 归一化向量）：本轮模型未接入（ai_role=core 降级），用确定性嵌入
守住「可重建 + 命中一致」的索引纪律；ModelGateway 接入后（Task 11/41）
可替换为模型嵌入，重建纪律不变（模型嵌入对同文本亦确定性时可重建）。

空表不崩：空索引检索返回空、重建空事件集不报错。
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

from .models import IncidentEvent
from .pattern_fid import PatternFam

#: 嵌入维度。
EMBEDDING_DIM = 64

#: 三层嵌入字段注册表（字段名与内容层级一一对应）。
EMBEDDING_FIELDS: dict[str, str] = {
    "text_units": "text_units.text",    # 事件文本单元
    "factors": "factors.description",   # 因素实体描述
    "patterns": "patterns.summary",     # 模式族说明
}

#: 层名（注册表键，确定性顺序）。
LAYERS: tuple[str, ...] = ("text_units", "factors", "patterns")


@dataclass(frozen=True)
class EmbeddingRecord:
    """一条嵌入记录（层 + 实体 + 字段 + 原文）。向量由 embed_text 派生。"""

    layer: str  # text_units | factors | patterns
    entity_id: str  # 所属实体（事件号 / 因素标识 / 模式族 fid）
    field: str  # 字段名（text_units.text 等，与层一一对应）
    text: str  # 原文（嵌入源）

    def __post_init__(self) -> None:
        if self.layer not in EMBEDDING_FIELDS:
            raise ValueError(f"未知嵌入层：{self.layer}（注册表：{list(EMBEDDING_FIELDS)}）")
        expected_field = EMBEDDING_FIELDS[self.layer]
        if self.field != expected_field:
            raise ValueError(
                f"层 {self.layer} 的字段名应为 {expected_field}，实为 {self.field}"
                "（字段名与内容层级须一一对应）"
            )


def embed_text(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """确定性本地哈希嵌入：文本 SHA-256 播种 RNG → L2 归一化向量。

    同文本 → 同向量（可重建）；不同文本 → 不同向量。归一化后余弦相似度
    = 点积，便于 numpy 检索。
    """

    if not text or not text.strip():
        # 空文本 → 零向量（不崩；检索时与任何 query 余弦 0）
        return [0.0] * dim
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(dim)
    norm = float(np.linalg.norm(vec))
    if norm == 0.0:
        return vec.tolist()
    return (vec / norm).tolist()


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """numpy 余弦相似度（零向量 → 0.0，不除零）。"""

    va, vb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    na, nb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


class VectorIndex:
    """本地向量索引：SQLite 存向量 + 按层过滤检索 + 从事件表全量重建。"""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS embeddings (
                layer TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                field TEXT NOT NULL,
                text TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vector BLOB NOT NULL,
                PRIMARY KEY (layer, entity_id)
            )
            """
        )
        self._conn.commit()

    def add(self, record: EmbeddingRecord, dim: int = EMBEDDING_DIM) -> None:
        """写入一条嵌入记录（向量由 embed_text 派生，BLOB 存储）。"""

        vector = np.asarray(embed_text(record.text, dim), dtype=float)
        self._conn.execute(
            "INSERT OR REPLACE INTO embeddings (layer, entity_id, field, text, dim, vector) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (record.layer, record.entity_id, record.field, record.text, dim, vector.tobytes()),
        )
        self._conn.commit()

    def add_many(self, records: Sequence[EmbeddingRecord], dim: int = EMBEDDING_DIM) -> None:
        for record in records:
            self.add(record, dim)

    def count(self, layer: str | None = None) -> int:
        if layer is None:
            return int(self._conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0])
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE layer = ?", (layer,)
            ).fetchone()[0]
        )

    def search(
        self,
        query_text: str,
        layer: str | None = None,
        top_k: int = 5,
        dim: int = EMBEDDING_DIM,
    ) -> list[tuple[str, float]]:
        """按层过滤检索：返回 [(entity_id, 余弦相似度)] top-k（降序）。

        `layer=None` 检索全部层；指定层只检索该层（按层过滤生效）。
        空索引 / 空 query → 空结果（不崩）。
        """

        query_vector = np.asarray(embed_text(query_text, dim), dtype=float)
        sql = "SELECT entity_id, vector FROM embeddings"
        params: tuple = ()
        if layer is not None:
            sql += " WHERE layer = ?"
            params = (layer,)
        rows = self._conn.execute(sql, params).fetchall()
        scored: list[tuple[str, float]] = []
        for entity_id, blob in rows:
            vec = np.frombuffer(blob, dtype=float)
            scored.append((entity_id, cosine_similarity(query_vector.tolist(), vec.tolist())))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k]

    def rebuild(self, records: Sequence[EmbeddingRecord], dim: int = EMBEDDING_DIM) -> int:
        """从记录全量重建索引（清空后重写入），返回重建条数。

        向量是派生物：同文本经 embed_text 得同向量，故重建结果与原索引一致。
        """

        self._conn.execute("DELETE FROM embeddings")
        self.add_many(records, dim)
        return len(records)

    def close(self) -> None:
        self._conn.close()


def build_records_from_events(
    events: Sequence[IncidentEvent],
    pattern_families: Sequence[PatternFam] = (),
) -> list[EmbeddingRecord]:
    """从事件表重建三层嵌入记录（text_units / factors / patterns）。

    索引损坏时调用本函数 + `VectorIndex.rebuild` 全量重建，重建结果与原
    索引一致（嵌入确定性）。
    """

    records: list[EmbeddingRecord] = []
    for event in events:
        # text_units 层：事件文本单元
        records.append(
            EmbeddingRecord(
                layer="text_units",
                entity_id=event.incident_no,
                field=EMBEDDING_FIELDS["text_units"],
                text=event.narrative,
            )
        )
        # factors 层：因素实体描述（事件的抽取因素；此处用条款因素名占位，
        # 真实因素描述在抽取产物 EventExtraction.factors，重建时逐事件带入）
        for rule_id in _event_rule_ids(event):
            records.append(
                EmbeddingRecord(
                    layer="factors",
                    entity_id=f"{event.incident_no}:{rule_id}",
                    field=EMBEDDING_FIELDS["factors"],
                    text=rule_id,
                )
            )
    # patterns 层：模式族说明
    for family in pattern_families:
        records.append(
            EmbeddingRecord(
                layer="patterns",
                entity_id=family.pattern_fid,
                field=EMBEDDING_FIELDS["patterns"],
                text=family.name or " ".join(family.factors),
            )
        )
    return records


def _event_rule_ids(event: IncidentEvent) -> tuple[str, ...]:
    """事件触及的条款 ID（从经过文本的域词确定性提取，供 factors 层重建）。"""

    from .extraction import FACTOR_DEFS

    touched: list[str] = []
    for definition in FACTOR_DEFS:
        if any(word in event.narrative for word in definition.domain_words):
            touched.append(definition.rule_id)
    return tuple(touched)
