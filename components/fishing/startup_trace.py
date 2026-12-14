from holodori.diagnostic_io import staging_archive_path
from datetime import datetime
import os
from pathlib import Path
import threading

_lock = threading.Lock()
_LIMIT = 128 * 1024


def startup_log(message, directory=None):
    if not directory:
        return
    try:
        with _lock:
            base = Path(directory)
            staged_archive = staging_archive_path(base, 'fishing')
            if staged_archive is not None and staged_archive.is_file():
                return
            if base.exists() and any(base.glob('diagnostics-*.zip')):
                return
            base.mkdir(parents=True, exist_ok=True)
            path = base/'startup.log'
            payload = f'{datetime.now().isoformat(timespec="milliseconds")} {threading.current_thread().name} {message}\n'.encode('utf-8')
            size = path.stat().st_size if path.exists() else 0
            if size + len(payload) <= _LIMIT:
                with path.open('ab') as stream:
                    stream.write(payload)
    except OSError:
        pass


def remove_legacy_startup_logs():
    base = Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData'/'Local'))/'HololiveFishingAuto'
    for name in ('startup.log', 'startup.log.1'):
        try:
            path = base/name
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            pass
