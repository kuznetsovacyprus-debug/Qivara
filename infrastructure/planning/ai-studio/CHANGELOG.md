# CHANGELOG пакета AI Studio Infrastructure

## 1.1 — 2026-12-15
- Объединены требования владельца v1.0 (`source/v1.0/`) и черновик v0.1; внесены решения D1–D13 (DECISIONS.md).
- Новые документы: AI_INTEGRATION_MATRIX.md (проверка Codex, Claude Code, SuperGrok/Grok Build со ссылками,
  датами и статусами; риски R1–R10 незаметного перехода на платную тарификацию; preflight; тесты T1–T10),
  DECISIONS.md, RECONCILIATION.md, CHANGELOG.md.
- ARCHITECTURE: Agent Registry, Task Router, Context Manager, Agent Performance Analytics; модель данных v1.0
  + Agent, Checkpoint, Review, TaskOutcome, LimitObservation.
- ROADMAP: этапы I0–I7, добавлены I2-A, I2-P, I5-A; критический путь Qivara не зависит от ICC.
- SECURITY: worktree не граница безопасности; уровни изоляции L0–L3.
- CONTROL_CENTER: только Tailscale, отдельный Telegram-бот, V1/V2/V3.
- COST_CONTROL: USD + EUR, пороги 50/80/95/100, подписочные «платные продолжения» выключены.
- Пакет подготовлен к переносу в отдельный приватный репозиторий (README.md, MIGRATION.md).

## 0.1 — 2026-12-15
- Первый черновик (E0–E13), без сверки с требованиями v1.0.
