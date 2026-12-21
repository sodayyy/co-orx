# `alphaXiv/OpenResearch` (`orx v0.2.30`) 源码架构拆解报告

> **拆解对象**：`refs/OpenResearch`（GitHub `alphaXiv/OpenResearch`，版本 `v0.2.30`）  
> **拆解目标**：摸清 `orx` 的 CLI 命令入口、Git worktree 实验树、SQLite 状态库、脱离宿主进程的执行引擎以及 `agent-skills` 机制，为重做一套**面向组合优化（CO）+ Lean 4 / Mathlib4 形式化验证**的科研/求解器合成系统提供架构蓝本。

---

## 1. 一句话总结

**OpenResearch (`orx`) 的本质不是“再造一个大模型 Agent”，而是一个由 Rust 编写的本地优先科研外骨骼（Local-First Harness）**：它用 `SQLite + Git Branch/Worktree + 守护进程监控 + 嵌入式 Web 面板 + 模块化 SKILL.md`，把 Claude Code、Codex、OpenCode、Cursor、Antigravity 等通用编程 Agent 统一纳入受控的实验树闭环。

---

## 2. 整体系统架构图

```mermaid
flowchart TD
    User["研究者 / Web UI (React 19 + Vite + @xyflow/react)"]
    subgraph Daemon["orx up 本地控制面 (Axum HTTP/SSE on 127.0.0.1)"]
        API["/api/* & /api/v2/* & /api/events (SSE)"]
        Engine["Run Engine (src/engine/runtime.rs + watch)"]
        HarnessMgr["Agent Harness 调度 (src/local/harness/)"]
        Store["SQLite 存储层 (orx.db, src/store.rs)"]
        Logs["纯文本追加日志 (run-logs/<runId>.log)"]
    end

    subgraph Agents["外部 Coding Agents (受控子进程 + 工作树隔离)"]
        CLI_Agents["Claude Code / Codex / OpenCode / Cursor / Antigravity"]
        Skills["注入上下文: SYSTEM_PROMPT.md + agent-skills/orx-*"]
        Worktree["隔离会话工作树 (<data>/worktrees/<projectId>/<sessionId>)"]
    end

    subgraph Exec["运行与信号层 (Crates)"]
        Keep["orx-keep (跨重启进程托管 + 进程树清理)"]
        Host["orx-host / orx-host-proto (launch.json 栅栏 + exit.json 不可变回执)"]
        Signals["orx-signals (折叠 ::orx:: JSON 行与正则指标)"]
        Backends["Compute Backends: local / ssh / slurm / k8s / modal / hf / ray / vercel / openresearch"]
    end

    User --> API
    CLI_Agents -->|调用 CLI / MCP| API
    API <--> Store
    API --> Engine
    HarnessMgr -->|写入 fresh SKILL.md + Playbook| Worktree
    HarnessMgr -->|spawn CLI| CLI_Agents
    Engine --> Keep
    Engine --> Host
    Host --> Backends
    Backends -->|stdout/stderr| Logs
    Logs --> Signals
    Signals --> Store
```

---

## 3. 仓库与 Workspace 结构拆解

根目录 `Cargo.toml` 定义了主二进制 `orx`（`openresearch-cli v0.2.30`）与 4 个核心子 Crate（另加测试支撑 `tests/support`）：

| 组件路径 | 职责说明 |
| :--- | :--- |
| `src/main.rs` | `clap` 命令行树定义与异步 `tokio::main` 分发入口 |
| `src/commands/` | 各子命令实现；其中 `src/commands/up.rs` 与 `up/api_v2.rs` 是本地 Axum 服务入口 |
| `src/store.rs`, `src/store/` | `rusqlite`（静态编译 bundled SQLite）状态库、表结构迁移与消息/唤醒队列 |
| `src/local/` | 本地项目（`projects.rs`）、实验节点（`experiments.rs`）、Git 封装（`git.rs`）、Skill 注入（`agent_skills.rs`）与各 Agent 适配层（`harness/`） |
| `src/engine/` | 异步 Run 生命周期状态机、提交栅栏（`submit.rs`）、恢复（`reconcile.rs`）、Watcher 巡检（`watch/`）与各后端适配器（`adapters/`） |
| `src/plane/local_plane.rs` | CLI 与 `orx up` 守护进程的桥接层（部分读操作直读 SQLite，写/运行操作通过 `ApiClient::discover()` 走本地 HTTP/SSE） |
| `crates/orx-keep/` | 独立进程托管器：负责在 `orx up` 重启/升级后继续保活子进程，并在 Stop 时彻底清理整棵进程树 |
| `crates/orx-host/` & `crates/orx-host-proto/` | 远端与本机通用的执行包装协议：冻结了 `launch.json`、`started`、`wrapper.json`、`exit.json` 等文件级原子契约 |
| `crates/orx-signals/` | 零外部依赖日志折叠器：解析 `::orx:: {...}` 结构化信号与正则规则，限制快照体积（`MAX_SNAPSHOT = 16 MiB`） |
| `agent-skills/` | 15 个可独立加载的 `orx-*` 领域 Skill 包（在 `build.rs` 编译期嵌入二进制） |
| `ui/` | React 19 + TypeScript + Vite + TanStack Router/Query + `@xyflow/react`（实验树拓扑图）前端，打包后通过 `rust-embed` 内嵌进 `orx` 二进制 |

> **关键工程启示**：`orx` 使用 `rustls` + `rusqlite(bundled)` + `ruzstd`，几乎零系统动态库依赖，能直接编译出单文件静态 `musl` Linux 二进制，这也是它部署极轻量的原因。

---

## 4. `orx` CLI 命令入口全景（`src/main.rs`）

### 4.1 面向用户与 Agent 的核心命令

| 命令组 | 代表子命令 | 底层机制（直读库 vs 走 `orx up` HTTP） | 核心作用 |
| :--- | :--- | :--- | :--- |
| **项目管理** | `orx projects`, `orx project view/edit/share/import/create/unpublish` | `view/edit` 直操作 `Store` | 注册/查看项目、设置默认 `--run-command`、导出 `.orx` 压缩包 |
| **实验树** | `orx create-experiment`, `orx exp status/desc/move/archive/unarchive/delete` | 直操作 `Store` + `git` | 创建/调整实验节点、分叉 `orx/<slug>` 分支、管理父子谱系 |
| **实验执行** | `orx exp run`, `orx exp cancel/revise/flag/abandon/wait`, `orx runs` | **必须走 `orx up` (`/api/v2/*`)** | 提交运行、强制取消、SSE 等待完成、Watcher 异常标志仲裁 |
| **观测与证据** | `orx logs <runId>`, `orx metrics <runIds...>`, `orx tensorboard`, `orx exp view set/get/show/check` | `run-logs/*.log` + `orx-signals` | 查看日志摘要、采样 Trackio/信号曲线、校验自定义视图与正则 |
| **控制面服务** | `orx up`, `orx serve` | 启动 Axum 守护进程 | `orx up` 启动完整本地控制台（默认端口 4791）与 Run Engine |
| **Skills 与接入** | `orx skill [name]`, `orx install-skills [--full]`, `orx instructions`, `orx agents` | 读取内嵌 `agent-skills/` | 输出或安装 `SKILL.md` 到 Claude/Codex/Cursor/OpenCode/Antigravity |
| **文献与平台** | `orx discover`, `orx paper`, `orx alphaxiv`, `orx compute`, `orx instance`, `orx ssh-key`, `orx milestone` | 调用外部文献 API / 云厂商 / 记录里程碑 | 查 alphaXiv/OpenAlex/bioRxiv/PubMed，管理算力节点 |

### 4.2 隐藏的内部 Hook / MCP 通道（`hide = true`）
- `orx mcp`（别名 `mcp-gate`）、`orx antigravity-gate`、`orx alphaxiv-mcp`：stdio MCP 服务，向 Agent 暴露权限桥接、子 Agent 委派（`delegate`/`chats`）与 `request_env`。
- `orx plan-gate`：Claude Code Plan Mode 的 `PreToolUse` hook，白名单放行只读 `orx` 检查命令（`command_is_readonly`）。
- `orx publish-branch`、`orx remote-host`、`orx invocation-gate`：后台发布与持久化远程主机辅助入口。

---

## 5. 核心机制深度拆解

### 5.1 数据存储与 SQLite 表结构（`src/store.rs`）

数据目录优先级：`$ORX_DATA_DIR` > `settings.json` 中的 `dataDir` > `$XDG_DATA_HOME/openresearch` > `~/.local/share/openresearch`。核心状态存储在 `orx.db`，而原始 stdout/stderr 日志拆分为纯追加文件 `run-logs/<runId>.log`，避免高并发写日志锁死数据库。

核心表设计如下：
1. **`local_projects`**：记录本地项目 `id`、`name`、`slug`、`baseline_branch`（默认 `'main'`）、`repo_path`、`run_command`（项目级默认运行命令）、`paper_id`。
2. **`local_experiments`**：实验树核心表！包含 `id`、`project_id`、`parent_experiment_id`（`NULL` 即为 root/baseline）、`slug`、`branch_name`（格式 `orx/<slug>`）、`title`、`description`、`run_command`、`chat_session_id`、`archived`，唯一键 `(project_id, slug)`。
3. **`runs`**：每次运行记录 `id`、`experiment_id`、`project_id`、`status`、`backend_json`、`command`、`created_at`、`updated_at`、`ended_at`、`exit_code`。
   - **状态机约束（`RunStatus`）**：`starting` → `running` → 终态 `{done, failed, cancelled, lost}`，一旦进入终态不可逆转。
4. **监控与通知表族**：`run_monitor_state` / `run_monitor_events`（运行阶段与自动停止规则）、`watch_looks` / `watch_look_runs`（LLM Watcher 巡检记录）、`run_notices` / `flag_wakes` / `chat_run_wakeups`（运行结束或异常时主动唤醒对应 Agent 会话）。
5. **多会话与子 Agent 协同表族**：`chat_sessions`、`chat_messages`、`chat_turns`、`chat_delegates`、`chat_subscriptions`、`chat_turn_leases`。

### 5.2 Git 分支实验树与 Worktree 隔离（`src/local/experiments.rs`, `src/local/git.rs`）

`orx` 对 Git 的用法非常克制而巧妙，**区分了“实验代码节点”和“Agent 编辑工作区”两层**：

1. **实验节点 = `orx/<slug>` 分支（不可变快照思想）**
   - 创建实验（`create_experiment`）时，通过 `git branch --no-track orx/<slug> <parent_branch>` 从父节点（或根节点的 `baseline_branch`）分叉新分支。
   - **运行命令继承**：显式传入 `--run-command` > 父节点 `run_command` > 项目默认 `run_command`。
   - **提交快照运行**：`orx exp run` 不是直接跑工作区里的未提交脏文件，而是基于分支的最新 commit 归档/快照执行（`commit_sha` 写入 `runs` 记录）。
   - **四大铁律（`agent-skills/orx-experiment-tree/SKILL.md`）**：
     1. 节点一旦有运行给出有效结果，就**冻结其代码**，新想法必须 `create-experiment --parent` 开子分支；只有崩溃/OOM 等无效运行才允许原地修复重跑。
     2. Run Command 与环境是固定契约，不允许通过改命令行参数“作弊”。
     3. 只能通过提交分支代码差异来体现假设。
     4. 树向下生长：同层 sibling 做平行消融，选出 winner 后再向下开子节点。
2. **Agent 工作区 = `<data>/worktrees/<projectId>/<sessionId>`**
   - 每个 `orx up` 会话分配一个独立的 `git worktree`，确保多个并发 Agent 或旁路对话在同一仓库上修改不同实验分支时磁盘互不踩踏。

### 5.3 执行引擎与信号协议（`crates/orx-host-proto/FROZEN.md`, `orx-keep`, `orx-signals`）

- **提交幂等与防重放（At-most-once Fence）**：执行目录内使用 `launch.lock` 排他锁，写入不可变的 `launch.json`（含 `LaunchIntent` 摘要 `digest`），并在 spawn 前以 `O_EXCL + fsync` 落盘 `started` 文件。只要 `started` 存在，即使控制面崩溃重启也绝不重复拉起同一 Run，而是通过 `wrapper.json`（`node + boot_id + pid + starttime`）重连或回收。
- **结构化日志信号（`::orx::` 协议）**：不强迫业务代码接复杂的 Python SDK，只需在 stdout 打印 `::orx:: {"step":10,"m":{"loss":1.23}}` 或 `{"phase":"eval","row":"tasks","m":{...}}`（`agent-skills/orx-experiment-runs` 提供零依赖 `orx_run.py` 辅助脚本）。Rust 端 `orx-signals` 增量扫描 `log` 文件并产出平滑进度与指标快照。

### 5.4 Coding Agents 与 `agent-skills` 集成机制（`src/local/harness/`, `src/local/agent_skills.rs`）

`orx` 通过统一 trait `Harness` 适配 5 大客户端：`claude-code`、`codex`、`opencode`、`cursor`、`antigravity`，核心能力分三块：
1. **指令注入（`SYSTEM_PROMPT.md`）**：运行时渲染 `{name}`, `{id}`, `{artifacts}`, `{project_state}` 占位符，分别通过各自原生通道喂入（Claude Code 用 `--append-system-prompt-file`、Codex 用 `developerInstructions`、OpenCode 用 `instructions`）。
2. **零漂移 Skill 刷新（`ensure_session_skills`）**：每次启动/恢复会话时，将内嵌的 14 个 `SkillSet::Local` 模块直接覆写到该会话 worktree 下的 `.claude/skills/`、`.agents/skills/`、`.opencode/skills/` 或 `.cursor/skills/`，保证 Agent 自动发现且永不过期。
3. **跨 Agent 交互式引导（`orx install-skills`）**：不在 `orx up` 中运行时，也可把薄垫片或完整 `agent-skills` 安装到用户全局目录，让任意外部终端里的 Codex/Claude Code 通过 `orx skill <name>` 按需懒加载文档。

---

## 6. 面向“组合优化 + Lean 4”重做的架构借鉴与改造清单

结合导师“**实验树可复用、整体重做、后续打包 Lean + mathlib、输入目标参数一键生成组合优化包**”的要求，建议如下取舍：

| 模块 | `OpenResearch (orx)` 现状 | 对我们新系统（暂称 `OptX`）的改造决策 |
| :--- | :--- | :--- |
| **实验树与 Git Worktree** | `local_experiments` + `orx/<slug>` 分支 + `worktrees/<project>/<session>` | **直接复用思想，轻量化重做**：保留“父子分支树 + 节点冻结 + worktree 隔离”，去掉冗余的多租户/计费/Overleaf 表 |
| **不可变契约与防作弊** | 只固定 `run_command`，未限制脚本篡改指标输出 | **必须重做（核心增强）**：将 **独立 Verifier 与隐藏测试集** 从工作分支隔离（只读挂载/哈希校验），防止优化 Agent 修改评测脚本或虚报可行性 |
| **评估指标与信号协议** | `::orx::` 偏 ML 训练的 loss/step/TensorBoard | **必须重做为 CO 专用**：原生记录 **可行性（Feasibility 100% 红线）× Primal Integral (Anytime AUC) × 最优 Gap × 跨规模时间剖面** |
| **Lean 4 + Mathlib4 集成** | 无形式化验证支持 | **核心新增模块**：① 多 worktree **共享只读 `mathlib4` `.olean` 预编译基座**（避免每个分支占用 ~8GB 并重编）；② 接入常驻 **Lean REPL / Pantograph** 实现毫秒-秒级引理/下界证明校验；③ 打包时通过 Docker 分层或锁死 `lean-toolchain` 交付 |
| **多 Agent 协作适配** | 偏单主对话 + `delegate` 子对话，强绑定 `orx up` 面板 | **解耦适配**：同时支持无头 CLI 模式（直接喂给外部 **GPT/Codex、DeepSeek、Claude Code、Antigravity** 协同）与轻量看板，支持 `AGENTS.md` + CO/Lean 专属 `SKILL.md` |
| **最终交付形态** | 停留在实验日志、报告和 LaTeX 论文 | **核心新增模块（Packager）**：胜出分支一键编译/封装为标准 Python 包（`pyproject.toml` + 可选 Rust/C++ 加速内核）或独立 CLI + Solver Card |
