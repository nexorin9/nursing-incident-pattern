"""三态判定算子（M2 · 核心差异化 · Task 30）。

把条款表（Task 10 的 R1–R10）变成**可执行判定算子**——按条款可判定性
分三类算子，对一条事件的抽取结果（Task 6 `EventExtraction`）逐条产出
三态判定（命中 / 不命中 / 拒判）：

* **确定性算子**（R1/R3/R4/R6/R7，可判定）：要素与运算——缺失 / 存在 /
  两要素同时缺失，对照 `FACTOR_DEFS` 的 violation/presence 模式；
* **语义算子**（R2/R9，需模型辅助）：接 Task 20 的 polarity 与
  time_order（`judge_r2` / `judge_r9`），hit ∈ {True 命中, False 不命中,
  None 待补证据}；
* **拒判路径**（R5/R8 缺必要字段、R10 要素缺失超阈值）：拒判进待补证据
  ——**拒判是正常结果，不是失败**（宁可拒判不可误判）。

判定结果结构（Task 30 验收）：命中条款 ID（rule_id）、原文证据句
（evidence_sentence）、算子类型（operator_type）、拒判原因（refuse_reason）。

与事件级 `VerdictStatus`（models.py）的对应：本模块逐条算子判 hit /
non_hit / undecidable；`event_verdict_status` 把整条事件聚合成
MATCHED（任一条款命中）/ UNDECIDABLE（事件拒判）/ NO_BASIS（有内容但
匹配不到 R1–R9，Task 31 待确认），供 Task 31 写回闸门与 Task 33 金标准
评测消费。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .extraction import R10_MISSING_RATIO_THRESHOLD, EventExtraction
from .models import VerdictStatus
from .negation_timeorder import R2_DOMAIN_WORDS, R9_DOMAIN_WORDS, judge_r2, judge_r9

#: 三态判定。
VERDICT_HIT = "hit"                # 命中条款
VERDICT_NON_HIT = "non_hit"        # 不命中（查了该条款、无违反）
VERDICT_UNDECIDABLE = "undecidable"  # 拒判（进待补证据）

#: 算子类型。
OPERATOR_DETERMINISTIC = "deterministic"      # 确定性要素与运算
OPERATOR_SEMANTIC = "semantic"                # 语义（polarity/time_order）
OPERATOR_FIELD_DEPENDENT = "field_dependent"  # 依赖结构化字段（缺字段拒判）
OPERATOR_THRESHOLD = "threshold"              # 要素缺失率超阈值拒判

#: 条款 → 算子类型（照 Task 10 条款表的可判定性）。
RULE_OPERATOR: dict[str, str] = {
    "R1": OPERATOR_DETERMINISTIC,
    "R2": OPERATOR_SEMANTIC,
    "R3": OPERATOR_DETERMINISTIC,
    "R4": OPERATOR_DETERMINISTIC,
    "R5": OPERATOR_FIELD_DEPENDENT,
    "R6": OPERATOR_DETERMINISTIC,
    "R7": OPERATOR_DETERMINISTIC,
    "R8": OPERATOR_FIELD_DEPENDENT,
    "R9": OPERATOR_SEMANTIC,
    "R10": OPERATOR_THRESHOLD,
}

#: 拒判类条款（缺字段 / 超阈值）——它们的「正例」是正确拒判进待补证据。
REFUSAL_RULES = ("R5", "R8", "R10")


@dataclass(frozen=True)
class VerdictResult:
    """一条条款的三态判定结果。"""

    rule_id: str  # 命中条款 ID
    verdict: str  # hit | non_hit | undecidable
    operator_type: str  # deterministic | semantic | field_dependent | threshold
    evidence_sentence: str = ""  # 原文证据句（逐字不改写；不命中为空）
    refuse_reason: str = ""  # 拒判原因（undecidable 时非空）

    @property
    def is_hit(self) -> bool:
        return self.verdict == VERDICT_HIT

    @property
    def is_undecidable(self) -> bool:
        return self.verdict == VERDICT_UNDECIDABLE


@dataclass(frozen=True)
class EventVerdict:
    """一条事件的完整判定（R1–R10 逐条三态）。"""

    incident_no: str
    results: tuple[VerdictResult, ...]

    def hit_rules(self) -> tuple[str, ...]:
        """命中的条款 ID（命中条款清单）。"""

        return tuple(r.rule_id for r in self.results if r.is_hit)

    def undecidable_rules(self) -> tuple[str, ...]:
        """拒判的条款 ID。"""

        return tuple(r.rule_id for r in self.results if r.is_undecidable)

    def pending_evidence(self) -> tuple[VerdictResult, ...]:
        """拒判结果 → 待补证据清单（拒判是正常结果，不丢）。"""

        return tuple(r for r in self.results if r.is_undecidable)

    def by_rule(self, rule_id: str) -> VerdictResult | None:
        return next((r for r in self.results if r.rule_id == rule_id), None)


class VerdictEngine:
    """三态判定算子引擎：消费 EventExtraction，逐条产出判定。"""

    def __init__(self, extraction: EventExtraction) -> None:
        self._extraction = extraction

    def verdict_for_rule(self, rule_id: str) -> VerdictResult:
        """对单条条款产出三态判定（按算子类型分派）。"""

        extraction = self._extraction
        operator = RULE_OPERATOR.get(rule_id)
        if operator is None:
            raise ValueError(f"未知条款 ID：{rule_id}（R1–R10 之外无判定算子）")

        # 事件级拒判（R10：经过为空 / 无域词 / 要素缺失超阈值）→ 全条款拒判
        if extraction.signal == "undecidable":
            return VerdictResult(
                rule_id=rule_id,
                verdict=VERDICT_UNDECIDABLE,
                operator_type=operator,
                evidence_sentence="",
                refuse_reason=extraction.undecidable_reason
                or f"事件信息不足，拒判进待补证据（R10，缺失率阈值 {R10_MISSING_RATIO_THRESHOLD:.0%}）",
            )

        # 语义算子（R2/R9）：接 Task 20 polarity/time_order
        if operator == OPERATOR_SEMANTIC:
            return self._semantic_verdict(rule_id)

        # 违反因素 → 命中（确定性算子 R1/R3/R4/R6/R7）
        factor = next((f for f in extraction.factors if f.rule_id == rule_id), None)
        if factor is not None:
            return VerdictResult(
                rule_id=rule_id,
                verdict=VERDICT_HIT,
                operator_type=operator,
                evidence_sentence=factor.evidence_sentence,
            )

        # 拒判路径（R5/R8 依赖字段）：待补证据触发 → 拒判
        if operator == OPERATOR_FIELD_DEPENDENT:
            pending = next((p for p in extraction.pending if p.rule_id == rule_id), None)
            if pending is not None:
                return VerdictResult(
                    rule_id=rule_id,
                    verdict=VERDICT_UNDECIDABLE,
                    operator_type=operator,
                    evidence_sentence=pending.evidence_sentence,
                    refuse_reason=pending.reason,
                )
            # 域未触发或无拒判触发词 → 不命中
            return VerdictResult(rule_id=rule_id, verdict=VERDICT_NON_HIT, operator_type=operator)

        # 阈值算子（R10）：事件可判（signal 非 undecidable）→ 不命中
        if operator == OPERATOR_THRESHOLD:
            return VerdictResult(rule_id=rule_id, verdict=VERDICT_NON_HIT, operator_type=operator)

        # 确定性算子无违反因素 → 不命中
        return VerdictResult(rule_id=rule_id, verdict=VERDICT_NON_HIT, operator_type=operator)

    def _semantic_verdict(self, rule_id: str) -> VerdictResult:
        """R2/R9 语义判定：确定性要素检出优先，judge_rX 区分候选/含糊/域外。

        三层口径（宁可拒判不可误判）：

        1. **抽取因素命中**（Task 6 要素与运算检出 R2/R9 违反，因素携带
           Task 20 的 polarity/time_order）→ 命中；
        2. 无确定性因素但 `judge_rX` 语义候选命中 → **需模型辅助复核**，
           文件通道（模型未接入）下不自动定性，拒判进待补证据；
        3. `judge_rX` hit=None：域外 → 不命中；域内含糊 → 拒判。
        """

        narrative = self._extraction.narrative
        factor = next(
            (f for f in self._extraction.factors if f.rule_id == rule_id), None
        )
        if factor is not None:
            return VerdictResult(rule_id, VERDICT_HIT, OPERATOR_SEMANTIC, factor.evidence_sentence)

        sv = judge_r2(narrative) if rule_id == "R2" else judge_r9(narrative)
        if sv.hit is True:
            return VerdictResult(
                rule_id,
                VERDICT_UNDECIDABLE,
                OPERATOR_SEMANTIC,
                sv.evidence_sentence,
                "语义候选命中但无确定性要素佐证，需模型辅助复核；文件通道下拒判进待补证据，不自动定性",
            )
        if sv.hit is False:
            return VerdictResult(rule_id, VERDICT_NON_HIT, OPERATOR_SEMANTIC, sv.evidence_sentence)

        # hit=None：域词未触发 → 不命中；域内含糊 → 拒判
        domain_words = R2_DOMAIN_WORDS if rule_id == "R2" else R9_DOMAIN_WORDS
        if not any(word in narrative for word in domain_words):
            return VerdictResult(rule_id, VERDICT_NON_HIT, OPERATOR_SEMANTIC, "")
        return VerdictResult(
            rule_id, VERDICT_UNDECIDABLE, OPERATOR_SEMANTIC, sv.evidence_sentence, sv.reason
        )

    def verdict_all(self) -> EventVerdict:
        """对 R1–R10 逐条产出判定。"""

        results = tuple(self.verdict_for_rule(rule_id) for rule_id in RULE_OPERATOR)
        return EventVerdict(incident_no=self._extraction.incident_no, results=results)


def verdict_event(extraction: EventExtraction) -> EventVerdict:
    """一条事件的三态判定（R1–R10 逐条）。"""

    return VerdictEngine(extraction).verdict_all()


def verdict_events(extractions: Sequence[EventExtraction]) -> list[EventVerdict]:
    """一整批事件的三态判定（Task 33 金标准评测消费）。"""

    return [verdict_event(extraction) for extraction in extractions]


def event_verdict_status(event_verdict: EventVerdict) -> VerdictStatus:
    """把整条事件的逐条判定聚合成事件级 VerdictStatus（Task 31/33 消费）。

    * 任一条款命中 → `MATCHED`；
    * 否则事件拒判（无命中且有待补证据 / 全拒判）→ `UNDECIDABLE`；
    * 否则（有内容但匹配不到 R1–R9）→ `NO_BASIS`（Task 31 待确认）。
    """

    if event_verdict.hit_rules():
        return VerdictStatus.MATCHED
    if event_verdict.pending_evidence():
        return VerdictStatus.UNDECIDABLE
    return VerdictStatus.NO_BASIS
