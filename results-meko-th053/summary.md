# Benchmark summary

Generated 2026-12-15T00:39:17+00:00 by `python -m storefront_memory bench`. 76 SYNTHETIC tickets (seed 7), LLM `offline`, memory backend `meko`, reuse threshold 0.53.

Real run of this code on SYNTHETIC tickets. Token counts are estimates (chars/4) unless usage_source says provider.

| Metric | No shared memory (full history) | Shared memory |
|---|---:|---:|
| LLM calls | 76 | 35 |
| Prompt tokens (est.) | 228892 | 17208 |
| Total tokens (est.) | 234058 | 19541 |
| Avg prompt tokens / ticket | 3011.7 | 226.4 |
| Largest single prompt | 5817 | 545 |
| Repeat tickets (root cause already solved) | 61 | 61 |
| ...of which solved again from scratch by LLM | 61 | 20 |
| Repeat-resolution rate | 1.0 | 0.328 |
| Memory reuses (no LLM call) | 0 | 41 |
| Cross-agent reuses | 0 | 22 |
| Wrong reuses | 0 | 1 |
| Accuracy vs hidden ground truth | 0.961 | 0.974 |
| Accuracy on vague tickets | 0.893 | 0.929 |
| Escalated as UNKNOWN | 0 | 0 |

Prompt tokens reduced by **92.5%**, LLM calls reduced by **53.9%**.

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

