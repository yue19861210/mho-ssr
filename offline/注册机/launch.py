# -*- coding: utf-8 -*-
"""启动器：负责把任何启动错误显示出来（pythonw 模式下不弹黑框，但会弹错误框）。

由 启动注册机.bat / start.bat 调用。
"""
import os
import sys
import traceback

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)
for p in (os.path.join(BASE, 'core'), BASE):
    if p not in sys.path:
        sys.path.insert(0, p)

OUT_DIR = os.path.join(BASE, 'out')
LOG = os.path.join(OUT_DIR, 'launch_error.log')


def _msgbox(title, text):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(text), str(title), 0x10)
    except Exception:
        print(text)


def check_deps():
    missing = []
    for mod, pipname in (('PyQt5', 'PyQt5'), ('requests', 'requests'), ('Crypto', 'pycryptodome')):
        try:
            __import__(mod)
        except Exception:
            missing.append(pipname)
    return missing


def _python_exe():
    """pythonw 下拿到同目录的 python.exe（pip 有输出）"""
    py = sys.executable
    if py.lower().endswith('pythonw.exe'):
        cand = py[:-len('pythonw.exe')] + 'python.exe'
        if os.path.isfile(cand):
            return cand
    return py


def _auto_pip(missing):
    """缺依赖时尝试自动 pip 安装。"""
    import subprocess
    py = _python_exe()
    for pkg in missing:
        try:
            subprocess.run([py, '-m', 'pip', 'install', pkg],
                           capture_output=True, text=True, timeout=300)
        except Exception:
            pass


def main():
    missing = check_deps()
    if missing:
        # 先试着自动装（大部分情况能自己搞定）
        _auto_pip(missing)
        # 重新检查
        missing = check_deps()
        if missing:
            msg = ('缺少依赖库：' + '、'.join(missing) +
                   '\n\n已尝试自动安装但没成功。请手动在命令行执行：\n' +
                   '"%s" -m pip install %s' % (sys.executable, ' '.join(missing)) +
                   '\n\n装完再双击启动。')
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(LOG, 'a', encoding='utf-8') as f:
                f.write('[%s] 缺少依赖: %s\n' % (__import__('datetime').datetime.now(), missing))
            _msgbox('白银之城 注册机 - 缺少依赖', msg)
            sys.exit(2)

    try:
        from PyQt5.QtWidgets import QApplication
        import silver_register_gui as g
    except Exception:
        tb = traceback.format_exc()
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(tb + '\n')
        _msgbox('白银之城 注册机 - 导入失败', tb[-1500:] + '\n\n日志: ' + LOG)
        sys.exit(3)

    try:
        app = QApplication(sys.argv)
        w = g.RegisterWindow()
        w.setWindowTitle('白银之城 注册机')
        w.resize(760, 580)
        w.show()
        sys.exit(app.exec_())
    except Exception:
        tb = traceback.format_exc()
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(tb + '\n')
        _msgbox('白银之城 注册机 - 运行异常', tb[-1500:] + '\n\n日志: ' + LOG)
        sys.exit(4)


if __name__ == '__main__':
    main()
