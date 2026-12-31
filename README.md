# NapCat 猫窝

在运行 AstrBot 的 Windows x64 电脑上，打开 **扩展功能 → NapCat 猫窝**。新电脑无需预装 QQ、NapCat 或 7-Zip。猫窝不会查找旧程序、询问安装路径或读取历史下载目录。

![使用社区存档的全新安装示例](docs/images/sidebar.png)

## 开始使用

1. **下载并安装**。核对面板列出的 NapCat 和 QQ 各自的来源并确认。猫窝下载两个 ZIP 和一个腾讯 QQ 安装程序，逐个校验后创建独立运行目录。安装结束不会自动登录。
2. **启动并扫码**。打开内嵌控制台，选择「扫码登录」，用手机 QQ 确认。
3. **连接 OneBot**。如需接入 AstrBot，请启用一个本机 OneBot v11 机器人。确认连接后猫窝才向 NapCat 写入连接信息。只有实际收到双向连接才显示已连接。

不需要填写插件配置，不会创建第二个扫码机器人。仅使用控制台时可以不连接 OneBot。插件依赖 AstrBot 自带的 aiohttp 和 psutil，当前验证环境为 AstrBot 4.30.5、Python 3.12。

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
