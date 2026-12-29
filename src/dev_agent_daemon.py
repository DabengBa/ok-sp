"""Host-side autonomous dev executor daemon + file-queue IPC bus (dev branch only).

Bridges the sandboxed coding agent and the live Windows desktop game session
through runtime/agent_bus/ (gitignored):
- The user launches this daemon ONCE in their normal Windows desktop session
  (via start_dev_daemon.bat).
- The agent writes command files to runtime/agent_bus/cmd_<id>.json (or calls
  `--send '<json>'`).
- The daemon executes each command in a fresh Python subprocess so every code
  edit in src/*.py takes effect immediately without restarting anything.
- Pressing F8 (VK_F8 = 0x77) immediately terminates any running command.
"""
import argparse
import importlib
import inspect
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

SRC_DIR = Path(__file__).resolve().parent
REPO_DIR = SRC_DIR.parent
for _p in (str(REPO_DIR), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cv2
import numpy as np

from project_paths import ROOT

DEFAULT_BUS_DIR = ROOT / 'runtime' / 'agent_bus'
CHILD_BUS_DIR = ROOT / 'runtime' / 'agent_bus_child'


def _atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def _save_redacted(path, img, *, overlay=None, quality=90):
    from screen import redact_preview_uid
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pic = np.ascontiguousarray(img.copy())
    redact_preview_uid(pic)
    if overlay is not None:
        overlay(pic)
    ok, buf = cv2.imencode('.jpg', pic, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError(f'Failed to encode JPEG: {path}')
    tmp = path.with_suffix('.jpg.tmp')
    tmp.write_bytes(buf.tobytes())
    os.replace(tmp, path)
    return path


def _rel_runtime(path):
    runtime_dir = ROOT / 'runtime'
    try:
        return Path(path).resolve().relative_to(runtime_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def _grab_live(h):
    from screen import Capture
    from viewport import Viewport, task_frame
    cam = Capture()
    try:
        raw = cam.grab(h)
    finally:
        cam.close()
    layout = Viewport.detect(raw)
    small = task_frame(layout.frame(raw))
    return raw, small, layout


def _json_safe(obj):
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if hasattr(obj, 'label') and hasattr(obj, 'action'):
        return {
            'label': str(getattr(obj, 'label', '')),
            'action': str(getattr(obj, 'action', '')),
            'point': list(getattr(obj, 'point', ()) or ()),
        }
    return str(obj)


def _exec_ping(cmd, bus_dir):
    from screen import locate, read_only, w
    h = int(locate() or 0)
    title = ''
    if h:
        try:
            title = w.GetWindowText(h)
        except Exception:
            title = ''
    return {
        'ok': True,
        'op': 'ping',
        'game_hwnd': h,
        'read_only': bool(read_only(h)) if h else None,
        'window_title': title,
        'foreground': bool(h and w.GetForegroundWindow() == h),
    }


def _exec_snap(cmd, bus_dir):
    import daily
    import daily_vision as dv
    from screen import locate, read_only
    from vision import Vision

    h = int(locate() or 0)
    if not h:
        return {'ok': False, 'op': 'snap', 'error': 'game_window_not_found'}
    raw, small, layout = _grab_live(h)
    nav = dv.navigation(small)
    stage = ''
    if cmd.get('ocr', True):
        plan = dv.Plan(
            budget=int(cmd.get('budget', 0)),
            estate=bool(cmd.get('estate', True)),
            rewards=bool(cmd.get('rewards', True)),
            coffee=bool(cmd.get('coffee', True)),
        )
        stage = daily.start_stage(small, Vision(), plan)
    tag = str(cmd.get('id', 'snap'))
    out_file = bus_dir / 'frames' / f'{tag}_snap.jpg'
    _save_redacted(out_file, raw)
    return {
        'ok': True,
        'op': 'snap',
        'game_hwnd': h,
        'read_only': bool(read_only(h)),
        'raw_shape': [int(raw.shape[0]), int(raw.shape[1])],
        'layout': layout.label,
        'navigation': nav,
        'start_stage': stage,
        'file': _rel_runtime(out_file),
    }


def _invoke_vision_callable(spec, small, reader):
    mod_name, sep, attr_name = spec.partition(':')
    if not sep or not mod_name or not attr_name:
        raise ValueError(f'Invalid callable spec (expected module:func): {spec}')
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, attr_name)
    sig = inspect.signature(fn)
    params = [
        p for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    names = [p.name.lower() for p in params]
    if len(params) >= 2:
        if names[0] in ('reader', 'vision', 'ocr'):
            return fn(reader, small)
        return fn(small, reader)
    return fn(small)


def _exec_eval_vision(cmd, bus_dir):
    import dev_vision_check as dvc
    from screen import locate
    from vision import Vision

    tag = str(cmd.get('id', 'vis'))
    image_arg = cmd.get('image')
    if image_arg:
        raw = dvc.read_image(Path(image_arg))
        small, layout_label = dvc.normalize_to_720p(raw)
    else:
        h = int(locate() or 0)
        if not h:
            return {'ok': False, 'op': 'eval_vision', 'error': 'game_window_not_found'}
        raw, small, layout = _grab_live(h)
        layout_label = layout.label

    banks = cmd.get('banks')
    if isinstance(banks, str):
        banks = [b.strip() for b in banks.split(',') if b.strip()]
    coord = cmd.get('coord', '720p')
    rois = [dvc.parse_roi(r, coord=coord) for r in (cmd.get('rois') or [])]
    points = [dvc.parse_point(p, coord=coord) for p in (cmd.get('points') or [])]

    template_hits = dvc.match_templates(
        small,
        banks=banks,
        min_score=float(cmd.get('min_score', 0.5)),
        hits_only=bool(cmd.get('hits_only', False)),
        top=int(cmd.get('top', 15)),
    ) if banks else []

    roi_stats = [dvc.inspect_roi(small, r) for r in rois]
    ocr_results = []
    ocr_rois = cmd.get('ocr_rois') or []
    callable_results = {}
    callable_hits = []
    callables = cmd.get('callables') or []
    reader = None
    if (callables or ocr_rois) and cmd.get('ocr', True):
        reader = Vision()
    if ocr_rois and reader is not None:
        for spec in ocr_rois:
            box = dvc.parse_roi(spec, coord=coord)
            x1, y1, x2, y2 = box['box_720p']
            rows = reader.words(small, x1, y1, x2, y2, float(cmd.get('ocr_min_score', 0.5)), float(cmd.get('ocr_scale', 2.0)))
            ocr_results.append({'label': box['label'], 'box_720p': [x1, y1, x2, y2], 'words': [[s, int(x), int(y)] for s, x, y in rows]})
    if callables:
        for spec in callables:
            res = _invoke_vision_callable(spec, small, reader)
            callable_results[spec] = _json_safe(res)
            items = res if isinstance(res, (list, tuple)) else [res]
            for item in items:
                norm = dvc._normalize_callable_item(item, spec)
                if norm is not None:
                    callable_hits.append(norm)

    pic = dvc.annotate_frame(
        small,
        template_hits=template_hits,
        rois=roi_stats,
        points=points,
        callable_hits=callable_hits,
        title=f'{tag} | {layout_label}',
    )
    out_file = bus_dir / 'frames' / f'{tag}_vis.jpg'
    dvc.write_image(out_file, pic)
    return {
        'ok': True,
        'op': 'eval_vision',
        'layout': layout_label,
        'file': _rel_runtime(out_file),
        'templates': template_hits,
        'rois': roi_stats,
        'ocr_rois': ocr_results,
        'points': points,
        'callables': callable_results,
    }


def _read_gui_state(bus_dir, stale_sec=5.0):
    path = Path(bus_dir) / 'gui_state.json'
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None
    if time.time() - float(data.get('updated_at', 0.0)) > stale_sec:
        return None
    return data


def _ensure_gui_idle(bus_dir, cmd, wait_sec=5.0):
    state = _read_gui_state(bus_dir)
    if not state or not state.get('busy'):
        return None
    if not cmd.get('auto_pause_gui', True):
        return {'error': 'gui_busy', 'gui_state': state}
    req = Path(bus_dir) / 'gui_pause.request'
    try:
        req.write_text(str(cmd.get('id', 'daemon')), encoding='utf-8')
    except OSError:
        pass
    deadline = time.monotonic() + float(wait_sec)
    while time.monotonic() < deadline:
        time.sleep(0.2)
        state = _read_gui_state(bus_dir)
        if not state or not state.get('busy'):
            return None
    return {'error': 'gui_busy', 'gui_state': state}


def _exec_action(cmd, bus_dir):
    import daily_vision as dv
    from actions import InputAttempt, background_input, perform
    from dev_telemetry import _annotate_dry_run
    from entry import owner
    from screen import is_game, locate, read_only, w
    from viewport import client_point
    from vision import Seen

    h = int(locate() or 0)
    if not h:
        return {'ok': False, 'op': 'action', 'error': 'game_window_not_found'}
    if read_only(h):
        return {'ok': False, 'op': 'action', 'error': 'game_window_read_only'}

    move = str(cmd.get('move', ''))
    if not move:
        return {'ok': False, 'op': 'action', 'error': 'missing_move'}

    coord = cmd.get('coord', '720p')
    pt_in = cmd.get('point') or []
    pt_2560 = ()
    if len(pt_in) == 2:
        if coord == '2560':
            pt_2560 = (int(pt_in[0]), int(pt_in[1]))
        else:
            pt_2560 = (int(pt_in[0]) * 2, int(pt_in[1]) * 2)

    raw_before, small_before, layout = _grab_live(h)
    nav_before = dv.navigation(small_before)
    cxy = list(client_point(layout, pt_2560)) if pt_2560 else None
    tag = str(cmd.get('id', 'act'))
    dry_run = bool(cmd.get('dry_run', False))

    before_file = bus_dir / 'frames' / f'{tag}_before.jpg'
    prefix = 'DRY-RUN' if dry_run else 'ACTION'
    _save_redacted(
        before_file,
        raw_before,
        overlay=lambda pic: _annotate_dry_run(
            pic, move, str(cmd.get('label', '')),
            pt=list(pt_2560) if pt_2560 else None,
            client_xy=cxy,
            prefix=prefix,
        ),
    )

    if dry_run:
        return {
            'ok': True,
            'op': 'action',
            'dry_run': True,
            'move': move,
            'point_2560': list(pt_2560) if pt_2560 else None,
            'client_point': cxy,
            'nav_before': nav_before,
            'before': _rel_runtime(before_file),
        }

    gui_block = _ensure_gui_idle(bus_dir, cmd)
    if gui_block is not None:
        return {'ok': False, 'op': 'action', **gui_block}

    bg = bool(cmd.get('background', w.GetForegroundWindow() != h))
    ident = owner(h)
    attempt = InputAttempt()
    coffee_click = bool(cmd.get('coffee_click', False))
    cfg = dict(
        prepare_combat=True,
        daily_nav=True,
        daily_button=bool(bg and move == 'click' and not coffee_click),
        stay_click=bool(bg and move == 'click'),
        coffee_click=coffee_click,
        refresh=(lambda: True) if (bg and move == 'click') else None,
        background=bg,
        cursor_sync=bool(cmd.get('cursor_sync', True)),
        mouse_guard=bool(cmd.get('mouse_guard', True)),
        allow_covered_input=bg,
        attempt=attempt,
    )
    valid = lambda: is_game(h) and owner(h) == ident and not w.IsIconic(h)
    seen = Seen(str(cmd.get('label', 'agent_action')), move, pt_2560)
    dispatch = background_input if bg else perform
    sent = bool(dispatch(h, move, seen, cfg, valid, layout))

    delay = float(cmd.get('delay', 0.7))
    if delay > 0:
        time.sleep(delay)

    raw_after, small_after, layout_after = _grab_live(h)
    nav_after = dv.navigation(small_after)
    after_file = bus_dir / 'frames' / f'{tag}_after.jpg'
    _save_redacted(after_file, raw_after)

    return {
        'ok': True,
        'op': 'action',
        'dry_run': False,
        'move': move,
        'sent': sent,
        'pressed': bool(attempt.pressed),
        'cursor_busy': getattr(attempt, 'cursor_busy', ''),
        'point_2560': list(pt_2560) if pt_2560 else None,
        'client_point': cxy,
        'nav_before': nav_before,
        'nav_after': nav_after,
        'before': _rel_runtime(before_file),
        'after': _rel_runtime(after_file),
    }


class _HeadlessSignal:
    def __init__(self, sink):
        self._sink = sink

    def emit(self, msg):
        self._sink(str(msg))


def _exec_run_step(cmd, bus_dir):
    import daily
    import daily_vision as dv
    from actions import BasicAttack
    from dev_telemetry import DevTelemetry
    from screen import locate, read_only

    h = int(locate() or 0)
    if not h:
        return {'ok': False, 'op': 'run_step', 'error': 'game_window_not_found'}
    if read_only(h):
        return {'ok': False, 'op': 'run_step', 'error': 'game_window_read_only'}

    step = str(cmd.get('step', ''))
    if not step:
        return {'ok': False, 'op': 'run_step', 'error': 'missing_step'}

    tag = str(cmd.get('id', 'step'))
    dry_run = bool(cmd.get('dry_run', False))
    if not dry_run:
        gui_block = _ensure_gui_idle(bus_dir, cmd)
        if gui_block is not None:
            return {'ok': False, 'op': 'run_step', 'step': step, **gui_block}
    plan_kwargs = dict(cmd.get('plan') or {})
    plan_kwargs.setdefault('background', True)
    plan_kwargs.setdefault('estate', True)
    plan_kwargs.setdefault('rewards', True)
    plan_kwargs.setdefault('coffee', True)
    plan_kwargs.setdefault('budget', 0)
    plan = dv.Plan(**plan_kwargs)

    notes = []
    log_path = bus_dir / f'log_{tag}.txt'
    def _record_note(msg):
        notes.append(msg)
        try:
            with log_path.open('a', encoding='utf-8') as fh:
                fh.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
        except OSError:
            pass
    cancel_file = bus_dir / f'cancel_{tag}.request'
    stop_event = threading.Event()
    watch_done = threading.Event()
    def _watch_cancel():
        while not watch_done.wait(0.25):
            if cancel_file.exists():
                cancel_file.unlink(missing_ok=True)
                stop_event.set()
                return
    threading.Thread(target=_watch_cancel, daemon=True).start()
    telemetry = DevTelemetry(ROOT / 'runtime', flag_poll=0.0)
    telemetry._daily_trace_on = True
    if dry_run:
        os.environ['OKSP_DRY_RUN'] = '1'
    os.environ['OKSP_DAILY_TRACE'] = '1'

    job = SimpleNamespace(
        book=daily.Ledger(plan),
        stop=stop_event,
        attack=BasicAttack(),
        progress=_HeadlessSignal(_record_note),
        telemetry=telemetry,
        ledger=None,
    )

    trace_dir = ROOT / 'runtime' / 'daily_trace'
    before_traces = set(trace_dir.glob('*.jpg')) if trace_dir.is_dir() else set()

    raw_before, small_before, _ = _grab_live(h)
    nav_before = dv.navigation(small_before)
    before_file = bus_dir / 'frames' / f'{tag}_before.jpg'
    _save_redacted(before_file, raw_before)

    route = daily.Route(job, h)
    result_val = None
    error_msg = None
    tb_text = None
    try:
        if step == 'daily:home':
            route.home()
        elif step == 'daily:estate':
            initial = route.page(*daily.START_PAGES, timeout=10, starting=True)
            route.estate(initial)
        elif step == 'daily:gifts':
            route.gifts()
        elif step == 'daily:battle_pass':
            route.battle_pass()
        elif step == 'daily:stages':
            route.stages()
        elif step == 'daily:setup':
            route.setup()
        elif step == 'daily:execute':
            result_val = route.execute()
        elif ':' in step:
            mod_name, _, attr_name = step.partition(':')
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, attr_name)
            result_val = fn(route)
        else:
            raise ValueError(f'Unknown step: {step}')
    except Exception as exc:
        error_msg = f'{type(exc).__name__}: {exc}'
        tb_text = traceback.format_exc()
        if route.last_raw is not None and not getattr(exc, '_evidence_saved', False):
            telemetry.on_daily_error(error_msg, label=route.last_note, orig_raw=route.last_raw, layout=route.shape)
    finally:
        watch_done.set()
        try:
            route.attack.release()
        except Exception:
            pass
        try:
            route.cam.close()
        except Exception:
            pass

    after_file = bus_dir / 'frames' / f'{tag}_after.jpg'
    nav_after = ''
    try:
        raw_after, small_after, _ = _grab_live(h)
        nav_after = dv.navigation(small_after)
        _save_redacted(after_file, raw_after)
        after_rel = _rel_runtime(after_file)
    except Exception:
        after_rel = None

    after_traces = set(trace_dir.glob('*.jpg')) if trace_dir.is_dir() else set()
    new_traces = [_rel_runtime(p) for p in sorted(after_traces - before_traces)]

    return {
        'ok': error_msg is None,
        'op': 'run_step',
        'step': step,
        'dry_run': dry_run,
        'nav_before': nav_before,
        'nav_after': nav_after,
        'before': _rel_runtime(before_file),
        'after': after_rel,
        'notes': notes,
        'trace_files': new_traces,
        'result': _json_safe(result_val),
        'error': error_msg,
        'traceback': tb_text,
    }


HANDLERS = {
    'ping': _exec_ping,
    'snap': _exec_snap,
    'eval_vision': _exec_eval_vision,
    'action': _exec_action,
    'run_step': _exec_run_step,
    'child_probe': None,
    'child_tests': None,
    'child_enable': None,
    'child_daemon': None,
}


_LIVE_CAPTURE_OPS = {'snap', 'eval_vision', 'action', 'run_step', 'run_hotel', 'resize_game', 'enter_game'}


def _child_session_live_guard(op, cmd):
    """Fail fast inside a Disconnected child session instead of waiting minutes for frames."""
    if op not in _LIVE_CAPTURE_OPS:
        return None
    if op == 'eval_vision' and cmd.get('image'):
        return None
    try:
        from ok.child_session import win_api
        sid = win_api.current_session_id()
        state = win_api.session_state(sid) if sid else ''
        in_child, _ = win_api.in_child_session()
        if not in_child and state != 'Disconnected':
            return None
        if state != 'Active':
            return {
                'ok': False,
                'id': cmd.get('id', ''),
                'op': op,
                'error': 'child_session_disconnected',
                'session_id': sid,
                'session_state': state,
            }
    except Exception:
        return None
    return None


def execute_command_dict(cmd, bus_dir=DEFAULT_BUS_DIR):
    bus_dir = Path(bus_dir)
    op = str(cmd.get('op', '')).strip()
    handler = HANDLERS.get(op)
    if handler is None:
        return {'ok': False, 'id': cmd.get('id', ''), 'op': op, 'error': f'unsupported_op: {op}'}
    guard = _child_session_live_guard(op, cmd)
    if guard is not None:
        guard['elapsed_sec'] = 0.0
        return guard
    started = time.time()
    try:
        res = handler(cmd, bus_dir)
    except Exception as exc:
        res = {
            'ok': False,
            'op': op,
            'error': f'{type(exc).__name__}: {exc}',
            'traceback': traceback.format_exc(),
        }
    res.setdefault('id', cmd.get('id', ''))
    res['elapsed_sec'] = round(time.time() - started, 3)
    res['finished_at'] = round(time.time(), 3)
    return res


def _f8_pressed():
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x77) & 0x8000)
    except Exception:
        return False


def _read_daemon_heartbeat(bus_dir, stale_sec=5.0):
    path = Path(bus_dir) / 'daemon.json'
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None
    alive = (time.time() - float(data.get('alive_at', 0.0))) <= stale_sec
    return dict(data, alive=alive)


def _exec_child_probe(cmd, bus_dir):
    import winreg
    from ok.child_session import win_api
    os_info = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion') as key:
            for k in ('ProductName', 'EditionID', 'DisplayVersion', 'CurrentBuildNumber'):
                try:
                    os_info[k] = winreg.QueryValueEx(key, k)[0]
                except OSError:
                    pass
    except OSError:
        pass
    comtypes_ver = None
    mstsc_ok = False
    try:
        import comtypes
        comtypes_ver = getattr(comtypes, '__version__', 'installed')
        from ok.ui.qt.child_session import rdp_view
        mstsc_ok = bool(rdp_view._mstsc())
    except Exception as exc:
        comtypes_ver = f'error: {exc}'
    in_child, in_child_reason = win_api.in_child_session()
    cur_sid = win_api.current_session_id()
    child_sid = win_api.child_session_id()
    child_state = win_api.session_state(child_sid) if child_sid else ''
    child_bus = Path(cmd.get('child_bus_dir') or CHILD_BUS_DIR)
    return {
        'ok': True,
        'op': 'child_probe',
        'os': os_info,
        'is_enabled': bool(win_api.is_enabled()),
        'is_elevated': bool(win_api.is_elevated()),
        'current_session_id': cur_sid,
        'in_child_session': bool(in_child),
        'in_child_reason': in_child_reason,
        'child_session_id': child_sid,
        'child_session_state': child_state,
        'comtypes': comtypes_ver,
        'mstsc_ok': mstsc_ok,
        'child_bus_dir': str(child_bus),
        'child_daemon': _read_daemon_heartbeat(child_bus),
    }


def _exec_child_tests(cmd, bus_dir):
    modules = cmd.get('modules') or [
        'tests.test_child_control',
        'tests.test_child_desktop',
        'tests.test_child_game',
        'tests.test_child_launch',
        'tests.test_child_link',
        'tests.test_child_startup',
        'tests.test_child_window_panel',
    ]
    proc = subprocess.run(
        [sys.executable, '-m', 'unittest', *modules],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=int(cmd.get('test_timeout', 90)),
    )
    combined = (proc.stderr or '') + ('\n' + proc.stdout if proc.stdout else '')
    lines = [ln for ln in combined.splitlines() if ln.strip()]
    return {
        'ok': proc.returncode == 0,
        'op': 'child_tests',
        'returncode': proc.returncode,
        'modules': modules,
        'tail': lines[-25:],
    }


def _exec_child_enable(cmd, bus_dir):
    from ok.child_session import win_api
    before = bool(win_api.is_enabled())
    if not before:
        if not win_api.is_elevated():
            return {'ok': False, 'op': 'child_enable', 'error': 'not_elevated', 'before': before, 'after': before}
        win_api.enable(True)
    after = bool(win_api.is_enabled())
    return {'ok': after, 'op': 'child_enable', 'before': before, 'after': after}


def _exec_child_daemon(cmd, bus_dir):
    action = str(cmd.get('action', 'status')).strip().lower()
    child_bus = Path(cmd.get('child_bus_dir') or CHILD_BUS_DIR)
    child_bus.mkdir(parents=True, exist_ok=True)
    if action == 'status':
        hb = _read_daemon_heartbeat(child_bus)
        return {'ok': True, 'op': 'child_daemon', 'action': 'status', 'child_bus_dir': str(child_bus), 'daemon': hb}
    if action == 'stop':
        stop_file = child_bus / 'stop.request'
        stop_file.write_text(str(cmd.get('id', 'stop')), encoding='utf-8')
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            hb = _read_daemon_heartbeat(child_bus, stale_sec=2.0)
            if not hb or not hb.get('alive'):
                stop_file.unlink(missing_ok=True)
                return {'ok': True, 'op': 'child_daemon', 'action': 'stop', 'stopped': True}
            time.sleep(0.2)
        return {'ok': False, 'op': 'child_daemon', 'action': 'stop', 'stopped': False, 'error': 'stop_timeout'}
    if action == 'start':
        hb = _read_daemon_heartbeat(child_bus)
        if hb and hb.get('alive'):
            return {'ok': True, 'op': 'child_daemon', 'action': 'start', 'already_running': True, 'daemon': hb}
        import uuid
        import pythoncom
        import win32api
        from win32com.client import Dispatch
        from ok.child_session import win_api
        from child_launch import INTERACTIVE_TOKEN, CREATE_ONLY, USE_SESSION_ID, _check
        child_id = int(cmd.get('child_session_id') or win_api.child_session_id() or 0)
        if not child_id:
            return {'ok': False, 'op': 'child_daemon', 'action': 'start', 'error': 'no_active_child_session'}
        user = win32api.GetUserNameEx(2)
        exe = Path(sys.executable).with_name('pythonw.exe')
        if not exe.is_file():
            exe = Path(sys.executable)
        args = [str(Path(__file__).resolve()), '--bus-dir', str(child_bus)]
        (child_bus / 'stop.request').unlink(missing_ok=True)
        pythoncom.CoInitialize()
        try:
            _check(win_api, child_id, user)
            service = Dispatch('Schedule.Service')
            service.Connect()
            folder = service.GetFolder('\\')
            task = service.NewTask(0)
            task.RegistrationInfo.Description = 'OK-SP Dev Agent Daemon (Child Session)'
            task.Principal.UserId = user
            task.Principal.LogonType = INTERACTIVE_TOKEN
            task.Principal.RunLevel = 1 if win_api.is_elevated() else 0
            task.Settings.StartWhenAvailable = False
            task.Settings.ExecutionTimeLimit = 'PT0S'
            task.Settings.DisallowStartIfOnBatteries = False
            task.Settings.StopIfGoingOnBatteries = False
            act = task.Actions.Create(0)
            act.Path = str(exe)
            act.Arguments = subprocess.list2cmdline(args)
            act.WorkingDirectory = str(ROOT)
            name = 'OK-SP-DevChild-' + uuid.uuid4().hex
            registered = folder.RegisterTaskDefinition(name, task, CREATE_ONLY, user, None, INTERACTIVE_TOKEN)
            try:
                registered.RunEx(None, USE_SESSION_ID, child_id, user)
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    hb = _read_daemon_heartbeat(child_bus)
                    if hb and hb.get('alive'):
                        return {
                            'ok': True,
                            'op': 'child_daemon',
                            'action': 'start',
                            'child_session_id': child_id,
                            'child_bus_dir': str(child_bus),
                            'daemon': hb,
                        }
                    time.sleep(0.2)
                return {'ok': False, 'op': 'child_daemon', 'action': 'start', 'error': 'child_daemon_heartbeat_timeout'}
            finally:
                try:
                    folder.DeleteTask(name, 0)
                except Exception:
                    pass
        finally:
            pythoncom.CoUninitialize()
    return {'ok': False, 'op': 'child_daemon', 'error': f'unsupported_action: {action}'}


def _exec_child_launch_workspace(cmd, bus_dir):
    from dev_child_workspace import launch_in_child
    res = launch_in_child(
        start_gui=bool(cmd.get('start_gui', True)),
        start_game=bool(cmd.get('start_game', True)),
        start_daemon=bool(cmd.get('start_daemon', False)),
        launcher_path=cmd.get('launcher_path') or None,
    )
    res.setdefault('op', 'child_launch_workspace')
    return res


def _exec_run_hotel(cmd, bus_dir):
    from PySide6.QtCore import QCoreApplication
    from screen import locate, read_only
    from worker import Worker, DEFAULTS

    h = int(locate() or 0)
    if not h:
        return {'ok': False, 'op': 'run_hotel', 'error': 'game_window_not_found'}
    if read_only(h):
        return {'ok': False, 'op': 'run_hotel', 'error': 'game_window_read_only'}

    gui_block = _ensure_gui_idle(bus_dir, cmd)
    if gui_block is not None:
        return {'ok': False, 'op': 'run_hotel', **gui_block}

    cfg = dict(DEFAULTS)
    settings_path = ROOT / 'settings-standard.json'
    if settings_path.is_file():
        try:
            cfg.update(json.loads(settings_path.read_text(encoding='utf-8')))
        except Exception:
            pass
    cfg.update(cmd.get('cfg') or {})
    cfg['hotel'] = True
    cfg.setdefault('background', True)
    cfg.setdefault('cursor_sync', True)
    cfg.setdefault('mouse_guard', True)

    tag = str(cmd.get('id', 'hotel'))
    duration_sec = float(cmd.get('duration_sec', 90))
    snap_interval = float(cmd.get('snap_interval', 20))
    if cmd.get('unfocus_game'):
        import ctypes
        from screen import w
        u32 = ctypes.windll.user32
        target_bg = 0
        def _find_other(hwnd, _):
            nonlocal target_bg
            if hwnd != h and w.IsWindowVisible(hwnd):
                t = w.GetWindowText(hwnd) or ''
                if 'OK-SP' in t or 'PowerShell' in t or 'cmd.exe' in t:
                    target_bg = hwnd
                    return False
            return True
        try:
            w.EnumWindows(_find_other, None)
        except Exception:
            pass
        if not target_bg:
            target_bg = u32.FindWindowW('Shell_TrayWnd', None)
        if target_bg:
            u32.keybd_event(0x12, 0, 0, 0)
            u32.keybd_event(0x12, 0, 2, 0)
            u32.ShowWindow(target_bg, 9)
            u32.BringWindowToTop(target_bg)
            u32.SetForegroundWindow(target_bg)
        time.sleep(0.3)
    elif cmd.get('focus_game'):
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        fg = u32.GetForegroundWindow()
        fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = k32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(u32.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            u32.ShowWindow(h, 9)
            u32.BringWindowToTop(h)
            u32.SetForegroundWindow(h)
        finally:
            if attached:
                u32.AttachThreadInput(fg_tid, cur_tid, False)
        time.sleep(0.3)

    if cmd.get('enter_first'):
        from hotel_entry import open_hotel
        enter_notes = []
        open_hotel(lambda s: enter_notes.append(str(s)))
    raw_before, _, _ = _grab_live(h)
    before_file = bus_dir / 'frames' / f'{tag}_before.jpg'
    _save_redacted(before_file, raw_before)

    app = QCoreApplication.instance() or QCoreApplication([])
    events = []
    statuses = []
    halted_msg = []
    snaps = []
    t0 = time.monotonic()

    def rec(kind, text):
        entry_rec = {'t': round(time.monotonic() - t0, 2), 'kind': kind, 'text': str(text)}
        if kind == 'status':
            if not statuses or statuses[-1]['text'] != str(text):
                statuses.append(entry_rec)
        else:
            events.append(entry_rec)
        if kind == 'halted':
            halted_msg.append(str(text))

    worker = Worker()
    worker.event.connect(lambda s: rec('event', s))
    worker.status.connect(lambda s: rec('status', s))
    worker.mode_warning.connect(lambda s: rec('warning', s))
    worker.halted.connect(lambda s: rec('halted', s))
    worker.thread.start()
    worker.configure(cfg, live=True)

    cancel_file = bus_dir / f'cancel_{tag}.request'
    next_snap = t0 + snap_interval
    stop_reason = 'duration_elapsed'
    try:
        while time.monotonic() - t0 < duration_sec:
            app.processEvents()
            if halted_msg:
                stop_reason = 'halted'
                break
            if cancel_file.exists():
                cancel_file.unlink(missing_ok=True)
                stop_reason = 'cancelled'
                break
            if _f8_pressed():
                stop_reason = 'f8'
                break
            now = time.monotonic()
            if snap_interval > 0 and now >= next_snap:
                next_snap = now + snap_interval
                try:
                    raw_mid, _, _ = _grab_live(h)
                    mid_file = bus_dir / 'frames' / f'{tag}_t{int(now - t0)}s.jpg'
                    _save_redacted(mid_file, raw_mid)
                    snaps.append(_rel_runtime(mid_file))
                except Exception:
                    pass
            time.sleep(0.1)
    finally:
        worker.live = False
        worker.preparing = False
        worker.exit.set()
        try:
            worker.attack.release()
        except Exception:
            pass
        worker.thread.join(timeout=5)
        app.processEvents()

    after_file = bus_dir / 'frames' / f'{tag}_after.jpg'
    try:
        raw_after, _, _ = _grab_live(h)
        _save_redacted(after_file, raw_after)
        after_rel = _rel_runtime(after_file)
    except Exception:
        after_rel = None

    return {
        'ok': not halted_msg,
        'op': 'run_hotel',
        'stop_reason': stop_reason,
        'halted': halted_msg,
        'hotel_level': cfg.get('hotel_level', ''),
        'hotel_difficulty': cfg.get('hotel_difficulty', 0),
        'events': events[-80:],
        'statuses': statuses[-40:],
        'before': _rel_runtime(before_file),
        'snaps': snaps,
        'after': after_rel,
    }


def _exec_resize_game(cmd, bus_dir):
    import ctypes
    from ctypes import wintypes
    from screen import locate, read_only, w

    h = int(locate() or 0)
    if not h:
        return {'ok': False, 'op': 'resize_game', 'error': 'game_window_not_found'}
    if read_only(h):
        return {'ok': False, 'op': 'resize_game', 'error': 'game_window_read_only'}

    user32 = ctypes.windll.user32
    scr_w = int(user32.GetSystemMetrics(0))
    scr_h = int(user32.GetSystemMetrics(1))

    def _rects():
        wr = wintypes.RECT()
        cr = wintypes.RECT()
        user32.GetWindowRect(h, ctypes.byref(wr))
        user32.GetClientRect(h, ctypes.byref(cr))
        return {
            'window': [wr.left, wr.top, wr.right - wr.left, wr.bottom - wr.top],
            'client': [cr.right - cr.left, cr.bottom - cr.top],
            'style': hex(int(user32.GetWindowLongW(h, -16)) & 0xFFFFFFFF),
        }

    before = _rects()
    target_w = int(cmd.get('width', 1920))
    target_h = int(cmd.get('height', 1080))
    mode = str(cmd.get('mode', 'auto'))
    if mode == 'auto':
        mode = 'borderless' if (target_w >= scr_w and target_h >= scr_h) else 'windowed'

    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    GWL_STYLE = -16
    WS_CAPTION = 0x00C00000
    WS_THICKFRAME = 0x00040000
    WS_MINIMIZEBOX = 0x00020000
    WS_MAXIMIZEBOX = 0x00010000
    WS_SYSMENU = 0x00080000
    WS_POPUP = 0x80000000

    style = int(user32.GetWindowLongW(h, GWL_STYLE)) & 0xFFFFFFFF
    if mode == 'borderless':
        new_style = (style & ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)) | WS_POPUP
        user32.SetWindowLongW(h, GWL_STYLE, new_style)
        user32.SetWindowPos(h, 0, 0, 0, target_w, target_h, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    else:
        rc = wintypes.RECT(0, 0, target_w, target_h)
        ex = int(user32.GetWindowLongW(h, -20)) & 0xFFFFFFFF
        user32.AdjustWindowRectEx(ctypes.byref(rc), style, False, ex)
        ow = rc.right - rc.left
        oh = rc.bottom - rc.top
        x = max(0, (scr_w - ow) // 2)
        y = max(0, (scr_h - oh) // 2)
        user32.SetWindowPos(h, 0, x, y, ow, oh, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)

    time.sleep(0.6)
    after = _rects()
    raw, _, layout = _grab_live(h)
    snap_file = bus_dir / 'frames' / f"{cmd.get('id', 'resize')}_after.jpg"
    _save_redacted(snap_file, raw)
    return {
        'ok': True,
        'op': 'resize_game',
        'screen': [scr_w, scr_h],
        'mode': mode,
        'before': before,
        'after': after,
        'layout': layout.label,
        'frame_shape': list(raw.shape[:2]),
        'file': _rel_runtime(snap_file),
    }


def _exec_enter_game(cmd, bus_dir):
    import pythoncom
    import server_profile as sp
    from entry import Entry, READY

    settings = {}
    cfg_path = ROOT / 'settings-standard.json'
    if cfg_path.is_file():
        settings = json.loads(cfg_path.read_text(encoding='utf-8'))
    launcher_path = str(cmd.get('launcher_path') or settings.get('launcher_path') or '')
    tag = str(cmd.get('id', 'enter_game'))
    log_path = bus_dir / f'log_{tag}.txt'
    notes = []
    login_needed = []

    def _log(msg):
        notes.append(str(msg))
        try:
            with log_path.open('a', encoding='utf-8') as fh:
                fh.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
        except OSError:
            pass

    entry_obj = Entry()
    entry_obj.plan = SimpleNamespace(
        launch=True,
        background=bool(cmd.get('background', True)),
        mouse_guard=bool(cmd.get('mouse_guard', True)),
        monthly_prompt=bool(cmd.get('monthly_prompt', True)),
    )
    entry_obj.server_profile = sp.from_settings(settings)
    entry_obj.account_locked = False
    entry_obj.progress.connect(_log)
    entry_obj.login_required.connect(lambda: (login_needed.append(True), _log('LOGIN_REQUIRED')))

    # Bring an existing launcher window above background windows once so Qt/WGC renders it.
    from entry import launcher_window
    from screen import locate, w, win32con
    if not locate() and launcher_path:
        lh = launcher_window(launcher_path)
        if lh:
            try:
                w.ShowWindow(lh, win32con.SW_RESTORE if w.IsIconic(lh) else win32con.SW_SHOW)
                w.SetWindowPos(lh, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                               win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
                w.SetWindowPos(lh, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                               win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
                w.SetForegroundWindow(lh)
                _log(f'已前置官方启动器 hwnd={lh}')
            except Exception as exc:
                _log(f'前置启动器提示: {exc}')
            time.sleep(1.0)

    cancel_file = bus_dir / f'cancel_{tag}.request'
    watch_done = threading.Event()
    def _watch_cancel():
        while not watch_done.wait(0.25):
            if cancel_file.exists():
                cancel_file.unlink(missing_ok=True)
                entry_obj.stop.set()
                return
    threading.Thread(target=_watch_cancel, daemon=True).start()

    folder = ROOT / 'runtime' / 'entry' if settings.get('entry_record', True) else None
    pythoncom.CoInitialize()
    try:
        result = entry_obj.loop(launcher_path, folder)
    finally:
        watch_done.set()
        pythoncom.CoUninitialize()

    return {
        'ok': result == READY,
        'op': 'enter_game',
        'result': result,
        'login_required': bool(login_needed),
        'notes': notes[-40:],
    }


def _exec_launch_gui(cmd, bus_dir):
    import psutil
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            cmdl = ' '.join(proc.info.get('cmdline') or [])
            if 'app.py' in cmdl and 'ok-sp' in cmdl.lower():
                return {'ok': True, 'op': 'launch_gui', 'already_running': True, 'pid': proc.info['pid']}
        except (psutil.Error, OSError):
            continue
    pyw = ROOT / '.venv' / 'Scripts' / 'pythonw.exe'
    exe = str(pyw if pyw.is_file() else sys.executable)
    proc = subprocess.Popen([exe, '-X', 'utf8', str(ROOT / 'app.py')], cwd=str(ROOT), close_fds=True)
    return {'ok': True, 'op': 'launch_gui', 'already_running': False, 'pid': proc.pid}


def _exec_child_connect(cmd, bus_dir):
    """Host-side only: reconnect an existing/disconnected child session using saved Windows credentials."""
    from ok.child_session import win_api
    import child_creds

    if win_api.in_child_session()[0]:
        return {'ok': False, 'op': 'child_connect', 'error': 'already_in_child_session'}
    sid = win_api.child_session_id()
    state = win_api.session_state(sid) if sid else ''
    if sid and state == 'Active':
        return {
            'ok': True,
            'op': 'child_connect',
            'already_active': True,
            'child_session_id': sid,
            'session_state': state,
        }
    if child_creds.load() is None:
        return {
            'ok': False,
            'op': 'child_connect',
            'error': 'no_saved_credentials',
            'child_session_id': sid,
            'session_state': state,
        }
    pyw = ROOT / '.venv' / 'Scripts' / 'pythonw.exe'
    exe = str(pyw if pyw.is_file() else sys.executable)
    args = [exe, '-X', 'utf8', str(ROOT / 'src' / 'dev_child_workspace.py'), '--connect-only']
    if cmd.get('minimized', True):
        args.append('--minimized')
    proc = subprocess.Popen(args, cwd=str(ROOT), close_fds=True)
    wait_sec = float(cmd.get('wait_sec', 30))
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        sid = win_api.child_session_id()
        state = win_api.session_state(sid) if sid else ''
        if sid and state == 'Active':
            return {
                'ok': True,
                'op': 'child_connect',
                'already_active': False,
                'child_session_id': sid,
                'session_state': state,
                'viewer_pid': proc.pid,
            }
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    sid = win_api.child_session_id()
    state = win_api.session_state(sid) if sid else ''
    return {
        'ok': bool(sid and state == 'Active'),
        'op': 'child_connect',
        'child_session_id': sid,
        'session_state': state,
        'viewer_pid': proc.pid,
        'error': None if (sid and state == 'Active') else 'child_connect_timeout',
    }


HANDLERS['child_probe'] = _exec_child_probe
HANDLERS['child_connect'] = _exec_child_connect


def _exec_combat_assist(cmd, bus_dir):
    """Host or child: start/status/stop the persistent standalone combat-assist process in child session."""
    import psutil
    from ok.child_session import win_api

    action = str(cmd.get('action', 'status')).strip().lower()
    state_file = CHILD_BUS_DIR / 'combat_assist.json'
    stop_file = CHILD_BUS_DIR / 'stop_combat_assist.request'

    def _status():
        if not state_file.is_file():
            return {'running': False, 'pid': 0, 'status': 'not_started'}
        try:
            d = json.loads(state_file.read_text(encoding='utf-8'))
            pid = int(d.get('pid') or 0)
            alive = bool(pid and time.time() - float(d.get('alive_at') or 0) < 15 and psutil.pid_exists(pid) and d.get('running'))
            d['alive'] = alive
            return d
        except Exception as exc:
            return {'running': False, 'error': str(exc)}

    if action == 'status':
        return {'ok': True, 'op': 'combat_assist', 'action': 'status', **_status()}
    if action == 'stop':
        stop_file.write_text('stop', encoding='utf-8')
        return {'ok': True, 'op': 'combat_assist', 'action': 'stop_requested'}
    if action == 'start':
        cur = _status()
        if cur.get('alive'):
            return {'ok': True, 'op': 'combat_assist', 'action': 'already_running', **cur}
        script = ROOT / 'src' / 'dev_combat_assist.py'
        pyw = Path(sys.executable).with_name('pythonw.exe')
        exe = pyw if pyw.is_file() else Path(sys.executable)
        if win_api.in_child_session()[0]:
            err_log = (CHILD_BUS_DIR / 'stderr_combat_assist.txt').open('ab')
            proc = subprocess.Popen(
                [str(exe), '-X', 'utf8', str(script)],
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=err_log,
                stderr=err_log,
                creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            )
            pid = proc.pid
        else:
            from dev_child_workspace import _run_in_session
            sid = int(cmd.get('child_session_id') or win_api.child_session_id() or 0)
            if not sid or win_api.session_state(sid) != 'Active':
                return {'ok': False, 'op': 'combat_assist', 'error': 'no_active_child_session'}
            _run_in_session(sid, exe, args=[str(script)], workdir=ROOT,
                            description='OK-SP Combat Assist (Child Session)', elevated=True)
            pid = 0
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            cur = _status()
            if cur.get('alive'):
                return {'ok': True, 'op': 'combat_assist', 'action': 'started', **cur}
            time.sleep(0.3)
        return {'ok': False, 'op': 'combat_assist', 'action': 'start', 'spawn_pid': pid, 'error': 'combat_assist_heartbeat_timeout', **_status()}
    return {'ok': False, 'op': 'combat_assist', 'error': f'unsupported_action: {action}'}


HANDLERS['combat_assist'] = _exec_combat_assist
HANDLERS['child_tests'] = _exec_child_tests
HANDLERS['child_enable'] = _exec_child_enable
HANDLERS['child_daemon'] = _exec_child_daemon
HANDLERS['child_launch_workspace'] = _exec_child_launch_workspace
HANDLERS['run_hotel'] = _exec_run_hotel
HANDLERS['resize_game'] = _exec_resize_game
HANDLERS['enter_game'] = _exec_enter_game
def _exec_probe_launcher(cmd, bus_dir):
    import ctypes
    import win32gui, win32ui, win32con
    from entry import launcher_window
    cfg_path = ROOT / 'settings-standard.json'
    settings = json.loads(cfg_path.read_text(encoding='utf-8')) if cfg_path.is_file() else {}
    lp = str(cmd.get('launcher_path') or settings.get('launcher_path') or '')
    h = launcher_window(lp)
    if not h:
        return {'ok': False, 'error': 'launcher_not_found'}
    out = {'hwnd': h, 'ex_before': hex(win32gui.GetWindowLong(h, -20) & 0xFFFFFFFF)}
    if cmd.get('unlayer'):
        ex = win32gui.GetWindowLong(h, -20)
        win32gui.SetWindowLong(h, -20, ex & ~0x80000)
        win32gui.SetWindowPos(h, 0, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_FRAMECHANGED)
        time.sleep(0.5)
        out['ex_after'] = hex(win32gui.GetWindowLong(h, -20) & 0xFFFFFFFF)
    l, t, r, b = win32gui.GetWindowRect(h)
    w, hh = r - l, b - t
    out['rect'] = [l, t, r, b]
    hwndDC = win32gui.GetWindowDC(h)
    mfcDC = win32ui.CreateDCFromHandle(hwndDC)
    saveDC = mfcDC.CreateCompatibleDC()
    bm = win32ui.CreateBitmap()
    bm.CreateCompatibleBitmap(mfcDC, w, hh)
    saveDC.SelectObject(bm)
    pw = {}
    for flag in (0, 2, 3):
        ok = ctypes.windll.user32.PrintWindow(h, saveDC.GetSafeHdc(), flag)
        arr = np.frombuffer(bm.GetBitmapBits(True), dtype=np.uint8).reshape((hh, w, 4))
        nz = float((arr[:, :, :3].max(axis=2) > 0).mean())
        pw[str(flag)] = {'ok': int(ok), 'mean': round(float(arr[:, :, :3].mean()), 2), 'nz': round(nz, 3)}
        if nz > 0.05:
            p = bus_dir / 'frames' / f'launcher_admin_pw_{flag}.jpg'
            _save_redacted(p, arr[:, :, :3])
            pw[str(flag)]['file'] = _rel_runtime(p)
    win32gui.DeleteObject(bm.GetHandle())
    saveDC.DeleteDC(); mfcDC.DeleteDC(); win32gui.ReleaseDC(h, hwndDC)
    out['print_window'] = pw
    if cmd.get('click_start'):
        cx = int(round(1100 / 1280 * w))
        cy = int(round(575 / 720 * hh))
        lp_arg = (cy << 16) | (cx & 0xFFFF)
        win32gui.PostMessage(h, win32con.WM_MOUSEMOVE, 0, lp_arg)
        time.sleep(0.08)
        win32gui.PostMessage(h, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp_arg)
        time.sleep(0.08)
        win32gui.PostMessage(h, win32con.WM_LBUTTONUP, 0, lp_arg)
        out['clicked_start'] = [cx, cy]
    return {'ok': True, 'op': 'probe_launcher', **out}


HANDLERS['launch_gui'] = _exec_launch_gui
HANDLERS['probe_launcher'] = _exec_probe_launcher


def _run_one_subprocess(cmd_path, res_path, timeout_sec, bus_dir=DEFAULT_BUS_DIR):
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            '--bus-dir',
            str(bus_dir),
            '--exec',
            str(cmd_path),
            '--out',
            str(res_path),
        ],
        cwd=str(ROOT),
    )
    deadline = time.monotonic() + max(5.0, float(timeout_sec))
    while proc.poll() is None:
        if _f8_pressed():
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            return 'stopped_by_f8'
        if time.monotonic() > deadline:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            return f'timeout_after_{timeout_sec}s'
        time.sleep(0.1)
    return None if proc.returncode == 0 else f'exit_code_{proc.returncode}'


def run_daemon(bus_dir=DEFAULT_BUS_DIR, poll_sec=0.15):
    bus_dir = Path(bus_dir)
    bus_dir.mkdir(parents=True, exist_ok=True)
    heartbeat_path = bus_dir / 'daemon.json'
    last_hb = 0.0
    last_cmd_id = ''
    print(f'[dev_agent_daemon] PID={os.getpid()} listening on {bus_dir}')
    print('[dev_agent_daemon] Hot-reload enabled (fresh subprocess per command). Press F8 to abort a step, Ctrl+C to quit.')
    try:
        stop_file = bus_dir / 'stop.request'
        while True:
            if stop_file.exists():
                stop_file.unlink(missing_ok=True)
                print('[dev_agent_daemon] Stop requested via stop.request.')
                break
            now = time.time()
            if now - last_hb >= 1.0:
                last_hb = now
                _atomic_write_json(heartbeat_path, {
                    'pid': os.getpid(),
                    'alive_at': round(now, 3),
                    'busy': False,
                    'last_cmd': last_cmd_id,
                })
            cmds = sorted(bus_dir.glob('cmd_*.json'))
            for cmd_path in cmds:
                cmd_id = cmd_path.stem[len('cmd_'):]
                res_path = bus_dir / f'res_{cmd_id}.json'
                try:
                    raw_cmd = json.loads(cmd_path.read_text(encoding='utf-8'))
                except Exception as exc:
                    _atomic_write_json(res_path, {'ok': False, 'id': cmd_id, 'error': f'bad_json: {exc}'})
                    cmd_path.unlink(missing_ok=True)
                    continue
                timeout_sec = float(raw_cmd.get('timeout_sec', 90))
                last_cmd_id = cmd_id
                print(f'[dev_agent_daemon] >>> {cmd_id}: op={raw_cmd.get("op")} step={raw_cmd.get("step", "")}', flush=True)
                _atomic_write_json(heartbeat_path, {
                    'pid': os.getpid(),
                    'alive_at': round(time.time(), 3),
                    'busy': True,
                    'last_cmd': cmd_id,
                })
                err = _run_one_subprocess(cmd_path, res_path, timeout_sec, bus_dir=bus_dir)
                if err and not res_path.exists():
                    _atomic_write_json(res_path, {'ok': False, 'id': cmd_id, 'op': raw_cmd.get('op', ''), 'error': err})
                cmd_path.unlink(missing_ok=True)
                print(f'[dev_agent_daemon] <<< {cmd_id}: done ({err or "ok"})', flush=True)
            time.sleep(poll_sec)
    except KeyboardInterrupt:
        print('\n[dev_agent_daemon] Stopped by user.')
    finally:
        heartbeat_path.unlink(missing_ok=True)
    return 0


def send_and_wait(payload, bus_dir=DEFAULT_BUS_DIR, wait_sec=95.0):
    bus_dir = Path(bus_dir)
    bus_dir.mkdir(parents=True, exist_ok=True)
    cmd_id = str(payload.get('id') or f'{int(time.time() * 1000)}')
    payload = dict(payload, id=cmd_id)
    cmd_path = bus_dir / f'cmd_{cmd_id}.json'
    res_path = bus_dir / f'res_{cmd_id}.json'
    res_path.unlink(missing_ok=True)
    _atomic_write_json(cmd_path, payload)
    deadline = time.monotonic() + float(wait_sec)
    while time.monotonic() < deadline:
        if res_path.exists():
            try:
                return json.loads(res_path.read_text(encoding='utf-8'))
            except (PermissionError, json.JSONDecodeError):
                time.sleep(0.05)
                continue
        time.sleep(0.15)
    raise TimeoutError(f'Timed out waiting for daemon response: {res_path}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Host executor daemon for autonomous ok-sp dev loop')
    parser.add_argument('--bus-dir', default=str(DEFAULT_BUS_DIR))
    parser.add_argument('--exec', dest='exec_cmd', default='', help='Internal: execute one cmd JSON file')
    parser.add_argument('--out', dest='out_res', default='', help='Internal: write result JSON file')
    parser.add_argument('--send', default='', help='Client helper: send a JSON command and wait for result')
    parser.add_argument('--wait', type=float, default=95.0, help='Client wait timeout in seconds')
    args = parser.parse_args(argv)

    bus_dir = Path(args.bus_dir)
    if args.exec_cmd:
        cmd = json.loads(Path(args.exec_cmd).read_text(encoding='utf-8'))
        res = execute_command_dict(cmd, bus_dir=bus_dir)
        _atomic_write_json(args.out_res, res)
        return 0
    if args.send:
        payload = json.loads(args.send)
        res = send_and_wait(payload, bus_dir=bus_dir, wait_sec=args.wait)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get('ok') else 1
    return run_daemon(bus_dir=bus_dir)


if __name__ == '__main__':
    raise SystemExit(main())
