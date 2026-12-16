# Maintenance

## Architecture & Isolation

- Maintain all five features together in `components/`. Record imported-source provenance in `document/SOURCE-ORIGINS.json`.
- Keep component imports in separate child processes. Only one component may register its global shortcuts at a time.
- Switch only after the active component accepts deactivation and completes its original close routine. Never interrupt an active game to change tabs.
- Preserve each original program's settings, records, models, diagnostics and required notices.

## Coding Style & Cleanliness

- Never write `#` comments or non-runtime docstrings in code. The only allowed exceptions are legally required third-party license notices (such as `holodori/physical_keys.py`) and module docstrings consumed at runtime via `__doc__` (such as `argparse` CLI descriptions).
- Keep code concise, unambiguous and single-source-of-truth: place shared Windows, capture, theme, hotkey and diagnostic logic in `holodori/`, avoid speculative abstractions or thin one-use wrappers, and actively remove dead code, unused imports, duplicate helpers and legacy branches without altering functionality or performance.
- Favor clean diffs and accurate stack traces: keep one statement per line (no `;` chaining), use explicit searchable names and flat control flow, and avoid unrelated reformatting of untouched legacy files.
- Enforce Windows/runtime safety by default: use `pathlib.Path` (with `.resolve()` on path comparisons for 8.3 short paths), pass explicit `encoding='utf-8'` on text I/O, and bound every blocking wait, worker join or subprocess call with an explicit timeout.

## UI, Typography & Runtime Logs

- Keep `holodori/tk_theme.py` as the single source of truth for fonts and shared styles (`Segoe UI` across all 6 UI languages via Windows FontLink, uniform spacing/padding, per-mode `?` hover/pressed theme colors, active tab border preserved on hover, zero vertical jitter on tab switches).
- Store and display named shortcuts in standard CamelCase (`PageUp`, `PageDown`, etc.) while maintaining backward-compatible loading of legacy uppercase settings.
- Keep runtime log wording concise, consistent across modes and strictly bilingual: Traditional Chinese when UI language is Traditional or Simplified Chinese, and English for all other UI languages.

## Capture & Developer Diagnostics

- Keep continuous DXGI capture in `holodori/capture.py` and GPU HDR-to-sRGB tone-mapping in `holodori/hdr_capture.py` fast and consistent with SDR recognition across all five modes.
- Store all developer diagnostics under `%LOCALAPPDATA%\Holodori-Auto\diagnostics\<mode>\` as a single bounded ZIP (`<= 25 MB`, GitHub Issue upload limit), retaining up to 30 archives per mode (pruning only this app's diagnostic archive names), with bounded worker shutdown, valid JSON/JSONL/CSV truncation, minimal gameplay overhead and HDR-accurate images. Never delete or migrate legacy diagnostic folders.

## Verification

- Measure and inspect real runtime behavior before deciding architectural or performance changes.
- Verify changes with unit tests (top-level and affected components), source and frozen `tools/smoke_test.py`, `tools/verify_bundle.py`, and offline model/raft checks. Smoke tests use temporary AppData, disable shortcuts and never start automation.

## Documentation, Git & Deployment

- Use concise developer-facing documentation and short English commit subjects. Keep English and Traditional Chinese README content aligned, and keep `document/` technical docs synchronized with runtime changes.
- After finishing and verifying changes on a working branch, commit and push the branch, build the frozen portable bundle, deploy it to the user's Downloads folder (`Holodori-Auto-v<version>`, preserving any existing `accelerators/` files) and replace the Desktop shortcut with `<version> (<short_sha>).lnk`.
- After every update, delete all older local build packages, archives and Desktop shortcuts, plus all temporary development junk across the workspace and machine (`dist/`, `work/` build folders, `.pytest_cache/`, temporary verification reports/logs, and leftover `%TEMP%` folders such as `cooking-run-*`, `holodori-*`, `holodor-smoke-*`, `raft_*`, `bundle_verify*`). Never delete user settings, daily records, `accelerators/` files, or legacy diagnostic directories.
- Do not merge to `main` or publish a GitHub Release unless explicitly asked.
