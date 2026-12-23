# -*- coding: utf-8 -*-
"""备用入口：cloudflared 临时隧道（trycloudflare.com），不占 mail.heliwang.asia。

为什么要有这个：同一个 tunnel id 同时在两台机器上跑，Cloudflare 会把请求
轮流分给两个 connector → 买家的「任务」一会儿在这台一会儿在那台，
状态查询就会 404。所以双保险要用**两个不同的入口**：

  主入口 mail.heliwang.asia  → 只由一台机器接管（go_public.bat）
  备用入口 https://xxx.trycloudflare.com → 另一台机器跑 go_quick.bat

用法：
    python quick_url.py            # 起隧道并把地址打印出来，写 out/quick_url.txt
    python quick_url.py --stop     # 停掉 quick 隧道（只停带 --url 参数的那个）
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CF = os.path.join(HERE, 'cloudflared.exe')
OUT = os.path.join(HERE, 'out')
TXT = os.path.join(OUT, 'quick_url.txt')
NO_WINDOW = 0x08000000
URL_RE = re.compile(r'https://[a-z0-9][a-z0-9\-]*\.trycloudflare\.com')


def stop_quick():
    """只停 `tunnel --url ...` 那个 quick 隧道（不动 go_public 起的正式隧道）。"""
    try:
        out = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*--url*' "
             "-and $_.Name -eq 'cloudflared.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, text=True, creationflags=NO_WINDOW).stdout
        return 'stopped' if out else 'none'
    except Exception as e:
        return 'err %s' % e


def main():
    if '--stop' in sys.argv:
        print(stop_quick())
        return 0
    if not os.path.isfile(CF):
        print('找不到 cloudflared.exe')
        return 1
    os.makedirs(OUT, exist_ok=True)

    log = open(os.path.join(OUT, 'quick_url.log'), 'w', encoding='utf-8', errors='ignore')
    p = subprocess.Popen([CF, 'tunnel', '--url', 'http://127.0.0.1:8899'],
                         cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, bufsize=1)
    url = ''
    t0 = time.time()
    while time.time() - t0 < 45:
        line = p.stdout.readline()
        if not line:
            if p.poll() is not None:
                break
            continue
        log.write(line)
        log.flush()
        m = URL_RE.search(line)
        if m:
            url = m.group(0)
            break
    log.close()
    if url:
        with open(TXT, 'w', encoding='utf-8') as f:
            f.write(url + '\n')
        print('备用入口（临时，重启会变）：')
        print('   ' + url + '/')
        print('   已写入 out\\quick_url.txt')
    else:
        print('没拿到 trycloudflare 地址（本机到 Cloudflare 不通？）。详见 out\\quick_url.log')
    print('（这个窗口关掉隧道就停了；要一直开着就留着窗口）')
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
