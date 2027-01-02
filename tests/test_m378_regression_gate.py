# -*- coding: utf-8 -*-
"""M378 · 六项目联动回归 + 性能 / 测试闸门复核（E 段第八站，无语法变更）。

判据照 `docs/路径图-0.4.2.md` §30.8 与 D235：

1. **六项目清单与工具**（常驻并行）：
   - `docs/下游清单.toml` 六个真实项目（基石数据库 / 新官网 / 磐石 IDE / 营造框架 /
     中文字形数据集 / 桌面营造），每一步都有 `cmd` + `expect`；默认（不设
     `JISHI_EXTERNAL_TESTS`）只跑 `default = true` 的 基石数据库（CI 口径）；
   - `tools/下游回归.py` 支持本地路径（`local_path` / `copy_local`）、当前引擎垫片
     （`build/下游/_engine/jishi(.exe)` + PATH + `JISHI_BIN` / `JISHI_ENGINE`）、
     步骤级 `env` / `env_skip`（环境受限明说、不算失败）；合成工程上真跑验证。
2. **六项目实跑**（`JISHI_EXTERNAL_TESTS=1` 才跑，否则跳过）：跑一遍完整
   `tools/下游回归.py`，要求六项目所有步骤通过（或仅 `env_skip` 明示的环境受限）。
3. **性能闸门数据**（常驻并行）：`bench/arch_m378.json` 是 M378 复测的三把尺子：
   19 场景固定规模几何 ≥3.0×（M349 基线 1.265×）、vs Rust 差距较 M349 缩小 ≥40%、
   启动 ≤ M349 基线 +10%；对比无回归项（超噪声的耗时/倍数类）。
4. **闸门复验报告与文档**（常驻并行）：`docs/0.4.2闸门复验.md` 按 §33 22 条逐项有
   证据（未达项如实写）；`docs/真实项目.md` 记录六项目结果；D235 / 路径图 / CHANGELOG /
   README / AGENTS 同步。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"
六项目 = ["基石数据库", "新官网", "磐石 IDE", "营造框架", "中文字形数据集", "桌面营造"]


def _环境(**额外):
    e = dict(os.environ)
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY", "JISHI_EXTERNAL_TESTS"):
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["PYTHONUTF8"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    e.update({k: str(v) for k, v in 额外.items()})
    return e


def _工具(*args, env=None, timeout=120):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "下游回归.py"), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env or _环境())


# ---------------------------------------------------------------------------
# 一、清单与工具
# ---------------------------------------------------------------------------

def test_六项目清单结构完整():
    """六个项目都在清单里，关键步骤齐，默认/外部口径清楚。"""
    数据 = tomllib.loads((ROOT / "docs" / "下游清单.toml").read_text(encoding="utf-8"))
    表 = {x["name"]: x for x in 数据["downstream"]}
    assert set(表) == set(六项目), f"下游清单不是六项目：{sorted(表)}"
    assert 表["基石数据库"].get("default") is True, "基石数据库应默认跑（CI 口径）"
    for 名 in 六项目[1:]:
        assert not 表[名].get("default"), f"{名} 不应默认跑（要 JISHI_EXTERNAL_TESTS=1）"
        assert 表[名].get("local_path"), f"{名} 缺 local_path"
        assert 表[名].get("url") or 名 == "中文字形数据集", f"{名} 没写 url"
    assert 表["中文字形数据集"].get("copy_local") is True, "中文字形数据集会写产物，应复制本地副本"
    for 名, x in 表.items():
        assert x.get("steps"), f"{名} 没有步骤"
        for s in x["steps"]:
            assert s.get("name") and s.get("cmd"), f"{名} 步骤缺 name/cmd"
            assert "expect" in s, f"{名}/{s.get('name')} 没写期望输出"
    步名 = {名: [s["name"] for s in x["steps"]] for 名, x in 表.items()}
    assert any("45" in n for n in 步名["新官网"])
    assert any("迁移" in n for n in 步名["新官网"])
    assert any("HEAD" in n and "Range" in n and "登录" in n for n in 步名["新官网"])
    assert any("jishi 测试 tests" in n for n in 步名["磐石 IDE"])
    assert any("冒烟" in n for n in 步名["营造框架"])
    assert len(步名["中文字形数据集"]) == 3
    assert len(步名["桌面营造"]) == 4
    # --清单 输出：六个都在、默认/外部标清
    r = _工具("--清单")
    文 = (r.stdout + r.stderr)
    assert r.returncode == 0 and "清单 OK：6 个下游" in 文, 文[-500:]
    for 名 in 六项目:
        assert 名 in 文
    assert "基石数据库  [默认]" in 文 and "新官网  [外部]" in 文, 文[:800]


def test_下游回归_本地路径垫片与环境受限合成工程(tmp_path):
    """合成一个小工程真跑：本地路径 → 当前引擎垫片（PATH/JISHI_BIN）→ 期望输出 → 失败/环境受限。"""
    工程 = tmp_path / "合成工程"
    工程.mkdir()
    (工程 / "主.jsh").write_text(
        "导入 系统\n"
        "导入 文件\n"
        "令 回 = 系统.执行详细([\"jishi\", \"--version\"], 20)\n"
        "如果 非 回[\"输出\"].包含(\"基石 jishi\")：\n"
        "    抛出 值错误(\"PATH 上的 jishi 起不来：\" + 文本(回))\n"
        "令 bin = 系统.环境变量(\"JISHI_BIN\", \"\")\n"
        "如果 bin == \"\" 或 非 文件.文件存在(bin)：\n"
        "    抛出 值错误(\"JISHI_BIN 没设或指错：\" + bin)\n"
        "令 eng = 系统.环境变量(\"JISHI_ENGINE\", \"\")\n"
        "如果 eng == \"\" 或 非 文件.是目录(eng)：\n"
        "    抛出 值错误(\"JISHI_ENGINE 没设：\" + eng)\n"
        "打印(\"垫片通过\")\n",
        encoding="utf-8", newline="\n")
    (工程 / "受限度.py").write_text(
        "import sys\nprint('请求被 BLOCKED_BY_SANDBOX 拦住')\nsys.exit(1)\n",
        encoding="utf-8", newline="\n")
    (工程 / "失败.py").write_text("import sys\nprint('真失败')\nsys.exit(1)\n",
                                encoding="utf-8", newline="\n")
    路径 = str(工程).replace("\\", "/")
    清单 = tmp_path / "清单.toml"
    报告 = tmp_path / "报告.md"
    清单.write_text(f'''[[downstream]]
name = "合成工程"
local_path = "{路径}"
default = true

[[downstream.steps]]
name = "跑脚本"
cmd = ["jishi", "主.jsh"]
expect = "垫片通过"

[[downstream.steps]]
name = "环境受限步骤"
cmd = ["python", "受限度.py"]
env_skip = ["BLOCKED_BY_SANDBOX"]
''', encoding="utf-8", newline="\n")
    r = _工具("--清单路径", str(清单), "--报告", str(报告))
    文 = (r.stdout + r.stderr)
    assert r.returncode == 0, f"合成工程应通过（环境受限不算失败）：\n{文}"
    assert "✅ 跑脚本" in 文 and "环境受限" in 文, 文
    rep = 报告.read_text(encoding="utf-8")
    assert "✅" in rep and "⚠️ 环境受限" in rep and "❌" not in rep, rep
    # 垫片真的在 build/下游/_engine/（本轮运行建出来的）
    assert (ROOT / "build" / "下游" / "_engine" / ("jishi.exe" if os.name == "nt" else "jishi")).is_file()

    # 真失败（没写 env_skip）→ 退出码 1、报告有 ❌
    清单2 = tmp_path / "清单2.toml"
    报告2 = tmp_path / "报告2.md"
    清单2.write_text(f'''[[downstream]]
name = "合成工程"
local_path = "{路径}"
default = true

[[downstream.steps]]
name = "会失败"
cmd = ["python", "失败.py"]
expect = "永远不出现"
''', encoding="utf-8", newline="\n")
    r2 = _工具("--清单路径", str(清单2), "--报告", str(报告2))
    assert r2.returncode == 1, "真失败必须退 1"
    rep2 = 报告2.read_text(encoding="utf-8")
    assert "❌ 失败" in rep2 and "真失败" in rep2, rep2

    # 不设 JISHI_EXTERNAL_TESTS：非默认条目跳过（不联网、不失败）
    清单3 = tmp_path / "清单3.toml"
    清单3.write_text(f'''[[downstream]]
name = "外部合成"
local_path = "{路径}"
default = false

[[downstream.steps]]
name = "跑脚本"
cmd = ["jishi", "主.jsh"]
expect = "垫片通过"
''', encoding="utf-8", newline="\n")
    r3 = _工具("--清单路径", str(清单3))
    assert r3.returncode == 0, r3.stdout + r3.stderr
    assert "跳过 1 个外部下游" in r3.stdout and "JISHI_EXTERNAL_TESTS=1" in r3.stdout, r3.stdout


# ---------------------------------------------------------------------------
# 二、性能闸门数据（三把尺子）
# ---------------------------------------------------------------------------

def test_三把尺子复验数据不倒退():
    """`bench/arch_m378.json` 对 M349 基线：19 场景 ≥3.0×、vs Rust 缩 ≥40%、启动 ≤+10%。"""
    基 = json.loads((ROOT / "bench" / "arch_baseline.json").read_text(encoding="utf-8"))
    新 = json.loads((ROOT / "bench" / "arch_m378.json").read_text(encoding="utf-8"))
    assert 新["格式"] == "jishi-arch-baseline" and 新["版本"] == 1

    # 运行：19 场景几何（固定规模、同一重复表）
    几何基 = float(基["运行"]["vs_cpython"]["几何"])
    几何新 = float(新["运行"]["vs_cpython"]["几何"])
    assert abs(几何基 - 1.265) < 0.02, 几何基
    assert 几何新 >= 3.0, f"19 场景固定规模几何未达 3.0×：{几何新}"
    assert 几何新 > 几何基 * 2, f"相对 M349 没提升：{几何基} → {几何新}"
    # vs Rust 差距较 M349 缩小 ≥40%（9.26 → ≤5.56）
    rust基 = float(基["运行"]["vs_rust"]["几何"])
    rust新 = float(新["运行"]["vs_rust"]["几何"])
    assert rust基 >= 8.5, rust基
    assert rust新 <= rust基 * 0.6, f"vs Rust 差距没缩 ≥40%：{rust基} → {rust新}"

    # 启动 ≤ 基线 +10%
    启基 = 基["启动"]
    启新 = 新["启动"]
    assert 启新["version_ms"] <= 启基["version_ms"] * 1.10, (启基, 启新)
    assert 启新["空脚本_ms"] <= 启基["空脚本_ms"] * 1.10, (启基, 启新)

    # 自举整编：不慢于 M349 基线太多（M363 起自举前端加了功能，允许 ≤ +20%）
    real基 = float(基["真实负载"]["自举整编_ms"])
    real新 = float(新["真实负载"]["自举整编_ms"])
    assert real新 <= real基 * 1.20, f"自举整编比 M349 基线慢 >20%：{real基} → {real新}"

    # 19 场景逐项没有低于 M349 基线（退步守卫）
    低们 = []
    for x, y in zip(基["运行"]["vs_cpython"]["场景"], 新["运行"]["vs_cpython"]["场景"]):
        if float(y["倍数"]) < float(x["倍数"]):
            低们.append((x["名字"], x["倍数"], y["倍数"]))
    assert not 低们, f"有单项低于 M349 基线：{低们}"

    # 如实记录：前端编译尺子与「对拍 / 批跑排班」真实负载比 M349 慢（语料 AST/token 变大 +
    # 自举前端补了 D 段语法），属于「三把尺子不完全不倒退」——报告里必须写明，不藏
    报告 = (ROOT / "docs" / "0.4.2闸门复验.md").read_text(encoding="utf-8")
    assert "自举 14984.23" in 报告 or "14984.23" in 报告
    assert "退化" in 报告 or "未完全" in 报告


# ---------------------------------------------------------------------------
# 三、闸门复验报告与文档
# ---------------------------------------------------------------------------

def test_闸门复验报告与六项目记录同步():
    报告 = (ROOT / "docs" / "0.4.2闸门复验.md").read_text(encoding="utf-8")
    assert "M378" in 报告 and "§33" in 报告
    for i in range(1, 23):
        assert re.search(rf"^\| {i} \|", 报告, re.M), f"闸门复验报告缺第 {i} 条"
    for 词 in ("未达", "660", "真窗口", "三把尺子", "headless", "六项目"):
        assert 词 in 报告, f"闸门复验报告缺「{词}」"

    真实 = (ROOT / "docs" / "真实项目.md").read_text(encoding="utf-8")
    for 名 in 六项目:
        assert 名 in 真实
    for 词 in ("M378", "45/45", "445/445", "6/6", "30/30", "151", "HEAD", "Range", "未跑"):
        assert 词 in 真实, f"docs/真实项目.md 缺「{词}」"

    d = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D235 · M378" in d
    p = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M378 ✅ 已交付" in p and "下一站 **M379**" in p
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M378" in 未发布 and "D235" in 未发布 and "test_m378_regression_gate.py" in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D235" in r and "M378" in r
    g = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M378" in g and "M379" in g
    t = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "JISHI_EXTERNAL_TESTS" in t and "六项目" in t


# ---------------------------------------------------------------------------
# 四、六项目实跑（外部开关）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not 外部开关,
                    reason="外部项目联动判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 才跑六项目下游回归）")
def test_外部_六项目下游回归全过():
    """`JISHI_EXTERNAL_TESTS=1 tools/下游回归.py`：六项目关键脚本真跑并记录。"""
    e = _环境(JISHI_EXTERNAL_TESTS="1")
    rep = ROOT / "build" / "m378" / "下游_六项目.md"
    r = _工具("--报告", str(rep), env=e, timeout=1800)
    文 = (r.stdout + r.stderr)
    assert r.returncode == 0, f"六项目下游回归有失败：\n{文[-3000:]}"
    assert "✅ 全部通过" in 文, 文[-1000:]
    md = rep.read_text(encoding="utf-8")
    for 名 in 六项目:
        assert f"## {名}" in md, f"报告缺项目 {名}"
    assert "❌" not in md, md[:1000]
