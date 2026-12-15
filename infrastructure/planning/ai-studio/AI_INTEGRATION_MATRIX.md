# Матрица официальных интеграций: Codex, Claude Code, SuperGrok

Версия 1.1 · Дата проверки: **2026-12-15** · Проверка выполнена без установки ПО, по документации и исходному коду.

## Статусы

| Значок | Статус | Значение |
|---|---|---|
| ✅ | **Подтверждено** | Есть в официальной документации или в официальном исходном коде провайдера (ссылка указана) |
| ⛔ | **Не поддерживается** | Официальный источник прямо говорит, что нет, или механизма не существует |
| 🧪 | **Требует практического тестирования** | Официальный источник неполон, противоречив, недоступен из среды проверки или есть только вторичные источники. До теста считается **недоступным** |

Тип источника: **[Д]** официальная документация · **[К]** официальный исходный код (публичный репозиторий провайдера) ·
**[В]** вторичный источник (поиск, сторонние руководства; сам по себе для статуса ✅ недостаточен).

### Ограничения проверки

- Страницы `developers.openai.com`, `help.openai.com`, `x.ai`, `docs.x.ai` **недоступны из облачной среды проверки** (DNS/сетевая политика).
  По OpenAI и xAI использованы официальные репозитории на GitHub и выдержки поиска. Все пункты, опирающиеся
  только на [В], помечены 🧪 и подлежат перепроверке в серверной сессии или вручную владельцем.
- Версии CLI на сервере не проверялись (Codex и Grok не установлены, Claude Code — проверить `claude --version`).
- Документация провайдеров меняется. Повторная проверка — **перед I1** и затем ежемесячно (запись в реестре: дата, версия CLI, ссылка).

### Источники

| ID | Источник | Версия / дата |
|---|---|---|
| S-CX1 | github.com/openai/codex — исходный код (`codex-rs/login`, `codex-rs/exec`, `codex-rs/protocol`, `codex-rs/tui/src/status`), `docs/install.md` | коммит `14fbbc5`, 2026-12-15 |
| S-CX2 | developers.openai.com/codex/auth, /codex/noninteractive (ссылки из `docs/` репозитория) | недоступно; содержание по выдержке поиска [В] |
| S-CX3 | help.openai.com/en/articles/12642688 (кредиты для гибкого использования в Plus/Pro), chatgpt.com/codex/pricing | недоступно; выдержка поиска [В] |
| S-CC1 | code.claude.com/docs/en/authentication | прочитано 2026-12-15 |
| S-CC2 | code.claude.com/docs/en/headless | прочитано 2026-12-15 |
| S-CC3 | code.claude.com/docs/en/costs | прочитано 2026-12-15 |
| S-CC4 | code.claude.com/docs/en/legal-and-compliance | прочитано 2026-12-15 |
| S-CC5 | code.claude.com/docs/en/cli-reference, /settings, /settings-reference (частично), /statusline (частично), /remote-control (частично), /setup | прочитано 2026-12-15 |
| S-GK1 | github.com/xai-org/grok-build — `README.md`, `crates/codegen/xai-grok-pager/docs/user-guide/*` (02-authentication, 04-slash-commands, 12-project-rules, 14-headless-mode, 24-monitoring-usage, 25-status-line), `crates/codegen/xai-grok-login` | коммит `2bdd1d6`, 2026-09-29 (репозиторий синхронизируется периодически, может отставать от релиза) |
| S-GK2 | x.ai/cli, docs.x.ai/build/overview, x.ai/news/grok-warp, docs.x.ai FAQ | недоступно; выдержки поиска [В] |

---

## 1. Codex (ChatGPT Plus)

| Вопрос | Статус | Факт | Источник |
|---|---|---|---|
| Официальный CLI | ✅ | Codex CLI (`codex`), открытый код, бинарные релизы | S-CX1 [К] |
| Авторизация через подписку | ✅ | Вход «Sign in with ChatGPT»; конфигурация `forced_login_method = "chatgpt" \| "api"` ограничивает допустимый способ входа | S-CX1 [К] (`ForcedLoginMethod`, `AuthConfig::is_login_method_allowed`) |
| Вход на сервере без браузера | 🧪 | Device-code поток есть в коде (`login/src/device_code_auth.rs`). По выдержке официальной страницы: `codex login --device-auth`, статус beta, **должен быть включён в настройках безопасности ChatGPT**; запасной путь — перенос кэша авторизации с ноутбука | S-CX1 [К], S-CX2 [В] |
| Интерактивный режим | ✅ | TUI `codex` | S-CX1 [К] |
| Неинтерактивный режим | ✅ | `codex exec` | S-CX1 [К] (`exec/`), S-CX2 |
| Linux VPS | ✅ | Ubuntu 20.04+/Debian 10+, RAM от 4 ГБ (рекомендуется 8) | S-CX1 `docs/install.md` [К] |
| Правила автоматизированного запуска | 🧪 | `codex exec` — штатный режим для скриптов. Отдельных правил OpenAI об unattended-использовании подписки в доступных источниках не найдено; проверить условия использования ChatGPT/Codex | S-CX2 [В] |
| Тарификация интерактивного режима (ChatGPT-вход) | ✅/🧪 | Из лимитов плана (окна с `used_percent`, `window_minutes`, `resets_at`); размеры окон для Plus — только [В] | S-CX1 [К] (`RateLimitWindow`), S-CX3 [В] |
| Тарификация `codex exec` с ChatGPT-входом | 🧪 | Ожидается тот же лимит плана; явного официального подтверждения не получено | — |
| Тарификация с API-ключом | ✅ | Оплата по API OpenAI (отдельный баланс) | S-CX1 [К] (`AuthMode::ApiKey`) |
| **Платное продолжение после лимита (credits)** | ✅/🧪 | В протоколе есть `credits {has_credits, unlimited, balance}` и spend control. По выдержке справки OpenAI: после исчерпания лимита **ChatGPT может автоматически тратить уже купленные кредиты**; новые кредиты — по подтверждению покупки или **автопополнению** | S-CX1 [К] (`CreditsSnapshot`), S-CX3 [В] |
| Остаток лимитов и время сброса | ✅ интерактивно / 🧪 машинно | `/status` в TUI показывает лимиты и кредиты (`tui/src/status/rate_limits.rs`). В JSONL-выводе `codex exec` полей лимитов не найдено → для ICC источник **не подтверждён** | S-CX1 [К] |
| Сторонние оркестраторы | 🧪 | Явной политики не найдено. Безопасная трактовка: запускать **немодифицированный официальный `codex`** из своих скриптов; не использовать файлы авторизации в других программах | — |
| Передача задач между агентами | ✅ (через Git) | Codex читает `AGENTS.md`; передача — коммит + файл HANDOVER/checkpoint. Передачи сессии между разными CLI **нет** | S-CX1 `docs/agents_md.md` [К] |

## 2. Claude Code (подписка Claude)

| Вопрос | Статус | Факт | Источник |
|---|---|---|---|
| Официальный CLI | ✅ | `claude` | S-CC5 [Д] |
| Авторизация через подписку | ✅ | «Pro, Max, or Ultra subscription: log in with your claude.ai account»; по умолчанию — подписочный OAuth через `/login` | S-CC1 [Д] |
| Вход на сервере без браузера | ✅ | `claude setup-token` → токен на 1 год в `CLAUDE_CODE_OAUTH_TOKEN`; только Pro/Max/Ultra/Team/Enterprise; **не может устанавливать сессии Remote Control** | S-CC1 [Д] |
| Интерактивный режим | ✅ | TUI `claude` | S-CC5 [Д] |
| Неинтерактивный режим | ✅ | `claude -p` (headless); `--max-budget-usd` — оценка API-расходов в print-режиме | S-CC2, S-CC5 [Д] |
| Linux VPS | ✅ | Ubuntu 20.04+, Debian 10+, Alpine 3.19+, от 4 ГБ RAM | S-CC5 `/setup` [Д] |
| Remote Control | ✅ | Только Pro/Max/Ultra/Team/Enterprise, **API-ключи не поддерживаются**; при истечении входа сессия отключается до повторного входа | S-CC5 [Д] |
| Правила автоматизированного запуска | ✅ с оговоркой | «Advertised usage limits… assume ordinary, individual usage of Claude Code and the Agent SDK» | S-CC4 [Д] |
| Тарификация интерактивного режима (подписка) | ✅ | Лимиты плана (5-часовое и 7-дневное окна) | S-CC5 statusline [Д] |
| Тарификация `claude -p` и Agent SDK при подписочном входе | 🧪 | Официальная страница не даёт явного ответа; формулировки на страницах противоречат друг другу. Вторичные источники расходятся в том, вступило ли в силу отдельное ежемесячное «Agent SDK credit» (план на 15.06.2026, по одному источнику отменён) | S-CC2, S-CC3, S-CC4 [Д]; [В] |
| Тарификация с API-ключом | ✅ | `ANTHROPIC_API_KEY` → оплата Console API; `claude auth login --console` — вход для оплаты по API вместо подписки | S-CC1, S-CC5 [Д] |
| **Платное продолжение после лимита (usage credits)** | ✅ механизм / 🧪 состояние по умолчанию | `/usage-credits` открывает claude.ai → Settings → Usage, где usage credits **включаются и выключаются**; работа после лимита оплачивается сверх плана. Значение по умолчанию в документации не найдено | S-CC3 [Д] |
| Остаток лимитов и время сброса | ✅ | `/usage` — шкалы использования плана. **Машинный источник:** JSON для statusline → `rate_limits.five_hour` / `seven_day`: `used_percentage`, `resets_at` (epoch), только для подписчиков и после первого ответа | S-CC3, S-CC5 [Д] |
| Проверка способа входа | ✅ | `claude auth status` (JSON): `authMethod` ∈ `none`, `claude.ai`, `oauth_token`, `api_key`, `api_key_helper`, `third_party`; `loginExpiresAt` | S-CC5 [Д] |
| Принудительный способ входа | ✅ / 🧪 область действия | `forceLoginMethod` (`claudeai`, `console`, `gateway`), `forceLoginOrgUUID`; документация рекомендует managed settings. При `forceLoginOrgUUID` сессии с `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN`/`apiKeyHelper` блокируются на старте. Действует ли `forceLoginMethod` в пользовательском файле — проверить | S-CC1, S-CC5 [Д] |
| Сторонние оркестраторы | ✅ | OAuth подписки — «for ordinary use of Claude Code and other native Anthropic applications»; запрещено третьим разработчикам предлагать вход claude.ai в своих приложениях или пропускать запросы через подписку «on behalf of their users»; не запрещено «end user signing in to the unmodified Claude Code binary with their own Claude subscription». Для Agent SDK разработчикам рекомендован API-ключ | S-CC4 [Д] |
| Передача задач между агентами | ✅ (через Git) | Claude Code читает `CLAUDE.md` (в нём можно сослаться на `@AGENTS.md`); передача — коммит + checkpoint. Передачи сессии между разными CLI нет | S-CC5 [Д] |

## 3. SuperGrok (Grok Build CLI)

| Вопрос | Статус | Факт | Источник |
|---|---|---|---|
| Официальный CLI | ✅ | **Grok Build** (`grok`), терминальный агент; Linux/macOS/Windows; режимы: интерактивный, headless, ACP | S-GK1 [К/Д] |
| Авторизация через подписку SuperGrok | 🧪 | CLI входит через OAuth `auth.x.ai` (браузер). Что этот вход использует **SuperGrok** — только [В] (новость xAI в выдержке). Есть сообщение об ошибке v2.0.15, отклоняющей legacy-подписку SuperGrok | S-GK1 [Д], S-GK2 [В] |
| Вход на сервере без браузера | ✅ | `grok login --device-auth` (алиас `--device-code`) — «for headless or remote environments» | S-GK1 `02-authentication.md` [Д] |
| Интерактивный режим | ✅ | TUI `grok` | S-GK1 [Д] |
| Неинтерактивный режим | ✅ | `grok -p`, `--output-format json`, `--max-turns`, `--tools`, `--sandbox`, `--permission-mode` | S-GK1 `14-headless-mode.md` [Д] |
| Linux VPS | ✅ | Бинарники для Linux; установщик `x.ai/cli/install.sh` | S-GK1 README [Д] |
| Правила автоматизированного запуска | 🧪 | Для CI/автоматизации документация предлагает **API-ключ** (`XAI_API_KEY`). Допустимость headless с подписочным входом явно не описана | S-GK1 [Д] |
| Тарификация с подписочным входом | 🧪 | По [В]: единый недельный пул использования на все продукты Grok | S-GK2 [В] |
| Тарификация с API-ключом | ✅ | Ключ из console.x.ai, оплата API (отдельный баланс) | S-GK1 [Д], S-GK2 [В] |
| **Платное продолжение / кредиты** | 🧪 | `/usage` (алиас `/cost`): «View credit usage or manage billing», вкладка «Usage limit»; `/usage manage` — управление оплатой. Автоматическое расходование кредитов не подтверждено и не опровергнуто | S-GK1 `04-slash-commands.md` [Д] |
| Остаток лимитов и время сброса | ✅ интерактивно / ⛔ statusline | `/usage` — модальное окно с «account allowance». В statusline сводки лимитов **нет** («a number it cannot source honestly»). `grok usage <session-id>` — токены и стоимость по сессии | S-GK1 [Д] |
| Сторонние оркестраторы | 🧪 | Партнёрские интеграции (Warp, Kilo, Cursor) — по [В]; политики для собственных оркестраторов не найдено | S-GK2 [В] |
| Передача задач между агентами | ✅ (через Git) | Grok читает `AGENTS.md`, а также `CLAUDE.md`, `.claude/CLAUDE.md` и **`~/.claude/`** (совместимость включена по умолчанию) | S-GK1 `12-project-rules.md` [Д] |
| Использование SuperGrok вне CLI (чат, исследования) | ✅ | Ручное использование в приложении | — |

**Вывод по SuperGrok:** до практического теста SuperGrok остаётся **ручным ресурсом**. Grok Build — кандидат в третий агент после теста по §6.

## 4. Риски незаметного перехода на платную тарификацию

Главное требование владельца. Для каждого вектора: механизм, защита, проверка.

| # | Вектор | Механизм (источник) | Защита | Проверка |
|---|---|---|---|---|
| R1 | Codex: ключ в окружении | В `codex exec` ключ из `CODEX_API_KEY` **имеет приоритет над любым другим входом** (комментарий в коде: «API key via env var takes precedence over any other auth method») | `forced_login_method = "chatgpt"` в `~/.codex/config.toml` пользователя агента; в окружении агента нет `CODEX_API_KEY`, `OPENAI_API_KEY`, `CODEX_ACCESS_TOKEN` | Preflight: проверка env; тест I1: с фиктивным ключом в env `codex exec` должен **отказать** при `forced_login_method=chatgpt` 🧪 |
| R2 | Codex: кредиты после лимита | Автоматическое расходование имеющихся кредитов, автопополнение (S-CX3 [В]); `credits` в `/status` (S-CX1) | Владелец: **баланс кредитов 0, автопополнение выключено** (ChatGPT → Settings → Usage). Политика: при лимите агент останавливается | `/status` до и после задачи: `credits.has_credits`/`balance`; ежемесячная сверка счетов |
| R3 | Claude Code: ключи и провайдеры в окружении | Приоритет: Bedrock/Vertex/Foundry → `ANTHROPIC_AUTH_TOKEN` → `ANTHROPIC_API_KEY` → `apiKeyHelper` → `CLAUDE_CODE_OAUTH_TOKEN` → подписочный `/login`. В `-p` ключ используется **всегда**, без вопроса (S-CC1) | Окружение агента без `ANTHROPIC_*`, `CLAUDE_CODE_USE_*`, без `apiKeyHelper` в settings; `forceLoginMethod: "claudeai"` (managed settings — через ops, после согласования) | Preflight: `claude auth status` → `authMethod == "claude.ai"` (или `oauth_token` для setup-token), иначе запуск запрещён |
| R4 | Claude Code: usage credits | Работа сверх лимита оплачивается, если usage credits включены (S-CC3) | Владелец: **выключить usage credits** в claude.ai → Settings → Usage (или поставить месячный лимит 0) | Скриншот/отметка владельца в отчёте I1; ежемесячная проверка |
| R5 | Claude Code: `-p`/Agent SDK — другой пул | Не подтверждено, расходуется ли `-p` из лимитов плана или из отдельного кредита/API (S-CC2–4, [В]) | До теста — автономные запуски Claude только интерактивно/через tmux; Agent SDK с подписочным OAuth **не используется** (S-CC4) | Тест I1: одна маленькая задача `claude -p`, сравнить `/usage` и страницу оплаты до/после 🧪 |
| R6 | Claude Code: вход через Console | `claude auth login --console` переключает на оплату API (S-CC5) | Стандарт: входить только `/login` подписки; не использовать `--console` под пользователем агентов | `claude auth status` в preflight |
| R7 | Grok: API-ключ как запасной вход | `XAI_API_KEY` используется, **когда нет активной сессии** — например, после истечения входа (S-GK1) | В окружении агента нет `XAI_API_KEY`/`GROK_CODE_XAI_API_KEY`; `GROK_DISABLE_API_KEY_AUTH` — проверить применимость вне OIDC 🧪 | Preflight env; `/status` показывает способ входа |
| R8 | Grok: кредиты/оплата | `/usage manage` — управление оплатой (S-GK1) | До теста Grok Build не используется для автоматизации | Тест по §6 |
| R9 | Совместное хранение ключей на сервере | Любой API-ключ, видимый пользователю агента, может быть подхвачен CLI | API-ключи только у сервисов/Gateway в отдельных учётных записях; агентам недоступны (SECURITY §3–4) | Аудит прав файлов секретов |
| R10 | Неизвестная стоимость | Нет машинного источника лимитов у Codex `exec` и Grok | Неизвестное = `unknown`, а не 0; **неизвестная стоимость блокирует автоматический платный запуск** (COST_CONTROL) | Отображение `unknown/stale` в ICC |

### Обязательный preflight перед каждым запуском агента (контракт для I1)

1. Пользователь — назначенный для агента; рабочий каталог — worktree задачи.
2. В окружении **нет** переменных: `OPENAI_API_KEY`, `CODEX_API_KEY`, `CODEX_ACCESS_TOKEN`, `ANTHROPIC_API_KEY`,
   `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`,
   `CLAUDE_CODE_USE_FOUNDRY`, `XAI_API_KEY`, `GROK_CODE_XAI_API_KEY` (список пересматривается при каждой проверке матрицы).
3. Способ входа подтверждён как подписочный (`claude auth status`; `/status` Codex; `/status` Grok).
4. У Codex задан `forced_login_method = "chatgpt"`.
5. Владелец подтвердил в текущем месяце: Codex — кредиты 0 и автопополнение выключено; Claude — usage credits выключены.
6. Есть лимит времени и ресурсов задачи (D4).
Любой пункт не выполнен → запуск запрещён, уведомление владельцу.

## 5. Безопасная передача задач между агентами

| Механизм | Статус | Решение |
|---|---|---|
| Общие инструкции | ✅ | `AGENTS.md` — канон (Codex и Grok читают нативно); `CLAUDE.md` — короткий, ссылается на `@AGENTS.md` |
| Передача сессии между CLI разных провайдеров | ⛔ | Не существует; не пытаться переносить файлы сессий или авторизации |
| Передача через Git | ✅ | Checkpoint: base/head commit, ветка, изменённые файлы, тесты, незавершённое, ошибки, следующий шаг (DEVELOPMENT_HUB §6) |
| Продолжение в той же CLI | ✅ | Codex/Claude/Grok поддерживают продолжение своих сессий; используется только внутри одного агента |
| Изоляция при передаче | 🧪 | Все три CLI под одним `dev` видят домашние конфиги друг друга (Grok читает `~/.claude/` по умолчанию). Worktree — не граница безопасности (D12). Целевая изоляция — SECURITY §3 |

## 6. Практические тесты для I1 (без платных вызовов)

| Тест | CLI | Ожидаемый результат |
|---|---|---|
| T1 Вход device-code на сервере | Codex | Вход через ChatGPT; `/status` показывает план |
| T2 Защита от ключа | Codex | Фиктивный `CODEX_API_KEY` + `forced_login_method=chatgpt` → отказ или игнорирование ключа (запросов к API нет) |
| T3 Видимость лимитов | Codex | `/status`: окна, `resets_at`, кредиты = 0 |
| T4 `codex exec` из лимита плана | Codex | Маленькая задача; использование видно в лимитах плана, а не в API-биллинге |
| T5 Способ входа | Claude Code | `claude auth status` → `claude.ai`; Remote Control работает как прежде |
| T6 `claude -p` | Claude Code | Маленькая задача; сравнить `/usage` и биллинг до/после |
| T7 Лимиты машинно | Claude Code | statusline-скрипт получает `rate_limits.*.used_percentage/resets_at` |
| T8 Usage credits выключены | Claude Code | Владелец подтверждает в Settings → Usage |
| T9 (опционально) Grok Build с SuperGrok | Grok | Вход `--device-auth`; `/usage` показывает подписочный лимит; без `XAI_API_KEY` |
| T10 Передача задачи | Codex ↔ Claude | Второй агент продолжает с checkpoint без повторной работы |

Тест с фиктивным ключом выполняется только с заведомо недействительным значением. Реальные ключи в тестах не используются.
