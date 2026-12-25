"""三层嵌入 + 本地向量索引验收（Task 36 · 核心差异化 M4）。

覆盖：三层嵌入字段注册表（text_units.text / factors.description /
patterns.summary 字段名与层级一一对应）、**三层各可检索**、**按层过滤生效**、
SQLite 向量存储、**重建后检索命中一致**（向量是派生物，可从事件表全量重建）、
空表不崩、嵌入确定性（同文本同向量）、余弦相似度、层/字段一致性校验。

不引云向量服务：本地 numpy 余弦 + SQLite。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.embeddings import (
    EMBEDDING_DIM,
    EMBEDDING_FIELDS,
    LAYERS,
    EmbeddingRecord,
    VectorIndex,
    build_records_from_events,
    cosine_similarity,
    embed_text,
)
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel
from nursing_incident_pattern.pattern_fid import PatternFam


def _event(no: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t36", incident_no=no, dept_code="D01", dept_dict_version="v1",
        reported_at="2026-01-05", narrative=narrative, source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )


def _family(fid: str = "PF-test", name: str = "身份查对族") -> PatternFam:
    return PatternFam(pattern_fid=fid, factors=("R1",), rule_id="R1", name=name, confirmed=True)


# -- 三层字段注册表 ----------------------------------------------------------


def test_three_layer_field_registration():
    """字段名与内容层级一一对应。"""

    assert EMBEDDING_FIELDS == {
        "text_units": "text_units.text",
        "factors": "factors.description",
        "patterns": "patterns.summary",
    }
    assert set(LAYERS) == {"text_units", "factors", "patterns"}


def test_record_validates_layer_field_consistency():
    """层名/字段名不一致 → 报错（字段名须与层级一一对应）。"""

    # 合法记录
    EmbeddingRecord("text_units", "E1", "text_units.text", "经过")
    # 未知层
    with pytest.raises(ValueError):
        EmbeddingRecord("unknown_layer", "E1", "unknown.text", "x")
    # 层与字段名不匹配
    with pytest.raises(ValueError):
        EmbeddingRecord("text_units", "E1", "factors.description", "x")


# -- 嵌入确定性 + 余弦 -------------------------------------------------------


def test_embed_text_deterministic():
    """同文本 → 同向量（可重建）；不同文本 → 不同向量。"""

    v1 = embed_text("腕带未佩戴")
    v2 = embed_text("腕带未佩戴")
    v3 = embed_text("交接班未签字")
    assert v1 == v2, "同文本同向量"
    assert v1 != v3
    assert len(v1) == EMBEDDING_DIM


def test_embed_text_normalized():
    """向量 L2 归一化（余弦 = 点积）。"""

    import math

    vec = embed_text("危急值延迟报告")
    norm = math.sqrt(sum(x * x for x in vec))
    assert abs(norm - 1.0) < 1e-6


def test_embed_empty_text_zero_vector():
    """空文本 → 零向量（不崩）。"""

    assert embed_text("") == [0.0] * EMBEDDING_DIM
    assert embed_text("   ") == [0.0] * EMBEDDING_DIM


def test_cosine_similarity():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0  # 零向量不除零


# -- SQLite 向量存储 + 三层各可检索 -----------------------------------------


@pytest.fixture
def index_with_three_layers() -> VectorIndex:
    idx = VectorIndex(":memory:")
    idx.add_many(
        [
            EmbeddingRecord("text_units", "E1", "text_units.text", "腕带未佩戴呼叫床号给药"),
            EmbeddingRecord("text_units", "E2", "text_units.text", "交接班仅口头交代未签字"),
            EmbeddingRecord("factors", "E1:R1", "factors.description", "身份查对方式"),
            EmbeddingRecord("factors", "E2:R4", "factors.description", "交接班记录与签字"),
            EmbeddingRecord("patterns", "PF-R1", "patterns.summary", "身份查对族"),
            EmbeddingRecord("patterns", "PF-R4", "patterns.summary", "交接班族"),
        ]
    )
    return idx


def test_three_layers_each_searchable(index_with_three_layers):
    """三层各可检索：每层用自己的文本查询都能命中本层实体。"""

    idx = index_with_three_layers
    # text_units 层：查事件经过
    tu = idx.search("腕带未佩戴呼叫床号给药", layer="text_units")
    assert tu and tu[0][0] == "E1"
    # factors 层：查因素描述
    fa = idx.search("身份查对方式", layer="factors")
    assert fa and fa[0][0] == "E1:R1"
    # patterns 层：查模式族说明
    pa = idx.search("身份查对族", layer="patterns")
    assert pa and pa[0][0] == "PF-R1"


def test_layer_filter_effective(index_with_three_layers):
    """按层过滤生效：指定层只返回该层实体。"""

    idx = index_with_three_layers
    for layer in LAYERS:
        results = idx.search("腕带", layer=layer, top_k=10)
        entity_layers = {
            eid.split(":")[0] if ":" in eid else eid for eid, _ in results
        }
        # 该层结果的实体前缀应只属该层（text_units=E*、factors=E*:R*、patterns=PF-*）
        for eid, score in results:
            if layer == "text_units":
                assert not eid.startswith("PF-") and ":" not in eid
            elif layer == "factors":
                assert ":" in eid
            else:
                assert eid.startswith("PF-")
    # 不过滤层 → 全部层都可检索
    all_results = idx.search("腕带", layer=None, top_k=20)
    assert len(all_results) >= 1


def test_count_by_layer(index_with_three_layers):
    idx = index_with_three_layers
    assert idx.count("text_units") == 2
    assert idx.count("factors") == 2
    assert idx.count("patterns") == 2
    assert idx.count() == 6


# -- 重建后命中一致 ----------------------------------------------------------


def test_rebuild_hits_identical():
    """向量是派生物：从事件表重建索引，检索命中与重建前一致。"""

    events = [
        _event("E1", "腕带未佩戴，呼叫床号给药"),
        _event("E2", "交接班仅口头交代，记录未签字"),
    ]
    families = [_family("PF-R1", "身份查对族")]
    records = build_records_from_events(events, families)

    idx = VectorIndex(":memory:")
    idx.add_many(records)
    before = {
        "text_units": idx.search("腕带未佩戴，呼叫床号给药", layer="text_units"),
        "factors": idx.search("R1", layer="factors"),
        "patterns": idx.search("身份查对族", layer="patterns"),
    }

    # 重建（清空后从同事件表重算）
    idx.rebuild(build_records_from_events(events, families))
    after = {
        "text_units": idx.search("腕带未佩戴，呼叫床号给药", layer="text_units"),
        "factors": idx.search("R1", layer="factors"),
        "patterns": idx.search("身份查对族", layer="patterns"),
    }
    assert before == after, "重建后检索命中须与重建前一致"


def test_rebuild_from_corrupted_index():
    """索引损坏（清空）后从事件表全量重建 → 命中恢复到损坏前。"""

    events = [_event("E1", "危急值接报后未双人核对")]
    records = build_records_from_events(events, [_family("PF-R7", "危急值族")])

    idx = VectorIndex(":memory:")
    idx.add_many(records)
    before = idx.search("危急值接报后未双人核对", layer="text_units")

    idx.rebuild([])  # 模拟索引损坏（清空）
    assert idx.count() == 0
    idx.rebuild(records)  # 从事件表全量重建
    after = idx.search("危急值接报后未双人核对", layer="text_units")
    assert before == after


def test_build_records_three_layers():
    """从事件表重建三层记录：text_units / factors / patterns 齐备。"""

    events = [_event("E1", "腕带未佩戴，呼叫床号给药")]
    records = build_records_from_events(events, [_family("PF-R1")])
    layers = {r.layer for r in records}
    assert layers == {"text_units", "factors", "patterns"}
    # text_units 记录带事件号
    assert any(r.entity_id == "E1" and r.layer == "text_units" for r in records)
    # patterns 记录带 fid
    assert any(r.entity_id == "PF-R1" and r.layer == "patterns" for r in records)


# -- 空表不崩 ----------------------------------------------------------------


def test_empty_index_search_no_crash():
    idx = VectorIndex(":memory:")
    assert idx.search("任意查询", layer="text_units") == []
    assert idx.search("任意查询", layer=None) == []
    assert idx.count() == 0


def test_empty_index_rebuild_no_crash():
    idx = VectorIndex(":memory:")
    n = idx.rebuild([])  # 空事件集重建
    assert n == 0
    assert idx.count() == 0
    assert idx.search("查询") == []


def test_build_records_empty_events():
    records = build_records_from_events([], [])
    assert records == []
