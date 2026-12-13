from __future__ import annotations

from collections import deque
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import time
import zipfile

import cv2
import numpy as np

from holodori.diagnostic_io import diagnostic_zip, encode_jpeg, lower_thread_priority, scrub_user_paths, verify_zip
from holodori.storage import write_bytes, write_json

from board_model import MODEL_FILENAME, hat_box, model_sha256, warmup_board_model
from solver import BLUE, KING, NAMES, ORANGE, Position, moves, recommend, square, terminal, warmup_native_search
import vision


SHORT_NAMES = ("Empty", "King", "Whal", "Dolp", "Turt", "Gold")
MAX_SESSIONS = 30
MAX_SNAPSHOTS_PER_SESSION = 40
RING_BUFFER_SIZE = 6
LOW_CONF_THRESHOLD = 0.92
LOW_MARGIN_THRESHOLD = 0.70

_ASCII_ERROR_MAP = (
    ("等待對方完成落子", "waiting_opponent_move"),
    ("等待对方完成落子", "waiting_opponent_move"),
    ("等待我方回合", "waiting_blue_turn"),
    ("等待提示移開後排棋帽", "warning_banner_obscuring_back_row"),
    ("尚未確認藍方回合與單人棋盤。", "board_not_ready"),
    ("棋盤上應有雙方各一枚隊長", "missing_king"),
    ("尚未確認棋盤的浮台排數", "unknown_board_rows"),
    ("尚未確認這個棋盤的浮台位置", "unknown_board_layout"),
    ("棋盤排數已變化", "board_rows_changed"),
    ("無法使用棋盤辨識模型", "board_model_unavailable"),
    ("未收到有效的棋盤畫面", "invalid_frame_shape"),
    ("暫時無法從棋帽確認唯一的合法局面", "ambiguous_legal_reply"),
    ("預期狀態為空", "reserve_mismatch"),
    ("求解期间棋盘已变化", "board_changed_during_solve"),
    ("正在重新讀取棋盤", "rereading_board"),
    ("尚未確認重新讀取的棋盤", "unconfirmed_reread_board"),
    ("尚未確認候補棋子", "unconfirmed_reserves"),
    ("等待新的棋盤畫面", "waiting_fresh_frame"),
)
_ASCII_TOKEN_MAP = (
    ("→", "->"),
    ("×", "x"),
    ("部署", "Drop "),
    ("队长", "King"),
    ("隊長", "King"),
    ("鲸鱼", "Whale"),
    ("鯨魚", "Whale"),
    ("海豚", "Dolphin"),
    ("绿龟", "Turtle"),
    ("綠龜", "Turtle"),
    ("金龟", "Gold"),
    ("金龜", "Gold"),
)
_UNCONFIRMED_HAT_RE = re.compile(r"尚未確認\s*([A-D][1-4])\s*的棋帽")


def ascii_label(text: str) -> str:
    if not text:
        return ""
    out = _UNCONFIRMED_HAT_RE.sub(r"unconfirmed_hat(\1)", str(text))
    for src, dst in _ASCII_ERROR_MAP:
        if src in out:
            out = out.replace(src, dst)
    for src, dst in _ASCII_TOKEN_MAP:
        if src in out:
            out = out.replace(src, dst)
    return out.encode("ascii", errors="replace").decode("ascii")


def diagnostics_root() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.cwd())))
    return base / "Holodori-Auto" / "puka_puka" / "diagnostics"


def piece_ascii(code: int | None) -> str:
    if code is None:
        return "????"
    if code == 0:
        return "---"
    return ("+" if code > 0 else "-") + SHORT_NAMES[abs(code)]


_ZH_TW_NAMES = ("", "隊長", "鯨魚", "海豚", "綠龜", "金龜")


def piece_zh(code: int | None) -> str:
    if code is None:
        return "?"
    if code == 0:
        return "空"
    return ("藍" if code > 0 else "橘") + _ZH_TW_NAMES[abs(code)]


def format_board_grid(board, rows: int, *, lang: str = "zh-TW") -> str:
    fmt = piece_zh if lang == "zh-TW" else piece_ascii
    lines = []
    for r in range(rows):
        cells = [f"{square(r * 4 + c)}:{fmt(board[r * 4 + c])}" for c in range(4)]
        lines.append("  ".join(cells))
    return " | ".join(lines)


def render_board_overlay(
    frame: np.ndarray,
    inspection: dict,
    *,
    title: str = "",
    move_label: str = "",
    candidates: list[dict] | None = None,
) -> np.ndarray:
    canvas = frame.copy()
    rows = inspection.get("rows")
    summary = inspection.get("summary")
    hands = inspection.get("hands") or [[], []]

    bar_h = 66
    bar = canvas[:bar_h]
    dark_bar = np.full_like(bar, (18, 22, 28))
    cv2.addWeighted(dark_bar, 0.78, bar, 0.22, 0, bar)

    status_parts = []
    if title:
        status_parts.append(title)
    if rows:
        status_parts.append(f"{rows}x4")
    status_parts.append(f"scene={inspection.get('scene') or 'none'}")
    status_parts.append(f"ready={int(bool(inspection.get('ready')))}")
    if inspection.get("latency_ms") is not None:
        status_parts.append(f"{inspection['latency_ms']:.1f}ms")
    if summary:
        status_parts.append(f"minP={summary['min_prob']:.4f}({summary['worst_square']})")
        status_parts.append(f"minM={summary['min_margin']:.4f}")
    if inspection.get("full_inventory") is not None:
        status_parts.append(f"inv={'OK' if inspection['full_inventory'] else 'BAD'}")
    if move_label:
        status_parts.append(f"move={ascii_label(move_label)}")
    safe_line1 = ascii_label(" | ".join(status_parts))
    cv2.putText(canvas, safe_line1, (16, 26),
                cv2.FONT_HERSHEY_SIMPLEX, 0.62, (240, 246, 252), 2, cv2.LINE_AA)

    blue_h = ",".join(SHORT_NAMES[p] for p in hands[0]) or "-"
    orange_h = ",".join(SHORT_NAMES[p] for p in hands[1]) or "-"
    line2 = f"Hands: Blue=[{blue_h}]  Orange=[{orange_h}]"
    if inspection.get("error"):
        line2 += f"  |  ERR: {ascii_label(inspection['error'])}"
    elif candidates:
        cand_txt = "  ".join(f"#{i+1} ll={c['ll']:.2f}(c={c['contradictions']})" for i, c in enumerate(candidates[:3]))
        line2 += f"  |  Candidates: {cand_txt}"
    safe_line2 = ascii_label(line2)
    cv2.putText(canvas, safe_line2, (16, 54),
                cv2.FONT_HERSHEY_SIMPLEX, 0.56, (180, 215, 255), 1, cv2.LINE_AA)

    if rows in (3, 4) and summary and summary.get("tiles"):
        quads = vision.board_quads(rows, False)
        worst_idx = summary.get("worst_index", -1)
        for tile_info in summary["tiles"]:
            idx = tile_info["index"]
            p1 = tile_info["prob"]
            margin = tile_info["margin"]
            piece = tile_info["piece"]
            top2_piece = tile_info["top2_piece"]
            top2_prob = tile_info["top2_prob"]

            if p1 >= 0.95 and margin >= 0.80:
                color = (60, 215, 95)
            elif p1 >= 0.85 and margin >= 0.55:
                color = (0, 200, 255)
            else:
                color = (60, 70, 255)

            quad = np.array(quads[idx], dtype=np.int32).reshape((-1, 1, 2))
            thickness = 4 if idx == worst_idx and p1 < 0.95 else 2
            cv2.polylines(canvas, [quad], True, color, thickness, cv2.LINE_AA)

            if p1 < 0.95 or margin < 0.80:
                px, _ = vision.point(idx, rows=rows)
                x0, y0, x1, y1 = hat_box(idx, rows, px)
                cv2.rectangle(canvas, (x0, y0), (x1, y1), color, 2, cv2.LINE_AA)

            cx, cy = vision.point(idx, rows=rows)
            label1 = f"{tile_info['square']} {piece_ascii(piece)} {p1 * 100:.1f}%"
            show_top2 = top2_prob >= 0.02
            box_w = 186
            box_h = 42 if show_top2 else 24
            bx0 = max(4, min(canvas.shape[1] - box_w - 4, cx - box_w // 2))
            by0 = max(bar_h + 4, min(canvas.shape[0] - box_h - 4, cy - box_h // 2))

            patch = canvas[by0:by0 + box_h, bx0:bx0 + box_w]
            dark = np.full_like(patch, (16, 20, 26))
            cv2.addWeighted(dark, 0.72, patch, 0.28, 0, patch)
            cv2.rectangle(canvas, (bx0, by0), (bx0 + box_w, by0 + box_h), color, 1, cv2.LINE_AA)
            cv2.putText(canvas, label1, (bx0 + 6, by0 + 17),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.50, color, 1, cv2.LINE_AA)
            if show_top2:
                label2 = f"2nd:{piece_ascii(top2_piece)} {top2_prob * 100:.1f}% m={margin:.2f}"
                cv2.putText(canvas, label2, (bx0 + 6, by0 + 35),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.44, (220, 226, 234), 1, cv2.LINE_AA)
    return canvas


def _prune_old_sessions(root: Path, keep: int = MAX_SESSIONS) -> None:
    if not root.is_dir():
        return
    entries = sorted(
        (p for p in root.iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in entries[keep:]:
        shutil.rmtree(stale, ignore_errors=True)


def _serializable_inspection(inspection: dict) -> dict:
    clean = {}
    for key, value in inspection.items():
        if key in ("probs", "position"):
            continue
        clean[key] = value
    return clean


def _reuse_inspection(extra: dict | None, rows: int | None) -> dict | None:
    if not isinstance(extra, dict):
        return None
    summary = extra.get("summary")
    if not isinstance(summary, dict) or not summary.get("tiles"):
        return None
    return {
        "rows": extra.get("rows") or rows,
        "scene": extra.get("scene") or "board",
        "ready": extra.get("ready", True),
        "latency_ms": extra.get("latency_ms"),
        "hands": extra.get("hands") or [[], []],
        "full_inventory": extra.get("full_inventory"),
        "error": extra.get("error"),
        "summary": summary,
    }


class RaftDiagnosticsRecorder:

    def __init__(self, base: Path | None = None, *, label: str = "session", async_snapshots: bool = False):
        self.root = (base or diagnostics_root()).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        _prune_old_sessions(self.root)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        self.directory = self.root / f"{label}-{stamp}"
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._ring: deque[tuple[float, np.ndarray]] = deque(maxlen=RING_BUFFER_SIZE)
        self._last_ring_ts = 0.0
        self._last_snapshot_by_reason: dict[str, float] = {}
        self._last_reply_key: tuple | None = None
        self._last_reply_ts = -1e9
        self.snapshot_count = 0
        self.event_count = 0
        self.latencies_ms: list[float] = []
        self.anomalies: list[dict] = []
        self.started_at = time.monotonic()
        self._events_path = self.directory / "events.jsonl"
        self._event_buffer: list[str] = []
        self._last_events_flush = self.started_at
        self._closed = False
        self._jobs: queue.Queue | None = None
        self._worker: threading.Thread | None = None
        if async_snapshots:
            self._jobs = queue.Queue(maxsize=8)
            self._worker = threading.Thread(target=self._work, name="puka-diagnostics", daemon=True)
            self._worker.start()
        self.manifest = {
            "component": "puka_puka",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "model_file": MODEL_FILENAME,
            "model_sha256": model_sha256(),
        }
        write_json(self.directory / "manifest.json", self.manifest, indent=2, newline=True)

    def _work(self) -> None:
        lower_thread_priority()
        while True:
            job = self._jobs.get()
            try:
                if job is None:
                    return
                self._write_snapshot(*job)
            except Exception:
                pass
            finally:
                self._jobs.task_done()

    def observe_frame(self, frame: np.ndarray, timestamp: float | None = None) -> None:
        if not isinstance(frame, np.ndarray) or frame.ndim != 3:
            return
        now = time.monotonic() if timestamp is None else float(timestamp)
        with self._lock:
            if now - self._last_ring_ts < 0.22:
                return
            self._ring.append((now, frame))
            self._last_ring_ts = now

    def _flush_events_locked(self) -> None:
        if not self._event_buffer:
            return
        payload = "".join(self._event_buffer)
        self._event_buffer.clear()
        with self._events_path.open("a", encoding="utf-8") as stream:
            stream.write(payload)
        self._last_events_flush = time.monotonic()

    def event(self, kind: str, **payload) -> None:
        now = time.monotonic()
        if isinstance(payload.get("latency_ms"), (int, float)):
            self.latencies_ms.append(float(payload["latency_ms"]))
        if kind == "reply_matched":
            min_prob = payload.get("min_prob")
            key = (payload.get("rows"), payload.get("move"))
            with self._lock:
                is_dup = (
                    key == self._last_reply_key
                    and (now - self._last_reply_ts) < 0.40
                    and (min_prob is None or min_prob >= LOW_CONF_THRESHOLD)
                )
                self._last_reply_key = key
                self._last_reply_ts = now
            if is_dup:
                return
        else:
            with self._lock:
                self._last_reply_key = None
        record = {
            "t": round(now - self.started_at, 3),
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "kind": kind,
            **payload,
        }
        line = json.dumps(
            scrub_user_paths(record, root=self.directory, match_windows_users=True),
            ensure_ascii=False,
        )
        with self._lock:
            self.event_count += 1
            self._event_buffer.append(line + "\n")
            if len(self._event_buffer) >= 32 or now - self._last_events_flush >= 1.0:
                self._flush_events_locked()

    def maybe_capture_low_confidence(
        self,
        reason: str,
        frame: np.ndarray,
        report: dict,
        *,
        rows: int | None = None,
        move_label: str = "",
    ) -> Path | None:
        summary = report.get("summary")
        if not summary:
            return None
        low_conf = summary["min_prob"] < LOW_CONF_THRESHOLD
        low_margin = summary["min_margin"] < LOW_MARGIN_THRESHOLD
        bad_inv = report.get("full_inventory") is False
        if not (low_conf or low_margin or bad_inv):
            return None
        tag = reason
        if bad_inv:
            tag += "_badinv"
        elif low_conf:
            tag += "_lowconf"
        else:
            tag += "_lowmargin"
        return self.save_snapshot(tag, frame, rows=rows, extra=report, move_label=move_label, cooldown=2.5)

    def _write_snapshot(
        self,
        snap_dir: Path,
        snap_index: int,
        reason: str,
        frame: np.ndarray | None,
        rows: int | None,
        extra: dict | None,
        move_label: str,
        history: list[tuple[float, np.ndarray]],
        now: float,
    ) -> None:
        snap_dir.mkdir(parents=True, exist_ok=True)
        inspection = None
        if isinstance(frame, np.ndarray) and frame.shape == (vision.HEIGHT, vision.WIDTH, 3):
            ok, raw_jpg = encode_jpeg(frame, 92)
            if ok:
                write_bytes(snap_dir / "frame.jpg", raw_jpg.tobytes())
            inspection = _reuse_inspection(extra, rows)
            if inspection is None:
                inspection = vision.inspect_frame(frame, rows=rows)
            overlay = render_board_overlay(
                frame,
                inspection,
                title=f"#{snap_index:03d} {reason}",
                move_label=move_label,
                candidates=(extra or {}).get("top_candidates"),
            )
            ok2, ov_jpg = encode_jpeg(overlay, 90)
            if ok2:
                write_bytes(snap_dir / "overlay.jpg", ov_jpg.tobytes())

        for idx, (_ts, prev_item) in enumerate(history[-3:], 1):
            if isinstance(prev_item, bytes):
                write_bytes(snap_dir / f"prev-{idx}.jpg", prev_item)
            elif isinstance(prev_item, np.ndarray) and prev_item.ndim == 3:
                ok_prev, prev_jpg = encode_jpeg(prev_item, 82)
                if ok_prev:
                    write_bytes(snap_dir / f"prev-{idx}.jpg", prev_jpg.tobytes())

        details = {
            "snapshot": snap_index,
            "reason": reason,
            "elapsed_s": round(now - self.started_at, 3),
            "timestamp": datetime.now().isoformat(timespec="milliseconds"),
            "move_label": move_label,
            "inspection": _serializable_inspection(inspection) if inspection else None,
            "extra": scrub_user_paths(extra or {}, root=self.directory, match_windows_users=True),
        }
        write_json(snap_dir / "details.json", details, indent=2, newline=True)
        with self._lock:
            self.anomalies.append({
                "snapshot": snap_index,
                "folder": snap_dir.name,
                "reason": reason,
                "min_prob": (inspection or {}).get("summary", {}).get("min_prob") if inspection and inspection.get("summary") else None,
                "error": (inspection or {}).get("error") if inspection else None,
            })
        self.event("snapshot_saved", snapshot=snap_index, folder=snap_dir.name, reason=reason)

    def save_snapshot(
        self,
        reason: str,
        frame: np.ndarray | None,
        *,
        rows: int | None = None,
        extra: dict | None = None,
        move_label: str = "",
        cooldown: float = 1.5,
    ) -> Path | None:
        now = time.monotonic()
        with self._lock:
            if self._closed or self.snapshot_count >= MAX_SNAPSHOTS_PER_SESSION:
                return None
            last = self._last_snapshot_by_reason.get(reason, -1e9)
            if now - last < cooldown:
                return None
            self._last_snapshot_by_reason[reason] = now
            self.snapshot_count += 1
            snap_index = self.snapshot_count
            history = list(self._ring)

        safe_reason = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in reason)[:48]
        snap_dir = self.directory / f"snap-{snap_index:03d}-{safe_reason}"
        job = (snap_dir, snap_index, reason, frame, rows, extra, move_label, history, now)
        if self._worker is not None and self._jobs is not None:
            try:
                self._jobs.put_nowait(job)
            except queue.Full:
                return None
            return snap_dir
        self._write_snapshot(*job)
        return snap_dir

    def finalize(self, *, status: str = "completed", error: str | None = None) -> Path:
        with self._lock:
            self._closed = True
        if self._worker is not None and self._jobs is not None:
            self._jobs.put(None)
            self._jobs.join()
            self._worker.join(timeout=15)
        with self._lock:
            self._flush_events_locked()
        summary = {
            **self.manifest,
            "status": status,
            "error": error,
            "duration_s": round(time.monotonic() - self.started_at, 2),
            "events": self.event_count,
            "snapshots": self.snapshot_count,
            "latency_ms": {
                "count": len(self.latencies_ms),
                "median": round(float(np.median(self.latencies_ms)), 2) if self.latencies_ms else None,
                "p95": round(float(np.percentile(self.latencies_ms, 95)), 2) if self.latencies_ms else None,
                "max": round(float(np.max(self.latencies_ms)), 2) if self.latencies_ms else None,
            },
            "anomalies": self.anomalies,
        }
        write_json(self.directory / "summary.json", summary, indent=2, newline=True)
        archive_path = self.directory / "diagnostics.zip"
        with diagnostic_zip(archive_path) as bundle:
            for item in sorted(self.directory.rglob("*")):
                if item.is_file() and item != archive_path:
                    bundle.write(
                        item,
                        item.relative_to(self.directory).as_posix(),
                        compress_type=zipfile.ZIP_STORED if item.suffix.lower() == ".jpg" else zipfile.ZIP_DEFLATED,
                    )
        verify_zip(archive_path)
        return archive_path


def capture_and_inspect_live(
    stop_requested=lambda: False,
    *,
    base: Path | None = None,
    save_files: bool = False,
) -> dict:
    from win_window import GameWindow

    warmup_board_model()
    warmup_native_search()
    with closing(GameWindow(stop_requested)) as game:
        frame = game.capture()

    inspection = vision.inspect_frame(frame)
    move_label = ""
    move_info = None
    pos = inspection.get("position")
    if isinstance(pos, Position) and terminal(pos) is None and any(moves(pos)):
        outcome, depth, choices, source = recommend(pos, (), seconds=1.5, online=False)
        if choices:
            move_label = choices[0].label()
            move_info = {"move": move_label, "outcome": outcome, "depth": depth, "source": source}

    if not save_files:
        return {
            "directory": None,
            "overlay": None,
            "inspection": inspection,
            "recommendation": move_info,
            "saved": False,
        }

    root = (base or diagnostics_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    _prune_old_sessions(root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    out_dir = root / f"inspect-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    ok, raw_jpg = encode_jpeg(frame, 95)
    if ok:
        write_bytes(out_dir / "frame.jpg", raw_jpg.tobytes())
    overlay = render_board_overlay(frame, inspection, title="Live Inspect", move_label=move_label)
    ok2, ov_jpg = encode_jpeg(overlay, 92)
    if ok2:
        write_bytes(out_dir / "overlay.jpg", ov_jpg.tobytes())

    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "model_file": MODEL_FILENAME,
        "model_sha256": model_sha256(),
        "inspection": _serializable_inspection(inspection),
        "recommendation": move_info,
    }
    write_json(out_dir / "details.json", report, indent=2, newline=True)
    return {
        "directory": out_dir,
        "overlay": out_dir / "overlay.jpg",
        "inspection": inspection,
        "recommendation": move_info,
        "saved": True,
    }
