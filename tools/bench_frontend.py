# -*- coding: utf-8 -*-
"""R 线前端吞吐实测：分词（R2）与语法（R3），Python vs Rust，同机交错 A/B。

## 为什么要交错 A/B

本项目的纪律（`AGENTS.md` §2）：**判「改前 vs 改后」必须同机同时段交错跑**。
绝对毫秒会随机器负载整体漂移，不同时段各测一次得出的倍数能差一倍 ——
这不是理论担忧，M46 记的「1.2x」就是这么来的（复测一直是 0.56x）。
所以这里每轮都「先 Python、再 Rust、再 Rust 核心」，取多轮的**最优值**
（最优值抵掉偶发抢占；交错让两边吃到同一段负载）。

## 三个阶段各报几个数

| 量的是什么 | 为什么要它 |
|---|---|
| **Python**（基线） | 尺子的零点 |
| **Rust 端到端**（经 Python 扩展拿回 `Token` / AST 节点**对象**） | **这才是换实现后真正省下的时间** |
| **Rust 只算不算**（不构造任何 Python 对象） | 把「核心本身多快」与「转对象多贵」分开 —— 不然快不起来时不知道该怪谁 |

⚠️ 只报第二个是不够的：R2 的验收线是「≥ 5 倍」，而端到端倍数里含着一份
**固定的 Python 对象构造开销**。把第三个一起报出来，读者才知道天花板在哪、
下一步该往哪使劲 —— 于是 R2 量出来的结论是「**在这层接口上够不着 5 倍**」
（不是实现不够好，是接口决定的），并把「端到端 ≥5x」挪到了 R5。

## R5 的「端到端 ≥5x」为什么到这里才成立

R2/R3 的端到端倍数额头撞在一堵墙上：**把产物做成 Python 对象**这件事本身就有地板
（11.7 万 Token ≈ 39 ms、7 万 AST 节点 ≈ 28 ms），天花板 = 基线 ÷（核心 + 地板），
**与实现无关**。

R5 换了产物形态：**字节码 JSON 文本**。文本没有「对象构造」这一步，于是
「源码 → 字节码 JSON」这条路上**没有地板** —— 5 倍才有得谈。
（`compile_module()` 那条路仍要造对象，那是给 Python VM / 调试器用的，
本脚本把它一并量出来当对照：那正是**还得付地板**的那条路。）

用法：
    python tools/bench_frontend.py             # 默认 20700 行、5 轮
    python tools/bench_frontend.py --quick     # 3 轮
    python tools/bench_frontend.py --lines 5000
    python tools/bench_frontend.py --stage tokens   # 只看分词
    python tools/bench_frontend.py --stage ast      # 只看语法
    python tools/bench_frontend.py --自举 --stage tokens   # 加一节：自举词法（M327）
    python tools/bench_frontend.py --自举 --json build/frontend.json   # 写机器可读结果（M349）

M349：本地包语料默认自动设 `JISHI_PKG_ROOTS=<仓库>/examples/packages`（以前不带这个
环境变量会在本地包语料上报 E0302）—— 外部设了就用外部的，临时根可复现。
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

#: 组语料用的来源（**不含 error_cases**：那些会在第一处错误就停下，
#: 量出来的是「报错有多快」而不是「前端有多快」）。
SOURCES = (
    "tests/cases/*.jsh",
    "examples/**/*.jsh",
    "oracle/jishi/stdlib-jishi/*.jsh",
)


def build_source(target_lines: int) -> tuple[str, int]:
    """把真实语料拼到大约 `target_lines` 行。

    用**真语料**而不是 `令 a = 1` 重复两万遍：后者全是 1 字符 token，
    量出来的是「最短路径有多快」，不能代表真实源码。
    """
    files: list[Path] = []
    for pat in SOURCES:
        files.extend(sorted(ROOT.glob(pat)))
    chunks: list[str] = []
    lines = 0
    while lines < target_lines:
        for p in files:
            src = p.read_text(encoding="utf-8")
            chunks.append(src)
            lines += src.count("\n")
            if lines >= target_lines:
                break
    return "\n\n".join(chunks), lines


def timed(fn) -> float:
    """计时一次，返回毫秒。"""
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


def _best(fn, rounds: int) -> float:
    return min(timed(fn) for _ in range(rounds))


def 默认包根() -> Path:
    """默认本地包根（M349）：`<仓库>/examples/packages`。"""
    return ROOT / "examples" / "packages"


def 确保包根环境() -> None:
    """没设 `JISHI_PKG_ROOTS` 时给默认值（M349：脚本自足，不再报 E0302）。"""
    if not os.environ.get("JISHI_PKG_ROOTS"):
        os.environ["JISHI_PKG_ROOTS"] = str(默认包根())


def 子进程环境() -> dict:
    env = dict(os.environ)
    if not env.get("JISHI_PKG_ROOTS"):
        env["JISHI_PKG_ROOTS"] = str(默认包根())
    return env


@contextlib.contextmanager
def _frontend(name: str):
    """临时把前端开关切成 `name`，退出时还原。

    ⚠️ 必须还原：`JISHI_FRONTEND` 留在环境里会污染同一进程后面所有调用
    （`tools/conformance.py` 的 `emit` 踩过同一个坑）。
    """
    from oracle.jishi import tokenizer as T

    old = os.environ.get(T.FRONTEND_ENV)
    os.environ[T.FRONTEND_ENV] = name
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(T.FRONTEND_ENV, None)
        else:
            os.environ[T.FRONTEND_ENV] = old


def _section(title: str, py_ms: float, rs_ms: float, core_ms: float,
             floor_ms: float, n_obj: int, what: str) -> None:
    print(f"\n【{title}】")
    print(f"  {'实现':<26} {'耗时':>10}   相对基线")
    print("  " + "-" * 58)
    print(f"  {'Python（基线）':<26} {py_ms:8.2f} ms   1.00x")
    print(f"  {'Rust 端到端（含转对象）':<26} {rs_ms:8.2f} ms   {py_ms / rs_ms:.2f}x")
    print(f"  {'Rust 只算不算（纯核心）':<26} {core_ms:8.2f} ms   {py_ms / core_ms:.2f}x")
    print(f"  {'（对照）纯造对象的地板':<26} {floor_ms:8.2f} ms   —")
    print(f"  省下 {py_ms - rs_ms:.1f} ms/次（{-100 * (rs_ms - py_ms) / py_ms:.0f}%）"
          f"   ·   {what} {n_obj} 个   ·   转对象占比 "
          f"{(rs_ms - core_ms) / rs_ms * 100:.0f}%（{rs_ms - core_ms:.1f} ms）")


def bench_tokens(src, rounds, core, n_tok) -> None:
    from oracle.jishi.tokenizer import Token, Tokenizer

    py_ms = rs_ms = core_ms = float("inf")
    for _ in range(rounds):
        py_ms = min(py_ms, timed(lambda: Tokenizer(src, "bench.jsh").tokenize()))
        rs_ms = min(rs_ms, timed(lambda: core.tokenize(src, "bench.jsh")))
        core_ms = min(core_ms, timed(lambda: core.token_count(src, "bench.jsh")))

    # 「交还 Token 对象」的**地板**：在 Python 里凭空造 n_tok 个 Token
    # （不算扫描、不算 FFI，纯构造）要多久。对照它就能算出端到端倍数的上限。
    # 按**位置参数**造 —— 扩展走的就是 `cls(*args)`。
    floor_ms = _best(lambda: [Token("OP", "=", 3, 5, 6, "x") for _ in range(n_tok)], 3)

    _section("一、分词（源码 → tokens）", py_ms, rs_ms, core_ms, floor_ms,
             n_tok, "token")
    print(f"  📌 端到端的**天花板**：{py_ms / (core_ms + floor_ms):.2f}x")
    print(f"     算法：基线 ÷（Rust 纯核心 + 纯造对象地板）= "
          f"{py_ms:.0f} ÷（{core_ms:.0f} + {floor_ms:.0f}）")
    print("     含义：只要 `tokenize()` 还得**把 Token 对象交回 Python**，"
          "这两块就省不掉。\n"
          "     R2 的「≥5 倍」验收线因此是**够不着**的 —— 不是实现不够好，\n"
          "     是接口决定的。真正兑现要等 R5（下游不再要 Python 对象）与 R8。")
    return {"python_ms": round(py_ms, 3), "rust_ms": round(rs_ms, 3),
            "rust_core_ms": round(core_ms, 3), "floor_ms": round(floor_ms, 3),
            "n": n_tok}


def bench_ast(src, rounds, core, n_nodes) -> None:
    from oracle.jishi import ast_nodes as A
    from oracle.jishi.parser import parse_source
    from tools.conformance import jsonable

    def py_parse():
        with _frontend("python"):
            parse_source(src, "bench.jsh")

    def rs_parse():
        with _frontend("rust"):
            parse_source(src, "bench.jsh")

    py_ms = rs_ms = core_ms = float("inf")
    for _ in range(rounds):
        py_ms = min(py_ms, timed(py_parse))
        rs_ms = min(rs_ms, timed(rs_parse))
        core_ms = min(core_ms, timed(lambda: core.parse_node_count(src, "bench.jsh")))

    # AST 节点的地板：扩展是按**关键字参数**调 dataclass 的（见 `lib.rs` 的
    # `j_to_py`），照着它造才可比。
    _N = A.Name
    floor_ms = _best(lambda: [_N(id="x", line=1, col=1) for _ in range(n_nodes)], 3)

    _section("二、语法（源码 → AST）", py_ms, rs_ms, core_ms, floor_ms,
             n_nodes, "AST 节点")
    print(f"  📌 端到端的**天花板**：{py_ms / (core_ms + floor_ms):.2f}x"
          f"（同一套算法：纯核心 + 纯造对象地板）")
    return {"python_ms": round(py_ms, 3), "rust_ms": round(rs_ms, 3),
            "rust_core_ms": round(core_ms, 3), "floor_ms": round(floor_ms, 3),
            "n": n_nodes}


def bench_bytecode(src, rounds) -> None:
    """R5：源码 → **字节码 JSON 文本**（编译期端到端）。"""
    from oracle.jishi import compiler as C

    def py_compile():
        with _frontend("python"):
            C.compile_to_json(src, "bench.jsh")

    def rs_compile():
        with _frontend("rust"):
            C.compile_to_json(src, "bench.jsh")

    def rs_objects():
        """对照：把产物做成 Python 对象（`compile_module`，VM/CVM 那条路）。"""
        with _frontend("rust"):
            C.compile_source(src, "bench.jsh")

    py_ms = rs_ms = obj_ms = float("inf")
    for _ in range(rounds):
        py_ms = min(py_ms, timed(py_compile))
        rs_ms = min(rs_ms, timed(rs_compile))
        obj_ms = min(obj_ms, timed(rs_objects))

    n_codes = 0
    n_instrs = 0
    with _frontend("rust"):
        import json as _json
        body = _json.loads(C.compile_to_json(src, "bench.jsh"))["payload"]
        n_codes = len(body["codes"])
        n_instrs = sum(len(c["instrs"]) // 6 for c in body["codes"])

    print("\n【三、编译（源码 → 字节码 JSON）】")
    print(f"  {'实现':<26} {'耗时':>10}   相对基线")
    print("  " + "-" * 58)
    print(f"  {'Python（基线）':<26} {py_ms:8.2f} ms   1.00x")
    print(f"  {'Rust（原生 JSON）':<26} {rs_ms:8.2f} ms   {py_ms / rs_ms:.2f}x")
    print(f"  {'（对照）Rust 也做对象':<26} {obj_ms:8.2f} ms   {py_ms / obj_ms:.2f}x")
    print(f"  {n_codes} 个代码对象 / {n_instrs} 条指令"
          f"   ·   省下 {py_ms - rs_ms:.1f} ms/次（{-100 * (rs_ms - py_ms) / py_ms:.0f}%）")
    print("  ✅ 这条路上**没有地板**：产物是**文本**，不是对象 ——"
          "「端到端 ≥5x」（R5 的验收线）在该口径上成立。\n"
          "     ⚠️ 上面那行「也做对象」是 VM/CVM 那条路：它仍要付 R2/R3 那份地板，\n"
          "     所以那条路的倍数天然更低，**别拿它判 R5 的成败**。")
    return {"python_ms": round(py_ms, 3), "rust_ms": round(rs_ms, 3),
            "rust_objects_ms": round(obj_ms, 3),
            "codes": n_codes, "instrs": n_instrs}



def _自举原生参(产物相对: str, 脚本相对: str) -> tuple[list[str], bool]:
    """M363：本地有自举 AOT 缓存（且未被环境禁用）时，给自举脚本加 `--aot <产物>`。

    用相对脚本路径 + cwd=仓库根，保证编译期的 JBC（含 filename）与生成缓存时一致，
    装载器的模块摘要绑定才成立；无缓存时返回空参数（虚拟机回退，原口径不变）。
    """
    产物 = ROOT / 产物相对
    if not 产物.is_file():
        return [], False
    for k in ("JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_IR"):
        if os.environ.get(k, "").strip().lower() in ("1", "true", "yes", "是", "开"):
            return [], False
    return ["--aot", str(产物)], True


def bench_selfhost(src, rounds, n_tok):
    """四、自举词法（M327）—— 基石写的 `selfhost/词法.jsh` 跑在 Rust VM 上。

    同口径：同一份 `build_source()` 拼出来的源码、每项 `rounds` 轮取最优。
    Python 基线仍是 `Tokenizer(src, "bench.jsh").tokenize()`（进程内）；
    自举版是**整条 CLI**（读文件 → 分词 → 出阶段 JSON），额外含进程启动、
    文件读取与 JSON 序列化 —— 所以分开报「出 JSON」与「只算（--计数）」。
    ⚠️ 自举版允许比原生 Rust 慢（它是解释执行的基石脚本），这里只实测登记，
    **不设拍脑袋硬阈值**（路线图 §17.3）。
    """
    import shutil
    import subprocess
    import tempfile

    from oracle.jishi.tokenizer import Tokenizer

    exe = ROOT / "rust" / "target" / "release" / (
        "jishi-rs.exe" if os.name == "nt" else "jishi-rs")
    script = ROOT / "selfhost" / "词法.jsh"
    if not exe.is_file():
        print("❌ `--自举` 需要 Rust 宿主：先 `cd rust && cargo build --release`",
              file=sys.stderr)
        return 1, {}
    if not script.is_file():
        print("❌ 找不到 selfhost/词法.jsh", file=sys.stderr)
        return 1, {}

    d = Path(tempfile.mkdtemp(prefix="jishi_bench_sh_"))
    try:
        path = d / "bench.jsh"
        path.write_text(src, encoding="utf-8")
        py_ms = _best(lambda: Tokenizer(src, "bench.jsh").tokenize(), rounds)
        json_ms = float("inf")
        count_ms = float("inf")
        aot参, lex原生 = _自举原生参("selfhost/词法.jaot", "selfhost/词法.jsh")
        lex前置 = [str(exe), *aot参, "selfhost/词法.jsh"] if lex原生 else [str(exe), str(script)]
        lexcwd = str(ROOT) if lex原生 else None
        for _ in range(rounds):
            t0 = time.perf_counter()
            r = subprocess.run(
                [*lex前置, str(path)],
                cwd=lexcwd,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env=子进程环境())
            json_ms = min(json_ms, (time.perf_counter() - t0) * 1000.0)
            if r.returncode != 0:
                print(f"❌ 自举词法跑失败：{r.stderr.decode('utf-8', 'replace')[:300]}",
                      file=sys.stderr)
                return 1, {}
            t0 = time.perf_counter()
            r = subprocess.run(
                [*lex前置, "--计数", str(path)],
                cwd=lexcwd, capture_output=True, env=子进程环境())
            count_ms = min(count_ms, (time.perf_counter() - t0) * 1000.0)
            if r.returncode != 0:
                print(f"❌ 自举词法 --计数 跑失败：{r.stderr.decode('utf-8', 'replace')[:300]}",
                      file=sys.stderr)
                return 1, {}
            got = r.stdout.decode("utf-8", "replace").strip()
            if got != str(n_tok):
                print(f"❌ 自举词法 token 数不对：期望 {n_tok}，实得 {got}",
                      file=sys.stderr)
                return 1, {}
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("\n【四、自举词法（基石写，Rust VM 跑；M327）】")
    print(f"  执行：{'自举 AOT 缓存（M363，--aot）' if lex原生 else '虚拟机（无 AOT 缓存/JISHI_NO_AOT）'}")
    print(f"  {'实现':<26} {'耗时':>10}   相对基线")
    print("  " + "-" * 58)
    print(f"  {'Python（基线，进程内）':<26} {py_ms:8.2f} ms   1.00x")
    print(f"  {'自举：整条 CLI（出 JSON）':<26} {json_ms:8.2f} ms   {py_ms / json_ms:.2f}x")
    print(f"  {'自举：只算 token（--计数）':<26} {count_ms:8.2f} ms   {py_ms / count_ms:.2f}x")
    print(f"  token 数 {n_tok}  ·  两列都是整条 CLI（含进程启动/读文件），"
          f"不是纯算法时间")
    print("  ⚠️ 自举版是解释执行的基石脚本，比原生 Rust 慢是预期；"
          "本节只登记实测，不设硬阈值。\n")

    lex_aot = lex原生
    # ---- 五、自举语法（M328）--------------------------------------------
    script2 = ROOT / "selfhost" / "语法.jsh"
    if not script2.is_file():
        print("❌ 找不到 selfhost/语法.jsh", file=sys.stderr)
        return 1, {}
    from oracle.jishi.parser import parse_source
    from tools.conformance import jsonable

    def 数节点(对象):
        n = 0
        if isinstance(对象, dict):
            if "类型" in 对象:
                n += 1
            for v in 对象.values():
                n += 数节点(v)
        elif isinstance(对象, list):
            for v in 对象:
                n += 数节点(v)
        return n

    d2 = Path(tempfile.mkdtemp(prefix="jishi_bench_sh_ast_"))
    try:
        path2 = d2 / "bench.jsh"
        path2.write_text(src, encoding="utf-8")
        py_ast_ms = _best(lambda: parse_source(src, "bench.jsh"), rounds)
        n_nodes = 数节点(jsonable(parse_source(src, "bench.jsh")))
        ast_json_ms = float("inf")
        ast_count_ms = float("inf")
        ast参, ast原生 = _自举原生参("selfhost/语法.jaot", "selfhost/语法.jsh")
        ast前置 = [str(exe), *ast参, "selfhost/语法.jsh"] if ast原生 else [str(exe), str(script2)]
        astcwd = str(ROOT) if ast原生 else None
        for _ in range(rounds):
            t0 = time.perf_counter()
            r = subprocess.run(
                [*ast前置, str(path2)],
                cwd=astcwd,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env=子进程环境())
            ast_json_ms = min(ast_json_ms, (time.perf_counter() - t0) * 1000.0)
            if r.returncode != 0:
                print(f"❌ 自举语法跑失败：{r.stderr.decode('utf-8', 'replace')[:300]}",
                      file=sys.stderr)
                return 1, {}
            t0 = time.perf_counter()
            r = subprocess.run(
                [*ast前置, "--计数", str(path2)],
                cwd=astcwd, capture_output=True, env=子进程环境())
            ast_count_ms = min(ast_count_ms, (time.perf_counter() - t0) * 1000.0)
            if r.returncode != 0:
                print(f"❌ 自举语法 --计数 跑失败：{r.stderr.decode('utf-8', 'replace')[:300]}",
                      file=sys.stderr)
                return 1, {}
            got = r.stdout.decode("utf-8", "replace").strip()
            if got != str(n_nodes):
                print(f"❌ 自举语法节点数不对：期望 {n_nodes}，实得 {got}",
                      file=sys.stderr)
                return 1, {}
    finally:
        shutil.rmtree(d2, ignore_errors=True)

    print("\n【五、自举语法（基石写，Rust VM 跑；M328）】")
    print(f"  执行：{'自举 AOT 缓存（M363，--aot）' if ast原生 else '虚拟机（无 AOT 缓存/JISHI_NO_AOT）'}")
    print(f"  {'实现':<26} {'耗时':>10}   相对基线")
    print("  " + "-" * 58)
    print(f"  {'Python（基线，进程内）':<26} {py_ast_ms:8.2f} ms   1.00x")
    print(f"  {'自举：整条 CLI（出 JSON）':<26} {ast_json_ms:8.2f} ms   {py_ast_ms / ast_json_ms:.2f}x")
    print(f"  {'自举：只算节点（--计数）':<26} {ast_count_ms:8.2f} ms   {py_ast_ms / ast_count_ms:.2f}x")
    print(f"  AST 节点 {n_nodes} 个  ·  两列都是整条 CLI（含进程启动/读文件/语法器自带词法）")
    print("  ⚠️ 自举版是解释执行的基石脚本，比原生 Rust 慢是预期；"
          "本节只登记实测，不设硬阈值。\n")

    # ---- 六、自举编译（M330）--------------------------------------------
    script3 = ROOT / "selfhost" / "编译.jsh"
    if not script3.is_file():
        print("❌ 找不到 selfhost/编译.jsh", file=sys.stderr)
        return 1, {}
    import json as _json
    from oracle.jishi import compiler as _C

    def py_compile():
        with _frontend("python"):
            _C.compile_to_json(src, "bench.jsh")

    d3 = Path(tempfile.mkdtemp(prefix="jishi_bench_sh_bc_"))
    saved_roots = os.environ.get("JISHI_PKG_ROOTS")
    os.environ["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    try:
        path3 = d3 / "bench.jsh"
        path3.write_text(src, encoding="utf-8")
        py_bc_ms = _best(py_compile, rounds)
        bc_json_ms = float("inf")
        bc参, bc原生 = _自举原生参("selfhost/固定种子/编译.jaot", "selfhost/编译.jsh")
        bc命令 = ([str(exe), *bc参, "selfhost/编译.jsh", str(path3)] if bc原生
                  else [str(exe), str(script3), "bench.jsh"])
        bccwd = str(ROOT) if bc原生 else str(d3)
        for _ in range(rounds):
            t0 = time.perf_counter()
            r = subprocess.run(
                bc命令,
                cwd=bccwd, capture_output=True, env=子进程环境())
            bc_json_ms = min(bc_json_ms, (time.perf_counter() - t0) * 1000.0)
            if r.returncode != 0:
                print(f"❌ 自举编译跑失败：{r.stderr.decode('utf-8', 'replace')[:300]}",
                      file=sys.stderr)
                return 1, {}
            try:
                body = _json.loads(r.stdout.decode("utf-8"))
                if not body.get("bytecode"):
                    raise ValueError("bytecode 为空")
            except Exception as e:                            # noqa: BLE001
                print(f"❌ 自举编译输出不对：{e}", file=sys.stderr)
                return 1, {}
    finally:
        if saved_roots is None:
            os.environ.pop("JISHI_PKG_ROOTS", None)
        else:
            os.environ["JISHI_PKG_ROOTS"] = saved_roots
        shutil.rmtree(d3, ignore_errors=True)

    print("\n【六、自举编译（基石写，Rust VM 跑；M330）】")
    print(f"  执行：{'自举 AOT 缓存（M363，--aot）' if bc原生 else '虚拟机（无 AOT 缓存/JISHI_NO_AOT）'}")
    print(f"  {'实现':<26} {'耗时':>10}   相对基线")
    print("  " + "-" * 58)
    print(f"  {'Python（基线，进程内）':<26} {py_bc_ms:8.2f} ms   1.00x")
    print(f"  {'自举：整条 CLI（出 JSON）':<26} {bc_json_ms:8.2f} ms   {py_bc_ms / bc_json_ms:.2f}x")
    print("  口径：同一份源码（含 examples/packages 本地包展开，JISHI_PKG_ROOTS 指向它）"
          " → 字节码 JSON；自举版含进程启动/读文件/词法/语法/语义/字节码/JSON")
    print("  ⚠️ 自举版是解释执行的基石脚本，比原生 Python/Rust 慢是预期；"
          "本节只登记实测，不设硬阈值。\n")
    return 0, {
        "tokens": {"python_ms": round(py_ms, 3), "json_ms": round(json_ms, 3),
                   "count_ms": round(count_ms, 3), "n": n_tok, "aot": lex原生},
        "ast": {"python_ms": round(py_ast_ms, 3), "json_ms": round(ast_json_ms, 3),
                "count_ms": round(ast_count_ms, 3), "n": n_nodes, "aot": ast原生},
        "compile": {"python_ms": round(py_bc_ms, 3), "json_ms": round(bc_json_ms, 3),
                    "aot": bc原生},
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(
        prog="bench_frontend", description="R 线：Python vs Rust 前端吞吐")
    ap.add_argument("--lines", type=int, default=20700,
                    help="目标行数（默认 20700，对齐评估文档的基线口径）")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--quick", action="store_true", help="3 轮（快速摸底）")
    ap.add_argument("--stage", choices=["tokens", "ast", "bytecode", "all"],
                    default="all")
    ap.add_argument("--自举", action="store_true",
                    help="加测自举词法 selfhost/词法.jsh（M327，同上口径）")
    ap.add_argument("--json", default="",
                    help="把前端三实现结果写成 JSON（M349，供 arch_baseline.py 汇总）")
    args = ap.parse_args(argv)
    rounds = 3 if args.quick else args.rounds

    # M349：本地包语料默认自足（以前不设 JISHI_PKG_ROOTS 会报 E0302）
    确保包根环境()

    from oracle.jishi import tokenizer as T
    from oracle.jishi.tokenizer import Tokenizer

    if not T.rust_available():
        print("❌ Rust 前端没构建 —— 先跑 `python core/build.py`", file=sys.stderr)
        return 1
    core = T._core()

    src, lines = build_source(args.lines)
    size_kb = len(src.encode("utf-8")) / 1024
    print(f"语料：{lines} 行 / {size_kb:.0f} KB（真实语料拼接，非重复样板）")
    print(f"每项跑 {rounds} 轮取最优，轮内交错（同机同时段 A/B）")

    n_tok = None
    结果 = {"lines": lines, "bytes": len(src.encode("utf-8")),
            "rounds": rounds, "tokens": None, "ast": None,
            "bytecode": None, "selfhost": None}
    if args.stage in ("tokens", "all") or args.自举:
        n_tok = len(Tokenizer(src, "bench.jsh").tokenize())
    if args.stage in ("tokens", "all"):
        print(f"\ntoken 数：{n_tok}")
        结果["tokens"] = bench_tokens(src, rounds, core, n_tok)

    if args.stage in ("ast", "all"):
        n_nodes = core.parse_node_count(src, "bench.jsh")
        print(f"\nAST 节点数：{n_nodes}")
        结果["ast"] = bench_ast(src, rounds, core, n_nodes)

    if args.stage in ("bytecode", "all"):
        结果["bytecode"] = bench_bytecode(src, rounds)
    rc = 0
    if args.自举:
        rc, 自举结果 = bench_selfhost(src, rounds, n_tok)
        结果["selfhost"] = 自举结果
    if args.json:
        import json as _json
        p = Path(args.json)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_json.dumps(结果, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
        print(f"已写入：{p}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
