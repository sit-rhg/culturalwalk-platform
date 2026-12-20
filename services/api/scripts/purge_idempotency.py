"""清理超过 24h TTL 的幂等响应快照（community + planner）。

用法（在 services/api 下执行）：

    python -m scripts.purge_idempotency                # 默认清理 24 小时前记录
    python -m scripts.purge_idempotency --ttl-hours 48 # 自定义保留窗口
    python -m scripts.purge_idempotency --dry-run      # 试算并回滚，不实际删除

建议通过系统 cron / 定时器每日执行一次，避免幂等响应表无限增长。
数据库地址取 app.core.config.settings.database_url，可用环境变量 DATABASE_URL 覆盖。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.db import SessionLocal  # noqa: E402
from app.modules.community.service import CommunityService  # noqa: E402
from app.modules.planner.service import PlannerService  # noqa: E402

logger = logging.getLogger("purge_idempotency")


def run_purge(*, ttl_hours: int = 24, dry_run: bool = False) -> dict[str, int]:
    """通过各模块 service 清理过期幂等快照，不跨模块直查表。"""
    db = SessionLocal()
    try:
        community_deleted = CommunityService(db).purge_expired_idempotency_responses(
            ttl_hours=ttl_hours
        )
        planner_deleted = PlannerService(db).purge_expired_idempotency_responses(
            ttl_hours=ttl_hours
        )
        if dry_run:
            db.rollback()
        else:
            db.commit()
        return {"community": community_deleted, "planner": planner_deleted}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="清理超过 TTL 的幂等响应快照")
    parser.add_argument("--ttl-hours", type=int, default=24, help="保留小时数（默认 24）")
    parser.add_argument("--dry-run", action="store_true", help="试算并回滚，不实际删除")
    args = parser.parse_args(argv)
    counts = run_purge(ttl_hours=args.ttl_hours, dry_run=args.dry_run)
    mode = "dry-run" if args.dry_run else "committed"
    logger.info(
        "[%s] ttl=%dh purged community=%d planner=%d",
        mode,
        args.ttl_hours,
        counts["community"],
        counts["planner"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
