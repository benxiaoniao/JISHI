# -*- coding: utf-8 -*-
"""M248 · 函数级 JIT 的指令上限 200 → 800。

📌 **这一站的实测结论**（`build/t_bench.jsh`：100 条 `s = s + i*2` 的直线函数，
外层循环调 20 万次）：

| 门槛 | 决策 | 耗时 |
|---|---|---|
| 200 | 「函数太长」编不了 | 1675 ms |
| 800 | 「编好了」 | **97 ms（15.8 倍）** |

⇒ 200 条只装得下很短的函数，而真实业务函数常在 300~600 条。
放宽**不增加后端风险**：它只是「多试一些函数」，试不过的照样退回解释器。

⚠️ 判据要 `JISHI_JIT=调试` 看决策、还要量墙上时间 ⇒ 都进**串行节**。
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / "jishi-rs.exe"

无后端 = not RUST.is_file() or not sys.platform.startswith(("win", "linux", "darwin"))


def _写(语句数: int) -> Path:
    """生成一个「直线型」长函数并循环调用它（JIT 只认整数四则 + 返回）。"""
    行 = ["函数 长函数(n)：", "    令 s = 0"]
    for i in range(语句数):
        行.append(f"    s = s + {i} * 2")
    行 += ["    返回 s", "令 t = 0", "遍历 k 在 范围(20000)：",
           "    t = t + 长函数(k)", "打印(t)"]
    目 = Path(tempfile.gettempdir()) / f"t248_{os.getpid()}.jsh"
    目.write_text("\n".join(行) + "\n", encoding="utf-8", newline="\n")
    return 目


def _跑(目: Path, jit: "str | None") -> tuple[str, float]:
    环境 = {k: v for k, v in os.environ.items() if k != "JISHI_JIT"}
    if jit is not None:
        环境["JISHI_JIT"] = jit
    t0 = time.perf_counter()
    r = subprocess.run([str(RUST), str(目)], capture_output=True, text=True,
                       encoding="utf-8", timeout=300, env=环境)
    return (r.stdout + r.stderr), time.perf_counter() - t0


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端（只有 x86-64 / aarch64）")
def test_长函数现在编得了():
    """100 条语句 ≈ 400+ 指令 —— 旧门槛（200）编不了，新门槛（800）编得了。

    ⚠️ 断言的是**决策文本**（`[jit-func] … 编好了`），不是耗时 ——
    决策是确定性的，耗时不是。
    """
    目 = _写(100)
    try:
        出, _ = _跑(目, "调试")
    finally:
        目.unlink(missing_ok=True)
    assert "长函数 编好了" in 出, f"没编：{出[:600]}"


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端")
def test_超长函数还是编不了():
    """门槛放宽了但**不是无限**：>800 条照样退回解释器（这是安全边界）。"""
    目 = _写(300)                      # 300 条语句 ≈ 1200+ 指令
    try:
        出, _ = _跑(目, "调试")
    finally:
        目.unlink(missing_ok=True)
    assert "函数太长" in 出, f"该被拒却编了：{出[:400]}"


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端")
@pytest.mark.计时
def test_长函数明显更快():
    """墙上的收益：同一个程序，关 JIT 与开 JIT 的比较。

    ⚠️ 断言**比值**（< 0.5），不断言绝对毫秒 —— 共享 runner 的负载能把
    同一份代码抬到 2~3 倍（AGENTS.md 的教训）。实测约 0.06。
    """
    目 = _写(100)
    try:
        关出, 关时 = _跑(目, "0")
        开出, 开时 = _跑(目, None)
    finally:
        目.unlink(missing_ok=True)
    assert 关出.strip() == 开出.strip(), "开关 JIT 结果不同了（语义变了）"
    assert 开时 < 关时 * 0.5, (
        f"JIT 没起作用：关 {关时*1000:.0f} ms / 开 {开时*1000:.0f} ms")


# ---------------------------------------------------------------------------
# M248 后半：形参 3 → 8（参数走「数组指针」）
# ---------------------------------------------------------------------------

def _写多参(形参数: int, 语句数: int = 3) -> Path:
    """生成一个 `形参数` 个整数形参的函数，外层循环调用它。"""
    名们 = "abcdefgh"[:形参数]
    形参表 = ", ".join(名们)          # ⚠️ 先算出来：f-string 里嵌 join 的引号在 3.11 会报 SyntaxError
    加 = " + ".join(名们)
    实参表 = ", ".join(["k"] + ["2"] * (形参数 - 1))
    行 = ["函数 多参(" + 形参表 + ")：", "    令 s = 0"]
    for _ in range(语句数):
        行.append("    s = s + " + 加)
    行 += ["    返回 s", "令 t = 0", "遍历 k 在 范围(30000)：",
           "    t = t + 多参(" + 实参表 + ")", "打印(t)"]
    目 = Path(tempfile.gettempdir()) / f"t248p{形参数}_{os.getpid()}.jsh"
    目.write_text("\n".join(行) + "\n", encoding="utf-8", newline="\n")
    return 目


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端")
def test_五个形参不再受_ABI_寄存器个数限制():
    """**这一站的核心**：原来最多 3 个形参，卡的是「第 4 个参数寄存器给了旗指针」。

    M248 把参数改成「数组指针 + 旗」两个之后，ABI 的寄存器个数不再是瓶颈。
    5 个形参现在能编（`[jit-func] … 编好了`）。
    """
    目 = _写多参(5)
    try:
        出, _ = _跑(目, "调试")
    finally:
        目.unlink(missing_ok=True)
    assert "多参 编好了" in 出, f"5 形参没编上：{出[:500]}"


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端")
def test_多形参的结果与解释器一致():
    """编上之后**值必须对** —— 这是「参数搬对了」的唯一证据。

    ⚠️ 我第一版在序言里先用 `rdx` 搬形参、再用 `rdx` 存旗指针，
    旗当场丢失 ⇒ 数深度时解引用垃圾 ⇒ 访问冲突（0xC0000005）。
    这条判据能抓到那一类错。
    """
    目 = _写多参(5)
    try:
        关出, _ = _跑(目, "0")
        开出, _ = _跑(目, None)
    finally:
        目.unlink(missing_ok=True)
    assert 关出.strip() == 开出.strip(), (
        f"开关 JIT 结果不同：{关出.strip()!r} vs {开出.strip()!r}")


@pytest.mark.skipif(无后端, reason="没有 Rust JIT 后端")
def test_八个形参编上了_而且结果对():
    """**这一站的目标值**：8 个形参（路线图写的上限）。

    🔴 中间踩过一个坑：`STORE_FAST`/`LOAD_FAST` 里写死 `if k >= 8`
    （那是「跟寄存器个数对齐」的旧约束）—— 8 形参 + 1 个局部 = 槽 8，
    一进来就被拒。**槽在栈上，本来就与寄存器个数无关**，改成按实际槽数判断。
    """
    目 = _写多参(8)
    try:
        开出, _ = _跑(目, "调试")
        关出, _ = _跑(目, "0")
    finally:
        目.unlink(missing_ok=True)
    assert "多参 编好了" in 开出, f"8 形参没编上：{开出[:400]}"
    assert 关出.strip(), "关 JIT 时没有输出（崩了？）"
    # 调试输出在 stderr 里，stdout 只有结果 —— 比结果时把调试行滤掉
    开值 = [l for l in 开出.splitlines() if not l.startswith("[jit")]
    assert 开值 and 开值[-1] == 关出.strip(), (
        f"8 形参的结果与解释器不一致：{开值[-1] if 开值 else '(空)'} vs {关出.strip()}")
