"""错釉影子扣留只读册（题面「整车退回或影子扣留择一」参照）。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_bins(conn: sqlite3.Connection, kind: str | None = None) -> list[dict[str, Any]]:
    if kind:
        cur = conn.execute(
            "SELECT * FROM shadow_bins WHERE kind=? ORDER BY id DESC", (kind,)
        )
    else:
        cur = conn.execute("SELECT * FROM shadow_bins ORDER BY id DESC LIMIT 100")
    out = []
    for row in cur.fetchall():
        item = dict(row)
        try:
            item["payload_obj"] = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            item["payload_obj"] = {}
        out.append(item)
    return out


def describe_mis_glaze(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    cur = conn.execute("SELECT id FROM glaze_runs WHERE run_no=?", (run_no,))
    run = cur.fetchone()
    if not run:
        return {"run_no": run_no, "found": False, "held": False}
    bin_row = hold_bin_for(conn, run_no)
    bins = conn.execute(
        "SELECT * FROM shadow_bins WHERE kind='mis_glaze' AND payload LIKE ?",
        (f"%{run_no}%",),
    ).fetchall()
    return {
        "run_no": run_no,
        "found": True,
        "shadow_count": len(bins),
        "held": bin_row is not None,
        "promoted": bool(bin_row and bin_row["promoted"]) if bin_row else False,
        "items": [dict(b) for b in bins],
        "note": "正式退回或影子扣留写路径在 mis_glaze 择一",
    }


def seed_demo_bin(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    payload = json.dumps({"run_no": run_no, "reason": "demo_shadow", "at": _now()})
    conn.execute(
        "INSERT INTO shadow_bins(kind, payload, promoted) VALUES (?,?,0)",
        ("mis_glaze", payload),
    )
    conn.commit()
    return list_bins(conn, "mis_glaze")[0]


def create_mis_hold(conn: sqlite3.Connection, run_no: str, car_no: str, operator: str) -> dict[str, Any]:
    """乙路径：错釉砖收进影子扣留匣（不提交，随调用方事务）。"""
    payload = json.dumps(
        {
            "run_no": run_no,
            "car_no": car_no,
            "reason": "mis_glaze",
            "path": "hold",
            "operator": operator,
            "conditions": {"delta_returned": False, "reclaim_quarantined": False},
            "at": _now(),
        },
        ensure_ascii=False,
    )
    cur = conn.execute(
        "INSERT INTO shadow_bins(kind, payload, promoted) VALUES (?,?,0)",
        ("mis_glaze", payload),
    )
    return {"bin_id": int(cur.lastrowid), "payload": json.loads(payload)}


def hold_bin_for(conn: sqlite3.Connection, run_no: str) -> dict[str, Any] | None:
    """只认真正的错釉扣留匣（reason=mis_glaze），demo 匣不算数。"""
    for row in conn.execute(
        "SELECT * FROM shadow_bins WHERE kind='mis_glaze' ORDER BY id DESC"
    ).fetchall():
        item = dict(row)
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        if payload.get("reason") == "mis_glaze" and payload.get("run_no") == run_no:
            item["payload_obj"] = payload
            return item
    return None


def mark_conditions(
    conn: sqlite3.Connection,
    run_no: str,
    *,
    delta_returned: bool | None = None,
    reclaim_quarantined: bool | None = None,
) -> dict[str, Any]:
    """更新扣留匣条件（不提交，随调用方事务）。"""
    bin_row = hold_bin_for(conn, run_no)
    if not bin_row or bin_row["promoted"]:
        raise KeyError(f"批次{run_no}无未升正的错釉扣留匣")
    payload = dict(bin_row["payload_obj"])
    cond = dict(payload.get("conditions") or {})
    if delta_returned is not None:
        cond["delta_returned"] = bool(delta_returned)
    if reclaim_quarantined is not None:
        cond["reclaim_quarantined"] = bool(reclaim_quarantined)
    payload["conditions"] = cond
    conn.execute(
        "UPDATE shadow_bins SET payload=? WHERE id=?",
        (json.dumps(payload, ensure_ascii=False), bin_row["id"]),
    )
    return {"bin_id": bin_row["id"], "conditions": cond}


def conditions_met(conn: sqlite3.Connection, run_no: str) -> bool:
    bin_row = hold_bin_for(conn, run_no)
    if not bin_row:
        return False
    cond = (bin_row["payload_obj"].get("conditions") or {})
    return bool(cond.get("delta_returned")) and bool(cond.get("reclaim_quarantined"))


def promote_bin(conn: sqlite3.Connection, run_no: str) -> int:
    """升正扣留匣（不提交，随调用方事务）。"""
    bin_row = hold_bin_for(conn, run_no)
    if not bin_row:
        raise KeyError(f"批次{run_no}无错釉扣留匣")
    conn.execute("UPDATE shadow_bins SET promoted=1 WHERE id=?", (bin_row["id"],))
    return bin_row["id"]