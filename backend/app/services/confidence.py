"""置信度表达的读写与迁移。

历史评估把置信度存成文本（例如 ``"0.512"``），新版模型写数值，同时还有一档
“未知分值”（模型没有给出可比较的分数，不能当 0 分用）。三条存放约定：

``置信度值``
    老/新/未知的统一文本表达，供列表、导出和历史回查使用；迁移永远不改写它。
``置信度分值``
    可计算分值（float）。只有解析成功时才存在；无法解析或未知时不写这个键。
``置信度来源``
    仅未知分值时出现，固定为 ``"未知"``；作为“未知”与“真正的 0 分”的判别依据。

读取方（列表、复核、旧版客户端）继续读 ``置信度值`` 的文本，因此迁移前后
显示一致；需要阈值计算的调用方通过回执里的 ``分值可用`` 决定能否用分值。
"""
from __future__ import annotations

import math

CONFIDENCE_TEXT_FIELD = "置信度值"
CONFIDENCE_SCORE_FIELD = "置信度分值"
CONFIDENCE_SOURCE_FIELD = "置信度来源"
CONFIDENCE_UNKNOWN = "未知"

# 新模型只给出这一类显式未知标记；其余无法解析的文字是“格式坏掉”，不是未知。
_UNKNOWN_MARKERS = {"未知", "unknown"}


def parse_confidence_text(value) -> float | None:
    """把老文本置信度解析为可计算分值。

    合法旧数字文本（``0.5``、``"0.5"``、``" 0.500 "``）都按数值比较；真正的
    ``0`` 是合法分值（``0.0``）。无法解析的文字返回 ``None``，与 0 分互不混同。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def is_unknown_text(value) -> bool:
    """老文本是否明确标记为未知分值（而不是解析失败的文字）。"""
    return isinstance(value, str) and value.strip().casefold() in {
        marker.casefold() for marker in _UNKNOWN_MARKERS
    }


def confidence_state(row: dict) -> dict:
    """按读取优先级给出的统一视图，不修改入参。

    1. 已有 ``置信度分值``：新版数据，直接可用。
    2. ``置信度来源`` 为“未知”：未知分值。
    3. 回落到 ``置信度值``：兼容迁移前的老评估 / 旧版复核读取。
    """
    score = row.get(CONFIDENCE_SCORE_FIELD)
    if _is_number(score):
        return {
            "text": row.get(CONFIDENCE_TEXT_FIELD),
            "score": float(score),
            "available": True,
            "unknown": False,
            "raw": None,
        }
    if row.get(CONFIDENCE_SOURCE_FIELD) == CONFIDENCE_UNKNOWN:
        return {
            "text": row.get(CONFIDENCE_TEXT_FIELD),
            "score": None,
            "available": False,
            "unknown": True,
            "raw": None,
        }
    text = row.get(CONFIDENCE_TEXT_FIELD)
    parsed = parse_confidence_text(text)
    if parsed is not None:
        return {
            "text": text,
            "score": parsed,
            "available": True,
            "unknown": False,
            "raw": None,
        }
    if is_unknown_text(text):
        return {
            "text": text,
            "score": None,
            "available": False,
            "unknown": True,
            "raw": None,
        }
    return {
        "text": text,
        "score": None,
        "available": False,
        "unknown": False,
        "raw": text,
    }


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def describe_unavailable(state: dict) -> str | None:
    """给复核员看的“为什么不能用分值”的一句话；可用时返回 None。"""
    if state["available"]:
        return None
    if state["unknown"]:
        return "置信度为未知分值，不能按阈值自动办理，请人工核对原文。"
    return "置信度原始文本无法解析为分值，不能按阈值自动办理，请人工核对原文。"
