"""三 adapter conformance 验收（Task 16）：同一份样例走 A1 / A2 / A3 逐字段相等。

取数适配层的验收闸门：同一份样例事件分别经 A1 文件投递、A2 正式接口、
A3 只读视图三条路进来，产出的统一内部结构必须**逐字段相等**。

**比对口径（不放宽断言）**：

* 逐字段比对（业务内容字段，三通道对同一样例必须产出一致）：
  `batch_ref` · `incident_no` · `dept_code` · `dept_dict_version` ·
  `reported_at`（归一后）· `narrative`（去首尾空白后）· `ingest_status` ·
  `reject_reason` · `dept_unattributable`。
* **排除**通道专属溯源字段（设计上必然不同，不参与相等比对）：
  `source_channel`（file/api/view，Task 16 明文排除）、`source_file`、
  `source_line`（投递文件行号锚点 vs 接口路径 vs 视图名，各通道语义不同）。

差异场景覆盖：日期格式不同（Excel 序列号 / ISO 字符串 / 日期对象 → 归一到
同一 reported_at）、科室名与科室码（三通道传同一 dept_code，适配层不改写）、
空值与全角字符（narrative 去空白后全角字符原样保留；空经过三通道一致
UNPARSABLE）。任一字段不等即判定取数层不一致——测试断言失败，不放宽。
"""

from __future__ import annotations

import datetime as dt
import csv
import tempfile
from pathlib import Path

import httpx
import pytest

from nursing_incident_pattern.ingest.api_reader import ApiEMRReader
from nursing_incident_pattern.ingest.file_reader import CsvFileReader, normalize_date
from nursing_incident_pattern.ingest.view_reader import ViewReader
from nursing_incident_pattern.models import IncidentEvent

BATCH_REF = "CONF-2026Q1"

#: 逐字段比对的业务内容字段。
COMPARE_FIELDS = (
    "batch_ref",
    "incident_no",
    "dept_code",
    "dept_dict_version",
    "reported_at",
    "narrative",
    "ingest_status",
    "reject_reason",
    "dept_unattributable",
)

#: 通道专属溯源字段（设计上不同，排除比对）。
PROVENANCE_FIELDS = ("source_channel", "source_file", "source_line")


# -- 逻辑样例（三通道共用同一份内容）----------------------------------------

# Excel 序列号 45000 对应的 ISO 日期（A2/A3 用 ISO，A1 用序列号，须归一一致）
_SERIAL = "45000"
_SERIAL_ISO = (dt.date(1899, 12, 30) + dt.timedelta(days=int(_SERIAL))).isoformat()


def _sample() -> list[dict]:
    """同一份样例事件的逻辑内容（编号 / 科室 / 日期 / 经过）。"""

    return [
        {
            "incident_no": "CONF-001",
            "dept_code": "心内科",
            "date_iso": "2026-03-01",
            "date_a1": "2026/03/01",  # A1 用斜杠格式
            "narrative": "护士未执行双人核对即给药。",
        },
        {
            "incident_no": "CONF-002",
            "dept_code": "骨科",
            "date_iso": _SERIAL_ISO,
            "date_a1": _SERIAL,  # A1 用 Excel 序列号
            "narrative": "  ＡＢＣ，全角字符与空白。  ",  # 首尾空白 + 全角
        },
        {
            "incident_no": "CONF-003",
            "dept_code": "呼吸科",
            "date_iso": "2026-03-03",
            "date_a1": "2026-03-03",
            "narrative": "",  # 空经过 → 三通道一致 UNPARSABLE
        },
    ]


# -- 三通道读取 --------------------------------------------------------------


def _read_a1(directory: Path) -> list[IncidentEvent]:
    reader = CsvFileReader(batch_ref=BATCH_REF)
    result = reader.read_batch(directory, BATCH_REF)
    return result.events


def _write_a1_csv(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    csv_path = directory / "conf_events.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["事件编号", "发生科室", "上报日期", "事件经过"])
        for item in _sample():
            writer.writerow(
                [item["incident_no"], item["dept_code"], item["date_a1"], item["narrative"]]
            )


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows
        self.description = [("incident_no",), ("dept_code",), ("occurred_at",), ("narrative",)]
        self.closed = False

    def execute(self, sql):
        pass

    def fetchall(self):
        return self._rows

    def close(self):
        self.closed = True


class _FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def close(self):
        pass


def _read_a3() -> list[IncidentEvent]:
    rows = []
    for item in _sample():
        # A3 用日期对象（occurred_at 是 DATE 列），narrative 原样
        occurred = dt.date.fromisoformat(item["date_iso"])
        rows.append((item["incident_no"], item["dept_code"], occurred, item["narrative"]))
    reader = ViewReader(connector=lambda: _FakeConnection(_FakeCursor(rows)), batch_ref=BATCH_REF)
    return reader.fetch_batch(BATCH_REF).events


def _read_a2() -> list[IncidentEvent]:
    incidents = []
    for item in _sample():
        incidents.append(
            {
                "incident_no": item["incident_no"],
                "dept_code": item["dept_code"],
                "reported_at": item["date_iso"],  # A2 用 ISO 字符串
                "narrative": item["narrative"],
                # dept_dict_version 省略 → 与 A1/A3 的 "" 一致
            }
        )
    payload = {"incidents": incidents, "next_cursor": None, "page_size": len(incidents)}

    def handler(request):
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    reader = ApiEMRReader(
        batch_ref=BATCH_REF,
        base_url="http://emr.example",
        api_token="t",
        client=client,
        sleep=lambda s: None,
    )
    return reader.fetch_batch(BATCH_REF).events


# -- conformance 主断言 ------------------------------------------------------


def _index_by_incident(events: list[IncidentEvent]) -> dict[str, IncidentEvent]:
    return {event.incident_no: event for event in events}


def test_three_adapters_agree_field_by_field():
    """同一份样例走 A1/A2/A3，业务内容字段逐字段相等。"""

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "inbox"
        _write_a1_csv(directory)
        a1 = _index_by_incident(_read_a1(directory))
        a2 = _index_by_incident(_read_a2())
        a3 = _index_by_incident(_read_a3())

    sample = _sample()
    assert len(a1) == len(a2) == len(a3) == len(sample), "三通道事件数应与样例一致"

    for item in sample:
        no = item["incident_no"]
        e1, e2, e3 = a1[no], a2[no], a3[no]
        for field in COMPARE_FIELDS:
            v1, v2, v3 = getattr(e1, field), getattr(e2, field), getattr(e3, field)
            assert v1 == v2 == v3, (
                f"{no} 字段 {field} 三通道不一致：A1={v1!r} A2={v2!r} A3={v3!r}"
            )


def test_date_formats_converge():
    """日期格式差异（A1 斜杠/序列号，A2 ISO，A3 日期对象）归一到同一 reported_at。"""

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "inbox"
        _write_a1_csv(directory)
        a1 = _index_by_incident(_read_a1(directory))
        a3 = _index_by_incident(_read_a3())
        a2 = _index_by_incident(_read_a2())

    # CONF-001：A1 斜杠 2026/03/01 → 2026-03-01
    assert a1["CONF-001"].reported_at == "2026-03-01"
    assert a2["CONF-001"].reported_at == "2026-03-01"
    assert a3["CONF-001"].reported_at == "2026-03-01"
    # CONF-002：A1 Excel 序列号 45000 → 与 A2/A3 的 ISO 一致
    assert a1["CONF-002"].reported_at == _SERIAL_ISO
    assert a2["CONF-002"].reported_at == _SERIAL_ISO
    assert a3["CONF-002"].reported_at == _SERIAL_ISO


def test_fullwidth_and_whitespace_converge():
    """全角字符与首尾空白：三通道 narrative 去空白后原样保留全角。"""

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "inbox"
        _write_a1_csv(directory)
        a1 = _index_by_incident(_read_a1(directory))
        a2 = _index_by_incident(_read_a2())
        a3 = _index_by_incident(_read_a3())

    expected = "ＡＢＣ，全角字符与空白。"
    assert a1["CONF-002"].narrative == expected
    assert a2["CONF-002"].narrative == expected
    assert a3["CONF-002"].narrative == expected


def test_empty_narrative_converges_to_unparsable():
    """空经过：三通道一致 UNPARSABLE + 同一 reject_reason。"""

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "inbox"
        _write_a1_csv(directory)
        a1 = _index_by_incident(_read_a1(directory))
        a2 = _index_by_incident(_read_a2())
        a3 = _index_by_incident(_read_a3())

    for events in (a1, a2, a3):
        assert events["CONF-003"].ingest_status.value == "unparsable"
        assert events["CONF-003"].reject_reason == "事件经过为空"


def test_provenance_fields_differ_but_content_agrees():
    """溯源字段（source_channel/file/line）各通道不同——确认排除比对是对的。"""

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "inbox"
        _write_a1_csv(directory)
        a1 = _index_by_incident(_read_a1(directory))
        a2 = _index_by_incident(_read_a2())
        a3 = _index_by_incident(_read_a3())

    # source_channel 必然不同（file/api/view）
    channels = {a1["CONF-001"].source_channel.value, a2["CONF-001"].source_channel.value, a3["CONF-001"].source_channel.value}
    assert channels == {"file", "api", "view"}
    # 内容字段仍相等（前面已断言），这里确认溯源字段确实不参与内容比对
    assert a1["CONF-001"].source_line != a2["CONF-001"].source_line or a1["CONF-001"].source_file != a2["CONF-001"].source_file


def test_conformance_is_strict_not_lenient():
    """防呆：比对字段集非空、溯源排除集非空，且两者不相交（断言不放宽）。"""

    import dataclasses

    assert COMPARE_FIELDS, "比对字段集为空——conformance 失去意义"
    assert set(PROVENANCE_FIELDS) & set(COMPARE_FIELDS) == set(), "溯源字段不应参与内容比对"
    # 确认 IncidentEvent 确有这些字段（防字段名拼错导致 getattr 静默 None）
    event_fields = {f.name for f in dataclasses.fields(IncidentEvent)}
    for field in COMPARE_FIELDS + PROVENANCE_FIELDS:
        assert field in event_fields, f"IncidentEvent 缺字段 {field}"
