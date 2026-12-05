"""合同审查台 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health

启动顺序（部署流程的一部分）：
1. 建表/播种示例数据（store 初始化）；
2. ``ensure_bootstrapped``：先给每条评估补“分值可用性回执”，让回填期间与
   回填之前的复核确认都有回执可读（``CONFIDENCE_BOOTSTRAP=0`` 可关闭）；
3. ``run_backfill``：把老文本置信度写成新版分数字段（幂等、可中断后重跑；
   ``CONFIDENCE_BACKFILL_ON_STARTUP=0`` 可改为手工调接口分批迁移）。

也可以直接跑迁移脚本：``python -m app.migrate_confidence``。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ROUTERS
from app.services import confidence_migration
from app.store import store


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.bootstrap_receipts_on_startup:
        confidence_migration.ensure_bootstrapped()
    if settings.backfill_on_startup:
        confidence_migration.run_backfill(batch_size=settings.backfill_batch_size)
    yield


app = FastAPI(title="合同审查台", version="1.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪、迁移状态可查。"""
    return {
        "ok": True,
        "app": settings.app_name,
        "modules": len(store.module_names()),
        "confidence_migration": confidence_migration.migration_status()["状态"],
    }


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
