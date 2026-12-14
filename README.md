# 🐱 NapCat猫窝 (`astrbot_plugin_napcat_panel`)

在 AstrBot WebUI 侧栏直接内嵌官方 **NapCat WebUI** 独立看板，支持自动携带本机 Token 免手输进入、实时在线探活、以及随 AstrBot 静默启动/一键重启 NapCat（**零 LLM 工具占用**，完全不消耗模型上下文）。

## 核心特性

- **原生侧栏内嵌看板**：通过 AstrBot v4 `plugin_page` 在左侧栏直接打开完整 NapCat WebUI，无需来回切换浏览器窗口。
- **沙箱 iframe 完美兼容**：内置本机环回反向代理与轻量内存存储垫片（`localStorage` / `sessionStorage` / `document.cookie` / `history` 兜底），彻底解决 AstrBot 桌面端 Launcher (`Origin: null`) 沙箱下 NapCat WebUI 白屏、跳回登录页或 WebSocket/SSE 断连问题。
- **免手输 Token 自动登录**：自动读取本机 `webui.json`（或根据 `napcat_shell_dir` 自动探测），在环回代理层换取实时 `Credential` 预置进会话。
- **Windows 无黑框静默启停**：支持随 AstrBot 启动自动探活并静默拉起 NapCat Shell（`CREATE_NO_WINDOW`），顶栏提供一键重启与浏览器直达按钮。
- **安全环回隔离**：控制接口与代理严格绑定 `127.0.0.1`，控制路由使用每次启动随机生成的 `X-NapCat-Ctrl-Token` 鉴权。

## 安装方式

1. 在 AstrBot 插件市场搜索 **`NapCat猫窝`** 一键安装，或在插件管理中填入仓库地址：
   `https://github.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel`
2. 在插件配置中按需填写 `webui_url`（默认 `http://127.0.0.1:6099`）；如需免手输 Token 自动进入及静默启停，填写你的 `napcat_shell_dir` 与 `bot_qq` 即可。
3. 点击 AstrBot 左侧栏 **`NapCat猫窝`** 即可直接使用。

## 主要配置项

| 配置键 | 说明 | 默认值 |
|---|---|---|
| `auto_start_napcat` | 随 AstrBot 自动静默拉起 NapCat（需填 `napcat_shell_dir`） | `false` |
| `bot_qq` | 快速登录机器人 QQ 号（`-q` 参数，可选） | `""` |
| `webui_url` | 本机 NapCat WebUI 地址 | `http://127.0.0.1:6099` |
| `napcat_shell_dir` | NapCat Shell 根目录（含 `NapCatWinBootMain.exe` 与 `QQ.exe`） | `""` |
| `webui_config_path` | `webui.json` 路径（留空自动在 Shell 目录内探测） | `""` |
| `control_port` | 本机环回沙箱代理端口 | `8131` |

## 许可证

MIT License
