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

__all__ = ["块违规", "收集", "顶层名字们", "块提示", "未绑定局部"]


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
            elif isinstance(st.target, A.TargetList):
                # M376：解包 / 多变量遍历目标里的**名字是「写」不是「读」**
                # （`遍历 名, 数 在 库存.项目()` 会被脱糖成 TargetList 赋值）。
                # 以前把它们当表达式查，上一段循环用过的名字会误报「块里令的」。
                for t in st.target.names:
                    if isinstance(t, A.Name):
                        if st.op != "=":
                            查名字(t)
                        已退出.discard(t.id)
                    else:
                        查表达式(t)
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


# ---------------------------------------------------------------------------
# M372：函数里「先读后 `令`」—— 赋值即变局部导致的 E0301（静态同运行期）
# ---------------------------------------------------------------------------

#: 运行期 `runtime.unbound_local_error` 的两句提示（改一处必须同步 runtime）。
未绑定默认提示 = ("「{name}」在这个函数里被赋过值，所以它是局部变量；"
                  "函数一进来它还没值。想读外层同名的那个，就换个名字。")
未绑定遮蔽提示 = ("外层也有一个叫「{name}」的变量。在这个函数里给它赋过值，"
                  "它就成了这个函数的局部变量，赋值之前不能读取")


def _直接绑定(st) -> list:
    """函数体**直接**一条语句绑定的名字（不进块体；块里的 `令` 归块作用域）。"""
    if isinstance(st, A.Assign):
        名们 = []
        def flat(t):
            if isinstance(t, A.Name):
                名们.append(t)
            elif isinstance(t, A.TargetList):
                for x in t.names:
                    flat(x)
        flat(st.target)
        return 名们
    if isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
        return [A.Name(line=st.line, col=st.col, id=st.name)]
    if isinstance(st, A.Import):
        return [A.Name(line=st.line, col=st.col, id=st.alias or st.name)]
    return []


def 未绑定局部(program: A.Program) -> list[tuple[str, Any, bool]]:
    """收集「函数里读了之后才 `令`/定义的同名局部」——`[(名字, 读处 Name, 外层有同名)]`。

    与运行期同一语义（M40「赋值即变局部」 / M372 静态补抓）：
    · 名字只要在本函数**直接**被 `令` / 裸赋值 / `函数` / `类` / `记录` / `导入`
      绑定（且没 `全局` 声明），整个函数它就是局部变量；
    · 在它第一次绑定**之前**读到它 → 运行期报 E0301「名字「x」在赋值之前被用到了」；
    · 块体里的读取照算（立即执行）；嵌套函数 / 匿名函数体延后执行，不算外层读
      （它们各自按自己的作用域另算）；默认值 / 推导式立即求值算读；
    · 外层有同名（模块顶层或外层函数绑定/参数）⇒ 提示用「外层也有一个叫…」那句，
      否则用通用句 —— 与编译器 `local_hints` / 树遍历 `_shadow_hint` 同一判定。
    返回的 `bool` = 外层有同名。
    """
    import dataclasses

    # 模块顶层直接绑定的名字（含 import / 函数 / 类 / 全局声明）
    模块名: set[str] = set()
    for st in program.body:
        if isinstance(st, A.Global):
            模块名.update(st.names)
        else:
            for n in _直接绑定(st):
                模块名.add(n.id)

    出: list[tuple[str, Any, bool]] = []
    见过: set[tuple[str, int, int]] = set()

    class _态:
        __slots__ = ("局部", "已绑", "全局", "外层")
        def __init__(self, 局部, 已绑, 全局, 外层):
            self.局部 = 局部
            self.已绑 = 已绑
            self.全局 = 全局
            self.外层 = 外层

    def 查读(n, 态: _态):
        if n.id in 态.局部 and n.id not in 态.已绑 and n.id not in 态.全局:
            key = (n.id, getattr(n, "line", 1) or 1, getattr(n, "col", 1) or 1)
            if key not in 见过:
                见过.add(key)
                出.append((n.id, n, n.id in 态.外层))

    def 走目标(t, 态: _态):
        """赋值目标的「非名字」部分（下标/属性里的对象/下标是读）。"""
        if isinstance(t, A.TargetList):
            for x in t.names:
                if not isinstance(x, A.Name):
                    走目标(x, 态)
        elif t is not None and not isinstance(t, A.Name):
            走表达式(t, 态)

    def 走表达式(e, 态: _态):
        if e is None:
            return
        if isinstance(e, (list, tuple)):
            for x in e:
                走表达式(x, 态)
            return
        if not isinstance(e, A.Node):
            return
        if isinstance(e, A.Name):
            查读(e, 态)
            return
        if isinstance(e, A.Lambda):
            for d in (getattr(e, "defaults", None) or []):
                if d is not None:
                    走表达式(d, 态)
            新外 = set(态.外层) | set(态.已绑) | set(态.局部)
            分析函数(getattr(e, "params", []) or [], getattr(e, "body", []) or [], 新外)
            return
        if isinstance(e, A.Comprehension):
            走表达式(getattr(e, "iter", None), 态)
            子 = _态(态.局部, set(态.已绑), 态.全局, 态.外层)
            t = getattr(e, "target", None)
            if isinstance(t, A.Name):
                子.已绑.add(t.id)
            elif isinstance(t, A.TargetList):
                for x in t.names:
                    if isinstance(x, A.Name):
                        子.已绑.add(x.id)
            for 名 in ("elt", "key", "value", "condition"):
                走表达式(getattr(e, 名, None), 子)
            return
        if isinstance(e, A.ClassDef):
            for m in getattr(e, "body", []) or []:
                if isinstance(m, A.FuncDef):
                    新外 = set(态.外层) | set(态.已绑) | set(态.局部)
                    分析函数(getattr(m, "params", []) or [], getattr(m, "body", []) or [], 新外)
                else:
                    走语句(m, 态, False)
            return
        if dataclasses.is_dataclass(e):
            for f in dataclasses.fields(e):
                v = getattr(e, f.name, None)
                if isinstance(v, (A.Node, list, tuple)):
                    走表达式(v, 态)

    def 走块(stmts, 态: _态, 额外绑定=None):
        # 块里**直接** `令`/绑定出来的名字在本块内视为已绑（保守：宁可漏报
        # 块内「先读后令」，也不能把「外层另有同名、块里自己 `令` 了一个」误报
        # —— 数据库 `_索引_前缀候选` / 训练 `更新` / 自举 `本地包壳定义` 都是
        # 这种正常写法，静态零误报是硬约束）。
        块内绑 = list(额外绑定 or [])
        for st in stmts or []:
            for n in _直接绑定(st):
                块内绑.append(n.id)
        子 = 态
        if 块内绑:
            子 = _态(态.局部, set(态.已绑) | set(块内绑), 态.全局, 态.外层)
        for st in stmts or []:
            走语句(st, 子, False)

    def 走语句(st, 态: _态, 顶层: bool):
        if isinstance(st, A.Assign):
            走表达式(st.value, 态)
            t = st.target
            if getattr(st, "op", "=") != "=" and isinstance(t, A.Name):
                查读(t, 态)
            else:
                走目标(t, 态)
            if 顶层:
                for n in _直接绑定(st):
                    if n.id in 态.局部:
                        态.已绑.add(n.id)
            return
        if isinstance(st, A.ExprStmt):
            走表达式(st.expr, 态)
            return
        if isinstance(st, (A.Return, A.Raise)):
            if getattr(st, "value", None) is not None:
                走表达式(st.value, 态)
            return
        if isinstance(st, A.Global):
            return
        if isinstance(st, A.Import):
            if 顶层:
                for n in _直接绑定(st):
                    if n.id in 态.局部:
                        态.已绑.add(n.id)
            return
        if isinstance(st, A.FuncDef):
            for d in (getattr(st, "defaults", None) or []):
                if d is not None:
                    走表达式(d, 态)
            新外 = set(态.外层) | set(态.已绑) | set(态.局部)
            分析函数(getattr(st, "params", []) or [], getattr(st, "body", []) or [], 新外)
            if 顶层 and st.name in 态.局部:
                态.已绑.add(st.name)
            return
        if isinstance(st, A.ClassDef):
            新外 = set(态.外层) | set(态.已绑) | set(态.局部)
            for m in getattr(st, "body", []) or []:
                if isinstance(m, A.FuncDef):
                    分析函数(getattr(m, "params", []) or [], getattr(m, "body", []) or [], 新外)
                else:
                    走语句(m, 态, False)
            if 顶层 and st.name in 态.局部:
                态.已绑.add(st.name)
            return
        if isinstance(st, A.RecordDef):
            for _fn, d in getattr(st, "fields", []) or []:
                if d is not None:
                    走表达式(d, 态)
            if 顶层 and st.name in 态.局部:
                态.已绑.add(st.name)
            return
        if isinstance(st, A.If):
            for 条件, 体 in getattr(st, "branches", []) or []:
                走表达式(条件, 态)
                走块(体, 态)
            if getattr(st, "orelse", None):
                走块(st.orelse, 态)
            return
        if isinstance(st, A.For):
            走表达式(st.iter, 态)
            额外: list[str] = []
            if isinstance(st.target, A.Name):
                额外.append(st.target.id)
            elif isinstance(st.target, A.TargetList):
                额外.extend(x.id for x in st.target.names if isinstance(x, A.Name))
            走块(st.body, 态, 额外)
            return
        if isinstance(st, A.Loop):
            走表达式(st.times, 态)
            走块(st.body, 态)
            return
        if isinstance(st, A.While):
            走表达式(st.test, 态)
            走块(st.body, 态)
            return
        if isinstance(st, A.Try):
            走块(st.body, 态)
            for h in getattr(st, "handlers", []) or []:
                走表达式(getattr(h, "type", None), 态)
                额外 = [h.name] if getattr(h, "name", None) else []
                走块(h.body, 态, 额外)
            if getattr(st, "finalbody", None):
                走块(st.finalbody, 态)
            return
        return

    def 分析函数(params, body, 外层: set[str]):
        全局: set[str] = set()
        for st in body or []:
            if isinstance(st, A.Global):
                全局.update(st.names)
        局部: set[str] = set()
        for st in body or []:
            for n in _直接绑定(st):
                局部.add(n.id)
        局部 -= set(params)
        局部 -= 全局
        态 = _态(局部, set(params), 全局, set(外层))
        for st in body or []:
            走语句(st, 态, True)

    # 顶层语句里可能藏着函数/类/匿名函数：**只找声明、不做模块级读检查**
    # （模块级先用后定义由 checker._先用后定义 管）。
    def 扫顶层值(v, 外层):
        if v is None:
            return
        if isinstance(v, (list, tuple)):
            for x in v:
                扫顶层值(x, 外层)
            return
        if not isinstance(v, A.Node):
            return
        if isinstance(v, A.Lambda):
            for d in (getattr(v, "defaults", None) or []):
                扫顶层值(d, 外层)
            分析函数(getattr(v, "params", []) or [], getattr(v, "body", []) or [], 外层)
            return
        if isinstance(v, A.FuncDef):
            for d in (getattr(v, "defaults", None) or []):
                扫顶层值(d, 外层)
            分析函数(getattr(v, "params", []) or [], getattr(v, "body", []) or [], 外层)
            return
        if isinstance(v, A.ClassDef):
            for m in getattr(v, "body", []) or []:
                扫顶层值(m, 外层)
            return
        if dataclasses.is_dataclass(v):
            for f in dataclasses.fields(v):
                扫顶层值(getattr(v, f.name, None), 外层)

    for st in program.body:
        扫顶层值(st, set(模块名))
    出.sort(key=lambda x: (getattr(x[1], "line", 0) or 0,
                           getattr(x[1], "col", 0) or 0, x[0]))
    return 出
