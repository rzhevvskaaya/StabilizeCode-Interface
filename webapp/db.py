"""SQLite storage for runs and settings (single local file)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(os.getenv("STABILIZE_DATA", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "stabilizecode.db"
_lock = threading.Lock()

DEFAULT_SETTINGS = {
    "base_url": os.getenv("LLM_BASE_URL", "URL"),
    "model": os.getenv("MODEL", "MODEL"),
    "wmax_threshold": 0.85,
    "max_cycles": 3,
}
JSON_COLS = ("spec", "events", "metrics", "settings")


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, status TEXT, name TEXT,
            task TEXT, symbol TEXT, tests TEXT, project_dir TEXT, spec TEXT, settings TEXT,
            events TEXT DEFAULT '[]', final_code TEXT DEFAULT '', success INTEGER, metrics TEXT,
            tokens INTEGER DEFAULT 0, elapsed REAL DEFAULT 0, log TEXT DEFAULT '', error TEXT DEFAULT '',
            parent_id INTEGER, batch_id TEXT)""")
        c.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")


def get_settings() -> dict:
    with _lock, _conn() as c:
        rows = {r["k"]: json.loads(r["v"]) for r in c.execute("SELECT * FROM kv")}
    return {**DEFAULT_SETTINGS, **rows}


def save_settings(values: dict) -> dict:
    with _lock, _conn() as c:
        for k in DEFAULT_SETTINGS:
            if k in values:
                c.execute("REPLACE INTO kv VALUES (?,?)", (k, json.dumps(values[k])))
    return get_settings()


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in JSON_COLS:
        d[k] = json.loads(d[k]) if d.get(k) else None
    return d


def create_run(**f) -> int:
    f.setdefault("created", datetime.now().isoformat(timespec="seconds"))
    f.setdefault("status", "queued")
    for k in JSON_COLS:
        if k in f and not isinstance(f[k], str) and f[k] is not None:
            f[k] = json.dumps(f[k])
    cols = ",".join(f)
    with _lock, _conn() as c:
        return c.execute(f"INSERT INTO runs ({cols}) VALUES ({','.join('?' * len(f))})", list(f.values())).lastrowid


def update_run(run_id: int, **f) -> None:
    for k in JSON_COLS:
        if k in f and f[k] is not None and not isinstance(f[k], str):
            f[k] = json.dumps(f[k])
    sets = ",".join(f"{k}=?" for k in f)
    with _lock, _conn() as c:
        c.execute(f"UPDATE runs SET {sets} WHERE id=?", [*f.values(), run_id])


def get_run(run_id: int) -> dict | None:
    with _lock, _conn() as c:
        return _row(c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())


def list_runs(q: str = "", status: str = "", batch_id: str = "", limit: int = 300) -> list[dict]:
    sql, args = "SELECT id,created,status,name,symbol,success,tokens,elapsed,parent_id,batch_id FROM runs WHERE 1=1", []
    if q:
        sql += " AND (name LIKE ? OR task LIKE ?)"; args += [f"%{q}%"] * 2
    if status:
        sql += " AND status=?"; args.append(status)
    if batch_id:
        sql += " AND batch_id=?"; args.append(batch_id)
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY id DESC LIMIT ?", [*args, limit])]


def delete_run(run_id: int) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM runs WHERE id=?", (run_id,))


def batches() -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute("""SELECT batch_id, MIN(created) created, COUNT(*) total,
            SUM(status IN ('done','failed','cancelled','error')) finished, SUM(success=1) passed,
            SUM(tokens) tokens FROM runs WHERE batch_id IS NOT NULL GROUP BY batch_id ORDER BY MIN(id) DESC""")
        return [dict(r) for r in rows]
