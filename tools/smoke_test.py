"""Exercise all original embedded interfaces without starting game automation.

Global shortcut listeners are replaced through the integration's smoke mode.
Settings are redirected to a unique temporary LOCALAPPDATA directory. Pass
--executable to exercise the packaged child runtimes with the same host checks.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import faulthandler
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
FIELDS = {
    "high_low": {"strategy": 1},
    "fishing": {
        "target_mode": "count", "target_amount": "7", "target": "7", "diagnostics": True,
    },
    "jump_rope": {
        "target": "3", "timing": 0.65, "diagnostics": True, "score_mode": "custom", "score_amount": "125",
    },
    "cooking": {
        "games": "3", "developer_mode": True,
    },
    "puka_puka": {"rounds": "7", "auto_refill": True, "diagnostics": True},
}
SHARED_SETTINGS = {"language": "English", "start_key": "Alt+F7", "stop_key": "Ctrl+Alt+F10"}


@contextmanager
def isolated_data(directory: Path):
    previous = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(directory)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = previous


def exercise(*, executable: Path | None, timeout: float, screenshot: Path | None) -> dict:
    import tkinter as tk
    import win32gui
    import win32job

    sys.path.insert(0, str(ROOT))
    from holodori.app import HolodoriApp, PROJECT_URL
    from holodori import __version__
    from holodori.modules import BY_ID
    from holodori.runtime import LANGUAGES
    from holodori.windows import enable_dpi_awareness

    report = {"mode": "packaged" if executable else "source", "modules": [], "errors": []}
    if executable:
        report["executable"] = str(executable)
    enable_dpi_awareness()
    with tempfile.TemporaryDirectory(prefix="holodori-smoke-") as temporary:
        directory = Path(temporary)
        with isolated_data(directory / "user-data"):
            root = tk.Tk()
            first_visible_sizes = []
            root.bind('<Map>', lambda event: first_visible_sizes.append(
                [root.winfo_width(), root.winfo_height()]) if event.widget is root else None, add='+')
            callback_errors = []
            root.report_callback_exception = lambda kind, error, tb: callback_errors.append(
                "".join(traceback.format_exception(kind, error, tb)))
            kwargs = {"smoke": True, "session_dir": directory}
            if executable:
                kwargs["child_executable"] = executable
            app = HolodoriApp(root, **kwargs)
            processes = []
            closed = False

            def pump_until(predicate, description):
                print('[smoke] Waiting for ' + description, file=sys.stderr, flush=True)
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        root.update()
                    except tk.TclError:
                        if predicate():
                            return
                        raise
                    if callback_errors:
                        raise AssertionError("Host callback failed: " + callback_errors[-1])
                    if app.last_error:
                        raise AssertionError(f"{description}: {app.last_error}")
                    if app.last_status.get("errors"):
                        raise AssertionError("Child callback failed: " + "\n".join(app.last_status["errors"]))
                    if predicate():
                        return
                    time.sleep(0.01)
                startup = ""
                if app.channel and (app.channel / "startup.txt").is_file():
                    startup = (app.channel / "startup.txt").read_text(encoding="utf-8", errors="replace")[-8000:]
                raise AssertionError(f"Timed out waiting for {description}; status={app.last_status!r}\n{startup}")

            def live_count():
                return win32job.QueryInformationJobObject(
                    app.job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]

            def ready(module):
                pump_until(lambda: app.active == module and app.ready and app.process is not None
                           and app.process.poll() is None, module + " ready")
                assert live_count() >= 1, "The isolated child is outside the host job"
                assert sum(process.poll() is None for process in processes) <= 1, "Previous feature session remains alive"
                assert not app.last_status.get("busy"), f"{module} started an automation unexpectedly"
                assert app.last_status.get("module") == module
                if not processes or processes[-1] is not app.process:
                    processes.append(app.process)

            def request(action, **extra):
                app.request(action, **extra)
                number = app.sequence
                pump_until(lambda: app.last_status.get("request") == number
                           and app.last_status.get("state") == "ready", action + " acknowledgement")

            def shared_settings_match(expected):
                return app.pending_settings is None and app.settings == expected and all(
                    app.last_status.get(key) == value for key, value in expected.items())

            def assert_shared(module, expected=SHARED_SETTINGS):
                pump_until(lambda: shared_settings_match(expected), module + " shared preferences")
                assert app.last_status.get("shared_controls_hidden") is True, f"{module} duplicate shared controls remain visible"
                assert app.last_status.get("language_selector_hidden") is True, f"{module} original language selector remains visible"
                assert app.last_status.get('embedded_chrome_hidden') is True, f'{module} repeated heading or version remains visible'
                assert not app.last_status.get('instructions'), f'{module} subtitle instructions should be removed'
                assert app.last_status.get('display_status'), f'{module} status text missing'
                assert str(app.last_status.get('status_color', '')).upper() == BY_ID[module].status_color.upper(), (
                    f"{module} status color mismatch: {app.last_status.get('status_color')!r} != {BY_ID[module].status_color!r}"
                )
                root.update_idletasks()
                assert not hasattr(app, 'intro'), 'Host intro status frame should be removed'
                assert not hasattr(app, 'status'), 'Host status label should be removed'
                assert app.navigation.winfo_y() < app.shared_card.winfo_y() < app.body.winfo_y(), 'Shared layout order differs'
                assert not hasattr(app, 'instructions'), 'Host subtitle label should be removed'
                assert app.version_label.cget('text') == 'v'+__version__
                assert root.title() == 'Holodori-Auto', f'{module} changed the Tk window title'
                window = win32gui.GetAncestor(root.winfo_id(), 2)
                assert win32gui.GetWindowText(window) == 'Holodori-Auto', f'{module} changed the native window title'
                assert not app.note.cget('text'), 'Unexpected component version in host footer'
                assert not app.last_status.get("capture_active"), f"{module} shortcut capture remains active"
                assert not app.last_status.get("busy"), f"{module} started an automation unexpectedly"

            def assert_layout(module):
                def aligned():
                    layout = app.last_status.get('layout', {})
                    card = layout.get('first_card')
                    if not card:
                        return False
                    shared_left = app.shared_card.winfo_x()
                    shared_right = shared_left+app.shared_card.winfo_width()
                    first_left = app.body.winfo_x()+card['left']
                    first_right = app.body.winfo_x()+card['right']
                    tabs = list(app.buttons.values())
                    tab_left = tabs[0].winfo_rootx() - root.winfo_rootx()
                    tab_right = tabs[-1].winfo_rootx() - root.winfo_rootx() + tabs[-1].winfo_width()
                    footer_left = app.footer.winfo_x()
                    footer_right = footer_left + app.footer.winfo_width()
                    gap = app.body.winfo_y()+card['top']-app.shared_card.winfo_y()-app.shared_card.winfo_height()
                    actions = layout.get('action_buttons', {})
                    matching_actions = len(actions) == 2 and all(
                        button['height'] == app.px(40) for button in actions.values())
                    status_card = layout.get('status_card', {})
                    status_ok = (
                        status_card.get('visible') is True
                        and status_card.get('in_first_card') is True
                        and abs(status_card.get('status_left', 0) - status_card.get('count_left', 99)) <= 1
                        and status_card.get('status_top', 99) < status_card.get('count_top', 0)
                    )
                    log_card = layout.get('log_card', {})
                    log_ok = bool(log_card) and abs(log_card['bottom_gap']) <= 1
                    edges_ok = (
                        abs(first_left-shared_left) <= 1 and abs(first_right-shared_right) <= 1
                        and abs(tab_left-shared_left) <= 1 and abs(tab_right-shared_right) <= 1
                        and abs(footer_left-shared_left) <= 1 and abs(footer_right-shared_right) <= 1
                    )
                    return edges_ok and gap == layout['card_gap'] and matching_actions and status_ok and log_ok
                pump_until(aligned, module+' aligned margins and matching card gaps')
                return dict(app.last_status['layout'])

            def begin_capture(target):
                app.begin_capture(target)
                pump_until(lambda: app.capture_target == target and app.capture_ready
                           and app.last_status.get("capture_active") is True,
                           target + " shortcut capture and child listener suspension")

            def capture_shortcut(target, event, expected):
                begin_capture(target)
                app.capture_key(event)
                pump_until(lambda: shared_settings_match(expected) and app.capture_target is None
                           and not app.last_status.get("capture_active"), target + " shortcut acceptance")

            try:
                ready("high_low")
                assert first_visible_sizes[0] == app.last_status['window_defaults']['size'], first_visible_sizes
                report['first_visible_size'] = first_visible_sizes[0]
                report['startup_resize_hidden'] = True
                with patch('holodori.app.webbrowser.open', return_value=True) as browser:
                    app.version_label.event_generate('<Button-1>')
                    root.update()
                    browser.assert_called_once_with(PROJECT_URL)
                report['version_link'] = {'version': __version__, 'url': PROJECT_URL}
                initial = dict(app.settings)
                begin_capture("start")
                app.capture_key(SimpleNamespace(keysym="Alt_L", state=0, keycode=18))
                assert app.capture_target == "start" and app.capture_ready
                assert app.last_status.get("capture_active") is True
                assert app.settings == initial, "A modifier-only press changed the shortcut"
                app.capture_key(SimpleNamespace(keysym="F7", state=0x8, keycode=118))
                numlock_settings = dict(initial, start_key="F7")
                pump_until(lambda: shared_settings_match(numlock_settings)
                           and not app.last_status.get("capture_active"), "Num Lock without Alt")
                assert app.settings["start_key"] == "F7", "Num Lock was interpreted as Alt"

                alt_settings = dict(numlock_settings, start_key="Alt+F7")
                capture_shortcut("start", SimpleNamespace(keysym="F7", state=0x20008, keycode=118), alt_settings)
                shortcut_settings = dict(alt_settings, stop_key="Ctrl+Alt+F10")
                capture_shortcut("stop", SimpleNamespace(keysym="F10", state=0x20004, keycode=121), shortcut_settings)

                before_cancel = dict(app.settings)
                begin_capture("stop")
                app.capture_key(SimpleNamespace(keysym="Escape", state=0, keycode=27))
                pump_until(lambda: app.capture_target is None and not app.last_status.get("capture_active"),
                           "Escape capture cancellation")
                assert shared_settings_match(before_cancel), "Cancelled capture changed shared preferences"

                app.language.set("English")
                app.change_language()
                assert_shared("high_low")
                preferences = directory / "user-data" / "HolodoriAuto" / "settings.json"
                assert json.loads(preferences.read_text(encoding="utf-8")) == SHARED_SETTINGS
                report["shared_preferences"] = {
                    **SHARED_SETTINGS, "modifier_only_ignored": True, "num_lock_not_alt": True,
                    "escape_cancelled": True, "persisted": True,
                }
                for index, module in enumerate(FIELDS):
                    if index:
                        previous = app.process
                        retained_size = [root.winfo_width(), root.winfo_height()]
                        app.select(module)
                        ready(module)
                        assert previous.poll() == 0, f"Previous child did not close cleanly: {previous.poll()}"
                    assert_shared(module)
                    root.update_idletasks()
                    expected_size = app.last_status['window_defaults']['size']
                    actual_size = [root.winfo_width(), root.winfo_height()]
                    if index:
                        assert actual_size == retained_size, (module, 'Switch reset the resized window', actual_size, retained_size)
                    else:
                        assert actual_size == expected_size, (module, root.geometry(), expected_size)
                    default_layout = assert_layout(module)
                    if screenshot:
                        from PIL import ImageGrab
                        settled = time.monotonic()+0.6
                        pump_until(lambda: time.monotonic() >= settled, module+' painting')
                        left, top = root.winfo_rootx(), root.winfo_rooty()
                        ImageGrab.grab(bbox=(left,top,left+root.winfo_width(),top+root.winfo_height())).save(
                            screenshot.with_stem(screenshot.stem+'-'+module))
                    for language in LANGUAGES:
                        app.language.set(language)
                        app.change_language()
                        assert_shared(module, dict(SHARED_SETTINGS, language=language))
                        assert_layout(module)
                    app.language.set(SHARED_SETTINGS['language'])
                    app.change_language()
                    assert_shared(module)
                    fields = FIELDS[module]
                    if module == 'puka_puka':
                        assert app.last_status['snapshot']['auto_refill'] is False
                    request("set_fields", fields=fields)
                    snapshot = app.last_status["snapshot"]
                    for key, expected in fields.items():
                        assert snapshot.get(key) == expected, f"{module}.{key}: {snapshot.get(key)!r} != {expected!r}"
                    app.request("dialog")
                    number = app.sequence
                    pump_until(lambda: app.last_status.get("request") == number
                               and app.last_status.get("dialog_checked"), module + " original dialog")
                    assert app.process.poll() is None
                    root.geometry(f"{max(app.px(420+index*30), root.minsize()[0])}x{max(app.px(760+index*20), root.minsize()[1])}")
                    request("snapshot")
                    root.iconify()
                    root.update()
                    root.deiconify()
                    root.update()
                    root.lift()
                    request("snapshot")
                    assert_shared(module)
                    resized_layout = assert_layout(module)
                    report["modules"].append({
                        "id": module, "pid": app.process.pid, "fields": fields,
                        "dialog_checked": True, "resize_and_restore": True,
                        "native_job_processes": live_count(),
                        "shared_preferences_applied": True, "shared_controls_hidden": True,
                        "window_title": "Holodori-Auto", "languages_checked": len(LANGUAGES),
                        "default_window_size": expected_size,
                        "window_size_on_entry": actual_size,
                        "retained_window_size": [root.winfo_width(), root.winfo_height()],
                        "default_layout": default_layout, "resized_layout": resized_layout,
                    })

                switch_positions = {}
                for module, fields in FIELDS.items():
                    previous = app.process
                    retained_size = [root.winfo_width(), root.winfo_height()]
                    app.select(module)
                    ready(module)
                    if app.process is not previous:
                        assert previous.poll() == 0
                    request("snapshot")
                    assert_shared(module)
                    revisit_layout = assert_layout(module)
                    body_y = app.body.winfo_y()
                    switch_positions[module] = (
                        body_y,
                        body_y + revisit_layout['first_card']['top'],
                        body_y + revisit_layout['status_card']['status_top'],
                        body_y + revisit_layout['status_card']['count_top'],
                        revisit_layout['card_gap'],
                    )
                    assert [root.winfo_width(), root.winfo_height()] == retained_size, (module, 'Revisit reset the window')
                    for key, expected in fields.items():
                        actual = app.last_status["snapshot"].get(key)
                        assert actual == expected, f"Restored {module}.{key}: {actual!r} != {expected!r}"

                assert len(set(switch_positions.values())) == 1, f'Vertical switch jitter detected: {switch_positions}'
                report['zero_vertical_switch_jitter'] = True
                report['window_size_preserved_across_switches'] = True

                restored_size = [root.winfo_width(), root.winfo_height()]
                root.state('zoomed')
                pump_until(lambda: root.state() == 'zoomed', 'maximize host')
                request('snapshot')
                maximized_size = [root.winfo_width(), root.winfo_height()]
                for module in FIELDS:
                    app.select(module)
                    ready(module)
                    assert_layout(module)
                    assert root.state() == 'zoomed', (module, 'Switch restored a maximized window')
                    assert [root.winfo_width(), root.winfo_height()] == maximized_size
                root.state('normal')
                pump_until(lambda: root.state() == 'normal' and
                           [root.winfo_width(), root.winfo_height()] == restored_size,
                           'restore resized host')
                report['maximized_state_preserved_across_switches'] = True

                app.select("high_low")
                ready("high_low")
                assert_shared("high_low")
                root.update_idletasks()
                heights = {'language': app.language_choice.winfo_height(),
                           **{kind: field.winfo_height() for kind, field in app.shortcut_frames.items()}}
                assert len(set(heights.values())) == 1, f'Shared control heights differ: {heights}'
                report['shared_control_heights'] = heights
                launch = app.launch
                def launch_and_switch(module):
                    launch(module)
                    if module == 'fishing':
                        assert not app.ready and app.process is not None
                        processes.append(app.process)
                        app.buttons['jump_rope'].invoke()
                        app.buttons['cooking'].invoke()

                with patch.object(app, 'launch', side_effect=launch_and_switch):
                    app.buttons['fishing'].invoke()
                    ready('cooking')
                assert processes[-2].poll() == 0
                report['switch_while_loading'] = True
                if screenshot:
                    from PIL import ImageGrab
                    settled = time.monotonic() + 0.6
                    pump_until(lambda: time.monotonic() >= settled, "final child painting")
                    screenshot.parent.mkdir(parents=True, exist_ok=True)
                    left, top = root.winfo_rootx(), root.winfo_rooty()
                    ImageGrab.grab(bbox=(left, top, left + root.winfo_width(), top + root.winfo_height())).save(screenshot)
                    report["screenshot"] = str(screenshot)

                last = app.process
                app.close()
                pump_until(lambda: app.process is None, "graceful host shutdown")
                closed = True
                assert last.poll() == 0
                assert all(process.poll() == 0 for process in processes), "A child exited abnormally or remains alive"
                assert not callback_errors
                report.update(passed=True, child_launches=len(processes), settings_restored=True,
                              graceful_shutdown=True, game_automation_started=False)
            finally:
                if not closed:
                    try:
                        app.job.Close()
                    except Exception:
                        pass
                    for process in processes:
                        try:
                            process.wait(timeout=5)
                        except Exception:
                            pass
                    try:
                        root.destroy()
                    except tk.TclError:
                        pass
                    if app.stream:
                        app.stream.close()
                        app.stream = None
                    app.temporary.cleanup()
    return report


def run_smoke_attempts(args) -> int:
    report = args.report.resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()),
               '--timeout', str(args.timeout), '--wall-timeout', str(args.wall_timeout)]
    for flag, value in (('--executable', args.executable), ('--screenshot', args.screenshot)):
        if value is not None:
            command.extend((flag, str(value.resolve())))

    for attempt in range(1, args.retry_native_timeout + 2):
        log = report.with_name(f'{report.stem}-attempt-{attempt}.log')
        with tempfile.TemporaryDirectory(prefix='holodori-smoke-report-') as temporary:
            attempt_report = Path(temporary) / 'report.json'
            result = subprocess.run([*command, '--report', str(attempt_report)],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    encoding='utf-8', errors='replace')
            log.write_text(result.stdout, encoding='utf-8')
            print(result.stdout, end='', flush=True)
            if attempt_report.is_file():
                report.write_bytes(attempt_report.read_bytes())
                return result.returncode
        native_timeout = (result.returncode != 0
                          and re.search(r'^Timeout \([^)]+\)!$', result.stdout, re.MULTILINE)
                          and re.search(r'tkinter[\\/]__init__\.py", line \d+ in update(?:_idletasks)?\b',
                                        result.stdout))
        if not native_timeout or attempt > args.retry_native_timeout:
            report.write_text(json.dumps({'passed': False, 'attempts': attempt, 'log': str(log)}) + '\n',
                              encoding='utf-8')
            return result.returncode or 1
        print('[smoke] Native Tk event loop timed out. Starting a fresh smoke test.', flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, help="Use the built EXE for the isolated feature processes.")
    parser.add_argument("--timeout", type=float, default=45, help="Maximum seconds for each asynchronous UI step.")
    parser.add_argument("--wall-timeout", type=float, default=180,
                        help="Hard limit in seconds, including blocked native window calls and cleanup.")
    parser.add_argument("--screenshot", type=Path, help="Save a PNG of the embedded application after verification.")
    parser.add_argument("--report", type=Path, help="Also save the JSON verification report.")
    parser.add_argument('--retry-native-timeout', type=int, default=0,
                        help='Retry only a watchdog timeout inside Tk event processing in a fresh process.')
    args = parser.parse_args()
    if args.executable and not args.executable.is_file():
        parser.error(f"Executable does not exist: {args.executable}")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.wall_timeout <= 0:
        parser.error("--wall-timeout must be positive")
    if args.retry_native_timeout < 0 or (args.retry_native_timeout and args.report is None):
        parser.error('--retry-native-timeout must be nonnegative and requires --report when enabled')
    if args.retry_native_timeout:
        return run_smoke_attempts(args)
    faulthandler.dump_traceback_later(args.wall_timeout, exit=True)
    try:
        result = exercise(executable=args.executable.resolve() if args.executable else None,
                          timeout=args.timeout, screenshot=args.screenshot.resolve() if args.screenshot else None)
    except Exception:
        result = {"passed": False, "error": traceback.format_exc(), "game_automation_started": False}
    finally:
        faulthandler.cancel_dump_traceback_later()
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    print(payload)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload + "\n", encoding="utf-8")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
