# 项目交接与深度推演底稿：CO-AutoResearch / `co-orx`（面向 Astra）

> **交接日期**：2026-12-22  
> **交接方向**：Antigravity → Astra  
> **文档用途**：汇总当前科研背景、目标定义、已完成的工程/调研成果、全部产物精确位置、现有架构思路与硬性护栏，供 Astra 在完整上下文下推演设计方案、暴露盲区并规划最小可验证落地路径。  
> **执行原则（导师明确要求）**：一步步来，有小的中间结果就抛出来沟通，不硬钻进去；先改通/测通一个最小切片，再决定下一刀。

---

## 1. 项目背景与核心研究问题

### 1.1 科研主线（对齐导师 Notion 论文草稿）
- **论文草稿**：《复杂约束下组合优化 harness 研究》  
  URL：`https://aillm.notion.site/harness-41bc869cf7b98007a7f7da0ce30abba0`
- **研究场景**：物流领域的**多车型三维装箱与货物分配**（不含车辆路径规划）。
- **核心科学问题**：
  - 不是单纯“再设计一个更强的三维装箱求解算法”，而是解决**规则变化驱动的自动算法复用与适配**：
  - 当**开发与调试阶段未预设的新物流规则**（新计费规则、新装载限制、新作业要求，适配时明确给出规则定义与独立核验依据）出现时，如何借助 harness 自动识别已有方法中**哪些可复用、哪些必须改**，在**有限总体资源预算**内动态决定参数调整、方法切换、局部修补、多方法组合或从零重写，并依据执行反馈持续改进。
- **导师凝练的 3 个创新点**：
  1. **规则变化驱动的算法复用与适配机制**：建立规则变化与数学模型、解表示、搜索算子及求解流程之间的影响关联，识别已有方法的适用边界，自动选择复用、局部修补或新策略生成。
  2. **面向总体开销的反馈驱动优化策略**：联合利用方案质量、分层违规信息与资源消耗，在有限预算下统筹“规则适配 + 模型调用 + 算法执行 + 独立核验 + 失败重试”总账，避免单次求解变快但整体适配成本上升。
  3. **面向未预设规则的适配能力评测方法**：区分参数适应、已有规则新组合、新增逻辑规则三类变化，坚持开发规则与测试规则分离、独立核验、等预算对比 4 类策略（固定算法 / 预设方法选择 / 直接从零生成 / 复用已有方法适配）。
- **文献定位（草稿第 2 节）**：动态约束优化、RAGDyS（自然语言新约束改既有调度模型与代码）、CHECKMATE（IJCAI 2026，代码演化 + 独立核验 + 质量与运行开销反馈）、OptiCycle / OptiState（持续执行环境与状态保留支持迭代修正）。

### 1.2 已定稿的统一数学模型（草稿第 3.1–3.2 节）
- **双目标帕累托前沿**（已从早期固定车费升级为“起步价 + 按重计费”）：
  $$N(\xi) = \sum_{j \in V} u_j(\xi), \qquad C(\xi) = \sum_{j \in V} \left[ b_j u_j(\xi) + c_j m(\xi_j) \right], \qquad \min_{\xi \in \mathcal{F}_\ell(\mathcal{D}, \theta)} \big(N(\xi), C(\xi)\big)$$
  其中 $b_j \ge 0$ 为车辆起步价（元），$c_j \ge 0$ 为单位重量运费（元/kg），$u_j(\xi) \in \{0,1\}$ 为车辆启用状态，$m(\xi_j)$ 为单车总载重，每件货物必须恰好分配至一辆车。
- **几何方案表示**：明确对齐开源库 `fontanf/packingsolver` 的轴对齐长方体表示：
  $$\xi_j = \{ (i, x_i, y_i, z_i, r_i) : \text{货物 } i \text{ 装在车辆 } j \}, \qquad r_i \in \{1,2,3,4,5,6\}$$
  六种姿态依次为 $(L,W,H),(W,L,H),(L,H,W),(H,L,W),(W,H,L),(H,W,L)$。
- **参数化物理与作业约束** $\theta = (\alpha, p, \delta, \rho, \kappa)$ 与 **五层嵌套可行域** $\mathcal{F}_\ell(\mathcal{D},\theta) = \mathcal{F}_{\text{geo}}(\mathcal{D}) \cap \bigcap_{k=0}^\ell \mathcal{G}_k(\mathcal{D},\theta)$（满足单调包含 $\mathcal{F}_{\ell+1} \subseteq \mathcal{F}_\ell$）：
  - **L0**：全部货物分配、合法姿态、车厢边界、不重叠、车辆载重上限。
  - **L1**：L0 + 非落地货物有正面积直接支撑（$S_i > 0$）。
  - **L2**：L1 + 非易碎件底面支撑比例 $S_i \ge \alpha A_i$ + 易碎件单层不可堆叠且完全贴合底面/标准件顶面。
  - **L3**：L2 + 定向件仅允许原始姿态 + 上层货物重心（均匀密度几何中心）投影不超出下层接触支撑范围。
  - **L4**：L3 + 按接触面积比例自顶向下链式载荷传递 + 顶面平均外载上限 $Q_i \le p A_i$ + 顶部预留间隙 $\delta$。
- **论文当前空白节（即工程产出缺口）**：第 4 节（数据来源与处理）、第 6 节（结果分析与验证）、第 7 节（结论与局限）、第 8 节（AI 使用说明）目前为空；第 5 节挂有 `ORX 实验管理` 子页。

### 1.3 导师近期具体工程指令（2026-12-18）
1. 单独抠出 `alphaXiv/OpenResearch` (`orx`) 源代码，独立托管在个人 GitHub 账号 `sodayyy` 上（**已完成**）。
2. 后续尝试将一些 **solver（求解器）** 融合进 `orx`。
3. 研究如何将 **Lean 4 / Mathlib4** 及其他**跨源/异构工具链**整合进 `orx`。
4. 调研 **`https://hexagonmath.org/`** 的自动化数学证明发布流程（**已完成**）。
5. 节奏铁律：**一步步来，有小的中间结果就抛出来沟通，不硬钻进去**。

---

## 2. 我们要干什么 & 最终要做成什么东西

### 2.1 短期目标（当前阶段）
把独立托管的 `sodayyy/co-orx`（基于 `orx v0.2.30` Rust 源码）改造成一套**面向组合优化 + Lean 4 的轻量化跨源实验底座**：
- 复现与融合多种不同结构的外部/内部三维装箱求解器（均强制通过同一套独立只读 Verifier 判定可行性与目标值）；
- 跑通 Lean 4 / Mathlib4 跨源共享缓存秒级增量核验与防作弊门禁；
- 以最小可运行切片逐个验证并向导师同步。

### 2.2 中长期终极形态
构建一套**自动化组合优化科研与求解器合成底座**：
- **输入**：优化目标（含多目标帕累托）、约束规格（含开发期未预设的新规则）、实例数据与预算限制。
- **过程**：多 Agent（Codex / Claude Code / DeepSeek / Antigravity / Astra 等）在 `co-orx` 实验树（Git 分支血缘 + SQLite 状态库 + 守护进程托管）下协同运行——自动检索文献与候选 solver → 决定复用/修补/组合/重写 → 独立只读 Verifier 核验数值解 → Lean 4 核验规则级性质/有效下界/单调性 → 记清全流程总体开销账本。
- **输出**：
  1. 可审计、可复现的帕累托前沿实验证据与结构化 AI 溯源记录（可直接对接论文第 6、8 节或 Hexagon 式归档规范）；
  2. **一键打包可独立使用的组合优化求解包**（含求解器、独立校验器与 Solver Card）。

---

## 3. 已经做了什么（附实测验证证据）

### 3.1 隔离计算环境与 Lean 4 / Mathlib4 免重编译基座（已完成）
- **宿主机与 WSL2 配置**：
  - `C:\Users\yzj\.wslconfig`：`memory=16GB`、`networkingMode=mirrored`、`autoProxy=true`（自动继承宿主机代理）。
  - 独立 WSL2 发行版 `CO-Research`（Ubuntu 24.04 LTS，用户 `yzj`，虚拟盘位于 `E:\WSL\CO-Research\ext4.vhdx`，可用空间 943 GB；原 D 盘 `Ubuntu-24.04` 未受影响）。
- **Lean 4 + Mathlib4 基座**：
  - 位于 `CO-Research` 原生 ext4：`~/co-lean-env/mathlib_verify`。
  - 工具链：`elan 4.5.0`、`leanprover/lean4:v4.37.0-rc1`，已完整拉取 9,133 个官方预编译 `.olean` 缓存（~7.9 GB），增量 `lake build` 实测 **2.84 秒**。
- **Rust 编译工具链（`CO-Research` 原生 ext4）**：
  - `gcc 13.3.0`（`build-essential` + `pkg-config`，清华 Ubuntu 源）、`rustc 1.100.0` + `cargo 1.100.0`（`minimal` + `clippy` + `rustfmt`，与 `co-orx/rust-toolchain.toml` 对齐）、Cargo 已配 `rsproxy-sparse` 源。

### 3.2 `alphaXiv/OpenResearch` (`orx v0.2.30`) 拆解与最小 CO 实测（已完成）
- 浅克隆 `alphaXiv/OpenResearch` 至 `E:\CO-AutoResearch\refs\OpenResearch`（`.gitignore` 忽略）。
- 完成源码架构拆解：CLI（`src/main.rs`, `src/commands/`）、SQLite 状态库（`src/store.rs`）、Git 分支实验树与 Worktree 隔离（`src/local/`）、Run Engine 与 10 类算力后端（`src/engine/`, `src/compute.rs`）、子 crate（`orx-keep`, `orx-host`, `orx-host-proto`, `orx-signals`）、15 个编译期内嵌 `agent-skills/` 与嵌入式 React UI（`ui/`）。
- 在 `CO-Research` 使用官方预编译 `orx v0.2.30`（`~/.local/bin/orx`，已 `orx telemetry off`）跑通 30-city TSP 3 节点实验树：Baseline NN `545.1578` → NN+2-opt `475.0046` → Multi-start NN+2-opt `454.9826`。

### 3.3 独立抠出 `orx` 源码建仓 `sodayyy/co-orx` 并自编译通过（已完成）
- **提取边界（方案 A）**：以 `alphaXiv/OpenResearch v0.2.30`（commit `5d30411`，MIT 协议）为基线，提取至独立目录 `E:\co-orx`（WSL2 软链 `~/co-orx`）。
  - **剥离**：`.github/`（5.5 MB）、`e2e/`、`dist-workspace.toml`、`.agents/`、上游 `AGENTS.md`/`CLAUDE.md`、10 份多语言 `README.*.md`。
  - **保留**：`src/`、`crates/`、`agent-skills/`、`agent-playbook/`、`ui/`、`tests/`、`arc/`、`LICENSE`（MIT）以及编译期静态扫描确认被 `include_str!`/`include_bytes!`/`rust-embed` 硬引用的 `demo/nanochat/`、`linux/`、`macos/`、`windows/`、`SYSTEM_PROMPT.md`、`SKILL.md`；新增 `README.md`，并在 `.gitignore` 预先排除 `.lake/` 与 `lake-packages/`。
- **GitHub 托管**：公开仓 `https://github.com/sodayyy/co-orx`（`main` 分支，初始提交 `2dd4e83`，1,252 个文件）。
- **源码自编译实测**：
  - 在 WSL2 `CO-Research` 执行 `CARGO_TARGET_DIR=/home/yzj/co-orx-target cargo build --locked --bin orx`，冷编译 **1m 42s** 零报错零警告，产出 `/home/yzj/co-orx-target/debug/orx`（目标目录 `2.6G` 全在原生 ext4，`E:\co-orx` 保持 0 未追踪文件）。
  - 冒烟测试：`--version`（`orx 0.2.30`）、`skill`（内嵌 Skill 读取）、`projects`（bundled SQLite 打开查询）全部通过。
  - 单元测试：`cargo test --locked -p orx-signals` → **83 passed, 0 failed**。

### 3.4 三大外部/既有参考资产全面盘点（已完成）

#### (A) 既有项目 `sodayyy/boxpack-harness`（高复用领域内核）
- **独立 L0–L4 Verifier**：`src/constraints.py`、`src/solution_io.py`、`experiments/verify_witness_exact.py`、`data/items.csv`、`data/trucks.csv`。严格遵守“能力分离”，只读解文件与独立 CSV 规格表，不调求解器函数，已含 `chain_area_v1` 接触面积链式传力（注：主校验用了浮点 `EPS=1e-9`，精确核验口径在 `verify_witness_exact.py`）。
- **内部 Solver 家族（4 种结构）**：`src/constrained_ep.py`（逐件 EP 多排序）、`src/block_search.py`（无帽柱块 / 压力感知带帽块）、`src/mixed_blocks.py`（混合车队块构造）、`experiments/exact_constrained.py`（小规模整数网格精确参考）。
- **外部作者 Solver 适配规范**：`experiments/adapt_guesser_output.py` 与 `experiments/adapt_metasolver_output.py`。不改作者源码，严格绑定规范输入 → 清洗输出 → 按物理尺寸/姿态反推 ID → 送入独立 Verifier 交叉核对。
- **规则适配 + 哈希冻结原型**：`research/2026-11/fee-frontier-pilot/`。已实现 `protocol.json`、`manifest.json`（SHA-256 冻结）、`fixed/preset/cold/reuse` 四策略原型、独立进程回执与只读 `verify` 重放。
- **Lean 4 参数内核**：`lean/Boxpack.lean` + `lean/Parametric.lean`（锁 `v4.36.0-rc2`，无 Mathlib）。含 4 个算术容量声明 + 8 个基于核心 `Rat` 的参数单调性/双目标下界定理，自带 `#print axioms` 审计且无 `sorry`（诚实限定为算术与抽象参数阈值，不含完整三维几何证明）。

#### (B) 导师 Notion《三维装箱开源项目调研》（候选外部 Solver 池）
URL：`https://aillm.notion.site/748c869cf7b9824d8b4201c8a5adcae7`（调研 12 个仓库，给出 5 类 harness 候选）：
1. **低成本 Python 启发式基线**：`enzoruiz/3dbinpacking`（`py3dbp`）
2. **带支撑规则的可修改 Python 基线**：`jerry800416/3D-bin-packing`（同名 `py3dbp` 需锁仓/锁版本；`loadbear` 非严格跨层传力）
3. **专用 C++ 几何优化基线**：`fontanf/packingsolver`（论文 3.1.2 已采用其轴对齐表示；支持多容器与最小成本，但传力等物理约束需适配或解后修复）
4. **工业约束与核验参考**：`skjolber/3d-bin-container-packing`（Java，含 LAFF/组合装箱器与可插拔 controls）
5. **学习型基线候选**：`GOPT`、`Online-3D-BPP-PCT`，以及离线设定最接近本题、带 Rust 核心 + Python 绑定的 `One4Many-StablePacker`（`chaojihetao/3dbpp`，IJCAI 2026）
- **导师硬规矩**：所有外部 solver 必须统一输出 `(货物—车辆分配, 坐标, 姿态)`，交由同一个独立核验器判可行性并统一计算 $(N, C)$。

#### (C) `https://hexagonmath.org/` 实地调研（`OpenAPI v1.13.0-beta`）
- **核心真相**：Hexagon 是面向 AI 辅助数学/TCS 的**预印本与溯源发布平台**，**不是** Lean 4 编译核验器。`/about` 与 OpenAPI 规范明确规定：不接收 Lean 源码包、**永不执行任何 Lean 或 `anc/` 下的脚本**，仅在隔离编译核里跑 pdfLaTeX，并通过白名单外链对接外部形式化注册表（实测全站 6,088 篇中：`Palomar` 324 篇、`Prove2.me` 17 篇、`Mathlib commit` 11 篇、`Tau Ceti` 0 篇）。
- **4 个高价值可复用工程机制**：
  1. **发布/编排层与重型验证执行层彻底解耦**（验证在外部/专用执行器完成，主仓只挂轻量元数据与不可变外链/回执）；
  2. **`SourceTreeManifest` 7 类文件角色 + 沙箱解包 + SHA-256 绑定**（`entry-point` / `compilation-input` / `retained-unused` / `ancillary` / `formal-artifact` / `archive-evidence` / `generated`）；
  3. **论文/数值结果与形式化证明证书解耦追加**（发布后可通过 `PUT /api/v1/works/{id}/formalizations` 不升版本号单独补挂/更新 Lean 认证链接，带审计）；
  4. **正交 AI Provenance 模型**（`authorshipMode` × `humanUnderstanding` × `aiSystems` × `anc/AI_provenance.txt`）+ 只读 MCP Server（`/mcp`）+ arXiv 兼容 Atom API（`/api/query`）+ 幂等写入 REST API（`Idempotency-Key`）。

---

## 4. 全部产物与环境精确路径索引

| 类别 | 名称 | 精确位置 / URL | 说明 |
| :--- | :--- | :--- | :--- |
| **独立改造源码仓** | `co-orx`（本地） | `E:\co-orx`（WSL2 软链 `~/co-orx`） | 干净可编译的 `orx v0.2.30` 源码基线，初始提交 `2dd4e83` |
| **独立改造源码仓** | `co-orx`（GitHub） | `https://github.com/sodayyy/co-orx` | Public，`main` 分支已同步 |
| **自编译产物** | `orx` debug 二进制 | WSL2 `CO-Research`: `/home/yzj/co-orx-target/debug/orx` | Rust `1.100.0` 编译（1m 42s），`orx-signals` 83 单测全过 |
| **研究总控协作仓** | `CO-AutoResearch` | `E:\CO-AutoResearch`（WSL2 软链 `~/CO-AutoResearch`） | 含 `AGENTS.md`、任务板、拆解报告、架构图与 Ducktor 决策日志 |
| **任务看板** | `BOARD.md` | `E:\CO-AutoResearch\tasks\BOARD.md` | 当前进度与已保留的最小切片 1、2（原 Gate 1–5 已撤出待办仅作参考） |
| **决策与经验日志** | `.duck/` | `E:\CO-AutoResearch\.duck\decisions.md`, `notebook.md` | 记录关键决策与工程避坑原则 |
| **`orx` 源码拆解** | Teardown 报告 | `E:\CO-AutoResearch\docs\reports\openresearch-teardown.md` | `orx v0.2.30` 全模块拆解 |
| **TSP 最小实录** | Minimal Case Log | `E:\CO-AutoResearch\docs\reports\orx-minimal-case-log.md` | 30-city TSP 3 节点实验树实测与 5 大改造痛点 |
| **早期架构参考** | V2 蓝图（参考） | `E:\CO-AutoResearch\docs\architecture\orx-architecture-v2.md` | 早期构想与配图（仅作参考，不作死板排期） |
| **上游参考源码** | `OpenResearch` | `E:\CO-AutoResearch\refs\OpenResearch` | `alphaXiv/OpenResearch` 浅克隆（`.gitignore` 忽略） |
| **Lean 4 共享基座** | `mathlib_verify` | WSL2 `CO-Research`: `~/co-lean-env/mathlib_verify` | `lean4:v4.37.0-rc1` + 9,133 `.olean` 缓存，增量编译 2.84s |
| **既有装箱仓** | `boxpack-harness` | `https://github.com/sodayyy/boxpack-harness` | 独立 L0–L4 Verifier、4 种内部 solver、Guesser/Metasolver 适配器、Lean 内核、`fee-frontier-pilot` |
| **早期纯 Lean 文件** | `Boxpack.lean` | `D:\Lean\boxpack\Boxpack.lean` | 早期无 Mathlib 算术下界引理 |
| **导师论文主稿** | Notion | `https://aillm.notion.site/harness-41bc869cf7b98007a7f7da0ce30abba0` | 论文框架、数学模型、参考文献 |
| **导师开源调研** | Notion 子页 | `https://aillm.notion.site/748c869cf7b9824d8b4201c8a5adcae7` | 12 个三维装箱开源库与 harness 候选选型表 |
| **ORX 架构笔记** | Notion 子页 | `https://aillm.notion.site/ORX-429c869cf7b980158f1cd32bfdec264d` | `orx` 架构与改造构想汇报页 |

---

## 5. 目前核心架构想法、工程思路与硬护栏

### 5.1 核心统一抽象：把“Solver 融合”与“Lean 4 跨源整合”做成同构机制
原生 `orx` 的 `SourceSnapshot::create`（`src/compute.rs`）默认每次运行只把当前实验分支打成单个 `.tar`。面对组合优化 Solver 和 Lean 4，如果硬塞进单一分支或主二进制，会撞上“依赖膨胀、`.lake` 快照爆炸、Agent 篡改 Verifier/Spec”三堵墙。

因此当前核心思路是：**初期不碰 `orx` 复杂的 SQLite Schema、`orx-host-proto/FROZEN.md` 冻结协议与前端 UI**，而是用同一套轻量跨源机制把两者统一起来：

1. **声明式跨源清单（如项目级 `co-orx.toml` + `SourceTreeManifest` 思想）**：
   - 显式声明外部只读源与文件角色 + SHA-256 校验：
     - **Solver 源**：内部方法（`boxpack-harness`）或外部开源库（`fontanf/packingsolver`、`py3dbp`、`skjolber`、RL 模型），声明调用入口、时间预算与随机种子参数；
     - **Verifier / 数据集源**：独立只读 L0–L4 校验器（`boxpack-harness` 精确核验口径 + 起步价/按重计费目标）与只读实例集；
     - **Lean 4 源**：WSL2 共享只读 `mathlib4` `.olean` 基座路径、`lean-toolchain` & `lake-manifest.json` 哈希、只读 `Spec.lean`。
2. **轻量分支 + 运行时只读注入 / 硬链接快照**：
   - 实验分支永远只存轻量代码（solver 补丁/适配代码、或几 KB 的 `Proof.lean`）；
   - Lean 运行时通过 `cp -al` 硬链接共享基座到隔离临时目录实现秒级增量编译；Solver 运行后由独立 Verifier 强制复核标准解文件（`solution.json`）。
3. **原生 CLI 门禁子命令 + `::orx::` 标准信号 + 内嵌 `agent-skills/`**：
   - 新增 `orx solver`（执行 → 独立 Verifier 核验 → 归一化 `::orx::` 输出 `feasible`/`N`/`C`/`gap`/`violation_vector`/`wall_time`）与 `orx lean check`（哈希锁 `Spec.lean` → `lake build` → `#print axioms` 审计 → 输出 `lean_ok`/`axioms_clean`/`build_sec`）；
   - 新增内嵌 `agent-skills/orx-solver/` 与 `agent-skills/orx-lean/`，编译进 `co-orx` 二进制，任何外部 Coding Agent 都可直接调用；
   - 借鉴 Hexagon：数值实验节点冻结后，允许独立挂载/更新 Lean 形式化验证回执与结构化 AI Provenance（对齐论文第 8 节）。

### 5.2 已保留的两个最小探路切片（待排序与细化）
- **最小切片 1（跨源 Solver 融合探路）**：在 `co-orx` 中新增轻量跨源适配入口（如 `orx solver` 子命令 + 统一解格式），先接 1 个已有内部方法（`boxpack-harness` 的 `block_search` / `constrained_ep`）+ 1 个导师点名的外部开源 solver（`fontanf/packingsolver` 或 `jerry800416/3D-bin-packing`），两者输出都强制过 `boxpack-harness` 独立只读 Verifier，统一打成 `::orx::` 指标落进实验树。
- **最小切片 2（跨源 Lean 4 核验探路）**：在 `co-orx` 中新增 `orx lean check` 子命令，拿 `boxpack-harness/lean/Parametric.lean`（外加 1 个调用 `Mathlib` 的小引理）验证「轻量分支源码 + `cp -al` 挂载 WSL2 共享 `mathlib4` 基座 + 只读 `Spec` 哈希锁 + `#print axioms` 审计 + `::orx::` 上报」。

### 5.3 必须遵守的 5 条硬护栏
1. **磁盘红线**：C 盘与 D 盘空间吃紧，所有新项目、Cargo 缓存/构建目录、大文件一律放 **E 盘** 或 WSL2 `CO-Research` 原生 ext4（`E:\WSL\CO-Research\ext4.vhdx`）。
2. **双文件系统编译铁律**：严禁在 `/mnt/e/` 跨盘运行 `lake build` 或放 `.lake/` / Cargo `target/`；Lean 项目必须先确保 `lake exe cache get` 成功或复用 `~/co-lean-env/mathlib_verify` 预编译缓存，严禁触发从零全量编译 `mathlib4`。
3. **防作弊物理隔离**：Verifier、测试实例、规则 `spec` 与 Lean `Spec.lean` 必须独立于可写实验分支并做 SHA-256 校验；不信任 solver 自报分数，不信任只看 `exit_code == 0` 的 Lean 构建。
4. **Lean 4 证明质量红线**：编译后必跑 `#print axioms <Theorem>`，依赖公理集合必须 $\subseteq \{\text{propext}, \text{Classical.choice}, \text{Quot.sound}\}$；L2–L4 支撑与承压不等式优先用有理数 $\mathbb{Q}$（`Rat`）以便与精确数值 Verifier 对齐；Lean 负责规则级性质/有效下界/单调性，不用于逐件校验千件级具体装箱解。
5. **诚实评测与总体开销红线**：所有对比实验坚持等预算，统计包含规则适配、模型调用、求解执行、独立核验和失败重试的总体开销；不把抽象参数阈值定理夸大成“完整三维几何已形式化”。

---

## 6. 给 Astra 的推演切入问题（建议直接基于以上事实推演）

你可以把这份文档直接交给 Astra，重点让它从以下 6 个角度推演能做到什么深度、给出可执行的最小设计草案并反查当前思路的潜在漏洞：

1. **统一跨源契约设计**：在尽量不侵入 `co-orx` 现有核心状态机（`src/store.rs`、`crates/orx-host-proto/FROZEN.md`）的前提下，`co-orx.toml` + `SourceTreeManifest` + 统一三维装箱解 schema（兼容 `fontanf/packingsolver` 6 姿态表示、多车型、L0–L4 分层违规向量、双目标 $(N, C)$）最干净的数据结构应该怎么定？
2. **Solver 融合的演进梯度**：从单 solver 归一化调用 → 多 solver 并行 Portfolio → 启发式 + 精确/C++ 求解器混合（Warm-Start / LNS / 解后修复），哪一步最适合作为给导师看的第 1 个中间结果？选 `fontanf/packingsolver`（C++，论文 3.1.2 已引用）还是 `jerry800416/3D-bin-packing`（Python，改造成本低）当首个外部 solver 性价比更高？
3. **规则变化驱动的“复用 vs 修补 vs 重写”机制**：面对导师论文最核心的科学问题（开发期未预设新规则出现时，如何识别已有 solver 哪些模块可复用、哪些必须改），`co-orx` 的实验树 + Verifier 违规诊断 + `agent-skills` 应该怎么协同，才能真正体现“复用适配优于盲目重写”？
4. **Lean 4 在规则变化适配中的真实角色**：除了做 `Parametric.lean` 那样的单调性/下界证明外，在新规则出现时，Lean 4 还能在哪些环节产生**不可替代的价值**（例如：证明剪枝规则合法性、证明可行域包含关系以直接复用旧下界/旧布局证书、校验新规则与旧规则兼容性），从而避免 Lean 4 和 Solver 成为“两张皮”？
5. **总体开销账本（Total Overhead Accounting）**：如何在不推倒 `orx.db` 现有表结构的前提下，把 Token 费用、适配耗时、求解耗时、独立核验耗时、Lean 核验耗时和失败重试次数统一落盘并接入 `orx-signals`？
6. **最小代码改动面审计**：对照 `sodayyy/co-orx` 的真实文件树（`src/main.rs`、`src/commands/`、`src/local/harness/plan_gate`、`crates/orx-signals/`、`agent-skills/`），实现切片 1 和切片 2 各自最少要新建/修改哪几个 Rust 文件、怎么写回归测试、每步交付给导师看什么实测证据？
