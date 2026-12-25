"""模型网关包（M8）。

业务层入口：`from .gateway import ModelGateway`。异常语义统一在
`nursing_incident_pattern.errors`（本包 re-export 方便调用方）。
"""

from __future__ import annotations

from ..errors import (
    GatewayError,
    ModelAuthError,
    ModelRateLimitedError,
    ModelSchemaError,
    ModelUnreachableError,
)
from .model_gateway import DEFAULT_TIMEOUT_S, ModelGateway

__all__ = [
    "ModelGateway",
    "DEFAULT_TIMEOUT_S",
    "GatewayError",
    "ModelAuthError",
    "ModelRateLimitedError",
    "ModelSchemaError",
    "ModelUnreachableError",
]
