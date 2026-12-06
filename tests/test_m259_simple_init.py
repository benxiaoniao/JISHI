# -*- coding: utf-8 -*-
"""M259 · 「简单构造器」快路径。

## 为什么有这个

埋点测出对象创建 **65% 的时间在「建帧跑 `初始化`」**（20 万次 106 ms），
而那种构造器只是几次 `自身.X = 形参` —— 不需要真帧。

`BUILD_CLASS` 用**近乎苛刻**的规则认它：`初始化` 的字节码必须只有
`LOAD_FAST 0; LOAD_FAST k; SET_ATTR 名` 三连（k 依次 1,2,3…），
别的指令一个都不许有（打印 / 条件 / 默认值 / 解包 / 闭包全都不认）。

认着了就在 `Class` 上记 `simple_init: Some(vec![字段名…])`，
`make_instance` 直接把实参写进 `fields`，不建帧。

## 判据的重点不是「快」，是「**别认错**」

⭐ 认错的代价是**语义错**（构造器的副作用被跳过）；漏认只是慢一点。
所以下面一半的用例都在验「复杂构造器仍然走慢路径、行为完全正确」。
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(源: str, tmp_path) -> tuple[str, str, int]:
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    r = subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, cwd=str(tmp_path))
    return r.stdout, r.stderr, r.returncode


def test_简单构造器的字段都对(tmp_path):
    """最简形态：只有赋值，没有别的。"""
    源 = """\
类 点：
    函数 初始化(自身, x, y)：
        自身.x = x
        自身.y = y

令 p = 点(3, 4)
打印(p.x, p.y)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert 出.strip() == "3 4", 出[:200]


def test_构造器里的副作用不能丢(tmp_path):
    """🔴 **最重要的一条**：构造器里如果有打印，快路径**必须**不认它。

    这条是「认错就完蛋」的现场 —— 如果 `BUILD_CLASS` 的规则宽松了一点
    （比如只看前半段像赋值就放行），这里的 `构造中` 就打印不出来了。
    """
    源 = """\
类 甲：
    函数 初始化(自身, x)：
        自身.x = x
        打印("构造中")

甲(1)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert "构造中" in 出, f"构造器的副作用被跳过了：{出[:300]}"


def test_条件分支的构造器要正确(tmp_path):
    """`如果` 在构造器里 ⇒ 不认（但行为必须对）。"""
    源 = """\
类 乙：
    函数 初始化(自身, n)：
        如果 n > 0：
            自身.符号 = "正"
        否则：
            自身.符号 = "非正"

打印(乙(1).符号, 乙(-1).符号)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert 出.strip() == "正 非正", 出[:200]


def test_默认参数的构造器不认但行为对(tmp_path):
    """默认参数 ⇒ `Func.defaults` 非空 ⇒ 不认。行为必须对。"""
    源 = """\
类 丙：
    函数 初始化(自身, x, y = 9)：
        自身.x = x
        自身.y = y

令 a = 丙(1)
令 b = 丙(1, 2)
打印(a.x, a.y, b.x, b.y)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert 出.strip() == "1 9 1 2", 出[:200]


def test_实参个数不对要报错(tmp_path):
    """实参个数与字段数不符 ⇒ 快路径不接（`if args.len() == 字段们.len()`），
    交给正常调用去报「实参个数对不上」那类错。"""
    源 = """\
类 丁：
    函数 初始化(自身, x, y)：
        自身.x = x
        自身.y = y

丁(1)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 != 0, f"少给一个实参居然成功了：{出[:300]}"


def test_快慢两条路造出来的对象一样(tmp_path):
    """同一个类，一次走快路径（正好这么多实参）、一次不会 —— 结果必须一致。

    ⚠️ 这里没法真的「强制走慢路径」，所以换个角度：**同一个类的多个实例**
    用不同实参造，字段值必须各自独立、且都对。
    """
    源 = """\
类 戊：
    函数 初始化(自身, a, b, c)：
        自身.a = a
        自身.b = b
        自身.c = c

令 x = 戊(1, 2, 3)
令 y = 戊(4, 5, 6)
打印(x.a, x.b, x.c, "|", y.a, y.b, y.c)
打印(x.b + y.c)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert 出.strip().splitlines()[0] == "1 2 3 | 4 5 6", 出[:300]
    assert 出.strip().splitlines()[1] == "8", 出[:300]
