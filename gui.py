#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""chieskypool · 图形界面版

功能：
  1. 源列表可视化编辑（增删改、导入导出）
  2. 同步上游源：从 wanvfx/ProxyNodeHub 的 known_repos.json 拉最新仓库清单
  3. 同步内核：从 beck-8/subs-check 的 Release 下载/更新检测内核
  4. 内核检测：用 subs-check 做真实可用性 + 测速检测（抓取后默认自动跑）
"""
import base64
import functools
import http.server
import json
import os
import queue
import random
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, scrolledtext, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pool_grabber as core

PNH_JSON = "https://raw.githubusercontent.com/wanvfx/ProxyNodeHub/main/core/known_repos.json"
KERNEL_REPO = "beck-8/subs-check"
GH_API = "https://api.github.com"
GH_JSON = {"User-Agent": "node-pool-tool", "Accept": "application/vnd.github+json"}
NO_WIN = 0x08000000 if os.name == "nt" else 0


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def res_dir():
    """打包后 PyInstaller 解压出的临时资源目录；源码运行时等同 app_dir()"""
    return getattr(sys, "_MEIPASS", None) or app_dir()


def gh_json(url):
    r = core.requests.get(url, headers=GH_JSON, timeout=20, verify=not core.INSECURE)
    r.raise_for_status()
    return r.json()


def date_subst(p):
    """支持 subs-check 风格的时间占位符"""
    t = time.localtime()
    p = p.replace("{Ymd}", time.strftime("%Y%m%d", t))
    p = p.replace("{Y-m-d}", time.strftime("%Y-%m-%d", t))
    p = p.replace("{Y}", time.strftime("%Y", t)).replace("{m}", time.strftime("%m", t))
    p = p.replace("{d}", time.strftime("%d", t))
    return p


def repo_item_to_url(item):
    """known_repos 条目 -> 可用 raw 地址（Singbox 跳过）"""
    typ = (item.get("type") or "").lower()
    if typ == "singbox":
        return None
    path = date_subst(item.get("path", ""))
    if item.get("is_absolute_url"):
        return path if path.startswith("http") else None
    full = item.get("full_name", "")
    if "/" not in full or not path:
        return None
    return f"https://raw.githubusercontent.com/{full}/main/{path}"


def head_ok(url, timeout=8):
    try:
        r = core.requests.head(url, headers={"User-Agent": core.UA}, timeout=timeout,
                               allow_redirects=True, verify=not core.INSECURE)
        return r.status_code == 200 and (r.headers.get("Content-Length") != "0")
    except Exception:
        return False


def probe_source(url, timeout=8):
    """抓一次判断是否可用，返回 (ok, 说明)"""
    text, err = core.fetch(url, timeout=timeout, retries=1)
    if not text:
        return False, (err or "空内容")[:40]
    try:
        kind, nodes, uris, subs = core.detect_and_parse(text)
    except Exception as e:
        return False, f"解析失败 {type(e).__name__}"
    if nodes:
        return True, f"{kind} · {len(nodes)} 节点"
    if subs:
        return True, f"聚合源 · {len(subs)} 下游"
    return False, "无节点"


# ------------------------------------------------------------------ 内核实测
def free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class KernelChecker:
    """用 subs-check 内核做真实可用性检测：真实代理握手 + HTTP 204 探活 + 可选测速。

    TCP connect 成功 ≠ 节点能用。免费池里大量节点挂在 Cloudflare / CDN 后面，
    443 永远能握手，但协议早就死了；反过来按 TCP 延迟排序，最快的那批正好是
    这种"假活"节点。所以订阅里的节点必须以内核跑通为准。
    """

    def __init__(self, log=None, stop=None, concurrent=100, timeout_ms=5000,
                 min_speed=0, speed_url="", batch=3000, target=200,
                 on_progress=None):
        self.log = log or (lambda s: None)
        self.stop = stop
        self.concurrent = max(5, int(concurrent))
        self.timeout_ms = max(1000, int(timeout_ms))
        self.min_speed = max(0, int(min_speed))
        self.speed_url = (speed_url or "").strip()
        self.batch = max(50, int(batch))
        self.target = max(0, int(target))
        self.on_progress = on_progress
        self.proc = None
        self.checked = 0
        self.total = 0

    # -------------------------------------------------- 单批
    def _run_batch(self, chunk, limit):
        workdir = os.path.join(kernel_dir(), "work")
        outdir = os.path.join(workdir, "out")
        feed = os.path.join(workdir, "feed")
        shutil.rmtree(outdir, ignore_errors=True)
        os.makedirs(outdir, exist_ok=True)
        os.makedirs(feed, exist_ok=True)
        feed_path = os.path.join(feed, "input.yaml")
        with open(feed_path, "w", encoding="utf-8") as f:
            core.yaml.safe_dump({"proxies": [{k: v for k, v in n.items()
                                              if not str(k).startswith("_")} for n in chunk]},
                                f, allow_unicode=True, sort_keys=False)
        port, srv = serve_dir(feed)
        listen = free_port()
        cfg = build_kernel_config(outdir, f"http://127.0.0.1:{port}/input.yaml", listen,
                                  concurrent=self.concurrent,
                                  speed=max(1, self.concurrent // 10),
                                  speed_test_url=self.speed_url if self.min_speed else "",
                                  min_speed=self.min_speed)
        cfg["success-limit"] = int(limit or 0)
        cfg["timeout"] = self.timeout_ms
        cfg["check-interval"] = 600
        cfg["shuffle-test-order"] = True
        cfg_path = os.path.join(workdir, "config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as f:
            core.yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)

        done = threading.Event()
        alive = {"n": 0}
        try:
            proc = subprocess.Popen([kernel_exe(), "-f", cfg_path], cwd=kernel_dir(),
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="ignore",
                                    creationflags=NO_WIN)
        except Exception:
            srv.shutdown()
            srv.server_close()
            raise
        self.proc = proc

        def reader():
            try:
                for line in proc.stdout:
                    s = re.sub(r"\x1b\[[0-9;]*m", "", (line or "").rstrip())
                    if not s:
                        continue
                    m = re.search(r"可用节点数量[:：]\s*(\d+)", s)
                    if m:
                        alive["n"] = int(m.group(1))
                    if any(k in s for k in ("可用节点数量", "存活节点数量", "获取节点数量",
                                            "开始检测节点", "检测完成", "没有可保存的节点",
                                            "ERR", "错误")):
                        self.log("  内核| " + s.split("INF")[-1].split("WRN")[-1].strip())
                    if "检测完成" in s or "没有可保存的节点" in s:
                        done.set()
            except Exception:
                pass
            done.set()

        threading.Thread(target=reader, daemon=True).start()
        budget = max(180, int(len(chunk) / max(1, self.concurrent) * self.timeout_ms / 1000 * 2.5) + 120)
        t0 = time.time()
        while proc.poll() is None and not done.is_set():
            if self.stop is not None and self.stop.is_set():
                break
            if time.time() - t0 > budget:
                self.log(f"  内核| 这批超过 {budget}s 没跑完，强制结束")
                break
            time.sleep(0.5)
        time.sleep(0.6)
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        self.proc = None
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        # 关掉本地 feed 的临时文件
        try:
            os.remove(feed_path)
        except Exception:
            pass

        proxies = []
        out_yaml = os.path.join(outdir, "all.yaml")
        if os.path.exists(out_yaml):
            try:
                with open(out_yaml, encoding="utf-8") as f:
                    d = core.yaml.safe_load(f) or {}
                for pr in (d.get("proxies") or []):
                    if not isinstance(pr, dict):
                        continue
                    pr.pop("sub_tag", None)
                    if pr.get("password") == "None":
                        pr["password"] = ""
                    proxies.append(pr)
            except Exception as e:
                self.log(f"  内核| 读取结果失败：{type(e).__name__}: {e}")
        return proxies, alive["n"]

    # -------------------------------------------------- 全量
    def check(self, nodes):
        if not os.path.exists(kernel_exe()):
            raise RuntimeError("检测内核未安装：请先点「同步内核」")
        pool = list(nodes)
        # 按协议分桶再各自打乱：vless/vmess/trojan 先测（v2rayNG 最能用），
        # http 这种客户端都不认的放最后，省时间。
        order = {"vless": 0, "vmess": 0, "trojan": 0,
                 "ss": 1, "hysteria2": 1, "hy2": 1, "tuic": 1,
                 "socks5": 2, "socks": 2}
        buckets = {}
        for n in pool:
            buckets.setdefault(order.get((n.get("type") or "").lower(), 3), []).append(n)
        pool = []
        for k in sorted(buckets):
            random.shuffle(buckets[k])
            pool.extend(buckets[k])
        self.total = len(pool)
        self.checked = 0
        found, seen = [], set()
        batches = 0
        self.log(f"内核实测：候选 {self.total} 个 · 每批 {self.batch} · 并发 {self.concurrent}"
                 f" · 目标 {self.target or '不限'} 个可用")
        if self.min_speed:
            self.log(f"  测速门槛 {self.min_speed} KB/s，测速地址 {self.speed_url or '默认'}")
        else:
            self.log("  只测可用性（不测速），结果里只会有真正握手成功的节点")
        for i in range(0, self.total, self.batch):
            if self.stop is not None and self.stop.is_set():
                self.log("  已手动停止实测")
                break
            chunk = pool[i:i + self.batch]
            limit = (self.target - len(found)) if self.target else 0
            batches += 1
            self.log(f"  ── 第 {batches} 批：{len(chunk)} 个（已测 {self.checked}/{self.total}，"
                     f"可用 {len(found)}）")
            got, alive_hint = self._run_batch(chunk, limit)
            self.checked += len(chunk)
            for pr in got:
                fp = core.fingerprint(pr)
                if fp in seen:
                    continue
                seen.add(fp)
                found.append(pr)
            if self.on_progress:
                try:
                    self.on_progress(self.checked, self.total, len(found))
                except Exception:
                    pass
            self.log(f"     本批日志可用 {alive_hint}，结果文件 {len(got)} 个；"
                     f"累计可用 {len(found)}")
            if self.target and len(found) >= self.target:
                self.log(f"  已达到目标 {self.target} 个，停止实测")
                break
        return found

    def kill(self):
        p = self.proc
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass


# ------------------------------------------------------------------ 抓取
def gather(sources, outdir, threads=20, timeout=15, top=200, recursive=True,
           log=None, stop=None, progress=None, alive_check=True, alive_timeout=5,
           alive_workers=200, tick=None, pool_cap=0,
           verify=False, verify_cfg=None, stage=None):
    log = log or (lambda s: None)
    results, report = [], []
    t0 = time.time()

    def crawl(urls, level):
        nodes_all, subs_all = [], []
        done = 0
        with core.ThreadPoolExecutor(max_workers=threads) as pool:
            futs = {pool.submit(core.fetch, u, timeout): u for u in urls}
            for fut in core.as_completed(futs):
                if stop and stop.is_set():
                    return nodes_all, subs_all
                url = futs[fut]
                done += 1
                if progress:
                    progress(level, done, len(urls))
                text, err = fut.result()
                if err or not text:
                    report.append({"url": url, "status": "FAIL", "kind": "-", "count": 0,
                                   "msg": err or "empty", "level": level})
                    log(f"[失败] {url}")
                    log(f"        {err}")
                    continue
                try:
                    kind, nodes, uris, subs = core.detect_and_parse(text)
                except Exception as e:
                    report.append({"url": url, "status": "-", "kind": "-", "count": 0,
                                   "msg": str(e)[:80], "level": level})
                    log(f"[解析失败] {url}  {e}")
                    continue
                for i, n in enumerate(nodes):
                    n["_src"] = url
                    if i < len(uris):
                        n["_uri"] = uris[i]
                nodes_all.extend(nodes)
                subs_all.extend(subs)
                report.append({"url": url, "status": "OK", "kind": kind, "count": len(nodes),
                               "bytes": len(text), "uris": uris, "subs": len(subs), "level": level})
                if nodes:
                    log(f"[OK]  L{level} {kind:6s} {len(nodes):5d} 节点  {url}")
                elif subs:
                    log(f"[子源] L{level} 发现 {len(subs)} 个下游地址  {url}")
                else:
                    log(f"[空]  L{level} 无节点  {url}")
        return nodes_all, subs_all

    log(f"共 {len(sources)} 个源，开始抓取（并发 {threads}）...")
    nodes_l1, subs = crawl(sources, 1)
    results.extend(nodes_l1)

    if recursive and not (stop and stop.is_set()):
        known = set(sources)
        extra = [s for s in dict.fromkeys(subs) if s not in known]
        if extra:
            log(f"\n展开下游订阅 {len(extra)} 个（深度 1）...")
            nodes_l2, _ = crawl(extra[:300], 2)
            results.extend(nodes_l2)

    seen, uniq = set(), []
    for n in results:
        fp = core.fingerprint(n)
        if fp in seen:
            continue
        seen.add(fp)
        uniq.append(n)

    used, final = {}, []
    for n in uniq:
        base = n["name"]
        if base in used:
            used[base] += 1
            n["name"] = f"{base} #{used[base]}"
        else:
            used[base] = 1
        final.append(n)

    BAD = {"127.0.0.1", "localhost", "0.0.0.0", "::1", "", "none"}
    final = [n for n in final if str(n.get("server", "")).lower() not in BAD]

    PRIORITY = {"vless": 0, "vmess": 0, "trojan": 0, "ss": 1, "hysteria2": 1,
                "hysteria": 1, "tuic": 1, "ssr": 2, "socks5": 3, "http": 4}
    final.sort(key=lambda x: (PRIORITY.get(x["type"], 9), x["name"]))

    # 池子太大时可选截断（默认 0 = 不限，全部测活，慢一点也没关系）
    if pool_cap and len(final) > int(pool_cap):
        log(f"节点池 {len(final)} 个，按优先级截取前 {pool_cap} 个参与测活"
            f"（其余不纳入输出）")
        final = final[:int(pool_cap)]

    # ---- TCP 测活：连不上 server:port 的直接剔除（5 秒超时算无效）
    alive_n = len(final)
    if alive_check and final and not (stop and stop.is_set()):
        t_alive = time.time()
        # 同一 server:port 只连一次，避免几万节点重复握手
        endpoints = {}
        for n in final:
            key = (str(n.get("server") or ""), int(n.get("port") or 0))
            if key not in endpoints:
                endpoints[key] = None
        log(f"\nTCP 测活 {len(final)} 个节点 / {len(endpoints)} 个不同地址"
            f"（超时 {alive_timeout}s，并发 {alive_workers}）...")

        def one(key):
            if stop and stop.is_set():
                return True, 0.0
            host, port = key
            t0 = time.time()
            try:
                with socket.create_connection((host, port), timeout=alive_timeout):
                    return True, time.time() - t0
            except Exception:
                return False, time.time() - t0

        tested = okc = 0
        with core.ThreadPoolExecutor(max_workers=alive_workers) as pool:
            futs = {pool.submit(one, k): k for k in endpoints}
            for fut in core.as_completed(futs):
                k = futs[fut]
                okk, cost = fut.result()
                endpoints[k] = (okk, int(cost * 1000))
                tested += 1
                if okk:
                    okc += 1
                if tick:
                    tick(tested, len(endpoints), okc)

        kept = []
        n_before = len(final)
        for n in final:
            key = (str(n.get("server") or ""), int(n.get("port") or 0))
            res = endpoints.get(key)
            if res and res[0]:
                n["_tcp_ms"] = res[1]
                kept.append(n)
        final = kept
        alive_n = len(final)
        log(f"TCP 测活完成：可用地址 {okc} / {tested}，"
            f"节点保留 {len(final)} / {n_before}，耗时 {time.time() - t_alive:.0f}s")

    # ---- 内核实测：只有真正跑通的节点才进订阅
    verified_ok = False
    if verify and final and not (stop and stop.is_set()):
        cfg = dict(verify_cfg or {})
        checker = KernelChecker(log=log, stop=stop,
                                concurrent=cfg.get("concurrent", 100),
                                timeout_ms=cfg.get("timeout_ms", 5000),
                                min_speed=cfg.get("min_speed", 0),
                                speed_url=cfg.get("speed_url", ""),
                                batch=cfg.get("batch", 3000),
                                target=cfg.get("target", 200),
                                on_progress=stage)
        found = None
        try:
            found = checker.check(final)
            verified_ok = True
        except Exception as e:
            log(f"内核实测失败：{type(e).__name__}: {e}")
            log("  → 本次不做实测，直接输出抓取结果（可在设置里关掉「抓取后自动实测」）")
        if found is not None:
            uri_of, src_of = {}, {}
            for n in final:
                fp = core.fingerprint(n)
                u = n.get("_uri") or core.to_uri(n)
                if u:
                    uri_of.setdefault(fp, u)
                src_of.setdefault(fp, n.get("_src", ""))
            verified = []
            for v in found:
                fp = core.fingerprint(v)
                u = uri_of.get(fp) or core.to_uri(v)
                if not u:
                    continue
                v["_uri"] = u
                s = src_of.get(fp)
                if s:
                    v["_src"] = s
                verified.append(v)
            log(f"内核实测完成：{len(final)} 个候选 → {len(verified)} 个真实可用")
            if not verified:
                log("注意：一个可用节点都没有。这批源的节点基本都死了，"
                    "建议点「同步上游源」补新源，或把最低速度调成 0 只测可用性再跑。")
            final = verified

    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "nodes.json"), "w", encoding="utf-8") as f:
        json.dump(final, f, ensure_ascii=False, indent=2)
    n_clash = core.dump_clash(final, os.path.join(outdir, "clash.yaml"), top)
    n_lan = build_lan_sub(outdir, top, log)
    uris = []
    for n in final:
        u = n.get("_uri") or core.to_uri(n)
        if u:
            uris.append(u)
    with open(os.path.join(outdir, "sub.txt"), "w", encoding="utf-8") as f:
        f.write(base64.b64encode("\n".join(uris).encode()).decode())

    dist = {}
    for n in final:
        dist[n["type"]] = dist.get(n["type"], 0) + 1

    lines = [f"抓取时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"源: {len(sources)}", f"去重后: {len(final)}",
             f"内核实测: {'已开启' if verified_ok else ('未开启' if not verify else '失败，未过滤')}",
             f"类型分布: {', '.join(f'{k}={v}' for k, v in sorted(dist.items(), key=lambda x: -x[1]))}",
             "", "--- 明细 ---"]
    for r in sorted(report, key=lambda x: x.get("level", 9)):
        lines.append(f"L{r.get('level', 1)} {r['status']:9s} {str(r.get('count', 0)):6s} "
                     f"{r.get('kind', '-'):7s} {r['url']}" + (f"  [{r['msg']}]" if r.get("msg") else ""))
    with open(os.path.join(outdir, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return {"raw": len(results), "final": len(final), "clash": n_clash, "uris": len(uris),
            "dist": dist, "cost": time.time() - t0, "outdir": outdir, "report": report,
            "verified": verified_ok, "lan": n_lan}


# ------------------------------------------------------------------ 内核
def kernel_dir():
    return os.path.join(app_dir(), "kernel")


def kernel_exe():
    return os.path.join(kernel_dir(), "subs-check.exe")


def local_kernel_version():
    p = os.path.join(kernel_dir(), "version.txt")
    return open(p, encoding="utf-8").read().strip() if os.path.exists(p) else ""


def latest_kernel_asset():
    rel = gh_json(f"{GH_API}/repos/{KERNEL_REPO}/releases/latest")
    tag = rel.get("tag_name", "")
    asset = None
    for a in rel.get("assets", []):
        if "Windows_x86_64" in a["name"]:
            asset = a
            break
    if not asset:
        raise RuntimeError("未找到 Windows x86_64 资产")
    return tag, asset["browser_download_url"], asset["size"], asset["name"]


def download_file(url, dest, progress=None):
    r = core.requests.get(url, stream=True, timeout=60, verify=not core.INSECURE,
                          headers={"User-Agent": core.UA})
    r.raise_for_status()
    total = int(r.headers.get("Content-Length") or 0)
    got = 0
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        for chunk in r.iter_content(1024 * 256):
            if not chunk:
                continue
            f.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got, total)


def install_kernel(tag, url, size, log, progress):
    os.makedirs(kernel_dir(), exist_ok=True)
    zip_path = os.path.join(kernel_dir(), "download.zip")
    log(f"下载内核 {tag}（{size/1048576:.0f} MB）...")
    download_file(url, zip_path, progress)

    import zipfile
    with zipfile.ZipFile(zip_path) as z:
        target = None
        for n in z.namelist():
            if n.lower().endswith("subs-check.exe"):
                target = n
                break
        if not target:
            raise RuntimeError("压缩包里没有 subs-check.exe")
        with z.open(target) as src, open(kernel_exe(), "wb") as dst:
            shutil.copyfileobj(src, dst)
    os.remove(zip_path)
    with open(os.path.join(kernel_dir(), "version.txt"), "w", encoding="utf-8") as f:
        f.write(tag)
    return tag


# ------------------------------------------------------------------ 内核检测
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve_dir(directory):
    handler = functools.partial(QuietHandler, directory=directory)

    class _S(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = False

    httpd = _S(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


# ------------------------------------------------------------------ 局域网订阅服务
OVERRIDE_URL = ("https://raw.githubusercontent.com/mihomo-party-org/override-hub/"
                "main/yaml/ACL4SSR_Online_Full.yaml")


def local_ip_entries():
    """[(ip, 说明)]：主用网卡排前面，其余网卡排后面（多网卡/装了虚拟网卡时让用户自己挑）"""
    seen, out = set(), []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127.") and ip not in seen:
            seen.add(ip)
            out.append((ip, "主用网卡（手机优先试这个）"))
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in seen and not ip.startswith(("127.", "169.254.")):
                seen.add(ip)
                out.append((ip, "其它网卡"))
    except Exception:
        pass
    return out or [("127.0.0.1", "本机")]


def local_ips():
    """本机可用的局域网 IPv4（默认路由网卡优先）"""
    return [ip for ip, _ in local_ip_entries()]


def fetch_override(log=None, force=False):
    """下载 ACL4SSR 覆写模板，缓存 6 小时"""
    p = os.path.join(app_dir(), "override.yaml")
    if not force and os.path.exists(p) and time.time() - os.path.getmtime(p) < 6 * 3600:
        return p
    try:
        r = core.requests.get(OVERRIDE_URL, headers={"User-Agent": core.UA}, timeout=25,
                              verify=not core.INSECURE)
        r.raise_for_status()
        t = "\n".join(l for l in r.text.splitlines() if not l.strip().startswith("```"))
        core.yaml.safe_load(t)
        with open(p, "w", encoding="utf-8") as f:
            f.write(t)
        if log:
            log("覆写模板已更新：ACL4SSR_Online_Full")
    except Exception as e:
        if log:
            log(f"覆写模板更新失败：{type(e).__name__}: {e}（沿用本地缓存）")
    return p if os.path.exists(p) else None


def build_override_clash(outdir, top=200, log=None, force=False):
    """把节点池套进 ACL4SSR 覆写规则，输出 clash_override.yaml"""
    p = fetch_override(log, force)
    if not p:
        return 0
    with open(p, encoding="utf-8") as f:
        tmpl = core.yaml.safe_load(f) or {}
    nodes_fp = os.path.join(outdir, "nodes.json")
    if not os.path.exists(nodes_fp):
        return 0
    with open(nodes_fp, encoding="utf-8") as f:
        nodes = json.load(f)
    proxies = [{k: v for k, v in n.items() if not str(k).startswith("_")}
               for n in nodes[:max(1, int(top))]]
    cfg = {
        "proxies": proxies,
        "proxy-groups": tmpl.get("proxy-groups", []),
        "rule-providers": tmpl.get("rule-providers", {}),
        "rules": tmpl.get("rules", []),
    }
    with open(os.path.join(outdir, "clash_override.yaml"), "w", encoding="utf-8") as f:
        core.yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False,
                            default_flow_style=False)
    return len(proxies)


# v2rayNG 的解析器只认这些 scheme（见 AngConfigManager.configFmtParsers）：
# vmess / vless / trojan / ss / socks / hysteria2；ssr、tuic、http 它不认。
V2RAY_TYPES = ("vmess", "vless", "trojan", "ss", "hysteria2", "hy2", "socks5", "socks")
_URI_RANK = {"vless": 0, "vmess": 0, "trojan": 0, "ss": 1, "hysteria2": 1, "hy2": 1,
             "socks5": 2, "socks": 2}


def _v2ray_uri(n):
    """给 v2rayNG 用的链接：优先源站原文，socks5:// 统一成它能识别的 socks://"""
    u = n.get("_uri") or core.to_uri(n)
    if not u:
        return None
    if u.lower().startswith("socks5://"):
        u = "socks://" + u[9:]
    return u


def build_lan_sub(outdir, top=200, log=None):
    """限量版订阅：只放 v2rayNG 能解析的协议；优先用源站原始链接（参数零丢失），
    没有原始链接时才用 to_uri() 重新拼。"""
    nodes_fp = os.path.join(outdir, "nodes.json")
    if not os.path.exists(nodes_fp):
        return 0
    with open(nodes_fp, encoding="utf-8") as f:
        nodes = json.load(f)
    cand = [n for n in nodes if (n.get("type") or "").lower() in V2RAY_TYPES]
    # 协议优先级在前（vless/vmess/trojan > ss/hysteria2 > socks），同协议按内核顺序
    cand.sort(key=lambda n: (_URI_RANK.get((n.get("type") or "").lower(), 9),
                             0 if n.get("_tcp_ms") is not None else 1,
                             n.get("_tcp_ms") or 0))
    uris, seen = [], set()
    for n in cand:
        if len(uris) >= max(1, int(top)):
            break
        u = _v2ray_uri(n)
        if not u or u in seen:
            continue
        seen.add(u)
        uris.append(u)
    body = "\n".join(uris)
    # v2rayNG 用 Base64.NO_WRAP 解码：不能带换行/空白，且要保留 = 补位
    txt = base64.b64encode(body.encode("utf-8")).decode("ascii")
    with open(os.path.join(outdir, "sub_top.txt"), "w", encoding="utf-8") as f:
        f.write(txt)
    # 另存一份明文，供 /sub.plain 兜底（v2rayNG 解不出 base64 时会按明文解析）
    with open(os.path.join(outdir, "sub_plain.txt"), "w", encoding="utf-8") as f:
        f.write(body)
    return len(uris)


class SubHandler(http.server.BaseHTTPRequestHandler):
    outdir = ""
    on_request = None
    on_conn = None
    protocol_version = "HTTP/1.1"
    timeout = 20

    def log_message(self, *a):
        pass

    def handle(self):
        # 只要 TCP 连上了就先记一笔：手机连不上时，这条日志能区分「网络没通」和「请求内容不对」
        if SubHandler.on_conn:
            try:
                SubHandler.on_conn(self.client_address[0])
            except Exception:
                pass
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                TimeoutError, socket.timeout, OSError):
            pass

    def _read_file(self, name):
        fp = os.path.join(self.outdir, name)
        if not os.path.exists(fp):
            return None
        try:
            with open(fp, "rb") as f:
                return f.read()
        except Exception:
            return None

    def _reply(self, code, body, ctype="text/plain; charset=utf-8"):
        self._status = code
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        # v2rayNG 会读这个头决定自动更新的间隔
        self.send_header("Profile-Update-Interval", "12")
        # 关键：HTTP/1.1 默认长连接，若不显式关闭，客户端读不到 EOF 会一直等到超时
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            if not getattr(self, "_head_only", False):
                self.wfile.write(body)
                self.wfile.flush()
        except Exception:
            pass

    def do_HEAD(self):
        self._head_only = True
        self.do_GET()

    def do_GET(self):
        path = (self.path.split("?")[0] or "/").rstrip("/") or "/"
        ua = (self.headers.get("User-Agent") or "").lower()
        self._status = 0
        try:
            self._handle(path, ua)
        finally:
            if SubHandler.on_request:
                try:
                    SubHandler.on_request(
                        f"[订阅] {self.client_address[0]} 请求 {path}"
                        f"（UA: {self.headers.get('User-Agent') or '-'}）→ {self._status or '-'}")
                except Exception:
                    pass

    def _handle(self, path, ua):
        clash_ua = any(k in ua for k in ("clash", "mihomo", "meta", "stash"))
        if path in ("/", "/index.html"):
            port = self.server.server_address[1]
            ips = local_ip_entries()
            rows = "\n".join(
                f'<div class="box"><b>{label}</b><br>'
                f'<a href="http://{ip}:{port}/sub">http://{ip}:{port}/sub</a><br>'
                f'<a href="http://{ip}:{port}/sub.plain">http://{ip}:{port}/sub.plain</a>（明文）<br>'
                f'<a href="http://{ip}:{port}/clash">http://{ip}:{port}/clash</a></div>'
                for ip, label in ips)
            html = f"""<!doctype html><meta charset="utf-8">
<title>节点池订阅</title>
<style>body{{font-family:system-ui,'Microsoft YaHei';background:#111;color:#eee;padding:24px}}
a{{color:#5cf}}code{{background:#222;padding:2px 6px;border-radius:4px}}
.box{{background:#1b1b1b;border:1px solid #333;border-radius:8px;padding:14px;margin:12px 0}}</style>
<h2>节点池订阅</h2>
<p><small>手机用哪个地址，取决于手机和电脑在同一个网段。下面每个地址都指向同一份订阅。</small></p>
{rows}
<div class="box"><b>Clash 订阅（ACL4SSR 规则）</b><br><a href="http://{ips[0][0]}:{port}/clash">http://{ips[0][0]}:{port}/clash</a></div>
<p><small>/sub 会按客户端 UA 自动切换：Clash 系客户端拿到 YAML，其它拿到 base64。
内容里只包含内核实测跑通的节点。</small></p>"""
            return self._reply(200, html, "text/html; charset=utf-8")

        if path in ("/ping", "/health", "/_ping"):
            return self._reply(200, "pong")

        if path in ("/sub.plain", "/plain", "/sub/plain"):
            b = self._read_file("sub_plain.txt")
            if b is None:
                return self._reply(404, "还没有生成订阅，先点「开始抓取」")
            return self._reply(200, b, "text/plain; charset=utf-8")

        if path.startswith("/sub") or path in ("/v2ray", "/base64", "/base64.txt", "/ssr"):
            if clash_ua:
                b = self._read_file("clash_override.yaml") or self._read_file("clash.yaml")
                if b is None:
                    return self._reply(404, "还没有生成订阅，先点「开始抓取」")
                return self._reply(200, b, "text/yaml; charset=utf-8")
            b = self._read_file("sub_top.txt") or self._read_file("sub.txt")
            if b is None:
                return self._reply(404, "还没有生成订阅，先点「开始抓取」")
            return self._reply(200, b, "text/plain; charset=utf-8")

        if path in ("/clash", "/clash.yaml", "/mihomo", "/meta"):
            b = self._read_file("clash_override.yaml") or self._read_file("clash.yaml")
            if b is None:
                return self._reply(404, "还没有生成订阅，先点「开始抓取」")
            return self._reply(200, b, "text/yaml; charset=utf-8")

        if path in ("/raw.yaml", "/all.yaml", "/nodes.yaml"):
            b = self._read_file("clash.yaml")
            if b is None:
                return self._reply(404, "还没有生成订阅，先点「开始抓取」")
            return self._reply(200, b, "text/yaml; charset=utf-8")

        return self._reply(404, "路径不存在，可用：/sub  /clash  /raw.yaml  /")


class _SubHTTPServer(http.server.ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 会让两个进程抢同一个端口（谁收到请求看运气），
    # 旧窗口没关时手机就会连到旧内容上。这里必须关掉，让端口冲突立刻报错。
    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 64


class SubServer:
    def __init__(self):
        self.httpd = None
        self.port = None

    @property
    def running(self):
        return self.httpd is not None

    def start(self, outdir, port):
        SubHandler.outdir = outdir
        self.httpd = _SubHTTPServer(("0.0.0.0", int(port)), SubHandler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
            self.httpd = None


DEFAULT_SPEED_URL = ("https://github.com/AaronFeng753/Waifu2x-Extension-GUI/releases/download/"
                     "v2.21.12/Waifu2x-Extension-GUI-v2.21.12-Portable.7z")


def build_kernel_config(outdir, feed_url, listen_port, concurrent=50, speed=10,
                        speed_test_url=DEFAULT_SPEED_URL, min_speed=512):
    cfg = {
        "print-progress": True,
        "concurrent": concurrent,
        "speed-concurrent": speed,
        "shuffle-test-order": True,
        "check-interval": 600,
        "success-limit": 0,
        "timeout": 5000,
        "alive-test-url": "http://www.gstatic.com/generate_204",
        "speed-test-url": speed_test_url or "",
        "min-speed": min_speed,
        "download-timeout": 10,
        "download-mb": 20,
        "listen-port": f":{listen_port}",
        "rename-node": True,
        "node-prefix": "",
        "media-check": False,
        "keep-days": 0,
        "output-dir": outdir,
        "enable-web-ui": False,
        "save-method": "local",
        "ipv6": True,
        "sub-urls-retry": 2,
        "sub-urls-concurrent": 10,
        "sub-urls": [feed_url],
    }
    return cfg


# ------------------------------------------------------------------ 界面
class App(tk.Tk):
    def __init__(self, auto=False):
        super().__init__()
        self.title("chieskypool")
        w, h = 1200, 940
        try:
            import ctypes
            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
        except Exception:
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(900, 600)
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.sources = []          # [{"url":..., "state":...}]
        self.busy = False
        self.no_lan = bool(auto)
        self.sub_server = SubServer()
        self.kernel_runner = None
        SubHandler.on_request = lambda s: self.q.put(("log", s))
        SubHandler.on_conn = self._on_conn
        self._conn_count = 0
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()
        self.load_sources()
        self._refresh_kernel_label()
        self.after(80, self._poll)
        if auto:
            self.after(500, self._start_crawl)
        elif not self.no_lan:
            # 一启动就把订阅服务拉起来：即使还没抓取，手机至少能连上看到 404 提示
            self.after(900, self._autostart_lan)

    def _on_conn(self, ip):
        self._conn_count += 1
        self.q.put(("log", f"[连接] {ip} 连上了订阅端口（第 {self._conn_count} 次）"))

    def _autostart_lan(self):
        try:
            outdir = self.out_var.get().strip() or os.path.join(app_dir(), "output")
            got = self._start_lan(outdir, self.lan_port_var.get())
            if got is None:
                self.log("订阅服务启动失败：端口都被占用，点「启动服务」换端口试")
                self.status.set("订阅服务未启动")
            else:
                self.log(f"订阅服务已启动：0.0.0.0:{got}"
                         f"（本机地址 {', '.join(local_ips())}）")
                if not os.path.exists(os.path.join(outdir, "sub_top.txt")):
                    self.log("  output 里还没有订阅文件，先点「开始抓取」")
            self._lan_state()
        except Exception as e:
            self.log(f"自动启动订阅服务失败：{type(e).__name__}: {e}")

    # ---------------- 布局
    def _build(self):
        pad = {"padx": 6, "pady": 4}
        f_src = ttk.LabelFrame(self, text="订阅源（双击行可编辑，改动会保存到 sources.txt）")
        f_src.pack(fill="both", expand=False, padx=10, pady=(8, 4))

        cols = ("idx", "url", "state")
        self.tree = ttk.Treeview(f_src, columns=cols, show="headings", height=8)
        self.tree.heading("idx", text="#")
        self.tree.heading("url", text="订阅地址")
        self.tree.heading("state", text="状态")
        self.tree.column("idx", width=44, anchor="center", stretch=False)
        self.tree.column("url", width=600, anchor="w")
        self.tree.column("state", width=200, anchor="w", stretch=False)
        ys = ttk.Scrollbar(f_src, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=4)
        ys.grid(row=0, column=1, sticky="ns", pady=4)
        f_src.rowconfigure(0, weight=1)
        f_src.columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda e: self.edit_source())

        bar = ttk.Frame(f_src)
        bar.grid(row=1, column=0, columnspan=2, sticky="w", padx=6, pady=(0, 6))
        for txt, fn in (("添加", self.add_source), ("编辑", self.edit_source),
                        ("删除", self.delete_source), ("导入文件", self.import_sources),
                        ("保存清单", self.save_sources)):
            ttk.Button(bar, text=txt, width=9, command=fn).pack(side="left", padx=3)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="同步上游源", width=12, command=self.sync_upstream).pack(side="left", padx=3)
        ttk.Button(bar, text="检测源可用性", width=13, command=self.check_sources).pack(side="left", padx=3)
        ttk.Button(bar, text="删除失败源", width=10, command=self.remove_dead_sources).pack(side="left", padx=3)
        ttk.Button(bar, text="去重", width=7, command=self.dedup_sources).pack(side="left", padx=3)

        f_run = ttk.LabelFrame(self, text="抓取设置")
        f_run.pack(fill="x", padx=10, pady=4)
        ttk.Label(f_run, text="并发").pack(side="left", padx=(8, 2))
        self.threads_var = tk.IntVar(value=20)
        ttk.Spinbox(f_run, from_=4, to=64, width=4, textvariable=self.threads_var).pack(side="left")
        ttk.Label(f_run, text="写入 clash.yaml 节点数").pack(side="left", padx=(12, 2))
        self.top_var = tk.IntVar(value=200)
        ttk.Spinbox(f_run, from_=20, to=5000, increment=50, width=6,
                    textvariable=self.top_var).pack(side="left")
        self.recursive_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f_run, text="展开下游订阅", variable=self.recursive_var).pack(side="left", padx=10)
        ttk.Label(f_run, text="输出目录").pack(side="left", padx=(12, 2))
        self.out_var = tk.StringVar(value=os.path.join(app_dir(), "output"))
        ttk.Entry(f_run, textvariable=self.out_var, width=32).pack(side="left")
        ttk.Button(f_run, text="…", width=3, command=self._pick_out).pack(side="left", padx=2)

        f_ver = ttk.LabelFrame(self, text="真实可用性检测（用 subs-check 内核跑通才算可用，订阅里只放这些节点）")
        f_ver.pack(fill="x", padx=10, pady=4)
        self.verify_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f_ver, text="抓取后自动实测", variable=self.verify_var).pack(side="left", padx=6)
        ttk.Label(f_ver, text="目标可用数").pack(side="left", padx=(8, 2))
        self.target_var = tk.IntVar(value=200)
        ttk.Spinbox(f_ver, from_=10, to=2000, increment=50, width=6,
                    textvariable=self.target_var).pack(side="left")
        ttk.Label(f_ver, text="每批实测").pack(side="left", padx=(10, 2))
        self.batch_var = tk.IntVar(value=3000)
        ttk.Spinbox(f_ver, from_=200, to=20000, increment=500, width=7,
                    textvariable=self.batch_var).pack(side="left")
        ttk.Label(f_ver, text="内核并发").pack(side="left", padx=(10, 2))
        self.kconc_var = tk.IntVar(value=100)
        ttk.Spinbox(f_ver, from_=10, to=500, increment=10, width=5,
                    textvariable=self.kconc_var).pack(side="left")
        ttk.Label(f_ver, text="（够了就提前停）",
                  foreground="#666").pack(side="left", padx=8)

        f_act = ttk.Frame(self)
        f_act.pack(fill="x", padx=10, pady=4)
        self.btn_start = ttk.Button(f_act, text="开始抓取", command=self._start_crawl)
        self.btn_start.pack(side="left")
        # 实时计数器：目前测速节点 / 总节点 · 可用节点
        self.counter_var = tk.StringVar(value="测速 0/0 · 可用 0")
        self.lbl_counter = ttk.Label(f_act, textvariable=self.counter_var,
                                     font=("Consolas", 9, "bold"), foreground="#0a7")
        self.lbl_counter.pack(side="left", padx=(8, 4))
        self.btn_stop = ttk.Button(f_act, text="停止", command=self._stop, state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        ttk.Button(f_act, text="打开输出目录", command=self._open_out).pack(side="left", padx=6)
        ttk.Separator(f_act, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Label(f_act, text="检测节点数").pack(side="left")
        self.check_n_var = tk.IntVar(value=500)
        ttk.Spinbox(f_act, from_=50, to=20000, increment=100, width=7,
                    textvariable=self.check_n_var).pack(side="left", padx=(2, 8))
        self.btn_kernel_sync = ttk.Button(f_act, text="同步内核", width=10, command=self.sync_kernel)
        self.btn_kernel_sync.pack(side="left", padx=3)
        self.btn_kernel_run = ttk.Button(f_act, text="内核检测", width=10, command=self.run_kernel)
        self.btn_kernel_run.pack(side="left", padx=3)

        f_speed = ttk.Frame(self)
        f_speed.pack(fill="x", padx=10, pady=(0, 4))
        ttk.Label(f_speed, text="测速地址").pack(side="left")
        self.speed_var = tk.StringVar(value=DEFAULT_SPEED_URL)
        ttk.Entry(f_speed, textvariable=self.speed_var).pack(side="left", fill="x", expand=True, padx=(4, 4))
        ttk.Label(f_speed, text="最低速度KB/s").pack(side="left")
        self.min_speed_var = tk.IntVar(value=512)
        ttk.Spinbox(f_speed, from_=0, to=5000, increment=100, width=6,
                    textvariable=self.min_speed_var).pack(side="left", padx=(2, 0))

        f_lan = ttk.Frame(self)
        f_lan.pack(fill="x", padx=10, pady=(6, 2))
        ttk.Label(f_lan, text="局域网订阅", font=("Microsoft YaHei", 9, "bold")).pack(side="left")
        ttk.Label(f_lan, text="端口").pack(side="left", padx=(8, 2))
        self.lan_port_var = tk.IntVar(value=8899)
        ttk.Spinbox(f_lan, from_=1024, to=65535, width=7,
                    textvariable=self.lan_port_var).pack(side="left")
        self.btn_lan = ttk.Button(f_lan, text="启动服务", width=9, command=self.toggle_lan)
        self.btn_lan.pack(side="left", padx=6)
        ttk.Button(f_lan, text="订阅自检", width=9,
                   command=self.check_sub_health).pack(side="left", padx=3)
        ttk.Button(f_lan, text="二维码", width=7,
                   command=self.show_qr).pack(side="left", padx=3)
        ttk.Button(f_lan, text="更新覆写模板", width=12,
                   command=self.refresh_override).pack(side="left", padx=3)
        ttk.Label(f_lan, text="同网设备填链接即可订阅", foreground="#666").pack(side="left", padx=8)

        f_link = ttk.Frame(self)
        f_link.pack(fill="x", padx=10, pady=(0, 2))
        ttk.Label(f_link, text="文本订阅", width=9, anchor="w").pack(side="left")
        self.lan_sub_var = tk.StringVar(value="未启动")
        ttk.Entry(f_link, textvariable=self.lan_sub_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=(2, 4))
        ttk.Button(f_link, text="复制", width=5,
                   command=lambda: self._copy(self.lan_sub_var.get())).pack(side="left")

        f_link2 = ttk.Frame(self)
        f_link2.pack(fill="x", padx=10, pady=(0, 4))
        ttk.Label(f_link2, text="Clash订阅", width=9, anchor="w").pack(side="left")
        self.lan_clash_var = tk.StringVar(value="未启动")
        ttk.Entry(f_link2, textvariable=self.lan_clash_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=(2, 4))
        ttk.Button(f_link2, text="复制", width=5,
                   command=lambda: self._copy(self.lan_clash_var.get())).pack(side="left")

        st = ttk.Frame(self)
        st.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="就绪")
        ttk.Label(st, textvariable=self.status, anchor="w", relief="sunken").pack(side="left", fill="x", expand=True)
        self.kernel_label = tk.StringVar(value="内核：未安装")
        ttk.Label(st, textvariable=self.kernel_label, anchor="w", relief="sunken",
                  width=30).pack(side="right", fill="y")

        self.log_box = scrolledtext.ScrolledText(self, height=12, font=("Consolas", 9),
                                                 wrap="none", state="disabled")
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(4, 6))

    # ---------------- 源列表
    def load_sources(self):
        p = os.path.join(app_dir(), "sources.txt")
        if not os.path.exists(p):
            # 首次运行：把打包在 exe 里的默认源清单释放出来
            dft = os.path.join(res_dir(), "sources.txt")
            try:
                if os.path.exists(dft) and os.path.abspath(dft) != os.path.abspath(p):
                    import shutil
                    shutil.copyfile(dft, p)
                    self.log(f"首次运行，已释放内置默认源清单到 {p}")
            except Exception as e:
                self.log(f"释放默认源清单失败: {type(e).__name__}: {e}")
        self.sources = []
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    ln = ln.strip()
                    if ln.startswith("http") and not any(s["url"] == ln for s in self.sources):
                        self.sources.append({"url": ln, "state": "未检测"})
        self.refresh_tree()

    def save_sources(self, quiet=True):
        p = os.path.join(app_dir(), "sources.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(s["url"] for s in self.sources) + "\n")
        if not quiet:
            self.log(f"已保存 {len(self.sources)} 条到 {p}")

    def refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        for i, s in enumerate(self.sources, 1):
            self.tree.insert("", "end", iid=str(i - 1), values=(i, s["url"], s["state"]))

    def _sel_index(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return int(sel[0])

    def add_source(self):
        u = simpledialog.askstring("添加订阅源", "粘贴订阅地址（一行一条，可多个用换行分隔）:",
                                   parent=self)
        if not u:
            return
        added = 0
        for ln in u.replace(",", "\n").splitlines():
            ln = ln.strip()
            if ln.startswith("http") and not any(s["url"] == ln for s in self.sources):
                self.sources.append({"url": ln, "state": "未检测"})
                added += 1
        self.refresh_tree()
        if added:
            self.save_sources()
            self.status.set(f"新增 {added} 条，共 {len(self.sources)} 条")

    def edit_source(self):
        i = self._sel_index()
        if i is None:
            return
        new = simpledialog.askstring("编辑订阅地址", "地址:", initialvalue=self.sources[i]["url"],
                                     parent=self)
        if new and new.strip().startswith("http"):
            self.sources[i] = {"url": new.strip(), "state": "未检测"}
            self.refresh_tree()
            self.save_sources()

    def delete_source(self):
        i = self._sel_index()
        if i is None:
            return
        del self.sources[i]
        self.refresh_tree()
        self.save_sources()
        self.status.set(f"已删除，剩余 {len(self.sources)} 条")

    def import_sources(self):
        p = filedialog.askopenfilename(title="导入源清单", filetypes=[("文本", "*.txt"), ("所有文件", "*.*")])
        if not p:
            return
        with open(p, encoding="utf-8", errors="ignore") as f:
            urls = [l.strip() for l in f if l.strip().startswith("http")]
        n = 0
        for u in urls:
            if not any(s["url"] == u for s in self.sources):
                self.sources.append({"url": u, "state": "未检测"})
                n += 1
        self.refresh_tree()
        self.save_sources()
        self.status.set(f"导入 {n} 条，共 {len(self.sources)} 条")

    def _pick_out(self):
        p = filedialog.askdirectory(title="选择输出目录")
        if p:
            self.out_var.set(p)

    def _open_out(self):
        d = self.out_var.get()
        if os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showinfo("提示", "输出目录还不存在，先抓一次")

    # ---------------- 局域网订阅
    def _copy(self, s):
        if not s or s in ("未启动", "（未启动）"):
            return
        self.clipboard_clear()
        self.clipboard_append(s)
        self.status.set("已复制：" + s)

    def _lan_state(self):
        if self.sub_server.running:
            ip, port = local_ips()[0], self.sub_server.port
            self.lan_sub_var.set(f"http://{ip}:{port}/sub")
            self.lan_clash_var.set(f"http://{ip}:{port}/clash")
            self.btn_lan.configure(text="停止服务")
        else:
            self.lan_sub_var.set("未启动")
            self.lan_clash_var.set("未启动")
            self.btn_lan.configure(text="启动服务")

    def _start_lan(self, outdir, port):
        """端口被占就往后顺延，最多试 6 个"""
        for p in range(int(port), int(port) + 6):
            srv = SubServer()
            try:
                srv.start(outdir, p)
            except OSError:
                continue
            self.sub_server = srv
            return p
        return None

    def toggle_lan(self):
        if self.sub_server.running:
            self.sub_server.stop()
            self.log("局域网订阅服务已停止")
            self.status.set("局域网订阅已停止")
            self._lan_state()
            return
        outdir = self.out_var.get().strip() or os.path.join(app_dir(), "output")
        want = self.lan_port_var.get()
        got = self._start_lan(outdir, want)
        if got is None:
            messagebox.showerror("端口不可用",
                                 f"{want}~{want + 5} 都被占用。\n可能是旧窗口还在运行，关掉它或换个端口。")
            return
        if got != want:
            self.log(f"端口 {want} 被占用（可能有旧实例在跑），已改用 {got}")
        self.log(f"局域网订阅服务已启动：0.0.0.0:{got}")
        self.status.set(f"局域网订阅已启动（端口 {got}）")
        self._lan_state()
        missing = (not os.path.exists(os.path.join(outdir, "clash_override.yaml"))
                   or not os.path.exists(os.path.join(outdir, "sub_top.txt")))
        if missing and os.path.exists(os.path.join(outdir, "nodes.json")):
            self.log("订阅文件还没生成，正在后台生成…")
            self._after_crawl(outdir, self.top_var.get())

    def _after_crawl(self, outdir, top):
        """抓完自动生成 ACL4SSR 覆写订阅，并保证服务在跑"""
        def worker():
            try:
                n = build_override_clash(outdir, top, self.log)
                if n:
                    self.log(f"已生成 clash_override.yaml（ACL4SSR 规则 + {n} 个节点）")
                else:
                    self.log("没能生成覆写订阅（节点数据或模板缺失）")
                m = build_lan_sub(outdir, top, self.log)
                if m:
                    self.log(f"已生成 sub_top.txt（{m} 条，供手机端订阅）")
            except Exception as e:
                self.log(f"生成订阅失败：{type(e).__name__}: {e}")
            self.q.put(("lan_ready", outdir))

        threading.Thread(target=worker, daemon=True).start()

    def _lan_ready(self, outdir):
        if not self.sub_server.running:
            got = self._start_lan(outdir, self.lan_port_var.get())
            if got is None:
                self.log("自动启动订阅服务失败（端口都被占用），可手动点「启动服务」")
                self.status.set("订阅服务未启动，可手动点「启动服务」")
                self._lan_state()
                return
            self.log(f"局域网订阅服务已自动启动：0.0.0.0:{got}")
        self.status.set("订阅链接已更新，可直接复制")
        self._lan_state()

    def refresh_override(self):
        def worker():
            try:
                p = fetch_override(self.log, force=True)
                if p:
                    self.log("覆写模板已强制更新")
                q_msg = "模板已更新" if p else "模板更新失败"
            except Exception as e:
                self.log(f"模板更新失败：{e}")
                q_msg = "模板更新失败"
            self.q.put(("status", q_msg))

        threading.Thread(target=worker, daemon=True).start()

    # ---------------- 订阅自检 / 二维码
    def check_sub_health(self):
        """在本机把订阅完整拉一遍：状态码、大小、base64 解码、每行是否能被解析。"""
        if not self.sub_server.running:
            messagebox.showinfo("服务没启动", "先点「启动服务」。")
            return
        ip = local_ips()[0]
        port = self.sub_server.port
        url = f"http://{ip}:{port}/sub"
        self.log(f"\n[自检] 用 v2rayNG 的身份请求 {url} …")

        def worker():
            import urllib.request
            try:
                rq = urllib.request.Request(url, headers={"User-Agent": "v2rayNG/1.10.32"})
                with urllib.request.urlopen(rq, timeout=10) as r:
                    code = r.status
                    body = r.read()
                    ct = r.headers.get("Content-Type")
                self.log(f"[自检] HTTP {code} · {ct} · {len(body)} 字节")
                txt = body.decode("ascii", "replace").strip()
                raw = None
                try:
                    raw = base64.b64decode(txt + "=" * (-len(txt) % 4)).decode("utf-8")
                except Exception:
                    raw = None
                if raw and "://" in raw:
                    lines = [l for l in raw.split("\n") if l.strip()]
                    kinds = {}
                    for l in lines:
                        k = l.split("://")[0]
                        kinds[k] = kinds.get(k, 0) + 1
                    self.log(f"[自检] base64 解码 OK，{len(lines)} 条：{kinds}")
                    msg = (f"HTTP {code}，{len(body)} 字节\n"
                           f"base64 解码正常，共 {len(lines)} 条节点\n"
                           f"协议分布：{kinds}\n\n"
                           f"如果你的手机还是失败，说明请求没到这台电脑"
                           f"（防火墙/不在同一网段/手机开着代理），\n"
                           f"看日志里有没有「[连接] 手机 IP」那一行。")
                else:
                    msg = f"HTTP {code}，{len(body)} 字节，但内容不是有效的 base64 订阅，先点「开始抓取」。"
                self.q.put(("status", f"自检完成：HTTP {code}"))
                messagebox.showinfo("订阅自检", msg)
            except Exception as e:
                self.log(f"[自检] 失败：{type(e).__name__}: {e}")
                messagebox.showerror("订阅自检失败", f"{type(e).__name__}: {e}\n\n"
                                     "服务可能没起来，点「启动服务」看看。")

        threading.Thread(target=worker, daemon=True).start()

    def show_qr(self):
        url = self.lan_sub_var.get()
        if not url or url in ("未启动", "（未启动）"):
            messagebox.showinfo("服务没启动", "先点「启动服务」，拿到订阅地址后再扫码。")
            return
        try:
            import qrcode
        except Exception:
            messagebox.showinfo("缺少组件", "当前环境没有二维码组件，直接手抄地址吧：\n" + url)
            return
        try:
            qr = qrcode.QRCode(border=2, box_size=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(url)
            qr.make(fit=True)
            m = qr.get_matrix()
        except Exception as e:
            messagebox.showerror("生成二维码失败", str(e))
            return
        n = len(m)
        cell = max(3, min(10, 420 // max(1, n)))
        top = tk.Toplevel(self)
        top.title("手机扫码添加订阅")
        c = tk.Canvas(top, width=n * cell, height=n * cell, bg="white",
                      highlightthickness=0)
        c.pack(padx=12, pady=(12, 4))
        for y, row in enumerate(m):
            for x, v in enumerate(row):
                if v:
                    c.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell,
                                       fill="black", width=0)
        tk.Label(top, text=url, font=("Consolas", 9)).pack(pady=(0, 6))
        tk.Label(top, text="v2rayNG → 右上角 + → 扫描二维码", foreground="#666").pack(pady=(0, 10))

    def _on_close(self):
        try:
            self.stop_event.set()
        except Exception:
            pass
        try:
            if self.kernel_runner:
                self.kernel_runner.kill()
        except Exception:
            pass
        try:
            self.sub_server.stop()
        except Exception:
            pass
        self.destroy()

    # ---------------- 消息 pump
    def log(self, s):
        self.q.put(("log", str(s)))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log_box.configure(state="normal")
                    self.log_box.insert("end", msg[1] + "\n")
                    self.log_box.see("end")
                    self.log_box.configure(state="disabled")
                elif kind == "state":
                    _, idx, text, tag = msg
                    if idx < len(self.sources):
                        self.sources[idx]["state"] = text
                        if self.tree.exists(str(idx)):
                            self.tree.item(str(idx), values=(idx + 1, self.sources[idx]["url"], text))
                elif kind == "refresh":
                    self.refresh_tree()
                elif kind == "status":
                    self.status.set(msg[1])
                elif kind == "counter":
                    self.counter_var.set(msg[1])
                elif kind == "kernel_label":
                    self.kernel_label.set(msg[1])
                elif kind == "done":
                    self._done(msg[1])
                elif kind == "busy":
                    self._set_busy(msg[1])
                elif kind == "lan_ready":
                    self._lan_ready(msg[1])
        except queue.Empty:
            pass
        self.after(80, self._poll)

    def _set_busy(self, busy):
        self.busy = busy
        st = "disabled" if busy else "normal"
        self.btn_start.configure(state=st)
        self.btn_kernel_sync.configure(state=st)
        self.btn_kernel_run.configure(state=st)
        self.btn_stop.configure(state="normal" if busy else "disabled")

    # ---------------- 抓取
    def _start_crawl(self):
        if self.busy:
            return
        if not self.sources:
            messagebox.showerror("没有订阅源", "先添加或同步订阅源。")
            return
        self.stop_event.clear()
        self._set_busy(True)
        self.status.set("抓取中…")
        self.log(f"\n=== {time.strftime('%H:%M:%S')} 开始抓取 {len(self.sources)} 个源 ===")
        urls = [s["url"] for s in self.sources]
        outdir = self.out_var.get().strip() or os.path.join(app_dir(), "output")
        threads = self.threads_var.get()
        top = self.top_var.get()
        recursive = self.recursive_var.get()
        verify = bool(self.verify_var.get())
        min_speed = int(self.min_speed_var.get() or 0)
        speed_url = self.speed_var.get().strip() or DEFAULT_SPEED_URL
        vcfg = {
            "concurrent": int(self.kconc_var.get()),
            "batch": int(self.batch_var.get()),
            "target": int(self.target_var.get()),
            "min_speed": min_speed,
            "speed_url": speed_url,
            "timeout_ms": 5000,
        }
        if verify and not os.path.exists(kernel_exe()):
            messagebox.showwarning("还没装检测内核",
                                   "第一次用「自动实测」需要先下载 subs-check 内核（约 55MB）。\n"
                                   "这次先不实测，抓完请点「同步内核」，之后每次抓取都会自动筛掉死节点。")
            verify = False

        def worker():
            try:
                self.q.put(("counter", "抓取中 0/%d · 节点 0" % len(urls)))

                def tick(done, total, okc):
                    self.q.put(("counter", f"TCP预筛 {done}/{total} · 可连 {okc}"))

                def prog(level, done, total):
                    if done % 3 == 0 or done == total:
                        self.q.put(("counter", f"抓取 L{level} {done}/{total}"))

                def stage(done, total, found):
                    self.q.put(("counter", f"内核实测 {done}/{total} · 可用 {found}"))

                st = gather(urls, outdir, threads=threads, top=top,
                            recursive=recursive, log=self.log,
                            stop=self.stop_event, progress=prog,
                            alive_check=False, alive_timeout=5, alive_workers=320,
                            tick=tick, pool_cap=0,
                            verify=verify, verify_cfg=vcfg, stage=stage)
                self.q.put(("counter", f"完成 · 订阅里 {st['final']} 个真实可用节点"))
                for r in st["report"]:
                    if r.get("level") != 1:
                        continue
                    try:
                        idx = urls.index(r["url"])
                    except ValueError:
                        continue
                    if r["status"] == "FAIL":
                        self.q.put(("state", idx, "失败：" + (r.get("msg") or "")[:30], "fail"))
                    elif r["count"] > 0:
                        self.q.put(("state", idx, f"OK {r['kind']} · {r['count']} 节点", "ok"))
                    elif r.get("subs"):
                        self.q.put(("state", idx, f"聚合源 · {r['subs']} 下游", "ok"))
                    else:
                        self.q.put(("state", idx, "空内容", "fail"))
                self.q.put(("done", st))
            except Exception as e:
                self.log(f"出错了: {type(e).__name__}: {e}")
                self.q.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _stop(self):
        self.stop_event.set()
        self.status.set("正在停止…")

    def _done(self, st):
        self._set_busy(False)
        if not st:
            self.status.set("已停止")
            return
        self.status.set(f"完成：订阅里 {st['final']} 个可用节点 | clash.yaml {st['clash']} | {st['cost']:.0f}s")
        self.log(f"\n完成：原始 {st['raw']} → 可用 {st['final']}，clash.yaml {st['clash']}，"
                 f"订阅 {st['uris']} 条（内核实测：{'是' if st.get('verified') else '否'}）")
        self.log(f"类型：{', '.join(f'{k}={v}' for k, v in sorted(st['dist'].items(), key=lambda x: -x[1]))}")
        if not self.no_lan:
            self._after_crawl(self.out_var.get().strip() or os.path.join(app_dir(), "output"),
                              self.top_var.get())

    # ---------------- 同步上游源
    def sync_upstream(self):
        if self.busy:
            return
        self._set_busy(True)
        self.status.set("正在获取上游清单…")

        def worker():
            try:
                data = core.requests.get(PNH_JSON, headers={"User-Agent": core.UA},
                                         timeout=25, verify=not core.INSECURE).json()
                items = data.get("known_repos", [])
                cand = []
                for it in items:
                    u = repo_item_to_url(it)
                    if u:
                        cand.append(u)
                self.log(f"上游清单共 {len(items)} 条，转换出 {len(cand)} 个候选地址，正在验证…")

                ok, bad = [], []
                with core.ThreadPoolExecutor(max_workers=16) as pool:
                    futs = {pool.submit(head_ok, u): u for u in dict.fromkeys(cand)}
                    for fut in core.as_completed(futs):
                        u = futs[fut]
                        if fut.result():
                            ok.append(u)
                            continue
                        alt = u.replace("/main/", "/master/", 1)
                        if alt != u and head_ok(alt):
                            ok.append(alt)
                        else:
                            bad.append(u)
                added = 0
                for u in ok:
                    if not any(s["url"] == u for s in self.sources):
                        self.sources.append({"url": u, "state": "未验证"})
                        added += 1
                self.q.put(("refresh",))
                self.save_sources(quiet=True)
                self.log(f"上游可用 {len(ok)} 条，失效 {len(bad)} 条；新增 {added} 条，当前共 {len(self.sources)} 条")
                self.q.put(("status", f"同步完成：新增 {added} 条，共 {len(self.sources)} 条（可用 {len(ok)}）"))
                for u in bad[:5]:
                    self.log(f"  失效: {u}")
            except Exception as e:
                self.log(f"同步失败: {type(e).__name__}: {e}")
                self.q.put(("status", "同步失败，详见日志"))
            finally:
                self.q.put(("busy", False))

        threading.Thread(target=worker, daemon=True).start()

    # ---------------- 检测源可用性
    def check_sources(self):
        if self.busy:
            return
        self._set_busy(True)
        self.status.set("正在检测源可用性…")
        urls = [s["url"] for s in self.sources]

        def worker():
            try:
                with core.ThreadPoolExecutor(max_workers=12) as pool:
                    futs = {pool.submit(probe_source, u): i for i, u in enumerate(urls)}
                    okc = 0
                    for fut in core.as_completed(futs):
                        i = futs[fut]
                        okk, msg = fut.result()
                        self.sources[i]["ok"] = okk
                        self.q.put(("state", i, msg, "ok" if okk else "fail"))
                        if okk:
                            okc += 1
                    dead = len(urls) - okc
                    tip = f"检测完成：{okc} / {len(urls)} 个源可用"
                    if dead:
                        tip += f"，{dead} 个失败可点「删除失败源」"
                    self.q.put(("status", tip))
            except Exception as e:
                self.log(f"检测出错: {e}")
            finally:
                self.q.put(("busy", False))

        threading.Thread(target=worker, daemon=True).start()

    def remove_dead_sources(self):
        dead = [s for s in self.sources if s.get("ok") is False]
        if not dead:
            messagebox.showinfo("没有失败项", "先点「检测源可用性」，失败的源会被标记出来。")
            return
        preview = "\n".join("· " + s["url"][:64] for s in dead[:8])
        if len(dead) > 8:
            preview += "\n…"
        if not messagebox.askyesno("删除失败源",
                                  f"检测出 {len(dead)} 个不可用源：\n{preview}\n\n确认从清单删除？"):
            return
        self.sources = [s for s in self.sources if s.get("ok") is not False]
        self.refresh_tree()
        self.save_sources()
        self.log(f"已删除 {len(dead)} 个失败源，剩余 {len(self.sources)} 个")
        self.status.set(f"已删除 {len(dead)} 个失败源，剩余 {len(self.sources)} 个")

    def dedup_sources(self):
        seen, keep = set(), []
        for s in self.sources:
            if s["url"] not in seen:
                seen.add(s["url"])
                keep.append(s)
        removed = len(self.sources) - len(keep)
        if removed:
            self.sources = keep
            self.refresh_tree()
            self.save_sources()
        messagebox.showinfo("去重完成", f"移除 {removed} 个重复行。")

    # ---------------- 内核
    def _refresh_kernel_label(self, tag=None):
        ver = tag or local_kernel_version()
        self.kernel_label.set(f"内核：subs-check {ver}" if ver else "内核：未安装")

    def sync_kernel(self):
        if self.busy:
            return
        self._set_busy(True)
        self.status.set("正在检查内核版本…")

        def worker():
            try:
                tag, url, size, name = latest_kernel_asset()
                cur = local_kernel_version()
                if cur == tag and os.path.exists(kernel_exe()):
                    self.log(f"内核已是最新：{tag}")
                    self.q.put(("status", f"内核已是最新：{tag}"))
                    return
                self.log(f"发现新内核 {tag}（当前 {cur or '无'}）")

                def prog(got, total):
                    pct = int(got * 100 / total)
                    if pct % 5 == 0:
                        self.q.put(("status", f"下载内核 {tag} … {pct}%（{got/1048576:.0f}/{total/1048576:.0f} MB）"))

                install_kernel(tag, url, size, self.log, prog)
                self.q.put(("kernel_label", f"内核：subs-check {tag}"))
                self.q.put(("status", f"内核已更新：{tag}"))
                self.log(f"内核安装完成：{kernel_exe()}")
            except Exception as e:
                self.log(f"内核同步失败: {type(e).__name__}: {e}")
                self.q.put(("status", "内核同步失败，详见日志"))
            finally:
                self.q.put(("busy", False))

        threading.Thread(target=worker, daemon=True).start()

    def run_kernel(self):
        """对现有 nodes.json 再实测一遍：只留真能跑通的，并重写订阅文件。"""
        if self.busy:
            return
        if not os.path.exists(kernel_exe()):
            messagebox.showerror("内核未安装", "先点「同步内核」下载 subs-check。")
            return
        base_out = self.out_var.get().strip() or os.path.join(app_dir(), "output")
        nodes_path = os.path.join(base_out, "nodes.json")
        if not os.path.exists(nodes_path):
            messagebox.showerror("缺少节点数据", "先点「开始抓取」生成 output/nodes.json，再检测。")
            return

        limit = self.check_n_var.get()
        speed_url = self.speed_var.get().strip() or DEFAULT_SPEED_URL
        min_speed = self.min_speed_var.get()
        self.stop_event.clear()
        self._set_busy(True)
        self.status.set("内核检测中…")
        self.log(f"\n=== {time.strftime('%H:%M:%S')} 内核检测（最多 {limit} 个节点）===")

        def worker():
            try:
                with open(nodes_path, encoding="utf-8") as f:
                    nodes = json.load(f)
                pick = nodes[:limit]
                self.log(f"待检测节点 {len(pick)} 个")

                def stage(done, total, found):
                    self.q.put(("counter", f"内核实测 {done}/{total} · 可用 {found}"))

                checker = KernelChecker(log=self.log, stop=self.stop_event,
                                        concurrent=int(self.kconc_var.get()),
                                        timeout_ms=5000, min_speed=int(min_speed),
                                        speed_url=speed_url,
                                        batch=max(200, int(self.batch_var.get())),
                                        target=0, on_progress=stage)
                self.kernel_runner = checker
                found = checker.check(pick)
                self.kernel_runner = None
                self.log(f"内核检测完成：{len(pick)} 个候选 → 可用 {len(found)} 个")

                # 把实测结果覆盖回 nodes.json，并重写订阅文件
                uri_of = {}
                for n in pick:
                    uri_of.setdefault(core.fingerprint(n), n.get("_uri") or core.to_uri(n))
                out_nodes = []
                for v in found:
                    fp = core.fingerprint(v)
                    v["_uri"] = uri_of.get(fp) or core.to_uri(v)
                    if not v["_uri"]:
                        continue
                    out_nodes.append(v)
                os.makedirs(base_out, exist_ok=True)
                with open(nodes_path, "w", encoding="utf-8") as f:
                    json.dump(out_nodes, f, ensure_ascii=False, indent=2)
                core.yaml.safe_dump(
                    {"proxies": [{k: v for k, v in n.items() if not str(k).startswith("_")}
                                 for n in out_nodes]},
                    open(os.path.join(base_out, "kernel_all.yaml"), "w", encoding="utf-8"),
                    allow_unicode=True, sort_keys=False)
                n1 = build_override_clash(base_out, self.top_var.get(), self.log)
                n2 = build_lan_sub(base_out, self.top_var.get(), self.log)
                self.log(f"订阅文件已按实测结果重写：clash_override {n1} 个节点，文本订阅 {n2} 条")
                self.q.put(("status", f"内核检测完成：可用 {len(out_nodes)} 个节点，订阅已更新"))
            except Exception as e:
                self.log(f"内核检测出错: {type(e).__name__}: {e}")
                self.q.put(("status", "内核检测出错，详见日志"))
            finally:
                self.kernel_runner = None
                self.q.put(("busy", False))

        threading.Thread(target=worker, daemon=True).start()


# ------------------------------------------------------------------ 命令行
def selftest(verify=False):
    d = app_dir()
    src = os.path.join(d, "sources.txt")
    if not os.path.exists(src):
        dft = os.path.join(res_dir(), "sources.txt")
        if os.path.exists(dft) and os.path.abspath(dft) != os.path.abspath(src):
            import shutil
            shutil.copyfile(dft, src)
    logf = open(os.path.join(d, "selftest.log"), "w", encoding="utf-8")

    def log(s):
        try:
            print(s)
        except Exception:
            pass
        logf.write(str(s) + "\n")
        logf.flush()

    if not os.path.exists(src):
        log("FAIL: 找不到 sources.txt")
        return 1
    with open(src, encoding="utf-8", errors="ignore") as f:
        urls = [l.strip() for l in f if l.strip().startswith("http")][:5]
    log(f"自检：抓取 {len(urls)} 个源")
    try:
        od = os.path.join(d, "_selftest")
        vcfg = None
        if verify:
            vcfg = dict(concurrent=60, batch=100, target=3, min_speed=0, speed_url="")
        st = gather(urls, od, threads=8, top=50, recursive=False, log=log,
                    alive_check=False, verify=verify, verify_cfg=vcfg)
        log(f"OK 去重 {st['final']} 节点，耗时 {st['cost']:.1f}s")

        log("自检：生成局域网订阅文件")
        log(f"覆写订阅节点数 {build_override_clash(od, 50, log)}")
        log(f"文本订阅节点数 {build_lan_sub(od, 50, log)}")

        log("自检：启动局域网服务并回环请求")
        import urllib.request
        srv = SubServer()
        srv.start(od, 0)
        okc = 0
        for p in ("/", "/sub", "/clash", "/raw.yaml"):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}{p}", timeout=10) as r:
                    log(f"  {p} -> {r.status}, {len(r.read())} 字节")
                    okc += 1
            except Exception as e:
                log(f"  {p} -> FAIL {type(e).__name__}: {e}")
        srv.stop()
        if okc < 3 or st["final"] <= 0:
            return 2
        return 0
    except Exception as e:
        log(f"FAIL {type(e).__name__}: {e}")
        return 1
    finally:
        logf.close()


_MUTEX = None


def ensure_single_instance():
    """同一个 exe 只允许开一个窗口。

    开两个的后果很隐蔽：旧窗口占着 8899，新窗口自动跳到 8900，手机上填的还是 8899，
    于是连到旧窗口、拿旧内容，而新窗口日志里一条请求都看不到。
    """
    global _MUTEX
    if os.name != "nt":
        return True
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _MUTEX = k32.CreateMutexW(None, False, "Local\\NodePoolGrabber_SingleInstance_v2")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            u32 = ctypes.windll.user32
            hwnd = u32.FindWindowW(None, "chieskypool")
            if hwnd:
                u32.ShowWindow(hwnd, 9)
                u32.SetForegroundWindow(hwnd)
            else:
                messagebox.showinfo(
                    "程序已经在运行",
                    "「chieskypool」已经开着一个窗口了（可能在任务栏里）。\n\n"
                    "请切到那个窗口，不要再开第二个：\n"
                    "两个窗口会抢端口，手机订阅会连到旧的那个上去。")
            return False
    except Exception:
        pass
    return True


def main():
    # 高 DPI 屏上避免界面被放大溢出
    if os.name == "nt":
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    if "--selftest" in sys.argv:
        sys.exit(selftest("--verify" in sys.argv))
    if not ensure_single_instance():
        sys.exit(0)
    App(auto="--auto" in sys.argv).mainloop()


if __name__ == "__main__":
    main()
