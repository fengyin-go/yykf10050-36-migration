"""分值可用性回执：按评估编号记录一条回执，复核接口据此判断能否按阈值办理。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.confidence import confidence_state, is_unknown_text

MODULE = "confidence_receipt"
RECEIPT_KEY = "评估编号"

# 回执状态：
#   available    分值可计算，允许按阈值办理
#   unknown      显式未知分值：保留原文，不自动按零分办理
#   unparsed     原始文本无法解析：保留原文，不自动按零分办理
RECEIPT_AVAILABLE = "分值可用"
RECEIPT_UNKNOWN = "未知分值"
RECEIPT_UNPARSED = "原文不可解析"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_receipt(assessment_id: str, assessment: dict[str, Any] | None,
                  receipt_id: int | None = None) -> dict[str, Any]:
    """根据一条评估的当前表达生成回执，返回可直接写入的记录。"""
    state = confidence_state(assessment or {})
    if state["available"]:
        status = RECEIPT_AVAILABLE
        reason = None
    elif state["unknown"] or is_unknown_text(state["text"]):
        status = RECEIPT_UNKNOWN
        reason = "显式未知分值，保留原文，不能按阈值自动办理。"
    else:
        status = RECEIPT_UNPARSED
        reason = "原始文字无法解析为分值，保留原文，不能按阈值自动办理。"

    receipt = {
        "id": receipt_id,
        "评估编号": assessment_id,
        "分值可用": bool(state["available"]),
        "回执状态": status,
        "置信度分值": float(state["score"]) if state["available"] else None,
        "原始置信度文本": state["text"],
        "原因": reason,
        "更新时间": _now(),
    }
    return receipt


def upsert_receipt(assessment_id: str, assessment: dict[str, Any] | None,
                   *, existing: dict[str, Any] | None = None,
                   receipt_id: int | None = None) -> dict[str, Any]:
    """生成并复用既有回执的 id，避免同一评估出现两条回执。"""
    if existing is not None:
        receipt_id = existing.get("id", receipt_id)
    return build_receipt(assessment_id, assessment, receipt_id=receipt_id)


def next_receipt_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def receipt_for(assessment_id: str) -> dict[str, Any] | None:
    from app.store import store
    return store.find_by(MODULE, RECEIPT_KEY, assessment_id)


def usable_for_threshold(assessment_id: str) -> tuple[bool, dict[str, Any]]:
    """复核接口的判定入口：返回 (能否按阈值办理, 回执)。

    没有回执时按“不可用”处理（宁可人工核对，也不误走自动办理）。
    """
    from app.store import store

    receipt = receipt_for(assessment_id)
    if receipt is not None:
        return bool(receipt.get("分值可用")), receipt
    # 回填尚未走到这条评估：按评估本身的表达现场判定，但不落库。
    assessment = store.find_by("risk_result", "评估编号", assessment_id)
    fallback = build_receipt(assessment_id, assessment)
    return bool(fallback["分值可用"]), fallback


def list_receipts() -> list[dict[str, Any]]:
    from app.store import store
    return list(store.rows(MODULE))
