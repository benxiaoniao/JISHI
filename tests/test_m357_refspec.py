# -*- coding: utf-8 -*-
"""M357 · 特化 ②：引用类型快路径（列表/字典/文本/记录/实例/闭包）。

判据照路径图 §27.2 与 `docs/执行架构.md` §5：
- 每类至少一组正反例（类型突变/多态/边界）差分通过：默认（旧 JIT 引用快路径 +
  解释器快路径）与 `--不用jit`（纯解释器，仍带解释器快路径）stdout/stderr/退出码
  逐字节相同，且关键输出钉死字面量；
- 旧 JIT 新覆盖的形状在 `JISHI_JIT=调试` 下确有「编好了」：死遍历只计数（列表/文本）、
  文本原地追加/切片/下标/比较/长度、字典整数键读写/长度、文本列表/布尔列表构建、
  实例简单 getter 字段提升；
- 守卫/回退：类型突变、键超 i64、非简单 getter、字段非整数、多态接收者、字典写后
  溢出触发的真实去优化（`字典撤销` 回滚 + 解释器重跑）输出/错误逐字节同；
- 错误与 `--json-errors`：文本/列表下标越界、字典缺键、记录缺字段、实例缺属性、
  除零（含部分字典写）——默认与解释器逐字节同；
- 开关矩阵：`JISHI_JIT=0` / `--不用jit` / `JISHI_NO_TIER1=1` / `JISHI_NO_TIER2=1`；
  旧 JIT 默认阈值 64（10 圈不编、200 圈编）；内建 `文本`/`长度` 被遮蔽时守卫回退；
- 分配/内存：文本切片单次分配（解释器快路径）；自举整编分配实测登记（D214）；
- 性能（计时节）：19 场景固定规模几何 vs M349 基线；如实打印，未达路径图 2.8×
  闸门时在 D214 记录差距（本文件只钉「不退化 + 如实打印」）；
- 文档 / D214 / 路径图 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import json
import os
import platform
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
有后端 = pytest.mark.skipif(not 是后端平台, reason="旧 JIT 仅支持 x86-64 / AArch64 后端平台")

_清 = ("JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2", "JISHI_TIER2_THRESHOLD",
       "JISHI_FORCE_DEOPT", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_NO_AOT", "JISHI_IR",
       "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in _清:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 60):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写并跑(源: str, tmp: Path, 名: str = "s.jsh", extra: dict | None = None,
            args: list[str] | None = None):
    p = tmp / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return _跑([*(args or []), p.name], tmp, _env(extra))


def _差分(源: str, tmp: Path, 名: str = "s.jsh", 期望: str | None = None,
          args: list[str] | None = None):
    """默认（JIT 快路径）vs `--不用jit` 逐字节同；可选钉死期望输出。"""
    a = _写并跑(源, tmp, 名, args=args)
    b = _跑(["--不用jit", *(args or []), 名], tmp, _env())
    assert a == b, (
        f"{名} 默认与解释器不一致：\n  默认 {a[0]} {a[1][:200]!r} {a[2][:300]!r}\n"
        f" 解释 {b[0]} {b[1][:200]!r} {b[2][:300]!r}"
    )
    if 期望 is not None:
        assert a[1].decode("utf-8", "replace").strip() == 期望.strip(), (
            f"{名} 输出不符：{a[1]!r}"
        )
    return a


def _调试(源: str, tmp: Path, 名: str = "d.jsh"):
    r = _写并跑(源, tmp, 名, extra={"JISHI_JIT": "调试"})
    lines = [l for l in r[2].decode("utf-8", "replace").splitlines() if l.startswith("[jit")]
    return r, lines


# ---------------------------------------------------------------------------
# 一、文本：拼接 / 切片 / 比较 / 下标 / 遍历 / 类型回退
# ---------------------------------------------------------------------------

def test_文本快路径_拼接切片比较下标(tmp_path: Path):
    _差分("""
令 s = ""
令 i = 0
当 i < 200：
    s = s + "字"
    i = i + 1
令 t = s
s = s + "尾"
令 u = s
s = s + s
打印(长度(s), 长度(t), 长度(u), t == "字" * 200, u == "字" * 201, s[0:3] == "字")
""", tmp_path, "拼接.jsh", 期望="402 200 201 真 假 假")

    _差分("""
令 甲 = "一二三四五六七八九十"
令 和 = 0
令 i = 0
当 i < 200：
    和 = 和 + 长度(甲[2:7]) + 长度(甲[-3:]) + 长度(甲[8:100]) + 长度(甲[5:5])
    i = i + 1
打印(和, 甲[2:7], 甲[-3:], 甲[8:100], 甲[5:5] == "", 甲[1:8:2])
""", tmp_path, "切片.jsh", 期望="2000 三四五六七 八九十 九十 真 二四六八")

    _差分("""
令 甲 = "abc"
令 计 = 0
令 i = 0
当 i < 200：
    如果 甲 == "abc"：
        计 = 计 + 1
    如果 甲 != "abd"：
        计 = 计 + 1
    如果 甲 < "abd"：
        计 = 计 + 1
    如果 甲 > "abb"：
        计 = 计 + 1
    如果 甲 <= "abc"：
        计 = 计 + 1
    如果 甲 >= "abc"：
        计 = 计 + 1
    i = i + 1
打印(计)
令 中 = "一"
令 计2 = 0
如果 中 == "一"：
    计2 = 计2 + 1
如果 中 < "二"：
    计2 = 计2 + 1
如果 "😀" > "😁"：
    计2 = 计2 + 100
打印(计2)
""", tmp_path, "比较.jsh", 期望="1200\n2")

    _差分("""
令 甲 = "一二三四五"
令 和 = 0
令 i = 0
当 i < 200：
    令 j = i % 5
    和 = 和 + 长度(甲[j]) + 长度(甲[-j - 1])
    i = i + 1
打印(和)
""", tmp_path, "下标.jsh", 期望="400")

    _差分("""
函数 取(字, i)：
    返回 字[i]
打印(取("一二三", 0))
尝试：
    打印(取("一二三", 5))
捕获 索引错误 为 e：
    打印("oob1")
尝试：
    打印(取("一二三", -4))
捕获 索引错误 为 e：
    打印("oob2")
""", tmp_path, "下标越界.jsh", 期望="一\noob1\noob2")

    # 切片/下标赋值给文本槽（与源槽别名）：每次都应正确切（`JStr::子串` 一次分配）
    _差分("""
令 甲 = "abcdefghij"
令 i = 0
当 i < 100：
    甲 = 甲[1:9]
    i = i + 1
打印(甲, 长度(甲))
""", tmp_path, "切片别名.jsh", 期望=" 0")


def test_文本遍历_长短与守卫(tmp_path: Path):
    _差分("""
令 甲 = "一二三四五"
令 计 = 0
令 轮 = 0
当 轮 < 30：
    遍历 字 在 甲：
        计 = 计 + 1
    轮 = 轮 + 1
打印(计)
令 长 = "一二三四五六七八九十"
令 计2 = 0
遍历 i 在 范围(100)：
    遍历 字 在 长：
        计2 = 计2 + 1
打印(计2)
""", tmp_path, "遍历文本.jsh", 期望="150\n1000")

    _差分("""
令 甲 = "aaa"
函数 跑(n)：
    令 s = ""
    遍历 i 在 范围(n)：
        s = s + 甲
    返回 s
打印(跑(100))
甲 = 7
尝试：
    打印(跑(100))
捕获 类型错误 为 e：
    打印("type")
打印("done")
""", tmp_path, "文本突变.jsh",
          期望="a" * 300 + "\ntype\ndone")


def test_文本内建被遮蔽时守卫回退(tmp_path: Path):
    _差分("""
令 文本 = 5
函数 跑(n)：
    令 s = ""
    遍历 i 在 范围(n)：
        s = s + "a"
    返回 s
打印(长度(跑(100)))
""", tmp_path, "文本遮蔽.jsh", 期望="100")
    _差分("""
令 长度 = 5
函数 跑(n)：
    令 c = 0
    遍历 i 在 范围(n)：
        c = c + 1
    返回 c
打印(跑(100))
""", tmp_path, "长度遮蔽.jsh", 期望="100")


# ---------------------------------------------------------------------------
# 二、列表
# ---------------------------------------------------------------------------

def test_列表快路径_读写追加与死遍历(tmp_path: Path):
    _差分("""
令 列 = []
令 i = 0
当 i < 300：
    列.追加(i * 2)
    i = i + 1
列[10] = 99
令 和 = 0
遍历 v 在 列：
    和 = 和 + v
打印(长度(列), 列[0], 列[10], 列[-1], 和)
""", tmp_path, "列表.jsh", 期望="300 0 99 598 89779")

    _差分("""
令 真们 = []
令 文们 = []
令 i = 0
当 i < 120：
    真们.追加(i % 2 == 0)
    文们.追加("值" + 文本(i))
    i = i + 1
令 计 = 0
令 轮 = 0
当 轮 < 3：
    遍历 v 在 真们：
        计 = 计 + 1
    遍历 v 在 文们：
        计 = 计 + 1
    轮 = 轮 + 1
打印(计)
""", tmp_path, "布尔文本列表.jsh", 期望="720")

    # 遍历中修改列表（追加可见、删除会跳元素）：不能因 JIT 快照而给错答案
    _差分("""
令 甲 = []
令 i = 0
当 i < 5：
    甲.追加(i)
    i = i + 1
令 计 = 0
遍历 v 在 甲：
    如果 v < 5：
        甲.追加(v + 10)
    计 = 计 + 1
打印(计, 长度(甲))
""", tmp_path, "遍历中改.jsh", 期望="10 10")

    a = _写并跑("""
令 列 = [1, 2, 3]
打印(列[9])
""", tmp_path, "列表越界.jsh")
    b = _跑(["--不用jit", "列表越界.jsh"], tmp_path, _env())
    assert a == b and a[0] != 0


# ---------------------------------------------------------------------------
# 三、字典
# ---------------------------------------------------------------------------

def test_字典快路径_整数键读写长度(tmp_path: Path):
    _差分("""
令 字 = {}
令 i = 0
当 i < 300：
    字[i] = i * i
    i = i + 1
令 和 = 0
令 轮 = 0
当 轮 < 3：
    i = 0
    当 i < 300：
        和 = 和 + 字[i]
        i = i + 1
    轮 = 轮 + 1
打印(长度(字), 字[0], 字[7], 字[299], 和)
""", tmp_path, "字典.jsh", 期望="300 0 49 89401 26865150")

    _差分("""
令 字 = {"甲": 1, "乙": 2}
令 和 = 0
遍历 i 在 范围(200)：
    字["甲"] = 字["甲"] + 1
    字["丙"] = i
    和 = 和 + 字["乙"]
打印(字["甲"], 字["丙"], 和, 长度(字))
""", tmp_path, "字典文本键.jsh", 期望="201 199 400 3")

    _差分("""
函数 写(字, n)：
    令 i = 0
    当 i < n：
        字[i - 50] = i / 2
        i = i + 1
    返回 长度(字)
令 字 = {}
打印(写(字, 200), 字[-50], 字[0], 字[149])
""", tmp_path, "字典负键浮点值.jsh")

    # 键超出 i64 / 非 i64：守卫或助手回退，结果与解释器一致
    _差分("""
函数 写(字, 大)：
    令 i = 0
    当 i < 100：
        字[大 + i] = i
        i = i + 1
    返回 长度(字)
令 字 = {}
打印(写(字, 100000000000000000000), 字[100000000000000000000])
""", tmp_path, "字典大键.jsh")

    a = _写并跑("""
令 字 = {0: 7}
打印(字[5])
""", tmp_path, "字典缺键.jsh")
    b = _跑(["--不用jit", "字典缺键.jsh"], tmp_path, _env())
    assert a == b and a[0] != 0


def test_字典写后溢出_真实去优化与回滚(tmp_path: Path):
    """JIT 里写了一批字典键后整数乘法溢出 → 真实去优化 + 撤销回滚 + 解释器重跑。"""
    源 = """
函数 算(n, 字)：
    令 i = 0
    令 累 = 100
    当 i < n：
        字[i] = i * 3
        累 = 累 * 3 // 2
        i = i + 1
    返回 1
令 字 = {}
尝试：
    算(300, 字)
捕获 运行期错误 为 e：
    打印("caught")
打印(长度(字), 字.包含(299), 字.包含(长度(字) - 1))
"""
    r, lines = _调试(源, tmp_path, "字典回滚.jsh")
    assert any("编好了" in l and "字典" in l for l in lines), lines[:5]
    assert any("去优化" in l for l in lines), lines[:8]
    _差分(源, tmp_path, "字典回滚2.jsh", 期望=f"caught\n{r[1].decode().strip().splitlines()[-1]}")


# ---------------------------------------------------------------------------
# 四、记录 / 实例 / 闭包
# ---------------------------------------------------------------------------

def test_记录字段与实例getter(tmp_path: Path):
    _差分("""
记录 点：
    甲
    乙
令 p = 点(1, 2)
令 q = p.改(甲=10)
令 s = 0
遍历 i 在 范围(200)：
    s = s + p.甲 + p.乙 + q.甲
打印(s, p, q, q.乙)
尝试：
    打印(p.丙)
捕获 类型错误 为 e：
    打印("no field")
""", tmp_path, "记录.jsh",
          期望="2600 点(甲=1, 乙=2) 点(甲=10, 乙=2) 2\nno field")

    # 实例 getter：函数内循环（CALLM_FF 局部接收者）→ 字段值提升；字段改了再调要用新值
    源 = """
类 计数器：
    函数 初始化(自己, 起)：
        自己.值 = 起
    函数 取(自己)：
        返回 自己.值
令 c = 计数器(3)
函数 跑(c, n)：
    令 s = 0
    遍历 i 在 范围(n)：
        s = s + c.取()
    返回 s
打印(跑(c, 200))
c.值 = 7
打印(跑(c, 200))
"""
    _差分(源, tmp_path, "实例.jsh", 期望="600\n1400")
    _, lines = _调试(源, tmp_path, "实例调试.jsh")
    assert any("编好了" in l and "实例" in l for l in lines), lines[:5]

    # 非简单 getter（有副作用/多语句）→ 不内联，走解释器也一致
    _差分("""
类 计数器：
    函数 初始化(自己, 起)：
        自己.值 = 起
    函数 取(自己)：
        令 x = 自己.值 + 1
        返回 x
令 c = 计数器(3)
函数 跑(c, n)：
    令 s = 0
    遍历 i 在 范围(n)：
        s = s + c.取()
    返回 s
打印(跑(c, 200))
""", tmp_path, "实例非getter.jsh", 期望="800")

    # 字段非整数 / 字段遮蔽方法 → 回退解释器（或报它自己的错），与解释器一致
    _差分("""
类 盒：
    函数 初始化(自己, 文)：
        自己.文 = 文
    函数 取(自己)：
        返回 自己.文
令 b = 盒("甲")
打印(b.取())
""", tmp_path, "实例文本字段.jsh", 期望="甲")

    _差分("""
类 C：
    函数 初始化(自己)：
        自己.值 = 1
    函数 取(自己)：
        返回 自己.值
令 c = C()
打印(c.取())
c.取 = 5
尝试：
    打印(c.取())
捕获 为 e：
    打印("shadowed")
""", tmp_path, "实例遮蔽.jsh", 期望="1\nshadowed")

    # 多态接收者：同一函数循环交替两种类的 getter（不同字段名）
    _差分("""
类 甲类：
    函数 初始化(自己, 数)：
        自己.甲值 = 数
    函数 取(自己)：
        返回 自己.甲值
类 乙类：
    函数 初始化(自己, 数)：
        自己.乙值 = 数
    函数 取(自己)：
        返回 自己.乙值
函数 跑(c, n)：
    令 s = 0
    遍历 i 在 范围(n)：
        s = s + c.取()
    返回 s
打印(跑(甲类(2), 150), 跑(乙类(5), 150))
""", tmp_path, "实例多态.jsh", 期望="300 750")


def test_闭包单元捕获(tmp_path: Path):
    _差分("""
函数 造():
    令 状态 = [0]
    函数 加():
        状态[0] = 状态[0] + 1
        返回 状态[0]
    函数 读():
        返回 状态[0]
    返回 [加, 读]
令 对 = 造()
令 s = 0
遍历 i 在 范围(200)：
    s = s + 对[0]()
打印(s, 对[1]())
""", tmp_path, "闭包.jsh", 期望="20100 200")


# ---------------------------------------------------------------------------
# 五、错误逐字节同（含 --json-errors）
# ---------------------------------------------------------------------------

def test_错误行为逐字节同含json(tmp_path: Path):
    cases = {
        "错误_文本越界": '令 a = "abc"\n打印(a[9])\n',
        "错误_列表越界": '令 a = [1, 2]\n打印(a[5])\n',
        "错误_字典缺键": '令 d = {1: 2}\n打印(d[9])\n',
        "错误_记录缺字段": '记录 点：\n    甲\n令 p = 点(1)\n打印(p.乙)\n',
        "错误_实例缺属性": '类 C：\n    函数 取(自己)：\n        返回 自己.值\n令 c = C()\n打印(c.取())\n',
        "错误_除零": '函数 算()：\n    令 x = 1 // 0\n    返回 x\n算()\n',
        "错误_除零字典写": '函数 算(字)：\n    令 i = 0\n    当 i < 80：\n        字[i] = i\n        i = i + 1\n    令 x = 1 // 0\n    返回 x\n令 字 = {}\n算(字)\n',
    }
    for 名, 源 in cases.items():
        for args in ([], ["--json-errors"]):
            a = _写并跑(源, tmp_path, 名 + ".jsh", args=args)
            b = _跑(["--不用jit", *args, 名 + ".jsh"], tmp_path, _env())
            assert a == b and a[0] != 0, f"{名} {args} 不一致：{a} vs {b}"


# ---------------------------------------------------------------------------
# 六、开关矩阵与阈值
# ---------------------------------------------------------------------------

def test_开关矩阵与热度阈值(tmp_path: Path):
    源 = """
函数 跑(n)：
    令 s = ""
    遍历 i 在 范围(n)：
        s = s + "字"
    返回 s
打印(长度(跑(200)))
"""
    p = tmp_path / "开关.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    基 = _跑(["--不用jit", p.name], tmp_path, _env())
    assert 基[0] == 0 and 基[1].strip() == b"200"
    for args, extra in (
        ([p.name], {"JISHI_JIT": "0"}),
        ([p.name], {"JISHI_NO_TIER1": "1"}),
        ([p.name], {"JISHI_NO_TIER2": "1"}),
        ([p.name], {"JISHI_JIT": "调试"}),
    ):
        r = _跑(args, tmp_path, _env(extra))
        assert r[0] == 基[0] and r[1] == 基[1], (extra, r[:2])

    # 默认阈值 64：10 圈不编；200 圈编
    p10 = tmp_path / "阈值10.jsh"
    p10.write_text(源.replace("跑(200)", "跑(10)"), encoding="utf-8", newline="\n")
    r10 = _跑([p10.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert "编好了" not in r10[2].decode("utf-8", "replace"), r10[2][:300]
    r200 = _跑([p.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert "编好了" in r200[2].decode("utf-8", "replace"), r200[2][:300]

    # 关闭 JIT 时调试输出里不应有 compile 行
    r0 = _跑([p.name], tmp_path, _env({"JISHI_JIT": "0", "JISHI_JIT_DEBUG": "1"}))
    assert "编好了" not in r0[2].decode("utf-8", "replace")


def test_各引用形状JIT确实编好了(tmp_path: Path):
    cases = {
        "文本拼接.jsh": """
令 s = ""
遍历 i 在 范围(200)：
    s = s + "字"
打印(长度(s))
""",
        "文本比较.jsh": """
令 甲 = "abc"
令 计 = 0
遍历 i 在 范围(200)：
    如果 甲 == "abc"：
        计 = 计 + 1
打印(计)
""",
        "文本下标.jsh": """
令 甲 = "一二三四五"
令 和 = 0
遍历 i 在 范围(200)：
    和 = 和 + 长度(甲[i % 5])
打印(和)
""",
        "文本切片.jsh": """
令 甲 = "一二三四五六七八九十"
令 和 = 0
遍历 i 在 范围(200)：
    和 = 和 + 长度(甲[2:7])
打印(和)
""",
        "字典.jsh": """
令 字 = {}
遍历 i 在 范围(200)：
    字[i] = i * 2
打印(长度(字))
""",
        "字典查.jsh": """
令 字 = {}
遍历 i 在 范围(100)：
    字[i] = i * 2
令 和 = 0
遍历 i 在 范围(100)：
    和 = 和 + 字[i]
打印(和)
""",
        "死遍历.jsh": """
令 甲 = []
遍历 i 在 范围(100)：
    甲.追加(i % 2 == 0)
令 计 = 0
遍历 v 在 甲：
    计 = 计 + 1
打印(计)
""",
    }
    for 名, 源 in cases.items():
        r, lines = _调试(源, tmp_path, 名)
        assert r[0] == 0, r[2][:200]
        assert any("编好了" in l for l in lines), (名, lines[:5])


# ---------------------------------------------------------------------------
# 七、性能：19 场景固定规模（计时节）+ 分配口径登记
# ---------------------------------------------------------------------------

@pytest.mark.计时
def test_性能_19场景固定规模(tmp_path: Path):
    """按 M349 落盘的固定重复次数跑基石，与基线 `cpython_ms` 对算比值。"""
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
        倍 = float(项["cpython_ms"]) / dt
        倍们.append(倍)
        if 倍 < float(项["倍数"]) * 0.80:
            低们.append((名, round(倍, 2), 项["倍数"]))
    几何 = 1.0
    for x in 倍们:
        几何 *= max(x, 1e-6)
    几何 **= 1.0 / len(倍们)
    print(f"19 场景固定规模几何 {几何:.2f}×（M349 基线 {基几何:.2f}×；路径图 M357 闸门 2.8×）")
    assert not 低们, f"有单项明显低于 M349 基线：{低们}"
    assert 几何 >= 基几何 * 1.8, f"19 场景几何未改善：{几何:.2f}×"


def test_分配削减_文本切片单次分配():
    """可选口径：带 vmprofile 的宿主存在时才量（CI 不构建剖面宿主）。"""
    剖面 = ROOT / "rust" / "target" / "profile" / "release" / (
        "jishi-rs.exe" if os.name == "nt" else "jishi-rs")
    if not 剖面.is_file():
        pytest.skip("没有剖面宿主（--features vmprofile 另编的一份）")
    d = Path(tempfile.mkdtemp(prefix="m357_alloc_"))
    try:
        量 = {}
        for 名, 体 in (("切片", "和 = 和 + 长度(甲[2:7])"), ("不切", "和 = 和 + 长度(甲)")):
            p = d / f"{名}.jsh"
            p.write_text(f"""
令 甲 = "一二三四五六七八九十"
令 和 = 0
遍历 i 在 范围(2000)：
    {体}
打印(和)
""", encoding="utf-8", newline="\n")
            out = d / f"{名}.json"
            env = _env({"JISHI_JIT": "0", "JISHI_PROFILE_OUT": str(out)})
            r = subprocess.run([str(剖面), p.name], cwd=str(d), env=env, capture_output=True, timeout=120)
            assert r.returncode == 0, r.stderr[:200]
            if not out.is_file():
                pytest.skip("剖面宿主没写输出")
            prof = json.loads(out.read_text(encoding="utf-8"))
            量[名] = int(prof["分配"]["全堆"]["分配次数"])
        # 每圈额外分配：旧路径 BUILD_SLICE 的 Slice 盒 + `collect::<String>()` + `JStr::new`
        # 沉沉 =3；现在 `JStr::子串` 直接切字节区间 ⇒ Slice 盒 + 一次 JStr =2。
        每圈 = (量["切片"] - 量["不切"]) / 2000.0
        assert 每圈 < 2.5, f"切片每圈额外分配 {每圈:.2f} 次（预期 2 次：Slice 盒 + JStr）"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------------
# 八、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D214路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("M357 已落地", "rust/src/jit.rs", "rust/src/codegen/arm64.rs", "JISHI_JIT"):
        assert 词 in doc, f"执行架构文档缺 M357 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D214 · M357" in d
    d214 = d.split("## D214 · M357", 1)[1]
    for 词 in ("test_m357_refspec.py", "文本节点", "字典整数键", "实例", "4096", "64"):
        assert 词 in d214, f"D214 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M357" in 未发布 and "test_m357_refspec.py" in 未发布
    plan = _读("docs/路径图-0.4.2.md")
    assert "M357 ✅ 已交付" in plan or "**M357 ✅" in plan
    assert "下一站 **M358**" in plan
    rd = _读("README.md")
    assert "D214" in rd and "M357" in rd
    ag = _读("AGENTS.md")
    assert "M357 ✅ 已交付" in ag and ("下一站 **M358**" in ag or "**下一站** **M358**" in ag)
