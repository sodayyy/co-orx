# Task Board (`CO-AutoResearch`)

> 所有 Agent（GPT/Codex、DeepSeek、Claude Code、Antigravity）在开始任务前检查本看板，认领任务时请更新状态并注明负责人，完成后在 `tasks/handoffs/` 留存交接记录。

## Done

- **[DONE]** **环境搭建与隔离工作区初始化**（Owner: Antigravity）
  - 配置 `C:\Users\yzj\.wslconfig`（16GB 内存上限 + `mirrored` 镜像网络 + `autoProxy`）。
  - 保留原有 `Ubuntu-24.04` 不受干扰，在 `E:\WSL\CO-Research` 新建隔离 WSL2 发行版 `CO-Research`。
  - 在 `CO-Research` 原生 ext4（`~/co-lean-env/mathlib_verify`）安装 `elan 4.5.0` 与 `leanprover/lean4:v4.37.0-rc1`，拉取 9133 个 `mathlib4` 预编译 `.olean` 缓存，`lake build` 实测 2.84s 通过。
  - 初始化 `E:\CO-AutoResearch`（软链 `~/CO-AutoResearch`）多 Agent 协作骨架。

- **[DONE]** **拆解 `alphaXiv/OpenResearch` (`orx v0.2.30`) 源码并跑通最小 CO 案例**（Owner: Antigravity）
  - 克隆 `alphaXiv/OpenResearch` 至 `refs/OpenResearch`，完成核心 crates、CLI 入口、SQLite Schema、Git 分支/Worktree、执行引擎及 `agent-skills` 机制拆解。
  - 架构拆解报告：[docs/reports/openresearch-teardown.md](../docs/reports/openresearch-teardown.md)。
  - 在 `CO-Research` 安装 `orx v0.2.30`，用纯 Python 30-city TSP 跑通 3 节点实验树（Baseline NN `545.1578` → NN+2-opt `475.0046` → Multi-start NN+2-opt `454.9826`），完整实录见 [docs/reports/orx-minimal-case-log.md](../docs/reports/orx-minimal-case-log.md)。

- **[DONE]** **对齐导师论文框架的 V2 架构设计与分阶段改造路线图**（Owner: Antigravity）
  - 结合导师 Notion 论文草稿（《复杂约束下组合优化 harness 研究》）与 `ORX 实验管理` 需求，完成图文并茂 V2 架构文档：[docs/architecture/orx-architecture-v2.md](../docs/architecture/orx-architecture-v2.md)。
  - 覆盖 `orx compute`、`orx create-experiment`（RL 示例 + 装箱规则映射）、`orx discover/paper/alphaxiv` 论文调研全链路，以及 Gate 1 → Gate 5 增量改造验收方案。

- **[DONE]** **独立提取 `orx v0.2.30` 源码基线并托管至 GitHub `sodayyy/co-orx`**（Owner: Antigravity）
  - 从 `refs/OpenResearch`（`alphaXiv/OpenResearch` `v0.2.30`，commit `5d30411`，MIT 协议）按编译依赖边界提取干净独立源码至 `E:\co-orx`（WSL2 软链 `~/co-orx`）。
  - 剥离上游 `.github/`、`e2e/`、`dist-workspace.toml`、`.agents/` 与多语言 `README.*.md`；完整保留 `src/`、`crates/`、`agent-skills/`、`ui/`、`demo/nanochat/`、`linux/`、`macos/`、`windows/`、`tests/`、`arc/`、`LICENSE` 并新增 `README.md`。
  - 推送初始提交 `2dd4e83` 至公开仓库 `https://github.com/sodayyy/co-orx`（`main` 分支），`cargo metadata --no-deps` 校验 6 个 workspace crate 全部解析正常（完整 `cargo build` 待下一步在 WSL2 或 E 盘缓存下执行）。

- **[DONE]** **WSL2 `CO-Research` 配置 Rust 工具链并从 `co-orx` 源码编通 `orx` 二进制**（Owner: Antigravity）
  - 在 WSL2 `CO-Research` 原生 ext4 安装 `build-essential`（GCC 13.3.0）、`pkg-config`、Rust `1.100.0`（`minimal` + `clippy` + `rustfmt`，与 `rust-toolchain.toml` 对齐），并配置 `rsproxy-sparse` Cargo 镜像。
  - 使用 `CARGO_TARGET_DIR=/home/yzj/co-orx-target` 在原生 ext4 目录冷编译 `cargo build --locked --bin orx`，耗时 **1m 42s**，零错误产出 `/home/yzj/co-orx-target/debug/orx`（目标目录 `2.6G`，未写入 C 盘或 `E:\co-orx` 工作区；原 `~/.local/bin/orx` 保持未动）。
  - 实测通过：`--version`（`orx 0.2.30`）、`skill`（内嵌 Skill 读取）、`projects`（SQLite 状态库读取），以及 `cargo test --locked -p orx-signals`（**83 passed, 0 failed**）。

- **[DONE]** **调研 `hexagonmath.org` 自动化数学证明发布流程**（Owner: Antigravity）
  - 实地核查 `hexagonmath.org` `/about`、OpenAPI `v1.13.0-beta`、`/mcp` 与 6 篇已发布样例：Hexagon 定位为面向 AI 辅助数学的预印本与溯源发布平台（不执行 Lean 4 或任何脚本，只编译 pdfLaTeX 并通过白名单外链对接 `Palomar` / `Prove2.me` / `Mathlib` / `Tau Ceti`）。
  - 提炼出对 `co-orx` 可复用的关键机制：`SourceTreeManifest` 角色分类 + SHA-256 绑定、幂等 API 提交流、论文/结果与形式化证书解耦挂载、结构化 AI Provenance（可直接对齐论文第 8 节）。

## In Progress / Todo

- **[TODO / Reserved - Slice 1]** **最小切片 1：跨源 Solver 融合探路**
  - 在 `co-orx` 新增轻量跨源适配入口（如 `orx solver` 子命令 + 统一解格式），先接 1 个已有内部方法（`boxpack-harness` 的 `block_search` / `constrained_ep`）+ 1 个老师点名的外部开源 solver（`fontanf/packingsolver` 或 `jerry800416/3D-bin-packing`），两者输出强制过 `boxpack-harness` 独立只读 Verifier，统一打成 `::orx::` 指标落进实验树。

- **[TODO / Reserved - Slice 2]** **最小切片 2：跨源 Lean 4 核验探路**
  - 在 `co-orx` 新增 `orx lean check` 子命令，拿 `boxpack-harness/lean/Parametric.lean`（外加 1 个调用 `Mathlib` 的小引理）验证「轻量分支源码 + `cp -al` 挂载 WSL2 共享 `mathlib4` 基座 + 只读 `Spec` 哈希锁 + `#print axioms` 审计 + `::orx::` 上报」。

## Reference（仅供参考，已撤出待办）

- **[REF - Gate 1]** **将 `Lean 4 + Mathlib4` 编译验证改造接入 `orx`（第一刀测试）**
  - 对接 `D:\Lean\boxpack\Boxpack.lean` 与 WSL2 `CO-Research` 共享只读 `mathlib4` `.olean` 基座，新增至少 1 个依赖 `Mathlib.Tactic` 的三维装箱承压/支撑引理。
  - 验证“分支只存轻量 `.lean` 源码（不进 `.lake`）→ 运行时自动挂载共享基座 → 秒级 `lake build` + 零 `sorry` 门禁 → `::orx::` 上报”。

- **[REF - Gate 2]** **`orx compute` 远程算力分发 + 远端 Lean/CO 实测**
  - 验证 SSH 远程端 `elan` + 预热 `mathlib4` 基座与 `orx exp run --backend ssh` 闭环。

- **[REF - Gate 3~5]** **独立只读 Verifier（L0~L4 三维装箱）→ 五维总开销账本 → 文献联动与一键求解包导出**
