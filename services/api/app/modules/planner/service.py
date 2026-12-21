# 行程规划（多 Agent） · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：Itinerary, ItineraryDay, ItineraryItem, PlanRun, AgentStep
明确不做：路线投稿、发布
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.geo import GeoPoint, MapProvider, get_resilient_map_provider, haversine_meters
from app.core.deps import CurrentUser, normalize_idempotency_key
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from app.modules.audit import service as audit
from app.modules.catalog.service import CatalogService
from app.modules.planner.agents.base import PlaceSource, PlanContext, selected_transports
from app.modules.planner.agents.planner import (
    DEFAULT_DAY_PARTS,
    SLOT_START,
    _day_parts,
    _start_point_with_label,
    _wants_lodging,
)
from app.modules.planner.candidates import catalog_candidate_source
from app.modules.planner.draft import (
    RouteDraftPort,
    draft_spec,
    routes_draft_port,
    routes_idempotency_key,
)
from app.modules.planner.models import (
    VISIBILITY_LINK_SHARED,
    AgentStep,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    JobState,
    PlanJob,
    PlannerIdempotencyResponse,
    PlanRun,
    PlanState,
)
from app.modules.planner.orchestrator import (
    AGENT_FAILED_CODE,
    Orchestrator,
    RunResult,
    StepRecord,
)
from app.modules.planner.orchestrator import context_from_itinerary as _context_from_itinerary
from app.modules.planner.place_facts import (
    PlaceFactsSource,
    PlaceView,
    catalog_place_source,
)
from app.modules.planner.pricing import (
    LIKELY,
    REASON_PLACE_MISSING,
    REASON_UNKNOWN,
    UNVERIFIED,
    VERIFIED,
    PriceQuote,
    quote_from_claims,
    summarize,
)
from app.modules.planner.repository import PlannerRepository
from app.modules.planner.schemas import (
    CostSummaryOut,
    PlaceBriefOut,
    PlanDayOut,
    PlanDayReorderIn,
    PlanDetailOut,
    PlanIn,
    PlanItemOut,
    PlanOut,
    PlanShareOut,
    PlansPageOut,
    PlanStepOut,
    RouteLegOut,
    SharedPlanDetailOut,
)
from app.modules.planner.spatial import choose_leg_mode

logger = logging.getLogger(__name__)

# 任务租约：worker 领到活后最多干这么久。超过这个时间还没交卷，
# 认为它崩了（或卡死），任务会被别的 worker 捡走重做。
JOB_LEASE_SECONDS: Final[int] = 120
# 一条任务最多试几次。上限存在的理由：坏数据会让任务每次都在同一处炸，
# 不限次数就是让一个 worker 永远忙着重试它一个。
MAX_JOB_ATTEMPTS: Final[int] = 3
# 失败退避（秒）：第 1 次失败等 30 秒，第 2 次等 2 分钟，第 3 次判死。
# 不做退避的话，模型服务抖一下，三次重试会在两秒内烧完。
JOB_BACKOFF_SECONDS: Final[tuple[int, ...]] = (30, 120, 600)
# 库里只留能定位的一句，完整堆栈进日志。
ERROR_PREVIEW_CHARS: Final[int] = 200
# 流水线「跑通」但一个日程都没排出来：对用户等于没生成，必须按失败收口，
# 否则会出现 READY + 空行程 + 0 元的假成功。
PLAN_EMPTY_CODE: Final[str] = "PLAN_EMPTY"
# 挑刺员报的「一定不能交付」的问题 → 落库的错误码。
# 预算超了还标 READY，用户点开看到的是一份自己付不起的行程；其余问题
# （走太远、排太满、同一点位重复）只留在 issues 里当提示，因为它们不影响
# 「这份行程能不能看」，砍哪个点是用户的决定（D1）。
BLOCKING_ISSUE_CODES: Final[dict[str, str]] = {"over_budget": "BUDGET_EXCEEDED"}

# 状态机（docs/02 §3.5）：只有这三条边合法，表外的一切组合都拒绝。
# 值那一列是"触发动作"，验收、审计日志、以后的事件名都复用它，
# 免得同一件事在三处各起一个名字。
_TRANSITIONS: Final[dict[tuple[PlanState, PlanState], str]] = {
    (PlanState.DRAFT, PlanState.GENERATING): "enqueue",
    (PlanState.GENERATING, PlanState.READY): "succeed",
    (PlanState.GENERATING, PlanState.FAILED): "fail",
}


def allowed_targets(state: PlanState) -> list[PlanState]:
    """当前状态还能去哪。错误详情里要列出来，调用方才知道下一步该干嘛。"""
    return [target for (source, target) in _TRANSITIONS if source == state]


def ensure_transition(current: PlanState, target: PlanState) -> str:
    """校验一次流转并返回动作名；非法流转抛 409 CONFLICT。"""
    action = _TRANSITIONS.get((current, target))
    if action is None:
        raise Conflict(
            f"行程状态不能从 {current} 变成 {target}",
            details=[
                {
                    "field": "state",
                    "from": str(current),
                    "to": str(target),
                    "allowed": [str(item) for item in allowed_targets(current)],
                }
            ],
        )
    return action


def apply_transition(
    entity: Itinerary | PlanRun,
    target: PlanState,
    *,
    error_code: str | None = None,
) -> str:
    """把一次流转落到实体上（只改内存，不 commit）。

    error_code 跟着一起写：READY 时清空，FAILED 时带上失败原因，
    免得出现"状态已经是 FAILED、原因还停在上一次"的脏数据。
    """
    action = ensure_transition(entity.state, target)
    entity.state = target
    entity.error_code = error_code
    return action


def canonical_input_hash(payload: PlanIn) -> str:
    """把请求体压成一个稳定指纹（sha256 十六进制）。

    sort_keys + 紧凑分隔符：字段顺序不同、空格多少不同都得到同一个值，
    否则换个 JSON 序列化器就会误报"内容变了"。mode="json" 保证枚举落成值、
    UUID 落成字符串，与写进数据库的形态一致。
    """
    raw = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_int(value: object, *, default: int) -> int:
    """把流水线传来的松散值收敛成 int（模型给的可能是 str，也可能干脆没有）。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_uuid(value: object) -> uuid.UUID | None:
    """把 place_id 字符串转成 UUID；不是合法 UUID 就当"没有点位"。

    不抛异常：一个点位 id 写错只该让这一项没有价格，不该让整份行程生成失败。
    """
    if isinstance(value, uuid.UUID):
        return value
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _read_plan_meta(itinerary: Itinerary) -> dict[str, Any]:
    raw = (itinerary.preferences or {}).get("_plan_meta")
    return raw if isinstance(raw, dict) else {}


def _as_time(value: object) -> time | None:
    """解析 "09:00" 这种时段；解析不了就留空（页面上显示"--:--"比编一个时间好）。"""
    if isinstance(value, time):
        return value
    if not value:
        return None
    try:
        return time.fromisoformat(str(value))
    except ValueError:
        return None


def _day_summary(day_index: int, preferences: dict[str, object]) -> str:
    """日期摘要：含住宿的行程在摘要上直说，前端列表里一眼能看出来。

    只在摘要上标而不新建一张「住宿」条目：这个版本没有住宿点位数据，
    凭空造一条会把「待核实」的战线拉到酒店上，反而更难解释。
    """
    if preferences.get("include_lodging") is True:
        return f"第 {day_index} 天（含住宿）"
    return f"第 {day_index} 天"


def _verified_by_place(
    verified: list[dict[str, object]] | None,
) -> dict[str, dict[str, object]]:
    """核对员的结论按 place_id 建索引，落库时按点位回查（D2）。"""
    return {
        str(entry.get("place_id")): entry for entry in (verified or []) if entry.get("place_id")
    }


def _blocking_issue_code(issues: list[dict[str, object]] | None) -> str | None:
    """挑刺员报的问题里，有没有「一定不能交付」的那一类。"""
    for issue in issues or []:
        code = BLOCKING_ISSUE_CODES.get(str(issue.get("rule") or ""))
        if code is not None:
            return code
    return None


def _item_confidence(check: dict[str, object] | None, quote: PriceQuote) -> str:
    """费用项的最终可信度 = 来源核实 × 价格可信度。

    两边都过关才敢标 verified：核对员说这个点位查得到出处、但票价来自一条
    没核实的说法时，票价这部分仍然是待定。以前只看价格、完全不理核对员的结论，
    「有出处」这件事对用户和审核都没有任何影响（D2）。
    """
    if not (check and check.get("source_ids")):
        return UNVERIFIED
    if quote.confidence == VERIFIED:
        return VERIFIED
    if quote.confidence == LIKELY:
        return LIKELY
    return UNVERIFIED


def _item_source_ids(check: dict[str, object] | None, quote: PriceQuote) -> list[str]:
    """落库的来源编号：核对员认定的来源 + 价格所依据的那一条来源。

    存编号不存 URL（D2）：URL 会改版、会 404，编号不会；转草稿时靠编号把
    「这个点位凭什么这么说」带到下游。
    """
    picked: list[str] = []
    for raw in (check or {}).get("source_ids") or []:
        text = str(raw)
        if text and text not in picked:
            picked.append(text)
    for text in quote.source_ids:
        if text and text not in picked:
            picked.append(text)
    return picked


def _quote_for(lookup: PlaceFactsSource, place_id: uuid.UUID | None) -> PriceQuote:
    """取一个点位的价格结论；点位查不到时明确说"资料缺失"，而不是"没有价格来源"。"""
    if place_id is None:
        return PriceQuote(None, None, UNVERIFIED, (), REASON_UNKNOWN)
    place = lookup(place_id)
    if place is None:
        return PriceQuote(None, None, UNVERIFIED, (), REASON_PLACE_MISSING)
    return quote_from_claims(place.claims)


def _as_brief(place: PlaceView) -> PlaceBriefOut:
    """catalog 点位 → 行程项里的点位摘要。"""
    return PlaceBriefOut(
        id=place.id,
        name=place.name,
        district=place.district,
        lat=place.lat,
        lon=place.lon,
        crs=getattr(place, "crs", "OGC:CRS84") or "OGC:CRS84",
        summary=place.summary,
        culture_tags=list(place.culture_tags),
        status=place.status,
    )


def _maybe_brief(place: PlaceView | None) -> PlaceBriefOut | None:
    """点位查不到时返回 None：详情里这一项仍然保留（用户要看的是日程本身），
    只是没有名字和坐标 —— 比整份行程报 500 好。"""
    return _as_brief(place) if place is not None else None


@dataclass(frozen=True)
class CreatedPlan:
    """刚收下的那份规划：行程 + 本次生成记录。

    router 要的是两个 id（plan_id 给前端轮询，run_id 给排障），
    分开返回容易在调用点漏掉一个。
    """

    itinerary: Itinerary
    run: PlanRun


class PlannerService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = PlannerRepository(db)

    def _resolved_preferences(self, payload: PlanIn) -> dict[str, Any]:
        """把只填了地名的起点补成坐标。

        契约允许 `start_point: {label}`，但排班要按距离排序就得有经纬度；前端
        没有地理编码，于是按名字在已发布点位里找同名的一条，借它的坐标。
        找不到就原样保留：宁可起点不生效，也不能悄悄换一个别的地点。
        """
        preferences = payload.preferences()
        point = preferences.get("start_point")
        if not isinstance(point, dict):
            return preferences
        lat, lon = point.get("lat"), point.get("lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return preferences
        label = str(point.get("label") or "").strip()
        if not label:
            return preferences
        places, _ = CatalogService(self.db).list_places(q=label, limit=5)
        match = next((place for place in places if place.name == label), None)
        if match is None:
            return preferences
        return {
            **preferences,
            "start_point": {"lat": float(match.lat), "lon": float(match.lon), "label": label},
        }

    def create_plan(
        self,
        *,
        user_id: uuid.UUID,
        payload: PlanIn,
        idempotency_key: str,
    ) -> CreatedPlan:
        """收下一份规划条件：建行程、转 GENERATING、落生成记录并排一条任务。

        幂等（docs/03 §1.2）：同一个 key 再进来直接返回首次的结果（含 202），
        不重复建行程、也不重复烧模型调用。并发下靠唯一约束兜底：
        两个请求同时通过"先查"这一步时，后到的那个会撞 IntegrityError，
        回滚后重新查一次，拿到先落库的那张。

        这里**不跑** Agent：真跑要十几秒，挂在请求里用户会以为页面卡死。
        只把活排进 plan_jobs，由 worker 领走（PL-05）。
        """
        request_hash = canonical_input_hash(payload)

        existing = self.repo.get_by_idempotency_key_any(
            user_id=user_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            if existing.deleted_at is not None:
                raise Conflict(
                    "这个 Idempotency-Key 对应的行程已删除，请换一个新的 key",
                    code="IDEMPOTENCY_KEY_REUSED",
                    details=[{"field": "Idempotency-Key", "reason": "该 key 对应的历史行程已删除"}],
                )
            return self._replay(existing, request_hash)

        itinerary = Itinerary(
            user_id=user_id,
            city=payload.city,
            days=payload.days,
            people=payload.people,
            budget_total=payload.budget_total,
            preferences=self._resolved_preferences(payload),
            # 显式给 DRAFT：列默认值要等 INSERT 才生效，状态机此刻读不到 None。
            state=PlanState.DRAFT,
            idempotency_key=idempotency_key,
            input_hash=request_hash,
        )
        try:
            with self.db.begin_nested():
                self.repo.add(itinerary)
                self.db.flush()
        except IntegrityError:
            winner = self.repo.get_by_idempotency_key_any(
                user_id=user_id, idempotency_key=idempotency_key
            )
            if winner is None:  # 撞的是别的唯一约束，不是幂等键
                raise
            if winner.deleted_at is not None:
                raise Conflict(
                    "这个 Idempotency-Key 对应的行程已删除，请换一个新的 key",
                    code="IDEMPOTENCY_KEY_REUSED",
                ) from None
            return self._replay(winner, request_hash)

        run = self.start_run(itinerary, input_hash=request_hash)
        self.db.flush()  # run.id 由数据库生成，入队前要先拿到
        self.enqueue(itinerary, run)
        self.db.flush()
        self.db.refresh(itinerary)  # created_at 由数据库默认值生成，刷一遍才拿得到
        return CreatedPlan(itinerary=itinerary, run=run)

    def _replay(self, itinerary: Itinerary, request_hash: str) -> CreatedPlan:
        """同一个 key 的重复请求：内容一致就还给原行程，不一致就报 409。

        不一致不能"将错就错"返回旧行程——前端会以为新条件生效了，
        用户看到的却是一份按旧条件生成的行程，这种错很难被用户发现。
        """
        if itinerary.input_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一份不同的规划条件，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_body",
                    }
                ],
            )
        run = self.repo.latest_run(itinerary.id)
        if run is None:  # 理论上不会有：建行程必带 run。真遇到就补一条，别让详情页 500。
            run = self.start_run(itinerary, input_hash=request_hash)
            self.db.flush()
        return CreatedPlan(itinerary=itinerary, run=run)

    def get_detail(
        self, *, user_id: uuid.UUID, plan_id: uuid.UUID
    ) -> tuple[Itinerary, PlanRun | None, list[AgentStep]]:
        """取一张行程的详情。

        别人的行程报 403 而不是 404：路径里的 id 本来就猜不到，
        但"存在但不是你的"和"根本不存在"对前端是两种不同的处理。
        """
        itinerary = self.repo.get_itinerary(plan_id)
        if itinerary is None:
            raise NotFound("行程不存在")
        if itinerary.user_id != user_id:
            raise Forbidden("这不是你的行程")
        run = self.repo.latest_run(itinerary.id)
        steps = self.repo.steps_for_run(run.id) if run is not None else []
        return itinerary, run, steps

    def list_plans(
        self, *, user_id: uuid.UUID, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> PlansPageOut:
        """我的行程列表，按 created_at 倒序游标分页。

        只按 user_id 过滤，别人的行程连查都不查：列表接口不会被用来探测
        某个 id 是否存在，也就少了一条容易写漏的越权路径。
        """
        limit = max(1, min(limit, MAX_LIMIT))
        after = decode_cursor(cursor) if cursor else None
        rows = self.repo.list_for_user(user_id=user_id, after=after, limit=limit + 1)
        items = rows[:limit]
        has_more = len(rows) > limit
        runs = self.repo.latest_runs([itinerary.id for itinerary in items])
        return PlansPageOut(
            items=[
                PlanOut.from_itinerary(
                    itinerary,
                    run_id=runs[itinerary.id].id if itinerary.id in runs else None,
                )
                for itinerary in items
            ],
            next_cursor=encode_cursor(items[-1].created_at, items[-1].id) if has_more else None,
        )

    def delete_plan(
        self,
        *,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        actor: CurrentUser,
        request_id: str | None = None,
    ) -> None:
        """删除自己的行程（软删），不设状态门禁。

        契约的 DELETE 只声明 204，没有规定哪些状态不能删；数据模型里 deleted_at
        本来就是给这件事用的，后台任务也会在行程消失后把对应 job 判失败
        （见 execute_job 开头那段），所以生成中的行程同样可以删。
        「已转成草稿」也不用单独判断：to_draft 只是把内容复制进 routes 的草稿，
        行程本身没有"已转"标记，删行程不会动那份草稿，用户仍能在草稿箱里继续投稿。

        不是自己的按 404 而不是 403：DELETE 不该泄露"这个 id 存在"。
        """
        itinerary = self.repo.get_itinerary(plan_id)
        if itinerary is None or itinerary.user_id != user_id:
            raise NotFound("行程不存在")
        before = {
            "state": itinerary.state.value,
            "city": itinerary.city,
            "days": itinerary.days,
            "people": itinerary.people,
            "budget_total": itinerary.budget_total,
        }
        self.repo.soft_delete(itinerary, when=datetime.now(UTC))
        audit.write(
            self.db,
            action="plan.delete",
            object_type="itinerary",
            object_id=str(itinerary.id),
            actor_id=actor.id,
            actor_username=actor.username,
            before_hash=audit.AuditService.digest(before),
            request_id=request_id,
        )

    def enqueue(self, itinerary: Itinerary, run: PlanRun) -> PlanJob:
        """把这次生成排进任务表。

        available_at 显式给当前时间：列默认值的 now() 在 SQLite 上是不带时区的字符串，
        和 Python 传进来的 aware 时间比较会飘，索性统一由一个时钟说话。
        """
        job = PlanJob(
            run_id=run.id,
            itinerary_id=itinerary.id,
            state=JobState.PENDING,
            attempts=0,
            available_at=datetime.now(UTC),
        )
        self.repo.add_job(job)
        return job

    def start_run(
        self,
        itinerary: Itinerary,
        *,
        input_hash: str,
        model: str | None = None,
        prompt_version: str | None = None,
    ) -> PlanRun:
        """行程转入 GENERATING，并落一条本次生成记录。

        PlanRun 的 state 显式传 DRAFT：列默认值要等 INSERT 才生效，
        不显式给的话此刻读到的还是 None，状态机没法校验。
        """
        apply_transition(itinerary, PlanState.GENERATING)
        run = PlanRun(
            itinerary_id=itinerary.id,
            state=PlanState.DRAFT,
            input_hash=input_hash,
            model=model,
            prompt_version=prompt_version,
        )
        apply_transition(run, PlanState.GENERATING)
        self.db.add(run)
        return run

    def finish_ready(self, itinerary: Itinerary, run: PlanRun) -> None:
        """本次生成成功：run 和行程一起进 READY。"""
        apply_transition(run, PlanState.READY)
        apply_transition(itinerary, PlanState.READY)

    def finish_failed(self, itinerary: Itinerary, run: PlanRun, *, error_code: str) -> None:
        """本次生成失败：两边都进 FAILED，并记下原因。

        不在这里回滚行程：已完成的步骤和输出要保留（见 router.py 的失败策略）。
        """
        apply_transition(run, PlanState.FAILED, error_code=error_code)
        apply_transition(itinerary, PlanState.FAILED, error_code=error_code)

    def run_agents(
        self,
        itinerary: Itinerary,
        run: PlanRun,
        *,
        place_source: PlaceSource | None = None,
        places: PlaceFactsSource | None = None,
        on_step: Callable[[], None] | None = None,
    ) -> RunResult:
        """跑完整条流水线，把每一步落成 agent_steps，再给行程和生成记录收尾。

        由 worker 调用（PL-05 起不再挂在请求线程里），
        验收看的是「四步都留痕、失败能定位到哪一站」，不看吞吐。

        成功时顺手把排好的日程落库并标价（PL-06）：目录结构要跟着生成结果走，
        所以放在这里而不是入队时——入队时还没有日程。

        `on_step` 是给 worker 的续租钩子（D5）：每跑完一个岗位调一次，
        避免四个岗位串起来超过 120 秒租期后被别人当死任务重领。
        """
        # 没注入检索源就用地点库兜底：PL-03 当时的空实现会让日程为空，
        # 而「排不出一条行程」对用户来说等于功能没做。
        source = place_source or catalog_candidate_source(self.db)
        persisted_count = 0

        def _on_step(step: StepRecord) -> None:
            nonlocal persisted_count
            self.db.add(
                AgentStep(
                    run_id=run.id,
                    step_index=persisted_count,
                    agent=step.agent,
                    status=step.status,
                    output_digest=step.output_digest,
                    duration_ms=step.duration_ms,
                )
            )
            persisted_count += 1
            self.db.flush()
            if on_step is not None:
                on_step()

        result = Orchestrator(
            place_source=source,
            on_step=_on_step,
        ).run(_context_from_itinerary(itinerary))
        # Orchestrator 在某一步抛异常时不会触发 on_step，这里只补写未落库的失败尾步，
        # 避免重复插入撞上 uq_agent_steps_run_step（0020）。
        for index in range(persisted_count, len(result.steps)):
            step = result.steps[index]
            self.db.add(
                AgentStep(
                    run_id=run.id,
                    step_index=index,
                    agent=step.agent,
                    status=step.status,
                    output_digest=step.output_digest,
                    duration_ms=step.duration_ms,
                )
            )
        if len(result.steps) > persisted_count:
            self.db.flush()
        if result.ok and not result.context.schedule:
            # 四个岗位都说「成功」，但日程是空的（候选点位不足/全被筛掉）。
            # 这种情况不能让 run 进 READY：前端会拿到一份空行程当成生成结果。
            result = RunResult(
                ok=False,
                context=result.context,
                steps=result.steps,
                error_code=PLAN_EMPTY_CODE,
            )
        if result.ok:
            blocking = _blocking_issue_code(result.context.issues)
            if blocking is not None:
                # 排得出日程但一定不能交付（当前只有「超预算」）：收口成 FAILED，
                # 前端按 error_code 提示用户去改预算或天数。
                logger.warning("行程 %s 被挑刺员拦下：%s", itinerary.id, blocking)
                result = RunResult(
                    ok=False,
                    context=result.context,
                    steps=result.steps,
                    error_code=blocking,
                )
        if result.ok:
            self.persist_plan(
                itinerary,
                result.context,
                places=places,
                steps=result.steps,
                degraded=result.degraded,
                degraded_reason=result.degraded_reason,
            )
            self.finish_ready(itinerary, run)
        else:
            failed = result.failed_step
            logger.warning(
                "行程 %s 生成失败，卡在 %s：%s",
                itinerary.id,
                result.failed_agent,
                failed.error if failed else "",
            )
            self.finish_failed(itinerary, run, error_code=result.error_code or AGENT_FAILED_CODE)
        return result

    def persist_plan(
        self,
        itinerary: Itinerary,
        context: PlanContext,
        *,
        places: PlaceFactsSource | None = None,
        steps: list[StepRecord] | None = None,
        degraded: bool | None = None,
        degraded_reason: str | None = None,
    ) -> None:
        """把流水线排好的日程落成逐日安排，并给每一项算价格与可信度（PL-06）。

        先清后写：重新生成时如果只追加，旧的第 3 天会留在新生成的两天行程里。
        价格不是"查到了就填"：只有来源可信才填数字，其余留空并标「待核实」，
        这样前端把 `confidence != verified` 的项打上标记就是准的。

        注意这是「重建」而不是「原地更新」：重跑之后每一项的 id 都会变。
        内容一致就够了，别拿 item.id 当外部引用（要引用就用 天序号 + 顺序）。
        """
        lookup = places or catalog_place_source(self.db)
        self.repo.clear_plan_content(itinerary.id)
        verified = _verified_by_place(context.verified)

        days: dict[int, ItineraryDay] = {}
        legs_meta: dict[str, dict[str, Any]] = {}
        for entry in context.schedule or []:
            day_index = _as_int(entry.get("day_index"), default=1)
            day = days.get(day_index)
            if day is None:
                custom_intro = (context.day_intros or {}).get(day_index)
                day = ItineraryDay(
                    itinerary_id=itinerary.id,
                    day_index=day_index,
                    summary=custom_intro or _day_summary(day_index, context.preferences),
                )
                self.db.add(day)
                days[day_index] = day

            order = _as_int(entry.get("order"), default=len(day.items) + 1)
            place_id = _as_uuid(entry.get("place_id"))
            quote = _quote_for(lookup, place_id)
            check = verified.get(str(place_id)) if place_id is not None else None
            raw_reason = entry.get("reason")
            reason_note = (
                raw_reason.strip()
                if isinstance(raw_reason, str) and raw_reason.strip()
                else quote.reason
            )
            raw_leg = entry.get("leg_from_prev")
            if isinstance(raw_leg, dict):
                legs_meta[f"{day_index}:{order}"] = raw_leg
            day.items.append(
                ItineraryItem(
                    order=order,
                    place_id=place_id,
                    start_time=_as_time(entry.get("start_time")),
                    stay_minutes=_as_int(entry.get("stay_minutes"), default=0),
                    transport=entry.get("transport"),
                    price_min=quote.min_cents,
                    price_max=quote.max_cents,
                    confidence=_item_confidence(check, quote),
                    source_ids=_item_source_ids(check, quote),
                    note=reason_note,
                )
            )
        # SQLAlchemy JSON 列必须赋新字典才能触发脏写；_plan_meta 在 input_hash 计算后才落库。
        base_prefs = dict(itinerary.preferences or {})
        existing_meta = (
            dict(base_prefs["_plan_meta"]) if isinstance(base_prefs.get("_plan_meta"), dict) else {}
        )
        existing_meta["legs"] = legs_meta
        step_degraded: dict[str, bool] = {
            str(key): bool(val) for key, val in (context.step_degraded or {}).items()
        }
        if steps:
            for step in steps:
                step_degraded[step.agent.value] = bool(step.degraded)
        reasons = list(context.degraded_reasons or [])
        if context.llm_degraded and "llm_fallback" not in reasons:
            reasons.insert(0, "llm_fallback")
        final_degraded = (
            bool(degraded)
            if degraded is not None
            else (context.llm_degraded or bool(reasons) or any(step_degraded.values()))
        )
        final_reason = (
            degraded_reason
            if degraded_reason is not None
            else ("、".join(reasons) if reasons else None)
        )
        existing_meta["degraded"] = final_degraded
        existing_meta["degraded_reason"] = final_reason
        existing_meta["step_degraded"] = step_degraded
        itinerary.preferences = {**base_prefs, "_plan_meta": existing_meta}
        self.db.flush()

    def cost_summary(self, itinerary: Itinerary) -> CostSummaryOut:
        """整份行程的费用汇总（契约 CostSummary）。"""
        days = self.repo.days_for_itinerary(itinerary.id)
        # 单价是每人票价：这里必须按全队人数乘，否则详情显示人均、闸门按总额，
        # 两处口径对不上（3 人票 100 元时详情写 100、预算却扣 300）。
        total = summarize((item for day in days for item in day.items), people=itinerary.people)
        return CostSummaryOut(
            min_total=total.min_total,
            max_total=total.max_total,
            currency=total.currency,
            unknown_count=total.unknown_count,
        )

    def _build_days_and_cost(
        self,
        itinerary: Itinerary,
        *,
        places: PlaceFactsSource | None = None,
    ) -> tuple[list[PlanDayOut], CostSummaryOut]:
        lookup = places or catalog_place_source(self.db)
        days = self.repo.days_for_itinerary(itinerary.id)
        plan_meta = (itinerary.preferences or {}).get("_plan_meta")
        meta_legs = (
            plan_meta.get("legs")
            if isinstance(plan_meta, dict) and isinstance(plan_meta.get("legs"), dict)
            else {}
        )

        days_plan: list[PlanDayOut] = []
        for day in days:
            items = []
            for item in day.items:
                brief = _maybe_brief(lookup(item.place_id)) if item.place_id else None
                raw_leg = meta_legs.get(f"{day.day_index}:{item.order}")
                leg_out = None
                if isinstance(raw_leg, dict):
                    try:
                        leg_out = RouteLegOut.model_validate(raw_leg)
                    except ValueError:
                        leg_out = None
                items.append(
                    PlanItemOut(
                        order=item.order,
                        place=brief,
                        place_missing=brief is None,
                        stay_minutes=item.stay_minutes,
                        transport=item.transport,
                        price_min=item.price_min,
                        price_max=item.price_max,
                        confidence=item.confidence or UNVERIFIED,
                        reason=item.note or REASON_UNKNOWN,
                        leg_from_prev=leg_out,
                    )
                )
            days_plan.append(PlanDayOut(day_index=day.day_index, intro=day.summary, items=items))

        # 单价是每人票价：这里必须按全队人数乘，否则详情显示人均、闸门按总额，
        # 两处口径对不上（3 人票 100 元时详情写 100、预算却扣 300）。
        total = summarize((item for day in days for item in day.items), people=itinerary.people)
        cost = CostSummaryOut(
            min_total=total.min_total,
            max_total=total.max_total,
            currency=total.currency,
            unknown_count=total.unknown_count,
        )
        return days_plan, cost

    def detail(
        self,
        *,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        places: PlaceFactsSource | None = None,
    ) -> PlanDetailOut:
        """组装详情响应：回执字段 + 四个 Agent 的留痕 + 逐日安排 + 费用汇总。

        由 service 组装而不是 router：router 只做解码和返回，
        拼装（还要读 catalog 拿点位摘要）属于业务。
        """
        itinerary, run, steps = self.get_detail(user_id=user_id, plan_id=plan_id)
        days_plan, cost = self._build_days_and_cost(itinerary, places=places)
        base = PlanOut.from_itinerary(itinerary, run_id=run.id if run is not None else None)
        plan_meta = _read_plan_meta(itinerary)
        step_degraded = (
            plan_meta.get("step_degraded")
            if isinstance(plan_meta.get("step_degraded"), dict)
            else {}
        )
        step_outs = [
            PlanStepOut(
                agent=step.agent.value if hasattr(step.agent, "value") else str(step.agent),
                status=step.status.value if hasattr(step.status, "value") else str(step.status),
                duration_ms=step.duration_ms,
                degraded=bool(
                    step_degraded.get(
                        step.agent.value if hasattr(step.agent, "value") else str(step.agent),
                        False,
                    )
                ),
            )
            for step in steps
        ]
        return PlanDetailOut(
            **base.model_dump(),
            degraded=bool(plan_meta.get("degraded", False)),
            degraded_reason=plan_meta.get("degraded_reason")
            if isinstance(plan_meta.get("degraded_reason"), str)
            else None,
            steps=step_outs,
            cost=cost,
            days_plan=days_plan,
        )

    # ----- 行程公开分享（REQ-09） -------------------------------------------

    _IDEMPOTENCY_SCOPE_SHARE: Final[str] = "plan.share"
    _IDEMPOTENCY_SCOPE_REORDER: Final[str] = "plan.day.reorder"
    _IDEMPOTENCY_TTL: Final[timedelta] = timedelta(hours=24)

    @staticmethod
    def _as_utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    def _check_idempotent_replay(
        self,
        *,
        actor_id: uuid.UUID,
        scope: str,
        key: str,
        request_hash: str,
    ) -> PlannerIdempotencyResponse | None:
        record = self.repo.get_idempotency_response(actor_id=actor_id, scope=scope, key=key)
        if record is None:
            return None
        if self._as_utc(record.created_at) < datetime.now(UTC) - self._IDEMPOTENCY_TTL:
            self.repo.delete_idempotency_response(record)
            return None
        if record.request_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一份请求，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_request",
                    }
                ],
            )
        return record

    def _remember_idempotent_response(
        self,
        *,
        actor_id: uuid.UUID,
        scope: str,
        key: str,
        request_hash: str,
        status_code: int,
        body: dict[str, Any] | None,
    ) -> PlannerIdempotencyResponse | None:
        record = PlannerIdempotencyResponse(
            actor_id=actor_id,
            scope=scope,
            key=key,
            request_hash=request_hash,
            response_status=status_code,
            response_body=body,
        )
        try:
            with self.db.begin_nested():
                self.repo.add_idempotency_response(record)
        except IntegrityError:
            winner = self._check_idempotent_replay(
                actor_id=actor_id, scope=scope, key=key, request_hash=request_hash
            )
            if winner is None:
                raise
            return winner
        return None

    def purge_expired_idempotency_responses(self, *, ttl_hours: int = 24) -> int:
        """清理早于 ttl_hours 小时的规划幂等快照（默认 24h）。"""
        cutoff = datetime.now(UTC) - timedelta(hours=max(1, ttl_hours))
        return self.repo.purge_expired_idempotency_responses(cutoff=cutoff)

    def share_plan(
        self,
        *,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        actor: CurrentUser,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> PlanShareOut:
        """幂等签发行程公开分享链接：仅本人且 READY 行程允许分享。

        显式绑定 Idempotency-Key（24h 内同 key 同行程重放首次结果；
        同 key 换另一份行程返回 409 IDEMPOTENCY_KEY_REUSED）。
        """
        key = normalize_idempotency_key(idempotency_key)
        request_hash = hashlib.sha256(f"plan.share:{plan_id}".encode()).hexdigest()
        replayed = self._check_idempotent_replay(
            actor_id=user_id,
            scope=self._IDEMPOTENCY_SCOPE_SHARE,
            key=key,
            request_hash=request_hash,
        )
        if replayed is not None:
            return PlanShareOut.model_validate(replayed.response_body)

        itinerary = self.repo.get_itinerary(plan_id)
        if itinerary is None:
            raise NotFound("行程不存在")
        if itinerary.user_id != user_id:
            raise Forbidden("这不是你的行程")
        if itinerary.state != PlanState.READY:
            raise Conflict(
                "这份行程还没生成完，暂时不能分享",
                code="PLAN_NOT_READY",
                details=[{"field": "state", "reason": itinerary.state.value}],
            )
        if itinerary.share_token and itinerary.visibility == VISIBILITY_LINK_SHARED:
            out = PlanShareOut(
                share_token=itinerary.share_token,
                share_path=f"/plans/shared/{itinerary.share_token}",
            )
        else:
            token = secrets.token_urlsafe(24)
            updated = self.repo.set_share_token_cas(itinerary_id=itinerary.id, share_token=token)
            if updated == 0:
                self.db.refresh(itinerary)
                if itinerary.share_token and itinerary.visibility == VISIBILITY_LINK_SHARED:
                    out = PlanShareOut(
                        share_token=itinerary.share_token,
                        share_path=f"/plans/shared/{itinerary.share_token}",
                    )
                else:
                    raise Conflict("这份行程状态已变化，请刷新后重试", code="PLAN_NOT_READY")
            else:
                self.db.refresh(itinerary)
                audit.write(
                    self.db,
                    action="plan.share",
                    object_type="itinerary",
                    object_id=str(itinerary.id),
                    actor_id=actor.id,
                    actor_username=actor.username,
                    after_hash=audit.AuditService.digest({"visibility": VISIBILITY_LINK_SHARED}),
                    request_id=request_id,
                )
                out = PlanShareOut(share_token=token, share_path=f"/plans/shared/{token}")

        winner = self._remember_idempotent_response(
            actor_id=user_id,
            scope=self._IDEMPOTENCY_SCOPE_SHARE,
            key=key,
            request_hash=request_hash,
            status_code=200,
            body=out.model_dump(mode="json"),
        )
        if winner is not None:
            return PlanShareOut.model_validate(winner.response_body)
        return out

    def get_shared_plan(
        self,
        *,
        share_token: str,
        places: PlaceFactsSource | None = None,
    ) -> SharedPlanDetailOut:
        """通过公开分享令牌只读获取脱敏行程详情；无效/未分享/已删除一律 404。"""
        token = share_token.strip()
        if not 16 <= len(token) <= 64:
            raise NotFound("分享链接无效或已失效")
        itinerary = self.repo.get_by_share_token(token)
        if itinerary is None:
            raise NotFound("分享链接无效或已失效")
        days_plan, cost = self._build_days_and_cost(itinerary, places=places)
        plan_meta = _read_plan_meta(itinerary)
        return SharedPlanDetailOut(
            city=itinerary.city,
            days=itinerary.days,
            people=itinerary.people,
            budget_total=itinerary.budget_total,
            cost=cost,
            days_plan=days_plan,
            created_at=itinerary.created_at,
            degraded=bool(plan_meta.get("degraded", False)),
            degraded_reason=plan_meta.get("degraded_reason")
            if isinstance(plan_meta.get("degraded_reason"), str)
            else None,
        )

    # ----- 单日快通道调序与删点（CD-11 · 零 LLM） ---------------------------

    def reorder_day(
        self,
        *,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        day_index: int,
        payload: PlanDayReorderIn,
        idempotency_key: str,
        actor: CurrentUser | None = None,
        request_id: str | None = None,
        places: PlaceFactsSource | None = None,
        map_provider: MapProvider | None = None,
    ) -> PlanDetailOut:
        """纯算法同步重排指定日期节点顺序并重算该日 RouteLeg 与整单费用（零 LLM）。"""
        key = normalize_idempotency_key(idempotency_key)
        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "plan_id": str(plan_id),
                    "day_index": day_index,
                    "place_ids": [str(pid) for pid in payload.place_ids],
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

        replayed = self._check_idempotent_replay(
            actor_id=user_id,
            scope=self._IDEMPOTENCY_SCOPE_REORDER,
            key=key,
            request_hash=request_hash,
        )
        if replayed is not None:
            return PlanDetailOut.model_validate(replayed.response_body)

        itinerary = self.repo.get_itinerary(plan_id)
        if itinerary is None:
            raise NotFound("行程不存在")
        if itinerary.user_id != user_id:
            raise Forbidden("这不是你的行程")
        if itinerary.state != PlanState.READY:
            raise Conflict(
                "这份行程还没生成完，暂时不能微调",
                code="PLAN_NOT_READY",
                details=[{"field": "state", "reason": itinerary.state.value}],
            )
        if not 1 <= day_index <= itinerary.days:
            raise NotFound("指定日期不存在", code="DAY_NOT_FOUND")

        if len(set(payload.place_ids)) != len(payload.place_ids):
            raise ValidationFailed(
                "同一天不能重复安排相同景点",
                details=[{"field": "place_ids", "reason": "存在重复 place_id"}],
            )

        days = self.repo.days_for_itinerary(itinerary.id)
        target_day = next((day for day in days if day.day_index == day_index), None)
        if target_day is None:
            raise NotFound("指定日期不存在", code="DAY_NOT_FOUND")

        lookup = places or catalog_place_source(self.db)
        resolved_views: dict[uuid.UUID, PlaceView] = {}
        for pid in payload.place_ids:
            view = lookup(pid)
            if view is None or str(view.status) != "verified":
                raise ValidationFailed(
                    "包含不存在或尚未核验的景点",
                    details=[{"field": "place_ids", "reason": f"非法点位: {pid}"}],
                )
            resolved_views[pid] = view

        existing_by_place = {
            item.place_id: item for item in target_day.items if item.place_id is not None
        }
        base_prefs = dict(itinerary.preferences or {})
        transports = selected_transports(base_prefs) or ("walk",)
        parts = _day_parts(base_prefs.get("day_parts"), lodging=_wants_lodging(base_prefs))
        if not parts:
            parts = DEFAULT_DAY_PARTS
        start_with_label = _start_point_with_label(base_prefs) if day_index == 1 else None
        provider = map_provider or get_resilient_map_provider()

        prev_pt: GeoPoint | None = (
            GeoPoint(lat=start_with_label[0], lon=start_with_label[1])
            if start_with_label is not None
            else None
        )
        prev_name: str | None = start_with_label[2] if start_with_label is not None else None

        new_items: list[ItineraryItem] = []
        new_day_legs: dict[str, dict[str, Any]] = {}
        for order, pid in enumerate(payload.place_ids, start=1):
            view = resolved_views[pid]
            old_item = existing_by_place.get(pid)
            curr_pt = (
                GeoPoint(lat=float(view.lat), lon=float(view.lon))
                if view.lat is not None and view.lon is not None
                else None
            )
            leg = None
            if prev_pt is not None and curr_pt is not None and prev_name is not None:
                mode = choose_leg_mode(
                    haversine_meters(prev_pt.lat, prev_pt.lon, curr_pt.lat, curr_pt.lon),
                    transports,
                )
                leg = provider.route_leg(
                    prev_pt,
                    curr_pt,
                    origin_name=prev_name,
                    destination_name=view.name,
                    mode=mode,
                )
                new_day_legs[f"{day_index}:{order}"] = leg.model_dump(mode="json")

            part = parts[min(order - 1, len(parts) - 1)]
            if old_item is not None:
                stay_minutes = old_item.stay_minutes
                price_min = old_item.price_min
                price_max = old_item.price_max
                confidence = old_item.confidence
                source_ids = list(old_item.source_ids or [])
                note = old_item.note
            else:
                quote = quote_from_claims(view.claims)
                stay_minutes = 90
                price_min = quote.min_cents
                price_max = quote.max_cents
                confidence = quote.confidence
                # 与 candidates.py:_source_ids 一致：无票价文案但有核实史料时仍保留来源
                source_ids = []
                for sid in (
                    *quote.source_ids,
                    *(s for claim in view.claims for s in claim.source_ids),
                ):
                    if sid and sid not in source_ids:
                        source_ids.append(sid)
                note = quote.reason

            new_items.append(
                ItineraryItem(
                    day_id=target_day.id,
                    order=order,
                    place_id=pid,
                    start_time=_as_time(SLOT_START[part]),
                    stay_minutes=stay_minutes,
                    transport=leg.mode if leg is not None else transports[0],
                    price_min=price_min,
                    price_max=price_max,
                    confidence=confidence,
                    source_ids=source_ids,
                    note=note,
                )
            )
            if curr_pt is not None:
                prev_pt = curr_pt
                prev_name = view.name

        target_day.items.clear()
        self.db.flush()
        target_day.items.extend(new_items)

        # 仅替换当天 legs 缓存，其余天数原封不动；赋新字典确保 SQLAlchemy 脏写。
        existing_meta = (
            dict(base_prefs["_plan_meta"]) if isinstance(base_prefs.get("_plan_meta"), dict) else {}
        )
        old_legs = (
            dict(existing_meta["legs"]) if isinstance(existing_meta.get("legs"), dict) else {}
        )
        prefix = f"{day_index}:"
        merged_legs = {k: v for k, v in old_legs.items() if not k.startswith(prefix)}
        merged_legs.update(new_day_legs)
        existing_meta["legs"] = merged_legs
        itinerary.preferences = {**base_prefs, "_plan_meta": existing_meta}

        if actor is not None:
            audit.write(
                self.db,
                action="plan.day.reorder",
                object_type="itinerary",
                object_id=str(itinerary.id),
                actor_id=actor.id,
                actor_username=actor.username,
                after_hash=audit.AuditService.digest(
                    {"day_index": day_index, "place_ids": [str(p) for p in payload.place_ids]}
                ),
                request_id=request_id,
            )
        self.db.flush()

        detail = self.detail(user_id=user_id, plan_id=plan_id, places=lookup)
        winner = self._remember_idempotent_response(
            actor_id=user_id,
            scope=self._IDEMPOTENCY_SCOPE_REORDER,
            key=key,
            request_hash=request_hash,
            status_code=200,
            body=detail.model_dump(mode="json"),
        )
        if winner is not None:
            return PlanDetailOut.model_validate(winner.response_body)
        return detail

    # ----- 转路线草稿（PL-07） -----------------------------------------------

    def to_draft(
        self,
        *,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        idempotency_key: str,
        port: RouteDraftPort | None = None,
    ) -> uuid.UUID:
        """把一份 READY 的行程转成 routes 模块的草稿，返回草稿 id。

        只允许 READY：生成中的行程内容还是空的，转出来的草稿会是一张白纸；
        失败状态的内容半截，用户看到会以为规划成功了。
        """
        itinerary = self.repo.get_itinerary(plan_id)
        if itinerary is None:
            raise NotFound("行程不存在")
        if itinerary.user_id != user_id:
            raise Forbidden("这不是你的行程")
        if itinerary.state != PlanState.READY:
            raise Conflict(
                "这份行程还没生成完，暂时不能转成草稿",
                code="PLAN_NOT_READY",
                details=[{"field": "state", "reason": itinerary.state.value}],
            )

        spec = draft_spec(itinerary, self.repo.days_for_itinerary(itinerary.id))
        if not spec.nodes:
            raise Conflict(
                "这份行程里没有可转换的点位",
                code="PLAN_EMPTY",
                details=[{"field": "days_plan", "reason": "一个带点位的日程都没有"}],
            )

        drafts = port or routes_draft_port(self.db)
        # 幂等键由行程 id 派生：用户手滑点两次"生成草稿"，落到的还是同一份。
        # 幂等键由「行程 id + 内容摘要」派生：手滑点两次落到同一份草稿，
        # 改了行程内容再点则换新键、生成新草稿（同 key 不同内容会被 routes 判 409）。
        route_key = routes_idempotency_key(itinerary.id, itinerary.input_hash)
        draft_id = drafts.create(owner_id=user_id, spec=spec, idempotency_key=route_key)
        drafts.replace_nodes(
            draft_id=draft_id,
            owner_id=user_id,
            nodes=spec.nodes,
            idempotency_key=f"{route_key}:nodes",
        )
        logger.info(
            "行程转草稿：plan=%s draft=%s nodes=%d", itinerary.id, draft_id, len(spec.nodes)
        )
        return draft_id

    # ----- 后台任务（PL-05） -------------------------------------------------

    def recover_expired_leases(self, *, now: datetime | None = None) -> int:
        moment = now or datetime.now(UTC)
        failed = self.repo.recover_expired_leases(now=moment, max_attempts=MAX_JOB_ATTEMPTS)
        for job in failed:
            # 任务已经判死，行程也得收尾：否则用户看到的是永远转圈的 GENERATING。
            self._fail_plan_of_job(job, error_code=AGENT_FAILED_CODE)
        return len(failed)

    def _fail_plan_of_job(self, job: PlanJob, *, error_code: str) -> None:
        itinerary = self.repo.get_itinerary(job.itinerary_id)
        run = self.db.get(PlanRun, job.run_id)
        if itinerary is None or run is None:
            return
        # 只在生成中收尾：已经 READY/FAILED 的记录不该被一条迟到的事故改回去。
        if run.state is PlanState.GENERATING and itinerary.state is PlanState.GENERATING:
            self.finish_failed(itinerary, run, error_code=error_code)

    def record_crashed_job(self, job_id: uuid.UUID, *, error: str) -> None:
        """执行过程中抛出未处理异常时给任务收尾（worker 捕获后调用）。

        调用方必须先 rollback：异常可能留下半截写入，这里按 id 重新加载任务，
        不能复用调用方手里那个已经失效的实例。回滚也会清掉这次执行的半截步骤，
        下一次重领会从头重跑。
        """
        job = self.repo.get_job(job_id)
        if job is None:
            return
        job.last_error = error[:ERROR_PREVIEW_CHARS]
        job.lease_until = None
        if job.attempts >= MAX_JOB_ATTEMPTS:
            job.state = JobState.FAILED
            self._fail_plan_of_job(job, error_code=AGENT_FAILED_CODE)
            logger.error("任务 %s 连续 %s 次异常退出，已放弃", job_id, job.attempts)
            return
        backoff = JOB_BACKOFF_SECONDS[min(job.attempts - 1, len(JOB_BACKOFF_SECONDS) - 1)]
        job.state = JobState.PENDING
        job.available_at = datetime.now(UTC) + timedelta(seconds=backoff)

    def claim_job(self, *, worker: str, now: datetime | None = None) -> PlanJob | None:
        """领一条任务并标成 RUNNING（不含执行）。

        领活和执行分成两步，是为了让"我领到了"尽快提交：如果领到之后还在同一个
        长事务里跑十几秒的模型调用，这行会被锁到任务结束，别的 worker 只能干等。
        """
        moment = now or datetime.now(UTC)
        self.recover_expired_leases(now=moment)
        return self.repo.claim_next_job(
            now=moment,
            lease_seconds=JOB_LEASE_SECONDS,
            max_attempts=MAX_JOB_ATTEMPTS,
            worker=worker,
        )

    def renew_lease(self, job: PlanJob, *, now: datetime | None = None) -> None:
        """给正在跑的任务把租约往后推一轮（D5）。

        为什么单独提交：续租的意义是"让别人看见我还活着"，只在当前事务里改值
        别的 worker 读不到。代价是这一轮已经落库的东西提前可见——对生成任务无所谓，
        半截结果本来就会被下一次重领清掉。
        """
        moment = now or datetime.now(UTC)
        job.claimed_at = moment
        job.lease_until = moment + timedelta(seconds=JOB_LEASE_SECONDS)
        self.db.commit()

    def execute_job(
        self,
        job: PlanJob,
        *,
        place_source: PlaceSource | None = None,
        places: PlaceFactsSource | None = None,
    ) -> RunResult | None:
        """执行一条已领到的任务，并按结果给任务收尾。

        worker 半路崩了也不怕：租约到期后任务被重领，重领会把上一次留下的
        半截步骤清掉重跑——半截的留痕比没有留痕更容易误导人。
        """
        itinerary = self.repo.get_itinerary(job.itinerary_id)
        run = self.db.get(PlanRun, job.run_id)
        if itinerary is None or run is None:
            # 行程被用户删了，任务已经没有意义：直接判失败，别再重试。
            job.state = JobState.FAILED
            job.last_error = "行程或生成记录已被删除"
            job.lease_until = None
            return None

        for step in self.repo.steps_for_run(run.id):
            self.db.delete(step)
        self.db.flush()
        self._rearm(itinerary, run)

        result = self.run_agents(
            itinerary,
            run,
            place_source=place_source,
            places=places,
            on_step=lambda: self.renew_lease(job),
        )
        if result.ok:
            job.state = JobState.DONE
            job.last_error = None
            job.lease_until = None
            return result

        failed = result.failed_step
        reason = failed.error if failed and failed.error else result.error_code or AGENT_FAILED_CODE
        job.last_error = reason[:ERROR_PREVIEW_CHARS]
        if job.attempts >= MAX_JOB_ATTEMPTS:
            job.state = JobState.FAILED
            job.lease_until = None
            logger.error("行程 %s 的任务已重试 %s 次仍失败，放弃", itinerary.id, job.attempts)
        else:
            # attempts 是"已经试过几次"，第 1 次失败用退避表第一档。
            backoff = JOB_BACKOFF_SECONDS[min(job.attempts - 1, len(JOB_BACKOFF_SECONDS) - 1)]
            job.state = JobState.PENDING
            job.available_at = datetime.now(UTC) + timedelta(seconds=backoff)
            job.lease_until = None
        return result

    def _rearm(self, itinerary: Itinerary, run: PlanRun) -> None:
        """重试前把上一次已经收尾的记录重新打开。

        不走 apply_transition：状态机描述的是用户可见的流转，
        「把失败的一次重新跑」是任务层的重试，硬套状态机会让 FAILED→GENERATING 变成合法边。
        """
        if run.state != PlanState.GENERATING:
            run.state = PlanState.GENERATING
            run.error_code = None
        if itinerary.state != PlanState.GENERATING:
            itinerary.state = PlanState.GENERATING
            itinerary.error_code = None
