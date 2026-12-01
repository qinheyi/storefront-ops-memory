"""CLI: python -m storefront_memory {bench,explain,smoke-llm,smoke-meko}"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import bench
from .agents import explain


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="storefront_memory")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bench", help="run full-history vs shared-memory benchmark")
    b.add_argument("--out", default="results")
    b.add_argument("--memory", default="local", choices=["local", "meko", "auto"])
    b.add_argument("--llm", default="offline", choices=["offline", "minimax"])
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--limit", type=int)
    b.add_argument("--threshold", type=float, default=0.30)
    b.add_argument("--no-sweep", action="store_true")
    e = sub.add_parser("explain", help="explain one decision from a benchmark run")
    e.add_argument("ticket_id")
    e.add_argument("--mode", default="shared_memory", choices=["shared_memory", "full_history"])
    e.add_argument("--out", default="results")
    s = sub.add_parser("smoke-llm", help="ONE real MiniMax call on one synthetic ticket")
    s.add_argument("--ticket", default="T003")
    s.add_argument("--out", default="results")
    sub.add_parser("smoke-meko", help="one memory_add + one context_search against Meko (needs MEKO_API_KEY)")
    a = p.parse_args(argv)

    if a.cmd == "bench":
        if a.llm == "minimax" and not a.limit:
            print("refusing to run the whole benchmark on MiniMax without --limit (saves quota)", file=sys.stderr)
            return 2
        r = bench.run(out=a.out, memory=a.memory, llm=a.llm, seed=a.seed, limit=a.limit,
                      reuse_threshold=a.threshold, sweep=not a.no_sweep)
        print(bench.summary_md(r))
        print(f"wrote {a.out}/benchmark.json, summary.md, traces_*.jsonl")
        return 0
    if a.cmd == "explain":
        path = os.path.join(a.out, f"traces_{a.mode}.jsonl")
        for line in open(path):
            tr = json.loads(line)
            if tr["ticket"]["id"] == a.ticket_id:
                print(explain(tr))
                return 0
        print(f"{a.ticket_id} not found in {path}", file=sys.stderr)
        return 1
    if a.cmd == "smoke-llm":
        from .agents import system_prompt, user_prompt
        from .dataset import generate
        from .llm import MiniMaxLLM, parse_answer
        t = next(x for x in generate() if x.id == a.ticket)
        llm = MiniMaxLLM()
        res = llm.complete(system_prompt(t.agent), user_prompt(t, [], "none"))
        out = {"ticket": t.public(), "expected": t.root_cause, "model": res.model, "raw": res.text,
               "parsed": parse_answer(res.text), "prompt_tokens": res.prompt_tokens,
               "completion_tokens": res.completion_tokens, "usage_source": res.usage_source, "latency_ms": res.latency_ms}
        os.makedirs(a.out, exist_ok=True)
        json.dump(out, open(os.path.join(a.out, "minimax_smoke.json"), "w"), indent=2, ensure_ascii=False)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if a.cmd == "smoke-meko":
        from .memory import MekoMemory
        m = MekoMemory(store_traces=False)
        mid = m.add("ROOT_CAUSE=SMOKE_TEST | storefront-ops-memory connectivity check", "support", {"smoke": True})
        hits = m.search("storefront-ops-memory connectivity check", "support", 3)
        print(json.dumps({"memory_id": mid, "hits": [h.to_dict() for h in hits], "raw": m.last_search_raw,
                          "calls": m.calls}, indent=2, ensure_ascii=False, default=str))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
