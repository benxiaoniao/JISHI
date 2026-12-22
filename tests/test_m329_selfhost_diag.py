# -*- coding: utf-8 -*-
"""M329 · 自举前端 ③：语法器②（诊断对齐 / 错误恢复 / 全量对拍）。

## 这一站做了什么（D185）

`selfhost/语法.jsh`（M328）在正常语料上 AST 已与参考逐节点相等，但语法失败时
只给了「大概能看」的诊断。本站把**语法错误诊断**逐字段对齐 `oracle/jishi/parser.py`
（与 `frontend/src/parser.rs`）：

- 报错工具照 `Parser._err` / `_err_at`：token 的 `line/col/end_col` 作
  `下划线`（闭区间 `[col, end_col]`；显式传 `(起,止)` 时按传的，如 E0106 只标
  关键字那几个字），`fix` 补 `line/col/length` 且位置由错误自身补；
- 六个语法错误类：E0106 关键字粘连（语法器在语句开头报）、E0201 意外的内容、
  E0202 缺代码块、E0203 少冒号、E0204 缺名字、E0205 括号没闭合；
  每处报错的 `码/标题/消息/提示/修正` 逐字照参考；
- 渲染复刻 `JishiError.render_one()`：标题 + `┌─ 文件:行:列` + 源码行（按行号
  从行表补，`with_source` 同一条）+ `~…^` 指示（`31` 起的宽下划线用 `~` 铺）+ 提示；
- 容错解析（M7.5）照抄：英文关键字/值/内建/不支持词的 `消息/提示/修正`，
  逻辑近义词（且/并且/或者/但是/可是/不）的提示，行首运算符/缩进的续行提示；
- `_需要符` 的「英文运算符（含 `not in` / `is not` 两词整体）→ 中文」提示、
  EOF 时往回找最近未闭开括号定位 E0205；
- 错误路径上的「恢复」：元组赋值试探解析失败恢复游标并清错、可选 `否则` /
  `否则如果` 分写、条件表达式/匹配守卫前瞻、块/匿名函数探测 —— 与参考逐条一致；
  参考语法阶段只抛第一处错（conformance `diagnostics` 也只记一条），没有「多处
  收集」契约；本站保证同一份多错输入报的**第一处**与参考逐字相同。

## 判据

1. `tests/error_cases` 101 个：34 个解析阶段失败（10 词法 + 24 语法）的
   `diagnostics` 整字典（含下划线/修正/渲染）与基线逐字段相等；67 个能过语法的
   AST 仍与基线逐节点相等；
2. 108 个自造错误样例覆盖 E0201–E0205 + E0106 全部错误族，诊断整字典与参考相等；
3. 多错输入只报第一处且与参考一致；
4. 三执行器（Rust VM / Python VM / 树遍历）对诊断输出逐字节相同；自举前端源码
   自身（`词法.jsh` / `语法.jsh`）三执行器也一致；
5. 正常语料 AST 100% 相同（219 conformance 语料重核）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path                            # noqa: E402
import conformance as C                                       # noqa: E402
from oracle.jishi import tokenizer as T                       # noqa: E402
from oracle.jishi.errors import JishiError                    # noqa: E402
from oracle.jishi.parser import parse_source                  # noqa: E402

RUST = rust_exe_path()
语法JSH = ROOT / "selfhost" / "语法.jsh"
词法JSH = ROOT / "selfhost" / "词法.jsh"


def _宿主前缀() -> list[str]:
    if RUST.is_file():
        return [str(RUST)]
    return [sys.executable, "-m", "oracle.jishi.cli"]


def _环境() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["JISHI_NO_GUI"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _跑(参: list[str], cwd: Path = ROOT, 超时: int = 300):
    r = subprocess.run(
        [str(x) for x in 参], cwd=str(cwd), env=_环境(),
        capture_output=True, input=b"", timeout=超时)
    return {
        "rc": r.returncode,
        "out": r.stdout.decode("utf-8", "replace"),
        "err": r.stderr.decode("utf-8", "replace"),
        "raw": r.stdout,
    }


def _描述差异(rel: str, d) -> str:
    路径, 期望, 实得 = d
    return (f"{rel} 在 `{路径}` 不一致：\n"
            f"  参考：{repr(期望)[:500]}\n"
            f"  自举：{repr(实得)[:500]}")


@pytest.fixture(scope="module")
def 语料产物(tmp_path_factory):
    """对 219 个 conformance 语料跑一次自举语法器（`--出`）。"""
    corpus = C.collect_corpus()
    rels = [rel for _cat, rel in corpus]
    out = tmp_path_factory.mktemp("m329_out")
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", str(out), *rels])
    assert r["rc"] == 0, f"自举语法器批量跑失败：{r['err'][-1200:]}"
    return rels, out


# ---------------------------------------------------------------------------
# ① tests/error_cases：解析阶段失败 34 个的诊断整字典逐字段相等
# ---------------------------------------------------------------------------

def test_错误语料解析阶段诊断与基线逐字段一致(语料产物):
    rels, out = 语料产物
    错误们 = [r for r in rels if r.startswith("tests/error_cases/")]
    assert len(错误们) == 101, f"错误语料应为 101，实得 {len(错误们)}"
    失败 = []
    阶段计数 = {"词法": 0, "语法": 0}
    码们 = set()
    for rel in 错误们:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        if base.get("ast") is None:
            # 解析阶段失败：诊断整字典（码/标题/消息/行/列/提示/下划线/修正/渲染）必须逐字段相等
            if got.get("ast") is not None:
                失败.append(f"{rel}：基线解析失败，自举却给了 AST")
                continue
            d = C.first_diff(base.get("diagnostics"), got.get("diagnostics"), "diagnostics")
            if d:
                失败.append(_描述差异(rel, d))
            else:
                阶段计数[got["diagnostics"]["阶段"]] = 阶段计数.get(got["diagnostics"]["阶段"], 0) + 1
                码们.add(got["diagnostics"]["码"])
        else:
            # 能过语法：AST 必须仍与基线一致；解析器自己不报诊断
            d = C.first_diff(base.get("ast"), got.get("ast"), "ast")
            if d:
                失败.append(_描述差异(rel, d))
            if got.get("diagnostics") is not None:
                失败.append(f"{rel}：能过语法却带了 diagnostics")
    assert not 失败, f"{len(失败)} 个错误语料不一致：\n" + "\n".join(失败[:6])
    assert 阶段计数 == {"词法": 10, "语法": 24}, 阶段计数
    assert {"E0101", "E0102", "E0103", "E0104", "E0105", "E0106",
            "E0201", "E0202", "E0203", "E0204", "E0205"} <= 码们, sorted(码们)


# ---------------------------------------------------------------------------
# ② 正常语料 AST 100% 相同（219 conformance）
# ---------------------------------------------------------------------------

def test_正常语料AST仍全量与基线相同(语料产物):
    rels, out = 语料产物
    assert len(rels) == 219
    失败 = []
    n_ok = 0
    for rel in rels:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        if base.get("ast") is not None:
            n_ok += 1
        d = C.first_diff(base.get("ast"), got.get("ast"), "ast")
        if d:
            失败.append(_描述差异(rel, d))
    assert not 失败, f"{len(失败)} 个语料 AST 不一致：\n" + "\n".join(失败[:6])
    assert n_ok == 185, n_ok


# ---------------------------------------------------------------------------
# ③ 108 个自造错误样例：E02xx 全部错误族（码/标题/消息/提示/下划线/修正/渲染）
# ---------------------------------------------------------------------------

错误样例 = {
    "missing_colon_if": "如果 真\n    打印(1)\n",
    "missing_colon_while": "当 真\n    打印(1)\n",
    "missing_colon_for": "遍历 x 在 列\n    打印(x)\n",
    "missing_colon_def": "函数 f()\n    返回 1\n",
    "missing_colon_class": "类 甲\n    :\n",
    "missing_colon_try": "尝试\n    打印(1)\n捕获：\n    :\n",
    "block_inline": "如果 真： 打印(1)\n",
    "block_noindent": "如果 真：\n打印(1)\n",
    "block_blank_end": "如果 真：\n\n",
    "blank_colon": "如果 真：\n    \n",
    "stmt_dedent_extra": "如果 真：\n    打印(1)\n  打印(2)\n",
    "glue_func": "函数值 = 1\n",
    "glue_else": "否则体 = 1\n",
    "en_def": "def f(x):\n    return x\n",
    "en_if": "if 真：\n    打印(1)\n",
    "en_val_true": "令 x = True\n",
    "en_val_none": "令 x = None\n",
    "en_val_and": "令 x = 1 and 2\n",
    "en_val_not_in": "令 x = 1 not in [1]\n",
    "en_val_is_not": "令 x = 1 is not 空\n",
    "en_builtin_print": "print(1)\n",
    "en_builtin_len": "令 n = len([1])\n",
    "en_unsupported_pass": "pass\n",
    "en_unsupported_lambda": "令 f = lambda x: x\n",
    "en_unsupported_with": "with x:\n    :\n",
    "lhs_star": "令 *余 = [1]\n",
    "lhs_dup_star": "令 a, *b, *c = [1]\n",
    "lhs_dstar": "令 a, **b = [1]\n",
    "lhs_no_eq": "令 a\n",
    "lhs_keyword_name": "令 类 = 1\n",
    "lhs_tuple_compound": "令 a, b += 1, 2\n",
    "tuple_call": "f(), x = 1, 2\n",
    "tuple_number": "1, 2 = 3, 4\n",
    "tuple_star_mix": "列[0], *余 = [1]\n",
    "tuple_dup_star": "*a, *b = 列\n",
    "tuple_target_expr": "甲 + 乙, x = 1, 2\n",
    "global_bad": "全局 1\n",
    "global_extra": "全局 甲 乙\n",
    "import_bad_src": "导入 x 从 y\n",
    "import_missing_alias": "导入 x 为\n",
    "import_bad_local": "导入 x 从 python 为\n",
    "with_no_as": "用 打开(\"a\")：\n    :\n",
    "with_bad_name": "用 打开(\"a\") 为 类：\n    :\n",
    "match_no_newline": "匹配 x： 情形 1：\n    打印(1)\n",
    "match_no_indent": "匹配 x：\n情形 1：\n    打印(1)\n",
    "match_non_case": "匹配 x：\n    打印(1)\n",
    "match_wild_not_last": "匹配 x：\n    情形 其他：\n        打印(1)\n    情形 1：\n        打印(2)\n",
    "match_missing_colon": "匹配 x\n    情形 1：\n        打印(1)\n",
    "enum_no_newline": "枚举 色： 红\n",
    "enum_no_indent": "枚举 色：\n红\n",
    "enum_need_value": "枚举 色：\n    甲 = 1.5\n    乙\n",
    "try_no_handler": "尝试：\n    打印(1)\n",
    "except_outside": "捕获 错误：\n    打印(1)\n",
    "finally_outside": "最终：\n    打印(1)\n",
    "case_outside": "情形 1：\n    打印(1)\n",
    "class_expr": "类 甲：\n    打印(1)\n",
    "class_assign_plus": "类 甲：\n    x += 1\n",
    "class_subscript": "类 甲：\n    x[0] = 1\n",
    "class_pass_name": "类 甲：\n    通过\n",
    "class_stmt_if": "类 甲：\n    如果 真：\n        打印(1)\n",
    "class_super_no_self": "类 甲：\n    函数 f()：\n        返回 超()\n",
    "class_super_stray": "超().叫()\n",
    "record_no_newline": "记录 点： 横 = 0\n",
    "record_no_indent": "记录 点：\n横 = 0\n",
    "record_colon_field": "记录 点：\n    ：\n",
    "record_dup": "记录 点：\n    横 = 0\n    横 = 1\n",
    "record_empty_default": "记录 点：\n    横 =\n",
    "record_order": "记录 点：\n    横 = 0\n    纵\n",
    "record_extra": "记录 点：\n    横 = 0 纵 = 1\n",
    "record_empty_fields": "记录 点：\n    # only comment\n",
    "param_dstar_twice": "函数 f(**a, **b)：\n    返回 1\n",
    "param_star_twice": "函数 f(*a, *b)：\n    返回 1\n",
    "param_after_star": "函数 f(*a, b)：\n    返回 1\n",
    "param_after_dstar": "函数 f(**a, b)：\n    返回 1\n",
    "param_star_ann": "函数 f(*a: 整数)：\n    返回 1\n",
    "param_star_def": "函数 f(*a = 1)：\n    返回 1\n",
    "param_order": "函数 f(a = 1, b)：\n    返回 1\n",
    "param_keyword": "函数 f(类)：\n    返回 1\n",
    "func_keyword_name": "函数 类()：\n    返回 1\n",
    "lambda_eof": "令 f = 函数(x)：\n",
    "lambda_empty": "令 f = 函数(x)：\n    ：\n",
    "lambda_inline_ret": "令 f = 函数(x)：返回 x\n",
    "lambda_inline_var": "令 f = 函数(x)：令 y = x\n",
    "lambda_missing_colon": "令 f = 函数(x) x\n",
    "ternary_no_else": "令 x = 1 如果 真\n",
    "atom_keyword": "令 x = 如果\n",
    "atom_value_eof": "令 x = 1 +\n",
    "missing_name_let": "令 = 1\n",
    "missing_attr": "甲.()\n",
    "unclosed_paren": "令 x = (1 + 2\n",
    "unclosed_bracket": "令 x = [1, 2\n",
    "unclosed_brace": "令 x = {\"a\": 1\n",
    "unclosed_call": "打印(1\n",
    "expect_op_comma": "打印(1 2)\n",
    "expect_colon_slice": "令 x = 列[1:2\n",
    "logical_and": "如果 甲 且 乙：\n    打印(1)\n",
    "logical_not": "如果 不 甲：\n    打印(1)\n",
    "stmt_number": "123\n",
    "stmt_fstring": "`值 {甲}`\n",
    "stmt_new": "新建 点()\n",
    "stmt_star": "*甲\n",
    "stmt_dedent_top": "    令 x = 1\n",
    "for_no_in": "遍历 x 列：\n    打印(x)\n",
    "lambda_paren_bad": "令 r = 应用(1, 函数(x)：\n    如果 x > 0：\n        返回 x\n     返回 -x\n)\n",
    "expr_leftover": "打印(1) 2\n",
    "call_kw_bad": "打印(甲 = )\n",
    "dict_missing_colon": "令 d = {\"a\" 1}\n",
    "dict_missing_val": "令 d = {\"a\": }\n",
    "list_trailing_ok": "令 x = [1, 2,]\n",
    "slice_bad_colon": "令 x = 列[1::]\n",
    "import_bad_kw": "导入 x 从 python 为 类\n",
    "toplevel_else": "否则：\n    打印(1)\n",
}

#: 上面这几条其实语法合法 —— 顺带复核它们的 AST 也一致
错误样例里的合法项 = {"stmt_number", "list_trailing_ok", "slice_bad_colon"}


def test_108错误样例覆盖全部E02xx错误族(tmp_path):
    for 名, 文 in 错误样例.items():
        (tmp_path / f"{名}.jsh").write_text(文, encoding="utf-8", newline="\n")
    名字们 = [f"{名}.jsh" for 名 in 错误样例]
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", "out", *名字们], cwd=tmp_path)
    assert r["rc"] == 0, r["err"][-1200:]
    失败 = []
    码们 = set()
    合法们 = []
    for 名, 文 in 错误样例.items():
        got = json.loads((tmp_path / "out" / f"{名}.json").read_text(encoding="utf-8"))
        lines = C._normalize_lines(文)
        try:
            T.tokenize(文, f"{名}.jsh")
        except JishiError as e:
            期望 = C._err_json(e, "词法", lines)
            d = C.first_diff(期望, got.get("diagnostics"), "diagnostics")
            if d:
                失败.append(_描述差异(名, d))
            else:
                码们.add(got["diagnostics"]["码"])
            continue
        try:
            exp_ast = C.jsonable(parse_source(文, f"{名}.jsh"))
        except JishiError as e:
            exp_ast = None
            期望 = C._err_json(e, "语法", lines)
        if exp_ast is None:
            if got.get("diagnostics") is None:
                失败.append(f"{名}：参考语法失败，自举却成功")
                continue
            d = C.first_diff(期望, got.get("diagnostics"), "diagnostics")
            if d:
                失败.append(_描述差异(名, d))
            else:
                码们.add(got["diagnostics"]["码"])
        else:
            合法们.append(名)
            d = C.first_diff(exp_ast, got.get("ast"), "ast")
            if d:
                失败.append(_描述差异(名, d))
    assert not 失败, f"{len(失败)} 个样例不一致：\n" + "\n".join(失败[:6])
    assert len(错误样例) >= 100
    assert set(合法们) == 错误样例里的合法项, 合法们
    assert {"E0201", "E0202", "E0203", "E0204", "E0205", "E0106"} <= 码们, sorted(码们)


# ---------------------------------------------------------------------------
# ④ 多错输入：只报第一处，与参考逐字一致（参考语法阶段不收集多处）
# ---------------------------------------------------------------------------

多错样例 = {
    "two_bad_colon": "如果 真\n    打印(1)\n当 假\n    打印(2)\n",
    "glue_then_missing_colon": "函数值 = 1\n如果 真\n    打印(1)\n",
    "bad_name_then_unclosed": "令 = 1\n令 x = (1\n",
    "en_then_other": "令 x = True\n令 y = 1 +\n",
}


def test_多错输入只报第一处与参考一致(tmp_path):
    for 名, 文 in 多错样例.items():
        (tmp_path / f"{名}.jsh").write_text(文, encoding="utf-8", newline="\n")
    名字们 = [f"{名}.jsh" for 名 in 多错样例]
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", "out", *名字们], cwd=tmp_path)
    assert r["rc"] == 0, r["err"][-800:]
    for 名, 文 in 多错样例.items():
        got = json.loads((tmp_path / "out" / f"{名}.json").read_text(encoding="utf-8"))
        lines = C._normalize_lines(文)
        try:
            parse_source(文, f"{名}.jsh")
            raise AssertionError(f"{名} 应当有语法错")
        except JishiError as e:
            期望 = C._err_json(e, "语法", lines)
        d = C.first_diff(期望, got.get("diagnostics"), "diagnostics")
        assert d is None, _描述差异(名, d)


# ---------------------------------------------------------------------------
# ⑤ 渲染与字段细节：下划线（含宽下划线的 ~ 铺法）、修正、提示、多行源码行
# ---------------------------------------------------------------------------

def test_语法诊断字段与渲染细节(tmp_path):
    期望 = {
        "tests/error_cases/30_英文关键字def.jsh": {"码": "E0201", "下划线": [1, 3],
                                                  "修": {"old": "def", "new": "函数", "line": 1, "col": 1, "length": 3}},
        "tests/error_cases/31_英文内建print.jsh": {"码": "E0201", "下划线": [1, 5],
                                                  "修": {"old": "print", "new": "打印", "line": 1, "col": 1, "length": 5}},
        "tests/error_cases/06_关键字粘连.jsh": {"码": "E0106", "下划线": [1, 2], "修": None},
        "tests/error_cases/42_类外超.jsh": {"码": "E0201", "下划线": [1, 1], "修": None},
        "tests/error_cases/46_括号没闭合.jsh": {"码": "E0205", "下划线": [7, 8], "修": None},
        "tests/error_cases/95_记录_字段写重.jsh": {"码": "E0201", "下划线": [5, 5], "修": None},
    }
    for rel, 要求 in 期望.items():
        r = _跑(_宿主前缀() + [str(语法JSH), rel])
        assert r["rc"] == 0, r["err"][-400:]
        dg = json.loads(r["out"])["diagnostics"]
        assert dg["码"] == 要求["码"], (rel, dg["码"])
        assert dg["下划线"] == 要求["下划线"], (rel, dg["下划线"])
        assert dg["修正"] == 要求["修"], (rel, dg["修正"])
        assert dg["阶段"] == "语法"
        if 要求["修"] is not None:
            起, 止 = 要求["下划线"]
            宽 = 止 - 起 + 1
            标记 = "~" * (宽 - 1) + "^"
            assert ("    │ " + " " * (起 - 1) + 标记) in dg["渲染"], dg["渲染"]
        # 所有渲染都应有标题头、位置行、源码行、^ 指示、结束竖线
        assert dg["渲染"].startswith("错误 " + dg["码"] + "："), dg["渲染"]
        assert f"{rel}:{dg['行']}:{dg['列']}" in dg["渲染"], dg["渲染"]
        assert "    │ " in dg["渲染"] and "^" in dg["渲染"], dg["渲染"]
        if dg["提示"] is not None:
            assert ("\n  提示：" + dg["提示"]) in dg["渲染"], dg["渲染"]


# ---------------------------------------------------------------------------
# ⑥ 三执行器（Rust VM / Python VM / 树遍历）诊断输出逐字节相同
# ---------------------------------------------------------------------------

def _自举AST(脚本: Path) -> dict:
    return C.jsonable(parse_source(脚本.read_text(encoding="utf-8"),
                                   "selfhost/" + 脚本.name))


@pytest.mark.skipif(not RUST.is_file(),
                    reason="三执行器对拍要 rust/target/release/jishi-rs")
def test_三执行器诊断输出逐字节相同(tmp_path):
    树 = _自举AST(语法JSH)
    ast_json = tmp_path / "语法ast.json"
    ast_json.write_text(json.dumps(树, ensure_ascii=False), encoding="utf-8")
    样本 = ["tests/error_cases/04_少了冒号.jsh",
            "tests/error_cases/06_关键字粘连.jsh",
            "tests/error_cases/88_匿名函数块缺缩进.jsh"]
    for rel in 样本:
        a = _跑([str(RUST), str(语法JSH), rel])
        b = _跑([sys.executable, "-m", "oracle.jishi.cli", str(语法JSH), rel])
        c = _跑([str(RUST), "--walk", str(ast_json), "selfhost/语法.jsh", rel])
        assert a["rc"] == 0 and b["rc"] == 0 and c["rc"] == 0, (
            rel, a["err"][-300:], b["err"][-300:], c["err"][-300:])
        assert a["raw"] == b["raw"], f"{rel} Rust VM / Python VM 输出不同"
        assert a["raw"] == c["raw"], f"{rel} Rust VM / 树遍历 输出不同"
        # 诊断也与基线整字典一致
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        assert json.loads(a["out"])["diagnostics"] == base["diagnostics"], rel


@pytest.mark.skipif(not RUST.is_file(),
                    reason="三执行器对拍要 rust/target/release/jishi-rs")
def test_自举前端源码自身三执行器一致(tmp_path):
    """check_engines 对「自举前端源码自身」：词法器与语法器两脚本各三执行器同输出。"""
    for 脚本, 参数 in (
        (词法JSH, ["--计数", "tests/cases/01_算术.jsh"]),
        (语法JSH, ["tests/cases/01_算术.jsh"]),
    ):
        树 = _自举AST(脚本)
        ast_json = tmp_path / (脚本.stem + "ast.json")
        ast_json.write_text(json.dumps(树, ensure_ascii=False), encoding="utf-8")
        a = _跑([str(RUST), str(脚本), *参数])
        b = _跑([sys.executable, "-m", "oracle.jishi.cli", str(脚本), *参数])
        c = _跑([str(RUST), "--walk", str(ast_json),
                "selfhost/" + 脚本.name, *参数])
        assert a["rc"] == 0 and b["rc"] == 0 and c["rc"] == 0, (
            脚本.name, a["err"][-300:], b["err"][-300:], c["err"][-300:])
        assert a["raw"] == b["raw"], f"{脚本.name} Rust VM / Python VM 输出不同"
        assert a["raw"] == c["raw"], f"{脚本.name} Rust VM / 树遍历 输出不同"
