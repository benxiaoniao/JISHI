# -*- coding: utf-8 -*-
"""全量测试 —— **三节**：先并行跑主体，再串行跑墙钟断言，最后跑纯 CPU 重活（M346 起）。

    python tools/test_all.py                # 三节都跑
    python tools/test_all.py --只并行       # 只跑第 1 节（日常快速自检）
    python tools/test_all.py --只串行       # 只跑第 2 节（墙钟）+ 第 3 节（重活）
    python tools/test_all.py --只重活       # 只跑第 3 节（重活，调试用）
    python tools/test_all.py -n 8           # 改并行度（默认按核数：≥12 核 10 / ≥8 核 6 / ≥4 核 4 / 更少 2）
    python tools/test_all.py --超时 300     # 改第 1 节单条超时（默认 180 秒，0 = 关掉）
    python tools/test_all.py --重活超时 600 # 改第 3 节单条超时（默认 300 秒，0 = 关掉）
    python tools/test_all.py --分块 4       # **兜底**：把测试文件分 4 批分别起进程跑

## 为什么分三节（M345/M346）

**第 1 节（并行）**：`-m "not 计时 and not 重活"` —— 绝大多数用例。它们互不干扰，能并行。
**第 2 节（串行·墙钟）**：`-m 计时` —— 断言**墙上时间 / 比值 / 绝对耗时**，或**依赖真实等待与
独占资源**（端口、子进程超时、真阻塞睡眠）。负载会把它们抬高 ⇒ **必须独占**，否则假红。
**第 3 节（重活）**：`-m 重活` —— **不断言墙上时间**的纯 CPU / 重构建重活（`check_walk.py`、
自举 166 语料、嵌入层 cargo/gcc、Godot、打包安装、基准等价性自检）。它们打 `计时` 只是因为
「放并行节会 CPU 饥荒」；M346 拆出来单独一节：受控串行（1 路）、独立超时与日志，结果并入本
工具汇总 —— 第 2 节只剩真正的墙钟断言。CI 只跑第 1 节（墙上护栏与重活在共享 runner 上无判别力）。

## 三条硬规矩（踩出来的）

1. 🔴 **`--dist loadfile` 不是可选项**：xdist 默认按**测试**分发（`load`），在本题量下
   会死锁 —— 表现是「跑到 98% 就不动了」，所有 worker 在 `wait`、主进程在 `join`，
   **没有人失败**。按**文件**分发才稳。
2. 🔴 **每条用例要带超时**（`--timeout`）：上游已知问题 —— worker 崩掉之后
   `--dist loadfile` 会**永久挂住**（pytest-xdist #784 / #1313 / #1401），
   而崩溃本身在「CPU 饥荒」下是**静默**的（没有退出码）。有了单条超时，
   卡住的那条会被判失败、session 继续往前走，**不会让整轮永远停住**。
3. 🔴 **`--分块 N` 是「worker 崩了也不至于全废」的兜底**。单条 `--timeout` 只能治
   「测试卡住」，**治不了「worker 自己死掉」** —— 那时它内部没人计时了，主进程会
   一直等（上游 #784 至今未修）。分块之后每批是**独立进程**，崩一批只影响那一批，
   其他批照样出结果。**日常不用分块**（慢）；只在「明明没失败，却卡在 98%」时用。
4. ⚠️ **新写的测试先放并行那一节**。只有当它**断言墙上时间**（或依赖独占资源）时，
   才打 `@pytest.mark.计时` 放进串行节。**别图省事就往串行塞** —— 串行一节是
   全量里最慢的部分，塞进去等于让所有人等它。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

# M347：耗时台账 / 慢榜与 `tools/批跑.py` / `tools/批跑.jsh` 共用一份口径
from 耗时台账 import 打印慢榜, 写台账, 读台账, 台账默认路径  # noqa: E402

#: 慢榜 / 基线对比的默认路径（`bench/` 下进版本库；`--写基线` 可覆盖）
基线默认路径 = "bench/test_all_baseline.json"

#: 验收基线（2026-12-19 本机 JISHI_NO_GUI=1 **两节**口径，见路径图 §23）
验收基线 = {
    "合计": 996.8,
    "第1节": 625.6,
    "第2节": 369.1,
    "闸门秒": 660.0,
    "来源": "2026-12-19 本机 JISHI_NO_GUI=1 两节（并行 625.6s / 串行 369.1s）",
}


#: 出现这些字样就说明**并行 worker 崩过**（不是用例失败，是结果不可信）。
#:
#: 🔴 为什么必须单独认（2026-10-24）：pytest-xdist 的 worker 在 CPU 饥荒下会
#:    **无退出码地死掉**（上游 #784 / #1313 / #1401），而 `--dist loadfile` 会
#:    **永久等那个死掉的 worker** —— 现象是「跑到 98% 不动、没有任何失败」。
#:    更坏的情况是它**刚好在崩之前跑完**：pytest 退出码 0，于是这一轮被当成了「全绿」，
#:    而实际上**有测试根本没跑**。⇒ 见到这些字样一律判**失败**，并明说不是用例的错。
崩的记号 = (
    "node down",
    "worker 'gw",
    "crashed while running",
    "worker crashed",
    "xdist: worker",
)


def _标记候选文件(标记: str) -> list[str]:
    """源码里**出现过标记名**的测试文件 —— `-m <标记>` 的**超集**（M346）。

    串行 / 重活节原来都传 `tests/`：pytest 得把 320 个文件、5800+ 条用例全收集
    一遍再按标记筛（~9 秒/节）。按「源码里出现过这个标记字面量」先筛文件，
    收集降到 ~4 秒。**超集**（凡是打了该标记的文件里必有这个字面量，漏不了），
    真的选中什么仍由 `-m` 决定。
    """
    文件们 = [str(p.relative_to(ROOT)) for p in sorted((ROOT / "tests").glob("test_*.py"))
              if 标记 in p.read_text(encoding="utf-8", errors="replace")]
    return 文件们 or ["tests/"]


def _读节耗时(目录: Path | None) -> list[dict]:
    """把 `speed_plugin` 各 worker 写的 `speed_*.json` 收成一份用例记录列表（M347）。"""
    if 目录 is None or not 目录.is_dir():
        return []
    总表 = 目录 / "speed_controller.json"
    if 总表.is_file():
        文件们 = [总表]
    else:
        文件们 = [f for f in sorted(目录.glob("speed_*.json")) if f.name != "speed_controller.json"]
    测试们: list[dict] = []
    for f in 文件们:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for t in d.get("tests", []):
            if isinstance(t, dict) and t.get("nodeid"):
                测试们.append(t)
    测试们.sort(key=lambda t: t["nodeid"])
    return 测试们


def _跳过原因(t: dict) -> str:
    s = str(t.get("skip", "") or "")
    for 前缀 in ("Skipped: ", "XFAIL: "):
        if s.startswith(前缀):
            s = s[len(前缀):]
            break
    return s.strip()


def _节统计(测试们: list[dict], 墙钟: float) -> dict:
    """一节的结果统计（条数 / 状态 / 跳过原因 / 耗时和）—— 写基线、与基线对比用。"""
    通过 = 跳过 = 失败 = 0
    原因们: list[str] = []
    耗时和 = 0.0
    for t in 测试们:
        oc = str(t.get("outcome", ""))
        if oc == "skipped":
            跳过 += 1
            原因们.append(f"{t.get('nodeid', '')} :: {_跳过原因(t)}")
        elif oc in ("failed", "error"):
            失败 += 1
        else:
            通过 += 1
        耗时和 += float(t.get("seconds", 0.0) or 0.0)
    return {"用例": len(测试们), "通过": 通过, "跳过": 跳过, "失败": 失败,
            "墙钟": round(墙钟, 1), "用例耗时和": round(耗时和, 2),
            "跳过原因": sorted(原因们)}


def _文件耗时(测试们: list[dict]) -> tuple[dict[str, float], dict[str, int]]:
    """按每文件累计三阶段耗时与条数（与 `tools/批跑.py` / `批跑.jsh` 的台账口径一致）。"""
    耗时: dict[str, float] = {}
    条数: dict[str, int] = {}
    for t in 测试们:
        f = str(t.get("nodeid", "")).split("::", 1)[0].replace("\\", "/")
        if not f:
            continue
        耗时[f] = 耗时.get(f, 0.0) + float(t.get("seconds", 0.0) or 0.0)
        条数[f] = 条数.get(f, 0) + 1
    return 耗时, 条数


def _对比基线(报告: dict, 基线: dict, 基线名: str) -> None:
    """打印与基线的耗时 / 条数 / 跳过原因对比（M347）。"""
    print(f"\n{'=' * 72}\n与基线对比（{基线名}）\n{'=' * 72}")
    基节 = 基线.get("节", {}) or {}
    新节 = 报告.get("节", {}) or {}
    对过 = 0
    for 名, 新 in 新节.items():
        旧 = 基节.get(名)
        if not isinstance(旧, dict):
            print(f"  {名:14s}（基线里没有这一节，新增）  {新['墙钟']:7.1f} 秒")
            continue
        对过 += 1
        旧秒 = float(旧.get("墙钟", 0.0) or 0.0)
        新秒 = float(新.get("墙钟", 0.0) or 0.0)
        差 = 新秒 - 旧秒
        百 = (差 / 旧秒 * 100) if 旧秒 else 0.0
        print(f"  {名:14s} {旧秒:7.1f} → {新秒:7.1f} 秒（{差:+.1f} 秒 / {百:+.1f}%）")
    if set(新节) == set(基节) and 新节:
        旧总 = float((基线.get("合计") or {}).get("墙钟", 0.0) or 0.0)
        新总 = float((报告.get("合计") or {}).get("墙钟", 0.0) or 0.0)
        差 = 新总 - 旧总
        百 = (差 / 旧总 * 100) if 旧总 else 0.0
        print(f"  {'合计':14s} {旧总:7.1f} → {新总:7.1f} 秒（{差:+.1f} 秒 / {百:+.1f}%）")
        验收 = 基线.get("验收基线") or 验收基线
        原 = float(验收.get("合计", 0.0) or 0.0)
        闸门 = float(验收.get("闸门秒", 660.0) or 660.0)
        if 原:
            降 = (1 - 新总 / 原) * 100
            判定 = "✅" if 新总 <= 闸门 else "❌"
            print(f"  验收基线 {原:.1f} 秒 → {新总:.1f} 秒（降 {降:.1f}%，闸门 ≤ {闸门:.0f} 秒 / 降 ≥30%）{判定}")
    else:
        print("  （只跑了部分节，合计不比基线）", flush=True)
    # 条数 / 跳过原因逐项核对（只比这次跑到的节）
    不一致 = []
    for 名 in 新节:
        旧 = 基节.get(名)
        if not isinstance(旧, dict):
            continue
        for 键 in ("用例", "通过", "跳过", "失败"):
            if int(旧.get(键, -1)) != int(新节[名].get(键, -2)):
                不一致.append(f"{名} {键}: {旧.get(键)} → {新节[名].get(键)}")
        if sorted(旧.get("跳过原因", [])) != sorted(新节[名].get("跳过原因", [])):
            旧因 = set(旧.get("跳过原因", []))
            新因 = set(新节[名].get("跳过原因", []))
            不一致.append(f"{名} 跳过原因差：多了 {sorted(新因 - 旧因)[:3]}"
                          f" / 少了 {sorted(旧因 - 新因)[:3]}")
    if 对过:
        if 不一致:
            print("\n  ⚠️ 条数/跳过原因与基线不一致：")
            for 行 in 不一致[:10]:
                print(f"    - {行}")
        else:
            print("  条数/跳过原因：与基线一致 ✅")


#: M347：若某节的 speed_plugin 记录条数与 pytest 收尾行对不上（丢过一个 worker 的
#: 耗时文件），置假 —— main 据此**拒绝写基线/台账**并大声提示，别把残账当基线。
耗时完整 = True


def _收尾用例数(文本: str) -> int | None:
    """从 pytest 输出里找最后一条收尾行，返回它报的用例总数（找不到返回 None）。"""
    import re
    for 行 in reversed(文本.splitlines()):
        if " in " not in 行:
            continue
        if "no tests ran" in 行:
            return 0
        if not any(k in 行 for k in ("passed", "failed", "skipped", "error")):
            continue
        总数 = 0
        for 数, 词 in re.findall(r"(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed)", 行):
            总数 += int(数)
        if 总数:
            return 总数
    return None


def _跑(标题: str, 参数: list[str], 说明: str,
        节超时: float = 0.0,
        耗时目录: Path | None = None) -> tuple[bool, float, list[dict]]:
    """跑一节 pytest，边跑边打印、同时留一份日志。

    ⚠️ **不能用 `subprocess.run` 直接继承 stdout**（2026-10-24 改）：
    那样既拿不到输出（没法事后查 `node down`），也**没有整节超时** ——
    真卡住的时候这个工具自己也不会退出，只能人去 Ctrl-C。
    现在：逐行 tee 到屏幕 + `build/test_all_<时间>.log`，并且**整节有墙钟上限**。

    M347：若给了 `耗时目录`，自动挂上 `-p speed_plugin`（`JISHI_SPEED_DIR` 指到那个
    目录）收每条用例的三阶段耗时 —— 用来出「耗时汇总 / 慢榜 / 与基线对比」。
    插件只旁路记录（不改任何断言/输出）；参数列表本身不变，日志仍可比。
    返回 `(成功, 用时, 测试记录们)`。
    """
    运行参数 = list(参数)
    环境 = None
    if 耗时目录 is not None:
        耗时目录.mkdir(parents=True, exist_ok=True)
        环境 = dict(os.environ)
        环境["JISHI_SPEED_DIR"] = str(耗时目录)
        # M347：让 xdist controller 也记一份（单文件、不漏 worker —— 实测 worker 落盘
        # 偶发丢一路，pytest 收尾行却完整；controller 收全部报告最可靠）
        环境["JISHI_SPEED_CONTROLLER"] = "1"
        环境["PYTHONPATH"] = str(TOOLS) + os.pathsep + 环境.get("PYTHONPATH", "")
        运行参数 += ["-p", "speed_plugin", "-p", "xdist_耗时排"]
    print(f"\n{'=' * 72}\n{标题}\n  命令：{' '.join(['pytest', *运行参数])}\n{'=' * 72}", flush=True)
    if 说明:
        print(说明, flush=True)
    日志目录 = ROOT / "build"
    日志目录.mkdir(exist_ok=True)
    日志 = 日志目录 / f"test_all_{time.strftime('%m%d_%H%M%S')}_{abs(hash(标题)) % 10000}.log"
    起 = time.perf_counter()
    命中崩 = ""
    with open(日志, "w", encoding="utf-8") as f:
        p = subprocess.Popen([PY, "-m", "pytest", *运行参数], cwd=str(ROOT),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env=环境,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        assert p.stdout is not None
        超时了 = False
        for 行 in p.stdout:
            print(行, end="", flush=True)
            f.write(行)
            if not 命中崩:
                小写 = 行.lower()
                for 记号 in 崩的记号:
                    if 记号 in 小写:
                        命中崩 = 记号
                        # 🔴 **一旦确认 worker 崩了，立刻停**（2026-10-24 实测）：
                        #    崩了之后 `--dist loadfile` 会**永久等那个死掉的 worker**
                        #    （实测：`[gw0] node down: Not properly terminated` 之后
                        #    卡在 99% 再也不动）。等下去拿不到任何新信息，
                        #    只会白耗时间 —— 直接杀掉，判红，让人改用 `--分块`。
                        print(f"\n❌ 检测到 worker 崩了（「{命中崩}」）—— "
                              f"xdist 会永久等它，不等了，直接停。", flush=True)
                        f.write(f"\n[test_all] 检测到「{命中崩}」，已主动停止\n")
                        p.kill()
                        break
            if 节超时 and time.perf_counter() - 起 > 节超时:
                超时了 = True
                print(f"\n⚠️ 本节超过 {节超时:.0f} 秒 —— 判为卡住，杀掉。", flush=True)
                f.write(f"\n[test_all] 本节超过 {节超时:.0f} 秒，被杀\n")
                p.kill()
                break
        p.wait()
    用时 = time.perf_counter() - 起
    码 = p.returncode
    print(f"\n→ {标题}结束：退出码 {码}，用时 {用时:.1f} 秒（日志：{日志.relative_to(ROOT)}）",
          flush=True)

    测试们 = _读节耗时(耗时目录)
    global 耗时完整
    try:
        收尾数 = _收尾用例数(日志.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        收尾数 = None
    if 耗时目录 is not None and 收尾数 is not None and 收尾数 != len(测试们):
        print(f"\n⚠️ 耗时记录不完整：pytest 报 {收尾数} 条，speed_plugin 只收到 {len(测试们)} 条 "
              f"—— 不把这次当基线/不写台账（测试结论本身仍以 pytest 收尾行为准）。", flush=True)
        耗时完整 = False
    if 超时了:
        return False, 用时, 测试们
    if 命中崩:
        print(f"\n❌ 这一节里 worker 崩过（命中「{命中崩}」）—— **结果不可信**：\n"
              f"   崩掉的那个 worker 手上的测试**根本没跑**，但 pytest 可能仍然退 0。\n"
              f"   ⇒ 别把它当「全绿」。\n"
              f"   ✅ 改用：`python tools/test_all.py --分块 4`"
              f"（每批独立进程，崩一批只废那一批；实测这是这台机器上唯一稳的并行跑法）。",
              flush=True)
        return False, 用时, 测试们
    return 码 == 0, 用时, 测试们


def main(argv: list[str]) -> int:
    # 🔴 **默认关 GUI**（2026-12-04 加，M252 收口时踩出来的）。
    #
    # 以前只有 CI 的 workflow 设 `JISHI_NO_GUI=1`，本地跑全量**不设** ⇒ 那些
    # 「真开窗口」的判据（安装器向导 / 原生窗口 / 多窗口 / 桌面托盘）会**真弹窗**
    # 并在并行 worker 里**等到天荒地老**。
    #
    # 症状（用户截图抓到的）：任务管理器里堆着 4 个「安装 M200自检XXXX」白屏窗口
    # + 一堆 `jishi-rs.exe`（M221 / M223 / M229 / M176 存本地…）⇒ 第 1 节从
    # 490 秒涨到 **705 秒**、worker 直接硬崩（`node down`）、`test_m111` 这类
    # 与负载无关的判据开始偶发红。
    #
    # ⇒ 全量是**回归验证**，GUI 判据在无人值守 + 并行下必然卡；要验 GUI 就
    # **单独跑那几个文件**（它们自己也会看这个变量）。
    # 想在全量里带上 GUI，用 `--有界面`。
    if "--有界面" not in argv:
        os.environ.setdefault("JISHI_NO_GUI", "1")

    只并行 = "--只并行" in argv
    只串行 = "--只串行" in argv
    只重活 = "--只重活" in argv
    # M345：默认按核数选并行度（本机 16 逻辑核 → 8；4~11 核 → 4；更少 → 2）。
    # 测试大多是「起子进程等它跑」的 I/O 等待型，适当加路数明显提速；但**不做无界加并发**
    # （实测 8 路在 8 核 16 线程上比 4 路少 ~300s；再往上会互相抢 CPU）。
    核数 = os.cpu_count() or 4
    并发 = "10" if 核数 >= 12 else ("6" if 核数 >= 8 else ("4" if 核数 >= 4 else "2"))
    超时 = "180"
    重活超时 = "300"
    分块 = 0
    基线 = 基线默认路径
    写基线 = ""
    for i, a in enumerate(argv):
        if a == "-n" and i + 1 < len(argv):
            并发 = argv[i + 1]
        if a == "--超时" and i + 1 < len(argv):
            超时 = argv[i + 1]
        if a == "--重活超时" and i + 1 < len(argv):
            重活超时 = argv[i + 1]
        if a == "--分块" and i + 1 < len(argv):
            分块 = max(1, int(argv[i + 1]))
        if a == "--基线" and i + 1 < len(argv):
            基线 = argv[i + 1]
        if a == "--写基线":
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                写基线 = argv[i + 1]
            else:
                写基线 = 基线默认路径

    # ⚠️ M346：并行节排除「计时（墙上断言）」与「重活（纯 CPU 重活）」两类
    并行排除 = "not 计时 and not 重活"
    并行参数 = ["tests/", "-q", "-n", 并发, "--dist", "loadfile", "-m", 并行排除,
                "--tb=line", "-rf",
                # 🔴 `-rs`（M176 加）：**把「跳过」的理由打出来**。
                #    以前只有 `827 passed, 2 skipped` 这种数字，没人知道那 2 个是什么
                #    —— 用户看到「4319 项，4316 通过」就直接问「剩下 3 个是不是没修好」。
                #    跳过（skipped）和失败（failed）是两件事，日志必须自己说清楚。
                "-rs"]
    if 超时 != "0":
        并行参数 += ["--timeout", 超时, "--timeout-method", "thread"]

    结果: dict[str, tuple[bool, float]] = {}
    记录: dict[str, list[dict]] = {}
    global 耗时完整
    耗时完整 = True
    耗时根 = ROOT / "build" / "_test_all_speed" / f"{time.strftime('%m%d_%H%M%S')}_{os.getpid()}"

    if not 只串行 and not 只重活:
        if 分块 <= 1:
            成功, 用时, 测试们 = _跑(
                "第 1 节：并行（`not 计时 and not 重活`）", 并行参数,
                "  · 按**文件**分发（`--dist loadfile`），每条带超时兜底",
                节超时=1800, 耗时目录=耗时根 / "1并行")
            结果["第 1 节（并行）"] = (成功, 用时)
            记录["第 1 节（并行）"] = 测试们
        else:
            # 分块：每批独立进程。崩一批只废那一批，其余照样出结果。
            文件们 = sorted(p.name for p in (ROOT / "tests").glob("test_*.py"))
            大小 = -(-len(文件们) // 分块)          # 向上取整
            print(f"\n{'=' * 72}\n第 1 节：并行（分 {分块} 批，共 {len(文件们)} 个测试文件）\n{'=' * 72}")
            全过 = True
            总 = 0.0
            批记录: list[dict] = []
            for i in range(分块):
                批 = 文件们[i * 大小:(i + 1) * 大小]
                if not 批:
                    continue
                成功, 用时, 测试们 = _跑(
                    f"  第 1 节 · 第 {i + 1}/{分块} 批（{批[0]} … {批[-1]}）",
                    [f"tests/{f}" for f in 批] + ["-q", "-n", 并发,
                     "--dist", "loadfile", "-m", 并行排除, "--tb=line", "-rf",
                     "-rs"]      # 跳过理由要打出来（见上面 `并行参数` 那段注释）
                    + (["--timeout", 超时, "--timeout-method", "thread"] if 超时 != "0" else []),
                    "", 节超时=1200, 耗时目录=耗时根 / f"1并行_{i + 1}")
                全过 = 全过 and 成功
                总 += 用时
                批记录.extend(测试们)
                结果[f"第 1 节·批{i + 1}"] = (成功, 用时)
            # 把分块细节折进「第 1 节」这一行，汇总里只露一行
            if not 全过:
                print("\n（分块跑完：有一批没通过）", flush=True)
            结果["第 1 节（并行·分块）"] = (全过, 总)
            for k in [k for k in 结果 if k.startswith("第 1 节·批")]:
                结果.pop(k)
            记录["第 1 节（并行·分块）"] = 批记录

    if not 只并行 and not 只重活:
        成功, 用时, 测试们 = _跑(
            "第 2 节：串行·墙钟（`计时`）",
            [*_标记候选文件("计时"), "-q", "-m", "计时", "--tb=short", "-rf", "-rs"],
            "  · 这些断言**墙上时间 / 比值 / 真实等待**，必须独占 —— 并行负载会把它们抬成假红",
            节超时=1800, 耗时目录=耗时根 / "2串行")
        结果["第 2 节（串行·墙钟）"] = (成功, 用时)
        记录["第 2 节（串行·墙钟）"] = 测试们

    if not 只并行:
        # M346：纯 CPU / 重构建重活（不断言墙上时间）—— 单独一节、独立超时与日志。
        # 受控串行（1 路，不开 xdist）：不跟并行 worker 抢核，也不制造 CPU 饥荒；
        # 单条仍带 `--timeout` 兜底（默认 300 秒，比第 1 节宽 —— 重活本来就慢）。
        重活参数 = [*_标记候选文件("重活"), "-q", "-m", "重活", "--tb=short", "-rf", "-rs"]
        if 重活超时 != "0":
            重活参数 += ["--timeout", 重活超时, "--timeout-method", "thread"]
        成功, 用时, 测试们 = _跑(
            "第 3 节：重活（`重活` · 纯 CPU / 重构建，不断言墙上时间）",
            重活参数,
            "  · 受控串行（1 路）+ 独立超时；第 2 节因此只剩真正的墙钟断言",
            节超时=1800, 耗时目录=耗时根 / "3重活")
        结果["第 3 节（重活）"] = (成功, 用时)
        记录["第 3 节（重活）"] = 测试们

    print(f"\n{'=' * 72}\n汇总\n{'=' * 72}")
    总用时 = 0.0
    for 名, (成功, 用时) in 结果.items():
        总用时 += 用时
        print(f"  {名:14s} {'✅ 通过' if 成功 else '❌ 有失败'}   {用时:7.1f} 秒")
    print(f"  {'合计':14s} {'':6s}   {总用时:7.1f} 秒")

    # ---- M347：耗时汇总 / 慢榜（共用台账口径）/ 与基线对比 ----
    节统计: dict[str, dict] = {}
    for 名, (_, 用时) in 结果.items():
        节统计[名] = _节统计(记录.get(名, []), 用时)
    所有测试 = [t for 名 in 记录 for t in 记录[名]]
    文件耗时, 条数 = _文件耗时(所有测试)

    print(f"\n{'=' * 72}\n耗时汇总（口径同 tools/批跑.jsh：setup+call+teardown 求和，秒 / 每文件）\n{'=' * 72}")
    for 名, st in 节统计.items():
        print(f"  {名:14s} 用例 {st['用例']:4d}（通过 {st['通过']} / 跳过 {st['跳过']} / "
              f"失败 {st['失败']}）  墙钟 {st['墙钟']:7.1f} 秒  用例耗时和 {st['用例耗时和']:8.1f} 秒")

    if 文件耗时 and not 耗时完整:
        print("\n⚠️ 耗时记录不完整 —— 本次不写台账/慢榜（pytest 结果集本身仍有效）。")
    elif 文件耗时:
        写台账(台账默认路径, 文件耗时, 读台账(台账默认路径), 条数)
        打印慢榜(文件耗时)

    报告 = {
        "格式": "test_all_baseline_v1",
        "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
        "说明": "tools/test_all.py 三节耗时基线（M347）：节=墙钟/条数/跳过原因；"
                "文件=每文件三阶段耗时和（与 build/批跑_耗时.json 同口径）。"
                "用 `tools/test_all.py --写基线` 更新。",
        "验收基线": 验收基线,
        "节": 节统计,
        "文件": {k: round(v, 3) for k, v in sorted(文件耗时.items())},
    }

    全量三节 = {"第 1 节（并行）", "第 2 节（串行·墙钟）", "第 3 节（重活）"} <= set(结果)
    if 全量三节:
        报告["合计"] = {
            "墙钟": round(总用时, 1),
            "用例": sum(st["用例"] for st in 节统计.values()),
            "通过": sum(st["通过"] for st in 节统计.values()),
            "跳过": sum(st["跳过"] for st in 节统计.values()),
            "失败": sum(st["失败"] for st in 节统计.values()),
            "用例耗时和": round(sum(st["用例耗时和"] for st in 节统计.values()), 2),
            "跳过原因": sorted(r for st in 节统计.values() for r in st["跳过原因"]),
        }

    基线路径 = Path(基线)
    if not 基线路径.is_absolute():
        基线路径 = ROOT / 基线路径
    if 基线路径.is_file():
        try:
            旧基线 = json.loads(基线路径.read_text(encoding="utf-8"))
            if isinstance(旧基线, dict) and 旧基线.get("格式") == "test_all_baseline_v1":
                _对比基线(报告, 旧基线, 基线)
        except (OSError, ValueError) as e:
            print(f"\n⚠️ 基线读不了（{e}）：{基线}")

    if 写基线:
        写路径 = Path(写基线)
        if not 写路径.is_absolute():
            写路径 = ROOT / 写路径
        if not 全量三节:
            print("\n⚠️ 只跑了部分节 —— 不写基线（基线要三节齐全才准）", flush=True)
        elif not 耗时完整:
            print("\n⚠️ 耗时记录不完整 —— 不写基线（别把残账当基线）", flush=True)
        else:
            写路径.parent.mkdir(parents=True, exist_ok=True)
            写路径.write_text(json.dumps(报告, ensure_ascii=False, indent=1) + "\n",
                              encoding="utf-8", newline="\n")
            print(f"\n已写基线：{写路径}", flush=True)

    失败 = [名 for 名, (成功, _) in 结果.items() if not 成功]
    if 失败:
        print(f"\n❌ {'、'.join(失败)} 没通过 —— 先看上面的 FAILED 清单，别急着当成「环境问题」。", flush=True)
        return 1
    print("\n✅ 全部通过（三节）。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
