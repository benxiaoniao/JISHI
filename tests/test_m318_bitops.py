# -*- coding: utf-8 -*-
"""M318：位运算符 `& | ^ << >>` 与复合赋值 `&= |= ^= <<= >>=`。

这是 0.4.1 语言功能第一站（`docs/路径图-0.4.x.md` §15.1）。判据围绕五件事：

1. **运算符矩阵**：`& | ^` 的 0/1/-1/极值/负数二补码，`<< >>` 的负数与超长位数，
   树遍历 / Python VM / Rust VM 输出逐字节一致，且与 Python 原生整数语义相同；
2. **优先级与结合性**：`或 < 与 < 比较 < | < ^ < & < << >> < + - < * / // % < **`
   （`a + b << c` 是 `(a + b) << c`，`1 | 2 ^ 3 & 4` 是 `1 | (2 ^ (3 & 4))`）；
3. **复合赋值**：变量 / 下标 / 属性三类目标都只求值一次（带副作用的探针计数）；
4. **错误口径**：非整数操作数、负位数、超大位数，三执行器逐字一致；
5. **登记面**：`--lang-spec` 的 operators / `--ai-card`、TextMate 高亮、格式化器同步。
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path                     # noqa: E402
from oracle.jishi import ai                            # noqa: E402
from oracle.jishi import engines                        # noqa: E402
from oracle.jishi.compiler import compile_source        # noqa: E402
from oracle.jishi.errors import JishiError              # noqa: E402
from oracle.jishi.formatter import format_source        # noqa: E402
from oracle.jishi.interpreter import run_source         # noqa: E402
from oracle.jishi.vm import VM                          # noqa: E402

RUST = rust_exe_path()
need_rust = pytest.mark.skipif(not RUST.is_file(),
                               reason="Rust 宿主未构建（cargo build --release）")


def _树(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_source(源, "m318.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m318.jsh"), "m318.jsh").run()
    return buf.getvalue()


def _rust_源(tmp_path: Path, 源: str):
    p = tmp_path / "m318.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    r = subprocess.run([str(RUST), str(p)], capture_output=True, timeout=180,
                       input=b"")
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def _三引擎(源: str, tmp_path: Path) -> str:
    出 = {"树遍历": _树(源), "Python VM": _pyvm(源)}
    if RUST.is_file():
        码, 锈 = _rust_源(tmp_path, 源)
        assert 码 == 0, 锈[-2000:]
        出["Rust VM"] = 锈
    assert len(set(出.values())) == 1, f"三执行器不一致：{出}"
    return next(iter(出.values()))


# ---------------------------------------------------------------------------
# 一、运算符矩阵（& | ^ × 0/1/-1/极值/负数二补码）
# ---------------------------------------------------------------------------

_值们 = [0, 1, -1, 2, 7, -8, 255, 256, 4095, -4096,
         2 ** 62, -(2 ** 62) - 1, 2 ** 126, -(2 ** 126)]


def test_按位与或异或矩阵_三执行器一致且与Python相同(tmp_path):
    源 = "".join(
        f"打印(({a}) {op} ({b}))\n"
        for op in ("&", "|", "^")
        for a in _值们 for b in _值们)
    期望 = "".join(
        f"{eval(f'({a}) {op} ({b})')}\n"
        for op in ("&", "|", "^")
        for a in _值们 for b in _值们)
    assert _三引擎(源, tmp_path) == 期望


def test_移位矩阵_三执行器一致且负数按二补码(tmp_path):
    底们 = [-123, -1, 0, 1, 17, 255]
    # 左移结果要落在 Rust 宿主的 i128 内（255 << 100 ≈ 3.2e32，远小于 1.7e38）；
    # 右移到 200 位仍安全（Python / Rust 都给 0 或 -1）。
    用例 = ([("<<", a, n) for a in 底们 for n in (0, 1, 2, 5, 16, 63, 64, 100)]
            + [(">>", a, n) for a in 底们 for n in (0, 1, 2, 5, 16, 63, 64, 100, 200)])
    源 = "".join(f"打印(({a}) {op} ({n}))\n" for op, a, n in 用例)
    期望 = "".join(f"{eval(f'({a}) {op} ({n})')}\n" for op, a, n in 用例)
    assert _三引擎(源, tmp_path) == 期望


def test_与内建位运算结果一致(tmp_path):
    """运算符和 M36 内建必须同语义 —— 老代码不破、两条路可互相对账。"""
    表达式 = [(12, 10), (-1, 255), (2 ** 62, -(2 ** 62) - 1)]
    源 = "".join(
        f"打印(({a} & {b}) == 位与({a}, {b}), ({a} | {b}) == 位或({a}, {b}), "
        f"({a} ^ {b}) == 位异或({a}, {b}))\n"
        for a, b in 表达式)
    源 += "".join(
        f"打印((({a} << {n}) == 左移({a}, {n})), (({a} >> {n}) == 右移({a}, {n})))\n"
        for a, n in [(1, 4), (-1, 1), (255, 16), (-123, 7)])
    assert _三引擎(源, tmp_path) == "真 真 真\n" * 3 + "真 真\n" * 4


# ---------------------------------------------------------------------------
# 二、优先级与结合性
# ---------------------------------------------------------------------------

def test_优先级与结合性(tmp_path):
    用例 = [
        ("1 | 2 ^ 3 & 4", "3"),
        ("1 + 2 << 1", "6"),          # (1 + 2) << 1
        ("2 << 1 + 1", "8"),          # 2 << (1 + 1)
        ("2 ** 3 << 1", "16"),        # (2 ** 3) << 1
        ("1 << 2 * 2", "16"),         # 1 << (2 * 2)
        ("16 >> 1 >> 1", "4"),        # 左结合
        ("1 << 2 << 1", "8"),
        ("1 < 2 | 4", "真"),          # 比较比 | 松：1 < (2 | 4)
        ("1 & 2 == 0", "真"),         # (1 & 2) == 0
        ("6 & 3 == 2", "真"),
        ("非 1 & 2", "真"),           # 非 (1 & 2)
        ("1 与 3 & 1", "真"),         # 1 与 (3 & 1)
        ("0 或 4 | 1", "真"),
        ("1 | 2 与 0", "假"),         # (1 | 2) 与 0
        ("-1 & 255", "255"),
        ("-7 >> 1", "-4"),
    ]
    源 = "".join(f"打印({式})\n" for 式, _ in 用例)
    期望 = "".join(f"{值}\n" for _, 值 in 用例)
    assert _三引擎(源, tmp_path) == 期望


def test_循环里的位运算不被JIT误编(tmp_path):
    """JIT 只认 + - *，位运算必须回退解释器且结果正确（不静默给错值）。"""
    源 = (
        "令 掩 = 0\n"
        "遍历 i 在 范围(40)：\n"
        "    掩 |= 1 << (i % 17)\n"
        "    掩 ^= i & 7\n"
        "    掩 &= 65535\n"
        "打印(掩)\n"
    )
    _三引擎(源, tmp_path)


# ---------------------------------------------------------------------------
# 三、复合赋值：变量 / 下标 / 属性，目标只求值一次
# ---------------------------------------------------------------------------

def test_复合赋值_变量与目标只求值一次(tmp_path):
    源 = (
        "令 数 = 13\n"
        "数 &= 11\n打印(数)\n"
        "数 |= 8\n打印(数)\n"
        "数 ^= 3\n打印(数)\n"
        "数 <<= 2\n打印(数)\n"
        "数 >>= 1\n打印(数)\n"
        "令 次数 = 0\n"
        "函数 侧()：\n"
        "    全局 次数\n"
        "    次数 += 1\n"
        "    返回 1\n"
        "令 表 = [1, 2, 3]\n"
        "表[侧()] |= 8\n"
        "打印(次数, 表)\n"
        "类 盒：\n"
        "    函数 初始化(自身, 值)：\n"
        "        自身.值 = 值\n"
        "令 盒1 = 新建 盒(5)\n"
        "盒1.值 <<= 2\n"
        "打印(盒1.值)\n"
    )
    期望 = "9\n9\n10\n40\n20\n1 [1, 10, 3]\n20\n"
    assert _三引擎(源, tmp_path) == 期望


def test_复合赋值的目标表达式只求值一次_三执行器(tmp_path):
    """`表[f()] += v` 与 `对象.g().字段 &= v` 中 `f/g` 只跑一次。"""
    源 = (
        "令 计数 = 0\n"
        "函数 下标()：\n"
        "    全局 计数\n"
        "    计数 += 1\n"
        "    返回 0\n"
        "令 表 = [6]\n"
        "表[下标()] ^= 3\n"
        "打印(计数, 表)\n"
        "类 盒：\n"
        "    函数 初始化(自身, 值)：\n"
        "        自身.值 = 值\n"
        "令 盒1 = 新建 盒(6)\n"
        "盒1.值 &= 3\n"
        "打印(盒1.值)\n"
    )
    assert _三引擎(源, tmp_path) == "1 [5]\n2\n"


# ---------------------------------------------------------------------------
# 四、错误口径：非整数 / 负位数 / 超大位数，三执行器逐字一致
# ---------------------------------------------------------------------------

_错例 = [
    ('打印("甲" & 1)\n', "「&」需要整数，但收到「甲」（文本）"),
    ("打印(真 & 1)\n", "「&」需要整数，但收到「真」（布尔）"),
    ("打印(1.5 | 2)\n", "「|」需要整数，但收到「1.5」（小数）"),
    ("打印(精确(1) ^ 2)\n", "「^」需要整数，但收到「1」（精确小数）"),
    ("打印(1 & 空)\n", "「&」需要整数，但收到「空」（空）"),
    ("打印(1 << -1)\n", "「<<」的位数不能是负数（收到 -1）"),
    ("打印(1 >> 1.5)\n", "「>>」需要整数，但收到「1.5」（小数）"),
    ("打印(1 << 2000000)\n", "「<<」的位数太大（收到 2000000，上限 1000000）"),
    ("打印(1 >> 2000000)\n", "「>>」的位数太大（收到 2000000，上限 1000000）"),
]


@pytest.mark.parametrize("源,要含", _错例, ids=[x[1] for x in _错例])
def test_错误文案三执行器一致(tmp_path, 源, 要含):
    结果 = engines.全跑(源, "m318.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        p = tmp_path / "m318.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        出们 = []
        for cmd in ([str(RUST), p.name],
                    [sys.executable, "-m", "oracle.jishi.cli", p.name]):
            r = subprocess.run(cmd, capture_output=True, timeout=180,
                               input=b"", cwd=str(tmp_path))
            assert r.returncode != 0
            出们.append(r.stderr.decode("utf-8", "replace"))
        assert 出们[0] == 出们[1], f"整段报错渲染不一致：\n{出们}"


@need_rust
def test_rust左移溢出明确报错_不静默回绕(tmp_path):
    """M318 顺带修：`左移(1, 127)` / `1 << 127` 以前在 Rust 宿主静默回绕成负数。

    文档口径是「整数到 i128 就到边界，越界明确报错，不静默截断」。Python 宿主
    仍支持更大整数（既有平台边界），这里只钉 Rust 宿主不再给错值。
    """
    源 = "打印(左移(1, 127))\n"
    码, 出 = _rust_源(tmp_path, 源)
    assert 码 != 0 and "超出整数范围" in 出, 出
    源2 = "打印(1 << 127)\n"
    码2, 出2 = _rust_源(tmp_path, 源2)
    assert 码2 != 0 and "超出整数范围" in 出2, 出2
    # 边界内仍正确
    assert _三引擎("打印(1 << 126, 左移(1, 60))\n", tmp_path) == \
        "85070591730234615865843651857942052864 1152921504606846976\n"


# ---------------------------------------------------------------------------
# 五、登记面：lang-spec / ai-card / 高亮 / 格式化
# ---------------------------------------------------------------------------

def test_lang_spec与语言卡包含新运算符():
    spec = ai.build_lang_spec()
    二元 = {row["op"]: row for row in spec["operators"]["binary"]}
    for op in ("&", "|", "^", "<<", ">>"):
        assert op in 二元, f"lang-spec 缺运算符 {op}"
    # 优先级数值关系（越大越紧）
    assert 二元["或"]["precedence"] < 二元["与"]["precedence"] < \
        二元["=="]["precedence"] < 二元["|"]["precedence"] < \
        二元["^"]["precedence"] < 二元["&"]["precedence"] < \
        二元["<<"]["precedence"] < 二元["+"]["precedence"] < \
        二元["*"]["precedence"] < 二元["**"]["precedence"]
    assert 二元["<<"]["precedence"] == 二元[">>"]["precedence"]
    assert 二元["&"]["name"] == "按位与"
    assert set(spec["operators"]["assign"]) == {
        "=", "+=", "-=", "*=", "/=", "//=", "%=", "**=",
        "&=", "|=", "^=", "<<=", ">>="}
    py_op = spec["python_equiv"]["operators"]
    for op in ("&", "|", "^", "<<", ">>", "&=", "|=", "^=", "<<=", ">>="):
        assert py_op[op] == op
    卡 = ai.render_ai_card()
    assert "`& | ^ << >>`" in 卡
    assert "&= |= ^= <<= >>=" in 卡


def test_textmate高亮识别新运算符():
    tm = json.loads((ROOT / "editors" / "vscode-jishi" / "syntaxes" /
                     "jishi.tmLanguage.json").read_text(encoding="utf-8"))
    pat = tm["repository"]["operators"]["patterns"][0]["match"]
    r = re.compile(pat)
    for 源, 期望 in [("a & b", "&"), ("a | b", "|"), ("a ^ b", "^"),
                     ("a << 1", "<<"), ("a >> 1", ">>"),
                     ("a &= 1", "&="), ("a |= 1", "|="), ("a ^= 1", "^="),
                     ("a <<= 1", "<<="), ("a >>= 1", ">>=")]:
        assert [m.group(0) for m in r.finditer(源)] == [期望], (源, pat)


def test_格式化器给新运算符加空格且语义不变(tmp_path):
    源 = ("令 a=12&10\na|=1\na^=2\na<<=1\na>>=1\n"
          "打印(a<<1, a>>1, 1|2^3&4, 1+2<<1)\n")
    期望 = ("令 a = 12 & 10\na |= 1\na ^= 2\na <<= 1\na >>= 1\n"
          "打印(a << 1, a >> 1, 1 | 2 ^ 3 & 4, 1 + 2 << 1)\n")
    assert format_source(源) == 期望
    assert format_source(期望) == 期望
    # Rust 宿主的格式化器也要同结果（两边各一份实现，最怕只改一边）
    if RUST.is_file():
        p = tmp_path / "fmt.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([str(RUST), "格式化", str(p)], capture_output=True,
                           timeout=120, cwd=str(ROOT))
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-1000:]
        assert r.stdout.decode("utf-8", "replace") == 期望
