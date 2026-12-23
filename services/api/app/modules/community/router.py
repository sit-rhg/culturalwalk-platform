# 社区互动 · HTTP 入口
"""只做编解码与依赖注入。业务规则一律写进 service.py。

契约以 docs/api/openapi.yaml 为准，本文件只负责把端点挂上去。
两个前缀（/routes、/comments）合到一个模块 router 里：main.py 每个模块只 include 一次，
所以这里建子 router 再挂到顶层 router，别在 main.py 里加第二行。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from app.core.db import DbDep
from app.core.deps import CurrentUserDep, IdempotencyKey
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from app.modules.community.schemas import (
    CommentCreate,
    CommentListOut,
    CommentOut,
)
from app.modules.community.service import CommunityService

_routes_router = APIRouter(prefix="/routes", tags=["community"])
_comments_router = APIRouter(prefix="/comments", tags=["community"])

router = APIRouter(tags=["community"])
router.include_router(_routes_router)
router.include_router(_comments_router)


# ===== 评论 =====


@_routes_router.get(
    "/{route_id}/comments",
    summary="评论列表（公开，置顶优先）",
    response_model=CommentListOut,
)
def list_comments(
    route_id: uuid.UUID,
    db: DbDep,
    cursor: Annotated[str | None, Query(description="上一页返回的 next_cursor")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> CommentListOut:
    return CommunityService(db).list_comments(route_id=route_id, cursor=cursor, limit=limit)


@_routes_router.post(
    "/{route_id}/comments",
    summary="发表评论",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_comment(
    route_id: uuid.UUID,
    payload: CommentCreate,
    user: CurrentUserDep,
    db: DbDep,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> CommentOut:
    return CommunityService(db).create_comment(
        route_id=route_id,
        body=payload.body,
        user=user,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
    )


@_comments_router.post("/{comment_id}/pin", summary="作者置顶评论", response_model=CommentOut)
def pin_comment(
    comment_id: uuid.UUID,
    user: CurrentUserDep,
    db: DbDep,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> CommentOut:
    return CommunityService(db).pin_comment(
        comment_id=comment_id,
        user=user,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
    )


# ===== 收藏 =====


@_routes_router.post(
    "/{route_id}/favorite",
    summary="收藏（幂等）",
    status_code=status.HTTP_204_NO_CONTENT,
)
def add_favorite(
    route_id: uuid.UUID,
    user: CurrentUserDep,
    db: DbDep,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> Response:
    CommunityService(db).add_favorite(
        route_id=route_id,
        user=user,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@_routes_router.delete(
    "/{route_id}/favorite",
    summary="取消收藏（幂等）",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_favorite(
    route_id: uuid.UUID,
    user: CurrentUserDep,
    db: DbDep,
    request: Request,
) -> Response:
    CommunityService(db).remove_favorite(
        route_id=route_id,
        user=user,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
