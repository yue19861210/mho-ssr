# -*- coding: utf-8 -*-
"""github_push.py —— 把本地文件推到 GitHub 仓库（Git Data API，一次提交多个文件）。

配置：同目录 github_token.txt，两行：
    用户名/仓库名
    github_pat_xxxxxxxx

用法（被 silver_web_push.py 调用）：
    import github_push as gp
    repo, token = gp.load_config()
    sha = gp.push_files(repo, token, {"hub/silver-city/data.js": b"..."}, "msg")
"""
import base64
import hashlib
import os
import re
import socket
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(_HERE, "github_token.txt")
API = "https://api.github.com"

# 系统里可能设了 HTTP_PROXY=127.0.0.1:7890 但代理没开 → 请求全失败。
# 探测端口，不通就强制直连。
_PROXY_OK = None


def _proxy_alive():
    global _PROXY_OK
    if _PROXY_OK is not None:
        return _PROXY_OK
    env = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
           or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or "")
    candidates = [env] if env else []
    candidates.append("http://127.0.0.1:7890")
    for c in candidates:
        try:
            host = c.split("//")[-1].split(":")[0]
            port = int(c.split(":")[-1].strip("/"))
            s = socket.create_connection((host, port), timeout=1.5)
            s.close()
            _PROXY_OK = True
            return True
        except Exception:
            continue
    _PROXY_OK = False
    return False


def _session():
    """走 127.0.0.1:7890 代理（在线则用），否则直连。

    注意：raw.githubusercontent.com 直连 DNS 被墙，必须走代理；所以代理在线时这里明确设 proxies，
    不能只靠 trust_env（系统没设 HTTP_PROXY 环境变量）。
    """
    import requests
    sess = requests.Session()
    sess.trust_env = False
    if _proxy_alive():
        sess.proxies = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    else:
        sess.proxies = {"http": None, "https": None}
    return sess


def _session_direct():
    """强制直连（不走系统代理）——代理端口开着但节点挂了时用这条。"""
    import requests
    sess = requests.Session()
    sess.trust_env = False
    sess.proxies = {"http": None, "https": None}
    return sess


def _get_any(url, timeout=60, headers=None):
    """GET 一个 URL：直连/代理自动挑能用的那条，多点用，最多 6 次。

    现状（本机 + 其它机器都一样）：
      - api.github.com 直连大多能通（DNS 正常）
      - raw.githubusercontent.com 直连 DNS 被墙（getaddrinfo failed），**必须走代理**
    所以先按 host 判断：raw/raw. 走代理，api 先直连再代理；不行就换另一条。
    """
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or '').lower()
    order = [False, True] if host.startswith('raw.') else [True, False]  # True=代理
    last = None
    n = 0
    for i in range(6):
        use_proxy = order[i % 2]
        sess = _session() if use_proxy else _session_direct()
        if use_proxy:
            # _session() 可能在探测时判成直连，强制走代理通道
            sess.trust_env = False
            sess.proxies = {'http': 'http://127.0.0.1:7890', 'https': 'http://127.0.0.1:7890'}
        try:
            r = sess.get(url, timeout=timeout, headers=headers or {})
            if r.status_code in (200, 404):
                return r
            last = RuntimeError('HTTP %s' % r.status_code)
        except Exception as e:
            last = e
        time.sleep(0.8 + i * 0.6)
    raise RuntimeError("GET %s 失败（直连/代理都试过）: %s" % (url, last))


def load_config():
    """读 github_token.txt → (repo, token)；缺文件/格式错返回 (None, None)。"""
    if not os.path.exists(TOKEN_FILE):
        return None, None
    try:
        lines = [x.strip() for x in open(TOKEN_FILE, encoding="utf-8")
                 if x.strip() and not x.strip().startswith("#")]
    except Exception:
        return None, None
    if len(lines) < 2:
        return None, None
    repo = lines[0]
    token = lines[1]
    if "/" not in repo or not token.startswith(("github_pat_", "ghp_")):
        return None, None
    return repo, token


def _api(method, path, token, retries=2, **kw):
    """GitHub API 调用。先走 127.0.0.1:7890 代理，失败换直连，反复交替最多 6 次。

    本机 DNS 很不稳：api.github.com 直连"有时通、有时 getaddrinfo failed"，
    代理也会 ConnectionReset —— 所以两个通道都要留，且不能只试 2 次。
    """
    url = API + path
    last = None
    attempts = max(6, retries + 1)
    for i in range(attempts):
        use_proxy = (i % 2 == 0)
        try:
            sess = _session_direct()
            if use_proxy:
                sess.proxies = {'http': 'http://127.0.0.1:7890',
                                'https': 'http://127.0.0.1:7890'}
            r = sess.request(method, url, timeout=40, headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }, **kw)
            if r.status_code in (200, 201, 204):
                return r.json() if r.text.strip() else {}
            if r.status_code in (409, 422) and i < attempts - 1:
                time.sleep(2)
                last = r
                continue
            raise RuntimeError("GitHub %s %s → %s %s"
                               % (method, path, r.status_code, r.text[:200]))
        except RuntimeError:
            raise
        except Exception as e:
            last = e
            if i < attempts - 1:
                time.sleep(1.2 + i * 0.8)
                continue
            raise RuntimeError("网络错误 %s %s: %s" % (method, path, e))
    raise RuntimeError("请求失败: %s" % last)


_HEAD_CACHE = {}


def _api_raw(path, token, retries=2):
    """GET 一个大文件正文（Accept: application/vnd.github.raw）→ str。

    contents API 的 JSON 模式对 >1MB 文件只给 sha 不给 content；raw 媒体类型一次拿全文。
    代理/直连交替，最多 6 次。
    """
    url = API + path
    last = None
    attempts = max(6, retries + 1)
    for i in range(attempts):
        try:
            sess = _session_direct()
            if i % 2 == 0:
                sess.proxies = {"http": "http://127.0.0.1:7890",
                                "https": "http://127.0.0.1:7890"}
            r = sess.get(url, timeout=90, headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github.raw",
                "X-GitHub-Api-Version": "2022-11-28",
            })
            if r.status_code == 200 and r.text and r.text.strip():
                return r.text
            if r.status_code == 404:
                raise RuntimeError("GitHub 404 %s" % path)
            last = RuntimeError("HTTP %s" % r.status_code)
        except RuntimeError:
            raise
        except Exception as e:
            last = e
        time.sleep(1.2 + i)
    raise RuntimeError("raw 读取失败 %s: %s" % (path, str(last)[:120]))


def head_sha(repo, token, branch="main", ttl=20, fresh=False):
    """取分支最新 commit sha（小请求，快）。同一仓库 20 秒内复用，避免一次加载里连打多次 API。

    fresh=True 绕过缓存（推送重试时必须重新读，否则会拿着旧 sha 反复撞 422）。
    """
    key = (repo, branch)
    now = time.time()
    hit = _HEAD_CACHE.get(key)
    if not fresh and hit and now - hit[0] < ttl:
        return hit[1]
    ref = _api("GET", "/repos/%s/git/ref/heads/%s" % (repo, branch), token)
    sha = ref["object"]["sha"]
    _HEAD_CACHE[key] = (now, sha)
    return sha


def fetch_file_text(repo, token, path, branch="main", sha=None, fresh=False, fast=False):
    """读仓库文件文本。

    快路径：raw.githubusercontent.com/<repo>/<sha>/<path>（按 sha 取，绝不吃 CDN 旧缓存）；
    fast=True 时不取 head sha，直接用分支名取（省一次 API 往返，但 raw 可能有 ~5 分钟 CDN 缓存，
    只适合「看一眼」的界面加载，推送/删除前必须用默认的 sha 路径）。
    失败时回退 contents API。返回 str；文件不存在/读不到抛异常。
    """
    if not sha and not fast:
        sha = head_sha(repo, token, branch, fresh=fresh)
    sess = _session()
    ref = sha if sha else branch
    url = "https://raw.githubusercontent.com/%s/%s/%s" % (repo, ref, path)
    try:
        r = _get_any(url, timeout=60)
        if r.status_code == 200:
            # raw 偶尔会返回 200 但空 body（CDN/链路抖动）——不能当成功，必须回退 API
            if r.text and r.text.strip():
                return r.text
        elif r.status_code == 404:
            raise RuntimeError("GitHub 404 %s" % path)
    except RuntimeError:
        raise
    except Exception:
        pass
    # 回退：Git blobs API（contents API 对 >1MB 的文件不返回 content，blobs 支持到 100MB）
    try:
        j = _api("GET", "/repos/%s/contents/%s?ref=%s" % (repo, path, ref), token)
        if (j.get("content") or "").strip() and int(j.get("size") or 0) <= 1000000:
            return base64.b64decode(j["content"]).decode("utf-8", "ignore")
        # contents API 拿不到内容（文件 >1MB）→ 先试 raw 媒体类型（Accept: application/vnd.github.raw），
        # 一次请求直接拿全文（本机 2MB 文件实测 38s，但比 blobs 两步稳）
        try:
            txt = _api_raw("/repos/%s/contents/%s?ref=%s" % (repo, path, ref), token)
            if txt and txt.strip():
                return txt
        except Exception:
            pass
        # 再退：blob sha 直接取
        bsha = j.get("sha")
        if bsha:
            b = _api("GET", "/repos/%s/git/blobs/%s" % (repo, bsha), token)
            return base64.b64decode(b.get("content", "")).decode("utf-8", "ignore")
    except RuntimeError:
        raise
    except Exception:
        pass
    # 最后回退：GitHub Pages CDN（公开页面，有 ≤10 分钟缓存，仅应急读）
    m = re.match(r"(.+?)/(.+?)/(.+)", path)
    if m:
        owner_repo = repo
        page = "https://%s.github.io/%s/%s" % (
            owner_repo.split("/")[0], owner_repo.split("/")[1], path)
        try:
            r = sess.get(page, timeout=60)
            if r.status_code == 200 and r.text and r.text.strip():
                return r.text
        except Exception:
            pass
    raise RuntimeError("GitHub 读文件失败 %s（raw/blobs/pages 三条路都不通）" % path)

def fetch_files_text(repo, token, paths, branch="main", sha=None):
    """一次 head sha 取多个文件 → {path: text 或 None}（并行走 raw/proxy，省掉重复的 ref 请求）。"""
    if not sha:
        sha = head_sha(repo, token, branch, fresh=True)
    out = {}

    def _one(p):
        try:
            r = _get_any("https://raw.githubusercontent.com/%s/%s/%s" % (repo, sha, p), timeout=60)
            out[p] = r.text if r.status_code == 200 and r.text else None
        except Exception:
            out[p] = None

    threads = []
    import threading
    for p in paths:
        t = threading.Thread(target=_one, args=(p,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(60)
    for p in paths:
        out.setdefault(p, None)
    return out


def push_files(repo, token, files, message="update silver web", branch="main",
               retries=4):
    """一次提交推送多个文件（blobs → tree → commit → ref）。

    files: {仓库内路径: bytes}；并发冲突时整体重试（每次重读 head）。
    """
    last = None
    for attempt in range(retries):
        try:
            return _push_once(repo, token, files, message, branch)
        except RuntimeError as e:
            msg = str(e)
            if ("fast forward" in msg or "422" in msg
                    or "409" in msg or "网络错误" in msg):
                last = e
                time.sleep(1.5 + attempt * 1.5)
                continue
            raise
    raise RuntimeError("推送重试 %d 次仍失败（最后一次：%s）" % (retries, last))


def _push_once(repo, token, files, message, branch):
    ref = _api("GET", "/repos/%s/git/ref/heads/%s" % (repo, branch), token)
    head = ref["object"]["sha"]
    commit = _api("GET", "/repos/%s/git/commits/%s" % (repo, head), token)
    base_tree = commit["tree"]["sha"]

    # 各文件的 blob 上传并行（每个 blob 请求单独要 3~7 秒，串行会拖很久）
    import threading
    items = list(files.items())
    tree_items = [None] * len(items)
    errors = []

    def _blob(idx, path, data):
        try:
            if isinstance(data, str):
                data = data.encode("utf-8")
            blob = _api("POST", "/repos/%s/git/blobs" % repo, token, json={
                "content": base64.b64encode(data).decode(),
                "encoding": "base64",
            })
            tree_items[idx] = {"path": path, "mode": "100644",
                               "type": "blob", "sha": blob["sha"]}
        except Exception as e:
            errors.append(e)

    threads = []
    for idx, (path, data) in enumerate(items):
        t = threading.Thread(target=_blob, args=(idx, path, data), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(90)
    if errors:
        raise errors[0]
    tree_items = [x for x in tree_items if x]

    tree = _api("POST", "/repos/%s/git/trees" % repo, token, json={
        "base_tree": base_tree, "tree": tree_items})
    new_commit = _api("POST", "/repos/%s/git/commits" % repo, token, json={
        "message": message, "tree": tree["sha"], "parents": [head]})
    _api("PATCH", "/repos/%s/git/refs/heads/%s" % (repo, branch), token,
         json={"sha": new_commit["sha"], "force": False})
    return new_commit["sha"]
