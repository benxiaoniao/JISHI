# -*- coding: utf-8 -*-
"""M368 · 带载荷枚举（变体类型）与匹配（语法 ②）。

判据照 `docs/路径图-0.4.x.md` §29.2 与 D225：
- 正例 corpus `tests/cases/67_带载荷枚举.jsh`：树遍历 / Python VM / Rust VM 输出逐字节
  一致且等于 `.out`；
- 构造（位置/命名/混用、零字段变体）、字段读取、不可变 + `.改`、判等（值语义）、
  哈希（字典键/集合）、打印/`转储`、`类型`/`是实例`、JSON（`{"变体": …, "字段": …}`）；
- 匹配：变体标签、字段子模式（字面量/绑定/`_`/`其他`/嵌套）、守卫、兜底、混用旧写法、
  只求值一次、控制流、`令` 变体解构；无兜底且含变体模式未命中 → 运行期 `值错误`
  `E2005`「匹配不到：…」；纯旧/记录模式行为不变；
- 三前端（Python / Rust / 自举）语法诊断与 AST/字节码逐字节同；
- 运行期错误矩阵：Python 宿主 `--json-errors` 与 Rust 宿主逐字段同；
- 种子重冻 + AOT 缓存绑定；格式化幂等/token 等价、高亮/语言卡/语言规格/前端契约/
  执行架构/D225/路径图/CHANGELOG/README/AGENTS 同步；conformance 226 / 错误语料 106。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

POS = "tests/cases/67_带载荷枚举.jsh"
ERR1 = "tests/error_cases/105_枚举变体_字段写重.jsh"
ERR2 = "tests/error_cases/106_枚举匹配_漏兜底.jsh"
ERR3 = "tests/error_cases/107_枚举解构_类型不对.jsh"
新种子SHA256 = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"
新种子字节 = 1535429
AOT绑定 = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"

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
    e["PYTHONPATH"] = str(ROOT) + os.pathsep + e.get("PYTHONPATH", "")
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


def _json错误(宿主: str, p: Path) -> dict:
    if 宿主 == "python":
        rc, out, err = _跑([sys.executable, "-m", "oracle.jishi.cli", "--json-errors", p])
    else:
        rc, out, err = _跑([EXE, "--json-errors", p])
    raw = out if out.strip() else err
    doc = json.loads(raw.decode("utf-8"))
    assert doc.get("ok") is False, (宿主, raw[:200])
    return doc["errors"][0]


# ---------------------------------------------------------------------------
# 一、正例：三执行器一致且等于 .out
# ---------------------------------------------------------------------------

@无宿主
def test_正例三执行器输出一致(tmp_path: Path):
    src = (ROOT / POS).read_text(encoding="utf-8")
    exp = (ROOT / "tests" / "cases" / "67_带载荷枚举.out").read_text(encoding="utf-8")
    tree = _py_run(src, POS, "tree")
    pyvm = _py_run(src, POS, "vm")
    assert tree == pyvm == exp, "Python 树遍历 / Python VM 输出与 .out 不一致"
    # Rust VM：吃 Python 前端编出的字节码
    bc = _py_bytecode(src, POS)
    bp = _临时(json.dumps(bc, ensure_ascii=False), tmp_path, "bc").with_suffix(".json")
    bp.write_text(json.dumps(bc, ensure_ascii=False), encoding="utf-8")
    rc, out, err = _跑([EXE, "--load-bytecode", bp])
    assert rc == 0 and err == b"", err[-300:]
    assert out.decode("utf-8") == exp, "Rust VM 输出与 .out 不一致"


# ---------------------------------------------------------------------------
# 二、构造 / 字段 / 判等 / 哈希 / JSON / 转储 / 不可变
# ---------------------------------------------------------------------------

@无宿主
def test_构造字段判等哈希JSON与不可变(tmp_path: Path):
    src = """枚举 表达式：
    数字(值)
    加法(左, 右)
    无

令 a = 表达式.加法(表达式.数字(1), 表达式.数字(2))
令 b = 表达式.加法(左 = 表达式.数字(1), 右 = 表达式.数字(2))
令 c = 表达式.加法(表达式.数字(1), 表达式.数字(3))
打印(a == b, a != c, a == 表达式.无())
打印(类型(a), 类型(表达式), 类型(表达式.数字))
打印(是实例(a, 表达式), 是实例(a, 表达式.加法), 是实例(a, 表达式.数字), 是实例(a, 表达式.加法))
打印(文本(表达式.数字), 文本(表达式.数字(3)))
打印(a.左.值, a.右.值, a.改(右 = 表达式.无()))
打印(转储(表达式.加法(表达式.数字(1), 表达式.无())))
导入 json
令 表 = {表达式.数字(1): "一", 表达式.无(): "无", 表达式.加法(表达式.数字(1), 表达式.数字(2)): "加"}
打印(表[表达式.数字(1)], 表[表达式.无()], 表[a])
令 集 = 集合()
集.添加(表达式.无())
集.添加(表达式.数字(1))
集.添加(表达式.数字(1))
打印(长度(集), 表达式.无() 在 集, 表达式.数字(2) 在 集)
打印(json.转文本(表达式.加法(表达式.数字(1), 表达式.无())))
打印(json.转文本(表达式.数字(3), 缩进 = 2))
"""
    p = _临时(src, tmp_path, "sem")
    rc, out, err = _跑([EXE, p])
    assert rc == 0, err.decode("utf-8", "replace")[-500:]
    got = out.decode("utf-8")
    exp = (
        "真 真 假\n"
        "表达式 实例 枚举 表达式 变体构造器\n"
        "真 真 假 真\n"
        "表达式.数字 表达式.数字(3)\n"
        "1 2 表达式.加法(表达式.数字(1), 表达式.无())\n"
        "表达式.加法(\n  左: 表达式.数字(\n    值: 1\n  ),\n  右: 表达式.无()\n)\n"
        "一 无 加\n"
        "2 真 假\n"
        "{\"变体\": \"表达式.加法\", \"字段\": {\"左\": {\"变体\": \"表达式.数字\", \"字段\": {\"值\": 1}}, \"右\": {\"变体\": \"表达式.无\", \"字段\": {}}}}\n"
        "{\n  \"变体\": \"表达式.数字\",\n  \"字段\": {\n    \"值\": 3\n  }\n}\n"
    )
    assert got == exp, got
    assert _py_run(src, str(p), "tree") == exp
    assert _py_run(src, str(p), "vm") == exp


# ---------------------------------------------------------------------------
# 三、匹配与令解构：守卫/嵌套/求值一次/作用域/控制流/漏兜底
# ---------------------------------------------------------------------------

@无宿主
def test_变体模式与令解构语义(tmp_path: Path):
    src = """枚举 树：
    叶(值)
    节(左, 右)
    止

函数 求和(t)：
    匹配 t：
        情形 拆 树.叶(值 = n)：
            返回 n
        情形 拆 树.节(左 = l, 右 = r) 如果 长度(转储(l)) > 3：
            返回 求和(l) + 求和(r)
        情形 拆 树.止：
            返回 0
        情形 其他：
            返回 -1
函数 判(t)：
    匹配 t：
        情形 拆 树.节(左 = 树.叶(值 = 1), 右 = _)：
            返回 "左一"
        情形 拆 树.节(左 = 树.叶(值 = x), 右 = 树.止)：
            返回 "叶空" + 文本(x)
        情形 其他：
            返回 "别"
令 树1 = 树.节(树.叶(1), 树.节(树.叶(2), 树.叶(3)))
打印(求和(树1), 求和(树.叶(9)), 求和(树.止()))
打印(判(树1), 判(树.节(树.叶(4), 树.止())), 判(树.止()))
# 令 解构 + 嵌套（变量类型）
令 树.节(左 = 树.叶(值 = x), 右 = _) = 树1
打印("解构", x)
# 求值一次 + 作用域（外层已有同名会被赋值）
令 计数 = [0]
函数 取()：
    计数[0] = 计数[0] + 1
    返回 树.叶(5)
函数 作用域测()：
    令 外 = 0
    匹配 取()：
        情形 拆 树.叶(值 = 外)：
            打印("内", 外)
    打印("外", 外)
作用域测()
打印("次数", 计数[0])
# 控制流 + 旧写法混用
函数 找(项们)：
    遍历 项 在 项们：
        匹配 项：
            情形 1, 2：
                继续
            情形 拆 树.叶(值 = 值) 如果 值 > 5：
                返回 值
            情形 其他：
                继续
    返回 -1
打印("找", 找([1, 树.叶(3), 树.止(), 树.叶(8)]))
# 旧式匹配（纯记录模式/旧写法）无兜底不中仍是空操作；含变体模式无兜底不中要报错
匹配 树.止()：
    情形 拆 树.叶：
        打印("错")
ν_ok = 1
""".replace("ν_ok = 1", "")
    # 上面这个源里最后一段故意无兜底且不中 → 会抛错；放到独立测试
    p = _临时(src.split("# 旧式匹配")[0], tmp_path, "sem2")
    rc, out, err = _跑([EXE, p])
    assert rc == 0, err.decode("utf-8", "replace")[-500:]
    got = out.decode("utf-8")
    exp = (
        "6 9 0\n"
        "左一 叶空4 别\n"
        "解构 1\n"
        "内 5\n"
        "外 5\n"
        "次数 1\n"
        "找 8\n"
    )
    assert got == exp, got
    assert _py_run(src.split("# 旧式匹配")[0], str(p), "tree") == exp
    assert _py_run(src.split("# 旧式匹配")[0], str(p), "vm") == exp

    # 含变体模式、无兜底、不中 → 值错误「匹配不到」；写其他就不报；纯记录模式保持旧空操作
    bad = "枚举 树：\n    叶(值)\n    止\n匹配 树.止()：\n    情形 拆 树.叶：\n        打印(1)\n"
    p2 = _临时(bad, tmp_path, "nomatch")
    rc, out, err = _跑([EXE, p2])
    文 = err.decode("utf-8", "replace")
    assert rc == 1 and "E2005" in 文 and "匹配不到：树.止() 没有匹配上任何情形，也没有写「情形 其他」兜底" in 文
    good = "枚举 树：\n    叶(值)\n    止\n匹配 树.止()：\n    情形 拆 树.叶：\n        打印(1)\n    情形 其他：\n        打印(\"兜\")\n"
    p3 = _临时(good, tmp_path, "fallback")
    rc, out, err = _跑([EXE, p3])
    assert rc == 0 and out.decode("utf-8") == "兜\n", (rc, out, err)
    # 纯记录模式无兜底不中：仍为旧空操作（M367 行为不变）
    rec = "记录 点：\n    横 = 0\n匹配 点(1)：\n    情形 拆 点(横 = 2)：\n        打印(1)\n打印(\"过\")\n"
    p4 = _临时(rec, tmp_path, "recmatch")
    rc, out, err = _跑([EXE, p4])
    assert rc == 0 and out.decode("utf-8") == "过\n", (rc, out, err)


# ---------------------------------------------------------------------------
# 四、语法错误矩阵：Python / Rust / 自举 三前端诊断一致
# ---------------------------------------------------------------------------

@无宿主
def test_语法错误矩阵三前端一致(tmp_path: Path):
    from oracle.jishi.parser import parse_source
    from oracle.jishi.errors import JishiError

    头 = "枚举 表达式：\n    数字(值)\n    加法(左, 右)\n    无\n"
    cases = {
        "dup_field": "枚举 表达式：\n    数字(值, 值)\n",
        "dup_variant": "枚举 表达式：\n    数字(值)\n    数字(左)\n",
        "mixed_value": "枚举 表达式：\n    数字(值)\n    红 = 1\n",
        "annotation": "枚举 表达式：\n    数字(值：整数)\n",
        "bind_no_paren": 头 + "令 表达式.数字 = 某值\n",
        "bind_dup_field": 头 + "令 表达式.数字(值 = 甲, 值 = 乙) = 表达式.数字(1)\n",
        "bind_dup_var": 头 + "令 表达式.加法(左 = 甲, 右 = 甲) = 表达式.数字(1)\n",
        "match_no_eq": 头 + "匹配 表达式.数字(1)：\n    情形 拆 表达式.数字(值)：\n        打印(1)\n",
        "match_dup_var": 头 + "匹配 表达式.加法(表达式.数字(1), 表达式.数字(2))：\n    情形 拆 表达式.加法(左 = 甲, 右 = 甲)：\n        打印(1)\n",
        "match_bad_value": 头 + "匹配 表达式.数字(1)：\n    情形 拆 表达式.数字(值 = 甲 + 1)：\n        打印(1)\n",
        "other_not_last": 头 + "匹配 表达式.数字(1)：\n    情形 拆 表达式.数字(值 = 2)：\n        打印(1)\n    情形 其他：\n        打印(2)\n    情形 拆 表达式.无：\n        打印(3)\n",
    }
    for 名, src in cases.items():
        # Python 参考
        try:
            parse_source(src, str(tmp_path / f"{名}.jsh"))
            raise AssertionError(f"{名} 应该解析失败")
        except JishiError as e:
            py = (e.code, e.line, e.col, e.message, e.hint)
        p = _临时(src, tmp_path, 名)
        # Rust 宿主默认前端
        rc, out, err = _跑([EXE, "--json-errors", p])
        assert rc == 1, 名
        doc = json.loads((out if out.strip() else err).decode("utf-8"))
        e0 = doc["errors"][0]
        rs = (e0["code"], e0["line"], e0["col"], e0["message"], e0.get("hint"))
        assert rs == py, (名, rs, py)
        # 自举语法器
        rc2, out2, err2 = _跑([EXE, "selfhost/语法.jsh", p])
        assert rc2 == 0, (名, err2[-300:])
        sh = json.loads(out2.decode("utf-8"))
        assert sh["ast"] is None and sh["diagnostics"] is not None, 名
        d = sh["diagnostics"]
        sh_t = (d["码"], d["行"], d["列"], d["消息"], d.get("提示"))
        assert sh_t == py, (名, sh_t, py)


# ---------------------------------------------------------------------------
# 五、运行期错误矩阵：Python 宿主 / Rust 宿主 --json-errors 逐字段同
# ---------------------------------------------------------------------------

@无宿主
def test_运行期错误矩阵两宿主一致(tmp_path: Path):
    头 = "枚举 表达式：\n    数字(值)\n    加法(左, 右)\n    无\n"
    cases = {
        "wrong_variant": 头 + "打印(表达式.不存在)\n",
        "no_field": 头 + "打印(表达式.数字(1).高)\n",
        "too_many": 头 + "打印(表达式.数字(1, 2))\n",
        "unknown_kw": 头 + "打印(表达式.数字(高 = 2))\n",
        "missing": 头 + "打印(表达式.数字())\n",
        "dup_arg": 头 + "打印(表达式.数字(1, 值 = 2))\n",
        "immutable": 头 + "令 a = 表达式.数字(1)\na.值 = 2\n",
        "enum_assign": 头 + "表达式.x = 1\n",
        "upd_no_kw": 头 + "打印(表达式.数字(1).改())\n",
        "upd_pos": 头 + "打印(表达式.数字(1).改(2))\n",
        "upd_bad": 头 + "打印(表达式.数字(1).改(高 = 2))\n",
        "destr_type": 头 + "令 表达式.数字(值 = x) = 123\n",
        "destr_variant": 头 + "令 表达式.数字(值 = x) = 表达式.无()\n",
        "match_none": 头 + "匹配 表达式.无()：\n    情形 拆 表达式.数字：\n        打印(1)\n",
        "ctor_not_callable": 头 + "打印(表达式(1))\n",
        "ctor_attr": 头 + "打印(表达式.数字.值)\n",
        "toomany_zero": 头 + "打印(表达式.无(1))\n",
    }
    for 名, src in cases.items():
        p = _临时(src, tmp_path, 名)
        py = _json错误("python", p)
        rs = _json错误("rust", p)
        for k in ("code", "title", "message", "line", "col", "hint"):
            assert py.get(k) == rs.get(k), (名, k, py.get(k), rs.get(k))
        # 同时确认 Python 两个执行器都抛同样信息的 JishiError
        from oracle.jishi.errors import JishiError
        from oracle.jishi.compiler import compile_source
        from oracle.jishi.interpreter import run_source
        from oracle.jishi import vm as V
        for eng in ("tree", "vm"):
            try:
                with redirect_stdout(io.StringIO()):
                    if eng == "tree":
                        run_source(src, str(p))
                    else:
                        V.VM(compile_source(src, str(p)), str(p)).run()
                raise AssertionError(f"{名}/{eng} 应该抛错")
            except JishiError as e:
                assert (e.code, e.message, e.line, e.col, e.hint) == (
                    py["code"], py["message"], py["line"], py["col"], py["hint"]), (
                    名, eng, e.code, e.message, e.hint)


# ---------------------------------------------------------------------------
# 六、三前端 AST / 字节码 / 诊断逐字节同 + 自举新种子
# ---------------------------------------------------------------------------

@无宿主
def test_三前端AST字节码与诊断一致(tmp_path: Path):
    from oracle.jishi import tokenizer as T
    if not T.rust_available():
        pytest.skip("Rust 前端扩展未构建（python core/build.py）")
    from oracle.jishi.errors import JishiError
    for rel in (POS, ERR1, ERR2, ERR3):
        src = (ROOT / rel).read_text(encoding="utf-8")
        base = _基线(rel)
        try:
            py_ast = _py_ast(src, rel); py_err = None
        except JishiError as e:
            py_ast = None; py_err = e.code
        assert py_ast == base["ast"], f"{rel} Python AST 与基线不一致"
        if base["ast"] is None:
            assert base["diagnostics"]["码"] == py_err, (rel, py_err)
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
        rc, out, err = _跑([EXE, "selfhost/语法.jsh", rel])
        assert rc == 0, err[-300:]
        got_ast = json.loads(out.decode("utf-8"))
        assert got_ast["ast"] == base["ast"], f"{rel} 自举 AST 不一致"
        assert got_ast["diagnostics"] == base["diagnostics"], f"{rel} 自举语法诊断不一致"
        rc, out, err = _跑([EXE, "selfhost/编译.jsh", rel])
        assert rc == 0, err[-300:]
        got = json.loads(out.decode("utf-8"))
        assert got["bytecode"] == base["bytecode"], f"{rel} 自举 bytecode 不一致"
        assert got["diagnostics"] == base["diagnostics"], f"{rel} 自举 diagnostics 不一致"
        for extra in (["--ast", rel], ["--dump-bytecode", rel], ["--dump-bytecode", "--二进制", rel]):
            a = _跑([EXE, *extra])
            b = _跑([EXE, "--前端", "自举", *extra])
            assert a == b, (rel, extra)
    seed = (ROOT / "selfhost" / "固定种子" / "编译.jbc").read_bytes()
    assert len(seed) == 新种子字节 and hashlib.sha256(seed).hexdigest() == 新种子SHA256
    rc, out, err = _跑([EXE, "--dump-bytecode", "--二进制", "selfhost/编译.jsh"])
    assert rc == 0 and out == seed


@无宿主
def test_固定种子与AOT缓存绑定():
    seed = (ROOT / "selfhost" / "固定种子" / "编译.jbc").read_bytes()
    assert len(seed) == 新种子字节 and hashlib.sha256(seed).hexdigest() == 新种子SHA256
    manifest = (ROOT / "selfhost" / "固定种子" / "种子.json").read_text(encoding="utf-8")
    assert 新种子SHA256 in manifest
    # 本机 AOT 缓存是 .gitignore 的构建产物：重新生成到临时目录核对绑定与可重复
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        rc, out, err = _跑([sys.executable, "tools/自举固定点.py", "--原生",
                            "--输出目录", d])
        assert rc == 0, (out, err)
        文 = out.decode("utf-8", "replace")
        assert f"固定种子绑定：{AOT绑定}" in 文
        gen = (Path(d) / "编译.jaot").read_bytes()
        # AOT 产物按后端架构生成机器码（x64 2905 B / arm64 2309 B），不钉死字节数；
        # 只钉格式、绑定、确定性再生成与产物上限（M360 硬上限 64KiB）。
        assert gen.startswith(b"JSA1") and 0 < len(gen) <= 64 * 1024
        再 = Path(d) / "再生成"
        再.mkdir()
        rc2, out2, err2 = _跑([sys.executable, "tools/自举固定点.py", "--原生",
                               "--输出目录", str(再)])
        assert rc2 == 0, (out2, err2)
        assert (再 / "编译.jaot").read_bytes() == gen, "同一主机两次 AOT 缓存不一致"
        repo = ROOT / "selfhost" / "固定种子" / "编译.jaot"
        if repo.is_file():
            assert repo.read_bytes() == gen


# ---------------------------------------------------------------------------
# 七、格式化 / 语言卡 / 语言规格 / 文档同步
# ---------------------------------------------------------------------------

def test_格式化高亮语言卡与文档同步():
    from oracle.jishi.formatter import format_source
    from oracle.jishi.tokenizer import tokenize
    src = ("枚举 表达式：\n    数字(值)\n    加法(左, 右)\n    无\n"
           "令 x = 表达式.加法(表达式.数字(1), 表达式.无())\n"
           "匹配 x：\n    情形 拆 表达式.加法(左=表达式.数字(值=1), 右=rr) 如果 真：\n"
           "        打印(rr)\n"
           "    情形 拆 表达式.数字：\n        打印(0)\n"
           "    情形 其他：\n        打印(-1)\n"
           "令 表达式.加法(左=ll, 右=_) = x\n")
    out = format_source(src, "f.jsh")
    assert out == format_source(out, "f.jsh"), "格式化不幂等"
    assert [(t.type, t.value) for t in tokenize(src, "f.jsh")] == [
        (t.type, t.value) for t in tokenize(out, "f.jsh")], "格式化改变了 token 流"
    assert "    数字(值)" in out and "情形 拆 表达式.加法(左 = 表达式.数字(值 = 1), 右 = rr) 如果 真：" in out
    # 高亮：枚举/拆 规则已在（M367），无需新增也不会漏
    hl = json.loads((ROOT / "editors" / "vscode-jishi" / "syntaxes"
                     / "jishi.tmLanguage.json").read_text(encoding="utf-8"))
    assert "#recordpattern" in [x.get("include") for x in hl["patterns"] if "include" in x]
    assert "枚举" in (ROOT / "editors" / "vscode-jishi" / "syntaxes"
                       / "jishi.tmLanguage.json").read_text(encoding="utf-8")

    # 语言卡（两宿主逐字节同）含 M368 说明
    a = _跑([EXE, "--ai-card"])
    b = _跑([sys.executable, "-m", "oracle.jishi.cli", "--ai-card"])
    assert a[0] == 0 and b[0] == 0 and a[1] == b[1], "两宿主 --ai-card 不一致"
    card = a[1].decode("utf-8")
    for 词 in ("带载荷枚举（M368", "枚举 表达式：", "表达式.数字(3)", "匹配不到",
               "{\"变体\": \"表达式.数字\"", "json.转文本"):
        assert 词 in card, f"语言卡缺：{词}"
    # lang-spec：关键字/内建集合不变（没有新关键字；$造枚举 是内部名不进清单）
    spec = json.loads(_跑([EXE, "--lang-spec"])[1].decode("utf-8"))
    assert "枚举" in spec["keywords"] and "拆" not in spec["keywords"]
    assert "$造枚举" not in [b_["name"] for b_ in spec["builtins"]]
    pyspec = json.loads(_跑([sys.executable, "-m", "oracle.jishi.cli", "--lang-spec"])[1].decode("utf-8"))
    assert spec == pyspec

    # 文档同步
    spec_doc = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("8.12.1 带载荷枚举", "M368", "表达式.数字(3)", "匹配不到", "E2005", "8.12.1"):
        assert 词 in spec_doc, f"语言规格缺：{词}"
    fc = (ROOT / "docs" / "前端契约.md").read_text(encoding="utf-8")
    assert "M368 的带载荷 `枚举`" in fc
    ea = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "枚举值/枚举类/变体构造器" in ea
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D225 · M368" in dd
    d225 = dd.split("## D225 · M368", 1)[1]
    for 词 in ("test_m368_variants.py", "表达式.数字(3)", "匹配不到", "不新增 AST 节点",
               "b1eb4a87", "1,533,262", "226", "106", "自举", "12,579", "M369"):
        assert 词 in d225, f"D225 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M368 ✅ 已交付" in plan and "下一站 **M369**" in plan
    assert "**v57（2026-12-31，M368" in plan
    import tools.conformance as C
    rels = [r for _cat, r in C.collect_corpus()]
    assert len(rels) == 226, f"conformance 语料应为 226，实得 {len(rels)}"
    for rel in (POS, ERR1, ERR2, ERR3):
        assert rel in rels
        assert (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").is_file()
    errs = [r for r in rels if r.startswith("tests/error_cases/")]
    assert len(errs) == 106, f"错误语料应为 106，实得 {len(errs)}"
    ch = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    for 词 in ("M368", "test_m368_variants.py", "表达式.数字(3)", "b1eb4a87", "1,533,262"):
        assert 词 in 未发布, f"CHANGELOG 未发布缺：{词}"
    rd = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D225" in rd and "M368" in rd
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M368 ✅ 已交付（D225）" in ag or "M368 ✅ 已交付" in ag
