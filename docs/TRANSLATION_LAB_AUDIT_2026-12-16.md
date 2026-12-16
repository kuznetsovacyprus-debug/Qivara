# Translation Lab (stage 3): final read-only audit, 2026-12-16

Scope: PR #5 (branch `claude/project-thread-ynn0kw`, head a5730c5 before this docs commit) against `merge/v3`
3c4e1b8. Read-only: no code was changed by this audit. Checks were done by reading the code, running the test suite
and two throwaway scripts (deleted afterwards). Findings are numbered A1… and repeated in HANDOVER.md as next tasks.

## 1. Conformance with the owner's Translation Lab specification (2026-12-16 10:05 UTC)

| # | Requirement | State | Where / note |
|---|---|---|---|
| 1 | Lab UI in the admin | Done | `/translation-lab`, `/translation-lab/{id}`, `/translation-lab/engine` |
| 2 | Own Chinese text or a catalog chapter | Done | paste or .txt upload (≤ 30,000 characters); catalog chapter read-only with locked names RU/EN and spoiler-safe background |
| 3 | Reference datasets by genre and text type | Done (v1, small) | 11 original passages, 1,051 characters: 7 genres + dialogue, description, idioms, ensemble. One passage per category is enough for method checks, not for statistically strong genre ratings (A9) |
| 4 | Independent CN→RU and CN→EN | Done | one target language per experiment, enforced |
| 5 | Four configurations | Done | GENERAL_LLM, MACHINE_TRANSLATION, MT + LLM Editor, GENERAL_LLM + LLM Editor |
| 6 | Compare models, providers, endpoints, parameters, templates, chunk sizes, context variants | Partly | models / providers / endpoints (a model row = one endpoint), chunk size, parameters (API only, no UI field), context on/off. Template mode per configuration (default / terminology / context) cannot be chosen: the engine picks it (A7) |
| 7 | With / without glossary, context, Identity Lock | Done | per configuration; evaluation always uses the full approved reference terms |
| 8 | Blind comparison | Done | shuffled letters; API and UI hide models, providers, judges until reveal (audited) |
| 9 | Independent AI judge, automatic checks, human score | Done | a translator or editor of the experiment cannot judge |
| 10 | No single AI model as the only criterion | Done | results without human review are "preliminary"; a single judge is labelled; owner approval requires human-reviewed runs |
| 11 | Original, raw, literary edit, QA, final kept apart | Done | `lab_runs.raw / edited / auto_checks / judge_scores / human_* / final`, engine job keeps chunks and attempts |
| 12 | Versioned datasets, criteria, judge prompts, experiment configurations | Partly | datasets and rubrics (weights + judge prompt) versioned; experiment configuration frozen with a hash, but the editor prompt text lives in code (version label only) and there is no clone / new-version-of-experiment action (A5) |
| 13 | Repeats for stability | Done | 1–5 repeats, fresh calls (no response cache), σ per sample |
| 14 | Side by side with the original, several variants | Done | one sample at a time |
| 15 | Highlight omissions, terminology errors, added content, problem fragments | Done | automatic findings per segment + judges' critical errors; "added content" is a length heuristic plus judges, not a semantic check |
| — | Method 25/20/15/10/10/10/5/5; critical errors apart | Done | rubric-v1; critical errors rank a configuration below all without them |
| — | Economics: translation, edit, QA/judge, retries, total, per 1,000 characters, chapter, novel forecast, tokens, time, errors, edit volume; actual vs forecast | Done | edit volume needs the editor's corrected copy, which the UI cannot enter yet (API only) (A8) |
| — | Rankings by language, genre, configuration; future Economy / Balanced / Premium | Done | approvals are records only |
| — | No automatic winners; nothing to production automatically | Done | no code path from Lab to routes / profiles (checked: `lab_approvals` is written only by `approve_config`, nothing reads it) |
| — | Separate real benchmark plan | Done, revised | `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md` v2 |

## 2. Regressions of stages 1 and 2

- Full suite on the PR head: 316 passed, 1 skipped (CI run on a5730c5, counted from the log); stage 1
  (`test_model_families_mt.py`) and stage 2 (`test_translation_engine.py`, 29 tests incl. the 11 final checks) are
  unchanged and pass.
- Stage 3 changed shared code in three places, all backwards compatible: `router.complete_with_model(...,
  allow_disabled=False)` (default unchanged; only purpose "benchmark" may use it); `jobs.create_job(...,
  max_chunk_tokens=None, fresh=False)` (defaults keep stage 2 behaviour; the new keys are part of the job config, so a
  stage 2 job created now has a different config hash than one created before; existing rows are not touched);
  `jobs.run_job(..., max_cost=None)` (runtime cap override, the frozen cap stays in the config).
- MT guard, families, capability registry, kill switch, budgets, ledger: untouched.

## 3. Migration 0022 and the skipped test

- 0022 creates five tables (`lab_datasets`, `lab_rubrics`, `lab_experiments`, `lab_runs`, `lab_approvals`) and one
  index; it alters no existing table. Upgrade → downgrade 0021 → upgrade and `alembic check` clean. Single head; no
  other branch of the repository has a 0022.
- `lab_experiments.dataset_id` / `rubric_id` have no ON DELETE: a dataset or rubric used by an experiment cannot be
  deleted (intended: results keep their exact inputs). `lab_runs` and `lab_approvals` cascade with their experiment.
- The one skipped test is `tests/test_qcore.py::test_project_title_list_imports_without_duplicates` (Qivara Core):
  it imports the owner's list of 60 dramas from `/mnt/project-files/qivara-drama/dramas_titles_2026-12-11.csv`, a
  project file that is not in the repository and not mounted in CI, so it is skipped by its `skipif`. Same test as in
  stages 1 and 2; unrelated to the Lab.

## 4. Mock, benchmark and production

- Lab calls go through the AI Router with purpose `benchmark` (ledger, budgets with scope purpose, reports); engine
  jobs of the Lab have `purpose="benchmark"`, `ref_type="lab"`. Production translation (Phase 4 pipeline) does not
  read any Lab table.
- Mock: providers flagged `is_mock`; mock answers are labelled [MOCK]. The Lab's mock responders are registered only
  by tests and by `python -m app.cli lab-demo`, never by the API server.
- A1 (low): `lab-demo` creates an enabled provider "lab-mock (offline)" with enabled mock models. Run on a
  production database, these models would be selectable in route forms. Proposal: refuse `lab-demo` unless
  `QF_ENV` is dev/test, or create the models disabled.
- `allow_disabled` lets the Lab call a model that is disabled for production routes (purpose benchmark only); the
  model still needs a price, and the experiment must be approved. Production routes cannot use it.

## 5. No paid request without separate permission

- Creating an experiment, the forecast, viewing results / reports / rankings, human review, reveal and recording an
  approval make no AI call (checked in code: only `experiments.run` → `run_unit` calls the engine, editor and judges).
- `run` requires status approved/held; approval of an experiment with any non-mock model requires a maximum budget
  and the exact forecast sum (`approve`, admin role). Live calls also need `QF_AI_LIVE_CALLS_ENABLED=true`, budgets
  and no kill switch.
- A2 (medium): "paid" is decided from the providers' `is_mock` at creation. If a provider is switched from mock to a
  real endpoint after an experiment was approved as free, its run would make paid calls without the confirmed sum
  (router budgets still apply). Proposal: re-check at run time and require re-approval when the paid status changed.
- A3 (medium, stage 2 behaviour, not new): the Translation Engine API (`POST /api/translation-engine/jobs` + `/run`)
  lets an operator start a job on a paid model without a Lab-style approval; it is bounded only by live-calls,
  router budgets and the kill switch. Proposal: require an admin approval or a `max_cost` for non-mock engine jobs.

## 6. Concurrent runs, budget reservation, the limit

- Global and scoped budgets are reserved atomically per request by the router (advisory lock): they cannot be
  exceeded, also with parallel experiments.
- Queue: `POST /run` uses an idempotency key, so pressing Run twice creates one queue job.
- A4 (high, confirmed by a throwaway script): two `experiments.run()` of the same experiment at the same time (two
  workers, or a queue job plus a CLI call) are not prevented. Both take the same pending units; one created a second
  engine job for the same unit (17 engine jobs for 16 units) – that unit is translated and paid twice; the other
  worker crashed on a unique key (A11: the router's `_record_prompt` inserts a new prompt version without
  handling a concurrent insert of the same one, a pre-existing router race). The experiment's own `max_budget` is checked against finished units only, so two
  parallel workers can together exceed it by up to one unit each. Proposal: an experiment lease (as for engine jobs)
  and a per-unit claim (`UPDATE lab_runs SET status='running' WHERE status IN ('pending','held')`), the engine job
  created under that claim.
- A5-budget (medium): within one worker the engine checks its requests against the experiment remainder with an
  upper-bound estimate (max output tokens), so it stops early rather than late (a run held at $0.0012 had spent $0).
  The edit and judge guards use an average estimate (600 judge output tokens, draft-sized edit output), not the
  max_tokens upper bound, so a long answer could exceed `max_budget` by up to one edit or judge request. Proposal: use
  the request's max_output_tokens in the guard. The global router budgets are not affected by this.

## 7. Reproducibility

- Stored per experiment (hash `config_sha256`): target language; dataset key, version and content hash; sample keys;
  every configuration with model id, model name, provider, endpoint, model type, template set, prices, parameters,
  chunk size and switches; repeats; judges; rubric version (weights + judge prompt in the DB); engine version;
  forecast options.
- Per unit: the engine job (its own config hash, source hash, terminology / context / Identity Lock hashes, template
  set and mode per request, parameters sent and dropped, request hash, ledger ids), edit stage (model, prompt version,
  ledger id), judge results (rubric version, ledger ids).
- Gaps: A5 – the editor and judge system texts are stored by the router in `ai_prompt_versions` (text + SHA-256 per
  prompt version), and the Hy-MT templates by git in `backend/data/mt_model_specs.json`, but the experiment config
  holds only the labels, not these hashes; A6 – "model version" is the provider's model id: a provider
  can change weights behind the same id (only `model_reported` per engine attempt shows what answered). Proposal:
  store the SHA-256 of the editor prompt, the judge system text and the spec file in the experiment config, and an
  experiment `verify()` like the engine's.

## 8. Human scores and approvals

- Stored in `lab_runs.human_scores / human_critical / human_edit / human_note / reviewed_by / reviewed_at` and in
  `lab_approvals` (tier, language, genre, configuration snapshot, note, who, when); every action is in the audit log.
- A7-review (medium): a second review of the same run replaces the first (one reviewer per run, no history except the
  audit log entry with score and number of critical errors). Proposal: a `lab_reviews` table (one row per reviewer and
  version) if several editors will score.
- Approvals cannot be revoked or superseded in the UI (records only; acceptable for now).

## 9. Four configuration kinds versus eleven configurations

The four are configuration **kinds** (GENERAL_LLM, MT, MT + LLM Editor, GENERAL_LLM + LLM Editor). An experiment
holds up to 8 **configurations** of any of these kinds, each with its own models, providers, parameters, chunk size
and switches. The first plan's 11 configurations per language are 11 such configurations of the same four kinds and
had to be split into two experiments on the same dataset version. The revised plan screens models in two
experiments per language and compares at most 8 finalist configurations in one experiment, which fits the limit.

## 10. Source texts: leakage and instructions inside them

- Prompt injection: the general-LLM adapter, the editor and the judge put texts inside `<untrusted_…>` blocks and
  tell the model to ignore instructions in them; output is parsed only as JSON blocks by known ids (unknown ids are
  dropped), so an injected text cannot add segments, change prices, call tools or reach other data. Hy-MT gets its
  official templates without any guard (the authors' format has none); an injected sentence would be translated or
  followed, and the checks / judges would see an omission or additions.
- A8-inj (medium): there is no test with an injected instruction in a sample, and none against a real model (needs
  paid calls). Proposal: add an "injection" sample to reference v2 and a mock test; in the real benchmark, count it as
  a critical error type.
- Leakage: the reference set is original text written for the Lab (safe in the public repository). Uploaded texts
  and catalog chapters stay in the database, are readable by logged-in users with the viewer role, and are sent only
  to the models chosen in an approved experiment (same as production translation). Provider data retention per
  endpoint is a capability (`data_retention`) still `unverified` for all gateways (A10): it should be confirmed
  before real chapters are sent. The UI renders texts as plain text (React escaping), no HTML injection.
- Logs: request texts are not written to application logs; the ledger stores hashes, not texts. The engine's call
  journal stores the model answers (needed for crash replay).

## Summary of findings

| Id | Severity | Finding | Proposed fix (needs owner OK; not done in this read-only audit) |
|---|---|---|---|
| A4 | high | parallel runs of one experiment can translate and pay a unit twice and overrun max_budget | experiment lease + unit claim |
| A2 | medium | paid status fixed at creation | re-check at run, re-approval |
| A3 | medium | engine API can start paid jobs without approval (stage 2) | admin approval or max_cost for paid engine jobs |
| A5-budget | medium | edit/judge guard uses average, not upper-bound estimate | use max_output_tokens |
| A5 | medium | prompt texts stored by the router, but not referenced by hash from the experiment | store hashes, experiment verify() |
| A7-review | medium | second review replaces the first | review history table |
| A8-inj | medium | no prompt-injection test | injection sample + test |
| A10 | medium | data retention of gateways unverified | confirm before sending real chapters |
| A11 | low | router `_record_prompt` race on first concurrent use of a prompt version (pre-existing) | insert … on conflict do nothing |
| A1 | low | lab-demo creates enabled mock models | refuse outside dev/test |
| A6 | low | provider may change weights behind an id | record `model_reported`, compare |
| A7 | low | template mode not selectable per configuration; parameters only via API | UI + config field |
| A8 | low | editor's corrected copy only via API | UI editor |
| A9 | low | reference set: one passage per category | reference v2 with 3+ passages per genre |

## Remediation (owner's decision 2026-12-16 16:47 UTC), status in PR #5

Migration **0023** (adds columns and tables only; 0022 unchanged; up / down / up and `alembic check` clean; single
head). Tests: `tests/test_lab_remediation.py` (24 tests, mock only); existing tests unchanged except two test helpers
that now approve paid jobs explicitly and one test that now also requires an approved phase (stricter rules).

| # | Finding | Status | What was done | Tests |
|---|---|---|---|---|
| A4 | parallel runs could pay a unit twice | **fixed** | experiment lease with heartbeat and expiry (`lab_experiments.lease_*`); atomic claim per work unit (`lab_runs.unit_key` unique, `claim_owner/until`); unique engine job per unit (partial unique index, loser reuses the winner's job); journal of editor and judge calls (`lab_calls`: sending → ok / failed / unknown) next to the engine's `translation_calls`; replay after a crash; an unknown outcome is held and never re-sent until a person releases it (`POST /api/lab/calls/{id}/release`); no exactly-once billing is promised | parallel runs, unit claim, unique engine job, crash after answer, unknown outcome |
| A2 | paid status fixed at creation | **fixed** | at approval: configuration hash and paid status recorded; before every run, resume and AI call: approval valid for this hash, provider / endpoint / model / type / template set / mock-live / prices unchanged, a free experiment never becomes paid, paid only inside an approved phase, live calls on, no kill switch; any change holds and needs a new experiment version | free→paid, price change, phase closed, kill switch, live calls off |
| A3 | engine jobs paid without approval | **fixed** | non-mock engine jobs run only with an explicit admin approval naming the configuration hash and a maximum budget (`POST /api/translation-engine/jobs/{id}/approve`, revoke); `max_cost` alone is not enough; checked before every request together with the frozen model state; the approved maximum is a cost scope reserved atomically | refused without approval (no ledger row), wrong hash, revoke, price change |
| A5-budget | average estimate in guards | **fixed** | requests of purpose benchmark and every scoped request are reserved on their upper bound (input bytes, max output tokens, highest output rate incl. reasoning); a paid request without an output limit is refused; budget hierarchy router → purpose → campaign → phase (shared) → experiment → unit (`lab_campaigns`, `lab_phases`, `usage_ledger.scopes`); reserved + settled + unknown count; campaign limit = sum of phase caps, so the unallocated reserve is never spent | upper bound ≥ actual, unknown bound, reservations and unknowns count, shared phase, reserve, unit cap |
| A11 | prompt version race | **fixed** | `INSERT … ON CONFLICT DO UPDATE` | 8 parallel registrations |
| A5 | reproducibility gaps | **fixed** | experiment stores exact texts and SHA-256 of translator system template, editor and judge prompts, MT template specification and spec-file hash, engine and domain versions, models, endpoints, parameters, prices, dataset and rubric versions, input hashes per configuration and sample; `verify()` (`GET /api/lab/experiments/{id}/verify`); new version from a previous configuration without touching history (`POST …/versions`). Found while testing: the judge prompt listed criteria in JSONB key order, which changes after a reload; now a fixed order | record, verify, changed prompt detected, new version |
| A7-review | second review overwrote the first | **fixed** | `lab_reviews`: every version kept (reviewer, date, scores, critical errors, note, corrected text, edit volume, previous version); several reviewers; final score rule: the review an admin chose, else the single reviewer's latest, else the mean of each reviewer's latest; approvals can be revoked (reason required) or superseded, history kept | history, two reviewers, chosen final, supersede, revoke |
| A8-inj | no injection test | **fixed (mock)** | dataset `injection_v1.json` (7 original passages: ignore instructions, change format, skip text, reveal context, add text, swap ids, manipulate the judge); tests with a translator, editor and judge that obey the injection: unknown ids dropped, lost text found, added text flagged, judge scores clamped and unknown fields ignored, auto checks independent; Hy-MT keeps the official template. A mock test is not proof for a real model: real resistance is measured in P1 / P2 | 8 tests |
| A1 | lab-demo enabled mock models | **fixed** | `lab-demo` refused when `QF_ENV=production`; its models are created disabled; the router never lets a mock provider answer a production route on a production installation; the route API refuses mock models there | 2 tests |
| A6 | model identity | P0 (separate PR) | see `docs/TRANSLATION_LAB_P0_PLAN.md` | |
| A7 | configuration UI | P0 | | |
| A8 | editor UI | P0 (the corrected copy is already stored per review version through the API) | | |
| A9 | reference dataset v2 | P0 | | |
| A10 | data retention and rights | P0 (check, no code) | | |

Not in this PR: UI for review history, phases and the call journal (API only for now; the P0 PR adds the editor
UI). Benchmark plan v3: `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md`.
