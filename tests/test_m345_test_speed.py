# -*- coding: utf-8 -*-
"""M345 · 测试提速（§23.1）：速度基线 + 第 1 节（并行）提速。

## 本站在哪、验什么

- **基线**：`bench/test_speed_baseline.json`（2026-12-25，`-n 4 --dist loadfile -m "not 计时"`）：
  **5717 用例 / 墙钟 752.9 秒**（通过 5638 / 跳过 79 / 失败 0；用例耗时和 2630.7s）。
- **优化后**（同一台机器，`-n 8` + 只读产物缓存 + 合并重复子进程）：见 CHANGELOG / 路径图 M345 交付块。
- **工具**：`tools/test_speed.py 测|看|对比` + `tools/speed_plugin.py`（逐用例耗时 / 文件占位 /
  worker 时间线 / 拖尾榜）；`tools/audit_tests.py --重复` + `tests/退役台账.json`（重复覆盖候选与
  退役对账，用户 2026-12-25 的想法 ①）。

## 判据为什么这么写

| 组 | 抓的是 |
|---|---|
| 基线与工具 | 基线格式/计数对得上；`看` / `对比` 能跑（不是写死的摆设） |
| 只读缓存 | 命中不重生成、**输入变了必须失效**、`JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制重跑 |
| 去重机制 | 台账对账（退役的不该还在、替代必须在、清理过的重复定义只剩 1 份）；`--重复` 退出 0 |
| 结构 | 提速点还在（m89 进程内 CLI / m312·m330·m331 只读缓存 / m233 done 进被监视目录 / 成对宿主并发） |
| 文档 | CHANGELOG / 路径图 / 退役流程 / 跳过说明 / AGENTS 写清基线与新口径 |
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")

from conftest import ROOT  # noqa: E402

PY = sys.executable
基线 = ROOT / "bench" / "test_speed_baseline.json"


def _跑工具(*参: str):
    r = subprocess.run([PY, *参], cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    return r.returncode, (r.stdout + r.stderr).replace("\r\n", "\n")


def test_速度基线文件存在且格式计数对():
    assert 基线.is_file(), "少了 bench/test_speed_baseline.json（M345 基线）"
    d = json.loads(基线.read_text(encoding="utf-8"))
    assert d["格式"] == "test_speed_v1"
    assert d["n"] == 4
    c = d["counts"]
    # 基线是 M345 优化**之前**（2026-12-25）量的：5717 用例 / 2630.7s 用例耗时和
    assert (c["passed"], c["skipped"], c["failed"], c["total"]) == (5638, 79, 0, 5717), c
    assert 730 <= d["wall_seconds"] <= 800, d["wall_seconds"]
    assert "tests/test_m89_format_rust.py" in d["files"]
    assert len(d["workers"]) == 4
    assert len(d["tests"]) >= 5700


def test_测速工具的看与对比能跑():
    码, 出 = _跑工具("tools/test_speed.py", "看", "bench/test_speed_baseline.json")
    assert 码 == 0, 出[-800:]
    for 词 in ("拖尾文件", "最慢用例", "worker 时间线", "test_m89_format_rust.py"):
        assert 词 in 出, f"`看` 的输出缺「{词}」：\n{出[-600:]}"
    码2, 出2 = _跑工具("tools/test_speed.py", "对比",
                        "bench/test_speed_baseline.json", "bench/test_speed_baseline.json")
    assert 码2 == 0, 出2[-800:]
    assert "墙钟变化" in 出2 and "慢榜" in 出2, 出2[-600:]


def test_只读产物缓存_命中不重生成_键变化失效_可强制重跑(tmp_path, monkeypatch):
    from conftest import 只读产物缓存

    # 外面若设了全局强制重跑，本用例先清掉，自己按步骤验命中/失效/强制
    monkeypatch.delenv("JISHI_NO_TEST_ARTIFACT_CACHE", raising=False)
    缓存名 = f"m345_unit_{os.getpid()}"
    键文件 = tmp_path / "输入.txt"
    键文件.write_text("v1", encoding="utf-8")
    目标 = tmp_path / "产物"
    次数 = {"n": 0}

    def 生成(目):
        次数["n"] += 1
        目.mkdir(parents=True, exist_ok=True)
        (目 / "结果.txt").write_text(f"第{次数['n']}次", encoding="utf-8")

    try:
        只读产物缓存(缓存名, "键串", [键文件], 目标, 生成)
        assert 次数["n"] == 1 and (目标 / "结果.txt").read_text(encoding="utf-8") == "第1次"
        # 第二次：同一钥匙 → 命中，不调生成
        只读产物缓存(缓存名, "键串", [键文件], 目标, 生成)
        assert 次数["n"] == 1 and (目标 / "结果.txt").read_text(encoding="utf-8") == "第1次"
        # 键文件变了 → 必须失效重生成（不会拿旧产物糊弄新输入）
        键文件.write_text("v2", encoding="utf-8")
        只读产物缓存(缓存名, "键串", [键文件], 目标, 生成)
        assert 次数["n"] == 2 and (目标 / "结果.txt").read_text(encoding="utf-8") == "第2次"
        # 显式强制不用缓存
        monkeypatch.setenv("JISHI_NO_TEST_ARTIFACT_CACHE", "1")
        只读产物缓存(缓存名, "键串", [键文件], 目标, 生成)
        assert 次数["n"] == 3 and (目标 / "结果.txt").read_text(encoding="utf-8") == "第3次"
    finally:
        shutil.rmtree(ROOT / "build" / "_test_cache" / 缓存名, ignore_errors=True)


def test_重复覆盖候选与退役台账对账():
    sys.path.insert(0, str(ROOT / "tools"))
    import audit_duplicates as A

    读 = lambda p: p.read_text(encoding="utf-8")          # noqa: E731
    文件们 = sorted((ROOT / "tests").glob("test_*.py"))
    重复 = A.查_重复候选(文件们, 读)
    assert 重复["同名重复定义"] == [], f"还有同文件同名重复定义（死代码）：{重复['同名重复定义']}"
    # 跨文件同体只是候选：至少要能报出来（否则机制失效）
    assert isinstance(重复["跨文件同体"], list) and isinstance(重复["共享长片段"], list)

    台账 = A.读退役台账()
    assert 台账["退役用例"], "退役台账是空的 —— 机制没在用"
    assert A.查_台账(台账, 读) == []
    标识 = {x["标识"] for x in 台账["退役用例"]}
    assert "tests/test_m138_runner_summary.py::test_跳过的那几条确实没期望文件" in 标识
    源 = (ROOT / "tests" / "test_m138_runner_summary.py").read_text(encoding="utf-8")
    assert "def test_跳过的那几条确实没期望文件" not in 源
    assert len(台账["死代码清理"]) >= 8


def test_审计工具重复模式能跑():
    码, 出 = _跑工具("tools/audit_tests.py", "--重复")
    assert 码 == 0, 出[-1200:]
    assert "退役台账对账通过" in 出 and "同文件同名重复定义：0 处" in 出, 出[-800:]


def test_提速点结构守卫():
    """防止后续站把 M345 的提速改回去（只查源码里还在不在）。"""
    读 = lambda rel: (ROOT / rel).read_text(encoding="utf-8")   # noqa: E731
    m89 = 读("tests/test_m89_format_rust.py")
    assert "_pycli.main" in m89 and "ThreadPoolExecutor" in m89
    m312 = 读("tests/test_m312_wasm_trim.py")
    assert "_构建缓存键" in m312 and "JISHI_NO_WASM_TRIM_CACHE" in m312
    assert "只读产物缓存" in 读("tests/test_m330_selfhost_compiler.py")
    assert "只读产物缓存" in 读("tests/test_m331_fixedpoint.py")
    assert "只读产物缓存" in 读("tests/conftest.py")
    m233 = 读("tests/test_m233_watch.py")
    assert "子: Path | None = None" in m233 and "子=子" in m233
    assert "--路数" in 读("tests/test_m326_duipai.py")
    # M382：m335 的「两宿主并发」是因 Python 宿主退役而**有意**去掉的（只剩 Rust 宿主一条路），
    # 不再要求 ThreadPoolExecutor；其余提速守卫照旧。
    for f in ("tests/test_m153_numbers.py", "tests/test_m155_render.py",
              "tests/test_m165_num_semantics.py", "tests/test_m301_tensor.py",
              "tests/test_m303_train.py", "tests/test_m304_train.py",
              "tests/test_m293_batch_parity.py"):
        assert "ThreadPoolExecutor" in 读(f), f"{f} 的并发优化被改回去了"


def test_M345文档写清基线与去重流程():
    读 = lambda rel: (ROOT / rel).read_text(encoding="utf-8")   # noqa: E731
    for rel, 词们 in {
        "CHANGELOG.md": ["M345", "test_speed.py", "test_speed_baseline.json"],
        "docs/路径图-0.4.1.md": ["v32", "M345", "test_speed"],
        "docs/测试退役流程.md": ["重复覆盖候选", "退役台账", "--重复"],
        "docs/测试跳过说明.md": ["M345", "test_m345_test_speed.py"],
        "AGENTS.md": ["M345", "test_speed.py"],
        "README.md": ["test_speed.py", "M345"],
    }.items():
        s = 读(rel)
        for 词 in 词们:
            assert 词 in s, f"{rel} 没写「{词}」"
