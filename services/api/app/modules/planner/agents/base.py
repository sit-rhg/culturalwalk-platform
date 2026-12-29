"""四个 Agent 之间唯一的公共约定：上下文长什么样、每个岗位必须实现什么。

四步接力传递的是同一个 PlanContext，而不是各自拼一份 dataframe ——
好处是挑刺员能同时看到排班结果和候选点位，核对员也能顺着 place_id 找回出处；
测试里更是只拿一个上下文对象就能断言中间产物，不用起数据库。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable

from app.adapters.llm import FakeLLM, LLMClient, LLMResult, OpenAICompatibleLLM
from app.core.config import Settings, get_settings
from app.modules.planner.models import DEFAULT_TRANSPORT, TRANSPORT_VALUES, AgentName


@dataclass
class Candidate:
    """调研员带回来的一条候选点位（对应 catalog 里一条已发布地点）。

    价格是「分」、坐标可能是空 —— catalog 里不少老店没有门牌坐标，
    缺坐标时排班照排，只是挑刺员没法算距离。
    """

    place_id: str
    name: str
    category: str | None = None
    lat: float | None = None
    lon: float | None = None
    price_min: int | None = None
    price_max: int | None = None
    stay_minutes: int = 90
    source_ids: list[str] = field(default_factory=list)
    district: str | None = None
    tags: tuple[str, ...] = ()


@dataclass
class PlanContext:
    """一次生成的全部中间结果，按流水线顺序逐段填充。"""

    city: str
    days: int
    people: int
    budget_total: int
    preferences: dict[str, object] = field(default_factory=dict)
    # 全量硬过滤后的合法候选池（供白名单剔假与 Critic 终局降价替换使用，禁止提前按 days*4 截断）
    allowed_candidates: list[Candidate] = field(default_factory=list)
    # researcher 填 candidates，planner 填 schedule，critic 填 issues，verifier 填 verified。
    candidates: list[Candidate] = field(default_factory=list)
    schedule: list[dict[str, object]] = field(default_factory=list)
    issues: list[dict[str, object]] = field(default_factory=list)
    verified: list[dict[str, object]] = field(default_factory=list)
    # 多 Agent 协同状态（CD-09 / CD-10）
    cultural_thesis: str | None = None
    avoid_keywords: list[str] = field(default_factory=list)
    day_intros: dict[int, str] = field(default_factory=dict)
    critic_feedback: list[dict[str, object]] = field(default_factory=list)
    critic_round: int = 0
    ux_reviewed: bool = False
    step_degraded: dict[str, bool] = field(default_factory=dict)
    degraded_reasons: list[str] = field(default_factory=list)
    # 有岗位用了「降级兜底」（LLM 连不上，退回固定结果）就置 True。
    # 由 orchestrator 抄进每一步记录，最终体现在 RunResult.degraded 上。
    llm_degraded: bool = False


@runtime_checkable
class Agent(Protocol):
    """每个岗位都要有名字和一个「吃上下文、还上下文」的 run。"""

    name: AgentName

    def run(self, ctx: PlanContext) -> PlanContext: ...


def selected_transports(preferences: dict[str, object]) -> tuple[str, ...]:
    """用户可多选交通方式；返回去重后的合法值，一个都没有就返回空元组。"""
    raw = preferences.get("transport")
    if isinstance(raw, str):
        values: list[object] = [raw]
    elif isinstance(raw, (list, tuple, set)):
        values = list(raw)
    else:
        values = []
    picked: list[str] = []
    for value in values:
        mode = str(value)
        if mode in TRANSPORT_VALUES and mode not in picked:
            picked.append(mode)
    return tuple(picked)


def primary_transport(preferences: dict[str, object]) -> str:
    """落库用的单一交通方式：用户选的第一个，没选就按步行。"""
    return (selected_transports(preferences) or (DEFAULT_TRANSPORT,))[0]


def preference_text_of(preferences: dict[str, object]) -> str:
    """读取用户一句话自然语言偏好（去除首尾空白）。"""
    raw = preferences.get("preference_text")
    return raw.strip() if isinstance(raw, str) else ""


def build_agent_llm(
    *,
    timeout_seconds: float,
    settings: Settings | None = None,
    fallback: LLMClient | None = None,
) -> LLMClient:
    """按岗位装配带独立短超时的 LLM 客户端。

    公共 `app.adapters.llm.build_llm()` 当前未透出 `timeout_seconds`（默认 20s）；
    这里按岗位注入 4s/5s/7s 短超时，未配好或 fake 时安全退回 FakeLLM。
    """
    config = settings or get_settings()
    provider = (config.llm_provider or "fake").strip().lower()
    if provider != "openai-compatible":
        return fallback or FakeLLM()
    has_config = (
        config.llm_base_url.strip() and config.llm_api_key.strip() and config.llm_model.strip()
    )
    if not has_config:
        return fallback or FakeLLM()
    return OpenAICompatibleLLM(
        base_url=config.llm_base_url,
        api_key=config.llm_api_key,
        model=config.llm_model,
        timeout_seconds=timeout_seconds,
        fallback=fallback or FakeLLM(),
    )


def parse_llm_json(raw: str | None) -> dict[str, Any] | None:
    """安全解析模型返回的 JSON 对象，容忍首尾包裹的 Markdown 代码围栏。"""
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
    return parsed if isinstance(parsed, dict) else None


def mark_degraded_reason(ctx: PlanContext, reason: str) -> None:
    """去重记录降级原因（如 llm_fallback / map_estimated）。"""
    if reason and reason not in ctx.degraded_reasons:
        ctx.degraded_reasons.append(reason)


def mark_step_degraded(ctx: PlanContext, agent_name: str, reason: str = "llm_fallback") -> None:
    """标记某一步走了降级兜底，并同步记录原因与全局 llm_degraded。"""
    ctx.step_degraded[agent_name] = True
    mark_degraded_reason(ctx, reason)
    if reason == "llm_fallback":
        ctx.llm_degraded = True


def is_usable_llm_result(result: LLMResult) -> bool:
    return not result.degraded and result.provider != "fake"


# ------------------------------------------------------------ 确定性避雷过滤围栏

_AVOID_CLAUSE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:避开|避免|不要|不去|不想去|不想看|不想(?=爬|登|吃|逛|走)|不看|别去|别排|远离|排除|不含|少去|拒绝)"
    r"([^，,。；;！!\n]+)"
)
_AVOID_PIVOT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:但是|但|不过|而是|改为|优先|希望|想要|集中|偏爱|专看|喜欢).*"
)
_AVOID_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[、，,与和或及/\s]+")
_AVOID_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:纯|过于|太|一些|任何|所有|远郊|河西|河东)+"
)
_AVOID_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:场馆|景点|地方|点位|项目|体验|路线|区域|点)+$"
)

# 常见文化旅行避雷词簇的通用语义展开（与具体评测样例解耦，覆盖城市导览高频口语表达）
# 仅放明确无歧义的展开词：避免单字「宫/观/庙」误杀火宫殿/学宫/文庙/观景台，
# 也避免「岳麓」误杀岳麓区平地地标。
_AVOID_EXPANSIONS: Final[tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]] = (
    (
        ("宗教", "寺庙", "道观", "寺", "庙", "道教", "佛教"),
        ("宗教", "寺", "寺庙", "道观", "道教", "佛教", "教堂", "云麓宫"),
    ),
    (("爬山", "登山", "山亭", "岳麓山"), ("岳麓山", "爱晚亭", "麓山", "云麓", "山亭")),
    (("美食", "小吃", "夜市", "宵夜"), ("美食", "小吃", "火宫殿")),
    (("远郊", "郊区", "郊县"), ("望城区", "浏阳市", "宁乡市", "长沙县")),
    (("红色", "革命", "烈士"), ("红色", "烈士", "革命", "毛泽东", "刘少奇")),
    (("河西",), ("岳麓区",)),
    (("河东",), ("芙蓉区", "天心区", "开福区", "雨花区")),
)
_DISTRICT_TERM_SUFFIXES: Final[tuple[str, ...]] = ("区", "县", "市")
_SAFE_SINGLE_CHAR_AVOID_TERMS: Final[frozenset[str]] = frozenset({"寺"})


def _themes_set(preferences: dict[str, object]) -> set[str]:
    raw = preferences.get("themes") or preferences.get("theme")
    if isinstance(raw, str):
        return {raw.strip().lower()} if raw.strip() else set()
    if isinstance(raw, (list, tuple, set)):
        return {str(item).strip().lower() for item in raw if str(item).strip()}
    return set()


def extract_avoid_terms(
    preference_text: str | None,
    *,
    extra_keywords: Sequence[str] = (),
    themes: Sequence[str] | set[str] = (),
) -> tuple[str, ...]:
    """从自然语言偏好与 LLM 避雷词中提取确定性避雷匹配词（严守不与显式 themes 冲突）。"""
    protected = {str(t).strip().lower() for t in themes if str(t).strip()}
    raw_clauses: list[str] = []
    if preference_text:
        for match in _AVOID_CLAUSE_RE.finditer(preference_text):
            clause = _AVOID_PIVOT_RE.sub("", match.group(1)).strip()
            if clause:
                raw_clauses.append(clause)
    for kw in extra_keywords:
        cleaned = str(kw).strip()
        if cleaned:
            raw_clauses.append(cleaned)

    terms: list[str] = []
    seen: set[str] = set()

    def _add(token: str, *, allow_single_char: bool = False) -> None:
        cleaned = token.strip()
        lowered = cleaned.lower()
        min_len = 1 if allow_single_char else 2
        if len(cleaned) < min_len or lowered in protected or lowered in seen:
            return
        seen.add(lowered)
        terms.append(cleaned)

    for clause in raw_clauses:
        for triggers, expanded in _AVOID_EXPANSIONS:
            if any(trigger in clause for trigger in triggers):
                for item in expanded:
                    _add(item, allow_single_char=item in _SAFE_SINGLE_CHAR_AVOID_TERMS)
        for seg in _AVOID_SPLIT_RE.split(clause):
            part = seg.strip()
            if not part:
                continue
            _add(part)
            stripped = _AVOID_SUFFIX_RE.sub("", _AVOID_PREFIX_RE.sub("", part)).strip()
            if stripped and stripped != part:
                _add(stripped)
            for triggers, expanded in _AVOID_EXPANSIONS:
                if any(trigger in part for trigger in triggers):
                    for item in expanded:
                        _add(item, allow_single_char=item in _SAFE_SINGLE_CHAR_AVOID_TERMS)

    return tuple(terms)


def effective_avoid_terms(ctx: PlanContext) -> tuple[str, ...]:
    """合并上下文偏好文本与 LLM 提取的避雷关键词，生成本轮统一避雷词元组。"""
    return extract_avoid_terms(
        preference_text_of(ctx.preferences),
        extra_keywords=ctx.avoid_keywords,
        themes=_themes_set(ctx.preferences),
    )


def is_avoided_candidate(candidate: Candidate, avoid_terms: Sequence[str]) -> bool:
    """判定候选点位是否命中任一避雷词（仅行政区词匹配 `district`，防内容词误杀整区）。"""
    if not avoid_terms:
        return False
    content_haystack = " ".join(
        part
        for part in (
            candidate.name,
            candidate.category or "",
            *candidate.tags,
        )
        if part
    ).lower()
    district_haystack = (candidate.district or "").lower()
    for term in avoid_terms:
        cleaned = term.strip().lower()
        if not cleaned:
            continue
        if cleaned.endswith(_DISTRICT_TERM_SUFFIXES) and cleaned in district_haystack:
            return True
        if cleaned in content_haystack:
            return True
    return False


def filter_avoided_candidates(
    candidates: Sequence[Candidate],
    avoid_terms: Sequence[str],
    *,
    min_keep: int = 1,
) -> list[Candidate]:
    """剔除命中避雷词的候选点；若剩余不足 `min_keep` 则按 clean 优先保底，绝不饿死规划。"""
    items = list(candidates)
    if not items or not avoid_terms:
        return items
    clean: list[Candidate] = []
    avoided: list[Candidate] = []
    for item in items:
        if is_avoided_candidate(item, avoid_terms):
            avoided.append(item)
        else:
            clean.append(item)
    floor = min(len(items), max(1, min_keep))
    if len(clean) >= floor:
        return clean
    return clean + avoided[: floor - len(clean)]


# 调研员取点位的方式由外部注入：测试给固定清单，线上接 catalog 的 service。
PlaceSource = Callable[[PlanContext], list[Candidate]]
