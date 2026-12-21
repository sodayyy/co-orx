# CO-AutoResearch / `co-orx` 项目全景与推演任务书（给 Astra）

> **日期**：2026-12-22 ｜ **来源**：Antigravity → Astra（Chat 模式远程只读版）  
> **使用说明**：本文件已将原项目交接底稿与 GitHub 临时产物索引合并去重为单一入口。你在 Chat 模式下无法访问本地硬盘，但本机全部轻量文档、源码拆解报告与 Lean 4 版本锁文件均已同步至公开仓库 `https://github.com/sodayyy/co-orx/tree/main/_tmp_context`。请基于本文及第 4 节的 GitHub 直读链接完成深度推演。  
> **导师节奏铁律**：一步步来，有小的中间结果就抛出来沟通，不硬钻进去；先改通/测通一个最小切片，再决定下一刀。

---

## 1. 背景与核心研究问题

### 1.1 导师论文主线（《复杂约束下组合优化 harness 研究》）
- **原文地址**：`https://aillm.notion.site/harness-41bc869cf7b98007a7f7da0ce30abba0`
- **研究场景**：物流多车型三维装箱与货物分配（不含车辆路径规划）。
- **核心科学问题**：重点不是“再造一个更强的单点装箱算法”，而是研究**当开发与调试阶段未预设的新物流规则（计费规则、装载限制、作业要求，适配时明确给出规则定义与独立核验依据）出现时，如何借助 harness 自动识别已有方法中可复用与须修改的部分，在有限总体资源预算下决定参数调整、方法切换、局部修补、多方法组合或从零重写，并依据执行反馈持续改进。**
- **3 个明确创新点**：
  1. **规则变化驱动的算法复用与适配机制**：建立规则变化与数学模型、解表示、搜索算子及求解流程的关联，自动判断复用、局部修补还是重写。
  2. **面向总体开销的反馈驱动优化策略**：在有限预算下统筹“规则适配 + 模型调用 + 算法执行 + 独立核验 + 失败重试”总账，避免只优化单次求解速度而拉高总适配成本。
  3. **面向未预设规则的适配能力评测方法**：区分参数适应、规则新组合、新增逻辑规则三类任务，坚持开发/测试规则分离、独立核验、等预算对比 4 类策略（固定算法 / 预设选择 / 直接重写 / 复用适配）。
- **文献脉络（草稿第 2 节）**：动态约束优化、RAGDyS（自然语言新约束改既有模型与代码）、CHECKMATE（IJCAI 2026，代码演化 + 独立核验 + 质量与运行开销反馈）、OptiCycle / OptiState（持续执行环境与状态保留）。
- **当前空白节（工程补齐目标）**：第 4 节（数据来源与处理）、第 6 节（结果分析与验证）、第 7 节（结论与局限）、第 8 节（AI 使用说明）为空；第 5 节仅挂有 `ORX 实验管理` 子页。

### 1.2 已定稿的统一数学模型（草稿第 3.1–3.2 节）
- **双目标帕累托前沿**（已升级为起步价 + 按重计费）：
  $$N(\xi) = \sum_{j \in V} u_j(\xi), \qquad C(\xi) = \sum_{j \in V} \left[ b_j u_j(\xi) + c_j m(\xi_j) \right], \qquad \min_{\xi \in \mathcal{F}_\ell(\mathcal{D}, \theta)} \big(N(\xi), C(\xi)\big)$$
  其中 $b_j \ge 0$ 为车辆起步价（元），$c_j \ge 0$ 为单位重量运费（元/kg），$u_j(\xi) \in \{0,1\}$ 为车辆启用状态，$m(\xi_j)$ 为单车总载重，所有货物必须恰好分配至一辆车。
- **几何方案表示**：明确对齐开源库 `fontanf/packingsolver` 的轴对齐长方体表示：
  $$\xi_j = \{ (i, x_i, y_i, z_i, r_i) : \text{货物 } i \text{ 装在车辆 } j \}, \qquad r_i \in \{1,2,3,4,5,6\}$$
  六种姿态依次为 $(L,W,H),(W,L,H),(L,H,W),(H,L,W),(W,H,L),(H,W,L)$。
- **参数化约束与五层嵌套可行域**：参数 $\theta = (\alpha, p, \delta, \rho, \kappa)$，可行域 $\mathcal{F}_\ell(\mathcal{D},\theta) = \mathcal{F}_{\text{geo}}(\mathcal{D}) \cap \bigcap_{k=0}^\ell \mathcal{G}_k(\mathcal{D},\theta)$，满足 $\mathcal{F}_{\ell+1} \subseteq \mathcal{F}_\ell$：
  - **L0**：全货物分配、合法姿态、车厢边界、不重叠、车辆载重上限。
  - **L1**：L0 + 非落地货物有正面积直接支撑（$S_i > 0$）。
  - **L2**：L1 + 非易碎件底面支撑比例 $S_i \ge \alpha A_i$ + 易碎件单层不可堆叠且底面完全贴合底面/标准件顶面。
  - **L3**：L2 + 定向件仅允许原始姿态 + 上层货物重心（均匀密度几何中心）投影不超出下层支撑接触范围。
  - **L4**：L3 + 按实际接触面积比例自顶向下链式载荷传递 + 顶面平均外载上限 $Q_i \le p A_i$ + 顶部预留间隙 $\delta$。

### 1.3 导师近期直接工程指令（2026-12-18）
1. 单独抠出 `alphaXiv/OpenResearch` (`orx`) 源码，独立放到个人 GitHub 账号 `sodayyy`（**已完成**）。
2. 后续尝试将一些 **solver** 融合进 `orx`。
3. 探索如何把 **Lean 4 / Mathlib4** 及其他跨源工具链整合进 `orx`。
4. 调研 **`https://hexagonmath.org/`** 的自动化数学证明发布流程（**已完成**）。

---

## 2. 短期任务与最终目标

- **短期目标**：把独立托管的 `sodayyy/co-orx`（`orx v0.2.30` Rust 源码）改造成面向组合优化 + Lean 4 的轻量化跨源实验底座，先跑通“多 solver 统一独立核验接入”和“Lean 4 共享缓存防作弊核验”两个最小切片。
- **最终目标**：构建自动化组合优化科研与求解器合成底座——用户输入优化目标、约束规则（含未预设新规则）与参数 → 多 Agent 在 `co-orx` 实验树下自动检索文献与候选 solver、复用/修补/组合/演化求解器、过独立只读数值 Verifier 与 Lean 4 形式化门禁、记录总体开销账本 → 产出可复现帕累托方案、结构化 AI 溯源记录（对齐论文第 8 节）并**一键打包可独立使用的组合优化求解包**。

---

## 3. 已完成事项与实测证据

### 3.1 环境与基座（全部实测通过）
- **双文件系统隔离**：共享代码/文档放 Windows E 盘（`E:\CO-AutoResearch`、`E:\co-orx`，WSL2 软链 `~/CO-AutoResearch`、`~/co-orx`）；重型编译缓存全放专用 WSL2 `CO-Research`（Ubuntu 24.04，虚拟盘 `E:\WSL\CO-Research\ext4.vhdx`，剩余 943 GB；`memory=16GB`、`networkingMode=mirrored`、`autoProxy=true`）。
- **Lean 4 + Mathlib4 免重编译基座**：WSL2 `~/co-lean-env/mathlib_verify`（`elan 4.5.0`，`leanprover/lean4:v4.37.0-rc1`，已拉取 9,133 个预编译 `.olean` 缓存约 7.9 GB，增量 `lake build` 实测 **2.84 秒**）。
- **Rust 编译链（WSL2 原生 ext4）**：`gcc 13.3.0`（清华 Ubuntu 源）、`rustc/cargo 1.100.0`（`minimal` + `clippy` + `rustfmt`，与 `rust-toolchain.toml` 对齐，Cargo 配 `rsproxy-sparse` 源）。

### 3.2 `orx` 源码拆解、独立建仓与源码自编译（全部实测通过）
- **最小案例实测**：使用官方 `orx v0.2.30` 跑通 30-city TSP 3 节点实验树（Baseline NN `545.1578` → NN+2-opt `475.0046` → Multi-start 2-opt `454.9826`），定位了无头建项、Verifier 同分支防作弊、`.lake` 快照体积过大等 5 个改造痛点。
- **独立建仓 `sodayyy/co-orx`**：从 `alphaXiv/OpenResearch v0.2.30`（commit `5d30411`，MIT 协议）提取干净源码至 `E:\co-orx` 并推送至 `https://github.com/sodayyy/co-orx`（初始提交 `2dd4e83`，1,252 文件）。剥离了 `.github/`、`e2e/`、`dist-workspace.toml`、`.agents/` 与多语言 README；经静态扫描保留了编译期被 `include_str!`/`rust-embed` 硬引用的 `demo/nanochat/`、`linux/`、`windows/`、`agent-skills/`、`ui/`、`tests/`、`arc/`、`LICENSE`。
- **源码自编译实测**：在 WSL2 执行 `CARGO_TARGET_DIR=/home/yzj/co-orx-target cargo build --locked --bin orx`，冷编译 **1m 42s** 零报错零警告，产出 `/home/yzj/co-orx-target/debug/orx`（目标目录 2.6 GB 全在原生 ext4，`E:\co-orx` 保持 0 未追踪文件）；`--version`/`skill`/`projects` 冒烟通过，`cargo test --locked -p orx-signals` **83 passed, 0 failed**。

### 3.3 三大外部与既有资产盘点（已完成）
1. **既有仓库 `sodayyy/boxpack-harness`**（可直接复用的领域内核）：
   - **独立 L0–L4 Verifier**：`src/constraints.py`、`src/solution_io.py`、`experiments/verify_witness_exact.py`、`data/items.csv`、`data/trucks.csv`（只读解与规格表，含 `chain_area_v1` 接触面积链式传力；注意主校验用浮点 `EPS=1e-9`，精确有理数核验在 `verify_witness_exact.py`）。
   - **4 种内部 Solver**：`src/constrained_ep.py`（EP 多排序）、`src/block_search.py`（无帽柱块 / 压力感知带帽块）、`src/mixed_blocks.py`（混合车队块构造）、`experiments/exact_constrained.py`（小规模整数精确参考）。
   - **外部作者 Solver 适配范式**：`experiments/adapt_guesser_output.py` 与 `adapt_metasolver_output.py`（不改作者源码，严格输入绑定 → 清洗输出 → 反推 ID → 独立 Verifier 交叉核验）。
   - **规则适配与哈希冻结试点**：`research/2026-11/fee-frontier-pilot/`（含 `protocol.json`、`manifest.json` SHA-256 绑定、`fixed/preset/cold/reuse` 四策略原型与只读 `verify` 重放）。
   - **Lean 4 参数内核**：`lean/Boxpack.lean` + `lean/Parametric.lean`（锁 `v4.36.0-rc2` 无 Mathlib，含 4 个算术容量声明 + 8 个核心 `Rat` 参数单调性/下界定理，自带 `#print axioms` 审计且零 `sorry`；仅覆盖算术与抽象阈值，不含三维几何证明）。
2. **导师 Notion《三维装箱开源项目调研》**（12 个仓库中筛选出的 5 类 harness 候选）：
   - 轻量 Python 启发式：`enzoruiz/3dbinpacking`（`py3dbp`）
   - 带支撑规则的可修改 Python 基线：`jerry800416/3D-bin-packing`（同名 `py3dbp` 需锁版本；`loadbear` 非严格跨层传力）
   - 专用 C++ 几何优化基线：`fontanf/packingsolver`（论文 3.1.2 已采用其几何表示，支持多容器/最小成本，物理传力需适配或解后修复）
   - 工业约束与核验参考：`skjolber/3d-bin-container-packing`（Java，含 LAFF/组合装箱器与可插拔 controls）
   - 学习型基线：`GOPT`、`Online-3D-BPP-PCT`，以及离线设定最接近本题、带 Rust 核心 + Python 绑定的 `One4Many-StablePacker`（`chaojihetao/3dbpp`，IJCAI 2026）
   - **硬规矩**：所有外部 solver 必须统一输出 `(货物—车辆分配, 坐标, 姿态)`，交由同一个独立核验器判定可行性再算 $(N, C)$。
3. **`https://hexagonmath.org/` 实地拆解**（`OpenAPI v1.13.0-beta`）：
   - **真相**：面向 AI 辅助数学的预印本与溯源发布平台，**不是** Lean 4 核验器；明确不收 Lean 代码、永不执行 Lean 或 `anc/` 脚本，只编译 pdfLaTeX，并通过白名单外链对接外部形式化注册表（全站 6,088 篇中：`Palomar` 324、`Prove2.me` 17、`Mathlib` 11、`Tau Ceti` 0）。
   - **可借鉴机制**：① 发布/编排与重型验证执行解耦；② `SourceTreeManifest` 7 类文件角色 + 沙箱解包 + SHA-256 绑定；③ 论文/数值结果发布后可不升版本号独立补挂/更新形式化证明外链；④ 正交 AI Provenance（`authorshipMode` × `humanUnderstanding` × `aiSystems` × `anc/`，可直接对齐论文第 8 节）+ 只读 MCP（`/mcp`）与 arXiv 兼容 Atom API（`/api/query`）。

---

## 4. 全量产物与远程直读链接总表（供 Chat 模式直接抓取）

本地轻量产物已统一打包推送到 `https://github.com/sodayyy/co-orx/tree/main/_tmp_context`（已做密钥零命中扫描，总计约 96 KB）。

| 类别 / 文件 | 原始位置 / 平台 | 用途 | 远程直读链接（Raw / Web） |
| :--- | :--- | :--- | :--- |
| **本总包（Markdown）** | `_tmp_context/ASTRA_BRIEF.md` | 本文档纯文本版 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/ASTRA_BRIEF.md |
| **本总包（Word）** | `_tmp_context/ASTRA_BRIEF.docx` | 本文档可复制 Word 版 | https://github.com/sodayyy/co-orx/blob/main/_tmp_context/ASTRA_BRIEF.docx |
| **独立改造源码仓** | `E:\co-orx`（GitHub Public） | `orx v0.2.30` 完整可编译 Rust 源码 | https://github.com/sodayyy/co-orx |
| **既有装箱评测仓** | GitHub Public | L0–L4 独立 Verifier、4 种内部 solver、适配器、Lean 内核 | https://github.com/sodayyy/boxpack-harness |
| **导师论文草稿** | Notion | 研究问题、数学模型、参考文献 | https://aillm.notion.site/harness-41bc869cf7b98007a7f7da0ce30abba0 |
| **导师开源库调研** | Notion 子页 | 12 个三维装箱开源库与选型表 | https://aillm.notion.site/748c869cf7b9824d8b4201c8a5adcae7 |
| **ORX 实验管理** | Notion 子页 | `orx` 架构梳理与早期构想 | https://aillm.notion.site/ORX-429c869cf7b980158f1cd32bfdec264d |
| `workspace/AGENTS.md` | `E:\CO-AutoResearch\AGENTS.md` | 多 Agent 协作宪章与双文件系统硬护栏 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/workspace/AGENTS.md |
| `workspace/BOARD.md` | `E:\CO-AutoResearch\tasks\BOARD.md` | 当前任务看板与保留的最小切片 1、2 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/workspace/BOARD.md |
| `workspace/decisions.md` | `E:\CO-AutoResearch\.duck\decisions.md` | 关键决策日志 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/workspace/decisions.md |
| `workspace/notebook.md` | `E:\CO-AutoResearch\.duck\notebook.md` | 工程避坑原则 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/workspace/notebook.md |
| `docs/openresearch-teardown.md` | `E:\CO-AutoResearch\docs\reports\...` | `orx v0.2.30` 全模块架构拆解 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/docs/openresearch-teardown.md |
| `docs/orx-minimal-case-log.md` | `E:\CO-AutoResearch\docs\reports\...` | 30-city TSP 3 节点实录与 5 个改造痛点 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/docs/orx-minimal-case-log.md |
| `docs/orx-architecture-v2.md` | `E:\CO-AutoResearch\docs\architecture\...` | 早期 V2 架构蓝图（仅供参考） | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/docs/orx-architecture-v2.md |
| `lean-env-snapshot/Boxpack.lean` | `D:\Lean\boxpack\Boxpack.lean` | 早期纯 Lean 4 算术容量下界引理 | https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/lean-env-snapshot/Boxpack.lean |
| `lean-env-snapshot/mathlib_verify/*` | WSL2 `~/co-lean-env/mathlib_verify/` | 2.84s 增量基座的 `lean-toolchain` / `lakefile.toml` / `lake-manifest.json` / `Basic.lean`（不含 `.lake/`） | https://github.com/sodayyy/co-orx/tree/main/_tmp_context/lean-env-snapshot/mathlib_verify |

- **刻意未上传的本地大体积/二进制产物**：WSL2 `~/co-lean-env/mathlib_verify/.lake/`（7.9 GB）、`/home/yzj/co-orx-target/`（2.6 GB）、`E:\CO-AutoResearch\refs\OpenResearch`（重复源码）及冗余导出包。
- **后续一键清理**：推演完成后在 `E:\co-orx` 运行 `git rm -r _tmp_context && git commit -m "chore: remove temporary handoff context" && git push`。

---

## 5. 当前核心架构思路、保留切片与 5 条硬护栏

### 5.1 统一跨源思路（不硬改 `orx` 底层冻结协议）
原生 `orx` 的 `SourceSnapshot::create`（`src/compute.rs`）默认单仓库打 `.tar`。为避免“把求解器硬编进主二进制 / 把 `.lake` 打进快照 / Agent 篡改 Verifier 或定理签名”，当前思路是将 **Solver 融合**与 **Lean 4 跨源整合**统一为同一套轻量抽象，**初期暂不改 `orx.db` 表结构、`crates/orx-host-proto/FROZEN.md` 与前端 UI**：

1. **声明式跨源清单（`co-orx.toml` + `SourceTreeManifest` 思想）**：显式声明外部只读源、文件角色与 SHA-256（外部/内部 Solver 入口与预算、只读 L0–L4 Verifier 与实例集、WSL2 共享 `mathlib4` 基座与 `Spec.lean`）。
2. **轻量分支 + 运行时只读装配**：实验分支仅存几 KB 补丁或 `Proof.lean`；Lean 运行时用 `cp -al` 硬链接共享基座秒级编译；Solver 产物 `solution.json` 强制过外部独立 Verifier。
3. **原生 CLI 门禁子命令 + `::orx::` 标准信号 + 内嵌 `agent-skills/`**：新增 `orx solver` 与 `orx lean check`，输出统一 `::orx::` 结构化指标（`feasible`/`N`/`C`/`gap`/`violation_vector`/`lean_ok`/`axioms_clean`/`build_sec`），并内嵌 `orx-solver`、`orx-lean` Skill 供任意外部 Agent 调用；数值节点冻结后支持像 Hexagon 一样独立追加/更新 Lean 验证回执与 AI Provenance。

### 5.2 已保留的两个最小探路切片
- **最小切片 1（跨源 Solver 融合探路）**：在 `co-orx` 新增轻量跨源适配入口（`orx solver` + 统一解格式），先接 1 个已有内部方法（`boxpack-harness` 的 `block_search` / `constrained_ep`）+ 1 个导师点名的外部开源 solver（`fontanf/packingsolver` 或 `jerry800416/3D-bin-packing`），强制过 `boxpack-harness` 独立只读 Verifier，统一打成 `::orx::` 指标落进实验树。
- **最小切片 2（跨源 Lean 4 核验探路）**：在 `co-orx` 新增 `orx lean check`，拿 `boxpack-harness/lean/Parametric.lean`（外加 1 个调用 `Mathlib` 的小引理）验证「轻量分支源码 + `cp -al` 挂载 WSL2 共享 `mathlib4` 基座 + 只读 `Spec` 哈希锁 + `#print axioms` 审计 + `::orx::` 上报」。

### 5.3 必须遵守的 5 条硬护栏
1. **磁盘红线**：C/D 盘吃紧，所有新项目、Cargo 缓存与大文件一律放 E 盘或 WSL2 `CO-Research` 原生 ext4。
2. **双文件系统编译铁律**：严禁在 `/mnt/e/` 跑 `lake build` 或放 `.lake/` / Cargo `target/`；Lean 项目必须复用预编译缓存或 `lake exe cache get`，严禁从零全量编 `mathlib4`。
3. **防作弊物理隔离**：Verifier、实例集、规则 `spec` 与 Lean `Spec.lean` 独立于可写实验分支并做 SHA-256 校验；不盲信 solver 自报分数或仅看 Lean `exit_code == 0`。
4. **Lean 4 证明质量红线**：必跑 `#print axioms <Theorem>`，公理集必须 $\subseteq \{\text{propext}, \text{Classical.choice}, \text{Quot.sound}\}$；L2–L4 支撑/承压不等式优先用有理数 $\mathbb{Q}$（`Rat`）与精确 Verifier 对齐；Lean 只证规则级性质/有效下界/单调性，不逐件校验千件级具体装箱解。
5. **等预算与诚实口径红线**：统计含规则适配、模型调用、求解执行、独立核验和失败重试的总体开销；不把抽象阈值定理夸大成“完整三维几何已形式化”。

---

## 6. 请 Astra 重点推演的 6 个核心问题

请先读取 `sodayyy/co-orx` 主仓源码结构及第 4 节相关文件，然后围绕以下 6 点展开深度推演（欢迎直接挑战当前思路里的薄弱点，并给出可落地的最小接口/代码修改草案）：

1. **统一跨源契约设计**：在不侵入 `src/store.rs` 与 `crates/orx-host-proto/FROZEN.md` 的前提下，`co-orx.toml` + `SourceTreeManifest` + 统一三维装箱解 schema（兼容 `fontanf/packingsolver` 6 姿态、多车型、L0–L4 分层违规向量、双目标 $(N, C)$）最干净的数据结构如何定？
2. **Solver 融合演进路径与首个外部 Solver 选型**：从单 solver 归一化调用 → 并行 Portfolio → 启发式 + C++/精确求解器混合（Warm-Start / LNS / 解后修复），第一步先接 `fontanf/packingsolver`（C++，论文 3.1.2 已采用）还是 `jerry800416/3D-bin-packing`（Python，改造成本低）更划算？如何设计“能快速拿给导师看”的最小中间结果？
3. **规则变化驱动的“复用 vs 修补 vs 重写”核心机制**：面对开发期未预设的新规则，`co-orx` 实验树 + 独立 Verifier 违规诊断 + `agent-skills` 怎么联动，才能真正设计出优于盲目重写的自动复用适配闭环？
4. **Lean 4 在规则变化适配中的不可替代角色**：除 `Parametric.lean` 类单调性/下界证明外，新规则出现时 Lean 4 还能在哪些具体环节（如剪枝合法性、可行域包含以复用旧下界/旧布局证书、规则冲突检查）与 Solver 真正咬合，避免成为“两张皮”？
5. **总体开销账本（Total Overhead Accounting）**：如何在不推倒 `orx.db` 表结构的前提下，把 Token 费用、适配耗时、求解耗时、独立核验耗时、Lean 核验耗时与重试次数统一落盘并接入 `orx-signals`？
6. **最小代码改动面清单**：对照 `sodayyy/co-orx` 真实源码（`src/main.rs`、`src/commands/`、`src/local/harness/plan_gate`、`crates/orx-signals/`、`agent-skills/`），落地切片 1 与切片 2 各自最少新建/修改哪几个文件、写哪些回归测试、交付什么实测证据给导师？
