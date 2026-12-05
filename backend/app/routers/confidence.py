"""迁移与回执接口：部署流程用同一套资源路由之外的固定路径。

- ``GET  /api/migrations/confidence``            迁移状态（进度、批次、错误）
- ``POST /api/migrations/confidence/backfill``   分批回填（支持 ``max_items`` 中断演练）
- ``GET  /api/migrations/confidence/origin/{编号}`` 原文本/原分值/签字依据回查
- ``GET  /api/confidence_receipts``              回执列表（按评估编号关联）
- ``GET  /api/confidence_receipts/{编号}``       单条回执（``分值可用`` 供复核/阈值判断）
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import ActionResult
from app.services import confidence_migration, confidence_receipt
from app.services.confidence import confidence_state

router = APIRouter(prefix="/api", tags=["置信度迁移"])

# 固定路径要排在 /api/{module} 之前注册，见 app.main。
MIGRATION_PATHS = True


@router.get("/migrations/confidence")
def migration_state() -> dict[str, Any]:
    return confidence_migration.migration_status()


@router.post("/migrations/confidence/backfill", response_model=ActionResult)
def run_backfill(
    max_items: int | None = Query(default=None, ge=1),
    batch_size: int | None = Query(default=None, ge=1),
) -> ActionResult:
    status = confidence_migration.run_backfill(
        batch_size=batch_size, fail_after=max_items)
    # 中断是可控的分批结果；只有真正的“已失败”才回 ok=false。
    ok = status.get("状态") != "已失败"
    return ActionResult(ok=ok, message=f"置信度回填：{status.get('状态')}", entry=status)


@router.get("/migrations/confidence/origin/{assessment_id}")
def migration_origin(assessment_id: str) -> dict[str, Any]:
    origin = confidence_migration.origin_of(assessment_id)
    if origin is None:
        raise HTTPException(status_code=404, detail=f"评估 {assessment_id} 没有迁移原值记录")
    return origin


@router.get("/confidence_receipts")
def list_receipts() -> dict[str, Any]:
    rows = confidence_receipt.list_receipts()
    return {"items": rows, "total": len(rows)}


@router.get("/confidence_receipts/{assessment_id}")
def get_receipt(assessment_id: str) -> dict[str, Any]:
    receipt = confidence_receipt.receipt_for(assessment_id)
    if receipt is None:
        usable, fallback = confidence_receipt.usable_for_threshold(assessment_id)
        # 返回现场判定（不落库），让回填进行中的复核也有回执可读。
        receipt = dict(fallback)
        receipt["回执已落库"] = False
    else:
        receipt = dict(receipt)
        receipt["回执已落库"] = True
    assessment = _assessment(assessment_id)
    receipt["置信度可用"] = bool(receipt.get("分值可用"))
    if assessment is not None:
        receipt["风险评估"] = assessment
    return receipt


def _assessment(assessment_id: str) -> dict[str, Any] | None:
    from app.store import store

    row = store.find_by("risk_result", "评估编号", assessment_id)
    if row is None:
        return None
    state = confidence_state(row)
    return {
        "评估编号": row.get("评估编号"),
        "置信度值": row.get("置信度值"),
        "置信度分值": state["score"],
        "置信度可用": state["available"],
        "置信度未知": state["unknown"],
        "分值不可用原因": None if state["available"] else state.get("text"),
    }
