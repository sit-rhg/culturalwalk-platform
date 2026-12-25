# A-07 高德地图真实 Key 人工验收清单

本清单对应 issue #296（U-02）：自动化测试已用假 AMap 与拦截脚本请求覆盖运行态逻辑，但真实高德 Key 的域名白名单、安全密钥、底图渲染与真实 GCJ-02 偏移只能在浏览器里人工确认。

## 1. 安全边界（先读）

- **严禁把真实 Key / 安全密钥写入仓库任何文件**（包括本文件、PR、issue、截图、录屏、HAR）。
- 只在本机使用未跟踪的 `apps/web/.env.local`（已在 `.gitignore` 中忽略）或临时进程环境变量。
- 高德 JS API 的脚本请求 URL 会带 `key=...`，因此在 DevTools Network 截图、录屏或导出 HAR 前必须打码/脱敏；不要导出 HAR 上传。
- 验收结束后删除 `apps/web/.env.local`，确认 `git status --short` 干净。
- `VITE_*` 变量会打进前端构建产物；本清单只用于本机 `dev:real` 验收，生产构建请使用部署平台的 secrets 注入。

## 2. 本地准备

在 `apps/web` 下创建未跟踪的 `.env.local`（示例，尖括号内容替换为本机真实值，不要提交）：

```dotenv
VITE_USE_MOCK=false
VITE_AMAP_KEY=<你的高德 Web 端 JS API Key>
VITE_AMAP_SECURITY_CODE=<对应安全密钥>
```

准备步骤：

1. 在高德开放平台为 Key 配置域名白名单，至少包含 `localhost:5173`（以及后续 staging/生产域名）。
2. 启动前端（默认连 `http://localhost:8000` 的真实后端）：
   ```powershell
   cd apps/web
   pnpm dev:real
   ```
   如需改后端地址，按仓库现有说明设置 `VITE_API_BASE_URL` 等变量；本清单不新增端点。
3. 准备数据：
   - 路线详情：任意含 2 个以上有效点位的路线（如演示种子路线）。
   - 规划结果：一个 `READY` 状态、至少 2 天且当天 `leg_from_prev.polyline` 含 2 个以上坐标点的计划。若真实后端该计划没有 polyline，则第 4 项只能确认点位与折线回退，需在记录中注明。

## 3. 验收用例

状态记为：通过 / 失败 / 未执行 / 不适用。每项记录实际现象，而不是只打勾。

| 编号 | 场景 | 操作 | 预期 |
| --- | --- | --- | --- |
| M1 | 无 Key 自动 SVG | 将 `VITE_AMAP_KEY` 留空（或删除 `.env.local`），重启 `dev:real`，打开路线详情并滚动到地图 | 地图区域显示 SVG 点位示意图，标注「点位示意图」；Network 中没有 `webapi.amap.com` 请求；无降级提示 |
| M2 | 有效 Key 初始化与底图 | 填入真实 `VITE_AMAP_KEY` / `VITE_AMAP_SECURITY_CODE`，重启后打开路线详情；先把地图滚动到进入视口附近（懒加载触发） | 出现高德底图，标注「高德地图」；Network 请求 `https://webapi.amap.com/maps?v=2.0&key=...` 成功（URL 含 Key，注意脱敏）；Console 无安全密钥/域名白名单报错 |
| M3 | 点位、序号与 GCJ-02 对齐 | 对照路线点位名称/坐标查看地图 | 同一路线的数字标记与 SVG/列表顺序一致；GCJ-02 坐标不再二次偏移（与高德底图上的实际位置吻合，而不是明显偏东/偏北） |
| M4 | 路线折线与 setFitView | 打开含多个点位的路线详情 | 标记之间显示蓝色折线；首次进入地图视野自动包含全部点位（fitView），无标记被裁到视野外 |
| M5 | 激活切换 panTo | 在地图下方点位列表依次点击/悬停第 2、3 个点位；再直接点击地图上的数字 marker | 列表中当前点位与地图高亮 marker 同步；地图平移到对应点位（panTo）；点击 marker 时页面滚动/定位到对应点位列；点击 marker 本身不会误触底图 |
| M6 | sticky 地图与定位按钮 | 在路线详情向下滚动到点位列，确认地图仍停靠可见；点击「定位到地图」按钮 | 地图在滚动中保持 sticky；点击定位按钮回到地图区域；在系统开启「减少动态效果」或 DevTools 模拟 `prefers-reduced-motion: reduce` 时使用即时滚动而非平滑动画 |
| M7 | 规划页按天切换 | 打开已保存的 `READY` 计划，进入结果区；点击「第 1 天」「第 2 天」Tab | Tab 切换后地图点位与 `leg_from_prev.polyline` 折线同步更新，视野重新适配当天全部点位；无上一天残留 marker/折线 |
| M8 | 失败回退（无效 Key / 断网 / 脚本被拦截） | 填写一个无效或被吊销的 Key，或在 DevTools 屏蔽 `webapi.amap.com` 后重新打开路线详情并触发地图 | 不出现空白地图；回退为 SVG 点位示意图，并显示「在线地图暂不可用，已切换为点位示意图」；注入的 `script` 标签被清理；恢复网络/有效 Key 后刷新页面可重试成功 |
| M9 | 8 秒超时回退（可选，自动化已覆盖） | 用代理/不可达 DNS 等方式让 `webapi.amap.com` 请求悬挂不返回（仅 DevTools 的 Block 是立即失败，不触发超时） | 约 8 秒后回退 SVG 并显示同一提示「在线地图暂不可用，已切换为点位示意图」；页面其余功能仍可用 |
| M10 | 移动端与卸载清理 | 在 375×812 视口重复 M2/M5/M6；从路线详情站内跳转到其他路由再返回 | 地图、点位、定位按钮可用且不被底栏遮挡；离开页面时无报错、无定时器/地图实例残留（可在 Console 观察） |

补充说明：

- 有 Key 但加载失败/超时后，`amap-loader` 会清理模块级单例 Promise 与 `script` 标签，下一次挂载/刷新会重新尝试；当前 RouteMap 不提供单独的「重试加载高德」按钮，因此人工重试用刷新或重新进入页面。
- 自动化已覆盖 M1、M4（fitView 参数）、M5（panTo/点击/激活）、M7（按天切换）、M8/M9（失败/超时回退）；真实底图渲染、GCJ-02 视觉对齐、sticky/定位按钮和移动端仍需人工确认。

## 4. 自动化前置检查

人工验收前在仓库根目录或 `apps/web` 下运行并记录结果：

```powershell
pnpm -C apps/web typecheck
pnpm -C apps/web test
pnpm -C apps/web build
pnpm -C apps/web test:e2e:map
```

`test:e2e:map` 使用独立配置 `apps/web/playwright.map.config.ts`，启动 5180（无 Key）/ 5181（假 Key）两个 Vite 服务，注入假 `AMap` 并拦截 `/api/v1/**` 与 `webapi.amap.com` 请求；不会读取真实 Key，也不依赖后端或外网。默认使用本机 Chrome，CI 通过 `E2E_CHANNEL=chromium` 使用自带 Chromium。

## 5. 验收记录模板（复制到 PR / issue 评论）

```markdown
### A-07 高德真实 Key 人工验收记录

- 验收时间：YYYY-MM-DD HH:mm（Asia/Shanghai）
- 验收人：
- 浏览器 / 系统：
- 前端 commit：
- 启动方式：本地 dev:real + 真实高德 Key（Key / 安全密钥仅本机 .env.local，未入库）
- 高德控制台域名白名单已配置：是 / 否
- 演示数据：路线 id=___；计划 id=___（READY，天数=___）

| 编号 | 结果（通过/失败/未执行/不适用） | 实际现象 / 备注 |
| --- | --- | --- |
| M1 无 Key 自动 SVG |  |  |
| M2 有效 Key 初始化与底图 |  |  |
| M3 点位序号与 GCJ-02 对齐 |  |  |
| M4 路线折线与 setFitView |  |  |
| M5 激活切换 panTo / marker 点击 |  |  |
| M6 sticky 地图与定位按钮 / reduced-motion |  |  |
| M7 规划页按天切换点位与折线 |  |  |
| M8 失败回退与清理 |  |  |
| M9 8 秒超时回退（可选） |  |  |
| M10 移动端与卸载清理 |  |  |

- Console 异常 / 截图说明（已脱敏，不包含 Key）：
- 清理确认：已删除本机 apps/web/.env.local，`git status --short` 干净：是 / 否
- 结论：通过 / 有条件通过 / 不通过（未通过项与后续 issue）：
```

## 6. 已知限制

- 高德 JS API v2 的配额、域名白名单与安全密钥校验属于高德控制台配置，不在仓库内可自动化验证。
- 当前仓库的自动化地图 E2E 是「假 AMap / 拦截网络」的可控运行态覆盖，不验证真实底图瓦片、路线绘制精度和高德服务端行为。
- 人工验收使用的真实 Key 仅限本机，不作为 CI 或仓库配置的一部分。
