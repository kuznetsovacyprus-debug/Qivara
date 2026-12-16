# HANDOVER: Translation Engine (Hy-MT, model families, Translation Lab)

State on 2026-12-16 (UTC). Written so that another agent (Codex or a new Claude Code session) can continue without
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
| `claude/project-thread-ynn0kw` | head of **PR #5** (stage 3 Translation Lab + audit docs). Not merged |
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
| 3 Translation Lab | datasets, rubrics, experiments, blind runs, judges, human review, economics, rankings, approvals, admin UI | PR #5: a839a40, a5730c5, + docs commit (audit, plan v2, this file) | 0022 | **preliminarily accepted; final audit delivered; awaiting her final acceptance and permission to merge** |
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

Production: head 0018 (Phase A), or 0019 if the approved Phase B deploy (da58696) was done; check the server. 0020–0022 are **not deployed**.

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

**Results:** PR #5 head a5730c5: CI green, **316 passed, 1 skipped**. CI output has no pytest summary line: count the
dots in the log. The skipped test is `tests/test_qcore.py::test_project_title_list_imports_without_duplicates`
(skipif: needs a CSV from the project folder that is not in the repo).

Key test files: `test_model_families_mt.py` (stage 1), `test_translation_engine.py` (stage 2, 29 tests incl. the 11
final checks), `test_translation_lab.py` (stage 3, 13 tests). Mock responders: `register_mock_responder`, cleared per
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
- `services/lab/`: `datasets.py` (versioned datasets, reference seed, from text / from catalog chapter),
  `experiments.py` (rubric-v1, judge prompt, create / forecast / approve / run / review / reveal / approve_config /
  leaderboard), `mock.py` (deterministic [MOCK] responders), `demo.py` (offline demo).
- `models/translation_engine.py`, `models/lab.py`; `api/routes/lab.py` (`/api/lab/...`); job handlers
  `translation.engine_job`, `lab.experiment_run` in `services/jobs/handlers.py`.
- Data: `backend/data/lab/reference_v1.json` (11 original synthetic passages, RU/EN terms + Identity Lock).
- CLI: `uv run python -m app.cli lab-demo` (offline mock demo; creates mock models, see audit A1).

Frontend (`frontend/app`): `translation-lab/page.tsx` (list + create), `translation-lab/[id]/page.tsx` (blind
side-by-side, review, reveal, report), `translation-lab/engine/page.tsx`; helpers `lib/lab.ts`; nav in
`components/Shell.tsx`.

Rubric-v1 weights: accuracy 25, literary 20, completeness 15, style 10, terminology 10, cultural 10, dialogue 5,
grammar 5. Critical errors are counted apart and rank first. Limits: 8 configs, 5 repeats, 3 judges per experiment.
Paid experiments need `max_budget` + explicit approval (`confirm_total`); approvals of profiles are records only and
nothing reads them into production.

## 6. Hy-MT facts (verified 2026-12-16)

Context 8192, max output 4096, no system prompt, Chinese instructions for ZH source. OpenRouter ids
`tencent/hy-mt2-{1.8b,7b,30b-a3b}`, params max_tokens/stop/temperature (+response_format on 7B/30B). Atlas has no
Hy-MT. Hy-MT3 and 1.5 only self-hosted (stage 4). Unverified models get conservative limits 4096/1024.

## 7. Documents

- `docs/TRANSLATION_LAB_AUDIT_2026-12-16.md`: final read-only audit of stage 3, findings A1–A11.
- `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md` v2: phased real benchmark P0–P5 with stop points, exact configs, request
  counts, tokens and cost (total forecast $8.87, with 25% reserve $11.09, phase caps $12.50, overall cap $20).
  **Spending is not approved.**
- Copies and screenshots in the project folder `Qivara Factory/translation-lab/`.

## 8. Next tasks (in order, each only after her OK)

1. Her final acceptance of stage 3 and permission to merge PR #5 into `merge/v3`.
2. Audit fixes she selects. A4 (parallel runs of one experiment can pay a unit twice and overrun max_budget:
   experiment lease + unit claim) must be fixed before any paid phase. Then A2, A3, A5-budget, A5, A7-review,
   A8-inj, A10, A11, then low items A1, A6, A7, A8, A9. Details and proposed fixes in the audit document.
3. Benchmark Phase 0 (free: dry run on mocks, data retention check of gateways, real chapters selection), only
   after her OK. Paid phases P1–P4 each need her separate approval of the phase budget.
4. Stage 4 (GPU endpoints) only on her separate OK; no GPU rental without it.

## 9. Related project state (not this workstream)

Production: Hostinger VPS (head 0018/0019, see section 3); Contabo is planned as dev/test only. Deploys are done by a separate
thread through the owner's laptop, never from here without her OK.
