from holodori.diagnostic_io import (
    ArchiveEntry,
    GITHUB_ISSUE_ARCHIVE_LIMIT,
    build_bounded_diagnostic_zip,
    cleanup_staging_dir,
    collect_environment_metadata,
    encode_jpeg,
    lower_thread_priority,
    prune_old_archives,
    staging_archive_path,
)
from collections import deque
from pathlib import Path
import json
import threading
import time
import zipfile

import cv2


ARCHIVE_LIMIT = GITHUB_ISSUE_ARCHIVE_LIMIT
IMAGE_LIMIT = 192 * 1024
IMAGE_COUNT = 64
TRACE_LIMIT = 4 * 1024 * 1024


def compact_jpeg(frame):
    h, w = frame.shape[:2]
    scale = min(1., 1280/w)
    small = cv2.resize(frame, (round(w*scale), round(h*scale)), interpolation=cv2.INTER_LINEAR) if scale < 1 else frame
    for quality in (82, 72, 62, 50, 38):
        ok, encoded = encode_jpeg(small, quality)
        if not ok:
            raise OSError('JPEG encoding failed')
        if encoded.nbytes <= IMAGE_LIMIT:
            return encoded.tobytes(), small.shape[:2], quality
    while encoded.nbytes > IMAGE_LIMIT:
        h, w = small.shape[:2]
        small = cv2.resize(small, (max(1, round(w*.8)), max(1, round(h*.8))), interpolation=cv2.INTER_LINEAR)
        ok, encoded = encode_jpeg(small, 50)
        if not ok:
            raise OSError('JPEG encoding failed')
    return encoded.tobytes(), small.shape[:2], 50


def cleanup_archived_files(archive_path):
    archive_path = Path(archive_path).resolve()
    directory = archive_path.parent
    originals = []
    with zipfile.ZipFile(archive_path) as archive:
        if archive.testzip() is not None:
            raise OSError('Diagnostic ZIP failed CRC validation; originals retained')
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise OSError('Duplicate ZIP entries; originals retained')
        for name in names:
            if Path(name).name != name or not (name.endswith('.jpg') or name in ('trace.csv','trace.previous.csv','diagnostics.json','startup.log')):
                continue
            path = directory/name
            if path.is_symlink() or path.resolve().parent != directory:
                raise OSError('Unexpected diagnostic path; originals retained')
            if path.is_file():
                if path.read_bytes() != archive.read(name):
                    raise OSError('Diagnostic original differs from ZIP; originals retained')
                originals.append(path)
    for path in originals:
        path.unlink()
    return len(originals)


class DiagnosticWriter:
    def __init__(self, directory, annotate=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.annotate = annotate
        self._condition = threading.Condition()
        self._jobs = deque()
        self._closing = False
        self._retained = deque()
        self.dropped = 0
        self.written = 0
        self.write_ms = 0.
        self.max_write_ms = 0.
        self.error = None
        self.runtime_error = None
        self.archive = None
        self._thread = threading.Thread(target=self._work, name='diagnostic-writer', daemon=True)
        self._thread.start()

    def submit(self, name, frame, detection=None):
        if Path(name).name != name or not name.endswith('.jpg'):
            raise ValueError('Diagnostic image must be a local JPEG filename')
        with self._condition:
            if self._closing or self.error:
                return False
            for old in list(self._jobs):
                if old[0] == name:
                    self._jobs.remove(old)
                    self.dropped += 1
            if len(self._jobs) >= 3:
                self._jobs.popleft()
                self.dropped += 1
            self._jobs.append((name, frame, detection))
            self._condition.notify()
        return True

    def _work(self):
        lower_thread_priority()
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._jobs or self._closing)
                    if not self._jobs:
                        return
                    name, frame, detection = self._jobs.popleft()
                started = time.perf_counter()
                if detection is not None and self.annotate:
                    frame = self.annotate(frame, detection, detection.scene)
                payload, _, _ = compact_jpeg(frame)
                target = self.directory / name
                target.write_bytes(payload)
                if name != 'latest.jpg':
                    self._retained.append(target)
                    while len(self._retained) > IMAGE_COUNT:
                        self._retained.popleft().unlink(missing_ok=True)
                elapsed = (time.perf_counter()-started)*1000
                self.write_ms = elapsed
                self.max_write_ms = max(self.max_write_ms, elapsed)
                with self._condition:
                    self.written += 1
                    self._condition.notify_all()
        except Exception as exc:
            self.error = str(exc)
            with self._condition:
                self.dropped += len(self._jobs)
                self._jobs.clear()

    def close(self, timeout=5., *, limit=ARCHIVE_LIMIT):
        if self.archive is not None:
            return self.archive
        with self._condition:
            self._closing = True
            self._condition.notify()
        self._thread.join(timeout)
        if self._thread.is_alive():
            self.error = 'Diagnostic worker did not finish within 5 seconds; ZIP was not created'
            return None
        base_manifest = {
            'format': 2, 'component': 'fishing', 'version': '1.1.2',
            'environment': collect_environment_metadata(),
            'archive_limit_bytes': limit,
            'image_max_bytes': IMAGE_LIMIT,
            'image_max_width': 1280, 'retained_image_limit': IMAGE_COUNT,
            'images_written': self.written, 'queued_frames_dropped': self.dropped,
            'max_image_write_ms': round(self.max_write_ms, 2), 'error': self.error,
            'runtime_error': self.runtime_error,
            'coordinates': 'trace and annotations refer to original client pixels before JPEG resize',
            'retention': 'last 64 event images plus latest; last two 4 MiB trace segments; single ZIP capped at 25 MB',
            'video': 'game.mp4 is optional and excluded from the diagnostic ZIP',
            'live_success_claim': False,
        }
        manifest_path = self.directory/'diagnostics.json'
        manifest_path.write_text(json.dumps(base_manifest, ensure_ascii=False, indent=2), encoding='utf-8')

        entries = []
        for name, trimmable in (('startup.log', False), ('trace.previous.csv', True), ('trace.csv', True)):
            path = self.directory / name
            if path.is_file():
                entries.append(ArchiveEntry(name, path, tier=0, trimmable_text=trimmable))

        seen_images = set()
        for idx, path in enumerate(self._retained):
            if path.is_file() and path.name not in seen_images:
                seen_images.add(path.name)
                lower = path.name.lower()
                tier = 1 if ('error' in lower or 'tracking_lost' in lower or 'retry' in lower) else 2
                entries.append(ArchiveEntry(path.name, path, tier=tier, order=float(idx), compressible=False))
        latest = self.directory / 'latest.jpg'
        if latest.is_file() and latest.name not in seen_images:
            entries.append(ArchiveEntry('latest.jpg', latest, tier=1, order=1e9, compressible=False))

        staged_target = staging_archive_path(self.directory, 'fishing')
        output = staged_target or (self.directory / ('diagnostics-' + time.strftime('%Y-%m-%d_%H-%M-%S') + '.zip'))

        def finalize_manifest(kept, evicted, truncated):
            final_manifest = dict(
                base_manifest,
                retained_images=len(kept),
                evicted_images=len(evicted),
                truncated_text=truncated,
            )
            payload = json.dumps(final_manifest, ensure_ascii=False, indent=2).encode('utf-8')
            manifest_path.write_bytes(payload)
            return [ArchiveEntry('diagnostics.json', payload, tier=0, compressible=True)]

        def open_zip(path):
            return zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1)

        build_bounded_diagnostic_zip(
            output,
            entries,
            limit=limit,
            compresslevel=1,
            finalize_manifest=finalize_manifest,
            zip_factory=open_zip,
        )
        self.archive = output
        if not self.error:
            if staged_target is not None:
                cleanup_staging_dir(self.directory)
                prune_old_archives(output.parent, mode='fishing')
            else:
                try:
                    cleanup_archived_files(output)
                except OSError as exc:
                    self.error = str(exc)
        return output


class BoundedTrace:
    def __init__(self, directory, header):
        self.path = Path(directory)/'trace.csv'
        self.header = header
        self._header_bytes = len(header.encode('utf-8'))
        self._file = self.path.open('w', encoding='utf-8', newline='', buffering=65536)
        self._file.write(header)
        self._bytes = self._header_bytes
        self._buffer = []
        self._buffer_bytes = 0

    def _drain(self):
        if not self._buffer:
            return
        self._file.write(''.join(self._buffer))
        self._bytes += self._buffer_bytes
        self._buffer.clear()
        self._buffer_bytes = 0

    def write(self, line):
        size = len(line.encode('utf-8'))
        if self._bytes + self._buffer_bytes + size > TRACE_LIMIT:
            self._drain()
            self._file.close()
            self.path.replace(self.path.with_name('trace.previous.csv'))
            self._file = self.path.open('w', encoding='utf-8', newline='', buffering=65536)
            self._file.write(self.header)
            self._bytes = self._header_bytes
        self._buffer.append(line)
        self._buffer_bytes += size
        if self._buffer_bytes >= 16384:
            self._drain()

    def flush(self):
        self._drain()
        self._file.flush()

    def close(self):
        self._drain()
        self._file.close()
