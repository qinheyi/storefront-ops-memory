# Storefront Ops Memory — status (2026-12-15, Beijing time)

ContextCon: Remember Everything (HackerEarth). Deadline 2027-01-17 23:59 PT = **2027-01-18 15:59 Beijing**.

## Real Meko Cloud run (first time)

The Meko backend had only been tested against a local fake MCP server before today. On 2026-12-15 it was run
against the real endpoint `https://mcp.mekodata.ai/mcp`.

### Smoke test
* `logs/smoke_meko_20261215-083051.log` — first run, **failed functionally** (exit code 0, but nothing worked):
  `memory_add` was rejected because `metadata` was sent as a dict (real Meko wants a JSON *string*), and
  `context_search` failed with `invalid literal for int() with base 16: 'sfom…'` because `conversation_id`
  was our run label, not a conversation UUID. Tool errors come back as a normal result with `isError: true`,
  which the client did not treat as an error.
* Fixes in `storefront_memory/memory.py`: create a conversation with `conversation_create` and use the returned
  32-hex id as `conversation_id`; send `metadata` as a JSON string (also for decision traces);
  `conversation_add_message` now uses a conversation created with the same `agent_id`; tool results with
  `isError: true` raise `MekoError`. The fake server in `tests/test_core.py` now enforces the real constraints,
  and 3 regression tests were added. `pytest`: 12 passed (`logs/pytest_20261215-083936.log`).
* `logs/smoke_meko_20261215-083226.log` — second run, **success**: `memory_add` returned id `a1a84a05-…`,
  `context_search` returned the stored memory (parsed fields `memory`, `score`, `metadata`, `agent_id` match the
  code), plus `match_quality: "mid"` and `token_savings`.
* Extra checks: a memory written with `agent_id=support` is found by `context_search` with `agent_id=refunds`,
  so Meko memory is shared across our agents (`../work/diag_agent_collection.txt`, outside the repo).

### Benchmark, 76 synthetic tickets, seed 7, offline LLM

| Metric (shared-memory pipeline) | Local memory, thr 0.30 (`results/`) | Meko, thr 0.30 (`results-meko/`) | Meko, thr 0.53 (`results-meko-th053/`) |
|---|---:|---:|---:|
| LLM calls (baseline 76) | 41 | 12 | 35 |
| Prompt tokens est. (baseline 228,892) | 15,814 | 5,709 | 17,208 |
| Prompt-token reduction | 93.1% | 97.5% | 92.5% |
| LLM-call reduction | 46.1% | 84.2% | 53.9% |
| Memory reuses | 35 | 64 | 41 |
| Cross-agent reuses | 11 | 39 | 22 |
| Wrong reuses | 1 | **42** | 1 |
| Accuracy (baseline 0.961) | 0.961 | **0.368** | 0.974 |
| Accuracy on vague tickets | 0.893 | 0.321 | 0.929 |
| UNKNOWN escalations | 0 | 6 | 0 |
| Memories written | – | 6 | 35 |

Logs: `logs/bench_meko_20261215-083256.log`, `logs/bench_meko_th053_20261215-083629.log`. Both Meko runs had
0 failed Meko calls and 0 trace-store errors (decision traces were written with `conversation_add_message`).

**Why threshold 0.30 failed on Meko.** Meko's `score` has a different scale from the local TF-IDF cosine.
In the 0.30 run the top hit was the right root cause for only 22 of 75 tickets that had retrievals
(`results-meko/trace_score_analysis.txt`). Wrong top hits scored up to 0.53 (median 0.35), so at 0.30 most of
them were reused. Because a reused ticket writes nothing, only 6 of the 15 root causes were ever stored, and the
errors cascaded. An approximate offline replay of the recorded hits suggested 0.53 would remove the wrong reuses
(`results-meko/threshold_replay_estimate.txt`); the real rerun at 0.53 confirmed it (1 wrong reuse, accuracy 0.974).
The threshold 0.53 was picked from that run's data, so it may be tuned to this synthetic dataset.

Before each benchmark the memories this project had written earlier that day were deleted from the datapack
(3 smoke-test memories, then the 6 from the 0.30 run), so every run started from an empty memory.
The datapack now holds the 35 memories of the 0.53 run.

Rough Meko usage today: about 160 `context_search` calls (2 smokes, 5 diagnostic searches, 2 × 76 benchmark),
of the 1,000 lifetime free context searches.

## Still to do before submitting
1. **Demo video < 5 minutes** (the user uploads it to YouTube). Suggested content: the problem, the four agents
   sharing Meko memory, `bench --memory meko --threshold 0.53`, `explain T020` showing a cross-agent reuse,
   and Meko's trace view.
2. **Make the GitHub repo public** (`qinheyi/storefront-ops-memory`, currently private). Before that, check that no
   key is in the history and update the README status (done locally). Needs the user's go-ahead.
3. **Submit on HackerEarth**: video link + public repo (+ optional docs). Needs a logged-in HackerEarth session;
   check whether LinkedIn is required.
4. Optional: run a small MiniMax sample on the Meko backend to show a real LLM (`--llm minimax --limit N`).
   Decide whether the default `--threshold` should depend on the backend. Consider uploading runbooks to the
   knowledge base.

## 2026-12-16 morning update (Beijing)
* Demo video made locally: `../demo/storefront-ops-memory-demo.mp4` (3:09, real terminal output from real Meko Cloud runs, English TTS narration + captions). Not uploaded.
* Official page "What to submit": "A link to a video walkthrough of your project, under 5 minutes." + public GitHub repo + optional documentation. It does **not** say the video must be on YouTube, and names no host. Whether the HackerEarth submission form accepts a non-YouTube link (e.g. a GitHub release asset) can only be checked on the logged-in submission form.
* Git history secret check (both commits 1e90386, 0247a48): no `.env`, the real Meko key and the MiniMax/OpenRouter/StepFun keys are not in any commit; only the fake `mko_tkn_test` appears in tests. Repo still private (anonymous GitHub API 404); local main is ahead of origin/main by 1 commit (0247a48 not pushed).
* README still has a stale line under Status ("it has not yet been run against Meko Cloud"); fix before making the repo public.
* Still not submitted to HackerEarth.
