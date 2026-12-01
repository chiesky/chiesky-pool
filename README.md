# chieskypool —— 网页数据采集与自动化处理工具

一个基于 Python 的多源网页数据采集、清洗、格式转换与自动化分发工具。
Windows 图形界面，**双击 exe 即用**，无需安装 Python。

**[⬇ 下载最新版本（Releases）](https://github.com/chiesky/chiesky-pool/releases/latest)**

## 功能

- **数据源可视化管理**：列表双击即可改地址，支持添加 / 编辑 / 删除 / 导入文件 / 保存清单
- **同步上游清单**：一键拉取 [wanvfx/ProxyNodeHub](https://github.com/wanvfx/ProxyNodeHub) 的仓库清单，验活后并入
- **检测源可用性**：并发探测每个源，状态列显示「OK ×项 / 失败原因」
- **删除失败源**：检测后可一键清理打不开、解析不出数据的死链（删除前弹窗确认）
- **一键去重**：去掉重复条目
- **TCP 连通性检测**：抓取后按 5 秒超时并发探测 `host:port`，连不上的条目直接剔除
- **实时计数器**：抓取中显示「测速 已测/总数 · 可用 N」
- **局域网 HTTP 分发服务**：base64 文本 + ACL4SSR 覆写的 YAML 订阅，同网设备可直接拉取
- **内核检测**：可选接入 [subs-check](https://github.com/beck-8/subs-check) 做真实连通性检测 + 测速

## 快速开始

1. 从 [Releases](https://github.com/chiesky/chiesky-pool/releases/latest) 下载 `chieskypool.exe`
2. 双击运行（单文件打包，首次启动解压 5~8 秒属正常）
3. 点「开始抓取」，等右侧绿色计数器跑完
4. 抓完自动生成输出文件并启动局域网服务，界面会显示访问链接

## 界面说明

| 区域 | 说明 |
|---|---|
| 数据源列表 | 每行一个地址，双击行内可直接编辑，改动自动存到 `sources.txt` |
| 同步上游源 | 从 ProxyNodeHub 拉最新仓库清单，验证可达后并入（只加不删） |
| 检测源可用性 / 删除失败源 / 去重 | 数据源清单体检与清理 |
| 抓取设置 | 并发（默认 20）、YAML 输出条目数、是否展开下游订阅、输出目录 |
| 测速地址 / 最低速度 | 给 subs-check 用的测速目标与速度下限（默认 512 KB/s） |
| 局域网分发 | 端口、启停服务、更新覆写模板，并显示访问链接 |

## 输出文件（默认 `output/`）

| 文件 | 用途 |
|---|---|
| `clash.yaml` | 可直接导入支持 YAML 配置的客户端 |
| `clash_override.yaml` | 数据池 + ACL4SSR 完整规则，局域网 YAML 订阅用这份 |
| `sub.txt` | 全量 base64 文本（上万条，移动端别直接订阅，会卡） |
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

### 手机连不上？先看「本地网络权限」

手机和电脑同一 WiFi、电脑上 `http://192.168.x.x:8899/ping` 本机可通，手机浏览器却报
`net::ERR_LOCAL_NETWORK_PERMISSION_MISSING`，或客户端一直超时，且电脑端日志里一条来自手机的
连接都没有 —— 这不是网络问题，是 **Android 16 的本地网络保护（Local Network Protection）**。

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
pip install -r requirements.txt   # 若没有该文件：pip install pyyaml requests truststore
python gui.py                     # 图形界面
python pool_grabber.py            # 命令行抓取
```

命令行参数：

| 参数 | 说明 |
|---|---|
| `--sources` | 源清单路径，默认 `sources.txt` |
| `--outdir` | 输出目录，默认 `output` |
| `--threads` | 下载并发，默认 16 |
| `--test` | TCP 延迟检测 |
| `--test-only` | 只保留测速通过的条目 |
| `--top` | `clash.yaml` 最多写入条目数，默认 200 |
| `--insecure` | 跳过 TLS 证书校验（本机证书异常时兜底） |

打包 exe：

```powershell
pyinstaller --noconfirm --clean --onefile --windowed --name "chieskypool" gui.py
```

## 实现要点

1. **格式自适应**：先试 Clash YAML（含 `proxy-providers` 嵌套），再试 base64 订阅，最后逐行扫描 URI；
   README 这类混排页面也能从中捞出链接。
2. **协议解析**：vmess / vless / trojan / ss / ssr / hysteria / hysteria2 / tuic / http / socks5，
   含 ws、grpc、http、reality 传输层与 TLS 参数。
3. **递归展开**：聚合器仓库只放下游地址时，识别 `raw.githubusercontent.com` / `github.com/xxx/raw/...` /
   `jsdelivr` 并统一转 raw 再抓一层（只展开一层，避免死循环）。
4. **去重**：按 `协议 + 服务器 + 端口 + 凭证` 指纹，同条目不同名字只留一个；重名自动加序号。
5. **连通性检测**：同一 `host:port` 只连一次，几万条里的重复地址不重复握手。
6. **证书**：本机装了 HTTPS 拦截型安全软件时，用 `truststore` 走 Windows 系统证书库，避免
   `unable to get local issuer certificate`。

## 已知限制

- 公开数据源可用率本来就低，抓 6 万条筛出几百条能用是正常现象。
- TCP 连通只证明端口开着，不代表协议可用；要确认可用性与速度请用「内核检测」。
- 输出不设上限，几万条测活可能跑几十分钟到一两小时，中途可点「停止」；
  嫌慢就把不常用的源删掉。
- 上游数据源寿命短，建议每隔几天「同步上游源」+「检测源可用性」+「删除失败源」跑一遍。
- 安卓 16 上的客户端需要手动授予「本地网络」权限才能连局域网分发，见上一节。
- 单文件打包（PyInstaller）容易被杀软误报，添加信任即可。

## 第三方组件

本项目使用/参考了若干开源项目，详见 **[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)**：

- [beck-8/subs-check](https://github.com/beck-8/subs-check)（GPL-3.0）—— 连通性检测与测速内核，运行时按需下载，不随包分发
- [cmliu/SubsCheck-Win-GUI](https://github.com/cmliu/SubsCheck-Win-GUI)（MIT）—— 界面与功能设计参考
- [ACL4SSR/ACL4SSR](https://github.com/ACL4SSR/ACL4SSR)（CC-BY-SA-4.0）—— YAML 分流规则模板
- [mihomo-party-org/override-hub](https://github.com/mihomo-party-org/override-hub) —— 覆写模板分发地址

## 免责声明

本工具只做公开数据源的抓取、格式转换与分发，**不提供、不托管任何在线服务**。
使用产生的任何后果由使用者自行承担，请遵守所在地法律法规与相关平台条款。

## License

[MIT](LICENSE)
