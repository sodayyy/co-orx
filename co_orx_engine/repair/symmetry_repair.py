"""Lean-certified spatial symmetry & equal-footprint vertical column-swap zero-repack repair.

Backed by the 5 Lean 4 invariance theorems in `co_orx_engine/formal/SymmetryChallenge.lean`
and `SymmetrySolution.lean` (verified via `orx lean compare` KernelAudit):
  - X-axis reflection `x' = L - (x + l)` preserves bounds, separation, exact contact overlap
    length (hence support ratio alpha and `chain_area_v1` pressure shares), and C8 oriented CoG.
  - Uniform `(dx, dy)` translation / pairwise swap of XY-isolated equal-footprint vertical columns
    preserves all L0-L4 physical invariants with zero 3D repacking.

Handles paper parameters:
  - rho: longitudinal axle / CoG balance (`|x_bar - L/2| / (L/2) <= rho`)
  - kappa: 2-stop rear-door (+X) LIFO unloading order (no Stop-2 box blocking Stop-1 along +X)
"""
from __future__ import annotations

import copy
import sys
import time
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from typing import Any

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT / "verifier") not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT / "verifier"))

from exact_verifier import rotated_dims, verify_candidate  # noqa: E402


def compute_truck_cog_x(tr: dict[str, Any], spec: dict[str, Any]) -> tuple[Fraction, Fraction, Fraction]:
    """Exact longitudinal CoG x_bar, midpoint L/2, and relative imbalance |x_bar - L/2| / (L/2)."""
    L = Fraction(spec["trucks"][tr["truck_type"]]["dims"][0])
    total_w = Fraction(0)
    moment_x = Fraction(0)
    for b in tr["boxes"]:
        name = b["serial"].split("-")[0]
        c = spec["catalog"][name]
        l, _, _ = rotated_dims(tuple(c["dims"]), b["r"])
        w = Fraction(c["weight"])
        cx = Fraction(b["x"]) + Fraction(l, 2)
        total_w += w
        moment_x += w * cx
    x_bar = moment_x / total_w
    mid = L / 2
    rel_imbalance = abs(x_bar - mid) / mid
    return x_bar, mid, rel_imbalance


def check_rho_cog_balance(
    cand: dict[str, Any], spec: dict[str, Any], rho: Fraction
) -> tuple[bool, list[dict[str, Any]]]:
    witnesses: list[dict[str, Any]] = []
    for tr in cand["fleet"]:
        x_bar, mid, imb = compute_truck_cog_x(tr, spec)
        if imb > rho:
            witnesses.append(
                {
                    "truck_id": tr["truck_id"],
                    "rule": "RHO_COG_BALANCE",
                    "actual": float(imb),
                    "op": "<=",
                    "limit": float(rho),
                    "x_bar_cm": float(x_bar),
                    "mid_cm": float(mid),
                }
            )
    return len(witnesses) == 0, witnesses


def check_kappa_lifo_rear_door(
    cand: dict[str, Any],
    spec: dict[str, Any],
    stop1_names: set[str],
    stop2_names: set[str],
) -> tuple[bool, list[dict[str, Any]]]:
    """2-stop LIFO rear-door rule (door at x = L; Stop-1 unloads first)."""
    witnesses: list[dict[str, Any]] = []
    for tr in cand["fleet"]:
        stop1, stop2 = [], []
        for b in tr["boxes"]:
            name = b["serial"].split("-")[0]
            l, w, h = rotated_dims(tuple(spec["catalog"][name]["dims"]), b["r"])
            rec = {
                "serial": b["serial"],
                "name": name,
                "x": b["x"],
                "y": b["y"],
                "z": b["z"],
                "l": l,
                "w": w,
                "h": h,
            }
            if name in stop1_names:
                stop1.append(rec)
            elif name in stop2_names:
                stop2.append(rec)
        blocked_pairs = 0
        for b1 in stop1:
            for b2 in stop2:
                if b2["x"] >= b1["x"] + b1["l"]:
                    y_ov = b1["y"] < b2["y"] + b2["w"] and b2["y"] < b1["y"] + b1["w"]
                    z_ov = b1["z"] < b2["z"] + b2["h"] and b2["z"] < b1["z"] + b1["h"]
                    if y_ov and z_ov:
                        blocked_pairs += 1
        if blocked_pairs > 0:
            witnesses.append(
                {
                    "truck_id": tr["truck_id"],
                    "rule": "KAPPA_LIFO_BLOCKED",
                    "actual": blocked_pairs,
                    "op": "==",
                    "limit": 0,
                }
            )
    return len(witnesses) == 0, witnesses


def extract_xy_columns(tr: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Connected components in the XY overlap graph -> floor-isolated vertical columns."""
    boxes = tr["boxes"]
    n = len(boxes)
    rects = []
    for b in boxes:
        name = b["serial"].split("-")[0]
        l, w, h = rotated_dims(tuple(spec["catalog"][name]["dims"]), b["r"])
        rects.append(
            (b["x"], b["y"], b["x"] + l, b["y"] + w, l, w, h, spec["catalog"][name]["weight"], name)
        )

    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        x1, y1, x2, y2 = rects[i][:4]
        for j in range(i + 1, n):
            a1, b1, a2, b2 = rects[j][:4]
            if x1 < a2 and a1 < x2 and y1 < b2 and b1 < y2:
                ra, rb = find(i), find(j)
                if ra != rb:
                    parent[ra] = rb

    comps: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        comps[find(i)].append(i)

    cols = []
    for idxs in comps.values():
        x0 = min(rects[i][0] for i in idxs)
        y0 = min(rects[i][1] for i in idxs)
        x1 = max(rects[i][2] for i in idxs)
        y1 = max(rects[i][3] for i in idxs)
        cols.append(
            {
                "indices": idxs,
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "lx": x1 - x0,
                "ly": y1 - y0,
                "weight": sum(rects[i][7] for i in idxs),
                "names": {rects[i][8] for i in idxs},
            }
        )
    return cols


def swap_columns_in_place(tr: dict[str, Any], c1: dict[str, Any], c2: dict[str, Any]) -> None:
    dx1, dy1 = c2["x0"] - c1["x0"], c2["y0"] - c1["y0"]
    dx2, dy2 = c1["x0"] - c2["x0"], c1["y0"] - c2["y0"]
    for idx in c1["indices"]:
        tr["boxes"][idx]["x"] += dx1
        tr["boxes"][idx]["y"] += dy1
    for idx in c2["indices"]:
        tr["boxes"][idx]["x"] += dx2
        tr["boxes"][idx]["y"] += dy2
    c1["x0"], c2["x0"] = c2["x0"], c1["x0"]
    c1["y0"], c2["y0"] = c2["y0"], c1["y0"]
    c1["x1"], c2["x1"] = c2["x1"], c1["x1"]
    c1["y1"], c2["y1"] = c2["y1"], c1["y1"]


def reflect_truck_x(tr: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    L = int(spec["trucks"][tr["truck_type"]]["dims"][0])
    out = copy.deepcopy(tr)
    for b in out["boxes"]:
        name = b["serial"].split("-")[0]
        l, _, _ = rotated_dims(tuple(spec["catalog"][name]["dims"]), b["r"])
        b["x"] = L - (b["x"] + l)
    return out


def repair_rho_via_column_swaps(
    cand: dict[str, Any], spec: dict[str, Any], rho: Fraction
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    t0 = time.perf_counter()
    repaired = copy.deepcopy(cand)
    stats: dict[str, Any] = {"cols_per_truck": [], "swaps_per_truck": [], "shifts_per_truck": []}

    for tr in repaired["fleet"]:
        L = int(spec["trucks"][tr["truck_type"]]["dims"][0])
        cols = extract_xy_columns(tr, spec)
        stats["cols_per_truck"].append(len(cols))

        min_x = min(c["x0"] for c in cols)
        max_x = max(c["x1"] for c in cols)
        xb, mid, imb = compute_truck_cog_x(tr, spec)
        dx = max(-min_x, min(L - max_x, round(float(mid - xb))))
        if dx != 0:
            for b in tr["boxes"]:
                b["x"] += dx
            for c in cols:
                c["x0"] += dx
                c["x1"] += dx
        stats["shifts_per_truck"].append(dx)

        by_fp: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
        for c in cols:
            by_fp[(c["lx"], c["ly"])].append(c)

        swaps = 0
        xb, mid, imb = compute_truck_cog_x(tr, spec)
        while imb > rho and swaps < 60:
            best_pair = None
            best_new_imb = imb
            for group in by_fp.values():
                if len(group) < 2:
                    continue
                for i in range(len(group)):
                    for j in range(i + 1, len(group)):
                        c1, c2 = group[i], group[j]
                        if c1["weight"] == c2["weight"] or c1["x0"] == c2["x0"]:
                            continue
                        swap_columns_in_place(tr, c1, c2)
                        _, _, new_imb = compute_truck_cog_x(tr, spec)
                        swap_columns_in_place(tr, c1, c2)
                        if new_imb < best_new_imb:
                            best_new_imb = new_imb
                            best_pair = (c1, c2)
            if best_pair is None:
                break
            swap_columns_in_place(tr, best_pair[0], best_pair[1])
            swaps += 1
            xb, mid, imb = compute_truck_cog_x(tr, spec)
            min_x = min(c["x0"] for c in cols)
            max_x = max(c["x1"] for c in cols)
            dx2 = max(-min_x, min(L - max_x, round(float(mid - xb))))
            if dx2 != 0:
                for b in tr["boxes"]:
                    b["x"] += dx2
                for c in cols:
                    c["x0"] += dx2
                    c["x1"] += dx2
                xb, mid, imb = compute_truck_cog_x(tr, spec)

        stats["swaps_per_truck"].append(swaps)

    ver = verify_candidate(repaired, spec)
    rho_ok, rho_w = check_rho_cog_balance(repaired, spec, rho)
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return (repaired if (ver["ok"] and rho_ok) else None), {
        **stats,
        "wall_ms": ms,
        "l0_l4_ok": ver["ok"],
        "rho_ok": rho_ok,
        "remaining_rho_witness": rho_w,
        "objectives": ver["objectives"],
    }


def repair_kappa_via_reflection_and_swaps(
    cand: dict[str, Any], spec: dict[str, Any], stop1: set[str], stop2: set[str]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    t0 = time.perf_counter()
    repaired = copy.deepcopy(cand)
    actions: list[str] = []
    for ti, tr in enumerate(repaired["fleet"]):
        ok0, w0 = check_kappa_lifo_rear_door({"fleet": [tr]}, spec, stop1, stop2)
        if ok0:
            actions.append("unchanged")
            continue
        tr_refl = reflect_truck_x(tr, spec)
        ok_r, w_r = check_kappa_lifo_rear_door({"fleet": [tr_refl]}, spec, stop1, stop2)
        if ok_r:
            repaired["fleet"][ti] = tr_refl
            actions.append(f"full_x_reflect(blocked {w0[0]['actual']}->0)")
            continue
        cur = tr_refl if (w_r and w0 and w_r[0]["actual"] < w0[0]["actual"]) else tr
        cols = extract_xy_columns(cur, spec)
        by_fp: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
        for c in cols:
            by_fp[(c["lx"], c["ly"])].append(c)
        swaps = 0
        for group in by_fp.values():
            for _ in range(len(group)):
                changed = False
                for i in range(len(group)):
                    for j in range(i + 1, len(group)):
                        c1, c2 = group[i], group[j]
                        s1 = 2 if (c1["names"] & stop1) else (0 if (c1["names"] & stop2) else 1)
                        s2 = 2 if (c2["names"] & stop1) else (0 if (c2["names"] & stop2) else 1)
                        if (c1["x0"] < c2["x0"] and s1 > s2) or (c1["x0"] > c2["x0"] and s1 < s2):
                            swap_columns_in_place(cur, c1, c2)
                            swaps += 1
                            changed = True
                if not changed:
                    break
        repaired["fleet"][ti] = cur
        actions.append(f"reflect_plus_{swaps}_swaps")

    ver = verify_candidate(repaired, spec)
    kappa_ok, kappa_w = check_kappa_lifo_rear_door(repaired, spec, stop1, stop2)
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return (repaired if (ver["ok"] and kappa_ok) else None), {
        "actions": actions,
        "wall_ms": ms,
        "l0_l4_ok": ver["ok"],
        "kappa_ok": kappa_ok,
        "remaining_kappa_witness": kappa_w,
        "objectives": ver["objectives"],
    }
