# -*- coding: utf-8 -*-
"""M365 · 默认前端切换数据闸门（过线才切，不硬切）。

判据照 `docs/路径图-0.4.x.md` §28.3 与 D222：
- 四项门槛（整编 ≤2.5× Rust、小脚本启动额外 ≤10ms、CLI 模式全等、三平台 CI 全绿）逐项实测入
  `bench/default_frontend_gate.json`；**只过 CI 一项 ⇒ 不切换，默认前端保持 `rust`**；
- 数据自洽：门槛判定可由实测数重算、决策为「不切换 / rust」、语料与 M349 基线一致（20,789 行）；
- 默认无隐性开关：默认 == `--前端 rust`；`JISHI_FRONTEND` 不影响 Rust 宿主；`--前端 selfhost` 是别名；
- CLI 差异如实记账（不把「严格全等」写成达标）：`--ast`/`--check`/错误运行/`--json-errors` 一致；
  `--dump-bytecode` 212/219，7 例差异 = 6 例基石库展开（参数/容器/统计/迭代，运行时输出同）+ 1 例
  `error_cases/82_循环体作用域.jsh` 的报错自举多一行「文件里定义过的名字：…」（M370 已修该例，
  现为 213/219 / 6 例；闸门 JSON 保留 M365 测量快照）；
- 工具 `tools/default_frontend_gate.py --只看` 只读打印结论；文档/报告同步（D222 / 默认前端切换评估 /
  执行架构 §10.1 / 路径图 v54 / CHANGELOG / README / AGENTS）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

GATE = ROOT / "bench" / "default_frontend_gate.json"
TOOL = ROOT / "tools" / "default_frontend_gate.py"
REPORT = ROOT / "docs" / "默认前端切换评估.md"
SEED = ROOT / "selfhost" / "固定种子" / "编译.jbc"
MANIFEST = ROOT / "selfhost" / "固定种子" / "种子.json"


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in list(e):
        if k.startswith("JISHI_"):
            e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, inp: bytes = b"", extra: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(extra),
                       input=inp, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _双跑(args: list, extra: dict | None = None):
    return (_跑([EXE, *args], extra=extra),
            _跑([EXE, "--前端", "自举", *args], extra=extra))


# ---------------------------------------------------------------------------
# 一、数据自洽与决策
# ---------------------------------------------------------------------------

def test_闸门数据自洽与决策为保持rust():
    d = json.loads(GATE.read_text(encoding="utf-8"))
    assert d["格式"] == "jishi-default-frontend-gate" and d["版本"] == 1
    assert d["日期"] == "2026-12-30"
    gates = {g["名"]: g for g in d["门槛"]}
    assert set(gates) == {"整编速度", "启动", "CLI 模式全等", "三平台 CI"}

    # 整编：门槛 ≤2.5×；实测最好口径仍远超 → 未过
    g = gates["整编速度"]
    m = g["实测"]
    assert g["阈值"]["倍数"] == 2.5
    assert m["倍数_vm"] == round(m["自举_vm_ms"] / m["rust_ms"], 2)
    assert m["倍数_aot"] == round(m["自举_aot_ms"] / m["rust_ms"], 2)
    assert min(m["倍数_vm"], m["倍数_aot"]) > 2.5
    assert m["自举_vm_ms"] > 2500 and m["自举_aot_ms"] > 2500
    assert g["通过"] is False

    # 启动：门槛额外 ≤10ms；小脚本实测最好口径仍远超 → 未过
    g = gates["启动"]
    m = g["实测"]
    assert g["阈值"]["额外ms"] == 10.0
    assert m["额外_vm_ms"] == round(m["自举_vm_ms"] - m["rust_ms"], 1)
    assert m["额外_aot_ms"] == round(m["自举_aot_ms"] - m["rust_ms"], 1)
    assert min(m["额外_vm_ms"], m["额外_aot_ms"]) > 10.0
    assert g["通过"] is False

    # CLI：严格全等未过（dump 212/219；7 例差异已归类）
    g = gates["CLI 模式全等"]
    cov = g["实测"]
    assert cov["全等"] is False and g["通过"] is False
    assert cov["总数"] == {"语料": 219, "错误语料": 101}
    assert cov["ast_一致"] == "219/219" and cov["check_一致"] == "219/219"
    assert cov["运行_一致"] == "101/101" and cov["json错误_一致"] == "101/101"
    assert cov["dump_一致"] == "212/219" and cov["dump_差异数"] == 7
    assert len(cov["dump_差异"]) == 7
    assert cov["dump_差异归类"] == {
        "基石库展开（参数/容器/统计/迭代；运行时输出同）": 6,
        "错误提示多一行": 1,
    }
    # 只有三平台 CI 过；四项不是全过 ⇒ 不切换、默认 rust
    assert gates["三平台 CI"]["通过"] is True
    assert [g["通过"] for g in d["门槛"]].count(True) == 1
    assert d["决策"]["是否切换"] is False
    assert d["决策"]["默认前端"] == "rust"
    assert "不切换" not in d["决策"]["结论"] or "未过线" in d["决策"]["结论"]
    assert "rust" in d["决策"]["结论"] and "不硬切" in d["决策"]["结论"]

    # 内存 / 产物字段合理
    mem = d["内存"]
    assert mem["整编_rust_峰值MB"] > 0 and mem["整编_自举_vm_峰值MB"] > mem["整编_rust_峰值MB"]
    assert mem["自举是rust倍数"] == round(mem["整编_自举_vm_峰值MB"] / mem["整编_rust_峰值MB"], 2)
    art = d["产物体积"]
    assert art["固定种子字节"] == 1415909
    assert art["固定种子sha256"] == "4b86cfba3e3f7ddd1ccd62bd43fb1b06e68bcbe419c7c4cd3a186df389a8f638"  # M365 当时的种子快照（后站在 M367 重冻）
    assert art["自举编译AOT缓存字节"] == 2905
    assert art["JBC_JSON"]["逐字节一致"] is False and art["JBC_二进制"]["逐字节一致"] is False
    assert "基石库" in art["说明"] or "4 个" in art["说明"] or "4" in art["说明"]

    # 平台矩阵
    assert {"Windows-x64", "Linux-x64", "macOS-arm64", "wasm32", "发行包"} <= set(d["平台"])


def test_语料与M349基线一致且数据不含绝对路径():
    d = json.loads(GATE.read_text(encoding="utf-8"))
    base = json.loads((ROOT / "bench" / "arch_baseline.json").read_text(encoding="utf-8"))
    assert d["语料"]["行数"] == base["前端"]["语料"]["行数"] == 20789
    assert d["语料"]["字节"] == base["前端"]["语料"]["字节"] == 833052
    assert list(d["语料"]["中脚本"].keys()) == ["行数", "字节"] and d["语料"]["中脚本"]["行数"] == 1000
    assert 20_700 <= d["语料"]["行数"] <= 20_900
    raw = GATE.read_text(encoding="utf-8")
    for 禁 in ("D://", "C://", "/home/", "Users/", "benxi"):
        assert 禁 not in raw, f"数据里出现绝对路径/用户名标记：{禁}"
    # 行数口径的说明写清（路径图约写 20,779，实际 20,789）
    assert "20,779" in d["语料"]["说明"] and "20,789" in d["语料"]["说明"]


# ---------------------------------------------------------------------------
# 二、默认无隐性开关
# ---------------------------------------------------------------------------

@无宿主
def test_默认前端仍是rust且无隐性开关(tmp_path: Path):
    src = tmp_path / "用迭代.jsh"
    src.write_text("导入 迭代\n打印(迭代.求和([1, 2, 3]))\n", encoding="utf-8")
    # 默认 == 显式 rust；selfhost 别名 == 自举
    for extra in (["--dump-bytecode"], ["--ast"], []):
        a = _跑([EXE, *extra, src])
        b = _跑([EXE, "--前端", "rust", *extra, src])
        assert a == b, (extra, "默认不等于 --前端 rust")
    a = _跑([EXE, "--dump-bytecode", src])
    s = _跑([EXE, "--前端", "自举", "--dump-bytecode", src])
    alias = _跑([EXE, "--前端", "selfhost", "--dump-bytecode", src])
    assert a[0] == s[0] == alias[0] == 0
    assert alias == s, "`--前端 selfhost` 未等价 `--前端 自举`"
    assert a[1] != s[1], "该样例（导入 迭代）两边 --dump-bytecode 本应因基石库展开而不同"
    # 运行输出两边相同（前端差异不改语义）
    r_def = _跑([EXE, src])
    r_self = _跑([EXE, "--前端", "自举", src])
    assert r_def == r_self and r_def[1] == "6\n".encode("utf-8")
    # Rust 宿主不吃 JISHI_FRONTEND（无隐性环境切换）
    for v in ("selfhost", "自举"):
        e = _跑([EXE, "--dump-bytecode", src], extra={"JISHI_FRONTEND": v})
        assert e == a, f"JISHI_FRONTEND={v} 偷偷改变了 Rust 宿主默认前端"


# ---------------------------------------------------------------------------
# 三、CLI 差异如实记账
# ---------------------------------------------------------------------------

@无宿主
def test_CLI差异如实记账_不是全等(tmp_path: Path):
    d = json.loads(GATE.read_text(encoding="utf-8"))
    cov = d["CLI覆盖"]
    差异文件 = [x["文件"] for x in cov["dump_差异"]]
    for f in ("tests/cases/27_标准库新增.jsh", "tests/cases/36_标准库_M117.jsh",
              "tests/error_cases/82_循环体作用域.jsh"):
        assert f in 差异文件, f"记录里缺差异样本：{f}"

    # 6 类之一：导入 迭代 → --ast / 运行一致；--dump-bytecode 不一致（基石库展开）
    p = tmp_path / "展开.jsh"
    p.write_text("导入 迭代\n令 和 = 迭代.求和([1, 2, 3])\n打印(和)\n", encoding="utf-8")
    ast_a, ast_b = _双跑(["--ast", p])
    assert ast_a == ast_b and ast_a[0] == 0
    run_a, run_b = _双跑([p])
    assert run_a == run_b and run_a[0] == 0 and run_a[1] == "6\n".encode("utf-8")
    dump_a, dump_b = _双跑(["--dump-bytecode", p])
    assert dump_a[0] == dump_b[0] == 0
    assert dump_a[1] != dump_b[1], "基石库展开差异应记录在案（自举展开 / Rust 宿主不展开）"
    assert len(dump_b[1]) > len(dump_a[1])
    jbc_a, jbc_b = _双跑(["--dump-bytecode", "--二进制", p])
    assert jbc_a[0] == jbc_b[0] == 0 and jbc_a[1] != jbc_b[1]
    assert jbc_b[1].startswith(b"JBC") or len(jbc_b[1]) > len(jbc_a[1])

    # 1 类（M370 已修）：错误 82 的 --dump-bytecode 报错当时自举多一行
    # 「文件里定义过的名字：和」；`bench/default_frontend_gate.json` 保留 M365 测量
    # 快照（212/219、7 例），而 M370 的 D227 补齐了 Rust 侧提示 —— 现在两边逐字同。
    rel = "tests/error_cases/82_循环体作用域.jsh"
    ea, eb = _双跑(["--dump-bytecode", rel])
    assert ea[0] == eb[0] == 1 and ea[1] == eb[1] == b""
    assert ea == eb, "M370 后两边 --dump-bytecode 报错应逐字同"
    assert "文件里定义过的名字：和".encode("utf-8") in ea[2]
    assert "文件里定义过的名字：和".encode("utf-8") in eb[2]
    for extra in ([rel], ["--json-errors", rel]):
        ra, rb = _双跑(extra)
        assert ra == rb and ra[0] == 1, (extra, "普通运行/--json-errors 应一致")


# ---------------------------------------------------------------------------
# 四、工具只读入口 / 阈值
# ---------------------------------------------------------------------------

def test_闸门工具只读入口与阈值():
    before = GATE.read_bytes()
    rc, out, err = _跑([sys.executable, str(TOOL), "--只看"])
    assert rc == 0, err[-300:]
    text = out.decode("utf-8", "replace")
    for 词 in ("M365 默认前端切换数据闸门", "默认前端当前：rust", "整编速度", "启动",
               "CLI 模式全等", "三平台 CI", "未过线", "保持 `rust`"):
        assert 词 in text, f"--只看 输出缺：{词}\n{text}"
    assert GATE.read_bytes() == before, "--只看 不应改写数据文件"
    # 阈值写进工具（2.5× / +10ms），且与 JSON 里门槛一致
    src = TOOL.read_text(encoding="utf-8")
    assert "整编倍数阈值 = 2.5" in src and "启动额外阈值ms = 10.0" in src
    assert "default_frontend_gate.json" in src and "默认前端切换评估.md" in src
    rc2, out2, err2 = _跑([sys.executable, str(TOOL), "--help"])
    assert rc2 == 0 and "--只看" in out2.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 五、文档同步
# ---------------------------------------------------------------------------

def test_文档与报告同步():
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D222 · M365" in dd
    d222 = dd.split("## D222 · M365", 1)[1]
    for 词 in ("默认前端保持 `rust`", "不切换", "12.01", "74.2", "212/219", "2.5", "10",
               "test_m365_default_gate.py", "default_frontend_gate", "默认前端切换评估",
               "基石库", "文件里定义过的名字", "M366"):
        assert 词 in d222, f"D222 缺：{词}"

    rep = REPORT.read_text(encoding="utf-8")
    for 词 in ("默认前端保持 `rust`", "962.8", "11,567.4", "12.01", "27.9", "102.1", "74.2",
               "212/219", "167.4", "658.5", "659.5", "1,415,909", "2,905", "三平台 CI"):
        assert 词 in rep, f"评估报告缺：{词}"

    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    for 词 in ("M365 已落地", "10.1 默认前端切换数据闸门", "默认前端保持 `rust`",
               "12.01", "74.2", "212/219", "default_frontend_gate.json"):
        assert 词 in a, f"执行架构缺：{词}"

    plan = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M365 ✅ 已交付" in plan and "下一站 **M366**" in plan
    assert "**v54（2026-12-30，M365" in plan
    for 词 in ("12.01", "74.2", "212/219", "默认保持 `rust`"):
        assert 词 in plan, f"路径图 v54 缺：{词}"

    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    for 词 in ("M365", "默认保持 `rust`", "12.01", "74.2", "212/219",
               "test_m365_default_gate.py", "default_frontend_gate.json"):
        assert 词 in 未发布, f"CHANGELOG 未发布缺：{词}"

    r = (ROOT / "README.md").read_text(encoding="utf-8")
    for 词 in ("D222", "M365", "默认保持 `rust`", "测试现状："):
        assert 词 in r, f"README 缺：{词}"
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M365 ✅ 已交付（D222）" in ag and "默认保持 `rust`" in ag
