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
