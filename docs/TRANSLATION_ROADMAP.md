# Translation Engine roadmap (Model Registry, MT adapter, Translation Lab)

Owner requests of 2026-12-16. One stage at a time: development, tests, GitHub + CI, owner acceptance, then the
next stage. No production deployment, no paid inference, no GPU rental and no download of large model weights
without the owner's separate consent.

## Stages

| Stage | Content | State |
|---|---|---|
| 1. Registry | model types GENERAL_LLM / MACHINE_TRANSLATION, dynamic family table, provider presets (OpenRouter, custom, self-hosted, direct vendor APIs), Hy-MT specs and official templates (migration 0020) | Accepted 2026-12-16 |
| 2. Model Capability Registry + Translation Adapter (LITERARY) | migration 0021, `backend/app/services/translation/engine/` | Accepted 2026-12-16 (merged with PR #4) |
| 3. Translation Lab (includes the admin pages for capabilities and engine jobs) | migrations 0022 + 0023 (audit remediation), `backend/app/services/lab/`, admin /translation-lab; audit docs/TRANSLATION_LAB_AUDIT_2026-12-16.md; real benchmark plan v3 in docs/TRANSLATION_LAB_BENCHMARK_PLAN.md; free preparation docs/TRANSLATION_LAB_P0_PLAN.md | Done with audit fixes, awaiting owner acceptance and merge permission (started 2026-12-16 10:05 UTC) |
| 4. Self-hosted GPU endpoints | architecture only: endpoint registration in the admin, GPU-hour / processing / idle accounting, cost per chapter | Not started |
| 5. Live import and estimate | Atlas Cloud and OpenRouter lists, current prices, budget estimate for paid tests | Free list reads allowed 2026-12-16; paid tests need approval |
| 6. Production integration | Translation Adapter connected to the automatic chapter pipeline (RU and EN), production profiles per language and genre chosen from the Lab results; experimental configurations never reach production automatically | Not started; only after stage 5 and the owner's approval of the profiles |

## Stage 2 requirements (owner, 2026-12-16)

### Model Capability Registry
Characteristics are stored per concrete model version AND endpoint (the same weights served by OpenRouter, Atlas
or an own GPU can differ):
source and target languages; context window; maximum output tokens; terminology support; glossary support;
context support; formatting preservation; system prompt support; structured output; batch processing; streaming;
reasoning support; embedding support; deployment type (gateway / vendor API / self-hosted); model license;
commercial usage restrictions; provider data retention policy; source of each characteristic; date of last check.

Each characteristic carries a status: `confirmed` (checked by us on this endpoint: provider API, our own test),
`declared` (stated by the model author or provider documentation), `unverified`.

Limits are never copied across generations or endpoints automatically: Hy-MT2 and Hy-MT3 READMEs both state
max_context 8192, HY-MT1.5 states none; OpenRouter confirms 8192 / 4096 for its three Hy-MT2 endpoints. Each model
and endpoint is checked on its own. Stage 1 data (`mt_model_specs.json`) becomes `declared` entries.

Facts read 2026-12-16 from the live lists (free, no inference):
- OpenRouter `tencent/hy-mt2-1.8b`: $0.044 / $0.177 per 1M, context 8192, max output 4096, parameters
  max_tokens, max_completion_tokens, stop, temperature (no top_p / top_k / repetition_penalty, so the authors'
  recommended sampling cannot be fully applied there).
- OpenRouter `tencent/hy-mt2-7b`, `tencent/hy-mt2-30b-a3b`: $0.074 / $0.295 per 1M, 8192 / 4096, parameters as
  above plus response_format, structured_outputs.
- Atlas Cloud: no Hy-MT model (Tencent general models `tencent/hy3`, `tencent/hy4` only; also Xiaomi MiMo v2.6,
  Doubao Seed 2.x). Hy-MT1.5 and Hy-MT3 are not on either gateway: self-hosted only.

### Universal Translation Architecture: Domain Profiles
Long term, Qivara's translation technology may become a standalone professional service for Chinese content.
Universal components of the adapter (segmentation, token budgeting, templates, terminology, assembly,
completeness, retries, cost) are not tied to novels; novel-specific inputs (work memory, Character Identity Lock,
chapters) enter through a domain profile.

| Domain profile | State |
|---|---|
| LITERARY | Stage 2 |
| TECHNICAL, FINANCIAL, SCIENTIFIC, LEGAL, BUSINESS, SOFTWARE, GENERAL | Long-term roadmap only |

No refactoring of the existing system for the future product.

### Translation Adapter
Direct CN → RU and CN → EN (independent); model-specific templates; terminology and context passed according to
the model's capabilities; source segment ids preserved; safe splitting of long texts; input and output token
control; truncated-answer detection; document structure restoration; completeness check; fallback; retries; cost
accounting; reproducibility (template version, model, endpoint, parameters, glossary version and source hash stored
with every result). Never long general LLM prompts for MACHINE_TRANSLATION models.

## Stage 3 requirements: Translation Lab
Compare: pure GENERAL_LLM translation; pure MACHINE_TRANSLATION; MACHINE_TRANSLATION + LLM editing; GENERAL_LLM +
LLM editing; combinations of translator, editor and independent QA. Quality scored separately for Russian and
English. Stored: prompt versions, models, source texts, glossaries, generation parameters, actual costs.
Also (earlier request of the same day): blind comparison, several independent AI judges plus editor scores, stage
costs including reasoning tokens, cache, retries, speed, omissions, terminology errors, refusals; ratings by genre
(historical, cultivation, fantasy, modern romance, palace intrigue); best production profiles per language and
genre. Paid tests start only after the owner sees models, prices and the budget estimate and approves.

## Stage 4: GPU
Architecture support for own GPU endpoints only. No GPU rental, no large weight downloads, no paid compute without
the owner's consent.
