# -*- coding: utf-8 -*-
"""家里那台的守护：查看器(8899) + cloudflared 隧道 挂了自动拉起。

跟原来 watch_public_viewer.py 的区别：**用本目录下的 config.yml / 凭据**，
不依赖 ~/.cloudflared（家里的机器没有那套）。
"""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, 'config.yml')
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


def check_once():
    did = False
    py = sys.executable
    if not port_open(PORT):
        subprocess.Popen([py, '-P', os.path.join(HERE, 'mailtm_viewer.py'),
                          '--host', '127.0.0.1', '--port', str(PORT)],
                         cwd=HERE, creationflags=NO_WINDOW)
        say('viewer down -> restarted')
        did = True
        time.sleep(2)
    cf = os.path.join(HERE, 'cloudflared.exe')
    if os.path.isfile(cf) and os.path.isfile(CFG) and not cloudflared_running():
        subprocess.Popen([cf, 'tunnel', '--config', CFG, 'run'],
                         cwd=HERE, creationflags=NO_WINDOW)
        say('cloudflared down -> restarted')
        did = True
    return did


def main():
    once = '--once' in sys.argv
    if once:
        check_once()
        return
    while True:
        try:
            check_once()
        except Exception as e:
            say('ERR %s' % e)
        time.sleep(60)


if __name__ == '__main__':
    main()
