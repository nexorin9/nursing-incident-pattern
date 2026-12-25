"""无依据即待确认分支 + 写回闸门验收（Task 31 · 核心差异化 M2）。

覆盖：匹配不到 R1–R9 的模式族标待确认（状态停 draft）、候选条款按因素
相似度排序且可复现、待确认族被写回闸门拦下（不进队列）、有依据族（精确
条款 ID / 因素名）放行、待确认清单落盘字段、与 Task 12 状态机联动
（draft 不得机器自动推进）。防止「模型说是什么就是什么」。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.no_basis import (
    STATUS_BASIS,
    STATUS_PENDING_CONFIRMATION,
    CandidateClause,
    NoBasisGate,
    ProposedFamily,
)
from nursing_incident_pattern.state import LEGAL_TRANSITIONS, PatternState


@pytest.fixture
def gate() -> NoBasisGate:
    return NoBasisGate()


# 待确认族：自由文本因素，无精确条款对应（域词重叠只给候选，不自动定性）
NO_BASIS_FAMILY = ProposedFamily(
    family_id="F-nobasis",
    factors=("腕带查对 身份核实 床号核对",),  # R1 域词重叠高但无精确对应
    event_ids=("E1", "E2"),
    source="model",
)
# 有依据族：精确条款 ID
BASIS_BY_ID_FAMILY = ProposedFamily(family_id="F-basis-id", factors=("R1", "R3"), source="model")
# 有依据族：精确因素名
BASIS_BY_NAME_FAMILY = ProposedFamily(family_id="F-basis-name", factors=("身份查对方式",), source="model")
# 混合族：一个精确对应 + 一个未登记因素
MIXED_FAMILY = ProposedFamily(family_id="F-mixed", factors=("R5", "腕带未复挂"), source="model")


# -- 无匹配标待确认 ----------------------------------------------------------


def test_no_match_marked_pending_confirmation(gate):
    """匹配不到 R1–R9 → 标待确认，状态停 draft，不自动定性。"""

    verdict = gate.evaluate(NO_BASIS_FAMILY)
    assert verdict.has_basis is False
    assert verdict.status == STATUS_PENDING_CONFIRMATION
    assert verdict.matched_rule is None
    assert verdict.state == PatternState.DRAFT.value, "待确认族状态停 draft"
    assert "匹配不到" in verdict.reason or "待确认" in verdict.reason


def test_no_basis_state_stays_draft_not_auto_advanced(gate):
    """待确认族状态停在 draft——机器输出不得自动推进（Task 12 状态机联动）。"""

    verdict = gate.evaluate(NO_BASIS_FAMILY)
    # draft 只能经人工 submit_for_review 推进；门控不自动改状态
    assert verdict.state == PatternState.DRAFT.value
    assert PatternState.DRAFT in LEGAL_TRANSITIONS
    # draft → pending_review 是人工动作（submit_for_review），机器待确认族不自动走
    assert verdict.status != STATUS_BASIS


# -- 候选条款按因素相似度排序 + 可复现 --------------------------------------


def test_candidates_ranked_by_factor_similarity(gate):
    """无依据族给候选条款排序（域词命中数）：R1 域词重叠最高排第一。"""

    verdict = gate.evaluate(NO_BASIS_FAMILY)
    assert verdict.candidates, "待确认族须给候选条款"
    # 候选按相似度降序
    similarities = [c.similarity for c in verdict.candidates]
    assert similarities == sorted(similarities, reverse=True)
    # R1（查对/身份/腕带/床号 多词命中）排最前
    assert verdict.candidates[0].rule_id == "R1"
    for candidate in verdict.candidates:
        assert candidate.factor  # 候选带条款因素名
        assert candidate.reason


def test_candidate_ranking_reproducible(gate):
    """候选条款排序可复现（同输入两次排序全等，平票按 rule_id 确定性）。"""

    first = gate.evaluate(NO_BASIS_FAMILY)
    second = gate.evaluate(NO_BASIS_FAMILY)
    assert [(c.rule_id, c.similarity) for c in first.candidates] == [
        (c.rule_id, c.similarity) for c in second.candidates
    ]


def test_candidates_only_for_no_basis(gate):
    """有依据族不给候选（已精确对应条款）。"""

    verdict = gate.evaluate(BASIS_BY_ID_FAMILY)
    assert verdict.candidates == ()


def test_suggested_questions_present(gate):
    """待确认族给建议人工判读问题。"""

    verdict = gate.evaluate(NO_BASIS_FAMILY)
    assert verdict.suggested_questions
    assert any("R1" in q or "候选" in q for q in verdict.suggested_questions)
    assert any("待确认" in q or "补" in q or "新模式族" in q for q in verdict.suggested_questions)


# -- 有依据族（精确对应）----------------------------------------------------


def test_basis_by_rule_id(gate):
    """族因素含精确条款 ID → 有依据，状态 pending_review（待人工复核）。"""

    verdict = gate.evaluate(BASIS_BY_ID_FAMILY)
    assert verdict.has_basis is True
    assert verdict.status == STATUS_BASIS
    assert verdict.matched_rule == "R1"
    assert verdict.state == PatternState.PENDING_REVIEW.value


def test_basis_by_factor_name(gate):
    """族因素恰等于条款因素名 → 有依据。"""

    verdict = gate.evaluate(BASIS_BY_NAME_FAMILY)
    assert verdict.has_basis is True
    assert verdict.matched_rule == "R1"


def test_mixed_family_basis_via_match(gate):
    """混合族：一个精确对应即有依据（未登记因素不阻断）。"""

    verdict = gate.evaluate(MIXED_FAMILY)
    assert verdict.has_basis is True
    assert verdict.matched_rule == "R5"


# -- 写回闸门：待确认族被拦下 ------------------------------------------------


def test_writeback_gate_blocks_pending_confirmation(gate):
    """待确认族不进写回队列；有依据族放行。"""

    queue = gate.writeback_queue([BASIS_BY_ID_FAMILY, NO_BASIS_FAMILY, BASIS_BY_NAME_FAMILY])
    assert "F-basis-id" in queue
    assert "F-basis-name" in queue
    assert "F-nobasis" not in queue, "待确认族被写回闸门拦下"


def test_pending_confirmation_not_in_writeback_queue(gate):
    """单独断言：待确认族未出现在写回队列。"""

    queue = gate.writeback_queue([NO_BASIS_FAMILY])
    assert queue == (), "唯一待确认族 → 写回队列为空"


def test_writeback_queue_only_basis(gate):
    """写回队列只含有依据族（仍需人工确认后才真正写回，Task 12/28）。"""

    families = [BASIS_BY_ID_FAMILY, NO_BASIS_FAMILY, MIXED_FAMILY]
    queue = gate.writeback_queue(families)
    assert set(queue) == {"F-basis-id", "F-mixed"}


# -- 待确认清单落盘 ----------------------------------------------------------


def test_pending_confirmation_list_fields(gate):
    """待确认清单：族 id、候选条款、因素列表、建议人工判读问题、状态 draft。"""

    entries = gate.pending_confirmation_list([BASIS_BY_ID_FAMILY, NO_BASIS_FAMILY])
    assert len(entries) == 1, "只有待确认族进清单"
    entry = entries[0]
    assert entry["family_id"] == "F-nobasis"
    assert entry["factors"] == list(NO_BASIS_FAMILY.factors)
    assert entry["status"] == STATUS_PENDING_CONFIRMATION
    assert entry["state"] == PatternState.DRAFT.value
    assert entry["candidates"], "清单带候选条款"
    assert entry["suggested_questions"], "清单带建议人工判读问题"
    assert entry["reason"]


def test_pending_confirmation_list_excludes_basis(gate):
    """有依据族不进待确认清单。"""

    entries = gate.pending_confirmation_list([BASIS_BY_ID_FAMILY, BASIS_BY_NAME_FAMILY])
    assert entries == []


# -- 边界 --------------------------------------------------------------------


def test_empty_factors_no_basis(gate):
    """因素为空的族 → 无依据待确认（不猜）。"""

    verdict = gate.evaluate(ProposedFamily(family_id="F-empty", factors=()))
    assert verdict.has_basis is False
    assert verdict.status == STATUS_PENDING_CONFIRMATION
    assert verdict.state == PatternState.DRAFT.value


def test_evaluate_deterministic(gate):
    first = gate.evaluate(NO_BASIS_FAMILY)
    second = gate.evaluate(NO_BASIS_FAMILY)
    assert first.status == second.status
    assert first.matched_rule == second.matched_rule
    assert first.state == second.state
    assert [(c.rule_id, c.similarity) for c in first.candidates] == [
        (c.rule_id, c.similarity) for c in second.candidates
    ]
