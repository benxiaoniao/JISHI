"""函数里「漏写 `令` 的赋值」的静态检查（**M296 / B2**）。

## 这是哪件事

`中文字形数据集/基石语言缺口与期望.md` 的 B2，原话是：
「函数内漏写 `令` 的赋值**不报错**，但结果不可靠 —— 解码函数返回整幅全 0 的位图，
脚本照常跑完」。清单自己说：**这是本清单里最值得改的一条**。

根因（改之前的样子）：`令 X = …` 与裸 `X = …` 编出来**一模一样** ——
收集期两者都往 `scope.bound` 里加一个名字，于是「函数里第一次出现某个名字、
却没写 `令`」这件事**在语法树上根本看不出来**：它悄悄变成了这个函数的局部变量，
外层那个同名变量一个字节都不会变。

现在（M296 起）：

* 解析器把「用户写没写 `令`」记进 `Assign.decl`（`ast_nodes.Assign`）；
* **本模块**按作用域顺序走一遍 AST，挑出「在函数里裸赋值、而这个函数
  **到这一句为止**还没有这个名字」的地方 —— 直接报 **E0306**（编译期，不是警告）。

## 为什么单独一个模块（而不是塞进 `compiler._collect_stmt`）

判据是 `check_engines.py` 的**逐字对拍**：三个执行器必须给出**同一条**报错。
树遍历（`interpreter.py`）**不经过编译器**，它拿到的是 AST 直接跑 ——
所以这条规则不能只活在 `compiler.py` 里，否则「VM 报错、树遍历照跑」，
对拍立刻红（而且红得很难看懂：一边有输出、一边没有）。

⇒ 与 `runtime.unbound_local_error` 同一个思路：**规则只有一份**，
编译器、树遍历、`--check` 三处都调这里。

## 口径（三条，都是「宁可漏报，不许误报」）

1. **只管函数体**（`FUNC`）。模块顶层的裸赋值是正常的（那就是全局变量），
   类体里的裸赋值是类属性 —— 都不查。
2. **只管「到这一句为止还没出现过」的名字**。`令 X = 0` 之后再 `X = X + 1`
   是正常赋值，当然不许报。
3. **`全局 X` 声明过的不报**（那正是「我要改顶层那个」的正确写法）。

⚠️ 与 `compiler._collect_stmt` 的 `scope.bound` **同口径**：那里的 `bound` 是
「整个函数累计」的平面集合（块级作用域另由 `块绑定` 管），本模块照样累计 ——
所以「`如果` 里 `令` 过、`否则` 里裸赋值」不会被判错（两个分支共用同一个
函数级集合，与编译器一致）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import ast_nodes as A
from .errors import SemanticDeclError

__all__ = ["违规", "扫描", "检查", "第一处", "提示"]


@dataclass
class 违规:
    """一处「函数里漏写 `令`」。

    `外层` 说明这个名字在别处是什么 —— **提示文案要按它分三种说法**，
    因为三种情况下用户的**本意**完全不同（见 `_提示`）。
    """

    name: str
    line: int
    col: int
    #: `"局部"`（哪儿都没有）/ `"外层函数"` / `"模块"`
    外层: str = "局部"


#: 作用域种类。只有 `函数` 这一档会被查（见文档「口径」①）。
_模块, _函数, _类 = "模块", "函数", "类"


class _层:
    """一层作用域：种类 + 本层已绑定的名字 + `全局` 声明过的名字。"""

    __slots__ = ("kind", "bound", "globals")

    def __init__(self, kind: str):
        self.kind = kind
        self.bound: set[str] = set()
        self.globals: set[str] = set()


def _目标名字(st: A.Assign) -> list[A.Name]:
    """赋值目标里的名字（`甲` / `令 甲, 乙 = …` 的每一个）。"""
    t = st.target
    if isinstance(t, A.Name):
        return [t]
    if isinstance(t, A.TargetList):
        return [n for n in t.names if isinstance(n, A.Name)]
    return []


def _模块级名字(program: A.Program) -> set[str]:
    """**整份文件**在模块顶层绑过的名字（给提示文案用，不参与判定）。

    ⚠️ 走完整份再判，而不是「走到哪算到哪」：函数可能写在变量**前面**
    （`函数 f()：…` 之后才 `令 总 = 0`），现取会漏掉，提示就会说
    「哪儿都没有」—— 而事实是顶层有，用户按提示改了照样错。
    """
    名: set[str] = set()
    for st in program.body:
        if isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
            名.add(st.name)
        elif isinstance(st, A.Import):
            名.add(st.alias or st.name)
        elif isinstance(st, A.Global):
            名.update(st.names)
        elif isinstance(st, A.Assign):
            名.update(n.id for n in _目标名字(st))
        elif isinstance(st, A.For):
            名.update(n.id for n in _目标名字(st))  # For 的 target 形状同 Assign
    return 名


class _扫:
    """走一遍 AST，收集违规（按**源码顺序**）。"""

    def __init__(self, 模块名: set[str]):
        self.模块名 = 模块名
        self.结果: list[违规] = []
        self.栈: list[_层] = [_层(_模块)]

    # -- 小工具 ---------------------------------------------------------
    @property
    def 层(self) -> _层:
        return self.栈[-1]

    def _绑定(self, name: str) -> None:
        self.层.bound.add(name)

    def _查(self, st: A.Assign) -> None:
        """裸赋值：函数里这个名字**到这一句为止**还没有 ⇒ 记一条。"""
        if self.层.kind != _函数:
            return
        for n in _目标名字(st):
            if n.id in self.层.bound or n.id in self.层.globals:
                continue
            self.结果.append(违规(n.id, n.line or st.line, n.col or st.col,
                                  self._外层有(n.id)))
            # ⚠️ **记一条之后照样绑定**：不然同一个名字后面每赋一次就报一次，
            #    用户会看到一屏同一条错（编译器只抛第一条，但 `--check` 是列表）。
            self._绑定(n.id)

    def _外层有(self, name: str) -> str:
        for 层 in reversed(self.栈[:-1]):
            if 层.kind == _函数 and name in 层.bound:
                return "外层函数"
        if name in self.模块名:
            return "模块"
        # 外层模块层的 bound 也看一眼（`_模块级名字` 只扫顶层语句，
        # 循环体之类的内部 `令` 不在里面）
        for 层 in reversed(self.栈[:-1]):
            if 层.kind != _函数 and name in 层.bound:
                return "模块"
        return "局部"

    def _表达式(self, node) -> None:
        """表达式里可能藏着**匿名函数**（`函数(x)：…`）—— 它自带一层作用域。"""
        if isinstance(node, A.Lambda):
            self._函数体(node.params, node.body)
            return
        if isinstance(node, A.Comprehension):
            # 推导式自己的作用域：目标名字只在里面有效
            self.栈.append(_层(_函数))
            self._表达式(node.iter)
            for n in _目标名字_from_target(node.target):
                self._绑定(n.id)
            if getattr(node, "elt", None) is not None:
                self._表达式(node.elt)
            if getattr(node, "key", None) is not None:
                self._表达式(node.key)
            if getattr(node, "value", None) is not None:
                self._表达式(node.value)
            if getattr(node, "condition", None) is not None:
                self._表达式(node.condition)
            self.栈.pop()
            return
        for child in _子节点(node):
            self._表达式(child)

    def _函数体(self, params, body) -> None:
        新 = _层(_函数)
        新.bound.update(p for p in params if p)
        self.栈.append(新)
        try:
            self._语句们(body)
        finally:
            self.栈.pop()

    # -- 语句 -----------------------------------------------------------
    def _语句们(self, stmts) -> None:
        for st in stmts or []:
            self._语句(st)

    def _语句(self, st) -> None:
        if isinstance(st, A.Assign):
            self._表达式(st.value)
            if not st.decl:
                self._查(st)
            for n in _目标名字(st):
                self._绑定(n.id)
            # 非名字目标（下标 / 属性）**不算绑定**（B3/B4 的口径）——
            # 但它们底下的表达式要看（里面可能有匿名函数）；M321 起解包目标
            # 列表里也可能混着下标 / 属性，逐个看。
            t = st.target
            if isinstance(t, A.TargetList):
                for sub in t.names:
                    if not isinstance(sub, A.Name):
                        self._表达式(sub)
            elif not isinstance(t, A.Name):
                self._表达式(t)
        elif isinstance(st, A.ExprStmt):
            self._表达式(st.expr)
        elif isinstance(st, (A.Return, A.Raise)):
            if getattr(st, "value", None) is not None:
                self._表达式(st.value)
        elif isinstance(st, A.If):
            for test, body in st.branches:
                self._表达式(test)
                self._语句们(body)
            if st.orelse is not None:
                self._语句们(st.orelse)
        elif isinstance(st, A.For):
            self._表达式(st.iter)
            for n in _目标名字_from_target(st.target):
                self._绑定(n.id)
            self._语句们(st.body)
        elif isinstance(st, A.Loop):
            self._表达式(st.times)
            self._语句们(st.body)
        elif isinstance(st, A.While):
            self._表达式(st.test)
            self._语句们(st.body)
        elif isinstance(st, A.FuncDef):
            for d in st.defaults or []:
                if d is not None:
                    self._表达式(d)
            self._绑定(st.name)
            self._函数体(st.params, st.body)
        elif isinstance(st, A.RecordDef):
            for _fn, d in st.fields:
                if d is not None:
                    self._表达式(d)
            self._绑定(st.name)
        elif isinstance(st, A.ClassDef):
            self._绑定(st.name)
            self.栈.append(_层(_类))
            try:
                self._语句们(st.body)
            finally:
                self.栈.pop()
        elif isinstance(st, A.Try):
            self._语句们(st.body)
            for h in st.handlers or []:
                if getattr(h, "type", None) is not None:
                    self._表达式(h.type)
                if h.name:
                    self._绑定(h.name)
                self._语句们(h.body)
            if st.finalbody is not None:
                self._语句们(st.finalbody)
        elif isinstance(st, A.Import):
            self._绑定(st.alias or st.name)
        elif isinstance(st, A.Global):
            for n in st.names:
                self.层.globals.add(n)
                self.层.bound.discard(n)
        elif isinstance(st, A.Pass):
            pass
        elif isinstance(st, (A.Break, A.Continue)):
            pass
        else:                                    # pragma: no cover - 兜底
            # 没见过的语句：**别静默跳过**，把它的子节点当表达式看一眼，
            # 免得漏掉里面的匿名函数。真正的语句种类由 `ast_nodes` 决定。
            for child in _子节点(st):
                self._表达式(child)


def _目标名字_from_target(target) -> list[A.Name]:
    if isinstance(target, A.Name):
        return [target]
    if isinstance(target, A.TargetList):
        return [n for n in target.names if isinstance(n, A.Name)]
    return []


#: 表达式/语句节点的「子节点」—— 用 dataclass 字段走，不手写清单。
def _子节点(node):
    from .scope import child_nodes
    return child_nodes(node)


def 扫描(program: A.Program) -> list[违规]:
    """整份程序扫一遍，按源码顺序返回所有违规（给 `--check` 用）。"""
    s = _扫(_模块级名字(program))
    s._语句们(program.body)
    return s.结果


def 第一处(program: A.Program) -> Optional[违规]:
    """第一条违规（编译器/树遍历抛错用 —— **与 `扫描()[0]` 同一件事**）。

    ⚠️ 只抛第一条是**有意**的：一条漏写会连带出一串（后面的都「见过」了），
    全报会把真正的第一现场埋掉。
    """
    全部 = 扫描(program)
    return 全部[0] if 全部 else None


def 提示(v: 违规) -> str:
    """按「这个名字在别处是什么」给修法 —— 三种本意，三种改法。

    ⚠️ **单行、无 markdown**：这段文本要跟 Rust 侧**逐字一致**（对拍比的是
    用户看到的整段报错），多一个换行或一个 `**` 就是一条不一致。
    """
    名 = v.name
    if v.外层 == "模块":
        return (f"模块顶层已经有一个「{名}」。在这里赋值只会得到一个新局部变量，"
                f"顶层那个不会变 —— 想改它就先写 `全局 {名}`；想要一个新变量就写 "
                f"`令 {名} = …`；只是想往容器里塞东西就写 `容器[键] = 值`"
                f"（那不算重新绑定）。")
    if v.外层 == "外层函数":
        return (f"外层函数里已经有一个「{名}」。基石没有「改外层局部变量」的写法"
                f"（`全局` 只管模块顶层），所以在这里赋值只会得到一个新局部变量 —— "
                f"想让它是自己的变量就写 `令 {名} = …`；想改外层就用返回值传出去。")
    return (f"这是函数里第一次出现「{名}」，而赋值没写 `令`：它会成为这个函数的"
            f"局部变量，出函数就没了 —— 想要局部变量就写 `令 {名} = …`；"
            f"只是想往已有的容器里塞东西就写 `容器[键] = 值`（不用 `令`）。")


def 检查(program: A.Program, filename: str = "<输入>") -> None:
    """有违规就抛 **E0306**（编译期）；没有就静默返回。

    ⚠️ 只抛**第一条**（源码顺序）：一条漏写会连带出一串「后面都见过了」，
    全报会把第一现场埋在中间。
    """
    v = 第一处(program)
    if v is None:
        return
    raise SemanticDeclError(
        f"给「{v.name}」赋值前要先 `令` 一个",
        line=v.line, col=v.col, filename=filename, hint=提示(v))
