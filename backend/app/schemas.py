"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 工作流动作（如样管检测确认）需要携带实测值、试管 id、request_id 等附加字段，
    # 统一允许额外字段并由领域服务按别名读取。
    model_config = {"extra": "allow"}

    action: str
    remark: str | None = None
    data: dict[str, Any] | None = None
