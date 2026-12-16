# Translation Lab: plan of the real benchmark (for owner approval)

Status: **proposal, nothing runs until the owner approves it in writing.** No paid request has been sent. Prices
below were read on 2026-12-16 from the free public model lists of OpenRouter and Atlas Cloud (no inference). Before
the run the Lab re-reads prices from the registry and shows its own forecast; the experiment needs an approved
maximum budget and the confirmed forecast sum.

## What is compared

Separately for CN → RU and CN → EN (two experiments per step, never mixed). Four configuration kinds:

| # | Kind | Translator | Editor | Provider (price per 1M in / out, USD) |
|---|---|---|---|---|
| 1 | MACHINE_TRANSLATION | Hy-MT2 7B | — | OpenRouter `tencent/hy-mt2-7b` 0.074 / 0.295 |
| 2 | MACHINE_TRANSLATION | Hy-MT2 30B-A3B | — | OpenRouter `tencent/hy-mt2-30b-a3b` 0.074 / 0.295 |
| 3 | MT + LLM Editor | Hy-MT2 30B-A3B | Qwen 3.7 Plus | editor: Atlas `qwen/qwen3.7-plus` 0.40 / 1.60 |
| 4 | MT + LLM Editor | Hy-MT2 7B | DeepSeek V4.1 Flash | editor: Atlas `deepseek-ai/deepseek-v4.1-flash` 0.30 / 1.20 |
| 5 | GENERAL_LLM | DeepSeek V4.1 Flash (current production translator) | — | Atlas 0.30 / 1.20 |
| 6 | GENERAL_LLM | Qwen 3.7 Plus | — | Atlas 0.40 / 1.60 |
| 7 | GENERAL_LLM | GLM-5.3 | — | Atlas `zai-org/glm-5.3` 1.40 / 4.40 |
| 8 | GENERAL_LLM | MiniMax M3 | — | OpenRouter `minimax/minimax-m3` 0.30 / 1.20 |
| 9 | GENERAL_LLM | MiMo v2.6 Pro | — | Atlas `xiaomi/mimo-v2.6-pro` 0.435 / 0.87 |
| 10 | GENERAL_LLM | Kimi K3 | — | Atlas `moonshotai/kimi-k3` 3.00 / 15.00 |
| 11 | GENERAL_LLM + LLM Editor | DeepSeek V4.1 Flash | Qwen 3.7 Plus | Atlas |

The Lab allows at most 8 configurations per experiment, so each language is split into two experiments on the same
dataset version (1–6 + 11 + one of 7–10, then the rest), with the same judges and rubric.

Independent AI judges (never a translator or editor of the same experiment): **GLM-5.4** (Atlas `zai-org/glm-5.4`,
1.40 / 4.40) and **Kimi K3.1 Pro** (Atlas `moonshotai/kimi-k3.1-pro`, 2.00 / 10.00). Reasoning off for all models.
The owner or an editor adds the human review (method weights 25/20/15/10/10/10/5/5); without it every result stays
"preliminary" and no configuration can be recorded as approved.

## Texts

| Set | Volume | Repeats | Purpose |
|---|---|---|---|
| Reference set v1 (11 original passages: xianxia, xuanhuan, wuxia, historical romance, modern romance, urban fantasy, system novel, dialogue, complex description, idioms, ensemble scene) | 1,051 Chinese characters | 2 (stability) | method check, genre coverage |
| Real chapters from the catalog, spoiler-safe context, 2 chapters from each of 3 priority novels of different genres (e.g. 逐玉, 我师兄实在太稳健了, 重生之女将星) | about 18,000 characters (6 x ~3,000) | 1 | real-world quality and cost per chapter |

## Budget

Forecast with the Lab's own method (tokens: RU output 2.0x, EN 1.6x the source; +25 % for retries, splits and
fallbacks; two judges per result):

| Step | Forecast | Proposed maximum (hard stop) |
|---|---|---|
| CN → RU, 11 configurations | ≈ $8.7 | $10 |
| CN → EN, 11 configurations | ≈ $8.0 | $10 |
| **Total** | **≈ $16.7** | **$20** |

Cheapest per configuration ≈ $0.57–0.75 per language (Hy-MT, DeepSeek, MiniMax, MiMo); Kimi K3 as translator
≈ $1.4–1.6 (expensive output). Judges are about 80 % of the cost of the cheap configurations: if the owner wants to
save, one judge instead of two halves that part (then the human review matters even more).

Notes:
- The global AI budget is $5/day, $50/month. This benchmark either runs over about four days within it (the
  experiment stops as "held" when the daily budget is reached and resumes the next day without paying twice), or the
  owner temporarily allows a separate benchmark budget (scope purpose = benchmark).
- OpenRouter needs `OPENROUTER_API_KEY` on the server; Hy-MT2 on OpenRouter accepts only temperature / max tokens /
  stop (no top_p / top_k), recorded per endpoint in the capability registry.
- Hy-MT1.5 and Hy-MT3 are not offered by any gateway: they need a self-hosted GPU endpoint (stage 4), not part of
  this plan.

## Order (each step only with the owner's separate OK)

1. Approve this plan, the model list and the $20 cap (or change them).
2. Owner sets `OPENROUTER_API_KEY` on the server; free connection check; models imported disabled, enabled for the
   Lab only (the Lab may test models that are not in production routes).
3. Step RU: create the two experiments, show the Lab forecast, owner confirms the sum; run; owner reviews blind.
4. Step EN: the same.
5. Report: rankings per language, genre and configuration, critical errors, cost per 1,000 characters / chapter /
   novel (actual vs forecast); the owner decides which configurations to record for Economy / Balanced / Premium.
   Connection to the production chapter pipeline is stage 6, separately approved.
