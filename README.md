<p align="center"><img src="docs/art/home-v2.webp" alt="夕阳照进阁楼。小橘一爪按亮绿按钮，电脑里的小猫也醒了。"></p>

<h1 align="center">NapCat 猫窝</h1>

<p align="center">
  <a href="https://cloud.astrbot.app/plugin/zjj1280637679-ship-it/astrbot_plugin_napcat_panel"><img src="docs/badges/market.svg" alt="在 AstrBot 插件市场查看猫窝"></a>
  <img src="docs/badges/windows.svg" alt="Windows x64">
  <img src="docs/badges/onebot.svg" alt="OneBot v11">
</p>

<p align="center"><strong>给你的 QQ 机器人安个家。</strong></p>

<p align="center">扫码登录 QQ，<strong>一键连接机器人</strong>。<br>群里的视频，记得一句评论也能找找看。</p>

<p align="center"><a href="#从插件市场安装">市场安装</a> · <a href="#第一次连接">一键连接</a> · <a href="#消息与附件">群聊档案</a> · <a href="#常见问题">常见问题</a></p>

## 从插件市场安装

打开 AstrBot 管理面板的 **插件 → 插件市场**，搜索 **猫窝**。找到 [NapCat 猫窝](https://cloud.astrbot.app/plugin/zjj1280637679-ship-it/astrbot_plugin_napcat_panel)，点 **安装**。

装好后，左侧会出现 **扩展功能 → NapCat 猫窝**。从这里就能下载 NapCat 和配套 QQ，电脑上不用提前装这两个程序。

| 项目 | 猫窝 3.5.0 使用条件 |
| --- | --- |
| 环境 | Windows x64，AstrBot 4.30.5 至 4.x |
| 连接 | 本机 OneBot v11，地址、端口和令牌由猫窝填写 |
| 历史 | 想按日期查 QQ 群历史，请选 NapCat 4.18.42。扩展随猫窝一起安装 |

## 第一次连接

1. **准备机器人。** 在 AstrBot 的「机器人」里创建并启用一个本机 **OneBot v11**。已经启用了一个，就直接用它。
2. **装好 NapCat 和 QQ。** 打开猫窝，选好「版本与来源」，点「下载并安装」。[对照安装页选来源](docs/help.md#版本与来源)
3. **确认收件设置。** 打开「消息与附件」，选好要缓存的文件类型。只想连 QQ 可以展开「分群设置与默认权限」，取消「默认归档群消息」，点「保存默认权限」。设置好后点「返回首页」。[找不到「消息与附件」？](docs/help.md#找到猫窝)
4. **扫码连接。** 点「启动并扫码」，用手机 QQ 确认登录。核对控制台上方的端口，点粉色的 **一键连接机器人**。

> **群消息会保存在哪里？** 猫窝 3.5.0 默认在本机按群归档消息，缓存图片、视频、语音和普通文件。私聊归档和子代理取件默认关闭。使用前请向群成员说明用途。

<p align="center"><img src="docs/images/connect.png" alt="QQ 登录后，在控制台上方找到粉色的「一键连接机器人」按钮。"></p>

**怎样算连好了？** 看到绿色的「机器人已连接」和「双向通信正常」，就接通了。下次打开侧栏，猫窝会直接显示正在运行的 NapCat 控制台。

<p align="center"><img src="docs/images/connected.png" alt="绿色状态条显示「机器人已连接」和「双向通信正常」。"></p>

图里的 6199 是演示端口，以你电脑上显示的为准。[没看到绿色横幅？](docs/help.md#一键连接)

## 消息与附件

**只记得一句「它真敢跳啊」，能找出群里的视频吗？**

<p align="center"><img src="docs/art/archive.webp" alt="看板娘翻出小橘跳水的画面。小橘从档案抽屉里探出头，伸爪指着照片里的自己。"></p>

试试在开了归档的测试群发一段视频，再单独发一句「它真敢跳啊」。确认主模型可以使用档案工具，然后拿这句话考考它。

> 帮我找找本群那句「它真敢跳啊」。往前翻几条，看看是谁发的视频。先报时间和发件人，不用把视频发回来。

小窍门在「往前翻几条」。评论和视频是两条消息，先用文字定位，再看附近的附件，就有机会找到小橘。核对一下时间和发件人，找对了可以接着说「给它标上小橘跳水，把原件收藏起来」。

| 用途 | 可以这样试 |
| --- | --- |
| 查状态 | 发 `/档案库 状态`，看看本群有没有开启归档。[查看群内指令](docs/attachments.md#群内指令) |
| 看引用 | 引用一条带多张图的消息，问「第二张里，小橘踩到了什么？」支持看图的主模型可以单独取这一张。 |
| 看页数 | “本群上周有多少条带图消息？按时间从早到晚，每页 10 条，给我看第 2 页的时间和发件人。”可以直接跳到本地档案里的那一页。[查看例子](docs/attachments.md#先看有多少条再挑一页) |
| 翻记录 | 想找小橘第一次出场的照片？可指定起止日期、发言人和类型，从最早或最近开始[查本群 QQ 历史](docs/attachments.md#查找旧消息)。QQ 可能只保留消息记录，原件已过期。 |
| 对日期 | 「我手机上还能往前翻，你是什么时候进群的？」猫窝可以[查机器人自己的入群时间](docs/attachments.md#为什么手机能翻得更早)，再对照这次实际查到的记录。 |
| 看视频 | 想知道小橘是自己跳的，还是脚底一滑？管理员可以[给本群开启子代理取件](docs/attachments.md#让子代理看视频)。主模型可选择能看视频的子代理，所选模型服务商可能收到完整原件。 |
| 省空间 | 打开「消息与附件」，[只缓存图片或调整容量](docs/attachments.md#缓存与恢复)。 |

## 常见问题

<p align="center"><img src="docs/art/repair.webp" alt="看板娘趴到桌下，发现小橘把网线当成了猫窝。网线插头还在地毯上。"></p>

- [装好了猫窝，去哪里打开？](docs/help.md#找到猫窝)
- [下载不动，想换个来源或用手里的安装包](docs/help.md#版本与来源)
- [QQ 已经登录，机器人还没连上](docs/help.md#一键连接)
- [找到了消息，视频却取不回来](docs/help.md#群历史连上了吗)
- [想卸载猫窝，先看看哪些数据会留下](docs/help.md#卸载猫窝)

也欢迎[来仓库说说你卡在哪一步](https://github.com/zjj1280637679-ship-it/astrbot_plugin_napcat_panel/issues)。带上版本号和按钮旁的提示就很有用。贴图前记得遮住二维码、账号、令牌和聊天内容。

---

[版本说明](CHANGELOG.md) · [技术说明与测试](TECH_SPEC.md) · [群历史扩展源码](history/index.mjs) · [第三方许可](history/NOTICE.md) · [MIT 许可](LICENSE)

猫窝的自有代码采用 MIT 许可。NapCat 和 QQ 适用各自条款。猫窝在本机用校验过的 NapCat 原包接入群历史扩展，仓库不附带 QQ 或修改版 NapCat。
