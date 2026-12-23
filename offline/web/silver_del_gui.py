# -*- coding: utf-8 -*-
"""silver_del_gui.py —— 白银之城 自选账号删除 / 提取工具（可视化）

用途：
  · 读 GitHub 上 hub/silver-city/data.js（先秒开本地缓存，再后台刷新远端）
  · 按编号 / 机器号 / 角色·武器 搜索筛选（角色下拉 = 只显示拥有该角色的账号），点选账号
  · 【全选筛选结果】可一次勾上整个筛选结果（不止屏幕里的 200 个）
  · 【提取】按编号取 邮箱----游戏密码----邮箱密码（远端 creds.enc + 本机缓存 + 完成账号.txt，逐字段合并）
  · 【删除】只从远端删掉选中编号并推送 GitHub（带本地备份，可撤销）
  · 删除的编号写进共享黑名单（本机 silver_banned.json + 仓库 banned.json），任何机器上传都不会再推回来

用法：双击 web\\删除自选账号.bat
"""
import base64
import json
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
os.chdir(_HERE)

from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QTextEdit, QVBoxLayout, QWidget)

import r2_push as gp
import silver_web_push as sw

DATA_PATH = "hub/silver-city/data.json"      # R2 直出的站点数据（无 1MB 限制）
DATA_PATH_JS = "hub/silver-city/data.js"     # 兼容老仓库
BACKUP = os.path.join(_HERE, "silver_deleted_backup.json")
BAN_FILE = os.path.join(_HERE, "silver_banned.json")
LOCAL_DONE = os.path.join(_ROOT, "accounts", "完成账号.txt")


def parse_site_text(raw):
    """data.json（纯 JSON）或 data.js（window.SILVER_DATA = ...）→ dict"""
    t = (raw or "").strip()
    if not t:
        raise RuntimeError("远端数据为空")
    if t.startswith("{"):
        return json.loads(t)
    m = re.search(r"window\.SILVER_DATA\s*=\s*(\{.*\});?\s*$", t, re.S)
    if not m:
        raise RuntimeError("data.js 格式异常（找不到 window.SILVER_DATA）")
    return json.loads(m.group(1))


def read_site_data(gp, repo, token, fast=False, sha=None):
    """读站点数据：先 data.json，404/空再退回 data.js。返回 dict。"""
    last = None
    for p in (DATA_PATH, DATA_PATH_JS):
        try:
            raw = gp.fetch_file_text(repo, token, p, fast=fast, sha=sha)
            if raw and raw.strip():
                return parse_site_text(raw)
        except Exception as e:
            last = e
            if "404" in str(e) or "Not Found" in str(e):
                continue
            raise
    if last:
        raise last
    raise RuntimeError("读不到站点数据（data.json / data.js 都没有）")


# ══════════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════════
_NAMES = {}
_CODES = {}


def set_catalog(cat):
    """data.js 精简后 role_images 只存 s（角色ID），名字/code 从 catalog 查 —— 建全局查表。"""
    _NAMES.clear()
    _CODES.clear()
    for it in (cat or []):
        nm = str(it.get("name") or "").strip()
        code = str(it.get("code") or "").strip()
        s = str(it.get("s") or "").strip()
        if nm:
            for k in (code, s):
                if k:
                    _NAMES[k] = nm
        if code and s:
            _CODES[s] = code
            _CODES[code] = code


def role_code(r):
    """role_image 的 catalog code（SST_xx）：自身 code 或按 s 查 catalog。"""
    c = str(r.get("code") or "").strip()
    if c:
        return c
    s = str(r.get("s") or "").strip()
    return _CODES.get(s, s)


def role_name(r):
    """一个 role_image 的显示名：优先自身 name，其次 catalog 按 code / s 查。"""
    nm = str(r.get("name") or "").strip()
    if nm:
        return nm
    for k in (r.get("code"), r.get("s")):
        if k and str(k) in _NAMES:
            return _NAMES[str(k)]
    return str(r.get("code") or r.get("s") or "")


def role_label(r):
    """卡片上显示的：名字 + 重复×N。"""
    nm = role_name(r)
    if r.get("dup"):
        nm += " ×%s" % r.get("count", 2)
    return nm


def acct_key(x):
    """唯一 key = code（roleId，一个账号一个号，全局唯一）"""
    return str(x.get("code") if isinstance(x, dict) else x or "").strip()


def load_banned():
    try:
        with open(BAN_FILE, encoding="utf-8") as f:
            return set(json.load(f).get("banned", []))
    except Exception:
        return set()


def save_banned(s):
    with open(BAN_FILE, "w", encoding="utf-8") as f:
        json.dump({"banned": sorted(s)}, f, ensure_ascii=False, indent=1)


def load_local_creds():
    """读本机 accounts\\完成账号.txt → {roleId: (mail, password, mail_password)}。

    只留 邮箱/游戏密码/邮箱密码；返回值只在窗口里显示，绝不写进网页。
    """
    out = {}
    try:
        rows = sw.load_completed(LOCAL_DONE)
    except Exception:
        rows = []
    for r in rows:
        rid = str(r.get("roleId") or "").strip()
        if not rid:
            continue
        out[rid] = (str(r.get("mail") or "").strip(),
                    str(r.get("password") or "").strip(),
                    str(r.get("mail_password") or "").strip())
    return out


def load_all_creds(repo, token, fast=False, remote_text=None):
    """凭据来源（优先级从低到高）：远端 creds.enc → 本机 silver_creds.json 缓存 → 本机完成账号.txt。

    按字段合并：高优先级来源的非空字段覆盖低优先级，空字段不覆盖（避免本地空密码盖掉远端）。
    fast=True 时远端走分支名直取（省一次 head sha 往返）。
    remote_text 已由调用方并行取到时直接传入，不再发网络请求。
    返回 {roleId: (mail, password, mail_password)}。
    """
    out = {}

    def _put(k, v):
        if not isinstance(v, (list, tuple)) or not v:
            return
        k = str(k).strip()
        mail = str(v[0] or "").strip() if len(v) > 0 else ""
        pw = str(v[1] or "").strip() if len(v) > 1 else ""
        mp = str(v[2] or "").strip() if len(v) > 2 else ""
        cur = out.get(k)
        if not cur:
            out[k] = (mail, pw, mp)
        else:
            out[k] = (mail or cur[0], pw or cur[1], mp or cur[2])

    try:
        import silver_creds as sc
        if remote_text is not None:
            pp = sc.get_passphrase(create=False)
            remote = sc.decrypt_map(remote_text, pp) if pp and remote_text.strip() else {}
        else:
            remote = sc.fetch_remote(gp, repo, token, fast=fast)
        for k, v in (remote or {}).items():
            _put(k, v)
    except Exception:
        pass
    try:
        import silver_creds as sc
        for k, v in (sc.load_cache() or {}).items():
            _put(k, v)
    except Exception:
        pass
    for k, v in load_local_creds().items():
        _put(k, v)
    return out


def fetch_remote(fast=True):
    """读站点数据 → dict（账号列表 + repo/token）。

    fast=True：直接用 w 名走（不取 head sha，省一次往返；界面看数据够用）。
    推送/删除路径一律 fast=False（按 etag 取，保证读到的是最新版本）。
    """
    repo, token = gp.load_config()
    if not repo or not token:
        raise RuntimeError("未配置 web/r2_config.json（base + token）")
    d = read_site_data(gp, repo, token, fast=fast)
    return d, repo, token


# ══════════════════════════════════════════════════════════
# 工作线程
# ══════════════════════════════════════════════════════════
class LoadWorker(QThread):
    """后台线程：并行取站点数据 + creds.enc，再合本机凭据 → 别卡 UI，也别串行等。"""
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def run(self):
        try:
            repo, token = gp.load_config()
            if not repo or not token:
                raise RuntimeError("未配置 web/r2_config.json（base + token）")
            last = None
            for attempt in range(4):
                try:
                    d = read_site_data(gp, repo, token)
                    texts = gp.fetch_files_text(repo, token, ["hub/silver-city/creds.enc"])
                    break
                except Exception as e:
                    last = e
                    if attempt < 3:
                        time.sleep(2 + attempt * 2)
            else:
                raise RuntimeError("读远端失败（重试 4 次）：%s" % str(last)[:120])
            try:
                creds = load_all_creds(repo, token, fast=True,
                                       remote_text=texts.get("hub/silver-city/creds.enc"))
            except Exception:
                creds = {}
            self.done.emit({"accounts": d.get("accounts", []),
                            "catalog": d.get("catalog", []),
                            "updated": d.get("updated", ""),
                            "repo": repo, "token": token,
                            "creds": creds})
        except Exception as e:
            self.failed.emit("%s: %s" % (type(e).__name__, e))


class PushWorker(QThread):
    """删除/恢复：先重读远端再改，绝不拿窗口里的旧快照覆盖（否则会挤掉别的机器新推的号）。

    两种模式：
      mode="delete" → 只从远端删掉 codes 里的编号（其余原样保留），并写进共享黑名单
      mode="restore" → 把 accounts 里的记录并回远端，并从黑名单移除
    """
    done = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, repo, token, msg, mode="delete", codes=None, accounts=None):
        super().__init__()
        self.repo = repo
        self.token = token
        self.msg = msg
        self.mode = mode
        self.codes = set(str(c) for c in (codes or []))
        self.accounts = list(accounts or [])

    def _remote(self):
        return read_site_data(gp, self.repo, self.token)

    def _remote_banned(self):
        try:
            raw = gp.fetch_file_text(self.repo, self.token, "hub/silver-city/banned.json", fresh=True)
            return {str(x).strip() for x in json.loads(raw).get("banned", []) if str(x).strip()}
        except Exception:
            return set()

    def _fetch_all(self):
        """并行取 4 个文件（data.json / banned.json / creds.enc / hub/index.html）。"""
        texts = gp.fetch_files_text(
            self.repo, self.token,
            [DATA_PATH, "hub/silver-city/banned.json",
             "hub/silver-city/creds.enc", "hub/index.html"])
        raw = texts.get(DATA_PATH)
        if not raw:
            remote = read_site_data(gp, self.repo, self.token)
        else:
            remote = parse_site_text(raw)
        banned = set()
        if texts.get("hub/silver-city/banned.json"):
            try:
                banned = {str(x).strip() for x in
                          json.loads(texts["hub/silver-city/banned.json"]).get("banned", [])
                          if str(x).strip()}
            except Exception:
                pass
        return remote, banned, texts.get("hub/silver-city/creds.enc"), texts.get("hub/index.html")

    def run(self):
        try:
            last = None
            for attempt in range(6):
                remote, banned, creds_text, html = self._fetch_all()
                banned |= load_banned()
                by_code = {str(a.get("code") or "").strip(): a
                           for a in (remote.get("accounts") or []) if a.get("code")}
                if self.mode == "delete":
                    for c in self.codes:
                        by_code.pop(c, None)
                    banned |= self.codes
                else:  # restore
                    for a in self.accounts:
                        c = acct_key(a)
                        if c:
                            if c not in by_code:   # 远端已有更新的版本就保留远端的，别用旧备份盖掉
                                by_code[c] = a
                            banned.discard(c)
                # 黑名单里的编号一律不留在页面上（除了刚恢复的）
                if self.mode == "delete":
                    for c in list(by_code):
                        if c in banned:
                            by_code.pop(c, None)
                accounts = sorted(by_code.values(), key=lambda x: str(x.get("code")))
                data = {
                    "updated": time.strftime("%Y-%m-%d %H:%M"),
                    "source": "协议完成账号 · 仅 5★ 角色与武器",
                    "notice": "只展示 5★ 角色和武器；同一账号重复持有会标“重复 ×N”；点条目可筛出对应账号（编号=角色ID）。",
                    "catalog": sw.catalog_from_accounts(accounts),
                    "accounts": accounts,
                }
                body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                js = "window.SILVER_DATA = " + body + ";\n"
                files = {
                    "hub/silver-city/data.json": body.encode("utf-8"),
                    "hub/silver-city/data.js": js.encode("utf-8"),
                    "hub/silver-city/banned.json": (
                        json.dumps({"banned": sorted(banned)}, ensure_ascii=False, indent=1)
                        + "\n").encode("utf-8"),
                }
                # 凭据库跟着裁剪（删掉的号凭据也一起删，不留孤儿）
                try:
                    import silver_creds as sc
                    keep = [a.get("code") for a in accounts]
                    remote_c = {}
                    if creds_text:
                        pp = sc.get_passphrase(create=False)
                        if pp:
                            remote_c = sc.decrypt_map(creds_text, pp)
                    local = sc.load_cache()
                    merged = sc.merge_creds(remote_c, local, keep)
                    if merged:
                        blob = sc.encode_for_push(merged)
                        if blob:
                            files["hub/silver-city/creds.enc"] = blob
                except Exception:
                    pass
                # hub 首页的账号数也跟着改，不然删完首页还显示旧数字
                try:
                    if html:
                        html2 = re.sub(r'<span id="silver-count">\d+</span>\s*个亚服[^<]*',
                                       '<span id="silver-count">%d</span> 个亚服账号' % len(accounts),
                                       html)
                        if html2 != html:
                            files["hub/index.html"] = html2.encode("utf-8")
                except Exception:
                    pass
                try:
                    sha = gp.push_files(self.repo, self.token, files,
                                        message=self.msg, branch="main", retries=1)
                    self.done.emit(sha[:10])
                    return
                except RuntimeError as e:
                    s = str(e)
                    if ("422" in s or "409" in s or "fast forward" in s
                            or "网络错误" in s or "冲突" in s) and attempt < 5:
                        last = e
                        time.sleep(1.2 + attempt * 1.2)
                        continue
                    raise
            raise RuntimeError("推送重试 6 次仍失败（最后一次：%s）" % last)
        except Exception as e:
            self.failed.emit("%s: %s" % (type(e).__name__, e))


# ══════════════════════════════════════════════════════════
# 账号卡片
# ══════════════════════════════════════════════════════════
class AccountCard(QFrame):
    toggled = pyqtSignal(str, bool)

    def __init__(self, acc, parent=None):
        super().__init__(parent)
        self.acc = acc
        self.checked = False
        self.setObjectName("card")
        self.setStyleSheet("""
            #card{background:#18202a;border:1px solid #27313d;border-radius:8px;margin:3px}
            #card[sel="true"]{border:2px solid #f0b429;background:#2b2412}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(7)
        self.cb = QCheckBox()
        self.cb.stateChanged.connect(self._on_toggle)
        top.addWidget(self.cb)

        mach = acc.get("machine") or "-"
        mtag = QLabel(mach)
        mtag.setStyleSheet("background:#f0b429;color:#0e1319;font-weight:800;"
                           "font-size:10px;border-radius:4px;padding:1px 6px")
        top.addWidget(mtag)

        anum = QLabel("#" + str(acc.get("code") or ""))
        anum.setStyleSheet("font-size:13px;font-weight:800;font-family:monospace")
        top.addWidget(anum)

        roles = acc.get("role_images") or []
        n5 = len({r.get("s") for r in roles})
        unit = QLabel("条目×%d" % len(roles))
        unit.setStyleSheet("color:#f0b429;font-weight:800;font-size:11px")
        top.addWidget(unit)

        if acc.get("dup"):
            dup = QLabel("含重复")
            dup.setStyleSheet("background:#3a1d1b;color:#ff9a85;font-size:10px;"
                              "border-radius:4px;padding:1px 5px")
            top.addWidget(dup)

        tim = QLabel(str(acc.get("add_time") or ""))
        tim.setStyleSheet("color:#8595a6;font-size:10px")
        top.addWidget(tim)
        top.addStretch(1)
        lay.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(6)
        for r in roles[:14]:
            lb = QLabel()
            lb.setFixedWidth(64)
            lb.setAlignment(Qt.AlignCenter)
            lb.setStyleSheet("background:#0b1016;border-radius:6px;padding:3px;font-size:9.5px")
            lb.setText(role_label(r))
            row.addWidget(lb)
        if len(roles) > 14:
            more = QLabel("+%d" % (len(roles) - 14))
            more.setStyleSheet("color:#8595a6;font-size:10px")
            row.addWidget(more)
        row.addStretch(1)
        lay.addLayout(row)

    def _on_toggle(self, st):
        self.checked = (st == Qt.Checked)
        self.setProperty("sel", "true" if self.checked else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.toggled.emit(acct_key(self.acc), self.checked)

    def set_checked(self, v):
        self.cb.setChecked(v)


# ══════════════════════════════════════════════════════════
# 主窗口
# ══════════════════════════════════════════════════════════
class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("白银之城 自选账号 删除/提取 工具")
        self.resize(1180, 880)
        self.setStyleSheet("""
            QWidget{background:#0e1319;color:#e6ecf3;font-family:"Microsoft YaHei",sans-serif}
            QPushButton{background:#1b242e;border:1px solid #27313d;border-radius:7px;
                        padding:6px 14px;font-size:12px}
            QPushButton:hover{border-color:#f0b429;color:#f0b429}
            QPushButton#danger{background:#2a1615;border-color:#7a3330;color:#f08a80}
            QPushButton#danger:hover{background:#3a1d1b;color:#ff9b93}
            QPushButton#go{background:#14261b;border-color:#2a6a45;color:#6fd39a}
            QPushButton#go:hover{border-color:#3fbf6f;color:#9cf0bb}
            QLineEdit,QComboBox,QTextEdit{background:#0b1016;border:1px solid #27313d;
                        border-radius:7px;padding:6px 10px;font-size:12px;color:#e6ecf3}
            QLineEdit:focus{border-color:#f0b429}
        """)
        self.data = {"accounts": [], "catalog": [], "repo": "", "token": ""}
        self.cards = []
        self.filtered = []
        self.selected = {}
        self.worker = None
        self.push_worker = None
        self.creds = {}
        self.banned = load_banned()
        self._build()
        self.load_data()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(9)

        head = QHBoxLayout()
        t = QLabel("白银之城 自选账号 删除 / 提取")
        t.setStyleSheet("font-size:17px;font-weight:800")
        head.addWidget(t)
        self.lb_stat = QLabel("未加载")
        self.lb_stat.setStyleSheet("color:#8595a6;font-size:11px")
        head.addWidget(self.lb_stat)
        head.addStretch(1)
        self.btn_reload = QPushButton("刷新数据")
        self.btn_reload.clicked.connect(self.load_data)
        head.addWidget(self.btn_reload)
        outer.addLayout(head)

        filt = QHBoxLayout()
        self.ed_q = QLineEdit()
        self.ed_q.setPlaceholderText("搜索：编号 / 机器号 / 角色名（空格分隔多条件）")
        self._q_timer = QTimer(self)
        self._q_timer.setSingleShot(True)
        self._q_timer.setInterval(180)
        self._q_timer.timeout.connect(self.apply_filter)
        self.ed_q.textChanged.connect(lambda _t: self._q_timer.start())
        filt.addWidget(self.ed_q, 1)
        self.cb_mach = QComboBox()
        self.cb_mach.setMinimumWidth(150)
        self.cb_mach.currentIndexChanged.connect(self.apply_filter)
        filt.addWidget(self.cb_mach)
        self.cb_role = QComboBox()
        self.cb_role.setMinimumWidth(170)
        self.cb_role.setToolTip("按角色/武器筛选：选一个就只显示拥有它的账号")
        self.cb_role.currentIndexChanged.connect(self.apply_filter)
        filt.addWidget(self.cb_role)
        self.cb_kind = QComboBox()
        self.cb_kind.addItems(["全部条目", "只看含重复", "只看武器"])
        self.cb_kind.currentIndexChanged.connect(self.apply_filter)
        filt.addWidget(self.cb_kind)
        self.btn_clear = QPushButton("清空筛选")
        self.btn_clear.clicked.connect(self.clear_filter)
        filt.addWidget(self.btn_clear)
        outer.addLayout(filt)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea{border:1px solid #27313d;border-radius:8px}")
        self.holder = QWidget()
        self.list_lay = QVBoxLayout(self.holder)
        self.list_lay.setContentsMargins(6, 6, 6, 6)
        self.list_lay.setSpacing(3)
        self.list_lay.addStretch(1)
        self.scroll.setWidget(self.holder)
        outer.addWidget(self.scroll, 1)

        mid = QHBoxLayout()
        self.lb_sel = QLabel("已选 0 个")
        self.lb_sel.setStyleSheet("background:#2b2412;border:1px solid #f0b429;color:#f0b429;"
                                  "border-radius:6px;padding:4px 10px;font-size:11.5px;font-weight:700")
        mid.addWidget(self.lb_sel)
        self.btn_all = QPushButton("全选筛选结果")
        self.btn_all.setToolTip("把当前筛选出来的账号全部勾上（不止屏幕里显示的 200 个）")
        self.btn_all.clicked.connect(self.select_all_visible)
        mid.addWidget(self.btn_all)
        b_non = QPushButton("取消全选")
        b_non.clicked.connect(self.unselect_all)
        mid.addWidget(b_non)
        mid.addStretch(1)
        self.btn_extract = QPushButton("提取账号密码")
        self.btn_extract.clicked.connect(self.extract_selected)
        mid.addWidget(self.btn_extract)
        self.btn_copy = QPushButton("复制文本")
        self.btn_copy.clicked.connect(self.copy_text)
        mid.addWidget(self.btn_copy)
        self.btn_undo = QPushButton("撤销上次删除")
        self.btn_undo.clicked.connect(self.undo_last)
        mid.addWidget(self.btn_undo)
        self.btn_del = QPushButton("删除选中")
        self.btn_del.setObjectName("danger")
        self.btn_del.clicked.connect(self.delete_selected)
        self.btn_del.setEnabled(False)
        mid.addWidget(self.btn_del)
        outer.addLayout(mid)

        self.txt = QTextEdit()
        self.txt.setReadOnly(True)
        self.txt.setFixedHeight(110)
        self.txt.setPlaceholderText("选中账号后点【提取账号密码】：按编号取 邮箱----游戏密码----邮箱密码（来源：远端 creds.enc + 本机完成账号.txt）")
        outer.addWidget(self.txt)

        self.lb_msg = QLabel("")
        self.lb_msg.setStyleSheet("color:#8595a6;font-size:11px")
        outer.addWidget(self.lb_msg)

    # ══════════ 加载 ══════════
    def load_data(self):
        if self.worker and self.worker.isRunning():
            return
        self.btn_reload.setEnabled(False)
        self.lb_stat.setText("正在读取 GitHub…")
        # 先秒开本地缓存（上次拉到的 data.js + 凭据），再后台刷新远端
        try:
            if not self.data.get("accounts"):
                cached = self._load_cache()
                if cached:
                    self._apply_payload(cached, "缓存")
        except Exception:
            pass
        self.worker = LoadWorker()
        self.worker.done.connect(self._on_loaded)
        self.worker.failed.connect(self._on_load_fail)
        self.worker.start()

    def _cache_path(self):
        return os.path.join(_HERE, "silver_data", "del_gui_cache.json")

    def _load_cache(self):
        try:
            with open(self._cache_path(), encoding="utf-8") as f:
                d = json.load(f)
            if d.get("accounts"):
                # 凭据不进缓存文件（明文落盘没意义）；先用本机完成账号.txt 顶上，远端凭据到了再覆盖
                try:
                    d["creds"] = load_local_creds()
                except Exception:
                    d["creds"] = {}
                return d
        except Exception:
            pass
        return None

    def _save_cache(self, payload):
        try:
            os.makedirs(os.path.dirname(self._cache_path()), exist_ok=True)
            tmp = self._cache_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"accounts": payload.get("accounts", []),
                           "catalog": payload.get("catalog", []),
                           "updated": payload.get("updated", "")}, f,
                          ensure_ascii=False)
            os.replace(tmp, self._cache_path())
        except Exception:
            pass

    def _on_loaded(self, d):
        self._save_cache(d)
        self._apply_payload(d, "远端")

    def _apply_payload(self, d, source="远端"):
        self.data = d
        set_catalog(d.get("catalog") or [])
        if not d.get("repo") or not d.get("token"):
            try:
                repo, token = gp.load_config()
                d["repo"], d["token"] = repo or "", token or ""
            except Exception:
                pass
        self.btn_reload.setEnabled(True)
        if source == "缓存":
            # 缓存里没有远端凭据，用本地完成账号.txt 顶；远端回来会再覆盖一次
            self.creds = d.get("creds") or load_local_creds() or {}
        else:
            self.creds = d.get("creds") or self.creds or {}
        accs = d.get("accounts", [])
        self.lb_stat.setText("共 %d 个账号 · 更新 %s · 凭据 %d 条%s"
                             % (len(accs), d.get("updated", ""), len(self.creds),
                                "（本地缓存，正在刷新…）" if source == "缓存" else ""))
        self._build_mach_filter(accs)
        self.apply_filter()

    def _on_load_fail(self, msg):
        self.btn_reload.setEnabled(True)
        self.lb_stat.setText("读取失败")
        self.lb_msg.setText("❌ " + msg)
        QMessageBox.warning(self, "读取失败", msg)

    def _build_mach_filter(self, accs):
        # 刷新时保留当前选择（不然后台刷新完筛选会被重置）
        cur_mach = self.cb_mach.currentData()
        cur_role = self.cb_role.currentData()
        self.cb_mach.blockSignals(True)
        self.cb_mach.clear()
        self.cb_mach.addItem("全部机器（%d）" % len(accs), "")
        cnt = {}
        for a in accs:
            k = a.get("machine") or ""
            cnt[k] = cnt.get(k, 0) + 1
        for k in sorted(cnt):
            self.cb_mach.addItem("机器 %s（%d）" % (k or "-", cnt[k]), k)
        if cur_mach:
            i = self.cb_mach.findData(cur_mach)
            if i >= 0:
                self.cb_mach.setCurrentIndex(i)
        self.cb_mach.blockSignals(False)
        self._build_role_filter(accs, keep=cur_role)

    def _build_role_filter(self, accs, keep=None):
        """角色/武器下拉：从 catalog 建（没有 catalog 时从账号 role_images 现算）。"""
        self.cb_role.blockSignals(True)
        self.cb_role.clear()
        cat = self.data.get("catalog") or []
        if not cat:
            cat = sw.catalog_from_accounts(accs)
        items = []
        for it in cat:
            nm = str(it.get("name") or "").strip()
            code = str(it.get("code") or "").strip()
            s = str(it.get("s") or "").strip()
            if not nm and not code:
                continue
            cat_name = str(it.get("category") or "").strip()
            if not cat_name:
                cat_name = "武器" if str(s).startswith("12") else "角色"
            label = "%s %s（%d）" % (cat_name, nm or code, int(it.get("accounts") or 0))
            items.append((label, code or s))
        items.sort(key=lambda x: (0 if x[0].startswith("角色") else 1, x[0]))
        self.cb_role.addItem("全部角色/武器（%d）" % len(items), "")
        for label, key in items:
            self.cb_role.addItem(label, key)
        if keep:
            i = self.cb_role.findData(keep)
            if i >= 0:
                self.cb_role.setCurrentIndex(i)
        self.cb_role.blockSignals(False)

    # ══════════ 筛选 / 渲染 ══════════
    def apply_filter(self):
        accs = self.data.get("accounts", [])
        kws = [x for x in self.ed_q.text().lower().split() if x]
        fmach = self.cb_mach.currentData()
        frole = self.cb_role.currentData()
        kind = self.cb_kind.currentIndex()
        res = []
        for a in accs:
            if fmach and (a.get("machine") or "") != fmach:
                continue
            roles = a.get("role_images") or []
            names = [role_name(r) for r in roles]
            if frole and not any((role_code(r) == frole
                                  or str(r.get("s") or "") == frole) for r in roles):
                continue
            if kind == 1 and not a.get("dup"):
                continue
            if kind == 2 and not any(str(r.get("s", "")).startswith("12") for r in roles):
                continue
            if kws:
                hay = ("%s %s %s" % (a.get("code", ""), a.get("machine", ""),
                                     " ".join(str(x) for x in names))).lower()
                if any(k not in hay for k in kws):
                    continue
            res.append(a)
        self._render(res)

    def _render(self, accs):
        self.filtered = list(accs)
        while self.list_lay.count() > 1:
            it = self.list_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        self.cards = []
        MAXN = 200
        for a in accs[:MAXN]:
            card = AccountCard(a)
            card.toggled.connect(self._on_card_toggle)
            if self.selected.get(acct_key(a)):
                card.set_checked(True)
            self.list_lay.insertWidget(self.list_lay.count() - 1, card)
            self.cards.append(card)
        if len(accs) > MAXN:
            more = QLabel("还有 %d 个账号，请用搜索/筛选缩小范围" % (len(accs) - MAXN))
            more.setStyleSheet("color:#8595a6;padding:10px;font-size:11px")
            more.setAlignment(Qt.AlignCenter)
            self.list_lay.insertWidget(self.list_lay.count() - 1, more)
        self.lb_msg.setText("显示 %d 个%s" % (len(accs), "（上限 %d）" % MAXN if len(accs) > MAXN else ""))
        try:
            self.btn_all.setText("全选筛选结果（%d）" % len(accs))
            self.btn_all.setEnabled(len(accs) > 0)
        except Exception:
            pass
        self._refresh_sel()

    def _on_card_toggle(self, key, checked):
        if checked:
            self.selected[key] = True
        else:
            self.selected.pop(key, None)
        self._refresh_sel()

    def _refresh_sel(self):
        n = len(self.selected)
        self.lb_sel.setText("已选 %d 个" % n)
        self.btn_del.setEnabled(n > 0)
        self.btn_del.setText("删除选中（%d）" % n if n else "删除选中")
        self.btn_extract.setEnabled(n > 0)

    def clear_filter(self):
        self.ed_q.clear()
        self.cb_mach.setCurrentIndex(0)
        self.cb_role.setCurrentIndex(0)
        self.cb_kind.setCurrentIndex(0)
        self.apply_filter()

    def select_all_visible(self):
        """全选当前筛选结果（含超出 200 上限没渲染的那些）。"""
        for a in getattr(self, "filtered", []) or []:
            k = acct_key(a)
            if k:
                self.selected[k] = True
        for c in self.cards:
            if not c.cb.isChecked():
                c.cb.setChecked(True)
        self._refresh_sel()

    def unselect_all(self):
        for c in self.cards:
            c.set_checked(False)
        self.selected.clear()
        self._refresh_sel()

    # ══════════ 提取 邮箱---密码---邮箱密码 ══════════
    def _targets(self):
        accs = self.data.get("accounts", [])
        return [a for a in accs if acct_key(a) in self.selected]

    def extract_selected(self):
        targets = self._targets()
        if not targets:
            return
        out_lines = []
        miss = []
        bad = []
        seen_mail = set()
        for a in targets:
            code = acct_key(a)
            cr = self.creds.get(code)
            if not cr:
                miss.append(code)
                continue
            mail, pw, mp = (cr[0] or "").strip(), (cr[1] or "").strip(), (cr[2] or "").strip()
            # 字段里不允许出现 ----（否则导入时列会错位）；缺字段用占位，保证三段格式不错位
            if not mail or "@" not in mail:
                miss.append(code)
                continue
            pw = pw.replace("----", "-").replace("\t", " ")
            mp = mp.replace("----", "-").replace("\t", " ")
            if not pw or not mp:
                bad.append(code)
                if not pw:
                    pw = "无密码"
                if not mp:
                    mp = "无邮箱密码"
            key = mail.lower()
            if key in seen_mail:
                continue
            seen_mail.add(key)
            out_lines.append("%s----%s----%s" % (mail, pw, mp))
        text = "\n".join(out_lines)
        if miss:
            if text:
                text += "\n\n"
            text += "（本机没有这些编号的凭据：%s）" % ", ".join(miss)
        if bad:
            if text:
                text += "\n\n"
            text += "（这些编号凭据不全，已用占位补齐：%s）" % ", ".join(bad)
        if not text:
            text = "本机 完成账号.txt 里找不到这些编号对应的凭据（可能来自另一台机器的数据）"
        self.txt.setPlainText(text)
        msg = "已提取 %d 条" % len(out_lines)
        if miss:
            msg += "，%d 条无凭据" % len(miss)
        if bad:
            msg += "，%d 条凭据不全" % len(bad)
        self.lb_msg.setText(msg + "（格式：邮箱----游戏密码----邮箱密码，可直接粘贴导入）")

    def copy_text(self):
        t = self.txt.toPlainText()
        if not t:
            return
        # 只复制凭据行（邮箱----游戏密码----邮箱密码），不带下面的提示行，粘贴导入不会报错
        lines = [ln for ln in t.splitlines() if ln.count("----") >= 2]
        out = "\n".join(lines) if lines else t
        QApplication.clipboard().setText(out)
        self.lb_msg.setText("已复制 %d 条到剪贴板" % len(lines) if lines else "已复制到剪贴板")

    # ══════════ 删除 ══════════
    def delete_selected(self):
        if not self.selected:
            return
        accs = self.data.get("accounts", [])
        targets = self._targets()
        if not targets:
            return

        lines = []
        for a in targets[:15]:
            names = [role_name(r) for r in (a.get("role_images") or [])]
            lines.append("  [%s] #%s  %d条: %s"
                         % (a.get("machine") or "-", a.get("code"),
                            len(names), ", ".join(str(x) for x in names[:8])))
        if len(targets) > 15:
            lines.append("  ... 还有 %d 个" % (len(targets) - 15))
        msg = ("要删除以下 %d 个账号？\n\n%s\n\n剩余: %d 个\n\n"
               "删除后会推送到 GitHub（约 30~60 秒生效）。\n"
               "删错了可以点【撤销上次删除】恢复；\n"
               "删除的编号会进共享黑名单（banned.json），所有机器下次上传都不会再推上来。"
               % (len(targets), "\n".join(lines), len(accs) - len(targets)))
        if QMessageBox.question(self, "确认删除", msg,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return

        try:
            hist = []
            if os.path.exists(BACKUP):
                with open(BACKUP, encoding="utf-8") as f:
                    hist = json.load(f)
            hist.append({"deleted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                         "accounts": targets})
            with open(BACKUP, "w", encoding="utf-8") as f:
                json.dump(hist, f, ensure_ascii=False, indent=1)
        except Exception as e:
            print("备份失败:", e)

        try:
            b = load_banned()
            for a in targets:
                b.add(acct_key(a))
            save_banned(b)
            self.banned = b
        except Exception as e:
            print("黑名单写入失败:", e)

        del_keys = {acct_key(a) for a in targets}
        self._set_busy(True, "推送中…")
        self.push_worker = PushWorker(
            self.data.get("repo"), self.data.get("token"),
            "silver: delete %d accounts" % len(targets),
            mode="delete", codes=del_keys)
        self.push_worker.done.connect(self._on_push_done)
        self.push_worker.failed.connect(self._on_push_fail)
        self.push_worker.start()

    def _set_busy(self, busy, msg=""):
        self.btn_del.setEnabled(not busy and bool(self.selected))
        self.btn_reload.setEnabled(not busy)
        self.btn_undo.setEnabled(not busy)
        if busy:
            self.lb_msg.setText(msg)

    def _on_push_done(self, info):
        self._set_busy(False)
        self.lb_msg.setText("✅ 删除成功 commit=" + str(info))
        self.selected.clear()
        QMessageBox.information(self, "完成",
                                "✅ 删除成功\n\ncommit: %s\n\n网页 30~60 秒后生效（Ctrl+F5 强刷）" % info)
        self.load_data()

    def _on_push_fail(self, msg):
        self._set_busy(False)
        self.lb_msg.setText("❌ " + msg)
        QMessageBox.warning(self, "推送失败", msg)

    # ══════════ 撤销 ══════════
    def undo_last(self):
        if not os.path.exists(BACKUP):
            QMessageBox.information(self, "提示", "没有可撤销的删除记录")
            return
        try:
            with open(BACKUP, encoding="utf-8") as f:
                hist = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "读取备份失败", str(e))
            return
        if not hist:
            QMessageBox.information(self, "提示", "没有可撤销的删除记录")
            return
        last = hist[-1]
        accs = last.get("accounts", [])
        names = ["#%s [%s]" % (a.get("code"), a.get("machine") or "-") for a in accs[:10]]
        msg = ("恢复 %s 删除的 %d 个账号？\n\n%s\n\n"
               % (last.get("deleted_at"), len(accs), "\n".join(names)))
        if QMessageBox.question(self, "确认撤销", msg,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        cur = self.data.get("accounts", [])
        exist = {acct_key(a) for a in cur}
        restored = [a for a in accs if acct_key(a) not in exist]
        if not restored:
            QMessageBox.information(self, "提示", "这些账号已存在，无需恢复")
            hist.pop()
            with open(BACKUP, "w", encoding="utf-8") as f:
                json.dump(hist, f, ensure_ascii=False, indent=1)
            return
        final = cur + restored
        self._set_busy(True, "恢复中…")
        self.push_worker = PushWorker(
            self.data.get("repo"), self.data.get("token"),
            "silver: restore %d accounts" % len(restored),
            mode="restore", accounts=restored)
        self.push_worker.done.connect(self._on_undo_done)
        self.push_worker.failed.connect(self._on_push_fail)
        self.push_worker.start()

    def _on_undo_done(self, info):
        self._set_busy(False)
        try:
            with open(BACKUP, encoding="utf-8") as f:
                hist = json.load(f)
            if hist:
                removed = hist.pop()
                b = load_banned()
                for a in removed.get("accounts", []):
                    b.discard(acct_key(a))
                save_banned(b)
                self.banned = b
            with open(BACKUP, "w", encoding="utf-8") as f:
                json.dump(hist, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        self.lb_msg.setText("✅ 恢复成功 commit=" + str(info))
        QMessageBox.information(self, "完成", "✅ 恢复成功\n\ncommit: %s" % info)
        self.load_data()


def main():
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
