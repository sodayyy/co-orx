# `_tmp_context` — 临时跨端上下文包（供 Chat 模式 Agent 远程读取）

> **首选统一入口（已合并优化为一份）**：
> - Markdown 纯文本版（推荐 Chat Agent 直接抓取）：[`ASTRA_BRIEF.md`](ASTRA_BRIEF.md)
> - 全文字可复制 Word 版：[`ASTRA_BRIEF.docx`](ASTRA_BRIEF.docx)
>
> **清理方式**：推演结束后在 `E:\co-orx` 执行 `git rm -r _tmp_context && git commit -m "chore: remove temporary handoff context" && git push` 一键移除。

## 配套原始材料目录

- `workspace/`：`AGENTS.md`、`BOARD.md`、`decisions.md`、`notebook.md`
- `docs/`：`openresearch-teardown.md`、`orx-minimal-case-log.md`、`orx-architecture-v2.md`
- `lean-env-snapshot/`：`Boxpack.lean` 与 `mathlib_verify/` 轻量配置/锁文件（不含 `.lake/` 缓存）
