# -*- coding: utf-8 -*-
"""M379 · 0.4.2 收口：版本冻结 / 文档定版 / 扩展 0.4.25 / 闸门复验 / 发布。

这一站不写新功能，只钉「0.4.2 对外说的事实」：
- 版本号七处 + 五份 Cargo.lock + 两宿主自报 + wasm 清单 + 固定种子/AOT 缓存；
- CHANGELOG 定版 `[0.4.2] - 2027-01-01`（总览 + 31 站明细，新 `[未发布]` 在顶）；
- README / 语言规格 / `docs/执行架构.md` 定稿 / 路径图 / AGENTS / 版本收口流程；
- 发布元数据 `docs/发布元数据/0.4.2.json`、闸门复验报告、扩展 0.4.25；
- 全量三节计数与基线一致，且 **≤660s 闸门未达时必须在文档里如实写明**（不伪装达标）。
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

版本 = "0.4.2"
日期 = "2027-01-01"
扩展版本 = "0.4.25"
种子SHA = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 一、版本冻结与产物
# ---------------------------------------------------------------------------

def test_版本冻结七处与五份锁():
    assert re.search(rf'^version = "{re.escape(版本)}"$', _读("pyproject.toml"), re.M)
    assert f'__FALLBACK__ = "{版本}"' in _读("oracle/jishi/version.py")
    assert re.search(rf'^version = "{re.escape(版本)}"$', _读("frontend/Cargo.toml"), re.M)
    assert re.search(rf'^version = "{re.escape(版本)}"$', _读("core/Cargo.toml"), re.M)
    assert f'pub const LANG_VERSION: &str = "{版本}";' in _读("rust/src/langdata.rs")
    m90 = _读("tests/test_m90_langspec_rust.py")
    assert f'assert d["version"] == "{版本}", d["version"]' in m90
    assert f'assert out.startswith("# 基石（jishi）语言卡 v{版本}（"), out[:60]' in m90
    for d in ("frontend", "core", "rust", "wasm", "rust-embed"):
        m = re.search(r'name = "jishi-frontend"\nversion = "([^"]+)"', _读(f"{d}/Cargo.lock"))
        assert m and m.group(1) == 版本, f"{d}/Cargo.lock 里 jishi-frontend 不是 {版本}"
    m = re.search(r'name = "jishi-core"\nversion = "([^"]+)"', _读("core/Cargo.lock"))
    assert m and m.group(1) == 版本, f"core/Cargo.lock 里 jishi-core 不是 {版本}"
    wm = json.loads(_读("wasm/jishi-wasm.json"))
    assert wm["语言版本"] == 版本, wm.get("语言版本")


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
def test_两宿主版本自报与wasm清单一致():
    rs = subprocess.run([str(rust_exe_path()), "--version"], cwd=str(ROOT), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=30)
    assert rs.returncode == 0 and f"基石 jishi {版本}" in (rs.stdout + rs.stderr), (rs.stdout, rs.stderr)
    py = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", "--version"], cwd=str(ROOT),
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert py.returncode == 0 and f"基石 jishi {版本}" in (py.stdout + py.stderr), (py.stdout, py.stderr)
    r1 = subprocess.run([str(rust_exe_path()), "--wasm-info"], cwd=str(ROOT), capture_output=True,
                        timeout=30)
    r2 = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", "--wasm-info"], cwd=str(ROOT),
                        capture_output=True, timeout=60)
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stdout == r2.stdout == (ROOT / "wasm" / "jishi-wasm.json").read_bytes()
    assert f'"语言版本": "{版本}"'.encode("utf-8") in r1.stdout


def test_固定种子重冻与AOT缓存重生成(tmp_path):
    import hashlib
    种子 = (ROOT / "selfhost" / "固定种子" / "编译.jbc").read_bytes()
    assert len(种子) == 1535429
    assert hashlib.sha256(种子).hexdigest() == 种子SHA
    清单 = json.loads(_读("selfhost/固定种子/种子.json"))
    assert 清单["种子"]["sha256"] == 种子SHA and 清单["种子"]["字节"] == 1535429
    # 版本号进了固定种子的 Rust 前端哈希：清单里的 frontend/Cargo.toml 哈希必须与当前文件一致
    h = hashlib.sha256((ROOT / "frontend" / "Cargo.toml").read_bytes()).hexdigest()
    assert 清单["Rust前端"]["文件"]["frontend/Cargo.toml"] == h, "固定种子清单没随版本重冻"
    # AOT 缓存三份：本机 `--原生` 生成（.gitignore 忽略，发行包不内置），干净检出（CI）没有。
    # 本机三份都在就验大小（编译绑定种子 2905 B；词法/语法 145 B）；没有就**临时生成一份**验三产物齐
    # （固定种子绑定与可重复由 m363 另判；这里验的是「干净检出也能重生成出三份合法缓存」）。
    缓存们 = [("编译.jaot", ROOT / "selfhost" / "固定种子" / "编译.jaot"),
              ("词法.jaot", ROOT / "selfhost" / "词法.jaot"),
              ("语法.jaot", ROOT / "selfhost" / "语法.jaot")]
    if all(p.is_file() for _, p in 缓存们):
        目录 = None
        for 名, p in 缓存们:
            b = p.read_bytes()
            assert b.startswith(b"JSA1"), 名
            assert len(b) == (2905 if 名 == "编译.jaot" else 145), (名, len(b))
    else:
        目录 = tmp_path / "aot"
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "自举固定点.py"),
                            "--原生", "--输出目录", str(目录)],
                           cwd=str(ROOT), capture_output=True, timeout=300)
        assert r.returncode == 0, (r.stdout[-800:], r.stderr[-800:])
        for 名, _ in 缓存们:
            p = 目录 / 名
            assert p.is_file(), f"干净检出重生成缺 {名}"
            b = p.read_bytes()
            assert b.startswith(b"JSA1"), 名
            assert len(b) > (145 if 名 == "编译.jaot" else 0), (名, len(b))
            if 名 != "编译.jaot":
                assert len(b) == 145, (名, len(b))


# ---------------------------------------------------------------------------
# 二、CHANGELOG / README / 语言规格 / 执行架构 / 路径图
# ---------------------------------------------------------------------------

def test_CHANGELOG定版0点4点2并新开未发布():
    s = _读("CHANGELOG.md")
    assert s.startswith("## [未发布]\n"), "最上面应当是 [未发布]"
    title = f"## [{版本}] - {日期}"
    assert f"\n{title}" in s, f"CHANGELOG 缺定版标题 {title}"
    assert "### 0.4.2 总览" in s
    段 = s.split(title, 1)[1].split("\n## [", 1)[0]
    assert "进 0.4.2）" not in 段, "0.4.2 正文里还留着开发期的「进 0.4.2」标记"
    for 词 in ("执行架构换代", "自举纵深", "语言功能", "六项目 0.4.1 实测反馈", "收口（M379）",
               "M349", "M378", "M379", "779", "headless", "0.4.25"):
        assert 词 in 段, f"0.4.2 总览缺「{词}」"
    # 未发布段在最顶、0.4.2 之后紧接着是 0.4.1（历史不改写）
    assert s.index("## [未发布]") < s.index(title) < s.index("## [0.4.1] - 2026-12-26")


def test_README按0点4点2事实更新():
    s = _读("README.md")
    assert f"**当前版本：{版本}**（{日期}）" in s
    assert f"## {版本} 这一版有什么" in s
    assert "64 模块 / 779 函数" in s and "759 函数" not in s
    assert f"配套扩展 **{扩展版本}**" in s
    assert f"{版本} 已收口" in s and "M349–M379" in s
    # 三把尺子前后表
    for 词 in ("1.265×", "3.24×", "9.26×", "5.03×", "45.7%", "9,502", "+2.3%", "+8.7%"):
        assert 词 in s, f"README 三把尺子表缺「{词}」"
    # 架构 / 决策范围 / 边界
    assert "D1–D236" in s and "D236" in s
    assert "Tier 1" in s and "Tier 2" in s and ".jaot" in s
    assert "≤660" in s  # 未达项必须如实写在「0.4.2 这一版有什么」的边界段
    assert re.search(r"^## 往哪走$", s, re.M)


def test_语言规格规模与执行架构定稿():
    spec = _读("docs/语言规格.md")
    assert "64 模块 / 779 函数" in spec
    assert "--wasm-info" in spec
    ea = _读("docs/执行架构.md")
    assert "## 15. 0.4.2 收口定稿" in ea
    assert "定稿" in ea and "M379" in ea and "D236" in ea
    for 词 in ("M351 ✅", "M353 ✅", "M359 ✅", "M362 ✅", "M363–M365 ✅", "六条不变量",
               "3.24×", "5.03×", "未达", "自举", "≤660"):
        assert 词 in ea, f"docs/执行架构.md 定稿缺「{词}」"


def test_路径图与D236与收口流程():
    图 = _读("docs/路径图-0.4.2.md")
    assert f"M379 ✅ 已交付" in 图 and f"{版本} 已收口" in 图
    assert "v68（2027-01-01，M379 0.4.2 收口 / 发布交付）" in 图
    assert "**v67（2027-01-01" in 图  # 历史版本记录保留
    决 = _读("docs/设计决策.md")
    assert "## D236 · M379 0.4.2 收口" in 决
    d236 = 决.split("## D236 · M379 0.4.2 收口", 1)[1]
    for 词 in ("0.4.2", "0.4.25", "test_m379_closeout.py", "发布元数据", "未达"):
        assert 词 in d236, f"D236 缺「{词}」"
    流程 = _读("docs/版本收口流程.md")
    for 词 in ("自举固定点.py --冻结", "自举固定点.py --原生", "release_meta.py", "arch_baseline.py",
               "--写基线", "gen_wasm_manifest.py"):
        assert 词 in 流程, f"版本收口流程缺「{词}」（AOT 缓存/性能基线重跑步骤）"
    ag = _读("AGENTS.md")
    assert "M379 ✅ 已交付（D236）" in ag and "0.4.2 收口" in ag


# ---------------------------------------------------------------------------
# 三、发布元数据 / 闸门报告 / 扩展
# ---------------------------------------------------------------------------

def test_发布元数据0点4点2():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "release_meta.py"), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(_读("docs/发布元数据/0.4.2.json"))
    assert d["版本"] == 版本 and d["日期"] == 日期
    assert d["变更摘要"][0] == "0.4.2 总览"
    assert len(d["变更摘要"]) >= 30, f"0.4.2 变更摘要太少：{len(d['变更摘要'])}"
    assert d["示例数"] == len(d["示例清单"]) >= 60
    assert (ROOT / "docs" / "发布元数据" / "0.4.1.json").is_file()


def test_闸门复验报告与全量计数一致():
    from conftest import ROOT as R
    b = json.loads((R / "bench" / "test_all_baseline.json").read_text(encoding="utf-8"))
    m = re.search(r"测试现状：(\d+) 项，(\d+) 通过、(\d+) 项按环境跳过", _读("README.md"))
    assert m, "README 缺「测试现状：N 项，M 通过、K 项按环境跳过」"
    总, 过, 跳 = (int(x) for x in m.groups())
    assert 跳 == 88 and 总 == 过 + 跳 and 总 >= 6109, (总, 过, 跳)
    assert b["合计"]["用例"] == 总 and b["合计"]["通过"] == 过 and b["合计"]["跳过"] == 跳
    assert b["合计"]["失败"] == 0
    墙 = float(b["合计"]["墙钟"])
    assert 墙 > 0
    三节 = sum(float(b["节"][k]["墙钟"]) for k in ("第 1 节（并行）", "第 2 节（串行·墙钟）", "第 3 节（重活）"))
    assert abs(三节 - 墙) <= 0.6, (三节, 墙)
    assert f"当前 **{总} 项**" in _读("AGENTS.md")
    # M380：0.4.3 起总数会随判据增加而变——当前总数记在最新卷（0.4.2 卷保留收口历史 6119）
    assert f"{总} 项" in _读("CHANGELOG.md")
    assert (f"{总} 项" in _读("docs/路径图-0.4.2.md")
            or f"{总} 项" in _读("docs/路径图-0.4.3.md"))
    assert f"{墙:.1f}" in _读("README.md"), f"README 没写实测墙钟 {墙}"
    报告 = _读("docs/0.4.2闸门复验.md")
    # 0.4.2 收口历史数字冻结在报告里（0.4.3 的当前墙钟不进历史报告）
    assert "M379" in 报告 and "826.5" in 报告 and "未达" in 报告
    assert "| 1 |" in 报告 and "| 14 |" in 报告
    # 未达闸门：当前墙钟必须在 README / CHANGELOG / 0.4.3 基线或 D238 里如实写明（关键词 + 实际数字）
    if 墙 > 660:
        当前文们 = [("README", _读("README.md")),
                    ("CHANGELOG", _读("CHANGELOG.md")),
                    ("性能基线", _读("docs/0.4.3性能基线.md"))]
        if "## D238" in _读("docs/设计决策.md"):
            当前文们.append(("D238", _读("docs/设计决策.md").split("## D238", 1)[1]))
        for 名, 文 in 当前文们:
            assert "未达" in 文, f"{名} 没如实写 ≤660s 未达"
            assert f"{墙:.1f}" in 文 or str(round(墙)) in 文, f"{名} 没写实际墙钟 {墙}"
        assert "826.5" in 报告 and "未达" in 报告, "0.4.2 历史报告应保留收口时的 826.5/未达记录"
        assert "826.5" in _读("docs/设计决策.md").split("## D236", 1)[1]


def test_扩展0点4点25与高亮同步():
    pkg = json.loads(_读("editors/vscode-jishi/package.json"))
    assert pkg["version"] == 扩展版本, pkg.get("version")
    rd = _读("editors/vscode-jishi/README.md")
    for 必 in (f"**{版本}**", 扩展版本, "0.4.2 配套变化", "0.4.1 配套变化", "枚举", "类型标注"):
        assert 必 in rd, f"扩展 README 缺「{必}」"
    assert f"语言 {版本} 配扩展 {扩展版本} 是正常的" in rd
    语法 = _读("editors/vscode-jishi/syntaxes/jishi.tmLanguage.json")
    import json as _json
    tm = _json.loads(语法)
    repo = tm["repository"]
    assert "enumdef" in repo and "typeannotation" in repo and "recordpattern" in repo
    assert '"recorddef"' in 语法 and "<<=|>>=|&=" in 语法
    vsix = ROOT / "editors" / "vscode-jishi" / f"vscode-jishi-{扩展版本}.vsix"
    if vsix.is_file():
        assert vsix.stat().st_size > 10000
    # 扩展自带的高亮正则能编译（Python re 支持的写法）
    for 规则 in repo["typeannotation"]["patterns"]:
        re.compile(规则["match"])
    for 规则 in repo["enumdef"]["patterns"]:
        re.compile(规则["match"])
