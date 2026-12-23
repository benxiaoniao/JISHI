# -*- coding: utf-8 -*-
"""块级作用域违规收集（静态检查用；与运行期共用编译器收集器）。

**为什么单独一个模块**：运行期报 E0301 的规则由编译器 / 树遍历各有一份（共用
`compiler._collect_stmts` 收集出来的 `_块内绑定` / `_块引入`）；静态检查（`checker.py`）
要报**同一个** code/位置/消息，不能另写一套「差不多」的判定。这里直接复用
`compiler._collect_stmts` 与树遍历 `_检查块作用域` 的遍历口径，只是把「遇到第一处
就抛出」改成「把全部违规收集起来」。

口径与树遍历 `interpreter._检查块作用域` 逐条对齐：
- `如果` 每段 / `否则`、`遍历` / `循环` / `当` 体、`尝试` 体 / 每个 `捕获` 体 /
  `最终` 体各是一个块；块里 `令` 出来的**新名字**出块就没了；
- 外层本来就有同名的，块里 `令` 是改外层（A2 口径），不算块引入；
- `全局 X` 声明过的名字不是块引入（M240）；
- 匿名函数 / 推导式 / 函数 / 类体是新的块边界（各走各的）；
- 复合赋值先读旧值；普通 `令 x = …` 会把 `x` 从「已退出」摘掉（重新声明）。
"""

from __future__ import annotations

from typing import Any

from . import ast_nodes as A

__all__ = ["块违规", "收集", "顶层名字们", "块提示"]


def 顶层名字们(program: A.Program) -> list[str]:
    """与运行期 `interpreter.顶层名字们` / Rust `run::顶层名字们` 同一口径。"""
    出: list[str] = []
    for st in program.body:
        if isinstance(st, A.Assign):
            目标 = getattr(st, "target", None)
            if isinstance(目标, A.Name):
                出.append(目标.id)
            elif isinstance(目标, A.TargetList):
                出.extend(n.id for n in getattr(目标, "names", []) or []
                          if isinstance(n, A.Name))
        elif isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
            名 = getattr(st, "name", None)
            if 名:
                出.append(名)
    return sorted({x for x in 出 if not x.startswith("_")})[:12]


def 块提示(name: str, program: A.Program) -> str:
    提示 = (f"「{name}」是在**块里**（循环体 / 如果分支 / 尝试体…）"
            f"`令` 的 —— 它只在那个块里有效（M231 块级作用域）。"
            f"要在块外用它，就在块**之前**先 `令 {name} = …` 声明一下")
    名们 = 顶层名字们(program)
    if 名们:
        提示 += "\n文件里定义过的名字：" + "、".join(名们)
    return 提示


#: 一条违规：(名字, 读取处的 Name 节点)
块违规 = tuple[str, Any]


def 收集(program: A.Program) -> list[块违规]:
    """收集整份程序里所有「读已出块的块级名字」违规（按读取顺序、去重）。"""
    import dataclasses

    from .compiler import MODULE_SCOPE, _Scope, _collect_stmts

    scopes: dict = {}
    root = _Scope(MODULE_SCOPE, "<模块>")
    _collect_stmts(program.body, root, scopes)

    全局名: set[str] = set()
    for sc in scopes.values():
        全局名 |= set(sc.globals)

    活跃: list[set] = []
    已退出: set[str] = set()
    出: list[块违规] = []
    见过: set[tuple[str, int, int]] = set()

    def 查名字(n) -> None:
        if (n.id in 已退出 and n.id not in 全局名
                and not any(n.id in s for s in 活跃)):
            key = (n.id, getattr(n, "line", 1), getattr(n, "col", 1))
            if key not in 见过:
                见过.add(key)
                出.append((n.id, n))

    def 查表达式(e) -> None:
        if e is None:
            return
        if isinstance(e, list):
            for x in e:
                查表达式(x)
            return
        if isinstance(e, A.Name):
            查名字(e)
            return
        if isinstance(e, A.Lambda):
            for d in (getattr(e, "defaults", None) or []):
                if d is not None:
                    查表达式(d)
            走语句们(getattr(e, "body", None) or [], 边界=True)
            return
        if isinstance(e, A.Comprehension):
            存活, 存退 = list(活跃), set(已退出)
            活跃.clear()
            已退出.clear()
            try:
                for 名 in ("elt", "key", "value", "iter", "target", "condition"):
                    查表达式(getattr(e, 名, None))
            finally:
                活跃[:] = 存活
                已退出.clear()
                已退出.update(存退)
            return
        if not dataclasses.is_dataclass(e):
            return
        for f in dataclasses.fields(e):
            值 = getattr(e, f.name, None)
            if isinstance(值, (A.Node, list)):
                查表达式(值)

    def 走语句们(stmts, 边界: bool = False) -> None:
        if 边界:
            存活跃, 存退出 = list(活跃), set(已退出)
            活跃.clear()
            已退出.clear()
        for st in stmts:
            走语句(st)
        if 边界:
            活跃[:] = 存活跃
            已退出.clear()
            已退出.update(存退出)

    def 走一块(体, 块) -> None:
        活跃.append(块[0] if 块 else set())
        走语句们(体)
        活跃.pop()
        if 块:
            已退出.update(块[1])

    def 走语句(st) -> None:
        if isinstance(st, A.RecordDef):
            for _f, d in st.fields:
                if d is not None:
                    查表达式(d)
            return
        if isinstance(st, (A.FuncDef, A.ClassDef)):
            for d in (getattr(st, "defaults", None) or []):
                查表达式(d)
            走语句们(st.body, 边界=True)
            return
        if isinstance(st, (A.For, A.Loop, A.While)):
            for 名 in ("iter", "times", "test"):
                查表达式(getattr(st, 名, None))
            活跃.append(getattr(st, "_块内绑定", set()))
            走语句们(st.body)
            活跃.pop()
            已退出.update(getattr(st, "_块引入", set()))
            return
        if isinstance(st, A.Assign):
            查表达式(st.value)
            if isinstance(st.target, A.Name):
                if st.op != "=":
                    查名字(st.target)
                已退出.discard(st.target.id)
            else:
                查表达式(st.target)
            return
        if isinstance(st, A.If):
            体块们 = getattr(st, "_体块们", [])
            for 序, (测, 体) in enumerate(st.branches):
                查表达式(测)
                走一块(体, 体块们[序] if 序 < len(体块们) else None)
            if st.orelse:
                序 = len(st.branches)
                走一块(st.orelse, 体块们[序] if 序 < len(体块们) else None)
            return
        if isinstance(st, A.Try):
            走一块(st.body, getattr(st, "_尝试块", None))
            捕获块们 = getattr(st, "_捕获块们", [])
            for 序, h in enumerate(st.handlers):
                查表达式(getattr(h, "type", None))
                走一块(h.body, 捕获块们[序] if 序 < len(捕获块们) else None)
            if getattr(st, "finalbody", None):
                走一块(st.finalbody, getattr(st, "_最终块", None))
            return
        if not dataclasses.is_dataclass(st):
            return
        for f in dataclasses.fields(st):
            值 = getattr(st, f.name, None)
            if isinstance(值, (A.Node, list)):
                查表达式(值)

    走语句们(program.body)
    return 出
