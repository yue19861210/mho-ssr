# -*- coding: utf-8 -*-
"""silver_creds.py —— 自选账号凭据（邮箱 / 游戏密码 / 邮箱密码）加密存储

网页 data.js 是公开的，绝不能放明文邮箱密码。所以凭据单独存：
    hub/silver-city/creds_<机器号>.enc
内容 = AES-256-GCM 密文，密钥由口令经 PBKDF2-HMAC-SHA256（21 万轮）派生。
口令存在本机 web/creds_key.txt（单行），**不要提交、不要外传**；
换机器要提取，把同一个 creds_key.txt 拷过去即可。

格式（JSON）：
    {"v":1,"kdf":"pbkdf2-sha256","iter":210000,"salt":b64,"nonce":b64,"ct":b64}
明文映射：{"<roleId>": ["mail", "game_password", "mail_password"], ...}
"""
import base64
import hashlib
import json
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(HERE, "creds_key.txt")
CACHE_FILE = os.path.join(HERE, "silver_data", "silver_creds.json")
ITER = 210000


def _b64e(b):
    return base64.b64encode(b).decode("ascii")


def _b64d(s):
    return base64.b64decode(s.encode("ascii"))


def _derive(passphrase, salt):
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, ITER, 32)


def encrypt_map(mapping, passphrase):
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive(passphrase, salt)
    pt = json.dumps(mapping, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, pt, None)
    blob = {"v": 1, "kdf": "pbkdf2-sha256", "iter": ITER,
            "kid": key_id(passphrase),
            "salt": _b64e(salt), "nonce": _b64e(nonce), "ct": _b64e(ct)}
    return json.dumps(blob, separators=(",", ":"))


def key_id(passphrase=None):
    """口令指纹（前 16 位）：用来判断两台机器的 creds_key.txt 是不是同一把钥匙。"""
    p = passphrase or get_passphrase(create=False)
    if not p:
        return ""
    return hashlib.sha256(p.encode("utf-8")).hexdigest()[:16]


def decrypt_map(text, passphrase):
    blob = json.loads(text)
    if not isinstance(blob, dict) or "ct" not in blob:
        raise ValueError("不是有效的凭据文件")
    salt = _b64d(blob["salt"])
    nonce = _b64d(blob["nonce"])
    ct = _b64d(blob["ct"])
    key = _derive(passphrase, salt)
    pt = AESGCM(key).decrypt(nonce, ct, None)
    return json.loads(pt.decode("utf-8"))


def get_passphrase(create=False):
    """口令：环境变量 SILVER_CREDS_KEY > web/creds_key.txt；create=True 时没有就生成一个。"""
    env = (os.environ.get("SILVER_CREDS_KEY") or "").strip()
    if env:
        return env
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            k = f.readline().strip()
        if k:
            return k
    except Exception:
        pass
    if not create:
        return ""
    k = secrets.token_urlsafe(24)
    try:
        with open(KEY_FILE, "w", encoding="utf-8") as f:
            f.write(k + "\n")
    except Exception:
        return ""
    return k


def load_cache():
    """本机明文缓存（silver_data/silver_creds.json）：{roleId: [mail, pw, mailpw]}"""
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_cache(mapping):
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(mapping, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def parse_mm(mm):
    """上传 URL 的 mm = 邮箱_游戏密码_邮箱密码（邮箱里可能有 @ 和 . ，按第一个 _ 和最后一个 _ 切）。"""
    s = (mm or "").strip()
    if not s or "_" not in s:
        return None
    parts = s.split("_")
    if len(parts) < 2:
        return None
    mail = parts[0].strip()
    if "@" not in mail:
        return None
    if len(parts) == 2:
        return [mail, parts[1].strip(), ""]
    return [mail, parts[1].strip(), "_".join(parts[2:]).strip()]


REMOTE_PATH = "hub/silver-city/creds.enc"


def fetch_remote(gp, repo, token, fresh=False, fast=False):
    """读远端 creds.enc → {roleId: [mail, pw, mailpw]}。

    文件不存在 → {}（还没人推过凭据）；
    本机没口令 / 口令不对（解不开）→ 抛异常（调用方必须跳过凭据推送，不能覆盖别人的）。
    走 raw 快路径（contents API 拿大文件很慢）。
    """
    try:
        text = gp.fetch_file_text(repo, token, REMOTE_PATH, fresh=fresh, fast=fast)
    except Exception as e:
        if "404" in str(e) or "Not Found" in str(e):
            return {}
        raise
    passphrase = get_passphrase(create=False)
    if not passphrase:
        raise RuntimeError("本机没有 creds_key.txt，解不开远端凭据库")
    return decrypt_map(text, passphrase)


def add_creds(entries):
    """把本机刚拿到的凭据并入本机缓存（silver_data/silver_creds.json）。"""
    if not entries:
        return
    try:
        cache = load_cache()
        cache.update(entries)
        save_cache(cache)
    except Exception:
        pass


def encode_for_push(mapping):
    """→ creds.enc 文件内容（bytes）；本机没有口令（creds_key.txt）就返回 None，不覆盖远端。"""
    passphrase = get_passphrase(create=False)
    if not passphrase:
        return None
    return encrypt_map(mapping, passphrase).encode("utf-8")


def ensure_key():
    """首次使用：生成 web/creds_key.txt（32 字符随机口令）。返回口令。"""
    return get_passphrase(create=True)


def merge_creds(remote_creds, local_creds, keep_codes):
    """只保留还在网页上的编号；本机有的覆盖远端。"""
    keep = {str(c) for c in keep_codes}
    out = {k: v for k, v in (remote_creds or {}).items() if k in keep}
    for k, v in (local_creds or {}).items():
        if k in keep:
            out[k] = v
    return out
