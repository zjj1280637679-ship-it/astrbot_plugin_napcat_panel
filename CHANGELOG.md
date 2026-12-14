# Changelog

## v2.0.0 (2026-12-14)
- **新增原生平台适配器 `NapCat QQ (扫码直连)` (`napcat_qr`)**：
  - 直接出现在 AstrBot「创建机器人」列表（自带猫窝图标与全量中英双语配置说明）；
  - 通过 AstrBot 原生 `PlatformPage` 二维码协议（`get_stats()["napcat_qr"]`）在机器人管理页直接展示并定时刷新手机 QQ 登录二维码；
  - 支持 `bot_qq` 优先免扫码快捷登录（失败自动回退二维码）；
  - QQ 登录成功后自动通过 `/api/OB11Config/SetConfig` 同步写入 OneBot v11 反向 WebSocket 与 Token，零手配即刻连通；
  - 继承官方 `AiocqhttpAdapter` 并保持 `metadata.name = "aiocqhttp"`，100% 原生兼容所有现有 QQ 插件。
- **文档升级**：重绘图文并茂的博客级 `README.md`，附系统架构示意图与真实界面截图。

## v1.0.0 (2026-12-14)
- 首个公开版本：侧栏原生内嵌官方 NapCat WebUI、Tauri `Origin: null` 沙箱环回代理、免手输 Token 自动登录、Windows 无黑框静默启停与一键重启。
