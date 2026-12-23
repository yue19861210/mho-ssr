# -*- coding: utf-8 -*-
"""批量注册「已有邮箱」（未注册的 heliwang 自建邮箱 / mail.tm / tempmail.plus）。

输入文件格式（每行）：
    邮箱----邮箱密码      （只有 2 段，自建邮箱未注册清单就是这个格式）
    邮箱----游戏密码----邮箱密码（3 段；游戏密码用这个，没有就用统一 Abc123456）
    邮箱                  （1 段，用统一密码）

取码：
    自建邮箱 -> 直接问 Cloudflare Worker 的 /api/code（不用 api 地址）
    tempmail.plus -> 用公开 API
    其它域名（outlook/hotmail）-> 走 batch_existing 的 xiongmaodianjing / b2u 取件
"""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

_S = requests.Session()
# 断网根因：requests 会读 Windows 系统代理(127.0.0.1:7890=mihomo 单节点)，
# 测试流量全钻进用户的代理隧道把它打满 -> 用户断网。这里强制直连（要代理就显式传）。
_S.trust_env = False
_S.proxies = {"http": None, "https": None}


try:
    import ssl_cache  # 共享 SSLContext（CA 只加载一次，省 CPU）
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'core'))
sys.path.insert(0, HERE)

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from sp_reg.core import LysClient, APP_PUB_B64

BASE = 'https://login.elementagames.com/v3'
DC_APP_ID = 'silver_androiden_prod'
APP_ID = 'silver'
PASSWORD = 'Abc123456'
OUT = os.path.join(HERE, 'out')

# 离线客户端账号库目录（边跑边注册：成功一个号就往这里喂一个）
_SILVER_STORE = os.path.join(os.path.dirname(HERE), 'accounts')


def _feed_offline(mail, game_pw, mail_pw):
    """成功号写进 SilverOffline/accounts/_incoming.txt，离线 GUI 每秒捡走导入待用库。"""
    try:
        os.makedirs(_SILVER_STORE, exist_ok=True)
        with open(os.path.join(_SILVER_STORE, '_incoming.txt'), 'a', encoding='utf-8') as f:
            f.write('%s----%s----%s\n' % (mail, game_pw, mail_pw or ''))
    except Exception:
        pass

_lock = threading.Lock()

# 自建邮箱 worker 配置（可用环境变量或 config 覆盖）
SH_URL = os.environ.get('SILVER_SH_URL',
                        'https://silver-mail.peng360317yin162.workers.dev')
SH_DOMAIN = os.environ.get('SILVER_SH_DOMAIN', 'heliwang.asia')
SH_TOKEN = os.environ.get('SILVER_SH_TOKEN', 'silver-mail-admin-2026')


def log(msg):
    line = '[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg)
    with _lock:
        print(line, flush=True)
        try:
            os.makedirs(OUT, exist_ok=True)
            with open(os.path.join(OUT, 'reregister.log'), 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except Exception:
            pass


# ---------------------------------------------------------------- 取码
# 国内直连 workers.dev 经常被墙（ConnectTimeout）。取码/建邮箱都要先直连试一下，
# 不行就走代理池（和游戏那一跳共用 silver_autoreg 的池子）。
def _http_get(url, params=None, timeout=12, tries=3):
    """先直连；超时/失败就换代理池里的出口重试。返回 requests.Response 或 None。"""
    last = None
    for i in range(tries):
        try:
            return _S.get(url, params=params, timeout=timeout)
        except Exception as e:
            last = e
        # 直连失败 -> 拿一个代理
        px = None
        try:
            import silver_autoreg as AR
            px = AR.pick_proxy()
        except Exception:
            pass
        if not px:
            continue
        try:
            r = _S.get(url, params=params, timeout=timeout,
                             proxies={'http': px, 'https': px}, verify=False)
            return r
        except Exception as e:
            last = e
            try:
                import silver_autoreg as AR
                AR.mark_proxy_bad(px)
            except Exception:
                pass
    return None


def _selfhost_wait_code(addr, tries=25, delay=2.0):
    for _ in range(tries):
        time.sleep(delay)
        r = _http_get(SH_URL + '/api/code', params={'token': SH_TOKEN, 'email': addr}, timeout=12, tries=2)
        if r is None:
            continue
        try:
            j = r.json()
        except Exception:
            continue
        vc = (j.get('verify_code') or '').strip()
        if re.fullmatch(r'\d{6}', vc):
            return vc
    return None


def _tempmail_wait_code(addr, tries=25, delay=2.5):
    for _ in range(tries):
        time.sleep(delay)
        r = _http_get('https://tempmail.plus/api/mails', params={'email': addr, 'limit': 20}, timeout=12, tries=2)
        if r is None:
            continue
        try:
            obj = r.json()
        except Exception:
            continue
        for m in (obj.get('mail_list') or []):
            r2 = _http_get('https://tempmail.plus/api/mails/%s' % m.get('mail_id'),
                           params={'email': addr, 'limit': 1}, timeout=12, tries=2)
            if r2 is None:
                continue
            try:
                d = r2.json()
            except Exception:
                continue
            txt = (d.get('text') or '') + ' ' + (d.get('html') or '')
            mm = re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
            if mm:
                return mm.group(1)
    return None


def _wait_code(addr, entry_url=None):
    """按域名选取码方式。entry_url 有值（微软那种取件 API）就优先用它。"""
    dom = addr.split('@')[-1].lower()
    if entry_url:
        import batch_existing as BE
        for _ in range(25):
            time.sleep(2.5)
            try:
                ms = BE.fetch_mails(entry_url, addr)
            except Exception:
                continue
            for m in ms:
                c = BE.extract_code(m.get('html'), m.get('text'))
                if c:
                    return c
        return None
    if dom == SH_DOMAIN or dom.endswith('.' + SH_DOMAIN):
        return _selfhost_wait_code(addr)
    if dom == 'mailto.plus':
        return _tempmail_wait_code(addr)
    return None


# ---------------------------------------------------------------- 读文件
def load_rows(path):
    """支持 1/2/3/4 段：
       邮箱
       邮箱----邮箱密码
       邮箱----游戏密码----邮箱密码
       邮箱----游戏密码----邮箱密码----取件API
    """
    rows = []
    with open(path, encoding='utf-8-sig') as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith('#'):
                continue
            p = [x.strip() for x in re.split(r'-{3,}', ln)]
            if '@' not in p[0]:
                continue
            mail = p[0]
            game_pw = PASSWORD
            mail_pw = ''
            entry = ''
            if len(p) == 2:
                mail_pw = p[1]
            elif len(p) == 3:
                game_pw = p[1] or PASSWORD
                mail_pw = p[2]
            elif len(p) >= 4:
                game_pw = p[1] or PASSWORD
                mail_pw = p[2]
                entry = p[3]
            rows.append({'mail': mail, 'game_pw': game_pw, 'mail_pw': mail_pw, 'entry': entry})
    return rows


# ---------------------------------------------------------------- 注册单个
def register_one(mail, game_pw, mail_pw='', entry_url='', proxy=None):
    """注册已有邮箱。proxy 是首选的出口（可为 None=直连）。

    出口挂了会依次换（和 silver_autoreg.register_one 一样的候选/冷却/兜底逻辑）：
    最多 12 个出口，全挂且允许兜底时最后直连。
    """
    rec = {'ts': datetime.now().isoformat(timespec='seconds'), 'mail': mail,
           'mail_pw': mail_pw, 'game_pw': game_pw, 'entry': entry_url}
    udid = ''.join(__import__('random').choice('0123456789abcdef') for _ in range(16))
    rec['udid'] = udid

    # 候选出口：先用首选代理，立刻接直连兜底（直连是通的，不要卡在 12 个死代理上），
    # 然后再排其他代理（直连也失败时再换）。
    cands = [proxy] if proxy else [None]
    allow_direct = True
    try:
        import silver_autoreg as AR
        allow_direct = getattr(AR, '_ALLOW_DIRECT_FALLBACK', True)
        if proxy:
            rest = AR._candidate_proxies(first=proxy, n=12)
            rest = [p for p in rest if p != proxy]
            cands = [proxy] + ([None] if allow_direct else []) + rest
        else:
            cands = [None]
    except Exception:
        pass

    last_err = None
    cli = None
    r1 = None
    used_px = None
    for attempt, cpx in enumerate(cands):
        try:
            cli = LysClient(udid=udid, base=BASE, dc_app_id=DC_APP_ID, app_id=APP_ID,
                            service='app', server_pub=APP_PUB_B64, retries=1,
                            proxy=cpx or None, timeout=10)
            if cpx:
                cli.session.verify = False
            r1 = cli.send_mail_code_app(mail)
            used_px = cpx
            break
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:100])
            if cpx:
                try:
                    import silver_autoreg as AR
                    AR.mark_proxy_bad(cpx)
                except Exception:
                    pass
            rec['proxy_tried'] = rec.get('proxy_tried', 0) + 1
            if attempt + 1 < len(cands):
                time.sleep(0.3)
                continue
            rec['status'] = 'proxy_fail' if cpx else 'net_fail'
            rec['detail'] = last_err
            return rec
    rec['proxy'] = used_px or ''
    rec['mailcode'] = {'code': r1.get('code'), 'message': r1.get('message')}
    if r1.get('code') != 0:
        rec['status'] = 'sendcode_fail'
        return rec

    code = _wait_code(mail, entry_url)
    rec['code'] = code
    if not code:
        rec['status'] = 'no_code'
        return rec

    r2 = None
    for attempt in range(2):
        try:
            r2 = cli.register_app(mail, game_pw, code)
            break
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:100])
            if used_px:
                try:
                    import silver_autoreg as AR
                    AR.mark_proxy_bad(used_px)
                except Exception:
                    pass
            if attempt == 0 and allow_direct:
                # 换一个出口（或直连）重试注册
                try:
                    import silver_autoreg as AR
                    nxt = AR.pick_proxy()
                except Exception:
                    nxt = None
                if nxt:
                    cli = LysClient(udid=udid, base=BASE, dc_app_id=DC_APP_ID, app_id=APP_ID,
                                    service='app', server_pub=APP_PUB_B64, retries=1, proxy=nxt)
                    cli.session.verify = False
                    used_px = nxt
                    rec['proxy'] = nxt
                    continue
                if not used_px:
                    pass
            rec['status'] = 'proxy_fail' if used_px else 'net_fail'
            rec['detail'] = last_err
            return rec
    rec['register'] = {'code': r2.get('code'), 'message': r2.get('message')}
    if r2.get('code') == 0 and isinstance(r2.get('data'), dict):
        d = r2['data']
        rec['status'] = 'ok'
        rec['sdkUid'] = d.get('sdkUid')
        rec['channelUid'] = d.get('channelUid')
        rec['passportId'] = d.get('passportId')
    else:
        rec['status'] = 'register_fail'
        rec['detail'] = json.dumps(r2, ensure_ascii=False)[:300]
    return rec


def run_batch(rows, workers=4, on_result=None, stop_event=None):
    ok = fail = 0
    import random as _rnd

    def work(r):
        if stop_event is not None and stop_event.is_set():
            return {'mail': r['mail'], 'status': 'stopped'}
        # 首选出口从池子拿（拿不到就 None=直连）；后续换出口在 register_one 里做
        px = None
        try:
            import silver_autoreg as AR
            px = AR.pick_proxy()
        except Exception:
            pass
        try:
            return register_one(r['mail'], r['game_pw'], r.get('mail_pw', ''),
                                r.get('entry', ''), proxy=px or None)
        except Exception as e:
            return {'mail': r['mail'], 'status': 'exception',
                    'error': '%s: %s' % (type(e).__name__, e)}

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(work, r) for r in rows]
        for fut in as_completed(futs):
            rec = fut.result()
            st = rec.get('status')
            with _lock:
                with open(os.path.join(OUT, 'reregister_results.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            if st == 'ok':
                ok += 1
                with _lock:
                    with open(os.path.join(OUT, 'reregister_ok.txt'), 'a', encoding='utf-8') as f:
                        f.write('%s----%s----%s\n' % (rec['mail'], rec.get('game_pw', PASSWORD),
                                                      rec.get('mail_pw', '')))
                    _feed_offline(rec['mail'], rec.get('game_pw', PASSWORD), rec.get('mail_pw', ''))
            else:
                fail += 1
            if on_result:
                try:
                    on_result(rec)
                except Exception:
                    pass
    return ok, fail
