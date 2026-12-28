# `co_orx_engine` — Deduplicated OR Sidecar Engine for `co-orx`

Pure Python standard-library Operations Research engine paired with the native Rust `orx` binary (`orx co-mcp`, `orx lean compare`, `orx solver`, `orx project init`) with **zero `orx.db` schema edits** and **zero `FROZEN.md` protocol edits**.

## Layout

| Path | Responsibility |
| :--- | :--- |
| `core/pareto.py` | Single source of truth for exact rational 2D `(N, C)` non-dominated Pareto filtering shared by router and continuous loop. |
| `verifier/exact_verifier.py` | Independent exact integer + `Fraction` L0–L4 verifier (`chain_area_v1`, parameterized `delta`, paper §3.1.2 `r=1..6`, structured `violation_witness`, exact `(N, C)`). |
| `repair/symmetry_repair.py` | Lean-certified zero-repack spatial symmetry repair operators (X-reflection & equal-footprint vertical column swaps for paper parameters `rho` and `kappa`). |
| `adapters/` | Portable solver adapters (`internal_solver_adapter.py`, `mixed_blocks_adapter.py`, `packingsolver_adapter.py`) reading `$CO_ORX_SPEC` and writing `$CO_ORX_CANDIDATE_OUT`. |
| `registry/` | Capability-matrix portfolio router (`portfolio_router.py` with C1→C2 escalation, `>=40%` freeze gate, `truck_id==0` guard), portable `solvers_registry.json` (`{ENGINE_ROOT}` / `{BOXPACK_DIR}` / `{PACKINGSOLVER_BUILD}` placeholders + SHA-256 locks), manifest schema & TOML example. |
| `engine/or_continuous_loop.py` | Budgeted continuous rule-adaptation loop (`RuleDiffAnalyzer`, `ExactParetoFrontier`, `BudgetTracker`, dual-layer `orx lean compare` gate, JSONL ledger, `::orx::` signal emitter). |
| `formal/` | Guarded Lean 4 certificate generator (`auto_cert_gen.py`) and Palomar Challenge/Solution theorems (`SideTheoremsChallenge.lean`, `SideTheorems.lean`, `SymmetryChallenge.lean`, `SymmetrySolution.lean`). |

## Canonical Host-Pinned Environment Contract

- `CO_ORX_ENGINE_ROOT`: path to `co_orx_engine/` (auto-detected from cwd/executable when omitted)
- `CO_ORX_BIN`: path to self-built `orx` binary
- `CO_ORX_BOXPACK_DIR`: path to local `boxpack-harness` checkout
- `CO_ORX_PACKINGSOLVER_BUILD`: path to C++ `fontanf/packingsolver/build`
- `CO_ORX_LOCK_VERIFIER=1`, `CO_ORX_VERIFIER`, `CO_ORX_VERIFIER_SHA256`
- `CO_ORX_LOCK_REGISTRY=1`, `CO_ORX_REGISTRY`, `CO_ORX_REGISTRY_SHA256`
- `CO_ORX_LOCK_LEAN_BASE=1`, `CO_ORX_LEAN_BASE`, `CO_ORX_DEP_CACHE_DIR`
- `CO_ORX_ARTIFACT_DIR`: mandatory write-path jail for output directories
- `CO_ORX_DEFAULT_LEDGER`: optional host-pinned JSONL ledger path
- `CO_ORX_MAX_TIMEOUT_SEC`: per-tool timeout cap (default `150`, max `600`)
