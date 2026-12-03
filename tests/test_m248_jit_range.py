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
