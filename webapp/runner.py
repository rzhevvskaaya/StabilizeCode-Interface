"""Background runner: executes pipeline runs one at a time and records progress events."""
from __future__ import annotations

import contextlib
import io
import os
import queue
import shutil
import tempfile
import threading
import traceback

from webapp import db

EVENTS: dict[int, list[dict]] = {}      # live events for runs in progress (read by SSE)
_cancel: set[int] = set()
_q: "queue.Queue[int]" = queue.Queue()
_started = False


def apply_settings(s: dict) -> None:
    """Push UI settings into the pipeline modules (they read these globals at call time)."""
    from stabilization_loop import agents, config, llm, metrics, pipeline
    config.MODEL = llm.MODEL = s["model"]
    config.LLM_BASE_URL = s["base_url"]
    config.reset_client()
    config.WMAX_THRESHOLD = agents.WMAX_THRESHOLD = metrics.WMAX_THRESHOLD = float(s["wmax_threshold"])
    config.MAX_STAB_CYCLES = pipeline.MAX_STAB_CYCLES = metrics.MAX_STAB_CYCLES = int(s["max_cycles"])


def has_api_key() -> bool:
    return bool(os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY"))


def submit(run_id: int) -> None:
    global _started
    EVENTS[run_id] = []
    if not _started:
        threading.Thread(target=_worker, daemon=True).start()
        _started = True
    _q.put(run_id)


def cancel(run_id: int) -> None:
    _cancel.add(run_id)


def _worker() -> None:
    while True:
        run_id = _q.get()
        try:
            _execute(run_id)
        except Exception as exc:  # never kill the worker
            db.update_run(run_id, status="error", error=f"{type(exc).__name__}: {exc}")
        finally:
            _cancel.discard(run_id)
            EVENTS.pop(run_id, None)


def _spec(run: dict, workdir: str) -> dict:
    if run.get("spec"):
        return run["spec"]
    tests_path = ""
    if (run.get("tests") or "").strip():
        tests_path = os.path.join(workdir, "test_user_task.py")
        with open(tests_path, "w", encoding="utf-8") as f:
            f.write(run["tests"])
    return {"name": run["name"], "prompt": run["task"], "test_path": tests_path,
            "expected_symbol": run.get("symbol") or None}


def _execute(run_id: int) -> None:
    from stabilization_loop.pipeline import run_pipeline
    run = db.get_run(run_id)
    if run is None or run_id in _cancel:
        db.update_run(run_id, status="cancelled")
        return
    if not has_api_key():
        db.update_run(run_id, status="error", error="LLM API key is not set. Open Settings and save it.")
        return
    apply_settings(run["settings"])
    db.update_run(run_id, status="running")
    workdir = tempfile.mkdtemp(prefix="stabilize_")
    events = EVENTS.setdefault(run_id, [])

    def on_event(ev: dict) -> None:
        events.append(ev)
        db.update_run(run_id, events=events)

    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            res = run_pipeline(
                task_spec=_spec(run, workdir), solution_path=os.path.join(workdir, "solution.py"),
                use_context=bool(run.get("project_dir")), project_dir=run.get("project_dir") or None,
                on_event=on_event, should_stop=lambda: run_id in _cancel)
        m = res["metrics"]
        status = "cancelled" if res["cancelled"] else ("done" if res["success"] else "failed")
        db.update_run(run_id, status=status, success=int(bool(res["success"])), final_code=res["final_code"],
                      tokens=res["total_tokens"], elapsed=res["elapsed_sec"], log=buf.getvalue()[-20000:],
                      metrics={"entropy": m.entropy, "wmax": m.wmax, "es_score": m.es_score,
                               "stab_cycles": m.stab_cycles, "escalated": m.escalated,
                               "failure_type": res["failure_type"]})
    except Exception as exc:
        db.update_run(run_id, status="error", log=buf.getvalue()[-20000:],
                      error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
