"""共享测试夹具：内存 SQLite + 覆盖 get_db + 现成的 token。

约定：
- 每个用例一套干净的表（sqlite 内存 + StaticPool，同一个连接）。
- 需要登录的用例直接用 admin_headers / user_headers，不要在用例里手搓 JWT。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

# 必须在导入 app.core.config / app.main 之前锁死外部 Provider 为离线假桩，
# 避免本机 services/api/.env 配了真实 DeepSeek/高德 Key 时跑 pytest 误烧额度或破坏确定性断言。
# 如确需跑真外部联调单测，可显式设置环境变量 CW_TEST_ALLOW_LIVE_PROVIDERS=1 放行。
if os.environ.get("CW_TEST_ALLOW_LIVE_PROVIDERS") != "1":
    os.environ["LLM_PROVIDER"] = "fake"
    os.environ["LLM_BASE_URL"] = ""
    os.environ["LLM_API_KEY"] = ""
    os.environ["LLM_MODEL"] = ""
    os.environ["MAP_PROVIDER"] = "fake"
    os.environ["MAP_API_KEY"] = ""
    os.environ["MAP_DATUM_VERIFIED"] = "false"

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.adapters.geo import clear_shared_map_cache
from app.core.db import Base, get_db
from app.core.deps import create_access_token
from app.core.ratelimit import reset_rate_limiters
from app.main import app

# 触发所有模型 import，create_all 才看得见它们
from app.modules.audit import models as _audit_models  # noqa: F401
from app.modules.identity import models as _identity_models  # noqa: F401
from app.modules.identity.models import ROLE_ADMIN, ROLE_USER, STATUS_ACTIVE, User
from app.modules.identity.service import hash_password

ADMIN_ID = "11111111-1111-1111-1111-111111111111"
EDITOR_ID = "33333333-3333-3333-3333-333333333333"
USER_ID = "22222222-2222-2222-2222-222222222222"

# argon2 摘要只算一次：夹具要种真账号，每次重算白等 50ms × 用例数
_FIXTURE_PASSWORD_HASH = hash_password("password123")


def _seed_users(session: Session) -> None:
    """/users/me 要求库里真有这一行且 status=active，所以固定令牌不能再是幽灵身份。"""
    session.add_all(
        [
            User(
                id=uuid.UUID(ADMIN_ID),
                username="boss",
                password_hash=_FIXTURE_PASSWORD_HASH,
                role=ROLE_ADMIN,
                status=STATUS_ACTIVE,
            ),
            User(
                id=uuid.UUID(USER_ID),
                username="xiaoming",
                password_hash=_FIXTURE_PASSWORD_HASH,
                role=ROLE_USER,
                status=STATUS_ACTIVE,
            ),
        ]
    )
    session.commit()


@pytest.fixture(autouse=True)
def _isolate_rate_limiters() -> Iterator[None]:
    """每个用例独立重置内存令牌桶，避免跨用例触发 429 串扰。"""
    reset_rate_limiters()
    yield
    reset_rate_limiters()


@pytest.fixture(autouse=True)
def _isolate_map_cache() -> Iterator[None]:
    """每个用例独立清空进程级共享地图 Provider 缓存，防止开启真高德时跨用例串缓存。"""
    clear_shared_map_cache()
    yield
    clear_shared_map_cache()


@pytest.fixture()
def db_session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        _seed_users(session)
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture()
def client(db_session: Session) -> Iterator[TestClient]:
    """覆盖 get_db，但要复刻生产的两件事：request.state.db 供中间件提交、
    请求结束后回滚残留事务。不设 state.db 时 commit_session 永远拿不到会话，
    「响应前提交」这条路径在测试里等于没被覆盖。"""

    def _override(request: Request) -> Iterator[Session]:
        request.state.db = db_session
        yield db_session
        if db_session.in_transaction():
            db_session.rollback()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _headers(
    *, user_id: str, username: str, role: str, session_id: str | None = None
) -> dict[str, str]:
    token = create_access_token(
        user_id=user_id, username=username, role=role, session_id=session_id
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def admin_headers() -> dict[str, str]:
    return _headers(user_id=ADMIN_ID, username="boss", role="admin")


@pytest.fixture()
def editor_headers() -> dict[str, str]:
    return _headers(user_id=EDITOR_ID, username="editor", role="editor")


@pytest.fixture()
def user_headers() -> dict[str, str]:
    return _headers(user_id=USER_ID, username="xiaoming", role="user")
