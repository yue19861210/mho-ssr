# -*- coding: utf-8 -*-
"""从「自选网后台」把在售账号导出成换绑用的清单（编号--邮箱--游戏密码--邮箱密码）。

用于：自选网（43.129.236.113）上 13 万条账号，本地 store 只有其中一部分。
换绑时按 rid（账号编号）从自选网查这个号，就能拿到 邮箱 / 游戏密码 / 邮箱密码。

用法：
    python zg_admin_export.py               # 导出 在售(unsold) → out/zaguun_unsold.csv
    python zg_admin_export.py --status all  # 全部（含已售）
"""
import argparse
import csv
import io
import os
import sys
import time

import requests

BASE = 'http://43.129.236.113/panel-38d1712628'
USER = 'zaguun'
PASS = 'zyx123123'
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')

_S = requests.Session()
_S.trust_env = False
_S.proxies = {'http': None, 'https': None}


def _retry(fn, n=8, wait=3):
    last = None
    for i in range(n):
        try:
            return fn()
        except Exception as e:
            last = e
            time.sleep(wait)
    raise RuntimeError('重试 %d 次失败: %s' % (n, str(last)[:160]))


def login():
    r = _retry(lambda: _S.post(BASE + '/api/admin/login',
                               json={'username': USER, 'password': PASS}, timeout=15))
    if not r.ok:
        raise RuntimeError('后台登录失败 %s %s' % (r.status_code, r.text[:120]))


def export(status='unsold'):
    """返回 CSV 文本（含表头）。"""
    def _do():
        r = _S.get(BASE + '/api/admin/export', params={'status': status}, timeout=90)
        r.raise_for_status()
        return r.content.decode('utf-8-sig', 'replace')
    return _retry(_do, n=6, wait=4)


def parse(csv_text):
    """CSV → [{'no','mail','game_pw','mail_pw'}, ...]。"""
    rows = list(csv.reader(io.StringIO(csv_text)))
    out = []
    for x in rows[1:]:
        if len(x) < 4 or not x[1]:
            continue
        out.append({'no': x[0].strip(), 'mail': x[1].strip(),
                    'game_pw': x[2].strip(), 'mail_pw': x[3].strip(),
                    'district': x[5].strip() if len(x) > 5 else '',
                    'sold': x[10].strip() if len(x) > 10 else ''})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--status', default='unsold', choices=['unsold', 'sold', 'all'])
    a = ap.parse_args()
    os.makedirs(OUT_DIR, exist_ok=True)
    login()
    csv_text = export(a.status)
    rows = parse(csv_text)
    p = os.path.join(OUT_DIR, 'zaguun_%s.csv' % a.status)
    with open(p, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['no', 'mail', 'game_pw', 'mail_pw', 'district', 'sold'])
        for r in rows:
            w.writerow([r['no'], r['mail'], r['game_pw'], r['mail_pw'], r['district'], r['sold']])
    print('导出 %d 条 -> %s' % (len(rows), p))
    return 0


if __name__ == '__main__':
    sys.exit(main())
