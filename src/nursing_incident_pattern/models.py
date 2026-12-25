"""统一内部结构与枚举。

结构字段对齐 `spec.md` 2.2「内部结构 `IncidentEvent`」：
`batch_ref` · `incident_no` · `dept_code` · `dept_dict_version` · `reported_at`
· `narrative` · `source_channel` · `ingest_status` · `reject_reason`。

`source_file` / `source_line` 两个字段承载 spec 2.3 出站写回体里
`evidence_rows[]` 要求的「原文行号」锚点——没有它就无法把一条判定点回
投递文件里的那一行原文，因此随事件一起携带。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SourceChannel(str, Enum):
    """取数通道：文件投递 / 正式接口 / 只读库视图。"""

    FILE = "file"
    API = "api"
    VIEW = "view"


class ErrorCode(str, Enum):
    """统一错误码枚举（贯穿取数、判定、模型、写回；见 plan.md 第 5 节）。

    每个错误码都对应一条可操作的排查提示（由产出方携带），不允许把不同
    失败混成同一个码——尤其 A3 的「视图不存在」与「无 SELECT 权限」。
    """

    # -- A1 文件投递 ---------------------------------------------------------
    MISSING_COLUMN = "missing_column"          # 缺必需列 → 整批拒收并列明缺哪列
    ENCODING_FAIL = "encoding_fail"            # 编码回退链全档失败 → 行进不可解析清单
    UNPARSABLE_ROW = "unparsable_row"          # 结构坏行（缺编号/字段数错）→ 跳过并计数
    EMPTY_NARRATIVE = "empty_narrative"        # 空事件经过 → 不可判定（R10），不硬凑
    # -- A2 正式接口 ---------------------------------------------------------
    AUTH_UNAUTHORIZED = "auth_unauthorized"    # 401：凭据缺失/失效，显式报错不静默
    AUTH_FORBIDDEN = "auth_forbidden"          # 403：无权访问，显式报错不静默
    TIMEOUT = "timeout"                        # 超时 → 退避重试 ≤2
    PARTIAL_PAGE = "partial_page"              # 部分页失败 → 记缺页并标「覆盖不全」
    # -- A3 只读库视图 -------------------------------------------------------
    VIEW_UNREACHABLE = "view_unreachable"     # 连不上（网络或服务不可达）
    VIEW_NOT_FOUND = "view_not_found"          # 视图不存在（改名或未建）
    NO_SELECT_PRIVILEGE = "no_select_privilege"  # 只读账号无 SELECT 权限（与上一条分码）
    # -- 模型网关 / 写回 -----------------------------------------------------
    SCHEMA_INVALID = "schema_invalid"          # 结构化响应校验失败（重试一次后转人工）
    DUPLICATE_IDEMPOTENCY = "duplicate"        # 409：幂等键命中，不重发
    VALIDATION_REJECTED = "validation_rejected"  # 422：字段校验失败，落 rejected 保留原 body
    SERVER_ERROR = "server_error"              # 5xx：指数退避 ≤3
    PENDING_WRITEBACK = "pending_writeback"    # 退避超次 → 待写回 + 顶栏告警


class IngestStatus(str, Enum):
    """入库状态。

    `OK` 正常入库；`UNPARSABLE` 编码或结构不可解析（进不可解析清单）；
    `REJECTED` 命中脱敏扫描等拒收规则（整条拒收，不截断后继续用）。
    """

    OK = "ok"
    UNPARSABLE = "unparsable"
    REJECTED = "rejected"


class VerdictStatus(str, Enum):
    """判定状态。

    `MATCHED` 命中制度条款；`UNDECIDABLE` 要素缺失过多，拒判并进待补证据；
    `NO_BASIS` 有内容但匹配不到 R1–R9 任一条款，标待确认、不自动定性。
    """

    MATCHED = "matched"
    UNDECIDABLE = "undecidable"
    NO_BASIS = "no_basis"


@dataclass(frozen=True)
class IncidentEvent:
    """一条护理不良事件经过的统一内部结构。"""

    batch_ref: str
    incident_no: str
    dept_code: str
    dept_dict_version: str
    reported_at: str
    narrative: str
    source_channel: SourceChannel
    ingest_status: IngestStatus
    reject_reason: str = ""
    source_file: str = ""
    source_line: int = 0
    #: 科室字典版本漂移标记（A2 检测）：与批次元数据字典版本不一致 →
    #: 「无法归属」候选，单独列出，不猜不并（spec 第 4 节实体绑定）。
    dept_unattributable: bool = False


@dataclass(frozen=True)
class RuleHit:
    """一条「事件 → 制度条款」的判定结果。

    `evidence` 为原文片段（含触发词），`source_line` 为该片段在投递文件里的
    物理行号，供人工点回原文复核。
    """

    batch_ref: str
    incident_no: str
    dept_code: str
    reported_at: str
    rule_id: str
    rule_name: str
    factor: str
    evidence: str
    source_file: str
    source_line: int
    verdict_status: VerdictStatus
    reject_reason: str = ""


@dataclass
class BatchReadResult:
    """一次投递目录读取的结果汇总（供终端摘要与后续批次元数据使用）。"""

    batch_ref: str
    events: list[IncidentEvent]
    files_seen: int = 0
    files_failed: int = 0
    blank_rows: int = 0
    bad_rows: int = 0
    unparsable_rows: int = 0
    missing_columns: dict[str, list[str]] | None = None
    #: 不可解析清单明细（编码失败 / 结构坏行）：{file, line, code, reason}。
    #: 失败一律计数可见，不静默丢数据。
    unparsable_details: list[dict] = field(default_factory=list)
    # -- A2 正式接口 / A3 视图的分页与覆盖元数据 --------------------------
    #: 已取页数（A2 游标遍历）。
    pages_fetched: int = 0
    #: 每页条数（落批次元数据）。
    page_size: int = 0
    #: 覆盖不全标记：任一页失败（重试超次）即置位，**阻止该批直接进分析**。
    coverage_incomplete: bool = False
    #: 缺页页码列表（覆盖不全时可见、可人工补）。
    missing_pages: list[int] = field(default_factory=list)
    #: 科室字典版本漂移的「无法归属」候选事件编号（单独列出，不猜不并）。
    unattributable: list[str] = field(default_factory=list)
    #: A3 视图取数的编码异常行数（解码用可配置编码，异常字符标记而非静默丢）。
    encoding_anomalies: int = 0
