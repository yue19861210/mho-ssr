# -*- coding: utf-8 -*-
"""
白银之城 自建邮箱服务 v2 —— SMTP 收信 + 批量建邮箱 + 网页收件箱 + 管理台

一个进程四件事：
    SMTP   :25     catch-all 收信（任意前缀@你的域名 全收）
    HTTP   :8025   管理台 / 批量建邮箱 / 邮箱登录 / 收件箱 / 取码

用法：
    python selfhost_mail.py --domain yourdomain.com --admin-password 你的管理密码
    python selfhost_mail.py --domain yourdomain.com --admin-password xxx --smtp-port 2525 --http-port 8025

管理台（浏览器打开 http://服务器IP:8025/admin ）：
    输入管理密码 → 批量建邮箱（域名 / 数量 / 命名方式）→ 下载 CSV（邮箱,密码）
    CSV 就是可以卖/可以给注册机用的「邮箱 + 邮箱密码」

买家/自用邮箱登录（http://服务器IP:8025/）：
    输入 邮箱 + 邮箱密码 → 看收件箱 → 点「提取验证码」

给注册机用的取码接口（不需要登录，用 token）：
    GET /api/code?token=<管理密码>&email=<addr>     → {"code":0,"verify_code":"123456"}
    GET /api/mails?token=<管理密码>&email=<addr>    → {"code":0,"mails":[...]}
"""
import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import string
import sys
import threading
import time
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from flask import Flask, request, jsonify, Response, make_response

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, 'maildata')
ACCOUNTS_FILE = 'accounts.json'
MAILS_FILE = 'mails.json'

DOMAIN = 'localhost'
ADMIN_PASSWORD = ''
SMTP_PORT = 25
HTTP_PORT = 8025

_lock = threading.Lock()
_sessions = {}       # sid -> {address, exp}
_admin_sessions = {}  # sid -> exp


# ------------------------------------------------------------------ 存储
def _acc_path():
    return os.path.join(DATA_DIR, ACCOUNTS_FILE)


def _mail_path():
    return os.path.join(DATA_DIR, MAILS_FILE)


def load_accounts():
    try:
        with open(_acc_path(), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_accounts(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = _acc_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _acc_path())


def load_mails():
    try:
        with open(_mail_path(), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_mails(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = _mail_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _mail_path())


def put_mail(addr, item):
    key = (addr or '').strip().lower()
    with _lock:
        data = load_mails()
        lst = data.setdefault(key, [])
        lst.insert(0, item)
        del lst[200:]
        save_mails(data)


def get_mails(addr, limit=20):
    key = (addr or '').strip().lower()
    with _lock:
        return load_mails().get(key, [])[:limit]


# ------------------------------------------------------------------ 验证码
CODE_RE = re.compile(r'(?<!\d)(\d{6})(?!\d)')


def extract_code(item):
    if not item:
        return None
    txt = (item.get('text') or '') + ' ' + (item.get('html') or '')
    m = re.search(r'(?:验证码|code|verification)[^\d]{0,40}(\d{6})', txt, re.I)
    if m:
        return m.group(1)
    m = CODE_RE.search(txt)
    return m.group(1) if m else None


# ------------------------------------------------------------------ 账号
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 60000).hex()
    return salt, h


def check_pw(acc, pw):
    try:
        salt = acc.get('salt', '')
        h = acc.get('hash', '')
        calc = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 60000).hex()
        return secrets.compare_digest(calc, h)
    except Exception:
        return False


def rand_local(style='random'):
    if style == 'sequential':
        return None
    pool = string.ascii_lowercase
    return ''.join(secrets.choice(pool) for _ in range(8))


def create_batch(domain, count, style='random', prefix='user'):
    """批量建邮箱，返回 [(email, password), ...]"""
    domain = (domain or DOMAIN).strip().lower()
    count = max(1, min(int(count or 1), 100000))
    with _lock:
        accs = load_accounts()
        # 顺序编号：找当前最大编号
        seq = 1
        if style == 'sequential':
            for a in accs:
                m = re.match(r'^%s(\d+)@' % re.escape(prefix), a)
                if m:
                    seq = max(seq, int(m.group(1)) + 1)
        out = []
        for _ in range(count):
            if style == 'sequential':
                local = '%s%06d' % (prefix, seq)
                seq += 1
            else:
                local = rand_local()
            addr = '%s@%s' % (local, domain)
            while addr in accs:
                local = rand_local()
                addr = '%s@%s' % (local, domain)
            pw = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
            salt, h = hash_pw(pw)
            accs[addr] = {'salt': salt, 'hash': h, 'enabled': True,
                          'created_at': int(time.time()), 'password': pw}
            out.append((addr, pw))
        save_accounts(accs)
    return out


# ------------------------------------------------------------------ SMTP 服务
class SmtpServer:
    def __init__(self, host, port, domain):
        self.host = host
        self.port = port
        self.domain = domain
        self.server = None

    async def handle(self, reader, writer):
        send = lambda s: writer.write((s + '\r\n').encode('utf-8', 'replace'))
        try:
            send('220 %s ESMTP selfhost' % self.domain)
            await writer.drain()
            mail_from = ''
            rcpts = []
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode('utf-8', 'replace').strip()
                if not text:
                    continue
                up = text.upper()
                if up.startswith('EHLO') or up.startswith('HELO'):
                    send('250-%s' % self.domain)
                    send('250-SIZE 52428800')
                    send('250-8BITMIME')
                    send('250 OK')
                elif up.startswith('MAIL FROM:'):
                    mail_from = text[10:].strip().strip('<>')
                    send('250 OK')
                elif up.startswith('RCPT TO:'):
                    rcpts.append(text[8:].strip().strip('<>').strip())
                    send('250 OK')
                elif up == 'DATA':
                    send('354 End data with <CR><LF>.<CR><LF>')
                    await writer.drain()
                    chunks = []
                    while True:
                        ln = await reader.readline()
                        if not ln:
                            break
                        if ln.rstrip(b'\r\n') == b'.':
                            break
                        if ln.startswith(b'..'):
                            ln = ln[1:]
                        chunks.append(ln)
                    raw = b''.join(chunks)
                    self._dispatch(mail_from, rcpts, raw)
                    rcpts = []
                    send('250 OK queued')
                elif up == 'RSET':
                    mail_from, rcpts = '', []
                    send('250 OK')
                elif up == 'NOOP':
                    send('250 OK')
                elif up == 'QUIT':
                    send('221 Bye')
                    await writer.drain()
                    break
                else:
                    send('250 OK')
                await writer.drain()
        except Exception as e:
            print('[SMTP] 连接异常: %s' % e, flush=True)
        finally:
            try:
                writer.close()
            except Exception:
                pass

    def _dispatch(self, mail_from, rcpts, raw):
        try:
            text = raw.decode('utf-8', 'replace')
            subject = ''
            for ln in text.splitlines():
                if ln.lower().startswith('subject:'):
                    subject = ln[8:].strip()
                    break
            body_text = text
            try:
                import email as _email
                m = _email.message_from_bytes(raw)
                parts = []
                for p in m.walk():
                    if p.get_content_type() in ('text/plain', 'text/html'):
                        payload = p.get_payload(decode=True) or b''
                        cs = p.get_content_charset() or 'utf-8'
                        try:
                            parts.append(payload.decode(cs, 'replace'))
                        except Exception:
                            parts.append(payload.decode('utf-8', 'replace'))
                if parts:
                    body_text = '\n'.join(parts)
                if not subject:
                    subject = m.get('Subject') or ''
            except Exception:
                pass
            item = {
                'id': hashlib.md5(raw[:200] + str(time.time()).encode()).hexdigest()[:16],
                'ts': int(time.time()),
                'from': (mail_from or '').split('>')[0].strip(),
                'to': rcpts,
                'subject': subject,
                'text': body_text,
                'html': body_text,
            }
            for rc in rcpts:
                put_mail(rc, dict(item))
            print('[%s] 收信 -> %s  %s' % (datetime.now().strftime('%H:%M:%S'),
                                           ','.join(rcpts)[:60], subject[:40]), flush=True)
        except Exception as e:
            print('[SMTP] 处理失败: %s' % e, flush=True)

    async def serve(self):
        self.server = await asyncio.start_server(self.handle, self.host, self.port)
        print('SMTP 已监听 %s:%d（catch-all 域名 %s）' % (self.host, self.port, self.domain), flush=True)
        async with self.server:
            await self.server.serve_forever()


def run_smtp_thread(host, port, domain):
    def go():
        srv = SmtpServer(host, port, domain)
        try:
            asyncio.run(srv.serve())
        except Exception as e:
            print('[SMTP] 启动失败: %s' % e, flush=True)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------ Web
app = Flask(__name__)


def _new_sid():
    return secrets.token_hex(16)


def _current_mailbox():
    sid = request.cookies.get('sid')
    if not sid:
        return None
    s = _sessions.get(sid)
    if not s:
        return None
    if s['exp'] < time.time():
        _sessions.pop(sid, None)
        return None
    return s['address']


def _is_admin():
    sid = request.cookies.get('asid')
    if sid and _admin_sessions.get(sid, 0) >= time.time():
        return True
    # 也允许 token（注册机 / 脚本用）：header X-Admin-Token 或 ?token=
    tk = request.headers.get('X-Admin-Token') or request.args.get('token') or ''
    if ADMIN_PASSWORD and tk and secrets.compare_digest(tk, ADMIN_PASSWORD):
        return True
    return False


LOGIN_HTML = """<!doctype html><html><head><meta charset=utf-8><title>邮箱登录</title>
<style>body{font-family:system-ui;background:#f3f7f6;margin:0;padding:40px}
.box{max-width:420px;margin:6vh auto;background:#fff;padding:28px;border-radius:12px;border:1px solid #dde5e0}
input{width:100%;padding:10px;margin:6px 0 14px;border:1px solid #bbcfc7;border-radius:8px;box-sizing:border-box}
button{width:100%;padding:11px;background:#116752;color:#fff;border:0;border-radius:8px;font-weight:600}
.err{color:#a42a23;font-size:13px;margin-top:8px}</style></head><body>
<div class=box><h2>邮箱登录</h2>
<form method=post action="/api/login">
<input name=address placeholder="name@yourdomain.com" required>
<input name=password type=password placeholder="邮箱密码" required>
<button>登录收件箱</button></form>
<p style="font-size:12px;color:#607674">登录后可查看收件箱、提取验证码</p>
<div class=err>__ERR__</div></div></body></html>"""

ADMIN_HTML = """<!doctype html><html><head><meta charset=utf-8><title>邮箱管理台</title>
<style>body{font-family:system-ui;background:#f3f7f6;margin:0;padding:24px}
.box{max-width:900px;margin:0 auto;background:#fff;padding:24px;border-radius:12px;border:1px solid #dde5e0}
input,select{padding:9px;margin:4px 6px 12px 0;border:1px solid #bbcfc7;border-radius:8px}
button{padding:10px 16px;background:#116752;color:#fff;border:0;border-radius:8px;font-weight:600}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid #e0e8e4;padding:6px 8px;text-align:left}
textarea{width:100%;height:180px;font-family:monospace;font-size:12px}
.err{color:#a42a23}</style></head><body>
<div class=box><h2>邮箱管理台</h2>
<form method=post action="/api/admin/login">
<input name=password type=password placeholder="管理密码" required>
<button>进入</button></form>
<div class=err>__ERR__</div></div></body></html>"""


@app.route('/')
def index():
    return LOGIN_HTML.replace('__ERR__', '')


@app.route('/admin')
def admin_page():
    if not _is_admin():
        return ADMIN_HTML.replace('__ERR__', '')
    accs = load_accounts()
    rows = ''.join('<tr><td>%s</td><td>%s</td><td>%s</td></tr>' % (
        a, '启用' if v.get('enabled', True) else '停用',
        datetime.fromtimestamp(v.get('created_at', 0)).strftime('%m-%d %H:%M'))
        for a, v in list(accs.items())[-200:])
    return (ADMIN_HTML.replace('__ERR__', '') +
            '<div class=box style="margin-top:20px"><h3>批量建邮箱</h3>'
            '<form method=post action="/api/admin/batches">'
            '域名 <input name=domain value="%s" size=24>'
            '数量 <input name=count type=number value=100 min=1 max=100000>'
            '<select name=style><option value=random>8位随机</option>'
            '<option value=sequential>顺序编号 user000001</option></select>'
            '<button>创建</button></form>'
            '<p style="font-size:12px;color:#607674">创建后到 /api/admin/accounts 看列表，'
            '或 /api/admin/export?domain=... 下载 CSV（邮箱,密码）</p></div>'
            '<div class=box style="margin-top:20px"><h3>已有邮箱（最近 200）</h3>'
            '<table><tr><th>邮箱</th><th>状态</th><th>创建时间</th></tr>%s</table></div>'
            % (DOMAIN, rows))


@app.route('/api/login', methods=['POST'])
def api_login():
    if request.is_json:
        d = request.get_json(silent=True) or {}
        addr = (d.get('address') or '').strip().lower()
        pw = d.get('password') or ''
    else:
        addr = (request.form.get('address') or '').strip().lower()
        pw = request.form.get('password') or ''
    accs = load_accounts()
    acc = accs.get(addr)
    if not acc or not check_pw(acc, pw):
        return jsonify({'ok': False, 'error': '邮箱或密码不正确'}), 401
    if not acc.get('enabled', True):
        return jsonify({'ok': False, 'error': '该邮箱已停用'}), 403
    sid = _new_sid()
    _sessions[sid] = {'address': addr, 'exp': time.time() + 30 * 60}
    r = make_response(jsonify({'ok': True, 'address': addr}))
    r.set_cookie('sid', sid, max_age=30 * 60, httponly=True)
    return r


@app.route('/api/me')
def api_me():
    a = _current_mailbox()
    if not a:
        return jsonify({'ok': False, 'error': '请先登录'}), 401
    return jsonify({'ok': True, 'address': a})


@app.route('/api/messages')
def api_messages():
    a = _current_mailbox()
    if not a:
        return jsonify({'ok': False, 'error': '请先登录'}), 401
    ml = get_mails(a, 50)
    return jsonify({'ok': True, 'count': len(ml), 'mails': [
        {'id': m.get('id'), 'ts': m.get('ts'), 'from': m.get('from'),
         'subject': m.get('subject')} for m in ml]})


@app.route('/api/messages/<mid>')
def api_message(mid):
    a = _current_mailbox()
    if not a:
        return jsonify({'ok': False, 'error': '请先登录'}), 401
    for m in get_mails(a, 200):
        if m.get('id') == mid:
            return jsonify({'ok': True, 'mail': m, 'code': extract_code(m)})
    return jsonify({'ok': False, 'error': '邮件不存在'}), 404


@app.route('/api/code')
def api_code():
    """给注册机用：token=管理密码 或 已登录邮箱 cookie"""
    email = (request.args.get('email') or '').strip().lower()
    token = request.args.get('token') or ''
    if token and ADMIN_PASSWORD and secrets.compare_digest(token, ADMIN_PASSWORD):
        pass
    else:
        a = _current_mailbox()
        if not a or a != email:
            return jsonify({'ok': False, 'error': '需要 token 或登录'}), 401
    ml = get_mails(email, 20)
    for m in ml:
        c = extract_code(m)
        if c:
            return jsonify({'code': 0, 'verify_code': c, 'mail': m})
    return jsonify({'code': 7, 'msg': 'no code yet', 'count': len(ml)})


@app.route('/api/mails')
def api_mails():
    email = (request.args.get('email') or '').strip().lower()
    token = request.args.get('token') or ''
    if not (token and ADMIN_PASSWORD and secrets.compare_digest(token, ADMIN_PASSWORD)):
        return jsonify({'ok': False, 'error': '需要 token'}), 401
    ml = get_mails(email, int(request.args.get('limit') or 20))
    return jsonify({'code': 0, 'count': len(ml), 'mails': ml})


@app.route('/api/admin/login', methods=['POST'])
def api_admin_login():
    if request.is_json:
        pw = (request.get_json(silent=True) or {}).get('password') or ''
    else:
        pw = request.form.get('password') or ''
    if not ADMIN_PASSWORD or not secrets.compare_digest(pw, ADMIN_PASSWORD):
        return jsonify({'ok': False, 'error': '管理密码不正确'}), 401
    sid = _new_sid()
    _admin_sessions[sid] = time.time() + 12 * 3600
    r = make_response(jsonify({'ok': True}))
    r.set_cookie('asid', sid, max_age=12 * 3600, httponly=True)
    return r


@app.route('/api/admin/batches', methods=['POST'])
def api_admin_batches():
    if not _is_admin():
        return jsonify({'ok': False, 'error': '需要管理员登录'}), 401
    d = request.get_json(silent=True) or request.form
    domain = (d.get('domain') or DOMAIN).strip().lower()
    count = int(d.get('count') or 1)
    style = d.get('style') or 'random'
    out = create_batch(domain, count, style)
    return jsonify({'ok': True, 'count': len(out),
                    'accounts': [{'address': a, 'password': p} for a, p in out]})


@app.route('/api/admin/accounts')
def api_admin_accounts():
    if not _is_admin():
        return jsonify({'ok': False, 'error': '需要管理员登录'}), 401
    accs = load_accounts()
    prefix = (request.args.get('prefix') or '').lower()
    items = [{'address': a, 'enabled': v.get('enabled', True),
              'created_at': v.get('created_at', 0), 'password': v.get('password', '')}
             for a, v in accs.items() if not prefix or a.startswith(prefix)]
    return jsonify({'ok': True, 'total': len(items), 'items': items[:200]})


@app.route('/api/admin/export')
def api_admin_export():
    if not _is_admin():
        return jsonify({'ok': False, 'error': '需要管理员登录'}), 401
    accs = load_accounts()
    domain = (request.args.get('domain') or '').strip().lower()
    lines = ['email,password']
    for a, v in accs.items():
        if domain and not a.endswith('@' + domain):
            continue
        lines.append('%s,%s' % (a, v.get('password', '')))
    return Response('\n'.join(lines) + '\n', mimetype='text/csv')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='白银之城 自建邮箱服务 v2')
    ap.add_argument('--domain', default='localhost')
    ap.add_argument('--admin-password', default='')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--smtp-port', type=int, default=25)
    ap.add_argument('--http-port', type=int, default=8025)
    ap.add_argument('--data-dir', default='')
    ap.add_argument('--test', action='store_true')
    a = ap.parse_args()

    DOMAIN = a.domain
    ADMIN_PASSWORD = a.admin_password or secrets.token_urlsafe(9)
    DATA_DIR = a.data_dir or os.path.join(HERE, 'maildata')
    SMTP_PORT = 2525 if (a.test and a.smtp_port == 25) else a.smtp_port
    HTTP_PORT = a.http_port
    host = '127.0.0.1' if a.test else a.host

    os.makedirs(DATA_DIR, exist_ok=True)
    print('=' * 62)
    print('自建邮箱服务 v2  域名=%s' % DOMAIN)
    print('SMTP  :%d' % SMTP_PORT)
    print('HTTP  :%d' % HTTP_PORT)
    print('管理台: http://%s:%d/admin   管理密码: %s' % (host, HTTP_PORT, ADMIN_PASSWORD))
    print('取码  : http://%s:%d/api/code?token=%s&email=<addr>' % (host, HTTP_PORT, ADMIN_PASSWORD))
    print('=' * 62)

    run_smtp_thread(host, SMTP_PORT, DOMAIN)
    time.sleep(0.5)
    app.run(host=host, port=HTTP_PORT, threaded=True)
