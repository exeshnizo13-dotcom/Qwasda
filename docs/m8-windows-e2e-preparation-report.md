# M8 — підготовчий звіт Windows E2E

## Стан коду

- Репозиторій: `F:\Qwasda-M0.4`, гілка `test/m8-windows-e2e`, база `70a75df`
  (M7/F4). Робоче дерево було чистим на момент старту.
- Зміни preparatory-етапу: новий файл `tests/test_m8_preparatory.py`
  (ізольовані перевірки без хуків) і документація в `docs/`.
- Виробничий код і наявні тести не змінювалися.

## Результати автоматизованих перевірок

Виконання: інтерпретатор Python 3.11 з встановленими рантайм-залежностями
проєкту; кеш pytest відключено (`-p no:cacheprovider`).

| Перевірка | Результат |
|---|---|
| Базовий повний набір (до додавання тестів) | `398 passed in 8.60s` |
| Нові ізольовані тести (`tests/test_m8_preparatory.py`) | `9 passed in 0.30s` |
| Фокусний набір (нові + test_phase1 + test_logic + test_phrase_punctuation) | `348 passed in 5.51s` |
| Повний набір (після додавання тестів) | `407 passed in 7.68s` |
| `ruff check tests/test_m8_preparatory.py` | без зауважень |
| `ruff format --check tests/test_m8_preparatory.py` | файл уже сформатований |
| `py_compile` | успішно |
| `black --check` | недоступно: модуль `black` не встановлений у середовищі |

Примітка до lint: репозиторій-незалежний `ruff check .` із сучасним ruff
(0.16.5) показує 8 давніх зауважень у файлах, яких M8 не торкався
(`qwasda/__init__.py`, `qwasda/dicts.py`, `tests/test_logic.py`,
`tests/test_phase1.py`); pre-commit закріплює старіший ruff 0.3.0, тож це
не регресія M8.

Склад нових ізольованих перевірок і чому вони безпечні (без хуків,
без інжекту вводу, без UIA/COM до робочого столу, без зміни розкладки,
без запуску Qwasda і без доступу до AppData):

1. Визначення символу за розкладкою: читання скан-кодів `; : . < >` у
   EN/UK/RU та розв'язок роздільника `_separator_text` для UK/EN
   (`test_physical_boundary_scans_resolve_per_layout`).
2. Синхронність separator/pending/undo: `sep_text` переноситься у текст
   батчу, у source для валідації та у undo (`test_pending_batch_reuses_...`,
   `test_undo_autocorrect_reuses_resolved_separator_text`).
3. Захист від подвійної корекції та сталості: стале покоління контексту
   відкидається до конвертації, друга корекція не входить поки перша
   комітиться, відмінені коміти не виконуються (`test_auto_correction_rejects_stale_generation_before_conversion`,
   `test_auto_correction_cannot_double_apply_while_commit_in_progress`,
   `test_commit_pending_skips_cancelled_request_and_runs_accepted_once`).
4. Збереження Enter/Tab: фізична дія проходить одразу, буфер очищається,
   нічого не стає в чергу і не додається як текст
   (`test_enter_tab_pass_through_clears_buffers_without_enqueue`,
   параметризовано для Enter і Tab; `_hook_proc` викликається напряму
   без встановлення хука).
5. Інвалідація pending: `clear_pending` збільшує покоління перед
   асинхронним споживанням (`test_clear_pending_invalidates_generation_...`).

Що ці тести **не** доводять: реальну доставку клавіш, реальне
`SendInput`, реальне перемикання системної розкладки, таймінг хука і
UIA-поведінку конкретних застосунків. Це і є предмет живого M8-тесту
за `docs/m8-windows-e2e-manual-testing.md`.

## Неперевірене до живого введення

Див. розділ «Сценарії, що залишаються неперевіреними до живого
введення» у `docs/m8-windows-e2e-manual-testing.md`. Коротко: фізична
доставка Enter/Tab, реальне перемикання розкладки, таймінг подвійного
Ctrl, поля без читабельного тексту, і відома непідтримана клавіша
UK Shift+3 (`№`).

## Вердикт незалежного Reviewer

**APPROVE WITH CONDITIONS.** Незалежна ревізія (окремий агент GLM-5.3-Flash)
перевірила всі чотири нові файли, повний набір (`407 passed`) та ізольовані
тести (`9 passed`), підтвердила відповідність матриці коду
(`_separator_text`, розгалуження `_hook_proc`, pending/undo, захист
однолітерних, навчання) і збереження ізоляції `F:\Qwasda`.

Застосовані умови:

1. Уточнено scope твердження `ruff check` у звіті (лише нові файли M8,
   окремо зазначені давні зауваження ruff 0.16.5 у файлах поза M8).
2. Уточнено, що `ruff format --check` перевірено саме для
   `tests/test_m8_preparatory.py`.
3. Перед живим тестуванням користувачка має прочитати розділ
   «Якщо щось пішло не так» у `docs/m8-windows-e2e-user-guide.md`.
4. Windows E2E вважається завершеним лише після живого тестування
   користувачки та звіту PASS/FAIL.
