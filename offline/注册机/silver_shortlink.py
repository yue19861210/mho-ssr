# -*- coding: utf-8 -*-
"""silver_shortlink.py —— 自建短链服务（本地 8900 + cloudflared 隧道 s.heliwang.asia）

原理（moy.kr 那种）：
    s.heliwang.asia/        → 302 到默认长网址
    s.heliwang.asia/<短码>  → 302 到指定网址（短码 → 网址 存在 silver_links.json）

用法：
    python silver_shortlink.py                # 启动（127.0.0.1:8900）
    浏览器管理台: https://s.heliwang.asia/admin?token=silver-link-admin-2026
    接口: POST /api/link  {"url":"https://..."}  Header: X-Admin-Token: <管理密码>
"""
import argparse
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "silver_links.json")
ADMIN_TOKEN = "silver-link-admin-2026"
DEFAULT_URL = "https://yue19861210.github.io/mho-ssr/hub/silver-city/"
_LOCK = threading.Lock()
_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def load():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("default", DEFAULT_URL)
            d.setdefault("links", {})
            return d
    except Exception:
        pass
    return {"default": DEFAULT_URL, "links": {}}


def save(d):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_FILE)


def clean_url(u):
    u = str(u or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return None
    return u


def new_code(d, n=5):
    import secrets
    chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    for _ in range(20):
        c = "".join(secrets.choice(chars) for _ in range(n))
        if c not in d["links"]:
            return c
    return ""


ADMIN_CSS = """
body{margin:0;padding:24px;background:#0f1720;color:#e6edf5;font-family:"Microsoft YaHei",system-ui,sans-serif}
.box{max-width:640px;margin:0 auto}
h1{font-size:18px;margin:0 0 14px}
input{box-sizing:border-box;padding:9px;border-radius:8px;border:1px solid #2b3644;background:#161f2b;color:#e6edf5;font-size:14px}
button{padding:9px 16px;border-radius:8px;border:0;background:#3b82f6;color:#fff;font-size:14px;cursor:pointer}
table{width:100%;border-collapse:collapse;margin-top:14px;font-size:13px}
td,th{border-bottom:1px solid #2b3644;padding:6px;text-align:left;word-break:break-all}
a{color:#7cb7ff}
.small{color:#8fa3b8;font-size:12px}
"""


def admin_html(d, base):
    import html as _html
    rows = []
    for code in sorted(d["links"]):
        url = d["links"][code]
        eurl = _html.escape(url, quote=True)
        rows.append(
            "<tr><td><a href='/%s'>%s</a></td><td>%s</td>"
            "<td><form method='post' action='/admin/del' style='display:inline'>"
            "<input type='hidden' name='token' value='%s'><input type='hidden' name='code' value='%s'>"
            "<button>删</button></form></td></tr>"
            % (code, code, eurl, ADMIN_TOKEN, code))
    return (
        "<!doctype html><html lang=zh-CN><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>短链管理</title><style>%s</style></head><body><div class=box>"
        "<h1>短链管理（%s）</h1>"
        "<p class=small>默认跳转：<a href='%s'>%s</a></p>"
        "<form method='post' action='/admin/add'>"
        "<input type=hidden name=token value='%s'>"
        "短码 <input name=code size=10 placeholder='留空随机'> "
        "网址 <input name=url size=46 placeholder='https://...' required> "
        "<button>添加</button></form>"
        "<table><tr><th>短链</th><th>目标</th><th></th></tr>%s</table>"
        "</div></body></html>"
        % (ADMIN_CSS, _html.escape(base), _html.escape(d.get("default", ""), quote=True),
           _html.escape(d.get("default", "")),
           ADMIN_TOKEN, "".join(rows) or "<tr><td>还没有</td><td></td><td></td></tr>"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body, ctype="text/html; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _redirect(self, url):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        base = "https://" + (self.headers.get("Host") or "s.heliwang.asia")
        if path in ("/favicon.ico",):
            return self._send(204, "")
        with _LOCK:
            d = load()
        if path == "/":
            return self._redirect(d.get("default") or DEFAULT_URL)
        if path == "/admin":
            q = self.path.split("?", 1)[1] if "?" in self.path else ""
            tok = ""
            for part in q.split("&"):
                if part.startswith("token="):
                    tok = part.split("=", 1)[1]
            if not tok or tok != ADMIN_TOKEN:
                return self._send(404, "not found", "text/plain; charset=utf-8")
            return self._send(200, admin_html(d, base))
        if path == "/api/list":
            if (self.headers.get("X-Admin-Token") or "") != ADMIN_TOKEN:
                return self._send(401, json.dumps({"ok": False, "error": "需要管理密码"}),
                                  "application/json; charset=utf-8")
            items = [{"code": k, "short": base + "/" + k, "url": v}
                     for k, v in sorted(d["links"].items())]
            return self._send(200, json.dumps({"ok": True, "count": len(items), "items": items},
                                              ensure_ascii=False), "application/json; charset=utf-8")
        code = path.lstrip("/")
        if _CODE_RE.match(code) and code in d["links"]:
            return self._redirect(d["links"][code])
        return self._send(404, "404 not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        ctype = self.headers.get("Content-Type") or ""
        is_admin = (self.headers.get("X-Admin-Token") or "") == ADMIN_TOKEN
        data = {}
        if ctype.startswith("application/json"):
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                return self._send(400, json.dumps({"ok": False, "error": "bad json"}),
                                  "application/json; charset=utf-8")
            is_admin = is_admin or data.get("token") == ADMIN_TOKEN
        elif path.startswith("/admin/"):
            import urllib.parse
            q = dict(urllib.parse.parse_qsl(body.decode("utf-8", "ignore")))
            data = q
            is_admin = is_admin or q.get("token") == ADMIN_TOKEN
        if not is_admin:
            return self._send(401, json.dumps({"ok": False, "error": "需要管理密码"}),
                              "application/json; charset=utf-8")

        with _LOCK:
            d = load()
            if path in ("/api/link", "/admin/add"):
                url = clean_url(data.get("url"))
                if not url:
                    return self._send(400, json.dumps({"ok": False, "error": "网址必须以 http:// 或 https:// 开头"},
                                                      ensure_ascii=False), "application/json; charset=utf-8")
                code = str(data.get("code") or "").strip()
                if code:
                    if not _CODE_RE.match(code):
                        return self._send(400, json.dumps({"ok": False, "error": "短码只能是字母数字"}, ensure_ascii=False),
                                          "application/json; charset=utf-8")
                    if code in d["links"]:
                        return self._send(409, json.dumps({"ok": False, "error": "短码已被占用"}, ensure_ascii=False),
                                          "application/json; charset=utf-8")
                else:
                    code = new_code(d)
                d["links"][code] = url
                save(d)
                base = "https://" + (self.headers.get("Host") or "s.heliwang.asia")
                if path == "/admin/add":
                    return self._send(303, "", "text/html; charset=utf-8",
                                      {"Location": "/admin?token=" + ADMIN_TOKEN})
                return self._send(200, json.dumps({"ok": True, "code": code, "short": base + "/" + code,
                                                   "url": url}, ensure_ascii=False),
                                  "application/json; charset=utf-8")
            if path in ("/admin/del", "/api/del"):
                code = str(data.get("code") or "").strip()
                if code in d["links"]:
                    d["links"].pop(code, None)
                    save(d)
                if path == "/admin/del":
                    return self._send(303, "", "text/html; charset=utf-8",
                                      {"Location": "/admin?token=" + ADMIN_TOKEN})
                return self._send(200, json.dumps({"ok": True}, ensure_ascii=False),
                                  "application/json; charset=utf-8")
        return self._send(404, "not found", "text/plain; charset=utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8900)
    a = ap.parse_args()
    with _LOCK:
        d = load()
        if not os.path.exists(DATA_FILE):
            save(d)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("短链服务: http://%s:%d/  （管理台 /admin?token=%s）" % (a.host, a.port, ADMIN_TOKEN),
          flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
