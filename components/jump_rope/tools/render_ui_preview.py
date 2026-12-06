"""Render the test UI with disabled global shortcuts and a fake session."""
import argparse
import ctypes
from pathlib import Path
import sys
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
import win32gui

component = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(component), str(component.parents[1])]
from holodori.capture import ClientCapture
import main_ui


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    shortcuts = SimpleNamespace(start=Mock(), configure=Mock(), close=Mock())
    with (
        patch('main_ui.window_dpi', return_value=120),
        patch('main_ui.window_work_area', return_value=(2560, 1400)),
        patch('main_ui.GlobalHotkey', return_value=shortcuts),
    ):
        app = main_ui.JumpRopeApp(root, session_factory=Mock())
    root.geometry('+160+60')
    root.lift()
    root.focus_force()
    root.update()
    assert (root.winfo_width(), root.winfo_height()) == (517, 1055)
    capture = ClientCapture(win32gui.GetParent(root.winfo_id()), target_fps=30)
    try:
        packet = capture.read(timeout=1)
        if packet is None:
            raise RuntimeError('Preview did not receive a desktop frame')
        Image.fromarray(packet.image[:, :, ::-1]).save(args.output)
    finally:
        capture.close()
        app.logger.removeHandler(app.log_handler)
        root.destroy()


if __name__ == '__main__':
    main()
