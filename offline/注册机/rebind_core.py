# -*- coding: utf-8 -*-
"""换绑核心（协议侧）：登录 → accessToken → 发码 → reset-account。

被 mailtm_viewer.py（8899 网页）和 rebind_do.py（命令行）共用。

关键点（2026-12-21 实测通过）：
    · 换绑不需要旧邮箱的验证码（跳过 safe-verify-identity）。
    · 只要 旧邮箱 + 游戏密码，再有一个能收信的新邮箱。
    · reset-account 成功后：登录邮箱变成新邮箱，游戏密码不变，sdkUid 不变。
    · login 和 access-token 必须用同一个 udid，否则报 1028。
"""
import json
import os
import re
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
_CORE = os.path.join(HERE, 'core')
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)

import silver_autoreg as A
import sn_login

# DNS 兜底（本地宽带 DNS 抽风时自己用公共 DNS 解析）。导入即生效。
try:
    import netfix as _netfix
except Exception:                                    # pragma: no cover
    _netfix = None

WEB_DC = 'silver_pcen_prod'
APP_DC = A.DC_APP_ID

# 服务端返回码 → 人话（换绑这条链上会遇到的那几个）中文 + 韩文
ERR_TEXT = {
    32: '验证码不正确',
    38: '验证码来源错误',
    39: '这个新邮箱已经注册过游戏了（换绑要用没注册过的邮箱）',
    40: '账号不存在',
    42: '发送太频繁，等一会儿再试',
    45: '账号或密码错误',
    48: '验证码已过期或不存在',
    49: '验证码已失效',
    1016: '输入错误次数过多',
    1028: '设备校验失败（登录设备号不一致）',
    1030: '需要人机验证',
    2001: '发送太频繁，等一会儿再试',
    2003: '邮箱或验证码错误次数过多',
    2009: '验证码错误次数超限',
    2011: '验证码错误次数超限（要重新发码）',
}
ERR_TEXT_KO = {
    32: '인증번호가 올바르지 않습니다',
    38: '인증번호 출처 오류',
    39: '이미 게임에 가입된 이메일입니다 (가입 안 된 이메일로 변경하세요)',
    40: '계정이 존재하지 않습니다',
    42: '전송이 너무 잦습니다. 잠시 후 다시 시도',
    45: '계정 또는 비밀번호 오류',
    48: '인증번호가 만료되었거나 없습니다',
    49: '인증번호가 무효화되었습니다',
    1016: '입력 오류 횟수 초과',
    1028: '기기 검증 실패 (기기 번호 불일치)',
    1030: '사람인증 필요',
    2001: '전송이 너무 잦습니다. 잠시 후 다시 시도',
    2003: '이메일 또는 인증번호 오류 횟수 초과',
    2009: '인증번호 오류 횟수 초과',
    2011: '인증번호 오류 횟수 초과 (재전송 필요)',
}


def err_text(msg):
    """从异常文本里把服务端错误码翻成人话（中/韩）；翻不出来就原样返回。"""
    m = re.search(r'"code"\s*:\s*(\d+)', str(msg or ''))
    if not m:
        return str(msg or '')[:160]
    code = int(m.group(1))
    t = ERR_TEXT.get(code)
    if t:
        ko = ERR_TEXT_KO.get(code) or ''
        return ('%s / %s（%d）' % (t, ko, code)) if ko else ('%s（%d）' % (t, code))
    return str(msg)[:160]


def err_code(msg):
    m = re.search(r'"code"\s*:\s*(\d+)', str(msg or ''))
    return int(m.group(1)) if m else 0

# ---- 设备号（udid）----
# access-token 这一步会校验「设备和登录是不是同一个」：两次请求的 udid 不一样就
# 返回 PASSPORT_DEVICE_NOT_TRUSTED_ERROR(1028)。
# 所以要么用「这个号当初注册时的 udid」（账号库第 34 列），要么自己生成一个
# 随机 UUID 并让登录 + access-token 都用它 —— 实测两种都行。
_STORE_FILES = [
    r'D:\Offline\SilverOffline\accounts\待用账号.txt',
    r'D:\Offline\SilverOffline\accounts\完成账号.txt',
]
_UDID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def find_udid(mail):
    """从账号库里找这个邮箱注册时的 udid（找不到就返回 ''）。"""
    mail = (mail or '').strip().lower()
    if not mail:
        return ''
    for path in _STORE_FILES:
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                for line in f:
                    if mail not in line:
                        continue
                    cols = line.rstrip('\n').split('\t')
                    # 常见位置：倒数第 2 列（33）；也扫一遍有没有像 udid 的列
                    for c in cols:
                        c = c.strip()
                        if _UDID_RE.match(c):
                            return c
        except Exception:
            continue
    return ''


def _cli(service, udid=None):
    # trust_env=False：不走系统代理（本机开着 mihomo 7890 但节点常年挂，
    # 一旦 requests 读到环境代理就会全走死节点 → 看起来像"网络波动"）
    # timeout=(6, 25)：连接 6 秒、读 25 秒，别让它卡 20 秒以上
    c = A.LysClient(udid=(udid or A.DEFAULT_UDID), base=A.BASE,
                    dc_app_id=(APP_DC if service == 'app' else WEB_DC),
                    app_id=A.APP_ID, service=service,
                    server_pub=(A.APP_PUB_B64 if service == 'app' else None),
                    retries=1, proxy=None, timeout=(6, 25))
    try:
        c.session.trust_env = False
    except Exception:
        pass
    return c


def _netfix_warm(hosts=None):
    """预热 DNS 缓存（失败不影响主流程）。"""
    if _netfix is None:
        return
    try:
        _netfix.warm(tuple(hosts or ('login.elementagames.com',)))
    except Exception:
        pass


def _netfix_rotate():
    """网络失败后换下一个 IP 再试（缓存里的 IP 顺序循环）。"""
    if _netfix is None:
        return
    try:
        _netfix.rotate('login.elementagames.com')
    except Exception:
        pass


def _fatal_login(msg):
    return ('账号不存在' in msg) or ('ACCOUNT_NOT_EXIST' in msg) or ('密码' in msg and '错误' in msg)


def account_exists(mail, n=3):
    """这个邮箱是不是已经是游戏账号（→ 不能拿来换绑）。

    走 /api/v3/accountIsExist。返回 True/False；查询失败会抛异常。
    """
    mail = (mail or '').strip().lower()
    if not mail:
        return False
    last = ''
    for i in range(n):
        try:
            cli = _cli('app')
            r = cli.account_is_exist(mail)
            return bool((r.get('data') or {}).get('result'))
        except Exception as e:
            last = str(e)
            _netfix_rotate()
            time.sleep(1.5)
    raise RuntimeError('查新邮箱失败：%s' % str(last)[:120])


def new_udid():
    """随机设备号（UUID 形式）。登录和 access-token 用同一个就行，实测可行。"""
    return str(uuid.uuid4())


def pick_udid(mail, udid=None):
    """决定这次换绑用哪个 udid：给了就用；没给先查账号库；查不到就随机生成。

    返回 (udid, 来源说明)。
    """
    if udid:
        return udid, '指定'
    got = find_udid(mail)
    if got:
        return got, '账号库'
    return new_udid(), '随机'


def login_try(mail, pws, log=lambda m: None, n=3, udid=None):
    """用候选密码挨个试登录，返回 (game_pw, ct, ht, sdk, udid)。

    udid 会在这里定下来（账号库里的、或随机生成的），
    调用方必须把同一个 udid 拿去 access_token，否则服务端报 1028。
    """
    last = ''
    if not udid:
        udid, how = pick_udid(mail)
        if how == '账号库':
            log('  用注册设备号 %s…' % udid[:8])
        else:
            log('  新设备号 %s…' % udid[:8])
    for pw in pws:
        for i in range(n):
            try:
                ct, ht, sdk = sn_login.get_tokens(mail, pw, udid=udid,
                                                  attempts=1, base_delay=1)
                return pw, ct, ht, sdk, udid
            except Exception as e:
                msg = str(e)
                last = msg
                if _fatal_login(msg):
                    # 这个候选密码不对 → 换下一个候选（原账号可能是
                    # 「邮箱|邮箱密码|游戏密码|角色ID」这种，两段密码都试试）
                    log('  候选密码不对：%s***' % pw[:3])
                    break
                log('  登录失败(%d) %s' % (i + 1, msg[:70]))
                _netfix_rotate()
                time.sleep(2)
    raise RuntimeError('登录失败：%s' % err_text(last))


def access_token(ct, ht, log=lambda m: None, n=4, udid=None):
    last = ''
    if not udid:
        udid = A.DEFAULT_UDID
    for i in range(n):
        try:
            web = _cli('web', udid=udid)
            r = web.post('/api/v3/passport/access-token',
                         {'channelToken': ct, 'heiToken': ht, 'udid': udid})
            at = (r.get('data') or {}).get('accessToken')
            if at:
                return at
            # 业务错误（比如 1028 设备不一致）重试没有意义
            raise RuntimeError('access-token 失败：%s' % err_text(
                json.dumps(r, ensure_ascii=False)[:160]))
        except RuntimeError:
            raise
        except Exception as e:
            last = str(e)
            _netfix_rotate()
        log('  accessToken 网络失败(%d) %s' % (i + 1, str(last)[:70]))
        time.sleep(2)
    raise RuntimeError('access-token 失败（网络）：%s' % last[:120])


def send_code(new_mail, log=lambda m: None, n=4):
    last = ''
    for i in range(n):
        try:
            app = _cli('app')
            r = app.send_mail_code_app(new_mail, source='reset_email')
            if r.get('code') == 0:
                return r
            # 业务错误：39 已注册 / 42·2001 太频繁 / 1032 风控 —— 重试也没用
            raise RuntimeError('发码失败：%s' % err_text(
                json.dumps(r, ensure_ascii=False)[:160]))
        except RuntimeError:
            raise
        except Exception as e:
            last = str(e)
            _netfix_rotate()
        log('  发码网络失败(%d) %s' % (i + 1, str(last)[:70]))
        time.sleep(2)
    raise RuntimeError('发码失败（网络）：%s' % last[:140])


def reset_account(at, new_mail, code, log=lambda m: None, n=4):
    """提交换绑。

    重要：服务端回的是「业务错误」（比如验证码不对 / 过期 / 次数超限）时
    **不能重试** —— 每提交一次都算一次错误，重试 4 次直接把次数用光（2011）。
    所以只有网络异常才重试，业务错误立刻上抛。
    """
    last = ''
    for i in range(n):
        try:
            web = _cli('web')
            r = web.post('/api/v3/passport/reset-account',
                         {'newAccount': new_mail, 'code': int(code), 'type': 2,
                          'serverNode': 'SG', 'subStatus': 0},
                         extra_headers={'Authorization': 'Bearer ' + at})
            if r.get('code') == 0:
                return r
            raise RuntimeError('换绑提交失败：%s' % json.dumps(r, ensure_ascii=False)[:200])
        except RuntimeError:
            raise
        except Exception as e:
            last = str(e)
            _netfix_rotate()
        log('  reset-account 网络失败(%d) %s' % (i + 1, str(last)[:70]))
        time.sleep(2)
    raise RuntimeError('换绑提交失败（网络）：%s' % last[:140])


def do_rebind(old_mail, game_pw, new_mail, code, log=lambda m: None):
    """一步式换绑（同步）。返回 (ok, info)。code 为 6 位字符串。"""
    log('① 登录 %s …' % old_mail)
    gpw, ct, ht, sdk, udid = login_try(old_mail, [game_pw], log)
    log('  登录成功 sdkUid=%s' % sdk)
    log('② 换 accessToken …')
    at = access_token(ct, ht, log, udid=udid)
    log('③ 给新邮箱 %s 发验证码 …' % new_mail)
    r = send_code(new_mail, log)
    cd = (r.get('data') or {}).get('coolDownSeconds')
    log('  已发出（重发冷却 %s 秒）' % cd)
    log('④ 提交验证码 …')
    r2 = reset_account(at, new_mail, code, log)
    log('  成功')
    return True, {'sdkUid': sdk, 'game_password': gpw, 'result': r2, 'udid': udid}
