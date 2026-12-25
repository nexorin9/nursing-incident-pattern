"""全局检索：整批 map-reduce 归并（M4 · 核心差异化 · Task 29）。

回答「整批提问」（窗口一等动作之一）：本季度最集中的几个模式及其相互
关系。照 `github_ref/graphrag/.../middleware/with_middleware_pipeline.py`
的**管道形状**组织——map 阶段对每个模式族打**带评分的中间点**，reduce
阶段归并出 top 模式，**每个 top 模式可回指簇内事件编号**（event_ids 随
中间点带出，答案里可核对「凭什么说它集中」）。模型调用走可注入的网关
边界（Task 41 的中间件管道在此边界外包裹，本任务不重复造）。

**共同接口与结构化输出（Task 29 验收）**：两路检索共用
`QueryContextError` + 结构化结果 dataclass；**缺上下文键即报错，不产出
半截结果**——问题为空、模式族为空、事件数非零却无事件编号（无法回指）
等上下文缺失一律抛错，不静默返回空/残缺答案。

**ai_role=core 的降级路径**（spec 第 7 节 / Task 44 同纪律）：模型不可达
（`ModelUnreachableError`）或返回不合 schema → 该族降级为**确定性打分**
（事件数集中度 + 问题关键词命中），`degraded=True` + `model_status`
标注，**状态不推进**（全局检索结果是草稿/建议，不自动定性、不写回）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Protocol, Sequence

from .errors import ModelUnreachableError, ModelSchemaError

#: 默认归并取 top-N 模式族。
DEFAULT_TOP_N = 5


class QueryContextError(ValueError):
    """检索上下文缺失/不自洽——缺上下文键即报错，不产出半截结果。"""


class QueryBackend(Protocol):
    """全局检索的模型后端协议：`chat(prompt) -> str`（与 NamingBackend 同形）。

    Task 11 的 ModelGateway 实现本协议；测试用替身只在 tests/ 数据层。
    """

    def chat(self, prompt: str) -> str:  # pragma: no cover - 协议定义
        ...


@dataclass(frozen=True)
class FamilySummary:
    """一个模式族的摘要（全局检索的 map 输入）。

    `event_ids` 是簇内事件编号——top 模式回指簇内事件的依据（Task 29）。
    """

    rule_id: str
    name: str
    event_count: int
    dept_count: int
    factor_sentence: str = ""
    event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntermediatePoint:
    """map 阶段中间点：某模式族对问题的带评分中间点（含回指事件编号）。"""

    rule_id: str
    name: str
    score: float  # 0–1 相关性/集中度
    summary: str
    event_count: int
    dept_count: int
    source: str  # "model" | "deterministic"
    event_ids: tuple[str, ...] = ()  # 回指簇内事件编号


@dataclass(frozen=True)
class GlobalQueryResult:
    """全局检索结果：整批答案 + 中间点 + 降级标注（结构化输出）。"""

    question: str
    answer: str
    intermediate_points: tuple[IntermediatePoint, ...]
    degraded: bool
    model_status: str  # "可达" | "不可达（降级确定性打分）" | "未接入"
    top_n: int = DEFAULT_TOP_N


def _validate_global_context(question: str, families: Sequence[FamilySummary]) -> None:
    """缺上下文键即报错：问题/模式族为空、事件数非零却无事件编号。"""

    if not question or not question.strip():
        raise QueryContextError("全局检索缺上下文键：问题为空")
    if not families:
        raise QueryContextError("全局检索缺上下文键：模式族为空")
    for family in families:
        if not family.rule_id or not family.rule_id.strip():
            raise QueryContextError(f"模式族缺上下文键：rule_id 为空（{family.name!r}）")
        if family.event_count > 0 and not family.event_ids:
            raise QueryContextError(
                f"模式族 {family.rule_id} 事件数 {family.event_count} 非零但缺事件编号"
                "（top 模式无法回指簇内事件）——缺上下文键即报错"
            )
        if family.event_count < 0:
            raise QueryContextError(f"模式族 {family.rule_id} 事件数为负（{family.event_count}）")


_MAP_PROMPT_TEMPLATE = """你是护理部《护理不良事件模式分析表》的协办检索助手。
请针对下面的整批问题，给单个模式族打一个 0–1 的相关性分数，并用一句话
写中间摘要（只陈述因素与分布，不下诊断、不给治疗建议）。

# 整批问题
{question}

# 模式族
- 条款 ID：{rule_id}
- 族名：{name}
- 事件数：{event_count}
- 涉及科室数：{dept_count}
- 共同因素句：{factor_sentence}

# 输出（严格 JSON，除 JSON 外不要输出任何文字）
{{"score": 0.0, "summary": "一句话中间摘要"}}"""


def _build_map_prompt(question: str, family: FamilySummary) -> str:
    return _MAP_PROMPT_TEMPLATE.format(
        question=question,
        rule_id=family.rule_id,
        name=family.name,
        event_count=family.event_count,
        dept_count=family.dept_count,
        factor_sentence=family.factor_sentence or "（无）",
    )


def _parse_map_response(raw: str) -> tuple[float, str]:
    """解析模型返回的 {score, summary}；不合 schema 抛 ModelSchemaError。"""

    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not match:
        raise ModelSchemaError(f"map 返回无 JSON：{raw[:80]!r}")
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ModelSchemaError(f"map 返回不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict) or "score" not in payload:
        raise ModelSchemaError("map 返回缺 score 字段")
    score = float(payload["score"])
    if not 0.0 <= score <= 1.0:
        raise ModelSchemaError(f"map 分数越界：{score}")
    summary = str(payload.get("summary", "")).strip()
    return score, summary


def _deterministic_score(family: FamilySummary, question: str, max_events: int) -> tuple[float, str]:
    """降级确定性打分：事件数集中度 + 问题关键词命中（rule_id/族名）。"""

    concentration = family.event_count / max_events if max_events else 0.0
    keyword_hit = family.rule_id in question or (family.name and family.name in question)
    score = min(1.0, concentration + (0.3 if keyword_hit else 0.0))
    summary = (
        f"{family.name}：{family.event_count} 起事件、{family.dept_count} 个科室"
        f"（确定性打分，模型不可达）"
    )
    return round(score, 6), summary


class GlobalQueryEngine:
    """整批 map-reduce 全局检索引擎（缺上下文键报错，top 模式回指事件）。"""

    def __init__(self, backend: QueryBackend | None = None, top_n: int = DEFAULT_TOP_N) -> None:
        self._backend = backend
        self._top_n = top_n

    def map_family(
        self, question: str, family: FamilySummary, max_events: int
    ) -> IntermediatePoint:
        """map 阶段：给单个模式族打带评分中间点（模型优先，不可达降级）。"""

        if self._backend is not None:
            try:
                raw = self._backend.chat(_build_map_prompt(question, family))
                score, summary = _parse_map_response(raw)
                return IntermediatePoint(
                    rule_id=family.rule_id,
                    name=family.name,
                    score=score,
                    summary=summary,
                    event_count=family.event_count,
                    dept_count=family.dept_count,
                    source="model",
                    event_ids=family.event_ids,
                )
            except (ModelUnreachableError, ModelSchemaError):
                pass  # 降级到确定性打分
        score, summary = _deterministic_score(family, question, max_events)
        return IntermediatePoint(
            rule_id=family.rule_id,
            name=family.name,
            score=score,
            summary=summary,
            event_count=family.event_count,
            dept_count=family.dept_count,
            source="deterministic",
            event_ids=family.event_ids,
        )

    def reduce(self, question: str, points: Sequence[IntermediatePoint]) -> str:
        """reduce 阶段：按中间点分数归并 top 模式，每个回指簇内事件编号。"""

        ranked = sorted(points, key=lambda p: (-p.score, p.rule_id))
        top = ranked[: self._top_n]
        if not top:
            return "本批没有可归并的模式族。"
        lines = [f"针对「{question}」，本批最集中的 {len(top)} 个模式："]
        for rank, point in enumerate(top, start=1):
            event_ref = "、".join(point.event_ids[:8]) if point.event_ids else "（无事件编号）"
            more = f" 等 {point.event_count} 起" if point.event_count > len(point.event_ids[:8]) else ""
            lines.append(
                f"{rank}. {point.name}（{point.rule_id}，分数 {point.score:.2f}，"
                f"{point.event_count} 起 / {point.dept_count} 科）——{point.summary}"
                f"｜回指簇内事件：{event_ref}{more}"
            )
        lines.append(
            "以上为 map-reduce 中间点归并的草稿结论，须经人工确认后才进季度通报；"
            "不自动定性、不写回。"
        )
        return "\n".join(lines)

    def query(
        self, question: str, families: Sequence[FamilySummary]
    ) -> GlobalQueryResult:
        """全局检索主入口：校验上下文 → map 每族 → reduce 归并 → 结构化结果。"""

        _validate_global_context(question, families)
        max_events = max((f.event_count for f in families), default=0)

        points: list[IntermediatePoint] = []
        degraded = False
        for family in families:
            point = self.map_family(question, family, max_events)
            if point.source == "deterministic" and self._backend is not None:
                degraded = True  # 有后端但某族降级 → 模型不可达
            points.append(point)

        if self._backend is None:
            model_status = "未接入"
        elif degraded:
            model_status = "不可达（降级确定性打分）"
        else:
            model_status = "可达"

        answer = self.reduce(question, points)
        return GlobalQueryResult(
            question=question,
            answer=answer,
            intermediate_points=tuple(points),
            degraded=degraded,
            model_status=model_status,
            top_n=self._top_n,
        )
