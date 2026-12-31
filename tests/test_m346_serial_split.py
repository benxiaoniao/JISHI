# -*- coding: utf-8 -*-
"""M346 · 测试提速②（§23.2）：第 2 节（`计时`）瘦身与重活分离 + 启动清理修复。

## 站点结论

- 原来第 2 节 90 条 `计时` 里混着两类完全不同的东西：
  ① **真正断言墙钟**（比值 / 绝对耗时 / 真实等待 / 子进程超时 / 独占端口）—— 必须串行独占；
  ② **纯 CPU / 重构建重活**（`check_walk.py`、自举 166 语料、嵌入层 cargo/gcc、Godot、
     打包安装、基准等价性自检）—— 打 `计时` 只是因为「放并行节会 CPU 饥荒」。
- M346 拆出 **第 3 节「重活」**（新标记 `重活`）：受控串行 1 路、独立超时与日志，
  结果并入 `tools/test_all.py` 汇总；`-m 计时` 只留第 ① 类（64 条；M353 后 65 条、M354 后 66 条、M355 后 67 条、M356 后 68 条、M357 后 69 条、M358 后 70 条、M359 后 71 条、M360 后 72 条、M362 后 73 条）。另有 4 条真端口/阻塞端到端（m132/m158×2/m218 阻塞）
  只判响应与端口放开、不断言耗时 ⇒ 也归重活节（串行 1 路，不抢端口）。
- **重活合并重复计算**：`test_m75`–`test_m80` 六个文件原来各起一遍 `tools/check_walk.py`
  （6 遍同一命令，纯重复重活）；现在共用一次真跑（`conftest.只读结果缓存`），
  每条判据自己的断言一条不少。
- **顺手修了启动白花**：`selfupdate::清升级残留` 原来没装在 `%LOCALAPPDATA%\\Programs\\jishi`
  就回退扫 `~/.jishi`（用户数据目录，本机 7 万多文件）**每次启动 0.30 秒**；
  现在只认真正的安装目录（带 `清单.json` 或卸载器），启动回到 ~0.026 秒。
- `tools/check_engines.py` 改为进程池并发（默认 4 路，`--路数 N` 可调，`--路数 1` 旧串行口径），
  输出/顺序/退出码逐字节不变 —— 基准版从 ~34s 回到 ~12s，`test_m326` 的 3 轮墙钟对拍从
  131.6s 降到 ~74s。

## 判据分组

| 组 | 抓的是 |
|---|---|
| 标记划分 | `重活` 正好是审计清单 26 条；`计时` 73 条；两者不交、合起来 99 条（一条不少；M353/M354/M355/M356/M357/M358/M359/M360/M362 各加 1 条性能闸门） |
| 墙钟清单 | 关键墙钟判据（m326/m293/JIT 闸门/服务等待/超时…）仍在 `计时` |
| 三节结构 | `test_all.py` 三节参数、`--只重活`/`--重活超时`、CI 与测速/批跑过滤同步 |
| 只读结果缓存 | 命中不重生成、键变失效、`JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制重跑、失败不缓存 |
| 共享 check_walk | m75–m80 六条都调共享助手、不再各自起子进程；conftest 助手有键含脚本/基线/宿主 |
| 启动清理 | 数据目录（无清单/卸载器）不当安装目录清；真安装目录照旧清（M283 不变） |
| 文档 | CHANGELOG / 路径图 / 设计决策 D201 / 跳过说明 / AGENTS 写明 M346 口径 |
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import ROOT  # noqa: E402

PY = sys.executable
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

#: M346 审计后进「重活节」的 26 条（纯 CPU / 重构建 / 真进程端到端，**不断言墙上时间**）
重活清单 = sorted([
    "tests/test_m132_site_example.py::test_小网站示例真的能起服务并响应",
    "tests/test_m135_runner.py::test_真语料全量_默认参数跑通",
    "tests/test_m158_http_tutorial.py::test_示例真的能起服务并回应",
    "tests/test_m158_http_tutorial.py::test_处理函数抛错回500而服务继续",
    "tests/test_m218_nonblock.py::test_阻塞启动照旧",
    "tests/test_m162_perf_baseline.py::test_基准机制自检_两份实现必须等价",
    "tests/test_m212_perf.py::test_两万行库在三个宿主上数据一致",
    "tests/test_m222_system.py::test_打包把关联写进清单",
    "tests/test_m222_system.py::test_三宿主清单逐字一致",
    "tests/test_m222_system.py::test_安装写注册表_卸载回收",
    "tests/test_m222_system.py::test_不动系统时只验文件",
    "tests/test_m222_system.py::test_没有引擎的包不写关联并说明",
    "tests/test_m251_embed.py::test_主crate的crate_type只有rlib",
    "tests/test_m251_embed.py::test_嵌入crate依赖的是jishi_ffi而不是重写一份",
    "tests/test_m251_embed.py::test_头文件在且声明了全部入口",
    "tests/test_m251_embed.py::test_动态库导出了十个符号",
    "tests/test_m251_embed.py::test_c示例能编能跑_并且输出被宿主接管",
    "tests/test_m251_embed.py::test_示例用的是别名导入_不是裸导入文本",
    "tests/test_m251_embed.py::test_take_output_不设io时能取到输出",
    "tests/test_m252_godot.py::test_在Godot里真跑一段基石代码",
    "tests/test_m75_walk.py::test_进度仪表能跑",
    "tests/test_m76_walk_builtins.py::test_进度仪表零不一致",
    "tests/test_m77_walk_control.py::test_进度仪表零不一致",
    "tests/test_m78_walk_functions.py::test_进度仪表零不一致",
    "tests/test_m79_walk_classes.py::test_进度仪表零不一致",
    "tests/test_m80_walk_exceptions.py::test_进度仪表全覆盖",
])


_收集缓存: dict[str, list[str]] = {}


def _收集(标记: str) -> list[str]:
    """`pytest --collect-only -m <标记>` → 节点 id 列表（按收集顺序）。

    M347：只收集**源码里出现过该标记的候选文件**（`test_all._标记候选文件`，
    与 `-m <标记>` 的选中集合等价、只是少了 300 个无关文件的收集），并在本进程内
    缓存结果（同文件的第二条判据复用同一次收集）—— 断言（26 / 73 条，随站点闸门增长）不变。
    """
    if 标记 in _收集缓存:
        return list(_收集缓存[标记])
    sys.path.insert(0, str(ROOT / "tools"))
    from test_all import _标记候选文件
    候选 = _标记候选文件(标记)
    r = subprocess.run(
        [PY, "-m", "pytest", *候选, "-q", "--collect-only", "-m", 标记],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=180)
    assert r.returncode in (0, 5), (r.returncode, r.stdout[-800:], r.stderr[-800:])
    出 = []
    for 行 in (r.stdout or "").splitlines():
        行 = 行.strip()
        if 行.startswith("tests/") and "::" in 行:
            出.append(行)
    _收集缓存[标记] = list(出)
    return 出

def test_标记划分_重活26条计时73条_一条不少且不交():
    with ThreadPoolExecutor(max_workers=2) as 池:
        f重 = 池.submit(_收集, "重活")
        f计 = 池.submit(_收集, "计时")
        重活, 计时 = f重.result(), f计.result()
    assert sorted(重活) == 重活清单, (
        "`重活` 标记的用例与 M346 审计清单不一致：\n"
        f"  多了：{sorted(set(重活) - set(重活清单))}\n"
        f"  少了：{sorted(set(重活清单) - set(重活))}")
    assert not (set(重活) & set(计时)), f"同一条既标重活又标计时：{sorted(set(重活) & set(计时))}"
    # M374：半开连接超时（2 参数化）+ 大文件内存峰值有界（2 参数化）= +4 ⇒ 计时 77 / 并集 103
    assert len(计时) == 77, f"`计时` 应为 77 条（103 − 26），实际 {len(计时)}"
    assert len(set(重活) | set(计时)) == 103, "非并行用例应正好是 103 条（重活 26 + 计时 77，M353…M362 各加 1 条 + M374 加 4 条）"


def test_墙钟清单_真正断言时间的判据仍在计时():
    计时 = set(_收集("计时"))
    # 这些是「真墙钟」代表（比值 / 绝对耗时 / 真实等待 / 子进程超时 / 独占端口）
    必须留 = [
        "tests/test_m326_duipai.py::test_墙钟不慢于Python版_三轮取最小",
        "tests/test_m293_batch_parity.py::test_墙钟差不超过五个百分点",
        "tests/test_m91_lsp_rust.py::test_计时_每次编辑不慢于Python",
        "tests/test_m182_jit_v1.py::test_同一段循环反复调用也走JIT",
        "tests/test_m190_func_jit.py::test_递归比解释器快一倍以上",
        "tests/test_m191_inline_call.py::test_函数调用密集比解释器快一点五倍",
        "tests/test_m188_frames.py::test_200瓦片加50精灵一帧不到16毫秒",
        "tests/test_m197_gamekit.py::test_迷你地牢每帧在六十帧预算内",
        "tests/test_m114_concurrent.py::test_小文件批量确实更快",
        "tests/test_m133_exec_detail.py::test_并行执行_确实比串行快",
        "tests/test_m162_perf_baseline.py::test_不许比基线退化",
        "tests/test_m212_perf.py::test_插入两万行的日志写比老办法快五倍",
        "tests/test_m212_perf.py::test_ai卡片冷启动不超过零点六秒",
        "tests/test_m279_wait_timeout.py::test_等50毫秒真的等[rs]",
        "tests/test_m340_http_contract.py::test_处理一轮真阻塞等待墙钟[rs]",
        "tests/test_m323_jit_slots2.py::test_闸门_新场景净收益都过十五个百分点",
        "tests/test_m336_jit_coverage.py::test_闸门_浮点遍历与当循环净收益过十五个百分点",
        "tests/test_m294_refslots.py::test_闸门_下标与追加都过十五个百分点",
        "tests/test_m92_cli_rust.py::test_独立_沙箱超时_真kill",
        "tests/test_m93_mcp_rust.py::test_独立_run_script到点真kill",
        "tests/test_m300_cff.py::test_性能_CFF一百次渲染不超过五秒",
        "tests/test_m342_variable_font.py::test_性能_合成400实例一百次渲染不超过五秒",
    ]
    缺 = [x for x in 必须留 if x not in 计时]
    assert not 缺, f"这些是墙钟判据，不该离开 `计时`：{缺}"
    # 审计移出的重活不得残留在计时里
    for x in ("tests/test_m75_walk.py::test_进度仪表能跑",
              "tests/test_m251_embed.py::test_动态库导出了十个符号",
              "tests/test_m222_system.py::test_打包把关联写进清单",
              "tests/test_m135_runner.py::test_真语料全量_默认参数跑通",
              "tests/test_m162_perf_baseline.py::test_基准机制自检_两份实现必须等价",
              "tests/test_m132_site_example.py::test_小网站示例真的能起服务并响应",
              "tests/test_m158_http_tutorial.py::test_示例真的能起服务并回应",
              "tests/test_m158_http_tutorial.py::test_处理函数抛错回500而服务继续",
              "tests/test_m218_nonblock.py::test_阻塞启动照旧"):
        assert x not in 计时, f"{x} 是纯重活，不该留在计时"


def test_test_all三节结构与过滤说明():
    源 = (ROOT / "tools" / "test_all.py").read_text(encoding="utf-8")
    for 要 in (
        '并行排除 = "not 计时 and not 重活"',
        'def _标记候选文件(标记: str) -> list[str]:',
        '[*_标记候选文件("计时"), "-q", "-m", "计时", "--tb=short", "-rf", "-rs"]',
        '"第 3 节（重活）"',
        '重活超时 = "300"',
        '"--重活超时"',
        '"--只重活"',
        '重活参数 = [*_标记候选文件("重活"), "-q", "-m", "重活", "--tb=short", "-rf", "-rs"]',
        '重活参数 += ["--timeout", 重活超时, "--timeout-method", "thread"]',
        "结果[\"第 3 节（重活）\"]",
    ):
        assert 要 in 源, f"test_all.py 缺「{要}」"
    # 标记已注册（否则 `-m 重活` 会有未知标记警告）
    配置 = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"重活:' in 配置 or "重活:" in 配置, "pyproject.toml 没注册 `重活` 标记"
    assert "计时:" in 配置


def test_测速与CI过滤同步排除重活():
    for 相对 in (".github/workflows/ci.yml", ".github/workflows/release.yml",
                 "tools/test_speed.py", "tools/批跑.py"):
        文 = (ROOT / 相对).read_text(encoding="utf-8")
        assert "not 计时 and not 重活" in 文, f"{相对} 的并行过滤没排除重活（会跟并行节抢核）"
    批跑 = (ROOT / "tools" / "批跑.py").read_text(encoding="utf-8")
    assert "计时 or 重活" in 批跑, "批跑.py 的串行节要同时覆盖 计时 + 重活"
    批跑jsh = (ROOT / "tools" / "批跑.jsh").read_text(encoding="utf-8")
    assert "not 计时 and not 重活" in 批跑jsh and "计时 or 重活" in 批跑jsh


def test_只读结果缓存_命中失效强制重跑_失败不缓存(tmp_path, monkeypatch):
    from conftest import 只读结果缓存

    monkeypatch.delenv("JISHI_NO_TEST_ARTIFACT_CACHE", raising=False)
    缓存名 = f"m346_unit_{os.getpid()}"
    键文件 = tmp_path / "输入.txt"
    键文件.write_text("v1", encoding="utf-8")
    计数 = tmp_path / "次数.txt"

    def 生成():
        计数.write_text(str(int(计数.read_text() if 计数.exists() else "0") + 1),
                        encoding="utf-8")
        return {"值": 键文件.read_text(encoding="utf-8"), "第几次": int(计数.read_text())}

    try:
        a = 只读结果缓存(缓存名, "键1", [键文件], 生成)
        b = 只读结果缓存(缓存名, "键1", [键文件], 生成)
        assert a == b == {"值": "v1", "第几次": 1}, (a, b)
        assert 计数.read_text() == "1", "命中缓存不该重生成"

        键文件.write_text("v2", encoding="utf-8")
        c = 只读结果缓存(缓存名, "键1", [键文件], 生成)
        assert c == {"值": "v2", "第几次": 2}, c

        monkeypatch.setenv("JISHI_NO_TEST_ARTIFACT_CACHE", "1")
        d = 只读结果缓存(缓存名, "键1", [键文件], 生成)
        assert d["第几次"] == 3, d
        monkeypatch.delenv("JISHI_NO_TEST_ARTIFACT_CACHE")
        e = 只读结果缓存(缓存名, "键1", [键文件], 生成)
        assert e["第几次"] == 3 and 计数.read_text() == "3", (
            "强制重跑后应把新结果写回缓存；再调用（不强制）应命中缓存、不再生成")

        # 可缓存=lambda False：失败结果不写缓存
        计数2 = tmp_path / "次数2.txt"
        def 生成2():
            计数2.write_text(str(int(计数2.read_text() if 计数2.exists() else "0") + 1),
                             encoding="utf-8")
            return {"rc": 1, "n": int(计数2.read_text())}
        f1 = 只读结果缓存(缓存名 + "_fail", "k", [键文件], 生成2, 可缓存=lambda r: r.get("rc") == 0)
        f2 = 只读结果缓存(缓存名 + "_fail", "k", [键文件], 生成2, 可缓存=lambda r: r.get("rc") == 0)
        assert f1["n"] == 1 and f2["n"] == 2, "失败结果被缓存了"
    finally:
        shutil.rmtree(ROOT / "build" / "_test_cache" / 缓存名, ignore_errors=True)
        shutil.rmtree(ROOT / "build" / "_test_cache" / (缓存名 + "_fail"), ignore_errors=True)


def test_六个walk判据共用一次check_walk真跑():
    for 名 in ("test_m75_walk.py", "test_m76_walk_builtins.py", "test_m77_walk_control.py",
              "test_m78_walk_functions.py", "test_m79_walk_classes.py",
              "test_m80_walk_exceptions.py"):
        文 = (ROOT / "tests" / 名).read_text(encoding="utf-8")
        assert "取_check_walk结果" in 文, f"{名} 没走共享 check_walk 助手"
        assert "@pytest.mark.重活" in 文, f"{名} 没标重活"
        assert "@pytest.mark.计时" not in 文, f"{名} 还留着计时标记"
        # 六条判据不得再各自起 check_walk 子进程
        assert '"check_walk.py")' not in 文, f"{名} 还在自己起 check_walk"
    c = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "def 取_check_walk结果() -> dict:" in c
    assert "只读结果缓存(\"check_walk\"" in c
    assert '"tests" / "conformance" / "baseline"' in c or '"conformance" / "baseline"' in c


@pytest.mark.skipif(os.name != "nt", reason="Windows 专有平台差异（清升级残留仅 Windows 执行）")
@pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 发行宿主")
def test_启动清理只扫真安装目录_数据目录不当安装目录(tmp_path):
    """M346：`清升级残留` 只认带 `清单.json`/卸载器的**真安装目录**。

    以前没装到默认位置时 `猜安装目录()` 回退到 `~/.jishi`（用户数据目录，本机 7 万
    多个文件）⇒ 每次启动递归扫一遍白花 ~0.3 秒。这里钉住两半：
    ① 数据目录（没有清单/卸载器）里有 `*.jishi-旧` 也**不**被扫/删；
    ② 真安装目录（有 `清单.json`）里**照旧**清掉（M283 行为不变）。
    """
    家 = tmp_path / "数据家"
    (家 / "bin").mkdir(parents=True)
    旧 = 家 / "bin" / "jishi.exe.jishi-旧"
    旧.write_text("旧映像占位", encoding="utf-8")
    env = dict(os.environ, JISHI_HOME=str(家))
    r = subprocess.run([str(RUST), "--version"], capture_output=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert 旧.is_file(), "数据目录不是安装目录：不该被清（否则每次启动都扫 7 万文件）"

    (家 / "清单.json").write_text("{}", encoding="utf-8")
    r = subprocess.run([str(RUST), "--version"], capture_output=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert not 旧.exists(), "真安装目录里的让路残留仍该清掉（M283 口径）"


def test_文档写明M346三节与启动清理口径():
    改动 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### 测试提速 · M346" in 改动, "CHANGELOG 缺 M346 条目"
    for 词 in ("重活", "第 3 节", "清升级残留", "check_engines", "计时"):
        assert 词 in 改动, f"CHANGELOG M346 缺「{词}」"
    路径图 = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "v33（2026-12-26，M346 交付）" in 路径图, "路径图缺 v33 摘要"
    assert "M346 ✅" in 路径图 or "M346 已交付" in 路径图, "路径图缺 M346 交付块"
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D201 · M346" in 决策, "设计决策缺 D201"
    跳过 = (ROOT / "docs" / "测试跳过说明.md").read_text(encoding="utf-8")
    assert "M346 口径" in 跳过, "测试跳过说明缺 M346 口径"
    总纲 = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M346 ✅ 已交付" in 总纲, "AGENTS 缺 M346 最新一行"
