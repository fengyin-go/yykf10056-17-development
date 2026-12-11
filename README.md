# 农田托管调度台

农技员编排托管田块、分配农机与作业时序，各方签收农事后按统一作业计划执行。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 田块登记 | `field` | 田块 | 田块编号、面积亩、土壤类型 |
| 农时编排 | `season` | 农时 | 农时名称、起止日期、作物类型 |
| 农机调度 | `machine` | 农机 | 农机编号、农机类型、驾驶员 |
| 作业通知 | `task` | 作业单 | 作业日期、作业类型、田块编号 |
| 耕耘记录 | `tillage` | 耕耘记录 | 作业日期、耕地深度、旋耕次数 |
| 播种记录 | `seed` | 播种记录 | 播种日期、种子品种、播种量斤 |
| 灌溉安排 | `irrigate` | 灌溉安排 | 灌溉日期、灌溉方式、水量方 |
| 施肥记录 | `fertilize` | 施肥记录 | 施肥日期、肥料种类、用量公斤 |
| 植保记录 | `pesticide` | 植保记录 | 施药日期、药剂名称、用量毫升 |
| 收获安排 | `harvest` | 收获安排 | 收获日期、预计产量、收割方式 |
| 烘干批次 | `drying` | 烘干批次 | 批次编号、进粮日期、水分率 |
| 仓储记录 | `storage` | 仓储记录 | 入库日期、仓号柜号、入库重量 |
| 品质检测 | `quality` | 品质检测 | 检测日期、样本编号、检测项目 |
| 变更签收 | `change` | 变更单 | 变更事项、影响田块、生效日期 |
| 田管进度 | `progress` | 田管进度 | 田块编号、当前阶段、完成率 |
| 农事笔记 | `note` | 农事笔记 | 记录日期、田块编号、观察内容 |
| 农技交接 | `handover` | 交接单 | 交出人员、接班农技、遗留事项 |
| 季末计划 | `seasonplan` | 季末计划 | 季度名称、耕种方案、植保方案 |
| 产量记录 | `cropyield` | 产量记录 | 田块编号、实收产量、亩产公斤 |
| 测土配方 | `soil` | 测土配方 | 采样日期、氮含量、磷含量 |
| 样管批量交割 | `soiltube`（专用接口前缀 `/api/soil-tube`，别名 `/api/soiltube/*`） | 测土样管批量交割单 / 样管检测接收清单 | 接收清单号、田块编号、采样组、采样位置/管号/实物条码、受理与检测状态、三点整组条件 |

## 测土样管批量交割链路

在原有“测土配方按记录登记氮磷钾”之外，新增同田成组采样的实物交割与实验室办理链路：

1. **批量交割**：采样负责人按采样位置录入一批试管（位置、管号、全局唯一实物条码、完好情况），
   `POST /api/soil-tube/batches` 生成实验室可办理的**样管检测接收清单**（`JSD-…`）与交割回执。
2. **清单受理**：化验台在清单上按试管子集实际签收（`POST /api/soil-tube/batches/{id}/accept`，
   也可逐管 `/tubes/{tube_id}/accept`）；破裂管不能签收为完好样品。
3. **开检与单管确认**：`POST /api/soil-tube/tubes/{id}/open`、
   `POST /api/soil-tube/tubes/{id}/confirm`（提交氮磷钾实测值）。确认按试管幂等：
   同一 `request_id` 重放返回原回执；响应丢失后重开原清单（`GET /api/soil-tube/batches/{id}`）
   即可恢复原记录，对已出值试管再次确认返回 `TUBE_RESULT_EXISTS`，不会新增一支。
4. **破管补采**：`POST /api/soil-tube/tubes/{id}/replenish` 登记补采申请，
   `POST /api/soil-tube/batches/{id}/supplement` 交入同田新实物管（`replaces_tube_id` 关联原破裂点）。
5. **整组采用**：三个采样点都有“已检测且有实测值”的有效管后，从测土配方发起
   `POST /api/soil/{soil_id}/adopt-group`（或 `/api/soil-tube/batches/{id}/adopt`、
   `/api/soil-tube/groups/{group_key}/adopt`，通用动作 `POST /api/soil/{id}/actions {"action":"采用整组"}`）。
   不满足三点齐备时返回 `ok:false / GROUP_NOT_READY` 与逐点缺失原因；成功则生成带全局顺序号的
   采用回执，把三点氮磷钾均值与回执号回写 `soil` 记录。

硬约束由领域服务 `backend/app/services/soil_tube.py` 统一保证：

- 采样组固定属于一个田块；**不同田块的同号试管不能计入本次现场采样**（`CROSS_FIELD_TUBE`）。
- 同一实物试管（实物条码全局唯一）已交割/受理后不能再次登记为另一支（`PHYSICAL_TUBE_DUPLICATE`）。
- **一管完整检测不能冒充三点齐备的配方结论**；只有两支时 `readiness.adoptable/authorized` 为假，
  第一支已出值也会标明“尚未授权整组”，可经原接收清单复查是哪一点未到。
- 所有写操作在进程内锁 + SQLite `BEGIN IMMEDIATE` 中串行化，只增事件台账
  （`GET /api/soil-tube/events?batch_id=…`，每条带单调 `seq` 与回执号），并发的检测确认与
  整组采用申请按真实提交顺序入账，各自返回带 `seq` 的回执。

前端专用办理台在 `frontend` 的 `/soiltube` 路由（侧边栏“样管批量交割”），
支持建批、逐管受理/开检/录值、破管补采、三点状态看板、发起整组采用与台账查看。

### 场景验收脚本

`tools/verify_soil_tube.py` 用纯标准库按任务叙述跑完整场景（含双线程竞速、响应丢失重放、
跨田 3 号攻击、补采后回写），`tools/regression_existing.py` 回归既有 20 个通用模块与跨模块路由。
先启动后端（例如 `WORKBENCH_DB=/tmp/verify.sqlite3 ./run.sh` 后改端口或用 8000），再：

```bash
python3 tools/verify_soil_tube.py http://127.0.0.1:8000
python3 tools/regression_existing.py http://127.0.0.1:8000
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
