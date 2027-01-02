# -*- coding: utf-8 -*-
"""M319：多语句匿名函数 `函数(参数)：` 换行缩进块。

0.4.1 语言功能第二站（`docs/路径图-0.4.1.md` §15.2）。判据围绕五件事：

1. **两种写法并存**：单表达式 `函数(x)：x * 2` 完全兼容；冒号后换行缩进 =
   语句块（`令` / `如果` / `遍历` / `返回` / 嵌套匿名函数）；
2. **三执行器一致**：树遍历 / Python VM / Rust VM 输出逐字节一致（含闭包
   每轮捕获、嵌套多层、回调队列、括号里的换行实参）；
3. **括号里的块**：`列.映射(函数(x)：` 换行缩进，收尾 `)` / `,` 放到与
   `函数` 那一行同缩进的新行；
4. **错误口径**：空块、缺缩进块、`返回` 写在同一行、缩进对不上 ——
   三执行器 + 两宿主整段报错逐字一致；
5. **同步面**：格式化器（两宿主同结果 / 幂等 / 语义不变）、语义高亮形参、
   语言卡 / 规格说明。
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

from conftest import rust_exe_path                     # noqa: E402
from oracle.jishi import ai                            # noqa: E402
from oracle.jishi import engines                        # noqa: E402
from oracle.jishi import fmt_printer                    # noqa: E402
from oracle.jishi import lsp                            # noqa: E402
from oracle.jishi.compiler import compile_source        # noqa: E402
from oracle.jishi.errors import JishiError              # noqa: E402
from oracle.jishi.formatter import format_source        # noqa: E402
from oracle.jishi.interpreter import run_source         # noqa: E402
from oracle.jishi.parser import parse_source            # noqa: E402
from oracle.jishi.tokenizer import tokenize             # noqa: E402
from oracle.jishi.vm import VM                          # noqa: E402

RUST = rust_exe_path()
need_rust = pytest.mark.skipif(not RUST.is_file(),
                               reason="Rust 宿主未构建（cargo build --release）")


def _树(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_source(源, "m319.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m319.jsh"), "m319.jsh").run()
    return buf.getvalue()


def _rust_源(tmp_path: Path, 源: str):
    p = tmp_path / "m319.jsh"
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
# 一、基础：块体 / 单表达式混用 / 控制流 / 提前返回
# ---------------------------------------------------------------------------


def test_多语句匿名函数基础(tmp_path):
    源 = (
        "令 处理 = 函数(甲, 乙)：\n"
        "    令 合 = 甲 + 乙\n"
        "    返回 合 * 2\n"
        "打印(处理(3, 4))\n"
        "令 只做 = 函数(x)：\n"
        "    令 y = x + 1\n"
        "打印(只做(1))\n"
    )
    assert _三引擎(源, tmp_path) == "14\n空\n"


def test_单表达式与多语句混用_柯里化(tmp_path):
    源 = (
        "令 乘二 = 函数(x)：x * 2\n"
        "令 加 = 函数(x)：函数(y)：x + y\n"
        "令 三段 = 函数(x)：函数(y)：\n"
        "    令 和 = x + y\n"
        "    返回 和 * 10\n"
        "打印(乘二(5), 加(3)(4), 三段(1)(2))\n"
    )
    assert _三引擎(源, tmp_path) == "10 7 30\n"


def test_块内控制流与提前返回(tmp_path):
    源 = (
        "令 分类 = 函数(x)：\n"
        "    如果 x < 0：\n"
        "        返回 \"负\"\n"
        "    令 总 = 0\n"
        "    遍历 i 在 范围(x)：\n"
        "        总 += i\n"
        "        如果 总 > 5：\n"
        "            返回 \"超了\"\n"
        "    返回 总\n"
        "打印(分类(-1), 分类(3), 分类(10))\n"
    )
    assert _三引擎(源, tmp_path) == "负 3 超了\n"


def test_闭包循环里各自捕获当次值(tmp_path):
    源 = (
        "令 函们 = []\n"
        "遍历 i 在 范围(3)：\n"
        "    函们.追加(函数()：\n"
        "        令 值 = i * 10\n"
        "        返回 值 + 1\n"
        "    )\n"
        "打印(函们.映射(函数(f)：\n"
        "    返回 f()\n"
        "))\n"
    )
    assert _三引擎(源, tmp_path) == "[1, 11, 21]\n"


def test_嵌套多层匿名函数(tmp_path):
    源 = (
        "令 外 = 函数(x)：\n"
        "    令 内 = 函数(y)：\n"
        "        令 z = x * y\n"
        "        返回 z + 1\n"
        "    返回 内(5)\n"
        "打印(外(7))\n"
    )
    assert _三引擎(源, tmp_path) == "36\n"


def test_递归先赋名(tmp_path):
    源 = (
        "令 阶乘 = 空\n"
        "阶乘 = 函数(n)：\n"
        "    如果 n <= 1：\n"
        "        返回 1\n"
        "    返回 n * 阶乘(n - 1)\n"
        "打印(阶乘(5))\n"
    )
    assert _三引擎(源, tmp_path) == "120\n"


def test_参数默认值与类型标注(tmp_path):
    源 = (
        "令 累加 = 函数(起始, 增量 = 1)：\n"
        "    令 结果 = 起始 + 增量\n"
        "    返回 结果\n"
        "打印(累加(10), 累加(10, 5))\n"
    )
    assert _三引擎(源, tmp_path) == "11 15\n"


def test_类型标注校验与单表达式一致(tmp_path):
    for 源, 期望 in [
        ("令 f = 函数(x: 整数)：\n    返回 x * 2\n打印(f(3))\n", "6\n"),
    ]:
        assert _三引擎(源, tmp_path) == 期望
    错 = "令 f = 函数(x: 整数)：\n    返回 x\n打印(f(\"甲\"))\n"
    # M382：可选类型标注的运行时校验只有字节码 VM 路径做（Rust VM / 自举前端）；
    # 树遍历 walk.rs **不做**标注校验（M382 复核的 walk 已知边界），所以这里直接比
    # 两种字节码形态，不再把「树遍历没报错」当分叉掩盖掉。
    出们 = [engines.跑_rust_vm(错, "m319.jsh"), engines.跑_自举前端(错, "m319.jsh")]
    首行们 = {错文.splitlines()[0] for _, 错文 in 出们}
    assert len(首行们) == 1, 出们
    assert "要求是「整数」" in next(iter(首行们))


# ---------------------------------------------------------------------------
# 二、作为回调传给流水线 / 写在括号里
# ---------------------------------------------------------------------------


def test_回调传入映射过滤归约(tmp_path):
    源 = (
        "令 数 = [1, 2, 3, 4, 5]\n"
        "打印(数.映射(函数(x)：\n"
        "    令 y = x * x\n"
        "    返回 y\n"
        "))\n"
        "打印(数.过滤(函数(x)：\n"
        "    如果 x % 2 == 0：\n"
        "        返回 真\n"
        "    返回 假\n"
        "))\n"
        "打印(数.归约(函数(累计, x)：\n"
        "    令 新 = 累计 + x\n"
        "    返回 新\n"
        ", 0))\n"
    )
    assert _三引擎(源, tmp_path) == \
        "[1, 4, 9, 16, 25]\n[2, 4]\n15\n"


def test_回调传入排序按比较(tmp_path):
    源 = (
        "令 数 = [3, 1, 4, 1, 5]\n"
        "打印(数.排序按比较(函数(甲, 乙)：\n"
        "    如果 甲 < 乙：\n"
        "        返回 -1\n"
        "    如果 甲 > 乙：\n"
        "        返回 1\n"
        "    返回 0\n"
        "))\n"
    )
    # 排序稳定：两个 1 保持原顺序（这里值相同，输出即有序表）
    assert _三引擎(源, tmp_path) == "[1, 1, 3, 4, 5]\n"


def test_写在具名函数体内缩进对齐(tmp_path):
    源 = (
        "函数 造处理器(基数)：\n"
        "    令 加基数 = 函数(x)：\n"
        "        令 值 = x + 基数\n"
        "        返回 值 * 2\n"
        "    返回 加基数\n"
        "令 处 = 造处理器(10)\n"
        "打印(处(5))\n"
    )
    assert _三引擎(源, tmp_path) == "30\n"


def test_括号内多实参_逗号收尾(tmp_path):
    源 = (
        "令 数 = [1, 2, 3]\n"
        "令 偏 = 函数(累计, x)：\n"
        "    返回 累计 + x * 2\n"
        "打印(数.归约(偏, 0))\n"
        "令 结果 = 数.归约(函数(累计, x)：\n"
        "    返回 累计 + x\n"
        ", 10)\n"
        "打印(结果)\n"
    )
    assert _三引擎(源, tmp_path) == "12\n16\n"


def test_列表里的多语句匿名函数(tmp_path):
    源 = (
        "令 函们 = [\n"
        "    函数(x)：\n"
        "        返回 x + 1\n"
        "    ,\n"
        "    函数(x)：\n"
        "        返回 x * 2\n"
        "]\n"
        "打印(函们[0](10), 函们[1](10))\n"
    )
    assert _三引擎(源, tmp_path) == "11 20\n"


# ---------------------------------------------------------------------------
# 三、错误口径：三执行器 / 两宿主整段报错逐字一致
# ---------------------------------------------------------------------------

_错例 = [
    ("令 f = 函数(x)：\n", "匿名函数的代码块要换行缩进写"),
    ("令 f = 函数(x)：\n    ：\n", "匿名函数的代码块不能是空的"),
    ("令 f = 函数(x)：返回 x\n", "匿名函数冒号后不能直接写语句「返回」"),
    ("令 f = 函数(x)：\n    令 y = x\n  返回 y\n", "缩进层级对不上",
    ),
]


@pytest.mark.parametrize("源,要含", [x[:2] for x in _错例],
                         ids=[x[1] for x in _错例])
def test_错误文案三执行器一致(tmp_path, 源, 要含):
    结果 = engines.全跑(源, "m319.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        p = tmp_path / "m319_err.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        出们 = []
        for cmd in ([str(RUST), p.name],
                    [sys.executable, "-m", "oracle.jishi.cli", p.name]):
            r = subprocess.run(cmd, capture_output=True, timeout=180,
                               input=b"", cwd=str(tmp_path))
            assert r.returncode != 0
            出们.append(r.stderr.decode("utf-8", "replace"))
        assert 出们[0] == 出们[1], f"整段报错渲染不一致：\n{出们}"


def test_缺缩进块给出两种写法提示():
    with pytest.raises(JishiError) as ei:
        parse_source("令 f = 函数(x)：\n", "x.jsh")
    assert ei.value.code == "E0202"
    hint = ei.value.hint or ""
    assert "返回 x * x" in hint and "函数(x)：x * x" in hint


# ---------------------------------------------------------------------------
# 四、格式化器 / 语义高亮 / 语言卡
# ---------------------------------------------------------------------------


def test_格式化器保留块结构_幂等且语义不变(tmp_path):
    源 = (
        "令 处理 = 函数(甲, 乙)：\n"
        "    令 合 = 甲 + 乙\n"
        "    返回 合\n"
        "令 数 = [1, 2, 3]\n"
        "打印(数.映射(函数(x)：\n"
        "    令 y = x * 2\n"
        "    返回 y\n"
        "))\n"
    )
    一 = format_source(源)
    二 = format_source(一)
    assert 一 == 二
    assert _树(源) == _树(一)
    if RUST.is_file():
        p = tmp_path / "fmt.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([str(RUST), "格式化", str(p)], capture_output=True,
                           timeout=120, cwd=str(ROOT))
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-1000:]
        assert r.stdout.decode("utf-8", "replace") == 一


def test_AST打印机遇多语句匿名退回文本层():
    """AST printer 不做跨行排版（诚实抛 NotImplementedError，CLI 退回文本层）。"""
    prog = parse_source("令 处理 = 函数(x)：\n    令 y = x + 1\n    返回 y\n",
                        "x.jsh")
    with pytest.raises(NotImplementedError):
        fmt_printer.打印程序(prog)
    # 单表达式仍走 AST printer，不受影响
    单 = parse_source("令 加一 = 函数(x)：x + 1\n", "x.jsh")
    assert "函数(x)" in fmt_printer.打印程序(单)


def test_语义高亮把匿名函数形参标成声明(tmp_path):
    toks = tokenize("令 处理 = 函数(甲, 乙)：\n    返回 甲 + 乙\n", "x.jsh")
    pos = lsp._param_positions(toks)
    形参们 = [(t.line, t.col) for t in toks
              if t.type == "NAME" and t.value in ("甲", "乙") and t.line == 1]
    assert 形参们 and set(形参们) <= pos, (形参们, pos)


def test_语言卡与规格描述多语句匿名():
    卡 = ai.render_ai_card()
    assert "多语句块" in 卡 and "令 y = x * 2" in 卡
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "多语句块" in 规格 and "M319" in 规格
    assert "空块报错" in 规格
