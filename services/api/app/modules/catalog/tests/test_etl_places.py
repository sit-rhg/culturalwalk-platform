"""CD-04 验收测试：长沙文化点位半自动采集与零温度史实摘录工具 etl_places.py（#240）。

全部测试 100% 离线执行（httpx.MockTransport + FakeLLM + FakeMapProvider），不联网、不花钱。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import httpx

from app.adapters.geo import FakeMapProvider
from app.modules.catalog.seed import CULTURE_TAGS, load_seed_places

try:
    from app.adapters.llm import FakeLLM
except ImportError:  # pragma: no cover
    from app.modules.planner.adapters.llm import FakeLLM  # type: ignore[no-redef]


def _load_etl_module() -> ModuleType:
    script_path = Path(__file__).resolve().parents[6] / "scripts" / "etl_places.py"
    spec = importlib.util.spec_from_file_location("etl_places", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


etl = _load_etl_module()


def _write_csv(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_html_cleaner_strips_noise_and_extracts_title() -> None:
    html = """
    <html>
      <head>
        <title>  岳麓书院简介 - 湖南省文旅厅  </title>
        <style>.hidden { display: none; }</style>
        <script>console.log("ignore me");</script>
      </head>
      <body>
        <nav>首页 | 新闻 | 登录</nav>
        <main>
          <h1>岳麓书院</h1>
          <p>岳麓书院创建于北宋开宝九年（976年），为古代四大书院之一。</p>
        </main>
        <footer>版权所有 ICP备</footer>
      </body>
    </html>
    """
    title, text = etl.extract_clean_html(html)
    assert title == "岳麓书院简介 - 湖南省文旅厅"
    assert "北宋开宝九年" in text
    assert "ignore me" not in text
    assert "首页 | 新闻" not in text
    assert "版权所有" not in text


def test_parse_csv_supports_both_real_and_compact_headers_and_ticket_cents(
    tmp_path: Path,
) -> None:
    # 格式 A：工作区 changsha_places_todo.csv 真实 10 列表头
    real_csv = _write_csv(
        tmp_path / "real.csv",
        [
            "片区编号,片区微环线名称,建议认领组员,点位名称(不与存量30点重复),建议英文slug,预计所在区县,推荐预设标签(用|分隔),浏览器搜索关键词提示,权威网页真实URL(组员填空),备注",
            "簇1,岳麓山簇,组员1,岳麓书院,yuelu-academy-test,岳麓区,历史|教育|非法标签,关键词,https://example.gov.cn/yuelu,北宋书院",
        ],
    )
    rows_a = etl.parse_todo_csv(real_csv)
    assert len(rows_a) == 1
    assert rows_a[0].slug == "yuelu-academy-test"
    assert rows_a[0].name == "岳麓书院"
    assert rows_a[0].preset_tags == ("历史", "教育")
    assert rows_a[0].source_url == "https://example.gov.cn/yuelu"

    # 格式 B：简化草案 10 列表头（含门票元转分）
    compact_csv = _write_csv(
        tmp_path / "compact.csv",
        [
            "片区簇,slug,地点名称(必填),区域(预期),建议受控标签(逗号分隔),建议时长(h),门票参考(元/0为免费),重点核查史实方向,认领人,权威网页真实URL(人工填1个即可)",
            '簇1,tianxin-test,天心阁,天心区,"历史,建筑",1.5,32,古城墙历史,组员1,https://example.gov.cn/tianxin',
        ],
    )
    rows_b = etl.parse_todo_csv(compact_csv)
    assert len(rows_b) == 1
    assert rows_b[0].ticket_cents == 3200
    assert rows_b[0].preset_tags == ("历史", "建筑")
    assert etl.parse_ticket_cents("免费开放") == 0


def test_etl_locks_csv_url_filters_tags_skips_404_and_resumes(tmp_path: Path) -> None:
    """端到端验收：URL 强锁死 CSV 原值、标签白名单过滤、404 跳过、断点续跑与 SeedPlace 校验。"""
    csv_file = _write_csv(
        tmp_path / "places.csv",
        [
            "片区编号,片区微环线名称,建议认领组员,点位名称(不与存量30点重复),建议英文slug,预计所在区县,推荐预设标签(用|分隔),浏览器搜索关键词提示,权威网页真实URL(组员填空),备注",
            "簇1,岳麓山簇,组员1,岳麓书院,yuelu-etl-test,岳麓区,历史|教育,kw,https://hunan.gov.cn/yuelu.html,书院",
            "簇2,老城簇,组员1,天心阁,tianxin-404-test,天心区,历史|建筑,kw,https://hunan.gov.cn/not-found.html,404坏链",
            "簇3,老城簇,组员1,太平老街,taiping-empty-url,天心区,民俗|美食,kw,,尚未填URL",
            "簇4,洲城簇,组员1,橘子洲,juzizhou-etl-test,岳麓区,自然|红色,kw,https://hunan.gov.cn/juzizhou.html,江洲",
        ],
    )
    out_file = tmp_path / "out_places.json"

    fetched_urls: list[str] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        fetched_urls.append(str(request.url))
        if request.url.path.endswith("not-found.html"):
            return httpx.Response(404, text="Not Found")
        if request.url.path.endswith("yuelu.html"):
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>湖南省政府-岳麓书院</title></head>"
                    "<body><p>岳麓书院创建于北宋开宝九年，开放时间 07:30-18:00。</p></body></html>"
                ),
            )
        return httpx.Response(
            200,
            text=(
                "<html><head><title>长沙文旅-橘子洲</title></head>"
                "<body><p>橘子洲位于长沙湘江江心，全天免费开放。</p></body></html>"
            ),
        )

    # 故意让假 LLM 尝试注入“伪造 URL”“非法标签”和“越权 verified”，验证代码防幻觉死锁！
    malicious_llm_json = json.dumps(
        {
            "summary": "始建于北宋开宝九年的湖湘千年学府，为中国古代四大书院之一。",
            "culture_tags": ["瞎编标签", "历史", "教育", "又一个非法标签"],
            "open_hours": "07:30-18:00",
            "source_title": "湖南省人民政府公开档案",
            "publisher": "湖南省人民政府",
            "facts": [
                {
                    "claim": "岳麓书院创建于北宋开宝九年（976年）。",
                    "confidence": "verified",
                    "source": {"url": "https://hallucinated.evil.example/fake"},
                }
            ],
        },
        ensure_ascii=False,
    )
    llm = FakeLLM(fixed_text=malicious_llm_json)

    # 第一轮：limit=1，先采集第 1 条（岳麓书院）
    report1 = etl.run_etl(
        csv_path=csv_file,
        out_path=out_file,
        limit=1,
        resume=True,
        llm=llm,
        map_provider=FakeMapProvider(),
        http_transport=httpx.MockTransport(transport_handler),
    )
    assert report1.generated == 1
    assert report1.total_output == 1
    assert len(fetched_urls) == 1

    # 第二轮：断点续跑不传 limit，应跳过已生成的 yuelu-etl-test，跳过 404 和空 URL，补采橘子洲
    report2 = etl.run_etl(
        csv_path=csv_file,
        out_path=out_file,
        resume=True,
        llm=llm,
        map_provider=FakeMapProvider(),
        http_transport=httpx.MockTransport(transport_handler),
    )
    assert report2.skipped_resumed == 1
    assert report2.skipped_missing_url == 1
    assert report2.failed == 1
    assert report2.generated == 1
    assert report2.total_output == 2
    # yuelu.html 仅在第 1 轮抓取过 1 次，断点续跑未重复抓
    assert fetched_urls.count("https://hunan.gov.cn/yuelu.html") == 1

    # 最终输出 JSON 100% 通过 catalog/seed.py 的 SeedPlace 强校验与 slug 唯一性检查
    validated_places = load_seed_places(out_file)
    assert [p.slug for p in validated_places] == ["yuelu-etl-test", "juzizhou-etl-test"]

    yuelu = validated_places[0]
    assert set(yuelu.culture_tags) <= set(CULTURE_TAGS)
    assert yuelu.culture_tags == ["历史", "教育"]
    assert yuelu.open_hours == "07:30-18:00"
    assert yuelu.facts[0].confidence.value == "likely"
    assert yuelu.facts[0].source is not None
    # 防幻觉死锁：强制锁死为 CSV 原 URL，绝不被假 LLM 篡改！
    assert yuelu.facts[0].source.url == "https://hunan.gov.cn/yuelu.html"

    juzizhou = validated_places[1]
    assert juzizhou.facts[0].source is not None
    assert juzizhou.facts[0].source.url == "https://hunan.gov.cn/juzizhou.html"
