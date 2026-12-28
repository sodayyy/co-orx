#!/usr/bin/env python3
"""OR-Dedicated Continuous Automated Experiment Loop (Proposal B Prototype — Route B1 Sidecar).

Sits cleanly on top of `co-orx` (`orx lean check`, `orx solver`, `exact_verifier.py`,
`::orx::` signals, JSONL cost ledger) with ZERO `orx.db` schema changes and ZERO
`FROZEN.md` protocol changes.

Architecture layers:
  1. OR-General Core Engine (problem-agnostic):
       - RuleDiffAnalyzer: classifies `(old_spec, new_spec)` rule shifts into
         `identical | param_relax | param_tighten | fee_homogeneous |
          fee_heterogeneous | structural_new_rule`.
       - ExactParetoFrontier: exact `Fraction`-based non-dominated front tracker
         with strict `verified=True` gating & exact 2D hypervolume computation.
       - BudgetTracker: total-overhead budget controller (`lean + verify + adapt +
         repair + solve + retry`) under fixed wall-clock budget.
       - OrxSignalEmitter: emits 100% `FROZEN.md` / `orx-signals`-compliant
         `::orx::` frames (`plan`, `phase`, `step`, `of`, `unit`, `t`, `m`, `row`),
         using `null` for objectives whenever `verified=0` (anti-pollution).
       - CostLedger: unified append-only JSONL ledger matching `orx solver`/`orx lean`.
       - ORDomainAdapter (ABC): clean 5-method plug-in boundary generalizing to
         3D-BPP, CVRPTW/VRP, MILP, and Job-Shop Scheduling.
  2. Trusted Anti-Cheat & Lean 4 Kernel Gate:
       - Pins SHA-256 of immutable `exact_verifier.py` and every shift's `spec.json`.
       - Runs `orx lean` inside `bwrap` RO-mount against `$CO_ORX_LEAN_BASE` to certify
         `SideTheorems.lean` (`#print axioms` audited, zero `sorry`). Fail-closed.
  3. 3D-BPP Multi-Solver Domain Plugin (`BoxpackDomainAdapter`):
       - Dispatches `internal:block_search`, `internal:constrained_ep`, and C++
         `packingsolver:boxstacks(aware, HiGHS)` under one independent exact verifier.
       - Tiered Adaptation Router:
           Tier 1: Lean certificate skip-rerun / Proven Optimal early stop
           Tier 2: Box-swap local repair (if violation closure <= 4)
           Tier 3: Multi-archive Truck-level Rebuild (freezes clean trucks, repacks dirty subset)
           Tier 4: Conflict-decomposed Multi-Solver Portfolio Cold Rewrite
"""
from __future__ import annotations

import abc
import argparse
import copy
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

# Existing read-only side-exploration assets (never mutated)
ENGINE_ROOT = Path(__file__).resolve().parents[1]
CO_ORX_SIDE_ROOT = ENGINE_ROOT.parent
VERIFIER_DIR = ENGINE_ROOT / "verifier"
ADAPTERS_DIR = ENGINE_ROOT / "adapters"
BOXPACK_REFS = Path(os.environ.get("CO_ORX_BOXPACK_DIR", str(Path.home() / "co-side-refs" / "boxpack-harness")))
ORX_BIN_DEFAULT = Path(os.environ.get("CO_ORX_BIN", shutil.which("orx") or str(Path.home() / "co-orx-target" / "debug" / "orx")))
LEAN_BASE_DEFAULT = Path(os.environ.get("CO_ORX_LEAN_BASE", str(Path.home() / "co-lean-env" / "mathlib_verify")))
SIDE_THEOREMS_PATH = ENGINE_ROOT / "formal" / "SideTheorems.lean"
SIDE_THEOREMS_CHALLENGE_PATH = ENGINE_ROOT / "formal" / "SideTheoremsChallenge.lean"
PARAMETRIC_LEAN_PATH = BOXPACK_REFS / "lean" / "Parametric.lean"
VERIFIER_PATH = VERIFIER_DIR / "exact_verifier.py"

if str(ENGINE_ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT / "core"))
from pareto import filter_non_dominated_2d  # noqa: E402

sys.path.insert(0, str(VERIFIER_DIR))
sys.path.insert(0, str(ADAPTERS_DIR))
sys.path.insert(0, str(BOXPACK_REFS))

from exact_verifier import load_catalog_csv, load_trucks_csv, sha256_bytes, sha256_file, verify_candidate
from internal_solver_adapter import (
    build_truck_types,
    expand_spec_items,
    fleet_legacy_to_v2,
    sort_items,
)
from packingsolver_adapter import run_packingsolver
from src import block_search, constrained_ep, pack_lib


def now_epoch_ms() -> int:
    return int(time.time() * 1000)


def canonical_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


# =============================================================================
# 1. OR-GENERAL CORE ENGINE (PROBLEM-AGNOSTIC ABSTRACTIONS)
# =============================================================================


@dataclass
class ShiftAnalysis:
    """Semantic classification of a rule transition `old_spec -> new_spec`."""

    shift_class: str  # identical | param_relax | param_tighten | fee_homogeneous | fee_heterogeneous | structural_new_rule
    sub_tags: list[str]
    param_changes: dict[str, tuple[str, str]]
    fee_changed: bool
    is_homogeneous_fee: bool
    added_rules: list[dict[str, Any]]
    removed_rules: list[dict[str, Any]]
    feasible_set_unchanged: bool
    recommended_tier: str
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "shift_class": self.shift_class,
            "sub_tags": self.sub_tags,
            "param_changes": {k: {"old": v[0], "new": v[1]} for k, v in self.param_changes.items()},
            "fee_changed": self.fee_changed,
            "is_homogeneous_fee": self.is_homogeneous_fee,
            "added_rules": self.added_rules,
            "removed_rules": self.removed_rules,
            "feasible_set_unchanged": self.feasible_set_unchanged,
            "recommended_tier": self.recommended_tier,
            "rationale": self.rationale,
        }


class RuleDiffAnalyzer:
    """Classifies `(old_spec, new_spec)` rule transitions for automated routing.

    Monotonicity rules for parameterized L0-L4 constraints:
      - `pressure` (upper bound on top pressure): increasing is RELAX, decreasing is TIGHTEN.
      - `alpha` (minimum support ratio): decreasing is RELAX, increasing is TIGHTEN.
      - `delta` (top clearance): decreasing is RELAX, increasing is TIGHTEN.
      - `level` (L0..L4 nested set): decreasing is RELAX, increasing is TIGHTEN.
    """

    RELAX_WHEN_LARGER = {"pressure"}
    RELAX_WHEN_SMALLER = {"alpha", "delta"}

    @classmethod
    def analyze(cls, old_spec: dict[str, Any], new_spec: dict[str, Any]) -> ShiftAnalysis:
        sub_tags: list[str] = []
        param_changes: dict[str, tuple[str, str]] = {}

        # 1. Level check
        old_lvl, new_lvl = int(old_spec.get("level", 4)), int(new_spec.get("level", 4))
        param_relaxed = False
        param_tightened = False
        if old_lvl != new_lvl:
            param_changes["level"] = (str(old_lvl), str(new_lvl))
            if new_lvl < old_lvl:
                param_relaxed = True
            else:
                param_tightened = True

        # 2. Numeric params check (exact Fraction comparison)
        old_p = old_spec.get("params", {})
        new_p = new_spec.get("params", {})
        for key in sorted(set(old_p.keys()) | set(new_p.keys())):
            ov, nv = str(old_p.get(key, "")), str(new_p.get(key, ""))
            if ov == nv:
                continue
            param_changes[key] = (ov, nv)
            try:
                of, nf = Fraction(ov), Fraction(nv)
                if key in cls.RELAX_WHEN_LARGER:
                    if nf > of:
                        param_relaxed = True
                    elif nf < of:
                        param_tightened = True
                elif key in cls.RELAX_WHEN_SMALLER:
                    if nf < of:
                        param_relaxed = True
                    elif nf > of:
                        param_tightened = True
                else:
                    param_tightened = True
            except Exception:
                param_tightened = True

        # 3. Structural extra_rules diff
        old_rules = old_spec.get("extra_rules", [])
        new_rules = new_spec.get("extra_rules", [])
        old_rule_keys = {canonical_json_bytes(r).decode("utf-8"): r for r in old_rules}
        new_rule_keys = {canonical_json_bytes(r).decode("utf-8"): r for r in new_rules}
        added_rules = [r for k, r in new_rule_keys.items() if k not in old_rule_keys]
        removed_rules = [r for k, r in old_rule_keys.items() if k not in new_rule_keys]
        structural_changed = bool(added_rules or removed_rules)

        # Also check catalog or truck geometry/capacity mutations
        catalog_changed = old_spec.get("catalog") != new_spec.get("catalog")
        geom_changed = False
        fee_changed = False
        old_tr = old_spec.get("trucks", {})
        new_tr = new_spec.get("trucks", {})
        if set(old_tr.keys()) != set(new_tr.keys()):
            geom_changed = True
            fee_changed = True
        else:
            for tn in old_tr:
                ot, nt = old_tr[tn], new_tr[tn]
                if ot["dims"] != nt["dims"] or ot["cap_weight"] != nt["cap_weight"] or ot.get("max_count") != nt.get("max_count"):
                    geom_changed = True
                if Fraction(str(ot.get("base_fee", 0))) != Fraction(str(nt.get("base_fee", 0))) or Fraction(
                    str(ot.get("weight_fee", 0))
                ) != Fraction(str(nt.get("weight_fee", 0))):
                    fee_changed = True

        # Check whether new_spec has homogeneous linear fees across all truck types
        fee_tuples = {
            (Fraction(str(t.get("base_fee", 0))), Fraction(str(t.get("weight_fee", 0))))
            for t in new_tr.values()
        }
        is_homog_fee = len(fee_tuples) == 1 and all(b >= 0 and c >= 0 for b, c in fee_tuples)

        feasible_unchanged = not (param_changes or structural_changed or catalog_changed or geom_changed)

        # Build sub-tags
        if param_relaxed and not param_tightened:
            sub_tags.append("param_relax")
        if param_tightened:
            sub_tags.append("param_tighten")
        if fee_changed:
            sub_tags.append("fee_homogeneous" if is_homog_fee else "fee_heterogeneous")
        if structural_changed or catalog_changed or geom_changed:
            sub_tags.append("structural_new_rule")

        # Primary shift class & recommended entry tier
        if structural_changed or catalog_changed or geom_changed:
            shift_class = "structural_new_rule"
            recommended_tier = "tier2_diagnosis_to_tiered_repair"
            rationale = (
                f"Structural rule delta (added={[r.get('type') for r in added_rules]}, "
                f"removed={[r.get('type') for r in removed_rules]}); "
                "must verify archive via exact_verifier and route box_swap -> truck_rebuild -> portfolio_cold_rewrite."
            )
        elif param_tightened:
            shift_class = "param_tighten"
            recommended_tier = "tier2_diagnosis_to_tiered_repair"
            rationale = f"Constraint tightened ({param_changes}); replay archive to check margin violations."
        elif param_relaxed and not fee_changed:
            shift_class = "param_relax"
            recommended_tier = "tier1_lean_param_relax_reuse"
            rationale = (
                f"Monotonic parameter relaxation ({param_changes}); Lean Thm3 (`chain_pressure_relax_and_refute`) "
                "certifies feasibility preservation with zero solver rerun."
            )
        elif fee_changed and feasible_unchanged:
            if is_homog_fee:
                shift_class = "fee_homogeneous"
                recommended_tier = "tier1_lean_homogeneous_fee_optimal"
                rationale = (
                    "Feasible set identical & uniform linear fee (b>=0, c>=0); Lean Thm1 "
                    "(`homogeneous_linear_fee_preserves_min`) + Thm2/Thm4 certify N-optimal layout is globally C-optimal."
                )
            else:
                shift_class = "fee_heterogeneous"
                recommended_tier = "tier1_archive_reprice_then_pareto_search"
                rationale = (
                    "Feasible set identical with heterogeneous tariff shift; re-verify archive under new costs "
                    "and search unrepresented (N, C) Pareto tradeoffs."
                )
        elif param_relaxed and fee_changed:
            shift_class = "fee_homogeneous" if is_homog_fee else "fee_heterogeneous"
            recommended_tier = "tier1_archive_reprice_then_pareto_search"
            rationale = "Combined relaxation + fee shift; replay archive and explore Pareto front."
        else:
            shift_class = "identical"
            recommended_tier = "tier1_zero_cost_reuse"
            rationale = "Specs are identical; zero-cost reuse."

        return ShiftAnalysis(
            shift_class=shift_class,
            sub_tags=sub_tags,
            param_changes=param_changes,
            fee_changed=fee_changed,
            is_homogeneous_fee=is_homog_fee,
            added_rules=added_rules,
            removed_rules=removed_rules,
            feasible_set_unchanged=feasible_unchanged,
            recommended_tier=recommended_tier,
            rationale=rationale,
        )


@dataclass
class VerifiedPoint:
    """A single independently verified feasible solution on or archived near the Pareto front."""

    point_id: str
    rule_id: str
    solver_id: str
    strategy: str
    n_trucks: int
    c_exact: Fraction
    c_float: float
    truck_type_counts: dict[str, int]
    spec_sha256: str
    candidate_sha256: str
    verifier_sha256: str
    profile: dict[str, str]
    wall_ms: float
    provenance_note: str
    candidate: dict[str, Any] = field(repr=False)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "point_id": self.point_id,
            "rule_id": self.rule_id,
            "solver_id": self.solver_id,
            "strategy": self.strategy,
            "N": self.n_trucks,
            "C_exact": str(self.c_exact),
            "C_float": round(self.c_float, 4),
            "truck_type_counts": self.truck_type_counts,
            "spec_sha256": self.spec_sha256,
            "candidate_sha256": self.candidate_sha256,
            "verifier_sha256": self.verifier_sha256,
            "profile": self.profile,
            "wall_ms": round(self.wall_ms, 2),
            "provenance_note": self.provenance_note,
        }


class ExactParetoFrontier:
    """Exact rational 2D minimization Pareto front for `(N, C)` with strict verification gating."""

    # Fixed paper reference point for 2D hypervolume comparison across 300-item shifts:
    # N_ref = 10 trucks, C_ref = 5000 CNY (strictly worse than any feasible 300-item solution).
    DEFAULT_REF_N = Fraction(10)
    DEFAULT_REF_C = Fraction(5000)

    def __init__(self, ref_n: Fraction = DEFAULT_REF_N, ref_c: Fraction = DEFAULT_REF_C) -> None:
        self.ref_n = ref_n
        self.ref_c = ref_c
        self.points: list[VerifiedPoint] = []
        self.rejected_unverified: int = 0
        self.dominated_discarded: int = 0

    @staticmethod
    def dominates(a: VerifiedPoint, b: VerifiedPoint) -> bool:
        """True iff `a` weakly dominates `b` on both (N, C) and strictly improves at least one."""
        return (a.n_trucks <= b.n_trucks and a.c_exact <= b.c_exact) and (
            a.n_trucks < b.n_trucks or a.c_exact < b.c_exact
        )

    def try_add(self, pt: VerifiedPoint, *, verified: bool) -> bool:
        """Admit a point ONLY if independently verified and non-dominated (via shared core/pareto.py)."""
        if not verified:
            self.rejected_unverified += 1
            return False
        if any(p.n_trucks == pt.n_trucks and p.c_exact == pt.c_exact for p in self.points):
            self.dominated_discarded += 1
            return False
        prev_len = len(self.points)
        new_front = filter_non_dominated_2d(
            [*self.points, pt],
            key_fn=lambda p: (p.n_trucks, p.c_exact),
        )
        admitted = any(p is pt for p in new_front)
        self.dominated_discarded += (prev_len + 1) - len(new_front)
        self.points = new_front
        return admitted

    def hypervolume(self) -> tuple[Fraction, float]:
        """Exact 2D hypervolume dominated by the Pareto front w.r.t. `(ref_n, ref_c)`."""
        if not self.points:
            return Fraction(0), 0.0
        # Points are sorted by ascending N, so C is strictly descending across non-dominated front.
        hv = Fraction(0)
        prev_c = self.ref_c
        for pt in self.points:
            n_f = Fraction(pt.n_trucks)
            if n_f < self.ref_n and pt.c_exact < prev_c:
                hv += (self.ref_n - n_f) * (prev_c - pt.c_exact)
                prev_c = pt.c_exact
        return hv, float(hv)

    def best_n(self) -> int | None:
        return min((p.n_trucks for p in self.points), default=None)

    def best_c(self) -> float | None:
        return min((p.c_float for p in self.points), default=None)

    def summary_dict(self) -> dict[str, Any]:
        hv_exact, hv_float = self.hypervolume()
        return {
            "size": len(self.points),
            "best_N": self.best_n(),
            "best_C": round(self.best_c(), 4) if self.best_c() is not None else None,
            "hypervolume_exact": str(hv_exact),
            "hypervolume_float": round(hv_float, 2),
            "ref_point": {"N": int(self.ref_n), "C": float(self.ref_c)},
            "rejected_unverified": self.rejected_unverified,
            "dominated_discarded": self.dominated_discarded,
            "points": [p.to_public_dict() for p in self.points],
        }


class BudgetTracker:
    """Wall-clock total-overhead budget controller (adapt + lean + solve + verify + repair)."""

    def __init__(self, budget_s: float) -> None:
        self.budget_ms = budget_s * 1000.0
        self.start_perf = time.perf_counter()
        self.phase_ms: dict[str, float] = defaultdict(float)

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.start_perf) * 1000.0

    def remaining_ms(self) -> float:
        return max(0.0, self.budget_ms - self.elapsed_ms())

    def remaining_s(self) -> float:
        return self.remaining_ms() / 1000.0

    def exhausted(self, reserve_ms: float = 50.0) -> bool:
        return self.remaining_ms() <= reserve_ms

    def record_phase(self, phase: str, wall_ms: float) -> None:
        self.phase_ms[phase] += wall_ms

    def snapshot(self) -> dict[str, Any]:
        return {
            "budget_ms": round(self.budget_ms, 1),
            "elapsed_ms": round(self.elapsed_ms(), 1),
            "remaining_ms": round(self.remaining_ms(), 1),
            "phase_breakdown_ms": {k: round(v, 2) for k, v in sorted(self.phase_ms.items())},
        }


class CostLedger:
    """Append-only JSONL ledger matching `orx solver` / `orx lean` schema."""

    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rows: list[dict[str, Any]] = []

    def append(
        self,
        *,
        strategy: str,
        rule_id: str,
        phase: str,
        solver_id: str,
        start_ms: int,
        end_ms: int,
        wall_ms: float,
        status: str,
        verified: bool | None,
        n_trucks: int | None = None,
        fleet_cost: float | None = None,
        violation_count: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        row = {
            "run_id": self.run_id,
            "strategy": strategy,
            "rule_id": rule_id,
            "phase": phase,
            "solver_id": solver_id,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "wall_ms": round(wall_ms, 2),
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd_micro": 0,
            "status": status,
            "verified": verified,
            "n_trucks": n_trucks if verified else None,
            "fleet_cost": round(fleet_cost, 4) if (verified and fleet_cost is not None) else None,
            "violation_count": violation_count,
            "note": note,
        }
        self.rows.append(row)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


class OrxSignalEmitter:
    """Emits `FROZEN.md` / `orx-signals`-compliant `::orx:: ` JSON lines.

    Guarantees zero `orx-signals` diagnostics:
      - Only reserved top-level keys (`plan`, `phase`, `step`, `of`, `unit`, `t`, `m`, `row`).
      - Never emits booleans in `m` (integers `1`/`0` or strings only).
      - Monotonic `step` per `phase`; omits `step` on `row` frames to avoid `conflicting_report`.
      - Emits `null` for objective scalars (`truck_count`, `fleet_cost`) whenever `verified == 0`.
    """

    def __init__(self, emit_stdout: bool = True, log_path: Path | None = None) -> None:
        self.emit_stdout = emit_stdout
        self.log_path = log_path
        self.t0 = time.perf_counter()
        self.step_by_phase: dict[str, int] = defaultdict(int)
        self.lines: list[str] = []
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("", encoding="utf-8")

    def _emit(self, payload: dict[str, Any]) -> None:
        line = "::orx:: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.lines.append(line)
        if self.emit_stdout:
            print(line, flush=True)
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def declare_plan(self, stages: list[dict[str, Any]]) -> None:
        self._emit({"plan": stages})

    def emit_step(self, phase: str, of: int | None, unit: str, metrics: dict[str, Any]) -> None:
        self.step_by_phase[phase] += 1
        frame: dict[str, Any] = {
            "phase": phase,
            "step": self.step_by_phase[phase],
            "unit": unit,
            "t": round(time.perf_counter() - self.t0, 3),
            "m": metrics,
        }
        if of is not None:
            frame["of"] = of
        self._emit(frame)

    def emit_row(self, table: str, cells: dict[str, Any]) -> None:
        self._emit({
            "row": table,
            "t": round(time.perf_counter() - self.t0, 3),
            "m": cells,
        })


class ORDomainAdapter(abc.ABC):
    """OR-general 5-method plug-in boundary (generalizes to 3D-BPP, CVRPTW/VRP, MILP, Scheduling)."""

    @abc.abstractmethod
    def verify(self, candidate: dict[str, Any], spec: dict[str, Any], spec_sha256: str) -> dict[str, Any]:
        """Run independent exact verifier with pinned SHA-256."""

    @abc.abstractmethod
    def compute_exact_bounds(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Compute mathematically sound exact rational lower bounds `(N_lb, C_lb)`."""

    @abc.abstractmethod
    def check_lean_certificate(
        self,
        shift: ShiftAnalysis,
        old_spec: dict[str, Any],
        new_spec: dict[str, Any],
        archive: list[VerifiedPoint],
        lean_receipt: dict[str, Any],
    ) -> dict[str, Any]:
        """Apply formally verified Lean theorems to certify reuse or Proven Optimal early stop."""

    @abc.abstractmethod
    def try_local_repair(
        self,
        spec: dict[str, Any],
        spec_sha256: str,
        archive: list[VerifiedPoint],
        budget: BudgetTracker,
        *,
        rule_id: str = "UNKNOWN",
        strategy_label: str = "reuse",
    ) -> dict[str, Any]:
        """Execute tiered local repair (`box_swap` -> `truck_rebuild`) guided by `violation_witness`."""

    @abc.abstractmethod
    def solve_portfolio(
        self,
        spec: dict[str, Any],
        spec_sha256: str,
        rule_id: str,
        budget: BudgetTracker,
        frontier: ExactParetoFrontier,
        *,
        rule_aware: bool = True,
        time_cap_s: float = 4.0,
    ) -> list[VerifiedPoint]:
        """Dispatch multi-solver portfolio within budget to discover non-dominated Pareto points."""


# =============================================================================
# 2. TRUSTED LEAN 4 KERNEL GATE (PALOMAR DUAL-LAYER `orx lean compare` IN `bwrap`)
# =============================================================================


REQUIRED_LEAN_CLAIMS = [
    ("CoOrx.SideTheoremsChallenge.Claim_transferLB", "CoOrx.SideTheorems.transferLB"),
    (
        "CoOrx.SideTheoremsChallenge.Claim_homogeneous_linear_fee_preserves_min",
        "CoOrx.SideTheorems.homogeneous_linear_fee_preserves_min",
    ),
    (
        "CoOrx.SideTheoremsChallenge.Claim_heterogeneous_fee_lb_sound",
        "CoOrx.SideTheorems.heterogeneous_fee_lb_sound",
    ),
    (
        "CoOrx.SideTheoremsChallenge.Claim_chain_pressure_relax_and_refute",
        "CoOrx.SideTheorems.chain_pressure_relax_and_refute",
    ),
    (
        "CoOrx.SideTheoremsChallenge.Claim_truck_count_pruning_sound",
        "CoOrx.SideTheorems.truck_count_pruning_sound",
    ),
]
REQUIRED_LEAN_THEOREMS = [proof for _, proof in REQUIRED_LEAN_CLAIMS]


def run_real_lean_gate(
    out_dir: Path,
    ledger: CostLedger,
    budget: BudgetTracker,
    *,
    orx_bin: Path = ORX_BIN_DEFAULT,
    lean_base: Path = LEAN_BASE_DEFAULT,
    skip_lean: bool = False,
) -> dict[str, Any]:
    """Invoke compiled `orx lean compare` (AuditDriver || KernelAudit in split-RO `bwrap`).

    Fail-closed: if `skip_lean=True` or `orx lean compare` returns non-zero or `kernel_ok` is
    not True or any claim fails, returns `ok=False` and DISABLES all Lean early-stops!
    """
    if skip_lean:
        return {
            "ok": False,
            "kernel_ok": False,
            "isolation": "disabled",
            "wall_ms": 0.0,
            "theorems_audited": {},
            "violations": ["lean_gate_disabled_by_flag"],
        }

    # Copy Parametric.lean as BoxpackParametric.lean (expected import name)
    lean_work = out_dir / "lean_inputs"
    lean_work.mkdir(parents=True, exist_ok=True)
    dep_copy = lean_work / "BoxpackParametric.lean"
    dep_copy.write_bytes(PARAMETRIC_LEAN_PATH.read_bytes())
    challenge_sha = sha256_file(SIDE_THEOREMS_CHALLENGE_PATH)
    dep_cache_dir = Path(os.environ.get("CO_ORX_DEP_CACHE_DIR", str(out_dir / "lean_dep_cache")))

    cmd = [
        str(orx_bin),
        "lean",
        "compare",
        "--challenge",
        str(SIDE_THEOREMS_CHALLENGE_PATH),
        "--challenge-sha256",
        challenge_sha,
        "--solution",
        str(SIDE_THEOREMS_PATH),
        "--base",
        str(lean_base),
        "--dep",
        str(dep_copy),
        "--dep-cache-dir",
        str(dep_cache_dir),
        "--json",
    ]
    for claim, proof in REQUIRED_LEAN_CLAIMS:
        cmd.extend(["--claim", f"{claim}={proof}"])

    env = os.environ.copy()
    elan_bin = Path.home() / ".elan" / "bin"
    if elan_bin.is_dir():
        cur_path = env.get("PATH", "")
        if str(elan_bin) not in cur_path.split(os.pathsep):
            env["PATH"] = f"{elan_bin}{os.pathsep}{cur_path}" if cur_path else str(elan_bin)

    start_epoch = now_epoch_ms()
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, start_new_session=True
    )
    try:
        stdout_s, stderr_s = proc.communicate(timeout=90)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        stdout_s, stderr_s = proc.communicate()
        rc = -9
    wall_ms = (time.perf_counter() - t0) * 1000.0
    end_epoch = now_epoch_ms()
    budget.record_phase("lean", wall_ms)

    receipt: dict[str, Any] = {
        "ok": False,
        "kernel_ok": False,
        "isolation": "unknown",
        "wall_ms": round(wall_ms, 2),
        "returncode": rc,
        "theorems_audited": {},
        "violations": [],
    }
    # Parse JSON receipt from stdout (skipping leading ::orx:: signal line)
    json_lines = []
    started = False
    for line in stdout_s.splitlines():
        if not started and line.lstrip().startswith("{"):
            started = True
        if started:
            json_lines.append(line)
    if json_lines:
        try:
            parsed = json.loads("\n".join(json_lines))
            receipt.update(parsed)
            receipt["returncode"] = rc
            receipt["wall_ms_outer"] = round(wall_ms, 2)
            # Map claims_verified -> theorems_audited for downstream compatibility
            claims_map = parsed.get("claims_verified", {})
            receipt["theorems_audited"] = {
                proof: claims_map[claim]
                for claim, proof in REQUIRED_LEAN_CLAIMS
                if claim in claims_map
            }
        except json.JSONDecodeError as exc:
            receipt["violations"].append(f"invalid_json_receipt: {exc}")
    else:
        receipt["violations"].append(f"missing_receipt: rc={rc} stderr={stderr_s.strip()[:240]}")

    ok = (
        rc == 0
        and receipt.get("ok") is True
        and receipt.get("kernel_ok") is True
        and receipt.get("isolation") == "bwrap-split-ro"
        and all(claim in receipt.get("claims_verified", {}) for claim, _ in REQUIRED_LEAN_CLAIMS)
        and len(receipt.get("violations", [])) == 0
    )
    receipt["ok"] = ok

    ledger.append(
        strategy="reuse",
        rule_id="LEAN_KERNEL_GATE",
        phase="lean",
        solver_id="orx-lean-compare-bwrap",
        start_ms=start_epoch,
        end_ms=end_epoch,
        wall_ms=wall_ms,
        status="ok" if ok else "fail",
        verified=ok,
        violation_count=len(receipt.get("violations", [])),
        note=f"claims={len(receipt.get('claims_verified', {}))} kernel_ok={receipt.get('kernel_ok')} isolation={receipt.get('isolation')}",
    )
    return receipt


# =============================================================================
# 3. 3D-BPP MULTI-SOLVER DOMAIN ADAPTER
# =============================================================================


class BoxpackDomainAdapter(ORDomainAdapter):
    """3D-BPP L0-L4 adapter wiring `exact_verifier.py`, `block_search`,
    `constrained_ep`, and C++ `packingsolver:boxstacks(aware, HiGHS)`.
    """

    def __init__(self, ledger: CostLedger, out_dir: Path) -> None:
        self.ledger = ledger
        self.out_dir = out_dir
        self.specs_dir = out_dir / "specs"
        self.specs_dir.mkdir(parents=True, exist_ok=True)
        self.pinned_verifier_sha = sha256_file(VERIFIER_PATH)
        self._pt_seq = 0

    def next_point_id(self, prefix: str) -> str:
        self._pt_seq += 1
        return f"{prefix}-{self._pt_seq:03d}"

    def pin_spec(self, rule_id: str, spec: dict[str, Any]) -> tuple[Path, str]:
        """Write immutable canonical spec JSON to disk and return `(path, sha256)`."""
        raw = canonical_json_bytes(spec)
        sha = sha256_bytes(raw)
        path = self.specs_dir / f"{rule_id}.json"
        path.write_bytes(raw)
        return path, sha

    def verify(self, candidate: dict[str, Any], spec: dict[str, Any], spec_sha256: str) -> dict[str, Any]:
        """Anti-cheat independent verification: re-check verifier & spec SHA-256 every call."""
        actual_v_sha = sha256_file(VERIFIER_PATH)
        if actual_v_sha != self.pinned_verifier_sha:
            raise RuntimeError(
                f"TRUSTED_VERIFIER_TAMPERED: expected={self.pinned_verifier_sha} actual={actual_v_sha}"
            )
        actual_s_sha = sha256_bytes(canonical_json_bytes(spec))
        if actual_s_sha != spec_sha256:
            raise RuntimeError(
                f"TRUSTED_SPEC_TAMPERED: expected={spec_sha256} actual={actual_s_sha}"
            )
        cand_sha = sha256_bytes(canonical_json_bytes(candidate))
        return verify_candidate(candidate, spec, spec_sha256=spec_sha256, candidate_sha256=cand_sha)

    def make_verified_point(
        self,
        *,
        rule_id: str,
        solver_id: str,
        strategy: str,
        cand: dict[str, Any],
        ver: dict[str, Any],
        wall_ms: float,
        note: str,
    ) -> VerifiedPoint:
        obj = ver["objectives"]
        return VerifiedPoint(
            point_id=self.next_point_id(rule_id),
            rule_id=rule_id,
            solver_id=solver_id,
            strategy=strategy,
            n_trucks=int(obj["N"]),
            c_exact=Fraction(obj["C_exact"]),
            c_float=float(obj["C_float"]),
            truck_type_counts=dict(obj["truck_type_counts"]),
            spec_sha256=ver["spec_sha256"],
            candidate_sha256=ver["candidate_sha256"],
            verifier_sha256=ver["verifier_sha256"],
            profile=dict(ver["profile"]),
            wall_ms=wall_ms,
            provenance_note=note,
            candidate=cand,
        )

    def compute_exact_bounds(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Compute exact rational lower bounds (N_lb, C_lb) grounded in SideTheorems.lean
        plus structural rule-implied truck-count lower bounds.
        """
        M = sum(Fraction(c["weight"]) * int(c["qty"]) for c in spec["catalog"].values())
        V = sum(
            Fraction(int(c["dims"][0]) * int(c["dims"][1]) * int(c["dims"][2])) * int(c["qty"])
            for c in spec["catalog"].values()
        )
        delta = int(Fraction(str(spec["params"].get("delta", "3"))))
        clr_from = int(spec.get("clearance_from_level", 4))
        eff_delta = delta if int(spec.get("level", 4)) >= clr_from else 0

        # Effective weight capacity factoring MAX_TRUCK_WEIGHT_RATIO
        max_ratio = Fraction(1)
        for r in spec.get("extra_rules", []):
            if r["type"] == "MAX_TRUCK_WEIGHT_RATIO":
                max_ratio = min(max_ratio, Fraction(str(r["max_ratio"])))

        W_max = max(Fraction(t["cap_weight"]) * max_ratio for t in spec["trucks"].values())
        V_max = max(
            Fraction(int(t["dims"][0]) * int(t["dims"][1]) * (int(t["dims"][2]) - eff_delta))
            for t in spec["trucks"].values()
        )
        b_min = min(Fraction(str(t["base_fee"])) for t in spec["trucks"].values())
        c_min = min(Fraction(str(t["weight_fee"])) for t in spec["trucks"].values())

        lb_rat = max(M / W_max, V / V_max)
        n_lb_cap = int(lb_rat.numerator // lb_rat.denominator) + (1 if lb_rat.numerator % lb_rat.denominator else 0)

        # Structural lower bounds from extra_rules
        n_lb_struct = 1
        reasons = [f"capacity(M/W_max={M/W_max}, V/V_max={float(V/V_max):.3f})=>N>={n_lb_cap}"]
        # 1. FORBID_MIX_KINDS: clique lower bound on distinct present kinds
        present_kinds = {c["kind"] for c in spec["catalog"].values() if int(c["qty"]) > 0}
        for r in spec.get("extra_rules", []):
            if r["type"] == "FORBID_MIX_KINDS":
                pair = set(r["kinds"])
                if pair.issubset(present_kinds):
                    n_lb_struct = max(n_lb_struct, 2)
                    reasons.append(f"FORBID_MIX_KINDS({sorted(pair)})=>N>=2")
            elif r["type"] == "UNIQUE_NAME":
                cap = int(r.get("max_per_truck", 1))
                max_qty = max(int(c["qty"]) for c in spec["catalog"].values())
                need = (max_qty + cap - 1) // cap
                if need > n_lb_struct:
                    n_lb_struct = need
                    reasons.append(f"UNIQUE_NAME(max_qty={max_qty},cap={cap})=>N>={need}")

        # 2. TRUCK_FORBID_NAMES: check if required truck types cover disjoint mandatory SKUs
        forbid_by_ttype: dict[str, set[str]] = defaultdict(set)
        for r in spec.get("extra_rules", []):
            if r["type"] == "TRUCK_FORBID_NAMES":
                forbid_by_ttype[r["truck_type"]].update(r["names"])
        if forbid_by_ttype:
            all_ttypes = set(spec["trucks"].keys())
            mandatory_ttypes: set[str] = set()
            for sku, c in spec["catalog"].items():
                if int(c["qty"]) <= 0:
                    continue
                allowed = {t for t in all_ttypes if sku not in forbid_by_ttype.get(t, set())}
                if len(allowed) == 1:
                    mandatory_ttypes.update(allowed)
            if len(mandatory_ttypes) > n_lb_struct:
                n_lb_struct = len(mandatory_ttypes)
                reasons.append(f"TRUCK_FORBID_NAMES(mandatory={sorted(mandatory_ttypes)})=>N>={len(mandatory_ttypes)}")

        n_lb = max(n_lb_cap, n_lb_struct)
        c_lb = b_min * n_lb + c_min * M
        return {
            "M_exact": str(M),
            "N_lb": n_lb,
            "N_lb_capacity": n_lb_cap,
            "N_lb_structural": n_lb_struct,
            "C_lb_exact": str(c_lb),
            "C_lb_float": float(c_lb),
            "reasons": reasons,
        }

    def check_lean_certificate(
        self,
        shift: ShiftAnalysis,
        old_spec: dict[str, Any],
        new_spec: dict[str, Any],
        archive: list[VerifiedPoint],
        lean_receipt: dict[str, Any],
    ) -> dict[str, Any]:
        """Check whether verified Lean 4 theorems certify reuse or Proven Optimal early stop."""
        if not lean_receipt.get("ok"):
            return {"certified": False, "early_stop": None, "theorem": None, "reason": "lean_gate_not_verified"}

        bounds = self.compute_exact_bounds(new_spec)
        n_lb = bounds["N_lb"]
        c_lb = Fraction(bounds["C_lb_exact"])

        # Certificate A: Monotonic parameter relaxation (`chain_pressure_relax_and_refute`)
        if shift.shift_class == "param_relax" and "pressure" in shift.param_changes:
            p_old = Fraction(shift.param_changes["pressure"][0])
            p_new = Fraction(shift.param_changes["pressure"][1])
            if p_old <= p_new and archive:
                all_within = all(
                    Fraction(pt.profile.get("pressure_min_exact", "0")) <= p_old <= p_new
                    for pt in archive
                )
                if all_within:
                    return {
                        "certified": True,
                        "early_stop": "LEAN_PARAM_RELAX_REUSE",
                        "theorem": "CoOrx.SideTheorems.chain_pressure_relax_and_refute",
                        "reason": (
                            f"p_old={p_old} <= p_new={p_new} and all {len(archive)} archived layouts satisfy "
                            f"max_pressure <= {p_old} <= {p_new}; feasibility formally preserved without re-search."
                        ),
                        "bounds": bounds,
                    }

        # Certificate B: Homogeneous linear fee switch (`homogeneous_linear_fee_preserves_min` + `heterogeneous_fee_lb_sound`)
        if shift.shift_class == "fee_homogeneous" and shift.feasible_set_unchanged and shift.is_homogeneous_fee:
            # Check if any archived layout achieves N == N_lb
            best_n_pts = [pt for pt in archive if pt.n_trucks == n_lb]
            if best_n_pts:
                # Recompute exact cost under new uniform tariff
                t_any = next(iter(new_spec["trucks"].values()))
                b_new = Fraction(str(t_any["base_fee"]))
                c_new = Fraction(str(t_any["weight_fee"]))
                M = Fraction(bounds["M_exact"])
                expected_c = b_new * n_lb + c_new * M
                if expected_c == c_lb:
                    return {
                        "certified": True,
                        "early_stop": "PROVEN_OPTIMAL",
                        "theorem": (
                            "CoOrx.SideTheorems.homogeneous_linear_fee_preserves_min + "
                            "CoOrx.SideTheorems.heterogeneous_fee_lb_sound + "
                            "CoOrx.SideTheorems.truck_count_pruning_sound"
                        ),
                        "reason": (
                            f"Uniform tariff (b={b_new}, c={c_new}) with unchanged feasible set: "
                            f"incumbent achieves N={n_lb}=N_lb AND C={float(expected_c):.2f}=C_lb -> PROVEN GLOBALLY OPTIMAL!"
                        ),
                        "bounds": bounds,
                    }

        return {"certified": False, "early_stop": None, "theorem": None, "reason": "no_applicable_lean_certificate", "bounds": bounds}

    # --- Tier 2: Box-Swap Local Repair (closure <= 4) ---

    def try_box_swap_repair(
        self,
        cand: dict[str, Any],
        spec: dict[str, Any],
        spec_sha256: str,
        witnesses: list[dict[str, Any]],
        max_closure: int = 4,
        max_trials: int = 8,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int, str]:
        viol_serials_by_truck: dict[int, set[str]] = defaultdict(set)
        for w in witnesses:
            if w["truck_id"] > 0:
                for s in w["serials"]:
                    viol_serials_by_truck[w["truck_id"]].add(s)
        total_viol = sum(len(s) for s in viol_serials_by_truck.values())
        if total_viol == 0:
            return None, None, 0, "no_truck_witness"
        if total_viol > max_closure:
            return None, None, 0, f"closure_exceeded({total_viol}>{max_closure})"

        trials = 0
        fleet = cand["fleet"]
        for t1_idx, t1 in enumerate(fleet):
            if t1["truck_id"] not in viol_serials_by_truck:
                continue
            for b1_idx, b1 in enumerate(t1["boxes"]):
                if b1["serial"] not in viol_serials_by_truck[t1["truck_id"]]:
                    continue
                n1 = b1["serial"].split("-")[0]
                d1 = tuple(spec["catalog"][n1]["dims"])
                for t2_idx, t2 in enumerate(fleet):
                    if t2_idx == t1_idx:
                        continue
                    for b2_idx, b2 in enumerate(t2["boxes"]):
                        n2 = b2["serial"].split("-")[0]
                        if n2 == n1 or tuple(spec["catalog"][n2]["dims"]) != d1:
                            continue
                        trials += 1
                        trial = copy.deepcopy(cand)
                        trial["fleet"][t1_idx]["boxes"][b1_idx]["serial"], trial["fleet"][t2_idx]["boxes"][b2_idx]["serial"] = (
                            b2["serial"],
                            b1["serial"],
                        )
                        ver = self.verify(trial, spec, spec_sha256)
                        if ver["ok"]:
                            return trial, ver, trials, f"swapped_ok(trials={trials})"
                        if trials >= max_trials:
                            return None, None, trials, "max_trials_exhausted"
        return None, None, trials, "no_compatible_swap"

    # --- Rule-Aware Constructive Packer (supports all extra_rules) ---

    @staticmethod
    def _effective_truck_types(spec: dict[str, Any]) -> dict[str, pack_lib.TruckType]:
        max_ratio = Fraction(1)
        for r in spec.get("extra_rules", []):
            if r["type"] == "MAX_TRUCK_WEIGHT_RATIO":
                max_ratio = min(max_ratio, Fraction(str(r["max_ratio"])))
        out = {}
        for tname, t in spec["trucks"].items():
            dims = tuple(int(v) for v in t["dims"])
            eff_cap = int(Fraction(int(t["cap_weight"])) * max_ratio)
            cost = int(Fraction(str(t.get("base_fee", 0))))
            out[tname] = pack_lib.TruckType(tname, dims, eff_cap, cost)
        return out

    @classmethod
    def pack_rule_aware_ep(
        cls,
        items: list[dict[str, Any]],
        spec: dict[str, Any],
        allowed_trucks: list[pack_lib.TruckType],
        *,
        ep_cap: int = 500,
        deadline_perf: float | None = None,
    ) -> list[dict[str, Any]]:
        level = int(spec.get("level", 4))
        alpha = float(Fraction(str(spec["params"].get("alpha", "0.8"))))
        max_p = float(Fraction(str(spec["params"].get("pressure", "500"))))
        delta = int(Fraction(str(spec["params"].get("delta", "3"))))

        forbid_mix: list[set[str]] = []
        forbid_names: dict[str, set[str]] = defaultdict(set)
        unique_cap: int | None = None
        for rule in spec.get("extra_rules", []):
            if rule["type"] == "FORBID_MIX_KINDS":
                forbid_mix.append(set(rule["kinds"]))
            elif rule["type"] == "TRUCK_FORBID_NAMES":
                forbid_names[rule["truck_type"]].update(rule["names"])
            elif rule["type"] == "UNIQUE_NAME":
                unique_cap = int(rule.get("max_per_truck", 1))

        trucks_state = [
            {
                "spec": t,
                "tr": constrained_ep.ChainTruck(t, level=level, support_ratio=alpha, clearance=delta, max_pressure=max_p),
                "kinds": set(),
                "name_counts": defaultdict(int),
            }
            for t in allowed_trucks
        ]

        for it in sort_items(items, "volume_desc"):
            if deadline_perf is not None and time.perf_counter() >= deadline_perf:
                return []
            placed = False
            for st in trucks_state:
                if deadline_perf is not None and time.perf_counter() >= deadline_perf:
                    return []
                tname = st["spec"].name
                if it["name"] in forbid_names.get(tname, set()):
                    continue
                if unique_cap is not None and st["name_counts"][it["name"]] >= unique_cap:
                    continue
                mix_bad = False
                for pair in forbid_mix:
                    if it["kind"] in pair and any((k in pair and k != it["kind"]) for k in st["kinds"]):
                        mix_bad = True
                        break
                if mix_bad:
                    continue
                if constrained_ep._ep_one(st["tr"], it, ep_cap):
                    st["kinds"].add(it["kind"])
                    st["name_counts"][it["name"]] += 1
                    placed = True
                    break
            if not placed:
                return []
        return [{"truck_type": st["spec"].name, "boxes": st["tr"].boxes} for st in trucks_state if st["tr"].boxes]

    # --- Tier 3: Multi-Archive Truck-Level Rebuild ---

    def try_local_repair(
        self,
        spec: dict[str, Any],
        spec_sha256: str,
        archive: list[VerifiedPoint],
        budget: BudgetTracker,
        *,
        rule_id: str = "UNKNOWN",
        strategy_label: str = "reuse",
    ) -> dict[str, Any]:
        """Diagnose every archived solution under `spec`, test Tier 2 `box_swap` (closure<=4),
        then run Tier 3 `truck_rebuild` on the incumbent with maximum frozen clean items!
        Records ALL verify, box_swap, and truck_rebuild (success OR fail) durations to `budget` and `self.ledger`.
        """
        diagnostics = []
        best_clean_candidate: dict[str, Any] | None = None
        box_swap_attempts = []

        for pt in archive:
            v_start = now_epoch_ms()
            t0 = time.perf_counter()
            ver = self.verify(pt.candidate, spec, spec_sha256)
            v_ms = (time.perf_counter() - t0) * 1000.0
            v_end = now_epoch_ms()
            budget.record_phase("verify", v_ms)

            ok = bool(ver["ok"])
            obj = ver["objectives"] if ok else None
            self.ledger.append(
                strategy=strategy_label,
                rule_id=rule_id,
                phase="verify",
                solver_id=f"diag_replay:{pt.solver_id}",
                start_ms=v_start,
                end_ms=v_end,
                wall_ms=v_ms,
                status="ok" if ok else "rejected",
                verified=ok,
                n_trucks=obj["N"] if obj else None,
                fleet_cost=obj["C_float"] if obj else None,
                violation_count=ver["violation_count"],
                note="archive_direct_hit" if ok else f"diag_viol={ver['summary_by_rule']}",
            )

            if ok:
                return {
                    "tier": "tier1_archive_direct_reuse",
                    "repaired_candidates": [(pt.candidate, ver, v_ms, f"archive_hit({pt.solver_id})")],
                    "box_swap_attempts": box_swap_attempts,
                    "diagnostics": diagnostics,
                }

            witnesses = ver["violation_witness"]
            viol_tids = {w["truck_id"] for w in witnesses if w["truck_id"] > 0}
            has_global_viol = any(w["truck_id"] == 0 for w in witnesses)
            fleet = pt.candidate["fleet"]
            frozen = [tr for tr in fleet if tr["truck_id"] not in viol_tids] if not has_global_viol else []
            dirty = [tr for tr in fleet if tr["truck_id"] in viol_tids] if not has_global_viol else fleet
            frozen_items = sum(len(tr["boxes"]) for tr in frozen)
            dirty_items = sum(len(tr["boxes"]) for tr in dirty)
            closure = sum(len(w["serials"]) for w in witnesses if w["truck_id"] > 0)

            diag = {
                "source_point": pt.point_id,
                "source_solver": pt.solver_id,
                "total_trucks": len(fleet),
                "clean_trucks": len(frozen),
                "dirty_trucks": len(dirty),
                "frozen_items": frozen_items,
                "dirty_items": dirty_items,
                "closure": closure,
                "summary_by_rule": ver["summary_by_rule"],
                "verify_ms": round(v_ms, 2),
            }
            diagnostics.append(diag)

            # Tier 2: Check box_swap (closure <= 4)
            sw_start = now_epoch_ms()
            t_sw = time.perf_counter()
            sw_cand, sw_ver, sw_trials, sw_why = self.try_box_swap_repair(
                pt.candidate, spec, spec_sha256, witnesses, max_closure=4, max_trials=8
            )
            sw_ms = (time.perf_counter() - t_sw) * 1000.0
            budget.record_phase("repair", sw_ms)
            sw_ok = bool(sw_cand is not None and sw_ver is not None and sw_ver["ok"])
            sw_obj = sw_ver["objectives"] if sw_ok and sw_ver else None
            self.ledger.append(
                strategy=strategy_label,
                rule_id=rule_id,
                phase="repair",
                solver_id="tier2_box_swap",
                start_ms=sw_start,
                end_ms=now_epoch_ms(),
                wall_ms=sw_ms,
                status="ok" if sw_ok else "fail",
                verified=sw_ok,
                n_trucks=sw_obj["N"] if sw_obj else None,
                fleet_cost=sw_obj["C_float"] if sw_obj else None,
                violation_count=0 if sw_ok else ver["violation_count"],
                note=f"src={pt.point_id} {sw_why}",
            )
            box_swap_attempts.append({
                "source_point": pt.point_id,
                "closure": closure,
                "trials": sw_trials,
                "reason": sw_why,
                "wall_ms": round(sw_ms, 2),
            })
            if sw_ok and sw_cand is not None and sw_ver is not None:
                return {
                    "tier": "tier2_box_swap",
                    "repaired_candidates": [(sw_cand, sw_ver, sw_ms, f"box_swap({pt.point_id}, {sw_why})")],
                    "box_swap_attempts": box_swap_attempts,
                    "diagnostics": diagnostics,
                }

            # Track incumbent with highest frozen item count (must have >=1 clean truck!)
            if len(frozen) >= 1 and frozen_items > 0:
                if best_clean_candidate is None or frozen_items > best_clean_candidate["frozen_items"]:
                    best_clean_candidate = {
                        "pt": pt,
                        "frozen": frozen,
                        "dirty": dirty,
                        "frozen_items": frozen_items,
                        "dirty_items": dirty_items,
                        "witnesses": witnesses,
                    }

        # Tier 3: Truck-level Rebuild if any archived incumbent has >= 1 clean truck
        if best_clean_candidate is not None and not budget.exhausted(reserve_ms=200.0):
            rb_start = now_epoch_ms()
            t_rb = time.perf_counter()
            frozen = best_clean_candidate["frozen"]
            dirty = best_clean_candidate["dirty"]
            dirty_serials = {b["serial"] for tr in dirty for b in tr["boxes"]}
            all_items = {it["serial"]: it for it in expand_spec_items(spec)}
            dirty_items_list = [all_items[s] for s in sorted(dirty_serials)]

            # Choose allowed truck plans sorted by cost ascending for dirty items
            ttypes = self._effective_truck_types(spec)
            forbid_by_t: dict[str, set[str]] = defaultdict(set)
            for r in spec.get("extra_rules", []):
                if r["type"] == "TRUCK_FORBID_NAMES":
                    forbid_by_t[r["truck_type"]].update(r["names"])

            dirty_names = {it["name"] for it in dirty_items_list}
            sorted_tt = sorted(
                ttypes.values(),
                key=lambda t: (Fraction(str(spec["trucks"][t.name]["base_fee"])), -t.dims[0] * t.dims[1] * t.dims[2]),
            )
            single_eligible = [t for t in sorted_tt if dirty_names.isdisjoint(forbid_by_t.get(t.name, set()))]
            candidate_plans: list[list[pack_lib.TruckType]] = []
            for t in single_eligible:
                candidate_plans.append([t, t])
            if len(sorted_tt) >= 2:
                candidate_plans.append([sorted_tt[0], sorted_tt[-1], sorted_tt[0], sorted_tt[-1]])
                candidate_plans.append([sorted_tt[-1], sorted_tt[0], sorted_tt[-1]])

            repaired: list[tuple[dict[str, Any], dict[str, Any], float, str]] = []
            max_p = float(Fraction(str(spec["params"].get("pressure", "500"))))
            delta = int(Fraction(str(spec["params"].get("delta", "3"))))
            alpha = float(Fraction(str(spec["params"].get("alpha", "0.8"))))

            # Fast path: if all dirty items can ride a single eligible truck type (no FORBID_MIX_KINDS),
            # try exact block_search first (~80 ms) before falling back to constrained_ep!
            has_forbid_mix = any(r["type"] == "FORBID_MIX_KINDS" for r in spec.get("extra_rules", []))
            if single_eligible and not has_forbid_mix:
                for t in single_eligible:
                    if budget.exhausted(reserve_ms=150.0):
                        break
                    try:
                        fl_bs, rest_bs = block_search.pack_blocks(
                            sort_items(dirty_items_list, "volume_desc"),
                            [t, t],
                            capped=True,
                            order="area",
                            axis="yx",
                            rotation="original",
                            max_pressure=max_p,
                            clearance=delta,
                            support_ratio=alpha,
                        )[:2]
                    except Exception:
                        fl_bs, rest_bs = [], dirty_items_list
                    if not rest_bs and fl_bs:
                        rep_v2 = fleet_legacy_to_v2(fl_bs, spec)["fleet"]
                        merged = []
                        for idx, tr in enumerate(copy.deepcopy(frozen) + rep_v2, 1):
                            tr["truck_id"] = idx
                            merged.append(tr)
                        cand = {"v": 2, "coordinate_system": "internal", "fleet": merged}
                        ver = self.verify(cand, spec, spec_sha256)
                        if ver["ok"]:
                            rb_ms = (time.perf_counter() - t_rb) * 1000.0
                            note = (
                                f"truck_rebuild_bs(src={best_clean_candidate['pt'].solver_id}, "
                                f"frozen={len(frozen)}/{len(frozen)+len(dirty)} trucks "
                                f"[{best_clean_candidate['frozen_items']}/300 items], "
                                f"repacked={len(dirty_items_list)}/300 items into {len(rep_v2)}x{t.name})"
                            )
                            repaired.append((cand, ver, rb_ms, note))
                            break

            for plan in ([] if repaired else candidate_plans):
                if budget.exhausted(reserve_ms=150.0):
                    break
                deadline = budget.start_perf + (budget.budget_ms / 1000.0) - 0.1
                repacked = self.pack_rule_aware_ep(dirty_items_list, spec, plan, ep_cap=600, deadline_perf=deadline)
                if not repacked:
                    continue
                rep_v2 = fleet_legacy_to_v2(repacked, spec)["fleet"]
                merged = []
                for idx, tr in enumerate(copy.deepcopy(frozen) + rep_v2, 1):
                    tr["truck_id"] = idx
                    merged.append(tr)
                cand = {"v": 2, "coordinate_system": "internal", "fleet": merged}
                ver = self.verify(cand, spec, spec_sha256)
                if ver["ok"]:
                    rb_ms = (time.perf_counter() - t_rb) * 1000.0
                    note = (
                        f"truck_rebuild_ep(src={best_clean_candidate['pt'].solver_id}, "
                        f"frozen={len(frozen)}/{len(frozen)+len(dirty)} trucks "
                        f"[{best_clean_candidate['frozen_items']}/300 items], "
                        f"repacked={len(dirty_items_list)}/300 items)"
                    )
                    repaired.append((cand, ver, rb_ms, note))
                    break

            # Always record Tier 3 repair wall-clock overhead (both success AND failed/deadline retry!)
            rb_ms_total = (time.perf_counter() - t_rb) * 1000.0
            budget.record_phase("repair", rb_ms_total)
            if repaired:
                cand_ok, ver_ok, _, note_ok = repaired[0]
                obj_ok = ver_ok["objectives"]
                self.ledger.append(
                    strategy=strategy_label,
                    rule_id=rule_id,
                    phase="repair",
                    solver_id="tier3_truck_rebuild",
                    start_ms=rb_start,
                    end_ms=now_epoch_ms(),
                    wall_ms=rb_ms_total,
                    status="ok",
                    verified=True,
                    n_trucks=obj_ok["N"],
                    fleet_cost=obj_ok["C_float"],
                    violation_count=0,
                    note=note_ok,
                )
                return {
                    "tier": "tier3_truck_rebuild",
                    "repaired_candidates": repaired,
                    "box_swap_attempts": box_swap_attempts,
                    "diagnostics": diagnostics,
                    "frozen_trucks": len(frozen),
                    "frozen_items": best_clean_candidate["frozen_items"],
                    "repacked_items": len(dirty_items_list),
                }
            else:
                self.ledger.append(
                    strategy=strategy_label,
                    rule_id=rule_id,
                    phase="repair",
                    solver_id="tier3_truck_rebuild",
                    start_ms=rb_start,
                    end_ms=now_epoch_ms(),
                    wall_ms=rb_ms_total,
                    status="fail",
                    verified=False,
                    n_trucks=None,
                    fleet_cost=None,
                    violation_count=None,
                    note=f"truck_rebuild_failed(dirty_items={len(dirty_items_list)}, plans_tried={len(candidate_plans)})",
                )

        return {
            "tier": "escalate_tier4_cold_rewrite",
            "repaired_candidates": [],
            "box_swap_attempts": box_swap_attempts,
            "diagnostics": diagnostics,
            "reason": "no_clean_trucks_or_repair_infeasible",
        }

    # --- Tier 4: Multi-Solver Portfolio (with Structural Conflict Decomposition) ---

    @staticmethod
    def _decompose_by_forbid_mix(spec: dict[str, Any]) -> list[set[str]]:
        """Partition item kinds into non-conflicting color classes for FORBID_MIX_KINDS."""
        present = sorted({c["kind"] for c in spec["catalog"].values() if int(c["qty"]) > 0})
        conflicts: dict[str, set[str]] = {k: set() for k in present}
        for r in spec.get("extra_rules", []):
            if r["type"] == "FORBID_MIX_KINDS":
                ks = [k for k in r["kinds"] if k in conflicts]
                for a in ks:
                    for b in ks:
                        if a != b:
                            conflicts[a].add(b)
        if not any(conflicts.values()):
            return [set(present)]
        # Greedy graph coloring (deterministic: oriented first so standard+fragile stay grouped!)
        order = sorted(present, key=lambda k: (0 if k == "standard" else (1 if k == "fragile" else 2), k))
        classes: list[set[str]] = []
        for k in order:
            placed = False
            for cls_set in classes:
                if cls_set.isdisjoint(conflicts[k]):
                    cls_set.add(k)
                    placed = True
                    break
            if not placed:
                classes.append({k})
        return classes

    @staticmethod
    def _build_subspec(spec: dict[str, Any], allowed_kinds: set[str], truck_names: list[str]) -> dict[str, Any]:
        max_ratio = Fraction(1)
        for r in spec.get("extra_rules", []):
            if r["type"] == "MAX_TRUCK_WEIGHT_RATIO":
                max_ratio = min(max_ratio, Fraction(str(r["max_ratio"])))
        sub_cat = {k: copy.deepcopy(v) for k, v in spec["catalog"].items() if v["kind"] in allowed_kinds}
        sub_tr = {}
        for tn in truck_names:
            t = copy.deepcopy(spec["trucks"][tn])
            t["cap_weight"] = int(Fraction(int(t["cap_weight"])) * max_ratio)
            sub_tr[tn] = t
        return {
            "level": spec.get("level", 4),
            "params": copy.deepcopy(spec["params"]),
            "pressure_model": spec.get("pressure_model", "chain_area_v1"),
            "clearance_from_level": spec.get("clearance_from_level", 4),
            "require_complete": True,
            "catalog": sub_cat,
            "trucks": sub_tr,
            "extra_rules": [],
        }

    @staticmethod
    def _merge_fleets(cands: list[dict[str, Any]]) -> dict[str, Any]:
        merged = []
        tid = 0
        for c in cands:
            for tr in c["fleet"]:
                tid += 1
                tr_copy = copy.deepcopy(tr)
                tr_copy["truck_id"] = tid
                merged.append(tr_copy)
        return {"v": 2, "coordinate_system": "internal", "fleet": merged}

    def _record_and_admit(
        self,
        *,
        cand: dict[str, Any],
        spec: dict[str, Any],
        spec_sha256: str,
        rule_id: str,
        solver_id: str,
        strategy: str,
        solve_ms: float,
        solve_start: int,
        solve_end: int,
        budget: BudgetTracker,
        frontier: ExactParetoFrontier,
        note: str,
        already_accounted_solve: bool = False,
    ) -> VerifiedPoint | None:
        if not already_accounted_solve:
            budget.record_phase("solve", solve_ms)
            self.ledger.append(
                strategy=strategy,
                rule_id=rule_id,
                phase="solve",
                solver_id=solver_id,
                start_ms=solve_start,
                end_ms=solve_end,
                wall_ms=solve_ms,
                status="ok",
                verified=None,
                note=note,
            )
        v_start = now_epoch_ms()
        t_v = time.perf_counter()
        ver = self.verify(cand, spec, spec_sha256)
        v_ms = (time.perf_counter() - t_v) * 1000.0
        v_end = now_epoch_ms()
        budget.record_phase("verify", v_ms)

        ok = bool(ver["ok"])
        obj = ver["objectives"] if ok else None
        self.ledger.append(
            strategy=strategy,
            rule_id=rule_id,
            phase="verify",
            solver_id=solver_id,
            start_ms=v_start,
            end_ms=v_end,
            wall_ms=v_ms,
            status="ok" if ok else "rejected",
            verified=ok,
            n_trucks=obj["N"] if obj else None,
            fleet_cost=obj["C_float"] if obj else None,
            violation_count=ver["violation_count"],
            note=note if ok else f"rejected:{ver['summary_by_rule']}",
        )
        if not ok:
            frontier.rejected_unverified += 1
            return None
        pt = self.make_verified_point(
            rule_id=rule_id,
            solver_id=solver_id,
            strategy=strategy,
            cand=cand,
            ver=ver,
            wall_ms=solve_ms + v_ms,
            note=note,
        )
        frontier.try_add(pt, verified=True)
        return pt

    def solve_portfolio(
        self,
        spec: dict[str, Any],
        spec_sha256: str,
        rule_id: str,
        budget: BudgetTracker,
        frontier: ExactParetoFrontier,
        *,
        rule_aware: bool = True,
        time_cap_s: float = 4.0,
        strategy_label: str = "reuse",
        include_ep_archive: bool = False,
    ) -> list[VerifiedPoint]:
        """Dispatch multi-solver portfolio (`block_search`, `packingsolver:boxstacks(aware, HiGHS)`,
        and `constrained_ep`) to populate the verified Pareto frontier & diverse archive.
        """
        admitted: list[VerifiedPoint] = []
        extra_rules = spec.get("extra_rules", [])
        has_forbid_mix = any(r["type"] == "FORBID_MIX_KINDS" for r in extra_rules)
        has_forbid_names = any(r["type"] == "TRUCK_FORBID_NAMES" for r in extra_rules)
        has_weight_ratio = any(r["type"] == "MAX_TRUCK_WEIGHT_RATIO" for r in extra_rules)
        ttypes = self._effective_truck_types(spec)
        t_names_by_vol = sorted(
            ttypes.keys(), key=lambda n: -(ttypes[n].dims[0] * ttypes[n].dims[1] * ttypes[n].dims[2])
        )
        items_all = sort_items(expand_spec_items(spec), "volume_desc")

        # Case 1: Rule-aware structural decomposition for FORBID_MIX_KINDS (+ optional MAX_TRUCK_WEIGHT_RATIO)
        if rule_aware and has_forbid_mix:
            color_classes = self._decompose_by_forbid_mix(spec)
            # For each color class, solve under EACH truck type using C++ packingsolver:boxstacks(aware, HiGHS)
            # AND fast block_search where weight ratio allows, then combine Cartesian products to sweep the Pareto front!
            class_solutions: list[list[tuple[str, dict[str, Any], float]]] = []
            per_call_limit = min(0.85, max(0.35, min(time_cap_s, budget.remaining_s()) / max(2, len(color_classes) * len(t_names_by_vol) + 1)))

            for cls_idx, kind_set in enumerate(color_classes):
                cls_sols: list[tuple[str, dict[str, Any], float]] = []
                # 1a. C++ packingsolver:boxstacks(aware, HiGHS) per truck type (handles MAX_TRUCK_WEIGHT_RATIO natively!)
                for tn in t_names_by_vol:
                    if budget.exhausted(reserve_ms=250.0):
                        break
                    sub = self._build_subspec(spec, kind_set, [tn])
                    s_st = now_epoch_ms()
                    t0 = time.perf_counter()
                    try:
                        cand_sub, _ = run_packingsolver(
                            sub, solver_kind="boxstacks", mode="aware", time_limit=per_call_limit
                        )
                        ms = (time.perf_counter() - t0) * 1000.0
                        budget.record_phase("solve", ms)
                        self.ledger.append(
                            strategy=strategy_label,
                            rule_id=rule_id,
                            phase="solve",
                            solver_id=f"packingsolver:boxstacks({tn})",
                            start_ms=s_st,
                            end_ms=now_epoch_ms(),
                            wall_ms=ms,
                            status="ok",
                            verified=None,
                            note=f"subproblem_kinds={sorted(kind_set)}",
                        )
                        cls_sols.append((f"boxstacks:{tn}", cand_sub, ms))
                    except Exception:
                        pass

                # 1b. Internal block_search for large truck (ultra-fast verification cross-check)
                if not budget.exhausted(reserve_ms=250.0):
                    big_tn = t_names_by_vol[0]
                    sub_items = [it for it in items_all if it["kind"] in kind_set]
                    s_st = now_epoch_ms()
                    t0 = time.perf_counter()
                    try:
                        fl, rest = block_search.pack_blocks(
                            sub_items,
                            [ttypes[big_tn]] * 2,
                            capped=True,
                            order="area",
                            axis="yx",
                            rotation="original",
                            max_pressure=float(Fraction(str(spec["params"]["pressure"]))),
                            clearance=int(Fraction(str(spec["params"]["delta"]))),
                            support_ratio=float(Fraction(str(spec["params"]["alpha"]))),
                        )[:2]
                        ms = (time.perf_counter() - t0) * 1000.0
                        if not rest and fl:
                            budget.record_phase("solve", ms)
                            self.ledger.append(
                                strategy=strategy_label,
                                rule_id=rule_id,
                                phase="solve",
                                solver_id=f"internal:block_search({big_tn})",
                                start_ms=s_st,
                                end_ms=now_epoch_ms(),
                                wall_ms=ms,
                                status="ok",
                                verified=None,
                                note=f"subproblem_kinds={sorted(kind_set)}",
                            )
                            cls_sols.append((f"block_search:{big_tn}", fleet_legacy_to_v2(fl, spec), ms))
                    except Exception:
                        pass

                class_solutions.append(cls_sols)

            # Combine color-class sub-solutions to sweep (N, C) Pareto frontier!
            # Note: sub-solver wall_ms were already accounted ONCE above (zero double-counting!).
            if len(class_solutions) == 2:
                seen_combos: set[tuple[str, str]] = set()
                for lbl1, c1, ms1 in class_solutions[0]:
                    for lbl2, c2, ms2 in class_solutions[1]:
                        if budget.exhausted(reserve_ms=100.0):
                            break
                        sig = (lbl1, lbl2)
                        if sig in seen_combos:
                            continue
                        seen_combos.add(sig)
                        merged = self._merge_fleets([c1, c2])
                        s_now = now_epoch_ms()
                        solver_tag = (
                            "packingsolver:boxstacks(aware,HiGHS)"
                            if ("boxstacks" in lbl1 and "boxstacks" in lbl2)
                            else ("internal:block_search" if ("block_search" in lbl1 and "block_search" in lbl2) else f"hybrid({lbl1}+{lbl2})")
                        )
                        pt = self._record_and_admit(
                            cand=merged,
                            spec=spec,
                            spec_sha256=spec_sha256,
                            rule_id=rule_id,
                            solver_id=solver_tag,
                            strategy=strategy_label,
                            solve_ms=ms1 + ms2,
                            solve_start=s_now - int(ms1 + ms2),
                            solve_end=s_now,
                            budget=budget,
                            frontier=frontier,
                            note=f"decomposed({lbl1}+{lbl2})",
                            already_accounted_solve=True,
                        )
                        if pt:
                            admitted.append(pt)

            # Also run one fast rule-aware constrained_ep sanity check on oriented/small if budget remains
            if not admitted and not budget.exhausted(reserve_ms=300.0):
                s_start = now_epoch_ms()
                t0 = time.perf_counter()
                big, small = ttypes[t_names_by_vol[0]], ttypes[t_names_by_vol[-1]]
                fl = self.pack_rule_aware_ep(items_all, spec, [big, big, small, small], ep_cap=500)
                ms = (time.perf_counter() - t0) * 1000.0
                if fl:
                    pt = self._record_and_admit(
                        cand=fleet_legacy_to_v2(fl, spec),
                        spec=spec,
                        spec_sha256=spec_sha256,
                        rule_id=rule_id,
                        solver_id="internal:constrained_ep(rule_aware)",
                        strategy=strategy_label,
                        solve_ms=ms,
                        solve_start=s_start,
                        solve_end=now_epoch_ms(),
                        budget=budget,
                        frontier=frontier,
                        note="rule_aware_ep_fallback",
                    )
                    if pt:
                        admitted.append(pt)
            return admitted

        # Case 2: Rule-aware cold solve for TRUCK_FORBID_NAMES (no FORBID_MIX_KINDS)
        if rule_aware and has_forbid_names:
            if not budget.exhausted(reserve_ms=300.0):
                s_start = now_epoch_ms()
                t0 = time.perf_counter()
                big, small = ttypes[t_names_by_vol[0]], ttypes[t_names_by_vol[-1]]
                deadline = budget.start_perf + (budget.budget_ms / 1000.0) - 0.1
                fl = self.pack_rule_aware_ep(items_all, spec, [big, small, big, small], ep_cap=500, deadline_perf=deadline)
                ms = (time.perf_counter() - t0) * 1000.0
                if fl:
                    pt = self._record_and_admit(
                        cand=fleet_legacy_to_v2(fl, spec),
                        spec=spec,
                        spec_sha256=spec_sha256,
                        rule_id=rule_id,
                        solver_id="internal:constrained_ep(rule_aware)",
                        strategy=strategy_label,
                        solve_ms=ms,
                        solve_start=s_start,
                        solve_end=now_epoch_ms(),
                        budget=budget,
                        frontier=frontier,
                        note="cold_rule_aware_all_300_items",
                    )
                    if pt:
                        admitted.append(pt)
                else:
                    budget.record_phase("solve", ms)
                    self.ledger.append(
                        strategy=strategy_label, rule_id=rule_id, phase="solve",
                        solver_id="internal:constrained_ep(rule_aware)",
                        start_ms=s_start, end_ms=now_epoch_ms(), wall_ms=ms,
                        status="timeout", verified=False, note="budget_deadline_exceeded",
                    )
            return admitted

        # Case 3: Standard / fee-shift / preset portfolio:
        #   (a) internal:block_search across each truck type (sweeps N=1 big truck vs N=2 small trucks!)
        #   (b) C++ packingsolver:boxstacks(aware, HiGHS) (independent external solver!)
        #   (c) optional internal:constrained_ep (diverse 2-truck layout for archive richness)
        max_p = float(Fraction(str(spec["params"].get("pressure", "500"))))
        delta = int(Fraction(str(spec["params"].get("delta", "3"))))
        alpha = float(Fraction(str(spec["params"].get("alpha", "0.8"))))

        for tn in t_names_by_vol:
            if budget.exhausted(reserve_ms=300.0):
                break
            s_start = now_epoch_ms()
            t0 = time.perf_counter()
            try:
                plan = [ttypes[tn]] * (4 if tn == t_names_by_vol[0] else 6)
                fl, rest = block_search.pack_blocks(
                    items_all,
                    plan,
                    capped=True,
                    order="area",
                    axis="yx",
                    rotation="original",
                    max_pressure=max_p,
                    clearance=delta,
                    support_ratio=alpha,
                )[:2]
                ms = (time.perf_counter() - t0) * 1000.0
                if not rest and fl:
                    cand = fleet_legacy_to_v2(fl, spec)
                    pt = self._record_and_admit(
                        cand=cand,
                        spec=spec,
                        spec_sha256=spec_sha256,
                        rule_id=rule_id,
                        solver_id=f"internal:block_search({tn})",
                        strategy=strategy_label,
                        solve_ms=ms,
                        solve_start=s_start,
                        solve_end=now_epoch_ms(),
                        budget=budget,
                        frontier=frontier,
                        note=f"homogeneous_fleet={tn}",
                    )
                    if pt:
                        admitted.append(pt)
            except Exception:
                pass

        # (b) External C++ packingsolver:boxstacks(aware, HiGHS)
        if not budget.exhausted(reserve_ms=600.0):
            ps_tl = min(1.5, max(0.5, min(time_cap_s, budget.remaining_s()) * 0.45))
            s_start = now_epoch_ms()
            t0 = time.perf_counter()
            try:
                # If preset/unaware, pass raw spec without extra_rules awareness
                cand_ps, _ = run_packingsolver(spec, solver_kind="boxstacks", mode="aware", time_limit=ps_tl)
                ms = (time.perf_counter() - t0) * 1000.0
                pt = self._record_and_admit(
                    cand=cand_ps,
                    spec=spec,
                    spec_sha256=spec_sha256,
                    rule_id=rule_id,
                    solver_id="packingsolver:boxstacks(aware,HiGHS)",
                    strategy=strategy_label,
                    solve_ms=ms,
                    solve_start=s_start,
                    solve_end=now_epoch_ms(),
                    budget=budget,
                    frontier=frontier,
                    note=f"external_cpp_highs(tl={ps_tl:.2f}s)",
                )
                if pt:
                    admitted.append(pt)
            except Exception:
                pass

        # (c) Diverse constrained_ep layout for baseline archive (enables 270/300 clean-truck reuse!)
        if include_ep_archive and not has_weight_ratio and not budget.exhausted(reserve_ms=3500.0):
            s_start = now_epoch_ms()
            t0 = time.perf_counter()
            big = ttypes[t_names_by_vol[0]]
            fl, rest = constrained_ep.pack_fixed_fleet(
                items_all, [big, big], level=int(spec.get("level", 4)), ep_cap=300,
                support_ratio=alpha, clearance=delta, max_pressure=max_p,
            )
            ms = (time.perf_counter() - t0) * 1000.0
            if not rest and fl:
                cand_ep = fleet_legacy_to_v2(fl, spec)
                pt = self._record_and_admit(
                    cand=cand_ep,
                    spec=spec,
                    spec_sha256=spec_sha256,
                    rule_id=rule_id,
                    solver_id="internal:constrained_ep",
                    strategy=strategy_label,
                    solve_ms=ms,
                    solve_start=s_start,
                    solve_end=now_epoch_ms(),
                    budget=budget,
                    frontier=frontier,
                    note="baseline_diverse_ep_archive(ep_cap=300)",
                )
                if pt:
                    admitted.append(pt)

        return admitted


# =============================================================================
# 4. CONTINUOUS OR EXPERIMENT SCENARIO SUITE (300-ITEM REAL INSTANCE + 4 SHIFTS)
# =============================================================================


def build_4shift_sequence() -> list[tuple[str, str, dict[str, Any]]]:
    """Build baseline S0 + 4 sequential unpreset rule shifts on the real 300-item instance."""
    data_dir = BOXPACK_REFS / "data"
    cat = load_catalog_csv(data_dir / "items.csv")
    trucks = load_trucks_csv(data_dir / "trucks.csv")

    catalog = {
        k: {"dims": list(v["dims"]), "weight": int(v["weight"]), "kind": v["kind"], "qty": int(v["qty"])}
        for k, v in cat.items()
    }

    # S0: Baseline L4 with realistic heterogeneous tariff (agile van 车型1 vs heavy freight 车型2)
    s0 = {
        "level": 4,
        "params": {"alpha": "0.8", "pressure": "500", "delta": "3"},
        "pressure_model": "chain_area_v1",
        "clearance_from_level": 4,
        "require_complete": True,
        "catalog": copy.deepcopy(catalog),
        "trucks": {
            "车型1": {"dims": list(trucks["车型1"]["dims"]), "cap_weight": int(trucks["车型1"]["cap_weight"]), "base_fee": "320", "weight_fee": "0.02"},
            "车型2": {"dims": list(trucks["车型2"]["dims"]), "cap_weight": int(trucks["车型2"]["cap_weight"]), "base_fee": "1200", "weight_fee": "0.08"},
        },
        "extra_rules": [],
    }

    # Shift 1 (S0 -> S1): Parameter relaxation p: 500 -> 600 kg/m^2
    s1 = copy.deepcopy(s0)
    s1["params"]["pressure"] = "600"

    # Shift 2 (S1 -> S2): Homogeneous linear fee switch (uniform b=700, c=0.05 across fleet)
    s2 = copy.deepcopy(s1)
    s2["trucks"]["车型1"]["base_fee"] = "700"
    s2["trucks"]["车型1"]["weight_fee"] = "0.05"
    s2["trucks"]["车型2"]["base_fee"] = "700"
    s2["trucks"]["车型2"]["weight_fee"] = "0.05"

    # Shift 3 (S2 -> S3): Structural TRUCK_FORBID_NAMES (fragile G3 off heavy 车型2; bulky G4 off small 车型1)
    # + restored realistic heterogeneous tariff (车型1: b=450, c=0.05; 车型2: b=700, c=0.03)
    s3 = copy.deepcopy(s2)
    s3["trucks"]["车型1"]["base_fee"] = "450"
    s3["trucks"]["车型1"]["weight_fee"] = "0.05"
    s3["trucks"]["车型2"]["base_fee"] = "700"
    s3["trucks"]["车型2"]["weight_fee"] = "0.03"
    s3["extra_rules"] = [
        {"type": "TRUCK_FORBID_NAMES", "truck_type": "车型2", "names": ["G3"]},
        {"type": "TRUCK_FORBID_NAMES", "truck_type": "车型1", "names": ["G4"]},
    ]

    # Shift 4 (S3 -> S4): FORBID_MIX_KINDS(standard, oriented) + MAX_TRUCK_WEIGHT_RATIO(0.30)
    # + strong heterogeneous fee tradeoff (车型1: b=280, c=0.01 vs 车型2: b=950, c=0.08)
    # Produces a genuine 3-point non-dominated (N, C) Pareto frontier!
    s4 = copy.deepcopy(s3)
    s4["trucks"]["车型1"]["base_fee"] = "280"
    s4["trucks"]["车型1"]["weight_fee"] = "0.01"
    s4["trucks"]["车型2"]["base_fee"] = "950"
    s4["trucks"]["车型2"]["weight_fee"] = "0.08"
    s4["extra_rules"] = [
        {"type": "FORBID_MIX_KINDS", "kinds": ["standard", "oriented"]},
        {"type": "MAX_TRUCK_WEIGHT_RATIO", "max_ratio": "0.30"},
    ]

    return [
        ("S0_BASELINE_HETERO", "Baseline L4 heterogeneous fleet (p=500)", s0),
        ("S1_PARAM_RELAX_P600", "Shift 1: Parameter relaxation p: 500 -> 600", s1),
        ("S2_HOMOG_FEE_B700_C005", "Shift 2: Homogeneous linear fee (b=700, c=0.05)", s2),
        ("S3_TRUCK_FORBID_G3_G4", "Shift 3: TRUCK_FORBID_NAMES (T2!G3, T1!G4)", s3),
        ("S4_MIX_FORBID_HETERO_PARETO", "Shift 4: FORBID_MIX_KINDS + MAX_WEIGHT_RATIO(0.30) + hetero fee Pareto", s4),
    ]


def verify_box_swap_golden_fixture(adapter: BoxpackDomainAdapter) -> dict[str, Any]:
    """Positive unit check proving Tier 2 `box_swap` succeeds when violation closure <= 4
    on the 6-box 3-layer golden fixture under UNIQUE_NAME(max_per_truck=1).
    """
    spec_old = {
        "level": 4,
        "params": {"alpha": "0.8", "pressure": "500", "delta": "3"},
        "pressure_model": "chain_area_v1",
        "clearance_from_level": 4,
        "require_complete": True,
        "catalog": {
            "S": {"dims": [50, 50, 50], "weight": 10, "kind": "standard", "qty": 2},
            "A": {"dims": [50, 50, 50], "weight": 10, "kind": "standard", "qty": 2},
            "F": {"dims": [50, 50, 50], "weight": 2, "kind": "fragile", "qty": 2},
        },
        "trucks": {
            "T": {"dims": [100, 100, 200], "cap_weight": 500, "base_fee": "200", "weight_fee": "1"},
        },
        "extra_rules": [],
    }
    # Truck 1 has S-000, S-001, F-000; Truck 2 has A-000, A-001, F-001 -> valid under spec_old
    cand_old = {
        "v": 2,
        "coordinate_system": "internal",
        "fleet": [
            {
                "truck_id": 1,
                "truck_type": "T",
                "boxes": [
                    {"serial": "S-000", "x": 0, "y": 0, "z": 0, "r": 1},
                    {"serial": "S-001", "x": 0, "y": 0, "z": 50, "r": 1},
                    {"serial": "F-000", "x": 0, "y": 0, "z": 100, "r": 1},
                ],
            },
            {
                "truck_id": 2,
                "truck_type": "T",
                "boxes": [
                    {"serial": "A-000", "x": 0, "y": 0, "z": 0, "r": 1},
                    {"serial": "A-001", "x": 0, "y": 0, "z": 50, "r": 1},
                    {"serial": "F-001", "x": 0, "y": 0, "z": 100, "r": 1},
                ],
            },
        ],
    }
    spec_new = copy.deepcopy(spec_old)
    spec_new["extra_rules"] = [{"type": "UNIQUE_NAME", "max_per_truck": 1}]
    _, sha_new = adapter.pin_spec("GOLDEN_6BOX_UNIQUE", spec_new)
    v_before = adapter.verify(cand_old, spec_new, sha_new)
    t0 = time.perf_counter()
    sw_cand, sw_ver, trials, why = adapter.try_box_swap_repair(
        cand_old, spec_new, sha_new, v_before["violation_witness"], max_closure=4, max_trials=8
    )
    ms = (time.perf_counter() - t0) * 1000.0
    return {
        "ok_before": v_before["ok"],
        "violations_before": v_before["summary_by_rule"],
        "closure_before": sum(len(w["serials"]) for w in v_before["violation_witness"]),
        "ok_after": bool(sw_ver and sw_ver["ok"]),
        "trials": trials,
        "reason": why,
        "wall_ms": round(ms, 3),
        "objectives_after": sw_ver["objectives"] if sw_ver else None,
    }


# =============================================================================
# 5. MAIN CONTINUOUS LOOP ORCHESTRATOR & EQUAL-BUDGET EVALUATOR
# =============================================================================


def run_continuous_loop(
    out_dir: Path,
    budget_s: float = 15.0,
    *,
    skip_lean: bool = False,
    emit_signals: bool = True,
    strategy_name: str = "reuse",
) -> dict[str, Any]:
    """Execute the autonomous budgeted OR continuous experiment loop across S0 -> S1 -> S2 -> S3 -> S4."""
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"co-loop-{strategy_name}-{now_epoch_ms()}"
    ledger_path = out_dir / "cost_ledger.jsonl"
    if ledger_path.exists():
        ledger_path.unlink()
    ledger = CostLedger(ledger_path, run_id=run_id)
    signals = OrxSignalEmitter(emit_stdout=emit_signals, log_path=out_dir / "orx_signals.log")
    budget = BudgetTracker(budget_s=budget_s)
    adapter = BoxpackDomainAdapter(ledger=ledger, out_dir=out_dir)

    signals.declare_plan([
        {"phase": "lean_gate", "of": 1, "unit": "cert"},
        {"phase": "baseline_S0", "of": 1, "unit": "shift"},
        {"phase": "continuous_shifts", "of": 4, "unit": "shift"},
    ])

    # Step 0: Real Lean 4 bwrap kernel verification gate
    lean_receipt = run_real_lean_gate(out_dir, ledger, budget, skip_lean=skip_lean)
    signals.emit_step(
        "lean_gate",
        1,
        "cert",
        {
            "lean_verified": 1 if lean_receipt["ok"] else 0,
            "lean_theorems": len(lean_receipt.get("theorems_audited", {})),
            "lean_wall_ms": round(lean_receipt.get("wall_ms_outer", lean_receipt.get("wall_ms", 0.0)), 1),
            "lean_bwrap": 1 if lean_receipt.get("isolation") == "bwrap-ro-root" else 0,
        },
    )

    sequence = build_4shift_sequence()
    archive: list[VerifiedPoint] = []
    shift_records: list[dict[str, Any]] = []
    pareto_history: dict[str, Any] = {}

    # Step 1: Baseline S0 discovery
    s0_id, s0_desc, s0_spec = sequence[0]
    _, s0_sha = adapter.pin_spec(s0_id, s0_spec)
    t_s0 = time.perf_counter()
    s0_frontier = ExactParetoFrontier()
    s0_pts = adapter.solve_portfolio(
        s0_spec,
        s0_sha,
        s0_id,
        budget,
        s0_frontier,
        rule_aware=True,
        time_cap_s=min(7.5, budget.remaining_s() * 0.55),
        strategy_label=strategy_name,
        include_ep_archive=(strategy_name == "reuse"),
    )
    archive.extend(s0_pts)
    s0_ms = (time.perf_counter() - t_s0) * 1000.0
    s0_summary = s0_frontier.summary_dict()
    pareto_history[s0_id] = s0_summary

    signals.emit_step(
        "baseline_S0",
        1,
        "shift",
        {
            "verified": 1 if s0_summary["size"] > 0 else 0,
            "truck_count": s0_summary["best_N"],
            "fleet_cost": s0_summary["best_C"],
            "pareto_size": s0_summary["size"],
            "pareto_hv": s0_summary["hypervolume_float"],
            "shift_wall_ms": round(s0_ms, 1),
            "budget_spent_ms": round(budget.elapsed_ms(), 1),
        },
    )
    for pt in s0_frontier.points:
        signals.emit_row(
            "pareto_front",
            {
                "rule_id": s0_id,
                "solver_id": pt.solver_id,
                "strategy": pt.strategy,
                "n_trucks": pt.n_trucks,
                "fleet_cost": round(pt.c_float, 2),
                "verified": 1,
            },
        )
    shift_records.append({
        "rule_id": s0_id,
        "description": s0_desc,
        "spec_sha256": s0_sha,
        "shift_analysis": None,
        "route_taken": "baseline_portfolio_discovery",
        "early_stop": None,
        "verified": s0_summary["size"] > 0,
        "wall_ms": round(s0_ms, 2),
        "bounds": adapter.compute_exact_bounds(s0_spec),
        "pareto": s0_summary,
    })

    # Step 2: Autonomous 4 Sequential Unpreset Rule Shifts (S1 -> S2 -> S3 -> S4)
    prev_spec = s0_spec
    for shift_idx, (rule_id, desc, new_spec) in enumerate(sequence[1:], 1):
        t_shift = time.perf_counter()
        _, new_sha = adapter.pin_spec(rule_id, new_spec)
        frontier = ExactParetoFrontier()
        bounds = adapter.compute_exact_bounds(new_spec)

        # (a) Semantic Rule-Diff Analysis
        t_diff = time.perf_counter()
        diff = RuleDiffAnalyzer.analyze(prev_spec, new_spec)
        diff_ms = (time.perf_counter() - t_diff) * 1000.0
        budget.record_phase("adapt", diff_ms)

        route_taken = ""
        early_stop: str | None = None
        lean_cert_info: dict[str, Any] = {}
        repair_info: dict[str, Any] = {}

        if budget.exhausted(reserve_ms=100.0):
            route_taken = "budget_exhausted_skipped"
            early_stop = "BUDGET_EXHAUSTED"
        else:
            # (b) Tier 1: Lean Certificate Gate (skip-rerun / Proven Optimal early stop)
            lean_cert_info = adapter.check_lean_certificate(diff, prev_spec, new_spec, archive, lean_receipt)
            if lean_cert_info["certified"]:
                early_stop = lean_cert_info["early_stop"]
                suffix = early_stop.lower().removeprefix("lean_")
                route_taken = f"tier1_lean_{suffix}"
                # Always run independent exact_verifier replay on archived points (never trust unverified transfer!)
                replayed_pts: list[VerifiedPoint] = []
                for pt in archive:
                    base_solver = pt.solver_id
                    while base_solver.startswith("lean_reuse(") and base_solver.endswith(")"):
                        base_solver = base_solver[len("lean_reuse("):-1]
                    v_s = now_epoch_ms()
                    tv = time.perf_counter()
                    ver = adapter.verify(pt.candidate, new_spec, new_sha)
                    v_ms = (time.perf_counter() - tv) * 1000.0
                    budget.record_phase("verify", v_ms)
                    ok = bool(ver["ok"])
                    obj = ver["objectives"] if ok else None
                    ledger.append(
                        strategy=strategy_name,
                        rule_id=rule_id,
                        phase="verify",
                        solver_id=f"lean_reuse:{base_solver}",
                        start_ms=v_s,
                        end_ms=now_epoch_ms(),
                        wall_ms=v_ms,
                        status="ok" if ok else "rejected",
                        verified=ok,
                        n_trucks=obj["N"] if obj else None,
                        fleet_cost=obj["C_float"] if obj else None,
                        violation_count=ver["violation_count"],
                        note=f"{early_stop} via {lean_cert_info['theorem']}",
                    )
                    if ok:
                        new_pt = adapter.make_verified_point(
                            rule_id=rule_id,
                            solver_id=f"lean_reuse({base_solver})",
                            strategy=strategy_name,
                            cand=pt.candidate,
                            ver=ver,
                            wall_ms=v_ms,
                            note=f"{early_stop}: {lean_cert_info['theorem']}",
                        )
                        frontier.try_add(new_pt, verified=True)
                        replayed_pts.append(new_pt)
                        # If PROVEN_OPTIMAL achieved on N=N_lb and C=C_lb, stop replaying immediately!
                        if early_stop == "PROVEN_OPTIMAL" and new_pt.n_trucks == bounds["N_lb"] and new_pt.c_exact == Fraction(bounds["C_lb_exact"]):
                            break
                if replayed_pts:
                    archive = replayed_pts + [p for p in archive if all(p.candidate_sha256 != r.candidate_sha256 for r in replayed_pts)]

            else:
                # (c) Tier 2 -> Tier 3: Exact Verifier Replay + Violation Witness Diagnosis + Local Repair
                # Note: try_local_repair logs all verify, box_swap, and truck_rebuild (ok & fail) rows directly to ledger!
                repair_info = adapter.try_local_repair(
                    new_spec, new_sha, archive, budget, rule_id=rule_id, strategy_label=strategy_name
                )
                route_taken = repair_info["tier"]
                for cand, ver, rep_ms, rep_note in repair_info.get("repaired_candidates", []):
                    pt = adapter.make_verified_point(
                        rule_id=rule_id,
                        solver_id=route_taken,
                        strategy=strategy_name,
                        cand=cand,
                        ver=ver,
                        wall_ms=rep_ms,
                        note=rep_note,
                    )
                    frontier.try_add(pt, verified=True)
                    archive.append(pt)

                # Check rule-tightened N-optimality early stop after Tier 3 truck_rebuild!
                if frontier.points and frontier.best_n() == bounds["N_lb"] and route_taken == "tier3_truck_rebuild":
                    early_stop = "RULE_N_OPTIMAL_TRUCK_REBUILD"
                elif not frontier.points or diff.shift_class == "fee_heterogeneous" or "fee_heterogeneous" in diff.sub_tags:
                    # (d) Tier 4: Escalate to Multi-Solver Portfolio Cold Rewrite (sweeps full Pareto front!)
                    if not frontier.points:
                        route_taken = "tier4_portfolio_cold_rewrite"
                    else:
                        route_taken = f"{route_taken}+tier4_pareto_sweep"
                    new_pts = adapter.solve_portfolio(
                        new_spec,
                        new_sha,
                        rule_id,
                        budget,
                        frontier,
                        rule_aware=True,
                        time_cap_s=min(5.0, budget.remaining_s()),
                        strategy_label=strategy_name,
                    )
                    archive.extend(new_pts)

        shift_ms = (time.perf_counter() - t_shift) * 1000.0
        f_summary = frontier.summary_dict()
        pareto_history[rule_id] = f_summary
        verified_ok = f_summary["size"] > 0

        # Emit ::orx:: scalar step + pareto_front rows + rule_shifts summary row
        signals.emit_step(
            "continuous_shifts",
            4,
            "shift",
            {
                "verified": 1 if verified_ok else 0,
                "truck_count": f_summary["best_N"] if verified_ok else None,
                "fleet_cost": f_summary["best_C"] if verified_ok else None,
                "pareto_size": f_summary["size"],
                "pareto_hv": f_summary["hypervolume_float"],
                "shift_wall_ms": round(shift_ms, 1),
                "budget_spent_ms": round(budget.elapsed_ms(), 1),
                "early_stop": early_stop or "none",
            },
        )
        signals.emit_row(
            "rule_shifts",
            {
                "shift_id": rule_id,
                "shift_class": diff.shift_class,
                "route": route_taken,
                "early_stop": early_stop or "none",
                "verified": 1 if verified_ok else 0,
                "pareto_size": f_summary["size"],
                "best_n": f_summary["best_N"] if verified_ok else None,
                "best_c": f_summary["best_C"] if verified_ok else None,
                "pareto_hv": f_summary["hypervolume_float"],
                "wall_ms": round(shift_ms, 1),
            },
        )
        for pt in frontier.points:
            signals.emit_row(
                "pareto_front",
                {
                    "rule_id": rule_id,
                    "solver_id": pt.solver_id,
                    "strategy": pt.strategy,
                    "n_trucks": pt.n_trucks,
                    "fleet_cost": round(pt.c_float, 2),
                    "verified": 1,
                },
            )

        shift_records.append({
            "rule_id": rule_id,
            "description": desc,
            "spec_sha256": new_sha,
            "shift_analysis": diff.to_dict(),
            "route_taken": route_taken,
            "early_stop": early_stop,
            "lean_certificate": lean_cert_info,
            "repair_trace": {
                k: v for k, v in repair_info.items() if k != "repaired_candidates"
            } if repair_info else None,
            "verified": verified_ok,
            "wall_ms": round(shift_ms, 2),
            "bounds": bounds,
            "pareto": f_summary,
        })
        prev_spec = new_spec

    # Run 6-box golden positive check for Tier 2 box_swap
    box_swap_fixture = verify_box_swap_golden_fixture(adapter)

    pareto_out = {
        "schema": "co-orx-pareto-frontier-v1",
        "run_id": run_id,
        "verifier": "co-orx-exact-v2",
        "verifier_sha256": adapter.pinned_verifier_sha,
        "lean_gate": {
            "ok": lean_receipt["ok"],
            "isolation": lean_receipt.get("isolation"),
            "theorems_audited": lean_receipt.get("theorems_audited", {}),
            "wall_ms": lean_receipt.get("wall_ms_outer", lean_receipt.get("wall_ms", 0.0)),
        },
        "budget": budget.snapshot(),
        "frontiers_by_rule": pareto_history,
    }
    (out_dir / "pareto_frontier.json").write_text(
        json.dumps(pareto_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    summary = {
        "run_id": run_id,
        "strategy": strategy_name,
        "budget": budget.snapshot(),
        "lean_gate": pareto_out["lean_gate"],
        "shifts_passed": sum(1 for r in shift_records[1:] if r["verified"]),
        "shifts_total": len(shift_records) - 1,
        "total_pareto_hv_shifts": round(sum(r["pareto"]["hypervolume_float"] for r in shift_records[1:]), 2),
        "shifts": shift_records,
        "box_swap_golden_fixture": box_swap_fixture,
        "signal_lines_count": len(signals.lines),
        "artifacts": {
            "cost_ledger": str(ledger_path),
            "pareto_frontier": str(out_dir / "pareto_frontier.json"),
            "orx_signals_log": str(out_dir / "orx_signals.log"),
            "lean_receipt": str(out_dir / "lean_receipt.json"),
        },
    }
    (out_dir / "loop_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def run_equal_budget_comparison(out_dir: Path, budget_s: float = 15.0) -> dict[str, Any]:
    """Innovation 3: Equal-budget evaluation across `fixed`, `preset`, `cold`, and `reuse`
    on the exact same 4 sequential unpreset rule shifts (`S1..S4`) under fixed wall-clock budget.
    """
    cmp_dir = out_dir / "equal_budget"
    cmp_dir.mkdir(parents=True, exist_ok=True)
    sequence = build_4shift_sequence()
    s0_id, _, s0_spec = sequence[0]

    # Shared baseline S0 discovery (identical starting incumbent pool for fair shift-budget comparison)
    setup_ledger = CostLedger(cmp_dir / "setup_s0.jsonl", run_id="setup-s0")
    setup_budget = BudgetTracker(budget_s=30.0)
    setup_adapter = BoxpackDomainAdapter(setup_ledger, cmp_dir)
    _, s0_sha = setup_adapter.pin_spec(s0_id, s0_spec)
    s0_front = ExactParetoFrontier()
    s0_archive = setup_adapter.solve_portfolio(
        s0_spec, s0_sha, s0_id, setup_budget, s0_front,
        rule_aware=True, time_cap_s=10.0, strategy_label="baseline", include_ep_archive=True,
    )
    best_s0_single = min(s0_front.points, key=lambda p: p.n_trucks)

    results: dict[str, Any] = {"budget_s": budget_s, "strategies": {}}
    unified_ledger_path = cmp_dir / "equal_budget_ledger.jsonl"
    if unified_ledger_path.exists():
        unified_ledger_path.unlink()

    for strat in ("fixed", "preset", "cold", "reuse"):
        s_dir = cmp_dir / strat
        s_dir.mkdir(parents=True, exist_ok=True)
        ledger = CostLedger(unified_ledger_path, run_id=f"eq-{strat}")
        adapter = BoxpackDomainAdapter(ledger=ledger, out_dir=s_dir)
        archive = copy.deepcopy(s0_archive)
        budget = BudgetTracker(budget_s=budget_s)

        lean_receipt: dict[str, Any] = {"ok": False}
        if strat == "reuse":
            lean_receipt = run_real_lean_gate(s_dir, ledger, budget, skip_lean=False)

        prev_spec = s0_spec
        shift_rows = []

        for rule_id, _, new_spec in sequence[1:]:
            t0 = time.perf_counter()
            ad_start = now_epoch_ms()
            t_ad = time.perf_counter()
            _, new_sha = adapter.pin_spec(rule_id, new_spec)
            frontier = ExactParetoFrontier()
            bounds = adapter.compute_exact_bounds(new_spec)
            diff = RuleDiffAnalyzer.analyze(prev_spec, new_spec) if strat == "reuse" else None
            ad_ms = (time.perf_counter() - t_ad) * 1000.0
            budget.record_phase("adapt", ad_ms)
            ledger.append(
                strategy=strat, rule_id=rule_id, phase="adapt", solver_id="spec_pin_and_diff",
                start_ms=ad_start, end_ms=now_epoch_ms(), wall_ms=ad_ms,
                status="ok", verified=None,
                note=f"shift={diff.shift_class}" if diff else "spec_pin",
            )
            route = strat

            if budget.exhausted(reserve_ms=100.0):
                route = "budget_exhausted"
            elif strat == "fixed":
                # Blind replay of S0 primary incumbent
                v_s = now_epoch_ms()
                tv = time.perf_counter()
                ver = adapter.verify(best_s0_single.candidate, new_spec, new_sha)
                v_ms = (time.perf_counter() - tv) * 1000.0
                budget.record_phase("verify", v_ms)
                ok = bool(ver["ok"])
                obj = ver["objectives"] if ok else None
                ledger.append(
                    strategy="fixed", rule_id=rule_id, phase="verify", solver_id="fixed_replay",
                    start_ms=v_s, end_ms=now_epoch_ms(), wall_ms=v_ms,
                    status="ok" if ok else "rejected", verified=ok,
                    n_trucks=obj["N"] if obj else None, fleet_cost=obj["C_float"] if obj else None,
                    violation_count=ver["violation_count"],
                    note="ok" if ok else f"viol={ver['summary_by_rule']}",
                )
                if ok:
                    frontier.try_add(
                        adapter.make_verified_point(
                            rule_id=rule_id, solver_id="fixed_replay", strategy="fixed",
                            cand=best_s0_single.candidate, ver=ver, wall_ms=v_ms, note="fixed",
                        ),
                        verified=True,
                    )
            elif strat == "preset":
                # Rule-unaware preset portfolio (`block_search` + `boxstacks`) ignoring unpreset extra_rules
                adapter.solve_portfolio(
                    new_spec, new_sha, rule_id, budget, frontier,
                    rule_aware=False, time_cap_s=min(3.0, budget.remaining_s()), strategy_label="preset",
                )
            elif strat == "cold":
                # Cold rule-aware rewrite from scratch on EVERY shift (no Lean skip, no truck_rebuild!)
                adapter.solve_portfolio(
                    new_spec, new_sha, rule_id, budget, frontier,
                    rule_aware=True, time_cap_s=min(4.0, budget.remaining_s()), strategy_label="cold",
                )
            elif strat == "reuse":
                assert diff is not None
                cert = adapter.check_lean_certificate(diff, prev_spec, new_spec, archive, lean_receipt)
                if cert["certified"]:
                    route = f"lean_{cert['early_stop'].lower().removeprefix('lean_')}"
                    for pt in archive:
                        base_solver = pt.solver_id
                        while base_solver.startswith("lean_reuse(") and base_solver.endswith(")"):
                            base_solver = base_solver[len("lean_reuse("):-1]
                        v_s = now_epoch_ms()
                        tv = time.perf_counter()
                        ver = adapter.verify(pt.candidate, new_spec, new_sha)
                        v_ms = (time.perf_counter() - tv) * 1000.0
                        budget.record_phase("verify", v_ms)
                        ok = bool(ver["ok"])
                        obj = ver["objectives"] if ok else None
                        ledger.append(
                            strategy="reuse", rule_id=rule_id, phase="verify",
                            solver_id=f"lean_reuse:{base_solver}",
                            start_ms=v_s, end_ms=now_epoch_ms(), wall_ms=v_ms,
                            status="ok" if ok else "rejected", verified=ok,
                            n_trucks=obj["N"] if obj else None,
                            fleet_cost=obj["C_float"] if obj else None,
                            violation_count=ver["violation_count"],
                            note=f"{cert['early_stop']} via {cert['theorem']}",
                        )
                        if ok:
                            npt = adapter.make_verified_point(
                                rule_id=rule_id, solver_id=f"lean_reuse({base_solver})", strategy="reuse",
                                cand=pt.candidate, ver=ver, wall_ms=v_ms, note=cert["early_stop"],
                            )
                            frontier.try_add(npt, verified=True)
                            if cert["early_stop"] == "PROVEN_OPTIMAL" and npt.n_trucks == bounds["N_lb"]:
                                break
                else:
                    rep = adapter.try_local_repair(
                        new_spec, new_sha, archive, budget, rule_id=rule_id, strategy_label="reuse"
                    )
                    route = rep["tier"]
                    for cand, ver, rep_ms, rep_note in rep.get("repaired_candidates", []):
                        npt = adapter.make_verified_point(
                            rule_id=rule_id, solver_id=route, strategy="reuse",
                            cand=cand, ver=ver, wall_ms=rep_ms, note=rep_note,
                        )
                        frontier.try_add(npt, verified=True)
                        archive.append(npt)
                    if frontier.points and frontier.best_n() == bounds["N_lb"] and route == "tier3_truck_rebuild":
                        route = "tier3_truck_rebuild(N_opt)"
                    elif not frontier.points or diff.shift_class == "fee_heterogeneous" or "fee_heterogeneous" in diff.sub_tags:
                        route = "tier4_portfolio_cold_rewrite" if not frontier.points else f"{route}+tier4_pareto_sweep"
                        pts = adapter.solve_portfolio(
                            new_spec, new_sha, rule_id, budget, frontier,
                            rule_aware=True, time_cap_s=min(4.0, budget.remaining_s()), strategy_label="reuse",
                        )
                        archive.extend(pts)

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            fsum = frontier.summary_dict()
            shift_rows.append({
                "rule_id": rule_id,
                "route": route,
                "verified": fsum["size"] > 0,
                "pareto_size": fsum["size"],
                "best_N": fsum["best_N"],
                "best_C": fsum["best_C"],
                "hv": fsum["hypervolume_float"],
                "wall_ms": round(elapsed_ms, 1),
                "points": [(p["N"], p["C_float"]) for p in fsum["points"]],
            })
            prev_spec = new_spec

        results["strategies"][strat] = {
            "shifts_passed": sum(1 for r in shift_rows if r["verified"]),
            "shifts_total": len(shift_rows),
            "total_wall_ms": round(budget.elapsed_ms(), 1),
            "total_hv": round(sum(r["hv"] for r in shift_rows), 2),
            "phase_breakdown_ms": budget.snapshot()["phase_breakdown_ms"],
            "shifts": shift_rows,
        }

    (cmp_dir / "equal_budget_comparison.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return results


def print_continuous_report(summary: dict[str, Any]) -> None:
    print("\n=== OR-DEDICATED CONTINUOUS EXPERIMENT LOOP SUMMARY ===")
    print(f"Run ID:     {summary['run_id']}")
    print(f"Budget:     {summary['budget']['elapsed_ms']:.1f} ms / {summary['budget']['budget_ms']:.1f} ms")
    print(f"Phases:     {summary['budget']['phase_breakdown_ms']}")
    print(f"Lean Gate:  ok={summary['lean_gate']['ok']} isolation={summary['lean_gate']['isolation']} wall={summary['lean_gate']['wall_ms']} ms theorems={len(summary['lean_gate']['theorems_audited'])}")
    print(f"Shifts OK:  {summary['shifts_passed']}/{summary['shifts_total']} | Sum Pareto HV (S1..S4): {summary['total_pareto_hv_shifts']}")
    print(f"BoxSwap 6x: {summary['box_swap_golden_fixture']}")
    print("\n| Stage | Shift Class | Route Taken | Early Stop | Verified | Pareto (N, C) Front | HV | Wall (ms) |")
    print("| :--- | :--- | :--- | :--- | :-: | :--- | :---: | :---: |")
    for s in summary["shifts"]:
        sc = s["shift_analysis"]["shift_class"] if s["shift_analysis"] else "baseline"
        pts_str = ", ".join(f"({p['N']}, {p['C_float']:.1f})" for p in s["pareto"]["points"]) or "—"
        print(
            f"| {s['rule_id']} | `{sc}` | `{s['route_taken']}` | `{s['early_stop'] or '—'}` | "
            f"{'PASS' if s['verified'] else 'FAIL'} | {pts_str} | {s['pareto']['hypervolume_float']:.1f} | {s['wall_ms']:.1f} |"
        )


def print_equal_budget_report(res: dict[str, Any]) -> None:
    print(f"\n=== EQUAL-BUDGET 4-STRATEGY COMPARISON (BUDGET = {res['budget_s']:.1f}s ACROSS S1..S4) ===")
    print("| Strategy | Shifts Passed | Total Wall (ms) | Total Pareto HV | S1 (N,C) | S2 (N,C) | S3 (N,C) | S4 Pareto Front |")
    print("| :--- | :-: | :---: | :---: | :--- | :--- | :--- | :--- |")
    for strat, data in res["strategies"].items():
        cells = []
        for sh in data["shifts"]:
            if sh["verified"]:
                cells.append(", ".join(f"({n},{c:.1f})" for n, c in sh["points"]))
            else:
                cells.append(f"FAIL ({sh['route']})")
        print(
            f"| `{strat}` | {data['shifts_passed']}/{data['shifts_total']} | {data['total_wall_ms']:.1f} | "
            f"{data['total_hv']:.1f} | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]} |"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description="CO-ORX Continuous OR Experiment Loop (Proposal B Prototype)")
    ap.add_argument("--mode", choices=["continuous", "compare", "all"], default="continuous")
    ap.add_argument("--budget-s", type=float, default=15.0, help="Total wall-clock budget in seconds")
    ap.add_argument("--compare-budget-s", type=float, default=6.0, help="Tight equal-budget seconds for 4-strategy comparison")
    ap.add_argument("--out-dir", type=Path, default=Path(tempfile.gettempdir()) / "co-orx-loop-out")
    ap.add_argument("--skip-lean", action="store_true", help="Disable Lean bwrap gate (fail-closed test)")
    ap.add_argument("--quiet-signals", action="store_true", help="Do not print ::orx:: lines to stdout")
    args = ap.parse_args()

    if args.mode in ("continuous", "all"):
        summary = run_continuous_loop(
            args.out_dir,
            budget_s=args.budget_s,
            skip_lean=args.skip_lean,
            emit_signals=not args.quiet_signals,
        )
        print_continuous_report(summary)
        if summary["shifts_passed"] != summary["shifts_total"]:
            return 1

    if args.mode in ("compare", "all"):
        cmp_res = run_equal_budget_comparison(args.out_dir, budget_s=args.compare_budget_s)
        print_equal_budget_report(cmp_res)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
