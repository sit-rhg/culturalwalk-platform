# 媒体资源 · HTTP 入口
"""只做编解码与依赖注入。业务规则一律写进 service.py。

契约以 docs/api/openapi.yaml 为准，本文件只负责把端点挂上去。
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, File, Form, Request, Response, UploadFile

from app.core.db import DbDep
from app.core.deps import CurrentUserDep, IdempotencyKey
from app.modules.media.schemas import MediaAssetOut, MediaIntentIn, MediaIntentOut
from app.modules.media.service import MediaService

router = APIRouter(prefix="/media", tags=["media"])

# 公开读图接口的固定响应头：URL 目前没有版本号，缓存时间要短到删除/下线后
# 能在可接受时间内生效；禁止浏览器嗅探类型。
_PUBLIC_FILE_HEADERS = {
    "Cache-Control": "public, max-age=300",
    "X-Content-Type-Options": "nosniff",
    "Content-Disposition": "inline",
}


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _content_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@router.post(
    "/intent",
    response_model=MediaIntentOut,
    status_code=201,
    summary="申请上传（返回预签名地址）",
)
def create_media_intent(
    payload: MediaIntentIn,
    user: CurrentUserDep,
    db: DbDep,
    request: Request,
    idempotency_key: IdempotencyKey,
) -> MediaIntentOut:
    return MediaService(db).create_intent(
        actor=user,
        payload=payload,
        idempotency_key=idempotency_key,
        request_id=_request_id(request),
    )


@router.post(
    "/upload",
    status_code=204,
    summary="本地直传文件接收（签名票据校验后写入隔离区）",
)
def upload_media(
    request: Request,
    db: DbDep,
    file: UploadFile = File(...),
    key: str = Form(...),
    content_type: str = Form(..., alias="Content-Type"),
    size: str = Form(...),
    expires: str = Form(...),
    signature: str = Form(...),
) -> Response:
    MediaService(db).accept_local_upload(
        fields={
            "key": key,
            "Content-Type": content_type,
            "size": size,
            "expires": expires,
            "signature": signature,
        },
        stream=file.file,
        content_length=_content_length(request),
    )
    return Response(status_code=204)


@router.post(
    "/{media_id}/complete",
    response_model=MediaAssetOut,
    status_code=202,
    summary="确认上传完成，进入扫描",
)
def complete_media_upload(
    media_id: uuid.UUID,
    user: CurrentUserDep,
    db: DbDep,
    request: Request,
    idempotency_key: IdempotencyKey,
) -> MediaAssetOut:
    # Idempotency-Key 是契约必填；状态机本身可重放（重复 complete 不改变状态）。
    return MediaService(db).complete(media_id=media_id, actor=user, request_id=_request_id(request))


@router.get(
    "/{media_id}/file",
    summary="读取已扫描通过的公开媒体文件",
    response_class=Response,
)
def get_public_media_file(
    media_id: uuid.UUID,
    db: DbDep,
    variant: Literal["original", "thumb"] = "original",
) -> Response:
    public_file = MediaService(db).read_public_file(media_id=media_id, variant=variant)
    return Response(
        content=public_file.content,
        media_type=public_file.media_type,
        headers=dict(_PUBLIC_FILE_HEADERS),
    )


@router.get(
    "/{media_id}",
    response_model=MediaAssetOut,
    summary="媒体状态（clean 后才有公开 URL）",
)
def get_media(media_id: uuid.UUID, user: CurrentUserDep, db: DbDep) -> MediaAssetOut:
    return MediaService(db).get_for_viewer(media_id=media_id, actor=user)


@router.delete(
    "/{media_id}",
    status_code=204,
    summary="删除媒体（软删；被草稿引用时 409）",
)
def delete_media(
    media_id: uuid.UUID,
    user: CurrentUserDep,
    db: DbDep,
    request: Request,
) -> Response:
    # 局部导入：routes.service 顶层已 import media.service，这里反向 import 放函数内，
    # 避免两个模块在导入期成环。
    from app.modules.routes.service import RoutesService

    references = RoutesService(db).drafts_referencing_media(media_id, owner_id=uuid.UUID(user.id))
    MediaService(db).delete_asset(
        media_id=media_id,
        actor=user,
        references=references,
        request_id=_request_id(request),
    )
    return Response(status_code=204)
