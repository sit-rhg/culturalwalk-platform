# CulturalWalk API · 内存令牌桶分级限流器
"""面向 AI 问答与行程规划等高成本端点的零外部依赖内存令牌桶限流。

设计要点：
- 仅使用 Python 标准库 `threading` 与 `time.monotonic`（支持虚拟时钟注入，单测零 sleep）；
- 每个 `(scope, subject)` 独立维护令牌桶：已登录用户按 `user:{user_id}` 计桶，
  未登录游客按客户端 IP `ip:{host}` 计桶，不同 scope / 用户 / IP 互不干扰；
- 惰性定期清理闲置超过 600 秒的桶，防止长时运行内存泄漏；
- 超限时统一抛出 `RateLimited(AppError)`，返回全站一致的 HTTP 429 错误信封与 `Retry-After` 头。
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request

from app.core import config as core_config
from app.core.deps import OptionalUserDep
from app.core.errors import RateLimited

DEFAULT_IDLE_TTL_SECONDS: float = 600.0
DEFAULT_CLEANUP_INTERVAL_SECONDS: float = 60.0


@dataclass
class _Bucket:
    tokens: float
    last_refill: float
    last_seen: float


class TokenBucketLimiter:
    """线程安全的内存令牌桶限流器。"""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        idle_ttl_seconds: float = DEFAULT_IDLE_TTL_SECONDS,
        cleanup_interval_seconds: float = DEFAULT_CLEANUP_INTERVAL_SECONDS,
    ) -> None:
        self._clock = clock
        self._idle_ttl_seconds = idle_ttl_seconds
        self._cleanup_interval_seconds = cleanup_interval_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self._last_cleanup = clock()

    def consume(self, key: str, *, rpm: int, cost: float = 1.0) -> tuple[bool, int]:
        """尝试从目标桶扣减令牌。

        返回 `(allowed, retry_after_seconds)`：
        - `allowed=True` 时 `retry_after_seconds == 0`；
        - `allowed=False` 时 `retry_after_seconds >= 1`（向上取整到秒，供 `Retry-After` 头使用）。
        """
        if rpm <= 0 or cost <= 0:
            return True, 0

        capacity = float(rpm)
        refill_per_sec = capacity / 60.0

        with self._lock:
            now = self._clock()
            self._maybe_cleanup_locked(now)

            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=capacity, last_refill=now, last_seen=now)
                self._buckets[key] = bucket
            else:
                elapsed = max(0.0, now - bucket.last_refill)
                bucket.tokens = min(capacity, bucket.tokens + elapsed * refill_per_sec)
                bucket.last_refill = now
                bucket.last_seen = now

            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return True, 0

            missing = cost - bucket.tokens
            wait_seconds = max(1, math.ceil(missing / refill_per_sec))
            return False, wait_seconds

    def cleanup(self) -> int:
        """主动回收闲置超过 `idle_ttl_seconds` 的令牌桶，返回清理数量。"""
        with self._lock:
            now = self._clock()
            return self._cleanup_locked(now)

    def reset(self) -> None:
        """清空全部令牌桶并重置清理计时（用于测试隔离）。"""
        with self._lock:
            self._buckets.clear()
            self._last_cleanup = self._clock()

    @property
    def bucket_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def _maybe_cleanup_locked(self, now: float) -> None:
        if now - self._last_cleanup >= self._cleanup_interval_seconds:
            self._cleanup_locked(now)

    def _cleanup_locked(self, now: float) -> int:
        cutoff = now - self._idle_ttl_seconds
        stale_keys = [key for key, bucket in self._buckets.items() if bucket.last_seen < cutoff]
        for key in stale_keys:
            del self._buckets[key]
        self._last_cleanup = now
        return len(stale_keys)


_default_limiter = TokenBucketLimiter()


def get_rate_limiter() -> TokenBucketLimiter:
    """获取全局默认令牌桶限流器实例。"""
    return _default_limiter


def reset_rate_limiters() -> None:
    """清空全局限流器全部桶状态，供测试用例隔离调用。"""
    _default_limiter.reset()


def _client_ip(request: Request) -> str:
    client = request.client
    host = client.host if client is not None else None
    cleaned = (host or "").strip()
    return cleaned or "unknown"


def rate_limit_dep(
    scope: str,
    rpm_attr: str,
    *,
    limiter: TokenBucketLimiter | None = None,
) -> Callable[..., None]:
    """构建 FastAPI 限流依赖。

    用法::

        @router.post(
            "/{place_id}/qa",
            dependencies=[Depends(rate_limit_dep("ai_ask", "ai_ask_rpm"))],
        )
    """
    normalized_scope = scope.strip()
    if not normalized_scope:
        raise ValueError("限流 scope 不能为空")
    if not hasattr(core_config.settings, rpm_attr):
        raise AttributeError(f"Settings 中不存在限流配置项: {rpm_attr}")

    def _enforce_rate_limit(request: Request, user: OptionalUserDep) -> None:
        current_settings = core_config.settings
        if not current_settings.rate_limit_enabled:
            return

        rpm = int(getattr(current_settings, rpm_attr))
        subject = f"user:{user.id}" if user is not None else f"ip:{_client_ip(request)}"
        bucket_key = f"{normalized_scope}:{subject}"
        target_limiter = limiter or _default_limiter
        allowed, retry_after = target_limiter.consume(bucket_key, rpm=rpm)
        if not allowed:
            raise RateLimited(
                retry_after=retry_after,
                details=[{"scope": normalized_scope, "retry_after": retry_after}],
            )

    return _enforce_rate_limit


__all__ = [
    "DEFAULT_CLEANUP_INTERVAL_SECONDS",
    "DEFAULT_IDLE_TTL_SECONDS",
    "TokenBucketLimiter",
    "get_rate_limiter",
    "rate_limit_dep",
    "reset_rate_limiters",
]
