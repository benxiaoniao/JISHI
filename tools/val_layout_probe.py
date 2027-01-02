# -*- coding: utf-8 -*-
"""M380 · Val 布局微基准运行器：编译并跑 `bench/val_layout_probe.rs`。

只量「24B vs 16B 槽拷贝 / 只读遍历」的内存上界（缓存密度与带宽），**不冒充解释器整体**；
结论与边界见 `docs/评估-Val布局.md`。

用法：
    python tools/val_layout_probe.py            # 编到 build/ 并运行，打印 JSON
    python tools/val_layout_probe.py --输出 build/val_layout_probe.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass


def _rustc() -> str:
    cand = Path.home() / ".cargo" / "bin" / ("rustc.exe" if os.name == "nt" else "rustc")
    if cand.is_file():
        return str(cand)
    return os.environ.get("RUSTC") or "rustc"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="val_layout_probe")
    ap.add_argument("--输出", default="", help="把 JSON 写到这个路径")
    a = ap.parse_args(argv)
    src = ROOT / "bench" / "val_layout_probe.rs"
    目标目录 = ROOT / "build"
    目标目录.mkdir(parents=True, exist_ok=True)
    exe = 目标目录 / ("val_layout_probe.exe" if os.name == "nt" else "val_layout_probe")
    r = subprocess.run([_rustc(), "-O", str(src), "-o", str(exe)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"❌ rustc 编译失败：\n{r.stderr[-800:]}", file=sys.stderr)
        return 1
    out = subprocess.run([str(exe)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=300)
    if out.returncode != 0:
        print(f"❌ 微基准运行失败：{out.stderr[-400:]}", file=sys.stderr)
        return 1
    文本 = out.stdout.strip()
    if a.输出:
        p = Path(a.输出)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(文本 + "\n", encoding="utf-8")
        print(f"已写微基准结果：{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}")
    print(文本)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
