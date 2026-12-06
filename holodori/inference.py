"""Shared TensorRT engine caching and DirectML session creation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from holodori.accelerator import load_builder_library
from holodori.storage import write_bytes, write_json


def build_or_load_trt_engine(
    *,
    onnx_path,
    cache_file,
    sidecar_file,
    cache_key,
    trt,
    workspace_bytes,
    logger=None,
    strongly_typed=False,
    precision='fp32',
    optimization_level=None,
    profile_builder=None,
    is_cancelled=lambda: False,
    cancel_message='Model preparation stopped',
    parse_error_prefix='TensorRT ONNX conversion: ',
    build_error_message='TensorRT engine build failed',
    rebuild=False,
    on_build=None,
):
    """Load a verified cached TensorRT engine or build and atomically persist one."""
    onnx_path = Path(onnx_path)
    cache_file = Path(cache_file)
    sidecar_file = Path(sidecar_file)
    if not rebuild:
        try:
            info = json.loads(sidecar_file.read_text(encoding='utf-8'))
            data = cache_file.read_bytes()
            if info.get('key') == cache_key and hashlib.sha256(data).hexdigest() == info.get('sha256'):
                return data
        except (OSError, ValueError, KeyError, AttributeError):
            pass

    if is_cancelled():
        raise InterruptedError(cancel_message)
    if on_build is not None:
        on_build()
    load_builder_library()

    if logger is None:
        logger = trt.Logger(trt.Logger.WARNING)
    builder = trt.Builder(logger)
    flags = 1 << int(trt.NetworkDefinitionCreationFlag.EXPLICIT_BATCH)
    if strongly_typed:
        flags |= 1 << int(trt.NetworkDefinitionCreationFlag.STRONGLY_TYPED)
    network = builder.create_network(flags)
    parser = trt.OnnxParser(network, logger)
    if not parser.parse(onnx_path.read_bytes()):
        details = '; '.join(str(parser.get_error(i)) for i in range(parser.num_errors))
        raise RuntimeError(parse_error_prefix + details)

    config = builder.create_builder_config()
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, workspace_bytes)
    if optimization_level is not None:
        config.builder_optimization_level = optimization_level
    if precision != 'tf32':
        config.clear_flag(trt.BuilderFlag.TF32)
    if not strongly_typed and precision == 'fp16':
        if not builder.platform_has_fast_fp16:
            raise RuntimeError('GPU has no fast FP16 support')
        config.set_flag(trt.BuilderFlag.FP16)
    if profile_builder is not None:
        profile = builder.create_optimization_profile()
        profile_builder(profile)
        config.add_optimization_profile(profile)

    class Progress(trt.IProgressMonitor):
        def __init__(self):
            trt.IProgressMonitor.__init__(self)

        def phase_start(self, *_):
            pass

        def phase_finish(self, *_):
            pass

        def step_complete(self, *_):
            return not is_cancelled()

    monitor = Progress()
    config.progress_monitor = monitor
    serialized = builder.build_serialized_network(network, config)
    if is_cancelled():
        raise InterruptedError(cancel_message)
    if serialized is None:
        raise RuntimeError(build_error_message)

    data = bytes(serialized)
    info = {'key': cache_key, 'sha256': hashlib.sha256(data).hexdigest()}
    write_bytes(cache_file, data)
    write_json(sidecar_file, info, indent=2)
    return data


def create_directml_session(
    model_path,
    *,
    device_id,
    disable_cpu_ep_fallback=False,
    free_dim_overrides=None,
    intra_threads=1,
    inter_threads=1,
    graph_opt_level=None,
    profile_prefix=None,
    allow_cpu_fallback_in_providers=False,
    disable_metacommands=None,
    missing_provider_message='DirectML initialization failed; refusing CPU inference',
):
    """Create an ONNX Runtime DirectML session with CUDA mask isolation."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.enable_mem_pattern = False
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = intra_threads
    options.inter_op_num_threads = inter_threads
    if graph_opt_level is not None:
        options.graph_optimization_level = graph_opt_level
    if disable_cpu_ep_fallback:
        options.add_session_config_entry('session.disable_cpu_ep_fallback', '1')
    if free_dim_overrides:
        for name, value in free_dim_overrides.items():
            options.add_free_dimension_override_by_name(name, value)
    if profile_prefix:
        options.enable_profiling = True
        options.profile_file_prefix = str(profile_prefix)

    dml_options = {'device_id': device_id}
    if disable_metacommands is not None:
        dml_options['disable_metacommands'] = disable_metacommands
    providers = [('DmlExecutionProvider', dml_options)]
    if allow_cpu_fallback_in_providers:
        providers.append('CPUExecutionProvider')

    # DirectML selects DXGI adapters, not CUDA ordinals. On tested NVIDIA
    # drivers, CUDA_VISIBLE_DEVICES=-1 crashes native DML session creation.
    cuda_mask = os.environ.pop('CUDA_VISIBLE_DEVICES', None)
    try:
        session = ort.InferenceSession(str(model_path), sess_options=options, providers=providers)
    finally:
        if cuda_mask is not None:
            os.environ['CUDA_VISIBLE_DEVICES'] = cuda_mask

    session.disable_fallback()
    if 'DmlExecutionProvider' not in session.get_providers():
        raise RuntimeError(missing_provider_message)
    return session
