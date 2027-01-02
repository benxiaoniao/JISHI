# -*- coding: utf-8 -*-
"""tools/对拍.jsh 的子进程适配层（M326；M382 改为只跑 Rust 宿主 CLI）。

`tools/对拍.jsh`（基石写）负责核心循环（收集语料、豁免分流、分块并行、判定、汇总、
输出）；本文件只干一件事——**在私有 cwd 里起 Rust 宿主进程**（`jishi-rs`），把每条语料
的原始结果写 JSON 回给对拍.jsh。口径与 `tools/check_engines.py` 同一份（M382 起）：

    对拍：`jishi-rs 相对路径`（Rust VM） vs `jishi-rs --walk-src 相对路径`（树遍历）
          + 可选 `--含自举`：`jishi-rs --前端 自举 相对路径`
    快照：`jishi-rs 相对路径` 的 stdout / stderr / 退出码（与 `tools/引擎快照.py` 同）

任务 JSON：
    对拍: {"含自举": bool, "语料": [{"相对": rel, "根": workdir}]}
    快照: {"语料": [{"相对": rel, "根": workdir}]}
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _exe() -> str:
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    p = ROOT / "rust" / "target" / "release" / name
    if not p.is_file():
        raise SystemExit(f"找不到 Rust 宿主：{p}（先 cd rust && cargo build --release）")
    return str(p)


def _备(根: Path, rel: str) -> Path:
    """准备该语料的私有 cwd：源文件按同名相对路径复制进去。"""
    d = 根 / rel.replace("/", "__")
    if d.exists():
        shutil.rmtree(d)
    dst = d / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / rel, dst)
    return d


def _跑(exe: str, 额外: list[str], rel: str, cwd: Path, 超时: float) -> dict:
    环境 = dict(os.environ, JISHI_NO_GUI="1", PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run([exe] + 额外 + [rel], cwd=str(cwd), env=环境,
                           input=b"", capture_output=True, timeout=超时)
    except subprocess.TimeoutExpired:
        return {"输出": "", "错误": "", "码": -9}
    return {"输出": r.stdout.decode("utf-8", "replace"),
            "错误": r.stderr.decode("utf-8", "replace"),
            "码": r.returncode}


def _对拍(任务: dict) -> list:
    exe = _exe()
    含自举 = bool(任务.get("含自举", False))
    出 = []
    for 项 in 任务["语料"]:
        rel = 项["相对"]
        根 = Path(项["根"])
        d = _备(根, rel)
        vm = _跑(exe, [], rel, d, 60.0)
        walk = _跑(exe, ["--walk-src"], rel, d, 60.0)
        selfhost = _跑(exe, ["--前端", "自举"], rel, d, 60.0) if 含自举 else None
        if 含自举:
            出.append({"相对": rel, "VM": vm, "树遍历": walk, "自举": selfhost})
        else:
            出.append({"相对": rel, "VM": vm, "树遍历": walk})
    return 出


def _快照(任务: dict) -> list:
    """快照：Rust 宿主（正式 CLI）的 stdout / stderr / 退出码（与 引擎快照.py 同口径）。"""
    exe = _exe()
    出 = []
    for 项 in 任务["语料"]:
        rel = 项["相对"]
        d = _备(Path(项["根"]), rel)
        环境 = dict(os.environ, JISHI_NO_GUI="1", PYTHONIOENCODING="utf-8")
        环境.pop("JISHI_FRONTEND", None)
        try:
            r = subprocess.run([exe, rel], cwd=str(d), env=环境, input=b"",
                               capture_output=True, timeout=120)
            记 = {"码": r.returncode,
                  "stdout": r.stdout.decode("utf-8", "replace"),
                  "stderr": r.stderr.decode("utf-8", "replace")}
        except subprocess.TimeoutExpired:
            记 = {"码": None, "超时": True, "stdout": "", "stderr": ""}
        出.append({"相对": rel, "结果": 记})
    return 出


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in ("对拍", "快照"):
        print("用法：python tools/对拍_子进程.py 对拍|快照 <任务.json> <结果.json>",
              file=sys.stderr)
        return 2
    模式, 任务路径, 结果路径 = argv
    任务 = json.loads(Path(任务路径).read_text(encoding="utf-8"))
    结果 = _对拍(任务) if 模式 == "对拍" else _快照(任务)
    略 = Path(结果路径)
    略.parent.mkdir(parents=True, exist_ok=True)
    with open(略, "w", encoding="utf-8", newline="\n") as f:
        json.dump(结果, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
