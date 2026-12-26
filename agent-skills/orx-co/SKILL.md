---
name: orx-co
description: Unified Combinatorial Optimization & Operations Research addon for Codex, Claude Code, Antigravity, Cursor, and OpenCode via stateless `orx co-mcp`, `orx lean compare`, `orx solver`, and `orx project init`.
---

# `orx-co` — Pluggable Operations Research Harness Kit

`co-orx` provides an anti-cheat, budget-aware Operations Research experiment kit that plugs into Codex, Claude Code, Antigravity, Cursor, and OpenCode without running the `orx up` web daemon.

## Stateless MCP Surface (`orx co-mcp`)
1. `co_verify_solution`: Independent exact rational L0-L4 verification (`objectives: null` on rejection).
2. `co_list_solvers`: Inspect declarative `co-solver.toml` / `solvers_registry.json` capability matrix.
3. `co_run_portfolio`: Capability-routed C1 (and C1->C2 escalation) solver execution + Pareto front.
4. `co_run_loop`: Budgeted continuous rule-adaptation loop (`Rule-Diff -> Lean cert -> tiered repair/rewrite`).
5. `co_lean_compare`: Palomar dual-layer Challenge/Solution gate (`AuditDriver || KernelAudit` inside split-RO `bwrap`).
6. `co_cost_summary`: Equal-budget total-overhead & non-dominated `(N, C)` Pareto aggregation.
7. `co_install_preview`: Dry-run MCP registration snippets for Codex / Claude / Antigravity / Cursor / OpenCode.

## CLI Parity
- `orx project init --name <name> --path <dir> --run-command "<cmd>"` (headless bootstrap)
- `orx lean compare --challenge <C.lean> --solution <S.lean> --claim Claim=Proof`
- `orx solver verify|run ...`
