#!/usr/bin/env python3
"""Adapter for boxpack-harness internal solvers (constrained_ep & block_search).

Reads a trusted Spec JSON and produces a Candidate JSON v2 file strictly using
paper Section 3.1.2 orientation numbering r in {1..6}.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

ENGINE_ROOT = Path(__file__).resolve().parents[1]
BOXPACK_DIR = Path(
    os.environ.get(
        "CO_ORX_BOXPACK_DIR",
        str(Path.home() / "co-side-refs" / "boxpack-harness"),
    )
)
for _p in (ENGINE_ROOT / "verifier", ENGINE_ROOT / "adapters", BOXPACK_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from exact_verifier import dims_to_r, verify_candidate
from src import block_search, constrained_ep, pack_lib


def expand_spec_items(spec: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for name, c in spec["catalog"].items():
        dims = tuple(int(v) for v in c["dims"])
        weight = int(c["weight"])
        kind = c["kind"]
        for i in range(int(c["qty"])):
            items.append({
                "serial": f"{name}-{i:03d}",
                "name": name,
                "dims": dims,
                "weight": weight,
                "kind": kind,
            })
    return items


def build_truck_types(spec: dict[str, Any]) -> dict[str, pack_lib.TruckType]:
    out = {}
    for tname, t in spec["trucks"].items():
        dims = tuple(int(v) for v in t["dims"])
        cap = int(t["cap_weight"])
        cost = int(Fraction(str(t.get("base_fee", t.get("cost", 0)))))
        out[tname] = pack_lib.TruckType(tname, dims, cap, cost)
    return out


def fleet_legacy_to_v2(fleet_legacy: list[dict[str, Any]], spec: dict[str, Any]) -> dict[str, Any]:
    out_fleet = []
    for tid, tr in enumerate(fleet_legacy, 1):
        boxes_v2 = []
        for b in tr["boxes"]:
            src = tuple(int(v) for v in spec["catalog"][b["name"]]["dims"])
            r = dims_to_r(src, (int(b["l"]), int(b["w"]), int(b["h"])))
            if r is None:
                raise ValueError(f"Cannot map rotated dims for {b}")
            boxes_v2.append({
                "serial": b["serial"],
                "x": int(b["x"]),
                "y": int(b["y"]),
                "z": int(b["z"]),
                "r": r,
            })
        out_fleet.append({
            "truck_id": tid,
            "truck_type": tr["truck_type"],
            "boxes": boxes_v2,
        })
    return {"v": 2, "coordinate_system": "internal", "fleet": out_fleet}


def sort_items(items: list[dict[str, Any]], order: str) -> list[dict[str, Any]]:
    kind_prio = {"oriented": 0, "standard": 1, "fragile": 2}
    if order == "volume_desc":
        return sorted(items, key=lambda x: (kind_prio.get(x["kind"], 1), -(x["dims"][0] * x["dims"][1] * x["dims"][2]), -x["weight"], x["serial"]))
    if order == "weight_desc":
        return sorted(items, key=lambda x: (kind_prio.get(x["kind"], 1), -x["weight"], -(x["dims"][0] * x["dims"][1]), x["serial"]))
    return list(items)


def solve_spec(spec: dict[str, Any], method: str = "constrained_ep", order: str = "volume_desc") -> dict[str, Any]:
    items = sort_items(expand_spec_items(spec), order)
    ttypes = build_truck_types(spec)
    level = int(spec.get("level", 4))
    params = spec.get("params", {})
    alpha = float(Fraction(str(params.get("alpha", "0.8"))))
    max_p = float(Fraction(str(params.get("pressure", "500"))))
    delta = int(Fraction(str(params.get("delta", "3"))))
    clr_level = int(spec.get("clearance_from_level", 4))
    eff_delta = delta if level >= clr_level else 0

    # Try truck combinations (prefer largest volume first, then mixed combinations)
    sorted_t = sorted(ttypes.values(), key=lambda t: -(t.dims[0] * t.dims[1] * t.dims[2]))
    best_cand = None
    best_key = None

    # Candidate fleets to try:
    # 1) homogeneous large trucks (up to 6)
    # 2) mixed fleets (1..3 large + 1..4 small) if multiple truck types exist
    fleet_plans: list[list[pack_lib.TruckType]] = []
    if len(sorted_t) == 1:
        mc = spec["trucks"][sorted_t[0].name].get("max_count") or 8
        fleet_plans.append([sorted_t[0]] * int(mc))
    else:
        big, small = sorted_t[0], sorted_t[-1]
        fleet_plans.append([big] * 4)
        fleet_plans.append([big] * 1 + [small] * 4)
        fleet_plans.append([small] * 6)
        fleet_plans.append([big] * 2 + [small] * 2)

    for plan in fleet_plans:
        if method == "block_search":
            # pack_blocks requires equal-height fleet
            if len({t.dims[2] for t in plan}) != 1:
                continue
            res = block_search.pack_blocks(
                items, plan, capped=True, order="area", axis="yx", rotation="original",
                max_pressure=max_p, clearance=eff_delta, support_ratio=alpha
            )
            fleet_leg, rest = res[0], res[1]
        else:
            fleet_leg, rest = constrained_ep.pack_fixed_fleet(
                items, plan, level=level, ep_cap=1500, support_ratio=alpha,
                clearance=eff_delta, max_pressure=max_p
            )
        if rest:
            continue
        cand = fleet_legacy_to_v2(fleet_leg, spec)
        # Quick objective rank (internal heuristic selection; final judgment is still external verifier)
        ver = verify_candidate(cand, spec)
        if ver["ok"]:
            obj = ver["objectives"]
            key = (obj["N"], Fraction(obj["C_exact"]))
            if best_key is None or key < best_key:
                best_key = key
                best_cand = cand

    if best_cand is None:
        # Return last attempt even if incomplete/infeasible so external verifier reports structured witness
        fleet_leg, _ = constrained_ep.pack_fixed_fleet(
            items, fleet_plans[0], level=level, ep_cap=1500, support_ratio=alpha,
            clearance=eff_delta, max_pressure=max_p
        )
        best_cand = fleet_legacy_to_v2(fleet_leg, spec)
    return best_cand


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--method", choices=["constrained_ep", "block_search"], default="constrained_ep")
    ap.add_argument("--order", choices=["original", "volume_desc", "weight_desc"], default="volume_desc")
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    cand = solve_spec(spec, method=args.method, order=args.order)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(cand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
