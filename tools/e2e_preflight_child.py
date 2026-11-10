"""Headless preflight for an isolated Qwasda E2E profile.

Run by ``tools/run_e2e_profile.py <profile> --preflight`` with an environment
whose ``APPDATA``/``LOCALAPPDATA``/``TEMP``/``TMP`` already point inside the
temporary profile.  Loads the real configuration, learning and dictionaries,
then drives the real ``CorrectionWorker._do_auto`` path for the two controlled
E2E scenarios.  Global keyboard hooks must never be installed: any call to
``SetWindowsHookEx`` fails this preflight immediately.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from qwasda.config import ConfigManager  # noqa: E402  (path bootstrap ordering)
from qwasda.dicts import DictionaryLoader  # noqa: E402  (path bootstrap ordering)
from qwasda.hooks import CorrectionTask, CorrectionWorker, user32  # noqa: E402
from qwasda.learning import LearningManager  # noqa: E402  (path ordering)
from qwasda.win32 import (  # noqa: E402  (path bootstrap ordering)
    LANG_ENGLISH,
    InputContext,
)

_EN_TO_SCAN = {"g": 0x22, "h": 0x23, "b": 0x30, "d": 0x20, "s": 0x1F, "n": 0x31}
_SPACE = 0x20
_PERIOD = 0xBE
_GHBDSON = [(_EN_TO_SCAN[c], False) for c in "ghbdsn"]

_hook_attempts = 0


def _no_hook_guard(*args: object, **kwargs: object) -> Any:
    global _hook_attempts
    _hook_attempts += 1
    raise RuntimeError("preflight must not install keyboard hooks")


def main() -> int:
    readable_env = dict(os.environ)

    roaming = Path(readable_env["APPDATA"]).resolve()
    local = Path(readable_env["LOCALAPPDATA"]).resolve()
    temp = Path(readable_env["TEMP"]).resolve()
    temp_alias = Path(readable_env["TMP"]).resolve()
    profile = roaming.parent

    if roaming.name != "roaming" or local.name != "local" or temp.name != "temp":
        raise RuntimeError(
            f"preflight expects profile env, got APPDATA={roaming} LOCALAPPDATA={local}"
        )
    if temp.parent != profile or temp_alias.parent != profile:
        raise RuntimeError("TEMP/TMP must resolve inside the isolated profile")

    app_dir = roaming / "Qwasda"
    if not (app_dir / "config.json").exists():
        raise RuntimeError(f"isolated config.json is missing: {app_dir}")
    readable_local = local / "Qwasda" / "cache"
    readable_local.mkdir(parents=True, exist_ok=True)

    user32.SetWindowsHookExW = _no_hook_guard
    user32.SetWindowsHookExA = _no_hook_guard

    manager = ConfigManager(app_dir=str(app_dir))
    manager.load()
    learning = LearningManager(manager.config)
    learned_total = sum(learning.get_stats().values())
    if learned_total != 0:
        raise RuntimeError("controlled E2E profile must start clean (no learned words)")

    loader = DictionaryLoader(str(REPO_ROOT / "data"))
    loader.load()
    if not loader.dicts_loaded:
        raise RuntimeError("shipped dictionaries failed to load in the profile")
    if loader.custom.records:
        raise RuntimeError("controlled E2E profile must start without custom dictionaries")

    worker = CorrectionWorker(
        dict_loader=loader,
        learning=learning,
        config=manager.config,
        get_layout_func=lambda _force: LANG_ENGLISH,
    )
    try:
        replacements: list[str] = []
        editor: dict[str, object] = {"text": "", "caret": 0}

        def context(_read_text: bool = False, **_kwargs: object) -> InputContext:
            text = str(editor["text"])
            caret = int(editor["caret"])  # type: ignore[arg-type]
            return InputContext(1, 2, text, caret, caret)

        def replace(strip: int, payload: str, _sep: tuple[int, bool] = (0, False)) -> None:
            del strip
            replacements.append(payload)

        from qwasda import hooks as hooks_module  # noqa: ARC0001  # local import

        hooks_module.get_input_context = context
        hooks_module.set_foreground_layout = lambda target: None
        hooks_module.send_replacement = replace
        worker._dispatch_commit = lambda commit: commit()

        def run_task(
            scans: list[tuple[int, bool]], sep_vk: int, sep_text: str, history: str
        ) -> None:
            editor["text"] = history
            editor["caret"] = len(history)
            worker._input_seq = 1
            worker._do_auto(
                CorrectionTask(
                    scans=scans,
                    layout=LANG_ENGLISH,
                    sep_vk=sep_vk,
                    sep_shifted=False,
                    seq=1,
                    sep_text=sep_text,
                    history=history,
                    context=InputContext(1, 2, history, len(history), len(history)),
                    caret=len(history),
                )
            )

        run_task(_GHBDSON, _SPACE, " ", "ghbdsn ")
        if replacements != ["привіт "]:
            raise RuntimeError(f"scenario 1 failed: {replacements!r}")
        replacements.clear()

        run_task(_GHBDSON, _PERIOD, ".", "ghbdsn.")
        if replacements != ["привіт."]:
            raise RuntimeError(f"scenario 2 failed: {replacements!r}")
    finally:
        worker.shutdown()
        loader.close()

    if _hook_attempts:
        raise RuntimeError("keyboard hook installation was attempted in preflight")

    sys.stdout.write(f"PREFLIGHT OK profile={profile}\n")
    sys.stdout.write(f"PREFLIGHT OK cache_dir={local / 'Qwasda' / 'cache'}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        sys.stderr.write(f"PREFLIGHT FAIL {error}\n")
        sys.exit(1)
