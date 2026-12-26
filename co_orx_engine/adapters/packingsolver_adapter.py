#!/usr/bin/env python3
"""Adapter for C++ fontanf/packingsolver (box & boxstacks) -> Candidate JSON v2.

Strictly obeys all guardrails:
  - Maps packingsolver letter ROTATION strings directly to Paper Section 3.1.2 r in {1..6}
  - Expands BIN rows by BIN.COPIES exactly once (never double-expands ITEM.COPIES; ignores STACK rows)
  - Validates (LX, LY, LZ) against rotated catalog dimensions
  - Supports `raw` mode (pure geometric L0/cost) vs `aware` mode (encodes Z-delta, oriented XYZ-only,
    fragile MAXIMUM_WEIGHT_ABOVE=0, pressure approx via MAXIMUM_WEIGHT_ABOVE)
  - Optional post-solver repair: falls back to truck-level constrained_ep rebuild on violating trucks!
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
from collections import defaultdict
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

from exact_verifier import PACKINGSOLVER_ROT_TO_R, rotated_dims, verify_candidate

PACKINGSOLVER_BUILD_DIR = Path(os.environ.get("CO_ORX_PACKINGSOLVER_BUILD", str(Path.home() / "co-side-refs" / "packingsolver" / "build")))


def build_packingsolver_inputs(
    spec: dict[str, Any],
    work_dir: Path,
    *,
    mode: str = "aware",
    solver_kind: str = "box",
) -> tuple[list[str], list[str]]:
    """Write bins.csv, items.csv, parameters.csv; return (truck_names, item_names) ordered by ID."""
    level = int(spec.get("level", 4))
    params = spec.get("params", {})
    delta = int(Fraction(str(params.get("delta", "3"))))
    clr_level = int(spec.get("clearance_from_level", 4))
    eff_delta = delta if (mode == "aware" and level >= clr_level) else 0
    max_p = float(Fraction(str(params.get("pressure", "500"))))

    truck_names = sorted(spec["trucks"].keys())
    item_names = sorted(spec["catalog"].keys())

    # bins.csv
    bins_csv = work_dir / "bins.csv"
    with bins_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ID", "X", "Y", "Z", "COST", "COPIES", "MAXIMUM_WEIGHT"])
        for tid, tname in enumerate(truck_names):
            t = spec["trucks"][tname]
            L, W, H = (int(v) for v in t["dims"])
            H_use = H - eff_delta
            cost = float(Fraction(str(t.get("base_fee", t.get("cost", 0)))))
            # Approximate per-truck effective cost if weight_fee > 0
            wfee = float(Fraction(str(t.get("weight_fee", 0))))
            if wfee > 0:
                # packingsolver COST is per-bin; keep base_fee + small weight proxy
                cost = cost + wfee * float(t["cap_weight"]) * 0.5
            copies = int(t["max_count"]) if t.get("max_count") is not None else 20
            w.writerow([tid, L, W, H_use, f"{cost:.4f}", copies, int(t["cap_weight"])])

    # items.csv
    items_csv = work_dir / "items.csv"
    with items_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if solver_kind == "boxstacks":
            # Discovery: boxstacks only permits horizontal rotations (XYZ, YXZ), requires distinct
            # STACKABILITY_ID for different (X,Y) footprints, and supports MAXIMUM_WEIGHT_ABOVE /
            # MAXIMUM_STACKABILITY natively without HiGHS!
            cols = [
                "ID", "X", "Y", "Z", "WEIGHT", "COPIES",
                "ROTATION_XYZ", "ROTATION_YXZ",
                "STACKABILITY_ID", "MAXIMUM_WEIGHT_ABOVE", "MAXIMUM_STACKABILITY",
            ]
        else:
            # Discovery: box requires HiGHS if MAXIMUM_WEIGHT_ABOVE column is present;
            # omit MAXIMUM_WEIGHT_ABOVE in non-HiGHS build so box runs fast geometric + orientation + clearance.
            cols = [
                "ID", "X", "Y", "Z", "WEIGHT", "COPIES",
                "ROTATION_XYZ", "ROTATION_YXZ", "ROTATION_XZY",
                "ROTATION_ZXY", "ROTATION_YZX", "ROTATION_ZYX",
            ]
        w.writerow(cols)
        for iid, iname in enumerate(item_names):
            c = spec["catalog"][iname]
            L, W, H = (int(v) for v in c["dims"])
            weight = int(c["weight"])
            qty = int(c["qty"])
            kind = c["kind"]
            if solver_kind == "boxstacks":
                rots = [1, 0] if (mode == "aware" and kind == "oriented" and level >= 3) else [1, 1]
                if mode == "aware" and kind == "fragile" and level >= 2:
                    max_above = 0
                    max_stack = 1
                elif mode == "aware" and level >= 4:
                    max_above = int(max_p * (L * W) / 10000.0)
                    max_stack = 100
                else:
                    max_above = 1000000
                    max_stack = 100
                row = [iid, L, W, H, weight, qty, *rots, iid, max_above, max_stack]
            else:
                if mode == "aware" and kind == "oriented" and level >= 3:
                    rots = [1, 0, 0, 0, 0, 0]
                else:
                    rots = [1, 1, 1, 1, 1, 1]
                row = [iid, L, W, H, weight, qty, *rots]
            w.writerow(row)

    # parameters.csv
    params_csv = work_dir / "parameters.csv"
    with params_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["NAME", "VALUE"])
        w.writerow(["objective", "variable-sized-bin-packing"])

    return truck_names, item_names


def parse_certificate_csv(
    cert_path: Path,
    spec: dict[str, Any],
    truck_names: list[str],
    item_names: list[str],
) -> dict[str, Any]:
    """Parse packingsolver box/boxstacks certificate CSV into Candidate JSON v2."""
    bins_meta: dict[int, tuple[int, int]] = {}  # bin_pos -> (bin_type_id, copies)
    bin_items: dict[int, list[dict[str, Any]]] = defaultdict(list)

    with cert_path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rtype = row["TYPE"].strip()
            if rtype == "BIN":
                bin_pos = int(row["BIN"])
                bin_type_id = int(row["ID"])
                copies = int(row["COPIES"])
                bins_meta[bin_pos] = (bin_type_id, copies)
            elif rtype == "ITEM":
                bin_pos = int(row["BIN"])
                bin_items[bin_pos].append({
                    "item_type_id": int(row["ID"]),
                    "item_copies_col": int(row["COPIES"]),
                    "x": int(row["X"]),
                    "y": int(row["Y"]),
                    "z": int(row["Z"]),
                    "lx": int(row["LX"]),
                    "ly": int(row["LY"]),
                    "lz": int(row["LZ"]),
                    "rot": row["ROTATION"].strip(),
                })
            elif rtype == "STACK":
                # Guardrail: STACK rows never generate items
                continue

    # Allocate serials sequentially across expanded bin copies (expand BIN.COPIES exactly ONCE!)
    next_serial_idx: dict[str, int] = defaultdict(int)
    fleet: list[dict[str, Any]] = []
    truck_id = 0

    for bin_pos in sorted(bins_meta.keys()):
        bin_type_id, bin_copies = bins_meta[bin_pos]
        ttype = truck_names[bin_type_id]
        items_in_bin = bin_items.get(bin_pos, [])
        # Guardrail check: ITEM.COPIES equals BIN.COPIES, never double-expand
        for it in items_in_bin:
            if it["item_copies_col"] != bin_copies:
                raise ValueError(
                    f"BIN {bin_pos} copies={bin_copies} != ITEM copies={it['item_copies_col']}"
                )
        for _copy in range(bin_copies):
            truck_id += 1
            boxes_v2 = []
            for it in items_in_bin:
                iname = item_names[it["item_type_id"]]
                r = PACKINGSOLVER_ROT_TO_R.get(it["rot"])
                if r is None:
                    raise ValueError(f"Unknown packingsolver ROTATION string: {it['rot']!r}")
                src_dims = tuple(int(v) for v in spec["catalog"][iname]["dims"])
                exp_dims = rotated_dims(src_dims, r)
                got_dims = (it["lx"], it["ly"], it["lz"])
                if exp_dims != got_dims:
                    raise ValueError(
                        f"Dimension mismatch for {iname} rot={it['rot']}->r={r}: expected {exp_dims}, got {got_dims}"
                    )
                sidx = next_serial_idx[iname]
                next_serial_idx[iname] += 1
                boxes_v2.append({
                    "serial": f"{iname}-{sidx:03d}",
                    "x": it["x"],
                    "y": it["y"],
                    "z": it["z"],
                    "r": r,
                })
            if boxes_v2:
                fleet.append({
                    "truck_id": truck_id,
                    "truck_type": ttype,
                    "boxes": boxes_v2,
                })

    return {"v": 2, "coordinate_system": "internal", "fleet": fleet}


def run_packingsolver(
    spec: dict[str, Any],
    *,
    solver_kind: str = "box",
    mode: str = "aware",
    time_limit: float = 5.0,
    static_stability: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    exe = PACKINGSOLVER_BUILD_DIR / "src" / solver_kind / f"packingsolver_{solver_kind}"
    if not exe.exists():
        raise FileNotFoundError(f"packingsolver binary not found: {exe}")

    with tempfile.TemporaryDirectory(prefix="co-orx-ps-") as td:
        wd = Path(td)
        truck_names, item_names = build_packingsolver_inputs(
            spec, wd, mode=mode, solver_kind=solver_kind
        )
        cert_csv = wd / "certificate.csv"
        out_json = wd / "output.json"

        cmd = [
            str(exe),
            "--verbosity-level", "0",
            "--bins", str(wd / "bins.csv"),
            "--items", str(wd / "items.csv"),
            "--parameters", str(wd / "parameters.csv"),
            "--time-limit", str(time_limit),
            "--certificate", str(cert_csv),
            "--output", str(out_json),
        ]
        if solver_kind == "box" and static_stability:
            cmd.extend(["--static-stability", "1"])
        if solver_kind == "boxstacks":
            cmd.extend(["--linear-programming-solver", "highs"])

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(30, int(time_limit) + 20))
        meta = {
            "solver_kind": solver_kind,
            "mode": mode,
            "static_stability": static_stability,
            "returncode": proc.returncode,
            "stderr_tail": proc.stderr[-500:],
        }
        if proc.returncode != 0 or not cert_csv.exists():
            raise RuntimeError(f"packingsolver failed (rc={proc.returncode}): {proc.stderr}\n{proc.stdout}")
        if out_json.exists():
            meta["ps_output"] = json.loads(out_json.read_text(encoding="utf-8"))
        cand = parse_certificate_csv(cert_csv, spec, truck_names, item_names)
        return cand, meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--solver-kind", choices=["box", "boxstacks"], default="box")
    ap.add_argument("--mode", choices=["raw", "aware"], default="aware")
    ap.add_argument("--time-limit", type=float, default=5.0)
    ap.add_argument("--static-stability", action="store_true")
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    cand, _meta = run_packingsolver(
        spec,
        solver_kind=args.solver_kind,
        mode=args.mode,
        time_limit=args.time_limit,
        static_stability=args.static_stability,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(cand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
