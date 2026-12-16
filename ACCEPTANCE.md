# Acceptance log

Owner acceptances of stages, newest last. Each entry: what was accepted, on which commit, with which checks.

## Translation Engine, stage 1: Model Registry (HY-MT, model families)

- Accepted by the owner: 2026-12-16 09:37 UTC (preliminary 09:18 UTC on the report; final after push and CI).
- Code: PR #1 merged into `merge/v3` (merge commit 3648fd3); PR #2 (manual CI trigger, this log) merged after it.
- Scope: migration 0020 (model types GENERAL_LLM / MACHINE_TRANSLATION, `ai_model_families`, `spec_key`,
  `prompt_template_set`), dynamic family registry, Hy-MT1.5 / Hy-MT2 / Hy-MT3 specs and official templates, MT guard,
  presets OpenRouter / custom / self-hosted / direct vendor APIs, admin /ai family table and model type.
- CI (GitHub Actions) on 36abfcd and 5723034: push, pull_request and manual runs green. Backend: ruff clean,
  pytest 274 passed, 1 skipped. Frontend: typecheck and build pass.
- The one skipped test: `tests/test_qcore.py::test_project_title_list_imports_without_duplicates`. It imports the
  owner's list of 60 dramas from `/mnt/project-files/qivara-drama/dramas_titles_2026-12-11.csv`, a project file that
  is not in the repository (and not mounted in CI or in this build sandbox), so it is skipped by design
  (`skipif`, reason "project title list not mounted"). It is unrelated to stage 1; it runs where that file exists.
- Not done in stage 1 by the owner's rules: no production deployment, no paid inference.

## Translation Engine, stage 2: Model Capability Registry + Translation Adapter (LITERARY)

- Preliminary acceptance by the owner: 2026-12-16 10:05 UTC, with 11 final checks required before merging. The
  owner allowed the merge of PR #4 into `merge/v3` if the checks pass, CI is green and there are no conflicts;
  final acceptance is recorded with that merge.
- Code: PR #4 (commits 3392219, 2c3af45 and this log entry), migration 0021.
- Final checks (all on mock endpoints, tests `test_1..test_11` in `backend/tests/test_translation_engine.py`):
  worker crash after the provider answer (call journal replay, one ledger row per chunk); double delivery and two
  workers (job lease, one runner, checkpoint only under the lease); ledger and checkpoint idempotency (no promise of
  exactly-once billing where the provider has no idempotency); bounded retries and split depth; conservative limits
  for unverified context window / output; RU and EN independent; Identity Lock kept through splits and fallback and
  re-checked on assembled segments; budget reserved before every retry and fallback, optional job cost cap; spoiler
  boundary of Story Intelligence; an incomplete chapter cannot be saved; reproducibility check (`jobs.verify`).
- CI (GitHub Actions) on 2c3af45: push and pull_request green. Backend: ruff clean, pytest 303 passed, 1 skipped
  (the same file-dependent test as in stage 1). Frontend: typecheck and build pass.
- Not done by the owner's rules: no production deployment, no paid inference, no GPU.
- Open, not lost: admin pages for capabilities and engine jobs come with stage 3 (Translation Lab UI); connection to
  the automatic chapter pipeline is stage 6 "Production integration", after the real benchmark and the owner's
  approval of the profiles (docs/TRANSLATION_ROADMAP.md).
