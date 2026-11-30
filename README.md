# GitHub 开源节点池抓取工具

抓取 GitHub 上一批公开的节点池仓库（Clash 订阅 / base64 订阅 / 明文链接列表），
自动识别格式、解析节点、去重，输出可直接导入客户端的文件。

## 文件

| 文件 | 作用 |
|---|---|
| `sources.txt` | 抓取源清单（一行一个 URL） |
| `sources_fixed.txt` | 体检后的清单：可用源 + 已修正路径的源（推荐用这个跑） |
| `pool_grabber.py` | 主程序：抓取 → 解析 → 去重 → 输出 |
| `fix_sources.py` | 死链体检：404 的源用 GitHub API 找新路径 |
| `output/clash.yaml` | 可直接导入 Clash Verge / Mihomo / FlClash |
| `output/sub.txt` | base64 通用订阅，导入 v2rayN / Shadowrocket / NekoBox |
| `output/nodes.json` | 全量结构化节点（含来源、延迟） |
| `output/report.txt` | 每个源的抓取明细、失败原因 |

## 用法

```bash
# 常规抓取
python pool_grabber.py

# 用修正后的源清单
python pool_grabber.py --sources sources_fixed.txt

# 加 TCP 连通性测速，只保留能连上的节点
python pool_grabber.py --test --test-only

# 写入 clash.yaml 的节点数量（默认 200，太多客户端会卡）
python pool_grabber.py --top 500
```

双击 `run.bat` 也能跑。首次运行会自动装 `pyyaml / requests / truststore`。

## 参数

| 参数 | 说明 |
|---|---|
| `--sources` | 源清单路径，默认 `sources.txt` |
| `--outdir` | 输出目录，默认 `output` |
| `--threads` | 下载并发，默认 16 |
| `--test` | TCP 延迟检测，结果按延迟排序 |
| `--test-only` | 只保留测速通过的节点 |
| `--top` | `clash.yaml` 最多写入节点数，默认 200 |
| `--insecure` | 跳过 TLS 证书校验（本机证书异常时兜底） |

## 实现要点

1. **格式自适应**：先试 Clash YAML（含 `proxy-providers` 嵌套），失败则试 base64 订阅，
   再退化成逐行扫描节点 URI。README 这种混排网页也能从中捞链接。
2. **协议解析**：vmess / vless / trojan / ss / ssr / hysteria / hysteria2 / tuic /
   http / socks5，含 ws、grpc、http、reality 传输层与 TLS 参数。
3. **递归展开**：聚合器仓库里常常只放下游订阅地址（如 `gfpcom`），程序会识别
   `raw.githubusercontent.com`、`github.com/xxx/raw/...`、`jsdelivr` 并统一转成 raw 地址，
   再抓一层，碰到的节点 URI 一并解析。只展开一层，避免无限递归。
4. **去重**：按 `协议 + 服务器 + 端口 + 凭证` 指纹，同节点不同名字只留一个；重名节点自动加序号。
5. **证书**：本机若装了 HTTPS 拦截型代理/安全软件，Python 默认证书库会报
   `unable to get local issuer certificate`。脚本用 `truststore` 走 Windows 系统证书库解决。

## 已知限制

- 清单里约 24 个源已彻底失效（仓库删库或文件移除），`fix_sources.py` 会标出来，需要你手动换新源。
  免费池仓库寿命普遍很短，建议定期跑体检。
- `--test` 是裸 TCP 连接测试，只能证明端口通。国内直连海外节点大多超时，
  想测真实可用性要在有代理的环境里跑，或交给客户端自己做 url-test。
- 免费公开节点的可用率本来就低，抓 6 万个可能只有几百个能用，属正常现象。
