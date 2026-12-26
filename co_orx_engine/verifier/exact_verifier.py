#!/usr/bin/env python3
"""Independent exact-arithmetic L0-L4 3D bin packing verifier for co-orx side exploration.

Zero solver imports. Pure Python stdlib (exact int geometry + Fraction chain-area_v1).
Follows Paper Section 3.1-3.2:
  - Orientation mapping r in {1..6}:
      1 = (L, W, H) / XYZ
      2 = (W, L, H) / YXZ
      3 = (L, H, W) / XZY
      4 = (H, L, W) / ZXY
      5 = (W, H, L) / YZX
      6 = (H, W, L) / ZYX
  - Dual objective: N(xi), C(xi) = sum_j [b_j * u_j + c_j * m(xi_j)]
  - L0-L4 nested feasible sets with parameterized (alpha, p, delta)
  - Explicitly locks pressure_model = "chain_area_v1"
  - Emits structured violation_witness JSON + LayoutProfile (for Lean certificates)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import time
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path
from typing import Any

ORIENTATION_PERM: dict[int, tuple[int, int, int]] = {
    1: (0, 1, 2),  # XYZ: (L, W, H)
    2: (1, 0, 2),  # YXZ: (W, L, H)
    3: (0, 2, 1),  # XZY: (L, H, W)
    4: (2, 0, 1),  # ZXY: (H, L, W)
    5: (1, 2, 0),  # YZX: (W, H, L)
    6: (2, 1, 0),  # ZYX: (H, W, L)
}

PACKINGSOLVER_ROT_TO_R: dict[str, int] = {
    "XYZ": 1, "LWH": 1, "0": 1,
    "YXZ": 2, "WLH": 2, "1": 2,
    "XZY": 3, "LHW": 3, "2": 3,
    "ZXY": 4, "HLW": 4, "3": 4,
    "YZX": 5, "WHL": 5, "4": 5,
    "ZYX": 6, "HWL": 6, "5": 6,
}

KIND_MAP = {"标准件": "standard", "易碎件": "fragile", "定向件": "oriented",
            "standard": "standard", "fragile": "fragile", "oriented": "oriented"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def to_exact_num(val: Any) -> int | Fraction:
    if isinstance(val, bool):
        raise ValueError("bool is not a valid coordinate/number")
    if isinstance(val, int):
        return val
    if isinstance(val, Fraction):
        return val.numerator if val.denominator == 1 else val
    if isinstance(val, (float, str)):
        f = Fraction(str(val))
        return f.numerator if f.denominator == 1 else f
    raise ValueError(f"unsupported numeric type: {type(val).__name__}")


def rotated_dims(dims: tuple[int | Fraction, int | Fraction, int | Fraction], r: int) -> tuple[int | Fraction, int | Fraction, int | Fraction]:
    if r not in ORIENTATION_PERM:
        raise ValueError(f"invalid orientation r={r}, must be in 1..6")
    p = ORIENTATION_PERM[r]
    return (dims[p[0]], dims[p[1]], dims[p[2]])


def dims_to_r(src: tuple[int, int, int], got: tuple[int, int, int]) -> int | None:
    for r in range(1, 7):
        if rotated_dims(src, r) == got:
            return r
    return None


def load_catalog_csv(path: Path) -> dict[str, dict[str, Any]]:
    cat: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cat[row["编号"]] = {
                "dims": (int(row["长_cm"]), int(row["宽_cm"]), int(row["高_cm"])),
                "weight": to_exact_num(row["单重_kg"]),
                "kind": KIND_MAP[row["类型"]],
                "qty": int(row["数量"]),
            }
    return cat


def load_trucks_csv(path: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            out[row["车型"]] = {
                "dims": (int(row["内长_cm"]), int(row["内宽_cm"]), int(row["内高_cm"])),
                "cap_weight": to_exact_num(row["额定载重_kg"]),
                "base_fee": to_exact_num(row.get("起步价_元", row.get("单次成本_元", 0))),
                "weight_fee": to_exact_num(row.get("单位运费_元每kg", 0)),
            }
    return out


def _overlap_xy_area(a: dict[str, Any], b: dict[str, Any]) -> int | Fraction:
    dx = min(a["x"] + a["l"], b["x"] + b["l"]) - max(a["x"], b["x"])
    if dx <= 0:
        return 0
    dy = min(a["y"] + a["w"], b["y"] + b["w"]) - max(a["y"], b["y"])
    if dy <= 0:
        return 0
    return dx * dy


def _overlap_3d(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["x"] < b["x"] + b["l"] and b["x"] < a["x"] + a["l"]
        and a["y"] < b["y"] + b["w"] and b["y"] < a["y"] + a["w"]
        and a["z"] < b["z"] + b["h"] and b["z"] < a["z"] + a["h"]
    )


def verify_candidate(
    candidate: dict[str, Any],
    spec: dict[str, Any],
    *,
    spec_sha256: str = "",
    candidate_sha256: str = "",
    max_witnesses: int = 0,
) -> dict[str, Any]:
    """Verify candidate v2 against spec using exact integer/Fraction arithmetic.

    spec schema:
      {
        "level": 4,
        "params": {"alpha": "0.8", "pressure": "500", "delta": "3"},
        "pressure_model": "chain_area_v1",
        "clearance_from_level": 4,   # paper 3.2: delta applies at L4 (or 0 for legacy compat)
        "require_complete": true,
        "catalog": { name: {"dims":[L,W,H], "weight": w, "kind": "...", "qty": q} },
        "trucks": { truck_type: {"dims":[L,W,H], "cap_weight": W, "base_fee": b, "weight_fee": c, "max_count": null} },
        "extra_rules": [
          {"type": "UNIQUE_NAME", "max_per_truck": 1},
          {"type": "FORBID_MIX_KINDS", "kinds": ["fragile", "oriented"]},
          {"type": "TRUCK_FORBID_NAMES", "truck_type": "...", "names": [...]}
        ]
      }
    """
    t0 = time.perf_counter()

    # Enforce pressure_model guardrail
    pmodel = spec.get("pressure_model", "chain_area_v1")
    if pmodel != "chain_area_v1":
        raise ValueError(f"forbidden pressure_model={pmodel!r}; must be 'chain_area_v1'")

    level = int(spec.get("level", 4))
    if level not in (0, 1, 2, 3, 4):
        raise ValueError(f"invalid level={level}")

    params_raw = spec.get("params", {})
    alpha = Fraction(str(params_raw.get("alpha", "0.8")))
    max_pressure = Fraction(str(params_raw.get("pressure", "500")))
    delta = to_exact_num(params_raw.get("delta", 3))
    clearance_from_level = int(spec.get("clearance_from_level", 4))
    require_complete = bool(spec.get("require_complete", True))
    extra_rules = spec.get("extra_rules", [])

    # Normalize catalog and trucks from trusted spec
    catalog: dict[str, dict[str, Any]] = {}
    serial_to_name: dict[str, str] = {}
    for name, c in spec["catalog"].items():
        dims = tuple(to_exact_num(v) for v in c["dims"])
        qty = int(c["qty"])
        catalog[name] = {
            "dims": dims,
            "weight": to_exact_num(c["weight"]),
            "kind": KIND_MAP[c["kind"]],
            "qty": qty,
        }
        for idx in range(qty):
            serial_to_name[f"{name}-{idx:03d}"] = name

    trucks: dict[str, dict[str, Any]] = {}
    for ttype, t in spec["trucks"].items():
        trucks[ttype] = {
            "dims": tuple(to_exact_num(v) for v in t["dims"]),
            "cap_weight": to_exact_num(t["cap_weight"]),
            "base_fee": Fraction(str(t.get("base_fee", t.get("cost", 0)))),
            "weight_fee": Fraction(str(t.get("weight_fee", 0))),
            "max_count": t.get("max_count"),
        }

    witnesses: list[dict[str, Any]] = []
    truncated = False

    def add_w(truck_id: int, rule: str, serials: list[str], actual: Any, op: str, limit: Any, detail: str = "") -> None:
        nonlocal truncated
        if max_witnesses > 0 and len(witnesses) >= max_witnesses:
            truncated = True
            return
        w: dict[str, Any] = {
            "truck_id": truck_id,
            "rule": rule,
            "serials": serials,
            "actual": actual,
            "op": op,
            "limit": limit,
        }
        if detail:
            w["detail"] = detail
        witnesses.append(w)

    # Validate candidate envelope
    if not isinstance(candidate, dict) or not isinstance(candidate.get("fleet"), list):
        add_w(0, "C3_SCHEMA", [], "invalid_fleet", "==", "list")
        return _finalize(t0, spec_sha256, candidate_sha256, level, alpha, max_pressure, delta, witnesses, False, None, None)

    fleet = candidate["fleet"]
    seen_serials: dict[str, int] = {}
    truck_type_counts: Counter[str] = Counter()
    total_cost = Fraction(0)
    used_trucks = 0

    # Profile tracking across all trucks (for Lean LayoutProfile certificates)
    min_support_ratio: Fraction | None = None
    max_observed_pressure = Fraction(0)
    min_observed_clearance: Fraction | None = None

    for idx, tr in enumerate(fleet, 1):
        if not isinstance(tr, dict):
            add_w(idx, "C3_SCHEMA", [], "non_dict_truck", "==", "dict")
            continue
        tid = tr.get("truck_id", idx)
        if tid != idx:
            add_w(idx, "C3_TRUCK_ID", [], tid, "==", idx, "truck_id must be 1..N contiguous")
        ttype = tr.get("truck_type")
        if not isinstance(ttype, str) or ttype not in trucks:
            add_w(idx, "C10_TRUCK_TYPE", [], str(ttype), "in", sorted(trucks.keys()))
            continue
        raw_boxes = tr.get("boxes")
        if not isinstance(raw_boxes, list):
            add_w(idx, "C3_SCHEMA", [], "non_list_boxes", "==", "list")
            continue
        if len(raw_boxes) == 0:
            add_w(idx, "C3_EMPTY_TRUCK", [], 0, ">=", 1, "empty trucks forbidden in v2")
            continue

        used_trucks += 1
        truck_type_counts[ttype] += 1
        tspec = trucks[ttype]
        tL, tW, tH = tspec["dims"]
        eff_delta = delta if level >= clearance_from_level else 0
        h_eff = tH - eff_delta

        # 1. Reconstruct boxes strictly from trusted catalog using serial + r
        boxes: list[dict[str, Any]] = []
        truck_schema_bad = False
        for bi, rb in enumerate(raw_boxes):
            if not isinstance(rb, dict):
                add_w(idx, "C3_SCHEMA", [f"box#{bi}"], "non_dict", "==", "dict")
                truck_schema_bad = True
                continue
            serial = rb.get("serial")
            if not isinstance(serial, str) or serial not in serial_to_name:
                add_w(idx, "C3_SERIAL", [str(serial)], "unknown_serial", "in", "catalog")
                truck_schema_bad = True
                continue
            if serial in seen_serials:
                add_w(idx, "C3_DUP_SERIAL", [serial], idx, "!=", seen_serials[serial], "duplicate across/within truck")
                truck_schema_bad = True
                continue
            seen_serials[serial] = idx

            name = serial_to_name[serial]
            cspec = catalog[name]
            r = rb.get("r")
            if not isinstance(r, int) or isinstance(r, bool) or r not in ORIENTATION_PERM:
                add_w(idx, "C1_ORIENTATION", [serial], r, "in", [1, 2, 3, 4, 5, 6])
                truck_schema_bad = True
                continue
            try:
                x = to_exact_num(rb["x"])
                y = to_exact_num(rb["y"])
                z = to_exact_num(rb["z"])
            except Exception as exc:
                add_w(idx, "C1_COORD", [serial], str(exc), "==", "finite_exact")
                truck_schema_bad = True
                continue

            l, w, h = rotated_dims(cspec["dims"], r)
            # C7 at L3+: oriented items must use r == 1
            if level >= 3 and cspec["kind"] == "oriented" and r != 1:
                add_w(idx, "C7_ORIENTED_POSE", [serial], r, "==", 1)

            boxes.append({
                "serial": serial,
                "name": name,
                "kind": cspec["kind"],
                "weight": cspec["weight"],
                "x": x, "y": y, "z": z,
                "l": l, "w": w, "h": h,
                "r": r,
            })

        if truck_schema_bad:
            continue

        # 2. L0: bounds, clearance, weight capacity, non-overlap
        truck_weight = sum((b["weight"] for b in boxes), 0)
        if truck_weight > tspec["cap_weight"]:
            add_w(idx, "C10_OVERWEIGHT", [b["serial"] for b in boxes], float(truck_weight), "<=", float(tspec["cap_weight"]))

        for b in boxes:
            if b["x"] < 0 or b["y"] < 0 or b["z"] < 0:
                add_w(idx, "C10_NEG_COORD", [b["serial"]], [float(b["x"]), float(b["y"]), float(b["z"])], ">=", 0)
            if b["x"] + b["l"] > tL:
                add_w(idx, "C10_BOUND_X", [b["serial"]], float(b["x"] + b["l"]), "<=", float(tL))
            if b["y"] + b["w"] > tW:
                add_w(idx, "C10_BOUND_Y", [b["serial"]], float(b["y"] + b["w"]), "<=", float(tW))
            top_z = b["z"] + b["h"]
            clr = Fraction(tH - top_z)
            if min_observed_clearance is None or clr < min_observed_clearance:
                min_observed_clearance = clr
            if top_z > tH:
                add_w(idx, "C10_BOUND_Z", [b["serial"]], float(top_z), "<=", float(tH))
            elif top_z > h_eff:
                add_w(idx, "C10_CLEARANCE", [b["serial"]], float(tH - top_z), ">=", float(eff_delta))

        # Overlap check with z-interval pruning for speed (exact!)
        # Sort by x to prune pairs cleanly: O(n log n + k) instead of naive O(n^2)
        by_x = sorted(boxes, key=lambda b: b["x"])
        n_b = len(by_x)
        for i in range(n_b):
            a = by_x[i]
            ax2 = a["x"] + a["l"]
            for j in range(i + 1, n_b):
                b = by_x[j]
                if b["x"] >= ax2:
                    break
                if (a["y"] < b["y"] + b["w"] and b["y"] < a["y"] + a["w"]
                        and a["z"] < b["z"] + b["h"] and b["z"] < a["z"] + a["h"]):
                    pair = sorted([a["serial"], b["serial"]])
                    add_w(idx, "C2_OVERLAP", pair, 1, "==", 0)

        # Build exact direct-support adjacency using z-top buckets: O(n * avg_same_z)
        by_top_z: dict[int | Fraction, list[int]] = defaultdict(list)
        for bi, b in enumerate(boxes):
            by_top_z[b["z"] + b["h"]].append(bi)

        supports_of: list[list[tuple[int, int | Fraction]]] = [[] for _ in boxes]
        supported_by: list[list[int]] = [[] for _ in boxes]
        for bi, b in enumerate(boxes):
            if b["z"] == 0:
                continue
            for lo_idx in by_top_z.get(b["z"], ()):
                if lo_idx == bi:
                    continue
                area = _overlap_xy_area(b, boxes[lo_idx])
                if area > 0:
                    supports_of[bi].append((lo_idx, area))
                    supported_by[lo_idx].append(bi)

        # 3. L1: non-floating (positive support area for z > 0)
        if level >= 1:
            for bi, b in enumerate(boxes):
                if b["z"] > 0 and not supports_of[bi]:
                    add_w(idx, "A3_FLOATING", [b["serial"]], 0, ">", 0)

        # 4. L2: fragile single-layer (C5), fragile full support on floor/standard (C6),
        #        non-fragile support ratio >= alpha (A1)
        if level >= 2:
            for bi, b in enumerate(boxes):
                if b["kind"] == "fragile" and supported_by[bi]:
                    uppers = sorted(boxes[u]["serial"] for u in supported_by[bi])
                    add_w(idx, "C5_FRAGILE_STACKED", [b["serial"]] + uppers, len(uppers), "==", 0)

                if b["z"] == 0:
                    continue
                area_sum = sum((a for _, a in supports_of[bi]), 0)
                base_area = b["l"] * b["w"]
                ratio = Fraction(area_sum, base_area)
                if b["kind"] == "fragile":
                    if ratio < 1:
                        add_w(idx, "C6_FRAGILE_SUPPORT_RATIO", [b["serial"]], float(ratio), "==", 1.0)
                    bad_lowers = sorted(
                        boxes[lo]["serial"] for lo, _ in supports_of[bi] if boxes[lo]["kind"] != "standard"
                    )
                    if bad_lowers:
                        add_w(idx, "C6_FRAGILE_SUPPORT_KIND", [b["serial"]] + bad_lowers, "non_standard", "==", "standard")
                else:
                    if min_support_ratio is None or ratio < min_support_ratio:
                        min_support_ratio = ratio
                    if ratio < alpha:
                        add_w(idx, "A1_SUPPORT_RATIO", [b["serial"]], float(ratio), ">=", float(alpha))

        # 5. L3: C8 oriented center-of-gravity projection inside supporting oriented box
        if level >= 3:
            for bi, b in enumerate(boxes):
                if b["z"] == 0:
                    continue
                # Exact 2*cx = 2*x + l, 2*cy = 2*y + w
                cx2 = 2 * b["x"] + b["l"]
                cy2 = 2 * b["y"] + b["w"]
                for lo_idx, _ in supports_of[bi]:
                    o = boxes[lo_idx]
                    if o["kind"] != "oriented":
                        continue
                    inside = (
                        2 * o["x"] <= cx2 <= 2 * (o["x"] + o["l"])
                        and 2 * o["y"] <= cy2 <= 2 * (o["y"] + o["w"])
                    )
                    if not inside:
                        add_w(
                            idx, "C8_ORIENTED_COG", [b["serial"], o["serial"]],
                            {"cx": float(Fraction(cx2, 2)), "cy": float(Fraction(cy2, 2))},
                            "in",
                            {"x": [float(o["x"]), float(o["x"] + o["l"])],
                             "y": [float(o["y"]), float(o["y"] + o["w"])]},
                        )

        # 6. L4: exact Fraction chain_area_v1 vertical load propagation & top pressure <= p
        if level >= 4:
            totals = [Fraction(b["weight"]) for b in boxes]
            floor_load = Fraction(0)
            for bi in sorted(range(len(boxes)), key=lambda i: boxes[i]["z"], reverse=True):
                b = boxes[bi]
                ext_load = totals[bi] - Fraction(b["weight"])
                # pressure in kg/m^2 = ext_load / (l * w * 1e-4) = ext_load * 10000 / (l * w)
                pressure = ext_load * 10000 / Fraction(b["l"] * b["w"])
                if pressure > max_observed_pressure:
                    max_observed_pressure = pressure
                if pressure > max_pressure:
                    uppers = sorted(boxes[u]["serial"] for u in supported_by[bi])
                    add_w(idx, "C9_PRESSURE", [b["serial"]] + uppers, float(pressure), "<=", float(max_pressure))
                if b["kind"] == "fragile" and ext_load > 0:
                    add_w(idx, "C5_FRAGILE_EXT_LOAD", [b["serial"]], float(ext_load), "==", 0.0)
                if b["z"] == 0:
                    floor_load += totals[bi]
                    continue
                area_sum = sum((a for _, a in supports_of[bi]), 0)
                if area_sum > 0:
                    for lo_idx, a in supports_of[bi]:
                        totals[lo_idx] += totals[bi] * Fraction(a, area_sum)
            if floor_load != Fraction(truck_weight) and not any(w["truck_id"] == idx and w["rule"] == "A3_FLOATING" for w in witnesses):
                add_w(idx, "C9_FORCE_CONSERVATION", [], float(floor_load), "==", float(truck_weight))

        # 7. Extra structural rules (for unpreset rule adaptation benchmarks)
        for rule in extra_rules:
            rtype = rule["type"]
            if rtype == "UNIQUE_NAME":
                limit = int(rule.get("max_per_truck", 1))
                by_name: dict[str, list[str]] = defaultdict(list)
                for b in boxes:
                    by_name[b["name"]].append(b["serial"])
                for name, sers in sorted(by_name.items()):
                    if len(sers) > limit:
                        add_w(idx, "UNIQUE_NAME", sorted(sers), len(sers), "<=", limit, f"name={name}")
            elif rtype == "FORBID_MIX_KINDS":
                forbidden_pair = set(rule["kinds"])
                present = defaultdict(list)
                for b in boxes:
                    if b["kind"] in forbidden_pair:
                        present[b["kind"]].append(b["serial"])
                if len(present) >= len(forbidden_pair):
                    sers = sorted(s for lst in present.values() for s in lst)
                    add_w(idx, "FORBID_MIX_KINDS", sers, sorted(present.keys()), "not_all_in", sorted(forbidden_pair))
            elif rtype == "TRUCK_FORBID_NAMES":
                if ttype == rule["truck_type"]:
                    banned = set(rule["names"])
                    hit = sorted(b["serial"] for b in boxes if b["name"] in banned)
                    if hit:
                        add_w(idx, "TRUCK_FORBID_NAMES", hit, len(hit), "==", 0, f"truck_type={ttype}")
            elif rtype == "MAX_TRUCK_WEIGHT_RATIO":
                ratio_lim = Fraction(str(rule["max_ratio"]))
                actual_ratio = Fraction(truck_weight, tspec["cap_weight"])
                if actual_ratio > ratio_lim:
                    add_w(idx, "MAX_TRUCK_WEIGHT_RATIO", [b["serial"] for b in boxes], float(actual_ratio), "<=", float(ratio_lim))

        total_cost += tspec["base_fee"] + tspec["weight_fee"] * Fraction(truck_weight)

    # Check truck max_count limits
    for ttype, cnt in sorted(truck_type_counts.items()):
        mc = trucks[ttype]["max_count"]
        if mc is not None and cnt > int(mc):
            add_w(0, "C10_TRUCK_COUNT", [], cnt, "<=", int(mc), f"truck_type={ttype}")

    # Global item completeness
    if require_complete:
        missing = sorted(set(serial_to_name.keys()) - set(seen_serials.keys()))
        if missing:
            add_w(0, "C3_MISSING_ITEMS", missing[:20], len(missing), "==", 0, f"total_missing={len(missing)}")

    # Stable deterministic sort
    witnesses.sort(key=lambda w: (w["truck_id"], w["rule"], w["serials"]))

    ok = (len(witnesses) == 0) and (not truncated)
    objectives = None
    if ok:
        objectives = {
            "N": used_trucks,
            "C_exact": str(total_cost),
            "C_float": float(total_cost),
            "truck_type_counts": dict(sorted(truck_type_counts.items())),
        }

    profile = {
        "alpha_max_exact": str(min_support_ratio if min_support_ratio is not None else Fraction(1)),
        "pressure_min_exact": str(max_observed_pressure),
        "clearance_max_exact": str(min_observed_clearance if min_observed_clearance is not None else Fraction(0)),
    }
    return _finalize(t0, spec_sha256, candidate_sha256, level, alpha, max_pressure, delta, witnesses, not truncated, objectives, profile)


def _finalize(
    t0: float,
    spec_sha256: str,
    candidate_sha256: str,
    level: int,
    alpha: Fraction,
    max_pressure: Fraction,
    delta: int | Fraction,
    witnesses: list[dict[str, Any]],
    complete: bool,
    objectives: dict[str, Any] | None,
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    summary = Counter(w["rule"] for w in witnesses)
    return {
        "verifier": "co-orx-exact-v2",
        "verifier_sha256": sha256_file(Path(__file__)),
        "spec_sha256": spec_sha256,
        "candidate_sha256": candidate_sha256,
        "level": level,
        "pressure_model": "chain_area_v1",
        "params": {"alpha": str(alpha), "pressure": str(max_pressure), "delta": str(delta)},
        "complete": complete,
        "ok": complete and len(witnesses) == 0,
        "violation_count": len(witnesses),
        "summary_by_rule": dict(sorted(summary.items())),
        "violation_witness": witnesses,
        "objectives": objectives,
        "profile": profile,
        "elapsed_ms": round(elapsed_ms, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent exact L0-L4 verifier (candidate v2)")
    ap.add_argument("--spec", required=True, type=Path)
    ap.add_argument("--candidate", required=True, type=Path)
    ap.add_argument("--expected-spec-sha256", default="")
    ap.add_argument("--output", type=Path, default=None)
    args = ap.parse_args()

    spec_bytes = args.spec.read_bytes()
    spec_sha = sha256_bytes(spec_bytes)
    if args.expected_spec_sha256 and spec_sha != args.expected_spec_sha256:
        out = {"ok": False, "error": "spec_sha256_mismatch", "expected": args.expected_spec_sha256, "actual": spec_sha}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2

    cand_bytes = args.candidate.read_bytes()
    cand_sha = sha256_bytes(cand_bytes)
    spec = json.loads(spec_bytes.decode("utf-8"))
    cand = json.loads(cand_bytes.decode("utf-8"))

    res = verify_candidate(cand, spec, spec_sha256=spec_sha, candidate_sha256=cand_sha)
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
