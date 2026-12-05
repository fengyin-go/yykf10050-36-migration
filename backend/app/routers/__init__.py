"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

固定路径（健康检查、概览、迁移、回执）必须先于 /api/{module} 注册，
否则动态路径会抢先匹配。
"""
from __future__ import annotations

from app.routers import confidence, resource

ROUTERS = [confidence, resource]
