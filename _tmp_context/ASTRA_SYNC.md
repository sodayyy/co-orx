# `ASTRA_SYNC.md` — 跨对话状态同步与任务接力文档（`co-orx`）

> **用途**：本文件是给新开 Chat 对话的**最小代价冷启动入口**。新对话**只需先读本文件**即可直接接续上一轮工作，不必重读全部历史文档；仅在需要查原始背景或源码细节时，再按需读取 `ASTRA_BRIEF.md` 或对应代码文件。  
> **关联仓库**：
> - `co-orx`（`orx v0.2.30` 独立源码，已 WSL2 Rust 1.100.0 自编译通过）：`https://github.com/sodayyy/co-orx`
> - `boxpack-harness`（既有 L0–L4 核验器、4 种内部 solver、Lean 参数内核）：`https://github.com/sodayyy/boxpack-harness`
> - 完整背景总纲（按需查）：`https://raw.githubusercontent.com/sodayyy/co-orx/main/_tmp_context/ASTRA_BRIEF.md`

---

## 0. 对话执行约束（强制遵守）

1. **禁止浪费上下文**：不要复述背景、不要重做可视化网页/前端项目、不要重复 Round 1 已确认的结论。
2. **源码实事求是**：所有接口字段、文件名、函数名、定理签名必须对照真实仓库源码核实，严禁编造或混淆“已实测”与“待实现草案”。
3. **强制同步产出格式**：你在本轮结束时，**必须按文末《产出同步模板》输出一段可直接追加到 `ASTRA_SYNC.md` 末尾的完整 Markdown 块**（若你的环境支持直接导出文件，也请同时导出更新后的 `ASTRA_SYNC.md`；若为纯 Chat 模式无推送权限，则把该 Markdown 块单独放进一个代码块中输出，由人类/本地 Agent 一键合并回 GitHub 供下一对话接力）。
4. **必须遵守的 5 条工程硬护栏**：
   - 磁盘红线：大缓存/编译产物只放 WSL2 原生 ext4（不写 C 盘、不在 `/mnt/e/` 跨盘编 Rust/Lean）；
   - 不大改 `orx.db` 表结构与 `crates/orx-host-proto/FROZEN.md` 冻结协议；
   - 独立只读 Verifier / Spec 物理隔离 + SHA-256 校验，不信 solver 自报分数；
   - Lean 4 必须 `#print axioms ⊆ {propext, Classical.choice, Quot.sound}`，L2–L4 优先用 `Rat`，只证规则级性质/下界/剪枝合法性，不碰全三维几何；
   - 总体开销覆盖适配 + LLM + 求解 + 独立核验 + 重试，诚实标注探索性实验与正式评测边界。

---

## 1. 已冻结共识与 Round 1 核实结论（无需重做）

- **总目标与节奏**：围绕导师论文《复杂约束下组合优化 harness 研究》（多车型三维装箱双目标帕累托 $\min (N(\xi), C(\xi))$，$C(\xi)=\sum_j [b_j u_j + c_j m(\xi_j)]$，L0–L4 五层嵌套约束，未预设规则变化下的自动复用与适配），按“一步步来、小结果快沟通”推进；当前优先切入 **最小切片 1（跨源双 Solver + 独立核验 + 规则变化适配）**，再接 **最小切片 2（Lean 4 跨源门禁）**。
- **Round 1 已核实的 4 条源码真相（直接沿用，必须修正）**：
  1. `boxpack-harness/src/constraints.py` 中 `check_all`（L286）与 `check_fleet`（L329）默认 `pressure_model="legacy_b1"` 而非 `"chain_area_v1"` → 接入 `co-orx` 必须强制显式锁死 `chain_area_v1`。
  2. `src/constraints.py` 中 `check_bounds`（L218–221）在 L0–L4 全层级硬编码扣除 `CLEARANCE = 3` cm，与参数化 $\delta \ge 0$ 及任务书口径存在差异 → 接入前需参数化统一。
  3. `cp -al` 共享 inode 不能单独作为 Lean 4 缓存的只读隔离方案 → 必须叠加基座只读权限（`chmod -R a-w`）或改用只读 `LEAN_PATH` / `overlayfs`。
  4. `co-orx/src/local/harness/plan_gate.rs` 仅是 Claude Plan Mode 的只读命令白名单，不是安全/防作弊边界；新增只读 CLI 命令时顺手登记即可，防作弊必须由独立可信宿主入口承担。
- **Round 1 已有探索性探路结果**：
  - 在 20 件货物同车型上跑通 `Constrained EP` vs `jerry800416/3D-bin-packing` 同 Verifier 对照，新增探索性规则“车尾预留 5 cm”后：EP 原解（415 cm）直接复用通过，Jerry 原解（420 cm）1 件越界、缩箱重算（415 cm）通过。
  - **已明确局限（不可夸大）**：20 件全落地未触发 L2–L4 跨层承压；缩车长属于纯几何参数变化而非结构性新规则；尚未接入 `co-orx` 实验树。
- **Round 1 已初步对齐的方向**：
  - 规则适配分级：**先重放旧解 → 依违规见证决定改适配器配置 / 局部修补 / 重写**；
  - 外部 solver 顺序：**Jerry 快速通管道 → 尽快接论文 3.1.2 对齐的 C++ `fontanf/packingsolver`**；
  - 总体开销：**外置 JSONL 事件账本 + `orx-signals` 只接标量指标**；
  - Lean 4 角色：**优先证明规则变化后的下界迁移与剪枝合法性**，直接服务搜索决策。

---

## 2. 当前待办任务（Round 2 — 请本轮直接攻克）

请针对以下 4 个落地点，给出**极简、可直接照着编码的精确设计**（每点尽量精炼在 15–20 行内，拒绝空话）：

- **T2.1 非落地堆叠与真结构性新规则的「违规见证 JSON」契约**
  - 场景：实例必须多层堆叠（真实触发 L2–L4 支撑比例 / 易碎 / 定向重心 / `chain_area_v1` 承压），且引入无法靠改车厢尺寸吸收的真新规则（例如“同规格货物不得同车”或起步价 $b_j$ + 按重计费 $c_j$ 双目标帕累托权衡）。
  - 要求：给出独立 Verifier 输出的最小 `violation_witness` JSON 字段定义，说明 Agent 依据哪些具体字段稳定判定「① 旧解直接复用 / ② 仅改适配器配置 / ③ 局部修补算子 / ④ 触发重写」。
- **T2.2 对齐 `fontanf/packingsolver` 的统一候选解 Schema 与解后修复接口**
  - 要求：对照 `boxpack-harness`（`src/solution_io.py` / `constraints.py`）与 `fontanf/packingsolver` 的 `box`/`boxstacks` 导出格式，给出统一候选解 JSON 的最小字段契约（兼容多车型、6 姿态 $r_i \in \{1..6\}$、双目标 $(N, C)$）；指出 `packingsolver` 接入 L0–L4 时最易失效的 2–3 条约束及最小解后修复/过滤接口签名。
- **T2.3 Lean 4 最小可执行定理签名 + WSL2 防写穿只读隔离方案**
  - 要求：沿用 `boxpack-harness/lean/Parametric.lean`（纯 `Rat`、不碰全三维几何）风格，写出 **1 个**能直接服务「规则收紧或新增起步价 $b_j$ + 按重计费 $c_j$ 后旧下界迁移 / 剪枝合法性」的具体 Lean 4 定理签名与证明骨架（注明前提假设边界）；并给出防共享 `mathlib4` 缓存写穿的最简 WSL2 只读隔离命令方案。
- **T2.4 `co-orx` 切片 1 最小编码改动清单（不碰 `orx.db` 与 `FROZEN.md`）**
  - 要求：① 给出外置 JSONL 开销账本最小事件 schema（覆盖适配/LLM/求解/核验/重试）；② 给出喂给 `orx-signals` 的精确 `::orx::` 标量行示例；③ 对照 `sodayyy/co-orx` 真实路径，列出新增薄 CLI（如 `orx solver`）与可信宿主入口最少要新建/修改的 Rust 文件清单、关键函数与最小回归测试。

---

## 3. 产出同步模板（请本轮严格按此格式输出在回复末尾）

```markdown
## Round N 产出（YYYY-MM-DD ｜ Agent: Astra）

### 核心决策与精确契约
- **T2.1 违规见证 JSON**：（极简 schema + 分级判定规则）
- **T2.2 统一解 Schema 与 `packingsolver` 接口**：（极简 JSON 契约 + 失效约束与修复入口）
- **T2.3 Lean 4 定理签名与 WSL2 只读隔离**：（纯 `Rat` 定理签名 + 隔离命令）
- **T2.4 `co-orx` 最小改动清单**：（JSONL 事件行 + `::orx::` 示例 + Rust 文件/单测清单）

### 新发现的源码事实或风险（如有）
- （仅写经源码核实的事实，标明文件路径与行号；无则写“无”）

### 下一轮最小可执行动作（供 Round N+1 冷启动）
1. ...
2. ...
```

---

## 4. 历史轮次记录

### Round 1 产出（2026-12-22 ｜ Agent: Astra ｜ 已核验并入第 1 节）
- 核实 `constraints.py` 默认 `legacy_b1`、`check_bounds` 全层级硬编码 `CLEARANCE = 3`、`cp -al` 共享 inode 风险、`plan_gate` 仅为只读命令白名单。
- 完成 20 件全落地双 solver（EP vs Jerry）+ 车尾预留 5 cm 探索性探路（EP 415 cm 复用通过；Jerry 420 cm 越界 → 缩箱 415 cm 通过），已明确非盲测与未触及跨层承压边界。
- 建议先推缩小版切片 1，再接 `packingsolver` 与 Lean 4。

<!-- 后续轮次请按第 3 节模板直接追加在此行下方 -->

---

## Round 2 产出（2026-12-21 ｜ Agent: Astra ｜ 已入库并经 Antigravity 交叉复核）

> 核实范围：`co-orx@6c7f8f7`、`boxpack-harness@c739eca`、`packingsolver@0e91b21`。新增接口均为设计草案，尚未实测。

### 核心决策与精确契约

- **T2.1 违规见证 JSON**：采用「强制三层堆叠 + 同规格不得同车」作为下一轮探索性 fixture。
  - 限两辆 T，内尺寸 50×50×153 cm，δ=3，载重 500 kg；六件货物均为边长 50 cm 的立方体。
  - O、P 为定向件各 10 kg；S 两件标准件各 60 kg；A 标准件 60 kg；F 易碎件 40 kg。
  - 旧解自底向上 O/S/S、P/A/F；新规则每车每个 name 至多一件。
  - 交换两车中层 S、A，得到 O/A/S、P/S/F。α=0.8，C8 中心 (25,25)，F 全贴标准件；底件链压分别为 480、400 kg/m²（手算预期，已复核正确，待代码实测）。
  - 独立 Verifier 新增输出契约：
    `{"spec_sha256":"…","candidate_sha256":"…","complete":true,"ok":false,"violation_witness":[{"rule":"UNIQUE_NAME","truck_id":1,"serials":["S-000","S-001"],"actual":2,"op":"<=","limit":1}]}`
  - `complete` 表示检查无截断；`serials` 首项为主体，其余为关联件。比例/压力使用数值，C8 使用点和矩形；按车、规则、主体稳定排序。
  - 在约束判断处分发结构化记录，不反向解析中文报错。摘要不符、核验异常直接隔离。
  - 四级判定：① `complete && ok && 空见证` → 直接复用布局按新价格重算 Pareto；② 全部 `rule` 有已登记配置映射（如 C7→禁旋转）→ 改配置重跑一次（`UNIQUE_NAME` 不映射车厢尺寸）；③ 无配置映射或重跑失败，且全部违规有修补算子、移动件及上层依赖闭包 ≤ 4 件 → 按 serial 顺序试至多 8 个交换/重插候选，每次全量复核；④ 否则触发对应适配逻辑重写，不据此宣称无解。

- **T2.2 统一解 Schema 与 `packingsolver` 接口**：新增独立候选格式 v2，不直接修改既有 `solution_io` v1。
  - 最小 JSON（单件片段）：
    `{"v":2,"coordinate_system":"internal","fleet":[{"truck_id":1,"truck_type":"T","boxes":[{"serial":"S-000","x":0,"y":0,"z":50,"r":1}]}]}`
  - 内部坐标固定左前下、cm、kg；禁止空车，`truck_id` 从 1 连续编号，车型数量另验。
  - 以 `serial` 从可信目录恢复 `name/kind/weight`；定向件仅允许 `XYZ`。
  - **【Antigravity 复核强制纠偏 — 姿态编号表】**：Astra 原草案写为 `r=1..6 → XYZ/YXZ/ZYX/YZX/XZY/ZXY`，与导师论文 3.1.2 节原文冲突。**正式编码统一以论文 3.1.2 节为准**：`1=XYZ(长,宽,高)`、`2=YXZ(宽,长,高)`、`3=XZY(长,高,宽)`、`4=ZXY(高,长,宽)`、`5=YZX(宽,高,长)`、`6=ZYX(高,宽,长)`；解析 `packingsolver` 的字母 `ROTATION` 字符串时直接按字母串查表映射到上述论文编号。
  - 使用 `solution_io` v1 时仅在 I/O 边界反射 x/y，禁止二次反射。
  - `packingsolver` 两种 CSV 公共列：`TYPE,ID,COPIES,BIN,X,Y,Z,LX,LY,LZ,ROTATION`；`boxstacks` 另有 `STACK,GROUP_ID`。
  - `BIN.ID`→车型、`ITEM.ID`→货型；整车模式仅按 `BIN.COPIES` 展开一次，核对 `ITEM.COPIES` 一致，`STACK` 行不生成货物；`ITEM.X/Y/Z` 直接作放置坐标不重复累加栈高；校验 `LX/LY/LZ`；缺件、重复、未知身份拒收。
  - 易失效三组：A1/C5/C6 支撑及易碎；C7/C8 定向姿态及上件重心；C9 链式承压。
  - 新增 `repair(candidate, witnesses, spec, budget) -> Candidate | None`（移顶/换底、回正居中、重件下移，`None` 表示丢弃）。
  - 宿主显式调用 `check_fleet(fleet, truck_catalog, catalog, level=4, support_ratio=0.8, pressure_model="chain_area_v1", require_complete=True)` 并执行新增规则；δ 非 3 前先贯通参数。仅核验通过后由宿主附 `objectives:{N,C}`（精确有理数归档，仅同 Spec 内非支配筛选）。

- **T2.3 Lean 4 定理签名与 WSL2 只读隔离**：拟在 `lean/Parametric.lean` 的 `Boxpack.Parametric` 命名空间加入下界迁移引理（沿用 `Init.Data.Rat.Lemmas`，待本地 `lake build` 实测）。

  ```lean
  theorem transferLB {L : Type} {old new : L → Prop} {f g : L → Rat} {b : Rat}
      (sub : ∀ x, new x → old x)
      (inc : ∀ x, new x → f x ≤ g x)
      (lb : ∀ x, old x → b ≤ f x) :
      ∀ x, new x → b ≤ g x := by
    intro x hx
    exact Rat.le_trans (lb x (sub x hx)) (inc x hx)

  #print axioms transferLB
  ```

  - 规则收紧取 `g=f`；新增计费须另证每个新可行解总费用不降；公理集 ⊆ `{propext, Classical.choice, Quot.sound}`。
  - WSL2 防写穿隔离方案：独立依赖基座 `/opt/co-orx/lean-base` 设 `root:root` + `chmod -R a-w`，无特权用户通过 `bwrap --unshare-all --die-with-parent --ro-bind / / --bind "$PWD" /work --chdir /work --tmpfs /tmp --setenv LEAN_PATH ...` 运行 `lean`（注：需先实测 WSL2 `CO-Research` 内核对 `bwrap` 非特权命名空间支持，不支持时退化为 `chmod -R a-w` + 只读 `LEAN_PATH`）。

- **T2.4 `co-orx` 最小改动清单**：宿主独写外置 JSONL，数据库与冻结协议零改动。
  - 最小事件行：
    `{"run":"r1","seq":3,"attempt":1,"phase":"solve","start_ms":30,"end_ms":90,"status":"ok","tokens_in":0,"tokens_out":0,"cost_usd_micro":0}`
  - 宿主输出至采集 stdout 的标量行：
    `::orx:: {"step":1,"m":{"verified":1,"truck_count":2,"fleet_cost":320,"wall_ms":104,"retries":0}}`
  - 最小 Rust 改动面（经 `co-orx/src/main.rs` 实核）：`src/main.rs`（`Command::Solver`、`command_name`、`dispatch`）、`src/commands/mod.rs`、新建 `src/commands/solver.rs`（仅接白名单任务 ID，禁止 CLI 传入任意核验器路径）、新建独立可信宿主二进制（建议命名为 `src/bin/co_orx_host.rs` 而非 `astra_host.rs`）。不碰 `plan_gate`（暂不增只读查询）、`orx.db` 与 `FROZEN.md`。

### 新发现的源码事实（Round 2 核实）
- `boxpack-harness/src/constraints.py:157–180`：C8 检查直接堆放在定向件上的上层货物重心。
- `boxpack-harness/src/constraints.py:309–322,328–354`：A1 适用于非易碎上层件；`check_fleet` 当前返回字符串列表。
- `boxpack-harness/src/solution_io.py:16–35`：JSON v1 使用 `right_rear_bottom` 坐标，`export_solution` 会反射 x/y。
- `packingsolver/src/box/solution.cpp:346–380`、`src/boxstacks/solution.cpp:492–567`：ITEM 行重复写入 `bin.copies`，不能二次展开。
- `packingsolver/src/box/instance.cpp:14–24`、`src/boxstacks/instance.cpp:14–24`：`ROTATION` 导出为字母姿态串而非整数。
- `co-orx/src/main.rs:68,1686–1689,1743–1746`：新增 CLI 必改枚举、`command_name` 和 `dispatch` 三处（已复核无误）。
- `co-orx/crates/orx-signals/src/lib.rs:637,924–949`：信号按精确行首前缀 `::orx:: ` 与 `m` 对象解析。

### 下一轮最小可执行动作（进入实测编码阶段）
1. 本地实现 6 件三层堆叠 fixture、结构化 `violation_witness` 与 `UNIQUE_NAME`（含 A1/C6/C8/C9 单项负例），实测验证旧规通过 → 新规仅一组冲突 → 跨车交换通过。
2. 接入 `box`/`boxstacks` CSV 金样（按论文 3.1.2 姿态编号映射）与独立宿主快照核验，跑通一次“失败 → 修复 → 重验”的外置 JSONL 账本与 `::orx::` 信号解析；并在 WSL2 `CO-Research` 实测编译 `transferLB`、记录 `#print axioms` 与基座防写穿测试结果。

