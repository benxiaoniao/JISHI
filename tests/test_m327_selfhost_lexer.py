# -*- coding: utf-8 -*-
"""M327 · 自举前端 ①：词法器（基石写，`selfhost/词法.jsh`）。

## 这一站做了什么（D183）

按 `docs/语言规格.md` 把 `oracle/jishi/tokenizer.py`（参考）与
`frontend/src/tokenizer.rs`（Rust 前端）的**完整词法**用基石重写一份：

- 关键字（纯 CJK 词才查表；`记录` / `改` 是软关键字 → 原样 NAME）、
  中文/ASCII 混合标识符、数字（整数任意精度 / 小数 / 科学计数）、
  单双引号与中文引号字符串、三引号跨行、反引号插值字符串、转义表、
  单行与 `#- … -#` 多行注释、全角标点归一、Tabs=4 缩进折算与
  INDENT/DEDENT、括号内忽略换行、M319 括号内匿名函数块缩进栈、
  全部运算符（含 M318 位运算）、E0101–E0105 词法错误与行列文案；
- 输出就是 `tools/conformance.py` 冻结的 `tokens` / `diagnostics` 阶段
  同构 JSON（不另造 token 格式）：成功 `{"tokens": [...], "diagnostics": null}`，
  词法失败 `{"tokens": null, "diagnostics": {...}}`（含 `渲染` 整段文本）；
- `--出 <目录>` 按 `conformance.corpus_id` 规则写 `<扁平 id>.json`，
  直接喂给 `python tools/conformance.py compare --from <目录> --stage tokens`；
- `--计数` 只报 token 数（性能基线用）；`--粘连` 查关键字粘连前缀
  （口径同 `glue_prefix`，报不报 E0106 由语法器决定 —— M228）。

## 判据

1. **全部跟踪的 `.jsh`（236 个，含 219 个 conformance 语料 + tools/ + desktop/ +
   `_test.jsh`）** tokens 流与 Python 参考逐项相等；
2. `tests/error_cases`（101 个）里 10 个词法失败语料的诊断（码 / 标题 / 消息 / 行 / 列 /
   提示 / 下划线 / 修正 / **渲染**）与参考**逐字段相等**，E0101–E0105 五种码都覆盖；
3. `conformance.py compare --from <自举产物> --stage tokens` 219/219 全绿（现成比较器）；
4. 边界输入（BOM / CRLF / 孤立 CR / 无末尾换行 / 空文件 / 全角 / 插值 / 三引号 /
   缩进与匿名块 / 报错）与固定种子随机样本全部与参考一致；
5. 两宿主（Rust VM / Python VM）跑自举词法输出逐字节相同；
6. 性能用 `tools/bench_frontend.py --自举` 同口径实测登记（不设硬阈值）。
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path                            # noqa: E402
import conformance as C                                       # noqa: E402
from oracle.jishi import tokenizer as T                                   # noqa: E402
from oracle.jishi.errors import JishiError                                 # noqa: E402

RUST = rust_exe_path()
词法JSH = ROOT / "selfhost" / "词法.jsh"

#: 没有 Rust 发行宿主时退回 Python VM 跑同一份脚本（结论一样，只是慢）。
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


def _参考分词(src: str, 文件名: str):
    """Python 参考前端对同一份源码的结果：`("ok", tokens, None)` 或 `("err", None, 诊断)`。"""
    tk = T.Tokenizer(src, 文件名)
    try:
        return ("ok", [C.jsonable(t) for t in tk.tokenize()], None)
    except JishiError as e:
        return ("err", None, C._err_json(e, "词法", tk.lines))


def _描述差异(rel: str, d):
    路径, 期望, 实得 = d
    return (f"{rel} 在 `{路径}` 不一致：\n"
            f"  参考：{repr(期望)[:400]}\n"
            f"  自举：{repr(实得)[:400]}")


def _跟踪的jsh() -> list[str]:
    """git 跟踪的全部 `.jsh`（相对仓库根、用 `/` 分隔，顺序同 git）。"""
    r = subprocess.run(
        ["git", "ls-files", "-z", "*.jsh"], cwd=str(ROOT), capture_output=True)
    if r.returncode == 0:
        rels = [x.replace("\\", "/") for x in r.stdout.decode("utf-8").split("\0") if x]
        if rels:
            return rels
    # 兜底：至少覆盖 conformance 语料（正常环境走 git 那条，拿到 236 个）
    return [rel for _cat, rel in C.collect_corpus()]


@pytest.fixture(scope="module")
def 全量产物(tmp_path_factory):
    """对全部跟踪 `.jsh` 跑一次自举词法（`--出` 一个目录），返回 (rels, outdir)。"""
    rels = _跟踪的jsh()
    out = tmp_path_factory.mktemp("m327_out")
    r = _跑(_宿主前缀() + [str(词法JSH), "--出", str(out), *rels])
    assert r["rc"] == 0, f"自举词法批量跑失败：{r['err'][-1200:]}"
    return rels, out


# ---------------------------------------------------------------------------
# ① 全量语料：tokens 与参考逐项相等
# ---------------------------------------------------------------------------

def test_全部跟踪jsh的token流与参考逐项一致(全量产物):
    rels, out = 全量产物
    assert len(rels) >= 236, f"跟踪的 .jsh 怎么只有 {len(rels)} 个"
    for must in ("tools/对拍.jsh", "examples/desktop/迷你地牢_游戏.jsh",
                 "oracle/jishi/stdlib-jishi/数据库.jsh"):
        assert must in rels, f"跟踪清单里没有 {must}"
    失败 = []
    n_err = 0
    for rel in rels:
        f = out / f"{C.corpus_id(rel)}.json"
        assert f.is_file(), f"自举词法没产出 {rel}（{f.name}）"
        got = json.loads(f.read_text(encoding="utf-8"))
        src = (ROOT / rel).read_text(encoding="utf-8")
        种类, 期望, 期望诊断 = _参考分词(src, rel)
        if 种类 == "ok":
            if got.get("diagnostics") is not None:
                失败.append(f"{rel}：分词成功却带了 diagnostics")
                continue
            d = C.first_diff(期望, got.get("tokens"), "tokens")
            if d:
                失败.append(_描述差异(rel, d))
        else:
            n_err += 1
            if got.get("tokens") is not None:
                失败.append(f"{rel}：参考词法失败，自举却给了 tokens")
                continue
            if got.get("diagnostics") != 期望诊断:
                失败.append(_描述差异(rel, C.first_diff(期望诊断, got.get("diagnostics"),
                                                 "diagnostics")))
    assert not 失败, f"{len(失败)} 个文件不一致：\n" + "\n".join(失败[:6])
    assert n_err == 10, f"词法失败的语料应为 10 个，实得 {n_err}"


# ---------------------------------------------------------------------------
# ② 词法错误：E0101–E0105 每个字段（含渲染）与参考一致
# ---------------------------------------------------------------------------

def test_词法错误语料的诊断与参考逐字一致(全量产物):
    rels, out = 全量产物
    错误们 = [r for r in rels if r.startswith("tests/error_cases/")]
    assert len(错误们) == 101, f"错误语料应为 101 个，实得 {len(错误们)}"
    命中 = {}
    for rel in 错误们:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        src = (ROOT / rel).read_text(encoding="utf-8")
        种类, 期望, 期望诊断 = _参考分词(src, rel)
        if 种类 == "ok":
            assert got.get("diagnostics") is None, f"{rel} 不该有词法诊断"
            assert C.first_diff(期望, got.get("tokens"), "tokens") is None, rel
        else:
            got_diag = got.get("diagnostics")
            assert got.get("tokens") is None, rel
            assert got_diag == 期望诊断, _描述差异(rel, C.first_diff(期望诊断, got_diag,
                                                               "diagnostics"))
            命中.setdefault(got_diag["码"], []).append(rel)
    assert sorted(命中) == ["E0101", "E0102", "E0103", "E0104", "E0105"], f"词法错误码覆盖：{sorted(命中)}"
    assert sum(len(v) for v in 命中.values()) == 10
    # 每条渲染都要有「错误 E01xx：…」+ 源码行 + 「^」指示
    for rel in 错误们:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        dg = got.get("diagnostics")
        if dg is not None:
            assert dg["阶段"] == "词法"
            assert f"错误 {dg['码']}：" in dg["渲染"]
            assert rel in dg["渲染"] and "│" in dg["渲染"] and "^" in dg["渲染"]


# ---------------------------------------------------------------------------
# ③ 现成比较器认自举产物
# ---------------------------------------------------------------------------

def test_conformance比较器认可自举产物_tokens全绿(全量产物):
    _rels, out = 全量产物
    r = _跑([sys.executable, str(ROOT / "tools" / "conformance.py"),
            "compare", "--from", str(out), "--stage", "tokens"])
    assert r["rc"] == 0, (r["out"] + r["err"])[-1200:]
    assert "219/219" in r["out"], r["out"][:500]
    assert "全部一致" in r["out"], r["out"][:500]


# ---------------------------------------------------------------------------
# ④ 边界输入 + 固定种子随机样本
# ---------------------------------------------------------------------------

#: 手挑的边角：BOM / 换行 / 空文件 / 注释 / 全角 / 数字 / 引号 / 三引号 / 插值 /
#: 缩进（Tab、混用、全角空格）/ 括号内匿名块 / 五种词法错误。
边界用例 = {
    "empty": "",
    "blank_lines": "\n\n   \n\t\n",
    "bom": "\ufeff令 a = 1\n",
    "bom_mid": "令 a = 1\n\ufeff令 b = 2\n",
    "crlf": "令 a = 1\r\n如果 真：\r\n    打印(a)\r\n",
    "cr": "令 a = 1\r如果 真：\r    打印(a)\r",
    "no_tail_nl": "令 a = 1",
    "space_only_no_nl": "   ",
    "comment_only": "# hi\n#- block\nstill -#\n",
    "block_inline": "令 a = 1 #- c -# + 2\n",
    "block_inline_open": "令 a = 1 #- c\n令 b = 2\n",
    "block_line_open_close": "#- a -#\n令 a=1\n",
    "fullwidth": "令 a＝1，b＝2：打印（a）\n",
    "fullwidth_quote": "令 a = “你好”\n令 b = ‘x’\n令 c = 「y」\n令 d = 『z』\n",
    "fullwidth_space_mid": "令 a = 1　+　2\n",
    "nums": "令 a = 1. .5 1e5 1E+5 1e-5 1e 00 007 1..2 1.e3\n"
            "令 b = 123456789012345678901234567890\n",
    "strings": "令 a = \"a\\nb\\tc\\rd\\\\e\\q\\\"\\'\"\n令 b = 'x'\n"
               "令 c = \"\"\"multi\nline\n\"\"\"\n令 d = \"\"\"x\"\"\" + \"y\"\n",
    "triple_rest": "令 a = \"\"\"one\n\"\"\" + 1\n",
    "triple_after": "令 a = \"\"\"one\ntwo\"\"\"如果 真：\n    打印(1)\n",
    "triple_eof": "令 a = \"\"\"one\ntwo",
    "triple_esc": "令 a = \"\"\"a\\\n b\n\"\"\"\n",
    "fstr": "令 a = `你好 {名} 和 {甲 + {乙: 1}} }} {{ \\n`\n",
    "fstr_empty": "令 a = ``\n令 b = `{}`\n令 c = `{ }`\n",
    "fstr_err1": "令 a = `没有结束\n",
    "fstr_err2": "令 a = `值 {甲`\n",
    "fstr_err3": "令 a = `abc\\\n",
    "esc_eol": "令 a = \"abc\\\n",
    "unclosed": "令 a = \"abc\n",
    "indent_ok": "如果 真：\n    如果 真：\n        打印(1)\n    打印(2)\n打印(3)\n",
    "indent_bad": "如果 真：\n    打印(1)\n   打印(2)\n",
    "indent_tab": "如果 真：\n\t打印(1)\n",
    "indent_mix": "如果 真：\n \t打印(1)\n",
    "indent_fw": "如果 真：\n　打印(1)\n",
    "indent_fw_tab": "如果 真：\n　\t打印(1)\n",
    "paren_newline": "令 a = [1,\n  2,\n    3]\n打印(a)\n",
    "lambda_block": "令 f = 函数(x)：\n    返回 x\n打印(f(1))\n",
    "paren_lambda": "令 r = 应用(1, 函数(x)：\n    如果 x > 0：\n        返回 x\n    返回 -x\n)\n",
    "paren_lambda2": "令 r = 应用(1, 2, 函数(x)：\n    返回 x\n, 3)\n",
    "paren_lambda_bad": "令 r = 应用(1, 函数(x)：\n    如果 x > 0：\n        返回 x\n     返回 -x\n)\n",
    "chapter37": "令 a = 甲 § 2\n",
    "dollar": "令 a = $x\n",
    "emoji": "令 a = 1 😀 2\n",
    "semicolon": "令 a = 1；令 b = 2\n",
    "glue": "如果分数 > 60：\n    打印(1)\n",
    "record_soft": "记录 点：\n    横 = 0\n令 甲 = 点(1)\n",
    "match_soft": "匹配组 = 1\n",
    "op_chain": "a += 1; b //= 2; c **= 3; d <<= 4; e >>= 5; f &= 1; g |= 2; h ^= 3\n",
}


def _随机样本(数量: int = 40) -> dict[str, str]:
    rng = random.Random(327)
    frags = ["令", "a", "=", "1", "+", "2.5", "如果", "真", ":", "\n", "    ",
             "打印", "(", ")", "[", "]", ",", "#c", "`", "{", "}", "中", "“",
             "”", "\"x\"", "\\", "函数", "：", "　", "\t", "  返回", "1e3", ".5",
             "!=", "是", "否则如果", "遍历"]
    return {f"fuzz{i}": "".join(rng.choice(frags) for _ in range(rng.randint(1, 15)))
            for i in range(数量)}


def test_边界输入与随机样本与参考一致(tmp_path):
    用例 = dict(边界用例)
    用例.update(_随机样本())
    for 名, 文 in 用例.items():
        (tmp_path / f"{名}.jsh").write_bytes(文.encode("utf-8"))
    out = tmp_path / "out"
    名字们 = [f"{名}.jsh" for 名 in 用例]
    r = _跑(_宿主前缀() + [str(词法JSH), "--出", "out", *名字们], cwd=tmp_path)
    assert r["rc"] == 0, r["err"][-1200:]
    失败 = []
    for 名, 文 in 用例.items():
        got = json.loads((out / f"{名}.json").read_text(encoding="utf-8"))
        种类, 期望, 期望诊断 = _参考分词(文, f"{名}.jsh")
        if 种类 == "ok":
            if got.get("diagnostics") is not None:
                失败.append(f"{名}：不该带 diagnostics")
                continue
            d = C.first_diff(期望, got.get("tokens"), "tokens")
            if d:
                失败.append(_描述差异(名, d))
        else:
            if got.get("tokens") is not None:
                失败.append(f"{名}：参考词法失败，自举给了 tokens")
                continue
            if got.get("diagnostics") != 期望诊断:
                失败.append(_描述差异(名, C.first_diff(期望诊断, got.get("diagnostics"),
                                                 "diagnostics")))
    assert not 失败, f"{len(失败)} 个用例不一致：\n" + "\n".join(失败[:6])
    # 确认这批样本既有成功也有失败（不是空跑一边）
    assert any(_参考分词(文, f"{名}.jsh")[0] == "err" for 名, 文 in 用例.items())
    assert any(_参考分词(文, f"{名}.jsh")[0] == "ok" for 名, 文 in 用例.items())


# ---------------------------------------------------------------------------
# ⑤ 两宿主（Rust VM / Python VM）逐字节相同
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(),
                    reason="缺 rust/target/release/jishi-rs（两宿主对拍要它）")
def test_两宿主输出逐字节相同():
    样本 = ["tests/cases/01_算术.jsh", "tests/error_cases/38_插值表达式没闭合.jsh",
            "tests/error_cases/03_缩进对不上.jsh"]
    for rel in 样本:
        a = _跑([str(RUST), str(词法JSH), rel])
        b = _跑([sys.executable, "-m", "oracle.jishi.cli", str(词法JSH), rel])
        assert a["rc"] == 0 and b["rc"] == 0, (a["err"], b["err"])
        assert a["raw"] == b["raw"], f"{rel} 两宿主输出不同"


# ---------------------------------------------------------------------------
# ⑥ 关键字粘连前缀（软前缀规则）与参考一致
# ---------------------------------------------------------------------------

def test_粘连前缀与参考一致():
    词们 = ["如果分数", "否则如果真", "函数值", "令x", "用", "匹配组", "枚举值",
            "全局锁", "不是他", "不在表", "是实例", "类", "当a", "循环体", "遍历项",
            "导入包", "返回x", "真值", "空值", "尝试中", "最终值", "抛出错", "新建点",
            "继承类", "次方", "全局计数", "记录点", "改值", "§", "", "如果", "函数"]
    r = _跑(_宿主前缀() + [str(词法JSH), "--粘连", *词们])
    assert r["rc"] == 0, r["err"][-800:]
    行们 = r["out"].splitlines()
    assert len(行们) == len(词们), (len(行们), len(词们))
    for 词, 实得 in zip(词们, 行们):
        期望 = T.glue_prefix(词) or "(无)"
        assert 实得 == 期望, f"{词!r}：参考 {期望!r} / 自举 {实得!r}"


# ---------------------------------------------------------------------------
# ⑦ 命令行模式
# ---------------------------------------------------------------------------

def test_命令行模式_帮助与计数与单文件():
    r = _跑(_宿主前缀() + [str(词法JSH), "--帮助"])
    assert r["rc"] == 0
    for 键 in ("selfhost/词法.jsh", "--出", "--计数", "--粘连"):
        assert 键 in r["out"], f"--帮助 里缺 {键}"

    rel = "tests/cases/01_算术.jsh"
    src = (ROOT / rel).read_text(encoding="utf-8")
    n = len(T.Tokenizer(src, rel).tokenize())
    r2 = _跑(_宿主前缀() + [str(词法JSH), "--计数", rel])
    assert r2["rc"] == 0, r2["err"][-500:]
    assert r2["out"].strip() == str(n), (r2["out"], n)

    r3 = _跑(_宿主前缀() + [str(词法JSH), rel])
    assert r3["rc"] == 0, r3["err"][-500:]
    obj = json.loads(r3["out"])
    assert set(obj) == {"tokens", "diagnostics"} and obj["diagnostics"] is None
    tok = obj["tokens"][0]
    assert tok["类型"] == "Token"
    assert set(tok) == {"类型", "type", "value", "line", "col", "end_col", "source_line"}
    assert obj["tokens"] == _参考分词(src, rel)[1]


def test_命令行模式_参数错误明确报错():
    r = _跑(_宿主前缀() + [str(词法JSH), "--不存在"])
    assert r["rc"] != 0 and "不认识的参数" in r["err"]
    r2 = _跑(_宿主前缀() + [str(词法JSH)])
    assert r2["rc"] != 0 and "至少一个" in r2["err"]
    r3 = _跑(_宿主前缀() + [str(词法JSH), "tests/cases/01_算术.jsh",
                            "tests/cases/02_变量.jsh"])
    assert r3["rc"] != 0 and "一次只能看一个文件" in r3["err"]


# ---------------------------------------------------------------------------
# ⑧ 性能口径入口（bench_frontend.py --自举）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(),
                    reason="`--自举` 性能实测要 Rust 宿主（rust/target/release/jishi-rs）")
def test_bench_frontend自举入口():
    r = _跑([sys.executable, str(ROOT / "tools" / "bench_frontend.py"),
            "--lines", "800", "--rounds", "1", "--stage", "tokens", "--自举"],
           超时=300)
    assert r["rc"] == 0, (r["out"] + r["err"])[-1500:]
    assert "自举词法" in r["out"] and "整条 CLI" in r["out"], r["out"][-800:]
    assert "不设硬阈值" in r["out"]
    # `--计数` 的 token 数要和 Python 基线一致（bench 内部会核，这里再从输出确认一处）
    assert "相对基线" in r["out"]

# ---------------------------------------------------------------------------
# ⑨ 顺带修：Rust VM 属性内联缓存不能靠「会复用的 Rc 地址」认实例
# ---------------------------------------------------------------------------

属性缓存复现 = """类 盒：
    函数 初始化(自身, 值)：
        自身.值 = 值
    函数 取(自身)：
        返回 自身.值

函数 读字段(i)：
    令 b = 盒(i)
    返回 b.值

函数 调方法(i)：
    令 b = 盒(i)
    返回 b.取()

令 坏 = 0
令 i = 0
当 i < 2000：
    如果 读字段(i) != i：
        坏 += 1
    如果 调方法(i) != i：
        坏 += 1
    i += 1
打印(坏)
"""


@pytest.mark.skipif(not RUST.is_file(),
                    reason="现场缺陷在 Rust VM 的属性内联缓存（要 Rust 宿主）")
def test_顺带修RustVM属性缓存地址复用不回旧值(tmp_path):
    """M327 现场发现：属性缓存以前用 `Rc::as_ptr` 地址认实例 —— 实例释放后
    地址被下一个同尺寸实例复用，新实例从 `版本=0` 起、同样次数的 `set_attr`
    后版本号又撞上，校验三件全过却把**上一个实例的字段/方法**返回了。

    自举词法器批量跑 87 个边界样本时 3%–10% 偶发「拿到别的文件的诊断」，
    最小复现就是函数里每次新建实例再读 `b.值`（修前 2000 次错 150 次）。
    修法：`Instance::id` 用 `next_obj_id()` 单调递增，缓存比较它而不是地址。
    """
    f = tmp_path / "属性缓存.jsh"
    f.write_text(属性缓存复现, encoding="utf-8")
    r = _跑([str(RUST), str(f)], cwd=tmp_path)
    assert r["rc"] == 0, (r["out"] + r["err"])[-800:]
    assert r["out"].strip() == "0", f"属性缓存读到了旧值：{r['out'][:300]}"
    # 另外两个执行器本来就没这个缓存 —— 三执行器结果必须一致
    p = _跑([sys.executable, "-m", "oracle.jishi.cli", str(f)], cwd=tmp_path)
    assert p["rc"] == 0 and p["out"].strip() == "0", (p["out"] + p["err"])[-500:]
