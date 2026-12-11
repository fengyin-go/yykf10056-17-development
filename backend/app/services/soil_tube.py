"""测土样管批量交割领域服务。

链路：同田成组采样 -> 采样负责人按采样位置批量录入试管 -> 生成样管检测接收清单
-> 化验台在清单上实际受理/签收、开检、提交单管检测确认 -> 三点结果齐备后从
测土配方发起整组采用，单管结果与整组采用条件回写测土配方记录。

本模块只放业务规则与持久化，路由层不做判断。所有写操作在进程内锁 + SQLite
BEGIN IMMEDIATE 事务中串行化，并维护只增事件台账（seq 即真实提交先后）。

对应验收场景的硬不变量：
1. 采样组固定属于一个田块；不同田块的同号试管不能计入本次现场采样。
2. 同一支实物试管（唯一物理身份）只能交割/受理一次，不能再次登记成另一支。
3. 整组采用要求三个采样点各有一支“已检测且有实测值”的有效试管；
   一管完整结果不能冒充三点齐备的配方结论。
4. 检测确认按试管 + request_id 幂等；响应丢失后重开原接收单可恢复原记录，
   重试不会新增试管或结果。
5. 并发的“第一支检测确认”与“整组采用申请”按提交顺序入账，各自拿到带 seq
   的回执；条件不满足的采用申请拿到不可继续的阻断回执。
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from app.store import store

MODULE_KEY = "soiltube"
REQUIRED_POINTS = 3

# 批次（接收清单）状态
BATCH_BROKEN = "破裂待补采"
BATCH_PENDING = "待受理"
BATCH_PARTIAL = "部分签收"
BATCH_SIGNED = "已签收待开检"
BATCH_TESTING = "检测中"
BATCH_READY = "检测完成待采用"
BATCH_ADOPTED = "整组已采用"

# 单管状态
TUBE_BROKEN = "破裂待处理"
TUBE_REGISTERED = "待受理"
TUBE_ACCEPTED = "已受理"
TUBE_TESTING = "检测中"
TUBE_TESTED = "已检测"

ADOPT_ACTIONS = {
    "采用整组",
    "发起采用整组",
    "整组采用",
    "申请采用整组",
    "三点合用采用",
    "发起三点合用结果",
}

NUTRIENT_ALIASES: dict[str, list[str]] = {
    "氮": ["氮", "氮含量", "全氮", "碱解氮", "N", "nitrogen"],
    "磷": ["磷", "磷含量", "有效磷", "P", "phosphorus"],
    "钾": ["钾", "钾含量", "速效钾", "K", "potassium"],
}


class WorkflowError(Exception):
    """业务规则拒绝；默认按本项目约定以 HTTP 200 + ok=false 返回。"""

    def __init__(self, message: str, code: str = "WORKFLOW_REJECTED", http_status: int = 200):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def pick(data: Any, *keys: str, default: Any = None) -> Any:
    """从 dict 中按多个别名取第一个非空值。"""
    if not isinstance(data, dict):
        return default
    for key in keys:
        if key in data and data[key] is not None and str(data[key]).strip() != "":
            return data[key]
    return default


def to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    match = re.search(r"-?\d+", str(value).replace(",", ""))
    return int(match.group()) if match else None


def to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if value is None:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match.group()) if match else None


def as_int_or_none(value: Any) -> int | None:
    number = to_int(value)
    return number if number is not None and str(value).strip() != "" else None


def fresh_state() -> dict[str, Any]:
    return {
        "version": 1,
        "seq": 0,
        "next_batch_id": 1,
        "next_tube_id": 1001,
        "next_replenish_id": 1,
        "next_adoption_id": 1,
        "batches": [],
        "events": [],
        "receipts": {},
        "idempotency": {},
    }


def extract_measurement(data: dict[str, Any]) -> dict[str, Any]:
    """从多种载荷形态中提取氮磷钾实测值或自由文本结果。"""
    candidates: list[dict[str, Any]] = [data]
    for key in ("result", "measured", "values", "检测结果", "实测结果", "检测值"):
        nested = data.get(key)
        if isinstance(nested, dict):
            candidates.append(nested)
        elif isinstance(nested, str) and key in ("检测结果", "实测结果", "检测值"):
            pass
    nutrients: dict[str, dict[str, Any]] = {}
    for canon, aliases in NUTRIENT_ALIASES.items():
        raw: Any = None
        for candidate in candidates:
            for alias in aliases:
                if alias in candidate and candidate[alias] not in (None, ""):
                    raw = candidate[alias]
                    break
            if raw is not None:
                break
        if raw is not None:
            nutrients[canon] = {"raw": raw, "numeric": to_number(raw)}
    text = pick(data, "检测结果", "result_text", "resultText", "实测结果", "结论", "result")
    if isinstance(text, dict):
        text = json.dumps(text, ensure_ascii=False)
    return {"nutrients": nutrients, "text": str(text) if text is not None else None}


def normalize_tube(raw: Any, batch_field: str) -> dict[str, Any]:
    """把录入的试管条目归一化为内部结构，并执行田块一致性校验。"""
    if not isinstance(raw, dict):
        raise WorkflowError("试管条目必须是对象", code="BAD_TUBE")
    position = to_int(pick(raw, "position", "采样位置", "点位", "采样点序号", "point", "point_no", "位置"))
    if position is None:
        raise WorkflowError("缺少采样位置（position / 采样位置）", code="TUBE_POSITION_REQUIRED")
    tube_no = str(
        pick(raw, "tube_no", "管号", "位置号", "试管号(管号)", "label", "no")
        or str(position)
    ).strip()
    physical_id = str(
        pick(
            raw,
            "physical_id",
            "physical",
            "tube_uid",
            "tube_code",
            "barcode",
            "条码",
            "试管条码",
            "实物条码",
            "实物编号",
            "试管编码",
            "试管编号",
        )
        or ""
    ).strip()
    condition_raw = str(pick(raw, "condition", "完好情况", "外观状态", "状况", "condition_note") or "完整").strip()
    broken = any(word in condition_raw for word in ("破裂", "破碎", "破损", "裂", "碎"))
    tube_field = str(pick(raw, "field_id", "田块编号", "field", "地块编号", "所属田块") or batch_field or "").strip()
    if not tube_field:
        raise WorkflowError("缺少田块编号（field_id / 田块编号）", code="FIELD_REQUIRED")
    if batch_field and tube_field != str(batch_field):
        raise WorkflowError(
            f"不同田块的同号试管不能计入本次现场采样：该试管所属田块为 {tube_field}，"
            f"而本组采样田块为 {batch_field}",
            code="CROSS_FIELD_TUBE",
        )
    return {
        "position": position,
        "tube_no": tube_no,
        "physical_id": physical_id,
        "condition": "破裂" if broken else "完整",
        "broken": broken,
        "field_id": tube_field,
        "note": str(pick(raw, "note", "备注", "说明") or ""),
    }


def point_tubes(batch: dict[str, Any], position: int) -> list[dict[str, Any]]:
    return [t for t in batch.get("tubes", []) if to_int(t.get("position")) == position]


def effective_tube(tubes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """同一采样点可能有原管 + 补采管，取当前有效管（优先未破裂的最新管）。"""
    if not tubes:
        return None
    intact = [t for t in tubes if t.get("status") != TUBE_BROKEN]
    pool = intact or list(tubes)
    return sorted(pool, key=lambda t: int(t.get("id", 0)))[-1]


class SoilTubeDomain:
    """测土样管批量交割聚合：一个 soiltube 模块行保存整份状态文档（单元素列表）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # ---------- 持久化 ----------

    @contextmanager
    def _tx(self):
        db = sqlite3.connect(str(store.path), timeout=10)
        try:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db)
            yield db, state
            payload = json.dumps([state], ensure_ascii=False)
            db.execute(
                "INSERT INTO modules(name, records) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                (MODULE_KEY, payload),
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _load_state(db: sqlite3.Connection) -> dict[str, Any]:
        row = db.execute("SELECT records FROM modules WHERE name=?", (MODULE_KEY,)).fetchone()
        if not row:
            return fresh_state()
        data = json.loads(row[0])
        if isinstance(data, list):
            return data[0] if data and isinstance(data[0], dict) else fresh_state()
        if isinstance(data, dict):
            return data
        return fresh_state()

    def _read_state(self) -> dict[str, Any]:
        with sqlite3.connect(str(store.path), timeout=10) as db:
            return self._load_state(db)

    def _execute(self, request_id: Any, action: str, fn):
        """串行化命令：锁 + 事务 + request_id 幂等重放。"""
        request_id = str(request_id) if request_id else None
        with self._lock:
            with self._tx() as (db, state):
                if request_id and request_id in state.get("idempotency", {}):
                    envelope = copy.deepcopy(state["idempotency"][request_id]["envelope"])
                    envelope["replayed"] = True
                    envelope["idempotent"] = True
                    return envelope
                envelope = fn(db, state)
                if request_id and isinstance(envelope, dict):
                    state["idempotency"][request_id] = {"action": action, "envelope": copy.deepcopy(envelope)}
                return envelope

    # ---------- 台账与回执 ----------

    @staticmethod
    def _record(
        state: dict[str, Any],
        *,
        action: str,
        actor: str,
        ok: bool,
        message: str,
        code: str = "OK",
        target_type: str | None = None,
        target_id: Any = None,
        batch_id: int | None = None,
        group_key: str | None = None,
        detail: dict[str, Any] | None = None,
        kind: str = "command",
        continuable: bool | None = None,
    ) -> dict[str, Any]:
        state["seq"] += 1
        seq = state["seq"]
        at = now_str()
        receipt_no = f"HZ-{seq:06d}"
        event = {
            "seq": seq,
            "at": at,
            "actor": actor or "经办",
            "action": action,
            "ok": ok,
            "code": code,
            "message": message,
            "target_type": target_type,
            "target_id": target_id,
            "batch_id": batch_id,
            "group_key": group_key,
            "detail": detail or {},
        }
        state["events"].append(event)
        receipt = {
            "receipt_no": receipt_no,
            "seq": seq,
            "at": at,
            "action": action,
            "actor": event["actor"],
            "ok": ok,
            "code": code,
            "message": message,
            "kind": kind,
            "continuable": ok if continuable is None else continuable,
            "target_type": target_type,
            "target_id": target_id,
            "batch_id": batch_id,
            "group_key": group_key,
        }
        state["receipts"][receipt_no] = receipt
        return receipt

    # ---------- 查找 ----------

    @staticmethod
    def _find_batch(state: dict[str, Any], batch_id: Any) -> dict[str, Any]:
        bid = to_int(batch_id)
        batch = next((b for b in state["batches"] if b.get("id") == bid), None)
        if batch is None:
            raise WorkflowError(f"样管交割批次/接收清单 {batch_id} 不存在", code="BATCH_NOT_FOUND", http_status=404)
        return batch

    @staticmethod
    def _find_tube(state: dict[str, Any], tube_id: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        tid = to_int(tube_id)
        for batch in state["batches"]:
            tube = next((t for t in batch["tubes"] if t.get("id") == tid), None)
            if tube is not None:
                return batch, tube
        raise WorkflowError(f"样管 {tube_id} 不存在或不在任何接收清单上", code="TUBE_NOT_FOUND", http_status=404)

    @staticmethod
    def _find_batch_by_group(state: dict[str, Any], group_key: str) -> dict[str, Any]:
        batch = next((b for b in state["batches"] if b.get("group_key") == group_key), None)
        if batch is None:
            raise WorkflowError(f"采样组 {group_key} 没有批量交割记录", code="GROUP_NOT_FOUND", http_status=404)
        return batch

    @staticmethod
    def _find_batch_for_soil(state: dict[str, Any], soil_selector: Any) -> dict[str, Any] | None:
        sel_int = to_int(soil_selector)
        sel_str = str(soil_selector or "").strip()
        for batch in state["batches"]:
            if sel_int is not None and batch.get("soil_id") == sel_int:
                return batch
            if batch.get("soil_code") and str(batch["soil_code"]) == sel_str:
                return batch
            if sel_str and str(batch.get("soil_id") or "") == sel_str:
                return batch
        return None

    @staticmethod
    def _find_soil_row(db: sqlite3.Connection, selector: Any) -> dict[str, Any] | None:
        row = db.execute("SELECT records FROM modules WHERE name='soil'").fetchone()
        if not row:
            return None
        rows = json.loads(row[0])
        if not isinstance(rows, list):
            return None
        sel_int = to_int(selector)
        sel_str = str(selector or "").strip()
        if sel_int is not None:
            found = next((r for r in rows if int(r.get("id", -1)) == sel_int), None)
            if found:
                return found
        return next((r for r in rows if str(r.get("登记编号", "")) == sel_str), None)

    def _physical_owner(self, state: dict[str, Any], physical_id: str, exclude_tube_id: int | None = None):
        if not physical_id:
            return None
        for batch in state["batches"]:
            for tube in batch["tubes"]:
                if tube.get("id") == exclude_tube_id:
                    continue
                if tube.get("physical_id") == physical_id:
                    return batch, tube
        return None

    # ---------- 整组采用条件（三点齐备判定） ----------

    @staticmethod
    def build_readiness(batch: dict[str, Any]) -> dict[str, Any]:
        required = int(batch.get("required_points") or REQUIRED_POINTS)
        points: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        accepted_points = 0
        tested_points = 0
        for position in range(1, required + 1):
            tubes = point_tubes(batch, position)
            effective = effective_tube(tubes)
            if effective is None:
                code, label, reason, next_action = (
                    "missing",
                    "未登记",
                    f"第{position}采样点尚未录入试管",
                    "按采样位置补录该点试管",
                )
            elif effective.get("status") == TUBE_BROKEN:
                code, label, reason, next_action = (
                    "broken",
                    "破裂待补采",
                    f"第{position}采样点试管（管号 {effective.get('tube_no')}）破裂，未通过受理",
                    "登记破管补采并交入同田新管",
                )
            elif effective.get("status") == TUBE_REGISTERED:
                code, label, reason, next_action = (
                    "registered",
                    "已交割待签收",
                    f"第{position}采样点试管（管号 {effective.get('tube_no')}）已录入接收清单，化验台尚未受理",
                    "在样管检测接收清单上签收",
                )
            elif effective.get("status") == TUBE_ACCEPTED:
                code, label, reason, next_action = (
                    "accepted",
                    "已签收待开检",
                    f"第{position}采样点试管（管号 {effective.get('tube_no')}）已受理，尚未开检/出值",
                    "开检并提交单管检测确认",
                )
            elif effective.get("status") == TUBE_TESTING:
                code, label, reason, next_action = (
                    "testing",
                    "已开检待结果",
                    f"第{position}采样点试管（管号 {effective.get('tube_no')}）已开检，实测结果未确认",
                    "提交第一支/该管的检测确认",
                )
            elif effective.get("status") == TUBE_TESTED:
                code, label, reason, next_action = (
                    "tested",
                    "已出值",
                    "",
                    "",
                )
            else:
                code, label, reason, next_action = "unknown", effective.get("status", ""), "状态未知", "人工核查原接收单"
            if effective is not None and effective.get("status") in (TUBE_ACCEPTED, TUBE_TESTING, TUBE_TESTED):
                accepted_points += 1
            if code == "tested" and effective is not None and effective.get("result"):
                tested_points += 1
            point = {
                "position": position,
                "code": code,
                "status_label": label,
                "reason": reason,
                "next_action": next_action,
                "tube": tube_view(effective) if effective else None,
                "candidate_count": len(tubes),
            }
            points.append(point)
            if code != "tested":
                missing.append(
                    {
                        "position": position,
                        "code": code,
                        "label": label,
                        "reason": reason,
                        "next_action": next_action,
                        "tube_id": effective.get("id") if effective else None,
                        "tube_no": effective.get("tube_no") if effective else None,
                    }
                )
        active_adoption = next(
            (a for a in batch.get("adoptions", []) if a.get("status") == "整组采用已回执"),
            None,
        )
        return {
            "required_points": required,
            "points": points,
            "missing": missing,
            "adoptable": not missing,
            "ready_to_adopt": not missing,
            "authorized": active_adoption is not None,
            "adoption_receipt_no": active_adoption.get("receipt_no") if active_adoption else None,
            "accepted_points": accepted_points,
            "tested_points": tested_points,
            "tube_records": len(batch.get("tubes", [])),
            "accepted_tube_records": sum(
                1 for t in batch.get("tubes", []) if t.get("status") in (TUBE_ACCEPTED, TUBE_TESTING, TUBE_TESTED)
            ),
        }

    @staticmethod
    def derive_status(batch: dict[str, Any], rd: dict[str, Any] | None = None) -> str:
        rd = rd or SoilTubeDomain.build_readiness(batch)
        if rd["authorized"]:
            return BATCH_ADOPTED
        if rd["adoptable"]:
            return BATCH_READY
        statuses = [t.get("status") for t in batch.get("tubes", [])]
        if TUBE_TESTED in statuses or TUBE_TESTING in statuses:
            return BATCH_TESTING
        eligible = [t for t in batch.get("tubes", []) if t.get("status") != TUBE_BROKEN]
        if rd["accepted_points"] > 0:
            if eligible and all(s in (TUBE_ACCEPTED, TUBE_TESTING, TUBE_TESTED) for s in statuses if s != TUBE_BROKEN):
                return BATCH_SIGNED
            return BATCH_PARTIAL
        if any(s == TUBE_BROKEN for s in statuses):
            return BATCH_BROKEN
        return BATCH_PENDING

    # ---------- 视图 ----------

    @staticmethod
    def replenishment_view(req: dict[str, Any]) -> dict[str, Any]:
        return dict(req)

    @staticmethod
    def adoption_view(adoption: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(adoption)

    def batch_view(self, batch: dict[str, Any]) -> dict[str, Any]:
        rd = self.build_readiness(batch)
        status = self.derive_status(batch, rd)
        view = {
            "id": batch["id"],
            "batch_id": batch["id"],
            "batch_no": batch.get("batch_no"),
            "交割单号": batch.get("batch_no"),
            "list_no": batch.get("list_no"),
            "receipt_no": batch.get("list_no"),
            "接收清单号": batch.get("list_no"),
            "batch_kind": "soil_sample_tube_batch",
            "field_id": batch.get("field_id"),
            "田块编号": batch.get("field_id"),
            "field_name": batch.get("field_name") or "",
            "田块名称": batch.get("field_name") or "",
            "group_key": batch.get("group_key"),
            "采样组编号": batch.get("group_key"),
            "group_code": batch.get("group_code"),
            "采样组号": batch.get("group_code"),
            "soil_id": batch.get("soil_id"),
            "soil_code": batch.get("soil_code"),
            "关联测土配方": batch.get("soil_code") or (str(batch["soil_id"]) if batch.get("soil_id") else ""),
            "sampling_leader": batch.get("sampling_leader"),
            "采样负责人": batch.get("sampling_leader"),
            "sampling_date": batch.get("sampling_date"),
            "采样日期": batch.get("sampling_date"),
            "required_points": batch.get("required_points", REQUIRED_POINTS),
            "应采点数": batch.get("required_points", REQUIRED_POINTS),
            "status": status,
            "状态": status,
            "note": batch.get("note", ""),
            "备注说明": batch.get("note", ""),
            "created_at": batch.get("created_at"),
            "created_by": batch.get("created_by"),
            "tubes": [tube_view(t) for t in batch.get("tubes", [])],
            "试管": [tube_view(t) for t in batch.get("tubes", [])],
            "replenishments": [self.replenishment_view(r) for r in batch.get("replenishments", [])],
            "补采单": [self.replenishment_view(r) for r in batch.get("replenishments", [])],
            "adoptions": [self.adoption_view(a) for a in batch.get("adoptions", [])],
            "采用记录": [self.adoption_view(a) for a in batch.get("adoptions", [])],
            "readiness": rd,
            "整组条件": rd,
        }
        return view

    def summary_view(self, batch: dict[str, Any]) -> dict[str, Any]:
        rd = self.build_readiness(batch)
        status = self.derive_status(batch, rd)
        unresolved_broken = any(p["code"] == "broken" for p in rd["points"])
        return {
            "id": batch["id"],
            "交割单号": batch.get("batch_no"),
            "接收清单号": batch.get("list_no"),
            "田块编号": batch.get("field_id"),
            "采样组编号": batch.get("group_key"),
            "关联测土配方": batch.get("soil_code") or (str(batch["soil_id"]) if batch.get("soil_id") else ""),
            "采样负责人": batch.get("sampling_leader"),
            "采样日期": batch.get("sampling_date"),
            "应采点数": batch.get("required_points", REQUIRED_POINTS),
            "已签收数": rd["accepted_points"],
            "已出值数": rd["tested_points"],
            "整组状态": status,
            "备注说明": batch.get("note", ""),
            "status": status,
            "pending": status != BATCH_ADOPTED,
            "abnormal": unresolved_broken,
        }

    # ---------- 查询 API ----------

    def query_batches(
        self,
        *,
        keyword: str | None = None,
        status: str | None = None,
        filters: dict[str, str] | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        state = self._read_state()
        rows = [self.summary_view(b) for b in state["batches"]]
        for field, expected in (filters or {}).items():
            if not expected:
                continue
            rows = [r for r in rows if expected.casefold() in str(r.get(field, "")).casefold()]
        if keyword:
            kw = keyword.casefold()
            rows = [
                r
                for r in rows
                if kw in str(r.get("交割单号", "")).casefold()
                or kw in str(r.get("接收清单号", "")).casefold()
                or kw in str(r.get("田块编号", "")).casefold()
                or kw in str(r.get("采样组编号", "")).casefold()
                or kw in str(r.get("采样负责人", "")).casefold()
                or kw in str(r.get("关联测土配方", "")).casefold()
            ]
        if status:
            rows = [r for r in rows if r.get("status") == status or r.get("整组状态") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start : start + size], total

    def list_batches_page(self, page: int = 1, size: int = 20, **kwargs: Any) -> dict[str, Any]:
        items, total = self.query_batches(page=page, size=size, **kwargs)
        return {"items": items, "total": total, "page": page, "size": size}

    def get_batch_detail(self, batch_id: Any) -> dict[str, Any] | None:
        state = self._read_state()
        try:
            batch = self._find_batch(state, batch_id)
        except WorkflowError:
            return None
        return self.batch_view(batch)

    def get_tube_detail(self, tube_id: Any) -> dict[str, Any] | None:
        state = self._read_state()
        tid = to_int(tube_id)
        for batch in state["batches"]:
            tube = next((t for t in batch["tubes"] if t.get("id") == tid), None)
            if tube is not None:
                return {"batch_id": batch["id"], "batch_no": batch.get("batch_no"), "tube": tube_view(tube)}
        return None

    def get_group_view(self, group_key: str) -> dict[str, Any]:
        state = self._read_state()
        batch = self._find_batch_by_group(state, group_key)
        view = self.batch_view(batch)
        return {"ok": True, "group_key": group_key, "batch": view, "readiness": view["readiness"]}

    def list_events(self, group_key: str | None = None, batch_id: Any = None, limit: int = 200) -> dict[str, Any]:
        state = self._read_state()
        events = state["events"]
        if group_key:
            events = [e for e in events if e.get("group_key") == group_key]
        if batch_id is not None:
            bid = to_int(batch_id)
            events = [e for e in events if e.get("batch_id") == bid]
        total = len(events)
        return {"items": events[-limit:], "total": total, "seq": state["seq"]}

    def get_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        state = self._read_state()
        return state["receipts"].get(receipt_no)

    def meta(self) -> dict[str, Any]:
        return {
            "ok": True,
            "module": MODULE_KEY,
            "name": "测土样管批量交割",
            "required_points": REQUIRED_POINTS,
            "rules": [
                "采样负责人按采样位置录入同田成组试管，提交后生成样管检测接收清单。",
                "不同田块的同号试管互不充抵；同一实物试管的物理身份全局唯一。",
                "化验台在接收清单上实际签收受理，再开检并提交单管检测确认。",
                "三个采样点均有已检测实测值后，才能从测土配方发起整组采用并回写氮磷钾。",
                "检测确认幂等：响应丢失后重开原接收单可恢复原记录，重试不新增试管。",
            ],
            "tube_statuses": [TUBE_BROKEN, TUBE_REGISTERED, TUBE_ACCEPTED, TUBE_TESTING, TUBE_TESTED],
            "batch_statuses": [
                BATCH_BROKEN,
                BATCH_PENDING,
                BATCH_PARTIAL,
                BATCH_SIGNED,
                BATCH_TESTING,
                BATCH_READY,
                BATCH_ADOPTED,
            ],
        }

    # ---------- 命令：批量交割登记 ----------

    @staticmethod
    def _unwrap(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise WorkflowError("请求体必须是 JSON 对象", code="BAD_PAYLOAD")
        merged = dict(data)
        for wrapper in ("batch", "values", "payload"):
            inner = data.get(wrapper)
            if isinstance(inner, dict):
                for key, value in inner.items():
                    merged.setdefault(key, value)
        return merged

    def create_batch(self, payload: Any, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload)
        request_id = pick(data, "request_id", "idempotency_key")
        leader = str(actor or pick(data, "sampling_leader", "采样负责人", "leader", "负责人") or "采样负责人")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            field_id = str(pick(data, "field_id", "田块编号", "field", "地块编号") or "").strip()
            if not field_id:
                raise WorkflowError("请填写同田采样的田块编号（field_id / 田块编号）", code="FIELD_REQUIRED")
            field_name = str(pick(data, "field_name", "田块名称", "地块名称") or "")
            soil_selector = pick(data, "soil_id", "soilId", "测土配方id")
            soil_code = pick(data, "soil_code", "关联测土配方", "配方编号", "soil_no")
            if soil_code is None and isinstance(soil_selector, str) and not soil_selector.isdigit():
                soil_code = soil_selector
                soil_selector = None
            if soil_selector is not None and self._find_soil_row(db, soil_selector) is None:
                raise WorkflowError(f"关联的测土配方记录 {soil_selector} 不存在", code="SOIL_NOT_FOUND", http_status=404)
            if soil_code and self._find_soil_row(db, soil_code) is None:
                raise WorkflowError(f"关联的测土配方编号 {soil_code} 不存在", code="SOIL_NOT_FOUND", http_status=404)

            group_code = str(pick(data, "group_code", "采样组编号", "组号", "group_no") or "").strip()
            sampling_date = str(pick(data, "sampling_date", "采样日期", "date") or datetime.now().strftime("%Y-%m-%d"))
            required_points = to_int(pick(data, "required_points", "应采点数", "采样点数")) or REQUIRED_POINTS

            raw_tubes = data.get("tubes") or data.get("试管") or data.get("tube_list") or data.get("items") or []
            if isinstance(raw_tubes, dict):
                raw_tubes = [raw_tubes]
            if not isinstance(raw_tubes, list) or not raw_tubes:
                raise WorkflowError("请按采样位置录入一批试管（tubes 至少一支）", code="TUBES_REQUIRED")

            batch_id = state["next_batch_id"]
            state["next_batch_id"] += 1
            compact = today_compact()
            batch_no = f"YGJ-{compact}-{batch_id:04d}"
            list_no = f"JSD-{compact}-{batch_id:04d}"
            group_key = str(pick(data, "group_key") or (f"{field_id}::{group_code}" if group_code else f"{field_id}::G{batch_id:04d}"))

            tubes: list[dict[str, Any]] = []
            seen_positions: set[int] = set()
            for raw in raw_tubes:
                norm = normalize_tube(raw, field_id)
                if not (1 <= norm["position"] <= required_points):
                    raise WorkflowError(
                        f"采样位置 {norm['position']} 超出本组应采点数 1..{required_points}",
                        code="POSITION_OUT_OF_RANGE",
                    )
                if norm["position"] in seen_positions:
                    raise WorkflowError(
                        f"同一采样位置（第{norm['position']}点）重复录入试管，一个采样点只能有一条交割记录",
                        code="POSITION_DUPLICATE",
                    )
                seen_positions.add(norm["position"])
                owner = self._physical_owner(state, norm["physical_id"])
                if owner is not None:
                    old_batch, old_tube = owner
                    raise WorkflowError(
                        f"同一支实物试管（身份 {norm['physical_id'] or '未编码'}）已在接收清单 "
                        f"{old_batch.get('list_no')}（田块 {old_batch.get('field_id')}）登记，"
                        "已实际交到化验台的同一支试管不能再次登记为另一支",
                        code="PHYSICAL_TUBE_DUPLICATE",
                    )
                tube_id = state["next_tube_id"]
                state["next_tube_id"] += 1
                tube = {
                    "id": tube_id,
                    "position": norm["position"],
                    "tube_no": norm["tube_no"],
                    "physical_id": norm["physical_id"] or f"AUTO-{tube_id}",
                    "physical_auto": not norm["physical_id"],
                    "condition": norm["condition"],
                    "field_id": norm["field_id"],
                    "role": "original",
                    "replaces_tube_id": None,
                    "status": TUBE_BROKEN if norm["broken"] else TUBE_REGISTERED,
                    "note": norm["note"],
                    "accepted_at": None,
                    "accepted_by": None,
                    "accept_note": None,
                    "opened_at": None,
                    "opened_by": None,
                    "confirmed_at": None,
                    "confirmed_by": None,
                    "confirm_request_id": None,
                    "result": None,
                    "created_at": now_str(),
                    "history": [
                        {"at": now_str(), "action": "批量交割登记", "actor": leader,
                         "detail": f"按采样位置第{norm['position']}点录入，管号 {norm['tube_no']}，外观 {norm['condition']}"}
                    ],
                }
                tubes.append(tube)

            batch = {
                "id": batch_id,
                "batch_no": batch_no,
                "list_no": list_no,
                "field_id": field_id,
                "field_name": field_name,
                "group_key": group_key,
                "group_code": group_code or f"G{batch_id:04d}",
                "soil_id": as_int_or_none(soil_selector),
                "soil_code": str(soil_code) if soil_code else None,
                "sampling_leader": leader,
                "sampling_date": sampling_date,
                "required_points": required_points,
                "status": BATCH_PENDING,
                "note": str(pick(data, "note", "备注说明", "remark") or ""),
                "created_at": now_str(),
                "created_by": leader,
                "tubes": tubes,
                "replenishments": [],
                "adoptions": [],
            }
            state["batches"].append(batch)
            rd = self.build_readiness(batch)
            batch["status"] = self.derive_status(batch, rd)
            broken_count = sum(1 for t in tubes if t["status"] == TUBE_BROKEN)
            receipt = self._record(
                state,
                action="batch_created",
                actor=leader,
                ok=True,
                code="BATCH_CREATED",
                message=(
                    f"已按采样位置录入 {len(tubes)} 支试管并生成样管检测接收清单 {list_no}"
                    + (f"，其中 {broken_count} 支破裂" if broken_count else "")
                    + "，实验室可按清单受理"
                ),
                target_type="batch",
                target_id=batch_id,
                batch_id=batch_id,
                group_key=group_key,
                detail={"list_no": list_no, "tube_ids": [t["id"] for t in tubes], "broken": broken_count},
                kind="delivery_receipt",
            )
            return {
                "ok": True,
                "code": "BATCH_CREATED",
                "message": receipt["message"],
                "receipt": receipt,
                "batch": self.batch_view(batch),
                "batch_summary": self.summary_view(batch),
                "list_no": list_no,
            }

        return self._execute(request_id, "batch_created", fn)

    # ---------- 命令：清单受理/签收 ----------

    def _resolve_selection(self, data: dict[str, Any], batch: dict[str, Any]) -> list[dict[str, Any]]:
        tube_ids = data.get("tube_ids") or data.get("tubeIds") or data.get("试管ids") or data.get("selected_tube_ids")
        positions = data.get("positions") or data.get("采样位置") or data.get("points")
        selected: list[dict[str, Any]] = []
        if tube_ids:
            wanted = {to_int(x) for x in tube_ids if to_int(x) is not None}
            selected = [t for t in batch["tubes"] if t.get("id") in wanted]
            missing = wanted - {t["id"] for t in selected}
            if missing:
                raise WorkflowError(f"接收清单上找不到试管 id：{sorted(missing)}", code="TUBE_NOT_FOUND", http_status=404)
        elif positions:
            wanted_pos = {to_int(x) for x in positions if to_int(x) is not None}
            selected = [t for t in batch["tubes"] if to_int(t.get("position")) in wanted_pos]
            if not selected:
                raise WorkflowError(f"接收清单上找不到采样位置：{sorted(wanted_pos)}", code="POSITION_NOT_FOUND", http_status=404)
        else:
            select_all = bool(data.get("all") or data.get("select_all") or data.get("全部")) or str(data.get("scope") or "") == "all"
            if select_all or not (data.get("tube_id") or data.get("tubeId")):
                selected = [t for t in batch["tubes"] if t.get("status") == TUBE_REGISTERED]
            else:
                tid = to_int(data.get("tube_id") or data.get("tubeId") or data.get("试管id"))
                tube = next((t for t in batch["tubes"] if t.get("id") == tid), None)
                if tube is None:
                    raise WorkflowError(f"接收清单上找不到试管 {tid}", code="TUBE_NOT_FOUND", http_status=404)
                selected = [tube]
        # 去重保序
        unique: dict[int, dict[str, Any]] = {}
        for tube in selected:
            unique[tube["id"]] = tube
        return list(unique.values())

    def accept_batch(self, batch_id: Any, payload: Any, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload)
        request_id = pick(data, "request_id", "idempotency_key")
        operator = str(actor or pick(data, "accepted_by", "受理人", "签收人", "operator", "actor") or "化验台受理员")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch = self._find_batch(state, batch_id)
            chosen = self._resolve_selection(data, batch)
            if not chosen:
                raise WorkflowError("没有可受理的试管（可能均已签收或均为破裂管）", code="NOTHING_TO_ACCEPT")
            accepted_ids: list[int] = []
            skipped: list[dict[str, Any]] = []
            for tube in chosen:
                if tube.get("status") == TUBE_BROKEN:
                    raise WorkflowError(
                        f"第{tube['position']}采样点试管（管号 {tube['tube_no']}）已破裂，"
                        "不能签收为完好样品，请先办理破管补采",
                        code="BROKEN_TUBE_NOT_ACCEPTABLE",
                    )
                if tube.get("status") in (TUBE_ACCEPTED, TUBE_TESTING, TUBE_TESTED):
                    skipped.append({"tube_id": tube["id"], "tube_no": tube["tube_no"], "status": tube["status"]})
                    continue
                tube["status"] = TUBE_ACCEPTED
                tube["accepted_at"] = now_str()
                tube["accepted_by"] = operator
                tube["accept_note"] = str(pick(data, "note", "remark", "受理备注") or "化验台已签收")
                tube["history"].append({"at": now_str(), "action": "接收清单受理签收", "actor": operator,
                                        "detail": f"清单 {batch['list_no']} 签收第{tube['position']}点管号 {tube['tube_no']}"})
                accepted_ids.append(tube["id"])
            rd = self.build_readiness(batch)
            batch["status"] = self.derive_status(batch, rd)
            message = (
                f"接收清单 {batch['list_no']} 实际受理 {len(accepted_ids)} 支试管"
                + (f"，{len(skipped)} 支此前已受理" if skipped else "")
                + f"；当前已签收 {rd['accepted_points']}/{rd['required_points']} 个采样点"
            )
            receipt = self._record(
                state,
                action="tubes_accepted",
                actor=operator,
                ok=True,
                code="ACCEPTED",
                message=message,
                target_type="batch",
                target_id=batch["id"],
                batch_id=batch["id"],
                group_key=batch["group_key"],
                detail={"accepted": accepted_ids, "skipped": skipped, "selection": [t["id"] for t in chosen]},
            )
            return {
                "ok": True,
                "code": "ACCEPTED",
                "message": message,
                "receipt": receipt,
                "accepted_tube_ids": accepted_ids,
                "skipped": skipped,
                "batch": self.batch_view(batch),
                "group": self.build_readiness(batch),
            }

        return self._execute(request_id, "tubes_accepted", fn)

    def accept_tube(self, tube_id: Any, payload: Any, actor: str | None = None) -> dict[str, Any]:
        state = self._read_state()
        try:
            batch, tube = self._find_tube(state, tube_id)
        except WorkflowError:
            raise
        payload = dict(self._unwrap(payload))
        payload.setdefault("tube_id", tube["id"])
        return self.accept_batch(batch["id"], payload, actor)

    # ---------- 命令：开检 ----------

    def open_tube(self, tube_id: Any, payload: Any = None, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload or {})
        request_id = pick(data, "request_id", "idempotency_key")
        operator = str(actor or pick(data, "opened_by", "开检人", "检验员", "operator", "actor") or "检验员")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch, tube = self._find_tube(state, tube_id)
            if tube.get("status") == TUBE_BROKEN:
                raise WorkflowError("破裂试管不能开检，请走破管补采", code="BROKEN_TUBE")
            if tube.get("status") == TUBE_REGISTERED:
                raise WorkflowError(
                    f"第{tube['position']}点试管尚未在接收清单上受理签收，不能开检",
                    code="TUBE_NOT_ACCEPTED",
                )
            if tube.get("status") in (TUBE_TESTING, TUBE_TESTED):
                message = f"第{tube['position']}点试管（管号 {tube['tube_no']}）已处于「{tube['status']}」，开检不重复登记"
                receipt = self._record(state, action="tube_opened", actor=operator, ok=True, code="ALREADY_OPENED",
                                       message=message, target_type="tube", target_id=tube["id"],
                                       batch_id=batch["id"], group_key=batch["group_key"],
                                       detail={"noop": True})
                return {"ok": True, "code": "ALREADY_OPENED", "message": message, "receipt": receipt,
                        "tube": tube_view(tube), "batch": self.batch_view(batch), "group": self.build_readiness(batch)}
            tube["status"] = TUBE_TESTING
            tube["opened_at"] = now_str()
            tube["opened_by"] = operator
            tube["history"].append({"at": now_str(), "action": "开检", "actor": operator,
                                    "detail": f"打开第{tube['position']}点管号 {tube['tube_no']} 准备单管测试"})
            rd = self.build_readiness(batch)
            batch["status"] = self.derive_status(batch, rd)
            message = f"第{tube['position']}采样点试管（管号 {tube['tube_no']}）已开检，进入单管检测"
            receipt = self._record(state, action="tube_opened", actor=operator, ok=True, code="OPENED",
                                   message=message, target_type="tube", target_id=tube["id"],
                                   batch_id=batch["id"], group_key=batch["group_key"],
                                   detail={"position": tube["position"], "tube_no": tube["tube_no"]})
            return {"ok": True, "code": "OPENED", "message": message, "receipt": receipt,
                    "tube": tube_view(tube), "batch": self.batch_view(batch), "group": self.build_readiness(batch)}

        return self._execute(request_id, "tube_opened", fn)

    # ---------- 命令：单管检测确认（实测结果，幂等） ----------

    def confirm_tube(self, tube_id: Any, payload: Any, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload)
        request_id = pick(data, "request_id", "idempotency_key")
        operator = str(actor or pick(data, "confirmed_by", "检验员", "检测人", "operator", "actor") or "检验员")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch, tube = self._find_tube(state, tube_id)
            measurement = extract_measurement(data)
            if not measurement["nutrients"] and not measurement["text"]:
                raise WorkflowError(
                    "提交检测确认需要实测结果：至少提供氮/磷/钾一项数值，或检测结果文本",
                    code="RESULT_REQUIRED",
                )
            if tube.get("status") == TUBE_BROKEN:
                raise WorkflowError("破裂试管没有有效检测，不能提交检测确认", code="BROKEN_TUBE")
            if tube.get("status") == TUBE_TESTED:
                raise WorkflowError(
                    f"第{tube['position']}采样点试管（管号 {tube['tube_no']}）已有检测确认结果，"
                    "实测记录已留存；若上一次响应丢失，请由其他经办重新打开原接收清单恢复原记录，"
                    "不能把同一支试管再算一支",
                    code="TUBE_RESULT_EXISTS",
                    http_status=200,
                )
            if tube.get("status") == TUBE_REGISTERED:
                raise WorkflowError("试管尚未受理签收，不能提交检测确认", code="TUBE_NOT_ACCEPTED")

            tube["status"] = TUBE_TESTED
            tube["confirmed_at"] = now_str()
            tube["confirmed_by"] = operator
            tube["result"] = measurement
            tube["confirm_request_id"] = str(request_id) if request_id else None
            tube["history"].append({
                "at": now_str(),
                "action": "提交检测确认",
                "actor": operator,
                "detail": f"第{tube['position']}点单管实测结果已登记："
                          + json.dumps(measurement, ensure_ascii=False)[:300],
            })
            rd = self.build_readiness(batch)
            batch["status"] = self.derive_status(batch, rd)
            if rd["adoptable"]:
                tail = "三个采样点结果齐备，可从测土配方发起整组采用"
            else:
                tail = "但整组三点条件尚未齐备（" + "；".join(m["reason"] for m in rd["missing"]) + "），该管结果尚未授权整组结论"
            message = f"第{tube['position']}采样点试管（管号 {tube['tube_no']}）检测确认已提交，单管结果已留存。{tail}"
            receipt = self._record(
                state,
                action="tube_confirmed",
                actor=operator,
                ok=True,
                code="CONFIRMED",
                message=message,
                target_type="tube",
                target_id=tube["id"],
                batch_id=batch["id"],
                group_key=batch["group_key"],
                detail={
                    "position": tube["position"],
                    "tube_no": tube["tube_no"],
                    "measurement": measurement,
                    "adoptable_after": rd["adoptable"],
                    "missing_after": rd["missing"],
                },
                kind="tube_result_receipt",
            )
            return {
                "ok": True,
                "code": "CONFIRMED",
                "message": message,
                "receipt": receipt,
                "tube": tube_view(tube),
                "batch": self.batch_view(batch),
                "group": rd,
                "single_result_linked": True,
                "group_authorized": rd["authorized"],
                "group_ready_to_adopt": rd["adoptable"],
            }

        return self._execute(request_id, "tube_confirmed", fn)

    # ---------- 命令：破管补采申请 ----------

    def request_replenishment(
        self,
        *,
        batch_id: Any = None,
        tube_id: Any = None,
        payload: Any = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        data = self._unwrap(payload or {})
        request_id = pick(data, "request_id", "idempotency_key")
        operator = str(actor or pick(data, "requester", "采样人", "采样负责人", "actor") or "采样人")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            if tube_id is not None:
                batch, tube = self._find_tube(state, tube_id)
                position = int(tube["position"])
                target_tube_id = tube["id"]
            else:
                batch = self._find_batch(state, batch_id)
                position = to_int(pick(data, "position", "采样位置"))
                broken = next((t for t in batch["tubes"] if t.get("status") == TUBE_BROKEN and (position is None or int(t["position"]) == position)), None)
                if position is None and broken is not None:
                    position = int(broken["position"])
                if position is None:
                    raise WorkflowError("破管补采需要指定采样位置（position / 采样位置）", code="POSITION_REQUIRED")
                target_tube_id = broken["id"] if broken else None
            reason = str(pick(data, "reason", "补采原因", "说明") or "采样试管破裂，申请同田补采")
            rid = state["next_replenish_id"]
            state["next_replenish_id"] += 1
            req = {
                "id": rid,
                "replenish_no": f"BC-{batch['id']:04d}-{rid:03d}",
                "batch_id": batch["id"],
                "list_no": batch["list_no"],
                "group_key": batch["group_key"],
                "position": position,
                "tube_id": target_tube_id,
                "reason": reason,
                "requested_by": operator,
                "requested_at": now_str(),
                "status": "待补采",
                "new_tube_id": None,
            }
            batch["replenishments"].append(req)
            if target_tube_id is not None:
                target = next(t for t in batch["tubes"] if t["id"] == target_tube_id)
                target["replenish_request_id"] = rid
                target["history"].append({"at": now_str(), "action": "提出破管补采", "actor": operator, "detail": reason})
            receipt = self._record(
                state,
                action="replenish_requested",
                actor=operator,
                ok=True,
                code="REPLENISH_REQUESTED",
                message=f"第{position}采样点破管补采申请 {req['replenish_no']} 已登记，等待交入同田新管",
                target_type="replenishment",
                target_id=rid,
                batch_id=batch["id"],
                group_key=batch["group_key"],
                detail={"position": position, "tube_id": target_tube_id, "reason": reason},
                kind="request_receipt",
            )
            return {"ok": True, "code": "REPLENISH_REQUESTED", "message": receipt["message"], "receipt": receipt,
                    "replenishment": req, "batch": self.batch_view(batch)}

        return self._execute(request_id, "replenish_requested", fn)

    # ---------- 命令：补入第三支（破管补采实物管） ----------

    def supplement_tube(self, batch_id: Any, payload: Any, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload)
        request_id = pick(data, "request_id", "idempotency_key")
        operator = str(actor or pick(data, "sampling_leader", "采样负责人", "补采人", "actor") or "采样负责人")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch = self._find_batch(state, batch_id)
            spec = dict(data)
            nested = data.get("tube") or data.get("试管")
            if isinstance(nested, dict):
                for key, value in nested.items():
                    spec.setdefault(key, value)
            position = to_int(pick(spec, "position", "采样位置", "点位"))
            if position is None:
                rd0 = self.build_readiness(batch)
                broken_point = next((p for p in rd0["points"] if p["code"] == "broken"), None)
                missing_point = next((p for p in rd0["points"] if p["code"] in ("missing", "broken")), None)
                position = (broken_point or missing_point or {}).get("position")
            if position is None:
                raise WorkflowError("补采试管需要指定采样位置", code="POSITION_REQUIRED")

            norm = normalize_tube({**spec, "position": position}, batch["field_id"])
            owner = self._physical_owner(state, norm["physical_id"])
            if owner is not None:
                old_batch, old_tube = owner
                raise WorkflowError(
                    f"补入试管的实物身份 {norm['physical_id'] or '未编码'} 已在清单 {old_batch.get('list_no')}"
                    f"（田块 {old_batch.get('field_id')}，第{old_tube.get('position')}点）登记并交到化验台，"
                    "同一支试管不能再次登记为另一支",
                    code="PHYSICAL_TUBE_DUPLICATE",
                )
            existing = point_tubes(batch, position)
            effective = effective_tube(existing)
            replaces_id = to_int(pick(spec, "replaces_tube_id", "替换原管id", "replaces"))
            if replaces_id is None:
                broken = next((t for t in existing if t.get("status") == TUBE_BROKEN), None)
                replaces_id = broken["id"] if broken else None
            if effective is not None and effective.get("status") != TUBE_BROKEN and replaces_id is None:
                raise WorkflowError(
                    f"第{position}采样点已有有效试管（管号 {effective['tube_no']}，状态 {effective['status']}），"
                    "补采只能替换破裂或缺失的采样点",
                    code="POINT_ALREADY_FILLED",
                )
            if replaces_id is not None and not any(t["id"] == replaces_id for t in existing):
                raise WorkflowError(f"被替换的原管 {replaces_id} 不属于第{position}采样点", code="REPLACE_TUBE_MISMATCH")

            tube_id = state["next_tube_id"]
            state["next_tube_id"] += 1
            tube = {
                "id": tube_id,
                "position": position,
                "tube_no": norm["tube_no"],
                "physical_id": norm["physical_id"] or f"AUTO-{tube_id}",
                "physical_auto": not norm["physical_id"],
                "condition": norm["condition"],
                "field_id": norm["field_id"],
                "role": "replacement" if existing else "original",
                "replaces_tube_id": replaces_id,
                "status": TUBE_BROKEN if norm["broken"] else TUBE_REGISTERED,
                "note": norm["note"],
                "accepted_at": None,
                "accepted_by": None,
                "accept_note": None,
                "opened_at": None,
                "opened_by": None,
                "confirmed_at": None,
                "confirmed_by": None,
                "confirm_request_id": None,
                "result": None,
                "created_at": now_str(),
                "history": [
                    {"at": now_str(), "action": "破管补采交入新管", "actor": operator,
                     "detail": f"同田第{position}点补入管号 {norm['tube_no']}，替换原管 {replaces_id}，外观 {norm['condition']}"}
                ],
            }
            batch["tubes"].append(tube)
            for req in batch.get("replenishments", []):
                if req.get("position") == position and req.get("status") == "待补采":
                    req["status"] = "已补采"
                    req["new_tube_id"] = tube_id
                    req["resolved_at"] = now_str()
                    break
            rd = self.build_readiness(batch)
            batch["status"] = self.derive_status(batch, rd)
            message = (
                f"第{position}采样点补采试管（管号 {tube['tube_no']}，实物 {tube['physical_id']}）已登记到接收清单 "
                f"{batch['list_no']}，仍需化验台受理、开检并确认结果"
            )
            receipt = self._record(
                state,
                action="tube_supplemented",
                actor=operator,
                ok=True,
                code="SUPPLEMENTED",
                message=message,
                target_type="tube",
                target_id=tube_id,
                batch_id=batch["id"],
                group_key=batch["group_key"],
                detail={"position": position, "tube_no": tube["tube_no"], "replaces_tube_id": replaces_id,
                        "field_id": norm["field_id"]},
                kind="delivery_receipt",
            )
            return {"ok": True, "code": "SUPPLEMENTED", "message": message, "receipt": receipt,
                    "tube": tube_view(tube), "batch": self.batch_view(batch), "group": rd}

        return self._execute(request_id, "tube_supplemented", fn)

    def supplement_group(self, group_key: str, payload: Any, actor: str | None = None) -> dict[str, Any]:
        state = self._read_state()
        batch = self._find_batch_by_group(state, group_key)
        return self.supplement_tube(batch["id"], payload, actor)

    # ---------- 命令：从测土配方发起整组采用 ----------

    @staticmethod
    def _combine(batch: dict[str, Any], rd: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        combined: dict[str, Any] = {}
        point_rows: list[dict[str, Any]] = []
        numeric_values: dict[str, list[float]] = {key: [] for key in NUTRIENT_ALIASES}
        for point in rd["points"]:
            tv = point.get("tube") or {}
            result = tv.get("result") or {}
            nutrients = result.get("nutrients") or {}
            row = {"position": point["position"], "tube_id": tv.get("id"), "tube_no": tv.get("tube_no"), "values": {}}
            for canon in NUTRIENT_ALIASES:
                item = nutrients.get(canon) or {}
                raw = item.get("raw")
                number = item.get("numeric")
                row["values"][canon] = raw
                if isinstance(number, (int, float)):
                    numeric_values[canon].append(float(number))
            point_rows.append(row)
        for canon, values in numeric_values.items():
            if values:
                mean = sum(values) / len(values)
                cn_count = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五"}.get(len(values), str(len(values)))
                combined[canon] = {
                    "numeric": round(mean, 3),
                    "text": f"{mean:.2f}（{cn_count}点均值）",
                    "points": len(values),
                }
            else:
                texts = [str(row["values"][canon]) for row in point_rows if row["values"].get(canon) not in (None, "")]
                combined[canon] = {"numeric": None, "text": " / ".join(texts), "points": len(texts)}
        return combined, point_rows

    def _write_soil_link(
        self,
        db: sqlite3.Connection,
        batch: dict[str, Any],
        adoption: dict[str, Any],
        combined: dict[str, Any],
        override_soil_id: Any = None,
    ) -> dict[str, Any]:
        row = db.execute("SELECT records FROM modules WHERE name='soil'").fetchone()
        if not row:
            raise WorkflowError("测土配方模块数据缺失，无法回写采用结果", code="SOIL_STORE_MISSING")
        soil_rows = json.loads(row[0])
        if not isinstance(soil_rows, list):
            raise WorkflowError("测土配方记录格式异常", code="SOIL_STORE_BAD")
        selector = override_soil_id or batch.get("soil_id") or batch.get("soil_code")
        # 必须在同一份 soil_rows 内定位并修改目标行，否则序列化的仍是未修改的旧副本。
        soil = None
        if selector is not None:
            sel_int = to_int(selector)
            sel_str = str(selector or "").strip()
            if sel_int is not None:
                soil = next((r for r in soil_rows if int(r.get("id", -1)) == sel_int), None)
            if soil is None and sel_str:
                soil = next((r for r in soil_rows if str(r.get("登记编号", "")) == sel_str), None)
        if soil is None:
            raise WorkflowError("关联的测土配方记录不存在，无法把整组结果关联回测土配方", code="SOIL_NOT_FOUND", http_status=404)
        soil["氮含量"] = combined.get("氮", {}).get("text") or soil.get("氮含量", "")
        soil["磷含量"] = combined.get("磷", {}).get("text") or soil.get("磷含量", "")
        soil["钾含量"] = combined.get("钾", {}).get("text") or soil.get("钾含量", "")
        soil["样管批次编号"] = batch.get("batch_no")
        soil["接收清单号"] = batch.get("list_no")
        soil["采样组编号"] = batch.get("group_key")
        soil["整组采用回执"] = adoption.get("receipt_no")
        soil["整组采用状态"] = BATCH_ADOPTED
        soil["三点合用结果"] = {"combined": combined, "points": adoption.get("points", [])}
        soil["整组采用时间"] = adoption.get("adopted_at")
        soil["status"] = "已确认"
        soil["pending"] = False
        soil["abnormal"] = False
        old_remark = str(soil.get("备注说明") or "")
        link_note = f"三点整组采用回执 {adoption.get('receipt_no')}（清单 {batch.get('list_no')}）"
        soil["备注说明"] = f"{old_remark}；{link_note}" if old_remark and old_remark not in link_note else link_note
        db.execute("UPDATE modules SET records=? WHERE name='soil'", (json.dumps(soil_rows, ensure_ascii=False),))
        batch["soil_id"] = soil.get("id")
        batch["soil_code"] = soil.get("登记编号")
        return soil

    def _do_adopt(self, db: sqlite3.Connection, state: dict[str, Any], batch: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        applicant = str(pick(data, "applicant", "申请人", "发起岗", "actor", "operator") or "测土配方岗")
        rd = self.build_readiness(batch)
        active = next((a for a in batch.get("adoptions", []) if a.get("status") == "整组采用已回执"), None)
        if active is not None:
            receipt = self._record(
                state, action="group_adopt_repeated", actor=applicant, ok=True, code="GROUP_ALREADY_ADOPTED",
                message=f"整组 {batch['group_key']} 已取得采用回执 {active.get('receipt_no')}，不重复生成配方结论",
                target_type="adoption", target_id=active.get("id"), batch_id=batch["id"], group_key=batch["group_key"],
                detail={"adoption_id": active.get("id")}, kind="adoption_receipt",
            )
            soil = None
            if batch.get("soil_id") is not None:
                soil = self._find_soil_row(db, batch["soil_id"])
            return {"ok": True, "code": "GROUP_ALREADY_ADOPTED",
                    "message": receipt["message"], "receipt": receipt,
                    "adoption": self.adoption_view(active), "group": rd,
                    "batch": self.batch_view(batch), "soil": soil, "already_adopted": True}

        if not rd["adoptable"]:
            missing_text = "；".join(m["reason"] for m in rd["missing"])
            attempt_id = state["next_adoption_id"]
            state["next_adoption_id"] += 1
            attempt = {
                "id": attempt_id,
                "adoption_no": f"CZ-{batch['id']:04d}-{attempt_id:03d}",
                "batch_id": batch["id"],
                "group_key": batch["group_key"],
                "status": "已驳回-三点未齐备",
                "requested_by": applicant,
                "requested_at": now_str(),
                "missing": copy.deepcopy(rd["missing"]),
                "receipt_no": None,
            }
            batch["adoptions"].append(attempt)
            message = (
                f"发起整组采用被阻断：本组要求 {rd['required_points']} 个采样点齐备，"
                f"当前仅 {rd['tested_points']} 个点有完整实测值；{missing_text}。"
                "一管完整检测不能冒充三点齐备的配方结论，请补齐后再申请。"
            )
            receipt = self._record(
                state, action="group_adopt_blocked", actor=applicant, ok=False, code="GROUP_NOT_READY",
                message=message, target_type="adoption", target_id=attempt_id,
                batch_id=batch["id"], group_key=batch["group_key"],
                detail={"missing": rd["missing"], "tested_points": rd["tested_points"]},
                kind="adoption_attempt", continuable=False,
            )
            attempt["receipt_no"] = receipt["receipt_no"]
            return {"ok": False, "code": "GROUP_NOT_READY", "message": message, "receipt": receipt,
                    "adoption_attempt": self.adoption_view(attempt),
                    "group": rd, "batch": self.batch_view(batch)}

        combined, point_rows = self._combine(batch, rd)
        receipt = self._record(
            state, action="group_adopted", actor=applicant, ok=True, code="GROUP_ADOPTED",
            message="三点采样齐备且单管结果完整，整组采用申请通过，已取得可继续处理的回执并回写测土配方",
            target_type="batch", target_id=batch["id"], batch_id=batch["id"], group_key=batch["group_key"],
            detail={"combined": combined, "points": point_rows}, kind="adoption_receipt", continuable=True,
        )
        adoption_id = state["next_adoption_id"]
        state["next_adoption_id"] += 1
        adoption = {
            "id": adoption_id,
            "adoption_no": f"CZ-{batch['id']:04d}-{adoption_id:03d}",
            "receipt_no": receipt["receipt_no"],
            "batch_id": batch["id"],
            "list_no": batch["list_no"],
            "group_key": batch["group_key"],
            "status": "整组采用已回执",
            "requested_by": applicant,
            "requested_at": now_str(),
            "adopted_at": now_str(),
            "combined": combined,
            "points": point_rows,
        }
        batch["adoptions"].append(adoption)
        batch["status"] = BATCH_ADOPTED
        soil_selector = pick(data, "soil_id", "测土配方id") or batch.get("soil_id") or batch.get("soil_code")
        soil = None
        if soil_selector not in (None, ""):
            soil = self._write_soil_link(db, batch, adoption, combined, soil_selector)
        if soil is not None:
            message = (
                f"整组采用回执 {receipt['receipt_no']} 已生成：{rd['required_points']} 个采样点结果齐备，"
                f"三点合用氮/磷/钾已关联回测土配方 {soil.get('登记编号')}（id={soil.get('id')}），可继续配方结论办理"
            )
        else:
            message = (
                f"整组采用回执 {receipt['receipt_no']} 已生成：{rd['required_points']} 个采样点结果齐备，"
                "三点合用结果已留存；本批次未关联测土配方记录，可在测土配方中按采样组发起采用完成回写"
            )
        receipt["message"] = message
        return {"ok": True, "code": "GROUP_ADOPTED", "message": message, "receipt": receipt,
                "adoption": self.adoption_view(adoption), "group": rd,
                "batch": self.batch_view(batch), "soil": soil,
                "combined": combined}

    def adopt_batch(self, batch_id: Any, payload: Any = None, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload or {})
        if actor:
            data["applicant"] = actor
        request_id = pick(data, "request_id", "idempotency_key")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch = self._find_batch(state, batch_id)
            return self._do_adopt(db, state, batch, data)

        return self._execute(request_id, "group_adopt", fn)

    def adopt_group_key(self, group_key: str, payload: Any = None, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload or {})
        if actor:
            data["applicant"] = actor
        request_id = pick(data, "request_id", "idempotency_key")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch = self._find_batch_by_group(state, group_key)
            return self._do_adopt(db, state, batch, data)

        return self._execute(request_id, "group_adopt", fn)

    def adopt_for_soil(self, soil_selector: Any, payload: Any = None, actor: str | None = None) -> dict[str, Any]:
        data = self._unwrap(payload or {})
        if actor:
            data["applicant"] = actor
        request_id = pick(data, "request_id", "idempotency_key")

        def fn(db: sqlite3.Connection, state: dict[str, Any]) -> dict[str, Any]:
            batch = self._find_batch_for_soil(state, soil_selector)
            if batch is None:
                soil = self._find_soil_row(db, soil_selector)
                if soil is None:
                    raise WorkflowError(f"测土配方记录 {soil_selector} 不存在", code="SOIL_NOT_FOUND", http_status=404)
                raise WorkflowError(
                    f"测土配方 {soil.get('登记编号') or soil_selector} 尚未关联同田成组样管批次，"
                    "请先在「测土样管批量交割」中按采样位置录入试管",
                    code="SOIL_NOT_LINKED",
                )
            return self._do_adopt(db, state, batch, {**data, "soil_id": soil_selector})

        return self._execute(request_id, "group_adopt_from_soil", fn)

    # ---------- 通用资源动作分派（/api/soiltube/{id}/actions） ----------

    def generic_action(self, batch_id: int, action: str, data: dict[str, Any]) -> dict[str, Any]:
        action = (action or "").strip()
        actor = str(pick(data, "actor", "operator", "actor_name", "经办人") or "工作台经办")
        if action in ("签收接收清单", "受理签收", "批量受理", "登记受理", "签收", "受理"):
            return self.accept_batch(batch_id, data, actor)
        if action in ("开检", "打开试管", "开始检测"):
            tube_id = pick(data, "tube_id", "tubeId", "试管id", "tube")
            if tube_id is None:
                raise WorkflowError("批量开检需要在载荷中指定 tube_id（或逐管调用开检接口）", code="TUBE_ID_REQUIRED")
            return self.open_tube(tube_id, data, actor)
        if action in ("提交检测确认", "检测确认", "确认检测", "提交单管结果"):
            tube_id = pick(data, "tube_id", "tubeId", "试管id", "tube")
            if tube_id is None:
                raise WorkflowError("检测确认需要指定 tube_id 并提交实测结果", code="TUBE_ID_REQUIRED")
            return self.confirm_tube(tube_id, data, actor)
        if action in ("申请破管补采", "破管补采", "申请补采"):
            return self.request_replenishment(
                batch_id=batch_id,
                tube_id=pick(data, "tube_id", "tubeId", "试管id"),
                payload=data,
                actor=actor,
            )
        if action in ("补采试管", "补录第三支", "补录试管", "补入试管"):
            return self.supplement_tube(batch_id, data, actor)
        if action in ADOPT_ACTIONS:
            return self.adopt_batch(batch_id, data, actor)
        raise WorkflowError(f"动作「{action}」不属于测土样管批量交割可执行范围", code="UNKNOWN_ACTION")


def tube_view(tube: dict[str, Any]) -> dict[str, Any]:
    """单管对外视图：规范字段 + 中文别名，供清单/台账/前端使用。"""
    result = tube.get("result") or None
    return {
        "id": tube.get("id"),
        "tube_id": tube.get("id"),
        "position": tube.get("position"),
        "采样位置": tube.get("position"),
        "point": tube.get("position"),
        "tube_no": tube.get("tube_no"),
        "管号": tube.get("tube_no"),
        "physical_id": tube.get("physical_id"),
        "试管条码": tube.get("physical_id"),
        "physical_auto": tube.get("physical_auto", False),
        "condition": tube.get("condition"),
        "完好情况": tube.get("condition"),
        "field_id": tube.get("field_id"),
        "田块编号": tube.get("field_id"),
        "role": tube.get("role"),
        "补采管": tube.get("role") == "replacement",
        "replaces_tube_id": tube.get("replaces_tube_id"),
        "status": tube.get("status"),
        "状态": tube.get("status"),
        "note": tube.get("note", ""),
        "accepted_at": tube.get("accepted_at"),
        "accepted_by": tube.get("accepted_by"),
        "accept_note": tube.get("accept_note"),
        "opened_at": tube.get("opened_at"),
        "opened_by": tube.get("opened_by"),
        "confirmed_at": tube.get("confirmed_at"),
        "confirmed_by": tube.get("confirmed_by"),
        "confirm_request_id": tube.get("confirm_request_id"),
        "result": result,
        "检测结果": result.get("text") if isinstance(result, dict) else None,
        "result_ready": tube.get("status") == TUBE_TESTED and bool(result and (result.get("nutrients") or result.get("text"))),
        "history": tube.get("history", []),
    }


tube_domain = SoilTubeDomain()




