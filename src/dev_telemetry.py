"""Local dev telemetry for live agent debugging on the dev branch.

Writes strictly inside runtime/ (gitignored) without affecting normal behavior
when debug flags are absent:
- runtime/events.jsonl: real-time structured Journal stream (rotated at 5 MB).
- runtime/ui-events.log: mirror of Panel.note() UI log entries (rotated at 2 MB).
- runtime/snap.request: one-shot remote snapshot trigger (optional tag text).
  Saves the next raw frame with UID redacted into runtime/debug_frames/ and
  deletes snap.request automatically.
- runtime/debug.on (or OKSP_DEBUG=1): enables throttled combat_probe metrics,
  input_diag failure reasons, and ring-buffered UID-redacted keyframe snapshots.
- runtime/dry_run.on (or OKSP_DRY_RUN=1): intercepts worker inputs before
  dispatching to the game, logs planned actions/coordinates to events.jsonl,
  and saves crosshair-annotated UID-redacted snapshots to runtime/debug_frames/.
"""
import datetime
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from combat import ANCHORS, defense_prompt, hud_scores
from project_paths import ROOT
from screen import redact_preview_uid
from viewport import client_point

_TAG_RE = re.compile(r'[^A-Za-z0-9_-]+')


def _sanitize_tag(raw, default='manual'):
    clean = _TAG_RE.sub('_', (raw or '').strip()).strip('_')
    return clean[:32] or default


def _rotate_if_needed(path, max_bytes):
    try:
        if path.exists() and path.stat().st_size >= max_bytes:
            backup = path.with_name(path.name + '.1')
            os.replace(path, backup)
    except OSError:
        pass


def probe_prompts(small, *, strip_override=None):
    """Return best template match scores for both defense prompts on a 720p frame."""
    left, top = 598, 434
    center = small[top:520, left:682] if strip_override is None else strip_override
    gray = cv2.cvtColor(center, cv2.COLOR_BGR2GRAY) if center.ndim == 3 else center
    hit, hit_xy = defense_prompt(small, strip_override=strip_override)
    detail = {'bottom': strip_override is not None}
    for move in ('guard', 'dodge'):
        best = {'key': 0.0, 'text': 0.0, 'stage': -1, 'xy': []}
        for stage, (icon, text) in enumerate(zip(ANCHORS['key_' + move], ANCHORS['text_' + move])):
            ih, iw = icon.shape
            start = 640 - left - iw // 2 - 20
            strip = gray[:66, start:start + iw + 40]
            _, sc, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(strip, icon, cv2.TM_CCOEFF_NORMED))
            x += start
            cx = x + iw // 2
            label = gray[y + 19:y + 38, cx - 14:cx + 14]
            if label.shape[0] >= text.shape[0] and label.shape[1] >= text.shape[1]:
                tsc = float(cv2.matchTemplate(label, text, cv2.TM_CCOEFF_NORMED).max())
            else:
                tsc = -1.0
            if float(sc) > best['key']:
                best = {
                    'key': round(float(sc), 3),
                    'text': round(tsc, 3),
                    'stage': stage,
                    'xy': [int(left + cx), int(top + y + ih // 2)],
                }
        detail[move] = best
    detail['hit'] = hit
    detail['hit_xy'] = list(hit_xy) if hit_xy else []
    return detail


_ACTIVE_TELEMETRY = None


class DevTelemetry:
    def __init__(self, runtime_dir=None, *, max_events_bytes=5_000_000, max_ui_bytes=2_000_000,
                 max_frames=30, probe_interval=0.5, idle_probe_interval=1.5, flag_poll=0.2,
                 evidence_retention_days=3, ocr_dedup_sec=2.0):
        global _ACTIVE_TELEMETRY
        base = runtime_dir or os.environ.get('OKSP_RUNTIME_DIR') or (ROOT / 'runtime')
        self.runtime = Path(base)
        self.events_path = self.runtime / 'events.jsonl'
        self.ui_path = self.runtime / 'ui-events.log'
        self.debug_flag = self.runtime / 'debug.on'
        self.dry_run_flag = self.runtime / 'dry_run.on'
        self.daily_trace_flag = self.runtime / 'daily_trace.on'
        self.snap_request = self.runtime / 'snap.request'
        self.frames_dir = self.runtime / 'debug_frames'
        self.daily_frames_dir = self.runtime / 'daily_trace'
        self.evidence_dir = self.runtime / 'evidence'
        self.evidence_retention_days = int(evidence_retention_days)
        self.ocr_dedup_sec = float(ocr_dedup_sec)
        self.max_events_bytes = max_events_bytes
        self.max_ui_bytes = max_ui_bytes
        self.max_frames = max_frames
        self.max_daily_frames = 120
        self.probe_interval = probe_interval
        self.idle_probe_interval = idle_probe_interval
        self.flag_poll = flag_poll
        self._lock = threading.Lock()
        self._flag_checked = -1e9
        self._debug_on = False
        self._dry_checked = -1e9
        self._dry_run_on = False
        self._daily_checked = -1e9
        self._daily_trace_on = False
        self._snap_checked = -1e9
        self._last_probe = -1e9
        self._last_prune = -1e9
        self._last_battle = False
        self._last_hit = ''
        self._last_near = False
        self._last_snap = {}
        self._ocr_last = {}
        self._frame_seq = 0
        self._daily_seq = 0
        self._ocr_seq = 0
        self._gui_timer = None
        self._warned = False
        _ACTIVE_TELEMETRY = self

    def _warn_once(self, msg, exc):
        if not self._warned:
            self._warned = True
            logging.warning('dev_telemetry %s: %s', msg, exc)

    def _append_line(self, path, line, max_bytes):
        with self._lock:
            try:
                self.runtime.mkdir(parents=True, exist_ok=True)
                _rotate_if_needed(path, max_bytes)
                with open(path, 'a', encoding='utf-8') as fh:
                    fh.write(line + '\n')
                    fh.flush()
            except OSError as exc:
                self._warn_once('write failed', exc)

    def write_event(self, record):
        payload = json.dumps(record, ensure_ascii=False, separators=(',', ':'))
        self._append_line(self.events_path, payload, self.max_events_bytes)

    def write_ui(self, msg):
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        self._append_line(self.ui_path, f'{stamp}  {msg}', self.max_ui_bytes)

    def _emit_extra(self, kind, **fields):
        record = {'time': round(time.time(), 3), 'kind': kind}
        record.update(fields)
        self.write_event(record)

    def debug_enabled(self, now=None):
        if os.environ.get('OKSP_DEBUG') == '1':
            return True
        now = time.monotonic() if now is None else now
        if now - self._flag_checked >= self.flag_poll:
            self._flag_checked = now
            self._debug_on = self.debug_flag.exists()
        return self._debug_on

    def dry_run_enabled(self, now=None):
        if os.environ.get('OKSP_DRY_RUN') == '1':
            return True
        now = time.monotonic() if now is None else now
        if now - self._dry_checked >= self.flag_poll:
            self._dry_checked = now
            self._dry_run_on = self.dry_run_flag.exists()
        return self._dry_run_on

    def daily_trace_enabled(self, now=None):
        if os.environ.get('OKSP_DAILY_TRACE') == '1':
            return True
        now = time.monotonic() if now is None else now
        if now - self._daily_checked >= self.flag_poll:
            self._daily_checked = now
            self._daily_trace_on = self.daily_trace_flag.exists()
        return self._daily_trace_on or self.debug_enabled(now) or self.dry_run_enabled(now)

    def _consume_snap_request(self, now):
        if now - self._snap_checked < self.flag_poll:
            return None
        self._snap_checked = now
        if not self.snap_request.exists():
            return None
        try:
            tag = self.snap_request.read_text(encoding='utf-8', errors='replace')
        except OSError:
            tag = ''
        try:
            self.snap_request.unlink()
        except OSError as exc:
            self._warn_once('unlink snap.request failed', exc)
            return None
        return _sanitize_tag(tag)

    def _can_snap(self, key, now, cooldown):
        if now - self._last_snap.get(key, -1e9) < cooldown:
            return False
        self._last_snap[key] = now
        return True

    def _save_frame(self, orig_raw, reason, layout, *, scores=None, prompts=None, label='', overlay=None):
        if orig_raw is None or getattr(orig_raw, 'ndim', 0) != 3 or orig_raw.size == 0:
            return None
        pic = np.ascontiguousarray(orig_raw.copy())
        redact_preview_uid(pic)
        if overlay is not None:
            overlay(pic)
        ok, buf = cv2.imencode('.jpg', pic, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            return None
        tag = _sanitize_tag(reason, 'snap')
        stamp = time.strftime('%Y%m%d_%H%M%S')
        ms = int((time.time() % 1) * 1000)
        with self._lock:
            self._frame_seq += 1
            filename = f'{self._frame_seq:04d}-{stamp}_{ms:03d}-{tag}.jpg'
            try:
                self.frames_dir.mkdir(parents=True, exist_ok=True)
                target = self.frames_dir / filename
                tmp = target.with_suffix('.jpg.tmp')
                tmp.write_bytes(buf.tobytes())
                os.replace(tmp, target)
                files = sorted(self.frames_dir.glob('*.jpg'))
                for stale in files[:-self.max_frames]:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            except OSError as exc:
                self._warn_once('save snapshot failed', exc)
                return None
        rel = f'debug_frames/{filename}'
        self._emit_extra(
            'snapshot',
            file=rel,
            reason=tag,
            layout=getattr(layout, 'label', ''),
            raw_shape=[int(orig_raw.shape[0]), int(orig_raw.shape[1])],
            label=label,
            hud_scores=scores,
            prompt=prompts,
        )
        return rel

    def on_frame(self, orig_raw, small, layout, battle, now, *, strip=None):
        try:
            manual_tag = self._consume_snap_request(now)
            debug = self.debug_enabled(now)
            if not manual_tag and not debug:
                self._last_battle = bool(battle)
                self._last_hit = ''
                self._last_near = False
                return
            scores = [round(float(x), 3) for x in hud_scores(small)]
            prompts = probe_prompts(small, strip_override=strip)
            if manual_tag:
                self._save_frame(orig_raw, manual_tag, layout, scores=scores, prompts=prompts,
                                 label=battle[0] if battle else '')
            if not debug:
                return
            in_battle = bool(battle)
            hit = prompts['hit']
            near = (not hit) and any(
                prompts[m]['key'] >= 0.45 or prompts[m]['text'] >= 0.40
                for m in ('guard', 'dodge')
            )
            entered = in_battle and not self._last_battle
            interval = self.probe_interval if in_battle else self.idle_probe_interval
            changed = (hit and hit != self._last_hit) or (near and not self._last_near) or entered
            if changed or now - self._last_probe >= interval:
                self._last_probe = now
                self._emit_extra(
                    'combat_probe',
                    layout=getattr(layout, 'label', ''),
                    raw_shape=[int(orig_raw.shape[0]), int(orig_raw.shape[1])],
                    active=in_battle,
                    battle=list(battle) if battle else None,
                    hud_scores=scores,
                    prompt=prompts,
                )
            if entered and self._can_snap('enter', now, 0.5):
                self._save_frame(orig_raw, 'enter_battle', layout, scores=scores, prompts=prompts,
                                 label=battle[0])
            elif hit and hit != self._last_hit and self._can_snap('hit', now, 0.25):
                self._save_frame(orig_raw, f'hit_{hit}', layout, scores=scores, prompts=prompts,
                                 label=battle[0])
            elif near and not self._last_near and self._can_snap('near', now, 0.6):
                self._save_frame(orig_raw, 'near_miss', layout, scores=scores, prompts=prompts,
                                 label=battle[0] if battle else '')
            self._last_battle = in_battle
            self._last_hit = hit
            self._last_near = near
        except Exception as exc:
            self._warn_once('on_frame failed', exc)

    def on_input(self, move, sent, attempt, *, background, frame_age_ms, label,
                 orig_raw=None, layout=None, now=None):
        try:
            now = time.monotonic() if now is None else now
            debug = self.debug_enabled(now)
            if sent and not debug:
                return
            self._emit_extra(
                'input_diag',
                move=move,
                sent=bool(sent),
                pressed=bool(getattr(attempt, 'pressed', False)),
                switched=bool(getattr(attempt, 'switched', False)),
                cursor_busy=getattr(attempt, 'cursor_busy', ''),
                cursor_moved=bool(getattr(attempt, 'cursor_moved', False)),
                cursor_wait_timeout=bool(getattr(attempt, 'cursor_wait_timeout', False)),
                background=bool(background),
                frame_age_ms=frame_age_ms,
                label=label,
            )
            if not sent and debug and orig_raw is not None and self._can_snap('not_sent', now, 0.5):
                self._save_frame(orig_raw, f'not_sent_{move}', layout, label=label)
        except Exception as exc:
            self._warn_once('on_input failed', exc)

    def on_dry_run(self, move, seen, *, background, frame_age_ms, orig_raw=None, layout=None, now=None):
        try:
            now = time.monotonic() if now is None else now
            label = str(getattr(seen, 'label', '') or '')
            raw_pt = getattr(seen, 'point', ()) or ()
            pt = [int(raw_pt[0]), int(raw_pt[1])] if len(raw_pt) == 2 else None
            cxy = None
            if pt is not None and (layout is not None or orig_raw is not None):
                shape = layout if layout is not None else orig_raw.shape
                try:
                    cx, cy = client_point(shape, tuple(pt))
                    cxy = [int(cx), int(cy)]
                except Exception:
                    cxy = None
            self._emit_extra(
                'dry_run',
                move=str(move),
                label=label,
                point=pt,
                client_point=cxy,
                background=bool(background),
                frame_age_ms=frame_age_ms,
                layout=getattr(layout, 'label', ''),
            )
            snap_key = f'dry:{move}:{label}'
            if orig_raw is not None and self._can_snap(snap_key, now, 0.6):
                def _draw(pic):
                    _annotate_dry_run(pic, move, label, pt=pt, client_xy=cxy)
                self._save_frame(orig_raw, f'dry_{move}', layout, label=label, overlay=_draw)
        except Exception as exc:
            self._warn_once('on_dry_run failed', exc)

    def _save_daily_frame(self, orig_raw, tag, layout, *, overlay=None):
        if orig_raw is None or getattr(orig_raw, 'ndim', 0) != 3 or orig_raw.size == 0:
            return None
        pic = np.ascontiguousarray(orig_raw.copy())
        redact_preview_uid(pic)
        if overlay is not None:
            overlay(pic)
        ok, buf = cv2.imencode('.jpg', pic, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            return None
        clean_tag = _sanitize_tag(tag, 'step')
        stamp = time.strftime('%H%M%S')
        ms = int((time.time() % 1) * 1000)
        with self._lock:
            self._daily_seq += 1
            seq = self._daily_seq
            filename = f'{seq:04d}-{stamp}_{ms:03d}-{clean_tag}.jpg'
            try:
                self.daily_frames_dir.mkdir(parents=True, exist_ok=True)
                target = self.daily_frames_dir / filename
                tmp = target.with_suffix('.jpg.tmp')
                tmp.write_bytes(buf.tobytes())
                os.replace(tmp, target)
                files = sorted(self.daily_frames_dir.glob('*.jpg'))
                for stale in files[:-self.max_daily_frames]:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            except OSError as exc:
                self._warn_once('save daily trace frame failed', exc)
                return None
        return f'daily_trace/{filename}'

    def on_daily_frame(self, orig_raw, layout, now=None):
        try:
            now = time.monotonic() if now is None else now
            manual_tag = self._consume_snap_request(now)
            if manual_tag:
                self._save_frame(orig_raw, manual_tag, layout, label='daily')
        except Exception as exc:
            self._warn_once('on_daily_frame failed', exc)

    def on_daily_step(self, phase, move, point=(), *, label='', background=False,
                      dry_run=False, orig_raw=None, layout=None, now=None):
        try:
            now = time.monotonic() if now is None else now
            pt = [int(point[0]), int(point[1])] if len(point) == 2 else None
            cxy = None
            if pt is not None and (layout is not None or orig_raw is not None):
                shape = layout if layout is not None else orig_raw.shape
                try:
                    cx, cy = client_point(shape, tuple(pt))
                    cxy = [int(cx), int(cy)]
                except Exception:
                    cxy = None
            step_num = self._daily_seq + 1
            rel = None
            if orig_raw is not None:
                prefix = 'DRY-RUN' if dry_run else f'STEP {step_num:03d}'
                def _draw(pic):
                    _annotate_dry_run(pic, f'{phase}:{move}', label, pt=pt, client_xy=cxy, prefix=prefix)
                rel = self._save_daily_frame(orig_raw, f'{phase}_{move}', layout, overlay=_draw)
            self._emit_extra(
                'daily_step',
                step=step_num,
                phase=str(phase),
                move=str(move),
                label=str(label or ''),
                point=pt,
                client_point=cxy,
                background=bool(background),
                dry_run=bool(dry_run),
                layout=getattr(layout, 'label', ''),
                file=rel,
            )
            return rel
        except Exception as exc:
            self._warn_once('on_daily_step failed', exc)
            return None

    def _prune_old_evidence(self, now=None, *, force=False, today=None):
        now = time.monotonic() if now is None else now
        if not force and now - self._last_prune < 3600.0:
            return 0
        self._last_prune = now
        if not self.evidence_dir.is_dir():
            return 0
        today = today or datetime.date.today()
        cutoff = today - datetime.timedelta(days=max(0, self.evidence_retention_days))
        removed = 0
        for child in self.evidence_dir.iterdir():
            if not child.is_dir():
                continue
            try:
                day = datetime.date.fromisoformat(child.name)
            except ValueError:
                continue
            if day < cutoff:
                try:
                    shutil.rmtree(child)
                    removed += 1
                except OSError as exc:
                    self._warn_once('prune evidence failed', exc)
        return removed

    def ocr_evidence_enabled(self):
        return os.environ.get('OKSP_OCR_EVIDENCE', '1') != '0'

    def _save_evidence_error(self, orig_raw, reason, label, layout, now=None):
        self._prune_old_evidence(now)
        day_str = datetime.date.today().isoformat()
        err_dir = self.evidence_dir / day_str / 'errors'
        stamp = time.strftime('%H%M%S')
        ms = int((time.time() % 1) * 1000)
        tag = _sanitize_tag(label or reason, 'error')[:24]
        stem = f'{stamp}_{ms:03d}-{tag}'
        raw_rel = None
        ann_rel = None
        try:
            err_dir.mkdir(parents=True, exist_ok=True)
            if orig_raw is not None and getattr(orig_raw, 'ndim', 0) == 3 and orig_raw.size > 0:
                raw_pic = np.ascontiguousarray(orig_raw.copy())
                redact_preview_uid(raw_pic)
                ok_raw, buf_raw = cv2.imencode('.jpg', raw_pic, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
                if ok_raw:
                    raw_path = err_dir / f'{stem}-raw.jpg'
                    raw_path.write_bytes(buf_raw.tobytes())
                    raw_rel = f'evidence/{day_str}/errors/{raw_path.name}'
                ann_pic = raw_pic.copy()
                _annotate_dry_run(ann_pic, 'ERROR', str(reason or label), prefix='DAILY-ERR')
                ok_ann, buf_ann = cv2.imencode('.jpg', ann_pic, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
                if ok_ann:
                    ann_path = err_dir / f'{stem}-ann.jpg'
                    ann_path.write_bytes(buf_ann.tobytes())
                    ann_rel = f'evidence/{day_str}/errors/{ann_path.name}'
            meta = {
                'time': round(time.time(), 3),
                'reason': str(reason or ''),
                'label': str(label or ''),
                'layout': getattr(layout, 'label', ''),
                'raw_file': raw_rel,
                'ann_file': ann_rel,
            }
            (err_dir / f'{stem}.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            self._warn_once('save error evidence failed', exc)
        return raw_rel, ann_rel

    def on_daily_error(self, reason, *, label='', orig_raw=None, layout=None, now=None):
        try:
            raw_rel, ann_rel = self._save_evidence_error(orig_raw, reason, label, layout, now=now)
            rel = None
            if orig_raw is not None and self.daily_trace_enabled(now):
                def _draw(pic):
                    _annotate_dry_run(pic, 'ERROR', str(reason or label), prefix='DAILY-ERR')
                rel = self._save_daily_frame(orig_raw, 'error', layout, overlay=_draw)
            self._emit_extra(
                'daily_error',
                reason=str(reason or ''),
                label=str(label or ''),
                layout=getattr(layout, 'label', ''),
                file=rel or ann_rel,
                raw_file=raw_rel,
            )
            return raw_rel or rel
        except Exception as exc:
            self._warn_once('on_daily_error failed', exc)
            return None

    def record_ocr(self, roi_bgr, box, words, *, threshold=0.83, scale=1.0, elapsed_ms=None, now=None):
        if not self.ocr_evidence_enabled():
            return None
        try:
            now = time.monotonic() if now is None else now
            x, y, r, b = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
            key = (x, y, r, b)
            words_sig = tuple((str(s), int(wx), int(wy)) for s, wx, wy in (words or ()))
            with self._lock:
                prev = self._ocr_last.get(key)
                if prev is not None and prev[0] == words_sig and (now - prev[1]) < self.ocr_dedup_sec:
                    return None
                self._ocr_last[key] = (words_sig, now)
                self._ocr_seq += 1
                seq = self._ocr_seq
            self._prune_old_evidence(now)
            day_str = datetime.date.today().isoformat()
            ocr_dir = self.evidence_dir / day_str / 'ocr'
            ocr_dir.mkdir(parents=True, exist_ok=True)
            crop_rel = None
            if roi_bgr is not None and getattr(roi_bgr, 'size', 0) > 0:
                crop = np.ascontiguousarray(roi_bgr.copy())
                if x < 300 and b > 670 and crop.ndim == 3:
                    ch, cw = crop.shape[:2]
                    crop[max(0, ch - 36):ch, :min(cw, 260)] = 0
                ok, buf = cv2.imencode('.jpg', crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                if ok:
                    stamp = time.strftime('%H%M%S')
                    ms = int((time.time() % 1) * 1000)
                    fname = f'{stamp}_{ms:03d}-{seq:05d}-{x}_{y}_{r}_{b}.jpg'
                    (ocr_dir / fname).write_bytes(buf.tobytes())
                    crop_rel = f'evidence/{day_str}/ocr/{fname}'
            rec = {
                'time': round(time.time(), 3),
                'box': [x, y, r, b],
                'threshold': float(threshold),
                'scale': float(scale),
                'words': [[str(s), int(wx), int(wy)] for s, wx, wy in (words or ())],
                'crop': crop_rel,
            }
            if elapsed_ms is not None:
                rec['elapsed_ms'] = round(float(elapsed_ms), 1)
            self._append_line(ocr_dir / 'ocr.jsonl', json.dumps(rec, ensure_ascii=False, separators=(',', ':')), 20_000_000)
            return crop_rel
        except Exception as exc:
            self._warn_once('record_ocr failed', exc)
            return None

    def attach_gui(self, panel, *, bus_dir=None, interval_ms=500):
        """Publish GUI busy/idle state for dev_agent_daemon coexistence and honor pause requests."""
        try:
            from PySide6.QtCore import QTimer
        except Exception:
            return None
        bdir = Path(bus_dir) if bus_dir else (self.runtime / 'agent_bus')
        state_path = bdir / 'gui_state.json'
        pause_req = bdir / 'gui_pause.request'

        def _is_busy():
            worker = getattr(panel, 'worker', None)
            child = getattr(panel, 'child_control', None)
            suite = getattr(panel, 'suite', None)
            return bool(
                getattr(panel, 'running', False)
                or getattr(panel, 'entering', False)
                or getattr(panel, 'brewing', False)
                or getattr(panel, 'hotel_active', False)
                or getattr(worker, 'preparing', False)
                or getattr(worker, 'inventory_scanning', False)
                or getattr(child, 'active', False)
                or getattr(suite, 'running', False)
            )

        def _write_state():
            try:
                bdir.mkdir(parents=True, exist_ok=True)
                payload = {
                    'pid': os.getpid(),
                    'busy': _is_busy(),
                    'running': bool(getattr(panel, 'running', False)),
                    'entering': bool(getattr(panel, 'entering', False)),
                    'brewing': bool(getattr(panel, 'brewing', False)),
                    'updated_at': round(time.time(), 3),
                }
                tmp = state_path.with_suffix('.json.tmp')
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                os.replace(tmp, state_path)
            except OSError:
                pass

        def _poll():
            if pause_req.exists():
                try:
                    pause_req.unlink()
                except OSError:
                    pass
                if _is_busy() and hasattr(panel, 'toggle'):
                    try:
                        panel.toggle()
                    except Exception as exc:
                        self._warn_once('gui auto-pause failed', exc)
            _write_state()

        def _cleanup():
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass

        timer = QTimer(panel)
        timer.setInterval(int(interval_ms))
        timer.timeout.connect(_poll)
        timer.start()
        if hasattr(panel, 'destroyed'):
            panel.destroyed.connect(_cleanup)
        self._gui_timer = timer
        _write_state()
        return timer


def record_ocr_evidence(roi_bgr, box, words, *, threshold=0.83, scale=1.0, elapsed_ms=None):
    global _ACTIVE_TELEMETRY
    if os.environ.get('OKSP_OCR_EVIDENCE', '1') == '0':
        return None
    tel = _ACTIVE_TELEMETRY
    if tel is None:
        tel = DevTelemetry()
    return tel.record_ocr(roi_bgr, box, words, threshold=threshold, scale=scale, elapsed_ms=elapsed_ms)


def _annotate_dry_run(pic, move, label, *, pt=None, client_xy=None, prefix='DRY-RUN'):
    h, w = pic.shape[:2]
    banner = f'{prefix} | {move}'
    if pt is not None:
        banner += f' @2560({pt[0]},{pt[1]})'
    if client_xy is not None:
        banner += f' -> px({client_xy[0]},{client_xy[1]})'
    cv2.rectangle(pic, (8, 8), (min(w - 8, 8 + max(260, len(banner) * 10)), 38), (20, 20, 20), -1)
    cv2.rectangle(pic, (8, 8), (min(w - 8, 8 + max(260, len(banner) * 10)), 38), (0, 215, 255), 1)
    cv2.putText(pic, banner, (16, 29), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 235, 255), 1, cv2.LINE_AA)
    if client_xy is not None:
        px = max(0, min(w - 1, int(client_xy[0])))
        py = max(0, min(h - 1, int(client_xy[1])))
        cv2.circle(pic, (px, py), 14, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.line(pic, (max(0, px - 22), py), (min(w - 1, px + 22), py), (0, 235, 255), 2)
        cv2.line(pic, (px, max(0, py - 22)), (px, min(h - 1, py + 22)), (0, 235, 255), 2)
        cv2.circle(pic, (px, py), 3, (0, 255, 0), -1)


def install(worker, runtime_dir=None):
    telemetry = DevTelemetry(runtime_dir=runtime_dir)
    worker.telemetry = telemetry
    worker.journal.set_sink(telemetry.write_event)
    return telemetry
