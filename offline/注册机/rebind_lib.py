# -*- coding: utf-8 -*-
"""把登记/换绑流程写成可复用模块，供另一个会话继续做批量换绑。

已验证可用的完整链路（2026-12-17 实测）：
  旧邮箱（@euploading.com，靠 mail.tm 取码）→ 换绑到新邮箱（@heliwang.asia，worker 取码）
  结果: liegxvor387@euploading.com 已不存在；aiuhpxeu@heliwang.asia 可登录
"""
import json
import re
import sys
import time
import warnings

warnings.filterwarnings('ignore')
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = r'D:\Offline\SilverRegister'
sys.path.insert(0, HERE + r'\core')
sys.path.insert(0, HERE)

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
import sn_login
import silver_autoreg as AR

SH_URL = 'https://silver-mail.peng360317yin162.workers.dev'
SH_TOKEN = 'silver-mail-admin-2026'
UDID = 'fb2a82e754471deb'
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36'}


def mailtm_code(addr, mail_pw):
    """从 mail.tm 邮箱取最新一封的 6 位码。"""
    r = _S.post('https://api.mail.tm/token', json={'address': addr, 'password': mail_pw}, timeout=25)
    tok = r.json().get('token')
    if not tok:
        raise RuntimeError('mail.tm 登录失败 %s %s' % (r.status_code, r.text[:80]))
    h = {'Authorization': 'Bearer ' + tok, **UA}
    m = _S.get('https://api.mail.tm/messages?page=1', headers=h, timeout=25).json()
    for msg in (m.get('hydra:member') or []):
        d = _S.get('https://api.mail.tm/messages/' + msg['id'], headers=h, timeout=25).json()
        html = d.get('html')
        if isinstance(html, list):
            html = '\n'.join(html)
        txt = re.sub(r'<[^>]+>', ' ', (html or '') + ' ' + (d.get('text') or ''))
        mm = re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
        if mm:
            return mm.group(1)
    raise RuntimeError('mail.tm 里没找到 6 位码')


def sh_code(addr, tries=20, delay=2.0):
    """从自建 worker 取最新验证码。"""
    for i in range(tries):
        time.sleep(delay)
        try:
            j = _S.get(SH_URL + '/api/code', params={'token': SH_TOKEN, 'email': addr}, timeout=15).json()
            vc = (j.get('verify_code') or '').strip()
            if vc:
                return vc
        except Exception:
            pass
    raise RuntimeError('worker 里没取到码: %s' % addr)


def rebind(old_addr, game_pw, old_mail_pw, new_addr, new_kind='worker'):
    """把 old_addr 换绑到 new_addr。

    new_kind: 'worker' → 用 worker 取码（heliwang.asia）；'mailtm' → 用 mail.tm
    返回 dict（含每一步的 code）。
    """
    out = {'old': old_addr, 'new': new_addr}
    toks = sn_login.get_tokens(old_addr, game_pw, attempts=1, base_delay=1)
    app = AR.LysClient(udid=UDID, base=AR.BASE, dc_app_id=AR.DC_APP_ID, app_id=AR.APP_ID,
                       service='app', server_pub=AR.APP_PUB_B64, retries=1)
    web = AR.LysClient(udid=UDID, base=AR.BASE, dc_app_id='silver_pcen_prod', app_id=AR.APP_ID,
                       service='web', server_pub=None, retries=1)

    r = web.post('/api/v3/passport/access-token',
                 {'channelToken': toks[0], 'heiToken': toks[1], 'udid': UDID})
    at = (r.get('data') or {}).get('accessToken')
    if not at:
        raise RuntimeError('access-token 失败: %s' % json.dumps(r)[:200])
    auth = {'Authorization': 'Bearer ' + at}

    # 1) 旧邮箱发码（app 通道绕 1030）
    r1 = app.send_mail_code_app(old_addr, source='login')
    out['step1_send_old'] = r1.get('code')
    if r1.get('code') != 0:
        raise RuntimeError('旧邮箱发码失败 %s' % json.dumps(r1)[:200])
    code_old = mailtm_code(old_addr, old_mail_pw)
    out['code_old_len'] = len(code_old)

    # 2) safe-verify-identity
    r2 = web.post('/api/v3/passport/safe-verify-identity', {
        'platform': 'jssdk_passport_webglobal', 'channelAppId': '', 'channelUid': '',
        'channelToken': '', 'subChannelName': 'onekey', 'appId': 'silver', 'serverNode': 'SG',
        'deviceModel': 'PC', 'deviceBrand': 'PC', 'channelName': 'email', 'clientType': 'js_sdk',
        'mail': old_addr, 'code': code_old, 'source': 'login',
        'extraParams': json.dumps({'account': old_addr, 'code': code_old, 'sub_channel': 'web2',
                                   'jssdkPlatform': 'jssdk_passport_webglobal', 'source': 'login'}),
        'udid': UDID}, extra_headers=auth)
    out['step2_verify'] = r2.get('code')
    if r2.get('code') != 0:
        raise RuntimeError('safe-verify 失败 %s' % json.dumps(r2)[:200])

    # 3) 新邮箱发码
    r3 = app.send_mail_code_app(new_addr, source='reset_email')
    out['step3_send_new'] = r3.get('code')
    if r3.get('code') != 0:
        raise RuntimeError('新邮箱发码失败 %s' % json.dumps(r3)[:200])
    code_new = sh_code(new_addr) if new_kind == 'worker' else mailtm_code(new_addr, '')
    out['code_new_len'] = len(code_new)

    # 4) reset-account
    r4 = web.post('/api/v3/passport/reset-account',
                  {'newAccount': new_addr, 'code': int(code_new), 'type': 2, 'serverNode': 'SG', 'subStatus': 0},
                  extra_headers=auth)
    out['step4_reset'] = r4.get('code')
    out['detail'] = r4.get('message')
    return out


if __name__ == '__main__':
    print(json.dumps(rebind('liegxvor387@euploading.com', 'Abc123456', 'GbFfwpSuy1mc',
                            'ampoymmh@heliwang.asia'), ensure_ascii=False))
