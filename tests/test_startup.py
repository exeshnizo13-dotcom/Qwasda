from __future__ import annotations

from pathlib import Path

from qwasda import startup


def test_legacy_batch_detection_is_limited_to_qwasda(tmp_path):
    qwasda_batch = tmp_path / "qwasda.bat"
    qwasda_batch.write_text('start "" "C:\\Qwasda\\Qwasda.exe"', encoding="utf-8")
    unrelated_batch = tmp_path / "other.bat"
    unrelated_batch.write_text('start "" "C:\\Other\\other.exe"', encoding="utf-8")

    assert startup.legacy_references_qwasda(qwasda_batch)
    assert not startup.legacy_references_qwasda(unrelated_batch)


def test_legacy_batch_detection_handles_missing_file(tmp_path):
    assert not startup.legacy_references_qwasda(tmp_path / "missing.bat")


def test_remove_if_matches_does_not_touch_unrelated_run_entry(monkeypatch):
    monkeypatch.setattr(startup, "get_command", lambda: '"C:\\Other\\other.exe"')
    called = False

    def fake_set_enabled(enabled: bool, command: str | None = None) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(startup, "set_enabled", fake_set_enabled)
    startup.remove_if_matches(Path("C:\\Qwasda\\Qwasda.exe"))
    assert not called


def test_is_enabled_rejects_stale_qwasda_target(monkeypatch):
    monkeypatch.setattr(startup, "get_command", lambda: '"C:\\Old\\Qwasda.exe"')
    assert startup.is_enabled() is False


def test_repair_stale_registration_preserves_disabled_state(monkeypatch):
    monkeypatch.setattr(startup, "get_command", lambda: None)
    called = False

    def fake_set_enabled(enabled: bool, command: str | None = None) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(startup, "set_enabled", fake_set_enabled)
    assert startup.repair_stale_registration() is False
    assert called is False


def test_repair_stale_qwasda_registration(monkeypatch, tmp_path):
    old = tmp_path / "old" / "Qwasda.exe"
    new = tmp_path / "new" / "Qwasda.exe"
    new.parent.mkdir()
    new.touch()
    command = f'"{old}"'
    calls = []
    monkeypatch.setattr(startup, "get_command", lambda: command)
    monkeypatch.setattr(startup, "current_command", lambda: f'"{new}"')
    monkeypatch.setattr(
        startup,
        "set_enabled",
        lambda enabled, command=None: calls.append((enabled, command)),
    )

    assert startup.repair_stale_registration() is True
    assert calls == [(True, f'"{new}"')]


def test_repair_does_not_rewrite_missing_other_application(monkeypatch, tmp_path):
    old = tmp_path / "old" / "Other.exe"
    monkeypatch.setattr(startup, "get_command", lambda: f'"{old}"')
    monkeypatch.setattr(
        startup,
        "set_enabled",
        lambda *args: (_ for _ in ()).throw(AssertionError()),
    )
    assert startup.repair_stale_registration() is False
