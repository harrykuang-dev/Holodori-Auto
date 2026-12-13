import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import cv2
import numpy as np

from holodori.diagnostic_io import lower_thread_priority, scrub_user_paths
from holodori.modules import ROOT


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class DeveloperDiagnosticsPerformanceContractTests(unittest.TestCase):
    def test_lower_thread_priority_and_fast_scrub_user_paths(self):
        errors = []

        def worker():
            try:
                lower_thread_priority()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

        with patch.dict(os.environ, {'USERPROFILE': r'C:\Users\alice'}):
            root = Path(r'D:\diag\run-1')
            payload = {
                'plain': 'repair_window_supported',
                'num': 42,
                'nested': [r'C:\Users\alice\file.txt', 'C:/Users/bob/other.png', str(root / 'frame.jpg')],
                'path_obj': Path(r'C:\Users\alice\sub\img.jpg'),
            }
            cleaned = scrub_user_paths(
                payload,
                root=root,
                root_label='session',
                user_placeholder='<user>',
                match_windows_users=True,
            )
            self.assertEqual(cleaned['plain'], 'repair_window_supported')
            self.assertEqual(cleaned['num'], 42)
            self.assertEqual(cleaned['nested'][0], r'<user>\file.txt')
            self.assertEqual(cleaned['nested'][1], '<user>/other.png')
            self.assertEqual(cleaned['nested'][2], r'session\frame.jpg')
            self.assertEqual(cleaned['path_obj'], r'<user>\sub\img.jpg')

    def test_jump_rope_batches_trace_writes_and_skips_redundant_resize(self):
        jr_dir = str(ROOT / 'components' / 'jump_rope')
        added = jr_dir not in sys.path
        if added:
            sys.path.insert(0, jr_dir)
        self.addCleanup(lambda: sys.path.remove(jr_dir) if added and jr_dir in sys.path else None)
        saved_modules = {k: sys.modules.get(k) for k in ('session_diagnostics', 'diagnostics')}
        self.addCleanup(
            lambda: [
                sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None)
                for k, v in saved_modules.items()
            ]
        )

        jr_sd = _load_module('session_diagnostics', ROOT / 'components' / 'jump_rope' / 'session_diagnostics.py')
        jr_diag = _load_module('test_jr_diag_opt', ROOT / 'components' / 'jump_rope' / 'diagnostics.py')

        with tempfile.TemporaryDirectory() as folder:
            session = jr_sd.SessionDiagnostics(folder, {'app_version': '1.3.3'})
            stream = session._stream
            truncates = []

            class CountingStream:
                def __getattr__(self, key):
                    return getattr(stream, key)

                def truncate(self, *args):
                    truncates.append(1)
                    return stream.truncate(*args)

            session._stream = CountingStream()
            for idx in range(25):
                self.assertTrue(session.event('observation', trace=True, frame_id=idx, reason='floor'))
            self.assertLessEqual(len(truncates), 2)
            self.assertTrue(session.event('native_input', trace=False, frame_id=24))
            session.close(stop_reason='round_finished')
            doc = json.loads(session.path.read_text(encoding='utf-8'))
            self.assertEqual(len([e for e in doc['events'] if e['type'] == 'observation']), 25)
            self.assertEqual(doc['events'][-1]['retained_events'], 26)

        with tempfile.TemporaryDirectory() as folder:
            frame = np.zeros((540, 960, 3), dtype=np.uint8)
            frame[204:218, 74:90] = (0, 220, 0)
            frame[204:218, 99:115] = (0, 220, 0)
            with patch.object(jr_diag.cv2, 'resize', wraps=jr_diag.cv2.resize) as spy_resize:
                recorder = jr_diag.RoundDiagnostics(Path(folder) / 'round.mp4', frame)
                recorder.add(frame, 0.1, hud=True, telemetry={'phase': 'round', 'frame_id': 1, 'capture_ns': 1_000_000_000})
                recorder.close(stop_reason='round_finished', tap_count=0)
                recorder.session.close()
                spy_resize.assert_not_called()
            doc = json.loads((Path(folder) / 'round' / 'diagnostics.json').read_text(encoding='utf-8'))
            obs = [e for e in doc['events'] if e['type'] == 'observation']
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]['hearts'], 2)

    def test_fishing_trace_buffering_and_stored_jpeg_zip(self):
        fish_diag = _load_module('test_fish_diag_opt', ROOT / 'components' / 'fishing' / 'diagnostics.py')
        with tempfile.TemporaryDirectory() as folder:
            trace = fish_diag.BoundedTrace(folder, 'seconds,state\n')
            underlying = trace._file
            writes = []

            class CountingFile:
                def __getattr__(self, key):
                    return getattr(underlying, key)

                def write(self, data):
                    writes.append(len(data))
                    return underlying.write(data)

            trace._file = CountingFile()
            for i in range(60):
                trace.write(f'{i},reel\n')
            self.assertEqual(len(writes), 0)
            trace.close()
            self.assertEqual(len(writes), 1)
            lines = (Path(folder) / 'trace.csv').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 61)

            writer = fish_diag.DiagnosticWriter(folder)
            writer.submit('catch_000001.jpg', np.zeros((32, 48, 3), dtype=np.uint8))
            archive = writer.close()
            with zipfile.ZipFile(archive) as zf:
                jpg_info = zf.getinfo('catch_000001.jpg')
                csv_info = zf.getinfo('trace.csv')
                self.assertEqual(jpg_info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(csv_info.compress_type, zipfile.ZIP_DEFLATED)

    def test_cooking_log_record_and_active_flag_and_stored_jpegs(self):
        cook_dir = str(ROOT / 'components' / 'cooking' / 'outputs' / 'kitchen-bot')
        added = cook_dir not in sys.path
        if added:
            sys.path.insert(0, cook_dir)
        self.addCleanup(lambda: sys.path.remove(cook_dir) if added and cook_dir in sys.path else None)

        import diagnostic_store as cook_diag

        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {'COOKING_DIAGNOSTICS': 'off'}):
                cook_diag._active = None
                self.assertFalse(cook_diag.active())
            store = cook_diag.configure(folder, True, version='test')
            self.addCleanup(lambda: setattr(cook_diag, '_active', None))
            self.assertTrue(cook_diag.active())
            with cook_diag.open_log(Path(folder) / 'standalone-1' / 'decisions.jsonl') as log:
                log.write_record({
                    'action': {'kind': 'food', 'label': 'egg'},
                    'analysis_ms': 12,
                    'private': r'C:\Users\tester\secret.png',
                })
            store.offer_frame(Path(folder) / 'standalone-1' / 'frame-00001-diagnostic-old.png',
                              np.zeros((64, 96, 3), dtype=np.uint8))
            archive = store.finish()
            with zipfile.ZipFile(archive) as zf:
                self.assertIsNone(zf.testzip())
                trace_text = zf.read('trace.jsonl').decode('utf-8')
                self.assertNotIn('tester', trace_text)
                self.assertIn('"egg"', trace_text)
                jpgs = [info for info in zf.infolist() if info.filename.endswith('.jpg')]
                self.assertTrue(jpgs)

    def test_puka_async_snapshots_defer_ring_encoding_and_reuse_inspection(self):
        puka_dir = str(ROOT / 'components' / 'puka_puka')
        added = puka_dir not in sys.path
        if added:
            sys.path.insert(0, puka_dir)
        self.addCleanup(lambda: sys.path.remove(puka_dir) if added and puka_dir in sys.path else None)
        saved_modules = {k: sys.modules.get(k) for k in ('vision', 'diagnostics')}
        self.addCleanup(
            lambda: [
                sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None)
                for k, v in saved_modules.items()
            ]
        )
        sys.modules.pop('vision', None)
        sys.modules.pop('diagnostics', None)
        puka_diag = _load_module('test_puka_diag_opt', ROOT / 'components' / 'puka_puka' / 'diagnostics.py')
        puka_vision = sys.modules['vision']

        frame = np.zeros((puka_vision.HEIGHT, puka_vision.WIDTH, 3), dtype=np.uint8)
        precomputed = {
            'rows': 3,
            'scene': 'board',
            'ready': True,
            'latency_ms': 4.5,
            'hands': [[], []],
            'full_inventory': True,
            'error': None,
            'summary': {
                'min_prob': 0.85,
                'min_margin': 0.60,
                'worst_square': 'A1',
                'worst_index': 0,
                'tiles': [
                    {
                        'index': 0,
                        'square': 'A1',
                        'prob': 0.85,
                        'margin': 0.60,
                        'piece': 1,
                        'top2_piece': 2,
                        'top2_prob': 0.10,
                    }
                ],
            },
        }

        with tempfile.TemporaryDirectory() as folder:
            rec = puka_diag.RaftDiagnosticsRecorder(base=Path(folder), label='async', async_snapshots=True)
            with patch.object(puka_diag, 'encode_jpeg', wraps=puka_diag.encode_jpeg) as spy_jpeg:
                for i in range(4):
                    rec.observe_frame(frame, timestamp=10.0 + i * 0.3)
                spy_jpeg.assert_not_called()

            with patch.object(puka_vision, 'inspect_frame', side_effect=AssertionError('must reuse inspection')):
                snap = rec.save_snapshot(
                    'reply_lowconf',
                    frame,
                    rows=3,
                    extra=precomputed,
                    move_label='A1->A2',
                    cooldown=0.0,
                )
                self.assertIsNotNone(snap)
                archive = rec.finalize(status='completed')

            self.assertTrue((snap / 'frame.jpg').is_file())
            self.assertTrue((snap / 'overlay.jpg').is_file())
            self.assertTrue((snap / 'prev-1.jpg').is_file())
            self.assertTrue((snap / 'details.json').is_file())
            with zipfile.ZipFile(archive) as zf:
                self.assertIsNone(zf.testzip())
                jpgs = [info for info in zf.infolist() if info.filename.endswith('.jpg')]
                self.assertGreaterEqual(len(jpgs), 3)
                for info in jpgs:
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)


if __name__ == '__main__':
    unittest.main()
