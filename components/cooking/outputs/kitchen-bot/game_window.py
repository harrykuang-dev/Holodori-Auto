import ctypes
from holodori.windows import find_window, request_foreground
from ctypes import wintypes

GAME_TITLE = 'hololive-Dreams'


def _user32():
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    signatures = {
        'FindWindowW': ([wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND),
        'IsWindow': ([wintypes.HWND], wintypes.BOOL),
        'IsIconic': ([wintypes.HWND], wintypes.BOOL),
        'GetForegroundWindow': ([], wintypes.HWND),
        'ShowWindowAsync': ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
        'SetForegroundWindow': ([wintypes.HWND], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(user32, name)
        function.argtypes, function.restype = arguments, result
    return user32


def request_game_foreground(title=GAME_TITLE, *, user32=None):
    try:
        user32 = _user32() if user32 is None else user32
        window = find_window(title, user32=user32)
        return request_foreground(window, user32=user32)
    except (AttributeError, OSError):
        return False
