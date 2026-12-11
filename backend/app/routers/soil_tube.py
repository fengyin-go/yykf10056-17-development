"""测土样管批量交割专用接口。

路由同时挂在 /api/soil-tube 与 /api/soiltube 两套前缀下（后者与通用资源路由
共享模块 key，但本路由先注册，字面量子路径优先于 /api/{module}/{entry_id}）。
所有业务判定都在 app.services.soil_tube 中，这里只做报文收发。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from app.services.soil_tube import WorkflowError, tube_domain

router = APIRouter(tags=["测土样管批量交割"])


class CmdPayload(BaseModel):
    """宽松命令报文：声明常用字段，其余中文/扩展字段通过 extra 透传。"""

    model_config = ConfigDict(extra="allow")

    request_id: str | None = None
    actor: str | None = None
    operator: str | None = None
    applicant: str | None = None
    by: str | None = None
    note: str | None = None
    remark: str | None = None
    reason: str | None = None
    batch_id: int | str | None = None
    tube_id: int | str | None = None
    tube_ids: list[Any] | None = None
    positions: list[Any] | None = None
    position: int | str | None = None
    field_id: str | None = None
    group_key: str | None = None
    soil_id: int | str | None = None
    accepted_by: str | None = None
    opened_by: str | None = None
    confirmed_by: str | None = None
    sampling_leader: str | None = None
    tubes: list[dict[str, Any]] | None = None
    tube: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    measured: dict[str, Any] | None = None
    values: dict[str, Any] | None = None
    all: bool | None = None
    scope: str | None = None


def data_of(payload: CmdPayload) -> dict[str, Any]:
    return payload.model_dump()


# ---------------- 元信息与清单列表 ----------------


@router.get("/api/soil-tube/meta")
def workflow_meta() -> dict[str, Any]:
    return tube_domain.meta()


@router.get("/api/soil-tube")
@router.get("/api/soil-tube/batches")
@router.get("/api/soiltube/batches")
def list_batches(
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    return tube_domain.list_batches_page(keyword=keyword, status=status, page=page, size=size)


@router.post("/api/soil-tube/batches")
@router.post("/api/soiltube/batches")
def create_batch(payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.create_batch(data_of(payload))


# ---------------- 接收清单（原单）复查 ----------------


@router.get("/api/soil-tube/batches/{batch_id}")
@router.get("/api/soil-tube/receipts/{batch_id}")
@router.get("/api/soiltube/batches/{batch_id}")
def get_batch(batch_id: int) -> dict[str, Any]:
    detail = tube_domain.get_batch_detail(batch_id)
    if detail is None:
        raise WorkflowError(f"样管交割批次/接收清单 {batch_id} 不存在", code="BATCH_NOT_FOUND", http_status=404)
    return {"ok": True, "batch": detail, **{k: v for k, v in detail.items() if k in ("readiness", "整组条件")}}


@router.get("/api/soil-tube/batches/{batch_id}/receipt")
def get_batch_receipt_sheet(batch_id: int) -> dict[str, Any]:
    detail = tube_domain.get_batch_detail(batch_id)
    if detail is None:
        raise WorkflowError(f"样管检测接收清单 {batch_id} 不存在", code="BATCH_NOT_FOUND", http_status=404)
    return {"ok": True, "receipt_sheet": detail}


# ---------------- 清单受理 / 签收 ----------------


@router.post("/api/soil-tube/batches/{batch_id}/accept")
@router.post("/api/soil-tube/batches/{batch_id}/sign")
@router.post("/api/soil-tube/batches/{batch_id}/receive")
@router.post("/api/soiltube/batches/{batch_id}/accept")
def accept_batch(batch_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.accept_batch(batch_id, data_of(payload))


@router.post("/api/soil-tube/tubes/{tube_id}/accept")
@router.post("/api/soiltube/tubes/{tube_id}/accept")
def accept_tube(tube_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.accept_tube(tube_id, data_of(payload))


# ---------------- 开检与单管检测确认 ----------------


@router.post("/api/soil-tube/tubes/{tube_id}/open")
@router.post("/api/soiltube/tubes/{tube_id}/open")
def open_tube(tube_id: int, payload: CmdPayload | None = None) -> dict[str, Any]:
    return tube_domain.open_tube(tube_id, data_of(payload) if payload is not None else {})


@router.post("/api/soil-tube/tubes/{tube_id}/confirm")
@router.post("/api/soil-tube/tubes/{tube_id}/result")
@router.post("/api/soiltube/tubes/{tube_id}/confirm")
def confirm_tube(tube_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.confirm_tube(tube_id, data_of(payload))


@router.get("/api/soil-tube/tubes/{tube_id}")
@router.get("/api/soiltube/tubes/{tube_id}")
def get_tube(tube_id: int) -> dict[str, Any]:
    detail = tube_domain.get_tube_detail(tube_id)
    if detail is None:
        raise WorkflowError(f"样管 {tube_id} 不存在", code="TUBE_NOT_FOUND", http_status=404)
    return {"ok": True, **detail}


# ---------------- 破管补采 ----------------


@router.post("/api/soil-tube/tubes/{tube_id}/replenish")
@router.post("/api/soiltube/tubes/{tube_id}/replenish")
def replenish_for_tube(tube_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.request_replenishment(tube_id=tube_id, payload=data_of(payload))


@router.post("/api/soil-tube/batches/{batch_id}/replenish")
@router.post("/api/soiltube/batches/{batch_id}/replenish")
def replenish_for_batch(batch_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.request_replenishment(batch_id=batch_id, payload=data_of(payload))


@router.post("/api/soil-tube/batches/{batch_id}/supplement")
@router.post("/api/soil-tube/batches/{batch_id}/tubes")
@router.post("/api/soiltube/batches/{batch_id}/supplement")
def supplement_batch_tube(batch_id: int, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.supplement_tube(batch_id, data_of(payload))


@router.post("/api/soil-tube/groups/{group_key}/supplement")
def supplement_group_tube(group_key: str, payload: CmdPayload) -> dict[str, Any]:
    return tube_domain.supplement_group(group_key, data_of(payload))


# ---------------- 整组采用（从测土配方发起） ----------------


@router.post("/api/soil-tube/batches/{batch_id}/adopt")
@router.post("/api/soiltube/batches/{batch_id}/adopt")
def adopt_batch(batch_id: int, payload: CmdPayload | None = None) -> dict[str, Any]:
    return tube_domain.adopt_batch(batch_id, data_of(payload) if payload is not None else {})


@router.post("/api/soil-tube/groups/{group_key}/adopt")
def adopt_group(group_key: str, payload: CmdPayload | None = None) -> dict[str, Any]:
    return tube_domain.adopt_group_key(group_key, data_of(payload) if payload is not None else {})


@router.post("/api/soil/{soil_id}/adopt-group")
def adopt_for_soil(soil_id: str, payload: CmdPayload | None = None) -> dict[str, Any]:
    return tube_domain.adopt_for_soil(soil_id, data_of(payload) if payload is not None else {})


@router.get("/api/soil/{soil_id}/sample-group")
def soil_sample_group(soil_id: str) -> dict[str, Any]:
    state = tube_domain._read_state()
    batch = tube_domain._find_batch_for_soil(state, soil_id)
    if batch is None:
        return {"ok": False, "code": "SOIL_NOT_LINKED",
                "message": f"测土配方 {soil_id} 尚未关联同田成组样管批次"}
    view = tube_domain.batch_view(batch)
    return {"ok": True, "soil_id": soil_id, "batch": view, "readiness": view["readiness"]}


# ---------------- 组状态复查 / 台账 / 回执恢复 ----------------


@router.get("/api/soil-tube/groups/{group_key}")
def get_group(group_key: str) -> dict[str, Any]:
    return tube_domain.get_group_view(group_key)


@router.get("/api/soil-tube/events")
def list_events(
    group_key: str | None = Query(default=None),
    batch_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return tube_domain.list_events(group_key=group_key, batch_id=batch_id, limit=limit)


@router.get("/api/soil-tube/receipt/{receipt_no}")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    receipt = tube_domain.get_receipt(receipt_no)
    if receipt is None:
        raise WorkflowError(f"回执 {receipt_no} 不存在", code="RECEIPT_NOT_FOUND", http_status=404)
    return {"ok": True, "receipt": receipt}
