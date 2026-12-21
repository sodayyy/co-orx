# `orx` 最小组合优化实验案例实录（30 城 TSP 三节点实验树）

> **实验日期**：2026-12-01  
> **运行环境**：WSL2 `CO-Research`（`E:\WSL\CO-Research\ext4.vhdx`）| `orx 0.2.30`（`/home/yzj/.local/bin/orx`）  
> **隔离数据目录**：`ORX_DATA_DIR=/home/yzj/co-orx-demo/orx-data`（已禁用遥测 `orx telemetry off` 与更新检查 `ORX_NO_UPDATE_CHECK=1`）  
> **测试仓库**：`/home/yzj/co-orx-demo/tsp-mini`（纯 Python 3 标准库实现，无外部依赖）

---

## 1. 实验设计（最小端到端 CO 闭环）

为真实验证 `orx` 的实验树分支、固定运行契约、`::orx::` 信号采集与底层 SQLite/快照机制，构造了一个最小欧氏旅行商问题（30-city Euclidean TSP）测试集：

- **固定测试集（`instances.py`）**：`seed=42` 确定性生成 10 个 30 城市平面实例，坐标范围 `[0, 100) × [0, 100)`。
- **独立校验器（`verifier.py`）**：严格校验求解器返回的路线是否为 `0..n-1` 的合法排列，并独立重算闭环欧氏总路径长度。
- **不可变运行契约（`run_exp.py`）**：所有实验节点统一执行 `python3 run_exp.py`，逐实例调用 `solver.solve` 并经 `verifier.verify` 检验后输出 `::orx::` 结构化 JSON 指标与 `SUMMARY` 汇总行。
- **三节点演化树**：
  1. **Node 0（Baseline）**：从城市 0 出发的确定性最近邻启发式（Nearest-Neighbor）
  2. **Node 1（Child of Node 0）**：Nearest-Neighbor + 2-opt 局部搜索
  3. **Node 2（Child of Node 1）**：多起点（遍历全部 30 个起点）Nearest-Neighbor + 2-opt 局部搜索

---

## 2. 按时间顺序的真实操作与输出记录

### 2.1 初始化仓库与启动本地 `orx up` 控制面

在 `tsp-mini` 提交基线代码至 `main`（commit `2e0e400`），随后以无浏览器/无内置 Agent 模式启动 `orx up` 守护进程：

```bash
orx up --port 14791 --no-browser --no-agent --no-telemetry
```

由于 `orx` CLI 未提供直接注册本地目录的子命令（桌面 UI 通过 HTTP 完成），使用本地回环接口注册项目并绑定固定运行命令：

```bash
curl -sSf -X POST http://127.0.0.1:14791/api/projects \
  -H "Content-Type: application/json" \
  -d '{"name":"tsp-mini","path":"/home/yzj/co-orx-demo/tsp-mini","runCommand":"python3 run_exp.py","github_sync_enabled":false}'
# 返回 project.id = a9dae3a1-42a0-4b19-bf9a-566e77c8adff

orx project edit a9dae3a1-42a0-4b19-bf9a-566e77c8adff --run-command "python3 run_exp.py"
```

### 2.2 Node 0：创建并运行基线（`Baseline: Nearest-Neighbor`）

```bash
orx create-experiment a9dae3a1-42a0-4b19-bf9a-566e77c8adff \
  --title "Baseline: Nearest-Neighbor" \
  --description "Deterministic Nearest-Neighbor heuristic starting from city 0 on 10 30-city TSP instances."
# 生成节点 ID: f31d2a16-389e-4fb1-9f57-16aba4b06218
# 自动从 main 分叉分支: orx/baseline-nearest-neighbor

orx exp run f31d2a16-389e-4fb1-9f57-16aba4b06218 --backend local
orx exp wait f31d2a16-389e-4fb1-9f57-16aba4b06218 --timeout 60
```

实测状态与输出（Run ID: `ee62586d-a6a9-4e2c-bfb1-6396570b5d4c`，commit `2e0e400`）：
```text
baseline-nearest-neighbor  done  100%  eval · step 10 of 10  [run ee62586d-a6a9-4e2c-bfb1-6396570b5d4c]
SUMMARY mean_tour_length=545.1578 best_tour_length=479.4898 worst_tour_length=685.8084 feasible_rate=1.00 total_time_ms=0.622
```

### 2.3 Node 1：分叉子节点（`NN + 2-opt`）

```bash
orx create-experiment a9dae3a1-42a0-4b19-bf9a-566e77c8adff \
  --parent f31d2a16-389e-4fb1-9f57-16aba4b06218 \
  --title "NN + 2-opt" \
  --description "Apply deterministic 2-opt edge-swap local search to improve the Nearest-Neighbor tour."
# 生成节点 ID: 50b901af-1612-4de1-bd13-e1e53187d8f6
# 自动从 orx/baseline-nearest-neighbor 分叉分支: orx/nn-2-opt (自动继承 run_command)
```

切到 `orx/nn-2-opt`，在 `solver.py` 中加入 2-opt 邻域翻转局部搜索并提交（commit `f4efa06`），再通过 `orx exp run` 执行（Run ID: `a1d338df-7e42-485e-9477-9d813f1db3e3`）：
```text
nn-2-opt  done  100%  eval · step 10 of 10  [run a1d338df-7e42-485e-9477-9d813f1db3e3]
SUMMARY mean_tour_length=475.0046 best_tour_length=417.7697 worst_tour_length=525.6931 feasible_rate=1.00 total_time_ms=4.094
```

### 2.4 Node 2：继续向下分叉（`Multi-start NN + 2-opt`）

```bash
orx create-experiment a9dae3a1-42a0-4b19-bf9a-566e77c8adff \
  --parent 50b901af-1612-4de1-bd13-e1e53187d8f6 \
  --title "Multi-start NN + 2-opt" \
  --description "Run Nearest-Neighbor + 2-opt from every start city 0..n-1 and keep the shortest verified tour."
# 生成节点 ID: b0e16022-2773-47af-afde-1e626dea7fc5
# 自动从 orx/nn-2-opt 分叉分支: orx/multi-start-nn-2-opt
```

切到 `orx/multi-start-nn-2-opt`，改写 `solver.py` 遍历所有 30 个起点并保留最短可行路径，提交为 commit `98ee6b0`。运行结果（Run ID: `6ec4ad30-a01f-4607-9afe-fd8aba78f40c`）：
```text
multi-start-nn-2-opt  done  100%  eval · step 10 of 10  [run 6ec4ad30-a01f-4607-9afe-fd8aba78f40c]
SUMMARY mean_tour_length=454.9826 best_tour_length=408.0801 worst_tour_length=491.4469 feasible_rate=1.00 total_time_ms=111.612
```

---

## 3. 实验量化对比结果

| 节点 | 算法策略 | 分支 & Commit | 平均路径长度 (`mean_tour_length`) | 相对基线改进 | 最优/最差实例 | 可行率 | 10 实例总耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Node 0** | Nearest-Neighbor (起点 0) | `orx/baseline-nearest-neighbor` (`2e0e400`) | **545.1578** | — | 479.4898 / 685.8084 | 100% | 0.622 ms |
| **Node 1** | NN + 2-opt 局部搜索 | `orx/nn-2-opt` (`f4efa06`) | **475.0046** | **-12.87%** | 417.7697 / 525.6931 | 100% | 4.094 ms |
| **Node 2** | Multi-start NN + 2-opt | `orx/multi-start-nn-2-opt` (`98ee6b0`) | **454.9826** | **-16.54%** | 408.0801 / 491.4469 | 100% | 111.612 ms |

---

## 4. 底层运行痕迹取证（Git / 文件系统 / SQLite）

### 4.1 Git 分支谱系
```text
* 98ee6b0 (orx/multi-start-nn-2-opt) exp2: multi-start NN + 2-opt across all start cities
* f4efa06 (orx/nn-2-opt) exp1: add 2-opt local search on top of Nearest-Neighbor
* 2e0e400 (main, orx/baseline-nearest-neighbor) init: 30-city TSP baseline (Nearest-Neighbor) + independent verifier
```
- **注意 Worktree 行为**：本次纯 CLI 调用并未创建 `<data>/worktrees/...` 目录（`git worktree list` 仅显示主工作区 `[main]`），因为多 worktree 隔离是在 `orx up` 启动多个并发 Coding Agent 会话时按 `sessionId` 分配的；但每次 `orx exp run` 仍会从对应分支最新 commit 打包不可变源码快照（`source-snapshots/<sha256>.tar`），解压到 `local-runs/<runId>/repo/` 中隔离执行。

### 4.2 `ORX_DATA_DIR` 目录产生物结构
实测 `orx` 在 `$ORX_DATA_DIR` 下落盘了完整的审计与锁文件：
- `orx.db`（共 54 张表，含 `local_projects`、`local_experiments`、`runs`、`run_monitor_state`、`run_monitor_events` 等）
- `source-snapshots/*.tar`：3 次运行分别对应 3 个 SHA-256 源码归档包
- `local-runs/<runId>/`：每次运行独立目录，包含 `launch.json`、`launch.lock`、`start.lock`、`started`、`wrapper.json`、`wrapper.lock`、`wrapper.log`、`run.sh`、`repo/`、`log`、`exit.json`
- `run-logs/<runId>.log` + `.ranges.json` + `.lock`：纯追加日志及范围索引
- `run-signals/<runId>.json` + `.status.json`：由 `orx-signals` 折叠 `::orx::` 协议行生成的结构化进度与指标快照
- `host-bin/orx-host-<sha256>`：自解压释放的本地托管器二进制

---

## 5. 实战暴露出的摩擦点与对我们重做项目的直接启发

跑通这 3 个节点的真实过程中，暴露出以下 5 个工程细节，正好解释了**为什么要重做而不是直接套用 `orx`**：

1. **缺少纯 CLI 的项目注册命令**：`orx` 假设用户通过桌面 UI 导入项目，没有 `orx project add` 命令，无头脚本不得不构造 `POST /api/projects` HTTP 请求；此外发现若 `orx up` 服务发现出现短暂竞争，`orx exp run` 自动拉起副实例会触发 `Another OpenResearch dashboard is already using this database` 报错（我们在第一次跑 Node 2 时就实测遇到了一次，重连后恢复）。**重做建议**：把所有核心能力做成**不依赖常驻 Web 守护进程也能跑的纯 CLI 原语**。
2. **工作区里的 `verifier.py` 存在被 Agent 篡改风险**：在本最小案例中，`verifier.py` 和 `solver.py` 在同一分支内，全靠人为/Prompt 约束不去修改校验器。**重做建议**：在我们的 `OptX` 底座中，必须把 **独立 Verifier、测试集与 Lean 验证规格** 置于工作分支之外的只读路径或校验哈希保护之下。
3. **跨分支快照拷贝（`source-snapshots/*.tar`）对 Lean/Mathlib 不可行**：`orx` 每次运行都要解压一份完整 `repo/`。如果仓库或工作区里混入 `.lake` / `mathlib4`（7.9 GB），每次实验运行都会变成灾难。**重做建议**：严格分离“轻量源码仓库”与“只读共享的 `mathlib4` `.olean` 基座缓存”。
4. **`orx metrics` 面向 Trackio，与 `::orx::` 信号脱节**：`orx exp status` 能看到 `::orx::` 折叠出的均值指标，但 `orx metrics` 默认去查 Trackio 服务（本地无 Trackio 时提示空结果）。**重做建议**：在重做版中直接将结构化指标（如 `feasible_rate`、`mean_gap`、`primal_integral`、Lean `sorry_count`）落入统一 SQLite 指标表，开箱即支持跨节点横向对比。
5. **只跑不打包**：跑完 Node 2 得到优解后，`orx` 流程就结束了，没有自动化接口生成、回归测试与 `wheel`/CLI 打包能力。**重做建议**：在 Node 2 这类胜出节点之后接上 `co-package` 阶段，真正实现导师要求的“输入目标参数 → 自动优化 → 生成一键使用的组合优化包”。
