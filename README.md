# chieskypool

一个基于 Python 的公开网页数据采集、清洗、格式转换与本地分发工具，提供 Windows 图形界面与命令行两种用法。

**[⬇ 下载最新版本（Releases）](https://github.com/chiesky/chiesky-pool/releases/latest)**

## 目录

- [功能](#功能)
- [快速开始](#快速开始)
- [界面说明](#界面说明)
- [输出文件](#输出文件默认-output)
- [局域网分发服务](#局域网分发服务)
  - [Android 本地网络权限](#android-本地网络权限)
- [从源码运行](#从源码运行)
- [实现要点](#实现要点)
- [已知限制](#已知限制)
- [合规使用](#合规使用)
- [第三方组件](#第三方组件)
- [免责声明](#免责声明)
- [License](#license)

## 功能

| 模块 | 作用 | 备注 |
|---|---|---|
| 数据源管理 | 列表双击即可改地址，支持添加 / 编辑 / 删除 / 导入文件 / 保存清单 | 改动自动存到 `sources.txt` |
| 同步上游清单 | 一键拉取 [wanvfx/ProxyNodeHub](https://github.com/wanvfx/ProxyNodeHub) 的仓库清单，验活后并入 | 只加不删 |
| 检测源可用性 | 并发探测每个源，状态列显示 OK / 失败原因 | 识别打不开、解析不出数据的死链 |
| 删除失败源 | 检测后可一键清理不可用的源 | 删除前弹窗确认 |
| 去重 | 去掉重复条目 | 按协议、服务器、端口、凭证指纹去重 |
| TCP 连通性检测 | 抓取后按 5 秒超时并发探测 `host:port` | 连不上的条目直接剔除 |
| 实时进度显示 | 抓取中显示已测 / 总数 / 可用数 | 便于观察当前状态 |
| 局域网 HTTP 分发 | 本地启动 HTTP 服务，对外暴露 base64 文本与 YAML 配置 | 默认监听 `0.0.0.0:8899`，端口被占自动顺延 |
| 内核检测（可选） | 接入 [subs-check](https://github.com/beck-8/subs-check) 做真实连通性检测与测速 | 用户点击后从官方 Release 下载，不随包分发 |

## 快速开始

1. 从 [Releases](https://github.com/chiesky/chiesky-pool/releases/latest) 下载 `chieskypool.exe`
2. 双击运行（单文件打包，首次启动解压 5~8 秒属正常）
3. 点「开始抓取」，等待进度完成
4. 抓完自动生成输出文件并启动局域网分发，界面会显示访问链接

## 界面说明

| 区域 | 说明 |
|---|---|
| 数据源列表 | 每行一个地址，双击行内可直接编辑，改动自动存到 `sources.txt` |
| 同步上游源 | 从 ProxyNodeHub 拉最新仓库清单，验证可达后并入 |
| 检测源可用性 / 删除失败源 / 去重 | 数据源清单体检与清理 |
| 抓取设置 | 并发数（默认 20）、YAML 输出条目数、是否展开下游清单、输出目录 |
| 测速地址 / 最低速度 | 给 subs-check 用的测速目标与速度下限（默认 512 KB/s） |
| 局域网分发 | 端口、启停服务、更新覆写模板，并显示访问链接 |

## 输出文件（默认 `output/`）

| 文件 | 用途 |
|---|---|
| `clash.yaml` | 可直接导入支持 YAML 配置的客户端 |
| `clash_override.yaml` | 数据池 + ACL4SSR 完整规则，局域网 YAML 订阅用这份 |
| `sub.txt` | 全量 base64 文本 |
| `sub_top.txt` | 限量 base64 文本（默认 200 条），局域网文本订阅用这份 |
| `sub_plain.txt` | 限量明文列表（每行一条），`/sub.plain` 接口用 |
| `nodes.json` | 全量结构化数据（含来源地址、TCP 延迟） |
| `report.txt` | 每个源的抓取明细与失败原因 |

## 局域网分发服务

服务默认监听 `0.0.0.0:8899`，端口被占会自动顺延并提示实际端口。可用地址：

- `http://电脑IP:8899/sub` —— base64 文本
- `http://电脑IP:8899/sub.plain` —— 明文列表，兜底用
- `http://电脑IP:8899/clash` —— YAML 配置（含 ACL4SSR 分流规则）
- `http://电脑IP:8899/plain` 与 `/sub.txt`、`/sub.yaml` 后缀均可
- `http://电脑IP:8899/` —— 浏览器可打开的导航页
- `http://电脑IP:8899/ping` —— 返回 `pong`，用于快速验证连通性

文本输出按标准解析器清单只保留常见 URI 格式，
base64 单行无空白（`Base64.NO_WRAP` 兼容），响应带 `Connection: close` 避免客户端读到流结束前超时。

### Android 本地网络权限

手机和电脑同一 WiFi、电脑上 `http://192.168.x.x:8899/ping` 本机可通，手机浏览器却报
`net::ERR_LOCAL_NETWORK_PERMISSION_MISSING`，或客户端一直超时，且电脑端日志里没有来自手机的
连接 —— 这不是网络问题，是 **Android 16 的本地网络保护（Local Network Protection）**。

从 Android 16 起，targetSdk 高的应用必须单独授权才能访问 `192.168.x.x` 这类局域网地址。

处理：

1. 手机 设置 → 应用 → 对应客户端 → 权限 → 「附近的设备 / 本地网络」改为允许
2. 浏览器也要开同样的权限，否则用浏览器验证 `/ping` 会一直报同一个错
3. 改完回客户端重新更新；系统里找不到该开关时，用旧版本客户端更新后「分享/导出」配置导回，
   或把 `output/sub_plain.txt` 内容复制到剪贴板用「从剪贴板导入配置」

排查顺序建议：先在本机开 `http://电脑IP:8899/sub`（200 即服务端正常），再用手机浏览器开
`http://电脑IP:8899/ping`（出 `pong` 即链路正常），最后回到客户端看解析。

## 从源码运行

```powershell
pip install pyyaml requests truststore
python gui.py
python pool_grabber.py
```

命令行参数：

| 参数 | 说明 |
|---|---|
| `--sources` | 源清单路径，默认 `sources.txt` |
| `--outdir` | 输出目录，默认 `output` |
| `--threads` | 下载并发，默认 16 |
| `--test` | TCP 连通性检测 |
| `--test-only` | 只保留连通性检测通过的条目 |
| `--top` | `clash.yaml` 最多写入条目数，默认 200 |
| `--insecure` | 跳过 TLS 证书校验（本机证书异常时兜底） |

打包 exe：

```powershell
pyinstaller --noconfirm --clean --onefile --windowed --name "chieskypool" gui.py
```

## 实现要点

1. **格式自适应**：先试 Clash YAML（含 `proxy-providers` 嵌套），再试 base64 清单，最后逐行扫描 URI；
   README 这类混排页面也能从中捞出链接。
2. **协议解析**：支持 vmess / vless / trojan / ss / ssr / hysteria / hysteria2 / tuic / http / socks5，
   含 ws、grpc、http、reality 传输层与 TLS 参数。
3. **递归展开**：聚合器仓库只放下游地址时，识别 `raw.githubusercontent.com` / `github.com/xxx/raw/...` /
   `jsdelivr` 并统一转 raw 再抓一层（只展开一层，避免死循环）。
4. **去重**：按 `协议 + 服务器 + 端口 + 凭证` 指纹，同条目不同名字只留一个；重名自动加序号。
5. **连通性检测**：同一 `host:port` 只连一次，重复地址不重复握手。
6. **证书处理**：本机装了 HTTPS 拦截型安全软件时，用 `truststore` 走 Windows 系统证书库，避免
   `unable to get local issuer certificate`。

## 已知限制

- 公开数据源可用率受上游质量影响。
- TCP 连通只证明端口开着，不代表协议可用；要确认可用性与速度请用「内核检测」。
- 输出不设上限，大规模数据的连通性检测耗时较长，中途可点「停止」；嫌慢可删减不常用的源。
- 上游数据源可能失效，建议定期运行「同步上游源」+「检测源可用性」+「删除失败源」。
- Android 16 上的客户端需要手动授予「本地网络」权限才能连局域网分发，见上一节。
- 单文件打包（PyInstaller）容易被杀软误报，添加信任即可。

## 合规使用

- 本工具仅用于抓取**公开可访问**的数据源，不得用于爬取需登录、付费或受限的内容。
- 请遵守目标站点的 robots 协议与服务条款，不得高频请求或并发过高导致对方服务异常。
- 不得将本工具用于任何违反当地法律、法规或平台规则的用途。
- 本工具**不提供、不托管任何在线服务**，所有数据仅在本地处理与分发。
- 使用本工具产生的任何后果由使用者自行承担。

## 第三方组件

本项目使用/参考了以下开源项目，详见 **[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)**：

| 项目 | 许可证 | 说明 |
|---|---|---|
| [beck-8/subs-check](https://github.com/beck-8/subs-check) | GPL-3.0 | 连通性检测与测速内核，运行时按需下载，不随包分发 |
| [cmliu/SubsCheck-Win-GUI](https://github.com/cmliu/SubsCheck-Win-GUI) | MIT | 界面与功能设计参考 |
| [ACL4SSR/ACL4SSR](https://github.com/ACL4SSR/ACL4SSR) | CC-BY-SA-4.0 | YAML 分流规则模板 |
| [mihomo-party-org/override-hub](https://github.com/mihomo-party-org/override-hub) | 未声明 | 覆写模板分发地址 |

本项目 License：MIT

## 免责声明

本工具只做公开数据源的抓取、格式转换与本地分发，**不提供、不托管任何在线服务**。
使用产生的任何后果由使用者自行承担，请遵守所在地法律法规与相关平台条款。

## License

[MIT](LICENSE)
