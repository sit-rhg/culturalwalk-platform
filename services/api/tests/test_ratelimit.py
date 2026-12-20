"""CD-02 验收测试：AI 与高成本接口内存令牌桶分级限流器（#238）。

全部时间相关用例均通过可控虚拟时钟瞬时推进，零 sleep、确定性可重复。
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import config as core_config
from app.core.config import Settings
from app.core.db import get_db
from app.core.errors import AppError, app_error_handler
from app.core.ratelimit import (
    TokenBucketLimiter,
    get_rate_limiter,
    rate_limit_dep,
    reset_rate_limiters,
)


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _build_test_app(
    *,
    scope: str = "ai_ask",
    rpm_attr: str = "ai_ask_rpm",
    limiter: TokenBucketLimiter | None = None,
    db_session: Session | None = None,
) -> FastAPI:
    test_app = FastAPI()
    test_app.add_exception_handler(AppError, app_error_handler)  # type: ignore[arg-type]

    def _override_db():
        yield db_session

    test_app.dependency_overrides[get_db] = _override_db

    @test_app.post(
        "/limited",
        dependencies=[Depends(rate_limit_dep(scope, rpm_attr, limiter=limiter))],
    )
    def limited_endpoint(request: Request) -> dict[str, object]:
        return {"ok": True, "host": request.client.host if request.client else None}

    return test_app


def test_settings_default_rate_limit_values() -> None:
    cfg = Settings()
    assert cfg.rate_limit_enabled is True
    assert cfg.ai_plan_rpm == 10
    assert cfg.ai_ask_rpm == 20


def test_token_bucket_burst_refill_and_cap() -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)

    # rpm=3 => 初始突发容量 3 枚，每 20 秒恢复 1 枚
    for _ in range(3):
        allowed, retry_after = limiter.consume("ai_ask:ip:1.1.1.1", rpm=3)
        assert allowed is True
        assert retry_after == 0

    # 第 4 次立即超限，需等待 20 秒
    allowed, retry_after = limiter.consume("ai_ask:ip:1.1.1.1", rpm=3)
    assert allowed is False
    assert retry_after == 20

    # 推进 10 秒仍不足 1 枚，还需 10 秒
    clock.advance(10.0)
    allowed, retry_after = limiter.consume("ai_ask:ip:1.1.1.1", rpm=3)
    assert allowed is False
    assert retry_after == 10

    # 再推进 10 秒恢复 1 枚令牌，放行 1 次后再次耗尽
    clock.advance(10.0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3) == (True, 0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3) == (False, 20)

    # 推进极长时间后桶内令牌封顶于 rpm=3（不会无限累积）
    clock.advance(3600.0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3) == (True, 0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3) == (True, 0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3) == (True, 0)
    assert limiter.consume("ai_ask:ip:1.1.1.1", rpm=3)[0] is False


def test_token_bucket_isolates_users_ips_and_scopes() -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)

    assert limiter.consume("ai_ask:user:u1", rpm=1) == (True, 0)
    assert limiter.consume("ai_ask:user:u1", rpm=1)[0] is False

    # 同 scope 其他用户、匿名 IP 及不同 scope 互不干扰
    assert limiter.consume("ai_ask:user:u2", rpm=1) == (True, 0)
    assert limiter.consume("ai_ask:ip:10.0.0.1", rpm=1) == (True, 0)
    assert limiter.consume("ai_plan:user:u1", rpm=1) == (True, 0)


def test_idle_buckets_are_evicted_after_600_seconds() -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)

    assert limiter.consume("ai_ask:ip:old-1", rpm=5) == (True, 0)
    assert limiter.consume("ai_ask:ip:old-2", rpm=5) == (True, 0)
    assert limiter.bucket_count == 2

    # 500 秒后活跃用户续命，此时均未超 600 秒
    clock.advance(500.0)
    assert limiter.consume("ai_ask:ip:active", rpm=5) == (True, 0)
    assert limiter.bucket_count == 3

    # 再推进 101 秒（old-1/old-2 闲置 601 秒 > 600 秒，active 仅闲置 101 秒）
    clock.advance(101.0)
    assert limiter.consume("ai_ask:ip:trigger", rpm=5) == (True, 0)
    # 两个旧桶被自动回收，仅保留 active 与 trigger
    assert limiter.bucket_count == 2


def test_token_bucket_is_thread_safe_under_concurrency() -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)
    barrier = threading.Barrier(20)

    def _worker() -> bool:
        barrier.wait()
        allowed, _ = limiter.consume("ai_plan:user:concurrent", rpm=5)
        return allowed

    with ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(lambda _: _worker(), range(20)))

    assert sum(outcomes) == 5


def test_fastapi_dependency_enforces_429_envelope_and_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)
    monkeypatch.setattr(core_config.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(core_config.settings, "ai_ask_rpm", 2)

    app = _build_test_app(scope="ai_ask", rpm_attr="ai_ask_rpm", limiter=limiter)
    with TestClient(app) as client:
        assert client.post("/limited").status_code == 200
        assert client.post("/limited").status_code == 200

        blocked = client.post("/limited")
        assert blocked.status_code == 429, blocked.text
        assert "Retry-After" in blocked.headers
        assert int(blocked.headers["Retry-After"]) == 30

        body = blocked.json()
        assert body["error"]["code"] == "RATE_LIMITED"
        assert body["error"]["request_id"]
        assert body["error"]["details"][0]["scope"] == "ai_ask"

        # 推进 30 秒后自动恢复 1 次额度
        clock.advance(30.0)
        assert client.post("/limited").status_code == 200


def test_fastapi_dependency_separates_authenticated_users_on_same_ip(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)
    monkeypatch.setattr(core_config.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(core_config.settings, "ai_plan_rpm", 1)

    app = _build_test_app(
        scope="ai_plan",
        rpm_attr="ai_plan_rpm",
        limiter=limiter,
        db_session=db_session,
    )
    with TestClient(app) as client:
        assert client.post("/limited", headers=user_headers).status_code == 200
        assert client.post("/limited", headers=user_headers).status_code == 429
        # 同 IP 下另一位登录用户与匿名访客各自独立计桶，不受 user-a 耗尽影响
        assert client.post("/limited", headers=admin_headers).status_code == 200
        assert client.post("/limited", headers=admin_headers).status_code == 429
        assert client.post("/limited").status_code == 200
        assert client.post("/limited").status_code == 429
    # 两个登录用户桶 + 一个匿名 IP 桶，共 3 个独立桶
    assert limiter.bucket_count == 3


def test_rate_limit_disabled_allows_all_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)
    monkeypatch.setattr(core_config.settings, "rate_limit_enabled", False)
    monkeypatch.setattr(core_config.settings, "ai_ask_rpm", 1)

    app = _build_test_app(scope="ai_ask", rpm_attr="ai_ask_rpm", limiter=limiter)
    with TestClient(app) as client:
        for _ in range(5):
            assert client.post("/limited").status_code == 200
    assert limiter.bucket_count == 0


def test_reset_rate_limiters_and_missing_client_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_rate_limiters()
    monkeypatch.setattr(core_config.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(core_config.settings, "ai_ask_rpm", 1)

    dep = rate_limit_dep("ai_ask", "ai_ask_rpm")
    # 模拟无 client 信息的 ASGI 请求，确保安全回退 ip:unknown 不崩溃
    request = Request({"type": "http", "method": "POST", "path": "/limited", "headers": []})
    dep(request=request, user=None)
    with pytest.raises(AppError) as exc_info:
        dep(request=request, user=None)
    assert exc_info.value.http_status == 429
    assert exc_info.value.code == "RATE_LIMITED"
    assert get_rate_limiter().bucket_count == 1

    reset_rate_limiters()
    assert get_rate_limiter().bucket_count == 0
    dep(request=request, user=None)


def test_rate_limit_dep_validates_scope_and_rpm_attr() -> None:
    with pytest.raises(ValueError, match="scope"):
        rate_limit_dep("   ", "ai_ask_rpm")
    with pytest.raises(AttributeError, match="non_existent_rpm"):
        rate_limit_dep("ai_ask", "non_existent_rpm")
