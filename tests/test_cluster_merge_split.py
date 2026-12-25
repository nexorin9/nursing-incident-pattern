"""合并/拆分建议 + 人工确认门验收（Task 28 · 核心差异化 M3）。

覆盖：建议生成（合并并集证据 / 拆分簇内相似度证据，默认 pending 只进待
办）、确认后应用（结构改变 + 审计留痕）、未经确认回滚（apply pending 被
拒、结构不变）、建议有效性（合并不得空簇/单点孤儿，拆分不得无事件子簇/
孤儿因素）、确认门状态机（无效不可确认、驳回不可应用、不可重复应用）。

「机器只提案，合并/拆分由人拍板」——与状态机「状态只由人工动作推进」同纪律。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.cluster_merge_split import (
    STATUS_APPLIED,
    STATUS_CONFIRMED,
    STATUS_PENDING,
    STATUS_REJECTED,
    ClusterBoard,
    Proposal,
    ProposalGateError,
)
from nursing_incident_pattern.clustering import FactorCluster, FactorCooccurrenceGraph


def _cluster(cid: str, factors: tuple[str, ...], events: tuple[str, ...]) -> FactorCluster:
    return FactorCluster(
        cluster_id=cid,
        factors=factors,
        event_ids=events,
        event_overlap={event: len(factors) for event in events},
    )


def _board_with_graph() -> tuple[ClusterBoard, FactorCooccurrenceGraph]:
    """三簇 + 图（拆分子簇事件归属用）。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E1", ["R1", "R2"])
    graph.add_event("E2", ["R1", "R2"])
    graph.add_event("E3", ["R3"])
    graph.add_event("E4", ["R4", "R5"])
    graph.add_event("E5", ["R4", "R5"])
    clusters = {
        "C1": _cluster("C1", ("R1", "R2"), ("E1", "E2")),
        "C2": _cluster("C2", ("R3",), ("E3",)),
        "C3": _cluster("C3", ("R4", "R5"), ("E4", "E5")),
    }
    return ClusterBoard(clusters, graph=graph), graph


# -- 建议生成（默认 pending，只进待办）--------------------------------------


def test_propose_merge_default_pending_with_union_evidence():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    assert proposal.kind == "merge"
    assert proposal.status == STATUS_PENDING, "建议默认只进待办"
    assert proposal.valid is True
    # 并集证据
    assert proposal.evidence["union_factors"] == ("R1", "R2", "R3")
    assert proposal.evidence["union_event_count"] == 3
    assert proposal.evidence["factors_a"] == ("R1", "R2")
    assert proposal.evidence["factors_b"] == ("R3",)
    # 待办清单可见
    assert proposal in board.pending_proposals()
    # 生成建议**不改变结构**
    assert board.cluster_ids() == ("C1", "C2", "C3")


def test_propose_split_default_pending_with_similarity_evidence():
    board, _ = _board_with_graph()
    proposal = board.propose_split("C1", [("R1",), ("R2",)])
    assert proposal.kind == "split"
    assert proposal.status == STATUS_PENDING
    assert proposal.valid is True
    # 簇内相似度证据 + 子分组事件计数
    assert proposal.evidence["original_factors"] == ("R1", "R2")
    assert proposal.evidence["sub_groups"] == [["R1"], ["R2"]]
    assert proposal.evidence["sub_group_event_counts"]["R1"] == 2  # E1,E2 含 R1
    assert "within_cluster_similarity" in proposal.evidence
    assert board.cluster_ids() == ("C1", "C2", "C3"), "建议不改变结构"


# -- 确认后应用 + 审计留痕 ---------------------------------------------------


def test_apply_after_confirmation_changes_structure_and_audits():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    before = board.structure()

    board.confirm(proposal.proposal_id, actor="护理部主任", reason="R1-R3 同族")
    assert board.proposal(proposal.proposal_id).status == STATUS_CONFIRMED

    board.apply(proposal.proposal_id, actor="护理部主任")
    after = board.structure()
    # 结构改变：C1+C2 → MERGED，C3 不变
    assert "C1" not in after and "C2" not in after
    merged_id = "MERGED-C1-C2"
    assert merged_id in after
    assert tuple(after[merged_id]) == ("R1", "R2", "R3")
    assert tuple(after["C3"]) == ("R4", "R5")
    assert board.proposal(proposal.proposal_id).status == STATUS_APPLIED

    # 审计留痕：actor + 前后结构
    audit = board.audit_trail()
    assert len(audit) == 1
    assert audit[0]["proposal_id"] == proposal.proposal_id
    assert audit[0]["actor"] == "护理部主任"
    assert audit[0]["kind"] == "merge"
    assert "C1" in audit[0]["before"] and merged_id in audit[0]["after"]


def test_apply_split_after_confirmation():
    board, _ = _board_with_graph()
    proposal = board.propose_split("C1", [("R1",), ("R2",)])
    board.confirm(proposal.proposal_id, actor="护士长")
    board.apply(proposal.proposal_id, actor="护士长")
    after = board.structure()
    assert "C1" not in after
    split_ids = [cid for cid in after if cid.startswith("SPLIT-C1")]
    assert len(split_ids) == 2, "拆出两个子簇"
    # 子簇事件归属（有图）：R1 子簇含 E1,E2；R2 子簇含 E1,E2
    assert board.audit_trail()[0]["kind"] == "split"


# -- 未经确认回滚（结构不变）------------------------------------------------


def test_apply_unconfirmed_rejected_structure_unchanged():
    """apply 一个 pending（未确认）建议 → 拒绝，结构不变（回滚）。"""

    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    before = board.structure()
    with pytest.raises(ProposalGateError):
        board.apply(proposal.proposal_id, actor="某人")
    assert board.structure() == before, "未确认建议不得改变结构"
    assert board.proposal(proposal.proposal_id).status == STATUS_PENDING
    assert board.audit_trail() == (), "未应用不落审计"


def test_rejected_proposal_cannot_apply():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    board.reject(proposal.proposal_id, actor="护士长", reason="证据不足")
    assert board.proposal(proposal.proposal_id).status == STATUS_REJECTED
    with pytest.raises(ProposalGateError):
        board.apply(proposal.proposal_id, actor="护士长")
    assert board.cluster_ids() == ("C1", "C2", "C3")


def test_cannot_apply_twice():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    board.confirm(proposal.proposal_id, actor="主任")
    board.apply(proposal.proposal_id, actor="主任")
    with pytest.raises(ProposalGateError):
        board.apply(proposal.proposal_id, actor="主任")


def test_confirm_non_pending_raises():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    board.confirm(proposal.proposal_id, actor="主任")
    with pytest.raises(ProposalGateError):
        board.confirm(proposal.proposal_id, actor="主任")  # 已 confirmed


# -- 建议有效性 --------------------------------------------------------------


def test_merge_self_rejected():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C1")
    assert proposal.valid is False
    assert "自身" in proposal.invalid_reason


def test_merge_empty_cluster_rejected():
    board, _ = _board_with_graph()
    board._clusters["C0"] = _cluster("C0", (), ())  # 空簇
    proposal = board.propose_merge("C0", "C1")
    assert proposal.valid is False
    assert "空簇" in proposal.invalid_reason


def test_merge_singleton_orphan_rejected():
    """合并结果仅 1 个因素（单点孤儿簇）→ 无效。"""

    board = ClusterBoard(
        {
            "CA": _cluster("CA", ("R1",), ("E1",)),
            "CB": _cluster("CB", ("R1",), ("E2",)),
        },
        graph=None,
    )
    proposal = board.propose_merge("CA", "CB")
    assert proposal.valid is False
    assert "单点孤儿" in proposal.invalid_reason


def test_invalid_merge_cannot_confirm():
    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C1")  # 无效（自并）
    with pytest.raises(ProposalGateError):
        board.confirm(proposal.proposal_id, actor="主任")


def test_split_fewer_than_two_groups_rejected():
    board, _ = _board_with_graph()
    proposal = board.propose_split("C1", [("R1", "R2")])  # 只一组
    assert proposal.valid is False
    assert "至少两个" in proposal.invalid_reason


def test_split_orphan_factor_rejected():
    """子分组未覆盖原簇全部因素（孤儿因素）→ 无效。"""

    board = ClusterBoard({"CB": _cluster("CB", ("R1", "R2", "R3"), ("E1", "E2", "E3"))}, graph=None)
    proposal = board.propose_split("CB", [("R1",), ("R2",)])  # 漏了 R3 → 孤儿因素
    assert proposal.valid is False
    assert "孤儿因素" in proposal.invalid_reason
    assert "R3" in proposal.invalid_reason


def test_split_extra_factor_rejected():
    """子分组含原簇外因素（越界）→ 无效。"""

    board, _ = _board_with_graph()
    proposal = board.propose_split("C1", [("R1",), ("R2", "R9")])  # R9 越界
    assert proposal.valid is False
    assert "越界因素" in proposal.invalid_reason or "恰覆盖" in proposal.invalid_reason


def test_split_no_event_subcluster_rejected():
    """拆产生无事件的子簇（有图精确判定）→ 无效。"""

    graph = FactorCooccurrenceGraph()
    graph.add_event("E1", ["R1", "R2"])  # R3 无事件
    board = ClusterBoard({"C1": _cluster("C1", ("R1", "R2", "R3"), ("E1",))}, graph=graph)
    proposal = board.propose_split("C1", [("R1", "R2"), ("R3",)])  # R3 子簇无事件
    assert proposal.valid is False
    assert "无事件" in proposal.invalid_reason


def test_split_empty_group_rejected():
    board, _ = _board_with_graph()
    proposal = board.propose_split("C1", [("R1",), ()])
    assert proposal.valid is False
    assert "空" in proposal.invalid_reason


# -- 门状态机与确定性 --------------------------------------------------------


def test_gate_state_machine_transitions():
    """pending → confirmed → applied；pending → rejected；非法跃迁拒绝。"""

    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    assert proposal.status == STATUS_PENDING
    board.confirm(proposal.proposal_id, actor="a")
    assert board.proposal(proposal.proposal_id).status == STATUS_CONFIRMED
    board.apply(proposal.proposal_id, actor="a")
    assert board.proposal(proposal.proposal_id).status == STATUS_APPLIED


def test_unknown_proposal_raises():
    board, _ = _board_with_graph()
    with pytest.raises(ProposalGateError):
        board.proposal("NOPE")
    with pytest.raises(ProposalGateError):
        board.confirm("NOPE", actor="a")


def test_proposal_ids_deterministic():
    board1, _ = _board_with_graph()
    board2, _ = _board_with_graph()
    p1 = board1.propose_merge("C1", "C2")
    p2 = board2.propose_merge("C1", "C2")
    assert p1.proposal_id == p2.proposal_id
    s1 = board1.propose_split("C3", [("R4",), ("R5",)])
    s2 = board2.propose_split("C3", [("R4",), ("R5",)])
    assert s1.proposal_id == s2.proposal_id
    assert s1.proposal_id != p1.proposal_id  # merge/split 前缀不同


def test_merge_apply_preserves_event_union():
    """应用合并后事件集为两簇并集（不丢事件）。"""

    board, _ = _board_with_graph()
    proposal = board.propose_merge("C1", "C2")
    board.confirm(proposal.proposal_id, actor="主任")
    board.apply(proposal.proposal_id, actor="主任")
    merged = board._clusters["MERGED-C1-C2"]
    assert set(merged.event_ids) == {"E1", "E2", "E3"}
    assert set(merged.factors) == {"R1", "R2", "R3"}
