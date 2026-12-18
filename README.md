# co-orx

`co-orx` 是从 `alphaXiv/OpenResearch`（`orx v0.2.30`，上游提交 `5d30411`，MIT 协议）独立提取的 `orx` 源码基线仓库，用于后续分阶段整合组合优化求解器（solvers）与 Lean 4 / Mathlib4 形式化验证工具链。

## 上游来源与提取边界

- **上游基线**：[alphaXiv/OpenResearch](https://github.com/alphaXiv/OpenResearch) `v0.2.30`（commit `5d30411`），完整保留原 MIT `LICENSE` 与 `CITATION.cff`。
- **已剥离的上游非源码内容**：`.github/`（上游发布与 CI 配置）、`e2e/`（Playwright 端到端测试）、`dist-workspace.toml`、`.agents/`、上游贡献者说明（`AGENTS.md`/`CLAUDE.md`）以及 10 份多语言 `README.*.md`。
- **按编译依赖完整保留的内容**：
  - `src/`、`crates/`（`orx-host`、`orx-host-proto`、`orx-keep`、`orx-signals`）、`build.rs`、`Cargo.toml`、`Cargo.lock`
  - `agent-skills/`、`agent-playbook/`、`SYSTEM_PROMPT.md`、`SKILL.md`（编译期通过 `build.rs` 与 `include_str!` 嵌入）
  - `ui/`（React + Vite 前端，其中 `ui/messages/en.json` 为编译期依赖；Debug 构建允许缺少 `ui/dist`）
  - `demo/nanochat/`、`linux/`、`macos/`、`windows/`、`tests/`（`src/local/demo.rs`、`src/commands/app.rs`、`build.rs` 与 workspace 成员 `tests/support` 在编译期直接引用）
  - `arc/`（上游架构设计说明文档，便于后续改造参考）

## 目录概览

| 路径 | 职责 |
| :--- | :--- |
| `src/main.rs`、`src/commands/` | CLI 命令树、`orx up` 本地控制面（Axum HTTP/SSE） |
| `src/store.rs`、`src/store/` | SQLite 状态库（`orx.db`）与表结构迁移 |
| `src/local/` | 本地项目、Git 分支实验树、Worktree 隔离与 Coding Agent 适配层 |
| `src/engine/` | Run 状态机、提交栅栏、Watcher 与计算后端适配器 |
| `crates/orx-*` | 进程托管（`orx-keep`）、远端执行协议（`orx-host*`）、日志信号折叠（`orx-signals`） |
| `agent-skills/` | 内嵌给外部 Agent 使用的模块化 `SKILL.md` |
| `arc/` | 架构参考文档（实验树、存储、远程执行、重启恢复等） |

## 从源码构建

- 仅校验 / Debug 构建 CLI（无需先构建前端 `ui/dist`）：
  ```bash
  cargo check --workspace
  cargo build --bin orx
  ```
- 若在 WSL2 环境下对跨盘源码编译，建议将 `CARGO_TARGET_DIR` 指向 Linux 原生 ext4 目录（避免跨文件系统编译慢 IO）。
- Release 构建需先在 `ui/` 下执行 `pnpm build` 生成 `ui/dist`，再执行 `cargo build --release --bin orx`。

## 后续方向

1. 在干净基线上跑通本机源码编译与单测，确认与上游二进制行为一致。
2. 以增量方式接入外部组合优化求解器（solvers）与跨源评测模块。
3. 探索 Lean 4 / Mathlib4 验证工具链与 `orx` 实验树/执行引擎的解耦集成。

## License

MIT License. Upstream copyright (c) 2026 alphaXiv; see [LICENSE](LICENSE).
