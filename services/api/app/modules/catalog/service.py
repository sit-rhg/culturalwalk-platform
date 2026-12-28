# 地点与文化资料 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：Place, PlaceFact, PlaceSource
明确不做：路线编排、发布
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.llm import LLMClient, build_llm
from app.core.deps import CurrentUser
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    decode_cursor,
    encode_cursor,
    encode_payload,
)
from app.modules.audit import service as audit
from app.modules.catalog.models import (
    FactConfidence,
    IdempotencyRecord,
    Place,
    PlaceFact,
    PlaceSource,
    PlaceStatus,
)
from app.modules.catalog.repository import CatalogRepository
from app.modules.catalog.schemas import (
    PendingPlaceFactOut,
    PlaceContributionCreateIn,
    PlaceCreateIn,
    PlaceDetailOut,
    PlaceFactCreateIn,
    PlaceFactModerationIn,
    PlaceFactOut,
    PlaceQaOut,
    SourceIn,
    SourceOut,
)

IDEMPOTENCY_SCOPE_PLACE = "place.create"
IDEMPOTENCY_SCOPE_FACT = "place.fact.create"
IDEMPOTENCY_SCOPE_CONTRIBUTE = "place.fact.contribute"

AUDIT_ACTION_CONTRIBUTE = "place.fact.contribute"
AUDIT_ACTION_CONTRIBUTE_LEGACY = "place.contribution_submitted"
AUDIT_CONTRIBUTE_ACTIONS = (AUDIT_ACTION_CONTRIBUTE, AUDIT_ACTION_CONTRIBUTE_LEGACY)
AUDIT_ACTION_FACT_VERIFIED = "catalog.fact_verified"
AUDIT_ACTION_FACT_REJECTED = "catalog.fact_rejected"
MIN_REJECT_REASON_LEN = 5


def _request_fingerprint(payload: object) -> str:
    """请求体指纹：同 key 不同体是客户端错误，不能当重放把别的结果返回去。

    用规范化 JSON（键排序、UTF-8）算 sha256，避免 dict 顺序影响判定。
    """
    raw = payload if isinstance(payload, dict) else payload.model_dump(mode="json")  # type: ignore[attr-defined]
    canonical = json.dumps(
        raw,
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clean(value: str | None) -> str | None:
    """空串/纯空格等于没传：前端把输入框内容直接拼进 query 时很常见。"""
    if value is None:
        return None
    return value.strip() or None


def _fact_ids_from_raw(raw_ids: Iterable[str]) -> tuple[uuid.UUID, ...]:
    """审计 object_id 是字符串；只把合法 UUID 传给 catalog 的 UUID 字段过滤。"""
    fact_ids: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for raw_id in raw_ids:
        try:
            fact_id = uuid.UUID(raw_id)
        except (TypeError, ValueError):
            continue
        if fact_id not in seen:
            seen.add(fact_id)
            fact_ids.append(fact_id)
    return tuple(fact_ids)


@dataclass(frozen=True)
class VerifiedPlaceFactView:
    """跨模块只读事实视图：屏蔽 ORM 模型，保留价格估算与溯源所需字段。"""

    claim: str
    confidence: str
    source_id: uuid.UUID | None
    source_url: str | None


@dataclass(frozen=True)
class VerifiedPlaceView:
    """跨模块只读点位视图：供 planner 候选加载等上层模块消费，不暴露 Place ORM。"""

    id: uuid.UUID
    name: str
    district: str | None
    lat: float | None
    lon: float | None
    summary: str | None
    culture_tags: tuple[str, ...]
    open_hours: str | None
    facts: tuple[VerifiedPlaceFactView, ...]


class CatalogService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = CatalogRepository(db)

    def list_places(
        self,
        *,
        q: str | None = None,
        district: str | None = None,
        tag: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[Place], str | None]:
        """公开列表：关键词（名称/别名/简介）+ 区 + 主题，三个条件同时生效。"""
        limit = max(1, min(limit, MAX_LIMIT))
        after = decode_cursor(cursor) if cursor else None
        rows = self.repo.list_places(
            q=_clean(q),
            district=_clean(district),
            tag=_clean(tag),
            after=after,
            limit=limit + 1,  # 多取一条判断还有没有下一页
        )
        items = rows[:limit]
        has_more = len(rows) > limit
        next_cursor = encode_cursor(items[-1].created_at, items[-1].id) if has_more else None
        return items, next_cursor

    def get_place(self, place_id: uuid.UUID) -> PlaceDetailOut:
        place = self.repo.get_place(place_id)
        # 草稿按"不存在"处理：404 而不是 200 + status=draft，连存在性都不泄露（必读1 §5 第 9 条）。
        if place is None or place.status != PlaceStatus.VERIFIED:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")
        return _detail_out(place)

    def place_names(self, place_ids: Iterable[str]) -> dict[str, str]:
        """把快照里的 place_id 批量翻成地名，审核页的版本对照才看得出换了哪个点。

        非法 id 和查不到的 id 直接略过，前端会退回显示截断的 id。
        """
        parsed: list[uuid.UUID] = []
        for raw in place_ids:
            try:
                parsed.append(uuid.UUID(str(raw)))
            except ValueError:
                continue
        return self.repo.place_names(parsed)

    def list_verified_places_with_facts(self) -> list[VerifiedPlaceView]:
        """返回全部已核验点位的只读快照（含全部非空事实与来源编号/链接）。

        供 planner 等模块通过服务边界读取候选池，避免跨模块直接 import catalog.models。
        """
        views: list[VerifiedPlaceView] = []
        for place in self.repo.list_verified_places():
            facts: list[VerifiedPlaceFactView] = []
            for fact in place.facts:
                claim = str(getattr(fact, "claim", "") or "")
                if not claim:
                    continue
                source = getattr(fact, "source", None)
                source_url = str(source.url) if source is not None and source.url else None
                facts.append(
                    VerifiedPlaceFactView(
                        claim=claim,
                        confidence=str(
                            getattr(getattr(fact, "confidence", None), "value", "unverified")
                        ),
                        source_id=getattr(fact, "source_id", None),
                        source_url=source_url,
                    )
                )
            views.append(
                VerifiedPlaceView(
                    id=place.id,
                    name=place.name,
                    district=place.district,
                    lat=float(place.lat) if place.lat is not None else None,
                    lon=float(place.lon) if place.lon is not None else None,
                    summary=place.summary,
                    culture_tags=tuple(str(tag) for tag in (place.culture_tags or [])),
                    open_hours=place.open_hours,
                    facts=tuple(facts),
                )
            )
        return views

    # ---------- 幂等 ----------

    def _start_idempotent(
        self,
        *,
        actor: CurrentUser,
        scope: str,
        key: str | None,
        payload: object,
        object_type: str,
        load: Callable[[IdempotencyRecord], Any | None],
    ) -> tuple[IdempotencyRecord | None, Any | None]:
        """返回 (待回填的预占记录, 重放结果)，两者至多一个非 None。

        预占必须发生在创建对象之前：两个并发同 key 请求都通过「查不到」之后，
        只能由 (actor_id, scope, key) 的唯一约束裁决，败者回退到读已提交的记录。
        预占行在事务提交前对别人不可见，所以不会把半成品响应返回给任何人。
        """
        if not key:
            return None, None
        # CurrentUser.id 来自 JWT 的 sub，是字符串；列是 Uuid，查询前要转回来。
        actor_id = uuid.UUID(str(actor.id))
        request_hash = _request_fingerprint(payload)
        record = self.repo.get_idempotency(actor_id=actor_id, scope=scope, key=key)
        if record is not None:
            return None, self._replay(record, request_hash=request_hash, load=load)
        try:
            with self.db.begin_nested():
                record = IdempotencyRecord(
                    actor_id=actor_id,
                    scope=scope,
                    key=key,
                    request_hash=request_hash,
                    object_type=object_type,
                )
                self.db.add(record)
        except IntegrityError:
            # 并发同 key：胜者已经提交，读到它的结果再按指纹判断是重放还是冲突。
            record = self.repo.get_idempotency(actor_id=actor_id, scope=scope, key=key)
            if record is None:
                raise
            return None, self._replay(record, request_hash=request_hash, load=load)
        return record, None

    def _replay(
        self,
        record: IdempotencyRecord,
        *,
        request_hash: str,
        load: Callable[[IdempotencyRecord], Any | None],
    ) -> Any:
        if record.request_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一个请求体，请换一个新的",
                code="IDEMPOTENCY_KEY_REUSED",
            )
        if record.object_id is None:
            # 预占行只有在事务提交后才可见，正常路径不会走到这里；
            # 真到了说明上一次提交把半成品留下了，宁可让客户端重试也不要返回空对象。
            raise Conflict("上一次请求仍在处理中，请稍后重试", code="IDEMPOTENCY_IN_PROGRESS")
        obj = load(record)
        if obj is None:
            raise Conflict(
                "幂等键对应的对象已被删除，请换一个新的 Idempotency-Key",
                code="IDEMPOTENCY_KEY_REUSED",
            )
        return obj

    def _finish_idempotent(self, record: IdempotencyRecord | None, object_id: uuid.UUID) -> None:
        if record is None:
            return
        record.object_id = object_id
        self.db.flush()

    # ---------- 写 ----------

    def create_place(
        self,
        payload: PlaceCreateIn,
        *,
        actor: CurrentUser,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> Place:
        """新增地点，落在 draft：编辑器补完来源、核对坐标后才由审核流程置 verified。

        坐标用 Decimal 而不是 float 落库：经纬度是标识符，float 的末位误差会让点位漂移。
        带 Idempotency-Key 时先查首次记录：命中直接返回同一个 Place，不再写第二行。
        """
        record, replayed = self._start_idempotent(
            actor=actor,
            scope=IDEMPOTENCY_SCOPE_PLACE,
            key=idempotency_key,
            payload=payload,
            object_type="place",
            load=lambda item: self.repo.get_place(item.object_id) if item.object_id else None,
        )
        if replayed is not None:
            return replayed

        place = Place(
            name=payload.name,
            district=_clean(payload.district),
            lat=Decimal(str(payload.lat)),
            lon=Decimal(str(payload.lon)),
            crs=payload.crs,
            summary=_clean(payload.summary),
            culture_tags=list(payload.culture_tags),
            status=PlaceStatus.DRAFT,
        )
        self.repo.add_place(place)
        audit.write(
            self.db,
            action="place.create",
            object_type="place",
            object_id=str(place.id),
            actor_id=actor.id,
            actor_username=actor.username,
            after_hash=audit.AuditService.digest(payload.model_dump()),
            request_id=request_id,
        )
        self._finish_idempotent(record, place.id)
        return place

    def update_status(
        self,
        place_id: uuid.UUID,
        *,
        status: str,
        actor: CurrentUser,
        request_id: str | None = None,
    ) -> PlaceDetailOut:
        """改收录状态：草稿补完资料后置 verified（发布），发布错了撤回成 draft（D9）。

        以前没有任何端点能做这一步：新建的地点永远停在 draft，公开列表永远看不到，
        只能进数据库手改——那等于把审核动作变成手工运维。

        重复点「发布」不报错（幂等）：前端按钮点两下不该给用户一个 409。
        状态没变时不写审计，避免日志里出现一串「发布→发布」的噪音。
        """
        place = self.repo.get_place(place_id)
        if place is None:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")

        target = PlaceStatus(status)
        if place.status == target:
            return _detail_out(place)

        before = str(place.status)
        place.status = target
        audit.write(
            self.db,
            action="place.status",
            object_type="place",
            object_id=str(place.id),
            actor_id=actor.id,
            actor_username=actor.username,
            before_hash=audit.AuditService.digest({"status": before}),
            after_hash=audit.AuditService.digest({"status": str(target)}),
            request_id=request_id,
        )
        self.db.flush()
        return _detail_out(place)

    def add_fact(
        self,
        place_id: uuid.UUID,
        payload: PlaceFactCreateIn,
        *,
        actor: CurrentUser,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> PlaceFactOut:
        """给地点补一条文化资料，同时落它的来源。

        来源必填由 schema 保证（422）；这里再判一次地点存在，避免给不存在的点位
        挂一条永远读不到的 fact。幂等重放返回同一个 fact，不会重复挂来源。
        """
        # 指纹必须纳入 place_id：同 key 换地点重放报 409，不跨地点错放。
        fingerprint_payload = {"place_id": str(place_id), **payload.model_dump(mode="json")}
        record, replayed = self._start_idempotent(
            actor=actor,
            scope=IDEMPOTENCY_SCOPE_FACT,
            key=idempotency_key,
            payload=fingerprint_payload,
            object_type="place_fact",
            load=lambda item: self.repo.get_fact(item.object_id) if item.object_id else None,
        )
        if replayed is not None:
            return _fact_out(replayed)

        place = self.repo.get_place(place_id)
        if place is None:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")

        source, created = _source_for(self, payload.source)
        # 产品红线仍然在：标成「已核实」却没给来源，就是把模型编的内容当事实写。
        # schema 不再强制（契约里 source 可选），所以这条规则必须留在这里，
        # 而且给字段级说明，前端能直接指着 source 输入框提示（D6）。
        if payload.confidence == "verified" and source is None:
            raise ValidationFailed(
                "已核实的说法必须带来源",
                details=[{"field": "source", "reason": "confidence=verified 时必须提供来源"}],
            )

        fact = PlaceFact(
            place_id=place.id,
            claim=payload.claim,
            confidence=FactConfidence(payload.confidence),
            source=source,
            created_at=datetime.now(UTC),
        )
        # 没有来源的 fact 照样入库：它是内部备忘/待补资料，读接口不会把它放出去。
        if created and source is not None:
            self.repo.add_source(source)
        self.repo.add_fact(fact)
        audit.write(
            self.db,
            action="place.fact.create",
            object_type="place_fact",
            object_id=str(fact.id),
            actor_id=actor.id,
            actor_username=actor.username,
            after_hash=audit.AuditService.digest(
                {
                    "place_id": str(place.id),
                    "claim": payload.claim,
                    "confidence": payload.confidence,
                    "source_url": source.url if source is not None else None,
                }
            ),
            request_id=request_id,
        )
        self._finish_idempotent(record, fact.id)
        return _fact_out(fact)

    def contribute_fact(
        self,
        place_id: uuid.UUID,
        payload: PlaceContributionCreateIn,
        *,
        actor: CurrentUser,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> PlaceFactOut:
        """普通登录用户补充待核实事实与来源：只开放给已核验点位，强制 unverified。"""
        fingerprint_payload = {"place_id": str(place_id), **payload.model_dump(mode="json")}
        record, replayed = self._start_idempotent(
            actor=actor,
            scope=IDEMPOTENCY_SCOPE_CONTRIBUTE,
            key=idempotency_key,
            payload=fingerprint_payload,
            object_type="place_fact",
            load=lambda item: self.repo.get_fact(item.object_id) if item.object_id else None,
        )
        if replayed is not None:
            return _fact_out(replayed)

        place = self.repo.get_place(place_id)
        # 只能给已核验（公开可见）点位补充；草稿点位按不存在处理，不泄露存在性。
        if place is None or place.status != PlaceStatus.VERIFIED:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")

        source, created = _source_for(self, payload.source)
        fact = PlaceFact(
            place_id=place.id,
            claim=payload.claim,
            confidence=FactConfidence.UNVERIFIED,
            source=source,
            created_at=datetime.now(UTC),
        )
        if created and source is not None:
            self.repo.add_source(source)
        self.repo.add_fact(fact)
        audit.write(
            self.db,
            action=AUDIT_ACTION_CONTRIBUTE,
            object_type="place_fact",
            object_id=str(fact.id),
            actor_id=actor.id,
            actor_username=actor.username,
            after_hash=audit.AuditService.digest(
                {
                    "place_id": str(place.id),
                    "claim": payload.claim,
                    "confidence": FactConfidence.UNVERIFIED.value,
                    "source_id": str(source.id) if source is not None else None,
                    "source_url": source.url if source is not None else None,
                }
            ),
            request_id=request_id,
        )
        self._finish_idempotent(record, fact.id)
        return _fact_out(fact)

    # ---------- 后台文化线索三态核验（零迁移 + 审计回查） ----------

    def list_facts_for_moderation(
        self,
        *,
        status: Literal["pending", "verified", "rejected"] = "pending",
        q: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[PendingPlaceFactOut], str | None]:
        limit = max(1, min(limit, MAX_LIMIT))
        cleaned_q = _clean(q)
        if status == "rejected":
            return self._list_rejected_facts(q=cleaned_q, cursor=cursor, limit=limit)

        after = decode_cursor(cursor) if cursor else None
        confidences = (
            (FactConfidence.UNVERIFIED,)
            if status == "pending"
            else (FactConfidence.VERIFIED, FactConfidence.LIKELY)
        )
        submitter_fact_ids: tuple[uuid.UUID, ...] = ()
        if cleaned_q:
            raw_ids = audit.AuditService(self.db).match_latest_actor_object_ids(
                object_type="place_fact",
                actions=AUDIT_CONTRIBUTE_ACTIONS,
                q=cleaned_q,
            )
            submitter_fact_ids = _fact_ids_from_raw(raw_ids)
        rows = self.repo.list_facts_for_moderation(
            confidences=confidences,
            q=cleaned_q,
            after=after,
            limit=limit + 1,
            submitter_fact_ids=submitter_fact_ids,
        )
        page_rows = rows[:limit]
        has_more = len(rows) > limit
        next_cursor = (
            encode_cursor(_as_utc(page_rows[-1][0].created_at), page_rows[-1][0].id)
            if has_more and page_rows
            else None
        )
        if not page_rows:
            return [], None

        submitted_map, verified_map = self._load_fact_audit_context(
            [str(fact.id) for fact, _ in page_rows]
        )
        items = [
            _moderation_out(
                fact,
                place,
                submitted_by=submitted_map.get(str(fact.id)),
                verified_meta=verified_map.get(str(fact.id)),
            )
            for fact, place in page_rows
        ]
        return items, next_cursor

    def moderate_fact(
        self,
        place_id: uuid.UUID,
        fact_id: uuid.UUID,
        payload: PlaceFactModerationIn,
        *,
        actor: CurrentUser,
        request_id: str | None = None,
    ) -> PendingPlaceFactOut:
        fact = self.repo.get_fact(fact_id)
        if fact is None or fact.place_id != place_id:
            raise NotFound("文化线索不存在", code="FACT_NOT_FOUND")
        place = self.repo.get_place(place_id)
        if place is None:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")

        submitted_map, verified_map = self._load_fact_audit_context([str(fact.id)])
        submitted_by = submitted_map.get(str(fact.id))
        previous_verified = verified_map.get(str(fact.id))

        if payload.action == "approve":
            return self._approve_fact(
                fact,
                place,
                target_confidence=payload.target_confidence,
                verify_note=_clean(payload.verify_note),
                submitted_by=submitted_by,
                previous_verified=previous_verified,
                actor=actor,
                request_id=request_id,
            )

        return self._reject_fact(
            fact,
            place,
            reject_reason=_clean(payload.reject_reason),
            submitted_by=submitted_by,
            actor=actor,
            request_id=request_id,
        )

    def _approve_fact(
        self,
        fact: PlaceFact,
        place: Place,
        *,
        target_confidence: Literal["verified", "likely"],
        verify_note: str | None,
        submitted_by: str | None,
        previous_verified: tuple[str | None, datetime] | None,
        actor: CurrentUser,
        request_id: str | None,
    ) -> PendingPlaceFactOut:
        if target_confidence == "verified" and fact.source_id is None:
            raise ValidationFailed(
                "已核实的说法必须带来源",
                details=[{"field": "source", "reason": "无权威出处不可升为 verified"}],
            )
        target = FactConfidence(target_confidence)
        # 状态未变且没有新核验说明时按幂等直接回显，避免重复点确认刷审计噪音。
        if fact.confidence == target and verify_note is None:
            return _moderation_out(
                fact,
                place,
                submitted_by=submitted_by,
                verified_meta=previous_verified,
            )

        before_confidence = str(fact.confidence)
        fact.confidence = target
        self.db.flush()

        now = datetime.now(UTC)
        snapshot = {
            "place_id": str(place.id),
            "place_name": place.name,
            "topic": _topic_of(place),
            "claim": fact.claim,
            "confidence": str(fact.confidence),
            "verify_note": verify_note,
            "submitted_by": submitted_by,
            "source": _source_snapshot(fact.source),
        }
        audit.write(
            self.db,
            action=AUDIT_ACTION_FACT_VERIFIED,
            object_type="place_fact",
            object_id=str(fact.id),
            actor_id=actor.id,
            actor_username=actor.username,
            before_hash=audit.AuditService.digest({"confidence": before_confidence}),
            after_hash=audit.AuditService.digest({"confidence": str(target), "note": verify_note}),
            reason=json.dumps(snapshot, ensure_ascii=False),
            request_id=request_id,
            created_at=now,
        )
        return _moderation_out(
            fact,
            place,
            submitted_by=submitted_by,
            verified_meta=(verify_note, now),
        )

    def _reject_fact(
        self,
        fact: PlaceFact,
        place: Place,
        *,
        reject_reason: str | None,
        submitted_by: str | None,
        actor: CurrentUser,
        request_id: str | None,
    ) -> PendingPlaceFactOut:
        if not reject_reason or len(reject_reason) < MIN_REJECT_REASON_LEN:
            raise ValidationFailed(
                "驳回理由至少需要 5 个字符",
                details=[{"field": "reject_reason", "reason": "去除首尾空白后至少 5 个字符"}],
            )
        if fact.confidence == FactConfidence.VERIFIED:
            raise Conflict(
                "已核实的核心史实不可通过此接口直接驳回删除",
                code="FACT_ALREADY_VERIFIED",
            )

        now = datetime.now(UTC)
        out = PendingPlaceFactOut(
            fact_id=fact.id,
            place_id=place.id,
            place_name=place.name,
            topic=_topic_of(place),
            claim=fact.claim,
            confidence=str(fact.confidence),  # type: ignore[arg-type]
            source=SourceOut.model_validate(fact.source) if fact.source is not None else None,
            submitted_by=submitted_by,
            review_note=None,
            reject_reason=reject_reason,
            updated_at=now,
        )
        snapshot = {
            "fact_id": str(out.fact_id),
            "place_id": str(out.place_id),
            "place_name": out.place_name,
            "topic": out.topic,
            "claim": out.claim,
            "confidence": out.confidence,
            "source": _source_snapshot(fact.source),
            "submitted_by": submitted_by,
            "reject_reason": reject_reason,
        }
        audit.write(
            self.db,
            action=AUDIT_ACTION_FACT_REJECTED,
            object_type="place_fact",
            object_id=str(fact.id),
            actor_id=actor.id,
            actor_username=actor.username,
            before_hash=audit.AuditService.digest(snapshot),
            reason=json.dumps(snapshot, ensure_ascii=False),
            request_id=request_id,
            created_at=now,
        )
        self.repo.delete_fact(fact)
        return out

    def _list_rejected_facts(
        self,
        *,
        q: str | None,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[PendingPlaceFactOut], str | None]:
        audit_svc = audit.AuditService(self.db)
        matched: list[tuple[PendingPlaceFactOut, Any]] = []
        scan_cursor = cursor
        needle = q.lower() if q else None
        batch_size = limit if needle is None else MAX_LIMIT

        while True:
            page = audit_svc.page(
                object_type="place_fact",
                action=AUDIT_ACTION_FACT_REJECTED,
                cursor=scan_cursor,
                limit=batch_size,
            )
            for row in page.items:
                item = _rejected_item_from_audit(row)
                if item is None:
                    continue
                if needle is not None and not _matches_keyword(item, needle):
                    continue
                matched.append((item, row))
                if len(matched) > limit:
                    break
            if len(matched) > limit or page.next_cursor is None:
                break
            scan_cursor = page.next_cursor

        page_pairs = matched[:limit]
        has_more = len(matched) > limit
        next_cursor = (
            encode_payload(
                {"c": _as_utc(page_pairs[-1][1].created_at).isoformat(), "i": page_pairs[-1][1].id}
            )
            if has_more and page_pairs
            else None
        )
        return [item for item, _ in page_pairs], next_cursor

    # ---------- 站点级受控史料 AI 问答（CD-07） ----------

    def ask_place(
        self,
        place_id: uuid.UUID,
        question: str,
        *,
        llm: LLMClient | None = None,
    ) -> PlaceQaOut:
        """严格仅依据目标已核验地点的 verified/likely 带来源史料作答。"""
        place = self.repo.get_place(place_id)
        if place is None or place.status != PlaceStatus.VERIFIED:
            raise NotFound("地点不存在", code="PLACE_NOT_FOUND")

        cleaned_question = question.strip()
        # 严格排除 unverified 线索与无来源备忘，防止未核实说法污染考据回答。
        trusted_facts = [
            fact
            for fact in place.facts
            if fact.confidence in {FactConfidence.VERIFIED, FactConfidence.LIKELY}
            and fact.source is not None
        ]
        if not trusted_facts:
            return PlaceQaOut(
                answer="现有已核实文献暂未记载该问题相关史实。",
                citations=[],
                grounded=False,
                degraded=False,
            )

        fact_map = {str(fact.id): fact for fact in trusted_facts}
        context_lines = [
            f"地点：{place.name}（{place.district or '长沙市'}）",
            f"简介：{place.summary or '暂无'}",
            "已核实史料白名单（仅允许引用下列编号）：",
        ]
        for fact in trusted_facts:
            src_title = fact.source.title if fact.source is not None else "未知来源"
            publisher = (
                f"/{fact.source.publisher}"
                if fact.source is not None and fact.source.publisher
                else ""
            )
            context_lines.append(
                f"- id={fact.id} [{fact.confidence.value}] "
                f"{fact.claim}（来源：{src_title}{publisher}）"
            )
        system_prompt = (
            "你是严谨的地方史考据导览助手。只能依据用户提供的「已核实史料白名单」回答问题，"
            "严禁编造或引入外部未核实信息。若白名单不足以回答，必须将 grounded 设为 false，"
            "answer 写「现有已核实文献暂未记载该问题相关史实。」且 cited_fact_ids 为 []。"
            "仅输出裸 JSON 对象（不要使用 Markdown 代码块）："
            '{"answer":"...","cited_fact_ids":["..."],"grounded":true}'
        )
        user_prompt = "\n".join(context_lines) + f"\n\n游客提问：{cleaned_question}"

        client = llm or build_llm()
        result = client.complete(user_prompt, system=system_prompt)
        parsed = _parse_qa_json(result.text)
        if result.degraded or result.provider == "fake" or parsed is None:
            return _fallback_qa_answer(trusted_facts, cleaned_question)

        raw_answer = parsed.get("answer")
        answer = raw_answer.strip() if isinstance(raw_answer, str) else ""
        if not answer:
            return _fallback_qa_answer(trusted_facts, cleaned_question)

        raw_grounded = parsed.get("grounded") is True
        raw_ids = parsed.get("cited_fact_ids")
        cited: list[PlaceFactOut] = []
        seen: set[str] = set()
        if isinstance(raw_ids, list):
            for raw_id in raw_ids:
                fid = str(raw_id)
                if fid in fact_map and fid not in seen:
                    seen.add(fid)
                    cited.append(_fact_out(fact_map[fid]))

        if not raw_grounded or not cited:
            return PlaceQaOut(
                answer=answer if not raw_grounded else "现有已核实文献暂未记载该问题相关史实。",
                citations=[],
                grounded=False,
                degraded=False,
            )

        return PlaceQaOut(
            answer=answer,
            citations=cited,
            grounded=True,
            degraded=False,
        )

    def _load_fact_audit_context(
        self, fact_ids: list[str]
    ) -> tuple[dict[str, str], dict[str, tuple[str | None, datetime]]]:
        """批量回填提交人与最新核验说明，避免列表页 N+1 查审计表。"""
        rows = audit.AuditService(self.db).list_by_object_ids(
            object_type="place_fact",
            object_ids=fact_ids,
            actions=(*AUDIT_CONTRIBUTE_ACTIONS, AUDIT_ACTION_FACT_VERIFIED),
        )
        submitted_map: dict[str, str] = {}
        verified_map: dict[str, tuple[str | None, datetime]] = {}
        for row in rows:
            if row.action in AUDIT_CONTRIBUTE_ACTIONS and row.object_id not in submitted_map:
                actor_label = row.actor.username or row.actor.id
                if actor_label:
                    submitted_map[row.object_id] = actor_label
            elif row.action == AUDIT_ACTION_FACT_VERIFIED and row.object_id not in verified_map:
                meta = _parse_audit_json(row.reason)
                note = meta.get("verify_note") if isinstance(meta.get("verify_note"), str) else None
                if note is None and row.reason and not meta:
                    note = row.reason
                verified_map[row.object_id] = (note, _as_utc(row.created_at))
        return submitted_map, verified_map


def _source_for(
    service: CatalogService, incoming: SourceIn | None
) -> tuple[PlaceSource | None, bool]:
    """来源去重 + 补齐溯源字段（D7/D8）。返回 (来源, 是否新建)。

    同一本书/同一个链接被补了第二条 fact 时不再新插一行，否则「这条来源支撑
    了多少条说法」永远算不出来；accessed_at 记「这次核对是哪一天」（网页会改版），
    license 留着以后判断能不能转载。
    """
    if incoming is None:
        return None, False
    title_text = (incoming.title or "").strip()
    url_text = (incoming.url or "").strip()
    if not (title_text or url_text or (incoming.publisher or "").strip() or incoming.license):
        # 传了个空对象等于没填，别凭空造一行「未命名来源」。
        return None, False
    # place_sources.title 只有 255 列宽，而 url 允许 2048：直接把长链接当标题
    # 写库会在真实数据库上截断报错，所以只在标题长度内取用（去重键也用它）。
    title = (title_text or url_text or "未命名来源")[:255]
    existing = service.repo.find_source(title=title, url=url_text or None)
    if existing is not None:
        # 老行缺授权信息时用新填的补上；已有值不覆盖（不拿新说法改历史记录）。
        if incoming.license and not existing.license:
            existing.license = incoming.license
        return existing, False
    return (
        PlaceSource(
            title=title,
            url=url_text or None,
            publisher=incoming.publisher,
            accessed_at=datetime.now(UTC),
            license=incoming.license,
        ),
        True,
    )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _topic_of(place: Place) -> str | None:
    tags = list(place.culture_tags or [])
    return tags[0] if tags else None


def _source_snapshot(source: PlaceSource | None) -> dict[str, Any] | None:
    if source is None:
        return None
    return SourceOut.model_validate(source).model_dump(mode="json")


def _parse_audit_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _moderation_out(
    fact: PlaceFact,
    place: Place,
    *,
    submitted_by: str | None,
    verified_meta: tuple[str | None, datetime] | None,
) -> PendingPlaceFactOut:
    review_note = verified_meta[0] if verified_meta is not None else None
    updated_at = verified_meta[1] if verified_meta is not None else _as_utc(fact.created_at)
    return PendingPlaceFactOut(
        fact_id=fact.id,
        place_id=place.id,
        place_name=place.name,
        topic=_topic_of(place),
        claim=fact.claim,
        confidence=str(fact.confidence),  # type: ignore[arg-type]
        source=SourceOut.model_validate(fact.source) if fact.source is not None else None,
        submitted_by=submitted_by,
        review_note=review_note,
        reject_reason=None,
        updated_at=updated_at,
    )


def _rejected_item_from_audit(row: Any) -> PendingPlaceFactOut | None:
    meta = _parse_audit_json(row.reason)
    raw_place_id = meta.get("place_id")
    raw_fact_id = meta.get("fact_id") or row.object_id
    try:
        fact_uuid = uuid.UUID(str(raw_fact_id))
        place_uuid = uuid.UUID(str(raw_place_id))
    except (TypeError, ValueError):
        return None
    raw_source = meta.get("source")
    source_out = SourceOut.model_validate(raw_source) if isinstance(raw_source, dict) else None
    raw_conf = str(meta.get("confidence") or FactConfidence.UNVERIFIED.value)
    if raw_conf not in {"verified", "likely", "unverified"}:
        raw_conf = FactConfidence.UNVERIFIED.value
    return PendingPlaceFactOut(
        fact_id=fact_uuid,
        place_id=place_uuid,
        place_name=str(meta.get("place_name") or ""),
        topic=meta.get("topic") if isinstance(meta.get("topic"), str) else None,
        claim=str(meta.get("claim") or ""),
        confidence=raw_conf,  # type: ignore[arg-type]
        source=source_out,
        submitted_by=meta.get("submitted_by")
        if isinstance(meta.get("submitted_by"), str)
        else None,
        review_note=None,
        reject_reason=meta.get("reject_reason")
        if isinstance(meta.get("reject_reason"), str)
        else None,
        updated_at=_as_utc(row.created_at),
    )


def _matches_keyword(item: PendingPlaceFactOut, needle: str) -> bool:
    haystacks = [
        item.place_name,
        item.claim,
        item.source.title if item.source is not None else "",
        item.submitted_by or "",
        item.reject_reason or "",
    ]
    return any(needle in text.lower() for text in haystacks)


def _parse_qa_json(raw: str | None) -> dict[str, Any] | None:
    """容错解析 LLM JSON（剥离偶发的 Markdown 代码围栏），校验核心字段存在。"""
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict) or "answer" not in parsed:
        return None
    return parsed


def _fallback_qa_answer(trusted_facts: list[PlaceFact], question: str) -> PlaceQaOut:
    """LLM 不可用/降级时基于关键词匹配核实史料生成有据兜底回复，诚实标 degraded=True。"""
    tokens = {
        question[i : i + 2]
        for i in range(max(0, len(question) - 1))
        if question[i : i + 2].strip() and len(question[i : i + 2].strip()) == 2
    }
    scored = sorted(
        trusted_facts,
        key=lambda fact: (
            -sum(1 for tok in tokens if tok in fact.claim),
            0 if fact.confidence == FactConfidence.VERIFIED else 1,
        ),
    )
    matched = [f for f in scored if sum(1 for tok in tokens if tok in f.claim) > 0]
    picked = (matched or scored)[:3]
    summary = "；".join(f.claim for f in picked)
    return PlaceQaOut(
        answer=f"（离线史料摘录）根据已核实文献：{summary}",
        citations=[_fact_out(f) for f in picked],
        grounded=True,
        degraded=True,
    )


def _fact_out(fact: PlaceFact) -> PlaceFactOut:
    """fact → 契约形状：库里是单条 source，读接口是数组。"""
    return PlaceFactOut(
        id=fact.id,
        claim=fact.claim,
        confidence=str(fact.confidence),
        sources=[SourceOut.model_validate(fact.source)] if fact.source is not None else [],
    )


def _detail_out(place: Place) -> PlaceDetailOut:
    """事实 → 来源的展开在这里做：契约里 PlaceFact.sources 是数组，库里存的是单条 source_id。

    只回显挂了来源的 fact：必读1「数据要求」与 docs/01 §2.2 都写明
    「没有来源的 fact 不进公开内容」，所以内部备忘类说法连 sources=[] 都不该出现在这里。
    """
    visible_facts = [fact for fact in place.facts if fact.source is not None]
    return PlaceDetailOut(
        id=place.id,
        name=place.name,
        district=place.district,
        lat=float(place.lat),
        lon=float(place.lon),
        summary=place.summary,
        culture_tags=list(place.culture_tags or []),
        status=str(place.status),
        crs=place.crs,
        facts=[
            PlaceFactOut(
                id=fact.id,
                claim=fact.claim,
                confidence=str(fact.confidence),
                sources=[SourceOut.model_validate(fact.source)],
            )
            for fact in visible_facts
        ],
        open_hours=place.open_hours,
        open_hours_verified_at=place.open_hours_verified_at,
    )
