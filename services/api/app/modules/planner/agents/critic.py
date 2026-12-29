"""挑刺员（双层高速门禁）：1ms 确定性规则铁闸 + 按需 4.0s AI 体验快审。

规则与短路策略：
1. 第一层确定性铁闸（1ms 必跑）：
   - ±10% 柔性预算容差：`<= budget_total` 通过；`(budget_total, budget_total * 11 // 10]`
     仅记 `severity="warn"`；`> 110%` 记 `severity="error"` 并附替换建议；
   - 白名单校验（`invalid_place`）、重复检查（`duplicate_place`）、单日总时长（停留 + 路途）；
   - 只要第一层出现任何 `severity="error"`，**立即 0ms 短路返回**，跳过 Critic LLM 调用。
2. 第二层 `Critic AI` 文化体验快审（4.0s 短超时，True AI Agent #3）：
   - 仅当第一层零 `error`、启用真实 LLM（或单测注入）、`preference_text` 非空且首轮评审时触发；
   - 超时/降级/非 JSON 仅记录步级降级并按第一层硬规则放行，绝不阻塞已合格路线。
"""

from __future__ import annotations

import json
import math
from typing import Final

from app.adapters.llm import LLMClient
from app.modules.planner.agents.base import (
    Candidate,
    PlanContext,
    build_agent_llm,
    effective_avoid_terms,
    is_avoided_candidate,
    is_usable_llm_result,
    mark_step_degraded,
    parse_llm_json,
    preference_text_of,
    selected_transports,
)
from app.modules.planner.models import DEFAULT_TRANSPORT, AgentName

MAX_LEG_METERS: Final[dict[str, int]] = {"walk": 3000, "bike": 6000}
MAX_LEG_METERS_DEFAULT = 12000
MAX_DAY_MINUTES = 600
BUDGET_TOLERANCE_RATIO: Final[float] = 1.10
CRITIC_TIMEOUT_SECONDS: Final[float] = 4.0


def budget_soft_cap(budget_total: int) -> int:
    """精确整数计算 +10% 柔性预算上限，避免 IEEE-754 浮点乘 1.10 少 1 分截断。"""
    return budget_total * 11 // 10


class CriticAgent:
    """双层高速挑刺官：先跑 1ms 确定性硬规则，合格后按需调用 Critic AI 体验快审。"""

    name = AgentName.CRITIC

    def __init__(self, *, llm: LLMClient | None = None) -> None:
        self._llm = llm

    def run(self, ctx: PlanContext) -> PlanContext:
        allowed_list = ctx.allowed_candidates or ctx.candidates
        by_place = {candidate.place_id: candidate for candidate in (*ctx.candidates, *allowed_list)}
        allowed_ids = {candidate.place_id for candidate in allowed_list}

        issues: list[dict[str, object]] = []
        issues += _whitelist_issues(ctx, allowed_ids)
        issues += _budget_issue(ctx, by_place, allowed_list)
        issues += _duplicate_issues(ctx)
        issues += _distance_issues(ctx, by_place)
        issues += _day_load_issues(ctx)
        if not ctx.schedule:
            issues.append(
                {
                    "rule": "no_schedule",
                    "severity": "warn",
                    "day_index": None,
                    "place_id": None,
                    "message": "一份行程都没排出来，可能是候选点位为空",
                }
            )

        # 第一层有 error → 0ms 极速短路打回，省去无效 LLM 评审等待。
        if has_blocking_error(issues) or not ctx.schedule:
            ctx.issues = issues
            return ctx

        # 第二层：首次通过硬规则且用户有明确自然语言偏好时执行一次 Critic AI 快审。
        # 不能依赖 critic_round == 0：首轮若因超预算在规则层短路，修好预算后的下一轮仍须审体验避雷。
        pref_text = preference_text_of(ctx.preferences)
        if not ctx.ux_reviewed and pref_text:
            ctx.ux_reviewed = True
            ux_issue = self._run_ai_ux_review(ctx, pref_text, by_place)
            if ux_issue is not None:
                issues.append(ux_issue)

        ctx.issues = issues
        return ctx

    def _run_ai_ux_review(
        self,
        ctx: PlanContext,
        pref_text: str,
        by_place: dict[str, Candidate],
    ) -> dict[str, object] | None:
        client = self._llm or build_agent_llm(timeout_seconds=CRITIC_TIMEOUT_SECONDS)
        plan_digest = [
            {
                "day_index": item.get("day_index"),
                "name": item.get("name"),
                "place_id": item.get("place_id"),
                "tags": list(by_place[str(item.get("place_id"))].tags)
                if str(item.get("place_id")) in by_place
                else [],
            }
            for item in ctx.schedule
        ]
        system_prompt = (
            "你是挑剔但建设性的文化旅行体验评审官。审查以下行程是否违背用户避雷要求、"
            "或单日连续安排过多同质场馆导致审美疲劳。禁止输出 Markdown 代码块，仅返回裸 JSON："
            '{"approved":true,"reason":"<=40字","replace_hint":""}'
        )
        user_prompt = json.dumps(
            {
                "preference_text": pref_text,
                "avoid_keywords": ctx.avoid_keywords,
                "schedule": plan_digest,
            },
            ensure_ascii=False,
        )
        result = client.complete(user_prompt, system=system_prompt)
        if not is_usable_llm_result(result):
            if result.degraded:
                mark_step_degraded(ctx, self.name.value, "llm_fallback")
            return None
        parsed = parse_llm_json(result.text)
        if parsed is None or "approved" not in parsed:
            mark_step_degraded(ctx, self.name.value, "llm_fallback")
            return None
        if parsed.get("approved") is True:
            return None

        reason = str(parsed.get("reason") or "体验与用户偏好存在冲突").strip()[:80]
        replace_hint = str(parsed.get("replace_hint") or "").strip()[:120]
        return {
            "rule": "ux_feedback",
            "severity": "error",
            "day_index": None,
            "place_id": None,
            "message": reason,
            "replace_hint": replace_hint,
        }


def has_blocking_error(issues: list[dict[str, object]]) -> bool:
    return any(issue.get("severity") == "error" for issue in issues)


def _price_of(candidate: Candidate | None) -> int:
    if candidate is None:
        return 0
    return candidate.price_max or candidate.price_min or 0


def _leg_duration_of(item: dict[str, object]) -> int:
    raw_leg = item.get("leg_from_prev")
    if isinstance(raw_leg, dict):
        try:
            return max(0, int(str(raw_leg.get("duration_minutes") or 0)))
        except (TypeError, ValueError):
            return 0
    return 0


def _whitelist_issues(ctx: PlanContext, allowed_ids: set[str]) -> list[dict[str, object]]:
    if not allowed_ids:
        return []
    issues: list[dict[str, object]] = []
    for item in ctx.schedule:
        pid = str(item.get("place_id") or "")
        if pid not in allowed_ids:
            issues.append(
                {
                    "rule": "invalid_place",
                    "severity": "error",
                    "day_index": item.get("day_index"),
                    "place_id": pid,
                    "message": f"景点 {item.get('name')} 不在核实候选白名单内",
                }
            )
    return issues


def _budget_issue(
    ctx: PlanContext,
    by_place: dict[str, Candidate],
    allowed_list: list[Candidate],
) -> list[dict[str, object]]:
    """±10% 柔性预算容差：100%~110% 仅 warn 不误杀，>110% 报错并给出低价替换建议。"""
    total = sum(
        _price_of(by_place.get(str(item["place_id"]))) * ctx.people for item in ctx.schedule
    )
    if total <= ctx.budget_total:
        return []

    soft_cap = budget_soft_cap(ctx.budget_total)
    if total <= soft_cap:
        return [
            {
                "rule": "budget_soft_warn",
                "severity": "warn",
                "day_index": None,
                "place_id": None,
                "message": (
                    f"估算总花费 {total} 分，略超预算 {ctx.budget_total} 分（在 +10% 容差内）"
                ),
            }
        ]

    used_ids = {str(item["place_id"]) for item in ctx.schedule}
    priciest = max(
        ctx.schedule,
        key=lambda item: _price_of(by_place.get(str(item["place_id"]))),
        default=None,
    )
    avoid_terms = effective_avoid_terms(ctx)
    cheaper_alt = next(
        (
            cand
            for cand in sorted(
                allowed_list,
                key=lambda c: (
                    is_avoided_candidate(c, avoid_terms),
                    _price_of(c),
                    c.name,
                    c.place_id,
                ),
            )
            if cand.place_id not in used_ids
        ),
        None,
    )
    hint = ""
    if priciest is not None and cheaper_alt is not None:
        hint = (
            f"建议将 {priciest['name']} 替换为低价/免费点位 "
            f"{cheaper_alt.name}（id={cheaper_alt.place_id}）"
        )
    return [
        {
            "rule": "over_budget",
            "severity": "error",
            "day_index": priciest.get("day_index") if priciest else None,
            "place_id": priciest.get("place_id") if priciest else None,
            "message": (
                f"估算总花费 {total} 分，超出预算 {ctx.budget_total} 分的 10% 上限（{soft_cap} 分）"
            ),
            "replace_hint": hint,
        }
    ]


def _duplicate_issues(ctx: PlanContext) -> list[dict[str, object]]:
    seen: dict[str, int] = {}
    issues: list[dict[str, object]] = []
    for item in ctx.schedule:
        place_id = str(item["place_id"])
        seen[place_id] = seen.get(place_id, 0) + 1
        if seen[place_id] == 2:
            issues.append(
                {
                    "rule": "duplicate_place",
                    "severity": "error",
                    "day_index": item["day_index"],
                    "place_id": place_id,
                    "message": f"地点 {item['name']} 被排了不止一次",
                }
            )
    return issues


def _distance_issues(ctx: PlanContext, by_place: dict[str, Candidate]) -> list[dict[str, object]]:
    modes = selected_transports(ctx.preferences) or (DEFAULT_TRANSPORT,)
    threshold = max(MAX_LEG_METERS.get(mode, MAX_LEG_METERS_DEFAULT) for mode in modes)
    issues: list[dict[str, object]] = []
    previous: dict[str, object] | None = None
    for item in ctx.schedule:
        if previous is not None and previous["day_index"] == item["day_index"]:
            start = by_place.get(str(previous["place_id"]))
            end = by_place.get(str(item["place_id"]))
            meters = _leg_meters(start, end)
            if meters is not None and meters > threshold:
                issues.append(
                    {
                        "rule": "too_far",
                        "severity": "warn",
                        "day_index": item["day_index"],
                        "place_id": item["place_id"],
                        "message": f"与上一站相距约 {meters} 米，超过 {threshold} 米",
                    }
                )
        previous = item
    return issues


def _day_load_issues(ctx: PlanContext) -> list[dict[str, object]]:
    """按天累加景点停留 + 路途耗时，超过上限记 error。"""
    totals: dict[int, int] = {}
    for item in ctx.schedule:
        day = int(str(item["day_index"]))
        totals[day] = totals.get(day, 0) + int(str(item["stay_minutes"])) + _leg_duration_of(item)
    return [
        {
            "rule": "day_overload",
            "severity": "error",
            "day_index": day,
            "place_id": None,
            "message": (
                f"第 {day} 天总耗时（含路途）{minutes} 分钟，超过上限 {MAX_DAY_MINUTES} 分钟"
            ),
        }
        for day, minutes in sorted(totals.items())
        if minutes > MAX_DAY_MINUTES
    ]


def _leg_meters(start: Candidate | None, end: Candidate | None) -> int | None:
    if start is None or end is None:
        return None
    if start.lat is None or start.lon is None or end.lat is None or end.lon is None:
        return None
    return int(round(_haversine(start.lat, start.lon, end.lat, end.lon)))


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1.0, max(0.0, a))))
