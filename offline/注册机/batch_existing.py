# -*- coding: utf-8 -*-
"""
批量注册已有邮箱（outlook / hotmail 等）—— 给注册机的「批量注册微软邮箱」按钮用。

输入文件格式（和账号_纯数据.txt 一样）：
    邮箱----游戏密码----邮箱密码----取件api地址

流程：读每一行 → 发码 mailCode2(register) → 从取件 API 拿 6 位码 → register_app → 写 out。

取件 API 支持两种：
  1) xiongmaodianjing.top:  GET https://mail.xiongmaodianjing.top/api/fetch/<email>/<n>
        → {"status":"success","emails":[{"date","subject","from","html_body","text_body"}]}
  2) b2u.me:  先 GET 页面解析出真实 API（bsh.bhdata.com:30015/...）再 GET
        → {"code":0,"data":{"result":"<html>"}}

用法：
    python batch_existing.py <账号文件>
    python batch_existing.py <账号文件> --limit 5 --workers 2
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

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
BASE = 'https://login.elementagames.com/v3'
DC_APP_ID = 'silver_androiden_prod'
APP_ID = 'silver'
PASSWORD = 'Abc123456'
OUT = os.path.join(HERE, 'out')
_lock = threading.Lock()


def log(msg):
    line = '[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg)
    with _lock:
        print(line, flush=True)
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, 'existing.log'), 'a', encoding='utf-8') as f:
            f.write(line + '\n')


# ---------------------------------------------------------------- 取件
def _xmdj_fetch(email, timeout=25):
    """xiongmaodianjing.top 取件"""
    r = _S.get('https://mail.xiongmaodianjing.top/api/fetch/%s/10' % email,
                     headers={'User-Agent': UA}, timeout=timeout)
    j = r.json()
    ems = j.get('emails') or []
    out = []
    for e in ems:
        out.append({
            'date': e.get('date') or '',
            'subject': e.get('subject') or '',
            'from': e.get('from') or '',
            'html': e.get('html_body') or '',
            'text': e.get('text_body') or '',
        })
    return out


def _b2u_resolve(entry_url, timeout=25):
    r = _S.get(entry_url, headers={'User-Agent': UA}, timeout=timeout)
    m = re.search(r"url:\s*'(https://[^']+)'\s*\+\s*encodeURI\('([^']*)'\)\s*\+\s*\"/\"", r.text)
    if not m:
        return None
    return m.group(1) + m.group(2)


def _b2u_fetch(entry_url, timeout=25):
    api = _b2u_resolve(entry_url, timeout)
    if not api:
        return []
    r = _S.get(api, headers={'User-Agent': UA}, timeout=timeout)
    j = r.json()
    if j.get('code') != 0:
        return []
    html = (j.get('data') or {}).get('result') or ''
    ts = ''
    m = re.search(r'发送时间：</span>([^<]+)', html)
    if m:
        ts = m.group(1).strip()
    return [{'date': ts, 'subject': 'Email Verification Code Notification',
             'from': '', 'html': html, 'text': ''}]


def fetch_mails(entry_url, email, timeout=25):
    """按取件地址判断用哪个源"""
    if 'xiongmaodianjing' in entry_url:
        return _xmdj_fetch(email, timeout)
    return _b2u_fetch(entry_url, timeout)


def extract_code(html, text=''):
    txt = (text or '') + ' ' + (html or '')
    txt = re.sub(r'<[^>]+>', ' ', txt)
    txt = re.sub(r'\s+', ' ', txt)
    m = re.search(r'(?:验证码|code|verification)[^\d]{0,40}(\d{6})', txt, re.I)
    if m:
        return m.group(1)
    m = re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
    return m.group(1) if m else None


# ---------------------------------------------------------------- 注册
def new_udid():
    import random
    return ''.join(random.choice('0123456789abcdef') for _ in range(16))


def register_one(email, game_pw, entry_url, baseline=None):
    """发码 → 轮询取码 → register。baseline=发码前最新邮件的时间戳"""
    rec = {'ts': datetime.now().isoformat(timespec='seconds'), 'mail': email,
           'mail_pw': '', 'mailbox': 'existing', 'entry': entry_url}
    udid = new_udid()
    rec['udid'] = udid
    cli = LysClient(udid=udid, base=BASE, dc_app_id=DC_APP_ID, app_id=APP_ID,
                    service='app', server_pub=APP_PUB_B64, retries=2)
    try:
        r1 = cli.send_mail_code_app(email)
    except Exception as e:
        rec['status'] = 'net_fail'
        rec['detail'] = '%s: %s' % (type(e).__name__, str(e)[:100])
        return rec
    rec['mailcode'] = {'code': r1.get('code'), 'message': r1.get('message')}
    if r1.get('code') != 0:
        rec['status'] = 'sendcode_fail'
        return rec

    code = None
    for _ in range(25):
        time.sleep(2.5)
        try:
            mails = fetch_mails(entry_url, email)
        except Exception:
            continue
        for m in mails:
            d = m.get('date') or ''
            if baseline and d and d <= baseline:
                continue
            c = extract_code(m.get('html'), m.get('text'))
            if c:
                code = c
                break
        if code:
            break
    rec['code'] = code
    if not code:
        rec['status'] = 'no_code'
        return rec

    r2 = cli.register_app(email, game_pw, code)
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


def load_rows(path):
    rows = []
    with open(path, encoding='utf-8-sig') as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith('#'):
                continue
            p = [x.strip() for x in re.split(r'-{3,}', ln)]
            if len(p) < 4 or '@' not in p[0]:
                continue
            rows.append({'mail': p[0], 'game_pw': p[1], 'mail_pw': p[2], 'entry': p[3]})
    return rows


def run_batch(rows, workers=2, on_result=None, stop_event=None):
    """批量跑，返回 (ok, fail)。on_result(rec) 回调每条结果。"""
    ok = fail = 0

    def work(r):
        if stop_event is not None and stop_event.is_set():
            return {'mail': r['mail'], 'status': 'stopped'}
        try:
            try:
                ms = fetch_mails(r['entry'], r['mail'])
                base = max((m.get('date') or '') for m in ms) if ms else ''
            except Exception:
                base = ''
            rec = register_one(r['mail'], r['game_pw'], r['entry'], baseline=base)
            rec['mail_pw'] = r.get('mail_pw', '')
            rec['game_pw'] = r.get('game_pw', '')
            rec['entry'] = r.get('entry', '')
            return rec
        except Exception as e:
            return {'mail': r['mail'], 'status': 'exception',
                    'error': '%s: %s' % (type(e).__name__, e)}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(work, r) for r in rows]
        for fut in as_completed(futs):
            rec = fut.result()
            st = rec.get('status')
            with _lock:
                with open(os.path.join(OUT, 'existing_results.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            if st == 'ok':
                ok += 1
                # 成功号写 out/existing_registered.txt：邮箱----游戏密码----邮箱密码----api
                with _lock:
                    with open(os.path.join(OUT, 'existing_registered.txt'), 'a', encoding='utf-8') as f:
                        f.write('%s----%s----%s----%s\n' % (
                            rec.get('mail'), rec.get('game_pw') or PASSWORD,
                            rec.get('mail_pw') or '', rec.get('entry') or ''))
                    try:
                        _sd = os.path.join(os.path.dirname(HERE), 'accounts')
                        os.makedirs(_sd, exist_ok=True)
                        with open(os.path.join(_sd, '_incoming.txt'), 'a', encoding='utf-8') as f:
                            f.write('%s----%s----%s\n' % (
                                rec.get('mail'), rec.get('game_pw') or PASSWORD,
                                rec.get('mail_pw') or ''))
                    except Exception:
                        pass
            else:
                fail += 1
            if on_result:
                try:
                    on_result(rec)
                except Exception:
                    pass
    return ok, fail


def main():
    if len(sys.argv) < 2:
        print('用法: python batch_existing.py <账号文件> [--limit N] [--workers N]')
        return
    path = sys.argv[1]
    limit = 0
    workers = 2
    args = sys.argv[2:]
    for i, a in enumerate(args):
        if a == '--limit' and i + 1 < len(args):
            limit = int(args[i + 1])
        if a == '--workers' and i + 1 < len(args):
            workers = int(args[i + 1])
    rows = load_rows(path)
    if limit:
        rows = rows[:limit]
    log('读到 %d 个号 <- %s' % (len(rows), path))

    t0 = time.time()
    idx = [0]

    def on_result(rec):
        idx[0] += 1
        st = rec.get('status')
        if st == 'ok':
            log('[%d/%d] OK %s sdkUid=%s' % (idx[0], len(rows), rec['mail'], rec.get('sdkUid')))
        else:
            log('[%d/%d] FAIL %s %s %s' % (idx[0], len(rows), rec.get('mail'), st,
                                           str(rec.get('detail') or rec.get('error') or '')[:80]))

    ok, fail = run_batch(rows, workers, on_result)
    log('完成 成功 %d / 失败 %d，耗时 %.0fs' % (ok, fail, time.time() - t0))


if __name__ == '__main__':
    main()
