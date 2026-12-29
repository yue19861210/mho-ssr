# -*- coding: utf-8 -*-
"""白银之城 注册机 GUI（简化版）。

注册数量 / 并发 / 密码模式 / 代理 / 开始 / 停止 / 日志。
代理每行一条，留空=直连：
    socks5://1.2.3.4:1080
    socks5://user:pass@1.2.3.4:1080
    1.2.3.4:1080
    1.2.3.4|1080|user|pass
"""
import os
import sys
import time as _time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'core'))
sys.path.insert(0, HERE)

from PyQt5 import QtCore, QtGui
from PyQt5.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout, QWidget,
                             QPushButton, QTextEdit, QProgressBar, QPlainTextEdit,
                             QFileDialog, QMessageBox, QComboBox, QLineEdit)

import silver_autoreg as AR
import batch_existing as BE
import batch_reregister as BR

# 自建邮箱默认配置（点「填默认」一键填入）
SH_DEFAULT_URL = 'https://silver-mail.peng360317yin162.workers.dev'
SH_DEFAULT_DOMAIN = 'heliwang.asia'
SH_DEFAULT_TOKEN = 'silver-mail-admin-2026'

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


def _norm_proxy_line(ln):
    """一条代理文本 → socks5h://...；认不出返回 ''。

    支持的写法（用户粘贴的各种）：
        1.2.3.4:1080
        socks5://1.2.3.4:1080  /  socks5://u:p@1.2.3.4:1080
        1.2.3.4|1080|账号|密码      （账号密码可空：1.2.3.4|1080 或 1.2.3.4|1080||）
        1.2.3.4:1080:账号:密码
        账号:密码@1.2.3.4:1080
    统一输出 socks5h://（远端 DNS）：本机/机房 DNS 常把 elementagames 解析到
    一个连不上的 IP，走 socks5:// 本地解析必失败（safeLogin 连续 3 次被断开）。
    """
    import re as _re
    if not ln:
        return ''
    ln = ln.strip().replace('｜', '|').replace('：', ':').replace('\u3000', ' ').strip()
    if not ln or ln.startswith('#'):
        return ''

    def _okport(p):
        return bool(p) and p.isdigit() and 0 < int(p) < 65536

    if '://' in ln:
        scheme, rest = ln.split('://', 1)
        scheme = scheme.lower()
        if scheme not in ('socks5', 'socks5h', 'socks'):
            return ''
        rest = rest.strip().rstrip('/')
        if '|' in rest:
            parts = [x.strip() for x in rest.split('|')]
            if len(parts) >= 2 and _okport(parts[1]):
                u = parts[2] if len(parts) > 2 else ''
                pw = parts[3] if len(parts) > 3 else ''
                return ('socks5h://%s:%s@%s:%s' % (u, pw, parts[0], parts[1])) if (u or pw) \
                    else ('socks5h://%s:%s' % (parts[0], parts[1]))
            return ''
        return 'socks5h://' + rest

    if '|' in ln:
        parts = [x.strip() for x in ln.split('|')]
        if len(parts) >= 2 and _okport(parts[1]):
            u = parts[2] if len(parts) > 2 else ''
            pw = parts[3] if len(parts) > 3 else ''
            return ('socks5h://%s:%s@%s:%s' % (u, pw, parts[0], parts[1])) if (u or pw) \
                else ('socks5h://%s:%s' % (parts[0], parts[1]))
        return ''

    # 账号:密码@IP:端口
    m = _re.match(r'^([^:@\s]+):([^@\s]*)@([^:\s]+):(\d+)$', ln)
    if m and _okport(m.group(4)):
        return 'socks5h://%s:%s@%s:%s' % (m.group(1), m.group(2), m.group(3), m.group(4))

    # IP:端口:账号:密码
    m = _re.match(r'^([^:\s]+):(\d+):([^:\s]+):(.*)$', ln)
    if m and _okport(m.group(2)):
        return 'socks5h://%s:%s@%s:%s' % (m.group(3), m.group(4), m.group(1), m.group(2))

    # IP:端口
    m = _re.match(r'^([^:\s]+):(\d+)$', ln)
    if m and _okport(m.group(2)):
        return 'socks5h://%s:%s' % (m.group(1), m.group(2))

    # 空格分隔：ip port [user pass]
    parts = ln.split()
    if len(parts) >= 2 and _okport(parts[1]):
        if len(parts) >= 4:
            return 'socks5h://%s:%s@%s:%s' % (parts[2], parts[3], parts[0], parts[1])
        return 'socks5h://%s:%s' % (parts[0], parts[1])
    return ''


def parse_proxy_lines_ex(text):
    """返回 (可用列表, 认不出的原始行列表)。"""
    good, bad = [], []
    for raw in (text or '').splitlines():
        if not raw.strip() or raw.strip().startswith('#'):
            continue
        u = _norm_proxy_line(raw)
        if u:
            good.append(u)
        else:
            bad.append(raw.strip())
    return good, bad


def parse_proxy_lines(text):
    return parse_proxy_lines_ex(text)[0]


class RegisterThread(QtCore.QThread):
    sig_log = QtCore.pyqtSignal(str)
    sig_progress = QtCore.pyqtSignal(int, int)
    sig_done = QtCore.pyqtSignal(int, int)

    def __init__(self, count, workers=8, mailbox=None, parent=None,
                 existing_rows=None, stop_event=None, reregister_rows=None):
        super().__init__(parent)
        self.count = count
        self.workers = max(1, int(workers))
        self.mailbox = mailbox
        self.existing_rows = existing_rows
        self.reregister_rows = reregister_rows
        self._stop = False
        self._stop_event = stop_event

    def run(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import random as _rand

        # ---- 分支：批量注册「已有邮箱」（未注册的号，按域名自动选取码方式）
        if self.reregister_rows is not None:
            rows = self.reregister_rows
            total = len(rows)
            done = [0]

            def on_result2(rec):
                done[0] += 1
                st = rec.get('status')
                if st == 'ok':
                    self.sig_log.emit('[%d/%d] OK  %s  %s' % (
                        done[0], total, rec.get('mail'), rec.get('game_pw')))
                else:
                    self.sig_log.emit('[%d/%d] FAIL %s  %s  %s' % (
                        done[0], total, rec.get('mail'), st,
                        str(rec.get('detail') or rec.get('error') or '')[:60]))
                self.sig_progress.emit(done[0], total)

            try:
                ok, fail = BR.run_batch(rows, self.workers, on_result2, self._stop_event)
            except Exception as e:
                self.sig_log.emit('异常: %s' % e)
                ok = fail = 0
            self.sig_done.emit(ok, fail)
            return

        # ---- 分支：批量注册已有邮箱（outlook/hotmail 文件）
        if self.existing_rows is not None:
            rows = self.existing_rows
            total = len(rows)
            done = [0]

            def on_result(rec):
                done[0] += 1
                st = rec.get('status')
                if st == 'ok':
                    self.sig_log.emit('[%d/%d] OK  %s  %s' % (
                        done[0], total, rec.get('mail'), rec.get('game_pw')))
                else:
                    self.sig_log.emit('[%d/%d] FAIL %s  %s  %s' % (
                        done[0], total, rec.get('mail'), st,
                        str(rec.get('detail') or rec.get('error') or '')[:60]))
                self.sig_progress.emit(done[0], total)

            try:
                ok, fail = BE.run_batch(rows, self.workers, on_result, self._stop_event)
            except Exception as e:
                self.sig_log.emit('异常: %s' % e)
                ok = fail = 0
            self.sig_done.emit(ok, fail)
            return

        ok = fail = 0
        mb = self.mailbox or AR.TempMailPlus()
        # 秒连过滤放到线程里做（不挡 UI）。点开始后界面立刻有反馈。
        try:
            _pool = list(AR._PROXY_LIST or [])
            if _pool:
                self.sig_log.emit('出口秒连过滤中（%d 条）…' % len(_pool))
                _alive = AR.quick_tcp_filter(_pool, timeout=1.2, workers=200)
                if len(_alive) < len(_pool):
                    self.sig_log.emit('出口秒连过滤：%d → %d（端口死的先跳过）' % (len(_pool), len(_alive)))
                if not _alive:
                    _alive = _pool
                    self.sig_log.emit('秒连全部超时：保留 %d 条原样（可能是网络抖）' % len(_alive))
                AR._PROXY_LIST = _alive
                AR._PROXY_BAD = {}
        except Exception as _e:
            self.sig_log.emit('秒连过滤异常（忽略，直接用全部出口）: %s' % str(_e)[:80])

        def work(_):
            px = AR.pick_proxy()
            try:
                rec, mail_pw = AR.register_one(mb, False, proxy=px or None)
                if rec.get('status') == 'proxy_fail' and px:
                    AR.mark_proxy_bad(px)
                return rec, mail_pw
            except Exception as e:
                return {'status': 'exception', 'error': str(e)[:120], 'proxy': px or ''}, None

        try:
            from concurrent.futures import wait as _fwait, FIRST_COMPLETED
            ex = ThreadPoolExecutor(max_workers=self.workers)
            try:
                total = self.count
                window = max(self.workers, 1) * 2      # 在途任务上限，999999 个也不会一次占满内存
                inflight = set()
                submitted = done_n = 0

                def fill():
                    nonlocal submitted
                    while len(inflight) < window and submitted < total and not self._stop:
                        inflight.add(ex.submit(work, submitted))
                        submitted += 1

                fill()
                while inflight:
                    if self._stop:
                        # 停止：不再派新任务；正在跑的**不等**（它们自己会结束）。
                        # 以前这里 break 出 while 后 with 块会 wait=True 等所有在途
                        # 跑完（最多 window 个），按钮就一直灰着 → 看着像"按了停止就再也开始不了"。
                        try:
                            ex.shutdown(wait=False, cancel_futures=True)
                        except Exception:
                            pass
                        self.sig_log.emit('已停止（%d 个在跑的会自己结束）' % len(inflight))
                        break
                    done_set, inflight = _fwait(inflight, timeout=1.0,
                                                return_when=FIRST_COMPLETED)
                    if not done_set:
                        continue
                    for fut in done_set:
                        done_n += 1
                        rec, mail_pw = fut.result()
                        st = rec.get('status')
                        if st == 'ok':
                            ok += 1
                            if rec.get('role'):
                                # 建角成功：写带 sdkUid/roleId 的行，离线客户端直接认它是"有角色的号"
                                AR.append_role_ok(rec['mail'], mail_pw, rec.get('password'),
                                                  role=rec.get('role'), sdk_uid=rec.get('sdkUid'))
                                self.sig_log.emit('[%d/%d] OK  %s  %s  role=%s (出口 %s, 该出口剩 %d 个角)' % (
                                    done_n, total, rec['mail'], rec.get('password'),
                                    rec.get('role'), rec.get('proxy') or '直连',
                                    AR.proxy_quota_left(rec.get('proxy') or '')))
                            else:
                                AR.append_ok(rec['mail'], mail_pw, rec.get('password'))
                                self.sig_log.emit('[%d/%d] OK  %s  %s  (出口 %s)' % (
                                    done_n, total, rec['mail'], rec.get('password'),
                                    rec.get('proxy') or '直连'))
                        else:
                            fail += 1
                            _why = str(rec.get('error') or rec.get('detail') or '')[:80]
                            self.sig_log.emit('[%d/%d] FAIL %s  %s  %s (出口 %s)' % (
                                done_n, total, rec.get('mail') or '-', st, _why,
                                rec.get('proxy') or '直连'))
                            if st == 'no_proxy':
                                # 出口全到建角配额上限了：停手，别直连烧本机 IP
                                self._stop = True
                                self.sig_log.emit('出口配额全用完：停止。换一批新 IP 再开始。')
                        self.sig_progress.emit(done_n, total)
                    fill()
            finally:
                try:
                    ex.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
        except Exception as e:
            self.sig_log.emit('异常: %s' % e)
        self.sig_done.emit(ok, fail)

    def stop(self):
        self._stop = True


class RegisterWindow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread = None
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.addWidget(QLabel('注册数量:'))
        self.sp_count = QSpinBox()
        self.sp_count.setRange(1, 999999)
        self.sp_count.setValue(12)   # 12 个出口 × 每出口 3 个角 = 一轮 36 个容量
        self.sp_count.setFixedWidth(70)
        bar.addWidget(self.sp_count)

        bar.addWidget(QLabel('并发:'))
        self.sp_workers = QSpinBox()
        self.sp_workers.setRange(1, 256)
        self.sp_workers.setValue(3)   # 并发压低：出口少时别把同一出口瞬间打满
        self.sp_workers.setFixedWidth(52)
        bar.addWidget(self.sp_workers)

        bar.addWidget(QLabel('密码:'))
        self.cb_password = QComboBox()
        self.cb_password.addItems(['统一 Abc123456', '随机大小写+数字'])
        self.cb_password.setFixedWidth(150)
        bar.addWidget(self.cb_password)

        bar.addWidget(QLabel('邮箱:'))
        self.cb_mailbox = QComboBox()
        self.cb_mailbox.addItems(['mail.tm（已停用：域名下架）', 'tempmail.plus（公共，无密码）', '自建邮箱（自建服务）'])
        self.cb_mailbox.setCurrentIndex(1)
        self.cb_mailbox.setFixedWidth(280)
        bar.addWidget(self.cb_mailbox)

        self.btn_start = QPushButton('开始注册')
        self.btn_start.setFixedHeight(28)
        self.btn_start.clicked.connect(self.on_start)
        bar.addWidget(self.btn_start)

        self.btn_existing = QPushButton('批量注册微软邮箱')
        self.btn_existing.setFixedHeight(28)
        self.btn_existing.setToolTip('选一个 邮箱----游戏密码----邮箱密码----取件地址 的文件，批量注册')
        self.btn_existing.clicked.connect(self.on_existing)
        bar.addWidget(self.btn_existing)

        self.btn_reregister = QPushButton('批量注册已有邮箱')
        self.btn_reregister.setFixedHeight(28)
        self.btn_reregister.setToolTip(
            '注册"只有邮箱没注册过"的号（自建邮箱未注册清单 / mail.tm / 微软）\n'
            '支持格式：邮箱 或 邮箱----邮箱密码 或 邮箱----游戏密码----邮箱密码[----取件API]')
        self.btn_reregister.clicked.connect(self.on_reregister)
        bar.addWidget(self.btn_reregister)

        self.cb_fallback = QCheckBox('出口全挂时允许直连兜底')
        self.cb_fallback.setChecked(False)   # 默认关：池子挂了就停，别把本机宽带 IP 的建角配额烧掉
        self.cb_fallback.setToolTip('代理全部失败时改用本机直连继续注册（关掉=全挂就放弃）')
        bar.addWidget(self.cb_fallback)

        self.btn_mailview = QPushButton('打开邮箱查看器')
        self.btn_mailview.setFixedHeight(28)
        self.btn_mailview.setToolTip('浏览器打开 mail.tm 邮箱查看器（输入邮箱+邮箱密码看收件箱/验证码）')
        self.btn_mailview.clicked.connect(self.on_open_viewer)
        bar.addWidget(self.btn_mailview)

        self.btn_mailview_pub = QPushButton('公网邮箱查看器')
        self.btn_mailview_pub.setFixedHeight(28)
        self.btn_mailview_pub.setToolTip('启动本地查看器+Cloudflare隧道，打开 https://mail.heliwang.asia/（给买家用的地址）')
        self.btn_mailview_pub.clicked.connect(self.on_open_public_viewer)
        bar.addWidget(self.btn_mailview_pub)

        self.btn_stop = QPushButton('停止')
        self.btn_stop.setFixedHeight(28)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.on_stop)
        bar.addWidget(self.btn_stop)

        self.lb_state = QLabel('空闲')
        bar.addWidget(self.lb_state)
        bar.addStretch(1)
        lay.addLayout(bar)

        # 自建邮箱设置（选“自建邮箱”时生效）
        sh = QHBoxLayout()
        sh.addWidget(QLabel('自建服务地址:'))
        self.ed_sh_url = QLineEdit()
        self.ed_sh_url.setPlaceholderText('https://silver-mail.<你的子域>.workers.dev')
        self.ed_sh_url.setFixedWidth(300)
        sh.addWidget(self.ed_sh_url)
        sh.addWidget(QLabel('域名:'))
        self.ed_sh_domain = QLineEdit()
        self.ed_sh_domain.setPlaceholderText('yourdomain.com')
        self.ed_sh_domain.setFixedWidth(150)
        sh.addWidget(self.ed_sh_domain)
        sh.addWidget(QLabel('管理密码:'))
        self.ed_sh_token = QLineEdit()
        self.ed_sh_token.setEchoMode(QLineEdit.Password)
        self.ed_sh_token.setFixedWidth(150)
        sh.addWidget(self.ed_sh_token)
        self.btn_sh_fill = QPushButton('填默认')
        self.btn_sh_fill.setFixedHeight(22)
        self.btn_sh_fill.setToolTip('填入当前的自建邮箱配置（worker 地址 / heliwang.asia / 管理密码）')
        self.btn_sh_fill.clicked.connect(self.on_fill_sh_default)
        sh.addWidget(self.btn_sh_fill)
        sh.addStretch(1)
        lay.addLayout(sh)

        pbar = QHBoxLayout()
        pbar.addWidget(QLabel('代理(每行一条，留空=直连):'))
        self.btn_load = QPushButton('从文件载入')
        self.btn_load.setFixedHeight(24)
        self.btn_load.clicked.connect(self.on_load_proxies)
        pbar.addWidget(self.btn_load)
        self.lb_proxy = QLabel('未设置')
        self.lb_proxy.setStyleSheet('color:#4a9;')
        pbar.addWidget(self.lb_proxy)
        pbar.addStretch(1)
        lay.addLayout(pbar)

        self.ed_proxy = QPlainTextEdit()
        self.ed_proxy.setPlaceholderText('socks5://1.2.3.4:1080\nsocks5://user:pass@1.2.3.4:1080\n1.2.3.4:1080')
        self.ed_proxy.setFixedHeight(76)
        self.ed_proxy.setFont(QtGui.QFont('Consolas', 9))
        self.ed_proxy.textChanged.connect(self._on_proxy_text)
        lay.addWidget(self.ed_proxy)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(18)
        lay.addWidget(self.progress)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.document().setMaximumBlockCount(20000)   # 只留最近 2 万行，长跑不撑爆内存
        self.txt_log.setFont(QtGui.QFont('Consolas', 9))
        lay.addWidget(self.txt_log, 1)

        tip = QLabel('自建邮箱: 选「自建邮箱」后点「填默认」自动填三项；代理留空=直连；成功自动写入 out/')
        tip.setStyleSheet('color:#888;')
        lay.addWidget(tip)

        p = os.path.join(HERE, 'proxies.txt')
        if os.path.isfile(p):
            try:
                self.ed_proxy.setPlainText(open(p, encoding='utf-8-sig').read())
            except Exception:
                pass

        # 自建邮箱配置：上次保存的优先；没有就用默认值预填
        if not self._load_sh_config():
            self.ed_sh_url.setText(SH_DEFAULT_URL)
            self.ed_sh_domain.setText(SH_DEFAULT_DOMAIN)
            self.ed_sh_token.setText(SH_DEFAULT_TOKEN)

    def _on_proxy_text(self):
        good, bad = parse_proxy_lines_ex(self.ed_proxy.toPlainText())
        n = len(good)
        if not n:
            self.lb_proxy.setText('未设置（直连）')
        elif bad:
            self.lb_proxy.setText('%d 个出口（%d 行认不出）' % (n, len(bad)))
        else:
            self.lb_proxy.setText('%d 个出口' % n)
        self._sync_proxy_pool()

    def _save_proxies(self):
        """把当前代理框内容写回 proxies.txt，重启后还能看到（之前只有 load 时不保存）。

        注意：空内容不写回（否则做一次直连测试就会把 308 条代理清空）。
        """
        try:
            p = os.path.join(HERE, 'proxies.txt')
            text = self.ed_proxy.toPlainText().strip()
            if not text and os.path.isfile(p):
                return True   # 保持原文件
            with open(p, 'w', encoding='utf-8') as f:
                f.write(text + ('\n' if text else ''))
            return True
        except Exception:
            return False

    def _save_sh_config(self):
        """保存自建邮箱三项配置，重启后还在。"""
        try:
            import json as _json
            cfg = {
                'url': self.ed_sh_url.text().strip(),
                'domain': self.ed_sh_domain.text().strip(),
                'token': self.ed_sh_token.text().strip(),
            }
            with open(os.path.join(HERE, 'selfhost.json'), 'w', encoding='utf-8') as f:
                _json.dump(cfg, f, ensure_ascii=False, indent=1)
            return True
        except Exception:
            return False

    def _load_sh_config(self):
        try:
            import json as _json
            p = os.path.join(HERE, 'selfhost.json')
            if not os.path.isfile(p):
                return False
            cfg = _json.load(open(p, encoding='utf-8'))
            self.ed_sh_url.setText(cfg.get('url', ''))
            self.ed_sh_domain.setText(cfg.get('domain', ''))
            self.ed_sh_token.setText(cfg.get('token', ''))
            return True
        except Exception:
            return False

    def on_fill_sh_default(self):
        """一键填入当前的自建邮箱配置。"""
        self.ed_sh_url.setText(SH_DEFAULT_URL)
        self.ed_sh_domain.setText(SH_DEFAULT_DOMAIN)
        self.ed_sh_token.setText(SH_DEFAULT_TOKEN)
        self._save_sh_config()
        self.append_log('已填入自建邮箱配置（域名 %s）' % SH_DEFAULT_DOMAIN)

    def _sync_proxy_pool(self):
        AR._PROXY_LIST = parse_proxy_lines(self.ed_proxy.toPlainText())
        AR._PROXY_BAD = {}

    def on_load_proxies(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择代理文件', HERE, '文本文件 (*.txt);;所有文件 (*.*)')
        if not path:
            return
        try:
            data = open(path, 'rb').read()
            try:
                text = data.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = data.decode('gbk', 'replace')
            raw = parse_proxy_lines(text)
            # 原始清单先存盘（不存过滤后的，否则越用越少）
            try:
                with open(os.path.join(HERE, 'proxies.txt'), 'w', encoding='utf-8') as f:
                    f.write('\n'.join(raw) + '\n')
            except Exception:
                pass
            # 秒连过滤：端口都不通的先剔掉（不逐个验证协议，几秒出结果）
            self.append_log('代理文件 %d 条，正在秒连过滤…' % len(raw))
            alive = AR.quick_tcp_filter(raw, timeout=1.2, workers=200)
            if raw and not alive:
                # 秒连全灭：多半是网络抖（DNS/路由）而不是代理真死。
                # 保留全部条目，别让「代理 0 个」把这一轮直接废掉。
                alive = list(raw)
                self.append_log('秒连全部超时：保留 %d 条原样（可能是网络抖，跑起来再淘汰）' % len(alive))
            self.ed_proxy.setPlainText('\n'.join(alive))
            _good, _bad = parse_proxy_lines_ex(text)
            self.append_log('载入代理文件: %s（%d 条 → 端口存活 %d%s）' % (
                path, len(raw), len(alive),
                '，%d 行格式认不出已跳过：%s' % (len(_bad), _bad[:2]) if _bad else ''))
        except Exception as e:
            QMessageBox.warning(self, '提示', '读取失败: %s' % e)

    def append_log(self, msg):
        self.txt_log.append('[%s] %s' % (_time.strftime('%H:%M:%S'), msg))

    def closeEvent(self, event):
        try:
            self._save_proxies()
            self._save_sh_config()
        except Exception:
            pass
        event.accept()

    def on_start(self):
        if self.thread and self.thread.isRunning():
            return
        self._sync_proxy_pool()
        self._save_proxies()
        self._save_sh_config()
        mode = 'random' if self.cb_password.currentIndex() == 1 else 'fixed'
        AR.set_password_mode(mode, 10)
        AR._ALLOW_DIRECT_FALLBACK = bool(self.cb_fallback.isChecked())

        # 邮箱后端：0=mail.tm, 1=tempmail.plus, 2=自建
        idx = self.cb_mailbox.currentIndex()
        use_sh = idx == 2
        mailbox = None
        if idx == 0:
            mailbox = AR.MailTm()
        elif use_sh:
            url = self.ed_sh_url.text().strip()
            dom = self.ed_sh_domain.text().strip()
            tok = self.ed_sh_token.text().strip()
            if not url or not dom or not tok:
                self.append_log('自建邮箱需要填：服务地址、域名、管理密码')
                return
            mailbox = AR.build_mailbox('selfhost', url, dom, selfhost_token=tok,
                                       count_hint=self.sp_count.value())

        # 点开始：立刻把池子放上去、立刻起线程（秒连过滤挪到线程里做）。
        # 以前这里在 UI 线程上跑 quick_tcp_filter（每条最多 1.2s），代理多的时候
        # 点下去十几秒没任何动静 —— 看起来就是「点了开始没反应」。
        raw_pool = parse_proxy_lines(self.ed_proxy.toPlainText())
        AR._PROXY_LIST = list(raw_pool)
        AR._PROXY_BAD = {}

        self.thread = RegisterThread(self.sp_count.value(), self.sp_workers.value(),
                                     mailbox, self)
        self.thread.sig_log.connect(self.append_log)
        self.thread.sig_progress.connect(lambda i, n: (self.progress.setMaximum(n), self.progress.setValue(i)))
        self.thread.sig_done.connect(self.on_done)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lb_state.setText('注册中…')
        self.thread.start()
        self.append_log('开始注册 %d 个，并发 %d，密码 %s，邮箱 %s，代理 %d 个' % (
            self.sp_count.value(), self.sp_workers.value(),
            '随机' if mode == 'random' else 'Abc123456',
            ['mail.tm', 'tempmail.plus', '自建'][idx], len(AR._PROXY_LIST)))

    def on_stop(self):
        if getattr(self, '_existing_stop', None):
            self._existing_stop.set()
        if self.thread:
            self.thread.stop()
            self.append_log('已请求停止')

    def on_open_viewer(self):
        """启动 mail.tm 邮箱查看器（如果没起）并用默认浏览器打开。"""
        import subprocess, webbrowser
        port = 8899
        try:
            import urllib.request
            urllib.request.urlopen('http://127.0.0.1:%d/' % port, timeout=2)
        except Exception:
            py = sys.executable
            script = os.path.join(HERE, 'mailtm_viewer.py')
            try:
                CREATE_NO_WINDOW = 0x08000000
                subprocess.Popen([py, '-P', script, '--port', str(port)],
                                 creationflags=CREATE_NO_WINDOW)
                self.append_log('已启动 mail.tm 邮箱查看器 (端口 %d)' % port)
                import time as _t
                _t.sleep(2.5)
            except Exception as e:
                self.append_log('启动查看器失败: %s' % e)
                return
        webbrowser.open('http://127.0.0.1:%d/' % port)

    def on_open_public_viewer(self):
        """启动公网邮箱查看器（本地 8899 + Cloudflare 隧道），打开 mail.heliwang.asia。"""
        import subprocess, webbrowser
        py = sys.executable
        script = os.path.join(HERE, 'mailtm_viewer.py')
        try:
            import urllib.request
            urllib.request.urlopen('http://127.0.0.1:8899/', timeout=2)
        except Exception:
            try:
                CREATE_NO_WINDOW = 0x08000000
                subprocess.Popen([py, '-P', script, '--port', '8899'], creationflags=CREATE_NO_WINDOW)
                self.append_log('已启动本地邮箱查看器 (8899)')
            except Exception as e:
                self.append_log('启动查看器失败: %s' % e)
                return
        cf = os.path.join(HERE, 'cloudflared.exe')
        cfg = os.path.expanduser(r'~\.cloudflared\config.yml')
        try:
            running = False
            for ln in os.popen('tasklist /FI "IMAGENAME eq cloudflared.exe"').read().splitlines():
                if 'cloudflared.exe' in ln:
                    running = True
                    break
            if not running and os.path.isfile(cf) and os.path.isfile(cfg):
                subprocess.Popen([cf, 'tunnel', '--config', cfg, 'run', 'silver-mail-viewer'],
                                 creationflags=0x08000000)
                self.append_log('已启动 Cloudflare 隧道 (mail.heliwang.asia)')
        except Exception as e:
            self.append_log('隧道启动异常: %s' % e)
        webbrowser.open('https://mail.heliwang.asia/')

    def on_existing(self):
        """批量注册已有邮箱（微软 outlook/hotmail，需 4 段带取件 API）"""
        if self.thread and self.thread.isRunning():
            self.append_log('已有任务在跑，先点停止')
            return
        path, _ = QFileDialog.getOpenFileName(self, '选择账号文件（邮箱----游戏密码----邮箱密码----取件地址）',
                                              os.path.expanduser('~\\Desktop'),
                                              '文本文件 (*.txt);;所有文件 (*.*)')
        if not path:
            return
        try:
            rows = BE.load_rows(path)
        except Exception as e:
            QMessageBox.warning(self, '提示', '读取失败: %s' % e)
            return
        if not rows:
            QMessageBox.warning(self, '提示', '文件里没有可解析的账号行（需要 邮箱----游戏密码----邮箱密码----取件地址）')
            return
        self.append_log('批量注册已有邮箱：%d 个（%s）' % (len(rows), os.path.basename(path)))
        import threading as _th
        self._existing_stop = _th.Event()
        self.thread = RegisterThread(len(rows), self.sp_workers.value(), None, self,
                                     existing_rows=rows,
                                     stop_event=self._existing_stop)
        self.thread.sig_log.connect(self.append_log)
        self.thread.sig_progress.connect(lambda i, n: (self.progress.setMaximum(n), self.progress.setValue(i)))
        self.thread.sig_done.connect(self.on_done)
        self.btn_start.setEnabled(False)
        self.btn_existing.setEnabled(False)
        self.btn_reregister.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lb_state.setText('批量注册中…')
        self.thread.start()

    def on_reregister(self):
        """批量注册「已有邮箱」（未注册的自建邮箱 / 临时邮箱 等，2~4 段都可以）"""
        if self.thread and self.thread.isRunning():
            self.append_log('已有任务在跑，先点停止')
            return
        path, _ = QFileDialog.getOpenFileName(
            self, '选择要注册的邮箱清单（邮箱 或 邮箱----邮箱密码 或 邮箱----游戏密码----邮箱密码----取件API）',
            os.path.join(HERE, 'out'), '文本文件 (*.txt);;所有文件 (*.*)')
        if not path:
            return
        try:
            rows = BR.load_rows(path)
        except Exception as e:
            QMessageBox.warning(self, '提示', '读取失败: %s' % e)
            return
        if not rows:
            QMessageBox.warning(self, '提示', '文件里没有可解析的邮箱行')
            return
        self.append_log('批量注册已有邮箱：%d 个（%s）' % (len(rows), os.path.basename(path)))
        import threading as _th
        self._existing_stop = _th.Event()
        self.thread = RegisterThread(len(rows), self.sp_workers.value(), None, self,
                                     reregister_rows=rows,
                                     stop_event=self._existing_stop)
        self.thread.sig_log.connect(self.append_log)
        self.thread.sig_progress.connect(lambda i, n: (self.progress.setMaximum(n), self.progress.setValue(i)))
        self.thread.sig_done.connect(self.on_done)
        self.btn_start.setEnabled(False)
        self.btn_existing.setEnabled(False)
        self.btn_reregister.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lb_state.setText('批量注册中…')
        self.thread.start()

    def on_done(self, ok, fail):
        self.btn_start.setEnabled(True)
        self.btn_existing.setEnabled(True)
        self.btn_reregister.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lb_state.setText('完成: 成功 %d, 失败 %d' % (ok, fail))
        self.append_log('完成: 成功 %d, 失败 %d' % (ok, fail))


def attach_register_tab(main_window):
    try:
        tab = QWidget()
        win = RegisterWindow(tab)
        ly = QVBoxLayout(tab)
        ly.setContentsMargins(0, 0, 0, 0)
        ly.addWidget(win)
        main_window.tabs.addTab(tab, '注册')
        main_window._reg_tab = win
        return win
    except Exception as e:
        print('attach register tab failed:', e)
        return None


if __name__ == '__main__':
    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv)
    w = RegisterWindow()
    w.setWindowTitle('白银之城 注册机')
    w.resize(760, 580)
    w.show()
    sys.exit(app.exec_())
