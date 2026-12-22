# -*- coding: utf-8 -*-
"""M328 · 自举前端 ②：语法器①（全语法 AST，基石写 `selfhost/语法.jsh`）。

## 这一站做了什么（D184）

按 `oracle/jishi/parser.py`（参考）把**全部语法**用基石重写成递归下降 +
优先级爬升，输出与 `tools/conformance.py` 的 `ast` 阶段**同构的规范 AST**
（不另造节点格式）：

- 语句：`令` / 多目标赋值 / 解包 `*` / 裸元组赋值、如果/否则如果/否则（含
  `否则 如果` 分写）、遍历（多变量解包）、循环 N 次、当、中断/继续、
  函数（默认值 / 类型标注 / `*参数` / `**选项` / 返回类型标注）、类/继承 /
  `超()` 脱糖、记录（软关键字 `记录`）、返回、导入（python / 本地包 / 别名）、
  全局、抛出（含裸抛出）、尝试/捕获/最终、`用 … 为`（脱糖）、
  `匹配/情形/守卫`（脱糖）、`枚举`（脱糖）、匿名函数（单表达式 + M319 多语句块）；
- 表达式：优先级爬升（含 M318 位运算 `& | ^ << >>`）、`非` 与比较同级、
  链式比较、`**` 右结合、三元（脱糖成匿名函数立即调用）、切片、集合字面量 /
  集合推导式（脱糖成 `集合(...)`）、列表/字典推导式、插值字符串（脱糖成
  `$文本(...)` 的 `+` 链）、调用 / 关键字实参、属性（带 attr_line/attr_col）、
  下标、`新建`；脱糖临时名与行列全部照抄参考实现；
- 入口：单文件出阶段 JSON；`--出 <目录>` 按 `conformance.corpus_id` 批量写文件
  （可直接 `python tools/conformance.py compare --from <目录> --stage ast`）；
  `--计数` 只报语法树节点数；`--帮助`。
- **顺带修 Rust VM 属性内联缓存串名**：缓存槽按 `(code_idx, ip)` 哈希到 512 槽
  但不记属性名 —— 同实例、同类、同版本的两个不同属性撞槽时会把方法当字段返回
  （自举语法器跑 `tests/cases/01_算术.jsh` 就撞：`自身.记们` 读成方法）。
  缓存项加 `名: String` 并在命中时比对属性名。
- `--walk`（树遍历参考执行器）补上脚本参数透传（第 4 个参数起），这样树遍历
  也能跑要读命令行参数的自举前端；三执行器对同一输入输出逐字节一致。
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
from oracle.jishi.errors import JishiError                    # noqa: E402
from oracle.jishi.parser import parse_source                  # noqa: E402

RUST = rust_exe_path()
语法JSH = ROOT / "selfhost" / "语法.jsh"


def _宿主前缀() -> list[str]:
    """没有 Rust 发行宿主时退回 Python VM 跑同一份脚本（结论一样，只是慢）。"""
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


def _参考语法(src: str, 文件名: str):
    """返回 `("ok", ast_jsonable, None)` 或 `("err", None, 异常)`。"""
    try:
        return ("ok", C.jsonable(parse_source(src, 文件名)), None)
    except JishiError as e:
        return ("err", None, e)


def _描述差异(rel: str, d) -> str:
    路径, 期望, 实得 = d
    return (f"{rel} 在 `{路径}` 不一致：\n"
            f"  参考：{repr(期望)[:400]}\n"
            f"  自举：{repr(实得)[:400]}")


def _跟踪的jsh() -> list[str]:
    r = subprocess.run(
        ["git", "ls-files", "-z", "*.jsh"], cwd=str(ROOT), capture_output=True)
    rels = []
    if r.returncode == 0:
        rels = [x.replace("\\", "/") for x in r.stdout.decode("utf-8").split("\0") if x]
    if not rels:
        rels = [rel for _cat, rel in C.collect_corpus()]
    # 开发中 `selfhost/语法.jsh` 可能还没入库：存在就把它也扫进来
    if "selfhost/语法.jsh" not in rels and 语法JSH.is_file():
        rels = rels + ["selfhost/语法.jsh"]
    return rels


@pytest.fixture(scope="module")
def 全量产物(tmp_path_factory):
    """对全部跟踪 `.jsh` 跑一次自举语法器（`--出`），返回 (rels, outdir)。"""
    rels = _跟踪的jsh()
    out = tmp_path_factory.mktemp("m328_out")
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", str(out), *rels])
    assert r["rc"] == 0, f"自举语法器批量跑失败：{r['err'][-1200:]}"
    return rels, out


# ---------------------------------------------------------------------------
# ① 全部跟踪 .jsh：AST 与参考逐节点相等（解析失败的也要一致失败）
# ---------------------------------------------------------------------------

def test_全部跟踪jsh的AST与参考逐节点一致(全量产物):
    rels, out = 全量产物
    assert len(rels) >= 237, f"跟踪的 .jsh 怎么只有 {len(rels)} 个"
    for must in ("selfhost/词法.jsh", "selfhost/语法.jsh", "tools/对拍.jsh",
                 "examples/desktop/迷你地牢_游戏.jsh",
                 "oracle/jishi/stdlib-jishi/数据库.jsh"):
        assert must in rels, f"跟踪清单里没有 {must}"
    失败 = []
    n_ok = 0
    n_err = 0
    for rel in rels:
        f = out / f"{C.corpus_id(rel)}.json"
        assert f.is_file(), f"自举语法器没产出 {rel}（{f.name}）"
        got = json.loads(f.read_text(encoding="utf-8"))
        assert set(got) == {"ast", "diagnostics"}, f"{rel} 产物键不对：{sorted(got)}"
        src = (ROOT / rel).read_text(encoding="utf-8")
        种类, 期望, _ = _参考语法(src, rel)
        if 种类 == "ok":
            n_ok += 1
            if got.get("diagnostics") is not None:
                失败.append(f"{rel}：参考语法成功却带了 diagnostics")
                continue
            if got.get("ast") is None:
                失败.append(f"{rel}：参考语法成功，自举却给了 ast=null（{got.get('diagnostics')}）")
                continue
            d = C.first_diff(期望, got.get("ast"), "ast")
            if d:
                失败.append(_描述差异(rel, d))
        else:
            n_err += 1
            if got.get("ast") is not None:
                失败.append(f"{rel}：参考语法失败，自举却给了 AST")
            elif not got.get("diagnostics"):
                失败.append(f"{rel}：参考语法失败，自举没有 diagnostics")
    assert not 失败, f"{len(失败)} 个文件不一致：\n" + "\n".join(失败[:6])
    assert n_ok >= 200 and n_err >= 34, f"语料分布异常：成功 {n_ok} / 失败 {n_err}"


# ---------------------------------------------------------------------------
# ② conformance 的 219 个语料：ast 阶段逐节点一致（现成比较器）
# ---------------------------------------------------------------------------

def test_conformance比较器认可自举产物_ast全绿(全量产物):
    _rels, out = 全量产物
    # 全量产物是 237 个跟踪文件，按 219 个 conformance 语料逐个比 baseline.ast
    corpus = C.collect_corpus()
    assert len(corpus) == 219, f"conformance 语料应为 219，实得 {len(corpus)}"
    失败 = []
    for _cat, rel in corpus:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        d = C.first_diff(base.get("ast"), got.get("ast"), "ast")
        if d:
            失败.append(_描述差异(rel, d))
    assert not 失败, f"{len(失败)} 个 conformance 语料 ast 不一致：\n" + "\n".join(失败[:6])
    # 直接喂 conformance.py compare --stage ast（只认 219 语料，所以另跑一次目录）
    out2 = out.parent / (out.name + "_conf")
    out2.mkdir(exist_ok=True)
    rels = [rel for _cat, rel in corpus]
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", str(out2), *rels])
    assert r["rc"] == 0, r["err"][-800:]
    r2 = _跑([sys.executable, str(ROOT / "tools" / "conformance.py"),
            "compare", "--from", str(out2), "--stage", "ast"])
    assert r2["rc"] == 0, (r2["out"] + r2["err"])[-1500:]
    assert "219/219" in r2["out"] and "全部一致" in r2["out"], r2["out"][:500]


# ---------------------------------------------------------------------------
# ③ 边角 / 脱糖 / 新特性样例：AST 与参考逐节点一致
# ---------------------------------------------------------------------------

语法样例 = {
    "match_basic": "匹配 分：\n    情形 1, 2：\n        打印(1)\n    情形 3 如果 真：\n        打印(2)\n    情形 其他：\n        打印(3)\n",
    "match_guard_wild": "匹配 分：\n    情形 如果 分 > 90：\n        打印(1)\n    情形 其他 如果 分 > 60：\n        打印(2)\n    情形 其他：\n        打印(3)\n",
    "match_nested": "函数 f(x)：\n    匹配 x：\n        情形 1：\n            匹配 x：\n                情形 1：\n                    返回 1\n                情形 其他：\n                    返回 2\n        情形 其他：\n            返回 0\n",
    "match_only_wild": "匹配 甲：\n    情形 其他：\n        打印(1)\n        打印(2)\n",
    "match_underscore": "匹配 甲：\n    情形 _：\n        打印(1)\n",
    "enum_basic": "枚举 颜色：\n    红 = 1\n    绿\n    蓝\n",
    "enum_auto": "枚举 方向：\n    上\n    下\n    左\n    右\n",
    "enum_explicit": "枚举 颜色：\n    红 = 1\n    绿 = 5\n    蓝 = 2\n",
    "with_nested": "用 打开(\"a\") 为 f：\n    用 打开(\"b\") 为 g：\n        打印(f, g)\n",
    "ternary_nested": "令 x = 1 如果 真 否则 2 如果 假 否则 3\n",
    "ternary_paren": "令 x = (甲 如果 非 乙 否则 丙) 如果 丁 在 列 否则 戊\n",
    "comps": "令 a = [x * 2 遍历 x 在 列 如果 x > 0]\n令 b = {k: v 遍历 k 在 列 如果 k}\n令 c = {x 遍历 x 在 列}\n令 d = {1, 2, 3}\n令 e = {}\n",
    "fstrings": "令 a = `你好 {名} 和 {甲 + {乙: 1}} }} {{ \\n`\n令 d = `{a}{b}{c}`\n令 e = `x{\"a\" + \"b\"}y`\n令 g = `值{[1, 2][0]}完`\n令 h = `{甲 如果 真 否则 1}`\n",
    "supers": "类 动物：\n    函数 说(自身)：\n        返回 \"a\"\n类 狗 继承 动物：\n    函数 说(自身)：\n        函数 内()：\n            返回 超().说()\n        返回 超().说() + \"汪\"\n",
    "multiassign": "令 a, b = 1, 2\n令 c, *d = [1, 2]\n甲, 对象.字段, 列[0] = 1, 2, 3\n",
    "for_unpack": "遍历 甲, *乙 在 列：\n    打印(甲)\n遍历 丙 在 列：\n    打印(丙)\n",
    "params": "函数 f(a, b: 文本, c = 1, d: 模块.类型 = 空, *余, **选项) -> 模块.结果类型：\n    全局 甲, 乙\n    返回 a\n",
    "lambdas": "令 f = 函数(x)：x * 2\n令 g = 函数(x, y = 1)：\n    令 z = x + y\n    返回 z\n令 r = 调用(1, 函数(x)：\n    返回 x + 1\n)\n",
    "slices": "令 a = 列[1:2:3]\n令 b = 列[:]\n令 c = 列[::-1]\n令 d = 列[1:]\n令 e = 列[:2]\n令 f = 列[::2]\n令 g = 列[1::2]\n",
    "kwcall": "打印(1, 甲 = 2, 乙 = 3,)\n令 xs = [1, 2,]\n令 d = {\"a\": 1, \"b\": 2,}\n",
    "records": "记录 点：\n    横\n    纵 = 0\n记录 点2：\n    横 = 1\n令 记录 = []\n记录.追加(1)\n令 甲 = 点(1)\n令 乙 = 甲.改(纵 = 3)\n",
    "bitops": "令 a = 1 | 2 ^ 3 & 4 << 5 >> 6\n令 b = a & 1 | 2 ^ 3\n令 c = a\nc &= 1\nc |= 2\nc ^= 3\nc <<= 1\nc >>= 1\n",
    "iftwo": "如果 假：\n    打印(1)\n否则 如果 真：\n    打印(2)\n否则：\n    打印(3)\n",
    "loops": "循环 3 次：\n    继续\n循环 3：\n    中断\n当 真：\n    中断\n",
    "imports": "导入 文本\n导入 文本 为 t\n导入 math 从 python\n导入 math 从 python 为 数\n导入 包 从 本地包\n导入 包 从 本地包 为 p\n",
    "trys": "尝试：\n    抛出\n捕获：\n    :\n捕获 错误：\n    打印(1)\n捕获 为 e：\n    打印(e)\n捕获 错误 为 e：\n    打印(e)\n最终：\n    :\n",
    "strings": "令 a = \"a\\nb\\t\\r\\\\\\\"\\'\\0\\q\"\n令 b = 'x'\n令 c = “中文”\n令 d = 「引」\n令 e = \"\"\"多\n行\"\"\" + \"x\"\n令 f = \"\"\"首行\n尾\"\"\"\n",
    "singular": "令 甲 = -5\n令 乙 = 非 甲 == 1\n令 丙 = 非 真 与 假\n令 丁 = - - 甲\n",
    "bare_assign": "甲 = 1\n甲 += 2\n对象.字段 = 3\n列[0] = 4\n列[i][j] = 5\n",
    "misc": "断言(真, \"好\")\n令 空甲 = 空\n令 新 = 新建 点(1)\n",
    "soft_record": "令 记录 = []\n记录.追加(1)\n令 匹配组 = 2\n",
}


def test_边角与脱糖样例AST与参考一致(tmp_path):
    for 名, 文 in 语法样例.items():
        (tmp_path / f"{名}.jsh").write_text(文, encoding="utf-8", newline="\n")
    名字们 = [f"{名}.jsh" for 名 in 语法样例]
    r = _跑(_宿主前缀() + [str(语法JSH), "--出", "out", *名字们], cwd=tmp_path)
    assert r["rc"] == 0, r["err"][-1200:]
    失败 = []
    for 名, 文 in 语法样例.items():
        got = json.loads((tmp_path / "out" / f"{名}.json").read_text(encoding="utf-8"))
        种类, 期望, 错 = _参考语法(文, f"{名}.jsh")
        assert 种类 == "ok", f"测试样例 {名} 自己不是合法程序：{错}"
        d = C.first_diff(期望, got.get("ast"), "ast")
        if d:
            失败.append(_描述差异(名, d))
    assert not 失败, f"{len(失败)} 个样例不一致：\n" + "\n".join(失败[:6])


# ---------------------------------------------------------------------------
# ④ 词法 / 语法失败时的产物形状
# ---------------------------------------------------------------------------

def test_失败语料产出ast为null且诊断带阶段(tmp_path):
    # 词法失败：E0101（03） / 语法失败：E0203（04） / E0106 粘连（06）
    期望 = {
        "tests/error_cases/03_缩进对不上.jsh": ("词法", "E0101"),
        "tests/error_cases/04_少了冒号.jsh": ("语法", "E0203"),
        "tests/error_cases/06_关键字粘连.jsh": ("语法", "E0106"),
    }
    for rel, (阶段, 码) in 期望.items():
        r = _跑(_宿主前缀() + [str(语法JSH), rel])
        assert r["rc"] == 0, (rel, r["err"][-500:])
        obj = json.loads(r["out"])
        assert set(obj) == {"ast", "diagnostics"}, sorted(obj)
        assert obj["ast"] is None, rel
        dg = obj["diagnostics"]
        assert dg["阶段"] == 阶段, (rel, dg["阶段"])
        assert dg["码"] == 码, (rel, dg["码"])
        for 键 in ("码", "标题", "消息", "行", "列", "提示", "下划线", "修正", "渲染"):
            assert 键 in dg, (rel, 键)
        assert "错误 " + dg["码"] + "：" in dg["渲染"], dg["渲染"][:100]


# ---------------------------------------------------------------------------
# ⑤ 三执行器（Rust VM / Python VM / 树遍历）逐字节相同
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(),
                    reason="三执行器对拍要 rust/target/release/jishi-rs")
def test_三执行器输出逐字节相同(tmp_path):
    自举树 = C.jsonable(parse_source(
        语法JSH.read_text(encoding="utf-8"), "selfhost/语法.jsh"))
    ast_json = tmp_path / "语法ast.json"
    ast_json.write_text(json.dumps(自举树, ensure_ascii=False), encoding="utf-8")
    样本 = ["tests/cases/01_算术.jsh", "tests/cases/16_插值字符串边界.jsh",
            "tests/error_cases/04_少了冒号.jsh"]
    for rel in 样本:
        a = _跑([str(RUST), str(语法JSH), rel])
        b = _跑([sys.executable, "-m", "oracle.jishi.cli", str(语法JSH), rel])
        c = _跑([str(RUST), "--walk", str(ast_json), "selfhost/语法.jsh", rel])
        assert a["rc"] == 0 and b["rc"] == 0 and c["rc"] == 0, (
            rel, a["err"][-300:], b["err"][-300:], c["err"][-300:])
        assert a["raw"] == b["raw"], f"{rel} Rust VM / Python VM 输出不同"
        assert a["raw"] == c["raw"], f"{rel} Rust VM / 树遍历 输出不同"


# ---------------------------------------------------------------------------
# ⑥ 顺带修：Rust VM 属性缓存不能只看槽碰撞不认属性名
# ---------------------------------------------------------------------------

def test_RustVM属性缓存不串名_自举语法器实跑基线(tmp_path):
    """M328 现场发现：属性缓存槽按 `(code_idx, ip)` 哈希到 512 槽但不记属性名。
    同一实例、同类、版本号没变时，两个不同属性撞槽会把方法当字段返回 ——
    自举语法器（70+ 方法）一跑 `tests/cases/01_算术.jsh` 就撞：
    `自身.记们` 读成方法。修法：缓存项记下属性名（`名: String`），命中时比对。
    这里用「自举语法器产物必须等于基线 AST」钉住（修前会在 Rust VM 里报
    「<方法> 不能取下标」/「类型错误」）。
    """
    rel = "tests/cases/01_算术.jsh"
    r = _跑(_宿主前缀() + [str(语法JSH), rel])
    assert r["rc"] == 0, (r["out"][:300], r["err"][-800:])
    got = json.loads(r["out"])
    base = json.loads(
        (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
    d = C.first_diff(base.get("ast"), got.get("ast"), "ast")
    assert d is None, _描述差异(rel, d)


# ---------------------------------------------------------------------------
# ⑦ 命令行模式与参数错
# ---------------------------------------------------------------------------

def test_命令行模式_帮助计数出目录与参数错误(tmp_path):
    r = _跑(_宿主前缀() + [str(语法JSH), "--帮助"])
    assert r["rc"] == 0
    for 键 in ("selfhost/语法.jsh", "--出", "--计数"):
        assert 键 in r["out"], f"--帮助 里缺 {键}"

    rel = "tests/cases/01_算术.jsh"
    src = (ROOT / rel).read_text(encoding="utf-8")
    期望节点 = 0

    def 数节点(对象):
        nonlocal 期望节点
        if isinstance(对象, dict):
            if "类型" in 对象:
                期望节点 += 1
            for v in 对象.values():
                数节点(v)
        elif isinstance(对象, list):
            for v in 对象:
                数节点(v)

    数节点(C.jsonable(parse_source(src, rel)))
    r2 = _跑(_宿主前缀() + [str(语法JSH), "--计数", rel])
    assert r2["rc"] == 0, r2["err"][-500:]
    assert r2["out"].strip() == str(期望节点), (r2["out"], 期望节点)

    # 单文件：stdout 是一份合法 JSON；节点结构齐全（Program 带 line=1/col=1）
    r3 = _跑(_宿主前缀() + [str(语法JSH), rel])
    assert r3["rc"] == 0, r3["err"][-500:]
    obj = json.loads(r3["out"])
    assert obj["diagnostics"] is None
    assert obj["ast"]["类型"] == "Program" and obj["ast"]["line"] == 1 and obj["ast"]["col"] == 1
    assert obj["ast"]["body"][0]["类型"] == "Assign" and obj["ast"]["body"][0]["decl"] is True

    # --出 自动建目录
    目标 = tmp_path / "新目录" / "再一层"
    r4 = _跑(_宿主前缀() + [str(语法JSH), "--出", str(目标), rel], cwd=ROOT)
    assert r4["rc"] == 0, r4["err"][-500:]
    f = 目标 / f"{C.corpus_id(rel)}.json"
    assert f.is_file()
    assert json.loads(f.read_text(encoding="utf-8")) == obj

    r5 = _跑(_宿主前缀() + [str(语法JSH), "--不存在"])
    assert r5["rc"] != 0 and "不认识的参数" in r5["err"]
    r6 = _跑(_宿主前缀() + [str(语法JSH)])
    assert r6["rc"] != 0 and "至少一个" in r6["err"]
    r7 = _跑(_宿主前缀() + [str(语法JSH), "tests/cases/01_算术.jsh",
                            "tests/cases/02_变量.jsh"])
    assert r7["rc"] != 0 and "一次只能看一个文件" in r7["err"]
    r8 = _跑(_宿主前缀() + [str(语法JSH), "--出"])
    assert r8["rc"] != 0 and "后面要跟一个目录" in r8["err"]


# ---------------------------------------------------------------------------
# ⑧ 性能口径入口（bench_frontend.py --自举 的「自举语法」节）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(),
                    reason="`--自举` 性能实测要 Rust 宿主（rust/target/release/jishi-rs）")
def test_bench_frontend自举语法入口():
    r = _跑([sys.executable, str(ROOT / "tools" / "bench_frontend.py"),
            "--lines", "800", "--rounds", "1", "--stage", "tokens", "--自举"],
           超时=300)
    assert r["rc"] == 0, (r["out"] + r["err"])[-1500:]
    assert "自举语法" in r["out"] and "AST 节点" in r["out"], r["out"][-800:]
    assert "只算节点" in r["out"]
