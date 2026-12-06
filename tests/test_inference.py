"""Unit tests for shared TensorRT caching and DirectML session helpers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from holodori import inference


def fake_trt(engine_bytes=b'engine-payload', *, parse_ok=True, has_fp16=True):
    class ProgressMonitor:
        def __init__(self):
            pass

    config = SimpleNamespace(
        workspace=None,
        cleared=[],
        flags=[],
        profiles=[],
        builder_optimization_level=None,
        progress_monitor=None,
    )
    config.set_memory_pool_limit = lambda _pool, size: setattr(config, 'workspace', size)
    config.clear_flag = config.cleared.append
    config.set_flag = config.flags.append
    config.add_optimization_profile = config.profiles.append

    profile = Mock()
    builder = SimpleNamespace(
        platform_has_fast_fp16=has_fp16,
        network_flags=None,
        built=0,
    )

    def create_network(flags):
        builder.network_flags = flags
        return SimpleNamespace()

    def build_serialized_network(_network, cfg):
        builder.built += 1
        if not cfg.progress_monitor.step_complete('phase', 1):
            return None
        return engine_bytes

    builder.create_network = create_network
    builder.create_builder_config = lambda: config
    builder.create_optimization_profile = lambda: profile
    builder.build_serialized_network = build_serialized_network

    class Parser:
        num_errors = 0 if parse_ok else 1

        def __init__(self, _network, _logger):
            pass

        def parse(self, _data):
            return parse_ok

        def get_error(self, _index):
            return 'bad layer'

    trt = SimpleNamespace(
        Logger=SimpleNamespace(WARNING=2, __call__=lambda *_a: object()),
        Builder=lambda _logger: builder,
        OnnxParser=Parser,
        NetworkDefinitionCreationFlag=SimpleNamespace(EXPLICIT_BATCH=0, STRONGLY_TYPED=1),
        MemoryPoolType=SimpleNamespace(WORKSPACE=0),
        BuilderFlag=SimpleNamespace(TF32='tf32', FP16='fp16'),
        IProgressMonitor=ProgressMonitor,
    )
    trt.Logger = Mock(return_value=object())
    trt.Logger.WARNING = 2
    return trt, builder, config, profile


class InferenceHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='holodori-inference-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.onnx = self.root / 'model.onnx'
        self.onnx.write_bytes(b'fake-onnx')
        self.engine = self.root / 'cache' / 'model.engine'
        self.sidecar = self.root / 'cache' / 'model.json'

    def test_trt_cache_builds_once_then_reuses_verified_engine(self):
        trt, builder, config, profile = fake_trt(b'compiled-bytes')
        key = {'model': 'abc', 'precision': 'fp32'}
        built_events = []
        with patch.object(inference, 'load_builder_library') as load_builder:
            first = inference.build_or_load_trt_engine(
                onnx_path=self.onnx,
                cache_file=self.engine,
                sidecar_file=self.sidecar,
                cache_key=key,
                trt=trt,
                workspace_bytes=512 * 1024 * 1024,
                optimization_level=2,
                profile_builder=lambda p: p.set_shape('pixels', (1,), (8,), (32,)),
                on_build=lambda: built_events.append('build'),
            )
            second = inference.build_or_load_trt_engine(
                onnx_path=self.onnx,
                cache_file=self.engine,
                sidecar_file=self.sidecar,
                cache_key=key,
                trt=trt,
                workspace_bytes=512 * 1024 * 1024,
                on_build=lambda: built_events.append('build'),
            )

        self.assertEqual(first, b'compiled-bytes')
        self.assertEqual(second, b'compiled-bytes')
        self.assertEqual(builder.built, 1)
        self.assertEqual(built_events, ['build'])
        load_builder.assert_called_once_with()
        self.assertEqual(config.builder_optimization_level, 2)
        self.assertEqual(config.cleared, ['tf32'])
        profile.set_shape.assert_called_once_with('pixels', (1,), (8,), (32,))
        saved = json.loads(self.sidecar.read_text(encoding='utf-8'))
        self.assertEqual(saved['sha256'], hashlib.sha256(b'compiled-bytes').hexdigest())

    def test_trt_cancellation_raises_interrupted_error_without_writing_cache(self):
        trt, _, _, _ = fake_trt()
        with patch.object(inference, 'load_builder_library'):
            with self.assertRaisesRegex(InterruptedError, 'stopped'):
                inference.build_or_load_trt_engine(
                    onnx_path=self.onnx,
                    cache_file=self.engine,
                    sidecar_file=self.sidecar,
                    cache_key={'k': 1},
                    trt=trt,
                    workspace_bytes=1 << 20,
                    is_cancelled=lambda: True,
                    cancel_message='stopped',
                )
        self.assertFalse(self.engine.exists())
        self.assertFalse(self.sidecar.exists())

    def test_directml_session_isolates_cuda_mask_and_checks_provider(self):
        captured = {}

        def fake_session(path, sess_options, providers):
            captured['cuda_during_init'] = os.environ.get('CUDA_VISIBLE_DEVICES')
            captured['providers'] = providers
            captured['options'] = sess_options
            return SimpleNamespace(
                disable_fallback=lambda: captured.setdefault('fallback_disabled', True),
                get_providers=lambda: ['DmlExecutionProvider', 'CPUExecutionProvider'],
            )

        with patch.dict(os.environ, {'CUDA_VISIBLE_DEVICES': '-1'}), \
                patch('onnxruntime.InferenceSession', side_effect=fake_session):
            session = inference.create_directml_session(
                self.onnx,
                device_id=2,
                disable_cpu_ep_fallback=True,
                free_dim_overrides={'batch': 32},
                disable_metacommands='false',
            )
            self.assertEqual(os.environ['CUDA_VISIBLE_DEVICES'], '-1')

        self.assertIsNone(captured['cuda_during_init'])
        self.assertTrue(captured['fallback_disabled'])
        self.assertEqual(captured['providers'], [('DmlExecutionProvider', {'device_id': 2, 'disable_metacommands': 'false'})])
        self.assertIn('DmlExecutionProvider', session.get_providers())

    def test_directml_session_restores_cuda_mask_on_error_and_rejects_cpu_only(self):
        with patch.dict(os.environ, {'CUDA_VISIBLE_DEVICES': '0'}), \
                patch('onnxruntime.InferenceSession', side_effect=RuntimeError('boom')):
            with self.assertRaisesRegex(RuntimeError, 'boom'):
                inference.create_directml_session(self.onnx, device_id=0)
            self.assertEqual(os.environ['CUDA_VISIBLE_DEVICES'], '0')

        cpu_only = SimpleNamespace(
            disable_fallback=lambda: None,
            get_providers=lambda: ['CPUExecutionProvider'],
        )
        with patch('onnxruntime.InferenceSession', return_value=cpu_only):
            with self.assertRaisesRegex(RuntimeError, 'custom cpu refusal'):
                inference.create_directml_session(
                    self.onnx, device_id=0, missing_provider_message='custom cpu refusal'
                )


if __name__ == '__main__':
    unittest.main()
