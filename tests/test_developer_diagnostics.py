import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

import cv2
import numpy as np

from holodori.diagnostic_io import (
    ArchiveEntry,
    GITHUB_ISSUE_ARCHIVE_LIMIT,
    STAGING_PREFIX,
    build_bounded_diagnostic_zip,
    collect_environment_metadata,
    diagnostics_dir,
    lower_thread_priority,
    prune_old_archives,
    scrub_user_paths,
)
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

            self.assertFalse(rec.directory.exists())
            self.assertEqual([p.resolve() for p in Path(folder).iterdir()], [archive.resolve()])
            with zipfile.ZipFile(archive) as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertIn(f'{snap.name}/frame.jpg', names)
                self.assertIn(f'{snap.name}/overlay.jpg', names)
                self.assertIn(f'{snap.name}/prev-1.jpg', names)
                self.assertIn(f'{snap.name}/details.json', names)
                jpgs = [info for info in zf.infolist() if info.filename.endswith('.jpg')]
                self.assertGreaterEqual(len(jpgs), 3)
                for info in jpgs:
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)

    def test_unified_diagnostics_paths_and_legacy_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LOCALAPPDATA': tmp}):
            base = Path(tmp)
            legacy_dirs = [
                base / 'HololiveFishingAuto' / 'sessions',
                base / 'HololiveJumpRopeAuto' / 'sessions',
                base / 'CollectCookingAuto' / 'sessions',
                base / 'Holodori-Auto' / 'puka_puka' / 'diagnostics',
            ]
            for folder in legacy_dirs:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / 'legacy-marker.txt').write_text('keep', encoding='utf-8')

            for mode in ('fishing', 'jump_rope', 'cooking', 'puka_puka'):
                expected = base / 'Holodori-Auto' / 'diagnostics' / mode
                self.assertEqual(diagnostics_dir(mode), expected)

            with self.assertRaises(ValueError):
                diagnostics_dir('unknown_mode')

            env = collect_environment_metadata()
            self.assertIn('app_version', env)
            self.assertIn('displays', env)
            self.assertIsInstance(env['displays'], list)

            for folder in legacy_dirs:
                self.assertTrue((folder / 'legacy-marker.txt').is_file())

    def test_prune_old_archives_keeps_newest_and_ignores_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx in range(5):
                item = root / f'fishing-20261214-00000{idx}.zip'
                item.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
                os.utime(item, (1_700_000_000 + idx, 1_700_000_000 + idx))
            other_mode = root / 'cooking-20261214-000000.zip'
            other_mode.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            os.utime(other_mode, (1_699_999_000, 1_699_999_000))
            preserved_zips = (
                'cooking-backup.zip',
                'jump_rope-manual.zip',
                'puka_puka-my-notes.zip',
                'user-backup.zip',
            )
            for offset, name in enumerate(preserved_zips):
                item = root / name
                item.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
                os.utime(item, (1_699_998_000 + offset, 1_699_998_000 + offset))
            keep_note = root / 'keep.txt'
            keep_note.write_text('preserve', encoding='utf-8')
            removed = prune_old_archives(root, keep=2, mode='fishing')
            self.assertEqual(removed, 3)
            remaining = sorted(p.name for p in root.iterdir())
            self.assertEqual(remaining, sorted([
                'cooking-20261214-000000.zip',
                'fishing-20261214-000003.zip',
                'fishing-20261214-000004.zip',
                'keep.txt',
                *preserved_zips,
            ]))
            removed_all = prune_old_archives(root, keep=1)
            self.assertEqual(removed_all, 2)
            remaining_all = sorted(p.name for p in root.iterdir())
            self.assertEqual(remaining_all, sorted([
                'fishing-20261214-000004.zip',
                'keep.txt',
                *preserved_zips,
            ]))
            with self.assertRaises(ValueError):
                prune_old_archives(root, keep=1, mode='invalid')

    def test_truncated_jsonl_and_json_always_parse_validly_under_tight_limits(self):
        rng = np.random.default_rng(7)
        jsonl_lines = [
            json.dumps({
                'seq': idx,
                'payload': rng.bytes(180).hex(),
                'kind': 'frame',
            }, separators=(',', ':'))
            for idx in range(120)
        ]
        jsonl_bytes = ('\n'.join(jsonl_lines) + '\n').encode('utf-8')
        json_with_events = json.dumps({
            'component': 'jump_rope',
            'app_version': '1.4.1',
            'stop_reason': 'round_finished',
            'events': [{'i': idx, 'blob': rng.bytes(140).hex()} for idx in range(80)],
        }, indent=2).encode('utf-8')
        json_without_events = json.dumps({
            'component': 'fishing',
            'status': 'completed',
            'huge_blob': rng.bytes(12_000).hex(),
            'extra_notes': rng.bytes(6_000).hex(),
        }, indent=2).encode('utf-8')
        csv_lines = ['seconds,state,detail\n'] + [
            f'{idx},reel,{rng.bytes(96).hex()}\n' for idx in range(240)
        ]
        csv_bytes = ''.join(csv_lines).encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for limit in (8_000, 2_000, 600):
                out_jsonl = root / f'trace-{limit}.zip'
                build_bounded_diagnostic_zip(
                    out_jsonl,
                    [ArchiveEntry('trace.jsonl', jsonl_bytes, tier=0, trimmable_text=True)],
                    limit=limit,
                )
                self.assertLessEqual(out_jsonl.stat().st_size, limit)
                with zipfile.ZipFile(out_jsonl) as zf:
                    self.assertIsNone(zf.testzip())
                    raw_lines = [ln for ln in zf.read('trace.jsonl').decode('utf-8').splitlines() if ln.strip()]
                    self.assertTrue(raw_lines)
                    parsed = [json.loads(ln) for ln in raw_lines]
                    self.assertTrue(any(item.get('truncated') is True for item in parsed))

                for label, payload in (('events', json_with_events), ('no-events', json_without_events)):
                    out_json = root / f'diag-{label}-{limit}.zip'
                    build_bounded_diagnostic_zip(
                        out_json,
                        [ArchiveEntry('diagnostics.json', payload, tier=0, trimmable_text=True)],
                        limit=limit,
                    )
                    self.assertLessEqual(out_json.stat().st_size, limit)
                    with zipfile.ZipFile(out_json) as zf:
                        self.assertIsNone(zf.testzip())
                        parsed = json.loads(zf.read('diagnostics.json').decode('utf-8'))
                        self.assertIsInstance(parsed, dict)

                out_csv = root / f'trace-csv-{limit}.zip'
                build_bounded_diagnostic_zip(
                    out_csv,
                    [ArchiveEntry('trace.csv', csv_bytes, tier=0, trimmable_text=True)],
                    limit=limit,
                )
                self.assertLessEqual(out_csv.stat().st_size, limit)
                with zipfile.ZipFile(out_csv) as zf:
                    self.assertIsNone(zf.testzip())
                    text = zf.read('trace.csv').decode('utf-8')
                    rows = list(csv.reader(io.StringIO(text)))
                    self.assertTrue(rows)
                    self.assertEqual(rows[0], ['seconds', 'state', 'detail'])
                    for row in rows:
                        self.assertEqual(len(row), 3)
                    self.assertTrue(any(row[0] == '[truncated]' for row in rows))

    def test_puka_and_cooking_finish_bounded_when_worker_stalls_with_full_queue(self):
        puka_path = str(ROOT / 'components' / 'puka_puka')
        puka_added = puka_path not in sys.path
        if puka_added:
            sys.path.insert(0, puka_path)
        self.addCleanup(lambda: sys.path.remove(puka_path) if puka_added and puka_path in sys.path else None)
        saved_pk = {k: sys.modules.get(k) for k in ('vision', 'diagnostics')}
        self.addCleanup(lambda: [sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None) for k, v in saved_pk.items()])
        sys.modules.pop('vision', None)
        sys.modules.pop('diagnostics', None)
        pk_diag = _load_module('test_puka_timeout_diag', ROOT / 'components' / 'puka_puka' / 'diagnostics.py')
        pk_vis = sys.modules['vision']
        board_frame = np.zeros((pk_vis.HEIGHT, pk_vis.WIDTH, 3), dtype=np.uint8)

        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        with tempfile.TemporaryDirectory() as folder:
            rec = pk_diag.RaftDiagnosticsRecorder(base=Path(folder), label='stall', async_snapshots=True)
            def blocked_write(snap_dir, *_args, **_kwargs):
                snap_dir.mkdir(parents=True, exist_ok=True)
                (snap_dir / 'frame.jpg').write_bytes(b'partial-in-flight')
                entered.set()
                release.wait(timeout=5.0)
            rec._write_snapshot = blocked_write
            snap_in_flight = rec.save_snapshot('first', board_frame, cooldown=0.0)
            self.assertIsNotNone(snap_in_flight)
            self.assertTrue(entered.wait(timeout=2.0))
            for idx in range(8):
                self.assertIsNotNone(rec.save_snapshot(f'queued_{idx}', board_frame, cooldown=0.0))
            started = time.monotonic()
            archive = rec.finalize(status='stopped', worker_timeout=0.2)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.5)
            self.assertTrue(rec.worker_timed_out)
            self.assertTrue(rec.directory.exists())
            with zipfile.ZipFile(archive) as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertFalse(any(name.startswith(f'{snap_in_flight.name}/') for name in names))
                summary = json.loads(zf.read('summary.json').decode('utf-8'))
                self.assertTrue(summary['worker_timed_out'])
            release.set()
            rec._worker.join(timeout=2.0)
            self.assertFalse(rec.directory.exists())

        cook_path = str(ROOT / 'components' / 'cooking' / 'outputs' / 'kitchen-bot')
        cook_added = cook_path not in sys.path
        if cook_added:
            sys.path.insert(0, cook_path)
        self.addCleanup(lambda: sys.path.remove(cook_path) if cook_added and cook_path in sys.path else None)
        import diagnostic_store as cook_diag

        cook_entered = threading.Event()
        cook_release = threading.Event()
        self.addCleanup(cook_release.set)
        frame = np.zeros((64, 96, 3), dtype=np.uint8)

        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder) / f'{STAGING_PREFIX}20261214-160000'
            def blocked_encode(img, quality):
                cook_entered.set()
                cook_release.wait(timeout=5.0)
                return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, quality])
            with patch.object(cook_diag, 'encode_jpeg', side_effect=blocked_encode):
                store = cook_diag.Store(stage, {'version': '1.1.2'})
                store.offer_frame(stage / 'runs/standalone-1/frame-00001-stall.jpg', frame)
                self.assertTrue(cook_entered.wait(timeout=2.0))
                store.offer_frame(stage / 'runs/standalone-1/frame-00002-stall.jpg', frame)
                store.offer_frame(stage / 'runs/standalone-1/frame-00003-stall.jpg', frame)
                started = time.monotonic()
                archive = store.finish(worker_timeout=0.2)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 1.5)
                with zipfile.ZipFile(archive) as zf:
                    self.assertIsNone(zf.testzip())
                    details = json.loads(zf.read('diagnostic.json').decode('utf-8'))
                    self.assertTrue(details.get('worker_timeout'))
                    self.assertEqual(details['dropped'].get('worker_timeout'), 1)
                cook_release.set()
                store.thread.join(timeout=2.0)

    def test_puka_queue_full_does_not_leak_snapshot_or_keyframe_quota(self):
        puka_path = str(ROOT / 'components' / 'puka_puka')
        puka_added = puka_path not in sys.path
        if puka_added:
            sys.path.insert(0, puka_path)
        self.addCleanup(lambda: sys.path.remove(puka_path) if puka_added and puka_path in sys.path else None)
        saved_pk = {k: sys.modules.get(k) for k in ('vision', 'diagnostics')}
        self.addCleanup(lambda: [sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None) for k, v in saved_pk.items()])
        sys.modules.pop('vision', None)
        sys.modules.pop('diagnostics', None)
        pk_diag = _load_module('test_puka_quota_diag', ROOT / 'components' / 'puka_puka' / 'diagnostics.py')
        pk_vis = sys.modules['vision']
        board_frame = np.zeros((pk_vis.HEIGHT, pk_vis.WIDTH, 3), dtype=np.uint8)

        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        with tempfile.TemporaryDirectory() as folder:
            rec = pk_diag.RaftDiagnosticsRecorder(base=Path(folder), label='quota', async_snapshots=True)
            def gated_write(*_args, **_kwargs):
                entered.set()
                release.wait(timeout=5.0)
            rec._write_snapshot = gated_write
            self.assertIsNotNone(rec.save_snapshot('blocker', board_frame, cooldown=0.0))
            self.assertTrue(entered.wait(timeout=2.0))
            for idx in range(8):
                self.assertIsNotNone(rec.save_snapshot(f'fill_{idx}', board_frame, cooldown=0.0))
            self.assertEqual(rec.snapshot_count, 9)
            self.assertEqual(rec.keyframe_count, 0)
            meta_before = dict(rec._folder_meta)

            self.assertIsNone(rec.save_snapshot('retry_reason', board_frame, cooldown=10.0))
            self.assertIsNone(rec.save_keyframe('match_end', board_frame))
            self.assertEqual(rec.snapshot_count, 9)
            self.assertEqual(rec.keyframe_count, 0)
            self.assertEqual(rec.dropped_snapshots, 1)
            self.assertEqual(rec.dropped_keyframes, 1)
            self.assertNotIn('retry_reason', rec._last_snapshot_by_reason)
            self.assertEqual(rec._folder_meta, meta_before)

            release.set()
            rec._jobs.join()

            snap_after = rec.save_snapshot('retry_reason', board_frame, cooldown=10.0)
            kf_after = rec.save_keyframe('match_end', board_frame)
            self.assertIsNotNone(snap_after)
            self.assertIsNotNone(kf_after)
            self.assertEqual(rec.snapshot_count, 10)
            self.assertEqual(rec.keyframe_count, 1)
            archive = rec.finalize(status='completed')
            with zipfile.ZipFile(archive) as zf:
                summary = json.loads(zf.read('summary.json').decode('utf-8'))
                self.assertEqual(summary['snapshots'], 10)
                self.assertEqual(summary['keyframes'], 1)
                self.assertEqual(summary['dropped_snapshots'], 1)
                self.assertEqual(summary['dropped_keyframes'], 1)

    def test_all_four_modes_single_zip_cleanup_and_budget_cap(self):
        rng = np.random.default_rng(42)
        noisy = rng.integers(0, 256, (360, 640, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'LOCALAPPDATA': tmp, 'USERPROFILE': r'C:\Users\SecretTester'}):
            fish_dir = diagnostics_dir('fishing')
            fish_stage = fish_dir / f'{STAGING_PREFIX}20261214-150000'
            fish_mod = _load_module('test_u_fish_diag', ROOT / 'components' / 'fishing' / 'diagnostics.py')
            fw = fish_mod.DiagnosticWriter(fish_stage)
            for idx in range(8):
                fw.submit(f'{idx:06d}_waiting.jpg', noisy)
                with fw._condition:
                    fw._condition.wait_for(lambda n=idx + 1: fw.written >= n, timeout=3)
            fw.submit('latest.jpg', noisy)
            fish_zip = fw.close(limit=350_000)
            self.assertEqual(fish_zip.parent.resolve(), fish_dir.resolve())
            self.assertFalse(fish_stage.exists())
            self.assertEqual([p.resolve() for p in fish_dir.iterdir()], [fish_zip.resolve()])
            self.assertLessEqual(fish_zip.stat().st_size, 350_000)
            with zipfile.ZipFile(fish_zip) as zf:
                self.assertIsNone(zf.testzip())
                self.assertIn('latest.jpg', zf.namelist())
                meta = json.loads(zf.read('diagnostics.json'))
                self.assertIn('environment', meta)
                self.assertNotIn('SecretTester', zf.read('diagnostics.json').decode('utf-8'))

            jr_path = str(ROOT / 'components' / 'jump_rope')
            jr_added = jr_path not in sys.path
            if jr_added:
                sys.path.insert(0, jr_path)
            self.addCleanup(lambda: sys.path.remove(jr_path) if jr_added and jr_path in sys.path else None)
            saved_jr = {k: sys.modules.get(k) for k in ('session_diagnostics',)}
            self.addCleanup(lambda: [sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None) for k, v in saved_jr.items()])
            jr_sd = _load_module('session_diagnostics', ROOT / 'components' / 'jump_rope' / 'session_diagnostics.py')
            jr_dir = diagnostics_dir('jump_rope')
            jr_stage = jr_dir / f'{STAGING_PREFIX}20261214-150001'
            jr_sess = jr_sd.SessionDiagnostics(jr_stage, {'app_version': '1.3.3'})
            jr_sess.event('focus', path=r'C:\Users\SecretTester\file.exe')
            _, jpg_bytes = cv2.imencode('.jpg', noisy, [cv2.IMWRITE_JPEG_QUALITY, 80])
            raw_jpg = jpg_bytes.tobytes()
            for idx in range(5):
                jr_sess.image(jr_stage / 'screenshots' / f'{idx:06d}-raw.jpg', raw_jpg, priority=1)
            jr_sess.image(jr_stage / 'failure-window' / '000099.jpg', raw_jpg, priority=2)
            jr_sess.close(stop_reason='round_finished')
            jr_zip = jr_sess.package(limit=250_000)
            self.assertEqual(jr_zip.parent.resolve(), jr_dir.resolve())
            self.assertFalse(jr_stage.exists())
            self.assertEqual([p.resolve() for p in jr_dir.iterdir()], [jr_zip.resolve()])
            self.assertLessEqual(jr_zip.stat().st_size, 250_000)
            with zipfile.ZipFile(jr_zip) as zf:
                self.assertIsNone(zf.testzip())
                self.assertIn('failure-window/000099.jpg', zf.namelist())
                doc_text = zf.read('diagnostics.json').decode('utf-8')
                self.assertNotIn('SecretTester', doc_text)
                self.assertIn('environment', json.loads(doc_text))

            cook_path = str(ROOT / 'components' / 'cooking' / 'outputs' / 'kitchen-bot')
            cook_added = cook_path not in sys.path
            if cook_added:
                sys.path.insert(0, cook_path)
            self.addCleanup(lambda: sys.path.remove(cook_path) if cook_added and cook_path in sys.path else None)
            import diagnostic_store as cook_diag
            cook_dir = diagnostics_dir('cooking')
            cook_stage = cook_dir / f'{STAGING_PREFIX}20261214-150002'
            with patch.object(cook_diag, 'MAX_ARCHIVE_BYTES', 300_000):
                store = cook_diag.Store(cook_stage, {'version': '1.1.2'})
                store.log_record(cook_stage / 'runs/standalone-1/decisions.jsonl', {'action': {'kind': 'wait', 'reason': 'stall'}, 'private': r'C:\Users\SecretTester\a.png'})
                store.offer_frame(cook_stage / 'runs/standalone-1/frame-00015-stall.jpg', noisy)
                store.jobs.join()
                for idx in range(6):
                    store.last_regular = 0
                    store.offer_frame(cook_stage / f'runs/standalone-1/frame-{idx+20:05d}.jpg', noisy)
                    store.jobs.join()
                cook_zip = store.finish()
            self.assertEqual(cook_zip.parent.resolve(), cook_dir.resolve())
            self.assertFalse(cook_stage.exists())
            self.assertEqual([p.resolve() for p in cook_dir.iterdir()], [cook_zip.resolve()])
            self.assertLessEqual(cook_zip.stat().st_size, 300_000)
            with zipfile.ZipFile(cook_zip) as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertIn('screenshots/runs/standalone-1/frame-00015-stall.jpg', names)
                self.assertFalse(any(n.endswith('.jpg.jpg') for n in names))
                self.assertNotIn('SecretTester', zf.read('trace.jsonl').decode('utf-8'))
                self.assertIn('environment', json.loads(zf.read('diagnostic.json')))

            puka_path = str(ROOT / 'components' / 'puka_puka')
            puka_added = puka_path not in sys.path
            if puka_added:
                sys.path.insert(0, puka_path)
            self.addCleanup(lambda: sys.path.remove(puka_path) if puka_added and puka_path in sys.path else None)
            saved_pk = {k: sys.modules.get(k) for k in ('vision', 'diagnostics')}
            self.addCleanup(lambda: [sys.modules.__setitem__(k, v) if v is not None else sys.modules.pop(k, None) for k, v in saved_pk.items()])
            sys.modules.pop('vision', None)
            sys.modules.pop('diagnostics', None)
            pk_diag = _load_module('test_u_puka_diag', ROOT / 'components' / 'puka_puka' / 'diagnostics.py')
            pk_vis = sys.modules['vision']
            board_frame = rng.integers(0, 256, (pk_vis.HEIGHT, pk_vis.WIDTH, 3), dtype=np.uint8)
            fake_insp = {'rows': 3, 'scene': 'board', 'ready': True, 'latency_ms': 3.0, 'hands': [[], []], 'full_inventory': True, 'error': None, 'summary': None}
            puka_dir = diagnostics_dir('puka_puka')
            rec = pk_diag.RaftDiagnosticsRecorder(base=puka_dir, label='stress', async_snapshots=False)
            with patch.object(pk_vis, 'inspect_frame', return_value=fake_insp):
                rec.save_keyframe('match_start', board_frame, rows=3)
                rec.save_keyframe('match_end', board_frame, rows=3)
                rec.save_snapshot('reply_lowconf', board_frame, rows=3, extra={'p': r'C:\Users\SecretTester\x.png'}, cooldown=0.0)
            puka_zip = rec.finalize(status='completed', limit=500_000)
            self.assertEqual(puka_zip.parent.resolve(), puka_dir.resolve())
            self.assertFalse(rec.directory.exists())
            self.assertEqual([p.resolve() for p in puka_dir.iterdir()], [puka_zip.resolve()])
            self.assertLessEqual(puka_zip.stat().st_size, 500_000)
            self.assertLessEqual(puka_zip.stat().st_size, GITHUB_ISSUE_ARCHIVE_LIMIT)
            with zipfile.ZipFile(puka_zip) as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertIn('summary.json', names)
                self.assertTrue(any(n.startswith('snap-001-reply_lowconf/') for n in names))
                summary_text = zf.read('summary.json').decode('utf-8')
                self.assertNotIn('SecretTester', summary_text)
                summary_doc = json.loads(summary_text)
                self.assertIn('environment', summary_doc)
                self.assertEqual(summary_doc['keyframes'], 2)


if __name__ == '__main__':
    unittest.main()
