"""V102-D02：行程公开分享双端点（REQ-09）+ Agent 步骤实时落库（REQ-10）。"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.core.deps import create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLog
from app.modules.planner.agents.base import Candidate, PlanContext
from app.modules.planner.models import (
    AgentName,
    AgentStep,
    AgentStepStatus,
    PlannerIdempotencyResponse,
    PlanState,
)
from app.modules.planner.orchestrator import Orchestrator
from app.modules.planner.service import PlannerService
from app.modules.planner.worker import claim_and_run

API = "/api/v1/plans"


@pytest.fixture()
def session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def _client(session_factory: sessionmaker[Session]) -> TestClient:
    def override_get_db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def _headers(user_id: uuid.UUID | None = None) -> dict[str, str]:
    uid = user_id or uuid.uuid4()
    token = create_access_token(user_id=str(uid), username="traveler", role="user")
    return {"Authorization": f"Bearer {token}"}


def _candidates(_ctx: PlanContext) -> list[Candidate]:
    return [
        Candidate(place_id=str(uuid.uuid4()), name="岳麓书院", lat=28.186, lon=112.951),
        Candidate(place_id=str(uuid.uuid4()), name="橘子洲", lat=28.191, lon=112.963),
    ]


def _create_plan(client: TestClient, headers: dict[str, str]) -> dict:
    resp = client.post(
        API,
        json={"city": "changsha", "days": 1, "people": 2, "budget_total": 80000},
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()


def test_share_plan_permissions_state_and_public_readonly(
    session_factory: sessionmaker[Session],
) -> None:
    """未就绪 409、他人 403、READY 幂等签发、公开免登录 200 脱敏、删除与无效 token 404。"""
    owner_headers = _headers()
    other_headers = _headers()
    with _client(session_factory) as client:
        created = _create_plan(client, owner_headers)
        plan_id = created["id"]

        # 匿名 401
        assert (
            client.post(
                f"{API}/{plan_id}/share", headers={"Idempotency-Key": str(uuid.uuid4())}
            ).status_code
            == 401
        )
        # 他人 403
        assert (
            client.post(
                f"{API}/{plan_id}/share",
                headers={**other_headers, "Idempotency-Key": str(uuid.uuid4())},
            ).status_code
            == 403
        )
        # GENERATING 状态 -> 409 PLAN_NOT_READY
        unready = client.post(
            f"{API}/{plan_id}/share",
            headers={**owner_headers, "Idempotency-Key": str(uuid.uuid4())},
        )
        assert unready.status_code == 409, unready.text
        assert unready.json()["error"]["code"] == "PLAN_NOT_READY"

        # worker 跑完使其进入 READY
        with session_factory() as worker_db:
            assert claim_and_run(worker_db, place_source=_candidates)

        # 首次签发 + 二次幂等返回同一令牌，只记一条 plan.share 审计
        first = client.post(
            f"{API}/{plan_id}/share",
            headers={**owner_headers, "Idempotency-Key": str(uuid.uuid4())},
        )
        assert first.status_code == 200, first.text
        share_body = first.json()
        token = share_body["share_token"]
        assert 16 <= len(token) <= 64
        assert share_body["share_path"] == f"/plans/shared/{token}"

        second = client.post(
            f"{API}/{plan_id}/share",
            headers={**owner_headers, "Idempotency-Key": str(uuid.uuid4())},
        )
        assert second.status_code == 200
        assert second.json() == share_body

        with session_factory() as db:
            logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "plan.share")))
            assert len(logs) == 1

        # 匿名访问公开只读分享链接：200 且严格脱敏
        shared = client.get(f"{API}/shared/{token}")
        assert shared.status_code == 200, shared.text
        data = shared.json()
        assert data["city"] == "changsha"
        assert data["days"] == 1
        assert data["people"] == 2
        assert data["budget_total"] == 80000
        assert "cost" in data and "days_plan" in data and data["created_at"]
        assert len(data["days_plan"]) == 1
        for secret_key in ("id", "user_id", "run_id", "share_token", "steps", "preferences"):
            assert secret_key not in data

        # 无效或过短 token -> 404（非 422）
        assert client.get(f"{API}/shared/short").status_code == 404
        assert client.get(f"{API}/shared/{'x' * 32}").status_code == 404

        # 删除行程后，原分享链接立刻失效（404）
        assert client.delete(f"{API}/{plan_id}", headers=owner_headers).status_code == 204
        assert client.get(f"{API}/shared/{token}").status_code == 404


def test_worker_persists_agent_steps_live_per_step(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """execute_job 每完成一步即落库并提交，另一个独立会话在运行中途即可查到已完成步骤。"""
    with _client(session_factory) as client:
        _create_plan(client, _headers())

    observed_counts: list[int] = []
    original_renew = PlannerService.renew_lease

    def spy_renew(self: PlannerService, job, *, now=None) -> None:
        original_renew(self, job, now=now)
        # 用全新独立会话验证步骤在当前步骤结束后已真实提交可见
        with session_factory() as observer_db:
            steps = list(
                observer_db.scalars(
                    select(AgentStep)
                    .where(AgentStep.run_id == job.run_id)
                    .order_by(AgentStep.step_index)
                )
            )
            observed_counts.append(len(steps))

    monkeypatch.setattr(PlannerService, "renew_lease", spy_renew)

    with session_factory() as worker_db:
        assert claim_and_run(worker_db, place_source=_candidates)

    assert observed_counts == [1, 2, 3, 4], "每完成一个 Agent 必须实时提交一条 AgentStep"
    with session_factory() as check_db:
        rows = list(check_db.scalars(select(AgentStep).order_by(AgentStep.step_index)))
        assert [row.step_index for row in rows] == [0, 1, 2, 3]
        assert [row.agent for row in rows] == [
            AgentName.RESEARCHER,
            AgentName.PLANNER,
            AgentName.CRITIC,
            AgentName.VERIFIER,
        ]
        assert all(row.status == AgentStepStatus.DONE for row in rows)


def test_run_agents_persists_failed_tail_step_without_breaking_outer_tx(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """某步抛异常时只补写失败尾步且不撞唯一索引；无 on_step 回调时不擅自 commit 外层事务。"""
    with _client(session_factory) as client:
        created = _create_plan(client, _headers())
    plan_id = uuid.UUID(created["id"])

    from app.modules.planner.agents.planner import PlannerAgent

    def boom(self: PlannerAgent, ctx: PlanContext) -> PlanContext:
        raise RuntimeError("mock planner crash")

    monkeypatch.setattr(PlannerAgent, "run", boom)

    with session_factory() as db:
        service = PlannerService(db)
        itinerary = service.repo.get_itinerary(plan_id)
        assert itinerary is not None
        run = service.repo.latest_run(itinerary.id)
        assert run is not None
        result = service.run_agents(itinerary, run, place_source=_candidates)
        assert not result.ok
        assert itinerary.state == PlanState.FAILED

        in_tx = list(
            db.scalars(
                select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.step_index)
            )
        )
        assert [(s.step_index, s.agent, s.status) for s in in_tx] == [
            (0, AgentName.RESEARCHER, AgentStepStatus.DONE),
            (1, AgentName.PLANNER, AgentStepStatus.FAILED),
        ]
        # 外层回滚后，独立会话看不到任何步骤——证明同步调用未提前 commit
        db.rollback()

    with session_factory() as observer_db:
        assert list(observer_db.scalars(select(AgentStep))) == []
        _ = Orchestrator  # 仅保引用清晰


def test_share_plan_idempotency_replay_conflict_and_ttl_purge(
    session_factory: sessionmaker[Session],
) -> None:
    """PR #203 跟进 #2/#3/#5：share 绑定幂等键（同键重放/换行程 409/24h 过期清理/纯空白 422）。"""
    owner_headers = _headers()
    with _client(session_factory) as client:
        plan_a = _create_plan(client, owner_headers)["id"]
        plan_b = _create_plan(client, owner_headers)["id"]

        # 两个行程均进入 READY
        with session_factory() as worker_db:
            assert claim_and_run(worker_db, place_source=_candidates)
            assert claim_and_run(worker_db, place_source=_candidates)

        # 纯空白 Idempotency-Key -> 422
        blank = client.post(
            f"{API}/{plan_a}/share",
            headers={**owner_headers, "Idempotency-Key": "        "},
        )
        assert blank.status_code == 422
        assert blank.json()["error"]["details"][0]["field"] == "Idempotency-Key"

        shared_key = str(uuid.uuid4())
        first = client.post(
            f"{API}/{plan_a}/share",
            headers={**owner_headers, "Idempotency-Key": shared_key},
        )
        assert first.status_code == 200, first.text

        # 同 key 同行程重放 -> 200 原样返回且不增审计
        replay = client.post(
            f"{API}/{plan_a}/share",
            headers={**owner_headers, "Idempotency-Key": shared_key},
        )
        assert replay.status_code == 200
        assert replay.json() == first.json()

        # 同 key 换另一个行程 -> 409 IDEMPOTENCY_KEY_REUSED
        conflict = client.post(
            f"{API}/{plan_b}/share",
            headers={**owner_headers, "Idempotency-Key": shared_key},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 校验 created_at 索引存在，并将记录调老至 25 小时前验证 TTL 清理与过期后可重用
        index_names = {idx.name for idx in PlannerIdempotencyResponse.__table__.indexes}
        assert "ix_planner_idempotency_created_at" in index_names

        with session_factory() as db:
            row = db.scalars(
                select(PlannerIdempotencyResponse).where(
                    PlannerIdempotencyResponse.key == shared_key
                )
            ).one()
            row.created_at = datetime.now(UTC) - timedelta(hours=25)
            db.commit()

        # 过期记录在批量清理中应被删除
        with session_factory() as db:
            purged = PlannerService(db).purge_expired_idempotency_responses(ttl_hours=24)
            db.commit()
            assert purged == 1

        # 清理后同一个 key 可干净用于 plan_b
        reused_after_ttl = client.post(
            f"{API}/{plan_b}/share",
            headers={**owner_headers, "Idempotency-Key": shared_key},
        )
        assert reused_after_ttl.status_code == 200, reused_after_ttl.text
        assert reused_after_ttl.json()["share_token"] != first.json()["share_token"]
