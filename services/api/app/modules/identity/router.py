# 身份与会话 · HTTP 入口
"""只做编解码与依赖注入。业务规则一律写进 service.py。

契约以 docs/api/openapi.yaml 为准，本文件只负责把端点挂上去。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response, status

from app.core.db import DbDep
from app.core.deps import CurrentUser, CurrentUserDep, LogoutUserDep
from app.core.errors import NotFound, Unauthorized
from app.modules.identity.schemas import (
    LoginIn,
    RefreshIn,
    RegisterIn,
    TokenPairOut,
    UserOut,
    UserProfileOut,
    UserUpdateIn,
)
from app.modules.identity.service import IdentityService, IssuedTokens

# /auth 与 /users 两个前缀的端点都属于本模块；main.py 每个模块只 include 一个 router，
# 所以下面再把它们合成一个根 router 挂出去。
auth_router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])

router = APIRouter()
router.include_router(auth_router)
router.include_router(users_router)

# 契约把 IdempotencyKey 声明成 logout 的必填头；退出本身也是写操作，
# 和其他写端点保持同一个口径（8..64 字符，不打 uuid 的 format 擦边球）。
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=8, max_length=64, description="幂等键"),
]


def _tokens_out(issued: IssuedTokens) -> TokenPairOut:
    return TokenPairOut(
        access_token=issued.access_token,
        refresh_token=issued.refresh_token,
        expires_in=issued.expires_in,
        user=UserOut.model_validate(issued.user),
    )


def _user_id_of(user: CurrentUser) -> uuid.UUID:
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:  # token 里的 sub 不是 UUID，等同登录失效
        raise Unauthorized("登录已失效，请重新登录") from exc


@auth_router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=TokenPairOut,
    summary="注册",
)
def register(payload: RegisterIn, db: DbDep) -> TokenPairOut:
    issued = IdentityService(db).register(
        username=payload.username, password=payload.password, email=payload.email
    )
    return _tokens_out(issued)


@auth_router.post("/login", response_model=TokenPairOut, summary="登录")
def login(payload: LoginIn, db: DbDep) -> TokenPairOut:
    return _tokens_out(
        IdentityService(db).login(username=payload.username, password=payload.password)
    )


@auth_router.post("/refresh", response_model=TokenPairOut, summary="刷新令牌")
def refresh(payload: RefreshIn, db: DbDep) -> TokenPairOut:
    return _tokens_out(IdentityService(db).refresh(payload.refresh_token))


def _session_id_of(user: CurrentUser) -> uuid.UUID | None:
    """access 令牌里的 sid。解不出来按"没有 sid"处理，退回撤销全部会话。"""
    if not user.session_id:
        return None
    try:
        return uuid.UUID(user.session_id)
    except ValueError:
        return None


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="退出登录")
def logout(
    request: Request, user: LogoutUserDep, db: DbDep, idempotency_key: IdempotencyKey
) -> Response:
    # 契约里 logout 没有请求体：退哪一次会话完全由令牌里的 sid 决定
    IdentityService(db).logout(
        user_id=_user_id_of(user),
        session_id=_session_id_of(user),
        idempotency_key=idempotency_key,
        actor_username=user.username,
        request_id=_request_id(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.get("/me", response_model=UserOut, summary="当前用户")
def me(user: CurrentUserDep, db: DbDep) -> UserOut:
    # 库里没有这行、或账号已停用，都抛 Unauthorized：令牌有效不代表这个身份还在。
    return UserOut.model_validate(IdentityService(db).require_active_user(_user_id_of(user)))


@users_router.patch("/me", response_model=UserOut, summary="更新当前用户资料（个人简介）")
def update_me(payload: UserUpdateIn, request: Request, user: CurrentUserDep, db: DbDep) -> UserOut:
    updated = IdentityService(db).update_profile(
        user_id=_user_id_of(user),
        bio=payload.bio,
        update_bio="bio" in payload.model_fields_set,
        request_id=_request_id(request),
    )
    return UserOut.model_validate(updated)


@users_router.get(
    "/{user_id}/profile",
    response_model=UserProfileOut,
    # 契约里这些可选字段都不是 nullable：拿不到值就整个不出现，别回 null
    response_model_exclude_none=True,
    summary="用户公开主页",
)
def profile(user_id: str, db: DbDep) -> UserProfileOut:
    # 契约写的是 security: []，所以这里一个令牌依赖都不挂：匿名也要能看。
    # 路径参数按 UUID 解析：非法 id 与"不存在"一样回 404，别让 422 泄露这是格式问题。
    try:
        parsed = uuid.UUID(user_id)
    except ValueError as exc:
        raise NotFound("用户不存在") from exc
    return IdentityService(db).profile(parsed)
