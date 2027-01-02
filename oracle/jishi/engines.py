# -*- coding: utf-8 -*-
"""多执行形态统一调用 + 对比（M246 / J1；M382 起改为 Rust 宿主的三种形态）。

    jishi 程序.jsh --全部执行器

📌 **M382 新口径**（Python 执行器退出一致性主判据）：「执行器」= 生产引擎的三种独立形态，
全部经 Rust 宿主 `jishi-rs` 起子进程：
- **树遍历**：`jishi-rs --walk-src 文件.jsh`（`walk.rs` 参考执行器，不经过字节码）；
- **自举前端**：`jishi-rs --前端 自举 文件.jsh`（自举前端的字节码在 VM 上跑）；
- **Rust VM**：`jishi-rs 文件.jsh`（默认 Rust 前端 + 字节码 VM，生产主引擎）。

⚠️ **两个原则**：只报「能跑到什么」，不报「应该是什么」——某个形态不可用（没编
`jishi-rs`）就如实说「不可用」，**不算不一致**；比的是「用户看到的两条流」
（stdout + 报错渲染），不是内部对象。
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from typing import Callable, Optional


#: 执行形态的固定顺序（输出里按这个顺序排；第一个是基准）
引擎顺序 = ["树遍历", "自举前端", "Rust VM"]


def 找_rust_exe() -> Optional[str]:
    """`jishi-rs` 在哪儿？找不到就是 `None`（如实说「不可用」，不算不一致）。"""
    根 = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    候选 = [
        os.environ.get("JISHI_RUST_EXE") or "",
        os.path.join(根, "rust", "target", "release", "jishi-rs.exe"),
        os.path.join(根, "rust", "target", "release", "jishi-rs"),
    ]
    for c in 候选:
        if c and os.path.isfile(c):
            return c
    from shutil import which
    return which("jishi-rs")


def _安全名(文件名: str) -> str:
    """语料文件名只留磁盘/子进程能接受的形态（`<t>` 这类占位名换掉）。"""
    名 = os.path.basename(文件名.replace("\\", "/")) or "prog.jsh"
    if any(ch in 名 for ch in '<>:"|?*') or 名 in (".", ".."):
        return "prog.jsh"
    return 名 if 名.endswith(".jsh") else 名 + ".jsh"


def _跑一次(额外参数: list[str], 源码: str, 文件名: str) -> tuple[str, str]:
    exe = 找_rust_exe()
    if not exe:
        raise RuntimeError("找不到 jishi-rs（先 cd rust && cargo build --release）")
    环境 = dict(os.environ, JISHI_NO_GUI="1", PYTHONIOENCODING="utf-8")
    # 文件名若已存在（调用方给了真实脚本路径）：**就地跑**——脚本目录向上的本地包
    # 查找（`.jishi/packages`）靠的就是真实路径；写成临时文件会让「从 本地包」找不到包。
    if os.path.isfile(文件名):
        try:
            r = subprocess.run([exe] + 额外参数 + [文件名], env=环境,
                               input=b"", capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            return "", "（超时）"
        return (r.stdout.decode("utf-8", "replace"),
                r.stderr.decode("utf-8", "replace"))
    名 = _安全名(文件名)
    with tempfile.TemporaryDirectory() as d:
        目标 = os.path.join(d, 名)
        with open(目标, "w", encoding="utf-8", newline="\n") as f:
            f.write(源码)
        try:
            r = subprocess.run([exe] + 额外参数 + [名], cwd=d, env=环境,
                               input=b"", capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            return "", "（超时）"
        return (r.stdout.decode("utf-8", "replace"),
                r.stderr.decode("utf-8", "replace"))


def 跑树遍历(源码: str, 文件名: str) -> tuple[str, str]:
    return _跑一次(["--walk-src"], 源码, 文件名)


def 跑_自举前端(源码: str, 文件名: str) -> tuple[str, str]:
    return _跑一次(["--前端", "自举"], 源码, 文件名)


def 跑_rust_vm(源码: str, 文件名: str) -> tuple[str, str]:
    return _跑一次([], 源码, 文件名)


跑法表: dict[str, Callable[[str, str], tuple[str, str]]] = {
    "树遍历": 跑树遍历,
    "自举前端": 跑_自举前端,
    "Rust VM": 跑_rust_vm,
}


#: 形态「不支持」的特征串（不是算错，是这条形态的已知边界 —— 如实标「不可用」，不算不一致）：
#: - 树遍历 `walk.rs`：读现成 AST、不经编译器 —— 本地包展开 / `包.加载` 等明确报「暂不支持」；
#: - 自举前端：不展开基石库层里的 `数据库` / `中文` / `训练`（m364 已知口径差异）。
_树遍历_不支持 = ("树遍历通道暂不支持", "还没实现「", "暂不支持「从 本地包」")
_自举_缺库 = ("没有找到标准库模块「数据库」", "没有找到标准库模块「中文」",
              "没有找到标准库模块「训练」")


def 全跑(源码: str, 文件名: str) -> dict[str, dict]:
    """三种执行形态各跑一遍 → `{形态名: {out, err, ok, 备注}}`。"""
    结果: dict[str, dict] = {}
    for 名 in 引擎顺序:
        try:
            出, 错 = 跑法表[名](源码, 文件名)
            不支持 = False
            if 名 == "树遍历" and any(k in 错 for k in _树遍历_不支持):
                不支持 = True
            if 名 == "自举前端" and any(k in 错 for k in _自举_缺库):
                不支持 = True
            if 不支持:
                结果[名] = {"out": 出, "err": 错, "ok": False,
                            "备注": "该形态不支持此程序（已知边界）：" + 错.splitlines()[0][:80]}
            else:
                结果[名] = {"out": 出, "err": 错, "ok": True, "备注": ""}
        except Exception as e:                                   # noqa: BLE001
            结果[名] = {"out": "", "err": "", "ok": False,
                        "备注": f"{type(e).__name__}: {e}"[:120]}
    return 结果


def 对比(结果: dict[str, dict]) -> tuple[bool, list[str]]:
    """`(是否全一致, 有差异的形态名列表)`。不可用的形态**不参与**比较。"""
    可用 = [名 for 名 in 引擎顺序 if 结果[名]["ok"]]
    if len(可用) < 2:
        return True, []
    基 = (结果[可用[0]]["out"], 结果[可用[0]]["err"])
    不同 = [名 for 名 in 可用[1:] if (结果[名]["out"], 结果[名]["err"]) != 基]
    return not 不同, 不同
