# TECH_SPEC: `astrbot_plugin_napcat_panel`

## 1. 需求与定位（JTBD）
- 注册原生 `napcat_qr` 平台适配器，支持在 AstrBot 内扫码直连并自动配通 OneBot v11 反向 WS。
- 在 AstrBot 侧栏 iframe 中免密嵌入官方 NapCat WebUI，并提供静默启停控制与新窗口打开能力。

## 2. Non-Goals
- **绝不**向公网开放 `:8131` 本地代理端口，**绝不**向任意外部网站反射 CORS 或下发 `Access-Control-Allow-Private-Network: true`。
- **绝不**在无鉴权代理路径上调用 `_fetch_napcat_credential()` 或泄露 NapCat JWT / `webui.json` Token。

## 3. 接口与架构契约
- **控制面 `/_ncpanel/*`**：强制 `Host` 白名单 + loopback `Origin` 白名单（以及带密码学令牌凭证的条件 `Origin: null`，适配 AstrBot v4.30+ 沙箱侧栏 `iframe`）+ `X-NapCat-Ctrl-Token`：
  - `GET /_ncpanel/status`（仅返回 `has_token: bool`，不广播明文 Token）
  - `POST /_ncpanel/session_ticket`（签发 30s 单次消费票据 `nc_tkt_*`）
  - `GET /_ncpanel/enter?ticket=...[&embed=1]`（消费即焚票据，种 `HttpOnly; SameSite=Lax; Path=/` `_ncpanel_sid` Cookie；独立标签页 302 至 `/webui/`，沙箱侧栏 `embed=1` 302 至 `/_s/<sid>/webui/` 并附 `Cache-Control: no-store` 与 `Referrer-Policy: no-referrer`）
  - `POST /_ncpanel/reveal_token`（按需返回 Token 供复制按钮使用）
  - `POST /_ncpanel/start|restart|open_browser`
- **代理面 `/{tail:.*}`（HTTP / SSE / WebSocket）**：强制校验有效 `_ncpanel_sid`（独立浏览器 Cookie，或沙箱无 Cookie 场景下的 `/_s/<sid>/` 路径前缀 / `X-NapCat-Session` 请求头）+ `Host`/`Origin` 白名单；仅已鉴权会话在访问 `text/html` 时注入 NapCat JWT 与无 Cookie 会话转发 shim，且转发至上游前剥离 `_ncpanel` 内部凭证头。

## 4. 安全与边界条件
- 严格 `Host` 白名单（`127.0.0.1:{port}` / `localhost:{port}` / `[::1]:{port}`）防御 DNS Rebinding。
- 严格 loopback `Origin` 白名单覆盖中间件、SSE 与 WebSocket 握手；全局移除 `Access-Control-Allow-Private-Network: true`。对 `Origin: null` 绝不下发 `Access-Control-Allow-Credentials: true` 或通配 `*`，仅在预检声明自定义令牌头且实际请求携带有效 `X-NapCat-Ctrl-Token` / `X-NapCat-Session`（或 `/_s/<sid>/` 路径会话）时放行，外部恶意外源仍 100% 拒绝 `403`。
- 前端按当前 `window.location.hostname` 对齐代理 host（`localhost`→`localhost`、`127.0.0.1`→`127.0.0.1`），并在沙箱内使用 `embed=1` 无 Cookie 路径会话避免 `SameSite` / 无 Cookie Jar 拦截。
- `napcat_qr` 自动拉起采用 `asyncio.Lock` + 45s 单调时钟冷却 + 进程存活检测，杜绝 2.5s 轮询在冷启动期间重复多开；`_ws_connected` 在离线/登出/`run()` 退出/`terminate()` 复位 `False`，并在 `get_stats()` 实时核对 `aiocqhttp` `_wsr_api_clients`/`_wsr_event_clients`。

## 5. 补丁 vs 改机制 ADR & SLO / 量化验收指标
- **ADR（Gate 0B）**：
  - Wave 0 采用轻量票据-Cookie 会话机制根治跨域窃密并补偿零手输体验；Wave 3 对冷启动防多开与 `_ws_connected` 状态机坚持精准补丁（不引入外部守护进程框架），保持与既有 `AiocqhttpAdapter` 100% 兼容。
  - **v2.0.1–v2.0.2（AstrBot v4.30+ 沙箱侧栏全链路适配）**：AstrBot 宿主将侧栏插件视图置于 `sandbox="allow-scripts allow-forms allow-downloads"`（无 `allow-same-origin`），导致 `Origin: null`、嵌套 `<iframe>` 无 Cookie Jar、读取 `navigator.serviceWorker` 抛 `SecurityError`，且 NapCat WebUI JS 包硬编码 React Router `basename:"/webui/"` 在 `/_s/<sid>/webui/` 下拒配路由。坚持在既有 `:8131` 代理内最小机制升级——以「条件 `Origin: null`（强制密码学令牌头，禁 `ACAC`/`PNA`）+ `/_s/<sid>/` 无 Cookie 路径会话 + 沙箱 `serviceWorker` 降级桩 + 已鉴权会话动态重写 JS/CSS `basename` 与静态资源前缀及 3xx `Location`」替代任何宽松 CORS 妥协，经真实 Chrome Headless CDP 验证 `#root` 完整渲染且维持同等抗跨站/抗 DNS Rebinding 强度。
- 非白名单 `Origin` / DNS Rebinding `Host` 拦截率：**100%**（`403`）。
- 无令牌 `Origin: null` 拦截率：**100%**（预检 `403` / 请求 `401`）；未鉴权访问 `/webui/` / `/_s/<bad>/` / SSE / WS 拦截率：**100%**（`401`，0 次 JWT 注入）；票据重放拦截率：**100%**（`401`）。
- 侧栏沙箱 `iframe` 零手输 Token 免密进入成功率：**100%**；冷启动 45s 内重复拉起率：**0%**。

## 6. 测试隔离要求
- `NapCatPanelPlugin.__init__` 支持 `skip_local_auth_sync=True`，单测运行期间绝不覆写生产 `views/dashboard/local_auth.js`。
