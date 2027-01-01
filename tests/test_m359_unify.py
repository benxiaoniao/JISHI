# -*- coding: utf-8 -*-
"""M359 · 统一并轨：旧 JIT 归并/保留结论 + 开关统一 + 性能闸门。

判据照路径图 §27.4 与 `docs/执行架构.md` §5.6 / §8：
- 开关统一：`JISHI_JIT=0` / `--不用jit` / `JISHI_NO_TIER1=1` 关闭**全部运行时 JIT 层**
  （旧 loop/函数 JIT + Tier 1 + Tier 2）；`JISHI_NO_AOT=1` 只关 AOT（显式 `--aot` 在
  `JISHI_JIT=0` / `--不用jit` 下仍可用）；`JISHI_NO_TIER2=1` 只关 Tier 2；
  `JISHI_NO_OLD_JIT=1` 是并轨对比窄开关（只关旧 loop/函数 JIT，留新引擎同场量）。
- 旧 JIT 保留结论：三套既有基准（`bench_jit` 8 + `bench_jit_slots` 8 + `bench_jit_m336` 5
  = 21 形状）旧 loop JIT 21/21 覆盖且全部有代码生成；新引擎单独（`JISHI_NO_OLD_JIT=1`）
  只覆盖纯数值子集（7/21）⇒ **保留旧 JIT 为标准 Tier 1.5 特例**，不删；退场条件写进 D216。
- 错误/`--json-errors` 在开关矩阵下逐字节同；前端 `Module` 直接装载与字节码装载路径输出同。
- 性能（计时节）：19 场景固定规模几何 **≥3.0×** 且无单项低于 M349 基线；
  内联/范围预分配与前端直装收益记录在 D216。
- 文档 / D216 / 路径图 v48 / §27.4 / 执行架构 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import json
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
是后端平台 = (_机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")) or (
    _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
)
有后端 = pytest.mark.skipif(not 是后端平台, reason="JIT 仅支持 x86-64 / AArch64 后端平台")

_清 = (
    "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2", "JISHI_TIER2_THRESHOLD",
    "JISHI_FORCE_DEOPT", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_NO_AOT", "JISHI_IR",
    "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN", "JISHI_PKG_ROOTS",
    "JISHI_NO_OLD_JIT", "JISHI_JIT_DEBUG",
)


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in _清:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env or _env(),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写并跑(源: str, tmp: Path, 名: str = "s.jsh", extra: dict | None = None,
            args: list[str] | None = None):
    p = tmp / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return _跑([*(args or []), p.name], tmp, _env(extra))


def _编译行(log: str) -> list[str]:
    """调试日志里「真的编好了」的行（不含「封存/编不了」）。"""
    out = []
    for l in log.splitlines():
        if not l.startswith("[jit"):
            continue
        if "编好了" in l and "封存" not in l and "编不了" not in l:
            out.append(l)
    return out


def _旧jit编了(log: str) -> bool:
    return any(("[jit] 代码" in l or "[jit-func]" in l) for l in _编译行(log))


def _新引擎编了(log: str) -> bool:
    return any(("tier1 代码" in l or "tier2 代码" in l) for l in _编译行(log))


# ---------------------------------------------------------------------------
# 一、统一开关：总关 / 分层窄开关
# ---------------------------------------------------------------------------

@有后端
def test_统一开关_总关覆盖全部JIT层(tmp_path: Path):
    源 = (
        "函数 加(甲, 乙)：\n"
        "    返回 甲 * 2 + 乙\n"
        "令 和 = 0\n"
        "令 i = 0\n"
        "当 i < 300：\n"
        "    和 = 和 + 加(i, 1)\n"
        "    i = i + 1\n"
        "打印(和)\n"
    )
    p = tmp_path / "总关.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    基 = _跑([p.name], tmp_path, _env())
    assert 基[0] == 0 and 基[1].strip() == b"90000"

    # 默认（调试）：旧 JIT / Tier 层真的编了
    rc, out, err = _跑([p.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    log = err.decode("utf-8", "replace")
    assert rc == 0 and out == 基[1] and "编好了" in log and _旧jit编了(log), log[:500]

    # 三个「总关」入口：都不应有任何层的编译行，结果逐字节同
    for extra, args in (
        ({"JISHI_JIT": "0", "JISHI_JIT_DEBUG": "1"}, []),
        ({"JISHI_NO_TIER1": "1", "JISHI_JIT": "调试"}, []),
        ({"JISHI_JIT": "调试"}, ["--不用jit"]),
    ):
        rc, out, err = _跑([*args, p.name], tmp_path, _env(extra))
        log = err.decode("utf-8", "replace")
        assert rc == 0 and out == 基[1], (extra, args, rc, out[:100])
        assert not _旧jit编了(log) and not _新引擎编了(log), f"{extra} {args} 仍编了：\n{log[:500]}"
        assert "编好了" not in log, (extra, args, log[:400])

    # 并轨对比窄开关：只关旧 JIT，新引擎（Tier 2）接手
    rc, out, err = _跑([p.name], tmp_path,
                       _env({"JISHI_NO_OLD_JIT": "1", "JISHI_JIT": "调试",
                             "JISHI_TIER1_THRESHOLD": "1", "JISHI_TIER2_THRESHOLD": "1"}))
    log = err.decode("utf-8", "replace")
    assert rc == 0 and out == 基[1], (rc, out[:100])
    assert not _旧jit编了(log), f"NO_OLD_JIT 仍走旧 JIT：\n{log[:500]}"
    assert _新引擎编了(log), f"NO_OLD_JIT 下新引擎没编：\n{log[:500]}"


@有后端
def test_统一开关_分层窄开关互不误伤(tmp_path: Path):
    源 = (
        "令 和 = 0\n"
        "令 i = 0\n"
        "当 i < 300：\n"
        "    和 = 和 + i * 2\n"
        "    i = i + 1\n"
        "打印(和)\n"
    )
    p = tmp_path / "窄.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    基 = _跑([p.name], tmp_path, _env())
    assert 基[0] == 0 and 基[1].strip() == b"89700"
    # NO_TIER2 / NO_AOT：旧 loop JIT 仍应编好；NO_OLD_JIT：旧 JIT 不编但结果同
    for extra, want_old in (
        ({"JISHI_NO_TIER2": "1", "JISHI_JIT": "调试"}, True),
        ({"JISHI_NO_AOT": "1", "JISHI_JIT": "调试"}, True),
        ({"JISHI_NO_OLD_JIT": "1", "JISHI_JIT": "调试"}, False),
    ):
        rc, out, err = _跑([p.name], tmp_path, _env(extra))
        log = err.decode("utf-8", "replace")
        assert rc == 0 and out == 基[1], (extra, rc, out[:100])
        assert _旧jit编了(log) is want_old, (extra, log[:400])


@有后端
def test_AOT只受NO_AOT与TIER1总关控制(tmp_path: Path):
    源 = (
        "函数 加(甲, 乙)：\n"
        "    返回 甲 + 乙 * 2 - 1\n"
        "打印(加(4, 5))\n"
    )
    (tmp_path / "aot.jsh").write_text(源, encoding="utf-8", newline="\n")
    rc, out, err = _跑(["编译", "aot.jsh", "--输出", "aot.jaot"], tmp_path)
    assert rc == 0 and (tmp_path / "aot.jaot").is_file(), (out, err)
    基 = _跑(["--不用jit", "aot.jsh"], tmp_path)
    assert 基[0] == 0 and 基[1].strip() == b"13", 基
    # --不用jit / JISHI_JIT=0 都**不关**显式 AOT（只有 NO_AOT / NO_TIER1 关）
    for extra, args in (
        ({}, ["--不用jit", "--aot", "aot.jaot"]),
        ({}, ["--aot", "aot.jaot"]),
        ({"JISHI_JIT": "0"}, ["--aot", "aot.jaot"]),
    ):
        r = _跑([*args, "aot.jsh"], tmp_path, _env(extra))
        assert r[0] == 0 and r[1] == 基[1] and r[2] == b"", (extra, args, r)
    # JISHI_JIT=0 + JISHI_JIT_DEBUG=1：AOT 仍装载（旧/新 JIT 都关）
    rc, out, err = _跑(["--aot", "aot.jaot", "aot.jsh"], tmp_path,
                       _env({"JISHI_JIT": "0", "JISHI_JIT_DEBUG": "1"}))
    log = err.decode("utf-8", "replace")
    assert rc == 0 and "[jit] aot 已装载" in log, log[:400]
    assert not _旧jit编了(log) and not _新引擎编了(log), log[:400]
    # JISHI_NO_AOT=1：显式 --aot 被静默忽略，不装载
    rc, out, err = _跑(["--aot", "aot.jaot", "aot.jsh"], tmp_path,
                       _env({"JISHI_NO_AOT": "1", "JISHI_JIT_DEBUG": "1"}))
    log = err.decode("utf-8", "replace")
    assert rc == 0 and out == 基[1] and "[jit] aot 已装载" not in log, log[:400]


# ---------------------------------------------------------------------------
# 二、旧 JIT 基准形状覆盖对比（保留/退场书面结论的实测依据）
# ---------------------------------------------------------------------------

@有后端
def test_三套基准形状覆盖_旧JIT全编新引擎只纯数值(tmp_path: Path):
    import bench_jit as BJ
    import bench_jit_slots as BS
    import bench_jit_m336 as BM

    形状: list[tuple[str, str]] = []
    for 名, 模板 in BJ.场景.items():
        n = max(1000, int(2000 * BJ.规模系数.get(名, 1.0)))
        形状.append((f"bench_jit/{名}", 模板.format(n=n)))
    for 名, (模板, _) in BS.场景.items():
        形状.append((f"bench_jit_slots/{名}", 模板.format(n=1000)))
    for 名, (模板, _) in BM.场景.items():
        形状.append((f"bench_jit_m336/{名}", 模板.format(n=1000)))

    旧编 = 0
    新编 = 0
    for i, (名, 源) in enumerate(形状):
        p = f"s{i}.jsh"
        (tmp_path / p).write_text(源, encoding="utf-8", newline="\n")
        基 = _跑([p], tmp_path)
        assert 基[0] == 0, (名, 基[2][:300])
        # 默认：旧 JIT 编好；关掉全部 JIT：结果逐字节同
        r_old = _跑([p], tmp_path, _env({"JISHI_JIT": "调试"}))
        assert r_old[1] == 基[1], 名
        if _旧jit编了(r_old[2].decode("utf-8", "replace")):
            旧编 += 1
        r_off = _跑([p], tmp_path, _env({"JISHI_JIT": "0"}))
        assert r_off[0] == 基[0] and r_off[1] == 基[1], 名
        # 只关旧 JIT：新引擎（Tier 2 纯数值子集）接管
        r_new = _跑([p], tmp_path,
                    _env({"JISHI_NO_OLD_JIT": "1", "JISHI_JIT": "调试",
                          "JISHI_TIER1_THRESHOLD": "1", "JISHI_TIER2_THRESHOLD": "1"}))
        assert r_new[0] == 基[0] and r_new[1] == 基[1], 名
        if _新引擎编了(r_new[2].decode("utf-8", "replace")):
            新编 += 1
    print(f"三套基准形状 {len(形状)} 个：旧 JIT 覆盖 {旧编}/{len(形状)}；"
          f"新引擎单独覆盖 {新编}/{len(形状)}")
    assert 旧编 == len(形状) == 21, f"旧 JIT 基准形状覆盖变了：{旧编}/{len(形状)}"
    # 新引擎单独仍小于旧 JIT ⇒ D216 的「保留旧 JIT 为标准 Tier 1.5 特例」结论成立
    assert 新编 < 旧编, f"新引擎覆盖已追平/超过旧 JIT（{新编} vs {旧编}），应重评退场"


# ---------------------------------------------------------------------------
# 三、错误 / JSON 错误 / 完整装载路径一致
# ---------------------------------------------------------------------------

@有后端
def test_错误与JSON错误在开关矩阵逐字节同(tmp_path: Path):
    源 = (
        "函数 取(n)：\n"
        "    令 列 = [1, 2, 3]\n"
        "    令 i = 0\n"
        "    当 i < n：\n"
        "        i = i + 1\n"
        "    返回 列[i]\n"
        "打印(取(200))\n"
    )
    (tmp_path / "err.jsh").write_text(源, encoding="utf-8", newline="\n")
    for args, extra in (
        (["err.jsh"], {}),
        (["err.jsh"], {"JISHI_JIT": "0"}),
        (["err.jsh"], {"JISHI_NO_TIER1": "1"}),
        (["err.jsh"], {"JISHI_NO_OLD_JIT": "1"}),
        (["--不用jit", "err.jsh"], {}),
    ):
        r = _跑(args, tmp_path, _env(extra))
        assert r[0] != 0 and "索引越界" in r[2].decode("utf-8", "replace"), (args, extra, r)
        if args == ["err.jsh"] and not extra:
            基准 = r
        else:
            assert r == 基准, f"开关矩阵错误输出不一致：{extra} {args}\n{r}\n{基准}"
    for args, extra in (
        (["--json-errors", "err.jsh"], {}),
        (["--json-errors", "err.jsh"], {"JISHI_JIT": "0"}),
        (["--json-errors", "err.jsh"], {"JISHI_NO_OLD_JIT": "1"}),
    ):
        r = _跑(args, tmp_path, _env(extra))
        if args == ["--json-errors", "err.jsh"] and not extra:
            基准j = r
        else:
            assert r == 基准j, f"开关矩阵 JSON 错误不一致：{extra}\n{r}\n{基准j}"


@有后端
def test_前端模块直接装载与字节码路径一致(tmp_path: Path):
    源 = (
        "函数 算(n)：\n"
        "    令 和 = 0\n"
        "    遍历 i 在 范围(n)：\n"
        "        和 = 和 + i % 7\n"
        "    返回 和\n"
        "类 盒：\n"
        "    函数 初始化(自己, v)：\n"
        "        自己.v = v\n"
        "    函数 取(自己)：\n"
        "        返回 自己.v\n"
        '令 d = {"a": 1, "b": 2}\n'
        '令 l = ["甲", "乙", 3]\n'
        '打印(算(300), 盒(7).取(), d.获取("b"), l[1], 长度("一二三"))\n'
    )
    p = tmp_path / "直装.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    正常 = _跑(["--不用jit", p.name], tmp_path)
    assert 正常[0] == 0, 正常
    rc, jbc, err = _跑([p.name, "--dump-bytecode", "--二进制"], tmp_path)
    assert rc == 0 and jbc.startswith(b"JBC"), (rc, jbc[:8], err)
    (tmp_path / "直装.jbc").write_bytes(jbc)
    字节码 = _跑(["--load-bytecode", "直装.jbc"], tmp_path)
    assert 字节码 == 正常, (字节码, 正常)

    # 错误路径也一致（源码行 / 行列 / JSON 都来自同一套模块数据）
    e = tmp_path / "错.jsh"
    e.write_text('令 甲 = [1]\n打印(甲[5])\n', encoding="utf-8", newline="\n")
    rc, jbc2, _ = _跑([e.name, "--dump-bytecode", "--二进制"], tmp_path)
    assert rc == 0 and jbc2.startswith(b"JBC")
    (tmp_path / "错.jbc").write_bytes(jbc2)
    for flag in ([], ["--json-errors"]):
        a = _跑([*flag, "--不用jit", e.name], tmp_path)
        b = _跑([*flag, "--load-bytecode", "错.jbc"], tmp_path)
        assert a == b, (flag, a, b)


# ---------------------------------------------------------------------------
# 四、文档同步
# ---------------------------------------------------------------------------

def test_文档与D216路径图同步():
    d = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D216 · M359" in d, "设计决策缺 D216"
    d216 = d.split("## D216 · M359", 1)[1]
    for 词 in ("旧 JIT", "保留", "Tier 1.5", "JISHI_NO_OLD_JIT", "test_m359_unify.py", "3.0"):
        assert 词 in d216, f"D216 缺：{词}"
    p = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M359 已交付" in p or "M359 ✅" in p, "路径图未标记 M359 交付"
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "M359 落地" in a and "JISHI_NO_OLD_JIT" in a and "哪条路径在跑" in a
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M359" in 未发布 and "test_m359_unify.py" in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D216" in r and "M359" in r
    g = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M359" in g


# ---------------------------------------------------------------------------
# 五、性能：19 场景固定规模 ≥3.0× 且无单项退步
# ---------------------------------------------------------------------------

@有后端
@pytest.mark.计时
def test_性能_19场景几何3点0且无单项退步(tmp_path: Path):
    import bench_vs_python as BV
    基 = json.loads((ROOT / "bench" / "arch_baseline.json").read_text(encoding="utf-8"))
    cp = 基["运行"]["vs_cpython"]
    倍们 = []
    低们 = []
    for 项 in cp["场景"]:
        名 = 项["名字"]
        次 = int(项["重复"])
        脚本 = tmp_path / f"场景_{名}.jsh"
        脚本.write_text(BV.场景[名][0] * 次, encoding="utf-8", newline="\n")
        dt = None
        for _ in range(2):
            t0 = time.perf_counter()
            rc, out, err = _跑([脚本.name], tmp_path, timeout=180)
            t1 = (time.perf_counter() - t0) * 1000.0
            assert rc == 0, (名, err[:200])
            dt = t1 if dt is None else min(dt, t1)
        倍 = float(项["cpython_ms"]) / dt
        倍们.append(倍)
        if 倍 < float(项["倍数"]):
            低们.append((名, round(倍, 2), 项["倍数"]))
    几何 = 1.0
    for x in 倍们:
        几何 *= x
    几何 **= 1.0 / len(倍们)
    print(f"19 场景固定规模几何 {几何:.2f}×（M349 基线 {cp['几何']}×；M359 闸门 3.0×）")
    assert 几何 >= 3.0, f"19 场景几何未达 3.0× 闸门：{几何:.2f}×"
    assert not 低们, f"有单项低于 M349 基线（退步）：{低们}"
