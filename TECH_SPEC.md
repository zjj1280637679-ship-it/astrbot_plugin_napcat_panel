# TECH_SPEC: `astrbot_plugin_napcat_panel`

## 1. 需求与定位（JTBD）
- 注册原生 `napcat_qr` 平台适配器，支持在 AstrBot 内扫码直连并自动配通 OneBot v11 反向 WS。
- 在 AstrBot 侧栏 iframe 中免密嵌入官方 NapCat WebUI，并提供静默启停控制与新窗口打开能力。

## 2. Non-Goals
- **绝不**向公网开放 `:8131` 本地代理端口，**绝不**向任意外部网站反射 CORS 或下发 `Access-Control-Allow-Private-Network: true`。
- **绝不**在无鉴权代理路径上调用 `_fetch_napcat_credential()` 或泄露 NapCat JWT / `webui.json` Token。

## 3. 接口与架构契约
- **控制面 `/_ncpanel/*`**：强制 `Host` 白名单 + loopback `Origin` 白名单 + `X-NapCat-Ctrl-Token`：
  - `GET /_ncpanel/status`（仅返回 `has_token: bool`，不广播明文 Token）
  - `POST /_ncpanel/session_ticket`（签发 30s 单次消费票据 `nc_tkt_*`）
  - `GET /_ncpanel/enter?ticket=...`（消费即焚票据，种 `HttpOnly; SameSite=Lax; Path=/` `_ncpanel_sid` Cookie 并 302 至 `/webui/`）
  - `POST /_ncpanel/reveal_token`（按需返回 Token 供复制按钮使用）
  - `POST /_ncpanel/start|restart|open_browser`
- **代理面 `/{tail:.*}`（HTTP / SSE / WebSocket）**：强制校验有效 `_ncpanel_sid` Cookie + `Host`/`Origin` 白名单；仅已鉴权会话在访问 `text/html` 时注入 NapCat JWT shim。

## 4. 安全与边界条件
- 严格 `Host` 白名单（`127.0.0.1:{port}` / `localhost:{port}` / `[::1]:{port}`）防御 DNS Rebinding。
- 严格 loopback `Origin` 白名单覆盖中间件、SSE 与 WebSocket 握手；全局移除 `Access-Control-Allow-Private-Network: true`。
- 前端按当前 `window.location.hostname` 对齐代理 host（`localhost`→`localhost`、`127.0.0.1`→`127.0.0.1`），规避跨站 `SameSite=Lax` Cookie 丢失。

## 5. SLO / 量化验收指标
- 非白名单 `Origin` / DNS Rebinding `Host` 拦截率：**100%**（`403`）。
- 未鉴权访问 `/webui/` / SSE / WS 拦截率：**100%**（`401`，0 次 JWT 注入）；票据重放拦截率：**100%**（`401`）。
- 侧栏 iframe 零手输 Token 免密进入成功率：**100%**。

## 6. 测试隔离要求
- `NapCatPanelPlugin.__init__` 支持 `skip_local_auth_sync=True`，单测运行期间绝不覆写生产 `views/dashboard/local_auth.js`。
