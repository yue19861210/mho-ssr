# -*- coding: utf-8 -*-
"""换绑自助页的收尾自检：确认页面/接口/module 都在正常状态。

跑：python selftest_rebind.py
"""
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'core'))

BASE = 'http://127.0.0.1:8899'


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return r.status, r.read().decode('utf-8', 'replace')


def post(path, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')


def main():
    ok = True
    st, body = get('/api/ping')
    print('ping      ', st, body[:80])
    ok &= st == 200 and 'ui_ver' in body

    st, page = get('/')
    need = ['BYZC 换绑定邮箱', 'id="go"', 'id="old"', 'id="new"', 'id="code"',
            'id="finish"', 'id="res"']
    miss = [x for x in need if x not in page]
    print('page      ', st, 'len', len(page), 'missing', miss)
    ok &= st == 200 and not miss

    st, b = post('/api/rebind/auto', {'old_text': '', 'new_text': ''})
    print('bad input ', st, b[:100])
    ok &= st == 400

    st, b = post('/api/rebind/auto', {'old_text': 'a@b.com----pw', 'new_text': 'c@d.com'})
    j = json.loads(b)
    print('start job ', st, 'sid', j.get('sid'))
    ok = ok and st == 200 and bool(j.get('sid'))
    sid = j.get('sid')
    if sid:
        st, b = get('/api/rebind/state?sid=' + sid)
        print('job state ', st, b[:120])
        ok = ok and st == 200

    # imports that the page needs
    try:
        import rebind_core, skmail_code  # noqa: F401
        print('imports   ', 'OK')
    except Exception as e:
        print('imports   ', 'FAIL', e)
        ok = False

    print('RESULT:', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
