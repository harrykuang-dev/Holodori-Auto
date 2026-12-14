import csv
import ctypes
from dataclasses import dataclass
from datetime import datetime
import io
import json
import os
from pathlib import Path
import platform
import queue
import re
import shutil
import sys
import time
import zipfile
import zlib

import cv2

from holodori import __version__ as APP_VERSION
from holodori.windows import query_display_configs

GITHUB_ISSUE_ARCHIVE_LIMIT = 25_000_000
DIAGNOSTIC_MODES = ('fishing', 'jump_rope', 'cooking', 'puka_puka')
MAX_ARCHIVES_PER_MODE = 30
STAGING_PREFIX = '.staging-'

_USER_PATH_PATTERN = re.compile(r'(?i)[a-z]:[\\/]Users[\\/][^\\/\s"\']+')
_THREAD_PRIORITY_BELOW_NORMAL = -1
_INCOMPRESSIBLE_SUFFIXES = ('.jpg', '.jpeg', '.webp', '.zip')
_ESSENTIAL_JSON_KEYS = frozenset((
    'component', 'version', 'app_version', 'status', 'stop_reason',
    'error', 'exception', 'kind', 'truncated', 'truncated_events', 'omitted_keys',
))
_ARCHIVE_STAMP = r'(?:\d{8}-\d{6}|\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(?:-\d{3,9})?'
_ARCHIVE_PATTERNS = {
    'fishing': re.compile(rf'^(?:fishing|diagnostics)-{_ARCHIVE_STAMP}\.zip$', re.IGNORECASE),
    'jump_rope': re.compile(rf'^jump_rope-{_ARCHIVE_STAMP}\.zip$', re.IGNORECASE),
    'cooking': re.compile(
        rf'^(?:cooking-{_ARCHIVE_STAMP}|CollectCooking-(?:{_ARCHIVE_STAMP}|session-\d+))\.zip$',
        re.IGNORECASE,
    ),
    'puka_puka': re.compile(rf'^puka_puka-(?:[0-9A-Za-z_-]+-)?{_ARCHIVE_STAMP}\.zip$', re.IGNORECASE),
}
_ANY_DIAGNOSTIC_ARCHIVE = re.compile(
    rf'^(?:(?:fishing|diagnostics|jump_rope|cooking)-{_ARCHIVE_STAMP}'
    rf'|CollectCooking-(?:{_ARCHIVE_STAMP}|session-\d+)'
    rf'|puka_puka-(?:[0-9A-Za-z_-]+-)?{_ARCHIVE_STAMP})\.zip$',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ArchiveEntry:
    arcname: str
    source: Path | bytes
    tier: int = 0
    order: float = 0.0
    compressible: bool | None = None
    trimmable_text: bool = False


@dataclass(frozen=True)
class PackResult:
    archive: Path
    size_bytes: int
    kept: tuple[str, ...]
    evicted: tuple[str, ...]
    truncated_text: dict[str, dict]


def diagnostics_root() -> Path:
    base = Path(os.environ.get('LOCALAPPDATA', str(Path.cwd())))
    return base / 'Holodori-Auto' / 'diagnostics'


def diagnostics_dir(mode: str) -> Path:
    if mode not in DIAGNOSTIC_MODES:
        raise ValueError(f'Unknown diagnostic mode: {mode}')
    return diagnostics_root() / mode


def make_staging_dir(base: Path, stamp: str) -> Path:
    directory = Path(base) / f'{STAGING_PREFIX}{stamp}'
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def staging_archive_path(directory: Path, mode: str) -> Path | None:
    path = Path(directory)
    if path.name.startswith(STAGING_PREFIX):
        stamp = path.name[len(STAGING_PREFIX):]
        return path.parent / f'{mode}-{stamp}.zip'
    return None


def is_diagnostic_archive_name(name: str, mode: str | None = None) -> bool:
    if mode is not None:
        if mode not in _ARCHIVE_PATTERNS:
            raise ValueError(f'Unknown diagnostic mode: {mode}')
        return bool(_ARCHIVE_PATTERNS[mode].match(name))
    return bool(_ANY_DIAGNOSTIC_ARCHIVE.match(name))


def prune_old_archives(directory: Path, *, keep: int = MAX_ARCHIVES_PER_MODE, mode: str | None = None) -> int:
    if mode is not None and mode not in _ARCHIVE_PATTERNS:
        raise ValueError(f'Unknown diagnostic mode: {mode}')
    root = Path(directory)
    if not root.is_dir() or keep < 0:
        return 0
    pattern = _ARCHIVE_PATTERNS[mode] if mode is not None else _ANY_DIAGNOSTIC_ARCHIVE
    archives = sorted(
        (p for p in root.iterdir() if p.is_file() and pattern.match(p.name)),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    removed = 0
    for stale in archives[keep:]:
        try:
            stale.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def stop_worker_queue(jobs, worker, timeout: float, stop_event=None) -> bool:
    if worker is None or jobs is None:
        return True
    deadline = time.monotonic() + max(0.0, float(timeout))
    enqueued = False
    while not enqueued:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            jobs.put(None, timeout=min(0.1, remaining))
            enqueued = True
        except queue.Full:
            if not worker.is_alive():
                break
    if not enqueued:
        if stop_event is not None:
            stop_event.set()
        while True:
            try:
                jobs.get_nowait()
                jobs.task_done()
            except queue.Empty:
                break
        try:
            jobs.put_nowait(None)
        except queue.Full:
            pass
    worker.join(timeout=max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        if stop_event is not None:
            stop_event.set()
        return False
    return True


def cleanup_staging_dir(directory: Path) -> bool:
    path = Path(directory)
    if not path.exists():
        return True
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def normalize_jpeg_arcname(name: str) -> str:
    clean = str(name).replace('\\', '/').lstrip('/')
    lower = clean.lower()
    for suffix in ('.jpg.jpg', '.jpeg.jpg', '.png.jpg'):
        if lower.endswith(suffix):
            return clean[:-len(suffix)] + '.jpg'
    for suffix in ('.jpeg', '.png'):
        if lower.endswith(suffix):
            return clean[:-len(suffix)] + '.jpg'
    if not lower.endswith('.jpg'):
        return clean + '.jpg'
    return clean


def lower_thread_priority():
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), _THREAD_PRIORITY_BELOW_NORMAL)
    except Exception:
        pass


def encode_jpeg(frame, quality):
    return cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])


def diagnostic_zip(path, *, compresslevel=1):
    return zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel)


def verify_zip(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('Diagnostic ZIP verification failed')
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise RuntimeError('Diagnostic ZIP contains duplicate entries')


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


def collect_display_environment() -> list[dict]:
    monitors = {}
    try:
        import win32api
        for handle, _hdc, rect in win32api.EnumDisplayMonitors():
            info = win32api.GetMonitorInfo(handle)
            device = info.get('Device', '')
            left, top, right, bottom = info.get('Monitor', rect)
            monitors[device] = {
                'device': device,
                'primary': bool(info.get('Flags', 0) & 1),
                'bounds': [int(left), int(top), int(right), int(bottom)],
                'width': int(right - left),
                'height': int(bottom - top),
            }
    except Exception:
        pass
    for device, info in query_display_configs(include_advanced_color=True).items():
        entry = monitors.setdefault(device, {'device': device})
        for key, value in info.items():
            entry[key] = round(value, 4) if key == 'sdr_white_scale' else value
    return list(monitors.values())


def collect_environment_metadata(*, extra=None) -> dict:
    info = {
        'app_version': APP_VERSION,
        'frozen': bool(getattr(sys, 'frozen', False)),
        'python': platform.python_version(),
        'os': platform.platform(),
        'processor': platform.processor(),
        'collected_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'displays': collect_display_environment(),
    }
    if extra:
        info.update(extra)
    return scrub_user_paths(info, match_windows_users=True)


def _entry_compressible(entry: ArchiveEntry) -> bool:
    if entry.compressible is not None:
        return entry.compressible
    return not entry.arcname.lower().endswith(_INCOMPRESSIBLE_SUFFIXES)


def _entry_size(entry: ArchiveEntry) -> int:
    if isinstance(entry.source, bytes):
        return len(entry.source)
    return Path(entry.source).stat().st_size


def _entry_bytes(entry: ArchiveEntry) -> bytes:
    if isinstance(entry.source, bytes):
        return entry.source
    return Path(entry.source).read_bytes()


def _entry_overhead(arcname: str) -> int:
    return 112 + 2 * len(arcname.encode('utf-8'))


def _write_entry(archive: zipfile.ZipFile, entry: ArchiveEntry, *, compresslevel: int, override_bytes: bytes | None = None):
    compressible = _entry_compressible(entry)
    compress_type = zipfile.ZIP_DEFLATED if compressible else zipfile.ZIP_STORED
    kwargs = {'compress_type': compress_type}
    if compressible:
        kwargs['compresslevel'] = compresslevel
    if override_bytes is not None:
        archive.writestr(entry.arcname, override_bytes, **kwargs)
    elif isinstance(entry.source, bytes):
        archive.writestr(entry.arcname, entry.source, **kwargs)
    else:
        archive.write(entry.source, entry.arcname, **kwargs)


def _compressed_size(data: bytes, *, compressible: bool, compresslevel: int) -> int:
    if not compressible:
        return len(data)
    compressor = zlib.compressobj(compresslevel, zlib.DEFLATED, -15)
    return len(compressor.compress(data) + compressor.flush())


def _pack_json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _trim_json_bytes(data: bytes, target_compressed: int, *, compresslevel: int) -> bytes:
    original_bytes = len(data)
    bare_marker = b'{"truncated":true}'
    if target_compressed <= 0:
        return bare_marker

    def fits(payload: bytes) -> bool:
        return _compressed_size(payload, compressible=True, compresslevel=compresslevel) <= target_compressed

    minimal = _pack_json_bytes({'truncated': True, 'original_bytes': original_bytes})
    if not fits(minimal):
        minimal = bare_marker

    try:
        doc = json.loads(data.decode('utf-8'))
    except Exception:
        invalid = _pack_json_bytes({'truncated': True, 'invalid_source_json': True, 'original_bytes': original_bytes})
        return invalid if fits(invalid) else minimal

    compact = _pack_json_bytes(doc)
    if fits(compact):
        return compact

    if isinstance(doc, dict):
        working = dict(doc)
        if isinstance(working.get('events'), list) and working['events']:
            events = working['events']
            empty_candidate = _pack_json_bytes(dict(working, events=[], truncated_events=len(events)))
            if fits(empty_candidate):
                lo, hi = 0, len(events)
                best = empty_candidate
                while lo <= hi:
                    mid = (lo + hi) // 2
                    kept_events = events[-mid:] if mid > 0 else []
                    candidate = _pack_json_bytes(dict(working, events=kept_events, truncated_events=len(events) - mid))
                    if fits(candidate):
                        best = candidate
                        lo = mid + 1
                    else:
                        hi = mid - 1
                return best
            working = dict(working, events=[], truncated_events=len(events))

        omitted_keys = []
        removable = [k for k in working if k not in _ESSENTIAL_JSON_KEYS]
        removable.sort(key=lambda key: len(_pack_json_bytes(working[key])), reverse=True)
        for key in removable:
            working.pop(key, None)
            omitted_keys.append(key)
            candidate_doc = dict(working, truncated=True, omitted_keys=omitted_keys)
            candidate = _pack_json_bytes(candidate_doc)
            if fits(candidate):
                return candidate

        summary = _pack_json_bytes({'truncated': True, 'original_bytes': original_bytes, 'omitted_keys': omitted_keys})
        return summary if fits(summary) else minimal

    if isinstance(doc, list):
        empty_list = _pack_json_bytes([{'truncated': True, 'omitted_items': len(doc)}])
        if not fits(empty_list):
            return b'[{"truncated":true}]' if fits(b'[{"truncated":true}]') else bare_marker
        lo, hi = 0, len(doc)
        best = empty_list
        while lo <= hi:
            mid = (lo + hi) // 2
            marker = {'truncated': True, 'omitted_items': len(doc) - mid}
            candidate = _pack_json_bytes([marker, *doc[-mid:]] if mid > 0 else [marker])
            if fits(candidate):
                best = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    return minimal


def _trim_jsonl_bytes(data: bytes, target_compressed: int, *, compresslevel: int) -> bytes:
    original_bytes = len(data)
    bare_marker = b'{"truncated":true}\n'
    if target_compressed <= 0:
        return bare_marker

    lines = [line + b'\n' for line in data.splitlines() if line.strip()]
    if not lines:
        return b''

    def fits(payload: bytes) -> bool:
        return _compressed_size(payload, compressible=True, compresslevel=compresslevel) <= target_compressed

    full_payload = b''.join(lines)
    if fits(full_payload):
        return full_payload

    def build_jsonl(keep_count: int) -> bytes:
        if keep_count >= len(lines):
            return full_payload
        head_count = keep_count // 5
        tail_count = keep_count - head_count
        head = b''.join(lines[:head_count])
        tail = b''.join(lines[len(lines) - tail_count:]) if tail_count else b''
        omitted_lines = len(lines) - keep_count
        omitted_bytes = max(0, original_bytes - len(head) - len(tail))
        notice = _pack_json_bytes({
            'truncated': True,
            'omitted_lines': omitted_lines,
            'omitted_bytes': omitted_bytes,
        }) + b'\n'
        return head + notice + tail

    zero_payload = build_jsonl(0)
    if not fits(zero_payload):
        return bare_marker

    lo, hi = 0, len(lines)
    best = zero_payload
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = build_jsonl(mid)
        if fits(candidate):
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _csv_row_bytes(fields: list[str]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf, lineterminator='\n').writerow(fields)
    return buf.getvalue().encode('utf-8')


def _trim_plain_text_bytes(arcname: str, data: bytes, target_compressed: int, *, compresslevel: int) -> bytes:
    original_bytes = len(data)
    is_csv = arcname.lower().endswith('.csv')
    text_lines = data.decode('utf-8', errors='replace').splitlines(keepends=True)
    lines = [line.encode('utf-8') for line in text_lines]
    col_count = 0
    if is_csv and text_lines:
        try:
            header_row = next(csv.reader([text_lines[0]]), [])
            col_count = len(header_row)
        except csv.Error:
            col_count = 0

    def csv_marker(detail: str | None = None) -> bytes:
        if col_count <= 1:
            label = f'[truncated {detail}]' if detail else '[truncated]'
            return _csv_row_bytes([label])
        if detail:
            return _csv_row_bytes(['[truncated]', detail, *([''] * (col_count - 2))])
        return _csv_row_bytes(['[truncated]', *([''] * (col_count - 1))])

    bare_marker = csv_marker() if is_csv and col_count else b'[truncated]\n'
    if target_compressed <= 0:
        return bare_marker

    if not lines:
        return b''

    def fits(payload: bytes) -> bool:
        return _compressed_size(payload, compressible=True, compresslevel=compresslevel) <= target_compressed

    full_payload = b''.join(lines)
    if fits(full_payload):
        return full_payload

    preserve_header = is_csv and len(lines) > 1

    def build_text(keep_count: int) -> bytes:
        if keep_count >= len(lines):
            return full_payload
        if preserve_header:
            head_count = max(1, keep_count // 5)
            tail_count = max(0, keep_count - head_count)
        else:
            head_count = keep_count // 5
            tail_count = keep_count - head_count
        head = b''.join(lines[:head_count])
        tail = b''.join(lines[len(lines) - tail_count:]) if tail_count else b''
        omitted_lines = max(0, len(lines) - head_count - tail_count)
        omitted_bytes = max(0, original_bytes - len(head) - len(tail))
        if is_csv and col_count:
            notice = csv_marker(f'omitted_lines={omitted_lines};omitted_bytes={omitted_bytes}')
        else:
            notice = f'... [truncated {omitted_lines} lines / {omitted_bytes} bytes to fit 25 MB GitHub Issue limit] ...\n'.encode('utf-8')
        if head and not head.endswith(b'\n'):
            notice = b'\n' + notice
        return head + notice + tail

    min_keep = 1 if preserve_header else 0
    zero_payload = build_text(min_keep)
    if not fits(zero_payload):
        if preserve_header:
            header_only = lines[0] + (b'' if lines[0].endswith(b'\n') else b'\n') + bare_marker
            if fits(header_only):
                return header_only
        return bare_marker

    lo, hi = min_keep, len(lines)
    best = zero_payload
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = build_text(mid)
        if fits(candidate):
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _trim_text_bytes(arcname: str, data: bytes, target_compressed: int, *, compresslevel: int) -> tuple[bytes, dict]:
    original_bytes = len(data)
    lower = arcname.lower()
    if lower.endswith('.jsonl'):
        best = _trim_jsonl_bytes(data, target_compressed, compresslevel=compresslevel)
    elif lower.endswith('.json'):
        best = _trim_json_bytes(data, target_compressed, compresslevel=compresslevel)
    else:
        best = _trim_plain_text_bytes(arcname, data, target_compressed, compresslevel=compresslevel)
    return best, {
        'original_bytes': original_bytes,
        'retained_bytes': len(best),
        'omitted_bytes': max(0, original_bytes - len(best)),
    }


def build_bounded_diagnostic_zip(
    output_path: Path,
    entries,
    *,
    limit: int = GITHUB_ISSUE_ARCHIVE_LIMIT,
    compresslevel: int = 1,
    finalize_manifest=None,
    zip_factory=None,
) -> PackResult:
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output.with_suffix('.zip.tmp')
    opener = zip_factory or (lambda path: diagnostic_zip(path, compresslevel=compresslevel))

    unique_entries = []
    seen = set()
    for entry in entries:
        if entry.arcname in seen:
            continue
        if isinstance(entry.source, Path) and not entry.source.is_file():
            continue
        seen.add(entry.arcname)
        unique_entries.append(entry)

    core_entries = [e for e in unique_entries if e.tier == 0]
    media_entries = [e for e in unique_entries if e.tier > 0]
    media_priority = sorted(media_entries, key=lambda e: (e.tier, -e.order, e.arcname))

    truncated_text = {}
    override_core = {}
    manifest_reserve = min(24_576, max(1024, limit // 8)) if finalize_manifest is not None else 0

    def assemble(selected_media, *, core_overrides, extra_entries):
        with opener(temp_path) as archive:
            for entry in core_entries:
                _write_entry(archive, entry, compresslevel=compresslevel, override_bytes=core_overrides.get(entry.arcname))
            for entry in selected_media:
                _write_entry(archive, entry, compresslevel=compresslevel)
            for entry in extra_entries:
                _write_entry(archive, entry, compresslevel=compresslevel)
        return temp_path.stat().st_size

    try:
        with opener(temp_path) as archive:
            for entry in core_entries:
                _write_entry(archive, entry, compresslevel=compresslevel)
            core_infos = list(archive.infolist())
            core_used = sum(info.compress_size + _entry_overhead(info.filename) for info in core_infos) + 256

            if core_used + manifest_reserve <= limit:
                media_budget = limit - core_used - manifest_reserve
                kept_set = set()
                kept_priority = []
                used_media = 0
                for entry in media_priority:
                    cost = _entry_size(entry) + _entry_overhead(entry.arcname)
                    if used_media + cost <= media_budget:
                        kept_priority.append(entry)
                        kept_set.add(entry.arcname)
                        used_media += cost

                extra_entries = []
                if finalize_manifest is not None:
                    while True:
                        kept_names = tuple(e.arcname for e in media_entries if e.arcname in kept_set)
                        evicted_names = tuple(e.arcname for e in media_entries if e.arcname not in kept_set)
                        extra_entries = list(finalize_manifest(kept_names, evicted_names, truncated_text))
                        extra_cost = sum(
                            _compressed_size(_entry_bytes(e), compressible=_entry_compressible(e), compresslevel=compresslevel)
                            + _entry_overhead(e.arcname)
                            for e in extra_entries
                        )
                        if core_used + used_media + extra_cost <= limit or not kept_priority:
                            break
                        dropped = kept_priority.pop()
                        kept_set.remove(dropped.arcname)
                        used_media -= _entry_size(dropped) + _entry_overhead(dropped.arcname)

                for entry in media_entries:
                    if entry.arcname in kept_set:
                        _write_entry(archive, entry, compresslevel=compresslevel)
                for entry in extra_entries:
                    _write_entry(archive, entry, compresslevel=compresslevel)
                selected_media = [e for e in media_entries if e.arcname in kept_set]
            else:
                kept_priority = []
                kept_set = set()
                selected_media = []
                extra_entries = []

        actual_size = temp_path.stat().st_size

        if core_used + manifest_reserve > limit:
            fixed_core = [e for e in core_entries if not e.trimmable_text]
            trim_core = [e for e in core_entries if e.trimmable_text]
            fixed_cost = sum(
                _compressed_size(_entry_bytes(e), compressible=_entry_compressible(e), compresslevel=compresslevel)
                + _entry_overhead(e.arcname)
                for e in fixed_core
            ) + 256
            extra_entries = (
                list(finalize_manifest((), tuple(e.arcname for e in media_entries), truncated_text))
                if finalize_manifest is not None
                else []
            )
            extra_cost = sum(
                _compressed_size(_entry_bytes(e), compressible=_entry_compressible(e), compresslevel=compresslevel)
                + _entry_overhead(e.arcname)
                for e in extra_entries
            )
            available = max(64, limit - fixed_cost - extra_cost - 256)
            per_entry_overhead = sum(_entry_overhead(e.arcname) for e in trim_core)
            remaining = max(64, available - per_entry_overhead)
            if trim_core:
                raw_sizes = [max(1, _entry_size(e)) for e in trim_core]
                total_raw = sum(raw_sizes)
                for entry, raw_size in zip(trim_core, raw_sizes):
                    share = max(64, int(remaining * raw_size / total_raw))
                    trimmed, stats = _trim_text_bytes(
                        entry.arcname, _entry_bytes(entry), share, compresslevel=compresslevel
                    )
                    override_core[entry.arcname] = trimmed
                    truncated_text[entry.arcname] = stats
            if finalize_manifest is not None:
                extra_entries = list(finalize_manifest((), tuple(e.arcname for e in media_entries), truncated_text))
            actual_size = assemble([], core_overrides=override_core, extra_entries=extra_entries)

        while actual_size > limit and kept_priority:
            dropped = kept_priority.pop()
            kept_set.remove(dropped.arcname)
            selected_media = [e for e in media_entries if e.arcname in kept_set]
            if finalize_manifest is not None:
                kept_names = tuple(e.arcname for e in selected_media)
                evicted_names = tuple(e.arcname for e in media_entries if e.arcname not in kept_set)
                extra_entries = list(finalize_manifest(kept_names, evicted_names, truncated_text))
            actual_size = assemble(selected_media, core_overrides=override_core, extra_entries=extra_entries)

        if actual_size > limit:
            trim_core = [e for e in core_entries if e.trimmable_text]
            if trim_core:
                overshoot = actual_size - limit + 256
                for entry in trim_core:
                    original_raw = _entry_bytes(entry)
                    current = override_core.get(entry.arcname, original_raw)
                    cur_comp = _compressed_size(current, compressible=True, compresslevel=compresslevel)
                    target = max(32, cur_comp - overshoot)
                    trimmed, stats = _trim_text_bytes(entry.arcname, original_raw, target, compresslevel=compresslevel)
                    override_core[entry.arcname] = trimmed
                    truncated_text[entry.arcname] = stats
                if finalize_manifest is not None:
                    extra_entries = list(finalize_manifest((), tuple(e.arcname for e in media_entries), truncated_text))
                actual_size = assemble([], core_overrides=override_core, extra_entries=extra_entries)

        if actual_size > limit:
            raise RuntimeError(f'Diagnostic ZIP size {actual_size} exceeds limit {limit}')

        verify_zip(temp_path)
        temp_path.replace(output)
        kept_names = tuple(e.arcname for e in selected_media)
        evicted_names = tuple(e.arcname for e in media_entries if e.arcname not in kept_set)
        return PackResult(
            archive=output,
            size_bytes=actual_size,
            kept=kept_names,
            evicted=evicted_names,
            truncated_text=dict(truncated_text),
        )
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
