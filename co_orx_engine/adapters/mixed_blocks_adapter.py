#!/usr/bin/env python3
"""5th OR Solver Plugin: Heterogeneous Mixed-Fleet Block Search (`internal_mixed_blocks`).

Wraps `boxpack-harness/src/mixed_blocks.py` and `src/block_search.py` to solve
mixed-height heterogeneous vehicle fleets (e.g. 车型1 H=220 + 车型2 H=250) under
exact L0-L4 constraints (`chain_area_v1`) while optimizing fleet cost C or truck
count N.

Complements `internal_block_search` (which strictly requires equal-height fleets
and always optimizes N first) and `packingsolver_boxstacks_highs` (C++ solver).

Deterministic I/O contract:
  - Reads spec JSON from `--spec` or `$CO_ORX_SPEC`
  - Writes Candidate JSON v2 to `--out` or `$CO_ORX_CANDIDATE_OUT`
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
import time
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

from exact_verifier import KIND_MAP, verify_candidate
from internal_solver_adapter import (
    build_truck_types,
    expand_spec_items,
    fleet_legacy_to_v2,
)
from src import block_search, mixed_blocks, pack_lib

ORIGINAL_CATALOG_SIGNATURE = {
    "G1": ((60, 40, 30), "standard", 12),
    "G2": ((50, 35, 25), "standard", 8),
    "G3": ((70, 50, 40), "fragile", 15),
    "G4": ((80, 60, 50), "oriented", 25),
    "G5": ((40, 40, 60), "oriented", 18),
}


def is_original_catalog_compatible(spec: dict[str, Any]) -> bool:
    for name, c in spec.get("catalog", {}).items():
        if name not in ORIGINAL_CATALOG_SIGNATURE:
            return False
        sig = (tuple(int(v) for v in c["dims"]), KIND_MAP.get(c["kind"], c["kind"]), int(c["weight"]))
        if sig != ORIGINAL_CATALOG_SIGNATURE[name]:
            return False
    return True


def _run_mixed_sequence(
    items: list[dict[str, Any]],
    plan: list[pack_lib.TruckType],
    *,
    max_pressure: float,
    clearance: int,
    support_ratio: float,
    order: str = "area",
    axis: str = "yx",
    rotation: str = "original",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute sequential single-truck block reconstruction across a mixed fleet.

    Uses upstream `mixed_blocks.pack_mixed_blocks` directly when parameters match
    its built-in defaults (pressure=500, clearance=3, support_ratio<=0.8 where
    full-support blocks achieve 1.0), and forwards custom `(max_pressure,
    clearance, support_ratio)` cleanly via the exact same sequential per-truck
    `block_search.pack_blocks` stage loop otherwise.
    """
    if max_pressure == 500.0 and clearance == 3:
        fleet, rest, _stats = mixed_blocks.pack_mixed_blocks(
            items, plan, capped=True, order=order, axis=axis, rotation=rotation
        )
        return fleet, rest

    remaining = list(items)
    fleet: list[dict[str, Any]] = []
    for tspec in plan:
        if not remaining:
            break
        loaded, remaining, _stats = block_search.pack_blocks(
            remaining,
            [tspec],
            capped=True,
            order=order,
            axis=axis,
            rotation=rotation,
            max_pressure=max_pressure,
            clearance=clearance,
            support_ratio=support_ratio,
        )
        fleet.extend(loaded)
    return fleet, remaining


def _enumerate_fleet_plans(
    spec: dict[str, Any],
    ttypes: dict[str, pack_lib.TruckType],
    eff_delta: int,
    objective: str,
) -> list[tuple[Fraction, list[pack_lib.TruckType]]]:
    """Generate capacity-feasible homogeneous and mixed truck sequences ordered by objective."""
    total_vol = sum(
        math.prod(int(v) for v in c["dims"]) * int(c["qty"])
        for c in spec["catalog"].values()
    )
    total_weight = sum(int(c["weight"]) * int(c["qty"]) for c in spec["catalog"].values())

    tnames = sorted(ttypes.keys())
    vols = {
        n: ttypes[n].dims[0] * ttypes[n].dims[1] * max(1, ttypes[n].dims[2] - eff_delta)
        for n in tnames
    }
    caps = {n: int(ttypes[n].cap_weight) for n in tnames}
    base_fees = {
        n: Fraction(str(spec["trucks"][n].get("base_fee", spec["trucks"][n].get("cost", 0))))
        for n in tnames
    }
    weight_fees = {
        n: Fraction(str(spec["trucks"][n].get("weight_fee", 0)))
        for n in tnames
    }
    max_counts = {
        n: int(spec["trucks"][n]["max_count"])
        if spec["trucks"][n].get("max_count") is not None
        else 6
        for n in tnames
    }

    min_vol = min(vols.values())
    min_cap = min(caps.values())
    max_trucks = min(6, max(2, math.ceil(total_vol / max(1, min_vol)) + 1, math.ceil(total_weight / max(1, min_cap)) + 1))

    scored_plans: list[tuple[tuple[Any, ...], Fraction, list[str]]] = []
    seen_seqs: set[tuple[str, ...]] = set()

    # Enumerate combinations (multisets) up to max_trucks
    for n_tr in range(1, max_trucks + 1):
        for combo in itertools.combinations_with_replacement(tnames, n_tr):
            # Enforce max_count per truck type
            if any(combo.count(tn) > max_counts[tn] for tn in tnames):
                continue
            sum_vol = sum(vols[tn] for tn in combo)
            sum_cap = sum(caps[tn] for tn in combo)
            if sum_vol < total_vol or sum_cap < total_weight:
                continue

            # Valid lower bound on exact cost for this truck multiset
            fixed_cost = sum((base_fees[tn] for tn in combo), Fraction(0))
            rem_w = total_weight
            var_cost = Fraction(0)
            for tn in sorted(combo, key=lambda x: weight_fees[x]):
                take = min(rem_w, caps[tn])
                var_cost += weight_fees[tn] * take
                rem_w -= take
            est_cost = fixed_cost + var_cost

            orderings = [
                tuple(sorted(combo, key=lambda x: (weight_fees[x], -vols[x], x))),
                tuple(sorted(combo, key=lambda x: (-vols[x], weight_fees[x], x))),
                tuple(sorted(combo, key=lambda x: (vols[x], weight_fees[x], x))),
            ]
            for seq in orderings:
                if seq in seen_seqs:
                    continue
                seen_seqs.add(seq)
                if objective == "cost_first":
                    score = (est_cost, len(seq), -sum_vol, seq)
                else:
                    score = (len(seq), est_cost, -sum_vol, seq)
                scored_plans.append((score, est_cost, list(seq)))

    scored_plans.sort(key=lambda item: item[0])
    return [(est_c, [ttypes[n] for n in seq]) for _, est_c, seq in scored_plans[:12]]


def solve_mixed_blocks(
    spec: dict[str, Any],
    *,
    objective: str = "cost_first",
    time_limit: float = 5.0,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    items = expand_spec_items(spec)
    ttypes = build_truck_types(spec)
    level = int(spec.get("level", 4))
    params = spec.get("params", {})
    alpha = float(Fraction(str(params.get("alpha", "0.8"))))
    max_p = float(Fraction(str(params.get("pressure", "500"))))
    delta = int(Fraction(str(params.get("delta", "3"))))
    clr_level = int(spec.get("clearance_from_level", 4))
    eff_delta = delta if level >= clr_level else 0

    if not is_original_catalog_compatible(spec):
        return {"v": 2, "coordinate_system": "internal", "fleet": []}

    plans = _enumerate_fleet_plans(spec, ttypes, eff_delta, objective)
    best_cand: dict[str, Any] | None = None
    best_key: tuple[Any, ...] | None = None

    for idx, (est_cost, plan) in enumerate(plans):
        # Exact branch-and-bound pruning when incumbent already dominates LB of remaining plans
        if best_key is not None:
            if objective == "cost_first":
                if (est_cost, len(plan)) >= best_key:
                    break
            else:
                if (len(plan), est_cost) >= best_key:
                    break
        if idx > 0 and (time.perf_counter() - t0) >= time_limit:
            break
        for order_k, axis_k in (("area", "yx"), ("volume", "xy")):
            if idx > 0 and (time.perf_counter() - t0) >= time_limit:
                break
            try:
                fleet_leg, rest = _run_mixed_sequence(
                    items,
                    plan,
                    max_pressure=max_p,
                    clearance=eff_delta,
                    support_ratio=alpha,
                    order=order_k,
                    axis=axis_k,
                    rotation="original",
                )
            except (ValueError, AssertionError):
                continue
            if rest:
                continue

            cand = fleet_legacy_to_v2(fleet_leg, spec)
            # Internal ranking only; final acceptance is strictly external verifier
            ver = verify_candidate(cand, spec)
            if not ver["ok"]:
                continue
            obj = ver["objectives"]
            c_exact = Fraction(obj["C_exact"])
            n_val = int(obj["N"])
            key = (c_exact, n_val) if objective == "cost_first" else (n_val, c_exact)
            if best_key is None or key < best_key:
                best_key = key
                best_cand = cand
            break

    if best_cand is None:
        return {"v": 2, "coordinate_system": "internal", "fleet": []}
    return best_cand


def main() -> int:
    ap = argparse.ArgumentParser(description="Heterogeneous mixed-fleet block search solver plugin")
    ap.add_argument("--spec", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--objective", choices=["cost_first", "trucks_first"], default="cost_first")
    ap.add_argument("--time-limit", type=float, default=5.0)
    args = ap.parse_args()

    spec_path = args.spec or (Path(os.environ["CO_ORX_SPEC"]) if "CO_ORX_SPEC" in os.environ else None)
    out_path = args.out or (Path(os.environ["CO_ORX_CANDIDATE_OUT"]) if "CO_ORX_CANDIDATE_OUT" in os.environ else None)
    if spec_path is None or out_path is None:
        ap.error("Provide --spec/--out or set CO_ORX_SPEC/CO_ORX_CANDIDATE_OUT")

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    cand = solve_mixed_blocks(spec, objective=args.objective, time_limit=args.time_limit)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(cand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
