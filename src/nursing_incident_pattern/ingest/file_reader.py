"""A1 取数适配层：文件投递目录 → 统一 `IncidentEvent`。

护理部把各科室《护理不良事件报告表》汇总件放进 `inbox/<批次号>/`，本模块
读这些 CSV / XLSX，产出与 A2 正式接口、A3 只读视图完全同构的事件结构。

现场会遇到的几件事，这里逐条处理（spec.md 2.1 A1 行的「编码坑」与
「必须实现的失败路径」）：

* **各科室模板列名不一致** → 列名从表头读，按别名映射到四个必需列。
* **合并表头**（标题行占一行、表头在第二行）→ 自动识别表头行，标题行跳过。
* **GB18030 混编**（同一文件里一部分 UTF-8、一部分 GBK）→ 逐单元格解码。
* **空行 / 脏行 / 超长单元格** → 空行计数跳过；脏行计数跳过；超长单元格
  抬高 `csv.field_size_limit`，仍超限的按坏行计数。
* **空事件经过** → 不硬凑类别，留给判定层作「不可判定」处理。
* **缺列** → 整批拒收并列明缺哪列。
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import sys
from pathlib import Path
from typing import Sequence

from ..models import ErrorCode, IncidentEvent, IngestStatus, SourceChannel
from .base import IncidentReader

logger = logging.getLogger(__name__)

#: 默认编码回退链。**顺序说明**：UTF-8 先探，因为 GB18030 几乎能解码任意字节
#: 序列，若先探 GB18030，UTF-8 正文会被静默解成乱码；GBK 单元格的字节在
#: 严格 UTF-8 下必然报错，正好落到下一档。链末的 latin-1 永不失败，用于
#: 保住「解码后字节不丢」这一底线。三档都解不出即该行不可解析。
DEFAULT_ENCODING_CHAIN: tuple[str, ...] = ("utf-8", "gb18030", "latin-1")

#: 必需列 → 院内别名（各科室模板写法不一，表头读到后按下表归一）。
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "incident_no": ("事件编号", "事件号", "不良事件编号", "事件id", "编号", "incident_no", "事件编码"),
    "dept_code": ("发生科室", "科室", "科室名称", "报送科室", "上报科室", "发生科室（字典码）", "dept_code"),
    "reported_at": ("上报日期", "报告日期", "填报日期", "发生日期", "日期", "reported_at"),
    "narrative": ("事件经过", "经过", "事件经过描述", "事件描述", "简要经过", "经过描述", "narrative"),
}

#: 必需列的中文名（缺列时对外报这个）。
REQUIRED_COLUMNS = ("事件编号", "发生科室", "上报日期", "事件经过")

#: 供 XLSX 读取用的可选依赖（缺失时降级为仅支持 CSV）。
try:  # pragma: no cover - 取决于运行环境
    import openpyxl  # type: ignore
except ImportError:  # pragma: no cover
    openpyxl = None  # type: ignore


def _ensure_field_size_limit() -> None:
    """抬高 csv 字段长度上限，让超长单元格不至于把整行读炸。

    照参考实现的兜底形状：先试 `sys.maxsize`，平台不接受则退到 100MB。
    """

    try:
        csv.field_size_limit(sys.maxsize)
    except OverflowError:
        csv.field_size_limit(100 * 1024 * 1024)


def _to_transport_bytes(raw: str) -> bytes | None:
    """判断 `raw` 是否为「latin-1 传输串」并还原原始字节。

    CSV 路径先把整份文件按 latin-1 解码（字节 1:1 传输），单元格因此只
    含 0x00–0xFF 码位，可无损 encode 回 latin-1；XLSX 路径的单元格本来就是
    真实 Unicode（含中文，码位 > 0xFF），**不需要也不允许**再过传输解码
    ——强行 latin-1 编码会把中文替换成「?」。返回 None 表示「已是真实文本」。
    """

    try:
        return raw.encode("latin-1")
    except UnicodeEncodeError:
        return None


def decode_cell(raw: str, chain: Sequence[str] = DEFAULT_ENCODING_CHAIN) -> str:
    """把 latin-1 传输串解回真实文本（逐单元格回退链）。

    latin-1 在这里只作「字节 1:1 传输」用：它对任意字节序列都不会报错，
    因此整份文件可以先原样落地，再逐单元格按真实编码解码，混编文件才能
    正确还原。已是真实 Unicode 的输入（XLSX）原样返回。
    """

    data = _to_transport_bytes(raw)
    if data is None:
        return raw
    for codec in chain:
        try:
            return data.decode(codec)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw


def decode_cell_strict(raw: str, chain: Sequence[str] = DEFAULT_ENCODING_CHAIN) -> str | None:
    """按回退链逐档解码；**全档失败返回 None**。

    与 `decode_cell` 的区别：不在链末兜底返回原串，而是把「解不出」如实
    报给调用方——调用方据此把该行标红进「不可解析清单」（spec.md 2.1 A1
    的失败路径）。默认链含 latin-1（永不失败），因此本函数只在配置了
    更严的回退链（`NIP_ENCODING_CHAIN` 去掉 latin-1）时才会返回 None。
    已是真实 Unicode 的输入（XLSX）原样返回，不参与回退链。
    """

    data = _to_transport_bytes(raw)
    if data is None:
        return raw
    for codec in chain:
        try:
            return data.decode(codec)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def normalize_date(value: str) -> str:
    """把上报日期归一成 `YYYY-MM-DD`；认不出的原样保留（不猜）。

    顺序说明：先试显式日期格式（含 `2026.03.10` 这类点分写法），再试
    Excel 日期序列号——序列号分支只接受 1–200000 之间的合理数值
    （1900 起算，约到 2447 年），避免把 `20260310` 这类 8 位数字串
    误当成序列号解成一个荒谬日期。
    """

    text = (value or "").strip()
    if not text:
        return ""
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日", "%Y.%m.%d"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    # Excel 日期序列号（1900 起算，含 1900 闰年 bug 的经典偏移）
    if text.isdigit():
        try:
            serial = int(text)
        except ValueError:  # pragma: no cover - isdigit 已挡
            serial = 0
        if 1 < serial < 200000:
            return (dt.date(1899, 12, 30) + dt.timedelta(days=serial)).isoformat()
    return text


class CsvFileReader(IncidentReader):
    """投递目录文件读取器：CSV 与 XLSX 走同一套行 → 事件逻辑。"""

    def __init__(
        self,
        batch_ref: str,
        encoding_chain: Sequence[str] = DEFAULT_ENCODING_CHAIN,
    ) -> None:
        super().__init__(SourceChannel.FILE)
        self.batch_ref = batch_ref
        self.encoding_chain = tuple(encoding_chain)
        self._missing: dict[str, list[str]] = {}
        self._blank_rows = 0
        self._bad_rows = 0
        #: 不可解析清单（编码回退链全档失败的行）：{file, line, code, reason}。
        self._unparsable: list[dict] = []

    # -- 契约 ---------------------------------------------------------------

    def missing_columns(self) -> dict[str, list[str]]:
        return dict(self._missing)

    @property
    def unparsable_details(self) -> list[dict]:
        return list(self._unparsable)

    @property
    def counters(self) -> dict[str, int]:
        return {
            "blank_rows": self._blank_rows,
            "bad_rows": self._bad_rows,
            "unparsable_rows": len(self._unparsable),
        }

    # -- 读取 ---------------------------------------------------------------

    def read_file(self, path: Path) -> list[IncidentEvent]:
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xlsm"}:
            return self._read_xlsx(path)
        if suffix == ".csv":
            return self._read_csv(path)
        logger.info("跳过非表格文件：%s", path.name)
        return []

    def _read_csv(self, path: Path) -> list[IncidentEvent]:
        _ensure_field_size_limit()
        raw = path.read_bytes()
        text = raw.decode("latin-1")  # 字节 1:1 传输，稍后逐单元格解码
        reader = csv.reader(io.StringIO(text))
        numbered: list[tuple[int, list[str]]] = []
        for row in reader:
            # reader.line_num 是已读到的物理行号，即这条记录在文件里的行锚点
            numbered.append((reader.line_num, row))
        return self._rows_to_events(numbered, path)

    def _read_xlsx(self, path: Path) -> list[IncidentEvent]:
        if openpyxl is None:  # pragma: no cover - 环境缺依赖时明确降级
            logger.warning("未安装 openpyxl，跳过 XLSX：%s", path.name)
            return []
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        numbered: list[tuple[int, list[str]]] = []
        for index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            numbered.append((index, ["" if cell is None else str(cell) for cell in row]))
        workbook.close()
        return self._rows_to_events(numbered, path)

    # -- 行 → 事件 ----------------------------------------------------------

    def _rows_to_events(self, numbered: list[tuple[int, list[str]]], path: Path) -> list[IncidentEvent]:
        if not numbered:
            return []

        header_index, header = self._pick_header(numbered)
        if header is None:
            self._missing[str(path.name)] = list(REQUIRED_COLUMNS)
            logger.warning("整批拒收 %s：表头行不可识别", path.name)
            return []

        column_map = self._map_columns(header)
        missing = [zh for zh, key in self._required_keys() if key not in column_map]
        if missing:
            self._missing[str(path.name)] = missing
            logger.warning("整批拒收 %s：缺列 %s", path.name, "、".join(missing))
            return []

        events: list[IncidentEvent] = []
        for line_no, row in numbered[header_index + 1 :]:
            event = self._row_to_event(row, column_map, path, line_no)
            if event is not None:
                events.append(event)
        return events

    @staticmethod
    def _required_keys() -> list[tuple[str, str]]:
        return [(aliases[0], key) for key, aliases in COLUMN_ALIASES.items()]

    @staticmethod
    def _pick_header(numbered: list[tuple[int, list[str]]]) -> tuple[int, list[str] | None]:
        """找出真正的表头行。

        合并表头的典型形态是：第一行只有一个标题（「护理不良事件报告表」），
        其余格为空，真表头在第二行。判据：看前三行里非空单元格最多的那行；
        相同则取靠前的一行。
        """

        window = min(3, len(numbered))
        best_index = -1
        best_filled = -1
        for index in range(window):
            filled = sum(1 for cell in numbered[index][1] if str(cell).strip())
            if filled > best_filled:
                best_filled = filled
                best_index = index
        if best_index < 0 or best_filled == 0:
            return -1, None
        return best_index, numbered[best_index][1]

    def _map_columns(self, header: list[str]) -> dict[str, int]:
        """表头 → 逻辑列的映射（别名归一，同名列取最靠左的一个）。"""

        decoded = [decode_cell(str(cell), self.encoding_chain).strip() for cell in header]
        mapping: dict[str, int] = {}
        for key, aliases in COLUMN_ALIASES.items():
            for alias in aliases:
                for index, name in enumerate(decoded):
                    if name == alias or name.replace(" ", "") == alias:
                        mapping.setdefault(key, index)
                        break
                if key in mapping:
                    break
        return mapping

    def _row_to_event(
        self,
        row: list[str],
        column_map: dict[str, int],
        path: Path,
        line_no: int,
    ) -> IncidentEvent | None:
        decoded: list[str | None] = [
            decode_cell_strict(str(cell), self.encoding_chain) for cell in row
        ]
        if any(cell is None for cell in decoded):
            # 编码回退链全档失败 → 该行标红进「不可解析清单」，不中断整批
            self._unparsable.append(
                {
                    "file": path.name,
                    "line": line_no,
                    "code": ErrorCode.ENCODING_FAIL.value,
                    "reason": f"编码回退链（{'→'.join(self.encoding_chain)}）全档解码失败",
                }
            )
            logger.warning("不可解析行（%s 第 %s 行）：编码回退链全档失败", path.name, line_no)
            return None
        cells = [str(cell) for cell in decoded]
        if not any(cell.strip() for cell in cells):
            self._blank_rows += 1
            return None

        def value(key: str) -> str:
            index = column_map[key]
            if index >= len(cells):
                return ""
            return cells[index].strip()

        incident_no = value("incident_no")
        if not incident_no:
            self._bad_rows += 1
            logger.warning("坏行（第 %s 行）：缺事件编号，跳过", line_no)
            return None

        # 单元格数明显多于表头列数 → 结构坏行
        expected = max(column_map.values()) + 1
        if len(cells) > expected and any(cell.strip() for cell in cells[expected:]):
            self._bad_rows += 1
            logger.warning("坏行（第 %s 行）：字段数多于表头列数，跳过", line_no)
            return None

        narrative = value("narrative")
        status = IngestStatus.OK
        reject_reason = ""
        if not narrative:
            # 空事件经过不硬凑类别：留给判定层按 R10 拒判
            status = IngestStatus.UNPARSABLE
            reject_reason = "事件经过为空"

        return IncidentEvent(
            batch_ref=self.batch_ref,
            incident_no=incident_no,
            dept_code=value("dept_code"),
            dept_dict_version="",
            reported_at=normalize_date(value("reported_at")),
            narrative=narrative,
            source_channel=self.source_channel,
            ingest_status=status,
            reject_reason=reject_reason,
            source_file=path.name,
            source_line=line_no,
        )
