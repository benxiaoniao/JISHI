# -*- coding: utf-8 -*-
"""M246 / J1 · `jishi 程序.jsh --全部执行器` —— 让「一份代码多处跑」看得见。

🔴 这一站的意义不是「又一个工具」：基石最硬的优势是多种执行形态逐字一致，
但以前它只活在 `tools/check_engines.py`（内部判据）里，**用户完全看不见**。
别的语言给不了这个 —— 它们只有一个官方实现。

📌 M382：Python 执行器退出主判据后，三种形态改为 Rust 宿主的三条路
（树遍历 `--walk-src` / 自举前端 `--前端 自举` / Rust VM），不再有 Python VM 列。
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _跑(源码: str, *参数: str):
    目 = ROOT / "build" / f"_m246_{__import__('os').getpid()}.jsh"
    目.parent.mkdir(exist_ok=True)
    目.write_text(源码, encoding="utf-8", newline="\n")
    try:
        return subprocess.run(
            [sys.executable, "-m", "oracle.jishi.cli", str(目), *参数],
            capture_output=True, text=True, encoding="utf-8", timeout=300,
            cwd=str(ROOT))
    finally:
        目.unlink(missing_ok=True)


def test_全部执行器_一致时给结论():
    出 = _跑('令 甲 = 0\n遍历 i 在 [1,2,3]：\n    甲 = 甲 + i\n打印("和是", 甲)\n',
             "--全部执行器")
    assert 出.returncode == 0, 出.stdout + 出.stderr
    assert "逐字一致" in 出.stdout, 出.stdout
    # 三种形态都要列出来（哪怕某个不可用，也要说明）
    for 名 in ("树遍历", "自举前端", "Rust VM"):
        assert 名 in 出.stdout, f"没列出 {名}：{出.stdout}"


def test_全部执行器_不可用不算分叉():
    """某个执行器跑不了（没编 `jishi-rs`）⇒ 标「不可用」，**不算不一致**。

    这是这条命令的口径：**只报「能跑到什么」**，不把「我这儿没装」当成语言分叉。
    """
    出 = _跑('打印(1)\n', "--全部执行器")
    assert 出.returncode == 0, 出.stdout + 出.stderr
    assert "不一致" not in 出.stdout
    assert "逐字一致" in 出.stdout


def test_全部执行器_语法错也一致(tmp_path):
    """编译不过的代码：**四个执行器都在编译期挂、报同一个错** —— 这也是一种一致。

    ⚠️ 第一版断言「退出码非 0」是**错的**：它其实给了 `✅ 3 个执行器逐字一致`
    （都报同样的 `E0203`），退出 0。**「一致」是这条命令的唯一结论**，
    不该因为「程序跑不起来」就改口径 —— 那是 `jishi 文件.jsh` 的事。
    """
    目 = tmp_path / f"坏{__import__('os').getpid()}.jsh"
    目.write_text("如果 甲 > 1\n    打印(1)\n", encoding="utf-8", newline="\n")
    出 = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(目),
                         "--全部执行器"], capture_output=True, text=True,
                        encoding="utf-8", timeout=300, cwd=str(ROOT))
    assert "逐字一致" in 出.stdout, 出.stdout
    # 错误文本本身也要比（三条路都报同一个 E0203；直接调引擎层取 err 看）
    from oracle.jishi.engines import 全跑
    结果 = 全跑("如果 甲 > 1\n    打印(1)\n", "坏.jsh")
    for 名, 条 in 结果.items():
        assert 条["ok"], (名, 条)
        assert "E0203" in 条["err"], f"{名} 没报出语法错：{条['err'][:200]}"


def test_engine_模块与_check_engines_同源():
    """`engines.py` 的四个跑法必须真的能跑（判据不靠 CLI 输出，直接调）。

    ⚠️ 这条钉的是「别把 `--全部执行器` 做成只打印不干活」。
    """
    from oracle.jishi.engines import 全跑, 对比, 引擎顺序  # noqa: PLC0415

    结果 = 全跑('打印("嗨")\n', "t.jsh")
    可用 = [n for n in 引擎顺序 if 结果[n]["ok"]]
    assert 可用, "一个执行器都跑不起来"
    一致, 不同 = 对比(结果)
    assert 一致, f"这些执行器输出不同：{不同}"
    for n in 可用:
        assert "嗨" in 结果[n]["out"], (n, 结果[n]["out"])
