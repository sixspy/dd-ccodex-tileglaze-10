"""tileglaze-10 · 甲写法红测：整车退回 + 合格作废 同事务；正式在窑行零增。

题面：批次 TG-2026-1204-01 釉号与窑车 K-08 车上实际釉不一致。
甲路径只允许整车退回；退回与合格作废必须落同一数据库事务，
退不干净（同车尚有在制批次、作废戳写失败）则整体失败，
不得把错釉车继续留成「在窑可烧」。
"""
from __future__ import annotations

from pathlib import Path

import pytest

import backend.bootstrap.db as db
from backend.mes import glaze_line, kiln_cars, mis_glaze, shadow_hold

RUN = "TG-2026-1204-01"
CAR = "K-08"
SEED = Path(__file__).resolve().parents[1] / "fixtures" / "seed.json"


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tg.db")
    monkeypatch.setattr(db, "FIXTURES", SEED)
    c = db.bootstrap()
    # 题面场景：车上实际釉与批次申报釉号不一致
    c.execute("UPDATE kiln_cars SET glaze_code_actual='GZ-Jade-07' WHERE car_no=?", (CAR,))
    c.commit()
    yield c
    c.close()


def _stamp(conn, run_id):
    row = conn.execute(
        "SELECT * FROM stamp_rows WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,)
    ).fetchone()
    return dict(row) if row else None


def _reclaim(conn, run_id):
    row = conn.execute(
        "SELECT * FROM reclaim_batches WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,)
    ).fetchone()
    return dict(row) if row else None


def test_jia_repro_mis_glaze_car_still_in_kiln(conn):
    """复现：错釉车既没有整车退回，也没有被扣留，仍留在窑里。"""
    st = mis_glaze.describe(conn, RUN)
    assert st["found"] is True
    assert st["mis_glaze"] is True
    assert st["returned"] is False
    assert st["held"] is False

    car = kiln_cars.describe_burn(conn, CAR)
    assert car["in_kiln"] is True
    # 错釉车不得显示成可烧假绿
    assert car["burnable"] is False
    assert car["false_green"] is False


def test_jia_whole_car_return_is_atomic_and_clears_kiln(conn):
    run_before = glaze_line.get_run_by_no(conn, RUN)
    assert run_before["status"] == "kiln_in"

    res = mis_glaze.return_whole_car(conn, RUN, operator="kiln01")
    assert res["path"] == "return"
    assert res["committed"] is True

    run = glaze_line.get_run_by_no(conn, RUN)
    assert run["status"] == "returned"
    assert run["kiln_zone"] is None

    car = kiln_cars.describe_burn(conn, CAR)
    assert car["state"] == "returned"
    assert car["in_kiln"] is False
    assert car["burnable"] is False

    # 合格作废：同一事务内清掉窑后双戳
    stamp = _stamp(conn, run_before["id"])
    assert stamp is not None
    assert stamp["stamped"] == 0

    # 正式在窑行零增：窑内批次归零，且没有新增扣留匣冒充另一条路径
    assert conn.execute(
        "SELECT COUNT(*) FROM glaze_runs WHERE status='kiln_in'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM shadow_bins WHERE kind='mis_glaze'"
    ).fetchone()[0] == 0

    # 回收釉隔离，不把错釉倒回好桶
    rb = _reclaim(conn, run_before["id"])
    assert rb is not None
    assert rb["status"] == "quarantine"
    assert rb["aligned"] == 0

    # 喷釉位不改枪
    booth = conn.execute(
        "SELECT * FROM spray_booths WHERE booth_code='SP-02'"
    ).fetchone()
    assert dict(booth)["gun_centered"] == 1


def test_jia_failed_void_rolls_back_and_never_false_green(conn, monkeypatch):
    """作废戳写失败 → 整车退回整体失败，不留半退，更不得假绿。"""
    before = glaze_line.get_run_by_no(conn, RUN)

    def boom(_conn, _run_id):
        raise mis_glaze.MisGlazeError("合格作废戳写入失败")

    monkeypatch.setattr(mis_glaze, "_void_qualified", boom)
    with pytest.raises(mis_glaze.MisGlazeError):
        mis_glaze.return_whole_car(conn, RUN, operator="kiln01")

    run = glaze_line.get_run_by_no(conn, RUN)
    assert run["status"] == before["status"]
    assert run["kiln_zone"] == before["kiln_zone"]

    stamp = _stamp(conn, before["id"])
    assert stamp["stamped"] == 1  # 未半作废

    assert conn.execute("SELECT COUNT(*) FROM mis_glaze_claims").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM shadow_bins WHERE kind='mis_glaze'"
    ).fetchone()[0] == 0

    car = kiln_cars.describe_burn(conn, CAR)
    # 车仍在窑不等于「可烧」；错釉必须显红
    assert car["false_green"] is False
    assert car["burnable"] is False


def test_jia_refuses_dirty_car_return(conn):
    """退不干净：同车尚有在制批次时整车退回必须失败且零写入。"""
    glaze_line.create_run(
        conn,
        run_no="TG-2026-1204-01B",
        car_no=CAR,
        glaze_code="GZ-Jade-07",
        status="spraying",
    )
    with pytest.raises(mis_glaze.MisGlazeError):
        mis_glaze.return_whole_car(conn, RUN, operator="kiln01")

    run = glaze_line.get_run_by_no(conn, RUN)
    assert run["status"] == "kiln_in"
    assert conn.execute("SELECT COUNT(*) FROM mis_glaze_claims").fetchone()[0] == 0
    assert shadow_hold.describe_mis_glaze(conn, RUN)["held"] is False
