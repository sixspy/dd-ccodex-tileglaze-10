"""tileglaze-10 · 乙写法红测：错釉只收进影子扣留匣；窑栏升正前不动。

题面：乙路径先把错釉砖收进影子扣留匣（promoted=0），
在窑栏（glaze_runs.status / kiln_zone）升正前不做任何正式变更；
扣留条件齐了才原子升正为整批扣留。
"""
from __future__ import annotations

from pathlib import Path

import pytest

import backend.bootstrap.db as db
from backend.mes import glaze_line, kiln_cars, mis_glaze, reclaim, shadow_hold

RUN = "TG-2026-1204-01"
CAR = "K-08"
SEED = Path(__file__).resolve().parents[1] / "fixtures" / "seed.json"


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tg.db")
    monkeypatch.setattr(db, "FIXTURES", SEED)
    c = db.bootstrap()
    c.execute("UPDATE kiln_cars SET glaze_code_actual='GZ-Jade-07' WHERE car_no=?", (CAR,))
    c.commit()
    yield c
    c.close()


def test_yi_hold_lands_in_shadow_without_touching_kiln(conn):
    run_before = glaze_line.get_run_by_no(conn, RUN)
    car_before = kiln_cars.get_car(conn, CAR)

    res = mis_glaze.hold_to_shadow(conn, RUN, operator="kiln01")
    assert res["path"] == "hold"
    assert res["promoted"] is False

    bins = shadow_hold.list_bins(conn, kind="mis_glaze")
    assert len(bins) == 1
    assert bins[0]["promoted"] == 0
    assert bins[0]["payload_obj"]["run_no"] == RUN
    assert bins[0]["payload_obj"]["path"] == "hold"

    # 窑栏升正前不动：批次与窑车正式态保持原样
    run = glaze_line.get_run_by_no(conn, RUN)
    assert run["status"] == run_before["status"] == "kiln_in"
    assert run["kiln_zone"] == run_before["kiln_zone"]
    car = kiln_cars.describe_burn(conn, CAR)
    assert car["load_status"] == car_before["load_status"]
    assert car["in_kiln"] is True

    # 但影子扣留已生效：不能显示成仍可烧假绿
    assert car["burnable"] is False
    assert car["false_green"] is False
    st = mis_glaze.describe(conn, RUN)
    assert st["held"] is True
    assert st["returned"] is False


def test_yi_promote_is_atomic_only_when_conditions_met(conn):
    mis_glaze.hold_to_shadow(conn, RUN, operator="kiln01")

    # 条件未齐：扣留匣 incomplete → 升正必须拒绝且零变更
    with pytest.raises(mis_glaze.MisGlazeError):
        mis_glaze.promote_hold(conn, RUN, operator="kiln01")
    bins = shadow_hold.list_bins(conn, kind="mis_glaze")
    assert bins[0]["promoted"] == 0
    assert glaze_line.get_run_by_no(conn, RUN)["status"] == "kiln_in"

    # 条件齐：影子扣留 + 色差样回调 + 回收釉隔离 → 原子升正
    mis_glaze.mark_hold_conditions(conn, RUN, delta_returned=True, reclaim_quarantined=True)
    res = mis_glaze.promote_hold(conn, RUN, operator="kiln01")
    assert res["promoted"] is True

    bins = shadow_hold.list_bins(conn, kind="mis_glaze")
    assert bins[0]["promoted"] == 1

    run = glaze_line.get_run_by_no(conn, RUN)
    assert run["status"] == "qc_hold"
    assert run["kiln_zone"] is None

    car = kiln_cars.describe_burn(conn, CAR)
    assert car["state"] == "held"
    assert car["in_kiln"] is False
    assert car["burnable"] is False

    # 乙路径不得顺手写退车账
    assert conn.execute(
        "SELECT COUNT(*) FROM mis_glaze_claims WHERE path='return'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM mis_glaze_claims WHERE path='hold' AND promoted=1"
    ).fetchone()[0] == 1

    rb = conn.execute(
        "SELECT * FROM reclaim_batches WHERE run_id=?", (run["id"],)
    ).fetchone()
    assert dict(rb)["status"] == "quarantine"


def test_yi_promote_failure_rolls_back_entirely(conn, monkeypatch):
    mis_glaze.hold_to_shadow(conn, RUN, operator="kiln01")
    mis_glaze.mark_hold_conditions(conn, RUN, delta_returned=True, reclaim_quarantined=True)

    def boom(_conn, _run_id):
        raise mis_glaze.MisGlazeError("窑栏升正写入失败")

    monkeypatch.setattr(mis_glaze, "_promote_kiln_row", boom)
    with pytest.raises(mis_glaze.MisGlazeError):
        mis_glaze.promote_hold(conn, RUN, operator="kiln01")

    bins = shadow_hold.list_bins(conn, kind="mis_glaze")
    assert bins[0]["promoted"] == 0
    assert glaze_line.get_run_by_no(conn, RUN)["status"] == "kiln_in"


def test_yi_seeds_demo_bin_does_not_count_as_hold(conn):
    """演示影子匣（demo_shadow）不能冒充错釉扣留。"""
    shadow_hold.seed_demo_bin(conn, RUN)
    st = mis_glaze.describe(conn, RUN)
    assert st["held"] is False
    assert kiln_cars.describe_burn(conn, CAR)["false_green"] is False
