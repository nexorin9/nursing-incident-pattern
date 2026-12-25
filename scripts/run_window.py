"""PyInstaller 窗口入口（Task 51）：起桌面主窗口并进入事件循环。

打包时以此脚本为入口（`pyinstaller nip-window.spec`）；源码运行时也可
`python scripts/run_window.py` 直接起窗口。CLI 运维通道走
`python -m nursing_incident_pattern.cli`，与本窗口入口分离。
"""

from __future__ import annotations

import sys


def _run() -> int:
    # 包在 src/ 下：源码未安装时把 src 加入路径
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))

    from nursing_incident_pattern.ui.app import main

    return main(sys.argv)


if __name__ == "__main__":
    raise SystemExit(_run())
