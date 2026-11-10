"""M8 isolated-profile integration checks.

Each case loads a real profile (ConfigManager + LearningManager) from a
temporary APPDATA tree, loads the shipped dictionaries from a temporary
LOCALAPPDATA cache, and then runs the actual correction-decision path: the
real ``CorrectionWorker._do_auto`` pipeline against an in-memory editor
double.  No hooks are installed, no SendInput is issued, and the user's
real Roaming/Local AppData directories are never touched, because the
profile path overrides live only inside ``monkeypatch``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qwasda import learning as learning_module
from qwasda.config import ConfigManager
from qwasda.dicts import DictionaryLoader
from qwasda.hooks import CorrectionTask, CorrectionWorker, _StaleReplacement
from qwasda.learning import LearningManager
from qwasda.win32 import (
    LANG_ENGLISH,
    LANG_RUSSIAN,
    LANG_UKRAINIAN,
    InputContext,
)

_REPO_DATA = Path(__file__).resolve().parents[1] / "data"
_EN_TO_SCAN = {
    "h": 0x23,
    "g": 0x22,
    "b": 0x30,
    "d": 0x20,
    "s": 0x1F,
    "n": 0x31,
    "e": 0x12,
    "r": 0x13,
    "u": 0x16,
    "l": 0x26,
    "o": 0x18,
}
_SPACE = 0x20
_GHBDSON_SCANS = [(_EN_TO_SCAN[c], False) for c in "ghbdsn"]
_HELLO_SCANS = [(_EN_TO_SCAN[c], False) for c in "hello"]
_EUE_SCANS = [(_EN_TO_SCAN[c], False) for c in "eue"]
_RUDDSH_SUFFIX = "руддщ"
_PRYVIT = "привіт"
_BLOCKED_PROFILE = {"block_en": ["ghbdsn"], "block_uk": [_RUDDSH_SUFFIX]}


def _build_dict_loader(local_root: Path) -> DictionaryLoader:
    """Real DictionaryLoader using only the test-local cache directory."""

    loader = DictionaryLoader(str(_REPO_DATA))
    loader._cache_dir = lambda: local_root / "Qwasda" / "cache"
    loader.load()
    assert loader.dicts_loaded
    return loader


@pytest.fixture
def isolated_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a disposable APPDATA/LOCALAPPDATA environment per test."""

    roaming = tmp_path / "roaming"
    local = tmp_path / "local"
    roaming.mkdir()
    local.mkdir()
    app_dir = roaming / "Qwasda"
    app_dir.mkdir()
    previous_app_data = os.environ.get("APPDATA")
    previous_local_app_data = os.environ.get("LOCALAPPDATA")
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    try:
        yield app_dir
    finally:
        if previous_app_data is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = previous_app_data
        if previous_local_app_data is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = previous_local_app_data


@pytest.fixture(scope="module")
def dict_loader(tmp_path_factory: pytest.TempPathFactory) -> DictionaryLoader:
    root = tmp_path_factory.mktemp("qwasda-e2e-dict")
    return _build_dict_loader(root)


def run_decision(
    loader: DictionaryLoader,
    learning: LearningManager,
    layout: int,
    scans: list[tuple[int, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> str | None:
    """Drive real CorrectionWorker._do_auto with a stubbed editor and read it."""

    from qwasda import hooks as hooks_module

    text = _on_screen_text(layout, scans) + " "
    caret = len(text)
    worker = CorrectionWorker(
        dict_loader=loader,
        learning=learning,
        config=MagicMock(
            min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=False, ru_to_uk_enabled=True
        ),
        get_layout_func=MagicMock(return_value=layout),
    )
    try:
        target_layout: list[int] = []
        replacements: list[str] = []

        def context(_read_text: bool = False, **_kwargs: object) -> InputContext:
            return InputContext(1, 2, text, caret, caret)

        def set_layout(target: int) -> None:
            target_layout.append(target)

        def replace(_strip: int, payload: str, _sep: tuple[int, bool] = (0, False)) -> None:
            replacements.append(payload)

        monkeypatch.setattr(hooks_module, "get_input_context", context)
        monkeypatch.setattr(hooks_module, "set_foreground_layout", set_layout)
        monkeypatch.setattr(hooks_module, "send_replacement", replace)
        monkeypatch.setattr(worker, "_dispatch_commit", lambda commit: commit())

        task = CorrectionTask(
            scans=scans,
            layout=layout,
            sep_vk=_SPACE,
            sep_shifted=False,
            seq=1,
            sep_text=" ",
            history=text,
            context=context(True),
            caret=caret,
        )
        worker._input_seq = 1
        worker._do_auto(task)
        assert len(replacements) <= 1
        if not replacements:
            assert not target_layout
            return None
        payload = replacements[0]
        return payload[:-1] if payload.endswith(" ") else payload
    finally:
        worker.shutdown()


def _on_screen_text(layout: int, scans: list[tuple[int, bool]]) -> str:
    """Simulated on-screen word before the space (stub editor content)."""

    from qwasda.conversion import scans_to_eng, scans_to_ukr

    if layout in (LANG_UKRAINIAN, LANG_RUSSIAN):
        return scans_to_ukr(scans)
    return scans_to_eng(scans)


def _load_learning(app_dir: Path, blocks: dict[str, list[str]] | None) -> LearningManager:
    if blocks:
        (app_dir / "learned.json").write_text(
            json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
        )
    manager = ConfigManager(app_dir=str(app_dir))
    manager.load()
    return LearningManager(manager.config)


@pytest.fixture
def fresh_learning_state():
    """Reset process-wide learned sets like a fresh Qwasda process."""

    targets = (
        learning_module._force_en,
        learning_module._force_uk,
        learning_module._block_uk,
        learning_module._block_en,
        learning_module._block_ru,
    )
    for target in targets:
        target.clear()
    yield
    for target in targets:
        target.clear()


def test_profile_a_blocked_words_stay_and_eue_still_corrects(
    isolated_profile: Path,
    dict_loader: DictionaryLoader,
    fresh_learning_state,
    monkeypatch: pytest.MonkeyPatch,
):
    """Profile A: block_en/block_uk keep the words; 'eue' still converts."""

    learning = _load_learning(isolated_profile, _BLOCKED_PROFILE)
    assert learning.block_en == {"ghbdsn"}
    assert learning.block_uk == {_RUDDSH_SUFFIX}

    ghbdsn_result = run_decision(dict_loader, learning, LANG_ENGLISH, _GHBDSON_SCANS, monkeypatch)
    hello_result = run_decision(dict_loader, learning, LANG_UKRAINIAN, _HELLO_SCANS, monkeypatch)
    eue_result = run_decision(dict_loader, learning, LANG_ENGLISH, _EUE_SCANS, monkeypatch)

    assert ghbdsn_result is None, "block_en must keep ghbdsn unchanged"
    assert hello_result is None, "block_uk must keep the Ukrainian reading unchanged"
    assert eue_result == "угу", "eue must still convert like in profile B"


def test_profile_b_corrects_both_words_without_blocks(
    isolated_profile: Path,
    dict_loader: DictionaryLoader,
    fresh_learning_state,
    monkeypatch: pytest.MonkeyPatch,
):
    """Profile B: without blocks, ghbdsn → привіт, hello → руддщ."""

    learning = _load_learning(isolated_profile, None)
    assert learning.block_en == set()
    assert learning.block_uk == set()

    ghbdsn_result = run_decision(dict_loader, learning, LANG_ENGLISH, _GHBDSON_SCANS, monkeypatch)
    hello_result = run_decision(dict_loader, learning, LANG_UKRAINIAN, _HELLO_SCANS, monkeypatch)
    eue_result = run_decision(dict_loader, learning, LANG_ENGLISH, _EUE_SCANS, monkeypatch)

    assert ghbdsn_result == _PRYVIT
    assert hello_result == "hello"
    assert eue_result == "угу"


def test_undo_loop_blocks_original_ghbdsn_after_autocorrect(
    isolated_profile: Path,
    dict_loader: DictionaryLoader,
    fresh_learning_state,
    monkeypatch: pytest.MonkeyPatch,
):
    """Auto-correct, manual undo, and the next auto-correct form one loop."""

    from qwasda import hooks as hooks_module

    config_manager = ConfigManager(app_dir=str(isolated_profile))
    config_manager.load()
    learning = LearningManager(config_manager.config)
    text = "ghbdsn "
    caret = len(text)
    current_layout = LANG_ENGLISH
    replacements: list[str] = []
    layout_switches: list[int] = []
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=config_manager.config,
        get_layout_func=lambda _force: current_layout,
    )

    def context(_read_text: bool = False, **_kwargs: object) -> InputContext:
        return InputContext(1, 2, text, caret, caret)

    monkeypatch.setattr(hooks_module, "get_input_context", context)

    def set_layout(layout: int) -> None:
        nonlocal current_layout
        current_layout = layout
        layout_switches.append(layout)

    def replace(strip: int, payload: str, _sep: tuple[int, bool] = (0, False)) -> None:
        nonlocal text, caret
        text = text[:-strip] + payload
        caret = len(text)
        replacements.append(payload)

    monkeypatch.setattr(hooks_module, "set_foreground_layout", set_layout)
    monkeypatch.setattr(hooks_module, "send_replacement", replace)
    monkeypatch.setattr(worker, "_dispatch_commit", lambda commit: commit())

    try:
        first_seq = worker.increment_seq()
        worker._do_auto(
            CorrectionTask(
                scans=list(_GHBDSON_SCANS),
                layout=LANG_ENGLISH,
                sep_vk=_SPACE,
                sep_shifted=False,
                seq=first_seq,
                context=context(True),
                history=text,
                caret=caret,
                sep_text=" ",
            )
        )
        assert text == f"{_PRYVIT} "
        assert replacements == [f"{_PRYVIT} "]
        assert layout_switches == [LANG_UKRAINIAN]
        assert worker._autocorrect_undo_available is True

        manual_seq = worker.increment_seq()
        worker._do_manual(
            CorrectionTask(
                scans=[],
                layout=LANG_UKRAINIAN,
                sep_vk=0,
                sep_shifted=False,
                seq=manual_seq,
                is_manual=True,
                context=context(True),
                history=text,
                caret=caret,
            )
        )
        assert text == "ghbdsn "
        assert replacements == [f"{_PRYVIT} ", "ghbdsn "]
        assert layout_switches == [LANG_UKRAINIAN, LANG_ENGLISH]
        learned_path = isolated_profile / "learned.json"
        assert learned_path.resolve().is_relative_to(isolated_profile.resolve())
        learned = json.loads(learned_path.read_text(encoding="utf-8"))
        assert learned["block_en"] == ["ghbdsn"]

        next_seq = worker.increment_seq()
        worker._do_auto(
            CorrectionTask(
                scans=list(_GHBDSON_SCANS),
                layout=LANG_ENGLISH,
                sep_vk=_SPACE,
                sep_shifted=False,
                seq=next_seq,
                context=context(True),
                history=text,
                caret=caret,
                sep_text=" ",
            )
        )
        assert text == "ghbdsn "
        assert replacements == [f"{_PRYVIT} ", "ghbdsn "]
        assert layout_switches == [LANG_UKRAINIAN, LANG_ENGLISH]
    finally:
        worker.shutdown()


def test_stale_correction_logs_metadata_without_user_text(
    isolated_profile: Path,
    dict_loader: DictionaryLoader,
    fresh_learning_state,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """The skipped-correction log carries only queue and task metadata."""

    learning = _load_learning(isolated_profile, None)
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=MagicMock(
            min_autocorrect_len=2,
            min_en_to_uk=2,
            learning_enabled=False,
            ru_to_uk_enabled=True,
        ),
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    task = CorrectionTask(
        scans=[(0x22, False), (0x23, False), (0x30, False)],
        layout=LANG_UKRAINIAN,
        sep_vk=_SPACE,
        sep_shifted=False,
        seq=7,
        is_manual=True,
        history="private-user-text",
        generation=5,
        caret=3,
        require_boundary=True,
        sep_text="private-separator",
    )
    worker._input_seq = 8
    worker._context_generation = 6
    caplog.set_level(logging.INFO, logger="qwasda.correction")

    def stale(_task: CorrectionTask) -> None:
        raise _StaleReplacement("test stale range")

    monkeypatch.setattr(worker, "_do_manual", stale)

    try:
        worker.enqueue(task)
        worker._queue.join()
    finally:
        worker.shutdown()

    records = [
        record
        for record in caplog.records
        if record.name == "qwasda.correction"
        and record.getMessage() == "Correction skipped: test stale range"
    ]
    assert len(records) == 1
    extra = records[0].__dict__
    assert extra["input_seq"] == 8
    assert extra["context_generation"] == 6
    assert extra["task_seq"] == 7
    assert extra["task_generation"] == 5
    assert extra["caret"] == 3
    assert extra["require_boundary"] is True
    assert extra["scan_count"] == 3
    assert extra["layout"] == LANG_UKRAINIAN
    assert extra["manual"] is True
    assert "private-user-text" not in repr(extra)
    assert "private-separator" not in repr(extra)


def test_editor_should_accept_punctuation_after_word(
    isolated_profile: Path,
    dict_loader: DictionaryLoader,
    fresh_learning_state,
    monkeypatch: pytest.MonkeyPatch,
):
    """Profile B: punctuation-aware boundary still exact in replacement text."""

    learning = _load_learning(isolated_profile, None)
    from qwasda.hooks import CorrectionTask, CorrectionWorker

    text = "ghbdsn,"
    caret = len(text)
    config = MagicMock(
        min_autocorrect_len=2, min_en_to_uk=2, learning_enabled=False, ru_to_uk_enabled=True
    )
    worker = CorrectionWorker(
        dict_loader=dict_loader,
        learning=learning,
        config=config,
        get_layout_func=MagicMock(return_value=LANG_ENGLISH),
    )
    try:
        monkeypatch.setattr(
            "qwasda.hooks.get_input_context",
            lambda _r=False, **_k: InputContext(1, 2, text, caret, caret),
        )
        monkeypatch.setattr("qwasda.hooks.set_foreground_layout", lambda t: None)
        replacements: list[str] = []
        monkeypatch.setattr(
            "qwasda.hooks.send_replacement",
            lambda strip, payload, sep=(0, False): replacements.append(payload),
        )
        monkeypatch.setattr(worker, "_dispatch_commit", lambda commit: commit())
        task = CorrectionTask(
            scans=list(_GHBDSON_SCANS),
            layout=LANG_ENGLISH,
            sep_vk=0xBC,
            sep_shifted=False,
            seq=1,
            sep_text=",",
            history=text,
            context=InputContext(1, 2, text, caret, caret),
            caret=caret,
        )
        worker._input_seq = 1
        worker._do_auto(task)
        assert replacements, "correction must still run with punctuation"
        assert replacements[0].endswith(","), "punctuation must remain in payload"
    finally:
        worker.shutdown()
