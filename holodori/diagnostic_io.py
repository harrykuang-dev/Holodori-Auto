import ctypes
import os
from pathlib import Path
import re
import zipfile

import cv2

_USER_PATH_PATTERN = re.compile(r'(?i)[a-z]:[\\/]Users[\\/][^\\/\s"\']+')
_THREAD_PRIORITY_BELOW_NORMAL = -1


def lower_thread_priority():
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), _THREAD_PRIORITY_BELOW_NORMAL)
    except Exception:
        pass


def encode_jpeg(frame, quality):
    return cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])


def diagnostic_zip(path):
    return zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6)


def verify_zip(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('Diagnostic ZIP verification failed')


def scrub_user_paths(value, *, root=None, root_label='session',
                     user_placeholder='%USERPROFILE%', match_windows_users=False):
    root_variants = ()
    if root is not None:
        root_path = Path(root)
        root_str = str(root_path)
        root_posix = root_path.as_posix()
        root_variants = (root_str,) if root_str == root_posix else (root_str, root_posix)
    profile = os.environ.get('USERPROFILE')
    profile_variants = ()
    if profile:
        profile_posix = profile.replace('\\', '/')
        profile_variants = (profile,) if profile == profile_posix else (profile, profile_posix)
    root_has_sep = all(('/' in item or '\\' in item) for item in root_variants)

    def scrub_str(text):
        if root_has_sep and '\\' not in text and '/' not in text:
            return text
        for original in root_variants:
            if original in text:
                text = text.replace(original, root_label)
        for original in profile_variants:
            if original in text:
                text = text.replace(original, user_placeholder)
        if match_windows_users and ':' in text:
            text = _USER_PATH_PATTERN.sub(user_placeholder, text)
        return text

    def walk(item):
        kind = type(item)
        if kind is str:
            return scrub_str(item)
        if kind is dict:
            return {str(k): walk(v) for k, v in item.items()}
        if kind is list or kind is tuple:
            return [walk(v) for v in item]
        if isinstance(item, Path):
            return scrub_str(str(item))
        if isinstance(item, dict):
            return {str(k): walk(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [walk(v) for v in item]
        if isinstance(item, str):
            return scrub_str(item)
        return item

    return walk(value)
