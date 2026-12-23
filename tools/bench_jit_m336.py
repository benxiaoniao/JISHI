# -*- coding: utf-8 -*-
"""M336 JIT 覆盖面二期（数据库 W17/W9）的 A/B 基准。

    python tools/bench_jit_m336.py              # 每档 3 轮取最小
    python tools/bench_jit_m336.py --轮数 5
    python tools/bench_jit_m336.py --只看 浮点
    python tools/bench_jit_m336.py --轮数 1 --闸门 15   # 需要退出码闸门时

## 量什么

| 场景 | 说明 |
|---|---|
| 浮点遍历 | `遍历 v 在 浮点列表` + 浮点累加（M336①） |
| 浮点下标读 | `当 i < n` 里读 `浮点列表[i % k]`（M336① 下标读） |
| 双列表变量比较 | `遍历 v 在 值列` + `筛列[k] == 目标`（变量在右边，M336②） |
| 当循环双列表 | `当 i < n` + `筛列[i] == 目标` + `值列[i]`（M336③ + W17 收口） |
| 下标写 | `循环内 数们[i % n] = i`（M323 已落，回归对照） |

## 口径

与 `bench_jit_slots.py` 同一条：**同一台机器、同一个二进制、只差 `JISHI_JIT`**，
按 `n` 与 `2n` 的**斜率**算每次边际耗时（启动/解析/建列表的开销差分抵掉）；
外层重复 `轮` 次让被扫描的内层循环主导，不让「造列表」的耗时盖住扫描收益。
每档多轮取最小。
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

#: 场景名 → `(模板, 规模)`；模板里 `{n}` 是列表长度。
场景 = {
    "浮点遍历": (
        """
函数 累(数们, 轮)：
    令 总 = 0.0
    令 s = 0.0
    令 k = 0
    当 k < 轮：
        s = 0.0
        遍历 v 在 数们：
            s = s + v
        总 = 总 + s
        k = k + 1
    返回 总
函数 造(n)：
    令 数们 = []
    令 i = 0
    当 i < n：
        数们.追加(i + 0.5)
        i = i + 1
    返回 数们
打印(累(造({n}), 10))
""",
        40_000,
    ),
    "浮点下标读": (
        """
函数 累(数们, 轮, n)：
    令 总 = 0.0
    令 s = 0.0
    令 k = 0
    当 k < 轮：
        s = 0.0
        令 i = 0
        当 i < n：
            s = s + 数们[i % 3]
            i = i + 1
        总 = 总 + s
        k = k + 1
    返回 总
令 数们 = [1.5, 2.5, 3.5]
打印(累(数们, 10, {n}))
""",
        100_000,
    ),
    "双列表变量比较": (
        """
函数 筛(值列, 筛列, 目标, 轮)：
    令 总 = 0
    令 k = 0
    当 k < 轮：
        令 和 = 0
        令 j = 0
        遍历 v 在 值列：
            如果 筛列[j] == 目标：
                和 += v
            j += 1
        总 += 和
        k += 1
    返回 总
函数 造(n)：
    令 值列 = []
    令 筛列 = []
    令 i = 0
    当 i < n：
        值列.追加(i)
        筛列.追加(i % 2)
        i = i + 1
    返回 [值列, 筛列]
令 两 = 造({n})
打印(筛(两[0], 两[1], 1, 10))
""",
        40_000,
    ),
    "当循环双列表": (
        """
函数 当筛(值列, 筛列, 目标, 轮)：
    令 总 = 0
    令 k = 0
    当 k < 轮：
        令 i = 0
        令 n = 长度(值列)
        令 和 = 0
        当 i < n：
            如果 筛列[i] == 目标：
                和 += 值列[i]
            i += 1
        总 += 和
        k += 1
    返回 总
函数 造(n)：
    令 值列 = []
    令 筛列 = []
    令 i = 0
    当 i < n：
        值列.追加(i)
        筛列.追加(i % 2)
        i = i + 1
    返回 [值列, 筛列]
令 两 = 造({n})
打印(当筛(两[0], 两[1], 1, 10))
""",
        30_000,
    ),
    "下标写": (
        """
函数 写(数们, 轮, n)：
    令 k = 0
    当 k < 轮：
        令 i = 0
        当 i < n：
            数们[i % 1000] = i + k
            i = i + 1
        k = k + 1
    返回 数们[0] + 数们[999]
令 数们 = []
遍历 i 在 范围(1000)：
    数们.追加(0)
打印(写(数们, 10, {n}))
""",
        100_000,
    ),
}


def 跑一次(源码: str, 开: bool) -> tuple[float, str]:
    import hashlib
    import tempfile

    路径 = str(
        Path(tempfile.gettempdir())
        / f"jishi_bench_m336_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:10]}.jsh"
    )
    Path(路径).write_text(源码, encoding="utf-8", newline="\n")
    env = dict(os.environ)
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
    return min(跑一次(源, 开)[0] for _ in range(轮数))


def main() -> int:
    ap = argparse.ArgumentParser(description="M336 JIT 覆盖面 A/B（数据库 W17/W9）")
    ap.add_argument("--轮数", type=int, default=3, help="每档跑几轮，取最小（默认 3）")
    ap.add_argument("--只看", default=None, help="只跑名字里含这个串的场景")
    ap.add_argument("--闸门", type=float, default=None,
                    help="所有场景净收益必须 ≥ 这个百分比，否则退出码 1")
    a = ap.parse_args()

    if not EXE.is_file():
        print(f"没有 {EXE}（先 cargo build --release）")
        return 1

    print(f"每档 {a.轮数} 轮取最小 · 只差 JISHI_JIT 这一个变量 · "
          f"每个场景量 n 与 2n 两档、按**斜率**算每次耗时（启动/造列表差分抵掉）\n")
    print(f"{'场景':<12}{'次数':>11}{'解释器':>12}{'JIT':>11}{'倍数':>8}{'净收益':>9}")
    print("-" * 64)
    结果 = []
    for 名, (模板, 规模) in 场景.items():
        if a.只看 and a.只看 not in 名:
            continue
        小 = 模板.format(n=规模)
        大 = 模板.format(n=规模 * 2)
        出1 = 跑一次(小, False)[1]
        出2 = 跑一次(小, True)[1]
        if 出1 != 出2:
            raise SystemExit(f"「{名}」两种模式结果不同：{出1!r} vs {出2!r}")
        出 = {}
        for 开 in (False, True):
            t1 = _取小(小, 开, a.轮数)
            t2 = _取小(大, 开, a.轮数)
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
            出[开] = (t2 - t1) / 规模
        倍 = 出[False] / 出[True]
        净 = (1.0 - 出[True] / 出[False]) * 100.0
        结果.append((名, 规模, 出[False], 出[True], 倍, 净))
        print(f"{名:<12}{规模:>11,}{出[False]*1e9:>11.1f}ns"
              f"{出[True]*1e9:>10.1f}ns{倍:>7.2f}x{净:>8.1f}%")

    if 结果:
        print("-" * 62)
        for 名, _, _, _, 倍, 净 in 结果:
            if 倍 < 1.0:
                print(f"❌ {名}：JIT 反而慢（{倍:.2f}x）")
        if a.闸门 is not None:
            坏 = [(名, 净) for 名, _, _, _, _, 净 in 结果 if 净 < a.闸门]
            if 坏:
                print(f"\n❌ 闸门未过（要求净收益 ≥ {a.闸门}%）：" +
                      "、".join(f"{n}({v:.1f}%)" for n, v in 坏))
                return 1
            print(f"\n✅ 全部场景净收益 ≥ {a.闸门}%（M336 闸门通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
