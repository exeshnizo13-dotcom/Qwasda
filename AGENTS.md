# Qwasda agent instructions

## 1. Project overview

Qwasda is a Windows keyboard-layout switcher written in Python 3.11+. It supports dictionary-based EN/UK autocorrection, configurable RU-to-UK correction, manual conversion, undo, learned exceptions, custom dictionaries, and tray settings.

The supported source entry point is `python -m qwasda`, which calls `qwasda.__main__.main` and `QwasdaEngine.run`. The console script uses the same function. `Qwasda.spec` builds `launcher.py`, which delegates to that entry point. The root `qwasda.py` is an older monolithic implementation. Trace changes through the modular package and its callers.

## 2. Repository layout

| Path | Responsibility |
| --- | --- |
| `qwasda/engine.py` | Lifecycle, dictionaries-before-hooks initialization, Win32 message loop, hotkeys, recovery, cleanup |
| `qwasda/hooks.py` | Keyboard/mouse hooks, scan and phrase buffers, double-tap detection, caret guard, correction queue, pending batches, guarded replacement, undo |
| `qwasda/conversion.py` | Physical scan mappings, dictionary-based decisions, OEM handling, phrase conversion and manual suffix selection |
| `qwasda/win32.py`, `qwasda/uia_context.py` | Win32 ABI, layout handles, focused text/selection snapshots, UI Automation reader, input injection |
| `qwasda/dicts.py`, `data/` | Built-in gzip dictionaries, manifest, mmap cache and lookup, loading state |
| `qwasda/custom_dicts.py` | Validated user dictionary imports, metadata, enabled lookup snapshots |
| `qwasda/learning.py`, `qwasda/config.py` | Learned FORCE/BLOCK sets, atomic JSON persistence, configuration |
| `qwasda/__init__.py` | Compatibility facade and shared learned sets used by existing callers/tests |
| `qwasda/hotkeys.py`, `qwasda/tray.py`, `qwasda/settings_ui.py` | Configurable shortcuts and user interface |
| `qwasda/health_monitor.py`, `qwasda/single_instance.py`, `qwasda/startup.py` | Hook health, process coordination and startup integration |
| `qwasda/statistics.py`, `qwasda/logging_config.py`, `qwasda/crash_reporting.py` | Aggregate usage data and diagnostics |
| `qwasda/updater.py`, `release.py`, `Qwasda.spec`, `installer/` | Updates, packaging and installation |
| `tests/`, `pyproject.toml`, `Makefile`, `.github/workflows/ci.yml` | Regression tests, tool configuration, development commands and Windows CI |

Read `README.md`, relevant documentation, and the owning implementation before editing. `ROADMAP.md` contains plans whose implementation must be checked against code.

## 3. Safety and Git rules

These are user-mandated working rules.

- Before work, inspect `git rev-parse --show-toplevel`, `git branch --show-current`, `git rev-parse HEAD`, and `git status --short`. Account for tracked and untracked changes separately.
- Preserve the user's uncommitted work. Overwriting, resetting, stashing, or hiding it requires explicit permission.
- Changes to `F:\Qwasda` require separate explicit user permission. Work only in a task-authorized copy. Use an isolated worktree for unfinished user changes and an isolated branch/worktree for risky or large changes. If the source copy must stay untouched, create the worktree from a separate local clone.
- Destructive operations, including `git reset --hard` and forced cleanup, require explicit permission. Push, merge, shared-branch rebase, and force-push each require explicit authorization. A local commit authorizes no publication.
- Create commits only when the task authorizes them. Require a checkpoint commit or Git bundle only when the task calls for one.
- Keep API keys, tokens, personal data, and captured user text out of Git. Obtain separate permission before launching an application instance that installs keyboard hooks or injecting input into the user's desktop.

## 4. Behavioral invariants

### Code-backed behavior to preserve

- **Conversion decisions** — `autocorrect_target` requires loaded dictionaries. Ordinary multi-letter EN/UK decisions preserve valid source words and require a valid target reading. Preserve BLOCK/FORCE precedence, minimum lengths, and separate configurable RU-to-UK behavior. EN-to-UK FORCE overrides involving `UKRAINIAN_OEM_LETTER_SCANS` additionally require dictionary confirmation of the whole Ukrainian reading. Unambiguous multi-letter scan sequences retain learned overrides.
- **Physical keys and OEM ambiguity** — buffers contain scan/shift pairs. Interpret them using the captured source layout and the existing mapping tables. `autocorrect_replacement` tries the whole sequence before its English OEM-splitting fallback. A physical punctuation position can represent a Ukrainian letter.
- **Manual conversion** — double Ctrl is the default trigger and fires on the second clean key release. Preserve configurable triggers and registered hotkeys. `manual_phrase_suffix` selects the final word and eligible space-separated predecessors through `_manual_word_converts_to_target`. Explicit punctuation/Tab separator tokens bound the selection. OEM punctuation inside a scanned word is handled by `manual_word_text`, which receives dictionary context through `convert_phrase`. Preserve manual undo, eligible single-autocorrection undo, and undo invalidation after new input. Automatic batches clear autocorrection undo.
- **Manual OEM fallback and learning** — EN-to-UK manual conversion accepts a dictionary-confirmed whole OEM word, otherwise it preserves English OEM punctuation while converting letter runs. Punctuation-only input stays punctuation. Without loaded dictionaries, trailing OEM punctuation is preserved and leading/internal ambiguous OEM input retains its English source. UK-to-EN and RU-to-UK keep their direct scan mappings. `_learn_from_phrase` checks `manual_word_learnable` before learning EN-to-UK OEM words. Only dictionary-confirmed whole OEM readings qualify for new learning. Ambiguous fallback results are skipped and existing learned entries are retained. Unambiguous letter-only manual conversion remains available without dictionaries.
- **Enter and Tab** — `KeyboardHook._hook_proc` passes the physical key through immediately, skips autocorrection on this boundary, calls `clear_pending`, and clears phrase/word buffers. This path queues no Enter/Tab correction and performs no suppression or replay. A word before Enter/Tab can remain in its original layout. Keep Space/punctuation correction separate from this boundary policy.
- **Concurrency** — `CorrectionWorker` processes a FIFO queue. It prepares and validates replacements off the hook thread, then dispatches commits through `WM_APP_COMMIT_CORRECTION` to the message/hook thread. Keep callback invalidation nonblocking and UIA/COM waits off that thread. Respect cancellation before commit acceptance and completion ownership after acceptance.
- **Freshness and range** — preserve input sequence numbers, context generations, captured source layouts, caret observations, expected visible suffixes, and required word boundaries. `clear_pending` increments the generation and requests buffered-state invalidation. `_commit_replace` validates foreground/focus identity, selection, available UIA element identity, source suffix, caret, sequence, and generation. It rechecks native context and freshness around layout activation before `send_replacement` submits a single input array and checks for incomplete injection. UIA text is read on the worker before dispatch.
- **Pending context** — each `_PendingCorrection` carries visible length, replacement text, target layout, separator vk/shift, and original visible source text (`psource`). `_replace_batch` reconstructs the expected source from those observations for commit validation. Preserve the source layout captured in each task. Both the race append and final flush use the text/layout pair returned by `_pending_passthrough`. Deferred ambiguous prefixes require corroborating context. Navigation, clicks, Enter/Tab, context changes, and stale replacements invalidate buffered state through the existing paths.
- **Pending word preservation** — `_pending_passthrough` preserves known English words, including a recognized core with trailing OEM punctuation, `block_en` source entries, and single-scan English input. It preserves known Ukrainian source words, `block_uk` source entries, and single-scan words in `UK_SINGLE_WORDS`. For other input, it first checks for a dictionary-known target core. When either layout is English, an accepted core conversion renders trailing ambiguous OEM scans as English punctuation. If the core is unknown, a dictionary-known whole target reading can retain those scans as letters, as in `k.,k.` → `люблю`. Otherwise the original source text and source layout are returned. This core-before-whole priority belongs to pending passthrough. Preserve unknown tokens such as `Zzz.`, `hello.world`, and `don't.` alongside independently corrected words.
- **Single-letter behavior** — ordinary autocorrection retains `UK_SINGLE_WORDS`, `EN_SINGLE_WORDS`, BLOCK rules, and the shifted-English-OEM guard. The worker also suppresses English single-letter conversion after a recognized English predecessor. Pending passthrough explicitly protects normative Ukrainian single-letter words through `UK_SINGLE_WORDS`, including when the Ukrainian dictionary lacks them and their Latin readings are dictionary-known. Real-dictionary regressions cover `я`, `а`, `о`, `у`, `і`, `й`, `з`, `є`, `б`, `ж`, and `в`. Ordinary EN-to-UK correction still supports deliberate `z` → `я`. Keep ordinary correction and pending passthrough covered when changing single-letter rules.
- **Dictionaries and learning** — preserve loader states `idle`, `loading`, `ready`, `failed`, and `cancelled`, plus `dicts_loaded`. Startup completes dictionary initialization before installing hooks. Custom dictionaries contribute through the existing loader/manager. Successful eligible manual conversion learns FORCE targets, autocorrection undo learns BLOCK exceptions, and `learned.json` uses temporary-file replacement. Preserve the compatibility facade's shared sets and path overrides.
- **Context and private data** — native Edit/RichEdit snapshots and the separate COM reader provide text/selection context. Unreadable text stays unknown. Native UTF-16 offsets are converted to Python indices. Password text is excluded by the context readers. Configuration and learning use `%APPDATA%\Qwasda`, while diagnostics and caches use `%LOCALAPPDATA%\Qwasda`.

### Layout-dependent punctuation

F4 is implemented. `_separator_text` now resolves boundary punctuation for the Ukrainian and Russian layouts, `CorrectionTask` and `_PendingCorrection` carry the resolved `sep_text`, and commit and undo reuse that text instead of rebuilding it from English vk/shift tables. `tests/test_phase1.py` covers autocorrection, pending batches, undo, the English readings of the same keys, and the Enter boundary in the simulated editor. Real Windows end-to-end verification remains a separate stage, and Shift+3 (the `№` position) is intentionally not mapped yet. The preservation rules below remain acceptance requirements for future work.

### User requirements for future changes

These are acceptance requirements. Verify them in the affected path whenever changing behavior.

- Preserve correctly typed text and adjacent words. Dictionary absence alone is insufficient evidence of a wrong layout. Prefer declining ambiguous automatic conversion where the specific mechanism's contract allows it. Preserve explicitly requested manual conversion.
- Preserve the native actions of physical Enter/Tab exactly once and retain the current policy of skipping autocorrection at these boundaries. Keep key actions distinct from textual `\n`/`\t`, and prevent duplicated events, submissions, replacements, or excessive deletion.
- Revalidate text, caret, focus, context, and target-layout handoff before replacement. Decline stale corrections targeting another field/window. Handle pending batches and races without double application.
- Distinguish unavailable, loading, and failed/corrupt dictionaries from a genuine lookup miss. Preserve custom dictionary support and unknown user words. Automatic deletion of unknown user words requires an explicit user request.
- Preserve the existing OEM learning/FORCE safeguards and exclude erroneous results from any new fallback path. Lexical-shape validation alone cannot establish a fallback result's correctness. Review conversion provenance before adding learning paths.
- Isolate learning/configuration tests with temporary files and patched paths. Protect the user's `learned.json`, custom dictionaries, settings, and other AppData files. Check both `Config.app_dir` and compatibility overrides such as `qwasda.APP_DIR` when exercising persistence.

## 5. Development workflow

1. Read this file, task requirements, relevant documentation, and production callers.
2. Inspect Git state and select an authorized isolated working copy when needed.
3. Reproduce the defect and record baseline behavior/check results before edits.
4. Establish the root cause through the actual entry point and state transitions.
5. Make the smallest complete fix within the task's allowed files.
6. Add regression tests for behavior changes, exercising production paths where practical. Documentation-only work requires documentation/scope validation.
7. Run focused checks and the necessary broader validation below.
8. Compare with the baseline and separate pre-existing failures from regressions.
9. Inspect the final diff and report evidence, risks, and unverified behavior.
10. Commit only when authorized. Keep publication authorization separate.

## 6. Testing and validation

Run commands from the authorized repository root in a Windows development environment. Install development dependencies with `python -m pip install -e ".[dev]"` when needed. The `dev` extra adds the test/lint tooling on top of the runtime dependencies, but it does not install `pytest-cov`, so add it explicitly before reproducing the coverage run.

```powershell
python -m pytest -v --tb=short
python -m ruff check .
python -m black --check .
python -m mypy qwasda
python -m compileall -q qwasda launcher.py
git diff --check
```

`Makefile` defines equivalent `test`, `lint`, and `typecheck` targets. The compileall command is a supplemental syntax check. Include other changed Python files when relevant. Use check-only commands for validation because the pre-commit configuration and formatting targets can rewrite files.

GitHub Actions runs its commands directly against the checked-out tree. On Windows with Python 3.11, 3.12, and 3.13 it installs `requirements.txt` plus `pytest pytest-cov ruff black mypy types-psutil pyinstaller`, then executes `ruff check .`, `black --check .`, `mypy qwasda` and `pytest tests/ -v --cov=qwasda --cov-report=xml`. A dependent Python 3.11 job installs `requirements.txt` and `requirements-release.txt` plus NSIS, builds through `python release.py`, and checks the packaged executable with `--version` and `--smoke-test`.

The local helper `make ci` runs `ruff check .`, `mypy qwasda`, and `pytest -v --tb=short`. GitHub Actions additionally runs Black, coverage instrumentation, and the dependent packaging job. Reproduce these separately with the workflow commands and their prerequisites. The compileall and whitespace checks above are additional local checks. Recheck the workflow/configuration when changing these contracts.

- For conversion/hook changes, start with `tests/test_logic.py`, `tests/test_phase1.py`, and `tests/test_phrase_punctuation.py`. Add `tests/test_uia_context.py`, `tests/test_win32_abi.py`, or dictionary/custom-dictionary tests according to scope. Run the full suite for cross-cutting behavior changes.
- Keep assertions strong. Deleting failing tests requires an explained contract change. Report unavailable tools and existing failures explicitly.
- Record a baseline for the layout-dependent punctuation regression above. Its presence prevents assuming the full suite or CI is green. Keep transient pass/fail totals in the task report.
- Exercise critical regressions through real production classes and entry points where possible. The simulated editor in `tests/test_phase1.py` replaces Windows interaction with mocks. Identify mocked checks separately from real Windows GUI validation.
- Manual E2E requires an actual run and separate permission for hook activation. Record the tested application/build, actions, and observations. `--smoke-test` probes the UIA backend. Record keyboard behavior separately.
- For a new untracked file, also check its whitespace with `git diff --no-index --check -- /dev/null AGENTS.md` or an equivalent untracked-file check. A no-index diff can return 1 for file differences, so inspect whitespace diagnostics separately. Keep test counts and current failures in task reports.

## 7. Reporting and review

Report the root cause, changed files, exact check commands/results, comparison with baseline, risks, and anything unverified. State whether commits or publication occurred. For documentation-only tasks, explain the evidence behind architectural claims and distinguish user policy from implementation behavior.

When independent review is required, provide the diff, reproduction, production-path references, validation evidence, and open questions. The reviewer must verify the author's claims against code and results and investigate disagreements independently. Select reviewers according to the task without fixing a particular model as a required executor.
