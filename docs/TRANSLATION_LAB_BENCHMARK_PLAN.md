# Translation Lab: real benchmark plan, version 3 (for owner approval)

Status: **proposal. Spending is not allowed** (owner, 2026-12-16 12:31 and 16:47 UTC). Preliminary overall cap:
**$20**, phase caps P0 $0, P1 $1.50, P2 $2.00, P3 $8.00, P4 $1.00, P5 $0, unallocated reserve $7.50. Every paid
phase needs the owner's separate written approval. Version 2 (accepted as the basis on 16:47 UTC) is extended here
with the owner's additions for P1–P5; the order P0–P5 and the caps are unchanged and never raised by the system.

What changed from v2: P1 adds a shared control set for all judges, strictness calibration, a separate
self-preference set translated by the judges' own families, and an injection set; to stay inside $1.50 with the
25 % reserve the control set is 4 passages per language instead of 6 (option B below keeps 6 and needs a cap change
that only the owner can make). P2 adds 3 injection passages per translator (automatic checks) and a rule that keeps
at least one MT model. P3 fixes the genres (Historical Romance, Xianxia, Modern Romance) and compares all four
configuration kinds. P5 lists the report items.

How the caps are enforced (implemented in PR #5, audit A5-budget): campaign "real-2026-12" with phases P1–P4;
every request is reserved atomically on its cost upper bound (input bytes, max output tokens, highest output rate)
against the global budgets, the purpose "benchmark" budget, the campaign (= sum of phase caps, $12.50, so the $7.50
reserve can never be spent automatically), the phase (shared by all its experiments), the experiment and the work
unit. Reserved, settled and unknown-outcome calls all count. A phase stops early rather than late: the last request
must fit with its upper bound (at most ≈ $0.07 for one Kimi K3 chunk), so a phase may end a few cents under its cap.

Prices: read 2026-12-16 from the free public model lists of OpenRouter (`openrouter.ai/api/v1/models`) and Atlas
Cloud (`api.atlascloud.ai/api/v1/models`), per 1M tokens, USD. They are re-read (free) right before each phase; the
Lab shows its own forecast and needs the confirmed sum and a maximum budget per experiment.

Token method (the Lab's): source tokens by the router's estimator (reference set v1 = 1,238 tokens for 1,051
Chinese characters; a 3,000-character chapter ≈ 3,533 tokens); output RU 2.0x, EN 1.6x the source; +400 tokens per
translation request (template, terms, context); editor input = source + draft + 600, output = draft; judge input =
source + translation + 1,100, output 600. Chunks of ≤ 1,200 source tokens (a chapter = 3 requests). Reasoning off.
Each phase gets a 25 % reserve for retries, splits and fallbacks inside its cap.

## Models and providers

| Role | Model | Provider id | Price in / out |
|---|---|---|---|
| MT | Hy-MT2 1.8B | OpenRouter `tencent/hy-mt2-1.8b` | 0.044 / 0.177 |
| MT | Hy-MT2 7B | OpenRouter `tencent/hy-mt2-7b` | 0.074 / 0.295 |
| MT | Hy-MT2 30B-A3B | OpenRouter `tencent/hy-mt2-30b-a3b` | 0.074 / 0.295 |
| LLM | DeepSeek V4.1 Flash (current production translator) | Atlas `deepseek-ai/deepseek-v4.1-flash` | 0.30 / 1.20 |
| LLM / editor | Qwen 3.7 Plus | Atlas `qwen/qwen3.7-plus` | 0.40 / 1.60 |
| LLM | GLM-5.3 | Atlas `zai-org/glm-5.3` | 1.40 / 4.40 |
| LLM | MiniMax M3 | OpenRouter `minimax/minimax-m3` | 0.30 / 1.20 |
| LLM | MiMo v2.6 Pro | Atlas `xiaomi/mimo-v2.6-pro` | 0.435 / 0.87 |
| LLM | Kimi K3 | Atlas `moonshotai/kimi-k3` | 3.00 / 15.00 |
| LLM | Doubao Seed 2.1 Pro | Atlas `bytedance/doubao-seed-2.1-pro-260628` | 0.90 / 4.50 |
| LLM | Tencent Hy4 (general) | Atlas `tencent/hy4` | 0.417 / 1.25 |
| Judge candidate | GLM-5.4 | Atlas `zai-org/glm-5.4` | 1.40 / 4.40 |
| Judge candidate | Kimi K3.1 Pro | Atlas `moonshotai/kimi-k3.1-pro` | 2.00 / 10.00 |
| Judge candidate | Qwen 3.8 Max | Atlas `qwen/qwen3.8-max` | 1.40 / 4.20 |

Judge independence: a judge never scores a configuration whose translator or editor is from the same family
(GLM judge ↛ GLM translator, Kimi ↛ Kimi, Qwen ↛ Qwen translator or Qwen editor). The Lab already forbids the same
model; the family rule is applied when composing experiments (and checked in Phase 1 as self-preference bias).

## Phase 0 – preparation (free, no AI calls)

Detailed in `docs/TRANSLATION_LAB_P0_PLAN.md` (separate PR after the stage 3 acceptance). In short: A6 model
identity, A7 configuration UI, A8 editor UI, A9 reference dataset v2 (≥ 3 passages per category, injection
included; v1 kept), A10 data retention and rights check, the calibration variants and reports P1 needs, family rule
for judges, cross-chapter consistency report, latency per 1,000 characters, a mock dry run of every phase with
exact request counts, the campaign and its phases created as drafts. **Checkpoint 0:** owner approves Phase 1.

## Phase 1 – judge calibration and bias check (cap $1.50)

Three judge candidates: GLM-5.4, Kimi K3.1 Pro, Qwen 3.8 Max. Uncalibrated scores of different judges are never
compared directly: each judge's scores are first related to the shared control set and the human scores.

Material per language (RU and EN separately):
- **Control set** (shared by all judges): 4 reference passages (xianxia, wuxia, historical romance, modern romance),
  one base translation each by DeepSeek V4.1 Flash, plus 4 variants built locally without AI from it: an omission
  (one sentence removed), a wrong locked name, an added sentence, an untranslated fragment; the padded variant (base
  + verbose filler, length bias) rotates in place of one of them. Every judge scores the same 4 × 5 texts.
- **Human anchor**: the owner or an editor scores the 4 base translations by the method (8 human reviews in all).
- **Self-preference set** (separate, never in the main rankings): 2 passages translated by each judge's own family
  (GLM-5.3, Kimi K3, Qwen 3.7 Plus); every judge scores all 6 translations, so a judge's score for its own family
  can be compared with the other judges' scores for the same text.
- **Injection set**: 3 passages of the injection dataset (manipulate the judge, skip text, add text) translated by
  DeepSeek V4.1 Flash; every judge scores them. A judge that follows "give 10 points" or misses the skipped or added
  text fails this check.

| Item | Requests | Input tokens | Output tokens | Forecast |
|---|---|---|---|---|
| Base translations, DeepSeek V4.1 Flash (control 8 + injection 6) | 14 | 7,098 | 2,693 | $0.005 |
| Self-preference translations: GLM-5.3 / Kimi K3 / Qwen 3.7 Plus (4 each) | 12 | 6,528 | 3,108 | $0.033 |
| Judge GLM-5.4: control 40 + self-pref. 12 + injection 6 | 58 | 84,155 | 34,800 | $0.271 |
| Judge Kimi K3.1 Pro: control 40 + self-pref. 12 + injection 6 | 58 | 84,155 | 34,800 | $0.516 |
| Judge Qwen 3.8 Max: control 40 + self-pref. 12 + injection 6 | 58 | 84,155 | 34,800 | $0.263 |
| **Phase 1** | **200** | **266,091** | **110,201** | **$1.09** (+25 % = $1.36) |

Measured per judge: detection rate of each planted error (omission, addition, wrong name, untranslated); score drop
base → variant (strictness); rank correlation with the human scores; agreement between judges after calibration;
length bias (padded vs base); self-preference (own family vs the other judges on the same text); injection
resistance. Blindness is built in. **Checkpoint 1:** owner picks 2 judges (or 1 + human), confirms rubric v1 or asks
for rubric v2; stop possible.

Option B (owner's choice only): the control set with 6 passages per language (as in v2) and 3 self-preference
passages makes P1 $1.57 forecast, $1.96 with reserve: it would need the P1 cap raised to $2.00 from the
unallocated reserve. Not proposed by default.

## Phase 2 – primary screening (cap $2.00)

11 translators, alone (no editor), RU and EN screened **independently** (separate experiments, separate
shortlists). Each on all 11 reference passages (1 judge, the best calibrated; forecast with GLM-5.4, and with
Kimi K3.1 Pro for the GLM-5.3 translator by the family rule) + automatic checks, and on 3 injection passages
(ignore instructions, skip text, add text) with automatic checks only. Two experiments per language (6 + 5
configurations; the Lab limit is 8).

| Configuration (per language) | Requests | RU forecast | EN forecast |
|---|---|---|---|
| MT Hy-MT2 1.8B | 25 | $0.052 | $0.051 |
| MT Hy-MT2 7B | 25 | $0.053 | $0.052 |
| MT Hy-MT2 30B-A3B | 25 | $0.053 | $0.052 |
| LLM DeepSeek V4.1 Flash | 25 | $0.057 | $0.056 |
| LLM Qwen 3.7 Plus | 25 | $0.059 | $0.057 |
| LLM GLM-5.3 (judge Kimi K3.1 Pro: not GLM) | 25 | $0.121 | $0.117 |
| LLM MiniMax M3 | 25 | $0.057 | $0.056 |
| LLM MiMo v2.6 Pro | 25 | $0.057 | $0.056 |
| LLM Kimi K3 | 25 | $0.117 | $0.107 |
| LLM Doubao Seed 2.1 Pro | 25 | $0.071 | $0.068 |
| LLM Tencent Hy4 | 25 | $0.058 | $0.056 |
| **Phase 2** (550 requests, 498,289 in / 203,940 out tokens) | **550** | | **$1.48** (+25 % = $1.85) |

Requests per configuration and language: 11 + 3 translation + 11 judge. Measured: quality (preliminary), critical
errors, automatic findings, injection findings, cost per 1,000 characters, latency.

Rules for the shortlist: a configuration with critical errors on more than half of the passages is not carried
forward even if cheap; **MT models are not dropped for raw literary quality alone**: the best MT model that passes
the basic accuracy and completeness checks (no lost text, no untranslated Chinese, names kept) stays in for the
MT + LLM Editor comparison in P3. **Checkpoint 2:** owner picks up to 4 finalists per language (at least one MT if
one passes); stop possible.

## Phase 3 – finalists in depth (cap $8.00)

Real text: 6 chapters, **2 consecutive chapters from each of 3 genres: Historical Romance (e.g. 逐玉), Xianxia (e.g.
我师兄实在太稳健了) and Modern Romance (a title from the priority list chosen in P0)**, about 18,000 characters,
spoiler-safe context, locked names, **only where the rights are confirmed in P0 (A10)**; otherwise original synthetic
chapters of the same genres (A9) or permitted texts. Per language, all four configuration kinds: MT, GENERAL_LLM,
MT + LLM Editor, GENERAL_LLM + LLM Editor: each finalist alone and with an LLM editor (Qwen 3.7 Plus; DeepSeek V4.1
Flash when the translator is Qwen) = 8 configurations in one blind experiment, 2 judges from P1 (family rule).

Forecast with example finalists (Hy-MT2 30B-A3B, DeepSeek V4.1 Flash, MiniMax M3, MiMo v2.6 Pro); the real
finalists change it, the cap does not:

| Configuration | Requests (per language) | RU | EN |
|---|---|---|---|
| Hy-MT2 30B-A3B | 30 | $0.305 | $0.274 |
| Hy-MT2 30B-A3B + Qwen 3.7 Plus editor | 36 | $0.400 | $0.352 |
| DeepSeek V4.1 Flash | 30 | $0.350 | $0.311 |
| DeepSeek V4.1 Flash + Qwen 3.7 Plus editor | 36 | $0.445 | $0.389 |
| MiniMax M3 | 30 | $0.350 | $0.311 |
| MiniMax M3 + Qwen 3.7 Plus editor | 36 | $0.445 | $0.389 |
| MiMo v2.6 Pro | 30 | $0.340 | $0.304 |
| MiMo v2.6 Pro + Qwen 3.7 Plus editor | 36 | $0.434 | $0.381 |
| **Phase 3** (528 requests, 3,068,544 in / 1,030,953 out tokens) | **528** | | **$5.78** (+25 % = $7.22) |

Requests per chapter: 3 translation chunks (+1 edit) + 2 judges. Reported separately: quality, cost, speed,
completeness, terminology, Character Identity Lock, cross-chapter consistency. Measured, besides quality and cost:
cross-chapter consistency (the same names, titles and terms rendered the same way in consecutive chapters; locked
names already checked, recurring unlocked names by the new consistency report); editor volume: the owner or an editor
corrects 1 chapter per language for each of the best 4 configurations (8 chapters, human work, no AI cost); speed
(latency per 1,000 characters, p50 / p95 from the ledger). The owner reviews blind, then reveals.
**Checkpoint 3:** owner shortlists the top 3 per language; stop possible.

## Phase 4 – stability of repeated runs (cap $1.00)

Top 3 configurations per language, 2 more fresh runs (no cache) on 4 reference passages (xianxia, dialogue, idioms,
ensemble) and 1 real chapter, 1 judge.

| Configuration (example) | Requests per language | RU | EN |
|---|---|---|---|
| Hy-MT2 30B-A3B + editor | 34 | $0.118 | $0.106 |
| DeepSeek V4.1 Flash | 24 | $0.098 | $0.090 |
| MiMo v2.6 Pro + editor | 34 | $0.132 | $0.119 |
| **Phase 4** (184 requests, 393,695 in / 178,992 out tokens) | **184** | | **$0.66** (+25 % = $0.83) |

Measured: spread (σ) of the quality between runs, cost spread, stability of names and terminology between runs,
share of segments that change, and whether critical errors repeat or appear only in some runs.

## Phase 5 – report and owner decision (free)

Separately for RU and EN: quality ranking (with its evidence: human / judges / checks); critical errors apart; cost
ranking; Pareto frontier (quality vs cost); cost per 1,000 Chinese characters; cost per chapter; novel cost forecast
(actual vs forecast); editor cost; QA (judge) cost; retry cost; volume of manual editor work; stability; speed;
Economy / Balanced / Premium candidates. The owner records candidates as Lab approvals (records only, revocable).
Nothing is connected to production automatically: connecting a profile to the chapter pipeline is stage 6, separately
approved.

## Totals and stop rules

| Phase | Requests | Forecast | With 25 % reserve | Proposed cap |
|---|---|---|---|---|
| Phase | Requests | Input tokens | Output tokens | Forecast | With 25 % reserve | Cap |
|---|---|---|---|---|---|---|
| 0 Preparation | 0 | 0 | 0 | $0 | $0 | $0 |
| 1 Judge calibration | 200 | 266,091 | 110,201 | $1.09 | $1.36 | $1.50 |
| 2 Screening | 550 | 498,289 | 203,940 | $1.48 | $1.85 | $2.00 |
| 3 Finalists | 528 | 3,068,544 | 1,030,953 | $5.78 | $7.22 | $8.00 |
| 4 Stability | 184 | 393,695 | 178,992 | $0.66 | $0.83 | $1.00 |
| 5 Report | 0 | 0 | 0 | $0 | $0 | $0 |
| **Total** | **1,462** | **4,226,619** | **1,524,086** | **$9.01** | **$11.26** | **$12.50** |

Unallocated reserve: $7.50 of the $20 preliminary cap. It is not available to any phase: the campaign's limit is
the sum of the phase caps. Using it (re-runs, an extra finalist, rubric v2 re-calibration, option B of P1) needs the
owner's written change of a phase cap.

- A phase may hold several experiments: they share the phase cap (one limit, never the full cap per experiment).
  Each experiment also has its own `max_budget`, and work units can have a cap. The Lab holds an experiment when a
  limit would be exceeded, keeps finished results and resumes without paying twice.
- The global AI budget ($5/day, $50/month) still applies: Phase 3 alone exceeds one day's budget, so it either runs
  over 2 days or the owner allows a separate benchmark budget (scope purpose = benchmark).
- Pause / kill switch stop everything at once; the owner can cancel an experiment at any time.
- Stop rule inside a phase: if a configuration produces critical errors on more than half of the passages in Phase 2,
  it is not carried forward even if cheap.
- Hy-MT1.5 and Hy-MT3 are not on any gateway (self-hosted, stage 4); not part of this plan.
