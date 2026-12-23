# -*- coding: utf-8 -*-
"""BYZC 换绑定邮箱（本地小网页，独立工具，不进协议客户端）。

为什么单独做：换绑是「售后」动作（一台机器处理所有号），
协议客户端是「跑号」用的、每台机器都有一份；混在一起反而难维护。

用法：
    python rebind_ui.py
    浏览器打开 http://127.0.0.1:8898/

贴 原账号（截图里那串：账号 空格 邮箱|邮箱密码|游戏密码|角色ID）→ 贴新邮箱
→ 开始换绑 → 自动读码（新邮箱带「收信链接」时）/ 手动填码 → 出结果行：
    新邮箱----邮箱密码----游戏密码----收信链接
那行就是给买家的，买家以后想再看验证码，直接开「收信链接」。
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'core'))

import silver_autoreg as A
import sn_login
import skmail_code

WEB_DC = 'silver_pcen_prod'
APP_DC = A.DC_APP_ID
WHOAMI = 'rebind-ui 2026-12-22.1'

JOBS = {}                      # sid -> job dict
JOB_LOCK = threading.Lock()


# ------------------------------------------------------------------ 解析输入
def _split_fields(s):
    """切字段：优先 ---- / | 分隔，再按空白拆（截图那串是「账号 空格 邮箱|…」）。"""
    s = (s or '').strip()
    for sep in ('-----', '----', '_____', '|'):
        if sep in s:
            s = s.replace(sep, '\n')
    out = []
    for line in s.splitlines():
        out += [x.strip() for x in line.replace('\t', ' ').split() if x.strip()]
    return out


def parse_old(text):
    """原账号 → {mail, pws:[候选游戏密码], rid}。

    支持：
        3607808618 beww...@euploading.com|邮箱密码|游戏密码|角色ID   （截图格式）
        邮箱----游戏密码----邮箱密码
        邮箱----游戏密码
        邮箱 游戏密码
    """
    t = (text or '').strip()
    if not t:
        raise ValueError('原账号没填')
    # 邮箱可能在 '|' 分隔的多段里
    parts = []
    for line in t.splitlines():
        parts += _split_fields(line)
    mail = next((p for p in parts if '@' in p), '')
    if not mail:
        raise ValueError('原账号里没找到邮箱')
    pws = []
    rid = ''
    for p in parts:
        if p == mail:
            continue
        if p.isdigit() and len(p) >= 6:
            rid = rid or p
            continue
        if '@' in p:
            continue
        if p and p not in pws:
            pws.append(p)
    if not pws:
        raise ValueError('原账号里没找到游戏密码')
    return {'mail': mail.lower(), 'pws': pws, 'rid': rid}


def parse_new(text):
    """新邮箱一行 → {mail, mail_pw, link, raw}。支持带/不带收信链接。"""
    t = (text or '').strip()
    if not t:
        raise ValueError('新邮箱没填')
    line = next((x.strip() for x in t.splitlines() if x.strip()), '')
    link = ''
    # 链接里带 & 和 ?，不能按空格切完再找：先按 ---- 拆，再在每段里找 http
    segs = [x.strip() for x in line.replace('_____', '----').split('----') if x.strip()]
    if len(segs) <= 1:
        segs = [x.strip() for x in line.split() if x.strip()]
    for seg in segs:
        if seg.startswith('http://') or seg.startswith('https://'):
            link = seg
    rest = [s for s in segs if s != link]
    mail = next((p for p in rest if '@' in p), '')
    if not mail:
        raise ValueError('新邮箱里没找到邮箱地址')
    other = [p for p in rest if p != mail and '@' not in p]
    mail_pw = other[0] if other else ''
    return {'mail': mail.lower(), 'mail_pw': mail_pw, 'link': link, 'raw': line}


# ------------------------------------------------------------------ 协议动作
# 全部走 rebind_core（和买家自助页用的是同一份实现，避免两套代码各错一处）
import rebind_core as RC


def _cli(service, udid=None):
    return RC._cli(service, udid=udid)


def _is_fatal_login(msg):
    return RC._fatal_login(msg)


def login_try(mail, pws, log, n=3, udid=None):
    return RC.login_try(mail, pws, log, n=n, udid=udid)


def access_token(ct, ht, log, n=4, udid=None):
    return RC.access_token(ct, ht, log, n=n, udid=udid)


def send_code(new_mail, log, n=4):
    return RC.send_code(new_mail, log, n=n)


def reset_account(at, new_mail, code, log, n=4):
    return RC.reset_account(at, new_mail, code, log, n=n)


# ------------------------------------------------------------------ 任务
def _job(sid):
    with JOB_LOCK:
        return JOBS.get(sid)


def _log(sid, msg):
    with JOB_LOCK:
        j = JOBS.get(sid)
        if j is not None:
            j['logs'].append('%s %s' % (time.strftime('%H:%M:%S'), msg))


def _set(sid, **kw):
    with JOB_LOCK:
        j = JOBS.get(sid)
        if j is not None:
            j.update(kw)


def _run(sid, old, new):
    try:
        _log(sid, '原账号 %s' % old['mail'])
        _log(sid, '新邮箱 %s' % new['mail'])
        _log(sid, '① 登录…')
        game_pw, ct, ht, sdk, udid = login_try(old['mail'], old['pws'],
                                               lambda m: _log(sid, m))
        _log(sid, '  登录成功 sdkUid=%s' % sdk)
        _set(sid, game_pw=game_pw, sdk=sdk, udid=udid)

        _log(sid, '② 换 accessToken…')
        at = access_token(ct, ht, lambda m: _log(sid, m), udid=udid)
        _set(sid, at=at)

        _log(sid, '③ 给新邮箱发验证码…')
        r = send_code(new['mail'], lambda m: _log(sid, m))
        cd = (r.get('data') or {}).get('coolDownSeconds')
        _log(sid, '  已发（cooldown %s 秒）' % cd)

        code = ''
        if new['link']:
            _log(sid, '④ 自动读收信链接…')
            t0 = time.time()
            while time.time() - t0 < 100:
                try:
                    c, plain, raw = skmail_code.code_of(new['link'], timeout=15)
                except Exception as e:
                    c = None
                    _log(sid, '  链接请求失败: %s' % str(e)[:60])
                if c:
                    code = c
                    break
                time.sleep(4)

        if code:
            _log(sid, '  读到验证码 %s' % code)
        else:
            _set(sid, status='need_code')
            _log(sid, '④ 没自动读到码 → 请手动填 6 位验证码')
            return

        _finish(sid, at, new, code)
    except Exception as e:
        _log(sid, '出错：%s' % str(e)[:200])
        _set(sid, status='error', error=str(e)[:200])


def _finish(sid, at, new, code):
    _log(sid, '⑤ 提交换绑…')
    r = reset_account(at, new['mail'], code, lambda m: _log(sid, m))
    _log(sid, '  结果 %s' % json.dumps(r, ensure_ascii=False)[:120])
    result = '%s----%s----%s----%s' % (new['mail'], new['mail_pw'],
                                       _job(sid).get('game_pw', ''), new['link'])
    _set(sid, status='done', result=result)
    _log(sid, '换绑成功 → 结果行已生成，可复制给买家')


# ------------------------------------------------------------------ 页面
PAGE = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BYZC 换绑定邮箱</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,'Microsoft YaHei';background:#eef7ef;color:#123;padding:18px 12px 60px}
.wrap{max-width:900px;margin:0 auto}
h1{font-size:20px;margin-bottom:10px}
.card{background:#fff;border:1px solid #cfe3d3;border-radius:12px;padding:14px;margin-bottom:12px}
h2{font-size:13px;color:#2b6b3f;margin-bottom:6px}
textarea{width:100%;min-height:76px;border:1px solid #cfe3d3;border-radius:8px;padding:8px;
 font-family:Consolas,monospace;font-size:13px;resize:vertical}
button{border:0;border-radius:8px;padding:10px 20px;font-size:15px;font-weight:700;
 cursor:pointer;background:#1e9f56;color:#fff}
button:disabled{opacity:.5;cursor:not-allowed}
button.ghost{background:#eef5ef;color:#1e9f56;border:1px solid #cfe3d3}
.hint{color:#5c7a63;font-size:12px;margin-top:4px}
.log{white-space:pre-wrap;font-family:Consolas,monospace;font-size:12px;color:#2c4a35;
 background:#f5fbf6;border-radius:8px;padding:8px;min-height:90px;max-height:200px;overflow:auto}
.res{font-family:Consolas,monospace;font-size:13px;word-break:break-all;background:#eaf9ee;
 border:1px dashed #7dd39b;border-radius:8px;padding:8px;margin-top:6px}
.row{display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap}
input{flex:1;min-width:120px;border:1px solid #cfe3d3;border-radius:8px;padding:8px;font-size:14px}
</style></head><body>
<div class="wrap">
<h1>BYZC 换绑定邮箱</h1>
<div class="card">
  <h2>1 原账号（截图那串直接粘）</h2>
  <textarea id="old" placeholder="3607808618 beww...@euploading.com|邮箱密码|游戏密码|角色ID"></textarea>
  <div class="hint">格式：账号 空格 邮箱|邮箱密码|游戏密码|角色ID ；或 邮箱----游戏密码----邮箱密码</div>
</div>
<div class="card">
  <h2>2 新换绑邮箱（新邮箱----邮箱密码----收信链接）</h2>
  <textarea id="new" placeholder="viviane9426865@sk8591.cn----邮箱密码----https://mail.sk8591.cn/api/mail?u=...&p=...&f=html"></textarea>
  <div class="hint">留空 = 用本工具后台池子（没配）；填了的必须没注册过游戏。</div>
</div>
<div class="row">
  <button id="go">开始换绑</button>
  <button id="codego" class="ghost" style="display:none">提交验证码</button>
  <input id="code" placeholder="收到 6 位验证码填这里" style="display:none;max-width:220px">
</div>
<div class="card" style="margin-top:12px">
  <h2>日志</h2>
  <div class="log" id="log"></div>
</div>
<div class="card" id="rescard" style="display:none">
  <h2>换绑成功（复制这行给买家）</h2>
  <div class="res" id="res"></div>
  <div class="row"><button class="ghost" id="copy">复制结果行</button></div>
</div>
</div>
<script>
let SID = '';
const $ = id => document.getElementById(id);
function esc(s){return String(s==null?'':s).replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));}
async function post(p, b){ const r = await fetch(p, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})}); return r.json(); }
async function poll(){
  if(!SID) return;
  try{
    const r = await fetch('/api/state?sid='+encodeURIComponent(SID));
    const j = await r.json();
    $('log').textContent = (j.logs||[]).join('\n');
    $('log').scrollTop = $('log').scrollHeight;
    if(j.status === 'need_code'){ $('code').style.display=''; $('codego').style.display=''; }
    if(j.status === 'done'){
      $('rescard').style.display=''; $('res').textContent = j.result||'';
      $('go').disabled = false; $('code').style.display='none'; $('codego').style.display='none';
      return;
    }
    if(j.status === 'error'){ $('go').disabled = false; return; }
    setTimeout(poll, 800);
  }catch(e){ setTimeout(poll, 1500); }
}
$('go').onclick = async () => {
  const old = $('old').value.trim(), nw = $('new').value.trim();
  if(!old){ alert('请贴原账号'); return; }
  if(!nw){ alert('请贴新邮箱'); return; }
  $('go').disabled = true; $('rescard').style.display='none';
  const j = await post('/api/bind', {old, new: nw});
  if(j.error){ alert(j.error); $('go').disabled=false; return; }
  SID = j.sid; setTimeout(poll, 300);
};
$('codego').onclick = async () => {
  const code = $('code').value.trim();
  if(!/^\d{6}$/.test(code)){ alert('要 6 位数字'); return; }
  $('codego').disabled = true;
  await post('/api/finish', {sid: SID, code});
  $('codego').disabled = false;
  setTimeout(poll, 300);
};
$('copy').onclick = () => { const t=$('res').textContent; if(navigator.clipboard) navigator.clipboard.writeText(t); };
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        try:
            return json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            return {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == '/':
            return self._send(200, PAGE, 'text/html; charset=utf-8')
        if u.path == '/api/state':
            sid = (q.get('sid') or [''])[0]
            j = _job(sid)
            if not j:
                return self._send(404, {'ok': False, 'error': 'no such job'})
            with JOB_LOCK:
                out = {'ok': True, 'status': j.get('status'), 'logs': j.get('logs', [])[-200:],
                       'result': j.get('result', ''), 'error': j.get('error', '')}
            return self._send(200, out)
        self._send(404, {'error': 'not found'})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        b = self._body()
        if u.path == '/api/bind':
            try:
                old = parse_old(b.get('old') or '')
                new = parse_new(b.get('new') or '')
            except Exception as e:
                return self._send(400, {'ok': False, 'error': str(e)[:120]})
            sid = uuid.uuid4().hex[:16]
            with JOB_LOCK:
                JOBS[sid] = {'status': 'running', 'logs': [], 'result': '', 'error': '',
                             'new': new, 'old': old}
            threading.Thread(target=_run, args=(sid, old, new), daemon=True).start()
            return self._send(200, {'ok': True, 'sid': sid})
        if u.path == '/api/finish':
            sid = b.get('sid') or ''
            code = str(b.get('code') or '').strip()
            j = _job(sid)
            if not j:
                return self._send(404, {'ok': False, 'error': 'no such job'})
            if not (code.isdigit() and len(code) == 6):
                return self._send(400, {'ok': False, 'error': '验证码要 6 位数字'})
            at = j.get('at') or ''
            new = j.get('new') or {}
            _set(sid, status='running', error='')
            threading.Thread(target=lambda: (_finish(sid, at, new, code)), daemon=True).start()
            return self._send(200, {'ok': True})
        self._send(404, {'error': 'not found'})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8898)
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), H)
    print('rebind ui: http://%s:%d/  (%s)' % (a.host, a.port, WHOAMI))
    srv.serve_forever()


if __name__ == '__main__':
    main()
