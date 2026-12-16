# Translation Lab: real benchmark plan, version 2 (for owner approval)

Status: **proposal. Spending is not allowed yet** (owner, 2026-12-16 12:31 UTC). Preliminary overall cap: **$20**.
Nothing below runs without the owner's separate written approval of each phase. Version 1 (one-shot run of 11
configurations, ≈ $16.7) is replaced by this phased plan.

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

- Fix the audit findings that touch spending before any paid phase: A4 (lease for parallel runs), A2 (paid status
  re-check), A5-budget (upper-bound guard). Code change → its own PR and owner acceptance.
- Small Lab additions the plan needs (same PR or a follow-up, owner decides): calibration variants (below), judge
  agreement report, family rule for judges, cross-chapter consistency report, latency per 1,000 characters.
- Re-read prices; import models disabled; confirm data retention of OpenRouter and Atlas endpoints (A10).
- Owner sets `OPENROUTER_API_KEY` on the server; free connection check.
- Dry run of every phase on mock models (shows the exact request counts below).
- **Checkpoint 0:** owner approves Phase 1 and its cap.

## Phase 1 – judge calibration and bias check (cap $1.50)

Material: 6 reference passages (xianxia, wuxia, historical romance, modern romance, idioms, ensemble) per language.
One base translation each by DeepSeek V4.1 Flash. From it the Lab builds 4 variants locally, without AI:
an omission (one sentence removed), a wrong locked name, an added sentence, an untranslated fragment; plus the
padded variant (base + verbose filler) for length bias, counted within the 4 by rotation. The owner (or an editor)
scores the 6 base translations per language by the method (12 human reviews).

Each of the 3 judge candidates scores 6 passages × 5 versions per language.

| Item | Requests | Input tokens | Output tokens | Forecast |
|---|---|---|---|---|
| Base translations, DeepSeek V4.1 Flash, RU + EN | 12 | 6,264 | 2,635 | $0.005 |
| Judge GLM-5.4, RU + EN | 60 | 86,495 | 36,000 | $0.280 |
| Judge Kimi K3.1 Pro, RU + EN | 60 | 86,495 | 36,000 | $0.533 |
| Judge Qwen 3.8 Max, RU + EN | 60 | 86,495 | 36,000 | $0.272 |
| **Phase 1** | **192** | **265,752** | **110,635** | **$1.09** (+25 % = $1.36) |

Measured: detection rate of each planted error type per judge; score drop base → variant; agreement with the
owner's scores (rank correlation); agreement between judges; length bias (padded vs base); self-preference (family);
stability (Phase 4 repeats the judges on the same texts). Blindness is built in (judges never see model names).
**Checkpoint 1:** owner picks 2 judges (or 1 + human), confirms rubric v1 or asks for rubric v2.

## Phase 2 – primary screening (cap $2.00)

11 translators, alone (no editor), on all 11 reference passages, once, per language, 1 judge (the best calibrated;
forecast with GLM-5.4) + automatic checks. Two experiments per language (6 + 5 configurations; the Lab limit is 8).

| Configuration (per language) | Requests | RU forecast | EN forecast |
|---|---|---|---|
| MT Hy-MT2 1.8B | 22 | $0.052 | $0.051 |
| MT Hy-MT2 7B | 22 | $0.052 | $0.051 |
| MT Hy-MT2 30B-A3B | 22 | $0.052 | $0.051 |
| LLM DeepSeek V4.1 Flash | 22 | $0.056 | $0.055 |
| LLM Qwen 3.7 Plus | 22 | $0.057 | $0.056 |
| LLM GLM-5.3 (judge: not GLM) | 22 | $0.070 | $0.067 |
| LLM MiniMax M3 | 22 | $0.056 | $0.055 |
| LLM MiMo v2.6 Pro | 22 | $0.056 | $0.055 |
| LLM Kimi K3 | 22 | $0.105 | $0.097 |
| LLM Doubao Seed 2.1 Pro | 22 | $0.067 | $0.064 |
| LLM Tencent Hy4 | 22 | $0.057 | $0.055 |
| **Phase 2** (484 requests, 466,496 in / 194,224 out tokens) | **484** | | **$1.34** (+25 % = $1.67) |

Requests per configuration and language: 11 translation + 11 judge. Measured: quality (preliminary), critical
errors, automatic findings, cost per 1,000 characters, latency. **Checkpoint 2:** owner picks up to 4 finalists per
language (the Lab shows quality vs cost); stop possible here.

## Phase 3 – finalists in depth (cap $8.00)

Real text: 6 chapters, 2 consecutive chapters from each of 3 priority novels of different genres (e.g. 逐玉
historical romance, 我师兄实在太稳健了 xianxia, 重生之女将星 historical), about 18,000 characters, spoiler-safe context,
locked names. Per language: each finalist alone and with an LLM editor (Qwen 3.7 Plus; DeepSeek V4.1 Flash when the
translator is Qwen) = 8 configurations in one blind experiment, 2 judges.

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

Requests per chapter: 3 translation chunks (+1 edit) + 2 judges. Measured, besides quality and cost:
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

Measured: σ of the scores between runs, share of segments that change, critical errors that appear only in some runs.

## Phase 5 – report and owner decision (free)

Per language and genre: quality with evidence (human / judges / checks), critical errors apart, quality per dollar
(Pareto front), cost per 1,000 characters, chapter and novel forecast (actual vs forecast), editor volume, speed,
stability, consistency. The owner records Economy / Balanced / Premium candidates. Connecting a profile to the
chapter pipeline is stage 6, separately approved.

## Totals and stop rules

| Phase | Requests | Forecast | With 25 % reserve | Proposed cap |
|---|---|---|---|---|
| 1 Judge calibration | 192 | $1.09 | $1.36 | $1.50 |
| 2 Screening | 484 | $1.34 | $1.67 | $2.00 |
| 3 Finalists | 528 | $5.78 | $7.22 | $8.00 |
| 4 Stability | 184 | $0.66 | $0.83 | $1.00 |
| **Total** | **1,388** | **$8.87** | **$11.09** | **$12.50** |

The remaining $7.50 of the $20 preliminary cap stays unallocated (re-runs, an extra finalist, a rubric v2
re-calibration), each use only with the owner's OK.

- Every phase is its own experiment(s) with `max_budget` = the phase cap; the Lab holds the experiment when the cap
  would be exceeded, keeps finished results and resumes without paying twice.
- The global AI budget ($5/day, $50/month) still applies: Phase 3 alone exceeds one day's budget, so it either runs
  over 2 days or the owner allows a separate benchmark budget (scope purpose = benchmark).
- Pause / kill switch stop everything at once; the owner can cancel an experiment at any time.
- Stop rule inside a phase: if a configuration produces critical errors on more than half of the passages in Phase 2,
  it is not carried forward even if cheap.
- Hy-MT1.5 and Hy-MT3 are not on any gateway (self-hosted, stage 4); not part of this plan.
