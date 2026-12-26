---
name: orx-solver
description: Trusted host gate for combinatorial optimization solvers with SHA-256 locked immutable spec/verifier, exact rational L0-L4 verification, JSONL cost ledger, Hexagon provenance, and ::orx:: signals.
---

# `orx solver` — Trusted Solver Execution & Independent Verification Gate

Use `orx solver run` or `orx solver verify` to run internal or external combinatorial optimization solvers (e.g., `boxpack-harness`, `fontanf/packingsolver`) under an anti-cheat trust boundary.

## Usage

```bash
# Run solver via trusted external registry (checks spec_sha256 and verifier_sha256)
orx solver run \
  --registry /path/to/trusted_registry.json \
  --task boxpack_300_l4 \
  --solver-id constrained_ep \
  --solver-cmd "python3 adapter.py --spec \$CO_ORX_SPEC --out \$CO_ORX_CANDIDATE_OUT" \
  --ledger cost_ledger.jsonl \
  --provenance-out provenance.json \
  --step 1

# Verify an existing candidate JSON v2 directly
orx solver verify \
  --verifier /path/to/exact_verifier.py \
  --spec /path/to/spec.json \
  --candidate /path/to/candidate.json
```

## Anti-Cheat & Paper Alignment Guarantees
1. **No Self-Reported Scores**: Solver output must conform to Candidate JSON v2 (`serial, x, y, z, r` with paper Section 3.1.2 orientation numbering `1=XYZ..6=ZYX`). `N` and `C = sum(b_j u_j + c_j m_j)` are computed exclusively by the independent exact verifier after passing L0-L4 (`chain_area_v1`).
2. **Leaderboard Protection**: Unverified solutions emit `verified: 0` with `truck_count: null, fleet_cost: null` in `::orx::` signals so invalid runs never pollute experiment rankings.
3. **Total Cost Ledger**: Appends phase-level rows (`solve`, `verify`) to `cost_ledger.jsonl` for equal-budget 4-strategy comparison (`fixed`, `preset`, `cold`, `reuse`).
