---
name: orx-lean
description: Cross-source Lean 4 + Mathlib4 Palomar dual-layer verification gate (`orx lean compare`) inside split-RO bwrap with SHA-256 Challenge locking, kernel axiom/type auditing, and ::orx:: metric reporting.
---

# `orx lean` — Cross-Source Lean 4 Verification Gate

Use **`orx lean compare`** as the primary trusted formal verification gate for agent-authored proofs. It separates immutable problem statements (`Challenge.lean`) from agent proofs (`Solution.lean`), runs both `AuditDriver` and Lean kernel `KernelAudit` (`Lean.importModules` + `addDeclCore` + `collectAxioms`) inside a split read-only `bwrap` sandbox against a shared Mathlib4 `.olean` base without copying `.lake/` into Git.

## Primary Trusted Gate (`orx lean compare`)

```bash
orx lean compare \
  --challenge path/to/Challenge.lean \
  --challenge-sha256 <hex> \
  --solution path/to/Solution.lean \
  --claim ChallengeClaim=SolutionProof \
  --base ~/co-lean-env/mathlib_verify \
  --dep path/to/BoxpackParametric.lean \
  --dep-cache-dir /tmp/co-orx-dep-cache \
  --ledger cost_ledger.jsonl --step 1
```

## Fast Local Dev Iteration Only (`orx lean check`)

`orx lean check` compiles a single `.lean` file and inspects `#print axioms` text output for quick syntax/tactic feedback during drafting. **Do not use `orx lean check` as an adversarial anti-cheat gate**—text-only `#print axioms` output can be spoofed by macro hijacking, whereas `orx lean compare` audits types and axioms directly via the Lean kernel (`KernelAudit`).

## Guardrails Enforced Automatically
1. **Kernel Read-Only Isolation**: Runs `lean` inside `bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --bind <workdir> /tmp/work`. Any write to the shared Mathlib4 cache fails with `EROFS`.
2. **Import Speed**: Prefer targeted imports (e.g., `import Mathlib.Tactic.Linarith`, ~0.5s) over umbrella `import Mathlib.Tactic` (~10s), and pass `--dep-cache-dir` for atomic SHA-256 dependency `.olean` caching.
3. **Zero-Sorry, Exact Type & Axiom Gate**: Every mapped claim must match the exact `Challenge.lean` type in the Lean kernel and depend only on `{propext, Classical.choice, Quot.sound}`. Any `sorryAx`, custom axiom, macro hijack, or statement weakening fails with non-zero exit and `lean_verified: 0`.
4. **Signal Folding**: Emits `::orx:: {"step": ...}` scalars (`lean_verified`, `lean_kernel_ok`, `lean_theorems`, `lean_violations`, `lean_wall_ms`, `lean_bwrap`) consumed automatically by `orx exp run`.
