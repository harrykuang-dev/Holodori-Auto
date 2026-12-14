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


DEFAULT_CLIENT_SIZE = (450, 1055)
DEFAULT_CLIENT_DPI = 120
DEFAULT_ASPECT_RATIO = DEFAULT_CLIENT_SIZE[0] / DEFAULT_CLIENT_SIZE[1]


def window_work_area(root):
    try:
        area = win32api.GetMonitorInfo(win32api.MonitorFromWindow(root.winfo_id(), 2))['Work']
        return area[2] - area[0], area[3] - area[1]
    except Exception:
        return root.winfo_screenwidth(), root.winfo_screenheight()


def window_work_rect_and_frame(root, dpi):
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        hwnd = user32.GetAncestor(root.winfo_id(), 2) or root.winfo_id()
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE

        class MonitorInfo(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                        ('work', wintypes.RECT), ('flags', wintypes.DWORD)]

        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
            raise OSError('Cannot read monitor work area')
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        frame = wintypes.RECT()
        style = user32.GetWindowLongW(hwnd, -16) | 0x00CF0000
        user32.AdjustWindowRectExForDpi.argtypes = [
            ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD, wintypes.UINT,
        ]
        if not user32.AdjustWindowRectExForDpi(
            ctypes.byref(frame), style, False, user32.GetWindowLongW(hwnd, -20), dpi,
        ):
            raise OSError('Cannot read native frame size')
        return ((info.work.left, info.work.top, info.work.right, info.work.bottom),
                frame.right - frame.left, frame.bottom - frame.top)
    except (AttributeError, OSError):
        return ((0, 0, root.winfo_screenwidth(), root.winfo_screenheight()),
                round(16 * dpi / 96), round(64 * dpi / 96))


def compute_default_client_geometry(
    work_width, work_height, dpi, *, frame_width=0, frame_height=0,
    min_width_dp=320, min_height_dp=580,
):
    scale = dpi / 96
    min_w = round(min_width_dp * scale)
    min_h = round(min_height_dp * scale)
    avail_w = max(1, work_width - frame_width)
    avail_h = max(1, work_height - frame_height)
    desired_w = round(DEFAULT_CLIENT_SIZE[0] * dpi / DEFAULT_CLIENT_DPI)
    desired_h = round(DEFAULT_CLIENT_SIZE[1] * dpi / DEFAULT_CLIENT_DPI)
    height = min(desired_h, avail_h)
    width = round(height * DEFAULT_ASPECT_RATIO) if height < desired_h else desired_w
    min_clamped_w = min(min_w, avail_w)
    min_clamped_h = min(min_h, avail_h)
    width = max(min_clamped_w, min(width, avail_w))
    height = max(min_clamped_h, min(height, avail_h))
    return [width, height], [min_clamped_w, min_clamped_h]


def default_window_geometry(root, dpi=None, *, min_width_dp=320, min_height_dp=580):
    dpi = window_dpi(root) if dpi is None else dpi
    (left, top, right, bottom), frame_w, frame_h = window_work_rect_and_frame(root, dpi)
    size, minimum = compute_default_client_geometry(
        right - left, bottom - top, dpi,
        frame_width=frame_w, frame_height=frame_h,
        min_width_dp=min_width_dp, min_height_dp=min_height_dp,
    )
    x = left + max(0, (right - left - size[0] - frame_w) // 2)
    y = top + max(0, (bottom - top - size[1] - frame_h) // 2)
    return size, minimum, (x, y)


def point_belongs_to_window(hwnd, point, *, user32=None):
    if user32 is not None:
        return user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(*point)), 2) == hwnd
    try:
        return win32gui.GetAncestor(win32gui.WindowFromPoint(point), win32con.GA_ROOT) == hwnd
    except win32gui.error:
        return False


def request_foreground(hwnd, *, user32=None):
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
        if not user32.ShowWindowAsync(hwnd, 9):
            return False
    elif user32.GetForegroundWindow() == hwnd:
        return True
    return bool(user32.SetForegroundWindow(hwnd))


def activate_window(hwnd, *, wait_restore=3.0, stop_event=None):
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
            continue
    return max(matches, key=lambda match: match[0])[1] if matches else None


def client_geometry(hwnd, *, user32=None):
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


_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
_DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
_DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11


class _LUID(ctypes.Structure):
    _fields_ = [('LowPart', wintypes.DWORD), ('HighPart', wintypes.LONG)]


class _DisplayConfigRational(ctypes.Structure):
    _fields_ = [('Numerator', wintypes.UINT), ('Denominator', wintypes.UINT)]


class _DisplayConfigPathSourceInfo(ctypes.Structure):
    _fields_ = [
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
        ('modeInfoIdx', wintypes.UINT),
        ('statusFlags', wintypes.UINT),
    ]


class _DisplayConfigPathTargetInfo(ctypes.Structure):
    _fields_ = [
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
        ('modeInfoIdx', wintypes.UINT),
        ('outputTechnology', wintypes.UINT),
        ('rotation', wintypes.UINT),
        ('scaling', wintypes.UINT),
        ('refreshRate', _DisplayConfigRational),
        ('scanLineOrdering', wintypes.UINT),
        ('targetAvailable', wintypes.BOOL),
        ('statusFlags', wintypes.UINT),
    ]


class _DisplayConfigPathInfo(ctypes.Structure):
    _fields_ = [
        ('sourceInfo', _DisplayConfigPathSourceInfo),
        ('targetInfo', _DisplayConfigPathTargetInfo),
        ('flags', wintypes.UINT),
    ]


class _DisplayConfigModeInfo(ctypes.Structure):
    _fields_ = [
        ('infoType', wintypes.UINT),
        ('id', wintypes.UINT),
        ('adapterId', _LUID),
        ('raw', ctypes.c_byte * 48),
    ]


class _DisplayConfigDeviceInfoHeader(ctypes.Structure):
    _fields_ = [
        ('type', wintypes.UINT),
        ('size', wintypes.UINT),
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
    ]


class _DisplayConfigSourceDeviceName(ctypes.Structure):
    _fields_ = [
        ('header', _DisplayConfigDeviceInfoHeader),
        ('viewGdiDeviceName', wintypes.WCHAR * 32),
    ]


class _DisplayConfigAdvancedColorInfo(ctypes.Structure):
    _fields_ = [
        ('header', _DisplayConfigDeviceInfoHeader),
        ('value', wintypes.UINT),
        ('colorEncoding', wintypes.UINT),
        ('bitsPerColorChannel', wintypes.UINT),
    ]


class _DisplayConfigSdrWhiteLevel(ctypes.Structure):
    _fields_ = [
        ('header', _DisplayConfigDeviceInfoHeader),
        ('SDRWhiteLevel', wintypes.ULONG),
    ]


def query_display_configs(*, include_advanced_color=True):
    configs = {}
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        num_paths = wintypes.UINT()
        num_modes = wintypes.UINT()
        if user32.GetDisplayConfigBufferSizes(
            _QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        ) != 0 or not num_paths.value:
            return configs
        paths = (_DisplayConfigPathInfo * num_paths.value)()
        modes = (_DisplayConfigModeInfo * max(1, num_modes.value))()
        if user32.QueryDisplayConfig(
            _QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        ) != 0:
            return configs
        for index in range(num_paths.value):
            path = paths[index]
            source_name = _DisplayConfigSourceDeviceName()
            source_name.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            source_name.header.size = ctypes.sizeof(source_name)
            source_name.header.adapterId = path.sourceInfo.adapterId
            source_name.header.id = path.sourceInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(source_name)) != 0:
                continue
            device = source_name.viewGdiDeviceName
            entry = configs.setdefault(device, {})
            if include_advanced_color:
                color = _DisplayConfigAdvancedColorInfo()
                color.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
                color.header.size = ctypes.sizeof(color)
                color.header.adapterId = path.targetInfo.adapterId
                color.header.id = path.targetInfo.id
                if user32.DisplayConfigGetDeviceInfo(ctypes.byref(color)) == 0:
                    flags = int(color.value)
                    entry['hdr_supported'] = bool(flags & 0x1)
                    entry['hdr_enabled'] = bool(flags & 0x2)
                    entry['wide_color_enforced'] = bool(flags & 0x4)
                    entry['bits_per_channel'] = int(color.bitsPerColorChannel)
            white = _DisplayConfigSdrWhiteLevel()
            white.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
            white.header.size = ctypes.sizeof(white)
            white.header.adapterId = path.targetInfo.adapterId
            white.header.id = path.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(white)) == 0 and white.SDRWhiteLevel > 0:
                entry['sdr_white_scale'] = max(0.1, white.SDRWhiteLevel / 1000.0)
    except Exception:
        return configs
    return configs
