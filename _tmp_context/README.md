# `_tmp_context` — 临时跨端上下文包（供 Chat 模式 Agent 远程读取）

> **临时目录说明**：本目录仅用于把电脑本地 `E:\CO-AutoResearch`、`D:\Lean\boxpack` 与 WSL2 `~/co-lean-env/mathlib_verify` 中的轻量文本/文档/版本锁文件同步到 GitHub，方便无法访问本地磁盘的 Chat 模式 Agent（如 Astra）直接读取。  
> **不包含任何大型缓存或二进制**（已排除 `.lake/` 7.9 GB、`co-orx-target` 2.6 GB、`refs/OpenResearch` 与压缩包）。  
> **清理方式**：推演结束后可执行 `git rm -r _tmp_context && git commit -m "chore: remove temporary handoff context"` 一键移除。

## 文件清单

| 路径 | 原始本地位置 | 用途 |
| :--- | :--- | :--- |
| `handoff/20261222-co-orx-context-and-ideas-antigravity-to-astra.md` | `E:\CO-AutoResearch\tasks\handoffs\...` | 总交接与深度推演底稿（优先阅读） |
| `workspace/AGENTS.md` | `E:\CO-AutoResearch\AGENTS.md` | 多 Agent 协作宪章与双文件系统硬护栏 |
| `workspace/BOARD.md` | `E:\CO-AutoResearch\tasks\BOARD.md` | 当前任务看板（含保留的最小切片 1、2） |
| `workspace/decisions.md` | `E:\CO-AutoResearch\.duck\decisions.md` | 项目关键决策记录 |
| `workspace/notebook.md` | `E:\CO-AutoResearch\.duck\notebook.md` | 工程避坑经验记录 |
| `docs/openresearch-teardown.md` | `E:\CO-AutoResearch\docs\reports\openresearch-teardown.md` | `orx v0.2.30` 源码架构拆解报告 |
| `docs/orx-minimal-case-log.md` | `E:\CO-AutoResearch\docs\reports\orx-minimal-case-log.md` | 30-city TSP 3 节点实验树实测与 5 个改造痛点 |
| `docs/orx-architecture-v2.md` | `E:\CO-AutoResearch\docs\architecture\orx-architecture-v2.md` | 早期 V2 架构蓝图（仅供参考） |
| `lean-env-snapshot/Boxpack.lean` | `D:\Lean\boxpack\Boxpack.lean` | 早期纯 Lean 4 算术容量下界引理 |
| `lean-env-snapshot/mathlib_verify/*` | WSL2 `~/co-lean-env/mathlib_verify/` | 已验证 2.84s 增量编译基座的 `lean-toolchain`、`lakefile.toml`、`lake-manifest.json` 与最小测试文件（不含 `.lake/`） |

## 关联外部公开仓库与文档

- 本仓库（`orx v0.2.30` 独立源码基线）：`https://github.com/sodayyy/co-orx`
- 既有装箱评测与 Lean 参数内核仓：`https://github.com/sodayyy/boxpack-harness`
- 导师论文草稿（Notion）：`https://aillm.notion.site/harness-41bc869cf7b98007a7f7da0ce30abba0`
- 导师三维装箱开源调研（Notion 子页）：`https://aillm.notion.site/748c869cf7b9824d8b4201c8a5adcae7`
- ORX 实验管理笔记（Notion 子页）：`https://aillm.notion.site/ORX-429c869cf7b980158f1cd32bfdec264d`
