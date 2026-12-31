# NapCat 猫窝 · 一键连接机器人

**登录 QQ，点一下「一键连接机器人」，就能把 NapCat 接到已有的 AstrBot 机器人。** 猫窝会自动填好反向 WebSocket 地址、端口、路径和令牌。整个过程都在 AstrBot 侧栏完成，无需切换窗口或手抄配置。

![QQ 登录后，点击 NapCat 控制台上方的粉色「一键连接机器人」按钮](docs/images/connect.png)

**什么时候算连上了？** 看到下方绿色的「机器人已连接」，说明猫窝已检测到当前 QQ 的双向连接。此时 AstrBot 可以接收和处理这个 QQ 的消息。

![连接成功后出现绿色的机器人已连接状态条](docs/images/connected.png)

*上图是猫窝 2.2.2 的界面示例。6199 是示例端口，猫窝会读取你的实际监听端口。*

## 第一次连接

1. **准备机器人。** 在 AstrBot 的「机器人」里启用一个本机 OneBot v11 机器人。已有一个在运行就可以跳过，不用再建第二个。
2. **安装并登录。** 打开「扩展功能 → NapCat 猫窝」，点「下载并安装」，完成后点「启动并扫码」，用手机 QQ 确认。已在猫窝中运行 NapCat 的用户可以直接打开控制台。
3. **一键连接机器人。** 核对控制台上方显示的本机端口，按下粉色大按钮即可。猫窝会配置 NapCat、启用对应的反向连接并等待握手。其他连接保持原样。

下次再打开猫窝，只要这份 NapCat 还在运行，就会直接进入控制台。要查看安装来源或检查更新，点右上角的「猫窝首页」。只使用控制台时，可以跳过第 3 步。打开页面、扫码和刷新都不会替你写入连接配置。

## 按钮还没亮？

| 你看到的状态 | 下一步 |
| --- | --- |
| 等待登录或已扫码 | 在下方 NapCat 内完成 QQ 登录，等手机确认和初始化结束。 |
| QQ 暂时离线 | 先等 QQ 恢复。若持续离线，请在控制台检查登录状态。猫窝会自动复查原连接，无需重新填写配置。 |
| 没有可用机器人 | 回到「机器人」，检查是否有本机 OneBot v11 正在运行。 |
| 检测到多个机器人 | 猫窝无法判断要接入哪一个。请核对目标，避免误连。 |
| 等待连接完成 | 已提交设置，等绿色状态条出现。若迟迟未连通，检查本机监听和 NapCat 的网络状态。 |
| 机器人已连接 | 已经连通，无需再次点击。 |

## 在侧栏安装 NapCat 和 QQ

适用于 Windows x64、AstrBot 4.30.5 及以上版本。猫窝在运行 AstrBot 的电脑上使用，支持全新安装，不搜索旧的 QQ 目录。无需预装 QQ、NapCat 或 7-Zip，无需填写插件配置。验证环境为 AstrBot 4.30.5、Python 3.12，使用其已有的 aiohttp 和 psutil。

![猫窝安装页，可选择在线下载、备用源或离线安装](docs/images/sidebar.png)

## 版本与来源

- 首先查询 [NapCat 官方发行](https://github.com/NapNeko/NapCatQQ/releases)。若没有带完整校验信息的发行版，可选择 [XingYunStar 的 v4.18.42 社区存档](https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42)。
- Windows x64 QQ 固定为 9.9.33.52230，优先查询[微软 WinGet 清单](https://github.com/microsoft/winget-pkgs/blob/master/manifests/t/Tencent/QQ/NT/9.9.33.52230/Tencent.QQ.NT.installer.yaml)中的腾讯源。若原链接不可用，确认框将明确标明 [Rodert 社区存档](https://github.com/Rodert/qq-versions/releases/tag/qq-packages-20260813-1d08f1d4)。选择后不自动换源。
- **猫窝备用源**适合常用下载站不可达时使用。点选该行，再点「选择 QQ 安装包」，手选配套的 QQ 原版 EXE 并确认。猫窝只从[独立归档](https://github.com/zjj1280637679-ship-it/napcatqq-archive/releases/tag/v4.18.42)下载两个 NapCat ZIP，合计约 35.2 MiB。EXE 仅提交到本机。
- **离线安装**只接受用户当次选定的 v4.18.42 原始 NapCat.Shell.zip、NapCat.Shell.Windows.OneKey.zip 和对应的 QQ 安装程序。三个文件要一起提交，校验规则与在线安装一致。不会复用旧环境。

## 给断网重装留一份准备

请保管自己有权使用的原始安装文件。以下三个文件适用于这一组固定版本，已安装目录中的 QQ.exe 不能替代原版安装程序。

| 文件 | 大小（字节） | 用途 |
| --- | ---: | --- |
| NapCat.Shell.zip | 35,967,555 | NapCat v4.18.42 程序 |
| NapCat.Shell.Windows.OneKey.zip | 994,134 | Windows 启动和解包工具 |
| QQ_9.9.33_260813_x64_01.exe | 314,581,680 | QQ x64 9.9.33.52230 安装包，可改名为 QQ.exe |

归档提供 [SHA-256 和版本记录](https://github.com/zjj1280637679-ship-it/napcatqq-archive/blob/v4.18.42/versions.json)。QQ 原包须自行准备。离线安装不依赖下载站。扫码登录和收发消息仍需要 QQ 服务可用。

## 重建

退出 NapCat 后，在「版本与来源」选择要重装的版本，按主按钮提示操作。同一版本也会全新安装。失败时原先登记的副本不变，成功后切换到全新目录，旧目录不会被新进程自动选取。重装可能需要重新扫码和连接。QQ 的系统用户资料独立于安装目录，插件不会主动清除个人文件。

其他程序占用 6099 时会提示冲突。请先退出对应程序，再点「重新检查」。猫窝不会通过搜目录、试口令或结束陌生进程来处理冲突。

[技术说明](TECH_SPEC.md) · [更新记录](CHANGELOG.md)
