# -*- coding: utf-8 -*-
"""M367 · 记录解构（`令 点(横 = 甲, 纵 = 乙) = 某点`）与记录模式（`情形 拆 …`）。

判据照 `docs/路径图-0.4.x.md` §29.1 与 D224：
- 正例 corpus `tests/cases/66_记录解构与模式.jsh`：树遍历 / Python VM / Rust VM 输出
  逐字节一致且等于 `.out`；
- `令` 解构：按字段名绑定（部分字段、`_` 丢弃、嵌套、空模式），右值只求值一次；
  类型不对 / 字段不存在按 E2002 报可操作错（带「拿到什么类型」/可用字段）；
  按位置写、字面量、重复字段/变量、复合赋值按 E0201 报（提示怎么改）；
- `情形 拆` 记录模式：字面量（数字/文本/真/假/空/负数）、绑定、`_`/`其他`、嵌套、
  守卫、兜底、旧写法混用、无兜底不命中、只求值一次、控制流（返回/继续/中断）、
  绑定作用域遵循块级 `令`；旧 `情形 表达式：` 行为/AST 逐字节零变化；
- 三前端（Python / Rust / 自举）AST 与字节码逐字节同、错误诊断同；
- 格式化器幂等/token 等价、TextMate 高亮含 `拆`；语言卡 / 语言规格 / 前端契约 /
  D224 / 路径图 v56 / CHANGELOG / README / AGENTS 同步；
- 新 conformance 基线：222 语料（旧 219 不变 + 新 1 正例 2 错误），错误语料 103。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

POS = "tests/cases/66_记录解构与模式.jsh"
ERR1 = "tests/error_cases/103_记录模式_字段写重.jsh"
ERR2 = "tests/error_cases/104_记录解构_类型不对.jsh"
新种子SHA256 = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"  # M368 重冻（当前种子）
新种子字节 = 1535429

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG",
    "JISHI_HOME", "JISHI_JIT_DUMP", "JISHI_JIT_DUMP_ARM", "JISHI_SELFHOST_SEED",
    "JISHI_SELFHOST_AOT", "JISHI_FRONTEND",
)


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, extra: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(extra),
                       capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _py_ast(src: str, filename: str):
    from oracle.jishi.parser import parse_source
    from tools.conformance import jsonable
    return jsonable(parse_source(src, filename))


def _py_bytecode(src: str, filename: str):
    from oracle.jishi.compiler import compile_to_json
    return json.loads(compile_to_json(src, filename))


def _py_run(src: str, filename: str, engine: str) -> str:
    from oracle.jishi.compiler import compile_source
    from oracle.jishi.interpreter import run_source
    from oracle.jishi import vm as V
    buf = io.StringIO()
    with redirect_stdout(buf):
        if engine == "tree":
            run_source(src, filename)
        else:
            V.VM(compile_source(src, filename), filename).run()
    return buf.getvalue()


def _临时(src: str, tmp_path: Path, name: str) -> Path:
    p = tmp_path / f"{name}_{os.getpid()}.jsh"
    p.write_text(src, encoding="utf-8", newline="\n")
    return p


def _基线(rel: str) -> dict:
    import tools.conformance as C
    cid = C.corpus_id(rel)
    return json.loads((C.BASELINE_DIR / f"{cid}.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 一、正例：三执行器一致且等于 .out
# ---------------------------------------------------------------------------

@无宿主
def test_正例三执行器输出一致(tmp_path: Path):
    src = (ROOT / POS).read_text(encoding="utf-8")
    exp = (ROOT / "tests" / "cases" / "66_记录解构与模式.out").read_text(encoding="utf-8")
    tree = _py_run(src, POS, "tree")
    pyvm = _py_run(src, POS, "vm")
    assert tree == pyvm == exp, "Python 树遍历 / Python VM 输出与 .out 不一致"
    # Rust VM：吃 Python 前端编出的字节码
    bc = _py_bytecode(src, POS)
    bp = _临时(json.dumps(bc, ensure_ascii=False), tmp_path, "bc")
    bp = bp.with_suffix(".json")
    bp.write_text(json.dumps(bc, ensure_ascii=False), encoding="utf-8")
    rc, out, err = _跑([EXE, "--load-bytecode", bp])
    assert rc == 0 and err == b"", err[-300:]
    assert out.decode("utf-8") == exp, "Rust VM 输出与 .out 不一致"


# ---------------------------------------------------------------------------
# 二、令 解构：语义与错误
# ---------------------------------------------------------------------------

@无宿主
def test_令解构语义与错误信息(tmp_path: Path):
    头 = "记录 点：\n    横 = 0\n    纵 = 0\n记录 线段：\n    起点\n    终点\n"
    ok_src = 头 + (
        "令 点(横 = 甲) = 点(3, 4)\n"
        "令 点(纵 = 乙) = 点(3, 4)\n"
        "令 点(横 = _, 纵 = 丙) = 点(3, 4)\n"
        "令 点() = 点(3, 4)\n"
        "令 线段(起点 = 点(横 = 丁, 纵 = 戊), 终点 = _) = 线段(点(1, 2), 点(5, 6))\n"
        "打印(甲, 乙, 丙, 丁, 戊)\n"
    )
    p = _临时(ok_src, tmp_path, "ok")
    rc, out, err = _跑([EXE, p])
    assert rc == 0 and out.decode("utf-8") == "3 4 4 1 2\n", (out, err)

    # 右值只求值一次
    once = 头 + (
        "令 计数 = [0]\n"
        "函数 取()：\n"
        "    计数[0] = 计数[0] + 1\n"
        "    返回 点(7, 8)\n"
        "令 点(横 = 甲, 纵 = 乙) = 取()\n"
        "打印(甲, 乙, 计数[0])\n"
    )
    p = _临时(once, tmp_path, "once")
    rc, out, err = _跑([EXE, p])
    assert rc == 0 and out.decode("utf-8") == "7 8 1\n", (out, err)

    # 类型不对：E2002 + 说明拿到什么类型
    p = _临时(头 + "令 点(横 = 甲) = 123\n", tmp_path, "wrong")
    rc, out, err = _跑([EXE, p])
    文 = err.decode("utf-8", "replace")
    assert rc == 1 and "E2002" in 文 and "记录解构「点」需要类型为「点」的记录，但拿到「整数」" in 文
    # 另一记录类型也不收（名义类型）
    p = _临时(头 + "令 点(横 = 甲) = 线段(点(1, 2), 点(3, 4))\n", tmp_path, "wrong2")
    rc, out, err = _跑([EXE, p])
    文 = err.decode("utf-8", "replace")
    assert rc == 1 and "E2002" in 文 and "但拿到「线段」" in 文

    # 字段不存在：E2002 + 列出可用字段
    p = _临时(头 + "令 点(高 = 甲) = 点(1, 2)\n", tmp_path, "nofield")
    rc, out, err = _跑([EXE, p])
    文 = err.decode("utf-8", "replace")
    assert rc == 1 and "E2002" in 文 and "记录「点」没有字段「高」" in 文
    assert "记录「点」的字段：横、纵" in 文


# ---------------------------------------------------------------------------
# 三、语法错误矩阵：Python / Rust / 自举 三前端诊断逐字节一致
# ---------------------------------------------------------------------------

@无宿主
def test_语法错误矩阵三前端一致(tmp_path: Path):
    from oracle.jishi.parser import parse_source
    from oracle.jishi.errors import JishiError

    头 = "记录 点：\n    横 = 0\n    纵 = 0\n记录 线段：\n    起点\n    终点\n"
    错误们 = {
        "dup_field": 头 + "令 点(横 = 甲, 横 = 乙) = 点(1, 2)\n",
        "dup_var": 头 + "令 点(横 = 甲, 纵 = 甲) = 点(1, 2)\n",
        "nested_dup_var": 头 + "令 线段(起点 = 点(横 = 甲, 纵 = 甲), 终点 = _) = 线段(点(1, 2), 点(3, 4))\n",
        "positional_bind": 头 + "令 点(甲, 乙) = 点(1, 2)\n",
        "literal_bind": 头 + "令 点(横 = 0) = 点(1)\n",
        "compound": 头 + "令 点(横 = 甲) += 1\n",
        "positional_match": 头 + "匹配 点(1, 2)：\n    情形 拆 点(甲, 乙)：\n        打印(1)\n",
        "literal_expr": 头 + "匹配 点(1, 2)：\n    情形 拆 点(横 = 甲 + 1)：\n        打印(1)\n",
        "dup_match_var": 头 + "匹配 点(1, 2)：\n    情形 拆 点(横 = 甲, 纵 = 甲)：\n        打印(1)\n",
        "other_not_last": 头 + "匹配 点(1, 2)：\n    情形 拆 点(横 = 1)：\n        打印(1)\n    情形 其他：\n        打印(2)\n    情形 拆 点(横 = 2)：\n        打印(3)\n",
    }
    for 名, src in 错误们.items():
        lines = src.splitlines()
        # Python 参考诊断（含源码行渲染）
        try:
            parse_source(src, str(tmp_path / f"{名}.jsh"))
            raise AssertionError(f"{名} 应该解析失败")
        except JishiError as e:
            py_diag = {"code": e.code, "line": e.line, "col": e.col, "msg": e.message,
                       "hint": e.hint, "text": str(e).replace(str(tmp_path / f"{名}.jsh"), "FILE")}
        p = _临时(src, tmp_path, 名)
        rc, out, err = _跑([EXE, p])
        assert rc == 1, 名
        rust_text = err.decode("utf-8", "replace").replace(str(p), "FILE")
        rc2, out2, err2 = _跑([EXE, "--前端", "自举", p])
        assert rc2 == 1, 名
        self_text = err2.decode("utf-8", "replace").replace(str(p), "FILE")
        # 渲染里 Python 报错文本是「错误 E0201：…」块；Rust 宿主同形（三处逐字一致）
        assert rust_text == self_text, f"{名}：Rust 默认与自举前端诊断不一致\n{rust_text}\n---\n{self_text}"
        assert py_diag["code"] in rust_text and f":{py_diag['line']}:{py_diag['col']}" in rust_text, (
            名, py_diag, rust_text[:300])
        # 码 / 行 / 列 / 提示必须与 Python 参考一致
        assert f"错误 {py_diag['code']}：" in rust_text, (名, rust_text[:200])
        if py_diag["hint"]:
            assert py_diag["hint"] in rust_text, (名, py_diag["hint"], rust_text[-400:])


# ---------------------------------------------------------------------------
# 四、匹配记录模式：语义、守卫、求值一次、作用域、控制流
# ---------------------------------------------------------------------------

@无宿主
def test_记录模式语义与作用域(tmp_path: Path):
    src = """记录 点：
    横 = 0
    纵 = 0

函数 判(值)：
    匹配 值：
        情形 拆 点(横 = 0, 纵 = 纵0) 如果 纵0 > 0：
            返回 "竖正:" + 文本(纵0)
        情形 拆 点(横 = 横0, 纵 = 0) 如果 横0 > 0：
            返回 "横正:" + 文本(横0)
        情形 拆 点(横 = 横0, 纵 = 纵0)：
            返回 "一般:" + 文本(横0) + "," + 文本(纵0)
        情形 其他：
            返回 "其他"

打印(判(点(0, 3)), 判(点(0, -1)), 判(点(2, 0)), 判(点(2, 5)), 判("x"))

# 只求值一次
令 计数 = [0]
函数 取()：
    计数[0] = 计数[0] + 1
    返回 点(6, 7)
匹配 取()：
    情形 拆 点(横 = 1)：
        打印("错")
    情形 拆 点(横 = 横1, 纵 = 纵1)：
        打印("取", 横1, 纵1)
打印("次数", 计数[0])

# 字面量：文本/真/假/空/负数；_ / 其他 忽略
记录 标志：
    名
    开 = 假
    数 = 0
    备注 = 空
函数 标(v)：
    匹配 v：
        情形 拆 标志(名 = "甲", 开 = 真, 数 = -3)：
            返回 "甲"
        情形 拆 标志(名 = "乙", 开 = 假, 数 = 0, 备注 = 空)：
            返回 "乙"
        情形 拆 标志(名 = _, 数 = 其他)：
            返回 "别的"
        情形 其他：
            返回 "其他"
打印(标(标志("甲", 真, -3)), 标(标志("乙")), 标(标志("丙", 假, 9)))

# 嵌套 + 守卫 + 无兜底：不命中什么都不做
记录 线段：
    起点
    终点
令 日志 = []
匹配 线段(点(0, 0), 点(9, 9))：
    情形 拆 线段(起点 = 点(横 = 0, 纵 = 0), 终点 = 点(横 = 末横, 纵 = 末纵)) 如果 末横 > 5：
        日志.追加(文本(末横) + "," + 文本(末纵))
匹配 线段(点(0, 0), 点(9, 9))：
    情形 拆 线段(起点 = 点(横 = 1))：
        日志.追加("错")
打印(日志)

# 作用域：绑定遵循块级 令 规则——外层已有同名（此处是函数局部）会被赋值
函数 作用域测(值)：
    令 外 = "外"
    匹配 值：
        情形 拆 点(横 = 外)：
            打印("内", 外)
    打印("外", 外)
作用域测(点(42, 0))

# 控制流：继续 / 返回；旧写法混用
函数 找(值们)：
    遍历 项 在 值们：
        匹配 项：
            情形 拆 点(横 = 0)：
                继续
            情形 拆 点(横 = 横2) 如果 横2 > 0：
                返回 横2
            情形 其他：
                继续
    返回 -1
打印("找", 找([点(0, 1), 点(-2, 2), 点(8, 3)]))
函数 混(v)：
    匹配 v：
        情形 1, 2：
            返回 "旧"
        情形 拆 标志(名 = "甲")：
            返回 "甲"
        情形 5 如果 真：
            返回 "五"
        情形 其他：
            返回 "兜"
打印(混(1), 混(2), 混(标志("甲")), 混(5), 混(9))
"""
    p = _临时(src, tmp_path, "sem")
    rc, out, err = _跑([EXE, p])
    assert rc == 0, err.decode("utf-8", "replace")[-500:]
    got = out.decode("utf-8")
    期望 = (
        "竖正:3 一般:0,-1 横正:2 一般:2,5 其他\n"
        "取 6 7\n"
        "次数 1\n"
        "甲 乙 别的\n"
        "['9,9']\n"
        "内 42\n"
        "外 42\n"
        "找 8\n"
        "旧 旧 甲 五 兜\n"
    )
    assert got == 期望, got
    # Python 两个执行器同字
    assert _py_run(src, str(p), "tree") == 期望
    assert _py_run(src, str(p), "vm") == 期望


# ---------------------------------------------------------------------------
# 五、旧匹配行为零变化 + 拆 可作普通名字
# ---------------------------------------------------------------------------

@无宿主
def test_旧匹配零变化与拆作普通名字(tmp_path: Path):
    from oracle.jishi.parser import parse_source
    from oracle.jishi.ast_nodes import Assign, If, Name
    src_old = "匹配 x：\n    情形 1, 2：\n        打印(1)\n    情形 3 如果 x > 0：\n        打印(2)\n    情形 其他：\n        打印(3)\n"
    prog = parse_source(src_old, "old.jsh")
    # 旧脱糖：__匹配_1__ = x + 单层 If；绝不出现 __匹配已_N__
    assert isinstance(prog.body[0], Assign) and prog.body[0].target.id == "__匹配_1__"
    assert isinstance(prog.body[1], If)
    dump = json.dumps(_py_ast(src_old, "old.jsh"), ensure_ascii=False)
    assert "__匹配_1__" in dump and "__匹配已_" not in dump
    # 拆 是软前缀：普通变量/函数名照常可用
    src = "令 拆 = 5\n函数 拆2(x)：\n    返回 x + 1\n匹配 拆：\n    情形 拆：\n        打印(\"同名\", 拆2(1))\n    情形 其他：\n        打印(\"错\")\n"
    p = _临时(src, tmp_path, "soft")
    rc, out, err = _跑([EXE, p])
    assert rc == 0 and out.decode("utf-8") == "同名 2\n", (out, err)
    assert _py_run(src, str(p), "tree") == "同名 2\n"
    assert _py_run(src, str(p), "vm") == "同名 2\n"


# ---------------------------------------------------------------------------
# 六、三前端 AST / 字节码 / 诊断逐字节同 + 自举新种子
# ---------------------------------------------------------------------------

@无宿主
def test_三前端AST字节码与诊断一致(tmp_path: Path):
    from oracle.jishi import tokenizer as T
    if not T.rust_available():
        pytest.skip("Rust 前端扩展未构建（python core/build.py）")
    from oracle.jishi.errors import JishiError
    for rel in (POS, ERR1, ERR2):
        src = (ROOT / rel).read_text(encoding="utf-8")
        base = _基线(rel)
        # Python 前端 == 冻结基线（解析失败语料：ast 为 None，错误码要同）
        try:
            py_ast = _py_ast(src, rel); py_err = None
        except JishiError as e:
            py_ast = None; py_err = e.code
        assert py_ast == base["ast"], f"{rel} Python AST 与基线不一致"
        if base["ast"] is None:
            assert base["diagnostics"]["码"] == py_err, (rel, py_err)
        # Rust 前端（pyo3 扩展）== Python
        old = os.environ.get("JISHI_FRONTEND")
        os.environ["JISHI_FRONTEND"] = "rust"
        try:
            from oracle.jishi.parser import parse_source
            from tools.conformance import jsonable
            try:
                rust_ast = jsonable(parse_source(src, rel)); rust_err = None
            except JishiError as e:
                rust_ast = None; rust_err = e.code
        finally:
            if old is None:
                os.environ.pop("JISHI_FRONTEND", None)
            else:
                os.environ["JISHI_FRONTEND"] = old
        assert rust_ast == py_ast and rust_err == py_err, f"{rel} Rust 前端与 Python 不一致"
        # 自举语法器 AST == 基线（含 diagnostics）
        rc, out, err = _跑([EXE, "selfhost/语法.jsh", rel])
        assert rc == 0, err[-300:]
        got_ast = json.loads(out.decode("utf-8"))
        assert got_ast["ast"] == base["ast"], f"{rel} 自举 AST 不一致"
        assert got_ast["diagnostics"] == base["diagnostics"], f"{rel} 自举义语法诊断不一致"
        # 自举编译器 bytecode/diagnostics == 基线
        rc, out, err = _跑([EXE, "selfhost/编译.jsh", rel])
        assert rc == 0, err[-300:]
        got = json.loads(out.decode("utf-8"))
        assert got["bytecode"] == base["bytecode"], f"{rel} 自举 bytecode 不一致"
        assert got["diagnostics"] == base["diagnostics"], f"{rel} 自举 diagnostics 不一致"
        # 宿主 CLI：默认 rust vs --前端 自举 逐字节同（AST / 字节码 / 运行或报错）
        for extra in (["--ast", rel], ["--dump-bytecode", rel], ["--dump-bytecode", "--二进制", rel]):
            a = _跑([EXE, *extra])
            b = _跑([EXE, "--前端", "自举", *extra])
            assert a == b, (rel, extra)
    # 新种子与固定点
    seed = (ROOT / "selfhost" / "固定种子" / "编译.jbc").read_bytes()
    assert len(seed) == 新种子字节 and hashlib.sha256(seed).hexdigest() == 新种子SHA256
    rc, out, err = _跑([EXE, "--dump-bytecode", "--二进制", "selfhost/编译.jsh"])
    assert rc == 0 and out == seed


# ---------------------------------------------------------------------------
# 七、格式化 / 高亮 / 语言卡 / 语言规格 / 文档同步
# ---------------------------------------------------------------------------

def test_格式化高亮语言卡与文档同步():
    from oracle.jishi.formatter import format_source
    from oracle.jishi.tokenizer import tokenize
    src = "记录 点：\n    横 = 0\n    纵 = 0\n令 点(横=甲, 纵=乙) = 点(1, 2)\n匹配 点(1, 2)：\n    情形 拆 点(横=0, 纵=乙)：\n        打印(甲, 乙)\n"
    out = format_source(src, "f.jsh")
    assert out == format_source(out, "f.jsh"), "格式化不幂等"
    assert [(t.type, t.value) for t in tokenize(src, "f.jsh")] == [
        (t.type, t.value) for t in tokenize(out, "f.jsh")], "格式化改变了 token 流"
    assert "令 点(横 = 甲, 纵 = 乙) = 点(1, 2)" in out
    assert "情形 拆 点(横 = 0, 纵 = 乙)：" in out
    # 高亮：tmLanguage 有 拆 的上下文规则
    hl = json.loads((ROOT / "editors" / "vscode-jishi" / "syntaxes"
                     / "jishi.tmLanguage.json").read_text(encoding="utf-8"))
    assert "#recordpattern" in [x.get("include") for x in hl["patterns"] if "include" in x]
    assert "拆" in hl["repository"]["recordpattern"]["match"]
    assert hl["repository"]["recordpattern"]["match"].find("情形") >= 0

    # 语言卡（两宿主逐字节同）含 M367 说明
    a = _跑([EXE, "--ai-card"])
    b = _跑([sys.executable, "-m", "oracle.jishi.cli", "--ai-card"])
    assert a[0] == 0 and b[0] == 0 and a[1] == b[1], "两宿主 --ai-card 不一致"
    card = a[1].decode("utf-8")
    for 词 in ("记录解构（M367）", "令 点(横 = 甲, 纵 = 乙)", "记录模式（M367）", "情形 拆"):
        assert 词 in card, f"语言卡缺：{词}"
    # lang-spec：拆 不是关键字（软前缀），关键字集合不变
    spec = json.loads(_跑([EXE, "--lang-spec"])[1].decode("utf-8"))
    assert "拆" not in spec["keywords"] and "令" in spec["keywords"]
    pyspec = json.loads(_跑([sys.executable, "-m", "oracle.jishi.cli", "--lang-spec"])[1].decode("utf-8"))
    assert spec == pyspec

    # 文档同步
    spec_doc = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("M367", "情形 拆", "令 点(横 = 甲, 纵 = 乙) = 某点", "E0201"):
        assert 词 in spec_doc, f"语言规格缺：{词}"
    fc = (ROOT / "docs" / "前端契约.md").read_text(encoding="utf-8")
    assert "M367 的记录解构" in fc
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D224 · M367" in dd
    d224 = dd.split("## D224 · M367", 1)[1]
    for 词 in ("test_m367_destructure.py", "令 点(横 = 甲, 纵 = 乙) = 某点", "情形 拆",
               "不新增 AST 节点", "32df539a", "1,493,363", "222", "103", "M368"):
        assert 词 in d224, f"D224 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M367 ✅ 已交付" in plan and "下一站 **M368**" in plan
    assert "**v56（2026-12-30，M367" in plan
    # conformance 新基线
    import tools.conformance as C
    rels = [r for _cat, r in C.collect_corpus()]
    assert len(rels) == 226, f"conformance 语料应为 226，实得 {len(rels)}"
    for rel in (POS, ERR1, ERR2):
        assert rel in rels
        assert (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").is_file()
    errs = [r for r in rels if r.startswith("tests/error_cases/")]
    assert len(errs) == 106, f"错误语料应为 106，实得 {len(errs)}"
    ch = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    for 词 in ("M367", "test_m367_destructure.py", "情形 拆", "32df539a", "1,493,363"):
        assert 词 in 未发布, f"CHANGELOG 未发布缺：{词}"
    rd = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D224" in rd and "M367" in rd
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M367 ✅ 已交付（D224）" in ag or "M367 ✅ 已交付" in ag
