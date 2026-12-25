"""抽取失败分流（M2 · 核心差异化 · Task 19）。

模型或规则给出的因素抽取结果若不符合结构化 schema，按「**重试 1 次 →
仍失败则转人工待办**」分流；失败条数落批次元数据并进入「待补证据」清单。

三条绝不（spec / Task 19 红线）：

* **绝不静默填空**：缺失要素不用空值或默认值填补——schema 校验把
  「要素为空」单列为一类错误，转人工待办而不是硬凑；
* **绝不改写事件原文**：证据句必须是原文的逐字子串（`narrative` 给定时
  校验），改写即 schema_invalid；
* **绝不静默丢弃失败样本**：失败必须计数（`failed_extract_count`）并在
  产物（待补证据清单）中可见。

错误四分类（`validate_extraction_result`）：

* `missing_field` —— 缺必需字段（factor / rule_id / elements / evidence_sentence / source_line）；
* `type_error`    —— 类型错（source_line 非整数、elements 非数组等）；
* `enum_out_of_range` —— 枚举越界（rule_id 不在条款表、decidability 不在三态）；
* `empty_element` —— 要素为空（evidence_sentence 空串、或缺失/在场要素均空）。

重试语义：**仅重试结构错**（schema_invalid），**不重试网络错**——
`ModelUnreachableError` 直接走降级路径（Task 44：模型不可达 → 确定性
基线，状态停 draft），不在这里空转重试。

本模块的 `extract_fn` 是「调模型抽因素」的可注入抽象；真实的网关 +
因素抽取提示词资产在 Task 43 落地后接入，业务层只依赖本层的分流语义。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

from .errors import ModelUnreachableError
from .rules import RULES

#: 抽取结果必填字段。
REQUIRED_FACTOR_FIELDS = ("factor", "rule_id", "elements_missing", "elements_present", "evidence_sentence", "source_line")

#: decidability 合法取值（与 rules.py 的可判定性标注对齐）。
VALID_DECIDABILITY = ("可判定", "需模型辅助", "部分不可判定")

#: 错误分类。
ERR_MISSING_FIELD = "missing_field"
ERR_TYPE_ERROR = "type_error"
ERR_ENUM_OUT_OF_RANGE = "enum_out_of_range"
ERR_EMPTY_ELEMENT = "empty_element"


@dataclass(frozen=True)
class ValidationError:
    """一条 schema 校验错误（带分类与定位）。"""

    category: str
    field_path: str
    detail: str


@dataclass(frozen=True)
class ExtractionValidation:
    """校验结果：valid + 分类错误列表。"""

    valid: bool
    errors: tuple[ValidationError, ...] = ()

    @property
    def categories(self) -> set[str]:
        return {error.category for error in self.errors}


@dataclass(frozen=True)
class ExtractionOutcome:
    """一条事件的抽取分流结果。"""

    incident_no: str
    #: ok（首次通过）/ retried_ok（重试后通过）/ manual_todo（转人工待办）/
    #: unreachable（网络错，走降级，不重试）。
    status: str
    payload: dict | None = None
    errors: tuple[ValidationError, ...] = ()
    attempts: int = 0
    reason: str = ""


def validate_extraction_result(payload: object, narrative: str | None = None) -> ExtractionValidation:
    """校验因素抽取结果的结构化 schema；返回分类错误。

    `payload` 约定形态：`{"factors": [ {factor, rule_id, elements_missing,
    elements_present, evidence_sentence, source_line, decidability?}, ... ]}`。
    `narrative` 给定时，额外校验每条 evidence_sentence 是原文逐字子串
    （绝不改写事件原文）。
    """

    errors: list[ValidationError] = []

    if not isinstance(payload, dict):
        errors.append(ValidationError(ERR_TYPE_ERROR, "$", f"顶层应为对象，实为 {type(payload).__name__}"))
        return ExtractionValidation(False, tuple(errors))
    if "factors" not in payload:
        errors.append(ValidationError(ERR_MISSING_FIELD, "factors", "缺顶层 factors 字段"))
        return ExtractionValidation(False, tuple(errors))
    factors = payload["factors"]
    if not isinstance(factors, list):
        errors.append(ValidationError(ERR_TYPE_ERROR, "factors", f"factors 应为数组，实为 {type(factors).__name__}"))
        return ExtractionValidation(False, tuple(errors))

    for index, factor in enumerate(factors):
        path = f"factors[{index}]"
        if not isinstance(factor, dict):
            errors.append(ValidationError(ERR_TYPE_ERROR, path, f"因素应为对象，实为 {type(factor).__name__}"))
            continue
        # 1) 缺字段
        factor_missing = False
        for required in REQUIRED_FACTOR_FIELDS:
            if required not in factor:
                errors.append(ValidationError(ERR_MISSING_FIELD, f"{path}.{required}", "缺必需字段"))
                factor_missing = True
        if factor_missing:
            continue  # 缺字段时不再往下查类型/枚举，避免重复噪声

        # 2) 类型错
        rule_id = factor.get("rule_id")
        if not isinstance(rule_id, str):
            errors.append(ValidationError(ERR_TYPE_ERROR, f"{path}.rule_id", f"应为字符串，实为 {type(rule_id).__name__}"))
            rule_id = None
        source_line = factor.get("source_line")
        if not isinstance(source_line, int) or isinstance(source_line, bool):
            errors.append(ValidationError(ERR_TYPE_ERROR, f"{path}.source_line", f"应为整数，实为 {type(source_line).__name__}"))
        for list_field in ("elements_missing", "elements_present"):
            value = factor.get(list_field)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                errors.append(ValidationError(ERR_TYPE_ERROR, f"{path}.{list_field}", "应为字符串数组"))
        evidence = factor.get("evidence_sentence")
        if not isinstance(evidence, str):
            errors.append(ValidationError(ERR_TYPE_ERROR, f"{path}.evidence_sentence", f"应为字符串，实为 {type(evidence).__name__}"))
            evidence = None

        # 3) 枚举越界
        if rule_id is not None and rule_id not in RULES:
            errors.append(ValidationError(ERR_ENUM_OUT_OF_RANGE, f"{path}.rule_id", f"条款 ID 不在条款表：{rule_id}"))
        decidability = factor.get("decidability")
        if decidability is not None and decidability not in VALID_DECIDABILITY:
            errors.append(ValidationError(ERR_ENUM_OUT_OF_RANGE, f"{path}.decidability", f"可判定性越界：{decidability}"))

        # 4) 要素为空（绝不静默填空的反向：空要素在这里被拦下转人工）
        if isinstance(evidence, str) and not evidence.strip():
            errors.append(ValidationError(ERR_EMPTY_ELEMENT, f"{path}.evidence_sentence", "证据句为空"))
        missing = factor.get("elements_missing")
        present = factor.get("elements_present")
        if isinstance(missing, list) and isinstance(present, list) and not missing and not present:
            errors.append(ValidationError(ERR_EMPTY_ELEMENT, path, "缺失要素与在场要素均为空"))

        # 原文逐字校验（绝不改写事件原文）
        if narrative is not None and isinstance(evidence, str) and evidence.strip():
            if evidence not in narrative:
                errors.append(ValidationError(ERR_EMPTY_ELEMENT, f"{path}.evidence_sentence", "证据句不是原文逐字子串（疑似改写）"))

    return ExtractionValidation(not errors, tuple(errors))


def extract_with_failover(
    extract_fn: Callable[[], dict],
    incident_no: str,
    narrative: str | None = None,
    max_retries: int = 1,
) -> ExtractionOutcome:
    """调抽取函数 → 校验 → 结构错重试 ≤max_retries → 仍失败转人工待办。

    * 网络错（`ModelUnreachableError`）**不重试**，直接 `unreachable`
      （走 Task 44 降级路径）；
    * 结构错重试后通过 → `retried_ok`；始终通过不了 → `manual_todo`
      （errors 落待补证据清单，计数可见）；
    * `narrative` 给定时校验证据句逐字（不改写原文）。
    """

    last_errors: tuple[ValidationError, ...] = ()
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts += 1
        try:
            payload = extract_fn()
        except ModelUnreachableError as exc:
            return ExtractionOutcome(
                incident_no=incident_no,
                status="unreachable",
                attempts=attempts,
                reason=f"模型不可达，走降级路径（不重试）：{exc}",
            )
        validation = validate_extraction_result(payload, narrative=narrative)
        if validation.valid:
            return ExtractionOutcome(
                incident_no=incident_no,
                status="ok" if attempt == 0 else "retried_ok",
                payload=payload,
                attempts=attempts,
            )
        last_errors = validation.errors
        # 结构错 → 还有重试机会则继续（不在此处填空/丢弃）

    return ExtractionOutcome(
        incident_no=incident_no,
        status="manual_todo",
        errors=last_errors,
        attempts=attempts,
        reason=f"schema 校验失败，重试 {max_retries} 次后转人工待办（不静默填空、不丢弃）",
    )


@dataclass
class BatchFailoverSummary:
    """批次级分流汇总（落批次元数据 + 待补证据清单）。"""

    failed_extract_count: int = 0
    pending_evidence: list[str] = field(default_factory=list)  # 转人工待办的事件编号
    unreachable_count: int = 0
    retried_ok_count: int = 0
    ok_count: int = 0

    def as_meta(self) -> dict:
        """可并入 batches.meta_json 的计数视图。"""

        return {
            "failed_extract_count": self.failed_extract_count,
            "unreachable_count": self.unreachable_count,
            "retried_ok_count": self.retried_ok_count,
            "ok_count": self.ok_count,
        }


def extract_batch_with_failover(
    incident_narratives: Sequence[tuple[str, str]],
    extract_fns: Sequence[Callable[[], dict]],
    max_retries: int = 1,
) -> tuple[list[ExtractionOutcome], BatchFailoverSummary]:
    """对一整批事件做抽取分流，返回 (逐事件结果, 批次汇总)。

    `incident_narratives` 是 (incident_no, narrative) 序列；`extract_fns`
    是与之等长的抽取函数序列（每项调模型抽该事件的因素）。失败计数与
    待补证据清单在汇总里——失败可见，不静默丢。
    """

    if len(incident_narratives) != len(extract_fns):
        raise ValueError("incident_narratives 与 extract_fns 长度必须一致")

    outcomes: list[ExtractionOutcome] = []
    summary = BatchFailoverSummary()
    for (incident_no, narrative), extract_fn in zip(incident_narratives, extract_fns):
        outcome = extract_with_failover(extract_fn, incident_no, narrative=narrative, max_retries=max_retries)
        outcomes.append(outcome)
        if outcome.status == "manual_todo":
            summary.failed_extract_count += 1
            summary.pending_evidence.append(incident_no)
        elif outcome.status == "unreachable":
            summary.unreachable_count += 1
        elif outcome.status == "retried_ok":
            summary.retried_ok_count += 1
        elif outcome.status == "ok":
            summary.ok_count += 1
    return outcomes, summary
