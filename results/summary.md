# Benchmark summary

Generated 2026-12-01T00:35:57+00:00 by `python -m storefront_memory bench`. 76 SYNTHETIC tickets (seed 7), LLM `offline`, memory backend `local`, reuse threshold 0.3.

Real run of this code on SYNTHETIC tickets. Token counts are estimates (chars/4) unless usage_source says provider.

| Metric | No shared memory (full history) | Shared memory |
|---|---:|---:|
| LLM calls | 76 | 41 |
| Prompt tokens (est.) | 228892 | 15814 |
| Total tokens (est.) | 234058 | 18573 |
| Avg prompt tokens / ticket | 3011.7 | 208.1 |
| Largest single prompt | 5817 | 532 |
| Repeat tickets (root cause already solved) | 61 | 61 |
| ...of which solved again from scratch by LLM | 61 | 26 |
| Repeat-resolution rate | 1.0 | 0.426 |
| Memory reuses (no LLM call) | 0 | 35 |
| Cross-agent reuses | 0 | 11 |
| Wrong reuses | 0 | 1 |
| Accuracy vs hidden ground truth | 0.961 | 0.961 |
| Accuracy on vague tickets | 0.893 | 0.893 |
| Escalated as UNKNOWN | 0 | 0 |

Prompt tokens reduced by **93.1%**, LLM calls reduced by **46.1%**.

## Reuse-threshold sweep (local memory, offline LLM)

| threshold | LLM calls | prompt tokens | reuses | wrong reuses | accuracy |
|---:|---:|---:|---:|---:|---:|
| 0.15 | 25 | 8092 | 51 | 1 | 0.961 |
| 0.2 | 30 | 10294 | 46 | 1 | 0.961 |
| 0.25 | 37 | 13711 | 39 | 1 | 0.961 |
| 0.3 | 41 | 15814 | 35 | 1 | 0.961 |
| 0.35 | 45 | 18141 | 31 | 1 | 0.961 |
| 0.4 | 49 | 20203 | 27 | 1 | 0.961 |
| 0.5 | 56 | 23776 | 20 | 0 | 0.961 |
| 0.6 | 59 | 25386 | 17 | 0 | 0.961 |
| 1.01 | 76 | 34666 | 0 | 0 | 0.961 |

Threshold 1.01 = never reuse (memory only used as retrieved context).

