"""设计令牌与主题的体检用例。

这一组用例守的是「令牌先行」这条纪律：主题必须能从令牌生成，生成物里
不许出现追不回令牌的裸尺寸，产品代码里不许出现裸色值。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from nursing_incident_pattern.ui import theme
from nursing_incident_pattern.ui.motion import DURATIONS_MS, effective_duration, prefers_reduced_motion

PROJECT_DIR = Path(__file__).resolve().parents[1]

#: 交互类控件：这些必须有焦点可见态与禁用态。
INTERACTIVE_CONTROLS = [
    "QPushButton",
    "QToolButton",
    "QLineEdit",
    "QComboBox",
    "QTableView",
    "QTabBar",
]


def _tokens() -> dict:
    return theme.load_tokens()


def test_tokens_cover_required_sections():
    tokens = _tokens()
    for section in ("meta", "font", "space", "radius", "motion", "control", "color"):
        assert section in tokens, f"令牌缺少段落：{section}"
    for palette in ("light", "dark"):
        assert tokens["color"][palette], f"缺少配色：{palette}"


def test_light_and_dark_palettes_are_independent():
    """深色不是浅色反相：两套色值必须不同，且各有完整角色。"""

    tokens = _tokens()
    light = tokens["color"]["light"]
    dark = tokens["color"]["dark"]
    assert set(light) == set(dark)
    differing = [key for key in light if light[key] != dark[key]]
    assert len(differing) >= len(light) // 2, "深浅两套色值几乎相同，深色多半只是反相"


def test_qss_renders_without_leftover_placeholders():
    qss = theme.build_theme_qss()
    assert "$" not in qss, "QSS 里还留着未替换的占位符"
    assert len(qss) > 1500, "主题文件过短，覆盖不到主要控件"


def test_qss_covers_at_least_ten_control_classes():
    coverage = theme.control_coverage(theme.build_theme_qss())
    assert coverage["control_count"] >= theme.MIN_CONTROL_COVERAGE
    for control in INTERACTIVE_CONTROLS:
        assert control in coverage["controls"], f"主题未覆盖控件：{control}"


def test_interactive_controls_have_focus_and_disabled_states():
    coverage = theme.control_coverage(theme.build_theme_qss())
    for control in INTERACTIVE_CONTROLS:
        assert control in coverage["states"]["focus"], f"{control} 缺焦点可见态"
        assert control in coverage["states"]["disabled"], f"{control} 缺禁用态"
    assert coverage["states"]["hover"], "没有任何控件有悬停态"


def test_theme_has_no_bare_sizes():
    tokens = _tokens()
    qss = theme.build_theme_qss(tokens)
    assert theme.audit_bare_sizes(qss, tokens) == [], "主题里出现了追不回令牌的裸尺寸"


def test_product_code_has_no_bare_colors():
    assert theme.audit_bare_hex_in_code(PROJECT_DIR) == [], "产品代码里出现了裸色值"


def test_committed_theme_matches_generated_theme():
    """仓库里的 theme.qss 必须与令牌一致，防止改了令牌忘了重新生成。"""

    committed = PROJECT_DIR / "theme.qss"
    assert committed.is_file(), "theme.qss 不存在，先跑 theme --write"
    assert committed.read_text(encoding="utf-8") == theme.build_theme_qss(), (
        "theme.qss 与令牌不一致，先跑 python -m nursing_incident_pattern theme --write"
    )


def test_dark_palette_renders_same_structure():
    light = theme.build_theme_qss(palette="light")
    dark = theme.build_theme_qss(palette="dark")
    assert len(light) == len(dark), "深浅两套主题结构不一致"
    assert theme.control_coverage(dark)["control_count"] == theme.control_coverage(light)["control_count"]


def test_icon_inventory_has_no_emoji():
    tokens = _tokens()
    icons = tokens["icon"]["set"]
    assert len(icons) >= 20, "图标清单太少"
    emoji = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF]")
    for name in icons:
        assert not emoji.search(name), f"图标名里混进了 emoji：{name}"


def test_reduced_motion_zeroes_all_durations():
    for duration in DURATIONS_MS.values():
        assert effective_duration(duration, reduced=True) == 0
        assert effective_duration(duration, reduced=False) == duration
    assert prefers_reduced_motion(settings_value=True) is True
    assert prefers_reduced_motion(settings_value=False) is False


def test_motion_durations_match_tokens():
    tokens = _tokens()
    for index, key in enumerate(("dur_1", "dur_2", "dur_3", "dur_4")):
        assert tokens["motion"][key] == DURATIONS_MS[key]


def test_token_metadata_records_version_and_source():
    tokens = _tokens()
    assert tokens["meta"]["version"]
    assert tokens["meta"]["baseline"]
    assert (PROJECT_DIR / "design-system" / "tokens.json").is_file()
    json.loads((PROJECT_DIR / "design-system" / "tokens.json").read_text(encoding="utf-8"))


def test_numeric_font_opens_tabular_nums_feature():
    """数值列字体要打开等宽数字特性（tabular-nums 的 Qt 等价物）。"""

    pytest.importorskip("PySide6")
    font = theme.numeric_font()
    assert font is not None
    tags = font.featureTags()
    assert tags, "等宽数字特性没有打开，数值列会跳字"


def test_cli_theme_check_runs_and_reports():
    """运维通道的 theme 子命令要能跑通并给出体检结论。"""

    result = subprocess.run(
        [sys.executable, "-m", "nursing_incident_pattern", "theme", "--check"],
        cwd=PROJECT_DIR,
        env={**os.environ, "PYTHONPATH": str(PROJECT_DIR / "src"), "PYTHONIOENCODING": "utf-8"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stdout
    assert "体检结论：通过" in result.stdout
    assert "控件覆盖：" in result.stdout
