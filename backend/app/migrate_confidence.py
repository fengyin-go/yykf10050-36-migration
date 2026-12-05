"""命令行迁移入口：部署流水线里单独跑一次，或用于中断后的恢复。

用法（在 backend 目录、与 API 服务共享同一个 WORKBENCH_DB）：

    python -m app.migrate_confidence              # 先补回执，再分批回填
    python -m app.migrate_confidence --batch 10   # 指定批次大小
    python -m app.migrate_confidence --status     # 只查看状态与原值回查入口
    python -m app.migrate_confidence --origin OLD-05  # 回查某条评估的原值

脚本是幂等的：中途失败后重跑会从已有原值记录继续，不会覆盖签字依据，
也不会产生重复回执。
"""
from __future__ import annotations

import argparse
import json

from app.services import confidence_migration


def main() -> int:
    parser = argparse.ArgumentParser(description="置信度文本 → 可计算分值迁移")
    parser.add_argument("--batch", type=int, default=None, help="批次大小")
    parser.add_argument("--status", action="store_true", help="只打印迁移状态")
    parser.add_argument("--origin", metavar="评估编号", help="回查一条评估的迁移原值")
    args = parser.parse_args()

    if args.origin:
        origin = confidence_migration.origin_of(args.origin)
        if origin is None:
            print(json.dumps({"error": "没有该评估的原值记录"}, ensure_ascii=False))
            return 1
        print(json.dumps(origin, ensure_ascii=False, indent=2))
        return 0

    if args.status:
        print(json.dumps(confidence_migration.migration_status(), ensure_ascii=False, indent=2))
        return 0

    if not confidence_migration.is_migration_complete():
        confidence_migration.ensure_bootstrapped()
    status = confidence_migration.run_backfill(batch_size=args.batch)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0 if status.get("状态") == "已完成" else 2


if __name__ == "__main__":
    raise SystemExit(main())
