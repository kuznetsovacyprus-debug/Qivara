# HANDOVER: Translation Engine (Hy-MT, model families, Translation Lab)

State on 2026-12-16 ~18:30 UTC. Written so that another agent (Codex or a new Claude Code session) can continue without
the chat history. The owner is Tatyana; she writes in Russian and expects answers in Russian.

## 0. Rules that are not negotiable

- **One stage at a time.** develop → test → GitHub PR → owner acceptance → (deploy only with a separate OK) → next
  stage. Never start the next stage without her separate written OK. Her written rule wins over a card tap.
- **No paid AI calls, no GPU rental, no model deployment, no production deploy** without her explicit confirmation.
  All development and tests run on mock providers.
- **Do not merge PR #5** and **do not start stage 4** until she approves (her message 2026-12-16 12:31 UTC).
- Keep existing budgets, price history, cost ledger, audit log, retry tracking and kill switch. Never weaken checks
  or skip/disable tests to get green CI.
- **Knowledge Engine** (separate repo `qivara-knowledge-engine`) and its branches: do not touch.
- **This repo is PUBLIC.** Never commit `.env`, `ФОРМА_КЛЮЧЕЙ.env`, `ДОСТУП_АДМИНКА.txt`, server IPs, emails or keys.
- Model families are data (`ai_model_families` table), never hard-coded model names in logic.
- Providers: Atlas Cloud is primary, OpenRouter secondary (key `OPENROUTER_API_KEY`), everything through the AI Router.
- Imported models start disabled; models without a price cannot be enabled or called.

## 1. Branches

| Branch | Role |
|---|---|
| `merge/v3` | main development branch (base of all PRs). Head 3c4e1b8 (stage 2 merged) |
| `claude/project-thread-ynn0kw` | head of **PR #5** (stage 3 Translation Lab + audit + audit remediation). Not merged |
| `claude/project-thread-fgecj7` | PR #6 "Qivara — CI Optimization" (another thread, only `.github/workflows/ci.yml`); after it merges, pushes to work branches no longer start CI by themselves: PRs are checked through `pull_request` |
| `main` | old baseline (1e535ec), kept; do not delete |
| `wip/phase-c-translation-lab` | old paused draft of the Lab, **superseded** by stage 3; not to be merged |
| `claude/ci-workflow-dispatch` | PR #2, merged |
| `archive/drama-video-providers` | archived video-provider code (ADR-0002), keep |
| `grok/20261211-173216` | old Dailymotion fix, merged into merge/v3 history |
| `claude/project-thread-qepkx3`, `claude/eloquent-babbage-moklp7` | other threads' work; do not touch |

No branch is ever deleted without her OK. No GitHub settings changes.

## 2. Stages and commits

| Stage | What | PR / commits | Migration | State |
|---|---|---|---|---|
| 1 Registry | model types GENERAL_LLM / MACHINE_TRANSLATION, dynamic families table, presets, Hy-MT specs | PR #1: 46bc1f9, 4d2045c (roadmap) → merge 3648fd3 | 0020 | accepted |
| CI | workflow_dispatch, ACCEPTANCE.md | PR #2: 36abfcd → merge 79060d3 | none | merged |
| 2 Translation Adapter | capabilities registry, MT/General adapters, chunking, glossary, Identity Lock, completeness, jobs with lease + call journal, limits, max_cost, verify() | PR #4: 3392219, 2c3af45 (11 final checks), f088b22 (acceptance) → merge 3c4e1b8 | 0021 | accepted 2026-12-16 |
| 3 Translation Lab | datasets, rubrics, experiments, blind runs, judges, human review, economics, rankings, approvals, admin UI; audit remediation A1–A5, A7-review, A8-inj, A11 | PR #5: a839a40, a5730c5, 45d0f4a (audit docs), remediation commit (see PR) | 0022, 0023 | **audit accepted 16:47 UTC; fixes done; awaiting her final acceptance and permission to merge** |
| P0 | free benchmark preparation: A6, A7 UI, A8 UI, A9 dataset v2, A10 retention/rights, calibration material, reports, dry run | separate PR, after stage 3 acceptance | — | not started |
| 4 | self-hosted GPU endpoints + GPU-hour cost | not started | | needs her OK |
| 5 | live import from Atlas/OpenRouter + budget estimate | not started | | needs her OK |
| 6 | production integration (adapter joins the chapter pipeline + admin) | not started | | needs her OK |

Roadmap: `docs/TRANSLATION_ROADMAP.md`. Acceptance log: `ACCEPTANCE.md`. Per-stage status: `IMPLEMENTATION_STATUS.md`.

## 3. Migrations

Alembic, single head. Never edit an applied migration; check the graph and take the next free number.

- 0020 `model_types_and_families` (stage 1)
- 0021 `translation_engine`: capabilities, translation_jobs (identity_lock, lease_owner, lease_until),
  translation_chunks, translation_calls (call journal, unique call_key)
- 0022 `translation_lab`: lab_datasets, lab_rubrics, lab_experiments, lab_runs, lab_approvals (+ ix_lab_runs_experiment).
  Creates tables only, alters nothing existing. up/down/up and `alembic check` clean.
- 0023 `lab_audit_remediation`: usage_ledger.scopes (+GIN index), translation_jobs.approval + unique index one engine
  job per Lab unit, lab_campaigns, lab_phases, lab_calls, lab_reviews (existing reviews copied as version 1), new
  columns on lab_experiments (phase, unit cap, parent/version, reproducibility, approved hash/paid, lease), lab_runs
  (unit_key, claim, final review), lab_approvals (status, supersede, revoke). Adds only; up/down/up + check clean.

Production: head 0018 (Phase A), or 0019 if the approved Phase B deploy (da58696) was done; check the server. 0020–0023 are **not deployed**.

## 4. Running tests locally

```bash
service postgresql start; redis-server --daemonize yes   # needed after each container restart
cd backend
uv sync
uv run ruff check app tests
uv run pytest -q          # DB qivara_test, user/password qivara/qivara, localhost:5432
cd ../frontend && npm ci && npm run typecheck && npm run build
```

If the test DB is at an old revision: `PGPASSWORD=qivara psql -U qivara -h localhost -d qivara_test -c "drop schema
public cascade; create schema public;"`.

**Results:** PR #5 with the remediation: **340 passed, 1 skipped** locally (CI result in the PR; before the
remediation a5730c5 / 45d0f4a: 316 passed, 1 skipped). CI output has no pytest summary line: count the
dots in the log. The skipped test is `tests/test_qcore.py::test_project_title_list_imports_without_duplicates`
(skipif: needs a CSV from the project folder that is not in the repo).

Key test files: `test_model_families_mt.py` (stage 1), `test_translation_engine.py` (stage 2, 29 tests incl. the 11
final checks), `test_translation_lab.py` (stage 3, 13 tests), `test_lab_remediation.py` (audit fixes, 24 tests). Mock responders: `register_mock_responder`, cleared per
test in `conftest.py`.

## 5. Code map

Backend (`backend/app`):

- `services/ai/router.py`: AI Router. Budget reservation under advisory lock, in-flight duplicate guard,
  outcome_unknown not repeated, response cache, kill switch / pause (`_check_hold`), prompt versions
  (`_record_prompt`). `complete_with_model(..., allow_disabled=False)`: only purpose "benchmark" may call disabled models.
- `services/translation/engine/`: `capabilities.py` (per model+endpoint confirmed/declared/unverified),
  `adapters.py` (MT with official Hy-MT templates, General LLM), `segments.py` (chunking), `quality.py`
  (completeness, terms, Identity Lock), `domain.py` (domain profiles, only LITERARY), `jobs.py` (create_job,
  run_job with lease, call journal replay, limits, max_cost, verify, save_as_draft).
- `services/lab/`: `datasets.py` (versioned datasets, reference + injection seeds, from text / from catalog chapter),
  `experiments.py` (rubric-v1, judge prompt, create with reproducibility record / forecast / approve / runtime_check
  / lease, heartbeat, unit claim / lab_call journal / run / review history + final rule / reveal / approve_config,
  revoke / verify / new_version / leaderboard), `campaigns.py` (campaign + phases = budget hierarchy), `mock.py`
  (deterministic [MOCK] responders), `demo.py` (offline demo, refused in production, models disabled).
- Engine paid-job rules (`jobs.py`): `is_paid`, `approve_job`, `revoke_job_approval`, `check_entry` (before every
  request: frozen model state + approval); `run_job(..., gate=, scopes=)`.
- Router: `AIRequest.scope_limits` / `strict_budget`; upper-bound reservation for purpose benchmark;
  `budget.scope_spent` / `reserve(scope_limits=)`; `_record_prompt` upsert; mock providers skipped on production
  routes when `QF_ENV=production`.
- `models/translation_engine.py`, `models/lab.py`; `api/routes/lab.py` (`/api/lab/...`); job handlers
  `translation.engine_job`, `lab.experiment_run` in `services/jobs/handlers.py`.
- Data: `backend/data/lab/reference_v1.json` (11 original synthetic passages, RU/EN terms + Identity Lock),
  `backend/data/lab/injection_v1.json` (7 original passages with injected instructions).
- CLI: `uv run python -m app.cli lab-demo` (offline mock demo; creates mock models, see audit A1).

Frontend (`frontend/app`): `translation-lab/page.tsx` (list + create), `translation-lab/[id]/page.tsx` (blind
side-by-side, review, reveal, report), `translation-lab/engine/page.tsx`; helpers `lib/lab.ts`; nav in
`components/Shell.tsx`.

Rubric-v1 weights: accuracy 25, literary 20, completeness 15, style 10, terminology 10, cultural 10, dialogue 5,
grammar 5. Critical errors are counted apart and rank first. Limits: 8 configs, 5 repeats, 3 judges per experiment.
Paid experiments need `max_budget` + explicit approval (`confirm_total`) + an owner-approved benchmark phase; the
approved hash and paid status are re-checked before every run and call. Approvals of profiles are records only
(revocable, superseded with history) and nothing reads them into production. Key new APIs: `/api/lab/campaigns`,
`/api/lab/phases/{id}/approve|limit|close`, `/api/lab/experiments/{id}/versions|verify|calls`,
`/api/lab/calls/{id}/release`, `/api/lab/runs/{id}/reviews|final-review`, `/api/lab/approvals/{id}/revoke`,
`/api/translation-engine/jobs/{id}/approve|revoke-approval`.

## 6. Hy-MT facts (verified 2026-12-16)

Context 8192, max output 4096, no system prompt, Chinese instructions for ZH source. OpenRouter ids
`tencent/hy-mt2-{1.8b,7b,30b-a3b}`, params max_tokens/stop/temperature (+response_format on 7B/30B). Atlas has no
Hy-MT. Hy-MT3 and 1.5 only self-hosted (stage 4). Unverified models get conservative limits 4096/1024.

## 7. Documents

- `docs/TRANSLATION_LAB_AUDIT_2026-12-16.md`: final read-only audit of stage 3, findings A1–A11.
- `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md` v3: phased real benchmark P0–P5 with stop points, exact configs, request
  counts, tokens and cost (1,462 requests, forecast $9.01, with 25% reserve $11.26, phase caps P1 1.50 / P2 2.00 /
  P3 8.00 / P4 1.00 = $12.50, unallocated reserve $7.50 of the $20 cap). **Spending is not approved; each paid phase
  needs her separate written approval; caps are never raised by us.**
- `docs/TRANSLATION_LAB_P0_PLAN.md`: free preparation (separate PR after stage 3 acceptance).
- Copies and screenshots in the project folder `Qivara Factory/translation-lab/`.

## 8. Next tasks (in order, each only after her OK)

1. Her final acceptance of stage 3 (PR #5 with the audit remediation) and permission to merge it into `merge/v3`.
   Do not merge without it.
2. P0 (free) as a separate PR: A6 model identity, A7 configuration UI, A8 editor UI, A9 reference dataset v2,
   A10 retention and rights check, P1 calibration material, reports, mock dry run, campaign phases as drafts
   (`docs/TRANSLATION_LAB_P0_PLAN.md`).
3. Paid phases P1–P4 only after her separate written approval of each phase (in the Lab: phase approval with the
   confirmed limit). Never raise a cap; option B of P1 is hers to decide.
4. Stage 4 (GPU endpoints) only on her separate OK; no GPU rental without it.

## 9. Related project state (not this workstream)

Production: Hostinger VPS (head 0018/0019, see section 3); Contabo is planned as dev/test only. Deploys are done by a separate
thread through the owner's laptop, never from here without her OK.
