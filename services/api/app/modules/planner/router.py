# 行程规划（多 Agent） · HTTP 入口
"""只做编解码与依赖注入。业务规则一律写进 service.py。

契约以 docs/api/openapi.yaml 为准，本文件只负责把端点挂上去。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, CurrentUserDep, IdempotencyKey
from app.core.errors import Unauthorized
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from app.core.ratelimit import rate_limit_dep
from app.modules.planner.schemas import (
    PlanDayReorderIn,
    PlanDetailOut,
    PlanIn,
    PlanOut,
    PlanShareOut,
    PlansPageOut,
    SharedPlanDetailOut,
    ToDraftOut,
)
from app.modules.planner.service import PlannerService

router = APIRouter(prefix="/plans", tags=["plans"])


def _user_uuid(user: CurrentUser) -> uuid.UUID:
    """把令牌里的 sub 转成 UUID。

    契约里所有 id 都是 uuid，但令牌是历史遗留的字符串字段；
    转不动说明令牌是手搓的或旧格式，一律当未登录处理，别让它变成 500。
    """
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:
        raise Unauthorized("登录信息已失效，请重新登录") from exc


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.post(
    "",
    response_model=PlanOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="提交规划条件（异步生成）",
    dependencies=[Depends(rate_limit_dep("ai_plan", "ai_plan_rpm"))],
    responses={429: {"description": "请求过于频繁"}},
)
def create_plan(
    payload: PlanIn,
    idempotency_key: IdempotencyKey,
    user: CurrentUserDep,
    db: Annotated[Session, Depends(get_db)],
) -> PlanOut:
    """收下条件，建行程并排队生成，立刻返回 202 回执。

    真正生成要十几秒，不能挂在这次请求里等——用户会以为页面卡死，
    所以这里只回"已接受 + 行程编号 + 本次生成编号"，
    前端凭 id 轮询 GET /plans/{id} 看进度。
    """
    created = PlannerService(db).create_plan(
        user_id=_user_uuid(user),
        payload=payload,
        idempotency_key=idempotency_key,
    )
    return PlanOut.from_itinerary(created.itinerary, run_id=created.run.id)


@router.get("", response_model=PlansPageOut, summary="我的行程列表")
def list_plans(
    user: CurrentUserDep,
    db: Annotated[Session, Depends(get_db)],
    cursor: Annotated[str | None, Query(description="上一页返回的 next_cursor")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> PlansPageOut:
    """只列当前登录用户自己的行程，按创建时间倒序游标翻页。

    列表里带每条行程最近一次 run_id：前端点进详情轮询时不必再猜
    "我看的还是不是提交时那一份"。
    """
    return PlannerService(db).list_plans(user_id=_user_uuid(user), cursor=cursor, limit=limit)


@router.get(
    "/shared/{share_token}",
    response_model=SharedPlanDetailOut,
    summary="通过公开分享链接只读查看行程",
)
def get_shared_plan(
    share_token: str,
    db: Annotated[Session, Depends(get_db)],
) -> SharedPlanDetailOut:
    return PlannerService(db).get_shared_plan(share_token=share_token)


@router.get(
    "/{plan_id}",
    response_model=PlanDetailOut,
    summary="行程详情（含步骤、逐日安排与费用）",
)
def get_plan(
    plan_id: uuid.UUID,
    user: CurrentUserDep,
    db: Annotated[Session, Depends(get_db)],
) -> PlanDetailOut:
    """取一张行程的当前状态、步骤留痕、逐日安排与费用汇总——前端轮询的就是这个接口。

    steps 按执行顺序返回：前端据此显示"已经跑完调研、正在排日程"，
    而不是干等一个转圈。days_plan 里每一项都带 confidence，
    前端对非 verified 的项必须打「待核实」，这是 PL-06 的验收口径。
    """
    return PlannerService(db).detail(user_id=_user_uuid(user), plan_id=plan_id)


@router.post(
    "/{plan_id}/to-draft",
    response_model=ToDraftOut,
    status_code=status.HTTP_201_CREATED,
    summary="行程转为路线草稿",
)
def plan_to_draft(
    plan_id: uuid.UUID,
    idempotency_key: IdempotencyKey,
    user: CurrentUserDep,
    db: Annotated[Session, Depends(get_db)],
) -> ToDraftOut:
    """把一份生成好的行程搬成路线草稿，进入 P3 的投稿审核流程。

    节点顺序与来源原样保留（验收口径），价格缺失的项保持空值，
    让草稿里也能看出"这一站票价待核实"，而不是悄悄写成 0 元。
    """
    draft_id = PlannerService(db).to_draft(
        user_id=_user_uuid(user),
        plan_id=plan_id,
        idempotency_key=idempotency_key,
    )
    return ToDraftOut(draft_id=draft_id)


@router.patch(
    "/{plan_id}/days/{day_index}",
    response_model=PlanDetailOut,
    summary="单日行程快通道调序与删点（零 LLM）",
)
def reorder_plan_day(
    plan_id: uuid.UUID,
    day_index: Annotated[int, Path(ge=1, le=7)],
    payload: PlanDayReorderIn,
    user: CurrentUserDep,
    idempotency_key: IdempotencyKey,
    db: Annotated[Session, Depends(get_db)],
    request: Request,
) -> PlanDetailOut:
    return PlannerService(db).reorder_day(
        user_id=_user_uuid(user),
        plan_id=plan_id,
        day_index=day_index,
        payload=payload,
        idempotency_key=idempotency_key,
        actor=user,
        request_id=_request_id(request),
    )


@router.post(
    "/{plan_id}/share",
    response_model=PlanShareOut,
    summary="生成或获取行程公开分享链接",
)
def share_plan(
    plan_id: uuid.UUID,
    user: CurrentUserDep,
    idempotency_key: IdempotencyKey,
    db: Annotated[Session, Depends(get_db)],
    request: Request,
) -> PlanShareOut:
    return PlannerService(db).share_plan(
        user_id=_user_uuid(user),
        plan_id=plan_id,
        actor=user,
        idempotency_key=idempotency_key,
        request_id=_request_id(request),
    )


@router.delete("/{plan_id}", status_code=status.HTTP_204_NO_CONTENT, summary="删除行程")
def delete_plan(
    plan_id: uuid.UUID,
    user: CurrentUserDep,
    db: Annotated[Session, Depends(get_db)],
    request: Request,
) -> Response:
    """软删自己的行程；别人的和不存在的都回 404，不泄露存在性。

    写一条 `plan.delete` 审计：删除是用户对数据的最终处置，
    事后追查"谁在什么时候删了哪张行程"只能靠它。
    """
    PlannerService(db).delete_plan(
        user_id=_user_uuid(user),
        plan_id=plan_id,
        actor=user,
        request_id=_request_id(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- 多 Agent 编排契约（实现见 agents/） -------------------------------------
# 每个 Agent 只做一件事，输入输出都是 PlanContext，禁止互相 import 具体实现：
#
#   class Agent(Protocol):
#       name: Literal["researcher", "planner", "critic", "verifier"]
#       def run(self, ctx: PlanContext) -> PlanContext: ...
#
# researcher: 从 catalog 检索候选地点与事实（只读）
# planner   : 按时间/地理邻近/预算组排，产出日程骨架
# critic    : 检查超预算、赶路、闭馆、重复点位，回写 issues[]
# verifier  : 逐条核对来源，无来源的项标 confidence=unverified
#
# 失败策略：任一步抛异常 -> run.state=FAILED，已完成步骤与输出保留，不整体丢弃。
