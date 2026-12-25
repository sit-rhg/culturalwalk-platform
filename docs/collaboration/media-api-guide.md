# 媒体上传、封面与公开读图对接说明（V11-B06）

面向：A 组前端（创作页封面、节点实景图、发现页/详情页/主页展示）与审核端联调。
对应任务卡：V11-B06（#209）；可靠性修订见 #302（P1）。涉及契约：`docs/api/openapi.yaml`（当前 2.1.10）。

> **先纠正旧卡 #218 / #219 的 3 处认知偏差**
>
> 1. **封面字段只有一个：`cover_asset_id`**。旧卡里的 `cover_media_id` 不存在；`cover_url` 是后端只读派生字段，前端不要提交 `cover_url`、不要自己拼接图片地址，也不要再建一套“封面上传”接口。草稿创建/修改统一提交 `cover_asset_id`，节点图统一提交 `media_asset_ids`。
> 2. **单图上限是 10 MB（10,485,760 字节），不是 5 MB**。`POST /media/intent` 的 `size` 必须等于随后真实上传的文件字节数；票据里的 `size` 也按这个值签发，上传时文件多一个字节都会 413。
> 3. **`RouteDraftDetail.nodes[].media_asset_ids` 已经返回**。旧卡说“详情不回显图片、需要本地缓存”不成立；刷新后直接用 `media_asset_ids` 逐个调用 `GET /media/{id}` 查状态、用 `/api/v1/media/{id}/file`（或 `?variant=thumb`）回显即可。不要把图片 URL 存 `localStorage`，也不要再新增前端“三步 Fork”或 `capabilities.ts` 逻辑。

## 1. 全链路时序

```text
前端/调用方                         API / Worker                             说明
    |                                  |                                     |
    |-- POST /media/intent ----------->| 生成 PENDING 票据（asset_id）        | 需登录 + Idempotency-Key
    |<-- 201 {asset_id, upload_url,    |                                     |
    |        fields, expires_at} ------|                                     |
    |                                  |                                     |
    |-- POST upload_url (multipart) -->| 验签 + 校验大小/魔数，写入隔离区     | 免登录；原样提交 fields + file
    |<-- 204 --------------------------|                                     |
    |                                  |                                     |
    |-- POST /media/{id}/complete ---->| 状态切到扫描队列（pending→scanning）  | 需登录 + Idempotency-Key
    |<-- 202 {scan_state: scanning} ---|                                     |
    |                                  |                                     |
    |                                  |-- worker 扫描（自动/常驻/单次）       | 解码、去 EXIF、生成缩略图
    |                                  |   通过：zone=clean, scan_state=clean | 坏图/缺对象：rejected，成功后删除隔离区文件；
    |                                  |                                     | 存储/未知异常：保留 scanning，下一轮重试
    |                                  |                                     |
    |-- GET /media/{id}（轮询）------->| 返回 scan_state / url               | 需要登录
    |<-- 200 {scan_state: clean,       |                                     |
    |        url: /api/v1/media/... } -|                                     |
    |                                  |                                     |
    |-- GET /api/v1/media/{id}/file -->| 匿名读取原图 / 缩略图               | 仅 clean 且未删除可读
    |<-- 200 image/* ------------------| Cache-Control: public, max-age=300  |
    |                                  |                                     |
    |-- PATCH /route-drafts/{id} ----->| 提交 cover_asset_id（可为 null 清空）| 需登录 + If-Match + Idempotency-Key
    |-- PUT /route-drafts/{id}/nodes ->| 提交 nodes[].media_asset_ids        | 同一锁版本、同一幂等约定
    |                                  |                                     |
    |-- 提交审核 / 审核通过 / 发布 ----->| 发布时把封面同步到 routes.cover_asset_id
    |                                  |                                     |
    |-- GET /routes 或 /routes/{id} -->| 返回真实 cover_url（非 clean 则为 null）| 匿名可访问
    |-- GET /api/v1/media/{id}/file -->| 匿名读图                             |
```

要点：上传接口本身**不需要登录、不需要 `Idempotency-Key`**；它的身份凭证就是票据里的 `fields`。`intent` 与 `complete` 需要登录和 `Idempotency-Key`。扫描是异步的，上传完成不等于可引用；必须等 `scan_state == "clean"` 才能设为封面或节点图。

## 2. 上传接口样例

### 2.1 申请上传票据

```http
POST /api/v1/media/intent
Authorization: Bearer <access_token>
Idempotency-Key: 2c4f0d6e-6b1a-4a5e-9f3e-8f0a1b2c3d4e
Content-Type: application/json

{
  "filename": "cover.jpg",
  "mime": "image/jpeg",
  "size": 43210
}
```

`mime` 仅支持 `image/jpeg`、`image/png`、`image/webp`；`size` 为 1..10485760。

```json
{
  "asset_id": "8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f",
  "upload_url": "/api/v1/media/upload",
  "fields": {
    "key": "quarantine/8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f/cover.jpg",
    "Content-Type": "image/jpeg",
    "size": "43210",
    "expires": "1766470000",
    "signature": "<64 位小写 hex>"
  },
  "expires_at": "2026-12-22T12:00:00Z"
}
```

`upload_url` 在 `storage_backend=local` 时固定为 `/api/v1/media/upload`，在 `s3` 时为对象存储的预签名 POST 地址。前端只需把 `upload_url` 原样作为请求地址、`fields` 原样作为表单字段，不要自行拼 S3 域名。

### 2.2 提交文件

```http
POST /api/v1/media/upload
Content-Type: multipart/form-data

key=<fields.key>
Content-Type=<fields["Content-Type"]>
size=<fields.size>
expires=<fields.expires>
signature=<fields.signature>
file=@cover.jpg;type=image/jpeg
```

注意表单字段名是 **`Content-Type`（大小写和连字符都不能改）**，不要写成 `content_type` 或 `mime`；`file` 必须是最后一项且文件字节数正好等于 `size`。

成功返回 `204 No Content`，无响应体。重复上传同一票据、或资产已不处于 `PENDING/quarantine`，返回 `409 MEDIA_ALREADY_UPLOADED`，不会覆盖已有文件。

### 2.3 通知上传完成

```http
POST /api/v1/media/{asset_id}/complete
Authorization: Bearer <access_token>
Idempotency-Key: 6e9d3d7b-1e76-4f4a-9f4e-3d1c0b9a8e7f
```

返回 `202`：首次调用会把 `MediaAsset.scan_state` 从 `pending` 置为 `scanning`（已处于 `scanning`/`clean` 的重复调用原样返回 `202`，不会退回 `pending`）。之后：

- 后台 worker 常驻时自动扫描；
- 测试/脚本可调用 `python scripts/media_scan_worker.py --once` 或直接 `worker.run_once()`；
- 前端每 1 秒轮询 `GET /api/v1/media/{asset_id}`，最多 30 次；超时提示“图片扫描中，请稍后重试”。

### 2.4 查询状态与回显

```http
GET /api/v1/media/{asset_id}
Authorization: Bearer <access_token>
```

```json
{
  "id": "8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f",
  "zone": "clean",
  "scan_state": "clean",
  "url": "/api/v1/media/8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f/file",
  "width": 1200,
  "height": 800
}
```

只有 `zone == "clean"` 且 `scan_state == "clean"` 时 `url` 才有值。`scan_state == "rejected"` 时需换新图重新 `intent`（旧 `asset_id` 不可复用）；后端不向前端暴露扫描器内部拒绝原因。

公开读图：

```http
GET /api/v1/media/{asset_id}/file
GET /api/v1/media/{asset_id}/file?variant=thumb
```

- 不需要登录；`variant` 默认 `original`，`thumb` 返回 WebP 缩略图（4:3 裁切场景直接使用）。
- 响应头固定：`Cache-Control: public, max-age=300`、`X-Content-Type-Options: nosniff`、`Content-Disposition: inline`。图片可能被删除或替换，不能声明为长期 immutable；缓存最多 5 分钟后重新校验。
- 资产不存在、已软删、未扫描、扫描拒绝、隔离区文件、对象缺失，一律 `404 MEDIA_NOT_FOUND`，不泄露隔离区是否存在。对象存储暂时不可用返回 `503 MEDIA_STORAGE_UNAVAILABLE`，前端可展示占位并在稍后重试，不要误判成图片已删除。**不要在图片 URL 上拼 `?token=...`，也不要把受保护的 `GET /media/{id}` 返回的临时地址当作图片 src。**

## 3. 草稿封面与节点图

### 3.1 设置/清除封面

```http
PATCH /api/v1/route-drafts/{draft_id}
Authorization: Bearer <access_token>
If-Match: 3
Idempotency-Key: a1b2c3d4-e5f6-4789-9abc-def012345678
Content-Type: application/json

{ "cover_asset_id": "8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f" }
```

清除封面传 `{"cover_asset_id": null}`；不传该字段表示不改。封面资产必须同时满足：属于当前用户、`zone/scan_state == clean`、未被软删。否则返回 `422 VALIDATION_FAILED`：

```json
{
  "error": {
    "code": "VALIDATION_FAILED",
    "message": "封面引用的媒体不可用",
    "details": [
      { "field": "cover_asset_id", "reason": "媒体不存在、尚未通过扫描，或无权引用" }
    ]
  }
}
```

成功后响应为 `RouteDraft`，包含 `cover_asset_id`、`cover_url`、新的 `lock_version`；后续节点保存/再次 PATCH 要用新锁版本做 `If-Match`。

### 3.2 保存节点媒体

```http
PUT /api/v1/route-drafts/{draft_id}/nodes
Authorization: Bearer <access_token>
If-Match: 4
Idempotency-Key: b2c3d4e5-f6a7-4890-abcd-ef0123456789
Content-Type: application/json

{
  "nodes": [
    {
      "place_id": "11111111-1111-1111-1111-111111111111",
      "stay_minutes": 60,
      "transport": "walk",
      "media_asset_ids": ["8f7c1d2e-4a5b-6c7d-8e9f-0a1b2c3d4e5f"]
    }
  ]
}
```

- 每节点 `media_asset_ids` 上限 6 张，顺序即展示顺序；留空数组表示移除该节点全部图片。
- 所有引用图片同样必须属于当前用户且扫描通过；任一张不满足，整个请求返回 `422 VALIDATION_FAILED`，`details[].field` 形如 `nodes.0.media_asset_ids`，不要只重试某一张，应先把该 ID 从数组移除。
- `GET /api/v1/route-drafts/{draft_id}` 返回的 `nodes[].media_asset_ids` 就是已保存的图片引用，刷新后直接按 ID 回显；节点详情不返回图片 URL 数组，前端用 `/media/{id}/file` 自行组装（或以 `GET /media/{id}` 返回的 `url` 为准）。

### 3.3 发布后的公开展示

审核通过并发布后，封面同步到路线主表；以下入口的 `cover_url` 均由后端按 clean 状态实时派生：

- `GET /api/v1/routes` 列表项；
- `GET /api/v1/routes/{route_id}` 详情；
- `GET /api/v1/users/{user_id}/profile` 的 `published_routes[]`；
- 草稿列表/详情返回的 `cover_url`（仅 clean 时有值，否则为 `null`）。

如果封面图后来被删除或资产不可用，公开接口的 `cover_url` 为 `null`，前端按无封面占位处理，不要缓存旧 URL。
提交审核冻结版本时后端会再次校验草稿封面；此时若封面已失效/隔离/不属于作者，会返回 `422 VALIDATION_FAILED`，先在草稿里移除或更换封面再提交。

### 3.4 删除图片与 Fork 规则

- `DELETE /api/v1/media/{id}`：若当前用户自己的草稿（封面或节点）仍引用该图，返回 `409 MEDIA_IN_USE`，`details[].field` 为 `media_asset_ids`，`reason` 指明草稿 id；先在草稿里移除引用再删图。
- 他人草稿引用你的图片不会阻止你删除（也不会在 409 文案里泄露他人草稿信息）；删除后他人界面按不可用处理。
- 非作者 Fork 已发布路线时，后端会自动清空新草稿的 `cover_asset_id` 和所有节点 `media_asset_ids`；前端不要把父路线的图片 ID 复制到 Fork 草稿。
- 作者 Fork 自己已发布的路线时，封面先按线上主表列、再按历史快照回退解析，并校验仍属于作者且 clean；不可用时返回 `422 VALIDATION_FAILED`，不会带入新草稿。

## 4. 错误码表

| HTTP | code | 触发场景 | 前端处理 |
| --- | --- | --- | --- |
| 401 | `UNAUTHORIZED` | 未登录/令牌失效（intent、complete、GET 媒体状态、草稿接口） | 走统一刷新/登录流程 |
| 403 | `MEDIA_FORBIDDEN` | 查看或确认他人媒体（`GET /media/{id}`、`complete`） | 只操作当前登录用户自己的资产 |
| 403 | `MEDIA_INVALID_SIGNATURE` | 上传票据字段被改、签名不匹配 | 重新调用 `intent`，不要重试旧票 |
| 403 | `MEDIA_UPLOAD_EXPIRED` | 本地 `/media/upload` 验签时票据已过期 | 重新 `intent` |
| 404 | `MEDIA_NOT_FOUND` | 媒体不存在、已软删、未通过扫描、对象缺失，或公开读图对象非 clean | 提示图片不可用；草稿里按无图处理 |
| 503 | `MEDIA_STORAGE_UNAVAILABLE` | 公开读图时对象存储暂时不可用 | 显示占位并稍后重试，不要当作图片已删除 |
| 404 | `NOT_FOUND` | 当前为 `s3` 后端却调用本地 `/media/upload` | 检查 `upload_url`，不要硬编码上传地址 |
| 409 | `MEDIA_ALREADY_UPLOADED` | 同一票据已上传；资产已不是 `PENDING`/`quarantine` | 查询 `/media/{id}`；不要重复上传 |
| 409 | `MEDIA_REJECTED` | 已拒绝的媒体再次调用 `complete` | 重新选图并 `intent`，不要复用旧资产 |
| 409 | `MEDIA_UPLOAD_EXPIRED` | `intent` 幂等重放或 `complete` 时票据已过期 | 重新 `intent` |
| 409 | `MEDIA_INTENT_DELETED` | 旧 `Idempotency-Key` 命中已软删的 intent | 换一个新的 `Idempotency-Key` 重新 `intent` |
| 409 | `MEDIA_NOT_CLEAN` | 直接调用底层引用校验时图片未 clean（草稿接口会包装成 422，见下） | 等扫描完成或更换图片 |
| 409 | `MEDIA_IN_USE` | 删除被自己草稿封面/节点引用的图片 | 先移除引用再删 |
| 413 | `MEDIA_TOO_LARGE` | 文件超过票据签名的 `size`、超过 10MB，或请求体明显超限 | 前端选图时提示大小上限；不要只改 `size` 字段 |
| 422 | `MEDIA_SIZE_MISMATCH` | 空文件，或实际字节数 ≠ 票据 `size` | 用原始文件重新 `intent` |
| 422 | `MEDIA_MIME_MISMATCH` | 文件头魔数与声明的 `Content-Type` 不符 | 提示格式不支持/文件损坏 |
| 422 | `VALIDATION_FAILED` | 封面/节点引用了他人、未扫描、已删或不存在的媒体；或 `variant` 非法 | 读取 `error.details[].field` 定位，换成本人 clean 图片 |

错误信封统一为 `{"error": {"code", "message", "details"?, "request_id"?}}`。

## 5. Worker 启停与运维

扫描 worker 负责把 `complete` 后的图片从隔离区解码、去 EXIF、生成 WebP 缩略图，通过后写入 `clean/` 并把资产置为 `clean`；坏图或缺失对象置为 `rejected`，数据库提交成功后再清理隔离区原件。对象存储故障等暂时性异常保留 `scanning` 并把该资产挪到队尾，下一轮重试，不再把抖动误判成永久拒绝。

```bash
# 常驻模式（生产/本地开发与 API 同时启动）
cd services/api
.venv/bin/python scripts/media_scan_worker.py
.venv/bin/python scripts/media_scan_worker.py --interval 2 --limit 20

# 只跑一轮（测试、脚本或 Cron）
.venv/bin/python scripts/media_scan_worker.py --once
```

Windows 用 `.venv\Scripts\python.exe scripts\media_scan_worker.py ...`。

- 默认 `--interval 2.0` 秒、`--limit 20`；队列有 clean/rejected 结果时立即继续处理下一批，空队列按 `--interval` 休眠；整轮异常或整批 skipped 时指数退避（以 `--interval` 为基数逐轮翻倍，±20% 抖动后再截断，最终不超过 60 秒）。
- 扫描成功/拒绝后的原件删除挂在数据库事务提交后执行；提交回滚时保留隔离区原件并清理本轮写出的 clean/缩略图，避免孤儿对象挡住重试。`scan_pending` 的每条资产使用 savepoint，savepoint 退出不触发顶层清理，只有外层事务真正提交/回滚才清理对象队列。
- `SIGINT` / `SIGTERM` 优雅退出；单轮异常只记录日志并回滚，不中断常驻进程。
- 多 worker 部署建议使用 PostgreSQL（`FOR UPDATE SKIP LOCKED` 抢占队列）；SQLite 仅适合本地单 worker。
- 所需环境变量：`DATABASE_URL`（数据库）、`STORAGE_BACKEND=local|s3`、`MEDIA_STORAGE_ROOT`（本地对象根目录，默认 `var/media`）、`MEDIA_MAX_BYTES`（默认 10485760）；S3 模式还需要 S3 地址/桶/密钥配置。
- 健康检查：`GET /api/v1/media/{id}` 一直停留在 `pending`/`scanning` 时，先确认 worker 进程在运行；`--once` 退出码非 0 表示本轮整体异常（如数据库不可达），查看日志。

## 6. 前端自测清单

- [ ] 选图前校验类型 jpeg/png/webp 和大小 ≤10MB；`intent` 的 `size` 用 `file.size` 原值。
- [ ] 上传用 `intent` 返回的 `upload_url` 和 `fields`，不自行拼接 URL，不把 `fields` 里的 `Content-Type` 改名。
- [ ] 上传返回 204 后才调用 `complete`；轮询 `GET /media/{id}` 直到 clean/rejected，超时按 30 次上限提示。
- [ ] 封面只提交 `cover_asset_id`；清空传 `null`；不要在 PATCH 里传 `cover_url`。
- [ ] 节点图通过 `PUT /nodes` 提交 `media_asset_ids`；刷新后从 `GET /route-drafts/{id}` 的 `nodes[].media_asset_ids` 恢复。
- [ ] 所有写接口带 `If-Match`（草稿当前 `lock_version`）和 `Idempotency-Key`；412 时重新拉最新草稿，不要覆盖。
- [ ] 公开页用 `cover_url` / `GET /api/v1/media/{id}/file` 作为 `img src`，不附带 Authorization；`cover_url` 为 `null` 时显示占位图。
