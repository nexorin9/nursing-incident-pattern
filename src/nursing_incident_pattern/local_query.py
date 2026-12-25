"""局部检索：点模式族取证回指原文行（M4 · 核心差异化 · Task 29）。

照 graphrag 局部查询的**上下文装配形状**（检索相关实体/关系/文本单元 →
组装带出处的上下文）落到本产品：给一个模式族（条款族 R1–R10 或簇），
按模式族 id 取证，返回**簇内事件文本单元、原文行号与原文句**——每条证据
带 `event_text`（事件叙述文本单元）+ `source_file` + `source_line`（Task 1
文件 reader 写入的行号锚点）+ `evidence_sentence`（Task 6 抽取内核定位的
证据句），供窗口原文抽屉（Task 45）跳回原始行核对。

**局部检索是确定性取数，不走模型**（与全局检索的 map-reduce 不同）：
证据行直接来自抽取产物（EventExtraction.factors），行号锚点来自 ingest
层。模型不可达不影响局部检索——这是「点证据」路径的降级天然优势。

**共同接口与结构化输出（Task 29 验收）**：与全局检索共用
`QueryContextError`（自 global_query 导入）+ 结构化结果 dataclass；
**缺上下文键即报错，不产出半截结果**——模式族 id 为空、抽取产物为空
等上下文缺失一律抛错，不静默返回空/残缺证据。

上下文装配 `context_assembly(rule_id)` 返回：族信息（名称/条款依据/
文号）+ 事件清单 + 证据行（含事件文本单元与原文行号）+ 缺要素待补
清单——一屏给人工核对用的完整证据上下文，不自动定性。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .extraction import EventExtraction
from .global_query import QueryContextError  # 共同接口：缺上下文键即报错
from .rules import RULES, get_rule


@dataclass(frozen=True)
class EvidenceRow:
    """一条证据行：模式族 → 事件文本单元 → 原文行号锚点 + 原文句。

    只带抽取产物里有的字段（事件号 + 事件文本单元 + 证据句 + 源文件/
    行号 + 批次）；科室/上报时间等事件属性由窗口经 incident_no 回联原始
    事件，不在证据行重复（「回原文行」的锚点是 source_file + source_line）。
    """

    incident_no: str
    pattern_family: str  # rule_id（R1–R10）
    event_text: str  # 簇内事件文本单元（事件叙述）
    evidence_sentence: str  # 原文句（抽取定位的证据句）
    source_file: str
    source_line: int
    batch_ref: str = ""


@dataclass(frozen=True)
class LocalContext:
    """局部检索装配结果（一个模式族的完整证据上下文，结构化输出）。"""

    rule_id: str
    family_name: str
    basis_file: str
    doc_number: str
    events: tuple[str, ...]
    evidence_rows: tuple[EvidenceRow, ...]
    missing_elements: tuple[str, ...]  # 该族事件里缺要素待补的条款提示


def _validate_local_context(rule_id: str, extractions: Sequence[EventExtraction]) -> None:
    """缺上下文键即报错：模式族 id 为空、抽取产物为空。"""

    if not rule_id or not rule_id.strip():
        raise QueryContextError("局部检索缺上下文键：模式族 id 为空")
    if not extractions:
        raise QueryContextError("局部检索缺上下文键：抽取产物为空（无证据可取）")


class LocalQueryEngine:
    """点模式族取证回指原文行的局部检索引擎（确定性取数，缺上下文键报错）。"""

    def __init__(self, extractions: Sequence[EventExtraction]) -> None:
        self._extractions = list(extractions)
        # 索引：rule_id → 证据行（按 incident_no + source_line 确定性排序）
        self._index: dict[str, list[EvidenceRow]] = {}
        for extraction in self._extractions:
            if extraction.signal != "asserted":
                continue  # pending/undecidable 不是已判定模式的证据
            for factor in extraction.factors:
                row = EvidenceRow(
                    incident_no=extraction.incident_no,
                    pattern_family=factor.rule_id,
                    event_text=extraction.narrative,  # 簇内事件文本单元
                    evidence_sentence=factor.evidence_sentence,  # 原文句
                    source_file=extraction.source_file,
                    source_line=extraction.source_line,
                    batch_ref=extraction.batch_ref,
                )
                self._index.setdefault(factor.rule_id, []).append(row)
        for rows in self._index.values():
            rows.sort(key=lambda r: (r.incident_no, r.source_line))

    def families(self) -> tuple[str, ...]:
        """本批有证据的模式族（rule_id 确定性排序）。"""

        return tuple(sorted(self._index))

    def evidence_for(self, rule_id: str) -> tuple[EvidenceRow, ...]:
        """一个模式族的全部证据行（事件文本单元 + 原文行号 + 原文句）。"""

        if not rule_id or not rule_id.strip():
            raise QueryContextError("局部检索缺上下文键：模式族 id 为空")
        return tuple(self._index.get(rule_id, ()))

    def context_assembly(self, rule_id: str) -> LocalContext:
        """GraphRAG 局部查询式上下文装配：族 + 事件 + 证据行 + 待补提示。"""

        _validate_local_context(rule_id, self._extractions)
        rule = get_rule(rule_id) if rule_id in RULES else None
        rows = self.evidence_for(rule_id)
        events = tuple(sorted({row.incident_no for row in rows}))
        missing: list[str] = []
        if rule is not None and not rule.decidability.startswith("可判定"):
            missing.append(f"{rule_id} 可判定性：{rule.decidability}（需人工复核）")
        return LocalContext(
            rule_id=rule_id,
            family_name=rule.name if rule else rule_id,
            basis_file=rule.basis_file if rule else "",
            doc_number=rule.doc_number if rule else "",
            events=events,
            evidence_rows=rows,
            missing_elements=tuple(missing),
        )
