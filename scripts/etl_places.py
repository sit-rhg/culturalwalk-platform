"""长沙文化点位半自动采集与零温度受控史实摘录 CLI（CD-04 · #240）。

核心工程与防幻觉纪律：
1. 输入 CSV 仅由人工填入 1 个权威网页真实 URL（政府网 / 馆方官网 / 新华网 / 地方志等）；
2. 用 `httpx` 抓取真实网页（校验 HTTP 200），标准库 `html.parser` 剥离脚本/样式/导航并截断至前
   6000 字；
3. 调用 `app.adapters.geo` 获取长沙 canonical WGS84 坐标与区县；
4. 调用公共 LLM（提示词硬性要求 `temperature=0` 口径、仅据网页原文摘录）提取 `summary`、受控
   `culture_tags`、`open_hours` 与 1~3 条 `facts`；
5. **防幻觉死锁**：`source.url` 由 Python 代码强制原样锁死为 CSV 中的真实 URL（绝不采信模型输出的
   任何 URL），受控标签按 `CULTURE_TAGS` 白名单过滤，初始置信度强制置为 `"likely"`，待人工抽检后
   由 `CD-05` 升为 `"verified"`；
6. 每条产物立即通过 `app.modules.catalog.seed.SeedPlace.model_validate(...)` 强校验并支持断点续跑。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "services" / "api"
if not (API_ROOT / "app").is_dir():
    API_ROOT = REPO_ROOT
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.adapters.geo import (  # noqa: E402
    FakeMapProvider,
    FallbackMapProvider,
    MapProvider,
    MapProviderUnavailable,
    get_map_provider,
)
from app.modules.catalog.models import FactConfidence, PlaceStatus  # noqa: E402
from app.modules.catalog.seed import (  # noqa: E402
    CULTURE_TAGS,
    DISTRICTS,
    LAT_RANGE,
    LON_RANGE,
    SeedPlace,
)

try:  # noqa: E402
    from app.adapters.llm import LLMClient, build_llm
except ImportError:  # pragma: no cover - 兼容 CD-01 合入前兜底路径
    from app.modules.planner.adapters.llm import LLMClient, build_llm  # type: ignore[no-redef]

MAX_PAGE_CHARS = 6000
FETCH_TIMEOUT_SECONDS = 15.0
_SKIP_TAGS = frozenset({"script", "style", "nav", "header", "footer", "noscript", "iframe", "svg"})
_USER_AGENT = "CulturalWalk-ETL/1.1 (+https://github.com/sit-rhg/culturalwalk-platform)"


@dataclass(frozen=True)
class CsvPlaceRow:
    """规范化后的单行点位采集任务。"""

    slug: str
    name: str
    district: str
    preset_tags: tuple[str, ...]
    source_url: str
    cluster: str = ""
    ticket_cents: int | None = None
    focus_hint: str = ""
    assignee: str = ""


@dataclass(frozen=True)
class FetchedPage:
    """抓取并清洗后的权威网页正文与标题。"""

    url: str
    title: str
    text: str


@dataclass
class EtlSummary:
    """批处理执行统计。"""

    total_rows: int = 0
    generated: int = 0
    skipped_resumed: int = 0
    skipped_missing_url: int = 0
    failed: int = 0
    total_output: int = 0
    errors: list[str] = field(default_factory=list)


class _HTMLTextExtractor(HTMLParser):
    """纯标准库 HTML 正文清洗器：剥离脚本/样式/导航并同步提取 `<title>`。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        lower = tag.lower()
        if lower in _SKIP_TAGS:
            self._skip_depth += 1
        elif lower == "title" and self._skip_depth == 0:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "title" and self._skip_depth == 0:
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        cleaned = data.strip()
        if cleaned:
            self._text_parts.append(cleaned)

    @property
    def title(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title_parts)).strip()

    @property
    def text(self) -> str:
        joined = "\n".join(self._text_parts)
        return re.sub(r"[ \t]+", " ", joined).strip()


def extract_clean_html(html: str, *, max_chars: int = MAX_PAGE_CHARS) -> tuple[str, str]:
    """从 HTML 提取 `(title, clean_text)`，并截断正文至前 `max_chars` 字符。"""
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.title, parser.text[:max_chars]


def parse_ticket_cents(raw: str | None) -> int | None:
    """将 CSV 门票参考（元/免费）转为整数“分”；不可解析则返回 None。"""
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    if "免费" in text:
        return 0
    match = re.search(r"(\d+(?:\.\d{1,2})?)", text)
    if not match:
        return None
    yuan = float(match.group(1))
    return max(0, int(round(yuan * 100)))


def _pick_col(row: dict[str, str], prefixes: tuple[str, ...]) -> str:
    for key, value in row.items():
        if key is None:
            continue
        cleaned_key = key.strip()
        if any(cleaned_key == prefix or cleaned_key.startswith(prefix) for prefix in prefixes):
            return (value or "").strip()
    return ""


def _parse_tags(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    tokens = [part.strip() for part in re.split(r"[|,，、/;；]+", raw) if part.strip()]
    return tuple(dict.fromkeys(tag for tag in tokens if tag in CULTURE_TAGS))


def parse_todo_csv(csv_path: str | Path) -> list[CsvPlaceRow]:
    """解析 10 列长沙点位采集 CSV（同时兼容真实表头与简化草案表头）。"""
    rows: list[CsvPlaceRow] = []
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for raw_row in reader:
            slug = _pick_col(raw_row, ("建议英文slug", "slug"))
            name = _pick_col(raw_row, ("点位名称", "地点名称", "名称"))
            if not slug or not name:
                continue
            district = _pick_col(raw_row, ("预计所在区县", "区域", "区县"))
            raw_tags = _pick_col(raw_row, ("推荐预设标签", "建议受控标签", "标签"))
            source_url = _pick_col(raw_row, ("权威网页真实URL", "权威URL", "url"))
            cluster = _pick_col(raw_row, ("片区微环线名称", "片区簇", "片区编号"))
            ticket_raw = _pick_col(raw_row, ("门票参考", "门票"))
            focus_hint = _pick_col(raw_row, ("重点核查史实方向", "备注", "浏览器搜索关键词提示"))
            assignee = _pick_col(raw_row, ("认领人", "建议认领组员"))
            rows.append(
                CsvPlaceRow(
                    slug=slug,
                    name=name,
                    district=district,
                    preset_tags=_parse_tags(raw_tags),
                    source_url=source_url,
                    cluster=cluster,
                    ticket_cents=parse_ticket_cents(ticket_raw),
                    focus_hint=focus_hint,
                    assignee=assignee,
                )
            )
    return rows


def _is_valid_http_url(url: str) -> bool:
    parsed = urlsplit(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def fetch_web_page(
    url: str,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> FetchedPage:
    """抓取目标权威网页（严格校验 HTTP 200）并清洗提取中文正文。"""
    cleaned_url = url.strip()
    if not _is_valid_http_url(cleaned_url):
        raise ValueError(f"非法网页链接（仅支持 http/https）: {url}")
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        transport=transport,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        response = client.get(cleaned_url)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {cleaned_url}")
    title, text = extract_clean_html(response.text, max_chars=MAX_PAGE_CHARS)
    if not text:
        raise ValueError(f"网页正文为空: {cleaned_url}")
    return FetchedPage(url=cleaned_url, title=title, text=text)


def _build_extraction_prompt(row: CsvPlaceRow, page: FetchedPage) -> tuple[str, str]:
    allowed_tags = "、".join(sorted(CULTURE_TAGS))
    system = (
        "你是严谨的长沙地方志编辑（temperature=0 零发挥模式）。"
        "你只能依据下方提供的权威网页正文摘录事实，严禁编造正文未提及的年代、票价、网址或人物。"
        "必须仅输出一个严格 JSON 对象，不要附加任何解释或 Markdown 代码块。"
    )
    ticket_line = (
        f"参考门票（分）：{row.ticket_cents}（仅供参考，若正文未提及则不编造）\n"
        if row.ticket_cents is not None
        else ""
    )
    prompt = (
        f"地点名称：{row.name}\n"
        f"预计区县：{row.district}\n"
        f"预设标签：{', '.join(row.preset_tags)}\n"
        f"{ticket_line}"
        f"核查重点：{row.focus_hint}\n"
        f"允许的受控标签白名单（仅可从中挑选 1~4 个）：{allowed_tags}\n\n"
        "请输出严格 JSON：\n"
        "{\n"
        '  "summary": "20~120 字客观简介",\n'
        '  "culture_tags": ["历史"],\n'
        '  "open_hours": "正文提及的开放时间，未提及则填 null",\n'
        '  "source_title": "文献或页面标题",\n'
        '  "publisher": "发布机构或官网名称，未知填 null",\n'
        '  "facts": [{"claim": "仅基于正文的 1~3 条客观史实句子"}]\n'
        "}\n\n"
        f"【权威网页正文】\n{page.text}"
    )
    return system, prompt


def _resolve_coordinates(
    row: CsvPlaceRow, map_provider: MapProvider
) -> tuple[Decimal, Decimal, str]:
    candidates = map_provider.geocode(row.name, region="长沙")
    for cand in candidates:
        lat = Decimal(str(round(cand.point.lat, 6)))
        lon = Decimal(str(round(cand.point.lon, 6)))
        if LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]:
            cand_district = getattr(cand, "district", None)
            district = (
                cand_district
                if isinstance(cand_district, str) and cand_district in DISTRICTS
                else row.district
            )
            return lat, lon, district
    raise ValueError(f"未能通过地理编码获取长沙有效坐标: {row.name}")


def _extract_fields_from_llm(row: CsvPlaceRow, page: FetchedPage, llm: LLMClient) -> dict[str, Any]:
    system, prompt = _build_extraction_prompt(row, page)
    result = llm.complete(prompt, system=system)
    try:
        parsed = result.data()
    except ValueError:
        parsed = {}

    raw_summary = parsed.get("summary")
    summary = raw_summary.strip() if isinstance(raw_summary, str) else ""
    if len(summary) < 10:
        fallback_snippet = re.sub(r"\s+", " ", page.text).strip()[:120]
        summary = (
            fallback_snippet
            if len(fallback_snippet) >= 10
            else f"{row.name}位于长沙市{row.district}，相关资料摘录自权威公开文献。"
        )

    # 受控标签白名单严格过滤：先取 LLM 合法子集，再回退 CSV 预设标签，最终保底“历史”
    raw_tags = parsed.get("culture_tags")
    filtered_tags: list[str] = []
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            if isinstance(tag, str) and tag.strip() in CULTURE_TAGS:
                cleaned = tag.strip()
                if cleaned not in filtered_tags:
                    filtered_tags.append(cleaned)
    if not filtered_tags:
        filtered_tags = list(row.preset_tags)
    if not filtered_tags:
        filtered_tags = ["历史"]

    raw_hours = parsed.get("open_hours")
    open_hours = raw_hours.strip() if isinstance(raw_hours, str) and raw_hours.strip() else None

    raw_title = parsed.get("source_title")
    source_title = (
        raw_title.strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else (page.title or f"{row.name}权威参考资料")
    )[:255]

    raw_pub = parsed.get("publisher")
    publisher = raw_pub.strip()[:128] if isinstance(raw_pub, str) and raw_pub.strip() else None

    claims: list[str] = []
    raw_facts = parsed.get("facts")
    if isinstance(raw_facts, list):
        for item in raw_facts:
            if isinstance(item, dict):
                claim = item.get("claim")
            elif isinstance(item, str):
                claim = item
            else:
                claim = None
            if isinstance(claim, str) and claim.strip():
                claims.append(claim.strip())
            if len(claims) >= 3:
                break

    if not claims:
        first_sentence = re.split(r"[。\n]", page.text)[0].strip()
        claims = [first_sentence[:200] if first_sentence else summary]

    # 防幻觉铁律：source.url 强制原样锁死 CSV 真实 URL，confidence 固定为 likely
    facts = [
        {
            "claim": claim,
            "confidence": FactConfidence.LIKELY.value,
            "source": {
                "title": source_title,
                "url": row.source_url,
                "publisher": publisher,
            },
        }
        for claim in claims
    ]
    return {
        "summary": summary,
        "culture_tags": filtered_tags,
        "open_hours": open_hours,
        "facts": facts,
    }


def _load_existing_output(out_path: Path) -> list[dict[str, Any]]:
    if not out_path.exists():
        return []
    raw = json.loads(out_path.read_text(encoding="utf-8"))
    items = raw["places"] if isinstance(raw, dict) and "places" in raw else raw
    if not isinstance(items, list):
        raise ValueError(f"输出文件格式非法（需要列表或含 places 键的对象）: {out_path}")
    return [item for item in items if isinstance(item, dict) and item.get("slug")]


def _default_map_provider() -> MapProvider:
    fallback = FakeMapProvider()
    try:
        primary = get_map_provider()
    except MapProviderUnavailable:
        return fallback
    if isinstance(primary, FakeMapProvider):
        return fallback
    return FallbackMapProvider(primary=primary, fallback=fallback)


def run_etl(
    *,
    csv_path: str | Path,
    out_path: str | Path,
    limit: int | None = None,
    resume: bool = True,
    llm: LLMClient | None = None,
    map_provider: MapProvider | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> EtlSummary:
    """执行 CSV → 网页清洗 → 地理编码 → 零温度摘录 → SeedPlace 强校验落盘全流程。"""
    rows = parse_todo_csv(csv_path)
    output_file = Path(out_path)
    existing_items = _load_existing_output(output_file) if resume else []
    done_slugs = {str(item["slug"]) for item in existing_items}

    active_llm = llm or build_llm(temperature=0.0, json_mode=True)
    active_map = map_provider or _default_map_provider()

    summary = EtlSummary(total_rows=len(rows))
    collected: list[dict[str, Any]] = list(existing_items)
    processed_new = 0

    for row in rows:
        if limit is not None and processed_new >= limit:
            break
        if row.slug in done_slugs:
            summary.skipped_resumed += 1
            continue
        if not row.source_url:
            summary.skipped_missing_url += 1
            continue

        try:
            page = fetch_web_page(row.source_url, transport=http_transport)
            lat, lon, district = _resolve_coordinates(row, active_map)
            extracted = _extract_fields_from_llm(row, page, active_llm)
            candidate_payload = {
                "slug": row.slug,
                "name": row.name,
                "district": district,
                "lat": float(lat),
                "lon": float(lon),
                "summary": extracted["summary"],
                "culture_tags": extracted["culture_tags"],
                "status": PlaceStatus.VERIFIED.value,
                "open_hours": extracted["open_hours"],
                "facts": extracted["facts"],
            }
            validated = SeedPlace.model_validate(candidate_payload)
            serialized = validated.model_dump(mode="json", exclude_none=True)
            serialized["lat"] = float(validated.lat)
            serialized["lon"] = float(validated.lon)
            collected.append(serialized)
            done_slugs.add(row.slug)
            summary.generated += 1
            processed_new += 1
        except Exception as exc:  # noqa: BLE001 - 单行坏链接/校验失败不中断整批采集
            summary.failed += 1
            summary.errors.append(f"{row.slug} ({row.name}): {exc}")

    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(
        json.dumps({"places": collected}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary.total_output = len(collected)
    return summary


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="长沙文化点位半自动采集与零温度受控史实摘录工具（CD-04）"
    )
    parser.add_argument("--csv", required=True, help="输入点位 CSV 路径")
    parser.add_argument("--out", required=True, help="输出核验 JSON 路径")
    parser.add_argument("--limit", type=int, default=None, help="本次最多新增处理的点位数")
    parser.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否开启断点续跑（默认跳过输出文件中已存在的 slug）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    report = run_etl(
        csv_path=args.csv,
        out_path=args.out,
        limit=args.limit,
        resume=args.resume,
    )
    print(
        f"[ETL完成] 总行={report.total_rows} 新增={report.generated} "
        f"断点跳过={report.skipped_resumed} 待填URL={report.skipped_missing_url} "
        f"失败={report.failed} 输出累计={report.total_output}"
    )
    for err in report.errors:
        print(f"  [跳过] {err}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
