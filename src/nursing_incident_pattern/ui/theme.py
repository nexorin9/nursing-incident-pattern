"""设计令牌与主题生成：`design-system/tokens.json` → `theme.qss`。

**令牌先行**：色值、字号、间距、圆角、动效时长只允许出现在
`design-system/tokens.json` 里。本模块负责把令牌渲染成 QSS，并把渲染结果
做一次体检（控件覆盖、焦点可见态、禁用态、裸色值、裸尺寸）。

改主题的正规流程：

1. 改 `design-system/tokens.json`；
2. `python -m nursing_incident_pattern theme --write` 重新生成 `theme.qss`；
3. `python -m nursing_incident_pattern theme --check` 体检。

不要直接手改 `theme.qss`——它会被下一次生成覆盖。QSS 不支持 CSS 变量，
所以这里用 `string.Template` 的 `$name` 占位符注入，而不是 f-string。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from string import Template

#: 令牌文件相对项目根的路径。
TOKENS_RELPATH = Path("design-system") / "tokens.json"

#: 主题文件相对项目根的路径（浅色；深色在运行期按系统设置生成）。
THEME_RELPATH = Path("theme.qss")

#: QSS 模板（占位符用 `$name`，与令牌扁平化后的键一一对应）。
TEMPLATE_RELPATH = Path("ui") / "theme.template.qss"

#: 体检阈值：QSS 至少要覆盖这么多类控件。
MIN_CONTROL_COVERAGE = 10

#: 体检阈值：产品代码（令牌文件之外）里允许出现的裸色值数量。
MAX_BARE_HEX_IN_CODE = 0

_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)(px|pt|ms)")
_SELECTOR_RE = re.compile(r"^\s*(Q[A-Za-z]+)")

#: 令牌文件之外、允许出现的裸尺寸（基线只开这三个例外）。
_ALLOWED_BARE_SIZES = {"0", "1px", "100%"}


def _project_dir() -> Path:
    """项目根目录（`src/nursing_incident_pattern/ui/theme.py` 上溯三层）。"""

    return Path(__file__).resolve().parents[3]


def find_tokens_path(explicit: str | Path | None = None) -> Path:
    """定位令牌文件。

    顺序：显式路径 → `NIP_TOKENS_PATH` 环境变量 → 项目根 → 当前工作目录 →
    包内资源目录。找不到就报错，不静默用默认值——令牌缺失意味着主题不可控。
    """

    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("NIP_TOKENS_PATH", "").strip()
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(_project_dir() / TOKENS_RELPATH)
    candidates.append(Path.cwd() / TOKENS_RELPATH)
    candidates.append(Path(__file__).resolve().parent / "assets" / "tokens.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "找不到令牌文件 design-system/tokens.json；"
        "用 NIP_TOKENS_PATH 指定，或先跑一次 python -m nursing_incident_pattern theme --write"
    )


def find_theme_path() -> Path:
    """主题输出路径：项目根 `theme.qss`。"""

    return _project_dir() / THEME_RELPATH


def find_template_path() -> Path:
    """QSS 模板路径。"""

    return Path(__file__).resolve().parent / "theme.template.qss"


def load_tokens(path: str | Path | None = None) -> dict:
    """读令牌并做最小校验：缺段就报错，不给半截主题。"""

    tokens_path = find_tokens_path(path)
    tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
    for section in ("meta", "font", "space", "radius", "motion", "control", "color"):
        if section not in tokens:
            raise ValueError(f"令牌文件缺少段落：{section}（{tokens_path}）")
    for palette in ("light", "dark"):
        if palette not in tokens["color"]:
            raise ValueError(f"令牌文件缺少配色：{palette}（{tokens_path}）")
    return tokens


def _pt(px: float) -> str:
    """像素换算成磅（1px = 0.75pt @96dpi），去掉多余的 .0。"""

    value = round(px * 0.75, 2)
    return f"{value:g}pt"


def flatten_tokens(tokens: dict, palette: str = "light") -> dict[str, str]:
    """把嵌套令牌摊平成 QSS 模板能用的 `$name` 命名空间。

    深浅两套配色共用同一份模板：`palette="dark"` 时只是取另一组色值，
    字号与间距不变。
    """

    colors = tokens["color"][palette]
    flat: dict[str, str] = {}

    for name, value in colors.items():
        flat[f"color_{name}"] = str(value)

    flat["font_family_sans"] = tokens["font"]["family_sans"]
    flat["font_family_mono"] = tokens["font"]["family_mono"]
    flat["font_weight_regular"] = str(tokens["font"]["weight_regular"])
    flat["font_weight_medium"] = str(tokens["font"]["weight_medium"])
    flat["font_weight_semibold"] = str(tokens["font"]["weight_semibold"])
    for name, px in tokens["font"]["size"].items():
        flat[f"font_size_{name}"] = _pt(px)
    for name, ratio in tokens["font"]["line_height"].items():
        flat[f"font_line_{name}"] = str(ratio)

    for name, value in tokens["space"].items():
        flat[f"space_{name}"] = f"{value}px"

    for name, value in tokens["radius"].items():
        flat[f"radius_{name}"] = f"{value}px"

    flat["border_hairline"] = f"{tokens['border']['hairline']}px"
    flat["focus_ring_width"] = f"{tokens['border']['focus_ring']}px"
    flat["focus_ring_offset"] = f"{tokens['border']['focus_offset']}px"

    for name, value in tokens["motion"].items():
        flat[f"motion_{name}"] = f"{value}ms" if isinstance(value, int) else str(value)

    for name, value in tokens["control"].items():
        flat[f"control_{name}"] = f"{value}px"

    return flat


def build_theme_qss(tokens: dict | None = None, palette: str = "light") -> str:
    """令牌 + 模板 → 完整 QSS 文本。"""

    tokens = tokens if tokens is not None else load_tokens()
    template_text = find_template_path().read_text(encoding="utf-8")
    flat = flatten_tokens(tokens, palette)
    try:
        return Template(template_text).substitute(flat)
    except KeyError as exc:  # 模板引用了不存在的令牌 → 立即报错，不产出半截主题
        raise KeyError(f"QSS 模板引用了不存在的令牌：{exc.args[0]}") from exc


def write_theme_qss(dest: str | Path | None = None, palette: str = "light") -> Path:
    """生成主题文件并落盘。"""

    target = Path(dest) if dest else find_theme_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build_theme_qss(palette=palette), encoding="utf-8")
    return target


def _selectors(qss_text: str) -> list[str]:
    """取出 QSS 里出现过的控件类名（保持出现顺序、去重）。"""

    seen: list[str] = []
    for line in qss_text.splitlines():
        match = _SELECTOR_RE.match(line)
        if match:
            name = match.group(1)
            if name not in seen:
                seen.append(name)
    return seen


def control_coverage(qss_text: str) -> dict:
    """控件覆盖与七态覆盖统计。

    子控件选择器也算：`QTableView::item:hover` 说明 QTableView 有悬停态，
    `QTabBar::tab:focus` 说明 QTabBar 有焦点可见态。
    """

    controls = _selectors(qss_text)

    def has_state(control: str, state: str) -> bool:
        direct = f"{control}:{state}" in qss_text
        sub = re.search(rf"{re.escape(control)}::[\w-]+:{state}", qss_text) is not None
        return direct or sub

    states = {
        "hover": [c for c in controls if has_state(c, "hover")],
        "pressed": [c for c in controls if has_state(c, "pressed")],
        "focus": [c for c in controls if has_state(c, "focus")],
        "disabled": [c for c in controls if has_state(c, "disabled")],
    }
    return {
        "controls": controls,
        "control_count": len(controls),
        "state_coverage": {state: len(names) for state, names in states.items()},
        "states": states,
    }


def audit_bare_sizes(qss_text: str, tokens: dict) -> list[str]:
    """查主题文件里的裸尺寸：每个 px/pt/ms 都必须能追回某个令牌。"""

    allowed = set(_ALLOWED_BARE_SIZES)
    for px in tokens["font"]["size"].values():
        allowed.add(f"{px}px")
        allowed.add(_pt(px))
    for value in tokens["space"].values():
        allowed.add(f"{value}px")
    for value in tokens["radius"].values():
        allowed.add(f"{value}px")
    for value in tokens["control"].values():
        allowed.add(f"{value}px")
    allowed.add(f"{tokens['border']['hairline']}px")
    allowed.add(f"{tokens['border']['focus_ring']}px")
    allowed.add(f"{tokens['border']['focus_offset']}px")
    for value in tokens["motion"].values():
        if isinstance(value, int):
            allowed.add(f"{value}ms")

    offenders: list[str] = []
    for match in _SIZE_RE.finditer(qss_text):
        literal = f"{match.group(1)}{match.group(2)}"
        if literal not in allowed:
            offenders.append(literal)
    return sorted(set(offenders))


def audit_bare_hex_in_code(root: str | Path | None = None) -> list[str]:
    """查产品代码里的裸色值：令牌文件之外一律不许写死色值。"""

    base = Path(root) if root else _project_dir()
    offenders: list[str] = []
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts or ".venv" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits = _HEX_RE.findall(text)
        if hits:
            offenders.append(f"{path.relative_to(base).as_posix()}（{len(hits)} 处）")
    return offenders


def numeric_font(font: object | None = None):
    """数值列字体：打开等宽数字特性（`tabular-nums` 的 Qt 等价实现）。

    表格里的事件数、科室数、日期、条款号必须等宽，否则数字跳动看不清。
    Web 端用 `font-variant-numeric: tabular-nums`；Qt 侧走 OpenType 的
    `tnum` 特性（`QFont.setFeature`）。老版本 Qt 没有这个接口时，回落成
    等宽字体族——效果一样差不了，且不崩。
    """

    from PySide6.QtGui import QFont  # 局部导入：没装 Qt 的机器上本模块照常可用

    result = QFont(font) if font is not None else QFont()
    try:
        tag = QFont.Tag.fromString("tnum")
        if not tag.isValid():
            raise ValueError("tnum 标签无效")
        result.setFeature(tag, 1)
    except (AttributeError, TypeError, ValueError):  # pragma: no cover - 老 Qt 回落
        result.setFamilies(["Menlo", "Consolas", "monospace"])
    return result


#: 令牌缓存（按路径）。界面层启动时取一次即可，不必每次读盘。
_TOKENS_CACHE: dict[str, dict] = {}


def cached_tokens(path: str | Path | None = None) -> dict:
    """带缓存的令牌读取。

    只给界面层用：`load_tokens()` 保持「每次读盘」的行为（体检工具需要
    改完令牌立刻看到效果），界面层启动时取一次即可。
    """

    key = str(find_tokens_path(path))
    if key not in _TOKENS_CACHE:
        _TOKENS_CACHE[key] = load_tokens(path)
    return _TOKENS_CACHE[key]


def color(role: str, palette: str = "light", tokens: dict | None = None) -> str:
    """按角色取语义色，如 `color("primary")`、`color("danger", "dark")`。

    界面代码里不写死任何色值，一律走这里——色值只存在于令牌文件。
    """

    tokens = tokens if tokens is not None else cached_tokens()
    try:
        return tokens["color"][palette][role]
    except KeyError as exc:
        raise KeyError(f"令牌里没有这个颜色角色：{palette}.{role}") from exc


def token(path: str, tokens: dict | None = None, default: object = None) -> object:
    """按点号路径取令牌，如 `token("space.4")`、`token("control.table_row")`。"""

    tokens = tokens if tokens is not None else cached_tokens()
    current: object = tokens
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            if default is not None:
                return default
            raise KeyError(f"令牌里没有这个键：{path}")
        current = current[part]
    return current


def theme_report(tokens: dict | None = None, qss_text: str | None = None) -> dict:
    """体检报告：令牌、主题、控件覆盖、裸值、图标、动效。"""

    tokens = tokens if tokens is not None else load_tokens()
    qss_text = qss_text if qss_text is not None else build_theme_qss(tokens)
    coverage = control_coverage(qss_text)
    bare_sizes = audit_bare_sizes(qss_text, tokens)
    bare_hex = audit_bare_hex_in_code()
    icons = tokens.get("icon", {}).get("set", {})
    return {
        "token_version": tokens["meta"]["version"],
        "control_count": coverage["control_count"],
        "state_coverage": coverage["state_coverage"],
        "bare_sizes": bare_sizes,
        "bare_hex": bare_hex,
        "icon_count": len(icons),
        "motion_durations": [tokens["motion"][key] for key in ("dur_1", "dur_2", "dur_3", "dur_4")],
        "ok": (
            coverage["control_count"] >= MIN_CONTROL_COVERAGE
            and not bare_sizes
            and not bare_hex
        ),
    }
