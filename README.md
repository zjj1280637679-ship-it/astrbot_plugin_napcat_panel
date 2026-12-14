<div align="center">

<img src="https://raw.githubusercontent.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/main/logo.png" width="116" height="116" alt="NapCat猫窝 Logo" />

# 🐱 NapCat猫窝 (`astrbot_plugin_napcat_panel`)

**把 NapCat 真正融进 AstrBot：机器人页面直接扫码登录 QQ + 自动配通 OneBot v11 + 侧栏内嵌完整 NapCat 控制台**

[![Version](https://img.shields.io/badge/version-v2.0.2-3b82f6?style=flat-square)](https://github.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/releases/tag/v2.0.2)
[![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.0.0-10b981?style=flat-square)](https://github.com/AstrBotDevs/AstrBot)
[![Platform](https://img.shields.io/badge/Platform-aiocqhttp%20%2F%20OneBot%20v11-8b5cf6?style=flat-square)](https://github.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel)
[![LLM Tools](https://img.shields.io/badge/LLM%20Tools-0%20占用-f59e0b?style=flat-square)](#核心架构与工作流)
[![License](https://img.shields.io/badge/License-MIT-64748b?style=flat-square)](LICENSE)

</div>

---

## 为什么要做「NapCat猫窝」？

过去用 **AstrBot + NapCat** 搭一个 QQ 机器人，通常要来回切 3 个窗口、手动对齐一堆配置：
1. 手动启动 NapCat，盯着控制台或翻 `webui.json` 复制 WebUI Token；
2. 单独开浏览器登 NapCat WebUI，扫码登 QQ；
3. 再手动新建 OneBot v11 反向 WebSocket 客户端，仔细核对 `ws://127.0.0.1:6199/ws`、消息格式 `array` 和鉴权 Token，错一个字就死活连不上；
4. 每次重启或掉线，又得重新打开 NapCat 窗口扫码。

**NapCat猫窝 v2.0** 把整条链路压缩进 AstrBot 自己的界面里——**既能在「机器人管理」里直接扫码一键接入，又能在左侧栏随时打开完整的 NapCat 官方控制台**，而且**零 LLM 工具占用**，完全不吃主模型的上下文 Token。

---

## 核心架构与工作流

<p align="center">
  <img src="https://raw.githubusercontent.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/main/docs/images/architecture.png" alt="NapCat猫窝 v2.0 架构与全自动接入闭环" width="100%" />
</p>

### 传统手动接入 vs NapCat猫窝 v2.0

| 环节 | 传统手动配置 | 🐱 NapCat猫窝 v2.0 |
|---|---|---|
| **登录 QQ** | 另开浏览器找端口、输 WebUI Token、再扫码 | **AstrBot「机器人」页面直接点「查看二维码」扫码**，过期自动刷新 |
| **重连秒登** | 掉线后手动重登 | 填了 `bot_qq` 自动检测快捷登录票据，**优先免扫码秒登** |
| **反向 WS 配置** | 两边手动填地址、端口、Token、`array` 格式 | QQ 登录后**自动调 `/api/OB11Config/SetConfig` 双向配通** |
| **日常看日志/调 NapCat** | 浏览器切来切去，桌面端 iframe 容易白屏 | 左侧栏 **「NapCat猫窝」直接免输 Token 打开完整官方 WebUI** |
| **进程启停** | 黑框批处理窗口常驻任务栏 | Windows **无黑框静默拉起 (`CREATE_NO_WINDOW`)** + 顶栏一键重启 |
| **现有 QQ 插件兼容性** | 原生 `aiocqhttp` | 底层直接继承 `AiocqhttpAdapter`（`name="aiocqhttp"`），**100% 无缝兼容** |

---

## 界面实拍与 30 秒上手指南

### 第一步：在 AstrBot「创建机器人」里直接选择 `napcat_qr`

安装并启用本插件后，打开 **机器人 → `+ 创建机器人`**，在「消息平台类别」下拉框中即可直接看到自带猫窝图标的 **`napcat_qr`** 适配器：

<p align="center">
  <img src="https://raw.githubusercontent.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/main/docs/images/create_bot_card.png" alt="AstrBot 创建机器人下拉列表中的 napcat_qr 适配器" width="100%" />
</p>

> 💡 **只需填最少 1 项**：保持 `napcat_webui_url` 为默认 `http://127.0.0.1:6099`，填入 `napcat_webui_token` **或** `napcat_shell_dir`（留空 Token 时插件会自动去 Shell 目录里探测 `webui.json`），启用并保存即可。

---

### 第二步：在机器人页面直接点击「查看二维码」，手机 QQ 一扫即连

保存并启用后，如果 NapCat 尚未登录 QQ，适配器会自动拉取实时登录二维码，AstrBot 原生界面右上角立刻亮出 **`查看二维码`** 按钮——点开直接拿手机 QQ 扫码：

<p align="center">
  <img src="https://raw.githubusercontent.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/main/docs/images/qr_scan_modal.png" alt="AstrBot 机器人页面原生弹窗扫码登录 NapCat QQ" width="100%" />
</p>

手机确认登录后，插件后台会自动完成剩下的所有收尾动作：
1. 自动清空二维码并更新状态为 `已登录 (QQ xxxxx)`；
2. 自动通过 NapCat `/api/OB11Config/GetConfig` + `SetConfig` 同步写入并启用指向本适配器的 **OneBot v11 反向 WebSocket**（自动设为 `array` 格式并同步 Token）；
3. 反向 WebSocket 秒连上线，所有依赖 `aiocqhttp` 的 QQ 群管、读空气、搜图、转发等插件即刻正常工作。

---

### 第三步：随时在左侧栏「NapCat猫窝」免密打开完整官方控制台

想看 NapCat 实时日志、手动改插件或查看好友/群列表？直接点左侧栏 **扩展功能 → `NapCat猫窝`** 即可：
- **彻底解决沙箱白屏**：内置 `127.0.0.1:8131` 环回反向代理，自动注入轻量内存 `localStorage` / `sessionStorage` / `cookie` / `history` 垫片，通过同 Site 单次票据换取 `HttpOnly; SameSite=Lax` 会话 Cookie 稳定兼容 AstrBot 桌面端与浏览器 iframe 沙箱，并完整转发 WebSocket 与 SSE 日志流；
- **免手输 Token 自动登录**：代理层自动换取 `Credential` JWT 并预置进会话，点开即直达后台；
- **无黑框静默启停**：顶栏实时显示 NapCat 在线状态，支持一键启动、无黑框重启与浏览器外开。

---

## 配置项速查

### 1. 平台适配器配置（机器人 → `napcat_qr`）

| 字段 | 说明 | 默认值 |
|---|---|---|
| `napcat_webui_url` | 本机 NapCat WebUI 地址 | `http://127.0.0.1:6099` |
| `napcat_webui_token` | NapCat WebUI Token（填了 `napcat_shell_dir` 时可留空自动读取） | `""` |
| `napcat_shell_dir` | NapCat Shell 根目录（含 `NapCatWinBootMain.exe` 与 `QQ.exe`，可选） | `""` |
| `bot_qq` | 快捷登录 QQ 号（留空直接走二维码；填入后优先尝试免扫码快捷登录） | `""` |
| `auto_start_napcat` | 检测到 NapCat 离线时自动无黑框静默拉起（需填 `napcat_shell_dir`） | `false` |
| `try_quick_login` | 填了 `bot_qq` 时优先尝试免扫码秒登，无票据自动回退二维码 | `true` |
| `auto_sync_ob11` | QQ 登录成功后自动把反向 WS 地址与 Token 同步写进 NapCat | `true` |
| `ws_reverse_host` | OneBot v11 反向 WebSocket 监听地址（Docker/远程 NapCat 可改 `0.0.0.0`） | `127.0.0.1` |
| `ws_reverse_port` | OneBot v11 反向 WebSocket 监听端口（多 QQ 并存时错开即可） | `6199` |
| `ws_reverse_token` | 反向 WebSocket 鉴权 Token（开启自动配通时两端同步一致） | `""` |

### 2. 侧栏控制台配置（插件 → `NapCat猫窝`）

| 字段 | 说明 | 默认值 |
|---|---|---|
| `auto_start_napcat` | 随 AstrBot 启动自动静默拉起 NapCat | `false` |
| `bot_qq` | 快速登录机器人 QQ 号（`-q` 参数，可选） | `""` |
| `webui_url` | 本机 NapCat WebUI 地址 | `http://127.0.0.1:6099` |
| `napcat_shell_dir` | NapCat Shell 根目录 | `""` |
| `webui_config_path` | `webui.json` 路径（留空且填了 Shell 目录时自动探测） | `""` |
| `control_port` | 仅监听 `127.0.0.1` 的本机沙箱代理端口 | `8131` |

---

## 安全设计与开源边界

- **严格环回与白名单隔离**：内嵌沙箱代理与进程控制服务仅绑定 `127.0.0.1`，强制 `Host` 白名单防 DNS Rebinding、强制 loopback/Tauri `Origin` 白名单覆盖 HTTP/SSE/WS 并禁用 `Origin: null` 与 `Access-Control-Allow-Private-Network: true`；
- **单次票据免密会话 + 最小暴露**：每次启动随机生成 `X-NapCat-Ctrl-Token`（恒定时间 `hmac.compare_digest` 比对），前端自动换取 30s 单次票据种 `HttpOnly; SameSite=Lax` Cookie 免密进入代理面（未鉴权访问 `/{tail:.*}` 一律 `401` 且零 JWT 注入）；Token 复制按需走 `POST /_ncpanel/reveal_token`；
- **冷启动防多开保护**：`napcat_qr` 自动拉起内置 `asyncio.Lock` + 45s 冷却 + 进程存活检测，避免 NapCat 冷启动期间重复多开；
- **零隐私硬编码**：所有默认配置均留空或使用环回占位值，运行时临时凭据文件（`views/dashboard/local_auth.js`）均已纳入 `.gitignore`。

## 安装方式

- **方式一（推荐）**：在 AstrBot 插件市场直接搜索 **`NapCat猫窝`** 一键安装；
- **方式二**：在 AstrBot 插件管理 → 手动安装中输入 GitHub 仓库地址：
  ```text
  https://github.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel
  ```

## 开源许可

[MIT License](LICENSE)
