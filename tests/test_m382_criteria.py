# -*- coding: utf-8 -*-
"""M382 · 判据与夹具迁移：Python 执行器退出一致性主判据（D239 / D240）。

本节把「一致性判据」从 Python 引擎主链切到 Rust 宿主主链：
- `check_engines.py`：**Rust VM vs Rust 树遍历 `walk.rs`**（`--含自举` 再加自举前端列）；
- `conformance.py`：只走 Rust 前端（`_core`），`--frontend python` 已删；
- `引擎快照.py` / `对拍.jsh` + `对拍_子进程.py` / `engines.py` / CI：都只起 Rust 宿主；
- 测试面去向盘点与「跨 Python 版本」用例退役有记录（见 `docs/评估-Python退役.md` 附录）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path                            # noqa: E402

RUST = rust_exe_path()


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _跑(命令: list, 超时: int = 180):
    return subprocess.run([str(x) for x in 命令], cwd=str(ROOT),
                          capture_output=True, input=b"", timeout=超时)


def test_名单三表同源且都在语料清单里():
    import check_engines as CE

    名单 = json.loads((ROOT / "tools" / "对拍名单.json").read_text(encoding="utf-8"))
    assert 名单 == {"豁免": CE.EXEMPT, "树遍历已知缺口": CE.WALK_GAPS,
                   "自举前端已知缺口": CE.SELFHOST_GAPS}
    assert len(CE.EXEMPT) == 3 and len(CE.WALK_GAPS) == 0 and len(CE.SELFHOST_GAPS) == 6
    rels = {str(Path(p).resolve().relative_to(ROOT)).replace("\\", "/")
            for p in CE._corpora()}
    for 键 in 名单:
        assert set(名单[键]) <= rels, 键


def test_小样本对拍_含豁免与编译期检查对齐():
    """小样本：普通语料 + 块作用域错（walk-src 与 VM 同样做编译期检查）+ 豁免。"""
    r = _跑([sys.executable, "tools/check_engines.py", "--只这些",
             "tests/cases/01_算术.jsh", "tests/error_cases/82_循环体作用域.jsh",
             "examples/tutorial/13_HTTP服务.jsh"])
    文 = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    assert r.returncode == 0, 文[-800:] + r.stderr.decode("utf-8", "replace")[-400:]
    assert "语料 3 个 · 对拍 2 个 · 豁免 1 个 · **不一致 0 个**（Rust VM vs Rust 树遍历）" in 文
    assert "命中「树遍历已知缺口」登记：**0** 个（共登记 0 条）" in 文
    assert "Rust VM vs Rust 树遍历" in 文


def test_含自举列小样本_缺口登记不算不一致():
    r = _跑([sys.executable, "tools/check_engines.py", "--含自举", "--只这些",
             "tests/cases/01_算术.jsh", "tests/cases/32_标准库_M113.jsh",
             "tests/error_cases/82_循环体作用域.jsh"])
    文 = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    assert r.returncode == 0, 文[-800:] + r.stderr.decode("utf-8", "replace")[-400:]
    assert "**不一致 0 个**（Rust VM vs Rust 树遍历 + 自举前端）" in 文
    assert "自举前端不一致：**0** 个（命中「自举前端已知缺口」登记：**1** 个 / 共登记 6 条）" in 文


def test_对拍jsh与check_engines输出逐字一致_小样本():
    import check_engines as CE
    # 小样本（含豁免 + 已知缺口 + 普通语料）
    样本 = ["tests/cases/01_算术.jsh", "tests/error_cases/82_循环体作用域.jsh",
            "examples/tutorial/13_HTTP服务.jsh"]
    py = _跑([sys.executable, "tools/check_engines.py", "--只这些", *样本])
    assert RUST.is_file(), "需要 Rust 宿主"
    js = _跑([RUST, "tools/对拍.jsh", "--只这些", *样本])
    assert py.returncode == js.returncode == 0
    assert py.stdout.decode("utf-8", "replace").replace("\r\n", "\n") == \
        js.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def test_conformance只走Rust前端_python选项已删():
    import conformance as C

    with pytest.raises(SystemExit):
        C.main(["emit", "--frontend", "python", "--out", str(ROOT / "build" / "_m382_out")])
    源 = _读("tools/conformance.py")
    assert 'choices=["rust"]' in 源
    assert "def _开rust前端" in 源 and 'os.environ[T.FRONTEND_ENV] = "rust"' in 源
    # 冻结基线没被本版动过：语料数 226 与基线文件数一致
    基线 = list((ROOT / "tests" / "conformance" / "baseline").glob("*.json"))
    assert len(基线) == 226
    assert "226" in _读("tests/conformance/MANIFEST.json")


def test_engines三种形态全是Rust宿主_去掉PythonVM列():
    from oracle.jishi import engines as E

    assert E.引擎顺序 == ["树遍历", "自举前端", "Rust VM"]
    assert "Python VM" not in E.引擎顺序
    结果 = E.全跑('打印(1 + 2)\n', "t.jsh")
    assert all(结果[n]["ok"] for n in E.引擎顺序), 结果
    一致, 不同 = E.对比(结果)
    assert 一致 and not 不同
    assert 结果["Rust VM"]["out"].strip() == "3"
    源 = _读("oracle/jishi/engines.py")
    assert "oracle.jishi.interpreter" not in 源 and "oracle.jishi.vm" not in 源


def test_引擎快照与对拍适配层只起Rust宿主():
    快 = _读("tools/引擎快照.py")
    assert '"-m", "oracle.jishi.cli"' not in 快 and '"jishi-rs"' in 快
    适 = _读("tools/对拍_子进程.py")
    assert "oracle" not in 适
    assert "--walk-src" in 适 and '"--前端", "自举"' in 适
    对 = _读("tools/对拍.jsh")
    assert "--no-rust-vm" not in 对 and "--含自举" in 对
    assert "对拍_子进程" in 对


def test_CI不再用Python执行器作被测():
    ci = _读(".github/workflows/ci.yml")
    assert "python -m oracle.jishi.cli" not in ci
    assert "- name: 基石自测（被测 = Python 参考实现）" not in ci
    assert "- name: 第三方包自带测试（Python 宿主）" not in ci
    assert '"$BIN" tools/自测.jsh --被测 "$BIN"' in ci
    assert '"$BIN" 测试 examples/packages' in ci
    assert '"$BIN" 检查 examples/packages' in ci
    assert "selftest-py.log" not in ci and "pkgtest-py.log" not in ci


def test_Rust宿主提供ast_json与walk_src两个口径入口(tmp_path):
    if not RUST.is_file():
        pytest.skip("没有 Rust 宿主")
    p = tmp_path / "t.jsh"
    p.write_text('函数 加(a, b)：\n    返回 a + b\n打印(加(2, 3))\n', encoding="utf-8", newline="\n")
    r1 = subprocess.run([str(RUST), "--ast-json", p.name], cwd=str(tmp_path),
                        capture_output=True, timeout=60)
    assert r1.returncode == 0, r1.stderr.decode("utf-8", "replace")
    ast = json.loads(r1.stdout.decode("utf-8"))
    assert "body" in ast and ast["body"][0]["类型"] == "FuncDef"
    r2 = subprocess.run([str(RUST), "--walk-src", p.name], cwd=str(tmp_path),
                        capture_output=True, timeout=60)
    r3 = subprocess.run([str(RUST), p.name], cwd=str(tmp_path),
                        capture_output=True, timeout=60)
    assert r2.returncode == 0 and r3.returncode == 0
    assert r2.stdout == r3.stdout == "5\n".encode("utf-8")


def test_测试面去向盘点已入档():
    评估 = _读("docs/评估-Python退役.md")
    assert "M382 附录" in 评估
    for 数 in ("108", "57", "165", "235"):
        assert 数 in 评估.split("M382 附录", 1)[1], f"附录缺统计 {数}"
    跳过 = _读("docs/测试跳过说明.md")
    assert "M382" in 跳过
    assert "test_前端行为不随_python_版本变" in 跳过
    决 = _读("docs/设计决策.md")
    assert "## D239" in 决 and "## D240" in 决
    图 = _读("docs/路径图-0.4.3.md")
    assert "M381 ❌ 已取消" in 图 and "总站数 19" in 图
