# -*- coding: utf-8 -*-
"""测试重复覆盖候选 + 退役台账对账（M345，`tools/audit_tests.py` 的扩展）。

## 为什么要它（用户 2026-12-25 的想法 ①）

> 「需要建立一个机制，需要对比现有的测试条目，如果之后的测试条目已经可以覆盖
> 之前的测试条目所测试的功能，是可以考虑去掉之前的测试的。」

**语义级「这条覆盖了那条」机器判断不了**（同名的两个测试可能喂不同数据、测不同分支）。
所以这里做**可签字的候选机制**：

1. 机器只报**高置信线索**（同文件同名重复定义 / 跨文件同体 / 共享长片段），给出
   `文件:行:用例`；删不删仍是人判（过 `docs/测试退役流程.md` 三问）；
2. 每次删/清理都要在 `tests/退役台账.json` 记一笔：**退役用例的替代判据必须在**、
   **退役的不该还定义着**、**清理过的重复定义只剩 1 份** —— 由本模块对账。

⚠️ 只报告、不删。删测试是判断，不是脚本能替人做的决定。
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
台账路径 = TESTS / "退役台账.json"


def 查_重复候选(文件们: list[Path], 读文件) -> dict:
    """三类信号：同文件同名重复定义 / 跨文件同体 / 跨文件共享长片段。"""
    出 = {"同名重复定义": [], "跨文件同体": [], "共享长片段": []}
    体内 = defaultdict(list)
    片段 = defaultdict(list)

    for p in 文件们:
        源 = 读文件(p)
        try:
            树 = ast.parse(源)
        except SyntaxError:
            continue
        行们 = 源.splitlines()
        同名 = defaultdict(list)
        for 节点 in 树.body:
            if isinstance(节点, (ast.FunctionDef, ast.AsyncFunctionDef)):
                同名[节点.name].append(节点)
                if 节点.name.startswith("test_"):
                    start = min([d.lineno for d in 节点.decorator_list] + [节点.lineno])
                    seg = "\n".join(行们[start - 1:节点.end_lineno])
                    norm = re.sub(r"#.*", "", seg)
                    norm = re.sub(r'"""[\s\S]*?"""', '""', norm)
                    norm = re.sub(r"'''[\s\S]*?'''", "''", norm)
                    norm = re.sub(r"\s+", " ", norm).strip()
                    if len(norm) > 80:
                        h = hashlib.sha1(norm.encode("utf-8")).hexdigest()
                        体内[h].append((p.name, 节点.name, 节点.lineno))
        for 名, 节点们 in 同名.items():
            if len(节点们) > 1:
                for 早 in 节点们[:-1]:
                    出["同名重复定义"].append({
                        "文件": p.name, "用例": 名,
                        "死行": 早.lineno, "绑定行": 节点们[-1].lineno,
                    })
        for 节点 in ast.walk(树):
            if isinstance(节点, ast.Constant) and isinstance(节点.value, str):
                v = 节点.value.strip()
                if len(v) >= 120 and "\n" in v:
                    h = hashlib.sha1(v.encode("utf-8")).hexdigest()
                    片段[h].append((p.name, 节点.lineno, v[:60].replace("\n", "\\n")))

    出["跨文件同体"] = [v for v in 体内.values() if len({x[0] for x in v}) > 1]
    出["共享长片段"] = [v for v in 片段.values() if len({x[0] for x in v}) > 1]
    return 出


def 读退役台账() -> dict:
    if not 台账路径.is_file():
        return {"说明": "", "退役用例": [], "死代码清理": []}
    try:
        d = json.loads(台账路径.read_text(encoding="utf-8"))
    except Exception:                                    # noqa: BLE001
        return {"说明": "(台账读不出来，先查 JSON)", "退役用例": [], "死代码清理": []}
    d.setdefault("退役用例", [])
    d.setdefault("死代码清理", [])
    return d


def _顶层函数名(文件: Path, 读文件) -> list[str]:
    try:
        树 = ast.parse(读文件(文件))
    except SyntaxError:
        return []
    return [n.name for n in 树.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def 查_台账(台账: dict, 读文件) -> list[str]:
    """对账：退役的不该还在、替代的必须在、死代码清理过的只剩 1 份。"""
    问题: list[str] = []
    for 项 in 台账.get("退役用例", []):
        标 = 项.get("标识", "")
        文件, _, 名 = 标.partition("::")
        p = ROOT / 文件
        if not p.is_file():
            问题.append(f"退役用例的文件不在了：{标}")
        elif 名 in _顶层函数名(p, 读文件):
            问题.append(f"退役用例还在被定义：{标}")
        if not 项.get("替代"):
            问题.append(f"退役用例没写替代判据：{标}")
        for 替 in 项.get("替代", []):
            文件2, _, 名2 = 替.partition("::")
            p2 = ROOT / 文件2
            if not p2.is_file() or 名2 not in _顶层函数名(p2, 读文件):
                问题.append(f"替代判据不存在：{替}（登记自 {标}）")
    for 项 in 台账.get("死代码清理", []):
        p = ROOT / 项.get("文件", "")
        if not p.is_file():
            问题.append(f"清理记录的文件不在了：{项.get('文件')}")
            continue
        名 = 项.get("函数", "")
        份数 = _顶层函数名(p, 读文件).count(名)
        if 份数 != 1:
            问题.append(f"{项.get('文件')}::{名} 重复定义应只剩 1 份，现在 {份数} 份")
    return 问题


def 显示_重复(重复: dict) -> None:
    print("=" * 60)
    print("🔁 重复覆盖候选（M345 · 只报告，删要走退役流程 + 台账）")
    同名 = 重复.get("同名重复定义", [])
    if 同名:
        print(f"  🔴 同文件同名重复定义 {len(同名)} 处（前一份从未被收集 = 死代码）：")
        for x in 同名:
            print(f"    {x['文件']}:{x['用例']} 前面那份（{x['死行']} 行）被 {x['绑定行']} 行覆盖")
    else:
        print("  ✅ 同文件同名重复定义：0 处")
    同体 = 重复.get("跨文件同体", [])
    print(f"  🔎 跨文件同体候选 {len(同体)} 组（⚠️ 先核对模块级数据/参数化是否不同）：")
    for 组 in 同体[:10]:
        print("    " + " / ".join(f"{f}:{ln}:{n}" for f, n, ln in 组))
    片段 = 重复.get("共享长片段", [])
    print(f"  📎 跨文件共享长片段 {len(片段)} 组（同一段脚本在多个判据里出现）：")
    for 组 in 片段[:6]:
        文件们 = sorted({f for f, _ln, _t in 组})
        print(f"    {len(文件们)} 个文件：{'、'.join(文件们[:5])}  如：{组[0][2][:40]}")
    print()
