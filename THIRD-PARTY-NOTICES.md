# 第三方组件与来源声明

本项目（chiesky-pool）的图形界面与抓取逻辑为本人编写。以下第三方组件均由**运行时按需下载或在
线拉取**，未随本仓库或 Release 附件打包分发。在此一并致谢原作者。

## 软件组件

| 组件 | 作者 / 仓库 | 在本项目中的用途 | 许可证 |
|---|---|---|---|
| subs-check | [beck-8/subs-check](https://github.com/beck-8/subs-check) | 节点测活 / 测速内核。用户点击「同步内核」时从官方 Release 下载到本地 `kernel/` 目录 | **GPL-3.0** |
| SubsCheck-Win-GUI | [cmliu/SubsCheck-Win-GUI](https://github.com/cmliu/SubsCheck-Win-GUI) | 界面对话结构、订阅源管理、GitHub 代理兜底、订阅输出格式等功能设计参考 | MIT |
| ACL4SSR | [ACL4SSR/ACL4SSR](https://github.com/ACL4SSR/ACL4SSR) | Clash 分流规则模板，运行时在线拉取后与节点池合并 | **CC-BY-SA-4.0** |
| override-hub | [mihomo-party-org/override-hub](https://github.com/mihomo-party-org/override-hub) | 上述 ACL4SSR 模板的镜像分发地址 | 仓库未声明许可证 |

## 关于 GPL-3.0

subs-check 采用 GPL-3.0。本项目：

- **不随仓库或 Release 附件分发其二进制**；
- 由用户自行点击「同步内核」，从 subs-check 官方仓库下载；
- 以独立进程方式调用，不与其代码链接或合并。

因此本项目代码不构成 subs-check 的衍生作品。**若你要二次分发时把 subs-check 二进制一并打进
发行包**，则需自行遵守 GPL-3.0：提供对应版本源码、附上 GPL-3.0 许可证全文、保留版权声明。

## 关于 CC-BY-SA-4.0

ACL4SSR 的分流规则采用 CC-BY-SA-4.0。本项目仅在运行时拉取模板用于生成订阅文件，不修改规则内容、
不将其作为本项目自有内容发布。**若你要把生成的规则文件单独再分发，请署名 ACL4SSR 并以相同协议共享。**

## 数据来源

`sources.txt` 中列出的订阅地址，全部指向 GitHub 上**第三方公开仓库**，版权归各仓库作者所有。
本项目仅做公开地址的抓取与格式转换，不存储、不托管也不主张这些节点的任何权利。
如某个仓库作者不希望被收录，提交 Issue 即可移除。

## 免责声明

本工具只做公开订阅地址的抓取与格式转换，**不提供、不托管任何节点服务**。
使用本工具产生的任何后果由使用者自行承担，请遵守所在地法律法规与相关平台条款。
