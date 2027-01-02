# -*- coding: utf-8 -*-
"""M246 / J3 · `中文` 模块：中文数字互转 + 金额大写。

📌 这类东西**别的语言做不了**（Python 里要装第三方库、还得挑），
而中文项目真的用 —— 发票、合同、报销单上那个「壹佰贰拾叁元伍角整」。

🔴 为什么写成 `.jsh` 而不是加进 `文本`：`文本` 是宿主层（`.py`）实现的，
往里加函数要同时改 Python / Rust / C 三处；这类东西是**纯逻辑**，
写在 `.jsh` 里只写一遍、四个执行器共用同一份字节码（M52 的规矩）。
"""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _跑(源码: str):
    # ⚠️ **不能用 `Path("/tmp")`** —— Windows 上它会被解释成 `\\tmp\\`（不存在），
    #    于是判据在 ubuntu/macOS 绿、Windows 上 `FileNotFoundError`（CI 抓到的）。
    目 = Path(tempfile.gettempdir()) / f"tzh_{__import__('os').getpid()}.jsh"
    目.write_text(源码, encoding="utf-8", newline="\n")
    try:
        return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(目)],
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=180, cwd=str(ROOT))
    finally:
        目.unlink(missing_ok=True)


def test_中文数字():
    出 = _跑('导入 中文\n遍历 n 在 [0, 10, 15, 110, 1001, 10001]:\n'
             '    打印(中文.中文数字(n))\n')
    assert 出.returncode == 0, 出.stderr
    assert 出.stdout.splitlines() == [
        "零", "十", "十五", "一百一十", "一千零一", "一万零一",
    ], 出.stdout


def test_中文数字_跨级补零():
    """`10001` 是「一万零一」不是「一万一」；`1234567` 中间**不该**有零。

    ⚠️ 这条判据抓过我一个真 bug：补零看错了段 —— 用「这一段的段号 < 1000」
    判断，结果 `1234567` 的高段是 123（也 < 1000），于是在「一百二十三万」
    前面多补了个零。**要看的是更低的那些位**。
    """
    出 = _跑('导入 中文\n打印(中文.中文数字(1234567))\n打印(中文.中文数字(10000010))\n'
             '打印(中文.中文数字(100000001))\n')
    assert 出.returncode == 0, 出.stderr
    assert 出.stdout.splitlines() == [
        "一百二十三万四千五百六十七",
        "一千万零一十",
        "一亿零一",
    ], 出.stdout


def test_读中文数字():
    出 = _跑('导入 中文\n打印(中文.读中文数字("一千二百三十四"))\n'
             '打印(中文.读中文数字("一万零一"))\n'
             '打印(中文.读中文数字("十"))\n'
             '打印(中文.读中文数字("壹佰贰拾叁"))\n')
    assert 出.returncode == 0, 出.stderr
    assert 出.stdout.splitlines() == ["1234", "10001", "10", "123"], 出.stdout


def test_金额大写():
    出 = _跑('导入 中文\n打印(中文.金额大写(1234.56))\n'
             '打印(中文.金额大写(100))\n'
             '打印(中文.金额大写(0))\n'
             '打印(中文.金额大写(0.05))\n'
             '打印(中文.金额大写(1234567.89))\n')
    assert 出.returncode == 0, 出.stderr
    assert 出.stdout.splitlines() == [
        "壹仟贰佰叁拾肆元伍角陆分",
        "壹佰元整",
        "零元整",
        "零元零伍分",          # 有分无角：那个「零」不能省
        "壹佰贰拾叁万肆仟伍佰陆拾柒元捌角玖分",
    ], 出.stdout


def test_中文数字_四个执行器逐字一致():
    """新增的模块必须四执行器一致 —— 这是 `--全部执行器` 那个开关存在的意义。"""
    from oracle.jishi.engines import 全跑, 对比, 引擎顺序  # noqa: PLC0415

    源 = ('导入 中文\n打印(中文.中文数字(1234567))\n'
          '打印(中文.金额大写(1234.56))\n')
    结果 = 全跑(源, "t.jsh")
    可用 = [n for n in 引擎顺序 if 结果[n]["ok"]]
    assert len(可用) >= 2, "可用执行器不足"
    一致, 不同 = 对比(结果)
    assert 一致, f"这些执行器输出不同：{不同}"
    assert "一百二十三万四千五百六十七" in 结果[可用[0]]["out"]
    # M382：自举前端不展开基石库层「中文」→ 如实标「不可用（已知边界）」，不算不一致
    assert 结果["自举前端"]["ok"] is False and "已知边界" in 结果["自举前端"]["备注"]
