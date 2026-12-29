"""把四个岗位按固定顺序串起来，支持 Critic 检出 error 后 ≤2 轮协商重排与终局确定性降价收敛。

硬约束：
1. 顺序固定为 `AGENT_ORDER = (researcher, planner, critic, verifier)`。
2. 即使触发重排循环，**最终 `steps` 严格保持 4 槽位**（耗时累加、摘要与 degraded 更新），
   绝不撞上 `agent_steps` 的 `(run_id, step_index)` 唯一约束（`uq_agent_steps_run_step`）。
3. 终局确定性降价替换必须从 `ctx.allowed_candidates`（全量合法池）选免费/低价未用点位，
   替换后用 `spatial.optimize_day_order` 重算顺序与 `RouteLeg`；仅在确实无更低价点位时
   才保留 `over_budget` error 交由 service 收口 `BUDGET_EXCEEDED`。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from time import perf_counter
from typing import Final

from app.adapters.geo import GeoPoint, get_resilient_map_provider, haversine_meters
from app.modules.planner.agents import (
    Agent,
    Candidate,
    CriticAgent,
    PlaceSource,
    PlanContext,
    PlannerAgent,
    ResearcherAgent,
    VerifierAgent,
)
from app.modules.planner.agents.base import (
    effective_avoid_terms,
    is_avoided_candidate,
    mark_degraded_reason,
    selected_transports,
)
from app.modules.planner.agents.critic import (
    budget_soft_cap,
    has_blocking_error,
)
from app.modules.planner.agents.planner import (
    DEFAULT_DAY_PARTS,
    SLOT_START,
    _day_parts,
    _start_point_with_label,
    _wants_lodging,
)
from app.modules.planner.models import AgentName, AgentStepStatus, Itinerary
from app.modules.planner.spatial import choose_leg_mode, optimize_day_order

AGENT_ORDER: Final[tuple[AgentName, ...]] = (
    AgentName.RESEARCHER,
    AgentName.PLANNER,
    AgentName.CRITIC,
    AgentName.VERIFIER,
)
AGENT_FAILED_CODE = "AGENT_FAILED"
ERROR_PREVIEW_CHARS = 200
MAX_REPLAN_ROUNDS: Final[int] = 2


@dataclass(frozen=True)
class StepRecord:
    """一步的执行结果，字段与 agent_steps 表一一对应（degraded 另存 _plan_meta）。"""

    agent: AgentName
    status: AgentStepStatus
    duration_ms: int
    output_digest: str | None = None
    error: str | None = None
    degraded: bool = False


@dataclass
class RunResult:
    """一次流水线运行的结果：跑没跑通、跑到哪、每一步怎么样。"""

    ok: bool
    context: PlanContext
    steps: list[StepRecord]
    failed_agent: AgentName | None = None
    error_code: str | None = None

    @property
    def failed_step(self) -> StepRecord | None:
        return next((step for step in self.steps if step.status is AgentStepStatus.FAILED), None)

    @property
    def degraded(self) -> bool:
        return (
            any(step.degraded for step in self.steps)
            or self.context.llm_degraded
            or bool(self.context.degraded_reasons)
        )

    @property
    def degraded_reason(self) -> str | None:
        reasons = list(self.context.degraded_reasons)
        if self.context.llm_degraded and "llm_fallback" not in reasons:
            reasons.insert(0, "llm_fallback")
        if not reasons:
            return None
        return "、".join(reasons)


class Orchestrator:
    """顺序执行四个岗位，在 Planner ↔ Critic 间执行最多 2 轮自愈协商重排。"""

    def __init__(
        self,
        *,
        place_source: PlaceSource | None = None,
        agents: Sequence[Agent] | None = None,
        on_step: Callable[[StepRecord], None] | None = None,
        max_replan_rounds: int = MAX_REPLAN_ROUNDS,
    ) -> None:
        if agents is None:
            self.agents: list[Agent] = build_default_agents(place_source)
        else:
            self.agents = list(agents)
        self.on_step = on_step
        self.max_replan_rounds = max(0, max_replan_rounds)
        self._assert_order()

    def _assert_order(self) -> None:
        names = [agent.name for agent in self.agents]
        if names != list(AGENT_ORDER):
            expected = [name.value for name in AGENT_ORDER]
            got = [name.value for name in names]
            raise ValueError(f"Agent 顺序必须严格是 {expected}，收到 {got}")

    def run(self, ctx: PlanContext) -> RunResult:
        researcher, planner, critic, verifier = self.agents
        steps: list[StepRecord] = []

        # 1. Researcher（单次）
        ok, ctx, rec = _exec_agent(researcher, ctx)
        steps.append(rec)
        if not ok:
            return RunResult(
                ok=False,
                context=ctx,
                steps=steps,
                failed_agent=researcher.name,
                error_code=AGENT_FAILED_CODE,
            )
        if self.on_step is not None:
            self.on_step(rec)

        # 2 & 3. Planner ↔ Critic（最多重排 2 轮，合计不超过 3 次排班，槽位累计保持唯一）
        planner_ms = 0
        critic_ms = 0
        planner_digest: str | None = None
        critic_digest: str | None = None
        planner_degraded = False
        critic_degraded = False

        for round_idx in range(self.max_replan_rounds + 1):
            ctx.critic_round = round_idx
            ok, ctx, p_rec = _exec_agent(planner, ctx)
            planner_ms += p_rec.duration_ms
            planner_digest = p_rec.output_digest
            planner_degraded = planner_degraded or p_rec.degraded
            if not ok:
                steps.append(
                    StepRecord(
                        agent=planner.name,
                        status=AgentStepStatus.FAILED,
                        duration_ms=planner_ms,
                        output_digest=planner_digest,
                        error=p_rec.error,
                        degraded=planner_degraded,
                    )
                )
                return RunResult(
                    ok=False,
                    context=ctx,
                    steps=steps,
                    failed_agent=planner.name,
                    error_code=AGENT_FAILED_CODE,
                )

            ok, ctx, c_rec = _exec_agent(critic, ctx)
            critic_ms += c_rec.duration_ms
            critic_digest = c_rec.output_digest
            critic_degraded = critic_degraded or c_rec.degraded
            if not ok:
                # 若 planner 尚未落盘，先补记 planner 再记失败的 critic
                steps.append(
                    StepRecord(
                        agent=planner.name,
                        status=AgentStepStatus.DONE,
                        duration_ms=planner_ms,
                        output_digest=planner_digest,
                        degraded=planner_degraded,
                    )
                )
                steps.append(
                    StepRecord(
                        agent=critic.name,
                        status=AgentStepStatus.FAILED,
                        duration_ms=critic_ms,
                        output_digest=critic_digest,
                        error=c_rec.error,
                        degraded=critic_degraded,
                    )
                )
                return RunResult(
                    ok=False,
                    context=ctx,
                    steps=steps,
                    failed_agent=critic.name,
                    error_code=AGENT_FAILED_CODE,
                )

            blocking_errors = [issue for issue in ctx.issues if issue.get("severity") == "error"]
            if not blocking_errors:
                break
            if round_idx < self.max_replan_rounds:
                ctx.critic_feedback = blocking_errors
                continue

            # 达到重排上限后仍有超预算 error：触发终局确定性降价替换收敛铁闸。
            if any(issue.get("rule") == "over_budget" for issue in blocking_errors):
                swapped = _deterministic_budget_converge(ctx)
                if swapped:
                    ctx.critic_round = round_idx + 1
                    ok, ctx, c_rec = _exec_agent(critic, ctx)
                    critic_ms += c_rec.duration_ms
                    critic_digest = c_rec.output_digest
                    critic_degraded = critic_degraded or c_rec.degraded
                    if not ok:
                        steps.append(
                            StepRecord(
                                agent=planner.name,
                                status=AgentStepStatus.DONE,
                                duration_ms=planner_ms,
                                output_digest=planner_digest,
                                degraded=planner_degraded,
                            )
                        )
                        steps.append(
                            StepRecord(
                                agent=critic.name,
                                status=AgentStepStatus.FAILED,
                                duration_ms=critic_ms,
                                output_digest=critic_digest,
                                error=c_rec.error,
                                degraded=critic_degraded,
                            )
                        )
                        return RunResult(
                            ok=False,
                            context=ctx,
                            steps=steps,
                            failed_agent=critic.name,
                            error_code=AGENT_FAILED_CODE,
                        )
            break

        planner_record = StepRecord(
            agent=planner.name,
            status=AgentStepStatus.DONE,
            duration_ms=planner_ms,
            output_digest=planner_digest,
            degraded=planner_degraded,
        )
        steps.append(planner_record)
        if self.on_step is not None:
            self.on_step(planner_record)

        critic_record = StepRecord(
            agent=critic.name,
            status=AgentStepStatus.DONE,
            duration_ms=critic_ms,
            output_digest=critic_digest,
            degraded=critic_degraded,
        )
        steps.append(critic_record)
        if self.on_step is not None:
            self.on_step(critic_record)

        # 4. Verifier（纯代码溯源铁闸）
        ok, ctx, v_rec = _exec_agent(verifier, ctx)
        steps.append(v_rec)
        if not ok:
            return RunResult(
                ok=False,
                context=ctx,
                steps=steps,
                failed_agent=verifier.name,
                error_code=AGENT_FAILED_CODE,
            )
        if self.on_step is not None:
            self.on_step(v_rec)

        return RunResult(ok=True, context=ctx, steps=steps)


def _exec_agent(agent: Agent, ctx: PlanContext) -> tuple[bool, PlanContext, StepRecord]:
    started = perf_counter()
    was_global_degraded = ctx.llm_degraded
    try:
        ctx = agent.run(ctx)
    except Exception as exc:  # noqa: BLE001
        flipped = (not was_global_degraded) and ctx.llm_degraded
        return (
            False,
            ctx,
            StepRecord(
                agent=agent.name,
                status=AgentStepStatus.FAILED,
                duration_ms=_elapsed_ms(started),
                error=f"{type(exc).__name__}: {exc}"[:ERROR_PREVIEW_CHARS],
                degraded=bool(ctx.step_degraded.get(agent.name.value, False) or flipped),
            ),
        )
    flipped = (not was_global_degraded) and ctx.llm_degraded
    return (
        True,
        ctx,
        StepRecord(
            agent=agent.name,
            status=AgentStepStatus.DONE,
            duration_ms=_elapsed_ms(started),
            output_digest=context_digest(ctx),
            degraded=bool(ctx.step_degraded.get(agent.name.value, False) or flipped),
        ),
    )


def _price_of(candidate: Candidate | None) -> int:
    if candidate is None:
        return 0
    return candidate.price_max or candidate.price_min or 0


def _deterministic_budget_converge(ctx: PlanContext) -> bool:
    """终局确定性降价替换收敛：仅从全量 `allowed_candidates` 挑低价/免费未用点替换高价站。"""
    allowed = ctx.allowed_candidates or ctx.candidates
    if not allowed or not ctx.schedule:
        return False
    by_id = {c.place_id: c for c in allowed}
    soft_cap = budget_soft_cap(ctx.budget_total)
    used_ids = {str(item["place_id"]) for item in ctx.schedule}
    avoid_terms = effective_avoid_terms(ctx)
    unused = sorted(
        (c for c in allowed if c.place_id not in used_ids),
        key=lambda c: (is_avoided_candidate(c, avoid_terms), _price_of(c), c.name, c.place_id),
    )
    if not unused:
        return False

    swapped_days: set[int] = set()
    working = [dict(item) for item in ctx.schedule]
    current_total = sum(
        _price_of(by_id.get(str(item["place_id"]))) * ctx.people for item in working
    )

    for cheaper in unused:
        if current_total <= soft_cap:
            break
        # 每次挑当前日程里单价最高的站点替换
        priciest_idx = max(
            range(len(working)),
            key=lambda i: _price_of(by_id.get(str(working[i]["place_id"]))),
        )
        old_cand = by_id.get(str(working[priciest_idx]["place_id"]))
        old_price = _price_of(old_cand)
        new_price = _price_of(cheaper)
        if new_price >= old_price:
            break
        day_idx = int(str(working[priciest_idx]["day_index"]))
        working[priciest_idx] = {
            **working[priciest_idx],
            "place_id": cheaper.place_id,
            "name": cheaper.name,
            "stay_minutes": cheaper.stay_minutes,
        }
        working[priciest_idx].pop("reason", None)
        current_total -= (old_price - new_price) * ctx.people
        swapped_days.add(day_idx)

    if not swapped_days:
        return False

    # 仅重算被替换日期的 2-opt 顺路顺序与 RouteLeg
    map_provider = get_resilient_map_provider()
    transports = selected_transports(ctx.preferences) or ("walk",)
    parts = _day_parts(ctx.preferences.get("day_parts"), lodging=_wants_lodging(ctx.preferences))
    if not parts:
        parts = DEFAULT_DAY_PARTS
    start_with_label = _start_point_with_label(ctx.preferences)

    by_day: dict[int, list[dict[str, object]]] = {}
    for item in working:
        by_day.setdefault(int(str(item["day_index"])), []).append(item)

    rebuilt: list[dict[str, object]] = []
    for day_idx in sorted(by_day):
        day_items = by_day[day_idx]
        if day_idx not in swapped_days:
            rebuilt.extend(day_items)
            continue
        reason_map = {
            str(it["place_id"]): str(it["reason"]) for it in day_items if it.get("reason")
        }
        day_cands = [by_id[str(it["place_id"])] for it in day_items if str(it["place_id"]) in by_id]
        anchor = (
            (start_with_label[0], start_with_label[1])
            if day_idx == 1 and start_with_label is not None
            else None
        )
        ordered = optimize_day_order(day_cands, anchor=anchor)
        prev_pt: GeoPoint | None = GeoPoint(lat=anchor[0], lon=anchor[1]) if anchor else None
        prev_name: str | None = start_with_label[2] if anchor and start_with_label else None
        for order, cand in enumerate(ordered, start=1):
            curr_pt = (
                GeoPoint(lat=cand.lat, lon=cand.lon)
                if cand.lat is not None and cand.lon is not None
                else None
            )
            leg = None
            if prev_pt is not None and curr_pt is not None and prev_name is not None:
                mode = choose_leg_mode(
                    haversine_meters(prev_pt.lat, prev_pt.lon, curr_pt.lat, curr_pt.lon),
                    transports,
                )
                leg = map_provider.route_leg(
                    prev_pt,
                    curr_pt,
                    origin_name=prev_name,
                    destination_name=cand.name,
                    mode=mode,
                )
                if leg.degraded:
                    mark_degraded_reason(ctx, "map_estimated")
            part = parts[min(order - 1, len(parts) - 1)]
            entry: dict[str, object] = {
                "day_index": day_idx,
                "order": order,
                "part": part,
                "start_time": SLOT_START[part],
                "place_id": cand.place_id,
                "name": cand.name,
                "stay_minutes": cand.stay_minutes,
                "transport": leg.mode if leg is not None else transports[0],
                "leg_from_prev": leg.model_dump(mode="json") if leg is not None else None,
            }
            if cand.place_id in reason_map:
                entry["reason"] = reason_map[cand.place_id]
            rebuilt.append(entry)
            if curr_pt is not None:
                prev_pt = curr_pt
                prev_name = cand.name

    ctx.schedule = rebuilt
    mark_degraded_reason(ctx, "budget_auto_adjusted")
    return True


def build_default_agents(place_source: PlaceSource | None = None) -> list[Agent]:
    return [ResearcherAgent(place_source), PlannerAgent(), CriticAgent(), VerifierAgent()]


def context_from_itinerary(itinerary: Itinerary) -> PlanContext:
    # 剥离内部运行元数据键（如 _plan_meta），防止缓存折线与降级状态污染上下文摘要或提示词。
    preferences = {
        key: value
        for key, value in dict(itinerary.preferences or {}).items()
        if not str(key).startswith("_")
    }
    return PlanContext(
        city=itinerary.city,
        days=itinerary.days,
        people=itinerary.people,
        budget_total=itinerary.budget_total,
        preferences=preferences,
    )


def context_digest(ctx: PlanContext) -> str:
    payload = json.dumps(asdict(ctx), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _elapsed_ms(started: float) -> int:
    return int(round((perf_counter() - started) * 1000))


__all__ = [
    "AGENT_FAILED_CODE",
    "AGENT_ORDER",
    "MAX_REPLAN_ROUNDS",
    "Orchestrator",
    "RunResult",
    "StepRecord",
    "build_default_agents",
    "context_digest",
    "context_from_itinerary",
    "has_blocking_error",
]
