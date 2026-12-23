# -*- coding: utf-8 -*-
"""从「收信链接」（mail.sk8591.cn/api/mail?u=...&p=...&f=html）里取最新验证码。

截图里那个换绑工具的出货行格式：
    新邮箱----邮箱密码----游戏密码----收信链接

其中收信链接是一个 HTTP 接口，GET 回来是「最新一封邮件」的 HTML 页。
本脚本就是把这个页面里的 6 位码抓出来。

用法：
    python skmail_code.py "https://mail.sk8591.cn/api/mail?u=x@sk8591.cn&p=abc&f=html"
    python skmail_code.py "链接" --wait 120      # 等新邮件（最多 120 秒）
"""
import argparse
import re
import sys
import time

import requests

_S = requests.Session()
_S.trust_env = False
_S.proxies = {"http": None, "https": None}

# 先删掉 <style>/<script>：邮件模板里颜色是 #071425，正好是 6 位数字，
# 朴素正则会把颜色当成验证码（实测踩过）。
_STRIP = re.compile(r'<(style|script)[\s\S]*?</\1>', re.I)
_TAG = re.compile(r'<[^>]+>')
_CODE = re.compile(r'(?<!\d)(\d{6})(?!\d)')


def html_to_text(h):
    h = _STRIP.sub(' ', h or '')
    h = _TAG.sub(' ', h)
    return re.sub(r'\s+', ' ', h)


def fetch(link, timeout=20):
    r = _S.get(link, timeout=timeout, headers={'User-Agent': 'Mozilla/5.0'})
    r.raise_for_status()
    return r.text


_JS_STR = re.compile(r"srcdoc\s*=\s*'((?:[^'\\]|\\.)*)'", re.S)


def _js_unescape(s):
    """解 JS 字符串转义（\\uXXXX / \\n / \\/ 之类）—— sk8591 的页面把邮件正文
    放在 srcdoc='...' 里，用 unicode 转义写的。"""
    s = s.replace('\\/', '/')
    try:
        s = bytes(s, 'utf-8').decode('unicode_escape')
    except Exception:
        pass
    return s


def code_of(link, timeout=20):
    """返回 (验证码 or None, 文本, 原始 HTML)。"""
    raw = fetch(link, timeout=timeout)
    txt = raw
    m = _JS_STR.search(raw)          # srcdoc = '...'  (sk8591 的写法)
    if m:
        txt = _js_unescape(m.group(1))
    else:
        m2 = re.search(r'"srcdoc"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)   # JSON 写法
        if m2:
            txt = _js_unescape(m2.group(1))
    plain = html_to_text(txt)
    for mm in _CODE.finditer(plain):
        # 优先取「主题/正文里独立出现」的码：排除纯数字时间、订单号之类
        ctx = plain[max(0, mm.start() - 60): mm.end() + 60].lower()
        if any(k in ctx for k in ('code', '验证码', 'verification', '인증')):
            return mm.group(1), plain, raw
    # 兜底：整页第一个 6 位（已经去过 style/script，不会撞到 #071425）
    mm = _CODE.search(plain)
    return (mm.group(1) if mm else None), plain, raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('link')
    ap.add_argument('--wait', type=int, default=0, help='等新邮件，最多等这么多秒')
    ap.add_argument('--show', action='store_true', help='把正文前 400 字打出来')
    a = ap.parse_args()

    t0 = time.time()
    last = None
    while True:
        try:
            code, plain, raw = code_of(a.link)
        except Exception as e:
            print('请求失败:', type(e).__name__, str(e)[:120])
            code, plain, raw = None, '', ''
        if code:
            print('验证码:', code)
            if a.show:
                print('正文:', plain[:400])
            return 0
        if time.time() - t0 >= a.wait:
            print('没抓到验证码。正文:', plain[:300])
            return 1
        time.sleep(4)


if __name__ == '__main__':
    sys.exit(main())
