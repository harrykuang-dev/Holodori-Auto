"""Offline Raft Chess vision analyzer for desktop videos, screenshots, and diagnostic folders.

Usage:
  python tools/analyze_raft_vision.py <video.mp4 | image.png | dir> [--out <report_dir>] [--step 0.5] [--crop X Y W H]

Outputs:
  - report.json: per-frame metrics, latency stats, flagged anomalies, and per-tile probabilities
  - report.html: self-contained visual browser report with annotated overlay thumbnails
  - overlays/*.jpg: annotated 1626x915 images for flagged/error/low-confidence frames
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "components" / "puka_puka"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(COMPONENT))

from holodori.diagnostic_io import encode_jpeg
from holodori.storage import read_image, write_bytes, write_json
from board_model import MODEL_FILENAME, model_sha256, warmup_board_model
from diagnostics import format_board_grid, piece_zh, render_board_overlay
from stages import classify_screen
import vision


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mkv", ".avi", ".mov", ".webm"}


def detect_client_box(frame: np.ndarray) -> tuple[int, int, int, int] | None:
    """Auto-detect the 16:9 hololive Dreams client rect inside a desktop capture."""
    h, w = frame.shape[:2]
    candidates = []
    if 1.76 <= w / h <= 1.80:
        candidates.append((0, 0, w, h))

    # Locate Windows title bar (light or dark) above a 16:9 client area.
    for is_light in (True, False):
        mask = (frame.min(axis=2) >= 235) if is_light else ((frame.max(axis=2) <= 45) & (frame.min(axis=2) >= 15))
        runs = []
        for y in range(0, min(h // 2, 400)):
            row = mask[y]
            if row.sum() < 800:
                continue
            dilated = cv2.dilate(row.astype(np.uint8)[None, :], np.ones((1, 81), np.uint8))[0]
            diff = np.diff(np.concatenate(([0], dilated, [0])))
            for s, e in zip(np.where(diff == 1)[0], np.where(diff == -1)[0]):
                s2, e2 = min(w - 1, int(s) + 40), max(0, int(e) - 40)
                if e2 - s2 >= 800:
                    runs.append((y, s2, e2))
        groups = []
        for y, s, e in runs:
            for g in groups:
                if abs(g[1] - s) <= 8 and abs(g[2] - e) <= 8 and y - g[0][-1] <= 3:
                    g[0].append(y)
                    g[1] = min(g[1], s)
                    g[2] = max(g[2], e)
                    break
            else:
                groups.append([[y], s, e])
        for ys, s, e in groups:
            if not (18 <= len(ys) <= 80):
                continue
            mid = mask[ys[len(ys) // 2]]
            left = s
            while left > 0 and mid[left - 1]:
                left -= 1
            right = e
            while right < w and mid[right]:
                right += 1
            top = ys[-1] + 1
            cw = right - left
            ch = round(cw * 9 / 16)
            if cw >= 900 and top + ch <= h + 6:
                ch = min(ch, h - top)
                if 1.76 <= cw / ch <= 1.80:
                    candidates.append((left, top, cw, ch))

    for box in candidates:
        bx, by, bw, bh = box
        crop = frame[by:by + bh, bx:bx + bw]
        if crop.size == 0:
            continue
        try:
            can = vision.canonical(crop)
        except vision.VisionError:
            continue
        if vision.is_ready(can) or classify_screen(can) is not None:
            return _refine_client_box(frame, box)
    return None


def _refine_client_box(frame: np.ndarray, rough: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    h, w = frame.shape[:2]
    rx, ry, rw, rh = rough
    if rx == 0 and ry == 0 and rw == w and rh == h:
        return rough
    gray = frame.astype(np.float32)
    x1, x2 = rx + int(rw * 0.2), rx + int(rw * 0.8)
    best_y, best_ys = ry, -1.0
    for y in range(max(2, ry - 8), min(h - 100, ry + 9)):
        above = frame[y - 2:y, x1:x2]
        below = frame[y:y + 2, x1:x2]
        jump = float(np.abs(above.astype(np.float32).mean(axis=0) - below.astype(np.float32).mean(axis=0)).mean())
        if (above.min(axis=2) >= 230).mean() > 0.75 and jump > best_ys:
            best_ys = jump
            best_y = y

    y1, y2 = best_y + 40, min(h - 10, best_y + rh - 40)

    def col_edge(cx):
        return float(np.abs(gray[y1:y2, cx] - gray[y1:y2, cx - 1]).mean()) if 0 < cx < w - 1 else -1.0

    def row_edge(cy, lx, rx2):
        return float(np.abs(gray[cy, lx + 40:rx2 - 40] - gray[cy - 1, lx + 40:rx2 - 40]).mean()) if 0 < cy < h - 1 else -1.0

    top_left = sorted([(col_edge(cx), cx) for cx in range(max(1, rx - 16), min(w - 1, rx + 17))], reverse=True)[:5]
    top_right = sorted([(col_edge(cx), cx) for cx in range(max(1, rx + rw - 16), min(w - 1, rx + rw + 20))], reverse=True)[:8]
    lset = sorted({rx} | {c[1] for c in top_left})
    rset = sorted({rx + rw} | {c[1] for c in top_right} | {rx + rw + d for d in range(-2, 16)})

    best_box, best_score = rough, -1.0
    for lx in lset:
        for r_end in rset:
            bw = r_end - lx
            if bw < 900:
                continue
            bh = round(bw * 9 / 16)
            for dh in (-1, 0, 1):
                bh2 = bh + dh
                by2 = best_y + bh2
                if by2 >= h or not (1.770 <= bw / bh2 <= 1.786):
                    continue
                score = col_edge(lx) + col_edge(r_end) + row_edge(by2, lx, r_end) - abs(bw / bh2 - 16 / 9) * 5000.0
                if score > best_score:
                    best_score = score
                    best_box = (lx, best_y, bw, bh2)
    return best_box


def _normalize_frame(raw: np.ndarray, crop: tuple[int, int, int, int] | None) -> tuple[np.ndarray, tuple[int, int, int, int] | None]:
    if crop is not None:
        x, y, w, h = crop
        return vision.canonical(raw[y:y + h, x:x + w]), crop
    if raw.shape[:2] in ((vision.HEIGHT, vision.WIDTH), (945, 1626)):
        return vision.split_frame(raw), None
    detected = detect_client_box(raw)
    if detected is not None:
        x, y, w, h = detected
        return vision.canonical(raw[y:y + h, x:x + w]), detected
    return vision.canonical(raw), None


def _analyze_canonical(frame: np.ndarray, *, label: str, rows: int | None, low_conf: float, low_margin: float) -> dict:
    insp = vision.inspect_frame(frame, rows=rows)
    summary = insp.get("summary")
    flagged = False
    reasons = []
    if insp.get("error"):
        flagged = True
        reasons.append(insp["error"])
    if insp.get("full_inventory") is False:
        flagged = True
        reasons.append("inventory_mismatch")
    if summary:
        if summary["min_prob"] < low_conf:
            flagged = True
            reasons.append(f"minP={summary['min_prob']:.4f}({summary['worst_square']})")
        if summary["min_margin"] < low_margin:
            flagged = True
            reasons.append(f"minM={summary['min_margin']:.4f}")
    return {
        "label": label,
        "scene": insp["scene"],
        "ready": insp["ready"],
        "banner": insp["banner"],
        "rows": insp["rows"],
        "hands": insp["hands"],
        "board": insp["board"],
        "board_text": format_board_grid(insp["board"], insp["rows"]) if insp["board"] and insp["rows"] else None,
        "full_inventory": insp["full_inventory"],
        "latency_ms": insp["latency_ms"],
        "error": insp["error"],
        "summary": summary,
        "flagged": flagged,
        "flag_reasons": reasons,
        "_inspection": insp,
    }


def _render_html(report: dict, out_dir: Path) -> str:
    stats = report["stats"]
    rows_html = []
    for item in report["flagged_frames"]:
        ov = item.get("overlay")
        img_tag = f'<img src="{html.escape(ov)}" alt="overlay">' if ov else ""
        tile_rows = []
        if item.get("summary") and item["summary"].get("tiles"):
            for t in item["summary"]["tiles"]:
                cls = "bad" if (t["prob"] < 0.85 or t["margin"] < 0.55) else ("warn" if t["prob"] < 0.95 else "ok")
                tile_rows.append(
                    f'<tr class="{cls}"><td>{html.escape(t["square"])}</td>'
                    f'<td>{html.escape(piece_zh(t["piece"]))}</td><td>{t["prob"]:.4f}</td>'
                    f'<td>{html.escape(piece_zh(t["top2_piece"]))}</td><td>{t["top2_prob"]:.4f}</td>'
                    f'<td>{t["margin"]:.4f}</td></tr>'
                )
        table = (
            "<table><thead><tr><th>格</th><th>Top-1</th><th>P1</th><th>Top-2</th><th>P2</th><th>Margin</th></tr></thead>"
            f"<tbody>{''.join(tile_rows)}</tbody></table>"
        ) if tile_rows else ""
        rows_html.append(
            f'<section class="card"><h3>{html.escape(item["label"])} — '
            f'{html.escape(", ".join(item["flag_reasons"]))}</h3>'
            f'<p class="meta">rows={item["rows"]} | ready={item["ready"]} | inv={item["full_inventory"]} | '
            f'latency={item["latency_ms"]} ms | board={html.escape(str(item["board_text"] or "-"))}</p>'
            f'<div class="grid">{img_tag}{table}</div></section>'
        )

    body = "\n".join(rows_html) if rows_html else '<p class="clean">No flagged frames! Every inspected frame passed confidence, margin, and inventory checks.</p>'
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>Raft Chess Vision Analysis — {html.escape(report['source'])}</title>
<style>
  body {{ font-family: "Segoe UI", sans-serif; background: #12151b; color: #e6edf3; margin: 24px; }}
  h1, h2, h3 {{ margin: 0 0 10px; }}
  .summary {{ display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0 24px; }}
  .pill {{ background: #1d232e; border: 1px solid #30363d; border-radius: 8px; padding: 10px 14px; }}
  .pill b {{ display: block; font-size: 18px; color: #58a6ff; }}
  .card {{ background: #191f28; border: 1px solid #30363d; border-radius: 10px; padding: 16px; margin-bottom: 18px; }}
  .meta {{ color: #9fb0c3; font-size: 13px; margin: 0 0 12px; }}
  .grid {{ display: grid; grid-template-columns: minmax(420px, 1.4fr) minmax(300px, 1fr); gap: 16px; align-items: start; }}
  img {{ width: 100%; border-radius: 6px; border: 1px solid #30363d; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ border-bottom: 1px solid #2b323d; padding: 4px 6px; text-align: left; }}
  tr.bad {{ background: rgba(248, 81, 73, 0.22); }}
  tr.warn {{ background: rgba(210, 153, 34, 0.18); }}
  .clean {{ background: #132a1d; border: 1px solid #2ea043; padding: 16px; border-radius: 8px; color: #7ee787; }}
</style>
</head>
<body>
<h1>Raft Chess Vision Analysis</h1>
<p class="meta">Source: {html.escape(report['source'])} | Model: {html.escape(report['model_file'])} ({html.escape(str(report['model_sha256'])[:12])}) | Crop: {html.escape(str(report.get('crop')))}</p>
<div class="summary">
  <div class="pill">Ready frames<b>{stats['ready_frames']}</b></div>
  <div class="pill">3x4 / 4x4<b>{stats['rows3']} / {stats['rows4']}</b></div>
  <div class="pill">Full inventory OK<b>{stats['inventory_ok']} / {stats['ready_frames']}</b></div>
  <div class="pill">Flagged frames<b>{stats['flagged']}</b></div>
  <div class="pill">Median / P95 latency<b>{stats['latency_median_ms']} / {stats['latency_p95_ms']} ms</b></div>
  <div class="pill">Median minP<b>{stats['median_min_prob']}</b></div>
</div>
{body}
</body>
</html>
"""


def analyze_path(
    target: Path,
    out_dir: Path,
    *,
    step: float = 0.5,
    crop: tuple[int, int, int, int] | None = None,
    rows: int | None = None,
    low_conf: float = 0.90,
    low_margin: float = 0.65,
    max_overlays: int = 40,
    save_all_overlays: bool = False,
) -> dict:
    if not warmup_board_model():
        raise RuntimeError(f"Failed to load {MODEL_FILENAME}")
    out_dir.mkdir(parents=True, exist_ok=True)
    overlays_dir = out_dir / "overlays"
    overlays_dir.mkdir(exist_ok=True)

    frames_out = []
    flagged_out = []
    latencies = []
    min_probs = []
    rows3 = rows4 = inv_ok = 0
    resolved_crop = crop

    def handle_frame(can_frame: np.ndarray, label: str, tag: str):
        nonlocal rows3, rows4, inv_ok
        rec = _analyze_canonical(can_frame, label=label, rows=rows, low_conf=low_conf, low_margin=low_margin)
        insp = rec.pop("_inspection")
        if rec["rows"] == 3:
            rows3 += 1
        elif rec["rows"] == 4:
            rows4 += 1
        if rec["full_inventory"]:
            inv_ok += 1
        if rec["latency_ms"] is not None:
            latencies.append(rec["latency_ms"])
        if rec["summary"] is not None:
            min_probs.append(rec["summary"]["min_prob"])

        should_save = (rec["flagged"] or save_all_overlays) and len(flagged_out) < max_overlays
        if should_save:
            ov_img = render_board_overlay(can_frame, insp, title=label)
            ok, jpg = encode_jpeg(ov_img, 90)
            if ok:
                ov_rel = f"overlays/{tag}.jpg"
                write_bytes(out_dir / ov_rel, jpg.tobytes())
                rec["overlay"] = ov_rel
        frames_out.append(rec)
        if rec["flagged"] or save_all_overlays:
            flagged_out.append(rec)

    if target.is_file() and target.suffix.lower() in IMAGE_SUFFIXES:
        raw = read_image(target, cv2.IMREAD_COLOR)
        if raw is None:
            raise RuntimeError(f"Cannot read image: {target}")
        can, resolved_crop = _normalize_frame(raw, crop)
        handle_frame(can, target.name, target.stem)
    elif target.is_dir():
        images = sorted(p for p in target.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
                        and p.name != "overlay.jpg")
        for idx, img_path in enumerate(images, 1):
            raw = read_image(img_path, cv2.IMREAD_COLOR)
            if raw is None:
                continue
            can, resolved_crop = _normalize_frame(raw, resolved_crop)
            handle_frame(can, str(img_path.relative_to(target)), f"img_{idx:03d}_{img_path.stem}")
    elif target.is_file() and target.suffix.lower() in VIDEO_SUFFIXES:
        cap = cv2.VideoCapture(str(target), cv2.CAP_FFMPEG, (cv2.CAP_PROP_N_THREADS, 4))
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {target}")
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        if resolved_crop is None:
            for probe_t in np.linspace(min(2.0, dur * 0.05), max(2.0, dur - 2.0), min(40, max(5, int(dur / 5)))):
                cap.set(cv2.CAP_PROP_POS_MSEC, float(probe_t) * 1000.0)
                ok, desktop = cap.read()
                if ok:
                    resolved_crop = detect_client_box(desktop)
                    if resolved_crop is not None:
                        break
            if resolved_crop is None:
                cap.release()
                raise RuntimeError("Could not auto-detect game client rect in video; pass --crop X Y W H")
        bx, by, bw, bh = resolved_crop
        t = 0.0
        while t < dur:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, desktop = cap.read()
            if ok:
                can = vision.canonical(desktop[by:by + bh, bx:bx + bw])
                if vision.is_ready(can) and not vision.back_row_obscured(can):
                    handle_frame(can, f"t={t:.1f}s", f"t_{int(round(t * 10)):06d}")
            t += step
        cap.release()
    else:
        raise ValueError(f"Unsupported target: {target}")

    report = {
        "source": str(target),
        "model_file": MODEL_FILENAME,
        "model_sha256": model_sha256(),
        "crop": list(resolved_crop) if resolved_crop else None,
        "stats": {
            "ready_frames": len(frames_out),
            "rows3": rows3,
            "rows4": rows4,
            "inventory_ok": inv_ok,
            "flagged": sum(1 for item in frames_out if item["flagged"]),
            "latency_median_ms": round(float(np.median(latencies)), 2) if latencies else None,
            "latency_p95_ms": round(float(np.percentile(latencies, 95)), 2) if latencies else None,
            "median_min_prob": round(float(np.median(min_probs)), 4) if min_probs else None,
        },
        "flagged_frames": flagged_out,
        "frames": frames_out,
    }
    write_json(out_dir / "report.json", report, indent=2, newline=True)
    (out_dir / "report.html").write_text(_render_html(report, out_dir), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="Video (.mp4), screenshot (.png/.jpg), or folder.")
    parser.add_argument("--out", type=Path, help="Output directory for report.json, report.html, and overlays.")
    parser.add_argument("--step", type=float, default=0.5, help="Seconds between video samples (default 0.5).")
    parser.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="Explicit client rect.")
    parser.add_argument("--rows", type=int, choices=(3, 4), help="Force board row count.")
    parser.add_argument("--low-conf", type=float, default=0.90, help="Flag frames with minP below this threshold.")
    parser.add_argument("--low-margin", type=float, default=0.65, help="Flag frames with minMargin below this threshold.")
    parser.add_argument("--save-all-overlays", action="store_true", help="Render overlays for every frame, not only flagged.")
    args = parser.parse_args()

    target = args.target.resolve()
    out_dir = (args.out or (Path.cwd() / "raft-analysis" / target.stem)).resolve()
    started = time.perf_counter()
    report = analyze_path(
        target,
        out_dir,
        step=args.step,
        crop=tuple(args.crop) if args.crop else None,
        rows=args.rows,
        low_conf=args.low_conf,
        low_margin=args.low_margin,
        save_all_overlays=args.save_all_overlays,
    )
    elapsed = time.perf_counter() - started
    print(json.dumps({"elapsed_s": round(elapsed, 2), "out_dir": str(out_dir), "stats": report["stats"]},
                     ensure_ascii=False, indent=2))
    print(f"HTML report: {out_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
