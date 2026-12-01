# -*- coding: utf-8 -*-
"""四执行器统一调用 + 对比（M246 / J1）。

🔴 **这一站的意义不是「又一个工具」，是让用户看得见**：基石最硬的那条优势是
「一份代码四处跑、逐字一致」，但这能力以前只活在 `tools/check_engines.py`
（内部判据）里 —— 用户完全不知道。这里把它搬到用户面前：

    jishi 程序.jsh --全部执行器

📌 **不另造语义**：四个入口与 `tools/check_engines.py` 用的**完全一样**
（树遍历 / Python VM / C VM / Rust VM），只是包装成「跑一个程序、拿
(stdout, 报错)」。谁要是改了执行器的调用方式，两边一起改（判据盯着）。

⚠️ **两个原则**：
· **只报「能跑到什么」，不报「应该是什么」** —— 某个执行器不可用（比如没编出
  `jishi-rs`、没有 C 动态库）就如实说「不可用」，**不算不一致**。
· **比的是「用户看到的两条流」**（stdout + 报错渲染），不是内部对象。
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from typing import Callable, Optional

from .errors import JishiError


#: 执行器的固定顺序（输出里按这个顺序排，方便眼睛对）
引擎顺序 = ["树遍历", "Python VM", "C VM", "Rust VM"]


def _跑一次(fn: Callable[[], None], 源码行: Optional[list[str]] = None) -> tuple[str, str]:
    """跑一次 → `(stdout, 报错文本)`。

    ⚠️ **stdout 和 stderr 都要捕**：用户看到的「输出」是两条流加起来。
    ⚠️ 报错按**用户看到的样子**渲染（带源码行与 `^`），不是 `str(e)` ——
    不然「两边报错文字不同」这种真分叉根本比不出来。
    """
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            fn()
        return out.getvalue(), err.getvalue()
    except BaseException as e:                                   # noqa: BLE001
        if isinstance(e, JishiError):
            if 源码行 is not None:
                e.with_source(list(源码行))
            return out.getvalue(), err.getvalue() + e.render()
        return out.getvalue(), err.getvalue() + f"「{type(e).__name__}」{e}"


def 跑树遍历(源码: str, 文件名: str) -> tuple[str, str]:
    from .interpreter import run_source

    行 = 源码.split("\n")
    return _跑一次(lambda: run_source(源码, 文件名), 行)


def 跑_python_vm(源码: str, 文件名: str) -> tuple[str, str]:
    from .compiler import compile_source
    from .vm import VM

    行 = 源码.split("\n")
    return _跑一次(lambda: VM(compile_source(源码, 文件名), 文件名).run(), 行)


def 跑_c_vm(源码: str, 文件名: str) -> tuple[str, str]:
    from . import cvm_bind

    行 = 源码.split("\n")
    return _跑一次(lambda: cvm_bind.run_source_c(源码, 文件名), 行)


def 找_rust_exe() -> Optional[str]:
    """`jishi-rs` 在哪儿？找不到就是 `None`（如实说「不可用」，不算不一致）。"""
    候选 = [
        os.environ.get("JISHI_RUST_EXE") or "",
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "rust", "target", "release", "jishi-rs.exe"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "rust", "target", "release", "jishi-rs"),
    ]
    for c in 候选:
        if c and os.path.isfile(c):
            return c
    # PATH 上有没有
    from shutil import which

    return which("jishi-rs")


def 跑_rust_vm(源码: str, 文件名: str) -> tuple[str, str]:
    from .compiler import compile_to_json

    exe = 找_rust_exe()
    if not exe:
        raise RuntimeError("找不到 jishi-rs")
    with tempfile.TemporaryDirectory() as d:
        bc = os.path.join(d, "程序.json")
        with open(bc, "w", encoding="utf-8", newline="\n") as f:
            f.write(compile_to_json(源码, 文件名))
        r = subprocess.run([exe, "--load-bytecode", bc], capture_output=True,
                           text=True, encoding="utf-8", timeout=120, cwd=d)
        return r.stdout or "", r.stderr or ""


跑法表: dict[str, Callable[[str, str], tuple[str, str]]] = {
    "树遍历": 跑树遍历,
    "Python VM": 跑_python_vm,
    "C VM": 跑_c_vm,
    "Rust VM": 跑_rust_vm,
}


def 全跑(源码: str, 文件名: str) -> dict[str, dict]:
    """四个执行器各跑一遍 → `{引擎名: {out, err, ok, 备注}}`。"""
    结果: dict[str, dict] = {}
    for 名 in 引擎顺序:
        try:
            出, 错 = 跑法表[名](源码, 文件名)
            结果[名] = {"out": 出, "err": 错, "ok": True, "备注": ""}
        except Exception as e:                                   # noqa: BLE001
            # 不可用 ≠ 不一致：如实标出来，不让它影响「一致性」结论
            结果[名] = {"out": "", "err": "", "ok": False,
                        "备注": f"{type(e).__name__}: {e}"[:120]}
    return 结果


def 对比(结果: dict[str, dict]) -> tuple[bool, list[str]]:
    """`(是否全一致, 有差异的引擎名列表)`。不可用的引擎**不参与**比较。"""
    可用 = [名 for 名 in 引擎顺序 if 结果[名]["ok"]]
    if len(可用) < 2:
        return True, []
    基 = (结果[可用[0]]["out"], 结果[可用[0]]["err"])
    不同 = [名 for 名 in 可用[1:] if (结果[名]["out"], 结果[名]["err"]) != 基]
    return not 不同, 不同
