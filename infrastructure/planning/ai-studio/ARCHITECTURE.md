# Архитектура AI Studio Infrastructure

Версия 1.1 · 2026-12-15 · Проект требований; стек и размещение уточняются после аудита сервера (I0/I1).

---

## 1. Общая схема

```
Android (Termius, браузер PWA) ──Tailscale──► Contabo
                                              │
  ┌───────────────────────────────────────────┴──────────────────────────────────────┐
  │ ICC (внутренний HTTPS, только tailnet) → API управления → очередь/worker          │
  │        │                                   │                                      │
  │        │                                   ├─► адаптеры проектов (allowlist-операции, без shell) │
  │        │                                   └─► адаптеры провайдеров → AI Gateway (только API-ключи) │
  │        └─► Notification Center → Telegram-бот инфраструктуры                      │
  │                                                                                    │
  │ Development Hub (файловые контракты на старте):                                   │
  │   Agent Registry · Task Router · Context Manager · Agent Performance Analytics    │
  │   официальные CLI: Codex · Claude Code · (Grok Build после теста)                 │
  │   Git worktrees, ветки task/<id>-<agent>, checkpoint, PR в GitHub                 │
  │                                                                                    │
  │ Проекты: Qivara (dev-среда → позже production после отдельной приёмки), …         │
  │ Бэкап (age, off-server), мониторинг                                               │
  └────────────────────────────────────────────────────────────────────────────────────┘
          │ push / PR                               │ шифрованные копии
          ▼                                         ▼
        GitHub                                Ноутбук владельца / внешнее хранилище
```

Архитектурные границы:
- Подписочные CLI обращаются к провайдерам **сами**; ICC и Gateway их учётные данные не видят и не проксируют.
- Gateway — только API-ключи, отдельные учётные данные, отдельный пользователь сервиса.
- Панель и Telegram не дают произвольного shell: только операции из allowlist с проверкой аргументов.
- ICC доступна только в tailnet; публичных административных портов нет (D7).

## 2. Модули

| # | Модуль | Ответственность | Версия появления |
|---|---|---|---|
| 1 | **Development Hub** | Контракты задач, worktrees, checkpoint, review, PR | I1 (файлы) → I6 (ICC) |
| 1a | **Agent Registry** | Реестр агентов: CLI, версия, пользователь, способ входа, статус, возможности, ограничения | I1 (файл) |
| 1b | **Task Router** | Выбор исполнителя: совместимость → доступность → качество → лимиты → стоимость → срочность; без платного fallback | I1 (ручной) → I6 |
| 1c | **Context Manager** | Сборка контекста задачи из памяти проекта; checkpoint/handover; фильтр секретов | I1 (шаблоны) → I6 |
| 1d | **Agent Performance Analytics** | Метрики по D11, отчёты по агентам/категориям | I1 (сбор в файлы) → I6 (отчёты) |
| 2 | **Project Manager** | Реестр проектов, сред, репозиториев, фаз | I1 (файл) → I7 |
| 3 | **AI Resource Manager** | Реестр ресурсов и лимитов с источником и достоверностью | I1 (файл) → I5 |
| 4 | **AI Gateway / Router** | Платные API-вызовы: ключи, маршруты, резерв бюджета, учёт | I5 (после аудита Qivara) |
| 5 | **Financial Control** | Бюджеты, UsageEvent, сверка, пороги | I5 |
| 6 | **Monitoring Center** | CPU/RAM/диск, сервисы, возраст данных, stale-индикатор | I4 |
| 7 | **Backup Center** | Статус age-бэкапов, скачивание, тест восстановления | I4 (чтение) |
| 8 | **Security Center** | Проверки доступа, ключей, обновлений; результаты аудитов | I4 (чтение) → далее |
| 9 | **Notification Center** | Уровни, дедупликация, cooldown, ежедневная сводка; Telegram-бот инфраструктуры | I4 |
| 10 | **Approval Center** | Типизированные согласования с коротким сроком; повторное подтверждение критичных действий | I6 (до этого — согласование в чате/PR) |

### 2.1 Agent Registry

```yaml
# registry/agents.yaml (I1, файл в репозитории инфраструктуры)
- id: codex
  cli: codex
  cli_version: null            # заполняется на I1
  os_user: dev                 # временно (ADR-07); целевое — см. SECURITY §3
  auth_mode: chatgpt           # подтверждено preflight
  subscription: chatgpt-plus
  capabilities: [code, tests, refactor, review]
  status: available            # available | limited | auth_required | disabled
  limit: {remaining: null, reset_at: null, observed_at: null, source: null, confidence: unknown}
  constraints: {max_active_tasks: 1, max_runtime_min: 120}
- id: claude
  cli: claude
  auth_mode: claude.ai
  subscription: claude-<тариф уточнить>
  ...
- id: grok
  cli: grok
  status: disabled             # до теста AI_INTEGRATION_MATRIX §6 T9
```

### 2.2 Task Router (правила)

1. Отфильтровать агентов: совместимость с задачей, `status = available`, нет активной задачи (D4), preflight пройден.
2. Ранжировать: качество по категории (из Analytics, когда данных достаточно), остаток лимита (с учётом
   `confidence`), срочность. Проценты разных тарифов **не сравниваются как одинаковый объём работы**.
3. Нет доступных → `blocked: waiting_limit` + уведомление. **Никакого платного fallback.**
4. Передача задачи другому агенту — только по checkpoint, при разрешении в контракте задачи.
5. Зависимые фазы Qivara — строго последовательно; параллельно только независимые задачи.

### 2.3 Context Manager

- Источник истины — файлы памяти проекта в Git (DEVELOPMENT_HUB §2).
- Собирает «пакет задачи»: контракт, разрешённые пути, ссылки на ARCHITECTURE/DECISIONS/PROJECT_STATUS,
  последний checkpoint. Не включает секреты, `.env`, дампы данных.
- Внешние документы и вывод моделей помечаются как недоверенные данные.

### 2.4 Agent Performance Analytics

Метрики (D11) записываются в `Run`/`TaskOutcome`: категория и сложность задачи, агент и модель, длительность,
использование лимитов (если источник есть; иначе `unknown`), фактические API-расходы, результаты тестов, число
итераций исправлений, вердикт независимого ревью, итог приёмки. Отчёты — только для сравнения внутри одинаковых
категорий; малые выборки помечаются.

## 3. Модель данных (черновик)

Идентификаторы стабильные, время в UTC, отображение Europe/Nicosia.

| Сущность | Поля |
|---|---|
| `Project` | id, name, repo, owner, environments[], status, current_phase |
| `Agent` | id, cli, cli_version, os_user, auth_mode, subscription, capabilities, status, constraints |
| `Task` | id, project, phase, goal, constraints, dependencies, allowed_paths, acceptance, category, complexity, agent, reviewer, budget, base_commit, branch, status |
| `Run` | id, task, agent, provider, model, auth_mode, started_at, finished_at, exit_code, head_commit, preflight_result |
| `Checkpoint` | id, task, run, base_commit, head_commit, branch, changed_files, tests, unfinished, known_errors, next_step |
| `Review` | id, task, reviewer, verdict, findings, commit |
| `TaskOutcome` | task, iterations, tests_passed, review_verdict, acceptance_result, duration |
| `LimitObservation` | agent, remaining (nullable), reset_at (nullable), observed_at, source, confidence |
| `UsageEvent` | run, project, task, provider, model, input/output/cached tokens, tool_fees, retries, currency, tariff_version, estimated_cost, confirmed_cost, source, confidence, timestamp, idempotency_key |
| `Budget`, `Reservation` | см. COST_CONTROL |
| `Approval` | id, action, scope, params, requested_by, status, expires_at, decided_by |
| `Incident`, `BackupRecord`, `AuditEvent` | — |

Статусы задачи: `queued`, `ready`, `running`, `blocked`, `review`, `accepted`, `failed`, `cancelled`.

## 4. Реализация (порядок)

1. **Файловые контракты и ручное управление** (I1–I3): YAML/Markdown в репозитории инфраструктуры и в
   репозиториях проектов; скрипты-обёртки с preflight.
2. **Внутренний web/API + постоянная БД** (I4–I6): стек выбирается после аудита существующих сервисов сервера.
   Новую СУБД или Docker не ставить без необходимости. Кандидат для переиспользования — компоненты Qivara
   (FastAPI, auth/RBAC/MFA, audit, notifications, job engine) — **только после аудита I2-A/I5**.
3. Очередь: идемпотентность, блокировки, таймауты, ограниченные повторы.

## 5. Связь с Qivara

Qivara — первый подключаемый продукт, отдельный репозиторий. В Qivara уже есть AI-слой (провайдеры, каталог,
маршруты, профили, бюджеты, ledger, kill-switch, Benchmark Lab, уведомления). Он **не меняется и не переносится**
до аудита (D8). Платформа на I1–I4 к нему не подключается.
