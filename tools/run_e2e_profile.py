"""Launch Qwasda with an isolated test profile.

Usage:
    python tools/run_e2e_profile.py C:\\tools\\qwasda-e2e-profile --preflight
    python tools/run_e2e_profile.py C:\\tools\\qwasda-e2e-profile --run [APP_COMMAND ...]
    python tools/run_e2e_profile.py C:\\tools\\qwasda-e2e-profile --cleanup

Creates or refreshes a self-contained profile directory (config.json,
learned.json) and starts Qwasda with a narrowed set of environment overrides
(APPDATA/LOCALAPPDATA/TEMP/TMP) so the app can never touch the user's real
Qwasda AppData or the system temp directory.  ``--preflight`` runs the
hookless headless check for the two controlled E2E scenarios without
launching the app itself.  ``--cleanup`` deletes only the given profile tree.
Starting the real app requires the explicit ``--run`` flag (with no
APP_COMMAND it launches ``python -m qwasda`` from this project; with an
APP_COMMAND such as ``dist\\Qwasda\\Qwasda.exe`` it runs that binary), so a
bare invocation can never silently install live keyboard hooks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _load_profile(
    profile_dir: Path, config: dict[str, object], learned: dict[str, list[str]]
) -> None:
    app_dir = profile_dir / "roaming" / "Qwasda"
    local_dir = profile_dir / "local"
    temp_dir = profile_dir / "temp"
    for target in (app_dir, local_dir / "Qwasda" / "cache", temp_dir):
        target.mkdir(parents=True, exist_ok=True)
    (app_dir / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (app_dir / "learned.json").write_text(
        json.dumps(learned, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> int:
    if len(sys.argv) >= 2:
        profile = Path(sys.argv[1]).absolute()
        command = sys.argv[2:]
    else:
        sys.stderr.write(__doc__)
        return 1

    repo_root = Path(__file__).resolve().parents[1]
    if profile == repo_root or profile == profile.parent or (profile / "Qwasda.spec").exists():
        # Refuse to treat the repository, a drive root, or another repo-like
        # tree as a disposable profile directory.
        sys.stderr.write(f"Refusing to use {profile} as a disposable profile\n")
        return 3

    if command == ["--cleanup"]:
        cleanup(profile)
        return 0

    profile_preflight = command == ["--preflight"]
    if profile_preflight:
        command = [
            str(Path(sys.executable)),
            str(repo_root / "tools" / "e2e_preflight_child.py"),
        ]
    elif command[:1] == ["--run"]:
        run_command = command[1:]
        if not run_command:
            run_command = [str(Path(sys.executable)), "-m", "qwasda"]
        command = run_command
    else:
        # Refuse anything else: a bare invocation must never become an
        # accidental live launch that installs global keyboard hooks.
        sys.stderr.write(
            "Nothing to do: use --preflight, --cleanup, or explicit --run "
            "to start the app inside the profile.\n"
        )
        return 1

    profile.mkdir(parents=True, exist_ok=True)
    running = profile / ".lock"
    if running.exists():
        sys.stderr.write(f"Profile already running: {running}\n")
        return 2
    running.write_text(str(os.getpid()), encoding="utf-8")

    env = os.environ.copy()
    env["APPDATA"] = str(profile / "roaming")
    env["LOCALAPPDATA"] = str(profile / "local")
    env["TEMP"] = str(profile / "temp")
    env["TMP"] = str(profile / "temp")

    _load_profile(
        profile,
        config=_default_config(),
        learned=_default_learned(),
    )
    try:
        result = subprocess.run(command, cwd=repo_root, env=env, check=False)
    finally:
        running.unlink(missing_ok=True)
    return int(getattr(result, "returncode", 1))


def cleanup(profile_dir: Path) -> None:
    """Delete only the temporary profile tree."""
    shutil.rmtree(profile_dir, ignore_errors=True)


def _default_config() -> dict[str, object]:
    """Fresh profile: stock config values, no learned words."""

    return {}


def _default_learned() -> dict[str, list[str]]:
    """Fresh profile: empty FORCE/BLOCK sets discovered by ConfigManager."""

    return {}


if __name__ == "__main__":
    sys.exit(main())
