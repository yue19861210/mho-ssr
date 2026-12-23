# -*- coding: utf-8 -*-
"""修复「被批量标记 mainline_done，但等级还没到 8」的账号。

背景：12-21 18:24:47 那次「已把 16763 个账号标记 mainline_done」把整个库都设成了
跳过主线（mainline_done=True）。其中约 2100 个号根本没跑过主线（level 为空 / <8 /
mainline_idx=0）→ 进世界后等级=1 → 抽卡服务端不扣券不回物品 → sp_flow 的
「抽卡后仍有可抽资源」15 次循环 → FlowError → 重登 → 再 15 次 → 永远跑不完。

这里把这些号的 mainline_done 改回 False（只改这一列，其它字段不动），让它们重新跑主线。

用法：python fix_mainline_flag.py           # 预演，只统计
      python fix_mainline_flag.py --apply   # 真改（先备份 待用账号.txt）
"""
import argparse
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'core'))
sys.path.insert(0, HERE)
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

import sp_compat  # noqa: F401
import sp_store


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()

    st = sp_store.SilverAccountStore(os.path.join(HERE, 'accounts'))
    st.load()
    states = dict(st.all_states())

    bad = []
    for k, v in states.items():
        md = str(v.get('mainline_done')).strip().lower() == 'true'
        lv = str(v.get('level') or '').strip()
        if not md:
            continue
        try:
            lv_i = int(lv) if lv else None
        except Exception:
            lv_i = None
        if lv_i is not None and lv_i >= 8:
            continue
        # 没跑到 8 级却标了 mainline_done
        bad.append(k)

    print('待修账号（mainline_done=True 但等级<8/空）: %d' % len(bad))
    if not a.apply:
        for k in bad[:5]:
            v = states[k]
            print('  %s level=%r mainline_idx=%r err=%s' % (
                k, v.get('level'), v.get('mainline_idx'), str(v.get('last_error'))[:40]))
        return 0

    # 备份
    src = os.path.join(HERE, 'accounts', '待用账号.txt')
    if os.path.exists(src):
        bak = src + '.bak_mainline_fix_' + time.strftime('%Y%m%d_%H%M%S')
        shutil.copy2(src, bak)
        print('已备份 ->', bak)

    n = 0
    for k in bad:
        st.mark(k, mainline_done=False)
        n += 1
    st.save_now()
    print('已改回 mainline_done=False: %d' % n)
    return 0


if __name__ == '__main__':
    sys.exit(main())
