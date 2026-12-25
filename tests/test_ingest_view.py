"""A3 取数适配层验收（Task 15）：只读 SQL 视图取数 + 三类错误码可区分。

覆盖：正常取数（字段映射 + 日期归一）、连不上 / 视图不存在 / 无 SELECT
权限三类错误码分离且各带排查提示、编码可配置（异常字符标记而非静默丢）、
只读约束（写语句拒绝执行）、坏行跳过、空经过 UNPARSABLE。

DB-API 连接替身只在 tests/ 数据层；真实 Oracle 只读账号按 spec 2.1 A3
接入时走同一 ViewReader（本离线环境无驱动，from_env 给明确安装提示）。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.ingest.view_reader import (
    DEFAULT_VIEW,
    ViewIngestError,
    ViewReader,
    _resolve_encoding,
    from_env,
)
from nursing_incident_pattern.models import ErrorCode, IngestStatus, SourceChannel

COLUMNS = ["incident_no", "dept_code", "occurred_at", "narrative"]


class FakeCursor:
    def __init__(self, rows=None, execute_error=None, description=None):
        self._rows = rows or []
        self._execute_error = execute_error
        self.description = description if description is not None else [(c,) for c in COLUMNS]
        self.executed: list[str] = []
        self.closed = False

    def execute(self, sql):
        self.executed.append(sql)
        if self._execute_error is not None:
            raise self._execute_error

    def fetchall(self):
        return self._rows

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _reader(cursor=None, connector=None, **kwargs) -> ViewReader:
    if connector is None:
        connector = lambda: FakeConnection(cursor if cursor is not None else FakeCursor())  # noqa: E731
    return ViewReader(connector=connector, **kwargs)


def _row(no="EX-001", dept="心内科", when="2026-03-01", narrative="以床号核对身份。"):
    return (no, dept, when, narrative)


# -- 正常取数 ----------------------------------------------------------------


def test_normal_fetch_maps_fields():
    cursor = FakeCursor(rows=[_row(), _row("EX-002", "骨科", "2026/03/02", "交接班未专册记录。")])
    result = _reader(cursor).fetch_batch("2026Q1")

    assert len(result.events) == 2
    first = result.events[0]
    assert first.incident_no == "EX-001"
    assert first.dept_code == "心内科"
    assert first.reported_at == "2026-03-01"
    assert first.narrative == "以床号核对身份。"
    assert first.source_channel is SourceChannel.VIEW
    assert first.ingest_status is IngestStatus.OK
    assert first.source_file == DEFAULT_VIEW
    # 日期归一：2026/03/02 → 2026-03-02
    assert result.events[1].reported_at == "2026-03-02"
    # 连接与游标都被关掉（资源不泄漏）
    assert cursor.closed


def test_executed_sql_is_select_on_view():
    cursor = FakeCursor(rows=[_row()])
    _reader(cursor).fetch_batch("2026Q1")
    sql = cursor.executed[0]
    assert sql.upper().startswith("SELECT")
    assert DEFAULT_VIEW in sql


def test_empty_narrative_is_unparsable():
    cursor = FakeCursor(rows=[_row(narrative="")])
    result = _reader(cursor).fetch_batch("2026Q1")
    assert result.events[0].ingest_status is IngestStatus.UNPARSABLE
    assert result.events[0].reject_reason == "事件经过为空"


def test_row_without_incident_no_is_skipped():
    cursor = FakeCursor(rows=[("", "心内科", "2026-03-01", "x"), _row("EX-001")])
    result = _reader(cursor).fetch_batch("2026Q1")
    assert len(result.events) == 1
    assert result.events[0].incident_no == "EX-001"


# -- 三类错误码可区分 --------------------------------------------------------


def test_connection_failure_is_unreachable():
    def bad_connector():
        raise OSError("connection refused")

    with pytest.raises(ViewIngestError) as excinfo:
        _reader(connector=bad_connector).fetch_batch("2026Q1")
    assert excinfo.value.code is ErrorCode.VIEW_UNREACHABLE
    assert DEFAULT_VIEW in excinfo.value.message, "连不上要列出期望视图"


def test_view_not_found_is_distinct_code():
    cursor = FakeCursor(execute_error=Exception("ORA-00942: table or view does not exist"))
    with pytest.raises(ViewIngestError) as excinfo:
        _reader(cursor).fetch_batch("2026Q1")
    assert excinfo.value.code is ErrorCode.VIEW_NOT_FOUND
    assert "视图清单" in excinfo.value.message or DEFAULT_VIEW in excinfo.value.message


def test_no_privilege_is_distinct_code():
    cursor = FakeCursor(execute_error=Exception("ORA-01031: insufficient privileges"))
    with pytest.raises(ViewIngestError) as excinfo:
        _reader(cursor).fetch_batch("2026Q1")
    assert excinfo.value.code is ErrorCode.NO_SELECT_PRIVILEGE
    assert "GRANT SELECT" in excinfo.value.message, "无权限要带授权语句提示"


def test_three_error_codes_are_all_distinct():
    """连不上 / 视图不存在 / 无权限 是三个不同错误码，不混成同一个。"""

    codes = set()

    def unreachable():
        raise OSError("network down")

    with pytest.raises(ViewIngestError) as e1:
        _reader(connector=unreachable).fetch_batch("b")
    codes.add(e1.value.code)

    with pytest.raises(ViewIngestError) as e2:
        _reader(FakeCursor(execute_error=Exception("ORA-00942"))).fetch_batch("b")
    codes.add(e2.value.code)

    with pytest.raises(ViewIngestError) as e3:
        _reader(FakeCursor(execute_error=Exception("ORA-01031"))).fetch_batch("b")
    codes.add(e3.value.code)

    assert codes == {ErrorCode.VIEW_UNREACHABLE, ErrorCode.VIEW_NOT_FOUND, ErrorCode.NO_SELECT_PRIVILEGE}
    assert len(codes) == 3


def test_connection_error_code_maps_to_unreachable():
    cursor = FakeCursor(execute_error=Exception("ORA-12541: TNS:no listener"))
    with pytest.raises(ViewIngestError) as excinfo:
        _reader(cursor).fetch_batch("2026Q1")
    assert excinfo.value.code is ErrorCode.VIEW_UNREACHABLE


# -- 编码可配置 + 异常字符标记 ------------------------------------------------


def test_bytes_narrative_decoded_with_configured_encoding():
    """NLS_LANG 非 UTF-8：GBK 字节按配置编码解回，无异常计数。"""

    gbk_bytes = "护理级别未标识".encode("gb18030")
    cursor = FakeCursor(rows=[("EX-001", "心内科", "2026-03-01", gbk_bytes)])
    result = _reader(cursor, encoding="gb18030").fetch_batch("2026Q1")
    assert result.events[0].narrative == "护理级别未标识"
    assert result.encoding_anomalies == 0


def test_undecodable_bytes_marked_not_dropped():
    """解不出的字节以 U+FFFD 标记（不静默丢字符）并计数。"""

    bad_bytes = b"\xff\xfe\xfd invalid utf-8"
    cursor = FakeCursor(rows=[("EX-001", "心内科", "2026-03-01", bad_bytes)])
    result = _reader(cursor, encoding="utf-8").fetch_batch("2026Q1")
    event = result.events[0]
    assert event is not None, "编码异常行仍保留（不静默丢）"
    assert "\ufffd" in event.narrative, "异常字符以 U+FFFD 标记"
    assert result.encoding_anomalies == 1


def test_resolve_encoding_precedence(monkeypatch):
    monkeypatch.setenv("NIP_VIEW_ENCODING", "env-codec")
    monkeypatch.setenv("NLS_LANG", "SIMPLIFIED CHINESE_CHINA.AL32UTF8")
    assert _resolve_encoding("explicit") == "explicit"
    assert _resolve_encoding(None) == "env-codec"
    monkeypatch.delenv("NIP_VIEW_ENCODING")
    assert _resolve_encoding(None) == "AL32UTF8", "NLS_LANG 取码位"
    monkeypatch.delenv("NLS_LANG")
    assert _resolve_encoding(None) == "utf-8"


# -- 只读约束 ----------------------------------------------------------------


@pytest.mark.parametrize(
    "write_sql",
    [
        "INSERT INTO v_nursing_incident VALUES (1)",
        "UPDATE v_nursing_incident SET narrative='x'",
        "DELETE FROM v_nursing_incident",
        "DROP VIEW v_nursing_incident",
        "GRANT SELECT ON v_nursing_incident TO public",
        "SELECT * FROM t; DROP TABLE t",
    ],
)
def test_read_only_constraint_rejects_write_statements(write_sql):
    with pytest.raises(ValueError):
        ViewReader.assert_read_only(write_sql)


def test_read_only_constraint_allows_select():
    sql = "SELECT incident_no, dept_code FROM v_nursing_incident"
    assert ViewReader.assert_read_only(sql) == sql


def test_read_only_constraint_ignores_keyword_in_string_literal():
    """字符串字面量里的「UPDATE」不误伤（去字面量后再查关键字）。"""

    sql = "SELECT incident_no FROM v_nursing_incident WHERE narrative = 'UPDATE 记录'"
    assert ViewReader.assert_read_only(sql) == sql


def test_non_select_is_rejected():
    with pytest.raises(ValueError):
        ViewReader.assert_read_only("TRUNCATE TABLE v_nursing_incident")


# -- from_env 驱动缺失给明确提示（离线环境）----------------------------------


def test_from_env_missing_dsn_raises(monkeypatch):
    monkeypatch.delenv("NIP_VIEW_DSN", raising=False)
    with pytest.raises(ViewIngestError) as excinfo:
        from_env()
    assert "NIP_VIEW_DSN" in excinfo.value.message
