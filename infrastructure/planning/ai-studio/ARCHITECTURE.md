# Архитектура AI Studio Infrastructure

Версия 0.1 · 2026-12-15 · Статус: проект, требует утверждения (E1)

---

## 1. Контекст

```
                 Владелец (телефон / ноутбук)
                    │ HTTPS + MFA (или VPN)        Telegram (уведомления, простые подтверждения)
                    ▼                                   ▲
 ┌──────────────────────────── Contabo VPS ─────────────┼──────────────────────────┐
 │  Caddy (TLS)                                          │                          │
 │   ├── ICC (PWA + API) ──── Notification Center ───────┘                          │
 │   │     ├ Approval Center   ├ Monitoring Center   ├ Backup Center                │
 │   │     ├ Financial Control ├ Security Center     ├ Project Manager              │
 │   │     └ AI Resource Manager                                                    │
 │   │                                                                              │
 │   ├── AI Gateway / Smart Router  (только API-ключи) ──► OpenAI API, Grok API,     │
 │   │                                                    позже DeepSeek, Qwen, …   │
 │   │                                                                              │
 │   ├── AI Development Hub                                                         │
 │   │     ├ очередь задач, handoff, ревью                                          │
 │   │     ├ user agent-codex  → Codex CLI (вход ChatGPT)   → worktrees             │
 │   │     └ user agent-claude → Claude Code (вход Claude)  → worktrees             │
 │   │                                                                              │
 │   └── Проекты (изолированные compose-стеки): Qivara Factory, Qivara Website, …   │
 │                                                                                  │
 │  Postgres (icc), бэкап-агент, сборщик метрик                                     │
 └──────────────────────────────────────────────────────────────────────────────────┘
        │ git push/pull                         │ шифрованные бэкапы
        ▼                                       ▼
   Git-хостинг (GitHub)                    Внешнее хранилище (S3-совместимое)
```

Подписочные агенты обращаются к своим провайдерам **напрямую из официальных CLI**; через AI Gateway идут
только вызовы по API-ключам. Это архитектурная граница, а не настройка.

## 2. Модули

| # | Модуль | Ответственность | Хранит | Этап |
|---|---|---|---|---|
| 1 | **AI Development Hub** | Очередь задач разработки, назначение агентам, worktrees, handoff, взаимное ревью, стандарты | `dev_tasks`, `handoffs`, `reviews`, файлы памяти в Git | E2 (CLI), E6+ (в ICC) |
| 2 | **AI Resource Manager** | Реестр ресурсов (подписки, API, будущие провайдеры), их статус, лимиты, доступность | `ai_resources`, `limit_events` | E2 (ручной реестр), E10 |
| 3 | **AI Gateway и Smart Router** | Единая точка API-вызовов: ключи, маршрутизация по классу задачи, бюджет до вызова, ledger, kill-switch | `routes`, `usage_ledger` | E11 (после E4) |
| 4 | **Financial Control** | Подписки как фиксированные расходы, API-бюджеты, пороги, прогноз, отчёты | `budgets`, `fixed_costs`, `usage_ledger` | E10 |
| 5 | **Project Manager** | Реестр проектов, окружения, репозитории, владельцы, память, статус этапов | `projects`, `environments`, `stages` | E2 (файлы), E13 |
| 6 | **Security Center** | Состояние защиты: SSH, firewall, обновления, секреты, сроки ключей, аудит | `security_checks`, `audit_log` | E12 |
| 7 | **Backup Center** | Расписания, результаты, проверка восстановления, внешнее хранилище | `backup_runs`, `restore_tests` | E3 (скрипты), E8 |
| 8 | **Monitoring Center** | Ресурсы сервера, сервисы, healthchecks, логи, сроки сертификатов | `metrics`, `checks` | E9 |
| 9 | **Notification Center** | Единые уведомления: уровни, дедупликация, тихие часы, каналы (Telegram, Web Push) | `notifications` | E6 |
| 10 | **Approval Center** | Типизированные запросы на согласование, решения, сроки, аудит, повторная аутентификация | `approvals` | E7 |

### Связи модулей

- Любой модуль, которому нужно действие с риском, создаёт запрос в **Approval Center**; исполняет действие
  только после статуса `approved` и только в рамках одобренных параметров.
- Любой модуль публикует события в **Notification Center**; модули сами в Telegram не пишут.
- **AI Gateway** перед вызовом спрашивает **Financial Control** (резерв), после вызова — фиксирует факт.
- **Development Hub** перед назначением задачи спрашивает **Resource Manager** о доступности агента (лимиты).
- **Project Manager** — справочник для всех: проект, окружение, ответственный, бюджетная область.

## 3. Размещение на сервере (предложение)

```
/opt/infrastructure/
  planning/ai-studio/          этот пакет
  icc/                         код ICC (Git), compose-стек ICC
  gateway/                     AI Gateway (после E4/E11)
  standards/                   общие стандарты разработки (AGENTS.base.md, шаблоны)
  bin/                         служебные скрипты (studio-task, studio-worktree, …)
/etc/infrastructure/
  secrets/                     секреты сервисов (root:infra 0640/0600), не в Git
/srv/projects/<project>/
  repo/                        основной клон (bare или рабочий), ветка main только для чтения агентам
  deploy/                      продакшн-развёртывание (compose, .env) — недоступно агентам
/srv/workspaces/
  codex/<project>/<task-id>/   git worktree задач Codex
  claude/<project>/<task-id>/  git worktree задач Claude Code
/srv/memory/<project>/         зеркало/кэш памяти проекта для ICC (источник истины — Git)
/var/backups/infrastructure/   локальные копии бэкапов до отправки во внешнее хранилище
```

### Учётные записи Linux

| Пользователь | Назначение | Доступ |
|---|---|---|
| `owner` (админ) | Владелец, sudo | Всё, по SSH-ключу |
| `agent-codex` | Codex CLI | Только `/srv/workspaces/codex`, чтение `/opt/infrastructure/standards`, git-доступ к репозиториям проектов |
| `agent-claude` | Claude Code | Только `/srv/workspaces/claude`, то же |
| `icc` | Сервис ICC | Своя БД, чтение статусов, очередь; без shell |
| `deploy-<project>` | Развёртывание проекта | `/srv/projects/<project>/deploy`, docker-группа по необходимости |

Агенты **не входят** в группу `docker` и `sudo`, не видят `/etc/infrastructure/secrets` и `deploy/`.
Подписочные учётные данные каждого агента лежат только в его домашнем каталоге, созданы его собственным CLI.

## 4. Единая память проектов

Источник истины — файлы в репозитории проекта (версионируются, ревьюятся, доступны обоим агентам):

```
<repo>/
  AGENTS.md                    стандарты проекта (читает Codex; канонический файл)
  CLAUDE.md                    короткий файл: импорт @AGENTS.md + особенности Claude Code
  docs/memory/
    PROJECT.md                 назначение, архитектура в 1 странице, глоссарий
    DECISIONS.md               журнал решений (ADR), ссылки на подробные ADR
    STATUS.md                  текущий этап, что сделано, что в работе
    HANDOFF/<task-id>.md       передача контекста между агентами и сессиями
    RISKS.md                   известные риски и ограничения
```

ICC индексирует эти файлы (только чтение) для отображения на телефоне и поиска. Запись в память — только
через коммиты в ветке задачи с ревью, как любой код. Межпроектная память (общие стандарты, уроки) — в
`/opt/infrastructure/standards/` (отдельный репозиторий).

## 5. Технологии (предложение, утверждается в E1)

Выбор ориентирован на повторное использование уже проверенного стека Qivara:

| Слой | Выбор | Почему |
|---|---|---|
| ICC backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic | Тот же стек, что Qivara; можно переиспользовать auth/RBAC/MFA/audit/notify |
| ICC frontend | Next.js, PWA (manifest + service worker), RU/EN | Тот же стек, мобильная установка без магазинов приложений |
| БД | PostgreSQL 16 (отдельная БД `icc`) | Одна СУБД на сервере, разные базы и пользователи на проект |
| Очередь задач Dev Hub | Таблица Postgres (E6+), на E2 — файлы + CLI | Без новых компонентов на старте |
| Обратный прокси | Caddy | Уже используется в Qivara |
| Контейнеры | Docker Compose, отдельный стек на проект | Изоляция сетей и ресурсов |
| Бэкапы | restic (файлы) + pg_dump (БД) → S3-совместимое хранилище | Шифрование, дедупликация, проверка |
| Мониторинг | Встроенные проверки ICC + node-exporter-подобный сборщик (выбор в E9) | Минимум компонентов на одном VPS |
| Уведомления | Telegram Bot API + Web Push | Telegram уже есть в Qivara |

## 6. Потоки

### 6.1 Задача разработки
`Владелец создаёт задачу (телефон)` → `Dev Hub: проверка лимитов в Resource Manager` → `назначение агенту` →
`создание worktree и ветки` → `агент работает, пишет HANDOFF` → `тесты` → `ревью другим агентом` →
`исправления` → `запрос на merge в Approval Center` → `владелец одобряет` → `merge` → (деплой — отдельное согласование).

### 6.2 Платный API-вызов проекта
`Проект → AI Gateway (ключ проекта)` → `kill-switch?` → `маршрут по классу задачи` → `оценка стоимости` →
`резерв в Financial Control (все применимые бюджеты)` → `вызов провайдера` → `фиксация факта в ledger` →
`пороги → Notification Center`. При отказе бюджета — задача ставится на паузу, не падает.

### 6.3 Исчерпание лимита подписки
`CLI сообщает о лимите / агент фиксирует` → `Resource Manager: агент = limited до времени X` →
`Dev Hub: задачи ждут или переходят к другому агенту, если он доступен` → `уведомление`.
**Перехода на API нет.** Вариант «выполнить через API» возможен только как отдельный запрос в Approval Center
с оценкой стоимости.

## 7. Модель данных ICC (черновик)

- `projects(id, slug, name, repo_url, status, owner, budget_scope)`
- `environments(id, project_id, kind[dev|staging|prod], url, deploy_path)`
- `ai_resources(id, kind[subscription|api], provider, plan, auth_method, status, limits_note, monthly_cost)`
- `limit_events(id, resource_id, agent, kind[reached|reset|warning], reset_at, source[cli|manual], created_at)`
- `dev_tasks(id, project_id, title, spec, priority, state, assignee, reviewer, branch, worktree, created_by, …)`
- `handoffs(id, task_id, from_agent, to_agent, file_path, commit, created_at)`
- `reviews(id, task_id, reviewer, verdict[approve|changes], findings_path, commit)`
- `approvals(id, type, payload_json, risk, requested_by, status, decided_by, decided_at, expires_at, reauth)`
- `budgets`, `usage_ledger`, `fixed_costs` — по итогам аудита E4 (не дублировать Qivara)
- `notifications(id, severity, category, title, body, dedup_key, channel_state)`
- `backup_runs`, `restore_tests`, `checks`, `security_checks`, `audit_log`

## 8. Нефункциональные требования

- Доступность ICC: не ниже доступности сервера; падение ICC не останавливает проекты.
- Падение AI Gateway: проекты получают ошибку и ставят задачи на паузу (fail-closed, не fail-open в обход учёта).
- Все мутирующие действия — в audit log с автором и причиной.
- Все времена — UTC в хранении, часовой пояс владельца в интерфейсе (настраивается).
- Секреты никогда не выводятся в UI, логи, уведомления, HANDOFF и промпты агентов.
