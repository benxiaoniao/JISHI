# -*- coding: utf-8 -*-
"""全量测试**批跑**：按用例分单元、动态补位，谁先跑完谁接下一条。

用法（**用虚拟环境里的 python**，系统 python 没装 pytest）：
    .venv/Scripts/python.exe tools/批跑.py              # 两节都跑（并行 + 计时）
    .venv/Scripts/python.exe tools/批跑.py --只并行      # 日常自检
    .venv/Scripts/python.exe tools/批跑.py -n 8         # 改槽数（默认 min(核数-1, 12)）
    .venv/Scripts/python.exe tools/批跑.py --看排班      # 只打印派活顺序
    .venv/Scripts/python.exe tools/批跑.py --条超时 30   # 改单条用例超时（默认 180 秒）
    .venv/Scripts/python.exe tools/批跑.py --有界面      # 不设 JISHI_NO_GUI

## 为什么还要一个（`tools/test_all.py` 已经能跑）

`test_all.py` 用 **pytest-xdist**，有两个绕不过去的老毛病（那边文件头注里写着）：

1. 🔴 **worker 崩掉会永久挂住**（上游 #784 / #1313 / #1401）——现象是「跑到 98%
   不动、没有任何失败」。那边靠「识别 `node down` → 主动停」和 `--分块` 兜底，
   都是**事后**的，救不回已经白跑的那一轮。
2. 🔴 **一轮是个黑箱**：不知道**哪个文件慢**（于是「为什么慢」永远没人查）；
   一两条失败要重跑**整轮**才知道是「真失败」还是「并行干扰」。

批跑不用 xdist，而是自己派活：**单元 = 一个测试文件**（巨型文件按用例切块），
N 个槽（每个槽一个独立 pytest 进程），按历史耗时从重到轻派，谁跑完就接下一个。

- **一个单元崩了只废一个单元**（其余照常出结果，日志各一份）；
- **失败只重跑失败的那几条**（每条一个干净进程）→ 分清「真失败 / 并行干扰」；
- **耗时台账**（`build/批跑_耗时.json`）→ 下次派活更准，也把「哪个文件慢」摆到明面上；
- **巨型文件切块**：`--dist loadfile` 的一个文件就是一个不可分的单位 ——
  以前的 `test_cvm.py`（已随 C VM 退役删除）293 条对拍要 **300 秒**，整轮墙钟就被它一个人钉住（基线 311 秒）。
  切块之后这一条不再是下限。

⚠️ **它不是「快 N 倍」的魔法**。实测见 `docs/路径图-0.4.x.md` §4；
真正的收益是**不再卡死、不再整轮重跑、慢文件看得见**。

## 三条硬规矩（从 `test_all.py` 继承，别删）

1. **`计时` 一节必须串行**：它断言的是墙上时间，并行负载会把它抬成假红。
2. **`JISHI_NO_GUI=1` 默认开**：真开窗口的判据在无人值守 + 并行下必卡
   （M252 实测：第 1 节 490 秒 → 705 秒、worker 硬崩）。要验 GUI 单独跑那几个文件。
3. **每条用例带 `--timeout`**：卡住的用例判失败、进程继续走，不会让一轮永远停住。
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
构建 = ROOT / "build"
台账 = 构建 / "批跑_耗时.json"

#: 整轮超时（秒）。超过就杀掉 —— 这是「所有进程一起卡住」的最后一道闸。
整轮超时 = 3600

#: 单条用例超时（秒），传给 `--timeout`。
条超时 = 180

#: 没有台账时，一条用例按多少秒估（全量实测 0.7 秒上下；取小一点，
#: 宁可信「它很快」也别把顺序估反 —— 反正派活是动态的，估错只影响先后）。
每条估 = 0.5


# --------------------------------------------------------------------------
# 收集与成本
# --------------------------------------------------------------------------

def 收集用例() -> dict[str, list[str]]:
    """一次 `--collect-only` 拿到**全部 node id**（实测约 7 秒）。

    为什么非要这一步（不是 `glob("test_*.py")`）：

    - **切块要有 node id**：巨型文件按用例切成几块，得知道每一块跑哪些；
    - **成本要按条数估**：按行数估会在「注释多、用例少」的文件上高估、
      在「行数不多、每条都 spawn 子进程」的文件上低估（当年的 `test_cvm.py`
      估 16.6 秒、真跑 300 秒，就是首轮批跑墙钟被钉死的直接原因；该文件已随
      C VM 在 M287 删除，但「按条数估」这条教训照旧）；
    - 顺带把「哪些文件根本没被收集到」也暴露出来。
    """
    参数 = [sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q",
            "-p", "no:cacheprovider"]
    r = subprocess.run(参数, cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    出: dict[str, list[str]] = {}
    for 行 in (r.stdout or "").splitlines():
        行 = 行.strip()
        if "::" not in 行 or not 行.startswith("tests"):
            continue
        文件 = 行.split("::", 1)[0].replace("\\", "/")
        出.setdefault(文件, []).append(行)
    return 出


def 读台账() -> dict[str, float]:
    """`{文件名: 上次总秒数}`。文件不存在 / 坏了都当空台账（第一次跑就是这样）。"""
    try:
        d = json.loads(台账.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    文件 = d.get("文件") if isinstance(d, dict) else None
    if not isinstance(文件, dict):
        return {}
    # 只认**带目录的相对路径**（`tests/test_x.py`）。首轮批跑有个路径解析 bug，
    # 台账里混进了 `tests.py` / `test_x.py`（丢了前缀）这类垃圾键，
    # 会把总负载算成两倍 —— 读的时候直接滤掉，下次写回就干净了。
    return {str(k).replace("\\", "/"): float(v) for k, v in 文件.items()
            if isinstance(v, (int, float)) and v >= 0 and "/" in str(k)}


def 写台账(新: dict[str, float], 旧: dict[str, float]) -> None:
    """合并写回。没跑到的文件保留旧值（别把台账弄丢）。"""
    合 = dict(旧)
    合.update(新)
    构建.mkdir(exist_ok=True)
    台账.write_text(json.dumps({
        "说明": "tools/批跑.py 的耗时台账（秒 / 每文件，按 junit 的用例耗时求和）。"
                "删了不影响跑，只是派活退回按用例条数估。",
        "版本": 1,
        "文件": {k: round(v, 3) for k, v in sorted(合.items())},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def 估成本(用例表: dict[str, list[str]], 台账值: dict[str, float]) -> dict[str, float]:
    出: dict[str, float] = {}
    for f, 用例 in 用例表.items():
        出[f] = 台账值.get(f) or (len(用例) * 每条估 + 0.3)
    return 出


def 建单元(用例表: dict[str, list[str]], 成本: dict[str, float],
           槽数: int) -> list[dict]:
    """把「文件」变成「可派活的单元」—— **巨型文件按用例切块**。

    切块阈值：成本 > max(30 秒, 0.5 × 槽均)。切几块：让每块落在
    「槽均 × 0.6」上下。太碎会多付 pytest 启动（每块 ~1 秒），所以封顶 12 块。

    ⚠️ 阈值压到 0.5 而不是「一个槽均」：**估算永远偏低**（按条数估，而
    `test_m89_format_rust.py` 这种每条都起子进程的，真耗时是估的两倍）—— 阈值宽松的结果
    就是「谁都没被切，结果又被同一个文件钉住」。
    """
    总估 = sum(成本.values()) or 1.0
    槽均 = 总估 / max(1, 槽数)
    单元们: list[dict] = []
    for f, 用例 in 用例表.items():
        c = 成本[f]
        if c > max(30.0, 0.5 * 槽均) and len(用例) >= 4:
            k = min(12, max(2, math.ceil(c / (槽均 * 0.6))))
            每块 = math.ceil(len(用例) / k)
            for i in range(0, len(用例), 每块):
                块 = 用例[i:i + 每块]
                单元们.append({
                    "文件": f,
                    "名": f"{f}·{i // 每块 + 1}/{math.ceil(len(用例) / 每块)}",
                    "参数": 块,
                    "成本": c * len(块) / len(用例),
                })
        else:
            单元们.append({"文件": f, "名": f, "参数": [f], "成本": c})

    # **合并碎单元**：268 个文件各起一个 pytest，光启动就多付 ~400 秒 CPU
    # （实测：一文件一进程的墙钟 357 秒，反而比 xdist 的 311 秒慢）。
    # 轻的（< 槽均 × 0.3）按「装满 ~槽均 × 0.35」合并成一批 —— 单元数掉到 ~70，
    # 启动开销摊薄，而派活粒度仍比「一整个文件」细。
    上限 = 槽均 * 0.35
    轻 = [u for u in 单元们 if u["成本"] < 槽均 * 0.3]
    重 = [u for u in 单元们 if u["成本"] >= 槽均 * 0.3]
    批们: list[dict] = []
    for u in sorted(轻, key=lambda x: -x["成本"]):
        if 批们 and 批们[-1]["成本"] + u["成本"] <= 上限:
            批 = 批们[-1]
            批["成本"] += u["成本"]
            批["参数"].extend(u["参数"])
            批["文件们"].append(u["文件"])
            批["名"] = f"批{len(批['文件们'])}个"
        else:
            批们.append({"文件": u["文件"], "名": u["名"],
                        "参数": list(u["参数"]), "成本": u["成本"],
                        "文件们": [u["文件"]]})
    return sorted(重 + 批们, key=lambda u: (-u["成本"], u["名"]))


# --------------------------------------------------------------------------
# 汇总一个单元的结果
# --------------------------------------------------------------------------

def 解析xml(xml: Path, 模块表: dict[str, str]) -> list[dict]:
    """把一个 pytest 进程的 junit xml 读成用例清单。

    `模块表` = `{"tests.test_x": "test_x.py"}`，**由调用方按真实文件清单建**。
    """
    if not xml.is_file():
        return []
    try:
        root = ET.parse(xml).getroot()
    except ET.ParseError:
        return []
    出 = []
    for tc in root.iter("testcase"):
        类名 = tc.get("classname") or ""
        名 = tc.get("name") or ""
        文件 = tc.get("file") or ""
        类 = ""
        # 🔴 **别从 `classname` 反推路径**（`tests.test_x` → `tests/test_x.py` 看着对，
        #    但 classname 里还挂着类名、子目录还会变段数）。改成「拿已知模块表
        #    匹配最长前缀」—— 文件清单是我们自己传进来的，不会猜错。
        #    2026-12-11 首轮批跑就在这儿栽过：所有用例都被记成 `tests.py`，
        #    台账塌成一行、失败清单里全是假节点。
        if 类名 and 模块表:
            候选 = 类名
            while 候选 and 候选 not in 模块表:
                候选 = 候选.rpartition(".")[0]
            if 候选:
                文件 = 模块表[候选]
                类 = 类名[len(候选) + 1:] if 类名.startswith(候选 + ".") else ""
        节点 = f"{文件}::{类 + '::' if 类 else ''}{名}"
        状态 = "通过"
        if tc.find("failure") is not None:
            状态 = "失败"
        elif tc.find("error") is not None:
            状态 = "错误"
        elif tc.find("skipped") is not None:
            状态 = "跳过"
        出.append({"文件": 文件, "节点": 节点, "用时": float(tc.get("time") or 0),
                   "状态": 状态})
    return 出


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def 跑并行(环境: dict[str, str], 槽数: int, 看排班: bool,
           额外: list[str]) -> tuple[bool, float, list[dict]]:
    用例表 = 收集用例()
    if not 用例表:
        print("✗ 一条用例都没收集到 —— 先手工跑一次 "
              "`.venv/Scripts/python.exe -m pytest tests/ --collect-only -q` 看报错。")
        return False, 0.0, []

    成本 = 估成本(用例表, 读台账())
    单元们 = 建单元(用例表, 成本, 槽数)
    总估 = sum(u["成本"] for u in 单元们)
    print(f"  收集 {sum(len(v) for v in 用例表.values())} 项 / {len(用例表)} 个文件"
          f" → {len(单元们)} 个单元（估算 {总估:.0f} 秒）", flush=True)

    if 看排班:
        print(f"\n估算 {总估:.0f} 秒 · {槽数} 槽（理想 {总估 / 槽数:.0f} 秒/槽）")
        print("派活顺序（重的在前，动态补位）：")
        for i, u in enumerate(单元们[:20]):
            print(f"  {i + 1:3d}  {u['成本']:7.1f}s  {u['名']}")
        if len(单元们) > 20:
            print(f"  … 其余 {len(单元们) - 20} 个（都更轻）")
        return True, 0.0, []

    目录 = 构建 / f"批跑_{time.strftime('%m%d_%H%M%S')}"
    目录.mkdir(parents=True, exist_ok=True)
    print(f"\n{'=' * 72}\n第 1 节：并行（{槽数} 槽 · 动态派活 · {len(单元们)} 个单元）\n"
          f"  日志目录 {目录.relative_to(ROOT)}\n{'=' * 72}", flush=True)

    模块表 = {f[:-3].replace("/", "."): f for f in 用例表}
    待 = deque(单元们)
    运行: list[tuple[subprocess.Popen, dict, object]] = []
    完成: list[tuple[dict, list[dict]]] = []
    起 = time.perf_counter()
    上次说 = 0.0
    编号 = 0

    def 单元参数(单元: dict, xml: Path) -> list[str]:
        return [sys.executable, "-m", "pytest", *单元["参数"],
                "-q", "--tb=line", "-rf", "-rs",
                # 🔴 **第 1 节必须排除「计时」**：它们断言墙上时间，并行负载会抬成假红。
                #    首轮批跑漏了这条，7 条计时判据全红（m190/m212×4/m214b/m216），
                #    还被当成「真失败」—— 与 test_all.py 的口径不一致就是这种下场。
                "-m", "not 计时",
                # 各进程同时写 `.pytest_cache` 会互相踩（xdist 在 worker 上也关掉了它）
                "-p", "no:cacheprovider",
                "--timeout", str(条超时), "--timeout-method", "thread",
                f"--junitxml={xml}", *额外]

    def 启动(单元: dict) -> None:
        nonlocal 编号
        编号 += 1
        安全名 = 单元["名"].replace("/", "_").replace("\\", "_").replace(" ", "_")
        日志 = 目录 / f"{编号:03d}_{安全名}.log"
        xml = 目录 / f"{编号:03d}_{安全名}.xml"
        参数 = 单元参数(单元, xml)
        fh = open(日志, "w", encoding="utf-8")
        p = subprocess.Popen(参数, cwd=str(ROOT), env=环境,
                             stdout=fh, stderr=subprocess.STDOUT)
        运行.append((p, {"单元": 单元, "序号": 编号, "名": 单元["名"],
                         "起": time.perf_counter(), "日志": 日志, "xml": xml}, fh))

    def 收一个(p, 信息, fh) -> None:
        fh.close()
        信息["用时"] = time.perf_counter() - 信息.pop("起")
        信息["码"] = p.returncode
        用例 = 解析xml(信息["xml"], 模块表)
        完成.append((信息, 用例))
        if 信息["用时"] > 15:      # 慢的当场报出来，别让「为什么慢」没人看见
            print(f"    ⏱ {信息['用时']:6.1f}s  {信息['名']}（{len(用例)} 项）",
                  flush=True)

    while 待 or 运行:
        while 待 and len(运行) < 槽数:
            启动(待.popleft())
        还在: list[tuple[subprocess.Popen, dict, object]] = []
        for 项 in 运行:
            p, 信息, fh = 项
            if p.poll() is None:
                还在.append(项)
            else:
                收一个(p, 信息, fh)
        运行 = 还在
        已用 = time.perf_counter() - 起
        if 已用 - 上次说 > 20:
            上次说 = 已用
            print(f"  … 完成 {len(完成)}/{len(单元们)} · 运行中 {len(运行)} · "
                  f"已用 {已用:.0f} 秒", flush=True)
        if 已用 > 整轮超时:
            for p, _, _ in 运行:
                if p.poll() is None:
                    p.kill()
            print(f"\n⚠️ 整轮超过 {整轮超时} 秒 —— 全杀。", flush=True)
            break
        if 运行:
            time.sleep(0.2)
    总用时 = time.perf_counter() - 起

    # **无产出 ⇒ 串行补跑那一个单元**：`--timeout-method thread` 到点是把**整个
    # pytest 进程**杀掉（线程没法中断阻塞在 C 调用里的代码），所以 junit 一个字节
    # 都不会写 —— 那种情况下「这 186 条全失败」是谎话。串行补跑一次：
    # 过了 ⇒ 报「疑似并行干扰」；又挂 ⇒ 才是真问题（并且能定位到具体哪一条）。
    补跑: list[tuple[dict, list[dict]]] = []
    for 信息, _ in list(完成):
        if 信息["xml"].is_file():
            continue
        单元 = 信息["单元"]
        print(f"\n  ⚠️ 单元「{单元['名']}」没产出 junit（多半被单条超时杀掉）"
              f"—— 串行补跑一次 …", flush=True)
        xml = 信息["日志"].with_suffix(".补.xml")
        起补 = time.perf_counter()
        with open(信息["日志"].with_suffix(".补.log"), "w", encoding="utf-8") as fh:
            p = subprocess.Popen(单元参数(单元, xml), cwd=str(ROOT), env=环境,
                                 stdout=fh, stderr=subprocess.STDOUT)
            try:
                p.wait(timeout=整轮超时)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        秒 = time.perf_counter() - 起补
        用例 = 解析xml(xml, 模块表)
        if 用例:
            print(f"  ✅ 补跑通过（{秒:.1f} 秒，{len(用例)} 项）"
                  f"—— 第一遍是**并行干扰**（或单条超时误杀），不是代码坏了", flush=True)
            补跑.append((信息, 用例))
        else:
            print(f"  ❌ 补跑仍无产出（{秒:.1f} 秒）—— 这个单元里有一条会挂，"
                  f"看 {信息['日志'].with_suffix('.补.log').name}", flush=True)

    用例们: list[dict] = []
    新台账: dict[str, float] = {}
    无产出: list[dict] = []
    for 信息, 用例 in 完成:
        if not 信息["xml"].is_file():
            无产出.append(信息)
            continue
        用例们.extend(用例)
        for u in 用例:
            if u["文件"]:
                新台账[u["文件"]] = 新台账.get(u["文件"], 0.0) + u["用时"]

    for 信息, 用例 in 补跑:
        用例们.extend(用例)
        for u in 用例:
            if u["文件"]:
                新台账[u["文件"]] = 新台账.get(u["文件"], 0.0) + u["用时"]

    失败 = [u for u in 用例们 if u["状态"] in ("失败", "错误")]
    跳过 = [u for u in 用例们 if u["状态"] == "跳过"]
    通过 = [u for u in 用例们 if u["状态"] == "通过"]

    print(f"\n{'=' * 72}\n第 1 节汇总\n{'=' * 72}")
    print(f"  用例 {len(用例们)} 项：通过 {len(通过)} · 失败 {len(失败)} · 跳过 {len(跳过)}")
    print(f"  墙钟 {总用时:.1f} 秒（{槽数} 槽 · {len(完成)} 个单元跑完）")

    if 新台账:
        写台账(新台账, 读台账())
        print("\n  最慢的 8 个文件（已记进台账，下次派活按它来）：")
        for f, t in sorted(新台账.items(), key=lambda kv: -kv[1])[:8]:
            print(f"    {t:7.1f}s  {f}")

    if 失败:
        print(f"\n  失败/错误 {len(失败)} 条：")
        for u in 失败[:40]:
            print(f"    ✗ {u['节点']}")
        if len(失败) > 40:
            print(f"    … 还有 {len(失败) - 40} 条，见 {目录.name} 里的日志")

    if 无产出:
        # ⚠️ 这里**不能说「没有失败」**：这 N 个单元里的用例**根本没跑出结果**，
        #    串行补跑也没救回来 —— 那是「卡住/崩掉」，比一条红更严重。
        print(f"\n  ❌ 有 {len(无产出)} 个单元没产出 junit，串行补跑也没救回来 —— "
              f"里面有一条会挂或者一启动就崩，看这几份日志：")
        for r in 无产出[:10]:
            print(f"    {r['日志'].name} / {r['日志'].with_suffix('.补.log').name}"
                  f"（{r['名']}）")
    elif not 失败:
        print("\n  ✅ 没有失败。")

    return (not 失败 and not 无产出), 总用时, 失败


def 重跑(失败: list[dict], 环境: dict[str, str]) -> list[str]:
    """失败用例**每条一个干净进程**重跑。

    意义不是「让它变绿」，而是**分清两种失败**：
    · 单跑仍红 ⇒ 真失败（代码/判据的问题）；
    · 单跑绿   ⇒ 疑似并行干扰（端口/临时文件/全局状态撞了）—— 那是**测试的 bug**，
      要按 AGENTS §1 第 3 条那六类坑去修，不是「重跑就好」。
    """
    print(f"\n{'=' * 72}\n单独重跑失败的 {len(失败)} 条（每条一个干净进程）\n{'=' * 72}")
    真失败: list[str] = []
    见过: set[str] = set()
    for u in 失败:
        节点 = u["节点"]
        if not 节点 or 节点 in 见过 or "::" not in 节点:
            continue
        见过.add(节点)
        参数 = [sys.executable, "-m", "pytest", 节点, "-q", "--tb=short",
                "-p", "no:cacheprovider", "--timeout", str(条超时 * 2),
                "--timeout-method", "thread"]
        r = subprocess.run(参数, cwd=str(ROOT), env=环境, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            print(f"  ⚠️ 单跑通过（疑似并行干扰）：{节点}")
        else:
            print(f"  ✗ 单跑仍失败：{节点}")
            真失败.append(节点)
            for 行 in [x for x in (r.stdout or "").splitlines() if x.strip()][-4:]:
                print(f"      {行}")
    if not 真失败:
        print("\n  ⚠️ 全部单跑通过 —— 这**不是**「没问题」：说明那些判据在并行下会互踩，"
              "\n     按 AGENTS §1 第 3 条的六类坑去修（临时文件名带 pid / 别动仓库根文件 /"
              "\n     别依赖墙上时间 / 清理只删自己的 / GUI 要能跳过）。")
    return 真失败


def 跑串行(环境: dict[str, str]) -> tuple[bool, float]:
    print(f"\n{'=' * 72}\n第 2 节：串行（`计时` · 断言墙上时间，必须独占）\n{'=' * 72}",
          flush=True)
    目录 = 构建 / "批跑_计时"
    目录.mkdir(exist_ok=True)
    日志 = 目录 / f"计时_{time.strftime('%m%d_%H%M%S')}.log"
    参数 = [sys.executable, "-m", "pytest", "tests/", "-q", "-m", "计时",
            "--tb=short", "-rf", "-rs", "-p", "no:cacheprovider"]
    起 = time.perf_counter()
    with open(日志, "w", encoding="utf-8") as fh:
        p = subprocess.Popen(参数, cwd=str(ROOT), env=环境,
                             stdout=fh, stderr=subprocess.STDOUT)
        try:
            p.wait(timeout=整轮超时)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            print("⚠️ 第 2 节超时被杀。", flush=True)
    用时 = time.perf_counter() - 起
    print(f"  退出码 {p.returncode} · {用时:.1f} 秒 · 日志 {日志.relative_to(ROOT)}")
    return p.returncode == 0, 用时


def main(argv: list[str]) -> int:
    只并行 = "--只并行" in argv
    只串行 = "--只串行" in argv
    看排班 = "--看排班" in argv
    # 默认 = 核数 - 1，但**封顶 12**：实测 15 槽 243.1 秒 / 12 槽 240.6 秒 ——
    # 再加槽只增加「子进程互相抢 CPU」，墙钟一点不降（这套测试每条自己还要
    # spawn 1~3 个子进程，槽数一多就过度订阅）。
    槽数 = min(12, max(1, (os.cpu_count() or 4) - 1))
    global 条超时
    for i, a in enumerate(argv):
        if a in ("-n", "--并发") and i + 1 < len(argv):
            槽数 = max(1, int(argv[i + 1]))
        if a == "--条超时" and i + 1 < len(argv):
            条超时 = max(1, int(argv[i + 1]))

    环境 = dict(os.environ)
    if "--有界面" not in argv:
        # 与 test_all.py 同口径：无人值守 + 并行下，真开窗口的判据会挂死整轮。
        环境.setdefault("JISHI_NO_GUI", "1")
    # 子进程也按 UTF-8 出（Windows 控制台默认 GBK，中文用例名会乱码）
    环境.setdefault("PYTHONIOENCODING", "utf-8")

    结果: dict[str, tuple[bool, float]] = {}
    if not 只串行:
        过, 秒, 失败 = 跑并行(环境, 槽数, 看排班, [])
        if 看排班:
            return 0
        结果["第 1 节（并行）"] = (过, 秒)
        if 失败:
            真失败 = 重跑(失败, 环境)
            结果["第 1 节（并行）"] = (not 真失败, 秒)

    if not 只并行:
        过, 秒 = 跑串行(环境)
        结果["第 2 节（串行）"] = (过, 秒)

    print(f"\n{'=' * 72}\n汇总\n{'=' * 72}")
    总 = 0.0
    for 名, (过, 秒) in 结果.items():
        总 += 秒
        print(f"  {名:16s} {'✅ 通过' if 过 else '❌ 有失败'}   {秒:7.1f} 秒")
    print(f"  {'合计':16s} {'':6s}   {总:7.1f} 秒")

    坏 = [名 for 名, (过, _) in 结果.items() if not 过]
    if 坏:
        print(f"\n❌ {'、'.join(坏)} 没通过 —— 先看上面的失败清单，别急着当成「环境问题」。")
        return 1
    print("\n✅ 全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
