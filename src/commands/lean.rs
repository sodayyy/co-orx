//! `orx lean` — Cross-source Lean 4 read-only verification gate.
//!
//! Runs `lean` against a shared read-only Mathlib4 `.olean` base (e.g.
//! `~/co-lean-env/mathlib_verify`) inside a `bwrap` kernel read-only mount
//! namespace (preventing cache write-through), enforces `Spec.lean` SHA-256
//! integrity, audits `#print axioms` against `{propext, Classical.choice,
//! Quot.sound}`, appends to an optional JSONL cost ledger, and emits a
//! standard `::orx::` signal line for `orx-signals` folding.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use serde::Serialize;
use sha2::{Digest, Sha256};

use crate::error::{anyhow, Result};

const ALLOWED_AXIOMS: &[&str] = &["propext", "Classical.choice", "Quot.sound"];

#[derive(Debug, Serialize)]
struct LeanCheckReceipt {
    tool: &'static str,
    file: String,
    file_sha256: String,
    spec: Option<String>,
    spec_sha256: Option<String>,
    base_dir: String,
    isolation: &'static str,
    ok: bool,
    exit_code: i32,
    wall_ms: u64,
    theorems_audited: BTreeMap<String, Vec<String>>,
    violations: Vec<String>,
}

fn sha256_file(path: &Path) -> Result<String> {
    let bytes = fs::read(path).map_err(|e| anyhow!("read {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    Ok(format!("{:x}", hasher.finalize()))
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

fn default_lean_base() -> PathBuf {
    if let Ok(env_base) = std::env::var("CO_ORX_LEAN_BASE") {
        if !env_base.trim().is_empty() {
            return PathBuf::from(env_base);
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join("co-lean-env/mathlib_verify");
    }
    PathBuf::from("co-lean-env/mathlib_verify")
}

fn effective_path_with_elan() -> String {
    let mut parts = Vec::new();
    if let Ok(home) = std::env::var("HOME") {
        let elan = PathBuf::from(&home).join(".elan/bin");
        if elan.is_dir() {
            parts.push(elan.to_string_lossy().to_string());
        }
    }
    if let Ok(existing) = std::env::var("PATH") {
        parts.push(existing);
    }
    parts.join(":")
}

fn resolve_lake_env(base_dir: &Path) -> Result<(PathBuf, String)> {
    let path_env = effective_path_with_elan();
    let lean_bin_out = Command::new("lake")
        .args(["env", "which", "lean"])
        .env("PATH", &path_env)
        .current_dir(base_dir)
        .output()
        .map_err(|e| anyhow!("failed to invoke `lake env which lean`: {e}"))?;
    if !lean_bin_out.status.success() {
        return Err(anyhow!(
            "`lake env which lean` failed in {}: {}",
            base_dir.display(),
            String::from_utf8_lossy(&lean_bin_out.stderr).trim()
        ));
    }
    let lean_bin = PathBuf::from(String::from_utf8_lossy(&lean_bin_out.stdout).trim());

    let lean_path_out = Command::new("lake")
        .args(["env", "printenv", "LEAN_PATH"])
        .env("PATH", &path_env)
        .current_dir(base_dir)
        .output()
        .map_err(|e| anyhow!("failed to invoke `lake env printenv LEAN_PATH`: {e}"))?;
    if !lean_path_out.status.success() {
        return Err(anyhow!(
            "`lake env printenv LEAN_PATH` failed in {}: {}",
            base_dir.display(),
            String::from_utf8_lossy(&lean_path_out.stderr).trim()
        ));
    }
    let lean_path = String::from_utf8_lossy(&lean_path_out.stdout).trim().to_string();
    Ok((lean_bin, lean_path))
}

/// Parse `#print axioms` output lines from Lean 4 stdout/stderr.
/// Handles both:
///   `'Foo.bar' depends on axioms: [propext, Classical.choice, Quot.sound]`
///   `'Foo.bar' does not depend on any axioms`
pub fn parse_axioms_output(text: &str) -> (BTreeMap<String, Vec<String>>, Vec<String>) {
    let mut theorems = BTreeMap::new();
    let mut violations = Vec::new();
    let allowed: BTreeSet<&str> = ALLOWED_AXIOMS.iter().copied().collect();

    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.contains("declaration uses `sorry`") || trimmed.contains("declaration uses 'sorry'") {
            violations.push(format!("sorry_warning: {trimmed}"));
        }
        if let Some(rest) = trimmed.strip_prefix('\'') {
            if let Some((thm, tail)) = rest.split_once("' depends on axioms: [") {
                if let Some(ax_str) = tail.strip_suffix(']') {
                    let axioms: Vec<String> = ax_str
                        .split(',')
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect();
                    for ax in &axioms {
                        if !allowed.contains(ax.as_str()) {
                            violations.push(format!("disallowed_axiom: {thm} uses {ax}"));
                        }
                    }
                    theorems.insert(thm.to_string(), axioms);
                }
            } else if let Some((thm, _)) = rest.split_once("' does not depend on any axioms") {
                theorems.insert(thm.to_string(), Vec::new());
            }
        }
    }
    (theorems, violations)
}

fn compile_one(
    lean_bin: &Path,
    work_dir: &Path,
    lean_file_name: &str,
    olean_name: Option<&str>,
    base_lean_path: &str,
    use_bwrap: bool,
) -> Result<(i32, String, String)> {
    let output = if use_bwrap {
        let mut cmd = Command::new("bwrap");
        cmd.args([
            "--unshare-all",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--bind",
        ])
        .arg(work_dir)
        .args(["/tmp/work", "--chdir", "/tmp/work", "--setenv", "LEAN_PATH"])
        .arg(format!("/tmp/work/olean:{base_lean_path}"))
        .arg(lean_bin);
        if let Some(ol) = olean_name {
            cmd.arg("-o").arg(format!("/tmp/work/olean/{ol}"));
        }
        cmd.arg(format!("/tmp/work/{lean_file_name}"));
        cmd.output()
            .map_err(|e| anyhow!("failed to spawn bwrap: {e}"))?
    } else {
        let mut cmd = Command::new(lean_bin);
        cmd.current_dir(work_dir)
            .env("LEAN_PATH", format!("{}:{base_lean_path}", work_dir.join("olean").display()));
        if let Some(ol) = olean_name {
            cmd.arg("-o").arg(work_dir.join("olean").join(ol));
        }
        cmd.arg(lean_file_name);
        cmd.output()
            .map_err(|e| anyhow!("failed to spawn lean: {e}"))?
    };

    let code = output.status.code().unwrap_or(-1);
    let stdout = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();
    Ok((code, stdout, stderr))
}

fn append_ledger(
    ledger: &Path,
    run_id: &str,
    strategy: &str,
    rule_id: &str,
    start_ms: u128,
    end_ms: u128,
    ok: bool,
) -> Result<()> {
    if let Some(parent) = ledger.parent() {
        fs::create_dir_all(parent)?;
    }
    let row = serde_json::json!({
        "run_id": run_id,
        "strategy": strategy,
        "rule_id": rule_id,
        "phase": "lean",
        "solver_id": "lean4-bwrap",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "wall_ms": end_ms.saturating_sub(start_ms),
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd_micro": 0,
        "status": if ok { "ok" } else { "fail" },
        "verified": ok
    });
    let mut f = OpenOptions::new().create(true).append(true).open(ledger)?;
    writeln!(f, "{row}")?;
    Ok(())
}

pub async fn run(args: crate::LeanArgs) -> Result<()> {
    match args.command {
        crate::LeanCommand::Check(c) => run_check(c),
        crate::LeanCommand::Compare(c) => run_compare(c),
    }
}

fn lean_name_expr(dotted: &str) -> String {
    let mut expr = "Lean.Name.anonymous".to_string();
    for part in dotted.split('.') {
        let escaped = serde_json::to_string(part).unwrap_or_else(|_| format!("\"{part}\""));
        expr = format!("(Lean.Name.mkStr {expr} {escaped})");
    }
    expr
}

fn valid_ident(s: &str) -> bool {
    !s.is_empty()
        && s.split('.').all(|seg| {
            let mut chars = seg.chars();
            match chars.next() {
                Some(c) if c.is_ascii_alphabetic() || c == '_' => {
                    chars.all(|ch| ch.is_ascii_alphanumeric() || ch == '_' || ch == '\'')
                }
                _ => false,
            }
        })
}

fn compile_in_split_ro_bwrap(
    lean_bin: &Path,
    challenge_dir: &Path,
    work_dir: &Path,
    base_lean_path: &str,
    lean_args: &[String],
    use_bwrap: bool,
) -> Result<(i32, String, String)> {
    let output = if use_bwrap {
        let mut cmd = Command::new("bwrap");
        cmd.args([
            "--unshare-all",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--ro-bind",
        ])
        .arg(challenge_dir)
        .args(["/tmp/challenge", "--bind"])
        .arg(work_dir)
        .args(["/tmp/work", "--chdir", "/tmp/work", "--setenv", "LEAN_PATH"])
        .arg(format!("/tmp/work/olean:/tmp/challenge/olean:{base_lean_path}"))
        .arg(lean_bin)
        .args(lean_args);
        cmd.output()
            .map_err(|e| anyhow!("failed to spawn split-RO bwrap: {e}"))?
    } else {
        let mut cmd = Command::new(lean_bin);
        cmd.current_dir(work_dir)
            .env(
                "LEAN_PATH",
                format!(
                    "{}:{}:{base_lean_path}",
                    work_dir.join("olean").display(),
                    challenge_dir.join("olean").display()
                ),
            )
            .args(lean_args);
        cmd.output()
            .map_err(|e| anyhow!("failed to spawn lean: {e}"))?
    };
    Ok((
        output.status.code().unwrap_or(-1),
        String::from_utf8_lossy(&output.stdout).to_string(),
        String::from_utf8_lossy(&output.stderr).to_string(),
    ))
}

#[derive(Debug, Serialize)]
struct LeanCompareReceipt {
    tool: &'static str,
    audit_mode: &'static str,
    isolation: &'static str,
    challenge_file: String,
    challenge_sha256: String,
    solution_file: String,
    solution_sha256: String,
    ok: bool,
    driver_ok: bool,
    kernel_ok: bool,
    wall_ms: u64,
    claims_verified: BTreeMap<String, Vec<String>>,
    violations: Vec<String>,
}

fn run_compare(args: crate::LeanCompareArgs) -> Result<()> {
    let start_epoch = now_ms();
    let t0 = Instant::now();
    let use_bwrap = !args.no_bwrap;
    let challenge_sha = sha256_file(&args.challenge)?;
    let solution_sha = sha256_file(&args.solution)?;
    let mut violations = Vec::new();
    let mut claims_verified: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut driver_ok = false;
    let mut kernel_ok = false;

    if let Some(exp) = &args.challenge_sha256 {
        if exp != &challenge_sha {
            violations.push(format!(
                "challenge_sha256_mismatch: expected={exp} actual={challenge_sha}"
            ));
        }
    }

    let mut parsed_claims: Vec<(String, String)> = Vec::new();
    for raw in &args.claim {
        match raw.split_once('=') {
            Some((c, p)) if valid_ident(c.trim()) && valid_ident(p.trim()) => {
                parsed_claims.push((c.trim().to_string(), p.trim().to_string()));
            }
            _ => violations.push(format!("invalid_claim_spec: {raw} (expected Claim=Proof)")),
        }
    }
    if parsed_claims.is_empty() {
        violations.push("no_claims_specified".to_string());
    }

    let base_dir = args.base.unwrap_or_else(default_lean_base);

    if violations.is_empty() {
        let (lean_bin, base_lean_path) = resolve_lake_env(&base_dir)?;
        let lean_sysroot = lean_bin
            .parent()
            .and_then(Path::parent)
            .map(|p| p.join("lib/lean"))
            .unwrap_or_else(|| PathBuf::from("/usr/lib/lean"));

        let root_tmp = std::env::temp_dir().join(format!(
            "co-orx-cmp-{}-{}",
            std::process::id(),
            start_epoch
        ));
        let chal_dir = root_tmp.join("challenge");
        let work_dir = root_tmp.join("work");
        fs::create_dir_all(chal_dir.join("olean"))?;
        fs::create_dir_all(work_dir.join("olean"))?;

        // 1. Compile deps (with atomic --dep-cache-dir reuse!)
        for dep in &args.dep {
            let dep_name = dep
                .file_name()
                .ok_or_else(|| anyhow!("invalid dep filename"))?
                .to_string_lossy()
                .to_string();
            let dep_stem = dep
                .file_stem()
                .ok_or_else(|| anyhow!("invalid dep stem"))?
                .to_string_lossy()
                .to_string();
            let dep_sha = sha256_file(dep)?;
            let target_olean = chal_dir.join("olean").join(format!("{dep_stem}.olean"));

            let mut cache_hit = false;
            if let Some(cache_dir) = &args.dep_cache_dir {
                let cached = cache_dir.join(format!("{dep_stem}-{dep_sha}.olean"));
                if cached.is_file() {
                    fs::copy(&cached, &target_olean)?;
                    cache_hit = true;
                }
            }
            if !cache_hit {
                fs::copy(dep, work_dir.join(&dep_name))?;
                let out_path = if use_bwrap {
                    format!("/tmp/work/olean/{dep_stem}.olean")
                } else {
                    work_dir.join("olean").join(format!("{dep_stem}.olean")).display().to_string()
                };
                let in_path = if use_bwrap {
                    format!("/tmp/work/{dep_name}")
                } else {
                    dep_name.clone()
                };
                let (code, out, err) = compile_in_split_ro_bwrap(
                    &lean_bin,
                    &chal_dir,
                    &work_dir,
                    &base_lean_path,
                    &["-o".to_string(), out_path, in_path],
                    use_bwrap,
                )?;
                if code != 0 {
                    violations.push(format!("dep_compile_failed({dep_name}): {out}{err}"));
                    break;
                }
                let built = work_dir.join("olean").join(format!("{dep_stem}.olean"));
                fs::copy(&built, &target_olean)?;
                if let Some(cache_dir) = &args.dep_cache_dir {
                    fs::create_dir_all(cache_dir)?;
                    let tmp_c = cache_dir.join(format!(".tmp-{dep_stem}-{}-{start_epoch}.olean", std::process::id()));
                    let final_c = cache_dir.join(format!("{dep_stem}-{dep_sha}.olean"));
                    fs::copy(&built, &tmp_c)?;
                    let _ = fs::rename(&tmp_c, &final_c);
                }
            }
        }

        // 2. Compile immutable Challenge into chal_dir/olean (read-only during Solution/Audit!)
        let chal_name = args
            .challenge
            .file_name()
            .ok_or_else(|| anyhow!("invalid challenge filename"))?
            .to_string_lossy()
            .to_string();
        let chal_stem = args
            .challenge
            .file_stem()
            .ok_or_else(|| anyhow!("invalid challenge stem"))?
            .to_string_lossy()
            .to_string();
        let sol_name = args
            .solution
            .file_name()
            .ok_or_else(|| anyhow!("invalid solution filename"))?
            .to_string_lossy()
            .to_string();
        let sol_stem = args
            .solution
            .file_stem()
            .ok_or_else(|| anyhow!("invalid solution stem"))?
            .to_string_lossy()
            .to_string();

        if violations.is_empty() {
            fs::copy(&args.challenge, work_dir.join(&chal_name))?;
            let (code, out, err) = compile_in_split_ro_bwrap(
                &lean_bin,
                &chal_dir,
                &work_dir,
                &base_lean_path,
                &[
                    "-o".to_string(),
                    if use_bwrap {
                        format!("/tmp/work/olean/{chal_stem}.olean")
                    } else {
                        work_dir.join("olean").join(format!("{chal_stem}.olean")).display().to_string()
                    },
                    if use_bwrap { format!("/tmp/work/{chal_name}") } else { chal_name.clone() },
                ],
                use_bwrap,
            )?;
            if code != 0 {
                violations.push(format!("challenge_compile_failed: {out}{err}"));
            } else {
                fs::rename(
                    work_dir.join("olean").join(format!("{chal_stem}.olean")),
                    chal_dir.join("olean").join(format!("{chal_stem}.olean")),
                )?;
                let _ = fs::remove_file(work_dir.join(&chal_name));
            }
        }

        // 3. Compile untrusted Solution inside split-RO bwrap (chal_dir is RO!)
        if violations.is_empty() {
            fs::copy(&args.solution, work_dir.join(&sol_name))?;
            let (code, out, err) = compile_in_split_ro_bwrap(
                &lean_bin,
                &chal_dir,
                &work_dir,
                &base_lean_path,
                &[
                    "-o".to_string(),
                    if use_bwrap {
                        format!("/tmp/work/olean/{sol_stem}.olean")
                    } else {
                        work_dir.join("olean").join(format!("{sol_stem}.olean")).display().to_string()
                    },
                    if use_bwrap { format!("/tmp/work/{sol_name}") } else { sol_name.clone() },
                ],
                use_bwrap,
            )?;
            if code != 0 {
                violations.push(format!("solution_compile_failed: {out}{err}"));
            }
        }

        // 4. Dual-layer audit: Layer 1 (AuditDriver) + Layer 2 (KernelAudit bypassing macros!)
        if violations.is_empty() {
            let nonce = format!("{}_{}", std::process::id(), start_epoch);
            let ns = format!("CoOrxAudit_{nonce}");
            let mut driver = format!(
                "import {chal_stem}\nimport {sol_stem}\nnamespace {ns}\n"
            );
            let mut check_names = Vec::new();
            for (i, (c, p)) in parsed_claims.iter().enumerate() {
                driver.push_str(&format!("theorem check_{i} : {c} := @{p}\n"));
                check_names.push(format!("{ns}.check_{i}"));
            }
            driver.push_str(&format!("end {ns}\n"));
            for cn in &check_names {
                driver.push_str(&format!("#print axioms {cn}\n"));
            }
            let driver_file = work_dir.join("AuditDriver.lean");
            fs::write(&driver_file, &driver)?;

            let pairs_lean = parsed_claims
                .iter()
                .map(|(c, p)| format!("({}, {})", lean_name_expr(c), lean_name_expr(p)))
                .collect::<Vec<_>>()
                .join(", ");
            let sysroot_json = serde_json::to_string(&lean_sysroot.display().to_string())?;
            let kernel_src = format!(
                r#"import Lean.Util.CollectAxioms
import Lean.CoreM
open Lean

private def allowedAxioms : List String := ["Classical.choice", "Quot.sound", "propext"]

private def collectAxiomsDirect (env : Environment) (declName : Name) : IO (Array Name) := do
  let (axs, _) ← Core.CoreM.toIO (Lean.collectAxioms declName)
    {{ fileName := "<co-orx-kernel-audit>", fileMap := FileMap.ofString "" }}
    {{ env := env }}
  return axs

private def checkOne (env : Environment) (cIdx sIdx idx : Nat) (claimName proofName : Name) : IO Bool := do
  let some claimInfo := env.find? claimName | do IO.println s!"KERNEL_ERR|missing_claim|{{claimName}}"; return false
  let some proofInfo := env.find? proofName | do IO.println s!"KERNEL_ERR|missing_proof|{{proofName}}"; return false
  match env.getModuleIdxFor? claimName with
  | some m => if m != cIdx then IO.println s!"KERNEL_ERR|claim_wrong_module|{{claimName}}"; return false
  | none => IO.println s!"KERNEL_ERR|claim_no_module|{{claimName}}"; return false
  match env.getModuleIdxFor? proofName with
  | some m => if m != sIdx then IO.println s!"KERNEL_ERR|proof_wrong_module|{{proofName}}"; return false
  | none => IO.println s!"KERNEL_ERR|proof_no_module|{{proofName}}"; return false
  if claimInfo.levelParams != proofInfo.levelParams then
    IO.println s!"KERNEL_ERR|level_params_mismatch|{{claimName}}|{{proofName}}"; return false
  let lvls := claimInfo.levelParams.map Level.param
  let thmName := Name.mkSimple s!"_co_orx_ka_{nonce}_{{idx}}"
  let decl := Declaration.thmDecl {{ name := thmName, levelParams := claimInfo.levelParams, type := mkConst claimName lvls, value := mkConst proofName lvls }}
  match env.addDeclCore 0 0 decl none true with
  | .error _ => IO.println s!"KERNEL_ERR|kernel_type_mismatch|{{claimName}}|{{proofName}}"; return false
  | .ok env' =>
    let rawAxs ← collectAxiomsDirect env' thmName
    let axs := rawAxs.toList.map (·.toString)
    let bad := axs.filter (fun a => !(allowedAxioms.contains a))
    if !bad.isEmpty then
      IO.println s!"KERNEL_ERR|disallowed_axiom|{{claimName}}|{{proofName}}|bad=[{{String.intercalate "," bad}}]"
      return false
    IO.println s!"KERNEL_OK|{{claimName}}|{{proofName}}|axioms=[{{String.intercalate "," axs}}]"
    return true

def main : IO Unit := do
  initSearchPath (System.FilePath.mk {sysroot_json})
  let cMod : Name := {}
  let sMod : Name := {}
  let env ← importModules #[{{module := cMod}}, {{module := sMod}}] {{}}
  let some cIdx := env.getModuleIdx? cMod | do IO.println "KERNEL_ERR|challenge_not_loaded"; IO.Process.exit 2
  let some sIdx := env.getModuleIdx? sMod | do IO.println "KERNEL_ERR|solution_not_loaded"; IO.Process.exit 2
  let mut allOk := true
  let mut idx := 0
  for (c, p) in [{pairs_lean}] do
    let ok ← checkOne env cIdx sIdx idx c p
    if !ok then allOk := false
    idx := idx + 1
  if !allOk then IO.Process.exit 1
"#,
                lean_name_expr(&chal_stem),
                lean_name_expr(&sol_stem)
            );
            let kernel_file = work_dir.join("KernelAudit.lean");
            fs::write(&kernel_file, &kernel_src)?;

            let d_arg = if use_bwrap {
                vec!["/tmp/work/AuditDriver.lean".to_string()]
            } else {
                vec!["AuditDriver.lean".to_string()]
            };
            let k_arg = if use_bwrap {
                vec!["--run".to_string(), "/tmp/work/KernelAudit.lean".to_string()]
            } else {
                vec!["--run".to_string(), "KernelAudit.lean".to_string()]
            };

            let (d_res, k_res) = std::thread::scope(|s| {
                let h1 = s.spawn(|| {
                    compile_in_split_ro_bwrap(&lean_bin, &chal_dir, &work_dir, &base_lean_path, &d_arg, use_bwrap)
                });
                let h2 = s.spawn(|| {
                    compile_in_split_ro_bwrap(&lean_bin, &chal_dir, &work_dir, &base_lean_path, &k_arg, use_bwrap)
                });
                (h1.join().unwrap(), h2.join().unwrap())
            });

            let (d_code, d_out, d_err) = d_res?;
            let (d_thms, d_viols) = parse_axioms_output(&format!("{d_out}\n{d_err}"));
            violations.extend(d_viols);
            if d_code != 0 {
                violations.push(format!("audit_driver_failed({d_code}): {d_out}{d_err}"));
            } else if check_names.iter().all(|cn| d_thms.contains_key(cn)) {
                driver_ok = violations.is_empty();
            } else {
                violations.push("audit_driver_missing_claim_axioms".to_string());
            }

            let (k_code, k_out, k_err) = k_res?;
            let mut k_ok_count = 0usize;
            for line in k_out.lines().chain(k_err.lines()) {
                let t = line.trim();
                if let Some(rest) = t.strip_prefix("KERNEL_OK|") {
                    let parts: Vec<&str> = rest.split('|').collect();
                    if parts.len() >= 3 {
                        let claim = parts[0].to_string();
                        let ax_list = parts[2]
                            .trim_start_matches("axioms=[")
                            .trim_end_matches(']')
                            .split(',')
                            .map(|s| s.trim().to_string())
                            .filter(|s| !s.is_empty())
                            .collect::<Vec<_>>();
                        claims_verified.insert(claim, ax_list);
                        k_ok_count += 1;
                    }
                } else if t.starts_with("KERNEL_ERR|") {
                    violations.push(t.to_string());
                }
            }
            if k_code != 0 {
                violations.push(format!("kernel_audit_exit({k_code}): {}", k_err.trim()));
            }
            kernel_ok = k_code == 0 && k_ok_count == parsed_claims.len() && violations.is_empty();
        }

        let _ = fs::remove_dir_all(&root_tmp);
    }

    let wall_ms = t0.elapsed().as_millis() as u64;
    let end_epoch = now_ms();
    let ok = driver_ok && kernel_ok && violations.is_empty();

    if let Some(ledger_path) = &args.ledger {
        append_ledger(
            ledger_path,
            &args.run_id,
            &args.strategy,
            &args.rule_id,
            start_epoch,
            end_epoch,
            ok,
        )?;
    }

    let receipt = LeanCompareReceipt {
        tool: "orx-lean-compare-v2",
        audit_mode: "dual-driver+kernel",
        isolation: if use_bwrap { "bwrap-split-ro" } else { "lean-path-only" },
        challenge_file: args.challenge.display().to_string(),
        challenge_sha256: challenge_sha,
        solution_file: args.solution.display().to_string(),
        solution_sha256: solution_sha,
        ok,
        driver_ok,
        kernel_ok,
        wall_ms,
        claims_verified,
        violations: violations.clone(),
    };

    let signal = serde_json::json!({
        "step": args.step,
        "m": {
            "lean_verified": if ok { 1 } else { 0 },
            "lean_claims": receipt.claims_verified.len(),
            "lean_kernel_ok": if kernel_ok { 1 } else { 0 },
            "lean_violations": violations.len(),
            "lean_wall_ms": wall_ms,
            "lean_bwrap": if use_bwrap { 1 } else { 0 }
        }
    });
    println!("::orx:: {signal}");

    if args.json {
        println!("{}", serde_json::to_string_pretty(&receipt)?);
    } else if ok {
        println!(
            "LEAN_COMPARE_OK claims={} kernel_ok=true wall_ms={} isolation={}",
            receipt.claims_verified.len(),
            wall_ms,
            receipt.isolation
        );
    } else {
        eprintln!("LEAN_COMPARE_FAILED violations={:?}", receipt.violations);
    }

    if ok {
        Ok(())
    } else {
        Err(anyhow!("lean compare failed ({} violation(s))", violations.len()))
    }
}

fn run_check(args: crate::LeanCheckArgs) -> Result<()> {
    let start_epoch = now_ms();
    let t0 = Instant::now();

    let file_sha = sha256_file(&args.file)?;
    let mut violations = Vec::new();
    let mut spec_sha_actual = None;

    if let Some(spec_path) = &args.spec {
        let actual = sha256_file(spec_path)?;
        if let Some(expected) = &args.spec_sha256 {
            if &actual != expected {
                violations.push(format!(
                    "spec_sha256_mismatch: expected={expected} actual={actual}"
                ));
            }
        }
        spec_sha_actual = Some(actual);
    } else if args.spec_sha256.is_some() {
        return Err(anyhow!("--spec-sha256 requires --spec"));
    }

    let base_dir = args.base.unwrap_or_else(default_lean_base);
    let use_bwrap = !args.no_bwrap;
    let isolation_label = if use_bwrap {
        "bwrap-ro-root"
    } else {
        "lean-path-only"
    };

    let mut exit_code = 0i32;
    let mut theorems = BTreeMap::new();

    if violations.is_empty() {
        let (lean_bin, base_lean_path) = resolve_lake_env(&base_dir)?;
        let work_dir = std::env::temp_dir().join(format!(
            "co-orx-lean-{}-{}",
            std::process::id(),
            start_epoch
        ));
        fs::create_dir_all(work_dir.join("olean"))?;

        // Compile optional dependency modules first (e.g. BoxpackParametric.lean)
        for dep in &args.dep {
            let dep_name = dep
                .file_name()
                .ok_or_else(|| anyhow!("invalid dep filename: {}", dep.display()))?
                .to_string_lossy()
                .to_string();
            let dep_stem = dep
                .file_stem()
                .ok_or_else(|| anyhow!("invalid dep stem: {}", dep.display()))?
                .to_string_lossy()
                .to_string();
            fs::copy(dep, work_dir.join(&dep_name))?;
            let (code, out, err) = compile_one(
                &lean_bin,
                &work_dir,
                &dep_name,
                Some(&format!("{dep_stem}.olean")),
                &base_lean_path,
                use_bwrap,
            )?;
            if code != 0 {
                exit_code = code;
                violations.push(format!("dep_compile_failed({dep_name}): {out}{err}"));
                break;
            }
        }

        if violations.is_empty() {
            let file_name = args
                .file
                .file_name()
                .ok_or_else(|| anyhow!("invalid lean filename: {}", args.file.display()))?
                .to_string_lossy()
                .to_string();
            let file_stem = args
                .file
                .file_stem()
                .ok_or_else(|| anyhow!("invalid lean stem: {}", args.file.display()))?
                .to_string_lossy()
                .to_string();
            fs::copy(&args.file, work_dir.join(&file_name))?;

            let (code, out, err) = compile_one(
                &lean_bin,
                &work_dir,
                &file_name,
                Some(&format!("{file_stem}.olean")),
                &base_lean_path,
                use_bwrap,
            )?;
            exit_code = code;
            let combined = format!("{out}\n{err}");
            let (parsed, ax_violations) = parse_axioms_output(&combined);
            theorems = parsed;
            violations.extend(ax_violations);

            if code != 0 {
                violations.push(format!("lean_exit_nonzero({code}): {}", combined.trim()));
            }
            if theorems.is_empty() && code == 0 {
                violations.push("no_print_axioms_found: file must include `#print axioms`".to_string());
            }
            for req in &args.require_theorem {
                if !theorems.contains_key(req) {
                    violations.push(format!("missing_required_theorem: {req}"));
                }
            }
        }

        let _ = fs::remove_dir_all(&work_dir);
    } else {
        exit_code = 2;
    }

    let wall_ms = t0.elapsed().as_millis() as u64;
    let end_epoch = now_ms();
    let ok = exit_code == 0 && violations.is_empty();

    if let Some(ledger_path) = &args.ledger {
        append_ledger(
            ledger_path,
            &args.run_id,
            &args.strategy,
            &args.rule_id,
            start_epoch,
            end_epoch,
            ok,
        )?;
    }

    let receipt = LeanCheckReceipt {
        tool: "orx-lean-check-v1",
        file: args.file.display().to_string(),
        file_sha256: file_sha,
        spec: args.spec.map(|p| p.display().to_string()),
        spec_sha256: spec_sha_actual,
        base_dir: base_dir.display().to_string(),
        isolation: isolation_label,
        ok,
        exit_code,
        wall_ms,
        theorems_audited: theorems.clone(),
        violations: violations.clone(),
    };

    if let Some(out_path) = &args.receipt_out {
        if let Some(parent) = out_path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(out_path, serde_json::to_string_pretty(&receipt)?)?;
    }

    // Standard ::orx:: scalar signal for orx-signals folding
    let signal = serde_json::json!({
        "step": args.step,
        "m": {
            "lean_verified": if ok { 1 } else { 0 },
            "lean_theorems": theorems.len(),
            "lean_violations": violations.len(),
            "lean_wall_ms": wall_ms,
            "lean_bwrap": if use_bwrap { 1 } else { 0 }
        }
    });
    println!("::orx:: {signal}");

    if args.json {
        println!("{}", serde_json::to_string_pretty(&receipt)?);
    } else if ok {
        println!(
            "LEAN_CHECK_OK file={} theorems={} wall_ms={} isolation={}",
            receipt.file,
            receipt.theorems_audited.len(),
            wall_ms,
            isolation_label
        );
    } else {
        eprintln!(
            "LEAN_CHECK_FAILED file={} violations={:?}",
            receipt.file, receipt.violations
        );
    }

    if ok {
        Ok(())
    } else {
        Err(anyhow!("lean verification failed ({} violation(s))", violations.len()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_clean_and_no_axiom_theorems() {
        let sample = "\
'CoOrx.SideTheorems.transferLB' depends on axioms: [propext, Classical.choice, Quot.sound]
'Boxpack.Parametric.minimum_mono' does not depend on any axioms
";
        let (thms, viols) = parse_axioms_output(sample);
        assert!(viols.is_empty());
        assert_eq!(thms.len(), 2);
        assert_eq!(thms["Boxpack.Parametric.minimum_mono"].len(), 0);
    }

    #[test]
    fn rejects_sorry_and_custom_axiom() {
        let sample = "\
/tmp/work/AttackSorry.lean:1:8: warning: declaration uses `sorry`
'fake_lb' depends on axioms: [sorryAx]
'fake_lb2' depends on axioms: [cheat_axiom]
";
        let (thms, viols) = parse_axioms_output(sample);
        assert_eq!(thms.len(), 2);
        assert!(viols.iter().any(|v| v.contains("sorry_warning")));
        assert!(viols.iter().any(|v| v.contains("sorryAx")));
        assert!(viols.iter().any(|v| v.contains("cheat_axiom")));
    }
}
