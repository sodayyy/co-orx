# `orx` 架构图解与面向“复杂约束组合优化 + Lean 4”的 V2 改造蓝图

> **文档定位**：本稿同时服务于两个直接目的：
> 1. **Part 1（可直接复用至 Notion `ORX 实验管理` 子页面）**：以图文并茂的方式，结合 `alphaXiv/OpenResearch`（`v0.2.30`）真实源码，讲透 `orx` 总体架构以及导师指定的三大核心链路——**`orx compute` 远程算力分发**、**`orx create-experiment` 实验树管理（以强化学习项目为例）**、**`orx` 论文调研与下载机制**。
> 2. **Part 2 & Part 3（论文方法与工程改造蓝图）**：对齐导师论文草稿《**复杂约束下组合优化 harness 研究**》的数学模型、5 层渐进约束 $\mathcal{F}_\ell(\mathcal{D}, \theta)$、未预设规则适配与总开销评测需求，设计将 **Lean 4 + Mathlib4 编译验证**、**独立防作弊 Verifier** 与 **全链路开销账本** 增量改造接入 `orx` 的 **Gate 1 → Gate 5 渐进测试路线**。

---

## 0. 与导师论文框架的对齐总览

根据《复杂约束下组合优化 harness 研究》论文框架，我们的研究对象不是单纯写一个孤立求解脚本，而是构建支撑**未预设物流规则变化下自动算法适配及其总体效率**的实验与执行底座：

- **双目标帕累托优化问题 $(\mathcal{D}, \theta, \ell)$**：
  $$\min_{\xi \in \mathcal{F}_\ell(\mathcal{D}, \theta)} \big(N(\xi),\, C(\xi)\big)$$
  其中 $N(\xi) = \sum_{j \in V} u_j(\xi)$ 为启用车辆数，$C(\xi) = \sum_{j \in V} [b_j u_j(\xi) + c_j m(\xi_j)]$ 为总运载成本；每车方案采用与 PackingSolver 对齐的轴对齐长方体表示 $\xi_j = \{(i, x_i, y_i, z_i, r_i)\}$（$r_i \in \{1,\dots,6\}$）。
- **5 层嵌套物理与作业约束 $\mathcal{F}_\ell(\mathcal{D}, \theta) = \mathcal{F}_{\text{geo}}(\mathcal{D}) \cap \bigcap_{k=0}^\ell \mathcal{G}_k(\mathcal{D}, \theta)$**（参数 $\theta = (\alpha, p, \delta, \rho, \kappa)$）：
  - `L0`：几何边界、不重叠、允许姿态 $\rho$ 与载重上限
  - `L1`：非落地货物直接支撑（$S_i(\xi) > 0$）
  - `L2`：支撑比例 $S_i(\xi) \ge \alpha A_i(\xi)$ 与易碎件保护
  - `L3`：定向货物朝向限制与接触投影（均匀密度重心判定）
  - `L4`：沿接触面积比例向下传力与顶面平均外载上限 $Q_i(\xi) \le p A_i(\xi)$（及顶部预留间隙 $\delta$）
- **改造原则**：“先吃透 `orx` 内部实现，再从 `orx` 的一个改造入手，把 `Lean + Mathlib` 编译等弄进去，然后一个个测试明白才开展新任务。”

---

## Part 1：`orx` 核心架构与三大重点机制图解

### 1.1 `orx` 整体系统架构全景

`OpenResearch (orx)` 不是一个独立的模型，而是用 Rust 编写的**本地优先科研外骨骼（Local-First Harness）**：它把 Git 分支实验树、SQLite 状态库、脱离宿主进程保活的运行托管器，以及跨 Claude Code / Codex / OpenCode / Cursor / Antigravity 的 `SKILL.md` 规范打包在一起。

```mermaid
flowchart TD
    User["研究者 / Web UI"]
    Agents["Coding Agents\n(Claude / Codex / Antigravity)"]

    subgraph Control["本地控制面 (orx up)"]
        API["HTTP / SSE 网关"]
        Engine["调度引擎与 Watcher"]
        Store["SQLite 状态库与运行日志"]
    end

    subgraph Exec["隔离执行层 (orx-keep / orx-host)"]
        Worktree["独立 Git Worktree\n+ 不可变源码快照"]
        Fence["原子执行栅栏\n(防重提 / 进程校验)"]
        Compute["10 类算力后端\n(Local / SSH / Slurm / 云端)"]
    end

    User --> API
    Agents <-->|"CLI / MCP"| API
    Agents <--> Worktree
    API <--> Store
    API --> Engine
    Worktree -->|"commit 打包"| Engine
    Engine --> Fence --> Compute
    Compute -->|"指标回传 (::orx::)"| Store

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef focus fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef warn fill:#FEE2E2,stroke:#DC2626,color:#991B1B,stroke-width:2px
    class User,Agents,API,Store,Worktree,Compute base
    class Engine focus
    class Fence warn
```

| 架构层次 | 关键源码与存储路径 | 核心职责 |
| :--- | :--- | :--- |
| **交互与 Agent 接入** | `SYSTEM_PROMPT.md`、`agent-skills/orx-*`、`worktrees/<project>/<session>` | 跨 Agent 技能注入、独立 Git Worktree 隔离、React + `@xyflow/react` 可视化 |
| **本地控制面 (`orx up`)** | `src/store.rs` (`orx.db`)、`src/engine/runtime.rs`、`run-logs/<runId>.log`、`orx-signals` | Axum 本地 HTTP/SSE 接口、SQLite 持久化、运行调度与日志信号折叠 |
| **隔离执行与算力层** | `source-snapshots/<sha256>.tar`、`launch.json` / `started` / `wrapper.json` / `exit.json` | 源码快照不可变打包、原子防重提栅栏、支持 `local/ssh/slurm/ray/hf/modal/k8s/vercel/tinker/openresearch` |

---

### 1.2 重点一：`orx compute` — 如何分配远程服务器去计算任务 A

在 `src/commands/compute.rs` 中，`orx` 原生支持 10 种计算后端（`local`, `ssh`, `slurm`, `ray`, `hf`, `modal`, `tinker`, `k8s`, `vercel`, `openresearch`）。其核心设计是**“本地 Git 只管代码快照，远程服务器只跑无状态纯执行 + 原子状态回执”**——即使中途合上笔记本电脑断开连接，远程任务 A 依然继续运行，重连后自动接管日志与结果。

#### 1.2.1 常用命令分工
- **查看与配置后端**：`orx compute status`、`orx compute show <backend>`、`orx compute configure ssh --host gpu-a --remote-root ~/.orx`
- **环境连通性体检**：`orx compute test ssh --host gpu-a`（检查 SSH 免密登录、`git` 及远端基础工具，结果缓存在 SQLite `ssh_host_tests` 表）
- **绑定默认算力**：`orx compute default set ssh`（项目级）或加 `--machine`（全局默认）
- **启动前耗时/费用预估**：`orx exp run <expId> --estimate --backend ssh --host gpu-a`
- **分配远程服务器执行任务 A**：`orx exp run <expId> --backend ssh --host gpu-a`（或 `--backend slurm --flavor h100:2 --cpus 8 --mem 64G`）

#### 1.2.2 任务 A 远程调度四阶段全链路（图管主干，表管细节）

```mermaid
flowchart TD
    S1["1. 远端环境体检\n免密 SSH 与基础工具校验"]
    S2["2. 不可变快照提交\n仅打包最新 commit (防未提交污染)"]
    S3["3. 排他栅栏启动\n上传托管器并落盘 started 防重提"]
    S4["4. 脱离终端保活运行\n本地断网不中断，增量拉取日志"]
    S5["5. 原子回执与清理\n写 exit.json 终态并回收子进程树"]
    S6["6. 控制面更新状态\n落库 done 并唤醒订阅会话"]

    S1 --> S2 --> S3 --> S4 --> S5 --> S6

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef focus fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef ok fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px
    classDef warn fill:#FEE2E2,stroke:#DC2626,color:#991B1B,stroke-width:2px
    class S1,S2 base
    class S3 warn
    class S4 focus
    class S5,S6 ok
```

| 阶段 | 触发入口 / 源码模块 | 远端或本地落盘产物（`~/.orx/engine/runs/<runId>`） | 关键防错机制 |
| :--- | :--- | :--- | :--- |
| **1. 体检** | `orx compute test ssh --host gpu-a` | SQLite `ssh_host_tests` 表 | 提前缓存免密登录、远端 `git` 与环境校验结果 |
| **2. 提交** | `local_plane.rs` → `POST /api/v2/runs` | 本地 `source-snapshots/<sha256>.tar` | 未 `git commit` 的脏改动被严格排除 |
| **3. 栅栏** | `adapters/ssh.rs` + `src/engine/submit.rs` | `bin/orx-host-<sha256>`、`launch.json`、`launch.lock`、`started` | `O_EXCL` 写入 `<run>:<nonce>`，控制面崩溃重启也不会重提任务 A |
| **4. 保活** | `orx-host` 脱离终端运行 + `orx-signals` | `wrapper.json` (`node+boot_id+pid+starttime`)、本地 `run-logs/<runId>.log` | 按字节范围增量拉取日志并折叠 `::orx::` 指标到 `run_monitor_state` |
| **5~6. 收尾** | `orx-host` → `orx up` Run Engine | `exit.json` (`code/finished_at`)、`cleanup.json` | 校验进程身份防误杀，确认子进程树清理后写入不可逆终态 `done` |

**为什么这样设计很稳？**
- **`started` 排他栅栏**：一旦远程落盘 `<run>:<nonce>`，即便本地控制面崩溃重启，恢复逻辑（`src/engine/submit.rs`）也不会重复拉起第二次任务 A。
- **`wrapper.json` 进程身份校验**：记录 `node + boot_id + pid + starttime`，避免机器重启后把别的进程误认成任务 A。

---

### 1.3 重点二：`orx create-experiment` — 以强化学习（RL）项目为例讲透实验树

在 `orx` 中（`src/local/experiments.rs` & `agent-skills/orx-experiment-tree/SKILL.md`），**项目不是一团乱麻的脚本集合，而是一棵带血缘关系的 Git 分支树**。

#### 1.3.1 四条不可违背的实验树铁律
1. **有有效结果即冻结节点**：一个节点只要跑出了有效度量（answered its node），就**绝对不能再直接修改该分支代码**；新想法必须通过 `--parent` 分叉出子节点。只有代码崩溃、OOM 或缺依赖这类“没给出有效回答”的运行，才允许在原节点分支上就地修复重跑。
2. **运行命令是固定契约**：`orx project edit --run-command` 设定后，所有子节点自动继承父节点的 `run_command`（`显式指定 > 父节点 > 项目默认`），避免同级对比时偷偷改命令行开关。
3. **用代码提交体现假设**：一切改动（改超参、换网络结构、改奖励函数）都必须 commit 到对应的 `orx/<slug>` 分支上，不靠临时环境变量凑数。
4. **同层横向消融、择优向下生长**：同一轮的多个平级探索作为同一个父节点的 Siblings 并行展开；选出胜出者（Winner）后，再以它为 `--parent` 开展下一轮探索。

#### 1.3.2 具体实例：一个强化学习（RL）项目的实验树演化图

假设我们有一个 RL 训练仓库（`main` 分支上是 `train_ppo.py` + `config.yaml`），想优化环境平均回报（`eval_reward`）：

```mermaid
flowchart TD
    Main["main 初始仓库\nrun_command = python train_ppo.py"]
    Root["Node 0: orx/ppo-baseline\nreward = 120.4"]

    S1["Node 1a: orx/lr-3e-5\nreward = 145.8 (Winner)"]
    S2["Node 1b: orx/clip-01\nreward = 118.2"]
    S3["Node 1c: orx/kl-penalty\nOOM 修复重跑 -> 136.0"]

    C1["Node 2a: reward-shaping\nreward = 172.5 (New Best)"]
    C2["Node 2b: gae-097\nreward = 160.1"]

    Main --> Root
    Root --> S1
    Root --> S2
    Root --> S3
    S1 --> C1
    S1 --> C2

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef ok fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px
    classDef warn fill:#FEF3C7,stroke:#D97706,color:#92400E,stroke-width:2px
    class Main,S2,C2 base
    class Root,S1,C1 ok
    class S3 warn
```

- **绿色主线**：胜出分支向下分叉（`Node 0 → Node 1a → Node 2a`），有有效指标后节点立即冻结；
- **黄色节点（`Node 1c`）**：首次运行因 CUDA OOM 未产出有效答案，按铁律允许在原分支就地缩小 `batch_size` 重跑。

对应的标准 CLI 操作流如下：
```bash
# 1. 锁定项目统一运行入口（只设一次）
orx project edit <projectId> --run-command "python train_ppo.py"

# 2. 创建根节点（无 --parent 时自动成为 baseline）
orx create-experiment <projectId> --title "PPO Baseline" \
  --description "Default PPO hyperparameters on target RL env."
orx exp run <node0Id> --backend ssh --host gpu-a

# 3. 基于 Node 0 并行开 Round 1 的两个对比分支（自动 fork orx/lr-3e-5 与 orx/clip-01）
orx create-experiment <projectId> --parent <node0Id> --title "LR 3e-5" \
  --description "Test whether lowering LR from 1e-4 to 3e-5 stabilizes policy updates."
git checkout orx/lr-3e-5
# 修改 config.yaml 并 git commit -am "set lr=3e-5"
orx exp run <node1aId> --backend ssh --host gpu-a

# 4. Node 1a 胜出后，向下分叉 Round 2
orx create-experiment <projectId> --parent <node1aId> --title "Reward Shaping" \
  --description "Add potential-based shaping on top of lr=3e-5 baseline."
```

> **映射到我们的三维装箱论文**：这棵树天然可以同时管理**“基准求解器（L0）→ 逐步叠加约束适配（L1~L4）→ 未预设规则变化时的多策略兄弟节点对比（如 Node A：固定参数重跑 vs Node B：复用父节点算子局部修补 vs Node C：重写求解策略）”**，让论文第 6 章的消融与等预算对比有完整的 Git + SQLite 血缘证据。

---

### 1.4 重点三：`orx` 一系列论文调研与下载功能

`orx` 把文献调研拆成了**“无账号公开检索/全文拉取”**与**“alphaXiv 深度工具/项目冷启动”**两层，具体实现在 `src/commands/discover.rs`、`src/commands/paper.rs`、`src/alphaxiv.rs` 与 `agent-skills/orx-lit-review/SKILL.md`：

#### 1.4.1 四大能力模块一览

| 命令 / 接口 | 所需认证 | 核心数据源 | 输出内容与典型用途 |
| :--- | :--- | :--- | :--- |
| **`orx discover <strategy> "<query>"`** | **无需登录** | `keyword` / `embedding` (alphaXiv)<br>`openalex` / `biorxiv` / `pubmed` | 返回结构化 JSON 候选列表 `LitHit[]`；支持 `--published-after`、`--published-before`、`--prioritize {default,recency,popular,historical}`、`--limit 1..200` |
| **`orx paper <id> [--full] [--source ...]`** | **无需登录** | 自动识别 arXiv ID/URL、bioRxiv DOI (`10.1101/...`)、OpenAlex (`W...`/DOI)、PubMed PMID | • **alphaXiv**：默认返回 ~10 KB 机器可读结构化报告（失败时自动回退抽取全文）；加 `--full` 强制拿完整文本；若关联了开源代码，还会直接打印 **`GitHub: <url>`**。<br>• **OpenAlex / bioRxiv / PubMed**：输出标题、作者、引用数、摘要、DOI 与**开放获取 PDF 下载直链** |
| **`orx alphaxiv library / tools / call`** | 需 `orx login --alphaxiv`（OAuth2 PKCE / Device Code） | 用户 alphaXiv 个人文献库 & 批注 | 读取个人文件夹、高亮笔记，以及调用 `discover_papers` 和 `answer_pdf_queries`（针对单篇 PDF 做页码级精确问答） |
| **Paper-to-Project 建项下载** (`POST /api/projects`) | 无需登录（公开论文） | `fetch_paper_pdf` + `git::clone_public` | 在新建项目时传入 `paper_id`（无代码仓则自动下载 `paper.pdf` 放入首个 Git commit；有代码仓则自动克隆作者官方仓库并重命名 `origin` 为 `upstream`） |

#### 1.4.2 文献检索与下载标准工作流（`orx-lit-review`）

```mermaid
flowchart TD
    Q["1. 明确算子瓶颈\n评估检索难度与补充轮次"]
    Par["2. 并发多源检索\nkeyword / embedding / openalex"]
    Dedup["3. 跨源去重排序\n筛选 Top 5~15 候选"]
    Fetch["4. 拉取核心 3~5 篇全文\n提取定理、算子与 GitHub 链接"]
    Cite["5. 落地基线项目\n克隆官方仓或入实验树节点"]

    Q --> Par --> Dedup --> Fetch --> Cite

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef focus fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef ok fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px
    class Q,Dedup base
    class Par,Fetch focus
    class Cite ok
```

---

## Part 2：面向“复杂约束三维装箱 + Lean 4 / Mathlib4”的 `orx` 改造架构（V2 蓝图）

直接套用原版 `orx` 跑组合优化和 Lean 会遇到三个硬冲突：① 原版每次运行要把整个仓库打包成 `.tar` 解压，混入 `mathlib4`（实测约 `7.9 GB`）会直接拖垮磁盘与速度；② 原版没有“独立不可篡改 Verifier”，优化 Agent 可能顺手改掉测试脚本；③ 原版不统计 LLM Token 成本、适配耗时与核验开销的“总体预算账本”。

因此，V2 架构在保留 `orx` 实验树、Git 分支谱系、原子执行栅栏与 `::orx::` 信号总线的基础上，新增 **4 层改造模块**：

### 2.1 V2 总体改造架构图

```mermaid
flowchart TD
    Spec["1. 只读规格与规则变更输入\nspec.yaml + 规则影响分析"]
    Agents["2. 多 Agent 策略适配层\nCO Skills + 4 类对比策略"]
    Harness["3. 改造版 orx 实验树底座\n轻量化分支快照 + 远程算力"]
    Budget["4. 五维总开销账本\nToken / 适配 / 求解 / 核验 / 重试"]
    NumVer["5a. 独立数值 Verifier\n(只读隔离, L0~L4 + Pareto)"]
    LeanVer["5b. Lean 4 + Mathlib4\n(只读共享基座 + 公理门禁)"]

    Spec --> Agents --> Harness
    Harness --> NumVer
    Harness --> LeanVer
    NumVer --> Budget
    LeanVer --> Budget
    Budget -->|"等预算决策: 修复/换策略/停止"| Agents

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef focus fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef warn fill:#FEE2E2,stroke:#DC2626,color:#991B1B,stroke-width:2px
    class Harness base
    class Spec,Agents,Budget focus
    class NumVer,LeanVer warn
```

> **图例**：浅灰 = 原版 `orx` 底座能力；蓝色 = 本论文新增适配与开销统计模块；红色 = **只读隔离、Agent 不可篡改**的双核验防线。

| V2 层级 | 核心组件与对比设计 |
| :--- | :--- |
| **1. 不可变输入层** | 问题规格 `spec.yaml`（$(\mathcal{D}, \theta, \ell)$ 与未预设新规则文本）+ 规则影响面映射 |
| **2. 策略适配层** | 领域 Skills（`co-formulate` / `co-adapt` / `co-lean` / `co-pack`）；4 类策略：固定算法 / 预设菜单 / 从零重生成 / 实验树复用局部修补 |
| **3~4. 底座与账本** | Git 分支实验树（`orx/<slug>`）+ 远程算力（`local/ssh/slurm`）+ SQLite 五维总开销账本 |
| **5. 独立双核验层** | 数值 Verifier 输出分层违规向量与 $(N, C)$ Pareto 前沿；Lean 4 秒级校验下界/剪枝正确性 |

---

### 2.2 核心难点攻关：如何将 `Lean 4 + Mathlib4` 编译验证打包改造进 `orx`？

我们在本机 WSL2 `CO-Research`（磁盘落于 `E:\WSL\CO-Research\ext4.vhdx`）已完成基座实测：
- 完整 `mathlib4` 预编译缓存含 `9133` 个 `.olean` 文件（`~/co-lean-env` 约 `7.9 GB`，`~/.elan` `3.4 GB`，`~/.cache/mathlib` `471 MB`）；
- 一旦锁定 `lean-toolchain`（如 `leanprover/lean4:v4.37.0-rc1`）并用 `lake exe cache get` 拉好缓存，新增定理文件的 `lake build` 实测仅需 **`2.84 秒`**；
- 而目前老师手头已有的 `D:\Lean\boxpack\Boxpack.lean` 仅用了 Lean 4 核心库（`Nat` 下的体积下界 `capacity_bounds_total` 与易碎件置底不可行 `fragile_on_floor_infeasible`），一旦要形式化证明论文中 `3.1.3` 节的**实数/有理数顶面承压传递 $Q_i(\xi) \le p A_i(\xi)$**、**支撑比例 $\alpha \in [0, 1]$** 以及**一般化下界定理**，就必须引入 `Mathlib.Tactic`（如 `linarith`、`nlinarith`、`positivity`、`Finset.sum`）。

#### 如何避免每个实验分支重编译或拷贝 8 GB `mathlib4`？

```mermaid
flowchart TD
    Branch["1. 实验分支轻量源码 (<100 KB)\n仅含 .lean 与锁定的 toolchain"]
    Snap["2. 打包轻量 source.tar\n严格排除 .lake/ 与 *.olean"]
    SharedBase["只读共享 mathlib4 基座\n预装 9133 个 .olean (零拷贝)"]
    Hook["3. orx-lean 沙箱挂载与编译\n隔离挂载基座 -> 仅增编本分支 .lean"]
    Gate["4. 防作弊门禁与指标上报\n零 sorry / 零异常公理 -> ::orx:: 信号"]

    Branch --> Snap --> Hook --> Gate
    SharedBase -.->|只读共享挂载| Hook

    classDef base fill:#F3F4F6,stroke:#9CA3AF,color:#1F2937
    classDef focus fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:2px
    classDef warn fill:#FEE2E2,stroke:#DC2626,color:#991B1B,stroke-width:2px
    class Branch,Snap base
    class SharedBase,Hook focus
    class Gate warn
```

**工程落地要点**：
1. **源码与构建缓存物理分离**：Git 仓库与 `source.tar` 只携带 `.lean` 源码与 `lean-toolchain`/`lake-manifest.json` 锁文件；`.lake/` 永远不进 Git、不进快照包。
2. **基座预热校验纳入 `orx compute test`**：
   - 本地与远程 SSH/Slurm 服务器分别维护一份按 `toolchain + manifest hash` 索引的只读 `mathlib4` 基座（通过 `lake exe cache get` 一次性预热）。
   - 以后执行 `orx compute test ssh --host gpu-a --lean` 时，自动校验远端 `elan`、`lean` 与共享 `mathlib4` 基座是否就绪，防止任何实验运行时意外触发数小时的本地全量编译。
3. **将 `D:\Lean\boxpack` 升级为论文可信核验层之一**：
   - 阶段 A：保留纯内核快检引理（毫秒级 `decide` / `omega`）。
   - 阶段 B：新增 `Mathlib` 实数/有理数模块，形式化校验新规则引入的剪枝条件或车辆/成本下界是否成立，禁止出现 `sorry`。

---

### 2.3 论文专属改造模块设计

#### A. 不可变独立 Verifier 隔离（防 Agent 作弊）
- **最小案例踩坑实证**：在我们刚跑通的 TSP 最小案例中，`verifier.py` 和 `solver.py` 放在同一个 Git 分支里，无法在机制上阻止 Agent 偷偷放宽校验容差。
- **V2 改造方案**：在 `local_projects`（或项目配置文件 `.orx/harness.toml`）中将 `verifier_path`、`instances_dir`、`lean_spec_dir` 标记为 **受保护只读资产**（或独立 Git 仓库/SHA-256 签名锁）。每次 `orx exp run` 执行时，由引擎从受保护路径挂载到运行目录，而非从实验分支读取；求解器分支只允许输出标准格式方案文件 `solution.json`（格式对齐 `ξ_j = {(i, x_i, y_i, z_i, r_i)}`）。

#### B. 论文级 `::orx::` 信号与总开销账本（Overhead Ledger）
扩展 `orx-signals` 与 SQLite `runs` / 新增 `run_overheads` 表，对每一次实验节点自动聚合论文 1、3、6 节要求的**双维指标**：
1. **优化质量维**：`feasible_rate`（L0~L4 各层通过率）、`violation_vector`（具体在哪一层违规）、非支配解集 `pareto_front: [(N, C), ...]`、超体积 `hypervolume`、`lean_verified`（是否无 `sorry` 通过形式化检查）。
2. **总体开销维（等预算比较核心）**：
   - `adapt_llm_tokens` / `adapt_cost_usd`（规则理解、修改代码、失败反思消耗的大模型成本，可对接 `orx` 已有 `chat_usage_samples` 表）
   - `adapt_wall_ms`（从规则变化输入到生成可运行候选代码的时间）
   - `solve_wall_ms`（求解器自身运行时间）
   - `verify_wall_ms`（独立数值核验 + Lean `lake build` 耗时）
   - `retry_count`（因编译错误、超时或不可行导致的无效试错次数）

---

## Part 3：“一个个测试明白再开展新任务”—— 5 阶段增量改造与验收矩阵

严格遵循“**每次只改一个清晰边界的模块，跑通可复现验收测试后再推进下一阶段**”的策略：

| 阶段 | 改造范围（改哪里） | 具体验证 Case（测什么） | 硬性通过标准（Pass Criteria） |
| :--- | :--- | :--- | :--- |
| **Gate 1（第一刀）**<br>Lean + Mathlib 编译接入 `orx` | 在 WSL2 改造验证包装器，打通“实验分支只存 `.lean` → 挂载只读 `mathlib4` 基座 → `orx exp run` 自动编译验证并上报 `::orx::` 信号” | 将 `D:\Lean\boxpack\Boxpack.lean` 迁入测试库，并新增 1 个使用 `Mathlib.Tactic`（`linarith`）证明“顶面承压传递 $Q_i \le p A_i$”的引理，建 2 个实验节点（正常证明 vs 故意插入 `sorry`/错证） | 1. 正常节点 `orx exp run` **10 秒内完成**且无 Mathlib 重编译；<br>2. 捕获 `::orx::` 中 `lean_ok=1, sorry_count=0`；<br>3. 含 `sorry` 或语法错误节点被判 `failed` |
| **Gate 2（第二刀）**<br>`orx compute` 远程算力 + 远端 Lean 验证 | 扩展 `orx compute test --lean` 与 `ssh` 适配器在远端自动挂载预热好的共享 `mathlib4` 基座 | 配置一台远程 SSH 服务器（或本地 WSL/容器 SSH 目标），执行 `orx compute test ssh` 后通过 `orx exp run --backend ssh` 远程运行一个“Python 装箱求解 + Lean 引理验证”节点 | 1. 远程执行返回真实 `exit.json` 与 `::orx::` 信号；<br>2. 断开本地连接重连后日志完整收回；<br>3. 远端同样零 Mathlib 全量编译 |
| **Gate 3（第三刀）**<br>独立防作弊 Verifier + L0~L4 规则接入 | 将数值校验器（对齐 `boxpack-harness` 与 PackingSolver 6 姿态表示）从工作分支剥离到受保护只读区，接入 `orx` 运行前挂载校验 | 在同一个三维装箱测试集上，用同一基线求解器依次切换 $\ell = 0, 1, 2, 3, 4$，并刻意构造一个试图在分支里修改校验容差的测试 | 1. 引擎拒绝使用分支内篡改的校验器（或哈希校验报错）；<br>2. 正确输出 L0→L4 逐层违规率与双目标 $(N, C)$ 帕累托前沿 |
| **Gate 4（第四刀）**<br>总开销账本 + 规则变化实验树对比 | 扩展 SQLite `run_overheads` 表记录 Token / 适配耗时 / 求解耗时 / 核验耗时 / 重试次数，跑通规则变化实验树 | 设定一个“开发阶段未预设”的新规则（如：特定货物禁用姿态 $r_i \in \{3,4,5,6\}$ + 顶部预留间隙 $\delta > 0$），在实验树上并行对比“重新生成程序”vs“复用父节点算子局部修补” | 1. SQLite 自动产出完整五维总开销对比表；<br>2. 在等预算上限内验证出两组策略的帕累托前沿与总耗时差异 |
| **Gate 5（第五刀）**<br>文献调研联动 + CO Skills + 一键打包 | 编写三维装箱与 Lean 适配专用 `SKILL.md`（联动 `orx discover` / `orx paper`），增加胜出分支自动封装导出命令 | 让 Coding Agent 针对新规则检索文献算子、通过实验树迭代出胜出分支，最终一键导出可安装运行的独立组合优化求解包 | 1. 新环境一条命令可调用生成的求解包输入实例 $\mathcal{D}, \theta, \ell$；<br>2. 输出经独立 Verifier 全量通过 |

---

## 下一步建议动作

按照老师最后一句“**后续我们先从 `orx` 的一个改造入手，将 `lean + mathlib` 编译等弄进去，然后一个个测试明白才开展新的任务**”，建议紧接着启动 **Gate 1**：
1. 先将 `D:\Lean\boxpack\Boxpack.lean` 与我们在 `CO-Research` 已验证的 `mathlib4` 基座（`~/co-lean-env`）对接，写一个最小 `BoxpackMathlib` 扩展引理（覆盖实数/有理数承压不等式）；
2. 用我们刚搭好的 `orx` 隔离环境（`ORX_DATA_DIR`）实测“分支只存 `.lean` → 自动挂载共享 `.olean` 缓存 → `orx exp run` 秒级完成 + `sorry` 拦截”。
