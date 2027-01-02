# -*- coding: utf-8 -*-
"""M348 · 0.4.1 收口：版本冻结 / 文档定版 / 扩展同步 / 删除 PROGRESS.md。

这一站不写新功能，只钉「这一版对外说的事实」：
版本号七处与四个锁、两宿主自报、CHANGELOG 定版 + 总览、README 的规模/测试口径、
扩展 0.4.24 说明、陈旧 `PROGRESS.md` 彻底退场（现行入口不再指向它）。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _当前版本() -> str:
    """当前语言版本（唯一来源 `pyproject.toml`；M348 时是 0.4.1，M379 起为 0.4.2）。"""
    m = re.search(r'^version = "([^"]+)"', _读("pyproject.toml"), re.M)
    assert m, "pyproject.toml 里读不到 version"
    return m.group(1)


版本 = _当前版本()


# ---------------------------------------------------------------------------
# 一、版本冻结
# ---------------------------------------------------------------------------

def test_版本号七处一致():
    v = 版本
    assert re.search(rf'^version = "{re.escape(v)}"$', _读("pyproject.toml"), re.M)
    assert f'__FALLBACK__ = "{v}"' in _读("oracle/jishi/version.py")
    assert re.search(rf'^version = "{re.escape(v)}"$', _读("frontend/Cargo.toml"), re.M)
    assert re.search(rf'^version = "{re.escape(v)}"$', _读("core/Cargo.toml"), re.M)
    assert f'pub const LANG_VERSION: &str = "{v}";' in _读("rust/src/langdata.rs")
    m90 = _读("tests/test_m90_langspec_rust.py")
    assert f'assert d["version"] == "{v}", d["version"]' in m90
    assert f'assert out.startswith("# 基石（jishi）语言卡 v{v}（"), out[:60]' in m90


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
def test_两宿主版本自报一致():
    r = subprocess.run([str(rust_exe_path()), "--version"], cwd=str(ROOT), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=30)
    assert r.returncode == 0 and 版本 in (r.stdout + r.stderr), (r.stdout, r.stderr)
    p = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", "--version"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert p.returncode == 0 and 版本 in (p.stdout + p.stderr), (p.stdout, p.stderr)


def test_锁文件与crate版本同步():
    for d in ("frontend", "core", "rust", "wasm", "rust-embed"):
        锁 = _读(f"{d}/Cargo.lock")
        m = re.search(r'name = "jishi-frontend"\nversion = "([^"]+)"', 锁)
        assert m and m.group(1) == 版本, f"{d}/Cargo.lock 里 jishi-frontend 不是 {版本}"
    m = re.search(r'name = "jishi-core"\nversion = "([^"]+)"', _读("core/Cargo.lock"))
    assert m and m.group(1) == 版本, f"core/Cargo.lock 里 jishi-core 不是 {版本}"


# ---------------------------------------------------------------------------
# 二、CHANGELOG / README / 语言规格
# ---------------------------------------------------------------------------

def test_CHANGELOG定版并新开未发布():
    s = _读("CHANGELOG.md")
    assert s.startswith("## [未发布]\n"), "最上面应当是 [未发布]"
    # M349 起 0.4.2 开发段写在 [未发布] 下（不再要求它为空；只要求 0.4.1 定版段保持完整）
    assert "\n## [0.4.1] - 2026-12-26" in s, "0.4.1 定版标题不对"
    assert "### 0.4.1 总览" in s
    assert "### 收口 · M348" in s
    段 = s.split("## [0.4.1] - 2026-12-26", 1)[1].split("\n## [", 1)[0]
    assert "进 0.4.1）" not in 段, "0.4.1 正文里还留着开发期的「进 0.4.1」"


def test_README按版本事实更新():
    s = _读("README.md")
    assert f"**当前版本：{版本}**（" in s
    assert f"## {版本} 这一版有什么" in s
    assert "64 模块 / 779 函数" in s
    assert "759 函数" not in s
    assert re.search(r"配套扩展 \*\*0\.\d+\.\d+\*\*", s), "README 没写配套扩展版本"
    assert f"{版本} 已收口" in s
    m = re.search(r"测试现状：(\d+) 项，(\d+) 通过、(\d+) 项按环境跳过", s)
    assert m, "README 缺「测试现状：N 项，M 通过、K 项按环境跳过」"
    assert int(m.group(3)) == 88, f"跳过数口径变了：{m.group(3)}"
    assert int(m.group(1)) == int(m.group(2)) + int(m.group(3)), m.groups()
    assert int(m.group(1)) >= 5842, f"测试总数不应少于 0.4.1 定稿的 5842：{m.groups()}"


def test_语言规格规模数字同步():
    s = _读("docs/语言规格.md")
    assert "64 模块 / 779 函数" in s
    assert "759 函数" not in s


# ---------------------------------------------------------------------------
# 三、扩展同步
# ---------------------------------------------------------------------------

def test_扩展版本与说明同步():
    pkg = json.loads(_读("editors/vscode-jishi/package.json"))
    扩 = pkg["version"]
    assert re.fullmatch(r"0\.\d+\.\d+", 扩), 扩
    rd = _读("editors/vscode-jishi/README.md")
    for 必 in (f"**{版本}**", 扩, f"{版本} 配套变化"):
        assert 必 in rd, f"扩展 README 缺「{必}」"
    assert f"语言 {版本} 配扩展 {扩} 是正常的" in rd
    语法 = _读("editors/vscode-jishi/syntaxes/jishi.tmLanguage.json")
    assert '"recorddef"' in 语法 and "记录" in 语法
    assert "<<=|>>=|&=" in 语法, "位运算符/复合赋值高亮没进语法文件"


# ---------------------------------------------------------------------------
# 四、PROGRESS.md 退场
# ---------------------------------------------------------------------------

def test_PROGRESS已删除且无现行指针():
    assert not (ROOT / "PROGRESS.md").exists(), "PROGRESS.md 应已删除（M348）"
    agents = _读("AGENTS.md")
    assert "| `PROGRESS.md` |" not in agents, "AGENTS 的文档表还在把 PROGRESS.md 当现行"
    assert "进度日志写进 `PROGRESS.md`" not in agents
    assert "旧 `PROGRESS.md` 已于 M348" in agents, "AGENTS 缺删除记录"
    说 = _读("docs/版本历史/README.md")
    assert "## 已移除的汇总件" in 说 and "PROGRESS.md" in 说
    assert "已于 2026-12-26（M348）删除" in _读("docs/设计决策.md")
    assert '"PROGRESS.md"' not in _读("tests/test_m290_inno_removed.py"), \
        "m290 的历史文档白名单还列着已删除的文件"


def test_路径图与设计决策收口标记():
    图 = _读("docs/路径图-0.4.1.md")
    assert "M348 已交付" in 图
    assert "0.4.1 已收口" in 图
    决 = _读("docs/设计决策.md")
    assert "## D203" in 决 and "PROGRESS.md" in 决


def test_测试总数口径与基线一致():
    """README / AGENTS / CHANGELOG / 路径图 / 落盘基线 —— 五处说同一个数（0.4.2 起随基线动态核对）。"""
    m = re.search(r"测试现状：(\d+) 项，(\d+) 通过、(\d+) 项按环境跳过", _读("README.md"))
    assert m, "README 缺「测试现状：N 项，M 通过、K 项按环境跳过」"
    总, 过, 跳 = (int(x) for x in m.groups())
    # M378：新增 1 条外部 opt-in（六项目下游回归）默认 skip ⇒ 跳过 87→88；M379 收口不新增跳过
    assert 跳 == 88 and 总 == 过 + 跳 and 总 >= 5842, (总, 过, 跳)
    assert f"当前 **{总} 项**" in _读("AGENTS.md")
    assert f"{总} 项" in _读("CHANGELOG.md")
    assert (f"{总} 项" in _读("docs/路径图-0.4.2.md")
            or f"{总} 项" in _读("docs/路径图-0.4.3.md")), "当前总数应记在最新卷（0.4.2 卷保留收口历史）"
    b = json.loads(_读("bench/test_all_baseline.json"))
    assert b["合计"]["用例"] == 总, b["合计"]
    assert b["合计"]["通过"] == 过 and b["合计"]["跳过"] == 跳 and b["合计"]["失败"] == 0, b["合计"]
    # M379：墙钟口径见 test_m379_closeout（≤660s 闸门未达如实记录，不在此硬判 660 以免掩盖）
    assert b["合计"]["墙钟"] > 0
