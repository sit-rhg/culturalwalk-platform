"""排班员（True AI Agent #2）：自主选点分天 + spatial.py 确定性顺路铁笼与 RouteLeg 挂载。

流程（三明治规则铁笼）：
1. 前置调用 `build_spatial_skeleton(...)` 生成防跨江空间基准骨架（既提示片区又作保底）；
2. 调用 LLM（短超时 7.0s，紧凑 JSON）结合 `cultural_thesis`、`preference_text` 与
   `critic_feedback` 自主决定每日选点、导语 `intro` 与每站衔接理由 `reason`；
3. 后置四道代码铁闸：
   ① 白名单与跨天去重锁；
   ② 外科手术局部补位（保留 AI 合法选择，仅补缺口）；
   ③ 强制 `spatial.optimize_day_order` 2-opt 顺路校准 + `choose_leg_mode` / `route_leg`；
   ④ 离线/超时/损坏 JSON 全量回退空间基准骨架，记录 `llm_degraded=True`。
"""

from __future__ import annotations

import json
from typing import Final

from app.adapters.geo import (
    GeoPoint,
    MapProvider,
    RouteLeg,
    get_resilient_map_provider,
)
from app.adapters.llm import LLMClient
from app.modules.planner.agents.base import (
    Candidate,
    PlanContext,
    build_agent_llm,
    is_usable_llm_result,
    mark_degraded_reason,
    mark_step_degraded,
    parse_llm_json,
    preference_text_of,
    primary_transport,
    selected_transports,
)
from app.modules.planner.models import AgentName
from app.modules.planner.spatial import (
    SpatialStop,
    build_spatial_skeleton,
    choose_leg_mode,
    optimize_day_order,
)

# 一天能塞几个点，取决于用户选的节奏。数值来自 docs/02 §2.5 的默认建议。
PER_DAY_BY_PACE: Final[dict[str, int]] = {"relaxed": 2, "normal": 3, "packed": 4}
DEFAULT_DAY_PARTS: Final[tuple[str, ...]] = ("morning", "afternoon", "evening")
SLOT_START: Final[dict[str, str]] = {
    "morning": "09:00",
    "afternoon": "14:00",
    "evening": "19:00",
}
LODGING_PART: Final[str] = "evening"
PLANNER_TIMEOUT_SECONDS: Final[float] = 7.0


class PlannerAgent:
    """结合 LLM 自主文化编排与 spatial.py 顺路几何铁闸排出逐日行程。"""

    name = AgentName.PLANNER

    def __init__(
        self,
        *,
        llm: LLMClient | None = None,
        map_provider: MapProvider | None = None,
    ) -> None:
        self._llm = llm
        self._map_provider = map_provider

    def run(self, ctx: PlanContext) -> PlanContext:
        lodging = _wants_lodging(ctx.preferences)
        parts = _day_parts(ctx.preferences.get("day_parts"), lodging=lodging)
        pace_cap = PER_DAY_BY_PACE.get(str(ctx.preferences.get("pace", "normal")), 3)
        per_day = min(pace_cap, len(parts))
        transports = selected_transports(ctx.preferences) or (primary_transport(ctx.preferences),)
        fallback_transport = primary_transport(ctx.preferences)
        start_with_label = _start_point_with_label(ctx.preferences)
        map_provider = self._map_provider or get_resilient_map_provider()

        pool = list(ctx.candidates)
        if not pool:
            ctx.schedule = []
            ctx.day_intros = {}
            return ctx

        # 基准空间骨架：既为 LLM 提供片区提示，也充当零延迟确定性保底备胎。
        baseline_stops = build_spatial_skeleton(
            pool,
            days=ctx.days,
            per_day=per_day,
            transport_modes=transports,
            start_point=start_with_label,
            map_provider=map_provider,
        )
        baseline_by_day = _group_baseline(baseline_stops)

        # 允许白名单覆盖 candidates 与 allowed_candidates（支持 Critic 指定低价点替换）。
        allowed_pool = _merge_allowed(ctx.allowed_candidates, pool)
        allowed_by_id = {item.place_id: item for item in allowed_pool}

        ai_plan = self._invoke_llm(ctx, allowed_pool, baseline_by_day, per_day=per_day)
        if ai_plan is None:
            schedule, intros, map_degraded = _schedule_from_baseline(
                baseline_by_day,
                parts=parts,
                fallback_transport=fallback_transport,
                lodging=lodging,
                thesis=ctx.cultural_thesis,
            )
            ctx.schedule = schedule
            ctx.day_intros = intros
            if map_degraded:
                mark_degraded_reason(ctx, "map_estimated")
            return ctx

        selected_days, ai_intros, ai_reasons = _repair_ai_plan(
            ai_plan,
            allowed_by_id=allowed_by_id,
            baseline_by_day=baseline_by_day,
            days=ctx.days,
            per_day=per_day,
        )
        schedule, intros, map_degraded = _calibrate_and_build_schedule(
            selected_days,
            ai_intros=ai_intros,
            ai_reasons=ai_reasons,
            parts=parts,
            transports=transports,
            fallback_transport=fallback_transport,
            start_with_label=start_with_label,
            map_provider=map_provider,
            lodging=lodging,
            thesis=ctx.cultural_thesis,
        )
        ctx.schedule = schedule
        ctx.day_intros = intros
        if map_degraded:
            mark_degraded_reason(ctx, "map_estimated")
        return ctx

    def _invoke_llm(
        self,
        ctx: PlanContext,
        allowed_pool: list[Candidate],
        baseline_by_day: dict[int, list[SpatialStop]],
        *,
        per_day: int,
    ) -> dict[str, object] | None:
        client = self._llm or build_agent_llm(timeout_seconds=PLANNER_TIMEOUT_SECONDS)
        hints = [
            {
                "id": item.place_id,
                "name": item.name,
                "district": item.district,
                "tags": list(item.tags) or ([item.category] if item.category else []),
                "price_max": item.price_max,
                "stay_minutes": item.stay_minutes,
            }
            for item in allowed_pool[:50]
        ]
        baseline_hint = {
            str(day_idx): [stop.candidate.place_id for stop in stops]
            for day_idx, stops in sorted(baseline_by_day.items())
        }
        system_prompt = (
            "你是长沙文化行程总规划师。请结合文化主线与用户偏好自主决定每天选哪些景点，"
            "注意避免同日反复跨湘江折返。严禁使用候选白名单之外的 place_id，禁止重复选点。"
            "禁止输出 Markdown 代码块，仅返回裸 JSON 对象："
            '{"days":[{"day_index":1,"intro":"20~60字当日文化导语",'
            '"stops":[{"place_id":"...","reason":"15~40字衔接理由"}]}]}'
        )
        user_prompt = json.dumps(
            {
                "city": ctx.city,
                "days": ctx.days,
                "per_day": per_day,
                "people": ctx.people,
                "budget_total_cents": ctx.budget_total,
                "cultural_thesis": ctx.cultural_thesis,
                "avoid_keywords": ctx.avoid_keywords,
                "preference_text": preference_text_of(ctx.preferences),
                "critic_feedback": ctx.critic_feedback,
                "spatial_cluster_hint": baseline_hint,
                "candidates": hints,
            },
            ensure_ascii=False,
        )
        result = client.complete(user_prompt, system=system_prompt)
        if not is_usable_llm_result(result):
            mark_step_degraded(ctx, self.name.value, "llm_fallback")
            return None
        parsed = parse_llm_json(result.text)
        if parsed is None or not isinstance(parsed.get("days"), list):
            mark_step_degraded(ctx, self.name.value, "llm_fallback")
            return None
        return parsed


def _merge_allowed(allowed: list[Candidate], pool: list[Candidate]) -> list[Candidate]:
    merged: list[Candidate] = []
    seen: set[str] = set()
    for item in (*pool, *allowed):
        if item.place_id in seen:
            continue
        seen.add(item.place_id)
        merged.append(item)
    return merged


def _group_baseline(stops: list[SpatialStop]) -> dict[int, list[SpatialStop]]:
    grouped: dict[int, list[SpatialStop]] = {}
    for stop in stops:
        grouped.setdefault(stop.day_index, []).append(stop)
    return grouped


def _repair_ai_plan(
    ai_plan: dict[str, object],
    *,
    allowed_by_id: dict[str, Candidate],
    baseline_by_day: dict[int, list[SpatialStop]],
    days: int,
    per_day: int,
) -> tuple[dict[int, list[Candidate]], dict[int, str], dict[str, str]]:
    """后置白名单剔假 + 去重 + 外科手术局部补位（保留 AI 合法选点与文案）。"""
    selected: dict[int, list[Candidate]] = {day_idx: [] for day_idx in range(1, days + 1)}
    intros: dict[int, str] = {}
    reasons: dict[str, str] = {}
    used_ids: set[str] = set()

    raw_days = ai_plan.get("days")
    if isinstance(raw_days, list):
        for raw_day in raw_days:
            if not isinstance(raw_day, dict):
                continue
            try:
                day_idx = int(str(raw_day.get("day_index")))
            except (TypeError, ValueError):
                continue
            if not 1 <= day_idx <= days:
                continue
            raw_intro = raw_day.get("intro")
            if isinstance(raw_intro, str) and raw_intro.strip():
                intros[day_idx] = raw_intro.strip()[:120]
            raw_stops = raw_day.get("stops")
            if not isinstance(raw_stops, list):
                continue
            for raw_stop in raw_stops:
                if len(selected[day_idx]) >= per_day:
                    break
                if isinstance(raw_stop, dict):
                    pid = str(raw_stop.get("place_id") or "").strip()
                    raw_reason = raw_stop.get("reason")
                    reason_text = (
                        raw_reason.strip()[:120]
                        if isinstance(raw_reason, str) and raw_reason.strip()
                        else ""
                    )
                else:
                    pid = str(raw_stop).strip()
                    reason_text = ""
                if pid not in allowed_by_id or pid in used_ids:
                    continue
                used_ids.add(pid)
                selected[day_idx].append(allowed_by_id[pid])
                if reason_text:
                    reasons[pid] = reason_text

    # 若 AI 完全没选出任何合法站点，直接回退基准骨架。
    if not any(selected.values()):
        for day_idx, stops in baseline_by_day.items():
            if 1 <= day_idx <= days:
                selected[day_idx] = [stop.candidate for stop in stops[:per_day]]
        return selected, intros, reasons

    # 外科手术局部补位：优先用同日基准簇中尚未使用的候选补足缺口。
    spare_global = [stop.candidate for stops in baseline_by_day.values() for stop in stops]
    for day_idx in range(1, days + 1):
        target_len = min(per_day, len(baseline_by_day.get(day_idx, ())))
        if len(selected[day_idx]) >= target_len:
            continue
        same_cluster = [stop.candidate for stop in baseline_by_day.get(day_idx, ())]
        for candidate in (*same_cluster, *spare_global):
            if len(selected[day_idx]) >= target_len:
                break
            if candidate.place_id in used_ids:
                continue
            used_ids.add(candidate.place_id)
            selected[day_idx].append(candidate)

    return selected, intros, reasons


def _calibrate_and_build_schedule(
    selected_days: dict[int, list[Candidate]],
    *,
    ai_intros: dict[int, str],
    ai_reasons: dict[str, str],
    parts: tuple[str, ...],
    transports: tuple[str, ...],
    fallback_transport: str,
    start_with_label: tuple[float, float, str] | None,
    map_provider: MapProvider,
    lodging: bool,
    thesis: str | None,
) -> tuple[list[dict[str, object]], dict[int, str], bool]:
    schedule: list[dict[str, object]] = []
    intros: dict[int, str] = {}
    map_degraded = False

    for day_idx in sorted(selected_days):
        day_candidates = selected_days[day_idx]
        if not day_candidates:
            continue
        anchor = (
            (start_with_label[0], start_with_label[1])
            if (day_idx == 1 and start_with_label is not None)
            else None
        )
        ordered = optimize_day_order(day_candidates, anchor=anchor)
        names = " → ".join(item.name for item in ordered)
        intros[day_idx] = ai_intros.get(day_idx) or _template_intro(
            day_idx, names, lodging=lodging, thesis=thesis
        )

        prev_point: GeoPoint | None = None
        prev_name: str | None = None
        if anchor is not None and start_with_label is not None:
            prev_point = GeoPoint(lat=anchor[0], lon=anchor[1])
            prev_name = start_with_label[2]

        for order, candidate in enumerate(ordered, start=1):
            leg: RouteLeg | None = None
            curr_point = _geo_point(candidate)
            if prev_point is not None and curr_point is not None and prev_name is not None:
                dist = _approx_dist(prev_point, curr_point)
                mode = choose_leg_mode(dist, transports)
                leg = map_provider.route_leg(
                    prev_point,
                    curr_point,
                    origin_name=prev_name,
                    destination_name=candidate.name,
                    mode=mode,
                )
                if leg.degraded:
                    map_degraded = True
            part = parts[min(order - 1, len(parts) - 1)]
            entry: dict[str, object] = {
                "day_index": day_idx,
                "order": order,
                "part": part,
                "start_time": SLOT_START[part],
                "place_id": candidate.place_id,
                "name": candidate.name,
                "stay_minutes": candidate.stay_minutes,
                "transport": leg.mode if leg is not None else fallback_transport,
                "leg_from_prev": leg.model_dump(mode="json") if leg is not None else None,
            }
            if candidate.place_id in ai_reasons:
                entry["reason"] = ai_reasons[candidate.place_id]
            schedule.append(entry)
            if curr_point is not None:
                prev_point = curr_point
                prev_name = candidate.name

    return schedule, intros, map_degraded


def _schedule_from_baseline(
    baseline_by_day: dict[int, list[SpatialStop]],
    *,
    parts: tuple[str, ...],
    fallback_transport: str,
    lodging: bool,
    thesis: str | None,
) -> tuple[list[dict[str, object]], dict[int, str], bool]:
    schedule: list[dict[str, object]] = []
    intros: dict[int, str] = {}
    map_degraded = False
    for day_idx in sorted(baseline_by_day):
        stops = baseline_by_day[day_idx]
        if not stops:
            continue
        names = " → ".join(stop.candidate.name for stop in stops)
        intros[day_idx] = _template_intro(day_idx, names, lodging=lodging, thesis=thesis)
        for stop in stops:
            if stop.leg_from_prev is not None and stop.leg_from_prev.degraded:
                map_degraded = True
            part = parts[min(stop.order - 1, len(parts) - 1)]
            schedule.append(
                {
                    "day_index": stop.day_index,
                    "order": stop.order,
                    "part": part,
                    "start_time": SLOT_START[part],
                    "place_id": stop.candidate.place_id,
                    "name": stop.candidate.name,
                    "stay_minutes": stop.candidate.stay_minutes,
                    "transport": (
                        stop.leg_from_prev.mode
                        if stop.leg_from_prev is not None
                        else fallback_transport
                    ),
                    "leg_from_prev": (
                        stop.leg_from_prev.model_dump(mode="json")
                        if stop.leg_from_prev is not None
                        else None
                    ),
                }
            )
    return schedule, intros, map_degraded


def _template_intro(day_idx: int, names: str, *, lodging: bool, thesis: str | None) -> str:
    suffix = "（含住宿）" if lodging else ""
    if thesis:
        return f"第 {day_idx} 天{suffix} · {thesis}：{names}"[:120]
    return f"第 {day_idx} 天{suffix}：{names}"[:120]


def _geo_point(candidate: Candidate) -> GeoPoint | None:
    if candidate.lat is None or candidate.lon is None:
        return None
    try:
        return GeoPoint(lat=candidate.lat, lon=candidate.lon)
    except ValueError:
        return None


def _approx_dist(origin: GeoPoint, dest: GeoPoint) -> float:
    from app.adapters.geo import haversine_meters

    return haversine_meters(origin.lat, origin.lon, dest.lat, dest.lon)


def _day_parts(raw: object, *, lodging: bool = False) -> tuple[str, ...]:
    without_lodging = tuple(part for part in DEFAULT_DAY_PARTS if part != LODGING_PART)
    if isinstance(raw, list):
        wanted = [str(part) for part in raw if str(part) in SLOT_START]
        if wanted:
            parts = tuple(sorted(wanted, key=DEFAULT_DAY_PARTS.index))
            if lodging:
                parts = tuple(part for part in parts if part != LODGING_PART)
            return parts or without_lodging
    if lodging:
        return without_lodging
    return DEFAULT_DAY_PARTS


def _wants_lodging(preferences: dict[str, object]) -> bool:
    return preferences.get("include_lodging") is True


def _start_point_with_label(preferences: dict[str, object]) -> tuple[float, float, str] | None:
    raw = preferences.get("start_point")
    if not isinstance(raw, dict):
        return None
    lat, lon = raw.get("lat"), raw.get("lon")
    if isinstance(lat, bool) or isinstance(lon, bool):
        return None
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        label = str(raw.get("label") or "").strip() or "出发地"
        return float(lat), float(lon), label
    return None
