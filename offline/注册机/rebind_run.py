# -*- coding: utf-8 -*-
"""换绑：把旧邮箱账号换绑到新邮箱（QQ）。断网也能续跑（每步结果落盘 out/rb_state.json）。

用法：
    python rebind_run.py send      # 登录 + 取 accessToken + 给新邮箱发码
    python rebind_run.py verify <旧邮箱码>   # safe-verify-identity（若需要）
    python rebind_run.py finish <新邮箱码>   # reset-account 提交换绑
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'core'))

import silver_autoreg as A
import sn_login

OLD_MAIL = 'mreqogbe897@euploading.com'
OLD_PW = '9iWNf0uL4C'
NEW_MAIL = '13537504@qq.com'
STATE = os.path.join(HERE, 'out', 'rb_state.json')
TOKENS = os.path.join(HERE, 'out', 'rb_tokens.txt')
AT_FILE = os.path.join(HERE, 'out', 'rb_at.txt')


def load_state():
    try:
        return json.load(open(STATE, encoding='utf-8'))
    except Exception:
        return {}


def save_state(d):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(d, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def mk(service):
    return A.LysClient(udid=A.DEFAULT_UDID, base=A.BASE,
                       dc_app_id=(A.DC_APP_ID if service == 'app' else 'silver_pcen_prod'),
                       app_id=A.APP_ID, service=service,
                       server_pub=(A.APP_PUB_B64 if service == 'app' else None),
                       retries=1, proxy=None)


def get_tokens(force=False):
    """拿 channelToken/heiToken（带重试，成功就缓存）。"""
    if not force and os.path.isfile(TOKENS):
        parts = open(TOKENS).read().strip().split('\n')
        if len(parts) >= 2 and parts[0] and parts[1]:
            return parts[0], parts[1], (parts[2] if len(parts) > 2 else '')
    last = None
    for i in range(4):
        try:
            ct, ht, sdk = sn_login.get_tokens(OLD_MAIL, OLD_PW, attempts=1, base_delay=1)
            open(TOKENS, 'w').write('%s\n%s\n%s' % (ct, ht, sdk or ''))
            return ct, ht, sdk or ''
        except Exception as e:
            last = e
            print('  login 失败(%d): %s' % (i + 1, str(e)[:100]), flush=True)
            time.sleep(6)
    raise RuntimeError('登录失败: %s' % str(last)[:160])


def get_at(force=False):
    if not force and os.path.isfile(AT_FILE):
        at = open(AT_FILE).read().strip()
        if at:
            return at
    ct, ht, _ = get_tokens()
    last = None
    for i in range(4):
        try:
            web = mk('web')
            r = web.post('/api/v3/passport/access-token',
                         {'channelToken': ct, 'heiToken': ht, 'udid': A.DEFAULT_UDID})
            at = (r.get('data') or {}).get('accessToken')
            if at:
                open(AT_FILE, 'w').write(at)
                return at
            last = r
        except Exception as e:
            last = e
        print('  access-token 失败(%d): %s' % (i + 1, str(last)[:100]), flush=True)
        time.sleep(5)
    raise RuntimeError('access-token 失败: %s' % str(last)[:160])


def send_new_code():
    """给新邮箱（QQ）发 reset_email 码。"""
    last = None
    for i in range(4):
        try:
            app = mk('app')
            r = app.send_mail_code_app(NEW_MAIL, source='reset_email')
            print('send(reset_email) ->', json.dumps(r, ensure_ascii=False), flush=True)
            return r
        except Exception as e:
            last = e
            print('  send 失败(%d): %s' % (i + 1, str(e)[:100]), flush=True)
            time.sleep(5)
    raise RuntimeError('send 失败: %s' % str(last)[:160])


def cmd_send():
    st = load_state()
    st['old'] = OLD_MAIL
    st['new'] = NEW_MAIL
    ct, ht, sdk = get_tokens(force=bool(st.get('need_login')))
    st['sdk'] = sdk
    save_state(st)
    at = get_at(force=True)
    st['at_tail'] = at[-6:]
    save_state(st)
    r = send_new_code()
    st['send_new'] = r.get('code')
    st['send_new_data'] = r.get('data')
    save_state(st)
    print('OK: 码已发到 %s，请去 QQ 邮箱看 6 位验证码，然后运行：' % NEW_MAIL)
    print('    python rebind_run.py finish <6位码>')


def cmd_finish(code):
    at = get_at()
    web = mk('web')
    auth = {'Authorization': 'Bearer ' + at}
    payload = {'newAccount': NEW_MAIL, 'code': int(code), 'type': 2,
               'serverNode': 'SG', 'subStatus': 0}
    r = web.post('/api/v3/passport/reset-account', payload, extra_headers=auth)
    print('reset-account ->', json.dumps(r, ensure_ascii=False)[:400], flush=True)
    st = load_state()
    st['reset'] = r
    save_state(st)
    return r


def main():
    a = sys.argv[1:] or ['send']
    if a[0] == 'send':
        cmd_send()
    elif a[0] == 'finish':
        if len(a) < 2:
            print('用法: python rebind_run.py finish <6位码>')
            return 1
        cmd_finish(a[1])
    elif a[0] == 'verify':
        if len(a) < 2:
            print('用法: python rebind_run.py verify <旧邮箱6位码>')
            return 1
        at = get_at()
        web = mk('web')
        auth = {'Authorization': 'Bearer ' + at}
        code = a[1]
        payload = {
            'platform': 'jssdk_passport_webglobal', 'channelAppId': '', 'channelUid': '',
            'channelToken': '', 'subChannelName': 'onekey', 'appId': 'silver', 'serverNode': 'SG',
            'deviceModel': 'PC', 'deviceBrand': 'PC', 'channelName': 'email', 'clientType': 'js_sdk',
            'mail': OLD_MAIL, 'code': code, 'source': 'login',
            'extraParams': json.dumps({'account': OLD_MAIL, 'code': code, 'sub_channel': 'web2',
                                       'jssdkPlatform': 'jssdk_passport_webglobal',
                                       'source': 'login'}),
            'udid': A.DEFAULT_UDID}
        r = web.post('/api/v3/passport/safe-verify-identity', payload, extra_headers=auth)
        print('safe-verify-identity ->', json.dumps(r, ensure_ascii=False)[:400], flush=True)
        st = load_state()
        st['verify'] = r
        save_state(st)
    else:
        print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
