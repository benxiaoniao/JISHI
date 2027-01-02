# 评估 · Python 参考执行器退役（M380，0.4.3 A 段地基）

> 对应 `docs/路径图-0.4.3.md` §2.2 / §5（M380 第 3 项）、用户 2027-01-02 指令 ②：
> 「既然退役了就完整退役吧，我担心影响后续开发，也想减轻一些开发压力」。
> 本站只做**盘点与路线**（不改代码、不删文件）；落地在 **M381（编译器共享）→ M382（判据迁移）→
> M383（删除与单源）**。
>
> ⚠️ 用户 2027-01-02 补充要求（贯穿 M381–M383）：**Python 宿主相关的测试一并去掉，但不能影响
> 现有基石语言的功能**。因此本评估把「每条断言退役后由谁承载」写成硬前置：**先建替代判据网
> （M382）→ 对拍通过 → 再删实现（M383）**；任何删掉的断言必须在 §6 对照表里有去向，不许把
> 「删测试」当「测试变绿」。

---

## 1. 结论摘要

1. **可行**：三个前提 0.4.2 已具备——Rust 前端（`frontend` crate）+ 自举前端（`selfhost/*.jsh`）都能全语言
   编译；Rust 宿主（VM + 树遍历 `walk.rs` + JIT/AOT）覆盖全部语言语义与诊断
   （`check_engines 228/224/0`、`check_walk 186/0` 全绿）；原先只有 Python 侧能做的 `包.加载`
   等能力 Rust 发行版已补齐（M280；仅 `Walker` 明确报不支持）。
2. **对象规模**（本次实测，2027-01-02）：`oracle/jishi/*.py` 42 个文件 **34,733 行** +
   `oracle/jishi/stdlib/*.py` 63 个文件 **25,162 行** = **59,895 行**；其中**执行器/前端/标准库实现
   约 42,483 行**（§2）。
3. **依赖面**：`tests/` 355 个 `.py` 里 **207 个** import `oracle.jishi`（其中执行器实现 108、前端实现
   122、工具/元数据 124、只碰工具/CLI 43、两者都有 66）；**179 个**测试文件源码提到
   `oracle.jishi.cli`；`tools/` 75 个 `.py` 里 **36 个**引用 `oracle`（其中 9 个是纯文本提及/子进程调用，
   27 个 import 模块）；CI 有 **4 处** `python -m oracle.jishi.cli` 调用 + `core/build.py`（pyo3）。
4. **路线（三站，顺序不可颠倒）**：
   - **M381 编译器共享**：Python 侧 `parser/compiler/tokenizer` 变成 `_core`（pyo3，内部即
     `frontend` crate）的薄壳；`JISHI_FRONTEND` 默认 `rust`（共享）；`python -m oracle.jishi.cli 程序.jsh`
     执行入口转发 Rust 宿主；缺 `_core` 明确报错、不静默回落。
   - **M382 判据与夹具迁移**：`check_engines` / `conformance` / `引擎快照` / `对拍` / 自测 / CI 的
     Python 路退场，改「Rust VM / Rust 树遍历 walk / 自举前端 + 冻结基线」；**逐文件迁移或删除测试**，
     每条被删断言登记去向；测试总数下降如实记账。
   - **M383 删除 + 元数据单一来源 + 文档清扫**：删执行器/前端/标准库实现（约 42.5k 行）；
     语言卡/规格/签名表从**冻结数据源**生成且与 0.4.2 成品**逐字节相同**；文档/`AGENTS.md` 从
     「三前端三执行器」改成「两前端（Rust 主导 + 自举验证）+ 两引擎（VM + 树遍历参考）+ 多种执行形态」。
5. **语言功能零损伤的判据**：M383 删完后，现有语言能力判据全部由不依赖 Python 实现的承载者执行且全绿：
   `tests/cases` + golden、`tests/error_cases` 101、`conformance` 226 基线、`check_walk`、
   `check_engines` 新口径、自举前端对拍、wasm 解释器、三平台 CI；**不删任何只测语言行为的断言**
   （只删/改「测 Python 实现细节」的断言，且先补等效承载）。

---

## 2. 家底（实测 2027-01-02）

### 2.1 文件与行数（`oracle/jishi`）

| 类别 | 文件 | 行数 | 退役处置（M383） |
|---|---|---:|---|
| **执行器** | `interpreter.py` | 1,381 | **删** |
| | `vm.py` | 1,246 | **删** |
| | `runtime.py` | 4,738 | **删** |
| | `blockscope.py` | 488 | **删**（若 checker 仍用其逻辑，必要部分先迁到 `_core`/工具函数） |
| **前端** | `parser.py` | 2,946 | M381 变薄壳 → M383 **删** |
| | `compiler.py` | 2,074 | 同上 |
| | `tokenizer.py` | 935 | 同上 |
| | `serialize.py` | 188 | 同上 |
| | `jishilib.py` | 379 | **删**（基石库展开由 `frontend` 负责） |
| **标准库实现** | `stdlib/*.py`（63 个文件） | 25,162 | **删**（`stdlib-jishi/*.jsh` 保留，是被编译库；Rust 原生实现留 Rust 侧） |
| **CLI** | `cli.py` | 2,946 | **执行入口改转发 Rust 宿主**；工具子命令留下者瘦身（M381 过渡，M383 收口） |
| 工具/元数据（保留） | `ai.py` 1,830 · `errors.py` 1,252 · `opcodes.py` 541 · `jbc.py` 430 · `errcodes.py` 416 · `langdata.py` 57 · `wasm_info.py` 55 · `doc.py` 159 · `version.py` 75 · `protocol.py` 43 · `optables.py` 38 · `fmt_printer.py` 560（格式化打印可留工具） | | **保留**（`ai.py` 数据源在 M383 改成读冻结数据；`errors.py` 留作错误码/渲染工具，或按单源迁移后留壳） |
| 其它工具/宿主移植件 | `lsp.py` 1,781 · `packcmd.py` 1,541 · `packages.py` 856 · `localpkg.py` 758 · `typecheck.py` 723 · `dap.py` 680 · `lineedit.py` 507 · `mcp_server.py` 467 · `formatter.py` 430 · `declcheck.py` 344 · `sandbox.py` 296 · `stdtype.py` 266 · `repl.py` 253 · `scope.py` 175 · `engines.py` 136 · `incremental.py` 130 · `cache.py` 119 | | **随 Python CLI 退场一并清**：这些能力 Rust 宿主已移植（LSP/包管理/检查/格式化/DAP/MCP/REPL/sandbox March 2026 起迁完）；只保留仍被工具/测试 import 的纯工具函数（M383 按引用清点） |
| **合计** | 42 个 `.py` + `stdlib/*.py` 63 个 | **59,895** | 退役对象 ≈ **42.5k 行**；留作开发工具的 ≈ 17k 行（含 ai/errors/opcodes/jbc/打包/算法工具等，M383 再按引用精确核） |

### 2.2 测试依赖面（AST 统计 `tests/*.py`，355 个文件）

| 类别 | 文件数 | 主要模块（文件数） |
|---|---:|---|
| import `oracle.jishi` | **207** | — |
| ├ 执行器实现 | **108** | `interpreter` 86 · `vm` 53 · `stdlib` 21 · `runtime` 11 |
| ├ 前端实现 | **122** | `compiler` 95 · `parser` 46 · `tokenizer` 38 · `serialize` 52 |
| ├ 工具/元数据 | **124** | `ai` 49 · `errors` 83 · `version` 5 · `errcodes` 5 · `opcodes` 11 |
| ├ 两者都有（执行器 + 前端） | 66 | — |
| ├ 只碰工具/元数据/CLI | 43 | — |
| 不 import `oracle` | 148 | — |
| 源码提到 `oracle.jishi.cli`（子进程/夹具） | **179** | — |

> 口径：按 AST 的 `import`/`from … import` 统计（`from oracle.jishi import interpreter` 也计入）。
> 路径图 §3.3 旧数「218/357 文件 import oracle」是文本检索口径；本表给出可复算的模块分类。
> 另：`tests/conftest.py` 不 import oracle（只做夹具），但许多测试的公共 helper（如
> `run_cli`/`run_script` 类）内部会 `python -m oracle.jishi.cli`——这正是 179 个文件的来源。

### 2.3 工具依赖面（`tools/*.py`，75 个文件；36 个引用 `oracle`，27 个 import 模块）

| 角色 | 工具（举例） | 现依赖 | 处置 |
|---|---|---|---|
| 一致性/对拍工具 | `check_engines.py`（interpreter/vm/compiler/errors）· `conformance.py`（compiler/parser/tokenizer/errors）· `对拍_子进程.py`（cli）· `引擎快照.py`（cli）· `下游回归.py`（cli 仅 `--引擎 python`） | 执行器 + 前端 + CLI | **M382 改口径**：删 Python 引擎列；快照/对拍改 `jishi-rs`（或 `--walk`）；保留语料/冻结基线 |
| 体检探针 | `probe_builtins.py` · `probe_runtime_errors.py` · `probe_stdlib.py` · `probe_capabilities.py` · `probe_errcodes.py` · `audit_language.py` | 执行器 + 前端 | **M382 迁移**：只留 Rust VM / walk / 自举（及所需冻结期望）；错误码静检留 `errors.py`/`errcodes.py` 工具函数 |
| 性能尺子 | `bench_frontend.py`（parser/tokenizer）· `benchmark.py` · `bench_jishilib.py`（compiler/interpreter/vm）· `arch_baseline.py`（仅文本提「Python 参考」） | 前端 + 执行器 | **M382**：`bench_frontend` 去掉 Python 参考列（改 Rust vs 自举）；`benchmark.py`/`bench_jishilib` 改 Rust 宿主；`arch_baseline` 口径改写（历史 JSON 保留） |
| 元数据/生成器 | `ai.py` 消费者：`gen_langdata_rs.py` · `gen_signature_cache.py` · `gen_stdlib_sigs.py` · `audit_ai_card.py` · `release_meta.py` · `build_release.py` · `docs_examples.py`（`--引擎 py`）· `eval_ai.py` | `ai`/`stdlib`/`cli` | **M383 换源**：从冻结的 `data/` 快照生成（§5）；`docs_examples` 删 `--引擎 py`；生成产物须与 0.4.2 逐字节同 |
| 打包/发布 | `publish_github.py`（仅 `packages`）· `publish_pypi.py`（文本提到）· `entry_cli.py`（cli）· `entry_mcp.py`（mcp_server）· `publish_*` | Python CLI 入口/打包 | M383：若 Python 包不再带 CLI 则 `entry_cli.py`/PyInstaller 入口退出；`publish_pypi` 是否继续发「工具包」在 M383 评估记明 |
| 一次性/普查 | `gen_errcodes_rs.py` · `survey_m296.py` · `selfupdate` 工具 | cli/parser | 保留为历史工具或随源删除（记明） |
| 其它 | `arch_baseline`/`arch_profile`/`自举固定点`/`自助…` | 仅文本/无 | 保留（自举固定点只 import `jbc/opcodes`，均保留） |

### 2.4 仅 Python 侧持有的能力核对：**无**

- `包.加载`：Rust 发行版已支持（M280），仅树遍历 `walk.rs` 明确报不支持（记在 M389 可选补）。
- LSP / MCP / DAP / 格式化 / 静态检查 / 包管理（安装/卸载/列表/发布/索引/检查）/ REPL / sandbox /
  `--lang-spec` / `--ai-card` / `--wasm-info`：Rust 宿主均已移植并有测试（`check_cli`、m90、m369…）。
- 结论：删 Python 执行器**不会净丢任何用户可见能力**；前提是 M382 的判据网先就位。

### 2.5 元数据/生成器事实源（M383 必须迁移）

| 产物 | 生成器 | 现事实源 | 迁移方案（M383） |
|---|---|---|---|
| `rust/src/langdata.rs` | `tools/gen_langdata_rs.py` | `oracle/jishi/ai.build_lang_spec()` → 又扫 `tokenizer.KEYWORDS`、`runtime` 内建表、`stdlib/*.py` 文档串 + `stdlib-jishi/*.jsh` | 冻结 `oracle/jishi/data/lang_spec.json`（或 `stdlib_spec.json`），生成器只读数据；`--check` 产物与 0.4.2 逐字节同 |
| `rust/src/stdlib_sigs.rs` | `tools/gen_stdlib_sigs.py` | `stdlib/*.py`（`ast.parse` 公开函数签名 + 参数名）+ `stdlib-jishi/*.jsh` 同形状 | 同上一份 `stdlib_spec.json`（模块/函数/sig/doc/参数名/types），两生成器共用 |
| `oracle/jishi/data/stdlib_sigs.json` | `tools/gen_signature_cache.py` | `ai._stdlib_api_现算()` + types | 从同一份 `stdlib_spec.json` 生成；`test_m212` 对账改为对数据源 |
| 错误码表（`rust/src/errcodes.rs`） | `tools/gen_errcodes_rs.py` | `oracle/jishi/errors.py` + `cli._all_error_codes` | `errors.py` 保留为工具元数据（错误码/渲染），`gen_errcodes_rs` 只依赖这份；`cli._all_error_codes` 清单转存 `data/` |
| 静态检查问题码 | `ai.py::checker.CHECK_CATALOG` 投影 | `checker.py` | 冻结进 `lang_spec.json` 的 issues 段（或保留 `checker` 目录常量作工具数据） |
| `wasm/jishi-wasm.json` / `docs/发布元数据/*.json` | `gen_wasm_manifest.py` / `release_meta.py` | `version.py` / `ai.py` | 改读 `version.py` + 冻结数据源；产物逐字节同 |

> 判定标准：M383 三个生成器 `--check` 全过，且生成出的 `langdata.rs` / `stdlib_sigs.rs` /
> `stdlib_sigs.json` 与 0.4.2 成品**逐字节相同**（有意变更要单独提交并写清理由）。

---

## 3. 三站路线（与路径图 §5 对齐，含本站核对后的补充）

### 3.1 M381 · 编译器共享（Python 工具链切到 `_core`）

- Python 侧 `parser` / `compiler` / `tokenizer` 模块保留 API 外形（`parse_source` / `compile_source` /
  `tokenize` 等），内部改为调用 `_core`（pyo3 扩展，`core/build.py` 产物，底层是 `frontend` crate）；
  **缺 `_core` 明确报错 + 指路 `python core/build.py`**，不静默回落 Python 实现。
- `JISHI_FRONTEND` 默认由 `python` 改 `rust`（共享）；若还能选到旧实现，打「已弃用（0.4.3 删除）」。
- `python -m oracle.jishi.cli 程序.jsh` 的执行入口转发 Rust 宿主（`jishi-rs` 优先，`jishi` 次之）；
  工具子命令（`--lang-spec`/`--ai-card`/`测试` 等）暂留，M383 收口。
- CI：核对三平台 `python core/build.py` 真跑（Windows/macOS/Ubuntu 已在跑，M381 验证 3.13 下可用）。
- **判据**：`python -m oracle.jishi.cli` 与 Rust 宿主在 219 语料 + 101 错误语料的 `--ast` / `--check` /
  `--dump-bytecode` / 运行输出 / `--json-errors` 逐字节同（conformance compare 口径，python 列 = `_core`）；
  `tests/test_m381_shared_compiler.py`（默认走 `_core`、缺 `_core` 报错、非静默回退、弃用警告、两宿主逐字节同）。
- **边界**：不删任何 Python 实现（M383 才删）；不改任何行为/输出。

### 3.2 M382 · 判据与夹具迁移（Python 执行器退出一致性主判据）

- `tools/check_engines.py`：删「Python 树遍历 / Python VM」两列 → 新口径 **Rust VM vs Rust 树遍历
  `walk.rs`**（+ 自举前端可选）；保留语料与豁免清单，重算数字（旧 `228/224/0` 记账，新口径必须 0 不一致）。
- `tools/conformance.py`：删 `--frontend python`；`emit/compare` 只剩 `rust`（共享）与 `selfhost` 两列；
  冻结基线 226 不动（本版无语法改动 hash 应一致）。
- `tools/引擎快照.py` / `tools/对拍.jsh` / `tools/对拍_子进程.py` / `tools/批跑.py` / `tools/ci.py` /
  `oracle/jishi/engines.py`：Python 路改 Rust 宿主/共享前端或删除；CI 里所有
  `python -m oracle.jishi.cli 程序` 调用改 `jishi-rs`；`--标签 python` 自测路改为共享/Rust 或删。
- **测试夹具迁移（本评估重点）**：按 §4 分类处理 207 个 import oracle 的测试与 179 个提到 CLI 的测试：
  - 只测语言行为的：保留断言，把执行入口从 Python 解释器换成 `jishi-rs` / `--walk` / 自举 / golden 快照；
  - 测 Python 实现细节的（解析器 AST 类对象、Python VM 内部帧/对象、Python 标准库函数对象等）：
    **迁移为 `_core`/Rust 对应输出，或在等效替代判据建成且文档写清后删除**；
  - 只测「Python CLI 子命令」的：改测 Rust 宿主同子命令（Rust 已实现）或删除（若该子命令随 CLI 退役）。
- **判据**：新口径 `check_engines` / `check_walk` / `conformance` 全绿 0 不一致；
  `python -m oracle.jishi.cli 测试 examples/packages`（共享前端）与 Rust 宿主结果同；三平台 CI 绿；
  **测试总数下降如实记账**（基线随 `--写基线` 重写，标「M382 判据迁移减 N 项」），
  `docs/测试跳过说明.md` + D 记录列出每类被删断言去向。

### 3.3 M383 · 删除实现 + 元数据单一来源 + 文档清扫

- 删除 §2.1 标「删」的模块；保留开发工具与 `stdlib-jishi/*.jsh`、`frontend/`、`core/`。
- 元数据单一来源（§2.5）：三生成器换源，`--check` 全过、产物与 0.4.2 逐字节同。
- 测试清扫：删只测 Python 实现的测试文件；`ai.py` 相关测试改读数据源；全量三节绿 + 实测总数/墙钟。
- 文档/硬约束：全仓去「三执行器 / 三前端 / Python 参考执行器 / Python VM 对照」表述 →
  「两前端（Rust 主导 + 自举验证）、两引擎（VM + 树遍历参考）+ 多种执行形态（Tier 0/1/2/AOT）+ 冻结基线」；
  `AGENTS.md` 硬约束 #2 改写；`docs/语言规格.md` / README / `--ai-card` / `langdata.rs` 重生成；
  `pyproject.toml` 不再声明已删模块。
- CI：去 `python -m oracle.jishi.cli` 执行用途；`examples/packages` 测试改 Rust 宿主；自测剩 Rust 路
  （自举路可选）；`core/build.py` 只在需要 `_core` 的生成器/校验 job 上跑。
- **判据**：`grep` 确认 `oracle/jishi` 无执行器/前端/标准库实现（行数从 59,895 降下来并写入 D 记录）；
  全量三节全绿；三生成器 `--check` 全过且产物逐字节同；`docs_examples` / `release_meta` /
  `wasm_manifest` 检查照过；三平台 CI 绿；墙钟下降记入 M390 账。

---

## 4. 测试/工具逐类处置（M382 执行清单）

| # | 现行测试族（示例） | 现在靠什么 | 退役后承载 | 处置 |
|---|---|---|---|---|
| 1 | 语言 golden 行为：`tests/cases/*.jsh` 的 stdout/stderr/退出码（`tests/test_golden.py` 等） | Python 解释器 in-process | **Rust VM**（`jishi-rs`）+ **Rust 树遍历 `walk.rs`** + 冻结快照（`tests/cases` golden 文件） | 保留所有用例与断言；执行入口换 Rust；比对文件不变 |
| 2 | 错误快照：`tests/error_cases` 101（行列/E 码/提示/`--json-errors`） | Python 前端/执行器 | **Rust 前端 + Rust VM**（四形态 Tier0/1/2/AOT 已有 m361 判据）+ 自举前端 `--json-errors` | 保留 101 全量；删 Python 列 |
| 3 | 一致性夹具：`conformance` tokens/AST/bytecode/diagnostics 226 | Python 前端列 vs Rust 前端/自举 | **Rust 前端（共享）vs 自举前端**；冻结基线 226 不动 | `conformance.py` 删 python 列；基线文件不改；hash 一致 |
| 4 | 引擎一致性：`check_engines`（树遍历 / Python VM / Rust VM；旧 228/224/0） | 3~4 引擎 | **Rust VM vs Rust walk.rs**（+自举执行同 + **IR 解释器 `JISHI_IR=1`** 差分 fuzz 守多形态一致）；旧数记账 | 改 `check_engines.py`；保留语料与豁免；新口径 0 不一致 |
| 5 | 执行器快照：`tools/引擎快照.py`（真 CLI 行为快照） | `python -m oracle.jishi.cli` 子进程 | **`jishi-rs` 子进程** vs 同一份冻结快照（快照文件不改；先验证 Rust == Python 快照） | 改子进程命令；快照差异即红（回归保护） |
| 6 | 对拍/批跑真实负载：`tools/对拍.jsh`、`对拍_子进程.py`、`批跑.*` | Python CLI 作为一条引擎腿 | **Rust VM / walk / 自举前端**；性能尺子 | `--frontend python` 删；`对拍_子进程` 改 Rust；`批跑` 只跑 pytest |
| 7 | 自测（`tools/自测.jsh`，CI 两路） | `--被测 python -m oracle.jishi.cli` 与 `jishi-rs` | **仅 `jishi-rs`**（可加自举路） | CI 删 python 路；Rust 路改由 Rust 宿主当 runner |
| 8 | 标准库体检：`probe_stdlib` · `probe_builtins` · `probe_runtime_errors` · `audit_language` | Python 实现逐函数对拍 | **Rust VM vs walk.rs** + 冻结期望（首次由 0.4.2 已对拍一致的输出冻结） | 保留探针表与断言；删 Python 列；输出不一致即红 |
| 9 | 语言卡/规格/元数据：`test_m90` · `test_m212` · `audit_ai_card` · `gen_* --check` | `ai.py` + `stdlib/*.py` AST | **冻结 `data/lang_spec.json`/`stdlib_spec.json`** + 生成产物逐字节同 + Rust `--lang-spec`/`--ai-card` | M383 换源；断言目标变数据源，不比 Python 运行时对象 |
| 10 | 语言行为专项（包/编码/HTTP/窗口/数据库/图像/字体/事务/信号等数百条 m* 测试） | 直接 import `interpreter`/`runtime`/`stdlib` 或子进程 CLI | **Rust 宿主子进程** + 现有 CLI 参数（`--dump-bytecode`/`--json-errors`/`--walk`/`--前端 自举`）+ 测试用 golden | 逐文件迁移：把 `run(code)` 类 helper 换成 Rust 子进程（保持断言）；若某断言测的就是 Python 内部对象 → 改写为 Rust 等价输出或删除并记账 |
| 11 | Python CLI 专有：`check_cli.py`、REPL/lineedit、LSP/DAP/MCP Python 版、包命令 Python 版、`entry_*`/PyInstaller | `oracle.jishi.cli` 及工具模块 | **Rust 宿主对应子命令**（已有 m* 判据覆盖）；若保留 Python 工具则只留纯函数 | 删 Python 版本测试，保留 Rust 对等测试；`check_cli` 改「Rust 宿主 vs 期望输出」或并入 golden |
| 12 | Python 实现自测：`test_interpreter.py`、`test_vm*.py`、Python parser/tokenizer/compiler 单测等 | 直接测 Python 类/函数 | **无直接对等物**（实现已删）；行为由 1–8 承载 | **删除**（登记去向：④/②/①）；不得删任何语言行为断言来充数 |
| 13 | 工具/发布/脚本：`test_m57`（conformance 工具）、`release_meta`、`docs_examples`、`publish_*`、`selfupdate` 等 | 工具自身 API（含 `ai`/`errors`/`cli` 引用） | 工具保留（换源后）；`cli` 引用改数据/移出 | 更新测试指向；`--引擎 py` 用例删除或改 Rust |

> 执行纪律（M382 落地时逐条勾）：① 先建替代判据、验证全绿，再删旧测试；② 每条删除在 D 记录 +
> `docs/测试跳过说明.md` 写下去向；③ 每次 `--写基线` 写明哪类减少、减少 N 项；④ 三平台 CI 绿；
> ⑤ 若发现某能力只有 Python 测试覆盖、Rust 无判据 ⇒ **先补 Rust/自举/walk 判据**，不删。

---

## 5. CI / 入口调用清单（`python -m oracle.jishi.cli` 与相关）

| 位置 | 现调用 | 退役处置 | 站 |
|---|---|---|---|
| `.github/workflows/ci.yml` L337-338 | `python -m oracle.jishi.cli tools/自测.jsh --被测 "$PYBIN" -m oracle.jishi.cli --标签 python --路数 4` | **删**（不再有 Python 被测引擎） | M382 |
| `ci.yml` L349 | `python -m oracle.jishi.cli tools/自测.jsh --被测 "$BIN" --路数 4` | 改 ` "$BIN" tools/自测.jsh --被测 "$BIN" --路数 4`（Rust 宿主当 runner） | M382 |
| `ci.yml` L360 | `python -m oracle.jishi.cli 测试 examples/packages`（Python 宿主） | **删**（下一行 Rust 宿主已跑同一测试） | M382 |
| `ci.yml` L379 | `python -m oracle.jishi.cli 检查 examples/packages`（Python 宿主） | 改 ` "$BIN" 检查 examples/packages`（Rust 已有下一行，可合并） | M382 |
| `ci.yml` L146 / `release.yml` L147 | `python -u core/build.py`（pyo3 `_core`） | **保留**（M381 需要 `_core`；三平台核验 3.13） | 保留 |
| `ci.yml` → `tools/ci.py` | 内部调 `conformance.py check`、`python -c "from oracle.jishi.tokenizer import rust_available"`、`emit --frontend rust`、`check_engines.py` | 删 Python tokenizer 探针；`check_engines` 新口径；`conformance` 两列 | M382 |
| `ci.yml` L136-138 | `check_docs_examples --引擎 rust`（默认已 Rust） | 保留；`--引擎 py` 选项删除 | M382/M397 |
| `tools/bench_frontend.py --自举` | Python 参考前端（parser/tokenizer） | 去掉 Python 列，改 Rust vs 自举（三把尺子历史 JSON 不动） | M382 |
| `tools/arch_baseline.py` `测前端` | 调 `bench_frontend --stage all --自举`（含 Python 列） | 口径改两列（M382 记录；历史 `arch_m380.json` 保留 Python 参考作 0.4.2 基准） | M382 |
| `tools/docs_examples.py` | `--引擎 py` 选项用 `python -m oracle.jishi.cli` | 删 `py` 选项（`--引擎 rust` 唯一） | M382 |
| `tools/下游回归.py` `--引擎 python` | `python -m oracle.jishi.cli` | 删该选项（只 Rust） | M382 |
| `tools/eval_ai.py` L186 | `python -m oracle.jishi.cli` 跑题 | 改 `jishi-rs`（或删跑分通道，跑分本已不是闸门） | M382 |
| `pyproject.toml` | 包声明/入口点/打包文件 | 删已删模块与 CLI 入口（或标明 Python 侧仅工具库） | M383 |
| `.github/workflows/release.yml` 构建发行包 | PyInstaller 打包 `python -m oracle.jishi.cli`? 实际 `build_release.py --engine rust` 以 Rust 宿主为主体 | 核对无 Python 执行器混入发行物；`build_release.py` 只需元数据（换源） | M383 |

---

## 6. 风险与保底

| 风险 | 保底 |
|---|---|
| 删掉只有 Python 实现测试覆盖的**语言行为** | M382 先做「测试分类 + 去向登记」；有行为判定但无 Rust/walk/自举承载的，**先补判据再删**；M383 后全量三节绿 + 三平台 CI |
| 断言被悄悄弱化（删/改期望值让测试变绿） | 被删/改断言逐条写去向与原因进 D 记录 + `docs/测试跳过说明.md`；测试总数下降与减项口径一致；新增判据优先 |
| 元数据漂移（卡/规格/签名表与实现不一致） | M383 生成器换源后 `--check` 全过、产物与 0.4.2 逐字节同；`test_m90`/`test_m212` 盯住 |
| `_core` 三平台/3.13 构建问题 | M381 首站实测；缺 `_core` 明确报错（不静默回落）；CI 三平台编 `core/build.py` |
| `walk.rs` 能力缺口（如 `包.加载`） | 已知差异登记；不冒充与 VM 一致；M389 可选补；`check_walk` 口径单列 |
| `blockscope`/checker 逻辑被工具依赖 | 删前 `grep` 引用清点；必要逻辑迁 `_core` 或工具函数；不搬回 Python 执行器 |
| 用户担心的「影响后续开发」 | M383 后**两前端**（Rust `frontend` + 自举 `selfhost`）：加一个语法只改两处；工具/测试只面对共享前端一份输出，消灭 Python 前端漂移类问题（0.4.2 的 7 例 dump 差异等） |

---

## 7. 下一步（M381 开工即用）

- M381 先做 `_core` 包装与 `python -m oracle.jishi.cli` 转发，**不删代码**；用 §5 的判据（219+101
  逐字节）钉住行为；
- M382 按 §4 表逐类迁移/删除测试与工具，更新基线并写清去向；
- M383 再删实现与换元数据源。**任何一步都不碰「语言该有的行为」——只拿掉 Python 那份参考实现。

---

## M382 附录：测试与工具去向盘点（2027-01-02 实测，`tests/` 355 个 `test_*.py`）

**分类口径**（AST 看 import + 源码文本看 `oracle.jishi.cli` 调用）：

| 依赖形态 | 文件数 | 去向（M383 删实现同站执行） |
|---|---|---|
| 直接 `import` **Python 执行器实现**（`interpreter` / `vm` / `runtime` / `stdlib` / `blockscope`） | **108** | ① 语言语义/功能类 → 改跑 Rust 宿主（`jishi-rs` VM / `--walk-src` / `--自举`），断言逐条保留；② 只测 Python 实现细节（Python AST 类对象、Python 解释器类、Python 字节码序列化器内部、Python 调试器/格式化器、Python 标准库实现内部）→ **删除**，每条去向列下（由 conformance 基线 226 / check_walk / Rust 宿主用例 / golden 替代） |
| 仅 `import` **Python 前端实现**（`parser` / `compiler` / `tokenizer` / `serialize` / `jishilib` / `declcheck` / `incremental` / `formatter` / `localpkg` / `ast_nodes` / `opcodes`，不含执行器） | **57** | 同上；前端产物类断言迁到 `_core` 输出 / `jishi-rs --ast-json` / `--dump-bytecode` 或删（以 226 基线为准） |
| 上述两类合计（有 import 前端或执行器） | **165** | —— |
| 文本提到 `oracle.jishi.cli`（含 `python -m oracle.jishi.cli` 子进程用法） | **235** | 用户面 CLI 行为用例改 `jishi-rs`（正式 CLI）；纯工具子命令保留为开发工具测试 |
| 与 Python 实现/CLI 完全无关 | **78** | 不动 |

**本版（M382）已随判据/工具切换改掉的判据**：
- `tests/test_m326_duipai.py`：名单三表（豁免 3 / 树遍历缺口 1 / 自举缺口 6）、`--含自举` 与旧开关退役、全量摘要新口径；
- `tests/test_m102_check_engines_cwd.py`：去掉 `--no-rust-vm`（新口径不用）；
- `tests/test_m246_all_engines.py` / `test_m246_chinese.py`：三形态改为树遍历 / 自举前端 / Rust VM；
  自举前端缺基石库层（`中文`）如实标「不可用（已知边界）」不算不一致；
- `tests/test_m57_conformance.py`：monkeypatch 目标改 `compile_to_json`（Rust 前端路径）；
  **删 `test_前端行为不随_python_版本变`**（Python 前端退役后失去对象；替代判据 = `conformance check` 226 基线 + `test_m57` 其余 12 条 + `test_m380`）；
- `tests/test_m335_localpkg_state.py`：两宿主一致 → Rust 宿主一致；`--全部执行器` 三形态判据撤（walk 不支持「从 本地包」）；
- `tests/test_m319_lambda_block.py`：类型标注运行时校验改比两种字节码形态（walk.rs 不做标注校验——已知边界）；
- `check_engines.py` 末尾保留旧内部助手（`_node_exe` / `_in_dir` / `_run` / `_剥掉_run?` / `_run_rust_vm` / `_剥掉提示`）作**测试兼容垫片**：供 m107/m108/m109、m192/m194/m195、m351/m353 等在 M383 清扫前继续可用；M383 删。

**开发工具去向（11 个 import Python 前端的工具里）**：
- 已切 Rust 主链：`check_engines.py`（VM vs walk / `--含自举`）、`conformance.py`（只走 Rust 前端 `_core`）、
  `引擎快照.py`（Rust 宿主）、`对拍.jsh` + `对拍_子进程.py`（只起 `jishi-rs`）、`oracle/jishi/engines.py`（三形态全 Rust）；
- 随 M383 删实现同站处理（仍在 import 待删模块）：`benchmark.py`、`bench_frontend.py`、`bench_jishilib.py`、
  `probe_builtins.py`、`probe_runtime_errors.py`、`probe_stdlib.py`、`audit_language.py`、`gen_stdlib_sigs.py`（与「元数据单一来源」同站改）、`survey_m296.py`。

**已知边界登记（M382 复核，`walk.rs` / 自举前端）**：
- `walk.rs`（`--walk-src`）：① 不做可选类型标注的运行时校验（m319）；② `全局` 语句未实现（报「还没实现「Global」」）。
  已对齐：`--walk-src` 先做与正常执行同序的编译期检查（漏写 `令` E0306 / 本地包展开 / 编译期作用域 E0301），
  块作用域提示与本地包都与 VM 一致，`WALK_GAPS` 0 条。补注：`--walk`（吃现成 AST JSON）不经编译器，仍不支持
  「从 本地包」——对拍工具用 `--walk-src`；
- 自举前端（`--前端 自举`）：不展开基石库层 `数据库` / `中文` / `训练`（登记 `check_engines.SELFHOST_GAPS` 6 条语料）。
