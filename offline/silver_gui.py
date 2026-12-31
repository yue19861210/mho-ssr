# -*- coding: utf-8 -*-
"""白银之城 脱机跑号 —— PyQt5 界面（参照 GF2Offline 的布局，功能按本游戏协议裁剪）。

启动:  python silver_gui.py
"""
import os
import sys
import re
import json
import time
import threading
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'core'))
sys.path.insert(0, HERE)

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from PyQt5 import QtCore, QtWidgets, QtGui
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                             QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                             QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu,
                             QMessageBox, QProgressBar, QPushButton, QSpinBox, QSplitter,
                             QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit,
                             QVBoxLayout, QWidget, QInputDialog, QPlainTextEdit, QDialog)

from sp_accounts import (parse_import_fields, column_values, TITLES, BUCKET_LABELS,
                         run_row, account_display_values, parse_export_table)
from sp_store import SilverAccountStore
from sp_runtime import SilverManagerRunner
from lineparse import parse_any, format_line

# 修正作者新版 sp_store 的两个状态解析问题（布尔字段读回变真、running 归错桶）
try:
    import sp_compat  # noqa: F401
except Exception as _e:
    print('sp_compat 加载失败:', _e)

APP_NAME = '白银之城 脱机协议'
VERSION = '1.0.0'
BUCKETS = ('pending', 'running', 'complete', 'failed', 'deleted', 'all')
BUCKET_TEXT = {'pending': '待用账号', 'running': '运行账号', 'complete': '完成账号',
               'failed': '失败账号', 'deleted': '删除账号', 'all': '全部账号'}

COLS = ['账号', '密码', '邮箱密码', '平台UID', '角色ID', '等级', '组合', '资源', '状态', '完成时间', '最后信息']
COL_W = [210, 90, 120, 190, 100, 50, 140, 130, 70, 130, 300]

# 列索引（增删列时只改这里，别处都引用这些常量）
COL_KEY = 0
COL_PW = 1
COL_MAILPW = 2
COL_SDK = 3
COL_ROLE = 4
COL_LEVEL = 5
COL_COMB = 6
COL_RES = 7
COL_STATE = 8
COL_TIME = 9
COL_INFO = 10


# ============================================================ 表格模型
# 1.7 万个号的待用页：QTableWidget 每行 11 个 QTableWidgetItem，
# refresh_table() 一次要 setRowCount + 18 万次 setItem → 实测 1.25~1.48 s，
# 这期间界面完全冻结。而且 _update_row() 是线性扫描 item(i,0).text()，
# 150 并发时 worker 每秒推 ~300 个事件、命中第 8000 行要 11 ms/次 →
# 事件队列越堆越长，点停止/切页全卡住。
#
# 改成模型驱动 + 惰性算单元格：
#   · set_data 只搬 key/state 引用（1.6 万行 ~7 ms），不建任何 item
#   · data() 里按 Qt 实际要画的行现算（屏幕上就几十行），算完缓存在 rows[r]
#   · _update_row 走 _pos 字典 O(1)，不再线性扫描
# 实测 refresh_table 1.48 s → 0.22 s，_update_row 15 ms → 0.007 ms。
def cells_for(key, st, bucket=None):
    """一个账号行在表格里显示的 11 个单元格文本。"""
    try:
        vals = column_values(key, st)
    except Exception:
        vals = {}
    info = st.get('last_error') or ''
    b = bucket if bucket is not None else (st.get('bucket', '') or '')
    return [str(vals.get('mail', key) or ''), str(vals.get('password', '') or ''),
            str(st.get('mail_password', '') or ''),
            str(vals.get('sdkUid', '') or ''),
            str(vals.get('roleId', '') or ''), str(vals.get('level', '') or ''),
            str(vals.get('combination', '') or ''), str(vals.get('resources', '') or ''),
            str(BUCKET_LABELS.get(b, b) if b else ''),
            str(vals.get('time', '') or ''), str(info)[:200]]


class AccountTableModel(QtCore.QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.keys = []          # row -> key
        self.states = []        # row -> state dict（store 里的活引用）
        self.rows = []          # row -> [cell str x N] 或 None（还没画到）
        self._pos = {}          # key -> row

    # ---- Qt 接口
    def rowCount(self, parent=None):
        return len(self.keys)

    def columnCount(self, parent=None):
        return len(COLS)

    def _row(self, r):
        row = self.rows[r]
        if row is None:
            try:
                row = cells_for(self.keys[r], self.states[r])
            except Exception:
                row = [''] * len(COLS)
            self.rows[r] = row
        return row

    def data(self, idx, role=QtCore.Qt.DisplayRole):
        try:
            if not idx.isValid():
                return None
            r, c = idx.row(), idx.column()
            if r < 0 or r >= len(self.keys) or c < 0 or c >= len(COLS):
                return None
            if role in (QtCore.Qt.DisplayRole, QtCore.Qt.ToolTipRole):
                return self._row(r)[c]
        except Exception:
            pass
        return None

    def headerData(self, sec, orient, role=QtCore.Qt.DisplayRole):
        if (role == QtCore.Qt.DisplayRole and orient == QtCore.Qt.Horizontal
                and 0 <= sec < len(COLS)):
            return COLS[sec]
        return None

    def flags(self, idx):
        return QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable

    # ---- 自用接口
    def set_data(self, keys, states):
        self.beginResetModel()
        self.keys = keys
        self.states = states
        self.rows = [None] * len(keys)
        self._pos = {k: i for i, k in enumerate(keys)}
        self.endResetModel()

    def row_of(self, key):
        return self._pos.get(key, -1)

    def key_at(self, row):
        if 0 <= row < len(self.keys):
            return self.keys[row]
        return ''

    def update_row(self, key, bucket, role, info):
        r = self._pos.get(key)
        if r is None or r < 0 or r >= len(self.keys):
            return False
        row = self._row(r)          # 没画过的行也顺手建出来（150 个在跑的号很便宜）
        row[COL_STATE] = BUCKET_LABELS.get(bucket, bucket)
        if role:
            row[COL_ROLE] = str(role)
        row[COL_INFO] = str(info)[:200]
        self.dataChanged.emit(self.index(r, 0), self.index(r, len(COLS) - 1))
        return True

    def update_rows(self, upd):
        """批量更新（upd: {key: (bucket, role, info)}），只发一次 dataChanged。

        逐个 update_row 会 emit 150 次 dataChanged → 视图重画 150 次，
        实测 GUI 事件循环卡 1.2 s。合成一段 range 只重画一次。
        """
        if not upd:
            return 0
        rs = []
        for key, tup in upd.items():
            r = self._pos.get(key)
            if r is None or r < 0 or r >= len(self.keys):
                continue
            try:
                bucket, role, info = tup
            except Exception:
                continue
            row = self._row(r)
            row[COL_STATE] = BUCKET_LABELS.get(bucket, bucket)
            if role:
                row[COL_ROLE] = str(role)
            row[COL_INFO] = str(info)[:200]
            rs.append(r)
        if rs:
            self.dataChanged.emit(self.index(min(rs), 0),
                                  self.index(max(rs), len(COLS) - 1))
        return len(rs)


# ============================================================ 日志桥
class LogBridge(QtCore.QObject):
    sig = QtCore.pyqtSignal(str)


LOG_BRIDGE = LogBridge()


def ui_log(msg):
    LOG_BRIDGE.sig.emit(msg)


# ============================================================ 运行线程
class RunnerThread(QtCore.QThread):
    sig_row = QtCore.pyqtSignal(str, str, str, str)
    sig_rows = QtCore.pyqtSignal(object)      # 批量：{key: (bucket, role, info)}
    sig_done = QtCore.pyqtSignal()
    sig_prog = QtCore.pyqtSignal(int, int)

    def __init__(self, store, kwargs, workers, parent=None):
        super().__init__(parent)
        self.store = store
        self.kwargs = kwargs
        self.workers = workers
        self._runner = None
        self._stop = False
        # 事件合并缓冲：150 worker 每秒能推 ~300 个 worker 事件，逐个 emit 会把
        # GUI 事件队列灌满（实测点停止要等几秒才响应）。这里按 key 只留最新一条，
        # 由 run() 的轮询循环每 0.25 s 批量发一次。
        self._pend_rows = {}
        self._pend_logs = []
        self._pend_lock = threading.Lock()

    def _flush(self):
        """把攒下的事件批量发给 GUI 线程。

        rows 用一次 sig_rows(dict) 发送 —— 之前逐个 sig_row.emit 会触发
        150 次 dataChanged → 150 次重绘，实测事件循环卡 1.2 s/轮。
        合成一次后卡顿降到 0.6 s 以下（剩下是 GC）。
        """
        with self._pend_lock:
            rows = self._pend_rows
            logs = self._pend_logs
            self._pend_rows = {}
            self._pend_logs = []
        if rows:
            self.sig_rows.emit(rows)
        if logs:
            LOG_BRIDGE.sig.emit('\n'.join(logs))

    def run(self):
        done = 0
        total = 0
        try:
            states = dict(self.store.all_states())
            total = sum(1 for st in states.values()
                        if (st.get('bucket') or '') in ('pending', 'unregistered'))
            lim = int(self.kwargs.get('limit') or 0)
            if lim > 0:
                total = min(total, lim)
        except Exception:
            total = 0
        self.sig_prog.emit(0, max(1, total))

        def emit(*ev):
            nonlocal done
            if not ev:
                return
            kind = ev[0]
            payload = ev[1] if len(ev) > 1 else ()
            if kind == 'log':
                w, key, text = payload
                with self._pend_lock:
                    self._pend_logs.append('[%s] %s: %s' % (w, key, text))
                    if len(self._pend_logs) > 2000:
                        del self._pend_logs[:1000]
            elif kind == 'worker':
                w, key, prog, detail = payload
                with self._pend_lock:
                    self._pend_rows[key] = ('running', prog, detail)
            elif kind == 'account_finished':
                w, key = payload
                st = self.store.get(key) or {}
                with self._pend_lock:
                    self._pend_rows[key] = (st.get('bucket', ''),
                                            str(st.get('roleId', '') or ''),
                                            str(st.get('last_error', '') or ''))
                    self._pend_logs.append('[%s] 结束 %s -> %s'
                                           % (w, key, st.get('bucket')))
                done += 1
                self.sig_prog.emit(done, max(1, total))
            elif kind == 'account_error':
                w, key, reason = payload
                with self._pend_lock:
                    self._pend_logs.append('[%s] %s 错误: %s' % (w, key, reason))

        try:
            self._runner = SilverManagerRunner(self.store, emit, **self.kwargs)
            self._runner.start(max(1, self.workers))
            _last_flush = time.time()
            while not self._runner.done():
                if self._stop:
                    self._runner.stop()
                    break
                if time.time() - _last_flush >= 0.25:
                    _last_flush = time.time()
                    self._flush()
                time.sleep(0.1)
        except Exception as e:
            LOG_BRIDGE.sig.emit('运行异常: %s: %s' % (type(e).__name__, e))
        finally:
            try:
                self._flush()
            except Exception:
                pass
            try:
                if self._runner:
                    self._runner.close()
            except Exception:
                pass
            self.sig_done.emit()

    def stop(self):
        self._stop = True
        try:
            if self._runner:
                self._runner.stop()
        except Exception:
            pass


# ============================================================ 异步落盘
# store.save_now() 要把 1.7 万条（60 MB 待用账号.txt）整份重写 → 实测 2.4 秒，
# 期间 GUI 线程完全卡死。以前在「自动导入」「运行结束」「转移账号」里都是同步调，
# 一边跑号一边注册机在写 _incoming.txt，每秒都可能触发一次 → 界面长时间无响应。
# 这里改成后台线程写，GUI 只举手（dirty 标记），不等待。
# 串行化不在这里做：sp_compat 给 save_now() 加了全局锁（GUI 的 saver 和
# sp_compat 的 sp_flush 都会调它）。
class AsyncSaver(object):
    def __init__(self, store):
        self.store = store
        self._wake = threading.Event()
        self._dirty = False                # 只有 request() 过才真写
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name='gui_saver', daemon=True)
        self._thread.start()

    def request(self):
        self._dirty = True
        self._wake.set()

    def save_sync(self):
        """同步落盘（关窗/推送前用）。"""
        self._dirty = False
        try:
            self.store.save_now()
        except Exception:
            pass

    def _loop(self):
        while not self._stop:
            # 等一次请求；超时只是醒来检查 stop，**不写盘**
            self._wake.wait(1.0)
            self._wake.clear()
            if self._stop:
                break
            if not self._dirty:
                continue
            # 合并窗口：请求后等 0.4 s，把连续多次 request 压成一次写
            time.sleep(0.4)
            if self._stop or not self._dirty:
                continue
            self._dirty = False
            try:
                self.store.save_now()
            except Exception:
                pass

    def close(self):
        self._stop = True
        self._wake.set()
        try:
            self._thread.join(5.0)
        except Exception:
            pass


# ============================================================ 主窗口
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('%s v%s' % (APP_NAME, VERSION))
        self.resize(1180, 700)
        self.store = SilverAccountStore(os.path.join(HERE, 'accounts'))
        try:
            self.store.load()
        except Exception:
            pass
        # 后台落盘线程：GUI 线程不再等 2.4 s 的整库重写
        try:
            self._saver = AsyncSaver(self.store)
        except Exception:
            self._saver = None
        self.thread = None
        self._filter = 'pending'
        self._search = ''
        self._filter_btns = {}
        self._rows = {}          # key -> state
        self._running_keys = set()
        self._col_widths_path = os.path.join(HERE, 'config', 'col_widths.json')
        self._settings_path = os.path.join(HERE, 'config', 'gui_settings.json')
        self._build_ui()
        self._load_settings()
        LOG_BRIDGE.sig.connect(self.append_log)
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        # 边跑边注册：注册机把新号写进 accounts/_incoming.txt，这里每秒捡一次。
        # offset 从 0 开始（把之前已写的也捡进来，重复的 import_records 会跳过）。
        self._incoming_path = os.path.join(HERE, 'accounts', '_incoming.txt')
        self._incoming_off = 0
        self._auto_web_busy = False
        self._auto_web_timer = QtCore.QTimer(self)
        self._auto_web_timer.timeout.connect(self._auto_web_tick)
        # 2026-12-18：自动上传已停用（改为只用「立即上传 / 上传自选网页」手动推）
        self._auto_web_timer.stop()
        if self.chk_auto_web.isChecked():
            self.chk_auto_web.blockSignals(True)
            self.chk_auto_web.setChecked(False)
            self.chk_auto_web.blockSignals(False)
        self.chk_auto_web.toggled.connect(self._on_auto_web_toggled)
        # 搜索防抖：停 250 ms 再全库匹配
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_search)
        self.refresh_all()

    def _on_auto_web_toggled(self, on):
        # 自动上传停用：打开也立刻关掉，只留手动推送
        self._auto_web_timer.stop()
        if on:
            self.chk_auto_web.blockSignals(True)
            self.chk_auto_web.setChecked(False)
            self.chk_auto_web.blockSignals(False)
            self.append_log('自动上传已停用：请点「上传自选网页」或双击 web\\立即上传.bat 手动推送')
        else:
            self.append_log('已关闭：自动上传自选网页')

    def _auto_web_tick(self):
        """每 10 分钟检查一次：有变化才推（调 web/silver_watch.py --once）。"""
        if self._auto_web_busy or self._auto_web_timer.isActive() is False:
            return
        if getattr(self, 'thread', None) and self.thread and self.thread.isRunning():
            pass  # 跑号时也照样推（账号库落盘是原子的，watch 只读）
        self._auto_web_busy = True
        script = os.path.join(HERE, 'web', 'silver_watch.py')

        def _work():
            env = dict(os.environ)
            mid = (self.ed_machine.text() or '').strip()
            if mid:
                env['SILVER_MACHINE'] = mid
                # 把 GUI 里的机器号同步写回 machine.txt，避免别的程序（桥接/bat）读旧值
                try:
                    with open(os.path.join(HERE, 'web', 'machine.txt'), 'w', encoding='utf-8') as _f:
                        _f.write(mid + '\n')
                except Exception:
                    pass
            try:
                r = subprocess.run([sys.executable, '-X', 'utf8', script, '--once'],
                                   cwd=os.path.dirname(script), env=env,
                                   capture_output=True, text=True, timeout=600,
                                   encoding='utf-8', errors='replace')
                out = (r.stdout or '') + (r.stderr or '')
                ok = (r.returncode == 0)
            except Exception as e:
                ok, out = False, '%s: %s' % (type(e).__name__, e)
            QtCore.QMetaObject.invokeMethod(
                self, '_auto_web_done', QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, ok), QtCore.Q_ARG(str, out))

        threading.Thread(target=_work, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _auto_web_done(self, ok, out):
        self._auto_web_busy = False
        tail = ' | '.join(str(out or '').splitlines()[-3:])
        if '无变化' not in tail:
            self.append_log('自动上传自选网页：%s  %s' % ('成功' if ok else '失败', tail[:200]))
        if not ok:
            self.append_log('自动上传失败详情：' + (out or '')[-400:])

    # ---------------------------------------------------------- UI
    def _build_ui(self):
        cw = QWidget()
        self.setCentralWidget(cw)
        root = QVBoxLayout(cw)
        root.setContentsMargins(6, 6, 6, 4)
        root.setSpacing(4)

        self.tabs = QTabWidget()
        self.tabs.setFont(QtGui.QFont('Microsoft YaHei', 10))
        root.addWidget(self.tabs, 1)
        self.tab_op = QWidget()
        self.tab_acc = QWidget()
        self.tabs.addTab(self.tab_op, '操作')
        self.tabs.addTab(self.tab_acc, '账号管理')
        self._build_op_tab()
        self._build_acc_tab()

        # 底部状态栏
        bottom = QFrame()
        bottom.setFrameShape(QFrame.StyledPanel)
        bottom.setFixedHeight(26)
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(6, 0, 6, 0)
        bl.setSpacing(16)
        self.lb_ver = QLabel('版本 %s' % VERSION)
        self.lb_total = QLabel('总账号 0')
        self.lb_pending = QLabel('待用 0')
        self.lb_done = QLabel('完成 0')
        self.lb_fail = QLabel('失败 0')
        self.lb_rate = QLabel('时产 0')
        for w in (self.lb_ver, self.lb_total, self.lb_pending, self.lb_done,
                  self.lb_fail, self.lb_rate):
            w.setFont(QtGui.QFont('Microsoft YaHei', 9))
            bl.addWidget(w)
        bl.addStretch(1)
        self.lb_state = QLabel('空闲')
        bl.addWidget(self.lb_state)
        root.addWidget(bottom)

    # ---------------- 操作页 ----------------
    def _build_op_tab(self):
        lay = QVBoxLayout(self.tab_op)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setFont(QtGui.QFont('Consolas', 9))
        self.txt_log.setStyleSheet('QTextEdit{background:#ffffff;color:#222;border:1px solid #a0a0a0;}')
        self.txt_log.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.txt_log.customContextMenuRequested.connect(self._on_log_menu)
        lay.addWidget(self.txt_log, 1)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(18)
        self.progress.setTextVisible(True)
        self.progress.setFormat('%v / %m')
        self.progress.setStyleSheet('QProgressBar{border:1px solid #a0a0a0;background:#f0f0f0;}'
                                    'QProgressBar::chunk{background:#4a9;}')
        lay.addWidget(self.progress)

        # 控制栏
        bar = QHBoxLayout()
        bar.setSpacing(4)

        def mk(text, slot, w=64):
            b = QPushButton(text)
            b.setFixedSize(w, 25)
            b.setFont(QtGui.QFont('Microsoft YaHei', 9))
            b.clicked.connect(slot)
            return b

        self.btn_start = mk('启动', self.on_start, 64)
        self.btn_stop = mk('停止', self.on_stop, 64)
        self.btn_stop.setEnabled(False)
        bar.addWidget(self.btn_start)
        bar.addWidget(self.btn_stop)

        bar.addSpacing(6)
        bar.addWidget(QLabel('线程数:'))
        self.sp_threads = QSpinBox()
        self.sp_threads.setRange(1, 256)
        self.sp_threads.setValue(2)
        self.sp_threads.setFixedWidth(52)
        bar.addWidget(self.sp_threads)

        bar.addWidget(QLabel('账号上限(0=全部):'))
        self.sp_limit = QSpinBox()
        self.sp_limit.setRange(0, 100000)
        self.sp_limit.setValue(0)
        self.sp_limit.setFixedWidth(60)
        bar.addWidget(self.sp_limit)

        bar.addWidget(QLabel('区服:'))
        self.cb_server = QComboBox()
        self.cb_server.addItems(['亚服', '美服', '欧服', '港澳台'])
        self.cb_server.setFixedWidth(80)
        bar.addWidget(self.cb_server)

        bar.addStretch(1)
        lay.addLayout(bar)

        # 第二行：任务开关 + 导入
        bar2 = QHBoxLayout()
        bar2.setSpacing(4)
        self.chk_mail = QCheckBox('领邮件')
        self.chk_signin = QCheckBox('签到')
        self.chk_gacha = QCheckBox('抽卡')
        self.chk_diamond = QCheckBox('钻石兑换')
        self.chk_mail.setChecked(True)
        self.chk_signin.setChecked(True)
        bar2.addWidget(self.chk_mail)
        bar2.addWidget(self.chk_signin)
        bar2.addWidget(self.chk_gacha)
        bar2.addWidget(self.chk_diamond)

        # 创建角色性别：女 / 男 / 随机（建角时随机选一个）
        bar2.addSpacing(4)
        bar2.addWidget(QLabel('建角性别:'))
        self.cb_gender = QComboBox()
        self.cb_gender.addItems(['女', '男', '随机'])
        self.cb_gender.setFixedWidth(64)
        self.cb_gender.setToolTip('新号建角时用的性别：\n'
                                  '女 = 建女主（默认，和作者版一致）\n'
                                  '男 = 建男主\n'
                                  '随机 = 每个号随机选女或男')
        bar2.addWidget(self.cb_gender)

        bar2.addSpacing(8)
        self.chk_log = QCheckBox('写出日志')
        self.chk_log.setChecked(True)
        bar2.addWidget(self.chk_log)

        bar2.addSpacing(8)
        self.btn_import = mk('导入账号', self.on_import, 78)
        self.btn_export = mk('导出当前页', self.on_export, 88)
        bar2.addWidget(self.btn_import)
        bar2.addWidget(self.btn_export)

        self.btn_del = mk('删除选中', self.on_delete_selected, 78)
        self.btn_del.setToolTip('把选中的账号直接删掉（进「删除账号」页，不彻底移除）')
        bar2.addWidget(self.btn_del)

        self.btn_skip = mk('标记跳过主线', self.on_mark_mainline, 104)
        self.btn_skip.setToolTip('把当前账号标记为 mainline_done（老号跳过 436 动作主线回放）')
        bar2.addWidget(self.btn_skip)

        bar2.addSpacing(8)
        self.btn_web = mk('上传自选网页', self.on_web_push, 104)
        self.btn_web.setToolTip('把完成账号里的 5★ 角色/武器推到 GitHub 自选页（web/silver_web_push.py）')
        bar2.addWidget(self.btn_web)

        self.chk_auto_web = QCheckBox('每10分钟自动上传')
        self.chk_auto_web.setEnabled(False)
        self.chk_auto_web.setToolTip('已停用（2026-12-18）：改为只用「上传自选网页」或 web\\立即上传.bat 手动推送。')
        bar2.addWidget(self.chk_auto_web)

        bar2.addSpacing(4)
        self.btn_delgui = mk('删除自选账号', self.on_del_gui, 104)
        self.btn_delgui.setToolTip('打开自选账号删除/提取工具（web/silver_del_gui.py）：\n'
                                   '按编号/机器/角色搜索，提取 邮箱-密码-邮箱密码，从网页删除')
        bar2.addWidget(self.btn_delgui)

        bar2.addSpacing(4)
        self.btn_rebind = mk('换绑邮箱', self.on_rebind_manual, 78)
        self.btn_rebind.setToolTip('手动换绑（给买家换邮箱）：选 1 个账号 → 填买家邮箱 →\n'
                                   '点「① 发送验证码」→ 买家把 6 位码发你 → 填码 → 换绑\n'
                                   '（gmail/qq/163 都行，不用读旧邮箱）')
        bar2.addWidget(self.btn_rebind)

        bar2.addSpacing(8)
        bar2.addWidget(QLabel('机器号:'))
        self.ed_machine = QLineEdit()
        self.ed_machine.setPlaceholderText('3 位数字，如 003（留空=不带号）')
        self.ed_machine.setFixedWidth(130)
        self.ed_machine.setFixedHeight(24)
        self.ed_machine.setMaxLength(24)
        self.ed_machine.setToolTip('本机机器号（3 位数字，如 003、015），写进自选页的 machine 字段，'
                                   '方便在页面上看是谁上传的。\n'
                                   '留空 = 不带机器号（页面上不显示，朋友那版就是这样）。\n'
                                   '机器号只是来源标签：合并按账号编号，撞号或留空都不会互相覆盖。\n'
                                   '改完立刻生效（失去焦点自动存盘）。')
        self.ed_machine.editingFinished.connect(self._save_settings)
        bar2.addWidget(self.ed_machine)

        bar2.addStretch(1)
        lay.addLayout(bar2)

        # 第三行：兑换码
        bar3 = QHBoxLayout()
        bar3.setSpacing(4)
        bar3.addWidget(QLabel('兑换码:'))
        self.ed_redeem = QLineEdit()
        self.ed_redeem.setPlaceholderText('多个用英文逗号分隔，留空=不兑换')
        self.ed_redeem.setFixedHeight(24)
        bar3.addWidget(self.ed_redeem, 1)
        lay.addLayout(bar3)

        # 第四行：中控（可选）
        bar4 = QHBoxLayout()
        bar4.setSpacing(4)
        self.chk_center = QCheckBox('启用中控')
        self.chk_center.setToolTip('勾上后从这个中控领号/回传结果（中控先启动服务）')
        bar4.addWidget(self.chk_center)
        bar4.addWidget(QLabel('地址:'))
        self.ed_center_host = QLineEdit('127.0.0.1')
        self.ed_center_host.setFixedWidth(120)
        bar4.addWidget(self.ed_center_host)
        bar4.addWidget(QLabel('端口:'))
        self.sp_center_port = QSpinBox()
        self.sp_center_port.setRange(1, 65535)
        self.sp_center_port.setValue(18765)
        self.sp_center_port.setFixedWidth(70)
        bar4.addWidget(self.sp_center_port)
        bar4.addWidget(QLabel('Key:'))
        self.ed_center_key = QLineEdit()
        self.ed_center_key.setPlaceholderText('中控界面的 API Key')
        self.ed_center_key.setEchoMode(QLineEdit.Password)
        bar4.addWidget(self.ed_center_key, 1)
        lay.addLayout(bar4)

        # 第五行：代理池（可选，每行一个）
        bar5 = QHBoxLayout()
        bar5.setSpacing(4)
        self.chk_proxy = QCheckBox('启用代理')
        self.chk_proxy.setToolTip('勾上后登录/注册请求走下面的代理池（SOCKS5）')
        bar5.addWidget(self.chk_proxy)
        bar5.addWidget(QLabel('登录代理池:'))
        self.ed_login_proxy = QPlainTextEdit()
        self.ed_login_proxy.setFixedHeight(44)
        self.ed_login_proxy.setFont(QtGui.QFont('Consolas', 8))
        self.ed_login_proxy.setPlaceholderText(
            '每行一个：socks5://user:pass@host:port  或  IP|端口|账号|密码  或  IP:端口')
        bar5.addWidget(self.ed_login_proxy, 1)
        bar5.addWidget(QLabel('游戏代理池:'))
        self.ed_game_proxy = QPlainTextEdit()
        self.ed_game_proxy.setFixedHeight(44)
        self.ed_game_proxy.setFont(QtGui.QFont('Consolas', 8))
        self.ed_game_proxy.setPlaceholderText('同上格式；留空 = 游戏内直连')
        bar5.addWidget(self.ed_game_proxy, 1)
        self.chk_use_game_proxy = QCheckBox('游戏内走代理')
        self.chk_use_game_proxy.setToolTip('勾上后游戏内 TCP 也走游戏代理池；不勾 = 游戏内直连')
        bar5.addWidget(self.chk_use_game_proxy)
        lay.addLayout(bar5)

        # 第六行：边跑边推（上传网站）。协议 runtime 自带 upload_enabled/upload_url/site_api_key，
        # 勾上后每跑完一个号就 GET /api/upload 推一次（带 machine + rid）。
        bar6 = QHBoxLayout()
        bar6.setSpacing(4)
        self.chk_upload = QCheckBox('边跑边推')
        self.chk_upload.setToolTip(
            '勾上后：每跑完一个 5★ 号，立刻上传到下面的「上传地址」（协议 runtime 的 upload 通道）。\n'
            '上传带机器号（取本机「机器号」框）和原编号（roleId），页面能对上本地账本。\n'
            '服务器地址示例：http://43.129.236.113/api/upload')
        bar6.addWidget(self.chk_upload)
        bar6.addWidget(QLabel('上传地址:'))
        self.ed_upload_url = QLineEdit()
        self.ed_upload_url.setPlaceholderText('http://43.129.236.113/api/upload')
        self.ed_upload_url.setFixedHeight(24)
        bar6.addWidget(self.ed_upload_url, 1)
        bar6.addWidget(QLabel('API Key:'))
        self.ed_upload_key = QLineEdit()
        self.ed_upload_key.setPlaceholderText('服务器的 api_key')
        self.ed_upload_key.setFixedHeight(24)
        self.ed_upload_key.setFixedWidth(180)
        bar6.addWidget(self.ed_upload_key)
        lay.addLayout(bar6)

        # 第七行（12-21 作者新版）：五星保留门槛 + 不使用武器券
        bar7 = QHBoxLayout()
        bar7.setSpacing(4)
        bar7.addWidget(QLabel('保留五星英雄数（0=不限制）:'))
        self.sp_min_five = QSpinBox()
        self.sp_min_five.setRange(0, 20)
        self.sp_min_five.setValue(0)
        self.sp_min_five.setFixedWidth(52)
        self.sp_min_five.setToolTip(
            '作者 12-21 新参数 min_five_stars：抽完五星统计确认后，\n'
            '五星角色数低于这个数 → 该号不保留（直接进「删除账号」页，不上传）。\n'
            '0 = 不限制（旧行为）。')
        bar7.addWidget(self.sp_min_five)
        self.chk_no_weapon_ticket = QCheckBox('不使用武器券')
        self.chk_no_weapon_ticket.setToolTip(
            '作者 12-21 新参数 hold_weapon_tickets：勾上后武器券先攒着，\n'
            '没抽到限定角色 1501 时不抽武器池。')
        bar7.addWidget(self.chk_no_weapon_ticket)
        lay.addLayout(bar7)

        # 第八行（12-21 作者新版）：代理 API + 每次提取数量
        bar8 = QHBoxLayout()
        bar8.setSpacing(4)
        bar8.addWidget(QLabel('登录/注册代理 API:'))
        self.ed_login_proxy_api = QLineEdit()
        self.ed_login_proxy_api.setPlaceholderText(
            'GET 该地址取代理（ip:port 每行一个）；按线程数自动取多个，追加进上面的登录代理池（留空=不用）')
        self.ed_login_proxy_api.setFixedHeight(24)
        bar8.addWidget(self.ed_login_proxy_api, 1)
        bar8.addWidget(QLabel('每次:'))
        self.sp_proxy_batch = QSpinBox()
        self.sp_proxy_batch.setRange(1, 2000)
        self.sp_proxy_batch.setValue(200)
        self.sp_proxy_batch.setFixedWidth(64)
        self.sp_proxy_batch.setToolTip('每次从代理 API 拉多少个（1~2000，默认 200）')
        bar8.addWidget(self.sp_proxy_batch)
        lay.addLayout(bar8)

    # ---------------- 账号管理页 ----------------
    def _build_acc_tab(self):
        lay = QVBoxLayout(self.tab_acc)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)

        # 状态标签
        tabbar = QHBoxLayout()
        tabbar.setSpacing(4)
        for key in BUCKETS:
            b = QPushButton(BUCKET_TEXT[key])
            b.setFixedHeight(28)
            b.setCheckable(True)
            b.setFont(QtGui.QFont('Microsoft YaHei', 9))
            b.setStyleSheet('QPushButton{border:1px solid #a0a0a0;background:#f5f5f5;}'
                            'QPushButton:checked{background:#fff;border-bottom:2px solid #4a9;font-weight:bold;}')
            b.clicked.connect(lambda _, k=key: self._set_filter(k))
            self._filter_btns[key] = b
            tabbar.addWidget(b, 1)
        lay.addLayout(tabbar)

        # 搜索
        sb = QHBoxLayout()
        sb.setSpacing(4)
        sb.addWidget(QLabel('搜索:'))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText('账号 / 角色ID / 平台UID / 资源 / 失败原因（空格分隔，模糊匹配）')
        self.ed_search.setFixedHeight(26)
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(self._on_search_changed)
        sb.addWidget(self.ed_search, 1)
        self.btn_usable = QPushButton('筛出可用号')
        self.btn_usable.setFixedHeight(24)
        self.btn_usable.setFont(QtGui.QFont('Microsoft YaHei', 9))
        self.btn_usable.setToolTip(
            '在「失败账号」页里找出「异常转失败」的号并选中：\n'
            '· 近 3 天 app.log 里出现过进展行（建角完成/主线/抽卡/进入世界/签到…）\n'
            '  但现在在失败页的号 —— 跑得动却被异常推进失败页；\n'
            '· 有角色ID 或 平台UID + 没跑过（等级、完成时间空）；\n'
            '· 失败原因不是终态（封号1063 / 账号不存在40 / 密码错45 都排掉）\n'
            '选中后 右键 → 转移至 → 待用账号 就能重跑。')
        self.btn_usable.clicked.connect(self.on_pick_usable_failed)
        sb.addWidget(self.btn_usable)
        self.lb_hint = QLabel('')
        self.lb_hint.setStyleSheet('color:#4a9;')
        sb.addWidget(self.lb_hint)
        lay.addLayout(sb)

        # 表格（模型驱动：1.7 万行也只画可见几十行，切页毫秒级）
        self.model = AccountTableModel(self)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.model)
        hh = self.table.horizontalHeader()
        for i, w in enumerate(COL_W):
            hh.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, w)
        hh.setStretchLastSection(True)
        hh.setSectionsClickable(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setFont(QtGui.QFont('Consolas', 9))
        self.table.setWordWrap(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setStyleSheet('QTableView{gridline-color:#d0d0d0;}'
                                 'QHeaderView::section{background:#f0f0f0;border:1px solid #d0d0d0;padding:3px;}')
        self.table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_menu)
        self._load_col_widths()
        lay.addWidget(self.table, 1)

    # ============================================================ 日志
    def append_log(self, msg):
        # 信号量大的时候 RunnerThread 会把多条日志用 \n 拼成一条批量发过来
        # （减少跨线程排队），这里逐行补时间戳。
        msg = str(msg)
        if '\n' in msg:
            ts = time.strftime('%H:%M:%S')
            line = '\n'.join('[%s] %s' % (ts, x) for x in msg.split('\n'))
        else:
            line = '[%s] %s' % (time.strftime('%H:%M:%S'), msg)
        self.txt_log.append(line)
        # 界面日志只留最近 4000 行：60 并发跑久了 QTextEdit 会涨到几十万行，
        # Qt 渲染越来越慢、内存一路涨（实测 65k 行 / 585MB）。文件日志不受影响。
        try:
            if self.txt_log.document().blockCount() > 4000:
                cur = self.txt_log.textCursor()
                cur.movePosition(cur.Start)
                cur.movePosition(cur.Down, cur.KeepAnchor, 1000)
                cur.removeSelectedText()
                cur.deleteChar()
                self.txt_log.setTextCursor(cur)
        except Exception:
            pass
        if getattr(self, 'chk_log', None) and self.chk_log.isChecked():
            try:
                d = os.path.join(HERE, 'log')
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'app.log'), 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
            except Exception:
                pass

    def _on_log_menu(self, pos):
        m = QMenu(self)
        a_copy = m.addAction('Copy')
        a_all = m.addAction('Copy All')
        a_clear = m.addAction('Clear')
        act = m.exec_(self.txt_log.viewport().mapToGlobal(pos))
        if act == a_copy:
            self.txt_log.copy()
        elif act == a_all:
            QApplication.clipboard().setText(self.txt_log.toPlainText())
        elif act == a_clear:
            self.txt_log.clear()

    # ============================================================ 落盘助手
    def _save_async(self):
        """请求后台落盘（GUI 线程立刻返回）。"""
        try:
            if self._saver is not None:
                self._saver.request()
                return
        except Exception:
            pass
        try:
            self.store.save_now()
        except Exception:
            pass

    # ============================================================ 设置持久化
    def _load_settings(self):
        try:
            if os.path.isfile(self._settings_path):
                # 12-27 004：设置文件被写成半截/空（非原子写 + 更新/强杀撞上）→ json.load 抛异常
                # 被 except 吞掉 → 界面全变默认值，用户一关窗口就把默认值写回去，配置永久丢失。
                # 这里加一层：读失败就试 .bak，再没有就什么都不改（保持当前界面值）。
                try:
                    d = json.load(open(self._settings_path, encoding='utf-8'))
                except Exception:
                    d = None
                    for _b in (self._settings_path + '.bak',):
                        try:
                            if os.path.isfile(_b):
                                d = json.load(open(_b, encoding='utf-8'))
                                break
                        except Exception:
                            d = None
                    if d is None:
                        raise
                self.sp_threads.setValue(int(d.get('threads', 2)))
                self.sp_limit.setValue(int(d.get('limit', 0)))
                idx = self.cb_server.findText(str(d.get('server', '亚服')))
                if idx >= 0:
                    self.cb_server.setCurrentIndex(idx)
                self.chk_mail.setChecked(bool(d.get('do_mail', True)))
                self.chk_signin.setChecked(bool(d.get('do_signin', True)))
                self.chk_gacha.setChecked(bool(d.get('do_gacha', False)))
                self.chk_diamond.setChecked(bool(d.get('use_diamond', False)))
                _gi = self.cb_gender.findText(str(d.get('gender', '女')))
                if _gi >= 0:
                    self.cb_gender.setCurrentIndex(_gi)
                self.chk_log.setChecked(bool(d.get('write_log', True)))
                self.ed_redeem.setText(str(d.get('redeem', '')))
                self.chk_center.setChecked(bool(d.get('center_enabled', False)))
                self.ed_center_host.setText(str(d.get('center_host', '127.0.0.1')))
                try:
                    self.sp_center_port.setValue(int(d.get('center_port', 18765)))
                except Exception:
                    pass
                self.ed_center_key.setText(str(d.get('center_key', '')))
                self.chk_proxy.setChecked(bool(d.get('proxy_enabled', False)))
                self.ed_login_proxy.setPlainText(str(d.get('login_proxy', '')))
                self.ed_game_proxy.setPlainText(str(d.get('game_proxy', '')))
                self.chk_use_game_proxy.setChecked(bool(d.get('use_game_proxy', False)))
                self.ed_machine.setText(str(d.get('machine', '')))
                self._sync_machine_txt()
                self.chk_auto_web.setChecked(bool(d.get('auto_web', False)))
                self.chk_upload.setChecked(bool(d.get('upload_enabled', False)))
                self.ed_upload_url.setText(str(d.get('upload_url', '') or
                                               'http://43.129.236.113/api/upload'))
                self.ed_upload_key.setText(str(d.get('site_api_key', '')))
                try:
                    self.sp_min_five.setValue(int(d.get('min_five_stars', 0) or 0))
                except Exception:
                    self.sp_min_five.setValue(0)
                self.chk_no_weapon_ticket.setChecked(bool(d.get('hold_weapon_tickets', False)))
                self.ed_login_proxy_api.setText(str(d.get('login_proxy_api', '') or ''))
                try:
                    _pb = int(d.get('proxy_batch', 200) or 200)
                except Exception:
                    _pb = 200
                self.sp_proxy_batch.setValue(max(1, min(2000, _pb)))
        except Exception:
            pass

    def _save_settings(self):
        try:
            os.makedirs(os.path.dirname(self._settings_path), exist_ok=True)
            d = {
                'threads': self.sp_threads.value(),
                'limit': self.sp_limit.value(),
                'server': self.cb_server.currentText(),
                'do_mail': self.chk_mail.isChecked(),
                'do_signin': self.chk_signin.isChecked(),
                'do_gacha': self.chk_gacha.isChecked(),
                'use_diamond': self.chk_diamond.isChecked(),
                'gender': self.cb_gender.currentText(),
                'write_log': self.chk_log.isChecked(),
                'redeem': self.ed_redeem.text(),
                'center_enabled': self.chk_center.isChecked(),
                'center_host': self.ed_center_host.text(),
                'center_port': self.sp_center_port.value(),
                'center_key': self.ed_center_key.text(),
                'proxy_enabled': self.chk_proxy.isChecked(),
                'login_proxy': self.ed_login_proxy.toPlainText(),
                'game_proxy': self.ed_game_proxy.toPlainText(),
                'use_game_proxy': self.chk_use_game_proxy.isChecked(),
                'machine': self.ed_machine.text().strip(),
                'auto_web': self.chk_auto_web.isChecked(),
                'upload_enabled': self.chk_upload.isChecked(),
                'upload_url': self.ed_upload_url.text().strip(),
                'site_api_key': self.ed_upload_key.text().strip(),
                'min_five_stars': self.sp_min_five.value(),
                'hold_weapon_tickets': self.chk_no_weapon_ticket.isChecked(),
                'login_proxy_api': self.ed_login_proxy_api.text().strip(),
                'proxy_batch': self.sp_proxy_batch.value(),
            }
            # 原子写：先写 .tmp 再 os.replace，且留一份 .bak。
            # 12-27 004 就是因为「打开即截断」碰上更新/强杀，gui_settings.json 变全空。
            _tmp = self._settings_path + '.tmp'
            with open(_tmp, 'w', encoding='utf-8') as _f:
                json.dump(d, _f, ensure_ascii=False, indent=1)
            try:
                if os.path.isfile(self._settings_path):
                    import shutil as _sh
                    _sh.copyfile(self._settings_path, self._settings_path + '.bak')
            except Exception:
                pass
            os.replace(_tmp, self._settings_path)
            self._sync_machine_txt()
        except Exception:
            pass

    def _sync_machine_txt(self):
        """GUI 的机器号框 → web/machine.txt（桥接/上传脚本/bat 都读它）。

        以前只有点「上传自选网页」时才写；改了机器号不点上传 → 还是旧号，
        上传（边跑边推）带的就是旧机器号。
        """
        try:
            mid = (self.ed_machine.text() or '').strip()
            if not mid:
                return
            p = os.path.join(HERE, 'web', 'machine.txt')
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                f.write(mid + '\n')
        except Exception:
            pass

    # ============================================================ 过滤/刷新
    def _load_col_widths(self):
        try:
            p = self._col_widths_path
            if os.path.isfile(p):
                w = json.load(open(p, encoding='utf-8'))
                # 列数变了（12-17 加了「邮箱密码」列）→ 旧宽度表会错位，直接忽略
                if len(w) != len(COLS):
                    return
                for i, v in enumerate(w):
                    if i < len(COLS):
                        self.table.setColumnWidth(i, int(v))
        except Exception:
            pass

    def _save_col_widths(self):
        try:
            os.makedirs(os.path.dirname(self._col_widths_path), exist_ok=True)
            w = [self.table.columnWidth(i) for i in range(len(COLS))]
            json.dump(w, open(self._col_widths_path, 'w', encoding='utf-8'))
        except Exception:
            pass

    def _set_filter(self, key):
        self._filter = key
        for k, b in self._filter_btns.items():
            b.setChecked(k == key)
        self.refresh_table()

    # ---------------------------------------------- 失败页筛出「异常转失败的号」
    # 用户 12-31：不要按字段猜，直接看日志 —— 近 3 天 app.log 里出现过
    # 「建角完成 / 主线 / 抽卡 / 进入世界 / 签到 / 邮件 / 兑换码 / 成就 / 教程任务 /
    # 读取槽位」这些进展行的号，说明它当时跑得动；现在却在失败页里 →
    # 就是被异常推进失败页的（网络抖动、106、手动停等），捞出来重跑。
    # 另外加上「有角色 + 没跑过 + 非终态」的号（001 那种建角完还没跑就被停的）。
    _USABLE_TERMINAL = ('BANNED', '1063', 'ACCOUNT_NOT_EXIST', 'code=40',
                        '账号不存在', 'code=45', '账号或密码错误', '密码错误')
    # 日志「进展行」标记（子串，命中一个就算这个号跑过）
    _LOG_PROGRESS_MARKS = ('建角完成:', ': 主线:', ': 抽卡:', '进入世界',
                           ': 签到:', ': 邮件:', ': 兑换码:', ': 成就:',
                           ': 教程任务:', '读取槽位:')

    # 日志「进展行」标记（字节级，快）：命中一个就算这个号跑过
    _LOG_PROGRESS_RE = None

    def _log_progress_keys(self, days=3):
        """扫 app.log 近 days 天，返回「日志里出现过进展行」的账号集合。

        日志只有 HH:MM:SS 没有日期：从尾部往前找时间戳往回跳（>12h）算跨天，
        跳满 days 次就停（那段就是近 days 天的行）。按字节处理 + 一次正则扫，
        220MB 约 2 秒。
        """
        out = set()
        p = os.path.join(HERE, 'log', 'app.log')
        try:
            size = os.path.getsize(p)
        except Exception:
            return out
        max_bytes = 220 * 1024 * 1024
        try:
            with open(p, 'rb') as f:
                if size > max_bytes:
                    f.seek(size - max_bytes)
                    f.readline()
                data = f.read()
        except Exception:
            return out
        lines = data.split(b'\n')
        start = 0
        wraps = 0
        prev_sec = None
        for i in range(len(lines) - 1, -1, -1):
            ln = lines[i]
            if len(ln) > 9 and ln[0] == 91 and ln[3] == 58 and ln[6] == 58:
                try:
                    sec = ((ln[1] - 48) * 10 + (ln[2] - 48)) * 3600 \
                        + ((ln[4] - 48) * 10 + (ln[5] - 48)) * 60 \
                        + ((ln[7] - 48) * 10 + (ln[8] - 48))
                except Exception:
                    continue
                if prev_sec is not None and sec - prev_sec > 12 * 3600:
                    wraps += 1
                    if wraps >= days:
                        start = i + 1
                        break
                prev_sec = sec
        try:
            if self._LOG_PROGRESS_RE is None:
                marks = [x.encode('utf-8') for x in
                         ('主线:', '抽卡:', '进入世界', '签到:', '邮件:',
                          '兑换码:', '成就:', '教程任务:', '建角完成',
                          '读取槽位:')]
                pat_b = (rb'\] \[worker_\d+\] ([^\s:]+@[^\s:]+): (?:'
                         + b'|'.join(re.escape(x) for x in marks) + rb')')
                self.__class__._LOG_PROGRESS_RE = re.compile(pat_b)
            pat = self._LOG_PROGRESS_RE
            body = b'\n'.join(lines[start:])
            for m in pat.finditer(body):
                try:
                    out.add(m.group(1).decode('utf-8', 'replace'))
                except Exception:
                    pass
        except Exception:
            pass
        return out

    def _usable_failed_keys(self):
        """失败桶里「异常转失败」的号：
        ① 近 3 天日志里有进展行（跑过/建过角）但现在在失败页；或
        ② 有角色/平台UID + 没跑过（level、time 空）+ 失败原因非终态。
        两者的失败原因都不能是终态（封号 1063 / 账号不存在 40 / 密码错 45）。
        """
        out = []
        try:
            items = list(self.store.all_states())
        except Exception:
            return out
        try:
            logged = self._log_progress_keys(3)
        except Exception:
            logged = set()
        try:
            self._last_logprog = logged
        except Exception:
            pass
        for k, st in items:
            try:
                if (st.get('bucket') or '') != 'failed':
                    continue
                le = str(st.get('last_error') or '')
                if any(m in le for m in self._USABLE_TERMINAL):
                    continue
                has_role = bool((st.get('roleId') or '').strip()
                                or (st.get('sdkUid') or '').strip())
                lv = str(st.get('level') or '').strip().lower()
                tm = str(st.get('time') or '').strip()
                norun = has_role and lv in ('', 'none') and not tm
                if k in logged or norun:
                    out.append(k)
            except Exception:
                continue
        return out

    def on_pick_usable_failed(self):
        """按钮「筛出可用号」：切到失败页并选中所有还可用的号。"""
        if not self.store:
            return
        keys = self._usable_failed_keys()
        # 失败页总数 / 有角色数（给用户一个明确交代：为什么是 0）
        # 先清掉搜索框：带着搜索条件切到失败页时表格只显示匹配的几行，
        # 选中的号大半不在表里 → 点了像是「没筛出来」。清空后再切页。
        # 注意：setText('') 会触发 textChanged → 250ms 后 _do_search → refresh_table，
        # 那一刷会把 lb_hint 清掉、还可能按「过半就全选」把整页都选上。
        # 所以清空时屏蔽信号并停掉防抖定时器。
        try:
            tb = getattr(self, '_search_timer', None)
            if tb is not None:
                tb.stop()
            if self.ed_search.text():
                self.ed_search.blockSignals(True)
                try:
                    self.ed_search.setText('')
                finally:
                    self.ed_search.blockSignals(False)
            self._search = ''
        except Exception:
            pass
        n_fail = n_role = n_norun = n_log = 0
        logged = getattr(self, '_last_logprog', set()) or set()
        for k, st in self.store.all_states():
            if (st.get('bucket') or '') != 'failed':
                continue
            n_fail += 1
            has_role = bool((st.get('roleId') or '').strip() or (st.get('sdkUid') or '').strip())
            if has_role:
                n_role += 1
                lv = str(st.get('level') or '').strip().lower()
                tm = str(st.get('time') or '').strip()
                if lv in ('', 'none') and not tm:
                    n_norun += 1
            if k in logged:
                n_log += 1
        self._set_filter('failed')
        if not keys:
            self.lb_hint.setText('失败页没有可用号')
            if n_fail == 0:
                self.append_log('筛出可用号：0 个。失败页现在是空的（0 条），没有可筛的号。')
            else:
                self.append_log(
                    '筛出可用号：0 个。失败页共 %d 个（近3天日志里跑过的 %d 个、'
                    '有角色没跑过的 %d 个）—— 都不是「异常转失败」的号。'
                    % (n_fail, n_log, n_norun))
            return
        rows = []
        for k in keys:
            r = self.model.row_of(k)
            if r >= 0:
                rows.append(r)
        try:
            if rows:
                sm = self.table.selectionModel()
                # 全部行都命中 → selectAll()（O(1)）。
                # 其余按「连续行段」合并成范围再 select：15 万行逐行 construct
                # QItemSelection 要几秒~几十秒（笔记本实测 3.6s 卡顿），合并区间后 0.1s。
                if len(rows) >= self.model.rowCount():
                    self.table.selectAll()
                else:
                    rows.sort()
                    sel = QtCore.QItemSelection()
                    start = prev = rows[0]
                    for r in rows[1:]:
                        if r == prev + 1:
                            prev = r
                            continue
                        sel.select(self.model.index(start, 0),
                                   self.model.index(prev, len(COLS) - 1))
                        start = prev = r
                    sel.select(self.model.index(start, 0),
                               self.model.index(prev, len(COLS) - 1))
                    sm.select(sel, QtCore.QItemSelectionModel.ClearAndSelect)
                self.table.scrollTo(self.model.index(rows[0], 0))
        except Exception as e:
            self.append_log('筛出可用号（选中）失败: %s' % e)
        self.lb_hint.setText('可用 %d' % len(keys))
        self.append_log(
            '筛出可用号：%d 个（近3天日志里跑过但现在在失败页 %d 个 + 有角色没跑过 %d 个，'
            '已排掉封号/账号不存在）。已选中 → 右键「转移至 → 待用账号」即可重跑'
            '（失败页共 %d 个）' % (len(keys), n_log, n_norun, n_fail))

    def _on_search_changed(self, text):
        # 防抖：每敲一个字都全库匹配 + 重建模型（1.7 万条），连着打字会卡。
        # 停 250 ms 再刷。
        self._search = (text or '').strip()
        try:
            self._search_timer.start(250)
        except Exception:
            self.refresh_table()

    def _do_search(self):
        self.refresh_table()

    def _match(self, key, st):
        s = self._search
        if not s:
            return True
        parts = [key, st.get('roleId'), st.get('sdkUid'), st.get('combination'),
                 st.get('resources'), st.get('last_error'), st.get('level'),
                 st.get('mail_password'), st.get('female'), st.get('male'),
                 BUCKET_LABELS.get(st.get('bucket', ''), '')]
        hay = ' '.join(str(p) for p in parts if p).lower()
        return all(kw.lower() in hay for kw in s.split())

    def refresh_all(self):
        self.refresh_table()
        self.refresh_stats()

    def refresh_stats(self):
        states = dict(self.store.all_states()) if self.store else {}
        cnt = {}
        done_recent = 0
        now_ts = time.time()
        for k, st in states.items():
            cnt[st.get('bucket', 'pending')] = cnt.get(st.get('bucket', 'pending'), 0) + 1
            if (st.get('bucket') or '') == 'complete':
                t = st.get('time') or ''
                if t:
                    try:
                        tt = time.mktime(time.strptime(t[:19], '%Y-%m-%d %H:%M:%S'))
                        if now_ts - tt <= 3600:
                            done_recent += 1
                    except Exception:
                        pass
        self.lb_total.setText('总账号 %d' % len(states))
        self.lb_pending.setText('待用 %d' % cnt.get('pending', 0))
        self.lb_done.setText('完成 %d' % cnt.get('complete', 0))
        self.lb_fail.setText('失败 %d' % cnt.get('failed', 0))
        self.lb_rate.setText('时产 %d' % done_recent)

    def refresh_table(self):
        if not self.store:
            return
        # 重建前记住选中项和滚动位置：运行中每 5 秒会因行集合变化重建一次，
        # 不清掉选中/滚动，用户选中的行不会「跑掉」。
        try:
            sel_before = set(self._selected_keys())
            v_scroll = self.table.verticalScrollBar().value()
        except Exception:
            sel_before, v_scroll = set(), 0
        states = dict(self.store.all_states())
        self._rows = states
        keys = []
        states_sel = []
        for k, st in states.items():
            b = st.get('bucket', 'pending') or 'pending'
            if self._filter != 'all' and b != self._filter:
                continue
            if not self._match(k, st):
                continue
            keys.append(k)
            states_sel.append(st)
        self.model.set_data(keys, states_sel)
        self.lb_hint.setText('匹配 %d' % len(keys) if self._search else '')
        # 恢复选中 / 滚动
        try:
            if sel_before:
                sm = self.table.selectionModel()
                # 大面积选中（全选/半页以上）直接 selectAll()：逐行 construct
                # QItemSelection 再 sm.select 的代价是每行一个 index，15 万行
                # 实测几十秒（界面未响应）。全选路径是 O(1)。
                if len(sel_before) * 2 >= max(1, len(keys)):
                    self.table.selectAll()
                else:
                    sel = QtCore.QItemSelection()
                    for k in sel_before:
                        r = self.model.row_of(k)
                        if r >= 0:
                            sel.select(self.model.index(r, 0),
                                       self.model.index(r, len(COLS) - 1))
                    if not sel.isEmpty():
                        sm.select(sel, QtCore.QItemSelectionModel.Select)
            if v_scroll:
                self.table.verticalScrollBar().setValue(v_scroll)
        except Exception:
            pass

    def _drain_incoming(self):
        """边跑边注册：读 accounts/_incoming.txt 里新增的行，导入待用库。

        只吃「完整行」（以 \\n 结尾）—— 注册机写一行的瞬间（没换行/没写完）被读到的话，
        旧写法会把半截密码（Abc1 而不是 Abc123456）当成真密码导入，而且 offset 已经
        推进过去，真行反而丢了。现在半行留在 offset 之前，下次再读。
        """
        try:
            p = self._incoming_path
            if not os.path.isfile(p):
                return
            size = os.path.getsize(p)
            if size < self._incoming_off:
                self._incoming_off = 0     # 文件被截断/重建
            if size == self._incoming_off:
                return
            with open(p, 'rb') as f:
                f.seek(self._incoming_off)
                chunk = f.read()
            cut = chunk.rfind(b'\n')
            if cut < 0:
                return                     # 只有半行，等下一次 tick
            data = chunk[:cut + 1]
            # 12-24 笔记本：_incoming.txt 一次涌进 18.6 万行（注册机批量跑），
            # 旧代码把整块一次解析+导入+refresh_table → GUI 卡 468 秒（日志里那条
            # 「自动导入 186423 条新号到待用（新增 0）」前后就是它）。
            # 改成每次最多 2 万行（按字节找换行，保证 offset 对得上），剩下下次 tick 接着吃。
            cap = 20000
            pos = -1
            n_ln = 0
            while n_ln < cap:
                pos = data.find(b'\n', pos + 1)
                if pos < 0:
                    break
                n_ln += 1
            if n_ln >= cap and pos >= 0:
                data = data[:pos + 1]
            self._incoming_off += len(data)
            recs = []
            for ln in data.decode('utf-8', 'replace').splitlines():
                ln = ln.strip()
                if not ln or ln.startswith('#'):
                    continue
                r = parse_any(ln)
                if r and r.get('mail'):
                    recs.append(r)
            if not recs:
                return
            added = self.store.import_records(recs)
            # 全新是重复号（新增 0）时不要每轮都整库落盘 + 重建表格：
            # 186k 行的库一次 save_now 3~10 秒，refresh_all 也要过一遍全库。
            if added:
                self._save_async()
                self.refresh_all()
            if added or len(recs) < 5000:
                self.append_log('自动导入 %d 条新号到待用（新增 %d）' % (len(recs), added))
        except Exception as e:
            try:
                self.append_log('自动导入失败: %s' % e)
            except Exception:
                pass

    def _tick(self):
        # 状态栏每秒刷新一次（运行中也刷）——以前运行中直接 return，
        # 整个 run 期间「完成/待用」数字停在开始那一刻不动。
        self._drain_incoming()
        self.refresh_stats()
        if not (self.thread and self.thread.isRunning()):
            return
        # 运行中每 5 秒检查一次当前页：只有行集合真的变了才重建表格
        # （避免每 5 秒清掉用户正在选中的行）
        now = time.time()
        if now - getattr(self, '_last_run_refresh', 0) >= 5:
            self._last_run_refresh = now
            try:
                states = dict(self.store.all_states())
                want = {k: (st.get('bucket') or '') for k, st in states.items()
                        if (self._filter == 'all' or (st.get('bucket') or 'pending') == self._filter)
                        and self._match(k, st)}
                if want != getattr(self, '_run_rows_sig', None):
                    self._run_rows_sig = want
                    self.refresh_table()
            except Exception:
                pass

    def _update_row(self, key, bucket, role, info):
        # 运行中 worker 线程会不停 emit；槽里抛未捕获异常 = 整个进程 abort（闪退），
        # 所以全部防御。改模型后是 O(1) 查表（原来线性扫描 1.6 万行，最坏 15 ms/次）。
        try:
            self.model.update_row(key, bucket, role, info)
        except Exception:
            pass

    def _update_rows(self, upd):
        """批量更新（RunnerThread._flush 一次发一批）。"""
        try:
            self.model.update_rows(upd)
        except Exception:
            pass

    # ============================================================ 操作
    def on_import(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择账号文件', HERE, '文本文件 (*.txt *.csv);;所有文件 (*.*)')
        if not path:
            return
        raw = open(path, 'rb').read()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gbk', 'replace')
        recs, bad = [], 0
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith('#'):
                continue
            rec = parse_any(ln)
            if rec:
                recs.append(rec)
            else:
                bad += 1
        if not recs:
            # 新版本导出表（Tab 分隔、带表头）也支持
            recs = parse_export_table(text.splitlines()) or []
            if recs:
                bad = 0
        if not recs:
            QMessageBox.warning(self, '提示', '没有解析出账号\n支持格式：邮箱----游戏密码 / 邮箱----游戏密码----邮箱密码----取件链接 / 4段微软token')
            return
        # 作者新版（12-17）：两段格式「邮箱----密码」没有邮箱密码，
        # 导入时问一下要不要补一个「无邮箱密码」占位，让后面能正常导出成 3 段。
        two = [r for r in recs if (r.get('mail') and r.get('password')
                                   and not (r.get('mail_password') or '').strip())]
        if two:
            ans = QMessageBox.question(
                self, '导入待用',
                '检测到 %d 条「邮箱----密码」两段格式\n\n'
                '是否添加「邮箱密码」列（填写为“无邮箱密码”）？\n\n'
                '是：邮箱----密码----无邮箱密码 → 客户端按账号密码登录\n'
                '否：保持两段格式原样导入' % len(two))
            if ans == QMessageBox.Yes:
                for r in two:
                    r['mail_password'] = '无邮箱密码'
        added = self.store.import_records(recs)
        # 已存在但在 deleted/failed 的号：重新导入时恢复成 pending（重新导就是要重跑）
        revived = 0
        for r in recs:
            k = (r.get('mail') or '').strip().lower()
            st = self.store.get(k) if k else None
            if not st:
                continue
            if (st.get('bucket') or '') in ('deleted', 'failed'):
                self.store.mark(k, bucket='pending', last_error='')
                revived += 1
        self._save_async()
        self.refresh_all()
        skipped = int(getattr(self.store, '_last_import_skipped', 0) or 0)
        self.append_log('导入 %d 条，新增 %d 条，恢复 %d 条（deleted/failed→pending），'
                        '跳过 %d 条（已完成/运行中，不重复导入），无法解析 %d（%s）'
                        % (len(recs), added, revived, skipped, bad, path))

    def on_export(self):
        if not self.store:
            return
        # 取件链接来自源文档（库里不存链接字段）
        links = {}
        _home = os.path.expanduser('~')
        _cands = [os.path.join(os.path.join(_home, 'Desktop'), '账号_纯数据_修复.txt'),
                  os.path.join(os.path.join(_home, 'Desktop'), '账号_纯数据.txt'),
                  os.path.join(HERE, 'samples', '注册成功_纯数据.txt')]
        for p in _cands:
            try:
                if not os.path.isfile(p):
                    continue
                raw = open(p, 'rb').read()
                try:
                    t = raw.decode('utf-8-sig')
                except UnicodeDecodeError:
                    t = raw.decode('gbk', 'replace')
                for ln in t.splitlines():
                    parts = ln.strip().split('----')
                    if len(parts) >= 4 and '@' in parts[0] and parts[3].startswith('http'):
                        links.setdefault(parts[0].strip().lower(), parts[3].strip())
            except Exception:
                continue
        rows = []
        for i in range(self.model.rowCount()):
            k = self.model.key_at(i)
            if k:
                st = self._rows.get(k) or {}
                line = format_line(k, st)
                link = links.get(k.lower())
                if link:
                    mp = st.get('mail_password', '') or ''
                    if mp and '----' in line:
                        # mail----pw----mail_pw(----cid----rt) → 在 mail_pw 后插链接
                        seg = line.split('----')
                        if len(seg) >= 3 and not seg[2].startswith('http'):
                            seg.insert(3, link)
                        elif len(seg) == 3:
                            seg.insert(3, link)
                        line = '----'.join(seg)
                    else:
                        line = '%s----%s----%s' % (k, st.get('password', ''), link)
                rows.append(line)
        if not rows:
            QMessageBox.information(self, '提示', '当前页没有账号')
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出当前页', os.path.join(HERE, 'export_%s.txt' % time.strftime('%Y%m%d_%H%M%S')), '文本文件 (*.txt)')
        if not path:
            return
        open(path, 'w', encoding='utf-8-sig').write('\n'.join(rows) + '\n')
        self.append_log('已导出 %d 条 -> %s' % (len(rows), path))

    def on_mark_mainline(self):
        keys = self._selected_keys()
        if not keys:
            QMessageBox.information(self, '提示', '先在表格里选中账号')
            return
        # 只标「等级>=8」的号：等级空/1 的号根本没跑过主线，标了跳过主线就会
        # 进世界等级=1 → 抽卡 2206 → 15 次重登循环 → 卡死（12-22 三台机全中招）。
        ok, skipped = 0, 0
        for k in keys:
            st = self.store.get(k) or {}
            lv = str(st.get('level') or '').strip()
            try:
                lv_ok = lv.isdigit() and int(lv) >= 8
            except Exception:
                lv_ok = False
            if not lv_ok:
                skipped += 1
                continue
            self.store.mark(k, mainline_done=True)
            ok += 1
        self._save_async()
        if ok:
            self.append_log('已把 %d 个账号标记 mainline_done（跳过主线回放）' % ok)
        if skipped:
            self.append_log('跳过 %d 个等级<8/空 的号（它们没跑过主线，标了会卡抽卡）' % skipped)

    def _selected_keys(self):
        # 12-24 笔记本：失败页全选 15 万条后右键/转移 → GUI「未响应」。
        # 根因是 selectedRows() 要给每一行造一个 QModelIndex，184k 行实测 10.2 秒，
        # 而右键菜单弹出前、_move_to 里、refresh_table 恢复选中各调一次 → 30 秒+。
        # selection() 返回的是按 range 组织的 QItemSelection（全选只有 1 个 range），
        # 自己按行号展开 184k 行只要 0.15 秒。
        try:
            sm = self.table.selectionModel()
            sel = sm.selection()
            keys = []
            seen = set()
            for rng in sel:
                r0 = rng.top()
                r1 = rng.bottom()
                for r in range(r0, r1 + 1):
                    k = self.model.key_at(r)
                    if k and k not in seen:
                        seen.add(k)
                        keys.append(k)
            return keys
        except Exception:
            pass
        keys = []
        try:
            for idx in self.table.selectionModel().selectedRows():
                k = self.model.key_at(idx.row())
                if k:
                    keys.append(k)
        except Exception:
            pass
        return keys

    # ---------------------------------------------------------- 上传自选网页
    def on_web_push(self):
        """把完成账号的 5★ 角色/武器推到 GitHub 自选页（独立子进程，不阻塞界面）。"""
        import subprocess
        script = os.path.join(HERE, 'web', 'silver_web_push.py')
        if not os.path.isfile(script):
            QMessageBox.warning(self, '找不到脚本', '缺少：\n%s' % script)
            return
        try:
            if self._saver is not None:
                self._saver.save_sync()
            else:
                self.store.save_now()
        except Exception:
            pass
        self.btn_web.setEnabled(False)
        self.btn_web.setText('推送中…')
        self.append_log('开始上传自选网页（只推 5★ 角色 + 武器）…')

        def _work():
            env = dict(os.environ)
            mid = (self.ed_machine.text() or '').strip()
            if mid:
                env['SILVER_MACHINE'] = mid
                try:
                    with open(os.path.join(HERE, 'web', 'machine.txt'), 'w', encoding='utf-8') as _f:
                        _f.write(mid + '\n')
                except Exception:
                    pass
            try:
                r = subprocess.run([sys.executable, '-X', 'utf8', script],
                                   cwd=os.path.dirname(script), env=env,
                                   capture_output=True, text=True, timeout=900,
                                   encoding='utf-8', errors='replace')
                out = (r.stdout or '') + (r.stderr or '')
                ok = (r.returncode == 0)
            except Exception as e:
                ok, out = False, '%s: %s' % (type(e).__name__, e)
            QtCore.QMetaObject.invokeMethod(
                self, '_web_push_done', QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, ok), QtCore.Q_ARG(str, out))

        threading.Thread(target=_work, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _web_push_done(self, ok, out):
        self.btn_web.setEnabled(True)
        self.btn_web.setText('上传自选网页')
        tail = '\n'.join(str(out or '').splitlines()[-25:])
        self.append_log('上传自选网页：%s' % ('成功' if ok else '失败'))
        if tail:
            self.append_log(tail)
        if ok:
            QMessageBox.information(self, '上传完成',
                                    '已推送到 GitHub 自选页。\n约 30~60 秒后生效：\n'
                                    'https://yue19861210.github.io/mho-ssr/hub/silver-city/\n\n'
                                    + tail)
        else:
            QMessageBox.warning(self, '上传失败', tail or '未知错误')

    def on_del_gui(self):
        """打开自选账号删除/提取工具（独立进程，关掉不影响主界面）。"""
        import subprocess
        script = os.path.join(HERE, 'web', 'silver_del_gui.py')
        if not os.path.isfile(script):
            QMessageBox.warning(self, '找不到脚本', '缺少：\n%s' % script)
            return
        try:
            subprocess.Popen([sys.executable, '-X', 'utf8', script],
                             cwd=os.path.dirname(script))
            self.append_log('已打开自选账号删除工具')
        except Exception as e:
            QMessageBox.warning(self, '打开失败', '%s: %s' % (type(e).__name__, e))

    def on_start(self):
        if self.thread and self.thread.isRunning():
            QMessageBox.information(self, '正在执行', '已有任务在跑，先点【停止】')
            return
        if self._filter in ('running', 'complete', 'failed', 'deleted'):
            # 只跑待用/未注册两类；当前页不是这两类时提醒
            if self._filter != 'pending':
                QMessageBox.information(self, '提示',
                                        '启动只跑【待用账号 / 未注册账号】\n当前是【%s】，请切到待用页再点启动'
                                        % BUCKET_TEXT.get(self._filter, self._filter))
                return
        if not self.store:
            QMessageBox.information(self, '提示', '先导入账号文件')
            return
        # 待用页点启动 = 跑全部待用号（上限只在"全部账号"页生效）
        lim = self.sp_limit.value()
        if self._filter == 'pending' and lim > 0:
            pend_n = sum(1 for _k, _st in self.store.all_states()
                         if (_st.get('bucket') or '') == 'pending')
            if pend_n > lim:
                ans = QMessageBox.question(
                    self, '跑全部待用？',
                    '待用页有 %d 个账号，当前「账号上限」设的是 %d。\n\n'
                    '是 = 跑全部 %d 个待用号\n否 = 只跑 %d 个\n取消 = 不跑'
                    % (pend_n, lim, pend_n, lim))
                if ans == QMessageBox.Cancel:
                    return
                if ans == QMessageBox.Yes:
                    lim = 0
        # 启动前先把设置（机器号 / 上传地址 / API Key）落盘：上传补丁读的是 gui_settings.json
        try:
            self._save_settings()
        except Exception:
            pass
        kwargs = dict(
            limit=lim,
            do_mail=self.chk_mail.isChecked(),
            do_signin=self.chk_signin.isChecked(),
            do_gacha=self.chk_gacha.isChecked(),
            use_diamond=self.chk_diamond.isChecked(),
            redeem_codes=[c.strip() for c in self.ed_redeem.text().split(',') if c.strip()],
            server=self.cb_server.currentText(),
            min_five_stars=self.sp_min_five.value(),
            hold_weapon_tickets=self.chk_no_weapon_ticket.isChecked(),
        )
        # 老 core 不认 min_five_stars / hold_weapon_tickets → 按真实签名剔除，
        # 免得换回旧 core 时 SilverManagerRunner(**kwargs) 抛 unexpected keyword
        try:
            import inspect as _insp
            _sig = _insp.signature(SilverManagerRunner.__init__)
            if 'min_five_stars' not in _sig.parameters:
                kwargs.pop('min_five_stars', None)
            if 'hold_weapon_tickets' not in _sig.parameters:
                kwargs.pop('hold_weapon_tickets', None)
        except Exception:
            pass
        # 建角性别：女 / 男 / 随机（选「随机」时传 '随机'，由 run_flow/gender 那一层处理）
        _g = self.cb_gender.currentText() if getattr(self, 'cb_gender', None) else '女'
        kwargs['gender'] = _g
        # 边跑边推：勾上就传 upload_enabled / upload_url / site_api_key 给 runtime
        if getattr(self, 'chk_upload', None) and self.chk_upload.isChecked():
            _url = (self.ed_upload_url.text() or '').strip()
            _key = (self.ed_upload_key.text() or '').strip()
            if _url:
                kwargs['upload_enabled'] = True
                kwargs['upload_url'] = _url
                kwargs['site_api_key'] = _key
        # 代理池：启用后解析 login/game 两个文本框，传给 runner
        if getattr(self, 'chk_proxy', None) and self.chk_proxy.isChecked():
            try:
                import sp_proxy
                lp = sp_proxy.parse_proxies(self.ed_login_proxy.toPlainText() or '')
                gp = sp_proxy.parse_proxies(self.ed_game_proxy.toPlainText() or '')
                # 12-21 作者新版：登录/注册代理 API —— 给了地址就用 ProxyFeed 包装，
                # 按线程数从 API 自动取代理（每次 sp_proxy_batch 个），用完自动续批。
                _api = (self.ed_login_proxy_api.text() or '').strip() \
                    if hasattr(self, 'ed_login_proxy_api') else ''
                if _api:
                    try:
                        _batch = int(self.sp_proxy_batch.value())
                    except Exception:
                        _batch = 200
                    _batch = max(1, min(2000, _batch))
                    if hasattr(sp_proxy, 'ProxyFeed'):
                        lp = sp_proxy.ProxyFeed(_api, _batch, lp or None)
                        self.append_log(
                            '代理 API 已启用：拉取 %d 个/批 + 静态池 %d 条'
                            % (_batch, len(self.ed_login_proxy.toPlainText() or '')))
                    else:
                        self.append_log('提示：当前 core 无 ProxyFeed（旧版），代理 API 未启用')
                if lp:
                    kwargs['login_pool'] = lp
                if gp:
                    kwargs['game_pool'] = gp
                kwargs['use_game_proxy'] = self.chk_use_game_proxy.isChecked()
                # 1 IP 1 号：只做提示，不再弹窗拦截 —— IP 不够时多余的 worker 会
                # 走直连/复用代理，用户自己权衡（sp_compat._lease_start 也会放行）
                if lp and hasattr(lp, '__len__'):
                    try:
                        import proxy_ips
                        n_ip = proxy_ips.distinct_ips(lp)
                    except Exception:
                        n_ip = len(lp)
                    n_thread = self.sp_threads.value()
                    if n_thread > n_ip:
                        self.append_log(
                            '提示：线程数 %d > 出口 IP 数 %d（代理 %d 行）。'
                            '超出的 %d 个 worker 会复用代理/直连，注意风控。'
                            % (n_thread, n_ip, len(lp), n_thread - n_ip))
            except Exception as _e:
                QMessageBox.warning(self, '代理配置', '代理格式错误：%s' % _e)
                return
        # 中控：启用时把 SilverCenterClient 传进 runner（从中心领号/回传）
        if getattr(self, 'chk_center', None) and self.chk_center.isChecked():
            try:
                from sp_center import SilverCenterClient
                import manager_identity
                import uuid as _uuid
                host = (self.ed_center_host.text() or '127.0.0.1').strip()
                port = int(self.sp_center_port.value())
                key = (self.ed_center_key.text() or '').strip()
                kwargs['center'] = SilverCenterClient(
                    host, port, key,
                    client_id=manager_identity.manager_id(HERE),
                    instance_id=_uuid.uuid4().hex,
                )
            except Exception as _e:
                QMessageBox.warning(self, '中控配置', '中控连接失败：%s' % _e)
                return
        self.thread = RunnerThread(self.store, kwargs, self.sp_threads.value(), self)
        self.thread.sig_rows.connect(self._update_rows)
        self.thread.sig_done.connect(self.on_thread_done)
        self.thread.sig_prog.connect(lambda i, n: (self.progress.setMaximum(max(1, n)),
                                                   self.progress.setValue(i)))
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lb_state.setText('运行中')
        self.thread.start()
        self.append_log('开始运行：并发 %d，上限 %s，区服 %s%s' % (
            self.sp_threads.value(), ('全部' if lim == 0 else lim), self.cb_server.currentText(),
            '，中控 %s:%s' % (self.ed_center_host.text().strip(), self.sp_center_port.value())
            if kwargs.get('center') else ''))

    def on_stop(self):
        if self.thread:
            self.thread.stop()
            self.append_log('请求停止…')

    def on_thread_done(self):
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lb_state.setText('空闲')
        self._save_async()
        self.refresh_all()
        self.append_log('运行结束')

    # ============================================================ 右键菜单
    def _on_table_menu(self, pos):
        m = QMenu(self)
        m.setFont(QtGui.QFont('Microsoft YaHei', 9))
        # 只关心有没有选中：弹出的瞬间不能去枚举选中的行（15 万行要 10 秒）
        try:
            n_sel = 1 if self.table.selectionModel().hasSelection() else 0
        except Exception:
            n_sel = 0
        a_all = m.addAction('全选')
        a_copy = m.addAction('复制账号（账号----游戏密码）')
        a_copy_full = m.addAction('复制账号（账号----游戏密码----邮箱密码）')
        m.addSeparator()
        sub_move = m.addMenu('转移至')
        for b in ('pending', 'complete', 'failed', 'deleted'):
            act = sub_move.addAction(BUCKET_TEXT[b])
            act.triggered.connect(lambda _, bb=b: self._move_to(bb))
        m.addSeparator()
        a_rebind = m.addAction('换绑邮箱（手动填码，给买家换）')
        a_rebind.setToolTip('选 1 个账号 → 填买家邮箱 → 发码 → 买家把 6 位码发你 → 填码换绑\n'
                            '（gmail/qq/163 都行，不用读旧邮箱）')
        a_rebind_auto = m.addAction('换绑邮箱（自动批量，mail.tm → heliwang）')
        a_rebind_auto.setToolTip('把选中的 mail.tm 账号批量换绑到自建的 @heliwang.asia 邮箱\n'
                                 '（新邮箱池：config/rebind_targets.txt）')
        m.addSeparator()
        a_del = m.addAction('删除（移入删除）')
        a_clear = m.addAction('彻底移除记录')
        a_export = m.addAction('导出选中')
        m.addSeparator()
        a_mark = m.addAction('标记 mainline_done')
        m.addSeparator()
        a_dedupe = m.addAction('去重（全库按邮箱 / 按角色ID）')
        a_dedupe.setToolTip('扫全库：同一邮箱（不分大小写）或同一 roleId 的多条只留信息最全的一条\n'
                            '（complete > pending > 其它），其余移除。先弹报告，确认后才写盘')
        for a in (a_copy, a_copy_full, a_del, a_clear, a_export, a_mark, a_rebind, a_rebind_auto):
            a.setEnabled(n_sel > 0)
        sub_move.setEnabled(n_sel > 0)
        act = m.exec_(self.table.viewport().mapToGlobal(pos))
        if act is None:
            return
        if act == a_all:
            self.table.selectAll()
        elif act == a_copy:
            keys = self._selected_keys()
            QApplication.clipboard().setText('\n'.join(
                '%s----%s' % (k, (self._rows.get(k) or {}).get('password', '')) for k in keys))
            self.append_log('已复制 %d 条（账号----游戏密码）' % len(keys))
        elif act == a_copy_full:
            keys = self._selected_keys()
            QApplication.clipboard().setText('\n'.join(
                format_line(k, self._rows.get(k) or {}) for k in keys))
            self.append_log('已复制 %d 条（账号----游戏密码----邮箱密码）' % len(keys))
        elif act == a_rebind:
            self.on_rebind_manual()
        elif act == a_rebind_auto:
            self.on_rebind_selected()
        elif act == a_del:
            self._move_to('deleted')
        elif act == a_clear:
            self._hard_delete()
        elif act == a_export:
            self.on_export()
        elif act == a_mark:
            self.on_mark_mainline()
        elif act == a_dedupe:
            self.on_dedupe_accounts()

    # ============================================================ 去重
    def on_dedupe_accounts(self):
        """全库去重：同一邮箱（strip+lower）或同一 roleId 的多条，只留信息最全的一条。

        保留优先级：complete > pending > unregistered > failed > deleted > running；
        同优先级看字段丰富度（password/mail_password/sdkUid/roleId/level/combination/
        resources/slot 非空个数）；再按 key 长度/字典序稳定排序。
        先弹报告（要删多少、示例），确认才写盘。
        """
        try:
            import collections
            states = dict(self.store.all_states())
            if not states:
                QMessageBox.information(self, '去重', '账号库是空的')
                return

            rank = {'complete': 0, 'pending': 1, 'unregistered': 2, 'failed': 3,
                    'deleted': 4, 'running': 5}
            rich_keys = ('password', 'mail_password', 'mail_client_id',
                         'mail_refresh_token', 'sdkUid', 'roleId', 'level',
                         'combination', 'resources', 'slot')

            def richness(st):
                return sum(1 for k in rich_keys if st.get(k) not in ('', None, [], {}))

            def sort_key(item):
                k, st = item
                return (rank.get(st.get('bucket'), 9), -richness(st), len(k), k)

            # 两轮分组：先按邮箱 lower，再按 roleId（同一 roleId 说明是同一个游戏号）
            drop = {}          # key -> 原因
            groups = []        # (描述, [(key,state), ...])

            by_mail = collections.defaultdict(list)
            for k, st in states.items():
                by_mail[k.strip().lower()].append((k, st))
            for mail, lst in by_mail.items():
                if len(lst) > 1:
                    groups.append(('邮箱重复 %s' % mail, lst))

            by_rid = collections.defaultdict(list)
            for k, st in states.items():
                rid = str(st.get('roleId') or '').strip()
                if rid:
                    by_rid[rid].append((k, st))
            for rid, lst in by_rid.items():
                if len(lst) > 1:
                    groups.append(('角色ID重复 %s' % rid, lst))

            detail = []
            for label, lst in groups:
                ordered = sorted(lst, key=sort_key)
                keep_k, keep_st = ordered[0]
                if keep_k in drop:
                    continue
                for k, st in ordered[1:]:
                    if k == keep_k or k in drop:
                        continue
                    drop[k] = '%s（保留 %s）' % (label, keep_k)
                detail.append((label, keep_k, keep_st.get('bucket'),
                               [(k, st.get('bucket')) for k, st in ordered[1:] if k in drop]))

            if not drop:
                QMessageBox.information(self, '去重', '没有发现重复（按邮箱 / 按角色ID 都无重复）')
                self.append_log('去重检查：无重复（总 %d 条）' % len(states))
                return

            lines = []
            for label, keep_k, kb, drops in detail[:20]:
                lines.append('%s → 保留 %s [%s]，删 %s' % (
                    label, keep_k, kb, ', '.join('%s[%s]' % (k, b) for k, b in drops[:4])))
            if len(detail) > 20:
                lines.append('… 还有 %d 组' % (len(detail) - 20))
            msg = ('发现 %d 条重复，涉及 %d 组。\n\n%s\n\n'
                   '确认删除这 %d 条？\n（保留信息最全的一条，删掉的只从内存移除后整库重写）'
                   % (len(drop), len(detail), '\n'.join(lines), len(drop)))
            if QMessageBox.question(self, '去重确认', msg) != QMessageBox.Yes:
                self.append_log('去重已取消（发现 %d 条重复）' % len(drop))
                return

            for k in drop:
                self.store.accounts.pop(k, None)
            self._save_async()
            self.refresh_all()
            self.append_log('去重完成：删除 %d 条重复，剩余 %d 条'
                            % (len(drop), len(self.store.accounts)))
        except Exception as e:
            QMessageBox.warning(self, '去重失败', str(e)[:300])
            try:
                self.append_log('去重失败: %s' % e)
            except Exception:
                pass

    def _move_to(self, bucket):
        keys = self._selected_keys()
        if not keys:
            return
        for k in keys:
            # 转回待用 = 用户明确要重跑：清掉旧 last_error，
            # 否则下次启动自检又把这些号当死号挪回失败页（12-25 踩过）
            if bucket == 'pending':
                self.store.mark(k, bucket=bucket, last_error='')
            else:
                self.store.mark(k, bucket=bucket)
        self._save_async()
        self.refresh_all()
        self.append_log('已转移 %d 个账号 -> %s' % (len(keys), BUCKET_TEXT.get(bucket, bucket)))

    def _hard_delete(self):
        keys = self._selected_keys()
        if not keys:
            return
        if QMessageBox.question(self, '确认', '彻底移除 %d 个账号记录？不可恢复。\n\n%s' % (len(keys), '\n'.join(keys[:10]))) != QMessageBox.Yes:
            return
        for k in keys:
            self.store.accounts.pop(k, None)
        self._save_async()
        self.refresh_all()
        self.append_log('已移除 %d 条记录' % len(keys))

    # ============================================================ 删除选中（工具栏按钮）
    def on_delete_selected(self):
        """工具栏「删除选中」：把选中的账号移入删除桶（和右键「删除（移入删除）」一样）。"""
        keys = self._selected_keys()
        if not keys:
            QMessageBox.information(self, '提示', '先在表格里选中要删除的账号')
            return
        ans = QMessageBox.question(
            self, '删除选中',
            '把选中的 %d 个账号移入「删除账号」页？\n\n（想彻底移除记录，用右键「彻底移除记录」）'
            % len(keys))
        if ans != QMessageBox.Yes:
            return
        self._move_to('deleted')

    # ============================================================ 换绑邮箱
    def _rebind_targets_path(self):
        return os.path.join(HERE, 'config', 'rebind_targets.txt')

    def _rebind_load_targets(self):
        """新邮箱池：一行一个 邮箱----邮箱密码（也支持只有邮箱）。"""
        p = self._rebind_targets_path()
        if not os.path.isfile(p):
            return []
        out = []
        for ln in open(p, encoding='utf-8-sig', errors='replace'):
            ln = ln.strip()
            if not ln or ln.startswith('#'):
                continue
            parts = ln.split('----')
            addr = parts[0].strip().lower()
            pw = parts[1].strip() if len(parts) > 1 else ''
            if '@' in addr:
                out.append((addr, pw))
        return out

    def _rebind_save_targets(self, items):
        p = self._rebind_targets_path()
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                for addr, pw in items:
                    f.write('%s----%s\n' % (addr, pw))
        except Exception:
            pass

    # ---------------------------------------------------------- 手动换绑（GF2 两步式）
    def on_rebind_manual(self):
        """手动换绑：选 1 个账号 → 填买家邮箱 → 发码 → 买家给码 → 填码换绑。

        和 GF2Offline 的「① 发送验证码 → ② 填码执行绑定」一样：
        不用读旧邮箱、不用 worker，买家邮箱是 gmail/qq/163 都行。
        """
        keys = self._selected_keys()
        if not keys:
            QMessageBox.information(self, '提示', '先在表格里选中一个要换绑的账号')
            return
        if len(keys) > 1:
            QMessageBox.information(self, '提示',
                                    '手动换绑一次只处理 1 个账号（现在选了 %d 个）。\n'
                                    '批量换绑请用「换绑邮箱」自动模式。' % len(keys))
            return
        old_key = keys[0]
        st = self._rows.get(old_key) or self.store.get(old_key) or {}
        game_pw = st.get('password', '')

        dlg = QDialog(self)
        dlg.setWindowTitle('手动换绑邮箱 — %s' % old_key)
        dlg.resize(560, 480)
        lay = QVBoxLayout(dlg)

        # 旧账号信息
        gb_old = QGroupBox('要换绑的账号')
        gl_old = QVBoxLayout(gb_old)
        lb_old = QLabel('%s\n游戏密码：%s' % (old_key, game_pw or '(空)'))
        lb_old.setStyleSheet('color:#333;')
        gl_old.addWidget(lb_old)
        lay.addWidget(gb_old)

        # 买家邮箱
        gb_m = QGroupBox('买家邮箱（要换到的目标）')
        gl_m = QVBoxLayout(gb_m)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel('买家邮箱：'))
        ed_email = QLineEdit()
        ed_email.setPlaceholderText('买家邮箱，如 lihua890216@gmail.com')
        r1.addWidget(ed_email, 1)
        gl_m.addLayout(r1)
        lb_tip = QLabel('支持任意邮箱：QQ / 163 / Gmail / Outlook')
        lb_tip.setStyleSheet('color:#666; font-size:11px;')
        gl_m.addWidget(lb_tip)
        lay.addWidget(gb_m)

        # 第一步：发验证码
        gb_1 = QGroupBox('第一步：发验证码')
        gl_1 = QVBoxLayout(gb_1)
        r1b = QHBoxLayout()
        b_send = QPushButton('① 发送验证码')
        b_send.setFixedHeight(32)
        b_send.setStyleSheet('background:#0a7; color:white; font-weight:bold;')
        r1b.addWidget(b_send, 1)
        b_resend = QPushButton('重发')
        b_resend.setFixedHeight(32)
        b_resend.setFixedWidth(70)
        b_resend.setToolTip('验证码 5 分钟过期，过期了点这个重发（120 秒冷却）')
        r1b.addWidget(b_resend)
        gl_1.addLayout(r1b)
        lb_1 = QLabel('')
        lb_1.setWordWrap(True)
        lb_1.setStyleSheet('color:#666; font-size:11px;')
        gl_1.addWidget(lb_1)
        lay.addWidget(gb_1)

        # 第二步：填码换绑
        gb_2 = QGroupBox('第二步：填码换绑')
        gl_2 = QVBoxLayout(gb_2)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel('验证码：'))
        ed_code = QLineEdit()
        ed_code.setPlaceholderText('6 位验证码')
        ed_code.setFont(QtGui.QFont('Consolas', 14))
        ed_code.setFixedHeight(30)
        r2.addWidget(ed_code, 1)
        gl_2.addLayout(r2)
        b_bind = QPushButton('② 执行换绑（纯协议）')
        b_bind.setFixedHeight(36)
        b_bind.setStyleSheet('background:#b60; color:white; font-size:13px; font-weight:bold;')
        gl_2.addWidget(b_bind)
        lb_2 = QLabel('')
        lb_2.setWordWrap(True)
        lb_2.setStyleSheet('color:#666; font-size:11px;')
        gl_2.addWidget(lb_2)
        lay.addWidget(gb_2)

        # 日志
        gb_l = QGroupBox('日志')
        gl_l = QVBoxLayout(gb_l)
        txtlog = QTextEdit()
        txtlog.setReadOnly(True)
        txtlog.setFont(QtGui.QFont('Consolas', 9))
        txtlog.setFixedHeight(100)
        gl_l.addWidget(txtlog)
        lay.addWidget(gb_l)

        brow = QHBoxLayout()
        brow.addStretch(1)
        b_close = QPushButton('关闭')
        b_close.setFixedSize(90, 30)
        brow.addWidget(b_close)
        lay.addLayout(brow)

        ctx = {'data': None}

        # 工作线程 → 主线程 的回调桥（QObject 在主线程创建，信号跨线程自动排队）
        class _Bridge(QtCore.QObject):
            sig_log = QtCore.pyqtSignal(str)
            sig_sent = QtCore.pyqtSignal(str)
            sig_err1 = QtCore.pyqtSignal(str)
            sig_ok = QtCore.pyqtSignal(str)
            sig_err2 = QtCore.pyqtSignal(str)
            sig_reset_send = QtCore.pyqtSignal()
            sig_reset_bind = QtCore.pyqtSignal()

        br = _Bridge(dlg)

        def log(msg):
            txtlog.append(msg)
            self.append_log(msg)

        br.sig_log.connect(log)

        def _on_sent(email):
            lb_1.setText('✅ 已发送到 %s\n\n让买家查收（可能在垃圾箱），拿到 6 位码填到下面'
                         % email)
            lb_1.setStyleSheet('color:#070; font-size:12px;')

        def _on_err1(msg):
            tip = '❌ 发码失败\n\n%s' % msg
            if 'code=44' in msg or 'MAIL_SEND_ERROR' in msg:
                tip += '\n\ncode=44 = 同一地址 120 秒内发过一次，等两分钟再点「重发」'
            elif 'code=19' in msg:
                tip += '\n\ncode=19 = accessToken 过期（约 15 分钟），关掉重开本窗口再试'
            lb_1.setText(tip)
            lb_1.setStyleSheet('color:#b00; font-size:12px;')

        def _on_ok(email):
            lb_2.setText('✅✅✅ 换绑成功！\n\n新邮箱: %s\n\n库里已改成新邮箱，可直接复制给买家' % email)
            lb_2.setStyleSheet('color:#070; font-size:12px; font-weight:bold;')

        def _on_err2(msg):
            tip = '❌ 换绑失败\n\n%s\n\n常见原因：\n  · 验证码过期（5 分钟，点「重发」再试）\n' % msg
            if 'code=48' in msg:
                tip += '  · code=48 = 码不对或已过期（用最新发的那封，5 分钟内填）\n'
            elif 'code=19' in msg:
                tip += '  · code=19 = accessToken 过期，关掉对话框重开再走一遍\n'
            tip += '  · 邮箱已注册过别的号\n  · 期间又发了一次码（旧的作废了）'
            lb_2.setText(tip)
            lb_2.setStyleSheet('color:#b00; font-size:12px;')

        def _on_reset_send():
            b_send.setEnabled(True)
            b_send.setText('① 发送验证码')

        def _on_reset_bind():
            b_bind.setEnabled(True)
            b_bind.setText('② 执行换绑（纯协议）')

        br.sig_sent.connect(_on_sent)
        br.sig_err1.connect(_on_err1)
        br.sig_ok.connect(_on_ok)
        br.sig_err2.connect(_on_err2)
        br.sig_reset_send.connect(_on_reset_send)
        br.sig_reset_bind.connect(_on_reset_bind)

        def do_send():
            email = ed_email.text().strip().lower()
            if not email or '@' not in email:
                QMessageBox.information(dlg, '邮箱格式不对', '请填完整买家邮箱')
                return
            b_send.setEnabled(False)
            b_send.setText('发送中…')

            def work():
                try:
                    import rebind_lib
                    c = rebind_lib.manual_start(old_key, game_pw, email,
                                                log=lambda m: br.sig_log.emit('[换绑] ' + m))
                    ctx['data'] = c
                    br.sig_log.emit('[换绑] 验证码已发到 %s' % email)
                    br.sig_sent.emit(email)
                except Exception as e:
                    br.sig_log.emit('[换绑] 发码失败: %s' % str(e)[:200])
                    br.sig_err1.emit(str(e)[:200])
                finally:
                    br.sig_reset_send.emit()

            threading.Thread(target=work, daemon=True).start()

        def do_bind():
            email = ed_email.text().strip().lower()
            code = ed_code.text().strip()
            if not ctx['data']:
                QMessageBox.information(dlg, '先发验证码', '先点「① 发送验证码」')
                return
            if email != ctx['data'].get('new'):
                QMessageBox.information(dlg, '邮箱变了', '邮箱改了，请重新点「① 发送验证码」')
                return
            if not code:
                QMessageBox.information(dlg, '缺验证码', '填入验证码')
                return
            b_bind.setEnabled(False)
            b_bind.setText('换绑中…')

            def work():
                try:
                    import rebind_lib
                    rebind_lib.manual_finish(ctx['data'], code,
                                             log=lambda m: br.sig_log.emit('[换绑] ' + m))
                    br.sig_log.emit('[换绑] ★★★ 换绑成功！%s → %s' % (old_key, email))
                    # 换绑成功：store 里改 key（买家邮箱的邮箱密码我们不知道 → 清空）
                    self._ui_rebind_ok(old_key, email, '', st)
                    br.sig_ok.emit(email)
                except Exception as e:
                    br.sig_log.emit('[换绑] 失败: %s' % str(e)[:200])
                    br.sig_err2.emit(str(e)[:200])
                finally:
                    br.sig_reset_bind.emit()

            threading.Thread(target=work, daemon=True).start()

        def do_resend():
            if not ctx['data']:
                QMessageBox.information(dlg, '先发验证码', '先点「① 发送验证码」')
                return
            b_send.setEnabled(False)
            b_send.setText('重发中…')

            def work():
                try:
                    import rebind_lib
                    rebind_lib.manual_send_again(ctx['data'],
                                                 log=lambda m: br.sig_log.emit('[换绑] ' + m))
                    br.sig_sent.emit(ctx['data'].get('new', ''))
                except Exception as e:
                    br.sig_err1.emit(str(e)[:200])
                finally:
                    br.sig_reset_send.emit()

            threading.Thread(target=work, daemon=True).start()

        b_send.clicked.connect(do_send)
        b_resend.clicked.connect(do_resend)
        b_bind.clicked.connect(do_bind)
        b_close.clicked.connect(dlg.reject)
        dlg.exec_()

    def on_rebind_selected(self):
        """右键「换绑邮箱」：把选中的 mail.tm 账号换绑到自建 heliwang 邮箱。"""
        keys = self._selected_keys()
        if not keys:
            return
        targets = self._rebind_load_targets()
        if not targets:
            # 没有目标池 → 让用户粘贴
            text, ok = QInputDialog.getMultiLineText(
                self, '换绑邮箱',
                '粘贴新邮箱池（每行一个：新邮箱----邮箱密码，未注册过的 @heliwang.asia）：\n'
                '会保存到 config/rebind_targets.txt，下次直接用。',
                '')
            if not ok or not (text or '').strip():
                return
            for ln in text.splitlines():
                ln = ln.strip()
                if not ln or ln.startswith('#'):
                    continue
                parts = ln.split('----')
                if '@' in parts[0]:
                    targets.append((parts[0].strip().lower(),
                                    parts[1].strip() if len(parts) > 1 else ''))
            if not targets:
                QMessageBox.information(self, '提示', '没有解析出新邮箱')
                return
            self._rebind_save_targets(targets)

        if len(keys) > len(targets):
            QMessageBox.warning(self, '新邮箱不够',
                                '选中了 %d 个账号，但新邮箱池只有 %d 个。\n'
                                '先补充 config/rebind_targets.txt（每行 新邮箱----邮箱密码）'
                                % (len(keys), len(targets)))
            return
        ans = QMessageBox.question(
            self, '确认换绑',
            '把 %d 个账号换绑到新邮箱？\n\n%s\n\n'
            '换绑后旧地址失效、新地址可登录；每号有 120 秒发码冷却。'
            % (len(keys), '\n'.join('%s → %s' % (k, targets[i][0])
                                     for i, k in enumerate(keys[:8]))
               + ('\n…' if len(keys) > 8 else '')))
        if ans != QMessageBox.Yes:
            return

        # 后台跑，避免界面卡死（每号 ~2-4 分钟）
        self.btn_rebind.setEnabled(False)
        self.append_log('开始换绑 %d 个账号…' % len(keys))

        def _work():
            import rebind_lib
            ok_n = fail_n = 0
            done = []
            for i, k in enumerate(keys):
                st = self._rows.get(k) or self.store.get(k) or {}
                game_pw = st.get('password', '')
                mail_pw = st.get('mail_password', '')
                new_addr, new_pw = targets[i]
                # 12-21：换绑走「不需要旧邮箱验证」的短链路。
                # 新邮箱取码方式按域名自动选：
                #   @heliwang.asia → 自建 worker 取码
                #   qq/163/126/gmail/outlook → IMAP（new_pw 必须是授权码）
                # 其它域名 → 交给 rebind_lib 再判断（会报不知道 IMAP）
                dom = new_addr.rsplit('@', 1)[-1].lower() if '@' in new_addr else ''
                if dom == 'heliwang.asia':
                    new_kind = 'worker'
                elif dom in ('qq.com', 'foxmail.com', '163.com', '126.com',
                             'gmail.com', 'outlook.com', 'hotmail.com', 'live.com'):
                    new_kind = 'imap'
                else:
                    new_kind = 'imap'
                try:
                    r = rebind_lib.rebind(k, game_pw, new_pw, new_addr,
                                          new_kind=new_kind, verify_old=False,
                                          log=lambda m: self._ui_log_async(
                                              '换绑 %s: %s' % (k, m)))
                    # 成功：把旧记录换成新邮箱，字段沿用
                    self._ui_rebind_ok(k, new_addr, new_pw, st)
                    ok_n += 1
                    done.append((k, new_addr))
                    self._ui_log_async('换绑成功 %s → %s' % (k, new_addr))
                except Exception as e:
                    fail_n += 1
                    self._ui_log_async('换绑失败 %s → %s: %s' % (k, new_addr, str(e)[:160]))
            self._ui_rebind_done(ok_n, fail_n)

        threading.Thread(target=_work, daemon=True).start()

    # 跨线程回调（用 invokeMethod 排队到主线程）
    def _ui_log_async(self, msg):
        QtCore.QMetaObject.invokeMethod(
            self, '_rebind_log_slot', QtCore.Qt.QueuedConnection,
            QtCore.Q_ARG(str, msg))

    @QtCore.pyqtSlot(str)
    def _rebind_log_slot(self, msg):
        self.append_log(msg)

    def _ui_rebind_ok(self, old_key, new_addr, new_pw, old_state):
        QtCore.QMetaObject.invokeMethod(
            self, '_rebind_ok_slot', QtCore.Qt.QueuedConnection,
            QtCore.Q_ARG(str, old_key), QtCore.Q_ARG(str, new_addr),
            QtCore.Q_ARG(str, new_pw))

    @QtCore.pyqtSlot(str, str, str)
    def _rebind_ok_slot(self, old_key, new_addr, new_pw):
        try:
            st = dict(self.store.get(old_key) or {})
            st['mail'] = new_addr
            if new_pw:
                st['mail_password'] = new_pw
            else:
                # 手动模式：买家邮箱的邮箱密码我们不知道 → 清掉旧邮箱密码
                st['mail_password'] = ''
            st['password_lost'] = ''
            st['last_error'] = ''
            # 老 key 删掉，新 key 写入（bucket 保持原样）
            self.store.accounts.pop(old_key, None)
            self.store.accounts[new_addr] = st
            self._save_async()
            self.refresh_all()
        except Exception as e:
            self.append_log('换绑后写库失败 %s: %s' % (old_key, e))

    def _ui_rebind_done(self, ok_n, fail_n):
        QtCore.QMetaObject.invokeMethod(
            self, '_rebind_done_slot', QtCore.Qt.QueuedConnection,
            QtCore.Q_ARG(int, ok_n), QtCore.Q_ARG(int, fail_n))

    @QtCore.pyqtSlot(int, int)
    def _rebind_done_slot(self, ok_n, fail_n):
        self.btn_rebind.setEnabled(True)
        self.append_log('换绑结束：成功 %d，失败 %d' % (ok_n, fail_n))
        QMessageBox.information(self, '换绑完成', '成功 %d 个，失败 %d 个' % (ok_n, fail_n))

    def closeEvent(self, ev):
        try:
            self._save_col_widths()
            self._save_settings()
            if self.store:
                # 关窗必须同步写：后台线程可能还没来得及落盘
                try:
                    if self._saver is not None:
                        self._saver.save_sync()
                        self._saver.close()
                    else:
                        self.store.save_now()
                except Exception:
                    pass
            if self.thread and self.thread.isRunning():
                self.thread.stop()
                # QThread 还在跑时窗口析构 → "QThread: Destroyed while thread is still
                # running" → abort（退出码 -1073740791）。必须等它真正退出。
                # runner.close() 是逐线程 join(2s)，20 线程最坏 40s → 上限给 60s。
                waited = 0
                while self.thread.isRunning() and waited < 60000:
                    QApplication.processEvents()
                    self.thread.wait(200)
                    waited += 200
        except Exception:
            pass
        ev.accept()


def _install_excepthook(log_func=None):
    """PyQt5 的槽函数里抛未捕获异常默认会 qFatal → 进程直接 abort（闪退）。
    装一个 excepthook，把异常写进日志而不是让进程死掉。"""
    def _hook(etype, value, tb):
        try:
            import traceback
            text = ''.join(traceback.format_exception(etype, value, tb))
            print(text, file=sys.stderr)
            if log_func:
                log_func('界面异常已拦截: %s: %s' % (etype.__name__, str(value)[:200]))
                log_func(text[-800:])
        except Exception:
            pass
    sys.excepthook = _hook


def main():
    app = QApplication(sys.argv)
    # 单实例锁：两个 GUI 同时开 → 各自把 accounts 读进内存 → 谁 save_now 谁把对方
    # 的进度覆盖掉（12-17 11:58 与 12:08 同时开了两个，480 完成号一度被打回 pending）。
    lock_path = os.path.join(HERE, 'config', 'gui.lock')
    try:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    except Exception:
        pass
    lock = QtCore.QLockFile(lock_path)
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        # QLockFile 只按「PID 存活 + 进程名」判锁，不看命令行。注册机/别的 python
        # 一旦复用了同一个 PID，锁就永远「看着活着」→ 以后永远弹「已经在运行」进不去
        # （001 机器那次「注册机 core 冲突一直占一个进程」就是这么来的）。
        # 这里自己核对命令行：holder 不是 silver_gui → 当陈旧锁删掉重抢。
        if _lock_holder_is_this_app(lock):
            QMessageBox.warning(None, '已经在运行',
                                '已经有一个「白银之城 脱机协议」在跑了。\n\n'
                                '两个窗口同时开会互相覆盖账号状态（一个窗口把进度写回磁盘，\n'
                                '另一个窗口内存里的旧状态再覆盖回去）。\n\n'
                                '先把原来那个关掉，再开这个。')
            return 2
        try:
            lock.removeStaleLockFile()
        except Exception:
            pass
        if not lock.tryLock(100):
            QMessageBox.warning(None, '已经在运行',
                                'config/gui.lock 删不掉，先手动删掉它再开。')
            return 2
    w = MainWindow()
    _install_excepthook(w.append_log)
    w.show()
    rc = app.exec_()
    try:
        lock.unlock()
    except Exception:
        pass
    sys.exit(rc)


def _lock_holder_is_this_app(lock):
    """gui.lock 的 holder 到底是不是真的 silver_gui（查命令行）。

    返回 True = 真是个 GUI 在跑（不能抢锁）；False = 陈旧/被无关 python 复用 PID（可删）。
    """
    try:
        ok, pid, host, appname = lock.getLockInfo()
        if not ok or pid <= 0:
            return False
        if host and os.environ.get('COMPUTERNAME') and host != os.environ['COMPUTERNAME']:
            return False
        import psutil
        try:
            cmd = ' '.join(psutil.Process(pid).cmdline() or []).lower()
        except Exception:
            return False
        return 'silver_gui' in cmd
    except Exception:
        return False


if __name__ == '__main__':
    main()
