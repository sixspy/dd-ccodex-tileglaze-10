"""错釉须整车退回或影子扣留择一（tileglaze / mis_glaze_stub → mis_glaze 服务）。"""
from __future__ import annotations

from typing import Any

CUT = "错釉须整车退回或影子扣留择一"


def status() -> dict[str, Any]:
    return {
        "stub": False,
        "cut": CUT,
        "implemented": True,
        "module": "mis_glaze_stub",
        "service": "backend.mes.mis_glaze",
        "paths": ["return", "hold"],
        "note": "两写路径由 mutex_lane 车道互斥，只允许留下一条。",
    }


def attempt(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """空桩不再承载正式落库；正式写路径见 mis_glaze/return 与 mis_glaze/hold。"""
    raise NotImplementedError(
        f"已由 backend.mes.mis_glaze 接管：{CUT}；请调用 /api/mes/mis_glaze/return 或 /hold"
    )


def describe() -> str:
    return (
        "错釉处置已接通：甲=整车退回+合格作废（同事务），乙=影子扣留匣升正前不动；"
        "mutex_lane 保证退车账与扣留匣不能同时算数。"
    )
