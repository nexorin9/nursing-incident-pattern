"""端到端竖切测试：真实形态投递表 → 首条带制度条款依据的判定 → 落盘产物。

覆盖 Task 1 要求的现场脏数据形态：合并表头、GB18030 混编、空行、坏行、
超长单元格、空事件经过、列名别名、缺列整批拒收。
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nursing_incident_pattern.anchoring import anchor_event, anchor_events
from nursing_incident_pattern.ingest.file_reader import CsvFileReader, decode_cell
from nursing_incident_pattern.models import IngestStatus, VerdictStatus
from nursing_incident_pattern.rules import R1, R10, RULES, cite

PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_DIR / "tests" / "samples"


def _read_all() -> list:
    """按投递目录读一批（含全部样例文件）。"""

    reader = CsvFileReader(batch_ref="test-batch")
    result = reader.read_batch(SAMPLES, "test-batch")
    return list(result.events)


def _read_batch():
    """读一批并返回（读取器, 批次结果, 判定列表）。"""

    reader = CsvFileReader(batch_ref="test-batch")
    result = reader.read_batch(SAMPLES, "test-batch")
    return reader, result, anchor_events(result.events)


# -- 竖切主路径 -----------------------------------------------------------


def test_slice_produces_verdict_with_clause_and_anchor(tmp_path: Path):
    """一条命令跑出带条款 ID、原文片段与行号锚点的判定，并落盘。"""

    out = tmp_path / "patterns.csv"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "nursing_incident_pattern",
            "index",
            "--inbox",
            str(SAMPLES),
            "--out",
            str(out),
        ],
        cwd=PROJECT_DIR,
        env={
            **os.environ,
            "PYTHONPATH": str(PROJECT_DIR / "src"),
            "PYTHONIOENCODING": "utf-8",
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    assert completed.returncode == 0, completed.stderr
    assert out.exists()

    rows = list(csv.DictReader(out.open(encoding="utf-8-sig")))
    matched = [row for row in rows if row["verdict_status"] == "matched"]
    assert len(matched) >= 1, "至少要有一条带条款依据的判定"

    for row in matched:
        assert row["rule_id"] in RULES, "命中的条款 ID 必须在条款表里"
        assert row["incident_no"].startswith("<EX-"), "判定必须挂到事件编号上"
        assert row["evidence"].strip(), "判定必须带原文片段"
        assert int(row["source_line"]) > 0, "判定必须带原文行号锚点"

    r1 = next(row for row in matched if row["rule_id"] == R1.rule_id)
    assert r1["incident_no"] == "<EX-001>"
    assert int(r1["source_line"]) == 3


def test_rule_table_entries_carry_official_basis():
    """条款表每条都带依据文件、文号、条款号与原文摘录。"""

    for rule_id, rule in RULES.items():
        assert rule.rule_id == rule_id
        assert rule.excerpt.strip(), f"{rule_id} 缺原文摘录"
        assert rule.clause.strip(), f"{rule_id} 缺条款号"
        assert rule.operator.strip(), f"{rule_id} 缺判定算子"
    assert "床号" in R1.excerpt
    assert "国卫医发" in R1.doc_number
    assert "十、查对制度" in R1.clause
    assert cite("R1").startswith("国卫医发")


# -- 现场脏数据形态 -------------------------------------------------------


def test_mixed_encoding_cell_is_decoded():
    """GB18030 单元格与 UTF-8 单元格同处一文件，各自解回正确文本。"""

    reader = CsvFileReader(batch_ref="test-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    gbk_event = next(event for event in events if event.incident_no == "<EX-006>")
    assert "护理级别" in gbk_event.narrative, "GBK 单元格要解回正确文本"
    hits = anchor_events([gbk_event])
    assert hits and hits[0].rule_id == "R3"


def test_decode_cell_falls_back_to_gb18030():
    assert decode_cell("护理级别".encode("gb18030").decode("latin-1")) == "护理级别"
    assert decode_cell("护理级别".encode("utf-8").decode("latin-1")) == "护理级别"


def test_merged_title_row_is_skipped_and_line_numbers_are_physical():
    """合并表头（标题行 + 真表头）要跳过标题行，行号锚点指物理行号。"""

    _reader, _result, hits = _read_batch()
    first = next(hit for hit in hits if hit.incident_no == "<EX-001>")
    # 文件第 1 行是标题、第 2 行是表头、第 3 行才是第一条数据
    assert first.source_line == 3
    assert first.source_file == "events_dirty.csv"


def test_alias_column_names_are_mapped():
    """换一套列名的样例表仍能正确取字段。"""

    _reader, _result, hits = _read_batch()
    alias = next(hit for hit in hits if hit.incident_no == "<EX-012>")
    assert alias.rule_id == "R4"
    assert alias.reported_at == "2026-03-10", "2026/03/10 要归一成 YYYY-MM-DD"
    assert alias.source_file == "events_alias.csv"


def test_missing_column_rejects_whole_file():
    """缺列 → 整批拒收并报出缺哪列。"""

    reader = CsvFileReader(batch_ref="test-batch")
    reader.read_file(SAMPLES / "events_missing_column.csv")
    missing = reader.missing_columns()
    assert "events_missing_column.csv" in missing
    assert "事件经过" in missing["events_missing_column.csv"]


def test_empty_narrative_is_undecidable_not_dropped():
    """空事件经过走拒判（R10），不硬凑类别，也不被静默丢弃。"""

    _reader, result, hits = _read_batch()
    empty = [hit for hit in hits if hit.incident_no == "<EX-007>"]
    assert len(empty) == 1
    assert empty[0].verdict_status is VerdictStatus.UNDECIDABLE
    assert empty[0].rule_id == R10.rule_id
    assert any(event.incident_no == "<EX-007>" for event in result.events)


def test_blank_and_bad_rows_are_counted():
    """空行计数跳过；字段数多于表头的坏行计数跳过。"""

    reader, _result, _hits = _read_batch()
    assert reader.counters["blank_rows"] >= 1
    assert reader.counters["bad_rows"] >= 1
    incident_nos = {event.incident_no for event in _read_all()}
    assert "<EX-009>" not in incident_nos, "坏行不应进入事件列表"


def test_long_cell_is_not_truncated():
    """超长单元格（超过 csv 默认字段上限）要完整读进来。"""

    reader = CsvFileReader(batch_ref="test-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    long_event = next(event for event in events if event.incident_no == "<EX-008>")
    assert len(long_event.narrative) > 131072
    assert long_event.narrative.rstrip().endswith("双重核对。")


def test_non_incident_narrative_is_marked_no_basis():
    """有内容但匹配不到条款的，标待确认，不自动定性。"""

    _reader, _result, hits = _read_batch()
    no_basis = [hit for hit in hits if hit.incident_no == "<EX-010>"]
    assert len(no_basis) == 1
    assert no_basis[0].verdict_status is VerdictStatus.NO_BASIS
    assert no_basis[0].rule_id == ""


# -- 逐条判定的行为 --------------------------------------------------------


@pytest.mark.parametrize(
    ("incident_no", "rule_id"),
    [
        ("<EX-001>", "R1"),
        ("<EX-002>", "R3"),
        ("<EX-003>", "R4"),
        ("<EX-004>", "R6"),
        ("<EX-005>", "R7"),
        ("<EX-006>", "R3"),
    ],
)
def test_expected_rule_per_sample_row(incident_no: str, rule_id: str):
    _reader, _result, hits = _read_batch()
    matched = {hit.rule_id for hit in hits if hit.incident_no == incident_no}
    assert rule_id in matched, f"{incident_no} 期望命中 {rule_id}，实际 {matched}"


def test_multi_factor_rule_yields_two_evidence_rows():
    """一条事件命中同一条款的两个因素时，两条证据分别出行。"""

    _reader, _result, hits = _read_batch()
    r6 = [hit for hit in hits if hit.incident_no == "<EX-004>" and hit.rule_id == "R6"]
    assert {hit.factor for hit in r6} == {"值班离岗", "值班通讯"}


def test_anchor_event_keeps_evidence_verbatim():
    """证据句必须是原文片段，不改写。"""

    reader = CsvFileReader(batch_ref="test-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    event = next(item for item in events if item.incident_no == "<EX-002>")
    hits = anchor_event(event)
    assert hits
    assert hits[0].evidence in event.narrative


def test_ingest_status_of_empty_narrative_is_unparsable():
    reader = CsvFileReader(batch_ref="test-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    empty = next(item for item in events if item.incident_no == "<EX-007>")
    assert empty.ingest_status is IngestStatus.UNPARSABLE
    assert empty.reject_reason == "事件经过为空"
