# -*- coding: utf-8 -*-
"""M366 · 运行时自举可行性评估（只报告、不实现、不改代码）。

判据照 `docs/路径图-0.4.2.md` §28.4 与 D223：
- 报告 `docs/评估-运行时自举.md` + 数据 `bench/runtime_eval.json` 存在且自洽：
  * 迷你 VM 原型实测（2,400,007 guest 步 / 1,658.5 ms → 1.45M 指令/秒；与 Rust VM ≈25.7M 比慢 17.7×；
    结果和 19,999,900,000 与直接算一致；原型是乐观下界）；
  * 库层开销（30,000 次 `统计.求和`：原生 15.98 ms vs 展开基石库 170.95 ms = 10.70×）；
  * 体量账（rust/src 116,027 行；`lib.rs` 12,912；后端 16,017 / 含观测 18,238；自举前端 11,114；
    stdlib-jishi 7 模块 7,302；活跃 tools/*.jsh 3 个 2,449 行）；
  * 与 M365 闸门数据 / M349 基线（vs Rust 9.26× → 当前 4.9×，差距缩 47.1%）一致；
- 0.5 建议明确：纯逻辑标准库/离线工具继续自举（附开销账）；VM / IR/JIT/AOT / GC / CLI 内核留 Rust；
  默认前端保持双轨（M365 闸门不变）；不把自举当目标；不采用为 0.4.2/0.5 实现承诺；
- 不改代码：默认前端仍是 `rust`（默认 == `--前端 rust`），M365 决策仍为「不切换」，`run.rs` 默认解析未改；
- 文档同步（D223 / 报告 / 执行架构 / 路径图 v55 / CHANGELOG / README / AGENTS）。
"""

from __future__ import annotations

import json
import math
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

DATA = ROOT / "bench" / "runtime_eval.json"
REPORT = ROOT / "docs" / "评估-运行时自举.md"
GATE = ROOT / "bench" / "default_frontend_gate.json"
ARCH = ROOT / "bench" / "arch_baseline.json"


def _env() -> dict:
    e = dict(os.environ)
    for k in list(e):
        if k.startswith("JISHI_"):
            e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    return e


def _跑(args: list, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(),
                       capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


# ---------------------------------------------------------------------------
# 一、数据自洽 / 结论
# ---------------------------------------------------------------------------

def test_评估数据自洽与结论():
    d = json.loads(DATA.read_text(encoding="utf-8"))
    assert d["格式"] == "jishi-runtime-eval" and d["版本"] == 1 and d["日期"] == "2026-12-30"
    assert {"平台", "处理器", "架构", "逻辑核", "python"} <= set(d["机器"])

    # 迷你 VM 原型：能从原始毫秒/步数复算吞吐与倍数（容差按四舍五入）
    v = d["迷你VM原型"]
    assert v["guest步数"] == 2_400_007
    assert v["结果和"] == v["直接算和"] == 19_999_900_000 and v["一致"] is True
    rate = v["guest步数"] / (v["jishi默认_ms"] / 1000.0) / 1e6
    rate_no = v["guest步数"] / (v["jishi不用jit_ms"] / 1000.0) / 1e6
    assert abs(v["guest百万指令每秒_默认"] - round(rate, 2)) <= 0.01
    assert abs(v["guest百万指令每秒_不用jit"] - round(rate_no, 2)) <= 0.01
    assert 1.3 <= rate <= 1.6, rate
    slow = v["RustVM_百万指令每秒估计"] / rate
    assert abs(v["比RustVM慢倍数"] - round(slow, 1)) <= 0.2
    assert v["比RustVM慢倍数"] >= 15.0, "原型应明确慢于 Rust VM 一个数量级"
    assert v["RustVM_百万指令每秒估计"] >= 20.0
    assert abs(v["推算19场景_vs_cpython"] - round(3.24 / slow, 2)) <= 0.02
    assert v["推算19场景_vs_cpython"] < 0.5
    # 原型比直接循环无 JIT 慢得多（65× 量级）
    assert v["jishi默认_ms"] > v["直接循环默认_ms"] * 1000
    assert v["jishi默认_ms"] / v["直接循环不用jit_ms"] > 20
    assert "乐观" in v["备注"] and "20–50" in v["备注"]

    # 库层开销：10.7×
    lib = d["库层开销"]["统计求和_30000次_ms"]
    assert lib["原生_Rust"] == 15.98 and lib["基石库展开"] == 170.95
    assert abs(lib["倍数"] - round(lib["基石库展开"] / lib["原生_Rust"], 1)) <= 0.05
    assert 10.0 <= lib["倍数"] <= 11.5
    assert d["库层开销"]["bench_jishilib_倍数"] == {"树遍历": 16.1, "PythonVM": 10.7}

    # 体量账内部自洽
    sz = d["体量"]
    assert sz["lib_rs"]["行"] == 12912
    assert sz["后端合计行"] == sz["ir"]["行"] + sz["codegen"]["行"] + sz["jit"]["行"] + sz["aot"]["行"]
    assert sz["后端合计行"] == 16017
    assert sz["后端含观测行"] == sz["后端合计行"] + sz["观测"]["行"] == 18238
    assert sz["selfhost_jsh"]["行"] == 11114 and sz["selfhost_jsh"]["文件"] == 3
    assert sz["stdlib_jishi"]["文件"] == 7 and sz["stdlib_jishi"]["行"] == sum(sz["stdlib_jishi"]["模块"].values())
    assert sz["stdlib_jishi"]["行"] == 7302
    assert sz["tools_jsh"]["文件"] == 3
    assert sz["tools_jsh"]["行"] == sum(sz["tools_jsh"]["明细"].values()) == 2449
    cats = ("lib_rs", "jit", "codegen", "aot", "ir", "观测", "stdlib原生", "其余宿主_CLI_诊断_LSP等")
    assert sz["rust_总计"]["行"] == sum(sz[c]["行"] for c in cats) == 116027
    assert sz["rust_总计"]["文件"] == sum(sz[c]["文件"] for c in cats) == 127
    assert sz["frontend_rs"]["行"] == 10156

    # 0.5 建议覆盖六个分件 + 默认前端双轨
    sug = d["建议"]
    for k in ("纯逻辑库", "离线工具", "VM", "IR/JIT/AOT后端", "GC/分配器", "CLI", "默认前端"):
        assert k in sug and sug[k], f"建议缺：{k}"
    assert "继续" in sug["纯逻辑库"] and "stdlib-jishi" in sug["纯逻辑库"]
    assert "继续" in sug["离线工具"] and "不碰" in sug["离线工具"]
    assert "不重写" in sug["VM"] and "Rust" in sug["VM"]
    assert "保留 Rust" in sug["IR/JIT/AOT后端"]
    assert "不迁" in sug["GC/分配器"]
    assert "核心" in sug["CLI"] and "Rust" in sug["CLI"]
    assert "双轨" in sug["默认前端"] and "不承诺" in sug["默认前端"]

    raw = DATA.read_text(encoding="utf-8")
    for 禁 in ("D://", "C://", "/home/", "Users/", "benxi"):
        assert 禁 not in raw, f"数据里出现绝对路径/用户名：{禁}"


def test_与M365闸门及引擎基线一致():
    d = json.loads(DATA.read_text(encoding="utf-8"))
    g = json.loads(GATE.read_text(encoding="utf-8"))
    base = json.loads(ARCH.read_text(encoding="utf-8"))
    # 引擎底座
    eng = d["引擎现状"]
    assert eng["19场景_vs_cpython_几何"] == 3.24
    assert "3.230" in eng["19场景_说明"] and "3.246" in eng["19场景_说明"] and "3.243" in eng["19场景_说明"]
    assert eng["vs_rust_固定规模"]["M349_几何"] == base["运行"]["vs_rust"]["几何"] == 9.26
    ratios = [x["差几倍"] for x in eng["vs_rust_固定规模"]["场景"]]
    assert len(ratios) == 8
    geo = math.exp(sum(math.log(x) for x in ratios) / len(ratios))
    assert abs(eng["vs_rust_固定规模"]["当前_几何"] - round(geo, 2)) <= 0.01
    assert 4.5 <= geo <= 5.2
    shr = (9.26 - geo) / 9.26
    assert abs(eng["vs_rust_固定规模"]["差距缩小比例"] - round(shr, 3)) <= 0.002
    assert shr >= 0.40, "vs Rust 差距缩 ≥40% 是路径图闸门"
    # 自举前端数据与 M365 数据文件一致（同一站实测）
    sf = eng["自举前端"]
    gates = {x["名"]: x["实测"] for x in g["门槛"]}
    assert sf["源码行数"] == 11114 and sf["文件数"] == 3 and sf["固定种子字节"] == 1415909
    assert sf["整编ms"] == {"rust": gates["整编速度"]["rust_ms"],
                           "自举_vm": gates["整编速度"]["自举_vm_ms"],
                           "自举_aot": gates["整编速度"]["自举_aot_ms"]}
    assert sf["小脚本启动ms"]["rust"] == gates["启动"]["rust_ms"]
    assert sf["小脚本启动ms"]["自举_vm"] == gates["启动"]["自举_vm_ms"]
    assert sf["小脚本启动ms"]["额外_vm"] == gates["启动"]["额外_vm_ms"]
    assert sf["整编峰值MB"]["rust"] == g["内存"]["整编_rust_峰值MB"]
    assert sf["整编峰值MB"]["自举_vm"] == g["内存"]["整编_自举_vm_峰值MB"]
    assert sf["整编峰值MB"]["自举_aot"] == g["内存"]["整编_自举_aot_峰值MB"]
    assert sf["整编峰值MB"]["直跑开jit"] == g["内存"]["整编_自举直跑_峰值MB"]
    assert sf["AOT覆盖"]["编译_jaot"] == {"字节": 2905, "函数": 4}
    assert g["决策"]["是否切换"] is False and g["决策"]["默认前端"] == "rust"


# ---------------------------------------------------------------------------
# 二、不改代码承诺：默认前端仍 rust
# ---------------------------------------------------------------------------

@无宿主
def test_不改代码承诺_默认前端仍rust(tmp_path: Path):
    src = tmp_path / "小.jsh"
    src.write_text("打印(1 + 2)\n", encoding="utf-8")
    for extra in ([src], ["--ast", src], ["--dump-bytecode", src]):
        a = _跑([EXE, *extra])
        b = _跑([EXE, "--前端", "rust", *extra])
        assert a == b and a[0] == 0, (extra, "默认前端偏离 rust")
    c = _跑([EXE, "--前端", "自举", src])
    assert c[0] == 0 and c[1] == b"3\n"
    # 默认解析仍在代码里（未被改成自举）
    run_rs = (ROOT / "rust" / "src" / "run.rs").read_text(encoding="utf-8")
    assert '值.unwrap_or("rust")' in run_rs
    # M365 决策仍不切换
    g = json.loads(GATE.read_text(encoding="utf-8"))
    assert g["决策"]["是否切换"] is False and g["决策"]["默认前端"] == "rust"


# ---------------------------------------------------------------------------
# 三、报告与文档同步
# ---------------------------------------------------------------------------

def test_报告与D记录路径图同步():
    rep = REPORT.read_text(encoding="utf-8")
    for 词 in ("只评估，不实现", "不立项", "无 0.4.2 或 0.5 实现承诺", "迷你 VM 原型",
               "1,658.5", "1.45M", "25.7M", "17.7", "10.70", "12.01", "74.2", "212/219",
               "11,114", "7,302", "16,017", "12,912", "继续扩", "离线工具", "0.5 建议",
               "不重写", "保持双轨", "不改任何代码"):
        assert 词 in rep, f"评估报告缺：{词}"

    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D223 · M366" in dd
    d223 = dd.split("## D223 · M366", 1)[1]
    for 词 in ("只评估", "1.45M", "17.7", "10.70", "12,912", "16,017", "7,302", "11,114",
               "test_m366_runtime_eval.py", "默认前端保持双轨", "不把「自举」当目标本身",
               "不改任何代码", "M367"):
        assert 词 in d223, f"D223 缺：{词}"

    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    for 词 in ("M366 运行时自举可行性评估", "docs/评估-运行时自举.md", "bench/runtime_eval.json",
               "17.7", "10.70", "不改代码"):
        assert 词 in a, f"执行架构缺：{词}"

    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M366 ✅ 已交付" in plan and "下一站 **M367**" in plan
    assert "**v55（2026-12-30，M366" in plan
    for 词 in ("1.45M", "17.7", "10.70", "不改代码", "纯逻辑库", "离线工具"):
        assert 词 in plan, f"路径图 v55 缺：{词}"

    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    for 词 in ("M366", "1,658.5", "17.7", "10.70", "不改任何代码", "test_m366_runtime_eval.py",
               "docs/评估-运行时自举.md", "bench/runtime_eval.json"):
        assert 词 in 未发布, f"CHANGELOG 未发布缺：{词}"

    r = (ROOT / "README.md").read_text(encoding="utf-8")
    for 词 in ("D223", "M366", "测试现状：", "1.45M", "10.70", "docs/评估-运行时自举.md"):
        assert 词 in r, f"README 缺：{词}"
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M366 ✅ 已交付（D223）" in ag and "不改代码" in ag


def test_报告对后续站与承诺的边界写清():
    rep = REPORT.read_text(encoding="utf-8")
    # 0.5 建议按优先级且明确「不可行/不立项」的边界
    for 词 in ("0.5 建议（按优先级）", "继续用基石写纯逻辑标准库", "继续把离线工具/测试编排写在基石",
               "VM / IR / JIT / AOT / GC 保留 Rust 内核", "默认前端保持双轨", "不把「自举」当目标本身"):
        assert 词 in rep, f"建议/边界缺：{词}"
    # 不算旧账：明确写清「只评估，不实现、不立项」且不改 M365 结论
    assert "不改变 M365" in rep
    assert "下一站 **M367**" in rep
    # 「如果全迁」的代价有量化估算而非空口
    seg = rep.split("3.3", 1)[1]
    assert "2–4 万行" in seg and "37,777" in seg and "不可能" in seg
