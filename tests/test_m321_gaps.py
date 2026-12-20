# -*- coding: utf-8 -*-
"""M321：语言补缺包 —— 下标目标解包 · `列表.安全取` · 正则内联 flags。

0.4.1 语言功能最后一站（`docs/路径图-0.4.x.md` §15.4；设计 D177）。三件事：

1. **多目标赋值扩到下标 / 属性目标**：
   `结果[j], 结果[j+1] = 结果[j+1], 结果[j]`、`对象.字段, 列[i] = …`。
   RHS 只求值一次（整体打包再逐项解），目标从左到右求值（obj/index 到赋值那一刻
   才求值）；数目不符沿用既有解包错误；星号解包仍只收普通变量名。
2. **`列表.安全取(下标, 默认=空)`**：与下标读同口径（负下标、非整数报错），
   越界/空列表给默认值；字典已有 `获取(键, 默认)`，不另造 `字典.安全取`。
3. **正则 `(?i)` / `(?m)` 三宿主对齐**：Rust 自有引擎补上内联标志（开头全局、
   `(?im)` 连写、`(?i:...)` 作用域、`(?-i:...)` 关闭、大小写不敏感反向引用/字符类），
   错误文案与 Python 侧逐字一致。
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path                            # noqa: E402
from oracle.jishi import ai                                   # noqa: E402
from oracle.jishi import engines                              # noqa: E402
from oracle.jishi import fmt_printer                          # noqa: E402
from oracle.jishi.compiler import compile_source              # noqa: E402
from oracle.jishi.errors import JishiError                    # noqa: E402
from oracle.jishi.formatter import format_source              # noqa: E402
from oracle.jishi.interpreter import run_source               # noqa: E402
from oracle.jishi.parser import parse_source                  # noqa: E402
from oracle.jishi.vm import VM                                # noqa: E402

RUST = rust_exe_path()
need_rust = pytest.mark.skipif(not RUST.is_file(),
                               reason="Rust 宿主未构建（cargo build --release）")


def _树(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_source(源, "m321.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m321.jsh"), "m321.jsh").run()
    return buf.getvalue()


def _rust_源(tmp_path: Path, 源: str):
    p = tmp_path / "m321.jsh"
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


def _错误一致(tmp_path: Path, 源: str, 要含: str) -> None:
    """三执行器首行一致，且 Python CLI / Rust 二进制的**整段渲染**逐字一致。"""
    结果 = engines.全跑(源, "m321.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        p = tmp_path / "m321_err.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        出们 = []
        for cmd in ([str(RUST), p.name],
                    [sys.executable, "-m", "oracle.jishi.cli", p.name]):
            r = subprocess.run(cmd, capture_output=True, timeout=180,
                               input=b"", cwd=str(tmp_path))
            assert r.returncode != 0
            出们.append(r.stderr.decode("utf-8", "replace"))
        assert 出们[0] == 出们[1], f"整段报错渲染不一致：\n{出们}"


# ---------------------------------------------------------------------------
# 一、多目标赋值：下标 / 属性目标（M321-①）
# ---------------------------------------------------------------------------


def test_下标目标交换(tmp_path):
    源 = (
        "令 结果 = [1, 2, 3]\n"
        "结果[0], 结果[2] = 结果[2], 结果[0]\n"
        "打印(结果)\n"
        "令 列 = [10, 20]\n"
        "列[-1], 列[0] = 列[0], 列[-1]\n"
        "打印(列)\n"
    )
    assert _三引擎(源, tmp_path) == "[3, 2, 1]\n[20, 10]\n"


def test_属性目标与下标目标混用(tmp_path):
    源 = (
        "类 盒：\n"
        "    函数 初始化(自身)：\n"
        "        自身.甲 = 0\n"
        "        自身.乙 = 0\n"
        "令 对象 = 新建 盒()\n"
        "令 列 = [10, 20]\n"
        "对象.甲, 列[0], 对象.乙 = 列[1], 对象.甲, 99\n"
        "打印(对象.甲, 对象.乙, 列)\n"
    )
    assert _三引擎(源, tmp_path) == "20 99 [0, 20]\n"


def test_RHS只求值一次且目标从左到右(tmp_path):
    源 = (
        "令 日志 = []\n"
        "函数 记(名, 值)：\n"
        "    日志.追加(名)\n"
        "    返回 值\n"
        "令 格 = [[0, 0], [0, 0]]\n"
        "格[记(\"行0\", 0)][记(\"列0\", 0)], 格[记(\"行1\", 0)][记(\"列1\", 1)] = "
        "记(\"右甲\", 7), 记(\"右乙\", 8)\n"
        "打印(格, 日志)\n"
    )
    assert _三引擎(源, tmp_path) == (
        "[[7, 8], [0, 0]] ['右甲', '右乙', '行0', '列0', '行1', '列1']\n"
    )


def test_局部变量与下标目标混用(tmp_path):
    源 = (
        "函数 测()：\n"
        "    令 甲 = 0\n"
        "    令 列 = [1, 2]\n"
        "    甲, 列[0] = 列[1], 甲\n"
        "    返回 [甲, 列]\n"
        "打印(测())\n"
    )
    assert _三引擎(源, tmp_path) == "[2, [0, 2]]\n"


def test_解包数目不符沿用原错误(tmp_path):
    源 = "令 结果 = [1, 2]\n结果[0], 结果[1] = [1, 2, 3]\n"
    _错误一致(tmp_path, 源, "解包需要 2 个值，实际有 3 个")


def test_解析错_非法目标与星号混用(tmp_path):
    for 源, 要含 in [
        ("函数 f()：\n    返回 [1, 2]\nf(), x = 1, 2\n",
         "不能给调用的结果赋值——赋值目标只能是变量名、下标或属性"),
        ("令 列 = [1, 2]\n列[0], *余 = [3, 4]\n",
         "带星号「*」的解包只支持普通变量名，不能和下标/属性目标混用"),
        ("令 余 = 1\n余, *头, 列[0] = [1, 2, 3]\n",
         "带星号「*」的解包只支持普通变量名，不能和下标/属性目标混用"),
    ]:
        _错误一致(tmp_path, 源, 要含)


def test_解析错_数字目标(tmp_path):
    with pytest.raises(JishiError) as ei:
        parse_source("1, x = 2, 3\n", "x.jsh")
    assert ei.value.code == "E0201"
    assert "赋值目标只能是变量名、下标或属性" in ei.value.message


# ---------------------------------------------------------------------------
# 二、列表.安全取（M321-②）
# ---------------------------------------------------------------------------


def test_安全取_正例(tmp_path):
    源 = (
        "令 列 = [5, 6, 7]\n"
        "打印(列.安全取(0), 列.安全取(1), 列.安全取(-1), 列.安全取(-3))\n"
        "打印(列.安全取(3), 列.安全取(9, \"无\"), 列.安全取(-4, -1))\n"
        "令 空列 = []\n"
        "打印(空列.安全取(0), 空列.安全取(0, 0), 空列.安全取(-1))\n"
        "打印(列)\n"
    )
    assert _三引擎(源, tmp_path) == (
        "5 6 7 5\n"
        "空 无 -1\n"
        "空 0 空\n"
        "[5, 6, 7]\n"
    )


def test_安全取_不越界且默认值惰性无关(tmp_path):
    """越界才用默认值；不越界返回原对象（列表元素可以是任意值）。"""
    源 = (
        "令 列 = [\"甲\", \"乙\"]\n"
        "打印(列.安全取(0), 列.安全取(1, \"默认\"))\n"
        "打印(列.安全取(10**3, \"大\"), 列.安全取(-10**3, \"小\"))\n"
    )
    assert _三引擎(源, tmp_path) == "甲 乙\n大 小\n"


@pytest.mark.parametrize("源,要含", [
    ("令 列 = [1, 2]\n列.安全取(\"x\")\n",
     "「安全取」的下标要整数，但传了「文本」"),
    ("令 列 = [1, 2]\n列.安全取(1.5)\n",
     "「安全取」的下标要整数，但传了「小数」"),
    ("令 列 = [1, 2]\n列.安全取(真)\n",
     "「安全取」的下标要整数，但传了「布尔」"),
    ("令 列 = [1, 2]\n列.安全取()\n",
     "方法「安全取」需要 1 到 2 个参数，但传了 0 个"),
    ("令 列 = [1, 2]\n列.安全取(0, 1, 2)\n",
     "方法「安全取」需要 1 到 2 个参数，但传了 3 个"),
    ("令 s = \"abc\"\ns.安全取(0)\n",
     "「文本」没有方法「安全取」"),
])
def test_安全取_错误口径(tmp_path, 源, 要含):
    _错误一致(tmp_path, 源, 要含)


# ---------------------------------------------------------------------------
# 三、正则内联 flags（M321-③）
# ---------------------------------------------------------------------------


def test_正则大小写不敏感(tmp_path):
    源 = (
        "导入 正则\n"
        "打印(正则.匹配(\"(?i)abc\", \"ABC\"), 正则.匹配(\"(?i)abc\", \"aBc\"))\n"
        "打印(正则.查找全部(\"(?i)[a-c]+\", \"AbCdE\"))\n"
        "打印(正则.查找全部(\"(?i)(ab)\\\\1\", \"ABab abAB\"))\n"
        "打印(正则.替换(\"(?i)cat\", \"狗\", \"Cat cAT catalog\"))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "真 真\n['AbC']\n['AB', 'ab']\n狗 狗 狗alog\n"
    )


def test_正则多行与组合标志(tmp_path):
    源 = r'''导入 正则
打印(正则.查找全部("(?m)^甲", "甲一\n甲二\n乙甲"))
打印(正则.查找全部("(?m)甲$", "一甲\n二甲"))
打印(正则.查找全部("(?im)^[a-z]+$", "x\nAbC\ny"))
打印(正则.搜索("(?im)^hello$", "x\nHeLLo\ny"))
'''
    assert _三引擎(源, tmp_path) == (
        "['甲', '甲']\n['甲', '甲']\n['x', 'AbC', 'y']\nHeLLo\n"
    )


def test_正则作用域标志与关闭(tmp_path):
    源 = r'''导入 正则
打印(正则.查找全部("(?i:ab)c", "ABc abc Abc"))
打印(正则.查找全部("a(?-i:b)c", "aBc abc"), 正则.匹配("(?i)a(?-i:B)c", "ABC"))
打印(正则.查找全部("(?i)(?m)^a$", "x\nA\nb"))
'''
    assert _三引擎(源, tmp_path) == (
        "['ABc', 'abc', 'Abc']\n['abc'] 真\n['A']\n"
    )


@pytest.mark.parametrize("源,要含", [
    ("导入 正则\n正则.搜索(\"a(?i)b\", \"AB\")\n",
     "全局标志（如 (?i)）只能写在表达式最开头；只想作用一小段请写 (?i:...)"),
    ("导入 正则\n正则.搜索(\"(?z)a\", \"a\")\n",
     "不支持的标志或分组「z」"),
    ("导入 正则\n正则.搜索(\"(?i\", \"a\")\n",
     "标志组写错了：`(?i)` 或 `(?i:...)`"),
    ("导入 正则\n正则.搜索(\"(?i:abc\", \"abc\")\n",
     "括号没有配对"),
])
def test_正则标志错误口径(tmp_path, 源, 要含):
    _错误一致(tmp_path, 源, 要含)


# ---------------------------------------------------------------------------
# 四、同步面：格式化 / 卡 / 规格
# ---------------------------------------------------------------------------


def test_格式化双宿主一致_幂等且语义不变(tmp_path):
    源 = r'''令 结果 = [1, 2]
结果[0], 结果[1] = 结果[1], 结果[0]
令 列 = [10, 20]
打印(列.安全取(0), 列.安全取(5, 9))
导入 正则
打印(正则.查找全部("(?im)^[a-z]+$", "x\nAbC\ny"))
'''
    一 = format_source(源)
    二 = format_source(一)
    assert 一 == 二
    assert _树(源) == _树(一)
    assert fmt_printer.打印程序(parse_source(源)) == fmt_printer.打印程序(
        parse_source(fmt_printer.打印程序(parse_source(源))))
    if RUST.is_file():
        p = tmp_path / "fmt.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([str(RUST), "格式化", str(p)], capture_output=True,
                           timeout=120, cwd=str(ROOT))
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-1000:]
        assert r.stdout.decode("utf-8", "replace") == 一


def test_语言卡与规格写清三项补缺():
    卡 = ai.render_ai_card()
    assert "安全取" in 卡 and "(?i)" in 卡 and "(?m)" in 卡
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "安全取(下标, 默认=空)" in 规格
    assert "(?i)" in 规格 and "(?m)" in 规格
    assert "M321" in 规格


@need_rust
def test_方法表双宿主一致():
    py = ai.build_lang_spec()["methods"]["列表"]
    assert "安全取" in py
    r = subprocess.run([str(RUST), "--dump-methods"], capture_output=True,
                       timeout=60)
    assert r.returncode == 0
    表 = json.loads(r.stdout.decode("utf-8"))
    assert "安全取" in 表["列表"]
