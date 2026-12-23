# -*- coding: utf-8 -*-
"""最简换绑（命令行版，一条命令）。

用法：
    python rebind_do.py 旧邮箱 游戏密码 新邮箱

例：
    python rebind_do.py abc@euploading.com Abc123456  xxxx@163.com

它做的事（全自动三步 + 你填一次码）：
    1) 用 旧邮箱 + 游戏密码 登录（safeLogin）
    2) 换 accessToken → 给 新邮箱 发换绑验证码（source=reset_email）
    3) 在新邮箱里看到 6 位码 → 输进来 → 提交 reset-account

要点：
    · 不需要旧邮箱的验证码（旧邮箱收不到信也不影响）。
    · 换绑后：登录邮箱 = 新邮箱，游戏密码不变。
    · 验证码 5 分钟有效；同一个新邮箱 120 秒内不能重发（cooldown）。
    · 新邮箱只要是能收信的就行（163 / Outlook / Gmail / 任何）。
    · 设备号（udid）自动：账号库里有就用注册时的，没有就随机生成一个。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'core'))

import rebind_core as RC


def run(old_mail, game_pw, new_mail):
    print('【1/4】登录 %s ...' % old_mail)
    print('【2/4】换 accessToken ...')
    print('【3/4】给新邮箱 %s 发验证码 ...' % new_mail)
    # 先走到「发码完成」：拆开做，是为了让用户看得到每一步
    gpw, ct, ht, sdk, udid = RC.login_try(old_mail, [game_pw], print)
    print('      登录成功  sdkUid=%s' % sdk)
    at = RC.access_token(ct, ht, print, udid=udid)
    print('      accessToken ok (%s...)' % at[:8])
    r = RC.send_code(new_mail, print)
    print('      已发  cooldown=%s 秒' % ((r.get('data') or {}).get('coolDownSeconds')))
    print('      → 去 %s 看 6 位验证码（5 分钟内有效）' % new_mail)

    code = input('【4/4】输入收到的 6 位验证码: ').strip()
    if not (code.isdigit() and len(code) == 6):
        print('格式不对：要 6 位数字')
        return 2

    r2 = RC.reset_account(at, new_mail, code, print)
    print('      提交结果: %s' % str(r2)[:200])
    if r2.get('code') == 0:
        print('')
        print('换绑成功：')
        print('  新登录邮箱: %s' % new_mail)
        print('  游戏密码  : %s （不变）' % game_pw)
        print('  sdkUid    : %s （不变，还是同一个号）' % sdk)
        return 0
    print('失败：%s' % str(r2)[:200])
    return 1


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    old_mail = sys.argv[1].strip().lower()
    game_pw = sys.argv[2].strip()
    new_mail = sys.argv[3].strip().lower()
    try:
        return run(old_mail, game_pw, new_mail)
    except KeyboardInterrupt:
        print('\n已取消')
        return 130
    except Exception as e:
        print('出错:', str(e)[:200])
        return 1


if __name__ == '__main__':
    sys.exit(main())
