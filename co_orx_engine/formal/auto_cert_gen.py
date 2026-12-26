#!/usr/bin/env python3
"""Auto-Instantiated Operations Research Lean 4 Certificate Generator.

Generates concrete, instance-level Palomar (Challenge.lean + Solution.lean +
manifest.json) certificates from exact rational problem/verifier data, and
compiles + audits them through `lean_comparator.py` inside `bwrap`:

  1. 3D-BPP (`boxpack`):
       - Consumes a real `exact_verifier.py` JSON receipt (`LayoutProfile` +
         `objectives`) and `(old_spec, new_spec)` JSON.
       - Emits concrete Lean 4 theorems instantiating `Boxpack.Parametric` and
         `CoOrx.SideTheorems`:
           * Parameter relaxation / margin-preserving admissibility OR
             certified infeasibility refutation (`¬ Admissible profile newParams`)
           * Universal exact integer truck-count & dual-cost global optimality
             (`∀ N_cand : Nat, ∀ C_cand : Rat, ... → C_actual ≤ C_cand`)
  2. General OR Problem Certificates (all verified live via `lean_comparator.py`):
       - `lp_dual`: Concrete LP/MILP weak duality lower bound (`∀ x ≥ 0, Ax ≥ b → b^T y ≤ c^T x`)
       - `vrp_cap`: Concrete CVRP capacity lower bound (`⌈∑ d_i / Q⌉ ≤ K'`)
       - `sched_makespan`: Concrete parallel-machine scheduling makespan lower bound
         (`max(max_j p_j, ∑ p_j / m) ≤ C_max`)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

from lean_comparator import (
    DEFAULT_LEAN_BASE,
    ClaimSpec,
    ComparatorReceipt,
    compare_challenge_solution,
    sha256_file,
)


def frac(val: Any) -> Fraction:
    if isinstance(val, Fraction):
        return val
    return Fraction(str(val))


def lean_rat(val: Fraction | int | str) -> str:
    f = frac(val)
    if f.denominator == 1:
        return f"({f.numerator} : Rat)"
    return f"(({f.numerator} : Rat) / ({f.denominator} : Rat))"


def ceil_frac(f: Fraction) -> int:
    q, r = divmod(f.numerator, f.denominator)
    return q + (1 if r else 0)


def compute_boxpack_totals(spec: dict[str, Any]) -> dict[str, Any]:
    M = sum(frac(c["weight"]) * int(c["qty"]) for c in spec["catalog"].values())
    V = sum(
        frac(c["dims"][0]) * frac(c["dims"][1]) * frac(c["dims"][2]) * int(c["qty"])
        for c in spec["catalog"].values()
    )
    W_max = max(frac(t["cap_weight"]) for t in spec["trucks"].values())
    delta = frac(spec.get("params", {}).get("delta", 3))
    V_max = max(
        frac(t["dims"][0]) * frac(t["dims"][1]) * (frac(t["dims"][2]) - delta)
        for t in spec["trucks"].values()
    )
    b_min = min(frac(t.get("base_fee", t.get("cost", 0))) for t in spec["trucks"].values())
    c_min = min(frac(t.get("weight_fee", 0)) for t in spec["trucks"].values())
    n_lb_weight = ceil_frac(M / W_max) if M > 0 else 0
    n_lb_vol = ceil_frac(V / V_max) if M > 0 else 0
    n_lb = max(n_lb_weight, n_lb_vol)
    c_lb = b_min * n_lb + c_min * M
    return {
        "M": M,
        "V": V,
        "W_max": W_max,
        "V_max": V_max,
        "b_min": b_min,
        "c_min": c_min,
        "n_lb_weight": n_lb_weight,
        "n_lb_vol": n_lb_vol,
        "n_lb": n_lb,
        "c_lb": c_lb,
    }


def _normalize_catalog(cat: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, c in sorted(cat.items()):
        out[name] = {
            "dims": [str(frac(v)) for v in c["dims"]],
            "weight": str(frac(c["weight"])),
            "kind": str(c["kind"]),
            "qty": int(c["qty"]),
        }
    return out


def check_structural_compatibility(
    old_spec: dict[str, Any],
    new_spec: dict[str, Any],
    receipt: dict[str, Any],
) -> list[str]:
    """Check whether old_spec -> new_spec is strictly a parameter/fee transition
    preserving all structural constraints for the layout in `receipt`.

    Returns a list of incompatibility reasons (empty iff structurally compatible).
    """
    reasons: list[str] = []

    old_pm = old_spec.get("pressure_model", "chain_area_v1")
    new_pm = new_spec.get("pressure_model", "chain_area_v1")
    if old_pm != "chain_area_v1" or new_pm != "chain_area_v1":
        reasons.append(f"pressure_model_invalid_or_changed: old={old_pm!r} new={new_pm!r}")

    if _normalize_catalog(old_spec.get("catalog", {})) != _normalize_catalog(new_spec.get("catalog", {})):
        reasons.append("catalog_changed")

    old_req_comp = bool(old_spec.get("require_complete", True))
    new_req_comp = bool(new_spec.get("require_complete", True))
    if not old_req_comp or not new_req_comp:
        reasons.append(f"require_complete_must_be_true: old={old_req_comp} new={new_req_comp}")

    old_level = int(old_spec.get("level", 4))
    new_level = int(new_spec.get("level", 4))
    if new_level > old_level:
        reasons.append(f"constraint_level_increased: old={old_level} new={new_level}")

    old_cfl = int(old_spec.get("clearance_from_level", 4))
    new_cfl = int(new_spec.get("clearance_from_level", 4))
    if (new_level >= new_cfl) and (old_level < old_cfl):
        reasons.append(f"clearance_newly_activated: old_cfl={old_cfl} new_cfl={new_cfl}")

    old_rules = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in old_spec.get("extra_rules", [])}
    new_rules = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in new_spec.get("extra_rules", [])}
    added_rules = sorted(new_rules - old_rules)
    if added_rules:
        reasons.append(f"structural_extra_rules_added: {added_rules}")

    old_trucks = old_spec.get("trucks", {})
    new_trucks = new_spec.get("trucks", {})
    used_counts = (receipt.get("objectives") or {}).get("truck_type_counts") or {}
    if not used_counts:
        reasons.append("missing_truck_type_counts")
    for ttype, cnt in sorted(used_counts.items()):
        cnt_i = int(cnt)
        if cnt_i <= 0:
            continue
        if ttype not in old_trucks:
            reasons.append(f"used_truck_type_missing_in_old_spec: {ttype}")
            continue
        if ttype not in new_trucks:
            reasons.append(f"used_truck_type_removed_in_new_spec: {ttype}")
            continue
        ot = old_trucks[ttype]
        nt = new_trucks[ttype]
        old_dims = [frac(v) for v in ot["dims"]]
        new_dims = [frac(v) for v in nt["dims"]]
        if any(nd < od for nd, od in zip(new_dims, old_dims)):
            reasons.append(f"truck_dims_shrunk({ttype}): old={ot['dims']} new={nt['dims']}")
        if frac(nt["cap_weight"]) < frac(ot["cap_weight"]):
            reasons.append(
                f"truck_cap_weight_shrunk({ttype}): old={ot['cap_weight']} new={nt['cap_weight']}"
            )
        mc = nt.get("max_count")
        if mc is not None and cnt_i > int(mc):
            reasons.append(f"truck_max_count_exceeded({ttype}): used={cnt_i} max_count={mc}")

    return reasons


def _compute_exact_new_cost(
    receipt: dict[str, Any],
    old_spec: dict[str, Any],
    new_spec: dict[str, Any],
    total_weight_M: Fraction,
) -> Fraction | None:
    """Compute exact rational fleet cost under new_spec WITHOUT fabricating any fallback.

    Returns None when per-truck weights are required (heterogeneous fleet with
    differing per-truck weight fees that changed from old_spec).
    """
    obj = receipt["objectives"]
    tc: dict[str, int] = {k: int(v) for k, v in (obj.get("truck_type_counts") or {}).items() if int(v) > 0}
    if not tc:
        return None
    old_trucks = old_spec["trucks"]
    new_trucks = new_spec["trucks"]
    if any(t not in new_trucks for t in tc):
        return None

    # Case 1: All used truck types share an identical unit weight fee in new_spec
    # (includes all homogeneous / single-truck solutions): total cost is exact from M!
    used_weight_fees = {frac(new_trucks[t].get("weight_fee", 0)) for t in tc}
    if len(used_weight_fees) == 1:
        c_u = next(iter(used_weight_fees))
        base_sum = sum(frac(new_trucks[t].get("base_fee", new_trucks[t].get("cost", 0))) * cnt for t, cnt in tc.items())
        return base_sum + c_u * total_weight_M

    # Case 2: Heterogeneous weight fees, unchanged from old_spec -> reuse verified C_exact
    fees_unchanged = all(
        t in old_trucks
        and frac(new_trucks[t].get("base_fee", new_trucks[t].get("cost", 0)))
            == frac(old_trucks[t].get("base_fee", old_trucks[t].get("cost", 0)))
        and frac(new_trucks[t].get("weight_fee", 0))
            == frac(old_trucks[t].get("weight_fee", 0))
        for t in tc
    )
    if fees_unchanged and obj.get("C_exact") is not None:
        return frac(obj["C_exact"])

    # Cannot determine exact heterogeneous cost without per-truck weight breakdown
    return None


def generate_boxpack_certificate(
    receipt: dict[str, Any],
    old_spec: dict[str, Any],
    new_spec: dict[str, Any],
    out_dir: Path,
    *,
    module_prefix: str = "BoxpackCert",
) -> dict[str, Any]:
    """Emit Challenge + Solution + Manifest for a concrete 3D-BPP instance.

    Fail-closed guards:
      1. Refuses any receipt with `receipt.get("ok") is not True` or missing verified
         `objectives` / `profile` (raises ValueError).
      2. Refuses reuse/optimality certification if `old_spec -> new_spec` introduces
         structural changes (`extra_rules`, higher `level`, `catalog` change,
         removed/shrunk trucks, `max_count` violation) — returns explicit
         `eligible_for_reuse_cert=False, claims=[]` without generating a passing cert.
      3. Never fabricates `N` or `C` from lower-bound formulas.
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    # Guard 1: Fail-closed on unverified receipt or missing verified objectives/profile
    if receipt.get("ok") is not True:
        raise ValueError(
            f"receipt_not_verified: refusing to generate certificate for receipt with ok={receipt.get('ok')!r}"
        )
    obj = receipt.get("objectives")
    if not isinstance(obj, dict) or not isinstance(obj.get("N"), int) or isinstance(obj.get("N"), bool) or obj["N"] < 1:
        raise ValueError("missing_or_invalid_verified_objectives: receipt.objectives.N must be a positive int")
    if not isinstance(obj.get("truck_type_counts"), dict) or sum(int(v) for v in obj["truck_type_counts"].values()) != obj["N"]:
        raise ValueError("invalid_truck_type_counts: must sum to verified objectives.N")
    prof = receipt.get("profile")
    if not isinstance(prof, dict) or not all(
        k in prof for k in ("alpha_max_exact", "pressure_min_exact", "clearance_max_exact")
    ):
        raise ValueError("missing_verified_layout_profile")

    # Guard 2: Structural compatibility check between old_spec and new_spec
    structural_reasons = check_structural_compatibility(old_spec, new_spec, receipt)
    if structural_reasons:
        manifest = {
            "certificate_kind": "boxpack_3d_bpp",
            "eligible_for_reuse_cert": False,
            "param_transition_mode": "structural_shift_blocked",
            "certifies_exact_optimality": False,
            "structural_reasons": structural_reasons,
            "challenge_file": None,
            "challenge_sha256": None,
            "solution_file": None,
            "claims": [],
            "summary": {
                "blocked": True,
                "structural_reasons": structural_reasons,
            },
        }
        manifest_path = out_dir / f"{module_prefix}_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return manifest

    alpha_max = frac(prof["alpha_max_exact"])
    pressure_min = frac(prof["pressure_min_exact"])
    clearance_max = frac(prof["clearance_max_exact"])

    old_p = old_spec["params"]
    new_p = new_spec["params"]
    old_alpha, old_press, old_delta = frac(old_p["alpha"]), frac(old_p["pressure"]), frac(old_p["delta"])
    new_alpha, new_press, new_delta = frac(new_p["alpha"]), frac(new_p["pressure"]), frac(new_p["delta"])

    totals = compute_boxpack_totals(new_spec)
    M: Fraction = totals["M"]
    W_max: Fraction = totals["W_max"]
    b_min: Fraction = totals["b_min"]
    c_min: Fraction = totals["c_min"]
    n_lb_weight: int = totals["n_lb_weight"]

    n_actual = int(obj["N"])
    c_actual = _compute_exact_new_cost(receipt, old_spec, new_spec, M)

    in_domain_new = (0 <= new_alpha <= 1) and (0 <= new_press) and (0 <= new_delta)
    old_tightens_new = (new_alpha <= old_alpha) and (old_press <= new_press) and (new_delta <= old_delta)
    admissible_old = (old_alpha <= alpha_max) and (pressure_min <= old_press) and (old_delta <= clearance_max)
    admissible_new = (new_alpha <= alpha_max) and (pressure_min <= new_press) and (new_delta <= clearance_max)

    certifies_opt = (
        c_actual is not None
        and in_domain_new
        and admissible_new
        and n_actual == n_lb_weight
        and n_actual >= 1
        and (c_actual == b_min * n_actual + c_min * M)
        and (b_min >= 0)
        and (W_max > 0)
    )

    ch_mod = f"{module_prefix}Challenge"
    sol_mod = f"{module_prefix}Solution"
    ch_ns = f"CoOrx.Cert.{module_prefix}.Challenge"
    sol_ns = f"CoOrx.Cert.{module_prefix}.Solution"

    claims: list[dict[str, str]] = []
    ch_body: list[str] = [
        "import Init.Data.Rat.Lemmas",
        "import BoxpackParametric",
        "",
        f"namespace {ch_ns}",
        "open Boxpack.Parametric",
        "",
        f"def instProfile : LayoutProfile := ⟨{lean_rat(alpha_max)}, {lean_rat(pressure_min)}, {lean_rat(clearance_max)}⟩",
        f"def oldParams : Params := ⟨{lean_rat(old_alpha)}, {lean_rat(old_press)}, {lean_rat(old_delta)}⟩",
        f"def newParams : Params := ⟨{lean_rat(new_alpha)}, {lean_rat(new_press)}, {lean_rat(new_delta)}⟩",
        f"def totalWeightM : Rat := {lean_rat(M)}",
        f"def maxTruckCapW : Rat := {lean_rat(W_max)}",
        f"def minBaseFeeB : Rat := {lean_rat(b_min)}",
        f"def minWeightFeeC : Rat := {lean_rat(c_min)}",
        f"def certTruckCountN : Nat := {n_actual}",
        *( [f"def certFleetCostC : Rat := {lean_rat(c_actual)}"] if c_actual is not None else [] ),
        "",
    ]

    sol_body: list[str] = [
        "import Mathlib.Tactic.Linarith",
        "import BoxpackParametric",
        "import SideTheorems",
        f"import {ch_mod}",
        "",
        f"namespace {sol_ns}",
        "open Boxpack.Parametric",
        f"open {ch_ns}",
        "",
    ]

    # Claim 1: Feasibility preservation (relaxation or margin-preserving tightening) OR certified refutation
    if in_domain_new and admissible_new:
        mode_param = "relaxation_mono" if (old_tightens_new and admissible_old) else "margin_preserving_tightening"
        ch_body.append(
            "def Claim_admissible_new : Prop := InDomain newParams ∧ Admissible instProfile newParams"
        )
        if old_tightens_new and admissible_old:
            sol_body.extend([
                "theorem proof_admissible_new : Claim_admissible_new := by",
                "  have hdom : InDomain newParams := by",
                "    dsimp [InDomain, newParams]; refine ⟨by linarith, by linarith, by linarith, by linarith⟩",
                "  have htight : Tightens oldParams newParams := by",
                "    dsimp [Tightens, oldParams, newParams]; refine ⟨by linarith, by linarith, by linarith⟩",
                "  have hold : Admissible instProfile oldParams := by",
                "    dsimp [Admissible, instProfile, oldParams]; refine ⟨by linarith, by linarith, by linarith⟩",
                "  exact ⟨hdom, admissible_mono htight hold⟩",
                "",
            ])
        else:
            sol_body.extend([
                "theorem proof_admissible_new : Claim_admissible_new := by",
                "  refine ⟨?_, ?_⟩",
                "  · dsimp [InDomain, newParams]; refine ⟨by linarith, by linarith, by linarith, by linarith⟩",
                "  · dsimp [Admissible, instProfile, newParams]; refine ⟨by linarith, by linarith, by linarith⟩",
                "",
            ])
        claims.append({
            "claim": f"{ch_ns}.Claim_admissible_new",
            "proof": f"{sol_ns}.proof_admissible_new",
        })
    else:
        mode_param = "certified_infeasible_refutation"
        ch_body.append(
            "def Claim_refute_admissible_new : Prop := ¬ Admissible instProfile newParams"
        )
        sol_body.extend([
            "theorem proof_refute_admissible_new : Claim_refute_admissible_new := by",
            "  intro h",
            "  dsimp [Admissible, instProfile, newParams] at h",
            "  rcases h with ⟨h1, h2, h3⟩",
            "  linarith",
            "",
        ])
        claims.append({
            "claim": f"{ch_ns}.Claim_refute_admissible_new",
            "proof": f"{sol_ns}.proof_refute_admissible_new",
        })

    # Claim 2: Exact concrete optimality certification (N meets M/W_max, universal integer optimality on N and C)
    if certifies_opt:
        ch_body.extend([
            "def Claim_exact_optimality : Prop :=",
            "  (totalWeightM / maxTruckCapW ≤ (certTruckCountN : Rat)) ∧",
            "  (minBaseFeeB * (certTruckCountN : Rat) + minWeightFeeC * totalWeightM = certFleetCostC) ∧",
            "  (∀ (N_cand : Nat) (C_cand : Rat),",
            "    totalWeightM ≤ (N_cand : Rat) * maxTruckCapW →",
            "    minBaseFeeB * (N_cand : Rat) + minWeightFeeC * totalWeightM ≤ C_cand →",
            "    (certTruckCountN : Rat) ≤ (N_cand : Rat) ∧ certFleetCostC ≤ C_cand)",
            "",
        ])
        prev_n = n_actual - 1
        sol_body.extend([
            "theorem proof_exact_optimality : Claim_exact_optimality := by",
            "  dsimp [Claim_exact_optimality, totalWeightM, maxTruckCapW, minBaseFeeB, minWeightFeeC, certTruckCountN, certFleetCostC]",
            "  refine ⟨by linarith, by linarith, ?_⟩",
            "  intro N_cand C_cand hcap hC",
            f"  have hlt : (({prev_n} : Nat) : Rat) < (N_cand : Rat) :=",
            "    CoOrx.SideTheorems.truck_count_pruning_sound (by linarith) hcap (by norm_num)",
            f"  have hnat_lt : ({prev_n} : Nat) < N_cand := by exact_mod_cast hlt",
            f"  have hnat_le : ({n_actual} : Nat) ≤ N_cand := hnat_lt",
            f"  have hrat_le : ({n_actual} : Rat) ≤ (N_cand : Rat) := by exact_mod_cast hnat_le",
            "  refine ⟨by exact_mod_cast hnat_le, ?_⟩",
            "  linarith",
            "",
        ])
        claims.append({
            "claim": f"{ch_ns}.Claim_exact_optimality",
            "proof": f"{sol_ns}.proof_exact_optimality",
        })

    ch_body.append(f"end {ch_ns}\n")
    sol_body.append(f"end {sol_ns}\n")

    ch_path = out_dir / f"{ch_mod}.lean"
    sol_path = out_dir / f"{sol_mod}.lean"
    ch_path.write_text("\n".join(ch_body), encoding="utf-8")
    sol_path.write_text("\n".join(sol_body), encoding="utf-8")

    manifest = {
        "certificate_kind": "boxpack_3d_bpp",
        "eligible_for_reuse_cert": True,
        "param_transition_mode": mode_param,
        "certifies_exact_optimality": certifies_opt,
        "structural_reasons": [],
        "challenge_file": str(ch_path),
        "challenge_sha256": sha256_file(ch_path),
        "solution_file": str(sol_path),
        "claims": claims,
        "summary": {
            "profile": {
                "alpha_max": str(alpha_max),
                "pressure_min": str(pressure_min),
                "clearance_max": str(clearance_max),
            },
            "old_params": {"alpha": str(old_alpha), "pressure": str(old_press), "delta": str(old_delta)},
            "new_params": {"alpha": str(new_alpha), "pressure": str(new_press), "delta": str(new_delta)},
            "M": str(M),
            "W_max": str(W_max),
            "b_min": str(b_min),
            "c_min": str(c_min),
            "N_actual": n_actual,
            "N_lb_weight": n_lb_weight,
            "C_actual": str(c_actual) if c_actual is not None else None,
            "C_actual_float": float(c_actual) if c_actual is not None else None,
        },
    }
    manifest_path = out_dir / f"{module_prefix}_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def generate_lp_dual_certificate(
    *,
    c: list[Fraction | int | str],
    A: list[list[Fraction | int | str]],
    b: list[Fraction | int | str],
    x_primal: list[Fraction | int | str],
    y_dual: list[Fraction | int | str],
    out_dir: Path,
    module_prefix: str = "LPDualCert",
) -> dict[str, Any]:
    """Generate a concrete LP/MILP Weak Duality & Optimality Certificate:
       For min c^T x s.t. A x >= b, x >= 0:
       Given y >= 0 with A^T y <= c, proves:
         1. ∀ x >= 0 with A x >= b, b^T y <= c^T x (universal dual lower bound)
         2. Concrete primal x_primal is feasible and achieves c^T x_primal = b^T y (or gap).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    c_f = [frac(v) for v in c]
    A_f = [[frac(v) for v in row] for row in A]
    b_f = [frac(v) for v in b]
    x_f = [frac(v) for v in x_primal]
    y_f = [frac(v) for v in y_dual]
    n = len(c_f)
    m = len(b_f)

    dual_obj = sum(b_f[i] * y_f[i] for i in range(m))
    primal_obj = sum(c_f[j] * x_f[j] for j in range(n))

    ch_mod = f"{module_prefix}Challenge"
    sol_mod = f"{module_prefix}Solution"
    ch_ns = f"CoOrx.Cert.{module_prefix}.Challenge"
    sol_ns = f"CoOrx.Cert.{module_prefix}.Solution"

    x_binders = " ".join(f"(x{j} : Rat)" for j in range(n))
    x_nonneg = " → ".join(f"(0 : Rat) ≤ x{j}" for j in range(n))
    row_ineqs = []
    for i in range(m):
        lhs = " + ".join(f"{lean_rat(A_f[i][j])} * x{j}" for j in range(n))
        row_ineqs.append(f"{lean_rat(b_f[i])} ≤ {lhs}")
    ax_ge_b = " → ".join(row_ineqs)
    cx_expr = " + ".join(f"{lean_rat(c_f[j])} * x{j}" for j in range(n))

    # Build explicit primal vector defs & full primal feasibility + optimality claim:
    # (∀ j, 0 ≤ x_primal_j) ∧ (∀ i, b_i ≤ (A x_primal)_i) ∧ (c^T x_primal = dualBound)
    primal_defs = "\n".join(f"def primalX{j} : Rat := {lean_rat(x_f[j])}" for j in range(n))
    primal_nonneg = " ∧ ".join(f"(0 : Rat) ≤ primalX{j}" for j in range(n))
    primal_rows = []
    for i in range(m):
        lhs_p = " + ".join(f"{lean_rat(A_f[i][j])} * primalX{j}" for j in range(n))
        primal_rows.append(f"{lean_rat(b_f[i])} ≤ {lhs_p}")
    primal_ax_ge_b = " ∧ ".join(primal_rows)
    primal_cx = " + ".join(f"{lean_rat(c_f[j])} * primalX{j}" for j in range(n))

    ch_src = f"""import Init.Data.Rat.Lemmas

namespace {ch_ns}

def dualBound : Rat := {lean_rat(dual_obj)}
{primal_defs}

def Claim_lp_weak_duality_lb : Prop :=
  ∀ {x_binders}, {x_nonneg} → {ax_ge_b} → dualBound ≤ {cx_expr}

def Claim_primal_feasible_and_optimal : Prop :=
  ({primal_nonneg}) ∧ ({primal_ax_ge_b}) ∧ ({primal_cx} = dualBound)

end {ch_ns}
"""

    hx_names = " ".join(f"hx{j}" for j in range(n))
    hrow_names = " ".join(f"hr{i}" for i in range(m))
    mul_steps = []
    for i in range(m):
        if y_f[i] > 0:
            lhs = " + ".join(f"{lean_rat(A_f[i][j])} * x{j}" for j in range(n))
            mul_steps.append(
                f"  have hmy{i} : {lean_rat(y_f[i])} * {lean_rat(b_f[i])} ≤ {lean_rat(y_f[i])} * ({lhs}) := by nlinarith"
            )
    for j in range(n):
        slack = c_f[j] - sum(A_f[i][j] * y_f[i] for i in range(m))
        if slack > 0:
            mul_steps.append(
                f"  have hsl{j} : (0 : Rat) ≤ {lean_rat(slack)} * x{j} := by nlinarith"
            )

    def _conj_linarith(count: int) -> str:
        if count == 1:
            return "by linarith"
        return "⟨" + ", ".join(["by linarith"] * count) + "⟩"

    primal_x_names = " ".join(f"primalX{j}" for j in range(n))
    sol_src = f"""import Mathlib.Tactic.Linarith
import {ch_mod}

namespace {sol_ns}
open {ch_ns}

theorem proof_lp_weak_duality_lb : Claim_lp_weak_duality_lb := by
  intro {" ".join(f"x{j}" for j in range(n))} {hx_names} {hrow_names}
  dsimp [dualBound]
{chr(10).join(mul_steps)}
  linarith

theorem proof_primal_feasible_and_optimal : Claim_primal_feasible_and_optimal := by
  unfold Claim_primal_feasible_and_optimal dualBound {primal_x_names}
  exact ⟨{_conj_linarith(n)}, {_conj_linarith(m)}, by linarith⟩

end {sol_ns}
"""

    ch_path = out_dir / f"{ch_mod}.lean"
    sol_path = out_dir / f"{sol_mod}.lean"
    ch_path.write_text(ch_src, encoding="utf-8")
    sol_path.write_text(sol_src, encoding="utf-8")

    # Always require BOTH weak duality AND primal feasibility+optimality so an
    # infeasible primal vector can NEVER pass silently!
    claims = [
        {"claim": f"{ch_ns}.Claim_lp_weak_duality_lb", "proof": f"{sol_ns}.proof_lp_weak_duality_lb"},
        {"claim": f"{ch_ns}.Claim_primal_feasible_and_optimal", "proof": f"{sol_ns}.proof_primal_feasible_and_optimal"},
    ]

    primal_feasible = (
        all(v >= 0 for v in x_f)
        and all(sum(A_f[i][j] * x_f[j] for j in range(n)) >= b_f[i] for i in range(m))
    )
    manifest = {
        "certificate_kind": "lp_milp_weak_duality",
        "challenge_file": str(ch_path),
        "challenge_sha256": sha256_file(ch_path),
        "solution_file": str(sol_path),
        "claims": claims,
        "summary": {
            "dual_bound": str(dual_obj),
            "primal_obj": str(primal_obj),
            "primal_feasible": primal_feasible,
            "exact_optimal": primal_feasible and (primal_obj == dual_obj),
        },
    }
    (out_dir / f"{module_prefix}_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def generate_vrp_capacity_certificate(
    *,
    demands: list[Fraction | int | str],
    capacity_Q: Fraction | int | str,
    vehicles_K: int,
    out_dir: Path,
    module_prefix: str = "VRPCapCert",
) -> dict[str, Any]:
    """Generate a concrete CVRP Capacity Lower Bound Certificate: ⌈∑ d_i / Q⌉ ≤ K'."""
    out_dir.mkdir(parents=True, exist_ok=True)
    D = sum(frac(d) for d in demands)
    Q = frac(capacity_Q)
    k_lb = ceil_frac(D / Q)
    assert vehicles_K >= k_lb, f"vehicles_K={vehicles_K} < k_lb={k_lb}"

    ch_mod = f"{module_prefix}Challenge"
    sol_mod = f"{module_prefix}Solution"
    ch_ns = f"CoOrx.Cert.{module_prefix}.Challenge"
    sol_ns = f"CoOrx.Cert.{module_prefix}.Solution"
    prev_k = k_lb - 1

    ch_src = f"""import Init.Data.Rat.Lemmas

namespace {ch_ns}

def totalDemandD : Rat := {lean_rat(D)}
def vehicleCapQ : Rat := {lean_rat(Q)}
def lbVehicles : Nat := {k_lb}
def solVehicles : Nat := {vehicles_K}

def Claim_vrp_capacity_lb : Prop :=
  (totalDemandD / vehicleCapQ ≤ (solVehicles : Rat)) ∧
  (∀ (K_cand : Nat), totalDemandD ≤ (K_cand : Rat) * vehicleCapQ → lbVehicles ≤ K_cand)

end {ch_ns}
"""

    sol_src = f"""import Mathlib.Tactic.Linarith
import SideTheorems
import {ch_mod}

namespace {sol_ns}
open {ch_ns}

theorem proof_vrp_capacity_lb : Claim_vrp_capacity_lb := by
  dsimp [Claim_vrp_capacity_lb, totalDemandD, vehicleCapQ, lbVehicles, solVehicles]
  refine ⟨by linarith, ?_⟩
  intro K_cand hcap
  have hlt : (({prev_k} : Nat) : Rat) < (K_cand : Rat) :=
    CoOrx.SideTheorems.truck_count_pruning_sound (by linarith) hcap (by norm_num)
  have hnat : ({prev_k} : Nat) < K_cand := by exact_mod_cast hlt
  exact hnat

end {sol_ns}
"""

    ch_path = out_dir / f"{ch_mod}.lean"
    sol_path = out_dir / f"{sol_mod}.lean"
    ch_path.write_text(ch_src, encoding="utf-8")
    sol_path.write_text(sol_src, encoding="utf-8")
    claims = [{"claim": f"{ch_ns}.Claim_vrp_capacity_lb", "proof": f"{sol_ns}.proof_vrp_capacity_lb"}]
    manifest = {
        "certificate_kind": "vrp_capacity_lb",
        "challenge_file": str(ch_path),
        "challenge_sha256": sha256_file(ch_path),
        "solution_file": str(sol_path),
        "claims": claims,
        "summary": {"total_demand": str(D), "Q": str(Q), "k_lb": k_lb, "sol_K": vehicles_K},
    }
    (out_dir / f"{module_prefix}_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def generate_scheduling_makespan_certificate(
    *,
    proc_times: list[Fraction | int | str],
    num_machines: int,
    makespan_sol: Fraction | int | str,
    out_dir: Path,
    module_prefix: str = "SchedMakespanCert",
) -> dict[str, Any]:
    """Generate a concrete Parallel-Machine Scheduling Makespan Lower Bound Certificate:
       For any valid schedule with C_max >= p_j (all j) and m * C_max >= ∑ p_j:
       max(max_j p_j, (∑ p_j) / m) ≤ C_max.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    ps = [frac(p) for p in proc_times]
    m = int(num_machines)
    c_sol = frac(makespan_sol)
    p_max = max(ps)
    p_sum = sum(ps)
    avg_lb = p_sum / m
    lb = max(p_max, avg_lb)

    ch_mod = f"{module_prefix}Challenge"
    sol_mod = f"{module_prefix}Solution"
    ch_ns = f"CoOrx.Cert.{module_prefix}.Challenge"
    sol_ns = f"CoOrx.Cert.{module_prefix}.Solution"

    ch_src = f"""import Init.Data.Rat.Lemmas

namespace {ch_ns}

def maxJobTime : Rat := {lean_rat(p_max)}
def sumJobTime : Rat := {lean_rat(p_sum)}
def numMachines : Rat := {lean_rat(m)}
def makespanLB : Rat := {lean_rat(lb)}
def solMakespan : Rat := {lean_rat(c_sol)}

def Claim_makespan_lb_sound : Prop :=
  (makespanLB ≤ solMakespan) ∧
  (∀ (C_cand : Rat),
    maxJobTime ≤ C_cand →
    sumJobTime ≤ numMachines * C_cand →
    makespanLB ≤ C_cand)

end {ch_ns}
"""

    sol_src = f"""import Mathlib.Tactic.Linarith
import {ch_mod}

namespace {sol_ns}
open {ch_ns}

theorem proof_makespan_lb_sound : Claim_makespan_lb_sound := by
  dsimp [Claim_makespan_lb_sound, maxJobTime, sumJobTime, numMachines, makespanLB, solMakespan]
  refine ⟨by linarith, ?_⟩
  intro C_cand hmax havg
  linarith

end {sol_ns}
"""

    ch_path = out_dir / f"{ch_mod}.lean"
    sol_path = out_dir / f"{sol_mod}.lean"
    ch_path.write_text(ch_src, encoding="utf-8")
    sol_path.write_text(sol_src, encoding="utf-8")
    claims = [{"claim": f"{ch_ns}.Claim_makespan_lb_sound", "proof": f"{sol_ns}.proof_makespan_lb_sound"}]
    manifest = {
        "certificate_kind": "scheduling_makespan_lb",
        "challenge_file": str(ch_path),
        "challenge_sha256": sha256_file(ch_path),
        "solution_file": str(sol_path),
        "claims": claims,
        "summary": {
            "p_max": str(p_max),
            "p_sum": str(p_sum),
            "m": m,
            "makespan_lb": str(lb),
            "sol_makespan": str(c_sol),
            "proven_optimal": c_sol == lb,
        },
    }
    (out_dir / f"{module_prefix}_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def audit_generated_certificate(
    manifest: dict[str, Any],
    *,
    deps: list[tuple[Path, str | None]],
    base_dir: Path = DEFAULT_LEAN_BASE,
    use_bwrap: bool = True,
    work_root: Path | None = None,
    dep_cache_dir: Path | None = None,
) -> ComparatorReceipt:
    claims = [ClaimSpec(c["claim"], c["proof"]) for c in manifest["claims"]]
    return compare_challenge_solution(
        Path(manifest["challenge_file"]),
        Path(manifest["solution_file"]),
        claims,
        expected_challenge_sha256=manifest["challenge_sha256"],
        deps=deps,
        base_dir=base_dir,
        use_bwrap=use_bwrap,
        run_kernel_audit=True,
        work_root=work_root,
        dep_cache_dir=dep_cache_dir,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Auto-instantiated OR Lean 4 certificate generator + bwrap auditor")
    ap.add_argument("--receipt", required=True, type=Path, help="exact_verifier.py JSON receipt")
    ap.add_argument("--old-spec", required=True, type=Path, help="Old problem spec JSON")
    ap.add_argument("--new-spec", required=True, type=Path, help="New problem spec JSON")
    ap.add_argument("--out-dir", required=True, type=Path, help="Output directory for generated .lean + manifest")
    ap.add_argument("--boxpack-parametric", type=Path, default=Path(os.environ.get("CO_ORX_BOXPACK_DIR", str(Path.home() / "co-side-refs" / "boxpack-harness"))) / "lean" / "Parametric.lean")
    ap.add_argument("--side-theorems", type=Path, default=Path(__file__).resolve().parent / "SideTheorems.lean")
    ap.add_argument("--base", type=Path, default=DEFAULT_LEAN_BASE)
    ap.add_argument("--module-prefix", default="BoxpackCert")
    ap.add_argument("--verify", action="store_true", help="Immediately compile & audit via lean_comparator in bwrap")
    ap.add_argument("--dep-cache-dir", type=Path, default=None, help="Optional SHA-256 dep .olean cache dir")
    ap.add_argument("--no-bwrap", action="store_true")
    args = ap.parse_args(argv)

    receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    old_spec = json.loads(args.old_spec.read_text(encoding="utf-8"))
    new_spec = json.loads(args.new_spec.read_text(encoding="utf-8"))

    manifest = generate_boxpack_certificate(
        receipt, old_spec, new_spec, args.out_dir, module_prefix=args.module_prefix
    )
    out_obj: dict[str, Any] = {"manifest": manifest}

    if args.verify:
        if manifest.get("eligible_for_reuse_cert") is False:
            out_obj["audit"] = {
                "ok": False,
                "violations": ["structural_shift_blocked"] + manifest.get("structural_reasons", []),
            }
            print(json.dumps(out_obj, indent=2, ensure_ascii=False))
            return 2
        # Prepare properly named BoxpackParametric.lean copy in out_dir/deps
        dep_dir = args.out_dir / "_deps"
        dep_dir.mkdir(parents=True, exist_ok=True)
        bp_dst = dep_dir / "BoxpackParametric.lean"
        st_dst = dep_dir / "SideTheorems.lean"
        bp_dst.write_bytes(args.boxpack_parametric.read_bytes())
        st_dst.write_bytes(args.side_theorems.read_bytes())
        deps = [
            (bp_dst, sha256_file(bp_dst)),
            (st_dst, sha256_file(st_dst)),
        ]
        cmp_rec = audit_generated_certificate(
            manifest,
            deps=deps,
            base_dir=args.base,
            use_bwrap=not args.no_bwrap,
            work_root=args.out_dir / "_work",
            dep_cache_dir=args.dep_cache_dir,
        )
        out_obj["audit"] = cmp_rec.to_dict()
        print(json.dumps(out_obj, indent=2, ensure_ascii=False))
        return 0 if cmp_rec.ok else 1

    print(json.dumps(out_obj, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
