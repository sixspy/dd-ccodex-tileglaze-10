#!/usr/bin/env python3
"""tileglaze-10 并发双请求脚本：一边整车退车，一边影子扣留。

用法：
    python3 tools/race_tg_f10_return_hold.py --url http://127.0.0.1:13811 \
        --user kiln01 --password kiln01 --run TG-2026-1204-01

判据：两个请求只能有一个 200；另一个必须是 409（车道被占）。
随后读回审计：active_claims==1 且 dual_success==false。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request

PATHS = {
    "return": "/api/mes/mis_glaze/return",
    "hold": "/api/mes/mis_glaze/hold",
}


def post(base: str, path: str, token: str, run_no: str) -> tuple[int, dict]:
    body = json.dumps({"run_no": run_no}).encode()
    req = urllib.request.Request(
        base + path,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def login(base: str, user: str, password: str) -> str:
    body = json.dumps({"username": user, "password": password}).encode()
    req = urllib.request.Request(
        base + "/api/login",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read())["token"]


def get(base: str, path: str, token: str) -> dict:
    req = urllib.request.Request(base + path, headers={"X-Token": token})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read() or b"{}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:13811")
    ap.add_argument("--user", default="kiln01")
    ap.add_argument("--password", default="kiln01")
    ap.add_argument("--run", default="TG-2026-1204-01")
    args = ap.parse_args()

    token = login(args.url, args.user, args.password)
    barrier = threading.Barrier(2)
    out: dict[str, tuple[int, dict]] = {}

    def worker(name: str) -> None:
        barrier.wait(timeout=5)
        out[name] = post(args.url, PATHS[name], token, args.run)

    threads = [threading.Thread(target=worker, args=(n,)) for n in PATHS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    print(json.dumps({k: {"status": v[0], "body": v[1]} for k, v in out.items()}, ensure_ascii=False, indent=2))
    audit = get(args.url, "/api/mes/mis_glaze/audit", token)
    print(json.dumps(audit, ensure_ascii=False, indent=2))

    codes = sorted(v[0] for v in out.values())
    if codes != [200, 409] or audit.get("active_claims") != 1 or audit.get("dual_success") is not False:
        print("RACE FAIL: 两条写路径未互斥", file=sys.stderr)
        return 1
    print("RACE OK: 仅一条写路径留下")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
