"""Regression tests for Phase 1 reliability components."""

from __future__ import annotations

import logging
import sys
import threading
import time
from unittest.mock import MagicMock


def test_request_elevation_preserves_arguments_and_adds_marker(monkeypatch):
    from qwasda import admin

    monkeypatch.setattr(sys, "argv", ["qwasda.exe", "--config", "custom.json"])
    called = {}

    def fake_run_as_admin(*, args):
        called["args"] = args
        return True, None

    monkeypatch.setattr(admin, "run_as_admin", fake_run_as_admin)
    assert admin.request_elevation() == (True, None)
    assert called["args"] == ["--config", "custom.json", admin.ELEVATED_ARG]


def test_request_elevation_does_not_duplicate_marker(monkeypatch):
    from qwasda import admin

    monkeypatch.setattr(sys, "argv", ["qwasda.exe", admin.ELEVATED_ARG])
    monkeypatch.setattr(admin, "run_as_admin", lambda **kwargs: (True, None))
    admin.request_elevation()
    assert sys.argv.count(admin.ELEVATED_ARG) == 1


def test_json_logging_writes_structured_record(tmp_path):
    from qwasda.logging_config import initialize_logging, shutdown_logging

    initialize_logging(log_dir=tmp_path, console=False)
    try:
        logging.getLogger("phase1.test").info("hello", extra={"operation": "test"})
        for handler in logging.getLogger().handlers:
            handler.flush()
        record = (tmp_path / "qwasda.json.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        assert '"message": "hello"' in record
        assert '"operation": "test"' in record
    finally:
        shutdown_logging()


def test_crash_reporter_restores_exception_hook(tmp_path):
    from qwasda.crash_reporting import CrashReporter

    original = sys.excepthook
    original_thread = threading.excepthook
    reporter = CrashReporter()
    reporter.initialize(tmp_path)
    assert sys.excepthook != original
    assert threading.excepthook != original_thread
    reporter.shutdown()
    assert sys.excepthook is original
    assert threading.excepthook is original_thread


class _HealthyCheck:
    name = "fake"
    interval = 0.0

    def should_run(self):
        return True

    def run(self):
        from qwasda.health_monitor import ComponentHealth, HealthStatus

        return ComponentHealth(self.name, HealthStatus.HEALTHY, time.time())


def test_health_monitor_registers_and_runs_checks():
    from qwasda.health_monitor import HealthMonitor, HealthStatus

    monitor = HealthMonitor(check_interval=60, metrics_interval=60)
    monitor.register_check(_HealthyCheck())
    result = monitor.run_checks()
    assert result["fake"].status is HealthStatus.HEALTHY
    assert monitor.get_overall_status() is HealthStatus.HEALTHY


def test_watchdog_calls_callback_once_after_timeout():
    from qwasda.health_monitor import Watchdog

    called = threading.Event()
    watchdog = Watchdog(timeout=0.05, callback=called.set)
    watchdog.start()
    try:
        assert called.wait(1.0)
        time.sleep(0.06)
        assert called.is_set()
    finally:
        watchdog.stop()


def _hook_health_doubles():
    state = {
        "keyboard": {
            "registered": True,
            "generation": 1,
            "callback_seen": True,
            "callback_count": 1,
            "last_event_monotonic": 0.0,
        },
        "mouse": {
            "registered": True,
            "generation": 1,
            "callback_seen": True,
            "callback_count": 1,
            "last_event_monotonic": 0.0,
        },
    }

    class Hook:
        def __init__(self, name):
            self.name = name

        def is_installed(self):
            return state[self.name]["registered"]

        def health_snapshot(self):
            return dict(state[self.name])

    return state, Hook("keyboard"), Hook("mouse")


def test_hook_health_ignores_short_telemetry_gap(monkeypatch):
    from qwasda.health_monitor import HealthStatus, HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300, 400])
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    _, keyboard, mouse = _hook_health_doubles()
    stale = []
    check = HookHealthCheck(
        keyboard,
        mouse,
        on_stale=lambda request: stale.append(request),
        stale_after=25.0,
    )

    assert check.check().status is HealthStatus.HEALTHY
    for now in (5.0, 10.0, 20.0):
        clock["now"] = now
        assert check.check().status is HealthStatus.HEALTHY
    assert stale == []


def test_hook_health_requests_one_pair_recovery_after_long_stale_window(monkeypatch):
    from qwasda.health_monitor import HealthStatus, HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    _, keyboard, mouse = _hook_health_doubles()
    requests = []
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    result = check.check()

    assert result.status is HealthStatus.DEGRADED
    assert result.metadata["decision"] == "rearm_pair"
    assert requests[0]["affected_hooks"] == ("keyboard", "mouse")
    assert requests[0]["reason"] == "liveness"


def test_hook_health_recovers_only_stale_component(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    state["mouse"]["callback_count"] = 2
    state["mouse"]["last_event_monotonic"] = 26.0
    result = check.check()

    assert result.metadata["decision"] == "rearm_keyboard"
    assert requests[0]["affected_hooks"] == ("keyboard",)


def test_hook_health_rearm_success_resets_generation_and_starts_cooldown(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    clock["now"] = 26.0
    check.check()
    check.mark_rearm_success(("keyboard", "mouse"))
    state["keyboard"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    state["mouse"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    clock["now"] = 31.0

    assert check.check().metadata["cooldown_active"] is True
    assert len(requests) == 1


def test_hook_health_waits_for_first_callback_of_new_generation(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    clock = {"now": 0.0}
    ticks = iter([100, 200, 300])
    state, keyboard, mouse = _hook_health_doubles()
    requests = []
    monkeypatch.setattr("qwasda.health_monitor.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(keyboard, mouse, on_stale=requests.append, stale_after=25.0)

    check.check()
    state["keyboard"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    state["mouse"].update({"generation": 2, "callback_count": 0, "callback_seen": False, "last_event_monotonic": None})
    clock["now"] = 60.0
    assert check.check().metadata["liveness"] == "healthy"
    assert requests == []


def test_hook_health_reports_registration_failure_separately(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    requests = []
    ticks = iter([100])

    class FailedHook:
        def is_installed(self):
            return False

        def health_snapshot(self):
            return {
                "registered": False,
                "generation": 1,
                "callback_seen": False,
                "callback_count": 0,
                "install_last_error": 5,
            }

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(FailedHook(), FailedHook(), on_stale=requests.append)

    result = check.check()

    assert result.metadata["liveness"] == "registration_failure"
    assert result.metadata["decision"] == "rearm_keyboard"
    assert requests[0]["reason"] == "registration_failure"


def test_hook_health_ignores_idle_hook_before_first_callback(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck, HealthStatus

    ticks = iter([100, 200, 300, 400])

    class Hook:
        def health_snapshot(self):
            return {"last_event_tick": None, "callback_seen": False, "generation": 1}

        def is_installed(self):
            return True

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: next(ticks))
    check = HookHealthCheck(Hook(), Hook())
    assert all(check.check().status is HealthStatus.HEALTHY for _ in range(4))


def test_hook_health_keeps_callback_telemetry_in_metadata(monkeypatch):
    from qwasda.health_monitor import HookHealthCheck

    class Hook:
        def health_snapshot(self):
            return {
                "last_event_tick": 10,
                "callback_seen": True,
                "callback_count": 7,
                "install_last_error": 5,
                "generation": 2,
            }

        def is_installed(self):
            return True

    monkeypatch.setattr("qwasda.health_monitor.get_last_input_tick", lambda: 10)
    result = HookHealthCheck(Hook(), Hook()).check()
    assert result.metadata["keyboard"]["callback_count"] == 7
    assert result.metadata["keyboard"]["install_last_error"] == 5


def test_increment_seq_never_waits_for_worker_correction_lock():
    from qwasda.hooks import CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    entered = threading.Event()
    release = threading.Event()

    def hold_worker_lock():
        with worker._lock:
            entered.set()
            release.wait(1.0)

    holder = threading.Thread(target=hold_worker_lock)
    holder.start()
    assert entered.wait(1.0)
    try:
        result = []
        caller = threading.Thread(target=lambda: result.append(worker.increment_seq()))
        caller.start()
        caller.join(0.2)
        assert not caller.is_alive()
        assert result == [1]
    finally:
        release.set()
        holder.join(1.0)
        worker.shutdown()


def test_engine_cleanup_is_idempotent_and_cleans_in_reverse_order(monkeypatch):
    from qwasda import engine

    calls = []
    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._cleanup_done = False
    app._running = True
    app._health_monitor = MagicMock()
    app.tray = MagicMock()
    app.kb_hook = MagicMock()
    app.mouse_hook = MagicMock()
    app.worker = MagicMock()
    app.single_instance = MagicMock()

    for resource, method in (
        (app._health_monitor, "stop"),
        (app.tray, "stop"),
        (app.kb_hook, "uninstall"),
        (app.mouse_hook, "uninstall"),
        (app.worker, "shutdown"),
        (app.single_instance, "release"),
    ):
        getattr(resource, method).side_effect = lambda r=resource, m=method: calls.append(
            (id(r), m)
        )

    monkeypatch.setattr(engine, "shutdown_logging", lambda: calls.append(("global", "logging")))
    monkeypatch.setattr(
        engine, "shutdown_crash_reporting", lambda: calls.append(("global", "crash"))
    )
    app._cleanup()
    app._cleanup()

    assert [method for _, method in calls] == [
        "stop",
        "stop",
        "uninstall",
        "uninstall",
        "shutdown",
        "release",
        "logging",
        "crash",
    ]
    assert calls[:5] == [
        (id(app._health_monitor), "stop"),
        (id(app.tray), "stop"),
        (id(app.mouse_hook), "uninstall"),
        (id(app.kb_hook), "uninstall"),
        (id(app.worker), "shutdown"),
    ]
    assert app._cleanup_done


def test_exit_callback_posts_quit_to_main_message_thread(monkeypatch):
    from qwasda import engine

    posted = []
    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._running = True
    app._message_thread_id = 4242
    app.tray = MagicMock()
    monkeypatch.setattr(
        engine.user32,
        "PostThreadMessageW",
        lambda thread_id, message, wparam, lparam: posted.append(
            (thread_id, message, wparam, lparam)
        ),
    )

    app._request_exit()

    assert not app._running
    assert app._shutdown_reason == "tray exit"
    assert posted == [(4242, engine.WM_QUIT, 0, 0)]
    app.tray.stop.assert_called_once_with()


def test_resume_event_is_forwarded_to_message_thread(monkeypatch):
    from qwasda import engine
    from qwasda.win32 import PBT_APMRESUMEAUTOMATIC, PBT_APMSUSPEND

    app = engine.QwasdaEngine.__new__(engine.QwasdaEngine)
    app._message_thread_id = 4242
    posted = []
    monkeypatch.setattr(
        engine.user32,
        "PostThreadMessageW",
        lambda tid, msg, wparam, lparam: posted.append((tid, msg, wparam, lparam)),
    )

    app._on_power_event(PBT_APMSUSPEND)
    app._on_power_event(PBT_APMRESUMEAUTOMATIC)

    assert posted == [(4242, engine.WM_APP_REARM_HOOKS, PBT_APMRESUMEAUTOMATIC, 0)]


def test_rearm_hooks_resets_state_and_reinstalls_keyboard_before_mouse():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app._rearm_lock = threading.Lock()
    app._hook_hinst = 123
    app.phrase_buffer = MagicMock()
    app.typed_scans = [1]
    app.caret_guard = MagicMock()
    events = []

    class Worker:
        def increment_seq(self):
            events.append("seq")

        def clear_pending(self):
            events.append("pending")

        def clear_autocorrect_undo(self):
            events.append("undo")

    class Hook:
        _install_generation = 7

        def reset_runtime_state(self):
            events.append("reset")

        def uninstall(self):
            events.append("kb-uninstall")

        def install(self, hinst):
            events.append(("kb-install", hinst))
            return True

    class Mouse:
        def uninstall(self):
            events.append("mouse-uninstall")

        def install(self, hinst):
            events.append(("mouse-install", hinst))
            return True

    app.worker = Worker()
    app.kb_hook = Hook()
    app.mouse_hook = Mouse()
    app.tray = None

    assert app._rearm_hooks() is True
    assert events == [
        "seq",
        "pending",
        "undo",
        "reset",
        "mouse-uninstall",
        "kb-uninstall",
        ("kb-install", 123),
        ("mouse-install", 123),
    ]


def test_rearm_hooks_notifies_only_after_real_registration_failures():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app._rearm_lock = threading.Lock()
    app._hook_hinst = 123
    app._rearm_posted = threading.Event()
    app.phrase_buffer = MagicMock()
    app.typed_scans = []
    app.caret_guard = MagicMock()
    app.worker = MagicMock()
    app.tray = MagicMock()
    app._hook_health_check = None

    class FailedHook:
        _install_generation = 1
        _install_last_error = 5

        def reset_runtime_state(self):
            pass

        def uninstall(self):
            pass

        def install(self, _hinst):
            return False

    class HealthyMouse:
        _install_generation = 1
        _install_last_error = None

        def uninstall(self):
            pass

        def install(self, _hinst):
            return True

    app.kb_hook = FailedHook()
    app.mouse_hook = HealthyMouse()

    assert app._rearm_hooks("liveness", ("keyboard",)) is False
    app.tray.notify.assert_called_once_with("Qwasda не змогла відновити input hooks", "Qwasda")


def test_correction_worker_state_lock_is_reentrant():
    from qwasda.hooks import CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    try:
        assert worker._lock.acquire(blocking=False)
        try:
            assert worker._lock.acquire(blocking=False)
            worker._lock.release()
        finally:
            worker._lock.release()
    finally:
        worker.shutdown()


def test_dictionary_loading_finishes_before_input_is_enabled():
    from qwasda.engine import QwasdaEngine

    app = QwasdaEngine.__new__(QwasdaEngine)
    app.dict_loader = MagicMock(dicts_loaded=True)
    app.dict_loader.load_cached_or_async.return_value = False
    logger = MagicMock()

    assert app._prepare_dictionaries(logger) is True
    app.dict_loader.load_cached_or_async.assert_called_once_with()
    app.dict_loader.wait_loaded.assert_called_once_with()
    logger.error.assert_not_called()


def test_first_word_is_corrected_without_prior_phrase_context(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    word_scans = [(scan_by_char[character], False) for character in "zrfcm"]
    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.return_value = False
    dict_loader.contains_uk.side_effect = lambda word: word == "якась"
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(block_en=set(), block_uk=set(), force_en=set(), force_uk=set()),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=False),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replace = MagicMock()
    monkeypatch.setattr(worker, "_replace_single", replace)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        worker._input_seq = 1
        worker._do_auto(
            CorrectionTask(word_scans, LANG_ENGLISH, 0x20, False, seq=1)
        )

        replace.assert_called_once_with(6, "якась", LANG_UKRAINIAN, 0x20, False)
    finally:
        worker.shutdown()


def test_worker_recovers_after_failed_first_task(monkeypatch):
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    process = MagicMock(side_effect=[RuntimeError("first task failed"), None])
    monkeypatch.setattr(worker, "_do_auto", process)
    try:
        first = CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=1)
        second = CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2)
        worker.enqueue(first)
        worker.enqueue(second)
        worker._queue.join()

        assert process.call_count == 2
        assert worker._correcting is False
    finally:
        worker.shutdown()


def test_manual_switch_undoes_autocorrect_before_converting_phrase(monkeypatch):
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    try:
        worker._autocorrect_undo_available = True
        worker._last_autocorrect = ([(30, False)], 0x0409, 0x0422, "ф", 0x20, False)
        undo = MagicMock()
        monkeypatch.setattr(worker, "_undo_autocorrect", undo)
        monkeypatch.setattr(worker, "_replace_phrase", MagicMock())

        worker._do_manual(
            CorrectionTask(
                scans=[],
                layout=0,
                sep_vk=0,
                sep_shifted=False,
                seq=0,
                is_manual=True,
                phrase=[("w", [(30, False)])],
            )
        )

        undo.assert_called_once_with()
        worker._replace_phrase.assert_not_called()
    finally:
        worker.shutdown()


def test_manual_switch_undoes_only_the_last_manual_suffix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {char: scan for scan, char in SCAN_ENG.items()}
    scans = [(scan_by_char[c], False) for c in "papers"]
    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.return_value = True
    dict_loader.contains_uk.return_value = False
    config = MagicMock(
        min_autocorrect_len=2,
        min_en_to_uk=2,
        learning_enabled=False,
        ru_to_uk_enabled=True,
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(force_en=set(), force_uk=set(), block_en=set(), block_uk=set()),
        config=config,
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replace = MagicMock()
    monkeypatch.setattr(worker, "_replace_phrase", replace)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        task = CorrectionTask([], 0, 0, False, 0, is_manual=True, phrase=[("w", scans)])
        worker._do_manual(task)
        assert replace.call_args.args[2] == LANG_ENGLISH

        worker.get_layout = MagicMock(return_value=LANG_ENGLISH)
        worker._do_manual(task)
        assert replace.call_args.args[2] == LANG_UKRAINIAN
        assert replace.call_args.args[1] == len(scans)
    finally:
        worker.shutdown()


def test_replacement_switches_layout_before_separator(monkeypatch):
    from qwasda.hooks import CorrectionWorker
    from qwasda import LANG_UKRAINIAN

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(),
        get_layout_func=MagicMock(return_value=0x0409),
    )
    try:
        events = []
        monkeypatch.setattr("qwasda.hooks.send_backspaces", lambda count: None)
        monkeypatch.setattr(
            "qwasda.hooks.send_unicode_string",
            lambda text: events.append(("text", text)),
        )
        monkeypatch.setattr(
            "qwasda.hooks.set_foreground_layout",
            lambda layout: events.append(("layout", layout)),
        )
        monkeypatch.setattr(
            worker,
            "_send_sep",
            lambda *sep: events.append(("sep", sep)),
        )

        worker._replace_single(3, "дякую", LANG_UKRAINIAN, 0xBF, True)

        assert events == [("layout", LANG_UKRAINIAN), ("text", "дякую"), ("sep", (0xBF, True))]
    finally:
        worker.shutdown()


def test_pending_correction_keeps_short_middle_word_and_target_layout(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=3),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replacements = iter(
        [
            ("\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN),
            (None, None),
            (None, None),
        ]
    )
    batch = MagicMock()
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: next(replacements),
    )
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker._input_seq = 2
        worker._do_auto(
            CorrectionTask(scans("ntgth"), LANG_ENGLISH, 0x20, False, seq=1)
        )
        worker._input_seq = 3
        worker._do_auto(CorrectionTask(scans("ws"), LANG_ENGLISH, 0xBC, False, seq=2))

        assert worker._pending_corrections == [
            (5, "\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN, 0x20, False),
            (2, "\u0446\u0456", LANG_UKRAINIAN, 0xBC, False),
        ]

        worker._do_auto(
            CorrectionTask(scans("next"), LANG_ENGLISH, 0x20, False, seq=3)
        )

        batch.assert_called_once_with(
            [
                (5, "\u0442\u0435\u043f\u0435\u0440", LANG_UKRAINIAN, 0x20, False),
                (2, "\u0446\u0456", LANG_UKRAINIAN, 0xBC, False),
            ],
            4,
            "\u0442\u0443\u0447\u0435",
            LANG_UKRAINIAN,
            0x20,
            False,
            True,
        )
    finally:
        worker.shutdown()


def test_auto_correction_uses_layout_captured_at_word_boundary(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replacement = MagicMock(return_value=(None, None))
    monkeypatch.setattr("qwasda.conversion.autocorrect_replacement", replacement)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker._input_seq = 1
        worker._do_auto(
            CorrectionTask([(0x19, True)], LANG_ENGLISH, 0xBF, True, seq=1)
        )

        assert replacement.call_args.args[1] == LANG_ENGLISH
    finally:
        worker.shutdown()


def test_empty_space_flushes_pending_word_terminated_by_punctuation(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replacements = iter([("Здається", LANG_UKRAINIAN), (None, None)])
    batch = MagicMock()
    sleeper = MagicMock()
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: next(replacements),
    )
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", sleeper)

    try:
        word_scans = [(index, False) for index in range(9)]
        worker._input_seq = 2
        worker._do_auto(
            CorrectionTask(word_scans, LANG_ENGLISH, 0xBF, True, seq=1)
        )
        assert worker._pending_corrections == [
            (9, "Здається", LANG_UKRAINIAN, 0xBF, True)
        ]

        worker._do_auto(
            CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2)
        )

        batch.assert_called_once_with(
            [(9, "Здається", LANG_UKRAINIAN, 0xBF, True)],
            0,
            "",
            LANG_UKRAINIAN,
            0x20,
            False,
            True,
        )
        assert worker._pending_corrections == []
        sleeper.assert_called_once_with(0.03)
    finally:
        worker.shutdown()


def test_later_layout_context_converts_ambiguous_phrase_prefix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "ye"
    dict_loader.contains_uk.side_effect = lambda word: word in {"ну", "час"}
    learning = MagicMock(
        block_en=set(),
        block_uk=set(),
        force_en=set(),
        force_uk=set(),
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        tasks = [
            CorrectionTask(scans("ye"), LANG_ENGLISH, 0xBF, True, seq=1),
            CorrectionTask([], LANG_ENGLISH, 0x20, False, seq=2),
            CorrectionTask(scans("zrbcm"), LANG_ENGLISH, 0x20, False, seq=3),
            # Physical ``xfc`` reads as ``час`` after the user/application has
            # switched to Ukrainian, confirming the language of the prefix.
            CorrectionTask(scans("xfc"), LANG_UKRAINIAN, 0x20, False, seq=4),
        ]
        for task in tasks:
            worker._input_seq = task.seq
            worker._do_auto(task)

        batch.assert_called_once_with(
            [
                (2, "ну", LANG_UKRAINIAN, 0xBF, True),
                (0, "", LANG_UKRAINIAN, 0x20, False),
                (5, "якись", LANG_UKRAINIAN, 0x20, False),
            ],
            3,
            "час",
            LANG_UKRAINIAN,
            0x20,
            False,
            True,
        )
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_manual_switch_learns_ambiguous_dictionary_word():
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    word_scans = [(scan_by_char[character], False) for character in "ye"]
    learning = MagicMock()
    learning.learn_valid_word.return_value = True
    worker = CorrectionWorker(
        dict_loader=MagicMock(dicts_loaded=True),
        learning=learning,
        config=MagicMock(min_autocorrect_len=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    try:
        worker._learn_from_phrase([("w", word_scans)], LANG_ENGLISH, LANG_UKRAINIAN)

        learning.learn_valid_word.assert_called_once_with("ну", LANG_UKRAINIAN)
        learning.save.assert_called_once_with()
    finally:
        worker.shutdown()


def test_layout_change_does_not_rewrite_valid_mixed_language_prefix(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "ye"
    dict_loader.contains_uk.side_effect = lambda word: word in {"ну", "час"}
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=MagicMock(block_en=set(), block_uk=set(), force_en=set(), force_uk=set()),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_batch", batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        worker._input_seq = 1
        worker._do_auto(CorrectionTask(scans("ye"), LANG_ENGLISH, 0x20, False, seq=1))
        worker._input_seq = 2
        worker._do_auto(CorrectionTask(scans("xfc"), LANG_UKRAINIAN, 0x20, False, seq=2))

        batch.assert_not_called()
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_late_english_name_does_not_rewrite_valid_ukrainian_sentence(monkeypatch):
    from qwasda import LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}

    def scans(text):
        return [(scan_by_char[character], False) for character in text]

    dict_loader = MagicMock(dicts_loaded=True)
    dict_loader.contains_en.side_effect = lambda word: word == "wt"
    dict_loader.contains_uk.side_effect = lambda word: word in {"це", "слово"}
    learning = MagicMock(
        block_en=set(),
        block_uk=set(),
        force_en={"clanfolk"},
        force_uk=set(),
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_UKRAINIAN),
    )
    replace_single = MagicMock()
    replace_batch = MagicMock()
    monkeypatch.setattr(worker, "_replace_single", replace_single)
    monkeypatch.setattr(worker, "_replace_batch", replace_batch)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)
    try:
        tasks = [
            CorrectionTask(scans("wt"), LANG_UKRAINIAN, 0x20, False, seq=1),
            CorrectionTask(scans("ckjdj"), LANG_UKRAINIAN, 0x20, False, seq=2),
            CorrectionTask(scans("clanfolk"), LANG_UKRAINIAN, 0x20, False, seq=3),
        ]
        for task in tasks:
            worker._input_seq = task.seq
            worker._do_auto(task)

        replace_batch.assert_not_called()
        replace_single.assert_called_once_with(
            len("clanfolk") + 1, "clanfolk", 0x0409, 0x20, False
        )
        assert worker._deferred_prefix == []
    finally:
        worker.shutdown()


def test_keyboard_hook_enqueues_empty_space_after_punctuation(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, WM_KEYDOWN

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 7
    phrase_buffer = MagicMock()
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=phrase_buffer,
        caret_guard=caret_guard,
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    event = KBDLLHOOKSTRUCT(vkCode=0x20, scanCode=0x39, flags=0, time=0)

    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(event))

    task = worker.enqueue.call_args.args[0]
    assert task.scans == []
    assert task.layout == LANG_ENGLISH
    assert task.sep_vk == 0x20
    assert task.seq == 7
    assert task.input_reserved is False
    worker.reserve_input.assert_not_called()


def test_keyboard_hook_suppresses_enter_until_word_is_checked(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_RETURN, WM_KEYDOWN

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 9
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    phrase_buffer = MagicMock()
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=phrase_buffer,
        caret_guard=caret_guard,
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    hook._typed_scans = [(0x19, True), (0x26, False), (0x21, False)]
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    event = KBDLLHOOKSTRUCT(vkCode=VK_RETURN, scanCode=0x1C, flags=0, time=0)

    result = hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(event))

    assert result == 1
    task = worker.enqueue.call_args.args[0]
    assert task.sep_vk == VK_RETURN
    assert task.separator_suppressed is True
    assert task.input_reserved is False
    phrase_buffer.clear.assert_called_once_with()
    phrase_buffer.add_sep.assert_not_called()


def test_suppressed_enter_is_replayed_once_after_correction(monkeypatch):
    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.hooks import CorrectionTask, CorrectionWorker
    from qwasda.win32 import VK_RETURN

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=False),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    replacement = MagicMock(return_value=("Здається", LANG_UKRAINIAN))
    replace_single = MagicMock()
    sleeper = MagicMock()
    monkeypatch.setattr("qwasda.conversion.autocorrect_replacement", replacement)
    monkeypatch.setattr(worker, "_replace_single", replace_single)
    monkeypatch.setattr("qwasda.hooks.time.sleep", sleeper)
    scans = [(index, False) for index in range(9)]

    try:
        worker._input_seq = 4
        worker._do_auto(
            CorrectionTask(
                scans,
                LANG_ENGLISH,
                VK_RETURN,
                False,
                seq=4,
                separator_suppressed=True,
            )
        )

        replace_single.assert_called_once_with(
            9, "Здається", LANG_UKRAINIAN, VK_RETURN, False
        )
        sleeper.assert_not_called()
    finally:
        worker.shutdown()


def test_suppressed_enter_is_replayed_once_for_valid_word(monkeypatch):
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import CorrectionTask, CorrectionWorker
    from qwasda.win32 import VK_RETURN

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    send_sep = MagicMock()
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: (None, None),
    )
    monkeypatch.setattr(worker, "_send_sep", send_sep)
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker._input_seq = 5
        worker._do_auto(
            CorrectionTask(
                [(0x23, False), (0x12, False)],
                LANG_ENGLISH,
                VK_RETURN,
                False,
                seq=5,
                separator_suppressed=True,
            )
        )

        send_sep.assert_called_once_with(VK_RETURN, False)
    finally:
        worker.shutdown()


def test_keyboard_hook_does_not_reserve_input_at_first_word_boundary():
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook

    worker = MagicMock()
    worker._input_seq = 11
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(),
        enabled_flag=threading.Event(),
        get_layout_func=MagicMock(),
    )
    scans = [(0x19, True), (0x26, False), (0x21, False)]

    hook._enqueue_auto(scans, LANG_ENGLISH, 0xBF, True)

    worker.reserve_input.assert_not_called()
    task = worker.enqueue.call_args.args[0]
    assert task.scans == scans
    assert task.seq == 11
    assert task.input_reserved is False


def test_keyboard_hook_keeps_layout_from_first_letter_when_layout_changes(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_SHIFT, WM_KEYDOWN

    scan_by_char = {character: scan for scan, character in SCAN_ENG.items()}
    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 12
    caret_guard = MagicMock()
    caret_guard.on_word_break.return_value = False
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=caret_guard,
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr(
        "qwasda.hooks.user32.GetKeyState",
        lambda vk: 0x8000 if vk == VK_SHIFT else 0,
    )

    first_letter = KBDLLHOOKSTRUCT(
        vkCode=ord("Z"), scanCode=scan_by_char["z"], flags=0, time=0
    )
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(first_letter))
    assert hook._word_layout == LANG_ENGLISH

    expected_scans = [
        (scan_by_char["z"], True),
        (scan_by_char["r"], False),
        (scan_by_char["o"], False),
        (scan_by_char["j"], False),
    ]
    hook._typed_scans = list(expected_scans)
    get_layout.return_value = LANG_UKRAINIAN
    space = KBDLLHOOKSTRUCT(vkCode=0x20, scanCode=0x39, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(space))

    task = worker.enqueue.call_args.args[0]
    assert task.layout == LANG_ENGLISH
    assert task.scans == expected_scans
    assert get_layout.call_count == 1


def test_keyboard_hook_captures_first_letter_immediately_after_alt_release(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.conversion import SCAN_ENG
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_LMENU, WM_KEYDOWN, WM_KEYUP

    worker = MagicMock()
    worker._correcting = False
    worker._input_seq = 13
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr("qwasda.hooks.user32.GetKeyState", lambda vk: 0)

    alt = KBDLLHOOKSTRUCT(vkCode=VK_LMENU, scanCode=0x38, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(alt))
    hook._hook_proc(0, WM_KEYUP, ctypes.addressof(alt))

    scan_y = next(scan for scan, character in SCAN_ENG.items() if character == "y")
    first_letter = KBDLLHOOKSTRUCT(vkCode=ord("Y"), scanCode=scan_y, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(first_letter))

    assert hook._typed_scans == [(scan_y, False)]
    assert hook._word_layout == LANG_ENGLISH


def test_keyboard_hook_restores_word_layout_after_backspace_edit(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH, LANG_UKRAINIAN
    from qwasda.conversion import SCAN_UKR
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_BACK, WM_KEYDOWN

    scan_by_char = {character: scan for scan, character in SCAN_UKR.items()}
    worker = MagicMock(_correcting=False, _input_seq=20)
    enabled = threading.Event()
    enabled.set()
    get_layout = MagicMock(return_value=LANG_ENGLISH)
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=get_layout,
    )
    hook._typed_scans = [
        (scan_by_char["л"], False),
        (scan_by_char["о"], False),
        (scan_by_char["г"], False),
    ]
    hook._word_layout = LANG_UKRAINIAN
    restored = []
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)
    monkeypatch.setattr("qwasda.hooks.set_foreground_layout", restored.append)
    monkeypatch.setattr("qwasda.hooks.user32.GetKeyState", lambda vk: 0)

    backspace = KBDLLHOOKSTRUCT(vkCode=VK_BACK, scanCode=0x0E, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(backspace))

    assert hook._typed_scans == [
        (scan_by_char["л"], False),
        (scan_by_char["о"], False),
    ]
    assert restored == [LANG_UKRAINIAN]

    get_layout.return_value = LANG_UKRAINIAN
    letter = KBDLLHOOKSTRUCT(
        vkCode=ord("H"), scanCode=scan_by_char["р"], flags=0, time=0
    )
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(letter))

    assert hook._typed_scans[-1] == (scan_by_char["р"], False)
    assert restored == [LANG_UKRAINIAN]


def test_win_space_layout_switch_preserves_deferred_phrase_context(monkeypatch):
    import ctypes

    from qwasda import LANG_ENGLISH
    from qwasda.hooks import DoubleTapDetector, KeyboardHook
    from qwasda.win32 import KBDLLHOOKSTRUCT, VK_LWIN, VK_SPACE, WM_KEYDOWN

    worker = MagicMock(_correcting=False, _input_seq=0)
    enabled = threading.Event()
    enabled.set()
    hook = KeyboardHook(
        worker=worker,
        phrase_buffer=MagicMock(),
        caret_guard=MagicMock(),
        double_tap=DoubleTapDetector(),
        config=MagicMock(auto_correct_enabled=True, double_tap_window=0.4),
        enabled_flag=enabled,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    monkeypatch.setattr(hook, "_foreground_changed", lambda: False)
    monkeypatch.setattr("qwasda.hooks._call_next_hook", lambda *args: 0)

    win = KBDLLHOOKSTRUCT(vkCode=VK_LWIN, scanCode=0x5B, flags=0, time=0)
    space = KBDLLHOOKSTRUCT(vkCode=VK_SPACE, scanCode=0x39, flags=0, time=0)
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(win))
    hook._hook_proc(0, WM_KEYDOWN, ctypes.addressof(space))

    worker.clear_pending.assert_not_called()


def test_worker_boundary_task_does_not_block_input(monkeypatch):
    from qwasda import LANG_ENGLISH
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    worker = CorrectionWorker(
        dict_loader=MagicMock(),
        learning=MagicMock(),
        config=MagicMock(min_autocorrect_len=2, min_en_to_uk=2),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    monkeypatch.setattr(
        "qwasda.conversion.autocorrect_replacement",
        lambda *args: (None, None),
    )
    monkeypatch.setattr("qwasda.hooks.time.sleep", lambda _seconds: None)

    try:
        worker.enqueue(
            CorrectionTask(
                [(0x19, True)],
                LANG_ENGLISH,
                0x20,
                False,
                seq=0,
                    input_reserved=False,
                )
            )
        worker._queue.join()
    finally:
        worker.shutdown()


def test_mouse_click_in_empty_input_resets_context_without_suppressing_first_word():
    from qwasda.hooks import MouseHook, PhraseBuffer

    phrase_buffer = PhraseBuffer()
    worker = MagicMock()
    keyboard_hook = MagicMock()
    keyboard_hook._typed_scans = []
    caret_guard = MagicMock()
    mouse_hook = MouseHook(phrase_buffer, worker, keyboard_hook, caret_guard)

    mouse_hook._reset_input_context()

    worker.increment_seq.assert_called_once_with()
    keyboard_hook.clear_typed_scans.assert_called_once_with()
    assert phrase_buffer.copy() == []
    worker.clear_pending.assert_called_once_with()
    worker.clear_autocorrect_undo.assert_called_once_with()
    caret_guard.on_focus_change.assert_called_once_with()
    caret_guard.on_nav.assert_not_called()


def test_mouse_click_with_stale_typed_context_allows_first_word_correction():
    from qwasda.hooks import MouseHook, PhraseBuffer

    phrase_buffer = PhraseBuffer()
    phrase_buffer.add_letter(0x10, False)
    worker = MagicMock()
    keyboard_hook = MagicMock()
    keyboard_hook._typed_scans = [(0x10, False)]
    caret_guard = MagicMock()
    mouse_hook = MouseHook(phrase_buffer, worker, keyboard_hook, caret_guard)

    mouse_hook._reset_input_context()

    keyboard_hook.clear_typed_scans.assert_called_once_with()
    assert phrase_buffer.copy() == []
    caret_guard.on_focus_change.assert_called_once_with()
    caret_guard.on_nav.assert_not_called()
