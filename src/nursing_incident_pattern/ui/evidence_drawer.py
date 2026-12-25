"""原文抽屉：点事件行带行号锚点跳回事件原文（M10 · Task 45）。

点模式族详情里的任一事件行，右侧抽屉展开该事件的原文片段，带**行号锚点**
（对应投递文件里的行号与列名：`source_file:source_line（列名）`），可回跳
簇内其它证据、上一条/下一条切换。**原文片段只显示脱敏后文本**，被脱敏
扫描拒收的事件（`ingest_status=rejected`）**不进入抽屉**（拒收条目计数进
批次元数据与不可解析清单，不在抽屉展示明文 PII）。

证据行记录（Task 29 local_query 同源字段）：事件编号 + 原文行号 + 原文句
+ 来源文件与批次 + 列名。`EvidenceDrawerModel` 是抽屉的数据模型（过滤拒收、
定位、切换），`EvidenceDrawer`（QWidget）是右侧抽屉界面（原文片段 + 行号
锚点 + 上一条/下一条 + 位置计数）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

#: 默认列名（行号锚点对应投递文件的「事件经过」列）。
DEFAULT_COLUMN = "事件经过"


@dataclass(frozen=True)
class EvidenceEntry:
    """抽屉里的一条证据（事件行）：事件编号 + 原文行号 + 原文句 + 来源。"""

    incident_no: str
    source_line: int
    evidence_sentence: str  # 原文句（脱敏后文本，逐字不改写）
    source_file: str  # 来源文件
    batch_ref: str  # 批次
    dept_code: str = ""
    column: str = DEFAULT_COLUMN  # 列名（行号锚点用）
    rejected: bool = False  # 被脱敏扫描拒收 → 不进入抽屉

    @property
    def anchor(self) -> str:
        """行号锚点文本：`source_file:source_line（column）`。"""

        return f"{self.source_file}:{self.source_line}（{self.column}）"


class EvidenceDrawerModel:
    """抽屉证据列表模型：过滤拒收事件 + 点击定位 + 上一条/下一条切换。

    拒收事件（`rejected=True`，即 `ingest_status=rejected`）**不进入抽屉**
    列表——被脱敏扫描拒收的整条不出现在证据里（不展示明文 PII）。
    """

    def __init__(self, entries: Sequence[EvidenceEntry]) -> None:
        self._all: tuple[EvidenceEntry, ...] = tuple(entries)
        # 过滤拒收事件：ingest_status=rejected 的行不进抽屉
        self._entries: tuple[EvidenceEntry, ...] = tuple(e for e in entries if not e.rejected)
        self._current: int = -1

    @property
    def entries(self) -> tuple[EvidenceEntry, ...]:
        """抽屉可见证据（已过滤拒收）。"""

        return self._entries

    @property
    def rejected_count(self) -> int:
        """被拒收（不进抽屉）的事件数。"""

        return len(self._all) - len(self._entries)

    def count(self) -> int:
        return len(self._entries)

    def current_index(self) -> int:
        return self._current

    def current(self) -> EvidenceEntry | None:
        if 0 <= self._current < len(self._entries):
            return self._entries[self._current]
        return None

    def select(self, incident_no: str) -> bool:
        """点事件行定位到该证据（按事件编号）。拒收事件定位不到（不进列表）。"""

        for index, entry in enumerate(self._entries):
            if entry.incident_no == incident_no:
                self._current = index
                return True
        return False

    def select_index(self, index: int) -> bool:
        """按列表下标定位（越界返回 False）。"""

        if 0 <= index < len(self._entries):
            self._current = index
            return True
        return False

    def next(self) -> EvidenceEntry | None:
        """下一条（循环切换）。"""

        if not self._entries:
            return None
        self._current = (self._current + 1) % len(self._entries)
        return self.current()

    def prev(self) -> EvidenceEntry | None:
        """上一条（循环切换）。"""

        if not self._entries:
            return None
        self._current = (self._current - 1) % len(self._entries)
        return self.current()

    def anchor_text(self, entry: EvidenceEntry | None = None) -> str:
        """行号锚点文本（默认当前证据）。"""

        target = entry if entry is not None else self.current()
        return target.anchor if target else ""


class EvidenceDrawer(QWidget):
    """右侧原文抽屉：原文片段 + 行号锚点 + 上一条/下一条切换 + 位置计数。"""

    #: 切换信号（供窗口顶栏/详情联动订阅）。
    switched = Signal(object)  # EvidenceEntry | None

    def __init__(self, model: EvidenceDrawerModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = model
        self.setObjectName("EvidenceDrawer")
        self.setWindowTitle("原文抽屉")

        # 行号锚点（source_file:source_line（列名），可点回原文）
        self._anchor_label = QLabel("")
        self._anchor_label.setObjectName("drawerAnchor")
        self._anchor_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        # 原文片段（只显示脱敏后文本，逐字不改写）
        self._text_view = QTextEdit()
        self._text_view.setObjectName("drawerText")
        self._text_view.setReadOnly(True)

        # 上一条 / 下一条 / 位置计数
        self._prev_button = QPushButton("上一条")
        self._prev_button.setObjectName("drawerPrev")
        self._next_button = QPushButton("下一条")
        self._next_button.setObjectName("drawerNext")
        self._position_label = QLabel("")
        self._position_label.setObjectName("drawerPosition")

        nav = QHBoxLayout()
        nav.addWidget(self._prev_button)
        nav.addWidget(self._next_button)
        nav.addStretch(1)
        nav.addWidget(self._position_label)

        layout = QVBoxLayout(self)
        layout.addWidget(self._anchor_label)
        layout.addWidget(self._text_view, stretch=1)
        layout.addLayout(nav)

        self._prev_button.clicked.connect(self._on_prev)
        self._next_button.clicked.connect(self._on_next)
        self.refresh()

    # -- 渲染 ----------------------------------------------------------------

    def refresh(self) -> None:
        """渲染当前证据（原文片段 + 行号锚点 + 位置）。"""

        entry = self._model.current()
        if entry is None:
            self._anchor_label.setText("（未选择事件行）")
            self._text_view.setPlainText("")
            self._position_label.setText(f"0/{self._model.count()}")
            self._prev_button.setEnabled(False)
            self._next_button.setEnabled(False)
            return
        self._anchor_label.setText(f"行号锚点：{entry.anchor}")
        # 原文片段只显示脱敏后文本
        self._text_view.setPlainText(entry.evidence_sentence)
        self._position_label.setText(
            f"{self._model.current_index() + 1}/{self._model.count()}"
        )
        self._prev_button.setEnabled(self._model.count() > 1)
        self._next_button.setEnabled(self._model.count() > 1)
        self.switched.emit(entry)

    def anchor_text(self) -> str:
        return self._anchor_label.text()

    def displayed_text(self) -> str:
        return self._text_view.toPlainText()

    def position_text(self) -> str:
        return self._position_label.text()

    # -- 切换 ----------------------------------------------------------------

    def _on_next(self) -> None:
        self._model.next()
        self.refresh()

    def _on_prev(self) -> None:
        self._model.prev()
        self.refresh()

    def select_incident(self, incident_no: str) -> bool:
        """点事件行跳回该事件原文（定位 + 渲染）。"""

        ok = self._model.select(incident_no)
        if ok:
            self.refresh()
        return ok


def entries_from_extractions(
    extractions: Sequence, rejected_incident_nos: frozenset[str] | set[str] = frozenset()
) -> list[EvidenceEntry]:
    """从 EventExtraction 构建抽屉证据条目（因素带证据句）。

    `rejected_incident_nos` 是被脱敏扫描拒收的事件号（ingest_status=
    rejected）——这些事件条目标 `rejected=True`，**不进入抽屉**（模型过滤）。
    """

    entries: list[EvidenceEntry] = []
    rejected_set = set(rejected_incident_nos)
    for extraction in extractions:
        rejected = extraction.incident_no in rejected_set
        for factor in extraction.factors:
            entries.append(
                EvidenceEntry(
                    incident_no=extraction.incident_no,
                    source_line=extraction.source_line,
                    evidence_sentence=factor.evidence_sentence,
                    source_file=extraction.source_file,
                    batch_ref=extraction.batch_ref,
                    column=DEFAULT_COLUMN,
                    rejected=rejected,
                )
            )
    return entries
