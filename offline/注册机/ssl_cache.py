# -*- coding: utf-8 -*-
"""共享 SSLContext 补丁（给注册机用，独立不依赖 SilverOffline）。

问题：requests.get / requests.post 每次新建连接都会重新加载 240KB 的 CA 证书
（urllib3 在每次建连时 load_verify_locations），约 1.6 秒 CPU 且持有 GIL。
注册机注册一个号要发 4~5 次 HTTPS 请求 → 每个号白烧 8 秒 CPU，还把离线协议
100 线程的 GIL 抢光，CPU 100% 反复横跳。

修法：进程级只建一个 ssl.SSLContext，注入到 HTTPAdapter 的 poolmanager；
cert_verify 不再把 ca_certs 传给 urllib3（否则又会 load 一次）。

用法：在 silver_autoreg.py 顶部 `import ssl_cache` 即可（导入即生效）。
"""
import ssl

_SHARED = None
_PATCHED = False


def shared_context():
    global _SHARED
    if _SHARED is None:
        try:
            import certifi
            _SHARED = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _SHARED = ssl.create_default_context()
    return _SHARED


def install():
    global _PATCHED
    if _PATCHED:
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
        kw.setdefault('ssl_context', shared_context())
        return _orig_init_pool(self, connections, maxsize, block, **kw)

    HTTPAdapter.cert_verify = cert_verify
    HTTPAdapter.init_poolmanager = init_poolmanager
    _PATCHED = True


install()
