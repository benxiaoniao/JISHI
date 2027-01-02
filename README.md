<div align="center">

<img src="assets/基石_logo.png" alt="基石 logo" width="200">

# 基石（jishi）

一门简单易用的**中文编程语言**。

`如果`、`遍历`、`函数`、`返回` 这些词**本身就是关键字** ——
你写下的和你脑子里想说的，是同一句话，**中间少一层英译**。

**当前版本：0.4.2**（2027-01-01）

</div>

> **技术栈声明（0.4.2 现状，公开透明）**
> - **正式实现只有一套**：**Rust** —— 前端（`frontend/`）+ 字节码 VM + 完整宿主（`rust/`），
>   发行版 = **cargo 单二进制**，运行时**不需要 Python、Node 或任何 C 运行时**。
> - **多执行器对拍**（`tools/check_engines.py` 扫全语料，连报错文本一起比）：
>   **Rust 树遍历**（`rust/src/walk.rs`，语义基准）/ **Rust 字节码 VM**（发行版默认走它）/
>   **Python 字节码 VM** + **Python 树遍历**（`oracle/jishi/`，判据基准）。
>   ⚠️ **C VM 已于 0.4.0（M287）退役删除**（`cvm/` 不存在，`--执行器 cvm` 明说已退役）；
>   **Node 宿主已于 0.3.7（M226）整个删除**；**Python 实现已退役**到 `oracle/`（不分发、
>   无安装入口，只作判据基准与参考实现）。Rust 侧另有一份 `core/`（pyo3 扩展，
>   `JISHI_FRONTEND=rust` 时给 Python 前端用），也在判据链里。
> - **标准库分两层**：**宿主原生** Rust + **用基石自己写**的纯逻辑模块
>   （`oracle/jishi/stdlib-jishi/*.jsh`，编译期展开，各执行器共用同一份源码）；
>   共 **64 模块 / 779 函数**、内建 **36**。文件读写/网络/正则/压缩/加密/图形/窗口/图像/
>   字体/张量/训练等都在标准库里，**运行时零第三方依赖**（第三方 crate 只剩 GUI 那一套，见「外部依赖」）。
> - **wasm 是同一套 Rust 引擎**：Rust 前端 + 字节码 VM + 原生标准库编成
>   `wasm32-unknown-unknown`（**裸 C ABI + 手写 JS 胶水**，不引 wasm-bindgen）；
>   在线试玩页、原生窗口页面、微信/抖音小游戏跑的都是它，浏览器里不另跑一份 Python。
> - **0.4.2 还包含**：**执行架构换代**（统一执行 IR `rust/src/ir/`、类型反馈档案 `.jip`、x86-64 / AArch64
>   共享后端 Tier 1 / Tier 2 特化与精确去优化、内联/OSR、AOT 产物 `.jaot` + PGO、`jishi 剖析`、优化码下的
>   可诊断性）；**自举纵深**（自举前端 AOT 本机缓存、CLI 面补齐、默认前端切换数据闸门——未过线不切、运行时自举评估）；
>   **语言功能**（记录解构与绑定模式、带载荷枚举与匹配、可选 `--类型检查`、缺口补丁包）；**六项目 0.4.1 反馈补强**
>   （语义静默错误治理、包与作用域、窗口宿主 IPC、HTTP 健壮性 + 流式/Range、数据库只读并发 + 结构化日志、
>   `字典.项目()`/`文本.切片`、wasm 清单 `--wasm-info`、发布元数据与文档示例自检、Linux headless 构建、六项目联动回归）；
>   **统一 `jishi --wasm-info` / 发布元数据 `docs/发布元数据/`**；配套扩展 0.4.25。详见 [CHANGELOG.md](CHANGELOG.md) 0.4.2 总览。
> - **0.4.1 包含**：位运算符与复合赋值、多语句匿名函数、记录类型、`列表.安全取`/目标解包；
>   JIT 引用槽二期与 AArch64 引用槽、JIT 覆盖面二期；自举前端固定点（S1==S2==S3 + `--前端 自举`）；
>   `压缩`/PNG 真 deflate、字体 `fvar/gvar` 字重实例、崩溃日志与信号退出码、窗口/HTTP/打包/静态检查等五项目反馈；
>   全量测试提速三节。详见 [CHANGELOG.md](CHANGELOG.md) 0.4.1 总览。
> - **0.4.0 包含**：C VM 退役、自研安装器（多页向导/中英双语/两档/修改修复/诊断/回滚，已清除第三方安装器）、
>   字节原语、图像/字体/张量/训练、宿主契约与触摸/显示/媒体/存档/平台桥、wasm 裁剪与 `.wasm.br`、
>   开放打包规范与 8 个官方目标、《深牢余烬》PC 与微信双端同源（详见 CHANGELOG 0.4.0 总览）。
> - 不 fork、不 patch CPython，也不宣称「完全自主」—— 以上技术栈如实标注。
> - 已是一条「拿到就能写」的完整通用语言：模块系统、面向对象、异常、包管理、
>   AI 原生工具链（语言卡 / 结构化报错 / MCP）、沙箱、图形与游戏、桌面窗口、打包与发布。
>   定位不是教学玩具，长期目标是可维护的开源项目。

## 安装

> 完整说明（Windows 静默参数、升级 / 修复 / 卸载 / 自更新、发行链与手工验收）见
> [`docs/安装与升级.md`](docs/安装与升级.md)。

**三种装法，都是「自带运行时」，不用先装 Python。**

**Windows** —— 从[下载页](https://基石.cn/download.html)取
`jishi-<版本>-windows-x64-setup.exe`，双击安装即可
（默认每用户安装、免管理员；简体中文 / English 向导，含开始菜单快捷方式、可选加入 PATH、
标准卸载程序；也支持「所有用户」安装与修改/修复）。也有免安装的
`jishi-<版本>-windows-x64.zip`。

**Linux（x64）/ macOS（Apple 芯片 arm64）** —— 下载对应压缩包，解压后运行 `install.sh`：

```bash
tar -xzf jishi-<版本>-linux-x64.tar.gz
cd jishi-<版本>-linux-x64 && bash install.sh
```

> ⚠️ macOS **目前只有 arm64 版**（没有 Intel / x64 版）。
>
> **服务器 / 无桌面环境**：Linux x64 另提供 **headless / server 包**
> `jishi-<版本>-linux-x64-headless.tar.gz`（M377）—— 不链 WebKit / GTK，干净 Ubuntu 解压即用
> （CLI / 脚本 / HTTP 服务 / 数据库 / 并发齐全；不带 wasm 页面素材与桌面项，`窗口.打开` 明确报
> 「这个构建没有窗口能力」；不在 `jishi-release.json` 自更新清单里，手动解压替换）。能力边界与
> 体积账见 `docs/安装与升级.md` §1.4。

**从源码构建** —— 给要改语言本身的人。**这不是安装方式**：Python 那套实现已退役，
**不提供 `pip install` 入口**（`[project.scripts]` 已清空）。正式实现是 Rust，构建只要 cargo：

```bash
git clone https://github.com/benxiaoniao/JISHI.git
cd JISHI/rust && cargo build --release --locked    # 产出 rust/target/release/jishi-rs
```

⚠️ **这条路要连 GitHub，大陆可能很慢甚至超时**（实测 `git fetch` 会整段超时）。
能用安装程序就别走这条。

> **Python 那套实现**（`oracle/jishi/`）只作**判据基准**与**参考实现** ——
> 不分发、无安装入口；在源码里跑它走 `python -m oracle.jishi.cli`。

**VS Code 扩展**（可选）：有语法高亮、代码片段、实时诊断、补全、悬停文档、跳转定义、
格式化、重命名、快速修复、签名提示、语义高亮与调试器（断点 / 单步 / 变量 / 调用栈 / 求值）。
扩展走自己的版本线（0.4.2 配套扩展 **0.4.25**），用 `.vsix` 手动安装，说明见
[`editors/vscode-jishi/README.md`](editors/vscode-jishi/README.md)。
⚠️ **扩展不自带运行时** —— 要先按上面任意一种把 `jishi` 命令装好，它才跑得起来。

装完先跑一次自检，它会顺手告诉你包索引通不通：

```bash
jishi 医生
```

**升级（一条命令，不用重新下载整包）**：

```bash
jishi 升级                 # 从版本清单找最新版 → 校验 SHA256 → 就地换掉
jishi 升级 --演练          # 只看它打算怎么做，什么都不动
jishi 升级 --本地包 包.zip  # 离线升级（先下好发行包）
```

它会先打印「本机版本 / 安装方式 / 安装目录」，再跟远端清单里的**最新版**比。
⚠️ 三种失败情形都有明确处置：**已是最新**就不下载；**哈希对不上**直接拒绝安装；
**换到一半出错**会把旧版本换回来（先备份再换）。Windows 上如果 `jishi`
正在运行、占着要替换的文件，它会安排「等这个进程退出后自动替换」并告诉你。

**卸载（语言本体）**：

```bash
jishi 卸载 --自身         # 卸语言本体（会先打印安装目录并要你确认）
jishi 卸载                # 不带包名 = 同上（⚠️ 必须二次确认，防误触）
jishi 卸载 某个包          # 带包名 = 卸**包**（与上面是两件事）
```

⚠️ **`jishi 卸载` 不带参数太容易误触** —— 它会打印「即将卸载**基石语言本体**（安装目录 …）」
并要你确认；在脚本里（非交互）必须显式加 `--是` 才动手。

**安装包在[本站下载](https://基石.cn/download.html)** —— 托管在自己的服务器上，
大陆直连可用（不必翻 GitHub）。那一页还有 **逐版本的升级说明**与 `SHA256SUMS` 校验和。
同一份文件也在 [GitHub Releases](https://github.com/benxiaoniao/JISHI/releases) 上，
**逐字节相同**。`jishi 升级` 走的「版本清单」（`jishi-release.json`）在这三处各有一份，
**按这个顺序试**：

| # | 源 | 为什么排这儿 |
|---|---|---|
| ① | **CNB 镜像**（`cnb.cool`） | 境内、带宽足 —— 大多数升级请求到这里就满足了 |
| ② | GitHub Releases | 与发布流程同源，国内不稳 |
| ③ | 本站 | **最后兜底**（这台服务器流量有限，能不碰就不碰） |

想只用某一条：`jishi 升级 --源 cnb`（`cnb` / `github` / `官网`）。
想知道现在到底先连谁、镜像有没有同步到同一版：

```bash
jishi 升级 --看源        # 列出顺序与说明（不联网）
jishi 升级 --看源 --探   # 真去取一遍清单，比「最新版本」是否一致（不下载包）
```

> **没有 `pip install jishi` 这条命令**：基石**不发布到 PyPI**。
> 包管理走自己的链路 —— `jishi 安装 <包>`：索引与发行包托管在 <https://基石.cn/> 上
> （**大陆直连**），GitHub 那份留作**备用源**；两个源**按优先级依次尝试**。
> 索引格式与打包流程见 [`docs/语言规格.md`](docs/语言规格.md)。
> **装完就能用**：`导入 图片格式转换 从 本地包` 在**编译期**展开成一次函数调用
> （与基石库层同一套路），所以各执行器跑的是同一份字节码 —— 包里的函数就是普通函数。
> 代价：改了包要重新编译，语言没有「动态执行」内建。

## 0.4.2 这一版有什么

0.4.2 是 31 站（M349–M379）的收口版本，主菜是 **执行架构换代 · 自举纵深 · 语言功能增强 · 六项目反馈补强 · 发行形态**：

- **执行架构换代（M349–M362）**：统一执行 IR（`rust/src/ir/`：字节码→CFG/SSA 提升、验证器、IR 解释器、
  确定性 dump）；类型反馈档案 `.jip`（`rust/src/feedback.rs`，按需开启）；共享后端（`rust/src/codegen/`：
  x86-64 / AArch64 Tier 1 基线整函数 JIT、Tier 2 数值特化 + 7 类守卫精确去优化、引用类型快路径、
  内联/调用帧/OSR、旧 JIT 保留为标准 Tier 1.5 特例）；AOT 产物 `.jaot`（离线编译/校验/W^X/回退）+
  PGO 特化；优化码下的可诊断性（栈映射/状态表定位、去优化给源行列、`--json-errors`/信号退出码逐字节同、
  调试/DAP 退回解释器）；`jishi 剖析`（函数/行/指令热点、去优化原因、内联缓存、分配七类、`.jip` 摘要）。
  后端选型实测后**默认自研、不引入 Cranelift**（`docs/执行架构.md` 定稿，D207）。
- **自举纵深（M363–M366）**：自举前端 AOT 本机缓存（`编译.jaot` 2905 B / 4 函数，校验/回退）；CLI 面补齐
  （`--ast`/`--stdin`/`--sandbox`/`--json-result` 与 Rust 前端逐字节同）；**默认前端切换数据闸门**（四项只过
  CI ⇒ 不切换，默认保持 `rust`，如实留账）；运行时自举评估（内核留 Rust，纯逻辑库/离线工具继续自举）。
  **如实记录**：自举整编仍 9.5–11.8 s（目标 ≤2.5 s），根因是 AOT 只覆盖纯函数。
- **语言功能（M367–M370）**：**记录解构与绑定模式**（`令 点(横 = 甲, 纵 = 乙) = 某点`、`情形 拆 点(…)`）；
  **带载荷枚举与匹配**（`枚举 表达式：` 变体字段、`表达式.数字(3)` 构造、`情形 拆 表达式.数字(值 = 甲)`、
  漏兜底 E2005）；**可选 `--类型检查`**（E0401–E0405，两宿主文本/JSON 逐字节同，默认关）；真实缺口补丁包
  （静态检查路径/E0301 提示名/格式化器/类构造命名参数/Python 命名参数同句/子命令 `--help`）。
- **六项目 0.4.1 实测反馈补强（E 段 M371–M378）**：语义缺陷与静默错误（`文件.原子写` 收字节、`尝试` 内
  `中断/继续/返回` 根因修、CSV 空键、`call.discard`）；包与作用域（N16 包内别名、函数内赋模块级不静默变局部、
  先读后令 E0301）；窗口宿主与 IPC（`常驻` 每拍合并不饿死、`系统.退出(码)`、`调用页面` 就绪排队+回执、
  `空闲端口()`）；HTTP（自动 HEAD 真长度、畸形请求行 400、半开 2s 恢复、`流响应`/`文件响应` 64 KiB 块 +
  ETag/304 + Range 206/416）；数据库（内置 `数据库` 0.7.8：多进程只读并发、`能打开` 探测、锁属主文案、
  紧凑代数）+ 结构化 `日志`；标准库补缺（`字典.项目()`、`文本.切片`，函数 **779**；Rust `打包` 排除 /
  `网络.获取` 二进制拒收与 Python 同句）；wasm 元数据（`wasm/jishi-wasm.json` + `--wasm-info` + JS 清单校验）；
  发布元数据（`docs/发布元数据/<版本>.json`）与文档示例自检（`check_docs_examples.py`，旧写法即红，接入 CI/Release）；
  Linux headless / server 构建（`--no-default-features --features jit` 不链 WebKit/GTK，`build_release --headless`，
  CI/Release `headless` 任务，实测 Linux `bin/jishi` 8.72 MiB / `tar.gz` 5.34 MB）；六项目联动回归 20/20 步通过
  （`JISHI_EXTERNAL_TESTS=1 tools/下游回归.py`，见 `docs/真实项目.md` §五）。
- **收口（M379）**：版本冻结 **0.4.2**；CHANGELOG 定版 + 总览；README/语言规格/`docs/执行架构.md` 定稿；
  扩展 **0.4.25**；`docs/发布元数据/0.4.2.json`；`docs/0.4.2闸门复验.md`；`tests/test_m379_closeout.py`；
  三平台 Release + CNB。

**如实说的边界**：≤660 s 全量墙钟闸门在 0.4.2 开发期未达成（M378 实测 835.4 s；M379 收口复测与基线见
[`docs/0.4.2闸门复验.md`](docs/0.4.2闸门复验.md)）；自举前端速度未达 ≤2.5 s（M365 决策不切默认）；
E 段三把尺子复测：19 场景 **3.24×** / vs Rust 差距缩小 **45.7%** / 启动 ≤+10% 达成，但**前端编译尺子与对拍/批跑
真实负载比 M349 慢**（语料 AST/token 变大 + D 段语法解析分支，如实记录）；真窗口类验收项（磐石推送 P95、
桌面营造真窗/真窗_发布/原生菜单、安装器真窗两条启动路）仍待真桌面人工；`冒烟_发布` 本机因工具沙箱拦
`reg.exe` 31/32（环境受限）；Windows-on-ARM 未验；异步/生成器/运行时自举/通用转译器/多进程写库等不做
（见路径图 §34）；详细数字与证据都在 [`docs/0.4.2闸门复验.md`](docs/0.4.2闸门复验.md) 与
[CHANGELOG.md](CHANGELOG.md) 0.4.2 总览。

**上一版 0.4.1（2026-12-26，M318–M348）**：位运算符与复合赋值、多语句匿名函数、记录类型、`列表.安全取`；
JIT 引用槽二期/AArch64 引用槽/JIT 覆盖面二期；自举前端固定点（`--前端 自举`）；def late 真压缩、字体 `fvar/gvar`、
崩溃日志与信号退出码、窗口/HTTP/打包/静态检查等五项目反馈；全量测试三节提速 —— 详见 CHANGELOG 0.4.1 总览。

## 快速上手

```bash
# 运行一个 .jsh 文件
jishi examples/01_猜数字.jsh

# 交互式 REPL
jishi -i

# 查看 AST（调试用）
jishi examples/01_猜数字.jsh --ast

# 只检查、不运行 —— 语法/语义错都会拦，不会执行任何东西
jishi examples/01_猜数字.jsh --check

# 规范化源码：前导 tab→4 空格、去行尾空白、空行压缩、末尾一个换行
jishi 你好.jsh --fmt            # 输出到 stdout
jishi 你好.jsh --fmt-写回        # 原地改
```

第一个程序 `你好.jsh`：

```jishi
# 你好，基石 —— 存成 你好.jsh 然后 `jishi 你好.jsh`
打印("你好，世界！")
令 名字 = 输入("你叫什么名字？")
打印("欢迎你，", 名字)
```

## 语言示例

```jishi
# 猜数字小游戏（判断/循环/输入）
导入 随机
令 答案 = 随机.随机整数(1, 100)
循环 10 次：
    令 猜测 = 整数(输入("猜一个 1-100 的数："))
    如果 猜测 < 答案：
        打印("太小了")
    否则如果 猜测 > 答案：
        打印("太大了")
    否则：
        打印("猜对了！")
        中断
```

```jishi
# 异常处理：尝试/捕获/最终/抛出；异常对象有 消息/类型/原因/根因
函数 折扣价(原价, 折扣):
    如果 折扣 <= 0 或 折扣 > 1:
        抛出 值错误("折扣必须在 0 到 1 之间")
    返回 原价 * 折扣

尝试:
    打印(折扣价(100, 2))
捕获 值错误 为 e:
    打印("出错了：", e.消息)
```

```jishi
# 面向对象：类/继承/新建/自身
类 动物:
    函数 初始化(自身, 名字):
        自身.名字 = 名字
    函数 叫(自身):
        打印(自身.名字, "在叫")

类 猫 继承 动物:
    函数 叫(自身):
        打印(自身.名字, "喵喵")

令 咪咪 = 新建 猫("咪咪")
咪咪.叫()
```

```jishi
# 0.4 新能力示例：字节打包 + 图像 + 张量
导入 字节
令 帧 = 字节.缓冲()
帧.追加(字节.整数(0x4A534849, 4, "大"))
帧.追加(字节.小数(1.5, 8, "小"))
打印(长度(帧.取()))

导入 图像
令 图 = 图像.读("图片.png")
令 灰 = 图像.灰度(图)
图像.写(灰, "灰色.png")

导入 张量
令 甲 = 张量.从列表([[1.0, 2.0], [3.0, 4.0]])
令 乙 = 张量.矩阵乘(甲, 甲)
打印(张量.到列表(乙))
```

## 版本阶段

| 号段 | 阶段 | 说明 |
|---|---|---|
| **0.1.x** | 构建阶段 | 语言核心：词法/语法/多执行器/标准库/工具链 |
| **0.2.x** | 架构变革 + 补全 | 前后端分层、前端换 Rust、单二进制、标准库补全、包生态 —— 已完成 |
| **0.3.x** | 安全 + 性能 + 前端 + 分发 | 安全、性能、JIT、原生窗口、安装器、Node 宿主退役、诊断/编辑器体验 —— 已完成 |
| **0.4.x** | **减负 + 平台层 + 开放打包（0.4.0）· 语言补全 + 自举固定点（0.4.1）· 执行架构换代 + 自举纵深 + 语言功能 + 六项目反馈（0.4.2）** | **0.4.2 已发布（2027-01-01）**：统一执行 IR + 反馈特化 + JIT/AOT 共后端（19 场景固定规模 3.24× CPython、vs Rust 差距缩 45.7%）、自举前端 AOT 缓存与数据闸门（不切默认）、记录解构/带载荷枚举/可选类型检查、六项目反馈补强（窗口 IPC、HTTP Range、数据库只读并发 + 日志、headless 发行、联动回归 20/20）；0.4.1（2026-12-26）：位运算/记录/自举固定点/五项目反馈/测试提速；0.4.0（2026-12-18）：C VM 退役、自研安装器、平台层、开放打包。**0.4.3 进行中（2027-01-02，19 站：M380 ✅、M381 ❌ 已取消、M382 ✅，余 17 站）**：性能强化（JIT Tier1 通用化 / Tier2 引用特化 / AOT 覆盖自举 ≤2.5s）· Python 参考执行器退役（M382 判据/工具主链已切 Rust；M383 删实现）· 六项目 0.4.2 反馈。详见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/路径图-0.4.3.md](docs/路径图-0.4.3.md)（历史分卷索引 [docs/路径图-0.4.x.md](docs/路径图-0.4.x.md)） |

## 当前进度

**0.4.2 已收口（M349–M379，共 31 站）**，版本冻结在 **0.4.2**（2027-01-01）。

| 段落 | 里程碑 | 交付 |
|---|---|---|
| 执行架构 | M349–M362 | 三把尺子基线 + VM 剖面 · 执行架构定稿（JEIR v1/.jip/.jaot/ABI，自研后端不引 Cranelift）· 执行 IR + 验证器 + IR 解释器 · 反馈档案 · x86-64/AArch64 Tier 1 · Tier 2 数值特化与 7 类守卫去优化 · 引用类型快路径 · 内联/调用帧/OSR · 统一并轨（旧 JIT 保留 Tier 1.5）· AOT + PGO · 优化码可诊断性 · `jishi 剖析` |
| 自举纵深 | M363–M366 | 自举前端 AOT 本机缓存（校验/回退；速度闸门未达如实记）· CLI 面补齐（`--ast/--stdin/--sandbox/--json-result`）· 默认前端切换数据闸门（**不切，默认保持 rust**）· 运行时自举评估（内核留 Rust） |
| 语言功能 | M367–M370 | 记录解构与绑定模式 `令 点(…)`/`情形 拆` · 带载荷枚举与匹配 `枚举 …：`/`情形 拆 表达式.数字(值=甲)` · 可选 `--类型检查` E0401–E0405 + AOT 标注提示 · 真实缺口补丁包（静态检查/格式化/命名参数/`--help`） |
| 六项目反馈（E 段） | M371–M378 | 语义静默错误（`原子写` 收字节、`尝试` 内中断根因修、CSV 空键）· 包与作用域（N16 别名、模块级赋值、先读后令）· 窗口宿主 IPC（拍合并、`系统.退出`、`调用页面` 回执、`空闲端口`）· HTTP（HEAD 真长度、畸形 400、2s 超时、流式/Range 206/416）· 数据库 0.7.8 只读并发 + 日志 8 函数 · `字典.项目()`/`文本.切片`（779 函数）、`打包` 排除/`网络.获取` 二进制对齐 · `--wasm-info` + JS 清单校验 + 发布元数据 + 文档示例自检 · Linux headless 构建与安装器复核 · 六项目联动回归 20/20 |
| 收口 | M379 | 版本冻结 0.4.2 · CHANGELOG 定版 + 总览 · README/语言规格/执行架构定稿 · 扩展 0.4.25 · 发布元数据 0.4.2 · 闸门复验报告 · 三平台 Release + CNB |

**测试现状：6138 项，6050 通过、88 项按环境跳过**（本机 `JISHI_NO_GUI=1 tools/test_all.py` 三节口径；M382：新增 `test_m382_criteria.py` 10 项、删 m57 跨 Python 版本 1 项后单轮全量三节全绿 **948.4 秒**（并行节 535.9s（6035 = 5949 过 + 86 跳）、串行·墙钟节 290.9s（77 = 76 过 + 1 跳）、重活节 121.6s（26 = 25 过 + 1 跳）；0 失败，条数/跳过原因与基线一致）；≤660s 闸门 **未达**如实记录；基线墙钟见 `bench/test_all_baseline.json`；
外部项目联动判据默认跳过、设 `JISHI_EXTERNAL_TESTS=1` 才跑 —— 语言仓库的默认测试只验语言自身功能；
另有 0~2 条安装器判据在本机被安全软件拦 exe 报 `os error 225`，CI runner 无此干扰）。
测速与去重：`tools/test_speed.py`（第 1 节速度基线 `bench/test_speed_baseline.json`，`测` / `看` / `对比`）；
`tools/audit_tests.py --重复` + `tests/退役台账.json`（重复覆盖候选 + 退役对账，只报告不删）；只读产物缓存可
`JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制重跑；`tools/test_all.py` 跑完打印耗时汇总/慢榜/与基线对比（`--写基线` 更新 `bench/test_all_baseline.json`）。
**跳过不是失败**，逐条交代在 [`docs/测试跳过说明.md`](docs/测试跳过说明.md)；收口走三节：
先并行（`not 计时 and not 重活`）、再串行·墙钟（`计时`）、最后重活（`重活`），见 [`docs/版本收口流程.md`](docs/版本收口流程.md)。
其中 200 余项是多执行器（树遍历 / Python VM / Rust VM）逐字节对拍。
全量入口是 `tools/test_all.py`；`tools/批跑.jsh` 是基石写的同规则批跑（M293 自举）；
`tools/对拍.jsh` 是基石写的三执行器对拍与引擎行为快照（M326 自举，与 `check_engines.py` /
`引擎快照.py` 同结论）；`selfhost/词法.jsh` 是基石写的完整词法器（M327 前端自举第一站，
产物即 conformance 的 `tokens` / `diagnostics` 阶段 JSON）；`selfhost/语法.jsh` 是基石写的
全语法语法器（M328 前端自举第二站，递归下降 + 优先级爬升 + 全部解析期脱糖，产物即
conformance 的 `ast` 阶段同构 JSON，`conformance compare --stage ast` 219/219；M329 起语法错误诊断
整字典与参考逐字段对齐：6 个错误类 E0106/E0201–E0205、下划线/修正/渲染/提示逐字一致）；
`selfhost/编译.jsh`（M330）是基石写的语义收集 + 字节码生成编译器（conformance bytecode+
diagnostics 219/219、JBC v1 逐字节同、三执行器同输出）；**`tools/自举固定点.py`（M331）**
冻结 `selfhost/固定种子/`（M330 收工时 Rust 前端编出的自举前端 JBC + 清单，hash 入判据，
缺失/过期明确报错），验证 **S1 == S2 == S3**；`--前端 rust|自举` 默认仍 `rust`。
**0.4.2 起**：`tools/下游回归.py` 扩六项目（`docs/下游清单.toml` + `tools/六项目联动检查.py`）；
`tools/check_docs_examples.py`（文档示例自检，`--附加` 站点页）；`tools/release_meta.py`（发布元数据）；
`tools/gen_wasm_manifest.py`（wasm 清单）。

📌 **0.3.7 起 Node 宿主退役**（`oracle/node/` 删除）；**0.4.0 起 C VM 退役**（`cvm/` 删除）。
**语言能力一格不少**：Rust 是唯一正式实现、Python 是判据基准、`stdlib-jishi/*.jsh` 共用；
`test_m51` 全宽对账 + `conformance` 语料逐字不变 + 逐模块功能回填是三道闸门。
⚠️ **node 程序仍要留着**：一批判据拿它跑 wasm 引擎（浏览器替身）、`vsce`/`npm` 打扩展、
`verify-lsp.js` 自检。**Python 3.13+** 只用于构建脚本与判据，不是运行时依赖。

能力探针（当前 **45/50 可用**，缺口 5 项全部已判定；`python tools/probe_capabilities.py`
可复跑）；**0.4.2 语法面**：`M367/M368`（记录解构与匹配模式、带载荷枚举与匹配）之后冻结，
其余为无语法变更站（D 段可选类型检查 + E 段反馈）。

## 性能与实测

**0.4.2 三把尺子（基线 → 收口复测，`bench/arch_baseline.json` → `bench/arch_m378.json`，同机同口径）**

| 尺子 | 0.4.1 底账（M349） | 0.4.2 复测（M378） | 闸门 / 说明 |
|---|---|---|---|
| 运行 · 19 场景固定规模 vs CPython | 几何 **1.265×**（10 项 <1.0） | 几何 **3.24×**（逐项 ≥ M349） | ✅ ≥3.0×，无单项低于基线 |
| 运行 · 8 对 vs 原生 Rust | 几何差 **9.26×** | **5.03×**（缩小 **45.7%**） | ✅ 差距缩 ≥40% |
| 启动（`--version` / 空脚本） | 26.3 / 25.3 ms | 26.9（+2.3%）/ 27.5（+8.7%）ms | ✅ ≤ +10% |
| 编译 · 自举整编（20,725 行） | 10,443 ms | 9,502 ms（-9.0%） | ✅ 变快；但 ≤2.5 s 闸门未达（自举前端只覆盖 AOT 纯函数） |
| 编译 · 前端尺子（词法/语法/编译） | Python 4,914 / Rust 996 / 自举 10,443 ms | Python 5,865（+19.4%）/ Rust 1,215（+22.0%）/ 自举 14,984（+43.5%）ms | ⚠️ 比 M349 慢：语料 AST/token 变大 + D 段语法解析分支，如实记录 |
| 真实负载 · 对拍 / 批跑排班 | 11,723 / 9,656 ms | 14,268（+21.7%）/ 12,236（+26.7%）ms | ⚠️ 比 M349 慢，如实记录 |
| 内存 · 自举整编峰值 | 541.4 MB | 569.3 MB（+5.1%） | 噪声内稳定 |
| 全量测试三节 | 631.9 s（0.4.1 收口） | 826.5 s（M379 单轮，475.2 + 329.9 + 23.1） | ⚠️ ≤660 s 闸门 未达如实记录 |

**0.4.1 性能（2026-12，同一二进制 A/B，x86-64）**

| 项 | 实测 | 口径/备注 |
|---|---|---|
| JIT 引用槽：下标读 `s + 数们[i % 1000]` | 解释 575 ms → 机码 41 ms，**39.0x**（净收益 97.4%） | M294，300 万次按斜率；`tools/bench_jit_slots.py` |
| JIT 引用槽：`列表.追加` / 追加 + 下标读 | **6.7x**（85.1%）/ **8.5x** | 同上 |
| JIT 引用槽二期（M323）：下标写 / `长度(列表)` / 方法计数 / 多槽 | **17.5x / 75.2x / 25.7x / 40.0x**（净收益 94.3% / 98.7% / 96.1% / 97.5%） | `bench_jit_slots.py --轮数 3`，8 场景全 ≥15%，2026-12-20 |
| JIT 覆盖面二期（M336）：浮点遍历 / 浮点下标读 / 双列表变量比较 / `当` 循环双列表 | **19.5x / 38.6x / 28.5x / 29.9x**（净收益 94.9% / 97.4% / 96.5% / 96.7%） | `tools/bench_jit_m336.py --轮数 3`，2026-12-23 |
| 19 场景 vs CPython（M322 收尾 M295） | **全部 ≥1.0x**；`方法调用密集` 0.88→**1.04–1.05x**、`字典写入密集` 1.20→**1.26–1.28x**；几何 **1.692–1.698x** | `bench_vs_python.py --用基线`，2026-12-20 |
| AArch64 引用槽 JIT（M324） | 槽 7 + 引用表 `x25`；CI `macos-arm64` 真机闸门 + 本地 unicorn 对拍 | 2026-12-20；Windows on ARM 未测 |
| 真 deflate（M341） | 126.8 KB 文本 → 626 B；1752 张模拟字形 PNG 28.9 MB → 453 KB | 纯 Rust，与 Python zlib/gzip/zipfile 互通 |
| 值/容器布局整站（M295） | 几何 1.51~1.55x；`字典写入密集` 1.00、`方法调用密集` 0.94~0.97 → **已由 M322 收尾**（见上） | 当时如实记录（D147） |
| 矩阵乘 `张量.矩阵乘` | 原生 **248 MFLOP/s** vs 手写下标循环 4.7 M | M301/M303 训练热点走原生 |
| 帧耗时（假 canvas 下限） | 中位 **2.13 ms** / p95 2.35 ms / 最大 2.88 ms（200 瓦片 + 50 精灵） | M188，预算 16.7 ms |
| 《深牢余烬》PC 页面启动 | 无头 Edge 页面 `#启动用时` 三次 **15 / 81 / 77 ms**（≤170 ms） | 2026-12-18 本机，复用配置目录 |
| 《深牢余烬》PC 帧率 | 180 帧均 **16.55 ms**、p95 16.8 ms、**≈60.4 fps** | 同上；真桌面窗口/低端核显待人工复核 |
| 《深牢余烬》微信 Node 桩启动 | `适配.启动` **650–667 ms**（含 wasm 加载/首帧初始化） | Node 桩不是真机；真机启动/帧率待开发者工具记录 |

**0.3.x 历史基准（保留，带日期）**

- 0.3.2 固定规模 A/B 几何 **1.75x**（关 JIT 1.66x）；0.3.4 函数级 JIT + 调用点内联 **1.77x**
  （19 场景）；0.3.5 复测 1.52x、0.3.6 复测 1.23x（跨日期机器负载不可横比，单场景 A/B 见
  CHANGELOG M215/M216）；`方法调用密集` 长期是短板（0.3.5 为 0.45x），0.4 M295 把它抬到 0.94~0.97，0.4.1 M322 收尾到 ≥1.0x。
- JIT 基础能力（0.3.2–0.3.4，2026-11 实测）：整数 `当` 循环 121x、乘加 114x、双变量 153x、
  带 `如果` 34x、带 `中断` 84x、浮点累加 39.9x、浮点积分 21.1x。
- 平台：JIT 后端 x86-64（Windows/Linux/macOS）与 ARM64（macOS CI 真跑；Linux 交叉编得过未真机）；
  引用槽 M323 扩 x86-64 槽 7、**M324 补齐 AArch64 槽 7 + 引用槽**（Windows on ARM 未测）。

**为什么有这些数字**：基准一律写明口径与日期，不拿不同口径横比；未达标的（M295、字体 hinting、
训练法低于规则法）保留在 README 与 CHANGELOG 里，不粉饰。历史 19 场景明细见 CHANGELOG 0.3.x。

## 已经能做什么

### 语言核心

- **语法**：变量、算术/比较/逻辑、链式比较（`60 < 分数 <= 90`）、**位运算符 `& | ^ << >>` 与复合赋值**、
  如果/否则如果/否则、遍历、循环 N 次、当、中断/继续、函数、导入、列表/字典；多赋值解包、
  下标/属性目标解包、默认参数、推导式、文本插值、`全局` 声明、上下文管理器 `用 … 为`、
  模式匹配 `匹配/情形`、枚举 `枚举`、**记录类型 `记录 点：`**（软关键字、值语义、不可变）、
  **多语句匿名函数 `函数(参数)：` 换行块**。
- **类型与值**：整数（i128 边界）、小数、文本、布尔、空、列表、字典、集合、精确小数、
  函数/类/实例、**记录**、**字节**（不可变值类型）、**字节缓冲**（可变句柄）、**图像**（值类型）、
  **张量**（引用语义）、文件对象。
- **面向对象与函数式**：类/继承/覆盖/`超()`/类变量/绑定方法；匿名函数（单表达式 / 缩进块）、闭包、流水线
  （映射/过滤/排序按/归约）、变长参数、星号解包、迭代协议、切片赋值、类型标注。
- **异常**：9 种内建异常、`尝试/捕获/最终/抛出`、异常链 `e.原因`/`e.根因`、中文报错带
  行列 + 源码行 + 调用链 + 「你是不是想写…」修正建议（错误码 48 个、静态检查码 9 个，含 E0301 块作用域越界）。
- **内建 36 个**：打印/输入/整数/小数/文本/精确/序数/字符/长度/范围/二分查找/二分插入点/
  最大/最小/总和/类型/反转/打开/集合/断言…；对象方法：列表 17 / 字典 8 / 文本 11 /
  集合 11 / 文件 9 / 小数 3。
- **完整语言事实机器可读**：`jishi --lang-spec`（JSON）与 `jishi --ai-card`
  （带完整签名、可单模块/按任务分片、带本机已装包与常见坑），从同一份事实源生成。

### 标准库（**64 模块 / 779 函数**，内建 36）

> 宿主原生 Rust 实现 + 用基石自己写的纯逻辑模块（`参数/容器/统计/迭代/中文/数据库/训练`，
> 编译期展开）；各执行器同宽，漂移检测由 `test_m51`/`test_m212`/`probe_builtins` 盯着。

- **核心/数据**：`文本` `json` `表格` `数据库`（纯基石引擎，事务/迁移/汇总）`Excel` `Word` `PDF`
  `统计` `容器` `迭代` `随机` `数学` `向量` `矩阵` `张量` `配置` `对比` `标识` `中文` `正则`
  `日期` `时间` `编码` `加密` `压缩` `字节` `图像` `字体` `训练`。
- **系统/网络/工程**：`文件` `路径` `系统` `进程` `并发` `网络` `HTTP服务端` `HTTP路由`
  `日志` `测试` `参数` `包` `外部` `串口` `剪贴板` `通知` `托盘` `窗口` `浏览器` `站点` `html`
  `打包`。
- **图形/游戏/平台**：`图形` `声音` `操控` `粒子` `物理` `精灵` `瓦片` `地图` `场景` `存档`
  `资源` `宿主` `平台`。
- **重点能力**：
  - **图形**：适配模式（原始/拉伸/适配宽/适配高/裁切）、视图/镜头/层次/贴图/裁剪/居中/
    设帧率/截图、帧统计、离屏、路径、渐变、圆角、九宫格、纹理池、批量、文字排版/位图字库。
  - **游戏/媒体**：常驻帧循环、A* 寻路、碰撞/粒子/物理、精灵/瓦片动画、三轨声音通道、
    声音双后端（WebAudio/元素）与 wav↔mp3 回落、存档配额/导出导入/外部写入。
  - **视觉/AI**：`图像` 读写 PNG、缩放/灰度/二值、卷积/形态学/连通域/孔洞/投影/细化；
    `字体` TrueType `glyf` 与 CFF/Type 2 解析光栅化、`字体.载入`；`张量` 广播/矩阵乘/归约/激活/
    随机/洗牌/切片；`训练` 全连接/卷积/池化/丢弃/激活/交叉熵/优化器/梯度/编译/跑/评估/存/载。
  - **平台层**：`宿主.接入/能力`（环境三值 命令行/页面/小游戏 + 六类后端）；`平台` 能力桥
    （分享/朋友圈/榜单/群榜/回放/广告/上报/来源）与 `系统.当/平台/出口/进口` 双向钩子；
    开放数据域协议（`平台.贴共享`）；触摸/手势/区域/文本输入/震动。
  - **打包**：`jishi 打包` 内置 8 个官方目标（默认仍出原四类：便携/安装包/应用/压缩包；
    `桌面` / `微信小游戏` / `抖音小游戏` / `站点` 按需指定），支持 `打包.json` 配置、
    `清单.json` 校验、自定义目标适配器（`.jsh` 脚本或命令）；规范见 [`docs/打包规范.md`](docs/打包规范.md)。
  - **窗口/桌面**：原生窗口（wry + 系统 WebView；应用模式兜底）、多窗口、菜单/右键菜单/托盘/
    单实例/拖放/文件对话框、主题/无边框/拖动/徽标/最近文件、剪贴板、通知、页面↔宿主消息。
  - **数据库**：建表/插入/批量插入/查询/条数/汇总/修改/删除/索引/事务四件/迁移/执行 SQL；
    纯基石引擎（文件格式不是 SQLite，老库需迁移；全表扫描慢于 SQLite，点查更快）。
  - **Python 生态**：`从 python 导入` **只在 Python 参考实现上可用**（发行版 Rust 宿主没有 Python，
    会明确报错）；正式路径是标准库与本地包。

### 开发工具、编辑器与 AI 工具链

- **CLI**：`jishi 文件.jsh`、`-i` REPL（跨会话历史/Tab 补全/多行）、`--ast`、`--check`（只编译不跑）、
  `--fmt` / `--fmt-写回`、`--sandbox`、`--dump-bytecode` / `--load-bytecode`、`--stdin`。
- **诊断与修复**：`jishi 错误 <码>`、`jishi 源码静态检查`、结构化报错带 `line/col/length` 修复建议、
  `--json-errors`。
- **调试**：`jishi 调试`（断点/单步/变量/调用栈/就地求值）与 `jishi dap`（VS Code 调试适配器）；
  树遍历 / Python VM / Rust VM 三条执行器行为一致（C VM 已退役）。
- **语言服务**：`jishi lsp`（增量同步、诊断/补全/悬停/跳转/文档符号/工作区符号/格式化/重命名/
  快速修复/签名提示/语义高亮）；`editors/vscode-jishi` 零依赖客户端。
- **工程与分发**：`jishi 医生`、`jishi 新项目`、`jishi 教程`、`jishi 测试`（扫 `*_test.jsh`）、
  `jishi 自测`、`jishi 建站`、`jishi 打包`、`jishi 安装/卸载/列表/发布/索引/检查`、
  `jishi 升级`、`jishi 卸载 --自身`。
- **AI 原生**：`--ai-card` / `--lang-spec` / `--check` / `fix` 建议 / `jishi mcp`（stdio MCP Server）。
- **教程与示例**：`docs/tutorial/` 17 章 + `examples/`（桌面游戏、浏览器、打包、本地包、嵌入等），
  示例由判据保证可运行；`jishi 教程` 打印索引。

## 教程目录

| 章节 | 内容 |
|------|------|
| [01 你好基石](docs/tutorial/01_你好基石.md) | 运行基石、打印、变量、注释 |
| [02 数与文本](docs/tutorial/02_数与文本.md) | 运算、字符串方法、输入、列表 |
| [03 判断与循环](docs/tutorial/03_判断与循环.md) | 如果/否则、遍历/循环/当、链式比较 |
| [04 函数](docs/tutorial/04_函数.md) | 定义函数、作用域、递归 |
| [05 字典与结构化数据](docs/tutorial/05_字典与结构化数据.md) | 键值对、嵌套、计数器 |
| [06 文件与标准库](docs/tutorial/06_文件与标准库.md) | 文件读写、数学/时间/表格模块 |
| [07 综合实战](docs/tutorial/07_综合实战.md) | 记账程序：需求→设计→实现 |
| [08 语法糖](docs/tutorial/08_语法糖.md) | 多赋值解包/默认参数/推导式/文本插值 |
| [09 沙箱与 MCP](docs/tutorial/09_沙箱与MCP.md) | 沙箱三道保险/统一协议/MCP Server |
| [10 包管理](docs/tutorial/10_包管理.md) | 安装/卸载/列表/依赖解析 |
| [11 数据库](docs/tutorial/11_数据库.md) | 建表/插入/查询/汇总，钱存整数分（纯基石引擎） |
| [12 Excel](docs/tutorial/12_Excel.md) | 导出成绩单、读别人的表做汇总（`.xlsx` 的五个坑） |
| [13 HTTP服务端](docs/tutorial/13_HTTP服务端.md) | 路由 + 处理函数、不起服务也能测、平台边界 |
| [14 网页](docs/tutorial/14_网页.md) | `html` 构件拼表单/表格/整页、转义与 XSS、服务端渲染的取舍 |
| [15 建站](docs/tutorial/15_建站.md) | `站点` 模块：布局/渲染/写站、样式指纹、可复现构建 |
| [16 桌面程序](docs/tutorial/16_桌面程序.md) | `窗口`：页面 + 基石逻辑、菜单、`打包` 成安装包 |
| [17 游戏](docs/tutorial/17_游戏.md) | `图形` 常驻帧循环、碰撞与穿墙、声音/精灵/瓦片/存档、16 ms 预算 |

## 项目结构

```text
rust/            **唯一正式实现**：jishi-ffi crate（前端接入 + 字节码 VM + 树遍历 + 原生标准库
                 + 自研零依赖 JSON/正则/压缩/加密/PNG 等）；`jishi-rs` 是完整宿主
                 （CLI/REPL/LSP/DAP/MCP/窗口/打包/升级卸载）；`rust/src/bin/packstub` 是自研安装器存根；
                 `ir/`（JEIR 提升/验证/解释器/dump，M351）· `feedback.rs`（`.jip` 档案，M352）·
                 `codegen/`（x64/arm64 共享后端 + Tier 1/2 特化，M353–M361）· `aot/`（`.jaot` 基线 + PGO，
                 M354/M360）· `diag.rs`（栈映射/去优化定位，M361）· `profiler.rs`（`jishi 剖析`，M362）·
                 `wasm_manifest.rs`（`--wasm-info`，M376）；`stdlib/` 64 模块 / 779 函数（含 `stdlib-jishi/*.jsh` 内嵌）
frontend/        **前端核心** crate `jishi-frontend`（纯 Rust 零依赖：词法/语法/编译器/序列化/
                 本地包展开/声明检查；`core/` 与 `wasm/` 共用）
core/            pyo3 扩展（`JISHI_FRONTEND=rust` 给 Python 前端用；`core/build.py` 一键编 `_core.pyd`）
wasm/            `jishi-wasm` crate：同一套 Rust 引擎编到 `wasm32-unknown-unknown`
                 （裸 C ABI，不上 wasm-bindgen）；`jishi-wasm.js` 手写胶水（含清单加载校验）；
                 `jishi-wasm.json`（M376 生成的运行时清单）；`tools/build_wasm.py` 产
                 `site/jishi_wasm.wasm`（约 4.5 MB）
oracle/jishi/    **判据基准**（不分发、无安装入口）：Python 参考实现（词法/语法/AST/树遍历/
                 字节码 VM/标准库/调试器/沙箱/MCP）；`stdlib-jishi/` 是编译期展开的基石库层
                 （参数/容器/统计/迭代/中文/数据库/训练）；`version.py` 读 `pyproject.toml`（版本唯一来源）
templates/       官方模板：`minigame/host/adapter.js`（小游戏薄宿主适配，不含业务）、
                 `minigame/openData/index.js`（开放数据域协议模板）
tests/           6100+ 项判据（多执行器对拍/跨宿主/漂移检测/安装器/打包目标/平台层/视觉与 AI/
                 执行架构三档差分/六项目反馈回归）；`tests/cases`、`tests/error_cases` 是黑盒语料；
                 `tests/conformance/` 是前端四阶段基线
examples/        教程示例、桌面游戏、浏览器/打包/本地包/嵌入示例、AI few-shot 与探针项目
docs/            语言规格、设计决策（D1–D236）、执行架构、闸门复验报告、安装与升级、打包规范/指南/手工清单、
                 宿主契约、开放数据域契约、工具链、调试器、路径图（0.4.x / 平台与开放打包）、
                 测试跳过说明、发布元数据（`发布元数据/<版本>.json`）、真实项目、版本历史（归档区）
tools/           仓库工具：`test_all.py`（三节全量入口）、`批跑.jsh`/`批跑.py`、`自测.jsh`、
                 `对拍.jsh`/`对拍_子进程.py`/`对拍名单.json`、`check_engines.py`、`引擎快照.py`、
                 `conformance.py`、`audit_*.py`、`probe_*.py`、
                 `gen_*.py`、`build_wasm.py`、`build_release.py`、`publish_github.py`、
                 `drill_install.py`、`下游回归.py` + `六项目联动检查.py`、`release_meta.py`、
                 `gen_wasm_manifest.py`、`check_docs_examples.py`、`检查包体` 等
selfhost/        自举前端（基石写）：`词法.jsh`（M327 完整词法器 → conformance tokens 阶段 JSON）·
                 `语法.jsh`（M328 全语法语法器 → conformance ast 阶段 JSON）·
                 `编译.jsh`（M330 语义收集 + 字节码生成 → conformance bytecode/diagnostics 与 JBC v1）·
                 `固定种子/`（M331 固定点种子 `编译.jbc` + `种子.json`；S1==S2==S3，不随提交漂移）
editors/vscode-jishi/  VS Code 扩展（语法高亮/片段/补全/诊断/跳转/格式化/重命名/语义高亮/调试；
                 版本独立递增，`vsce package` 出 vsix）
assets/          品牌资产；`bench/` 基准夹具；`evals/` AI 题库（不再是发版闸门）
site/            本机构建产物（wasm 素材/试玩页/文档站；不进 git，CI 现编）；官网与部署在独立仓库
                 `基石官网`（读本仓库 README/CHANGELOG/docs/examples）
```

> 已退役并删除：`cvm/`（C VM，0.4.0 M287）、`oracle/node/`（Node 宿主，0.3.7 M226）。
> 仓库里不再有 `cvm_bind.py`、`jsvm.dll` 或 Node 镜像实现。

## 架构与数据流

```
源码 ──→ Rust 前端（frontend/：词法 → 语法 → AST → 字节码）
               ├─→ Rust 树遍历（walk，语义基准 / 判据）
               └─→ Rust 字节码 VM（默认，进程内）──→ 原生标准库（Rust + stdlib-jishi/*.jsh）
                         └─→ 同一份编到 wasm32（浏览器/窗口页面/小游戏）

Python 参考实现（oracle/jishi/）：独立一套词法/语法/树遍历/字节码 VM，
只作判据基准（tools/check_engines.py 与 conformance 逐字节对拍）
```

- **正式实现只有一套（Rust）**：`frontend/` 是纯 Rust 零依赖前端，`rust/` 是宿主与 VM，
  `wasm/` 复用同一份引擎编到 `wasm32-unknown-unknown`；Python 在 `oracle/` 只作基准。
  **执行分层（0.4.2）**：默认 Tier 0 = Rust 字节码 VM（含解释器引用快路径、旧 loop JIT 为标准 Tier 1.5
  特例）；热函数升级 Tier 1（共享后端 x86-64/AArch64 基线整函数 JIT）；反馈稳定的数值/引用站点进
  Tier 2（拆箱数值、守卫、精确去优化回解释器重跑）；同一 IR/后端可离线产出 `.jaot`（`jishi 编译` /
  `--aot`，含 PGO 特化）。所有层在错误文本、调用链、`--json-errors`、信号退出码上与解释器逐字节同
  （栈映射/状态表定位），调试/DAP 只跑解释器；见 [`docs/执行架构.md`](docs/执行架构.md)。
  **多执行器逐字节对拍**（树遍历 / Python VM / Rust VM），`tools/check_engines.py` 扫 228 语料
  （224 对拍 + 4 豁免）不一致 0；`tools/引擎快照.py` 另做真 CLI 快照对拍；`tools/对拍.jsh`（M326）
  用基石写同一口径（默认全量、`--出`/`--对拍` 快照，与 Python 版同结论且更快）。
- **前端四阶段一致性**：`tools/conformance.py` 对 190+ 语料 × 四阶段逐字节比对冻结基线；
  `core/` 只在 `JISHI_FRONTEND=rust` 时给 Python 前端提供 Rust 实现，发行版不用它。
- **标准库两层**：宿主原生 Rust（文件/网络/正则/压缩/加密/图形/窗口/图像/字体/张量等）+
  纯逻辑模块用基石写一遍（`stdlib-jishi/*.jsh`，编译期展开），后者是「换执行器不改行为」的强判据；
  两套实现的签名与默认值由 `gen_signature_cache` / `gen_stdlib_sigs` / `gen_langdata_rs` 同步，
  `test_m51`/`test_m212`/`audit_ai_card` 守着。
- **AI 原生能力**：语言卡（`--ai-card`，完整签名 + 分片 + 本机已装包 + 常见坑）与语言规格
  （`--lang-spec`）从同一事实源产出；结构化报错带错误码/位置/修法建议（`line/col/length`）；
  `jishi mcp` 把执行能力暴露给 MCP 宿主；`--check` 只编译不跑。
- **宿主契约与平台层（0.4）**：`宿主.接入` 让图形/声音/存档/资源/输入/平台走可注入后端；
  `环境()` 区分 `命令行` / `页面` / `小游戏`；小游戏官方适配模板只做薄适配（不伪造业务 DOM），
  业务全部在 `.jsh` 里；页面/小游戏共用同一份源码。
- **开放打包（0.4）**：`jishi 打包` = 规范化暂存 + 基线清单 + 目标适配器（内置 8 目标与第三方
  `.jsh`/命令适配器同一契约）+ 事务提交 + `打包.校验`；清单（大小+sha256）是唯一事实。

## 环境要求

- **使用**：从 <https://基石.cn/download.html> 下载发行包（Windows 安装程序 / zip、
  Linux / macOS 压缩包）—— 发行版是 **cargo 单二进制**，**不用先装 Python**，也**没有 `pip install`**。
- **从源码开发**：需要 **Rust 工具链**（构建前端 + 宿主 + wasm 目标）与 **Python ≥ 3.13**
  （只用于判据基准、生成器与测试，**不是运行时依赖**）。Windows 还要 MSYS2 mingw（`windres`
  嵌图标与 VERSIONINFO；不编任何 C 虚拟机）；Linux 还要 WebKitGTK/GTK 开发头（原生窗口）。
- **Node.js 18+**（仅开发/判据）：跑 wasm 判据的无头替身、`vsce`/`npm` 打扩展、`verify-lsp.js` 自检；
  不再跑基石代码（Node 宿主已退役）。
- **wasm 目标**：`rustup target add wasm32-unknown-unknown`（编 `site/jishi_wasm.wasm`）。
- **不再需要第三方安装器编译器**（0.4 起自研安装器，Inno 已清出仓库）。
- Windows 注意：venv 可执行文件在 `Scripts/` 而非 `bin/`。

## 外部依赖（全部清单）

> 🔴 **这一节是唯一权威清单。** 代码里出现任何第三方库，这里必须有它；反过来，
> 这里列着的就是将来「自己写一份」的**靶子**（第四节给了动手顺序）。
> `tests/test_m176_hygiene.py` 会拿这份表和四个 `Cargo.toml` 对账 —— 漏写、多写都红。

**一句话现状**：Python（判据基准）与 Node（仅工具）侧零第三方依赖（全是标准库），
Rust 侧的第三方**只剩 GUI 那一套**（`wry` / `tao` / `muda` / `tray-icon` / `rfd`，以及 Linux 的
`gtk` 绑定）—— 换句话说：**非 GUI 部分一个第三方 crate 都没有**。
`encoding_rs`（M204）/ `rusqlite`（M202b）/ `png`（M205）都已还掉：
编码换成自带 WHATWG 静态表、数据库换成纯基石引擎、PNG 自己解（`pngdec.rs`/`pngenc.rs`）。
`jishi-frontend` / `jishi-ffi` 是本仓库自己的 crate（路径依赖），不算第三方。

### 一、随发行版走（用户机器上真的有）

| 依赖 | 版本 | 用在哪 | 干什么 | 为什么不自研 | 摆脱难度 |
|---|---|---|---|---|---|
| ~~`encoding_rs`~~ | ~~0.8~~ | ~~`编码`~~ | ~~GBK 码表~~ | **M204 已删**：改成自带的 WHATWG 静态表（`data/gbk_whatwg.txt` → 三端生成物） | ✅ 已摆脱 |
| ~~`rusqlite`~~ | ~~0.40~~ | ~~`数据库`~~ | ~~SQLite~~ | **M202b 已删**：`数据库` 换成纯基石引擎（D115 推翻了 D78） | ✅ 已摆脱 |
| `wry` | 0.47 | `窗口` | 系统 WebView 外壳 | Win32 / Cocoa / GTK 三套 WebView 宿主 | ★★★ 不建议 |
| `tao` | 0.34 | `窗口` | 窗口 + 事件循环 | 同上 | ★★★ 不建议 |
| `muda` | 0.17 | `窗口` | 菜单栏 / 右键菜单 | 三套原生菜单（HMENU / NSMenu / GTK） | ★★☆ 单平台能自己写，三平台 = 三份要维护 |
| `tray-icon` | 0.21 | `窗口` | 托盘图标 | Shell_NotifyIcon / NSStatusItem / appindicator | ★★☆ 同上 |
| `rfd` | 0.15 | `窗口` | 打开 / 保存文件对话框 | IFileDialog / NSOpenPanel / GTK | ★★☆ Windows 用 COM 自己包一层可行 |
| ~~`png`~~ | ~~0.17~~ | ~~`窗口`~~ | ~~解托盘图标~~ | **M205 我们不再直接依赖**：`pngdec.rs` 自己解（复用自家 inflate）。⚠️ 它仍作为 `muda`（macOS）/`tray-icon`（macOS·Linux）的**传递依赖**留在锁里 —— 那两个库内部要用；Windows 上根本不编 | ✅ 直接依赖已摆脱 |
| `gtk` | 0.18 | `窗口`（**仅 Linux**） | 一处类型 `upcast_ref` | 只需要「把 `&ApplicationWindow` 转成 `&Window`」 | ★☆☆ 只此一处，跟着 `muda` 走 |

> `encoding_rs`（M204）/ `rusqlite`（M202b）/ `png`（M205）**都已经还掉了直接依赖** ——
> 剩下的六行全是**平台 GUI** 层面的破例。换句话说：非 GUI 部分，本项目**不欠任何第三方依赖**。
> 📌 `png` 与 `encoding_rs` 有一点不同：它不再是**我们**的依赖，但 `muda` / `tray-icon`
> 自己还带着它（各自平台的默认图标加载）。要让它从锁里彻底消失，得等那两个也换成自己的
> —— 如实写在这里。理由分别记在 `docs/设计决策.md` D79 / D104 / D105。
> （`rusqlite` 那一行划掉了：M202b 用基石自己写的引擎替掉了它，见 D115。）
> 窗口那七个全是 `optional`，挂在 `native-window` 特性下 —— `--no-default-features`
> 编出来的宿主没有窗口能力（`窗口.打开` 会明确报错）。

### 二、只在构建 / 判据链里（发行版不带）

| 依赖 | 版本 | 用在哪 | 说明 |
|---|---|---|---|
| `pyo3` | 0.29 | `core/` | 把前端包成 Python 扩展 `_core.pyd`，给 Python 侧与一致性夹具用。**发行版用不到**（发行版是 cargo 单二进制） |
| `pytest` | 9.x | 测试套件 | 开发期工具 |
| `pillow` | 11.x | `tools/make_logo.py` | 只用来生成图标，不参与运行时 |

### 三、系统库（不是 crate，装的时候要有）

| 平台 | 要什么 | 什么时候需要 |
|---|---|---|
| Linux | `libwebkit2gtk-4.1` · `libgtk-3` · `libayatana-appindicator3` | **编译 + 运行**原生窗口 |
| Windows | WebView2 运行时（Win11 自带；Win10 装过 Edge 就有）+ `WebView2Loader.dll`（**必须跟 exe 同目录**） | 运行原生窗口 |
| macOS | 系统自带 WKWebView | 无需安装 |

### 四、想摆脱它们的话，按这个顺序下手

1. ~~**`png`**~~ ✅ **M205 已做**：`pngdec.rs` 自己解（灰度/RGB/调色板/灰度+α/RGBA、
   1/2/4/8/16 位、五种过滤器、Adam7 隔行），判据拿 PIL 的样例逐字节对拍。
   剩下的传递依赖在 `muda` / `tray-icon` 里，等 GUI 那套自写才会消失。
2. **`gtk`**：只为一处类型转换；哪天菜单不走 GTK，它自己就消失了。
3. **`muda` / `tray-icon` / `rfd`**：Windows 单平台各几百行 FFI 就能替 —— 但要**同时**维护
   macOS / Linux 的两套，收益要看用户实际用哪个平台。
4. **`wry` / `tao`**：不建议。这不是「写一个库」，是「重造 GUI 工具链」。
5. **`encoding_rs`**：不建议。那是**数据**（两万个码位的表），自己写只会得到一张更小的表。
   （`rusqlite` 曾经列在这里，M202b 已经把它拿掉了 —— 用基石自己写的引擎。）

> 📌 记账：每个依赖的**代价**（crate 数、冷构建秒数、exe 体积）都写在
> `docs/设计决策.md` 里；改依赖要连那张表一起改。

## 开发环境（想改这门语言，先装这些）

> 只想**用**基石跑程序的话，下载发行版就行（见上面「安装」），**下面这些一个都不用装**。

| 工具 | 版本 | 干什么 | 少了它会怎样 |
|---|---|---|---|
| **Python** | **≥ 3.13**（`pyproject.toml` 的 `requires-python`） | 判据基准（`oracle/`）、全部工具脚本（`tools/`）、pytest | 跑不了测试与构建脚本 |
| **Rust**（cargo） | stable，edition 2021 | 唯一正式实现：`rust/`（宿主）· `frontend/`（前端）· `core/`（pyo3 扩展）· `wasm/`（引擎） | 没有 Rust 宿主 ⇒ 窗口 / 打包 / CLI 都编不出来 |
| **C 编译器** | gcc / clang（Windows 走 MSYS2 mingw） | **仅 Windows 编 `windres` 嵌图标与 VERSIONINFO**；不编 C VM（已退役） | Windows exe 丢图标/版本资源，判据会红 |
| **Node.js** | 18+ | **不再跑基石代码**（Node 宿主 0.3.7 已退役）。杂活：wasm 判据的无头运行器、`vsce`/`npm` 打扩展、`verify-lsp.js` | wasm 判据与扩展打包判据跳过 |
| **wasm 目标** | `rustup target add wasm32-unknown-unknown` | 编 `site/jishi_wasm.wasm`（窗口/页面/小游戏引擎） | 窗口/页面是**白屏**（零报错） |
| ~~**Inno Setup**~~ | —— | **0.4 起不再需要**（M290：第三方编译器那条路已拆） | 不受影响：安装包由自研安装器产 |

### 最短上手（Windows）

```bash
git clone https://github.com/benxiaoniao/JISHI.git
cd JISHI
python -m venv .venv
.venv/Scripts/pip install -e . pytest pytest-xdist pytest-timeout

export PATH="$HOME/.cargo/bin:/d/CLion/CLion 2026.2.1/bin/mingw/bin:$PATH"   # 按本机实际改
cargo build --release --locked --manifest-path rust/Cargo.toml       # Rust 宿主
.venv/Scripts/python tools/build_wasm.py                            # wasm 引擎素材
.venv/Scripts/python core/build.py                                  # pyo3 扩展 _core.pyd

.venv/Scripts/python tools/test_all.py                               # 三节全量（并行 + 墙钟 + 重活）
```

macOS / Linux 把 `.venv/Scripts/` 换成 `.venv/bin/`。

📌 **顺序**：`build_wasm.py` 要 Rust 工具链；`core/build.py` 要 Python 头文件；窗口/打包依赖前两步产物。
`jishi-rs.exe` 在 `rust/target/release/`，开发时也可用 `rust/target/release/jishi-rs` 直接跑。

### 各平台额外要装的系统库

| 平台 | 装什么 | 为什么 |
|---|---|---|
| **Linux** | `libwebkit2gtk-4.1-dev` · `libgtk-3-dev` · `libayatana-appindicator3-dev` | 原生窗口 / 托盘 / 菜单 |
| **Windows** | WebView2 运行时（Win11 自带；Win10 装过 Edge 就有）· MSYS2 mingw（`windres`） | 运行原生窗口 / 嵌 exe 图标与版本资源 |
| **macOS** | Xcode Command Line Tools | 系统工具链 |

Ubuntu 一次装齐：

```bash
sudo apt install -y libwebkit2gtk-4.1-dev libgtk-3-dev \
                    libayatana-appindicator3-dev
```

### 装坏了怎么查

`.github/workflows/ci.yml` 把上面每一步在 ubuntu / windows / macos 三个 runner 上**原样跑了一遍** ——
本地哪一步报错，对着那个文件比最快。另外 `jishi 医生` 会自检运行时环境（不是开发环境）。

⚠️ 想跑**真开窗口**的判据，得在有桌面的机器上（CI 的 runner 没桌面，那些用例被 `JISHI_NO_GUI=1` 跳过
—— **跳过不等于验过**，见 [`docs/测试跳过说明.md`](docs/测试跳过说明.md)）。

### 程序崩了 / 被杀 / 退出码怎么看（故障排查）

| 退出码 | 含义 | 有没有诊断 |
|---|---|---|
| `0` / `1` | 正常结束 / 语言错误（语法、类型、运行期报错） | 正常输出 / 中文错误块；**不写崩溃日志** |
| `101` | Rust 宿主未捕获 **panic** | stderr 有消息 + 位置 + 短回溯 + 日志路径；日志 `类型：panic` |
| `130` | Ctrl+C / Ctrl+Break / POSIX **SIGINT** | stderr 一行原因；日志 `类型：signal` |
| `143` | POSIX **SIGTERM** / Windows 控制台关闭或关机 | stderr 一行原因；日志 `类型：signal` |
| `−1`（Windows）/ `137`（POSIX） | **外部强杀**（`TerminateProcess`、计划任务、`SIGKILL`）—— **语言抓不住** | 无 stderr、无日志；用**阶段日志 + 断点续跑** |

- **崩溃日志**：默认 `~/.jishi/crash.log`（`$JISHI_HOME/crash.log`；Windows `%USERPROFILE%\.jishi\crash.log`），
  `JISHI_CRASH_LOG=<路径>` 可指定；追加写，不覆盖旧记录。
- 看到退出码 `−1` 且零输出，常见于**外部终止**（不是语言错误）：长任务请按阶段落盘，下次启动跳过已完成阶段
  （中文字形数据集的 `工具/训练.jsh` 就是这么跑完的）；详见 [`docs/工具链.md`](docs/工具链.md)「B13：进程终止 / 崩溃可诊断性」。
- 自检（正常使用不用设）：`JISHI_TEST_PANIC=消息`（跑完后主动 panic）、
  `JISHI_TEST_SIGNAL=SIGINT|SIGTERM|CTRL_BREAK_EVENT|…`（模拟可捕获信号）。

## 开发：运行与测试

```bash
# 运行脚本 / REPL / AST / 只检查 / 格式化
rust/target/release/jishi-rs examples/01_猜数字.jsh
rust/target/release/jishi-rs -i
rust/target/release/jishi-rs examples/01_猜数字.jsh --ast
rust/target/release/jishi-rs examples/01_猜数字.jsh --check
rust/target/release/jishi-rs 格式化 examples/01_猜数字.jsh --check

# 三节全量（并行 + 串行·墙钟 + 重活；JISHI_NO_GUI=1 跳过真窗口）
JISHI_NO_GUI=1 python tools/test_all.py
python tools/test_all.py --只并行          # 日常自检
python tools/批跑.jsh                      # 基石写的批跑（M293）
jishi tools/对拍.jsh                       # 基石写的三执行器对拍（M326；--出/--对拍 快照）

# 判据体检
python tools/check_engines.py              # 三执行器对拍（221 语料，不一致 0）
python tools/conformance.py check          # 前端四阶段基线
python tools/audit_language.py             # 语言本体安全审计（危险 0）
python tools/audit_ai_card.py              # 语言卡审计（0 问题）
python tools/audit_tests.py --简           # 测试退役体检
python tools/自测.jsh --被测 rust/target/release/jishi-rs.exe

# 性能
python tools/bench_vs_python.py            # 基石 vs CPython（固定规模）
python tools/bench_jit_slots.py            # JIT 引用槽 A/B（斜率口径）
python tools/bench_frontend.py             # 前端吞吐（加 --自举 同口径量 selfhost/词法.jsh 与 语法.jsh）
```

⚠️ 本机 Git Bash 里通常没有 cargo/windres，跑全量前先加 PATH：
`export PATH="$HOME/.cargo/bin:/d/CLion/CLion 2026.2.1/bin/mingw/bin:$PATH"`（按本机实际路径），
否则 Rust 判据会静默 skip、Windows exe 丢图标资源。

## 关键技术决策（详见 docs/设计决策.md）

- **D1 技术栈透明**：**前端一份（Rust `frontend/`）编到所有宿主**；发行版是 **Rust 单二进制**
  （VM + 标准库 + JIT + 窗口）；**正式实现只有一套（Rust）**，Python 在 `oracle/` 只作判据基准，
  C VM（M287）与 Node 宿主（M226）已退役删除。不 fork / 不 patch CPython。
- **D2 分词消歧**：关键字粘连检查只针对多字关键字，单字关键字不做前缀检查，避免误伤日常词。
- **D3 全角标点**：字符串与注释外做一对一归一化（`＝`→`=` 等）；全角空格 U+3000 在缩进中报错。
- **D4 执行模型**：树遍历 / 字节码 VM 两条路（Rust 两份 + Python 两份），语法一份、
  语义逐字节对拍（`tools/check_engines.py`）；**不是**「解释一份、编译一份」。
- **D5 标准库**：宿主原生实现为主（Rust），纯逻辑模块再用基石自己写一份（`stdlib-jishi/`：
  参数 / 容器 / 统计 / 迭代 / 中文 / 数据库 / 训练）；发行版没有 Python，
  `从 python 导入` 只在 Python 参考实现上可用（跨语言宿主明确报错）。
- **D109/D146/D147 性能**：JIT 手写 x86-64/ARM64 发射器（零依赖），0.4 M294 加引用槽（下标/追加），
  M295 布局整站未完全达标如实记录；不引 cranelift/LLVM。
- **D143 字节原语**：有符号/无符号拆两个函数、参数顺序「数据→宽度→端→偏移」、`字节缓冲` 是引用句柄。
- **D159–D169 平台层与开放打包**：宿主是显式契约不伪造 DOM；打包是开放能力、语言自身安装是另一件产品；
  M316 双端同源（一份 `.jsh` 字节源，平台差异进配置/能力查询/官方模板）。
- **D170 0.4.0 收口**：版本冻结与文档/扩展同步口径（见 `docs/设计决策.md`）。
- **D171–D180 语言补全与性能**：位运算/复合赋值（D173）、多语句匿名（D174）、记录类型（D176）、补缺包；
  CALLM 超指令 + 字典整数键拆表（D178）、JIT 引用槽二期（D179）、AArch64 引用槽（D180）。
- **D181–D187 自举前端**：JBC v1 二进制字节码（D181）、`tools/对拍.jsh`（D182）、`selfhost/词法.jsh` /
  `语法.jsh` / `编译.jsh`（D183–D186）、自编译固定点 S1==S2==S3 + `--前端 自举`（D187）。
- **D188–D199 五项目反馈**：P0 包内链式调用（D188）、名字解析/作用域/静态检查（D189）、本地包与跨包实例（D190）、
  JIT 覆盖面二期（D191）、桌面打包/单文件 argv（D192）、窗口宿主稳定性（D193）、窗口/页面 API（D194）、
  HTTP 服务端正文（D195）、真 deflate（D196）、字体 `fvar/gvar` 可变实例（D197）、崩溃可诊断（D198）、
  标准库/API 小修（D199）。
- **D200–D202 测试提速（M344–M346，含 M345 测速与去重）**：三节分离与重活（D201）、夹具/子进程复用 + 耗时台账/慢榜 + 基线对比 + CI 对齐（D202）、`tools/test_speed.py` 与 `bench/test_speed_baseline.json`（M345）。
- **D203 0.4.1 收口**：版本冻结、文档/扩展同步、删除陈旧 `PROGRESS.md`（内容归档去向见 `docs/版本历史/README.md`）。
- **D204 0.4.2 架构方向（2026-12-26 立，0.4.2 收口定稿）**：执行架构换代 = 统一执行 IR + 类型反馈特化 + 精确去优化 +
  JIT/AOT 共后端（Tier 0 解释 / Tier 1 基线 / Tier 2 特化；JIT 与 AOT 同 IR 同后端）；`.jsh→Rust` 通用转译器不做；
  第三部 M349–M379 见 [`docs/路径图-0.4.2.md`](docs/路径图-0.4.2.md)，规范定稿见 [`docs/执行架构.md`](docs/执行架构.md)。
- **D205 0.4.2 范围增补（2026-12-26 晚）**：六项目 0.4.1 实测反馈 → 新增 **E 段 8 站 M371–M378**（语义静默错误 /
  包与作用域 / 窗口宿主 IPC / HTTP 健壮性与 Range / 数据库只读并发 + 日志 / 标准库与文档自检 / Linux headless 发行 /
  六项目联动回归），收口顺延 **M379**（0.4.2 共 31 站）。
- **D206 M349 开工底账（2026-12-27）**：统一基线 `bench/arch_baseline.json`（`tools/arch_baseline.py 测|对比`）+
  VM 剖面探针 `--features vmprofile`（`tools/arch_profile.py`）；**固定规模重测**纠正旧 1.69× 口径 →
  vs CPython 几何 **1.265×**（10 项 <1.0）、vs 原生 Rust **9.26×**；自举整编 **10,443ms**（0.47× Python），
  热点 Top1 紧凑续 15.4%；详见 [`docs/设计决策.md`](docs/设计决策.md) D206。
- **D207 M350 执行架构定稿（2026-12-27）**：新建 [`docs/执行架构.md`](docs/执行架构.md)（JEIR v1 四值类别/验证器/
  状态表与精确去优化、反馈档案 `.jip`、AOT 产物 `.jaot`、ABI v1、开关与预算、60 操作码覆盖表）；
  **后端选型**实测后定 **默认自研发射器扩展、不引入 Cranelift**（Cranelift 最小特性 38 个第三方 crate /
  依赖冷构建 134.2s / rlib 95.03MB，且不解决状态表/精确去优化/诊断/产物校验）；仓库零新依赖。
- **D208 M351 执行 IR（2026-12-27）**：`rust/src/ir/` 落地字节码→CFG/SSA 提升 + 验证器 + IR 解释器 +
  确定性 dump；`JISHI_IR=1` 走 IR 解释器（测试/自检；默认仍走原 VM）、`JISHI_IR_DUMP=<文件>` 旁路 dump、
  `jishi-rs --ir-selftest` 自检（9 项）；**221 条 check_engines 语料（含 219 条 conformance）与现 VM
  逐字节 0 不一致**；不改默认语义、零新依赖。
- **D209 M352 类型反馈与内联缓存档案（2026-12-27）**：`rust/src/feedback.rs` 落地 `.jip` v1 采集/规范化
  导出/读取校验（六类站点、≤8 标签/目标/形状、饱和计数、每函数 4096/模块 16MB 截断、JBC 摘要键绑定、
  11 类损坏矩阵一行提示不崩）；`JISHI_FEEDBACK_OUT`/`=0`/`=1`/`JISHI_FEEDBACK_IN` 与
  `--feedback-selftest`（8 项）；实测采集开销 3.46×（按需开启，默认不采集不落盘）；自举前端热点档案
  分布齐备；不改默认语义、零新依赖。
- **D210 M353 x86-64 Tier 1 基线整函数 JIT（2026-12-27）**：新增 `rust/src/codegen/{mod,x64}.rs`（统一
  执行 IR→机器码、零依赖自研发射器；默认阈值 64（函数级 256）（函数级 256） 次调用、旧 JIT 优先、纯函数子集外封存原因、运行期异常
  一律去优化交回解释器从入口重跑）；机器码直发读槽/写槽/常量/标量真值/整数 128 位比较，整数算术与
  文本拼接走助手快路径（`JStr::拼接` 单次分配），`refs` 存活压缩回收；`JISHI_NO_TIER1`/
  `JISHI_TIER1_THRESHOLD`/`--tier1-selftest`（4 项）；217 条可比语料纯解释器 vs 强制 Tier 1 **0 不一致**；
  通用文本累积循环 **3.84×**（慢核 ≥1.8×）、混合 1.86×、数字 1.79×；不改默认语义/字节码、零新依赖。
- **D211 M354 AOT 基线产物 `.jaot`（2026-12-28）**：新增 `rust/src/aot/{mod,real}.rs`（仅 x86-64、零依赖）
  + `codegen::编译字节` 拆分 + VM `试aot`：`jishi 编译 <入口.jsh> [--输出 <文件.jaot>]` 离线产出 `.jaot` v1
  （`JSA1` 头 + 6 段 TLV + 尾 sha256；无绝对路径/源码；确定性）；`jishi <入口.jsh> --aot <文件.jaot>` 按
  §6.3 顺序完整校验（重新提升+验证、状态表/栈映射逐项核对）→ W^X 执行，失败一行中文并整体回退；
  **17 例损坏矩阵**全不崩原因准确；`JISHI_NO_AOT=1`/`JISHI_NO_TIER1=1`/`JISHI_IR=1` 静默、`--不用jit`
  仍可用 AOT；装载额外启动 **+0.7ms**（≤2.53ms 预算）；三负载冷跑 **5.23×/2.39×/4.58×**；错误与
  `--json-errors` 与解释器逐字节同；不改默认语义/字节码、零新依赖。
- **D212 M355 AArch64 Tier 1 + macos-arm64 真机闸门（2026-12-28）**：`rust/src/codegen/rt.rs` 共享运行时
  （槽值/上下文/助手/执行内存/基线子集校验）+ `rust/src/codegen/arm64.rs` AAPCS64 后端（与 x64 同子集
  内联与同一助手表；4 字节定长、栈映射字节偏移）；`--tier1-selftest` 增 AArch64 编码结构自检；AOT 扩
  AArch64（`.jaot` arch=2；macOS/arm64 `MAP_JIT` + 写保护）；`test_m353`/`test_m354`/`test_m355` 在
  macos-15（arm64）CI 真跑差分/错误/AOT，CI 加一步 `-m 计时` 性能闸门（≥1.3×，本机同口径 1.86×）；
  x86-64/wasm 不退化、零新依赖。
- **D213 M356 特化① 数值/分支/调用目标（2026-12-28）**：`rust/src/codegen/num.rs` 反馈驱动拆箱数值计划
  （i64/f64/布尔 0-1、局部槽形、守卫表、比较→真值→分支融合）+ `rt.rs` 数值槽/`执行数值` + x64/arm64
  `编译数值字节`（值驻留 8 字节槽 + 操作数寄存器；溢出/取负溢出/整数除零/`min//-1`/浮点除零/入参类型/
  未赋值局部槽 7 类守卫 + 强制注入位图）+ VM `试tier2`/单态调用点直调缓存/`试跑数值`；
  `JISHI_NO_TIER2`/`JISHI_TIER2_THRESHOLD`(默认 128)/`JISHI_FORCE_DEOPT`；固定种子 **320 程序** Tier0 vs
  Tier2 差分 0 差异；纯数值循环 Tier2 相对 Tier1 **9.24×**；19 场景固定规模几何约 **1.25×**（单轮 1.23–1.30×；M349
  基线 1.265×）——**≥2.2× 闸门未达**（11 个引用类型场景留 M357/M358，如实记录）；旧 JIT/斐波那契不退化、
  错误/调用链逐字同、x64+arm64 同步、零新依赖。
- **D214 M357 特化②：引用类型快路径（2026-12-28）**：旧 loop JIT 扩 `文本/字典/实例/布尔` 类型与 16 条
  新 IR（x64+arm64 双后端；`文本节点` 独立节点/原地追加、字典整数键读写+撤销日志/省日志、实例 getter
  字段值入口提升、死循环变量只计数遍历、`文本(i)` 内建、文本/布尔追加列表）+ 编译/失败缓存 + 热度
  计数 512→4096 + 默认阈值 64（函数级 256）（函数级 256）；解释器快路径（`JStr::拼接/子串/从整数` 单次分配、单参纯内建/比较/拼接
  内联、迭代器池+`FOR_ITER` 内联、内建方法/模块/属性缓存、闭包单元直借、记录字段索引、字典单查表写）；
  `tests/test_m357_refspec.py` 14 项；19 场景固定几何 **2.85×**（官方 3 轮 2.88×，≥2.8 闸门达成）、
  自举整编 **9.0s**（≤6.0s 闸门未达，如实记录）、分配 13.97M→5.95M；零新依赖。
- **D215 M358 内联/调用帧/OSR（2026-12-29）**：解释器比较-跳融合/快载比较跳/实例字段直读/内建方法与用户方法
  实参直绑帧；旧 loop JIT 内联扩局部变量（`STORE_FAST`/`POP_TOP`、≤64 步、换函数守卫回退）；函数级 JIT 布尔返回/
  递归谓词/`DUP_TOP`/`UNARY_OP(非)` + CFG `函数栈深` 修三元短路分支汇合 + 按 `code_idx` 缓存；修 x86-64 去优化
  出口指针覆盖访问冲突（递归深度边界同报 E2000）；OSR（回边阈值 64/中断/继续）去优化错误与 `--json-errors`
  逐字节同；`tests/test_m358_inline_osr.py` 11 项；19 场景 **2.85×**（≥3.0× 闸门未达如实记录）、自举 **8.48s**
  （≤4.0s 闸门未达如实记录）、内联循环 1.50×；跨模块/闭包内联与栈映射 native 帧展开未做如实记录；零新依赖。
- **D235 M378 六项目联动回归 + 性能 / 测试闸门复核（2027-01-01）**：下游回归扩六项目（本地路径 / 引擎垫片 / `env_skip`；`JISHI_EXTERNAL_TESTS=1` 全跑 **20/20 步通过 372.5s**：新官网 45/45 + 迁移 + HEAD 真长度/Range 206/登录；数据库 445/445·139/139·29/29；磐石 6/6；营造 30/30；中文字形构建/校验/训练且 8 产物逐字节同；桌面营造 4 套含窗口 151/151）；抓并修 G11 框架层尾巴（营造框架 `119f605` + 新官网 `9ff7614`）；三把尺子复测 19 场景 **3.24×** / vs Rust 差距 **-45.7%** / 启动 +2.3%/+8.7%（前端编译 +19~43%、对拍/批跑 +22~27% 退化如实记）；`docs/0.4.2闸门复验.md` §33 22 条复验（≤660s 未达、自举速度未达、真窗待人工如实）；`tests/test_m378_regression_gate.py` 5 项；全量 6109 项：6021 通过 / 88 跳过 / 0 失败。
- **D236 M379 0.4.2 收口（2027-01-01）**：版本冻结 **0.4.2**（七处 + 五份 `Cargo.lock` + 重装/重生成/重编
  Rust·wasm·core + 固定种子重冻 + AOT 缓存重生成）；CHANGELOG 定版 `[0.4.2] - 2027-01-01` 并新开 `[未发布]`；
  README 0.4.2 事实（三把尺子前后表/架构摘要/进度/往哪走）；`docs/执行架构.md` 定稿；扩展 **0.4.25**；
  `docs/发布元数据/0.4.2.json`；`docs/0.4.2闸门复验.md` §33 逐条（未达如实）；`tests/test_m379_closeout.py`；
  全量三节 6119 项（6031 通过 / 88 跳过 / 0 失败，826.5 s）与三平台 Release + CNB。
- **D234 M377 Linux headless / server 构建 + 安装器 / 打包复核（2027-01-01）**：`--no-default-features --features jit` 构建不链 WebKit/GTK（修 packstub 无窗口编译；CI 新增干净 ubuntu `headless` 任务：ldd 无桌面库 + HTTP 冒烟 + 包解压冒烟）；`build_release.py --headless` 产 `jishi-<版本>-<平台>-headless` 包（不带 wasm 素材/桌面项/WebView2Loader/存根；Windows 实测可执行 8.49 vs 9.25 MiB，解压 10.29 MB）；`窗口.打开`/`窗口.*`/`图形` 在 headless 下明确中文报错；Release 新增 `linux-x64-headless` 任务（`release` needs `[build, headless]`；不进 `jishi-release.json`）；安装器 D19/D23/D24/D25 用 0.4.2 引擎真装真启复核（自带运行时单文件两条启动路、自定义目录升级单实例、卸载无残留、PATH 策略文档）；`tests/test_m377_headless_installer.py` 5 项；conformance 226 / 种子 / AOT 零变化。
- **D233 M376 标准库补缺 / wasm 元数据 / 文档示例自检（2027-01-01）**：`字典.项目()` 两宿主（`[[键, 值], …]`，顺序同 `键()`，每项新列表）；`文本.切片(s, 起, 止)` 两宿主（按字符、同 `s[起:止]`，函数 778→**779**）；Rust `打包` 补 `排除`（路径段不误伤 `bin/`）、`网络.获取` 补二进制拒收（E2002 指路 `网络.下载`）与 Python 对齐；顺修树遍历块作用域预检把多变量遍历目标名当读；`wasm/jishi-wasm.json` 单一来源（ABI 4 / 语言版本 / 16 导出 / 接口哈希）+ `jishi --wasm-info` 两宿主逐字节同 + JS 胶水清单加载校验（缺/不匹配中文报错）+ 构建/发行携带；`docs/发布元数据/0.4.1.json`（65 示例 / 契约哈希）+ `tools/release_meta.py --check`；`tools/check_docs_examples.py` 抽语言卡/few-shot/教程/附加页真跑（当前仓 65 单元 0 失效、旧写法 `${}`/`路径.列出目录` 即红）并接入 CI/Release；`tests/test_m376_meta_docs.py` 11 项；conformance 226 / 种子 / AOT 零变化。
- **D232 M375 数据库只读并发 / 锁探测 + 结构化日志（2027-01-01）**：内置 `数据库` 同步到 **0.7.8**（快照 v2，仍读 v1）；`数据库.打开(路径, {"只读": 真})` 只读并发（不拿写锁、不建文件、不加锁；服务持锁时命令行也能直查；写入口全拒为「只读」错）；`数据库.能打开(路径, 只读=假)` 无副作用探测；锁报错带属主/进程/主机/打开时间与恢复办法（陈旧锁自动回收，坏锁/跨机锁保守拒绝可只读）；`日志` 新增结构化 8 函数（新建/记/记四级别/设记录级别/行们）：时间/级别/消息/上下文，JSONL 或文本，按字节轮转保留 N 份，可写标准错误/输出（systemd/journald）或内存；老式 stdout 行为不变；函数总数 769→778；`tests/test_m375_db_log.py` 14 项；快照/日志加「紧凑代数」防并发紧凑重复；关闭默认不紧凑（P24 对齐 M212）；数据库 对拍 139/139、冒烟 445/445、工具箱 29/29、自检 19/19。conformance 226（计数不变；7 个含数据库源码的基线随内置 0.7.8 重冻、MANIFEST 产物哈希更新）/ 种子 / AOT 零变化。
- **D231 M374 HTTP 服务端协议健壮性与流式 / Range（2027-01-01）**：内置服务自动处理 `HEAD`（保留 `Content-Length`/`ETag`/`Content-Type` 等头、不发正文，普通/流式/文件一视同仁）；`解析请求` 暴露 `原始方法` 并加固畸形请求行（控制字符/段数/方法/目标/版本 → 400 + 关连接，两宿主同句）；读请求 2 秒超时 + 不完整头/正文 400（半开连接不拖死阻塞服务）；新增 `HTTP服务端.文件响应(文件路径, 内容类型, 头, 状态)`（64 KiB 块流式发、不整文件进内存；ETag/304、Accept-Ranges、Range 206/416、多段暂 200、缺文件 404）与 `流响应(下一块, 状态, 内容类型, 头)`（chunked/SSE，Python 侧补齐，阻塞与非阻塞四路径一致）；函数总数 767→769；`tests/test_m374_http.py` 12 项（含 32 MiB 内存峰值增量 < 8 MiB、半开连接 2 秒恢复）；营造框架 30 冒烟全过、新官网包站自测 45/45 全绿；conformance 226 / 种子 / AOT 缓存零变化。
- **D230 M373 窗口宿主稳定性与 IPC 契约（2026-12-31）**：`窗口.常驻` 拍合并（条件变量，回调完成后再空一个间隔，`每拍` 里 `处理一轮(1, 20)` 阻塞不饿死 `评估JS` 回调 / `调用页面` / `关窗`）；`系统.退出(码)` 两宿主 + wasm 报错；`窗口.调用页面(…, 回调?)` 页面没就绪先排队（`PageLoadEvent::Finished` / `宿主事件就绪`）、送达带 JSON 回执 + stderr 警告、自建 HTTP 服务页面可达；`空闲端口()` 避保留/排除端口并实测绑定；D27/D28/D16/D18 回归守卫；`tests/test_m373_window_host.py` 13 项（9 无界面 + 4 真窗口跳过，手工清单第九节）；三节合并 6062 项：5975 通过 / 87 跳过 / 0 失败（并行+重活单轮绿、串行因本机计时抖动分段复跑绿，详见测试现状口径）。
- **D229 M372 包 / 模块与作用域（2026-12-31）**：N16 包内别名导入三前端修（`别名 or 包名` 绑定；
  嵌套包 / junction / `包.json` 依赖并存 / `--check` 回归）；包内 `全局` 树遍历写根模块环境修；
  函数「先读后 `令`/定义」静态抓 E0301（两宿主同、35 错例转入静态正判、语料零误报）；规格 §5.6.1
  三种正写法 + 卡面 2d；固定种子 1,535,429B `f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259`
  + AOT 2905B `4b9a25f2…`；conformance 226 零变化；`test_m372_package_scope.py` 10 项；全量 6049 项：
  5966 通过 / 83 跳过 / 0 失败。
- **D228 M371 语义缺陷与静默错误治理（2026-12-31）**：`文件.原子写` 收文本/字节、文本写族拒字节
  （E2002 两宿主同句）；`尝试` 内中断/继续/返回根因修（三前端跳转表 CHECK_SIGNAL/LOOP_SETUP + 两 VM
  信号分发；三执行器/自举/进程场景一致）；静态检查 `call.discard` 扩新容器方法、`name.shadow` 可操作
  修法 + 卡面全 36 内建+9 异常、Rust `--check` 补齐静态 error；CSV 空单元格补空串键；卡面勘误；
  conformance 226 计数不变（14 条仅 CHECK_SIGNAL 目标重冻）；固定种子 1,533,430B
  `476c1fcf90557987062f7d7d97d39fd05a9dabd24df861df482545be7e971191`；`test_m371_silent_errors.py` 9 项；
  全量 6039 项：5956 通过 / 83 跳过 / 0 失败。
- **D227 M370 真实缺口补丁包（2026-12-31）**：无语法变更；静态检查不存在路径报 `check.read` 两宿主一致；
  Rust 三模式编译 E0301 提示补定义名行；格式化器 `.` 后关键字方法名括号紧贴；Rust 类构造支持命名参数 +
  Python 构造错真实文件名；Python 命名参数错误与 Rust 同句中文（内建/方法/标准库）；Rust 四子命令
  `--help` 退 0 不进 REPL；未做重复关键字名（Python 调用字典合并）记账；`test_m370_gaps.py` 7 项；
  全量 6030 项：5947 通过 / 83 跳过 / 0 失败。
- **D226 M369 可选静态类型检查 `--类型检查`（2026-12-31）**：默认关闭、无语法变更；`源码静态检查
  --类型检查` / `--check --类型检查` / 直跑 `--类型检查`；E0401–E0405（参数/返回/字段方法/操作数/
  标准库签名）；两宿主文本/JSON 逐字节同；标准库类型表与 `stdlib_sigs` 同源（455 函数）；现有语料
  零 E04xx 误报；自举前端明确报「该模式不支持」；无档案 AOT 标注提示（段 7/`flags=0x0200`，守卫失败
  回落解释器；旧基线 flags=0 六段不变）；`test_m369_typecheck.py` 9 项；全量 6023 项：5940 通过 /
  83 跳过 / 0 失败。
- **D225 M368 带载荷枚举与匹配（2026-12-31）**：`枚举 表达式：` 成员带字段 `数字(值)`/`加法(左, 右)`/
  零字段 `无`；构造 `表达式.数字(3)`、字段只读、`.改`；值语义判等/哈希/JSON `{"变体":…,"字段":{…}}`；
  `情形 拆 表达式.数字(值 = 甲)` 变体模式 + `令` 变体解构；漏兜底 → E2005「匹配不到：…」；解析期脱糖
  `$造枚举`（无新 AST/操作码）；旧枚举零变化；三前端逐字节同；种子 1,533,262B `b1eb4a87…`；新语料
  67 + 错误 105/106/107 → conformance 226/错误 106/check_engines 228 不一致 0；`test_m368_variants.py`
  8 项；全量 6014 项：5931 通过 / 83 跳过 / 0 失败。
- **D224 M367 记录解构与绑定模式（2026-12-30）**：`令 点(横 = 甲, 纵 = 乙) = 某点` 记录解构
  （只按字段名、部分/`_`/嵌套/空模式；E2002/E0201 可操作错）+ `情形 拆 点(横 = 0, 纵 = 乙) [如果 …]：`
  记录模式（`拆` 软前缀；字面量/绑定/`_`/`其他`/嵌套/守卫/兜底/混用旧写法；旧匹配 AST 零变化）；
  解析期脱糖、不新增 AST/操作码、三执行器零改动；三前端 AST/字节码/诊断逐字节同；新语料 66 +
  错误 103/104 → conformance 222（旧 219 不变）/错误语料 103/check_engines 224/对拍 220；固定种子
  重冻 1,493,363B `32df539a…`（S1==S2==S3 + AOT 缓存 2905B/4 函数）；语言卡/langdata/语言规格/
  前端契约/TextMate/格式化器同步；`tests/test_m367_destructure.py` 7 项。
- **D223 M366 运行时自举可行性评估（2026-12-30）**：只报告不实现、**不改代码**；报告 `docs/评估-运行时自举.md`
  + 数据 `bench/runtime_eval.json`。结论：用基石写「能跑的」执行器可以，替换内核不行——迷你 VM 原型 **1.45M
  guest 指令/秒** vs 同引擎 Rust VM ≈25.7M（至少慢 **17.7×**，真 VM 估 20–50×；19 场景会从 3.24× CPython 掉到
  ~0.18×）；纯逻辑库展开比原生慢 **10.70×**（7 模块/7,302 行，仍可继续扩但附开销账）；VM/JIT/AOT/GC/CLI 内核
  留 Rust，离线工具继续基石化（已有 3 个/2,449 行）；默认前端保持双轨（M365 闸门不变）；`tests/test_m366_runtime_eval.py`
  5 项。
- **D222 M365 默认前端切换数据闸门（2026-12-30）**：四项门槛只过三平台 CI ⇒ **不切换，默认前端保持 `rust`**
  （无隐性开关，`--前端 自举` 仍是开发/判据开关）：整编 Rust 962.8 ms / 自举 11,567.4 ms（**12.01×**，
  门槛 ≤2.5×）、小脚本启动 +**74.2 ms**（≤10 ms）、CLI 严格全等 `--dump-bytecode` 212/219（6 例基石库展开
  + 1 例提示行）、三平台 CI ✅；内存 167.4 / 658.5–659.5 MB（3.94×）；`tools/default_frontend_gate.py` +
  `bench/default_frontend_gate.json` + `docs/默认前端切换评估.md` + `tests/test_m365_default_gate.py` 6 项；
  零新依赖。
- **D221 M364 自举前端 CLI 面补齐（2026-12-30）**：`--前端 自举` 补齐 `--ast`（`parse_有序` 保字段顺序 +
  `dump_ast` 同字）、`--stdin`（临时文件+`--显示名 <stdin>`）、`--sandbox`/`--json-result`
  （`run_sandboxed_precompiled` 同一沙箱实现），与 Rust 前端逐字节一致（含错误/超时/CRLF）；
  `selfhost/编译.jsh` 加 `--ast`/`--显示名` 并重冻固定种子（1,415,909B `4b86cfba…`，S1==S2==S3 +
  219/219 语料同基线；AOT 缓存重生成）；`tests/test_m364_selfhost_cli.py` 6 项；性能复测不退（整编
  11.751s VM / 11.980s AOT，M363 差距结论不变）；零新依赖。
- **D220 M363 自举前端上 AOT（2026-12-30）**：`tools/自举固定点.py --原生` 生成三份本机 AOT 缓存
  （`编译.jaot` 2905B/4 函数绑定固定种子、`词法.jaot`/`语法.jaot` 145B/0 函数；PGO 变体 2915B/0x0100）；
  `--前端 自举` 装载并校验固定种子/平台/版本，缺失静默回退、7 类损坏一行中文回退虚拟机，各模式与 Rust 前端
  逐字节同；**性能闸门未达如实记录**：词法 1.458s（≤0.6s）、语法 3.888s（≤1.1s）、整编 11.840s（≤2.5s），
  AOT/VM 0.98–1.00×（AOT 子集仅纯函数是根因）；`tests/test_m363_selfhost_aot.py` 8 项；零新依赖。
- **D219 M362 `jishi 剖析`（2026-12-30）**：`jishi 剖析 <入口.jsh>` / `--剖析` 产品化剖面（`profiler.rs`，默认关闭）：
  函数热点（采样估计自身/含子、调用、指令）、热点行/指令 Top、内联缓存、去优化（原因/行列经 M361 状态表）、
  分配七类、旧 JIT 内联决策、`JISHI_FEEDBACK_IN` `.jip` 档案摘要同源；文本/JSON、`--输出`/`--间隔`；
  报告只写 stderr/文件，stdout 与退出码不变；`tests/test_m362_profiler.py` 10 项（9 并行 + 1 计时，开销 1.18×
  ≤2.0×）；`docs/工具链.md` B14；零新依赖。
- **D218 M361 优化码可诊断性（2026-12-29）**：修 CALL 关键字实参被 JIT/AOT 快路径吞掉（`if knames.is_empty()`）；
  `diag.rs` 栈映射/状态表定位 + `--diag-selftest` 4 项，Tier2/AOT-PGO 去优化行给出 `源PC/行/列`；新增
  `tests/test_m361_diag_parity.py` 11 项（`error_cases` 101/101 四形态 0 差异、嵌套守卫/内联/OSR/递归边界/
  `--json-errors` 同字、panic/信号 101/130/143、POSIX 真 SIGINT 优化循环 130、调试器强开关会话逐字同）；
  `m343` 强开 Tier1/Tier2 回归绿；`docs/调试器.md` 第七节 + `docs/工具链.md` B13 第五节 + 语言卡坑段第 21 条；
  撤除单文件内嵌 AOT（Defender `Bearfoos.A!ml` 误报；单文件 V1 载荷 + 独立 `.jaot`）；`test_m360_aot_pgo.py`
  由 9→8 项；零新依赖。
- **D217 M360 AOT 特化 + PGO（2026-12-29）**：`.jaot` PGO 产物 `flags=0x0100` + 段 7 数值表（基线不变）；
  `aot/pgo.rs` 用 M352 `type` 站点选形 + `num::建计划_pgo` 必赋值消冗余读槽守卫；VM `试aot` 数值特化优先
  （守卫失败退回基线/解释器）；档案不可用一行警告退基线；单文件 v2 载荷 `--aot [--档案]` 本地内嵌真跑；
  硬上限产物 ≤64KiB（小脚本 ≤32KiB）/增量 ≤16KiB/编译 ≤5s（实测 2,418–2,904B、33–34ms）；冷跑/JIT 热态
  3 负载中位 **1.00× ≤1.2× 达成**（整 1.30×/浮 1.00×/文本 0.23×；整数略超如实记录）、比基线 AOT
  **4.25×/9.53×**；`tests/test_m360_aot_pgo.py` 9 项；`test_m354_aot.py` 占位断言改退基线；零新依赖。
- **D216 M359 统一并轨（2026-12-29）**：三套既有基准 21 形状同场对比（旧 JIT **21/21** vs 新引擎单独 **7/21**）
  ⇒ **保留旧 JIT 为标准 Tier 1.5 特例**（书面退场条件在 D216）；开关统一（`JISHI_JIT=0` / `--不用jit` /
  `JISHI_NO_TIER1=1` 关闭全部运行时 JIT；`JISHI_NO_AOT=1` 只关 AOT；新增对比窄开关 `JISHI_NO_OLD_JIT=1`）；
  `范围()` 预分配 + CLI 前端 `Module` 直接装 VM（去 JSON 往返）；19 场景固定几何 **3.23–3.25×**
  （≥3.0× 闸门达成、无单项退步）；`tests/test_m359_unify.py` 8 项；定向 JIT 回归 347 项全绿；零新依赖。

## 已踩过的坑（避免重踩）

1. `非` 的优先级必须**低于比较运算**：`非 年龄 >= 18` 是 `非 (年龄 >= 18)`；写成一元会静默给错答案。
2. 关键字粘连检查别误伤常用词前缀（`不在列表`/`不是我` 等要进 `_GLUE_CHECK_SKIP`）。
3. 块语句以 DEDENT 结束，parser 主循环不能要求 NEWLINE；全角引号需配对表。
4. `导入 文本` 会遮蔽内建 `文本()` 转换函数；调用括号内 `名字 = 值` 一律按关键字参数。
5. 多执行器对拍必须连**报错文本**一起比；改指令/语义要跑 `check_engines` 与 `conformance`。
6. 跨宿主数值原语不能用 Python 3.12+ 的 `sum()` 对小数做 Neumaier 补偿（与 Rust 顺序加差 1 ULP）
   —— 要显式顺序循环并按位对拍（M304 踩过）。
7. 新增标准库模块有固定成本（实现 / 签名缓存 / 宿主签名表 / `langdata.rs` / `build.rs` 内嵌模块 /
   TextMate 正则 / 写死清单 / `conformance freeze`）—— 先改实现、跑生成器、再重编 Rust。
8. 改 `训练.jsh` 必须重编 Rust/wasm（它是内嵌 `.jsh` 模块），否则两宿主跑旧逻辑。
9. Windows 对运行中的 exe：写入/删除不行、**改名可以**（升级/卸载的让路机制）；改 `packstub`
   卸载要清 `运行时.json`（不在清单 `文件们` 里）。
10. `rust/build.rs` 的 `windres` 不认中文路径、默认按 ANSI 读 `.rc`（要 `--codepage=65001`），
    图标先复制到 `OUT_DIR`；本机 PATH 里没有 cargo/windres 时判据会静默 skip。
11. 新增/改 `#[cfg(windows)]` 函数要同步非 Windows 兜底；POSIX 上 `fs::write` 出来的 exe
    没有可执行位，判据真跑它要 `os.chmod(0o755)`。
12. 真开窗判据必须能被 `JISHI_NO_GUI=1` 跳过；CI 上 GUI 是空白，只能本地验，跳过不等于验过。
13. 可变字体只做 TrueType `wght` 普通实例（M342：`字体.栅格化(f, 字, 尺寸, {"字重": 400})`、
    `字形前进(f, 字, {"字重": 400})`、`载入(源, {"字重": 400})`）；CFF2 可变 / hinting / 竖排 /
    彩色不做。400 实例对 GDI+ Regular 仍差 ~4%（GDI+ 的 hinting 吸整像素，本引擎不做）。
14. 批跑/解析 pytest 日志要 `--color=no`、`-vv --durations=0`、`-rfEs`（`-r` 只认最后一个）；
    CI 要装 `pytest-timeout`。
15. `rust/build.rs` 的 `cargo:rerun-if-changed` 只能写**相对 crate 真实存在**的路径：写仓库根的
    `assets/基石.ico` 会让 cargo 每遍判脏重编整条依赖链（M347 修；现由 `生成图标资源()` 按实际路径发）。
16. 测速/耗时记录即使只是旁路也要可靠：xdist worker 落盘会偶发丢文件，controller 汇总最稳；
    没有历史台账时别重排 `loadfile` 队列（冷缓存会饿死 worker）；`test_all` 的完整性守卫
    （收尾用例数 ≠ 耗时记录数）拒绝写台账/基线（M347 踩过）。
17. 手写的「现在在哪」状态快照（旧 `PROGRESS.md`）会过期并误导接入的工具 —— 已在 M348 删除；
    现状看 README / `docs/路径图-0.4.3.md` / `AGENTS.md`，逐版本看 `CHANGELOG.md`，历史在 `docs/版本历史/`。

## 往哪走

- **0.4.2 已收口并发布**（M349–M379，31 站，2027-01-01），版本冻结在 **0.4.2**：
  执行架构换代（M349–M362：三把尺子基线 · `docs/执行架构.md` 定稿 · JEIR + 验证器 + IR 解释器 · `.jip` 反馈档案 ·
  x86-64/AArch64 Tier 1 · Tier 2 数值特化 · 引用类型快路径 · 内联/OSR · 统一并轨（旧 JIT 保留 Tier 1.5）·
  `.jaot` AOT + PGO · 优化码可诊断性 · `jishi 剖析`）· 自举纵深（M363–M366：自举前端 AOT 缓存 · CLI 补齐 ·
  默认前端切换数据闸门不切 · 运行时自举评估）· 语言功能（M367–M370：记录解构与绑定模式 · 带载荷枚举与匹配 ·
  可选 `--类型检查` · 缺口补丁包）· 六项目 0.4.1 反馈补强（E 段 M371–M378：语义静默错误 · 包与作用域 · 窗口宿主 IPC ·
  HTTP 健壮性 + Range · 数据库只读并发 + 结构化日志 · `字典.项目()`/`文本.切片`/`--wasm-info`/发布元数据/文档自检 ·
  Linux headless 构建 · 六项目联动回归 20/20）· 收口（M379：版本冻结 · 文档与扩展 0.4.25 · 闸门复验 · 发布）。
  实测：19 场景固定规模 **3.24×** CPython（M349 1.265×）、vs 原生 Rust 差距缩 **45.7%**（9.26×→5.03×）、启动 ≤+10%；
  **如实保留的未达项**：自举整编 ≤2.5 s（M365 决策不切默认）、前端编译与对拍/批跑真实负载比 M349 慢、
  全量三节 ≤660 s（本机 M379 实测见 [`docs/0.4.2闸门复验.md`](docs/0.4.2闸门复验.md)）、真窗口类验收待人工、
  `冒烟_发布` 本机沙箱受限 31/32。
- **0.4.1 已发布**（M318–M348，31 站，2026-12-26）：语言补全四站 · 性能与 JIT · 自举前端固定点 · 五项目反馈 ·
  测试提速三站（M344–M346，M345 测速与去重） · 收口（删除 `PROGRESS.md` 等）。
- **0.4.3 进行中（2027-01-02 立稿，19 站：M380 ✅、M381 ❌ 已取消、M382 ✅）**，见 [`docs/路径图-0.4.3.md`](docs/路径图-0.4.3.md)：
  A 地基与收敛（M380 底账/Val 布局评估/Python 退役盘点 · M381 编译器共享（Rust `frontend` 唯一编译器）·
  M382 判据迁移 · M383 Python 参考执行器退役 + 元数据单源）· B 性能（M384–M385 Tier 1 通用化 · M386 Tier 2 引用特化 +
  内联 · M387 AOT 覆盖 + 自举整编 ≤2.5s · M388 默认前端闸门重开 · M389 旧 JIT 退场/分配削减 · M390 闸门复测 + ≤660s）·
  C 语言与标准库（M391–M397 六项目 0.4.2 反馈：字典/文本方法与静态检查、窗口常驻唤醒、安装/PATH/headless/SIGTERM、
  类型检查与枚举、图像几何/二分混型/编码、内置数据库同步/包依赖、文档与元数据）· D 收口（M398 复验 · M399 发布）。
- **0.4.3 M382 ✅ 已交付（2027-01-02，D240）**：判据与夹具迁移（**Python 执行器退出一致性主判据**）——
  `check_engines` 新口径 **Rust VM vs Rust 树遍历 walk.rs**（228 语料 / 225 对拍 / 3 豁免 / **0 不一致**；
  `--含自举` 也 0 不一致，缺口登记 0+6 条）· `conformance` 只走 Rust 前端（226/226）· `对拍.jsh` 只起
  `jishi-rs` 且与 check_engines 输出逐行同 · `引擎快照`/`engines` 三形态全 Rust · CI 删 Python 自测/包测步骤 ·
  Rust 新 `--ast-json`/`--walk-src` · 测试面去向盘点入 `docs/评估-Python退役.md`「M382 附录」（108/57/165/235/78）。
  **M381（编译器共享桥）已取消**（D239；共享运行时再次确认不做）；站数 20→19。
- **0.4.3 M380 ✅ 已交付（2027-01-02，D238）**：开工底账 `bench/arch_m380.json`（19 场景 3.155× CPython、vs Rust 5.24×、
  自举整编 9654.8 ms）· 性能覆盖尺子 `tools/性能覆盖.py`（**Tier 1 起点 0.04% 权重**、AOT 4 函数 0.04%）·
  真实负载清单 `tools/真实负载.py`（5 项输出等价；字形构建/校验产物逐字节同）· `docs/评估-Val布局.md`（现状 24B；
  **默认不做 8B/16B**）· `docs/评估-Python退役.md`（M381 编译器共享 → M382 判据迁移 → M383 删除 + 元数据单源；
  Python 宿主相关测试一并退役但不影响语言功能——先建替代判据网）。详见 `docs/0.4.3性能基线.md`。
- **路径图已按版本分卷**：0.4.0 / 0.4.1 / 0.4.2 各一卷（[`路径图-0.4.0.md`](docs/路径图-0.4.0.md) ·
  [`路径图-0.4.1.md`](docs/路径图-0.4.1.md) · [`路径图-0.4.2.md`](docs/路径图-0.4.2.md)），总索引
  [`路径图-0.4.x.md`](docs/路径图-0.4.x.md)；0.4.3 新开一份，§ 编号另起。
- **0.5 另开规划**（在 0.4.3 之后：方向另议 —— 不在此处展开）。
- 规划与证据归档在 [`docs/路径图-0.4.x.md`](docs/路径图-0.4.x.md)（索引：0.4.0 / 0.4.1 / 0.4.2 三卷 + 0.4.3）、
  [`docs/路径图-平台与开放打包.md`](docs/路径图-平台与开放打包.md)、
  [`docs/设计决策.md`](docs/设计决策.md)（D1–D238）、[`docs/执行架构.md`](docs/执行架构.md)、
  [`docs/0.4.2闸门复验.md`](docs/0.4.2闸门复验.md) 与 [`CHANGELOG.md`](CHANGELOG.md)。
- **明确不做**（沿 0.4.1 / 0.4.2 口径）：单行 `如果`、异步语法与非阻塞 I/O 事件循环、运行时自举实现 / 默认硬切自举前端、通用 `.jsh→Rust` 转译器、多进程同时写同一内置数据库（只做只读并发 / 锁探测）、
  CFF2 可变字体 / 彩色字体 / hinting / 竖排、GPU / 自动微分图 / Transformer / 分布式训练、
  通用图像处理库、多语言包、WebSocket、PDF 中文、共享运行时。
- 0.4.x 如实保留的空白：真机 / 微信开发者工具 / UAC / 低端机帧率（`docs/打包手工清单.md` 标待真机）、
  训练法在字形数据集上低于规则法（报告如实写输）、字体 hinting 差距（对 GDI+ 约 4%）、
  JIT 引用槽未覆盖 Windows on ARM；不粉饰，留给人 / 后续版本判断。
- 每个阶段维持既有纪律：**可演示成果 + 测试护航 + git 提交**；
  新特性准入三关：**真实需求驱动 / 可度量验收 / 投入产出比**；
  **能用内建/标准库实现的，不碰语法**（语法面自 M36 冻结，0.4.1 四站后再次冻结）。

## 设计原则

1. **中文是母语**：关键字、标准库、报错都用中文；按中文语序与搭配取名，不照搬英文语序，
   但**不为中文而中文**（不造生僻词，不让语法产生歧义）。
2. **易用且可诊断**：健全语言能力，让编程者方便实现意图；出错给出错误码、行列、源码行、
   调用链与可操作的修法建议。
3. **标准库扎实、运行时零依赖**：文件/网络/正则/压缩/加密/图形/窗口/图像/字体/张量/训练都在标准库；
   纯逻辑模块用基石自己写；非 GUI 部分不欠第三方 crate。
4. **透明不吹牛**：技术栈、性能口径、未达标项与平台边界如实标注，走长期演进路线。

## 声明

本项目以 **MIT-0**（MIT No Attribution）许可证发布，全文见 [`LICENSE`](LICENSE)——
可自由使用、修改、分发、商用，**无需署名**。只期望这个语言（或者说这个工具）能有所用途，
毕竟做个中文的编程语言，是我一直以来的夙愿，但是一直受限于没有相关的技术能力，所以迟迟没有动手。
也有幸在这个时代可以使用大模型来帮助自己塑造自己期望的软件产品，所以我就试着去实现自己的想法了，
大家如果有什么建议也可以和我说，我的邮箱是 benxiaoniao@outlook.com
