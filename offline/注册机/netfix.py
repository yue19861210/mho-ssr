# -*- coding: utf-8 -*-
"""DNS 兜底（换绑页用）。

问题：本地/拨号宽带经常 getaddrinfo 卡住或失败（elementagames 机房在海外，
系统 DNS 有时 7~20 秒才回，或者直接 gaierror），换绑页就报
"HTTPSConnectionPool ... Max retries exceeded"。

做法：
  1) 用公共 DNS（1.1.1.1 / 8.8.8.8 / 223.5.5.5 / 119.29.29.29）自己发 UDP 查询，
     拿到 A 记录全部 IP（elementagames 有 4 个 IP，系统 DNS 只给 1 个）；
  2) 结果写内存 + 落盘 dns_cache.json（进程重启也能秒开）；
  3) 给 socket.getaddrinfo 打补丁：命中缓存直接返回（不碰系统 DNS），
     没命中才走系统 DNS，系统 DNS 失败就用自己的结果兜底。

导入即生效：import netfix; netfix.warm(['login.elementagames.com'])
"""
import json
import os
import random
import socket
import struct
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, 'dns_cache.json')

RESOLVERS = ['1.1.1.1', '8.8.8.8', '223.5.5.5', '119.29.29.29']
TTL = 900.0          # 缓存 15 分钟
QUERY_TMO = 1.5      # 单个 DNS 查询超时

_cache = {}          # host -> {'ips': [...], 'ts': float}
_lock = threading.Lock()
_orig_gai = socket.getaddrinfo
_installed = False
_bg = None


# ------------------------------------------------------------------ DNS 报文
def _build_query(name, qtype=1):
    tid = random.randint(0, 65535)
    q = struct.pack('>HHHHHH', tid, 0x0100, 1, 0, 0, 0)
    for part in name.strip('.').split('.'):
        q += bytes([len(part)]) + part.encode('ascii')
    q += b'\x00' + struct.pack('>HH', qtype, 1)
    return q


def _parse_ips(data):
    """从响应里抠出所有 A 记录 IP。"""
    if len(data) < 12:
        return []
    an = struct.unpack('>H', data[6:8])[0]
    if an <= 0:
        return []
    i = 12
    # 跳过问题段
    while i < len(data) and data[i] != 0:
        i += 1 + data[i]
    i += 5
    ips = []
    for _ in range(an):
        if i >= len(data):
            break
        if data[i] & 0xC0 == 0xC0:
            i += 2
        else:
            while i < len(data) and data[i] != 0:
                i += 1 + data[i]
            i += 1
        if i + 10 > len(data):
            break
        typ, _cls, _ttl, rdlen = struct.unpack('>HHIH', data[i:i + 10])
        i += 10
        if typ == 1 and rdlen == 4 and i + 4 <= len(data):
            ips.append(socket.inet_ntoa(data[i:i + 4]))
        i += rdlen
    return ips


def _query_one(server, name, timeout=QUERY_TMO):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(_build_query(name), (server, 53))
        data, _ = s.recvfrom(2048)
        return _parse_ips(data)
    except Exception:
        return []
    finally:
        try:
            s.close()
        except Exception:
            pass


def _doh_query(host, timeout=4.0):
    """用 DoH（cloudflare-dns.com，JSON）查 A 记录。

    为什么要有这个：12-29 实测本机 ISP DNS 和 1.1.1.1/8.8.8.8 的 UDP 53
    都把 login.elementagames.com 答成 129.205.0.1（一个连不上的假 IP），
    只有 DoH 才给真 IP（43.164.103.111 / 43.164.103.65）。UDP DNS 那
    四条路全被骗了，所以查到的缓存不能信。
    """
    import json as _json
    import urllib.request as _ur
    # 多个 DoH 端点轮着试：cloudflare-dns 在某些网络/时段会连不上（12-29 实测），
    # dns.alidns.com 和 doh.pub 国内基本都通。
    urls = [
        'https://cloudflare-dns.com/dns-query?name=%s&type=A' % host,
        'https://dns.alidns.com/resolve?name=%s&type=A' % host,
        'https://doh.pub/dns-query?name=%s&type=A' % host,
    ]
    for url in urls:
        req = _ur.Request(url, headers={'Accept': 'application/dns-json',
                                        'User-Agent': 'silver-netfix/1.2'})
        try:
            with _ur.urlopen(req, timeout=timeout) as r:
                j = _json.loads(r.read().decode('utf-8'))
        except Exception:
            continue
        out = []
        for a in (j.get('Answer') or []):
            if a.get('type') == 1 and a.get('data'):
                ip = str(a['data']).strip()
                if ip and ip not in out:
                    out.append(ip)
        if out:
            return out
    return []


def _looks_like_ip(s):
    try:
        socket.inet_aton(str(s).strip())
        return True
    except Exception:
        return False


def resolve(host, timeout=QUERY_TMO):
    """自己查公共 DNS，返回去重后的 IP 列表（可能为空）。"""
    host = (host or '').strip().lower()
    if not host:
        return []
    ips = []
    # 1) DoH 优先（唯一没被 ISP 污染的路）
    for _ in range(2):
        ips = _doh_query(host)
        if ips:
            break
    # 2) DoH 不通才退普通 UDP 53
    if not ips:
        for s in RESOLVERS:
            got = _query_one(s, host, timeout)
            if got:
                ips += got
                break
    out = []
    for ip in ips:
        if ip not in out:
            out.append(ip)
    return out


# ------------------------------------------------------------------ 缓存
def _load():
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict):
            with _lock:
                for k, v in d.items():
                    if isinstance(v, dict) and v.get('ips'):
                        _cache[k] = {'ips': list(v['ips']), 'ts': float(v.get('ts') or 0)}
    except Exception:
        pass


def _save():
    try:
        with _lock:
            d = {k: v for k, v in _cache.items()}
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass


def put(host, ips):
    if not host or not ips:
        return
    with _lock:
        _cache[host.lower()] = {'ips': list(ips), 'ts': time.time()}
    _save()


# 已知被 ISP 污染的假 IP（12-29 实测 login.elementagames.com → 129.205.0.1）
_POISON = {'129.205.0.1'}


def get_cached(host, max_age=TTL):
    with _lock:
        v = _cache.get((host or '').lower())
    if not v:
        return []
    if time.time() - v.get('ts', 0) > max_age:
        return []
    ips = [ip for ip in (v.get('ips') or []) if ip not in _POISON]
    return ips


def warm(hosts=('login.elementagames.com',), background=True):
    """预热：后台查一遍写缓存；background=False 时同步查。"""
    def _run():
        for h in hosts:
            try:
                ips = resolve(h)
                if ips:
                    put(h, ips)
                    probe(h)          # 顺手排个序（能连的排前面）
            except Exception:
                pass
    if not hosts:
        return None
    if not background:
        _run()
        return None
    global _bg
    if _bg is None or not _bg.is_alive():
        _bg = threading.Thread(target=_run, daemon=True)
        _bg.start()
    return _bg


# ------------------------------------------------------------------ IP 健康排序
# 实测：elementagames 的 4 个 IP 里经常只有 1~2 个能连（其余 TCP 直接不通）。
# 而 requests/urllib3 只会用 getaddrinfo 返回的第一个地址 —— 如果第一个正好是
# 不通的那个，整条请求就卡满超时（20s）再报 Max retries exceeded。
# 所以：先并行 TCP 探一遍，能连的排最前面，不通的排最后（冷却 180 秒）。
_BAD = {}            # ip -> 冷却截止时间
_BAD_LOCK = threading.Lock()
_BAD_CD = 180.0      # 不通 IP 的冷却时间
PROBE_TMO = 1.2      # 单个 IP 的 TCP 探测超时


def _tcp_ok(ip, port=443, tmo=PROBE_TMO):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(tmo)
    try:
        s.connect((ip, port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def probe(host, port=443, tmo=PROBE_TMO):
    """并行 TCP 探测缓存的 IP，把能连的排前面、不通的排后面并写回缓存。

    返回排好序的 IP 列表（缓存空的就返回 []）。
    """
    ips = get_cached(host)
    if not ips:
        return []
    now = time.time()
    with _BAD_LOCK:
        cool = dict(_BAD)
    # 冷却中的直接当"不通"，不用再探
    todo = [ip for ip in ips if cool.get(ip, 0) <= now]
    result = {}
    if todo:
        threads = []
        for ip in todo:
            t = threading.Thread(target=lambda x=ip: result.__setitem__(x, _tcp_ok(x, port, tmo)))
            t.daemon = True
            t.start()
            threads.append(t)
        for t in threads:
            t.join(tmo + 0.6)
    good, bad = [], []
    for ip in ips:
        if ip in result:
            (good if result[ip] else bad).append(ip)
        elif cool.get(ip, 0) > now:
            bad.append(ip)
        else:
            good.append(ip)          # 探测没回来的（超时）算一般，放中间偏前
    ordered = good + bad
    with _BAD_LOCK:
        for ip in good:
            _BAD.pop(ip, None)
        for ip in bad:
            _BAD[ip] = time.time() + _BAD_CD
    if ordered and ordered != ips:
        put(host, ordered)
    return ordered


def rotate(host, n=1):
    """把第一个 IP 挪到末尾（连不上时换下一个试试）。返回新的顺序。"""
    ips = get_cached(host)
    if len(ips) <= 1:
        return ips
    ips = ips[n:] + ips[:n]
    put(host, ips)
    return ips


def mark_bad(host, ip, cd=None):
    """把某个 IP 标成不通（排到最后）。"""
    ips = get_cached(host)
    if ip in ips:
        ips = [x for x in ips if x != ip] + [ip]
        put(host, ips)
    with _BAD_LOCK:
        _BAD[ip] = time.time() + (cd or _BAD_CD)


# ------------------------------------------------------------------ getaddrinfo 补丁
def _mk_addrs(ips, port, family=0, socktype=0, proto=0):
    out = []
    for ip in ips:
        fam = socket.AF_INET6 if ':' in ip else socket.AF_INET
        if family and family != fam:
            continue
        st = socktype or socket.SOCK_STREAM
        pr = proto or (socket.IPPROTO_TCP if st == socket.SOCK_STREAM else 0)
        if fam == socket.AF_INET:
            sa = (ip, port)
        else:
            sa = (ip, port, 0, 0)
        out.append((fam, st, pr, '', sa))
    return out


def _is_ea_host(host):
    """elementagames 的域名：DNS 必须用 DoH 现查（系统 DNS 在部分机房被改）。"""
    h = (host or '').strip().lower()
    return h.endswith('elementagames.com') or h.endswith('.elementagames.com')

def _gai(host, port, family=0, type=0, proto=0, flags=0):
    if not host or host.replace('.', '').isdigit() or ':' in (host or ''):
        return _orig_gai(host, port, family, type, proto, flags)
    if flags & getattr(socket, 'AI_NUMERICHOST', 0):
        return _orig_gai(host, port, family, type, proto, flags)

    # 1) 缓存命中 → 直接返回（绕开系统 DNS，秒回）
    ips = get_cached(host)
    if ips:
        addrs = _mk_addrs(ips, port, family, type, proto)
        if addrs:
            return addrs
        # 缓存但 family 不符 → 让它走系统

    # 2) elementagames 的域名直接走 DoH，不信系统 DNS。
    #    有的机器/机房 DNS 把 login.elementagames.com 答成别的 IP（不是 129.205.0.1，
    #    是"另一个能通但错的地址"），_POISON 拦不住 → safeLogin 连续 3 次被断开。
    #    DoH 拿到的是权威答案，只在 DoH 完全不通时才退回系统 DNS。
    if _is_ea_host(host):
        ips = resolve(host)
        if ips:
            put(host, ips)
            addrs = _mk_addrs(ips, port, family, type, proto)
            if addrs:
                return addrs

    # 3) 系统 DNS —— 结果里出现已知污染 IP 就不用
    try:
        got = _orig_gai(host, port, family, type, proto, flags)
        bad = False
        for it in got:
            sa = it[4]
            if isinstance(sa, tuple) and sa and str(sa[0]) in _POISON:
                bad = True
                break
        if not bad:
            return got
    except socket.gaierror:
        pass

    # 4) 兜底：自己查公共 DNS
    ips = resolve(host)
    if ips:
        put(host, ips)
        addrs = _mk_addrs(ips, port, family, type, proto)
        if addrs:
            return addrs
    raise socket.gaierror(socket.EAI_NONAME,
                          'DNS 查询失败（系统 DNS 与公共 DNS 都没解析出 %s）' % host)


def install():
    global _installed
    if _installed:
        return
    _load()
    socket.getaddrinfo = _gai
    _installed = True


install()
