"""A3 取数适配层：只读 SQL 视图 → 统一 `IncidentEvent`。

落地 spec.md 2.1 A3：从护理部自建不良事件台账以**只读视图**
`v_nursing_incident` 取数（字段 `incident_no` / `dept_code` /
`occurred_at` / `narrative`），只读账号、无 DML。

三类失败必须可区分、各带可操作排查提示（spec 2.1 A3「必须实现的失败路径」）：

* **连不上**（网络 / 服务不可达 / 监听错）→ `VIEW_UNREACHABLE`：提示检查
  DSN / 账号 / 网络，并列出期望视图；
* **视图不存在**（改名或未建）→ `VIEW_NOT_FOUND`：提示核对视图清单
  （Oracle 出于安全常把「无权限」也报成 ORA-00942，故提示同时给授权语句）；
* **无 SELECT 权限**（只读账号未授权）→ `NO_SELECT_PRIVILEGE`：提示授权
  语句 `GRANT SELECT ON v_nursing_incident TO <账号>`。

无权限与视图不存在是**两个不同错误码**，不混成同一个。

只读约束：读取器只构造固定的 `SELECT … FROM <视图>`，执行前经
`_assert_read_only` 校验——出现写语句（INSERT/UPDATE/DELETE/DROP/GRANT…）
即拒绝执行。连接串与账号只从环境变量读（`NIP_VIEW_DSN` / `NIP_VIEW_USER` /
`NIP_VIEW_PASSWORD` / `NIP_VIEW_ENCODING`），不硬编码、不落日志。

驱动：生产用 Oracle 只读账号（DB-API 2.0，`oracledb` / `cx_Oracle`）；
本环境离线无驱动，契约测试用 DB-API 连接替身（只在 tests/ 数据层），
真实库按本规范接入时走同一 `ViewReader`。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Callable, Sequence

from ..models import BatchReadResult, ErrorCode, IncidentEvent, IngestStatus, SourceChannel
from .file_reader import normalize_date

logger = logging.getLogger(__name__)

#: 默认视图名（只读）。
DEFAULT_VIEW = "v_nursing_incident"

#: 写语句关键字（出现即拒绝执行——只读账号不该、也不许跑这些）。
_WRITE_KEYWORDS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "GRANT",
    "REVOKE", "MERGE", "TRUNCATE", "EXEC", "EXECUTE", "REPLACE", "CALL",
)

#: Oracle 错误码 → 统一错误码。
_ORA_NO_PRIVILEGE = "ORA-01031"
_ORA_VIEW_NOT_FOUND = "ORA-00942"
#: 连接/监听类错误码（连不上）。
_ORA_CONNECTION_CODES = ("ORA-12541", "ORA-12154", "ORA-12170", "ORA-00119", "ORA-12514")


class ViewIngestError(RuntimeError):
    """A3 视图取数错误：携带统一错误码与可操作排查提示。"""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _resolve_encoding(explicit: str | None) -> str:
    """编码可配置：显式参数 > NIP_VIEW_ENCODING > NLS_LANG（取码位）> utf-8。"""

    if explicit:
        return explicit.strip()
    env = os.environ.get("NIP_VIEW_ENCODING", "").strip()
    if env:
        return env
    nls = os.environ.get("NLS_LANG", "").strip()
    if nls:
        # NLS_LANG 形如 SIMPLIFIED CHINESE_CHINA.AL32UTF8，取最后一个点后的码位
        codec = nls.rsplit(".", 1)[-1].strip()
        if codec:
            return codec
    return "utf-8"


class ViewReader:
    """只读 SQL 视图读取器（A3）。主入口 `fetch_batch()`。"""

    def __init__(
        self,
        connector: Callable[[], object],
        view_name: str = DEFAULT_VIEW,
        encoding: str | None = None,
        batch_ref: str = "",
    ) -> None:
        self._connector = connector
        self._view_name = view_name
        self._encoding = _resolve_encoding(encoding)
        self.batch_ref = batch_ref
        self._encoding_anomalies = 0

    # -- 只读约束 -----------------------------------------------------------

    @staticmethod
    def assert_read_only(sql: str) -> str:
        """校验 SQL 为只读：出现写语句关键字即拒绝（抛 ValueError）。

        这是防御性闸门（读取器只构造固定 SELECT，永不产生写语句）；调用方
        传入写 SQL 属误用，故抛 ValueError 而非运维错误码。
        """

        upper = sql.upper()
        # 去掉字符串字面量再查关键字，避免误伤含「UPDATE」字样的数据值
        stripped = re.sub(r"'[^']*'", "''", upper)
        for keyword in _WRITE_KEYWORDS:
            # 词边界匹配，避免「SELECTED」误伤「SELECT」之外的词
            if re.search(rf"\b{keyword}\b", stripped):
                raise ValueError(
                    f"只读约束：拒绝执行含写语句关键字 {keyword} 的 SQL（A3 账号仅 SELECT）"
                )
        if not stripped.lstrip().startswith("SELECT"):
            raise ValueError("只读约束：A3 仅允许 SELECT 查询")
        return sql

    # -- 主入口 -------------------------------------------------------------

    def fetch_batch(self, batch_ref: str | None = None) -> BatchReadResult:
        """从只读视图取全量事件，产出统一结构 + 编码异常计数。"""

        ref = batch_ref or self.batch_ref
        sql = f"SELECT incident_no, dept_code, occurred_at, narrative FROM {self._view_name}"
        self.assert_read_only(sql)  # 固定 SELECT 也过一遍只读闸门（防呆）

        connection = self._open()
        try:
            cursor = connection.cursor()
            try:
                rows, columns = self._execute(cursor, sql)
            finally:
                cursor.close()
        finally:
            connection.close()

        events = [
            event
            for event in (self._to_row(row, columns, ref) for row in rows)
            if event is not None
        ]
        return BatchReadResult(
            batch_ref=ref,
            events=events,
            files_seen=0,
            files_failed=0,
            encoding_anomalies=self._encoding_anomalies,
        )

    # -- 连接与错误映射 -----------------------------------------------------

    def _open(self):
        try:
            return self._connector()
        except Exception as exc:  # noqa: BLE001 - 驱动的连接错误类型不一
            raise ViewIngestError(
                ErrorCode.VIEW_UNREACHABLE,
                f"连不上视图数据库：{exc}；请检查 NIP_VIEW_DSN / 账号 / 网络，"
                f"期望视图：{self._view_name}",
            ) from exc

    def _execute(self, cursor, sql: str):
        try:
            cursor.execute(sql)
        except Exception as exc:  # noqa: BLE001 - DB-API 异常映射
            raise self._map_db_error(exc) from exc
        rows = cursor.fetchall()
        description = getattr(cursor, "description", None)
        if description:
            columns = [str(col[0]) for col in description]
        else:
            columns = ["incident_no", "dept_code", "occurred_at", "narrative"]
        return rows, columns

    def _map_db_error(self, exc: Exception) -> ViewIngestError:
        text = str(exc)
        upper = text.upper()
        if _ORA_NO_PRIVILEGE in upper or "INSUFFICIENT PRIVILEGES" in upper:
            return ViewIngestError(
                ErrorCode.NO_SELECT_PRIVILEGE,
                f"只读账号无 SELECT 权限：请让 DBA 授权 "
                f"GRANT SELECT ON {self._view_name} TO <只读账号>（原始错误：{text}）",
            )
        if _ORA_VIEW_NOT_FOUND in upper:
            return ViewIngestError(
                ErrorCode.VIEW_NOT_FOUND,
                f"视图不存在或无权限（ORA-00942）：请核对视图清单中是否有 "
                f"{self._view_name}（是否改名/未建），或确认只读账号已获授权"
                f"（原始错误：{text}）",
            )
        if any(code in upper for code in _ORA_CONNECTION_CODES) or isinstance(
            exc, (OSError, ConnectionError)
        ):
            return ViewIngestError(
                ErrorCode.VIEW_UNREACHABLE,
                f"连不上视图数据库：{text}；请检查 NIP_VIEW_DSN / 监听 / 网络，"
                f"期望视图：{self._view_name}",
            )
        return ViewIngestError(
            ErrorCode.VIEW_UNREACHABLE,
            f"视图查询失败：{text}；期望视图：{self._view_name}",
        )

    # -- 行 → 事件 ----------------------------------------------------------

    def _decode_narrative(self, raw) -> str:
        """narrative 可能是 str（驱动已解码）或 bytes（NLS_LANG 非 UTF-8）。

        bytes 按可配置编码解码；解不出的字符以 U+FFFD **标记**而非静默丢，
        并计入 `encoding_anomalies`（spec 2.1 A3「编码坑」）。
        """

        if isinstance(raw, bytes):
            try:
                return raw.decode(self._encoding)
            except (UnicodeDecodeError, LookupError):
                self._encoding_anomalies += 1
                return raw.decode(self._encoding, errors="replace")
        return "" if raw is None else str(raw)

    def _to_row(self, row, columns: Sequence[str], batch_ref: str) -> IncidentEvent | None:
        values = dict(zip(columns, row)) if isinstance(row, (tuple, list)) else row
        incident_no = str(values.get("incident_no", "") or "").strip()
        if not incident_no:
            logger.warning("坏行：视图返回缺 incident_no，跳过")
            return None
        narrative_raw = values.get("narrative")
        narrative = self._decode_narrative(narrative_raw).strip()
        status = IngestStatus.OK
        reject_reason = ""
        if not narrative:
            status = IngestStatus.UNPARSABLE
            reject_reason = "事件经过为空"
        reported_at = normalize_date(str(values.get("occurred_at", "") or "").strip())
        return IncidentEvent(
            batch_ref=batch_ref,
            incident_no=incident_no,
            dept_code=str(values.get("dept_code", "") or "").strip(),
            dept_dict_version="",  # 视图通道无字典版本字段
            reported_at=reported_at,
            narrative=narrative,
            source_channel=SourceChannel.VIEW,
            ingest_status=status,
            reject_reason=reject_reason,
            source_file=self._view_name,
            source_line=0,
        )


def from_env(view_name: str = DEFAULT_VIEW) -> ViewReader:
    """生产装配：从环境变量读连接串，延迟导入 Oracle 驱动（DB-API 2.0）。

    环境变量：`NIP_VIEW_DSN` / `NIP_VIEW_USER` / `NIP_VIEW_PASSWORD` /
    `NIP_VIEW_ENCODING`。驱动缺失时给明确安装提示，不静默。
    """

    dsn = os.environ.get("NIP_VIEW_DSN", "").strip()
    user = os.environ.get("NIP_VIEW_USER", "").strip()
    password = os.environ.get("NIP_VIEW_PASSWORD", "").strip()
    if not dsn:
        raise ViewIngestError(
            ErrorCode.VIEW_UNREACHABLE,
            "NIP_VIEW_DSN 未配置：请设置只读视图连接串（见 .env.example）",
        )

    driver = None
    try:  # pragma: no cover - 取决于运行环境是否装 Oracle 驱动
        import oracledb as driver  # type: ignore
    except ImportError:
        try:
            import cx_Oracle as driver  # type: ignore
        except ImportError:
            driver = None
    if driver is None:
        raise ViewIngestError(
            ErrorCode.VIEW_UNREACHABLE,
            "未安装 Oracle 驱动：生产环境请 pip install oracledb（只读账号）；"
            "本离线环境用 DB-API 连接替身做契约测试",
        )

    def connector():  # pragma: no cover - 生产路径，离线不实连
        return driver.connect(user=user, password=password, dsn=dsn)

    return ViewReader(connector=connector, view_name=view_name, batch_ref=dsn)
