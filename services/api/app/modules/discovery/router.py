# 发现（只读查询层）· HTTP 入口
"""只做编解码与依赖注入。所有查询都落到 routes/catalog 的 service，本模块不碰表。

契约以 docs/api/openapi.yaml 为准。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, Response, status
from pydantic import BaseModel

from app.core.db import DbDep
from app.core.deps import CurrentUser, CurrentUserDep, OptionalUserDep
from app.core.errors import Unauthorized
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from app.modules.community.schemas import (
    RouteDetailOut,
    RouteListOut,
    RouteVersionListOut,
)
from app.modules.discovery.schemas import HomeResponse
from app.modules.discovery.service import DiscoveryService
from app.modules.routes.schemas import Audience

router = APIRouter(tags=["public"])

# 公开读接口的缓存策略：内容随发布/收藏变化，60 秒足够兜住热点读。
# 必须每次回源校验：列表里随时会多出一条刚发布的路线。
_CACHE_CONTROL = "public, no-cache"


def _user_id_of(user: CurrentUser | None) -> uuid.UUID | None:
    if user is None:
        return None
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:  # token 里的 sub 不是 UUID，等同登录失效
        raise Unauthorized("登录已失效，请重新登录") from exc


def _payload_etag(payload: BaseModel) -> str:
    """列表响应的 ETag：内容变了才换标签，游标/条数不同也算不同内容。"""
    raw = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f'"{hashlib.sha256(raw.encode()).hexdigest()[:32]}"'


@router.get("/home", summary="首页聚合", response_model=HomeResponse)
def get_home(
    response: Response,
    db: DbDep,
    city: Annotated[str | None, Query(description="城市筛选（当前仅收录长沙）")] = None,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> HomeResponse | Response:
    payload = DiscoveryService(db).get_home(city=city)
    etag = _payload_etag(payload)
    headers = {"ETag": etag, "Cache-Control": _CACHE_CONTROL}
    if if_none_match is not None and if_none_match.strip() in {etag, etag.strip('"')}:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return payload


@router.get("/routes", summary="公开路线列表", response_model=RouteListOut)
def list_routes(
    db: DbDep,
    response: Response,
    q: Annotated[str | None, Query(description="标题/摘要关键字")] = None,
    theme: Annotated[str | None, Query(description="文化主题标签")] = None,
    audience: Annotated[
        Audience | None, Query(description="适合人群，命中路线 audience 里包含该值即可")
    ] = None,
    city: Annotated[str | None, Query(description="扩展参数：当前只收录长沙")] = None,
    duration: Annotated[str | None, Query(description="时长区间，例如 0-120")] = None,
    budget_max: Annotated[int | None, Query(ge=0, description="分，人均预算上限")] = None,
    channel: Annotated[Literal["official", "user"] | None, Query()] = None,
    sort: Annotated[
        Literal["hot", "latest", "oldest"],
        Query(description="默认 hot：收藏数倒序（同数看发布时间）；latest/oldest 按发布时间"),
    ] = "hot",
    cursor: Annotated[str | None, Query(description="上一页返回的 next_cursor")] = None,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> RouteListOut | Response:
    items, next_cursor = DiscoveryService(db).list_routes(
        q=q,
        theme=theme,
        audience=audience.value if audience else None,
        city=city,
        duration=duration,
        budget_max=budget_max,
        channel=channel,
        sort=sort,
        cursor=cursor,
        limit=limit,
    )
    payload = RouteListOut(items=items, next_cursor=next_cursor)
    etag = _payload_etag(payload)
    headers = {"ETag": etag, "Cache-Control": _CACHE_CONTROL}
    if if_none_match is not None and if_none_match.strip() in {etag, etag.strip('"')}:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return payload


@router.get("/routes/{route_id}", summary="公开路线详情", response_model=RouteDetailOut)
def get_route(
    route_id: uuid.UUID,
    response: Response,
    db: DbDep,
    viewer: OptionalUserDep,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> RouteDetailOut | Response:
    detail = DiscoveryService(db).get_route(route_id=route_id, viewer_id=_user_id_of(viewer))
    etag = _payload_etag(detail)
    cache_control = "private, no-cache" if viewer is not None else _CACHE_CONTROL
    headers = {"ETag": etag, "Cache-Control": cache_control, "Vary": "Authorization"}
    if if_none_match is not None and if_none_match.strip() in {etag, etag.strip('"')}:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return detail


@router.get(
    "/routes/{route_id}/versions",
    summary="版本历史（登录可见）",
    response_model=RouteVersionListOut,
)
def list_versions(
    route_id: uuid.UUID,
    _user: CurrentUserDep,
    db: DbDep,
) -> RouteVersionListOut:
    return DiscoveryService(db).list_versions(route_id=route_id)
