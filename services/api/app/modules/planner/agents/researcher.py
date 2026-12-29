"""调研员（True AI Agent #1）：前置硬过滤围栏 → 紧凑 JSON 文化意图调研 → 后置白名单锁。

不再提前按 `days * 4` 截死候选池：全量合法点写入 `ctx.allowed_candidates`，
最多取 50 张紧凑卡片交给 LLM 解析时间线与避雷意图；无真实 LLM、超时或返回损坏时
0ms 回退确定性候选池，确保整单零崩溃。
"""

from __future__ import annotations

import json
from typing import Final

from app.adapters.llm import LLMClient
from app.modules.planner.agents.base import (
    Candidate,
    PlaceSource,
    PlanContext,
    build_agent_llm,
    effective_avoid_terms,
    filter_avoided_candidates,
    is_avoided_candidate,
    is_usable_llm_result,
    mark_step_degraded,
    parse_llm_json,
    preference_text_of,
)
from app.modules.planner.models import AgentName

# 一天至少/默认纳入精选池的候选上限（保留弹性空间给 Planner 选点）
MIN_SHORTLIST_PER_DAY: Final[int] = 4
MIN_SHORTLIST_TOTAL: Final[int] = 8
MAX_LLM_CARDS: Final[int] = 50
RESEARCHER_TIMEOUT_SECONDS: Final[float] = 5.0


class ResearcherAgent:
    """取全量已核验候选点位，并按需调用 LLM 做文化意图调研与候选精选。"""

    name = AgentName.RESEARCHER

    def __init__(
        self,
        place_source: PlaceSource | None = None,
        *,
        llm: LLMClient | None = None,
    ) -> None:
        self._place_source = place_source or _empty_source
        self._llm = llm

    def run(self, ctx: PlanContext) -> PlanContext:
        raw = self._place_source(ctx)
        # 全量保序去重写入 allowed_candidates，严禁提前截断破坏 AI 调研与终局降价替换。
        allowed = _dedupe(raw)
        ctx.allowed_candidates = list(allowed)
        if not allowed:
            ctx.candidates = []
            return ctx

        target_pool = min(len(allowed), max(ctx.days * MIN_SHORTLIST_PER_DAY, MIN_SHORTLIST_TOTAL))
        min_required = min(len(allowed), max(1, ctx.days))
        pref_text = preference_text_of(ctx.preferences)
        pre_avoid = effective_avoid_terms(ctx)
        clean_allowed = filter_avoided_candidates(allowed, pre_avoid, min_keep=min_required)

        should_call_llm = (
            self._llm is not None or bool(pref_text) or len(clean_allowed) > target_pool
        )
        if not should_call_llm:
            ctx.candidates = clean_allowed[:target_pool]
            return ctx

        client = self._llm or build_agent_llm(timeout_seconds=RESEARCHER_TIMEOUT_SECONDS)
        cards = [
            {
                "id": item.place_id,
                "name": item.name,
                "district": item.district,
                "tags": list(item.tags) or ([item.category] if item.category else []),
                "price_max": item.price_max,
            }
            for item in clean_allowed[:MAX_LLM_CARDS]
        ]
        system_prompt = (
            "你是长沙文化旅行调研员。根据用户需求从候选池筛选契合的文化点位。"
            "严禁编造候选池外的 place_id，禁止输出 Markdown 代码块，仅返回裸 JSON 对象："
            '{"cultural_thesis":"<=30字文化主线","avoid_keywords":[],"shortlist_ids":["..."]}'
        )
        user_prompt = json.dumps(
            {
                "city": ctx.city,
                "days": ctx.days,
                "people": ctx.people,
                "budget_total_cents": ctx.budget_total,
                "themes": ctx.preferences.get("themes") or [],
                "preference_text": pref_text,
                "candidates": cards,
            },
            ensure_ascii=False,
        )
        result = client.complete(user_prompt, system=system_prompt)
        parsed = parse_llm_json(result.text) if is_usable_llm_result(result) else None

        if parsed is None:
            if result.degraded:
                mark_step_degraded(ctx, self.name.value, "llm_fallback")
            ctx.candidates = clean_allowed[:target_pool]
            return ctx

        raw_thesis = parsed.get("cultural_thesis")
        if isinstance(raw_thesis, str) and raw_thesis.strip():
            ctx.cultural_thesis = raw_thesis.strip()[:60]
        raw_avoid = parsed.get("avoid_keywords")
        if isinstance(raw_avoid, list):
            ctx.avoid_keywords = [
                str(word).strip() for word in raw_avoid if isinstance(word, str) and word.strip()
            ][:10]

        post_avoid = effective_avoid_terms(ctx)
        clean_post = filter_avoided_candidates(allowed, post_avoid, min_keep=min_required)
        clean_by_id = {item.place_id: item for item in clean_post}
        allowed_by_id = {item.place_id: item for item in allowed}

        picked: list[Candidate] = []
        seen: set[str] = set()
        raw_ids = parsed.get("shortlist_ids")
        if isinstance(raw_ids, list):
            for raw_id in raw_ids:
                pid = str(raw_id)
                cand = clean_by_id.get(pid)
                if cand is None:
                    raw_cand = allowed_by_id.get(pid)
                    if raw_cand is not None and not is_avoided_candidate(raw_cand, post_avoid):
                        cand = raw_cand
                if cand is not None and pid not in seen:
                    seen.add(pid)
                    picked.append(cand)

        # 后置保底：优先仅从未命中的干净候选池补位，绝不把刚过滤掉的避雷点重新塞回候选池。
        clean_target = min(target_pool, len(clean_post))
        if len(picked) < clean_target:
            for item in clean_post:
                if item.place_id in seen:
                    continue
                seen.add(item.place_id)
                picked.append(item)
                if len(picked) >= clean_target:
                    break

        if len(picked) < min_required:
            for item in allowed:
                if item.place_id in seen:
                    continue
                seen.add(item.place_id)
                picked.append(item)
                if len(picked) >= min_required:
                    break

        ctx.candidates = picked
        return ctx


def _empty_source(ctx: PlanContext) -> list[Candidate]:
    del ctx
    return []


def _dedupe(candidates: list[Candidate], *, limit: int | None = None) -> list[Candidate]:
    """按到达顺序保序去重：同一个地点被检索出两次只排一次。"""
    seen: set[str] = set()
    picked: list[Candidate] = []
    for candidate in candidates:
        if candidate.place_id in seen:
            continue
        seen.add(candidate.place_id)
        picked.append(candidate)
        if limit is not None and len(picked) >= limit:
            break
    return picked
