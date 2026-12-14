import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import zipfile
import zlib

import cv2

from holodori import __version__ as APP_VERSION

GITHUB_ISSUE_ARCHIVE_LIMIT = 25_000_000
DIAGNOSTIC_MODES = ('fishing', 'jump_rope', 'cooking', 'puka_puka')
MAX_ARCHIVES_PER_MODE = 30
STAGING_PREFIX = '.staging-'

_USER_PATH_PATTERN = re.compile(r'(?i)[a-z]:[\\/]Users[\\/][^\\/\s"\']+')
_THREAD_PRIORITY_BELOW_NORMAL = -1
_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
_DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
_DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11
_INCOMPRESSIBLE_SUFFIXES = ('.jpg', '.jpeg', '.webp', '.zip')


class _LUID(ctypes.Structure):
    _fields_ = [('LowPart', wintypes.DWORD), ('HighPart', wintypes.LONG)]


class _Rational(ctypes.Structure):
    _fields_ = [('Numerator', wintypes.UINT), ('Denominator', wintypes.UINT)]


class _PathSourceInfo(ctypes.Structure):
    _fields_ = [
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
        ('modeInfoIdx', wintypes.UINT),
        ('statusFlags', wintypes.UINT),
    ]


class _PathTargetInfo(ctypes.Structure):
    _fields_ = [
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
        ('modeInfoIdx', wintypes.UINT),
        ('outputTechnology', wintypes.UINT),
        ('rotation', wintypes.UINT),
        ('scaling', wintypes.UINT),
        ('refreshRate', _Rational),
        ('scanLineOrdering', wintypes.UINT),
        ('targetAvailable', wintypes.BOOL),
        ('statusFlags', wintypes.UINT),
    ]


class _PathInfo(ctypes.Structure):
    _fields_ = [
        ('sourceInfo', _PathSourceInfo),
        ('targetInfo', _PathTargetInfo),
        ('flags', wintypes.UINT),
    ]


class _ModeInfo(ctypes.Structure):
    _fields_ = [
        ('infoType', wintypes.UINT),
        ('id', wintypes.UINT),
        ('adapterId', _LUID),
        ('raw', ctypes.c_byte * 48),
    ]


class _DeviceInfoHeader(ctypes.Structure):
    _fields_ = [
        ('type', wintypes.UINT),
        ('size', wintypes.UINT),
        ('adapterId', _LUID),
        ('id', wintypes.UINT),
    ]


class _SourceDeviceName(ctypes.Structure):
    _fields_ = [
        ('header', _DeviceInfoHeader),
        ('viewGdiDeviceName', wintypes.WCHAR * 32),
    ]


class _AdvancedColorInfo(ctypes.Structure):
    _fields_ = [
        ('header', _DeviceInfoHeader),
        ('value', wintypes.UINT),
        ('colorEncoding', wintypes.UINT),
        ('bitsPerColorChannel', wintypes.UINT),
    ]


class _SdrWhiteLevel(ctypes.Structure):
    _fields_ = [
        ('header', _DeviceInfoHeader),
        ('SDRWhiteLevel', wintypes.ULONG),
    ]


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


def prune_old_archives(directory: Path, *, keep: int = MAX_ARCHIVES_PER_MODE) -> int:
    root = Path(directory)
    if not root.is_dir() or keep < 0:
        return 0
    archives = sorted(
        (p for p in root.iterdir() if p.is_file() and p.suffix.lower() == '.zip'),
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
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        num_paths = wintypes.UINT()
        num_modes = wintypes.UINT()
        if user32.GetDisplayConfigBufferSizes(
            _QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        ) == 0 and num_paths.value:
            paths = (_PathInfo * num_paths.value)()
            modes = (_ModeInfo * max(1, num_modes.value))()
            if user32.QueryDisplayConfig(
                _QDC_ONLY_ACTIVE_PATHS,
                ctypes.byref(num_paths),
                paths,
                ctypes.byref(num_modes),
                modes,
                None,
            ) == 0:
                for index in range(num_paths.value):
                    path = paths[index]
                    source_name = _SourceDeviceName()
                    source_name.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
                    source_name.header.size = ctypes.sizeof(source_name)
                    source_name.header.adapterId = path.sourceInfo.adapterId
                    source_name.header.id = path.sourceInfo.id
                    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(source_name)) != 0:
                        continue
                    device = source_name.viewGdiDeviceName
                    entry = monitors.setdefault(device, {'device': device})
                    color = _AdvancedColorInfo()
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
                    white = _SdrWhiteLevel()
                    white.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
                    white.header.size = ctypes.sizeof(white)
                    white.header.adapterId = path.targetInfo.adapterId
                    white.header.id = path.targetInfo.id
                    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(white)) == 0 and white.SDRWhiteLevel > 0:
                        entry['sdr_white_scale'] = round(max(0.1, white.SDRWhiteLevel / 1000.0), 4)
    except Exception:
        pass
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


def _trim_text_bytes(arcname: str, data: bytes, target_compressed: int, *, compresslevel: int) -> tuple[bytes, dict]:
    original_bytes = len(data)
    if target_compressed <= 256:
        marker = b'{"truncated":true}\n' if arcname.endswith('.jsonl') else b'{"truncated":true}' if arcname.endswith('.json') else b'[truncated]\n'
        return marker, {'original_bytes': original_bytes, 'retained_bytes': len(marker), 'omitted_bytes': max(0, original_bytes - len(marker))}
    if arcname.endswith('.json'):
        try:
            doc = json.loads(data.decode('utf-8'))
            if isinstance(doc, dict) and isinstance(doc.get('events'), list) and len(doc['events']) > 2:
                events = doc['events']
                tail_event = events[-1]
                lo, hi = 0, len(events) - 1
                best = None
                while lo <= hi:
                    mid = (lo + hi) // 2
                    kept_events = events[len(events) - 1 - mid:] if mid > 0 else [tail_event]
                    candidate_doc = dict(doc, events=kept_events, truncated_events=len(events) - len(kept_events))
                    candidate = json.dumps(candidate_doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                    if _compressed_size(candidate, compressible=True, compresslevel=compresslevel) <= target_compressed:
                        best = candidate
                        lo = mid + 1
                    else:
                        hi = mid - 1
                if best is not None:
                    return best, {
                        'original_bytes': original_bytes,
                        'retained_bytes': len(best),
                        'omitted_bytes': max(0, original_bytes - len(best)),
                    }
        except Exception:
            pass

    def make_slice(raw_budget: int) -> bytes:
        head_budget = max(0, raw_budget // 5)
        tail_budget = max(0, raw_budget - head_budget)
        head = data[:head_budget]
        tail = data[len(data) - tail_budget:] if tail_budget else b''
        if b'\n' in head:
            head = head[:head.rfind(b'\n') + 1]
        if b'\n' in tail:
            tail = tail[tail.find(b'\n') + 1:]
        omitted = max(0, original_bytes - len(head) - len(tail))
        if arcname.endswith('.jsonl'):
            notice = json.dumps({'truncated': True, 'omitted_bytes': omitted}, separators=(',', ':')).encode('utf-8') + b'\n'
        else:
            notice = f'\n... [truncated {omitted} bytes to fit 25 MB GitHub Issue limit] ...\n'.encode('utf-8')
        return head + notice + tail

    lo, hi = 0, original_bytes
    best = make_slice(0)
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = make_slice(mid)
        if _compressed_size(candidate, compressible=True, compresslevel=compresslevel) <= target_compressed:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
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
                evicted_priority = []
                used_media = 0
                for entry in media_priority:
                    cost = _entry_size(entry) + _entry_overhead(entry.arcname)
                    if used_media + cost <= media_budget:
                        kept_priority.append(entry)
                        kept_set.add(entry.arcname)
                        used_media += cost
                    else:
                        evicted_priority.append(entry)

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
                        evicted_priority.append(dropped)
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
            available = max(512, limit - fixed_cost - extra_cost - 512)
            per_entry_overhead = sum(_entry_overhead(e.arcname) for e in trim_core)
            remaining = max(256, available - per_entry_overhead)
            if trim_core:
                raw_sizes = [max(1, _entry_size(e)) for e in trim_core]
                total_raw = sum(raw_sizes)
                for entry, raw_size in zip(trim_core, raw_sizes):
                    share = max(256, int(remaining * raw_size / total_raw))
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
                overshoot = actual_size - limit + 1024
                for entry in trim_core:
                    current = override_core.get(entry.arcname, _entry_bytes(entry))
                    cur_comp = _compressed_size(current, compressible=True, compresslevel=compresslevel)
                    target = max(256, cur_comp - overshoot)
                    trimmed, stats = _trim_text_bytes(entry.arcname, current, target, compresslevel=compresslevel)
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
