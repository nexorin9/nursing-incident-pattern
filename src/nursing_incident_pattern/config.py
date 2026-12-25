"""运行配置：全部来自环境变量与命令行，不在代码里写死路径与凭据。

凭据位（院内接口与写回）由 `.env.example` 列出，本模块只负责读取与校验
「存在与否」，不打印明文。窗口与 CLI 共用同一份配置。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .ingest.file_reader import DEFAULT_ENCODING_CHAIN


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class AppConfig:
    """一次运行所需的配置。"""

    inbox_dir: Path
    out_csv: Path
    batch_ref: str
    encoding_chain: tuple[str, ...]

    @property
    def credentials_present(self) -> dict[str, bool]:
        """各凭据位是否存在（只报存在与否，不报值）。"""

        return {
            "EMR_API_TOKEN": bool(_env("EMR_API_TOKEN")),
            "NURSING_QC_TOKEN": bool(_env("NURSING_QC_TOKEN")),
            "MODEL_API_KEY": bool(_env("MODEL_API_KEY")),
        }


@dataclass(frozen=True)
class ModelConfig:
    """模型网关配置（OpenAI-compatible，provider-neutral）。

    全部来自环境变量（.env.example 列出），不硬编码、不落日志；
    `api_key` 只用于出站请求头，打印/日志一律走 `masked` 视图。
    """

    base_url: str
    api_key: str
    model: str
    embed_model: str
    timeout_s: float

    @property
    def masked(self) -> dict[str, object]:
        """脱敏视图（doctor / 日志 / 异常消息共用）。"""

        return {
            "base_url": self.base_url or "«未配置»",
            "api_key": mask_secret(self.api_key),
            "model": self.model or "«未配置»",
            "embed_model": self.embed_model or "«未配置»",
            "timeout_s": self.timeout_s,
        }


def mask_secret(value: str) -> str:
    """密钥脱敏：只报「存在与否 + 长度档位」，绝不报明文（源 redact 同语义）。"""

    if not value:
        return "«未配置»"
    return f"«已配置，{len(value)} 字符»"


def load_model_config() -> ModelConfig:
    """装配模型配置：MODEL_BASE_URL / MODEL_API_KEY / MODEL_NAME /
    MODEL_EMBED_NAME / MODEL_TIMEOUT_S（缺省 30s）。"""

    timeout_raw = _env("MODEL_TIMEOUT_S", "30")
    try:
        timeout_s = float(timeout_raw)
    except ValueError:
        timeout_s = 30.0
    if timeout_s <= 0:
        timeout_s = 30.0
    return ModelConfig(
        base_url=_env("MODEL_BASE_URL"),
        api_key=_env("MODEL_API_KEY"),
        model=_env("MODEL_NAME"),
        embed_model=_env("MODEL_EMBED_NAME"),
        timeout_s=timeout_s,
    )


def load_config(
    inbox: str | None = None,
    out: str | None = None,
    batch: str | None = None,
) -> AppConfig:
    """装配配置：命令行 > 环境变量 > 默认值。"""

    inbox_dir = Path(inbox or _env("NIP_INBOX_DIR", "inbox")).expanduser()
    out_csv = Path(out or _env("NIP_OUT_CSV", "out/patterns.csv")).expanduser()
    batch_ref = batch or _env("NIP_BATCH_REF", "") or inbox_dir.name
    chain_raw = _env("NIP_ENCODING_CHAIN", "")
    chain = tuple(part.strip() for part in chain_raw.split(",") if part.strip()) or DEFAULT_ENCODING_CHAIN
    return AppConfig(
        inbox_dir=inbox_dir,
        out_csv=out_csv,
        batch_ref=batch_ref,
        encoding_chain=chain,
    )
