"""让 `pytest` 在未安装包的情况下也能直接跑（源码布局 `src/`）。

同时把 Qt 的平台插件固定到 `offscreen`：界面测试要能在没有显示器的机器上
离屏渲染截图，不能因为「本机没有 X11」就跳过界面验收。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
