"""从地点库挑候选点位（补 PL-03 留的那个空）。

PL-03 交付时，调研员的 `place_source` 默认是「恒返回空清单」的，理由写在
`agents/researcher.py` 里：当时还没有检索服务，管道先通、内容后填。
结果是 worker 跑完一条任务后日程是空的 —— 规划页显示「这次没有排出行程」。
本文件就是补那一刀：从 catalog 的**已核验**点位里挑候选。

为什么不做打分排序：热度、好评、季节性都要先有数据源和口径，属于 CA 卡的活。
这里只做三件确定的事 —— 只取 verified、按用户选的文化主题过滤、按天数和
节奏算出需要多少个点位。规则简单到可以预测，同一份数据跑两次结果一致。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.modules.catalog.service import CatalogService, VerifiedPlaceView
from app.modules.planner.agents.base import Candidate, PlanContext, mark_degraded_reason
from app.modules.planner.place_facts import ClaimView
from app.modules.planner.pricing import quote_from_claims

# 每种点位的默认停留时长（分钟）。数值取自 docs/02 §2.5 的默认建议；
# 没有分类型数据之前，用一张常量表比让模型瞎猜更可控。
STAY_MINUTES: dict[str, int] = {
    "museum": 120,
    "memorial": 90,
    "temple": 60,
    "old_street": 90,
    "park": 60,
    "food": 45,
}
DEFAULT_STAY_MINUTES = 90

# 全量候选池安全上限：保留足够多的已核验点位供 Researcher AI 调研与 Critic 降价兜底。
CANDIDATES_MAX_POOL = 120
CANDIDATES_PER_DAY = 5


def catalog_candidate_source(db: Session):
    """返回一个「吃规划上下文、给出候选清单」的函数。

    签名与 `agents.base.PlaceSource` 一致：`(PlanContext) -> list[Candidate]`，
    所以 orchestrator 里换掉它不需要动四个岗位的任何代码。
    """

    def load(ctx: PlanContext) -> list[Candidate]:
        rows = CatalogService(db).list_verified_places_with_facts()
        if not rows:
            return []
        themes = _themes(ctx)
        limit = max(CANDIDATES_MAX_POOL, ctx.days * CANDIDATES_PER_DAY)
        if not themes:
            selected = rows[:limit]
        else:
            theme_set = set(themes)
            selected = [place for place in rows if theme_set & set(place.culture_tags)]
            if not selected:
                # 当调用方传入旧版路线标签或自定义主题词导致严格交集 0 命中时，
                # 先做名称/区县/标签软匹配，仍无命中再回退至已核验全池并诚实记录降级原因。
                selected = [place for place in rows if _matches_theme_soft(place, themes)]
                if not selected:
                    selected = rows
                mark_degraded_reason(ctx, "theme_fallback")
            selected = selected[:limit]
        return [_to_candidate(place) for place in selected]

    return load


def _matches_theme_soft(place: VerifiedPlaceView, themes: list[str]) -> bool:
    """严格标签交集 0 命中时的软兜底匹配（名称 / 区县 / 标签子串）。"""
    haystack = " ".join((place.name, place.district or "", *place.culture_tags)).lower()
    return any(theme.strip().lower() in haystack for theme in themes if theme.strip())


def _to_candidate(place: VerifiedPlaceView) -> Candidate:
    tags = list(place.culture_tags)
    claims = _claims_of(place)
    # 候选必须带价：挑刺员的「超预算」判断和详情页的费用汇总都只看这里。
    # 以前留空 → 每项按 0 元算，over_budget 永远不触发（D1）。
    quote = quote_from_claims(claims)
    return Candidate(
        place_id=str(place.id),
        name=place.name,
        category=tags[0] if tags else None,
        lat=place.lat,
        lon=place.lon,
        price_min=quote.min_cents,
        price_max=quote.max_cents,
        stay_minutes=STAY_MINUTES.get(tags[0] if tags else "", DEFAULT_STAY_MINUTES),
        # 出处必须带上：核价/核源的判断只看 source_ids，这里漏填会让
        # 每个点位都被标成「待核实」，明明库里已经有来源链接（P-23）。
        source_ids=_source_ids(claims),
        district=place.district,
        tags=tuple(tags),
    )


def _claims_of(place: VerifiedPlaceView) -> list[ClaimView]:
    """把 catalog 服务返回的只读事实视图转成价格判定认识的「说法」。"""
    return [
        ClaimView(
            claim=fact.claim,
            confidence=fact.confidence,
            source_urls=(fact.source_url,) if fact.source_url else (),
            source_ids=(str(fact.source_id),) if fact.source_id is not None else (),
        )
        for fact in place.facts
        if fact.claim
    ]


def _source_ids(claims: list[ClaimView]) -> list[str]:
    """把点位的来源编号去重后交给候选：一条说法带来源，这个点位就算有据可查。

    存编号而不是 URL（D2）：URL 会改版、会 404，编号不会；转草稿时也要靠编号
    把「这个点位凭什么这么说」带过去。
    """
    seen: list[str] = []
    for claim in claims:
        for source_id in claim.source_ids:
            if source_id and source_id not in seen:
                seen.append(source_id)
    return seen


def _themes(ctx: PlanContext) -> list[str]:
    """用户勾的文化主题，容忍字符串/列表两种写法（前端两种都传过），统一 strip 并丢弃纯空白项。"""
    raw = ctx.preferences.get("themes") or ctx.preferences.get("theme")
    if raw is None:
        return []
    if isinstance(raw, str):
        cleaned = raw.strip()
        return [cleaned] if cleaned else []
    if isinstance(raw, (list, tuple, set)):
        cleaned_list: list[str] = []
        for item in raw:
            if item is None:
                continue
            cleaned = str(item).strip()
            if cleaned:
                cleaned_list.append(cleaned)
        return cleaned_list
    return []
