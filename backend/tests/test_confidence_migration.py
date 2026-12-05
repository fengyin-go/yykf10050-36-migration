"""置信度兼容与迁移的验收测试。

覆盖场景：
1. 旧评估 0.5 / 0 / 样例文本三条记录，迁移前后数值与原显示可比较；
2. 样例文本/未知分值的人工复核提示“分值不可用”，保持原文，不按 0 分办理；
3. 回填进行中提交新版评估并确认旧意见，新值与原引用可查、回执无重复；
4. 回填中断后恢复旧评估，保留原编号、原分值可用性与签字依据。
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from app.services import confidence, confidence_migration, confidence_receipt
from app.services.risk_result import RiskResultService
from app.services.review import ReviewService
from app.store import store

LEGACY_ROWS = [
    {"评估编号": "LEGACY-0.5", "条款编号": "CL-1", "风险等级": "中", "置信度值": "0.5"},
    {"评估编号": "LEGACY-0", "条款编号": "CL-2", "风险等级": "低", "置信度值": "0"},
    {"评估编号": "LEGACY-TXT", "条款编号": "CL-3", "风险等级": "未知", "置信度值": "样例文本"},
    {"评估编号": "LEGACY-UNKNOWN", "条款编号": "CL-4", "风险等级": "未知", "置信度值": "未知"},
]


@contextmanager
def _live(module):
    """在事务里拿可写的记录列表（事务外的 rows() 是只读快照）。"""
    with store.edit(module):
        yield store.rows(module)


@pytest.fixture()
def clean_confidence():
    """清空评估、回执与迁移元数据，并放回四条老评估。"""
    with _live(RISK_MODULE()) as rows:
        rows.clear()
        for index, row in enumerate(LEGACY_ROWS, start=1):
            rows.append({
                **row,
                "id": index,
                "负责人": "老模型",
                "附注": "",
                "status": "待确认",
                "pending": True,
                "abnormal": False,
            })
    with _live(confidence_receipt.MODULE) as receipts:
        receipts.clear()
    confidence_migration.reset_for_tests()
    yield
    with _live(confidence_receipt.MODULE) as receipts:
        receipts.clear()


def RISK_MODULE() -> str:
    return "risk_result"


def _assessment(assessment_id: str) -> dict:
    row = store.find_by("risk_result", "评估编号", assessment_id)
    assert row is not None
    return row


def _commission(assessment_id: str, review_no: str = "RV-1") -> dict:
    """登记一条等待复核的意见：原评估结果写原文，原评估编号写依据编号。"""
    service = ReviewService()
    entry, missing = service.create_entry({
        "复核编号": review_no,
        "原评估编号": assessment_id,
        "原评估结果": _assessment(assessment_id)["置信度值"],
        "复核意见": "待确认",
    })
    assert entry is not None, missing
    return entry


class TestLegacyMigration:
    def test_before_after_values_and_display(self, clean_confidence):
        """0.5 / 0 / 样例文本：迁移前后数值可比较，原显示不变。"""
        before = {row["评估编号"]: dict(row) for row in store.rows("risk_result")}

        # 迁移前的统一读取口径：数值与可用性从文本现场解析。
        assert confidence.parse_confidence_text(before["LEGACY-0.5"]["置信度值"]) == 0.5
        assert confidence.parse_confidence_text(before["LEGACY-0"]["置信度值"]) == 0.0
        assert confidence.parse_confidence_text(before["LEGACY-TXT"]["置信度值"]) is None

        status = confidence_migration.run_backfill()
        assert status["状态"] == "已完成", status

        after = {row["评估编号"]: row for row in store.rows("risk_result")}
        for assessment_id, old in before.items():
            # 原显示（置信度值）逐字不变。
            assert after[assessment_id]["置信度值"] == old["置信度值"]
        assert after["LEGACY-0.5"]["置信度分值"] == 0.5
        assert after["LEGACY-0"]["置信度分值"] == 0.0  # 真正的零分是合法分值
        assert "置信度分值" not in after["LEGACY-TXT"]
        assert "置信度分值" not in after["LEGACY-UNKNOWN"]

        view = RiskResultService().get_entry(after["LEGACY-0.5"]["id"])
        assert view["置信度可用"] is True and view["置信度分值"] == 0.5
        view = RiskResultService().get_entry(after["LEGACY-0"]["id"])
        assert view["置信度可用"] is True and view["置信度分值"] == 0.0
        view = RiskResultService().get_entry(after["LEGACY-TXT"]["id"])
        assert view["置信度可用"] is False and view["置信度未知"] is False
        assert "0 分" not in str(view["置信度分值"])
        view = RiskResultService().get_entry(after["LEGACY-UNKNOWN"]["id"])
        assert view["置信度可用"] is False and view["置信度未知"] is True

    def test_origin_recallable(self, clean_confidence):
        confidence_migration.run_backfill()
        origin = confidence_migration.origin_of("LEGACY-0.5")
        assert origin["原始文本"] == "0.5"
        assert origin["原分值"] == 0.5
        assert origin["原分值可用"] is True
        assert origin["签字依据"] == "回填迁移"
        origin_txt = confidence_migration.origin_of("LEGACY-TXT")
        assert origin_txt["原始文本"] == "样例文本"
        assert origin_txt["原分值可用"] is False

    def test_text_and_zero_not_confused(self, clean_confidence):
        confidence_migration.run_backfill()
        receipt_txt = confidence_receipt.receipt_for("LEGACY-TXT")
        receipt_zero = confidence_receipt.receipt_for("LEGACY-0")
        assert receipt_txt["分值可用"] is False
        assert receipt_txt["置信度分值"] is None
        assert receipt_txt["回执状态"] == "原文不可解析"
        assert receipt_zero["分值可用"] is True
        assert receipt_zero["置信度分值"] == 0.0


class TestReviewCompatibility:
    def test_unparsed_text_review_keeps_original(self, clean_confidence):
        """样例文本：复核确认提示分值不可用，原文保留，不自动按零分办理。"""
        entry = _commission("LEGACY-TXT", "RV-TXT")
        assert entry["原评估结果"] == "样例文本"  # 原文原样保存
        result, message = ReviewService().run_action(entry["id"], "复核确认")
        assert result is None
        assert "分值不可用" in message
        assert "样例文本" in message and "0 分" in message
        stored = store.find("review", entry["id"])
        assert stored["原评估结果"] == "样例文本"
        assert stored["status"] == "草稿"  # 状态未被自动推进
        assert stored["原分值"] is None and stored["原分值可用"] is False

    def test_unknown_text_review_keeps_original(self, clean_confidence):
        entry = _commission("LEGACY-UNKNOWN", "RV-UNK")
        result, message = ReviewService().run_action(entry["id"], "复核确认")
        assert result is None and "分值不可用" in message
        assert store.find("review", entry["id"])["原评估结果"] == "未知"

    def test_available_score_can_confirm(self, clean_confidence):
        confidence_migration.run_backfill()
        entry = _commission("LEGACY-0.5", "RV-OK")
        result, message = ReviewService().run_action(entry["id"], "复核确认")
        assert result is not None and result["status"] == "已确认"
        assert store.find("review", entry["id"])["原评估结果"] == "0.5"

    def test_review_survives_backfill_in_progress(self, clean_confidence):
        """回填只走了一半时，旧意见也能按回执现场判定后确认。"""
        status = confidence_migration.run_backfill(fail_after=1)
        assert status["状态"] == "已中断"
        entry = _commission("LEGACY-0.5", "RV-HALF")
        assert confidence_receipt.receipt_for("LEGACY-0.5") is not None
        result, _ = ReviewService().run_action(entry["id"], "复核确认")
        assert result is not None and result["status"] == "已确认"


class TestBackfillRestart:
    def test_new_assessment_while_backfill_and_confirm_old_review(self, clean_confidence):
        """回填到一半，提交新版评估并确认一条旧意见；新值与原引用都可查、无重复。"""
        first = confidence_migration.run_backfill(fail_after=2)
        assert first["状态"] == "已中断"

        # 新版模型写出数值：登记时同时保留文本、分值，并生成回执。
        service = RiskResultService()
        created, missing = service.create_entry({
            "评估编号": "NEW-1", "条款编号": "CL-9", "风险等级": "高",
            "置信度值": "0.875", "置信度分值": 0.875,
        })
        assert created is not None, missing
        assert created["置信度值"] == "0.875" and created["置信度分值"] == 0.875

        old = _commission("LEGACY-UNKNOWN", "RV-OLD")
        result, _ = ReviewService().run_action(old["id"], "复核确认")
        assert result is None  # 旧意见是未知分值，仍保持原文
        assert store.find("review", old["id"])["status"] == "草稿"

        # 继续完成剩余回填。
        second = confidence_migration.run_backfill(batch_size=1)
        assert second["状态"] == "已完成"

        # 新值可查，新评估的旧文本也可回查。
        new_row = _assessment("NEW-1")
        assert new_row["置信度分值"] == 0.875
        assert new_row["置信度值"] == "0.875"
        origin = confidence_migration.origin_of("NEW-1")
        assert origin["原始文本"] == "0.875" and origin["原分值"] == 0.875

        # 回执按评估编号唯一，没有重复。
        receipts = [r for r in confidence_receipt.list_receipts()
                    if r["评估编号"] in {"NEW-1", "LEGACY-0.5", "LEGACY-UNKNOWN"}]
        ids = {r["评估编号"] for r in receipts}
        assert len(receipts) == len(ids) == 3
        assert confidence_receipt.receipt_for("NEW-1")["分值可用"] is True

        # 旧意见的原引用（原评估结果/原文）保持不变。
        assert store.find("review", old["id"])["原评估结果"] == "未知"

    def test_restore_after_partial_overwrite(self, clean_confidence):
        """回填中断后恢复使用旧评估：保留原编号、原分值可用性和签字依据。"""
        confidence_migration.run_backfill(fail_after=2)
        assert confidence_receipt.receipt_for("LEGACY-0")["分值可用"] is True

        # 模拟中断后的回退：另一构建把该评估的分值抹掉，但原文仍在。
        with _live("risk_result") as rows:
            row = next(r for r in rows if r["评估编号"] == "LEGACY-0")
            row.pop("置信度分值", None)
        assert confidence.confidence_state(_assessment("LEGACY-0"))["score"] == 0.0

        status = confidence_migration.run_backfill()
        assert status["状态"] == "已完成"

        row = _assessment("LEGACY-0")
        assert row["评估编号"] == "LEGACY-0"  # 原编号不动
        assert row["置信度值"] == "0"
        assert row["置信度分值"] == 0.0
        assert confidence_receipt.receipt_for("LEGACY-0")["分值可用"] is True
        assert confidence_receipt.receipt_for("LEGACY-0")["签字依据"] == "回填迁移"
        origin = confidence_migration.origin_of("LEGACY-0")
        assert origin["评估编号"] == "LEGACY-0"
        assert origin["原分值可用"] is True

    def test_restart_rerun_keeps_first_origin(self, clean_confidence):
        confidence_migration.run_backfill()
        first = confidence_migration.origin_of("LEGACY-0.5")
        confidence_migration.run_backfill()
        second = confidence_migration.origin_of("LEGACY-0.5")
        assert first["记录时间"] == second["记录时间"]
        assert second["签字依据"] == "回填迁移"
        receipts = [r for r in confidence_receipt.list_receipts()
                    if r["评估编号"] == "LEGACY-0.5"]
        assert len(receipts) == 1


class TestMigrationFailureRecovery:
    def test_failure_is_recorded_and_rerunnable(self, clean_confidence, monkeypatch):
        """回填中途抛错要记录失败；恢复后重跑完成且不破坏原值。"""
        original = confidence_migration._persist_entry
        calls = {"count": 0}

        def broken(row, receipt_rows):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("磁盘写入失败")
            return original(row, receipt_rows)

        monkeypatch.setattr(confidence_migration, "_persist_entry", broken)
        status = confidence_migration.run_backfill()
        assert status["状态"] == "已失败"
        assert status["失败数"] == 1
        assert "磁盘写入失败" in status["最后错误"]
        assert status["已处理"] == 1  # 第一条已提交，第二条失败回滚

        monkeypatch.setattr(confidence_migration, "_persist_entry", original)
        retry = confidence_migration.run_backfill()
        assert retry["状态"] == "已完成"
        assert retry["最后错误"] is None
        assert retry["已处理"] == 4

        for assessment_id in ("LEGACY-0.5", "LEGACY-0", "LEGACY-TXT", "LEGACY-UNKNOWN"):
            assert confidence_migration.origin_of(assessment_id) is not None
        assert _assessment("LEGACY-0.5")["置信度值"] == "0.5"
        assert _assessment("LEGACY-0.5")["置信度分值"] == 0.5


class TestHttpContract:
    def test_endpoints(self, clean_confidence):
        """接口层：状态、回执、原值回查、复核拒绝都能按编号读到。"""
        pytest = __import__("pytest")
        pytest.importorskip("httpx")
        from fastapi.testclient import TestClient

        from app.main import app

        confidence_migration.run_backfill()
        client = TestClient(app)

        assert client.get("/api/migrations/confidence").json()["状态"] in {"已完成", "未开始"}
        receipt = client.get("/api/confidence_receipts/LEGACY-TXT").json()
        assert receipt["分值可用"] is False and receipt["回执已落库"] is True
        origin = client.get("/api/migrations/confidence/origin/LEGACY-0.5").json()
        assert origin["原始文本"] == "0.5" and origin["原分值"] == 0.5

        created = client.post("/api/review", json={"values": {
            "复核编号": "RV-HTTP", "原评估编号": "LEGACY-TXT",
            "原评估结果": "样例文本", "复核意见": "核对"} }).json()
        assert created["ok"] is True
        assert created["entry"]["原评估结果"] == "样例文本"

        denied = client.post(
            f"/api/review/{created['entry']['id']}/actions",
            json={"action": "复核确认"}).json()
        assert denied["ok"] is False
        assert "分值不可用" in denied["message"]

        list_payload = client.get("/api/risk_result").json()
        row = next(item for item in list_payload["items"]
                   if item["评估编号"] == "LEGACY-0.5")
        assert row["置信度值"] == "0.5" and row["置信度分值"] == 0.5


class TestPreMigrationReviews:
    """新版构建继续支持已经开始的人工复核：老记录没有原评估编号/快照也要能读能确认。"""

    def test_legacy_review_reads_and_confirms(self, clean_confidence):
        # 模拟旧构建已登记的复核：只有 原评估结果 文本，没有原评估编号和快照。
        with _live("review") as rows:
            rows.clear()
            for index, (review_no, text) in enumerate(
                    [("OLD-RV-1", "0.5"), ("OLD-RV-2", "样本文字")], start=1):
                rows.append({
                    "id": 100 + index, "复核编号": review_no,
                    "原评估结果": text, "复核意见": "旧意见",
                    "最终结论": None, "负责人": "复核员", "附注": "",
                    "status": "待确认", "pending": True, "abnormal": False,
                })

        confidence_migration.run_backfill()
        svc = ReviewService()
        listed = {row["复核编号"]: row for row in svc.list_entries(size=50)[0]}
        # 老文本原样显示；通过原文唯一匹配到评估编号和回执。
        assert listed["OLD-RV-1"]["原评估结果"] == "0.5"
        assert listed["OLD-RV-1"]["原评估编号"] == "LEGACY-0.5"
        assert listed["OLD-RV-1"]["置信度分值可用"] is True
        assert store.find("review", 101)["原评估结果"] == "0.5"  # 读取不改原文

        # 0.5 可确认，确认时补写快照供回查。
        result, _ = svc.run_action(101, "复核确认")
        assert result is not None and result["status"] == "已确认"
        stored = store.find("review", 101)
        assert stored["原评估编号"] == "LEGACY-0.5"
        assert stored["原分值"] == 0.5 and stored["原分值可用"] is True
        assert stored["复核依据"]["评估编号"] == "LEGACY-0.5"

        # 无法唯一匹配的文本（"样本文字" 不匹配任何评估原文）按不可用处理。
        result, message = svc.run_action(102, "复核确认")
        assert result is None and "分值不可用" in message
        assert store.find("review", 102)["原评估结果"] == "样本文字"
        assert store.find("review", 102)["status"] == "待确认"

    def test_duplicate_old_text_never_auto_zero(self, clean_confidence):
        """原文重复（两个 "0"）时无法唯一关联，拒绝办理而不是猜成 0 分。"""
        with _live("risk_result") as rows:
            rows.append({"id": 9, "评估编号": "LEGACY-0-B", "条款编号": "CL-B",
                         "风险等级": "低", "置信度值": "0", "负责人": "",
                         "附注": "", "status": "待确认", "pending": True,
                         "abnormal": False})
        with _live("review") as rows:
            rows.clear()
            rows.append({"id": 201, "复核编号": "AMB", "原评估结果": "0",
                         "复核意见": "x", "最终结论": None, "负责人": "",
                         "附注": "", "status": "待确认", "pending": True,
                         "abnormal": False})
        svc = ReviewService()
        result, message = svc.run_action(201, "复核确认")
        assert result is None and "分值不可用" in message
        assert store.find("review", 201)["原评估结果"] == "0"
