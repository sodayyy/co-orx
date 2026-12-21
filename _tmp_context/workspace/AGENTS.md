# AGENTS.md — Multi-Agent Collaboration Charter (`CO-AutoResearch`)

> 本文件是 `E:\CO-AutoResearch`（WSL2 软链 `~/CO-AutoResearch`）的**跨 Agent 协作总宪章**。无论当前接入的是 **GPT / Codex、DeepSeek、Claude Code 还是 Antigravity（Gemini）**，开始任何实质工作前都必须先阅读本文件与 `tasks/BOARD.md`。

---

## 1. 项目使命（Project Mission）

本项目旨在重做并构建一套面向**组合优化（Combinatorial Optimization, CO）与形式化验证（Lean 4 / Mathlib4）**的自动化科研与求解器合成底座（类似 `alphaXiv/OpenResearch` 的 `orx` CLI + `agent-skills` 体系）：

1. **短中期核心目标**：拆解 `alphaXiv/OpenResearch` (`orx`) 架构，复用其 Git worktree 实验树与状态管理思想，重做适配组合优化 + Lean 4 形式化证明的自主科研外骨骼与 `SKILL.md` 技能集。
2. **长期终极目标**：用户输入优化目标与参数 → 多 Agent 协同形式化建模、演化算法、Lean 定理/边界证明与基准验证 → **一键生成并打包可独立使用的组合优化求解包**。

---

## 2. 双文件系统铁律（Dual-Filesystem Rule — 必读）

本机采用 **Windows (E 盘共享代码/文档) + WSL2 专用发行版 `CO-Research`（位于 `E:\WSL\CO-Research\ext4.vhdx`）** 协同工作：

- **共享工作区（代码、文档、Specs、Skills、任务交接）**：
  - Windows 路径：`E:\CO-AutoResearch`
  - WSL2 路径：`~/CO-AutoResearch`（软链指向 `/mnt/e/CO-AutoResearch`）
  - 所有跨端/多模型 Agent（Windows 客户端或 WSL2 终端内的 Codex/Claude Code/DeepSeek）统一通过该目录读写源码、设计文档、任务板与交接单。
- **重型 Lean 4 / Mathlib4 编译与缓存区（禁止放 `/mnt/e/`）**：
  - WSL2 原生 ext4 路径：`~/co-lean-env/`（当前已验证底座：`~/co-lean-env/mathlib_verify`）
  - **严禁**直接在 `/mnt/e/...`（NTFS 9p 跨盘挂载）下运行 `lake build` 或存放 `.lake/`，否则上万个 `.olean` 小文件的 IO 会慢 10 倍以上。
  - 每次需要编译或验证 Lean 4 代码时，进入 WSL2 `CO-Research` 并在 `~/co-lean-env/` 下操作，或将项目中的 `.lean` 源码同步/链接到 `~/co-lean-env/` 内执行 `lake build`。

---

## 3. 多 Agent 分工模板（Role Matrix）

任何模型（GPT/Codex、DeepSeek、Claude Code、Gemini）均可按需认领以下角色，避免多个 Agent 同时修改同一份核心代码产生冲突：

| 角色 | 典型职责 | 主要产出目录 | 推荐适配倾向 |
| :--- | :--- | :--- | :--- |
| **Architect / Reviewer** | 架构设计、ADR 决策、实验树/接口契约审查、Cross-Check | `docs/architecture/`, `docs/decisions/` | 强推理模型（GPT / Claude / Gemini） |
| **Codebase Researcher** | 拆解 `OpenResearch` 等参考库、文献与求解器生态调研 | `refs/`, `docs/reports/` | 长上下文分析模型 |
| **Formalizer (Lean 4)** | 数学建模、约束/下界/算法性质形式化、Mathlib 引理证明 | `lean/`, `~/co-lean-env/` | 数学/Lean 擅长模型（DeepSeek / GPT / Claude） |
| **Implementer & Packager** | CLI 底座开发、`SKILL.md` 编写、求解器优化与打包测试 | `src/`, `skills/`, `specs/` | 编程执行模型（Codex / Claude Code） |

### 并行开发隔离规则
- 当多个 Agent 需要**同时修改 `src/` 或 `skills/`** 时，必须使用 **Git 分支或 `git worktree`** 隔离，严禁两个 Agent 同时在 `main` 上直接覆写同一个文件。
- 接手任务前，先在 `tasks/BOARD.md` 认领状态并标明当前负责 Agent（如 `[IN PROGRESS - Codex]`）。

---

## 4. 标准化任务交接协议（Handoff Protocol）

当一个 Agent 完成阶段性工作并需要交给另一个 Agent（例如从 Research 交给 Architect，或从 Algorithm 交给 Lean Formalizer / Packager）时，**必须在 `tasks/handoffs/` 下新建交接文件**：

- **命名格式**：`YYYYMMDD-<topic>-<from>-to-<to>.md`
  - 示例：`20261201-openresearch-teardown-gemini-to-gpt.md`
- **必备结构**：
  1. **Context（背景与目标）**：当前解决了什么问题，对应 `tasks/BOARD.md` 哪一项。
  2. **Artifacts Changed（产出与变更清单）**：新增/修改的文件路径与关键分支名。
  3. **Verification Evidence（实测验证证据）**：实际跑过的命令、测试输出、构建耗时（严禁虚构未执行的测试）。
  4. **Open Questions & Risks（未决问题与风险）**：需要下一个 Agent 或人类导师拍板的点。
  5. **Next Action（明确下一步指令）**：接收方 Agent 拿到后第一件要做的事。

---

## 5. 硬性安全护栏（Guardrails）

1. **禁止篡改已锁定的 Verifier 与 Specs**：`specs/` 下的独立问题校验器与评测契约一旦锁定，任何优化 Agent 不得私自放宽容差或修改判定逻辑；确需变更必须在 `docs/decisions/` 记录 ADR 并由 Reviewer/人类确认。
2. **禁止从零编译 `mathlib4`**：在 `~/co-lean-env/` 创建或更新任何依赖 `mathlib` 的 Lean 项目时，**必须先执行 `lake exe cache get`** 确认官方 `.olean` 预编译缓存拉取成功，再运行 `lake build`。绝不允许跳过缓存触发数小时的本地全量编译。
3. **禁止将大体积参考仓库提交到主库**：参考源码（如 `alphaXiv/OpenResearch`）请克隆到 `refs/` 下（已被 `.gitignore` 忽略），拆解结论沉淀到 `docs/reports/`。
4. **实事求是原则**：任何实验指标、Gap、运行时间和定理证明结果，必须来自真实执行日志（`lake build` 退出码为 0 且无 `sorry`）。
