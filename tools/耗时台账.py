# -*- coding: utf-8 -*-
"""测试**耗时台账 / 慢榜** —— `tools/test_all.py`、`tools/批跑.py`、`tools/批跑.jsh` 共用一份口径（M347）。

## 口径（三处必须一致）

1. **每文件耗时** = 该文件全部用例的 pytest 三阶段（`setup` + `call` + `teardown`）之和（秒）；
   `0.00` 的文件按 `用例数 × 0.005` 兜底（pytest 在低 verbosity 下藏 <5ms 的先例）。
2. **台账文件**：`build/批跑_耗时.json`（被 `.gitignore` 挡住，不进版本库）—— 结构固定为

       {"说明": "...", "版本": 2, "文件": {"tests/test_x.py": 1.234, ...}}

   写回时**合并**：这次没跑到的文件保留旧值；写失败只提示、不影响测试判据。
3. **慢榜**：按每文件耗时降序取前 8，打印标题和行格式与 `tools/批跑.py` / `tools/批跑.jsh` 逐字一致：

       最慢的 8 个文件（已记进台账，下次派活按它来）：
          94.6s  tests/test_m293_batch_parity.py

   ⚠️ `tools/批跑.jsh` 是自包含的基石脚本（不能 `import` 本模块），那边的同名格式由
   `tests/test_m347_fixture_reuse.py` 钉住与本模块逐字一致；改这里必须两边一起改。
"""

from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: 默认台账路径（与 `批跑.py` / `批跑.jsh` 的 `build/批跑_耗时.json` 同一个文件）
台账默认路径 = ROOT / "build" / "批跑_耗时.json"

#: 台账格式版本（`批跑.py` / `批跑.jsh` 都写 2）
台账版本 = 2

#: pytest 在低 verbosity 的 `--durations` 里藏掉的阈值（秒）—— 0.00 兜底用
藏掉阈值 = 0.005

#: 慢榜标题与条数（三处逐字一致）
慢榜标题 = "  最慢的 8 个文件（已记进台账，下次派活按它来）："
慢榜前 = 8

#: 台账说明文案（`批跑.jsh` 里是同一个字符串；改这里必须两边一起改）
台账说明 = ("tools/批跑.py 与 tools/批跑.jsh 共用的耗时台账（秒 / 每文件，"
            "按 pytest 三阶段 setup+call+teardown 求和；0.00 的文件按 用例数×0.005 兜底）。"
            "删了不影响跑，只是派活退回按用例条数估。")


def 读台账(路径: Path | None = None) -> dict[str, float]:
    """`{文件名: 上次总秒数}`。文件不存在 / 坏了都当空台账。

    只认**带目录的相对路径**（`tests/test_x.py`）；丢了前缀的垃圾键会使总负载
    算重（首轮批跑踩过），读的时候直接滤掉。
    """
    路径 = Path(路径) if 路径 is not None else 台账默认路径
    try:
        数据 = json.loads(路径.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    文件 = 数据.get("文件") if isinstance(数据, dict) else None
    if not isinstance(文件, dict):
        return {}
    return {str(k).replace("\\", "/"): float(v) for k, v in 文件.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
            and v >= 0 and "/" in str(k)}


def 写台账(路径: Path | None, 新: dict[str, float], 旧: dict[str, float] | None = None,
           条数: dict[str, int] | None = None) -> None:
    """合并写回。这次没跑到的文件保留旧值。

    ⚠️ **0.00 兜底**：文件用例全在 5 毫秒以下时合计可能为 0 —— 按
    `用例数 × 藏掉阈值` 兜底（那是这批数据**至少**要花的时间），否则它在
    派活里会被排到最后。
    """
    路径 = Path(路径) if 路径 is not None else 台账默认路径
    旧 = dict(旧 or {})
    条数 = dict(条数 or {})
    合 = dict(旧)
    for k, v in 新.items():
        数 = 条数.get(k, 0)
        if v <= 0 and 数 > 0:
            v = 数 * 藏掉阈值
        合[str(k).replace("\\", "/")] = float(v)
    try:
        路径.parent.mkdir(parents=True, exist_ok=True)
        路径.write_text(json.dumps({
            "说明": 台账说明,
            "版本": 台账版本,
            "文件": {k: round(v, 3) for k, v in sorted(合.items())},
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    except OSError as e:                                  # 写不进去只提示，不影响判据
        print(f"  ⚠️ 台账写不进去（{e}），下次派活退回按条数估")


def 定点(值: float, 位: int) -> str:
    """四舍五入到 `位` 位小数、**半入远离零**（与 `批跑.py` 的 `定点` / 基石
    `文本.小数位` 给出同一串字符 —— 慢榜的秒数在 `.x5` 边界上三处必须一致）。"""
    return str(Decimal(repr(float(值))).quantize(Decimal(1).scaleb(-位),
                                                  rounding=ROUND_HALF_UP))


def 慢榜行(文件耗时: dict[str, float], 前: int = 慢榜前) -> list[str]:
    """按每文件耗时降序取前 `前` 行（与 `批跑.py` / `批跑.jsh` 的打印行逐字一致）。"""
    return [f"    {定点(t, 1).rjust(7)}s  {f}"
            for f, t in sorted(文件耗时.items(), key=lambda kv: -kv[1])[:前]]


def 打印慢榜(文件耗时: dict[str, float], 前: int = 慢榜前, 打印=print) -> list[str]:
    """打印慢榜（先标题再各行）；返回打印的行，便于判据直接比对。"""
    行们 = 慢榜行(文件耗时, 前)
    if not 行们:
        return []
    打印("")
    打印(慢榜标题)
    for 行 in 行们:
        打印(行)
    return 行们
