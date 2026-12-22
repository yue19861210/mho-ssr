# -*- coding: utf-8 -*-
"""rebind_lib.py —— 换绑邮箱（mail.tm/@euploading.com → 自建 @heliwang.asia）

依据 D:\\Offline\\SilverRegister\\换绑邮箱_提示词.md（2026-12-17 实测可用）：
  1) 旧邮箱（app 通道）发登录码 → mail.tm 取码 → safe-verify-identity
  2) 新邮箱（app 通道）发码 → worker 取码 → reset-account
换绑成功后：旧地址 accountIsExist=false，新地址能 safeLogin。

对外接口：
    rebind(old_addr, game_pw, old_mail_pw, new_addr, ...) -> dict
"""
import json
import re
import sys
import time

import requests

HERE = None  # 由调用方注入（sys.path 已含 core 与项目根）

SH_URL = 'https://silver-mail.peng360317yin162.workers.dev'
SH_TOKEN = 'silver-mail-admin-2026'
UDID = 'fb2a82e754471deb'
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36'}


def _core():
    """延迟导入（让 GUI / 脚本都能用）。"""
    import sp_reg.core as sc
    return sc


def mailtm_code(addr, mail_pw):
    """从 mail.tm 邮箱取最新一封里的 6 位码。"""
    r = requests.post('https://api.mail.tm/token',
                      json={'address': addr, 'password': mail_pw}, timeout=25)
    tok = r.json().get('token')
    if not tok:
        raise RuntimeError('mail.tm 登录失败 %s %s' % (r.status_code, r.text[:80]))
    h = {'Authorization': 'Bearer ' + tok, **UA}
    m = requests.get('https://api.mail.tm/messages?page=1', headers=h, timeout=25).json()
    for msg in (m.get('hydra:member') or []):
        d = requests.get('https://api.mail.tm/messages/' + msg['id'],
                         headers=h, timeout=25).json()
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
    for _ in range(tries):
        time.sleep(delay)
        try:
            j = requests.get(SH_URL + '/api/code',
                             params={'token': SH_TOKEN, 'email': addr}, timeout=15).json()
            vc = (j.get('verify_code') or '').strip()
            if vc:
                return vc
        except Exception:
            pass
    raise RuntimeError('worker 里没取到码: %s' % addr)


def rebind(old_addr, game_pw, old_mail_pw, new_addr, new_kind='worker', log=None,
           verify_old=False):
    """把 old_addr 换绑到 new_addr。返回 dict（含每一步的 code）。

    2026-12-21 实测（D:\\Offline\\SilverRegister\\12-21换绑结论_交接.md）：
      **不需要旧邮箱收码 / 不需要 safe-verify-identity**
      → 拿 token → accessToken → 给新邮箱发 reset_email 码 → 拿码 → reset-account
      这条链路直接成功（旧 mail.tm 邮箱收不到新码不再是障碍）。

    new_kind: 'worker'（heliwang.asia 走自建 worker 取码）
              'mailtm'（走 mail.tm）
              'qq' / 'imap'（走 IMAP 取码，需邮箱密码是授权码）
    verify_old: True 才走官方老流程（旧邮箱发码 + safe-verify-identity），默认 False。
    """
    sc = _core()
    out = {'old': old_addr, 'new': new_addr}
    if log:
        log('拿 token: %s' % old_addr)
    toks = _get_tokens(old_addr, game_pw)

    app = sc.LysClient(udid=UDID, dc_app_id='silver_androiden_prod', app_id='silver',
                       service='app', server_pub=sc.APP_PUB_B64, retries=1)
    web = sc.LysClient(udid=UDID, dc_app_id='silver_pcen_prod', app_id='silver',
                       service='web', server_pub=None, retries=1)

    r = web.post('/api/v3/passport/access-token',
                 {'channelToken': toks[0], 'heiToken': toks[1], 'udid': UDID})
    at = (r.get('data') or {}).get('accessToken')
    if not at:
        raise RuntimeError('access-token 失败: %s' % json.dumps(r)[:200])
    auth = {'Authorization': 'Bearer ' + at}

    if verify_old:
        # 老流程（旧邮箱能收码时用；mail.tm 已经收不到 → 默认关）
        if log:
            log('旧邮箱发码: %s' % old_addr)
        r1 = app.send_mail_code_app(old_addr, source='login')
        out['step1_send_old'] = r1.get('code')
        if r1.get('code') != 0:
            raise RuntimeError('旧邮箱发码失败 %s' % json.dumps(r1)[:200])
        code_old = mailtm_code(old_addr, old_mail_pw)
        out['code_old_len'] = len(code_old)
        if log:
            log('验证旧身份')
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

    # 新邮箱发码（reset_email）—— 这一步起就是 12-21 验证过的链路
    if log:
        log('新邮箱发码: %s' % new_addr)
    r3 = app.send_mail_code_app(new_addr, source='reset_email')
    out['step3_send_new'] = r3.get('code')
    if r3.get('code') != 0:
        raise RuntimeError('新邮箱发码失败 %s' % json.dumps(r3)[:200])
    if new_kind == 'worker':
        code_new = sh_code(new_addr)
    elif new_kind == 'mailtm':
        code_new = mailtm_code(new_addr, '')
    else:
        code_new = imap_code(new_addr, old_mail_pw, new_kind)
    out['code_new_len'] = len(code_new)

    # reset-account（type=2 = 换绑邮箱；此时不再需要旧邮箱验证）
    if log:
        log('提交换绑')
    r4 = web.post('/api/v3/passport/reset-account',
                  {'newAccount': new_addr, 'code': int(code_new), 'type': 2,
                   'serverNode': 'SG', 'subStatus': 0}, extra_headers=auth)
    out['step4_reset'] = r4.get('code')
    out['detail'] = r4.get('message')
    if r4.get('code') != 0:
        raise RuntimeError('reset-account 失败 %s' % json.dumps(r4)[:200])
    return out


def imap_code(addr, mail_pw, kind='imap', tries=40, delay=2.0, log=None):
    """IMAP 取 6 位验证码（QQ / 163 / 任意能 IMAP 的邮箱，mail_pw 要填授权码）。

    kind: 'qq' → imap.qq.com:993；'163' → imap.163.com:993；
          其它 → 从地址域名推断（qq.com/163.com/126.com/gmail.com/outlook.com）。
    """
    import imaplib
    import email
    import socket as _s
    dom = addr.split('@')[-1].lower() if '@' in addr else ''
    hosts = {
        'qq.com': ('imap.qq.com', 993),
        'foxmail.com': ('imap.qq.com', 993),
        '163.com': ('imap.163.com', 993),
        '126.com': ('imap.126.com', 993),
        'gmail.com': ('imap.gmail.com', 993),
        'outlook.com': ('outlook.office365.com', 993),
        'hotmail.com': ('outlook.office365.com', 993),
        'live.com': ('outlook.office365.com', 993),
        'heliwang.asia': ('imap.heliwang.asia', 993),
    }
    if kind in ('qq',):
        host, port = hosts['qq.com']
    elif kind in ('163',):
        host, port = hosts['163.com']
    else:
        host, port = hosts.get(dom, (None, None))
    if not host:
        raise RuntimeError('不知道 %s 的 IMAP 服务器（只支持 qq/163/126/gmail/outlook/自定义）' % addr)

    last = None
    for _ in range(tries):
        time.sleep(delay)
        try:
            m = imaplib.IMAP4_SSL(host, port, timeout=20)
            try:
                m.login(addr, mail_pw)
                m.select('INBOX', readonly=True)
                typ, data = m.search(None, 'ALL')
                ids = (data[0] or b'').split()
                for i in reversed(ids[-8:]):
                    typ, msg_data = m.fetch(i, '(RFC822)')
                    if not msg_data or not isinstance(msg_data[0], tuple):
                        continue
                    mes = email.message_from_bytes(msg_data[0][1])
                    txt = ''
                    if mes.is_multipart():
                        for part in mes.walk():
                            if part.get_content_type() in ('text/plain', 'text/html'):
                                try:
                                    txt += ' ' + part.get_payload(decode=True).decode('utf-8', 'replace')
                                except Exception:
                                    pass
                    else:
                        try:
                            txt = mes.get_payload(decode=True).decode('utf-8', 'replace')
                        except Exception:
                            txt = str(mes.get_payload())
                    mm = re.search(r'(?<!\d)(\d{6})(?!\d)', re.sub(r'<[^>]+>', ' ', txt))
                    if mm:
                        return mm.group(1)
            finally:
                try:
                    m.logout()
                except Exception:
                    pass
        except socket.timeout:
            last = 'timeout'
        except Exception as e:
            last = e
    raise RuntimeError('IMAP 里没取到码 (%s): %s' % (addr, str(last)[:120]))


def _get_tokens(addr, game_pw):
    """拿 (channelToken, heiToken, ...) —— 走 sp_compat 打过的 sn_login（有代理降级/死号快失败）。"""
    try:
        import sp_compat  # noqa: F401  保证补丁生效
    except Exception:
        pass
    import sn_login
    t = sn_login.get_tokens(addr, game_pw, attempts=1, base_delay=1)
    return t


def check_rebind(old_addr, new_addr, game_pw):
    """换绑后复核：旧地址 should be false，新地址 should be true + 能登录。"""
    sc = _core()
    cli = sc.LysClient(udid=UDID, dc_app_id='silver_androiden_prod', app_id='silver',
                       service='app', server_pub=sc.APP_PUB_B64, retries=1)
    try:
        old_exist = cli.account_is_exist(old_addr)
    except Exception as e:
        old_exist = {'err': str(e)[:80]}
    try:
        new_exist = cli.account_is_exist(new_addr)
    except Exception as e:
        new_exist = {'err': str(e)[:80]}
    ok = False
    try:
        _get_tokens(new_addr, game_pw)
        ok = True
    except Exception:
        ok = False
    return {'old_exist': old_exist, 'new_exist': new_exist, 'new_login_ok': ok}


# ================================================================ 手动模式（GF2 两步式）
#
# 和 GF2Offline 的「① 发送验证码 → ② 填码执行绑定」一样：
#   给买家邮箱发码 → 买家把 6 位码发给你 → 你填进 GUI → 直接调 reset-account。
# 不需要读旧邮箱、不需要 worker —— 适合买家邮箱（gmail/qq/163/outlook 都行）。
#
# 两段式接口（GUI 用）：
#   ctx = manual_start(old_addr, game_pw)          # 拿 token + accessToken + 给新邮箱发码
#   manual_finish(ctx, new_addr, code)              # 填码 → reset-account
# 也可以用 ctx 里的 auth 在 5 分钟内重试（验证码 5 分钟过期）。


def manual_start(old_addr, game_pw, new_addr, log=None):
    """第一步：拿 token + accessToken，然后给新邮箱发码。

    返回 ctx dict：{old, game_pw, new, auth, access_token, toks, sent}
    先查 account_is_exist：目标邮箱已注册过 silver 的话，发码必被 39 拒 —— 提前拦下来。
    """
    sc = _core()
    if log:
        log('拿 token: %s' % old_addr)
    toks = _get_tokens(old_addr, game_pw)

    app = sc.LysClient(udid=UDID, dc_app_id='silver_androiden_prod', app_id='silver',
                       service='app', server_pub=sc.APP_PUB_B64, retries=1)

    # 预检：目标邮箱已注册过 → 换绑必失败（code=39），提前报
    try:
        r_chk = app.account_is_exist(new_addr)
        if (r_chk.get('data') or {}).get('result'):
            raise RuntimeError(
                '该邮箱已注册过白银之城，不能作为换绑目标（发码会被 code=39 拒）。\n'
                '让买家换一个没注册过的邮箱；或者直接把账号密码给买家，让他用邮箱密码登录。')
    except RuntimeError:
        raise
    except Exception as e:
        if log:
            log('预检跳过（%s），继续发码' % str(e)[:60])

    web = sc.LysClient(udid=UDID, dc_app_id='silver_pcen_prod', app_id='silver',
                       service='web', server_pub=None, retries=1)
    r = web.post('/api/v3/passport/access-token',
                 {'channelToken': toks[0], 'heiToken': toks[1], 'udid': UDID})
    at = (r.get('data') or {}).get('accessToken')
    if not at:
        raise RuntimeError('access-token 失败: %s' % json.dumps(r)[:200])
    auth = {'Authorization': 'Bearer ' + at}

    if log:
        log('给新邮箱发码: %s' % new_addr)
    r3 = app.send_mail_code_app(new_addr, source='reset_email')
    code3 = r3.get('code')
    if code3 == 39:
        raise RuntimeError(
            '新邮箱已注册过白银之城（code=39 DUPLICATE_REGISTERED_ERROR）：%s\n'
            '让买家换一个没注册过这个游戏的邮箱。' % new_addr)
    if code3 != 0:
        raise RuntimeError('新邮箱发码失败 %s' % json.dumps(r3)[:200])
    return {'old': old_addr, 'game_pw': game_pw, 'new': new_addr,
            'auth': auth, 'access_token': at, 'toks': toks, 'sent': True,
            'sent_at': time.time()}


def manual_finish(ctx, code, log=None):
    """第二步：用户填 6 位码 → reset-account（type=2 = 换绑邮箱）。"""
    sc = _core()
    code = str(code).strip()
    if not code.isdigit() or len(code) != 6:
        raise RuntimeError('验证码要 6 位数字：%r' % code)
    web = sc.LysClient(udid=UDID, dc_app_id='silver_pcen_prod', app_id='silver',
                       service='web', server_pub=None, retries=1)
    if log:
        log('提交换绑: %s → %s' % (ctx['old'], ctx['new']))
    r4 = web.post('/api/v3/passport/reset-account',
                  {'newAccount': ctx['new'], 'code': int(code), 'type': 2,
                   'serverNode': 'SG', 'subStatus': 0},
                  extra_headers=ctx['auth'])
    out = {'old': ctx['old'], 'new': ctx['new'], 'step4_reset': r4.get('code'),
           'detail': r4.get('message')}
    if r4.get('code') != 0:
        raise RuntimeError('reset-account 失败 %s' % json.dumps(r4)[:200])
    return out


def manual_send_again(ctx, log=None):
    """重发新邮箱验证码（验证码 5 分钟过期，过期了再发一次）。

    同一地址 120 秒内重发会被 code=44 MAIL_SEND_ERROR 拒 —— 等满 120 秒再点。
    """
    sc = _core()
    wait = 120 - (time.time() - ctx.get('sent_at', 0))
    if wait > 0:
        raise RuntimeError('发码太密：同一地址 120 秒内不能重发，还差 %.0f 秒（code=44 就是这个）' % wait)
    app = sc.LysClient(udid=UDID, dc_app_id='silver_androiden_prod', app_id='silver',
                       service='app', server_pub=sc.APP_PUB_B64, retries=1)
    r3 = app.send_mail_code_app(ctx['new'], source='reset_email')
    if r3.get('code') != 0:
        raise RuntimeError('重发失败 %s' % json.dumps(r3)[:200])
    ctx['sent_at'] = time.time()
    if log:
        log('已重发验证码到 %s' % ctx['new'])
    return ctx

