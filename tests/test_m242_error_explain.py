# -*- coding: utf-8 -*-
"""M242 · I3：`jishi 解释 <错误码>` —— 错误码的完整说明。

📌 **为什么值得单做一条**：报错现场的 `message` 只说「这一次错在哪」，
但人和模型常常还要问「这个码**一般**意味着什么、什么写法会撞上、怎么绕」。
47 个码全写详解不现实，所以**挑最常撞的写透**，其余的给 `title` 明细表里没有的
明确说「还没写详细说明」—— **不假装都写全了**。
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _解释(码: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", "解释", 码],
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=120, cwd=str(ROOT))


def test_解释_常见错误码(tmp_path):
    出 = _解释("E2002")
    assert 出.returncode == 0, 出.stderr
    文 = 出.stdout
    assert "E2002" in 文 and "类型错误" in 文, 文
    for 段 in ("【为什么】", "【正例】", "【反例】", "【修法】"):
        assert 段 in 文, f"少了 {段}：\n{文}"


def test_解释_小写也认(tmp_path):
    assert _解释("e0301").returncode == 0
    assert "找不到这个名字" in _解释("e0301").stdout


def test_解释_未知码给1(tmp_path):
    出 = _解释("E9999")
    assert 出.returncode == 1, 出.stdout
    assert "没有错误码" in 出.stderr


def test_解释_没写详解的码也说得诚实(tmp_path):
    """明细表里没写的码：给 `title` + 一句「还没写详细说明」，**不编内容**。"""
    # E0100（词法错误）是有 title 但没写详解的
    出 = _解释("E0100")
    assert 出.returncode == 0, 出.stderr
    assert "词法错误" in 出.stdout
    assert "还没有写详细说明" in 出.stdout, 出.stdout


def test_解释里的正例真能跑(tmp_path):
    """🔴 判据自己的判据：说明里给的**正例必须真能跑** —— 不然就是教错人。"""
    from oracle.jishi.errors import 错误码详解  # noqa: PLC0415

    试过 = 0
    for 码, 条 in 错误码详解.items():
        源 = 条.get("正例")
        if not 源:
            continue
        试过 += 1
        文件 = tmp_path / f"pos-{码}-{os.getpid()}.jsh"
        文件.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=str(tmp_path))
        assert r.returncode == 0, (
            f"{码} 的【正例】跑不过 —— 这等于在文档里教错东西：\n{源}\n"
            f"{r.stdout}{r.stderr}")
    assert 试过 >= 8, f"只验了 {试过} 条正例，太少了"


def test_解释里的反例真会撞那个码(tmp_path):
    """反例要**真的撞出那个码**（不是随便一段错代码）。"""
    from oracle.jishi.errors import 错误码详解  # noqa: PLC0415

    试过 = 0
    for 码, 条 in 错误码详解.items():
        源 = 条.get("反例")
        if not 源 or 码 not in ("E0203", "E0301", "E2002", "E0201"):
            continue
        试过 += 1
        文件 = tmp_path / f"neg-{码}-{os.getpid()}.jsh"
        文件.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=str(tmp_path))
        全 = r.stdout + r.stderr
        assert r.returncode != 0, f"{码} 的反例居然能跑过：\n{源}"
        assert 码 in 全, f"{码} 的反例撞出来的是别的码：\n{源}\n{全[:300]}"
    # ⚠️ E0102（tab/空格混用）不在里面：它的「反例」很难写得确定会撞
    #    （tab 恰好 4 宽时与 4 空格同级，不报错）—— 宁可少验，不留假红。
    assert 试过 >= 4, f"只验了 {试过} 条反例"
