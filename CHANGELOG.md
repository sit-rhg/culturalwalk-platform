# 变更记录

## v1.0.2（2026-12-13）

- **契约与后端**：OpenAPI 增补 5 个端点至 41 路径 / 52 操作（`PATCH /users/me`、`POST /places/{place_id}/contributions`、`GET /publications`、`POST /plans/{plan_id}/share`、`GET /plans/shared/{share_token}`）；新增唯一迁移 `0022_community_idempotency`，社区 3 个写接口全量强制幂等防重；公开路线详情按节点 `source_ids` 真实聚合 `confidence` 并回显 `note`/`source_ids`；`RouteDraft` 回显 `theme_tags`/`duration_minutes`；规划 Agent 四步每步实时落库且异常不撞唯一索引；`logout` 原子 CAS 单审计 + `CurrentUser.is_staff()` 规范化。
- **前端闭环**：`/admin` 新增三 Tab（审核队列 + 已发布路线下线弹窗 + 管理员审计日志）与角色路由守卫；`/authoring` 补草稿头部元数据编辑、未发布草稿删除与每节点文化来源勾选/补充；`/planner` 移除假步骤定时器改用真实 `plan.steps[]`，新增历史行程回访/删除与公开分享只读页 `/plans/shared/:token`；新增公开作者主页 `/users/:id`、`/me` 简介内联编辑与我的行程入口、详情页作者备注/开放时间与高德 `WGS84→GCJ-02` 纠偏；清理死代码 `shared/capabilities.ts`。
- **质量门与文档**：全仓版本号升至 `1.0.2`；扩充 `scripts/e2e_demo.py` 与 Playwright（含 `mobile-375` 375×812 零横向滚动与首屏 ≤ 2s 验收）；看板扩至 71 张卡（154.5 人天）并同步全套文档。

## 2026-11-03 深夜

- 补齐契约剩余 26 个接口（审核发布闭环 8、社区互动 8、媒体/通知/地点 6、其余），45 个契约接口实现率 100%（PR #110）。
- 新增迁移 `0010_moderation_community_media`：submissions/review_tasks/review_actions/publications/comments/favorites/media_assets 七张表，可重放。
- 前端：401 刷新重试、待实现端点登记表、演示数据提示；多页接真接口。
- 脚本：`scripts/seed_demo.py`（幂等种子）、`scripts/e2e_smoke.py`（九步冒烟）。
- 台账补 P-14~P-18（迁移双头、lint 口径、缺表、契约漂移、占位签名）。

按时间倒序。每次合并到 main 前在 PR 里追加一行。

| 日期 | 范围 | 变更 | 负责人 |
| --- | --- | --- | --- |
| 2026-10-30 | FE/QA | 前端单测进 CI（`pnpm -C apps/web test`）；补共享层/路由/审核状态/三个页面冒烟测试，共 22 文件 128 例；修复无 `localStorage` 环境 import 即崩、非 JSON 响应解析崩溃；必读1/CONTRIBUTING/00 同步测试底线 | P1 |
| 2026-10-30 | M0 | 仓库迁到组织 `sit-rhg`（显示名 CulturalWalk）；必读1/必读2/00/CONTRIBUTING 同步新地址、组员找仓库与旧克隆改远端说明 | P1 |
| 2026-10-27 | M0 | 任务卡改由看板生成（cards.json / cards.yml / 认领清单.md），人天配平 107.5 | P1 |
| 2026-10-27 | M0 | 新增 `discovery` 只读模块；角色分工三处文档对齐 | P1 |
| 2026-10-26 | M0 | 仓库骨架、契约、九个模块、CI | P1–P4 |

## 2026-10-30

- 工程：新增 `scripts/preflight.sh`（一条命令跑后端 lint/测试、前端 typecheck/单测/构建、契约自检）；必读1 §2 修正为**真实可复制**的命令（仓库根没有 package.json，原 `pnpm typecheck` 等命令不存在）；新增 `docs/问题与回滚台账.md`（问题记录 + 回滚三板斧 + 基线 tag）。
