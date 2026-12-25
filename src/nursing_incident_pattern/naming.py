"""模式族命名与《模式说明》生成（M4 · 核心差异化）。

每个模式族生成一份院内《模式说明》草稿——说清这族事件共同的因素是
什么、分布在哪些科室、参照哪条制度、对下一季度整改意味着什么。

三条硬纪律：

1. **命名与说明都是草稿**：模型输出一律 `generated=True` 的草稿对象，
   状态推进（draft→pending_review→confirmed）只由人工动作经状态机
   （Task 12）完成，本模块不碰状态。
2. **缺键即报错**：提示词渲染走严格占位符替换（`$key`），上下文缺键
   抛 `KeyError` 并带缺失键名——不产出半截提示词、不把缺键当空串
   （StrictUndefined 等价语义；Task 43 收口到统一模板引擎）。
3. **不可达即标记**：模型不可达（`ModelUnreachableError`）或无后端时，
   命名与说明标「未生成（模型不可达）」，`generated=False` +
   `degradation_reason`——不静默留空、**不编造族名**。

命名去重：同批内两个族命名相同（归一化后）或因素高度重合（Jaccard ≥
`MERGE_CANDIDATE_JACCARD`）时给出**合并候选**（附证据），只进待办，
不自动合并；真正的语义等价判定随 ModelGateway 的 map-reduce（Task 29）
补充。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, Sequence

from .errors import ModelUnreachableError  # noqa: F401 - re-export：业务层与网关共用同一异常类
from .rules import get_rule

#: 提示词资产版本（与 prompts/pattern_description.txt 头部一致）。
PROMPT_VERSION = "1.0.0"

#: 合并候选的因素重合度阈值（Jaccard）。
MERGE_CANDIDATE_JACCARD = 0.8

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "pattern_description.txt"

#: 必需上下文键。
REQUIRED_CONTEXT_KEYS = (
    "pattern_id",
    "batch_ref",
    "quarter",
    "event_count",
    "factors",
    "departments",
    "rule_candidates",
)

#: 结构化输出的必需字段与置信度取值。
REQUIRED_OUTPUT_FIELDS = ("name", "factor_sentence", "departments", "rule_candidates", "impact_scope", "confidence")
VALID_CONFIDENCE = ("high", "medium", "low")

#: 模型不可达时的固定标记文案（README/窗口/导出共用，不许各写各的）。
UNGENERATED_MARK = "未生成（模型不可达）"


class PatternSchemaError(ValueError):
    """模型返回的结构化输出不合 schema（Task 19 的重试一次→人工待办
    分流消费本异常；绝不静默填空）。

    与 `errors.ModelSchemaError` 的分工：后者管 HTTP 信封层（choices/
    data 结构），本异常管 chat 内容层的命名六字段 schema。
    """


class NamingBackend(Protocol):
    """命名后端协议：业务层只依赖 `chat(prompt) -> str`，不耦合厂商 SDK。

    Task 11 的 ModelGateway 实现本协议；测试用替身只在 tests/ 数据层。
    """

    def chat(self, prompt: str) -> str:  # pragma: no cover - 协议定义
        ...


@dataclass(frozen=True)
class PatternDescription:
    """一份《模式说明》草稿（或不可达标记）。"""

    pattern_id: str
    name: str
    factor_sentence: str
    departments: tuple[str, ...]
    rule_candidates: tuple[str, ...]
    impact_scope: str
    confidence: str
    generated: bool
    degradation_reason: str = ""
    prompt_version: str = PROMPT_VERSION
    raw_response: str = field(default="", repr=False)

    @property
    def is_ungenerated(self) -> bool:
        return not self.generated


@dataclass(frozen=True)
class MergeCandidate:
    """合并候选（只进待办，不自动生效）。"""

    pattern_a: str
    pattern_b: str
    reason: str
    evidence: dict = field(default_factory=dict)


def load_prompt_template() -> str:
    """读取《模式说明》提示词资产（含头部注释，供版本核对）。"""

    if not PROMPT_PATH.is_file():
        raise FileNotFoundError(f"提示词资产缺失：{PROMPT_PATH}")
    return PROMPT_PATH.read_text(encoding="utf-8")


def _template_body() -> str:
    """模板正文：去掉整行注释（注释里的 `$key` 示例不参与占位符检测）。"""

    lines = load_prompt_template().splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _format_list(items: Sequence[str]) -> str:
    return "、".join(items) if items else "（无）"


def render_pattern_description_prompt(context: dict) -> str:
    """严格渲染：缺键抛 KeyError（带缺失键名），不产出半截提示词。

    派生键：模板里的 `$rule_excerpts` 由上下文 `rule_candidates` 经条款表
    生成（条款表是唯一真源，不存在的条款 ID 直接抛错）。
    """

    missing = [key for key in REQUIRED_CONTEXT_KEYS if key not in context]
    if missing:
        raise KeyError(f"《模式说明》提示词缺上下文键：{missing}；必需：{list(REQUIRED_CONTEXT_KEYS)}")

    template = _template_body()
    placeholders = set(re.findall(r"\$([a-z_]+)", template))

    extended = dict(context)
    if "rule_excerpts" in placeholders and "rule_excerpts" not in extended:
        excerpts = []
        for rule_id in extended["rule_candidates"]:
            rule = get_rule(rule_id)  # 不存在的条款 ID 直接抛错
            excerpts.append(f"- {rule_id}（{rule.citation}）：{rule.excerpt}")
        extended["rule_excerpts"] = "\n".join(excerpts) if excerpts else "（无）"

    unknown = placeholders - set(extended)
    if unknown:
        raise KeyError(f"提示词占位符 {sorted(unknown)} 没有对应上下文键")

    rendered = template
    for key in sorted(placeholders):
        value = extended[key]
        if key in ("factors", "departments"):
            value = _format_list(value)
        rendered = rendered.replace(f"${key}", str(value))

    leftover = re.findall(r"\$([a-z_]+)", rendered)
    if leftover:
        raise KeyError(f"渲染后仍残留占位符：{sorted(set(leftover))}")
    return rendered


def parse_pattern_description(raw: str, pattern_id: str) -> PatternDescription:
    """解析并校验模型的结构化输出；不合 schema 抛 PatternSchemaError。"""

    # 模型可能包一层 ```json 围栏或前后废话：取第一个完整 JSON 对象
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not match:
        raise PatternSchemaError(f"模型输出里没有 JSON 对象：{raw[:120]!r}")
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise PatternSchemaError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise PatternSchemaError("模型输出顶层不是 JSON 对象")

    missing = [key for key in REQUIRED_OUTPUT_FIELDS if key not in payload]
    if missing:
        raise PatternSchemaError(f"结构化输出缺字段：{missing}")

    name = str(payload["name"]).strip()
    factor_sentence = str(payload["factor_sentence"]).strip()
    impact_scope = str(payload["impact_scope"]).strip()
    confidence = str(payload["confidence"]).strip().lower()
    departments = payload["departments"]
    rule_candidates = payload["rule_candidates"]
    if not isinstance(departments, list) or not all(isinstance(item, str) for item in departments):
        raise PatternSchemaError("departments 必须是字符串数组")
    if not isinstance(rule_candidates, list) or not all(isinstance(item, str) for item in rule_candidates):
        raise PatternSchemaError("rule_candidates 必须是字符串数组")
    if confidence not in VALID_CONFIDENCE:
        raise PatternSchemaError(f"confidence 取值非法：{confidence}（可选 {VALID_CONFIDENCE}）")
    if not name:
        raise PatternSchemaError("族名为空")

    # 条款候选必须在条款表里（编造条款 ID 直接拒收，不静默保留）
    for rule_id in rule_candidates:
        try:
            get_rule(rule_id)
        except KeyError as exc:
            raise PatternSchemaError(f"模型编造条款 ID：{rule_id}；条款表无此项") from exc

    return PatternDescription(
        pattern_id=pattern_id,
        name=name,
        factor_sentence=factor_sentence,
        departments=tuple(departments),
        rule_candidates=tuple(rule_candidates),
        impact_scope=impact_scope,
        confidence=confidence,
        generated=True,
        raw_response=raw,
    )


def _ungenerated(pattern_id: str, reason: str) -> PatternDescription:
    """不可达/无后端的降级标记：不静默留空、不编造族名。"""

    return PatternDescription(
        pattern_id=pattern_id,
        name=UNGENERATED_MARK,
        factor_sentence="",
        departments=(),
        rule_candidates=(),
        impact_scope="",
        confidence="",
        generated=False,
        degradation_reason=reason,
    )


def name_pattern(
    pattern_id: str,
    context: dict,
    backend: NamingBackend | None = None,
) -> PatternDescription:
    """为一个模式族生成《模式说明》草稿。

    `backend` 为 None 或抛 `ModelUnreachableError` 时返回降级标记
    （`name=UNGENERATED_MARK`，`generated=False`），状态不受影响——
    模型不可达时模式族状态必须停在 draft（Task 12/44 有专门断言）。
    """

    prompt = render_pattern_description_prompt(context)  # 缺键在此抛错，不会走到调用
    if backend is None:
        return _ungenerated(pattern_id, "无模型后端（未配置或不可达）")
    try:
        raw = backend.chat(prompt)
    except ModelUnreachableError as exc:
        return _ungenerated(pattern_id, f"模型不可达：{exc}")
    return parse_pattern_description(raw, pattern_id)


def _normalize_name(name: str) -> str:
    """族名归一化：去空白与中英标点、转小写（同名判定用）。"""

    return re.sub(r"[\s，。、；：！？,.;:!?·\-—（）()\[\]【】\"'“”]+", "", name).casefold()


def find_merge_candidates(descriptions: Sequence[PatternDescription]) -> list[MergeCandidate]:
    """同批内命名相同或因素高度重合的族 → 合并候选（不自动合并）。

    未生成的族（`generated=False`）不参与同名判定——它们没有族名可判。
    """

    generated = [item for item in descriptions if item.generated]
    candidates: list[MergeCandidate] = []
    for index_a, first in enumerate(generated):
        normalized_a = _normalize_name(first.name)
        for second in generated[index_a + 1 :]:
            # 同名（归一化后）
            if normalized_a and normalized_a == _normalize_name(second.name):
                candidates.append(
                    MergeCandidate(
                        pattern_a=first.pattern_id,
                        pattern_b=second.pattern_id,
                        reason="族名归一化后相同",
                        evidence={"name_a": first.name, "name_b": second.name},
                    )
                )
                continue
            # 因素高度重合（Jaccard）
            factors_a = set(first.rule_candidates)
            factors_b = set(second.rule_candidates)
            union = factors_a | factors_b
            if union:
                jaccard = len(factors_a & factors_b) / len(union)
                if jaccard >= MERGE_CANDIDATE_JACCARD:
                    candidates.append(
                        MergeCandidate(
                            pattern_a=first.pattern_id,
                            pattern_b=second.pattern_id,
                            reason=f"条款候选重合度 {jaccard:.2f} ≥ {MERGE_CANDIDATE_JACCARD}",
                            evidence={
                                "factors_a": sorted(factors_a),
                                "factors_b": sorted(factors_b),
                                "jaccard": round(jaccard, 4),
                            },
                        )
                    )
    return candidates
