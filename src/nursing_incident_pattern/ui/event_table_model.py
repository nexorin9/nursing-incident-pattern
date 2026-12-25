"""事件明细表模型（右栏「事件明细」）。

列：事件编号 / 发生科室 / 上报日期 / 原文摘要。

两处细节决定这张表好不好用：

* **上报日期右对齐 + 等宽数字**——日期要能上下扫着比大小，右对齐加等宽才做得到；
* **原文摘要给 tooltip**——单元格截断显示，但鼠标停上去能看全文，
  tooltip 里同时带投递文件里的行号锚点，第 45 条的原文抽屉据此回跳。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

#: 角色常量在模块级取一次（虚拟方法里不做枚举查表，见 pattern_list_model 的说明）。
_DISPLAY_ROLE = int(Qt.ItemDataRole.DisplayRole)
_ALIGNMENT_ROLE = int(Qt.ItemDataRole.TextAlignmentRole)
_TOOLTIP_ROLE = int(Qt.ItemDataRole.ToolTipRole)


@dataclass(frozen=True)
class EventRow:
    """事件明细的一行。"""

    incident_no: str
    dept_code: str
    reported_at: str
    summary: str
    source_file: str = ""
    source_line: int = 0


class EventTableModel(QAbstractTableModel):
    """事件明细模型。"""

    HEADERS = ("事件编号", "发生科室", "上报日期", "原文摘要")
    #: 需要右对齐 + 等宽数字的列（上报日期）。
    NUMERIC_COLUMNS = frozenset({2})
    #: 原文摘要列下标。
    SUMMARY_COLUMN = 3
    #: 自定义角色：取回事件编号。
    ID_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[EventRow] = []
        self._sort_column = -1
        self._sort_order = Qt.SortOrder.AscendingOrder

    def set_events(self, rows: list[EventRow]) -> None:
        """整批替换事件明细。"""

        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()
        if self._sort_column >= 0:
            self._apply_sort()

    def rows(self) -> list[EventRow]:
        """当前行。"""

        return list(self._rows)

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        """按列排序（表头点击经 QTableView.setSortingEnabled 触发）。"""

        self._sort_column = column
        self._sort_order = order
        self._apply_sort()

    def _apply_sort(self) -> None:
        if self._sort_column < 0:
            return
        column = self._sort_column
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder

        def key(row: EventRow):
            if column == 0:
                return row.incident_no
            if column == 1:
                return row.dept_code
            if column == 2:
                return row.reported_at
            return row.summary

        self.beginResetModel()
        self._rows.sort(key=key, reverse=reverse)
        self.endResetModel()

    def incident_no(self, index: QModelIndex) -> str:
        """取某一行的事件编号。"""

        if not index.isValid() or index.row() >= len(self._rows):
            return ""
        return self._rows[index.row()].incident_no

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = _DISPLAY_ROLE):
        if role != _DISPLAY_ROLE:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section] if 0 <= section < len(self.HEADERS) else None
        return str(section + 1)

    def data(self, index: QModelIndex, role: int = _DISPLAY_ROLE):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        column = index.column()

        if role == _DISPLAY_ROLE:
            if column == 0:
                return row.incident_no
            if column == 1:
                return row.dept_code
            if column == 2:
                return row.reported_at
            if column == self.SUMMARY_COLUMN:
                return row.summary
            return None

        if role == _ALIGNMENT_ROLE:
            if column in self.NUMERIC_COLUMNS:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == _TOOLTIP_ROLE:
            if column == self.SUMMARY_COLUMN:
                anchor = ""
                if row.source_file:
                    anchor = f"\n来源：{row.source_file} 第 {row.source_line} 行"
                return f"{row.summary}{anchor}"
            if column == 0:
                return f"{row.incident_no}（{row.dept_code} · {row.reported_at}）"
            return None

        if role == self.ID_ROLE:
            return row.incident_no

        return None
