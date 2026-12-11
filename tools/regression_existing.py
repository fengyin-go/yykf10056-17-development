#!/usr/bin/env python3
"""既有 18 个通用模块与跨模块路由的回归冒烟（纯标准库）。"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011"
FAIL = 0


def call(method, path, body=None, raw=False):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            text = r.read().decode("utf-8-sig")
            if raw:
                return r.status, text, dict(r.headers)
            return r.status, (json.loads(text) if text else {}), dict(r.headers)
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        if raw:
            return exc.code, text, dict(exc.headers)
        try:
            return exc.code, json.loads(text), dict(exc.headers)
        except json.JSONDecodeError:
            return exc.code, {"_raw": text[:300]}, dict(exc.headers)


def check(name, cond, detail=""):
    global FAIL
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f" :: {detail}"))
    if not cond:
        FAIL += 1


def main() -> int:
    s, h, _ = call("GET", "/api/health")
    check("health 21 模块", s == 200 and h.get("modules") == 21, str(h))

    s, o, _ = call("GET", "/api/overview")
    names = [m["name"] for m in o.get("modules", [])]
    check("overview 含全部模块与 soiltube", len(names) == 21 and "soiltube" in names, str(names))

    for module in ("field", "season", "machine", "task", "tillage", "seed", "irrigate",
                   "fertilize", "pesticide", "harvest", "drying", "storage", "quality",
                   "change", "progress", "note", "handover", "seasonplan", "cropyield", "soil"):
        s, page, _ = call("GET", f"/api/{module}?size=5")
        check(f"通用列表 /api/{module}", s == 200 and page.get("total", 0) >= 3, f"{s} {str(page)[:160]}")

    s, qa, _ = call("POST", "/api/quality", {"values": {
        "检测日期": "2026-12-11", "样本编号": "QUAL-REG", "检测项目": "回归检测"}})
    check("通用登记 quality", qa.get("ok") and qa["entry"]["id"] >= 4, str(qa)[:200])
    qid = qa["entry"]["id"]
    s, act, _ = call("POST", f"/api/quality/{qid}/actions", {"action": "确认检测"})
    check("通用动作 quality 确认检测", act.get("ok") and act["entry"]["status"] == "已确认", str(act)[:200])

    # 原先会被 resource 动态路由 shadow 的三段 business 固定路径
    for path in ("/api/business/progress-dashboard", "/api/business/change-hold-plan",
                 "/api/business/handover-freeze"):
        s, body, _ = call("GET", path)
        check(f"跨模块固定路由 {path}", s == 200 and body.get("ok") is True, f"{s} {str(body)[:200]}")

    s, fs, _ = call("GET", "/api/business/field-soil/1")
    check("跨模块 field-soil/1", s == 200 and fs.get("ok") and "soil_records" in fs, str(fs)[:200])

    s, stl, _ = call("GET", "/api/soiltube?size=20")
    check("新模块通用列表 /api/soiltube", s == 200 and stl.get("total", 0) >= 1, str(stl)[:200])

    s, csv, headers = call("GET", "/api/soiltube/export", raw=True)
    first_line = csv.splitlines()[0] if csv else ""
    check("soiltube CSV 导出", s == 200 and "text/csv" in headers.get("content-type", "")
          and "接收清单号" in first_line, f"{s} {headers.get('content-type')} {first_line[:120]}")

    s, notfound, _ = call("GET", "/api/no-such-module")
    check("未知模块 404", s == 404, str(s))

    print(f"\nREGRESSION FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
