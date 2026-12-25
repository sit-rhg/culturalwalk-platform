# 媒体资源 · 扫描 worker（V11-B03）
"""轮询 scan_state=scanning 的媒体资产，把它们扫成 clean 或 rejected。

用法::

    python -m app.modules.media.worker --once
    python -m app.modules.media.worker --interval 2 --limit 20
    python scripts/media_scan_worker.py --once

每一轮都新建独立 Session，扫描完成后 commit；单轮 DB/IO 抖动只影响这一轮，
回滚、记日志后继续下一轮，绝不让常驻进程退出。
"""

from __future__ import annotations

import argparse
import logging
import random
import signal
import threading
from types import FrameType

from app.core.db import SessionLocal
from app.modules.media.adapters.objects import ObjectStore, get_object_store
from app.modules.media.service import MediaService

logger = logging.getLogger(__name__)

# 没有资产可扫时的轮询间隔；2 秒兼顾响应速度与数据库压力。
POLL_INTERVAL_SECONDS = 2.0
DEFAULT_LIMIT = 20
# 临时失败的重试退避上限；指数退避避免故障期间把数据库/存储打满。
MAX_BACKOFF_SECONDS = 60.0
_BACKOFF_JITTER_RATIO = 0.2


def _retry_delay(interval: float, failures: int) -> float:
    """第 failures 次连续无进展后的等待秒数：有上限的指数退避 + jitter。"""
    if interval <= 0 or failures <= 0:
        return max(0.0, interval)
    exponent = min(failures - 1, 6)
    base = min(interval * (2**exponent), MAX_BACKOFF_SECONDS)
    jittered = base * random.uniform(1 - _BACKOFF_JITTER_RATIO, 1 + _BACKOFF_JITTER_RATIO)
    return min(jittered, MAX_BACKOFF_SECONDS)


def run_once(
    *,
    limit: int = DEFAULT_LIMIT,
    store: ObjectStore | None = None,
    request_id: str | None = None,
) -> dict[str, int]:
    """自建独立会话扫描一批资产并提交；失败时回滚并向上抛出。"""
    db = SessionLocal()
    try:
        counts = MediaService(db).scan_pending(
            store=store if store is not None else get_object_store(),
            limit=limit,
            request_id=request_id,
        )
        db.commit()
        return counts
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run_forever(
    *,
    interval: float = POLL_INTERVAL_SECONDS,
    limit: int = DEFAULT_LIMIT,
    store: ObjectStore | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    """常驻轮询：单轮异常/暂时失败只记日志并退避，收到 stop_event 后退出。"""
    stop = stop_event if stop_event is not None else threading.Event()
    failures = 0
    while not stop.is_set():
        try:
            counts = run_once(limit=limit, store=store)
        except Exception:  # noqa: BLE001 - 单轮数据库/IO 抖动不能带走整个 worker
            failures += 1
            logger.exception("本轮媒体扫描失败，稍后继续轮询")
            stop.wait(_retry_delay(interval, failures))
            continue
        if counts.get("clean", 0) + counts.get("rejected", 0) > 0:
            failures = 0
            logger.info("本轮媒体扫描完成：%s", counts)
        elif counts.get("skipped", 0) > 0:
            # 有资产暂时失败：退避重试，避免存储/数据库抖动时忙等打满。
            failures += 1
            stop.wait(_retry_delay(interval, failures))
        else:
            # 空队列固定间隔；用 wait 而不是 sleep，信号到来能立刻醒来退出。
            failures = 0
            stop.wait(interval)


def _install_signal_handlers(stop_event: threading.Event) -> None:
    """SIGINT/SIGTERM 只置停止标志，让当前一轮扫描安全收尾。"""

    def _handle(signum: int, _frame: FrameType | None) -> None:
        logger.info("收到信号 %s，媒体扫描 worker 将在本轮结束后退出", signum)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (OSError, ValueError):
            # 非主线程或受限平台没有信号处理权限；仍可通过 stop_event 退出。
            logger.debug("无法注册信号处理器 %s", sig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="媒体扫描 worker")
    parser.add_argument("--once", action="store_true", help="只扫一轮就退出")
    parser.add_argument(
        "--interval",
        type=float,
        default=POLL_INTERVAL_SECONDS,
        help="空队列时的轮询间隔（秒）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help="单轮最多扫描的资产数",
    )
    # 兼容旧脚本调用；现在默认就是常驻轮询，--once 才单轮退出。
    parser.add_argument("--loop", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.once:
        try:
            counts = run_once(limit=args.limit)
        except Exception:  # noqa: BLE001 - CLI 入口失败要带上下文返回非零
            logger.exception("媒体扫描失败")
            return 1
        logger.info("本轮媒体扫描完成：%s", counts)
        return 0

    stop_event = threading.Event()
    _install_signal_handlers(stop_event)
    logger.info(
        "媒体扫描 worker 启动：轮询间隔 %.2fs，单轮最多 %d 个",
        args.interval,
        args.limit,
    )
    try:
        run_forever(
            interval=args.interval,
            limit=args.limit,
            stop_event=stop_event,
        )
    except KeyboardInterrupt:
        logger.info("媒体扫描 worker 收到中断，退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
