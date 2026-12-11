#!/usr/bin/env python3
"""测土样管批量交割 —— 按任务叙述编写的端到端验收脚本（纯标准库）。

用法：python3 verify_soil_tube.py [BASE_URL]
覆盖：批量交割生成接收清单、同田/同号/实物唯一约束、部分签收、开检、
检测确认与整组采用的并发回执次序、响应丢失幂等恢复、跨田 3 号攻击、
破管补采后三点齐备回写测土配方、通用资源路由别名。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011"

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  FAIL  {name} :: {detail}")


def call(method: str, path: str, body=None, timeout: int = 20):
    url = BASE + path
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
            return resp.status, (json.loads(text) if text else {})
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(text)
        except json.JSONDecodeError:
            return exc.code, {"_raw": text}
    except Exception as exc:  # 网络层失败也交给断言展示
        return 0, {"_network_error": repr(exc)}


def wait_health(retries: int = 60) -> bool:
    for _ in range(retries):
        try:
            status, body = call("GET", "/api/health")
            if status == 200 and body.get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def tube_by_pos(batch: dict, pos: int) -> dict:
    return next(t for t in batch["tubes"] if t["position"] == pos)


def main() -> int:
    print(f"== 测土样管批量交割验收 @ {BASE} ==")
    if not wait_health():
        print("后端未就绪")
        return 2

    # 0. 健康与模块注册
    _, health = call("GET", "/api/health")
    check("健康检查含 soiltube 模块计数", health.get("modules", 0) >= 21, str(health))
    _, overview = call("GET", "/api/overview")
    check("概览列出 soiltube", any(m["name"] == "soiltube" for m in overview.get("modules", [])),
          str(overview.get("modules"))[:300])

    # 1. 既有测土配方记录（按原通用接口登记氮磷钾）
    st, soil = call("POST", "/api/soil", {"values": {
        "采样日期": "2026-12-11", "氮含量": "待三点组测", "磷含量": "待三点组测",
        "钾含量": "待三点组测", "登记编号": "SOIL-DEMO-1", "负责人": "配方岗甲"}})
    check("登记测土配方成功", st == 200 and soil.get("ok") and soil["entry"]["id"], str(soil)[:300])
    soil_id = soil["entry"]["id"]

    # 2. 另一田块也有一支叫 3 号的试管（同号不同田，必须允许存在但不得充抵本组）
    st, other = call("POST", "/api/soil-tube/batches", {
        "field_id": "FIEL-OTHER", "field_name": "邻田地块", "sampling_leader": "外田采样员",
        "sampling_date": "2026-12-11", "group_code": "G-OTHER",
        "tubes": [
            {"position": 1, "tube_no": "1", "physical_id": "PHYS-O1", "condition": "完整"},
            {"position": 2, "tube_no": "2", "physical_id": "PHYS-O2", "condition": "完整"},
            {"position": 3, "tube_no": "3", "physical_id": "PHYS-O3", "condition": "完整"},
        ]})
    check("另一田块同号 3 号试管可独立交割", st == 200 and other.get("ok"), str(other)[:300])
    other_batch = other["batch"]
    foreign_t3 = tube_by_pos(other_batch, 3)
    check("外田 3 号物理身份为 PHYS-O3", foreign_t3["physical_id"] == "PHYS-O3", str(foreign_t3))

    # 3. 主田块同田成组：1、2 完整，3 破裂，关联测土配方
    st, created = call("POST", "/api/soil-tube/batches", {
        "field_id": "FIEL-0001", "field_name": "示范田一号", "sampling_leader": "采样负责人林",
        "sampling_date": "2026-12-11", "group_code": "G-MAIN", "group_key": "FIEL-0001::G-MAIN",
        "soil_id": soil_id,
        "tubes": [
            {"position": 1, "tube_no": "1", "physical_id": "PHYS-M1", "condition": "完整"},
            {"position": 2, "tube_no": "2", "physical_id": "PHYS-M2", "condition": "完整"},
            {"position": 3, "tube_no": "3", "physical_id": "PHYS-M3", "condition": "破裂"},
        ]})
    check("主组批量交割生成接收清单", st == 200 and created.get("ok") and created.get("list_no", "").startswith("JSD-"),
          str(created)[:400])
    batch = created["batch"]
    B = batch["id"]
    t1, t2, t3 = tube_by_pos(batch, 1), tube_by_pos(batch, 2), tube_by_pos(batch, 3)
    T1, T2, T3 = t1["id"], t2["id"], t3["id"]
    check("清单含三支试管且第三支为破裂状态", len(batch["tubes"]) == 3 and t3["status"] == "破裂待处理",
          str([(t["position"], t["status"]) for t in batch["tubes"]]))
    check("批次初始状态为破裂待补采", batch["status"] == "破裂待补采", batch["status"])
    check("初始整组条件不可采用且点名第3点", batch["readiness"]["adoptable"] is False
          and any(m["position"] == 3 and m["code"] == "broken" for m in batch["readiness"]["missing"]),
          json.dumps(batch["readiness"]["missing"], ensure_ascii=False))

    # 4. 同一物理试管不能在另一批次再次登记
    _, dup_phys = call("POST", "/api/soil-tube/batches", {
        "field_id": "FIEL-0009", "sampling_leader": "重复登记人",
        "tubes": [{"position": 1, "tube_no": "1", "physical_id": "PHYS-M1", "condition": "完整"}]})
    check("同一支实物试管重复登记被拒", dup_phys.get("ok") is False
          and dup_phys.get("code") == "PHYSICAL_TUBE_DUPLICATE", str(dup_phys)[:300])
    _, listing = call("GET", "/api/soiltube?size=200")
    check("被拒登记没有产生新批次", listing["total"] == 2, f"total={listing['total']}")

    # 5. 实验室只签收前两支
    _, acc = call("POST", f"/api/soil-tube/batches/{B}/accept",
                  {"tube_ids": [T1, T2], "accepted_by": "化验台签收员钱", "note": "只签收完整两支"})
    check("批量清单仅签收前两支成功", acc.get("ok") and acc.get("accepted_tube_ids") == [T1, T2], str(acc)[:300])
    _, detail = call("GET", f"/api/soil-tube/batches/{B}")
    bdoc = detail["batch"]
    check("前两支为已受理、第三支仍破裂",
          tube_by_pos(bdoc, 1)["status"] == "已受理"
          and tube_by_pos(bdoc, 2)["status"] == "已受理"
          and tube_by_pos(bdoc, 3)["status"] == "破裂待处理",
          str([(t["position"], t["status"]) for t in bdoc["tubes"]]))
    check("签收后已签收点数=2", bdoc["readiness"]["accepted_points"] == 2, str(bdoc["readiness"]))

    # 6. 打开第一支准备单管测试
    _, opened = call("POST", f"/api/soil-tube/tubes/{T1}/open", {"opened_by": "检验员周"})
    check("第一支开检成功", opened.get("ok") and opened["tube"]["status"] == "检测中", str(opened)[:300])

    # 7. 采样人提出破管补采
    _, rep = call("POST", f"/api/soil-tube/tubes/{T3}/replenish",
                  {"reason": "运输破裂，同田补采", "requester": "采样人陈"})
    check("破管补采申请已登记", rep.get("ok") and rep["replenishment"]["status"] == "待补采"
          and rep["replenishment"]["position"] == 3, str(rep)[:300])

    # 8. 并发竞速：检验员提交第一支检测确认  vs  另一岗从测土配方发起整组采用
    barrier = threading.Barrier(2)
    race: dict[str, dict] = {}

    def race_confirm() -> None:
        barrier.wait()
        race["confirm"] = call("POST", f"/api/soil-tube/tubes/{T1}/confirm", {
            "request_id": "CONFIRM-T1-RACE-1", "confirmed_by": "检验员周",
            "氮": 121.5, "磷": 18.2, "钾": 96.0,
        })

    def race_adopt() -> None:
        barrier.wait()
        race["adopt"] = call("POST", f"/api/soil/{soil_id}/adopt-group", {
            "request_id": "ADOPT-RACE-1", "applicant": "配方岗乙"})

    th1 = threading.Thread(target=race_confirm)
    th2 = threading.Thread(target=race_adopt)
    th1.start(); th2.start(); th1.join(15); th2.join(15)
    cs, cbody = race.get("confirm", (0, {}))
    as_, abody = race.get("adopt", (0, {}))
    check("竞速中第一支检测确认实际提交成功", cs == 200 and cbody.get("ok") and cbody.get("code") == "CONFIRMED",
          f"status={cs} body={str(cbody)[:400]}")
    check("第一支实测值落账（氮 121.5）",
          cbody.get("tube", {}).get("result", {}).get("nutrients", {}).get("氮", {}).get("numeric") == 121.5,
          str(cbody.get("tube", {}).get("result"))[:300])
    check("第一支出值后仍被明确告知未授权整组",
          cbody.get("group_ready_to_adopt") is False and cbody.get("group_authorized") is False
          and "尚未授权整组" in cbody.get("message", ""), cbody.get("message", ""))
    check("竞速中的整组采用在只有两支时被阻断", as_ == 200 and abody.get("ok") is False
          and abody.get("code") == "GROUP_NOT_READY", f"status={as_} body={str(abody)[:400]}")
    check("阻断回执不可继续且点名缺失采样点",
          abody.get("receipt", {}).get("continuable") is False
          and len(abody.get("group", {}).get("missing", [])) >= 2,
          str(abody.get("receipt")) + str(abody.get("group", {}).get("missing"))[:300])
    cseq = cbody.get("receipt", {}).get("seq")
    aseq = abody.get("receipt", {}).get("seq")
    check("两个回执都有全局顺序号且互不相同", isinstance(cseq, int) and isinstance(aseq, int) and cseq != aseq,
          f"cseq={cseq} aseq={aseq}")
    order = "检测确认先提交" if cseq < aseq else "整组采用申请先提交"
    print(f"  i  并发提交次序（按事件台账 seq）：{order}（confirm seq={cseq}, adopt seq={aseq}）")

    _, events = call("GET", f"/api/soil-tube/events?batch_id={B}&limit=50")
    last_actions = [e["action"] for e in events["items"][-2:]]
    check("事件台账如实记录两个并发动作", set(last_actions) == {"tube_confirmed", "group_adopt_blocked"}, str(last_actions))
    seqs = [e["seq"] for e in events["items"]]
    check("事件 seq 严格递增", seqs == sorted(seqs) and len(seqs) == len(set(seqs)), str(seqs))
    _, bdoc2_resp = call("GET", f"/api/soil-tube/batches/{B}")
    bdoc2 = bdoc2_resp["batch"]
    check("竞速后第一支仅一条结果、试管总数仍为 3",
          tube_by_pos(bdoc2, 1)["status"] == "已检测" and len(bdoc2["tubes"]) == 3
          and tube_by_pos(bdoc2, 1)["result"]["nutrients"]["氮"]["numeric"] == 121.5,
          str([(t["id"], t["status"]) for t in bdoc2["tubes"]]))
    check("竞速后整组仍未授权", bdoc2["readiness"]["authorized"] is False
          and bdoc2["readiness"]["adoptable"] is False, str(bdoc2["readiness"]))

    # 9. 响应丢失：同一 request_id 重试 -> 原回执重放；换号重复确认 -> 拒绝且不覆盖
    _, replay = call("POST", f"/api/soil-tube/tubes/{T1}/confirm", {
        "request_id": "CONFIRM-T1-RACE-1", "confirmed_by": "检验员周",
        "氮": 121.5, "磷": 18.2, "钾": 96.0})
    check("响应丢失后同 request_id 重放原记录", replay.get("ok") and replay.get("replayed") is True
          and replay["receipt"]["receipt_no"] == cbody["receipt"]["receipt_no"], str(replay)[:300])
    _, reopen = call("GET", f"/api/soil-tube/tubes/{T1}")
    check("其他经办重开原单可恢复第一支原结果",
          reopen["tube"]["result"]["nutrients"]["氮"]["numeric"] == 121.5
          and reopen["tube"]["status"] == "已检测", str(reopen)[:300])
    _, dup_confirm = call("POST", f"/api/soil-tube/tubes/{T1}/confirm", {
        "request_id": "CONFIRM-T1-RETRY-NEW", "氮": 999, "磷": 999, "钾": 999})
    check("对已出值试管再次确认被拒（不能再算一支）",
          dup_confirm.get("ok") is False and dup_confirm.get("code") == "TUBE_RESULT_EXISTS", str(dup_confirm)[:300])
    _, after_dup = call("GET", f"/api/soil-tube/tubes/{T1}")
    check("重复提交没有覆盖原实测值", after_dup["tube"]["result"]["nutrients"]["氮"]["numeric"] == 121.5,
          str(after_dup["tube"]["result"]))
    _, rcpt = call("GET", f"/api/soil-tube/receipt/{cbody['receipt']['receipt_no']}")
    check("原检测回执可按回执号恢复", rcpt.get("ok") and rcpt["receipt"]["seq"] == cseq, str(rcpt)[:200])

    # 10. 只有两支时的状态告知与原受理复查
    _, gview = call("GET", "/api/soil-tube/groups/FIEL-0001::G-MAIN")
    rd = gview["readiness"]
    check("两支可用时整组不可采用且未授权", rd["adoptable"] is False and rd["authorized"] is False, str(rd))
    p1 = next(p for p in rd["points"] if p["position"] == 1)
    check("第一支已有可签测值时明确 result_ready 但未授权整组",
          p1["tube"]["result_ready"] is True and p1["code"] == "tested", str(p1))
    p2 = next(p for p in rd["points"] if p["position"] == 2)
    p3 = next(p for p in rd["points"] if p["position"] == 3)
    check("借原受理复查能指出第2点待结果、第3点破裂未到",
          p2["code"] in ("accepted", "testing") and p3["code"] == "broken",
          f"p2={p2['code']} p3={p3['code']}")
    _, sheet = call("GET", f"/api/soil-tube/batches/{B}/receipt")
    check("接收清单原单含每管受理/检测轨迹", len(sheet["receipt_sheet"]["tubes"]) == 3
          and all(t.get("history") for t in sheet["receipt_sheet"]["tubes"]), "history missing")

    # 11. 从另一田带一支也叫 3 号的试管提交，不得补成完好第三点
    _, attack_field = call("POST", f"/api/soil-tube/batches/{B}/supplement", {
        "position": 3, "tube_no": "3", "physical_id": "PHYS-O3", "field_id": "FIEL-OTHER"})
    check("外田 3 号（显式异田）补入被拒 CROSS_FIELD_TUBE",
          attack_field.get("ok") is False and attack_field.get("code") == "CROSS_FIELD_TUBE", str(attack_field)[:300])
    _, attack_phys = call("POST", f"/api/soil-tube/batches/{B}/supplement", {
        "position": 3, "tube_no": "3", "physical_id": "PHYS-O3"})
    check("复用外田实物身份补入被拒 PHYSICAL_TUBE_DUPLICATE",
          attack_phys.get("ok") is False and attack_phys.get("code") == "PHYSICAL_TUBE_DUPLICATE", str(attack_phys)[:300])
    _, attack_fresh = call("POST", f"/api/soil-tube/batches/{B}/supplement", {
        "position": 3, "tube_no": "3", "physical_id": "PHYS-FAKE-3", "field_id": "FIEL-OTHER"})
    check("新条码但声明外田的 3 号仍被拒",
          attack_fresh.get("ok") is False and attack_fresh.get("code") == "CROSS_FIELD_TUBE", str(attack_fresh)[:300])
    _, after_attack = call("GET", f"/api/soil-tube/batches/{B}")
    bdoc = after_attack["batch"]
    check("攻击后本组仍只有原 3 管、第3点仍是破裂原管",
          len(bdoc["tubes"]) == 3 and tube_by_pos(bdoc, 3)["id"] == T3
          and tube_by_pos(bdoc, 3)["status"] == "破裂待处理"
          and all(t["physical_id"] != "PHYS-O3" for t in bdoc["tubes"]),
          str([(t["id"], t["physical_id"], t["status"]) for t in bdoc["tubes"]]))

    # 12. 合规破管补采：同田新实物管补第 3 点
    _, supp = call("POST", f"/api/soil-tube/batches/{B}/supplement", {
        "request_id": "SUPPL-3-OK-1", "position": 3, "tube_no": "3",
        "physical_id": "PHYS-M3-R", "condition": "完整", "reason": "破管补采新管",
        "sampling_leader": "采样负责人林"})
    check("同田新 3 号补采登记成功", supp.get("ok") and supp.get("code") == "SUPPLEMENTED", str(supp)[:300])
    r3 = supp["tube"]
    R3 = r3["id"]
    check("补采管标记 replacement 且替换原破裂管",
          r3["role"] == "replacement" and r3["replaces_tube_id"] == T3 and r3["status"] == "待受理", str(r3))
    _, after_supp = call("GET", f"/api/soil-tube/batches/{B}")
    bdoc = after_supp["batch"]
    check("清单变为 4 条试管记录且补采单闭环",
          len(bdoc["tubes"]) == 4
          and any(r["position"] == 3 and r["status"] == "已补采" and r["new_tube_id"] == R3 for r in bdoc["replenishments"]),
          str(bdoc["replenishments"]))
    check("第3点有效管已切换为补采管",
          bdoc["readiness"]["points"][2]["tube"]["id"] == R3
          and bdoc["readiness"]["points"][2]["code"] == "registered", str(bdoc["readiness"]["points"][2]))

    # 13. 补齐第2、第3补采管的受理/开检/确认（第2支在首次签收时已受理）
    _, acc2 = call("POST", f"/api/soil-tube/batches/{B}/accept",
                   {"tube_ids": [T2, R3], "accepted_by": "化验台签收员钱"})
    check("第2支已受理被幂等跳过、补采第3支受理成功",
          acc2.get("ok") and acc2.get("accepted_tube_ids") == [R3]
          and any(s["tube_id"] == T2 for s in acc2.get("skipped", [])), str(acc2)[:240])
    _, acc_r3 = call("POST", f"/api/soil-tube/batches/{B}/accept",
                     {"tube_ids": [R3], "accepted_by": "化验台签收员钱"})
    check("补采第3支重复签收幂等", acc_r3.get("ok") and acc_r3.get("accepted_tube_ids") == []
          and len(acc_r3.get("skipped", [])) == 1, str(acc_r3)[:200])
    _, op2 = call("POST", f"/api/soil-tube/tubes/{T2}/open", {"opened_by": "检验员周"})
    _, op3 = call("POST", f"/api/soil-tube/tubes/{R3}/open", {"opened_by": "检验员周"})
    check("第2、第3补采管开检", op2.get("ok") and op3.get("ok"), f"{op2.get('code')} {op3.get('code')}")
    _, conf2 = call("POST", f"/api/soil-tube/tubes/{T2}/confirm", {
        "request_id": "CONFIRM-T2-1", "confirmed_by": "检验员周", "氮": 130.0, "磷": 20.0, "钾": 100.0})
    _, conf3 = call("POST", f"/api/soil-tube/tubes/{R3}/confirm", {
        "request_id": "CONFIRM-R3-1", "confirmed_by": "检验员周", "氮": 118.0, "磷": 16.4, "钾": 92.0})
    check("第2管结果确认", conf2.get("ok") and conf2["group_ready_to_adopt"] is False, str(conf2.get("message")))
    check("第3补采管结果确认且三点齐备", conf3.get("ok") and conf3.get("group_ready_to_adopt") is True
          and conf3.get("group_authorized") is False, str(conf3.get("message")))
    _, ready_doc = call("GET", f"/api/soil-tube/batches/{B}")
    check("批次进入检测完成待采用", ready_doc["batch"]["status"] == "检测完成待采用"
          and ready_doc["batch"]["readiness"]["tested_points"] == 3, ready_doc["batch"]["status"])

    # 14. 再次发起整组采用 -> 成功回执并回写测土配方
    _, adopt_ok = call("POST", f"/api/soil/{soil_id}/adopt-group", {
        "request_id": "ADOPT-OK-1", "applicant": "配方岗乙"})
    check("三点齐备后整组采用成功并取得可继续回执",
          adopt_ok.get("ok") and adopt_ok.get("code") == "GROUP_ADOPTED"
          and adopt_ok["receipt"]["continuable"] is True, str(adopt_ok)[:400])
    success_receipt = adopt_ok["receipt"]["receipt_no"]
    combined_n = adopt_ok["combined"]["氮"]["numeric"]
    check("三点合用氮均值正确（(121.5+130+118)/3=123.167）", combined_n == round((121.5 + 130 + 118) / 3, 3),
          str(adopt_ok.get("combined")))
    soil_row = adopt_ok.get("soil") or {}
    clauses = {
        "status": soil_row.get("status") == "已确认",
        "adopt_status": soil_row.get("整组采用状态") == "整组已采用",
        "receipt_eq": soil_row.get("整组采用回执") == success_receipt,
        "n_mean": ("三点均值" in str(soil_row.get("氮含量")) or "3点均值" in str(soil_row.get("氮含量"))),
        "batch_eq": soil_row.get("样管批次编号") == created["batch"]["batch_no"],
        "success_receipt": success_receipt,
        "soil_receipt": soil_row.get("整组采用回执"),
        "created_batch_no": created["batch"]["batch_no"],
    }
    check("结果关联回测土配方记录（氮磷钾均值+回执+状态）", all(v is True for k, v in clauses.items() if k not in ("success_receipt", "soil_receipt", "created_batch_no")),
          json.dumps(clauses, ensure_ascii=False) + " || " + json.dumps({k: soil_row.get(k) for k in ("status", "氮含量", "磷含量", "钾含量", "整组采用状态", "整组采用回执", "样管批次编号")}, ensure_ascii=False))
    _, soil_get = call("GET", f"/api/soil/{soil_id}")
    check("通用测土配方详情可查到整组回写", soil_get.get("整组采用状态") == "整组已采用"
          and soil_get.get("采样组编号") == "FIEL-0001::G-MAIN", str(soil_get)[:300])

    # 15. 幂等/重复采用与通用路由
    _, adopt_replay = call("POST", f"/api/soil/{soil_id}/adopt-group", {"request_id": "ADOPT-OK-1"})
    check("成功采用同 request_id 重放原回执", adopt_replay.get("ok") and adopt_replay.get("replayed") is True
          and adopt_replay["receipt"]["receipt_no"] == success_receipt, str(adopt_replay)[:200])
    _, adopt_again = call("POST", f"/api/soil-tube/batches/{B}/adopt", {"applicant": "复核岗"})
    check("重复发起采用返回已采用且不新增结论", adopt_again.get("ok") and adopt_again.get("code") == "GROUP_ALREADY_ADOPTED",
          str(adopt_again)[:200])
    _, final_doc = call("GET", f"/api/soil-tube/batches/{B}")
    adoption_records = final_doc["batch"]["adoptions"]
    check("采用记录恰为 1 次阻断申请 + 1 次成功采用",
          len(adoption_records) == 2
          and adoption_records[0]["status"].startswith("已驳回")
          and adoption_records[1]["status"] == "整组采用已回执",
          str([(a.get("status"), a.get("receipt_no")) for a in adoption_records]))
    _, gt_list = call("GET", "/api/soiltube?size=200")
    main_summary = next((r for r in gt_list["items"] if r["id"] == B), None)
    check("通用 /api/soiltube 列表展示主批次整组已采用", main_summary and main_summary["整组状态"] == "整组已采用"
          and main_summary["已出值数"] == 3, str(main_summary))
    _, gt_detail = call("GET", f"/api/soiltube/{B}")
    check("通用 /api/soiltube/{id} 返回完整清单", gt_detail.get("id") == B and len(gt_detail.get("tubes", [])) == 4,
          str(gt_detail)[:200])
    _, gt_action = call("POST", f"/api/soiltube/{B}/actions", {"action": "发起采用整组", "applicant": "工作台复核"})
    check("通用 soiltube 动作分派可执行采用", gt_action.get("ok") is True and gt_action.get("entry", {}).get("id") == B,
          str(gt_action)[:200])
    _, soil_action = call("POST", f"/api/soil/{soil_id}/actions", {"action": "采用整组"})
    check("通用 soil 动作「采用整组」打通链路", soil_action.get("ok") is True
          and soil_action.get("entry", {}).get("整组采用状态") == "整组已采用", str(soil_action)[:200])
    _, bad_action = call("POST", f"/api/soiltube/{B}/actions", {"action": "不存在的动作"})
    check("未知动作被拒绝", bad_action.get("ok") is False and "不属于" in bad_action.get("message", ""), str(bad_action)[:200])

    # 16. 并发压力：10 个重复采用 / 8 个重复确认，状态不被破坏
    stress: dict[str, list] = {"adopt": [], "confirm": []}
    lock = threading.Lock()

    def stress_adopt(i: int) -> None:
        stt, bd = call("POST", f"/api/soil-tube/groups/FIEL-0001::G-MAIN/adopt", {"request_id": f"STRESS-ADOPT-{i}"})
        with lock:
            stress["adopt"].append((stt, bd.get("ok"), bd.get("code")))

    def stress_confirm(i: int) -> None:
        stt, bd = call("POST", f"/api/soil-tube/tubes/{T1}/confirm", {
            "request_id": f"STRESS-CONF-{i}", "氮": 1, "磷": 1, "钾": 1})
        with lock:
            stress["confirm"].append((stt, bd.get("ok"), bd.get("code")))

    threads = [threading.Thread(target=stress_adopt, args=(i,)) for i in range(10)]
    threads += [threading.Thread(target=stress_confirm, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(20)
    check("10 路并发采用全部安全返回", all(item[0] == 200 and item[1] for item in stress["adopt"]), str(stress["adopt"]))
    check("8 路并发重复确认全部被幂等/重复守卫拦截",
          all(item[0] == 200 and item[1] is False and item[2] == "TUBE_RESULT_EXISTS" for item in stress["confirm"]),
          str(stress["confirm"]))
    _, stress_doc = call("GET", f"/api/soil-tube/batches/{B}")
    check("并发压力后采用记录仍为 2 条、第一支结果仍为原值",
          len(stress_doc["batch"]["adoptions"]) == 2
          and tube_by_pos(stress_doc["batch"], 1)["result"]["nutrients"]["氮"]["numeric"] == 121.5
          and len(stress_doc["batch"]["tubes"]) == 4,
          str(len(stress_doc["batch"]["adoptions"])))

    print(f"\n== 结果：PASS={PASS} FAIL={FAIL} ==")
    if FAILURES:
        print("失败项：")
        for item in FAILURES:
            print(" -", item)
        return 1
    print("全部场景断言通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
