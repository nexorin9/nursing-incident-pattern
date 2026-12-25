"""共享异常层次（模型网关 / 业务层共同契约）。

业务层只依赖本模块的异常语义，不依赖任何厂商 SDK 或 httpx 细节：

* `ModelUnreachableError` —— 模型不可达（连接失败 / 超时 / 5xx）。
  降级路径的触发器：命名与说明标「未生成（模型不可达）」，模式族状态
  停在 draft 不推进（Task 12/44 有专门断言）。
* `ModelAuthError` —— 401/403：凭据缺失或无权。**显式报错，不静默跳过、
  不降级为「模型不可达」**——凭据问题要人看得见。
* `ModelRateLimitedError` —— 429：限流（Task 41 的限流中间件消费）。
* `ModelSchemaError` —— 响应体不合约定 schema（schema_invalid）：
  Task 19 的重试一次 → 人工待办分流消费本异常。
* `GatewayError` —— 其余网关错误的基类。
"""

from __future__ import annotations


class GatewayError(RuntimeError):
    """模型网关错误基类。"""


class ModelUnreachableError(GatewayError):
    """模型不可达：连接失败 / 超时 / 5xx。"""


class ModelAuthError(GatewayError):
    """凭据缺失或无权（401/403）：显式报错，不静默。"""


class ModelRateLimitedError(GatewayError):
    """限流（429）：重试/限流中间件消费。"""


class ModelSchemaError(GatewayError):
    """响应体不合约定 schema（schema_invalid）。"""
