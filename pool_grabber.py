#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pool_grabber.py —— GitHub 开源节点池抓取 / 解析 / 去重 / 输出工具

用法:
    python pool_grabber.py                          # 用同目录 sources.txt
    python pool_grabber.py --sources sources.txt --outdir output
    python pool_grabber.py --test                   # 额外做 TCP 连通性/延迟检测
    python pool_grabber.py --test-only               # 只保留测速通过的节点

输出:
    output/clash.yaml   可直接导入 Clash Verge / Mihomo / FlClash
    output/sub.txt      base64 通用订阅（v2rayN / Shadowrocket / NekoBox）
    output/nodes.json   结构化节点数据
    output/report.txt   每个源的抓取结果
"""

import argparse
import base64
import json
import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, parse_qs, unquote

import requests
import yaml

# 本机如存在 HTTPS 拦截（代理/安全软件），用 Windows 系统证书库校验，避免
# "unable to get local issuer certificate"。未安装 truststore 时静默跳过。
try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

INSECURE = False

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

UA = "clash-verge/v2.0.8"
GH_PROXIES = ["https://ghfast.top/", "https://gh-proxy.com/", "https://ghproxy.net/"]
SCHEME_RE = re.compile(r"(?:vmess|vless|trojan|ssr|ss|hysteria2|hy2|hysteria|tuic|http|https|socks5)://", re.I)
SUPPORTED = {"ss", "ssr", "vmess", "vless", "trojan", "hysteria", "hysteria2", "tuic", "http", "socks5"}
SUB_RE = re.compile(r"https?://(?:raw\.githubusercontent\.com|github\.com|cdn\.jsdelivr\.net)/[^\s\"'`<>，,)（）]+")


def to_raw(url):
    """把 github.com/raw、jsdelivr 地址统一成 raw.githubusercontent.com"""
    u = url.strip().rstrip(",;）)").split(",")[0]
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/raw/(?:refs/heads/)?([^/]+)/(.+)", u)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(4)}"
    m = re.match(r"https://cdn\.jsdelivr\.net/gh/([^/]+)/([^/]+)@([^/]+)/(.+)", u)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(4)}"
    if u.startswith("https://raw.githubusercontent.com/"):
        return u
    return None



# ---------------------------------------------------------------- 基础工具
def b64d(text):
    """宽松 base64 解码，失败返回 None"""
    if not text:
        return None
    s = re.sub(r"\s+", "", text)
    s = s.replace("-", "+").replace("_", "/")
    s = s.split("=")[0]
    s += "=" * (-len(s) % 4)
    try:
        return base64.b64decode(s).decode("utf-8", "ignore")
    except Exception:
        return None


def b64e(text):
    return base64.b64encode(text.encode("utf-8", "ignore")).decode()


def first(q, key, default=""):
    v = q.get(key)
    return v[0] if v else default


def clean_host(h):
    h = (h or "").strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def parse_hostport(hp):
    """'1.2.3.4:443' / '[::1]:443' -> (host, port)"""
    hp = hp.strip()
    if hp.startswith("["):
        try:
            h, p = hp[1:].split("]:", 1)
            return clean_host(h), int(p)
        except Exception:
            return None
    if hp.count(":") == 1:
        h, p = hp.rsplit(":", 1)
        try:
            return clean_host(h), int(p)
        except Exception:
            return None
    return None


# ---------------------------------------------------------------- 链接解析
def parse_vmess(uri):
    txt = b64d(uri[8:])
    if not txt:
        return None
    try:
        j = json.loads(txt)
    except Exception:
        return None
    try:
        server = clean_host(str(j.get("add", "")))
        port = int(str(j.get("port", "0")))
        uuid = str(j.get("id", "")).strip()
    except Exception:
        return None
    if not server or not port or not uuid:
        return None
    name = str(j.get("ps", "") or "")
    net = str(j.get("net", "tcp") or "tcp").lower()
    tls = str(j.get("tls", "") or "").lower()
    host = str(j.get("host", "") or "")
    path = str(j.get("path", "") or "")
    sni = str(j.get("sni", "") or "") or host or server
    try:
        aid = int(str(j.get("aid", "0") or 0))
    except Exception:
        aid = 0
    p = {"name": name or f"{server}:{port}", "type": "vmess", "server": server, "port": port,
         "uuid": uuid, "alterId": aid, "cipher": "auto", "udp": True}
    if tls in ("tls", "reality", "true", "1", "xtls"):
        p["tls"] = True
        p["servername"] = sni
        p["skip-cert-verify"] = True
    if net == "ws":
        p["network"] = "ws"
        p["ws-opts"] = {"path": path or "/"}
        if host:
            p["ws-opts"]["headers"] = {"Host": host}
    elif net == "grpc":
        p["network"] = "grpc"
        p["grpc-opts"] = {"grpc-service-name": path or ""}
    elif net in ("h2", "http"):
        p["network"] = "http"
        p["http-opts"] = {"path": [path or "/"]}
    elif net in ("tcp", "raw"):
        p["network"] = "tcp"
        if host and host not in ("", server):
            p["http-opts"] = {"headers": {"Host": [host]}, "path": [path or "/"]}
    return p


def _parse_standard(uri, scheme):
    """vless / trojan / hysteria2 / tuic / http / socks5"""
    try:
        u = urlparse(uri)
        server = clean_host(u.hostname or "")
        port = u.port
    except Exception:
        return None
    if not server or not port:
        return None
    name = unquote(u.fragment or "")
    q = parse_qs(u.query)
    if not name:
        name = f"{server}:{port}"

    if scheme == "vless":
        uuid = unquote(u.username or "")
        if not uuid:
            return None
        sec = first(q, "security", "none").lower()
        p = {"name": name, "type": "vless", "server": server, "port": port, "uuid": uuid,
             "udp": True, "tls": sec in ("tls", "reality", "xtls"), "client-fingerprint": "chrome"}
        if sec in ("tls", "reality", "xtls"):
            p["servername"] = first(q, "sni", first(q, "host", server))
            p["skip-cert-verify"] = True
        if first(q, "flow"):
            p["flow"] = first(q, "flow")
        if sec == "reality":
            pbk = first(q, "pbk")
            if pbk:
                p["reality-opts"] = {"public-key": pbk, "short-id": first(q, "sid")}
        net = first(q, "type", "tcp").lower()
        if net == "ws":
            p["network"] = "ws"
            p["ws-opts"] = {"path": unquote(first(q, "path", "/")) or "/"}
            h = first(q, "host")
            if h:
                p["ws-opts"]["headers"] = {"Host": h}
        elif net == "grpc":
            p["network"] = "grpc"
            p["grpc-opts"] = {"grpc-service-name": unquote(first(q, "serviceName", ""))}
        elif net in ("h2", "http"):
            p["network"] = "http"
            p["http-opts"] = {"path": [unquote(first(q, "path", "/")) or "/"]}
        else:
            p["network"] = "tcp"
        return p

    if scheme == "trojan":
        pwd = unquote(u.username or "")
        if not pwd:
            return None
        p = {"name": name, "type": "trojan", "server": server, "port": port, "password": pwd,
             "udp": True, "skip-cert-verify": True}
        p["sni"] = first(q, "sni", first(q, "peer", server))
        net = first(q, "type", "tcp").lower()
        if net == "ws":
            p["network"] = "ws"
            p["ws-opts"] = {"path": unquote(first(q, "path", "/")) or "/"}
            h = first(q, "host")
            if h:
                p["ws-opts"]["headers"] = {"Host": h}
        elif net == "grpc":
            p["network"] = "grpc"
            p["grpc-opts"] = {"grpc-service-name": unquote(first(q, "serviceName", ""))}
        return p

    if scheme in ("hysteria2", "hy2"):
        pwd = unquote(u.username or "")
        p = {"name": name, "type": "hysteria2", "server": server, "port": port,
             "password": pwd, "sni": first(q, "sni", server), "skip-cert-verify": True}
        if first(q, "obfs"):
            p["obfs"] = first(q, "obfs")
            p["obfs-password"] = first(q, "obfs-password")
        return p

    if scheme == "hysteria":
        p = {"name": name, "type": "hysteria", "server": server, "port": port, "protocol": "udp",
             "auth-str": first(q, "auth", unquote(u.username or "")),
             "sni": first(q, "sni", server), "skip-cert-verify": True,
             "up": first(q, "upmbps", "50"), "down": first(q, "downmbps", "100")}
        return p

    if scheme == "tuic":
        uuid = unquote(u.username or "")
        pwd = unquote(u.password or "")
        p = {"name": name, "type": "tuic", "server": server, "port": port, "uuid": uuid,
             "password": pwd, "sni": first(q, "sni", server), "skip-cert-verify": True,
             "alpn": [x for x in first(q, "alpn", "h3").split(",") if x]}
        p["congestion-controller"] = first(q, "congestion_control", "bbr")
        return p

    if scheme in ("http", "https", "socks5"):
        p = {"name": name, "type": "http" if scheme.startswith("http") else "socks5",
             "server": server, "port": port}
        if u.username:
            p["username"] = unquote(u.username)
        if u.password:
            p["password"] = unquote(u.password)
        if scheme == "https":
            p["tls"] = True
            p["skip-cert-verify"] = True
        return p

    return None


def parse_ss(uri):
    rest = uri[5:]
    name = ""
    if "#" in rest:
        rest, name = rest.split("#", 1)
        name = unquote(name)
    if "?" in rest:
        rest = rest.split("?", 1)[0]
    rest = rest.rstrip("/")

    method = pwd = host = port = None
    if "@" in rest:
        userinfo, hp = rest.rsplit("@", 1)
        ui = unquote(userinfo)
        if ":" not in ui:
            ui = b64d(userinfo) or ""
        if ":" not in ui:
            return None
        method, pwd = ui.split(":", 1)
        hp_parsed = parse_hostport(hp)
        if not hp_parsed:
            return None
        host, port = hp_parsed
    else:
        dec = b64d(rest)
        if not dec:
            return None
        m = re.match(r"(.+?):(.+)@(.+)", dec)
        if not m:
            return None
        method, pwd, hp = m.groups()
        hp_parsed = parse_hostport(hp)
        if not hp_parsed:
            return None
        host, port = hp_parsed

    if not method or not host:
        return None
    return {"name": name or f"{host}:{port}", "type": "ss", "server": host, "port": int(port),
            "cipher": method.strip(), "password": pwd, "udp": True}


def parse_ssr(uri):
    txt = b64d(uri[6:])
    if not txt or ":" not in txt:
        return None
    main, _, params = txt.partition("/?")
    parts = main.split(":")
    if len(parts) < 6:
        return None
    host, port, protocol, method, obfs, pwd_b64 = parts[-6], parts[-5], parts[-4], parts[-3], parts[-2], parts[-1]
    q = parse_qs(params)
    pwd = b64d(pwd_b64) or pwd_b64
    remark = b64d(first(q, "remarks")) or f"{host}:{port}"
    try:
        port = int(port)
    except Exception:
        return None
    return {"name": remark, "type": "ssr", "server": clean_host(host), "port": port,
            "cipher": method, "password": pwd, "protocol": protocol, "obfs": obfs,
            "protocol-param": b64d(first(q, "protoparam")) or "",
            "obfs-param": b64d(first(q, "obfsparam")) or "", "udp": True}


def parse_uri(uri):
    uri = uri.strip().strip(",;\"'")
    low = uri.lower()
    if low.startswith("vmess://"):
        return parse_vmess(uri)
    if low.startswith("vless://"):
        return _parse_standard(uri, "vless")
    if low.startswith("trojan://"):
        return _parse_standard(uri, "trojan")
    if low.startswith("ss://"):
        return parse_ss(uri)
    if low.startswith("ssr://"):
        return parse_ssr(uri)
    if low.startswith("hysteria2://") or low.startswith("hy2://"):
        return _parse_standard(uri, "hysteria2")
    if low.startswith("hysteria://"):
        return _parse_standard(uri, "hysteria")
    if low.startswith("tuic://"):
        return _parse_standard(uri, "tuic")
    if low.startswith("http://") or low.startswith("https://") or low.startswith("socks5://"):
        return _parse_standard(uri, low.split("://")[0])
    return None


# ---------------------------------------------------------------- Clash 结构归一化
def norm_clash(p):
    if not isinstance(p, dict):
        return None
    t = str(p.get("type", "")).lower().strip()
    if t == "hy2":
        t = "hysteria2"
    if t not in SUPPORTED:
        return None
    server = clean_host(str(p.get("server", "")))
    try:
        port = int(p.get("port"))
    except Exception:
        return None
    if not server or not 0 < port < 65536:
        return None
    if t in ("vmess", "vless", "tuic") and not p.get("uuid"):
        return None
    if t == "trojan" and not p.get("password"):
        return None
    if t == "ss" and not (p.get("cipher") and p.get("password")):
        return None
    out = dict(p)
    out["type"] = t
    out["server"] = server
    out["port"] = port
    if not out.get("name"):
        out["name"] = f"{server}:{port}"
    out["name"] = str(out["name"]).strip()
    return out


def find_proxies(data, depth=0):
    if depth > 4 or not isinstance(data, dict):
        return None
    if isinstance(data.get("proxies"), list):
        return data["proxies"]
    for v in data.values():
        r = find_proxies(v, depth + 1)
        if r:
            return r
    return None


# ---------------------------------------------------------------- 内容识别
def detect_and_parse(text):
    """返回 (kind, nodes, uris, sub_urls)"""
    text = text.lstrip("\ufeff")
    subs = []
    for u in SUB_RE.findall(text):
        r = to_raw(u)
        if r:
            subs.append(r)

    # 1. Clash / 订阅 yaml
    if "proxies:" in text or text.lstrip().startswith("proxies"):
        try:
            data = yaml.safe_load(text)
            proxies = find_proxies(data)
            if proxies is not None:
                nodes = [n for n in (norm_clash(p) for p in proxies) if n]
                return "clash", nodes, [], subs
        except Exception:
            pass

    # 2. base64 订阅
    if not SCHEME_RE.search(text[:2000]):
        dec = b64d(text)
        if dec and SCHEME_RE.search(dec):
            text = dec
            kind = "base64"
        else:
            kind = "text"
    else:
        kind = "text"

    # 3. 明文链接列表 / README 混排
    raw = re.split(r"[\s\"'`<>，,]+", text)
    found = [x.strip() for x in raw if x.strip().lower().startswith(
        ("vmess://", "vless://", "trojan://", "ss://", "ssr://", "hysteria2://", "hy2://",
         "hysteria://", "tuic://", "socks5://", "https://", "http://"))]
    found = [x for x in found if SCHEME_RE.match(x)]
    nodes = []
    good_uris = []
    for u in found:
        p = parse_uri(u)
        if p:
            nodes.append(p)
            good_uris.append(u)
    return kind, nodes, good_uris, subs



# ---------------------------------------------------------------- 去重
def fingerprint(p):
    t = p["type"]
    key = f"{t}|{p['server']}|{p['port']}"
    if t in ("vmess", "vless", "tuic"):
        key += "|" + str(p.get("uuid", ""))
    if t in ("ss", "trojan", "hysteria", "hysteria2", "tuic"):
        key += "|" + str(p.get("cipher", "")) + "|" + str(p.get("password", ""))
    if t == "ss":
        key += "|" + str(p.get("cipher", ""))
    return key.lower()


# ---------------------------------------------------------------- 反向生成订阅链接
def _q(v):
    return requests.utils.quote(str(v), safe="")


def _net(p):
    net = (p.get("network") or "tcp").lower()
    if net in ("gun",):
        net = "grpc"
    if net in ("http", "h2"):
        net = "h2"
    return net


def _ws_of(p):
    ws = p.get("ws-opts") or {}
    host = ((ws.get("headers") or {}) or {}).get("Host") or ""
    if isinstance(host, list):
        host = host[0] if host else ""
    return (ws.get("path") or "/"), host


def to_uri(p):
    """Clash 节点对象 -> 分享链接。reality / ws / grpc / h2 / ss-plugin 参数都要原样带上，
    否则链接虽然长得像对的，客户端连上去必然握手失败（免费节点里 reality 占比很高）。"""
    t = (p.get("type") or "").lower()
    if t == "hy2":
        t = "hysteria2"
    name = p.get("name", "") or f"{p['server']}:{p['port']}"
    # fragment 只转义会破坏 URL 结构的字符，中文/emoji 原样保留，客户端显示更友好
    qname = (name.replace("%", "%25").replace("#", "%23")
             .replace("\n", "").replace("\r", "").replace(" ", "%20"))
    host = f"[{p['server']}]" if ":" in p['server'] else p['server']
    hp = f"{host}:{p['port']}"
    net = _net(p)
    ws_path, ws_host = _ws_of(p)
    real = p.get("reality-opts") or {}
    sni = p.get("servername") or p.get("sni") or ""
    fp = p.get("client-fingerprint") or real.get("fingerprint") or ""

    def sec_params():
        """vless/trojan 共用的 TLS 参数"""
        out = []
        if real.get("public-key"):
            out += ["security=reality", "pbk=" + _q(real["public-key"])]
            if real.get("short-id"):
                out.append("sid=" + _q(real["short-id"]))
            if real.get("fingerprint"):
                out.append("fp=" + _q(real["fingerprint"]))
        else:
            out.append("security=" + ("tls" if p.get("tls") else "none"))
        if sni:
            out.append("sni=" + _q(sni))
        if fp and not real.get("fingerprint"):
            out.append("fp=" + _q(fp))
        if p.get("alpn"):
            alpn = p["alpn"]
            out.append("alpn=" + _q(",".join(alpn) if isinstance(alpn, list) else alpn))
        if p.get("skip-cert-verify"):
            out.append("allowInsecure=1")
        return out

    def trans_params():
        """传输层参数"""
        out = ["type=" + (net if net in ("tcp", "ws", "grpc", "h2", "http") else "tcp")]
        if net == "ws":
            out.append("path=" + _q(ws_path or "/"))
            if ws_host:
                out.append("host=" + _q(ws_host))
        elif net == "grpc":
            g = (p.get("grpc-opts") or {}).get("grpc-service-name") or ""
            if g:
                out.append("serviceName=" + _q(g))
        elif net == "h2":
            h2 = (p.get("h2-opts") or p.get("http-opts") or {})
            path = h2.get("path") or "/"
            if isinstance(path, list):
                path = path[0] if path else "/"
            out.append("path=" + _q(path))
            hosts = h2.get("host") or ((h2.get("headers") or {}).get("Host") if isinstance(h2.get("headers"), dict) else "")
            if isinstance(hosts, list):
                hosts = hosts[0] if hosts else ""
            if hosts:
                out.append("host=" + _q(hosts))
        return out

    if t == "vmess":
        j = {"v": "2", "ps": name, "add": p["server"], "port": str(p["port"]),
             "id": p.get("uuid", ""), "aid": str(p.get("alterId", 0) or 0),
             "scy": p.get("cipher", "auto") if p.get("cipher") != "auto" else "auto",
             "net": net, "type": "none",
             "host": ws_host or sni, "path": ws_path,
             "tls": "tls" if p.get("tls") else "",
             "sni": sni, "fp": fp or ""}
        return "vmess://" + b64e(json.dumps(j, ensure_ascii=False))

    if t == "vless":
        params = ["encryption=none"] + trans_params() + sec_params()
        if p.get("flow"):
            params.append("flow=" + _q(p["flow"]))
        return f"vless://{p.get('uuid','')}@{hp}?{'&'.join(params)}#{qname}"

    if t == "trojan":
        params = trans_params() + sec_params()
        pwd = _q(p.get("password", ""))
        return f"trojan://{pwd}@{hp}{('?' + '&'.join(params)) if params else ''}#{qname}"

    if t == "ss":
        uinfo = b64e(f"{p.get('cipher','')}:{p.get('password','')}").rstrip("=")
        extra = []
        plug = p.get("plugin")
        if plug:
            opts = p.get("plugin-opts") or {}
            if plug == "obfs":
                ps = f"obfs-local;obfs={opts.get('mode','http')};obfs-host={opts.get('host','')}"
            elif plug == "v2ray-plugin":
                ps = f"v2ray-plugin;mode={opts.get('mode','websocket')}"
                if opts.get("tls"):
                    ps += ";tls"
                if opts.get("host"):
                    ps += f";host={opts['host']}"
                if opts.get("path"):
                    ps += f";path={opts['path']}"
            else:
                ps = plug
            extra.append("plugin=" + _q(ps))
        qs = ("?" + "&".join(extra)) if extra else ""
        return f"ss://{uinfo}@{hp}{qs}#{qname}"

    if t == "hysteria2":
        params = []
        if sni:
            params.append("sni=" + _q(sni))
        if p.get("obfs"):
            params.append("obfs=" + _q(p["obfs"]))
            if p.get("obfs-password"):
                params.append("obfs-password=" + _q(p["obfs-password"]))
        if p.get("skip-cert-verify"):
            params.append("insecure=1")
        qs = ("?" + "&".join(params)) if params else ""
        return f"hysteria2://{_q(p.get('password',''))}@{hp}{qs}#{qname}"

    if t == "tuic":
        params = []
        if sni:
            params.append("sni=" + _q(sni))
        if p.get("congestion-controller"):
            params.append("congestion_control=" + _q(p["congestion-controller"]))
        if p.get("alpn"):
            alpn = p["alpn"]
            params.append("alpn=" + _q(",".join(alpn) if isinstance(alpn, list) else alpn))
        if p.get("skip-cert-verify"):
            params.append("allow_insecure=1")
        qs = ("?" + "&".join(params)) if params else ""
        return f"tuic://{p.get('uuid','')}:{_q(p.get('password',''))}@{hp}{qs}#{qname}"

    if t in ("http", "socks5"):
        cred = ""
        un = p.get("username")
        pw = p.get("password")
        if un:
            cred = _q(un)
            if pw:
                cred += ":" + _q(pw)
            cred += "@"
        scheme = "socks" if t == "socks5" else t
        return f"{scheme}://{cred}{hp}#{qname}"

    return None


# ---------------------------------------------------------------- 网络
def fetch(url, timeout=15, retries=2):
    last = ""
    for i in range(retries + 1):
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept": "*/*"},
                             timeout=timeout, verify=not INSECURE)
            if r.status_code == 200:
                return r.text, None
            last = f"HTTP {r.status_code}"
        except Exception as e:
            last = type(e).__name__ + ": " + str(e)[:100]
        if i < retries:
            time.sleep(1.2)
    # GitHub 链接直连全失败，走公开代理兜底
    if url.startswith("http") and ("githubusercontent.com" in url or "github.com" in url):
        for px in GH_PROXIES:
            try:
                r = requests.get(px + url, headers={"User-Agent": UA, "Accept": "*/*"},
                                 timeout=timeout, verify=not INSECURE)
                if r.status_code == 200:
                    return r.text, None
                last = f"代理 {px} HTTP {r.status_code}"
            except Exception as e:
                last = f"代理 {px} {type(e).__name__}"
    return None, last



def tcp_latency(server, port, timeout=3.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        s.connect((server, int(port)))
        return int((time.perf_counter() - t0) * 1000)
    except Exception:
        return None
    finally:
        s.close()


# ---------------------------------------------------------------- 输出
def dump_clash(nodes, path, top=200):
    proxies = []
    for n in nodes[:top]:
        d = {k: v for k, v in n.items() if not str(k).startswith("_")}
        proxies.append(d)
    names = [p["name"] for p in proxies]
    cfg = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "external-controller": "127.0.0.1:9090",
        "dns": {
            "enable": True,
            "ipv6": False,
            "nameserver": ["223.5.5.5", "119.29.29.29"],
        },
        "proxies": proxies,
        "proxy-groups": [
            {"name": "自动选择", "type": "url-test", "url": "http://www.gstatic.com/generate_204",
             "interval": 300, "tolerance": 50, "proxies": names},
            {"name": "PROXY", "type": "select", "proxies": ["自动选择", "DIRECT"] + names[:30]},
        ],
        "rules": ["GEOIP,CN,DIRECT", "MATCH,PROXY"],
    }
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    return len(proxies)


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--sources", default=os.path.join(here, "sources.txt"))
    ap.add_argument("--outdir", default=os.path.join(here, "output"))
    ap.add_argument("--threads", type=int, default=16, help="下载并发")
    ap.add_argument("--timeout", type=int, default=15, help="单源超时秒")
    ap.add_argument("--test", action="store_true", help="TCP 连通性测速")
    ap.add_argument("--test-threads", type=int, default=120)
    ap.add_argument("--test-only", action="store_true", help="只保留测速通过的")
    ap.add_argument("--top", type=int, default=200, help="clash.yaml 最多写入节点数")
    ap.add_argument("--insecure", action="store_true", help="跳过证书校验（本机证书异常时兜底）")
    args = ap.parse_args()

    global INSECURE
    INSECURE = args.insecure
    if INSECURE:
        import urllib3
        urllib3.disable_warnings()
        print("警告: 已关闭 TLS 证书校验")

    if not os.path.exists(args.sources):
        print("找不到源文件:", args.sources)
        sys.exit(1)
    with open(args.sources, "r", encoding="utf-8", errors="ignore") as f:
        sources = [ln.strip() for ln in f if ln.strip().startswith("http")]
    print(f"共 {len(sources)} 个源，开始抓取（并发 {args.threads}）...\n")

    results, report = [], []
    t_start = time.time()

    def crawl(urls, level=1):
        got_nodes, got_subs = [], []
        with ThreadPoolExecutor(max_workers=args.threads) as pool:
            futs = {pool.submit(fetch, u, args.timeout): u for u in urls}
            for fut in as_completed(futs):
                url = futs[fut]
                text, err = fut.result()
                if err or not text:
                    report.append({"url": url, "status": "FAIL", "kind": "-", "count": 0,
                                   "msg": err or "empty", "level": level})
                    print(f"[失败] {url}\n        {err}")
                    continue
                try:
                    kind, nodes, uris, subs = detect_and_parse(text)
                except Exception as e:
                    report.append({"url": url, "status": "PARSE-ERR", "kind": "-", "count": 0,
                                   "msg": str(e)[:80], "level": level})
                    print(f"[解析失败] {url}  {e}")
                    continue
                for n in nodes:
                    n["_src"] = url
                got_nodes.extend(nodes)
                got_subs.extend(subs)
                report.append({"url": url, "status": "OK", "kind": kind, "count": len(nodes),
                               "bytes": len(text), "uris": uris, "subs": len(subs), "level": level})
                tag = "OK" if nodes else ("子源" if subs else "空")
                print(f"[{tag:4s}] L{level} {kind:6s} {len(nodes):5d} 节点"
                      f"{f' / {len(subs)} 子源' if subs and not nodes else ''}  {url}")
        return got_nodes, got_subs

    nodes_l1, subs = crawl(sources, 1)
    results.extend(nodes_l1)

    # 第二层：聚合器里往往放的是下游订阅地址
    known = set(sources)
    extra = [s for s in dict.fromkeys(subs) if s not in known]
    if extra:
        print(f"\n展开下游订阅 {len(extra)} 个（深度 1）...")
        nodes_l2, _ = crawl(extra[:300], 2)
        results.extend(nodes_l2)


    # 去重
    seen, uniq = set(), []
    for n in results:
        fp = fingerprint(n)
        if fp in seen:
            continue
        seen.add(fp)
        uniq.append(n)

    # 名字唯一化
    used, final = {}, []
    for n in uniq:
        base = n["name"]
        if base in used:
            used[base] += 1
            n["name"] = f"{base} #{used[base]}"
        else:
            used[base] = 1
        final.append(n)

    # 测速
    if args.test or args.test_only:
        print(f"\n开始 TCP 延迟检测（{len(final)} 个节点，并发 {args.test_threads}）...")
        with ThreadPoolExecutor(max_workers=args.test_threads) as pool:
            futs = {pool.submit(tcp_latency, n["server"], n["port"]): n for n in final}
            alive = []
            for fut in as_completed(futs):
                n = futs[fut]
                ms = fut.result()
                if ms is not None:
                    n["_latency"] = ms
                    alive.append(n)
        print(f"可连通 {len(alive)} / {len(final)}")
        if args.test_only:
            final = alive

    # 过滤明显无效的地址
    BAD_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "::1", "", "none"}
    final = [n for n in final if str(n.get("server", "")).lower() not in BAD_HOSTS]

    # 排序：测过延迟的按延迟，否则按协议优先级（vmess/vless/trojan 优先，http 垫底）
    PRIORITY = {"vless": 0, "vmess": 0, "trojan": 0, "ss": 1, "hysteria2": 1,
                "hysteria": 1, "tuic": 1, "ssr": 2, "socks5": 3, "http": 4}
    if any("_latency" in n for n in final):
        final.sort(key=lambda x: (x.get("_latency", 10 ** 6), PRIORITY.get(x["type"], 9)))
    else:
        final.sort(key=lambda x: (PRIORITY.get(x["type"], 9), x["name"]))

    os.makedirs(args.outdir, exist_ok=True)
    n_clash = dump_clash(final, os.path.join(args.outdir, "clash.yaml"), args.top)

    uris = [u for u in (to_uri(n) for n in final) if u]
    with open(os.path.join(args.outdir, "sub.txt"), "w", encoding="utf-8") as f:
        f.write(base64.b64encode("\n".join(uris).encode()).decode())

    with open(os.path.join(args.outdir, "nodes.json"), "w", encoding="utf-8") as f:
        json.dump(final, f, ensure_ascii=False, indent=2)

    # 类型分布
    dist = {}
    for n in final:
        dist[n["type"]] = dist.get(n["type"], 0) + 1

    lv1 = [r for r in report if r.get("level") == 1]
    lv2 = [r for r in report if r.get("level") == 2]
    ok1 = sum(1 for r in lv1 if r["status"] == "OK" and r["count"] > 0)
    ok2 = sum(1 for r in lv2 if r["status"] == "OK" and r["count"] > 0)
    fail1 = sum(1 for r in lv1 if r["status"] != "OK")
    fail2 = sum(1 for r in lv2 if r["status"] != "OK")

    lines = [f"抓取时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"一级源: {len(sources)}（有节点 {ok1} / 空或失败 {fail1}）",
             f"下游展开: {len(lv2)}（有节点 {ok2} / 失败 {fail2}）",
             f"抓到节点: {len(results)}   去重后: {len(final)}",
             f"类型分布: {', '.join(f'{k}={v}' for k, v in sorted(dist.items(), key=lambda x: -x[1]))}",
             "", "--- 明细 ---"]
    for r in sorted(report, key=lambda x: (x.get("level", 9), 0 if x["status"] == "FAIL" else 1)):
        lines.append(f"L{r.get('level',1)} {r['status']:9s} {str(r.get('count', 0)):6s} "
                     f"{r.get('kind', '-'):7s} {r['url']}"
                     + (f"  [{r['msg']}]" if r.get("msg") else ""))
    with open(os.path.join(args.outdir, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print("\n" + "=" * 60)
    print(f"一级源: {len(sources)}（有节点 {ok1} / 空或失败 {fail1}）")
    print(f"下游展开: {len(lv2)}（有节点 {ok2} / 失败 {fail2}）")
    print(f"节点: 原始 {len(results)} -> 去重后 {len(final)}")
    print("类型: " + ", ".join(f"{k}={v}" for k, v in sorted(dist.items(), key=lambda x: -x[1])))
    print(f"clash.yaml 写入 {n_clash} 个节点 | 订阅链接 {len(uris)} 条")
    print(f"耗时 {time.time()-t_start:.1f}s")
    print("输出目录:", args.outdir)
    print("=" * 60)


if __name__ == "__main__":
    main()
