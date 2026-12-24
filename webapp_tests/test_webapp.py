"""End-to-end tests of the web application with a mocked LLM (no network needed)."""
import os
import tempfile
import time
from types import SimpleNamespace

os.environ["STABILIZE_DATA"] = tempfile.mkdtemp()
os.environ["LLM_API_KEY"] = "test-key"

import pytest
from fastapi.testclient import TestClient

BAD = "def add(a, b):\n    return a - b\n"
GOOD = "def add(a, b):\n    return a + b\n"
TESTS = "from solution import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"


class FakeLLM:
    """Replies: supervisor (invalid JSON, twice) -> buggy code -> fixed code."""
    def __init__(self, replies):
        self.replies, self.i = replies, 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        text = self.replies[min(self.i, len(self.replies) - 1)]
        self.i += 1
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5)
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))], usage=None)
        yield SimpleNamespace(choices=[], usage=usage)


@pytest.fixture()
def client(monkeypatch):
    from webapp import server
    return TestClient(server.app), monkeypatch


def wait_done(c, rid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        run = c.get(f"/api/runs/{rid}").json()
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.2)
    raise AssertionError("run did not finish")


def start(c, mp, replies, **extra):
    fake = FakeLLM(replies)
    mp.setattr("stabilization_loop.llm.get_client", lambda: fake)
    body = {"task": "Implement add(a, b).", "symbol": "add", "tests": TESTS, **extra}
    return c.post("/api/runs", json=body).json()["id"]


def test_escalation_autocrit_repairs_code(client):
    c, mp = client
    rid = start(c, mp, ["nope", "nope", BAD, GOOD])
    run = wait_done(c, rid)
    assert run["status"] == "done" and run["success"] == 1
    agents = [e["agent"] for e in run["events"] if e["type"] == "attempt"]
    assert len(agents) == 2 and "AutoCrit" in agents[1]
    assert run["events"][0]["type"] == "profile"
    assert "a + b" in run["final_code"]


def test_failed_run_then_hint_creates_linked_run(client):
    c, mp = client
    rid = start(c, mp, ["nope", "nope", BAD])
    run = wait_done(c, rid)
    assert run["status"] == "failed"
    new = c.post(f"/api/runs/{rid}/hint", json={"hint": "use addition"}).json()["id"]
    assert c.get(f"/api/runs/{new}").json()["parent_id"] == rid


def test_history_search_export_compare_delete(client):
    c, mp = client
    a = wait_done(c, start(c, mp, ["x", "x", GOOD]))["id"]
    b = wait_done(c, start(c, mp, ["x", "x", BAD, GOOD]))["id"]
    assert any(r["id"] == a for r in c.get("/api/runs?q=add&status=done").json())
    assert "Final code" in c.get(f"/api/runs/{a}/export?fmt=md").text
    assert "id" in c.get(f"/api/runs/{a}/export?fmt=csv").text
    cmp = c.get(f"/api/compare?a={a}&b={b}").json()
    assert cmp["a"]["id"] == a and "settings" in cmp["b"]
    c.delete(f"/api/runs/{b}")
    assert c.get(f"/api/runs/{b}").status_code == 404


def test_syntax_only_run_without_tests(client):
    c, mp = client
    rid = start(c, mp, ["x", "x", GOOD], tests="")
    assert wait_done(c, rid)["status"] == "done"


def test_validation_and_settings_never_expose_key(client):
    c, _ = client
    assert c.post("/api/runs", json={"task": "  "}).status_code == 400
    assert c.post("/api/runs", json={"task": "t", "project_dir": "/no/such/dir"}).status_code == 400
    s = c.get("/api/settings").json()
    assert s["has_key"] is True and "api_key" not in s and "test-key" not in str(s)


def test_settings_update_and_local_benchmark(client):
    c, mp = client
    assert c.put("/api/settings", json={"max_cycles": 1, "wmax_threshold": 0.7}).json()["max_cycles"] == 1
    fake = FakeLLM(["nope"])
    mp.setattr("stabilization_loop.llm.get_client", lambda: fake)
    out = c.post("/api/benchmarks", json={"source": "local", "limit": 1}).json()
    assert out["count"] == 1
    assert any(b["batch_id"] == out["batch_id"] for b in c.get("/api/benchmarks").json())
    c.put("/api/settings", json={"max_cycles": 3, "wmax_threshold": 0.85})
