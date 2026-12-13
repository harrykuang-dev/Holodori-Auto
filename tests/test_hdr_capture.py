import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from holodori.modules import ROOT


def _srgb_to_linear(u8):
    channel = u8.astype(np.float32) / 255.0
    return np.where(channel <= 0.04045, channel / 12.92, ((channel + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb_u8(linear):
    clamped = np.clip(linear, 0.0, 1.0)
    encoded = np.where(
        clamped <= 0.0031308,
        clamped * 12.92,
        1.055 * (np.clip(clamped, 1e-10, 1.0) ** (1.0 / 2.4)) - 0.055,
    )
    return np.rint(np.clip(encoded, 0.0, 1.0) * 255.0).astype(np.uint8)


def _make_fp16_gpu_texture(converter, rgba_fp16, bind_flags):
    from dxcam._libs.d3d11 import D3D11_TEXTURE2D_DESC, D3D11_USAGE_DEFAULT, ID3D11Texture2D
    from holodori.hdr_capture import D3D11_SUBRESOURCE_DATA, DXGI_FORMAT_R16G16B16A16_FLOAT

    height, width = rgba_fp16.shape[:2]
    desc = D3D11_TEXTURE2D_DESC()
    desc.Width = width
    desc.Height = height
    desc.MipLevels = 1
    desc.ArraySize = 1
    desc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT
    desc.SampleDesc.Count = 1
    desc.Usage = D3D11_USAGE_DEFAULT
    desc.BindFlags = bind_flags
    init = D3D11_SUBRESOURCE_DATA(
        pSysMem=rgba_fp16.ctypes.data,
        SysMemPitch=rgba_fp16.strides[0],
        SysMemSlicePitch=0,
    )
    texture = ctypes.POINTER(ID3D11Texture2D)()
    converter._device.CreateTexture2D(ctypes.byref(desc), ctypes.byref(init), ctypes.byref(texture))
    return texture, desc


def _make_bgra_staging_texture(converter, width, height):
    from dxcam._libs.d3d11 import (
        D3D11_CPU_ACCESS_READ,
        D3D11_TEXTURE2D_DESC,
        D3D11_USAGE_STAGING,
        DXGI_FORMAT_B8G8R8A8_UNORM,
        ID3D11Texture2D,
    )

    desc = D3D11_TEXTURE2D_DESC()
    desc.Width = width
    desc.Height = height
    desc.MipLevels = 1
    desc.ArraySize = 1
    desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM
    desc.SampleDesc.Count = 1
    desc.Usage = D3D11_USAGE_STAGING
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ
    texture = ctypes.POINTER(ID3D11Texture2D)()
    converter._device.CreateTexture2D(ctypes.byref(desc), None, ctypes.byref(texture))
    return texture


def _readback_bgr(staging_texture, width, height):
    from dxcam._libs.dxgi import DXGI_MAPPED_RECT, IDXGISurface

    surface = staging_texture.QueryInterface(IDXGISurface)
    rect = DXGI_MAPPED_RECT()
    surface.Map(ctypes.byref(rect), 1)
    try:
        raw = np.ctypeslib.as_array(
            ctypes.cast(rect.pBits, ctypes.POINTER(ctypes.c_ubyte)),
            shape=(height, rect.Pitch),
        )
        bgra = raw[:, : width * 4].reshape((height, width, 4))
        return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
    finally:
        surface.Unmap()


class HDRCaptureTests(unittest.TestCase):
    def test_duplicator_requests_fp16_with_bgra8_fallback(self):
        import comtypes
        from dxcam._libs.dxgi import IDXGIOutputDuplication
        from holodori.hdr_capture import (
            DXGI_FORMAT_B8G8R8A8_UNORM,
            DXGI_FORMAT_R16G16B16A16_FLOAT,
            HDRDXGIDuplicator,
        )

        duplicator = object.__new__(HDRDXGIDuplicator)
        duplicator.duplicator = ctypes.POINTER(IDXGIOutputDuplication)()
        captured_formats = []

        class FakeOutput5:
            def DuplicateOutput1(self, _device, _flags, count, formats, _out):
                captured_formats.extend(formats[index] for index in range(count))
                return 0

        class FakeOutputPtr:
            def QueryInterface(self, _iface):
                return FakeOutput5()

        fake_device = Mock(device=ctypes.c_void_p(1))
        ok = duplicator._try_duplicate_output1(FakeOutputPtr(), fake_device)
        self.assertTrue(ok)
        self.assertEqual(
            captured_formats,
            [DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_B8G8R8A8_UNORM],
        )

        class FailingOutput5:
            def DuplicateOutput1(self, *_args):
                raise comtypes.COMError(-2005270524, 'unsupported', (None, None, None, 0, None))

        class FailingOutputPtr:
            def QueryInterface(self, _iface):
                return FailingOutput5()

        self.assertFalse(duplicator._try_duplicate_output1(FailingOutputPtr(), fake_device))

    def test_gpu_hdr_converter_restores_sdr_colors_across_white_levels_and_crop_offsets(self):
        from dxcam.core.device import Device
        from dxcam.util.io import enum_dxgi_adapters
        from holodori.hdr_capture import D3D11_BIND_SHADER_RESOURCE, D3D11HDRConverter

        device = Device(enum_dxgi_adapters()[0])
        converter = D3D11HDRConverter(device)
        self.addCleanup(converter.release)

        width, height = 256, 16
        offset_x, offset_y = 37, 29
        expected_bgr = np.zeros((height, width, 3), dtype=np.uint8)
        ramp = np.arange(256, dtype=np.uint8)
        expected_bgr[0:4, :, 2] = ramp
        expected_bgr[4:8, :, 1] = ramp
        expected_bgr[8:12, :, 0] = ramp
        expected_bgr[12:16, :, :] = ramp[None, :, None]
        expected_rgb = expected_bgr[:, :, ::-1]
        staging = _make_bgra_staging_texture(converter, width, height)

        for scale in (1.0, 2.5, 3.0, 4.5, 6.0):
            desktop = np.zeros((96, 320, 4), dtype=np.float16)
            desktop[offset_y : offset_y + height, offset_x : offset_x + width, :3] = (
                _srgb_to_linear(expected_rgb) * scale
            ).astype(np.float16)
            desktop[:, :, 3] = np.float16(1.0)
            src_tex, src_desc = _make_fp16_gpu_texture(converter, desktop, D3D11_BIND_SHADER_RESOURCE)
            converter.convert(src_tex, src_desc, offset_x, offset_y, width, height, scale, staging)
            actual_bgr = _readback_bgr(staging, width, height)
            diff = np.abs(actual_bgr.astype(np.int32) - expected_bgr.astype(np.int32))
            self.assertLessEqual(int(diff.max()), 1, f'scale={scale}')

        extreme = np.zeros((4, 4, 4), dtype=np.float16)
        extreme[0, :, :3] = np.float16(-0.5)
        extreme[1, :, :3] = np.float16(12.0)
        extreme[:, :, 3] = np.float16(1.0)
        src_ext, ext_desc = _make_fp16_gpu_texture(converter, extreme, D3D11_BIND_SHADER_RESOURCE)
        stage_ext = _make_bgra_staging_texture(converter, 4, 4)
        converter.convert(src_ext, ext_desc, 0, 0, 4, 4, 3.0, stage_ext)
        ext_bgr = _readback_bgr(stage_ext, 4, 4)
        self.assertTrue(np.all(ext_bgr[0] == 0))
        self.assertTrue(np.all(ext_bgr[1] == 255))

    def test_gpu_hdr_converter_handles_source_without_shader_resource_bind_flag(self):
        from dxcam.core.device import Device
        from dxcam.util.io import enum_dxgi_adapters
        from holodori.hdr_capture import D3D11HDRConverter

        device = Device(enum_dxgi_adapters()[0])
        converter = D3D11HDRConverter(device)
        self.addCleanup(converter.release)

        expected_bgr = np.zeros((32, 64, 3), dtype=np.uint8)
        expected_bgr[:, :, 0] = 52
        expected_bgr[:, :, 1] = 148
        expected_bgr[:, :, 2] = 224
        desktop = np.zeros((80, 128, 4), dtype=np.float16)
        desktop[17:49, 23:87, :3] = (_srgb_to_linear(expected_bgr[:, :, ::-1]) * 3.5).astype(np.float16)
        desktop[:, :, 3] = np.float16(1.0)

        src_tex, src_desc = _make_fp16_gpu_texture(converter, desktop, bind_flags=0)
        staging = _make_bgra_staging_texture(converter, 64, 32)
        converter.convert(src_tex, src_desc, 23, 17, 64, 32, 3.5, staging)
        actual_bgr = _readback_bgr(staging, 64, 32)
        self.assertLessEqual(int(np.abs(actual_bgr.astype(np.int32) - expected_bgr.astype(np.int32)).max()), 1)

    def test_fishing_start_screen_recovers_from_hdr_instead_of_clicking_close_x(self):
        from dxcam.core.device import Device
        from dxcam.util.io import enum_dxgi_adapters
        from holodori.hdr_capture import D3D11_BIND_SHADER_RESOURCE, D3D11HDRConverter

        fishing_dir = str(ROOT / 'components' / 'fishing')
        fishing_tests = str(ROOT / 'components' / 'fishing' / 'tests')
        added = [path for path in (fishing_dir, fishing_tests) if path not in sys.path]
        for path in added:
            sys.path.insert(0, path)
        self.addCleanup(lambda: [sys.path.remove(path) for path in added if path in sys.path])

        from bot_vision import analyze
        from test_bot_vision import action_button, close_x

        height, width = 600, 1000
        yy, xx = np.indices((height, width))
        sdr_frame = np.zeros((height, width, 3), dtype=np.uint8)
        sdr_frame[:, :, 0] = np.clip(145 + (xx * 55 // width) + (yy * 30 // height), 110, 225)
        sdr_frame[:, :, 1] = np.clip(140 + (yy * 45 // height), 110, 210)
        sdr_frame[:, :, 2] = np.clip(130 + (xx * 40 // width), 100, 195)
        close_x(sdr_frame, (950, 50), hue=99)
        action_button(sdr_frame, (720, 515), (945, 575), hue=99)

        sdr_detection = analyze(sdr_frame)
        self.assertEqual(sdr_detection.scene, 'action')

        hdr_scale = 3.0
        scaled_linear = _srgb_to_linear(sdr_frame[:, :, ::-1]) * hdr_scale
        clipped_bgr = _linear_to_srgb_u8(scaled_linear)[:, :, ::-1]
        bug_detection = analyze(clipped_bgr)
        self.assertEqual(bug_detection.scene, 'encyclopedia')
        self.assertGreater(bug_detection.action_button[0], 910)

        device = Device(enum_dxgi_adapters()[0])
        converter = D3D11HDRConverter(device)
        self.addCleanup(converter.release)
        desktop = np.zeros((720, 1280, 4), dtype=np.float16)
        desktop[60 : 60 + height, 140 : 140 + width, :3] = scaled_linear.astype(np.float16)
        desktop[:, :, 3] = np.float16(1.0)
        src_tex, src_desc = _make_fp16_gpu_texture(converter, desktop, D3D11_BIND_SHADER_RESOURCE)
        staging = _make_bgra_staging_texture(converter, width, height)
        converter.convert(src_tex, src_desc, 140, 60, width, height, hdr_scale, staging)
        fixed_bgr = _readback_bgr(staging, width, height)

        fixed_detection = analyze(fixed_bgr)
        self.assertEqual(fixed_detection.scene, 'action')
        self.assertAlmostEqual(fixed_detection.action_button[0], sdr_detection.action_button[0], delta=2.0)
        self.assertAlmostEqual(fixed_detection.action_button[1], sdr_detection.action_button[1], delta=2.0)

    def test_monitor_sdr_white_scale_queries_active_display_and_falls_back(self):
        from dxcam.core.output import Output
        from dxcam.util.io import enum_dxgi_adapters, enum_dxgi_outputs
        from holodori.hdr_capture import monitor_sdr_white_scale

        raw_output = enum_dxgi_outputs(enum_dxgi_adapters()[0])[0]
        device_name = Output(raw_output).devicename
        scale = monitor_sdr_white_scale(device_name)
        self.assertGreaterEqual(scale, 0.5)
        self.assertLessEqual(scale, 10.0)
        self.assertEqual(monitor_sdr_white_scale(r'\\.\NONEXISTENT_DISPLAY_99'), 1.0)

    def test_hdr_camera_routes_sdr_passthrough_hdr_shader_and_ttl_refresh(self):
        from dxcam._libs.d3d11 import D3D11_TEXTURE2D_DESC
        from holodori.hdr_capture import (
            DXGI_FORMAT_B8G8R8A8_UNORM,
            DXGI_FORMAT_R16G16B16A16_FLOAT,
            HDRDXCamera,
            SDR_WHITE_SCALE_TTL_SECONDS,
        )

        camera = object.__new__(HDRDXCamera)
        camera._hdr_converter = None
        camera._sdr_scale = 1.0
        camera._sdr_scale_at = 0.0
        camera._output = Mock(devicename=r'\\.\DISPLAY1')
        camera._device = Mock()
        camera._stagesurf = Mock(width=100, height=80, texture='stage_tex')
        camera._region_to_memory_region = Mock(return_value=(10, 20, 110, 100))
        camera._release_frame_if_early_release = Mock()

        def make_texture(fmt):
            tex = Mock()

            def get_desc(ptr):
                ptr._obj.Format = fmt

            tex.GetDesc.side_effect = get_desc
            return tex

        camera._duplicator = Mock(texture=make_texture(DXGI_FORMAT_B8G8R8A8_UNORM))
        with patch('dxcam.dxcam.DXCamera._copy_region_to_stage', return_value=(100, 80)) as base_copy:
            size = camera._copy_region_to_stage((10, 20, 110, 100))
        self.assertEqual(size, (100, 80))
        base_copy.assert_called_once_with((10, 20, 110, 100))
        self.assertIsNone(camera._hdr_converter)

        camera._duplicator = Mock(texture=make_texture(DXGI_FORMAT_R16G16B16A16_FLOAT))
        fake_converter = Mock()
        clock = [100.0]
        with (
            patch('holodori.hdr_capture.D3D11HDRConverter', return_value=fake_converter) as make_conv,
            patch('holodori.hdr_capture.monitor_sdr_white_scale', side_effect=[2.5, 4.0]) as query_scale,
            patch('holodori.hdr_capture.time.monotonic', side_effect=lambda: clock[0]),
        ):
            self.assertEqual(camera._copy_region_to_stage((10, 20, 110, 100)), (100, 80))
            self.assertEqual(fake_converter.convert.call_args.args[6], 2.5)
            clock[0] += SDR_WHITE_SCALE_TTL_SECONDS * 0.5
            self.assertEqual(camera._copy_region_to_stage((10, 20, 110, 100)), (100, 80))
            self.assertEqual(query_scale.call_count, 1)
            clock[0] += SDR_WHITE_SCALE_TTL_SECONDS
            self.assertEqual(camera._copy_region_to_stage((10, 20, 110, 100)), (100, 80))
            self.assertEqual(query_scale.call_count, 2)
            self.assertEqual(fake_converter.convert.call_args.args[6], 4.0)
            make_conv.assert_called_once_with(camera._device)
        self.assertEqual(camera._release_frame_if_early_release.call_count, 3)

        camera._duplicator = Mock(texture=make_texture(24))
        with self.assertRaises(RuntimeError):
            camera._copy_region_to_stage((10, 20, 110, 100))

    def test_open_camera_uses_hdr_camera_and_captures_live_desktop_region(self):
        import time
        from holodori.capture import open_camera
        from holodori.hdr_capture import HDRDXCamera

        camera = open_camera((0, 0, 128, 128), target_fps=10, primary_only=False)
        self.addCleanup(camera.release)
        self.assertIsInstance(camera, HDRDXCamera)
        self.assertTrue(camera.is_capturing)
        deadline = time.monotonic() + 2.0
        frame = None
        while time.monotonic() < deadline:
            if camera.latest_frame_time and camera.latest_frame_time > 0:
                frame = camera._peek_latest_buffered_frame(copy=True)
                if frame is not None:
                    break
            time.sleep(0.02)
        if frame is not None:
            self.assertEqual(frame.shape, (128, 128, 3))
            self.assertEqual(frame.dtype, np.uint8)


if __name__ == '__main__':
    unittest.main()
