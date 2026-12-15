# Архитектура
Телефон → Tailscale → ICC (внутренний HTTPS) → API управления → очередь/worker → адаптеры проектов и провайдеров. Отдельно: официальные CLI Codex/Claude под dev, Git, журнал задач; платный API Gateway с отдельными credentials. Не превращать подписочные CLI в API-прокси.
## Модули
Development Hub, Project Manager, AI Resource Manager, Gateway/Router, Financial Control, Monitoring, Backup, Security, Notification, Approval Center.
## Предлагаемая модель данных
Project(id, repo, owner, environment); Task(id, project, phase, dependencies, acceptance, agent, status, budget); Run(id, task, provider, model, auth_mode, timestamps, exit_code, commit); UsageEvent(run, tokens, cost, currency, source, confidence); Approval(action, scope, expires, status); Incident; BackupRecord; AuditEvent. Идентификаторы стабильные, timestamps UTC, отображение Europe/Nicosia.
## Реализация
Сначала файловые контракты и ручное управление; затем внутренний web/API и постоянная БД. Стек выбрать после аудита существующих сервисов; не устанавливать новую БД или Docker без необходимости. Адаптеры проектов не дают произвольного shell-доступа панели. Очередь с идемпотентностью, блокировками, таймаутами и ограниченными повторными попытками. Не дублировать Qivara Phase B: сначала аудит схем и интерфейсов, затем решение о переиспользовании.
