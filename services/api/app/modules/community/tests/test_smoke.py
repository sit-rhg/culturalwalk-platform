"""骨架自检：模块可导入、两个路由前缀已挂到上层。真正业务测试在 test_community_api.py。"""

from __future__ import annotations

from fastapi import FastAPI

from app.modules.community.router import router


def test_router_importable() -> None:
    assert router is not None


def test_prefix_configured() -> None:
    # 公开路线读端点已迁到 discovery；community 只保留评论/收藏/置顶。
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    paths = set(app.openapi()["paths"])
    assert "/api/v1/routes/{route_id}/comments" in paths
    assert "/api/v1/routes/{route_id}/favorite" in paths
    assert "/api/v1/comments/{comment_id}/pin" in paths
    assert "/api/v1/routes" not in paths
    assert "/api/v1/routes/{route_id}" not in paths
