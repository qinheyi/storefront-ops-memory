"""Benchmark: full-history (no shared memory) vs shared memory, on the same synthetic tickets."""
from __future__ import annotations

import json
import os
import platform
import time
from datetime import datetime, timezone

from .agents import FullHistoryPipeline, SharedMemoryPipeline
from .dataset import Ticket, generate, save
from .llm import make_llm
from .memory import LocalMemory, Memory, make_memory


def run_pipeline(pipeline, tickets: list[Ticket]) -> list[dict]:
    traces = []
    for t in tickets:
        tr = pipeline.handle(t)
        tr["expected"] = t.root_cause
        tr["correct"] = tr["decision"]["root_cause"] == t.root_cause
        tr["style"] = t.style
        traces.append(tr)
    return traces


def metrics(traces: list[dict]) -> dict:
    solved_before: set[str] = set()
    repeats = resolved_again = 0
    for tr in traces:
        rc = tr["expected"]
        if rc in solved_before:
            repeats += 1
            if tr["path"] == "llm":
                resolved_again += 1
        if tr["correct"]:
            solved_before.add(rc)
    n = len(traces)
    pt = sum(tr["prompt_tokens"] for tr in traces)
    ct = sum(tr["completion_tokens"] for tr in traces)
    reuse = [tr for tr in traces if tr["path"] == "memory_reuse"]
    vague = [tr for tr in traces if tr["style"] == "vague"]
    return {
        "tickets": n,
        "llm_calls": sum(tr["llm_calls"] for tr in traces),
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "total_tokens": pt + ct,
        "avg_prompt_tokens_per_ticket": round(pt / n, 1) if n else 0,
        "max_prompt_tokens_single_call": max((tr["prompt_tokens"] for tr in traces), default=0),
        "usage_source": sorted({tr["usage_source"] for tr in traces}),
        "repeat_tickets": repeats,
        "repeat_tickets_resolved_again_by_llm": resolved_again,
        "repeat_resolution_rate": round(resolved_again / repeats, 3) if repeats else 0.0,
        "memory_reuses": len(reuse),
        "cross_agent_reuses": sum(1 for tr in reuse if tr["reused_from"]["cross_agent"]),
        "wrong_reuses": sum(1 for tr in reuse if not tr["correct"]),
        "accuracy": round(sum(tr["correct"] for tr in traces) / n, 3) if n else 0.0,
        "accuracy_vague_tickets": round(sum(tr["correct"] for tr in vague) / len(vague), 3) if vague else None,
        "unknown_escalations": sum(1 for tr in traces if tr["decision"]["root_cause"] == "UNKNOWN"),
        "memory_searches": sum(tr["memory_ops"]["search"] for tr in traces),
        "memory_adds": sum(tr["memory_ops"]["add"] for tr in traces),
    }


def threshold_sweep(tickets: list[Ticket], thresholds=(0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 1.01)) -> list[dict]:
    out = []
    for th in thresholds:
        m = metrics(run_pipeline(SharedMemoryPipeline(make_llm("offline"), LocalMemory(), reuse_threshold=th), tickets))
        out.append({"reuse_threshold": th, **{k: m[k] for k in ("llm_calls", "prompt_tokens", "memory_reuses",
                                                                   "wrong_reuses", "accuracy", "repeat_resolution_rate")}})
    return out


def write_jsonl(path: str, rows: list[dict]) -> None:
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def run(out: str = "results", memory: str = "local", llm: str = "offline", seed: int = 7, limit: int | None = None,
        reuse_threshold: float = 0.30, sweep: bool = True, data_dir: str = "data") -> dict:
    os.makedirs(out, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)
    tickets = generate(seed)
    save(tickets, os.path.join(data_dir, "synthetic_tickets.jsonl"))
    if limit:
        tickets = tickets[:limit]
    started = time.time()
    base_tr = run_pipeline(FullHistoryPipeline(make_llm(llm)), tickets)
    mem: Memory = make_memory(memory, os.path.join(out, "local_memory.sqlite") if memory == "local-file" else ":memory:") \
        if memory != "local" else LocalMemory()
    shared_tr = run_pipeline(SharedMemoryPipeline(make_llm(llm), mem, reuse_threshold=reuse_threshold), tickets)
    b, s = metrics(base_tr), metrics(shared_tr)

    def pct(a, c):
        return round(100 * (a - c) / a, 1) if a else None
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "Real run of this code on SYNTHETIC tickets. Token counts are estimates (chars/4) unless usage_source says provider.",
        "config": {"seed": seed, "tickets": len(tickets), "llm": llm, "memory_backend": mem.name,
                   "reuse_threshold": reuse_threshold, "python": platform.python_version()},
        "full_history": b,
        "shared_memory": s,
        "deltas": {"prompt_tokens_reduction_pct": pct(b["prompt_tokens"], s["prompt_tokens"]),
                   "llm_calls_reduction_pct": pct(b["llm_calls"], s["llm_calls"]),
                   "repeat_resolution_rate": {"full_history": b["repeat_resolution_rate"], "shared_memory": s["repeat_resolution_rate"]},
                   "accuracy": {"full_history": b["accuracy"], "shared_memory": s["accuracy"]}},
        "runtime_s": round(time.time() - started, 2),
    }
    if getattr(mem, "calls", None) is not None:
        result["meko_calls"] = {"count": len(mem.calls), "failed": sum(1 for c in mem.calls if not c["ok"])}
    if sweep and llm == "offline":
        result["threshold_sweep_local"] = threshold_sweep(tickets)
    write_jsonl(os.path.join(out, "traces_full_history.jsonl"), base_tr)
    write_jsonl(os.path.join(out, "traces_shared_memory.jsonl"), shared_tr)
    with open(os.path.join(out, "benchmark.json"), "w") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out, "summary.md"), "w") as f:
        f.write(summary_md(result))
    return result


def summary_md(r: dict) -> str:
    b, s = r["full_history"], r["shared_memory"]
    rows = [("LLM calls", "llm_calls"), ("Prompt tokens (est.)", "prompt_tokens"), ("Total tokens (est.)", "total_tokens"),
            ("Avg prompt tokens / ticket", "avg_prompt_tokens_per_ticket"), ("Largest single prompt", "max_prompt_tokens_single_call"),
            ("Repeat tickets (root cause already solved)", "repeat_tickets"),
            ("...of which solved again from scratch by LLM", "repeat_tickets_resolved_again_by_llm"),
            ("Repeat-resolution rate", "repeat_resolution_rate"), ("Memory reuses (no LLM call)", "memory_reuses"),
            ("Cross-agent reuses", "cross_agent_reuses"), ("Wrong reuses", "wrong_reuses"),
            ("Accuracy vs hidden ground truth", "accuracy"), ("Accuracy on vague tickets", "accuracy_vague_tickets"),
            ("Escalated as UNKNOWN", "unknown_escalations")]
    c = r["config"]
    out = [f"# Benchmark summary\n\nGenerated {r['generated_at']} by `python -m storefront_memory bench`. "
           f"{c['tickets']} SYNTHETIC tickets (seed {c['seed']}), LLM `{c['llm']}`, memory backend `{c['memory_backend']}`, "
           f"reuse threshold {c['reuse_threshold']}.\n\n{r['note']}\n",
           "| Metric | No shared memory (full history) | Shared memory |", "|---|---:|---:|"]
    out += [f"| {label} | {b[k]} | {s[k]} |" for label, k in rows]
    d = r["deltas"]
    out.append(f"\nPrompt tokens reduced by **{d['prompt_tokens_reduction_pct']}%**, LLM calls reduced by "
               f"**{d['llm_calls_reduction_pct']}%**.\n")
    if r.get("threshold_sweep_local"):
        out += ["## Reuse-threshold sweep (local memory, offline LLM)\n", "| threshold | LLM calls | prompt tokens | reuses | wrong reuses | accuracy |",
                "|---:|---:|---:|---:|---:|---:|"]
        out += [f"| {x['reuse_threshold']} | {x['llm_calls']} | {x['prompt_tokens']} | {x['memory_reuses']} | {x['wrong_reuses']} | {x['accuracy']} |"
                for x in r["threshold_sweep_local"]]
        out.append("\nThreshold 1.01 = never reuse (memory only used as retrieved context).\n")
    return "\n".join(out) + "\n"
