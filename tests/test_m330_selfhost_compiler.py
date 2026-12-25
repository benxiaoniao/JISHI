# -*- coding: utf-8 -*-
"""M330 · 自举前端 ④：语义收集 + 字节码生成（`selfhost/编译.jsh`）。

## 这一站做了什么（D186）

按 `oracle/jishi/compiler.py`（与 `frontend/src/compiler.rs` 逐字节一致）把编译器
用基石重写：语义收集与定种（块级作用域 / 闭包单元 / `全局`）、B2 漏写 `令`
（E0306）、字节码发射（含 M247/M295/M322 窥孔融合与跳转重映射）、`local_hints`
与嵌套 `Code`、本地包 / 基石库层编译期展开；输出 conformance 的 `bytecode` /
`diagnostics` 阶段同构 JSON，并支持 JBC v1 二进制。

## 判据

1. conformance 219 个语料：`bytecode` 与 `diagnostics` 两阶段全量与基线逐字段相等
   （含 184 个成功编译、35 个阶段失败：10 词法 + 24 语法 + 1 编译）；
2. JBC v1 二进制与 `oracle.jishi.jbc.dump_jbc` 逐字节相同；
3. 仓库大文件（`selfhost/编译.jsh`、`tools/数据库_0.1.0_备份.jsh`）与参考前端
   产出完全一致；
4. 编译期错误诊断（E0301 / E0306 三类提示 / E0302 本地包）整字典与参考相等；
5. 本地包展开（多文件依赖排序、`包.json` 依赖链、包内本地包导入、别名）字节码
   与参考一致；
6. 三执行器（Rust VM / Python VM / 树遍历）运行自举编译器输出逐字节相同。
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
from oracle.jishi import compiler as CP                       # noqa: E402
from oracle.jishi import jbc as JBC                          # noqa: E402
from oracle.jishi import serialize as SER                     # noqa: E402
from oracle.jishi.errors import JishiError                    # noqa: E402
from oracle.jishi.parser import parse_source                  # noqa: E402

RUST = rust_exe_path()
编译JSH = ROOT / "selfhost" / "编译.jsh"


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


def _跑(参: list[str], cwd: Path = ROOT, 超时: int = 600):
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


def _参考字节码(src: str, filename: str) -> dict:
    """用 Python 参考编译器（含 localpkg / jishilib 展开）产出 bytecode 阶段对象。"""
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cmod = CP.compile_program(parse_source(src, filename), filename, lines)
    body = json.loads(SER.dumps(cmod))
    body.pop("opcode_names", None)
    return body


def _参考诊断(src: str, filename: str) -> dict:
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    try:
        CP.compile_program(parse_source(src, filename), filename, lines)
    except JishiError as e:
        return C._err_json(e, "编译", lines)
    raise AssertionError("参考编译器没有报错")


@pytest.fixture(scope="module")
def 语料产物(tmp_path_factory):
    """对 219 个 conformance 语料跑一次自举编译器（`--出`）。

    M345：产物按「自举源码 + 语料内容 + 宿主二进制」做只读缓存 —— 输入没变直接复用
    （首次/改了源码/CI 干净检出仍真跑一次）；`JISHI_NO_TEST_ARTIFACT_CACHE=1` 可强制重跑。
    """
    rels = [rel for _cat, rel in C.collect_corpus()]
    out = tmp_path_factory.mktemp("m330_out") / "产物"
    键文件们 = [编译JSH, RUST] + [ROOT / rel for rel in rels] + sorted(
        (ROOT / "selfhost").glob("*.jsh")) + sorted(
        (ROOT / "oracle" / "jishi" / "stdlib-jishi").glob("*.jsh"))
    from conftest import 只读产物缓存

    def 生成(目标):
        目标.mkdir(parents=True, exist_ok=True)
        r = _跑(_宿主前缀() + [str(编译JSH), "--出", str(目标), *rels])
        assert r["rc"] == 0, f"自举编译器批量跑失败：{r['err'][-1200:]}"

    只读产物缓存("m330_自举编译器", "\n".join(rels), 键文件们, out, 生成)
    return rels, out


# ---------------------------------------------------------------------------
# ① conformance：bytecode + diagnostics 两阶段全量逐字段相等
# ---------------------------------------------------------------------------

def test_conformance字节码与诊断两阶段全量一致(语料产物):
    rels, out = 语料产物
    assert len(rels) == 219
    失败 = []
    好 = 0
    阶段计数 = {"词法": 0, "语法": 0, "编译": 0}
    码们 = set()
    for rel in rels:
        got = json.loads((out / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        d = C.first_diff(base.get("bytecode"), got.get("bytecode"), "bytecode")
        if d:
            失败.append(_描述差异(rel, d))
            continue
        d = C.first_diff(base.get("diagnostics"), got.get("diagnostics"), "diagnostics")
        if d:
            失败.append(_描述差异(rel, d))
            continue
        if got["diagnostics"] is None:
            好 += 1
        else:
            dg = got["diagnostics"]
            阶段计数[dg["阶段"]] = 阶段计数.get(dg["阶段"], 0) + 1
            码们.add(dg["码"])
    assert not 失败, f"{len(失败)} 个语料不一致：\n" + "\n".join(失败[:6])
    assert 好 == 184, 好
    assert 阶段计数 == {"词法": 10, "语法": 24, "编译": 1}, 阶段计数
    assert "E0301" in 码们


# ---------------------------------------------------------------------------
# ② JBC v1：与 oracle/jishi/jbc.py 逐字节相同
# ---------------------------------------------------------------------------

JBC样本 = [
    "tests/cases/01_算术.jsh",
    "tests/cases/36_标准库_M117.jsh",
    "tests/cases/58_字节原语.jsh",
    "tests/error_cases/77_容器_追加是列表方法.jsh",
    "tests/frontend_cases/01_超范围整数.jsh",
    "examples/13_面向对象.jsh",
    "examples/tutorial/11_记账数据库.jsh",
]


def test_JBC二进制与参考逐字节一致(tmp_path):
    出 = tmp_path / "jbc"
    r = _跑(_宿主前缀() + [str(编译JSH), "--jbc", str(出), *JBC样本])
    assert r["rc"] == 0, r["err"][-1000:]
    for rel in JBC样本:
        got = (出 / f"{C.corpus_id(rel)}.jbc").read_bytes()
        src = (ROOT / rel).read_text(encoding="utf-8")
        cmod = CP.compile_program(
            parse_source(src, rel), rel,
            src.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        exp = JBC.dump_jbc(cmod)
        assert got == exp, f"{rel} JBC 不一致：实得 {len(got)} 字节 / 期望 {len(exp)} 字节"
    # 单文件模式与批量模式同字节
    rel = JBC样本[0]
    单 = tmp_path / "one.jbc"
    r = _跑(_宿主前缀() + [str(编译JSH), "--jbc文件", str(单), rel])
    assert r["rc"] == 0, r["err"][-1000:]
    assert 单.read_bytes() == (出 / f"{C.corpus_id(rel)}.jbc").read_bytes()


# ---------------------------------------------------------------------------
# ③ 仓库大文件 / 自举编译器自身：与参考前端一致
# ---------------------------------------------------------------------------

def test_大文件与编译器自身字节码与参考一致():
    标的们 = ["selfhost/编译.jsh", "tools/数据库_0.1.0_备份.jsh"]
    for rel in 标的们:
        r = _跑(_宿主前缀() + [str(编译JSH), rel], 超时=300)
        assert r["rc"] == 0, f"{rel} 跑失败：{r['err'][-800:]}"
        got = json.loads(r["out"])
        assert got["diagnostics"] is None, rel
        src = (ROOT / rel).read_text(encoding="utf-8")
        base = _参考字节码(src, rel)
        d = C.first_diff(base, got["bytecode"], "bytecode")
        assert d is None, _描述差异(rel, d)


# ---------------------------------------------------------------------------
# ④ 编译期错误：E0301 / E0306 三类提示 / E0302 本地包
# ---------------------------------------------------------------------------

def test_编译阶段错误诊断整字典与参考一致(tmp_path, monkeypatch):
    monkeypatch.setenv("JISHI_PKG_ROOTS", "")
    样例 = {
        "块作用域": (
            "令 总 = 0\n"
            "遍历 i 在 范围(3)：\n"
            "    令 甲 = i\n"
            "    总 += 甲\n"
            "打印(甲)\n"
        ),
        "漏令_模块变量": (
            "总 = 0\n"
            "函数 f()：\n"
            "    总 = 1\n"
            "    返回 总\n"
        ),
        "漏令_外层函数": (
            "函数 f()：\n"
            "    令 甲 = 0\n"
            "    函数 g()：\n"
            "        甲 = 1\n"
            "    返回 g\n"
        ),
        "漏令_局部": (
            "函数 f()：\n"
            "    x = 1\n"
            "    返回 x\n"
        ),
        "没有本地包": "导入 不存在包 从 本地包\n打印(1)\n",
    }
    for 名, 文 in 样例.items():
        路径 = tmp_path / f"{名}.jsh"
        路径.write_text(文, encoding="utf-8", newline="\n")
        r = _跑(_宿主前缀() + [str(编译JSH), str(路径)])
        assert r["rc"] == 0, (名, r["err"][-600:])
        got = json.loads(r["out"])
        assert got["bytecode"] is None, 名
        exp = _参考诊断(文, str(路径))
        d = C.first_diff(exp, got["diagnostics"], "diagnostics")
        assert d is None, _描述差异(名, d)


# ---------------------------------------------------------------------------
# ⑤ 本地包展开：字节码与参考一致（多文件排序 / 依赖链 / 包内导入 / 别名）
# ---------------------------------------------------------------------------

def test_本地包展开字节码与参考一致(tmp_path, monkeypatch):
    包根 = tmp_path / "pkgs"
    monkeypatch.setenv("JISHI_PKG_ROOTS", str(包根))

    def 写(rel: str, 内容: str) -> None:
        p = 包根 / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(内容, encoding="utf-8", newline="\n")

    写("乙包/包.json", '{"名字": "乙包", "版本": "1.1.0"}\n')
    写("乙包/主.jsh", "函数 三倍(x)：\n    返回 x * 3\n")
    写("甲包/包.json",
       '{"名字": "甲包", "版本": "1.2.0", "依赖": {"乙包": "^1.0"}}\n')
    写("甲包/0_用.jsh",
       "函数 合计(项们)：\n"
       "    令 总 = 基数\n"
       "    遍历 x 在 项们：\n"
       "        总 += x\n"
       "    返回 总\n")
    写("甲包/9_定.jsh",
       "基数 = 100\n"
       "导入 乙包 从 本地包\n"
       "函数 转发(x)：\n"
       "    返回 乙包.三倍(x)\n")
    文 = (
        "导入 甲包 从 本地包\n"
        "导入 乙包 从 本地包 为 乙\n"
        "打印(甲包.合计([1, 2, 3]))\n"
        "打印(甲包.转发(4))\n"
        "打印(乙.三倍(5))\n"
    )
    源 = tmp_path / "应用.jsh"
    源.write_text(文, encoding="utf-8", newline="\n")
    r = _跑(_宿主前缀() + [str(编译JSH), str(源)])
    assert r["rc"] == 0, r["err"][-1000:]
    got = json.loads(r["out"])
    assert got["diagnostics"] is None, got.get("diagnostics")
    base = _参考字节码(文, str(源))
    d = C.first_diff(base, got["bytecode"], "bytecode")
    assert d is None, _描述差异("本地包应用", d)
    # JBC 也是同一份产物
    jbc_path = tmp_path / "应用.jbc"
    r = _跑(_宿主前缀() + [str(编译JSH), "--jbc文件", str(jbc_path), str(源)])
    assert r["rc"] == 0, r["err"][-1000:]
    cmod = CP.compile_program(
        parse_source(文, str(源)), str(源),
        文.replace("\r\n", "\n").split("\n"))
    assert jbc_path.read_bytes() == JBC.dump_jbc(cmod)


# ---------------------------------------------------------------------------
# ⑥ 三执行器（Rust VM / Python VM / 树遍历）输出逐字节相同
# ---------------------------------------------------------------------------

def test_三执行器运行自举编译器输出逐字节相同(tmp_path):
    if not RUST.is_file():
        pytest.skip("三执行器对拍要 rust/target/release/jishi-rs")
    src = 编译JSH.read_text(encoding="utf-8")
    树 = C.jsonable(parse_source(src, "selfhost/编译.jsh"))
    ast_json = tmp_path / "编译ast.json"
    ast_json.write_text(json.dumps(树, ensure_ascii=False), encoding="utf-8")
    样本 = [
        "tests/cases/01_算术.jsh",
        "tests/error_cases/82_循环体作用域.jsh",
        "tests/cases/36_标准库_M117.jsh",
    ]
    for rel in 样本:
        a = _跑([str(RUST), str(编译JSH), rel], 超时=300)
        b = _跑([sys.executable, "-m", "oracle.jishi.cli", str(编译JSH), rel],
                超时=300)
        c = _跑([str(RUST), "--walk", str(ast_json), "selfhost/编译.jsh", rel],
                超时=300)
        assert a["rc"] == 0 and b["rc"] == 0 and c["rc"] == 0, (
            rel, a["err"][-300:], b["err"][-300:], c["err"][-300:])
        assert a["raw"] == b["raw"], f"{rel} Rust VM / Python VM 输出不同"
        assert a["raw"] == c["raw"], f"{rel} Rust VM / 树遍历 输出不同"
        base = json.loads(
            (C.BASELINE_DIR / f"{C.corpus_id(rel)}.json").read_text(encoding="utf-8"))
        got = json.loads(a["out"])
        assert got["bytecode"] == base["bytecode"], rel
        assert got["diagnostics"] == base["diagnostics"], rel


# ---------------------------------------------------------------------------
# ⑦ 命令行：帮助与缺参数
# ---------------------------------------------------------------------------

def test_命令行帮助与缺参数():
    r = _跑(_宿主前缀() + [str(编译JSH), "--帮助"])
    assert r["rc"] == 0
    assert "--出" in r["out"] and "--jbc" in r["out"]
    r = _跑(_宿主前缀() + [str(编译JSH)])
    assert r["rc"] != 0
    assert "要给至少一个" in r["err"]
