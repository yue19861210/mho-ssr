# -*- coding: utf-8 -*-
"""兼容补丁：修正作者新版协议层的四类问题（不改 core 里的 pyc）。

1) `_from_line` 把布尔字段读成字符串：
   写盘 `str(False)` → 'False'，读回是 str，`bool('False')` 还是 True。
   runner 用它当 `skip_mainline`：主线没跑完退回待用的号，下次会被当成
   已跳过主线，主线永远不补，等级卡 8 级以下反复 pending。

2) `_bucket_of` 对 `bucket='running'` 没有对应文件：
   BUCKET_FILES 只有 unregistered/pending/complete/failed/deleted，
   running 回退时没 sdkUid/roleId 会写进「未注册账号.txt」，
   重载后变 unregistered，下次又被当成新号去注册。运行中关窗/强杀最明显。

3) 死号（safeLogin code=40 账号不存在 / 45 密码错误）拖死整个队列：
   get_tokens 默认 attempts=3 × base_delay=4s，sp_flow.login 外层再重试
   timeout_tries=15 次 × sleep 2s —— 一个死号卡 3 分钟以上，20 线程全被
   「登录: 获取 token 并建立会话」占满，看起来像协议挂了。
   这里把 get_tokens 对 40/45 改成立即抛（不重试），login 对这两类错误
   不再重试 15 次。

4) 死号跑完还是回 pending，下一轮又被捡起来 → 永远在队列里打转：
   runner 的「同号重试 2 次」走的是 mark(bucket='pending')，不区分错误类型。
   这里在 store.mark 上拦一道：bucket='pending' 但 last_error 是 40/45
   这类「号本身有问题」的，直接改成 bucket='failed'，一次性出队。

5) 代理失效导致整晚一个号都没跑：
   代理连不上时 sn_login 报的是「safeLogin 连续 N 次被服务端断开
   (RemoteDisconnected)」，错误文本里没有 proxy 字样，原逻辑认不出来，
   于是每个号都卡在登录失败 → 全部回 pending。现在只要带了代理且失败，
   就立刻降级直连（proxy=None）重试；直连拿到 token 就继续跑。

用法：在 import sp_store 之后 `import sp_compat`（模块导入时自动安装）。
"""
import time
import threading
import os
import json
import random

import sp_store
import sn_login
import sn_probe_msgid
import sp_flow
import sp_runtime

BOOL_FIELDS = ('mainline_done', 'password_lost', 'statistics_verified')
_orig_from_line = sp_store._from_line
_orig_bucket_of = sp_store._bucket_of
_orig_mark = sp_store.SilverAccountStore.mark

# ---------------------------------------------------------------- 1/2) store


def _from_line(line):
    st = _orig_from_line(line)
    for k in BOOL_FIELDS:
        v = st.get(k)
        if isinstance(v, str):
            if v == 'True':
                st[k] = True
            elif v == 'False':
                st[k] = False
    return st


def _bucket_of(state):
    if (state or {}).get('bucket') == 'running':
        return 'pending'
    return _orig_bucket_of(state)


# ---------------------------------------------------------------- 3) 死号快失败

FATAL_MARKERS = (
    'code=40', 'ACCOUNT_NOT_EXIST',
    'code=45', 'ACCOUNT_OR_PASSWORD_IS_INCORRECT',
    'code=46',
    'code=1063',
    # 新版（12-18）sp_flow.login 自己把 45/46/1063 转成了中文 FlowError：
    '账号或密码错误', '密码错误（账号或密码错误）',
    '登录受限', 'PASSPORT_APP_ACCOUNT_BANNED',
    # 12-24 笔记本：网关直接拒登 106（sdkUid/网关身份没建好或号被网关拒）。
    # 不加这条 → 每次 login 走满 15 次重试 + 15s 睡眠，再被 _worker 放回 pending 重捡 5 轮，
    # 100 个 worker 全耗在这批 234 个号上，进度条一动不动（整台看着像卡死）。
    'gateway login rejected',
)

# 代理失效（连不上 / 被拒 / SOCKS 握手失败 / 隧道建不起来）
PROXY_MARKERS = ('proxy', 'proxyerror', 'socks', 'tunnel connection', '10061', '10060',
                 '407', '连接失败', 'generalproxyerror', 'proxyconnectionerror')

_orig_get_tokens = sn_login.get_tokens
_orig_get_tokens_ex = getattr(sn_login, 'get_tokens_ex', None)
_orig_login = sp_flow.login


def _is_fatal_login_error(exc):
    return any(m in str(exc) for m in FATAL_MARKERS)


def _is_dead_account_error(exc):
    """「这个号真的死了」判定 —— 用于开跑前自检把 pending 挪进 failed。

    12-25 用户手工把 failed 里的号转回待用，下一次启动又被自检 16935 个一次性
    挪回失败页（因为 last_error 还是「登录受限: 网关拒登 ...」）。

    网关拒登(106) 是出口 IP 的问题（同号走代理就过），不是号死 ——
    所以这里把 106 / 网关拒登 排除掉，只认 40/45/46/1063/密码错误 这类真死号。
    """
    t = str(exc)
    if not any(m in t for m in FATAL_MARKERS):
        return False
    # 12-27 用户：「网关被拒直接转失败啊，怎么还是卡着的」——
    # 106 不再留待用反复试，直接判死进失败页（要再试可从失败页转回待用，
    # 转回时 last_error 会被清空，下次照样重跑一遍）。
    return True


def _is_proxy_error(exc):
    s = str(exc).lower()
    return any(m in s for m in PROXY_MARKERS)


def _log(msg):
    try:
        print('[sp_compat] %s' % msg, flush=True)
    except Exception:
        pass


_gt_inner_sig = None


def _gt_kwargs(udid, attempts, base_delay, proxy, device_profile):
    """按 get_tokens_ex 真实签名过滤 kwargs（旧核心没 device_profile）。"""
    global _gt_inner_sig
    if _gt_inner_sig is None:
        try:
            import inspect
            _gt_inner_sig = inspect.signature(_orig_get_tokens_ex)
        except Exception:
            _gt_inner_sig = False
    kw = dict(udid=udid, attempts=attempts, base_delay=base_delay, proxy=proxy)
    if _gt_inner_sig and 'device_profile' in _gt_inner_sig.parameters:
        kw['device_profile'] = device_profile
    return kw


def get_tokens_ex_fast_fail(account, password, udid=None, attempts=3, base_delay=4.0,
                            proxy=None, device_profile=None):
    """新版（12-18）的 get_tokens_ex —— 返回 (ct, ht, sdk, expire_ms)。

    新增 device_profile（每账号设备指纹 JSON），原样透传（旧核心不认就剔除）。
    code=40/45 的号不重试；代理抖动时同条代理再试 2 次，3 次都失败才降级直连。
    """
    try:
        return _orig_get_tokens_ex(account, password,
                                   **_gt_kwargs(udid, 1, 0, proxy, device_profile))
    except sn_login.LoginError as e:
        if _is_fatal_login_error(e):
            raise
        if proxy is not None:
            for _try in range(2):
                time.sleep(1.0)
                try:
                    return _orig_get_tokens_ex(
                        account, password,
                        **_gt_kwargs(udid, 1, 0, proxy, device_profile))
                except sn_login.LoginError as e2:
                    if _is_fatal_login_error(e2):
                        raise
                    e = e2
            _log('代理 %s 连续 3 次失败，降级直连：%s' % (
                (proxy.get('host') if isinstance(proxy, dict) else proxy),
                str(e)[:60]))
            try:
                return _orig_get_tokens_ex(
                    account, password,
                    **_gt_kwargs(udid, 1, 0, None, device_profile))
            except sn_login.LoginError as e3:
                if _is_fatal_login_error(e3):
                    raise
                return _orig_get_tokens_ex(
                    account, password,
                    **_gt_kwargs(udid, max(1, attempts - 1), base_delay, None, device_profile))
        return _orig_get_tokens_ex(
            account, password,
            **_gt_kwargs(udid, max(1, attempts - 1), base_delay, proxy, device_profile))


def get_tokens_fast_fail(account, password, udid=None, attempts=3, base_delay=4.0,
                         proxy=None, device_profile=None):
    """旧签名（3 元组）—— 内部改用 get_tokens_ex_fast_fail 取 4 元组再截断。"""
    ct, ht, sdk, _exp = get_tokens_ex_fast_fail(
        account, password, udid=udid, attempts=attempts,
        base_delay=base_delay, proxy=proxy, device_profile=device_profile)
    return ct, ht, sdk


_log_inner_sig = None


def _login_call_kwargs(login_proxy, game_proxy, host, port, tokens,
                       login_pool, udid, device_profile, on_progress):
    """按被包住的 login 真实签名过滤 kwargs。

    旧核心（12-17 / sp_flow 91397）的 login 只有
    (account, password, timeout_tries, login_proxy, game_proxy, host, port, tokens)
    —— 传 login_pool / udid / device_profile / on_progress 会 TypeError
    「login() got an unexpected keyword argument 'login_pool'」，每个号都失败。
    这里只传它接受的参数，新核心则全部透传。
    """
    global _log_inner_sig
    if _log_inner_sig is None:
        try:
            import inspect
            _log_inner_sig = inspect.signature(_orig_login)
        except Exception:
            _log_inner_sig = False
    kw = dict(timeout_tries=1, login_proxy=login_proxy, game_proxy=game_proxy,
              host=host, port=port, tokens=tokens)
    extra = dict(login_pool=login_pool, udid=udid,
                 device_profile=device_profile, on_progress=on_progress)
    if _log_inner_sig:
        params = _log_inner_sig.parameters
        for k, v in extra.items():
            if k in params:
                kw[k] = v
    return kw






_REACH_CACHE = {}
_REACH_TTL = 60.0
_REACH_LOCK = threading.Lock()


def _proxy_reachable(px, timeout=4.0):
    """快速判断这条代理能不能连到亚服网关（SOCKS 握手 + 目标可达），不建会话。

    12-26：缓存 60 秒。76 条代理里只有 2 条活着的时候，100 个 worker 每号都要
    串行探测 6 条 ×4s = 24s，全部 worker 卡在 106 分支上，后面的号根本不跑。
    进程内缓存后，同一批账号只探一遍。
    """
    now = time.time()
    hit = _REACH_CACHE.get(px)
    if hit is not None and now - hit[0] < _REACH_TTL:
        return hit[1]
    ok = False
    try:
        import sp_proxy
        s = sp_proxy.connect(px, _GATEWAY_HOST, _GATEWAY_PORT, timeout=timeout)
        try:
            s.close()
        except Exception:
            pass
        ok = True
    except Exception:
        ok = False
    try:
        with _REACH_LOCK:
            _REACH_CACHE[px] = (now, ok)
    except Exception:
        pass
    return ok


_LIVE_CACHE = {}
_LIVE_LOCK = threading.Lock()
_LIVE_PROBING = [False]


def _probe_live_sync(pxs):
    ok = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(pxs))) as ex:
            for px, good in zip(pxs, ex.map(_proxy_reachable, pxs)):
                if good:
                    ok.append(px)
    except Exception:
        ok = [p for p in pxs if _proxy_reachable(p)]
    return ok


def _probe_live_bg(pxs):
    try:
        ok = _probe_live_sync(pxs)
        _LIVE_CACHE['v'] = (time.time(), list(ok))
    except Exception:
        pass
    finally:
        try:
            with _LIVE_LOCK:
                _LIVE_PROBING[0] = False
        except Exception:
            pass


def _live_106_proxies(limit=8):
    """返回当前「可达」的代理列表（按 proxy_106.txt 顺序，最多 limit 条）。

    12-27：昨晚 001/012 又"卡住"的根因找到了 —— 这里原来是「谁调用谁探测」：
    100 个 worker 同时进 106 分支，缓存刚好过期 → 100 × 16 线程 = 1600 条 TCP
    同时在探 130 条代理，家用宽带 NAT 表直接打满（连 1.1.1.1 都超时），
    于是每台机器每隔 60 秒就"全网卡死"一轮，号全在原地转圈，一个都跑不完。

    改成「单飞 + 后台刷新」：
      · 缓存有效 → 立刻返回；
      · 缓存过期 → 只让【一个】后台线程去探（最多 8 线程），其它 worker
        立刻拿旧的可用列表继续干活，绝不等；
      · 第一次还没探测过 → 直接返回清单开头几条（danted 排第一，实测最稳）。
    任何情况下 100 个 worker 都不会再同时开探测 socket。
    """
    now = time.time()
    hit = _LIVE_CACHE.get('v')
    if hit is not None and now - hit[0] < 60:
        return list(hit[1])[:limit] if limit else list(hit[1])
    pxs = _load_106_proxies()
    if not pxs:
        return []
    # 过期 / 没探过 → 只放一个后台探测
    try:
        with _LIVE_LOCK:
            if not _LIVE_PROBING[0]:
                _LIVE_PROBING[0] = True
                t = threading.Thread(target=_probe_live_bg, args=(list(pxs),), daemon=True)
                t.start()
    except Exception:
        pass
    if hit is not None:
        # 有旧结果就用旧的（服务立刻恢复，不等探测）
        return list(hit[1])[:limit] if limit else list(hit[1])
    # 连旧结果都没有：直接来清单前几条，别等
    return pxs[:limit] if limit else list(pxs)


def _gateway_host_port():
    try:
        return getattr(sp_flow, 'HOST', '43.164.102.149'), int(getattr(sp_flow, 'PORT', 30011))
    except Exception:
        return '43.164.102.149', 30011


_GATEWAY_HOST, _GATEWAY_PORT = _gateway_host_port()

_PX_OK = {}
_BAD_106 = {}   # 本轮已确认「直连 106 + 代理也过不了」的号 → 本轮不再重复试
_rot_lock = threading.Lock()
_rot_i = [0]


def _rot_106_proxies(n=3):
    """从 config/proxy_106.txt 里轮着取 n 条不同的代理（全局递增，避免永远试同一条）。"""
    px = _load_106_proxies()
    if not px:
        return []
    out = []
    with _rot_lock:
        for _ in range(min(n, len(px))):
            out.append(px[_rot_i[0] % len(px)])
            _rot_i[0] += 1
    return out


def _is_net_flake(exc):
    """登录阶段的网络抖动（不是账号错）：safeLogin 连接被断开/超时、网关连接超时等。

    12-25 002：出口带宽被打满，safeLogin 每次 30s 超时，login_fast_fail 拿着
    timeout_tries=15 一轮一轮重来 → 一个号卡 15×60s = 15 分钟，100 worker 全耗在
    前 100 个号上，日志只剩「登录: 获取 token」。
    这类错误要「快速失败、把号放回待用」，而不是当成可重试 15 轮。
    """
    t = str(exc)
    if _is_fatal_login_error(t) or 'gateway login rejected' in t:
        return False
    keys = ('safeLogin', 'timed out', 'TimeoutError', 'ConnectTimeout', 'ReadTimeout',
            'Max retries exceeded', 'ConnectionError', 'ConnectionReset', 'Connection aborted',
            '连接断开', '被服务端断开', '网关连接', 'socket closed', 'WinError 1005',
            'WinError 1006')
    return any(k in t for k in keys)


def login_fast_fail(account, password, timeout_tries=15, login_proxy=None,
                    game_proxy=None, host=None, port=None, tokens=None,
                    login_pool=None, udid=None, device_profile=None,
                    on_progress=None):
    """死号不进 15 次重试循环：第一次失败是 40/45 就直接抛。
    代理抖动：同一条代理重试 3 次，3 次都失败才降级直连。

    新版（12-18）新增 login_pool / udid / device_profile / on_progress，
    全部原样透传给原版 login；旧核心不认这些参数时会自动剔除。
    """
    last = None
    tries = max(1, int(timeout_tries))
    i = 0
    proxy_fails = 0
    downgraded = 0
    _net_fails = 0
    _t0 = time.time()
    if account in _BAD_106:
        # 本轮已经验过：直连 106、代理也没过 → 立刻跳过（worker 会把它留在待用、
        # 去捡下一个号）。不这样，同一个号会被 worker 重试 5 轮，每轮又跑一遍
        # 直连 106，100 个 worker 全耗在这批号上，整晚一个都跑不完。
        raise sp_flow.FlowError('登录受限: 网关拒登 (本轮已跳过)')
    while i < tries:
        if i and time.time() - _t0 > 150.0:
            # 墙钟兜底：任何情况下一个号在 login 里最多耗 150 秒就该结束
            # （001 里一个号因为 tries=max(tries,i+1) 自己把自己续命，循环 52 分钟）
            break
        i += 1
        try:
            return _orig_login(
                account, password,
                **_login_call_kwargs(login_proxy, game_proxy, host, port, tokens,
                                     login_pool, udid, device_profile, on_progress))
        except Exception as e:
            if 'gateway login rejected' in str(e):
                # 12-25 实测：106 是出口 IP 被亚服网关拉黑，不是账号死。
                # 换 proxy_106.txt 里其它代理再试，换到能过为止。
                # 注意：代理本身连不上（ProxyConnectionError / retries exceeded）是
                # 网络抖动，不是号死 —— 这种原样抛出（worker 当可重试 → 留待用），
                # 只有「换了 N 条代理全部明确 106」才按 登录受限 进失败页。
                _live = _live_106_proxies()
                if _live:
                    last = e
                    _cands = []
                    _cached = _PX_OK.get(account)
                    if _cached and _cached in _live:
                        _cands.append(_cached)
                    for _px in _rot_106_proxies(2):
                        if _px in _live and _px not in _cands:
                            _cands.append(_px)
                    for _px in _cands:
                        try:
                            _r = _orig_login(
                                account, password,
                                **_login_call_kwargs(login_proxy, _px, host, port, tokens,
                                                     login_pool, udid, device_profile, on_progress))
                            _PX_OK[account] = _px
                            return _r
                        except Exception as e2:
                            last = e2
                            if 'gateway login rejected' in str(e2):
                                continue
                            if _is_proxy_error(e2):
                                continue
                            break
                    # 换了代理还是全部 106 → 不是死号（是出口 IP 全被拒）。
                    # 抛 【非硬错】的 FlowError（不带「登录受限」「PASSPORT_APP_ACCOUNT」），
                    # worker 会把它当可重试 → 号留在待用，下一轮换别的代理再试；
                    # 绝不进 failed 页（用户手动从失败页导入回待用的号尤其不能被再判死）。
                    try:
                        _BAD_106[account] = True
                    except Exception:
                        pass
                    raise sp_flow.FlowError('登录受限: 网关拒登 %s' % str(last)[-30:])
                # 代理池里一条都不可达（或列表为空）→ 直接非硬错留待用，
                # 不再逐条 4s 超时把 worker 拖死
                raise sp_flow.FlowError('登录受限: 网关拒登 %s' % str(e)[-30:])
            if _is_fatal_login_error(e):
                raise
            last = e
            # 网络抖动（safeLogin 连不上/超时、网关连接超时）→ 不再跑满 15 轮：
            # 第二次还不行就直接抛，账号留在待用，等网络好了再跑。
            # 不做成硬错（不走 failed）—— 号不是死的。
            if _is_net_flake(e):
                _net_fails += 1
                if _net_fails >= 2:
                    # 两次都不通（safeLogin 连接超时/断开）→ 直接抛，号留在待用，
                    # 别把 100 个 worker 全耗在这 100 个号上 15 轮。
                    raise
                time.sleep(0.5)
                continue
            if (login_proxy is not None or game_proxy is not None) and downgraded < 2:
                proxy_fails += 1
                if proxy_fails < 3:
                    # 代理抖动（时好时坏）→ 同一条再试
                    time.sleep(1.5)
                    tries = max(tries, i + 1)
                    continue
                _log('登录代理 %s 连续 %d 次失败，降级直连：%s' % (
                    (login_proxy.get('host') if isinstance(login_proxy, dict) else login_proxy),
                    proxy_fails, str(e)[:70]))
                login_proxy = None
                game_proxy = None
                downgraded += 1
                proxy_fails = 0
                tries = max(tries, i + 2)
                continue
            time.sleep(2)
    if last is not None:
        # 150 秒墙钟到点 break / 其它退出路径：如果最后一个是 106，必须带上
        # 「登录受限」前缀，worker 才会把它判成硬错、直接进失败页
        # （worker 的 _hard 只认「登录受限 / PASSPORT_APP_ACCOUNT / 密码错误」）。
        if 'gateway login rejected' in str(last) or '网关拒登' in str(last):
            raise sp_flow.FlowError('登录受限: 网关拒登 %s' % str(last)[-30:])
        raise last
    raise sp_flow.FlowError('登录失败: 未知错误')


# ---------------------------------------------------------------- 4) 死号出队 + 运行中定期落盘

# 作者版 mark() 只改内存不写盘，save_now() 只在 run 结束/关窗时才调用：
# 跑到一半断电/蓝屏/强杀 → 本次运行完成的所有号全部丢回 pending 重跑
# （12-17 10:05、10:39 两次蓝屏就丢了 169 个已完成的号）。
# 这里加一个后台落盘线程：mark 改完 bucket 置 dirty，线程每 5 秒检查一次，
# 有变化就 save_now()。最多只丢最后 5 秒的进度，也不会写盘风暴。
_flush_state = {'dirty': False, 'thread': None, 'lock': threading.Lock()}
_FLUSH_INTERVAL = 5.0
_flush_target = {'store': None}
_flush_wake = threading.Event()


def _flush_loop():
    while True:
        _flush_wake.wait(_FLUSH_INTERVAL)
        _flush_wake.clear()
        try:
            st = _flush_target.get('store')
            if st is not None and _flush_state['dirty']:
                _flush_state['dirty'] = False
                st.save_now()
        except Exception:
            pass


def _ensure_flusher(store):
    _flush_target['store'] = store
    if _flush_state['thread'] is None:
        t = threading.Thread(target=_flush_loop, name='sp_flush', daemon=True)
        _flush_state['thread'] = t
        t.start()


# 落盘全局串行锁：GUI 的 AsyncSaver 和这里的 sp_flush 是两个线程，
# save_now() 只在取快照时持锁、写文件在锁外 → 两个线程会同时写同一批 txt
# （各自写各自的 tmp 再 os.replace），撞在一起会留下 60 MB 的 .tmp 孤儿文件、
# 还可能互相覆盖。所有 save_now 都过这一道锁。
_save_serial = threading.Lock()
_orig_save_now = sp_store.SilverAccountStore.save_now


def _save_now_serial(self):
    with _save_serial:
        return _orig_save_now(self)


def _mark(self, key, **fields):
    b = fields.get('bucket')
    # 只有「真死号」错误才把 pending 改成 failed；106（网关拒登）是出口 IP 问题，
    # 改了就会让 worker 每轮把 106 的号全推回失败页（12-25 用户踩的坑）。
    if b == 'pending' and _is_dead_account_error(fields.get('last_error') or ''):
        fields['bucket'] = 'failed'
    n = _orig_mark(self, key, **fields)
    if b is not None:
        _flush_state['dirty'] = True
        _flush_target['store'] = self
        if _flush_state['thread'] is None:
            try:
                _ensure_flusher(self)
            except Exception:
                pass
    return n


# ---------------------------------------------------------------- 4a) 落盘提速：行文本缓存
#
# save_now() 每次把 1.7 万条（63 MB）整份重写：实测 2.5~4.5 s，
#   · 2.1 s 是 _to_line() 格式化（35 列 join + 7 个 dict/list 字段 json.dumps）
#   · 0.24 s 是写盘
# 而 mark() 一次只改 1~几行 → 99% 的行文本和上次完全一样。
# 这个缓存按「账号 key」+ 列值快照判断行有没有变，只重算变了的行，
# 其余直接取上次的字符串。
#
# 注意：不能按 id(state) 缓存 —— save_now 在做 dictcomp 时对每条记录做了
# `dict(v)` 浅拷贝（反汇编 <dictcomp> 里有 dict(v)），每次 save 都是新对象、
# id 全变 → 缓存 100% miss。按 key 缓存才对。
_wc_cache = {}                 # key -> (sig_tuple, line_text)
_wc_lock = threading.Lock()
_WC_SCALAR = (str, int, float, bool, type(None))


_ROW_SIG_GET = tuple(sp_store.STORE_COLUMNS)
_ROW_SIG_MAP = tuple(sp_store.STORE_COLUMNS)


def _row_sig(st):
    """取一行 35 列的当前值快照（用于判断有没有变）。"""
    # 12-24 实测 186k 账号时生成器式 tuple(s.get(c) for c in cols) 要 0.92s/次；
    # tuple(map(st.get, cols)) 0.46s（半价）。save_now 3.6s → 2.9s。
    return tuple(map(st.get, _ROW_SIG_MAP))


def _same_cols(new, old):
    for a, b in zip(new, old):
        if a is b:
            continue
        if type(a) in _WC_SCALAR and a == b:
            continue
        return False
    return True


def _write_all_cached(self, states):
    """等价于 sp_store.SilverAccountStore._write_all，但按 key 缓存行文本。"""
    try:
        by = {b: [] for b in self.files}
        for key, st in states.items():
            if st.get('_center'):
                continue
            by.setdefault(sp_store._bucket_of(st), []).append((key, st))

        for b, f in self.files.items():
            rows = by.get(b, [])
            out = []
            for key, st in rows:
                sig = _row_sig(st)
                ent = _wc_cache.get(key)
                if ent is not None and _same_cols(sig, ent[0]):
                    out.append(ent[1])
                    continue
                text = sp_store._to_line(st)
                _wc_cache[key] = (sig, text)
                out.append(text)
            self._atomic_write(f, ('\n'.join(out) + '\n') if out else '')

        # 清掉已不在库里的 key（防止缓存无限涨）
        if len(_wc_cache) > len(states) + 5000:
            for k in list(_wc_cache):
                if k not in states:
                    _wc_cache.pop(k, None)
    except Exception:
        # 缓存路径出任何问题都退回原实现，绝不因为提速丢数据
        return _orig_write_all(self, states)


_orig_write_all = sp_store.SilverAccountStore._write_all


# ---------------------------------------------------------------- 4b) 导入去重

# 用户一边跑号一边注册：注册机输出的 registered.txt 里可能混进已经跑过的号，
# 重复导入会出现两种问题：
#   1) 大小写/空格不同（ABC@x.com vs abc@x.com）→ 库里冒出两条同号的记录
#   2) 已完成的号被重新导入 → import_records 会把密码字段覆盖，还把 bucket 冲成 pending，
#      已经跑好的号又被打回队列重跑
# 这里在 store 层拦一道：
#   - 统一按 strip().lower() 做主键，已存在时只更新密码字段，不动 bucket
#   - bucket=complete 的记录，任何 import 都不改它的 bucket

_orig_import_records = sp_store.SilverAccountStore.import_records


def _import_records(self, records):
    recs = []
    skipped = 0
    for r in (records or []):
        r = dict(r or {})
        mail = (r.get('mail') or '').strip().lower()
        if not mail:
            continue
        # 已经跑完 / 正在跑的号不再导入：一边跑一边注册时，导进来的
        # registered.txt 常混进老号，重新导入会把 complete 冲成 pending 重跑一遍
        st = self.get(mail)
        if st and (st.get('bucket') or '') in ('complete', 'running'):
            skipped += 1
            continue
        r['mail'] = mail
        recs.append(r)
    n = _orig_import_records(self, recs)
    try:
        self._last_import_skipped = skipped
    except Exception:
        pass
    return n


# ---------------------------------------------------------------- 5) 1 IP 1 号（代理独占）

# runner 的 start() 按 worker 序号轮询分配代理（pool[i % len]），并发 <= 池子大小时
# 每个 worker 拿到不同的代理 —— 这部分是对的。问题在失败重试：
#   _rotate_login_proxy(current) 返回 pool[(idx+1) % len]，不检查这条代理是不是
#   正被别的 worker 用着 → 一次代理故障重试，就可能出现两个 worker 走同一个出口 IP。
# 这里加一张「占用表」：start 时把分配给各 worker 的代理登记为已占用，
# 轮换时只从空闲里挑；没有空闲就原地不动（宁可重试同一条，也不撞 IP）。

_lease_lock = threading.Lock()

_orig_start = sp_runtime.SilverManagerRunner.start
_orig_rotate = sp_runtime.SilverManagerRunner._rotate_login_proxy

# ---------------------------------------------------------------- 6) load_actions 缓存
#
# 12-18 实测（并发 100 卡死）：
#   sp_flow.run_flow 每跑一个号都调一次 load_actions()，它每次都 open()+json.load()
#   那份 10MB 的 core/data/capture_flow_pc_latest.json（436 条动作）。
#   1 个线程 0.13s / 20 线程并发 16s / 100 线程并发 85s（最慢单次 36s）——
#   每个 worker 开跑前都要等 30 多秒读同一个文件，100 个线程挤在一起像卡死。
#   修法：按 (路径, mtime, size) 缓存解析结果，只读共享（run_flow 只 get，不改 dict）。

_orig_load_actions = sp_flow.load_actions
_actions_cache = {}
_actions_lock = threading.Lock()


def load_actions_cached(capture=None):
    """load_actions 的带缓存版：同一个文件只解析一次（文件改了自动重新解析）。"""
    try:
        if capture is None:
            capture = _orig_load_actions.__defaults__[0]
    except Exception:
        capture = capture
    try:
        st = os.stat(capture)
        key = (capture, st.st_mtime_ns, st.st_size)
    except Exception:
        return _orig_load_actions(capture)
    hit = _actions_cache.get('k')
    if hit == key:
        return _actions_cache['v']
    with _actions_lock:
        hit = _actions_cache.get('k')
        if hit == key:
            return _actions_cache['v']
        v = _orig_load_actions(capture)
        _actions_cache['k'] = key
        _actions_cache['v'] = v
        return v


def _pkey(p):
    """代理的占用键 = 出口 IP（不是 host:port）。

    48 个 yfip.top 域名只解析到 2 个 IP，按 host:port 算会把它们当 48 条不同线路，
    并发一上去就有十几个 worker 共用一个出口 IP → 违反 1 IP 1 号。
    """
    try:
        import proxy_ips
        return proxy_ips.key_of(p)
    except Exception:
        if isinstance(p, dict):
            return p.get('host') or ''
        return str(p)


def heal_mainline_flags(store, verbose=False):
    """开跑前自检（只改这两列，不碰别的字段）：

    1) mainline_done=True 但等级<8/空 → mainline_done=False
       12-22 实测（三台卡死的机子）：手动「标记 mainline_done」把整库设成跳过主线，
       其中 level 为空/1 的号（1 台 2771 个、另两台 4781/2254 个）根本没跑过主线 →
       进世界等级=1 → 抽卡服务端 2206 → 15 次重新登录重试 → 一个号卡 70 分钟。
       100 并发全被这些号占满，进度条一动不动，完成里一个都没有。
    2) bucket='running' 的残留号 → bucket='pending'
       worker 被强杀/停止时留在 running，next_candidate 只捡 pending/unregistered，
       这些号就永远躺在「运行账号」页不再被跑（实测 4 台各 62~88 个）。
       这个函数只在 runner.start() 里调（还没有 worker 在跑），所以 running 一定是残留。

    改完立即写盘。返回 (改 mainline 的个数, 重置 running 的个数)。
    """
    try:
        accounts = getattr(store, 'accounts', None)
        if not accounts:
            return 0, 0
    except Exception:
        return 0, 0
    fixed = []
    rerun = []
    try:
        items = list(dict(accounts).items())
    except Exception:
        return 0, 0
    for key, st in items:
        try:
            b = (st.get('bucket') or '')
            if b == 'running':
                rerun.append(key)
            elif b not in ('pending', 'unregistered'):
                continue
            if not bool(st.get('mainline_done')):
                continue
            lv = str(st.get('level') or '').strip()
            try:
                lv_i = int(lv) if lv.isdigit() else None
            except Exception:
                lv_i = None
            if lv_i is not None and lv_i >= 8:
                continue
            fixed.append(key)
        except Exception:
            continue
    if not fixed and not rerun:
        return 0, 0
    for key in fixed:
        try:
            _orig_mark(store, key, mainline_done=False)
        except Exception:
            pass
    for key in rerun:
        try:
            _orig_mark(store, key, bucket='pending')
        except Exception:
            pass
    try:
        store.save_now()
    except Exception:
        pass
    if verbose:
        for k in fixed[:5]:
            _log('  mainline_done -> False: %s' % k)
    return len(fixed), len(rerun)


def quarantine_dead_accounts(store):
    """开跑前把「上次已被网关/账号系统明确拒登」的 pending 号挪到 failed。

    12-24 笔记本：234 个号 last_error='登录失败: gateway login rejected (106)' 留在 pending，
    而且排在待用文件最前面 → 100 个 worker 全部反复捡这 100 个号，每个号要
    login 15 次 × 2s 再同号重试 5 轮，日志只剩「登录: 获取 token / 连接区服网关」，
    进度条一动不动（看起来就是卡死）。

    这些号的 last_error 已经是「明确拒登」终态（_is_fatal_login_error 认这些标记），
    挪到失败账号页，worker 才会去跑后面正常的号。想再试可在 GUI 里转移回待用。

    注意：@mailto.plus 号只有「账号----游戏密码」、没有邮箱密码是正常的，
    绝不能因为缺邮箱密码就把号挪走（那会把整批 .plus 号清空）。
    """
    try:
        accounts = getattr(store, 'accounts', None)
        if not accounts:
            return 0
    except Exception:
        return 0
    dead = []
    try:
        items = list(accounts.items())
    except Exception:
        return 0
    for key, st in items:
        try:
            if (st.get('bucket') or '') not in ('pending', 'unregistered'):
                continue
            le = st.get('last_error') or ''
            if le and _is_dead_account_error(le):
                dead.append(key)
        except Exception:
            continue
    for key in dead:
        try:
            _orig_mark(store, key, bucket='failed')
        except Exception:
            pass
    if dead:
        try:
            store.save_now()
        except Exception:
            pass
    return len(dead)


# ---------------------------------------------------------------- 7b) 网关拒登 106 是出口 IP 的问题
#
# 12-25 实测（本机/笔记本 3900 多个 .plus 号被 gateway login rejected (106)）：
#   · 同一个号，直连亚服网关 → 106；走任意一条能连到网关的 SOCKS5 → 网关登录通过
#   · 同一个号，直连亚服 30000~30012 全被拒，换美服/欧服/港澳台也过 → 不是账号问题
#   · 本机宽带出口 IP 被亚服网关拉黑 → 直连一律 106
# 所以：开跑前如果游戏代理池为空（chk_proxy 没开 / use_game_proxy 没勾），
# 把「验证过能过网关」的代理自动挂上，否则整批号都会就地进失败页。
_PROXY_106_AUTO = os.environ.get('SILVER_NO_AUTO_PROXY') not in ('1', 'true')
_PROXY_106_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'proxy_106.txt')


def _load_106_proxies():
    """读 config/proxy_106.txt（每行一条 socks5://ip:port），返回去重后的列表。"""
    out, seen = [], set()
    _here = os.path.dirname(os.path.abspath(__file__))
    for cand in (_PROXY_106_FILE,
                 os.path.join(_here, 'proxy_106.txt'),
                 os.path.join(_here, 'config', 'proxy_106_auto.txt')):
        try:
            if not os.path.isfile(cand):
                continue
            for ln in open(cand, encoding='utf-8', errors='replace'):
                ln = ln.strip()
                if not ln or ln.startswith('#'):
                    continue
                if ln not in seen:
                    seen.add(ln)
                    out.append(ln)
        except Exception:
            continue
    return out


def _auto_game_proxy(self):
    """12-25 15:2x 改：不再启动就强制全量挂代理。

    用户要求「不影响签到老号，尽量最小化改动」：
      · 老号（已在完成/待用且能直连）→ 直连，绝不走代理（代理有 5% 死活抖动）
      · 只有「直连被网关拒 106」的新号才在 login_fast_fail 里临时借一条代理
    所以这里什么都不做，只把代理表读进 self._proxy106 备查（供 106 分支用）。
    """
    if not _PROXY_106_AUTO:
        return 0
    try:
        px = _load_106_proxies()
        if px:
            try:
                self._proxy106 = list(px)
            except Exception:
                pass
        return 0
    except Exception:
        return 0




def revive_106_accounts(store):
    """把 failed 里 last_error 是 gateway login rejected(106) 的号放回 pending。

    12-25 实测：106 是本机出口 IP 被亚服网关拉黑（同号走代理就过），
    12-25 凌晨那版把 106 当死号翻译成了「登录受限」→ 3900 多个号全进 failed。
    本机挂了代理（config/proxy_106.txt，_auto_game_proxy 自动挂）之后它们
    本来就能跑，所以开跑前自动放回待用。
    """
    try:
        accounts = getattr(store, 'accounts', None)
        if not accounts:
            return 0
        moved = 0
        for key, st in list(accounts.items()):
            try:
                if (st.get('bucket') or '') != 'failed':
                    continue
                le = st.get('last_error') or ''
                if 'gateway login rejected' in le or '网关拒登' in le:
                    _orig_mark(store, key, bucket='pending', last_error='')
                    moved += 1
            except Exception:
                continue
        if moved:
            try:
                store.save_now()
            except Exception:
                pass
        return moved
    except Exception:
        return 0




# ---------------------------------------------------------------- 7c) 老号优先（新号不许堵住签到号）
#
# 12-25 用户：待用里一堆新号（无 sdkUid）会 106，排在老号前面把 100 个 worker 全占了，
# 「已经跑出来的号」（有 sdkUid/roleId 的）在后面排不上 → 签到也停了。
# 这里给 runner 的取号加一层：优先从「老号池」（pending 里 sdkUid 非空）拿；
# 池空了自动重扫（用户把完成号转回待用后能马上被捡到）。
_orig_next_candidate = None


def _refresh_old_pool(self):
    try:
        old = []
        for k, st in self.store.all_states():
            try:
                if (st.get('bucket') or '') not in ('pending', 'unregistered'):
                    continue
                if not (st.get('sdkUid') or '').strip() and not (st.get('roleId') or '').strip():
                    continue
                old.append(k)
            except Exception:
                continue
        self._old_pool = old
        self._old_pool_ts = time.time()
        return old
    except Exception:
        return []


def _pick_old_first(self):
    """从老号池里挑一个没被占用/没被跳过的号，返回 (key, state) 或 None。"""
    if getattr(self, 'center', None) is not None:
        return None
    lock = getattr(self, '_lock', None)
    busy = getattr(self, '_busy_keys', None)
    skip = getattr(self, '_skip_keys', None)
    try:
        for _attempt in range(2):
            pool = getattr(self, '_old_pool', None)
            if not pool:
                ts = getattr(self, '_old_pool_ts', 0) or 0
                if time.time() - ts < 8:
                    return None
                pool = _refresh_old_pool(self)
                if not pool:
                    return None
            while True:
                with lock:
                    if not pool:
                        break
                    key = pool.pop(0)
                    if key in (busy or ()) or key in (skip or ()):
                        continue
                    st = self.store.get(key)
                    if not st or (st.get('bucket') or '') not in ('pending', 'unregistered'):
                        continue
                    busy.add(key)
                    return (key, st)
            # 池子扫完且这次没拿到 → 记一下时间，8 秒后再重扫，避免空转
            self._old_pool_ts = time.time()
        return None
    except Exception:
        return None


def _next_candidate_priority(self):
    try:
        got = _pick_old_first(self)
        if got is not None:
            return got
    except Exception:
        pass
    return _orig_next_candidate(self)




def _filter_pool_live(pool, keep_min=1):
    """把登录代理池里「连不到亚服网关」的条目一次性滤掉。

    12-26 001：用户勾了「启用代理」，池子是 160 条早期免费 socks5，实测现在只剩 3 条
    能连到亚服网关。100 个 worker 各拿一条死代理 → 每次 login 都要先等 SOCKS5 超时
    （20~40s）× 重试，账号一直「获取 token → 连接网关」循环、不报错也不结束，整台卡住。
    开跑前并行探一遍（缓存 60 秒的结果复用），只留能连到网关的；一条都没有就退回直连。
    """
    if not pool:
        return [], 0
    try:
        import sp_proxy
        host, port = 'login.elementagames.com', 443

        def _ok(px):
            try:
                c = sp_proxy.connect(px, host, port, timeout=5)
                try:
                    c.close()
                except Exception:
                    pass
                return True
            except Exception:
                return False

        from concurrent.futures import ThreadPoolExecutor
        n = min(32, len(pool))
        with ThreadPoolExecutor(max_workers=n) as ex:
            flags = list(ex.map(_ok, pool))
        live = [p for p, ok in zip(pool, flags) if ok]
        return live, len(pool) - len(live)
    except Exception:
        return list(pool), 0

def _lease_start(self, workers):
    pool = list(self.login_pool or [])
    if pool:
        # 1 IP 1 号：先把代理池压成「每个出口 IP 一条」，否则 worker[i] 按行轮询
        # 会拿到同一 IP 的不同端口（yfip.top 48 行只解析到 2 个 IP）
        try:
            import proxy_ips
            pool = proxy_ips.filter_one_per_ip(pool)
        except Exception:
            seen, ded = set(), []
            for p in pool:
                k = _pkey(p)
                if k in seen:
                    continue
                seen.add(k)
                ded.append(p)
            pool = ded
        # 12-26 001：勾「启用代理」时池子里大多是死代理 → worker 卡在 SOCKS 超时上，
        # 不报错也不结束。这里开跑前把连不上的剔掉；一条都不剩就退回直连
        # （直连 106 会走 proxy_106.txt 的 106 分支，照旧可用）。
        try:
            _live_pool, _dead_n = _filter_pool_live(pool)
            # 只有「确实探到活代理」才动手：一条都探不到 = 本机网络/探测异常，
            # 不能把整个池子清掉（否则会把可用的池子误伤，selftest 也是如此）。
            if _live_pool and _dead_n:
                pool = _live_pool
                _m = '登录代理池 %d 条里 %d 条连不上已剔除，保留 %d 条；勾「启用代理」的机器不会再卡在死代理上' % (
                    len(pool) + _dead_n, _dead_n, len(pool))
                _log('自检: ' + _m)
                try:
                    self.emit('log', ('runner', '自检', _m))
                except Exception:
                    pass
        except Exception:
            pass
        self.login_pool = pool
        if self.game_pool:
            try:
                import proxy_ips
                self.game_pool = proxy_ips.filter_one_per_ip(self.game_pool)
            except Exception:
                pass
    try:
        _BAD_106.clear()
    except Exception:
        pass
    try:
        _refresh_old_pool(self)
    except Exception:
        pass
    try:
        _n_px = _auto_game_proxy(self)
        if _n_px:
            if _n_px < 0:
                _m = '已开启「游戏走代理」：直连亚服网关会被拒(106)，必须走代理'
            else:
                _m = ('本机出口直连亚服网关会被拒(106)，已自动挂 %d 条验证过的代理（proxy_106.txt）' % _n_px)
            _log('自检: ' + _m)
            try:
                self.emit('log', ('runner', '自检', _m))
            except Exception:
                pass
    except Exception:
        pass
    # 用户明确要求：IP 不够不拦，超出的 worker 会分到重复代理（轮询 i % len），
    # 至少还能跑；这里只登记占用表，不改 workers。
    with _lease_lock:
        used = set()
        for i in range(max(0, int(workers))):
            if pool:
                used.add(_pkey(pool[i % len(pool)]))
        self._ip_lease = used
    # 开跑前自检：mainline_done 误标的号（等级空/<8）先改回 False，否则这些号
    # 跳过主线 → 等级 1 → 抽卡 2206 → 15 次重登循环 → 一个号卡 70 分钟，进度条不动；
    # 另外把上次强杀/停止残留在 running 的号放回 pending（否则永远不再被捡）。
    try:
        _n, _r = heal_mainline_flags(self.store)
        if _n or _r:
            _msg = '%d 个等级<8 的号改回重跑主线，%d 个残留运行号放回待用' % (_n, _r)
            _log('自检: ' + _msg)
            try:
                self.emit('log', ('runner', '自检', _msg))
            except Exception:
                pass
    except Exception:
        pass
    try:
        _rev = 0   # 12-27：106 直接进失败页，不再自动复活（要重试从界面转回待用）
        if _rev:
            _m3 = '%d 个上次被网关拒登(106)的号放回待用（那是本机出口 IP 被拉黑，不是死号）' % _rev
            _log('自检: ' + _m3)
            try:
                self.emit('log', ('runner', '自检', _m3))
            except Exception:
                pass
    except Exception:
        pass
    try:
        _dead = quarantine_dead_accounts(self.store)
        if _dead:
            _msg2 = '%d 个网关拒登/死号已移到失败账号（不再占着并发）' % _dead
            _log('自检: ' + _msg2)
            try:
                self.emit('log', ('runner', '自检', _msg2))
            except Exception:
                pass
    except Exception:
        pass
    return _orig_start(self, workers)


def _lease_rotate(self, current):
    pool = list(self.login_pool or [])
    if not pool:
        return current
    cur = _pkey(current)
    with _lease_lock:
        used = getattr(self, '_ip_lease', None)
        if used is None:
            used = set()
            self._ip_lease = used
        try:
            idx = pool.index(current)
        except ValueError:
            idx = -1
        n = len(pool)
        for step in range(1, n + 1):
            cand = pool[(idx + step) % n]
            if _pkey(cand) not in used:
                used.discard(cur)
                used.add(_pkey(cand))
                return cand
    # 池子里没有空闲的：留在当前这条（不抢别人的 IP）
    return current


# ---------------------------------------------------------------- 7) 共享 SSLContext（CA 只加载一次）
#
# 12-18 实测（100 并发 CPU 100% / 卡死）：
#   requests 每个「新连接」都会走 HTTPAdapter.cert_verify → urllib3 建 SSLContext →
#   load_verify_locations(certifi 240KB) 单次 1.6s CPU，而且 load_verify_locations 持 GIL。
#   单号要建 1 次登录连接 + 1 次游戏连接（走裸 socket 不走 requests）→ 每号 ~1.6s CPU。
#   100 线程并发：100 × 1.6s = 160s CPU 全在 GIL 上排队 → CPU 100%、界面卡死。
#   profile 里 load_verify_locations 占单号 4.5s 的 2.36s（一半以上）。
#   修法：进程级共享一个 SSLContext（CA 只 load 一次），并阻止 cert_verify 再把
#   ca_certs 塞给 urllib3（否则 urllib3 又 load 一次）。

_SHARED_SSL = None
_ssl_patched = False
_ssl_init_lock = threading.Lock()


def _shared_ssl_context():
    global _SHARED_SSL
    if _SHARED_SSL is not None:
        return _SHARED_SSL
    with _ssl_init_lock:
        if _SHARED_SSL is None:
            import ssl
            try:
                import certifi
                _SHARED_SSL = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                _SHARED_SSL = ssl.create_default_context()
    return _SHARED_SSL


def install_ssl_cache():
    """让所有 requests.Session 共用同一个 SSLContext（CA 只加载一次）。"""
    global _ssl_patched
    if _ssl_patched:
        return
    try:
        from requests.adapters import HTTPAdapter
    except Exception:
        return
    _orig_cert_verify = HTTPAdapter.cert_verify
    _orig_init_pool = HTTPAdapter.init_poolmanager

    def cert_verify(self, conn, url, verify, cert):
        if url.lower().startswith('https') and verify:
            conn.cert_reqs = 'CERT_REQUIRED'
            # 不给 conn.ca_certs 赋值：CA 已在共享 context 里，urllib3 不会再 load
            if cert:
                if isinstance(cert, tuple) and len(cert) == 2:
                    conn.cert_file, conn.key_file = cert[0], cert[1]
                else:
                    conn.cert_file = cert
            return
        return _orig_cert_verify(self, conn, url, verify, cert)

    def init_poolmanager(self, connections, maxsize, block=False, **kw):
        kw.setdefault('ssl_context', _shared_ssl_context())
        return _orig_init_pool(self, connections, maxsize, block, **kw)

    # 走代理时 requests 走 proxy_manager_for（ProxyManager / SOCKSProxyManager），
    # 它不经过 init_poolmanager → 没有共享 ssl_context → urllib3 每个新连接都
    # 调 load_default_certs() 重读 Windows 证书存储（~0.5s CPU，持 GIL）。
    # 系统代理（127.0.0.1:7890）一开，50 并发就被这条路径全卡死。
    _orig_proxy_manager = HTTPAdapter.proxy_manager_for

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs.setdefault('ssl_context', _shared_ssl_context())
        return _orig_proxy_manager(self, proxy, **proxy_kwargs)

    HTTPAdapter.cert_verify = cert_verify
    HTTPAdapter.init_poolmanager = init_poolmanager
    HTTPAdapter.proxy_manager_for = proxy_manager_for
    _ssl_patched = True


def install():
    sp_store._from_line = _from_line
    sp_store._bucket_of = _bucket_of
    sp_store.SilverAccountStore.mark = _mark
    sp_store.SilverAccountStore.import_records = _import_records
    sp_store.SilverAccountStore._write_all = _write_all_cached
    sp_store.SilverAccountStore.save_now = _save_now_serial
    # sn_login: 旧签名 get_tokens（3元组）+ 新签名 get_tokens_ex（4元组）
    sn_login.get_tokens = get_tokens_fast_fail
    if _orig_get_tokens_ex is not None:
        sn_login.get_tokens_ex = get_tokens_ex_fast_fail
    # sn_probe_msgid.Session._initialize 是 `from sn_login import get_tokens(_ex)` 的模块级引用
    sn_probe_msgid.get_tokens = get_tokens_fast_fail
    if hasattr(sn_probe_msgid, 'get_tokens_ex'):
        sn_probe_msgid.get_tokens_ex = get_tokens_ex_fast_fail
    sp_flow.login = login_fast_fail
    sp_flow.load_actions = load_actions_cached
    sp_runtime.SilverManagerRunner.start = _lease_start
    sp_runtime.SilverManagerRunner._rotate_login_proxy = _lease_rotate
    global _orig_next_candidate
    if _orig_next_candidate is None:
        _orig_next_candidate = sp_runtime.SilverManagerRunner._next_candidate
        sp_runtime.SilverManagerRunner._next_candidate = _next_candidate_priority
    install_ssl_cache()
    install_upload_machine()
    install_gacha_str_fix()
    install_retry_guard()


# ---------------------------------------------------------------- 8) 上传带机器号 + 原编号
#
# 协议 runtime 的 upload 走 sp_site.build_upload_params → send_upload，
# 参数只有 zh/mm/data/sl/day/gameid/acid/acmm —— 站点拿不到「哪台机器」「原 roleId」，
# 页面就只有一个 HMAC 串（zh），没法回本地账本查。
# 这里在 send_upload 外层补两个 query 参数：machine（机器号）、rid（roleId）。
# 站点 /api/upload 已支持读 machine / rid 并存库。

_upload_patched = False


def _upload_machine_tag():
    """本机机器号（统一 3 位数字）：环境变量 SILVER_MACHINE
    > config/gui_settings.json 的 machine（GUI 机器号框）> web/machine.txt。

    以前只读 machine.txt —— GUI 改了机器号、或者别的机子拷过来的 machine.txt 还是旧号时，
    上传就一直带旧号（011/013 的 machine.txt 是 003、GUI 里填的是 002/013，就是这个）。
    """
    def _norm(v):
        v = str(v or '').strip()
        if v.isdigit() and len(v) <= 3:
            return v.zfill(3)
        return v
    mid = _norm(os.environ.get('SILVER_MACHINE'))
    if mid:
        return mid
    root = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(root, 'config', 'gui_settings.json'), encoding='utf-8') as f:
            mid = _norm((json.load(f) or {}).get('machine'))
        if mid:
            return mid
    except Exception:
        pass
    try:
        with open(os.path.join(root, 'web', 'machine.txt'), encoding='utf-8') as f:
            return _norm(f.readline())
    except Exception:
        return ''


def install_upload_machine():
    """给 sp_site.build_upload_params 的返回值补 machine / rid 两个参数。

    build_upload_params(state) 内部把 roleId 做成 zh=site_id(roleId) 后就不留原文了，
    所以这里也在 build 阶段补：rid = roleId 原文，machine = 本机机器号。
    send_upload 的 dictcomp 只过滤 "_" 开头的键，所以 machine/rid 会原样进 query。
    """
    global _upload_patched
    if _upload_patched:
        return
    try:
        import sp_site
    except Exception:
        return
    _orig_build = getattr(sp_site, 'build_upload_params', None)
    if _orig_build is None:
        return

    def _my_tag():
        return _upload_machine_tag()

    def build_upload_params_with_ids(state):
        params = _orig_build(state)
        try:
            st = state or {}
            rid = str(st.get('roleId') or st.get('account') or '').strip()
            if rid:
                params['rid'] = rid
            mid = _my_tag()
            if mid:
                params['machine'] = mid
        except Exception:
            pass
        return params

    sp_site.build_upload_params = build_upload_params_with_ids

    # sp_site.ssl_context() 每次调用都重新 create_default_context(cafile=certifi)，
    # 本机实测一次要 ~5 秒（每次上传/查询都白等）；这里缓存成同一个 context，只建一次。
    _orig_ssl_ctx = getattr(sp_site, 'ssl_context', None)
    if _orig_ssl_ctx is not None and not getattr(_orig_ssl_ctx, '_cached_ctx', False):
        _ssl_ctx_lock = threading.Lock()
        _ssl_ctx_box = {}

        def ssl_context_cached(*a, **k):
            if 'ctx' not in _ssl_ctx_box:
                with _ssl_ctx_lock:
                    if 'ctx' not in _ssl_ctx_box:
                        _ssl_ctx_box['ctx'] = _orig_ssl_ctx(*a, **k)
            return _ssl_ctx_box['ctx']

        ssl_context_cached._cached_ctx = True
        sp_site.ssl_context = ssl_context_cached

    # 上传：网络抖动自动重试 + 持久队列（进程退出/重启也不丢号）+ 后台回传已完成账号
    _orig_send = getattr(sp_site, 'send_upload', None)
    if _orig_send is not None:
        global _UPLOAD_ORIG_SEND
        _UPLOAD_ORIG_SEND = _orig_send

        def _fallback_key():
            """API Key 兜底：环境变量 → config/gui_settings.json → 默认值。"""
            k = (os.environ.get('SILVER_UPLOAD_KEY') or '').strip()
            if k:
                return k
            try:
                cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'config', 'gui_settings.json')
                with open(cfg, encoding='utf-8') as f:
                    k = str((json.load(f) or {}).get('site_api_key') or '').strip()
                if k:
                    return k
            except Exception:
                pass
            return 'sk_46772773ec59885167dfe115'   # 朋友服务器（43.129.236.113）的 api_key

        def send_upload_retry(endpoint, params, api_key=None):
            """上传入口：先入持久队列 → 立即尝试 3 次（1/2s 退避）→ 仍失败交给后台队列线程继续重试。

            - 成功 / 服务器明确 sb| 拒收（单UP、无五星、api_key 无效、缺少参数）→ 队列标记 done；
            - 网络异常 / 5xx / 未确认 → 保留 pending，后台线程按 4s→8s→...→300s 退避一直重试；
            - 明确拒收返回 confirmed=True（带 rejected=True），避免 worker 无限重试同一个号。
            """
            if not (api_key or '').strip():
                api_key = _fallback_key()
            _key = ''
            try:
                _key = str((params or {}).get('rid') or (params or {}).get('zh') or '').strip()
            except Exception:
                _key = ''
            if _key:
                _up_enqueue(_key, endpoint, params, api_key)
            last = None
            waits = (1.0, 2.0)
            for attempt in range(3):
                try:
                    res = _orig_send(endpoint, params, api_key)
                except Exception as e:
                    last = {'confirmed': False, 'http': 0, 'error': str(e)[:120]}
                    if attempt < 2:
                        time.sleep(waits[attempt] + random.random() * 0.5)
                    continue
                try:
                    if res.get('confirmed'):
                        if _key:
                            _up_mark(_key, 'done', 'ok ' + str(res.get('response_code') or res.get('site_code') or '')[:60])
                        return res
                except Exception:
                    pass
                last = res
                if _up_terminal(res):
                    if _key:
                        _up_mark(_key, 'done', 'rejected ' + _up_text(res)[:80])
                    try:
                        res = dict(res)
                        res['confirmed'] = True
                        res['rejected'] = True
                        if not res.get('error'):
                            res['error'] = None
                    except Exception:
                        pass
                    return res
                if attempt < 2:
                    time.sleep(waits[attempt] + random.random() * 0.5)
            if _key and last is not None:
                _up_defer(_key, _up_text(last)[:100] or 'unconfirmed')
            return last if last is not None else {'confirmed': False, 'error': '上传失败'}

        sp_site.send_upload = send_upload_retry
        try:
            _up_start_workers()
        except Exception:
            pass

    _upload_patched = True


# ---------------------------------------------------------------- 8a) 上传队列 + 已完成账号回传
#
# 12-23：上传必须成功（网络抖动不能丢号），并且把 accounts/完成账号.txt 里已完成的账号补传一遍。
# 队列文件 accounts/_upload_queue.db（sqlite，WAL）：
#   uploads(key, endpoint, params, api_key, status, tries, next_ts, created, updated, note)
# key = rid（roleId）。worker 上传前先入队；成功/服务器明确拒收 → done；网络失败 → pending 后台重试。
_UPLOAD_ORIG_SEND = None
_UP_LOCK = threading.Lock()
_UP_WORKERS_STARTED = False
_UP_WORKER_COUNT = 6          # 后台重试/回传并发（约 0.4s/次 → 约 10~12 次/秒）
_UP_STOP = threading.Event()


def _up_root():
    return os.path.dirname(os.path.abspath(__file__))


def _up_db():
    import sqlite3
    d = os.path.join(_up_root(), 'accounts')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    c = sqlite3.connect(os.path.join(d, '_upload_queue.db'), timeout=30)
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('PRAGMA synchronous=NORMAL')
        c.execute("""CREATE TABLE IF NOT EXISTS uploads(
            key TEXT PRIMARY KEY, endpoint TEXT, params TEXT, api_key TEXT,
            status TEXT DEFAULT 'pending', tries INTEGER DEFAULT 0,
            next_ts REAL DEFAULT 0, created REAL, updated REAL, note TEXT)""")
    except Exception:
        pass
    return c


def _up_enqueue(key, endpoint, params, api_key):
    try:
        clean = {}
        for k, v in (params or {}).items():
            clean[str(k)] = '' if v is None else str(v)
        now = time.time()
        with _UP_LOCK:
            c = _up_db()
            try:
                c.execute("INSERT OR IGNORE INTO uploads(key,endpoint,params,api_key,status,tries,next_ts,created,updated,note) "
                          "VALUES(?,?,?,?, 'pending', 0, ?, ?, ?, '')",
                          (str(key), str(endpoint), json.dumps(clean, ensure_ascii=False),
                           str(api_key or ''), now, now, now))
                c.commit()
            finally:
                c.close()
        return True
    except Exception:
        return False


def _up_mark(key, status, note=''):
    try:
        with _UP_LOCK:
            c = _up_db()
            try:
                c.execute("UPDATE uploads SET status=?, note=?, updated=? WHERE key=?",
                          (status, str(note or '')[:200], time.time(), str(key)))
                c.commit()
            finally:
                c.close()
    except Exception:
        pass


def _up_defer(key, note=''):
    try:
        with _UP_LOCK:
            c = _up_db()
            try:
                row = c.execute("SELECT tries FROM uploads WHERE key=?", (str(key),)).fetchone()
                tries = int(row[0]) if row else 0
                wait = min(300.0, 4.0 * (2 ** min(tries, 6)))
                c.execute("UPDATE uploads SET status='pending', tries=?, next_ts=?, updated=?, note=? WHERE key=?",
                          (tries + 1, time.time() + wait, time.time(), str(note or '')[:200], str(key)))
                c.commit()
            finally:
                c.close()
    except Exception:
        pass


def _up_text(res):
    try:
        return ' '.join(str(res.get(k) or '') for k in ('response_code', 'error', 'text', 'raw'))
    except Exception:
        return ''


def _up_terminal(res):
    """服务器明确拒收（终态，不再重试）；'sb|服务器写入失败' 之类不算终态会继续重试。"""
    t = _up_text(res)
    for kw in ('单UP', '无五星', 'api_key 无效', '缺少', '已拒绝上传', '未上传'):
        if kw in t:
            return True
    return False


def _up_worker_loop(idx):
    while not _UP_STOP.is_set():
        row = None
        try:
            if _UPLOAD_ORIG_SEND is None:
                time.sleep(1.0)
                continue
            now = time.time()
            with _UP_LOCK:
                c = _up_db()
                try:
                    row = c.execute("SELECT key, endpoint, params, api_key FROM uploads "
                                    "WHERE status='pending' AND next_ts<=? ORDER BY next_ts LIMIT 1",
                                    (now,)).fetchone()
                    if row:
                        c.execute("UPDATE uploads SET status='sending', updated=? WHERE key=? AND status='pending'",
                                  (now, row[0]))
                        c.commit()
                finally:
                    c.close()
            if not row:
                time.sleep(1.5 + 0.1 * idx)
                continue
            key, endpoint, params_json, api_key = row
            try:
                params = json.loads(params_json)
            except Exception:
                params = None
            if not params:
                _up_mark(key, 'done', 'bad_params')
                continue
            # 重试/补传的旧队列行可能存着旧机器号 → 发之前按当前机器号刷新
            try:
                _mid = _upload_machine_tag()
                if _mid:
                    params['machine'] = _mid
            except Exception:
                pass
            try:
                res = _UPLOAD_ORIG_SEND(endpoint, params, api_key)
            except Exception as e:
                _up_defer(key, '%s: %s' % (type(e).__name__, str(e)[:80]))
                continue
            try:
                ok = bool(res.get('confirmed'))
            except Exception:
                ok = False
            if ok:
                _up_mark(key, 'done', 'ok ' + str(res.get('response_code') or res.get('site_code') or '')[:60])
            elif _up_terminal(res):
                _up_mark(key, 'done', 'rejected ' + _up_text(res)[:80])
            else:
                _up_defer(key, _up_text(res)[:100] or 'unconfirmed')
            time.sleep(0.08)
        except Exception:
            time.sleep(2.0)


def _up_config():
    url = (os.environ.get('SILVER_UPLOAD_URL') or '').strip()
    key = (os.environ.get('SILVER_UPLOAD_KEY') or '').strip()
    enabled = False
    try:
        with open(os.path.join(_up_root(), 'config', 'gui_settings.json'), encoding='utf-8') as f:
            cfg = json.load(f) or {}
        if not url:
            url = str(cfg.get('upload_url') or '').strip()
        if not key:
            key = str(cfg.get('site_api_key') or '').strip()
        enabled = bool(cfg.get('upload_enabled'))
    except Exception:
        pass
    if not url:
        url = 'http://43.129.236.113/api/upload'
    if not key:
        key = 'sk_46772773ec59885167dfe115'
    return url, key, enabled


def _up_backfill_once():
    """扫描 accounts/完成账号.txt，把 complete 且未入队的账号全部入队补传。"""
    try:
        import sp_site
    except Exception:
        return 0
    url, key, enabled = _up_config()
    if not enabled and os.environ.get('SILVER_FORCE_BACKFILL') != '1':
        return 0
    path = os.path.join(_up_root(), 'accounts', '完成账号.txt')
    if not os.path.isfile(path):
        return 0
    with _UP_LOCK:
        c = _up_db()
        try:
            known = set(r[0] for r in c.execute('SELECT key FROM uploads'))
        finally:
            c.close()
    rows = []
    scanned = 0
    skipped = 0
    now = time.time()
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.rstrip('\r\n')
            if not line:
                continue
            scanned += 1
            parts = line.split('\t')
            if len(parts) < 23 or parts[9] != 'complete':
                continue
            mail = parts[0].strip()
            pw = parts[1].strip()
            rid = parts[3].strip()
            combo = parts[4].strip()
            mpw = parts[10].strip()
            if not (mail and pw and rid and combo):
                continue
            if rid in known:
                skipped += 1
                continue
            state = {'mail': mail, 'password': pw, 'mail_password': mpw,
                     'roleId': rid, 'combination': combo, 'level': parts[5]}
            try:
                state['resources'] = json.loads(parts[6]) if parts[6] else {}
            except Exception:
                state['resources'] = {}
            try:
                state['statistics'] = json.loads(parts[22]) if parts[22] else {}
            except Exception:
                state['statistics'] = {}
            try:
                params = sp_site.build_upload_params(state)
            except Exception:
                continue
            clean = {}
            for k2, v2 in params.items():
                clean[str(k2)] = '' if v2 is None else str(v2)
            rows.append((rid, url, json.dumps(clean, ensure_ascii=False), key, now, now, now))
            known.add(rid)
    if rows:
        with _UP_LOCK:
            c = _up_db()
            try:
                c.executemany("INSERT OR IGNORE INTO uploads(key,endpoint,params,api_key,status,tries,next_ts,created,updated,note) "
                              "VALUES(?,?,?,?, 'pending', 0, ?, ?, ?, '')", rows)
                c.commit()
            finally:
                c.close()
    _log('[sp_compat] 完成账号回传: 扫描 %d 行, 已在队列 %d, 新入队 %d' % (scanned, skipped, len(rows)))
    return len(rows)


def _up_backfill_loop():
    time.sleep(8)
    while not _UP_STOP.is_set():
        try:
            _up_backfill_once()
        except Exception as e:
            _log('[sp_compat] 回传扫描异常: %s' % str(e)[:120])
        for _ in range(600):
            if _UP_STOP.is_set():
                return
            time.sleep(1)


def _up_start_workers():
    global _UP_WORKERS_STARTED
    if _UP_WORKERS_STARTED:
        return
    _UP_WORKERS_STARTED = True
    try:
        with _UP_LOCK:
            c = _up_db()
            try:
                c.execute("UPDATE uploads SET status='pending' WHERE status='sending'")
                c.commit()
            finally:
                c.close()
    except Exception:
        pass
    for i in range(_UP_WORKER_COUNT):
        t = threading.Thread(target=_up_worker_loop, args=(i,), name='up-worker-%d' % i, daemon=True)
        t.start()
    if os.environ.get('SILVER_NO_BACKFILL') != '1':
        t = threading.Thread(target=_up_backfill_loop, name='up-backfill', daemon=True)
        t.start()


# ---------------------------------------------------------------- 8b) 抽卡错误码 int → str
#
# 12-18 实测（朋友 sp_pace.py 已定位）：sp_gacha.run_gacha 在 open_shop(s, 4) 失败时
# 会把服务端错误码（int，如 2704/2206）写进 stats['exchange_failed_code']；
# sp_flow 的收尾重试分支对它做 `[None:80]` 切片 →
#   TypeError: 'int' object is not subscriptable
# 账号立刻 pending，抽完 50 抽却永远跑不到完成，每小时上千个号卡在这。
# 修法：包一层 run_gacha，把这三个字段统一转成 str。


def install_gacha_str_fix():
    try:
        import sp_gacha
    except Exception:
        return
    orig = getattr(sp_gacha, 'run_gacha', None)
    if orig is None or getattr(orig, '_str_fixed', False):
        return

    def run_gacha_safe(*a, **k):
        stats = orig(*a, **k)
        if isinstance(stats, dict):
            for key in ('exchange_failed_code', 'shop_error', 'error'):
                v = stats.get(key)
                if v is not None and not isinstance(v, str):
                    stats[key] = str(v)
        return stats

    run_gacha_safe._str_fixed = True
    run_gacha_safe.__wrapped__ = orig
    sp_gacha.run_gacha = run_gacha_safe


# ---------------------------------------------------------------- 9) 兑换码 / 邮件
# 无限 relogin 循环 → 「续期」卡死
#
# 作者的 run_flow 里有两个死循环（没有次数上限，只判 stop_event）：
#   _redeem_with_relogin(code):  redeem(s, code) 抛 FlowError → 打一行
#       「兑换码 X 异常(返回错误码 6603) → 重新登录并重进世界再试（第 N 次）」
#       → _relogin_world() → 再调 redeem，N 无限涨
#   _claim_mail_with_relogin():  claim_mail(s, observe) 抛 FlowError 同样循环
#
# 兑换码过期/活动结束（6603）时，服务端会一直回 6603，这个号就永远在
# 「续期 → 登录 → 重进世界 → 兑换码异常 → 续期」转圈，worker 被永久占死。
# 兑换码在流程里是最前面的一步（13158），后面还有邮件/签到/抽卡/主线 ——
# 所以**不能把号判死**，只能把「这个码」放弃掉，继续往下跑。
#
# 修法：给 sp_flow.redeem 包一层「软跳过」：
#   · 连续失败 < REDEEM_MAX_FAIL：照旧抛 FlowError，保留作者原来的重登重试
#   · 连续失败 >= REDEEM_MAX_FAIL：**吞掉异常，返回 'used'** ——
#     run_flow 外层只看 `_code_state == 'ok'` 来选进度文案，
#     'used' 会被打成「已使用(6605) 视为成功」然后**继续往下走**（邮件/签到/抽卡）。
#     这样账号照常跑完、抽卡照照、主线照做，只是这一个码不再重试。
#   · 同一线程计数（不按时间过期！）：之前踩过坑 —— 120 秒 TTL 在重试间隔
#     中位数 67s / p90 292s 下会把计数清零，熔断永远触发不了。
#     换号时靠 "成功一次就清零"（_retry_clear）来复位。
# claim_mail 同理（邮件领取失败不该把号判死）。

REDEEM_MAX_FAIL = 3
_RETRY_TTL = 0.0        # 0 = 不按时间过期；只在成功时清零

# 全局死码表：同一个码如果在**不同线程（=不同号）**上都失败（≥REDEEM_CODE_DEAD 个号），
# 判定这个码在服务端已失效/过期（例如今天的 SILVERPALACE1214 全返 6603）——
# 之后所有号都不再发这个码，直接跳过，省掉每个号 ~2 分钟的「续期 → 6603 → 续期」。
# 用「不同线程数」而不是「失败次数」：单个号偶发超时不会把好码判死。
REDEEM_CODE_DEAD = 2
_code_dead = set()
_code_fail = {}          # code -> set(thread ident)
_code_lock = threading.Lock()


_retry_tls = threading.local()


def _retry_hit(kind):
    """记一次失败，返回该 kind 连续失败的次数（TTL<=0 时永不按时间清零）。"""
    d = getattr(_retry_tls, 'hits', None)
    if d is None:
        d = {}
        try:
            _retry_tls.hits = d
        except Exception:
            pass
    now = time.time()
    n, t0 = d.get(kind, (0, 0.0))
    if _RETRY_TTL > 0 and now - t0 > _RETRY_TTL:
        n = 0
    n += 1
    d[kind] = (n, now)
    return n


def _retry_clear(kind):
    try:
        d = getattr(_retry_tls, 'hits', None)
        if d is not None:
            d.pop(kind, None)
    except Exception:
        pass


def _mark_code_fail(code):
    """全局记录：哪个线程（=哪个号）在这个码上失败过。不同号都失败 → 判死。"""
    try:
        me = threading.get_ident()
        with _code_lock:
            s = _code_fail.setdefault(code, set())
            s.add(me)
            if len(s) >= REDEEM_CODE_DEAD and code not in _code_dead:
                _code_dead.add(code)
                print('[sp_compat] 兑换码 %s 在 %d 个不同号上都失败，判为失效，'
                      '后续全部跳过' % (code, len(s)), flush=True)
    except Exception:
        pass


def _mark_code_ok(code):
    """这个码在某次成功 → 说明它没死，把失败记录清掉。"""
    try:
        with _code_lock:
            _code_fail.pop(code, None)
            _code_dead.discard(code)
    except Exception:
        pass


def _code_is_dead(code):
    try:
        with _code_lock:
            return code in _code_dead
    except Exception:
        return False


def _wrap_redeem(orig):
    """兑换码：连续失败 N 次（或全局判死）就吞掉，返回 'used'，让流程继续往下跑。

    不判死账号 —— 兑换码是 run_flow 的第一步，后面还有邮件/签到/抽卡/主线。
    """
    def wrapped(*a, **kw):
        code = a[1] if len(a) > 1 else kw.get('code', '')
        if code and _code_is_dead(code):
            return 'used'          # 死码：直接跳过，不再发请求
        try:
            r = orig(*a, **kw)
        except sp_flow.FlowError as e:
            if code:
                _mark_code_fail(code)
            n = _retry_hit('redeem')
            if n >= REDEEM_MAX_FAIL or (code and _code_is_dead(code)):
                _retry_clear('redeem')
                print('[sp_compat] 兑换码 %s 连续 %d 次失败(%s)，跳过继续跑' %
                      (code, n, str(e)[:80]), flush=True)
                return 'used'
            raise
        except Exception:
            _retry_clear('redeem')
            raise
        _retry_clear('redeem')
        if code:
            _mark_code_ok(code)
        return r
    return wrapped


def _wrap_claim_mail(orig):
    """邮件领取：连续失败 N 次就返回空列表，不打死账号。"""
    def wrapped(*a, **kw):
        try:
            r = orig(*a, **kw)
        except sp_flow.FlowError as e:
            n = _retry_hit('claim_mail')
            if n >= REDEEM_MAX_FAIL:
                _retry_clear('claim_mail')
                print('[sp_compat] 邮件领取连续 %d 次失败(%s)，跳过继续跑' %
                      (n, str(e)[:80]), flush=True)
                return []
            raise
        except Exception:
            _retry_clear('claim_mail')
            raise
        _retry_clear('claim_mail')
        return r
    return wrapped


def install_retry_guard():
    """给 sp_flow.redeem / claim_mail 加「跳过」熔断（不判死账号）。"""
    try:
        _orig_redeem = getattr(sp_flow, 'redeem', None)
        if _orig_redeem is not None and not getattr(_orig_redeem, '_guarded', False):
            _w = _wrap_redeem(_orig_redeem)
            _w._guarded = True
            sp_flow.redeem = _w
    except Exception:
        pass
    try:
        _orig_claim = getattr(sp_flow, 'claim_mail', None)
        if _orig_claim is not None and not getattr(_orig_claim, '_guarded', False):
            _w2 = _wrap_claim_mail(_orig_claim)
            _w2._guarded = True
            sp_flow.claim_mail = _w2
    except Exception:
        pass


install()


# ---------------------------------------------------------------- 12) 主线 10303 返回 1201 兼容
# 2026-12 服务端对部分 confirm_story_event（如 eid=10010100，主线 idx=583）回 code=1201，
# 老的 sp_flow.run_flow 判定 `if code not in (0,1202,1203): raise FlowError` 把它当致命错误，
# 每个号跑到主线 200/436 就被踢回 pending。
# 这里不改 core/sp_flow.pyc：import 时把 run_flow 字节码里的常量元组 (0,1202,1203)
# 换成 (0,1201,1202,1203)，逻辑分支一行不动（1201 只放行，不写入 confirmed）。
def _patch_run_flow_1201():
    try:
        fn = getattr(sp_flow, 'run_flow', None)
        if fn is None:
            return
        code = getattr(fn, '__code__', None)
        if code is None or getattr(fn, '_allow_1201', False):
            return

        def fix(c):
            consts = []
            hit = False
            for k in c.co_consts:
                if hasattr(k, 'co_consts'):
                    consts.append(fix(k))
                else:
                    consts.append(k)
            for i, k in enumerate(consts):
                if isinstance(k, tuple) and len(k) == 3 and k == (0, 1202, 1203):
                    consts[i] = (0, 1201, 1202, 1203)
                    hit = True
            return c.replace(co_consts=tuple(consts)) if hit else c

        new_code = fix(code)
        if new_code is not code:
            import types as _types
            new_fn = _types.FunctionType(new_code, fn.__globals__, fn.__name__,
                                         fn.__defaults__, fn.__closure__)
            new_fn.__kwdefaults__ = getattr(fn, '__kwdefaults__', None)
            new_fn._allow_1201 = True
            sp_flow.run_flow = new_fn
            try:
                if getattr(sp_runtime, 'run_flow', None) is fn:
                    sp_runtime.run_flow = new_fn
            except Exception:
                pass
            print('[sp_compat] run_flow: 10303 容忍 1201 已启用（主线 200/436 修复）', flush=True)
        else:
            fn._allow_1201 = True
    except Exception as _e:
        try:
            print('[sp_compat] _patch_run_flow_1201 失败:', _e, flush=True)
        except Exception:
            pass


_patch_run_flow_1201()
