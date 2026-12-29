# D-16：基于 docs/api/openapi.yaml 的 Schemathesis 契约模糊测试
"""直接以仓库契约 `docs/api/openapi.yaml` 驱动 Schemathesis 对 FastAPI 应用执行
正向（合法边界）与负向（畸形/越界/损坏请求体）模糊轰炸，验证两条硬底线：

1. 全程 **零未捕获 HTTP 5xx**（不因畸形参数、缺字段、怪异编码或非法类型把服务打崩）；
2. 全部 **4xx 响应严格符合平台统一错误信封**
   `{"error": {"code", "message", "request_id", "details"}}`，
   不得泄漏 FastAPI/Starlette 默认的裸 `{"detail": "..."}`。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import schemathesis
import yaml
from fastapi.testclient import TestClient
from hypothesis import given, settings
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.core.deps import create_access_token
from app.core.ratelimit import reset_rate_limiters
from app.main import create_app
from app.modules.catalog.models import Place, PlaceStatus
from app.modules.catalog.seed import apply_seed, load_seed_places

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT_PATH = REPO_ROOT / "docs" / "api" / "openapi.yaml"
SEED_PATH = REPO_ROOT / "services" / "api" / "app" / "modules" / "catalog" / "seed_data.json"


def _load_openapi_schema() -> Any:
    spec: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    spec["servers"] = [{"url": "/api/v1"}]
    return schemathesis.openapi.from_dict(spec)


_SCHEMA = _load_openapi_schema()


@pytest.fixture(scope="module")
def fuzz_env() -> Iterator[tuple[TestClient, str, str]]:
    """隔离内存 SQLite + 已加载种子库的 FastAPI TestClient，不触碰外部 DB/网络。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    app = create_app()
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    with session_factory() as seed_db:
        apply_seed(seed_db, load_seed_places(SEED_PATH))
        seed_db.commit()
        real_place_id = str(
            seed_db.execute(
                select(Place.id).where(Place.status == PlaceStatus.VERIFIED).limit(1)
            ).scalar_one()
        )

    def _override_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    token = create_access_token(user_id=str(uuid.uuid4()), role="user", username="schemathesis")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, token, real_place_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _assert_valid_error_envelope(resp: Any, *, context: str) -> None:
    assert resp.status_code < 500, (
        f"{context} 返回了未捕获 5xx: {resp.status_code} {resp.text[:300]}"
    )
    if resp.status_code >= 400:
        body = resp.json()
        assert isinstance(body, dict) and set(body) == {"error"}, (
            f"{context} 违背统一错误信封（{resp.status_code}）：{resp.text[:240]}"
        )
        err = body["error"]
        assert isinstance(err, dict)
        assert isinstance(err.get("code"), str) and err["code"]
        assert isinstance(err.get("message"), str) and err["message"]
        assert isinstance(err.get("request_id"), str) and err["request_id"]
        assert isinstance(err.get("details"), list)


def test_starlette_http_exceptions_use_unified_error_envelope(
    fuzz_env: tuple[TestClient, str, str],
) -> None:
    """回归用例：Schemathesis 负向模糊测试抓出的 StarletteHTTPException 裸 detail 泄漏。

    当客户端发来损坏的 multipart/JSON 请求体、不存在路径或不支持 HTTP 方法时，
    服务端也必须返回统一 {"error": {...}} 信封，不能回落成 {"detail": "..."}。
    """
    client, token, real_place_id = fuzz_env
    auth_headers = {"Authorization": f"Bearer {token}"}

    # 1. 非法 UTF-8 字节的 JSON 请求体（触发 FastAPI body 解析 400，此前泄漏裸 detail）
    resp_bad_body = client.post(
        f"/api/v1/places/{real_place_id}/qa",
        content=b"\xff\xfe\x00",
        headers={**auth_headers, "Content-Type": "application/json"},
    )
    assert resp_bad_body.status_code == 400
    _assert_valid_error_envelope(resp_bad_body, context="malformed utf-8 json body")

    # 2. 不存在的 API 路径（404）与不支持的 HTTP 方法（405）
    resp_404 = client.get("/api/v1/definitely-not-a-route")
    assert resp_404.status_code == 404
    _assert_valid_error_envelope(resp_404, context="unknown api route 404")

    resp_405 = client.delete("/api/v1/health")
    assert resp_405.status_code == 405
    _assert_valid_error_envelope(resp_405, context="method not allowed 405")


_CORE_FUZZ_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("GET", "/places"),
    ("GET", "/places/{place_id}"),
    ("POST", "/places/{place_id}/qa"),
    ("GET", "/routes"),
    ("GET", "/routes/{route_id}"),
    ("GET", "/plans"),
    ("POST", "/plans"),
    ("GET", "/plans/{plan_id}"),
)


@pytest.mark.parametrize(("method", "path"), _CORE_FUZZ_ENDPOINTS)
@pytest.mark.parametrize(
    "mode",
    [schemathesis.GenerationMode.POSITIVE, schemathesis.GenerationMode.NEGATIVE],
    ids=["positive", "negative"],
)
def test_schemathesis_openapi_core_endpoints_never_5xx_and_keep_envelope(
    fuzz_env: tuple[TestClient, str, str],
    method: str,
    path: str,
    mode: schemathesis.GenerationMode,
) -> None:
    """按 openapi.yaml 自动生成正向与负向模糊请求轰炸核心端点，断言 0 次 5xx 且信封一致。"""
    client, token, real_place_id = fuzz_env
    operation = _SCHEMA[path][method.lower()]
    strategy = operation.as_strategy(generation_mode=mode)

    @settings(max_examples=12, deadline=None)
    @given(case=strategy)
    def _run(case: schemathesis.Case) -> None:
        reset_rate_limiters()
        if (
            mode == schemathesis.GenerationMode.POSITIVE
            and case.path_parameters
            and "place_id" in case.path_parameters
        ):
            case.path_parameters["place_id"] = real_place_id
        kwargs = case.as_transport_kwargs(headers={"Authorization": f"Bearer {token}"})
        url = kwargs["url"]
        req_kwargs = {k: v for k, v in kwargs.items() if k not in ("method", "url", "cookies")}
        if "data" in req_kwargs and isinstance(req_kwargs["data"], (bytes, str)):
            req_kwargs["content"] = req_kwargs.pop("data")
        resp = client.request(kwargs["method"], url, **req_kwargs)
        _assert_valid_error_envelope(resp, context=f"[{mode.value}] {method} {url}")

    _run()
