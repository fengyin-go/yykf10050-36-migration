"""风险评估领域服务：字段、状态和动作来自业务配置。

新版表达在原有 ``置信度值``（文本，永远保留）之外增加：

- ``置信度分值``：可计算分值（float），解析成功才有；
- ``置信度来源``：显式未知/原文不可解析时的标记；
- ``分值可用性回执``：按 ``评估编号`` 关联的只读回执，复核接口据此判定
  能否按阈值办理；新登记评估时同步生成，回填时按编号 upsert。

老评估的读取不受影响：列表/导出仍以 ``置信度值`` 为主，缺分值时按原文本回退。
"""
from __future__ import annotations

from typing import Any

from app.services import confidence, confidence_receipt
from app.services.base import BaseModuleService
from app.store import store


class RiskResultService(BaseModuleService):
    MODULE = "risk_result"
    ENTITY = "风险评估"
    OPERATION_TERM = "评估确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["评估编号", "条款编号", "风险等级", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["评估编号", "条款编号", "风险等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"评估确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    EXTRA_FIELDS = ["置信度分值", "置信度来源"]

    def related_modules(self) -> list[str]:
        return [confidence_receipt.MODULE]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记时统一置信度表达：数值优先，文本永远保留。"""
        payload = dict(values)
        raw_score = payload.get(confidence.CONFIDENCE_SCORE_FIELD)
        if raw_score is not None:
            score = confidence.parse_confidence_text(raw_score)
            if score is None:
                return None, [confidence.CONFIDENCE_SCORE_FIELD]
            payload[confidence.CONFIDENCE_SCORE_FIELD] = score
            payload.pop(confidence.CONFIDENCE_SOURCE_FIELD, None)
        else:
            text = payload.get(confidence.CONFIDENCE_TEXT_FIELD)
            score = confidence.parse_confidence_text(text)
            if score is not None:
                payload[confidence.CONFIDENCE_SCORE_FIELD] = score
                payload.pop(confidence.CONFIDENCE_SOURCE_FIELD, None)
            elif confidence.is_unknown_text(text):
                payload.pop(confidence.CONFIDENCE_SCORE_FIELD, None)
                payload[confidence.CONFIDENCE_SOURCE_FIELD] = confidence.CONFIDENCE_UNKNOWN
            elif isinstance(text, str) and text.strip():
                payload.pop(confidence.CONFIDENCE_SCORE_FIELD, None)
                payload[confidence.CONFIDENCE_SOURCE_FIELD] = "原文不可解析"
        return super()._create_entry(payload)

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._decorate(dict(entry)) if entry else entry

    def list_entries(self, **kwargs) -> tuple[list[dict[str, Any]], int]:
        rows, total = super().list_entries(**kwargs)
        return [self._decorate(dict(row)) for row in rows], total

    def _decorate(self, entry: dict[str, Any]) -> dict[str, Any]:
        """把统一视图和回执附加到读取结果，不写入存储。"""
        state = confidence.confidence_state(entry)
        entry["置信度可用"] = state["available"]
        entry["置信度未知"] = state["unknown"]
        entry["置信度分值"] = state["score"]
        entry["分值不可用原因"] = confidence.describe_unavailable(state)
        entry["分值可用性回执"] = confidence_receipt.receipt_for(
            str(entry.get("评估编号", "")))
        return entry

    def after_create(self, entry: dict[str, Any]) -> None:
        """新评估写出数值时同步生成回执；老文本登记也能立刻判定可用性。"""
        receipt = confidence_receipt.build_receipt(
            str(entry.get("评估编号", "")), entry,
            receipt_id=confidence_receipt.next_receipt_id(
                list(store.rows(confidence_receipt.MODULE))),
        )
        store.rows(confidence_receipt.MODULE).append(receipt)

    def submit_assessment(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """新版模型提交评估：数值置信度 + 原始文本 + 回执，一次提交写入。

        ``values`` 支持 ``置信度分值``（数值）和 ``置信度值``（文本）；两者都给时
        以数值为准，文本仍按原文保存供回查。
        """
        payload = dict(values)
        score = payload.get(confidence.CONFIDENCE_SCORE_FIELD)
        parsed = confidence.parse_confidence_text(score)
        if parsed is None:
            return None, ["置信度分值（必须是可计算数值）"]
        payload[confidence.CONFIDENCE_SCORE_FIELD] = parsed
        if not str(payload.get(confidence.CONFIDENCE_TEXT_FIELD) or "").strip():
            payload[confidence.CONFIDENCE_TEXT_FIELD] = str(parsed)
        payload.pop(confidence.CONFIDENCE_SOURCE_FIELD, None)
        return self.create_entry(payload)

    def mark_unknown(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记一条“未知分值”评估：保留原文，不写入任何分数字段。"""
        payload = dict(values)
        payload.pop(confidence.CONFIDENCE_SCORE_FIELD, None)
        payload[confidence.CONFIDENCE_TEXT_FIELD] = (
            payload.get(confidence.CONFIDENCE_TEXT_FIELD) or confidence.CONFIDENCE_UNKNOWN)
        payload[confidence.CONFIDENCE_SOURCE_FIELD] = confidence.CONFIDENCE_UNKNOWN
        return self.create_entry(payload)
