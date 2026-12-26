# -*- coding: utf-8 -*-
"""全量测试**批跑**：按用例分单元、动态补位，谁先跑完谁接下一条。

用法（**用虚拟环境里的 python**，系统 python 没装 pytest）：
    .venv/Scripts/python.exe tools/批跑.py              # 两节都跑（并行 + 计时）
    .venv/Scripts/python.exe tools/批跑.py --只并行      # 日常自检
    .venv/Scripts/python.exe tools/批跑.py -n 8         # 改槽数（默认 min(核数-1, 12)）
    .venv/Scripts/python.exe tools/批跑.py --看排班      # 只打印派活顺序（不跑）
    .venv/Scripts/python.exe tools/批跑.py --条超时 30   # 改单条用例超时（默认 180 秒）
    .venv/Scripts/python.exe tools/批跑.py --有界面      # 不设 JISHI_NO_GUI
    .venv/Scripts/python.exe tools/批跑.py --只这些 tests/test_m1_builtins.py …
    .venv/Scripts/python.exe tools/批跑.py --台账 build/x.json --对拍 build/y.json
    .venv/Scripts/python.exe tools/批跑.py --解析 build/x/001_xxx.log   # 只解析一份日志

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

## 🔴 协议：**不再用 junit XML**（M293 换的，基石版靠它才对拍得上）

原来每个单元额外传 `--junitxml=<文件>`，回来解析 XML。M293 要用**基石自己**写一遍
批跑（自举第一步），而基石里**没有 XML 解析器**（`html` 模块是手写子集，不吃 XML）。
所以两头一起换成 **pytest 自己的文本输出**：

    pytest <单元> -vv --tb=line -rfEs --durations=0 -p no:cacheprovider --timeout 180

三样数据来自三个固定位置，全都只靠「行的形状」找，不需要知道用例名：

| 要什么 | 从哪来 | 形状 |
|---|---|---|
| 每用例状态 | 进度行（`-vv` 才有） | `tests/x.py::test_y PASSED     [ 12%]` |
| 每用例耗时 | `slowest durations` 段 | `0.05s call     tests/x.py::test_y` |
| 失败/错误清单 | `short test summary info` 段 | `FAILED tests/x.py::test_y - …` |

四条**踩过才知道**的细节，改协议时别再踩：

1. 🔴 **`-r` 参数只认最后一个**（`action="store"`，不是累加）：写 `-rfE -rs`
   会**只剩 SKIPPED**、失败清单整个消失。要合并就必须写成一个 `-r`：`-rfEs`。
2. 🔴 **`--durations=0` 在 verbosity < 2 时会藏掉 <0.005s 的**（打印
   「N durations < 0.005s hidden」）—— 那样台账里几乎每个文件都是 0。
   所以必须配 `-vv`（不是 `-v`，`-v` 的 verbosity 是 1）。
3. ⚠️ **精度掉了**：`--durations` 只打 2 位小数（junit 是 3 位）。合计比 junit 低
   几个百分点（实测 `test_m1_builtins.py`：0.35 vs 0.38）。台账里出现 0.00 的文件
   按 `用例数 × 0.005` 兜底（那正是 pytest 藏起来的阈值），不让它变成 0。
4. ⚠️ **5 毫秒以下 / 收集错误**：收集错误没有进度行，只在短摘要里留一行
   `ERROR tests/x.py`（**没有 `::`**）—— 所以失败清单要**同时**收短摘要那一段，
   只认进度行会漏掉「整个文件没导进来」这种最严重的情况。

📌 **换协议的直接好处**：文件归属不用再猜了。以前要拿 junit 的 `classname`
（`tests.test_x`）去反查模块表，首轮批跑就在那儿栽过（所有用例都记成 `tests.py`）；
现在进度行里**直接就是相对路径**。

## 三条硬规矩（从 `test_all.py` 继承，别删）

1. **`计时` 一节必须串行**：它断言的是墙上时间，并行负载会把它抬成假红。
2. **`JISHI_NO_GUI=1` 默认开**：真开窗口的判据在无人值守 + 并行下必卡
   （M252 实测：第 1 节 490 秒 → 705 秒、worker 硬崩）。要验 GUI 单独跑那几个文件。
3. **每条用例带 `--timeout`**：卡住的用例判失败、进程继续走，不会让一轮永远停住。

## 与 `tools/批跑.jsh`（基石版）的关系

M293 起有**两份实现**，这一份是**基准**（不删）。两边必须给出同一份排班、
同一份失败清单，判据 `tests/test_m293_batch_parity.py` 盯着。
`--看排班 --对拍 <文件>` 会把「计划」写成 JSON 供逐字比对 —— 加字段时两边一起加。
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from collections import deque
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
构建 = ROOT / "build"

#: 整轮超时（秒）。超过就杀掉 —— 这是「所有进程一起卡住」的最后一道闸。
整轮超时 = 3600

#: 单条用例超时（秒），传给 `--timeout`。
条超时 = 180

#: 没有台账时，一条用例按多少秒估（全量实测 0.7 秒上下；取小一点，
#: 宁可信「它很快」也别把顺序估反 —— 反正派活是动态的，估错只影响先后）。
每条估 = 0.5

#: pytest 在 `--durations` 里藏掉的阈值（秒）。台账兜底要用它。
藏掉阈值 = 0.005


# --------------------------------------------------------------------------
# 定点小工具（**基石侧用 `文本.小数位`，两边必须给出同一串字符**）
# --------------------------------------------------------------------------

def 定点(值: float, 位: int) -> str:
    """`定点(123.45, 1)` → `"123.4"`，四舍五入、**半入远离零**。

    为什么不用 f-string：`f"{x:.1f}"` 走的是 IEEE 的「半入取偶」，
    而基石的 `文本.小数位` 是十进制串上「半入远离零」—— 在 `.05` 这种边界上
    两边会差 1 个字，排班就对拍不上（而台账里的秒数**正好是 0.01 的整数倍**，
    天天踩边界）。这里显式按基石的算法做，逐字一致。
    """
    return str(Decimal(repr(float(值))).quantize(Decimal(1).scaleb(-位),
                                                  rounding=ROUND_HALF_UP))


def 右对齐(串: str, 宽: int) -> str:
    """按**显示宽度**右对齐（数字串宽度 == 字符数，等价于 str.rjust）。"""
    return 串.rjust(宽)


def 规范化(文: str) -> str:
    """行末统一成 `\\n`（`\\r\\n` → `\\n`、裸 `\\r` → `\\n`）。

    ⚠️ **两边都要做**：子进程在 Windows 上把 `\\n` 写成 `\\r\\n`，
    而 `$` 锚点会把行尾的 `\\r` 算进捕获组 —— 那样每条节点名都拖一个 `\\r`，
    台账里全是「同一个文件两个键」。
    """
    return 文.replace("\r\n", "\n").replace("\r", "\n")


# --------------------------------------------------------------------------
# 收集与成本
# --------------------------------------------------------------------------

def 收集用例(目标们: list[str]) -> dict[str, list[str]]:
    """一次 `--collect-only` 拿到**全部 node id**（实测约 7 秒）。

    为什么非要这一步（不是 `glob("test_*.py")`）：

    - **切块要有 node id**：巨型文件按用例切成几块，得知道每一块跑哪些；
    - **成本要按条数估**：按行数估会在「注释多、用例少」的文件上高估、
      在「行数不多、每条都 spawn 子进程」的文件上低估（当年的 `test_cvm.py`
      估 16.6 秒、真跑 300 秒，就是首轮批跑墙钟被钉死的直接原因；该文件已随
      C VM 在 M287 删除，但「按条数估」这条教训照旧）；
    - 顺带把「哪些文件根本没被收集到」也暴露出来。
    """
    参数 = [sys.executable, "-m", "pytest", *目标们, "--collect-only", "-q",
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


def 读台账(路径: Path) -> dict[str, float]:
    """`{文件名: 上次总秒数}`。文件不存在 / 坏了都当空台账（第一次跑就是这样）。"""
    try:
        d = json.loads(路径.read_text(encoding="utf-8"))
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


def 写台账(路径: Path, 新: dict[str, float], 旧: dict[str, float],
           条数: dict[str, int]) -> None:
    """合并写回。没跑到的文件保留旧值（别把台账弄丢）。

    ⚠️ **0.00 兜底**（M293 换协议之后才有）：`--durations` 只打两位小数，
    一个文件的用例全在 5 毫秒以下时合计就是 0.00 —— 而 `估成本` 拿它当成本，
    会被排到最后（成尾部的落单者）。按「用例数 × pytest 藏起来的阈值」兜底，
    这不是拍脑袋：那是这批数据**至少**要花的时间。
    """
    合 = dict(旧)
    for k, v in 新.items():
        数 = 条数.get(k, 0)
        if v <= 0 and 数 > 0:
            v = 数 * 藏掉阈值
        合[k] = v
    路径.parent.mkdir(parents=True, exist_ok=True)
    路径.write_text(json.dumps({
        "说明": "tools/批跑.py 的耗时台账（秒 / 每文件，按 pytest --durations 的"
                "三个阶段求和；0.00 的文件按 用例数×0.005 兜底）。"
                "删了不影响跑，只是派活退回按用例条数估。",
        "版本": 2,
        "文件": {k: round(v, 3) for k, v in sorted(合.items())},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def 估成本(用例表: dict[str, list[str]], 台账值: dict[str, float]) -> dict[str, float]:
    出: dict[str, float] = {}
    for f, 用例 in 用例表.items():
        # ⚠️ 用 `is None` 判、别用 `or`：台账里合法的 0.0 会被 `or` 当成「没有」，
        # 于是刚测准的廉价文件又被按条数重新高估（M293 换协议时踩的）。
        台账 = 台账值.get(f)
        出[f] = 台账 if 台账 is not None else (len(用例) * 每条估 + 0.3)
    return 出


def 建单元(用例表: dict[str, list[str]], 成本: dict[str, float],
           槽数: int) -> list[dict]:
    """把「文件」变成「可派活的单元」—— **巨型文件按用例切块**。

    切块阈值：成本 > max(30 秒, 0.5 × 槽均)。切几块：让每块落在
    「槽均 × 0.6」上下。太碎会多付 pytest 启动（每块 ~1 秒），所以封顶 12 块。

    ⚠️ 阈值压到 0.5 而不是「一个槽均」：**估算永远偏低**（按条数估，而
    `test_m89_format_rust.py` 这种每条都起子进程的，真耗时是估的两倍）—— 阈值宽松的结果
    就是「谁都没被切，结果又被同一个文件钉住」。

    🔴 这一段 `tools/批跑.jsh` 里有一份**逐字对应**的实现（同样的阈值、同样的
    `math.ceil`、同样的排序键）。改这里就要改那边，判据会对拍「排班」。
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
# 解析一个单元的输出（**文本协议的全部规则都在这一个函数里**）
# --------------------------------------------------------------------------

#: 进度行：`tests/x.py::test_y PASSED     [ 12%]`（只有 `-vv` 会打）
#: 🔴 **`(?:\(.*\))?` 这一截不能省**（M293 实测）：`skip` / `xfail` / `xpass`
#: 带原因时，pytest 会把原因**塞在状态和百分比之间** ——
#:   `xxx::test_丁 SKIPPED (故意跳过) [ 75%]`
#: 少了它，这三类用例**整行匹配不上**，于是「跳过 0」、总数少一截，
#: 而失败清单照常（它是短摘要给的），症状特别像「pytest 没跑那几条」。
#: 🔴 **节点名里可以有空格，不能写 `\S*`**（M293 跑全量才撞出来）：
#: 参数化用例的 id 是**实参的文本**，里面空格、括号、`\n` 转义什么都有 ——
#:   `…::test_x[    x = 1\n    x += 5\n-名字 = 值] PASSED [ 10%]`
#: 用 `\S*` 卡到第一个空格就停，整行匹配不上。实测：**4854 行里 648 行不认**
#: （13% 的用例凭空消失，而失败清单照样对得上 —— 全靠下面的「计数核对」才现形）。
#: 尾部锚定（`[ nn%]$`）保证回溯切在正确的位置。
_进度 = re.compile(r"^(.+::.+?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS|RERUN)"
                   r"(?:\s+\([\s\S]*\))?\s+\[\s*\d+%\]\s*$", re.M)
#: 耗时行：`0.05s call     tests/x.py::test_y`（三个阶段各一行）
_耗时 = re.compile(r"^([0-9]+\.[0-9]+)s (setup|call|teardown)\s+(\S.*?)\s*$", re.M)
#: 短摘要里的失败/错误行：`FAILED tests/x.py::test_y - assert …`
_摘要失败 = re.compile(r"^(FAILED|ERROR) ([^\n]+?)(?: - |\s*$)", re.M)
#: 收尾行：`= 1 failed, 4 passed … in 3.46s =` / `no tests ran in 0.01s`
#: ⚠️ **必须带上「计数词」这一截**，不能只找 ` in 3.46s`：被测代码自己的输出里
#: 完全可能有一行 `ran in 3.00s`（收集错误时 pytest 还会原样打印源码行），
#: 那样「被超时杀掉」的单元就会被当成「跑完了」，坏在静默处。
#: 🔴 **`(?:\s*\([0-9:]+\))?` 这一截也不能省**（M293 跑全量才撞出来）：
#: 一轮**超过 60 秒**时 pytest 会在后面多挂一个括号 ——
#:   `563 passed, 5 skipped in 281.02s (0:04:41)`
#: 少了它，整轮慢单元全被判成「没跑到收尾」→ 每个都串行补跑一遍（实测白跑 30 秒起）。
_收尾 = re.compile(r"^=*\s*(?:no tests ran|\d+ [a-z]+(?:, \d+ [a-z]+)*)"
                   r" in [0-9.]+s(?:\s*\([0-9:]+\))?\s*=*\s*$", re.M)
#: 收尾行里的 `N passed` 这种对：用来**核对**我们数出来的条数。
_计数词 = re.compile(r"(\d+) ([a-z]+)")

_状态映射 = {
    "PASSED": "通过", "XPASS": "通过",
    "FAILED": "失败", "ERROR": "错误",
    "SKIPPED": "跳过", "XFAIL": "跳过",
}


#: 「进度行被原因的换行劈成两半」的样子：`…::test_x SKIPPED (要 Windows`（没有 `[ nn%]` 尾巴）
_待续 = re.compile(r"^.+::.+ (?:SKIPPED|XFAIL|XPASS) \([^\n]*$")


def _接续(行们: list[str]) -> list[str]:
    """把「被原因的换行劈开的进度行」拼回来。

    🔴 为什么会有这种行：`skip` / `xfail` / `xpass` 的原因**原样印在进度行里**，
    而原因本身**可以带换行** —— 实测：

        tests/…::test_解开的便携包真能开窗 SKIPPED (要 Windows
        桌面（CI 上是空白，见 CHANGELOG）)                       [  9%]

    不拼回来，这一行就整条丢掉（实测 4854 行里 124 行是这种）。
    只对「带原因的那三种状态」拼，**不碰 `0.05s call …::test_x` 这种耗时行**
    （它也含 `::`、也不以 `]` 结尾，但它是另一类数据）。
    """
    出: list[str] = []
    i = 0
    while i < len(行们):
        行 = 行们[i]
        # ⚠️ **`not 行.endswith("]")` 这一半不能少**：完整的进度行也以 `(` 开头那段
        # 之后还有 `) [ 75%]`，光看 `_待续` 会把它也当成「被劈开的」，
        # 于是把**下一条用例**拼进来 —— 越修越错（第一版就是这么写的）。
        if _待续.search(行) and not 行.rstrip().endswith("]") and i + 1 < len(行们):
            拼 = 行
            j = i + 1
            while j < len(行们) and j <= i + 8:
                拼 = 拼 + " " + 行们[j].strip()
                if 拼.rstrip().endswith("]"):
                    break
                j += 1
            if 拼.rstrip().endswith("]"):
                出.append(拼)
                i = j + 1
                continue
        出.append(行)
        i += 1
    return 出


def _摘要计数(行: str) -> dict[str, int]:
    """从收尾行里读 `N passed / N failed / N skipped / N xfailed / N xpassed / N error`。"""
    出 = {"通过": 0, "失败": 0, "跳过": 0}
    for 数, 词 in _计数词.findall(行):
        n = int(数)
        if 词 in ("passed", "xpassed"):
            出["通过"] += n
        elif 词 in ("failed", "error", "errors"):
            出["失败"] += n
        elif 词 in ("skipped", "xfailed"):
            出["跳过"] += n
    return 出


def 解析报告(文: str) -> dict:
    """把一段 pytest 输出读成 `{"用例", "失败", "结束"}`。

    - `用例`：`[{"文件", "节点", "用时", "状态"}]`（进度行 + 耗时行按节点拼起来）；
    - `失败`：失败/错误的**节点清单**（来自短摘要；含「整个文件收集失败」那种没有
      进度行的 `ERROR tests/x.py`）；
    - `结束`：见到收尾行没有。**没见过 = 这个单元被超时杀了**，一句话都没跑完，
      调用方要串行补跑 —— 这跟「跑完了但有条红」是两回事。

    🔴 **逐行匹配，不是整段套多行模式**（M293）：
    基石侧的 Rust 宿主有**自己的正则引擎**（`rust/src/regex.rs`，手写翻译 + 匹配），
    它**不认内联标志 `(?m)` / `(?i)`**（只支持 `(?:` `(?=` `(?!` `(?P<名>`），
    只有 Python 宿主（直接转 `re`）认。而 `tools/批跑.jsh` 里两版要跑同一份规则 ——
    于是把这四条规则写成「一行一条」的普通模式，两边都按行喂进去。
    四条模式全都 `^` 开头，逐行 `search` 与整段 `(?m)` 等价（这些模式本来也跨不了行）。
    """
    文 = 规范化(文)
    状态们: dict[str, str] = {}
    顺序: list[str] = []
    用时们: dict[str, float] = {}
    失败: list[str] = []
    见过: set[str] = set()
    结束 = False
    计数: dict[str, int] = {}

    for 行 in _接续(文.split("\n")):
        if not 行:
            continue
        # 1) 短摘要里的失败 / 错误行（含收集错误：`ERROR tests/x.py`，没有 `::`）
        if 行.startswith("FAILED ") or 行.startswith("ERROR "):
            m = _摘要失败.search(行)
            if m:
                类, 节点 = m.group(1), m.group(2).strip().replace("\\", "/")
                if 节点 not in 见过:
                    见过.add(节点)
                    失败.append(节点)
                    if 节点 not in 状态们:      # 收集错误：没有进度行
                        顺序.append(节点)
                        状态们[节点] = "失败" if 类 == "FAILED" else "错误"
                continue
        # 2) 进度行：`tests/x.py::test_y PASSED     [ 12%]`
        if 行.endswith("]") and "::" in 行:
            m = _进度.search(行)
            if m:
                节点, 状态 = m.group(1).strip(), m.group(2)
                新态 = _状态映射.get(状态)
                if 新态 is not None:      # RERUN 是 pytest-rerunfailures 才有，本仓库没装
                    if 节点 not in 状态们:
                        顺序.append(节点)
                    状态们[节点] = 新态
                continue
        # 3) 耗时行：`0.05s call     tests/x.py::test_y`（setup / call / teardown 各一行）
        # ⚠️ 先看首字符是不是数字再上正则：日志里绝大多数行都不是耗时行，
        #    每条都过一遍正则是「基线版比 Python 版慢几个百分点」的主要来源（实测 3~4%）。
        if 行[:1].isdigit():
            m = _耗时.search(行)
            if m:
                秒, 节点 = float(m.group(1)), m.group(3).strip()
                用时们[节点] = 用时们.get(节点, 0.0) + 秒
                continue
        # 4) 收尾行：`= 1 failed, 4 passed … in 3.46s =` / `no tests ran in 0.01s`
        if not 结束 and " in " in 行:
            if _收尾.search(行):
                结束 = True
                计数 = _摘要计数(行)

    用例 = [{"文件": 节点.split("::", 1)[0].replace("\\", "/"),
             "节点": 节点,
             "用时": 用时们.get(节点, 0.0),
             "状态": 状态们[节点]} for 节点 in 顺序]
    return {"用例": 用例, "失败": 失败, "结束": 结束, "计数": 计数}


def 计数核对(用例: list[dict], 摘要计数: dict) -> list[str]:
    """把「我们数出来的」和「pytest 自己报的」对一遍，返回不一致的说法。

    🔴 **这条核对是换协议时最值钱的东西**：解析只要漏一类行（M293 就漏过
    `SKIPPED (原因)` 那种），条数就悄悄少一截 —— 而失败清单照样对得上，
    看上去「一切正常」。有这一条，漏行立刻变成一句明晃晃的警告。
    """
    if not 摘要计数:
        return []
    数 = {"通过": 0, "失败": 0, "跳过": 0}
    for u in 用例:
        数[u["状态"]] = 数.get(u["状态"], 0) + 1
    数["失败"] = 数.get("失败", 0) + 数.get("错误", 0)
    出 = []
    for 名 in ("通过", "失败", "跳过"):
        if 数.get(名, 0) != 摘要计数.get(名, 0):
            出.append(f"{名}：解析出来 {数.get(名, 0)} 条，pytest 报 "
                     f"{摘要计数.get(名, 0)} 条")
    return 出


def 单元参数(单元: dict, 额外: list[str]) -> list[str]:
    """一个单元的 pytest 命令行。**两份实现必须一字不差**（协议就靠它）。"""
    return [sys.executable, "-m", "pytest", *单元["参数"],
            # `-vv` 不是「话多」：`--durations=0` 在 verbosity < 2 时会把
            # <0.005s 的耗时**藏起来**，台账就全成 0.00（见文件头第 2 条）。
            # 🔴 **必须关颜色**（M293 被 CI 打红才发现的）：GitHub Actions 的环境里
            #    子进程会带 ANSI 转义 —— 进度行变成 `… <ESC>[32mPASSED`、短摘要变成
            #    `<ESC>[31mFAILED …`，于是**一条都认不出来**（用例 0、失败清单空），
            #    而本机永远复现不了（没有 tty，也就不上色）。
            #    ⇒ 喂给「要解析」的日志一律 `--color=no`。
            "--color=no", "-vv", "--tb=line",
            # 🔴 **只能有一个 `-r`**：它 action="store"，写两个就是后者覆盖前者
            #    （`-rfE -rs` 会让失败清单整个消失）。见文件头第 1 条。
            "-rfEs",
            "--durations=0",
            # 第 1 节必须排除「计时」：它们断言墙上时间，并行负载会抬成假红。
            # 首轮批跑漏了这条，7 条计时判据全红（m190/m212×4/m214b/m216）。
            "-m", "not 计时 and not 重活",
            # 各进程同时写 `.pytest_cache` 会互相踩（xdist 在 worker 上也关掉了它）
            "-p", "no:cacheprovider",
            "--timeout", str(条超时), "--timeout-method", "thread",
            *额外]


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def 跑并行(环境: dict[str, str], 槽数: int, 看排班: bool, 额外: list[str],
           目标们: list[str], 台账路径: Path, 对拍路径: Path | None
           ) -> tuple[bool, float, list[dict], dict]:
    用例表 = 收集用例(目标们)
    if not 用例表:
        print("✗ 一条用例都没收集到 —— 先手工跑一次 "
              "`.venv/Scripts/python.exe -m pytest tests/ --collect-only -q` 看报错。")
        return False, 0.0, [], {}

    成本 = 估成本(用例表, 读台账(台账路径))
    单元们 = 建单元(用例表, 成本, 槽数)
    总估 = sum(u["成本"] for u in 单元们)
    项数 = sum(len(v) for v in 用例表.values())
    print(f"  收集 {项数} 项 / {len(用例表)} 个文件"
          f" → {len(单元们)} 个单元（估算 {定点(总估, 0)} 秒）", flush=True)

    # ⚠️ 成本**不四舍五入**：`--看排班 --对拍` 的两份 JSON 要逐字比，
    # 而 Python 的 `round` 是半入取偶、基石的 `数学.四舍五入` 是半入远离零 ——
    # 一旦在边界上就差出 0.001。原样给浮点，两边算出来的位模式本来就是同一个。
    计划 = {"计划": [u["名"] for u in 单元们],
            "成本": [u["成本"] for u in 单元们],
            "项数": 项数, "文件数": len(用例表), "单元数": len(单元们)}

    if 看排班:
        print(f"\n估算 {定点(总估, 0)} 秒 · {槽数} 槽"
              f"（理想 {定点(总估 / 槽数, 0)} 秒/槽）")
        print("派活顺序（重的在前，动态补位）：")
        for i, u in enumerate(单元们[:20]):
            print(f"  {右对齐(str(i + 1), 3)}  {右对齐(定点(u['成本'], 1), 7)}s  {u['名']}")
        if len(单元们) > 20:
            print(f"  … 其余 {len(单元们) - 20} 个（都更轻）")
        if 对拍路径:
            对拍路径.parent.mkdir(parents=True, exist_ok=True)
            对拍路径.write_text(json.dumps(计划, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        return True, 0.0, [], 计划

    # 目录名带 pid：两个批跑同时跑（判据里就是）不会互相覆盖日志 ——
    # AGENTS §1 第 3 条那六类坑里的第 ① 条。
    目录 = 构建 / f"批跑_{time.strftime('%m%d_%H%M%S')}_{os.getpid()}"
    目录.mkdir(parents=True, exist_ok=True)
    print(f"\n{'=' * 72}\n第 1 节：并行（{槽数} 槽 · 动态派活 · {len(单元们)} 个单元）\n"
          f"  日志目录 {目录.relative_to(ROOT)}\n{'=' * 72}", flush=True)

    待 = deque(单元们)
    运行: list[tuple[subprocess.Popen, dict, object]] = []
    完成: list[tuple[dict, dict]] = []
    起 = time.perf_counter()
    上次说 = 0.0
    编号 = 0

    def 启动(单元: dict) -> None:
        nonlocal 编号
        编号 += 1
        安全名 = 单元["名"].replace("/", "_").replace("\\", "_").replace(" ", "_")
        日志 = 目录 / f"{编号:03d}_{安全名}.log"
        参数 = 单元参数(单元, 额外)
        fh = open(日志, "w", encoding="utf-8")
        p = subprocess.Popen(参数, cwd=str(ROOT), env=环境,
                             stdout=fh, stderr=subprocess.STDOUT)
        运行.append((p, {"单元": 单元, "序号": 编号, "名": 单元["名"],
                         "起": time.perf_counter(), "日志": 日志}, fh))

    def 收一个(p, 信息, fh) -> None:
        fh.close()
        信息["用时"] = time.perf_counter() - 信息.pop("起")
        信息["码"] = p.returncode
        全文 = 读文本(信息["日志"])
        报告 = 解析报告(全文)
        if not 报告["结束"] and "unrecognized arguments" in 全文:
            # 最常见的成因：跑 pytest 的那个解释器里**没装 pytest-timeout**
            # （`--timeout` 是它给的参数）。CI 上少装一个包 = 每个单元一启动就退码 4，
            # 症状是「用例 0、失败清单空」，看日志的人不该再猜一遍（M293 连红两轮）。
            print(f"    ⚠️ 「{信息['名']}」的子 pytest 不认某个参数（多半没装 "
                  f"pytest-timeout）：{信息['日志'].name}", flush=True)
        完成.append((信息, 报告))
        if 信息["用时"] > 15:      # 慢的当场报出来，别让「为什么慢」没人看见
            print(f"    ⏱ {信息['用时']:6.1f}s  {信息['名']}"
                  f"（{len(报告['用例'])} 项）", flush=True)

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
    # pytest 进程**杀掉（线程没法中断阻塞在 C 调用里的代码），所以一行收尾都不会写 ——
    # 那种情况下「这 186 条全失败」是谎话。串行补跑一次：
    # 过了 ⇒ 报「疑似并行干扰」；又挂 ⇒ 才是真问题（并且能定位到具体哪一条）。
    补跑: list[tuple[dict, dict]] = []
    for 信息, 报告 in list(完成):
        if 报告["结束"]:
            continue
        单元 = 信息["单元"]
        print(f"\n  ⚠️ 单元「{单元['名']}」没跑到收尾（多半被单条超时杀掉）"
              f"—— 串行补跑一次 …", flush=True)
        补日志 = 信息["日志"].with_suffix(".补.log")
        起补 = time.perf_counter()
        with open(补日志, "w", encoding="utf-8") as fh:
            p = subprocess.Popen(单元参数(单元, 额外), cwd=str(ROOT),
                                 env=环境, stdout=fh, stderr=subprocess.STDOUT)
            try:
                p.wait(timeout=整轮超时)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        秒 = time.perf_counter() - 起补
        报告 = 解析报告(读文本(补日志))
        if 报告["结束"]:
            print(f"  ✅ 补跑跑到收尾（{秒:.1f} 秒，{len(报告['用例'])} 项）"
                  f"—— 第一遍是**并行干扰**（或单条超时误杀），不是代码坏了", flush=True)
            补跑.append((信息, 报告))
        else:
            print(f"  ❌ 补跑仍没收尾（{秒:.1f} 秒）—— 这个单元里有一条会挂，"
                  f"看 {补日志.name}", flush=True)

    用例们: list[dict] = []
    新台账: dict[str, float] = {}
    条数: dict[str, int] = {}
    无产出: list[dict] = []
    计数不符: list[dict] = []
    # 🔴 **条数以收尾行（pytest 自己报的）为准**，逐条状态只是「尽力而为」：
    #    被测程序里有**往真 stdout 泄漏**的（HTTP 服务线程打 traceback），
    #    那几行会插进进度行中间，把一条进度行劈成两半 —— 实测 4854 行里 1 行劈开。
    #    劈开的那一条我们能看见收尾行、能看见耗时行，就是数不出状态。
    #    ⇒ 数字用 pytest 的，逐条清单用来铺台账；两者不一致就报一句（不让它静默）。
    总数 = {"用例": 0, "通过": 0, "失败": 0, "跳过": 0}
    for 信息, 报告 in 完成 + 补跑:
        if not 报告["结束"]:
            无产出.append(信息)
            continue
        用例们.extend(报告["用例"])
        计数 = 报告.get("计数") or {}
        差 = 计数核对(报告["用例"], 计数)
        if 差:
            计数不符.append({"单元": 信息["名"], "差": 差})
        if 计数:
            总数["通过"] += 计数.get("通过", 0)
            总数["失败"] += 计数.get("失败", 0)
            总数["跳过"] += 计数.get("跳过", 0)
            总数["用例"] += sum(计数.values())
        else:                      # 没有收尾行就走不到这里，纯粹兜底
            总数["用例"] += len(报告["用例"])
            for u in 报告["用例"]:
                总数["通过" if u["状态"] == "通过" else
                     ("跳过" if u["状态"] == "跳过" else "失败")] += 1
        for u in 报告["用例"]:
            if u["文件"]:
                新台账[u["文件"]] = 新台账.get(u["文件"], 0.0) + u["用时"]
                条数[u["文件"]] = 条数.get(u["文件"], 0) + 1
    # 失败清单是**短摘要**给的（含收集错误），不是从用例状态里挑的 ——
    # 后者看不见「整个文件没导进来」。去重、排序 ⇒ 与完成先后无关（可对拍）。
    失败节点 = sorted({n for _, r in 完成 + 补跑 for n in r["失败"]})

    print(f"\n{'=' * 72}\n第 1 节汇总\n{'=' * 72}")
    print(f"  用例 {总数['用例']} 项：通过 {总数['通过']} · 失败 {len(失败节点)}"
          f" · 跳过 {总数['跳过']}")
    print(f"  墙钟 {定点(总用时, 1)} 秒（{槽数} 槽 · {len(完成)} 个单元跑完）")

    if 新台账:
        写台账(台账路径, 新台账, 读台账(台账路径), 条数)
        print("\n  最慢的 8 个文件（已记进台账，下次派活按它来）：")
        for f, t in sorted(新台账.items(), key=lambda kv: -kv[1])[:8]:
            print(f"    {t:7.1f}s  {f}")

    if 失败节点:
        print(f"\n  失败/错误 {len(失败节点)} 条：")
        for n in 失败节点[:40]:
            print(f"    ✗ {n}")
        if len(失败节点) > 40:
            print(f"    … 还有 {len(失败节点) - 40} 条，见 {目录.name} 里的日志")

    if 无产出:
        # ⚠️ 这里**不能说「没有失败」**：这 N 个单元里的用例**根本没跑出结果**，
        #    串行补跑也没救回来 —— 那是「卡住/崩掉」，比一条红更严重。
        print(f"\n  ❌ 有 {len(无产出)} 个单元没跑到收尾，串行补跑也没救回来 —— "
              f"里面有一条会挂或者一启动就崩，看这几份日志：")
        for r in 无产出[:10]:
            print(f"    {r['日志'].name} / {r['日志'].with_suffix('.补.log').name}"
                  f"（{r['名']}）")
    elif not 失败节点:
        print("\n  ✅ 没有失败。")

    if 计数不符:
        # 条数**已经按 pytest 自己报的校正过**，所以这里不改结论 —— 但要吵一句：
        # 少量 = 被测程序往 stdout 泄漏、把进度行劈了（已知，无害）；
        # 大面积 = 协议变了（pytest 换了输出形状），那才是真事。
        严重 = "⚠️" if len(计数不符) * 5 < len(完成) else "❌"
        话 = "大面积不符，多半是协议变了（pytest 换了输出形状）" if 严重 == "❌" \
            else "多半是被测程序往 stdout 泄漏、把进度行劈开了（条数已按 pytest 报的校正）"
        print(f"\n  {严重} 有 {len(计数不符)} 个单元的逐条状态没数全：{话}")
        for r in 计数不符[:6]:
            print(f"    {r['单元']}：" + "；".join(r["差"]))

    摘要 = {"计划": 计划["计划"], "失败": 失败节点,
            "墙钟": round(总用时, 3), "用例": 总数["用例"],
            "通过": 总数["通过"], "跳过": 总数["跳过"],
            "计数不符": [r["单元"] for r in 计数不符]}
    if 对拍路径:
        对拍路径.parent.mkdir(parents=True, exist_ok=True)
        对拍路径.write_text(json.dumps(摘要, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")

    失败 = [{"节点": n} for n in 失败节点]
    return (not 失败节点 and not 无产出), 总用时, 失败, 摘要


def 读文本(路径: Path) -> str:
    try:
        return 路径.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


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


def 跑串行(环境: dict[str, str], 目标们: list[str]) -> tuple[bool, float]:
    print(f"\n{'=' * 72}\n第 2 节：串行（`计时` · 断言墙上时间，必须独占）\n{'=' * 72}",
          flush=True)
    目录 = 构建 / "批跑_计时"
    目录.mkdir(exist_ok=True)
    日志 = 目录 / f"计时_{time.strftime('%m%d_%H%M%S')}_{os.getpid()}.log"
    参数 = [sys.executable, "-m", "pytest", *目标们, "--color=no", "-q", "-m", "计时 or 重活",
            "--tb=short", "-rfEs", "-p", "no:cacheprovider"]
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
    目标们 = ["tests/"]
    台账路径 = 构建 / "批跑_耗时.json"
    对拍路径: Path | None = None
    global 条超时
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-n", "--并发") and i + 1 < len(argv):
            槽数 = max(1, int(argv[i + 1]))
            i += 2
        elif a == "--条超时" and i + 1 < len(argv):
            条超时 = max(1, int(argv[i + 1]))
            i += 2
        elif a == "--台账" and i + 1 < len(argv):
            台账路径 = ROOT / argv[i + 1]
            i += 2
        elif a == "--对拍" and i + 1 < len(argv):
            对拍路径 = ROOT / argv[i + 1]
            i += 2
        elif a == "--解析" and i + 1 < len(argv):
            # 调试/对拍用：把**一份日志**按同一套规则解析出来，打成 JSON。
            # 判据靠它直接比两版的解析口径（不必真跑一轮）。
            报告 = 解析报告(读文本(ROOT / argv[i + 1]))
            print(json.dumps(报告, ensure_ascii=False, indent=1))
            return 0
        elif a == "--只这些":
            i += 1
            目标们 = []
            while i < len(argv) and not argv[i].startswith("--"):
                目标们.append(argv[i])
                i += 1
            if not 目标们:
                目标们 = ["tests/"]
        else:
            i += 1

    环境 = dict(os.environ)
    if "--有界面" not in argv:
        # 与 test_all.py 同口径：无人值守 + 并行下，真开窗口的判据会挂死整轮。
        环境.setdefault("JISHI_NO_GUI", "1")
    # 子进程也按 UTF-8 出（Windows 控制台默认 GBK，中文用例名会乱码）
    环境.setdefault("PYTHONIOENCODING", "utf-8")

    结果: dict[str, tuple[bool, float]] = {}
    if not 只串行:
        过, 秒, 失败, _ = 跑并行(环境, 槽数, 看排班, [], 目标们, 台账路径, 对拍路径)
        if 看排班:
            return 0
        结果["第 1 节（并行）"] = (过, 秒)
        if 失败:
            真失败 = 重跑(失败, 环境)
            结果["第 1 节（并行）"] = (not 真失败, 秒)

    if not 只并行:
        过, 秒 = 跑串行(环境, 目标们)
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
