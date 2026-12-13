# -*- coding: utf-8 -*-
"""M293 · `系统.执行` / `执行详细` 的**管道死锁**（换协议时撞出来的真 bug）。

## 症状与根因

`rust/src/stdlib/system.rs` 原来是「先轮询 `try_wait` 等子进程退出 → 退出后再
`read_to_end` 收两条流」。而管道的缓冲区只有 **64KB**：子进程写满就**堵在 write 上**，
父进程又在等它退出 —— 两边互锁，只能干等到超时。

- 小输出（判据里那些）永远正常，所以这个 bug 躺了很久；
- 一碰到大输出就报「命令执行超过 N 秒，已终止」，而那条命令其实 0.1 秒就跑完了；
- M293 用它跑 `pytest --collect-only`（25 万字节）**必挂**，才被逮到。

Python 宿主没有这个问题：`subprocess.run(capture_output=True)` 内部是
`communicate()`（边读边等）。

## 修法

两条流各起一个读线程，主线程只管等退出（`run_command`）。这条判据钉的就是
「大输出能收全、并且** stdout 与 stderr 都**收全」—— 只测 stdout 会漏掉另一半。

## 两个方向都测

- **Python 宿主**：本来就对，钉住「别改坏」；
- **Rust 宿主**：这才是修的那一边。

⚠️ 这不是「凑一条判据」，它保护的是**所有**给用户跑命令的地方：
`系统.执行` / `执行详细` / `并行执行` 全走 `run_command`。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path, tmp_bc_path  # noqa: E402

#: 64KB 是管道缓冲的典型大小 —— 取 30 万，稳稳超过它。
大 = 300_000

模板 = """导入 系统

令 出 = 系统.执行详细([{py!r}, "-c", {脚本!r}], 30, "自动")
打印(长度(出["输出"]), "|", 长度(出["错误"]), "|", 出["退出码"])

令 合 = 系统.执行([{py!r}, "-c", {脚本!r}], 30)
打印(长度(合))

令 们 = 系统.并行执行([[{py!r}, "-c", {脚本!r}], [{py!r}, "-c", {脚本!r}]], 2, 30)
打印(长度(们[0]["输出"]), "|", 长度(们[1]["输出"]))
"""


def _跑(命令: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(命令, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)


def _脚本(源码: str) -> Path:
    p = tmp_bc_path("管道大输出.jsh")
    p.write_text(源码, encoding="utf-8")
    return p


def _宿主们():
    出 = []
    if rust_exe_path().is_file():
        出.append(("Rust", [str(rust_exe_path())]))
    出.append(("树遍历", [sys.executable, "-m", "oracle.jishi.cli"]))
    return 出


@pytest.mark.parametrize("宿主,前缀", _宿主们(), ids=[h for h, _ in _宿主们()])
def test_大输出不会卡死(宿主, 前缀):
    """30 万字节的 stdout / stderr 都要收全，且不许等到超时。"""
    源码 = 模板.format(py=sys.executable,
                       脚本="import sys; sys.stdout.write('x'*%d); sys.stderr.write('e'*%d)"
                            % (大, 大))
    r = _跑(前缀 + [str(_脚本(源码))])
    assert r.returncode == 0, f"{宿主} 跑挂了：\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}"
    行 = [x for x in r.stdout.splitlines() if x.strip()]
    assert 行[0] == f"{大} | {大} | 0", f"执行详细没收全：{行[0] if 行 else '(空)'}"
    # `执行` 是**两条流拼在一起**（老接口），所以是两倍
    assert 行[1] == str(大 * 2), f"执行（合并两条流）长度不对：{行[1]}"
    assert 行[2] == f"{大} | {大}", f"并行执行长度不对：{行[2]}"
