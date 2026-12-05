"""Common JPEG and ZIP primitives for per-feature diagnostic formats."""

import zipfile

import cv2


def encode_jpeg(frame, quality):
    return cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])


def diagnostic_zip(path):
    return zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6)


def verify_zip(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('Diagnostic ZIP verification failed')
