"""置信度回填迁移：可分批、可中断、可失败恢复，且不改写原始文本。

部署顺序（新版构建需继续支持已经开始的人工复核）：

1. 启动时 ``ensure_bootstrapped`` 先给所有评估补上“分值可用性回执”；
2. ``run_backfill`` 分批把老文本评估写成 ``置信度分值`` 并刷新回执；
3. 复核确认在回填进行中也能执行：按回执/现场判定，不依赖回填是否走完。

中断/失败后的恢复：
- 迁移状态存于 ``store.meta``（``migration:confidence``），每批提交一次；
- 重新运行时从头扫描但是幂等的：已迁移记录保留首次原值和签字依据，
  ``原始置信度文本`` 永不改写，所以重复提交不会造成重复回执或原文漂移；
- 新增评估在回填结束后仍可单独迁移，不依赖“已完成”标记。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services import confidence, confidence_receipt
from app.store import store

RISK_MODULE = "risk_result"
RECEIPT_MODULE = confidence_receipt.MODULE
ASSESSMENT_KEY = "评估编号"
MIGRATION_KEY = "migration:confidence"
ORIGIN_PREFIX = "migration:confidence:origin:"
ORIGIN_INDEX_KEY = "migration:confidence:origins"

STATES = ("未开始", "进行中", "已完成", "已中断", "已失败")
DEFAULT_BATCH_SIZE = 25


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _default_status() -> dict[str, Any]:
    return {
        "状态": "未开始",
        "批次大小": DEFAULT_BATCH_SIZE,
        "已处理": 0,
        "总数": 0,
        "失败数": 0,
        "最后错误": None,
        "开始时间": None,
        "更新时间": None,
        "完成时间": None,
    }


def migration_status() -> dict[str, Any]:
    status = _default_status()
    stored = store.get_meta(MIGRATION_KEY)
    if isinstance(stored, dict):
        status.update(stored)
    status["总数"] = len(store.rows(RISK_MODULE))
    return status


def _save_status(status: dict[str, Any]) -> None:
    status["更新时间"] = _now()
    store.set_meta(MIGRATION_KEY, status)


def _origin_key(assessment_id: str) -> str:
    return f"{ORIGIN_PREFIX}{assessment_id}"


def _remember_origin_key(assessment_id: str) -> None:
    index = store.get_meta(ORIGIN_INDEX_KEY, {}) or {}
    if not isinstance(index, dict):
        index = {}
    index[assessment_id] = True
    store.set_meta(ORIGIN_INDEX_KEY, index)


def origin_of(assessment_id: str) -> dict[str, Any] | None:
    """回查一条评估的原文本/原分值/签字依据；不存在时返回 None。"""
    return store.get_meta(_origin_key(assessment_id))


def _persist_entry(row: dict[str, Any], receipt_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把一条评估写成新版表达，并刷新其回执；返回回执。

    ``置信度值``（原始文本）保持不动，只追加 ``置信度分值`` / ``置信度来源``。
    首次迁移前记录原值，重复回填不会覆盖原签字依据。
    """
    assessment_id = row.get(ASSESSMENT_KEY, "")
    stored = origin_of(assessment_id)

    if stored is None:
        origin = {
            "评估编号": assessment_id,
            "原始文本": row.get(confidence.CONFIDENCE_TEXT_FIELD),
            "原分值": row.get(confidence.CONFIDENCE_SCORE_FIELD),
            "原分值可用": False,
            "签字依据": "回填迁移",
            "记录时间": _now(),
        }
        # 迁移前的取值口径：优先已有的新数值，其次现场解析旧文本。
        if confidence.parse_confidence_text(origin["原分值"]) is not None:
            origin["原分值"] = float(origin["原分值"])
            origin["原分值可用"] = True
            origin["原分值来源"] = "新值"
        else:
            parsed = confidence.parse_confidence_text(origin["原始文本"])
            origin["原分值"] = parsed
            origin["原分值可用"] = parsed is not None
            origin["原分值来源"] = "文本" if parsed is not None else (
                "未知" if confidence.is_unknown_text(origin["原始文本"]) else "不可解析")
        store.set_meta(_origin_key(assessment_id), origin)
        _remember_origin_key(assessment_id)
    else:
        origin = stored
        # 回填中断后重跑：既有“新值”被旧文本回退覆盖时，恢复原数值与签名。
        if (row.get(confidence.CONFIDENCE_SOURCE_FIELD) is None
                and row.get(confidence.CONFIDENCE_SCORE_FIELD) is None
                and origin.get("原分值可用") and origin.get("原分值") is not None):
            row[confidence.CONFIDENCE_SCORE_FIELD] = origin["原分值"]
            origin["恢复计数"] = int(origin.get("恢复计数") or 0) + 1
            store.set_meta(_origin_key(assessment_id), origin)

    state = confidence.confidence_state(row)
    if state["available"]:
        row[confidence.CONFIDENCE_SCORE_FIELD] = state["score"]
        row.pop(confidence.CONFIDENCE_SOURCE_FIELD, None)
    else:
        row.pop(confidence.CONFIDENCE_SCORE_FIELD, None)
        if state["unknown"] or confidence.is_unknown_text(state["text"]):
            row[confidence.CONFIDENCE_SOURCE_FIELD] = confidence.CONFIDENCE_UNKNOWN
        else:
            # 无法解析的文字保留原文，也不伪装成合法数字。
            row[confidence.CONFIDENCE_SOURCE_FIELD] = "原文不可解析"

    receipt = confidence_receipt.upsert_receipt(
        assessment_id, row,
        existing=next((r for r in receipt_rows if r.get("评估编号") == assessment_id), None),
        receipt_id=confidence_receipt.next_receipt_id(receipt_rows),
    )
    receipt["原分值可查"] = bool(origin.get("原分值可用"))
    receipt["签字依据"] = origin.get("签字依据")
    receipt["原始置信度文本"] = origin.get("原始文本")
    current = next((r for r in receipt_rows if r.get("评估编号") == assessment_id), None)
    if current is not None:
        current.clear()
        current.update(receipt)
        return current
    receipt_rows.append(receipt)
    return receipt


def _assessment_ids() -> list[str]:
    """参与回填的评估编号快照；中途新增的记录等下一次运行再迁移。"""
    return [str(row.get(ASSESSMENT_KEY, "")) for row in store.rows(RISK_MODULE)]


def run_backfill(*, batch_size: int | None = None, fail_after: int | None = None) -> dict[str, Any]:
    """分批回填。``fail_after`` 仅用于演练失败恢复：第 N 条后主动中断。

    每条评估单独提交；任何一条失败都会记录错误并停止，重跑时幂等续做。
    """
    status = migration_status()
    status.update({
        "状态": "进行中",
        "批次大小": int(batch_size or status.get("批次大小") or DEFAULT_BATCH_SIZE),
        "已处理": 0,
        "失败数": 0,
        "最后错误": None,
        "开始时间": status.get("开始时间") or _now(),
        "完成时间": None,
    })
    _save_status(status)

    total = len(store.rows(RISK_MODULE))
    status["总数"] = total
    processed = 0

    for index, assessment_id in enumerate(_assessment_ids(), start=1):
        try:
            with store.edit_many(RISK_MODULE, RECEIPT_MODULE):
                # 事务内按编号取同一条记录，保证就地更新的是要落库的那份。
                row = store.find_by(RISK_MODULE, ASSESSMENT_KEY, assessment_id)
                if row is not None:
                    _persist_entry(row, store.rows(RECEIPT_MODULE))
        except Exception as error:  # noqa: BLE001 - 迁移要记录失败并允许再次运行
            status["状态"] = "已失败"
            status["失败数"] = 1
            status["最后错误"] = f"{assessment_id or index}: {type(error).__name__}: {error}"
            _save_status(status)
            return status

        processed += 1
        status["已处理"] = processed
        if processed % status["批次大小"] == 0:
            _save_status(status)
        if fail_after is not None and processed >= fail_after and index < total:
            status["状态"] = "已中断"
            _save_status(status)
            return status

    status["状态"] = "已完成"
    status["完成时间"] = _now()
    status["已处理"] = total
    _save_status(status)
    return status


def migrate_one(assessment_id: str) -> dict[str, Any] | None:
    """单条迁移，供新增评估或中断后的定点恢复使用。"""
    with store.edit_many(RISK_MODULE, RECEIPT_MODULE):
        row = store.find_by(RISK_MODULE, ASSESSMENT_KEY, assessment_id)
        if row is None:
            return None
        return _persist_entry(row, store.rows(RECEIPT_MODULE))


def ensure_bootstrapped() -> None:
    """启动钩子：迁移未完成时为每条评估补回执，保证复核接口总有回执可读。

    同时给已经开始、还没有 ``原评估编号`` 的复核记录补快照（只补缺失键，
    不改 ``原评估结果``）。这样即使回填随后中断，重新打开旧待复核记录时
    原评估编号、原分值可用性和签字依据也已经在记录里。
    """
    from app.services.review import ReviewService

    review_service = ReviewService()
    with store.edit_many(RISK_MODULE, RECEIPT_MODULE, review_service.MODULE):
        receipt_rows = store.rows(RECEIPT_MODULE)
        for row in store.rows(RISK_MODULE):
            assessment_id = row.get(ASSESSMENT_KEY, "")
            if not assessment_id:
                continue
            if any(item.get("评估编号") == assessment_id for item in receipt_rows):
                continue
            receipt_rows.append(confidence_receipt.build_receipt(
                assessment_id, row, receipt_id=confidence_receipt.next_receipt_id(receipt_rows)))
        for entry in store.rows(review_service.MODULE):
            if not entry.get("原评估编号"):
                review_service.before_commit(entry, "提交确认", entry.get("status"))


def is_migration_complete() -> bool:
    return migration_status().get("状态") == "已完成"


def reset_for_tests() -> None:
    """测试辅助：清空迁移元数据（生产代码不调用）。"""
    store.set_meta(MIGRATION_KEY, _default_status())
    index = store.get_meta(ORIGIN_INDEX_KEY, {}) or {}
    for assessment_id in list(index):
        store.set_meta(_origin_key(assessment_id), None)
    store.set_meta(ORIGIN_INDEX_KEY, {})
