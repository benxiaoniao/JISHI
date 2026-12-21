# -*- coding: utf-8 -*-
"""JIT 引用槽（M294 原型 → M323 二期 → M324 AArch64）的 A/B 基准。

    python tools/bench_jit_slots.py              # 每档 3 轮取最小
    python tools/bench_jit_slots.py --轮数 9
    python tools/bench_jit_slots.py --只看 下标
    python tools/bench_jit_slots.py --轮数 1 --闸门 15 --要求arm64   # M324 的 arm64 CI 闸门

## 它回答的问题

M294 的闸门是一句话：**下标 / 方法调用的净收益要 ≥15%，否则收手**。
所以这里的口径就是那条闸门 —— **同一台机器、同一个二进制、只差 `JISHI_JIT`
这一个环境变量**，逐个场景量「解释器 / JIT / 倍数 / 每次多少纳秒」。

## 🔴 用**斜率**，不扣启动（M294 改过一次）

第一版是「跑一轮、减掉进程启动开销」。**错的**：进程启动在本机是 25~120 ms
（抖动极大），而 JIT 那一轮的循环本身只要几十毫秒 —— 一减就成负数，
于是打印出 `519658466.7x`、`净收益 100.0%` 这种假数字（真被这个咬过）。

现在每个场景跑 **n 与 2n 两个规模**，取

    每次耗时 = (T(2n) − T(n)) / n

启动开销、解析开销、编译开销**全被差分抵掉**，剩下的就是每圈的边际成本。
代价是每种配置要跑两遍 —— 换来的是「这个数字真的能拿去写文档」。

⚠️ 与 `bench_jit.py` 同一条规矩：**每档多轮取最小**（单轮噪声 ±10%）。
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

#: 场景 = 名字 → `(模板, 循环次数)`。模板里 `{n}` 是循环次数。
场景 = {
    # ── 下标读：M294 的主目标 ──
    "下标累加": (
        """
函数 主(n, 数们)：
    令 i = 0
    令 s = 0
    当 i < n：
        s = s + 数们[i % 1000]
        i = i + 1
    返回 s
令 数们 = []
遍历 k 在 范围(1000)：
    数们.追加(k)
打印(主({n}, 数们))
""",
        3_000_000,
    ),
    # ── 追加：编译器把它编成 LIST_APPEND（不是方法调用，但同一类活）──
    "追加": (
        """
函数 主(n)：
    令 数们 = []
    令 i = 0
    当 i < n：
        数们.追加(i)
        i = i + 1
    返回 长度(数们)
打印(主({n}))
""",
        3_000_000,
    ),
    # ── 读 + 追加：真正的循环骨架（累加表）──
    "累加表": (
        """
函数 主(n, 源)：
    令 累 = [0]
    令 i = 0
    当 i < n：
        累.追加(源[i % 1000] + i)
        i = i + 1
    返回 长度(累)
令 源 = []
遍历 k 在 范围(1000)：
    源.追加(k)
打印(主({n}, 源))
""",
        800_000,
    ),
    # ── 回归对照：纯算术循环（本来就能编，不该变慢）──
    "纯算术": (
        """
函数 主(n)：
    令 i = 0
    令 s = 0
    当 i < n：
        s = s + i * 3
        i = i + 1
    返回 s
打印(主({n}))
""",
        20_000_000,
    ),
    # ── M323：下标写 `数们[i % 1000] = i` ──
    "下标写": (
        """
函数 主(n, 数们)：
    令 i = 0
    当 i < n：
        数们[i % 1000] = i
        i = i + 1
    返回 长度(数们)
令 数们 = []
遍历 k 在 范围(1000)：
    数们.追加(0)
打印(主({n}, 数们))
打印(数们[0], 数们[999])
""",
        3_000_000,
    ),
    # ── M323：内建 `长度(数们)` ──
    "长度": (
        """
函数 主(n, 数们)：
    令 i = 0
    令 s = 0
    当 i < n：
        s = s + 长度(数们)
        i = i + 1
    返回 s
令 数们 = [1, 2, 3, 4, 5]
打印(主({n}, 数们))
""",
        3_000_000,
    ),
    # ── M323：槽寄存器 4 → 7（6 个槽：两个参数 + 循环里的 4 个变量）──
    "多槽": (
        """
函数 主(n, 数们, 阈值)：
    令 i = 0
    令 s = 0
    令 t = 1
    当 i < n：
        s = s + 数们[i % 1000] + 阈值
        t = t + 1
        i = i + 1
    返回 s + t
令 数们 = []
遍历 k 在 范围(1000)：
    数们.追加(k)
打印(主({n}, 数们, 3))
""",
        3_000_000,
    ),
    # ── M323：真方法调用白名单 `数们.计数(1)` ──
    "方法计数": (
        """
函数 主(n, 数们)：
    令 i = 0
    令 s = 0
    当 i < n：
        s = s + 数们.计数(1)
        i = i + 1
    返回 s
令 数们 = [1, 2, 1, 3, 1]
打印(主({n}, 数们))
""",
        3_000_000,
    ),
}


def 跑一次(源码: str, 开: bool) -> tuple[float, str]:
    import hashlib
    import tempfile

    路径 = str(
        Path(tempfile.gettempdir())
        / f"jishi_bench_slots_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:10]}.jsh"
    )
    Path(路径).write_text(源码, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    # 每次都显式给：上一次跑留下的值不该影响这一档
    env["JISHI_JIT"] = "1" if 开 else "0"
    env["PYTHONIOENCODING"] = "utf-8"
    t0 = time.perf_counter()
    r = subprocess.run([str(EXE), 路径], capture_output=True, env=env, timeout=1800)
    耗 = time.perf_counter() - t0
    if r.returncode != 0:
        raise SystemExit(
            f"跑失败了（JIT={'开' if 开 else '关'}）：\n"
            f"{r.stderr.decode('utf-8', 'replace')[:1000]}"
        )
    return 耗, r.stdout.decode("utf-8", "replace").strip()


def _取小(源: str, 开: bool, 轮数: int) -> float:
    """同一份源码跑 `轮数` 次，取**最小**的墙上时间（秒）。"""
    return min(跑一次(源, 开)[0] for _ in range(轮数))


def main() -> int:
    ap = argparse.ArgumentParser(description="JIT 引用槽 A/B（M294 / M323 / M324）")
    ap.add_argument("--轮数", type=int, default=3, help="每档跑几轮，取最小（默认 3）")
    ap.add_argument("--只看", default=None, help="只跑名字里含这个串的场景")
    # **M324**：把「闸门」变成可执行的退出码 —— macOS CI（arm64）那一档靠它验
    # 「AArch64 后端与 x86-64 同口径过闸」；以前只打印 ✅/❌、退出码恒 0。
    ap.add_argument("--闸门", type=float, default=None,
                    help="所有场景净收益必须 ≥ 这个百分比，否则退出码 1（M324 arm64 CI 用 15）")
    ap.add_argument("--要求arm64", action="store_true",
                    help="要求本机是 arm64/aarch64（macos runner 哪天变回 x64 要立刻红，不能假装验过）")
    a = ap.parse_args()

    if a.要求arm64:
        import platform
        m = platform.machine().lower()
        if m not in ("arm64", "aarch64"):
            print(f"❌ 本机架构是 {m}，不是 arm64 —— M324 的 arm64 闸门在 x64 上不算数"
                  f"（换显式 arm64 runner/真机，别在发布说明里宣称「arm64 同速」）",
                  file=sys.stderr)
            return 1

    if not EXE.is_file():
        print(f"没有 {EXE}（先 cargo build --release）")
        return 1

    print(f"每档 {a.轮数} 轮取最小 · 只差 JISHI_JIT 这一个变量 · "
          f"每个场景量 n 与 2n 两档、按**斜率**算每次耗时（启动开销差分抵掉）\n")
    print(f"{'场景':<9}{'次数':>11}{'解释器':>10}{'JIT':>9}{'倍数':>8}{'每次 ns':>10}")
    print("-" * 59)
    结果 = []
    for 名, (模板, 规模) in 场景.items():
        if a.只看 and a.只看 not in 名:
            continue
        小 = 模板.format(n=规模)
        大 = 模板.format(n=规模 * 2)
        # 先对一次答案：两种模式必须逐字相同（快不等于对）
        出1 = 跑一次(小, False)[1]
        出2 = 跑一次(小, True)[1]
        if 出1 != 出2:
            raise SystemExit(f"「{名}」两种模式结果不同：{出1!r} vs {出2!r}")
        出 = {}
        for 开 in (False, True):
            t1 = _取小(小, 开, a.轮数)
            t2 = _取小(大, 开, a.轮数)
            # 🔴 **M324**：JIT 那一档的循环本身只有几十毫秒（`长度` 3M 圈 ~30ms），
            # 一次进程启动抖动就能让 2n 看起来比 n 还快 —— 重采样几轮取更小的
            # 那一侧（min 只会往下走，噪声会被抹平；共享 CI runner 上尤其要这样）。
            再试 = 0
            while t2 <= t1 and 再试 < 4:
                t1 = min(t1, _取小(小, 开, a.轮数))
                t2 = min(t2, _取小(大, 开, a.轮数))
                再试 += 1
            if t2 <= t1:
                raise SystemExit(
                    f"「{名}」JIT={'开' if 开 else '关'}：2n 那档没比 n 慢"
                    f"（{t2:.3f}s vs {t1:.3f}s）—— 规模太小或被别的负载盖住了，加大规模再跑"
                )
            出[开] = (t2 - t1) / 规模          # 每圈边际成本（秒）
        比 = 出[False] / 出[True]
        # 参照值：整轮时间（含启动），只用来让人对得上「为什么斜率比整轮小」
        整1 = _取小(小, False, 1)
        整2 = _取小(小, True, 1)
        结果.append((名, 比))
        print(f"{名:<9}{规模:>11,}{整1 * 1000:>9.0f}ms{整2 * 1000:>8.0f}ms"
              f"{比:>7.1f}x{出[True] * 1e9:>9.2f}")
    未过 = []
    if 结果:
        print("-" * 59)
        for 名, 比 in 结果:
            收益 = (1 - 1 / 比) * 100
            if 收益 < 15:
                未过.append((名, 收益))
            print(f"{名:<9}净收益 {收益:>6.1f}%   闸门（≥15%）"
                  f"{'✅ 过' if 收益 >= 15 else '❌ 不过'}")
        print("\n⚠️ 左两列是**整轮**时间（含启动，看着差不多是正常的）；"
              "倍数与净收益按**斜率**算。")
    print("\n⚠️ 口径是「同一程序、同一起始状态，只差机器码」—— 不是整程序加速比。")
    if a.闸门 is not None:
        低于 = [(名, (1 - 1 / 比) * 100) for 名, 比 in 结果]
        坏 = [(名, 收益) for 名, 收益 in 低于 if 收益 < a.闸门]
        if 坏:
            print(f"\n❌ 闸门未过：{[(n, round(v, 1)) for n, v in 坏]} 净收益低于 {a.闸门:.0f}%",
                  file=sys.stderr)
            return 1
        print(f"\n✅ 闸门过：{len(结果)} 个场景净收益都 ≥{a.闸门:.0f}%"
              f"（本机 {__import__('platform').machine()}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
