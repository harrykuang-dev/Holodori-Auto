"""Screen capture and motion-based rope detection for Hololive Dreams."""

from __future__ import annotations

from pathlib import Path
import sys
import time

import cv2
import numpy as np

from holodori.capture import CaptureFocusLost, ClientCapture


class FocusLostError(RuntimeError):
    """The current frame is invalid; recover focus before a fresh capture."""


class NoFreshFrameError(RuntimeError):
    """No new desktop frame; never authorizes reusing captured pixels."""


class RecoveredFrameGap(NoFreshFrameError):
    """Fresh capture resumed after a gap; discard it and reset tracking."""


class GameCapture:
    """Keep rope timing and capture-gap decisions local to this mode."""

    def __init__(self, hwnd, *, target_fps=60, require_fresh=True,
                 stop_requested=lambda: False, clock=time.perf_counter):
        self.source = ClientCapture(hwnd, target_fps=target_fps, primary_only=True)
        self.require_fresh = require_fresh
        self.stop_requested = stop_requested
        self.clock = clock
        self.last_timestamp = None
        self.capture_events = []
        self.rect = None

    @property
    def presentation_ns(self):
        if self.last_timestamp is None:
            return None
        return round(self.last_timestamp * 1e9)

    def grab(self):
        began = self.clock()
        try:
            packet = self.source.read(
                after=self.last_timestamp if self.require_fresh else None,
                timeout=.5,
                stop_requested=self.stop_requested,
            )
        except CaptureFocusLost as error:
            raise FocusLostError(str(error)) from error
        now = self.clock()
        waited = now - began
        if packet is None:
            self.capture_events.append({
                'time': now, 'wait_ms': round(waited * 1000, 3),
                'action': 'stop_after_bounded_wait',
            })
            raise NoFreshFrameError('DXGI 等待500ms仍未取得新畫面；安全停止，不使用舊幀')

        self.last_timestamp = packet.timestamp
        self.rect = packet.rect
        if self.require_fresh and max(waited, now - packet.timestamp) >= .1:
            self.capture_events.append({
                'time': now, 'wait_ms': round(waited * 1000, 3),
                'action': 'discard_fresh_frame_and_reset_tracker',
            })
            raise RecoveredFrameGap('DXGI 新畫面已恢復；丟棄跨空檔幀並重建識別狀態')
        return packet.image

    def close(self):
        self.source.close()


class RoundGate:
    """Require the live HUD on every frame; latch off after a round ends.

    Conservative pixel checks are evaluated in normalized client coordinates.
    Unknown frames never authorize input. This gate is intentionally independent
    of the rope detector so moving menu artwork cannot authorize a click.
    """

    def __init__(self) -> None:
        self.active = False
        self.finished = False
        self._confirmations = 0

    @staticmethod
    def jump_position(frame: np.ndarray):
        """Locate the yellow arrow inside the observed Jump button region."""
        if frame.size == 0:
            return None
        roi = cv2.resize(frame, (960, 540))[375:490, 750:895]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (20, 100, 180), (42, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        contour = max(contours, key=cv2.contourArea)
        if cv2.contourArea(contour) < 150:
            return None
        m = cv2.moments(contour)
        if not m['m00']:
            return None
        return ((750+m['m10']/m['m00'])/960, (375+m['m01']/m['m00'])/540)

    @staticmethod
    def player_ready(frame: np.ndarray) -> bool:
        """Check the central player's marker, independent of costume."""
        if frame.size == 0:
            return False
        roi = cv2.resize(frame, (960, 540))[95:250, 500:600]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        region = cv2.inRange(hsv, (18, 110, 170), (42, 255, 255))
        contours, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            x, y, width, height = cv2.boundingRect(contour)
            if 22 <= area <= 110 and 6 <= width <= 22 and 5 <= height <= 17:
                center_x = (500 + x + width/2) / 960
                center_y = (95 + y + height/2) / 540
                if .53 <= center_x <= .60 and .20 <= center_y <= .45:
                    return True
        return False

    @staticmethod
    def gameplay_visible(frame: np.ndarray) -> bool:
        if frame.size == 0:
            return False
        normalized = cv2.resize(frame, (960, 540))
        hearts = cv2.inRange(cv2.cvtColor(normalized[190:235, 55:155], cv2.COLOR_BGR2HSV), (35, 100, 130), (85, 255, 255))
        button = cv2.cvtColor(normalized[375:490, 750:895], cv2.COLOR_BGR2HSV)
        jump = cv2.inRange(button, (20, 100, 180), (42, 255, 255))
        blue_button = cv2.inRange(button, (85, 80, 80), (125, 255, 255))
        score = cv2.inRange(cv2.cvtColor(normalized[45:125, 35:155], cv2.COLOR_BGR2HSV), (0, 0, 210), (180, 65, 255))
        return (np.count_nonzero(hearts) >= 70
                and np.count_nonzero(jump) >= 250
                and np.count_nonzero(blue_button) >= 200
                and np.count_nonzero(score) >= 100)

    def observe(self, frame: np.ndarray) -> bool:
        if self.finished:
            return False
        visible = self.gameplay_visible(frame)
        if not visible:
            self._confirmations = 0
            if self.active:
                self.finished = True
            return False
        self._confirmations += 1
        if self._confirmations >= 3:
            self.active = True
        return self.active


class StartupScreen:
    """Recognize only the known pre-round button/page combinations."""

    BUTTONS = {
        "next": (.842, .909),
        "ok": (.842, .909),
        "event_next": (.842, .909),
        "play": (.866, .909),
    }

    @staticmethod
    def _count(hsv: np.ndarray, roi, lower, upper) -> int:
        x0, y0, x1, y1 = roi
        return int(np.count_nonzero(cv2.inRange(hsv[y0:y1, x0:x1], lower, upper)))

    @classmethod
    def _button_visible(cls, hsv, name):
        # RETR_EXTERNAL follows the pill's silhouette. Interior text holes do
        # not enter any score, template or count used to recognize this button.
        roi = hsv[455:525, 700:950]
        cyan = cv2.inRange(roi, (80, 95, 100), (115, 255, 255))
        white = cv2.inRange(roi, (0, 0, 185), (179, 85, 255))
        contours, _ = cv2.findContours(cyan, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        expected_x, expected_y = cls.BUTTONS[name]
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if not (140 <= w <= 220 and 32 <= h <= 58 and 3 <= w/h <= 5.5
                    and abs(700+x+w/2-960*expected_x) <= 14
                    and abs(455+y+h/2-540*expected_y) <= 8
                    and cv2.contourArea(contour)/(w*h) >= .72):
                continue
            fill = np.zeros(cyan.shape, np.uint8)
            cv2.drawContours(fill, [contour], -1, 255, cv2.FILLED)
            rim = cv2.subtract(cv2.dilate(fill, np.ones((7, 7), np.uint8)), fill)
            if np.count_nonzero(cv2.bitwise_and(white, rim)) >= 80:
                return True
        return False

    def identify(self, frame: np.ndarray) -> str | None:
        if frame.size == 0 or RoundGate.gameplay_visible(frame):
            return None
        hsv = cv2.cvtColor(cv2.resize(frame, (960, 540)), cv2.COLOR_BGR2HSV)
        # Page artwork determines the action; no button lettering is read.
        pink = ((155, 50, 100), (179, 255, 255))
        card = self._count(hsv, (490, 150, 900, 410), (0, 0, 170), (179, 65, 255))
        if self._count(hsv, (570, 145, 765, 185), *pink) > 2000:
            name = 'next'
        elif card > 60000 and self._count(hsv, (550, 75, 820, 140), *pink) > 800:
            name = 'ok'
        elif (card > 80000 and self._count(hsv, (0, 0, 500, 120),
                                           (85, 60, 100), (115, 255, 255)) > 30000):
            name = 'event_next'
        elif self._count(hsv, (20, 20, 280, 150), (15, 90, 120), (45, 255, 255)) > 5000:
            name = 'play'
        else:
            return None
        return name if self._button_visible(hsv, name) else None


class StartupNavigator:
    """Confirm startup pages and bound missed-click retries before gameplay."""

    ORDER = ("next", "ok", "event_next", "play")
    # The selection page can be visible before Unity accepts its button input.
    # Count actual matching captures, not elapsed time, before the one-shot click.
    CONFIRM_FRAMES = {"next": 5, "ok": 5, "event_next": 8, "play": 8}
    RETRY_FRAMES = 12

    def __init__(self, screen: StartupScreen) -> None:
        self.screen = screen
        self.last_seen = None
        self.confirmations = 0
        self.used: set[str] = set()
        self.retried: set[str] = set()
        self.finished = False

    def observe(self, frame: np.ndarray) -> str | None:
        if self.finished:
            return None
        name = self.screen.identify(frame)
        self.confirmations = self.confirmations + 1 if name and name == self.last_seen else 1
        self.last_seen = name
        if name is None:
            return None
        if self.used and self.ORDER.index(name) < max(self.ORDER.index(n) for n in self.used):
            return None
        if name in self.used:
            # The same pre-round page can ignore an early Unity click. Retry
            # once only when it is still visibly the same page; the controller
            # seals this navigator as soon as gameplay is ever seen.
            if name in self.retried or self.confirmations < self.RETRY_FRAMES:
                return None
        elif self.confirmations < self.CONFIRM_FRAMES[name]:
            return None
        return name

    def mark_clicked(self, name: str) -> None:
        if name in self.used:
            self.retried.add(name)
        self.used.add(name)
        self.last_seen = None
        self.confirmations = 0
        # A play press can also be ignored during a Unity page transition.
        # Seal only on observed gameplay, so its same-page retry remains
        # bounded just like the other startup buttons.

    def seal(self) -> None:
        self.finished = True
