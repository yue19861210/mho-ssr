# -*- coding: utf-8 -*-
"""
白银之城 一站注册 —— 自建邮箱 / tempmail.plus / mail.tm 三选一

用法：
    python silver_autoreg.py --count 20                    # 默认 tempmail.plus，最省事
    python silver_autoreg.py --count 20 --workers 4
    python silver_autoreg.py --count 20 --out-only         # 只写 out/registered.txt
    python silver_autoreg.py --count 20 --import-accounts  # 同时写进 accounts/ 账号库
    python silver_autoreg.py --count 20 --verify           # 注册完做一次 safeLogin 验货
    python silver_autoreg.py --count 20 --mailbox tempmail
    python silver_autoreg.py --count 20 --mailbox mailtm
    python silver_autoreg.py --count 20 --mailbox selfhost --selfhost-url http://127.0.0.1:8025

脚本需要独立于 core/sp_reg 的 LysClient（带 app 通道 + APP_PUB_B64）。
产出：
    out/registered.txt    每行  邮箱----Abc123456
    out/results.jsonl     每个号的完整过程（mailCode / register / sdkUid / passportId）
    out/register.log
"""
import argparse
import json
import os
import random
import re
import socket
import string
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'core'))
sys.path.insert(0, HERE)

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from sp_reg.core import LysClient, APP_PUB_B64

# DNS 兜底（本地宽带 DNS 抽风时用公共 DNS 自己解析）。导入即生效。
try:
    import netfix  # noqa: F401
except Exception:
    pass

# 共享 SSLContext：requests 每次新建连接都会重载 240KB CA（~1.6s CPU，持 GIL）。
# 注册机一个号要发 4~5 次 HTTPS → 每号白烧 8 秒 CPU，还和离线协议 100 线程抢 GIL。
try:
    import ssl_cache  # noqa: F401  导入即安装（同目录 ssl_cache.py）
except Exception:
    pass

# 走 socks5 时 TLS 证书被代理替换（自签），需要关校验；这里把相关告警关掉
import warnings
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

# 共享 HTTP 会话：连接复用 + 共享 SSLContext（CA 只加载一次）。
# 实测：裸 requests 3 次 6.02s CPU → 共享 Session 0.06s CPU。
try:
    from requests.adapters import HTTPAdapter as _HTTPAdapter

    _S = requests.Session()
    # 断网根因：requests 会读 Windows 系统代理(127.0.0.1:7890=mihomo 单节点)，
    # 测试流量全钻进用户的代理隧道把它打满 -> 用户断网。这里强制直连（要代理就显式传）。
    _S.trust_env = False
    _S.proxies = {"http": None, "https": None}
    _AD = _HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=0)
    _S.mount('https://', _AD)
    _S.mount('http://', _AD)
    _S.headers.update({'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36'})
except Exception:
    _S = requests

PASSWORD = 'Abc123456'
DEFAULT_UDID = 'fb2a82e754471deb'
BASE = 'https://login.elementagames.com/v3'
DC_APP_ID = 'silver_androiden_prod'
APP_ID = 'silver'

OUT = os.path.join(HERE, 'out')
_lock = threading.Lock()

# ---------------------------------------------------------------- 日志

def log(msg):
    line = '[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg)
    with _lock:
        print(line, flush=True)
        try:
            os.makedirs(OUT, exist_ok=True)
            with open(os.path.join(OUT, 'register.log'), 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except Exception:
            pass


# ---------------------------------------------------------------- 出口配额 / 直连兜底
# mail.tm 建邮箱是「每个出口 IP 2 个 / 60 秒」（实测响应头 ratelimit-policy: 2; w=60）。
# 所以每个出口要单独排队：同一出口两次建邮箱至少隔 31 秒，60 秒窗口内最多 2 个。
# 指定出口没额度时**不阻塞** —— 换别的有额度的出口去建。
_TM_QUOTA_LOCK = threading.Lock()
_TM_TIMES = {}            # exit key -> [ts, ...]（60 秒窗口内的建邮箱时间）
_TM_GAP = 31.0
_TM_WINDOW = 60.0
_TM_MAX_IN_WINDOW = 2
_DIRECT_COOLDOWN = [0.0]  # 直连被 429 之后的冷却截止时间


def _exit_key(proxy):
    return proxy or '__direct__'


def _tm_slot_left(key):
    """该出口还要等多久才能再建邮箱（秒）；0 = 现在就能建。"""
    now = time.time()
    with _TM_QUOTA_LOCK:
        ts = [t for t in _TM_TIMES.get(key, []) if now - t < _TM_WINDOW]
        _TM_TIMES[key] = ts
        if not ts:
            return 0.0
        wait = 0.0
        if len(ts) >= _TM_MAX_IN_WINDOW:
            wait = max(wait, _TM_WINDOW - (now - ts[0]))
        wait = max(wait, _TM_GAP - (now - ts[-1]))
        return max(0.0, wait)


def _tm_try_reserve(key):
    """原子地「有额度就占名额」。返回 (token, 0) 或 (None, 还要等几秒)。"""
    now = time.time()
    with _TM_QUOTA_LOCK:
        ts = [t for t in _TM_TIMES.get(key, []) if now - t < _TM_WINDOW]
        _TM_TIMES[key] = ts
        wait = 0.0
        if len(ts) >= _TM_MAX_IN_WINDOW:
            wait = max(wait, _TM_WINDOW - (now - ts[0]))
        if ts:
            wait = max(wait, _TM_GAP - (now - ts[-1]))
        if wait > 0:
            return None, wait
        ts.append(now)
        return now, 0.0


def _tm_release(key, t):
    with _TM_QUOTA_LOCK:
        lst = _TM_TIMES.get(key) or []
        try:
            lst.remove(t)
        except ValueError:
            pass


def _req_json(method, url, proxy=None, timeout=20, **kw):
    """发请求拿 JSON。proxy 给了就走这个出口并关 TLS 校验（免费 socks 会换证书）。"""
    p = {}
    if proxy:
        p['proxies'] = {'http': proxy, 'https': proxy}
        p['verify'] = False
    r = _S.request(method, url, timeout=timeout, **p, **kw)
    return r.json()


def _direct_then_proxy(fn, tries=3):
    """先直连，失败就换代理出口重试。fn(proxy) 返回结果；全失败抛最后一个异常。"""
    order = [None]
    try:
        for p in _candidate_proxies(n=tries):
            if p and p not in order:
                order.append(p)
    except Exception:
        pass
    last = None
    for px in order[:1 + tries]:
        try:
            return fn(px)
        except Exception as e:
            last = e
            if px:
                try:
                    mark_proxy_bad(px)
                except Exception:
                    pass
    if last is not None:
        raise last
    raise RuntimeError('direct_then_proxy: 无可用出口')


# ---------------------------------------------------------------- 邮箱后端
class TempMailPlus:
    """mailto.plus：任意前缀直接收信，不用建邮箱。"""

    name = 'tempmail'

    def __init__(self):
        self.domains = ['mailto.plus']

    def make(self):
        local = ''.join(random.choice(string.ascii_lowercase) for _ in range(9)) + str(random.randint(100, 999))
        return '%s@mailto.plus' % local

    @staticmethod
    def _pick_code(text, html):
        """从邮件正文里抠 6 位验证码。

        坑：邮件的 HTML 里有 <style> 颜色值 #071425（6 位数字！），
        直接对 html 做正则会把颜色当成验证码（实测踩到：rec['code']=071425
        明明发的是 420571，结果 register 报 CODE_INVALID(32)）。
        所以先去 <style>/<script>，再优先取「上下文提到 code/验证」的那个 6 位。
        """
        txt = (text or '').strip()
        if not txt and html:
            h = re.sub(r'<(style|script)[\s\S]*?</\1>', ' ', html, flags=re.I)
            h = re.sub(r'<[^>]+>', ' ', h)
            txt = h
        txt = re.sub(r'\s+', ' ', txt or '')
        for mm in re.finditer(r'(?<!\d)(\d{6})(?!\d)', txt):
            ctx = txt[max(0, mm.start() - 60):mm.end() + 60].lower()
            if any(k in ctx for k in ('code', 'verification', 'verify', '验证', '인증')):
                return mm.group(1)
        mm = re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
        return mm.group(1) if mm else None

    def wait_code(self, addr, tries=20, delay=2.5):
        for _ in range(tries):
            time.sleep(delay)
            try:
                obj = _direct_then_proxy(lambda px: _req_json(
                    'GET', 'https://tempmail.plus/api/mails', proxy=px,
                    params={'email': addr, 'limit': 20}), tries=2)
            except Exception:
                continue
            for m in (obj.get('mail_list') or []):
                try:
                    d = _direct_then_proxy(lambda px: _req_json(
                        'GET', 'https://tempmail.plus/api/mails/%s' % m.get('mail_id'), proxy=px,
                        params={'email': addr, 'limit': 1}), tries=1)
                except Exception:
                    continue
                c = self._pick_code(d.get('text') or '', d.get('html') or '')
                if c:
                    return c
        return None


class MailTm:
    """api.mail.tm：建邮箱 + 拿 JWT，邮箱有密码。"""

    name = 'mailtm'
    API = 'https://api.mail.tm'

    def __init__(self):
        self.domains = []
        try:
            ds = _S.get(self.API + '/domains', timeout=20).json()
            self.domains = [d['domain'] for d in ds.get('hydra:member', []) if d.get('isActive')]
        except Exception:
            pass
        if not self.domains:
            self.domains = ['euploading.com']
        self._tls = threading.local()      # 每线程记住自己那次 make 用的出口

    def used_exit(self):
        """本线程上一次 make() 实际用的出口（None = 直连）。"""
        return getattr(self._tls, 'exit', None)

    def _cand_exits(self, first=None):
        """候选出口：first → 池子没冷却的 → 直连（兜底开着且不在冷却才加）。"""
        out = []
        if first:
            out.append(first)
        try:
            for p in _candidate_proxies(n=24):
                if p not in out:
                    out.append(p)
        except Exception:
            pass
        direct_ok = _ALLOW_DIRECT_FALLBACK and time.time() >= _DIRECT_COOLDOWN[0]
        if direct_ok:
            if None not in out:
                out.append(None)
        else:
            out = [p for p in out if p]
        if not out:
            out = [None]
        return out

    def make(self, proxy=None):
        """建邮箱。成功返回 (地址, 密码)；失败抛 RuntimeError。

        mail.tm 限流：每个出口 IP 2 个 / 60 秒，同出口两次至少隔 31 秒。
        哪个出口现在有额度就用哪个（线程安全）；都没额度就等最快到期的那个（最多 180 秒）。
        429 → 把这个出口冷却 60 秒，换下一个出口，不再原地退避重试。
        """
        deadline = time.time() + 180.0
        last_err = None
        tries = 0
        self._tls.exit = None          # 清掉上一轮残留，失败时不留脏值
        while time.time() < deadline and tries < 60:
            tries += 1
            exits = self._cand_exits(proxy)
            # 先挑「现在就有额度」的出口（原子占名额，抢不到就换下一个）
            px = None
            key = None
            token = None
            best_wait = None
            for cand in exits:
                k = _exit_key(cand)
                tok, wait = _tm_try_reserve(k)
                if tok is not None:
                    px, key, token = cand, k, tok
                    break
                if best_wait is None or wait < best_wait:
                    best_wait = wait
            if token is None:
                # 所有出口都没额度：等最快到期的那个放号
                sleep_s = min(best_wait or 1.0, max(0.0, deadline - time.time()))
                if sleep_s <= 0:
                    break
                time.sleep(min(sleep_s, 5.0))
                continue
            dom = random.choice(self.domains)
            local = ''.join(random.choice(string.ascii_lowercase) for _ in range(8)) + str(random.randint(100, 999))
            addr = '%s@%s' % (local, dom)
            pw = ''.join(random.choice(string.ascii_letters + string.digits) for _ in range(12))
            kw = {'json': {'address': addr, 'password': pw}, 'timeout': 25}
            if px:
                kw['proxies'] = {'http': px, 'https': px}
                kw['verify'] = False
            try:
                r = _S.post(self.API + '/accounts', **kw)
            except Exception as e:
                _tm_release(key, token)
                last_err = '%s: %s' % (type(e).__name__, str(e)[:80])
                if px:
                    mark_proxy_bad(px, cooldown=30)
                continue
            if r.status_code in (200, 201):
                self._tls.exit = px
                return addr, pw
            _tm_release(key, token)
            if r.status_code == 429:
                if px:
                    mark_proxy_bad(px, cooldown=60)
                else:
                    _DIRECT_COOLDOWN[0] = time.time() + 60
                last_err = '429 限流（出口 %s）' % (px or 'direct')
                continue
            last_err = 'HTTP %d' % r.status_code
            time.sleep(0.3)
        raise RuntimeError('mail.tm 建邮箱失败（等出口配额超时）：%s' % (last_err or ''))

    def token(self, addr, pw):
        def _go(px):
            d = _req_json('POST', self.API + '/token', proxy=px,
                          json={'address': addr, 'password': pw}, timeout=20)
            return d.get('token') or ''
        try:
            return _direct_then_proxy(_go, tries=2)
        except Exception:
            return ''

    def wait_code(self, addr, pw=None, tries=25, delay=2.0):
        jwt = self.token(addr, pw or '')
        if not jwt:
            return None
        H = {'Authorization': 'Bearer ' + jwt}
        for _ in range(tries):
            time.sleep(delay)
            try:
                obj = _direct_then_proxy(lambda px: _req_json(
                    'GET', self.API + '/messages?page=1', proxy=px, headers=H, timeout=20), tries=2)
            except Exception:
                continue
            for m in (obj.get('hydra:member') or []):
                try:
                    d = _direct_then_proxy(lambda px: _req_json(
                        'GET', self.API + '/messages/' + m['id'], proxy=px, headers=H, timeout=20), tries=1)
                except Exception:
                    continue
                html = ' '.join(d.get('html') or []) if isinstance(d.get('html'), list) else (d.get('html') or '')
                text = re.sub(r'<[^>]+>', ' ', html)
                text = re.sub(r'\s+', ' ', text)
                mm = re.search(r'(?<!\d)(\d{6})(?!\d)', text)
                if mm:
                    return mm.group(1)
        return None


class SelfHostMail:
    """自建邮箱系统 v2（selfhost_mail.py）：批量建邮箱 + 网页收件箱 + 取码接口。

    make()      → POST <admin_url>/api/admin/batches 建一个新邮箱，返回 (邮箱, 邮箱密码)
    wait_code() → GET  <admin_url>/api/code?token=<admin_token>&email=<addr>
    """

    name = 'selfhost'

    def __init__(self, url, domain, admin_token='', count_hint=0):
        self.url = url.rstrip('/')
        self.domains = [domain] if domain else []
        self.admin_token = admin_token or ''
        self._batch = []          # [(addr, mail_pw)]
        self._lock = threading.Lock()
        self._count_hint = count_hint

    def _create_batch(self, n=50):
        def _go(px):
            return _req_json('POST', self.url + '/api/admin/batches', proxy=px,
                             json={'domain': self.domains[0], 'count': n, 'style': 'random'},
                             headers={'X-Admin-Token': self.admin_token}, timeout=60)
        j = _direct_then_proxy(_go, tries=2)
        accs = [(a['address'], a['password']) for a in (j.get('accounts') or [])]
        if not accs:
            raise RuntimeError('selfhost 批量建邮箱失败: %s' % str(j)[:200])
        return accs

    def make(self):
        with self._lock:
            if not self._batch:
                self._batch = self._create_batch(max(20, self._count_hint))
            return self._batch.pop(0)

    def wait_code(self, addr, mail_pw=None, tries=25, delay=2.0):
        for _ in range(tries):
            time.sleep(delay)
            try:
                r = _direct_then_proxy(lambda px: _req_json(
                    'GET', self.url + '/api/code', proxy=px,
                    params={'token': self.admin_token, 'email': addr}, timeout=20), tries=2)
            except Exception:
                continue
            vc = (r.get('verify_code') or '').strip()
            if re.fullmatch(r'\d{6}', vc):
                return vc
            for m in (r.get('mails') or []):
                txt = (m.get('text') or '') + ' ' + (m.get('html') or '')
                mm = re.search(r'(?<!\d)(\d{6})(?!\d)', txt)
                if mm:
                    return mm.group(1)
        return None


# ---------------------------------------------------------------- 注册单号

def new_udid():
    return ''.join(random.choice('0123456789abcdef') for _ in range(16))


# ---- 账号密码：统一 Abc123456 或 随机大小写字母+数字 8~16 位 ----
_PW_LOCK = threading.Lock()
_PW_MODE = 'fixed'      # fixed=统一 Abc123456 ; random=随机
_PW_VALUE = PASSWORD    # fixed 模式下统一用这个
_PW_LEN = 10            # random 模式密码长度


def set_password_mode(mode='fixed', value=None):
    """mode: fixed(统一) / random(随机)。
    value 传 int 当长度（random 模式用），传 str 当统一密码。"""
    global _PW_MODE, _PW_VALUE, _PW_LEN
    with _PW_LOCK:
        _PW_MODE = 'random' if str(mode).lower() == 'random' else 'fixed'
        if isinstance(value, bool):
            pass
        elif isinstance(value, int):
            _PW_LEN = max(8, min(16, int(value)))
        elif isinstance(value, str) and value:
            _PW_VALUE = value


def make_password(length=None):
    """当前模式下应使用的密码。random 模式保证同时含大写、小写、数字。"""
    with _PW_LOCK:
        mode, fixed, plen = _PW_MODE, _PW_VALUE, _PW_LEN
    if mode != 'random':
        return fixed
    n = max(8, min(16, int(length or plen)))
    chars = [random.choice(string.ascii_uppercase), random.choice(string.ascii_lowercase),
             random.choice(string.digits)]
    pool = string.ascii_letters + string.digits
    chars += [random.choice(pool) for _ in range(n - 3)]
    random.shuffle(chars)
    return ''.join(chars)


def password_for(rec):
    """取该号实际密码：优先登记里的（random 模式无固定）。"""
    return rec.get('password') or make_password()


# ---- 代理池：每号一个出口，失败进冷却（不是永久拉黑）----
_PROXY_LOCK = threading.Lock()
_PROXY_LIST = []
_PROXY_BAD = {}          # proxy -> 冷却到期时间戳（time.time() + 冷却秒数）
_PROXY_COOLDOWN = 60.0   # 秒；到期后自动重新可用，避免池子被慢慢耗光后静默退回直连
_ALLOW_DIRECT_FALLBACK = False   # 出口全挂时是否允许直连兜底（GUI 复选框可开）   # 秒；到期后自动重新可用，避免池子被慢慢耗光后静默退回直连


def _tcp_ok(proxy, timeout=1.2, tries=2):
    """秒连测试：端口能连上就算活（不验证 SOCKS 协议）

    tries=2：第一次超时不代表死（DNS/路由抖一下就超时），再给一次机会。
    认 socks5h://、socks5://、ip:port、ip|port 四种写法。
    """
    host = port = None
    try:
        v = proxy if isinstance(proxy, str) else str(proxy)
        rest = v.split('://', 1)[1] if '://' in v else v
        if '@' in rest:
            rest = rest.rsplit('@', 1)[1]
        if '|' in rest:
            a = rest.split('|')
            host, port = a[0], a[1]
        elif ':' in rest:
            host, port = rest.rsplit(':', 1)
        else:
            return False
        port = int(port)
    except Exception:
        return False
    for _ in range(max(1, tries)):
        try:
            s = socket.create_connection((host, port), timeout=timeout)
            s.close()
            return True
        except Exception:
            continue
    return False


def quick_tcp_filter(proxies, timeout=1.2, workers=200):
    """并发秒连，把端口都不通的先剔掉（271 条约 2 秒）"""
    if not proxies:
        return []
    from concurrent.futures import ThreadPoolExecutor, as_completed
    alive = []
    with ThreadPoolExecutor(max_workers=min(workers, len(proxies))) as ex:
        futs = {ex.submit(_tcp_ok, p, timeout): p for p in proxies}
        for f in as_completed(futs):
            if f.result():
                alive.append(futs[f])
    return alive


def load_proxies(path=None, quick_filter=False):
    """读代理文件（每行一条，可写 socks5://ip:port 或 ip:port）。
    不传路径时取同目录 proxies.txt。
    quick_filter=True 时才做 TCP 秒连预筛；默认 False —— 端口暂时不通的也保留，
    让注册流程自己去试，失败会自然进 60 秒冷却、轮到别的出口。"""
    global _PROXY_LIST
    if not path:
        path = os.path.join(HERE, 'proxies.txt')
    if not os.path.isfile(path):
        return []
    out = []
    with open(path, encoding='utf-8-sig') as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith('#'):
                continue
            # 兼容 IP|端口|账号|密码（列表里常见）和裸 IP:端口 —— 统一成 socks5 URL，
            # 否则 _tcp_ok 和 requests 都不认这种写法（之前 pip/pipe 行全被秒连过滤掉）。
            if '|' in ln:
                parts = [x.strip() for x in ln.split('|')]
                if len(parts) >= 2:
                    _ip, _port = parts[0], parts[1]
                    _u = parts[2] if len(parts) > 2 else ''
                    _p = parts[3] if len(parts) > 3 else ''
                    out.append('socks5h://%s:%s@%s:%s' % (_u, _p, _ip, _port) if (_u or _p)
                               else 'socks5h://%s:%s' % (_ip, _port))
                continue
            if '://' not in ln:
                ln = 'socks5h://' + ln
            elif ln.startswith('socks5://'):
                ln = 'socks5h://' + ln[len('socks5://'):]
            out.append(ln)
    if quick_filter:
        out = quick_tcp_filter(out)
    with _PROXY_LOCK:
        _PROXY_LIST = out
        _PROXY_BAD.clear()
    return out


def proxy_count():
    with _PROXY_LOCK:
        return len(_PROXY_LIST)


def _alive_locked():
    """（持锁时调用）当前未冷却的出口列表"""
    now = time.time()
    return [p for p in _PROXY_LIST if _PROXY_BAD.get(p, 0) <= now]


def pick_proxy(exclude=None):
    """取一个出口。返回 None = 直连；池子空也返回 None。
    池子里有出口但都在冷却时，取冷却最早结束的那个（宁可复用出口，也不静默直连）。"""
    with _PROXY_LOCK:
        good = _alive_locked()
        if not good and _PROXY_LIST:
            # 池里都在冷却：取冷却最早结束的（宁可复用，也不停）
            pool = [p for p in _PROXY_LIST if (not exclude or p not in exclude)]
            if pool:
                return min(pool, key=lambda p: _PROXY_BAD.get(p, 0))
    if exclude:
        good = [p for p in good if p not in exclude]
    if not good:
        return None
    return random.choice(good)


def mark_proxy_bad(p, cooldown=None):
    """标记出口失败，进冷却。冷却到期后自动恢复可用（不会永久耗光池子）。"""
    if p:
        cd = _PROXY_COOLDOWN if cooldown is None else cooldown
        with _PROXY_LOCK:
            _PROXY_BAD[p] = time.time() + cd


# ---- 每出口建角配额记账 ------------------------------------------------
# 网关给每个出口 IP 的建角额度是 3~5 个号（实测）。这里记「这出口建过几个角」，
# 到 _PER_EXIT_QUOTA 就把它踢出池子（永久，不是 60 秒冷却）——否则池子里
# 12 条出口各跑 5 个之后全成 106，白烧一遍。
_PER_EXIT_QUOTA = 3
_PROXY_USED = {}          # proxy -> 已建角数
_QUOTA_FILE = os.path.join(OUT, 'proxy_quota.json')   # 跨进程记账：重启不再重复烧同一出口


def _load_quota():
    """启动时读回记账（进程重启后同一出口已经建过几个角还记得）。"""
    try:
        if os.path.isfile(_QUOTA_FILE):
            with open(_QUOTA_FILE, encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                _PROXY_USED.update({str(k): int(v) for k, v in d.items()})
    except Exception:
        pass


def _save_quota():
    try:
        os.makedirs(OUT, exist_ok=True)
        tmp = _QUOTA_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(_PROXY_USED, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _QUOTA_FILE)
    except Exception:
        pass


_load_quota()


def bump_proxy_used(p, n=1):
    """这个出口刚建了 n 个角，记上（同时落盘，重启也记得）。"""
    if not p:
        return
    with _PROXY_LOCK:
        _PROXY_USED[p] = _PROXY_USED.get(p, 0) + n
        # 不计配额停机：出口建角到上限就返回 106，下一轮仍然会试它（配额按时间恢复），
        # 用户要的是「一直跑、不中途停」，宁可反复试错。
        _save_quota()


def proxy_quota_left(p):
    with _PROXY_LOCK:
        return max(0, _PER_EXIT_QUOTA - _PROXY_USED.get(p, 0))


def proxy_used_report():
    with _PROXY_LOCK:
        return dict(_PROXY_USED)


def proxy_pool_alive():
    """还剩多少可用出口（未在冷却）"""
    with _PROXY_LOCK:
        return len(_alive_locked())


def _candidate_proxies(first=None, n=6):
    """按顺序给出候选出口：先用指定的（没在冷却才用），再随机补池子里没冷却的。
    池子非空但全在冷却时，按冷却剩余时间取前 n 个（绝不静默退回直连）。
    池子真的空才返回 [None]。"""
    with _PROXY_LOCK:
        good = _alive_locked()
        pool = list(_PROXY_LIST)
        bad = dict(_PROXY_BAD)
    random.shuffle(good)
    out = []
    if first and bad.get(first, 0) <= time.time():
        out.append(first)
    for p in good:
        if p not in out:
            out.append(p)
        if len(out) >= n:
            break
    if not out and pool:
        # 全在冷却：按冷却最早结束排序取前 n 个
        ordered = sorted(pool, key=lambda p: bad.get(p, 0))
        out = ordered[:n]
        if first and first in out:
            out.remove(first)
            out.insert(0, first)
    if not out:
        out = [None]
    return out


def _accepts_proxy(fn):
    """fn 是否接受 proxy 参数（老的自定义邮箱后端可能没有）。"""
    try:
        import inspect
        return 'proxy' in inspect.signature(fn).parameters
    except Exception:
        return False


def register_one(mailbox, dry_run=False, proxy=None):
    rec = {'ts': datetime.now().isoformat(timespec='seconds')}
    addr = None
    mail_pw = ''
    # ---- 先选出口，再建邮箱：建邮箱用的那个出口，后面发码/注册也用它（1 IP 1 号）
    px = proxy if proxy is not None else pick_proxy()
    if mailbox.name == 'mailtm':
        if _accepts_proxy(mailbox.make):
            addr, mail_pw = mailbox.make(px)
        else:
            addr, mail_pw = mailbox.make()
        try:
            got = mailbox.used_exit()
        except Exception:
            got = None
        px = got if hasattr(mailbox, 'used_exit') else px
    elif mailbox.name == 'selfhost':
        addr, mail_pw = mailbox.make()
    else:
        addr = mailbox.make()
    rec['mail'] = addr
    rec['mail_pw'] = mail_pw
    rec['mailbox'] = mailbox.name
    rec['proxy'] = px or ''
    game_pw = make_password()
    rec['password'] = game_pw

    # ---- 出口不可用就换下一个（最多试 12 个出口；都不行就直连兜底）
    cands = _candidate_proxies(first=px, n=3) if px else [None]   # 12→3：一个号最多试 3 条出口，别把界面拖死
    if not px:
        cands = [None] + _candidate_proxies(n=3)   # 直连失败也换出口兜底
    elif None not in cands and _ALLOW_DIRECT_FALLBACK:
        cands = cands + [None]                      # 出口全挂了 -> 最后直连兜底
    last_err = None
    cli = None
    r1 = None
    used_px = None
    for attempt, cpx in enumerate(cands):
        try:
            cli = LysClient(udid=new_udid(), base=BASE, dc_app_id=DC_APP_ID, app_id=APP_ID,
                            service='app', server_pub=APP_PUB_B64, retries=1,
                            proxy=cpx or None)
            # 一大批免费 socks5 会自己拆 TLS（证书换成自签），默认校验证书必然失败。
            # 走代理时关掉 TLS 校验，否则「导入 ip 全部注册不上」。
            if cpx:
                cli.session.verify = False
            r1 = cli.send_mail_code_app(addr)
            used_px = cpx
            break
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:100])
            if cpx:
                mark_proxy_bad(cpx)
            rec['proxy_tried'] = rec.get('proxy_tried', 0) + 1
            if attempt + 1 < len(cands):
                time.sleep(0.3)
                continue
            rec['status'] = 'proxy_fail' if cpx else 'net_fail'
            rec['detail'] = last_err
            return rec, None
    rec['proxy'] = used_px or ''
    rec['udid'] = cli.udid if cli else new_udid()
    rec['mailcode'] = {'code': r1.get('code'), 'message': r1.get('message')}
    if r1.get('code') != 0:
        rec['status'] = 'sendcode_fail'
        return rec, None

    code = mailbox.wait_code(addr, mail_pw) if mailbox.name in ('mailtm', 'selfhost') else mailbox.wait_code(addr)
    rec['code'] = code
    if not code:
        rec['status'] = 'no_code'
        return rec, None
    if dry_run:
        rec['status'] = 'dry_run'
        return rec, None

    r2 = None
    for attempt in range(2):
        try:
            r2 = cli.register_app(addr, game_pw, code)
            break
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:100])
            mark_proxy_bad(used_px)
            if attempt == 0:
                # 换一个出口重试注册（排除刚出问题的那个）
                try:
                    nxt = pick_proxy(exclude={used_px} if used_px else None)
                except Exception:
                    nxt = pick_proxy()
                if nxt:
                    cli = LysClient(udid=cli.udid, base=BASE, dc_app_id=DC_APP_ID, app_id=APP_ID,
                                    service='app', server_pub=APP_PUB_B64, retries=1, proxy=nxt)
                    cli.session.verify = False
                    used_px = nxt
                    rec['proxy'] = nxt
                    continue
            rec['status'] = 'proxy_fail' if used_px else 'net_fail'
            rec['detail'] = last_err
            return rec, None
    rec['register'] = {'code': r2.get('code'), 'message': r2.get('message')}
    if r2.get('code') == 0 and isinstance(r2.get('data'), dict):
        d = r2['data']
        rec['status'] = 'ok'
        rec['sdkUid'] = d.get('sdkUid')
        rec['channelUid'] = d.get('channelUid')
        rec['passportId'] = d.get('passportId')
    else:
        rec['status'] = 'register_fail'
        rec['detail'] = json.dumps(r2, ensure_ascii=False)[:300]
        return rec, mail_pw

    # ---- 注册成功后再建角色 -------------------------------------------------
    # 2026-12-29：只注册 = passport 有号、游戏世界没角色（"空壳"）。
    # 空壳第一次网关登录要建角，而建角按出口 IP 限额度（每出口 3~5 个），
    # 额度用完后面全 106。所以注册成功立刻在这里建好角色 —— 这样产出的
    # 号和"跑过号"的老号一样有 roleId，跳过后面的建角配额。
    if not dry_run:
        made = make_role(rec)
        rec['role'] = made.get('role')
        rec['role_level'] = made.get('level')
        rec['role_err'] = made.get('err')
        if made.get('err'):
            rec['status'] = 'gate_106' if '106' in made['err'] else 'role_fail'
            rec['detail'] = made['err'][:200]
        elif made.get('role'):
            # 建角成功：配额算在真正建了角的那个出口上（可能换过出口）
            if made.get('proxy'):
                rec['register_proxy'] = rec.get('proxy') or ''
                rec['proxy'] = made['proxy']
            bump_proxy_used(rec.get('proxy') or '')
    return rec, mail_pw


def make_role(rec, wait=90):
    """用离线客户端的 run_flow 建角色（自动建角 10022/10020 + 进世界）。

    run_flow 第一次网关登录发现没角色会自动调 _create_character，
    所以不要直接调 _create_character（单独发 10022 网关不受理，实测
    "服务器拒绝了所有候选名字"）。

    先用一次单次尝试的 sp_flow.login 做快速 106 预检（约 7 秒），
    106 直接换出口，不让 run_flow 内部重试烧 160 秒。
    一个出口不行（106 / 拒连 / 断连）就换下一个出口再试，最多换 4 个。
    返回 {'role':..., 'level':..., 'err':..., 'proxy': 成功的出口}
    """
    out = {'role': None, 'level': None, 'err': None, 'proxy': None}
    try:
        import sp_flow
    except Exception as e:
        out['err'] = 'import sp_flow: %s' % str(e)[:80]
        return out
    # 代理做 TLS 中间人时（免费 socks5 里很常见，回 success 那种假代理），
    # safeLogin 走 requests 默认 verify=True → CERTIFICATE_VERIFY_FAILED，
    # 被 sn_login 包成「safeLogin 连续 3 次被服务端断开」。
    # 注册那一步（LysClient）已经 verify=False 了，safeLogin 也得关，否则
    # 现象是「注册成功、建角永远失败、整台机器一个都出不来」。
    try:
        import sn_login as _sn
        if not getattr(_sn, '_sp_verify_patched', False):
            _orig_client = _sn._client
            def _client_loose(udid=None, proxy=None):
                c = _orig_client(udid=udid, proxy=proxy)
                if proxy:
                    try:
                        c.session.verify = False
                    except Exception:
                        pass
                return c
            _sn._client = _client_loose
            _sn._sp_verify_patched = True
    except Exception:
        pass
    t0 = time.time()
    first = (rec.get('proxy') or None)
    try:
        cands = _candidate_proxies(first=first, n=5)
    except Exception:
        cands = [first]
    cands = [c for c in cands if c is not None][:2]
    if not cands:
        cands = [first] if first else [None]
    # 同一出口两种 scheme 各给一次机会：socks5h 失败自动退 socks5（反之亦然）。
    # 有的机房/库只认其中一个（12-29：socks5 被本地 DNS 解析骗到假 IP，
    # 换 socks5h 才通；反过来也有节点只支持 socks5）。
    # 注意：c 可能是 None（直连）——老代码在这里 startswith 会 AttributeError，
    # 导致注册成功后一进 make_role 就抛异常（点了开始没反应 / 全部 exception）。
    _with_scheme = []
    for c in cands:
        _with_scheme.append(c)
        if not isinstance(c, str):
            continue
        if c.startswith('socks5h://'):
            _with_scheme.append('socks5://' + c[len('socks5h://'):])
        elif c.startswith('socks5://'):
            _with_scheme.append('socks5h://' + c[len('socks5://'):])
    cands = _with_scheme[:3]
    last_err = None
    for i, px in enumerate(cands):
        # 建角必须走和注册同一个出口（第一个候选就是注册出口）；换出口只是兜底。
        try:
            sp_flow.login(rec['mail'], password_for(rec), timeout_tries=1,
                          login_proxy=px, game_proxy=px)
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:140])
            if '106' in last_err and px:
                mark_proxy_bad(px)
            if i + 1 < len(cands):
                time.sleep(0.3)
                continue
            break
        try:
            r = sp_flow.run_flow(rec['mail'], password_for(rec),
                                 do_mail=False, do_signin=False,
                                 skip_mainline=True, do_gacha=False,
                                 server='亚服', on_progress=lambda k, m: None,
                                 login_proxy=px, game_proxy=px)
            out['role'] = (r or {}).get('role')
            out['level'] = (r or {}).get('level')
            if out['role']:
                out['proxy'] = px
                out['err'] = None
                out['secs'] = round(time.time() - t0, 1)
                return out
            last_err = 'no role in run_flow result'
        except Exception as e:
            last_err = '%s: %s' % (type(e).__name__, str(e)[:140])
        if i + 1 < len(cands):
            time.sleep(0.3)
    out['err'] = last_err
    out['secs'] = round(time.time() - t0, 1)
    return out


def verify(rec):
    """safeLogin 验货：注册成功后确认密码可用"""
    try:
        import sn_login
        ct, ht, sdk = sn_login.get_tokens(rec['mail'], password_for(rec), attempts=2, base_delay=2)
        rec['safeLogin'] = 'ok'
        rec['sdkUid_verify'] = sdk or rec.get('sdkUid')
    except Exception as e:
        rec['safeLogin'] = 'fail: %s' % str(e)[:80]


# ---------------------------------------------------------------- 落库

# 离线客户端账号库目录（边跑边注册：成功一个号就往这里喂一个）
SILVER_STORE = os.path.join(os.path.dirname(HERE), 'accounts')


def append_ok(mail, mail_pw=None, game_pw=None):
    gpw = game_pw or PASSWORD
    with _lock:
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, 'registered.txt'), 'a', encoding='utf-8') as f:
            f.write('%s----%s\n' % (mail, gpw))
        if mail_pw:
            with open(os.path.join(OUT, 'registered_mailtm.txt'), 'a', encoding='utf-8') as f:
                f.write('%s----%s----%s\n' % (mail, gpw, mail_pw))
        # 边跑边注册：成功号写进离线客户端的 _incoming.txt，离线 GUI 每秒捡走导入待用库
        try:
            os.makedirs(SILVER_STORE, exist_ok=True)
            with open(os.path.join(SILVER_STORE, '_incoming.txt'), 'a', encoding='utf-8') as f:
                f.write('%s----%s----%s\n' % (mail, gpw, mail_pw or ''))
        except Exception:
            pass


def append_role_ok(mail, mail_pw=None, game_pw=None, role=None, sdk_uid=None, level=None):
    """建角成功后的落盘：写 registered.txt / registered_mailtm.txt / _incoming.txt。

    和 append_ok 的区别：多写 sdkUid/roleId —— 离线客户端 _drain_incoming 捡到
    带 sdkUid 的行就会直接把它当「有角色的号」，不会再走建角配额。
    """
    gpw = game_pw or PASSWORD
    with _lock:
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, 'registered.txt'), 'a', encoding='utf-8') as f:
            f.write('%s----%s\n' % (mail, gpw))
        if role:
            with open(os.path.join(OUT, 'registered_roles.txt'), 'a', encoding='utf-8') as f:
                f.write('%s----%s----%s----%s\n' % (mail, gpw, sdk_uid or '', role))
        try:
            os.makedirs(SILVER_STORE, exist_ok=True)
            p = os.path.join(SILVER_STORE, '_incoming.txt')
            with open(p, 'a', encoding='utf-8') as f:
                if role:
                    # 5 段：mail----gamepw----mailpw----sdkUid----roleId
                    f.write('%s----%s----%s----%s----%s\n' % (
                        mail, gpw, mail_pw or '', sdk_uid or '', role))
                else:
                    f.write('%s----%s----%s\n' % (mail, gpw, mail_pw or ''))
        except Exception:
            pass


def import_to_store(mails):
    """把新号写进 accounts/ 账号库（待用账号.txt），GUI 直接能看到。"""
    try:
        from sp_store import SilverAccountStore
        store = SilverAccountStore(os.path.join(HERE, 'accounts'))
        st = store.load()
        recs = []
        for m in mails:
            p = m[1] if isinstance(m, (tuple, list)) else make_password()
            addr = m[0] if isinstance(m, (tuple, list)) else m
            recs.append({'mail': addr, 'password': p, 'mail_password': '',
                         'mail_client_id': '', 'mail_refresh_token': '',
                         'aux_mail': '', 'aux_mail_password': ''})
        added = store.import_records(recs)
        store.save_now()
        return added
    except Exception as e:
        return 'store-err: %s' % str(e)[:80]


def _store_dirs():
    """账号库目录：只写本目录 accounts/，不动 SilverOffline 的账号库（自己导入）。"""
    d = os.path.join(HERE, 'accounts')
    return [d] if os.path.isdir(d) else []


def import_one_to_store(mail, game_pw=None):
    """单号写入账号库（线程安全）。直接向「待用账号.txt」追加一行，不依赖 sp_store。"""
    added = False
    line = '%s\t%s' % (mail, game_pw or PASSWORD)
    for d in _store_dirs():
        path = os.path.join(d, '待用账号.txt')
        try:
            with _lock:
                cur = ''
                if os.path.isfile(path):
                    cur = open(path, encoding='utf-8').read()
                if mail.lower() in cur.lower():
                    continue
                with open(path, 'a', encoding='utf-8') as f:
                    if cur and not cur.endswith('\n'):
                        f.write('\n')
                    f.write(line + '\n')
            added = True
            break
        except Exception:
            continue
    return added


# ---------------------------------------------------------------- 主入口

def build_mailbox(name, selfhost_url=None, selfhost_domain=None,
                  selfhost_token='', count_hint=0):
    if name == 'mailtm':
        return MailTm()
    if name == 'selfhost':
        if not selfhost_url or not selfhost_domain:
            raise SystemExit('selfhost 需要 --selfhost-url 和 --selfhost-domain')
        return SelfHostMail(selfhost_url, selfhost_domain,
                            admin_token=selfhost_token, count_hint=count_hint)
    return TempMailPlus()


def main():
    ap = argparse.ArgumentParser(description='白银之城 一站式批量注册')
    ap.add_argument('--count', type=int, default=5, help='注册数量')
    ap.add_argument('--workers', type=int, default=2, help='并发数')
    ap.add_argument('--mailbox', choices=['tempmail', 'mailtm', 'selfhost'],
                    default='tempmail', help='邮箱后端')
    ap.add_argument('--selfhost-url', default='', help='自建邮箱服务地址，如 http://1.2.3.4:8025')
    ap.add_argument('--selfhost-domain', default='', help='自建邮箱域名')
    ap.add_argument('--selfhost-token', default='', help='自建邮箱管理密码（取码用）')
    ap.add_argument('--dry-run', action='store_true', help='只发码收码，不提交注册')
    ap.add_argument('--verify', action='store_true', help='注册成功后 safeLogin 验货')
    ap.add_argument('--import-accounts', action='store_true', help='写进 accounts/ 账号库')
    ap.add_argument('--out-only', action='store_true', help='只写 out/registered.txt')
    ap.add_argument('--delay', type=float, default=1.0, help='每号随机延迟上限(秒)')
    ap.add_argument('--proxy-file', default='', help='代理列表文件（每行 socks5://ip:port 或 ip:port）')
    ap.add_argument('--password-mode', choices=['fixed', 'random'], default='fixed',
                    help='fixed=统一 Abc123456 ; random=每号随机大小写字母+数字')
    ap.add_argument('--password-len', type=int, default=10, help='random 模式密码长度(8~16)')
    a = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    set_password_mode(a.password_mode, a.password_len)
    npx = load_proxies(a.proxy_file or None)
    if npx:
        log('已加载 %d 个代理出口' % len(npx))
    mb = build_mailbox(a.mailbox, a.selfhost_url, a.selfhost_domain,
                       selfhost_token=a.selfhost_token, count_hint=a.count)
    log('开始：%d 个，并发 %d，后端 %s，密码模式 %s%s'
        % (a.count, a.workers, a.mailbox,
           '统一 ' + PASSWORD if a.password_mode == 'fixed' else '随机 %d 位' % a.password_len,
           ' [dry-run]' if a.dry_run else ''))

    ok_mails = []
    ok = fail = 0
    t0 = time.time()

    def work(_):
        time.sleep(random.uniform(0, a.delay))
        try:
            return register_one(mb, a.dry_run)
        except Exception as e:
            return ({'status': 'exception', 'error': '%s: %s' % (type(e).__name__, e),
                     'ts': datetime.now().isoformat(timespec='seconds')}, None)

    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = [ex.submit(work, i) for i in range(a.count)]
        for i, fut in enumerate(as_completed(futs), 1):
            rec, mail_pw = fut.result()
            st = rec.get('status')
            if st == 'ok' and a.verify:
                verify(rec)
            with _lock:
                with open(os.path.join(OUT, 'results.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            if st in ('ok', 'dry_run'):
                ok += 1
                if st == 'ok':
                    if rec.get('role'):
                        append_role_ok(rec['mail'], mail_pw, rec.get('password'),
                                       role=rec.get('role'), sdk_uid=rec.get('sdkUid'))
                    else:
                        append_ok(rec['mail'], mail_pw, rec.get('password'))
                    ok_mails.append((rec['mail'], rec.get('password')))
                log('[%d/%d] %s %s' % (i, a.count, rec['mail'], st))
            else:
                fail += 1
                log('[%d/%d] FAIL %s %s %s'
                    % (i, a.count, rec.get('mail'), st,
                       str(rec.get('detail') or rec.get('error') or '')[:100]))

    if ok_mails and a.import_accounts and not a.out_only:
        n = import_to_store(ok_mails)
        log('写入账号库：%s（新增 %s）' % (os.path.join(HERE, 'accounts'), n))

    log('完成：成功 %d / %d，耗时 %.0fs' % (ok, a.count, time.time() - t0))
    if ok:
        log('产物：%s' % os.path.join(OUT, 'registered.txt'))


if __name__ == '__main__':
    main()
