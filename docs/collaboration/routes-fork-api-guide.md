# 路线 Fork 与多版本发布接口对接说明（V11-B10）

> 面向 A 组 #227 与前端联调。**请以真实接口为准**：`POST /api/v1/routes/{route_id}/fork`
> 已在主干上线，请求体为空，必须带 `Idempotency-Key`。旧讨论里「先复制草稿再改内容」的
> 自造流程不需要再接，Fork 会直接从线上不可变快照复制一份属于当前登录用户的新草稿。

## 1. 一句话结论

- **作者** Fork 自己的公开路线：新草稿沿用原 `route_id`，继续发布就是这条路线的新版本。
- **非作者** Fork 别人的公开路线：复制一份独立新草稿，`route_id` 为 `null`，首次发布生成新路线。
- 不论谁 Fork，都不接受在请求里改路线内容；要改标题/节点，Fork 之后走原有草稿 PATCH/PUT。
- 一条路线同一时间只能有一条在架发布记录；**直接发 v2 会报 409 `ROUTE_ALREADY_PUBLISHED`**，
  必须先下线旧发布记录，再发布 v2。

## 2. 认证、幂等与公共约定

- Base URL：`/api/v1`；除公开读取外均需 `Authorization: Bearer <access_token>`。
- 写操作要求请求头 `Idempotency-Key`（建议前端每次用户动作生成一个新的 UUID）。
  - 同一个 key 重复发起同一请求：返回首次创建的那份草稿（201 语义重放），不会重复建。
  - 同一个 key 被用于另一条路线/另一份请求体：409 `IDEMPOTENCY_KEY_REUSED`，换 key 重试。
  - 缺少或空 `Idempotency-Key`：422（统一错误信封）。
- 统一错误信封：`{"error": {"code", "message", "request_id", "details": []}}`；
  前端按 `code` 分支，不要匹配 message 文案。
- 草稿的 `lock_version` 用于乐观锁：PATCH 草稿、PUT 节点要带 `If-Match: <lock_version>`，
  冲突返回 412；每次修改成功后 `lock_version + 1`。
- 发布记录、投稿详情里的枚举值都是大写（`PUBLISHED`、`APPROVED`、`EDITING` 等）；
  审核决定的 `action` 是小写（`approve` / `request_changes` / `reject`）。

## 3. Fork 接口

```http
POST /api/v1/routes/{route_id}/fork
Authorization: Bearer <token>
Idempotency-Key: 6f1c2c9e-6f43-4d1e-a2b2-5a9d0f0c1a11
```

无请求体。成功返回 **201**，响应体是 `RouteDraftOut`：

```json
{
  "id": "0d6c9f8e-6a1e-4a3c-9a7e-0f2a1b3c4d5e",
  "route_id": "2f9b1c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
  "title": "岳麓山到橘子洲",
  "summary": "从书院中轴走到江边",
  "cover_asset_id": "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
  "cover_url": "/api/v1/media/7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d/file",
  "theme_tags": ["历史", "江景"],
  "duration_minutes": 240,
  "audience": ["general"],
  "state": "EDITING",
  "lock_version": 1,
  "base_version_id": "9e8d7c6b-5a49-4382-8170-6f5e4d3c2b1a",
  "updated_at": "2026-12-23T10:00:00Z"
}
```

要点：

- `base_version_id` 指向被复制的线上版本，提交审核时用它计算「上一版本」。
- 节点、来源、笔记等全部从版本快照复制；**作者 Fork 会保留节点图片**（`media_asset_ids`），
  **非作者 Fork 不复制媒体**，避免把他人的素材带进新路线。
- 作者 Fork 保留原封面（`cover_asset_id` / `cover_url`）；非作者 Fork 的封面为 `null`。
  作者封面的解析顺序与发现页/公开详情一致：**主表 `Route.cover_asset_id` 优先，历史快照缺键时回退快照值**。
  解析到的封面必须仍属于作者、未删除且已扫描通过，否则作者 Fork 返回 `422 VALIDATION_FAILED`
  （`details[].field == "cover_asset_id"`），避免把失效封面带进新草稿；非作者 Fork 不复制封面，不受原封面状态影响。
- 提交审核冻结版本（`freeze_version`）同样校验草稿封面；失效/隔离/他人封面会返回
  `422 VALIDATION_FAILED`，需要先在草稿里移除或更换封面。
- 作者 Fork 保留原频道；非作者 Fork 一律为普通用户路线（发布后 `channel=user`）。
- 如果路线还未发布、已下线或不存在：404 `ROUTE_NOT_FOUND`；未登录：401 `UNAUTHORIZED`。
- Fork 会写审计日志 `route.fork`，`after_hash` 为被复制版本的 `content_hash`。

### 3.1 作者与非作者对照

| 场景 | `route_id` | 频道 | 封面 | 节点媒体 | 首次发布结果 |
| --- | --- | --- | --- | --- | --- |
| 作者 Fork 自己的路线 | 原路线 ID | 原频道 | 保留 | 保留 | 同一 `route_id` 的新版本 |
| 非作者 Fork 公开路线 | `null` | `user` | `null` | 清空 | 新生成 `route_id` |

> 前端判断展示文案用响应里的 `route_id` 即可：`route_id !== null` 表示「为这条路线准备新版本」，
> `route_id === null` 表示「复制成了我自己的新路线」。

## 4. 多版本发布完整时序

以「编辑/管理员」角色为审核与发布人；普通用户只能创建、修改、提交和 Fork。

### 4.1 首次发布 v1

1. `POST /api/v1/route-drafts`（带 `Idempotency-Key`）创建草稿，得到草稿 `id` 与 `lock_version`。
2. `PUT /api/v1/route-drafts/{draft_id}/nodes`（`If-Match` + `Idempotency-Key`）写入节点；
   节点可带 `place_id`、`stay_minutes`、`note`、`price_min/max`、`source_ids`、`media_asset_ids`。
3. `POST /api/v1/route-drafts/{draft_id}/submit`（`Idempotency-Key`），请求体 `{"note": "请审核"}`。
   返回 `SubmissionOut`，其中 `version_id` 指向刚冻结的版本，`content_hash` 是发布授权的一部分。
4. 审核人领取任务：`POST /api/v1/review/tasks/{task_id}/claim`（Editor/Admin）。
5. 审核决定：`POST /api/v1/review/tasks/{task_id}/decision`，请求体 `{"action": "approve"}`。
6. 发布：`POST /api/v1/submissions/{submission_id}/publish`（Editor/Admin），请求体：

   ```json
   {
     "version_id": "<submission.version_id>",
     "content_hash": "<submission.content_hash>"
   }
   ```

   成功返回 201 `PublicationOut`：`id`、`route_id`、`version_id`、`content_hash`、`state`、`published_at`。

### 4.2 作者 Fork 发布 v2

1. 记录当前在架发布记录 `current_publication_id = pub1.id`（可从
   `GET /api/v1/submissions/{submission_id}` 读取，或审核端发布响应里保存）。
2. 作者 `POST /api/v1/routes/{route_id}/fork`，得到新草稿；响应 `route_id` 与原路线一致，
   `base_version_id` 指向 v1。
3. 按需 `PATCH /api/v1/route-drafts/{draft_id}` 或 `PUT .../nodes` 修改内容。
4. `POST /api/v1/route-drafts/{draft_id}/submit`，得到 v2 的 `SubmissionOut`。
5. 审核通过后**不要直接发布**：此时 v1 仍在架，发布接口会返回
   **409 `ROUTE_ALREADY_PUBLISHED`**。
6. 先下线旧发布记录：

   ```http
   POST /api/v1/publications/{current_publication_id}/unpublish
   Authorization: Bearer <editor/admin token>
   Idempotency-Key: ...
   Content-Type: application/json

   {"reason": "升级到第二版路线"}
   ```

   `reason` 至少 5 个字符。下线成功后公开详情/公开列表立刻不可见（404），
   但路线数据与收藏/评论记录保留。
7. 再发布 v2（同上，用 v2 submission 的 `version_id` + `content_hash`）。

发布成功后应能验证：

- `PublicationOut.route_id` 与 v1 相同，`version_id` 指向 v2；
- `GET /api/v1/routes/{route_id}` 的 `version_id` 是 v2，标题/节点是新内容；
- `GET /api/v1/routes/{route_id}/versions`（需登录）按 `created_at desc, version_no desc`
  倒序返回 `[v2, v1]`；这是版本记录创建时间顺序，不等同于发布时间顺序；
- v1 的 `RouteVersion.snapshot` / `content_hash` 不变；
- 同一 `route_id` 下的收藏数、评论数保留（`is_favorited` 随登录用户变化）。

### 4.3 连续多代（v1 → v2 → v3）

上一代发布完成后再从 `GET /api/v1/routes/{route_id}` 获取当前发布记录/版本，重复 4.2 的
Fork → 修改 → 提交 → 审核 → 冲突 → 下线旧发布 → 发布新版本即可。每一代的 `route_id`
保持不变；`version_no` **按草稿独立编号**（作者 Fork 出来的新草稿第一版仍是 `version_no=1`），
所以不要用 `version_no` 判断第几代，按 `GET /versions` 的返回顺序或 `created_at` 为准。

### 4.4 非作者 Fork 发布新路线

1. 登录用户对公开路线调用 Fork，得到 `route_id=null` 的独立草稿（封面、节点媒体为空）。
2. 自行补内容、提交、审核、发布；首次发布时后端用确定性 UUID 生成新的 `route_id`，
   之后这条路线归该用户所有，不影响原路线。

## 5. 公开读取与兼容接口

- 列表：`GET /api/v1/routes` 支持 `q`、`theme`、`audience`、`city`、`duration`、
  `budget_max`、`channel`、`sort=hot|latest|oldest`、`cursor`、`limit`。
  `city` 仅识别长沙（`changsha`/`长沙`/`长沙市`），其他城市返回空页。
- 详情：`GET /api/v1/routes/{route_id}`。支持 `If-None-Match` + `ETag` 返回 304；
  响应头含 `Cache-Control: public, no-cache` 与 `Vary: Authorization`（CORS 中间件可能再追加
  `Origin`，前端按「包含 Authorization」判断即可）。带登录态时 `is_favorited` 为该用户状态，
  缓存策略为私有。
- 版本：`GET /api/v1/routes/{route_id}/versions` 必须登录，匿名 401；只返回真实发布过
  （`Publication` 记录存在）的版本，被拒绝或未过审的 Fork 版本不会混入公开历史；
  路线下线或不存在时 404。
- 发布记录：`GET /api/v1/publications`（Editor/Admin）支持 `state`、`cursor`、`limit`。
- 节点公开字段：`place`（含 `id`/名称/地址等）、`stay_minutes`、`transport`、`note`、
  `price_min/max`、`source_ids`、`confidence`、`place_missing`、`media_asset_ids`；
  旧快照缺少 `cover_asset_id` / `channel` / `audience` / `source_ids` / `note` 时按空值或
  默认值兼容读取，不会 500。

## 6. 错误码速查（与本流程相关）

| HTTP | `error.code` | 触发场景 | 前端处理建议 |
| --- | --- | --- | --- |
| 400 | `INVALID_CURSOR` / `INVALID_DURATION_FILTER` | 游标与排序错配、duration 非法 | 重置分页/参数 |
| 401 | `UNAUTHORIZED` | 未登录或 token 失效 | 跳转登录 |
| 404 | `ROUTE_NOT_FOUND` | 路线不存在/未发布/已下线，Fork 或读取 | 提示路线不可用、刷新列表 |
| 409 | `ROUTE_ALREADY_PUBLISHED` | 路线已有在架发布记录时直接发新版本 | 引导先下线旧发布记录再发布 |
| 409 | `IDEMPOTENCY_KEY_REUSED` | 同一 `Idempotency-Key` 复用在不同路线/内容 | 生成新 key 重试 |
| 412 | `STALE_DRAFT_VERSION` | `If-Match` 与草稿 `lock_version` 不一致 | 重新拉取草稿再提交 |
| 422 | `VALIDATION_FAILED` | 缺 `Idempotency-Key`、字段校验失败、未知 place/不合规媒体引用；作者 Fork 或提交审核时封面失效/隔离/属于他人 | 读取 `details` 定位字段（封面为 `cover_asset_id`） |

## 7. 给 A 组 #227 的接入清单

1. 路线卡片/详情页的「复制路线 / 制作我的版本」按钮直接调
   `POST /api/v1/routes/{route_id}/fork`，**不要**再手工 POST 草稿再复制节点。
2. 每次点击生成新的 `Idempotency-Key`；网络重试复用同一个 key。
3. Fork 成功后跳草稿编辑页，用返回的 `id` 拉 `GET /api/v1/route-drafts/{id}`（详情里
   `nodes[].media_asset_ids` 已返回，图片直接用 `GET /api/v1/media/{id}` 与
   `/api/v1/media/{id}/file` 回显，不必再调额外接口）。
4. 提交/审核/发布流程沿用现有审核页面；作者看到 `route_id` 非空表示「升级原路线」，
   发布前若收到 409 `ROUTE_ALREADY_PUBLISHED`，提示到发布管理里先下线当前在架记录。
5. 版本历史仅在登录后的路线详情/编辑页调用 `GET /api/v1/routes/{route_id}/versions`，
   不要用 `version_no` 当跨版本序号（Fork 新草稿从 1 重新编号）。

## 8. 本地联调与回归测试

- 回归测试：`services/api/app/modules/routes/tests/test_version_fork_regression.py`
  - `test_real_publication_multiversion_fork_upgrade_flow`
  - `test_three_generations_fork_and_republish_keep_route_identity`
  - `test_legacy_snapshot_missing_fields_reads_and_forks_without_500`
  - `test_author_fork_keeps_cover_and_non_author_clears_it`
  - `test_seed_demo_published_routes_can_all_be_forked`
- 运行：`cd services/api && ./.venv/Scripts/python.exe -m pytest app/modules/routes/tests/test_version_fork_regression.py -o addopts="" -q`
- 演示数据：在仓库根执行 `python scripts/seed_demo.py --database-url sqlite:///./demo.db`
  灌出的 16 条已发布路线，均可直接由种子用户（`demo@demo.local` / `Demo12345!`）Fork，
  测试内已逐条验证。
- 本次改动无迁移、无 OpenAPI 契约变更。
