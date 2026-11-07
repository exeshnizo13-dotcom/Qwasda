# M0.5 — проєктні субагенти Qwasda

## M0.5.1 — узгоджені моделі

Для проєктної конфігурації призначено такі моделі:

| Роль | Exact model ID |
| --- | --- |
| Main / Coordinator | `opencode-go/glm-5.3-flash` |
| Developer | `opencode-go/deepseek-v4.1-flash` |
| Reviewer | `opencode-go/glm-5.3-flash` |
| Tester | `opencode-go/mimo-v2.6-flash` |

Reviewer потрібно запускати з батьківською сесією в режимі `read-only`. Smoke test підтвердив, що проєктний агент не має окремого технічного sandbox-перемикача. Поле `sandbox_mode` у TOML було проігноровано, а дочірня сесія успадкувала `workspace-write` від координатора.

`model_provider` у проєктному `config.toml` Codex 0.167.0 ігнорує. Для головної моделі достатньо `model`, а глобальний router base URL спрямовує її до потрібного провайдера. Модельні TOML ролей зберігають `model_provider = "codex-router"`.

Для всіх ролей явно встановлено `model_reasoning_effort = "high"`, бо успадкований від координатора `medium` не підтримується DeepSeek V4.1 Flash.

OpenCode Go уже відхиляв `mimo-v2.5` з HTTP 410 і повідомляв, що заміною є `mimo-v2.6-flash`. На момент M0.5.1 запущений Codex Router не мав маршруту `opencode-go/mimo-v2.6-flash`, тому Tester не можна вважати працездатним до оновлення або локальної реєстрації цього маршруту.

Остання помилка запуску головного агента на `opencode-go/deepseek-v4.1-flash` була HTTP 429 `prefill_cap_refused` від OpenCode Go після двох повторів Router. Наступний запит моделі через кілька секунд завершився HTTP 200, тому причина полягала в тимчасовій ємності провайдера.

## M0.5.2 — MiMo route і GLM coordinator

### A. MiMo

Живий каталог OpenCode Go повертає `mimo-v2.6-flash` і `mimo-v2.6-pro`. Router 0.6.0 з commit `930f547d8d8861a47e18a83216e15e73a73aa97c` містить лише застарілі `opencode-go/mimo-v2.5` і `opencode-go/mimo-v2.5-pro`. Для нового `mimo-v2.6-flash` поточний `discover-models` повертає fail-closed причину: Router не знає, чи модель використовує Chat, Messages чи Responses.

Прямий мінімальний запит до `https://opencode.ai/zen/go/v1/chat/completions` завершився HTTP 200, повернув `model: mimo-v2.6-flash` і точний текст `MIMO_CHAT_OK`. Окремий запит із function tool повернув `finish_reason: tool_calls` і валідні аргументи `{"value": 26}`. Отже upstream API і tool calls працюють, а `unrouted_model` є обмеженням локального Router.

Наявний прямий Codex provider `opencode` з базою `https://opencode.ai/inference/openai/v1` для того самого public ID повернув `Model is unavailable`. Він не є безпечною заміною Router-маршруту.

Upstream Router `main` (`1a71b56e526a0718ebafc9be2ef5e29ff004c6b4`) уже містить `config/opencode/go/mimo-v2.6-flash.json` і curation allowlist. Маршрут додано commit `89d2f5c0a003ffc44d85775dcfafc5fd247a09c1`, а metadata виправлено commit `a2e889ea2f62ef958cb63b11c08d82dbdd66cd2a`. Потрібне оновлення Router або мінімальний backport саме цих двох змін, після чого `install` має перегенерувати catalog/LiteLLM routes і перезапустити Router. Потім потрібно повністю перезапустити Codex Desktop. Глобальні файли в M0.5.2 не змінювалися.

### B. GLM

`opencode-go/glm-5.3-flash` має `multi_agent_version = v1`. Router перебуває в режимі `proven`, має 47 моделей у каталозі, але лише вісім native GPT-моделей мають `v2` і потрапляють до загального списку child-model overrides. Глобальний `features.multi_agent_v2.enabled = true` задає V2 для runtime; Router додає свої namespaced collaboration tools. Прапорець `multi_agent_version` у цьому сценарії керує списком загальних child-model overrides, а не наявністю coordinator tool.

Фактичний запуск із головною моделлю `opencode-go/glm-5.3-flash` мав виклики `collaboration__spawn_agent`, `wait_agent` та `interrupt_agent`. GLM створив Reviewer на `opencode-go/glm-5.3-flash` і Developer на `opencode-go/deepseek-v4.1-flash`; обидва отримали окремий контекст, повернули відповідні marker-рядки та були завершені. Sandbox обох сесій був `read-only`, reasoning `high`, файли не змінювалися.

Отже GLM-координатор працює через механізм іменованих custom roles. Попередній висновок про відсутність `spawn_agent` походив із `debug prompt-input`, який не відображав Router-ін'єктовані runtime tools, і не підтвердився фактичним запуском. Окрема зміна Router для GLM не потрібна. Повний погоджений склад усе ще заблокований лише відсутністю маршруту Tester на MiMo V2.6 Flash.

## Середовище

- Codex Desktop 26.1103.32239, build 25471.
- Вбудований Codex CLI 0.167.0-alpha.3.2.
- Codex Router у режимі `proven`. Каталог містить 47 моделей, з них лише вісім native GPT-моделей позначені як spawnable.
- Копія `F:\Qwasda-M0.4`, гілка `config/qwasda-subagents`, база `b86f81e08cc8384b01ac472c56a00f159b7f3c09`.

## Завантаження ролей

Свіжий вбудований CLI із процесною довірою до `F:\Qwasda-M0.4` показав custom roles у схемі `spawn_agent` з такими fixed model ID:

```text
developer=opencode-go/deepseek-v4.1-flash
reviewer=opencode-go/glm-5.3-flash
tester=opencode-go/mimo-v2.6-flash
```

Проєктна головна модель `opencode-go/glm-5.3-flash` окремо пройшла HTTP 200 через Router. Проєктний ліміт одночасних субагентів дорівнює двом.

## Результати smoke test

1. Developer: успішно. Дочірня сесія `01a1b6bb-435c-73f2-80d9-ed3b65ff519a` використала `opencode-go/deepseek-v4.1-flash`, прочитала `manual_word_learnable` і `_learn_from_phrase` та повернула, що обов’язкове словникове підтвердження EN OEM уже виконується. Файли не змінювалися.
2. Tester: делегування створено, але модель відхилена до запуску тесту. Router повернув HTTP 400 `unrouted_model` для `opencode-go/mimo-v2.6-flash`. Заміни моделі не було. Окремий контрольний запуск того самого тесту головним агентом завершився `1 passed in 9.11s`.
3. Reviewer: успішно в read-only батьківській сесії. Дочірня сесія `01a1b6c7-e9fb-79b2-b2c6-c67412a34288` використала `opencode-go/glm-5.3-flash`, незалежно виконала `git diff --exit-code b86f81e -- qwasda tests data AGENTS.md` і `git diff --check`, та повернула `APPROVE` з посиланнями на `qwasda/hooks.py:1122-1131` та `qwasda/conversion.py:526-546`.

## Обмеження Router

`opencode-go/glm-5.3-flash` зараз має `multi_agent_version = v1`, тому коли він є головною моделлю, Codex не додає `spawn_agent`. Для перевірки делегування координатором була Router-сумісна native GPT-модель, а дочірні ролі працювали на своїх заданих моделях OpenCode Go. Вимогу мати GLM-5.3-Flash одночасно головною моделлю й координатором можна виконати лише після окремого дозволеного оновлення Router subagent policy або каталогу.

`opencode-go/mimo-v2.6-flash` відсутній у живому каталозі Router. Його потрібно зареєструвати через актуальний каталог Router та перезапустити Router. Глобальні налаштування Router не змінювалися.

## Довіра та дозволи

- `F:\Qwasda-M0.4` відсутній у глобальному списку trusted projects. Для тестів використано лише процесний override. Після нового запуску Desktop користувач має окремо підтвердити довіру до цього каталогу, інакше проєктні ролі й `.codex/config.toml` не завантажуються.
- Окремого технічного `read-only` режиму в custom-agent TOML немає. Reviewer успадковує sandbox координатора. Для reviewer-сесії координатор має запускатися з `--sandbox read-only`.
- Stop hooks та ін’єкція клавіатури не запускалися. Реальні файли навчання й налаштувань Qwasda не використовувалися.

## Останній збій

Попередній запуск головної моделі `opencode-go/deepseek-v4.1-flash` завершився HTTP 429 `prefill_cap_refused` після двох повторів Router. Наступний запит через кілька секунд отримав HTTP 200. Причина полягала в тимчасовій ємності OpenCode Go.

## Стан змін

Підготовлено `.codex/config.toml`, три TOML-файли ролей і цей звіт. Production-код, тести, `F:\Qwasda`, глобальні Codex/Router settings та API-ключ не змінювалися. Коміту, push чи merge не було.

## M0.5.6 — перевірка штатного механізму ролей і fallback smoke tests

Ретельне зіставлення з актуальною документацією (`learn.chatgpt.com/docs/agent-configuration/subagents`) і openai/codex#33244 виконано 2026-11-07.

### Що підтримується

- Підтримана реєстрація кастомних агентів — окремі TOML-файли в `~/.codex/agents` (особисті) або `.codex/agents` (проєктні) з обов'язковими `name`, `description`, `developer_instructions` та опційними `model`, `model_reasoning_effort`. Явна інлайнова реєстрація `[agents.<role>]` усередині самого `config.toml` підтримуваним способом не є: `[agents]` у конфігу визначає лише глобальні налаштування (`enabled`, `max_concurrent_threads_per_session`, `default_subagent_model` тощо).
- `model_provider` у файлі агента — це session setting; зовнішню конфігурацію батьківської сесії (зокрема Router) він не змінює, тому рядки `model_provider = "codex-router"` у ролях є декоративними. Це узгоджується з твердженням про Router у секції **M0.5.1**.
- Керована схема `spawn_agent` у цьому потоці (вбудований CLI 0.167.0-alpha.3.2, Desktop 26.1103.32239, `multi_agent_version v2`) містить лише `task_name`, `message`, `model`, `reasoning_effort`, `fork_turns`. Параметра `agent_type` немає, а рольові інструкції не ін'єктуються: у метаданих усіх трьох дочірніх сесій записано `agent_role: null`, тобто рівень `developer_instructions` із TOML до мережевого запуску не доходить. Це підтверджує обмеження з openai/codex#33244 як миттєвий стан цього рантайму, а не проблему локальних файлів.
- Відкритий коментар до #33244 (2026-09-30, CLI ≥ 0.158 alpha) описує, як `agent_type` у схемі з'являється, коли всі локальні ролі проходять валідацію лоадера (ASCII `nickname_candidates`). У нашому потоці `agent_type` не з'явився, бо корінь проєкту потоку — `F:\Qwasda` без `.codex/agents`; повністю підтриманий механізм ролей вимагає окремого потоку, стартованого в проєкті `F:\Qwasda-M0.4`, з підтвердженою довірою. Це відкладена перевірка, а не результат через обхідний шлях.

### Наказаний fallback (єдина підтверджена поведінка на цей момент)

1. Координатор читає рольовий TOML із `.codex/agents/*.toml`.
2. Визначає погоджену модель і `reasoning_effort = "high"`.
3. Викликає `spawn_agent` з явним `model` і `message`, що містить рольові правила + конкретне завдання.
4. Інструкції, передані у `message`, не є структурованими `developer_instructions`; цей режим і позначається як fallback.
5. TOML ролей залишається єдиним джерелом правил — вручну дублювати їх в інших файлах не потрібно.
6. Фактичну модель перевіряти за журналом Router та метаданими дочірньої сесії, а не за назвою задачі.

### Smoke tests (fallback, 2026-11-07 23:45–23:53 Київ)

| Роль | Цільова модель | Фактична модель за Router | Дочірня сесія | Результат |
| --- | --- | --- | --- | --- |
| Developer (`/root/dev_smoke_m056`) | `opencode-go/deepseek-v4.1-flash` | да, timing 21:46:16–21:47:16Z, усі HTTP 200 | `01a1b7f9-53c9-7c42-935b-79b1f1d3b219` | перевірив root/branch/HEAD/status; прочитав `manual_word_learnable` у `qwasda/conversion.py:526`; звітував код запуску окремого тесту; файлів не змінював |
| Tester (`/root/tester_smoke_m056`) | `opencode-go/mimo-v2.6-flash` | да, timing 21:48:16–21:48:54Z, усі HTTP 200 | `01a1b7fb-a861-7dc3-88b2-0f0d0b8f9b6f` | сформував очікуваний контракт (`assert scans_to_eng(scans("hello")) == "hello"`), виконав `F:\Qwasda\.venv-fix\Scripts\python.exe -B -B -m pytest "tests/test_logic.py::test_eng_reading_is_identity" -q -p no:cacheprovider` → `1 passed in 1.27s`; результат повернув координатору |
| Reviewer (`/root/reviewer_smoke_m056`) | `opencode-go/glm-5.3-flash` | да, timing 21:49:19–21:53:10Z, усі HTTP 200 | `01a1b7fc-c978-70a1-a77d-54bc22b0b6e4` | незалежно прочитав `git status/diff` і всі 5 файлів `.codex/*`, не покладався на звіт Developer, повернув вердикт `APPROVE WITH CONDITIONS` із чотирма умовами та посиланнями на файли |

Усі три дочірні сесії зафіксували `agent_role: null` і не отримали структурованих `developer_instructions`, тобто реалізований саме fallback з рольовими правилами, відтвореними у `message` з TOML. Журнал Router (`C:\Users\exesh\.codex\codex-router\router.log`) у всіх трьох вікнах показав рівно одну модель на роль і не зафіксував `unrouted_model`.

Однією з умов Reviewer було явно зафіксувати обмеження read-only: у smoke-запуску Reviewer успадковував `workspace-write` від батьківського потоку (проєктного технічного перемикача ролей немає), тому read-only поведінка була забезпечена текстом інструкцій + post-check `git status`. Для production-відгуку Reviewer слід запускати у батьківській сесії з read-only sandbox, як і в M0.5.1.

### Умови Reviewer та їх виконання

1. Записано поточний факт: у трьох smoke-сесіях `agent_role = null`, рольові TOML не ін'єктуються, перевизначення `model`/`reasoning_effort` застосовуються; повний штатний механізм залишається предметом подальшої перевірки в новій сесії з проєкту `F:\Qwasda-M0.4`. Виконано.
2. У `developer.toml` додано дослівне формулювання «The role stays read-only until a code task is explicitly authorized». Виконано.
3. У README уточнено, що твердження про `model_provider` належить до секції **M0.5.1**, не M0.5.2-A. Виконано в описі підтримки.
4. Твердження «глобальні налаштування Router не змінювалися» позначено як author-attested: з боку Qwasda воно не перевіряється, контролюється лише станом робочого дерева самого репозиторію Router (остання збережена у M0.5.4). Виконано.

### Передумови для M7/F4

- Координатор має сам щоразу читати `.codex/agents/<role>.toml`, брати з нього модель, effort і правила, і запускати через `spawn_agent` з явним `model` і `message`.
- Фактичну модель кожного запуску звіряти з журналом Router `router.log` (пари `model=...` і таймінги у вікні запуску). Довіряти самозвіту дитини про її модель недопустимо.
- Reviewer запускати лише у батьківській сесії з read-only sandbox. Обов'язкова пост-перевірка `git status` після завершення Reviewer.
- M0.5.6 спирається на поточні сесії multi-agent v2, у яких підтверджено перевизначення моделі/reasoning та окремий контекст дитини. Структуровані `developer_instructions` у цьому потоці ще недоступні; вони потребують подальшої перевірки в новій сесії, запущеній безпосередньо з проєкту `F:\Qwasda-M0.4` (після підтвердження довіри Desktop і валідації ролей лоадером), де, як описано в коментарі до #33244, `agent_type` може з'явитися в схемі.
