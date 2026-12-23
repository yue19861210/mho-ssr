# -*- coding: utf-8 -*-
"""换绑成功后，把账号库里的邮箱改成新邮箱。

问题：换绑只改了服务端（登录邮箱=新邮箱），本地的
      待用账号.txt / 完成账号.txt 里还是旧邮箱 →
      协议客户端下次拿旧邮箱登录会报「账号不存在(40)」。

用法：
    python fix_store_mail.py 旧邮箱 新邮箱          # 改完先看报告（不写）
    python fix_store_mail.py 旧邮箱 新邮箱 --write  # 真的改（先备份）

改法：只改第 1 列（邮箱），其他列一字不动；写之前把整个文件备份成
      <名字>.bak_mail_<时间>。
"""
import argparse
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# 账号库可能在几个地方，按顺序找（存在才处理）
CAND_DIRS = [
    r'D:\Offline\SilverOffline\accounts',
    os.path.join(HERE, 'accounts'),
]
FILES = ['待用账号.txt', '完成账号.txt', '删除账号.txt']


def find_store_files():
    out = []
    for d in CAND_DIRS:
        if not os.path.isdir(d):
            continue
        for f in FILES:
            p = os.path.join(d, f)
            if os.path.isfile(p):
                out.append(p)
    return out


def scan(path, old_mail):
    """返回命中行号列表（0 起）。"""
    hits = []
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for i, line in enumerate(fh):
                cols = line.rstrip('\n').split('\t')
                if cols and cols[0].strip().lower() == old_mail:
                    hits.append(i)
    except Exception as e:
        print('  读失败 %s: %s' % (path, e))
    return hits


def rewrite(path, old_mail, new_mail, backup=True):
    """把第 1 列是 old_mail 的行改成 new_mail，返回改动行数。"""
    lines = []
    with open(path, encoding='utf-8', errors='replace') as fh:
        lines = fh.readlines()
    changed = 0
    for i, line in enumerate(lines):
        cols = line.rstrip('\n').split('\t')
        if cols and cols[0].strip().lower() == old_mail:
            cols[0] = new_mail
            lines[i] = '\t'.join(cols) + '\n'
            changed += 1
    if not changed:
        return 0
    if backup:
        bak = '%s.bak_mail_%s' % (path, time.strftime('%Y%m%d_%H%M%S'))
        shutil.copy2(path, bak)
        print('  备份 -> %s' % bak)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.writelines(lines)
    os.replace(tmp, path)
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('old_mail')
    ap.add_argument('new_mail')
    ap.add_argument('--write', action='store_true', help='真的写（不加这个只报告）')
    a = ap.parse_args()
    old_mail = a.old_mail.strip().lower()
    new_mail = a.new_mail.strip().lower()
    if '@' not in old_mail or '@' not in new_mail:
        print('邮箱格式不对')
        return 1

    files = find_store_files()
    if not files:
        print('没找到账号库文件（%s）' % CAND_DIRS)
        return 1

    total = 0
    for p in files:
        hits = scan(p, old_mail)
        print('%s : %d 条' % (p, len(hits)))
        if not hits:
            continue
        for i in hits:
            with open(p, encoding='utf-8', errors='replace') as fh:
                for j, line in enumerate(fh):
                    if j == i:
                        print('    ', line[:120].replace('\t', ' | '))
                        break
        if a.write:
            n = rewrite(p, old_mail, new_mail)
            total += n
            print('  改了 %d 行 -> %s' % (n, new_mail))
    if not a.write:
        print('\n(dry-run) 加 --write 才会真的改。')
        return 0
    print('\n共改 %d 行。' % total)
    return 0


if __name__ == '__main__':
    sys.exit(main())
