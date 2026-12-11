"""测土样管批量交割模块：把 SoilTubeDomain 适配到统一资源路由骨架。

复杂的清单受理、开检、单管确认、补采、整组采用走 app.routers.soil_tube 的
专用接口；本类同时让 /api/soiltube 与通用工作台的列表/登记/动作分派可用。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.soil_tube import WorkflowError, tube_domain


class SoilTubeService(BaseModuleService):
    MODULE = "soiltube"
    ENTITY = "测土样管批量交割单"
    OPERATION_TERM = "批量交割"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "交割单号",
        "接收清单号",
        "田块编号",
        "采样组编号",
        "关联测土配方",
        "采样负责人",
        "采样日期",
        "应采点数",
        "已签收数",
        "已出值数",
        "整组状态",
        "备注说明",
    ]
    REQUIRED_FIELDS = ["田块编号"]
    STATUS_ORDER = [
        "破裂待补采",
        "待受理",
        "部分签收",
        "已签收待开检",
        "检测中",
        "检测完成待采用",
        "整组已采用",
    ]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        return tube_domain.query_batches(
            keyword=keyword, status=status, filters=filters, page=page, size=size
        )

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return tube_domain.get_batch_detail(entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 业务规则拒绝（田块不一致、实物重复等）抛 WorkflowError，由全局处理器
        # 转成 {ok:false, code, message}；缺田块编号在这里按通用契约返回 missing。
        if not str(values.get("田块编号") or values.get("field_id") or "").strip():
            return None, ["田块编号"]
        envelope = tube_domain.create_batch(values)
        return envelope["batch_summary"], []

    def run_action(self, entry_id: int, action: str, payload: Any = None) -> tuple[dict[str, Any] | None, str]:
        data: dict[str, Any] = {}
        if payload is not None:
            if hasattr(payload, "model_dump"):
                data = payload.model_dump()
            elif isinstance(payload, dict):
                data = payload
        try:
            envelope = tube_domain.generic_action(entry_id, action, data)
        except WorkflowError as exc:
            return None, str(exc)
        if not envelope.get("ok", True):
            return None, envelope.get("message", "动作未通过业务校验")
        entry = envelope.get("batch_summary") or envelope.get("batch") or {"id": entry_id}
        return entry, envelope.get("message", f"{self.ENTITY}动作已完成")

    def domain_snapshot(self) -> dict[str, Any]:
        state = tube_domain._read_state()
        batches = state["batches"]
        by_status: dict[str, int] = {}
        abnormal = 0
        for batch in batches:
            summary = tube_domain.summary_view(batch)
            by_status[summary["status"]] = by_status.get(summary["status"], 0) + 1
            abnormal += int(bool(summary.get("abnormal")))
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": "测土样管批量交割单与样管检测接收清单",
            "count": len(batches),
            "by_status": by_status,
            "abnormal": abnormal,
        }
