# -*- coding: utf-8 -*-
"""BYZC 换绑定邮箱 —— 买家/自己用的自助页（http 8899）。

流程（协议侧，实测）：
    旧邮箱 + 游戏密码 ──登录──▶ accessToken ──▶ 给新邮箱发 6 位码 ──▶ reset-account
    · 不需要旧邮箱的验证码（旧邮箱（mail.tm）收不到信不影响）
    · 换绑后：登录邮箱 = 新邮箱，游戏密码不变，sdkUid 不变
    · 登录和 access-token 必须用同一个 udid（不一致会报 1028）。
      账号库里有就用注册时的（rebind_core.find_udid），没有就随机生成一个。
    · accessToken 15 分钟有效；验证码 5 分钟有效；同一新邮箱 120 秒冷却。

用法：
    python mailtm_viewer.py                 # 127.0.0.1:8899
    python mailtm_viewer.py --host 0.0.0.0 --port 8899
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

# DNS 兜底：本地宽带 DNS 抽风时用公共 DNS 自己解析（导入即生效）
try:
    import netfix as _netfix
    _netfix.warm(('login.elementagames.com',))
except Exception:
    _netfix = None

import rebind_core as RC

UI_VER = '2026-12-23.1'

JOBS = {}
JOB_LOCK = threading.Lock()
JOB_TTL = 3600.0


# ------------------------------------------------------------------ 输入解析
def _split_fields(s):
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
        邮箱----游戏密码----邮箱密码
        邮箱----游戏密码
        邮箱 游戏密码
        3607808618 邮箱|邮箱密码|游戏密码|角色ID   （第三方工具那种格式）
    """
    parts = _split_fields(text)
    mail = next((p for p in parts if '@' in p), '')
    if not mail:
        raise ValueError('原账号里没找到邮箱 / 이전 이메일을 찾을 수 없습니다')
    pws, rid = [], ''
    for p in parts:
        if p == mail or '@' in p:
            continue
        if p.isdigit() and len(p) >= 6:
            rid = rid or p
            continue
        if p and p not in pws:
            pws.append(p)
    if not pws:
        raise ValueError('原账号里没找到游戏密码 / 게임 비밀번호를 찾을 수 없습니다')
    # 「账号 空格 邮箱|邮箱密码|游戏密码|角色ID」这种：带角色ID 的格式里，
    # 后一个是游戏密码 → 先试它（少挨一次密码错误计数）
    if rid and len(pws) >= 2:
        pws = [pws[-1]] + pws[:-1]
    return {'mail': mail.lower(), 'pws': pws, 'rid': rid}


def parse_new(text):
    """新邮箱 → {mail, mail_pw, link}。"""
    line = next((x.strip() for x in (text or '').splitlines() if x.strip()), '')
    if not line:
        raise ValueError('新邮箱没填 / 새 이메일을 입력하세요')
    link = ''
    segs = [x.strip() for x in line.replace('_____', '----').split('----') if x.strip()]
    if len(segs) <= 1:
        segs = [x.strip() for x in line.split() if x.strip()]
    for s in segs:
        if s.startswith('http://') or s.startswith('https://'):
            link = s
    rest = [s for s in segs if s != link]
    mail = next((p for p in rest if '@' in p), '')
    if not mail:
        raise ValueError('新邮箱里没找到邮箱地址 / 새 이메일 주소를 찾을 수 없습니다')
    other = [p for p in rest if p != mail and '@' not in p]
    return {'mail': mail.lower(), 'mail_pw': (other[0] if other else ''), 'link': link}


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


def _gc():
    now = time.time()
    with JOB_LOCK:
        for k in [k for k, v in JOBS.items() if now - v.get('t', 0) > JOB_TTL]:
            JOBS.pop(k, None)


def _link_code(link, wait=100):
    """从收信链接里等验证码（sk8591 那种 api/mail?u=..&p=..&f=html）。"""
    try:
        import skmail_code as SK
    except Exception:
        return ''
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            c, _, _ = SK.code_of(link, timeout=15)
            if c:
                return c
        except Exception:
            pass
        time.sleep(4)
    return ''


# tempmail.plus 的域名（带这几个域的新邮箱不用买家手填码，服务端自己去读）
PLUS_DOMAINS = ('mailto.plus', 'fexpost.com', 'fexbox.org', 'rover.info',
                'fextemp.com', 'any.pink', 'merepost.com', 'mailbox.in.ua')


def is_plus_mail(mail):
    return (mail or '').strip().lower().rsplit('@', 1)[-1] in PLUS_DOMAINS


def _plus_code(mail, wait=90):
    """从 tempmail.plus 的收件箱里等验证码（这个服务不用密码，按地址查就行）。

    跟注册机里 TempMailPlus._pick_code 同一套逻辑：先剥 <style>/<script>
    （HTML 里 #071425 这种颜色值是 6 位数字，会把码认错），再取上下文带
    code/verification 的那个 6 位。
    """
    import re as _re
    import requests as _rq
    s = _rq.Session()
    s.trust_env = False
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            j = s.get('https://tempmail.plus/api/mails',
                      params={'email': mail, 'limit': 10}, timeout=15).json()
        except Exception:
            time.sleep(3)
            continue
        for m in (j.get('mail_list') or []):
            try:
                d = s.get('https://tempmail.plus/api/mails/%s' % m.get('mail_id'),
                          params={'email': mail, 'limit': 1}, timeout=15).json()
            except Exception:
                continue
            h = _re.sub(r'<(style|script)[\s\S]*?</\1>', ' ', d.get('html') or '', flags=_re.I)
            txt = _re.sub(r'\s+', ' ', _re.sub(r'<[^>]+>', ' ', h) or (d.get('text') or ''))
            for mm in _re.finditer(r'(?<!\d)(\d{6})(?!\d)', txt):
                ctx = txt[max(0, mm.start() - 60):mm.end() + 60].lower()
                if any(k in ctx for k in ('code', 'verification', 'verify', '验证', '인증')):
                    return mm.group(1)
            mm = _re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
            if mm:
                return mm.group(1)
        time.sleep(3)
    return ''


def _run(sid, old, new):
    try:
        _log(sid, '原邮箱 %s' % old['mail'])
        _log(sid, '新邮箱 %s' % new['mail'])
        try:
            RC._netfix_warm()
        except Exception:
            pass

        # 先查一下新邮箱是不是已经被注册过（39 DUPLICATE_REGISTERED_ERROR）——
        # 早发现早提示，别等登录/发码走完才报错
        try:
            _log(sid, '⓪ 检查新邮箱是否已被注册…')
            ex = RC.account_exists(new['mail'])
            if ex:
                _log(sid, '  新邮箱已被注册 → 换一个没注册过的邮箱')
                _set(sid, status='error',
                     error='这个新邮箱已经注册过游戏了，换一个没用过的邮箱 / '
                           '이미 게임에 가입된 이메일입니다. 다른 이메일을 사용하세요')
                return
            _log(sid, '  新邮箱没被注册，可以换')
        except Exception as e:
            # 这个检查只是提前提示，失败了不影响后面
            _log(sid, '  (检查跳过：%s)' % str(e)[:60])

        _log(sid, '① 登录…')
        gpw, ct, ht, sdk, udid = RC.login_try(old['mail'], old['pws'],
                                               lambda m: _log(sid, m))
        _log(sid, '  登录成功 sdkUid=%s' % sdk)
        _set(sid, game_pw=gpw, sdk=sdk, udid=udid)

        _log(sid, '② 换 accessToken…')
        at = RC.access_token(ct, ht, lambda m: _log(sid, m), udid=udid)
        _set(sid, at=at)

        _log(sid, '③ 给新邮箱发验证码…')
        r = RC.send_code(new['mail'], lambda m: _log(sid, m))
        cd = (r.get('data') or {}).get('coolDownSeconds')
        _log(sid, '  已发出（重发冷却 %s 秒，5 分钟内有效）' % cd)

        code = ''
        if new.get('link'):
            _log(sid, '④ 从收信链接读码…')
            code = _link_code(new['link'])
        if not code and is_plus_mail(new['mail']):
            # tempmail.plus 的邮箱不用买家手填：服务端自己按地址去查收件箱
            _log(sid, '④ 这是 tempmail.plus 邮箱，自动读码…')
            code = _plus_code(new['mail'])

        if not code:
            _set(sid, status='need_code',
                 msg='%s 로 인증번호를 보냈습니다. 6자리 숫자를 입력해 주세요 / 验证码已发到 %s，请查看后填入'
                     % (new['mail'], new['mail']))
            _log(sid, '④ 请看新邮箱，把 6 位验证码填进来 / 새 이메일의 인증번호를 입력하세요')
            return
        _log(sid, '  读到验证码 %s' % code)
        _finish(sid, at, new, code)
    except Exception as e:
        _log(sid, '出错：%s' % str(e)[:200])
        _set(sid, status='error', error=str(e)[:200])


def _finish(sid, at, new, code):
    _log(sid, '⑤ 提交换绑…')
    try:
        r = RC.reset_account(at, new['mail'], code, lambda m: _log(sid, m))
    except Exception as e:
        msg = str(e)
        _log(sid, '  提交失败：%s' % msg[:160])
        c = RC.err_code(msg)
        if c == 48 or c == 49 or c == 1028:
            # 验证码过期/失效、登录失效 → 只能重来
            _set(sid, status='error', error=RC.err_text(msg))
        elif c in (32, 2003, 2009, 2011):
            # 码不对 / 次数超限：留着 accessToken（15 分钟有效），让买家重填/重发
            if c == 2009 or c == 2011:
                _set(sid, status='need_code',
                     msg='인증번호 오류 횟수 초과. 「재전송」을 눌러 새 번호를 받은 후 다시 입력해 주세요 / 错误次数超限：请点「重新发码」再填新码')
            else:
                _set(sid, status='need_code',
                     msg='인증번호가 올바르지 않습니다. 이메일을 다시 확인해 주세요 / 验证码不正确，请再看一眼邮箱重填')
        else:
            _set(sid, status='error', error=RC.err_text(msg))
        return
    _log(sid, '  提交成功 %s' % json.dumps(r, ensure_ascii=False)[:100])
    j = _job(sid) or {}
    gp = j.get('game_pw') or ''
    if new.get('mail_pw'):
        result = '%s----%s----%s' % (new['mail'], new['mail_pw'], gp)
    else:
        result = '%s----%s' % (new['mail'], gp)
    _set(sid, status='done', result=result, msg='')
    _log(sid, '换绑成功：%s' % new['mail'])


# ------------------------------------------------------------------ 页面
PAGE = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BYZC 换绑定邮箱</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:system-ui,-apple-system,'Microsoft YaHei';background:#eef7ef;color:#14261a;padding:22px 14px 70px}
.wrap{max-width:860px;margin:0 auto}
h1{font-size:22px;letter-spacing:1px}
.sub{color:#5d7a67;font-size:13px;margin:6px 0 16px}
.card{background:#fff;border:1px solid #d3e6d6;border-radius:14px;padding:16px;margin-bottom:12px;
 box-shadow:0 1px 3px rgba(20,60,35,.05)}
.sec{font-size:14px;font-weight:700;color:#1e7a45;margin-bottom:8px}
textarea{width:100%;min-height:72px;border:1px solid #cfe3d3;border-radius:10px;padding:10px;
 font-family:Consolas,monospace;font-size:13px;resize:vertical;line-height:1.6}
input{width:100%;border:1px solid #cfe3d3;border-radius:10px;padding:10px;font-size:15px}
.hint{color:#69806f;font-size:12px;margin-top:6px;line-height:1.6}
button{border:0;border-radius:10px;padding:11px 26px;font-size:15px;font-weight:700;cursor:pointer;
 background:#1e9f56;color:#fff}
button:disabled{opacity:.45;cursor:not-allowed}
button.ghost{background:#eff7f0;color:#1e7a45;border:1px solid #cfe3d3}
button.mini{padding:6px 14px;font-size:12px;border-radius:8px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px}
.log{white-space:pre-wrap;font-family:Consolas,monospace;font-size:12px;color:#2c4a35;
 background:#f4fbf5;border-radius:10px;padding:10px;min-height:90px;max-height:210px;overflow:auto;line-height:1.6}
.res{font-family:Consolas,monospace;font-size:14px;word-break:break-all;background:#e9f9ee;
 border:1px dashed #7bd39a;border-radius:10px;padding:12px;margin-top:8px}
.msg{font-size:13px;color:#1e7a45;margin-top:8px;line-height:1.6}
.msg.warn{color:#b26a00}
.msg.err{color:#d93025}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:rgba(30,159,86,.96);
 color:#fff;padding:10px 18px;border-radius:10px;font-size:14px;opacity:0;transition:opacity .2s;
 pointer-events:none;max-width:90vw;text-align:center}
.toast.show{opacity:1}
.toast.err{background:rgba(217,48,37,.95)}
.st{display:inline-block;font-size:12px;padding:3px 12px;border-radius:99px;background:#eef5fc;color:#4a6f92}
.st.ok{background:#e8f8f0;color:#1e9f56}
.st.err{background:#fdeceb;color:#d93025}
.warnbar{background:#fff8e6;border:1px solid #f0d9a8;color:#8a5a00;border-radius:10px;padding:10px 12px;
 font-size:12.5px;margin-bottom:12px;line-height:1.7}
</style></head><body>
<div class="wrap">
  <h1>BYZC 换绑定邮箱 <span style="font-size:15px;color:#5d7a67">이메일 변경</span></h1>
  <div class="sub">旧邮箱收不到码也能换<br>이전 메일로 인증번호를 못 받아도 변경 가능합니다</div>

  <div class="card">
    <div class="sec">1 原账号 / 이전 계정</div>
    <textarea id="old" placeholder="邮箱----游戏密码----邮箱密码&#10;abc@euploading.com----Abc123456----Xy9Kd2"></textarea>
    <div class="hint">粘贴卖家给的那一行<br>판매자께서 보내주신 내용을 그대로 복사해서 붙여넣으세요</div>
  </div>

  <div class="card">
    <div class="sec">2 新邮箱 / 새 이메일</div>
    <textarea id="new" placeholder="你的新邮箱&#10;xxxx@163.com / xxxx@naver.com"></textarea>
    <div class="hint">163 / QQ / Outlook / Gmail / Naver 都行，没注册过游戏的邮箱<br>네이버, 지메일, 163, 아웃룩 등 사용 가능하며 게임 가입하지 않은 이메일 주소만 입력하세요<br>tempmail.plus 的邮箱会自动读码，不用手填<br>tempmail.plus 이메일은 자동으로 인증번호를 읽습니다<br>QQ 邮箱收不到码就翻「垃圾邮件」/ 스팸함도 확인해 주세요</div>
    <div class="row">
      <button id="go">开始换绑 / 변경 시작</button>
      <span class="st" id="st">空闲 / 대기</span>
      <button id="copy" class="ghost mini" style="display:none">复制 / 복사</button>
    </div>
  </div>

  <div class="card" id="codeCard" style="display:none">
    <div class="sec">3 验证码 / 인증번호</div>
    <div class="row" style="margin-top:0">
      <input id="code" placeholder="6 位验证码 / 6자리 인증번호" maxlength="6"
             inputmode="numeric" autocomplete="off"
             style="max-width:240px;letter-spacing:3px;font-size:16px;text-align:center">
      <button id="finish">提交 / 확인</button>
      <button id="resend" class="ghost mini">重新发码 / 재전송</button>
    </div>
    <div class="msg warn" id="codeMsg"></div>
  </div>

  <div class="card">
    <div class="sec">日志 / 로그</div>
    <div class="log" id="log"></div>
  </div>

  <div class="card" id="resCard" style="display:none">
    <div class="sec">换绑成功 / 변경 완료</div>
    <div class="res" id="res"></div>
    <div class="hint">发给买家 / 구매자분께 보내드리세요（新邮箱----游戏密码）</div>
  </div>
</div>
<div class="toast" id="toast"></div>
<script>
const $ = id => document.getElementById(id);
let SID = '', RUNNING = false, LAST = '';
function toast(m, bad){ const t=$('toast'); t.textContent=m;
  t.className='toast show'+(bad?' err':'');
  clearTimeout(window._tt); window._tt=setTimeout(()=>t.className='toast', 2600); }
async function post(p, b){
  const r = await fetch(p, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(b||{})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
function setSt(txt, cls){ const e=$('st'); e.textContent=txt; e.className='st'+(cls?(' '+cls):''); }
function logLines(lines){ $('log').textContent = (lines||[]).join('\n'); $('log').scrollTop=$('log').scrollHeight; }

function show(id, on){ $(id).style.display = on ? '' : 'none'; }

async function poll(){
  if(!SID) return;
  try{
    const r = await fetch('/api/rebind/state?sid=' + encodeURIComponent(SID));
    const j = await r.json();
    if(j.logs) logLines(j.logs);
    if(j.status === 'need_code'){
      show('codeCard', true);
      $('finish').disabled = false;
      $('codeMsg').textContent = j.msg || '验证码已发到新邮箱，请查看后填入 / 새 이메일로 인증번호가 전송되었습니다. 확인 후 입력해 주세요';
      if(LAST !== 'need_code'){ setSt('等验证码 / 대기',''); toast('验证码已发，请查看邮箱 / 인증번호가 전송되었습니다'); }
      LAST = 'need_code';
      return;
    }
    if(j.status === 'done'){
      show('codeCard', false); show('resCard', true);
      $('res').textContent = j.result || '';
      show('copy', true);
      $('go').disabled = false; RUNNING = false;
      if(LAST !== 'done'){ setSt('换绑成功 / 완료','ok'); toast('换绑成功 / 변경이 완료되었습니다'); }
      LAST = 'done';
      return;
    }
    if(j.status === 'error'){
      $('go').disabled = false; RUNNING = false;
      if(LAST !== 'error:' + (j.error||'')){ setSt('失败 / 실패','err'); toast('换绑失败：' + (j.error || ''), true); }
      LAST = 'error:' + (j.error||'');
      return;
    }
    LAST = j.status;
    setTimeout(poll, 900);
  }catch(e){ setTimeout(poll, 1500); }
}

$('go').onclick = async () => {
  if(RUNNING) return;
  const old = $('old').value.trim(), nw = $('new').value.trim();
  if(!old || !nw){ toast('两格都要填 / 두 칸 모두 입력해 주세요', true); return; }
  RUNNING = true; $('go').disabled = true; LAST = '';
  show('resCard', false); show('codeCard', false); show('copy', false);
  $('log').textContent = ''; setSt('连接中… / 연결 중…');
  try{
    const j = await post('/api/rebind/auto', {old_text: old, new_text: nw});
    SID = j.sid;
    setSt('换绑中… / 변경 중…');
    poll();
  }catch(e){
    setSt('失败 / 실패', 'err'); toast('启动失败：' + e.message, true);
    $('go').disabled = false; RUNNING = false;
  }
};
$('finish').onclick = async () => {
  const code = $('code').value.trim();
  if(!/^\d{6}$/.test(code)){ toast('要 6 位数字 / 6자리 숫자를 입력해 주세요', true); return; }
  $('finish').disabled = true;
  try{
    await post('/api/rebind/code', {sid: SID, code: code});
    LAST = '';
    show('codeCard', false);
    setSt('提交中… / 확인 중…');
    setTimeout(poll, 400);
  }catch(e){ toast('提交失败：' + e.message, true); $('finish').disabled = false; }
};
$('code').addEventListener('keydown', e=>{ if(e.key === 'Enter') $('finish').click(); });
$('resend').onclick = async () => {
  $('resend').disabled = true;
  try{
    const r = await post('/api/rebind/resend', {sid: SID});
    toast('已重新发码 / 인증번호를 재전송했습니다' + (r.cooldown ? '（' + r.cooldown + '초）' : ''));
    $('code').value = '';
  }catch(e){ toast('重发失败：' + e.message, true); }
  $('resend').disabled = false;
};
$('copy').onclick = () => {
  const t = $('res').textContent;
  if(navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(()=>toast('已复制 / 복사되었습니다'));
  else { const ta=document.createElement('textarea'); ta.value=t; document.body.appendChild(ta); ta.select();
         try{ document.execCommand('copy'); toast('已复制'); }catch(e){} document.body.removeChild(ta); }
};
setInterval(()=>{
  if(!SID) return;
  fetch('/api/rebind/state?sid=' + encodeURIComponent(SID)).then(r=>r.json()).then(j=>{
    if(j.logs) logLines(j.logs);
  }).catch(()=>{});
}, 1500);
</script>
</body></html>"""


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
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
        if u.path == '/api/rebind/state':
            sid = (q.get('sid') or [''])[0]
            j = _job(sid)
            if not j:
                return self._send(404, {'ok': False, 'error': '没有这个任务'})
            with JOB_LOCK:
                out = {'ok': True, 'status': j.get('status'), 'logs': j.get('logs', [])[-200:],
                       'result': j.get('result', ''), 'error': j.get('error', ''),
                       'msg': j.get('msg', '')}
            return self._send(200, out)
        if u.path == '/api/ping':
            return self._send(200, {'ok': True, 'ui_ver': UI_VER})
        self._send(404, {'error': 'not found'})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        b = self._body()
        if u.path == '/api/rebind/auto':
            try:
                old = parse_old(b.get('old_text') or b.get('old') or '')
                new = parse_new(b.get('new_text') or b.get('new') or '')
            except Exception as e:
                return self._send(400, {'ok': False, 'error': str(e)[:120]})
            _gc()
            sid = uuid.uuid4().hex[:16]
            with JOB_LOCK:
                JOBS[sid] = {'status': 'running', 'logs': [], 'result': '', 'error': '',
                             'msg': '', 'old': old, 'new': new, 't': time.time()}
            threading.Thread(target=_run, args=(sid, old, new), daemon=True).start()
            return self._send(200, {'ok': True, 'sid': sid})

        if u.path == '/api/rebind/resend':
            sid = (b.get('sid') or '')
            j = _job(sid)
            if not j:
                return self._send(404, {'ok': False, 'error': '没有这个任务'})
            new = j.get('new') or {}
            if not new.get('mail'):
                return self._send(400, {'ok': False, 'error': '任务里没有新邮箱'})
            try:
                r = RC.send_code(new['mail'], lambda m: _log(sid, m))
                cd = (r.get('data') or {}).get('coolDownSeconds')
                _set(sid, msg='%s 로 인증번호를 재전송했습니다. 확인 후 입력해 주세요 / 已重新发码到 %s，请查看后填入' % (new['mail'], new['mail']))
                return self._send(200, {'ok': True, 'cooldown': cd})
            except Exception as e:
                return self._send(400, {'ok': False, 'error': RC.err_text(str(e))})

        if u.path == '/api/rebind/code':
            sid = (b.get('sid') or '')
            code = str(b.get('code') or '').strip()
            j = _job(sid)
            if not j:
                return self._send(404, {'ok': False, 'error': '没有这个任务'})
            if not (code.isdigit() and len(code) == 6):
                return self._send(400, {'ok': False, 'error': '验证码要 6 位数字 / 6자리 숫자를 입력하세요'})
            at = j.get('at') or ''
            new = j.get('new') or {}
            _set(sid, status='running', error='', msg='')
            threading.Thread(target=lambda: _finish(sid, at, new, code), daemon=True).start()
            return self._send(200, {'ok': True})

        self._send(404, {'error': 'not found'})


class _Server(ThreadingHTTPServer):
    """Windows 下 HTTPServer 默认 allow_reuse_address=True，会导致**两个进程
    同时监听同一个端口**（实测 double-bind 成功），两边各有一份 JOBS → 页面
    一会儿连到旧进程（没任务）一会儿连到新进程，看起来就像"任务丢了"。
    关掉它：端口被占就 bind 失败，不会偷偷双开。
    """
    allow_reuse_address = False
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8899)
    a = ap.parse_args()
    try:
        srv = _Server((a.host, a.port), Handler)
    except OSError as e:
        print('[x] 端口 %d 已被占用（%s）。' % (a.port, e))
        print('    已经有换绑页在跑了：直接用浏览器打开 http://%s:%d/ 即可；' %
              ('127.0.0.1' if a.host == '127.0.0.1' else a.host, a.port))
        print('    要启动新的，先关掉旧的窗口，或用 --port 换一个端口。')
        sys.exit(2)
    host = '127.0.0.1' if a.host == '127.0.0.1' else a.host
    print('rebind site: http://%s:%d/  (%s)' % (host, a.port, UI_VER))
    srv.serve_forever()


if __name__ == '__main__':
    main()
