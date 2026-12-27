"""Variable-size OCR should not allocate two independent model sets per task."""
import gc
import threading
import time
import unittest
import weakref
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ocr_runtime as runtime


def reader(name):
    return SimpleNamespace(model_dir=name, is_openvino=True, is_npu=False,
                           force_shape=None, session=object(), _async_queue=[object()],
                           _on_openvino_complete=object())


class TestOcrRuntime(unittest.TestCase):
    def setUp(self):
        self.det, self.rec = reader('det'), reader('rec')
        self.engine = SimpleNamespace(text_detector=self.det, text_recognizer=self.rec)
        self.ov = Mock()
        self.core = self.ov.Core.return_value
        self.core.read_model.return_value.inputs = [SimpleNamespace(any_name='input')]

    def test_both_models_keep_dynamic_shapes_and_asynchronous_callbacks(self):
        sessions, queues = [object(), object()], [Mock(), Mock()]
        self.core.compile_model.side_effect = sessions
        self.ov.AsyncInferQueue.side_effect = queues
        self.assertTrue(runtime._limit_cpu_cache(self.engine, self.ov))
        self.assertEqual([self.det.session, self.rec.session], sessions)
        for i, model in enumerate((self.det, self.rec)):
            self.assertIs(model._async_queue, queues[i])
            queues[i].set_callback.assert_called_once_with(model._on_openvino_complete)
            options = self.core.compile_model.call_args_list[i].kwargs
            self.assertEqual(options['device_name'], 'CPU')
            self.assertEqual(options['config'], {'CPU_RUNTIME_CACHE_CAPACITY': 8})
        self.core.read_model.return_value.reshape.assert_called_with({'input': [-1, 3, -1, -1]})

    def test_second_compile_failure_leaves_both_sessions_usable(self):
        before = [(p.session, p._async_queue) for p in (self.det, self.rec)]
        self.core.compile_model.side_effect = [object(), RuntimeError('unsupported')]
        with self.assertRaises(RuntimeError):
            runtime._limit_cpu_cache(self.engine, self.ov)
        self.assertEqual(before, [(p.session, p._async_queue) for p in (self.det, self.rec)])

    def test_never_replace_npu_static_or_non_openvino_backends(self):
        for field, value in [('is_npu', True), ('is_openvino', False), ('force_shape', (1,3,48,320))]:
            with self.subTest(field=field), patch.object(self.rec, field, value):
                self.assertFalse(runtime._limit_cpu_cache(self.engine, self.ov))
        self.ov.Core.assert_not_called()

    def test_concurrent_acquire_shares_models_without_pinning_after_idle(self):
        class Engine:
            pass
        started = threading.Barrier(4)
        created = []
        def create():
            time.sleep(.01)
            engine = Engine()
            created.append(weakref.ref(engine))
            return engine
        def acquire(_):
            started.wait(timeout=5)
            return runtime.acquire()
        with patch.object(runtime, '_engine', None), patch.object(runtime, '_build', create):
            with ThreadPoolExecutor(max_workers=4) as pool:
                group = list(pool.map(acquire, range(4)))
            self.assertEqual(len(created), 1)
            self.assertTrue(all(e is group[0] for e in group))
            del group
            gc.collect()
            self.assertIsNone(created[0]())
            runtime.acquire()
            self.assertEqual(len(created), 2)


if __name__ == '__main__':
    unittest.main()
