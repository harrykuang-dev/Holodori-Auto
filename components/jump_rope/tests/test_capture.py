from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import vision
from holodori.capture import CaptureFocusLost
from jump_rope_bot import BotConfig


@pytest.fixture
def camera(monkeypatch):
    camera = Mock()
    constructor = Mock(return_value=camera)
    monkeypatch.setattr(vision, 'ClientCapture', constructor)
    return camera, constructor


def packet(timestamp, fill):
    return SimpleNamespace(timestamp=timestamp, rect=(100, 100, 100, 80),
                           image=np.full((80, 100, 3), fill, dtype=np.uint8))


def test_gameplay_uses_own_rate_and_reads_strictly_new_frames(camera):
    source, constructor = camera
    first = packet(5.01, 1)
    second = packet(5.03, 2)
    source.read.side_effect = [first, second]
    clock = iter((5.0, 5.02, 5.02, 5.04))
    stop = lambda: False
    capture = vision.GameCapture(123, target_fps=30, clock=lambda: next(clock), stop_requested=stop)
    assert capture.grab() is first.image
    assert capture.grab() is second.image
    assert capture.rect == first.rect
    assert capture.presentation_ns == 5_030_000_000
    constructor.assert_called_once_with(123, target_fps=30, primary_only=True)
    assert [call.kwargs for call in source.read.call_args_list] == [
        {'after': None, 'timeout': .5, 'stop_requested': stop},
        {'after': 5.01, 'timeout': .5, 'stop_requested': stop},
    ]
    capture.close()
    source.close.assert_called_once_with()


def test_gameplay_discards_first_frame_after_a_long_wait(camera):
    source, _ = camera
    source.read.side_effect = [packet(5.12, 1), packet(5.14, 2)]
    clock = iter((5.0, 5.125, 5.125, 5.15))
    capture = vision.GameCapture(123, clock=lambda: next(clock))
    with pytest.raises(vision.RecoveredFrameGap):
        capture.grab()
    assert np.all(capture.grab() == 2)
    assert source.read.call_args.kwargs['after'] == 5.12
    assert capture.capture_events[0]['action'] == 'discard_fresh_frame_and_reset_tracker'


def test_gameplay_never_uses_a_stale_first_frame(camera):
    source, _ = camera
    source.read.return_value = packet(5, 1)
    clock = iter((5.12, 5.13))
    capture = vision.GameCapture(123, clock=lambda: next(clock))
    with pytest.raises(vision.RecoveredFrameGap):
        capture.grab()


def test_gameplay_keeps_500ms_no_frame_stop(camera):
    source, _ = camera
    source.read.return_value = None
    clock = iter((5, 5.5))
    capture = vision.GameCapture(123, clock=lambda: next(clock))
    with pytest.raises(vision.NoFreshFrameError):
        capture.grab()
    assert capture.capture_events[0]['wait_ms'] == 500
    assert capture.capture_events[0]['action'] == 'stop_after_bounded_wait'


def test_result_wait_can_recheck_static_pixels(camera):
    source, _ = camera
    image = packet(5, 1).image
    source.read.return_value = SimpleNamespace(timestamp=5, rect=(100, 100, 100, 80), image=image)
    capture = vision.GameCapture(123, require_fresh=False, clock=lambda: 6)
    assert capture.grab() is image
    assert capture.grab() is image
    assert [call.kwargs['after'] for call in source.read.call_args_list] == [None, None]


def test_focus_recovery_and_stop_are_distinct(camera):
    source, _ = camera
    source.read.side_effect = [CaptureFocusLost(), InterruptedError()]
    capture = vision.GameCapture(123)
    with pytest.raises(vision.FocusLostError):
        capture.grab()
    with pytest.raises(InterruptedError):
        capture.grab()


def test_dxgi_is_the_only_backend():
    BotConfig().validate()
    with pytest.raises(ValueError, match='dxgi'):
        BotConfig(capture_backend='cached').validate()
