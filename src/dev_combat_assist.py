"""Persistent standalone combat-assist runner (background Simple Mode + guard/dodge).

Runs Worker() with only combat assist enabled (no story, quest, hotel, or stamina tasks)
until stop_combat_assist.request is created or F8 is pressed.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src'
for p in (str(ROOT), str(SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

import psutil
from PySide6.QtCore import QCoreApplication

from actions import DEFAULTS
from screen import u
from worker import Worker

BUS_DIR = ROOT / 'runtime' / 'agent_bus_child'
STATE_FILE = BUS_DIR / 'combat_assist.json'
STOP_FILE = BUS_DIR / 'stop_combat_assist.request'
LOG_FILE = BUS_DIR / 'log_combat_assist.txt'


def _write_state(data: dict) -> None:
    BUS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(STATE_FILE)


def _append_log(line: str) -> None:
    try:
        BUS_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open('a', encoding='utf-8') as fh:
            fh.write(f'{time.strftime("%H:%M:%S")} {line}\n')
    except OSError:
        pass


def _already_running() -> int:
    if not STATE_FILE.is_file():
        return 0
    try:
        data = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        pid = int(data.get('pid') or 0)
        alive_at = float(data.get('alive_at') or 0)
        if pid and pid != os.getpid() and time.time() - alive_at < 15 and psutil.pid_exists(pid):
            return pid
    except Exception:
        return 0
    return 0


def build_cfg() -> dict:
    cfg = dict(DEFAULTS)
    settings = ROOT / 'settings-standard.json'
    if settings.is_file():
        try:
            cfg.update(json.loads(settings.read_text(encoding='utf-8')))
        except Exception:
            pass
    cfg.update(
        auto_combat=True,
        assume_combat=True,
        combat_background=True,
        background=True,
        guard=True,
        dodge=True,
        talk=False,
        skip=False,
        quest=False,
        quest_fight=False,
        onboarding=False,
        hotel=False,
        hotel_start=False,
        hotel_route=False,
        cursor_sync=True,
        mouse_guard=True,
    )
    return cfg


def main() -> int:
    existing = _already_running()
    if existing:
        return 0
    STOP_FILE.unlink(missing_ok=True)
    app = QCoreApplication.instance() or QCoreApplication([])
    cfg = build_cfg()
    status_text = 'starting'
    events: list[str] = []

    def on_status(msg: str) -> None:
        nonlocal status_text
        status_text = str(msg)

    def on_event(msg: str) -> None:
        text = str(msg)
        events.append(f'{time.strftime("%H:%M:%S")} {text}')
        if len(events) > 40:
            del events[:-40]
        _append_log(text)

    worker = Worker()
    worker.status.connect(on_status)
    worker.event.connect(on_event)
    worker.thread.start()
    worker.configure(cfg, live=True)
    _append_log('战斗辅助常驻已启动（仅自动战斗 + 化解 + 闪避，不碰剧情/任务/旅馆）')

    next_beat = 0.0
    try:
        while True:
            app.processEvents()
            if STOP_FILE.exists():
                STOP_FILE.unlink(missing_ok=True)
                _append_log('收到 stop_combat_assist.request，已停止')
                break
            if u.GetAsyncKeyState(0x77) & 0x8000:
                _append_log('检测到 F8，已停止')
                break
            now = time.time()
            if now >= next_beat:
                next_beat = now + 2.0
                _write_state({
                    'pid': os.getpid(),
                    'alive_at': round(now, 3),
                    'running': True,
                    'status': status_text,
                    'recent_events': events[-10:],
                })
            time.sleep(0.05)
    finally:
        worker.configure(dict(cfg, auto_combat=False), live=False)
        worker.exit.set()
        worker.thread.wait(5000)
        _write_state({
            'pid': os.getpid(),
            'alive_at': round(time.time(), 3),
            'running': False,
            'status': 'stopped',
            'recent_events': events[-10:],
        })
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        _append_log('CRASH:\n' + traceback.format_exc())
        raise SystemExit(1)
