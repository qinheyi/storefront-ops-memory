"""Memory layer.

`Memory` is the interface every agent uses. Two implementations:

* `MekoMemory`  - talks to Meko's remote MCP endpoint (https://mcp.mekodata.ai/mcp) with JSON-RPC
                  over Streamable HTTP. Uses the official tools `memory_add` and `context_search`
                  (plus `conversation_create` / `conversation_add_message` for decision traces).
                  Enabled when MEKO_API_KEY is set.
* `LocalMemory` - offline fallback: SQLite file + TF-IDF cosine search. Deterministic, no network.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-_]*")
STOPWORDS = set("""a an the and or but of to in on for with at by from is are was were be been it its this that
these those i we you he she they my our your their me us them hi hello please thanks thank can could would
should will just not no yes do does did have has had am as so if then than there here what when why how
order customer agent ticket""".split())


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]


@dataclass
class MemoryHit:
    id: str
    text: str
    score: float
    agent_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    source: str = "memory"

    def to_dict(self) -> dict:
        return {"id": self.id, "text": self.text, "score": round(self.score, 4), "agent_id": self.agent_id,
                "metadata": self.metadata, "source": self.source}


class Memory:
    """Interface."""
    name = "abstract"

    def add(self, text: str, agent_id: str, metadata: dict | None = None) -> str:
        raise NotImplementedError

    def search(self, query: str, agent_id: str, limit: int = 3) -> list[MemoryHit]:
        raise NotImplementedError

    def record_trace(self, agent_id: str, ticket_text: str, decision: str, reasoning: str, metadata: dict) -> None:
        """Optional: persist the decision trace in the memory backend."""
        return None

    def reset(self) -> None:
        return None


# --------------------------------------------------------------------------------------------- local
class LocalMemory(Memory):
    """SQLite-backed shared memory with TF-IDF cosine retrieval (offline, deterministic)."""
    name = "local"

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS memories (id TEXT PRIMARY KEY, seq INTEGER, agent_id TEXT,"
                        " text TEXT, metadata TEXT)")
        self.db.commit()

    def reset(self) -> None:
        self.db.execute("DELETE FROM memories")
        self.db.commit()

    def add(self, text: str, agent_id: str, metadata: dict | None = None) -> str:
        mid = str(uuid.UUID(int=self._count() + 1))  # deterministic ids
        self.db.execute("INSERT INTO memories VALUES (?,?,?,?,?)",
                        (mid, self._count(), agent_id, text, json.dumps(metadata or {})))
        self.db.commit()
        return mid

    def _count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]

    def all(self) -> list[tuple]:
        return self.db.execute("SELECT id, agent_id, text, metadata FROM memories ORDER BY seq").fetchall()

    def search(self, query: str, agent_id: str, limit: int = 3) -> list[MemoryHit]:
        rows = self.all()
        if not rows:
            return []
        docs = [tokenize(r[2]) for r in rows]
        n = len(docs)
        df: dict[str, int] = {}
        for d in docs:
            for t in set(d):
                df[t] = df.get(t, 0) + 1
        idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in df.items()}

        def vec(tokens: list[str]) -> dict[str, float]:
            v: dict[str, float] = {}
            for t in tokens:
                v[t] = v.get(t, 0.0) + idf.get(t, math.log(n + 1) + 1.0)
            norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
            return {k: x / norm for k, x in v.items()}

        q = vec(tokenize(query))
        hits = []
        for (mid, aid, text, meta), d in zip(rows, docs):
            dv = vec(d)
            s = sum(w * dv.get(t, 0.0) for t, w in q.items())
            if s > 0:
                hits.append(MemoryHit(mid, text, s, aid, json.loads(meta)))
        hits.sort(key=lambda h: (-h.score, h.id))
        return hits[:limit]


# ---------------------------------------------------------------------------------------------- meko
class MekoError(RuntimeError):
    pass


class MekoMemory(Memory):
    """Meko Cloud (or a local Meko server) over MCP JSON-RPC / Streamable HTTP.

    Docs: https://docs.mekodata.ai/reference/mcp-server/  (auth: `Authorization: Bearer mko_tkn_...`
    plus a mandatory `User-Agent` header).
    """
    name = "meko"
    USER_AGENT = "storefront-ops-memory/0.1"

    def __init__(self, api_key: str | None = None, url: str | None = None, datapack_id: str | None = None,
                 run_id: str | None = None, timeout: float = 60.0, store_traces: bool = True):
        self.api_key = api_key or os.environ.get("MEKO_API_KEY")
        if not self.api_key:
            raise MekoError("MEKO_API_KEY is not set")
        self.url = url or os.environ.get("MEKO_MCP_URL", "https://mcp.mekodata.ai/mcp")
        self.datapack_id = datapack_id or os.environ.get("MEKO_DATAPACK") or None
        # one run id per benchmark run so we can filter / clean up this run's memories later
        self.run_id = run_id or f"sfom-{time.strftime('%Y%m%d-%H%M%S')}"
        self.conversation_id = self.run_id  # placeholder until conversation_create below
        self.timeout = timeout
        self.store_traces = store_traces
        self.session_id: str | None = None
        self._rpc_id = 0
        self._trace_conversations: dict[str, str] = {}
        self.calls: list[dict] = []  # local log of every MCP call (tool, ms, ok)
        self._initialize()
        # Real Meko requires conversation_id to be a conversation UUID (32 hex) returned by
        # conversation_create; a label like "sfom-20261215-083051" is rejected by context_search.
        self.conversation_id = self._create_conversation("storefront-ops", f"{self.run_id} memories", self.run_id) \
            or self.run_id

    # -- JSON-RPC plumbing
    def _post(self, payload: dict) -> dict | None:
        headers = {"Authorization": f"Bearer {self.api_key}", "User-Agent": self.USER_AGENT,
                   "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                body = r.read().decode("utf-8", "replace")
                ctype = r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raise MekoError(f"HTTP {e.code} from Meko: {e.read()[:300]!r}") from e
        if not body.strip():
            return None
        if "text/event-stream" in ctype or body.lstrip().startswith(("event:", "data:")):
            msgs = [json.loads(line[5:].strip()) for line in body.splitlines() if line.startswith("data:") and line[5:].strip()]
            for m in msgs:
                if m.get("id") == payload.get("id"):
                    return m
            return msgs[-1] if msgs else None
        return json.loads(body)

    def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> Any:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notify:
            self._rpc_id += 1
            payload["id"] = self._rpc_id
        resp = self._post(payload)
        if notify:
            return None
        if resp is None:
            raise MekoError(f"empty reply to {method}")
        if "error" in resp:
            raise MekoError(f"{method}: {resp['error']}")
        return resp.get("result")

    def _initialize(self) -> None:
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "storefront-ops-memory", "version": "0.1.0"}})
        try:
            self._rpc("notifications/initialized", notify=True)
        except MekoError:
            pass  # stateless servers may not care

    def call_tool(self, name: str, arguments: dict) -> Any:
        args = {k: v for k, v in arguments.items() if v is not None}
        if self.datapack_id and "datapack_id" not in args:
            args["datapack_id"] = self.datapack_id
        t0 = time.time()
        ok = False
        try:
            result = self._rpc("tools/call", {"name": name, "arguments": args})
            parsed = self._parse_tool_result(result)
            if isinstance(parsed, dict) and parsed.get("error") and not parsed.get("results"):
                raise MekoError(f"{name}: {parsed.get('error')} {parsed.get('detail', '')}")
            ok = True
            return parsed
        finally:
            self.calls.append({"tool": name, "ms": int((time.time() - t0) * 1000), "ok": ok})

    @staticmethod
    def _parse_tool_result(result: Any) -> Any:
        if not isinstance(result, dict):
            return result
        if result.get("isError"):
            # tool-level errors (validation, quota, ...) come back as a normal result with isError=true
            texts = " ".join(str(c.get("text", "")) for c in result.get("content") or [] if isinstance(c, dict))
            raise MekoError(f"tool error: {texts[:500]}")
        sc = result.get("structuredContent")
        if isinstance(sc, dict):
            return sc.get("result", sc)
        for c in result.get("content") or []:
            if c.get("type") == "text":
                try:
                    return json.loads(c["text"])
                except (json.JSONDecodeError, KeyError):
                    return {"text": c.get("text")}
        return result

    # -- Memory interface
    def add(self, text: str, agent_id: str, metadata: dict | None = None) -> str:
        res = self.call_tool("memory_add", {"text": text, "agent_id": agent_id, "conversation_id": self.conversation_id,
                                            "run_id": self.run_id,
                                            "metadata": json.dumps(metadata or {}, ensure_ascii=False)})
        if not isinstance(res, dict):
            return ""
        mid = _first(res, "id", "memory_id")
        if mid is None and isinstance(res.get("results"), list) and res["results"]:
            mid = _first(res["results"][0], "id", "memory_id")
        return str(mid or "")

    def search(self, query: str, agent_id: str, limit: int = 3) -> list[MemoryHit]:
        res = self.call_tool("context_search", {"query": query, "conversation_id": self.conversation_id,
                                                "agent_id": agent_id, "limit": limit, "force_source": "auto"})
        self.last_search_raw = res
        results = (res or {}).get("results", {}) if isinstance(res, dict) else {}
        hits: list[MemoryHit] = []
        for src in ("memory", "knowledge_base"):
            for item in results.get(src) or []:
                if not isinstance(item, dict):
                    continue
                text = _first(item, "memory", "text", "content", "chunk", "data") or ""
                meta = item.get("metadata") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except json.JSONDecodeError:
                        meta = {"raw": meta}
                hits.append(MemoryHit(str(_first(item, "id", "memory_id", "document_id") or ""), str(text),
                                      float(_first(item, "score", "relevance", "similarity") or 0.0),
                                      str(_first(item, "agent_id") or meta.get("agent_id", "")), meta, src))
        hits.sort(key=lambda h: -h.score)
        return hits[:limit]

    def _create_conversation(self, agent_id: str, title: str, session_id: str) -> str:
        res = self.call_tool("conversation_create", {"agent_id": agent_id, "session_id": session_id,
                                                     "title": title, "run_id": self.run_id})
        return str(_first(res, "conversation_id", "id") or "") if isinstance(res, dict) else ""

    def record_trace(self, agent_id: str, ticket_text: str, decision: str, reasoning: str, metadata: dict) -> None:
        if not self.store_traces:
            return
        conv = self._trace_conversations.get(agent_id)
        if conv is None:
            # conversation_add_message requires agent_id to match the one used in conversation_create
            conv = self._create_conversation(agent_id, f"{agent_id} decisions {self.run_id}",
                                             f"{self.run_id}-{agent_id}")
            if not conv:
                return
            self._trace_conversations[agent_id] = conv
        self.call_tool("conversation_add_message", {"conversation_id": conv, "agent_id": agent_id,
                                                    "input": ticket_text, "output": decision,
                                                    "reasoning": reasoning,
                                                    "metadata": json.dumps(metadata or {}, ensure_ascii=False)})


def _first(d: Any, *keys: str) -> Any:
    if not isinstance(d, dict):
        return None
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def make_memory(kind: str = "auto", path: str = ":memory:") -> Memory:
    if kind == "meko" or (kind == "auto" and os.environ.get("MEKO_API_KEY")):
        return MekoMemory()
    return LocalMemory(path)
