#!/usr/bin/env python3
"""CO-ORX Declarative Multi-Solver Portfolio Router (Route C1) & Hybrid Composition Engine (Route C2).

Capabilities:
  1. Validates `solvers_registry.json` & individual manifests (`co-solver.toml` / JSON)
     against `solver_manifest.schema.json` rules (zero third-party dependencies).
  2. Cryptographic anti-cheat pre-flight gate: checks SHA-256 of the locked verifier,
     spec (when expected hash given), and every solver's binary/entry + adapter BEFORE launch.
  3. Extracts required hard constraints & soft multi-objective features from any `spec.json`.
  4. Scores, filters, and explains solver selection via the Constraint-Capability Matrix:
       - `routed_c1`: Capability-guided portfolio routing with Pareto-diversity selection.
       - `blind_all`: Naive baseline running all registered solvers in the family.
       - `hybrid_c2`: Two-stage composition (Stage 1 fast global/heterogeneous solver +
                      Stage 2 witness-guided truck-level freeze & L4/rule-aware repair).
  5. Independently verifies EVERY candidate exclusively through `exact_verifier.py`
     (never trusts solver-reported scores or claimed capabilities).
  6. Computes exact rational `(N, C_exact)` non-dominated Pareto frontier, appends
     phase events to `cost_ledger.jsonl`, and emits `::orx::` scalar signals.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from typing import Any

REGISTRY_DIR = Path(__file__).resolve().parent
DEFAULT_REGISTRY = REGISTRY_DIR / "solvers_registry.json"

ENGINE_ROOT = REGISTRY_DIR.parent
BOXPACK_DIR = Path(os.environ.get("CO_ORX_BOXPACK_DIR", str(Path.home() / "co-side-refs" / "boxpack-harness")))
PACKINGSOLVER_BUILD = Path(os.environ.get("CO_ORX_PACKINGSOLVER_BUILD", str(Path.home() / "co-side-refs" / "packingsolver" / "build")))
for _p in (ENGINE_ROOT / "verifier", ENGINE_ROOT / "adapters", BOXPACK_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

def expand_placeholders(val: str) -> str:
    return (
        val.replace("{ENGINE_ROOT}", str(ENGINE_ROOT))
        .replace("{BOXPACK_DIR}", str(BOXPACK_DIR))
        .replace("{PACKINGSOLVER_BUILD}", str(PACKINGSOLVER_BUILD))
    )

from exact_verifier import KIND_MAP  # noqa: E402

ORIGINAL_G1_G5_SIG = {
    "G1": ((60, 40, 30), "standard", 12),
    "G2": ((50, 35, 25), "standard", 8),
    "G3": ((70, 50, 40), "fragile", 15),
    "G4": ((80, 60, 50), "oriented", 25),
    "G5": ((40, 40, 60), "oriented", 18),
}

ALLOWED_FAMILIES = {"3d_bpp", "cvrp", "milp", "scheduling"}
ALLOWED_RUNTIMES = {"python", "native_cpp", "rust", "julia", "container"}
ALLOWED_SPEED_TIERS = {"ultra_fast", "fast", "medium", "slow"}
ALLOWED_OBJ_FOCUS = {"min_N", "min_C", "pareto_hybrid", "single_objective", "exact_bound"}
ALLOWED_CAP_LEVELS = {"native", "approx", "post_repair", "unsupported"}
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SOLVER_ID_RE = re.compile(r"^[a-z][a-z0-9_\-]{2,63}$")

SPEED_BONUS = {"ultra_fast": 28, "fast": 18, "medium": 10, "slow": -15}


class IntegrityError(RuntimeError):
    """Raised when SHA-256 verification fails for verifier, spec, or solver artifacts."""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


def validate_manifest(m: dict[str, Any]) -> list[str]:
    """Validate a single OR solver manifest against `solver_manifest.schema.json`."""
    errs: list[str] = []
    required_top = [
        "schema_version", "solver_id", "display_name", "version",
        "problem_family", "runtime", "artifacts", "invocation", "resources", "capabilities",
    ]
    for k in required_top:
        if k not in m:
            errs.append(f"missing required field: {k}")
    if errs:
        return errs

    if m["schema_version"] != "co-orx-solver-manifest-v1":
        errs.append(f"bad schema_version: {m['schema_version']!r}")
    if not isinstance(m["solver_id"], str) or not SOLVER_ID_RE.match(m["solver_id"]):
        errs.append(f"invalid solver_id: {m['solver_id']!r}")
    if m["problem_family"] not in ALLOWED_FAMILIES:
        errs.append(f"unsupported problem_family: {m['problem_family']!r}")
    if m["runtime"] not in ALLOWED_RUNTIMES:
        errs.append(f"unsupported runtime: {m['runtime']!r}")

    art = m["artifacts"]
    if not isinstance(art, dict) or not art.get("binary_or_entry"):
        errs.append("artifacts.binary_or_entry required")
    if not isinstance(art.get("sha256"), str) or not HEX64_RE.match(art["sha256"]):
        errs.append("artifacts.sha256 must be 64 lowercase hex chars")
    if art.get("adapter_entry") is not None:
        if not isinstance(art.get("adapter_sha256"), str) or not HEX64_RE.match(art["adapter_sha256"]):
            errs.append("artifacts.adapter_sha256 required (64 hex) when adapter_entry is set")

    inv = m["invocation"]
    if not isinstance(inv, dict) or not inv.get("command_template"):
        errs.append("invocation.command_template required")
    ioc = inv.get("io_contract", {}) if isinstance(inv, dict) else {}
    if ioc.get("spec_env") != "CO_ORX_SPEC" or ioc.get("output_env") != "CO_ORX_CANDIDATE_OUT":
        errs.append("invocation.io_contract must lock CO_ORX_SPEC and CO_ORX_CANDIDATE_OUT")
    if not isinstance(ioc.get("candidate_schema"), str) or not ioc["candidate_schema"]:
        errs.append("invocation.io_contract.candidate_schema required")
    if not isinstance(ioc.get("success_exit_codes"), list) or not ioc["success_exit_codes"]:
        errs.append("invocation.io_contract.success_exit_codes must be nonempty list")

    res = m["resources"]
    if not isinstance(res, dict):
        errs.append("resources must be object")
    else:
        if res.get("speed_tier") not in ALLOWED_SPEED_TIERS:
            errs.append(f"invalid speed_tier: {res.get('speed_tier')!r}")
        if res.get("objective_focus") not in ALLOWED_OBJ_FOCUS:
            errs.append(f"invalid objective_focus: {res.get('objective_focus')!r}")
        for rk in ("default_timeout_ms", "max_timeout_ms", "memory_mb"):
            if not isinstance(res.get(rk), int) or res[rk] <= 0:
                errs.append(f"resources.{rk} must be positive int")

    caps = m["capabilities"]
    if not isinstance(caps, dict) or not caps:
        errs.append("capabilities must be nonempty object")
    else:
        for ck, cv in caps.items():
            if not isinstance(cv, dict) or cv.get("level") not in ALLOWED_CAP_LEVELS:
                errs.append(f"capability {ck!r} must have level in {sorted(ALLOWED_CAP_LEVELS)}")
    return errs


def load_toml_manifest(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def load_and_validate_registry(path: Path) -> dict[str, Any]:
    locked_reg_sha = os.environ.get("CO_ORX_LOCKED_REGISTRY_SHA256", "").strip()
    if locked_reg_sha:
        actual_reg_sha = sha256_file(path)
        if actual_reg_sha != locked_reg_sha:
            raise IntegrityError(
                f"HOST_REGISTRY_LOCK_MISMATCH: expected={locked_reg_sha} actual={actual_reg_sha}"
            )
    reg = json.loads(path.read_text(encoding="utf-8"))
    if reg.get("schema_version") != "co-orx-solver-registry-v1":
        raise ValueError(f"Unsupported registry schema_version: {reg.get('schema_version')!r}")
    seen_ids: set[str] = set()
    for s in reg.get("solvers", []):
        errs = validate_manifest(s)
        if errs:
            raise ValueError(f"Invalid manifest {s.get('solver_id')}: {errs}")
        sid = s["solver_id"]
        if sid in seen_ids:
            raise ValueError(f"Duplicate solver_id in registry: {sid}")
        seen_ids.add(sid)
    return reg


def verify_verifier_integrity(registry: dict[str, Any], family: str) -> tuple[Path, str]:
    vmeta = registry.get("verifiers", {}).get(family)
    if not vmeta:
        raise IntegrityError(f"NO_TRUSTED_VERIFIER for problem_family={family!r}")
    vpath = Path(expand_placeholders(vmeta["verifier_path"]))
    expected = vmeta["verifier_sha256"]

    # Optional host-pinned verifier lock (prevents forged --registry pointing to fake verifier)
    locked_vpath = (os.environ.get("CO_ORX_LOCKED_VERIFIER_PATH") or (os.environ.get("CO_ORX_VERIFIER") if os.environ.get("CO_ORX_LOCK_VERIFIER") in ("1", "true", "TRUE", "yes") else "") or "").strip()
    locked_vsha = (os.environ.get("CO_ORX_LOCKED_VERIFIER_SHA256") or os.environ.get("CO_ORX_VERIFIER_SHA256") or "").strip()
    if locked_vpath and vpath.resolve() != Path(locked_vpath).resolve():
        raise IntegrityError(
            f"HOST_VERIFIER_LOCK_MISMATCH (path): locked={locked_vpath} registry={vpath}"
        )
    if locked_vsha and expected != locked_vsha:
        raise IntegrityError(
            f"HOST_VERIFIER_LOCK_MISMATCH (sha256): locked={locked_vsha} registry={expected}"
        )

    if not vpath.exists():
        raise IntegrityError(f"TRUSTED_VERIFIER_MISSING: {vpath}")
    actual = sha256_file(vpath)
    if actual != expected:
        raise IntegrityError(f"TRUSTED_VERIFIER_TAMPERED: expected={expected} actual={actual}")
    if locked_vsha and actual != locked_vsha:
        raise IntegrityError(f"TRUSTED_VERIFIER_TAMPERED: expected={locked_vsha} actual={actual}")
    return vpath, actual


def verify_solver_integrity(solver: dict[str, Any]) -> None:
    art = solver["artifacts"]
    bpath = Path(expand_placeholders(art["binary_or_entry"]))
    if not bpath.exists():
        raise IntegrityError(f"SOLVER_BINARY_MISSING ({solver['solver_id']}): {bpath}")
    b_actual = sha256_file(bpath)
    if b_actual != art["sha256"]:
        raise IntegrityError(
            f"SOLVER_ARTIFACT_TAMPERED ({solver['solver_id']} binary_or_entry): "
            f"expected={art['sha256']} actual={b_actual}"
        )
    if art.get("adapter_entry"):
        apath = Path(expand_placeholders(art["adapter_entry"]))
        if not apath.exists():
            raise IntegrityError(f"SOLVER_ADAPTER_MISSING ({solver['solver_id']}): {apath}")
        a_actual = sha256_file(apath)
        if a_actual != art["adapter_sha256"]:
            raise IntegrityError(
                f"SOLVER_ARTIFACT_TAMPERED ({solver['solver_id']} adapter_entry): "
                f"expected={art['adapter_sha256']} actual={a_actual}"
            )


def _is_original_g1_g5(spec: dict[str, Any]) -> bool:
    for name, c in spec.get("catalog", {}).items():
        if name not in ORIGINAL_G1_G5_SIG:
            return False
        kind = KIND_MAP.get(c["kind"], c["kind"])
        sig = (tuple(int(v) for v in c["dims"]), kind, int(c["weight"]))
        if sig != ORIGINAL_G1_G5_SIG[name]:
            return False
    return True


def extract_spec_requirements(spec: dict[str, Any]) -> dict[str, Any]:
    """Derive exact hard constraint requirements & multi-objective features from spec.json."""
    family = spec.get("problem_family", "3d_bpp")
    if family != "3d_bpp":
        # Generic fallback for CVRP/MILP/Scheduling specs carrying explicit required_capabilities
        return {
            "problem_family": family,
            "level": None,
            "hard_requirements": list(spec.get("required_capabilities", [])),
            "soft_features": list(spec.get("soft_capabilities", [])),
            "pareto_tradeoff_likely": bool(spec.get("multi_objective", False)),
            "heterogeneous_fleet_high_value": False,
            "extra_rule_types": [],
        }

    level = int(spec.get("level", 4))
    params = spec.get("params", {})
    alpha = Fraction(str(params.get("alpha", "0.8")))
    delta = Fraction(str(params.get("delta", "3")))
    clr_level = int(spec.get("clearance_from_level", 4))

    kinds = {KIND_MAP.get(c["kind"], c["kind"]) for c in spec["catalog"].values() if int(c["qty"]) > 0}

    hard: list[str] = ["L0_geometry_weight"]
    if level >= 1:
        hard.append("L1_non_floating")
    if level >= 2:
        if alpha > 0:
            hard.append("L2_support_ratio")
        if "fragile" in kinds:
            hard.append("L2_fragile_no_stack")
    if level >= 3 and "oriented" in kinds:
        hard.extend(["L3_oriented_pose", "L3_oriented_cog"])
    if level >= 4:
        hard.append("L4_chain_pressure")
    if level >= clr_level and delta > 0:
        hard.append("L4_z_clearance")

    if not _is_original_g1_g5(spec):
        hard.append("arbitrary_catalog")

    extra_rule_types: list[str] = []
    for rule in spec.get("extra_rules", []):
        rtype = rule["type"]
        cap_key = f"extra_rules.{rtype}"
        if cap_key not in hard:
            hard.append(cap_key)
        extra_rule_types.append(rtype)

    # Analyze fleet heterogeneity & fee tradeoff structure
    trucks = spec["trucks"]
    soft: list[str] = []
    pareto_tradeoff_likely = False
    hetero_high_value = False

    if len(trucks) > 1:
        heights = {int(t["dims"][2]) for t in trucks.values()}
        dims_set = {tuple(int(v) for v in t["dims"]) for t in trucks.values()}
        if len(dims_set) > 1 or len(heights) > 1:
            soft.append("heterogeneous_fleet")

        base_fees = {k: Fraction(str(t.get("base_fee", t.get("cost", 0)))) for k, t in trucks.items()}
        w_fees = {k: Fraction(str(t.get("weight_fee", 0))) for k, t in trucks.items()}
        if len(set(base_fees.values())) > 1 or len(set(w_fees.values())) > 1:
            soft.append("heterogeneous_fee")

        # Check whether (N, C) Pareto tradeoff or mixed-fleet saving is structurally plausible
        eff_delta = int(delta) if level >= clr_level else 0
        total_vol = sum(math.prod(int(v) for v in c["dims"]) * int(c["qty"]) for c in spec["catalog"].values())
        total_w = sum(int(c["weight"]) * int(c["qty"]) for c in spec["catalog"].values())
        vols = {k: t["dims"][0] * t["dims"][1] * max(1, t["dims"][2] - eff_delta) for k, t in trucks.items()}
        biggest = max(trucks.keys(), key=lambda k: vols[k])
        smallest = min(trucks.keys(), key=lambda k: vols[k])

        if total_vol > vols[biggest] or total_w > int(trucks[biggest]["cap_weight"]):
            # Needs >= 2 trucks; mixing big + small can beat big + big on cost!
            if base_fees[smallest] < base_fees[biggest]:
                hetero_high_value = True

        # Check if smaller trucks have strictly better per-kg weight fee or cheaper 2-truck cost than 1 big truck
        cost_1_big = base_fees[biggest] + w_fees[biggest] * total_w
        cost_2_small = 2 * base_fees[smallest] + w_fees[smallest] * total_w
        if (w_fees[smallest] < w_fees[biggest]) or (cost_2_small < cost_1_big) or hetero_high_value:
            pareto_tradeoff_likely = True

    return {
        "problem_family": family,
        "level": level,
        "hard_requirements": hard,
        "soft_features": soft,
        "pareto_tradeoff_likely": pareto_tradeoff_likely,
        "heterogeneous_fleet_high_value": hetero_high_value,
        "extra_rule_types": extra_rule_types,
    }


def score_and_route_solvers(
    registry: dict[str, Any],
    spec: dict[str, Any],
    *,
    budget_ms: int = 12000,
    top_k: int = 3,
    mode: str = "routed_c1",
) -> dict[str, Any]:
    """Score every solver against spec requirements via the Constraint-Capability Matrix."""
    t0 = time.perf_counter()
    reqs = extract_spec_requirements(spec)
    family = reqs["problem_family"]
    hard_reqs = reqs["hard_requirements"]
    soft_feats = reqs["soft_features"]

    family_solvers = [s for s in registry["solvers"] if s["problem_family"] == family]
    decisions: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []

    for s in family_solvers:
        caps = s["capabilities"]
        incompatible_hard: list[str] = []
        hard_score = 0
        for h in hard_reqs:
            lvl = caps.get(h, {}).get("level", "unsupported")
            if lvl == "native":
                hard_score += 10
            else:
                incompatible_hard.append(f"{h}={lvl}")

        soft_score = 0
        soft_notes: list[str] = []
        for sf in soft_feats:
            lvl = caps.get(sf, {}).get("level", "unsupported")
            high_val = (
                (sf == "heterogeneous_fleet" and reqs["heterogeneous_fleet_high_value"])
                or (sf == "heterogeneous_fee" and reqs["pareto_tradeoff_likely"])
            )
            if lvl == "native":
                bonus = 20 if (sf == "heterogeneous_fleet" and high_val) else (16 if high_val else 4)
                soft_score += bonus
                soft_notes.append(f"+{bonus}({sf}=native)")
            elif lvl == "approx":
                bonus = 3 if high_val else 1
                soft_score += bonus
                soft_notes.append(f"+{bonus}({sf}=approx)")
            else:
                pen = -12 if high_val else -4
                soft_score += pen
                soft_notes.append(f"{pen}({sf}={lvl})")

        tier = s["resources"]["speed_tier"]
        speed_score = SPEED_BONUS.get(tier, 0)
        typical_ms = int(s["resources"].get("typical_solve_ms", s["resources"]["default_timeout_ms"]))
        budget_pen = -40 if typical_ms > budget_ms else 0

        total_score = hard_score + soft_score + speed_score + budget_pen
        is_hard_compatible = len(incompatible_hard) == 0

        entry = {
            "solver_id": s["solver_id"],
            "runtime": s["runtime"],
            "speed_tier": tier,
            "typical_solve_ms": typical_ms,
            "objective_focus": s["resources"]["objective_focus"],
            "hard_compatible": is_hard_compatible,
            "incompatible_hard": incompatible_hard,
            "score": total_score,
            "score_breakdown": {
                "hard": hard_score,
                "soft": soft_score,
                "speed": speed_score,
                "budget_penalty": budget_pen,
                "soft_notes": soft_notes,
            },
            "selected": False,
            "reason": "",
            "_manifest": s,
        }
        decisions.append(entry)
        if is_hard_compatible:
            eligible.append(entry)

    selected: list[dict[str, Any]] = []
    capability_gap: dict[str, Any] | None = None

    if mode == "blind_all":
        for d in decisions:
            d["selected"] = True
            d["reason"] = "blind_all baseline: no capability filtering"
            selected.append(d)
    elif mode == "hybrid_c2":
        # Pick best Stage-1 solver: prefer hard-compatible, else best L0-L4 native stage-1 solver
        if eligible:
            eligible.sort(key=lambda d: (-d["score"], d["typical_solve_ms"], d["solver_id"]))
            pick = eligible[0]
            pick["selected"] = True
            pick["reason"] = "hybrid_c2 stage1: top hard-compatible solver"
            selected.append(pick)
        else:
            # Rank stage-1 candidates ignoring extra_rules gaps; prefer fast native_cpp L0-L4 solvers
            # that always produce a full L4 multi-truck layout for witness-guided truck-level repair.
            stage1_pool = [d for d in decisions if d["_manifest"].get("repair_hooks", {}).get("eligible_as_stage1")]
            def _s1_key(d: dict[str, Any]) -> tuple[Any, ...]:
                non_extra_gaps = [g for g in d["incompatible_hard"] if not g.startswith("extra_rules.")]
                prefer_cpp = 0 if (reqs["extra_rule_types"] and d["runtime"] == "native_cpp") else 1
                return (len(non_extra_gaps), prefer_cpp, -d["score"], d["typical_solve_ms"], d["solver_id"])
            stage1_pool.sort(key=_s1_key)
            if stage1_pool:
                pick = stage1_pool[0]
                pick["selected"] = True
                pick["reason"] = (
                    f"hybrid_c2 stage1: best L0-L4 base solver before stage2 truck-level repair "
                    f"(gaps delegated to stage2: {pick['incompatible_hard']})"
                )
                selected.append(pick)
        for d in decisions:
            if not d["selected"]:
                d["reason"] = "not selected as hybrid_c2 stage1"
    else:
        # Route C1: Capability-Guided Portfolio Router
        eligible.sort(key=lambda d: (-d["score"], d["typical_solve_ms"], d["solver_id"]))
        if not eligible:
            # Determine common missing capabilities across all solvers
            missing = sorted({g.split("=")[0] for d in decisions for g in d["incompatible_hard"]})
            capability_gap = {
                "status": "CAPABILITY_GAP",
                "missing_hard_capabilities": [h for h in hard_reqs if all(
                    s["capabilities"].get(h, {}).get("level") != "native" for s in family_solvers
                )],
                "all_gaps": missing,
                "recommended_action": "escalate_to_hybrid_c2_or_rule_aware_rewrite",
            }
            for d in decisions:
                d["reason"] = f"excluded (hard incompatible: {', '.join(d['incompatible_hard'])})"
        else:
            # Pure L0 fast path: if level == 0 and no Pareto tradeoff, top ultra_fast solver suffices
            if reqs["level"] == 0 and not reqs["pareto_tradeoff_likely"]:
                eff_k = 1
            else:
                eff_k = min(top_k, len(eligible))

            chosen_ids: set[str] = set()
            # Filter out over-budget slow solvers unless no other solver fits
            in_budget = [d for d in eligible if d["typical_solve_ms"] <= budget_ms]
            pool = in_budget if in_budget else eligible

            # Pareto-diversity selection: if heterogeneous tradeoff is likely and eff_k >= 2,
            # ensure both min_N and min_C focuses are represented when available.
            if reqs["pareto_tradeoff_likely"] and eff_k >= 2:
                best_min_n = next((d for d in pool if d["objective_focus"] == "min_N"), None)
                best_min_c = next((d for d in pool if d["objective_focus"] == "min_C"), None)
                for p in (best_min_c, best_min_n):
                    if p is not None and p["solver_id"] not in chosen_ids and len(selected) < eff_k:
                        p["selected"] = True
                        p["reason"] = f"selected (Pareto diversity: {p['objective_focus']}, score={p['score']})"
                        selected.append(p)
                        chosen_ids.add(p["solver_id"])

            for d in pool:
                if len(selected) >= eff_k:
                    break
                if d["solver_id"] in chosen_ids:
                    continue
                d["selected"] = True
                d["reason"] = f"selected (top-{eff_k} compatible, score={d['score']}, tier={d['speed_tier']})"
                selected.append(d)
                chosen_ids.add(d["solver_id"])

            # Explain non-selected solvers clearly
            for d in decisions:
                if d["selected"]:
                    continue
                if not d["hard_compatible"]:
                    d["reason"] = f"excluded (hard incompatible: {', '.join(d['incompatible_hard'])})"
                elif d["typical_solve_ms"] > budget_ms:
                    d["reason"] = f"deprioritized (typical {d['typical_solve_ms']}ms > budget {budget_ms}ms)"
                else:
                    d["reason"] = f"deprioritized (below top-{eff_k}, score={d['score']})"

    routing_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    # Strip private _manifest before returning serializable summary, return both
    return {
        "mode": mode,
        "routing_ms": routing_ms,
        "requirements": reqs,
        "capability_gap": capability_gap,
        "decisions": [{k: v for k, v in d.items() if k != "_manifest"} for d in decisions],
        "selected_manifests": [d["_manifest"] for d in selected],
    }


def invoke_external_verifier(
    verifier_path: Path,
    spec_path: Path,
    candidate_path: Path,
    expected_spec_sha: str,
) -> tuple[bool, dict[str, Any], float]:
    """Run independent exact verifier as a subprocess; never trust solver self-scores."""
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            "python3",
            str(verifier_path),
            "--spec", str(spec_path),
            "--candidate", str(candidate_path),
            "--expected-spec-sha256", expected_spec_sha,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    verify_ms = (time.perf_counter() - t0) * 1000.0
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"verifier returned non-JSON (rc={proc.returncode}): {exc}\n"
            f"stdout={proc.stdout[:400]}\nstderr={proc.stderr[:400]}"
        ) from exc
    ok = (proc.returncode == 0) and bool(report.get("ok") is True)
    return ok, report, verify_ms


def run_solver_subprocess(
    solver: dict[str, Any],
    spec_path: Path,
    cand_out: Path,
    time_limit_sec: float,
) -> tuple[bool, float, int, str]:
    """Execute a registered solver strictly via its $CO_ORX_SPEC -> $CO_ORX_CANDIDATE_OUT contract."""
    verify_solver_integrity(solver)

    cmd_tpl = expand_placeholders(solver["invocation"]["command_template"])
    ioc = solver["invocation"]["io_contract"]
    env = dict(os.environ)
    env[ioc["spec_env"]] = str(spec_path)
    env[ioc["output_env"]] = str(cand_out)
    env[ioc.get("time_limit_env", "CO_ORX_TIME_LIMIT_SEC")] = f"{max(0.5, time_limit_sec):.2f}"

    hard_timeout = max(5.0, time_limit_sec + 15.0)
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        ["bash", "-lc", cmd_tpl],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _stdout, stderr = proc.communicate(timeout=hard_timeout)
        solve_ms = (time.perf_counter() - t0) * 1000.0
        ok_rc = proc.returncode in set(ioc["success_exit_codes"])
        produced = cand_out.exists() and cand_out.stat().st_size > 0
        return (ok_rc and produced), solve_ms, proc.returncode, (stderr or "")[-400:]
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        solve_ms = (time.perf_counter() - t0) * 1000.0
        return False, solve_ms, -9, f"solver timed out after {hard_timeout:.1f}s (process group killed)"


def _pack_rule_aware_subset(
    items: list[dict[str, Any]],
    spec: dict[str, Any],
    plan_names: list[str],
) -> list[dict[str, Any]]:
    """Rule-aware L0-L4 EP packer enforcing extra_rules (`UNIQUE_NAME`, `FORBID_MIX_KINDS`,
    `TRUCK_FORBID_NAMES`, `MAX_TRUCK_WEIGHT_RATIO`) for Route C2 Stage-2 repair."""
    from internal_solver_adapter import build_truck_types, sort_items
    from src import constrained_ep

    ttypes = build_truck_types(spec)
    level = int(spec.get("level", 4))
    params = spec.get("params", {})
    alpha = float(Fraction(str(params.get("alpha", "0.8"))))
    max_p = float(Fraction(str(params.get("pressure", "500"))))
    delta = int(Fraction(str(params.get("delta", "3"))))
    clr_level = int(spec.get("clearance_from_level", 4))
    eff_delta = delta if level >= clr_level else 0

    forbid_mix: list[set[str]] = []
    forbid_names: dict[str, set[str]] = defaultdict(set)
    unique_cap: int | None = None
    max_w_ratio: Fraction | None = None
    for rule in spec.get("extra_rules", []):
        rt = rule["type"]
        if rt == "FORBID_MIX_KINDS":
            forbid_mix.append(set(rule["kinds"]))
        elif rt == "TRUCK_FORBID_NAMES":
            forbid_names[rule["truck_type"]].update(rule["names"])
        elif rt == "UNIQUE_NAME":
            unique_cap = int(rule.get("max_per_truck", 1))
        elif rt == "MAX_TRUCK_WEIGHT_RATIO":
            r = Fraction(str(rule["max_ratio"]))
            max_w_ratio = r if max_w_ratio is None else min(max_w_ratio, r)

    states = []
    for tname in plan_names:
        ts = ttypes[tname]
        tr = constrained_ep.ChainTruck(
            ts, level=level, support_ratio=alpha, clearance=eff_delta, max_pressure=max_p
        )
        states.append({
            "spec": ts,
            "tr": tr,
            "kinds": set(),
            "name_counts": defaultdict(int),
            "weight": 0,
        })

    for it in sort_items(items, "volume_desc"):
        placed = False
        for st in states:
            tname = st["spec"].name
            if it["name"] in forbid_names.get(tname, set()):
                continue
            if unique_cap is not None and st["name_counts"][it["name"]] >= unique_cap:
                continue
            if max_w_ratio is not None:
                if Fraction(st["weight"] + it["weight"], int(st["spec"].cap_weight)) > max_w_ratio:
                    continue
            mix_bad = False
            for pair in forbid_mix:
                if it["kind"] in pair and any((k in pair and k != it["kind"]) for k in st["kinds"]):
                    mix_bad = True
                    break
            if mix_bad:
                continue
            if constrained_ep._ep_one(st["tr"], it, 1500):
                st["kinds"].add(it["kind"])
                st["name_counts"][it["name"]] += 1
                st["weight"] += int(it["weight"])
                placed = True
                break
        if not placed:
            return []
    return [{"truck_type": st["spec"].name, "boxes": st["tr"].boxes} for st in states if st["tr"].boxes]


def run_stage2_truck_repair(
    stage1_cand: dict[str, Any],
    stage1_report: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Route C2 Stage-2: freeze L4+extra_rule clean trucks; repack dirty trucks rule-aware."""
    from internal_solver_adapter import expand_spec_items, fleet_legacy_to_v2

    t0 = time.perf_counter()
    witnesses = stage1_report.get("violation_witness", [])
    has_global_viol = any(w.get("truck_id", 0) == 0 for w in witnesses)
    viol_tids = {w["truck_id"] for w in witnesses if w.get("truck_id", 0) > 0}
    fleet = stage1_cand.get("fleet", [])
    frozen = [] if has_global_viol else [tr for tr in fleet if tr["truck_id"] not in viol_tids]
    dirty = fleet if has_global_viol else [tr for tr in fleet if tr["truck_id"] in viol_tids]

    all_items = {it["serial"]: it for it in expand_spec_items(spec)}
    frozen_item_count = sum(len(tr.get("boxes", [])) for tr in frozen)
    freeze_ratio = (frozen_item_count / len(all_items)) if all_items else 0.0
    if frozen and dirty and freeze_ratio >= 0.40:
        dirty_serials = {b["serial"] for tr in dirty for b in tr["boxes"]}
        # Also include any missing serials
        seen_all = {b["serial"] for tr in fleet for b in tr["boxes"]}
        dirty_serials |= set(all_items.keys()) - seen_all
        repack_items = [all_items[s] for s in sorted(dirty_serials)]
        repair_kind = "partial_truck_freeze_rebuild"
    else:
        frozen = []
        repack_items = list(all_items.values())
        repair_kind = "full_rule_aware_rebuild"

    # Build candidate truck plans ordered by largest truck first (respecting TRUCK_FORBID_NAMES)
    truck_names = sorted(
        spec["trucks"].keys(),
        key=lambda n: -(spec["trucks"][n]["dims"][0] * spec["trucks"][n]["dims"][1] * spec["trucks"][n]["dims"][2]),
    )
    forbid_by_truck: dict[str, set[str]] = defaultdict(set)
    for rule in spec.get("extra_rules", []):
        if rule["type"] == "TRUCK_FORBID_NAMES":
            forbid_by_truck[rule["truck_type"]].update(rule["names"])

    repack_names = {it["name"] for it in repack_items}
    unrestricted = [n for n in truck_names if not (repack_names & forbid_by_truck.get(n, set()))]
    primary = unrestricted[0] if unrestricted else truck_names[0]
    secondary = truck_names[-1]

    candidate_plans: list[list[str]] = [
        [primary],
        [primary, primary],
        [primary, secondary],
        [primary, primary, primary],
        [primary, primary, secondary],
        [primary, primary, primary, primary],
    ]
    # Remove plans violating truck max_count against already-frozen trucks
    frozen_counts: dict[str, int] = defaultdict(int)
    for tr in frozen:
        frozen_counts[tr["truck_type"]] += 1

    repacked_leg = None
    used_plan: list[str] = []
    for plan in candidate_plans:
        over = False
        for tn in set(plan):
            mc = spec["trucks"][tn].get("max_count")
            if mc is not None and frozen_counts[tn] + plan.count(tn) > int(mc):
                over = True
                break
        if over:
            continue
        fl = _pack_rule_aware_subset(repack_items, spec, plan)
        if fl:
            repacked_leg = fl
            used_plan = plan
            break

    repair_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if not repacked_leg:
        return None, {
            "repair_kind": repair_kind,
            "frozen_trucks": len(frozen),
            "repacked_items": len(repack_items),
            "repair_ms": repair_ms,
            "succeeded": False,
        }

    rep_v2 = fleet_legacy_to_v2(repacked_leg, spec)["fleet"]
    merged = []
    for idx, tr in enumerate(copy.deepcopy(frozen) + rep_v2, 1):
        tr["truck_id"] = idx
        merged.append(tr)
    repaired_cand = {"v": 2, "coordinate_system": "internal", "fleet": merged}
    return repaired_cand, {
        "repair_kind": repair_kind,
        "frozen_trucks": len(frozen),
        "repacked_items": len(repack_items),
        "plan_used": used_plan,
        "repair_ms": repair_ms,
        "succeeded": True,
    }


def compute_pareto_frontier(verified_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute exact non-dominated `(N, C_exact)` Pareto frontier using `int` & `Fraction`."""
    valid = [r for r in verified_runs if r["verified"] and r["objectives"] is not None]
    if not valid:
        return []

    # Group identical exact (N, C_exact) points
    by_point: dict[tuple[int, Fraction], dict[str, Any]] = {}
    for r in valid:
        n_val = int(r["objectives"]["N"])
        c_val = Fraction(r["objectives"]["C_exact"])
        pt = (n_val, c_val)
        if pt not in by_point:
            by_point[pt] = {
                "N": n_val,
                "C_exact": str(c_val),
                "C_float": float(c_val),
                "truck_type_counts": r["objectives"]["truck_type_counts"],
                "solvers": [r["solver_id"]],
                "best_solve_ms": r["solve_wall_ms"],
                "candidate_sha256": r["candidate_sha256"],
                "profile": r.get("profile"),
            }
        else:
            if r["solver_id"] not in by_point[pt]["solvers"]:
                by_point[pt]["solvers"].append(r["solver_id"])
            if r["solve_wall_ms"] < by_point[pt]["best_solve_ms"]:
                by_point[pt]["best_solve_ms"] = r["solve_wall_ms"]

    # Non-dominated filtering: A dominates B iff N_A <= N_B and C_A <= C_B and strictly better on >=1
    pts = sorted(by_point.keys(), key=lambda x: (x[0], x[1]))
    frontier: list[dict[str, Any]] = []
    best_c_so_far: Fraction | None = None
    for n_val, c_val in pts:
        if best_c_so_far is None or c_val < best_c_so_far:
            frontier.append(by_point[(n_val, c_val)])
            best_c_so_far = c_val
    return frontier


def append_ledger(ledger_path: Path | None, row: dict[str, Any]) -> None:
    if ledger_path is None:
        return
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def execute_portfolio(
    registry_path: Path,
    spec_path: Path,
    *,
    mode: str = "routed_c1",
    budget_ms: int = 12000,
    top_k: int = 3,
    expected_spec_sha256: str = "",
    stage1_solver_override: str = "",
    work_dir: Path | None = None,
    ledger_path: Path | None = None,
    run_id: str = "portfolio-run",
    rule_id: str = "spec",
    emit_orx_signals: bool = True,
) -> dict[str, Any]:
    """End-to-end trusted portfolio execution with exact independent verification."""
    t_total0 = time.perf_counter()
    registry = load_and_validate_registry(registry_path)

    spec_bytes = spec_path.read_bytes()
    spec_sha = hashlib.sha256(spec_bytes).hexdigest()
    if expected_spec_sha256 and spec_sha != expected_spec_sha256:
        raise IntegrityError(
            f"TRUSTED_SPEC_TAMPERED: expected={expected_spec_sha256} actual={spec_sha}"
        )
    spec = json.loads(spec_bytes.decode("utf-8"))
    family = spec.get("problem_family", "3d_bpp")

    # Anti-cheat pre-flight: verify trusted verifier SHA-256 BEFORE any solver runs
    verifier_path, verifier_sha = verify_verifier_integrity(registry, family)

    plan = score_and_route_solvers(
        registry, spec, budget_ms=budget_ms, top_k=top_k, mode=mode
    )

    selected_manifests = plan["selected_manifests"]
    if mode == "hybrid_c2" and stage1_solver_override:
        match = [s for s in registry["solvers"] if s["solver_id"] == stage1_solver_override]
        if not match:
            raise ValueError(f"Unknown --stage1-solver: {stage1_solver_override}")
        selected_manifests = match

    # Anti-cheat atomic pre-flight: verify SHA-256 of EVERY selected solver BEFORE launching any process
    for sm in selected_manifests:
        verify_solver_integrity(sm)

    tmp_ctx = None
    if work_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="co-orx-router-")
        out_dir = Path(tmp_ctx.name)
    else:
        out_dir = work_dir
        out_dir.mkdir(parents=True, exist_ok=True)

    runs: list[dict[str, Any]] = []
    try:
        for idx, sm in enumerate(selected_manifests, 1):
            elapsed_ms = (time.perf_counter() - t_total0) * 1000.0
            remaining_ms = budget_ms - elapsed_ms
            if mode != "blind_all" and remaining_ms < 400 and len(runs) > 0:
                runs.append({
                    "solver_id": sm["solver_id"],
                    "skipped_budget": True,
                    "verified": False,
                    "violation_count": None,
                    "objectives": None,
                    "solve_wall_ms": 0.0,
                    "verify_wall_ms": 0.0,
                    "candidate_sha256": None,
                })
                continue

            if mode == "blind_all":
                per_solver_sec = sm["resources"]["default_timeout_ms"] / 1000.0
            else:
                share_ms = max(1500.0, remaining_ms / max(1, len(selected_manifests) - idx + 1))
                per_solver_sec = min(sm["resources"]["default_timeout_ms"], share_ms) / 1000.0

            cand_path = out_dir / f"{run_id}_{sm['solver_id']}.candidate.json"
            s_start = now_ms()
            ok_run, solve_ms, rc, stderr_tail = run_solver_subprocess(
                sm, spec_path, cand_path, per_solver_sec
            )
            s_end = now_ms()

            append_ledger(ledger_path, {
                "run_id": run_id,
                "strategy": mode,
                "rule_id": rule_id,
                "phase": "solve",
                "solver_id": sm["solver_id"],
                "start_ms": s_start,
                "end_ms": s_end,
                "wall_ms": round(solve_ms, 2),
                "status": "ok" if ok_run else "fail",
                "verified": None,
            })

            if not ok_run:
                runs.append({
                    "solver_id": sm["solver_id"],
                    "returncode": rc,
                    "stderr_tail": stderr_tail,
                    "verified": False,
                    "violation_count": None,
                    "summary_by_rule": {},
                    "objectives": None,
                    "solve_wall_ms": round(solve_ms, 2),
                    "verify_wall_ms": 0.0,
                    "candidate_sha256": None,
                })
                continue

            v_start = now_ms()
            ok_ver, report, verify_ms = invoke_external_verifier(
                verifier_path, spec_path, cand_path, spec_sha
            )
            v_end = now_ms()
            cand_sha = sha256_file(cand_path)

            append_ledger(ledger_path, {
                "run_id": run_id,
                "strategy": mode,
                "rule_id": rule_id,
                "phase": "verify",
                "solver_id": sm["solver_id"],
                "start_ms": v_start,
                "end_ms": v_end,
                "wall_ms": round(verify_ms, 2),
                "status": "ok" if ok_ver else "rejected",
                "verified": ok_ver,
                "n_trucks": report["objectives"]["N"] if ok_ver and report.get("objectives") else None,
                "fleet_cost": report["objectives"]["C_float"] if ok_ver and report.get("objectives") else None,
                "violation_count": report.get("violation_count", 0),
            })

            run_rec = {
                "solver_id": sm["solver_id"],
                "returncode": rc,
                "verified": ok_ver,
                "violation_count": report.get("violation_count", 0),
                "summary_by_rule": report.get("summary_by_rule", {}),
                "objectives": report.get("objectives") if ok_ver else None,
                "profile": report.get("profile"),
                "solve_wall_ms": round(solve_ms, 2),
                "verify_wall_ms": round(verify_ms, 2),
                "candidate_sha256": cand_sha,
            }
            runs.append(run_rec)

            # Route C2 Stage-2: witness-guided truck-level freeze & L4/rule-aware repair
            if mode == "hybrid_c2" and not ok_ver:
                stage1_cand = json.loads(cand_path.read_text(encoding="utf-8"))
                r_start = now_ms()
                repaired_cand, rep_meta = run_stage2_truck_repair(stage1_cand, report, spec)
                r_end = now_ms()
                append_ledger(ledger_path, {
                    "run_id": run_id,
                    "strategy": mode,
                    "rule_id": rule_id,
                    "phase": "stage2_repair",
                    "solver_id": f"{sm['solver_id']}+truck_repair",
                    "start_ms": r_start,
                    "end_ms": r_end,
                    "wall_ms": rep_meta["repair_ms"],
                    "status": "ok" if repaired_cand is not None else "fail",
                    "verified": None,
                })
                if repaired_cand is not None:
                    rep_path = out_dir / f"{run_id}_{sm['solver_id']}_repaired.candidate.json"
                    rep_path.write_text(
                        json.dumps(repaired_cand, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    rv_start = now_ms()
                    ok_rep, rep_report, rep_verify_ms = invoke_external_verifier(
                        verifier_path, spec_path, rep_path, spec_sha
                    )
                    rv_end = now_ms()
                    append_ledger(ledger_path, {
                        "run_id": run_id,
                        "strategy": mode,
                        "rule_id": rule_id,
                        "phase": "verify",
                        "solver_id": f"{sm['solver_id']}+truck_repair",
                        "start_ms": rv_start,
                        "end_ms": rv_end,
                        "wall_ms": round(rep_verify_ms, 2),
                        "status": "ok" if ok_rep else "rejected",
                        "verified": ok_rep,
                        "n_trucks": rep_report["objectives"]["N"] if ok_rep and rep_report.get("objectives") else None,
                        "fleet_cost": rep_report["objectives"]["C_float"] if ok_rep and rep_report.get("objectives") else None,
                        "violation_count": rep_report.get("violation_count", 0),
                    })
                    runs.append({
                        "solver_id": f"{sm['solver_id']}+stage2_truck_repair",
                        "stage2_meta": rep_meta,
                        "verified": ok_rep,
                        "violation_count": rep_report.get("violation_count", 0),
                        "summary_by_rule": rep_report.get("summary_by_rule", {}),
                        "objectives": rep_report.get("objectives") if ok_rep else None,
                        "profile": rep_report.get("profile"),
                        "solve_wall_ms": round(solve_ms + rep_meta["repair_ms"], 2),
                        "verify_wall_ms": round(verify_ms + rep_verify_ms, 2),
                        "candidate_sha256": sha256_file(rep_path),
                    })
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    frontier = compute_pareto_frontier(runs)
    total_wall_ms = round((time.perf_counter() - t_total0) * 1000.0, 2)

    best_n = min((p["N"] for p in frontier), default=None)
    best_c = min((p["C_float"] for p in frontier), default=None)

    result = {
        "schema": "co-orx-portfolio-result-v1",
        "run_id": run_id,
        "rule_id": rule_id,
        "mode": mode,
        "budget_ms": budget_ms,
        "spec_sha256": spec_sha,
        "verifier_sha256": verifier_sha,
        "routing": {k: v for k, v in plan.items() if k != "selected_manifests"},
        "runs": runs,
        "pareto_frontier": frontier,
        "summary": {
            "solvers_considered": len(plan["decisions"]),
            "solvers_executed": len([r for r in runs if not r.get("skipped_budget")]),
            "solvers_verified": len([r for r in runs if r["verified"]]),
            "pareto_points": len(frontier),
            "best_N": best_n,
            "best_C": best_c,
            "total_wall_ms": total_wall_ms,
        },
    }

    if emit_orx_signals:
        sig = {
            "step": 1,
            "m": {
                "verified": 1 if frontier else 0,
                "pareto_points": len(frontier),
                "truck_count": best_n,
                "fleet_cost": best_c,
                "solvers_executed": result["summary"]["solvers_executed"],
                "total_wall_ms": round(total_wall_ms),
            },
        }
        print(f"::orx:: {json.dumps(sig, separators=(',', ':'))}")

    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="CO-ORX Multi-Solver Capability Portfolio Router (C1 & C2)")
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--spec", required=True, type=Path)
    ap.add_argument("--mode", choices=["routed_c1", "blind_all", "hybrid_c2"], default="routed_c1")
    ap.add_argument("--budget-ms", type=int, default=12000)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--expected-spec-sha256", default="")
    ap.add_argument("--stage1-solver", default="")
    ap.add_argument("--work-dir", type=Path, default=None)
    ap.add_argument("--ledger", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--run-id", default="portfolio-run")
    ap.add_argument("--rule-id", default="spec")
    ap.add_argument("--plan-only", action="store_true", help="Only print capability routing plan without running solvers")
    ap.add_argument("--no-orx-signals", action="store_true")
    args = ap.parse_args()

    if args.plan_only:
        reg = load_and_validate_registry(args.registry)
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
        plan = score_and_route_solvers(
            reg, spec, budget_ms=args.budget_ms, top_k=args.top_k, mode=args.mode
        )
        print(json.dumps({k: v for k, v in plan.items() if k != "selected_manifests"}, ensure_ascii=False, indent=2))
        return 0

    res = execute_portfolio(
        args.registry,
        args.spec,
        mode=args.mode,
        budget_ms=args.budget_ms,
        top_k=args.top_k,
        expected_spec_sha256=args.expected_spec_sha256,
        stage1_solver_override=args.stage1_solver,
        work_dir=args.work_dir,
        ledger_path=args.ledger,
        run_id=args.run_id,
        rule_id=args.rule_id,
        emit_orx_signals=not args.no_orx_signals,
    )
    txt = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(txt + "\n", encoding="utf-8")
    print(txt)
    return 0 if res["pareto_frontier"] or res["routing"]["capability_gap"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
