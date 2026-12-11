"""测土配方领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

新增“测土样管批量交割”链路后，测土配方记录可以关联同田三点样管组；
当三个采样点的单管结果齐备时，从本模块的「采用整组」动作把整组回执与
三点合用氮磷钾回写到配方记录。复杂流程在 app.services.soil_tube 中实现。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.soil_tube import ADOPT_ACTIONS, WorkflowError, tube_domain


class SoilService(BaseModuleService):
    MODULE = "soil"
    ENTITY = "测土配方"
    OPERATION_TERM = "确认测土"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "采样日期",
        "氮含量",
        "磷含量",
        "钾含量",
        "登记编号",
        "负责人",
        "生效版本",
        "备注说明",
        "样管批次编号",
        "接收清单号",
        "采样组编号",
        "整组采用回执",
        "整组采用状态",
    ]
    REQUIRED_FIELDS = ["采样日期", "氮含量", "磷含量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认测土": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, payload: Any = None) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        if action in ADOPT_ACTIONS:
            data: dict[str, Any] = {}
            if payload is not None:
                data = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
            actor = str(
                data.get("applicant") or data.get("actor") or data.get("operator")
                or data.get("发起岗") or "测土配方岗"
            )
            try:
                envelope = tube_domain.adopt_for_soil(entry_id, data, actor=actor)
            except WorkflowError as exc:
                return None, str(exc)
            if not envelope.get("ok", True):
                # 三点未齐备：返回 ok=false 与阻断原因，结构化状态可经样管接口复查。
                return None, envelope.get("message", "整组采用条件未满足")
            soil = envelope.get("soil") or {"id": entry_id}
            return soil, envelope.get("message", "整组采用回执已生成并回写测土配方")
        return super().run_action(entry_id, action, payload)
