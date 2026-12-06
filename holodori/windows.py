"""Windows geometry and mouse primitives shared by the embedded features."""

import ctypes
from ctypes import wintypes
import time

import win32api
import win32con
import win32gui


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def enable_dpi_awareness(*, thread_only=False):
    try:
        user32 = ctypes.windll.user32
        if thread_only:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        else:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        if not thread_only:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass


def window_dpi(root):
    try:
        get_dpi = ctypes.windll.user32.GetDpiForWindow
        get_dpi.argtypes = [wintypes.HWND]
        get_dpi.restype = wintypes.UINT
        dpi = get_dpi(root.winfo_id())
        if dpi:
            return dpi
    except (AttributeError, OSError):
        pass
    return round(root.winfo_fpixels('1i'))


def window_work_area(root):
    try:
        area = win32api.GetMonitorInfo(win32api.MonitorFromWindow(root.winfo_id(), 2))['Work']
        return area[2] - area[0], area[3] - area[1]
    except Exception:
        return root.winfo_screenwidth(), root.winfo_screenheight()


def point_belongs_to_window(hwnd, point, *, user32=None):
    if user32 is not None:
        return user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(*point)), 2) == hwnd
    try:
        return win32gui.GetAncestor(win32gui.WindowFromPoint(point), win32con.GA_ROOT) == hwnd
    except win32gui.error:
        return False


def request_foreground(hwnd, *, user32=None):
    """Make one best-effort restore and foreground request without synthetic keys."""
    if not hwnd:
        return False
    if user32 is None:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        bind(user32, 'IsWindow', wintypes.BOOL, wintypes.HWND)
        bind(user32, 'IsIconic', wintypes.BOOL, wintypes.HWND)
        bind(user32, 'GetForegroundWindow', wintypes.HWND)
        bind(user32, 'ShowWindowAsync', wintypes.BOOL, wintypes.HWND, ctypes.c_int)
        bind(user32, 'SetForegroundWindow', wintypes.BOOL, wintypes.HWND)
    if not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        if not user32.ShowWindowAsync(hwnd, 9):  # SW_RESTORE
            return False
    elif user32.GetForegroundWindow() == hwnd:
        return True
    return bool(user32.SetForegroundWindow(hwnd))


def activate_window(hwnd, *, wait_restore=3.0, stop_event=None):
    """Restore if minimized, wait until unminimized, then activate without synthetic Alt."""
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    user32 = ctypes.windll.user32
    if win32gui.IsIconic(hwnd):
        show = bind(user32, 'ShowWindowAsync', wintypes.BOOL, wintypes.HWND, ctypes.c_int)
        if not show(hwnd, win32con.SW_RESTORE):
            raise RuntimeError('無法還原遊戲視窗，請手動切回遊戲後重新開始。')
        deadline = time.monotonic() + wait_restore
        while win32gui.IsIconic(hwnd):
            if stop_event is not None and stop_event.is_set():
                return False
            if time.monotonic() >= deadline:
                raise RuntimeError('遊戲視窗未完成還原，請手動切回遊戲後重新開始。')
            if stop_event is not None:
                stop_event.wait(.02)
            else:
                time.sleep(.02)
    if stop_event is not None and stop_event.is_set():
        return False
    foreground = bind(user32, 'SetForegroundWindow', wintypes.BOOL, wintypes.HWND)
    if not foreground(hwnd):
        raise RuntimeError('無法切換到遊戲，請手動切回遊戲後按開始快捷鍵。')
    return True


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
