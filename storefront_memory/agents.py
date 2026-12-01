"""Four storefront ops agents and the two pipelines that run them.

* FullHistoryPipeline   - "no shared memory": every LLM call gets the full shared ticket history.
* SharedMemoryPipeline  - every agent first searches the shared memory (Meko context_search or the
                          local fallback). A strong hit is reused without an LLM call; otherwise the
                          LLM gets only the top-k relevant memories, and the new learning is written
                          back so every other agent can use it.
Every decision returns a trace dict that `explain()` can turn into a human-readable story.
"""
from __future__ import annotations

import re
import time

from .dataset import Ticket
from .llm import TAXONOMY, LLMResult, estimate_tokens, parse_answer
from .memory import Memory, MemoryHit

ROLES = {
    "support": "customer support agent: answers buyers about orders, delivery, payment and product issues",
    "refunds": "refunds & chargebacks agent: decides refunds, returns and chargeback disputes",
    "inventory": "inventory anomaly agent: investigates stock mismatches, oversells and sync problems",
    "promo": "promotion review agent: reviews campaign performance, pricing and discount rules",
}


def system_prompt(agent: str) -> str:
    return (f"You are the {ROLES[agent]} of an online store. Diagnose the ticket's root cause and give the fix.\n"
            f"Known incident ids: {', '.join(TAXONOMY)}. Use one of them, or UNKNOWN if you cannot tell.\n"
            "Use the provided context (earlier decisions by other agents) when relevant.\n"
            "Answer exactly in three lines:\nROOT_CAUSE: <id>\nRESOLUTION: <one or two sentences>\nWHY: <one sentence>")


def user_prompt(ticket: Ticket, context_lines: list[str], context_label: str) -> str:
    ctx = "\n".join(context_lines) if context_lines else "(none)"
    return f"CONTEXT ({context_label}, {len(context_lines)} entries):\n{ctx}\n\nTICKET {ticket.id} (day {ticket.day}, {ticket.agent}):\n{ticket.text}"


def memory_root_cause(hit: MemoryHit) -> str:
    rc = hit.metadata.get("root_cause") if isinstance(hit.metadata, dict) else None
    if not rc:
        m = re.search(r"ROOT_CAUSE[=:]\s*([A-Z0-9_]+)", hit.text)
        rc = m.group(1) if m else None
    return rc or "UNKNOWN"


class FullHistoryPipeline:
    mode = "full_history"

    def __init__(self, llm):
        self.llm = llm
        self.history: list[str] = []

    def handle(self, ticket: Ticket) -> dict:
        sys_p = system_prompt(ticket.agent)
        usr_p = user_prompt(ticket, self.history, "full shared history")
        res: LLMResult = self.llm.complete(sys_p, usr_p)
        ans = parse_answer(res.text)
        self.history.append(f"[day {ticket.day}][{ticket.agent}] {ticket.id}: {ticket.text} -> ROOT_CAUSE={ans['root_cause']}; fix: {ans['resolution']}")
        return {
            "ticket": ticket.public(), "mode": self.mode, "path": "llm",
            "decision": ans, "llm_calls": 1, "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens, "usage_source": res.usage_source, "model": res.model,
            "context": {"history_entries": len(self.history) - 1}, "memory_ops": {"search": 0, "add": 0},
            "reasoning": f"LLM call with the full shared history ({len(self.history) - 1} earlier tickets) in the prompt. Model said: {ans['why']}",
        }


class SharedMemoryPipeline:
    mode = "shared_memory"

    def __init__(self, llm, memory: Memory, reuse_threshold: float = 0.30, top_k: int = 3, context_min: float = 0.05):
        self.llm = llm
        self.memory = memory
        self.reuse_threshold = reuse_threshold
        self.top_k = top_k
        self.context_min = context_min

    def handle(self, ticket: Ticket) -> dict:
        t0 = time.time()
        hits = self.memory.search(ticket.text, ticket.agent, self.top_k)
        search_ms = int((time.time() - t0) * 1000)
        top = hits[0] if hits else None
        retrieved = [h.to_dict() | {"root_cause": memory_root_cause(h)} for h in hits]
        trace = {"ticket": ticket.public(), "mode": self.mode, "retrieved": retrieved,
                 "reuse_threshold": self.reuse_threshold, "search_ms": search_ms,
                 "memory_backend": self.memory.name}
        if top and top.score >= self.reuse_threshold and memory_root_cause(top) != "UNKNOWN":
            rc = memory_root_cause(top)
            fix = top.metadata.get("resolution") if isinstance(top.metadata, dict) else None
            if not fix:
                m = re.search(r"fix:\s*(.+)$", top.text)
                fix = m.group(1).strip() if m else top.text
            learned_by = top.metadata.get("agent") or top.agent_id or "?"
            trace.update({
                "path": "memory_reuse", "llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                "usage_source": "none", "model": None,
                "decision": {"root_cause": rc, "resolution": fix,
                             "why": f"reused memory {top.id} (score {top.score:.2f} >= {self.reuse_threshold}) learned by {learned_by} on {top.metadata.get('ticket_id', '?')}"},
                "reused_from": {"memory_id": top.id, "learned_by": learned_by, "ticket_id": top.metadata.get("ticket_id"),
                                "cross_agent": learned_by != ticket.agent},
                "memory_ops": {"search": 1, "add": 0},
            })
            trace["reasoning"] = trace["decision"]["why"]
        else:
            ctx = [f"- [memory {h.id} by {h.metadata.get('agent') or h.agent_id}, score {h.score:.2f}] {h.text}"
                   for h in hits if h.score >= self.context_min]
            sys_p = system_prompt(ticket.agent)
            usr_p = user_prompt(ticket, ctx, "relevant shared memories")
            res = self.llm.complete(sys_p, usr_p)
            ans = parse_answer(res.text)
            ops = {"search": 1, "add": 0}
            if ans["root_cause"] != "UNKNOWN":
                text = (f"ROOT_CAUSE={ans['root_cause']} | learned by {ticket.agent} on {ticket.id} (day {ticket.day}) | "
                        f"ticket: {ticket.text} | fix: {ans['resolution']}")
                mid = self.memory.add(text, ticket.agent, {"root_cause": ans["root_cause"], "agent": ticket.agent,
                                                          "ticket_id": ticket.id, "day": ticket.day,
                                                          "resolution": ans["resolution"]})
                ops["add"] = 1
                trace["memory_written"] = {"id": mid, "text": text}
            top_txt = f"top memory score {top.score:.2f} < {self.reuse_threshold}" if top else "memory empty"
            trace.update({
                "path": "llm", "llm_calls": 1, "prompt_tokens": res.prompt_tokens,
                "completion_tokens": res.completion_tokens, "usage_source": res.usage_source, "model": res.model,
                "decision": ans, "context": {"memories_in_prompt": len(ctx)}, "memory_ops": ops,
                "reasoning": f"No reusable memory ({top_txt}); LLM call with {len(ctx)} relevant memories. Model said: {ans['why']}",
            })
        try:
            self.memory.record_trace(ticket.agent, ticket.text, f"ROOT_CAUSE={trace['decision']['root_cause']}",
                                     trace["reasoning"], {"ticket_id": ticket.id, "path": trace["path"]})
        except Exception as e:  # trace persistence must never break a decision
            trace["trace_store_error"] = str(e)[:200]
        return trace


def explain(trace: dict) -> str:
    t = trace["ticket"]
    d = trace["decision"]
    lines = [f"Ticket {t['id']} (day {t['day']}, handled by {t['agent']} agent, mode={trace['mode']})",
             f"  Text: {t['text']}",
             f"  Decision: ROOT_CAUSE={d['root_cause']}",
             f"  Fix: {d['resolution']}",
             f"  Path: {trace['path']}  (LLM calls: {trace['llm_calls']}, prompt tokens: {trace['prompt_tokens']} [{trace['usage_source']}])"]
    if trace.get("retrieved") is not None:
        lines.append(f"  Memory search ({trace.get('memory_backend')}, reuse threshold {trace.get('reuse_threshold')}):")
        if not trace["retrieved"]:
            lines.append("    (no memories yet)")
        for h in trace["retrieved"]:
            lines.append(f"    - {h['id']} score={h['score']} by {h['metadata'].get('agent') or h['agent_id']} "
                         f"on {h['metadata'].get('ticket_id', '?')}: ROOT_CAUSE={h['root_cause']}")
    if trace.get("reused_from"):
        r = trace["reused_from"]
        lines.append(f"  Reused learning from the {r['learned_by']} agent (ticket {r['ticket_id']})"
                     + (" - cross-agent reuse" if r["cross_agent"] else ""))
    if trace.get("memory_written"):
        lines.append(f"  New memory written for all agents: {trace['memory_written']['id']}")
    lines.append(f"  Why: {trace['reasoning']}")
    if "correct" in trace:
        lines.append(f"  Evaluator (ground truth, hidden from agents): {'correct' if trace['correct'] else 'WRONG'}"
                     f" - expected {trace['expected']}")
    return "\n".join(lines)
