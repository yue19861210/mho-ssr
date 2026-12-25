# -*- coding: utf-8 -*-
"""常驻守护：盯着 本地查看器(8899) 和 cloudflared 隧道，挂了就自动重启。

之前的问题：cloudflared 进程被结束/异常退出后，https://mail.heliwang.asia/ 直接 530，
要人工去重启。这个脚本每 60 秒查一次，谁不在就重新拉起来。

用法：
    python watch_public_viewer.py            # 常驻（开机自启用这个）
    python watch_public_viewer.py --once     # 只查一次
"""
import argparse
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.expanduser(r'~\.cloudflared\config.yml')
PORT = 8899
NO_WINDOW = 0x08000000
LOG = os.path.join(HERE, 'out', 'watchdog.log')


def say(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), msg))
    except Exception:
        pass


def port_open(port, host='127.0.0.1'):
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect((host, port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def cloudflared_running():
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq cloudflared.exe', '/NH'],
                             capture_output=True, text=True, creationflags=NO_WINDOW).stdout
        return 'cloudflared.exe' in (out or '')
    except Exception:
        return False


def cloudflared_bin():
    cf = os.path.join(HERE, 'cloudflared.exe')
    if os.path.isfile(cf):
        return cf
    alt = os.path.join(HERE, 'cloudflared.exe')
    return alt if os.path.isfile(alt) else None


def check_once():
    """返回 True 表示这一轮做了修复动作。"""
    did = False
    py = sys.executable
    if not port_open(PORT):
        subprocess.Popen([py, '-P', os.path.join(HERE, 'mailtm_viewer.py'),
                          '--host', '127.0.0.1', '--port', str(PORT)],
                         cwd=HERE, creationflags=NO_WINDOW)
        say('viewer down -> restarted')
        did = True
        time.sleep(2)
    cf = cloudflared_bin()
    if cf and os.path.isfile(CFG) and not cloudflared_running():
        subprocess.Popen([cf, 'tunnel', '--protocol', 'http2', '--edge-ip-version', '4',
                          '--no-prechecks', '--config', CFG, 'run', 'silver-mail-viewer'],
                         cwd=HERE, creationflags=NO_WINDOW)
        say('cloudflared down -> restarted')
        did = True
    return did


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--interval', type=int, default=60)
    a = ap.parse_args()
    if a.once:
        check_once()
        return
    # 单实例：把自己 pid 写进文件，避免重复跑两份
    pidf = os.path.join(HERE, 'out', 'watchdog.pid')
    try:
        if os.path.isfile(pidf):
            old = int((open(pidf).read() or '0').strip() or 0)
            if old and old != os.getpid():
                # 进程还在就退出
                try:
                    os.kill(old, 0)
                    print('watchdog already running pid=%d' % old)
                    return
                except Exception:
                    pass
        os.makedirs(os.path.dirname(pidf), exist_ok=True)
        with open(pidf, 'w') as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    say('watchdog start pid=%d' % os.getpid())
    while True:
        try:
            check_once()
        except Exception as e:
            say('ERR %s' % e)
        time.sleep(max(15, a.interval))


if __name__ == '__main__':
    main()
