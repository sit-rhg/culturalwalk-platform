"""演示链路自动验收（v1.1.0 全闭环）：对着**已经跑起来**的后端（默认 127.0.0.1:8000）走一遍完整闭环。

覆盖：
- /health 版本号校验（自动对齐 services/api/pyproject.toml）
- 登录普通用户 / 编辑 / 管理员
- PATCH /users/me 更新简介 + 公开主页校验
- 发现页列表校验
- 提交规划 → 轮询真实 4 步 Agent 进度 → 公开分享（匿名 200 脱敏 / 无效 token 404）→ 转草稿
- 普通用户补充地点待核实来源（强制 unverified）→ 更新草稿元数据 + 节点绑定来源与备注
- 投稿 → 审核退回（填理由）→ 修改重投 → 审核通过 → 发布上线
- 公开详情校验真实 confidence / 备注 / 来源 / 开放时间
- 社区收藏、评论、置顶 + 幂等缺头 422 / 同键重放 / 异参 409
- GET /publications 权限与列表 → 下线 → 公开详情立即 404 → GET /audit-logs 权限与留痕
- 删除行程后 404

前置：后端与 planner worker 都在跑，且库是 `scripts/seed_demo.py` 灌过的演示库。

用法（仓库根目录）：

    ./services/api/.venv/bin/python scripts/e2e_demo.py
    ./services/api/.venv/bin/python scripts/e2e_demo.py --base http://127.0.0.1:8000

全部通过时打印 `DEMO OK` 并以 0 退出；任一步失败时打印失败步骤与响应体，以 1 退出。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import tomllib
import urllib.error
import urllib.request
import uuid

PASSWORD = "Demo12345!"
PYPROJECT_PATH = pathlib.Path(__file__).resolve().parents[1] / "services" / "api" / "pyproject.toml"


def _expected_api_version() -> str:
    """从 services/api/pyproject.toml 动态读取期望版本号，避免发版时漏改脚本硬编码。"""
    with PYPROJECT_PATH.open("rb") as fh:
        data = tomllib.load(fh)
    version = str(data.get("project", {}).get("version", "")).strip()
    if not version:
        raise RuntimeError(f"无法从 {PYPROJECT_PATH} 读取 project.version")
    return version


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    root_url = args.base.rstrip("/")
    base = root_url + "/api/v1"
    stamp = uuid.uuid4().hex[:6]
    title = f"演示用：湘江边三站 {stamp}"

    def call(method: str, path: str, body=None, token=None, extra=None, *, raw_root=False):
        data = json.dumps(body).encode() if body is not None else None
        url = (root_url if raw_root else base) + path
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("content-type", "application/json")
        if token:
            req.add_header("authorization", "Bearer " + token)
        for key, value in (extra or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw[:300].decode("utf-8", "replace")

    def idem() -> dict[str, str]:
        return {"Idempotency-Key": "demo-" + uuid.uuid4().hex[:12]}

    def login(username: str) -> tuple[str, dict]:
        status, data = call(
            "POST", "/auth/login", {"username": username, "password": PASSWORD}
        )
        assert status == 200, (status, data)
        return data["access_token"], data["user"]

    def step(name: str, fn):
        try:
            result = fn()
        except Exception as exc:
            print(f"[FAIL] {name}: {exc}")
            raise SystemExit(1) from exc
        print(f"[OK] {name}" + (f" -> {result}" if result is not None else ""))
        return result

    def check_health() -> str:
        expected_version = _expected_api_version()
        status, data = call("GET", "/health", raw_root=True)
        assert status == 200, (status, data)
        assert data.get("version") == expected_version, (
            f"版本号应为 {expected_version}，实际 {data}"
        )
        return f"version={data['version']}"

    step("健康检查与版本号", check_health)

    user, user_obj = login("demo@demo.local")
    print("[OK] 登录 demo@demo.local (user)")
    editor, _ = login("editor@demo.local")
    print("[OK] 登录 editor@demo.local (editor)")
    reviewer, _ = login("reviewer@demo.local")
    print("[OK] 登录 reviewer@demo.local (admin)")

    def update_bio_and_check_profile() -> str:
        orig_bio = user_obj.get("bio")
        new_bio = f"长沙老城漫步记录者（{stamp}）"
        status, updated = call("PATCH", "/users/me", {"bio": new_bio}, token=user)
        assert status == 200 and updated.get("bio") == new_bio, (status, updated)
        status, profile = call("GET", f"/users/{user_obj['id']}/profile")
        assert status == 200 and profile["user"]["bio"] == new_bio, (status, profile)
        # 还原简介避免污染演示数据
        call("PATCH", "/users/me", {"bio": orig_bio}, token=user)
        return "PATCH /users/me 与公开主页同步"

    step("修改个人简介并验证公开主页", update_bio_and_check_profile)

    routes = step("发现页", lambda: call("GET", "/routes?limit=50")[1]["items"])
    step(
        "  已发布至少 2 条", lambda: len(routes) >= 2 or _fail(f"只有 {len(routes)} 条")
    )

    plan_id = step(
        "提交规划",
        lambda: call(
            "POST",
            "/plans",
            {"city": "changsha", "days": 1, "people": 2, "budget_total": 60000},
            token=user,
            extra=idem(),
        )[1]["id"],
    )

    def wait_plan() -> str:
        for _ in range(40):
            _, data = call("GET", f"/plans/{plan_id}", token=user)
            if data["state"] in ("READY", "FAILED"):
                if data["state"] == "FAILED":
                    _fail(data.get("error_code"))
                agents = [s.get("agent") for s in data.get("steps") or []]
                assert len(agents) == 4, f"应有 4 条 Agent 步骤记录，实际 {agents}"
                return f"READY，{len(data['days_plan'][0]['items'])} 个点位，steps={agents}"
            time.sleep(2)
        _fail("超时未完成：planner worker 没在跑？")

    step("agent 跑完规划并落 4 步留痕", wait_plan)

    def share_plan_flow() -> str:
        status, shared = call(
            "POST", f"/plans/{plan_id}/share", {}, token=user, extra=idem()
        )
        assert status == 200 and shared.get("share_token"), (status, shared)
        token = shared["share_token"]
        status, pub = call("GET", f"/plans/shared/{token}")
        assert status == 200, (status, pub)
        for forbidden in ("id", "user_id", "run_id", "share_token", "steps", "preferences"):
            assert forbidden not in pub, f"分享响应泄露字段 {forbidden}"
        bad_status, _ = call("GET", "/plans/shared/invalid-token-does-not-exist")
        assert bad_status == 404, f"无效分享 token 应 404，实际 {bad_status}"
        return shared["share_path"]

    step("行程公开分享（匿名 200 脱敏 + 无效 404）", share_plan_flow)

    draft_id = step(
        "行程转路线草稿",
        lambda: call(
            "POST", f"/plans/{plan_id}/to-draft", {}, token=user, extra=idem()
        )[1]["draft_id"],
    )

    places = step("取点位与已有来源", lambda: call("GET", "/places?limit=6")[1]["items"])
    place_ids = [p["id"] for p in places][:3]
    step(
        "  至少 3 个", lambda: len(place_ids) >= 3 or _fail(f"只有 {len(place_ids)} 个")
    )

    def fetch_verified_source_and_contribute() -> dict[str, str]:
        # 节点 1：拿点位 0 已核验来源；节点 2：普通用户新补一条待核实来源
        _, p0 = call("GET", f"/places/{place_ids[0]}")
        verified_src_id = ""
        for fact in p0.get("facts") or []:
            if fact.get("confidence") == "verified" and fact.get("sources"):
                verified_src_id = fact["sources"][0]["id"]
                break
        assert verified_src_id, f"点位 {place_ids[0]} 缺少已核验来源"

        status, contrib = call(
            "POST",
            f"/places/{place_ids[1]}/contributions",
            {
                "claim": f"演示补充：老街口青石板仍保留清末排水沟（{stamp}）。",
                "source": {
                    "title": f"社区口述走访记录 {stamp}",
                    "publisher": "本地居民口述",
                },
            },
            token=user,
            extra=idem(),
        )
        assert status == 201, (status, contrib)
        assert contrib["confidence"] == "unverified", contrib
        contrib_src_id = contrib["sources"][0]["id"]
        return {"verified": verified_src_id, "unverified": contrib_src_id}

    src_map = step("普通用户补来源（强制 unverified）", fetch_verified_source_and_contribute)

    def update_draft_meta_and_nodes() -> str:
        _, draft = call("GET", f"/route-drafts/{draft_id}", token=user)
        status, patched = call(
            "PATCH",
            f"/route-drafts/{draft_id}",
            {
                "title": title,
                "summary": "演示验收自动生成（含来源绑定与备注）",
                "theme_tags": ["历史", "老街"],
                "duration_minutes": 180,
            },
            token=user,
            extra={"If-Match": str(draft.get("lock_version", 0)), **idem()},
        )
        assert status == 200, (status, patched)
        assert patched.get("theme_tags") == ["历史", "老街"], patched
        assert patched.get("duration_minutes") == 180, patched

        status, updated = call(
            "PUT",
            f"/route-drafts/{draft_id}/nodes",
            {
                "nodes": [
                    {
                        "place_id": place_ids[0],
                        "stay_minutes": 45,
                        "transport": "walk",
                        "note": "一早入馆人少，优先看碑刻。",
                        "source_ids": [src_map["verified"]],
                    },
                    {
                        "place_id": place_ids[1],
                        "stay_minutes": 40,
                        "transport": "walk",
                        "note": "注意看街口排水石槽。",
                        "source_ids": [src_map["unverified"]],
                    },
                    {
                        "place_id": place_ids[2],
                        "stay_minutes": 35,
                        "transport": "walk",
                    },
                ]
            },
            token=user,
            extra={"If-Match": str(patched["lock_version"]), **idem()},
        )
        assert status == 200, (status, updated)
        return "元数据与 3 个节点（含来源与备注）写入完成"

    step("更新草稿元数据与绑定来源节点", update_draft_meta_and_nodes)

    def submit_and_find_task() -> dict[str, str]:
        status, sub = call(
            "POST", f"/route-drafts/{draft_id}/submit", {}, token=user, extra=idem()
        )
        assert status == 201, (status, sub)
        sub_id = sub["id"]
        _, tasks = call("GET", "/review/tasks?limit=50", token=reviewer)
        hit = next((t for t in tasks["items"] if t.get("submission_id") == sub_id), None)
        if not hit:
            _fail(f"找不到投稿 {sub_id} 对应的审核任务")
        return {"task_id": hit["id"], "submission_id": sub_id}

    round1 = step("第 1 次投稿并定位审核任务", submit_and_find_task)

    def request_changes_round1() -> str:
        tid = round1["task_id"]
        st, body = call(
            "POST", f"/review/tasks/{tid}/claim", {}, token=reviewer, extra=idem()
        )
        assert st == 200, (st, body)
        st, body = call(
            "POST",
            f"/review/tasks/{tid}/decision",
            {
                "action": "request_changes",
                "reason": "演示退回：请补充第三站的步行提示与开放时间注意事项。",
            },
            token=reviewer,
            extra=idem(),
        )
        assert st == 200, (st, body)
        return f"task={tid} 已退回修改"

    step("审核员退回修改", request_changes_round1)

    def revise_and_resubmit() -> dict[str, str]:
        _, draft = call("GET", f"/route-drafts/{draft_id}", token=user)
        assert draft["state"] == "EDITING", draft
        nodes = [
            {
                "place_id": (n.get("place") or {}).get("id") or n.get("place_id"),
                "stay_minutes": n["stay_minutes"],
                "transport": n["transport"],
                "note": n.get("note") or "第三站步行约 10 分钟，注意周一闭馆。",
                "source_ids": n.get("source_ids") or [],
            }
            for n in draft["nodes"]
        ]
        st, updated = call(
            "PUT",
            f"/route-drafts/{draft_id}/nodes",
            {"nodes": nodes},
            token=user,
            extra={"If-Match": str(draft["lock_version"]), **idem()},
        )
        assert st == 200, (st, updated)
        return submit_and_find_task()

    round2 = step("作者修改备注并重新投稿", revise_and_resubmit)

    def approve_and_publish() -> dict[str, str]:
        tid = round2["task_id"]
        sid = round2["submission_id"]
        st, body = call(
            "POST", f"/review/tasks/{tid}/claim", {}, token=reviewer, extra=idem()
        )
        assert st == 200, (st, body)
        st, body = call(
            "POST",
            f"/review/tasks/{tid}/decision",
            {"action": "approve", "reason": "演示验收：修订完整，来源可追溯。"},
            token=reviewer,
            extra=idem(),
        )
        assert st == 200, (st, body)
        st, sub = call("GET", f"/submissions/{sid}", token=reviewer)
        assert st == 200, (st, sub)
        st, pub = call(
            "POST",
            f"/submissions/{sid}/publish",
            {"version_id": sub["version_id"], "content_hash": sub["content_hash"]},
            token=reviewer,
            extra=idem(),
        )
        assert st in (200, 201), (st, pub)
        return {"publication_id": pub["id"], "route_id": pub["route_id"]}

    pub_info = step("审核通过并发布上线", approve_and_publish)
    route_id = pub_info["route_id"]
    pub_id = pub_info["publication_id"]

    def verify_public_detail() -> str:
        items = call("GET", "/routes?limit=50")[1]["items"]
        if not any(item["id"] == route_id for item in items):
            _fail("新路线没出现在发现页")
        st, detail = call("GET", f"/routes/{route_id}")
        assert st == 200, (st, detail)
        day_items = detail["days"][0]["items"]
        assert day_items[0]["confidence"] == "verified", day_items[0]
        assert day_items[0]["note"] == "一早入馆人少，优先看碑刻。", day_items[0]
        assert day_items[1]["confidence"] == "unverified", day_items[1]
        # 节点 3 未显式绑定 source_ids，按规范回退到天心阁地点库事实最高置信度（verified）
        assert day_items[2]["confidence"] == "verified", day_items[2]
        return "列表可见，详情真实 confidence（verified/unverified）与备注一致"

    step("验证发现页与详情真实可信度聚合", verify_public_detail)

    def community_and_idempotency() -> str:
        # 收藏缺 Idempotency-Key → 422
        st, _ = call("POST", f"/routes/{route_id}/favorite", None, token=user)
        assert st == 422, f"收藏缺幂等头应 422，实际 {st}"
        fav_key = idem()
        st1, _ = call("POST", f"/routes/{route_id}/favorite", None, token=user, extra=fav_key)
        st2, _ = call("POST", f"/routes/{route_id}/favorite", None, token=user, extra=fav_key)
        assert st1 == 204 and st2 == 204, (st1, st2)

        # 发两条评论，测试置顶同键重放与异参 409
        st, c1 = call(
            "POST",
            f"/routes/{route_id}/comments",
            {"body": "演示评论 1：这条路线走下来很顺"},
            token=user,
            extra=idem(),
        )
        assert st == 201, (st, c1)
        st, c2 = call(
            "POST",
            f"/routes/{route_id}/comments",
            {"body": "演示评论 2：早上去体验更好"},
            token=user,
            extra=idem(),
        )
        assert st == 201, (st, c2)

        pin_key = idem()
        st1, p1 = call("POST", f"/comments/{c1['id']}/pin", None, token=user, extra=pin_key)
        st2, p2 = call("POST", f"/comments/{c1['id']}/pin", None, token=user, extra=pin_key)
        assert st1 == 200 and st2 == 200 and p1["id"] == p2["id"], (st1, st2, p1, p2)

        st3, conflict = call(
            "POST", f"/comments/{c2['id']}/pin", None, token=user, extra=pin_key
        )
        assert st3 == 409 and conflict["error"]["code"] == "IDEMPOTENCY_KEY_REUSED", (
            st3,
            conflict,
        )
        return "收藏 422/204 重放 + 评论 + 置顶同键重放/异参 409 全通过"

    step("社区互动与幂等防重验证", community_and_idempotency)

    def publications_unpublish_and_audit() -> str:
        st_user, _ = call("GET", "/publications?state=PUBLISHED", token=user)
        assert st_user == 403, f"普通用户查 publications 应 403，实际 {st_user}"
        st_ed, pub_list = call("GET", "/publications?state=PUBLISHED&limit=50", token=editor)
        assert st_ed == 200, (st_ed, pub_list)
        assert any(p["id"] == pub_id for p in pub_list["items"]), "已发布列表中未找到目标路线"

        st_unpub, unpub = call(
            "POST",
            f"/publications/{pub_id}/unpublish",
            {"reason": "演示验收：测试下线后前台立即不可见并写入审计"},
            token=editor,
            extra=idem(),
        )
        assert st_unpub == 200 and unpub["state"] == "UNPUBLISHED", (st_unpub, unpub)

        st_gone, _ = call("GET", f"/routes/{route_id}")
        assert st_gone == 404, f"下线后公开详情应 404，实际 {st_gone}"

        st_ed_audit, _ = call(
            "GET", f"/audit-logs?object_type=publication&object_id={pub_id}", token=editor
        )
        assert st_ed_audit == 403, f"editor 查审计日志应 403，实际 {st_ed_audit}"

        st_adm_audit, logs = call(
            "GET",
            f"/audit-logs?object_type=publication&object_id={pub_id}",
            token=reviewer,
        )
        assert st_adm_audit == 200, (st_adm_audit, logs)
        assert any(
            log.get("action") == "publication.unpublish" for log in logs["items"]
        ), logs
        return "GET /publications + 下线立即 404 + 审计日志留痕全通过"

    step("已发布列表、下线 404 与审计日志校验", publications_unpublish_and_audit)

    def delete_plan_and_verify_404() -> str:
        st, _ = call("DELETE", f"/plans/{plan_id}", token=user)
        assert st == 204, st
        st_after, _ = call("GET", f"/plans/{plan_id}", token=user)
        assert st_after == 404, st_after
        return f"plan={plan_id} 删除后 404"

    step("删除行程并验证 404", delete_plan_and_verify_404)

    print("\nDEMO OK")
    return 0


def _fail(message):
    raise RuntimeError(message)


if __name__ == "__main__":
    sys.exit(main())
