#!/usr/bin/env python3
"""Main-line live verification suite for PR-1c (run inside WSL2 CO-Research).

Verifies all 4 PR-1c closure items directly on `E:\\co-orx` main:
  1. `or_continuous_loop.run_real_lean_gate()` uses dual-layer `orx lean compare` (`KernelAudit` + split-RO `bwrap`).
  2. Live external C++ `packingsolver_boxstacks_highs` + `internal_block_search` execution via `portfolio_router.py`
     and `co_orx_engine/registry/solvers_registry.json` on the real 300-item L4 spec.
  3. Live Lean-certified zero-repack spatial symmetry repair (`repair_rho_via_column_swaps` &
     `repair_kappa_via_reflection_and_swaps`) on the 300-item L4 layout (0 L0-L4 violations).
  4. Shared `core/pareto.py` single-source non-dominated Pareto filtering.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
for _p in (
    ENGINE_ROOT / "core",
    ENGINE_ROOT / "verifier",
    ENGINE_ROOT / "adapters",
    ENGINE_ROOT / "registry",
    ENGINE_ROOT / "engine",
    ENGINE_ROOT / "repair",
):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from exact_verifier import load_catalog_csv, load_trucks_csv, verify_candidate  # noqa: E402
from internal_solver_adapter import solve_spec  # noqa: E402
from or_continuous_loop import BudgetTracker, CostLedger, run_real_lean_gate  # noqa: E402
from pareto import filter_non_dominated_2d  # noqa: E402
from portfolio_router import execute_portfolio  # noqa: E402
from symmetry_repair import (  # noqa: E402
    check_kappa_lifo_rear_door,
    check_rho_cog_balance,
    repair_kappa_via_reflection_and_swaps,
    repair_rho_via_column_swaps,
)


def main() -> int:
    boxpack_dir = Path(os.environ.get("CO_ORX_BOXPACK_DIR", str(Path.home() / "co-side-refs" / "boxpack-harness")))
    orx_bin = Path(os.environ.get("CO_ORX_BIN", str(Path.home() / "co-orx-target" / "debug" / "orx")))
    lean_base = Path(os.environ.get("CO_ORX_LEAN_BASE", str(Path.home() / "co-lean-env" / "mathlib_verify")))

    # 1. Shared core/pareto.py check
    pts = [(2, Fraction(1500)), (1, Fraction(900)), (2, Fraction(1200)), (1, Fraction(8233, 10))]
    front = filter_non_dominated_2d(pts, key_fn=lambda x: x)
    assert front == [(1, Fraction(8233, 10))], front
    print("PASS [1/4] shared core/pareto.py exact non-dominated filter")

    with tempfile.TemporaryDirectory(prefix="co_orx_pr1c_") as td:
        td_path = Path(td)

        # 2. Live dual-layer `orx lean compare` via or_continuous_loop.run_real_lean_gate()
        ledger = CostLedger(td_path / "ledger.jsonl", run_id="pr1c-live-test")
        budget = BudgetTracker(60.0)
        lean_receipt = run_real_lean_gate(
            td_path, ledger, budget, orx_bin=orx_bin, lean_base=lean_base, skip_lean=False
        )
        assert lean_receipt["ok"] is True and lean_receipt["kernel_ok"] is True, lean_receipt
        assert lean_receipt["isolation"] == "bwrap-split-ro", lean_receipt
        assert len(lean_receipt["theorems_audited"]) == 5, lean_receipt
        print(
            f"PASS [2/4] or_continuous_loop dual-layer orx lean compare "
            f"(5/5 claims, kernel_ok=True, isolation={lean_receipt['isolation']}, wall_ms={lean_receipt['wall_ms']})"
        )

        # Build canonical 300-item L4 spec from boxpack-harness CSVs (paper §3.1.1 tariff)
        raw_cat = load_catalog_csv(boxpack_dir / "data" / "items.csv")
        raw_trucks = load_trucks_csv(boxpack_dir / "data" / "trucks.csv")
        weight_fees = {"车型1": 0.05, "车型2": 0.03}
        spec = {
            "spec_version": 2,
            "level": 4,
            "params": {"alpha": 0.8, "pressure": 500, "delta": 3},
            "pressure_model": "chain_area_v1",
            "trucks": {
                k: {
                    "dims": list(v["dims"]),
                    "cap_weight": float(v["cap_weight"]),
                    "base_fee": float(v["base_fee"]),
                    "weight_fee": weight_fees.get(k, float(v["weight_fee"])),
                }
                for k, v in raw_trucks.items()
            },
            "catalog": {
                k: {
                    "dims": list(v["dims"]),
                    "weight": float(v["weight"]),
                    "kind": v["kind"],
                    "qty": int(v["qty"]),
                }
                for k, v in raw_cat.items()
            },
            "extra_rules": [],
        }
        spec_path = td_path / "spec_300_l4.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3. Live portfolio_router execution calling real C++ packingsolver_boxstacks_highs + internal_block_search
        port_res = execute_portfolio(
            ENGINE_ROOT / "registry" / "solvers_registry.json",
            spec_path,
            mode="routed_c1",
            budget_ms=15000,
            work_dir=td_path / "portfolio",
            emit_orx_signals=False,
        )
        verified_solvers = [r["solver_id"] for r in port_res["runs"] if r["verified"]]
        assert "internal_block_search" in verified_solvers, port_res["runs"]
        assert "packingsolver_boxstacks_highs" in verified_solvers, port_res["runs"]
        bs_run = next(r for r in port_res["runs"] if r["solver_id"] == "packingsolver_boxstacks_highs")
        blk_run = next(r for r in port_res["runs"] if r["solver_id"] == "internal_block_search")
        print(
            f"PASS [3/4] live main-line portfolio execution: "
            f"internal_block_search (N={blk_run['objectives']['N']}, C={blk_run['objectives']['C_float']}), "
            f"C++ packingsolver_boxstacks_highs (N={bs_run['objectives']['N']}, C={bs_run['objectives']['C_float']}, 0 violations)"
        )

        # 4. Live Lean-certified zero-repack spatial symmetry repair (rho & kappa) on 300-item layout
        base_cand = solve_spec(spec, method="block_search", order="volume_desc")
        base_ver = verify_candidate(base_cand, spec)
        assert base_ver["ok"] is True

        rho_limit = Fraction(2, 100)
        ok_rho0, _ = check_rho_cog_balance(base_cand, spec, rho_limit)
        rep_rho, stat_rho = repair_rho_via_column_swaps(base_cand, spec, rho_limit)
        assert not ok_rho0 and rep_rho is not None and stat_rho["l0_l4_ok"] and stat_rho["rho_ok"], stat_rho

        ok_kap0, w_kap0 = check_kappa_lifo_rear_door(base_cand, spec, {"G4"}, {"G3"})
        rep_kap, stat_kap = repair_kappa_via_reflection_and_swaps(base_cand, spec, {"G4"}, {"G3"})
        assert not ok_kap0 and rep_kap is not None and stat_kap["l0_l4_ok"] and stat_kap["kappa_ok"], stat_kap
        print(
            f"PASS [4/4] live symmetry zero-repack repair: "
            f"rho PASS ({stat_rho['wall_ms']} ms, swaps={stat_rho['swaps_per_truck']}), "
            f"kappa PASS ({stat_kap['wall_ms']} ms, blocked {w_kap0[0]['actual']}->0)"
        )

    print("ALL 4/4 MAINLINE PR-1C LIVE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
