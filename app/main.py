"""分装台净重标签 API —— FastAPI 入口。

启动（本地）：
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
启动（Compose）：
    docker compose up --build
文档：
    Swagger UI  http://localhost:8000/docs
    ReDoc       http://localhost:8000/redoc
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from . import config, database, seed, services
from .schemas import (
    ApiError,
    BoxMergeCreate,
    LabelIssue,
    TareRecordCreate,
    TareRecordUpdate,
)

TAGS_TARE = "1. 空称记录（SQLite）"
TAGS_LABEL = "2. 净重签（出签 / 现用签）"
TAGS_RELABEL = "3. 换签清单与受影响签核对"
TAGS_MERGE = "4. 并箱（两原箱并入新箱）"
TAGS_ADMIN = "5. 演示与运维"
TAGS_SYS = "0. 系统"


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    if config.SEED_DEMO:
        conn = database.connect()
        try:
            count = conn.execute("SELECT COUNT(*) AS c FROM tare_records").fetchone()["c"]
            if count == 0:
                seed.load_demo_data(conn)
        finally:
            conn.close()
    yield


app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    description=(
        "分装台只留有成套空称记录时的净重标签服务。\n\n"
        "**核心规则**\n"
        "- 空称记录 = 一组筐托件号 + 成套总克数，构成线性方程；\n"
        "- 出签时按箱号、所用筐托件号组合、毛重计算：组合空重必须"
        "**能由全部空称记录唯一算出、为正、且不超过毛重**才出签；单件空重可以未知；\n"
        "- 新录/更正的空称若与其余记录矛盾，返回 `409 tare_conflict` 并整体退回，"
        "原记录与签不变；\n"
        "- 空称更正后自动核对所有曾出签的箱子：净重变化的箱换新签（同箱只认最新签），"
        "算不出有效净重的标 `pending_reweigh`（待复秤）；\n"
        "- `GET /api/relabel-list` 即换签清单。\n\n"
        "带 `NETLABEL_SEED_DEMO=1` 启动时已内置一套演示数据，可直接在 /docs 试调，"
        "或运行 `python3 scripts/demo.py` 看完整场景。"
    ),
    lifespan=lifespan,
    openapi_tags=[
        {"name": TAGS_SYS, "description": "健康检查与首页"},
        {"name": TAGS_TARE, "description": "成套空称记录的录入、更正、删除与查询"},
        {"name": TAGS_LABEL, "description": "按箱号 + 筐托组合 + 毛重出净重签"},
        {"name": TAGS_RELABEL, "description": "更正触发的全量受影响签核对与换签清单"},
        {"name": TAGS_MERGE, "description": "两个原箱并入新箱：登记并箱、复核与查单"},
        {"name": TAGS_ADMIN, "description": "演示数据重置、统计"},
    ],
)

router = APIRouter()


@app.exception_handler(ApiError)
async def api_error_handler(request, exc: ApiError) -> JSONResponse:
    body: dict[str, Any] = {
        "code": exc.code,
        "detail": exc.message,
        "message": exc.message,
    }
    body.update(exc.extra)
    return JSONResponse(status_code=exc.status_code, content=body)


# --------------------------------------------------------------------------- #
# 系统
# --------------------------------------------------------------------------- #

@app.get("/healthz", tags=[TAGS_SYS], summary="健康检查（Compose 健康探针）")
def healthz() -> dict[str, Any]:
    conn = database.connect()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {
        "status": "ok",
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "db": str(database.db_path()),
        "seed_demo": config.SEED_DEMO,
        "admin_enabled": config.ENABLE_ADMIN,
    }


@app.get("/", tags=[TAGS_SYS], include_in_schema=False)
def index() -> HTMLResponse:
    return HTMLResponse(
        """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>分装台净重标签 API</title>
<style>body{font-family:system-ui,'PingFang SC','Microsoft YaHei',sans-serif;max-width:860px;
margin:48px auto;padding:0 24px;color:#1f2937;line-height:1.7}
h1{font-size:28px;margin-bottom:8px}.card{border:1px solid #e5e7eb;border-radius:12px;
padding:20px 24px;margin:18px 0;box-shadow:0 1px 2px rgba(0,0,0,.04)}
a.btn{display:inline-block;background:#2563eb;color:#fff!important;padding:10px 18px;
border-radius:8px;text-decoration:none;margin-right:12px;font-weight:600}
a.ghost{background:#f3f4f6;color:#111827!important}
code{background:#f3f4f6;padding:2px 6px;border-radius:4px}</style></head>
<body>
<h1>分装台净重标签 API</h1>
<p>FastAPI + SQLite：成套空称记录 → 组合空重唯一求解 → 净重标签；更正自动查全受影响签并换签。</p>
<div class="card">
<a class="btn" href="/docs">打开 Swagger /docs 演示</a>
<a class="btn ghost" href="/redoc">ReDoc 文档</a>
<a class="btn ghost" href="/healthz">/healthz</a>
</div>
<div class="card"><b>快速体验（容器已带演示数据）</b>
<ol>
<li><code>GET /api/tare-records</code> 看 5 条成套空称（TC-A1…TC-K3）；</li>
<li><code>POST /api/labels</code> 试出签，例如箱号 <code>BX-2001</code>、
件号 <code>["K-A1","T-B1"]</code>、毛重 <code>13000</code>；</li>
<li><code>PATCH /api/tare-records/1</code> 把 TC-A1 重量改成 <code>1180</code>，
响应里的 <code>reconciliation</code> 会列出全部受影响换签；</li>
<li><code>GET /api/relabel-list</code> 查换签清单；
<code>GET /api/boxes/BX-1002/label</code> 看同箱只认新签 / 待复秤状态。</li>
</ol>
<p>完整可重复脚本：<code>python3 scripts/demo.py</code>（或 <code>bash scripts/demo.sh</code>）。</p>
</div>
</body></html>"""
    )


# --------------------------------------------------------------------------- #
# 空称记录
# --------------------------------------------------------------------------- #

@router.get(
    "/tare-records",
    tags=[TAGS_TARE],
    summary="查询全部空称记录（含筐托件号与总克数）",
)
def list_tare_records(db: sqlite3.Connection = Depends(database.get_db)) -> list[dict[str, Any]]:
    return services.list_records(db)


@router.post(
    "/tare-records",
    status_code=201,
    tags=[TAGS_TARE],
    summary="录入一条成套空称（筐托件号 + 总克数）",
    response_description="新建记录；reconciliation 为本次录入后对全部现用签的核对结果",
)
def create_tare_record(
    payload: TareRecordCreate, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    record, report = services.create_record(db, payload)
    return {**record, "reconciliation": report}


@router.get(
    "/tare-records/{record_id}",
    tags=[TAGS_TARE],
    summary="查询单条空称记录",
)
def get_tare_record(
    record_id: int, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    record = services.get_record(db, record_id)
    if record is None:
        raise ApiError(404, "tare_record_not_found", f"空称记录 #{record_id} 不存在")
    return record


@router.patch(
    "/tare-records/{record_id}",
    tags=[TAGS_TARE],
    summary="更正空称（可改件号或重量；矛盾则整次退回）",
)
@router.put(
    "/tare-records/{record_id}",
    tags=[TAGS_TARE],
    summary="更正空称（PUT 别名，语义同 PATCH，字段按需提供）",
    include_in_schema=False,
)
@router.post(
    "/tare-records/{record_id}/correct",
    tags=[TAGS_TARE],
    summary="更正空称（/correct 别名，便于流程化调用）",
    include_in_schema=False,
)
def update_tare_record(
    record_id: int,
    patch: TareRecordUpdate,
    db: sqlite3.Connection = Depends(database.get_db),
) -> dict[str, Any]:
    record, report = services.update_record(db, record_id, patch)
    return {**record, "reconciliation": report}


@router.delete(
    "/tare-records/{record_id}",
    tags=[TAGS_TARE],
    summary="删除空称记录（随后同样核对全部受影响签）",
)
def delete_tare_record(
    record_id: int, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    deleted, report = services.delete_record(db, record_id)
    return {**deleted, "reconciliation": report}


# --------------------------------------------------------------------------- #
# 净重签
# --------------------------------------------------------------------------- #

@router.post(
    "/labels",
    status_code=201,
    tags=[TAGS_LABEL],
    summary="按箱号、所用筐托组合、毛重出净重标签",
    response_description="新签（同箱已有现用签时自动成为新版本并顶替旧签）",
)
@router.post(
    "/net-labels",
    status_code=201,
    tags=[TAGS_LABEL],
    summary="出净重签（/net-labels 别名）",
    include_in_schema=False,
)
def issue_label(
    payload: LabelIssue, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    return services.issue_label(db, payload)


@router.get(
    "/labels",
    tags=[TAGS_LABEL],
    summary="查询签版本列表（可按箱号过滤、只看现用签）",
)
def list_labels(
    box_no: str | None = None,
    current_only: bool = False,
    db: sqlite3.Connection = Depends(database.get_db),
) -> list[dict[str, Any]]:
    return services.list_labels(db, box_no=box_no, current_only=current_only)


@router.get(
    "/labels/{label_id}",
    tags=[TAGS_LABEL],
    summary="按签 ID 查询任一版本（含已被换签顶替的旧签）",
)
def get_label(
    label_id: int, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    label = services.get_label(db, label_id)
    if label is None:
        raise ApiError(404, "label_not_found", f"标签 #{label_id} 不存在")
    return label


@router.get(
    "/boxes/{box_no}/label",
    tags=[TAGS_LABEL],
    summary="查询某箱当前只认的新签；若算不出有效净重则返回待复秤状态",
)
def current_box_label(
    box_no: str, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    result = services.current_box_label(db, box_no)
    if result is None:
        raise ApiError(404, "box_not_found", f"箱号 {box_no} 没有任何签或复秤记录")
    return result


# --------------------------------------------------------------------------- #
# 换签清单
# --------------------------------------------------------------------------- #

@router.get(
    "/relabel-list",
    tags=[TAGS_RELABEL],
    summary="换签清单：每箱最新变化（净重变了的箱与新值；算不出的标待复秤）",
)
def get_relabel_list(
    history: bool = False,
    box_no: str | None = None,
    db: sqlite3.Connection = Depends(database.get_db),
) -> dict[str, Any]:
    return services.relabel_list(db, history=history, box_no=box_no)


@router.post(
    "/relabel/reconcile",
    tags=[TAGS_RELABEL],
    summary="立即对全部现用签跑一遍核对（幂等；有变化才产生新签/事件）",
)
def reconcile_now(db: sqlite3.Connection = Depends(database.get_db)) -> dict[str, Any]:
    return services.run_reconcile(db, trigger="reconcile")


# --------------------------------------------------------------------------- #
# 并箱
# --------------------------------------------------------------------------- #

@router.post(
    "/merges",
    status_code=201,
    tags=[TAGS_MERGE],
    summary="登记并箱（两原箱 + 新箱 + 净重允差；不满足条件整单退回）",
    response_description=(
        "并箱单：保存三个签号快照，两原箱退出且旧签留档，新箱保留现用签；"
        "全部条件满足才返回 201"
    ),
)
def create_merge(
    payload: BoxMergeCreate, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    return services.merge_boxes(db, payload)


@router.get(
    "/merges",
    tags=[TAGS_MERGE],
    summary="并箱单列表（可按箱号/状态过滤，附带当前复核结果）",
)
def list_merges(
    box_no: str | None = None,
    status: str | None = None,
    db: sqlite3.Connection = Depends(database.get_db),
) -> dict[str, Any]:
    return services.list_merges(db, box_no=box_no, status=status)


@router.get(
    "/merges/{merge_id}",
    tags=[TAGS_MERGE],
    summary="查并箱单：用当前空称 + 并箱时的筐托/毛重复核三箱净重",
    response_description=(
        "返回并箱时的登记快照（三签号、净重、筐托、毛重）和本次复核结果；"
        "算不出有效净重或超差会标 pending_review，仍可回查原单"
    ),
)
def get_merge(
    merge_id: int, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    result = services.get_merge(db, merge_id)
    if result is None:
        raise ApiError(404, "merge_not_found", f"并箱单 #{merge_id} 不存在")
    return result


@router.post(
    "/merges/{merge_id}/recheck",
    tags=[TAGS_MERGE],
    summary="立即复核并箱单（幂等；状态/原因变化才写复核流水）",
)
def recheck_merge(
    merge_id: int, db: sqlite3.Connection = Depends(database.get_db)
) -> dict[str, Any]:
    result = services.get_merge(db, merge_id)
    if result is None:
        raise ApiError(404, "merge_not_found", f"并箱单 #{merge_id} 不存在")
    return result


# --------------------------------------------------------------------------- #
# 演示运维
# --------------------------------------------------------------------------- #

@router.get(
    "/stats",
    tags=[TAGS_ADMIN],
    summary="库内计数统计",
)
def get_stats(db: sqlite3.Connection = Depends(database.get_db)) -> dict[str, Any]:
    return services.stats(db)


@router.post(
    "/admin/reset",
    tags=[TAGS_ADMIN],
    summary="清空并重建演示数据（仅当 NETLABEL_ENABLE_ADMIN=1 时可用）",
)
def admin_reset(db: sqlite3.Connection = Depends(database.get_db)) -> dict[str, Any]:
    if not config.ENABLE_ADMIN:
        raise ApiError(
            404,
            "admin_disabled",
            "管理接口未启用：设置环境变量 NETLABEL_ENABLE_ADMIN=1 后重启服务。",
        )
    return seed.reset_and_seed(db)


@router.post(
    "/admin/wipe",
    tags=[TAGS_ADMIN],
    summary="清空全部数据回到空库（便于自测/评测从干净状态开始）",
)
def admin_wipe(db: sqlite3.Connection = Depends(database.get_db)) -> dict[str, Any]:
    if not config.ENABLE_ADMIN:
        raise ApiError(
            404,
            "admin_disabled",
            "管理接口未启用：设置环境变量 NETLABEL_ENABLE_ADMIN=1 后重启服务。",
        )
    return seed.wipe_all(db)


app.include_router(router, prefix="/api")


# 让 `python -m app.main` 也能直接启动。
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(__import__("os").getenv("NETLABEL_PORT", "8000")),
        reload=False,
    )
