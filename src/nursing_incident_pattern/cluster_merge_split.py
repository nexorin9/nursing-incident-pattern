"""合并/拆分建议 + 人工确认门（M3 · 核心差异化 · Task 28）。

聚类提案之后，簇的合并/拆分**只生成建议、不自动生效**——人工确认门：
建议默认进待办（pending），人工确认（confirmed）后才可应用（applied）；
**未经确认的建议不改变簇结构**（apply 一个 pending 建议直接拒绝）。

两类建议各带证据：

* **合并建议**（propose_merge）：给出两簇的**并集证据**——共享事件、因素
  重叠、并集因素/事件数；
* **拆分建议**（propose_split）：给出**簇内相似度证据**——子分组、各组
  事件数、原簇内聚相似度（拆分依据）。

建议有效性校验（Task 28 验收）：

* 合并：不得产生空簇（并集无事件）或单点孤儿簇（并集恰 1 因素 1 事件、
  无共现模式）；不得自并、不得并空簇。
* 拆分：不得产生无事件的子簇；子分组须恰覆盖原簇因素（不孤儿、不越界）；
  至少两子簇。

应用留痕：applied 建议落审计（proposal_id / kind / actor / 时间 / 前后
结构），只增不改。

「聚簇是提案、指派才是判定」的最后一环：机器只提案，**合并/拆分由人
拍板**——与状态机「状态只由人工动作推进」（Task 12）同纪律。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Sequence

from .clustering import FactorCluster

#: 建议状态。
STATUS_PENDING = "pending"      # 待办（默认，不改变结构）
STATUS_CONFIRMED = "confirmed"  # 人工已确认（可应用）
STATUS_REJECTED = "rejected"    # 人工驳回
STATUS_APPLIED = "applied"      # 已应用（结构已变 + 审计留痕）


class ProposalGateError(RuntimeError):
    """确认门拒绝操作（未确认/已驳回/已应用/无效建议试图应用）。"""


@dataclass(frozen=True)
class Proposal:
    """一条合并/拆分建议。"""

    proposal_id: str
    kind: str  # "merge" | "split"
    targets: tuple[str, ...]  # 合并=(id_a, id_b)；拆分=(id,)
    groups: tuple[tuple[str, ...], ...]  # 拆分的子分组；合并=()
    evidence: dict = field(default_factory=dict)
    valid: bool = True
    invalid_reason: str = ""
    status: str = STATUS_PENDING


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class ClusterBoard:
    """簇结构 + 合并/拆分建议 + 人工确认门 + 审计留痕。"""

    def __init__(
        self,
        clusters: dict[str, FactorCluster],
        graph=None,
    ) -> None:
        self._clusters: dict[str, FactorCluster] = dict(clusters)
        self._graph = graph  # FactorCooccurrenceGraph（拆分子簇事件计数用）
        self._proposals: dict[str, Proposal] = {}
        self._audit: list[dict] = []
        self._counter = 0

    # -- 结构读取 ------------------------------------------------------------

    def cluster_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._clusters))

    def structure(self) -> dict[str, tuple[str, ...]]:
        """当前簇结构 {簇 id: 因素元组}（未确认建议不改变它）。"""

        return {cid: tuple(sorted(c.factors)) for cid, c in self._clusters.items()}

    def proposal(self, proposal_id: str) -> Proposal:
        try:
            return self._proposals[proposal_id]
        except KeyError as exc:
            raise ProposalGateError(f"未知建议：{proposal_id}") from exc

    def pending_proposals(self) -> tuple[Proposal, ...]:
        """待办建议（pending）——默认只进待办，不改变结构。"""

        return tuple(p for p in self._proposals.values() if p.status == STATUS_PENDING)

    def audit_trail(self) -> tuple[dict, ...]:
        return tuple(self._audit)

    # -- 建议生成（默认 pending）--------------------------------------------

    def _next_id(self, kind: str) -> str:
        self._counter += 1
        return f"{'MRG' if kind == 'merge' else 'SPL'}-{self._counter:03d}"

    def propose_merge(self, id_a: str, id_b: str) -> Proposal:
        """生成合并建议（并集证据 + 有效性校验）。默认 pending。"""

        invalid = ""
        evidence: dict = {}
        if id_a == id_b:
            invalid = "不能与自身合并"
        elif id_a not in self._clusters or id_b not in self._clusters:
            invalid = "目标簇不存在"
        else:
            cluster_a = self._clusters[id_a]
            cluster_b = self._clusters[id_b]
            union_factors = set(cluster_a.factors) | set(cluster_b.factors)
            union_events = set(cluster_a.event_ids) | set(cluster_b.event_ids)
            shared_events = set(cluster_a.event_ids) & set(cluster_b.event_ids)
            evidence = {
                "cluster_a": id_a,
                "cluster_b": id_b,
                "factors_a": tuple(sorted(cluster_a.factors)),
                "factors_b": tuple(sorted(cluster_b.factors)),
                "shared_events": tuple(sorted(shared_events)),
                "union_factors": tuple(sorted(union_factors)),
                "union_event_count": len(union_events),
                "factor_overlap": len(set(cluster_a.factors) & set(cluster_b.factors)),
            }
            if not cluster_a.factors or not cluster_b.factors:
                invalid = "空簇（无因素）不可合并"
            elif not union_events:
                invalid = "合并后将产生空簇（无事件）"
            elif len(union_factors) == 1:
                invalid = "合并结果是单点孤儿簇（仅 1 个因素，无共现模式）"

        proposal = Proposal(
            proposal_id=self._next_id("merge"),
            kind="merge",
            targets=(id_a, id_b),
            groups=(),
            evidence=evidence,
            valid=not invalid,
            invalid_reason=invalid,
            status=STATUS_PENDING,
        )
        self._proposals[proposal.proposal_id] = proposal
        return proposal

    def propose_split(self, id: str, groups: Sequence[Sequence[str]]) -> Proposal:
        """生成拆分建议（簇内相似度证据 + 有效性校验）。默认 pending。"""

        groups_tuple = tuple(tuple(sorted(g)) for g in groups)
        invalid = ""
        evidence: dict = {}
        if id not in self._clusters:
            invalid = "待拆分簇不存在"
        else:
            cluster = self._clusters[id]
            all_factors = set(cluster.factors)
            grouped = {f for g in groups_tuple for f in g}
            sub_event_counts = {
                " / ".join(g): self._subgroup_event_count(g, cluster) for g in groups_tuple
            }
            evidence = {
                "cluster_id": id,
                "original_factors": tuple(sorted(all_factors)),
                "original_event_count": len(cluster.event_ids),
                "sub_groups": [list(g) for g in groups_tuple],
                "sub_group_event_counts": sub_event_counts,
                "within_cluster_similarity": self._within_similarity(cluster),
            }
            if len(groups_tuple) < 2:
                invalid = "拆分须产生至少两个子簇"
            elif any(not g for g in groups_tuple):
                invalid = "子分组不能为空"
            elif grouped != all_factors:
                orphan = all_factors - grouped
                extra = grouped - all_factors
                detail = []
                if orphan:
                    detail.append(f"孤儿因素 {sorted(orphan)}")
                if extra:
                    detail.append(f"越界因素 {sorted(extra)}")
                invalid = "子分组须恰覆盖原簇因素（" + "；".join(detail) + "）"
            elif self._graph is not None and any(count == 0 for count in sub_event_counts.values()):
                # 无图时无法精确判定子簇事件，跳过该项校验（有图才查无事件子簇）
                invalid = "拆产生无事件的子簇"

        proposal = Proposal(
            proposal_id=self._next_id("split"),
            kind="split",
            targets=(id,),
            groups=groups_tuple,
            evidence=evidence,
            valid=not invalid,
            invalid_reason=invalid,
            status=STATUS_PENDING,
        )
        self._proposals[proposal.proposal_id] = proposal
        return proposal

    def _subgroup_event_count(self, group: Sequence[str], parent: FactorCluster) -> int:
        """子分组的事件数（有图按因素事件集合并，无图回退父簇事件数）。"""

        if self._graph is not None:
            events: set[str] = set()
            for factor in group:
                events |= set(self._graph.factor_events(factor))
            return len(events)
        return len(parent.event_ids)

    def _within_similarity(self, cluster: FactorCluster) -> float:
        """簇内平均相似度（有图按 adjacency 平均，无图按因素数占比回退）。"""

        if self._graph is not None and len(cluster.factors) >= 2:
            adjacency = self._graph.adjacency()
            total = 0.0
            count = 0
            factors = sorted(cluster.factors)
            for i, a in enumerate(factors):
                for b in factors[i + 1 :]:
                    weight = adjacency.get(a, {}).get(b, 0.0)
                    if weight > 0:
                        total += weight
                        count += 1
            return round(total / count, 6) if count else 0.0
        return 0.0

    # -- 人工确认门 ----------------------------------------------------------

    def confirm(self, proposal_id: str, actor: str, reason: str = "") -> Proposal:
        """人工确认：pending → confirmed。只有 pending 可确认。"""

        proposal = self.proposal(proposal_id)
        if proposal.status != STATUS_PENDING:
            raise ProposalGateError(
                f"只有待办（pending）建议可确认，当前 {proposal.status}"
            )
        if not proposal.valid:
            raise ProposalGateError(f"无效建议不可确认：{proposal.invalid_reason}")
        confirmed = self._replace_status(proposal, STATUS_CONFIRMED, actor, reason)
        return confirmed

    def reject(self, proposal_id: str, actor: str, reason: str = "") -> Proposal:
        """人工驳回：pending → rejected。"""

        proposal = self.proposal(proposal_id)
        if proposal.status != STATUS_PENDING:
            raise ProposalGateError(f"只有待办（pending）建议可驳回，当前 {proposal.status}")
        return self._replace_status(proposal, STATUS_REJECTED, actor, reason)

    def apply(self, proposal_id: str, actor: str) -> bool:
        """应用建议：confirmed → applied，**只改已确认且有效的建议**。

        * pending（未确认）→ 拒绝（ProposalGateError），**结构不变**；
        * invalid（无效建议）→ 拒绝，结构不变；
        * applied / rejected → 拒绝（不可重复应用/复活）。
        应用后落审计（前后结构 + actor + 时间）。
        """

        proposal = self.proposal(proposal_id)
        if proposal.status == STATUS_PENDING:
            raise ProposalGateError("未经确认的建议不改变簇结构（请先 confirm）")
        if proposal.status == STATUS_REJECTED:
            raise ProposalGateError("已驳回的建议不可应用")
        if proposal.status == STATUS_APPLIED:
            raise ProposalGateError("建议已应用，不可重复应用")
        if not proposal.valid:
            raise ProposalGateError(f"无效建议不应用：{proposal.invalid_reason}")

        before = self.structure()
        if proposal.kind == "merge":
            self._apply_merge(proposal)
        else:
            self._apply_split(proposal)
        after = self.structure()

        applied = self._replace_status(proposal, STATUS_APPLIED, actor, "")
        self._audit.append(
            {
                "proposal_id": proposal.proposal_id,
                "kind": proposal.kind,
                "actor": actor,
                "timestamp": _now(),
                "before": {k: list(v) for k, v in before.items()},
                "after": {k: list(v) for k, v in after.items()},
            }
        )
        return applied.status == STATUS_APPLIED

    def _apply_merge(self, proposal: Proposal) -> None:
        id_a, id_b = proposal.targets
        cluster_a = self._clusters[id_a]
        cluster_b = self._clusters[id_b]
        merged_id = f"MERGED-{id_a}-{id_b}"
        merged = FactorCluster(
            cluster_id=merged_id,
            factors=tuple(sorted(set(cluster_a.factors) | set(cluster_b.factors))),
            event_ids=tuple(sorted(set(cluster_a.event_ids) | set(cluster_b.event_ids))),
            event_overlap={**cluster_a.event_overlap, **cluster_b.event_overlap},
        )
        self._clusters.pop(id_a, None)
        self._clusters.pop(id_b, None)
        self._clusters[merged_id] = merged

    def _apply_split(self, proposal: Proposal) -> None:
        id = proposal.targets[0]
        cluster = self._clusters[id]
        for sub_group in proposal.groups:
            sub_id = f"SPLIT-{id}-{'-'.join(sub_group)}"
            sub_events = tuple(
                event
                for event in cluster.event_ids
                if any(factor in sub_group for factor in self._event_factors(event))
            ) if self._graph is not None else cluster.event_ids
            self._clusters[sub_id] = FactorCluster(
                cluster_id=sub_id,
                factors=tuple(sorted(sub_group)),
                event_ids=sub_events,
                event_overlap={event: len(sub_group) for event in sub_events},
            )
        self._clusters.pop(id, None)

    def _event_factors(self, event_id: str) -> set[str]:
        """事件 → 因素（有图反转 factor_events）。"""

        if self._graph is None:
            return set()
        factors: set[str] = set()
        for factor in self._graph.nodes:
            if event_id in self._graph.factor_events(factor):
                factors.add(factor)
        return factors

    def _replace_status(self, proposal: Proposal, status: str, actor: str, reason: str) -> Proposal:
        updated = Proposal(
            proposal_id=proposal.proposal_id,
            kind=proposal.kind,
            targets=proposal.targets,
            groups=proposal.groups,
            evidence=proposal.evidence,
            valid=proposal.valid,
            invalid_reason=proposal.invalid_reason,
            status=status,
        )
        self._proposals[proposal.proposal_id] = updated
        return updated
