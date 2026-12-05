"""条款抽取领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

抽取条款时同步生成一条风险评估：新版同时写 ``置信度值``（文本）与
``置信度分值``（数值），并为它生成分值可用性回执，保证下游复核立即可用。
"""
from __future__ import annotations

from typing import Any

from app.services import confidence, confidence_receipt
from app.services.base import BaseModuleService
from app.store import store


class ClauseService(BaseModuleService):
    MODULE = "clause"
    ENTITY = "条款"
    OPERATION_TERM = "条款确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["条款编号", "条款内容", "条款分类", "关联合同", "负责人", "附注"]
    REQUIRED_FIELDS = ["条款编号", "条款内容", "条款分类"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"条款确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def related_modules(self) -> list[str]:
        return ["risk_result", confidence_receipt.MODULE]

    def after_create(self, entry: dict[str, Any]) -> None:
        from app.model import classify

        text = entry.get("条款内容", "")
        if not text:
            return
        result = classify(text)
        score = float(result["confidence"])
        rr = store.rows("risk_result")
        rid = max((int(r.get("id", 0)) for r in rr), default=0) + 1
        assessment = {
            "id": rid,
            "评估编号": f"RS-{rid}",
            "条款编号": entry.get("条款编号", ""),
            "风险等级": result["category"],
            # 原文按老格式保存，数值另存，两种读取口径同时存在且不会互相改写。
            confidence.CONFIDENCE_TEXT_FIELD: str(score),
            confidence.CONFIDENCE_SCORE_FIELD: score,
            "负责人": entry.get("负责人", ""),
            "附注": "",
            "status": "草稿",
            "pending": True,
            "abnormal": score < 0.5,
        }
        rr.append(assessment)
        receipt_rows = store.rows(confidence_receipt.MODULE)
        receipt_rows.append(confidence_receipt.build_receipt(
            assessment["评估编号"], assessment,
            receipt_id=confidence_receipt.next_receipt_id(receipt_rows),
        ))
