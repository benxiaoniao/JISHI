# -*- coding: utf-8 -*-
"""M349 · 执行架构开工底账：三把尺子基线 + VM 剖面探针。

这一站**不改任何运行语义**，只把「量化」固定下来：

- `bench/arch_baseline.json`：前端三实现（Python/Rust/自举）同一 20,789 行语料、
  运行（19 场景 vs CPython + 8 对 vs 原生 Rust 重新量，**固定重复规模**）、
  启动（`--version` / 空脚本）、真实负载（对拍.jsh / 批跑.jsh 看排班 / 自举整编）
  与峰值内存、以及自举整编的 VM 剖面热点；
- `tools/arch_baseline.py`（测 / 对比）、`tools/arch_profile.py`（剖面摘要）；
- `tools/bench_frontend.py` 默认自设 `JISHI_PKG_ROOTS`，不再报 E0302；新增 `--json`；
- `rust/src/vmprof.rs` 只在 `--features vmprofile` 构建里存在（默认 release 零开销）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

基线路 = ROOT / "bench" / "arch_baseline.json"


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _基线() -> dict:
    return json.loads(基线路.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 一、基线文件本身
# ---------------------------------------------------------------------------

def test_基线文件结构完整且无隐私路径():
    assert 基线路.is_file(), "缺 bench/arch_baseline.json"
    原文 = 基线路.read_text(encoding="utf-8")
    b = json.loads(原文)
    assert b["格式"] == "jishi-arch-baseline" and b["版本"] == 1
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", b["日期"])
    assert "jishi" in b["机器"] and "平台" in b["机器"] and "逻辑核" in b["机器"]
    for 节 in ("口径", "前端", "运行", "启动", "真实负载", "内存", "剖面"):
        assert 节 in b, f"基线缺「{节}」节"
    assert "不改语义" in b["口径"]
    # 基线要进版本库：不许出现绝对路径（盘符路径 / 家目录）
    assert not re.search(r"[A-Za-z]:[\\/]", 原文), "基线里不应有绝对路径"
    assert "/home/" not in 原文 and "/Users/" not in 原文


def test_前端三实现同一语料且量级合理():
    fe = _基线()["前端"]
    料 = fe["语料"]
    assert 20000 <= 料["行数"] <= 22000, 料
    assert 料["字节"] >= 700_000, 料
    assert 料["token"] > 100_000 and 料["ast节点"] > 50_000, 料
    assert 料["代码对象"] > 100 and 料["指令数"] > 10000, 料
    for 阶段 in ("词法", "语法", "编译"):
        d = fe[阶段]
        assert d["python_ms"] > 0 and d["rust_ms"] > 0, 阶段
        assert d.get("自举_cli_ms") or d.get("自举_计数_ms"), f"{阶段} 缺自举耗时"
        # Rust 原生比 Python 参考快；自举前端（解释执行）比 Python 还慢
        assert d["rust_ms"] < d["python_ms"], (阶段, d)
        assert d["自举_倍数"] < 1.0, (阶段, d)
        assert d["rust_倍数"] > 1.0, (阶段, d)
    # 编译阶段是 0.4.2 的主闸门：Python 与 Rust 都有数
    assert fe["编译"]["python_ms"] > fe["编译"]["rust_ms"] > 0
    assert fe["编译"]["自举_cli_ms"] > fe["编译"]["python_ms"]


def test_运行19场景与原生Rust8对按固定规模重测():
    import arch_baseline as AB
    from bench_vs_python import 场景 as CPY场景
    from bench_vs_rust import 场景 as RS场景

    run = _基线()["运行"]
    cp = run["vs_cpython"]
    rs = run["vs_rust"]
    assert len(cp["场景"]) == len(CPY场景) == 19
    assert len(rs["场景"]) == len(RS场景) == 8
    assert {r["名字"] for r in cp["场景"]} == set(CPY场景)
    assert {r["名字"] for r in rs["场景"]} == set(RS场景)

    for r in cp["场景"]:
        assert not r.get("不等价"), r
        assert r["重复"] == AB.CPYTHON固定重复[r["名字"]], f"没按固定规模跑：{r}"
        assert r["基石ms"] and r["cpython_ms"] and r["倍数"]
    # 固定规模目标：每档净耗时 ~300–400ms（启动占比 <15%），不会只有几十毫秒
    assert min(r["基石ms"] for r in cp["场景"]) >= 150, \
        "重复次数太小：启动会主导，比值不可信"
    倍们 = [r["倍数"] for r in cp["场景"]]
    assert abs(cp["几何"] - AB.几何平均(倍们)) < 0.02
    assert sorted(cp["最慢"]) == sorted(r["名字"] for r in cp["场景"] if r["倍数"] < 1.0)

    for r in rs["场景"]:
        assert not r.get("不等价"), r
        assert r["重复"] == AB.RUST固定重复[r["名字"]], f"没按固定规模跑：{r}"
        assert r["差几倍"] and r["差几倍"] > 0
    assert abs(rs["几何"] - AB.几何平均([r["差几倍"] for r in rs["场景"]])) < 0.05


def test_启动真实负载与峰值内存():
    b = _基线()
    st = b["启动"]
    assert 0 < st["version_ms"] < 300
    assert 0 < st["空脚本_ms"] < 300
    real = b["真实负载"]
    for k in ("对拍_jsh_ms", "批跑_jsh_看排班_ms", "自举整编_ms", "自举整编_行数"):
        assert k in real and real[k] > 0, k
    assert 20000 <= real["自举整编_行数"] <= 22000
    assert real["对拍_jsh_ms"] > 1000 and real["批跑_jsh_看排班_ms"] > 100
    assert real["自举整编_ms"] > 2000
    mem = b["内存"]
    # 至少自举整编量到峰值内存（本机取工作集/ru_maxrss）
    assert "自举整编_峰值MB" in mem or "对拍_jsh_峰值MB" in mem
    for v in mem.values():
        assert 0 < v < 8192


# ---------------------------------------------------------------------------
# 二、剖面：自举前端 top-N 热点 / 指令 / IC / 分配
# ---------------------------------------------------------------------------

def test_剖面含自举前端热点指令与分配类别():
    import arch_profile as AP

    p = _基线()["剖面"]
    assert "不可用" not in p, p
    assert p["工作负载"].startswith("自举前端整编")
    assert p["语料行数"] and p["语料行数"] >= 20000
    assert p["墙钟ms"] and p["墙钟ms"] > 1000
    assert p["指令总数"] and p["指令总数"] > 10_000_000
    assert len(p["热点"]) >= 10

    热点 = p["热点"]
    for h in 热点:
        assert h["函数"], h
        assert h["指令数"] >= 0 and 0 <= h["采样占比"] <= 1.0
    assert 热点[0]["采样占比"] >= 0.05, f"Top1 热点占比太小：{热点[:3]}"
    assert sum(h["采样占比"] for h in 热点) <= 1.02
    assert any(h["调用次数"] > 0 for h in 热点)

    指令们 = {x["指令"] for x in p["指令Top"]}
    for 必 in ("LOAD_FAST", "LOAD_CONST", "CALL", "POP_JUMP_IF_FALSE"):
        assert 必 in 指令们, f"指令直方图缺 {必}"
    assert p["指令Top"][0]["次数"] > 0

    ic = p["内联缓存"]
    assert ic["命中"] + ic["未命中"] > 0 and 0 <= ic["命中率"] <= 1
    assert p["调用"]["总次数"] > 10_000 and p["调用"]["最大帧深"] >= 10

    类别 = p["分配"]["类别"]
    for 必 in ("字符串堆串", "列表", "字典", "集合", "单元", "闭包", "实例", "记录"):
        assert 必 in 类别, 必
    assert 类别["字符串堆串"]["次数"] > 0 and 类别["字符串堆串"]["字节"] > 0
    assert 类别["列表"]["次数"] > 0 and 类别["字典"]["次数"] > 0
    全堆 = p["分配"]["全堆"]
    assert 全堆["分配次数"] > 0 and 全堆["分配字节"] > 0
    assert "≤16B" in 全堆["大小档"]

    摘要 = AP.摘要(p)
    assert "指令总数" in 摘要 and "函数热点" in 摘要
    assert 热点[0]["函数"] in 摘要


def test_剖面默认不编进release():
    cargo = _读("rust/Cargo.toml")
    assert "vmprofile = []" in cargo
    lib = _读("rust/src/lib.rs")
    assert '#[cfg(feature = "vmprofile")]\npub mod vmprof;' in lib
    assert '#[cfg(feature = "vmprofile")]\n    prof: Option<crate::vmprof::Profiler>' in lib
    assert "p.tick(code_idx, ins.op, 帧深)" in lib
    src = _读("rust/src/vmprof.rs")
    for 必 in ("JISHI_PROFILE_OUT", "#[global_allocator]", "jishi-vm-profile",
              "内联缓存", "大小档"):
        assert 必 in src, 必
    assert "类_字符串堆" in _读("rust/src/jstr.rs")

    # 默认 release 宿主即使设了 JISHI_PROFILE_OUT 也不写文件（特性没编进去）
    exe = rust_exe_path()
    if not exe.is_file():
        pytest.skip("没有 Rust 宿主")
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="m349_prof_"))
    try:
        (d / "a.jsh").write_text("打印(1)\n", encoding="utf-8")
        out = d / "不该有.json"
        env = dict(os.environ)
        env["JISHI_PROFILE_OUT"] = str(out)
        r = subprocess.run([str(exe), "a.jsh"], cwd=str(d), env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=60)
        assert r.returncode == 0 and r.stdout.strip() == "1"
        assert not out.exists(), "默认 release 不该带剖面（vmprofile 只在另编时开）"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------------
# 三、工具：bench_frontend 自足 / arch_baseline 纯函数 / 可重复
# ---------------------------------------------------------------------------

def test_bench_frontend不设外部环境变量也能跑完并写json(tmp_path):
    src = _读("tools/bench_frontend.py")
    assert "确保包根环境()" in src and "JISHI_PKG_ROOTS" in src
    env = dict(os.environ)
    env.pop("JISHI_PKG_ROOTS", None)
    env["JISHI_NO_GUI"] = "1"
    out = tmp_path / "fe.json"
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "bench_frontend.py"),
         "--lines", "300", "--rounds", "1", "--自举", "--json", str(out)],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1200:]
    assert "E0302" not in (r.stdout + r.stderr)
    assert out.is_file()
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["lines"] > 0 and d["tokens"] and d["ast"] and d["bytecode"]
    assert d["selfhost"] and d["selfhost"]["compile"]["json_ms"] > 0


def test_arch_baseline对比函数与几何平均():
    import arch_baseline as AB
    assert AB.几何平均([1.0, 4.0, 16.0]) == pytest.approx(4.0)
    assert AB.几何平均([]) == 0.0

    旧 = {
        "运行": {"vs_cpython": {"几何": 1.25}},
        "启动": {"version_ms": 25.0, "空脚本_ms": 26.0},
        "前端": {"编译": {"python_ms": 100.0, "rust_ms": 50.0}},
    }
    新 = {
        "运行": {"vs_cpython": {"几何": 1.80}},
        "启动": {"version_ms": 27.0, "空脚本_ms": 26.5},
        "前端": {"编译": {"python_ms": 100.0, "rust_ms": 45.0}},
    }
    r = AB.对比(旧, 新, 噪声=15.0)
    assert not r["回归"]
    指标 = {x["指标"] for x in r["行"]}
    assert "运行/vs_cpython/几何" in 指标 and "启动/version_ms" in 指标
    assert "前端/编译/rust_ms" in 指标

    坏 = {**新, "启动": {"version_ms": 40.0, "空脚本_ms": 26.0},
          "运行": {"vs_cpython": {"几何": 0.90}}}
    r2 = AB.对比(旧, 坏, 噪声=15.0)
    回归 = {x["指标"] for x in r2["回归"]}
    assert "启动/version_ms" in 回归 and "运行/vs_cpython/几何" in 回归
    assert not AB.对比(旧, 旧)["回归"]


def test_启动两次量在噪声内(tmp_path):
    """工具可复跑：两次 `--只 启动` 都成功且数字同量级（不要求逐毫秒相同）。"""
    if not rust_exe_path().is_file():
        pytest.skip("没有 Rust 宿主")
    env = dict(os.environ)
    env["JISHI_NO_GUI"] = "1"
    出 = []
    for i in range(2):
        p = tmp_path / f"start{i}.json"
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "arch_baseline.py"),
             "测", "--只", "启动", "--快速", "--输出", str(p)],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)
        assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
        d = json.loads(p.read_text(encoding="utf-8"))
        出.append(d["启动"])
    for x in 出:
        assert 0 < x["version_ms"] < 500 and 0 < x["空脚本_ms"] < 500
    a, b = 出
    assert abs(a["version_ms"] - b["version_ms"]) <= max(30.0, 1.0 * max(a["version_ms"], b["version_ms"]))
    assert abs(a["空脚本_ms"] - b["空脚本_ms"]) <= max(30.0, 1.0 * max(a["空脚本_ms"], b["空脚本_ms"]))


# ---------------------------------------------------------------------------
# 四、文档记明
# ---------------------------------------------------------------------------

def test_文档记明M349与统一基线():
    改 = _读("CHANGELOG.md")
    assert "M349" in 改 and "arch_baseline.json" in 改
    图 = _读("docs/路径图-0.4.2.md")
    assert "M349" in 图 and "arch_baseline.json" in 图
    assert "✅ **M349" in 图 or "M349 ✅" in 图 or "M349 已交付" in 图
    assert "## D206" in _读("docs/设计决策.md")
    assert "M349" in _读("AGENTS.md")
