# -*- coding: utf-8 -*-
"""手动查码：给一个 mail.tm 邮箱，直接打印最新一封的验证码（自包含，不依赖 viewer）。

用法：
    python getcode.py 邮箱 邮箱密码
    python getcode.py 邮箱 邮箱密码 --all

说明：只对 mail.tm（@euploading.com）邮箱有用。Elementa 的“重新获取验证码”
不会换码（5 分钟内同码），所以这里查到的就是当前有效的那个码。
"""
import argparse
import datetime
import json
import re
import sys
import time

import requests

_S = requests.Session()
_S.trust_env = False
_S.proxies = {'http': None, 'https': None}
API = 'https://api.mail.tm'
CODE_RE = re.compile(r'(?<!\d)(\d{6})(?!\d)')


def _api(path, token=None, method='GET', body=None, timeout=20):
    h = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36'}
    if token:
        h['Authorization'] = 'Bearer ' + token
    if body is not None:
        h['Content-Type'] = 'application/json'
    last = ''
    for i in range(4):
        try:
            r = _S.request(method, API + path, headers=h, json=body, timeout=timeout)
            try:
                return r.status_code, r.json()
            except Exception:
                return r.status_code, {'_raw': r.text[:200]}
        except Exception as e:
            last = '%s: %s' % (type(e).__name__, str(e)[:80])
            time.sleep(1.5)
    return 599, {'message': last}


def _strip(s):
    s = re.sub(r'<(style|script)[\s\S]*?</\1>', ' ', s or '')
    s = re.sub(r'<br\s*/?>|</p>|</div>', '\n', s)
    s = re.sub(r'<[^>]+>', ' ', s)
    return re.sub(r'\s+', ' ', s)


def _ts(m):
    ca = (m or {}).get('createdAt') or ''
    try:
        return int(datetime.datetime.fromisoformat(ca.replace('Z', '+00:00')).timestamp())
    except Exception:
        return 0


def get(addr, pw, all_msgs=False):
    st, j = _api('/token', method='POST', body={'address': addr, 'password': pw})
    if st != 200 or not j.get('token'):
        return None, '登录失败（%s）：%s' % (st, (j.get('message') or str(j))[:120])
    tok = j['token']
    st, j = _api('/messages?page=1', token=tok)
    if st != 200:
        return None, '列邮件失败（%s）：%s' % (st, (j.get('message') or str(j))[:120])
    items = sorted(j.get('hydra:member') or [], key=_ts, reverse=True)
    if not items:
        return None, '收件箱是空的（还没发过验证码？）'
    rows = []
    for m in (items if all_msgs else items[:3]):
        st2, d = _api('/messages/' + m['id'], token=tok)
        raw = (d or {}).get('html')
        if isinstance(raw, list):
            raw = '\n'.join(raw)
        code = None
        if st2 == 200:
            mm = CODE_RE.search(_strip(raw or (d or {}).get('text') or ''))
            code = mm.group(1) if mm else None
        ts = time.strftime('%m-%d %H:%M:%S', time.localtime(_ts(m) or time.time()))
        rows.append((m['id'], ts, m.get('subject') or '', code))
    return rows, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('addr')
    ap.add_argument('pw')
    ap.add_argument('--all', action='store_true')
    a = ap.parse_args()
    rows, err = get(a.addr.strip().lower(), a.pw.strip(), a.all)
    if err:
        print('ERR', err)
        return 1
    for mid, ts, subj, code in rows:
        print('%s  %s  %s' % (ts, subj[:34], ('验证码 ' + code) if code else '(无码)'))
    print('-' * 40)
    newest = next((c for _, _, _, c in rows if c), None)
    print('最新验证码：', newest or '(没抓到，可能邮件还没到)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
