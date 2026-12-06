"""Common JPEG, ZIP, and path-scrubbing primitives for per-feature diagnostics."""

import os
from pathlib import Path
import re
import zipfile

import cv2

_USER_PATH_PATTERN = re.compile(r'(?i)[a-z]:[\\/]Users[\\/][^\\/\s"\']+')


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
    if isinstance(value, dict):
        return {str(k): scrub_user_paths(
            v, root=root, root_label=root_label,
            user_placeholder=user_placeholder, match_windows_users=match_windows_users)
            for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_user_paths(
            v, root=root, root_label=root_label,
            user_placeholder=user_placeholder, match_windows_users=match_windows_users)
            for v in value]
    if not isinstance(value, (str, Path)):
        return value
    text = str(value)
    if root is not None:
        root_path = Path(root)
        for original in (str(root_path), root_path.as_posix()):
            text = text.replace(original, root_label)
    profile = os.environ.get('USERPROFILE')
    if profile:
        text = text.replace(profile, user_placeholder).replace(
            profile.replace('\\', '/'), user_placeholder)
    if match_windows_users:
        text = _USER_PATH_PATTERN.sub(user_placeholder, text)
    return text
