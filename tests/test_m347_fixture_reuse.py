# -*- coding: utf-8 -*-
"""M347 · 测试提速③（§23.3）：夹具/子进程复用 + 批跑/CI 对齐。

## 站点结论（M347）

- **根因修复：cargo 构建每次白重编** —— `rust/build.rs` 旧代码写死
  `cargo:rerun-if-changed=assets/基石.ico`，而图标在**仓库根** `assets/`（crate 在 `rust/`），
  相对 crate 的路径是一份**不存在的文件** ⇒ cargo 每次都把 build 脚本判脏 ⇒
  整条依赖链重编。实测 `tools/build_embed.py` 每遍 **48 秒**（`rust-embed` 增量构建
  0.06 秒才是正常的），CI 的 `rust-cache` 也跟着失效。删掉那行（真正的图标路径由
  `生成图标资源()` 按实际位置发 `rerun-if-changed`）后：
  - 重活节 m251（嵌入层 cargo+gcc）与 m252（Godot）各自少掉一次全量重编：
    **129.8 秒 → 34.8 秒**；
  - 本机 `cargo build --release` 恢复真正的增量（改一个文件不再等全量）。
- **耗时台账 / 慢榜统一口径**：新增 `tools/耗时台账.py`（`test_all.py` 与 `批跑.py`
  共用；`批跑.jsh` 自包含但字符串逐字一致并由判据钉住）——同一份 `build/批跑_耗时.json`
  （版本 2、秒 / 每文件、`setup+call+teardown` 求和、0.00 按条数×0.005 兜底），
  同一个慢榜标题与行格式。
- **`tools/test_all.py`** 自动挂 `speed_plugin` 收三阶段耗时，输出每节「用例/通过/跳过/失败/
  墙钟/用例耗时和」、慢榜（与批跑同格式）、与基线对比（`bench/test_all_baseline.json`，
  含验收基线 996.8s → 闸门 660s）；`--写基线` / `--基线` 可更新/指定。
- **CI / release 对齐**：两边 pytest 都带 `-n 4 --dist loadfile --timeout 180
  --timeout-method thread`（release.yml 原来 **漏了 `--dist loadfile`**）；显式
  `JISHI_NO_TEST_ARTIFACT_CACHE=1`（不缓存测试结果，只靠 `rust-cache` 缓存构建产物）。

## 判据分组

| 组 | 抓的是 |
|---|---|
| build.rs 增量 | 失效的 `assets/基石.ico` 监听不再回来；图标路径在 `生成图标资源()` 里真的发 |
| 共享台账 | 读/写/合并、0.00 兜底、坏文件容错、慢榜格式（半入远离零）与批跑两版逐字一致 |
| test_all 汇总 | 挂 speed_plugin、三节口径、耗时汇总、慢榜、基线对比 / 写基线 / 不一致提示 |
| CI 对齐 | 两 workflow 的 pytest 参数、timeout、不缓存测试结果（只有 rust-cache） |
| 调度/缓存 | `xdist_耗时排` 按台账降序且无台账不动；m162/m252 只读结果缓存不减断言；speed_plugin 记用例体内 skip 原因 |
| 文档 | CHANGELOG / 路径图 / D202 / 版本收口流程 / AGENTS |
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from conftest import ROOT  # noqa: E402
import 耗时台账 as 台账  # noqa: E402


# ---------------------------------------------------------------------------
# 一、build.rs：失效的图标监听删掉（增量构建根因）
# ---------------------------------------------------------------------------

def test_build_rs没有失效的图标监听():
    源 = (ROOT / "rust" / "build.rs").read_text(encoding="utf-8")
    生效行 = [ln.strip() for ln in 源.splitlines()
              if ln.strip().startswith("println!") and "rerun-if-changed" in ln]
    坏 = [ln for ln in 生效行 if "assets/基石.ico" in ln and ln.startswith(
        'println!("cargo:rerun-if-changed=assets/基石.ico")')]
    assert not 坏, f"build.rs 又写死了相对 crate 的失效图标监听（cargo 每遍重编）：{坏}"
    # 真正的图标监听还在 生成图标资源 里、按实际找到的路径发
    assert 'println!("cargo:rerun-if-changed={}", 图标.display());' in 源
    assert '根.join("..").join("assets").join("基石.ico")' in 源
    # 根目录的图标确实在（否则那行动态监听也没意义）
    assert (ROOT / "assets" / "基石.ico").is_file()


# ---------------------------------------------------------------------------
# 二、共享耗时台账 / 慢榜
# ---------------------------------------------------------------------------

def test_台账读写合并与兜底(tmp_path):
    路径 = tmp_path / "台账.json"
    台账.写台账(路径, {"tests/test_a.py": 1.5, "tests/test_zero.py": 0.0},
               旧={"tests/test_old.py": 9.0}, 条数={"tests/test_zero.py": 4})
    d = json.loads(路径.read_text(encoding="utf-8"))
    assert d["版本"] == 2
    assert d["说明"] == 台账.台账说明
    assert "共用" in d["说明"] and "setup+call+teardown" in d["说明"]
    文件 = d["文件"]
    assert 文件["tests/test_a.py"] == 1.5
    assert 文件["tests/test_old.py"] == 9.0, "这次没跑到的文件应保留旧值"
    assert 文件["tests/test_zero.py"] == pytest.approx(4 * 0.005), "0.00 应按条数×0.005 兜底"
    assert list(文件) == sorted(文件), "键要排序（稳定写入）"
    读回 = 台账.读台账(路径)
    assert 读回 == pytest.approx(文件)

    # 坏文件 / 丢前缀的垃圾键 → 当空台账 / 过滤掉
    (tmp_path / "坏.json").write_text("{不是 json", encoding="utf-8")
    assert 台账.读台账(tmp_path / "坏.json") == {}
    (tmp_path / "垃圾.json").write_text(json.dumps({
        "文件": {"tests/test_x.py": 2.0, "tests.py": 3.0, "test_x.py": 4.0, "bad": "x"}}),
        encoding="utf-8")
    assert 台账.读台账(tmp_path / "垃圾.json") == {"tests/test_x.py": 2.0}


def test_慢榜行格式与半入远离零():
    行们 = 台账.慢榜行({"tests/test_a.py": 94.65, "tests/test_b.py": 1.24,
                         "tests/test_c.py": 12.0}, 前=2)
    assert 行们 == ["       94.7s  tests/test_a.py", "       12.0s  tests/test_c.py"], 行们
    assert all(len(x.split("s  ")[0]) == 11 for x in 行们), "秒数列宽 7 + 4 空格"
    assert 台账.慢榜标题 == "  最慢的 8 个文件（已记进台账，下次派活按它来）："
    assert 台账.慢榜前 == 8


def test_批跑两版与test_all共用同一慢榜口径():
    批py = (ROOT / "tools" / "批跑.py").read_text(encoding="utf-8")
    assert "from 耗时台账 import" in 批py and "慢榜行" in 批py and "慢榜标题" in 批py
    assert "最慢的 8 个文件（已记进台账，下次派活按它来）：" not in 批py, \
        "批跑.py 应该用共享标题，不要再写一份"
    jsh = (ROOT / "tools" / "批跑.jsh").read_text(encoding="utf-8")
    assert "最慢的 8 个文件（已记进台账，下次派活按它来）：" in jsh
    assert "tools/批跑.py 与 tools/批跑.jsh 共用的耗时台账" in jsh
    assert "setup+call+teardown" in jsh
    assert "右对齐(定点(项[\"秒\"], 1), 7) + \"s  \"" in jsh, "jsh 慢榜行格式被改了"
    # 台账说明三处逐字一致
    assert 台账.台账说明 in jsh.replace('"\n                + "', "")
    testall = (ROOT / "tools" / "test_all.py").read_text(encoding="utf-8")
    assert "from 耗时台账 import" in testall
    assert "打印慢榜(文件耗时)" in testall and "写台账(台账默认路径" in testall


# ---------------------------------------------------------------------------
# 三、test_all：耗时汇总 / 慢榜 / 基线对比
# ---------------------------------------------------------------------------

def _假记录(文件前缀: str, 每秒: float):
    return [
        {"nodeid": f"{文件前缀}.py::test_1", "outcome": "passed", "seconds": 每秒,
         "setup": 0.1, "call": 每秒 - 0.1, "teardown": 0.0},
        {"nodeid": f"{文件前缀}.py::test_2", "outcome": "skipped", "seconds": 0.2,
         "setup": 0.2, "call": 0.0, "teardown": 0.0, "skip": "Skipped: 平台限制"},
    ]


def test_test_all汇总函数与基线对比(tmp_path, capsys):
    import test_all as T

    st = T._节统计(_假记录("tests/test_x", 1.5), 2.4)
    assert st["用例"] == 2 and st["通过"] == 1 and st["跳过"] == 1 and st["失败"] == 0
    assert st["墙钟"] == 2.4 and st["用例耗时和"] == 1.7
    assert st["跳过原因"] == ["tests/test_x.py::test_2 :: 平台限制"]

    耗时, 条数 = T._文件耗时(_假记录("tests/test_x", 1.5))
    assert 耗时 == {"tests/test_x.py": 1.7} and 条数 == {"tests/test_x.py": 2}

    报告 = {
        "节": {"第 1 节（并行）": st},
        "合计": {"墙钟": 2.4},
    }
    基线 = {
        "格式": "test_all_baseline_v1",
        "节": {"第 1 节（并行）": {**st, "墙钟": 3.4, "通过": 1}},
        "合计": {"墙钟": 3.4},
        "验收基线": T.验收基线,
    }
    T._对比基线(报告, 基线, "bench/test_all_baseline.json")
    出 = capsys.readouterr().out
    assert "与基线对比" in 出 and "3.4 →" in 出 and "-29.4%" in 出
    assert "条数/跳过原因：与基线一致 ✅" in 出
    assert "验收基线" in 出 and "996.8" in 出

    基线["节"]["第 1 节（并行）"]["跳过"] = 0
    基线["节"]["第 1 节（并行）"]["跳过原因"] = ["别的"]
    T._对比基线(报告, 基线, "b.json")
    出 = capsys.readouterr().out
    assert "不一致" in 出 and "跳过" in 出 and "跳过原因差" in 出


def test_test_all_main用speed插件出耗时汇总慢榜与基线(tmp_path, monkeypatch, capsys):
    import test_all as T

    调用 = []

    def 假跑(标题, 参数, 说明, 节超时=0.0, 耗时目录=None):
        调用.append((标题, list(参数), 耗时目录))
        if "第 1 节" in 标题:
            return True, 10.0, _假记录("tests/test_p1", 9.5)
        if "第 2 节" in 标题:
            return True, 2.0, _假记录("tests/test_s2", 1.5)
        return True, 1.0, _假记录("tests/test_h3", 0.6)

    monkeypatch.setattr(T, "_跑", 假跑)
    monkeypatch.setattr(T, "台账默认路径", tmp_path / "批跑_耗时.json")
    基线 = tmp_path / "baseline.json"
    rc = T.main(["--基线", str(基线), "--写基线", str(基线)])
    assert rc == 0
    出 = capsys.readouterr().out
    assert len(调用) == 3 and all(c[2] is not None for c in 调用), "三节都要带耗时目录"
    assert "耗时汇总" in 出 and "用例耗时和" in 出
    assert "最慢的 8 个文件（已记进台账，下次派活按它来）：" in 出
    assert "test_p1.py" in 出
    assert 基线.is_file(), "全量三节 --写基线 应写出基线"
    b = json.loads(基线.read_text(encoding="utf-8"))
    assert b["格式"] == "test_all_baseline_v1"
    assert set(b["节"]) == {"第 1 节（并行）", "第 2 节（串行·墙钟）", "第 3 节（重活）"}
    assert b["合计"]["用例"] == 6 and b["合计"]["跳过"] == 3
    assert b["验收基线"]["合计"] == 996.8 and b["验收基线"]["闸门秒"] == 660.0
    assert "tests/test_p1.py" in b["文件"]
    assert len(b["合计"]["跳过原因"]) == 3
    # 共享台账也写了（合并/格式同批跑）
    led = json.loads((tmp_path / "批跑_耗时.json").read_text(encoding="utf-8"))
    assert led["版本"] == 2 and "tests/test_p1.py" in led["文件"]

    # 第二次跑（条数/原因一致、耗时变了）应打印对比且通过验收判断
    rc2 = T.main(["--基线", str(基线)])
    assert rc2 == 0
    出2 = capsys.readouterr().out
    assert "与基线对比" in 出2 and "条数/跳过原因：与基线一致 ✅" in 出2
    assert "验收基线 996.8 秒 →" in 出2 and "✅" in 出2
    # 只跑一节时：不写基线
    rc3 = T.main(["--只重活", "--基线", str(基线), "--写基线", str(tmp_path / "no.json")])
    assert rc3 == 0
    出3 = capsys.readouterr().out
    assert "只跑了部分节 —— 不写基线" in 出3
    assert not (tmp_path / "no.json").exists()


# ---------------------------------------------------------------------------
# 四、CI / release 参数对齐
# ---------------------------------------------------------------------------

def test_CI与release参数对齐且不缓存测试结果():
    for 相对 in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        文 = (ROOT / 相对).read_text(encoding="utf-8")
        assert "-n 4 --dist loadfile --timeout 180 --timeout-method thread" in 文, \
            f"{相对} 的 pytest 参数没与 test_all 第 1 节对齐"
        assert 'JISHI_NO_TEST_ARTIFACT_CACHE: "1"' in 文, f"{相对} 没显式关只读产物缓存"
        assert "JISHI_NO_GUI: \"1\"" in 文
        assert "uses: actions/cache" not in 文, f"{相对} 不该缓存测试结果"
        assert "Swatinem/rust-cache@v2" in 文, f"{相对} 应只缓存 cargo 构建产物"
        assert "not 计时 and not 重活" in 文
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "-n 4 --dist loadfile" in rel, "release.yml 原来漏了 --dist loadfile"


# ---------------------------------------------------------------------------
# 四.5、按历史耗时排活 + 重活输出缓存 + 跳过原因
# ---------------------------------------------------------------------------

def test_耗时排_按台账降序且无台账不动():
    import xdist_耗时排 as X
    from collections import OrderedDict

    队列 = OrderedDict([("tests/test_fast.py", {}), ("tests/test_slow.py", {}),
                        ("tests/test_mid.py", {})])
    台账 = {"tests/test_slow.py": 97.0, "tests/test_mid.py": 12.0,
            "tests/test_fast.py": 0.5}
    排过 = X.重排(队列, 台账)
    assert list(排过) == ["tests/test_slow.py", "tests/test_mid.py", "tests/test_fast.py"]
    # 没有台账（CI 干净检出 / 首次跑）→ 原样不动（冷缓存不把重活一起放出来）
    assert list(X.重排(队列, {})) == list(队列)
    # 窗口里没有耗时记录的文件排最后（保持稳定顺序），不报错
    assert list(X.重排(队列, {"tests/test_mid.py": 5.0})) == \
        ["tests/test_mid.py", "tests/test_fast.py", "tests/test_slow.py"]
    源 = (ROOT / "tools" / "xdist_耗时排.py").read_text(encoding="utf-8")
    assert 'config.getvalue("dist")' in 源 and '!= "loadfile"' in 源, "只该接管 loadfile"
    assert 'JISHI_NO_TEST_ORDER' in 源
    testall = (ROOT / "tools" / "test_all.py").read_text(encoding="utf-8")
    assert '"-p", "xdist_耗时排"' in testall


def test_重活共用只读结果缓存_不减断言():
    m162 = (ROOT / "tests" / "test_m162_perf_baseline.py").read_text(encoding="utf-8")
    assert "只读结果缓存(\"m162_基准自检\"" in m162
    assert "可缓存=lambda r: not any(x.get(\"不等价\"" in m162, "不等价结果不该缓存"
    assert "assert 不等价 == []" in m162 and "assert len(快照[\"场景\"]) >= 15" in m162
    m252 = (ROOT / "tests" / "test_m252_godot.py").read_text(encoding="utf-8")
    assert "只读结果缓存(\"m252_godot真跑\"" in m252
    for 期望 in ("总分 259", "平均 86.3", "返回码 = 0", "不能除以零", "2 │"):
        assert f'assert "{期望}" in 出' in m252, f"m252 断言被改弱/删了：{期望}"
    assert "可缓存=lambda r: all(x in r.get(\"出\", \"\") for x in 期望)" in m252
    assert "@pytest.mark.重活" in m252 and "@pytest.mark.重活" in m162


def test_speed_plugin记录用例体内skip原因():
    import types
    import speed_plugin as SP

    SP._ACTIVE = True
    SP._REC.clear()
    SP._START.clear()

    class 报告:
        nodeid = "tests/test_m64_rust_vm_iter.py::test_遍历不是平方的"
        when = "call"
        duration = 0.3
        outcome = "skipped"
        skipped = True
        failed = False
        longrepr = ("tests/test_m64_rust_vm_iter.py", 261, "耗时太短、噪声占主导（1.9 / 38.5 ms），本次不判定")

    SP.pytest_runtest_logreport(报告())
    r = SP._REC["tests/test_m64_rust_vm_iter.py::test_遍历不是平方的"]
    assert r["outcome"] == "skipped" and "耗时太短" in r["skip"], r
    SP._ACTIVE = False
    SP._REC.clear()


# ---------------------------------------------------------------------------
# 五、文档
# ---------------------------------------------------------------------------

def test_文档写明M347增量构建与慢榜口径():
    改动 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### 测试提速 · M347" in 改动
    for 词 in ("build.rs", "rerun-if-changed", "耗时台账", "慢榜", "baseline", "JISHI_NO_TEST_ARTIFACT_CACHE"):
        assert 词 in 改动, f"CHANGELOG M347 缺「{词}」"
    路径图 = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "v34（2026-12-26，M347 交付）" in 路径图
    assert "M347 ✅" in 路径图 or "M347 已交付" in 路径图
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D202 · M347" in 决策
    收口 = (ROOT / "docs" / "版本收口流程.md").read_text(encoding="utf-8")
    assert "--写基线" in 收口 and "耗时台账" in 收口
    总纲 = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M347 ✅ 已交付" in 总纲
    assert (ROOT / "bench" / "test_all_baseline.json").is_file(), "缺三节耗时基线文件"
