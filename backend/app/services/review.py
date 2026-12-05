"""人工复核领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

新版构建继续支持已经开始的人工复核：

- ``原评估结果`` 继续按旧文本原样显示（不改写、不折算成 0 分）；
- 复核通过 ``原评估编号`` 关联“分值可用性回执”，确认前判断能否按阈值办理；
  回执说“分值不可用”（未知/无法解析）时提示并保持原文，不走自动办理；
- 回执由回填迁移写入，回填进行中也能确认：回执未到时按评估本身现场判定；
- 老复核记录没有 ``原评估编号`` 时，先按编号精确匹配，再按唯一置信度原文
  回退关联；仍然无法确定时按“分值不可用”处理，绝不自动按 0 分办理。

复核记录的兼容字段（旧客户端仍读 ``原评估结果``）：

``原评估编号``      关联的依据，用于查找回执和回查原值；
``原置信度文本``    复核员当时看到的原文；
``原分值``/``原分值可用``  当时的可计算分值与可用性（拿去签字/回查）；
``复核依据``        当时判定所依据的回执内容快照。
"""
from __future__ import annotations

from typing import Any

from app.services import confidence, confidence_receipt
from app.services.base import BaseModuleService
from app.store import store

RISK_MODULE = "risk_result"
ASSESSMENT_KEY = "评估编号"


def _text_of(value: Any) -> str:
    return "" if value is None else str(value).strip()


def resolve_assessment_id(values: dict[str, Any]) -> str:
    """确定复核记录指向的评估编号。

    优先级：显式 ``原评估编号`` → ``原评估结果`` 恰为评估编号 → ``原评估结果``
    与某条评估的置信度原文一致。置信度原文可能重复（多个 ``"0"``），这时只按
    回执与原文都能对上时才认定：候选中必须恰有一条可用性判定与已存快照一致；
    仍然无法唯一确定时返回空串（按不可用处理，绝不自动按 0 分办理）。
    """
    explicit = _text_of(values.get("原评估编号"))
    if explicit:
        return explicit
    result = _text_of(values.get("原评估结果"))
    if not result:
        return ""
    if store.find_by(RISK_MODULE, ASSESSMENT_KEY, result) is not None:
        return result
    matches = [
        row for row in store.rows(RISK_MODULE)
        if _text_of(row.get(confidence.CONFIDENCE_TEXT_FIELD)) == result
    ]
    if len(matches) == 1:
        return _text_of(matches[0].get(ASSESSMENT_KEY))
    if not matches:
        return ""
    # 原文重复：用已存快照（分值可用性/原分值）挑出唯一候选；挑不出就不关联。
    if "原分值可用" in values:
        narrowed = []
        for row in matches:
            usable, receipt = _snapshot(_text_of(row.get(ASSESSMENT_KEY)))
            if usable == bool(values.get("原分值可用")):
                narrowed.append(row)
        matches = narrowed
    if "原分值" in values and values.get("原分值") is not None:
        narrowed = [row for row in matches
                    if confidence.confidence_state(row)["score"] == values.get("原分值")]
        matches = narrowed
    if len(matches) == 1:
        return _text_of(matches[0].get(ASSESSMENT_KEY))
    return ""


def _snapshot(assessment_id: str) -> tuple[bool, dict[str, Any]]:
    if not assessment_id:
        return False, {
            "评估编号": "",
            "分值可用": False,
            "回执状态": "未关联评估编号",
            "原因": "复核记录没有可确定的评估编号，无法使用阈值办理。",
            "原始置信度文本": None,
        }
    return confidence_receipt.usable_for_threshold(assessment_id)


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "人工复核"
    OPERATION_TERM = "复核确认"
    ACTION_HOLD = None
    # 原评估编号排在最前，复核员登记时可以直接填写；老记录没有此列也不影响读取。
    LIST_FIELDS = ["复核编号", "原评估编号", "原评估结果", "复核意见", "最终结论", "负责人", "附注"]
    REQUIRED_FIELDS = ["复核编号", "原评估结果", "复核意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"复核确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    EXTRA_FIELDS: list[str] = []

    def related_modules(self) -> list[str]:
        return [confidence_receipt.MODULE, RISK_MODULE]

    def _prepare(self, values: dict[str, Any]) -> dict[str, Any]:
        """登记时记录复核员当时看到的原文与可用性快照。"""
        payload = dict(values)
        assessment_id = resolve_assessment_id(payload)
        payload["原评估编号"] = assessment_id
        if assessment_id:
            usable, receipt = _snapshot(assessment_id)
            fallback_text = next(
                (row.get(confidence.CONFIDENCE_TEXT_FIELD)
                 for row in store.rows(RISK_MODULE)
                 if row.get(ASSESSMENT_KEY) == assessment_id), None)
            payload.setdefault("原置信度文本",
                               receipt.get("原始置信度文本") or fallback_text)
            payload.setdefault("原分值", receipt.get("置信度分值"))
            payload.setdefault("原分值可用", usable)
            payload.setdefault("复核依据", {
                "回执状态": receipt.get("回执状态"),
                "原因": receipt.get("原因"),
                "评估编号": assessment_id,
            })
        return payload

    def _snapshot_extras(self, payload: dict[str, Any]) -> dict[str, Any]:
        """从已解析的 payload 生成要落库的快照键（不含 ``原评估结果``）。"""
        extra = {
            key: payload.get(key)
            for key in ("原置信度文本", "原分值", "原分值可用", "复核依据")
            if payload.get(key) is not None
        }
        if payload.get("原评估编号"):
            extra["原评估编号"] = payload["原评估编号"]
        return extra

    def persisted_extras(self, values: dict[str, Any]) -> dict[str, Any]:
        """登记时落库复核快照（旧客户端不读这些键）。"""
        return self._snapshot_extras(self._prepare(values))

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._decorate(dict(entry)) if entry else entry

    def list_entries(self, **kwargs) -> tuple[list[dict[str, Any]], int]:
        rows, total = super().list_entries(**kwargs)
        return [self._decorate(dict(row)) for row in rows], total

    def _decorate(self, entry: dict[str, Any]) -> dict[str, Any]:
        assessment_id = resolve_assessment_id(entry)
        usable, receipt = _snapshot(assessment_id)
        entry["原评估编号"] = assessment_id
        entry["原评估结果"] = entry.get("原评估结果")  # 原文保持不动
        entry["置信度分值可用"] = usable
        entry["分值可用性回执"] = receipt
        entry["分值不可用原因"] = receipt.get("原因") if not usable else None
        return entry

    def _ensure_snapshot(self, entry: dict[str, Any]) -> None:
        """给老复核记录补落库快照：原编号、原文、原分值、可用性、签字依据。

        只补缺失键，不改 ``原评估结果``，因此旧构建继续读写同一份记录也不冲突。
        """
        for key, value in self.persisted_extras(entry).items():
            entry.setdefault(key, value)

    def before_action(self, entry, action, target) -> tuple[bool, str]:
        """复核确认：分值不可用时提示并保持原文，不自动按零分办理。"""
        if action != "复核确认":
            return True, ""
        assessment_id = resolve_assessment_id(entry)
        usable, receipt = _snapshot(assessment_id)
        if usable:
            return True, ""
        original = receipt.get("原始置信度文本")
        if original is None:
            original = entry.get("原置信度文本")
        if original is None:
            original = entry.get("原评估结果")
        reason = receipt.get("原因") or "无法使用置信度分值办理"
        return False, (
            f"分值不可用：{reason} 原评估结果保持为「{original}」，"
            "未按 0 分自动办理，请人工核对后保留原文。"
        )

    def before_commit(self, entry, action, target) -> None:
        """复核确认通过后补写快照，保证老记录的原编号/原值/签字依据可回查。"""
        if action in {"复核确认", "提交确认"}:
            self._ensure_snapshot(entry)

    def after_create(self, entry: dict[str, Any]) -> None:
        """复核登记完成后补齐回执快照，确保签字依据可回查（只补缺，不覆盖）。"""
        assessment_id = resolve_assessment_id(entry)
        if not assessment_id:
            return
        _, receipt = _snapshot(assessment_id)
        entry.setdefault("原分值", receipt.get("置信度分值"))
        entry.setdefault("原分值可用", bool(receipt.get("分值可用")))
        entry.setdefault("原置信度文本", receipt.get("原始置信度文本"))
        entry.setdefault("复核依据", {
            "回执状态": receipt.get("回执状态"),
            "原因": receipt.get("原因"),
            "评估编号": assessment_id,
        })
