# -*- coding: utf-8 -*-
"""执行器体检：**全部语料**在四个执行器上跑出来逐字节相同。

三个执行器 = 树遍历（语义基准）/ Python VM / **Rust VM**（R6 起）。
（第四个 C VM 在 **M287 退役**了 —— 它不随发行、慢 1~2 个数量级，理由与实测见
`docs/路径图-0.4.x.md` §1。退役前这里比四路，退役后是三路。）

为什么需要它（这是本项目第 1 条硬约束的日常闸门）：

- `tools/conformance.py` 比的是**前端产物**（tokens / ast / bytecode / diagnostics）
  —— 产物一样**不等于**跑起来一样。R5.1 抓到的「`BUILD_CLASS` 撞掉帧栈基址」
  就是**产物完全一致、VM 独自跑错**（`conformance.py check` 全程是绿的）。
- `tests/test_m63_scope_engines.py` 等判据也在对拍，但它们的语料是写死的一批；这个工具**扫全仓库**，
  连 `tests/error_cases/*.jsh` 也跑（**报错文本也是可观察行为** ——
  调用链丢失那个 bug 就只在报错文本里看得出来）。

判据：**树遍历的 (stdout, 报错文本) == 各 VM 的** —— **两段都比**。
树遍历是语义基准（默认执行器），它对了才算对。

⚠️ **「报错前的 stdout」也是一段**（R6.2 起）：以前只在没出错时比 stdout，
于是「`打印` 几行之后崩掉」这个形状比不出来 —— 而 Rust VM 的缺口 ③
（报错时一个字都不吐）恰恰只在那个形状下可见。**判据变了，才看得见东西。**

## 两个跨语言宿主（Rust VM / Node 宿主）的注意事项

### 🔴 Node 宿主已退役（0.3.7 M225–M226）

`oracle/node/` 那份**第四引擎**已删（16.5k 行镜像）。理由与证据见
`docs/路线图-0.3.x.md` §十五：它是每个新特性都要重写一遍的镜像实现，
而语言语义从不由 JS 定义，却消耗了不成比例的维护带宽。

**删掉之后「能力一格不少」靠三道闸门**（§16.2）：`test_m51` 全宽对账 /
`conformance` 语料逐字不变 / M227 逐模块功能回填。

⚠️ **node 这个程序仍然要留着**：17 个判据文件拿它跑 **wasm 引擎**
（浏览器替身，`node 探针.js wasm/jishi-wasm.js x.wasm`），
与语言语义无关。**别看到 node 就删。**

### Rust VM

1. 它是**独立进程**（`rust/target/release/jishi-rs`），吃的是**字节码 JSON** ——
   正好接上 R5 的产物：`JISHI_FRONTEND=rust` 编出 JSON → 交给它跑，
   **全程不经过 Python 对象**。这是 R6/R8 要的那条链。
2. ✅ **它的「报错渲染」从 R6.3 起与 Python 的 `render()` 同形**（源码行 /
   `^` 下划线 / 调用链都有）—— 宿主**按 `filename` 在出错那一刻读一次源文件**
   就有了，不必把整份源码塞进字节码。所以本工具**两段都比**（stdout + 报错渲染），
   和另外三个执行器一视同仁。

用法：
    python tools/check_engines.py            # 全量（含 Rust VM，有就自动带上）
    python tools/check_engines.py -v         # 每个语料都报一行
    python tools/check_engines.py --frontend rust   # 换前端编（默认 python）
    python tools/check_engines.py --no-rust-vm      # 明确不要 Rust VM
"""

from __future__ import annotations

import argparse
import glob
import io
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from oracle.jishi import tokenizer as T                                  # noqa: E402
from oracle.jishi.compiler import compile_source, compile_to_json        # noqa: E402
from oracle.jishi.errors import JishiError                               # noqa: E402
from oracle.jishi.interpreter import run_source as run_tree              # noqa: E402
from oracle.jishi.vm import VM                                           # noqa: E402

#: 语料来源（与 `conformance.py` 的 `CORPUS_SOURCES` 同源，但**含 error_cases**）
SOURCES = (
    "tests/cases/*.jsh",
    "tests/error_cases/*.jsh",
    "tests/frontend_cases/*.jsh",
    "examples/**/*.jsh",
    "oracle/jishi/stdlib-jishi/*.jsh",
)

#: **豁免**：这些语料**本来就允许**三个执行器不一致，每条都要能复核。
#: （照本项目的规矩：豁免必须能复核 —— 说得出「为什么它不一样是对的」。）
EXEMPT: dict[str, str] = {
    "tests/frontend_cases/01_超范围整数.jsh":
        "故意的：Python 两个执行器是任意精度（超范围整数照样算），"
        "Rust VM 是 64 位会报错。见 conformance.py 里 `frontend` 类别的说明"
        "（这类语料**只给前端看**，不参与运行期对拍）。"
        "📌 M287 之前理由是「Python 任意精度 / C VM 64 位」，C VM 退了之后"
        "这条差异**仍然存在**（换成了 Rust VM），所以豁免照留、理由改写。",
    "examples/projects/排序跑分/排序.jsh":
        "只因为**打印墙上时间**（毫秒）—— 三次跑天然不同，是噪声不是语义差异。"
        "📌 2026-11-02 复核时这条还踩着一个缺口：它用 `时间.计时()`，而那个函数在"
        "Node / Rust 上**根本不存在**，两边跑它直接报「模块「时间」里没有「计时」」"
        "—— 当时这条豁免把缺口盖住了。M165d 补上宿主对象模型后，两个宿主都能跑，"
        "现在**只剩时间数字这一条理由**（实测 Rust 上整张跑分表都能出来）。",
    "examples/tutorial/13_HTTP服务.jsh":
        "**服务端示例**（M158 教程）：`HTTP服务端.启动` 在 Node 宿主上明确不支持"
        "（同步 VM 没有事件循环可泵，见 D81），是有意的平台边界 —— 不是「算得不一样」。"
        "纯协议那一半由 `examples/tutorial/13_HTTP接口.jsh` 覆盖（四引擎逐字比），"
        "端到端由 `tests/test_m158_http_tutorial.py` 真起服务打 HTTP 验",
    "examples/projects/小网站/网站.jsh":
        "**服务端示例**：最后一行是 `HTTP服务端.启动(…)`，跑起来会一直监听、不退出 —— "
        "拿它当语料会把对拍挂死。它的行为由 `tests/cases/40_标准库_M122.jsh`（路由语义）"
        "与 `tests/test_m122_router.py`（示例能编译）覆盖；端到端由人跑 `jishi 网站.jsh` 验",
}


#: ⚠️ **跨语言宿主（Rust VM / Node 宿主）共用的已知缺口登记**，键是语料路径。
#:
#: 📌 **为什么合成一张**（R6.4）：R6.0 摸 Rust VM 的缺口、R6.4 把 Node 也拉进判据，
#: 两边剩下的**完全同构** —— 同一批语料、同一个原因（宿主手里没有 AST、没有
#: `local_hints`、单二进制里没有 Python）。**两张表迟早会漂**，而它们说的本是
#: 同一件事。以后哪个宿主先修好，这条登记会在**两边都对上之后**才报「过期」。
#:
#: 为什么逐个登记、而不是「凡是报错的语料都不比」：那样会把**将来新出现的问题**
#: 一起盖住。登记表的好处是**它会过期**：某个语料哪天好了，工具会说「登记过期」，
#: 逼着人来删一行（本项目的老规矩：**豁免必须能复核**）。
#: 📌 **现在只剩 3 条，而且全是「有意边界」** —— 宿主是单二进制、里面没有 Python，
#: 所以 `从 python 导入` 一律不支持。那不是缺口，是**设计**。
#: （`从 本地包` 在 M145 起**已经支持**了：编译期展开成函数调用，与基石库层
#:   同一套路 —— 这条边界现在只剩 python 那半边。）
HOST_KNOWN_GAPS: dict[str, str] = {
    "examples/03_调python生态.jsh":
        "**有意的边界**：这个示例演示「导入 Python 生态（pandas 等）」，"
        "而跨语言宿主明确不支持 `从 python` 导入 —— 单二进制里没有 Python。"
        "（📌 `从 本地包` 在 M145 起**已经支持**：编译期展开成函数调用，"
        "与基石库层同一套路 —— 这条边界只剩 python 那半边。）"
        "R 线的既定方向是「用宿主原生标准库替掉对 Python 生态的依赖」。",
    "examples/11_Python桥接演示.jsh":
        "同 03：演示的是 Python 桥接，跨语言宿主有意不支持。",
    # -- R6.3/R6.4：宿主报错渲染对齐之后剩下的三类（都记着「为什么」）---------
    # -- M136：`测试` 模块的 Node 缺口**已补齐**，这两条登记毕业了 ----------
    #    以前这里记着 `examples/测试示例/求和_test.jsh` 与 `故意失败_test.jsh`，
    #    理由是「Node 宿主的内建拿不到 VM 句柄，`测试.用例` 调不了用户函数」。
    #    M136 给 Node 补了整个 `测试` 模块（走 `R.callValue`），两条登记如约
    #    **报「登记过期」** 逼着来删 —— 这就是「登记必须能过期」的意义。
    #    📌 现在这四个引擎在 `examples/测试示例/` 上也逐字一致了。
    "tests/error_cases/13_从python导入.jsh":
        "**有意的边界**（同 03 / 11）：这个语料考的正是 `从 python 导入`，"
        "而跨语言宿主明确不支持 —— 单二进制里没有 Python。"
        "它报的是「宿主不支持…」，这句本身是**给用户看的正确信息**。"
        "📌 M145 把 `本地包` 那半边收了（编译期展开），所以宿主那句话现在只提 python。",
}

# ✅ **R6.6 把上面 5 条全收掉了**（用户拍板：动字节码格式）——
#   * 4 条「`^` 落在哪一列」：宿主现在用**方法值携带的位置**（取属性时记下的
#     `X.方法` 那一处），与 Python 的 `_BoundMethod.__call__` 同源；
#   * 1 条 `local_hints`：字节码升到 **v3**，`Code` 多一个 `local_hints` 字段。
# 它们被这条登记机制**报出来**（「登记过期」）→ 按规矩删掉。
# 这就是「登记必须能过期」的意义：修好了不会静悄悄留着，它会逼着人来删。

# ⚠️ `examples/12_异常处理.jsh` 原来在这里登记过（缺口②③），**R6.2 已修好**
# 并被这条登记机制**报出来**（"登记过期"）→ 按规矩删掉那一行。
# 这就是「登记必须能过期」的意义：修好了不会静悄悄留着，它会逼着人来删。


def _registered(rel: str) -> bool:
    return rel in HOST_KNOWN_GAPS


def _is_exempt(rel: str) -> bool:
    """只有**显式列在 `EXEMPT` 里**的语料才豁免。

    🔴 以前这里还有一条**按文件名**的后门：路径含「跑分 / 基准」或文件名含
    「bench」就自动豁免 —— **不需要任何理由**，等于给「新建一个 `xxx基准.jsh`
    就不参与对拍」开了张空白通行证，与项目「豁免必须显式、可复核」的规矩相悖。

    拆之前核实过：**没有一条语料只靠它被豁免**（唯一命中的「排序跑分」本来就在
    `EXEMPT` 里写着理由），所以拆掉不会多出任何一条不一致。
    """
    return rel in EXEMPT


def _rust_exe() -> Path:
    """Rust 宿主二进制（按平台取名 —— 与 `tests/conftest.py::rust_exe_path` 一致）。"""
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


@contextmanager
def _in_dir(d: Path):
    """临时把进程 cwd 切到 `d`（给**进程内**的 Python 三个执行器用）。

    ⚠️ 教程类语料会在 cwd 里读写真实文件（`账本.csv` / `成绩.csv` / `x.txt`）——
    不隔离就会在**仓库根**留产物（打断一次就污染下一轮）。切之前存、出来还原。
    """
    old = os.getcwd()
    os.chdir(str(d))
    try:
        yield
    finally:
        os.chdir(old)


def _run_rust_vm(src: str, rel: str, cwd: "Path | None" = None) -> tuple[str, str]:
    """Rust VM 跑一遍 → `(stdout, 报错文本)`。

    ⚠️ 编译用**当前前端**（`compile_to_json`），所以 `--frontend rust` 时
    这条链是全程原生的：Rust 前端产字节码 JSON → Rust VM 消费。

    ⚠️ `cwd` 是**该语料的私有运行目录**：宿主按 `filename`（= `rel`）现读源文件
    渲染报错，所以私有目录里必须**按同名相对路径**放着源文件（调用方负责复制）。
    """
    body = compile_to_json(src, rel)
    tmp = Path(tempfile.gettempdir()) / f"_check_engines_{os.getpid()}.json"
    tmp.write_text(body, encoding="utf-8")
    r = subprocess.run([str(_rust_exe()), "--load-bytecode", str(tmp)],
                       capture_output=True, input=b"",
                       cwd=str(cwd) if cwd else None)
    return (r.stdout.decode("utf-8", errors="replace"),
            _剥掉提示(r.stderr.decode("utf-8", errors="replace")))


def _node_exe() -> "str | None":
    """⚠️ M225：Node 宿主已退役，这个函数**只给 wasm 探针判据**用（要 node 当无头运行器）。

    `oracle/node/` 那份第四引擎已删（0.3.7 M226）；node 这个**程序**仍要留着 ——
    17 个判据文件用它跑 wasm 引擎（浏览器替身），与语言语义无关。
    """
    return shutil.which("node")


#: 那条**按进程只打一次**的提示（「模块名遮蔽内建」）。
#:
#: 🔴 **为什么要剥掉它**（M128，2026-10-23）：
#:    这条提示由 `runtime._warned_shadow` **按进程去重** —— 一个进程里说过就不再重复。
#:    树遍历是**同进程**连着跑上百条语料 ⇒ 只有「第一条 `导入 文本` 的语料」会打；
#:    独立进程的执行器（当时的 C VM / Rust VM）是**一条语料一个子进程** ⇒ 每条都打。
#:    ⇒ 对拍必然有一条（或每条）对不上，**豁免到哪条就冒下一条** —— 打地鼠。
#:
#:    试过「每条语料前清那个集合」，结果**从 1 条红涨到 17 条**：清了之后树遍历也每条都打，
#:    但子进程执行器那边并不是（它自己也有别的判断），反而更不等价。
#:
#:    ⇒ 结论：**这条提示的「打几次」本身就是进程模型的副产物，不是语言语义**。
#:    对拍该比的是「程序算出了什么、怎么失败的」，不是「进程内的去重计数器走到哪了」。
#:    所以两边都先剥掉它，再比。
#:    ⚠️ 剥离**只针对这一条固定文案**，不做泛化（泛化会把真差异也吃掉）。
_SHADOW_HINT = "既是标准库模块名，又是内建函数名"


def _剥掉提示(text: str) -> str:
    """删掉「模块名遮蔽内建」那整行（它按进程去重，对拍口径对不齐）。"""
    if not text or _SHADOW_HINT not in text:
        return text
    return "".join(
        行 for 行 in text.splitlines(keepends=True) if _SHADOW_HINT not in 行)


def _run(fn, lines: "list[str] | None" = None) -> tuple[str, str]:
    """跑一次 → `(stdout, 报错文本)`。

    ⚠️ **报错前的 stdout 也要留着**（R6.2 改）：以前这里是「出错就只返回报错
    文本、把 buf 丢掉」，于是「`打印` 几行之后崩掉」这个形状**根本比不出来**
    —— 而 Rust VM 的缺口 ③（报错时一个字都不吐）恰恰只在那种形状下可见。
    **判据变了，能看见的东西才跟着变。**

    ⚠️ **报错文本按「用户看到的样子」渲染**（R6.3 改）：先 `with_source(源码行)`
    再 `render()`，即 CLI 上那块带源码行与 `^` 的方框。以前这里只有 `str(e)`
    （没有源码行），于是**宿主的报错渲染根本没法比** —— 只能单独数个数。
    **要比，就拿用户真正看到的那一份来比。**
    """
    # 🔴 **stdout 和 stderr 都要捕**（M128 落地，2026-10-23）：
    #    原来只 `redirect_stdout` —— **走 stderr 的东西全漏了**，于是对拍只比了一半。
    #    判据：**「用户看到什么」是两条流加起来**。
    #    ⚠️ 改这一行的代价：立刻冒出几个**既有**的执行器分叉（以前被漏测盖住）。
    #    那些不是工具的问题 —— 是执行器真的不一致，该一个个修（M128 就是干这个的）。
    # ⚠️ **这里曾经试过「每条语料前清 `runtime._warned_shadow`」——回退了**（M128）：
    #    清了之后对拍的**不一致从 1 条涨到 17 条**：原因是那条集合是「这条提示只打一次」的
    #    **进程级**去重，清了就等于**每条语料都重新打**，而独立进程的执行器保持原样 ⇒
    #    两边对不上。**同进程对拍天生与子进程不等价**，这不是执行器的问题。

    # 🔴 **但「为什么要清」这件事本身是真的**（下面保留原因，等有更好的隔离手段再谈）：
    #    `runtime._warned_shadow` 是「这条提示已经打过就别再打」的去重集合，**模块级全局**。
    #    树遍历是**同进程**跑所有语料 ⇒ 前面某条语料打过「`文本` 遮蔽内建」之后，
    #    `25_异常与导入.jsh` 就**不打了**；而独立进程的执行器（今天的 Rust VM）每条都干净。
    #    ⇒ 对拍会报「多一行」—— **不是执行器分叉，是这条工具没隔离状态**。
    #    📌 判据：**同进程跑一百条语料，就要有一百次「干净的初始化」**；
    #       任何模块级可变状态都是对拍的敌人。
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            fn()
        return out_buf.getvalue(), _剥掉提示(err_buf.getvalue())
    except BaseException as e:                                     # noqa: BLE001
        if isinstance(e, JishiError):
            if lines is not None:
                e.with_source(list(lines))
            return out_buf.getvalue(), _剥掉提示(err_buf.getvalue() + e.render())
        return out_buf.getvalue(), _剥掉提示(
            err_buf.getvalue() + f"「{type(e).__name__}」{e}")


def _是包自带测试(路径: str) -> bool:
    """`examples/packages/<包名>/<包名>_test.jsh` —— **包自带的测试，不算语料**。

    🔴 为什么单独排掉（2026-10-27，M144 的 `图片格式转换` 包第一次把它撞出来）：

    1. 它要**先 `jishi 安装` 那个包**才有意义 —— 语料是「拿来就能跑」的，
       依赖环境的文件放进来，换台机器就红一片；
    2. 它用 `导入 <包> 从 本地包`，而**宿主（Rust / Node）按设计不支持这条路**
       （单二进制里没有 Python），本来就不是「语义分叉」。

    跑它们的正确方式是 `jishi 测试 examples/packages/<包名>`（见包的 README），
    **不是**进全语料对拍。这条规则只排这一个形状，不会盖住别的问题。
    """
    parts = Path(路径).parts
    return (len(parts) >= 2 and parts[-3] == "packages"
            and parts[-2] == Path(路径).parent.name
            and Path(路径).name == f"{Path(路径).parent.name}_test.jsh")


def _corpora() -> list[str]:
    out: list[str] = []
    for pat in SOURCES:
        out += sorted(glob.glob(str(ROOT / pat), recursive=True))
    # ⚠️ `examples/desktop/` 不是语料（M173）：那里的程序会开窗口并阻塞到
    #    **人把窗口关掉**，自动跑就是永久卡住。判据在 `test_m173_window.py`。
    return [p for p in out
            if not _是包自带测试(p)
            and "examples/desktop/" not in Path(p).relative_to(ROOT).as_posix()]


# ---------------------------------------------------------------------------
# M346：**逐条语料**的执行拆成独立函数 + 主流程用进程池并发
# ---------------------------------------------------------------------------
#
# 为什么：这一工具 221 条语料全跑一次原来 ~70 秒（其中 Python 树遍历 + Python VM
# 是 CPU 活，受 GIL 限制；Rust VM 每条都要起一次子进程）。`tools/对拍.jsh` 早就
# 按「分块 + 多子进程」并行跑出同样的结论 —— 基准这边跟上：把每条语料交给工作
# 进程池（`ProcessPoolExecutor`），**每条各起各的私有 cwd**，主进程按语料原顺序
# 汇总。结论 / 输出 / 顺序 / 退出码逐字节不变（`--路数 1` 可退回旧串行口径）。

def _跑一条语料(任务: dict) -> dict:
    """在一个工作进程里跑**一条**语料的三执行器 + 逐字比 → 结构化结果。

    口径与串行版逐行一致：每个执行器一个私有子目录、源文件按相对路径复制进去、
    `_run` 捕获 stdout+报错渲染、`_剥掉提示`、登记豁免（`HOST_KNOWN_GAPS`）。
    """
    path = 任务["path"]
    rel = 任务["rel"]
    use_rust_vm = bool(任务["use_rust_vm"])
    run_root = Path(任务["run_root"])
    # ⚠️ 与 `main()` 同口径：stdin 钉成空（有示例会 `输入()`，不钉会挂住）
    sys.stdin = io.StringIO("")
    src = Path(path).read_text(encoding="utf-8")
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # ⚠️ **每个语料一个私有 cwd**（与串行版同法）：教程类语料会在 cwd 里读写真实
    #    文件（`账本.csv` / `成绩.csv` / `x.txt`）；源文件**按同名相对路径**复制进
    #    私有目录，报错渲染里的文件名（`rel`）不变，文件 I/O 互相隔离。
    run_dir = run_root / rel.replace("/", "__")

    def _备(名: str) -> "Path":
        # 🔴 **每个执行器一个子目录**（M274）：语料自己读写文件时（`账本.csv`、
        #    数据库的 `账目.db`）后一个会看到前一个留下的东西 ⇒ 各跑各的。
        d = run_dir / 名
        d.mkdir(parents=True, exist_ok=True)
        dst = d / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        return d

    _树 = _备("树遍历")
    _VM = _备("PythonVM")
    _R = _备("RustVM")
    with _in_dir(_树):
        tree_out, tree_err = _run(lambda: run_tree(src, rel), lines)
    with _in_dir(_VM):
        vm_out, vm_err = _run(lambda: VM(compile_source(src, rel), rel).run(), lines)
    # 两段都比：**报错前的输出**与**报错文本**都是可观察行为
    ok = (tree_out, tree_err) == (vm_out, vm_err)
    registered = False
    rust_bad = None
    render_gap = False
    if use_rust_vm:
        # ⚠️ `compile_to_json` 对**编译不过**的语料会抛（`error_cases` 里一堆）
        #    —— 那种语料根本没字节码，Rust VM 无从跑起，直接跳过（不是不一致）。
        try:
            with _in_dir(_R):
                r_out, r_err = _run_rust_vm(src, rel, _R)
        except Exception:                                      # noqa: BLE001
            r_out = r_err = None
        if r_out is not None:
            # R6.3 起**两段都比**：stdout 与**报错渲染**（宿主自己渲染的那份）。
            if r_out != tree_out or (tree_err and r_err.rstrip("\n") != tree_err):
                if _registered(rel):
                    # 命中登记：**不是失败**（原因写在 `HOST_KNOWN_GAPS` 里）。
                    registered = True
                else:
                    rust_bad = (rel, tree_out, r_out, tree_err, r_err)
                    ok = False
            if tree_err and r_err.strip() and r_err.rstrip("\n") != tree_err:
                render_gap = True
    return {
        "rel": rel,
        "ok": ok,
        "registered": registered,
        "rust_bad": rust_bad,
        "render_gap": render_gap,
        "bad": (rel, tree_out, tree_err, vm_out, vm_err) if not ok else None,
    }


def _路数默认() -> int:
    """默认并发工作进程数：**4 路**（有界、做诊断工具别一上来把 16 线程吃满；
    这也是 `test_m326` 墙钟判据「基石版不慢于 Python 版」的口径 —— 对拍.jsh 默认
    min(CPU,12) 块，基准这边 4 路起就 ≤ 它；要更快 `--路数 8` / `12`）。
    """
    return max(1, min(4, os.cpu_count() or 4))


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="四执行器全语料体检")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="每个语料都打印一行")
    ap.add_argument("--frontend", choices=["python", "rust"], default="python",
                    help="用哪个前端编译（默认 python）")
    ap.add_argument("--no-rust-vm", action="store_true",
                    help="不把 Rust VM（独立二进制）算作第三个执行器")
    ap.add_argument("--路数", type=int, default=0,
                    help="并发工作进程数（M346；默认 4 路；1 = 旧串行口径）")
    args = ap.parse_args(argv)

    # 🔴 M225：**Node 宿主已退役**（0.3.7）。这里不再有 `--no-node` ——
    # 也没有「Node 分支」了。node 这个**程序**仍在用：17 个判据拿它跑 wasm
    # 引擎（浏览器替身），那与语言语义无关，`_node_exe()` 留着给它们。
    use_rust_vm = not args.no_rust_vm
    if use_rust_vm and not _rust_exe().exists():
        print(f"（注：{_rust_exe().name} 不存在，本次只比三个执行器；"
              f"要带上它先 `cd rust && cargo build --release`）")
        use_rust_vm = False
    if args.frontend == "rust" and not T.rust_available():
        print("❌ 设了 --frontend rust，但扩展没构建（跑 python core/build.py）",
              file=sys.stderr)
        return 2
    os.environ[T.FRONTEND_ENV] = args.frontend

    # ⚠️ 钉死 stdin：有示例会 `输入()`，不钉就会挂在终端上读输入
    sys.stdin = io.StringIO("")

    files = _corpora()
    #: 各语料的私有运行目录根（跑完全清）—— 文件名带 pid：本工具也被 pytest 调用，
    #: pytest-xdist 并行时多个 worker 同时跑，固定名会互相覆盖。
    run_root = Path(tempfile.gettempdir()) / f"{os.getpid()}_check_engines_cwd"
    shutil.rmtree(run_root, ignore_errors=True)
    bad: list[tuple] = []
    exempted: list[str] = []
    rust_stdout_bad: list[tuple] = []
    rust_render_gap = 0                     # 报错渲染不一致的次数（已登记的缺口）
    #: 命中登记：语料 → 还差哪个宿主没对齐（登记「过期」要两边都好了才算）
    registered: dict[str, set[str]] = {}

    # ---------------- M346：分流 + 进程池并发（按原语料顺序汇总） ----------------
    # 先把豁免分流（廉价），其余做成任务；跑完按**原语料顺序**汇总 ——
    # stdout / 摘要 / 失败清单 / 退出码与旧串行版逐字节相同。
    tasks: list[dict] = []
    for path in files:
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if _is_exempt(rel):
            exempted.append(rel)
            continue
        tasks.append({"path": path, "rel": rel, "use_rust_vm": use_rust_vm,
                      "run_root": str(run_root)})

    def _收一条(res: dict) -> None:
        nonlocal rust_render_gap
        rel = res["rel"]
        if res["registered"]:
            registered.setdefault(rel, set()).add("Rust VM")
        if res["rust_bad"] is not None:
            rust_stdout_bad.append(res["rust_bad"])
        if res["render_gap"]:
            rust_render_gap += 1
        if not res["ok"] and not any(b[0] == rel for b in bad):
            bad.append(res["bad"])
        if args.verbose:
            print(("✅ " if res["ok"] else "❌ ") + rel)

    路数 = args.路数 if args.路数 and args.路数 > 0 else _路数默认()
    if 路数 > 1 and len(tasks) > 1:
        # 子进程继承父进程的 os.environ（前端开关 `JISHI_FRONTEND` 等都在里面）。
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=路数) as 池:
            for res in 池.map(_跑一条语料, tasks, chunksize=1):
                _收一条(res)
    else:
        for t in tasks:
            _收一条(_跑一条语料(t))

    total = len(files)
    also = []
    if use_rust_vm:
        also.append("Rust VM")
    print(f"\n语料 {total} 个 · 对拍 {total - len(exempted)} 个 · "
          f"豁免 {len(exempted)} 个 · **不一致 {len(bad)} 个**"
          f"（前端：{args.frontend}"
          f"{('，含 ' + ' / '.join(also)) if also else ''}）")
    if use_rust_vm:
        print(f"  · Rust VM 不一致（stdout 或报错渲染）：**{len(rust_stdout_bad)}** 个")
        print(f"  · Rust VM **报错渲染**不一致：{rust_render_gap} 个"
              f"（R6.3 前这一项是「已登记的缺口」，现在是**真判据**）")
    if use_rust_vm:
        print(f"  · 命中「宿主已知缺口」登记：**{len(registered)}** 个"
              f"（共登记 {len(HOST_KNOWN_GAPS)} 条）")
        for rel, missing in list(registered.items())[:6]:
            print(f"      · {rel} —— {HOST_KNOWN_GAPS[rel]}")
        if len(registered) > 6:
            print(f"      · …另 {len(registered) - 6} 个")
        stale = [r for r in HOST_KNOWN_GAPS if r not in registered]
        if stale:
            print("  ⚠️ **登记过期**（所有宿主都对齐了，去 `HOST_KNOWN_GAPS` 里删掉）：")
            for rel in stale:
                print(f"      · {rel}")
    for rel, *outs in bad[:8]:
        print(f"\n❌ {rel}")
        for nm, o in zip(("树遍历.stdout", "树遍历.报错", "PythonVM.stdout",
                          "PythonVM.报错"), outs):
            print(f"   {nm}: {o[:220]!r}")
    for item in rust_stdout_bad[:4]:
        rel, a, b = item[0], item[1], item[2]
        print(f"\n❌ Rust VM：{rel}\n   stdout 树遍历: {a[:160]!r}"
              f"\n   stdout Rust: {b[:160]!r}")
        if len(item) > 4:
            print(f"   报错 树遍历: {item[3][:240]!r}\n   报错 Rust: {item[4][:240]!r}")
    if exempted and args.verbose:
        print("\n（豁免）")
        for rel in exempted:
            # 只可能来自 `EXEMPT`（按文件名的后门已拆）⇒ 理由一定存在
            print(f"   · {rel} —— {EXEMPT[rel]}")
    # 清理本轮所有语料的私有运行目录（失败也不留垃圾）—— 「仓库根不留产物」的落点
    shutil.rmtree(run_root, ignore_errors=True)
    # 登记过期也当失败：留着它就等于给将来的问题留了张通行证
    stale = [r for r in HOST_KNOWN_GAPS if r not in registered] if use_rust_vm else []
    if stale:
        return 1
    return 1 if (bad or rust_stdout_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
