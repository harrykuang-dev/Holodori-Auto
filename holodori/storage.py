"""Atomic writes shared by settings and unpackaged cache files."""

import json
import os
from pathlib import Path
import tempfile


def write_bytes(path, data):
    """Publish a complete file using a temporary file on the same volume."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f'.{path.stem}-',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path, data, *, indent=None, newline=False):
    text = json.dumps(data, ensure_ascii=False, indent=indent)
    if newline:
        text += '\n'
    write_bytes(path, text.replace('\n', os.linesep).encode('utf-8'))


def read_image(path, flags=None):
    """Decode an image file without passing Windows Unicode paths to OpenCV."""
    import cv2
    import numpy as np

    if flags is None:
        flags = cv2.IMREAD_COLOR
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), flags) if data else None
