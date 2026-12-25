import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import cv2
import numpy as np

from combat import ANCHORS
from dev_vision_check import (
    annotate_frame,
    check_image,
    main,
    normalize_to_720p,
    parse_point,
    parse_roi,
    read_image,
    write_image,
)
from vision import Seen


class DevVisionCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_roi_and_point_support_both_720p_and_2560(self):
        roi_720 = parse_roi('100,200,300,400:btn', coord='720p')
        self.assertEqual(roi_720, {'box_720p': [100, 200, 300, 400], 'label': 'btn'})

        roi_2560 = parse_roi('200,400,600,800:btn2', coord='2560')
        self.assertEqual(roi_2560, {'box_720p': [100, 200, 300, 400], 'label': 'btn2'})

        pt_2560 = parse_point('1280,720:mid', coord='2560')
        self.assertEqual(pt_2560['point_720p'], [640, 360])
        self.assertEqual(pt_2560['point_2560'], [1280, 720])
        self.assertEqual(pt_2560['label'], 'mid')

    def test_check_image_with_combat_roi_point_and_custom_callable(self):
        frame = np.full((720, 1280, 3), 30, np.uint8)
        # Paste guard prompt anchor so combat probe hits cleanly
        icon = ANCHORS['key_guard'][0]
        text = ANCHORS['text_guard'][0]
        ih, iw = icon.shape
        th, tw = text.shape
        x = 640 - iw // 2
        y = 448
        frame[y:y + ih, x:x + iw] = cv2.cvtColor(icon, cv2.COLOR_GRAY2BGR)
        tx = 640 - tw // 2
        ty = y + 22
        frame[ty:ty + th, tx:tx + tw] = cv2.cvtColor(text, cv2.COLOR_GRAY2BGR)

        sample_path = self.root / '测试帧.jpg'
        write_image(sample_path, frame)

        # Register a temporary synthetic vision module for --callable testing
        mod = types.ModuleType('_tmp_dev_vision_mod')
        mod.detect = lambda small: [
            Seen(label='custom_btn', action='click', point=(1600, 900)),
            {'label': 'custom_box', 'box_720p': [50, 60, 180, 120], 'score': 0.95},
        ]
        sys.modules['_tmp_dev_vision_mod'] = mod
        try:
            out_dir = self.root / 'out'
            report = check_image(
                sample_path,
                out_dir=out_dir,
                combat=True,
                rois=[parse_roi('598,434,682,520:prompt')],
                points=[parse_point('1280,720:center', coord='2560')],
                callables=['_tmp_dev_vision_mod:detect'],
            )
        finally:
            sys.modules.pop('_tmp_dev_vision_mod', None)

        self.assertEqual(report['raw_shape'], [720, 1280])
        self.assertEqual(report['combat']['prompt']['hit'], 'guard')
        self.assertEqual(len(report['rois']), 1)
        self.assertGreater(report['rois'][0]['gray_mean'], 30.0)
        self.assertEqual(len(report['callables']), 2)
        self.assertEqual(report['callables'][0]['point_720p'], [800, 450])
        self.assertEqual(report['callables'][1]['box_720p'], [50, 60, 180, 120])

        annotated = Path(report['annotated'])
        self.assertTrue(annotated.is_file())
        loaded = read_image(annotated)
        self.assertEqual(loaded.shape, (720, 1280, 3))

    def test_cli_runs_on_directory_with_bank_and_json_out(self):
        sample_dir = self.root / 'frames'
        sample_dir.mkdir()
        img = np.zeros((1080, 1920, 3), np.uint8)
        write_image(sample_dir / '0001.jpg', img)

        out_dir = self.root / 'vis'
        json_out = self.root / 'report.json'
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main([
                str(sample_dir),
                '--bank', 'anchors',
                '--min-score', '0.99',
                '--out-dir', str(out_dir),
                '--json-out', str(json_out),
            ])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['raw_shape'], [1080, 1920])
        self.assertTrue(Path(parsed[0]['annotated']).is_file())
        self.assertTrue(json_out.is_file())

    def test_normalize_handles_small_crop_fallback(self):
        crop = np.zeros((200, 300, 3), np.uint8)
        small, label = normalize_to_720p(crop)
        self.assertEqual(small.shape, (720, 1280, 3))
        self.assertIn('resized', label)
        pic = annotate_frame(small, title='fallback')
        self.assertEqual(pic.shape, (720, 1280, 3))


if __name__ == '__main__':
    unittest.main()
