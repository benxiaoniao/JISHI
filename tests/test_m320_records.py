# -*- coding: utf-8 -*-
"""M320：记录类型 `记录 点：` 固定字段（值语义、不可变）。

0.4.1 语言功能第三站（`docs/路径图-0.4.x.md` §15.3；设计闸门 D176）。
判据围绕六件事：

1. **声明与构造**：字段必填/默认值（定义处求值一次）、位置/命名/混用参数、
   默认值必须排后面、字段不能写重；
2. **值语义**：`==` 按「同一记录类型 + 字段值全相等」、`是` 按对象身份、
   可嵌套、可作字典键 / 集合成员（数字字段按十进制数值归一）；
3. **不可变与 `改`**：`甲.字段 = 值` 报错；`甲.改(字段 = 新值)` 返回新记录；
4. **三执行器一致**：树遍历 / Python VM / Rust VM 输出与整段报错逐字一致；
5. **互操作**：`打印` / `转储` / `json.转文本` / `类型` / `是实例` 口径；
6. **同步面**：软关键字不破坏 `令 记录 = …`、格式化器双宿主一致且幂等、
   语义高亮/TextMate、语言卡 / 语言规格。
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

from conftest import rust_exe_path                            # noqa: E402
from oracle.jishi import ai                                   # noqa: E402
from oracle.jishi import engines                              # noqa: E402
from oracle.jishi import fmt_printer                          # noqa: E402
from oracle.jishi import scope as _scope                      # noqa: E402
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
        run_source(源, "m320.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m320.jsh"), "m320.jsh").run()
    return buf.getvalue()


def _rust_源(tmp_path: Path, 源: str):
    p = tmp_path / "m320.jsh"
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
# 一、声明 / 构造 / 字段读写
# ---------------------------------------------------------------------------


def test_基础构造_位置与默认值(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 甲 = 点()\n"
        "令 乙 = 点(3)\n"
        "令 丙 = 点(1, 2)\n"
        "打印(甲, 乙, 丙)\n"
        "打印(甲.横, 甲.纵, 丙.横, 丙.纵)\n"
    )
    assert _三引擎(源, tmp_path) == (
        "点(横=0, 纵=0) 点(横=3, 纵=0) 点(横=1, 纵=2)\n"
        "0 0 1 2\n"
    )


def test_必填字段与命名参数混用(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "记录 线段：\n"
        "    起点\n"
        "    终点\n"
        "    宽度 = 1\n"
        "令 段 = 线段(点(0, 0), 终点 = 点(3, 4), 宽度 = 2)\n"
        "打印(段.起点, 段.宽度)\n"
        "打印(线段(宽度 = 5, 终点 = 点(1, 1), 起点 = 点(0, 0)))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "点(横=0, 纵=0) 2\n"
        "线段(起点=点(横=0, 纵=0), 终点=点(横=1, 纵=1), 宽度=5)\n"
    )


def test_默认值在定义处求值一次(tmp_path):
    源 = (
        "令 盒 = [0]\n"
        "函数 下号()：\n"
        "    盒[0] = 盒[0] + 1\n"
        "    返回 盒[0]\n"
        "记录 编号：\n"
        "    号 = 下号()\n"
        "打印(编号().号, 编号().号, 盒[0])\n"
    )
    assert _三引擎(源, tmp_path) == "1 1 1\n"


def test_字段读取与嵌套打印(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "记录 线段：\n"
        "    起点\n"
        "    终点\n"
        "令 段 = 线段(点(1, 2), 点(3, 4))\n"
        "打印(段)\n"
        "打印(段.起点.横, 段.终点.纵)\n"
        "打印(文本(段))\n"
        "打印(转储(段))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "线段(起点=点(横=1, 纵=2), 终点=点(横=3, 纵=4))\n"
        "1 4\n"
        "线段(起点=点(横=1, 纵=2), 终点=点(横=3, 纵=4))\n"
        "线段(\n"
        "  起点: 点(\n"
        "    横: 1,\n"
        "    纵: 2\n"
        "  ),\n"
        "  终点: 点(\n"
        "    横: 3,\n"
        "    纵: 4\n"
        "  )\n"
        ")\n"
    )


def test_函数内定义记录与闭包(tmp_path):
    源 = (
        "函数 造()：\n"
        "    记录 局部：\n"
        "        甲 = 1\n"
        "    令 一 = 局部()\n"
        "    令 二 = 局部()\n"
        "    返回 [一 == 二, 局部(甲 = 2).甲]\n"
        "打印(造())\n"
        "函数 外()：\n"
        "    记录 内：\n"
        "        甲\n"
        "    令 构造 = 函数(x)：内(x)\n"
        "    返回 构造(7).甲\n"
        "打印(外())\n"
    )
    assert _三引擎(源, tmp_path) == "[真, 2]\n7\n"


# ---------------------------------------------------------------------------
# 二、值语义：相等 / 身份 / 字典键 / 集合
# ---------------------------------------------------------------------------


def test_相等按字段_身份按对象(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 甲 = 点(1, 2)\n"
        "令 乙 = 点(1, 2)\n"
        "令 丙 = 点(2, 1)\n"
        "打印(甲 == 乙, 甲 != 乙, 甲 == 丙, 甲 != 丙)\n"
        "打印(甲 是 乙, 甲 是 甲, 甲 不是 乙)\n"
        "记录 盒：\n"
        "    值\n"
        "打印(盒([1, 2]) == 盒([1, 2]), 盒([1, 2]) == 盒([1, 3]))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "真 假 假 真\n"
        "假 真 真\n"
        "真 假\n"
    )


def test_不同记录类型不相等(tmp_path):
    源 = (
        "记录 甲型：\n"
        "    值 = 0\n"
        "记录 乙型：\n"
        "    值 = 0\n"
        "打印(甲型() == 乙型(), 甲型() == 甲型())\n"
    )
    assert _三引擎(源, tmp_path) == "假 真\n"


def test_字典键与集合成员按内容(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 表 = {}\n"
        "表[点(1, 2)] = \"第一\"\n"
        "表[点(3, 4)] = \"第二\"\n"
        "打印(表[点(1, 2)], 表[点(3, 4)], 长度(表))\n"
        "令 集 = 集合()\n"
        "集.添加(点(1, 2))\n"
        "集.添加(点(1, 2))\n"
        "集.添加(点(3, 4))\n"
        "打印(长度(集), 点(1, 2) 在 集, 点(9, 9) 在 集)\n"
    )
    assert _三引擎(源, tmp_path) == "第一 第二 2\n2 真 假\n"


def test_含可变字段的记录也能当键(tmp_path):
    源 = (
        "记录 盒：\n"
        "    值\n"
        "令 a = 盒([1, 2])\n"
        "令 b = 盒([1, 2])\n"
        "令 表 = {}\n"
        "表[a] = \"有\"\n"
        "打印(表[b], 表[盒([1, 2])])\n"
        "令 集 = 集合()\n"
        "集.添加(a)\n"
        "集.添加(b)\n"
        "打印(长度(集))\n"
    )
    assert _三引擎(源, tmp_path) == "有 有\n1\n"


def test_数值字段哈希与相等一致(tmp_path):
    """`精确("0.3") == 0.3` 为真 ⇒ 它们做字段的两个记录必须落同一个键桶。"""
    源 = (
        "记录 点：\n"
        "    值 = 0\n"
        "令 c1 = 点(精确(\"0.3\"))\n"
        "令 c2 = 点(0.3)\n"
        "打印(c1 == c2)\n"
        "令 表 = {}\n"
        "表[c1] = \"小数\"\n"
        "打印(表[c2], 表[点(精确(\"0.30\"))])\n"
        "打印(点(1) == 点(精确(\"1.0\")))\n"
    )
    assert _三引擎(源, tmp_path) == "真\n小数 小数\n真\n"


# ---------------------------------------------------------------------------
# 三、不可变与 `改`
# ---------------------------------------------------------------------------


def test_改用命名参数返回新记录(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 甲 = 点(1, 2)\n"
        "令 乙 = 甲.改(横 = 9)\n"
        "令 丙 = 甲.改(横 = 5, 纵 = 6)\n"
        "打印(甲, 乙, 丙)\n"
        "打印(甲 == 乙, 甲 == 点(1, 2))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "点(横=1, 纵=2) 点(横=9, 纵=2) 点(横=5, 纵=6)\n"
        "假 真\n"
    )


def test_类型与是实例(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "记录 向量：\n"
        "    横 = 0\n"
        "令 甲 = 点()\n"
        "打印(类型(甲), 类型(点), 类型(点(1)) == \"点\")\n"
        "打印(是实例(甲, 点), 是实例(甲, 向量), 是实例(1, 点))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "点 记录类型 真\n"
        "真 假 假\n"
    )


def test_JSON与字节互操作(tmp_path):
    源 = (
        "导入 json\n"
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "记录 线段：\n"
        "    起点\n"
        "    终点\n"
        "令 段 = 线段(点(1, 2), 点(3, 4))\n"
        "打印(json.转文本(段))\n"
        "打印(json.转文本(点(), 缩进 = 2))\n"
    )
    assert _三引擎(源, tmp_path) == (
        '{"起点": {"横": 1, "纵": 2}, "终点": {"横": 3, "纵": 4}}\n'
        '{\n  "横": 0,\n  "纵": 0\n}\n'
    )


# ---------------------------------------------------------------------------
# 四、软关键字：`记录` 仍然是合法变量名
# ---------------------------------------------------------------------------


def test_软关键字不破坏变量名记录(tmp_path):
    源 = (
        "令 记录 = [3, 1, 2]\n"
        "记录.排序()\n"
        "打印(记录)\n"
        "函数 记录(甲)：\n"
        "    返回 甲 * 2\n"
        "打印(记录(4))\n"
        "记录 点：\n"
        "    横 = 1\n"
        "打印(点().横, 类型(记录))\n"
    )
    assert _三引擎(源, tmp_path) == "[1, 2, 3]\n8\n1 函数\n"


def test_定义名字收集包含记录名():
    prog = parse_source("记录 点：\n    横 = 0\n", "x.jsh")
    assert "点" in _scope.defined_names(prog)


# ---------------------------------------------------------------------------
# 五、错误口径：三执行器 / 两宿主整段报错逐字一致
# ---------------------------------------------------------------------------

_构造错 = [
    ("记录 点：\n    横 = 0\n    纵 = 0\n点(1, 2, 3)\n",
     "记录「点」只有 2 个字段，但传了 3 个位置参数"),
    ("记录 点：\n    横 = 0\n    纵 = 0\n点(高 = 1)\n",
     "记录「点」没有字段「高」"),
    ("记录 点：\n    横 = 0\n    纵 = 0\n点(1, 横 = 2)\n",
     "字段「横」传了两次（位置参数和命名参数）"),
    ("记录 点：\n    横\n    纵\n点(1)\n",
     "记录「点」缺少必填字段：纵"),
]


@pytest.mark.parametrize("源,要含", _构造错, ids=[x[1] for x in _构造错])
def test_构造错误文案一致(tmp_path, 源, 要含):
    结果 = engines.全跑(源, "m320.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        p = tmp_path / "m320_err.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        出们 = []
        for cmd in ([str(RUST), p.name],
                    [sys.executable, "-m", "oracle.jishi.cli", p.name]):
            r = subprocess.run(cmd, capture_output=True, timeout=180,
                               input=b"", cwd=str(tmp_path))
            assert r.returncode != 0
            出们.append(r.stderr.decode("utf-8", "replace"))
        assert 出们[0] == 出们[1], f"整段报错渲染不一致：\n{出们}"


_访问错 = [
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n甲.高\n",
     "记录「点」没有字段「高」"),
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n甲.横 = 5\n",
     "记录「点」不可变，不能改字段「横」"),
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n甲.改()\n",
     "「改」至少要写一个字段"),
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n甲.改(1)\n",
     "「改」不收位置参数，要改哪个字段就写 字段名 = 新值"),
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n甲.改(高 = 1)\n",
     "记录「点」没有字段「高」"),
    ("记录 点：\n    横 = 0\n令 甲 = 点()\n令 乙 = 点()\n甲 < 乙\n",
     "不能比较「点(横=0)」和「点(横=0)」"),
]


@pytest.mark.parametrize("源,要含", _访问错, ids=[x[1][:18] for x in _访问错])
def test_访问与不可变错误文案一致(tmp_path, 源, 要含):
    结果 = engines.全跑(源, "m320.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        p = tmp_path / "m320_err2.jsh"
        p.write_text(源, encoding="utf-8", newline="\n")
        出们 = []
        for cmd in ([str(RUST), p.name],
                    [sys.executable, "-m", "oracle.jishi.cli", p.name]):
            r = subprocess.run(cmd, capture_output=True, timeout=180,
                               input=b"", cwd=str(tmp_path))
            assert r.returncode != 0
            出们.append(r.stderr.decode("utf-8", "replace"))
        assert 出们[0] == 出们[1], f"整段报错渲染不一致：\n{出们}"


_解析错 = [
    ("记录 点\n    横 = 0\n", "E0203", "冒号"),
    ("记录 点：\n", "E0202", "需要一个代码块"),
    ("记录 点：\n    ：\n", "E0202", "至少要写一个字段"),
    ("记录 点：\n    横 = 0\n    横 = 1\n", "E0201", "字段「横」写重了"),
    ("记录 线段：\n    宽度 = 1\n    起点\n", "E0201", "没有默认值，但前面已经有带默认值的字段了"),
    ("记录 点：\n    横 = \n", "E0201", "默认值不能空着"),
    ("记录 点：\n    横 纵\n", "E0201", "后面多了「纵」"),
]


@pytest.mark.parametrize("源,码,要含", _解析错, ids=[x[0].splitlines()[0] for x in _解析错])
def test_解析期错误码与提示(源, 码, 要含):
    with pytest.raises(JishiError) as ei:
        parse_source(源, "m320_bad.jsh")
    assert ei.value.code == 码
    assert 要含 in ei.value.message


# ---------------------------------------------------------------------------
# 六、同步面：格式化 / 高亮 / 卡 / 规格
# ---------------------------------------------------------------------------


def test_格式化双宿主一致_幂等且语义不变(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 甲 = 点(1, 2)\n"
        "令 乙 = 甲.改(横 = 9)\n"
        "打印(甲, 乙, 甲 == 点(1, 2))\n"
        "导入 json\n"
        "打印(json.转文本(乙))\n"
        "print\n"
    ).replace("print\n", "")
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


def test_TextMate只给声明行上色不碰变量记录():
    tm_path = (ROOT / "editors" / "vscode-jishi" / "syntaxes"
               / "jishi.tmLanguage.json")
    tm = json.loads(tm_path.read_text(encoding="utf-8"))
    rule = tm["repository"]["recorddef"]
    begin = re.compile(rule["begin"])
    assert begin.search("记录 点：")
    assert begin.search("    记录 内部类型：")
    assert not begin.search("令 记录 = []")
    assert not begin.search("记录.追加(1)")
    name_re = re.compile(rule["patterns"][1]["match"])
    assert name_re.search("记录 点：").group(0) == "点"


def test_语言卡与规格写清记录():
    卡 = ai.render_ai_card()
    assert "记录 点：" in 卡 and "甲.改(" in 卡
    assert "记录不可变" in 卡 or "不可变" in 卡
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "### 8.14 记录类型" in 规格
    assert "软关键字" in 规格 and "M320" in 规格


@need_rust
def test_小对象创建可用(tmp_path):
    """冒烟：大量构造记录 + 比较（性能基线记在 CHANGELOG，不在这里卡墙上时间）。"""
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "    纵 = 0\n"
        "令 数 = 0\n"
        "循环 2000 次：\n"
        "    令 甲 = 点(1, 2)\n"
        "    如果 甲 == 点(1, 2)：\n"
        "        数 += 1\n"
        "打印(数)\n"
    )
    assert _三引擎(源, tmp_path) == "2000\n"
