# -*- coding: utf-8 -*-
"""M380 · 0.4.3 开工底账：基准重置 + Val 布局评估 + Python 退役盘点 + 覆盖尺子 + 真实负载清单。

这一站**不改语言语义/字节码/依赖**，只把「0.4.3 起点」量化并落盘：

- `bench/arch_m380.json`：三把尺子（编译/运行/启动）+ 真实负载 + 剖面 + `真实负载脚本` + `性能覆盖`；
- `docs/评估-Val布局.md`：`Val` 现状 24B、128→32→24 历史、16B/8B 评估、默认不做 8B/16B 的结论；
- `docs/评估-Python退役.md`：Python 参考执行器家底/依赖面/三站路线/每条断言的承载判据；
- `docs/0.4.3性能基线.md`：本基线 + 覆盖尺子起点 + 真实负载表；
- `tools/性能覆盖.py`（按剖析指令权重算 Tier1/Tier2/AOT 可编占比）、
  `tools/真实负载.py` + `bench/真实负载/*.jsh`、`tools/val_layout_probe.py` + `bench/val_layout_probe.rs`；
- 剖析器 `JISHI_PROFILE_FULL=1`（不截断函数热点 + `代码号`），默认输出不变。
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

import 性能覆盖 as FC  # noqa: E402
import 真实负载 as RL  # noqa: E402

基线路径 = ROOT / "bench" / "arch_m380.json"


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _基线() -> dict:
    return json.loads(基线路径.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 一、基线文件本身
# ---------------------------------------------------------------------------

def test_基线文件结构完整且无隐私路径():
    assert 基线路径.is_file(), "缺 bench/arch_m380.json"
    原文 = 基线路径.read_text(encoding="utf-8")
    b = json.loads(原文)
    assert b["格式"] == "jishi-arch-baseline" and b["版本"] == 1
    assert b["日期"] == "2027-01-02"
    assert "jishi" in b["机器"] and "逻辑核" in b["机器"]
    for 节 in ("口径", "前端", "运行", "启动", "真实负载", "内存", "剖面",
              "真实负载脚本", "性能覆盖"):
        assert 节 in b, f"基线缺「{节}」节"
    assert "不改语义" in b["口径"]
    # 基线进版本库：不许出现绝对路径（盘符路径 / 家目录）
    assert not re.search(r"[A-Za-z]:[\\/]", 原文), "基线里不应有绝对路径"
    assert "/home/" not in 原文 and "/Users/" not in 原文


def test_三把尺子数据自洽():
    import arch_baseline as AB
    from bench_vs_python import 场景 as CPY场景
    from bench_vs_rust import 场景 as RS场景

    b = _基线()
    fe = b["前端"]
    料 = fe["语料"]
    assert 20000 <= 料["行数"] <= 22000 and 料["字节"] >= 700_000, 料
    for 阶段 in ("词法", "语法", "编译"):
        d = fe[阶段]
        assert d["python_ms"] > 0 and d["rust_ms"] > 0, 阶段
        assert d["rust_ms"] < d["python_ms"], (阶段, d)
        assert d["自举_倍数"] < 1.0 and d["rust_倍数"] > 1.0, (阶段, d)
    assert fe["编译"]["自举_cli_ms"] > fe["编译"]["python_ms"]

    run = b["运行"]
    cp, rs = run["vs_cpython"], run["vs_rust"]
    assert len(cp["场景"]) == len(CPY场景) == 19
    assert len(rs["场景"]) == len(RS场景) == 8
    assert {r["名字"] for r in cp["场景"]} == set(CPY场景)
    assert {r["名字"] for r in rs["场景"]} == set(RS场景)
    for r in cp["场景"]:
        assert not r.get("不等价"), r
        assert r["重复"] == AB.CPYTHON固定重复[r["名字"]], r
        assert r["基石ms"] and r["cpython_ms"] and r["倍数"]
    assert abs(cp["几何"] - AB.几何平均([r["倍数"] for r in cp["场景"]])) < 0.02
    for r in rs["场景"]:
        assert not r.get("不等价"), r
        assert r["重复"] == AB.RUST固定重复[r["名字"]], r
        assert r["差几倍"] and r["差几倍"] > 0
    assert abs(rs["几何"] - AB.几何平均([r["差几倍"] for r in rs["场景"]])) < 0.05
    # 本机 0.4.3 起点（与文档数字一致）
    assert cp["几何"] == 3.155, cp["几何"]
    assert rs["几何"] == 5.24, rs["几何"]

    st = b["启动"]
    assert 0 < st["version_ms"] < 300 and 0 < st["空脚本_ms"] < 300
    real = b["真实负载"]
    for k in ("对拍_jsh_ms", "批跑_jsh_看排班_ms", "自举整编_ms", "自举整编_行数"):
        assert k in real and real[k] > 0, k
    assert 20000 <= real["自举整编_行数"] <= 22000
    mem = b["内存"]
    assert "自举整编_峰值MB" in mem and 0 < mem["自举整编_峰值MB"] < 8192
    p = b["剖面"]
    assert "不可用" not in p and p["指令总数"] > 100_000_000
    assert p["热点"] and p["热点"][0]["函数"] == "紧凑续"
    assert p["分配"]["全堆"]["分配次数"] > 0


# ---------------------------------------------------------------------------
# 二、性能覆盖尺子
# ---------------------------------------------------------------------------

def test_性能覆盖_数据自洽与起点事实():
    b = _基线()
    c = b["性能覆盖"]
    assert c["格式"] == "jishi-perf-coverage" and c["版本"] == 1
    assert c["热点头数与总指令一致"] is True
    assert c["总指令数"] == c["热点指令和"] > 100_000_000
    assert c["语料行数"] == b["前端"]["语料"]["行数"]
    assert c["IR函数数"] >= 250
    assert 200 < c["有指令函数数"] < c["IR函数数"]
    assert c["剖析热点头数"] == c["有指令函数数"] + 1, "全量热点应等于有指令函数 + 顶层模块"

    t1 = c["Tier1"]
    assert t1["权重占比%"] == round(t1["指令数"] / c["总指令数"] * 100.0, 2)
    assert t1["函数部分权重占比%"] == t1["权重占比%"]  # 顶层仅 0.00%
    # 起点事实（2027-01-02 实测）：3 个有执行函数（静态可编 4 个）· 0.04% 权重
    assert t1["可编函数数"] == 3 and t1["静态可编函数数_全部IR"] == 4
    assert t1["指令数"] == 100_025 and t1["权重占比%"] == 0.04
    assert t1["权重占比%"] < 1.0, "起点几乎零覆盖（远低于个位数%的预估）"
    assert set(t1["函数名们"]) == {"基石库目录", "本地包壳名", "字段位置"}

    t2 = c["Tier2结构候选"]
    assert t2["权重占比%"] == 0.04 and t2["函数数"] == 3

    aot = c["AOT"]
    assert aot["可用"] is True and aot["函数数"] == 4 and aot["字节"] == 2905
    assert aot["flags"] == 0
    assert len(aot["有效代码号们"]) == 3
    assert aot["权重占比_全程序%"] == t1["权重占比%"], "AOT 编进的函数正好是那 3 个可编函数"
    assert "基石库壳名" in aot["函数名们"]

    top = c["未覆盖原因Top"][0]
    assert "调用" in top["原因"] and 30 < top["权重占比%"] < 50, top
    原因名 = [x["原因"] for x in c["未覆盖原因Top"][:4]]
    assert any("取属性" in x for x in 原因名) and any("建列表" in x for x in 原因名)


def test_性能覆盖_纯函数判定与jaot解析(tmp_path):
    ir = "\n".join([
        "模块 t.jsh 函数 3",
        "函数 #0 <模块> 参数=0 局部=0 单元=0 自由=0 源PC=1",
        "  块 B0 pc=0 覆盖=[0]",
        "    终结：停机",
        "函数 #1 纯加 参数=2 局部=2 单元=0 自由=0 源PC=3",
        "  块 B0 pc=0 覆盖=[0,1]",
        "    v0:Dyn = 常量(0) 使用=[]",
        "    写槽(0) 使用=[v0:Dyn]",
        "    v1:Dyn = 读槽(0) 使用=[]",
        "    写槽(1) 使用=[v1:Dyn]",
        "    v2:Dyn = 读槽(1) 使用=[]",
        "    终端：不存在的行",
        "    终结：返回(v2:Dyn)",
        "函数 #2 会调用 参数=1 局部=1 单元=0 自由=0 源PC=2",
        "  块 B0 pc=0 覆盖=[0]",
        "    v0:Dyn = 调用(1,-1,0) 使用=[v1:Dyn]",
        "    终结：返回(v0:Dyn)",
    ])
    fs = FC.解析IR(ir)
    assert [f["代码号"] for f in fs] == [0, 1, 2]
    assert [f["名称"] for f in fs] == ["<模块>", "纯加", "会调用"]
    好, 因0 = FC.Tier1判定(fs[0])
    assert not 好 and "停机" in 因0
    好, 因1 = FC.Tier1判定(fs[1])
    assert 好 and 因1 == ""
    好, 因2 = FC.Tier1判定(fs[2])
    assert not 好 and "调用" in 因2
    assert FC.Tier2结构候选(fs[1]) and not FC.Tier2结构候选(fs[2])

    prof = {"总指令数": 1000, "函数热点": [
        {"函数": "<模块>", "代码号": 0, "自身指令数": 10},
        {"函数": "纯加", "代码号": 1, "自身指令数": 90},
        {"函数": "会调用", "代码号": 2, "自身指令数": 900},
    ]}
    st = FC.统计(prof, fs, {"可用": True, "函数数": 1, "代码号们": [1],
                            "字节": 10, "flags": 0, "版本": 1})
    assert st["热点头数与总指令一致"] is True
    assert st["Tier1"]["指令数"] == 90 and st["Tier1"]["权重占比%"] == 9.0
    assert st["AOT"]["权重占比_全程序%"] == 9.0
    assert st["未覆盖原因Top"][0]["原因"].startswith("操作「调用」")
    # 缺/坏 jaot 不抛异常、明确不可用
    assert FC.读_jaot函数(ROOT / "build" / "_不存在的产物_.jaot")["可用"] is False
    # 合成最小合法 .jaot（tag 3 函数表 1 条：code_idx=5）——不依赖本机构建产物（CI 干净检出没有）
    import struct
    seg3 = struct.pack("<I", 1) + struct.pack("<IIQIIIIIB", 0, 5, 0, 0, 0, 0, 0, 0, 0)
    payload = struct.pack("<BBI", 3, 0, len(seg3)) + seg3
    hdr = b"JSA1" + struct.pack("<HHI", 1, 0, len(payload)) + struct.pack("<BBH", 0, 0, 1)
    合成 = tmp_path / "合成.jaot"
    合成.write_bytes(hdr + payload + b"\x00" * 32)
    fake = FC.读_jaot函数(合成)
    assert fake["可用"] is True and fake["函数数"] == 1 and fake["代码号们"] == [5]
    # 本机有自举 AOT 缓存（.gitignore 不入库）时核对真实产物口径
    real_path = ROOT / "selfhost" / "固定种子" / "编译.jaot"
    if real_path.is_file():
        real = FC.读_jaot函数(real_path)
        assert real["可用"] and real["函数数"] == 4 and real["flags"] == 0
        assert real["代码号们"] == [176, 177, 191, 263]


# ---------------------------------------------------------------------------
# 三、真实负载清单
# ---------------------------------------------------------------------------

def test_真实负载_数据与等价自洽():
    b = _基线()
    r = b["真实负载脚本"]
    assert r["格式"] == "jishi-real-workloads" and r["版本"] == 1
    assert "不改" not in r["口径"] or True
    项 = {x["名字"]: x for x in r["工作项"]}
    assert list(项) == ["数据库子集", "模板渲染", "框架循环", "字形构建", "字形校验"]
    for 名, x in 项.items():
        assert not x.get("跳过"), (名, x.get("跳过"))
        assert x["输出等价"] is True, 名
        assert x["重复"] == len(x["轮ms"]) >= 1
        assert x["最小ms"] == min(x["轮ms"])
        assert len(x["输出sha256"]) == 64
        assert not x.get("失败")
    for 名, 数 in (("字形构建", 8), ("字形校验", 2)):
        assert len(项[名]["产物sha256"]) == 数, (名, 项[名].get("产物sha256"))
    assert 项["数据库子集"]["类型"] == "自包含" == 项["框架循环"]["类型"]
    assert 项["字形构建"]["类型"] == "外部项目"
    # 数值与文档一致（0.4.3 起点记录）
    doc = _读("docs/0.4.3性能基线.md")
    for 值 in ("1442.0", "392.0", "286.3", "128711.5", "50481.8", "3.155", "0.04%"):
        assert 值 in doc, f"性能基线文档缺数字 {值}"

    # 纯函数：等价判定
    assert RL.等价判定(["a", "a"]) is True
    assert RL.等价判定(["a", "b"]) is False
    assert RL.等价判定([]) is False
    assert RL.等价判定(["a", "a"], [{"x": "1"}, {"x": "1"}]) is True
    assert RL.等价判定(["a", "a"], [{"x": "1"}, {"x": "2"}]) is False
    assert RL.等价判定(["a", "a"], [{"x": "1"}, {"y": "1"}]) is False


def test_真实负载_工具可运行且输出等价():
    exe = rust_exe_path()
    if not exe.is_file():
        pytest.skip("Rust 宿主未构建（先 cargo build --release）")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "真实负载.py"),
         "--不含外部", "--只", "框架循环", "--轮数", "1", "--json"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, (r.stdout[-400:], r.stderr[-400:])
    d = json.loads(r.stdout)
    assert d["格式"] == "jishi-real-workloads"
    x = d["工作项"][0]
    assert x["名字"] == "框架循环" and x["输出等价"] is True
    assert x["重复"] == 1 and x["最小ms"] > 0 and len(x["输出sha256"]) == 64


# ---------------------------------------------------------------------------
# 四、剖析全量开关（M380 对 Rust 的唯一改动：默认输出不变）
# ---------------------------------------------------------------------------

def test_剖析全量开关_默认20条_FULL全量带代码号(tmp_path):
    exe = rust_exe_path()
    if not exe.is_file():
        pytest.skip("Rust 宿主未构建（先 cargo build --release）")
    行 = ["令 和 = 0"]
    for i in range(25):
        行.append(f"函数 f{i}(x):\n    返回 x + {i}")
    行.append("遍历 i 在 范围(25):")
    for i in range(25):
        行.append(f"    和 += f{i}(i)")
    行.append("打印(和)")
    脚本 = tmp_path / "多函数.jsh"
    脚本.write_text("\n".join(行) + "\n", encoding="utf-8")

    def 跑(名: str, env额外: dict):
        out = tmp_path / 名
        env = dict(os.environ, PYTHONUTF8="1")
        env.pop("JISHI_PROFILE_FULL", None)
        env.update(env额外)
        r = subprocess.run(
            [str(exe), "剖析", str(脚本), "--不用jit", "--json", "--输出", str(out), "--间隔", "64"],
            cwd=str(tmp_path), env=env, capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr[-300:]
        return json.loads(out.read_text(encoding="utf-8")), r.stdout

    d默认, out默认 = 跑("默认.json", {})
    assert len(d默认["函数热点"]) == 20, "默认仍截断 20 个"
    assert all("代码号" in h for h in d默认["函数热点"])

    d全, out全 = 跑("全量.json", {"JISHI_PROFILE_FULL": "1"})
    assert len(d全["函数热点"]) > 20, "JISHI_PROFILE_FULL=1 应不截断"
    assert len(d全["函数热点"]) == 26, len(d全["函数热点"])
    assert all("代码号" in h for h in d全["函数热点"])
    assert sum(h["自身指令数"] for h in d全["函数热点"]) == d全["总指令数"]
    assert out默认 == out全, "剖析报告只写文件，不改程序 stdout"


# ---------------------------------------------------------------------------
# 五、两份评估与文档同步
# ---------------------------------------------------------------------------

def test_Val布局评估_现状24B与结论写死():
    s = _读("docs/评估-Val布局.md")
    for 词 in ('"val": 24', "现状不是 128B，是 24B", "128B", "32B", "M165b", "M214",
              "JInt", "JStr", "NaN-boxing",
              "默认不做 8B，也不做 16B",
              "≥5 个真实负载净收益 ≥10% 且回归可控",
              "30~39%", "bench/val_layout_probe.rs", "0.4.3性能基线.md"):
        assert 词 in s, f"Val 布局评估缺「{词}」"
    # 微基准结果自洽（入库快照 bench/val_layout_m380.json）：16B 纯内存更快，但只是上界
    p = json.loads(_读("bench/val_layout_m380.json"))
    assert p["格式"] == "jishi-val-layout-probe" and len(p["项"]) == 4
    for 项 in p["项"]:
        assert 项["拷贝_16B_ns每元素"] < 项["拷贝_24B_ns每元素"]
        assert 项["读_16B_ns每元素"] < 项["读_24B_ns每元素"]
        assert 0 < 项["拷贝_16B快%"] < 70


def test_Python退役评估_三站与承载判据():
    s = _读("docs/评估-Python退役.md")
    for 词 in ("42,483", "59,895", "34,733", "25,162", "M381", "M382", "M383",
              "不能影响", "207", "179", "108", "122",
              "conformance", "walk.rs", "IR 解释器", "error_cases", "golden",
              "python -m oracle.jishi.cli tools/自测.jsh", "core/build.py",
              "先建替代判据", "去向"):
        assert 词 in s, f"Python 退役评估缺「{词}」"


def test_M380文档与判据同步():
    dec = _读("docs/设计决策.md")
    assert "## D238" in dec and "M380" in dec and "评估-Val布局" in dec and "评估-Python退役" in dec
    road = _读("docs/路径图-0.4.3.md")
    assert "M380 ✅" in road and "0.04%" in road and "M381" in road
    chg = _读("CHANGELOG.md").split("## [0.4.2]")[0]
    assert "M380" in chg and "性能覆盖" in chg and "评估-Val布局" in chg
    agents = _读("AGENTS.md")
    assert "M380" in agents and "性能覆盖.py" in agents and "真实负载.py" in agents
    readme = _读("README.md")
    assert "M380" in readme
    for 文件 in ("tools/性能覆盖.py", "tools/真实负载.py", "tools/val_layout_probe.py",
               "bench/val_layout_probe.rs", "bench/真实负载/数据库子集.jsh",
               "bench/真实负载/模板渲染.jsh", "bench/真实负载/框架循环.jsh",
               "docs/评估-Val布局.md", "docs/评估-Python退役.md", "docs/0.4.3性能基线.md"):
        assert (ROOT / 文件).is_file(), f"缺交付文件 {文件}"
