"""错釉车道互斥 · 整车退回 / 影子扣留只能留下一条写路径。

车道 key = mis_glaze:<run_no>。占用与业务写入必须在同一数据库事务内：
任一事务失败，车道与业务行一起回滚，另一路才能看到空车道。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.mes import glaze_line


class LaneBusy(Exception):
    """车道已被另一条写路径占用（争用败者）。"""

    def __init__(self, lock_name: str, holder: str | None = None) -> None:
        super().__init__(f"车道{lock_name}已被占用（占用方：{holder or '未知'}）")
        self.lock_name = lock_name
        self.holder = holder


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _has_active_claim(conn: sqlite3.Connection, run_no: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM mis_glaze_claims WHERE run_no=? AND state='active'", (run_no,)
    ).fetchone()
    return row is not None


def _has_lock(conn: sqlite3.Connection, lock_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM mutex_locks WHERE lock_name=?", (lock_name,)
    ).fetchone()
    return row is not None


def acquire(conn: sqlite3.Connection, run_no: str, path: str, holder: str) -> str:
    """在调用方已开启的事务内原子占用车道。

    - 已有任一写路径留下的 claim → 直接拒绝（一车二选一）。
    - mutex_locks 有 UNIQUE(lock_name)：并发插入时后到者 IntegrityError，
      由调用方转成 LaneBusy，绝不让两路同时算数。
    """
    if _has_active_claim(conn, run_no):
        raise LaneBusy(f"mis_glaze:{run_no}", "另一条写路径已生效")
    if _has_lock(conn, f"mis_glaze:{run_no}"):
        raise LaneBusy(f"mis_glaze:{run_no}", "同车道残留占用")
    try:
        conn.execute(
            "INSERT INTO mutex_locks(lock_name, owner, holder, created_at) VALUES (?,?,?,?)",
            (f"mis_glaze:{run_no}", path, holder, _now()),
        )
    except sqlite3.IntegrityError as e:
        raise LaneBusy(f"mis_glaze:{run_no}") from e
    return f"mis_glaze:{run_no}"


def _record_claim(conn: sqlite3.Connection, run_no: str, car_no: str, path: str, holder: str) -> None:
    conn.execute(
        """INSERT INTO mis_glaze_claims(run_no, car_no, path, operator, state, promoted, created_at, updated_at)
        VALUES (?,?,?,?,'active',0,?,?)""",
        (run_no, car_no, path, holder, _now(), _now()),
    )


def claim_run(conn: sqlite3.Connection, run_no: str, path: str, holder: str) -> dict[str, Any]:
    """占用车道并记 claim（仍属调用方事务，不提交）。"""
    try:
        run = glaze_line.get_run_by_no(conn, run_no)
    except KeyError as e:
        raise LaneBusy(f"mis_glaze:{run_no}", "批次不存在") from e
    lock = acquire(conn, run_no, path, holder)
    _record_claim(conn, run_no, run.get("car_no") or "", path, holder)
    return {"lock": lock, "run": run}


def claim_car(conn: sqlite3.Connection, car_no: str, path: str, holder: str) -> str:
    """装车类互斥（car_race 参照）：同窑车双路抢装车只能一路。"""
    try:
        conn.execute(
            "INSERT INTO mutex_locks(lock_name, owner, holder, created_at) VALUES (?,?,?,?)",
            (f"car:{car_no}", path, holder, _now()),
        )
    except sqlite3.IntegrityError as e:
        raise LaneBusy(f"car:{car_no}") from e
    return f"car:{car_no}"


def audit(conn: sqlite3.Connection) -> dict[str, Any]:
    """审计：同一批次不允许退车账与扣留匣同时算数。"""
    claims = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM mis_glaze_claims ORDER BY id"
        ).fetchall()
    ]
    active_by_run: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        if c["state"] == "active":
            active_by_run.setdefault(c["run_no"], []).append(c)
    dual = {k: v for k, v in active_by_run.items() if len({x["path"] for x in v}) > 1}
    return {
        "claims": claims,
        "active_claims": sum(len(v) for v in active_by_run.values()),
        "active_runs": {k: [x["path"] for x in v] for k, v in active_by_run.items()},
        "dual_success": bool(dual),
        "locks": [dict(r) for r in conn.execute("SELECT * FROM mutex_locks ORDER BY id").fetchall()],
    }
