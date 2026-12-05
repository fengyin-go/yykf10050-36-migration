"""运行配置：端口、跨域、运行环境、置信度迁移的部署开关。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().casefold() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str = "合同审查台"
    env: str = field(default_factory=lambda: os.environ.get("APP_ENV", "local"))
    port: int = 8000
    allowed_origins: list[str] = field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    )
    page_size_default: int = 20
    page_size_max: int = 200
    # 启动时先补回执：默认开启，保证新版构建一启动就能读回执、继续旧复核。
    bootstrap_receipts_on_startup: bool = field(
        default_factory=lambda: _bool_env("CONFIDENCE_BOOTSTRAP", True))
    # 启动时自动回填分值：默认开启；分批迁移/演练时可以关掉，先走
    # /api/migrations/confidence/backfill 手工控制节奏。
    backfill_on_startup: bool = field(
        default_factory=lambda: _bool_env("CONFIDENCE_BACKFILL_ON_STARTUP", True))
    backfill_batch_size: int = field(
        default_factory=lambda: int(os.environ.get("CONFIDENCE_BACKFILL_BATCH", "25")))


settings = Settings()
