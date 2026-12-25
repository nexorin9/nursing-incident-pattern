"""A1 取数适配层验收（Task 5）：文件投递目录 → 统一 IncidentEvent。

覆盖 spec.md 2.1 A1 行的全部失败路径与现场形态：
别名列名 / GB18030 混编 / 缺列拒收 / 坏行跳过计数 / 空事件经过 /
编码回退链全档失败进不可解析清单 / XLSX / 合并表头 / 日期归一 /
单文件坏数据不中断整批。产出字段与 spec 2.2 逐项对齐。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from nursing_incident_pattern.ingest.file_reader import (
    DEFAULT_ENCODING_CHAIN,
    COLUMN_ALIASES,
    CsvFileReader,
    decode_cell,
    decode_cell_strict,
    normalize_date,
)
from nursing_incident_pattern.models import ErrorCode, IngestStatus, SourceChannel

PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_DIR / "tests" / "samples"


def _read_dir(directory: Path, chain=DEFAULT_ENCODING_CHAIN) -> tuple[CsvFileReader, object]:
    reader = CsvFileReader(batch_ref="t5-batch", encoding_chain=chain)
    result = reader.read_batch(directory, "t5-batch")
    return reader, result


def _by_incident(events, incident_no):
    return next(event for event in events if event.incident_no == incident_no)


# -- 1. 别名列名 ------------------------------------------------------------


def test_alias_column_names_are_mapped():
    """「事件号/科室/报告日期/经过」一套别名仍能正确取四个必需列。"""

    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_alias.csv")
    event = _by_incident(events, "<EX-012>")
    assert event.dept_code == "血液科"
    assert event.reported_at == "2026-03-10", "2026/03/10 要归一成 YYYY-MM-DD"
    assert "交接班" in event.narrative
    assert event.source_line == 3, "合并表头下数据从第 3 行起，行号是物理行号"


def test_all_required_columns_have_aliases():
    for key in ("incident_no", "dept_code", "reported_at", "narrative"):
        assert key in COLUMN_ALIASES and COLUMN_ALIASES[key], f"{key} 缺别名映射"


# -- 2. GB18030 混编 ---------------------------------------------------------


def test_gb18030_mixed_cells_decode_correctly():
    """同一文件里 GBK 单元格与 UTF-8 单元格混编，各自解回正确文本。"""

    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    for incident_no in ("<EX-006>", "<EX-011>"):
        event = _by_incident(events, incident_no)
        assert not event.narrative.startswith(("æ", "ä")), "GBK 单元格解成了乱码"
        assert any("\u4e00" <= ch <= "\u9fff" for ch in event.narrative)


def test_default_chain_decodes_gbk_only_file(tmp_path: Path):
    """纯 GB18030 文件走默认回退链（utf-8→gb18030→latin-1）能解回。"""

    source = tmp_path / "gbk_events.csv"
    content = "事件编号,发生科室,上报日期,事件经过\n<EX-G01>,心内科,2026-03-01,值班护士擅自离岗，呼叫铃无人应答。\n"
    source.write_bytes(content.encode("gb18030"))
    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(source)
    assert len(events) == 1
    assert "擅自离岗" in events[0].narrative


# -- 3. 缺列整批拒收 ---------------------------------------------------------


def test_missing_column_rejects_whole_file_and_names_column():
    """缺「事件经过」列 → 整批拒收并列明缺哪列，不产出半截事件。"""

    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_missing_column.csv")
    assert events == [], "缺列文件不应产出事件"
    missing = reader.missing_columns()
    assert "events_missing_column.csv" in missing
    assert "事件经过" in missing["events_missing_column.csv"]


# -- 4. 坏行跳过并计数 -------------------------------------------------------


def test_bad_rows_are_skipped_and_counted():
    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    incident_nos = {event.incident_no for event in events}
    assert "<EX-009>" not in incident_nos, "坏行不应进入事件列表"
    assert reader.counters["bad_rows"] >= 1


def test_blank_rows_are_counted():
    reader = CsvFileReader(batch_ref="t5-batch")
    reader.read_file(SAMPLES / "events_dirty.csv")
    assert reader.counters["blank_rows"] >= 1


# -- 5. 空事件经过 → 不可判定，不硬凑 ---------------------------------------


def test_empty_narrative_is_unparsable_not_dropped():
    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    event = _by_incident(events, "<EX-007>")
    assert event.ingest_status is IngestStatus.UNPARSABLE
    assert event.reject_reason == "事件经过为空"
    assert event.narrative == ""


# -- 6. 编码回退链全档失败 → 不可解析清单 ------------------------------------


def _write_mixed_file(path: Path) -> None:
    """ASCII 表头 + 一行 GBK 单元格 + 一行纯 ASCII 经过（验证不中断整批）。"""

    header = "incident_no,dept_code,reported_at,narrative"
    gbk_row = "<EX-B01>,内科,2026-03-02,护士未执行双人核对即给药"
    ascii_row = "<EX-B02>,WK,2026-03-03,ordinary ascii narrative"
    with path.open("wb") as handle:
        handle.write(header.encode("ascii") + b"\n")
        handle.write(gbk_row.encode("gb18030") + b"\n")
        handle.write(ascii_row.encode("ascii") + b"\n")


def test_encoding_chain_exhausted_row_goes_to_unparsable_list(tmp_path: Path):
    """回退链只有 utf-8 时，GBK 单元格全档失败 → 进不可解析清单并计数。"""

    source = tmp_path / "strict.csv"
    _write_mixed_file(source)
    reader = CsvFileReader(batch_ref="t5-batch", encoding_chain=("utf-8",))
    events = reader.read_file(source)

    details = reader.unparsable_details
    assert len(details) == 1, f"不可解析清单应恰有 1 行，实际 {details}"
    assert details[0]["code"] == ErrorCode.ENCODING_FAIL.value
    assert details[0]["file"] == "strict.csv"
    assert details[0]["line"] == 2
    # 失败可见但不中断整批：ASCII 行照常进来
    assert len(events) == 1
    assert events[0].incident_no == "<EX-B02>"
    assert reader.counters["unparsable_rows"] == 1


def test_read_batch_merges_unparsable_diagnostics(tmp_path: Path):
    """批次汇总携带不可解析清单与缺列信息（失败不静默）。"""

    source = tmp_path / "inbox" / "2026Q2"
    source.mkdir(parents=True)
    _write_mixed_file(source / "strict.csv")
    reader = CsvFileReader(batch_ref="2026Q2", encoding_chain=("utf-8",))
    result = reader.read_batch(source, "2026Q2")
    assert len(result.unparsable_details) == 1
    assert result.unparsable_rows == 1
    assert len(result.events) == 1


def test_single_bad_file_does_not_break_whole_batch(tmp_path: Path):
    """一个文件读失败（坏 XLSX）只跳过并计数，其余文件照常进批。"""

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "broken.xlsx").write_bytes(b"not a real xlsx at all")
    _write_mixed_file(inbox / "good.csv")
    reader = CsvFileReader(batch_ref="t5-batch")
    result = reader.read_batch(inbox, "t5-batch")
    assert result.files_failed == 1
    assert result.files_seen == 2
    # 默认链含 gb18030 兜底：GBK 行与 ASCII 行都解得开，坏文件不影响好文件
    assert len(result.events) == 2
    assert {event.incident_no for event in result.events} == {"<EX-B01>", "<EX-B02>"}


# -- 7. XLSX 与合并表头 ------------------------------------------------------


def test_xlsx_file_is_read_with_merged_title(tmp_path: Path):
    openpyxl = pytest.importorskip("openpyxl", reason="XLSX 读取需要 openpyxl")
    source = tmp_path / "events.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["护理不良事件报告表", "", "", ""])  # 合并标题行
    sheet.append(["事件编号", "发生科室", "上报日期", "事件经过"])
    sheet.append(["<EX-X01>", "呼吸科", "2026-03-04", "危急值接报后未及时通知医师。"])
    sheet.append(["<EX-X02>", "内分泌科", "2026-03-05", "护理级别标识未更换。"])
    workbook.save(source)

    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(source)
    assert len(events) == 2
    first = _by_incident(events, "<EX-X01>")
    assert first.dept_code == "呼吸科"
    assert first.source_line == 3, "物理行号从 1 起算，标题行占第 1 行"


# -- 8. 日期归一 -------------------------------------------------------------


def test_date_normalization_covers_common_formats():
    assert normalize_date("2026/03/10") == "2026-03-10"
    assert normalize_date("2026.03.10") == "2026-03-10"
    assert normalize_date("2026年3月10日") == "2026-03-10"
    assert normalize_date("2026-03-10") == "2026-03-10"
    # Excel 日期序列号（1900 起算）
    serial = "46092"
    expected = (dt.date(1899, 12, 30) + dt.timedelta(days=int(serial))).isoformat()
    assert normalize_date(serial) == expected
    # 认不出的原样保留，不猜
    assert normalize_date("待定") == "待定"
    assert normalize_date("") == ""


# -- 9. 产出字段与 spec 2.2 逐项对齐 ----------------------------------------


def test_event_fields_match_spec_2_2():
    """IncidentEvent 字段与 spec.md 2.2 内部结构逐项对齐。"""

    reader = CsvFileReader(batch_ref="t5-batch")
    events = reader.read_file(SAMPLES / "events_dirty.csv")
    event = _by_incident(events, "<EX-001>")
    assert event.batch_ref == "t5-batch"
    assert event.incident_no == "<EX-001>"
    assert isinstance(event.dept_code, str) and event.dept_code
    assert isinstance(event.dept_dict_version, str)  # 文件通道无字典版本，记空串
    assert event.reported_at  # 已归一
    assert event.narrative
    assert event.source_channel is SourceChannel.FILE
    assert event.ingest_status is IngestStatus.OK
    assert event.reject_reason == ""
    # 写回体 evidence_rows 需要的行号锚点
    assert event.source_file == "events_dirty.csv"
    assert event.source_line == 3


# -- 10. 解码函数本身的契约 ---------------------------------------------------


def test_decode_cell_strict_returns_none_on_exhausted_chain():
    gbk_bytes = "护理级别".encode("gb18030")
    transported = gbk_bytes.decode("latin-1")
    assert decode_cell_strict(transported, ("utf-8",)) is None
    assert decode_cell_strict(transported, ("utf-8", "gb18030")) == "护理级别"
    # 默认链永不失败（latin-1 兜底保住字节不丢）
    assert decode_cell(transported) is not None
