# Translation Lab: Phase P0 plan (free preparation, no AI calls)

Status: plan for the owner. P0 starts only after the owner accepts stage 3 (PR #5) and is delivered as a **separate
PR**. P0 spends nothing: no paid request, no GPU, no deploy. Its end is Checkpoint 0, where the owner decides on
Phase 1 (cap $1.50) of `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md` v3.

## 1. Code and data (separate PR, mock tests only)

| # | Item | What is delivered | Acceptance check (mock) |
|---|---|---|---|
| A6 | Model identity | per call: provider model id, `model_reported`, call date, endpoint, the version the provider states (if any); experiment and report show "limited reproducibility" when the provider does not disclose weight versions | test: a different `model_reported` within one experiment is flagged |
| A7 | Configuration UI | in the experiment form: Hy-MT template mode (only the modes of that template set), temperature and the other generation parameters the endpoint supports (from the capability registry; unsupported ones hidden), chunk size, context, terminology, Identity Lock, editor, judges | test: a parameter the endpoint does not support cannot be submitted; UI typecheck + build |
| A8 | Human editor UI | side-by-side editor next to the Chinese original; stores the raw translation, the corrected text and the volume of manual changes as a new review version (history kept, A7-review) | test: edit volume computed; previous versions intact |
| A9 | Reference dataset v2 | original synthetic passages: 7 literary genres, dialogue, description, idioms, many characters, prompt injection; at least 3 passages per category; v1 kept unchanged for regression tests and cheap screening | test: ≥ 3 per category, v1 hash unchanged; a larger dataset never raises an approved budget (forecast recomputed, approval needed again) |
| — | Calibration material for P1 | local (no AI) variants of a translation: omission, wrong locked name, added sentence, untranslated fragment, padded; judge agreement report; family rule for judges (no judge of the translator's or editor's family in main rankings); self-preference set kept apart | tests on mock judges |
| — | Reports for P3–P5 | cross-chapter consistency of names, titles and terms; latency per 1,000 characters (p50 / p95); Pareto frontier; editor / QA / retry cost columns | tests on mock runs |
| — | Dry run | every phase of plan v3 run on mock models, printing the exact request and token counts per phase | counts equal the plan's tables (or the plan is corrected) |
| — | Campaign | campaign "real-2026-12" with phases P1 $1.50, P2 $2.00, P3 $8.00, P4 $1.00 created as drafts (reserve $7.50 not allocated) | phases stay draft: nothing can spend until the owner approves a phase |

## 2. Checks without code (A10: data retention and rights)

Before any real chapter is sent to a model:

- Atlas Cloud terms: storage of requests and responses, use for training, privacy settings, routing restrictions.
- OpenRouter terms, its data-policy settings (no-training / zero-retention routing where offered), and **the terms of
  each actual upstream provider** an OpenRouter or Atlas model is routed to: a gateway's policy is not assumed to
  apply to its upstream providers.
- Rights to the source chapters used in P3 (the three genres), recorded per title.
- Result recorded per endpoint in the capability registry (`data_retention`: confirmed / declared / unverified, with
  source and check date).
- If retention terms are unknown or rights are not confirmed, P3 uses original synthetic chapters (A9) or permitted
  texts instead of catalog chapters.

## 3. Owner actions at the end of P0

1. Review the P0 PR (mock tests, dry-run counts, A10 table).
2. Set `OPENROUTER_API_KEY` on the server if OpenRouter models are used (a free connection check follows; no
   inference).
3. Decide on Phase 1: approve the phase and its cap $1.50 in writing (in the Lab: phase approval with the confirmed
   limit), or stop.

Nothing in P0 enables live calls, changes routes or profiles, or touches production, Hostinger, Contabo or the
Knowledge Engine.
