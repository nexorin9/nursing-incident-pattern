"""A4 出站写回客户端：真实 HTTP + 幂等键 + 退避 + pending_writeback
（M6 · 核心差异化 · Task 38）。

落地 spec.md 2.3 的正式出站写回：

* `POST {NURSING_QC_BASE_URL}/api/v1/incident-pattern-reports`；
* `Authorization: Bearer $NURSING_QC_TOKEN`（凭据一律从环境变量读，不硬
  编码、不落日志/审计/repr——脱敏走 `config.mask_secret`）；
* `Idempotency-Key: sha256(batch_ref|pattern_id)`（批次×模式唯一幂等键）；
* body 按 spec 2.3 字段规范组装：batch_ref / pattern_id / pattern_fid /
  pattern_name / involved_departments / event_count / evidence_rows
  （事件编号 + 原文行号 + 原文句）/ rule_refs / reviewer / reviewed_at。

错误语义（与 Task 11 网关、Task 12 状态机同纪律）：

* **409 幂等命中**：不重发（`idempotent_hit`，ErrorCode.duplicate）；
* **422 字段校验失败**：落 `rejected` 并**保留原 body**（ErrorCode.
  validation_rejected，供人工看缺哪字段）；
* **5xx / 超时**：指数退避 ≤3 次重试；**超次置 `pending_writeback`** 并
  产生**顶栏告警事件**（WritebackAlert，供界面 Task 47 订阅），状态停在
  待写回不丢失（ErrorCode.pending_writeback）；
* **401/403 凭据问题**：显式报错不静默、不重试（人看得见凭据缺失）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from .config import mask_secret
from .models import ErrorCode

logger = logging.getLogger(__name__)

#: 写回端点路径（spec 2.3）。
WRITEBACK_PATH = "/api/v1/incident-pattern-reports"

#: 默认超时 / 最大重试次数 / 退避基数（秒）。
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_BASE_S = 0.5

#: 写回结果状态。
STATUS_WRITTEN_BACK = "written_back"
STATUS_IDEMPOTENT_HIT = "idempotent_hit"
STATUS_REJECTED = "rejected"
STATUS_PENDING_WRITEBACK = "pending_writeback"


class WritebackError(RuntimeError):
    """写回客户端配置错误（凭据/端点缺失）。"""


@dataclass(frozen=True)
class EvidenceRowPayload:
    """证据行（事件编号 + 原文行号 + 原文句），spec 2.3 body 字段。"""

    incident_no: str
    source_line: int
    evidence_sentence: str


@dataclass(frozen=True)
class WritebackRequest:
    """一次模式族写回请求（spec 2.3 字段）。"""

    batch_ref: str
    pattern_id: str
    pattern_fid: str
    pattern_name: str
    involved_departments: tuple[str, ...]
    event_count: int
    evidence_rows: tuple[EvidenceRowPayload, ...]
    rule_refs: tuple[str, ...]
    reviewer: str
    reviewed_at: str

    def to_body(self) -> dict:
        """按 spec 2.3 字段规范组装请求体。"""

        return {
            "batch_ref": self.batch_ref,
            "pattern_id": self.pattern_id,
            "pattern_fid": self.pattern_fid,
            "pattern_name": self.pattern_name,
            "involved_departments": list(self.involved_departments),
            "event_count": self.event_count,
            "evidence_rows": [
                {
                    "incident_no": row.incident_no,
                    "source_line": row.source_line,
                    "evidence_sentence": row.evidence_sentence,
                }
                for row in self.evidence_rows
            ],
            "rule_refs": list(self.rule_refs),
            "reviewer": self.reviewer,
            "reviewed_at": self.reviewed_at,
        }


@dataclass(frozen=True)
class WritebackAlert:
    """顶栏告警事件（pending_writeback 超次，供界面 Task 47 订阅）。"""

    level: str  # warning
    code: str  # pending_writeback
    message: str
    batch_ref: str
    pattern_id: str


@dataclass(frozen=True)
class WritebackResult:
    """写回结果（状态 + HTTP 码 + 保留 body + 错误码 + 重试次数 + 告警）。"""

    status: str
    http_status: int | None
    body: object  # 422 保留原 body（dict 或文本）；其余可为 None
    error_code: str
    attempts: int
    alert: WritebackAlert | None
    detail: str


def idempotency_key(batch_ref: str, pattern_id: str) -> str:
    """幂等键：sha256(batch_ref|pattern_id)（批次×模式唯一）。"""

    payload = f"{batch_ref}|{pattern_id}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _safe_body(response: httpx.Response) -> object:
    """安全取响应体（422 保留原 body；非 JSON 回退文本）。"""

    try:
        return response.json()
    except ValueError:
        return response.text


class WritebackClient:
    """A4 出站写回客户端（httpx 同步 + 幂等键 + 指数退避 + pending_writeback）。"""

    def __init__(
        self,
        base_url: str,
        token: str,
        client: object | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE_S,
        timeout: float = DEFAULT_TIMEOUT_S,
        sleeper: Callable[[float], None] = time.sleep,
        alert_listener: Callable[[WritebackAlert], None] | None = None,
    ) -> None:
        if not base_url or not base_url.strip():
            raise WritebackError("NURSING_QC_BASE_URL 未配置：请先设置该环境变量（见 .env.example）")
        if not token or not token.strip():
            raise WritebackError("NURSING_QC_TOKEN 未配置：请先设置该环境变量（见 .env.example）")
        self._base_url = base_url.strip().rstrip("/")
        self._token = token.strip()
        self._client = client if client is not None else httpx.Client(timeout=timeout)
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._sleeper = sleeper
        self._alert_listener = alert_listener

    @classmethod
    def from_env(cls, **kwargs) -> "WritebackClient":
        """从环境变量装配（NURSING_QC_BASE_URL / NURSING_QC_TOKEN）。"""

        return cls(
            os.environ.get("NURSING_QC_BASE_URL", ""),
            os.environ.get("NURSING_QC_TOKEN", ""),
            **kwargs,
        )

    def __repr__(self) -> str:
        # 脱敏视图：令牌只报「存在与否 + 长度档位」，绝不报明文
        return f"WritebackClient(base_url={self._base_url!r}, token={mask_secret(self._token)!r})"

    def close(self) -> None:
        closer = getattr(self._client, "close", None)
        if callable(closer):
            closer()

    def __enter__(self) -> "WritebackClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- 出站写回 ------------------------------------------------------------

    def write_back(self, request: WritebackRequest) -> WritebackResult:
        """写回一个模式族报告，按错误语义处置（409/422/5xx/超时/凭据）。"""

        body = request.to_body()
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key(request.batch_ref, request.pattern_id),
        }
        url = f"{self._base_url}{WRITEBACK_PATH}"
        # 日志只记端点与幂等键前缀，绝不记令牌明文
        logger.debug(
            "写回请求 POST %s pattern_id=%s idempotency=%s…",
            url, request.pattern_id, headers["Idempotency-Key"][:8],
        )

        max_attempts = 1 + self._max_retries
        attempts = 0
        last_detail = ""
        last_error_code = ErrorCode.SERVER_ERROR

        while attempts < max_attempts:
            attempts += 1
            try:
                response = self._client.post(url, json=body, headers=headers)
            except httpx.TimeoutException as exc:
                last_detail = f"超时（{type(exc).__name__}）"
                last_error_code = ErrorCode.TIMEOUT
                logger.warning("写回超时，第 %d/%d 次尝试", attempts, max_attempts)
                if attempts < max_attempts:
                    self._sleeper(self._backoff_base * (2 ** (attempts - 1)))
                    continue
                return self._pending_writeback(request, attempts, last_detail)
            except httpx.HTTPError as exc:
                last_detail = f"连接失败（{type(exc).__name__}）"
                last_error_code = ErrorCode.SERVER_ERROR
                logger.warning("写回连接失败，第 %d/%d 次尝试", attempts, max_attempts)
                if attempts < max_attempts:
                    self._sleeper(self._backoff_base * (2 ** (attempts - 1)))
                    continue
                return self._pending_writeback(request, attempts, last_detail)

            status = response.status_code
            if 200 <= status < 300:
                logger.info("写回成功 pattern_id=%s HTTP %d", request.pattern_id, status)
                return WritebackResult(
                    status=STATUS_WRITTEN_BACK, http_status=status, body=_safe_body(response),
                    error_code="", attempts=attempts, alert=None, detail="写回成功",
                )
            if status == 409:
                # 幂等命中：不重发
                logger.info("写回幂等命中（409），不重发 pattern_id=%s", request.pattern_id)
                return WritebackResult(
                    status=STATUS_IDEMPOTENT_HIT, http_status=status, body=None,
                    error_code=ErrorCode.DUPLICATE_IDEMPOTENCY.value, attempts=attempts,
                    alert=None, detail="幂等命中（409），既有记录已存在，不重发",
                )
            if status == 422:
                # 字段校验失败：落 rejected 并保留原 body
                logger.warning("写回字段校验失败（422），落 rejected 保留原 body pattern_id=%s", request.pattern_id)
                return WritebackResult(
                    status=STATUS_REJECTED, http_status=status, body=_safe_body(response),
                    error_code=ErrorCode.VALIDATION_REJECTED.value, attempts=attempts,
                    alert=None, detail="字段校验失败（422），落 rejected 并保留原 body 供人工核对",
                )
            if status == 401:
                return WritebackResult(
                    status=STATUS_REJECTED, http_status=status, body=None,
                    error_code=ErrorCode.AUTH_UNAUTHORIZED.value, attempts=attempts, alert=None,
                    detail="凭据缺失或失效（401），显式报错不重试",
                )
            if status == 403:
                return WritebackResult(
                    status=STATUS_REJECTED, http_status=status, body=None,
                    error_code=ErrorCode.AUTH_FORBIDDEN.value, attempts=attempts, alert=None,
                    detail="无写回权限（403），显式报错不重试",
                )
            if status >= 500:
                last_detail = f"服务端错误 HTTP {status}"
                last_error_code = ErrorCode.SERVER_ERROR
                logger.warning("写回 5xx，第 %d/%d 次尝试 HTTP %d", attempts, max_attempts, status)
                if attempts < max_attempts:
                    self._sleeper(self._backoff_base * (2 ** (attempts - 1)))
                    continue
                return self._pending_writeback(request, attempts, last_detail)
            # 其余 4xx：意外状态码，落 rejected 不重试
            return WritebackResult(
                status=STATUS_REJECTED, http_status=status, body=_safe_body(response),
                error_code=ErrorCode.SCHEMA_INVALID.value, attempts=attempts, alert=None,
                detail=f"意外状态码 HTTP {status}",
            )

        # 循环耗尽（5xx/超时退避超次）→ pending_writeback
        return self._pending_writeback(request, attempts, last_detail, last_error_code)

    def _pending_writeback(
        self, request: WritebackRequest, attempts: int, detail: str, error_code: str = ErrorCode.PENDING_WRITEBACK.value
    ) -> WritebackResult:
        """退避超次：置 pending_writeback + 产生顶栏告警事件（供界面订阅）。"""

        alert = WritebackAlert(
            level="warning",
            code=ErrorCode.PENDING_WRITEBACK.value,
            message=(
                f"写回退避超次（{attempts} 次尝试），置 pending_writeback 待人工重试："
                f"{detail}（批次 {request.batch_ref} / 模式 {request.pattern_id}）"
            ),
            batch_ref=request.batch_ref,
            pattern_id=request.pattern_id,
        )
        logger.error("写回 pending_writeback：%s", alert.message)
        if self._alert_listener is not None:
            self._alert_listener(alert)
        return WritebackResult(
            status=STATUS_PENDING_WRITEBACK, http_status=None, body=None,
            error_code=ErrorCode.PENDING_WRITEBACK.value, attempts=attempts,
            alert=alert, detail=detail,
        )


# ---------------------------------------------------------------------------
# 批次级幂等存储 + 写回协调（Task 39）
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class StoredReport:
    """一份已写回报告（批次指纹唯一键）。"""

    fingerprint: str  # sha256(batch_ref|pattern_id)
    batch_ref: str
    pattern_id: str
    body: dict
    status: str
    written_at: str


class WritebackStore:
    """批次级幂等存储：批次指纹唯一约束 + 线程锁并发防护 + 审计留痕。

    重复投递同一 batch_ref|pattern_id **不产生第二份报告**（指纹唯一约束：
    `store_if_absent` 在锁内原子 check-and-set）。审计只增不改，供并发
    防护核对（test_idempotency：多线程并发写同一批次 → 报告唯一 + 审计完整）。
    """

    def __init__(self) -> None:
        self._reports: dict[str, StoredReport] = {}
        self._lock = threading.Lock()
        self._audit: list[dict] = []

    @staticmethod
    def fingerprint(batch_ref: str, pattern_id: str) -> str:
        """批次指纹 = sha256(batch_ref|pattern_id)（与出站幂等键同口径）。"""

        return idempotency_key(batch_ref, pattern_id)

    def get(self, batch_ref: str, pattern_id: str) -> StoredReport | None:
        with self._lock:
            return self._reports.get(self.fingerprint(batch_ref, pattern_id))

    def store_if_absent(
        self, batch_ref: str, pattern_id: str, body: dict, status: str
    ) -> tuple[bool, StoredReport]:
        """幂等写入：指纹已存在 → (False, 既有报告)；否则原子写入 → (True, 新报告)。

        锁内 check-and-set，多线程并发写同一批次只产生一份报告。
        """

        fp = self.fingerprint(batch_ref, pattern_id)
        with self._lock:
            existing = self._reports.get(fp)
            if existing is not None:
                return False, existing
            report = StoredReport(
                fingerprint=fp, batch_ref=batch_ref, pattern_id=pattern_id,
                body=body, status=status, written_at=_now_iso(),
            )
            self._reports[fp] = report
            self._audit.append(
                {
                    "action": "stored",
                    "fingerprint": fp,
                    "batch_ref": batch_ref,
                    "pattern_id": pattern_id,
                    "status": status,
                    "written_at": report.written_at,
                }
            )
            return True, report

    def audit_trail(self) -> tuple[dict, ...]:
        with self._lock:
            return tuple(self._audit)

    def report_count(self) -> int:
        with self._lock:
            return len(self._reports)


class WritebackCoordinator:
    """写回协调：客户端出站 + 批次级幂等存储（重复投递不产生第二份报告）。"""

    def __init__(self, client: WritebackClient, store: WritebackStore) -> None:
        self._client = client
        self._store = store

    @property
    def store(self) -> WritebackStore:
        return self._store

    def write_back(self, request: WritebackRequest) -> WritebackResult:
        """写回一个模式族：批次指纹已存在 → 幂等命中不重发；否则出站 + 存储。

        出站前**二次脱敏扫描**（Task 40 写回路径）：命中可识别信息即阻断
        写回并落 rejected（不截断、不打码后继续用）。
        """

        existing = self._store.get(request.batch_ref, request.pattern_id)
        if existing is not None:
            return WritebackResult(
                status=STATUS_IDEMPOTENT_HIT, http_status=None, body=existing.body,
                error_code=ErrorCode.DUPLICATE_IDEMPOTENCY.value, attempts=0, alert=None,
                detail="批次指纹已存在，幂等命中不重发（不产生第二份报告）",
            )
        # 写回前二次脱敏扫描：命中阻断写回
        from .sanitize import scan_writeback_body

        scan = scan_writeback_body(request.to_body())
        if scan.has_pii:
            logger.warning(
                "写回被脱敏扫描阻断 pattern_id=%s：%s", request.pattern_id, scan.reject_reason
            )
            return WritebackResult(
                status=STATUS_REJECTED, http_status=None, body=None,
                error_code="sanitize_blocked", attempts=0, alert=None,
                detail=f"脱敏扫描阻断写回（整条拒收，不写出院外）：{scan.reject_reason}",
            )
        result = self._client.write_back(request)
        if result.status in (STATUS_WRITTEN_BACK, STATUS_IDEMPOTENT_HIT):
            # 出站成功（或幂等命中）才落存储；rejected/pending 不落（待人工重试）
            self._store.store_if_absent(
                request.batch_ref, request.pattern_id, request.to_body(), result.status
            )
        return result
