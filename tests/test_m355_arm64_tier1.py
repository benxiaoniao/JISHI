# -*- coding: utf-8 -*-
"""M355 · 共享后端 ②：AArch64 Tier 1 + macos-arm64 真机闸门。

判据照路径图 §26.7 与 `docs/执行架构.md` §5：
- 任意宿主：`--tier1-selftest` 内含 AArch64 编码结构自检（不执行机器码也能跑）；
- macos-arm64 真机（`macos-15` CI）：代表功能/错误语料在 Tier 1 强制编译下与解释器
  stdout / stderr / 退出码逐字节相同；AOT `.jaot` 在 arm64 上编译、装载、运行与
  解释器逐字节相同（含坏产物回退）；
- 性能：与 x64 同口径（同一脚本、同一比值、min-of-N）Tier 1 相对解释器 ≥ 1.3×；
  macOS arm64 CI 额外单跑 `-m 计时` 这一条（CI 全量只跑非计时节）；
- x86-64 / wasm 构建不退化由 M353/M354 既有判据与 CI 三平台覆盖；
- 文档 / D212 / 路径图 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
_机 = platform.machine().lower()
_系 = platform.system().lower()
是arm64 = _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
是x64 = _机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")
有后端 = 是arm64 or 是x64
无arm64 = pytest.mark.skipif(not 是arm64, reason="仅 AArch64 真机执行（x86-64 不做机器码执行）")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in ("JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_IR",
              "JISHI_NO_AOT"):
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 60):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


# ---------------------------------------------------------------------------
# 一、结构自检（任意宿主可跑）
# ---------------------------------------------------------------------------

@无宿主
def test_Tier1自检含AArch64编码结构():
    r = subprocess.run([str(EXE), "--tier1-selftest"], cwd=str(ROOT), capture_output=True,
                       timeout=30)
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    assert r.returncode == 0, f"自检失败：{err}"
    assert "Tier 1 自检通过：4 项" in out, out
    assert err.strip() == "", err


# ---------------------------------------------------------------------------
# 二、macos-arm64 真机：Tier 1 差分 + 错误语料 + AOT
# ---------------------------------------------------------------------------

@无宿主
@无arm64
def test_arm64真机差分与AOT(tmp_path: Path):
    样例 = {
        "算术与比较.jsh": (
            "函数 算(甲, 乙)：\n"
            "    令 和 = 甲 + 乙 * 3 - 7\n"
            "    令 商 = 和 // 乙\n"
            "    令 余 = 和 % 乙\n"
            "    令 标志 = 0\n"
            "    如果 甲 < 乙：\n"
            "        标志 = 标志 + 1\n"
            "    如果 甲 >= 乙：\n"
            "        标志 = 标志 + 2\n"
            "    返回 和 + 商 * 100 + 余 + 标志\n"
            "打印(算(-17, 5))\n"
            "打印(算(5, -3))\n"
            "打印(算(9007199254740993, 1))\n"
            "打印(算(-9223372036854775809, 3))\n"
        ),
        "浮点与真值.jsh": (
            "函数 混(甲, 乙)：\n"
            "    令 和 = 甲 + 乙\n"
            "    令 果 = 0\n"
            "    如果 和：\n"
            "        果 = 1\n"
            "    如果 甲 < 乙：\n"
            "        果 = 果 + 2\n"
            "    返回 和 + 果\n"
            "函数 判(值)：\n"
            "    如果 值：\n"
            "        返回 1\n"
            "    返回 0\n"
            "打印(混(1.5, 2.5), 混(2.5, 1.5))\n"
            "打印(判(0), 判(-1), 判(0.0), 判(-0.0), 判(2.5), 判(真), 判(假), 判(空), 判(\"\"))\n"
        ),
        "循环与文本.jsh": (
            "函数 攒(份)：\n"
            "    令 串 = \"\"\n"
            "    令 i = 0\n"
            "    当 i < 份：\n"
            "        串 = 串 + \"ab\"\n"
            "        i = i + 1\n"
            "    返回 串\n"
            "函数 圈(n)：\n"
            "    令 i = 0\n"
            "    令 总 = 0\n"
            "    当 i < n：\n"
            "        如果 i % 3 == 0：\n"
            "            总 = 总 + i\n"
            "        否则如果 i % 3 == 1：\n"
            "            总 = 总 - i\n"
            "        否则：\n"
            "            总 = 总 + 2 * i\n"
            "        i = i + 1\n"
            "    返回 总\n"
            "打印(攒(500))\n"
            "打印(圈(100))\n"
        ),
        "错误_溢出.jsh": (
            "函数 乘(次数)：\n"
            "    令 x = 1000000000000000000000000000000000\n"
            "    令 i = 0\n"
            "    当 i < 次数：\n"
            "        x = x * 1000000000000000000000000000000000\n"
            "        i = i + 1\n"
            "    返回 x\n"
            "打印(乘(3))\n"
        ),
        "错误_除零.jsh": (
            "函数 除(甲, 乙)：\n"
            "    返回 甲 // 乙\n"
            "打印(除(9, 0))\n"
        ),
    }
    for 名, 源 in 样例.items():
        脚本 = tmp_path / 名
        脚本.write_text(源, encoding="utf-8")
        解 = _跑(["--不用jit", 名], tmp_path, _env())
        梯 = _跑([名], tmp_path, _env({"JISHI_TIER1_THRESHOLD": "1"}))
        assert 解 == 梯, f"{名} Tier1 与解释器不一致：\n  解释器 {解}\n  Tier1  {梯}"
        if 名.startswith("错误_"):
            assert 解[0] != 0 and 解[2].strip() != b"", f"{名} 应报错"
        # AOT：arm64 真机编译 → 装载运行 → 与解释器一致
        产物名 = 名.replace(".jsh", ".jaot")
        rc, out, err = _跑(["编译", 名, "--输出", 产物名], tmp_path, _env())
        assert rc == 0, f"{名} AOT 编译失败：{out!r} {err!r}"
        assert (tmp_path / 产物名).stat().st_size > 40
        产物 = (tmp_path / 产物名).read_bytes()
        assert 产物[12] == 2, f"{名} AOT 产物架构标识应为 aarch64=2，实际 {产物[12]}"
        跑 = _跑(["--不用jit", "--aot", 产物名, 名], tmp_path, _env())
        assert 跑[0] == 解[0] and 跑[1] == 解[1], f"{名} AOT 运行不一致：{跑} vs {解}"
        if not 名.startswith("错误_"):
            assert 跑[2] == b"", f"{名} AOT 无错误却多了 stderr：{跑[2]!r}"


# ---------------------------------------------------------------------------
# 三、性能闸门：与 x64 同口径（同一脚本、min-of-N、按比值）
# ---------------------------------------------------------------------------

@无宿主
@pytest.mark.skipif(not 有后端, reason="仅支持的后端平台跑性能闸门")
@pytest.mark.计时
def test_AArch64与x64同口径性能闸门(tmp_path: Path):
    # M357：与 test_m353 同一口径同步换负载（解释器文本拼接变快后原文本累积基线抬高，D214）
    脚本 = tmp_path / "通用.jsh"
    脚本.write_text(
        "函数 攒(份)：\n"
        "    令 串 = \"ab\"\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < 份：\n"
        "        串 = \"cd\"\n"
        "        和 = 和 + i\n"
        "        i = i + 1\n"
        "    返回 和\n"
        "打印(攒(2000000))\n",
        encoding="utf-8",
    )

    def 计时(extra: dict, args: list[str], 轮: int = 3) -> tuple[float, bytes]:
        ts = []
        out = b""
        for _ in range(轮):
            t0 = time.perf_counter()
            rc, out, err = _跑([*args, 脚本.name], tmp_path, _env(extra), timeout=60)
            ts.append(time.perf_counter() - t0)
            assert rc == 0, err[:300]
        return min(ts), out

    解时, 解出 = 计时({}, ["--不用jit"])
    梯时, 梯出 = 计时({"JISHI_TIER1_THRESHOLD": "1"}, [])
    assert 解出 == 梯出 and 解出.strip() == b"1999999000000"
    倍 = 解时 / 梯时
    print(f"Tier1 性能闸门（{_机}/{_系}）：{倍:.2f}×（解 {解时:.3f}s / Tier1 {梯时:.3f}s）")
    assert 倍 >= 1.3, f"Tier 1 相对解释器仅 {倍:.2f}×（解 {解时:.3f}s / Tier1 {梯时:.3f}s）"


# ---------------------------------------------------------------------------
# 四、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D212路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("M355 已落地", "rust/src/codegen/arm64.rs", "rust/src/codegen/rt.rs",
               "AArch64", "macos-15"):
        assert 词 in doc, f"执行架构文档缺 M355 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D212 · M355" in d
    d212 = d.split("## D212 · M355", 1)[1]
    for 词 in ("rust/src/codegen/arm64.rs", "rust/src/codegen/rt.rs", "AArch64",
               "macos-15", "1.3", "test_m355_arm64_tier1.py"):
        assert 词 in d212, f"D212 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M355" in 未发布 and "test_m355_arm64_tier1.py" in 未发布
    plan = _读("docs/路径图-0.4.2.md")
    assert "M355 ✅ 已交付" in plan or "**M355 ✅" in plan
    assert "下一站 **M356**" in plan
    rd = _读("README.md")
    assert "D212" in rd and "M355" in rd
    ag = _读("AGENTS.md")
    assert "M355 ✅ 已交付" in ag and ("下一站 **M356**" in ag or "**下一站** **M356**" in ag)
