# -*- coding: utf-8 -*-
"""开机自启入口：后台启动 本地邮箱查看器(8899) + Cloudflare 隧道(mail.heliwang.asia)。

被「启动文件夹」里的快捷方式调用，静默运行（无窗口）。
可重复执行：已在跑的进程不会重复启动（按端口 + 进程名判断）。
"""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.expanduser(r'~\.cloudflared\config.yml')
PORT = 8899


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
                             capture_output=True, text=True,
                             creationflags=0x08000000).stdout
        return 'cloudflared.exe' in (out or '')
    except Exception:
        return False


def main():
    os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
    log = open(os.path.join(HERE, 'out', 'autostart.log'), 'a', encoding='utf-8')

    def say(msg):
        log.write('[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), msg))
        log.flush()

    py = sys.executable
    viewer = os.path.join(HERE, 'mailtm_viewer.py')
    cf = os.path.join(HERE, 'cloudflared.exe')
    if not os.path.isfile(cf):
        cf = os.path.join(HERE, 'cloudflared.exe')
    NO_WINDOW = 0x08000000

    try:
        if port_open(PORT):
            say('viewer already listening on %d' % PORT)
        else:
            subprocess.Popen([py, '-P', viewer, '--host', '127.0.0.1', '--port', str(PORT)],
                             cwd=HERE, creationflags=NO_WINDOW)
            say('started viewer')
            time.sleep(3)

        if os.path.isfile(cf) and os.path.isfile(CFG):
            if cloudflared_running():
                say('cloudflared already running')
            else:
                subprocess.Popen([cf, 'tunnel', '--config', CFG, 'run', 'silver-mail-viewer'],
                                 cwd=HERE, creationflags=NO_WINDOW)
                say('started cloudflared')
        else:
            say('missing cloudflared or config (cf=%s cfg=%s)' % (os.path.isfile(cf), os.path.isfile(CFG)))
    except Exception as e:
        say('ERR %s' % e)


if __name__ == '__main__':
    main()
