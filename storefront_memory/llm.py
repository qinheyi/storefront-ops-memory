"""LLM backends.

* OfflineLLM  - deterministic stand-in used for development and the default benchmark. It reads the
                prompt exactly as a model would (ticket + whatever context the caller put in it), so
                prompt size and call counts are real measurements of the pipeline. It "knows" generic
                symptom->incident patterns, and links vague tickets to incidents only if the prompt
                context contains an earlier decision mentioning the same entity.
* MiniMaxLLM  - MiniMax chat completions (China site, https://api.minimaxi.com/v1, OpenAI-compatible
                /chat/completions). Needs MINIMAX_API_KEY.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.request
from collections import Counter
from dataclasses import dataclass

from .dataset import ROOT_CAUSES, SINGLETONS


def estimate_tokens(text: str) -> int:
    """~4 characters per token (rough, model-agnostic estimate used for every mode alike)."""
    return math.ceil(len(text) / 4)


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str
    usage_source: str  # "estimate" or "provider"
    latency_ms: int = 0


TAXONOMY = [rc.id for rc in ROOT_CAUSES] + [s[1] for s in SINGLETONS]
ENTITY_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+)+|[A-Z]+\d+[A-Z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z]+)\b")


def parse_answer(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    out = {"root_cause": "UNKNOWN", "resolution": "", "why": ""}
    for key, field in (("ROOT_CAUSE", "root_cause"), ("RESOLUTION", "resolution"), ("WHY", "why")):
        m = re.search(rf"{key}\s*[:=]\s*(.+)", text)
        if m:
            out[field] = m.group(1).strip().strip("*` ")
    out["root_cause"] = re.sub(r"[^A-Z0-9_]", "", out["root_cause"].upper()) or "UNKNOWN"
    return out


class OfflineLLM:
    name = "offline-deterministic"

    def __init__(self):
        self.playbook = [(rc.id, re.compile(rc.symptoms, re.I), rc.resolution, rc.entity) for rc in ROOT_CAUSES]
        self.playbook += [(rid, re.compile(sym, re.I), res, "") for _a, rid, _t, sym, res in SINGLETONS]
        self.resolutions = {p[0]: p[2] for p in self.playbook}

    def complete(self, system: str, user: str) -> LLMResult:
        t0 = time.time()
        head, _, ticket = user.rpartition("\nTICKET ")
        ticket = ticket.split("\n", 1)[-1] if head else user  # drop the "T012 (day 3, support):" header
        context = head
        rc, why = self._diagnose(ticket, context)
        res = self.resolutions.get(rc, "Escalate to a human operator with the full ticket.")
        text = f"ROOT_CAUSE: {rc}\nRESOLUTION: {res}\nWHY: {why}"
        return LLMResult(text, estimate_tokens(system + user), estimate_tokens(text), self.name, "estimate",
                         int((time.time() - t0) * 1000))

    def _diagnose(self, ticket: str, context: str) -> tuple[str, str]:
        matches = [(rid, ent) for rid, rx, _res, ent in self.playbook if rx.search(ticket)]
        if matches:
            with_entity = [m for m in matches if m[1] and m[1].lower() in ticket.lower()]
            rid = (with_entity or matches)[0][0]
            return rid, "symptoms in the ticket match a known incident pattern"
        entities = set(ENTITY_RE.findall(ticket))
        votes: Counter = Counter()
        for line in context.splitlines():
            m = re.search(r"ROOT_CAUSE[=:]\s*([A-Z0-9_]+)", line)
            if m and m.group(1) != "UNKNOWN" and any(e in line for e in entities):
                votes[m.group(1)] += 1
        if votes:
            rid, n = votes.most_common(1)[0]
            return rid, f"no symptoms in ticket; {n} earlier decision(s) in context mention {sorted(entities)}"
        return "UNKNOWN", "ticket has no recognisable symptoms and no prior decision about its entities"


class MiniMaxLLM:
    name = "minimax"

    def __init__(self, model: str | None = None, api_key: str | None = None, base: str | None = None):
        self.key = api_key or os.environ.get("MINIMAX_API_KEY")
        if not self.key:
            raise RuntimeError("MINIMAX_API_KEY not set")
        self.base = base or os.environ.get("MINIMAX_BASE_URL", "https://api.minimaxi.com/v1")
        self.model = model or os.environ.get("MINIMAX_MODEL", "MiniMax-M2.7")

    def complete(self, system: str, user: str) -> LLMResult:
        body = {"model": self.model, "max_tokens": 600, "temperature": 0.1,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=120) as r:
            resp = json.loads(r.read())
        text = resp["choices"][0]["message"]["content"]
        usage = resp.get("usage") or {}
        pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
        src = "provider" if pt is not None else "estimate"
        return LLMResult(text, pt if pt is not None else estimate_tokens(system + user),
                         ct if ct is not None else estimate_tokens(text), f"minimax:{self.model}", src,
                         int((time.time() - t0) * 1000))


def make_llm(kind: str = "offline"):
    if kind == "minimax":
        return MiniMaxLLM()
    return OfflineLLM()
