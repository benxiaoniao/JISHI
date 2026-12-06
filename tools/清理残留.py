# -*- coding: utf-8 -*-
"""清理测试留下的**孤儿** `jishi-rs.exe`（2026-12-06 用户发现）。

## 为什么会有孤儿

测试里大量用 `subprocess.run([jishi-rs, "程序.jsh"])` 起子进程。Windows 上
**子进程不随父进程一起死**：一旦 pytest 某个 worker 崩了（`node down`，
AGENTS §1 记过「CPU 饥荒下 worker 静默硬崩」），它启动的 jishi-rs 就变成孤儿 ——
任务管理器里能看到一串 `jishi-rs.exe ... 程序.jsh` / `主机.jsh`，各占 3~5 MB。

## 只杀「父进程已死」的

🔴 **安全边界**：只处理 **ParentProcessId 已经不存在** 的那些。
用户自己在终端里跑的 `jishi 服务.jsh` 有活着的父进程 ⇒ **不会被误杀**。

## 用法

    python tools/清理残留.py          # 只看，不杀
    python tools/清理残留.py --杀      # 真杀

📌 **什么时候会用到它**：跑完 `tools/test_all.py` 之后看一眼。
尤其是**中途崩过**的那种（`-n 4` 直跑、或者手工 Ctrl+C）。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys


def _跑_ps(脚本: str) -> str:
    """跑一段 PowerShell，返回 stdout（失败给空串）。

    ⚠️ 用 PowerShell 而不是 `wmic`：后者在新 Windows 上已被移除。
    这是**辅助工具**，拿不到就当没有 —— 不该因为它自己报错而挡住收口流程。
    """
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", 脚本],
            capture_output=True, text=True, timeout=90,
            encoding="utf-8", errors="replace",
        )
        return (r.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _进程们() -> list[dict]:
    """所有**可能残留**的进程：(pid, 父 pid, 命令行, 启动时间)。

    🔴 **三类都要查**（2026-12-06 用户连发两张截图才补全）：

    1. `jishi-rs.exe` —— 测试跑脚本时起的引擎；
    2. `*setup.exe`（`M200自检…` 这种）—— **Inno 安装器**；
    3. `msedgewebview2.exe` —— 安装器的 **WebView2 宿主**（实测一次泄漏 **19 个孤儿**）。

    ⚠️ 第 2 类更烦：它是 **GUI 程序**，启动后**等用户点「安装」**（测试里靠
    `JISHI_SETUP_AUTO` 注入点击）。worker 一崩，它就在任务管理器里**永远挂着**，
    看起来就是「卡住了」—— 用户第一次看到的就是这个。

    ⚠️ 第 3 类:  它拖着 user data 目录的锁；孤儿一多，**下一次安装器就起不来**
    （症状：`test_双击向导能自己装完` 报 180 秒超时）。清掉它们之后测试才可能恢复。
    """
    if not sys.platform.startswith("win"):
        return []
    文本 = _跑_ps(
        "Get-CimInstance Win32_Process "
        "| Where-Object { $_.Name -eq 'jishi-rs.exe' "
        "-or ($_.Name -like '*.exe' -and $_.Name -like '*setup*') "
        "-or $_.Name -eq 'msedgewebview2.exe' } "
        "| Select-Object ProcessId,ParentProcessId,Name,CommandLine,CreationDate "
        "| ConvertTo-Json -Compress"
    )
    if not 文本:
        return []
    try:
        数据 = json.loads(文本)
    except Exception:  # noqa: BLE001
        return []
    return 数据 if isinstance(数据, list) else [数据]


def _活进程表() -> set[int]:
    """当前活着的所有 pid —— 用来判「父进程死没死」。"""
    if not sys.platform.startswith("win"):
        return set()
    文本 = _跑_ps("Get-Process | Select-Object -ExpandProperty Id")
    return {int(x) for x in 文本.split() if x.strip().isdigit()}


def main() -> int:
    ap = argparse.ArgumentParser(description="清理测试留下的孤儿 jishi-rs 进程")
    ap.add_argument("--杀", dest="杀", action="store_true", help="真杀（默认只列出）")
    a = ap.parse_args()

    进程们 = _进程们()
    if not 进程们:
        print("没有 jishi-rs 进程。")
        return 0

    活 = _活进程表()
    孤儿, 留着 = [], []
    for p in 进程们:
        pp = int(p.get("ParentProcessId") or 0)
        (留着 if (pp and pp in 活) else 孤儿).append(p)  # 父还活着 ⇒ 可能是用户在跑

    if 留着:
        print(f"父进程还活着的（**不动**）：{len(留着)} 个")
        for p in 留着:
            print(f"  [{p['ProcessId']}] 父={p['ParentProcessId']}  {str(p.get('CommandLine'))[:70]}")
    if not 孤儿:
        print("没有孤儿。")
        return 0

    print(f"孤儿 {len(孤儿)} 个（父进程已退出）：")
    for p in 孤儿:
        print(f"  [{p['ProcessId']}] {p.get('Name', '')}  启动={p.get('CreationDate', '')}")
        print(f"          {str(p.get('CommandLine'))[:100]}")

    if not a.杀:
        print("\n（只列出。要真杀加 --杀）")
        return 0

    for p in 孤儿:
        _跑_ps(f"Stop-Process -Id {int(p['ProcessId'])} -Force")
    剩 = _进程们()
    print(f"\n清理后剩余 jishi-rs：{len(剩)} 个")
    return 0 if not 剩 else 1


if __name__ == "__main__":
    sys.exit(main())
