import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from storefront_memory import bench
from storefront_memory.agents import FullHistoryPipeline, SharedMemoryPipeline, explain
from storefront_memory.dataset import ROOT_CAUSES, Ticket, generate
from storefront_memory.llm import OfflineLLM, parse_answer
from storefront_memory.memory import LocalMemory, MekoError, MekoMemory


def test_dataset_is_synthetic_and_deterministic():
    a, b = generate(7), generate(7)
    assert [t.text for t in a] == [t.text for t in b]
    assert all(t.synthetic for t in a)
    first = {}
    for t in a:
        first.setdefault(t.root_cause, t)
    assert all(t.style == "detailed" for t in first.values())
    assert {"id", "day", "agent", "text"} == set(a[0].public())  # ground truth hidden from agents


def test_local_memory_ranks_relevant_first():
    m = LocalMemory()
    assert m.search("anything", "support") == []
    m.add("ROOT_CAUSE=A | MUG-CER-01 arrived broken", "support", {"root_cause": "A"})
    m.add("ROOT_CAUSE=B | BF30 stacked with WELCOME10", "promo", {"root_cause": "B"})
    hits = m.search("mug MUG-CER-01 broken again", "refunds", 2)
    assert hits[0].metadata["root_cause"] == "A" and hits[0].agent_id == "support"


def test_offline_llm_needs_context_for_vague_tickets():
    llm = OfflineLLM()
    vague = "CONTEXT (x, 0 entries):\n(none)\n\nTICKET T9 (day 1, support):\nTEE-BLK-M complaint from Mia on #1."
    assert parse_answer(llm.complete("s", vague).text)["root_cause"] == "UNKNOWN"
    ctx = ("CONTEXT (x, 1 entries):\n- ROOT_CAUSE=SKU_SIZE_MISMAP_TEE_BLK | TEE-BLK-M got size L\n\n"
           "TICKET T9 (day 1, support):\nTEE-BLK-M complaint from Mia on #1.")
    assert parse_answer(llm.complete("s", ctx).text)["root_cause"] == "SKU_SIZE_MISMAP_TEE_BLK"
    detailed = "CONTEXT (x, 0 entries):\n(none)\n\nTICKET T1 (day 1, support):\nMy card was charged twice, CAP-DUP"
    assert parse_answer(llm.complete("s", detailed).text)["root_cause"] == "DUPLICATE_CAPTURE_RETRY"


def test_shared_memory_reuses_across_agents_without_llm_call():
    rc = next(r for r in ROOT_CAUSES if r.id == "PACKAGING_BREAKAGE_MUG")
    t1 = Ticket("T1", 1, "support", rc.detailed["support"][0].format(c="A", o="#1"), "detailed", rc.id)
    t2 = Ticket("T2", 1, "refunds", rc.detailed["support"][0].format(c="B", o="#2"), "detailed", rc.id)
    p = SharedMemoryPipeline(OfflineLLM(), LocalMemory(), reuse_threshold=0.3)
    a, b = p.handle(t1), p.handle(t2)
    assert a["path"] == "llm" and a["memory_written"]
    assert b["path"] == "memory_reuse" and b["llm_calls"] == 0 and b["reused_from"]["cross_agent"]
    assert b["decision"]["root_cause"] == rc.id
    assert "cross-agent reuse" in explain(b)


def test_full_history_prompt_grows():
    p = FullHistoryPipeline(OfflineLLM())
    ts = generate(7)[:5]
    sizes = [p.handle(t)["prompt_tokens"] for t in ts]
    assert sizes == sorted(sizes) and sizes[-1] > sizes[0]


def test_benchmark_writes_results(tmp_path):
    r = bench.run(out=str(tmp_path / "res"), data_dir=str(tmp_path / "data"), sweep=False)
    for f in ("benchmark.json", "summary.md", "traces_full_history.jsonl", "traces_shared_memory.jsonl"):
        assert (tmp_path / "res" / f).exists()
    assert r["shared_memory"]["prompt_tokens"] < r["full_history"]["prompt_tokens"]
    assert r["shared_memory"]["llm_calls"] < r["full_history"]["llm_calls"]
    assert r["full_history"]["repeat_resolution_rate"] == 1.0
    assert r["shared_memory"]["repeat_resolution_rate"] < 1.0


# ---- MekoMemory against a fake MCP server that returns the reply shapes documented at
#      https://docs.mekodata.ai/reference/mcp-server/ (no network, no real key)
class FakeMeko(BaseHTTPRequestHandler):
    seen = []
    store = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeMeko.seen.append({"auth": self.headers.get("Authorization"), "ua": self.headers.get("User-Agent"), "body": body})
        if "id" not in body:
            self.send_response(202); self.end_headers(); return
        if body["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
        else:
            name, args = body["params"]["name"], body["params"]["arguments"]
            if name == "memory_add":
                FakeMeko.store.append(args)
                reply = {"id": f"m{len(FakeMeko.store)}", "status": "ok"}
            elif name == "context_search":
                reply = {"results": {"memory": [{"id": f"m{i+1}", "memory": s["text"], "score": 0.9,
                                                 "metadata": s.get("metadata")} for i, s in enumerate(FakeMeko.store)],
                                     "knowledge_base": [], "conversation": {"hits": [], "thread": []}},
                         "token_savings": {"tokens_sent": 200}, "match_quality": "high"}
            else:
                reply = {"conversation_id": "c1"}
            result = {"content": [{"type": "text", "text": json.dumps(reply)}], "structuredContent": {"result": reply}}
        data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "sess-1")
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def fake_meko():
    srv = HTTPServer(("127.0.0.1", 0), FakeMeko)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    FakeMeko.seen.clear(); FakeMeko.store.clear()
    yield f"http://127.0.0.1:{srv.server_port}/mcp"
    srv.shutdown()


def test_meko_requires_key(monkeypatch):
    monkeypatch.delenv("MEKO_API_KEY", raising=False)
    with pytest.raises(MekoError):
        MekoMemory()


def test_meko_memory_protocol(fake_meko):
    m = MekoMemory(api_key="mko_tkn_test", url=fake_meko, datapack_id="dp1")
    mid = m.add("ROOT_CAUSE=X | test", "support", {"root_cause": "X", "agent": "support"})
    hits = m.search("test", "refunds", 3)
    assert mid == "m1" and hits[0].metadata["root_cause"] == "X" and hits[0].score == 0.9
    assert all(s["auth"] == "Bearer mko_tkn_test" and s["ua"] for s in FakeMeko.seen)
    calls = [s["body"] for s in FakeMeko.seen if s["body"].get("method") == "tools/call"]
    cs = next(c for c in calls if c["params"]["name"] == "context_search")["params"]["arguments"]
    assert cs["query"] == "test" and cs["conversation_id"] and cs["datapack_id"] == "dp1"


def test_shared_pipeline_on_meko_backend(fake_meko):
    m = MekoMemory(api_key="mko_tkn_test", url=fake_meko)
    p = SharedMemoryPipeline(OfflineLLM(), m)
    ts = generate(7)[:4]
    traces = [p.handle(t) for t in ts]
    assert traces[0]["path"] == "llm" and traces[0]["memory_backend"] == "meko"
    names = [s["body"]["params"]["name"] for s in FakeMeko.seen if s["body"].get("method") == "tools/call"]
    assert "conversation_add_message" in names  # decision traces stored in Meko
