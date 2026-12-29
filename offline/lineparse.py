# -*- coding: utf-8 -*-
"""账号行解析（兼容 6 种实际见到的格式）。

格式 A（文档 / 第三方库）：
    mail----game_password
    mail----game_password----mail_password
    mail----game_password----mail_password----https://.../取件链接
    mail----game_password----取件链接----5星角色----备注----资源（6 段导出，缺邮箱密码）

格式 B（SilverManager 内部）：
    mail----mail_password----client_id(UUID)----refresh_token(M.C...)
    mail----mail_password----client_id(UUID)----refresh_token----aux_mail----aux_mail_password

格式 C（混合）：
    mail----game_password----mail_password----client_id(UUID)----refresh_token
"""
import re

UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
URL_RE = re.compile(r'^https?://', re.I)
# 建角成功行：mail----game_pw----mail_pw----sdkUid----roleId
# sdkUid 是 24 位大写字母数字（实测 2Q973KEN1N83GNX4BMM5681001）
SDK_RE = re.compile(r'^[0-9A-Z]{16,32}$')


def _rec(mail, game_pw='', mail_pw='', client_id='', refresh='', aux='', aux_pw='',
         sdk_uid='', role_id=''):
    d = {'mail': mail.strip().lower(), 'password': game_pw, 'mail_password': mail_pw,
         'mail_client_id': client_id, 'mail_refresh_token': refresh,
         'aux_mail': aux, 'aux_mail_password': aux_pw}
    if sdk_uid:
        d['sdkUid'] = sdk_uid
    if role_id:
        d['roleId'] = role_id
    return d


def _is_url(s):
    return bool(URL_RE.match(s or ''))


def _is_uuid(s):
    return bool(UUID_RE.match(s or ''))


def parse_any(line):
    """返回 record dict（silver 内部字段名），失败返回 None。"""
    if not line:
        return None
    text = line.strip().lstrip('\ufeff')
    if not text or text.startswith('#'):
        return None
    parts = [x.strip() for x in text.split('----')]
    if len(parts) < 2 or '@' not in parts[0]:
        return None
    n = len(parts)
    mail = parts[0]

    # 2 段：mail----game_password
    if n == 2:
        return _rec(mail, game_pw=parts[1])

    # 3 段：mail----game_pw----mail_pw（第 3 段是链接时视为缺邮箱密码）
    if n == 3:
        if _is_url(parts[2]):
            return _rec(mail, game_pw=parts[1])
        return _rec(mail, game_pw=parts[1], mail_pw=parts[2])

    # 4 段
    if n == 4:
        # 文档格式：mail----game_pw----mail_pw----取件链接
        if _is_url(parts[3]):
            return _rec(mail, game_pw=parts[1], mail_pw=parts[2])
        # Silver 内部：mail----mail_pw----client_id----refresh_token
        if _is_uuid(parts[2]):
            return _rec(mail, mail_pw=parts[1], client_id=parts[2], refresh=parts[3])
        # 其它 4 段：保守按文档格式
        return _rec(mail, game_pw=parts[1], mail_pw=parts[2])

    # 5 段：mail----game_pw----mail_pw----client_id----refresh_token
    # 或 建角成功行：mail----game_pw----mail_pw----sdkUid----roleId
    if n == 5:
        if _is_uuid(parts[3]):
            return _rec(mail, game_pw=parts[1], mail_pw=parts[2],
                        client_id=parts[3], refresh=parts[4])
        if SDK_RE.match(parts[3]) and parts[4].isdigit():
            return _rec(mail, game_pw=parts[1], mail_pw=parts[2],
                        sdk_uid=parts[3], role_id=parts[4])
        if _is_url(parts[3]):
            return _rec(mail, game_pw=parts[1], mail_pw=parts[2])
        return _rec(mail, game_pw=parts[1], mail_pw=parts[2])

    # 6 段及以上
    # Silver 内部 6 段：mail----mail_pw----client_id----refresh_token----aux_mail----aux_pw
    if _is_uuid(parts[2]):
        return _rec(mail, mail_pw=parts[1], client_id=parts[2], refresh=parts[3],
                    aux=parts[4], aux_pw=parts[5] if n > 5 else '')
    # 文档 6 段导出：mail----game_pw----取件链接----5星角色----备注----资源（无邮箱密码）
    if _is_url(parts[2]):
        return _rec(mail, game_pw=parts[1])
    # 混合：mail----game_pw----mail_pw----client_id----refresh_token----...
    if n > 4 and _is_uuid(parts[3]):
        return _rec(mail, game_pw=parts[1], mail_pw=parts[2],
                    client_id=parts[3], refresh=parts[4])
    return _rec(mail, game_pw=parts[1], mail_pw=parts[2])


def format_line(key, state):
    """把 store 里的一条记录还原成可再次导入的文本行（不丢字段）。"""
    pw = state.get('password', '') or ''
    mp = state.get('mail_password', '') or ''
    cid = state.get('mail_client_id', '') or ''
    rt = state.get('mail_refresh_token', '') or ''
    aux = state.get('aux_mail', '') or ''
    aux_pw = state.get('aux_mail_password', '') or ''
    if cid and rt:
        if aux:
            return '----'.join([key, pw, mp, cid, rt, aux, aux_pw])
        return '----'.join([key, pw, mp, cid, rt])
    if mp:
        return '----'.join([key, pw, mp])
    return '%s----%s' % (key, pw)
