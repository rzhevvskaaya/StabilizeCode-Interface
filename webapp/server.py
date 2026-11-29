"""FastAPI application: REST API + live event stream + static single-page UI."""
from __future__ import annotations

import asyncio
import csv
import difflib
import io
import json
import os
import re
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from webapp import db, runner

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="StabilizeCode")
db.init()


class RunIn(BaseModel):
    task: str
    symbol: str = ""
    tests: str = ""
    project_dir: str = ""
    name: str = ""


class SettingsIn(BaseModel):
    base_url: str | None = None
    model: str | None = None
    wmax_threshold: float | None = None
    max_cycles: int | None = None
    api_key: str | None = None


class BenchIn(BaseModel):
    source: str = "local"        # local | custom | humaneval
    limit: int = 5


def _new_run(**f) -> int:
    rid = db.create_run(settings=db.get_settings(), **f)
    runner.submit(rid)
    return rid


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


# ---------- settings ----------
def _save_key(key: str) -> None:
    os.environ["LLM_API_KEY"] = key
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [l for l in lines if not l.startswith("LLM_API_KEY=")] + [f"LLM_API_KEY={key}"]
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")


@app.get("/api/settings")
def get_settings():
    return {**db.get_settings(), "has_key": runner.has_api_key()}   # the key itself is never returned


@app.put("/api/settings")
def put_settings(s: SettingsIn):
    if s.api_key:
        _save_key(s.api_key.strip())
    db.save_settings({k: v for k, v in s.model_dump(exclude={"api_key"}).items() if v is not None})
    return get_settings()


@app.post("/api/settings/test")
def test_connection():
    if not runner.has_api_key():
        return {"ok": False, "message": "API key is not set."}
    try:
        runner.apply_settings(db.get_settings())
        from stabilization_loop import config
        r = config.get_client().chat.completions.create(
            model=config.MODEL, max_tokens=8, messages=[{"role": "user", "content": "ping"}])
        return {"ok": True, "message": f"Connected. Model replied: {(r.choices[0].message.content or '').strip()[:40]!r}"}
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:300]}"}


# ---------- examples ----------
@app.get("/api/examples")
def examples():
    from tasks.registry import TASK_REGISTRY
    return [{"id": k, "name": v["name"], "task": v["prompt"], "symbol": v["expected_symbol"],
             "tests": Path(v["test_path"]).read_text(encoding="utf-8")} for k, v in TASK_REGISTRY.items()]


# ---------- runs ----------
@app.post("/api/runs")
def create_run(r: RunIn):
    if not r.task.strip():
        raise HTTPException(400, "Task description is empty")
    if r.project_dir and not Path(r.project_dir).is_dir():
        raise HTTPException(400, "Project folder does not exist")
    name = r.name or r.symbol or r.task.strip().splitlines()[0][:50]
    return {"id": _new_run(name=name, task=r.task, symbol=r.symbol, tests=r.tests, project_dir=r.project_dir)}


@app.get("/api/runs")
def list_runs(q: str = "", status: str = "", batch_id: str = ""):
    return db.list_runs(q, status, batch_id)


@app.get("/api/runs/{rid}")
def get_run(rid: int):
    run = db.get_run(rid)
    if not run:
        raise HTTPException(404, "Run not found")
    if rid in runner.EVENTS:
        run["events"] = runner.EVENTS[rid]
    return run


@app.delete("/api/runs/{rid}")
def delete_run(rid: int):
    db.delete_run(rid)
    return {"ok": True}


@app.post("/api/runs/{rid}/cancel")
def cancel_run(rid: int):
    runner.cancel(rid)
    return {"ok": True}


class HintIn(BaseModel):
    hint: str


@app.post("/api/runs/{rid}/hint")
def run_with_hint(rid: int, h: HintIn):
    """Human-in-the-loop: start a follow-up run that includes the user's hint and the failed code."""
    old = db.get_run(rid)
    if not old:
        raise HTTPException(404, "Run not found")
    task = (f"{old['task']}\n\nA previous attempt failed. Last code:\n```python\n{old['final_code']}\n```\n"
            f"Failure: {(old['metrics'] or {}).get('failure_type', '')}\nUser hint: {h.hint.strip()}")
    return {"id": _new_run(name=f"{old['name']} (hint)", task=task, symbol=old["symbol"], tests=old["tests"],
                           project_dir=old["project_dir"], spec=old["spec"], parent_id=rid, batch_id=old["batch_id"])}


@app.get("/api/runs/{rid}/stream")
async def stream(rid: int):
    async def gen():
        sent = 0
        while True:
            run = get_run(rid)
            for ev in run["events"][sent:]:
                yield f"data: {json.dumps(ev)}\n\n"
            sent = len(run["events"])
            if run["status"] not in ("queued", "running"):
                yield f"event: end\ndata: {json.dumps({'status': run['status']})}\n\n"
                return
            await asyncio.sleep(0.4)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/compare")
def compare(a: int, b: int):
    ra, rb = db.get_run(a), db.get_run(b)
    if not ra or not rb:
        raise HTTPException(404, "Run not found")
    diff = "".join(difflib.unified_diff(ra["final_code"].splitlines(True), rb["final_code"].splitlines(True),
                                        f"run #{a}", f"run #{b}"))
    pick = lambda r: {k: r[k] for k in ("id", "name", "status", "tokens", "elapsed", "metrics", "settings")}
    return {"a": pick(ra), "b": pick(rb), "diff": diff}


# ---------- export ----------
FIELDS = ["id", "name", "status", "success", "tokens", "elapsed", "created", "batch_id"]


def _export(rows: list[dict], fmt: str, title: str) -> PlainTextResponse:
    if fmt == "csv":
        out = io.StringIO()
        w = csv.DictWriter(out, FIELDS, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
        return PlainTextResponse(out.getvalue(), media_type="text/csv")
    if fmt == "md":
        md = f"# {title}\n\n| id | name | status | tokens | time (s) |\n|---|---|---|---|---|\n"
        md += "".join(f"| {r['id']} | {r['name']} | {r['status']} | {r['tokens']} | {r['elapsed']} |\n" for r in rows)
        return PlainTextResponse(md, media_type="text/markdown")
    return PlainTextResponse(json.dumps(rows, ensure_ascii=False, indent=2), media_type="application/json")


@app.get("/api/runs/{rid}/export")
def export_run(rid: int, fmt: str = "json"):
    run = db.get_run(rid)
    if not run:
        raise HTTPException(404, "Run not found")
    if fmt == "json":
        run.pop("log", None)
        return PlainTextResponse(json.dumps(run, ensure_ascii=False, indent=2), media_type="application/json")
    if fmt == "md":
        md = f"# Run #{rid}: {run['name']}\n\nStatus: **{run['status']}**, tokens: {run['tokens']}, time: {run['elapsed']} s\n\n"
        for ev in run["events"]:
            if ev["type"] == "attempt":
                t = ev["metrics"]["test"]
                md += (f"## Attempt {ev['n']}: {ev['agent']}\n{ev['reason']}. Tests: {t['tests_passed']} passed, "
                       f"{t['tests_failed']} failed, {t['tests_error']} errors ({t['failure_type']}).\n\n")
        return PlainTextResponse(md + f"## Final code\n\n```python\n{run['final_code']}\n```\n", media_type="text/markdown")
    return _export([run], fmt, f"Run {rid}")


# ---------- benchmarks ----------
@app.post("/api/benchmarks")
def start_benchmark(b: BenchIn):
    batch = f"{b.source}-{uuid.uuid4().hex[:6]}"
    specs: list[dict] = []
    try:
        if b.source == "local":
            from tasks.registry import TASK_REGISTRY
            specs = list(TASK_REGISTRY.values())[: b.limit]
        elif b.source == "custom":
            import run_custom_tasks as rc
            out = db.DATA_DIR / "bench" / batch
            out.mkdir(parents=True, exist_ok=True)
            tasks = json.loads((ROOT / "benchmarks" / "tasks.json").read_text(encoding="utf-8"))[: b.limit]
            specs = [rc.build_task_spec(t, out) for t in tasks]
        elif b.source == "humaneval":
            from benchmarks.humaneval import load_humaneval_problems, problem_to_task_spec
            specs = [problem_to_task_spec(k, v) for k, v in load_humaneval_problems(limit=b.limit).items()]
        else:
            raise HTTPException(400, "Unknown benchmark source")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Could not load benchmark: {exc} (HumanEval needs requirements-benchmark.txt)")
    for sp in specs:
        spec = json.loads(json.dumps(sp, default=str))
        _new_run(name=str(spec.get("name") or spec.get("task_id")), task=spec.get("prompt", ""),
                 symbol=spec.get("expected_symbol") or "", spec=spec, batch_id=batch)
    return {"batch_id": batch, "count": len(specs)}


@app.get("/api/benchmarks")
def list_benchmarks():
    out = []
    for b in db.batches():
        done = b["finished"] or 0
        out.append({**b, "pass_rate": round((b["passed"] or 0) / done, 3) if done else None})
    return out


@app.get("/api/benchmarks/{batch}/export")
def export_batch(batch: str, fmt: str = "json"):
    return _export(db.list_runs(batch_id=batch), fmt, f"Benchmark {batch}")
