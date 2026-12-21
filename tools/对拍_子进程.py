# -*- coding: utf-8 -*-
"""tools/对拍.jsh 的子进程适配层（M326）。

`tools/对拍.jsh`（基石写）负责**核心循环**：收集语料、按豁免名单分流、分块并行
起子进程、逐字比 stdout / 报错文本、汇总口径、输出摘要与失败清单。
本文件只干一件基石干不了的事 —— **在私有 cwd 里调用 Python 参考实现/引擎**：
树遍历与 Python VM 本来就是 Python 模块，Rust VM 也要先用 Python 前端编字节码。
为了与基准 `tools/check_engines.py` 的口径**逐字一致**，这里直接复用它的
`_run` / `_run_rust_vm` / `_剥掉提示` / `run_tree` / `VM` / `compile_source`
（不另写第二份捕获、渲染、去提示逻辑）。

本文件**不做判定、不套豁免、不打印摘要**；结果原样写 JSON 给对拍.jsh。

用法（由 `tools/对拍.jsh` 调用）：
    python tools/对拍_子进程.py 对拍 <任务.json> <结果.json>
    python tools/对拍_子进程.py 快照 <任务.json> <结果.json>

任务 JSON：
    对拍: {"前端": "python"|"rust", "带rust": bool,
           "语料": [{"相对": "tests/cases/01_算术.jsh", "根": "<该工作块的私有目录>"}, …]}
    快照: {"语料": [{"相对": …, "根": …}, …]}
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))


def _对拍(任务: dict) -> list:
    """在私有 cwd 里把一个工作块里的语料各跑三执行器 → 每条一份原始结果。"""
    os.environ.setdefault("JISHI_NO_GUI", "1")
    os.environ["PYTHONIOENCODING"] = "utf-8"
    import check_engines as CE          # 延迟导入：只在本模式付导入成本

    os.environ[CE.T.FRONTEND_ENV] = 任务.get("前端", "python")
    带rust = bool(任务.get("带rust", False))
    # ⚠️ 与基准一致：stdin 钉成空（有示例会 `输入()`，不钉会挂住）
    sys.stdin = io.StringIO("")
    出 = []
    for 项 in 任务["语料"]:
        rel = 项["相对"]
        根 = Path(项["根"])
        src = (ROOT / rel).read_text(encoding="utf-8")
        lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        run_dir = 根 / rel.replace("/", "__")

        def _备(名: str) -> Path:
            # 与 check_engines.py 的 `_备` 完全相同：每个执行器一个私有子目录，
            # 源文件按同名相对路径放进去（报错渲染里的文件名 rel 不变）
            d = run_dir / 名
            dst = d / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dst)
            return d

        d树 = _备("树遍历")
        dVM = _备("PythonVM")
        dR = _备("RustVM")
        with CE._in_dir(d树):
            t_out, t_err = CE._run(lambda: CE.run_tree(src, rel), lines)
        with CE._in_dir(dVM):
            v_out, v_err = CE._run(
                lambda: CE.VM(CE.compile_source(src, rel), rel).run(), lines)
        锈 = None
        if 带rust:
            try:
                with CE._in_dir(dR):
                    r_out, r_err = CE._run_rust_vm(src, rel, dR)
                锈 = {"输出": r_out, "错误": r_err}
            except Exception:              # noqa: BLE001 —— 编译不过 ⇒ 宿主无从跑起
                锈 = None
        出.append({
            "相对": rel,
            "树遍历": {"输出": t_out, "错误": t_err},
            "PythonVM": {"输出": v_out, "错误": v_err},
            "RustVM": 锈,
        })
    return 出


def _快照(任务: dict) -> list:
    """在私有 cwd 里用真 CLI（`python -m oracle.jishi.cli`）跑语料 → 行为快照。"""
    出 = []
    for 项 in 任务["语料"]:
        rel = 项["相对"]
        根 = Path(项["根"])
        d = 根 / rel.replace("/", "__")
        (d / Path(rel).parent).mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, d / rel)
        环境 = dict(os.environ, JISHI_NO_GUI="1", PYTHONIOENCODING="utf-8")
        环境.pop("JISHI_FRONTEND", None)    # 别让外部环境把前端换了
        try:
            r = subprocess.run(
                [sys.executable, "-m", "oracle.jishi.cli", rel],
                cwd=str(d), env=环境, input=b"", capture_output=True, timeout=120)
            记 = {
                "码": r.returncode,
                "stdout": r.stdout.decode("utf-8", "replace"),
                "stderr": r.stderr.decode("utf-8", "replace"),
            }
        except subprocess.TimeoutExpired:
            # 服务器 / 死循环类语料：记成「超时」而不是让整张快照崩掉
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
