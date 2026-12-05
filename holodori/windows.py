"""Windows geometry and mouse primitives shared by the embedded features."""

import ctypes
from ctypes import wintypes

import win32api
import win32gui


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def find_window(title, window_class=None, *, user32=None, prefer_foreground=False):
    if prefer_foreground:
        if user32 is None:
            user32 = ctypes.windll.user32
            bind(user32, 'GetForegroundWindow', wintypes.HWND)
            bind(user32, 'GetWindowTextW', ctypes.c_int, wintypes.HWND,
                 wintypes.LPWSTR, ctypes.c_int)
            bind(user32, 'FindWindowW', wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        current = user32.GetForegroundWindow()
        if current:
            caption = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(current, caption, len(caption))
            if caption.value == title:
                return current
    if user32 is not None:
        return user32.FindWindowW(window_class, title)
    return win32gui.FindWindow(window_class, title)


def visible_windows():
    windows = []

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            windows.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    return windows


def largest_named_window(title):
    expected = title.strip().casefold()
    matches = []
    for hwnd in visible_windows():
        try:
            if win32gui.GetWindowText(hwnd).strip().casefold() == expected:
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                matches.append((max(0, right - left) * max(0, bottom - top), hwnd))
        except win32gui.error:
            continue  # The window closed during enumeration.
    return max(matches, key=lambda match: match[0])[1] if matches else None


def client_geometry(hwnd, *, user32=None):
    """Return the physical screen origin and client width and height."""
    if user32 is None:
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        x, y = win32gui.ClientToScreen(hwnd, (left, top))
        return x, y, right - left, bottom - top

    rect = wintypes.RECT()
    origin = wintypes.POINT()
    if (not user32.GetClientRect(hwnd, ctypes.byref(rect))
            or not user32.ClientToScreen(hwnd, ctypes.byref(origin))):
        raise ctypes.WinError(ctypes.get_last_error())
    return origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top


def client_to_screen(hwnd, point):
    return win32gui.ClientToScreen(hwnd, point)


def move_cursor(point, *, user32=None):
    if user32 is None:
        win32api.SetCursorPos(point)
    elif not user32.SetCursorPos(*point):
        raise ctypes.WinError(ctypes.get_last_error())


class MouseInput(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG),
                ('data', wintypes.DWORD), ('flags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]


class KeyboardInput(ctypes.Structure):
    _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD),
                ('flags', wintypes.DWORD), ('time', wintypes.DWORD),
                ('extra', ctypes.c_size_t)]


class InputValue(ctypes.Union):
    _fields_ = [('mouse', MouseInput), ('keyboard', KeyboardInput)]


class Input(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('value', InputValue)]


def bind_mouse_api(user32):
    bind(user32, 'SetCursorPos', wintypes.BOOL, ctypes.c_int, ctypes.c_int)
    bind(user32, 'SendInput', wintypes.UINT, wintypes.UINT,
         ctypes.POINTER(Input), ctypes.c_int)


def mouse_button(down, *, user32=None):
    flag = 2 if down else 4
    if user32 is None:
        win32api.mouse_event(flag, 0, 0)
    else:
        event = Input(0, InputValue(mouse=MouseInput(0, 0, 0, flag, 0, 0)))
        if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise ctypes.WinError(ctypes.get_last_error())
