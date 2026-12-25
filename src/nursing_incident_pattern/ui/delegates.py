"""表格委托：数值列用等宽数字。

事件数、科室数、上报日期这些列如果用比例数字，表格里上下扫的时候数字
宽度会跳，读起来费劲。基线要求「数字用 tabular-nums 等宽对齐」，Web 端
是 `font-variant-numeric`，Qt 侧等价实现是打开字体的 `tnum` 特性
（见 `theme.numeric_font`）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyledItemDelegate

from . import theme


class NumericFontDelegate(QStyledItemDelegate):
    """指定列使用等宽数字，并统一右对齐。"""

    def __init__(self, numeric_columns, parent=None) -> None:
        super().__init__(parent)
        self._numeric_columns = set(numeric_columns)

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if index.column() in self._numeric_columns:
            option.font = theme.numeric_font(option.font)
            # 注意：这里必须给枚举实例，不能给 int()——PySide6 6.11 的
            # `displayAlignment` 属主收到裸 int 时会做一次无检查转换，
            # 在绘制阶段直接段错误（枚举实例则正常）。
            option.displayAlignment = (
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            option.textElideMode = Qt.TextElideMode.ElideRight
