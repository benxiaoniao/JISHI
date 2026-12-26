# -*- coding: utf-8 -*-
"""测试提速：第 1 节（并行）的**速度基线**与对比（M345，§23.1）。

## 干什么

1. **测**：用和 `tools/test_all.py` 第 1 节**同一套参数**（`-n N --dist loadfile -m "not 计时 and not 重活"`）
   跑一遍，配合 `tools/speed_plugin.py` 收集**每条用例**的耗时、起止时间与 worker 时间线，
   汇总成一份 JSON（`bench/test_speed_baseline.json` 或 `build/speed_*.json`）。
2. **看**：打印拖尾文件榜、最慢用例榜、setup 耗时榜、worker 时间线。
3. **对比**：两份 JSON 逐文件对比（快了/慢了/条数变化），供后续站（M346/M347）验收。

## 用法

    python tools/test_speed.py 测 --n 4 --写基线 bench/test_speed_baseline.json
    python tools/test_speed.py 看 bench/test_speed_baseline.json
    python tools/test_speed.py 对比 bench/test_speed_baseline.json build/speed_latest.json

    # 把额外 pytest 参数放 `--` 后面会原样透传（例如只测几个文件）
    python tools/test_speed.py 测 --n 8 -- tests/test_m344_api_fixes.py

## 口径（和 §23.1 对齐）

- **拖尾文件**：`--dist loadfile` 按文件分发 —— 一个文件花在 worker 上的**墙钟占位**
  （该文件第一条用例开始到最后一条结束，含中间 setup/teardown）比它用例耗时之和更准；
  榜单两个数列都打（`占位` / `耗时和`）。
- **setup 榜**：每条测试的 setup/teardown 都算一次 —— 重复的重夹具/重复构建会在这里露头。
- **worker 时间线**：每个 worker 的第一条开始 → 最后一条结束、忙碌时长（用例耗时之和）、
  空等 = 线长 − 忙碌；另给**按时间排序的前若干条**以便肉眼看出「谁先闲下来」。
- **不改任何断言/不删测试**：这个工具只观测。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TOOLS = ROOT / "tools"
BENCH = ROOT / "bench"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _聚合(目录: Path, n_expected: int, wall: float) -> dict:
    """把各 worker 的 `speed_*.json` 聚合成一份报告。"""
    tests: list[dict] = []
    workers: dict[str, dict] = {}
    for f in sorted(目录.glob("speed_*.json")):
        d = _load(f)
        w = d.get("worker", "main")
        ws = d.get("session_start")
        we = d.get("session_end")
        wtests = d.get("tests", [])
        workers[w] = {
            "session_start": ws,
            "session_end": we,
            "session_span": (we - ws) if (ws and we) else 0.0,
            "tests": len(wtests),
            "busy": sum(t.get("seconds", 0.0) for t in wtests),
            "first": min((t["start"] for t in wtests), default=ws),
            "last": max((t["end"] for t in wtests), default=we),
        }
        tests.extend(wtests)

    files: dict[str, dict] = {}
    for t in tests:
        node = t["nodeid"]
        file = node.split("::", 1)[0]
        f = files.setdefault(file, {
            "tests": 0, "passed": 0, "skipped": 0, "failed": 0,
            "seconds": 0.0, "setup": 0.0, "span": 0.0,
            "_min": t["start"], "_max": t["end"],
        })
        f["tests"] += 1
        oc = t.get("outcome", "")
        if oc == "skipped":
            f["skipped"] += 1
        elif oc in ("failed", "error"):
            f["failed"] += 1
        else:
            f["passed"] += 1
        f["seconds"] += t.get("seconds", 0.0)
        f["setup"] += t.get("setup", 0.0) + t.get("teardown", 0.0)
        f["_min"] = min(f["_min"], t["start"])
        f["_max"] = max(f["_max"], t["end"])
    for f in files.values():
        f["span"] = f["_max"] - f["_min"]
        f.pop("_min", None)
        f.pop("_max", None)

    # 起始时间归零（相对最早一条），便于跨次比较/看时间线
    t0 = min((t["start"] for t in tests), default=0.0)
    for t in tests:
        t["rel_start"] = round(t["start"] - t0, 3)
        t["rel_end"] = round(t["end"] - t0, 3)
    for w in workers.values():
        if w.get("first") is not None:
            w["rel_first"] = round(w["first"] - t0, 3)
            w["rel_last"] = round(w["last"] - t0, 3)
        w.pop("first", None)
        w.pop("last", None)

    passed = sum(f["passed"] for f in files.values())
    skipped = sum(f["skipped"] for f in files.values())
    failed = sum(f["failed"] for f in files.values())
    return {
        "格式": "test_speed_v1",
        "工具": "tools/test_speed.py",
        "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": n_expected,
        "wall_seconds": round(wall, 2),
        "total_seconds": round(sum(f["seconds"] for f in files.values()), 2),
        "counts": {"passed": passed, "skipped": skipped, "failed": failed,
                   "total": passed + skipped + failed},
        "workers": workers,
        "files": files,
        "tests": sorted(tests, key=lambda t: -t.get("seconds", 0.0)),
    }


def _摘要(报告: dict, 前: int = 20) -> None:
    c = 报告.get("counts", {})
    print(f"第 1 节  wall={报告.get('wall_seconds')}s  n={报告.get('n')}  "
          f"用例 {c.get('total')}（通过 {c.get('passed')} / 跳过 {c.get('skipped')} / 失败 {c.get('failed')}）  "
          f"用例耗时和 {报告.get('total_seconds')}s")
    files = 报告.get("files", {})
    print("\n## 拖尾文件（按 worker 占位时长，前 %d）" % 前)
    print(f"{'占位s':>8} {'耗时和':>8} {'setup':>7} {'条数':>5} {'跳过':>4}  文件")
    for name, f in sorted(files.items(), key=lambda kv: -kv[1]["span"])[:前]:
        print(f"{f['span']:8.1f} {f['seconds']:8.1f} {f['setup']:7.1f} "
              f"{f['tests']:5d} {f['skipped']:4d}  {name}")
    print("\n## 最慢用例（前 %d）" % 前)
    print(f"{'秒':>7} {'setup':>7} {'结束@':>7}  用例")
    for t in 报告.get("tests", [])[:前]:
        print(f"{t.get('seconds', 0):7.2f} {t.get('setup', 0):7.2f} "
              f"{t.get('rel_end', 0):7.1f}  {t['nodeid']}")
    print("\n## setup+teardown 最重文件（前 10）")
    for name, f in sorted(files.items(), key=lambda kv: -kv[1]["setup"])[:10]:
        print(f"{f['setup']:7.1f}s  {name}")
    print("\n## worker 时间线")
    for w, d in sorted(报告.get("workers", {}).items()):
        busy = d.get("busy", 0.0)
        span = d.get("session_span", 0.0)
        print(f"  {w:5s} 起 {d.get('rel_first', 0):7.1f} → 止 {d.get('rel_last', 0):7.1f}  "
              f"线长 {span:6.1f}s  忙碌 {busy:6.1f}s  空等 {max(0.0, span - busy):6.1f}s  {d.get('tests')} 条")


def _对比(基线: dict, 当前: dict, 前: int = 20) -> int:
    """逐文件对比两份报告；返回退出码（0 = 没有明显退化）。"""
    c0, c1 = 基线.get("counts", {}), 当前.get("counts", {})
    print(f"基线：wall {基线.get('wall_seconds')}s  n={基线.get('n')}  "
          f"用例 {c0.get('total')}（过 {c0.get('passed')} / 跳 {c0.get('skipped')} / 败 {c0.get('failed')}）")
    print(f"当前：wall {当前.get('wall_seconds')}s  n={当前.get('n')}  "
          f"用例 {c1.get('total')}（过 {c1.get('passed')} / 跳 {c1.get('skipped')} / 败 {c1.get('failed')}）")
    if c0 and c1 and c0 != c1:
        print(f"⚠️ 条数口径变了：{c0} → {c1}")
    w0, w1 = 基线.get("wall_seconds", 0), 当前.get("wall_seconds", 0)
    if w0:
        print(f"墙钟变化：{w1 - w0:+.1f}s（{(w1 - w0) / w0 * 100:+.1f}%）")
    f0, f1 = 基线.get("files", {}), 当前.get("files", {})
    rows = []
    for name in sorted(set(f0) | set(f1)):
        a = f0.get(name, {}).get("span", 0.0)
        b = f1.get(name, {}).get("span", 0.0)
        rows.append((b - a, name, a, b, f0.get(name, {}).get("tests", 0),
                     f1.get(name, {}).get("tests", 0)))
    print(f"\n## 变慢最多的文件（前 {前}）")
    for d, name, a, b, na, nb in sorted(rows, reverse=True)[:前]:
        if d > 0.5:
            print(f"  {d:+7.1f}s  {a:6.1f} → {b:6.1f}  条数 {na}→{nb}  {name}")
    print(f"\n## 变快最多的文件（前 {前}）")
    for d, name, a, b, na, nb in sorted(rows)[:前]:
        if d < -0.5:
            print(f"  {d:+7.1f}s  {a:6.1f} → {b:6.1f}  条数 {na}→{nb}  {name}")
    print("\n## 慢榜（当前，按占位前 15）")
    for name, f in sorted(f1.items(), key=lambda kv: -kv[1]["span"])[:15]:
        print(f"  {f['span']:7.1f}s  {f['tests']:4d} 条  {name}")
    return 0


def 测(args) -> int:
    out_dir = ROOT / "build" / f"speed_{time.strftime('%m%d_%H%M%S')}_{os.getpid()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["JISHI_NO_GUI"] = "1"
    env["JISHI_SPEED_DIR"] = str(out_dir)
    env["PYTHONPATH"] = str(TOOLS) + os.pathsep + env.get("PYTHONPATH", "")
    n = args.n or 4
    余 = list(args.余 or [])
    # 透了显式测试路径（`— tests/test_x.py`）就**不再**自动加 `tests/`，
    # 否则等于「全套 + 那两个文件」重复收集（还只给 -n 2 跑全套）。
    有路径 = any((not a.startswith("-")) and (a.endswith(".py") or a.startswith("tests"))
                for a in 余)
    cmd = [PY, "-m", "pytest"]
    if not 有路径:
        cmd.append("tests/")
    cmd += ["-q", "-n", str(n), "--dist", "loadfile",
            "-m", "not 计时 and not 重活", "--tb=line", "-rf", "-rs",
            "-p", "speed_plugin"]
    if args.超时 and str(args.超时) != "0":
        cmd += ["--timeout", str(args.超时), "--timeout-method", "thread"]
    if 余:
        cmd += 余
    print("命令：", " ".join(cmd), flush=True)
    t0 = time.perf_counter()
    r = subprocess.run(cmd, cwd=str(ROOT), env=env)
    wall = time.perf_counter() - t0
    if r.returncode != 0:
        print(f"❌ pytest 退出码 {r.returncode} —— 报告仍会写出，但结果不可信", file=sys.stderr)
    报告 = _聚合(out_dir, n, wall)
    报告["pytest_rc"] = r.returncode
    报告["pytest_args"] = cmd[3:]
    输出 = Path(args.输出) if args.输出 else (ROOT / "build" / "speed_latest.json")
    输出.write_text(json.dumps(报告, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"\n已写出：{输出}")
    if args.写基线:
        bp = Path(args.写基线)
        if not bp.is_absolute():
            bp = ROOT / bp
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps(报告, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        print(f"已写基线：{bp}")
    _摘要(报告)
    return 0 if r.returncode == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="第 1 节（并行）测速与对比")
    sub = ap.add_subparsers(dest="命令")
    p = sub.add_parser("测", help="跑一遍第 1 节并记录耗时")
    p.add_argument("--n", type=int, default=0, help="并行度（默认 4）")
    p.add_argument("--超时", default="180")
    p.add_argument("--输出", default="")
    p.add_argument("--写基线", default="")
    p.add_argument("余", nargs=argparse.REMAINDER)
    p2 = sub.add_parser("看", help="打印一份报告摘要")
    p2.add_argument("文件")
    p2.add_argument("--前", type=int, default=20)
    p3 = sub.add_parser("对比", help="对比基线/当前两份报告")
    p3.add_argument("基线")
    p3.add_argument("当前")
    p3.add_argument("--前", type=int, default=20)
    args = ap.parse_args(argv)
    if args.命令 == "测":
        if args.余 and args.余[0] == "--":
            args.余 = args.余[1:]
        return 测(args)
    if args.命令 == "看":
        p = Path(args.文件)
        if not p.is_absolute():
            p = ROOT / p
        _摘要(_load(p), args.前)
        return 0
    if args.命令 == "对比":
        a = Path(args.基线); b = Path(args.当前)
        if not a.is_absolute(): a = ROOT / a
        if not b.is_absolute(): b = ROOT / b
        return _对比(_load(a), _load(b), args.前)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
