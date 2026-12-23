# -*- coding: utf-8 -*-
"""silver_watch.py —— 定时把完成账号里的 5★/武器推到自选网页（不阻塞脱机）

用法：
    python silver_watch.py                # 每 10 分钟推一次
    python silver_watch.py --interval 10  # 每 10 分钟
    python silver_watch.py --once         # 只推一次
    python silver_watch.py --dry          # 只看不推

数据源：..\accounts\完成账号.txt（只读，不碰账号库写盘）
规则：只推 5★ 角色 + 武器；重复持有标 dup；账号编号 = roleId
机器号：环境变量 SILVER_MACHINE > web/machine.txt > config/gui_settings.json 的 machine
"""
import argparse
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import silver_web_push as sw

STATE_FILE = os.path.join(HERE, "silver_data", "_push_state.json")
LOG_FILE = os.path.join(HERE, "silver_data", "watch.log")


def _log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _signature(data):
    """本机账号集合 + 条目计数 + 重复标记 → 判断有没有变化"""
    parts = []
    for a in data["accounts"]:
        parts.append([a["code"], a.get("machine", ""),
                      [(r["s"], r["count"], bool(r.get("dup"))) for r in a["role_images"]]])
    parts.sort()
    return json.dumps(parts, ensure_ascii=False, sort_keys=True)


def _load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(sig, sha, creds_sig=""):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"sig": sig, "commit": sha, "creds_sig": creds_sig,
                   "time": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    os.replace(tmp, STATE_FILE)


def _creds_sig(rows):
    """本机完成账号里的凭据指纹（编号→邮箱/密码），用于判断要不要补传凭据。"""
    parts = []
    for r in rows:
        rid = str(r.get("roleId") or "").strip()
        mail = str(r.get("mail") or "").strip()
        if not rid or "@" not in mail:
            continue
        parts.append("%s|%s|%s|%s" % (rid, mail, r.get("password") or "",
                                      r.get("mail_password") or ""))
    parts.sort()
    return hashlib.md5("\n".join(parts).encode("utf-8")).hexdigest()


def push_once(force=False, dry=False):
    rows = sw.load_completed()
    records, skipped = sw.parse_accounts(rows)
    data = sw.build_site_data(records)
    sig = _signature(data)
    csig = _creds_sig(rows)
    st = _load_state()
    changed = (st.get("sig") != sig) or (st.get("creds_sig") != csig)
    if not force and not changed:
        _log("无变化（%d 账号），跳过" % len(records))
        return False
    if st.get("sig") == sig:
        _log("账号无变化，但凭据有变化 → 补传凭据（%d 账号）" % len(records))
    else:
        _log("变化：%d 账号（跳过 %d 无 5★/武器） 机器号=%s"
             % (len(records), skipped, sw.machine_tag() or "(空)"))
    if dry:
        return False
    sw.write_local(data)
    # 顺手把本机完成账号里的凭据（邮箱/游戏密码/邮箱密码）加密并入 creds.enc——
    # 以前 watch 不传 creds_rows，导致只有 003/004 点过 GUI 上传才有凭据，别的机器提取不了
    sha = sw.push(data, quiet=True, creds_rows=rows)
    _save_state(sig, sha, csig)
    _log("✅ etag=%s" % sha[:10])
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force", action="store_true", help="忽略无变化判断，强制推一次")
    a = ap.parse_args()

    if a.once or a.dry:
        push_once(force=a.force, dry=a.dry)
        return
    _log("启动定时上传：每 %d 分钟，机器号=%s" % (a.interval, sw.machine_tag() or "(空)"))
    while True:
        try:
            push_once(force=a.force, dry=False)
        except Exception as e:
            _log("失败: %s: %s" % (type(e).__name__, e))
        time.sleep(max(1, a.interval) * 60)


if __name__ == "__main__":
    main()
