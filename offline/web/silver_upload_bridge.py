# -*- coding: utf-8 -*-
"""silver_upload_bridge.py —— 本地「上传网站」桥接（给自选设置里只有上传地址的协议用）

作者版/其它版本的白银协议「自选设置」只有：
    上传地址 / 网站API Key / 已售查询地址 / 自选游戏编号 / [√] 流程完成后上传账号到网站
协议完成一个号后会发 GET：

    <上传地址>?zh=<编号>&mm=<邮箱_游戏密码_邮箱密码>&data=S1501-S1004-...[-A01]
               &sl=<五星数>&day=<钻石>&gameid=100&acid=0&acmm=0[&api_key=<Key>]

回复以 cg| 开头 = 成功，sb| = 失败。GitHub Pages 是静态的，收到 GET 不会写库，
所以在本机起这个小服务冒充「上传站」：收到 GET → 只取 zh + data → 只保留 5★ 角色和武器
→ 按编号合并进 GitHub 的 hub/silver-city/data.js → 回 cg|ok。

用法：
    python silver_upload_bridge.py               # 监听 127.0.0.1:18080
    python silver_upload_bridge.py --dry         # 只打印不推 GitHub
    python silver_upload_bridge.py --host 0.0.0.0 --port 18080   # 让局域网其它机器也能连

对应的「自选设置」填法：
    上传地址       http://127.0.0.1:18080/upload
    网站API Key    （留空即可；如果启动时加了 --key xxx，这里就填 xxx）
    已售查询地址   http://127.0.0.1:18080/sale
    自选游戏编号   留空
    勾选「流程完成后上传账号到网站」
"""
import argparse
import base64
import hashlib
import json
import os
import re
import socket
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "core"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 兜底映射（和 silver_web_push.SITE_ITEMS 一致；找不到该模块时也能跑）
SITE_ITEMS = {
    "1501": {"code": "SST_8",  "name": "厄什栗",     "level": "限定灰姑娘"},
    "1502": {"code": "SST_13", "name": "库拉蒂",     "level": ""},
    "1503": {"code": "SST_14", "name": "雷可司",     "level": ""},
    "1504": {"code": "SST_12", "name": "红蔷薇",     "level": "限定"},
    "1505": {"code": "SST_15", "name": "馨西亚二世", "level": ""},
    "1507": {"code": "SST_25", "name": "摩戈",       "level": ""},
    "1509": {"code": "SST_16", "name": "汀思黎",     "level": ""},
    "12053001": {"code": "SST_27", "name": "石中流火之谜", "level": "厄什栗灰姑娘限定专武"},
    "12056001": {"code": "SST_33", "name": "午间梦之谜",   "level": ""},
    "12052001": {"code": "SST_31", "name": "骑士精神之谜", "level": ""},
    "12051002": {"code": "SST_39", "name": "秩序与罚之谜", "level": ""},
    "12053003": {"code": "SST_38", "name": "隐秘齿轮之谜", "level": ""},
    "12055002": {"code": "SST_28", "name": "爱与死之谜",   "level": ""},
}
FIVE = {"1501", "1502", "1503", "1504", "1505", "1506", "1507", "1508", "1509"}


def _is_weapon(code):
    return code.isdigit() and code.startswith("12") and len(code) >= 8


def _is_five(code):
    """5★ 角色：1501-1509，以及以后新出的 15xx。"""
    return code in FIVE or (len(code) == 4 and code.startswith("15") and code.isdigit())


def _kept(code):
    return _is_five(code) or _is_weapon(code)


def normalize_machine(value):
    """机器号统一成 3 位：去空格，纯数字补足 3 位（3 → 003，12 → 012）。空 → ''。"""
    v = str(value or "").strip()
    if not v:
        return ""
    if v.isdigit():
        return v.zfill(3) if len(v) <= 3 else v
    return v


def machine_tag():
    """机器号（统一 3 位数字）：环境变量 SILVER_MACHINE > web/machine.txt > 配置机器号 > 空（不带号）。"""
    env = normalize_machine(os.environ.get("SILVER_MACHINE"))
    if env:
        return env
    try:
        with open(os.path.join(HERE, "machine.txt"), encoding="utf-8") as f:
            mt = normalize_machine(f.readline().strip())
        if mt:
            return mt
    except Exception:
        pass
    try:
        cfg = json.load(open(os.path.join(ROOT, "config", "gui_settings.json"),
                             encoding="utf-8"))
        mid = normalize_machine(cfg.get("machine"))
        if mid:
            return mid
    except Exception:
        pass
    return ""


def parse_upload_query(qs):
    """解析上传 GET。返回 (zh 编号, 5★/武器份数 dict)；没有可保留条目返回 None。

    zh 可能是 roleId，也可能是作者 sp_site.site_id(roleId) 的 HMAC 结果（16 位）——
    两者都直接当编号用（和参考站的「编号」一致）。
    data 里可能带服务器后缀（如 -A01），非数字 token 直接跳过。
    """
    q = dict(urllib.parse.parse_qsl(qs, keep_blank_values=True))
    zh = (q.get("zh") or q.get("account") or q.get("code") or "").strip()
    data = (q.get("data") or q.get("combination") or "").strip()
    if not zh:
        return None
    counts = {}
    for tok in re.split(r"[-_\s,]+", data):
        tok = tok.strip()
        if not tok:
            continue
        code = tok[1:] if tok[:1] in ("S", "s") else tok
        if not code.isdigit():
            continue
        if not _kept(code):
            continue
        counts[code] = counts.get(code, 0) + 1
    if not counts:
        return None
    return zh, counts


def _meta_of(code, items):
    """S 码 → 条目。已知的查表；新角色/新武器给一个能用的兜底条目。"""
    code = str(code)
    meta = items.get(code)
    if meta:
        return meta
    try:
        import silver_web_push as _sw
        return _sw.item_meta(code)
    except Exception:
        pass
    if _is_weapon(code):
        return {"code": "S" + code, "name": "新武器 " + code, "level": "待补名字", "kind": "武器"}
    return {"code": "S" + code, "name": "新角色 " + code, "level": "待补名字", "kind": "角色"}


def build_record(role_id, counts, machine, now=None):
    items = SITE_ITEMS
    try:
        import silver_web_push as _sw
        items = _sw.SITE_ITEMS
    except Exception:
        pass
    role_images = []
    dup_items = []
    for code, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        meta = _meta_of(code, items)
        if n > 1:
            dup_items.append("%s×%d" % (meta["name"], n))
        for i in range(1, n + 1):
            mc = meta.get("code", "")
            it = {
                "code": mc,
                "name": meta.get("name", "S" + code),
                "img": ("assets/catalog/%s.jpg" % mc) if str(mc).startswith("SST_") else "assets/placeholder.svg",
                "level": meta.get("level", ""),
                "element": "",
                "s": code,
                "count": n,
                "copy": i,
            }
            if n > 1:
                it["dup"] = True
            role_images.append(it)
    now = now or time.strftime("%Y-%m-%d %H:%M")
    return {
        "code": role_id,
        "machine": machine,
        "district": "亚服",
        "user_role_number": sum(counts.values()),
        "text": ("重复：" + "、".join(dup_items)) if dup_items else "",
        "add_time": now,
        "update_time": now,
        "user_imgurl": "",
        "role_images": role_images,
        "dup": bool(dup_items),
    }


def _preserve_add_time(old_rec, new_rec):
    """重跑覆盖：update_time 用新的，add_time（首次上传时间）保留旧的。"""
    try:
        old_add = str((old_rec or {}).get("add_time") or "").strip()
        if old_add and old_add <= str(new_rec.get("update_time") or ""):
            new_rec["add_time"] = old_add
    except Exception:
        pass
    return new_rec


def catalog_from(accounts):
    owned = {}
    for a in accounts:
        seen = set()
        for it in a.get("role_images") or []:
            key = it.get("code") or it.get("s")
            if not key:
                continue
            if key not in owned:
                owned[key] = {
                    "name": it.get("name", ""), "code": it.get("code", ""),
                    "level": it.get("level", ""), "img": it.get("img", ""),
                    "category": "武器" if _is_weapon(it.get("s", "")) else "角色",
                    "s": it.get("s", ""), "accounts": 0,
                }
            if key not in seen:
                owned[key]["accounts"] += 1
                seen.add(key)
    return sorted(owned.values(), key=lambda x: (-x["accounts"], x["s"]))


def _load_remote_data():
    """读远端站点数据 → dict（失败返回 None）。先 data.json 再 data.js。"""
    import r2_push as gp
    repo, token = gp.load_config()
    if not repo or not token:
        raise RuntimeError("缺 r2_config.json（同目录，{\"base\": \"https://...\", \"token\": \"...\"}）")
    for path in ("hub/silver-city/data.json", "hub/silver-city/data.js"):
        try:
            raw = gp.fetch_file_text(repo, token, path, fresh=True)
            if raw and raw.strip().startswith("{"):
                return json.loads(raw)
            m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", raw, re.S)
            if m:
                return json.loads(m.group(1))
        except Exception:
            continue
    return None


def upsert_and_push(records, dry=False):
    """远端站点数据按编号 upsert → 重新汇总 catalog → 提交。

    - 编号（roleId）全局唯一：同编号直接整条替换（重跑一遍 = 覆盖当前角色，不多出一条）；
    - 同批次里同编号只留最后一条（不重复）；
    - 别的机器的账号原样保留（本机推送不删别人的记录）；
    - 每次推送前重读远端再合并，并发冲突时整体重来（最多 6 次）。
    """
    import r2_push as gp
    import random

    repo, token = gp.load_config()
    last = None
    for attempt in range(6):
        remote = _load_remote_data()
        if remote is None:
            raise RuntimeError("读远端 data.js 失败，已取消推送（避免覆盖别人的账号）")
        try:
            from silver_web_push import load_banned
            banned = load_banned()
        except Exception:
            banned = set()
        by_code = {}
        for a in (remote or {}).get("accounts") or []:
            code = str(a.get("code") or "").strip()
            if not code or code in banned:
                continue
            rec = dict(a)
            rec["code"] = code
            rec["machine"] = normalize_machine(a.get("machine"))
            by_code[code] = rec
        for rec in records:
            code = str(rec.get("code") or "").strip()
            if not code or code in banned:
                continue
            rec = dict(rec)
            rec["code"] = code
            rec["machine"] = normalize_machine(rec.get("machine")) or machine_tag()
            _preserve_add_time(by_code.get(code), rec)   # 重跑覆盖：保留首次上传时间
            by_code[code] = rec
        accounts = sorted(by_code.values(), key=lambda x: str(x.get("code")))
        # 统一压成精简结构（data.js 必须 <1MB，否则老脚本 contents API 读不到内容）
        try:
            from silver_web_push import compact_account
            accounts = [compact_account(a) for a in accounts]
        except Exception:
            pass
        data = {
            "updated": time.strftime("%Y-%m-%d %H:%M"),
            "source": "协议完成账号 · 仅 5★ 角色与武器",
            "notice": "只展示 5★ 角色和武器；同一账号重复持有会标“重复 ×N”；点条目可筛出对应账号（编号=角色ID）。",
            "catalog": catalog_from(accounts),
            "accounts": accounts,
        }
        if dry:
            print("    [dry] 合并后 %d 账号 / %d 条目，未推送" % (len(accounts), len(data["catalog"])))
            return data

        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        js = "window.SILVER_DATA = " + body + ";\n"
        files = {"hub/silver-city/data.json": body.encode("utf-8"),
                 "hub/silver-city/data.js": js.encode("utf-8")}
        # 黑名单共享文件：删掉的号所有机器都不再推
        try:
            files["hub/silver-city/banned.json"] = (
                json.dumps({"banned": sorted(banned)}, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
        except Exception:
            pass
        # 桥接收到的 mm 凭据已存在本机 silver_creds 缓存 → 一起加密推到 creds.enc
        try:
            import silver_creds as sc
            keep = [a.get("code") for a in accounts]
            remote_c = sc.fetch_remote(gp, repo, token, fresh=True)
            merged_c = sc.merge_creds(remote_c, sc.load_cache(), keep)
            if merged_c:
                blob = sc.encode_for_push(merged_c)
                if blob:
                    files["hub/silver-city/creds.enc"] = blob
        except Exception as e:
            print("    (凭据跳过:", e, ")")
        msg = "silver: bridge upload %d accounts (total %d)" % (len(records), len(accounts))
        try:
            sha = gp.push_files(repo, token, files, message=msg, branch="main", retries=1)
            print("    pushed etag=%s (total %d)" % (sha[:10], len(accounts)))
            return data
        except RuntimeError as e:
            s = str(e)
            if ("422" in s or "409" in s or "fast forward" in s
                    or "网络错误" in s or "冲突" in s) and attempt < 5:
                last = e
                time.sleep(1.2 + attempt * 1.2 + random.random())
                continue
            raise
    raise RuntimeError("推送重试 6 次仍失败（最后一次：%s）" % last)


class Handler(BaseHTTPRequestHandler):
    dry = False
    key = ""

    def log_message(self, fmt, *args):
        pass

    def _reply(self, text):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print("  ← %s  %s" % (text[:50], self.path[:150]))

    def _authorized(self, q):
        if not self.key:
            return True
        return (q.get("api_key") or "") == self.key

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        path = parsed.path

        if path.startswith("/health"):
            return self._reply("ok")

        if path.startswith("/sale"):
            # 已售查询：cg=已售，sb=未售；这里统一回未售
            return self._reply("sb|0")

        if not self._authorized(q):
            return self._reply("sb|bad api_key")

        up = parse_upload_query(parsed.query)
        if not up:
            # 没有 5★ 角色/武器：不收录，但按 cg 回，避免协议把它当上传失败反复重试
            print("  → 跳过（无 5★/武器）: %s" % parsed.query[:120])
            return self._reply("cg|skip")

        role_id, counts = up
        rec = build_record(role_id, counts, machine_tag())
        print("  → 上传: 编号=%s 5★/武器=%s %s" % (
            role_id, [(i["name"], i["count"]) for i in rec["role_images"]][:6],
            "重复" if rec["dup"] else ""))
        # 凭据（mm = 邮箱_游戏密码_邮箱密码）单独加密存本地，绝不进 data.js
        try:
            import silver_creds as sc
            cred = sc.parse_mm(q.get("mm") or "")
            if cred:
                sc.ensure_key()
                cache = sc.load_cache()
                cache[role_id] = cred
                sc.save_cache(cache)
                print("    凭据已记入本地库（编号 %s，不进网页）" % role_id)
        except Exception as e:
            print("    凭据保存失败:", e)
        try:
            upsert_and_push([rec], dry=bool(self.dry))
        except Exception as e:
            print("    推送失败:", e)
            return self._reply("sb|push failed")
        return self._reply("cg|ok")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--dry", action="store_true", help="只解析打印，不推 GitHub")
    ap.add_argument("--key", default="", help="可选：要求 api_key 等于该值")
    a = ap.parse_args()

    Handler.dry = a.dry
    Handler.key = a.key
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("白银之城 上传桥接服务已启动（本机标识 %s）" % machine_tag())
    print("  上传地址:     http://%s:%d/upload" % (a.host, a.port))
    print("  已售查询地址: http://%s:%d/sale" % (a.host, a.port))
    print("  模式:", "DRY（不推送）" if a.dry else "收到即推 GitHub hub/silver-city/data.js")
    print("  Ctrl+C 退出")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
