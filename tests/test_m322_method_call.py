# -*- coding: utf-8 -*-
"""M322：性能收尾 —— `CALLM_FF/GG` 超指令 + 字典整数键拆表。

0.4.1 性能第一站（`docs/路径图-0.4.x.md` §16.1；设计 D178）。两件：

1. **`CALLM_FF/GG`**：`LOAD_FAST/GLOBAL a + GET_ATTR b + CALL 0` 合一条
   （无参方法调用）。只融合无参无关键字、接收者一定已绑定、窗口内无跳转目标、
   同一行的调用；取属性错用原 `GET_ATTR` 的列（`c`），调用错用 `CALL` 的列
   （`line/col`），与逐条执行逐字等价。Rust VM 复用属性内联缓存，实例方法直接
   压帧（不造 `Val::UserMethod`；简单方法跳过通用 `bind_args`）。
2. **字典整数键拆表**：`Dict` 的索引按「整数键 / 其它」分两张表（整数表项
   `(JInt, usize)` 24 字节）；读写删遍历顺序、数值归一键、相等与 JSON 语义不变。
"""

from __future__ import annotations

import io
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path                            # noqa: E402
from oracle.jishi import engines                              # noqa: E402
from oracle.jishi import opcodes as O                         # noqa: E402
from oracle.jishi.compiler import compile_source              # noqa: E402
from oracle.jishi.interpreter import run_source               # noqa: E402
from oracle.jishi.vm import VM                                # noqa: E402

RUST = rust_exe_path()
need_rust = pytest.mark.skipif(not RUST.is_file(),
                               reason="Rust 宿主未构建（cargo build --release）")


def _树(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_source(源, "m322.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m322.jsh"), "m322.jsh").run()
    return buf.getvalue()


def _rust_源(tmp_path: Path, 源: str):
    p = tmp_path / "m322.jsh"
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


def _两宿主报错(tmp_path: Path, 源: str) -> tuple[str, str]:
    p = tmp_path / "m322_err.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    出们 = []
    for cmd in ([str(RUST), p.name],
                [sys.executable, "-m", "oracle.jishi.cli", p.name]):
        r = subprocess.run(cmd, capture_output=True, timeout=180,
                           input=b"", cwd=str(tmp_path))
        assert r.returncode != 0
        出们.append(r.stderr.decode("utf-8", "replace"))
    return 出们[0], 出们[1]


def _错误一致(tmp_path: Path, 源: str, 要含: str) -> None:
    """三执行器首行一致，且 Python CLI / Rust 二进制的**整段渲染**逐字一致。"""
    结果 = engines.全跑(源, "m322.jsh")
    可用 = {k: v for k, v in 结果.items() if v["ok"]}
    assert len(可用) >= 2, 结果
    首行们 = {v["err"].splitlines()[0] for v in 可用.values()}
    assert len(首行们) == 1, f"三执行器报错不一致：{可用}"
    assert 要含 in next(iter(首行们))
    if RUST.is_file():
        锈, 蛇 = _两宿主报错(tmp_path, 源)
        assert 锈 == 蛇, f"整段报错渲染不一致：\n{锈}\n---\n{蛇}"


def _代码(源: str, 名: str | None = None):
    m = compile_source(源, "m322.jsh")
    if 名 is None:
        return m, m.codes[0]
    return m, next(c for c in m.codes if c.name == 名)


def _指令(代码):
    return [(O.OP_NAMES[i.op], i) for i in 代码.instrs]


# ---------------------------------------------------------------------------
# 一、CALLM_FF/GG：融合条件（静态）
# ---------------------------------------------------------------------------


def test_字节码融合_局部与全局接收者():
    源 = (
        "类 甲：\n"
        "    函数 取(自身)：\n"
        "        返回 1\n"
        "令 g = 新建 甲()\n"
        "g.取()\n"
        "函数 f(x)：\n"
        "    返回 x.取()\n"
    )
    m, 模块 = _代码(源)
    模块指令 = _指令(模块)
    融 = [ins for 名, ins in 模块指令 if 名 == "CALLM_GG"]
    assert len(融) == 1, 模块指令
    ins = 融[0]
    # `g.取()`：g 在第 1 列、点第 2 列、`(` 第 4 列
    assert (ins.line, ins.col, ins.c, ins.stmt_line) == (5, 4, 2, 5)
    assert m.names[ins.a] == "g" and m.names[ins.b] == "取"

    _, f = _代码(源, "f")
    f指令 = _指令(f)
    # `返回 x.取()` 融合成 CALLM_FF + RETURN（后面是编译器补的收尾两条）
    名们 = [名 for 名, _ in f指令]
    assert 名们[:2] == ["CALLM_FF", "RETURN"], f指令
    assert "GET_ATTR" not in 名们 and "CALL" not in 名们, f指令
    融f = f指令[0][1]
    assert f.params[融f.a] == "x" and m.names[融f.b] == "取"


def test_带实参或关键字不融合():
    源 = (
        "类 甲：\n"
        "    函数 取(自身, x)：\n"
        "        返回 x\n"
        "    函数 命名(自身, x = 1)：\n"
        "        返回 x\n"
        "令 g = 新建 甲()\n"
        "g.取(2)\n"
        "g.命名(x = 3)\n"
    )
    _, 模块 = _代码(源)
    名们 = [名 for 名, _ in _指令(模块)]
    assert "CALLM_FF" not in 名们 and "CALLM_GG" not in 名们
    assert 名们.count("GET_ATTR") == 2 and 名们.count("CALL") >= 2


def test_未绑定接收者不融合且报错列不变(tmp_path):
    源 = (
        "函数 f()：\n"
        "    返回 x.取()\n"
        "    令 x = [1]\n"
    )
    _, f = _代码(源, "f")
    名们 = [名 for 名, _ in _指令(f)]
    assert "CALLM_FF" not in 名们 and "CALLM_GG" not in 名们
    # 原样留着 LOAD_FAST → GET_ATTR → CALL
    i = 名们.index("LOAD_FAST")
    assert 名们[i:i + 3] == ["LOAD_FAST", "GET_ATTR", "CALL"]

    完整 = 源 + "打印(f())\n"
    _错误一致(tmp_path, 完整, "名字「x」在赋值之前被用到了")
    if RUST.is_file():
        锈, 蛇 = _两宿主报错(tmp_path, 完整)
        assert ":2:8" in 锈 and ":2:8" in 蛇, (锈, 蛇)


def test_语句起点标保留_调试器断点用():
    源 = (
        "类 甲：\n"
        "    函数 取(自身)：\n"
        "        返回 1\n"
        "令 g = 新建 甲()\n"
        "g.取()\n"
    )
    _, 模块 = _代码(源)
    融 = [i for 名, i in _指令(模块) if 名 == "CALLM_GG"][0]
    assert 融.stmt_line == 5


# ---------------------------------------------------------------------------
# 二、CALLM：执行语义（三执行器）
# ---------------------------------------------------------------------------


def test_方法调用语义_简单与通用形状(tmp_path):
    源 = (
        "令 基数 = 100\n"
        "类 甲：\n"
        "    函数 初始化(自己, 值)：\n"
        "        自己.值 = 值\n"
        "    函数 带闭包(自己)：\n"
        "        返回 自己.值 + 基数\n"
        "    函数 带默认(自己, 倍 = 3)：\n"
        "        返回 自己.值 * 倍\n"
        "    函数 带星(自己, *余)：\n"
        "        返回 长度(余)\n"
        "    函数 带局部(自己)：\n"
        "        令 t = 自己.值 + 1\n"
        "        返回 t\n"
        "    函数 取(自己)：\n"
        "        返回 自己.值\n"
        "    函数 改值(自己, 新)：\n"
        "        自己.值 = 新\n"
        "        返回 自己.值\n"
        "    函数 版本()：\n"
        "        返回 9\n"
        "    函数 嵌套(自己)：\n"
        "        返回 自己.取() + 1\n"
        "令 a = 甲(5)\n"
        "打印(a.带闭包(), a.带默认(), a.带星(), a.带局部(), a.取(), "
        "a.嵌套(), 甲.版本())\n"
    )
    assert _三引擎(源, tmp_path) == "105 15 0 6 5 6 9\n"


def test_接收者类型覆盖(tmp_path):
    源 = (
        "令 表 = [3, 1, 2]\n"
        "表.排序()\n"
        "表.反转()\n"
        "打印(表)\n"
        "令 字 = {\"乙\": 2, \"甲\": 1}\n"
        "打印(字.键(), 字.值())\n"
        "打印(\" AbC \".大写(), \" AbC \".小写(), \"  x  \".去空白())\n"
        "令 集 = 集合([1, 2, 2])\n"
        "打印(集.转列表(), 集.复制())\n"
        "导入 json\n"
        "令 数 = [1, 2]\n"
        "打印(json.转文本(数))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "[3, 2, 1]\n['乙', '甲'] [2, 1]\n"
        " ABC   abc  x\n[1, 2] {1, 2}\n[1, 2]\n"
    )


@need_rust
def test_模块零参函数调用(tmp_path):
    源 = (
        "导入 路径\n"
        "打印(长度(路径.临时目录()) > 0)\n"
    )
    _m, 模块 = _代码(源)
    assert any(名 == "CALLM_GG" for 名, _ in _指令(模块))
    码, 锈 = _rust_源(tmp_path, 源)
    assert 码 == 0 and 锈 == "真\n", 锈


def test_字段可调用与类方法各路径(tmp_path):
    源 = (
        "函数 常量()：\n"
        "    返回 42\n"
        "类 盒：\n"
        "    函数 初始化(自己)：\n"
        "        自己.值 = 0\n"
        "    函数 取(自己)：\n"
        "        返回 自己.值\n"
        "令 对 = 盒()\n"
        "对.回调 = 常量\n"
        "打印(对.回调())\n"
        "令 列 = [3, 1, 2]\n"
        "对.排序 = 列.排序\n"
        "对.排序()\n"
        "打印(列)\n"
        "对.取 = 函数()：\n"
        "    返回 88\n"
        "打印(对.取())\n"
        "令 b = 盒()\n"
        "b.值 = 7\n"
        "打印(b.取())\n"
    )
    assert _三引擎(源, tmp_path) == "42\n[1, 2, 3]\n88\n7\n"


def test_同一调用点不同实例与版本失效(tmp_path):
    源 = (
        "类 盒：\n"
        "    函数 初始化(自己, 值)：\n"
        "        自己.值 = 值\n"
        "    函数 取(自己)：\n"
        "        返回 自己.值\n"
        "函数 读(x)：\n"
        "    返回 x.取()\n"
        "令 甲 = 盒(1)\n"
        "令 乙 = 盒(2)\n"
        "函数 读改(x)：\n"
        "    令 v = x.取()\n"
        "    x.值 = v + 10\n"
        "    返回 x.取()\n"
        "打印(读(甲), 读(乙), 读(甲), 读改(甲), 甲.值)\n"
    )
    assert _三引擎(源, tmp_path) == "1 2 1 11 11\n"


def test_类变量后加时缓存失效(tmp_path):
    # 同一 CALLM 调用点先把「方法」缓存住，随后类变量遮蔽它 → 必须用类变量
    源 = (
        "函数 常量()：\n"
        "    返回 42\n"
        "类 甲：\n"
        "    函数 取(自身)：\n"
        "        返回 1\n"
        "函数 读(x)：\n"
        "    返回 x.取()\n"
        "令 a = 甲()\n"
        "打印(读(a))\n"
        "甲.取 = 常量\n"
        "打印(读(a))\n"
    )
    assert _三引擎(源, tmp_path) == "1\n42\n"


def test_实例字段遮蔽方法后缓存失效(tmp_path):
    源 = (
        "函数 常量()：\n"
        "    返回 77\n"
        "类 甲：\n"
        "    函数 取(自己)：\n"
        "        返回 1\n"
        "函数 读(x)：\n"
        "    返回 x.取()\n"
        "令 a = 甲()\n"
        "打印(读(a))\n"
        "a.取 = 常量\n"
        "打印(读(a))\n"
    )
    assert _三引擎(源, tmp_path) == "1\n77\n"


def test_超对象存变量后的方法调用(tmp_path):
    源 = (
        "类 基：\n"
        "    函数 叫(自身)：\n"
        "        返回 \"基\"\n"
        "类 子 继承 基：\n"
        "    函数 叫(自身)：\n"
        "        令 s = 超()\n"
        "        返回 s.叫() + \"子\"\n"
        "打印(子().叫())\n"
    )
    assert _三引擎(源, tmp_path) == "基子\n"


def test_方法内反复修改自身字段(tmp_path):
    源 = (
        "类 计数器：\n"
        "    函数 初始化(自己)：\n"
        "        自己.次数 = 0\n"
        "    函数 加一(自己)：\n"
        "        自己.次数 = 自己.次数 + 1\n"
        "        返回 自己.次数\n"
        "令 c = 计数器()\n"
        "令 总和 = 0\n"
        "遍历 i 在 范围(50)：\n"
        "    总和 = 总和 + c.加一()\n"
        "打印(总和, c.次数)\n"
    )
    assert _三引擎(源, tmp_path) == "1275 50\n"


# ---------------------------------------------------------------------------
# 三、CALLM：报错位置与口径
# ---------------------------------------------------------------------------


def test_报错列_取属性错指属性调用错指括号(tmp_path):
    源1 = "令 a = [1]\na.排续()\n"
    _错误一致(tmp_path, 源1, "没有方法「排续」")
    if RUST.is_file():
        锈, 蛇 = _两宿主报错(tmp_path, 源1)
        assert ":2:2" in 锈 and ":2:2" in 蛇

    源2 = (
        "类 甲：\n"
        "    函数 方法(自身, x)：\n"
        "        返回 x\n"
        "令 对 = 甲()\n"
        "对.方法()\n"
    )
    _错误一致(tmp_path, 源2, "函数「方法」缺少参数：x")
    if RUST.is_file():
        锈, 蛇 = _两宿主报错(tmp_path, 源2)
        assert ":5:5" in 锈 and ":5:5" in 蛇


def test_内置方法参数个数报错(tmp_path):
    _错误一致(tmp_path, "令 a = [1]\na.追加()\n", "方法「追加」需要 1 个参数")


def test_属性值不可调用报错(tmp_path):
    源 = (
        "类 甲：\n"
        "    值 = 1\n"
        "令 对 = 新建 甲()\n"
        "对.值()\n"
    )
    _错误一致(tmp_path, 源, "「1」不能调用")
    if RUST.is_file():
        锈, 蛇 = _两宿主报错(tmp_path, 源)
        assert ":4:4" in 锈 and ":4:4" in 蛇


def test_记录改零参报错(tmp_path):
    源 = (
        "记录 点：\n"
        "    横 = 0\n"
        "令 p = 点()\n"
        "p.改()\n"
    )
    _错误一致(tmp_path, 源, "「改」至少要写一个字段")


def test_类变量遮蔽后不可调用(tmp_path):
    源 = (
        "类 甲：\n"
        "    函数 取(自身)：\n"
        "        返回 1\n"
        "函数 读(x)：\n"
        "    返回 x.取()\n"
        "令 a = 甲()\n"
        "甲.取 = 99\n"
        "读(a)\n"
    )
    _错误一致(tmp_path, 源, "「99」不能调用")


# ---------------------------------------------------------------------------
# 四、字典整数键拆表：语义不变
# ---------------------------------------------------------------------------


def test_字典整数键_归一与顺序(tmp_path):
    源 = (
        "令 d = {}\n"
        "d[1] = \"一\"\n"
        "d[-2] = \"负\"\n"
        "d[真] = \"真\"\n"
        "d[1.0] = \"浮点\"\n"
        "d[2] = \"二\"\n"
        "打印(长度(d), d[1], d[真], d[1.0], d[-2])\n"
        "打印(d.键())\n"
        "d[1] = \"改\"\n"
        "打印(d.键(), d[1])\n"
    )
    assert _三引擎(源, tmp_path) == (
        "3 浮点 浮点 浮点 负\n[1, -2, 2]\n[1, -2, 2] 改\n"
    )


def test_字典大整数键走线性路径(tmp_path):
    源 = (
        "令 大 = 2 ** 60\n"
        "令 d = {}\n"
        "d[大] = \"一\"\n"
        "d[大 + 1] = \"二\"\n"
        "d[1] = \"小\"\n"
        "打印(长度(d), d[大], d[大 + 1], d[1], d.包含(大), d.包含(大 + 9))\n"
        "打印(d.弹出(大), d.包含(大), 长度(d))\n"
        "d[大] = \"再\"\n"
        "打印(d[大], d.键())\n"
    )
    assert _三引擎(源, tmp_path) == (
        "3 一 二 小 真 假\n一 假 2\n再 [1152921504606846977, 1, 1152921504606846976]\n"
    )


def test_字典删除与压缩后顺序不变(tmp_path):
    源 = (
        "令 d = {}\n"
        "遍历 i 在 范围(30)：\n"
        "    d[i] = i\n"
        "遍历 i 在 范围(20)：\n"
        "    d.弹出(i)\n"
        "打印(长度(d), d.键())\n"
        "打印(d[25], d.包含(5), d.获取(5, -1))\n"
        "令 d2 = {}\n"
        "令 键们 = [\"甲\", \"乙\", 1, \"丙\", 2, 3]\n"
        "遍历 k 在 键们：\n"
        "    d2[k] = k\n"
        "d2.弹出(\"乙\")\n"
        "d2.弹出(1)\n"
        "打印(d2.键(), d2.值(), d2.包含(\"乙\"), d2.包含(1))\n"
    )
    assert _三引擎(源, tmp_path) == (
        "10 [20, 21, 22, 23, 24, 25, 26, 27, 28, 29]\n"
        "25 假 -1\n"
        "['甲', '丙', 2, 3] ['甲', '丙', 2, 3] 假 假\n"
    )


def test_字典混合键相等与显示(tmp_path):
    源 = (
        "令 a = {1: \"甲\", \"b\": 2, 3: \"丙\"}\n"
        "令 b = {\"b\": 2, 3: \"丙\", 1: \"甲\"}\n"
        "打印(a == b, a != b, 长度(a))\n"
        "打印(a.键(), a.值())\n"
        "打印(a[1], a[\"b\"], a[3])\n"
    )
    assert _三引擎(源, tmp_path) == (
        "真 假 3\n[1, 'b', 3] ['甲', 2, '丙']\n甲 2 丙\n"
    )


def test_集合未受双表影响(tmp_path):
    源 = (
        "令 s = 集合([1, 真, 1.0, 2, -1])\n"
        "打印(s.转列表(), s.包含(1), s.包含(-1))\n"
        "s.移除(2)\n"
        "打印(s.转列表())\n"
        "令 d = {}\n"
        "d[1] = \"a\"\n"
        "d[-1] = \"b\"\n"
        "d[0] = \"c\"\n"
        "打印(d[0], d[1], d[-1], d.键())\n"
    )
    assert _三引擎(源, tmp_path) == "[1, 2, -1] 真 真\n[1, -1]\nc a b [1, -1, 0]\n"
