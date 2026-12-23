# -*- coding: utf-8 -*-
"""r2_push.py —— 把 github_push.py 的接口原样实现到 Cloudflare Workers + R2。

业务代码（silver_web_push.py / silver_upload_bridge.py / silver_del_gui.py /
silver_view_local.py / silver_creds.py）只依赖 github_push 的这 5 个函数：

    load_config / head_sha / fetch_file_text / fetch_files_text / push_files

把这个文件放同目录，把 import github_push as gp 改成 import r2_push as gp 即可，
业务逻辑一行不用动。

配置：web/r2_config.json
    {"base": "https://silver-site.<子域>.workers.dev", "token": "<ADMIN_TOKEN>"}

注意：
  * 调用方传的 path 都是 "hub/silver-city/data.js" 这种，本模块内部把 "hub/" 剥掉
    （R2 里的 key 是 "silver-city/data.js"）。
  * fetch 404 时抛 RuntimeError("R2 404 <path>") —— silver_creds 靠 "404" in str(e) 判空。
  * push 走「条件写」：base_etag 不符返回 409 → 重读 /api/meta 重试。
"""
import base64
import json
import os
import threading
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_FILE = os.path.join(HERE, "r2_config.json")

_HEAD_CACHE = {}
_SESS = requests.Session()
_SESS.trust_env = False          # 本机系统代理是 127.0.0.1:7890，端口开了节点不一定通
_lock = threading.Lock()


def _sessions():
    """直连优先；不行再试本机 7890 代理（workers.dev 国内有时要代理）。"""
    yield _SESS
    px = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    s = requests.Session()
    s.trust_env = False
    s.proxies = px
    yield s


def _request(method, url, token=None, timeout=60, **kw):
    """发请求：直连/本机 7890 代理交替重试（最多 4 轮）——本机 DNS 对 workers.dev 不稳。"""
    headers = dict(kw.pop("headers", None) or {})
    if token:
        headers["X-Admin-Token"] = token
    last = None
    for attempt in range(4):
        for s in _sessions():
            try:
                r = s.request(method, url, headers=headers, timeout=timeout, **kw)
                if r.status_code < 500:
                    return r
                last = RuntimeError("HTTP %s" % r.status_code)
            except Exception as e:
                last = e
        time.sleep(1.0 + attempt * 1.0)
    raise RuntimeError("R2 请求失败 %s %s: %s" % (method, url, last))


def load_config():
    """读 web/r2_config.json → (base, token)；缺文件/格式错返回 (None, None)。"""
    if not os.path.exists(CFG_FILE):
        return None, None
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return None, None
    base = str(cfg.get("base") or "").strip().rstrip("/")
    token = str(cfg.get("token") or "").strip()
    # 占位符（还没填真实地址/token）→ 当没配置处理，避免拿着瞎地址反复超时
    if not base or not token or "<" in base or token.startswith("REPLACE"):
        return None, None
    return base, token


def _strip(path):
    """hub/silver-city/data.js → silver-city/data.js"""
    p = str(path or "").lstrip("/")
    if p.startswith("hub/"):
        p = p[4:]
    return p


def head_sha(repo, token, branch="main", ttl=20, fresh=False):
    """取当前 data.json 的 etag 当版本号（20 秒缓存）。"""
    base = str(repo or "").rstrip("/")
    key = base
    now = time.time()
    hit = _HEAD_CACHE.get(key)
    if not fresh and hit and now - hit[0] < ttl:
        return hit[1]
    r = _request("GET", base + "/api/meta", token, timeout=30)
    if r.status_code != 200:
        raise RuntimeError("R2 meta %s: %s" % (r.status_code, r.text[:200]))
    etag = r.json().get("etag") or ""
    _HEAD_CACHE[key] = (now, etag)
    return etag


def fetch_file_text(repo, token, path, branch="main", sha=None, fresh=False, fast=False):
    """读 R2 文件文本。404 抛 RuntimeError（文案带 404，silver_creds 靠它判空）。"""
    base = str(repo or "").rstrip("/")
    key = _strip(path)
    r = _request("GET", "%s/%s" % (base, key), None, timeout=60)
    if r.status_code == 404:
        raise RuntimeError("R2 404 %s" % path)
    if r.status_code != 200:
        raise RuntimeError("R2 %s %s" % (r.status_code, key))
    return r.text


def fetch_files_text(repo, token, paths, branch="main", sha=None):
    """一次取多个 → {path: text 或 None}。"""
    out = {}
    threads = []

    def _one(p):
        try:
            out[p] = fetch_file_text(repo, token, p)
        except Exception:
            out[p] = None

    for p in paths:
        t = threading.Thread(target=_one, args=(p,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(60)
    for p in paths:
        out.setdefault(p, None)
    return out


def push_files(repo, token, files, message="update silver web", branch="main", retries=4):
    """条件写：{path: bytes} → R2。并发冲突(409)自动重读 etag 重试。返回新 etag。"""
    base = str(repo or "").rstrip("/")
    payload_files = {}
    for path, data in (files or {}).items():
        if isinstance(data, str):
            data = data.encode("utf-8")
        payload_files[_strip(path)] = base64.b64encode(data).decode("ascii")

    last = None
    for attempt in range(retries):
        etag = head_sha(base, token, fresh=True)
        body = {"base_etag": etag, "message": message, "files": payload_files}
        r = _request("POST", base + "/api/push", token, timeout=120, json=body)
        if r.status_code == 200:
            new = r.json()
            _HEAD_CACHE[base] = (time.time(), new.get("etag") or "")
            return new.get("etag") or ""
        if r.status_code == 409:
            last = RuntimeError("R2 409 冲突（%d 号）" % attempt)
            time.sleep(1.0 + attempt * 1.0)
            continue
        raise RuntimeError("R2 push %s: %s" % (r.status_code, r.text[:300]))
    raise RuntimeError("R2 推送重试 %d 次仍失败（最后一次：%s）" % (retries, last))
