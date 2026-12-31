# -*- coding: utf-8 -*-
"""筛选 失败账号.txt 中「带异常/错误」的行，并把空壳账户单独导出。

用法:
    python filter_failed_accounts.py                     # 分析 + 生成报表（默认只读）
    python filter_failed_accounts.py --out DIR           # 指定输出目录
    python filter_failed_accounts.py --in FILE

判定（35 列，字段序与 sp_store._LINE_FIELDS 一致）:
    空壳(empty)     = sdkUid/roleId/level/roster/statistics 全空（没进过游戏，注册/建角前就挂了）
    异常(exception) = last_error 非空，且里面是网络/网关/超时/代理/异常类文本（可重试）
    死号(dead)      = last_error 非空，且是 code=40/45/46/1063 之类账号级错误（不再重试）
    正常(normal)    = last_error 为空、但有 sdkUid/level 等数据（跑出来过的成品）

输出:
    <out>/失败_异常.txt      原样 35 列，last_error 是网络/超时/代理异常的
    <out>/失败_异常.csv      同上，带 类别/mail/level/last_error 便于 Excel 看
    <out>/失败_空壳.txt      原样 35 列，空壳
    <out>/失败_死号.txt      原样 35 列，账号级死号
    <out>/失败_正常.txt      原样 35 列，last_error 空且有数据的
    <out>/失败_统计.json     计数
"""
import argparse
import collections
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_IN = os.path.join(HERE, 'accounts', '失败账号.txt')

FIELDS = (
    'mail', 'password', 'sdkUid', 'roleId', 'combination', 'level', 'resources',
    'registered_at', 'time', 'bucket', 'mail_password', 'mail_client_id',
    'mail_refresh_token', 'aux_mail', 'aux_mail_password', 'last_error',
    'mainline_done', 'slot', 'female', 'male', 'tutorial_done', 'signin_done',
    'statistics', 'roster', 'weapons', 'gacha', 'statistics_verified', 'endpoint',
    'password_lost', 'tutorial_new', 'updated', 'mainline_idx', 'game_tokens',
    'udid', 'device_profile',
)

EMAIL_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
DEAD_PAT = re.compile(r'code=(?:40|45|46|1063)\b|ACCOUNT_NOT_EXIST|ACCOUNT_OR_PASSWORD_IS_INCORRECT|'
                      r'PASSPORT_APP_ACCOUNT_BANNED|账号不存在|密码错误|封禁')
NET_PAT = re.compile(r'timed?\s*out|Timeout|ProxyConnectionError|GeneralProxyError|'
                     r'ConnectionReset|ConnectionAborted|RemoteDisconnected|socket closed|'
                     r'RemoteDisconnected|拒绝|106\)|gateway login rejected|transport failed|'
                     r'Error\s*1005[34]|EOF|reset by peer|BadStatusLine|Connection refused|'
                     r'无响应|断线|闪断|超时|代理', re.I)
MAIL_PAT = re.compile(r'Traceback|Exception|Error:', re.I)


def classify(parts):
    """返回 (类别, reason)。类别: exception / dead / empty / normal"""
    d = dict(zip(FIELDS, parts))
    err = (d.get('last_error') or '').strip()
    mail = (d.get('mail') or '').lstrip('\x00').strip()
    has_data = any((d.get(k) or '').strip()
                   for k in ('sdkUid', 'roleId', 'level', 'roster', 'statistics'))
    if not err:
        return ('normal' if has_data else 'empty'), ''
    if DEAD_PAT.search(err):
        return 'dead', err
    if NET_PAT.search(err) or MAIL_PAT.search(err):
        return 'exception', err
    return 'exception', err


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='src', default=DEFAULT_IN)
    ap.add_argument('--out', default=os.path.join(HERE, 'accounts', '_failed_split'))
    a = ap.parse_args()
    src, out = a.src, a.out
    if not os.path.isfile(src):
        print('找不到', src)
        return 1
    os.makedirs(out, exist_ok=True)

    buckets = collections.defaultdict(list)
    reasons = collections.Counter()
    n_bad = 0
    raw = open(src, 'rb').read()
    if b'\x00' in raw:
        raw = raw.replace(b'\x00', b'')
    for raw_line in raw.split(b'\n'):
        if not raw_line.strip():
            continue
        parts = raw_line.decode('utf-8', 'replace').split('\t')
        if len(parts) < len(FIELDS):
            n_bad += 1
            continue
        cat, _ = classify(parts)
        buckets[cat].append('\t'.join(parts))
        if cat != 'normal':
            reasons[cat] += 1

    for cat, name in (('exception', '失败_异常.txt'), ('empty', '失败_空壳.txt'),
                      ('dead', '失败_死号.txt'), ('normal', '失败_正常.txt')):
        p = os.path.join(out, name)
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            for ln in buckets[cat]:
                f.write(ln + '\n')

    # CSV 便于 Excel 过滤（异常+空壳+死号）
    csv_p = os.path.join(out, '失败_分类.csv')
    with open(csv_p, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('类别,mail,sdkUid,roleId,level,last_error\n')
        for cat in ('exception', 'dead', 'empty', 'normal'):
            for ln in buckets[cat]:
                d = dict(zip(FIELDS, ln.split('\t')))
                cells = [cat, d.get('mail', ''), d.get('sdkUid', ''), d.get('roleId', ''),
                         d.get('level', ''), (d.get('last_error', '') or '').replace('\n', ' ')]
                f.write(','.join('"%s"' % c.replace('"', '""') for c in cells) + '\n')

    stat = {
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'src': src,
        'total': sum(len(v) for v in buckets.values()) + n_bad,
        'bad_lines': n_bad,
        'counts': {k: len(v) for k, v in buckets.items()},
        'out_dir': out,
        'files': ['失败_异常.txt', '失败_空壳.txt', '失败_死号.txt', '失败_正常.txt', '失败_分类.csv'],
    }
    with open(os.path.join(out, '失败_统计.json'), 'w', encoding='utf-8') as f:
        json.dump(stat, f, ensure_ascii=False, indent=1)

    print('总数 %d（坏行 %d）' % (stat['total'], n_bad))
    for cat in ('exception', 'dead', 'empty', 'normal'):
        print('  %-10s %6d' % (cat, len(buckets[cat])))
    print('输出目录:', out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
