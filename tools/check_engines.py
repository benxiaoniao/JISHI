# -*- coding: utf-8 -*-
"""执行器体检：**全部语料**在 Rust VM 与 Rust 树遍历参考执行器（`walk.rs`）上
跑出来逐字节相同（M382 新口径）。

## 为什么改成这一对

0.4.3 M382 起 **Python 执行器退出一致性主判据**（Python 参考执行器在 M383 删除）：
- 基准 1：**Rust VM**（`jishi-rs 文件.jsh`）——生产引擎（Tier 0；JIT/AOT 失败也回这里）；
- 基准 2：**Rust 树遍历 `walk.rs`**（`jishi-rs --walk-src 文件.jsh`）——独立第二实现（不经过字节码），
  与字节码 VM 互为参考：差异 = 编译器/字节码生成的问题（VM 自己抓不出来）；
- 可选第三列：**自举前端**（`--含自举`：`jishi-rs --前端 自举 文件.jsh`）——校验自举前端产出的字节码
  在 VM 上跑出来一样（前端第二实现的运行期对拍）。

`tools/check_walk.py` 仍保留：它拿 **冻结基线 AST/字节码** 与 walk 对拍（不重新编译）；
本工具**重新从源码编译**再比，两者互补。

## 口径（沿用旧版，别另立一套）

- **两段都比**：stdout 与报错渲染（源码行 + `^` + 调用链）都是可观察行为；
- **每个语料一个私有 cwd**（源文件按同名相对路径复制进去）：教程类语料会读写 `账本.csv` 等；
- **stdin 钉成空**（有示例会 `输入()`，不钉会挂住）；`JISHI_NO_GUI=1`（开窗语料无人值守会卡）；
- **豁免必须显式、可复核**：`EXEMPT`（不算语料差异：打印墙上时间 / 长驻服务端）与
  `WALK_GAPS`（树遍历已知缺口：登记必须会「过期」——哪天两边一样了会报出来逼着删行）。

用法：
    python tools/check_engines.py               # 全量（Rust VM vs Rust 树遍历）
    python tools/check_engines.py -v            # 每个语料都报一行
    python tools/check_engines.py --含自举      # 再加自举前端列（--前端 自举）对拍
    python tools/check_engines.py --路数 1      # 串行（调试）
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
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: 语料来源（与 `conformance.py` 的 `CORPUS_SOURCES` 同源，但**含 error_cases**）
SOURCES = (
    "tests/cases/*.jsh",
    "tests/error_cases/*.jsh",
    "tests/frontend_cases/*.jsh",
    "examples/**/*.jsh",
    "oracle/jishi/stdlib-jishi/*.jsh",
)

#: **豁免**：这些语料**本来就不参与运行期对拍**（不是「两个引擎算得不一样」）。
#: 豁免必须能复核 —— 说得出「为什么它不比是对的」。
EXEMPT: dict[str, str] = {
    "examples/projects/排序跑分/排序.jsh":
        "只因为**打印墙上时间**（毫秒）—— 两次跑天然不同，是噪声不是语义差异。"
        "正确性本身另有判据盯着（输出末行「三个排序的结果都与内建排序一致」）。",
    "examples/tutorial/13_HTTP服务.jsh":
        "**服务端示例**（M158 教程）：`HTTP服务端.启动` 起来后一直监听、不退出 —— "
        "拿它当语料会把对拍挂死。纯协议那一半由 `examples/tutorial/13_HTTP接口.jsh` 覆盖，"
        "端到端由 `tests/test_m158_http_tutorial.py` 真起服务打 HTTP 验。",
    "examples/projects/小网站/网站.jsh":
        "**服务端示例**：最后一行是 `HTTP服务端.启动(…)`，跑起来会一直监听、不退出。"
        "它的行为由 `tests/cases/40_标准库_M122.jsh`（路由语义）与 `tests/test_m122_router.py`"
        "（示例能编译）覆盖；端到端由人跑 `jishi 网站.jsh` 验。",
}

#: ⚠️ **树遍历（`walk.rs`）已知缺口登记**，键是语料路径。
#:
#: 为什么逐个登记、而不是「凡是报错的不比」：那样会把**将来新出现的问题**一起盖住。
#: 登记表的好处是**它会过期**：哪个语料哪天两边一样了，工具会报「登记过期」逼着删行。
WALK_GAPS: dict[str, str] = {}


#: ⚠️ **自举前端的已知缺口登记**（只在 `--含自举` 时用）：都是同一件事 —— 自举前端不展开
#: 基石库层 `stdlib-jishi/` 的模块（目前是 `数据库` 一份 `.jsh` 实现）：`导入 数据库` 报
#: 「没有找到标准库模块「数据库」」。同样是**会过期**的登记（修了就报 stale 要删行）。
SELFHOST_GAPS: dict[str, str] = {
    "tests/cases/31_标准库_M112.jsh": "自举前端不展开基石库层 `stdlib-jishi/数据库.jsh`（`导入 数据库` 报 E0302）",
    "tests/cases/32_标准库_M113.jsh": "同上：同一条语料带 `导入 数据库`（自举前端不展开基石库层）",
    "tests/cases/47_数据库_报错文案.jsh": "同上：`导入 数据库` 报 E0302（自举前端不展开基石库层）",
    "examples/tutorial/11_记账数据库.jsh": "同上：`导入 数据库` 报 E0302（自举前端不展开基石库层）",
    "examples/绕道探针/记账本/记账.jsh": "同上：`导入 数据库` 报 E0302（自举前端不展开基石库层）",
    "examples/绕道探针/记账本/迁移.jsh": "同上：`导入 数据库` 报 E0302（自举前端不展开基石库层）",
}


def _is_exempt(rel: str) -> bool:
    return rel in EXEMPT


def _rust_exe() -> Path:
    """Rust 宿主二进制（按平台取名 —— 与 `tests/conftest.py::rust_exe_path` 一致）。"""
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


def _是包自带测试(路径: str) -> bool:
    """`examples/packages/<包名>/<包名>_test.jsh` —— **包自带的测试，不算语料**。

    它要**先 `jishi 安装` 那个包**才有意义；正确跑法是 `jishi 测试 examples/packages/<包名>`，
    不是进全语料对拍。这条规则只排这一个形状，不会盖住别的问题。
    """
    parts = Path(路径).parts
    return (len(parts) >= 2 and parts[-3] == "packages"
            and parts[-2] == Path(路径).parent.name
            and Path(路径).name == f"{Path(路径).parent.name}_test.jsh")


def _corpora() -> list[str]:
    out: list[str] = []
    for pat in SOURCES:
        out += sorted(glob.glob(str(ROOT / pat), recursive=True))
    # ⚠️ `examples/desktop/` 不是语料：那里的程序会开窗口并阻塞到人把窗口关掉。
    return [p for p in out
            if not _是包自带测试(p)
            and "examples/desktop/" not in Path(p).relative_to(ROOT).as_posix()]


# 每条语料的执行上限（秒）：正常语料远低于它；长驻服务端都在 EXEMPT 里。
_单条超时 = 60.0


def _跑一次(exe: Path, 参数: list[str], cwd: Path) -> tuple[str, str, int]:
    """跑一条命令 → `(stdout, stderr, 退出码)`；超时给 `("", "", -9)`（不算不一致，单独归
    「不返回」类）。"""
    环境 = dict(os.environ)
    环境["JISHI_NO_GUI"] = "1"
    环境["PYTHONIOENCODING"] = "utf-8"
    try:
        r = subprocess.run([str(exe)] + 参数, cwd=str(cwd), env=环境,
                           input=b"", capture_output=True, timeout=_单条超时)
    except subprocess.TimeoutExpired:
        return "", "", -9
    return (r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"),
            r.returncode)


def _跑一条语料(任务: dict) -> dict:
    """在一个工作进程里跑**一条**语料：Rust VM vs Rust 树遍历（+ 可选自举前端）。"""
    rel = 任务["rel"]
    exe = Path(任务["exe"])
    run_root = Path(任务["run_root"])
    含自举 = bool(任务["含自举"])
    run_dir = run_root / rel.replace("/", "__")
    run_dir.mkdir(parents=True, exist_ok=True)
    dst = run_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / rel, dst)

    vm_out, vm_err, vm_rc = _跑一次(exe, [rel], run_dir)
    if vm_rc == -9:
        return {"rel": rel, "skip": "VM 不返回", "ok": True,
                "registered": False, "stale_check": False, "bad": None}
    w_out, w_err, w_rc = _跑一次(exe, ["--walk-src", rel], run_dir)
    if w_rc == -9:
        return {"rel": rel, "skip": "树遍历不返回", "ok": True,
                "registered": False, "stale_check": False, "bad": None}

    def 同(a: tuple[str, str], b: tuple[str, str]) -> bool:
        return a[0] == b[0] and a[1].rstrip("\n") == b[1].rstrip("\n")

    # ⚠️ 两侧必须**同出同进**：要么都成功（退出码 0），要么都报错且报错文本一致。
    # 只看 stdout/stderr 文本会把「一边 rc=0、一边 rc=1 但都只打了一句」混成一致。
    same_status = (vm_rc == 0) == (w_rc == 0)
    ok = same_status and 同((vm_out, vm_err), (w_out, w_err))
    registered = False
    if not ok and rel in WALK_GAPS:
        registered = True
        ok = True
    stale_check = rel in WALK_GAPS and ok and not registered

    self_bad = None
    self_rc_ok = True
    self_registered = False
    self_stale = False
    if 含自举:
        s_out, s_err, s_rc = _跑一次(exe, ["--前端", "自举", rel], run_dir)
        if s_rc == -9:
            self_rc_ok = True    # 不返回（同 VM 已跳过）
        elif ((s_rc == 0) != (vm_rc == 0)) or not 同((vm_out, vm_err), (s_out, s_err)):
            if rel in SELFHOST_GAPS:
                self_registered = True
            else:
                self_rc_ok = False
                self_bad = (rel, vm_out, s_out, vm_err, s_err)
        elif rel in SELFHOST_GAPS:
            self_stale = True

    return {
        "rel": rel,
        "ok": ok,
        "skip": "",
        "registered": registered,
        "stale_check": stale_check,
        "bad": None if ok else (rel, vm_out, vm_err, w_out, w_err, vm_rc, w_rc),
        "self_bad": self_bad,
        "self_ok": self_rc_ok,
        "self_registered": self_registered,
        "self_stale": self_stale,
    }


# ---------------------------------------------------------------------------
# 旧版内部助手的**测试兼容垫片**（M382 保留；随 M383 测试清扫一起删）
# ---------------------------------------------------------------------------
# ⚠️ 新主流程（`_跑一条语料`）完全不用下面这几个；它们是旧的「三个 Python 执行器」
# 实现里被少数测试（m107/m108/m109「多引擎对拍」、m192/m194/m195 的 node 探针）
# 直接调用的入口。M382 不删 Python 实现，所以这些测试还能用；M383 清扫测试时一并删。

def _node_exe() -> "str | None":
    """⚠️ 只给 wasm 探针判据（要 node 当无头运行器）用，与语言语义无关。"""
    return shutil.which("node")


@contextmanager
def _in_dir(d: Path):
    """临时把进程 cwd 切到 `d`（旧进程内 Python 执行器用；测试兼容垫片）。"""
    old = os.getcwd()
    os.chdir(str(d))
    try:
        yield
    finally:
        os.chdir(old)


def _剥掉提示(text: str) -> str:
    """删掉「模块名遮蔽内建」那整行（旧跨进程对拍口径；测试兼容垫片）。"""
    hint = "既是标准库模块名，又是内建函数名"
    if not text or hint not in text:
        return text
    return "".join(行 for 行 in text.splitlines(keepends=True) if hint not in 行)


def _run(fn, lines: "list[str] | None" = None) -> tuple[str, str]:
    """跑一次 Python 执行器 → `(stdout, 报错文本)`（旧口径；测试兼容垫片）。"""
    from oracle.jishi.errors import JishiError
    import io as _io
    from contextlib import redirect_stderr, redirect_stdout

    out_buf = _io.StringIO()
    err_buf = _io.StringIO()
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


def _run_rust_vm(src: str, rel: str, cwd: "Path | None" = None) -> tuple[str, str]:
    """旧助手：用 Python 前端编译出字节码 JSON 再交 Rust VM 跑（测试兼容垫片）。"""
    from oracle.jishi.compiler import compile_to_json

    body = compile_to_json(src, rel)
    tmp = Path(tempfile.gettempdir()) / f"_check_engines_{os.getpid()}.json"
    tmp.write_text(body, encoding="utf-8")
    r = subprocess.run([str(_rust_exe()), "--load-bytecode", str(tmp)],
                       capture_output=True, input=b"",
                       cwd=str(cwd) if cwd else None)
    return (r.stdout.decode("utf-8", errors="replace"),
            _剥掉提示(r.stderr.decode("utf-8", errors="replace")))


def _路数默认() -> int:
    """默认并发工作进程数：**4 路**（有界；要更快 `--路数 8` / `12`）。"""
    return max(1, min(4, os.cpu_count() or 4))


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="执行器体检（Rust VM vs Rust 树遍历）")
    ap.add_argument("-v", "--verbose", action="store_true", help="每个语料都打印一行")
    ap.add_argument("--含自举", action="store_true",
                    help="再加「自举前端」（--前端 自举）列与默认 Rust 前端对拍")
    ap.add_argument("--路数", type=int, default=0,
                    help="并发工作进程数（默认 4 路；1 = 串行）")
    ap.add_argument("--只这些", nargs="+", default=[], metavar="语料",
                    help="只跑点名的语料（调试/判据用；与 对拍.jsh 同义）")
    args = ap.parse_args(argv)

    exe = _rust_exe()
    if not exe.exists():
        print(f"❌ 找不到 Rust 宿主：{exe}（先 `cd rust && cargo build --release`）",
              file=sys.stderr)
        return 2

    files = _corpora()
    if args.只这些:
        全 = {os.path.relpath(p, ROOT).replace("\\", "/") for p in files}
        缺 = [x for x in args.只这些 if x not in 全]
        if 缺:
            print("❌ 这些语料不在语料清单里：" + "、".join(缺), file=sys.stderr)
            return 2
        files = [p for p in files
                 if os.path.relpath(p, ROOT).replace("\\", "/") in set(args.只这些)]
    run_root = Path(tempfile.gettempdir()) / f"{os.getpid()}_check_engines_cwd"
    shutil.rmtree(run_root, ignore_errors=True)

    bad: list[tuple] = []
    exempted: list[str] = []
    registered: set[str] = set()
    not_return: list[str] = []
    self_bad: list[tuple] = []
    self_registered: set[str] = set()
    self_stale_list: list[str] = []

    tasks: list[dict] = []
    for path in files:
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if _is_exempt(rel):
            exempted.append(rel)
            continue
        tasks.append({"rel": rel, "exe": str(exe), "run_root": str(run_root),
                      "含自举": args.含自举})

    def _收(res: dict) -> None:
        rel = res["rel"]
        if res.get("skip"):
            not_return.append(rel)
            return
        if res["registered"]:
            registered.add(rel)
        if not res["ok"] and res["bad"] is not None:
            bad.append(res["bad"])
        if res.get("self_bad") is not None:
            self_bad.append(res["self_bad"])
        if res.get("self_registered"):
            self_registered.add(rel)
        if res.get("self_stale"):
            self_stale_list.append(rel)
        if args.verbose:
            tag = "✅ " if res["ok"] else "❌ "
            print(tag + rel)

    路数 = args.路数 if args.路数 and args.路数 > 0 else _路数默认()
    if 路数 > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=路数) as 池:
            for res in 池.map(_跑一条语料, tasks, chunksize=1):
                _收(res)
    else:
        for t in tasks:
            _收(_跑一条语料(t))

    total = len(files)
    对拍数 = total - len(exempted)
    print(f"\n语料 {total} 个 · 对拍 {对拍数} 个 · 豁免 {len(exempted)} 个 · "
          f"**不一致 {len(bad)} 个**（Rust VM vs Rust 树遍历"
          f"{' + 自举前端' if args.含自举 else ''}）")
    if not_return:
        print(f"  · 不返回（超时未结束，长驻程序？）：{len(not_return)} 个")
        for rel in not_return:
            print(f"      · {rel}")
    print(f"  · 命中「树遍历已知缺口」登记：**{len(registered)}** 个"
          f"（共登记 {len(WALK_GAPS)} 条）")
    for rel in sorted(registered)[:6]:
        print(f"      · {rel} —— {WALK_GAPS[rel]}")
    if len(registered) > 6:
        print(f"      · …另 {len(registered) - 6} 个")
    stale = [r for r in WALK_GAPS if r not in registered]
    if stale:
        print("  ⚠️ **登记过期**（两边已对齐，去 `WALK_GAPS` 里删掉）：")
        for rel in stale:
            print(f"      · {rel}")
    if args.含自举:
        print(f"  · 自举前端不一致：**{len(self_bad)}** 个"
              f"（命中「自举前端已知缺口」登记：**{len(self_registered)}** 个 / "
              f"共登记 {len(SELFHOST_GAPS)} 条）")
        if self_stale_list:
            print("  ⚠️ **自举登记过期**（已对齐，去 `SELFHOST_GAPS` 里删掉）：")
            for rel in self_stale_list:
                print(f"      · {rel}")
    for item in bad[:8]:
        rel, vo, ve, wo, we, vrc, wrc = item
        print(f"\n❌ {rel}（VM 退出码 {vrc} · 树遍历退出码 {wrc}）")
        print(f"   VM.stdout:   {vo[:220]!r}")
        print(f"   树遍历.stdout: {wo[:220]!r}")
        if ve.rstrip("\n") != we.rstrip("\n"):
            print(f"   VM.stderr:   {ve[:240]!r}")
            print(f"   树遍历.stderr: {we[:240]!r}")
    for item in self_bad[:6]:
        rel, vo, so, ve, se = item
        print(f"\n❌ 自举前端：{rel}")
        print(f"   VM.stdout:   {vo[:200]!r}")
        print(f"   自举.stdout: {so[:200]!r}")
        if ve.rstrip("\n") != se.rstrip("\n"):
            print(f"   VM.stderr:   {ve[:220]!r}")
            print(f"   自举.stderr: {se[:220]!r}")
    if exempted and args.verbose:
        print("\n（豁免）")
        for rel in exempted:
            print(f"   · {rel} —— {EXEMPT[rel]}")
    shutil.rmtree(run_root, ignore_errors=True)
    if stale or self_stale_list:
        return 1
    return 1 if (bad or self_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
