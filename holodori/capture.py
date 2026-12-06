"""Continuous DXGI capture of a visible, foreground game client on one display."""

import ctypes
from dataclasses import dataclass
from threading import RLock
import time

import numpy as np
import win32api
import win32gui

from holodori.windows import client_geometry


class CaptureUnavailable(OSError):
    pass


class CaptureFocusLost(CaptureUnavailable):
    pass


@dataclass(frozen=True)
class CapturedFrame:
    image: np.ndarray
    timestamp: float
    rect: tuple[int, int, int, int]


def client_rect(hwnd):
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        available = (win32gui.IsWindow(hwnd) and not win32gui.IsIconic(hwnd)
                     and win32gui.IsWindowVisible(hwnd) and win32gui.GetForegroundWindow() == hwnd)
    except win32gui.error as error:
        raise CaptureFocusLost("無法確認遊戲視窗是否在前景") from error
    if not available:
        raise CaptureFocusLost("遊戲視窗已失去焦點、隱藏或關閉")
    try:
        x, y, width, height = client_geometry(hwnd)
    except (OSError, win32gui.error) as error:
        raise CaptureUnavailable("無法讀取遊戲客戶區") from error
    if width <= 0 or height <= 0:
        raise CaptureUnavailable("遊戲視窗沒有可擷取的客戶區")
    return x, y, width, height


def open_camera(rect, target_fps, primary_only):
    x, y, width, height = rect
    monitor = win32api.MonitorFromRect((x, y, x + width, y + height), 0)
    if not monitor:
        raise CaptureUnavailable("遊戲客戶區不在顯示器內")
    info = win32api.GetMonitorInfo(monitor)
    left, top, right, bottom = info["Monitor"]
    if x < left or y < top or x + width > right or y + height > bottom:
        raise CaptureUnavailable("遊戲客戶區須完整位於同一台顯示器")
    if primary_only and not info["Flags"] & 1:
        raise CaptureUnavailable("此模式需要遊戲完整位於主螢幕")

    from dxcam import DXCamera
    from dxcam.core.device import Device
    from dxcam.core.output import Output
    from dxcam.util.io import enum_dxgi_adapters, enum_dxgi_outputs

    # DXcam 0.3.0's public output_info lists resolutions without screen origins.
    # Match the DXGI output's HMONITOR so equal-sized displays cannot be confused.
    for adapter in enum_dxgi_adapters():
        for raw_output in enum_dxgi_outputs(adapter):
            output = Output(raw_output)
            if output.hmonitor != int(monitor) or not output.attached_to_desktop:
                continue
            device = Device(adapter)
            region = (x - left, y - top, x + width - left, y + height - top)
            camera = DXCamera(output=output, device=device, region=region,
                              output_color="BGR", max_buffer_len=2, backend="dxgi")
            try:
                camera.start(region=region, target_fps=target_fps, video_mode=False)
            except Exception:
                camera.release()
                raise
            return camera
    raise CaptureUnavailable("找不到遊戲所在螢幕的 DXGI 輸出")


class ClientCapture:
    """One region and a two-slot DXcam buffer owned by the active feature."""

    def __init__(self, hwnd, *, target_fps, primary_only=False):
        self.hwnd = hwnd
        self.target_fps = target_fps
        self.primary_only = primary_only
        self._lock = RLock()
        self._rect = None
        self._camera = None
        self._closed = False
        self._not_before = None

    def invalidate(self):
        """Drop the cached image and release the output so a later read can reopen."""
        with self._lock:
            camera, self._camera = self._camera, None
            self._rect = None
            self._not_before = time.monotonic()
            if camera is not None:
                try:
                    camera.release()
                except Exception as error:
                    raise CaptureUnavailable("無法釋放 DXGI 擷取") from error

    def close(self):
        with self._lock:
            self._closed = True
            self.invalidate()

    def _visible_rect(self):
        try:
            return client_rect(self.hwnd)
        except CaptureUnavailable:
            if self._camera is not None:
                self.invalidate()
            raise

    def read(self, *, after=None, timeout=.12, stop_requested=lambda: False):
        """Return an owned BGR image with its original DXGI timestamp, or None.

        With no watermark a static page may reuse its latest valid screenshot.
        A supplied watermark requires a newer desktop update. DXcam emits
        timestamps in the Windows performance counter clock used by monotonic().
        """
        with self._lock:
            if self._closed:
                raise CaptureUnavailable("DXGI 擷取已關閉")
            if stop_requested():
                raise InterruptedError("已停止擷取")
            rect = self._visible_rect()
            if self._camera is None or self._rect != rect or not self._camera.is_capturing:
                if self._camera is not None:
                    self.invalidate()
                try:
                    self._camera = open_camera(rect, self.target_fps, self.primary_only)
                except CaptureUnavailable:
                    raise
                except Exception as error:
                    raise CaptureUnavailable(f"無法啟動 DXGI 擷取：{error}") from error
                self._rect = rect
            deadline = time.monotonic() + timeout
            camera = self._camera
            while True:
                if stop_requested():
                    raise InterruptedError("已停止擷取")
                if self._visible_rect() != rect:
                    self.invalidate()
                    raise CaptureUnavailable("擷取期間遊戲視窗移動或縮放")
                if not camera.is_capturing:
                    self.invalidate()
                    raise CaptureUnavailable("DXGI 擷取已中斷")
                timestamp = camera.latest_frame_time
                if (timestamp is not None and timestamp > 0
                        and (after is None or timestamp > after)
                        and (self._not_before is None or timestamp > self._not_before)):
                    # DXcam 0.3.0's buffered peek cannot enter one-shot mode
                    # if the producer exits between the checks.
                    image = camera._peek_latest_buffered_frame(copy=True)
                    if (image is not None and camera.is_capturing
                            and timestamp == camera.latest_frame_time):
                        if self._visible_rect() != rect:
                            self.invalidate()
                            raise CaptureUnavailable("擷取期間遊戲視窗移動或縮放")
                        if image.shape != (rect[3], rect[2], 3) or image.dtype != np.uint8:
                            self.invalidate()
                            raise CaptureUnavailable("DXGI 畫面尺寸或格式不吻合")
                        self._not_before = None
                        return CapturedFrame(image, timestamp, rect)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                time.sleep(min(.001, remaining))
