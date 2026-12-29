"""One-click elevated launcher: connect (or reuse) Windows Child Session and start OK-SP GUI + Silver Palace inside it.

Solves the Windows Child Session interactive-UAC limitation ("不支持该请求" / ERROR_NOT_SUPPORTED)
by elevating ONCE on the main desktop and using Windows Task Scheduler (RunEx with USE_SESSION_ID
and RunLevel=1) to launch elevated processes cleanly inside the active child session.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
REPO_DIR = SRC_DIR.parent
for _p in (str(REPO_DIR), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import psutil
from project_paths import ROOT

INTERACTIVE_TOKEN = 3
CREATE_ONLY = 2
USE_SESSION_ID = 4


def load_launcher_path(settings_file=None):
    path = Path(settings_file) if settings_file else (ROOT / 'settings-standard.json')
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            val = str(data.get('launcher_path') or '').strip()
            if val and Path(val).is_file():
                return Path(val)
        except Exception:
            pass
    return None


def _session_processes(session_id):
    import win32ts
    out = []
    try:
        for sid, pid, image, _ in win32ts.WTSEnumerateProcesses(win32ts.WTS_CURRENT_SERVER_HANDLE):
            if sid == session_id:
                out.append((pid, (image or '').lower()))
    except Exception:
        pass
    return out


def _other_session_game_conflict(child_id):
    import entry
    import win32ts
    try:
        procs = win32ts.WTSEnumerateProcesses(win32ts.WTS_CURRENT_SERVER_HANDLE)
    except Exception:
        return ''
    for sid, pid, image, _ in procs:
        if sid == child_id:
            continue
        name = (image or '').lower()
        if name == entry.GAME:
            return f'其他会话 (Session {sid}, PID={pid}) 仍在运行白银之城游戏，请先退出后再试'
        if name in entry.LAUNCHER_NAMES:
            if name == entry.STUB:
                try:
                    if not entry.official(psutil.Process(pid).exe()):
                        continue
                except (psutil.Error, OSError):
                    continue
            return f'其他会话 (Session {sid}, PID={pid}) 仍在运行白银之城官方启动器，请先退出后再试'
    return ''


def _app_running_in_session(child_id, script_name='app.py'):
    from ok.child_session import win_api
    for proc in psutil.process_iter(['name']):
        name = (proc.info['name'] or '').lower()
        if name not in ('python.exe', 'pythonw.exe'):
            continue
        try:
            if win_api.process_session_id(proc.pid) != child_id:
                continue
            cmd = proc.cmdline()
            if any(Path(a).name.lower() == script_name.lower() for a in cmd[1:]):
                if '--child-executor' not in cmd:
                    return proc.pid
        except (psutil.Error, OSError):
            continue
    return 0


def _game_or_launcher_in_session(child_id, launcher_exe=None):
    import entry
    launcher_name = launcher_exe.name.lower() if launcher_exe else ''
    for pid, name in _session_processes(child_id):
        if name == entry.GAME:
            return pid, 'game'
        if name in entry.LAUNCHER_NAMES or (launcher_name and name == launcher_name):
            return pid, 'launcher'
    return 0, ''


def _run_in_session(child_id, exe_path, args=None, workdir=None, description='OK-SP Child Launch', elevated=True):
    import pythoncom
    import win32api
    from win32com.client import Dispatch
    from ok.child_session import win_api
    from child_launch import _check

    exe = Path(exe_path)
    if not exe.is_file():
        raise FileNotFoundError(f'找不到可执行文件: {exe}')
    cwd = Path(workdir) if workdir else exe.parent
    arg_list = list(args or [])
    user = win32api.GetUserNameEx(2)

    pythoncom.CoInitialize()
    try:
        _check(win_api, child_id, user)
        service = Dispatch('Schedule.Service')
        service.Connect()
        folder = service.GetFolder('\\')
        task = service.NewTask(0)
        task.RegistrationInfo.Description = description
        task.Principal.UserId = user
        task.Principal.LogonType = INTERACTIVE_TOKEN
        task.Principal.RunLevel = 1 if (elevated and win_api.is_elevated()) else 0
        task.Settings.StartWhenAvailable = False
        task.Settings.ExecutionTimeLimit = 'PT0S'
        task.Settings.DisallowStartIfOnBatteries = False
        task.Settings.StopIfGoingOnBatteries = False
        act = task.Actions.Create(0)
        act.Path = str(exe)
        if arg_list:
            act.Arguments = subprocess.list2cmdline(arg_list)
        act.WorkingDirectory = str(cwd)
        name = 'OK-SP-ChildApp-' + uuid.uuid4().hex
        registered = folder.RegisterTaskDefinition(name, task, CREATE_ONLY, user, None, INTERACTIVE_TOKEN)
        try:
            _check(win_api, child_id, user)
            registered.RunEx(None, USE_SESSION_ID, child_id, user)
            time.sleep(0.4)
            return True
        finally:
            try:
                folder.DeleteTask(name, 0)
            except Exception:
                pass
    finally:
        pythoncom.CoUninitialize()


def launch_in_child(*, start_gui=True, start_game=True, start_daemon=False, launcher_path=None):
    from ok.child_session import win_api

    if win_api.in_child_session()[0]:
        return {'ok': False, 'error': 'already_in_child_session'}
    if not win_api.is_enabled():
        if not win_api.is_elevated():
            return {'ok': False, 'error': 'child_session_disabled_and_not_elevated'}
        win_api.enable(True)
    child_id = win_api.child_session_id()
    if not child_id or win_api.session_state(child_id) != 'Active':
        return {'ok': False, 'error': 'no_active_child_session', 'child_session_id': child_id}

    result = {
        'ok': True,
        'child_session_id': child_id,
        'gui': {'action': 'skipped'},
        'game': {'action': 'skipped'},
        'daemon': {'action': 'skipped'},
    }

    if start_game:
        conflict = _other_session_game_conflict(child_id)
        if conflict:
            return {'ok': False, 'error': conflict, 'child_session_id': child_id}

    pythonw = Path(sys.executable).with_name('pythonw.exe')
    if not pythonw.is_file():
        pythonw = Path(sys.executable)

    if start_gui:
        existing_gui = _app_running_in_session(child_id, 'app.py')
        if existing_gui:
            result['gui'] = {'action': 'already_running', 'pid': existing_gui}
        else:
            _run_in_session(
                child_id,
                pythonw,
                args=[str(ROOT / 'app.py')],
                workdir=ROOT,
                description='OK-SP GUI (Child Session)',
                elevated=True,
            )
            deadline = time.monotonic() + 8.0
            pid = 0
            while time.monotonic() < deadline:
                pid = _app_running_in_session(child_id, 'app.py')
                if pid:
                    break
                time.sleep(0.25)
            result['gui'] = {'action': 'launched', 'pid': pid}

    if start_game:
        launcher = Path(launcher_path) if launcher_path else load_launcher_path()
        if not launcher or not launcher.is_file():
            result['game'] = {'action': 'error', 'error': 'launcher_path_not_found'}
        else:
            existing_pid, kind = _game_or_launcher_in_session(child_id, launcher)
            if existing_pid:
                result['game'] = {'action': 'already_running', 'kind': kind, 'pid': existing_pid}
            else:
                _run_in_session(
                    child_id,
                    launcher,
                    args=[],
                    workdir=launcher.parent,
                    description='Silver Palace Launcher (Child Session)',
                    elevated=True,
                )
                deadline = time.monotonic() + 8.0
                pid, kind = 0, ''
                while time.monotonic() < deadline:
                    pid, kind = _game_or_launcher_in_session(child_id, launcher)
                    if pid:
                        break
                    time.sleep(0.25)
                result['game'] = {'action': 'launched', 'kind': kind or 'launcher', 'pid': pid, 'path': str(launcher)}

    if start_daemon:
        from dev_agent_daemon import _exec_child_daemon, DEFAULT_BUS_DIR
        result['daemon'] = _exec_child_daemon({'action': 'start', 'child_session_id': child_id}, DEFAULT_BUS_DIR)

    return result


def ensure_viewer_and_launch(*, start_gui=True, start_game=True, start_daemon=False,
                             launcher_path=None, connect_only=False, minimize_after_login=False):
    """If no active child session exists, open the OK-SP child desktop viewer and auto-launch on login."""
    from ok.child_session import win_api

    if not win_api.is_enabled():
        if not win_api.is_elevated():
            raise RuntimeError('首次启用 Windows 子会话需要管理员权限，请通过 start_child_workspace.bat 启动。')
        win_api.enable(True)

    child_id = win_api.child_session_id()
    if not connect_only and child_id and win_api.session_state(child_id) == 'Active':
        res = launch_in_child(
            start_gui=start_gui,
            start_game=start_game,
            start_daemon=start_daemon,
            launcher_path=launcher_path,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get('ok') else 1

    # No active child session yet (or connect-only viewer requested): open the native
    # child desktop viewer on the main desktop using Windows Credential Manager if saved.
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    import child_desktop

    app = QApplication.instance() or QApplication(sys.argv)
    lock = child_desktop.view_lock(ROOT / 'runtime')
    if not lock.tryLock(0):
        print(json.dumps({'ok': True, 'viewer': 'already_running'}, ensure_ascii=False), flush=True)
        return 0

    try:
        view_cls = child_desktop.prepare_viewer()
        dlg = child_desktop.Desktop(view_cls)
        launched = {'done': False}

        def poll_and_launch():
            if launched['done']:
                return
            sid = win_api.child_session_id()
            if sid and win_api.session_state(sid) == 'Active':
                launched['done'] = True
                if connect_only:
                    dlg.state.setText('已连接独立桌面 · 保持在线（请勿最小化子会话内的游戏）')
                    if minimize_after_login:
                        QTimer.singleShot(800, dlg.showMinimized)
                    print(json.dumps({'ok': True, 'child_session_id': sid, 'session_state': 'Active'},
                                     ensure_ascii=False), flush=True)
                    return
                dlg.state.setText('已登录 · 正在免 UAC 拉起 OK-SP 和白银之城…')

                def worker():
                    res = launch_in_child(
                        start_gui=start_gui,
                        start_game=start_game,
                        start_daemon=start_daemon,
                        launcher_path=launcher_path,
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)

                threading.Thread(target=worker, daemon=True).start()

        timer = QTimer(dlg)
        timer.timeout.connect(poll_and_launch)
        timer.start(500)

        # Auto-click connect button once shown so saved credentials log in automatically.
        QTimer.singleShot(300, dlg.connect_button.click)
        dlg.exec()
        return 0
    finally:
        lock.unlock()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Launch OK-SP GUI + Silver Palace inside Windows Child Session')
    parser.add_argument('--no-gui', action='store_true', help='Skip launching OK-SP GUI')
    parser.add_argument('--no-game', action='store_true', help='Skip launching Silver Palace launcher')
    parser.add_argument('--with-daemon', action='store_true', help='Also start dev_agent_daemon inside child session')
    parser.add_argument('--launcher', default='', help='Override launcher path')
    parser.add_argument('--no-viewer', action='store_true', help='Fail instead of opening viewer if no child session')
    parser.add_argument('--connect-only', action='store_true', help='Keep native child desktop viewer connected only')
    parser.add_argument('--minimized', action='store_true', help='Minimize viewer after child login completes')
    args = parser.parse_args(argv)

    if args.no_viewer:
        res = launch_in_child(
            start_gui=not args.no_gui,
            start_game=not args.no_game,
            start_daemon=args.with_daemon,
            launcher_path=args.launcher or None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get('ok') else 1

    return ensure_viewer_and_launch(
        start_gui=not args.no_gui,
        start_game=not args.no_game,
        start_daemon=args.with_daemon,
        launcher_path=args.launcher or None,
        connect_only=args.connect_only,
        minimize_after_login=args.minimized,
    )


if __name__ == '__main__':
    raise SystemExit(main())
