"""桌面主窗口：两栏灰度骨架。

```
┌────────────────────────────────────────────────────────────────────┐
│ 护理不良事件模式分析   [建立本季度索引] [生成模式说明] [整批提问]      │  ← 一个主角
├────────────────────────────────────────────────────────────────────┤
│ 提示条（模型不可达 / 覆盖不全 / 写回待处理）                          │
├──────────────────────┬─────────────────────────────────────────────┤
│ 模式族清单            │ 共同因素句                                    │
│ 族名│事件数│科室│状态 │ 事件明细（事件编号│科室│上报日期│原文摘要）      │
│                      │ 制度依据（R1 · 身份识别与查对制度 · 原文摘录）   │
├──────────────────────┴─────────────────────────────────────────────┤
│ 批次 2026Q1 · 收事件 320 · 待复核 6 · 模型 可达                      │
└────────────────────────────────────────────────────────────────────┘
```

**本任务只搭骨架**：模型接口、状态切换、七态、主题与图标都到位，
业务逻辑（真实批次、复核动作、写回）留给后面的任务接。骨架阶段的样例数据
是**灰度占位**，不冒充真实批次。

三条硬纪律在代码层面落死：

* 一屏一个主角——只有「建立本季度索引」是 primary，其余是次级动作；
* 七态齐备——默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错，
  空态与错态都给出下一步动作；
* 令牌与图标——色值、字号、间距一律走 `design-system/tokens.json`，
  图标一律走 `ui/assets/icons/` 里的 SVG，代码里没有 emoji、没有裸色值。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme
from .batch_view import (
    PatternGroup,
    batches_summary,
    factor_sentence_for,
    group_events_by_rule,
    rule_text_for,
    to_event_rows,
    to_pattern_rows,
)
from .delegates import NumericFontDelegate
from .event_table_model import EventRow, EventTableModel
from .pattern_list_model import PatternListModel, PatternRow
from .status_views import BannerBar, empty_panel, error_panel, loading_panel

#: 主屏状态。
STATE_READY = "ready"
STATE_LOADING = "loading"
STATE_EMPTY = "empty"
STATE_ERROR = "error"


class MainWindow(QMainWindow):
    """护理不良事件模式分析主窗口。"""

    def __init__(self, parent=None, tokens: dict | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens if tokens is not None else theme.cached_tokens()
        self._colors = {
            role: theme.color(role, tokens=self._tokens)
            for role in (
                "primary",
                "danger",
                "warning",
                "success",
                "text_secondary",
                "text_placeholder",
            )
        }

        self.pattern_model = PatternListModel(colors=self._colors, parent=self)
        self.event_model = EventTableModel(parent=self)
        #: 已装载批次的模式族分组（pattern_id → PatternGroup），点行联动详情用。
        self._groups: dict[str, PatternGroup] = {}

        self.setWindowTitle("护理不良事件模式分析")
        self.resize(1440, 900)
        self.setMinimumSize(1024, 680)

        self._build_ui()
        # 点行 → 详情联动（真实批次装载后生效；骨架样例路径 _groups 为空，不受影响）
        self.pattern_table.selectionModel().currentRowChanged.connect(self._on_pattern_selected)
        self.set_state(STATE_EMPTY)

    # ── 搭界面 ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("rootPane")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(
            self._space(5), self._space(5), self._space(5), self._space(4)
        )
        outer.setSpacing(self._space(4))

        outer.addWidget(self._build_header())
        self._banner_host = QWidget()
        self._banner_layout = QVBoxLayout(self._banner_host)
        self._banner_layout.setContentsMargins(0, 0, 0, 0)
        self._banner_layout.setSpacing(0)
        outer.addWidget(self._banner_host)

        outer.addWidget(self._build_body(), 1)
        self.setCentralWidget(root)
        self._build_status_bar()

    def _build_header(self) -> QWidget:
        """顶栏：标题 + 三个一等动作（源产品的 index / 社区报告 / 整批查询）。"""

        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(self._space(3))

        titles = QVBoxLayout()
        titles.setSpacing(self._space(1))
        title = QLabel("护理不良事件模式分析")
        title.setProperty("role", "pageTitle")
        titles.addWidget(title)
        subtitle = QLabel("把本季度各科室上报的不良事件归并成带制度条款依据的模式族")
        subtitle.setProperty("role", "subtitle")
        titles.addWidget(subtitle)
        layout.addLayout(titles)
        layout.addStretch(1)

        self.index_button = self._make_button("建立本季度索引", "folder-input", primary=True)
        self.summary_button = self._make_button("生成模式说明", "file-search")
        self.query_button = self._make_button("整批提问", "search")
        self.export_button = self._make_button("导出分析表", "file-down", ghost=True)
        for button in (
            self.index_button,
            self.summary_button,
            self.query_button,
            self.export_button,
        ):
            layout.addWidget(button)
        return header

    def _build_body(self) -> QWidget:
        """主体：左模式族清单 + 右详情与依据。"""

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(self._space(1))

        splitter.addWidget(self._build_pattern_card())
        splitter.addWidget(self._build_detail_card())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([460, 940])
        return splitter

    def _build_pattern_card(self) -> QWidget:
        """左栏：模式族清单。"""

        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(
            self._space(4), self._space(4), self._space(4), self._space(4)
        )
        layout.setSpacing(self._space(3))

        heading = QLabel("模式族清单")
        heading.setProperty("role", "sectionTitle")
        layout.addWidget(heading)

        self.pattern_table = QTableView()
        self.pattern_table.setObjectName("patternList")
        self.pattern_table.setModel(self.pattern_model)
        self.pattern_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.pattern_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.pattern_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pattern_table.setAlternatingRowColors(True)
        self.pattern_table.setShowGrid(False)
        self.pattern_table.setWordWrap(False)
        self.pattern_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.pattern_table.setSortingEnabled(True)
        # 清掉默认排序指示器（QHeaderView 默认 col0+降序，模型重置时会被视图
        # 自动排序、装载顺序不可预测）：默认按模型自然序，点表头才排序。
        self.pattern_table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.pattern_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.pattern_table.setItemDelegate(
            NumericFontDelegate(self.pattern_model.NUMERIC_COLUMNS, self.pattern_table)
        )
        header = self.pattern_table.horizontalHeader()
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        # 族名用 Stretch（吃掉剩余宽度），其余三列给定宽：
        # 全部设 ResizeToContents 时，Stretch 列会被挤到最小宽度，族名几乎看不见。
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(self._space(8))
        for column, width in ((1, 64), (2, 88), (3, 104)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(column, width)
        self.pattern_table.verticalHeader().setVisible(False)
        self.pattern_table.verticalHeader().setDefaultSectionSize(
            int(theme.token("control.table_row", self._tokens))
        )
        layout.addWidget(self.pattern_table, 1)

        self.pattern_caption = QLabel("尚未建立索引")
        self.pattern_caption.setProperty("role", "caption")
        self.pattern_caption.setWordWrap(True)
        layout.addWidget(self.pattern_caption)
        return card

    def _build_detail_card(self) -> QWidget:
        """右栏：模式族详情（共同因素句 / 事件明细 / 制度依据）。"""

        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(
            self._space(4), self._space(4), self._space(4), self._space(4)
        )
        layout.setSpacing(self._space(3))

        self.detail_stack = QStackedWidget()

        # 就绪页
        ready_page = QWidget()
        ready_layout = QVBoxLayout(ready_page)
        ready_layout.setContentsMargins(0, 0, 0, 0)
        ready_layout.setSpacing(self._space(3))

        factor_heading = QLabel("共同因素句")
        factor_heading.setProperty("role", "sectionTitle")
        ready_layout.addWidget(factor_heading)

        self.factor_sentence = QLabel("—")
        self.factor_sentence.setWordWrap(True)
        self.factor_sentence.setProperty("role", "muted")
        ready_layout.addWidget(self.factor_sentence)

        event_heading = QLabel("事件明细（点行可回跳原文）")
        event_heading.setProperty("role", "sectionTitle")
        ready_layout.addWidget(event_heading)

        self.event_table = QTableView()
        self.event_table.setObjectName("eventDetail")
        self.event_table.setModel(self.event_model)
        self.event_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.event_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.event_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.event_table.setAlternatingRowColors(True)
        self.event_table.setShowGrid(False)
        self.event_table.setWordWrap(False)
        self.event_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.event_table.setSortingEnabled(True)
        # 同左栏：默认无排序指示器，装载顺序=模型自然序，点表头才排序。
        self.event_table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.event_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.event_table.setItemDelegate(
            NumericFontDelegate(self.event_model.NUMERIC_COLUMNS, self.event_table)
        )
        event_header = self.event_table.horizontalHeader()
        event_header.setHighlightSections(False)
        event_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        event_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        event_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        event_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.verticalHeader().setDefaultSectionSize(
            int(theme.token("control.table_row", self._tokens))
        )
        ready_layout.addWidget(self.event_table, 1)

        rule_heading = QLabel("制度依据")
        rule_heading.setProperty("role", "sectionTitle")
        ready_layout.addWidget(rule_heading)

        self.rule_banner = BannerBar(
            "neutral",
            "选一个模式族，这里显示它依据的制度条款与原文摘录。",
            icon_name="book-open",
            tokens=self._tokens,
        )
        ready_layout.addWidget(self.rule_banner)

        self.detail_stack.addWidget(ready_page)
        self.empty_panel = empty_panel(tokens=self._tokens)
        self.error_panel = error_panel(tokens=self._tokens)
        self.loading_panel = loading_panel(tokens=self._tokens)
        self.detail_stack.addWidget(self.empty_panel)
        self.detail_stack.addWidget(self.error_panel)
        self.detail_stack.addWidget(self.loading_panel)
        layout.addWidget(self.detail_stack, 1)
        return card

    def _build_status_bar(self) -> None:
        """状态栏：批次、收事件数、待复核、模型状态。"""

        bar = QStatusBar()
        self.setStatusBar(bar)
        self.batch_label = QLabel("批次 —")
        self.events_label = QLabel("收事件 0")
        self.pending_label = QLabel("待复核 0")
        self.model_label = QLabel("模型 —")
        for index, label in enumerate(
            (self.batch_label, self.events_label, self.pending_label)
        ):
            label.setProperty("role", "muted")
            bar.addWidget(label)
            if index < 2:
                bar.addWidget(self._separator())
        self.model_label.setProperty("role", "muted")
        bar.addPermanentWidget(self.model_label)

    def _separator(self) -> QLabel:
        separator = QLabel("·")
        separator.setProperty("role", "caption")
        return separator

    def _make_button(
        self, text: str, icon_name: str, primary: bool = False, ghost: bool = False
    ) -> QPushButton:
        """造一个带 SVG 图标的按钮。"""

        button = QPushButton(text)
        button.setIcon(icons.icon(icon_name, tokens=self._tokens))
        button.setIconSize(self._icon_size())
        if primary:
            button.setProperty("variant", "primary")
        elif ghost:
            button.setProperty("variant", "ghost")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return button

    def _icon_size(self) -> QSize:
        size = int(theme.token("icon.size.md", self._tokens))
        return QSize(size, size)

    # ── 状态切换 ────────────────────────────────────────────────

    def set_state(self, state: str, reason: str = "", hint: str = "") -> None:
        """切主屏状态：`ready` / `loading` / `empty` / `error`。"""

        if state == STATE_READY:
            self.detail_stack.setCurrentIndex(0)
            self.index_button.setProperty("state", "")
            self.summary_button.setEnabled(True)
            self.query_button.setEnabled(True)
        elif state == STATE_LOADING:
            self.detail_stack.setCurrentIndex(3)
            self.index_button.setProperty("state", "loading")
            self.index_button.setEnabled(False)
            self.summary_button.setEnabled(False)
            self.query_button.setEnabled(False)
        elif state == STATE_EMPTY:
            self.detail_stack.setCurrentIndex(1)
            self.index_button.setProperty("state", "")
            self.index_button.setEnabled(True)
            self.summary_button.setEnabled(False)
            self.query_button.setEnabled(False)
        elif state == STATE_ERROR:
            self.detail_stack.setCurrentIndex(2)
            self.index_button.setProperty("state", "")
            self.index_button.setEnabled(True)
            self.summary_button.setEnabled(False)
            self.query_button.setEnabled(False)

        if state == STATE_ERROR:
            if reason:
                self.error_panel.set_reason(reason)
            if hint:
                self.error_panel.set_hint(hint)
        self._repolish(self.index_button)

    def set_banner(self, level: str, text: str) -> None:
        """顶部提示条（告警或说明）。"""

        self.clear_banner()
        bar = BannerBar(level, text, tokens=self._tokens)
        self._banner_layout.addWidget(bar)
        self._banner_host.setVisible(True)

    def clear_banner(self) -> None:
        """撤掉提示条。"""

        while self._banner_layout.count():
            item = self._banner_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._banner_host.setVisible(False)

    # ── 数据接入（真实批次由后续任务接） ─────────────────────────

    def load_batch(
        self,
        batch_ref: str,
        events: list,
        hits: list,
        model_status: str = "未接入",
    ) -> dict[str, int]:
        """装载真实批次：分组 → 清单 + 详情 + 状态栏 + 就绪态。

        `events` / `hits` 是流水线产物（`IncidentEvent` / `RuleHit` 列表）。
        返回批次汇总计数（收事件数 / 模式族数 / 待复核族数 / 拒判待确认数），
        供运行摘要与测试断言。空批次走空态（给出下一步动作），不报错。
        """

        groups = group_events_by_rule(events, hits)
        self._groups = {group.pattern_id: group for group in groups}
        self.set_patterns(to_pattern_rows(groups))
        summary = batches_summary(groups)
        self.set_summary(
            batch_ref=batch_ref,
            event_count=summary["event_count"],
            pending_count=summary["pending_groups"],
            model_status=model_status,
        )
        if groups:
            self.set_state(STATE_READY)
            self.pattern_table.selectRow(0)  # 触发点行联动，填首族详情
        else:
            self.set_state(STATE_EMPTY)
        return summary

    def _on_pattern_selected(self, current, previous=None) -> None:
        """左栏点行 → 右栏详情（共同因素句 / 事件明细 / 制度依据）。"""

        pattern_id = self.pattern_model.pattern_id(current) if current.isValid() else ""
        group = self._groups.get(pattern_id)
        if group is None:
            return  # 骨架样例路径（无真实分组）：不覆盖手动 set_detail 的内容
        self.set_detail(
            factor_sentence_for(group),
            rule_text_for(group),
            to_event_rows(group),
        )

    def set_patterns(self, rows: list[PatternRow]) -> None:
        """填模式族清单。"""

        self.pattern_model.set_patterns(rows)
        total_events = sum(row.event_count for row in rows)
        self.pattern_caption.setText(
            f"本批次 {len(rows)} 个模式族 · 覆盖 {total_events} 条事件"
            if rows
            else "本批次还没有模式族"
        )
        if rows:
            self.pattern_table.selectRow(0)

    def set_detail(
        self,
        factor_sentence: str,
        rule_text: str,
        events: list[EventRow],
    ) -> None:
        """填右栏详情：共同因素句 / 事件明细 / 制度依据。"""

        self.factor_sentence.setText(factor_sentence)
        self.event_model.set_events(events)
        self.rule_banner.set_text(rule_text)

    def set_summary(
        self,
        batch_ref: str = "—",
        event_count: int = 0,
        pending_count: int = 0,
        model_status: str = "—",
    ) -> None:
        """状态栏四段计数。"""

        self.batch_label.setText(f"批次 {batch_ref}")
        self.events_label.setText(f"收事件 {event_count}")
        self.pending_label.setText(f"待复核 {pending_count}")
        self.model_label.setText(f"模型 {model_status}")

    # ── 便利方法 ────────────────────────────────────────────────

    def selected_pattern_id(self) -> str:
        """当前选中的模式族 ID。"""

        indexes = self.pattern_table.selectionModel().selectedRows()
        if not indexes:
            return ""
        return self.pattern_model.pattern_id(indexes[0])

    def _space(self, key: str) -> int:
        return int(theme.token(f"space.{key}", self._tokens))

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        """改完动态属性要重新抛光，QSS 才会重画。"""

        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
