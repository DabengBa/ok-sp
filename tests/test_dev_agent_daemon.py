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


if __name__ == '__main__':
    unittest.main()
