"""错釉处置服务 · 整车退回（甲）或影子扣留（乙）择一。

主链路：错釉须整车退回或影子扣留择一。
- 甲：整车退回 + 合格作废，同一数据库事务；退不干净则整体失败，正式在窑行零增。
- 乙：错釉砖只收进影子扣留匣，窑栏升正前不动；扣留条件齐了才原子升正。
两条写路径由 mutex_lane 车道互斥，只允许留下一条；退车账与扣留匣不得同时算数。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from backend.mes import glaze_line, mutex_lane, reclaim, shadow_hold

_LANE = threading.RLock()
_TERMINAL_RUN = ("returned", "closed")


class MisGlazeError(Exception):
    """错釉处置规则拒绝（可回滚的整体失败）。"""


class MisGlazeLaneBusy(MisGlazeError, mutex_lane.LaneBusy):
    """车道已被另一条写路径占用（争用败者）；API 映射 409。"""

    def __init__(self, message: str, lock_name: str = "", holder: str | None = None) -> None:
        Exception.__init__(self, message)
        self.lock_name = lock_name
        self.holder = holder


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _txn(conn: sqlite3.Connection) -> Iterator[None]:
    """车道级事务：异常整体回滚，绝不留下半条写路径。"""
    with _LANE:
        try:
            yield
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()


def _actual_glaze(conn: sqlite3.Connection, car_no: str | None) -> str | None:
    if not car_no:
        return None
    row = conn.execute(
        "SELECT glaze_code_actual FROM kiln_cars WHERE car_no=?", (car_no,)
    ).fetchone()
    return (row["glaze_code_actual"] or None) if row else None


def is_mis_glaze(conn: sqlite3.Connection, run: dict[str, Any]) -> bool:
    actual = _actual_glaze(conn, run.get("car_no"))
    if not actual or not run.get("glaze_code"):
        return False
    return run["glaze_code"] != actual


def _active_claim(conn: sqlite3.Connection, run_no: str, path: str | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM mis_glaze_claims WHERE run_no=? AND state='active'"
    params: list[Any] = [run_no]
    if path:
        sql += " AND path=?"
        params.append(path)
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def _has_promoted_hold(conn: sqlite3.Connection, run_no: str) -> bool:
    for row in conn.execute(
        "SELECT payload, promoted FROM shadow_bins WHERE kind='mis_glaze' AND promoted=1"
    ).fetchall():
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            continue
        if payload.get("reason") == "mis_glaze" and payload.get("run_no") == run_no:
            return True
    return False


def describe(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    """只读诊断：错釉车有没有被整车退回、有没有被扣留。"""
    try:
        run = glaze_line.get_run_by_no(conn, run_no)
    except KeyError:
        return {"run_no": run_no, "found": False, "mis_glaze": False,
                "returned": False, "held": False}
    mis = is_mis_glaze(conn, run)
    returned = _active_claim(conn, run_no, "return") is not None
    held = _active_claim(conn, run_no, "hold") is not None or _has_promoted_hold(conn, run_no)
    return {
        "run_no": run_no,
        "found": True,
        "mis_glaze": mis,
        "returned": returned,
        "held": held,
        "car_no": run.get("car_no"),
        "glaze_code": run.get("glaze_code"),
        "glaze_code_actual": _actual_glaze(conn, run.get("car_no")),
        "status": run.get("status"),
        "unresolved": mis and not (returned or held),
    }


def _assert_mis(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    try:
        run = glaze_line.get_run_by_no(conn, run_no)
    except KeyError as e:
        raise MisGlazeError(f"批次{run_no}不存在") from e
    if not run.get("car_no"):
        raise MisGlazeError(f"批次{run_no}未挂窑车，无法按车处置")
    if not is_mis_glaze(conn, run):
        raise MisGlazeError(f"批次{run_no}釉号与车上实际釉一致，非错釉")
    return run


def _assert_clean_return(conn: sqlite3.Connection, run: dict[str, Any]) -> None:
    """退不干净：同车尚有在制批次时不得整车退回。"""
    car_no = run["car_no"]
    rows = conn.execute(
        "SELECT run_no, status FROM glaze_runs WHERE car_no=? AND id<>?",
        (car_no, run["id"]),
    ).fetchall()
    dirty = [dict(r) for r in rows if r["status"] not in _TERMINAL_RUN]
    if dirty:
        listed = "、".join(f"{r['run_no']}({r['status']})" for r in dirty)
        raise MisGlazeError(f"窑车{car_no}退不干净：尚有在制批次 {listed}")


def _void_qualified(conn: sqlite3.Connection, run_id: int) -> int:
    """合格作废：清掉窑后双戳（阈值内同一事务）。"""
    cur = conn.execute("UPDATE stamp_rows SET stamped=0 WHERE run_id=?", (run_id,))
    if cur.rowcount == 0:
        raise MisGlazeError(f"批次#{run_id}无合格戳可作废，整车退回失败")
    return cur.rowcount


def _return_kiln_row(conn: sqlite3.Connection, run: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE glaze_runs SET status='returned', kiln_zone=NULL, updated_at=? WHERE id=?",
        (_now(), run["id"]),
    )
    conn.execute(
        "UPDATE kiln_cars SET load_status='returned', updated_at=? WHERE car_no=?",
        (_now(), run["car_no"]),
    )


def _quarantine_reclaim(conn: sqlite3.Connection, run_id: int) -> None:
    """回收釉隔离：不把错釉倒回好桶。"""
    conn.execute(
        "UPDATE reclaim_batches SET status='quarantine', aligned=0 WHERE run_id=?",
        (run_id,),
    )


def _log(conn: sqlite3.Connection, run_id: int, kind: str, detail: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO run_events(run_id, event_type, detail, created_at) VALUES (?,?,?,?)",
        (run_id, kind, json.dumps(detail, ensure_ascii=False), _now()),
    )


def _lane_error(run_no: str, e: mutex_lane.LaneBusy) -> MisGlazeError:
    return MisGlazeLaneBusy(
        f"车道争用：{run_no} 已有另一条写路径生效（{e.holder or '—'}）",
        lock_name=e.lock_name,
        holder=e.holder,
    )


def return_whole_car(conn: sqlite3.Connection, run_no: str, operator: str) -> dict[str, Any]:
    """甲：整车退回 + 合格作废，同事务；正式在窑行零增。"""
    with _txn(conn):
        run = _assert_mis(conn, run_no)
        _assert_clean_return(conn, run)
        try:
            mutex_lane.claim_run(conn, run_no, "return", operator)
        except mutex_lane.LaneBusy as e:
            raise _lane_error(run_no, e) from e
        _void_qualified(conn, run["id"])
        _return_kiln_row(conn, run)
        _quarantine_reclaim(conn, run["id"])
        _log(conn, run["id"], "mis_glaze_return", {"operator": operator, "path": "return"})
    return {"run_no": run_no, "path": "return", "committed": True}


def hold_to_shadow(conn: sqlite3.Connection, run_no: str, operator: str) -> dict[str, Any]:
    """乙：错釉砖只收进影子扣留匣；窑栏升正前不动。"""
    with _txn(conn):
        run = _assert_mis(conn, run_no)
        try:
            mutex_lane.claim_run(conn, run_no, "hold", operator)
        except mutex_lane.LaneBusy as e:
            raise _lane_error(run_no, e) from e
        if run["status"] in _TERMINAL_RUN:
            raise MisGlazeError(f"批次{run_no}已结案，不得再收影子扣留")
        shadow_hold.create_mis_hold(conn, run_no, run["car_no"], operator)
        _quarantine_reclaim(conn, run["id"])
        _log(conn, run["id"], "mis_glaze_hold", {"operator": operator, "path": "hold"})
    bin_row = shadow_hold.hold_bin_for(conn, run_no)
    return {"run_no": run_no, "path": "hold", "promoted": False,
            "bin_id": bin_row["id"] if bin_row else None}


def mark_hold_conditions(
    conn: sqlite3.Connection,
    run_no: str,
    *,
    delta_returned: bool | None = None,
    reclaim_quarantined: bool | None = None,
) -> dict[str, Any]:
    """登记扣留条件（色差样回调、回收釉隔离）。"""
    with _txn(conn):
        if _active_claim(conn, run_no, "hold") is None:
            raise MisGlazeError(f"批次{run_no}没有生效的影子扣留")
        try:
            res = shadow_hold.mark_conditions(
                conn,
                run_no,
                delta_returned=delta_returned,
                reclaim_quarantined=reclaim_quarantined,
            )
        except KeyError as e:
            raise MisGlazeError(str(e)) from e
    return res


def _promote_kiln_row(conn: sqlite3.Connection, run: dict[str, Any]) -> None:
    """窑栏升正：批次转扣留、窑车转 held。"""
    conn.execute(
        "UPDATE glaze_runs SET status='qc_hold', kiln_zone=NULL, updated_at=? WHERE id=?",
        (_now(), run["id"]),
    )
    conn.execute(
        "UPDATE kiln_cars SET load_status='held', updated_at=? WHERE car_no=?",
        (_now(), run["car_no"]),
    )


def promote_hold(conn: sqlite3.Connection, run_no: str, operator: str) -> dict[str, Any]:
    """乙：扣留条件齐了才原子升正。"""
    with _txn(conn):
        run = _assert_mis(conn, run_no)
        if _active_claim(conn, run_no, "hold") is None:
            raise MisGlazeError(f"批次{run_no}没有生效的影子扣留，无法升正")
        if not shadow_hold.conditions_met(conn, run_no):
            raise MisGlazeError(f"批次{run_no}扣留条件未齐，拒绝升正")
        _promote_kiln_row(conn, run)
        bin_id = shadow_hold.promote_bin(conn, run_no)
        conn.execute(
            "UPDATE mis_glaze_claims SET promoted=1, updated_at=? "
            "WHERE run_no=? AND state='active' AND path='hold'",
            (_now(), run_no),
        )
        _quarantine_reclaim(conn, run["id"])
        _log(conn, run["id"], "mis_glaze_promote",
             {"operator": operator, "bin_id": bin_id})
    return {"run_no": run_no, "path": "hold", "promoted": True, "bin_id": bin_id}


def audit(conn: sqlite3.Connection) -> dict[str, Any]:
    return mutex_lane.audit(conn)


def reclaim_quarantined(conn: sqlite3.Connection, run_id: int) -> bool:
    row = conn.execute(
        "SELECT status FROM reclaim_batches WHERE run_id=?", (run_id,)
    ).fetchone()
    return bool(row and row["status"] == "quarantine")
