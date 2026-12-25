"""统一严格模板引擎 + 提示词资产加载 + 条款引用校验（M8 · Task 43）。

院内提示词模板采用**缺键即报错**的严格语义（等同 StrictUndefined）：缺
上下文键时抛错并终止本次调用，**不产出半截提示词、不把缺键当空串**。把
院内提示词资产（因素抽取 / 模式说明 / 整改建议 / map-reduce 中间点评分）
集中成**带版本号的资产文件**（prompts/*.txt，头部「版本 X.Y.Z」），便于
按条款改动留版本号。

**提示词与条款的引用关系**：模板正文引用的条款 ID（R1–R10）必须在条款表
（`rules.py`）中存在，否则**启动即报**（`load_asset` / `validate_assets`
抛 `TemplateError`）——防止模板引用不存在的条款。

占位符用 `$key`（不用 `{key}`：模板里的 JSON 输出示例含大量花括号）。
整行注释（`# ...`）剥离——注释里的 `$key` 示例不参与占位符检测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..rules import RULES

#: 提示词资产目录（与 naming.py 的 pattern_description.txt 同目录）。
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

#: 四类院内提示词资产名（因素抽取 / 模式说明 / 整改建议 / map-reduce 中间点评分）。
PROMPT_ASSETS: tuple[str, ...] = (
    "factor_extraction",
    "pattern_description",
    "remediation",
    "map_reduce_scoring",
)

#: 占位符模式（$key，小写字母+下划线）。
_PLACEHOLDER = re.compile(r"\$([a-z_]+)")
#: 条款 ID 引用模式（R1–R10）。
_CLAUSE_REF = re.compile(r"\b(R\d{1,2})\b")
#: 版本号模式（资产头部「版本 X.Y.Z」）。
_VERSION = re.compile(r"版本\s*(\d+\.\d+\.\d+)")


class TemplateError(ValueError):
    """模板错误：缺键 / 未知占位符 / 渲染后残留 / 条款引用不存在 / 资产缺失/无版本号。"""


@dataclass(frozen=True)
class PromptAsset:
    """一份提示词资产（解析后的模板 + 元数据）。"""

    name: str
    version: str
    path: Path
    body: str  # 去注释后的模板正文
    placeholders: tuple[str, ...]  # $key 占位符（确定性排序）
    clause_refs: tuple[str, ...]  # 正文引用的条款 ID（已校验存在于条款表）


def _strip_comments(text: str) -> str:
    """去掉整行注释（`# ...`）：注释里的 `$key` 示例不参与占位符检测。"""

    lines = [line for line in text.splitlines() if not line.strip().startswith("#")]
    return "\n".join(lines)


def _extract_clause_refs(body: str) -> tuple[str, ...]:
    """提取模板正文引用的条款 ID 并校验存在于条款表（缺则启动即报）。"""

    refs = set(_CLAUSE_REF.findall(body))
    missing = sorted(refs - set(RULES))
    if missing:
        raise TemplateError(
            f"模板引用不存在的条款 ID：{missing}；条款表（rules.py）已收录：{sorted(RULES)}"
        )
    return tuple(sorted(refs))


def load_asset(name: str, prompts_dir: Path = PROMPTS_DIR) -> PromptAsset:
    """加载一份提示词资产：版本号 + 去注释 + 占位符 + 条款引用校验。"""

    path = prompts_dir / f"{name}.txt"
    if not path.is_file():
        raise TemplateError(f"提示词资产缺失：{path}")
    text = path.read_text(encoding="utf-8")
    version_match = _VERSION.search(text)
    if not version_match:
        raise TemplateError(f"提示词资产 {name} 缺版本号（头部须标「版本 X.Y.Z」）")
    body = _strip_comments(text)
    placeholders = tuple(sorted(set(_PLACEHOLDER.findall(body))))
    clause_refs = _extract_clause_refs(body)
    return PromptAsset(
        name=name, version=version_match.group(1), path=path, body=body,
        placeholders=placeholders, clause_refs=clause_refs,
    )


def render(template: PromptAsset | str, context: dict) -> str:
    """严格渲染（StrictUndefined 等价）：每个 `$key` 占位符须有上下文键。

    * 缺键 → 抛 `TemplateError`（带缺失键名），终止本次调用；
    * **不产出半截提示词、不把缺键当空串**；
    * 渲染后仍残留占位符（值里含 `$key`）→ 抛错。

    `template` 可以是 `PromptAsset` 或模板文本（文本会先去注释）。
    """

    body = template.body if isinstance(template, PromptAsset) else _strip_comments(str(template))
    placeholders = set(_PLACEHOLDER.findall(body))
    missing = sorted(placeholders - set(context))
    if missing:
        raise TemplateError(
            f"提示词缺上下文键：{missing}（StrictUndefined 等价：缺键即报错终止本次调用，"
            f"不产出半截提示词、不把缺键当空串）"
        )
    rendered = body
    for key in sorted(placeholders):
        rendered = rendered.replace(f"${key}", str(context[key]))
    leftover = set(_PLACEHOLDER.findall(rendered))
    if leftover:
        raise TemplateError(f"渲染后仍残留占位符：{sorted(leftover)}（值里含 $key？）")
    return rendered


def validate_assets(prompts_dir: Path = PROMPTS_DIR) -> dict[str, PromptAsset]:
    """启动校验四类资产：文件存在 + 版本号 + 条款引用存在。返回 {name: PromptAsset}。"""

    assets: dict[str, PromptAsset] = {}
    for name in PROMPT_ASSETS:
        assets[name] = load_asset(name, prompts_dir)
    return assets
