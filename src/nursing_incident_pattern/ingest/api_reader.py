"""A2 取数适配层：EMR / 护理信息系统正式接口 → 统一 `IncidentEvent`。

落地 spec.md 2.1 A2：向院内 EMR / 护理信息系统的正式接口取事件台账——

    GET {EMR_BASE_URL}/api/v1/nursing-incidents?batch={批次号}&cursor={游标}
    Authorization: Bearer $EMR_API_TOKEN

字段映射（spec 2.1 A2 最小字段）：`incident_no` / `dept_code` /
`reported_at` / `narrative` / `dept_dict_version` → 统一内部结构。

四条失败路径必须可区分、不静默（spec 2.1 A2「必须实现的失败路径」）：

* **401/403** → `ApiAuthError`：凭据缺失或无权，**显式报错并提示配置项**
  （不降级为静默跳过，也不混同为「模型不可达」那种可降级错误）；
* **超时** → 指数退避重试 ≤ `max_retries`（默认 2）；
* **部分页失败**（重试超次 / 连接错 / 5xx）→ 记缺页、置
  `coverage_incomplete`，**该批不得被当作完整批次入分析**（顶栏告警在
  Task 47，CLI 闸门在 cmd_index）；游标链断裂后无法续取，记录缺页即停；
* **字典版本漂移** → 事件 `dept_dict_version` 与批次元数据记录的不一致
  → 标「无法归属」候选（`dept_unattributable=True` + 进
  `unattributable` 清单），单独列出，不猜不并。

凭据只从环境变量读（`EMR_BASE_URL` / `EMR_API_TOKEN`），不硬编码、不落
日志。对端本轮未实连：契约测试用 `tests/fake_servers/` 的协议替身
（httpx.MockTransport），真实端点按本规范接入时走同一 reader。
"""

from __future__ import annotations

import logging
import os
import time

import httpx

from ..models import (
    BatchReadResult,
    ErrorCode,
    IncidentEvent,
    IngestStatus,
    SourceChannel,
)
from .base import IncidentReader
from .file_reader import normalize_date

logger = logging.getLogger(__name__)

#: 接口路径（相对 base_url）。
INCIDENTS_PATH = "/api/v1/nursing-incidents"

#: 默认重试次数（超时退避重试 ≤2）。
DEFAULT_MAX_RETRIES = 2

#: 默认退避基数（秒）；测试置 0 避免真等待。
DEFAULT_BACKOFF_BASE = 0.5


class IngestApiError(RuntimeError):
    """A2 接口错误基类：携带统一错误码与可操作提示。"""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ApiAuthError(IngestApiError):
    """401/403 或凭据未配置：显式报错，提示缺哪个环境变量。"""


class ApiPageError(IngestApiError):
    """单页重试超次失败：记缺页、置覆盖不全（部分页失败）。"""


class ApiEMRReader(IncidentReader):
    """EMR 正式接口读取器（A2）。

    主入口是 `fetch_batch(batch_ref)`（接口取数，不读投递目录）；
    `read_batch` / `read_file` 仅为满足 `IncidentReader` 契约而保留，
    A2 通道下抛出明确错误（A2 不从目录取数）。
    """

    def __init__(
        self,
        batch_ref: str,
        base_url: str | None = None,
        api_token: str | None = None,
        dict_version: str | None = None,
        client: httpx.Client | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        sleep=time.sleep,
    ) -> None:
        super().__init__(SourceChannel.API)
        self.batch_ref = batch_ref
        self._base_url = (base_url if base_url is not None else os.environ.get("EMR_BASE_URL", "")).strip()
        self._token = (api_token if api_token is not None else os.environ.get("EMR_API_TOKEN", "")).strip()
        self._dict_version = dict_version  # 期望字典版本；None → 从首页响应取
        self._client = client
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._sleep = sleep
        # 批次元数据（分页与覆盖）
        self._pages_fetched = 0
        self._page_size = 0
        self._missing_pages: list[int] = []
        self._coverage_incomplete = False
        self._unattributable: list[str] = []
        self._bad_rows = 0

    # -- IncidentReader 契约（A2 不从目录取数）-------------------------------

    def read_file(self, path) -> list[IncidentEvent]:  # pragma: no cover - A2 不用
        raise IngestApiError(
            ErrorCode.PARTIAL_PAGE,
            "A2 正式接口通道不从投递目录取数，请用 fetch_batch(batch_ref)",
        )

    def missing_columns(self) -> dict[str, list[str]]:  # pragma: no cover
        return {}

    def read_batch(self, inbox, batch_ref: str) -> BatchReadResult:  # pragma: no cover
        # A2 是接口通道，不读投递目录；误用直接报错，避免静默 rglob 空目录
        raise IngestApiError(
            ErrorCode.PARTIAL_PAGE,
            "A2 正式接口通道请用 fetch_batch(batch_ref)，不支持 read_batch(inbox)",
        )

    # -- 主入口 -------------------------------------------------------------

    def fetch_batch(self, batch_ref: str | None = None) -> BatchReadResult:
        """游标遍历取全量页，产出统一事件结构 + 分页/覆盖元数据。"""

        ref = batch_ref or self.batch_ref
        if not self._base_url:
            raise ApiAuthError(
                ErrorCode.AUTH_UNAUTHORIZED,
                "EMR_BASE_URL 未配置：请设置环境变量 EMR_BASE_URL（见 .env.example）",
            )
        if not self._token:
            raise ApiAuthError(
                ErrorCode.AUTH_UNAUTHORIZED,
                "EMR_API_TOKEN 未配置：凭据缺失显式报错，不静默跳过（请设置环境变量 EMR_API_TOKEN）",
            )

        events: list[IncidentEvent] = []
        cursor: str | None = None
        page = 0
        client = self._ensure_client()

        try:
            while True:
                page += 1
                params: dict[str, str] = {"batch": ref}
                if cursor:
                    params["cursor"] = cursor
                try:
                    payload = self._get_page(client, params, page)
                except ApiAuthError:
                    raise  # 凭据问题硬报错，传播出去（不记缺页、不静默）
                except IngestApiError as exc:
                    if isinstance(exc, ApiPageError):
                        # 部分页失败：记缺页、置覆盖不全、停（游标链已断）
                        self._coverage_incomplete = True
                        self._missing_pages.append(page)
                        logger.warning(
                            "批次 %s 第 %s 页失败，覆盖不全：%s", ref, page, exc.message
                        )
                        break
                    raise
                self._pages_fetched = page

                page_dict_version = payload.get("dept_dict_version")
                if self._dict_version is None and page_dict_version:
                    self._dict_version = str(page_dict_version)
                self._page_size = int(payload.get("page_size", self._page_size) or 0)

                incidents = payload.get("incidents", [])
                if not isinstance(incidents, list):
                    raise IngestApiError(
                        ErrorCode.SCHEMA_INVALID,
                        f"第 {page} 页 incidents 不是数组",
                    )
                for incident in incidents:
                    event = self._to_event(incident, ref)
                    if event is not None:
                        events.append(event)

                cursor = payload.get("next_cursor")
                if not cursor:
                    break
        finally:
            if self._client is None:
                client.close()

        return BatchReadResult(
            batch_ref=ref,
            events=events,
            files_seen=0,
            files_failed=0,
            bad_rows=self._bad_rows,
            pages_fetched=self._pages_fetched,
            page_size=self._page_size,
            coverage_incomplete=self._coverage_incomplete,
            missing_pages=list(self._missing_pages),
            unattributable=list(self._unattributable),
        )

    # -- 单页请求（含退避重试）----------------------------------------------

    def _ensure_client(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=30.0)

    def _get_page(self, client: httpx.Client, params: dict[str, str], page: int) -> dict:
        url = f"{self._base_url}{INCIDENTS_PATH}"
        headers = {"Authorization": f"Bearer {self._token}"}
        last_error: tuple[str, object] | None = None

        for attempt in range(self._max_retries + 1):
            try:
                response = client.get(url, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                last_error = ("timeout", exc)
            except httpx.HTTPError as exc:
                last_error = ("connection", exc)
            else:
                status = response.status_code
                if status in (401, 403):
                    code = (
                        ErrorCode.AUTH_UNAUTHORIZED
                        if status == 401
                        else ErrorCode.AUTH_FORBIDDEN
                    )
                    raise ApiAuthError(
                        code,
                        f"EMR 接口鉴权失败（HTTP {status}）：请检查 EMR_API_TOKEN 是否有效、"
                        f"端点是否授权（401 凭据缺失/失效，403 无权）",
                    )
                if status == 200:
                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise IngestApiError(
                            ErrorCode.SCHEMA_INVALID, f"第 {page} 页响应不是合法 JSON：{exc}"
                        ) from exc
                    if not isinstance(payload, dict):
                        raise IngestApiError(
                            ErrorCode.SCHEMA_INVALID, f"第 {page} 页响应顶层不是 JSON 对象"
                        )
                    return payload
                if status >= 500:
                    last_error = ("server", f"HTTP {status}")
                else:
                    # 其余 4xx（400/404/422…）：客户端/配置错，硬报错不重试
                    raise IngestApiError(
                        ErrorCode.PARTIAL_PAGE,
                        f"第 {page} 页返回意外状态码 HTTP {status}",
                    )
            # 可重试错误（timeout / connection / 5xx）：退避后重试
            if attempt < self._max_retries:
                self._sleep(self._backoff_base * (2**attempt))

        kind, detail = last_error if last_error else ("unknown", None)
        raise ApiPageError(
            ErrorCode.TIMEOUT if kind == "timeout" else ErrorCode.PARTIAL_PAGE,
            f"第 {page} 页请求失败（{kind}，已重试 {self._max_retries} 次）：{detail}",
        )

    # -- 行 → 事件 ----------------------------------------------------------

    def _to_event(self, incident: dict, batch_ref: str) -> IncidentEvent | None:
        if not isinstance(incident, dict):
            self._bad_rows += 1
            logger.warning("坏行：接口返回的事件不是对象，跳过")
            return None
        incident_no = str(incident.get("incident_no", "")).strip()
        if not incident_no:
            self._bad_rows += 1
            logger.warning("坏行：缺 incident_no，跳过")
            return None

        narrative = str(incident.get("narrative", "")).strip()
        dict_version = str(incident.get("dept_dict_version", "")).strip()
        status = IngestStatus.OK
        reject_reason = ""
        if not narrative:
            status = IngestStatus.UNPARSABLE
            reject_reason = "事件经过为空"

        # 字典版本漂移检测：与批次元数据记录的不一致 → 无法归属候选
        unattributable = bool(
            self._dict_version and dict_version and dict_version != self._dict_version
        )
        if unattributable:
            self._unattributable.append(incident_no)

        return IncidentEvent(
            batch_ref=batch_ref,
            incident_no=incident_no,
            dept_code=str(incident.get("dept_code", "")).strip(),
            dept_dict_version=dict_version,
            reported_at=normalize_date(str(incident.get("reported_at", "")).strip()),
            narrative=narrative,
            source_channel=self.source_channel,
            ingest_status=status,
            reject_reason=reject_reason,
            source_file=INCIDENTS_PATH,
            source_line=0,  # 接口通道无物理行号；证据行号锚点在写回体另行携带
            dept_unattributable=unattributable,
        )
