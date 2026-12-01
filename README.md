# Storefront Ops Memory

**Never solve the same storefront incident twice.** Four e-commerce operations agents — customer
support, refunds & chargebacks, inventory anomalies and promotion review — share one memory layer
built on [Meko](https://docs.mekodata.ai/) (YugabyteDB's context engine). What one agent figures out
on Monday, every other agent can reuse on Tuesday, with fewer tokens, fewer LLM calls and a decision
trace you can ask to *explain*.

Built for **ContextCon: Remember Everything** (themes "Never Solve It Twice" + "Do More With Fewer Tokens").

> Status: first MVP. The offline benchmark below is a real run of this code. The Meko backend is
> implemented against the official MCP docs and tested against a local fake server that returns the
> documented reply shapes; it has **not yet been run against Meko Cloud** (needs an API key).

## Architecture

```
            synthetic tickets (support / refunds / inventory / promo)
                                   │
          ┌────────────────────────┴─────────────────────────┐
          │ FullHistoryPipeline         SharedMemoryPipeline │
          │ (baseline: prompt =         1. memory.search(ticket)        ── Meko context_search
          │  full shared history)       2. strong hit? reuse, 0 LLM calls
          │                             3. else LLM(ticket + top-k memories)
          │                             4. memory.add(learning)         ── Meko memory_add
          │                             5. record trace                 ── Meko conversation_add_message
          └────────────────────────┬─────────────────────────┘
                                   │ trace per decision (retrieved memories, scores, who learned it,
                                   ▼ tokens, path) → results/traces_*.jsonl → `explain T069`
                  evaluator (hidden ground truth) → results/benchmark.json, summary.md
```

| Module | What it does |
|---|---|
| `storefront_memory/memory.py` | `Memory` interface. `MekoMemory`: Meko remote MCP endpoint `https://mcp.mekodata.ai/mcp`, JSON-RPC over Streamable HTTP (`initialize` → `tools/call`), tools `context_search`, `memory_add`, `conversation_create`, `conversation_add_message`. `LocalMemory`: SQLite + TF-IDF cosine, offline and deterministic. |
| `storefront_memory/agents.py` | The four agent roles, both pipelines, and `explain()` |
| `storefront_memory/llm.py` | `MiniMaxLLM` (OpenAI-compatible `/chat/completions` on `api.minimaxi.com`) and `OfflineLLM`, a deterministic stand-in that reads the same prompts |
| `storefront_memory/dataset.py` | **Synthetic** ticket generator with hidden ground truth |
| `storefront_memory/bench.py` | Runs both pipelines on the same tickets, computes metrics, sweeps the reuse threshold |

### How Meko is used
* **Shared memory across agents**: every agent writes learnings with `memory_add` (tagged with
  `agent_id`, `run_id` and metadata: root cause, ticket, resolution). Meko memories are shared across
  the user's agent namespaces (`agent_id` is for attribution, not filtering), so the refunds agent
  finds what the support agent learned.
* **Retrieval before reasoning**: `context_search` (memory + knowledge base + past conversations in
  one call) runs before any LLM call. The app reuses a hit only above a score threshold; weaker hits
  are passed as compact context instead of the full history.
* **Decision traces**: each decision (path, reasoning, retrieved memory ids) is saved with
  `conversation_add_message` (`reasoning` field) so it is visible in Meko's trace view, and also
  locally in `results/traces_*.jsonl`.
* Auth follows the docs: `Authorization: Bearer mko_tkn_...` plus a `User-Agent` header. The key is
  read from the `MEKO_API_KEY` environment variable; `MEKO_DATAPACK` picks a datapack (default: the
  account's default datapack); `MEKO_MCP_URL` can point to a local open-source Meko server.

## Run it

Python 3.10+, standard library only (pytest for tests).

```bash
# offline, deterministic, no keys needed: full benchmark + results/
python -m storefront_memory bench

# explain one decision
python -m storefront_memory explain T020
python -m storefront_memory explain T069 --mode shared_memory

# tests
pip install -r requirements-dev.txt && python -m pytest -v tests

# with Meko (uses free-tier quota: ~1 context_search + ≤1 memory_add + 1 trace turn per ticket)
export MEKO_API_KEY=mko_tkn_...
python -m storefront_memory smoke-meko
python -m storefront_memory bench --memory meko --out results-meko

# with MiniMax (real LLM; --limit is required to protect quota)
export MINIMAX_API_KEY=...
python -m storefront_memory smoke-llm --ticket T008
python -m storefront_memory bench --llm minimax --limit 10 --out results-minimax
```

## Benchmark (real run, offline mode)

`python -m storefront_memory bench` on 76 synthetic tickets (seed 7, 15 distinct root causes, 28 of
the tickets "vague"), local memory backend, offline LLM, reuse threshold 0.30. Full output:
[`results/summary.md`](results/summary.md), [`results/benchmark.json`](results/benchmark.json).

| Metric | No shared memory (full history in prompt) | Shared memory |
|---|---:|---:|
| LLM calls | 76 | 41 |
| Prompt tokens (estimated) | 228,892 | 15,814 |
| Avg prompt tokens / ticket | 3,011.7 | 208.1 |
| Repeat tickets solved again from scratch | 61 / 61 (rate 1.0) | 26 / 61 (rate 0.426) |
| Memory reuses without an LLM call | 0 | 35 (11 cross-agent) |
| Wrong reuses | 0 | 1 |
| Accuracy vs hidden ground truth | 0.961 | 0.961 |

Prompt tokens −93.1%, LLM calls −46.1%, same accuracy on this dataset.

How to read these numbers honestly:
* The tickets are **synthetic** and the default LLM is a **deterministic stand-in**, so these numbers
  measure the pipeline (prompt sizes, call counts, reuse), not a model's reasoning quality.
* Tokens are estimated as characters/4 in both modes. A single real MiniMax-M2.7 call on ticket T008
  reported 471 prompt tokens where the estimate says 236, so absolute numbers are under-estimated
  roughly 2×; the comparison between modes uses the same estimator on both sides.
* The baseline is deliberately simple ("stuff the whole shared history into every prompt"). Its
  prompt grows with every ticket.
* The one wrong reuse (T069, see `results/explain_T069.txt`) shows the failure mode: an earlier wrong
  decision about the same carrier was stored and then reused. The threshold sweep in
  `results/summary.md` shows the trade-off (at 0.5 and above, no wrong reuses but more LLM calls).

## Synthetic data statement

All tickets, customers, order numbers, SKUs, carriers, promo codes and error codes in this repository
are **synthetic**, produced by `storefront_memory/dataset.py` with a fixed seed. Any resemblance to
real companies or people is coincidental. No real customer data is used. The ground-truth
`root_cause` field is hidden from the agents and used only by the evaluator.

## Roadmap
- Run the benchmark on Meko Cloud and report Meko's own `token_savings` and `match_quality`.
- Upload runbooks into the datapack knowledge base so `context_search` returns them next to memories.
- Use Meko self-learning (`selflearning_status`) to surface weak searches as gaps.
- Correct-and-supersede flow (`memory_update`) when a reused decision is found to be wrong.

## License
MIT, see [LICENSE](LICENSE).
