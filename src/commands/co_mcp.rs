//! `orx co-mcp` — Standalone stateless stdio MCP server for Combinatorial Optimization / OR.
//!
//! Zero dependency on `orx up` web daemon or `orx.db` lifecycle lock.
//! Mirrors `alphaxiv_mcp.rs` newline-delimited JSON-RPC 2.0 over stdio so Codex (0.172+),
//! Claude Code, Antigravity, Cursor, and OpenCode can plug directly into `co-orx`.
//!
//! Security contract (host-pinned env vars):
//!   - `CO_ORX_LOCK_VERIFIER=1` + `CO_ORX_VERIFIER` + `CO_ORX_VERIFIER_SHA256`
//!   - `CO_ORX_LOCK_REGISTRY=1` + `CO_ORX_REGISTRY` + `CO_ORX_REGISTRY_SHA256`
//!   - `CO_ORX_LOCK_LEAN_BASE=1` + `CO_ORX_LEAN_BASE` + `CO_ORX_REQUIRE_BWRAP=1`
//!   - `CO_ORX_ARTIFACT_DIR`: mandatory write-path jail for write outputs
//!   - `CO_ORX_MAX_TIMEOUT_SEC`: upper bound on child execution time (default 150s)
//!   - `CO_ORX_SIDE_ROOT`: sidecar Python tools root (default auto-detected from exe/env)

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::Command;

use crate::error::Result;

const PROTOCOL_VERSION: &str = "2024-11-05";

const INSTRUCTIONS: &str = "co-orx Combinatorial Optimization & Formal Verification MCP server. \
Never trust solver-reported scores; always judge solutions via co_verify_solution / co_run_portfolio \
and verify formal bounds via co_lean_compare (split-RO bwrap + KernelAudit).";

#[derive(Clone, Debug)]
struct HostPolicy {
    orx_bin: PathBuf,
    engine_root: PathBuf,
    lock_verifier: bool,
    verifier: PathBuf,
    verifier_sha256: Option<String>,
    lock_registry: bool,
    registry: PathBuf,
    registry_sha256: Option<String>,
    lock_lean_base: bool,
    lean_base: PathBuf,
    dep_cache_dir: Option<PathBuf>,
    artifact_dir: Option<PathBuf>,
    default_ledger: Option<PathBuf>,
    max_timeout_sec: u64,
}

fn discover_engine_root(home: Option<&str>) -> PathBuf {
    if let Ok(cwd) = std::env::current_dir() {
        let local = cwd.join("co_orx_engine");
        if local.is_dir() {
            return local;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors().skip(1).take(4) {
            let cand = anc.join("co_orx_engine");
            if cand.is_dir() {
                return cand;
            }
        }
    }
    if let Some(h) = home {
        let repo_default = PathBuf::from(h).join("co-orx/co_orx_engine");
        if repo_default.is_dir() {
            return repo_default;
        }
    }
    PathBuf::from("co_orx_engine")
}

impl HostPolicy {
    fn from_env() -> Self {
        let env_flag = |k: &str| {
            matches!(
                std::env::var(k).ok().as_deref(),
                Some("1" | "true" | "TRUE" | "yes")
            )
        };
        let env_opt = |k: &str| {
            std::env::var(k)
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
        };
        let home = env_opt("HOME");
        let orx_bin = env_opt("CO_ORX_BIN")
            .map(PathBuf::from)
            .or_else(|| std::env::current_exe().ok())
            .unwrap_or_else(|| PathBuf::from("orx"));
        let engine_root = env_opt("CO_ORX_ENGINE_ROOT")
            .map(PathBuf::from)
            .unwrap_or_else(|| discover_engine_root(home.as_deref()));
        let verifier = env_opt("CO_ORX_VERIFIER")
            .map(PathBuf::from)
            .unwrap_or_else(|| engine_root.join("verifier/exact_verifier.py"));
        let registry = env_opt("CO_ORX_REGISTRY")
            .map(PathBuf::from)
            .unwrap_or_else(|| engine_root.join("registry/solvers_registry.json"));
        let lean_base = env_opt("CO_ORX_LEAN_BASE")
            .map(PathBuf::from)
            .unwrap_or_else(|| match &home {
                Some(h) => PathBuf::from(h).join("co-lean-env/mathlib_verify"),
                None => PathBuf::from("co-lean-env/mathlib_verify"),
            });
        let max_timeout_sec = env_opt("CO_ORX_MAX_TIMEOUT_SEC")
            .and_then(|s| s.parse::<u64>().ok())
            .unwrap_or(150)
            .clamp(5, 600);

        Self {
            orx_bin,
            engine_root,
            lock_verifier: env_flag("CO_ORX_LOCK_VERIFIER"),
            verifier,
            verifier_sha256: env_opt("CO_ORX_VERIFIER_SHA256"),
            lock_registry: env_flag("CO_ORX_LOCK_REGISTRY"),
            registry,
            registry_sha256: env_opt("CO_ORX_REGISTRY_SHA256"),
            lock_lean_base: env_flag("CO_ORX_LOCK_LEAN_BASE"),
            lean_base,
            dep_cache_dir: env_opt("CO_ORX_DEP_CACHE_DIR").map(PathBuf::from),
            artifact_dir: env_opt("CO_ORX_ARTIFACT_DIR").map(PathBuf::from),
            default_ledger: env_opt("CO_ORX_DEFAULT_LEDGER").map(PathBuf::from),
            max_timeout_sec,
        }
    }

    fn effective_path_env(&self) -> String {
        let mut parts = Vec::new();
        if let Ok(home) = std::env::var("HOME") {
            let elan_bin = PathBuf::from(&home).join(".elan/bin");
            if elan_bin.is_dir() {
                parts.push(elan_bin.to_string_lossy().to_string());
            }
        }
        if let Ok(existing) = std::env::var("PATH") {
            parts.push(existing);
        }
        parts.join(":")
    }
}

fn sha256_file(path: &Path) -> std::result::Result<String, String> {
    let bytes = fs::read(path).map_err(|e| format!("read {}: {e}", path.display()))?;
    let mut h = Sha256::new();
    h.update(&bytes);
    Ok(format!("{:x}", h.finalize()))
}

fn reject_unknown_keys(args: &Value, allowed: &[&str]) -> std::result::Result<(), String> {
    let Some(map) = args.as_object() else {
        return Err("arguments must be a JSON object".to_string());
    };
    for key in map.keys() {
        if !allowed.contains(&key.as_str()) {
            return Err(format!("unknown argument `{key}` (additionalProperties: false)"));
        }
    }
    Ok(())
}

fn check_write_jail(policy: &HostPolicy, target: &Path) -> std::result::Result<PathBuf, String> {
    let Some(jail) = &policy.artifact_dir else {
        return Err("write output path forbidden unless CO_ORX_ARTIFACT_DIR is set by host".to_string());
    };
    let jail_canon = fs::canonicalize(jail)
        .map_err(|e| format!("invalid CO_ORX_ARTIFACT_DIR {}: {e}", jail.display()))?;
    // Reject `..` components explicitly before resolving non-existent leaf
    for comp in target.components() {
        if matches!(comp, std::path::Component::ParentDir) {
            return Err(format!("path traversal `..` rejected: {}", target.display()));
        }
    }
    let resolved = if target.is_absolute() {
        target.to_path_buf()
    } else {
        jail_canon.join(target)
    };
    // Canonicalize nearest existing ancestor to defeat symlink escapes
    let mut probe = resolved.as_path();
    let mut tail = Vec::new();
    while !probe.exists() {
        if let Some(name) = probe.file_name() {
            tail.push(name.to_os_string());
        }
        probe = probe
            .parent()
            .ok_or_else(|| format!("cannot resolve parent of {}", target.display()))?;
    }
    let mut final_path =
        fs::canonicalize(probe).map_err(|e| format!("canonicalize {}: {e}", probe.display()))?;
    for part in tail.into_iter().rev() {
        final_path.push(part);
    }
    if !final_path.starts_with(&jail_canon) {
        return Err(format!(
            "write path {} escapes CO_ORX_ARTIFACT_DIR {}",
            final_path.display(),
            jail_canon.display()
        ));
    }
    Ok(final_path)
}

async fn run_child_with_timeout(
    mut cmd: Command,
    timeout_sec: u64,
) -> std::result::Result<(i32, String, String, u64), String> {
    #[cfg(unix)]
    cmd.process_group(0);

    cmd.kill_on_drop(true)
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());

    let t0 = Instant::now();
    let child = cmd.spawn().map_err(|e| format!("spawn failed: {e}"))?;
    let pid = child.id();

    let res = tokio::time::timeout(Duration::from_secs(timeout_sec), child.wait_with_output()).await;
    let wall_ms = t0.elapsed().as_millis() as u64;
    match res {
        Ok(Ok(out)) => Ok((
            out.status.code().unwrap_or(-1),
            String::from_utf8_lossy(&out.stdout).to_string(),
            String::from_utf8_lossy(&out.stderr).to_string(),
            wall_ms,
        )),
        Ok(Err(e)) => Err(format!("wait failed: {e}")),
        Err(_) => {
            #[cfg(unix)]
            if let Some(p) = pid {
                unsafe {
                    libc::kill(-(p as i32), libc::SIGKILL);
                }
            }
            Err(format!("command timed out after {timeout_sec}s (process group killed)"))
        }
    }
}

fn tool_definitions() -> Value {
    json!([
        {
            "name": "co_verify_solution",
            "description": "Independently verify a Candidate JSON v2 solution against a spec using exact rational arithmetic (zero self-reported scores).",
            "annotations": {"readOnlyHint": true, "idempotentHint": true},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "required": ["spec_path", "candidate_path"],
                "properties": {
                    "spec_path": {"type": "string"},
                    "candidate_path": {"type": "string"},
                    "expected_spec_sha256": {"type": "string"},
                    "verifier_path": {"type": "string"}
                }
            }
        },
        {
            "name": "co_list_solvers",
            "description": "Inspect the declarative OR solver plugin registry and compute a capability-matrix routing plan for a spec without executing solvers.",
            "annotations": {"readOnlyHint": true, "idempotentHint": true},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "properties": {
                    "spec_path": {"type": "string"},
                    "registry_path": {"type": "string"},
                    "mode": {"type": "string", "enum": ["routed_c1", "hybrid_c2", "blind_all"]}
                }
            }
        },
        {
            "name": "co_run_portfolio",
            "description": "Run capability-routed OR solver portfolio (C1 or C1->C2 escalation) under a time budget and return exact verified Pareto frontier.",
            "annotations": {"readOnlyHint": false},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "required": ["spec_path"],
                "properties": {
                    "spec_path": {"type": "string"},
                    "registry_path": {"type": "string"},
                    "mode": {"type": "string", "enum": ["routed_c1", "hybrid_c2", "blind_all"]},
                    "budget_s": {"type": "number"},
                    "out_dir": {"type": "string"}
                }
            }
        },
        {
            "name": "co_run_loop",
            "description": "Run budgeted OR continuous rule-adaptation loop (Rule-Diff -> Lean cert -> tiered repair/rewrite -> exact Pareto + ::orx:: signals).",
            "annotations": {"readOnlyHint": false},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "properties": {
                    "mode": {"type": "string", "enum": ["continuous", "compare", "all"]},
                    "budget_s": {"type": "number"},
                    "compare_budget_s": {"type": "number"},
                    "skip_lean": {"type": "boolean"},
                    "out_dir": {"type": "string"}
                }
            }
        },
        {
            "name": "co_lean_compare",
            "description": "Run Palomar dual-layer Challenge/Solution formal verification (AuditDriver || KernelAudit inside split-RO bwrap) blocking statement weakening, sorry, custom axioms, and macro hijacks.",
            "annotations": {"readOnlyHint": true, "idempotentHint": true},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "required": ["challenge_path", "solution_path", "claims"],
                "properties": {
                    "challenge_path": {"type": "string"},
                    "challenge_sha256": {"type": "string"},
                    "solution_path": {"type": "string"},
                    "claims": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of `ChallengeClaim=SolutionProof` pairs"
                    },
                    "deps": {"type": "array", "items": {"type": "string"}},
                    "base": {"type": "string"}
                }
            }
        },
        {
            "name": "co_cost_summary",
            "description": "Aggregate one or more cost_ledger.jsonl files into total-overhead metrics and non-dominated (N, C) Pareto frontier.",
            "annotations": {"readOnlyHint": true, "idempotentHint": true},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "required": ["ledger_paths"],
                "properties": {
                    "ledger_paths": {"type": "array", "items": {"type": "string"}}
                }
            }
        },
        {
            "name": "co_install_preview",
            "description": "Dry-run preview of ready-to-paste MCP registration snippets for Codex, Claude Code, Antigravity, Cursor, and OpenCode.",
            "annotations": {"readOnlyHint": true, "idempotentHint": true},
            "inputSchema": {
                "type": "object",
                "additionalProperties": false,
                "properties": {
                    "agent": {"type": "string", "enum": ["codex", "claude", "antigravity", "cursor", "opencode", "all"]},
                    "wsl_distro": {"type": "string"}
                }
            }
        }
    ])
}

async fn call_tool(policy: &HostPolicy, name: &str, args: &Value) -> std::result::Result<Value, String> {
    match name {
        "co_verify_solution" => {
            reject_unknown_keys(
                args,
                &["spec_path", "candidate_path", "expected_spec_sha256", "verifier_path"],
            )?;
            let spec = args["spec_path"].as_str().ok_or("spec_path required")?;
            let cand = args["candidate_path"].as_str().ok_or("candidate_path required")?;
            let verifier = if let Some(v) = args.get("verifier_path").and_then(Value::as_str) {
                if policy.lock_verifier && Path::new(v) != policy.verifier {
                    return Err("verifier_path override blocked by CO_ORX_LOCK_VERIFIER=1".to_string());
                }
                PathBuf::from(v)
            } else {
                policy.verifier.clone()
            };
            if let Some(exp) = &policy.verifier_sha256 {
                let actual = sha256_file(&verifier)?;
                if &actual != exp {
                    return Err(format!("verifier_sha256_mismatch: expected={exp} actual={actual}"));
                }
            }
            let mut cmd = Command::new("python3");
            cmd.arg(&verifier)
                .arg("--spec")
                .arg(spec)
                .arg("--candidate")
                .arg(cand)
                .env("PATH", policy.effective_path_env());
            if let Some(sha) = args.get("expected_spec_sha256").and_then(Value::as_str) {
                cmd.arg("--expected-spec-sha256").arg(sha);
            }
            let (_code, stdout, stderr, wall_ms) =
                run_child_with_timeout(cmd, policy.max_timeout_sec).await?;
            let mut report: Value = serde_json::from_str(&stdout)
                .map_err(|e| format!("verifier non-JSON: {e}; stderr={stderr}"))?;
            if let Some(obj) = report.as_object_mut() {
                obj.insert("mcp_wall_ms".to_string(), json!(wall_ms));
            }
            Ok(report)
        }
        "co_list_solvers" => {
            reject_unknown_keys(args, &["spec_path", "registry_path", "mode"])?;
            let reg = resolve_registry(policy, args.get("registry_path").and_then(Value::as_str))?;
            if let Some(spec) = args.get("spec_path").and_then(Value::as_str) {
                let router = policy.engine_root.join("registry/portfolio_router.py");
                let mut cmd = Command::new("python3");
                cmd.arg(&router)
                    .arg("--registry")
                    .arg(&reg)
                    .arg("--spec")
                    .arg(spec)
                    .arg("--plan-only")
                    .env("PATH", policy.effective_path_env());
                if let Some(m) = args.get("mode").and_then(Value::as_str) {
                    cmd.arg("--mode").arg(m);
                }
                let (code, stdout, stderr, _ms) =
                    run_child_with_timeout(cmd, policy.max_timeout_sec).await?;
                if code != 0 {
                    return Err(format!("portfolio plan failed (exit {code}): {stderr}{stdout}"));
                }
                serde_json::from_str(&stdout)
                    .map_err(|e| format!("router non-JSON: {e}; stdout={stdout}"))
            } else {
                let text = fs::read_to_string(&reg)
                    .map_err(|e| format!("read {}: {e}", reg.display()))?;
                serde_json::from_str(&text).map_err(|e| format!("parse registry: {e}"))
            }
        }
        "co_run_portfolio" => {
            reject_unknown_keys(
                args,
                &["spec_path", "registry_path", "mode", "budget_s", "out_dir"],
            )?;
            let spec = args["spec_path"].as_str().ok_or("spec_path required")?;
            let reg = resolve_registry(policy, args.get("registry_path").and_then(Value::as_str))?;
            let router = policy.engine_root.join("registry/portfolio_router.py");
            let mut cmd = Command::new("python3");
            cmd.arg(&router)
                .arg("--registry")
                .arg(&reg)
                .arg("--spec")
                .arg(spec)
                .env("PATH", policy.effective_path_env());
            if policy.lock_verifier {
                cmd.env("CO_ORX_LOCK_VERIFIER", "1")
                    .env("CO_ORX_VERIFIER", &policy.verifier);
                if let Some(sha) = &policy.verifier_sha256 {
                    cmd.env("CO_ORX_VERIFIER_SHA256", sha);
                }
            }
            if let Some(m) = args.get("mode").and_then(Value::as_str) {
                cmd.arg("--mode").arg(m);
            }
            if let Some(b) = args.get("budget_s").and_then(Value::as_f64) {
                let capped = b.min(policy.max_timeout_sec as f64);
                cmd.arg("--budget-s").arg(format!("{capped}"));
            }
            if let Some(out) = args.get("out_dir").and_then(Value::as_str) {
                let safe = check_write_jail(policy, Path::new(out))?;
                cmd.arg("--out-dir").arg(safe);
            }
            let (code, stdout, stderr, wall_ms) =
                run_child_with_timeout(cmd, policy.max_timeout_sec).await?;
            if code != 0 {
                return Err(format!("portfolio run failed (exit {code}): {stderr}"));
            }
            let json_line = extract_json_payload(&stdout)?;
            let mut parsed: Value =
                serde_json::from_str(&json_line).map_err(|e| format!("portfolio JSON: {e}"))?;
            if let Some(obj) = parsed.as_object_mut() {
                obj.insert("mcp_wall_ms".to_string(), json!(wall_ms));
            }
            Ok(parsed)
        }
        "co_run_loop" => {
            reject_unknown_keys(
                args,
                &["mode", "budget_s", "compare_budget_s", "skip_lean", "out_dir"],
            )?;
            let script = policy.engine_root.join("engine/or_continuous_loop.py");
            let mut cmd = Command::new("python3");
            cmd.arg(&script)
                .env("PATH", policy.effective_path_env())
                .env("CO_ORX_BIN", &policy.orx_bin)
                .env("CO_ORX_LEAN_BASE", &policy.lean_base);
            if let Some(m) = args.get("mode").and_then(Value::as_str) {
                cmd.arg("--mode").arg(m);
            }
            if let Some(b) = args.get("budget_s").and_then(Value::as_f64) {
                cmd.arg("--budget-s")
                    .arg(format!("{}", b.min(policy.max_timeout_sec as f64)));
            }
            if let Some(cb) = args.get("compare_budget_s").and_then(Value::as_f64) {
                cmd.arg("--compare-budget-s")
                    .arg(format!("{}", cb.min(policy.max_timeout_sec as f64)));
            }
            if args.get("skip_lean").and_then(Value::as_bool) == Some(true) {
                cmd.arg("--skip-lean");
            }
            let out_dir = if let Some(out) = args.get("out_dir").and_then(Value::as_str) {
                check_write_jail(policy, Path::new(out))?
            } else if let Some(jail) = &policy.artifact_dir {
                jail.join("co_loop_run")
            } else {
                std::env::temp_dir().join(format!("co-orx-loop-{}", std::process::id()))
            };
            cmd.arg("--out-dir").arg(&out_dir);
            let (code, stdout, stderr, wall_ms) =
                run_child_with_timeout(cmd, policy.max_timeout_sec).await?;
            if code != 0 {
                return Err(format!("co_run_loop failed (exit {code}): {stderr}"));
            }
            Ok(json!({
                "ok": true,
                "out_dir": out_dir.display().to_string(),
                "mcp_wall_ms": wall_ms,
                "stdout_tail": stdout.lines().rev().take(25).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>()
            }))
        }
        "co_lean_compare" => {
            reject_unknown_keys(
                args,
                &[
                    "challenge_path",
                    "challenge_sha256",
                    "solution_path",
                    "claims",
                    "deps",
                    "base",
                ],
            )?;
            let challenge = args["challenge_path"].as_str().ok_or("challenge_path required")?;
            let solution = args["solution_path"].as_str().ok_or("solution_path required")?;
            let claims = args["claims"]
                .as_array()
                .ok_or("claims array required")?;
            if claims.is_empty() {
                return Err("claims array must not be empty".to_string());
            }
            let base = if let Some(b) = args.get("base").and_then(Value::as_str) {
                if policy.lock_lean_base && Path::new(b) != policy.lean_base {
                    return Err("base override blocked by CO_ORX_LOCK_LEAN_BASE=1".to_string());
                }
                PathBuf::from(b)
            } else {
                policy.lean_base.clone()
            };
            let mut cmd = Command::new(&policy.orx_bin);
            cmd.args(["lean", "compare"])
                .arg("--challenge")
                .arg(challenge)
                .arg("--solution")
                .arg(solution)
                .arg("--base")
                .arg(&base)
                .arg("--json")
                .env("PATH", policy.effective_path_env());
            if let Some(sha) = args.get("challenge_sha256").and_then(Value::as_str) {
                cmd.arg("--challenge-sha256").arg(sha);
            }
            for c in claims {
                if let Some(cs) = c.as_str() {
                    cmd.arg("--claim").arg(cs);
                }
            }
            if let Some(deps) = args.get("deps").and_then(Value::as_array) {
                for d in deps {
                    if let Some(ds) = d.as_str() {
                        cmd.arg("--dep").arg(ds);
                    }
                }
            }
            if let Some(cache) = &policy.dep_cache_dir {
                cmd.arg("--dep-cache-dir").arg(cache);
            }
            if let Some(ledger) = &policy.default_ledger {
                cmd.arg("--ledger").arg(ledger);
            }
            let (_code, stdout, stderr, wall_ms) =
                run_child_with_timeout(cmd, policy.max_timeout_sec).await?;
            let json_payload = extract_json_payload(&stdout)
                .map_err(|_| format!("orx lean compare non-JSON: stdout={stdout} stderr={stderr}"))?;
            let mut receipt: Value = serde_json::from_str(&json_payload)
                .map_err(|e| format!("parse lean compare JSON: {e}"))?;
            if let Some(obj) = receipt.as_object_mut() {
                obj.insert("mcp_wall_ms".to_string(), json!(wall_ms));
            }
            Ok(receipt)
        }
        "co_cost_summary" => {
            reject_unknown_keys(args, &["ledger_paths"])?;
            let paths = args["ledger_paths"]
                .as_array()
                .ok_or("ledger_paths array required")?;
            let mut total_rows = 0usize;
            let mut total_wall_ms = 0f64;
            let mut by_strategy: BTreeMap<String, (usize, f64, usize)> = BTreeMap::new();
            let mut verified_points: Vec<(i64, f64, String)> = Vec::new();
            for p in paths {
                let Some(ps) = p.as_str() else { continue };
                let text = fs::read_to_string(ps)
                    .map_err(|e| format!("read ledger {ps}: {e}"))?;
                for line in text.lines() {
                    let t = line.trim();
                    if t.is_empty() {
                        continue;
                    }
                    let Ok(row) = serde_json::from_str::<Value>(t) else {
                        continue;
                    };
                    total_rows += 1;
                    let w = row.get("wall_ms").and_then(Value::as_f64).unwrap_or(0.0);
                    total_wall_ms += w;
                    let strat = row
                        .get("strategy")
                        .and_then(Value::as_str)
                        .unwrap_or("unknown")
                        .to_string();
                    let ver = row.get("verified").and_then(Value::as_bool) == Some(true);
                    let e = by_strategy.entry(strat.clone()).or_insert((0, 0.0, 0));
                    e.0 += 1;
                    e.1 += w;
                    if ver {
                        e.2 += 1;
                        if let (Some(n), Some(c)) = (
                            row.get("n_trucks").and_then(Value::as_i64),
                            row.get("fleet_cost").and_then(Value::as_f64),
                        ) {
                            verified_points.push((n, c, strat));
                        }
                    }
                }
            }
            // Compute non-dominated Pareto frontier on (N, C)
            let mut pareto: Vec<(i64, f64, String)> = Vec::new();
            for (i, &(ni, ci, ref si)) in verified_points.iter().enumerate() {
                let dominated = verified_points.iter().enumerate().any(|(j, &(nj, cj, _))| {
                    j != i && nj <= ni && cj <= ci && (nj < ni || cj < ci)
                });
                if !dominated && !pareto.iter().any(|(pn, pc, _)| *pn == ni && (*pc - ci).abs() < 1e-9) {
                    pareto.push((ni, ci, si.clone()));
                }
            }
            pareto.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.total_cmp(&b.1)));
            Ok(json!({
                "total_rows": total_rows,
                "total_wall_ms": (total_wall_ms * 100.0).round() / 100.0,
                "by_strategy": by_strategy.into_iter().map(|(k, (rows, ms, ok))| {
                    (k, json!({"rows": rows, "wall_ms": (ms * 100.0).round() / 100.0, "verified_rows": ok}))
                }).collect::<serde_json::Map<String, Value>>(),
                "pareto_frontier": pareto.into_iter().map(|(n, c, s)| json!({"N": n, "C": c, "strategy": s})).collect::<Vec<_>>()
            }))
        }
        "co_install_preview" => {
            reject_unknown_keys(args, &["agent", "wsl_distro"])?;
            let env_distro = std::env::var("WSL_DISTRO_NAME")
                .ok()
                .filter(|s| !s.trim().is_empty());
            let distro = args
                .get("wsl_distro")
                .and_then(Value::as_str)
                .map(str::to_string)
                .or(env_distro)
                .unwrap_or_else(|| "<WSL_DISTRO>".to_string());
            let orx_path = policy.orx_bin.display().to_string();
            let engine_root_s = policy.engine_root.display().to_string();
            let codex_toml = format!(
                "[mcp_servers.co-orx]\n\
                 command = \"wsl.exe\"\n\
                 args = [\n\
                   \"-d\", \"{distro}\", \"--\", \"env\",\n\
                   \"CO_ORX_ENGINE_ROOT={engine_root_s}\",\n\
                   \"CO_ORX_LOCK_VERIFIER=1\",\n\
                   \"CO_ORX_LOCK_REGISTRY=1\",\n\
                   \"CO_ORX_LOCK_LEAN_BASE=1\",\n\
                   \"CO_ORX_REQUIRE_BWRAP=1\",\n\
                   \"CO_ORX_MAX_TIMEOUT_SEC=240\",\n\
                   \"{orx_path}\", \"co-mcp\"\n\
                 ]\n\
                 startup_timeout_sec = 10\n\
                 tool_timeout_sec = 240\n"
            );
            let claude_json = json!({
                "mcpServers": {
                    "co-orx": {
                        "command": "wsl.exe",
                        "args": [
                            "-d", &distro, "--", "env",
                            format!("CO_ORX_ENGINE_ROOT={engine_root_s}"),
                            "CO_ORX_LOCK_VERIFIER=1",
                            "CO_ORX_LOCK_REGISTRY=1",
                            "CO_ORX_LOCK_LEAN_BASE=1",
                            "CO_ORX_REQUIRE_BWRAP=1",
                            "CO_ORX_MAX_TIMEOUT_SEC=240",
                            orx_path, "co-mcp"
                        ]
                    }
                }
            });
            let antigravity_json = json!({
                "mcpServers": {
                    "co-orx": {
                        "command": "wsl.exe",
                        "args": [
                            "-d", &distro, "--", "env",
                            format!("CO_ORX_ENGINE_ROOT={engine_root_s}"),
                            "CO_ORX_LOCK_VERIFIER=1",
                            "CO_ORX_LOCK_REGISTRY=1",
                            "CO_ORX_LOCK_LEAN_BASE=1",
                            "CO_ORX_REQUIRE_BWRAP=1",
                            "CO_ORX_MAX_TIMEOUT_SEC=150",
                            policy.orx_bin.display().to_string(), "co-mcp"
                        ]
                    }
                }
            });
            Ok(json!({
                "dry_run": true,
                "agent": args.get("agent").and_then(Value::as_str).unwrap_or("all"),
                "codex_config_toml": codex_toml,
                "claude_mcp_json": claude_json,
                "antigravity_mcp_json": antigravity_json
            }))
        }
        other => Err(format!("unknown tool `{other}`")),
    }
}

fn resolve_registry(policy: &HostPolicy, requested: Option<&str>) -> std::result::Result<PathBuf, String> {
    let reg = if let Some(r) = requested {
        if policy.lock_registry && Path::new(r) != policy.registry {
            return Err("registry_path override blocked by CO_ORX_LOCK_REGISTRY=1".to_string());
        }
        PathBuf::from(r)
    } else {
        policy.registry.clone()
    };
    if let Some(exp) = &policy.registry_sha256 {
        let actual = sha256_file(&reg)?;
        if &actual != exp {
            return Err(format!("registry_sha256_mismatch: expected={exp} actual={actual}"));
        }
    }
    Ok(reg)
}

fn extract_json_payload(stdout: &str) -> std::result::Result<String, String> {
    // Strip leading ::orx:: signal lines before JSON object
    let mut lines = Vec::new();
    let mut started = false;
    for line in stdout.lines() {
        let t = line.trim_start();
        if !started && t.starts_with('{') {
            started = true;
        }
        if started {
            lines.push(line);
        }
    }
    if lines.is_empty() {
        return Err("no JSON object found in stdout".to_string());
    }
    Ok(lines.join("\n"))
}

async fn handle_message(policy: &HostPolicy, msg: Value) -> Option<Value> {
    let id = msg.get("id")?.clone();
    let method = msg.get("method").and_then(Value::as_str).unwrap_or("");
    match method {
        "initialize" => {
            let ver = msg
                .pointer("/params/protocolVersion")
                .and_then(Value::as_str)
                .unwrap_or(PROTOCOL_VERSION);
            Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "protocolVersion": ver,
                    "capabilities": {"tools": {"listChanged": false}},
                    "serverInfo": {"name": "co-orx", "version": env!("CARGO_PKG_VERSION")},
                    "instructions": INSTRUCTIONS
                }
            }))
        }
        "ping" => Some(json!({"jsonrpc": "2.0", "id": id, "result": {}})),
        "tools/list" => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": {"tools": tool_definitions()}
        })),
        "tools/call" => {
            let name = msg.pointer("/params/name").and_then(Value::as_str).unwrap_or("");
            let args = msg
                .pointer("/params/arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));
            match call_tool(policy, name, &args).await {
                Ok(data) => Some(json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "content": [{"type": "text", "text": serde_json::to_string_pretty(&data).unwrap_or_default()}],
                        "structuredContent": data,
                        "isError": false
                    }
                })),
                Err(err) => Some(json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "content": [{"type": "text", "text": err}],
                        "isError": true
                    }
                })),
            }
        }
        _ => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "error": {"code": -32601, "message": format!("Method not found: {method}")}
        })),
    }
}

pub async fn run() -> Result<()> {
    let policy = HostPolicy::from_env();
    let mut stdin = BufReader::new(tokio::io::stdin()).lines();
    let mut stdout = tokio::io::stdout();

    while let Some(line) = stdin.next_line().await? {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(msg) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        if let Some(reply) = handle_message(&policy, msg).await {
            let mut out = reply.to_string();
            out.push('\n');
            stdout.write_all(out.as_bytes()).await?;
            stdout.flush().await?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_unknown_argument_keys() {
        let err = reject_unknown_keys(&json!({"spec_path": "a", "no_bwrap": true}), &["spec_path"])
            .expect_err("must reject unknown key");
        assert!(err.contains("no_bwrap"));
    }

    #[test]
    fn tool_list_exposes_seven_unified_tools() {
        let tools = tool_definitions();
        let arr = tools.as_array().unwrap();
        assert_eq!(arr.len(), 7);
        let names: Vec<&str> = arr.iter().map(|t| t["name"].as_str().unwrap()).collect();
        assert!(names.contains(&"co_verify_solution"));
        assert!(names.contains(&"co_lean_compare"));
        assert!(names.contains(&"co_run_portfolio"));
        assert!(names.contains(&"co_run_loop"));
    }
}
