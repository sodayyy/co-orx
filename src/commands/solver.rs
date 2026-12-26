//! `orx solver` — Cross-source solver verification & trusted host execution gate.
//!
//! Enforces anti-cheat separation:
//! - Never trusts solver-reported objective values.
//! - Verifies SHA-256 of immutable `spec.json` and external `exact_verifier.py`
//!   (from a trusted registry outside the experiment worktree in `run` mode).
//! - Appends structured phase events to an external `cost_ledger.jsonl`.
//! - Writes optional Hexagon-style `provenance.json`.
//! - Emits `::orx::` scalar signal lines for `orx-signals` folding (omitting
//!   objective scalars via `null` when `verified == 0` so unverified runs never
//!   pollute leaderboards).

use std::collections::BTreeMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::error::{anyhow, Result};

#[derive(Debug, Deserialize)]
struct TrustedTaskEntry {
    spec_path: PathBuf,
    spec_sha256: String,
    verifier_path: PathBuf,
    verifier_sha256: String,
    #[serde(default)]
    rule_id: Option<String>,
}

#[derive(Debug, Deserialize)]
struct TrustedRegistry {
    tasks: BTreeMap<String, TrustedTaskEntry>,
}

fn sha256_file(path: &Path) -> Result<String> {
    let bytes = fs::read(path).map_err(|e| anyhow!("read {}: {e}", path.display()))?;
    let mut h = Sha256::new();
    h.update(&bytes);
    Ok(format!("{:x}", h.finalize()))
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

fn append_ledger(ledger: &Path, row: &Value) -> Result<()> {
    if let Some(parent) = ledger.parent() {
        fs::create_dir_all(parent)?;
    }
    let mut f = OpenOptions::new().create(true).append(true).open(ledger)?;
    writeln!(f, "{row}")?;
    Ok(())
}

fn invoke_verifier(
    verifier_path: &Path,
    spec_path: &Path,
    candidate_path: &Path,
    expected_spec_sha: Option<&str>,
) -> Result<(bool, Value, u64)> {
    let t0 = Instant::now();
    let mut cmd = Command::new("python3");
    cmd.arg(verifier_path)
        .arg("--spec")
        .arg(spec_path)
        .arg("--candidate")
        .arg(candidate_path);
    if let Some(sha) = expected_spec_sha {
        cmd.arg("--expected-spec-sha256").arg(sha);
    }
    let out = cmd
        .output()
        .map_err(|e| anyhow!("failed to spawn verifier {}: {e}", verifier_path.display()))?;
    let wall_ms = t0.elapsed().as_millis() as u64;

    let stdout_s = String::from_utf8_lossy(&out.stdout);
    let parsed: Value = serde_json::from_str(&stdout_s).map_err(|e| {
        anyhow!(
            "verifier returned non-JSON (exit={:?}): {e}\nstdout={}\nstderr={}",
            out.status.code(),
            stdout_s.trim(),
            String::from_utf8_lossy(&out.stderr).trim()
        )
    })?;
    let ok = out.status.success() && parsed.get("ok").and_then(Value::as_bool) == Some(true);
    Ok((ok, parsed, wall_ms))
}

pub async fn run(args: crate::SolverArgs) -> Result<()> {
    match args.command {
        crate::SolverCommand::Verify(v) => run_verify(v),
        crate::SolverCommand::Run(r) => run_trusted_task(r),
    }
}

fn run_verify(args: crate::SolverVerifyArgs) -> Result<()> {
    if let Some(exp_v_sha) = &args.expected_verifier_sha256 {
        let actual_v_sha = sha256_file(&args.verifier)?;
        if &actual_v_sha != exp_v_sha {
            return Err(anyhow!(
                "verifier_sha256_mismatch: expected={exp_v_sha} actual={actual_v_sha}"
            ));
        }
    }
    let start_epoch = now_ms();
    let (ok, report, verify_ms) = invoke_verifier(
        &args.verifier,
        &args.spec,
        &args.candidate,
        args.expected_spec_sha256.as_deref(),
    )?;
    let end_epoch = now_ms();

    emit_results(
        ok,
        &report,
        0,
        verify_ms,
        start_epoch,
        end_epoch,
        args.step,
        &args.run_id,
        &args.strategy,
        &args.rule_id,
        &args.solver_id,
        args.ledger.as_deref(),
        args.provenance_out.as_deref(),
        args.json,
        &args.verifier,
        &args.spec,
        &args.candidate,
    )
}

fn run_trusted_task(args: crate::SolverRunArgs) -> Result<()> {
    let reg_text = fs::read_to_string(&args.registry)
        .map_err(|e| anyhow!("read registry {}: {e}", args.registry.display()))?;
    let registry: TrustedRegistry = serde_json::from_str(&reg_text)
        .map_err(|e| anyhow!("parse registry {}: {e}", args.registry.display()))?;
    let entry = registry
        .tasks
        .get(&args.task)
        .ok_or_else(|| anyhow!("unknown task_id {:?} in trusted registry", args.task))?;

    // Anti-cheat: verify SHA-256 of immutable verifier AND spec BEFORE running solver
    let actual_v_sha = sha256_file(&entry.verifier_path)?;
    if actual_v_sha != entry.verifier_sha256 {
        return Err(anyhow!(
            "TRUSTED_VERIFIER_TAMPERED: expected={} actual={}",
            entry.verifier_sha256,
            actual_v_sha
        ));
    }
    let actual_s_sha = sha256_file(&entry.spec_path)?;
    if actual_s_sha != entry.spec_sha256 {
        return Err(anyhow!(
            "TRUSTED_SPEC_TAMPERED: expected={} actual={}",
            entry.spec_sha256,
            actual_s_sha
        ));
    }

    let rule_id = args
        .rule_id
        .clone()
        .or_else(|| entry.rule_id.clone())
        .unwrap_or_else(|| args.task.clone());

    let cand_out = args.candidate_out.clone().unwrap_or_else(|| {
        std::env::temp_dir().join(format!(
            "co-orx-cand-{}-{}.json",
            std::process::id(),
            now_ms()
        ))
    });
    if let Some(parent) = cand_out.parent() {
        fs::create_dir_all(parent)?;
    }

    // Run external/internal solver command via sh -c with trusted paths in env
    let solve_start = now_ms();
    let t_solve = Instant::now();
    let solver_out = Command::new("bash")
        .arg("-lc")
        .arg(&args.solver_cmd)
        .env("CO_ORX_SPEC", &entry.spec_path)
        .env("CO_ORX_CANDIDATE_OUT", &cand_out)
        .env("CO_ORX_TASK_ID", &args.task)
        .output()
        .map_err(|e| anyhow!("failed to spawn solver_cmd: {e}"))?;
    let solve_ms = t_solve.elapsed().as_millis() as u64;
    let solve_end = now_ms();

    if let Some(ledger) = &args.ledger {
        append_ledger(
            ledger,
            &serde_json::json!({
                "run_id": args.run_id,
                "strategy": args.strategy,
                "rule_id": rule_id,
                "phase": "solve",
                "solver_id": args.solver_id,
                "start_ms": solve_start,
                "end_ms": solve_end,
                "wall_ms": solve_ms,
                "tokens_in": 0,
                "tokens_out": 0,
                "cost_usd_micro": 0,
                "status": if solver_out.status.success() { "ok" } else { "fail" },
                "verified": Value::Null
            }),
        )?;
    }

    if !solver_out.status.success() {
        return Err(anyhow!(
            "solver_cmd failed (exit={:?}): {}",
            solver_out.status.code(),
            String::from_utf8_lossy(&solver_out.stderr).trim()
        ));
    }
    if !cand_out.exists() {
        return Err(anyhow!(
            "solver_cmd succeeded but did not produce candidate at {}",
            cand_out.display()
        ));
    }

    let verify_start = now_ms();
    let (ok, report, verify_ms) = invoke_verifier(
        &entry.verifier_path,
        &entry.spec_path,
        &cand_out,
        Some(&entry.spec_sha256),
    )?;
    let verify_end = now_ms();

    emit_results(
        ok,
        &report,
        solve_ms,
        verify_ms,
        verify_start,
        verify_end,
        args.step,
        &args.run_id,
        &args.strategy,
        &rule_id,
        &args.solver_id,
        args.ledger.as_deref(),
        args.provenance_out.as_deref(),
        args.json,
        &entry.verifier_path,
        &entry.spec_path,
        &cand_out,
    )
}

#[allow(clippy::too_many_arguments)]
fn emit_results(
    ok: bool,
    report: &Value,
    solve_ms: u64,
    verify_ms: u64,
    verify_start: u128,
    verify_end: u128,
    step: u64,
    run_id: &str,
    strategy: &str,
    rule_id: &str,
    solver_id: &str,
    ledger: Option<&Path>,
    provenance_out: Option<&Path>,
    json_out: bool,
    verifier_path: &Path,
    spec_path: &Path,
    candidate_path: &Path,
) -> Result<()> {
    let violations = report
        .get("violation_count")
        .and_then(Value::as_u64)
        .unwrap_or(if ok { 0 } else { 1 });
    let truck_count = if ok {
        report
            .get("objectives")
            .and_then(|o| o.get("N"))
            .cloned()
            .unwrap_or(Value::Null)
    } else {
        Value::Null
    };
    let fleet_cost = if ok {
        report
            .get("objectives")
            .and_then(|o| o.get("C_float"))
            .cloned()
            .unwrap_or(Value::Null)
    } else {
        Value::Null
    };

    if let Some(ledger_path) = ledger {
        append_ledger(
            ledger_path,
            &serde_json::json!({
                "run_id": run_id,
                "strategy": strategy,
                "rule_id": rule_id,
                "phase": "verify",
                "solver_id": solver_id,
                "start_ms": verify_start,
                "end_ms": verify_end,
                "wall_ms": verify_ms,
                "tokens_in": 0,
                "tokens_out": 0,
                "cost_usd_micro": 0,
                "status": if ok { "ok" } else { "rejected" },
                "verified": ok,
                "n_trucks": truck_count,
                "fleet_cost": fleet_cost,
                "violation_count": violations
            }),
        )?;
    }

    if let Some(prov_path) = provenance_out {
        if let Some(parent) = prov_path.parent() {
            fs::create_dir_all(parent)?;
        }
        let prov = serde_json::json!({
            "schema": "co-orx-provenance-v1",
            "run_id": run_id,
            "strategy": strategy,
            "rule_id": rule_id,
            "solver_id": solver_id,
            "verified": ok,
            "hashes": {
                "verifier_sha256": sha256_file(verifier_path)?,
                "spec_sha256": sha256_file(spec_path)?,
                "candidate_sha256": sha256_file(candidate_path)?
            },
            "objectives": if ok { report.get("objectives").cloned().unwrap_or(Value::Null) } else { Value::Null },
            "profile": report.get("profile").cloned().unwrap_or(Value::Null),
            "ai_provenance": {
                "authorship_mode": "ai-assisted-with-independent-verifier",
                "human_verification_level": "exact-rational-verifier",
                "anc_artifacts": [
                    verifier_path.display().to_string(),
                    spec_path.display().to_string(),
                    candidate_path.display().to_string()
                ]
            }
        });
        fs::write(prov_path, serde_json::to_string_pretty(&prov)?)?;
    }

    // Standard ::orx:: scalar signal for orx-signals folding
    let signal = serde_json::json!({
        "step": step,
        "m": {
            "verified": if ok { 1 } else { 0 },
            "truck_count": truck_count,
            "fleet_cost": fleet_cost,
            "violation_count": violations,
            "solve_wall_ms": solve_ms,
            "verify_wall_ms": verify_ms,
            "total_wall_ms": solve_ms + verify_ms
        }
    });
    println!("::orx:: {signal}");

    if json_out {
        println!("{}", serde_json::to_string_pretty(report)?);
    } else if ok {
        println!(
            "SOLVER_VERIFIED solver={} N={} C={} solve_ms={} verify_ms={}",
            solver_id, truck_count, fleet_cost, solve_ms, verify_ms
        );
    } else {
        eprintln!(
            "SOLVER_REJECTED solver={} violations={} summary={}",
            solver_id,
            violations,
            report.get("summary_by_rule").unwrap_or(&Value::Null)
        );
    }

    if ok {
        Ok(())
    } else {
        Err(anyhow!("candidate rejected by independent verifier ({violations} violation(s))"))
    }
}
