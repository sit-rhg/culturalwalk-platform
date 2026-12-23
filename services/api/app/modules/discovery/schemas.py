# 发现（只读查询层）· 出入参
"""只读视图的返回结构。写操作不在这里，也没有自己的表。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.modules.community.schemas import RouteSummaryOut


class HomeThemeOut(BaseModel):
    """首页主题标签聚合项。"""

    tag: str
    route_count: int


class HomeTopicOut(BaseModel):
    """首页文化专题项；由已发布路线的 theme_tags 确定性聚合。"""

    id: str
    title: str
    subtitle: str
    theme: str
    route_count: int


class HomeResponse(BaseModel):
    """openapi.yaml#HomeResponse。"""

    featured_official: list[RouteSummaryOut] = Field(default_factory=list)
    trending_community: list[RouteSummaryOut] = Field(default_factory=list)
    themes: list[HomeThemeOut] = Field(default_factory=list)
    topics: list[HomeTopicOut] = Field(default_factory=list)
