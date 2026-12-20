# 变更记录

## Unreleased（v1.1 迭代开发中）

- **前端 UI-3 正式底座（PR #235，`45bfc6b`，Tag `ui3-main-v1`）**：全站升级为 UI-3 Urban Guides Studio 综合方案 C（无衬线高密度导览设计 Token、墨黑主入口、浅钴蓝选中态、次要控件无感化）；新增发现页顶部 Bento 精选轮播橱窗、6 大地标跑马灯、统一 `RouteCover` 封面组件与路线详情页双向联动 `RouteMap` 工作台；接入经人工逐张核验纠偏的长沙 30 景点与 11 路线共 53 张高德实景 `.webp` 图（`P-102`、`P-103`）。
- **路线稳定主表与版本修订 Fork（PR #232～#234，`7e4eaa1` / `d1e235f` / `774f233`）**：新增迁移 `0024_route_stable_table` 建立 `routes` 稳定主表并回填历史已发布路线（#210）；升级稳定路线读写服务与发布/下线当前版本指针原子切换（#211）；新增已发布路线修订接口 `POST /routes/{route_id}/fork`（#212，`openapi.yaml` 契约版本升至 `2.1.0`，`P-104`）。
- **台账与基线治理（`P-105`）**：全量清零 `docs/问题与回滚台账.md` 中的历史占位符与失效哈希，按 `P-105`～`P-01` 严格倒序重排，补齐 `0001`～`0024` 全 27 个数据库迁移回滚指引，并在 `1ea1918` 补打正式 `v1.0.2` Release Tag。

## v1.0.2（2026-12-20 正式封版，Tag `v1.0.2` @ `1ea1918`）

### 评审跟进与幂等治理收口（PR #231，`1ea1918`，Closes #230）
- **契约与版本解耦**：`docs/api/openapi.yaml` `info.version` 升至 `2.0.1`（与应用发版号 `1.0.2` 解耦单调递增），在 `docs/03-接口契约规范.md` 明确版本演进与公开路线节点置信度两档聚合口径。
- **幂等 TTL 与统一校验**：新增迁移 `0023_idempotency_ttl_share`（兼容 PostgreSQL `VARCHAR(32)` 迁移号长度守卫，`P-100`），建立 `planner_idempotency_responses` 表并为 `community_idempotency_responses.created_at` 建索引；新增 24h TTL 清理脚本 `services/api/scripts/purge_idempotency.py`；抽取全站公共依赖 `app.core.deps.IdempotencyKey` 拦截纯空白幂等键（`P-99`）。

### 功能交付（PR #203，`27ed126`，2026-12-13）
- **契约与后端**：OpenAPI 增补 5 个端点至 41 路径 / 52 操作（`PATCH /users/me`、`POST /places/{place_id}/contributions`、`GET /publications`、`POST /plans/{plan_id}/share`、`GET /plans/shared/{share_token}`）；新增唯一迁移 `0022_community_idempotency`，社区 3 个写接口全量强制幂等防重；公开路线详情按节点 `source_ids` 真实聚合 `confidence` 并回显 `note`/`source_ids`；`RouteDraft` 回显 `theme_tags`/`duration_minutes`；规划 Agent 四步每步实时落库且异常不撞唯一索引；`logout` 原子 CAS 单审计 + `CurrentUser.is_staff()` 规范化。
- **前端闭环**：`/admin` 新增三 Tab（审核队列 + 已发布路线下线弹窗 + 管理员审计日志）与角色路由守卫；`/authoring` 补草稿头部元数据编辑、未发布草稿删除与每节点文化来源勾选/补充；`/planner` 移除假步骤定时器改用真实 `plan.steps[]`，新增历史行程回访/删除与公开分享只读页 `/plans/shared/:token`；新增公开作者主页 `/users/:id`、`/me` 简介内联编辑与我的行程入口、详情页作者备注/开放时间与高德 `WGS84→GCJ-02` 纠偏；清理死代码 `shared/capabilities.ts`。
- **质量门与文档**：全仓版本号升至 `1.0.2`；扩充 `scripts/e2e_demo.py` 与 Playwright（含 `mobile-375` 375×812 零横向滚动与首屏 ≤ 2s 验收）；看板扩至 71 张卡（154.5 人天）并同步全套文档。

### 全仓深度体检与缺陷加固（封版前收口）
- **后端安全、幂等与并发**：
  - SQLite 连接自动开启 `PRAGMA foreign_keys=ON`、`busy_timeout=15000` 及文件库 `WAL` 模式，消除删除草稿遗留孤儿节点与双进程锁库；生产配置检查对 `env`/`storage_backend` 归一化大小写，堵死 `ENV=PROD` 绕过默认密钥/S3 强校验；JWT 缺核心声明统一返 401；SPA 兜底拦截未知 `/api/*` 返 404 JSON；`CORSMiddleware` 移至最外层保证 4xx/5xx 响应也带 CORS 头；未捕获异常补充 `logger.exception` 与 `request_id`。
  - 审核域 `submit()` 先验作者权限再查幂等（防越权读取他人投稿），全部 7 个写操作幂等指纹纳入目标对象 ID 防跨对象重放，`unpublish` 改原子 CAS 条件更新防并发双审计，审核/下线理由去首尾空白防纯空格绕过；草稿 `patch_cas` 补 `EDITING` 守卫、`duration_minutes` 约束 `0..1440`、`create` 并发唯一冲突走 SAVEPOINT、`replace_nodes` 对 `media_asset_ids`/`source_ids` 保序去重。
  - 规划域软删行程后复用原 `Idempotency-Key` 返 409 而非 500；分享令牌改原子 CAS 签发防并发覆盖；`latest_run` 补 `id.desc()` 排序兜底；补齐 `crs`/`place_missing`/`created_at` UTC 与转草稿 `source_ids` 预校验；球面距离计算钳位防浮点越界。
  - 媒体域扫描队列过滤已软删资产防队头卡死，解码前校验尺寸/像素并捕获 `DecompressionBombError`，单条扫描包 SAVEPOINT 防毒图阻塞队列，`create_intent` 补参数一致性校验与并发 SAVEPOINT；修复 S3/MinIO SigV4 预签名策略缺少 `x-amz-*` 条件及 `S3ObjectStore` 路径二次编码 `%25XX` 导致的 403。
  - 社区域公开详情 `ETag` 改按响应内容计算并加 `Vary: Authorization` / 登录态 `private, no-cache`（修复收藏/评论后 304 脏缓存）；版本历史接口仅返已发布版本（不再暴露未过审草稿版本）；取消收藏与通知已读均改原子 CAS 防并发冲突/双审计；拒绝负数时长筛选；清理社区服务层 4 处直 `commit` 改 `flush` 并补全审计 `request_id`；目录 `add_fact` 幂等指纹纳入 `place_id`；`scripts/seed_demo.py` 仅在草稿为 `EDITING` 时重写节点，修复隔天重跑演示脚本失败。
- **OpenAPI 契约同步**：`openapi.yaml` 版本号升至 `1.0.2`，补全 `GET /routes` 的 `city`/`sort`、`RouteDetail` 节点 `place_missing` 及可空字段定义并重新生成 `packages/contracts/src/types.ts`。
- **前端稳定性、校验与 Mock 对齐**：
  - 新增 `shared/uuid.ts` 兼容非 HTTPS 局域网环境；`shared/api.ts` 根治 401 错峰并发刷新竞态与登出期刷新结果回写，为 `/auth/refresh` 补 15s 超时并将断网归一为 `NETWORK_ERROR`；修复 `storage.ts` 内存回退残留与 `Modal.vue` 初始挂锁/SSR 报错；删除死代码 `shared/ui/DemoNotice.vue`；`vite.config.ts` 代理改用 `127.0.0.1`。
  - 修复发现页翻页失败清空列表且锁死错误态、清空筛选不回清 URL 参数；修复规划页取消轮询 Promise 悬挂、第 45 次成功误判超时与连点串台；修复创作页保存时静默丢失 `media_asset_ids` 与区间最高价、412 冲突提示被刷新覆盖及切页卡骨架屏；修复审核台未检验任务归属、Diff 漏 `audience`、并发看 A 审 B 与翻页条件漂移；全站统一待核价文案（避免全待核价误显 `¥0`）、补全切页 `loadSeq` 防串与字段边界校验；同步对齐 `shared/mock` 行为。
- **脚本、打包、CI 与回归测试**：加固 Windows 便携包 `start.bat`（ASCII + CRLF、`py`/`python` 探测、每次迁移与 `seeded.flag` 防半截建库）；打包与 Release 默认版本号升至 `1.0.2` 并忽略 `tests`；CI `e2e` 补起 `planner.worker` 与 `e2e_demo.py`；移动端 E2E 首屏计时前增加预热；新增后端 `test_v102_audit_hardening.py`（8 条）与前端 `v102-hardening.spec.ts`（6 条）专项回归测试。

## v0.1.0 及 M1～M4 联调收口（2026-11-04 ～ 2026-11-13，Tag `v0.1.0` @ `ccdd83f`）

- **工具链与跨平台启动（PR #202，`5c2701a`；`P-45`～`P-55`、`P-93`、`P-101`）**：新增一键演示脚本 `scripts/demo_up.sh`、Windows 免安装便携包构建与 GitHub Release 自动流水线（`.github/workflows/release.yml`，Tag `v0.1.0`）；CI 与本地统一对齐 Node 24 + pnpm 12.5.1 + Python 3.12 并补 macOS `启动 CultureWalk.command`。
- **RBAC、会话安全、幂等与状态机硬化（`P-30`～`P-44`、`P-56`～`P-96`）**：拆分 `AdminDep` 与 `EditorDep`（`P-68`、`P-90`），补齐 Argon2 防用户名枚举、refresh 重放全会话吊销与停用账号即时吊销（`P-77`、`P-78`、`P-89`）；串行落地迁移 `0011`～`0021`（渠道列、媒体引用与软删、发布部分唯一索引、受众人群列、目录/路线/审核/评论幂等表、规划步骤唯一索引、节点 `source_ids` 透传 #187）；完成 A/B/C/D 四个工作包 48 项联调缺陷清零与 Postgres/Playwright 进 CI（PR #194～#201）。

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
