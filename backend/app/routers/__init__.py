"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import business, resource, soil_tube

# 注册顺序即匹配顺序：
# 1) soil_tube 含 /api/soiltube/batches 等字面量子路径，必须先于 resource 的
#    /api/{module}/{entry_id} 动态路由；
# 2) business 的 /api/business/progress-dashboard 等三段固定路径同样要先于
#    resource 的 /api/{module}/{entry_id}，否则会被当成 entry_id=int 而 422；
# 3) resource 通用动态路由最后注册。
# main.py 按顺序取每个模块的 .router 注册；health/overview 已在 main 中先行注册。
ROUTERS = [soil_tube, business, resource]
