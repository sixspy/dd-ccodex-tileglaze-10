"""窑车装车与清扫态。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_cars(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute("SELECT * FROM kiln_cars ORDER BY car_no")
    return [dict(r) for r in cur.fetchall()]


def get_car(conn: sqlite3.Connection, car_no: str) -> dict[str, Any]:
    cur = conn.execute("SELECT * FROM kiln_cars WHERE car_no=?", (car_no,))
    row = cur.fetchone()
    if not row:
        raise KeyError(f"窑车{car_no}未登记")
    return dict(row)


def mark_cleaned(conn: sqlite3.Connection, car_no: str, note: str = "") -> dict[str, Any]:
    conn.execute(
        "UPDATE kiln_cars SET cleaned=1, sweep_note=?, updated_at=? WHERE car_no=?",
        (note, _now(), car_no),
    )
    conn.commit()
    return get_car(conn, car_no)


def attach_run(conn: sqlite3.Connection, car_no: str, run_id: int) -> dict[str, Any]:
    conn.execute(
        "UPDATE kiln_cars SET last_run_id=?, load_status='loaded', updated_at=? WHERE car_no=?",
        (run_id, _now(), car_no),
    )
    conn.commit()
    return get_car(conn, car_no)


def pressure_flag(conn: sqlite3.Connection, car_no: str, ok: bool) -> dict[str, Any]:
    conn.execute(
        "UPDATE kiln_cars SET pressure_ok=?, updated_at=? WHERE car_no=?",
        (1 if ok else 0, _now(), car_no),
    )
    conn.commit()
    return get_car(conn, car_no)


def _has_active_mis(conn: sqlite3.Connection, car_no: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM mis_glaze_claims "
        "WHERE car_no=? AND state='active' AND path='return'",
        (car_no,),
    ).fetchone()
    return row is not None


def is_in_kiln(conn: sqlite3.Connection, car_no: str) -> bool:
    """窑车是否仍在窑内：有 kiln_in 批次挂在车上且未被退车账注销。"""
    car = get_car(conn, car_no)
    if _has_active_mis(conn, car_no):
        return False
    if car.get("load_status") in ("returned", "held"):
        return False
    row = conn.execute(
        "SELECT 1 FROM glaze_runs WHERE car_no=? AND status='kiln_in'", (car_no,)
    ).fetchone()
    return row is not None


def is_held(conn: sqlite3.Connection, car_no: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM mis_glaze_claims WHERE car_no=? AND state='active' AND path='hold'",
        (car_no,),
    ).fetchone()
    return row is not None


def _has_unresolved_mis(conn: sqlite3.Connection, car_no: str) -> bool:
    """车上在窑批次釉号与车上实际釉不一致，且尚未退车/扣留。"""
    row = conn.execute(
        """SELECT 1 FROM glaze_runs r JOIN kiln_cars c ON c.car_no=r.car_no
           WHERE r.car_no=? AND r.status='kiln_in'
             AND c.glaze_code_actual IS NOT NULL AND c.glaze_code_actual<>''
             AND r.glaze_code IS NOT NULL AND r.glaze_code<>c.glaze_code_actual""",
        (car_no,),
    ).fetchone()
    return row is not None


def is_burnable(conn: sqlite3.Connection, car_no: str) -> bool:
    """可烧 = 在窑 且 错釉已处置（未退/未扣）都未拦。"""
    if _has_unresolved_mis(conn, car_no):
        return False
    return is_in_kiln(conn, car_no) and not is_held(conn, car_no)


def burn_state(conn: sqlite3.Connection, car_no: str) -> str:
    """窑车烧成态：active / in_kiln_blocked / returned / held / idle。"""
    car = get_car(conn, car_no)
    if _has_active_mis(conn, car_no) or car.get("load_status") == "returned":
        return "returned"
    if is_held(conn, car_no) or car.get("load_status") == "held":
        return "held"
    if is_in_kiln(conn, car_no):
        return "in_kiln_blocked"
    return "idle"


def describe_burn(conn: sqlite3.Connection, car_no: str) -> dict[str, Any]:
    """前端窑车页引用：错釉红态、可烧、假绿判定（只读汇总）。"""
    car = get_car(conn, car_no)
    return {
        "car_no": car_no,
        "load_status": car.get("load_status"),
        "glaze_code_actual": car.get("glaze_code_actual"),
        "in_kiln": is_in_kiln(conn, car_no),
        "held": is_held(conn, car_no),
        "burnable": is_burnable(conn, car_no),
        "false_green": is_burnable(conn, car_no) and bool(car.get("pressure_ok")),
        "state": burn_state(conn, car_no),
    }


def guard_next_load(conn: sqlite3.Connection, car_no: str) -> dict[str, Any]:
    """错釉未清前禁装下一车（不覆盖 clean_next_stub 的清扫闸）。"""
    if is_held(conn, car_no):
        return {"ok": False, "code": "mis_glaze_held", "message": "错釉影子扣留未升正，禁装下一车"}
    if _has_active_mis(conn, car_no):
        return {"ok": False, "code": "mis_glaze_returned", "message": "整车退回已记账，须清扫后重装"}
    return {"ok": True, "code": "mis_glaze_clear", "message": "无错釉占用"}

def car_hint_0(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #0，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 0, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_1(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #1，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 1, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_2(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #2，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 2, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_3(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #3，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 3, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_4(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #4，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 4, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_5(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #5，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 5, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_6(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #6，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 6, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_7(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #7，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 7, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_8(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #8，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 8, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_9(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #9，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 9, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_10(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #10，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 10, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_11(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #11，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 11, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_12(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #12，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 12, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_13(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #13，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 13, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_14(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #14，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 14, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_15(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #15，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 15, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_16(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #16，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 16, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_17(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #17，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 17, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_18(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #18，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 18, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_19(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #19，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 19, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_20(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #20，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 20, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_21(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #21，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 21, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def sweep_hint_22(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #22，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 22, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def pressure_hint_23(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #23，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 23, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def car_hint_24(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #24，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 24, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def load_hint_25(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """kiln_cars 领域提示 #25，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "kiln_cars", "hint": 25, "ctx_keys": list(base.keys()), "domain": "tileglaze"}
