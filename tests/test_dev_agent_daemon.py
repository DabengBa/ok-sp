import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import numpy as np

from dev_agent_daemon import _atomic_write_json, _run_one_subprocess, execute_command_dict
from dev_vision_check import write_image
from vision import Seen


class DevAgentDaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bus = Path(self.tmp.name) / 'bus'
        self.bus.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_unsupported_op_returns_clean_error(self):
        res = execute_command_dict({'id': 't1', 'op': 'does_not_exist'}, bus_dir=self.bus)
        self.assertFalse(res['ok'])
        self.assertIn('unsupported_op', res['error'])
        self.assertEqual(res['id'], 't1')

    def test_eval_vision_on_local_image_supports_1arg_and_2arg_callables(self):
        img_path = self.bus / 'sample.jpg'
        write_image(img_path, np.full((720, 1280, 3), 50, np.uint8))

        mod = types.ModuleType('_tmp_daemon_vis')
        mod.one_arg = lambda small: Seen('hit_one', 'click', (1200, 700))
        mod.two_arg = lambda small, reader: {'label': 'hit_two', 'box_720p': [10, 20, 110, 80], 'score': 0.88}
        sys.modules['_tmp_daemon_vis'] = mod
        try:
            res = execute_command_dict({
                'id': 'v1',
                'op': 'eval_vision',
                'image': str(img_path),
                'rois': ['10,20,110,80:box'],
                'points': ['1280,720:mid'],
                'coord': '2560',
                'ocr': False,
                'callables': ['_tmp_daemon_vis:one_arg', '_tmp_daemon_vis:two_arg'],
            }, bus_dir=self.bus)
        finally:
            sys.modules.pop('_tmp_daemon_vis', None)

        self.assertTrue(res['ok'], res)
        self.assertEqual(res['callables']['_tmp_daemon_vis:one_arg']['label'], 'hit_one')
        self.assertEqual(res['callables']['_tmp_daemon_vis:two_arg']['score'], 0.88)
        self.assertTrue((self.bus / 'frames' / 'v1_vis.jpg').is_file())

    def test_subprocess_exec_roundtrip_writes_result_json(self):
        cmd_path = self.bus / 'cmd_sub1.json'
        res_path = self.bus / 'res_sub1.json'
        _atomic_write_json(cmd_path, {'id': 'sub1', 'op': 'ping'})
        err = _run_one_subprocess(cmd_path, res_path, timeout_sec=30)
        self.assertIsNone(err)
        self.assertTrue(res_path.is_file())
        data = json.loads(res_path.read_text(encoding='utf-8'))
        self.assertTrue(data['ok'])
        self.assertEqual(data['op'], 'ping')
        self.assertEqual(data['id'], 'sub1')

    def test_gui_coexistence_gate_allows_idle_and_blocks_busy(self):
        import time
        from dev_agent_daemon import _ensure_gui_idle

        # No gui_state.json -> allowed
        self.assertIsNone(_ensure_gui_idle(self.bus, {'id': 'g1'}))
        # Idle GUI -> allowed
        _atomic_write_json(self.bus / 'gui_state.json', {'pid': 1, 'busy': False, 'updated_at': time.time()})
        self.assertIsNone(_ensure_gui_idle(self.bus, {'id': 'g2'}))
        # Busy GUI with auto_pause_gui=False -> blocked immediately
        _atomic_write_json(self.bus / 'gui_state.json', {'pid': 1, 'busy': True, 'updated_at': time.time()})
        blocked = _ensure_gui_idle(self.bus, {'id': 'g3', 'auto_pause_gui': False})
        self.assertEqual(blocked['error'], 'gui_busy')
        # Busy GUI with auto_pause_gui=True -> writes pause request then times out quickly
        blocked2 = _ensure_gui_idle(self.bus, {'id': 'g4', 'auto_pause_gui': True}, wait_sec=0.3)
        self.assertEqual(blocked2['error'], 'gui_busy')
        self.assertTrue((self.bus / 'gui_pause.request').is_file())

    def test_evidence_error_ocr_dedup_and_3day_pruning(self):
        import datetime
        from dev_telemetry import DevTelemetry

        root = Path(self.tmp.name)
        tel = DevTelemetry(root, evidence_retention_days=3, ocr_dedup_sec=2.0)
        # 1. Error evidence saves clean raw + annotated + json even with daily_trace off
        raw = np.full((720, 1280, 3), 80, dtype=np.uint8)
        raw_rel = tel.on_daily_error('timeout_test', label='estate', orig_raw=raw)
        self.assertIsNotNone(raw_rel)
        day_dir = root / 'evidence' / datetime.date.today().isoformat()
        err_files = list((day_dir / 'errors').glob('*'))
        self.assertTrue(any(p.name.endswith('-raw.jpg') for p in err_files))
        self.assertTrue(any(p.name.endswith('-ann.jpg') for p in err_files))
        self.assertTrue(any(p.name.endswith('.json') for p in err_files))

        # 2. OCR dedup: same ROI + same words within 2s is skipped; changed words or >2s saved
        roi = np.full((40, 120, 3), 120, dtype=np.uint8)
        c1 = tel.record_ocr(roi, (160, 50, 330, 102), [('当前可领取', 235, 76)], now=10.0)
        c2 = tel.record_ocr(roi, (160, 50, 330, 102), [('当前可领取', 235, 76)], now=10.5)
        c3 = tel.record_ocr(roi, (160, 50, 330, 102), [('04:58后可领取收益', 222, 76)], now=10.6)
        c4 = tel.record_ocr(roi, (160, 50, 330, 102), [('04:58后可领取收益', 222, 76)], now=13.0)
        self.assertIsNotNone(c1)
        self.assertIsNone(c2)
        self.assertIsNotNone(c3)
        self.assertIsNotNone(c4)
        jsonl_lines = (day_dir / 'ocr' / 'ocr.jsonl').read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(jsonl_lines), 3)

        # 3. 3-day pruning removes 4-day-old folder and keeps 2-day-old + today
        today = datetime.date(2026, 12, 26)
        old_dir = root / 'evidence' / '2026-12-22'
        keep_dir = root / 'evidence' / '2026-12-24'
        old_dir.mkdir(parents=True, exist_ok=True)
        keep_dir.mkdir(parents=True, exist_ok=True)
        removed = tel._prune_old_evidence(force=True, today=today)
        self.assertGreaterEqual(removed, 1)
        self.assertFalse(old_dir.exists())
        self.assertTrue(keep_dir.exists())

    def test_child_session_disconnected_guard_fails_fast_and_allows_offline(self):
        from unittest.mock import patch, Mock
        import screen

        fake_api = Mock()
        fake_api.in_child_session.return_value = (True, 'child')
        fake_api.current_session_id.return_value = 3
        fake_api.session_state.return_value = 'Disconnected'

        with patch.dict(sys.modules, {'ok.child_session.win_api': fake_api}):
            for op in ('snap', 'enter_game', 'run_hotel', 'resize_game'):
                res = execute_command_dict({'id': f'g_{op}', 'op': op}, bus_dir=self.bus)
                self.assertFalse(res['ok'])
                self.assertEqual(res['error'], 'child_session_disconnected')
                self.assertEqual(res['session_state'], 'Disconnected')

            # Offline eval_vision with an explicit image file stays usable even while disconnected.
            img_path = self.bus / 'offline.jpg'
            write_image(img_path, np.full((720, 1280, 3), 60, np.uint8))
            off = execute_command_dict({'id': 'off1', 'op': 'eval_vision', 'image': str(img_path), 'ocr': False}, bus_dir=self.bus)
            self.assertTrue(off['ok'], off)

            # screen.child_session_disconnected reflects the real state when now is explicit.
            self.assertTrue(screen.child_session_disconnected(now=100.0))
            fake_api.session_state.return_value = 'Active'
            self.assertFalse(screen.child_session_disconnected(now=101.0))

    def test_child_connect_checks_state_and_credentials(self):
        from unittest.mock import patch, Mock

        fake_api = Mock()
        fake_api.in_child_session.return_value = (True, 'child')
        with patch.dict(sys.modules, {'ok.child_session.win_api': fake_api}):
            res = execute_command_dict({'id': 'c1', 'op': 'child_connect'}, bus_dir=self.bus)
            self.assertFalse(res['ok'])
            self.assertEqual(res['error'], 'already_in_child_session')

        fake_api.in_child_session.return_value = (False, 'console')
        fake_api.child_session_id.return_value = 3
        fake_api.session_state.return_value = 'Active'
        with patch.dict(sys.modules, {'ok.child_session.win_api': fake_api}):
            res = execute_command_dict({'id': 'c2', 'op': 'child_connect'}, bus_dir=self.bus)
            self.assertTrue(res['ok'])
            self.assertTrue(res['already_active'])

        fake_api.session_state.return_value = 'Disconnected'
        with patch.dict(sys.modules, {'ok.child_session.win_api': fake_api}), patch('child_creds.load', return_value=None):
            res = execute_command_dict({'id': 'c3', 'op': 'child_connect'}, bus_dir=self.bus)
            self.assertFalse(res['ok'])
            self.assertEqual(res['error'], 'no_saved_credentials')


if __name__ == '__main__':
    unittest.main()
