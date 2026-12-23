# -*- coding: utf-8 -*-
"""silver_web_push.py —— 白银之城脱机：完成账号 → 自选网页（只推 5★ 角色 + 武器）

规则（用户要求）：
  ① 只推 5★ 角色（1501-1509）和武器（1205xxxx 等 6 把）
  ② 只推「至少含 1 个 5★ 或武器」的账号
  ③ 同一账号重复持有（count ≥ 2）→ 标 dup + ×N
  ④ 账号编号 = roleId（协议里的角色ID，唯一，能对回完成账号.txt）

用法：
    python silver_web_push.py --dry      # 只看不推
    python silver_web_push.py --local    # 只生成 data.js，不推送
    python silver_web_push.py            # 生成 + 推送 GitHub（hub/silver-city/）
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                      # D:\Offline\SilverOffline
ACC_FILE = os.path.join(ROOT, "accounts", "完成账号.txt")
SITE_DIR = os.path.join(HERE, "site")             # 本地站目录（结构 = 仓库 hub/）
DATA_JSON = os.path.join(HERE, "silver_data", "silver_accounts.json")
REPO_PREFIX = "hub/"                              # 站点在仓库里的目录

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "core"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def normalize_machine(value):
    """机器号统一成 3 位：去空格，纯数字补足 3 位（3 → 003，12 → 012）。空 → ''。"""
    v = str(value or "").strip()
    if not v:
        return ""
    if v.isdigit():
        return v.zfill(3) if len(v) <= 3 else v
    return v


def machine_tag():
    """机器号（统一 3 位数字，如 003）。

    优先级（machine.txt 最优先，避免旧 bat 里写死的 SILVER_MACHINE 盖掉设置）：
      1. web/machine.txt（设置本机机器号.bat / GUI 上传时同步写）
      2. 环境变量 SILVER_MACHINE（GUI 点上传/自动上传时实时传）
      3. config/gui_settings.json 的 machine（GUI 里填的机器号）
      4. 空
    """
    try:
        with open(os.path.join(HERE, "machine.txt"), encoding="utf-8") as f:
            mt = normalize_machine(f.readline().strip())
        if mt:
            return mt
    except Exception:
        pass
    env = normalize_machine(os.environ.get("SILVER_MACHINE"))
    if env:
        return env
    try:
        cfg = json.load(open(os.path.join(ROOT, "config", "gui_settings.json"),
                             encoding="utf-8"))
        mid = normalize_machine(cfg.get("machine"))
        if mid:
            return mid
    except Exception:
        pass
    return ""

# ---------------------------------------------------------------- 账号列
# 2026-12-17 起 sp_store.STORE_COLUMNS 加到 33 列（末尾多 game_tokens）；旧 32 列也能读
COLS = ("mail", "password", "sdkUid", "roleId", "combination", "level", "resources",
        "registered_at", "time", "bucket", "mail_password", "mail_client_id",
        "mail_refresh_token", "aux_mail", "aux_mail_password", "last_error",
        "mainline_done", "slot", "female", "male", "tutorial_done", "signin_done",
        "statistics", "roster", "weapons", "gacha", "statistics_verified",
        "endpoint", "password_lost", "tutorial_new", "updated", "mainline_idx",
        "game_tokens", "udid", "device_profile")

COLS_32 = COLS[:32]
COLS_33 = COLS[:33]
COLS_35 = COLS

# ---------------------------------------------------------------- S 编码 → 站点条目
# 名称/图片来自参考自选站（moy.kr/QuHDl → 175.178.111.99 的游戏332 角色目录）
# S 码 = 协议 combination/statistics 里的角色/武器 ID
SITE_ITEMS = {
    # 5★ 角色
    "1501": {"code": "SST_8",  "name": "厄什栗",     "level": "限定灰姑娘", "kind": "角色"},
    "1502": {"code": "SST_13", "name": "库拉蒂",     "level": "",           "kind": "角色"},
    "1503": {"code": "SST_14", "name": "雷可司",     "level": "",           "kind": "角色"},
    "1504": {"code": "SST_12", "name": "红蔷薇",     "level": "限定",       "kind": "角色"},
    "1505": {"code": "SST_15", "name": "馨西亚二世", "level": "",           "kind": "角色"},
    "1507": {"code": "SST_25", "name": "摩戈",       "level": "",           "kind": "角色"},
    "1509": {"code": "SST_16", "name": "汀思黎",     "level": "",           "kind": "角色"},
    # 武器
    "12053001": {"code": "SST_27", "name": "石中流火之谜", "level": "厄什栗灰姑娘限定专武", "kind": "武器"},
    "12056001": {"code": "SST_33", "name": "午间梦之谜",   "level": "", "kind": "武器"},
    "12052001": {"code": "SST_31", "name": "骑士精神之谜", "level": "", "kind": "武器"},
    "12051002": {"code": "SST_39", "name": "秩序与罚之谜", "level": "", "kind": "武器"},
    "12053003": {"code": "SST_38", "name": "隐秘齿轮之谜", "level": "", "kind": "武器"},
    "12055002": {"code": "SST_28", "name": "爱与死之谜",   "level": "", "kind": "武器"},
}

FIVE_STAR_IDS = {"1501", "1502", "1503", "1504", "1505", "1506", "1507", "1508", "1509"}


def is_weapon_id(code):
    return str(code).startswith("12") and str(code).isdigit() and len(str(code)) >= 8


def is_five_star_id(code):
    """5★ 角色：已知 1501-1509；以后出新 5★（15xx 新段）也自动算进来。"""
    code = str(code)
    return code in FIVE_STAR_IDS or (len(code) == 4 and code.startswith("15") and code.isdigit())


def is_kept_id(code):
    """只保留 5★ 角色 + 武器。"""
    return is_five_star_id(code) or is_weapon_id(code)


def item_meta(code):
    """S 码 → 站点条目。表里没有的新角色/新武器也给一个可用条目（不丢、能点选）。"""
    code = str(code)
    meta = SITE_ITEMS.get(code)
    if meta:
        return meta
    if is_weapon_id(code):
        return {"code": "S" + code, "name": "新武器 " + code, "level": "待补名字", "kind": "武器"}
    return {"code": "S" + code, "name": "新角色 " + code, "level": "待补名字", "kind": "角色"}


# ---------------------------------------------------------------- 读账号
def load_completed(path=ACC_FILE):
    """读完成账号.txt（Tab 分隔）。列数会随协议版本变（32/33/35），按 sp_store.STORE_COLUMNS 对齐。

    不能写死列数：2026-12-18 协议又加了 udid/device_profile 两列（35 列），
    写死 33 读出来 0 行 → watch 推出「0 账号」，把站点覆盖没了。
    兜底：按列数剥掉/补上尾部列，保证 roleId/statistics 这些关键列永远在正确位置。
    """
    rows = []
    try:
        cols = list(COLS)
        try:
            import sys as _sys
            _core = os.path.join(ROOT, "core")
            if _core not in _sys.path:
                _sys.path.insert(0, _core)
            import sp_store  # 协议自己维护的列定义
            sc = list(getattr(sp_store, "STORE_COLUMNS", []) or [])
            if len(sc) >= 20 and "statistics" in sc and "roleId" in sc:
                cols = sc
        except Exception:
            pass
        n = len(cols)
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if not line.strip():
                    continue
                parts = line.split("\t")
                if len(parts) >= n:
                    rows.append(dict(zip(cols, parts[:n])))
                elif len(parts) >= 24:
                    # 列数比当前定义少：按顺序补空（前 24 列是固定的账号/统计列）
                    rows.append(dict(zip(cols[:len(parts)], parts)))
    except Exception:
        return rows
    return rows


def load_rows(path):
    """读导出的账号 txt：32 列 Tab（完成账号.txt 格式）或 邮箱----密码----组合 也能认。

    导出格式里组合列一般就是 32 列的第 5 列；如果只有 2/3 段，第 3 段是组合。
    """
    try:
        rows = load_completed(path)
    except Exception:
        rows = []
    if rows:
        return rows
    out = []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("----") if "----" in line else line.split("\t")
            parts = [p.strip() for p in parts]
            comb = ""
            for p in parts:
                if p.startswith("S") and "-" in p:
                    comb = p
                    break
            if not comb:
                continue
            # 2/3 段导出兜底：只有组合，没有 statistics
            rec = {k: "" for k in COLS}
            rec["mail"] = parts[0] if parts else ""
            rec["combination"] = comb
            rec["roleId"] = parts[1] if len(parts) > 1 and parts[1].isdigit() else (parts[0] if parts[0].isdigit() else "")
            if not rec["roleId"]:
                # 没有 roleId 的导出：用编号的 md5 前 9 位当稳定编号（不暴露邮箱）
                rec["roleId"] = "X" + hashlib.md5(rec["mail"].encode("utf-8")).hexdigest()[:9]
            st = {"combination": comb, "heroes": {}, "weapons": {}}
            for tok in comb.split("-"):
                tok = tok.strip()
                if not tok.startswith("S"):
                    continue
                code = tok[1:]
                if not is_kept_id(code):
                    continue
                if is_weapon_id(code):
                    st["weapons"][code] = st["weapons"].get(code, 0) + 1
                else:
                    e = st["heroes"].setdefault(code, {"star": 5, "count": 0})
                    e["count"] += 1
            rec["statistics"] = json.dumps(st, ensure_ascii=False)
            out.append(rec)
    return out


def _json(text, default):
    try:
        v = json.loads(text or "null")
        return v if isinstance(v, dict) else default
    except Exception:
        return default


def parse_accounts(rows):
    """→ (records, skipped_no_5star)"""
    out = []
    skipped = 0
    for r in rows:
        st = _json(r.get("statistics"), {})
        heroes = st.get("heroes") or {}
        weapons = st.get("weapons") or {}

        counts = {}   # S码 -> 份数
        for k, v in heroes.items():
            k = str(k)
            star = v.get("star") if isinstance(v, dict) else None
            # 按星级判：star=5 一律收（以后出新 5★ 角色也不用改表）；旧数据没写 star 时按 15xx 兜底
            if not ((star == 5) or (star is None and is_five_star_id(k))):
                continue
            n = int(v.get("count", 1) or 1) if isinstance(v, dict) else int(v or 1)
            counts[k] = counts.get(k, 0) + max(1, n)
        for k, v in weapons.items():
            k = str(k)
            if not is_kept_id(k):
                continue
            n = v if isinstance(v, int) else int((v or {}).get("count", 1) or 1)
            counts[k] = counts.get(k, 0) + max(1, n)

        if not counts:
            skipped += 1
            continue

        role_id = str(r.get("roleId") or "").strip()
        if not role_id:
            continue

        role_images = []
        dup_items = []
        for code, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            meta = item_meta(code)
            if n > 1:
                dup_items.append("%s×%d" % (meta["name"], n))
            # 和参考站一致：每份都出一张卡（不合并），重复的标 dup + copy 序号
            # 压缩：name/img/level 只放在 catalog 里（按 code 查），账号里不再重复存；
            # 老页面 app.js 有 roleByCode 兜底（entry.name || known.name），照常显示
            for i in range(1, n + 1):
                item = {
                    "code": meta["code"],
                    "s": code,
                    "count": n,
                    "copy": i,
                }
                if n > 1:
                    item["dup"] = True
                role_images.append(item)

        total_units = sum(counts.values())
        rec = {
            "code": role_id,
            "machine": machine_tag(),
            "district": "亚服",
            "user_role_number": total_units,
            "text": ("重复：" + "、".join(dup_items)) if dup_items else "",
            "add_time": str(r.get("time") or r.get("registered_at") or "")[:16],
            "update_time": str(r.get("updated") or r.get("time") or "")[:16],
            "user_imgurl": "",
            "role_images": role_images,
            "dup": bool(dup_items),
        }
        out.append(rec)
    return out, skipped


# ---------------------------------------------------------------- 站点数据
def catalog_from_accounts(accounts):
    """目录只收录实际有账号拥有的条目（和 GF2 的「筛选栏只显示实际拥有」一致）。

    name/img/level 只在这里存一份（账号 role_images 里只留 s），页面按 s/code 从 catalog 查。
    """
    owned = {}
    for r in accounts:
        seen_in_acc = set()
        for it in (r.get("role_images") or []):
            s = str(it.get("s") or "")
            key = it.get("code") or s
            if not key:
                continue
            if key not in owned:
                meta = item_meta(s) if s else {}
                code = it.get("code") or meta.get("code", "")
                owned[key] = {
                    "name": it.get("name") or meta.get("name", ""),
                    "code": code,
                    "level": it.get("level") if it.get("level") is not None else meta.get("level", ""),
                    "img": it.get("img") or (("assets/catalog/%s.jpg" % code)
                                             if str(code).startswith("SST_") else "assets/placeholder.svg"),
                    "category": "武器" if is_weapon_id(s) else "角色",
                    "s": s,
                    "accounts": 0,
                }
            if key not in seen_in_acc:
                owned[key]["accounts"] += 1
                seen_in_acc.add(key)
    return sorted(owned.values(), key=lambda x: (-x["accounts"], x["s"]))


def build_site_data(records):
    accounts = list(records)
    return {
        "updated": time.strftime("%Y-%m-%d %H:%M"),
        "source": "协议完成账号 · 仅 5★ 角色与武器",
        "notice": "只展示 5★ 角色和武器；同一账号重复持有会标“重复 ×N”；点条目可筛出对应账号（编号=角色ID）。",
        "catalog": catalog_from_accounts(accounts),
        "accounts": accounts,
    }


def write_local(data):
    os.makedirs(os.path.dirname(DATA_JSON), exist_ok=True)
    with open(DATA_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    # 站点静态目录：
    #   data.json —— 站点前端 fetch 这个（R2 直出，没有 1MB 限制）
    #   data.js   —— 老页面/本地预览用（保留兼容，不再被前端引用）
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    site_dir = os.path.join(SITE_DIR, "silver-city")
    os.makedirs(site_dir, exist_ok=True)
    data_json = os.path.join(site_dir, "data.json")
    with open(data_json, "w", encoding="utf-8") as f:
        f.write(body)
    js = "window.SILVER_DATA = " + body + ";\n"
    data_js = os.path.join(site_dir, "data.js")
    with open(data_js, "w", encoding="utf-8") as f:
        f.write(js)
    return data_json


# ---------------------------------------------------------------- 推送
def collect_files():
    """本地 site/ → {仓库路径: bytes}（只推 silver-city 相关）。

    站点数据现在用 data.json（R2 直出，无 1MB 限制）——data.js 一起推只为兼容老页面。
    """
    files = {}
    for rel in ("silver-city/data.json",
                "silver-city/data.js",
                "silver-city/index.html",
                "silver-city/assets/app.js",
                "silver-city/assets/style.css",
                "silver-city/assets/catalog.json"):
        p = os.path.join(SITE_DIR, rel)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                files[REPO_PREFIX + rel] = f.read()
    return files


def parse_site_data(text):
    """站点数据文本 → dict。同时兼容 data.json（纯 JSON）和 data.js（window.SILVER_DATA = ...）。"""
    t = (text or "").strip()
    if not t:
        raise RuntimeError("数据为空")
    if t.startswith("{"):
        return json.loads(t)
    m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", t, re.S)
    if not m:
        raise RuntimeError("data.js 格式异常")
    return json.loads(m.group(1))


def fetch_remote_data(gp, repo, token, fresh=False, retries=5):
    """读远端站点数据 → dict；失败返回 None。

    优先读 hub/silver-city/data.json（R2 直出，不受 1MB 限制），
    读不到（老仓库还没这个文件）再退回 data.js。
    fresh=True 强制绕过 head sha 缓存（推送重试时必须重读最新）。
    网络抖动（DNS/连接重置）在这里重试，不要因为一次失败就放弃整轮推送。
    """
    import time as _t
    last = None
    for i in range(retries):
        try:
            for name in ("silver-city/data.json", "silver-city/data.js"):
                try:
                    raw = gp.fetch_file_text(repo, token, REPO_PREFIX + name, fresh=fresh)
                except Exception as e:
                    if "404" in str(e) or "Not Found" in str(e):
                        continue
                    raise
                if raw and raw.strip():
                    return parse_site_data(raw)
            raise RuntimeError("远端没有 data.json / data.js")
        except Exception as e:
            last = e
            if i < retries - 1:
                _t.sleep(1.5 + i * 1.5)
    return None


def load_banned(include_remote=True):
    """删除黑名单 = 本机 silver_banned.json + 仓库 hub/silver-city/banned.json（共享，哪台机器删的都不再推上来）。

    include_remote=False 时不发网络请求（离线检查用）。
    """
    out = set()
    p = os.path.join(HERE, "silver_banned.json")
    try:
        with open(p, encoding="utf-8") as f:
            out |= {str(x).strip() for x in json.load(f).get("banned", []) if str(x).strip()}
    except Exception:
        pass
    if include_remote:
        try:
            import r2_push as gp
            repo, token = gp.load_config()
            if repo and token:
                raw = gp.fetch_file_text(repo, token, "hub/silver-city/banned.json")
                out |= {str(x).strip() for x in json.loads(raw).get("banned", []) if str(x).strip()}
        except Exception:
            pass
    return out


def push_banned_file(files, banned=None):
    """把黑名单写进要推送的文件列表（共享给所有机器）。"""
    try:
        b = sorted(set(banned) if banned is not None else load_banned())
        files["hub/silver-city/banned.json"] = (
            json.dumps({"banned": b}, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    except Exception:
        pass
    return files


def compact_account(a):
    """把账号压成最小结构（data.js 越小越好，GitHub 免费仓库 1MB 软限制）。

    只留页面/删除工具真正要用的字段：
      code / machine / role_images
      role_images 仍是 list[dict]，但每项只有 s（角色ID）；count>1 才带 count；dup 才带 dup/copy。
    name/img/level 由 catalog 按 s 查；district 固定亚服不存；add_time/update_time 不存
    （1MB 能装 1 万个号以上，比带时间多装 40%）。
    """
    out = {
        "code": a.get("code", ""),
        "machine": a.get("machine", ""),
        "role_images": [],
    }
    if a.get("text"):
        out["text"] = a["text"]
    if a.get("dup"):
        out["dup"] = True
    for r in (a.get("role_images") or []):
        s = str(r.get("s") or "")
        it = {"s": s}
        try:
            n = int(r.get("count", 1) or 1)
        except Exception:
            n = 1
        if n > 1:
            it["count"] = n
        if r.get("dup"):
            it["dup"] = True
            it["copy"] = r.get("copy", 1)
        out["role_images"].append(it)
    return out


def merge_with_remote(remote, local_data, mine):
    """与远端合并。唯一键 = 编号(code = roleId，一个账号一个号，全局唯一)：

    - 别的机器的记录原样保留 —— 本机推送永远不删别人的账号（不能覆盖）；
    - 同编号 → 用本地最新结果整条替换（重跑一遍 = 覆盖这个号当前的角色）；
    - 编号不会重复出现（同号只留一条）；
    - machine 只是来源标签，带不带都不影响合并；
    - 本地删除黑名单（silver_banned.json）里的编号不推上来。
    """
    banned = load_banned()
    merged = {}
    for a in (remote or {}).get("accounts") or []:
        code = str(a.get("code") or "").strip()
        if not code or code in banned:
            continue
        rec = dict(a)
        rec["code"] = code
        rec["machine"] = normalize_machine(a.get("machine"))
        merged[code] = rec
    for a in local_data.get("accounts") or []:
        code = str(a.get("code") or "").strip()
        if not code or code in banned:
            continue
        rec = dict(a)
        rec["code"] = code
        rec["machine"] = normalize_machine(a.get("machine")) or normalize_machine(mine)
        # 重跑覆盖：update_time 用新的，add_time 保留首次上传时间
        try:
            old_add = str((merged.get(code) or {}).get("add_time") or "").strip()
            if old_add and old_add <= str(rec.get("update_time") or ""):
                rec["add_time"] = old_add
        except Exception:
            pass
        merged[code] = rec
    # 全部压成精简结构（含别的机器推上来的旧格式记录）
    accounts = [compact_account(a) for a in sorted(merged.values(), key=lambda x: str(x.get("code")))]

    # 自适应缩体积：data.js 必须 < 1MB（GitHub contents API 对 >1MB 文件不给 content）。
    # 账号涨到快 1MB 时，先自动丢掉 add_time / text（页面不显示时间而已，筛选不受影响）。
    def _jsize(accs):
        return len(("window.SILVER_DATA = " + json.dumps(
            {"accounts": accs, "catalog": catalog_from_accounts(accs)},
            ensure_ascii=False, separators=(",", ":")) + ";\n").encode("utf-8"))

    if _jsize(accounts) > 930000:
        for a in accounts:
            a.pop("add_time", None)
            a.pop("text", None)
    return {
        "updated": local_data.get("updated") or time.strftime("%Y-%m-%d %H:%M"),
        "source": local_data.get("source") or "协议完成账号 · 仅 5★ 角色与武器",
        "notice": local_data.get("notice") or "",
        "catalog": catalog_from_accounts(accounts),
        "accounts": accounts,
    }


def collect_creds(rows):
    """从账号行里抽 编号 → [邮箱, 游戏密码, 邮箱密码]（只在本机加密后进仓库，网页 data.js 不碰）。"""
    out = {}
    for r in rows:
        rid = str(r.get("roleId") or "").strip()
        if not rid:
            continue
        mail = str(r.get("mail") or "").strip()
        if "@" not in mail:
            continue
        out[rid] = [mail, str(r.get("password") or "").strip(),
                    str(r.get("mail_password") or "").strip()]
    return out


def push(data, quiet=False, creds_rows=None, attempts=6):
    """推一次。每轮都重新读远端再合并（并发冲突时重来，不会把别的机器的号盖掉）。

    远端读不到（网络/权限）直接报错，绝不拿本地数据当全量去覆盖。
    """
    import r2_push as gp
    import random

    repo, token = gp.load_config()
    if not repo or not token:
        raise SystemExit("未配置 R2：web/r2_config.json 需要 {\"base\": \"https://...\", \"token\": \"...\"}")

    mine = machine_tag()
    last = None
    for attempt in range(attempts):
        remote = fetch_remote_data(gp, repo, token, fresh=True)
        if remote is None:
            raise RuntimeError("读远端站点数据失败（网络/权限），已取消推送，避免覆盖别人的账号")
        merged = merge_with_remote(remote, data, mine)
        # 本机数据以合并后的为准（本地 data.js 也同步成站点全量，方便本地预览）
        write_local(merged)

        files = collect_files()
        push_banned_file(files)

        # 凭据（加密，单独一个文件，网页不加载它）：只存仍在网页上的编号
        try:
            import silver_creds as sc
            keep = [a.get("code") for a in merged["accounts"]]
            remote_creds = sc.fetch_remote(gp, repo, token, fresh=True)
            local_creds = collect_creds(creds_rows or [])
            all_creds = sc.merge_creds(remote_creds, local_creds, keep)
            if all_creds:
                blob = sc.encode_for_push(all_creds)
                if blob:
                    files["hub/silver-city/creds.enc"] = blob
        except Exception:
            pass

        # hub 首页不再显示账号数量（缩页面、少一次 API 往返），这里不再改 hub/index.html

        if not quiet:
            print("  仓库:", repo, " 本机标识:", mine,
                  " 第 %d 次尝试" % (attempt + 1))
            print("  远端账号:", len((remote or {}).get("accounts") or []),
                  " 合并后:", len(merged["accounts"]), " 目录条目:", len(merged["catalog"]))

        msg = "silver: %d accounts, %d items (machine %s)" % (
            len(merged["accounts"]), len(merged["catalog"]), mine)
        try:
            sha = gp.push_files(repo, token, files, message=msg, branch="main", retries=1)
            if not quiet:
                print("  ✅ etag=%s" % sha[:10])
            return sha
        except RuntimeError as e:
            s = str(e)
            if ("422" in s or "409" in s or "fast forward" in s
                    or "网络错误" in s or "冲突" in s) and attempt < attempts - 1:
                last = e
                time.sleep(1.2 + attempt * 1.2 + random.random())
                continue
            raise
    raise RuntimeError("推送重试 %d 次仍失败（最后一次：%s）" % (attempts, last))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只看数据不写不推")
    ap.add_argument("--local", action="store_true", help="只生成 data.js，不推送")
    ap.add_argument("--from", dest="src", default="",
                    help="从导出的完成账号 txt 读（32 列 Tab 或 邮箱----密码 均可）")
    a = ap.parse_args()

    rows = load_rows(a.src) if a.src else load_completed()
    records, skipped = parse_accounts(rows)
    data = build_site_data(records)

    print("=" * 64)
    print("白银之城 完成账号 → 自选网页（只推 5★ 角色 + 武器）")
    print("=" * 64)
    print("  完成账号:", len(rows), " 有 5★/武器:", len(records), " 跳过(无 5★/武器):", skipped)
    dup = [r for r in records if r["dup"]]
    print("  含重复的账号:", len(dup))
    for r in dup:
        print("    ", r["code"], r["text"])
    cnt = {}
    for r in records:
        for it in r["role_images"]:
            nm = it.get("name") or item_meta(str(it.get("s") or "")).get("name") or it.get("s", "?")
            cnt[nm] = cnt.get(nm, 0) + int(it.get("count", 1) or 1)
    print("  条目分布:")
    for n, c in sorted(cnt.items(), key=lambda kv: -kv[1]):
        print("     %-14s %d" % (n, c))
    print("  前 2 条:")
    for r in records[:2]:
        print("    ", r["code"], r["text"],
              [(it.get("name") or item_meta(str(it.get("s") or "")).get("name") or it.get("s", "?"),
                it.get("count", 1)) for it in r["role_images"]])

    if a.dry:
        print("  [--dry] 不写不推")
        return

    p = write_local(data)
    print("  已写:", p)
    if a.local:
        return

    print("  推送 GitHub …")
    push(data, creds_rows=rows)


if __name__ == "__main__":
    main()
