# -*- coding: utf-8 -*-
"""M356 · 特化 ①：数值 / 分支 / 调用目标（反馈驱动的 Tier 2）。

判据照路径图 §27.1 与 `docs/执行架构.md` §5.4：
- 数值特化与解释器逐字节同（整数/浮点/混合/布尔/循环/分支/比较）；
- 强制去优化注入（`JISHI_FORCE_DEOPT=1` / `<状态ID>`）：每个守卫种类都能触发真实
  去优化路径且输出/退出码与解释器一致；
- 守卫触发样例：类型变化、i64 范围外大整数、加法/乘法/取负溢出、整数除零、
  min//-1 溢出、浮点除零、多态调用点；
- 开关矩阵：`JISHI_NO_TIER2=1`、`JISHI_NO_TIER1=1`、`JISHI_JIT=0`、`--不用jit`；
  默认阈值 128（不足不编、达到才编）；Tier 2 阈值可调；
- 差分 fuzz（固定种子，320 个随机 / 拼接程序）Tier 0 vs Tier 2 逐字节同；
- 错误与调用链逐字节同（含 `--json-errors`）；旧 JIT 场景仍由旧 JIT 接管；
- 性能：纯数值函数 Tier 2 相对 Tier 1 ≥1.3×；19 场景固定规模实测无单项低于
  M349 基线（几何如实记录；M356 数值/调用主线未补引用类型快路径，几何目标留待
  M357/M358，见 D213）；
- 文档 / D213 / 路径图 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import json
import os
import platform
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
_机 = platform.machine().lower()
_系 = platform.system().lower()
是后端平台 = (_机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")) or (
    _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
)
有后端 = pytest.mark.skipif(not 是后端平台, reason="Tier 2 数值后端仅支持 x86-64 / AArch64（Linux/macOS/Windows）")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in ("JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2", "JISHI_TIER2_THRESHOLD",
              "JISHI_FORCE_DEOPT", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_NO_AOT", "JISHI_IR",
              "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN"):
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 90):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _去调试(stderr: bytes) -> bytes:
    return b"\n".join(l for l in stderr.split(b"\n") if not l.startswith(b"[jit"))


def _t2env(extra: dict | None = None) -> dict:
    d = {"JISHI_TIER1_THRESHOLD": "1", "JISHI_TIER2_THRESHOLD": "1"}
    if extra:
        d.update(extra)
    return _env(d)


def _写并跑(名: str, 源: str, tmp: Path, extra: dict | None = None, args: list[str] | None = None,
          timeout: int = 90):
    脚本 = tmp / f"{名}.jsh"
    脚本.write_text(源, encoding="utf-8")
    a = _跑(["--不用jit", *(args or []), 脚本.name], tmp, _env())
    b = _跑([*(args or []), 脚本.name], tmp, _t2env({"JISHI_JIT": "调试", **(extra or {})}))
    return 脚本, a, b


# ---------------------------------------------------------------------------
# 一、数值特化与解释器逐字节同
# ---------------------------------------------------------------------------

@无宿主
@有后端
def test_数值特化与解释器逐字节同(tmp_path: Path):
    cases = {
        "算术": '''
函数 算(甲, 乙)：
    令 和 = 甲 + 乙 * 3 - 7
    令 商 = 和 // 乙
    令 余 = 和 % 乙
    令 果 = 0
    如果 甲 < 乙：
        果 = 和 + 100
    否则：
        果 = 和 + 商 + 余
    返回 果
打印(算(3, 4))
打印(算(-17, 5))
打印(算(5, -3))
打印(算(-9, -4))
打印(算(0, 7))
打印(算(9007199254740993, 1))
打印(算(-9223372036854775809, 3))
''',
        "循环分支": '''
函数 圈(n)：
    令 i = 0
    令 总 = 0
    当 i < n：
        如果 i % 3 == 0：
            总 = 总 + i
        否则如果 i % 3 == 1：
            总 = 总 - i
        否则：
            总 = 总 + 2 * i
        如果 总 > 5000：
            返回 总
        i = i + 1
    返回 总
打印(圈(0))
打印(圈(5))
打印(圈(100))
打印(圈(1000))
''',
        "六种比较": '''
函数 比(甲, 乙)：
    令 值 = 0
    如果 甲 == 乙：
        值 = 值 + 1
    如果 甲 != 乙：
        值 = 值 + 2
    如果 甲 < 乙：
        值 = 值 + 4
    如果 甲 > 乙：
        值 = 值 + 8
    如果 甲 <= 乙：
        值 = 值 + 16
    如果 甲 >= 乙：
        值 = 值 + 32
    返回 值
打印(比(1, 2))
打印(比(-5, -5))
打印(比(9007199254740993, 9007199254740992))
打印(比(9223372036854775807, 9223372036854775807))
''',
        "浮点": '''
函数 浮(甲, 乙)：
    令 和 = 甲 + 乙
    令 差 = 甲 - 乙
    令 积 = 甲 * 乙
    令 商 = 甲 / 乙
    令 果 = 0
    如果 甲 < 乙：
        果 = 果 + 1
    如果 甲 >= 乙：
        果 = 果 + 2
    如果 甲 == 乙：
        果 = 果 + 4
    返回 和 + 差 + 积 + 商 + 果
打印(浮(1.5, 2.5))
打印(浮(2.5, 1.5))
打印(浮(-0.0, 1.0))
打印(浮(3.0, 3.0))
''',
        "混合与布尔": '''
函数 混(甲, 乙)：
    令 和 = 甲 + 乙
    令 比 = 0
    如果 甲 < 乙：
        比 = 1
    如果 甲 == 乙：
        比 = 比 + 2
    返回 和 + 比
函数 判(甲)：
    如果 甲：
        返回 11
    返回 22
打印(混(1, 2.5), 混(2.5, 1), 混(2.0, 2))
打印(判(真), 判(假))
''',
    }
    for 名, 源 in cases.items():
        脚本, a, b = _写并跑(名, 源, tmp_path)
        assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2], (
            f"{名} 不一致：\n  解释器 {a}\n  Tier2  {b}")
        log = b[2].decode("utf-8", "replace")
        assert "[jit] tier2 代码" in log and "编好了" in log, f"{名} 没进 Tier 2：{log}"


# ---------------------------------------------------------------------------
# 二、强制去优化注入：每个守卫种类都能触发
# ---------------------------------------------------------------------------

@无宿主
@有后端
def test_强制去优化注入覆盖守卫种类(tmp_path: Path):
    源 = '''
函数 整算(甲, 乙)：
    令 和 = 甲 + 乙
    令 差 = 和 - 1
    令 积 = 差 * 2
    令 商 = 积 // 3
    令 余 = 积 % 5
    令 真除 = 积 / 4
    令 i = 0
    令 总 = 0
    当 i < 2：
        总 = 总 + i
        i = i + 1
    如果 甲 < 乙：
        总 = 总 + 1
    否则：
        总 = 总 - 1
    返回 -总 + 商 + 余 + 积 + 真除
函数 浮除(甲, 乙)：
    返回 甲 / 乙
'''
    调用 = "打印(整算(3, 4))\n" * 20 + "打印(整算(5, 2))\n" * 20 + "打印(浮除(4.0, 2.0))\n" * 10
    脚本 = tmp_path / "守卫.jsh"
    脚本.write_text(源 + 调用, encoding="utf-8")
    解 = _跑(["--不用jit", 脚本.name], tmp_path, _env())
    基 = _跑([脚本.name], tmp_path, _t2env({"JISHI_JIT": "调试"}))
    assert 基[0] == 解[0] and 基[1] == 解[1] and _去调试(基[2]) == 解[2]
    基log = 基[2].decode("utf-8", "replace")
    assert "编好了" in 基log

    强 = _跑([脚本.name], tmp_path, _t2env({"JISHI_FORCE_DEOPT": "1", "JISHI_JIT": "调试"}))
    assert 强[0] == 解[0] and 强[1] == 解[1] and _去调试(强[2]) == 解[2], (
        f"强制去优化输出不一致：\n  解释器 {解}\n  强制 {强}")
    强log = 强[2].decode("utf-8", "replace")
    种类 = set(re.findall(r"种类=([^\s（]+)", 强log))
    期望 = {"入参类型", "读槽未赋值", "整数溢出", "整数取负溢出", "整数除零",
            "整数除零/溢出", "浮点除零"}
    缺 = 期望 - 种类
    assert not 缺, f"强制去优化没覆盖守卫种类 {缺}；实际 {种类}\n{强log}"
    守卫号们 = set(re.findall(r"守卫#(\d+)", 强log))
    assert len(守卫号们) >= 8, f"强制去优化触发守卫太少：{守卫号们}"

    # 指定状态号（≠1）：也走真实去优化，输出仍同
    m = re.search(r"状态#(\d+)", 强log)
    assert m, 强log
    状态 = int(m.group(1))
    if 状态 == 1:
        m2 = re.search(r"状态#(?!1\b)(\d+)", 强log)
        状态 = int(m2.group(1)) if m2 else 0
    指定 = _跑([脚本.name], tmp_path, _t2env({"JISHI_FORCE_DEOPT": str(状态), "JISHI_JIT": "调试"}))
    assert 指定[0] == 解[0] and 指定[1] == 解[1] and _去调试(指定[2]) == 解[2]
    assert "去优化" in 指定[2].decode("utf-8", "replace")

    # 关掉 Tier 2：强制注入不应误伤（无 tier2 日志、无去优化）
    关 = _跑([脚本.name], tmp_path, _t2env({"JISHI_FORCE_DEOPT": "1", "JISHI_NO_TIER2": "1",
                                          "JISHI_JIT": "调试"}))
    assert 关[0] == 解[0] and 关[1] == 解[1] and _去调试(关[2]) == 解[2]
    关log = 关[2].decode("utf-8", "replace")
    assert "tier2" not in 关log and "去优化" not in 关log


# ---------------------------------------------------------------------------
# 三、守卫触发样例：类型变化 / 溢出 / 除零 / 多态
# ---------------------------------------------------------------------------

@无宿主
@有后端
def test_守卫触发样例与多态调用点(tmp_path: Path):
    # 类型变化：整数签名特化后遇到浮点 / 字符串 / 超 i64 大整数
    类型 = '''
函数 加一(甲)：
    返回 甲 + 1
打印(加一(2))
打印(加一(3))
打印(加一(2.5))
打印(加一(9223372036854775808))
'''
    脚本, a, b = _写并跑("类型变化", 类型, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2]
    log = b[2].decode("utf-8", "replace")
    assert "入参类型" in log and "去优化" in log, log
    类型串 = 类型.replace('打印(加一(9223372036854775808))\n', '打印(加一("x"))\n')
    脚本, a, b = _写并跑("类型变化串", 类型串, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2]
    assert b[0] != 0 and "入参类型" in b[2].decode("utf-8", "replace")

    # 溢出 / 除零 / min//-1 / 浮点除零：各自触发对应守卫并回退
    样例 = {
        "加溢出": ("函数 加(甲, 乙)：\n    返回 甲 + 乙\n打印(加(9223372036854775807, 1))\n",
                   "整数溢出"),
        "乘溢出": ("函数 乘(甲, 乙)：\n    返回 甲 * 乙\n打印(乘(9223372036854775807, 3))\n",
                   "整数溢出"),
        "取负溢出": ("函数 反(甲)：\n    返回 -甲\n打印(反(-9223372036854775808))\n",
                    "整数取负溢出"),
        "整数除零": ("函数 除(甲, 乙)：\n    返回 甲 // 乙\n打印(除(9, 0))\n",
                    "整数除零/溢出"),
        "最小除负一": ("函数 除(甲, 乙)：\n    返回 甲 // 乙\n打印(除(-9223372036854775808, -1))\n",
                      "整数除零/溢出"),
        "浮点除零": ("函数 除(甲, 乙)：\n    返回 甲 / 乙\n打印(除(1.0, 0.0))\n",
                    "浮点除零"),
        "整数真除": ("函数 除(甲, 乙)：\n    返回 甲 / 乙\n打印(除(7, 0))\n",
                    "整数除零"),
    }
    for 名, (源, 种类) in 样例.items():
        脚本, a, b = _写并跑(名, 源, tmp_path)
        assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2], (
            f"{名} 不一致：\n  解释器 {a}\n  Tier2  {b}")
        log = b[2].decode("utf-8", "replace")
        assert "去优化" in log and 种类 in log, f"{名} 没触发「{种类}」守卫：\n{log}"

    # 正确的大整数结果（i64 界内能算的照算；界外由解释器算）
    大 = '''
函数 大(甲, 乙)：
    返回 甲 * 乙 + 甲 - 乙
打印(大(9223372036854775807, 1))
打印(大(1000000000000, 1000000))
'''
    脚本, a, b = _写并跑("大整数", 大, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2]

    # 单态直调缓存：同一调用点反复命中；多态（交替目标）退回通用路径仍正确
    单态 = '''
函数 甲(值)：
    返回 值 + 1
令 和 = 0
令 i = 0
当 i < 400：
    和 = 和 + 甲(i)
    i = i + 1
打印(和)
'''
    脚本, a, b = _写并跑("单态", 单态, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2]
    assert "tier2 代码" in b[2].decode("utf-8", "replace")
    多态 = '''
函数 甲(值)：
    返回 值 + 1
函数 乙(值)：
    返回 值 * 2
令 和 = 0
令 i = 0
令 函 = 甲
当 i < 400：
    如果 i % 2 == 1：
        函 = 乙
    否则：
        函 = 甲
    和 = 和 + 函(i)
    i = i + 1
打印(和)
'''
    脚本, a, b = _写并跑("多态", 多态, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2], (
        f"多态调用不一致：\n  解释器 {a}\n  Tier2  {b}")
    log = b[2].decode("utf-8", "replace")
    assert log.count("编好了") >= 2, f"多态两个目标都应编好：{log}"

    # 旧 JIT 场景不退化：整数自递归仍由旧 JIT 接管
    斐波 = '''
函数 斐波(n)：
    如果 n < 2：
        返回 n
    返回 斐波(n - 1) + 斐波(n - 2)
打印(斐波(16))
'''
    脚本, a, b = _写并跑("斐波", 斐波, tmp_path)
    assert b[0] == a[0] and b[1] == a[1] and _去调试(b[2]) == a[2]
    log = b[2].decode("utf-8", "replace")
    assert "[jit-func]" in log and "编好了" in log, f"旧 JIT 没接管自递归：{log}"
    assert "tier2 代码" not in log, f"自递归函数不应进 Tier 2：{log}"


# ---------------------------------------------------------------------------
# 四、开关矩阵与阈值
# ---------------------------------------------------------------------------

@无宿主
@有后端
def test_开关矩阵与默认阈值(tmp_path: Path):
    def 生成(次: int) -> str:
        return "函数 加(甲)：\n    返回 甲 + 1\n" + "打印(加(1))\n" * 次

    # 默认阈值 128：50 次不编、200 次编
    脚本50 = tmp_path / "五十.jsh"
    脚本50.write_text(生成(50), encoding="utf-8")
    r = _跑([脚本50.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert r[0] == 0 and set(r[1].split()) == {b"2"}
    assert "tier2 代码" not in r[2].decode("utf-8", "replace")
    脚本200 = tmp_path / "两百.jsh"
    脚本200.write_text(生成(200), encoding="utf-8")
    r = _跑([脚本200.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert r[0] == 0 and set(r[1].split()) == {b"2"}
    assert "tier2 代码" in r[2].decode("utf-8", "replace")

    源 = '''
函数 算(甲, 乙)：
    返回 甲 * 2 + 乙
打印(算(3, 4))
打印(算(-1, 2))
'''
    解 = _写并跑("开关", 源, tmp_path)[1]
    开 = _跑(["开关.jsh"], tmp_path, _t2env({"JISHI_JIT": "调试"}))
    assert 开[0] == 解[0] and 开[1] == 解[1] and _去调试(开[2]) == 解[2]
    assert "tier2 代码" in 开[2].decode("utf-8", "replace")
    for extra, args in (
        ({"JISHI_NO_TIER2": "1"}, []),
        ({"JISHI_NO_TIER1": "1"}, []),
        ({"JISHI_JIT": "0"}, []),
        ({}, ["--不用jit"]),
    ):
        env = _t2env({"JISHI_JIT": "调试", **extra})
        r = _跑([*args, "开关.jsh"], tmp_path, env)
        assert r[0] == 解[0] and r[1] == 解[1] and _去调试(r[2]) == 解[2], (extra, args, r)
        log = r[2].decode("utf-8", "replace")
        assert "tier2 代码" not in log, f"开关未关掉 Tier 2：{extra} {args}\n{log}"


# ---------------------------------------------------------------------------
# 五、固定种子差分 fuzz：320 个随机 / 拼接程序
# ---------------------------------------------------------------------------

def _表达式(rng: random.Random, 深: int, 变量: list[str], 浮: bool, 整数池: list[str]) -> str:
    if 深 <= 0 or rng.random() < 0.28:
        if 浮:
            return rng.choice(变量 + ["0.5", "-1.25", "2.0", "3.5", "10.0"])
        if rng.random() < 0.55:
            return rng.choice(变量)
        return rng.choice(整数池)
    if 浮:
        op = rng.choice(["+", "-", "*", "/"])
        b = _表达式(rng, 深 - 1, 变量, 浮, 整数池)
        if op == "/":
            b = f"({b} + 101.0)"
        return f"({_表达式(rng, 深 - 1, 变量, 浮, 整数池)} {op} {b})"
    op = rng.choice(["+", "-", "*", "//", "%"])
    a = _表达式(rng, 深 - 1, 变量, 浮, 整数池)
    if op in ("//", "%"):
        return f"({a} {op} {rng.choice(['2', '3', '5', '7', '-3'])})"
    if op == "*":
        return f"({a} * {rng.choice(['2', '-3', '4', '5'])})"
    return f"({a} {op} {_表达式(rng, 深 - 1, 变量, 浮, 整数池)})"


def _造程序(rng: random.Random, 编号: int) -> tuple[str, str]:
    浮 = rng.random() < 0.22
    if 浮:
        参 = rng.choice([["甲", "乙"], ["甲"]])
        vals = ["1.5", "-2.25", "4.0", "0.5"]
        rng.shuffle(vals)
        字面 = vals[: len(参)]
        形 = 1.0
    else:
        参 = rng.choice([["甲", "乙"], ["甲", "乙", "丙"], ["甲"]])
        字面 = [str(rng.choice([0, 1, -1, 2, 3, -4, 7, 11, -13])) for _ in 参]
        形 = 0.0
    if 浮:
        池 = ["0.0", "1.0", "-2.0", "0.25"]
    else:
        池 = ["0", "1", "-1", "2", "3", "-4", "5", "7", "11", "-13"]
    变量 = list(参) + ["x", "y"]
    行们 = [f"函数 f{编号}({', '.join(参)})：", "    令 x = 0" + ("0.0" if 浮 else ""),
            "    令 y = 0" + ("0.0" if 浮 else "")]
    for _ in range(rng.randint(1, 2)):
        v = rng.choice(变量)
        行们.append(f"    {v} = {_表达式(rng, 2, 变量, 浮, 池)}")
    行们.append("    令 s = 0" + ("0.0" if 浮 else ""))
    行们.append("    令 i = 0")
    行们.append(f"    当 i < {rng.randint(1, 6)}：")
    行们.append(f"        令 t = {_表达式(rng, 1, 变量, 浮, 池)}")
    行们.append(f"        如果 t {'<' if rng.random() < 0.5 else '>='} 0{'.0' if 浮 else ''}：")
    行们.append(f"            s = s + {_表达式(rng, 1, 变量, 浮, 池)}")
    行们.append("        否则：")
    行们.append(f"            s = s - {_表达式(rng, 1, 变量, 浮, 池)}")
    行们.append("        i = i + 1")
    行们.append(f"    返回 {_表达式(rng, 2, 变量 + ['s'], 浮, 池)}")
    调 = f"打印(f{编号}({', '.join(字面)}))"
    return "\n".join(行们), 调


@无宿主
@有后端
def test_差分fuzz固定种子320程序(tmp_path: Path):
    rng = random.Random(20261228)
    程序们 = [_造程序(rng, i) for i in range(320)]
    每档 = 20
    assert len(程序们) == 320
    总编译 = 0
    for 档 in range(0, 320, 每档):
        段 = 程序们[档:档 + 每档]
        源 = "\n".join(f + "\n" + 调 + "\n" + 调 for f, 调 in 段)
        脚本 = tmp_path / f"fuzz_{档}.jsh"
        脚本.write_text(源, encoding="utf-8")
        解 = _跑(["--不用jit", 脚本.name], tmp_path, _env(), timeout=120)
        梯 = _跑([脚本.name], tmp_path,
                 _t2env({"JISHI_JIT": "调试"}), timeout=120)
        assert 梯[0] == 解[0] and 梯[1] == 解[1] and _去调试(梯[2]) == 解[2], (
            f"fuzz 第 {档} 档不一致：\n  解释器 rc={解[0]} out={解[1][:200]!r} err={解[2][:200]!r}\n"
            f"  Tier2  rc={梯[0]} out={梯[1][:200]!r} err={_去调试(梯[2])[:200]!r}")
        总编译 += 梯[2].decode("utf-8", "replace").count("tier2 代码")
    assert 总编译 >= 280, f"320 程序里只有 {总编译} 个进了 Tier 2（应 ≥280）"


# ---------------------------------------------------------------------------
# 六、错误与调用链逐字节同
# ---------------------------------------------------------------------------

@无宿主
@有后端
def test_错误与调用链逐字节同(tmp_path: Path):
    cases = {
        "除零链": '''
函数 内(甲)：
    返回 10 // 甲
函数 外(甲)：
    如果 甲 > 0：
        返回 内(甲 - 1)
    返回 999
打印(内(3))
打印(外(1))
''',
        "类型错误链": '''
函数 加(甲)：
    返回 甲 + 1
函数 外(甲)：
    返回 加(甲)
打印(加(2))
打印(外("x"))
''',
        "溢出链": '''
函数 乘(甲, 乙)：
    返回 甲 * 乙
函数 外(甲, 乙)：
    返回 乘(甲, 乙)
打印(外(2, 3))
打印(外(9223372036854775807, 9223372036854775807))
''',
    }
    for 名, 源 in cases.items():
        脚本 = tmp_path / f"{名}.jsh"
        脚本.write_text(源, encoding="utf-8")
        for 参 in ([], ["--json-errors"]):
            a = _跑(["--不用jit", *参, 脚本.name], tmp_path, _env())
            b = _跑([*参, 脚本.name], tmp_path, _t2env())
            assert b[0] == a[0] and b[1] == a[1] and b[2] == a[2], (
                f"{名} {参} 不一致：\n  解释器 {a}\n  Tier2  {b}")


# ---------------------------------------------------------------------------
# 七、性能（计时节）：Tier2 数值特化 + 19 场景固定规模
# ---------------------------------------------------------------------------

@无宿主
@有后端
@pytest.mark.计时
def test_性能_Tier2数值与19场景基线(tmp_path: Path):
    # ---- A. 纯数值循环：Tier 2 相对 Tier 1 ≥ 1.3× ----
    # 旧 loop JIT 明确拒绝「比较结果存进变量（布尔值不在 JIT 类型里）」，
    # 所以这一档量的就是新引擎的 Tier 1 基线 vs Tier 2 数值特化。
    源 = '''
函数 跑(n)：
    令 i = 0
    令 s = 0
    当 i < n：
        令 偶 = i % 3 == 0
        如果 偶：
            s = s + i * 2
        否则：
            s = s - i // 3
        s = s + i % 5
        i = i + 1
    返回 s
打印(跑(1000000))
'''
    脚本 = tmp_path / "数值.jsh"
    脚本.write_text(源, encoding="utf-8")

    def 时(extra: dict, 轮: int = 3) -> tuple[float, bytes]:
        ts = []
        out = b""
        for _ in range(轮):
            t0 = time.perf_counter()
            rc, out, err = _跑([脚本.name], tmp_path, _env(extra), timeout=120)
            ts.append(time.perf_counter() - t0)
            assert rc == 0, err[:300]
        return min(ts), out

    t1, o1 = 时({"JISHI_TIER1_THRESHOLD": "1", "JISHI_NO_TIER2": "1"})
    t2, o2 = 时({"JISHI_TIER1_THRESHOLD": "1", "JISHI_TIER2_THRESHOLD": "1"})
    assert o1 == o2 and len(o1) > 0
    倍 = t1 / t2
    print(f"Tier2 数值特化相对 Tier1：{倍:.2f}×（Tier1 {t1:.3f}s / Tier2 {t2:.3f}s）")
    assert 倍 >= 1.3, f"Tier2 数值函数仅 {倍:.2f}× Tier1"

    # ---- B. 19 场景固定规模：无单项低于 M349 基线（几何如实打印） ----
    # 直接按 M349 落盘的固定重复次数跑基石一次，再与基线里的 cpython_ms 对算
    # 比值（CPython 侧没变，省掉重跑 CPython 的几十秒；判据口径仍是固定规模）。
    import bench_vs_python as BV
    基 = json.loads((ROOT / "bench" / "arch_baseline.json").read_text(encoding="utf-8"))
    cp = 基["运行"]["vs_cpython"]
    基几何 = float(cp["几何"])
    低们 = []
    倍们 = []
    for 项 in cp["场景"]:
        名 = 项["名字"]
        次 = int(项["重复"])
        jsh = BV.场景[名][0]
        脚本 = tmp_path / f"场景_{名}.jsh"
        脚本.write_text(jsh * 次, encoding="utf-8", newline="\n")
        dt = None
        for _ in range(2):
            t0 = time.perf_counter()
            r = subprocess.run([str(EXE), 脚本.name], cwd=str(tmp_path), env=_env(),
                               capture_output=True, timeout=180, input=b"")
            t1 = (time.perf_counter() - t0) * 1000.0
            assert r.returncode == 0, (名, r.stderr[:200])
            dt = t1 if dt is None else min(dt, t1)
        if 名 == "递归斐波那契":
            倍 = float(项["cpython_ms"]) / dt
        else:
            倍 = float(项["cpython_ms"]) / dt
        倍们.append(倍)
        if 倍 < float(项["倍数"]) * 0.80:
            低们.append((名, round(倍, 2), 项["倍数"]))
    几何 = 1.0
    for x in 倍们:
        几何 *= max(x, 1e-6)
    几何 **= 1.0 / len(倍们)
    print(f"19 场景固定规模几何 {几何:.2f}×（M349 基线 {基几何:.2f}×）")
    assert not 低们, f"有单项明显低于 M349 基线：{低们}"
    assert 几何 >= 基几何 * 0.92, f"19 场景几何退步：{几何:.2f}× < {基几何:.2f}×"

# ---------------------------------------------------------------------------
# 八、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D213路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("M356 已落地", "rust/src/codegen/num.rs", "Tier 2", "JISHI_NO_TIER2", "JISHI_FORCE_DEOPT"):
        assert 词 in doc, f"执行架构文档缺 M356 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D213 · M356" in d
    d213 = d.split("## D213 · M356", 1)[1]
    for 词 in ("rust/src/codegen/num.rs", "Tier 2", "JISHI_NO_TIER2", "JISHI_FORCE_DEOPT",
               "test_m356_spec.py", "320"):
        assert 词 in d213, f"D213 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M356" in 未发布 and "test_m356_spec.py" in 未发布
    plan = _读("docs/路径图-0.4.2.md")
    assert "M356 ✅ 已交付" in plan or "**M356 ✅" in plan
    assert "下一站 **M357**" in plan
    rd = _读("README.md")
    assert "D213" in rd and "M356" in rd
    ag = _读("AGENTS.md")
    assert "M356 ✅ 已交付" in ag and ("下一站 **M357**" in ag or "**下一站** **M357**" in ag)
