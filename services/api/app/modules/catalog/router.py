# 地点与文化资料 · HTTP 入口
"""只做编解码与依赖注入。业务规则一律写进 service.py。

契约以 docs/api/openapi.yaml 为准，本文件只负责把端点挂上去。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.core.db import DbDep
from app.core.deps import CurrentUserDep, EditorDep, IdempotencyKey, OptionalUserDep
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from app.core.ratelimit import rate_limit_dep
from app.modules.catalog.schemas import (
    PendingPlaceFactOut,
    PendingPlaceFactPageOut,
    PlaceContributionCreateIn,
    PlaceCreateIn,
    PlaceDetailOut,
    PlaceFactCreateIn,
    PlaceFactModerationIn,
    PlaceFactOut,
    PlaceListOut,
    PlaceOut,
    PlaceQaIn,
    PlaceQaOut,
    PlaceStatusUpdateIn,
)
from app.modules.catalog.service import CatalogService

router = APIRouter(prefix="/places", tags=["places"])


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("", summary="地点列表", response_model=PlaceListOut)
def list_places(
    db: DbDep,
    q: Annotated[str | None, Query(description="关键词，匹配名称/别名/简介")] = None,
    district: Annotated[str | None, Query(description="行政区，如「岳麓区」")] = None,
    tag: Annotated[str | None, Query(description="主题标签，如「红色」")] = None,
    cursor: Annotated[str | None, Query(description="上一页返回的 next_cursor")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> PlaceListOut:
    items, next_cursor = CatalogService(db).list_places(
        q=q, district=district, tag=tag, cursor=cursor, limit=limit
    )
    return PlaceListOut(
        items=[PlaceOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.post(
    "",
    response_model=PlaceOut,
    status_code=201,
    summary="新增地点（编辑）",
    responses={403: {"description": "需要编辑/管理员权限"}},
)
def create_place(
    payload: PlaceCreateIn,
    user: EditorDep,
    db: DbDep,
    request: Request,
    idempotency_key: IdempotencyKey,
) -> PlaceOut:
    place = CatalogService(db).create_place(
        payload, actor=user, request_id=_request_id(request), idempotency_key=idempotency_key
    )
    return PlaceOut.model_validate(place)


@router.get(
    "/facts/pending",
    response_model=PendingPlaceFactPageOut,
    summary="后台文化线索三态分页查询（编辑）",
    responses={403: {"description": "需要编辑/管理员权限"}},
)
def list_pending_facts(
    user: EditorDep,
    db: DbDep,
    status: Annotated[
        Literal["pending", "verified", "rejected"],
        Query(description="线索状态：pending / verified / rejected"),
    ] = "pending",
    q: Annotated[str | None, Query(max_length=80, description="关键词")] = None,
    cursor: Annotated[str | None, Query(description="上一页返回的 next_cursor")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> PendingPlaceFactPageOut:
    # 必须注册在 /{place_id} 之前，避免路径字面量 "facts" 被当成 UUID 参数拦截。
    del user
    items, next_cursor = CatalogService(db).list_facts_for_moderation(
        status=status, q=q, cursor=cursor, limit=limit
    )
    return PendingPlaceFactPageOut(items=items, next_cursor=next_cursor)


@router.get("/{place_id}", summary="地点详情（含事实与来源）", response_model=PlaceDetailOut)
def get_place(place_id: uuid.UUID, db: DbDep) -> PlaceDetailOut:
    return CatalogService(db).get_place(place_id)


@router.patch(
    "/{place_id}",
    summary="改收录状态：草稿 ↔ 已核实（编辑）",
    response_model=PlaceDetailOut,
    responses={
        403: {"description": "需要编辑/管理员权限"},
        404: {"description": "地点不存在"},
    },
)
def update_place_status(
    place_id: uuid.UUID,
    payload: PlaceStatusUpdateIn,
    user: EditorDep,
    db: DbDep,
    request: Request,
) -> PlaceDetailOut:
    """把草稿点位发布成 verified，或把误发布的地点撤回成 draft。

    没有这个端点时，新建的地点永远停在 draft、公开列表永远读不到，
    只能进库手改——审核动作变成手工运维，也没人知道是谁改的（D9）。
    """
    return CatalogService(db).update_status(
        place_id,
        status=payload.status,
        actor=user,
        request_id=_request_id(request),
    )


@router.post(
    "/{place_id}/facts",
    response_model=PlaceFactOut,
    status_code=201,
    summary="新增文化资料与来源（编辑）",
    responses={403: {"description": "需要编辑/管理员权限"}},
)
def create_place_fact(
    place_id: uuid.UUID,
    payload: PlaceFactCreateIn,
    user: EditorDep,
    db: DbDep,
    request: Request,
    idempotency_key: IdempotencyKey,
) -> PlaceFactOut:
    return CatalogService(db).add_fact(
        place_id,
        payload,
        actor=user,
        request_id=_request_id(request),
        idempotency_key=idempotency_key,
    )


@router.patch(
    "/{place_id}/facts/{fact_id}",
    response_model=PendingPlaceFactOut,
    summary="编辑核验升格或驳回文化线索（编辑）",
    responses={
        403: {"description": "需要编辑/管理员权限"},
        404: {"description": "地点或线索不存在"},
        409: {"description": "已核实核心史实不可驳回"},
    },
)
def moderate_place_fact(
    place_id: uuid.UUID,
    fact_id: uuid.UUID,
    payload: PlaceFactModerationIn,
    user: EditorDep,
    db: DbDep,
    request: Request,
) -> PendingPlaceFactOut:
    return CatalogService(db).moderate_fact(
        place_id,
        fact_id,
        payload,
        actor=user,
        request_id=_request_id(request),
    )


@router.post(
    "/{place_id}/contributions",
    response_model=PlaceFactOut,
    status_code=201,
    summary="普通用户补充待核实事实与来源",
)
def contribute_place_fact(
    place_id: uuid.UUID,
    payload: PlaceContributionCreateIn,
    user: CurrentUserDep,
    db: DbDep,
    request: Request,
    idempotency_key: IdempotencyKey,
) -> PlaceFactOut:
    return CatalogService(db).contribute_fact(
        place_id,
        payload,
        actor=user,
        request_id=_request_id(request),
        idempotency_key=idempotency_key,
    )


@router.post(
    "/{place_id}/qa",
    response_model=PlaceQaOut,
    summary="站点级受控史料 AI 考据问答（允许访客）",
    dependencies=[Depends(rate_limit_dep("ai_ask", "ai_ask_rpm"))],
    responses={
        404: {"description": "地点不存在或尚未发布"},
        429: {"description": "请求过于频繁"},
    },
)
def ask_place_qa(
    place_id: uuid.UUID,
    payload: PlaceQaIn,
    user: OptionalUserDep,
    db: DbDep,
) -> PlaceQaOut:
    del user
    return CatalogService(db).ask_place(place_id, payload.question)
