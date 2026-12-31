# -*- coding: utf-8 -*-
"""silver_update.py —— SilverOffline 一键更新（GitHub 仓库 offline/ 目录）。

推送（本机改完补丁后发布）：
    python silver_update.py --push
拉取（其他机器/其他目录一键更新）：
    python silver_update.py            # 或双击 一键更新.bat

更新三组（相对本目录的路径，与远端 offline/ 下同名）：
    补丁层    sp_compat.py silver_gui.py rebind_lib.py lineparse.py
              silver_update.py fix_mainline_flag.py
    注册机/   silver_autoreg.py silver_register_gui.py batch_existing.py
              batch_reregister.py launch.py netfix.py mailtm_viewer.py
              selfhost_mail.py ssl_cache.py silver_shortlink.py
              start_public_viewer.py watch_public_viewer.py rebind_lib.py
              rebind_core.py rebind_do.py rebind_ui.py rebind_run.py
              getcode.py quick_url.py skmail_code.py fix_store_mail.py
              watch_home.py zg_admin_export.py selftest_rebind.py
              requirements.txt
    web/      silver_web_push.py silver_watch.py silver_upload_bridge.py
              silver_del_gui.py r2_push.py github_push.py
              silver_view_local.py silver_creds.py

不碰：core/、accounts/、config/、log/、web/machine.txt、web/creds_key.txt、
web/github_token.txt、web/r2_config.json、web/silver_data/、web/site/。
覆盖前把原文件备份到 backup_update_<时间戳>/。
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REMOTE_DIR = "offline"
REPO = "yue19861210/mho-ssr"
BRANCH = "main"
PAGES = "https://%s.github.io/%s" % (REPO.split("/")[0], REPO.split("/")[1])

# 拉取镜像：github.io 走 Cloudflare/GitHub Pages 偶尔整段不通（本机 12-25 就遇到
# 「拉取失败」），按顺序换镜像试，任何一个通就行。
MIRRORS = [
    PAGES,
    "https://raw.githubusercontent.com/%s/%s" % (REPO, BRANCH),
    "https://cdn.jsdelivr.net/gh/%s@%s" % (REPO, BRANCH),
    "https://fastly.jsdelivr.net/gh/%s@%s" % (REPO, BRANCH),
    "https://gcore.jsdelivr.net/gh/%s@%s" % (REPO, BRANCH),
]

# 推送时注册机源码目录（本机发布用；拉取端不用）
# 12-29 用户：以后就以「SilverOffline\注册机」为唯一源（他直接改的是这份），
# 不再用旁边的 SilverRegister（会出现两份不一致、推出去的是旧版）。
REG_DIR_NAME = "注册机"
REG_SRC = os.environ.get("SILVER_REG_SRC") or os.path.join(HERE, "注册机")

# 顺序有意义：silver_update.py 先更新，老版本更新器拉完这一轮之后的下一轮就用新逻辑
ROOT_FILES = [
    "silver_update.py",
    "sp_compat.py", "silver_gui.py", "rebind_lib.py", "lineparse.py",
    "fix_mainline_flag.py",
    "filter_failed_accounts.py",
    "proxy_106.txt",
]
REG_FILES = [
    "silver_autoreg.py", "silver_register_gui.py", "batch_existing.py",
    "batch_reregister.py", "launch.py", "netfix.py", "mailtm_viewer.py",
    "selfhost_mail.py", "ssl_cache.py", "silver_shortlink.py",
    "start_public_viewer.py", "watch_public_viewer.py",
    "rebind_lib.py", "rebind_core.py", "rebind_do.py", "rebind_ui.py",
    "rebind_run.py", "getcode.py", "quick_url.py", "skmail_code.py",
    "fix_store_mail.py", "watch_home.py", "zg_admin_export.py",
    "selftest_rebind.py", "requirements.txt",
]
WEB_FILES = [
    "silver_web_push.py", "silver_watch.py", "silver_upload_bridge.py",
    "silver_del_gui.py", "r2_push.py", "github_push.py",
    "silver_view_local.py", "silver_creds.py",
]


def _sha256(data):
    return hashlib.sha256(data).hexdigest()




# ---------------------------------------------------------------- DNS 抖动兜底
#
# 12-26 白天：本机 DNS 时好时坏（getaddrinfo 时不时 EAI_NONAME），
# 一键更新就拉不到 manifest，报「所有源都失败…getaddrinfo」。
# 这里给 socket.getaddrinfo 包一层：系统解析失败时，用内置的镜像 IP 表兜底。
# IP 段是 GitHub Pages / Fastly(jsDelivr) 的固定地址，长期稳定；解析成功时完全不生效。
_DNS_PINS = {
    'yue19861210.github.io': ['185.199.108.153', '185.199.109.153', '185.199.110.153', '185.199.111.153'],
    'raw.githubusercontent.com': ['185.199.108.133', '185.199.109.133', '185.199.110.133', '185.199.111.133'],
    'cdn.jsdelivr.net': ['151.101.1.229', '151.101.65.229', '151.101.193.229'],
    'fastly.jsdelivr.net': ['151.101.1.229', '151.101.65.229', '151.101.193.229'],
    'gcore.jsdelivr.net': ['104.16.179.112', '104.16.180.112'],
}
_dns_fallback_installed = False


def _install_dns_fallback():
    global _dns_fallback_installed
    if _dns_fallback_installed:
        return
    try:
        import socket as _socket
    except Exception:
        return
    _orig = _socket.getaddrinfo

    def _gai(host, port, *a, **kw):
        try:
            return _orig(host, port, *a, **kw)
        except Exception:
            ips = _DNS_PINS.get(str(host).lower())
            if not ips:
                raise
            out = []
            for ip in ips:
                try:
                    out.extend(_orig(ip, port, *a, **kw))
                except Exception:
                    continue
            if not out:
                raise
            return out

    _socket.getaddrinfo = _gai
    _dns_fallback_installed = True


def _http_get(url, timeout=40, tries=2):
    last = None
    for i in range(max(1, tries)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "silver-update/1.1",
                                                       "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            if i + 1 < tries:
                time.sleep(1.0)
    raise last


def _fetch(rel, timeout=30):
    """取 offline/<rel>：按 MIRRORS 顺序换镜像，避免单个源不通就整次更新失败。"""
    errs = []
    for base in MIRRORS:
        url = "%s/%s/%s?v=%d" % (base, REMOTE_DIR, rel, int(time.time()))
        try:
            return _http_get(url, timeout=timeout, tries=1)
        except Exception as e:
            errs.append("%s: %s" % (base.split("/")[2], str(e)[:40]))
    raise RuntimeError("所有源都失败（%s）" % "；".join(errs))


def _url_join(*parts):
    """把 path 段做 percent-encode（中文 注册机 也能下载）。"""
    return "/".join(urllib.parse.quote(p, safe="/") for p in parts)


def _rewrite_reg(text):
    """注册机源码里的本机绝对路径 → 相对路径（放进 注册机/ 子目录后可用）。"""
    text = text.replace("cf = r'D:\\框架\\games\\mhtc\\scripts\\cloudflared.exe'",
                        "cf = os.path.join(HERE, 'cloudflared.exe')")
    text = text.replace("os.path.join(os.path.dirname(HERE), 'SilverOffline', 'accounts')",
                        "os.path.join(os.path.dirname(HERE), 'accounts')")
    text = text.replace("alt = r'D:\\框架\\games\\mhtc\\scripts\\cloudflared.exe'",
                        "alt = os.path.join(HERE, 'cloudflared.exe')")
    return text


def _all_keys():
    keys = list(ROOT_FILES)
    keys += [REG_DIR_NAME + "/" + n for n in REG_FILES]
    keys += ["web/" + n for n in WEB_FILES]
    return keys


def _local_path(key):
    return os.path.join(HERE, *key.split("/"))


def _source_path(key):
    """推送时读源码：根文件读本目录，注册机读 注册机/，web 读 web/。"""
    if "/" not in key:
        return os.path.join(HERE, key)
    d, name = key.split("/", 1)
    if d == REG_DIR_NAME:
        return os.path.join(REG_SRC, name)
    return os.path.join(HERE, d, name)


def _read_source(key):
    p = _source_path(key)
    if not os.path.isfile(p):
        # 注册机源码目录里没有的（如 requirements.txt）用本目录 注册机/ 里的现成文件
        p = _local_path(key)
    data = open(p, "rb").read()
    if key.startswith(REG_DIR_NAME + "/") and key.endswith(".py"):
        data = _rewrite_reg(data.decode("utf-8")).encode("utf-8")
    return data


# ---------------------------------------------------------------- 拉取
def pull(verbose=True):
    _install_dns_fallback()
    log = (lambda *a: print(*a, flush=True)) if verbose else (lambda *a: None)
    try:
        raw = _fetch("manifest.json")
        manifest = json.loads(raw.decode("utf-8"))
    except Exception as e:
        log("拉取清单失败: %s" % e)
        return False
    remote = manifest.get("files") or {}
    if not remote:
        log("清单里没有文件")
        return False
    log("远端版本: %s（%d 个文件）" % (manifest.get("ver", "?"), len(remote)))

    changed = []
    for key, meta in remote.items():
        p = _local_path(key)
        try:
            cur = open(p, "rb").read()
        except Exception:
            cur = b""
        if _sha256(cur) != meta.get("sha256"):
            changed.append((key, meta))
    if not changed:
        log("已是最新，无需更新")
        return True

    ts = time.strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(HERE, "backup_update_%s" % ts)
    ok = 0
    fail = []
    for key, meta in changed:
        try:
            data = _fetch(_url_join(*key.split("/")))
        except Exception as e:
            log("下载失败 %s: %s" % (key, str(e)[:90]))
            fail.append(key)
            continue
        if _sha256(data) != meta.get("sha256"):
            log("校验失败 %s（sha256 不一致）" % key)
            fail.append(key)
            continue
        dst = _local_path(key)
        if os.path.exists(dst):
            b = os.path.join(bak, *key.split("/"))
            try:
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(dst, b)
            except Exception:
                pass
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(data)
        except Exception as e:
            log("写入失败 %s: %s" % (key, str(e)[:90]))
            fail.append(key)
            continue
        ok += 1
        log("已更新 %s（%d 字节）" % (key, len(data)))
    if ok:
        log("更新完成 %d 个文件%s，备份在 %s" % (
            ok, ("，失败 %d 个: %s" % (len(fail), ", ".join(fail[:5]))) if fail else "", bak))
        log("重启 GUI / 注册机 生效（先关掉正在运行的程序）")
    if fail and verbose:
        log("有 %d 个文件没更新成功（网络不稳），再点一次「一键更新」即可续传" % len(fail))
    return ok > 0


# ---------------------------------------------------------------- 推送
def _load_token():
    p = os.path.join(HERE, "web", "github_token.txt")
    lines = [x.strip() for x in open(p, encoding="utf-8").read().splitlines() if x.strip()]
    repo = lines[0] if lines else REPO
    tok = lines[1] if len(lines) > 1 else ""
    return repo, tok


def _to_socks5h(line):
    """把 ip|port|user|pass 或 socks5://... 统一成 socks5h://（远端 DNS）。"""
    ln = (line or "").strip()
    if not ln or ln.startswith("#"):
        return ""
    if "|" in ln:
        parts = [x.strip() for x in ln.split("|")]
        if len(parts) < 2:
            return ""
        ip, port = parts[0], parts[1]
        u = parts[2] if len(parts) > 2 else ""
        pw = parts[3] if len(parts) > 3 else ""
        if u or pw:
            return "socks5h://%s:%s@%s:%s" % (u, pw, ip, port)
        return "socks5h://%s:%s" % (ip, port)
    if ln.startswith("socks5://"):
        return "socks5h://" + ln[len("socks5://"):]
    if ln.startswith("socks5h://"):
        return ln
    if "://" in ln:
        return ""                      # http 之类：这套工具只认 socks5
    return "socks5h://" + ln


def _push_proxies():
    """推送用的代理候选（直连不通时按顺序试）。

    本机 DNS 抽风时 api.github.com 解析不了（12-29 实测 getaddrinfo 反复失败），
    所以允许用环境变量 SILVER_PUSH_PROXY 或 proxies.txt 里的出口顶上。
    """
    out = []
    env = os.environ.get("SILVER_PUSH_PROXY", "").strip()
    if env:
        out.append(env)
    for extra in (os.path.join(HERE, "proxies.txt"),
                  os.path.join(HERE, "注册机", "proxies.txt")):
        try:
            for ln in open(extra, encoding="utf-8-sig"):
                u = _to_socks5h(ln)
                if u and u not in out:
                    out.append(u)
        except Exception:
            pass
    return out


def _api(method, path, token, payload=None):
    url = "https://api.github.com" + path
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {
        "Authorization": "Bearer " + token,
        "User-Agent": "silver-update/1.1",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    }
    # 指定了 SILVER_PUSH_PROXY 就直接走它（省掉每次 6 秒的直连失败等待）
    if not os.environ.get("SILVER_PUSH_PROXY"):
        # 直连优先
        try:
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = r.read().decode("utf-8")
            return json.loads(txt) if txt else {}
        except Exception:
            if not _push_proxies():
                raise
    # 直连不通（或指定了代理）→ 逐个出口试（requests + socks5h）
    import requests as _rq
    import urllib3 as _u3
    _u3.disable_warnings()
    last = None
    for px in _push_proxies():
        for attempt in range(2):
            try:
                r = _rq.request(method, url, data=data, headers=headers, timeout=60,
                               proxies={"http": px, "https": px}, verify=False)
                if r.status_code >= 400:
                    last = RuntimeError("GitHub API %s %s: %s"
                                        % (r.status_code, path, r.text[:200]))
                    break
                return r.json() if r.text else {}
            except Exception as e:
                last = e
    raise last if last else RuntimeError("GitHub API 不通")


def push(verbose=True):
    log = (lambda *a: print(*a, flush=True)) if verbose else (lambda *a: None)
    repo, token = _load_token()
    if not token:
        log("没有 github_token.txt，不能推送")
        return False

    import base64
    files = {}
    meta = {}
    missing = []
    for key in _all_keys():
        try:
            data = _read_source(key)
        except Exception as e:
            missing.append((key, str(e)[:60]))
            continue
        files["%s/%s" % (REMOTE_DIR, key)] = data
        meta[key] = {"sha256": _sha256(data), "size": len(data)}
    for k, e in missing:
        log("缺文件 %s (%s)" % (k, e))
    if not meta:
        log("没有可推送的文件")
        return False
    manifest = {"ver": time.strftime("%Y%m%d-%H%M%S"), "repo": repo,
                "files": meta}
    files["%s/manifest.json" % REMOTE_DIR] = json.dumps(
        manifest, ensure_ascii=False, indent=1).encode("utf-8")

    ref = _api("GET", "/repos/%s/git/ref/heads/%s" % (repo, BRANCH), token)
    head = ref["object"]["sha"]
    commit = _api("GET", "/repos/%s/git/commits/%s" % (repo, head), token)
    base_tree = commit["tree"]["sha"]

    tree_items = []
    for path, data in files.items():
        blob = _api("POST", "/repos/%s/git/blobs" % repo, token, {
            "content": base64.b64encode(data).decode(), "encoding": "base64"})
        tree_items.append({"path": path, "mode": "100644", "type": "blob",
                           "sha": blob["sha"]})
        log("上传 %s (%d 字节)" % (path, len(data)))

    tree = _api("POST", "/repos/%s/git/trees" % repo, token,
                {"base_tree": base_tree, "tree": tree_items})
    nc = _api("POST", "/repos/%s/git/commits" % repo, token,
              {"message": "offline patch %s" % manifest["ver"],
               "tree": tree["sha"], "parents": [head]})
    _api("PATCH", "/repos/%s/git/refs/heads/%s" % (repo, BRANCH), token,
         {"sha": nc["sha"]})
    log("已推送 offline/ 补丁层，ver=%s，%d 个文件" % (manifest["ver"], len(meta)))
    log("Pages 生效约需 30~60 秒：%s/%s/manifest.json" % (PAGES, REMOTE_DIR))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="把当前补丁层推到 GitHub")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args()
    if a.push:
        ok = push(not a.quiet)
    else:
        ok = pull(not a.quiet)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
