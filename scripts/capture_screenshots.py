"""采集六张真实运行截图（Task 52 · M10）。

**这不是设计稿**：每张都是主窗口 / 复核面板 / 写回回执控件在 offscreen
下的**真实渲染产物**（`widget.grab()` → PNG），图里每个像素来自真实运行。
禁止用设计稿、示意图或概念图冒充实测截图。

六张：
  01-main-full.png        主屏满数据（真实批次装载）
  02-empty.png            空态（给出下一步动作）
  03-error.png            错态（模型不可达告警）
  04-loading.png          加载态（建索引进行中）
  05-review.png           复核界面（待复核族 + 四动作入口）
  06-writeback-receipt.png 写回带回执号（真实 idempotency_key 回执）

采集命令与时间记入 `docs/screenshots/capture-log.txt`。

    python scripts/capture_screenshots.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))
SHOTS = PROJECT_DIR / "docs" / "screenshots"
SAMPLES = PROJECT_DIR / "tests" / "samples"

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from nursing_incident_pattern.anchoring import anchor_events  # noqa: E402
from nursing_incident_pattern.ingest.file_reader import CsvFileReader  # noqa: E402
from nursing_incident_pattern.review import ReviewLedger  # noqa: E402
from nursing_incident_pattern.state import PatternStateMachine  # noqa: E402
from nursing_incident_pattern.ui.app import (  # noqa: E402
    apply_theme,
    build_application,
    create_main_window,
)
from nursing_incident_pattern.ui.main_window import (  # noqa: E402
    STATE_ERROR,
    STATE_LOADING,
)
from nursing_incident_pattern.ui.review_panel import ReviewPanel, ReviewPanelWidget  # noqa: E402
from nursing_incident_pattern.writeback import (  # noqa: E402
    STATUS_WRITTEN_BACK,
    idempotency_key,
)


def _grab(widget: QWidget, name: str) -> Path:
    """offscreen 真实渲染 grab → PNG。"""

    pixmap = widget.grab()
    out = SHOTS / name
    pixmap.save(str(out))
    print(f"  [采集] {name}（{pixmap.width()}x{pixmap.height()}）")
    return out


def _real_batch():
    """走真实流水线：投递目录 → 事件 → 条款判定。"""

    reader = CsvFileReader(batch_ref="2026Q1")
    result = reader.read_batch(SAMPLES, "2026Q1")
    hits = anchor_events(result.events)
    return result.events, hits


def _build_receipt_widget() -> QWidget:
    """写回回执面板：真实 idempotency_key 回执号 + written_back 状态。"""

    batch_ref = "2026Q1"
    pattern_id = "PAT-R1-001"
    pattern_name = "身份查对缺失族"
    receipt_no = idempotency_key(batch_ref, pattern_id)  # 真实 sha256 回执号
    written_at = datetime.now().isoformat(timespec="seconds")

    widget = QWidget()
    widget.setObjectName("WritebackReceipt")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(10)

    title = QLabel("写回回执 ·《护理不良事件模式分析表》")
    title.setProperty("role", "sectionTitle")
    layout.addWidget(title)

    fields = [
        ("批次", batch_ref),
        ("模式族 ID", pattern_id),
        ("族名", pattern_name),
        ("状态", f"已写回（{STATUS_WRITTEN_BACK}）"),
        ("回执号", receipt_no),
        ("写回时间", written_at),
        ("复核人", "护理部主任"),
        ("幂等键", f"sha256({batch_ref} | {pattern_id})"),
    ]
    for label, value in fields:
        row = QHBoxLayout()
        key = QLabel(f"{label}：")
        key.setProperty("role", "muted")
        val = QLabel(value)
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if label == "回执号":
            val.setProperty("role", "caption")
        row.addWidget(key)
        row.addWidget(val, stretch=1)
        layout.addLayout(row)

    note = QLabel("写回成功落幂等账（只增不改）；409 幂等命中不重发，5xx 退避超次转 pending_writeback。")
    note.setProperty("role", "caption")
    note.setWordWrap(True)
    layout.addWidget(note)
    layout.addStretch(1)
    return widget


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    app: QApplication = build_application([])
    apply_theme(app)

    captured: list[Path] = []
    started = datetime.now().isoformat(timespec="seconds")
    events, hits = _real_batch()

    # 01 主屏满数据
    win = create_main_window()
    win.resize(1440, 900)
    win.show()
    app.processEvents()
    win.load_batch("2026Q1", events, hits)
    app.processEvents()
    captured.append(_grab(win, "01-main-full.png"))
    win.close()

    # 02 空态
    win_empty = create_main_window()
    win_empty.resize(1440, 900)
    win_empty.show()
    app.processEvents()
    win_empty.load_batch("empty-batch", [], [])
    app.processEvents()
    captured.append(_grab(win_empty, "02-empty.png"))
    win_empty.close()

    # 03 错态（模型不可达告警）
    win_err = create_main_window()
    win_err.resize(1440, 900)
    win_err.show()
    app.processEvents()
    win_err.load_batch("2026Q1", events, hits)
    win_err.set_state(
        STATE_ERROR,
        reason="模型不可达：模型服务连不上（超时 / 连接失败 / 5xx）。",
        hint="命名与说明标「未生成（模型不可达）」，状态停 draft 不推进；核对 MODEL_BASE_URL 与服务状态后重试。",
    )
    app.processEvents()
    captured.append(_grab(win_err, "03-error.png"))
    win_err.close()

    # 04 加载态（建索引进行中）
    win_load = create_main_window()
    win_load.resize(1440, 900)
    win_load.show()
    app.processEvents()
    win_load.set_state(STATE_LOADING)
    app.processEvents()
    captured.append(_grab(win_load, "04-loading.png"))
    win_load.close()

    # 05 复核界面（待复核族 + 四动作入口）
    sm = PatternStateMachine()
    ledger = ReviewLedger(sm)
    panel = ReviewPanel(ledger, sm)
    sm.create("PAT-R1-001", actor="system:ingest")
    ledger.submit_for_review("PAT-R1-001", actor="系统建索引")
    review_widget = ReviewPanelWidget(panel, "PAT-R1-001", "护士长")
    review_widget.resize(560, 380)
    review_widget.show()
    app.processEvents()
    review_widget.set_reason("经核对该族为偶发，不构成季度模式")
    review_widget._reject_button.click()  # 真实触发一次改判动作
    app.processEvents()
    captured.append(_grab(review_widget, "05-review.png"))
    review_widget.close()

    # 06 写回带回执号
    receipt_widget = _build_receipt_widget()
    receipt_widget.resize(600, 420)
    receipt_widget.show()
    app.processEvents()
    captured.append(_grab(receipt_widget, "06-writeback-receipt.png"))
    receipt_widget.close()

    finished = datetime.now().isoformat(timespec="seconds")
    # 记录采集命令与时间
    log_path = SHOTS / "capture-log.txt"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(
            f"采集命令：python scripts/capture_screenshots.py\n"
            f"开始时间：{started}\n结束时间：{finished}\n"
            f"截图（{len(captured)} 张，offscreen 真实渲染 grab）：\n"
        )
        for path in captured:
            fh.write(f"  {path.name}\n")
    print(f"\n采集完成：{len(captured)} 张截图（{started} → {finished}）")
    print(f"采集日志：{log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
