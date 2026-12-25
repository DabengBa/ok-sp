"""Unit tests for dev_telemetry live JSONL logging and triggered snapshots."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

import combat
from actions import InputAttempt
from dev_telemetry import DevTelemetry, install, probe_prompts
from replay import Journal


def _prompt_frame(move='guard', stage=1):
    g = np.full((720, 1280), 40, np.uint8)
    for name, x, y in (('guard', 1210, 395), ('dash', 1197, 424), ('hp', 548, 667), ('e', 1200, 600)):
        t = combat.ANCHORS[name]
        h, w = t.shape
        g[y - h // 2:y - h // 2 + h, x - w // 2:x - w // 2 + w] = t
    if move:
        for kind, y in (('key_', 470), ('text_', 489)):
            t = combat.ANCHORS[kind + move][stage]
            h, w = t.shape
            g[y - h // 2:y - h // 2 + h, 640 - w // 2:640 - w // 2 + w] = t
    img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    img[700:720, 0:200] = (200, 220, 240)  # sentinel pixels in UID strip
    return img


class DevTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name)

    def _read_events(self):
        p = self.runtime / 'events.jsonl'
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text(encoding='utf-8').splitlines() if line.strip()]

    def test_journal_sink_runs_outside_lock_and_writes_jsonl(self):
        tel = DevTelemetry(self.runtime)
        seen = []

        def sink(rec):
            # Calling snapshot() here would deadlock if add() still held _lock.
            seen.append(len(journal.snapshot()))
            tel.write_event(rec)

        journal = Journal(limit=10, sink=sink)
        journal.add('state', label='战斗中', action='guard', point=[1280, 940])
        self.assertEqual(seen, [1])
        events = self._read_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['seq'], 1)
        self.assertEqual(events[0]['label'], '战斗中')

    def test_ui_log_and_rotation(self):
        tel = DevTelemetry(self.runtime, max_ui_bytes=40, max_events_bytes=80)
        tel.write_ui('first line padding text to trigger rotate')
        tel.write_ui('second line')
        self.assertTrue((self.runtime / 'ui-events.log.1').exists())
        self.assertIn('second line', (self.runtime / 'ui-events.log').read_text(encoding='utf-8'))

        tel.write_event({'seq': 1, 'kind': 'state', 'label': 'x' * 90})
        tel.write_event({'seq': 2, 'kind': 'state', 'label': 'latest'})
        self.assertTrue((self.runtime / 'events.jsonl.1').exists())
        self.assertEqual(self._read_events()[-1]['label'], 'latest')

    def test_manual_snap_request_works_without_debug_flag_and_redacts_copy(self):
        tel = DevTelemetry(self.runtime, flag_poll=0.0)
        req = self.runtime / 'snap.request'
        req.write_text('check 16:10/prompt!', encoding='utf-8')
        frame = _prompt_frame('guard')
        before = frame.copy()
        layout = SimpleNamespace(label='1280 × 720')

        tel.on_frame(frame, frame, layout, ('战斗中', (), ''), now=1.0)

        self.assertFalse(req.exists())
        self.assertTrue(np.array_equal(frame, before))  # caller buffer untouched
        events = self._read_events()
        self.assertEqual(len(events), 1)
        snap = events[0]
        self.assertEqual(snap['kind'], 'snapshot')
        self.assertEqual(snap['reason'], 'check_16_10_prompt')
        self.assertEqual(snap['prompt']['hit'], 'guard')
        saved = self.runtime / snap['file']
        self.assertTrue(saved.exists())
        decoded = cv2.imdecode(np.frombuffer(saved.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        self.assertFalse(np.array_equal(decoded[700:720, 0:200], before[700:720, 0:200]))

    def test_debug_flag_emits_probes_snapshots_and_caps_ring(self):
        tel = DevTelemetry(self.runtime, flag_poll=0.0, max_frames=2, probe_interval=0.5)
        layout = SimpleNamespace(label='1280 × 720')
        empty = _prompt_frame('')
        guard = _prompt_frame('guard')

        # Off: no probe, no snapshot
        tel.on_frame(guard, guard, layout, ('按键提示 · 右键化解', (1280, 940), 'guard'), now=1.0)
        self.assertEqual(self._read_events(), [])

        # On: enter_battle + hit_guard + near_miss / ring cap
        (self.runtime / 'debug.on').write_text('', encoding='utf-8')
        tel.on_frame(empty, empty, layout, ('战斗中', (), ''), now=2.0)
        tel.on_frame(guard, guard, layout, ('按键提示 · 右键化解', (1280, 940), 'guard'), now=2.4)
        tel.on_frame(empty, empty, layout, ('战斗中', (), ''), now=3.0)
        squashed = cv2.resize(guard[410:504, :], (1280, 66))
        near = empty.copy()
        near[437:503, :] = squashed
        tel.on_frame(near, near, layout, ('战斗中', (), ''), now=3.6)

        events = self._read_events()
        kinds = [e['kind'] for e in events]
        self.assertIn('combat_probe', kinds)
        self.assertIn('snapshot', kinds)
        hit_probes = [e for e in events if e['kind'] == 'combat_probe' and e['prompt']['hit'] == 'guard']
        self.assertTrue(hit_probes)
        self.assertGreater(hit_probes[0]['prompt']['guard']['key'], 0.9)
        self.assertGreater(hit_probes[0]['prompt']['guard']['text'], 0.9)
        jpgs = sorted((self.runtime / 'debug_frames').glob('*.jpg'))
        self.assertLessEqual(len(jpgs), 2)

    def test_input_diag_records_not_sent_reason_and_install_wires_worker(self):
        worker = SimpleNamespace(journal=Journal(), telemetry=None)
        tel = install(worker, self.runtime)
        attempt = InputAttempt(switched=True, pressed=False, cursor_busy='鼠标移动')
        tel.on_input('guard', False, attempt, background=False, frame_age_ms=12.3,
                     label='按键提示 · 右键化解', now=1.0)
        events = self._read_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['kind'], 'input_diag')
        self.assertFalse(events[0]['sent'])
        self.assertTrue(events[0]['switched'])
        self.assertEqual(events[0]['cursor_busy'], '鼠标移动')
        self.assertEqual(events[0]['frame_age_ms'], 12.3)

        worker.journal.add('configure', live=True)
        self.assertEqual(self._read_events()[-1]['kind'], 'configure')

    def test_probe_prompts_handles_empty_frame_and_strip_override(self):
        res = probe_prompts(np.zeros((720, 1280, 3), np.uint8))
        self.assertEqual(res['hit'], '')
        self.assertEqual(res['guard']['key'], 0.0)
        self.assertFalse(res['bottom'])
        guard = _prompt_frame('guard')
        res2 = probe_prompts(np.zeros((720, 1280, 3), np.uint8), strip_override=guard[434:520, 598:682])
        self.assertEqual(res2['hit'], 'guard')
        self.assertTrue(res2['bottom'])

    def test_dry_run_flag_logs_planned_action_and_saves_annotated_snapshot(self):
        tel = DevTelemetry(self.runtime, flag_poll=0.0)
        self.assertFalse(tel.dry_run_enabled(now=1.0))

        (self.runtime / 'dry_run.on').write_text('', encoding='utf-8')
        self.assertTrue(tel.dry_run_enabled(now=2.0))

        raw = np.full((720, 1280, 3), 60, np.uint8)
        raw[680:715, 10:120] = 250  # UID strip should be redacted without mutating raw
        before = raw.copy()
        from viewport import Viewport
        layout = Viewport(720, 1280)
        seen = SimpleNamespace(label='每日 · 领取奖励', point=(1280, 720))

        tel.on_dry_run('click', seen, background=True, frame_age_ms=8.5,
                       orig_raw=raw, layout=layout, now=2.1)
        # Immediate repeat within 0.6s cooldown still emits event, but throttles snapshot
        tel.on_dry_run('click', seen, background=True, frame_age_ms=9.0,
                       orig_raw=raw, layout=layout, now=2.3)

        self.assertTrue(np.array_equal(raw, before))
        events = self._read_events()
        dry_events = [e for e in events if e['kind'] == 'dry_run']
        snaps = [e for e in events if e['kind'] == 'snapshot']
        self.assertEqual(len(dry_events), 2)
        self.assertEqual(dry_events[0]['move'], 'click')
        self.assertEqual(dry_events[0]['point'], [1280, 720])
        self.assertEqual(dry_events[0]['client_point'], [640, 360])
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]['reason'], 'dry_click')
        saved = cv2.imread(str(self.runtime / snaps[0]['file']))
        self.assertIsNotNone(saved)
        # Crosshair center at (640, 360) should be drawn bright green
        self.assertGreater(int(saved[360, 640, 1]), 180)

    def test_daily_trace_saves_every_step_and_error_frame(self):
        from viewport import Viewport
        tel = DevTelemetry(self.runtime, flag_poll=0.0)
        self.assertFalse(tel.daily_trace_enabled(now=1.0))
        (self.runtime / 'daily_trace.on').write_text('', encoding='utf-8')
        self.assertTrue(tel.daily_trace_enabled(now=2.0))

        raw = np.full((720, 1280, 3), 40, np.uint8)
        layout = Viewport(720, 1280)
        f1 = tel.on_daily_step('send', 'click', point=(1000, 600), label='一键派遣 · 检查协助总览',
                               background=True, orig_raw=raw, layout=layout, now=2.1)
        f2 = tel.on_daily_error('一键派遣 · 未确认协助画面', label='一键派遣 · 检查协助总览',
                                orig_raw=raw, layout=layout, now=2.2)
        self.assertTrue((self.runtime / f1).is_file())
        self.assertTrue((self.runtime / f2).is_file())
        events = self._read_events()
        self.assertEqual([e['kind'] for e in events], ['daily_step', 'daily_error'])
        self.assertEqual(events[0]['client_point'], [500, 300])


if __name__ == '__main__':
    unittest.main()
