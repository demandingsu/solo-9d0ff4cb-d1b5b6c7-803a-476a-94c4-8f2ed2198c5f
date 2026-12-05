# 分装台净重标签 API（FastAPI + SQLite + Docker Compose）

分装台有些筐和内托已经装果，只剩**成套空称记录**。本服务把每条空称记录建模为
线性方程，精确求解“某箱所用筐托组合”的空重是否**唯一可算、为正、且不超过毛重**，
满足才出净重签；空称更正后自动核对全部受影响的签并换签，算不出有效净重的箱子
列入换签清单并标记 **待复秤**。并箱时把两个半箱倒入新箱：登记时按现用签的精确
净重核对新箱与两原箱合计之差是否在允差内，两原箱退出、旧签留档；之后查单再用
当前空称按并箱时的筐托/毛重复核三箱净重。

- 技术栈：FastAPI 0.115 · Pydantic v2 · SQLite（标准库 `sqlite3`）· 精确有理数运算（`fractions.Fraction` + RREF）
- 启动：`docker compose up --build`，然后打开 **http://localhost:8000/docs**
- 端到端剧本：`bash scripts/demo.sh`（87 项断言，可重复执行，会先重置演示数据）

---

## 1. 业务规则与求解模型

每条**空称记录**包含：

- `items`：这套空称里的筐/内托件号列表，如 `["K-A1","T-B1"]`；
- `total_grams`：成套空称总克数（正数，支持小数）。

设第 `i` 个件号的真实空重为未知数 `w_i`，每条记录给出一个方程：

```
Σ_{item ∈ record.items} w_item = total_grams
```

单件空重**可以永远未知**（例如只称过“筐+托”成套）。出签时给定箱子实际使用的
组合 `target_items`（系数向量 `c`，每个件号计 1 次），需要求：

```
T = Σ_{item ∈ target} w_item
```

判定与计算（`app/tare_solver.py`，全程 `Fraction` 精确运算，无浮点误差）：

1. 先检查全部空称方程 `A·w = b` 是否相容（高斯-若尔当消元）；不相容说明记录互相矛盾。
2. 解转置方程组 `Aᵀ·λ = c`：
   - **有解 ⇔ 目标组合向量属于记录行空间 ⇔ 组合空重能被唯一算出**；
   - 此时 `T = λ·b`，即使 `λ` 不唯一（记录冗余），在方程相容的前提下 `T` 仍唯一；
   - 同时得到按原记录表达的推导证书，例如
     `K-A2+T-B1 = TC-A1×1 + TC-A2×1 − TC-A3×1 = 1200+1350−1250 = 1300g`。
3. 出签三道闸（缺一不可）：
   - `unique == true`，否则 `422 tare_not_unique`；
   - `T > 0`，否则 `422 tare_not_positive`（代数可能推出负的组合空重，物理不成立）；
   - `T ≤ gross_grams`，否则 `422 tare_exceeds_gross`（空重不得超过毛重）。
   - 通过后 `net_grams = gross_grams − T`，签发新签。

**矛盾退回**：新录或更正的记录先与“其余全部记录”一起做相容性检查；一旦矛盾
（如同组件组合两个总重、或线性依赖记录的和对不上），接口返回 `409 tare_conflict`，
且检查发生在写事务之前——本次改动不落库，原记录、原签、换签事件全部照旧。

**更正传播**：空称新增/更正/删除后，在同一写事务内对所有曾出签的箱子重算：

- 新值有效且与现用签空重一致 → `unchanged`，沿用现签；
- 新值有效但净重变了（或从待复秤恢复）→ 为该箱插入**新版本签**（`version+1`，
  新 `label_no`），旧签 `is_current=0`，写一条 `relabeled` 事件；
- 新值无效（不可唯一 / 非正 / 超毛重 / 方程组矛盾）→ 旧现签置为非当前，
  在 `reweigh_marks` 登记 **待复秤**（含原因与说明），写 `pending_reweigh` 事件。

**同箱只认新签**：`labels` 中每箱至多一行 `is_current=1`；
`GET /api/boxes/{box_no}/label` 永远返回当前有效签或待复秤状态；旧版本仍可经
`GET /api/labels/{id}` 追溯。

**换签清单** `GET /api/relabel-list`：默认按“每箱最新一条事件”汇总，列出
`outcome=relabeled` 的箱子及 `old_net_grams → new_net_grams`、新签号；
`outcome=pending_reweigh` 的箱子 `new_net_grams=null` 并带 `reason`
（`not_unique / not_positive / exceeds_gross / system_inconsistent`）。
`?history=true` 可看全部事件流水。

**并箱** `POST /api/merges`：分装员把两个半箱的果倒进一个新箱，给新箱出签后再登记并箱。

- 入参：两个原箱号、一个新箱号（三个箱号必须互不相同）、净重允差（克）、可选备注；
- **登记核对**：按登记时现用签的**精确净重**核对，`|新箱净重 − (原箱1 + 原箱2)| ≤ 允差`；
- **前提**：三个箱都必须有现用签；每个箱号只能参与一次并箱；已退出的原箱号不能再出签
  （`409 box_exited`），也不能再参与并箱；
- **成功**：保存登记时三个签号/净重/筐托/毛重快照；两原箱退出（旧签 `is_current=0` 留档，
  箱号登记在 `box_exits`），新箱保留现用签；
- **失败整单退回**：任一条件不满足（无现用签、超差、箱号重复/已参与、已退出）→
  `422/409`，库不发生变化，此前的签和并箱单照旧；
- **查单复核** `GET /api/merges/{id}`：用**当前空称** + 并箱时的**筐托、毛重**重算三箱净重；
  算不出有效净重（`not_unique / not_positive / exceeds_gross / system_inconsistent`）
  或与合计超差（`net_mismatch`）→ 状态 `pending_review`（待复核）。待复核单仍可回查
  原单三签快照，两原箱**保持退出**；空称更正并复核通过后自动恢复 `merged`。
  空称新增/更正/删除时，全部并箱单会顺带复核，状态变化写入 `merge_recheck_events`。

---

## 2. API 一览（交互式文档见 `/docs`）

所有业务接口前缀 `/api`；请求/响应均为 JSON，克数字段为数值（整数克返回 int，
分数派生值最多保留 6 位小数），并附带 `*_exact` 精确分数字符串与推导证书。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 健康检查（Compose 探针使用） |
| GET | `/` | 中文导航页，链接到 `/docs` |
| GET | `/api/tare-records` | 全部空称记录（含件号、总克数） |
| POST | `/api/tare-records` | 录入成套空称；201，响应含 `reconciliation` 全量核对报告；矛盾 → 409 |
| GET | `/api/tare-records/{id}` | 单条空称记录 |
| PATCH | `/api/tare-records/{id}` | 更正件号/重量（字段按需提供）；矛盾 → 409 整次退回；响应含核对报告 |
| PUT | `/api/tare-records/{id}` | 同上（别名） |
| POST | `/api/tare-records/{id}/correct` | 同上（流程化别名） |
| DELETE | `/api/tare-records/{id}` | 删除记录并核对全部受影响签 |
| POST | `/api/labels` | 出签：`{box_no, items, gross_grams, note?}`；规则不满足 → 422/409 |
| POST | `/api/net-labels` | 出签别名 |
| GET | `/api/labels?box_no=&current_only=` | 签版本列表 |
| GET | `/api/labels/{id}` | 按 ID 查任一版本（含已顶替旧签） |
| GET | `/api/boxes/{box_no}/label` | 该箱当前唯一认的签；无有效签时返回 `pending_reweigh` |
| GET | `/api/relabel-list?history=&box_no=` | **换签清单**（每箱最新变化 + 待复秤） |
| POST | `/api/relabel/reconcile` | 立即幂等跑一遍全量核对 |
| POST | `/api/merges` | **登记并箱**：两原箱 + 新箱 + 净重允差；条件不满足整单退回 |
| GET | `/api/merges?box_no=&status=` | 并箱单列表（含当前复核结果） |
| GET | `/api/merges/{id}` | 查并箱单：用当前空称 + 并箱时筐托/毛重复核三箱净重 |
| POST | `/api/merges/{id}/recheck` | 立即幂等复核并箱单 |
| GET | `/api/stats` | 库内计数 |
| POST | `/api/admin/reset` | 清空并重建演示数据（需 `NETLABEL_ENABLE_ADMIN=1`） |
| POST | `/api/admin/wipe` | 清空回到空库（需同上开关） |

错误响应统一为：

```json
{ "code": "tare_conflict", "detail": "这次新录/更正的空称与其余记录矛盾……",
  "message": "……", "conflict": "筐托组合 [K-A1, T-B1] 已有不同的空称总重：……" }
```

常见 `code`：`tare_conflict`(409)、`tare_not_unique`(422)、`tare_not_positive`(422)、
`tare_exceeds_gross`(422)、`tare_record_not_found`(404)、`label_not_found`(404)、
`box_not_found`(404)、`empty_patch`(400)、`admin_disabled`(404)、
`box_exited`(409)、`box_already_merged`(409)、`merge_label_missing`(422)、
`merge_net_mismatch`(422)、`merge_not_found`(404)。
Pydantic 入参校验失败为 FastAPI 默认 422。

### 快速 curl 示例

```bash
# 1) 录入两条空称
curl -s localhost:8000/api/tare-records -H 'Content-Type: application/json' \
  -d '{"ref":"TC-01","items":["K1","T1"],"total_grams":1200}'
# 2) 出签（直接命中）
curl -s localhost:8000/api/labels -H 'Content-Type: application/json' \
  -d '{"box_no":"BX-001","items":["K1","T1"],"gross_grams":12500}'
# 3) 更正重量，响应里直接带受影响签的换签报告
curl -s -X PATCH localhost:8000/api/tare-records/1 -H 'Content-Type: application/json' \
  -d '{"total_grams":1180}'
# 4) 换签清单 / 某箱当前签
curl -s localhost:8000/api/relabel-list | python3 -m json.tool
curl -s localhost:8000/api/boxes/BX-001/label | python3 -m json.tool
# 5) 并箱：先让新箱出签，再登记两原箱并入（允差 10g），最后按单号查重复核
curl -s localhost:8000/api/labels -H 'Content-Type: application/json' \
  -d '{"box_no":"BX-3000","items":["K1","T1"],"gross_grams":20700}'
curl -s localhost:8000/api/merges -H 'Content-Type: application/json' \
  -d '{"source_box_nos":["BX-001","BX-002"],"new_box_no":"BX-3000","net_tolerance_grams":10}'
curl -s localhost:8000/api/merges/1 | python3 -m json.tool
```

---

## 3. 用 Docker Compose 启动（指定方式）

```bash
cd /workspace
docker compose up --build
# 首次构建后服务在 http://localhost:8000
#   /docs   Swagger UI（可直接在页面上 Try it out 走完整流程）
#   /redoc  ReDoc
#   /healthz 健康检查
```

`docker-compose.yml` 要点：

- 构建 `Dockerfile`（基于 `python:3.12-slim`，安装 `requirements.txt`）；
- 端口 `8000:8000`；
- SQLite 放在命名卷 `netlabel-data:/app/data`（`NETLABEL_DB=/app/data/netlabel.db`），
  容器重建数据不丢；
- `NETLABEL_SEED_DEMO=1`：首次启动且库为空时自动写入 5 条自洽演示空称
  （TC-A1…TC-K3）和 3 张现用签（BX-1001/1002/1003，覆盖直接命中、
  三式组合派生、两式相减求单件三种形态）；
- `NETLABEL_ENABLE_ADMIN=1`：开放 `/api/admin/reset`、`/api/admin/wipe`，
  方便在 `/docs` 和演示脚本里一键复现；**正式使用时请把该变量改为 `0`**；
- 内置 `healthcheck`（`/healthz`），`restart: unless-stopped`。

想从零开始评测自己的数据：启动后先 `curl -X POST localhost:8000/api/admin/wipe`
（或在 `/docs` 调用），再按业务顺序录入即可；`scripts/demo.sh` 会自动
`reset` 到演示数据并跑完整剧本。

### 本地直接运行（无 Docker 时）

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
NETLABEL_SEED_DEMO=1 NETLABEL_ENABLE_ADMIN=1 \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

环境变量：`NETLABEL_DB`（SQLite 路径，默认 `./data/netlabel.db`）、
`NETLABEL_SEED_DEMO`（`1/true` 开启种子）、`NETLABEL_ENABLE_ADMIN`（开启管理接口）、
`NETLABEL_PORT`（仅 `python -m app.main` 时使用）。

---

## 4. 自测与实测结果（本环境真实执行）

> 说明：当前开发沙箱内**没有安装 Docker/Podman 等容器运行时，也无 root 权限**
> （无 `docker` 二进制、无 `/var/run/docker.sock`、无 newuidmap/rootlesskit），
> 因此 Compose 栈未能在本沙箱内实际启动；`docker-compose.yml` 已通过 YAML 解析校验，
> Dockerfile 依赖与本地实测环境完全一致。应用本身用同版本依赖的 uvicorn 做了
> 真实 HTTP 实测，并用 pytest + TestClient 做了回归。

### 4.1 自动化测试：`pytest` —— **26 passed**

```bash
python -m pytest tests/ -q
# 26 passed in ~2.7s
```

- `tests/test_tare_solver.py`（10 项）：直接命中、三式循环派生半克值、
  演示交叉组合 `TC-A1+TC-A2−TC-A3=1300`、单件在配对方程中不可唯一、
  未知件号、无记录、同组异重矛盾、依赖行错误和矛盾、负派生值精确为 `-40`、
  十进制克数精确解析。
- `tests/test_api.py`（12 项）：健康检查与 `/docs`/OpenAPI；种子三签净重
  （11300/10700/8200）；出签三类拒绝与入参校验；矛盾新录 409 且库/签不变；
  更正 TC-A1 后 4 箱中 3 箱换签（11300→11320、10700→10720、11800→11820）、
  BX-1003 unchanged；换签清单汇总与旧签 `is_current=false`；
  改件号导致 BX-1002 待复秤、恢复后换出新签；矛盾 PATCH 回滚；
  reconcile 幂等；`not_positive` 闸门；admin 开关；wipe 与 PUT/`/correct`/`/net-labels`
  别名；统计与 history。
- `tests/test_merge.py`（4 项）：并箱成功保存三签号、两原箱退出且旧签留档、
  已退出箱号再出签 409、每个箱号只参与一次并箱；超差/无现用签/箱号重复
  均整单退回且签与并箱单不变；查单按当前空称复核——更正空称导致超差标
  `pending_review/net_mismatch`、删除空称导致算不出标 `not_unique`、恢复后回到
  `merged`，全程两原箱保持退出；列表过滤与待复核计数。

### 4.2 真实服务端到端剧本：`scripts/demo.py` —— **87 项断言全部通过，退出码 0**

用最终代码启动 uvicorn（`NETLABEL_SEED_DEMO=1 NETLABEL_ENABLE_ADMIN=1`）后执行
`BASE_URL=http://127.0.0.1:8000 bash scripts/demo.sh`（连续跑两遍均退出码 0），
关键实测输出：

```
===== 步骤 6：更正 TC-A1 总重 1200 -> 1180 =====
  ✅ 核对了 4 个箱子
  ✅ 3 张签净重变化并换签
  ✅ BX-1001 净重 11300 -> 11320（新签 LBL-000005）
  ✅ BX-1002 派生空重变 1280，净重 10700 -> 10720（LBL-000006）
  ✅ BX-2001 净重 11800 -> 11820（LBL-000007）
===== 步骤 9：TC-A3 件号 T-B2 -> T-B9，BX-1002 无法唯一计算 =====
  ✅ 恰好 1 箱待复秤：BX-1002 / not_unique
===== 步骤 10：恢复件号 =====
  ✅ BX-1002 重新换签，净重 10720（v3，经历待复秤后只认新签）
===== 步骤 12：TC-DUP 1180 更正为 500 与 TC-A1 矛盾 =====
  ✅ 矛盾更正返回 409；TC-DUP 保持 1180；BX-1001 现用签仍为 11320
===== 步骤 13：并箱 BX-1001(11300g) + BX-1003(8200g) -> 新箱 BX-3000(19500g) =====
  ✅ 并箱登记返回 201，状态 merged
  ✅ 保存了三个签号（LBL-000001 / LBL-000003 / LBL-000004）
  ✅ 净重差 0g 在允差 ±5g 内
  ✅ BX-1001 / BX-1003 已退出且旧签留档
  ✅ 已退出的原箱号再出签被拒（409 box_exited）
===== 步骤 14：用已参与并箱的 BX-3000 再并一次 =====
  ✅ 409 box_already_merged，冲突箱号 BX-3000
===== 步骤 15：净重差 -13800g 远超允差 =====
  ✅ 422 merge_net_mismatch；并箱单数量不变；三个箱的签照旧
===== 步骤 16：无现用签的箱号作原箱 =====
  ✅ 422 merge_label_missing；并箱单数量仍不变
===== 步骤 17：更正 TC-B3 300 -> 200 后查单 =====
  ✅ pending_review / net_mismatch；原箱合计 19400，差 100g
  ✅ BX-1003 复核净重 8100g；仍可回查原单三签号；两原箱保持退出
===== 步骤 18：删除 TC-B3 后查单 =====
  ✅ pending_review / not_unique；该箱 computed=false
===== 步骤 19：补回 T-B3=300 后查单 =====
  ✅ 复核恢复 merged，差异回到 0g；两原箱仍保持退出
🎉 全部端到端断言通过（87/87）
```

另手工验证：`GET /docs` 返回 200（Swagger UI 资源正常引用）、
`/openapi.json` 列出全部路由（含 `POST/GET /api/merges`、`GET /api/merges/{id}`、
`POST /api/merges/{id}/recheck`）；`POST /api/admin/wipe` 真实清空并返回全 0 统计。

---

## 5. 项目结构

```
/workspace
├── Dockerfile                 # python:3.12-slim + uvicorn，带 healthcheck
├── docker-compose.yml         # 一键启动 + 命名卷 + 演示种子/管理开关
├── .dockerignore / .gitignore
├── requirements.txt          # 运行依赖（实测同版本安装）
├── requirements-dev.txt       # pytest/httpx/PyYAML（自测用）
├── app/
│   ├── main.py                # FastAPI 应用、路由、统一错误处理、/docs 元信息、首页
│   ├── config.py              # 环境变量配置
│   ├── database.py            # SQLite 连接、Schema、初始化、清库
│   ├── schemas.py             # Pydantic 入参模型与 ApiError
│   ├── tare_solver.py         # Fraction + RREF 唯一性求解与推导证书
│   ├── services.py            # 事务、矛盾闸门、更正传播、换签/待复秤、并箱
│   └── seed.py                # 演示数据集与重置/清空
├── scripts/
│   ├── demo.py                # 纯标准库端到端演示/自测（87 断言）
│   └── demo.sh                # demo.py 的壳
└── tests/
    ├── conftest.py            # 每测试临时 SQLite + TestClient
    ├── test_tare_solver.py    # 求解器 10 项
    ├── test_api.py            # API 全流程 12 项
    └── test_merge.py          # 并箱 4 项
```

## 6. 数据模型（SQLite）

- `tare_records`：空称记录（`ref` 唯一编号、`total_grams` 精确字符串、备注、时间戳）；
- `tare_record_items`：记录 ↔ 筐托件号（联合主键，级联删除，`position` 保序）；
- `labels`：签的每个版本一行（显式 `id`/`label_no=LBL-xxxxxx`、`box_no`、`version`、
  件号 JSON、毛/空/净重精确字符串与数值列、`method=direct|derived`、
  `tare_certificate` JSON、`is_current`、`supersedes_id`）；
- `reweigh_marks`：每箱一条待复秤标记（原因、说明、上一张有效签）；
- `relabel_events`：出签/换签/待复秤流水（新旧签 ID、新旧净重/空重、触发来源、原因）；
- `merges`：并箱单（`merge_no=MRG-xxxxxx`、状态 `merged|pending_review`、两原箱 + 新箱、
  允差、三个签 ID/签号快照、三箱筐托/毛重/空重/净重快照、复核原因与说明、时间戳）；
- `box_exits`：已退出的原箱号（指向并箱单与留档签，`role=source_a|source_b`）；
- `merge_recheck_events`：并箱复核流水（状态/原因变化时追加，含三箱复核净重与差异）。

## 7. 余项与边界说明

1. **Docker 实跑留待有容器引擎的环境**：本沙箱无 Docker 且非 root，未能执行
   `docker compose up --build`；镜像定义与 Compose 已按标准编写并通过 YAML/编译/
   依赖解析校验，应用逻辑已在同依赖的 uvicorn 上完整实测。
2. **无鉴权/多租户/打印排版**：定位为内网工位 API；`/docs` 即演示界面，签数据含
   推导证书，可后续接标签打印机或 PDF。`admin/reset|wipe` 仅供演示/自测，
   生产部署请关闭 `NETLABEL_ENABLE_ADMIN`。
3. **矛盾与正性的口径**：录入闸门只做线性方程组相容性检查（题目要求“与其余记录
   矛盾则退回”），不强制每件单件空重为正——因为单件允许未知，且某些自洽记录组
   代数上会推出负单件；正性闸门放在**出签组合**上，负组合一律拒签/转待复秤。
4. **重量精度**：内部用 `Fraction` 精确运算，库中保存精确值字符串；API 数值输出
   对除不尽的派生克数四舍五入到 6 位小数（如 `151.5` 正常返回，`1/3` 类返回
   `0.333333`），精确值见 `*_exact` 与证书。
5. **并发**：SQLite + `BEGIN IMMEDIATE` 写事务 + `busy_timeout`，满足单工位/
   小规模并发；如未来多工位高并发可换 Postgres，业务层与 SQL 基本无关。
6. **并箱的口径**：并箱核对的“净重”始终取**登记时现用签上的精确净重**；查单复核则用
   并箱时保存的筐托/毛重 + **当前空称**重算。复核只改并箱单状态与流水，**不会**替
   原箱或新箱换签，也不会撤销原箱退出——待复核单仍可按 `merge_no` 回查三签快照。
   超差阈值含等号：`|差| ≤ 允差` 即通过。并箱单目前不支持撤销/更正（可新增接口）。
7. 改动目前在工作区 `main` 分支未提交（按约定未主动 commit）；需要的话可按
   提交规范另行提交。
