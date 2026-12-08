"""tileglaze-10 · 争用失败测：一路退车一路扣留同时成功 = 互斥车道没做成二选一。

两条写路径（整车退回 / 影子扣留）对同一错釉车只能留下一条；
互斥车道服务必须在同一事务内原子占用车道，败者不得写入任何退车账或扣留匣。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.bootstrap.db as db
from backend.mes import glaze_line, kiln_cars, mis_glaze, shadow_hold

RUN = "TG-2026-1204-01"
CAR = "K-08"
SEED = Path(__file__).resolve().parents[1] / "fixtures" / "seed.json"


def _seed_db(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tg.db")
    monkeypatch.setattr(db, "FIXTURES", SEED)
    c = db.bootstrap()
    c.execute("UPDATE kiln_cars SET glaze_code_actual='GZ-Jade-07' WHERE car_no=?", (CAR,))
    c.commit()
    c.close()
    return tmp_path / "tg.db"


def _open(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _run_both(conn_path: Path, fns: dict) -> dict:
    """两线程同起跑，各自独立连接，尽量制造真并发。"""
    barrier = threading.Barrier(len(fns))
    out: dict[str, dict] = {}
    errors: dict[str, str] = {}

    def worker(name, fn):
        c = _open(conn_path)
        try:
            barrier.wait(timeout=5)
            out[name] = fn(c)
            c.commit()
        except mis_glaze.MisGlazeError as e:
            errors[name] = str(e)
        except Exception as e:  # noqa: BLE001 - 记录以便判红
            errors[name] = f"{type(e).__name__}: {e}"
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(n, f)) for n, f in fns.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    return {"ok": out, "errors": errors}


def test_race_return_vs_hold_only_one_wins(tmp_path, monkeypatch):
    path = _seed_db(tmp_path, monkeypatch)
    res = _run_both(
        path,
        {
            "return": lambda c: mis_glaze.return_whole_car(c, RUN, operator="kiln01"),
            "hold": lambda c: mis_glaze.hold_to_shadow(c, RUN, operator="jieban02"),
        },
    )
    assert len(res["ok"]) == 1, f"两路同时成功：{res}"
    assert len(res["errors"]) == 1, f"败者未明确失败：{res}"

    winner = next(iter(res["ok"]))
    c = _open(path)
    try:
        run = glaze_line.get_run_by_no(c, RUN)
        claims = [dict(r) for r in c.execute("SELECT * FROM mis_glaze_claims").fetchall()]
        bins = [dict(r) for r in c.execute("SELECT * FROM shadow_bins WHERE kind='mis_glaze'").fetchall()]
        locks = [dict(r) for r in c.execute("SELECT * FROM mutex_locks").fetchall()]
        rb = c.execute("SELECT * FROM reclaim_batches WHERE run_id=?", (run["id"],)).fetchone()

        assert len(claims) == 1, f"两条写路径同时算数：{claims}"
        assert claims[0]["path"] == winner
        assert len(locks) == 1

        if winner == "return":
            assert run["status"] == "returned"
            assert run["kiln_zone"] is None
            assert bins == []
            assert c.execute("SELECT COUNT(*) FROM stamp_rows WHERE run_id=? AND stamped=1", (run["id"],)).fetchone()[0] == 0
        else:
            assert run["status"] == "kiln_in"
            assert len(bins) == 1 and bins[0]["promoted"] == 0

        assert dict(rb)["status"] == "quarantine"
        car = kiln_cars.describe_burn(c, CAR)
        assert car["burnable"] is False
        assert car["false_green"] is False
    finally:
        c.close()


def test_race_api_exactly_one_2xx(tmp_path, monkeypatch):
    _seed_db(tmp_path, monkeypatch)
    import app as app_module

    monkeypatch.setattr(app_module, "_conn", None)
    client = TestClient(app_module.app)
    tok = client.post("/api/login", json={"username": "kiln01", "password": "kiln01"}).json()["token"]
    h = {"X-Token": tok}

    codes: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def hit(name, url):
        barrier.wait(timeout=5)
        codes[name] = client.post(url, json={"run_no": RUN}, headers=h).status_code

    t1 = threading.Thread(target=hit, args=("return", "/api/mes/mis_glaze/return"))
    t2 = threading.Thread(target=hit, args=("hold", "/api/mes/mis_glaze/hold"))
    for t in (t1, t2):
        t.start()
    for t in (t1, t2):
        t.join(timeout=15)

    assert sorted(codes.values()) == [200, 409], f"双请求结果异常：{codes}"

    audit = client.get("/api/mes/mis_glaze/audit", headers=h).json()
    assert audit["dual_success"] is False
    assert audit["active_claims"] == 1


def test_race_promote_after_lost_hold_is_rejected(tmp_path, monkeypatch):
    """退车已赢后再拿扣留匣升正：不得两头都算数。"""
    path = _seed_db(tmp_path, monkeypatch)
    c = _open(path)
    try:
        mis_glaze.return_whole_car(c, RUN, operator="kiln01")
        with pytest.raises(mis_glaze.MisGlazeError):
            mis_glaze.hold_to_shadow(c, RUN, operator="kiln01")
        assert shadow_hold.list_bins(c, kind="mis_glaze") == []
        assert glaze_line.get_run_by_no(c, RUN)["status"] == "returned"
    finally:
        c.close()
