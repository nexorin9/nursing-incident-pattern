"""桌面界面层（M9/M10）：设计令牌、主题生成、图标与窗口骨架。

* `theme` —— 令牌 → QSS 的唯一生成入口，界面代码不写死色值与字号。
* `motion` —— 动效时长解析，系统或应用开关命中即全部归零。
* `icons` —— 随包分发的 Lucide SVG 图标，按令牌着色。
* `main_window` / `status_views` / `pattern_list_model` / `event_table_model`
  —— 两栏主屏骨架与七态；这几块依赖 PySide6，**刻意不放进本模块的导入
  路径**，这样 CLI 运维通道在没装 Qt 的机器上照样能跑（只有显式开窗口时
  才 import）。
"""

from .theme import (
    build_theme_qss,
    cached_tokens,
    color,
    control_coverage,
    find_template_path,
    find_theme_path,
    find_tokens_path,
    load_tokens,
    numeric_font,
    theme_report,
    token,
    write_theme_qss,
)

__all__ = [
    "build_theme_qss",
    "cached_tokens",
    "color",
    "control_coverage",
    "find_template_path",
    "find_theme_path",
    "find_tokens_path",
    "load_tokens",
    "numeric_font",
    "theme_report",
    "token",
    "write_theme_qss",
]
