# -*- coding: utf-8 -*-
"""M358 · 内联、调用帧与 OSR。

判据照路径图 §27.3 与 `docs/执行架构.md` §5：
- 热小函数内联：旧 loop JIT 现在支持「一条 `返回 表达式` + 局部变量」的小函数
  原地内联（含全局/跨模块同名查表口径），函数被换掉时单态守卫回退解释器；
- OSR：长循环在解释器跑过阈值后从回边切入机器码（进入/退出/`中断`/`继续`），
  输出、局部变量状态与 `--不用jit` 逐字节相同；去优化回滚后解释器重跑不重放副作用；
- 调用帧与调用约定：参数/返回值直传（方法默认参数、实参直绑帧、内建方法/内建函数
  快路径、比较+跳融合）语义与解释器逐字节相同；函数级 JIT 按代码号缓存已编函数，
  支持布尔返回值、布尔短路分支与递归谓词；
- 递归/异常/栈深度：递归深度上限（1000）报错同文案；嵌套调用异常、`--json-errors`、
  调用链渲染与解释器逐字节相同；
- 性能（计时节）：内联函数调用循环 JIT 相对解释器有明确加速；自举前端整编如实打印
  实测（路径图 ≤4.0s 闸门未达时在 D215 记录差距，不伪造/不弱化断言）；
- 文档 / D215 / 路径图 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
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

_清 = ("JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2", "JISHI_TIER2_THRESHOLD",
       "JISHI_FORCE_DEOPT", "JISHI_JIT", "JISHI_NO_GUI", "JISHI_NO_AOT", "JISHI_IR",
       "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN", "JISHI_PKG_ROOTS")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in _清:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 120):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写并跑(源: str, tmp: Path, 名: str = "s.jsh", extra: dict | None = None,
            args: list[str] | None = None):
    p = tmp / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return _跑([*(args or []), p.name], tmp, _env(extra))


def _差分(源: str, tmp: Path, 名: str = "s.jsh", 期望: str | None = None,
          args: list[str] | None = None):
    """默认（JIT/内联/OSR）vs `--不用jit` 三流逐字节同；可选钉死输出。"""
    a = _写并跑(源, tmp, 名, args=args)
    b = _跑(["--不用jit", *(args or []), 名], tmp, _env())
    assert a == b, (
        f"{名} 默认与解释器不一致：\n  默认 {a[0]} {a[1][:300]!r} {a[2][:300]!r}\n"
        f" 解释 {b[0]} {b[1][:300]!r} {b[2][:300]!r}"
    )
    if 期望 is not None:
        assert a[1].decode("utf-8", "replace").strip() == 期望.strip(), (
            f"{名} 输出不符：{a[1]!r}"
        )
    return a


def _调试(源: str, tmp: Path, 名: str = "d.jsh"):
    r = _写并跑(源, tmp, 名, extra={"JISHI_JIT": "调试"})
    lines = [l for l in r[2].decode("utf-8", "replace").splitlines() if l.startswith("[jit")]
    return r, lines


# ---------------------------------------------------------------------------
# 一、内联：局部变量 / 多语句 / 守卫
# ---------------------------------------------------------------------------

@有后端
def test_内联_多语句与局部变量(tmp_path: Path):
    源 = (
        "函数 折算(x)：\n"
        "    令 a = x + 1\n"
        "    令 b = a * 2\n"
        "    返回 b - 3\n"
        "令 和 = 0\n"
        "令 i = 0\n"
        "当 i < 5000：\n"
        "    和 = 和 + 折算(i)\n"
        "    i = i + 1\n"
        "打印(和)\n"
    )
    r = _差分(源, tmp_path, "in1.jsh", 期望="24990000")
    assert r[0] == 0
    _, lines = _调试(源, tmp_path, "in2.jsh")
    assert any("内联 `折算`" in l for l in lines), "\n".join(lines[:20])
    assert any("编好了" in l and "代码" in l for l in lines), "\n".join(lines[:20])


@有后端
def test_内联_守卫函数替换后回退(tmp_path: Path):
    源 = (
        "函数 折算(x)：\n"
        "    令 a = x + 1\n"
        "    令 b = a * 2\n"
        "    返回 b - 3\n"
        "函数 另一(x)：\n"
        "    返回 x + 100\n"
        "函数 跑(n)：\n"
        "    令 s = 0\n"
        "    令 i = 0\n"
        "    当 i < n：\n"
        "        s = s + 折算(i)\n"
        "        i = i + 1\n"
        "    返回 s\n"
        "打印(跑(400))\n"
        "折算 = 另一\n"
        "打印(跑(400))\n"
    )
    r = _差分(源, tmp_path, "g1.jsh")
    assert r[1].decode().split() == ["159200", "119800"], r
    _, lines = _调试(源, tmp_path, "g2.jsh")
    assert any("内联 `折算`" in l for l in lines), "\n".join(lines[:20])
    assert any("内联点的函数被换掉了" in l for l in lines), "\n".join(lines[-20:])


# ---------------------------------------------------------------------------
# 二、OSR：长循环中途进入 / 退出 / 去优化
# ---------------------------------------------------------------------------

@有后端
def test_OSR_长循环中途进入与中断继续(tmp_path: Path):
    源 = (
        "函数 跑(n)：\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < n：\n"
        "        如果 i == 7：\n"
        "            i = i + 1\n"
        "            继续\n"
        "        如果 i >= n - 3：\n"
        "            中断\n"
        "        和 = 和 + i\n"
        "        i = i + 1\n"
        "    返回 i * 100000 + 和 * 10\n"
        "打印(跑(3000))\n"
        "打印(跑(10))\n"
    )
    r = _差分(源, tmp_path, "osr1.jsh", 期望="344594990\n800210")
    assert r[0] == 0
    _, lines = _调试(源, tmp_path, "osr2.jsh")
    assert any(l.startswith("[jit] 代码") and "编好了" in l for l in lines), "\n".join(lines[:20])


@有后端
def test_OSR_去优化错误与调用链同字(tmp_path: Path):
    源 = (
        "函数 内(n)：\n"
        "    令 列 = []\n"
        "    令 k = 0\n"
        "    当 k < 100：\n"
        "        列.追加(k)\n"
        "        k = k + 1\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < n：\n"
        "        和 = 和 + 列[i]\n"
        "        i = i + 1\n"
        "    返回 和\n"
        "函数 外(n)：\n"
        "    返回 内(n)\n"
        "打印(外(105))\n"
    )
    # 解释器与 JIT 的错误行/列、调用链、退出码逐字节相同
    a = _写并跑(源, tmp_path, "osr3.jsh")
    b = _跑(["--不用jit", "osr3.jsh"], tmp_path, _env())
    c = _写并跑(源, tmp_path, "osr4.jsh", args=["--json-errors"])
    d = _跑(["--不用jit", "--json-errors", "osr4.jsh"], tmp_path, _env())
    assert a == b, (a, b)
    assert c == d, (c, d)
    assert a[0] != 0 and "索引越界" in a[2].decode("utf-8", "replace"), a
    文案 = a[2].decode("utf-8", "replace")
    assert "外 ← 第 15 行" in 文案 and "内 ← 第 14 行" in 文案, 文案


# ---------------------------------------------------------------------------
# 三、递归、布尔短路分支与栈深边界
# ---------------------------------------------------------------------------

@有后端
def test_布尔递归函数JIT与短路分组(tmp_path: Path):
    源 = (
        "函数 是偶(n)：\n"
        "    如果 n == 0：\n"
        "        返回 真\n"
        "    返回 非 是偶(n - 1)\n"
        "函数 判(x)：\n"
        "    返回 (x > 10 与 x < 20) 或 x == 5\n"
        "函数 判2(x)：\n"
        "    返回 (x >= 13312 与 x <= 19903) 或 (x >= 19968 与 x <= 40959) 或 (x >= 63744 与 x <= 64255)\n"
        "令 i = 0\n"
        "令 计 = 0\n"
        "当 i < 400：\n"
        "    如果 判(i)：\n"
        "        计 = 计 + 1\n"
        "    如果 判2(i)：\n"
        "        计 = 计 + 10\n"
        "    i = i + 1\n"
        "打印(是偶(300), 是偶(301), 计, 类型(是偶(1)))\n"
    )
    r = _差分(源, tmp_path, "rec1.jsh", 期望="真 假 10 布尔")
    assert r[0] == 0
    _, lines = _调试(源, tmp_path, "rec2.jsh")
    assert any("是偶 编好了" in l for l in lines), "\n".join(lines[:30])
    assert any("判 编好了" in l for l in lines), "\n".join(lines[:30])
    assert any("判2 编好了" in l for l in lines), "\n".join(lines[:30])


@有后端
def test_递归深度边界报错同字(tmp_path: Path):
    源 = (
        "函数 是偶(n)：\n"
        "    如果 n == 0：\n"
        "        返回 真\n"
        "    返回 非 是偶(n - 1)\n"
        "函数 深(n)：\n"
        "    如果 n == 0：\n"
        "        返回 0\n"
        "    返回 1 + 深(n - 1)\n"
        "打印(是偶(900), 是偶(901))\n"
        "打印(深(900))\n"
        "打印(是偶(1100))\n"
    )
    a = _写并跑(源, tmp_path, "dep1.jsh")
    b = _跑(["--不用jit", "dep1.jsh"], tmp_path, _env())
    assert a == b, (
        f"递归深度边界不一致：\n 默认 {a[0]} {a[1][:200]!r} {a[2][:400]!r}\n"
        f" 解释 {b[0]} {b[1][:200]!r} {b[2][:400]!r}"
    )
    err = a[2].decode("utf-8", "replace")
    assert "递归层数太深了" in err, err


# ---------------------------------------------------------------------------
# 四、调用帧 / 默认参数 / 内建方法快路径
# ---------------------------------------------------------------------------

@有后端
def test_方法默认参数与实参直绑帧(tmp_path: Path):
    源 = (
        "类 盒：\n"
        "    函数 初始化(自己, v)：\n"
        "        自己.v = v\n"
        "    函数 加(自己, a, b = 1)：\n"
        "        返回 自己.v + a + b\n"
        "    函数 看(自己, 偏 = 0)：\n"
        "        返回 自己.v + 偏\n"
        "令 x = 盒(10)\n"
        "令 和 = 0\n"
        "令 i = 0\n"
        "当 i < 400：\n"
        "    和 = 和 + x.加(i) + x.看() + x.看(5) + x.加(i, 2)\n"
        "    i = i + 1\n"
        "打印(和, x.加(5, 2), x.看())\n"
    )
    r = _差分(源, tmp_path, "m1.jsh")
    assert r[0] == 0
    assert r[1].decode().strip() == "178800 17 10"


@有后端
def test_内建方法快路径语义与边界(tmp_path: Path):
    源 = (
        "打印(\"abc\".包含(\"b\"), \"abc\".包含(\"z\"), \"abc\".包含(123))\n"
        "打印(\"abc\".开头是(\"a\"), \"abc\".结尾是(\"c\"), \"abc\".查找(\"b\"), \"abc\".查找(\"z\"))\n"
        "令 d = {\"a\": 1, \"b\": 2}\n"
        "打印(d.获取(\"a\"), d.获取(\"z\", 9), d.获取(\"z\"), d.包含(\"b\"), d.包含(\"z\"))\n"
        "令 l = [1, 2, 3]\n"
        "打印(l.包含(2), l.包含(9))\n"
        "令 s = {1, 2}\n"
        "打印(s.包含(1), s.包含(9))\n"
        "令 错 = []\n"
        "尝试：\n"
        "    \"abc\".查找(123)\n"
        "捕获 类型错误 为 e：\n"
        "    错.追加(\"类型\")\n"
        "尝试：\n"
        "    \"abc\".包含()\n"
        "捕获 类型错误 为 e：\n"
        "    错.追加(\"个数\")\n"
        "打印(错)\n"
    )
    r = _差分(源, tmp_path, "bm1.jsh")
    assert r[0] == 0
    行 = r[1].decode().splitlines()
    assert 行[0] == "真 假 假"
    assert 行[1] == "真 真 1 -1"
    assert 行[2] == "1 9 空 真 假"
    assert 行[-1] == "['类型', '个数']"


# ---------------------------------------------------------------------------
# 五、嵌套调用异常 / 调用链 / --json-errors 逐字节同
# ---------------------------------------------------------------------------

@有后端
def test_嵌套调用异常与JSON错误同字(tmp_path: Path):
    源 = (
        "函数 内层(n)：\n"
        "    如果 n < 0：\n"
        "        抛出 值错误(\"负数\")\n"
        "    返回 n\n"
        "函数 中层(n)：\n"
        "    返回 内层(n) + 1\n"
        "函数 外层(n)：\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < n：\n"
        "        和 = 和 + 中层(i)\n"
        "        i = i + 1\n"
        "    返回 和\n"
        "打印(外层(200))\n"
        "打印(中层(-1))\n"
    )
    a = _写并跑(源, tmp_path, "ex1.jsh")
    b = _跑(["--不用jit", "ex1.jsh"], tmp_path, _env())
    c = _写并跑(源, tmp_path, "ex2.jsh", args=["--json-errors"])
    d = _跑(["--不用jit", "--json-errors", "ex2.jsh"], tmp_path, _env())
    assert a == b, (a, b)
    assert c == d, (c, d)
    assert a[0] != 0 and "负数" in a[2].decode("utf-8", "replace"), a


# ---------------------------------------------------------------------------
# 六、文档同步
# ---------------------------------------------------------------------------

def test_文档与D215路径图同步():
    d = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D215 · M358" in d, "设计决策缺 D215"
    for 词 in ("内联", "OSR", "test_m358_inline_osr.py", "D215"):
        assert 词 in d.split("## D215 · M358", 1)[1], f"D215 缺：{词}"
    p = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M358 已交付" in p or "M358 ✅" in p, "路径图未标记 M358 交付"
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "M358" in c and "内联" in c and "OSR" in c
    g = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M358" in g
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "M358" in a


# ---------------------------------------------------------------------------
# 七、性能（计时节；不弱化断言，如实打印自举差距）
# ---------------------------------------------------------------------------

@有后端
@pytest.mark.计时
def test_性能_内联循环加速与自举登记(tmp_path: Path):
    源 = (
        "函数 折算(x)：\n"
        "    令 a = x + 1\n"
        "    令 b = a * 2\n"
        "    返回 b - 3\n"
        "令 和 = 0\n"
        "令 i = 0\n"
        # M361：30000 次的计算量（约 10ms）被 26ms 进程启动吃掉，比值在 1.3 线上抖
        # （复跑抓到 1.296× 噪声）；放大到 300000 次让比值测到循环本身，阈值不变。
        "当 i < 300000：\n"
        "    和 = 和 + 折算(i)\n"
        "    i = i + 1\n"
        "打印(和)\n"
    )
    p = tmp_path / "perf_inline.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")

    ts_j, ts_i = [], []
    for _ in range(3):
        t0 = time.perf_counter()
        rc, o1, e1 = _跑([p.name], tmp_path, _env(), timeout=60)
        ts_j.append(time.perf_counter() - t0)
        assert rc == 0, e1[:200]
        t0 = time.perf_counter()
        rc, o2, e2 = _跑(["--不用jit", p.name], tmp_path, _env(), timeout=60)
        ts_i.append(time.perf_counter() - t0)
        assert rc == 0, e2[:200]
        assert o1 == o2
    倍 = min(ts_i) / min(ts_j)
    print(f"内联循环：解 {min(ts_i):.3f}s / JIT {min(ts_j):.3f}s = {倍:.2f}×")
    assert 倍 >= 1.3, f"内联循环 JIT 相对解释器仅 {倍:.2f}×"

    # 自举前端整编（一次，如实登记；路径图 ≤4.0s 闸门若未达在 D215 记差距）
    from bench_frontend import build_source

    源文, 行数 = build_source(20789)
    d = tmp_path / "sh"
    d.mkdir()
    (d / "bench.jsh").write_text(源文, encoding="utf-8", newline="\n")
    环境 = _env({"JISHI_PKG_ROOTS": str(ROOT / "examples" / "packages")})
    t0 = time.perf_counter()
    rc, out, err = _跑([str(ROOT / "selfhost" / "编译.jsh"), "bench.jsh"], d, 环境, timeout=120)
    dt = time.perf_counter() - t0
    assert rc == 0, err[:300]
    assert b'"bytecode":{' in out and len(out) > 100000
    print(f"自举前端整编 {行数} 行：{dt:.2f}s（路径图 M358 闸门 ≤4.0s；如实登记）")
    assert dt <= 12.0, f"自举整编异常变慢：{dt:.2f}s"
