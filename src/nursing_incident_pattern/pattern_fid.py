"""跨季度 pattern_fid 复用匹配（M3 · 核心差异化 · Task 34）。

模式族用**跨季度稳定的 pattern_fid** 标识。本季度簇与上季度已确认模式族
做因素相似度匹配：

* **命中（复用）**：相似度 ≥ 复用阈值且唯一最优 → **沿用既有 fid**（进入
  复用而非新建），跨季度族数不膨胀；
* **冲突（并列）**：多个候选族相似度接近（top2 差距 < 冲突裕度）→ **并列
  输出 + 人工判定提示**，不强行归并；
* **低相似（不判定）**：最高相似度 < 复用阈值 → **不给结论**（新模式族或
  待人工），不硬套既有 fid。

pattern_fid 生成与存储规则：

* **稳定标识**：fid 由模式内容（排序后的因素集 + 条款 ID）SHA-256 派生，
  同一模式跨季度得到同一 fid（可复用）；
* **批次内唯一**：不同内容 → 不同 fid（批次内不撞）；
* **跨季度可复用**：fid 不含季度号，匹配命中即沿用既有 fid；
* **存储**：fid 作为模式族主键存于 patterns 表（Task 18 storage/db.py），
  复用关系（本季度簇 → 既有 fid）落审计，供「本季度整改与模式库复用」
  追溯。

支撑验收：同义族复用后跨季度族数不膨胀（reconcile 统计 reused/new/
conflict，reused 不新增 fid）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Sequence

#: 默认复用阈值（因素 Jaccard 相似度 ≥ 它才沿用既有 fid）。
DEFAULT_REUSE_THRESHOLD = 0.5

#: 默认冲突裕度（top1 与 top2 相似度差 < 它即判冲突并列，不强行归并）。
DEFAULT_CONFLICT_MARGIN = 0.1

#: 判定结果。
DECISION_REUSE = "reuse"            # 命中：沿用既有 fid
DECISION_CONFLICT = "conflict"      # 冲突：并列 + 人工判定提示
DECISION_INSUFFICIENT = "insufficient"  # 低相似：不判定（新模式族或待人工）


@dataclass(frozen=True)
class PatternFam:
    """一个已确认模式族（带跨季度稳定 pattern_fid）。"""

    pattern_fid: str
    factors: tuple[str, ...]
    rule_id: str = ""
    name: str = ""
    quarter: str = ""
    confirmed: bool = True


@dataclass(frozen=True)
class ClusterInput:
    """本季度一个簇（待匹配模式族）。"""

    cluster_id: str
    factors: tuple[str, ...]
    rule_id: str = ""


@dataclass(frozen=True)
class FidDecision:
    """一个簇的跨季度匹配判定。"""

    cluster_id: str
    decision: str  # reuse | conflict | insufficient
    matched_fid: str | None  # 复用时沿用的既有 fid
    similarity: float  # 最高相似度
    candidates: tuple[tuple[str, float], ...] = ()  # 冲突时并列候选 (fid, 相似度)
    hint: str = ""  # 人工判定提示


def generate_pattern_fid(factors: Sequence[str], rule_id: str = "") -> str:
    """生成跨季度稳定的 pattern_fid（内容派生，批次内唯一，不含季度号）。"""

    payload = "|".join(sorted(factors)) + "#" + rule_id
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"PF-{digest}"


def factor_similarity(factors_a: Sequence[str], factors_b: Sequence[str]) -> float:
    """因素相似度（Jaccard）：交集 / 并集。空集 → 0.0（不判相似）。"""

    set_a, set_b = set(factors_a), set(factors_b)
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def match_cross_quarter(
    cluster: ClusterInput,
    existing_families: Sequence[PatternFam],
    reuse_threshold: float = DEFAULT_REUSE_THRESHOLD,
    conflict_margin: float = DEFAULT_CONFLICT_MARGIN,
) -> FidDecision:
    """本季度簇与上季度已确认模式族做相似度匹配，出复用/冲突/不判定结论。"""

    # 只对已确认族匹配（待确认/草稿族不作为复用基准）
    confirmed = [f for f in existing_families if f.confirmed]
    scored = sorted(
        ((factor_similarity(cluster.factors, f.factors), f.pattern_fid) for f in confirmed),
        key=lambda item: (-item[0], item[1]),  # 相似度降序、fid 升序（确定性）
    )

    best_sim = scored[0][0] if scored else 0.0

    # 低相似：不给结论（新模式族或待人工）
    if best_sim < reuse_threshold:
        return FidDecision(
            cluster_id=cluster.cluster_id,
            decision=DECISION_INSUFFICIENT,
            matched_fid=None,
            similarity=round(best_sim, 6),
            candidates=(),
            hint=f"最高相似度 {best_sim:.2f} < 复用阈值 {reuse_threshold}，不判定"
            f"（建议新建 pattern_fid 或待人工归并）",
        )

    # 冲突：top2 都达标且差距 < 裕度 → 并列 + 人工判定提示，不强行归并
    if (
        len(scored) >= 2
        and scored[1][0] >= reuse_threshold
        and (best_sim - scored[1][0]) < conflict_margin
    ):
        candidates = tuple(
            (fid, round(sim, 6)) for sim, fid in scored[:2] if sim >= reuse_threshold
        )
        return FidDecision(
            cluster_id=cluster.cluster_id,
            decision=DECISION_CONFLICT,
            matched_fid=None,
            similarity=round(best_sim, 6),
            candidates=candidates,
            hint=f"候选族相似度接近（top2 差 {best_sim - scored[1][0]:.2f} < 裕度 "
            f"{conflict_margin}），并列待人工判定，不强行归并",
        )

    # 命中：沿用既有 fid（复用而非新建）
    best_fid = scored[0][1]
    return FidDecision(
        cluster_id=cluster.cluster_id,
        decision=DECISION_REUSE,
        matched_fid=best_fid,
        similarity=round(best_sim, 6),
        candidates=(),
        hint=f"沿用既有 fid {best_fid}（相似度 {best_sim:.2f} ≥ 阈值 {reuse_threshold}）",
    )


@dataclass(frozen=True)
class ReconcileResult:
    """跨季度族对齐结果：复用/新建/冲突统计 + 对齐后族数（验证不膨胀）。"""

    decisions: tuple[FidDecision, ...]
    reused: int
    new: int
    conflict: int
    total_families: int  # 复用不新增 + 新建 + 冲突并列（待人工）
    baseline_families: int  # 上季度既有族数


def reconcile(
    clusters: Sequence[ClusterInput],
    existing_families: Sequence[PatternFam],
    reuse_threshold: float = DEFAULT_REUSE_THRESHOLD,
    conflict_margin: float = DEFAULT_CONFLICT_MARGIN,
) -> ReconcileResult:
    """把本季度各簇对齐到模式库：复用沿用 fid、冲突并列、低相似新建。

    返回对齐统计——**同义族复用后跨季度族数不膨胀**（reused 不新增 fid，
    只有 new/conflict 才可能增加族数）。
    """

    decisions: list[FidDecision] = []
    reused_fids: set[str] = set()
    new_fids: set[str] = set()
    reused = new = conflict = 0

    for cluster in clusters:
        decision = match_cross_quarter(cluster, existing_families, reuse_threshold, conflict_margin)
        decisions.append(decision)
        if decision.decision == DECISION_REUSE:
            reused_fids.add(decision.matched_fid)
            reused += 1
        elif decision.decision == DECISION_CONFLICT:
            conflict += 1
        else:
            new_fids.add(generate_pattern_fid(cluster.factors, cluster.rule_id))
            new += 1

    # 对齐后族数 = 既有族（含复用）+ 新建 + 冲突并列（待人工，暂不计入确定族）
    existing_fid_set = {f.pattern_fid for f in existing_families if f.confirmed}
    total = len(existing_fid_set | reused_fids | new_fids) + conflict
    return ReconcileResult(
        decisions=tuple(decisions),
        reused=reused,
        new=new,
        conflict=conflict,
        total_families=total,
        baseline_families=len(existing_fid_set),
    )
