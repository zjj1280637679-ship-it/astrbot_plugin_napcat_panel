# 群历史扩展 0.1.3

猫窝在此目录公开自己的四个扩展模块和回归测试。安装程序在用户电脑上从已核验的 NapCat 4.18.42 原包准备兼容入口。实现见 [archive_entry.py](../archive_entry.py)。仓库不包含重编译的 NapCat、QQ 程序、登录信息或用户数据。

| 文件 | 用途 |
| --- | --- |
| [local.mjs](local.mjs) | 本机进程连接、请求校验和生命周期 |
| [index.mjs](index.mjs) | 群身份核对、日期、检索与原件定位 |
| [origin.mjs](origin.mjs) | QQ 原件和视频取件 |
| [cache-recovery.mjs](cache-recovery.mjs) | 核对当前账号下的本地视频缓存 |

[猫窝的 MIT 许可](../LICENSE)仅适用于本项目自有代码。NapCat 由 Mlikiowa 等开发，版权归原作者所有。请阅读 [NapCat 4.18.42 的许可原文](NapCat-LICENSE.txt) 和 [对应版本的源代码存档](https://github.com/XingYunStar/NapCatQQ/tree/v4.18.42)。上游限制商用和公开发布修改版。请按许可使用，不要把本机生成的兼容目录打包发布。

腾讯 QQ 另有[软件许可及服务协议](https://ti.qq.com/agreement/index.html)，涉及第三方接入和消息数据的使用。请在获授权的范围内使用，向参与者说明归档和转交外部模型的范围。文件校验用于核实所用版本，不能代替授权。
