"""无依据即待确认分支 + 写回闸门（M2 · 核心差异化 · Task 31）。

模型给出的模式族若**匹配不到 R1–R9 任一条款**，必须标「待确认」并给出
最接近的候选条款（按因素相似度排序）供人工判读；**待确认族不进入写回
队列，状态停在 draft**（与 Task 12 状态机联动：draft 只能经人工 submit_for_review
推进，机器输出不得自动定性）。防止「模型说是什么就是什么」。

判定口径：

* **有依据（basis）**：族因素里至少一个是 R1–R9 的条款 ID，或恰等于某条款
  的因素名（精确对应）→ 可经人工复核推进（draft → pending_review）。
* **待确认（pending_confirmation）**：没有任何精确对应 → 标待确认，按
  **因素相似度**（条款域词在族因素文本里的命中数）给出候选条款排序 +
  理由 + 建议人工判读问题；状态停在 draft，**不进写回队列**。

写回闸门 `writeback_queue`：只放行有依据的族；待确认族被拦下（不进队列、
状态 draft）。待确认清单 `pending_confirmation_list` 落盘：族 id、候选条款、
因素列表、建议人工判读问题。

与 Task 30 `event_verdict_status` 的 `NO_BASIS` 同源：有内容但匹配不到
R1–R9 → 待确认，不自动定性、不写回。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .extraction import FACTOR_DEFS, FactorDef
from .rules import RULES
from .state import PatternState

#: 判定状态。
STATUS_BASIS = "basis"                        # 有依据（精确对应条款）
STATUS_PENDING_CONFIRMATION = "pending_confirmation"  # 待确认（匹配不到 R1–R9）

#: 候选条款默认取前 N 个（按因素相似度）。
DEFAULT_TOP_CANDIDATES = 3


@dataclass(frozen=True)
class ProposedFamily:
    """模型给出的一个模式族（因素未必有依据条款）。"""

    family_id: str
    factors: tuple[str, ...]
    event_ids: tuple[str, ...] = ()
    source: str = "model"  # model | cluster


@dataclass(frozen=True)
class CandidateClause:
    """候选条款（按因素相似度排序）。"""

    rule_id: str
    factor: str
    similarity: int  # 条款域词在族因素文本里的命中数
    reason: str


@dataclass(frozen=True)
class NoBasisVerdict:
    """一个模式族的依据判定结果。"""

    family_id: str
    has_basis: bool
    status: str  # basis | pending_confirmation
    matched_rule: str | None  # 有依据时命中的条款 ID
    candidates: tuple[CandidateClause, ...]  # 待确认时的候选条款排序
    reason: str
    suggested_questions: tuple[str, ...]  # 建议人工判读问题
    state: str  # PatternState 值：draft（待确认）| pending_review（有依据待复核）


def _factor_name_index(registry: Sequence[FactorDef]) -> dict[str, str]:
    """因素名 → rule_id（精确对应判定用）。"""

    return {definition.factor: definition.rule_id for definition in registry}


class NoBasisGate:
    """无依据即待确认分支 + 写回闸门。"""

    def __init__(self, registry: Sequence[FactorDef] | None = None) -> None:
        defs = tuple(registry) if registry is not None else tuple(FACTOR_DEFS)
        self._registry: dict[str, FactorDef] = {d.rule_id: d for d in defs}
        self._factor_names = _factor_name_index(defs)

    # -- 依据判定 ------------------------------------------------------------

    def evaluate(self, family: ProposedFamily) -> NoBasisVerdict:
        """判定一个模式族是否有依据；无依据则给候选条款排序 + 待确认。"""

        # 精确对应：条款 ID 或因素名
        matched_rule: str | None = None
        for factor in family.factors:
            if factor in self._registry:
                matched_rule = factor
                break
            if factor in self._factor_names:
                matched_rule = self._factor_names[factor]
                break

        if matched_rule is not None:
            rule = RULES.get(matched_rule) if matched_rule in RULES else None
            return NoBasisVerdict(
                family_id=family.family_id,
                has_basis=True,
                status=STATUS_BASIS,
                matched_rule=matched_rule,
                candidates=(),
                reason=f"族因素精确对应条款 {matched_rule}"
                + (f"（{rule.name}）" if rule else ""),
                suggested_questions=(),
                # 有依据：可经人工复核推进（draft → pending_review），不自动写回
                state=PatternState.PENDING_REVIEW.value,
            )

        # 无精确对应 → 待确认 + 候选条款（按因素相似度）
        candidates = self._rank_candidates(family.factors)
        top = candidates[0] if candidates else None
        questions = self._suggest_questions(family, candidates)
        return NoBasisVerdict(
            family_id=family.family_id,
            has_basis=False,
            status=STATUS_PENDING_CONFIRMATION,
            matched_rule=None,
            candidates=candidates,
            reason="匹配不到 R1–R9 任一条款，标待确认、不自动定性、不写回"
            + (f"；最接近候选 {top.rule_id}（{top.factor}，相似度 {top.similarity}）" if top else ""),
            suggested_questions=questions,
            # 待确认：状态停在 draft（机器输出不得自动推进）
            state=PatternState.DRAFT.value,
        )

    def _rank_candidates(self, factors: Sequence[str]) -> tuple[CandidateClause, ...]:
        """按因素相似度（条款域词命中数）排序候选条款，平票按 rule_id。"""

        text = " ".join(factors)
        scored: list[tuple[int, str, FactorDef]] = []
        for rule_id, definition in self._registry.items():
            hits = sum(1 for word in definition.domain_words if word in text)
            if definition.factor in text:
                hits += 1
            scored.append((hits, rule_id, definition))
        # 相似度降序、rule_id 升序（确定性）
        scored.sort(key=lambda item: (-item[0], item[1]))
        return tuple(
            CandidateClause(
                rule_id=rule_id,
                factor=definition.factor,
                similarity=hits,
                reason=f"域词命中 {hits} 处" + (f"（含因素名「{definition.factor}」）" if hits else ""),
            )
            for hits, rule_id, definition in scored[:DEFAULT_TOP_CANDIDATES]
            if hits > 0
        )

    def _suggest_questions(
        self, family: ProposedFamily, candidates: Sequence[CandidateClause]
    ) -> tuple[str, ...]:
        """建议人工判读问题（确定性生成，供待确认清单落盘）。"""

        questions = [
            f"模式族 {family.family_id}（因素：{'、'.join(family.factors) or '（空）'}）"
            f"是否对应某条 R1–R9 条款？"
        ]
        if candidates:
            top = candidates[0]
            questions.append(
                f"最接近的候选条款是 {top.rule_id}（{top.factor}，相似度 {top.similarity}），"
                f"请人工确认归属或补充依据。"
            )
        questions.append("若确无依据，请归入新模式族（待确认，不写回）或退回补证据。")
        return tuple(questions)

    # -- 写回闸门 + 待确认清单 ------------------------------------------------

    def writeback_queue(self, families: Sequence[ProposedFamily]) -> tuple[str, ...]:
        """写回闸门：只放行有依据的族；待确认族被拦下（不进队列、状态 draft）。"""

        return tuple(
            family.family_id
            for family in families
            if self.evaluate(family).has_basis
        )

    def pending_confirmation_list(self, families: Sequence[ProposedFamily]) -> list[dict]:
        """待确认清单落盘：族 id、候选条款、因素列表、建议人工判读问题。"""

        entries: list[dict] = []
        for family in families:
            verdict = self.evaluate(family)
            if verdict.has_basis:
                continue
            entries.append(
                {
                    "family_id": verdict.family_id,
                    "factors": list(family.factors),
                    "status": verdict.status,
                    "state": verdict.state,
                    "candidates": [
                        {"rule_id": c.rule_id, "factor": c.factor, "similarity": c.similarity}
                        for c in verdict.candidates
                    ],
                    "suggested_questions": list(verdict.suggested_questions),
                    "reason": verdict.reason,
                }
            )
        return entries
