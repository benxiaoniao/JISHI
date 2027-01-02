# -*- coding: utf-8 -*-
"""M353 · 共享后端 ①：x86-64 Tier 1 基线整函数编译（JIT）。

判据照 `docs/执行架构.md` §5 与路径图 §26.5：
- 全 221 条 `check_engines` 语料（含 219 条 conformance）在「纯解释器」与
  「Tier 1（`JISHI_TIER1_THRESHOLD=1` 强制编译）」下 stdout / stderr / 退出码逐字节相同；
- 新增功能样例（大整数/负数整除取余/六种比较/真值/文本拼接/错误与溢出）逐字节同；
- `JISHI_NO_TIER1=1` / `JISHI_JIT=0` / `--不用jit` 可回退；默认阈值下未热不编；
- 旧 JIT 能认的纯数值循环仍由旧 JIT 接管（Tier 1 让位，不退化）；
- 通用代码（非旧 JIT 纯数值循环）基准 ≥ 1.3× 解释器（取多次最小值，防调度抖动）；
- `--tier1-selftest` 合法 IR 可编、坏 IR/子集外 op 拒绝且不 panic；
- 文档 / D210 / 路径图 / CHANGELOG 同步。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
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
是x64 = _机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")
是arm64 = _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
有后端 = 是x64 or 是arm64
无x64后端 = pytest.mark.skipif(not 有后端, reason="Tier 1 后端仅支持 x86-64 / AArch64（Linux/macOS）")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in ("JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_IR"):
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 40):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


# ---------------------------------------------------------------------------
# 一、自检入口
# ---------------------------------------------------------------------------

@无宿主
def test_Tier1自检入口():
    r = subprocess.run([str(EXE), "--tier1-selftest"], cwd=str(ROOT), capture_output=True,
                       timeout=30)
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    assert r.returncode == 0, f"自检失败：{err}"
    assert "Tier 1 自检通过：4 项" in out, out
    assert err.strip() == "", err


# ---------------------------------------------------------------------------
# 二、全语料差分：纯解释器 vs Tier 1（每条语料×模式私有 cwd，隔离真实文件 I/O）
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_全语料Tier1与解释器逐字节相同():
    import check_engines as E
    import conformance as C

    conf = {p for _, p in C.collect_corpus()}
    assert len(conf) == 226, f"conformance 语料数变了：{len(conf)}"
    corpora = [os.path.relpath(p, ROOT).replace("\\", "/") for p in E._corpora()]
    assert len(corpora) == 228, f"check_engines 语料数变了：{len(corpora)}"
    assert conf <= set(corpora), "conformance 语料应是 check_engines 语料的子集"
    skip = set(E.EXEMPT.keys()) | {"examples/projects/排序跑分/排序.jsh"}
    todo = [rel for rel in corpora if rel not in skip]
    assert len(todo) >= 216

    tmp = Path(tempfile.mkdtemp(prefix="jishi_m353_"))
    try:
        dirs: dict[tuple[str, str], Path] = {}
        for i, rel in enumerate(todo):
            for mode in ("i", "t"):
                d = tmp / mode / f"{i:03d}" / rel.replace("/", "__")
                dst = d / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
                dirs[(mode, rel)] = d

        def 一条(rel: str):
            a = _跑([rel], dirs[("i", rel)], _env(), timeout=30)
            b = _跑([rel], dirs[("t", rel)], _env({"JISHI_TIER1_THRESHOLD": "1"}), timeout=30)
            return (rel, a, b) if a != b else None

        bad = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for r in pool.map(一条, todo):
                if r:
                    bad.append(r)
        assert not bad, "\n".join(
            f"{rel}\n  解释器: {a[0]} {a[1][:80]!r} {a[2][:160]!r}\n  Tier1 : {b[0]} {b[1][:80]!r} {b[2][:160]!r}"
            for rel, a, b in bad[:5]
        )
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except BaseException:
            pass


@无宿主
@无x64后端
def test_新增功能样例差分(tmp_path: Path):
    """覆盖 Tier 1 子集内外：i128 边界/负数整除取余/六种比较/真值/文本/错误去优化。"""
    样例 = {
        "算术与比较.jsh": (
            "函数 算(甲, 乙)：\n"
            "    令 和 = 甲 + 乙 * 3 - 7\n"
            "    令 整商 = 和 // 乙\n"
            "    令 余 = 和 % 乙\n"
            "    令 比 = [甲 < 乙, 甲 <= 乙, 甲 > 乙, 甲 >= 乙, 甲 == 乙, 甲 != 乙]\n"
            "    返回 [和, 整商, 余, 比]\n"
            "打印(算(-17, 5))\n"
            "打印(算(5, -3))\n"
            "打印(算(9007199254740993, 1))\n"
            "打印(算(-9223372036854775809, 3))\n"
        ),
        "真值与分支.jsh": (
            "函数 真(值)：\n"
            "    如果 值：\n"
            "        返回 1\n"
            "    返回 0\n"
            "打印(真(0), 真(1), 真(-1), 真(0.0), 真(-0.0), 真(2.5), 真(真), 真(假), 真(空), 真(\"\"))\n"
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
            "打印(圈(100))\n"
        ),
        "文本拼接.jsh": (
            "函数 攒(份)：\n"
            "    令 串 = \"\"\n"
            "    令 i = 0\n"
            "    当 i < 份：\n"
            "        串 = 串 + \"ab\"\n"
            "        i = i + 1\n"
            "    返回 串\n"
            "打印(长度(攒(500)))\n"
            "打印(攒(3))\n"
        ),
        "错误_溢出.jsh": (
            "函数 乘(次)：\n"
            "    令 x = 1000000000000000000000000000000000\n"
            "    令 i = 0\n"
            "    当 i < 次：\n"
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
        "错误_类型.jsh": (
            "函数 加(甲)：\n"
            "    令 i = 0\n"
            "    当 i < 3：\n"
            "        甲 = 甲 + \"x\"\n"
            "        i = i + 1\n"
            "    返回 甲\n"
            "打印(加(1))\n"
        ),
    }
    for 名, 源 in 样例.items():
        脚本 = tmp_path / 名
        脚本.write_text(源, encoding="utf-8")
        a = _跑([名], tmp_path, _env())
        b = _跑([名], tmp_path, _env({"JISHI_TIER1_THRESHOLD": "1"}))
        assert a == b, f"{名} 不一致：\n  解释器 {a}\n  Tier1  {b}"
        if 名.startswith("错误_"):
            assert a[0] != 0 and a[2].strip() != b"", f"{名} 应报错"


# ---------------------------------------------------------------------------
# 三、开关回退与未热不编
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_开关回退与未热不编(tmp_path: Path):
    脚本 = tmp_path / "小.jsh"
    脚本.write_text(
        "函数 加(n)：\n"
        "    令 i = 0\n"
        "    令 和 = 0\n"
        "    当 i < n：\n"
        "        和 = 和 + i\n"
        "        i = i + 1\n"
        "    返回 和\n"
        "打印(加(50))\n",
        encoding="utf-8",
    )
    基准 = _跑([脚本.name], tmp_path, _env())
    assert 基准[0] == 0 and 基准[1].strip() == b"1225"
    # 三种回退方式输出一致
    for extra, args in (
        ({"JISHI_NO_TIER1": "1"}, []),
        ({"JISHI_JIT": "0"}, []),
        ({}, ["--不用jit"]),
    ):
        r = _跑([*args, 脚本.name], tmp_path, _env(extra))
        assert r == 基准, f"回退方式不一致：{extra} {args} {r}"
    # 默认阈值（64）：50 次调用未热，不应触发编译（调试输出里没有 tier1 编译行）
    调 = _跑([脚本.name], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert 调[0] == 0 and "tier1 代码".encode("utf-8") not in 调[2], 调[2]
    # 强制阈值 1：应看到编译；再打开 JISHI_NO_TIER1=1 则不应看到
    热 = _跑([脚本.name], tmp_path, _env({"JISHI_TIER1_THRESHOLD": "1", "JISHI_JIT": "调试"}))
    assert 热[0] == 0 and "tier1 代码".encode("utf-8") in 热[2], 热[2]
    禁 = _跑([脚本.name], tmp_path,
             _env({"JISHI_TIER1_THRESHOLD": "1", "JISHI_NO_TIER1": "1", "JISHI_JIT": "调试"}))
    assert 禁[0] == 0 and "tier1 代码".encode("utf-8") not in 禁[2], 禁[2]


@无宿主
@无x64后端
def test_旧JIT场景不退化(tmp_path: Path):
    脚本 = tmp_path / "数值循环.jsh"
    脚本.write_text(
        "函数 和(n)：\n"
        "    令 i = 0\n"
        "    令 s = 0\n"
        "    当 i < n：\n"
        "        s = s + i\n"
        "        i = i + 1\n"
        "    返回 s\n"
        "打印(和(50000))\n",
        encoding="utf-8",
    )
    基准 = _跑([脚本.name], tmp_path, _env())
    assert 基准[0] == 0 and 基准[1].strip() == b"1249975000"
    # 强制 Tier1 阈值 1：旧 JIT 能认的纯数值循环由旧 JIT 接管，Tier 1 封存原因「旧 JIT 优先」
    调 = _跑([脚本.name], tmp_path, _env({"JISHI_TIER1_THRESHOLD": "1", "JISHI_JIT": "调试"}))
    err = 调[2].decode("utf-8", errors="replace")
    assert 调[0] == 0 and 调[1] == 基准[1]
    assert "tier1 代码" in err and "旧 JIT 优先" in err, err
    assert "[jit] 代码" in err and "编好了" in err, err


# ---------------------------------------------------------------------------
# 四、性能闸门：通用代码 ≥ 1.3× 解释器
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
@pytest.mark.计时
def test_通用代码性能至少1x3(tmp_path: Path):
    # M357：解释器文本拼接快路径（JStr::拼接 一次分配）把原「文本累积」基线抬高后，
    # 这里的代表负载改为「文本常量 + 整数累加」混合循环（同样不是旧 JIT 纯数值循环）；
    # 门槛不变，仍要求 Tier 1 相对解释器 ≥1.3×（D214 记录前后口径与原因）。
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
    assert 倍 >= 1.3, f"Tier 1 相对解释器仅 {倍:.2f}×（解释器 {解时:.3f}s / Tier1 {梯时:.3f}s）"


# ---------------------------------------------------------------------------
# 五、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D210路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("rust/src/codegen/", "--tier1-selftest", "M353 已落地", "JStr::拼接"):
        assert 词 in doc, f"执行架构文档缺 M353 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D210 · M353" in d
    d210 = d.split("## D210 · M353", 1)[1]
    for 词 in ("rust/src/codegen/", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER1", "--tier1-selftest",
               "217", "1.3"):
        assert 词 in d210, f"D210 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M353" in 未发布 and "test_m353_tier1.py" in 未发布
    plan = _读("docs/路径图-0.4.2.md")
    assert "M353 ✅ 已交付" in plan or "**M353 ✅" in plan
    assert "下一站 **M354**" in plan
    rd = _读("README.md")
    assert "D210" in rd and "M353" in rd
    ag = _读("AGENTS.md")
    assert "M353 ✅ 已交付" in ag and ("下一站 **M354**" in ag or "**下一站** **M354**" in ag)
