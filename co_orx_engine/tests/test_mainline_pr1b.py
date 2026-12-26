#!/usr/bin/env python3
"""Main-line end-to-end verification suite for PR-1b (`co_orx_engine/` + Rust `orx co-mcp`).

Run from Windows PowerShell (tests real Windows -> WSL2 bridge) or directly inside WSL2:
  python E:\\co-orx\\co_orx_engine\\tests\\test_mainline_pr1b.py
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path


IS_WINDOWS = platform.system() == "Windows"
WSL_DISTRO = os.environ.get("CO_ORX_TEST_WSL_DISTRO", "CO-Research")
ORX_BIN = os.environ.get("CO_ORX_BIN", "/home/yzj/co-orx-target/debug/orx")
ENGINE_ROOT = os.environ.get("CO_ORX_ENGINE_ROOT", "/home/yzj/co-orx/co_orx_engine")
LEAN_BASE = os.environ.get("CO_ORX_LEAN_BASE", "/home/yzj/co-lean-env/mathlib_verify")


def spawn_mcp() -> subprocess.Popen[str]:
    env_args = [
        f"CO_ORX_ENGINE_ROOT={ENGINE_ROOT}",
        f"CO_ORX_BIN={ORX_BIN}",
        f"CO_ORX_LEAN_BASE={LEAN_BASE}",
        "CO_ORX_LOCK_VERIFIER=1",
        "CO_ORX_LOCK_REGISTRY=1",
        "CO_ORX_LOCK_LEAN_BASE=1",
        "CO_ORX_REQUIRE_BWRAP=1",
        "CO_ORX_MAX_TIMEOUT_SEC=180",
        ORX_BIN,
        "co-mcp",
    ]
    if IS_WINDOWS:
        cmd = ["wsl.exe", "-d", WSL_DISTRO, "--", "env", *env_args]
    else:
        cmd = ["env", *env_args]
    return subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def rpc(proc: subprocess.Popen[str], req_id: int, method: str, params: dict | None = None) -> dict:
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    assert proc.stdin and proc.stdout
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"EOF waiting for response to {method}: stderr={proc.stderr.read() if proc.stderr else ''}"
    return json.loads(line)


def call_tool(proc: subprocess.Popen[str], req_id: int, name: str, arguments: dict) -> tuple[bool, dict | str]:
    resp = rpc(proc, req_id, "tools/call", {"name": name, "arguments": arguments})
    result = resp["result"]
    is_err = bool(result.get("isError"))
    if is_err:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


def main() -> int:
    # Prepare minimal valid + invalid fixture in WSL2 /tmp
    spec_obj = {
        "spec_version": 2,
        "level": 4,
        "params": {"alpha": 0.8, "pressure": 500, "delta": 3},
        "pressure_model": "chain_area_v1",
        "trucks": {
            "T": {
                "dims": [50, 50, 153],
                "cap_weight": 500,
                "base_fee": 200,
                "weight_fee": 0.1,
                "max_count": 2,
            }
        },
        "catalog": {
            "O": {"dims": [50, 50, 50], "kind": "oriented", "weight": 10, "qty": 1},
            "S": {"dims": [50, 50, 50], "kind": "standard", "weight": 60, "qty": 1},
            "F": {"dims": [50, 50, 50], "kind": "fragile", "weight": 40, "qty": 1},
        },
        "extra_rules": [],
    }
    good_cand = {
        "v": 2,
        "coordinate_system": "internal",
        "fleet": [
            {
                "truck_id": 1,
                "truck_type": "T",
                "boxes": [
                    {"serial": "O-000", "x": 0, "y": 0, "z": 0, "r": 1},
                    {"serial": "S-000", "x": 0, "y": 0, "z": 50, "r": 1},
                    {"serial": "F-000", "x": 0, "y": 0, "z": 100, "r": 1},
                ],
            }
        ],
    }
    bad_cand = {
        "v": 2,
        "coordinate_system": "internal",
        "fleet": [
            {
                "truck_id": 1,
                "truck_type": "T",
                "boxes": [
                    {"serial": "F-000", "x": 0, "y": 0, "z": 0, "r": 1},
                    {"serial": "O-000", "x": 0, "y": 0, "z": 50, "r": 1},
                    {"serial": "S-000", "x": 0, "y": 0, "z": 100, "r": 1},
                ],
            }
        ],
    }

    with tempfile.TemporaryDirectory(prefix="co_orx_pr1b_") as td:
        if IS_WINDOWS:
            # Write fixtures inside WSL2 /tmp via wsl python3
            wsl_tmp = "/tmp/co_orx_pr1b_test"
            setup_code = (
                f"import json, pathlib; p=pathlib.Path({wsl_tmp!r}); p.mkdir(parents=True, exist_ok=True); "
                f"(p/'spec.json').write_text({json.dumps(spec_obj)!r}); "
                f"(p/'good.json').write_text({json.dumps(good_cand)!r}); "
                f"(p/'bad.json').write_text({json.dumps(bad_cand)!r})"
            )
            subprocess.run(["wsl.exe", "-d", WSL_DISTRO, "--", "python3", "-c", setup_code], check=True)
            spec_p, good_p, bad_p = f"{wsl_tmp}/spec.json", f"{wsl_tmp}/good.json", f"{wsl_tmp}/bad.json"
        else:
            p = Path(td)
            (p / "spec.json").write_text(json.dumps(spec_obj), encoding="utf-8")
            (p / "good.json").write_text(json.dumps(good_cand), encoding="utf-8")
            (p / "bad.json").write_text(json.dumps(bad_cand), encoding="utf-8")
            spec_p, good_p, bad_p = str(p / "spec.json"), str(p / "good.json"), str(p / "bad.json")

        proc = spawn_mcp()
        try:
            # 1. initialize + tools/list
            r1 = rpc(proc, 1, "initialize", {"protocolVersion": "2024-11-05"})
            assert r1["result"]["serverInfo"]["name"] == "co-orx", r1
            r2 = rpc(proc, 2, "tools/list")
            names = [t["name"] for t in r2["result"]["tools"]]
            assert len(names) == 7 and "co_lean_compare" in names and "co_verify_solution" in names, names
            print("PASS [1/8] initialize & tools/list (7 tools)")

            # 2. co_list_solvers
            err, data = call_tool(proc, 3, "co_list_solvers", {})
            assert not err and isinstance(data, dict) and len(data.get("solvers", [])) == 5, (err, data)
            print("PASS [2/8] co_list_solvers (5 registered plugins)")

            # 3. co_verify_solution PASS
            err, data = call_tool(proc, 4, "co_verify_solution", {"spec_path": spec_p, "candidate_path": good_p})
            assert not err and isinstance(data, dict) and data["ok"] is True and data["objectives"]["N"] == 1, (err, data)
            print(f"PASS [3/8] co_verify_solution valid (N=1, C={data['objectives']['C_float']})")

            # 4. co_verify_solution REJECT (fragile stacked -> objectives must be null)
            err, data = call_tool(proc, 5, "co_verify_solution", {"spec_path": spec_p, "candidate_path": bad_p})
            assert not err and isinstance(data, dict) and data["ok"] is False and data["objectives"] is None, (err, data)
            print(f"PASS [4/8] co_verify_solution invalid rejected (violations={data['violation_count']}, objectives=null)")

            # 5. co_lean_compare PASS (dual-layer AuditDriver || KernelAudit)
            err, data = call_tool(
                proc,
                6,
                "co_lean_compare",
                {
                    "challenge_path": f"{ENGINE_ROOT}/formal/SymmetryChallenge.lean",
                    "solution_path": f"{ENGINE_ROOT}/formal/SymmetrySolution.lean",
                    "claims": [
                        "CoOrx.SymmetryChallenge.Claim_ReflBounds=CoOrx.SymmetrySolution.proof_ReflBounds",
                        "CoOrx.SymmetryChallenge.Claim_ReflDisjoint=CoOrx.SymmetrySolution.proof_ReflDisjoint",
                    ],
                },
            )
            assert not err and isinstance(data, dict) and data["ok"] is True and data["kernel_ok"] is True, (err, data)
            print(f"PASS [5/8] co_lean_compare dual-layer KernelAudit (wall_ms={data['wall_ms']})")

            # 6. Red-team blocks (verifier_path, registry_path, base, unknown key)
            err_v, msg_v = call_tool(proc, 7, "co_verify_solution", {"spec_path": spec_p, "candidate_path": good_p, "verifier_path": "/tmp/fake.py"})
            assert err_v and "CO_ORX_LOCK_VERIFIER" in str(msg_v), (err_v, msg_v)
            err_r, msg_r = call_tool(proc, 8, "co_list_solvers", {"registry_path": "/tmp/fake.json"})
            assert err_r and "CO_ORX_LOCK_REGISTRY" in str(msg_r), (err_r, msg_r)
            err_b, msg_b = call_tool(proc, 9, "co_lean_compare", {"challenge_path": "a", "solution_path": "b", "claims": ["A=B"], "base": "/tmp/fake"})
            assert err_b and "CO_ORX_LOCK_LEAN_BASE" in str(msg_b), (err_b, msg_b)
            err_k, msg_k = call_tool(proc, 10, "co_lean_compare", {"challenge_path": "a", "solution_path": "b", "claims": ["A=B"], "no_bwrap": True})
            assert err_k and "unknown argument" in str(msg_k), (err_k, msg_k)
            print("PASS [6/8] red-team lock & schema bypasses (4/4 blocked)")

            # 7. co_install_preview portability check
            err, data = call_tool(proc, 11, "co_install_preview", {"agent": "codex"})
            assert not err and isinstance(data, dict)
            toml_s = data["codex_config_toml"]
            assert "CO_ORX_ENGINE_ROOT=" in toml_s and "co-orx-side" not in toml_s, toml_s
            print("PASS [7/8] co_install_preview portable TOML (zero side-branch hardcoding)")

            # 8. co_list_solvers --plan-only with spec (invokes portfolio_router.py + placeholder expansion)
            err, data = call_tool(proc, 12, "co_list_solvers", {"spec_path": spec_p, "mode": "routed_c1"})
            assert not err and isinstance(data, dict) and isinstance(data.get("decisions"), list), (err, data)
            selected = [d["solver_id"] for d in data["decisions"] if d.get("selected")]
            assert selected == ["packingsolver_boxstacks_highs"], (selected, data)
            print(f"PASS [8/8] co_list_solvers capability plan ({selected}, routing_ms={data['routing_ms']})")

            print("ALL 8/8 MAINLINE PR-1B TESTS PASSED!")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            if IS_WINDOWS:
                subprocess.run(["wsl.exe", "-d", WSL_DISTRO, "--", "rm", "-rf", "/tmp/co_orx_pr1b_test"], check=False)


if __name__ == "__main__":
    sys.exit(main())
