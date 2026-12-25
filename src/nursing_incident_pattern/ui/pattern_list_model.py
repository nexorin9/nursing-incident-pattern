"""模式族列表模型（左栏「模式族清单」）。

**这一层只管呈现规则**：族名 / 事件数 / 涉及科室数 / 状态四列，数值右对齐
并用等宽数字，状态同时给图标与文字（不靠颜色单独表意——红绿在医疗语境里
是危险与安全，不能拿来当装饰），长文本截断并给 tooltip。

**数据来源留给下一阶段**：第 13 条把真实批次结果接进来，模型接口不变
（`set_patterns()` 收 `PatternRow` 列表）。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from . import icons

#: 角色常量在模块级取一次。
#:
#: 虚拟方法（`data` / `rowCount`）里做枚举查表，一旦查错名字，shiboken 会在
#: 拼异常信息时反过来回调模型，形成无限递归直到段错误——所以这里全部预先
#: 取成整数，方法体内不再做属性查找。
_DISPLAY_ROLE = int(Qt.ItemDataRole.DisplayRole)
_ALIGNMENT_ROLE = int(Qt.ItemDataRole.TextAlignmentRole)
_DECORATION_ROLE = int(Qt.ItemDataRole.DecorationRole)
_FOREGROUND_ROLE = int(Qt.ItemDataRole.ForegroundRole)
_TOOLTIP_ROLE = int(Qt.ItemDataRole.ToolTipRole)

#: 列顺序（与界面上的表头一一对应）。
COLUMNS = ("族名", "事件数", "涉及科室数", "状态")

#: 状态 → 中文标签。状态取值与第 12 条的状态机一致。
STATUS_LABELS = {
    "draft": "草稿",
    "pending_review": "待复核",
    "confirmed": "已确认",
    "archived": "已归档",
    "rejected": "不成立",
    "pending_info": "待补录",
}

#: 状态 → 图标名（图标随包分发，见 `ui/assets/icons/`）。
STATUS_ICONS = {
    "draft": "clipboard-list",
    "pending_review": "circle-help",
    "confirmed": "circle-check",
    "archived": "history",
    "rejected": "circle-alert",
    "pending_info": "clock",
}

#: 状态 → 语义色角色（色值走令牌，代码里只写角色名）。
STATUS_COLOR_ROLES = {
    "draft": "text_secondary",
    "pending_review": "warning",
    "confirmed": "success",
    "archived": "text_secondary",
    "rejected": "danger",
    "pending_info": "warning",
}


@dataclass(frozen=True)
class PatternRow:
    """模式族列表的一行。"""

    pattern_id: str
    pattern_name: str
    event_count: int
    dept_count: int
    status: str = "draft"


class PatternListModel(QAbstractTableModel):
    """模式族清单模型。"""

    HEADERS = COLUMNS
    #: 需要右对齐 + 等宽数字的列。
    NUMERIC_COLUMNS = frozenset({1, 2})
    #: 状态列的下标。
    STATUS_COLUMN = 3
    #: 自定义角色：取回模式族 ID。
    ID_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, colors: dict[str, str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[PatternRow] = []
        self._colors = dict(colors or {})
        self._sort_column = -1
        self._sort_order = Qt.SortOrder.AscendingOrder

    # ── 数据写入 ────────────────────────────────────────────────

    def set_patterns(self, rows: list[PatternRow]) -> None:
        """整批替换模式族（真实数据接入后由第 13 条调用）。"""

        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()
        if self._sort_column >= 0:
            self._apply_sort()

    def rows(self) -> list[PatternRow]:
        """当前行（测试与后续功能任务用）。"""

        return list(self._rows)

    def pattern_id(self, index: QModelIndex) -> str:
        """取某一行的模式族 ID。"""

        if not index.isValid() or index.row() >= len(self._rows):
            return ""
        return self._rows[index.row()].pattern_id

    # ── 表格模型接口 ────────────────────────────────────────────

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = _DISPLAY_ROLE):
        if role != _DISPLAY_ROLE:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section] if 0 <= section < len(COLUMNS) else None
        return str(section + 1)

    def data(self, index: QModelIndex, role: int = _DISPLAY_ROLE):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        column = index.column()

        if role == _DISPLAY_ROLE:
            if column == 0:
                return row.pattern_name
            if column == 1:
                return row.event_count
            if column == 2:
                return row.dept_count
            if column == self.STATUS_COLUMN:
                return STATUS_LABELS.get(row.status, row.status)
            return None

        if role == _ALIGNMENT_ROLE:
            if column in self.NUMERIC_COLUMNS:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == _DECORATION_ROLE:
            if column == self.STATUS_COLUMN:
                name = STATUS_ICONS.get(row.status, "clipboard-list")
                color = self._colors.get(STATUS_COLOR_ROLES.get(row.status, "text_secondary"))
                return icons.icon_pixmap(name, color=color)
            return None

        if role == _FOREGROUND_ROLE:
            if column == self.STATUS_COLUMN:
                color = self._colors.get(STATUS_COLOR_ROLES.get(row.status, "text_secondary"))
                if color:
                    from PySide6.QtGui import QColor

                    return QColor(color)
            return None

        if role == _TOOLTIP_ROLE:
            if column == 0:
                return f"{row.pattern_name}\n事件数 {row.event_count} · 涉及科室 {row.dept_count} 个"
            if column == self.STATUS_COLUMN:
                return f"状态：{STATUS_LABELS.get(row.status, row.status)}"
            return None

        if role == self.ID_ROLE:
            return row.pattern_id

        return None

    # ── 排序 ────────────────────────────────────────────────────

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        """按列排序：数值列按数值比，文本列按中文顺序比。"""

        self._sort_column = column
        self._sort_order = order
        self._apply_sort()

    def _apply_sort(self) -> None:
        if self._sort_column < 0:
            return
        column = self._sort_column
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder

        def key(row: PatternRow):
            if column == 1:
                return row.event_count
            if column == 2:
                return row.dept_count
            if column == self.STATUS_COLUMN:
                return STATUS_LABELS.get(row.status, row.status)
            return row.pattern_name

        self.beginResetModel()
        self._rows.sort(key=key, reverse=reverse)
        self.endResetModel()
