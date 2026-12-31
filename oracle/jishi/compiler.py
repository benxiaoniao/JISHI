# -*- coding: utf-8 -*-
"""基石字节码编译器（M4）：AST → CompiledModule。

编译分三步：

1. **收集**：遍历 AST，为每个作用域记录 ``bound``（被绑定的名字）与
   ``used``（被读取的名字），同时建好作用域树。
2. **定种**：后序遍历作用域树（最深的子作用域先算），判定哪些名字是
   局部变量、哪些要提升为闭包单元、哪些是全局。
3. **发射**：逐节点生成指令，每条指令带源码行列。

第 2 步的**后序**顺序是关键：必须先处理内层，才能在外层发出任何指令
之前确定「这个变量要变成单元」，否则会出现前半段用 ``STORE_FAST``、
后半段用 ``LOAD_DEREF`` 的分裂。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Optional

from . import ast_nodes as A
from . import opcodes as O
from .errors import JishiError, SemanticNameError

MODULE_SCOPE = "module"
FUNC_SCOPE = "function"


# ---------------------------------------------------------------------------
# 作用域
# ---------------------------------------------------------------------------

#: M240 / W8：内建类型名 —— `是实例(值, 字典)` 的第二参可以写这些名字（不带引号）。
#: ⚠️ **与 `frontend/src/compiler.rs::内建类型名们` 必须逐字一致**
#: （`test_m240_w8_isinstance.py` 钉着）。不 import `runtime` 是为了避开循环依赖。
_内建类型名 = frozenset({
    "空", "布尔", "整数", "小数", "文本", "字节", "图像", "精确小数", "datetime",
    "表格", "切片", "原样片段", "列表", "字典", "集合", "文件", "函数",
    "方法", "内建函数", "模块", "异常类型", "异常", "内建方法", "其他",
})


class _Scope:
    __slots__ = ("kind", "name", "bound", "globals", "used", "cellvars",
                 "freevars", "children", "parent", "块绑定")

    def __init__(self, kind: str, name: str = "<模块>",
                 parent: Optional["_Scope"] = None):
        self.kind = kind
        self.name = name
        self.bound: set[str] = set()
        #: `全局 甲` 声明的名字（M210 / A2）：它们**不进 bound**，于是
        #: 本作用域里对它们的读写都走 LOAD/STORE_GLOBAL —— 改的就是顶层那个。
        self.globals: set[str] = set()
        self.used: set[str] = set()
        self.cellvars: set[str] = set()   # 本作用域绑定、被内层引用
        self.freevars: set[str] = set()   # 本作用域引用、由外层绑定
        #: 🔴 **M231**：本作用域里「由某个循环体引入」的名字。
        #: 它们要能被闭包按「每轮一个新单元」捕获 —— **模块级也算**（D1 的原例就是
        #: 顶层循环，而模块级默认把名字当全局，闭包读全局 ⇒ 必然晚绑定）。
        self.块绑定: set[str] = set()
        self.children: list["_Scope"] = []
        self.parent = parent

    @property
    def cells(self) -> list[str]:
        """单元数组布局：sorted(cellvars) ++ sorted(freevars)。"""
        return sorted(self.cellvars) + sorted(self.freevars)

    def cell_index(self, name: str) -> int:
        cv = sorted(self.cellvars)
        if name in self.cellvars:
            return cv.index(name)
        return len(cv) + sorted(self.freevars).index(name)


# ---------------------------------------------------------------------------
# 第 1 步：收集
# ---------------------------------------------------------------------------

def _collect_stmts(stmts, scope: _Scope, func_scopes: dict[int, _Scope],
                   块内: Optional[set] = None):
    """收集一段语句。`块内` 非 None 时，顺便记下「这段语句里 `令` 绑定了哪些名字」
    —— **M231 的块级作用域要用它**（循环体外引用这些名字要报错）。"""
    for st in stmts:
        _collect_stmt(st, scope, func_scopes, 块内)


def _collect_stmt(st: A.Node, scope: _Scope,
                  func_scopes: dict[int, _Scope],
                  块内: Optional[set] = None):
    if isinstance(st, A.Assign):
        if isinstance(st.target, A.Name):
            scope.bound.add(st.target.id)
            # 🔴 M231：记进「本块的绑定」—— 循环体外引用它就要报错
            if 块内 is not None:
                块内.add(st.target.id)
            if st.op != "=":          # 复合赋值要先读旧值
                scope.used.add(st.target.id)
        elif isinstance(st.target, A.TargetList):
            for tgt in st.target.names:
                if isinstance(tgt, A.Name):
                    scope.bound.add(tgt.id)
                else:
                    # M321：下标 / 属性目标里的名字是**读**（与下面 else 分支同理）
                    _collect_expr(tgt, scope, func_scopes)
        else:
            # M213b（W3/W4/W21 同一根因）：非「名字」的赋值目标（下标 / 属性）
            # 里的名字是**读**，必须进 used —— 否则包模块被包成外壳函数之后，
            # 内层函数捕获不到模块顶层名字，运行期报 E0301。
            # 与 Rust 侧 `collect_stmt` 的 else 分支逐字对应，改一处必须改另一处。
            _collect_expr(st.target, scope, func_scopes)
        _collect_expr(st.value, scope, func_scopes)
    elif isinstance(st, A.ExprStmt):
        _collect_expr(st.expr, scope, func_scopes)
    elif isinstance(st, A.If):
        # 🔴 **M231 完整版**：`如果` 的**每一段**都是一个块 ——
        # 条件里的名字在外层求值；分支体与 `否则` 体各自成块，
        # 块里 `令` 出来的新名字出块就没了（与 `遍历` 体同一个口径）。
        #
        # ⚠️ 「外层已有」必须是**进这个 `如果` 之前**的快照，不能每段现取：
        #    段 1 收集完会把它的名字写进 `scope.bound`，现取的话段 2 同名的
        #    `令` 会被算成「改外层」—— 而段 1 那个块早就不在了。
        进如果前 = set(scope.bound)
        体块们 = []
        段们 = [(body, None) for _test, body in st.branches]
        for test, _body in st.branches:
            _collect_expr(test, scope, func_scopes)
        if st.orelse is not None:
            段们.append((st.orelse, None))
        for body, _ in 段们:
            体内 = set()
            _collect_stmts(body, scope, func_scopes, 体内)
            体内 -= 进如果前          # 段里 `令` 外层已有的：那是「改外层」
            # 🔴 **M240**：`全局 X` 声明过的名字**也不是**块局部 —— 块内 `X = …`
            # 是「改全局」。`Global` 会把名字从 `bound` 摘掉，所以上面那句减不到它，
            # 这里必须再减一次。真实项目（桌面营造）撞的就是这个。
            体内 -= scope.globals
            体块们.append((体内, set(体内)))
            scope.块绑定 |= 体内
            if 块内 is not None:
                块内 |= 体内          # 嵌在循环体里：这些名字也算循环体的
        st._体块们 = 体块们           # 发射期按**段序**取（每段一个）
    elif isinstance(st, A.For):
        _collect_expr(st.iter, scope, func_scopes)
        # 🔴 M231：循环体是一个**块** —— 记下它**新引入**了哪些名字。
        # ⚠️ 只算「进循环之前还没有的」：`令 总 = 总 + 1` 里的 `总` 外层本来就有，
        #    块内的 `令` 是**改外层**（A2 口径），循环外照样能读 —— 不能算进来。
        外层已有 = set(scope.bound)
        体内 = set()
        _collect_stmts(st.body, scope, func_scopes, 体内)
        体内 -= 外层已有                  # body 里 `令` 外层已有的：那是「改外层」，不算引入
        # 🔴 两个集合要**分开**，这是踩出来的：
        #   · `体内`（`_块内绑定`）：给「块栈」和 NEW_CELL 用 —— 循环变量**总**要在里面，
        #     否则 `遍历 c …` 连着写两次，第二次体内就用不了 `c` 了；
        #   · `引入`（`_块引入`）：给「循环外引用要报错」的持久判断用 —— **只能**装
        #     外层本来没有的名字。装多了会把「形参当循环变量」这种正当写法判成错
        #     （`数据库.jsh` 的 `_存储器_追加日志(状态, 条目)` 就被误伤过）。
        引入 = set(体内)
        if isinstance(st.target, A.Name):
            scope.bound.add(st.target.id)
            if st.target.id not in 外层已有:
                引入.add(st.target.id)
            体内.add(st.target.id)
        st._块引入 = 引入
        st._块内绑定 = 体内                # 编译期要用（发射 NEW_CELL + 报错检查）
        scope.块绑定 |= 体内               # _resolve 要用（决定哪些名字要有单元）
        if 块内 is not None:
            块内 |= 体内                   # 嵌套循环的绑定也属于外层循环体
    elif isinstance(st, A.Loop):
        _collect_expr(st.times, scope, func_scopes)
        外层已有 = set(scope.bound)
        体内 = set()
        _collect_stmts(st.body, scope, func_scopes, 体内)
        st._块内绑定 = 体内 - 外层已有
        st._块引入 = st._块内绑定
        scope.块绑定 |= st._块引入
        if 块内 is not None:
            块内 |= st._块内绑定
    elif isinstance(st, A.While):
        _collect_expr(st.test, scope, func_scopes)
        外层已有 = set(scope.bound)
        体内 = set()
        _collect_stmts(st.body, scope, func_scopes, 体内)
        st._块内绑定 = 体内 - 外层已有
        st._块引入 = st._块内绑定
        scope.块绑定 |= st._块引入
        if 块内 is not None:
            块内 |= st._块内绑定
    elif isinstance(st, A.FuncDef):
        scope.bound.add(st.name)
        # 🔴 M231 完整版：块里 `函数 f()` 定义出来的 `f` 也是**块级**的
        if 块内 is not None:
            块内.add(st.name)
        for d in getattr(st, "defaults", []) or []:
            if d is not None:      # 默认值在定义处作用域求值（M7）
                _collect_expr(d, scope, func_scopes)
        sub = _Scope(FUNC_SCOPE, st.name, scope)
        sub.bound.update(st.params)
        scope.children.append(sub)
        func_scopes[id(st)] = sub
        _collect_stmts(st.body, sub, func_scopes)
    elif isinstance(st, A.RecordDef):
        # M320：记录类型名绑定在当前作用域；默认值在定义处求值（和函数默认值
        # 同一条规矩），所以里面的名字算当前作用域的使用。
        scope.bound.add(st.name)
        if 块内 is not None:
            块内.add(st.name)
        for _fname, d in st.fields:
            if d is not None:
                _collect_expr(d, scope, func_scopes)
    elif isinstance(st, A.ClassDef):
        scope.bound.add(st.name)
        if 块内 is not None:          # 同上：块里定义的类也是块级
            块内.add(st.name)
        if st.base is not None:
            scope.used.add(st.base)
        # 方法体是独立函数作用域
        for node in st.body:
            if isinstance(node, A.FuncDef):
                sub = _Scope(FUNC_SCOPE, node.name, scope)
                sub.bound.update(node.params)
                scope.children.append(sub)
                func_scopes[id(node)] = sub
                _collect_stmts(node.body, sub, func_scopes)
            elif isinstance(node, A.Assign):
                # 类变量（M23.3）：值在「定义类的外层作用域」里求值，
                # 所以里面用到的名字算外层的作用域引用。
                _collect_expr(node.value, scope, func_scopes)
    elif isinstance(st, A.Return):
        if st.value is not None:
            _collect_expr(st.value, scope, func_scopes)
    elif isinstance(st, A.Global):
        # `全局 甲, 乙`（M210 / A2）：记下来，收集完统一从 bound 里摘掉。
        # 模块顶层写它只是把话说清楚（那里本来就是全局，摘不摘一样）。
        scope.globals.update(st.names)
    elif isinstance(st, A.Import):
        scope.bound.add(st.alias or st.name)
        if 块内 is not None:          # 块里 `导入 x` 出来的名字也是块级
            块内.add(st.alias or st.name)
    elif isinstance(st, A.Try):
        # ⚠️ **这一支原先漏了**（R5 逐行移植时发现，R5.1 补上）。
        # 后果比「少收集几个名字」严重得多：
        #   ① `尝试` 体里**赋值**的名字进不了 `bound` → 编成 `STORE_GLOBAL`；
        #   ② 体里**读**的名字进不了 `used` → 闭包捕获不到 → 运行期 E0301；
        #   ③ 体里**定义函数/类**时连 `func_scopes` 都没登记 → 发射期 KeyError
        #      —— **编译期直接崩**，用户写一个很自然的程序就撞上。
        # 为什么以前没暴露：只有「外层有同名变量」时才看得出来（否则全局与局部
        # 恰好等价），而语料里没有这种形状。详见 `docs/设计决策.md` D59。
        #
        # 🔴 **M231 完整版**：`尝试` / 每个 `捕获` 体 / `最终` 体**各是一个块**。
        #    收集这部分（R5.1 补的）一行没动 —— 名字照样进 `bound`（要分配槽位
        #    与单元）；变的只是**可见性**：块里 `令` 出来的新名字出块就没了。
        进尝试前 = set(scope.bound)

        def 收一块(体) -> tuple[set, set]:
            # ⚠️ `块内` 是外层参数，这里要写它 ⇒ 必须 `nonlocal`
            #    （不写就变成「局部变量未绑定」，UnboundLocalError）
            nonlocal 块内
            体内 = set()
            _collect_stmts(体, scope, func_scopes, 体内)
            体内 -= 进尝试前
            scope.块绑定 |= 体内
            if 块内 is not None:
                块内 |= 体内
            return (体内, set(体内))

        st._尝试块 = 收一块(st.body)
        捕获块们 = []
        for h in st.handlers:
            if h.type is not None:            # `捕获 值错误 为 e：` 的类型也是表达式
                _collect_expr(h.type, scope, func_scopes)
            体内 = set()
            if h.name:
                # 捕获名属于**这个捕获块**（M231 完整版）：块外读它要报错。
                # ⚠️ 仍然要进 `scope.bound` —— 槽位/单元照旧要分配。
                scope.bound.add(h.name)
                体内.add(h.name)
            _collect_stmts(h.body, scope, func_scopes, 体内)
            体内 -= 进尝试前
            体内.add(h.name) if h.name else None
            块 = (体内, set(体内))
            捕获块们.append(块)
            scope.块绑定 |= 体内
            if 块内 is not None:
                块内 |= 体内
        st._捕获块们 = 捕获块们
        st._最终块 = 收一块(st.finalbody) if st.finalbody is not None else None
    elif isinstance(st, A.Raise):
        # `抛出 <表达式>`：值表达式里的名字同样要收集（闭包变量只在这里出现
        # 时会漏掉 freevars —— 与上面 ② 同一个毛病）。
        if st.value is not None:
            _collect_expr(st.value, scope, func_scopes)
    elif isinstance(st, (A.Break, A.Continue, A.Pass)):
        pass        # 三种都没有子语句/子表达式 —— 显式写出来，免得下次又漏


#: 🔴 **M277**：`{模块: frozenset(成员名)}` —— 编译期查「未知成员」用。
#:
#: ⚠️ **进程内只算一次**：LSP / REPL / 判据会在一个进程里编译几百次，
#: 每次重扫 56 个模块的源码会把「提前报错」的收益全吃掉。
_成员表缓存: dict[str, frozenset] | None = None


def _模块成员表() -> dict:
    """内置模块的成员名集合（来自 `stdlib_sigs.json` / 现扫）。"""
    global _成员表缓存
    if _成员表缓存 is not None:
        return _成员表缓存
    from .ai import _stdlib_api
    表 = {}
    for 模块 in _stdlib_api():
        名 = 模块.get("module")
        if not 名:
            continue
        表[名] = frozenset(
            f.get("name") for f in (模块.get("functions") or []) if f.get("name")
        )
    _成员表缓存 = 表
    return 表


def _collect_expr(e: A.Node, scope: _Scope, func_scopes: dict[int, _Scope]):
    if isinstance(e, A.Name):
        scope.used.add(e.id)
    elif isinstance(e, (A.BinOp,)):
        _collect_expr(e.left, scope, func_scopes)
        _collect_expr(e.right, scope, func_scopes)
    elif isinstance(e, A.UnaryOp):
        _collect_expr(e.operand, scope, func_scopes)
    elif isinstance(e, A.BoolOp):
        for v in e.values:
            _collect_expr(v, scope, func_scopes)
    elif isinstance(e, A.Lambda):
        # 匿名函数（M24.4）在表达式位置出现，也是一个嵌套函数作用域，
        # 收集方式与 FuncDef 一致（这样闭包捕获、freevars 都对）。
        sub = _Scope(FUNC_SCOPE, e.name, scope)
        sub.bound.update(e.params)
        scope.children.append(sub)
        func_scopes[id(e)] = sub
        for d in e.defaults or []:
            if d is not None:
                _collect_expr(d, scope, func_scopes)
        _collect_stmts(e.body, sub, func_scopes)
    elif isinstance(e, A.Compare):
        _collect_expr(e.left, scope, func_scopes)
        for c in e.comparators:
            _collect_expr(c, scope, func_scopes)
    elif isinstance(e, A.Call):
        _collect_expr(e.func, scope, func_scopes)
        for a in e.args:
            _collect_expr(a, scope, func_scopes)
        for _name, v in e.keywords:
            _collect_expr(v, scope, func_scopes)
    elif isinstance(e, A.Attr):
        _collect_expr(e.obj, scope, func_scopes)
    elif isinstance(e, A.Subscript):
        _collect_expr(e.obj, scope, func_scopes)
        _collect_expr(e.index, scope, func_scopes)
    elif isinstance(e, A.List):
        for el in e.elements:
            _collect_expr(el, scope, func_scopes)
    elif isinstance(e, A.Dict):
        for k in e.keys:
            _collect_expr(k, scope, func_scopes)
        for v in e.values:
            _collect_expr(v, scope, func_scopes)
    elif isinstance(e, A.Comprehension):
        _collect_expr(e.iter, scope, func_scopes)
        if isinstance(e.target, A.Name):
            scope.bound.add(e.target.id)     # 循环变量与「遍历」语句一致
        if e.elt is not None:
            _collect_expr(e.elt, scope, func_scopes)
        if e.key is not None:
            _collect_expr(e.key, scope, func_scopes)
        if e.value is not None:
            _collect_expr(e.value, scope, func_scopes)
        if e.condition is not None:
            _collect_expr(e.condition, scope, func_scopes)


# ---------------------------------------------------------------------------
# 第 2 步：定种（后序）
# ---------------------------------------------------------------------------

def _walk_scopes(sc: _Scope):
    """深度优先遍历所有作用域（含自己）。M210 / A2 用它统一摘 globals。"""
    yield sc
    for c in sc.children:
        yield from _walk_scopes(c)


def _resolve(scope: _Scope) -> None:
    for child in scope.children:
        _resolve(child)
    if scope.kind not in (FUNC_SCOPE, MODULE_SCOPE):
        return
    for name in sorted(scope.used):
        if name in scope.bound:
            continue
        chain = [scope]
        found = None
        e = scope.parent
        while e is not None:
            if name in e.bound or name in e.cellvars:
                found = e
                break
            chain.append(e)
            e = e.parent
        if found is None:
            continue
        # 📌 M231：模块作用域的「块绑定」名字也当单元 —— D1 的原例就是顶层循环，
        # 而模块级默认把名字当全局，闭包读全局 ⇒ 必然晚绑定（20 20 20）。
        # ⚠️ 只放开「块绑定」那批，别的一律照旧当全局（否则所有模块级闭包都变，
        # 影响面大、收益为零）。
        if found.kind != FUNC_SCOPE and not (
                found.kind == MODULE_SCOPE and name in found.块绑定):
            continue          # 全局（内建函数、导入的名字）
        found.cellvars.add(name)
        for s in chain:
            s.freevars.add(name)


# ---------------------------------------------------------------------------
# 第 3 步：发射
# ---------------------------------------------------------------------------

@dataclass
class _CodeCtx:
    """发射函数体时保存外层上下文。"""

    code: O.Code
    scope: _Scope


class _Emitter:
    def __init__(self, cmod: O.CompiledModule, func_scopes: dict[int, _Scope],
                 root: _Scope, program: "A.Program | None" = None):
        self.cmod = cmod
        self.func_scopes = func_scopes
        #: M242 / I2-③：报「找不到名字」时要用它扫**文件顶层定义过的名字**。
        #: ⚠️ 扫 AST 而不是用 `scope.bound` —— 后者两个前端不一致（硬约束）。
        self.program = program
        self.code: O.Code = cmod.codes[cmod.main]
        self.scope: _Scope = root
        #: 🔴 **M277**：本文件里 `导入` 进来的**标准库模块名**。
        #: 供 `_检查模块成员` 判断「这名字是模块」——只有是模块才查成员表。
        self.模块名们: set[str] = set()
        #: 导入之后**又被重新绑定**的模块名（`令 路径 = [1,2]`）——
        #: 那种名字已经不是模块了，成员检查要放过（否则误报）。
        self._被遮的模块: set[str] = set()
        self._const_cache: dict[tuple, int] = {}
        self._name_cache: dict[str, int] = {}
        self._tmp_seq = 0
        #: 🔴 **M231（块级作用域）**：当前**活跃**的循环体块（每个是一组名字）。
        #: 进循环体压一层、出循环体弹一层；`load_name` 用它判断「这个名字现在可见吗」。
        self.块栈: list[set] = []
        #: 已经**走完**的循环体引入过的名字。循环外引用它们要报错（与树遍历的
        #: 「块层随循环结束就没了」对齐）。进函数时保存/恢复（见 `_c_funcdef`）。
        self.已退出块: set[str] = set()
        #: 源码行（报错渲染要画「第几行 + `^`」）—— 与 `_err` 同一份
        self.source_lines: list[str] = []

    # -- 表管理 -------------------------------------------------------------

    def const_idx(self, v: Any) -> int:
        key = (type(v).__name__, v)
        hit = self._const_cache.get(key)
        if hit is not None:
            return hit
        self.cmod.consts.append(v)
        idx = len(self.cmod.consts) - 1
        self._const_cache[key] = idx
        return idx

    def name_idx(self, name: str) -> int:
        hit = self._name_cache.get(name)
        if hit is not None:
            return hit
        self.cmod.names.append(name)
        idx = len(self.cmod.names) - 1
        self._name_cache[name] = idx
        return idx

    def kw_idx(self, names: list[str]) -> int:
        self.cmod.kw_names.append(names)
        return len(self.cmod.kw_names) - 1

    # -- 指令发射 -----------------------------------------------------------

    def emit(self, op: int, node: A.Node = None, a: int = 0, b: int = 0,
             c: int = 0) -> int:
        line, col = (1, 1)
        if node is not None:
            line = getattr(node, "line", 1) or 1
            col = getattr(node, "col", 1) or 1
        self.code.instrs.append(O.Instr(op, a, b, c, line, col))
        return len(self.code.instrs) - 1

    def here(self) -> int:
        return len(self.code.instrs)

    def patch(self, idx: int, target: int, field: str = "a") -> None:
        setattr(self.code.instrs[idx], field, target)

    def new_tmp(self) -> int:
        """在当前代码对象里申请一个隐藏局部槽（如循环计数器）。"""
        slot = self.code.nlocals
        self.code.nlocals += 1
        self._tmp_seq += 1
        self.code.local_names.append(f"$tmp{self._tmp_seq}")
        return slot

    # -- 名字访问 -----------------------------------------------------------

    def load_name(self, name: str, node: A.Node) -> int:
        scope = self.scope
        # 🔴 **M231（块级作用域）**：这个名字是不是「某个已经走完的循环体里
        # 才引入的」？是的话，循环外读它要报错 —— 与树遍历那边的表现对齐
        # （块层随循环结束就没了 ⇒ 报「找不到这个名字」）。
        #
        # ⚠️ 判据有两步，缺一不可：① 它在某个**已退出**的块里绑过；
        #    ② 它**不在**当前任何活跃块里（可能又在外层重新 `令` 过）。
        if self.已退出块 and name in self.已退出块:
            # 只有「**只**由循环体引入」的名字才管 —— 外层本来就有同名变量的，
            # 那是「改外层」，循环外读到它天经地义（A2 口径）。
            非块绑定 = scope.bound - scope.块绑定
            # 🔴 **M240**：`全局 X` 声明过的名字**不是**「块内引入」——
            # `Global` 语句会把名字记进 `scope.globals` 并从 `bound` 摘掉，
            # 于是块内 `X = …` 被当成「块新引入」，出块后 `返回 X` 就撞成 E0301。
            # （真实项目「桌面营造」撞到；Rust 侧 `load_name` 同步修。）
            if (name not in 非块绑定 and name not in scope.globals
                    and not any(name in s for s in self.块栈)):
                # 编译期就报（Rust 侧同样在 `Module.errors` 里记一条）——
                # 运行期报不了：模块级的变量在全局里有个格子，`LOAD_GLOBAL`
                # 照样读得到，报不出「找不到这个名字」。
                # 🔴 **M242 / I2-③**：带上「文件里定义过的名字」（扫 AST 顶层，
                # 与树遍历 / Rust 侧同口径 —— 见 `_顶层名字们` 的说明）。
                提示 = (f"「{name}」是在**块里**（循环体 / 如果分支 / 尝试体…）"
                        f"`令` 的 —— 它只在那个块里有效（M231 块级作用域）。"
                        f"要在块外用它，就在块**之前**先 `令 {name} = …` 声明一下")
                名们 = self._顶层名字们()
                if 名们:
                    提示 += "\n文件里定义过的名字：" + "、".join(名们)
                raise SemanticNameError(
                    f"找不到名字「{name}」",
                    line=getattr(node, "line", 1), col=getattr(node, "col", 1),
                    filename=self.cmod.filename,
                    hint=提示
                ).with_source(self.source_lines)
        if name in scope.cellvars or name in scope.freevars:
            return self.emit(O.Op.LOAD_DEREF, node, scope.cell_index(name))
        if scope.kind == FUNC_SCOPE and name in scope.bound:
            return self.emit(O.Op.LOAD_FAST, node, self._local_slot(name))
        return self.emit(O.Op.LOAD_GLOBAL, node, self.name_idx(name))

    def store_name(self, name: str, node: A.Node) -> int:
        # 🔴 **M277**：导入之后再绑同名 ⇒ 这名字不再是模块（见 `_检查模块成员` ③）。
        #    ⚠️ `_c_import` 里是**先 store_name 再进 `模块名们`**，所以
        #    导入自己那一次不会跑到这儿。
        if name in getattr(self, "模块名们", ()):
            self._被遮的模块.add(name)
        scope = self.scope
        # 🔴 **M231**：外层重新 `令` 了这个名字 ⇒ 它不再「只在循环体里有效」。
        # 例子：`遍历 条目 在 …` 之后又 `令 条目 = 空`，那之后的 `条目` 当然能读。
        # 不摘掉的话，`已退出块` 会一直记着它，把后面的正当引用判成错
        # （`数据库.jsh` 就撞在这个形状上）。
        self.已退出块.discard(name)
        if name in scope.cellvars or name in scope.freevars:
            return self.emit(O.Op.STORE_DEREF, node, scope.cell_index(name))
        if scope.kind == FUNC_SCOPE and name in scope.bound:
            return self.emit(O.Op.STORE_FAST, node, self._local_slot(name))
        return self.emit(O.Op.STORE_GLOBAL, node, self.name_idx(name))

    def _local_slot(self, name: str) -> int:
        try:
            return self.code.local_names.index(name)
        except ValueError:  # pragma: no cover - 定种正确时不会走到
            raise JishiError(f"（内部）局部变量「{name}」没有分配槽位",
                             line=1, col=1)

    # -- 语句 ---------------------------------------------------------------

    def compile_body(self, stmts):
        for st in stmts:
            self.compile_stmt(st)

    def compile_stmt(self, st: A.Node):
        """编译一条语句，**顺手在它的第一条指令上打一个「语句起始」标**（B5）。

        标记只标**首指令**：循环的回边（`遍历`→FOR_ITER、`当`→条件、
        `循环 n 次`→计数器判断）都落在语句中部，因此循环头只停一次，
        与树遍历「一个语句一次 `exec_stmt`」严格对齐。
        """
        start = len(self.code.instrs)
        self._compile_stmt(st)
        self._mark_start(start, st)

    def _mark_start(self, start: int, st: A.Node) -> None:
        """给 `start` 处那条指令打上「语句起始」标（这一段真发射了指令才算）。

        不变式：**打标行的集合 == AST 里语句行的集合**。`tests/test_m39_vm_debugger.py`
        拿 `examples/` 与 `tests/cases/` 全量对拍这条不变式——破了就意味着
        「某一行在树遍历停得住、在字节码停不住」。
        """
        if len(self.code.instrs) > start:
            self.code.instrs[start].stmt_line = getattr(st, "line", 1) or 1

    def _emit_nop(self, node: A.Node) -> None:
        """发一条「空操作」（常量入栈再弹出）并就地打上语句起始标。

        为什么需要它：语句标记是**打在指令上**的，而有些语句本身不产生任何
        效果（空块 `:`、类定义的开头）。若不为它们占一条指令，「语句起始」
        就无处安放 —— 这一行在树遍历里停得住、在字节码里停不住。
        两条指令、不动栈、无副作用。
        """
        start = len(self.code.instrs)
        self.emit(O.Op.LOAD_CONST, node, self.const_idx(None))
        self.emit(O.Op.POP_TOP, node)
        self._mark_start(start, node)

    def _compile_stmt(self, st: A.Node):
        if isinstance(st, A.Assign):
            self._c_assign(st)
        elif isinstance(st, A.ExprStmt):
            self.compile_expr(st.expr)
            # 模块顶层的表达式语句要保留值给 REPL 回显（与树遍历 _last_value 一致）
            if self.scope.kind == MODULE_SCOPE:
                self.emit(O.Op.STORE_LAST, st)
            else:
                self.emit(O.Op.POP_TOP, st)
        elif isinstance(st, A.If):
            self._c_if(st)
        elif isinstance(st, A.For):
            self._c_for(st)
        elif isinstance(st, A.Loop):
            self._c_loop(st)
        elif isinstance(st, A.While):
            self._c_while(st)
        elif isinstance(st, A.Global):
            pass        # 纯声明，不产生指令（M210 / A2）
        elif isinstance(st, A.Break):
            self.emit(O.Op.BREAK_LOOP, st)
        elif isinstance(st, A.Continue):
            self.emit(O.Op.CONTINUE_LOOP, st)
        elif isinstance(st, A.FuncDef):
            self._c_funcdef(st)
        elif isinstance(st, A.ClassDef):
            self._c_classdef(st)
        elif isinstance(st, A.RecordDef):
            self._c_recorddef(st)
        elif isinstance(st, A.Return):
            if st.value is not None:
                self.compile_expr(st.value)
            else:
                self.emit(O.Op.LOAD_CONST, st, self.const_idx(None))
            self.emit(O.Op.RETURN, st)
        elif isinstance(st, A.Import):
            self._c_import(st)
        elif isinstance(st, A.Try):
            self._c_try(st)
        elif isinstance(st, A.Raise):
            self._c_raise(st)
        elif isinstance(st, A.Pass):
            # 空块占位（`:` / `通过`）：树遍历里它是一次真实的 `exec_stmt`
            # （调试器会停在这一行），字节码里得占一条指令（B5）
            self._emit_nop(st)
        else:
            raise JishiError(f"还不支持的语句：{type(st).__name__}",
                             line=getattr(st, "line", 1),
                             col=getattr(st, "col", 1))

    def _c_assign(self, st: A.Assign):
        target = st.target
        if isinstance(target, A.TargetList):
            # 解包赋值：令 a, b = ...（复合赋值已在 parser 报错）
            star = getattr(target, "star_index", None)
            if all(isinstance(t, A.Name) for t in target.names):
                self.compile_expr(st.value)
                self.emit(O.Op.UNPACK, st, len(target.names),
                          -1 if star is None else star)
                for name_node in target.names:
                    self.store_name(name_node.id, st)
                return
            # M321：目标是下标 / 属性（或混着名字）。先把解出来的每个值落到
            # 隐藏临时槽，再**从左到右**逐个求值目标并写入：
            #   RHS 只求值一次；目标里的 obj / index 在赋值那一刻才求值。
            self.compile_expr(st.value)
            self.emit(O.Op.UNPACK, st, len(target.names),
                      -1 if star is None else star)
            slots = []
            for _t in target.names:
                slots.append(self.new_tmp())
            for slot in slots:
                self.emit(O.Op.STORE_FAST, st, slot)
            for tgt, slot in zip(target.names, slots):
                if isinstance(tgt, A.Name):
                    self.emit(O.Op.LOAD_FAST, st, slot)
                    self.store_name(tgt.id, st)
                elif isinstance(tgt, A.Subscript):
                    self.compile_expr(tgt.obj)
                    self.compile_expr(tgt.index)
                    self.emit(O.Op.LOAD_FAST, st, slot)
                    self.emit(O.Op.SET_ITEM, st)
                elif isinstance(tgt, A.Attr):
                    name_i = self.name_idx(tgt.attr)
                    self.compile_expr(tgt.obj)
                    self.emit(O.Op.LOAD_FAST, st, slot)
                    self.emit(O.Op.SET_ATTR, st, name_i)
                else:
                    raise JishiError("不支持的赋值目标",
                                     line=getattr(tgt, "line", st.line),
                                     col=getattr(tgt, "col", st.col))
            return
        if isinstance(target, A.Name):
            if st.op == "=":
                self.compile_expr(st.value)
                self.store_name(target.id, st)
            else:
                self.load_name(target.id, st)
                self.compile_expr(st.value)
                self.emit(O.Op.BIN_OP, st,
                          O.SYMBOL_TO_BINOP[st.op[:-1]])
                self.store_name(target.id, st)
            return
        if isinstance(target, A.Subscript):
            self.compile_expr(target.obj)
            self.compile_expr(target.index)
            if st.op == "=":
                self.compile_expr(st.value)
                self.emit(O.Op.SET_ITEM, st)
            else:
                self.emit(O.Op.DUP_TWO, st)
                self.emit(O.Op.GET_ITEM, st)
                self.compile_expr(st.value)
                self.emit(O.Op.BIN_OP, st, O.SYMBOL_TO_BINOP[st.op[:-1]])
                self.emit(O.Op.SET_ITEM, st)
            return
        if isinstance(target, A.Attr):
            name_i = self.name_idx(target.attr)
            self.compile_expr(target.obj)
            if st.op == "=":
                self.compile_expr(st.value)
                self.emit(O.Op.SET_ATTR, st, name_i)
            else:
                # 复合属性赋值：先读旧值再写回。树遍历解释器同样语义
                # （_do_assign 的 Attr 分支），两执行器保持一致
                self.emit(O.Op.DUP_TOP, st)
                self.emit(O.Op.GET_ATTR, st, name_i)
                self.compile_expr(st.value)
                self.emit(O.Op.BIN_OP, st, O.SYMBOL_TO_BINOP[st.op[:-1]])
                self.emit(O.Op.SET_ATTR, st, name_i)
            return
        raise JishiError("不支持的赋值目标", line=st.line, col=st.col)

    def _c_if(self, st: A.If):
        # 🔴 **M231 完整版**：`如果` 的每一段都是一个块（条件在外层求值）。
        段们 = getattr(st, "_体块们", [])
        end_jumps: list[int] = []
        for 序, (test, body) in enumerate(st.branches):
            self.compile_expr(test)
            jf = self.emit(O.Op.POP_JUMP_IF_FALSE, test)
            块 = 段们[序] if 序 < len(段们) else None
            self.进块体(块)
            self.compile_body(body)
            self.出块体(块)
            end_jumps.append(self.emit(O.Op.JUMP, st))
            self.patch(jf, self.here())
        if st.orelse is not None:
            序 = len(st.branches)
            块 = 段们[序] if 序 < len(段们) else None
            self.进块体(块)
            self.compile_body(st.orelse)
            self.出块体(块)
        end = self.here()
        for j in end_jumps:
            self.patch(j, end)

    # -- M231：块级作用域的四个小动作 ---------------------------------------

    def 进块体(self, 块信息) -> None:
        """压一层活跃块。`块信息` 是 `(体内绑定, 本块引入)`，`None` 表示空块。"""
        self.块栈.append(块信息[0] if 块信息 else set())

    def 出块体(self, 块信息) -> None:
        """弹一层，并把它**引入**的名字记进「已退出」（之后引用要报错）。

        ⚠️ 记的是「引入」（**只**含外层本来没有的名字），不是「体内绑定」
        （那里面还有「外层已有的」名字 —— 它们块外照样该能读，A2 口径）。
        """
        if self.块栈:
            self.块栈.pop()
        if 块信息:
            self.已退出块 |= 块信息[1]

    def 进块(self, st: A.Node) -> None:
        """进循环体（`遍历` / `循环` / `当`）—— 信息挂在节点上。"""
        self.进块体((getattr(st, "_块内绑定", set()),
                    getattr(st, "_块引入", set())))

    def 出块(self, st: A.Node) -> None:
        self.出块体((getattr(st, "_块内绑定", set()),
                    getattr(st, "_块引入", set())))

    def 发新建单元(self, st: A.Node) -> None:
        """**M231**：循环体开头「重建单元」—— 让这一轮造出来的闭包抓到自己那份。

        只对**被闭包捕获的**（`cellvars` 里的）发：没被捕获的变量在槽位里每轮
        覆盖，行为本来就对，多发一条指令纯浪费。
        """
        scope = self.scope
        for 名 in sorted(getattr(st, "_块内绑定", set())):
            if 名 in scope.cellvars:
                self.emit(O.Op.NEW_CELL, st, scope.cell_index(名))

    def _c_for(self, st: A.For):
        self.compile_expr(st.iter)
        self.emit(O.Op.GET_ITER, st)
        setup = self.emit(O.Op.SETUP_LOOP, st)
        top = self.here()
        patch_top = self.emit(O.Op.FOR_ITER, st)
        # 🔴 M231：**先重建单元，再存循环变量** —— 顺序反了就把这一轮的值
        #    写进上一轮的 cell 里，闭包抓到的还是最后一轮（改了等于没改）。
        self.发新建单元(st)
        self.store_name(st.target.id, st)
        self.进块(st)
        self.compile_body(st.body)
        self.出块(st)
        self.emit(O.Op.JUMP, st, top)
        # 迭代结束：FOR_ITER 已弹出迭代器
        exit_iter = self.here()
        self.emit(O.Op.POP_BLOCK, st)
        end_jump = self.emit(O.Op.JUMP, st)
        # 中断：栈被回退到 SETUP_LOOP 处（迭代器还在），手动弹出
        cleanup = self.here()
        self.emit(O.Op.POP_TOP, st)
        self.emit(O.Op.POP_BLOCK, st)
        end = self.here()
        self.patch(patch_top, exit_iter)
        self.patch(end_jump, end)
        self.patch(setup, top, "a")        # 继续 → 回到 FOR_ITER
        self.patch(setup, cleanup, "b")    # 中断 → 清理后出循环

    def _c_loop(self, st: A.Loop):
        slot = self.new_tmp()
        self.compile_expr(st.times)
        self.emit(O.Op.LOOP_SETUP, st, slot)
        setup = self.emit(O.Op.SETUP_LOOP, st)
        top = self.here()
        self.emit(O.Op.LOAD_FAST, st, slot)
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(0))
        self.emit(O.Op.COMPARE, st, O.CmpOp.GT)
        to_exit = self.emit(O.Op.POP_JUMP_IF_FALSE, st)
        # M231：每轮开头重建被捕获变量的单元
        self.发新建单元(st)
        self.进块(st)
        self.compile_body(st.body)
        self.出块(st)
        cont = self.here()
        self.emit(O.Op.LOAD_FAST, st, slot)
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(1))
        self.emit(O.Op.BIN_OP, st, O.BinOp.SUB)
        self.emit(O.Op.STORE_FAST, st, slot)
        self.emit(O.Op.JUMP, st, top)
        exit_at = self.here()
        self.emit(O.Op.POP_BLOCK, st)
        end = self.here()
        self.patch(to_exit, exit_at)
        self.patch(setup, cont, "a")
        self.patch(setup, exit_at, "b")

    def _c_while(self, st: A.While):
        setup = self.emit(O.Op.SETUP_LOOP, st)
        top = self.here()
        self.compile_expr(st.test)
        to_exit = self.emit(O.Op.POP_JUMP_IF_FALSE, st)
        # M231：同 _c_loop
        self.发新建单元(st)
        self.进块(st)
        self.compile_body(st.body)
        self.出块(st)
        self.emit(O.Op.JUMP, st, top)
        exit_at = self.here()
        self.emit(O.Op.POP_BLOCK, st)
        end = self.here()
        self.patch(to_exit, exit_at)
        self.patch(setup, top, "a")
        self.patch(setup, exit_at, "b")

    def _emit_function_object(self, st) -> None:
        """把 FuncDef / Lambda 编译成**一个留在栈上的函数对象**。

        闭包单元、默认值求值、MAKE_FUNCTION 三件事对具名函数和匿名函数
        完全一样，因此共用这一处（M24.4 抽出来的）。调用方负责决定这个
        函数对象接下来怎么用：具名函数 `store_name` 存起来，匿名函数直接
        当着表达式的结果用。
        """
        sub_scope = self.func_scopes[id(st)]
        code = self._make_code(st, sub_scope)
        code_idx = len(self.cmod.codes)
        self.cmod.codes.append(code)

        # 闭包：按子作用域 freevars 顺序，从当前帧取单元
        cur = self.scope
        for name in code.freevars:
            self.emit(O.Op.LOAD_CELL, st, cur.cell_index(name))
        # 默认参数：在定义处作用域求值，压栈（M7）。
        # ⚠️ `st.defaults` 与形参**等长对齐**（`None` = 该参数没默认值），
        # 所以只把非 `None` 的压栈并计数 —— 字节码里的 `ndefaults` 就是
        # 「尾部有几个参数带默认值」。值本身可能是 `空`，那是**值**层面的事，
        # 在运行期用「紧凑尾部 + 按下标折算」处理（别拿 `空` 当哨兵）。
        ndefaults = 0
        for d in st.defaults:
            if d is not None:
                self.compile_expr(d)
                ndefaults += 1
        self.emit(O.Op.MAKE_FUNCTION, st, code_idx, len(code.freevars),
                  ndefaults)

        # 进入函数体继续发射
        saved_code, saved_scope = self.code, self.scope
        # M231：函数是一个**新的块边界** —— 里面/外面的「已退出块」互不相干
        saved_块栈, saved_已退出 = self.块栈, self.已退出块
        self.块栈, self.已退出块 = [], set()
        self.code, self.scope = code, sub_scope
        self._c_check_annotations(st)
        self.compile_body(st.body)
        # 隐式「返回 空」：与树遍历一致（exec_block 跑完返回 None）。
        # 函数体末尾已有 RETURN 时这两条不可达，但能兜住所有提前跳出的路径。
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(None))
        self.emit(O.Op.RETURN, st)
        self.code, self.scope = saved_code, saved_scope
        self.块栈, self.已退出块 = saved_块栈, saved_已退出

    def _c_funcdef(self, st: A.FuncDef):
        self._emit_function_object(st)
        self.store_name(st.name, st)

    # 类定义：压基类（若有）+ 逐个方法 + 类名，最后 BUILD_CLASS 组装
    def _c_classdef(self, st: A.ClassDef):
        # 类定义本身也是一条语句，先占一条指令：类体里第一个方法/类变量的
        # 首指令与「类定义的首指令」会是同一条（类定义还没发射任何东西时
        # 就开始编类体了），两条语句抢一个指令下标，标记只能活一个——
        # 少了这条空操作，「函数 方法(自身)：」那一行就永远停不住（M39 踩到）。
        self._emit_nop(st)
        # 基类在最底（若有）
        if st.base is not None:
            self.load_name(st.base, st)

        n_methods = 0
        value_slots: list[tuple[A.Node, int]] = []   # 类变量：值先算好，最后挂上
        for node in st.body:
            if isinstance(node, A.Pass):
                # 空类占位（`:`）：同样占一条指令，让这一行在调试器里停得住
                self._emit_nop(node)
            elif isinstance(node, A.Assign):
                # 类变量（M23.3）：值在「定义类的外层作用域」求值。
                # **求值就地进行**（占一个临时槽），等类造出来再 SET_ATTR ——
                # 这样副作用的发生顺序与树遍历（源码顺序）一致。
                # 以前是「先造类、再按源码顺序求值」，于是同一个程序在两个
                # 执行器里副作用顺序不同（调试器看到的语句顺序也不同，M39 发现）。
                start = len(self.code.instrs)
                slot = self.new_tmp()
                self.compile_expr(node.value)
                self.emit(O.Op.STORE_FAST, node, slot)
                value_slots.append((node, slot))
                self._mark_start(start, node)
            elif isinstance(node, A.FuncDef):
                # 方法定义也是**一条语句**（树遍历里调试器会停在这一行，
                # 见 interpreter._do_classdef 里的 before_stmt），所以要打标
                start = len(self.code.instrs)
                sub_scope = self.func_scopes[id(node)]
                code = self._make_code(node, sub_scope)
                code_idx = len(self.cmod.codes)
                self.cmod.codes.append(code)
                # 方法：闭包单元 + MAKE_FUNCTION（不进作用域，压栈留待组装）
                cur = self.scope
                for name in code.freevars:
                    self.emit(O.Op.LOAD_CELL, node, cur.cell_index(name))
                ndefaults = 0
                for d in getattr(node, "defaults", []) or []:
                    if d is not None:
                        self.compile_expr(d)
                        ndefaults += 1
                self.emit(O.Op.MAKE_FUNCTION, node, code_idx,
                          len(code.freevars), ndefaults)
                n_methods += 1
                # 进入方法体继续发射
                saved_code, saved_scope = self.code, self.scope
                saved_块栈, saved_已退出 = self.块栈, self.已退出块
                self.块栈, self.已退出块 = [], set()
                self.code, self.scope = code, sub_scope
                # 方法的类型标注校验（M24.3/M25）：方法与普通函数走的是两条
                # 发射路径（这里为了把方法函数对象留在栈上待 BUILD_CLASS），
                # 所以这行不能漏——否则「写在方法上的标注」在字节码执行器里
                # 等于没写，只有树遍历会查。
                self._c_check_annotations(node)
                self.compile_body(node.body)
                self.emit(O.Op.LOAD_CONST, node, self.const_idx(None))
                self.emit(O.Op.RETURN, node)
                self.code, self.scope = saved_code, saved_scope
                self.块栈, self.已退出块 = saved_块栈, saved_已退出
                self._mark_start(start, node)

        # 栈 [基类?, 方法..., 类名] → 类
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(st.name))
        self.emit(O.Op.BUILD_CLASS, st, n_methods, 1 if st.base else 0)

        # 类变量（M23.3）：类造好后逐个挂上。栈上此时是 [类]，
        # 每次 DUP_TOP 出一份「目标」，再压入值，SET_ATTR 吃掉值和那份目标，
        # 原类仍留在栈上留给下一次——这样连续多个类变量也对。
        # 值是**在源码位置**就算好的（见上面的 value_slots），这里只负责挂。
        for node, slot in value_slots:
            self.emit(O.Op.DUP_TOP, node)
            self.emit(O.Op.LOAD_FAST, node, slot)
            self.emit(O.Op.SET_ATTR, node, self.name_idx(node.target.id))

        self.store_name(st.name, st)

    # 记录类型（M320）：栈 [记录名, 字段名×n, 默认值×d] → BUILD_RECORD n, 必填数
    def _c_recorddef(self, st: A.RecordDef):
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(st.name))
        for fname, _d in st.fields:
            self.emit(O.Op.LOAD_CONST, st, self.const_idx(fname))
        n_required = 0
        for _fname, d in st.fields:
            if d is None:
                n_required += 1
            else:
                self.compile_expr(d)
        self.emit(O.Op.BUILD_RECORD, st, len(st.fields), n_required)
        self.store_name(st.name, st)

    def _c_check_annotations(self, st: A.FuncDef):
        """在函数体最前面发射「按类型标注校验实参」（M24.3）。

        为什么要发射成字节码、而不是在调用方（Python 侧）校验：
        三个执行器里，参数绑定分别在 Python（树遍历/参考 VM）和 C（C VM）
        完成，只有「把校验放进函数自己的代码」才能让三者走**同一条**路径，
        不必改 C，也不会出现「某个执行器不检查」的语义偏差。

        只有写了标注的参数才产生指令；没写标注的函数一个字节都不多。
        不认识类型名由 `检查实参` 内部跳过（标注释义为文档）。
        """
        anns = list(getattr(st, "annotations", []) or [])
        if not anns:
            return
        checked = [(i, name) for i, name in enumerate(anns) if name]
        if not checked:
            return

        self.load_name("检查实参", st)
        # 扁平描述：[参数名, 类型名, …]
        for i, name in checked:
            self.emit(O.Op.LOAD_CONST, st, self.const_idx(st.params[i]))
            self.emit(O.Op.LOAD_CONST, st, self.const_idx(name))
        self.emit(O.Op.BUILD_LIST, st, len(checked) * 2)
        # 实参值列表（顺序与描述一致）
        for i, _name in checked:
            self.load_name(st.params[i], st)
        self.emit(O.Op.BUILD_LIST, st, len(checked))
        self.emit(O.Op.LOAD_CONST, st, self.const_idx(st.name))
        self.emit(O.Op.CALL, st, 3, -1)
        self.emit(O.Op.POP_TOP, st)

    def _make_code(self, st: A.FuncDef, scope: _Scope) -> O.Code:
        cellnames = sorted(scope.cellvars)
        cellvars = set(cellnames)
        locals_ordered = [p for p in st.params if p not in cellvars]
        locals_ordered += sorted(scope.bound - cellvars - set(st.params))
        # 参数槽位映射：被捕获的参数进闭包单元，其余按出现顺序占局部槽
        param_local: list[int] = []
        param_cell: list[int] = []
        slot = 0
        for p in st.params:
            if p in cellvars:
                param_local.append(-1)
                param_cell.append(cellnames.index(p))
            else:
                param_local.append(slot)
                param_cell.append(-1)
                slot += 1
        # 「本函数赋过值、外层也有同名变量」的槽位：赋值前读取会撞上
        # 「赋值即局部」的规则，给一句说得清原因的提示
        slot_of = {n: i for i, n in enumerate(locals_ordered)}
        outer_bound: set[str] = set()
        e = scope.parent
        while e is not None:
            outer_bound |= e.bound
            outer_bound |= e.cellvars
            e = e.parent
        local_hints: dict[int, str] = {}
        for name in sorted((set(locals_ordered) | cellvars) & outer_bound):
            slot = slot_of.get(name)
            if slot is None:
                continue
            # 文本来自 runtime 的单一来源：树遍历侧报同一条错时用的是同一份
            # 文案（M40 起三执行器的报错要对拍，差一个字都算不一致）
            from .runtime import UNBOUND_SHADOW_HINT
            local_hints[slot] = UNBOUND_SHADOW_HINT.format(name=name)

        return O.Code(
            name=st.name,
            params=list(st.params),
            param_idx=[self.name_idx(p) for p in st.params],
            param_local=param_local,
            param_cell=param_cell,
            # 形参种类（M25）：与 params 对齐；缺省（老 AST / 匿名函数未填）当普通
            param_kind=list(getattr(st, "param_kind", []) or [])
                       or [O.ParamKind.NORMAL] * len(st.params),
            nlocals=len(locals_ordered),
            local_names=locals_ordered,
            cellvars=cellnames,
            freevars=sorted(scope.freevars),
            local_hints=local_hints,
            firstlineno=st.line,
            # M199 / E5：包内函数由 `localpkg` 在 AST 上打好标记（见 `_标记来源`）
            src_file=getattr(st, "__src_file", "") or "",
            src_start=getattr(st, "__src_start", 0) or 0,
        )

    # ⚠️ **M277 的成员检查不在这里** —— 它在 `oracle/jishi/checker.py`\n    #    （`_未知模块成员`）和 `rust/src/checker.rs`。\n    #    放在编译器里会让两个前端的字节码不一致（`test_m62` 逐字节比）。\n    #    本文件只保留 `_模块成员表()` 给 checker 用。\n
    def _c_import(self, st: A.Import):
        alias_i = -1
        if st.alias:
            alias_i = self.name_idx(st.alias)
        # b 编码导入来源：0=标准库 1=python 2=本地包
        src = 1 if st.from_python else (2 if st.from_local else 0)
        self.emit(O.Op.IMPORT, st, self.name_idx(st.name), src, alias_i)
        名 = st.alias or st.name
        self.store_name(名, st)
        # 🔴 **M277：记下「这个名字是模块」**，供 `A.Attr` 做成员检查。
        #
        # ⚠️ **只记标准库**（`src == 0`）：Python 模块 / 本地包的成员表在编译期
        #    不可靠（`from python` 要看装了没、本地包要展开依赖链），查它们会误报。
        if src == 0:
            self.模块名们.add(名)

    # 尝试 / 捕获 / 最终（M5a）
    #
    # 布局（SETUP_TRY 的 a=捕获入口 b=finally入口，-1 表示无）：
    #     SETUP_TRY  catch, fin
    #     <尝试块>
    #     POP_TRY
    #     JUMP       fin_start          # 正常路径
    # catch:                             # 栈顶 = 异常对象（VM 放入）
    #     CHECK_SIGNAL reraise          # 中断/继续不进捕获 → 走 finally+重抛
    #     <逐个捕获：条件/MATCH_EXC/POP_JUMP_IF_FALSE/存名字/
    #              SETUP_TRY catch_body_err, fin/块体/POP_TRY/JUMP fin_start>
    # reraise:                          # 栈顶 = 未匹配异常或信号
    #     <finally 副本>
    #     THROW                          # 继续向外传播
    # catch_body_err:                   # 栈顶 = 捕获体抛出的新异常或信号
    #     CHECK_SIGNAL reraise          # 信号 → finally+重抛
    #     THROW                          # 错误 → 直接重抛（**不跑 finally**）
    # fin_start:                         # 正常路径的 finally（无则直接 after）
    #     <finally 副本>
    #     END_FINALLY                    # 有挂起返回则继续返回，否则 fall through
    # after:
    #
    # ⚠️ **每个捕获体外面再套一层 `SETUP_TRY`**（R6 收口，D73 §五）：
    # 异常分发到 catch 时，外层 `SETUP_TRY` 已经被 `dispatch_exception` **弹掉了**，
    # 于是捕获体里 `返回` / `中断` / `继续` 时栈上没有任何 handler ——
    # `step_return` / `dispatch_signal` 找不到 finally，就**跳过最终块**了。
    # 而规范（树遍历解释器）要求捕获体里的控制信号**也要跑最终块**。
    # 解法：给捕获体再包一层只有 finally 的 handler（`catch_ip = catch_body_err`），
    # 这样 `返回` 走 `finally_ip`、`中断/继续` 走 `catch_ip`（CHECK_SIGNAL 分流），
    # 都落进最终块。捕获体**自己抛新错误**则走 `catch_body_err` 的 THROW **直接重抛**
    # （不跑最终 —— 这是既有的「捕获体出错最终不跑」口径，照 interpreter._do_try）。
    def _c_try(self, st: A.Try):
        setup = self.emit(O.Op.SETUP_TRY, st)
        # 🔴 **M231 完整版**：`尝试` 体是一个块（`捕获` 体、`最终` 体各自一个）
        尝试块 = getattr(st, "_尝试块", None)
        self.进块体(尝试块)
        self.compile_body(st.body)
        self.出块体(尝试块)
        self.emit(O.Op.POP_TRY, st)
        to_fin = self.emit(O.Op.JUMP, st)          # 正常路径 → fin_start

        catch_at = self.here()
        to_reraise = self.emit(O.Op.CHECK_SIGNAL, st)
        handler_done: list[int] = []               # 各捕获体结束的 JUMP（回填到 fin_start）
        inner_setups: list[int] = []               # 各捕获体的内层 SETUP_TRY（回填 a/b）
        has_fin = st.finalbody is not None
        for h in st.handlers:
            if h.type is not None:
                # ⚠️ **这里原先有一句 `DUP_TOP`，是错的**（2026-09-26 修）：
                # `MATCH_EXC` 的实现是「弹出 cond、**读**栈顶的 err（不弹）、压结果」，
                # 所以 `DUP_TOP` 复制出来的那份 err **再没人弹**，会永久留在栈上。
                # 平时看不出来，但只要「循环体里 `尝试/捕获`、捕获完**继续循环**」，
                # 下一次 `FOR_ITER` 的 `stack[-1]` 就是那个异常对象 →
                # `TypeError: 'RunTypeError' object is not an iterator`。
                # 三执行器共用这份字节码，所以 Python VM / C VM / Node / Rust 一起崩，
                # 只有树遍历（走 Python 的 try/except）是对的 —— 对拍才抓得住。
                # 栈推演（现在的布局）：
                #   [err] → compile_expr(type) → [err, cond]
                #   MATCH_EXC                   → [err, bool]
                #   POP_JUMP_IF_FALSE           → [err]
                #   store_name / POP_TOP        → []        ✓ 干净
                self.compile_expr(h.type)          # [err, cond]
                self.emit(O.Op.MATCH_EXC, h)       # [err, bool]
                to_next = self.emit(O.Op.POP_JUMP_IF_FALSE, h)
                if h.name:                          # 匹配成功：绑定 e
                    self.store_name(h.name, h)
                else:
                    self.emit(O.Op.POP_TOP, h)
            else:
                # 裸捕获：全接（信号已被 CHECK_SIGNAL 排除在 reraise）
                if h.name:
                    self.store_name(h.name, h)
                else:
                    self.emit(O.Op.POP_TOP, h)
            # ⚠️ **内层 SETUP_TRY 覆盖捕获体**（见函数头注释）：只有带「最终」块
            # 才需要（没最终块就没有「跳过 finally」的 bug）。a/b 稍后回填。
            if has_fin:
                inner_setups.append(self.emit(O.Op.SETUP_TRY, h))
            捕获块们 = getattr(st, "_捕获块们", [])
            序 = st.handlers.index(h)
            块 = 捕获块们[序] if 序 < len(捕获块们) else None
            self.进块体(块)
            self.compile_body(h.body)
            self.出块体(块)
            if has_fin:
                self.emit(O.Op.POP_TRY, h)
            handler_done.append(self.emit(O.Op.JUMP, h))
            if h.type is not None:
                self.patch(to_next, self.here())   # 不匹配 → 下一个捕获

        # 未匹配路径：执行 finally 后继续抛（栈顶的 err 由 THROW 弹出）。
        # 也是「信号（尝试体/捕获体）」的重抛入口 —— 三者都走「finally + THROW」。
        reraise_at = self.here()
        if has_fin:
            最终块 = getattr(st, "_最终块", None)
            self.进块体(最终块)
            self.compile_body(st.finalbody)
            self.出块体(最终块)
        self.emit(O.Op.THROW, st)

        # 捕获体自己抛出的新异常：直接重抛（**不跑 finally**，见函数头注释）。
        # 只有「有捕获体（inner_setups 非空）」才有这条路（裸 try/finally 没有捕获体，
        # 就没有「捕获体抛错」这回事）。
        catch_body_err: int | None = None
        to_reraise2: int | None = None
        if inner_setups:
            catch_body_err = self.here()
            # 信号（捕获体里的 中断/继续）→ reraise（finally + 重抛）；错误 → 下一句
            # THROW 直接重抛。⚠️ 这个 CHECK_SIGNAL 的目标**也要回填**（D73 §五 修）。
            to_reraise2 = self.emit(O.Op.CHECK_SIGNAL, st)
            self.emit(O.Op.THROW, st)              # 错误 → 直接重抛

        # 正常路径的 finally
        fin_start = self.here()
        if has_fin:
            最终块 = getattr(st, "_最终块", None)
            self.进块体(最终块)
            self.compile_body(st.finalbody)
            self.出块体(最终块)
            self.emit(O.Op.END_FINALLY, st)

        # `after` = 整条 `尝试` 语句结束的位置。它同时是**捕获区的右边界**
        # （M148 异常链）：`catch_at <= ip < after` 就说明「本帧正在处理
        # 这条 `尝试` 捕获的那个异常」——执行器据此给新抛出的错误挂「起因」。
        #
        # 为什么右边界取 `after` 而不是 `fin_start`：`最终` 块里的 `抛出`
        # 也算「在处理它」（Python 的 `__context__` 同样如此）；而 reraise 那条
        # 路上的 finally 副本本来就在 `after` 之前，两个副本口径才一致。
        # 过了 `after` 就出了这条语句，再抛的错误跟这里捕获的东西无关。
        after_at = self.here()

        # 回填跳转
        self.patch(setup, catch_at, "a")
        self.patch(setup, fin_start if has_fin else -1, "b")
        self.patch(setup, after_at, "c")           # 捕获区右边界（M148）
        self.patch(to_fin, fin_start)
        self.patch(to_reraise, reraise_at)
        if to_reraise2 is not None:
            self.patch(to_reraise2, reraise_at)
        for j in inner_setups:
            self.patch(j, catch_body_err, "a")
            self.patch(j, fin_start, "b")
        for j in handler_done:
            self.patch(j, fin_start)

    def _c_raise(self, st: A.Raise):
        if st.value is not None:
            self.compile_expr(st.value)
            self.emit(O.Op.THROW, st)
        else:
            # M220：**裸 `抛出`** = 重抛当前正在处理的异常（`a = 1` 是给 VM 的标记）。
            # `抛出 空` 是另一回事：抛一个消息为「空」的通用异常，行为不变。
            self.emit(O.Op.LOAD_CONST, st, self.const_idx(None))
            self.emit(O.Op.THROW, st, a=1)

    # -- 表达式 -------------------------------------------------------------

    def compile_expr(self, e: A.Node):
        if isinstance(e, A.Num):
            self.emit(O.Op.LOAD_CONST, e, self.const_idx(e.value))
        elif isinstance(e, A.Str):
            self.emit(O.Op.LOAD_CONST, e, self.const_idx(e.value))
        elif isinstance(e, A.Name):
            if e.id == "空":        # 与树遍历一致：空 是常量，不走名字查找
                self.emit(O.Op.LOAD_CONST, e, self.const_idx(None))
            else:
                self.load_name(e.id, e)
        elif isinstance(e, A.List):
            for el in e.elements:
                self.compile_expr(el)
            self.emit(O.Op.BUILD_LIST, e, len(e.elements))
        elif isinstance(e, A.Dict):
            for k, v in zip(e.keys, e.values):
                self.compile_expr(k)
                self.compile_expr(v)
            self.emit(O.Op.BUILD_DICT, e, len(e.keys))
        elif isinstance(e, A.Comprehension):
            self._c_comprehension(e)
        elif isinstance(e, A.BinOp):
            self.compile_expr(e.left)
            self.compile_expr(e.right)
            self.emit(O.Op.BIN_OP, e, O.SYMBOL_TO_BINOP[e.op])
        elif isinstance(e, A.UnaryOp):
            self.compile_expr(e.operand)
            self.emit(O.Op.UNARY_OP, e, O.SYMBOL_TO_UNOP[e.op])
        elif isinstance(e, A.BoolOp):
            self._c_boolop(e)
        elif isinstance(e, A.Lambda):
            # 匿名函数（M24.4）：函数对象直接留在栈上当表达式结果
            self._emit_function_object(e)
        elif isinstance(e, A.Compare):
            self._c_compare(e)
        elif isinstance(e, A.Call):
            self._c_call(e)
        elif isinstance(e, A.Attr):
            # 🔴 **M277 / 磐石 IDE 的 O-13：编译期查「已知模块的未知成员」。**
            #
            # 以前 `路径.目录名("D:/a/b")`（`目录名` 不存在）能过静态检查
            # （`{"ok": true, "issues": []}`），**跑到那一行才报 E0302**。
            # 而内置模块的成员表**编译期就有**（`stdlib_sigs.json`）——
            # 模块成员拼错是最常见的手滑，反馈延迟不该是「跑到那行」。
            #
            # 三条克制（宁可漏报，不可误报 —— 误报会让用户关掉检查）：
            #   ① **只查标准库模块**（`from python` / `本地包` 的成员表编译期不可靠）；
            #   ② **只查「名字直接是模块」**的形态（`X.成员`），不查 `a.b.c` 那种链；
            #   ③ **模块名被用户重新绑定时不查**（`令 路径 = [1,2]` 之后 `路径.追加` 是列表方法）。
            # ⚠️ **这里不查成员**：`Attr` 也是「当值用」的形态（`数学.圆周率` 是常量），
            #    而成员表**只收函数** ⇒ 在这一层查会把常量报成「未知成员」。
            #    检查挪到 `_c_call`（那里确定是**调用**）。
            self.compile_expr(e.obj)
            self.emit(O.Op.GET_ATTR, e, self.name_idx(e.attr))
        elif isinstance(e, A.Slice):
            # 切片本身也是值（M24.2）：读 a[1:3] 与写 a[1:3] = … 共用这条路径
            self._c_slice(e, e)
        elif isinstance(e, A.Subscript):
            self.compile_expr(e.obj)
            self.compile_expr(e.index)
            self.emit(O.Op.GET_ITEM, e)
        else:
            raise JishiError(f"还不支持的表达式：{type(e).__name__}",
                             line=getattr(e, "line", 1),
                             col=getattr(e, "col", 1))

    def _c_slice(self, s: A.Slice, host: A.Node):
        """编译切片：按 start/stop/step 是否存在，依次压栈，用位标志标记（M18.1）。"""
        flags = 0
        # 压栈顺序：start, stop, step（存在才压），flags 位标记哪些存在
        if s.start is not None:
            self.compile_expr(s.start)
            flags |= 1
        if s.stop is not None:
            self.compile_expr(s.stop)
            flags |= 2
        if s.step is not None:
            self.compile_expr(s.step)
            flags |= 4
        self.emit(O.Op.BUILD_SLICE, host, flags)

    def _c_boolop(self, e: A.BoolOp):
        # 与树遍历一致：结果一定是真/假，不是短路值本身
        jump_op = (O.Op.POP_JUMP_IF_FALSE if e.op == "与"
                   else O.Op.POP_JUMP_IF_TRUE)
        to_end = []
        for v in e.values[:-1]:
            self.compile_expr(v)
            to_end.append(self.emit(jump_op, v))
        self.compile_expr(e.values[-1])
        last_jump = self.emit(jump_op, e)
        # 全部通过
        self.emit(O.Op.LOAD_CONST, e,
                  self.const_idx(True if e.op == "与" else False))
        end_jump = self.emit(O.Op.JUMP, e)
        short_at = self.here()
        self.emit(O.Op.LOAD_CONST, e,
                  self.const_idx(False if e.op == "与" else True))
        end = self.here()
        for j in to_end:
            self.patch(j, short_at)
        self.patch(last_jump, short_at)
        self.patch(end_jump, end)

    def _c_compare(self, e: A.Compare):
        """链式比较：1 < x < 5，中途短路，结果为布尔。

        中间每一对的栈布局（以 ``L < R`` 为例，R 要留给下一对）：
        ``[L] → 求值 R → [L,R] → DUP_TOP → [L,R,R] → ROT_THREE → [R,L,R]
        → COMPARE → [R, 布尔]``
        - 布尔为假：``JUMP_IF_FALSE_OR_POP`` 保留栈顶跳走 → ``[R, 假]``
        - 布尔为真：弹出布尔 → ``[R]``，R 成为下一对的左值
        """
        n = len(e.ops)
        self.compile_expr(e.left)
        short_jumps: list[int] = []
        for i, (op, comp) in enumerate(zip(e.ops, e.comparators)):
            last = (i == n - 1)
            self.compile_expr(comp)
            if not last:
                self.emit(O.Op.DUP_TOP, e)
                self.emit(O.Op.ROT_THREE, e)      # [L,R,R] → [R,L,R]
            self.emit(O.Op.COMPARE, e, O.SYMBOL_TO_CMPOP[op])
            if not last:
                short_jumps.append(self.emit(O.Op.JUMP_IF_FALSE_OR_POP, e))
        # 走到这里说明每一对都成立，栈顶就是最终布尔值
        if short_jumps:
            end_jump = self.emit(O.Op.JUMP, e)
            # 短路出口：栈上是 [中间值, 假] → 交换后丢掉中间值，只留「假」
            short_at = self.here()
            self.emit(O.Op.ROT_TWO, e)
            self.emit(O.Op.POP_TOP, e)
            end = self.here()
            for j in short_jumps:
                self.patch(j, short_at)
            self.patch(end_jump, end)

    def _顶层名字们(self) -> list[str]:
        """M242 / I2-③：**文件顶层定义过的名字**（`令` / `函数` / `类`）。

        🔴 与 `interpreter.py::顶层名字们` 和 `rust/src/run.rs::顶层名字们`
        **同一口径**（扫 AST 的 `body`、只取 `Assign`/`FuncDef`/`ClassDef`、
        排 `_` 开头、排序、最多 12 个）—— 三处不一致会让 `check_engines` 红。
        """
        if self.program is None:
            return []
        出 = []
        for st in self.program.body:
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

    def _c_call(self, e: A.Call):
        # ⚠️ **M277 的成员检查不在这一层。**
        #
        # 原因：`test_m62` 要求**两个前端（Python / Rust）的字节码逐字节一致**。
        # 在这一层抛 E0302 会让 Python 前端「不产出字节码」，而 Rust 前端没有
        # 成员表（`frontend` 是独立 crate）⇒ 两边产物立刻不一致
        # （实测：`tests/error_cases/78_模块_名字压根不存在.jsh` 一红一串）。
        #
        # ⇒ 检查放在 **`checker.py` / `checker.rs`**（静态检查），两处都给同一句话。
        #   `jishi check` 另外调一遍 `check_program`（见 cli.py），所以命令行也报得到。
        # 🔴 M240 / W8：`是实例(值, 字典)` —— 第二参如果是**内建类型名**且这个名字
        # 当前**没有绑定**（用户没定义同名变量），就编成字符串常量，等价
        # `是实例(值, "字典")`。`营造框架`（W8）里大家就是这么写的。
        # ⚠️ 已绑定的照旧（用户真写了 `令 字典 = …` 就以变量为准）。
        if (isinstance(e.func, A.Name) and e.func.id == "是实例"
                and len(e.args) == 2 and not e.keywords
                and isinstance(e.args[1], A.Name)
                and e.args[1].id in _内建类型名
                and e.args[1].id not in self.scope.bound):
            self.compile_expr(e.func)
            self.compile_expr(e.args[0])
            self.emit(O.Op.LOAD_CONST, e.args[1], self.const_idx(e.args[1].id))
            self.emit(O.Op.CALL, e, 2, -1)
            return
        # M11 优化：X.追加(单参数) → LIST_APPEND 指令，省一次 getattr 回调
        if (not e.keywords and len(e.args) == 1
                and isinstance(e.func, A.Attr)
                and e.func.attr == "追加"):
            self.compile_expr(e.func.obj)
            self.compile_expr(e.args[0])
            self.emit(O.Op.LIST_APPEND, e)
            return
        self.compile_expr(e.func)
        for a in e.args:
            self.compile_expr(a)
        kw_i = -1
        if e.keywords:
            kw_i = self.kw_idx([name for name, _ in e.keywords])
            for _name, v in e.keywords:
                self.compile_expr(v)
        self.emit(O.Op.CALL, e, len(e.args), kw_i)

    def _c_comprehension(self, e: A.Comprehension):
        """推导式（M7）：编译为「临时结果 + 迭代 + 条件 + 追加」的指令序列。

        循环变量与「遍历」语句一致（写入当前作用域），结果存隐藏临时槽。
        """
        tmp = self.new_tmp()
        # 结果槽：空列表 / 空字典
        if e.kind == "list":
            self.emit(O.Op.BUILD_LIST, e, 0)
        else:
            self.emit(O.Op.BUILD_DICT, e, 0)
        self.emit(O.Op.STORE_FAST, e, tmp)

        # 迭代
        self.compile_expr(e.iter)
        self.emit(O.Op.GET_ITER, e)
        top = self.here()
        patch_exit = self.emit(O.Op.FOR_ITER, e)
        self.store_name(e.target.id, e.target)

        # 条件（可选）
        skip = None
        if e.condition is not None:
            self.compile_expr(e.condition)
            skip = self.emit(O.Op.POP_JUMP_IF_FALSE, e.condition)

        # 追加元素
        if e.kind == "list":
            self.emit(O.Op.LOAD_FAST, e, tmp)
            self.emit(O.Op.GET_ATTR, e, self.name_idx("追加"))
            self.compile_expr(e.elt)
            self.emit(O.Op.CALL, e, 1, -1)
            self.emit(O.Op.POP_TOP, e)      # 追加返回 空，丢弃
        else:
            self.emit(O.Op.LOAD_FAST, e, tmp)
            self.compile_expr(e.key)
            self.compile_expr(e.value)
            self.emit(O.Op.SET_ITEM, e)

        cont = self.here()
        if skip is not None:
            self.patch(skip, cont)
        self.emit(O.Op.JUMP, e, top)

        exit_at = self.here()
        self.patch(patch_exit, exit_at)
        self.emit(O.Op.LOAD_FAST, e, tmp)   # 结果入栈


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def compile_program(program: A.Program, filename: str = "<输入>",
                    source_lines: Optional[list[str]] = None) -> O.CompiledModule:
    """把 AST 编译成 CompiledModule。

    📌 **M287** 删掉了 `fuse_method_call` 开关与它产出的 `METHOD_CALL`：
    那是 C VM 专属的融合指令（省一次宿主回调），C VM 退役后没人认识它。
    `X.方法(实参)` 现在一律编译成 `GET_ATTR` + `CALL` —— 语义完全相同，
    只是对 Python VM / Rust VM 来说本来就是这条路。
    """
    # 🔴 **M296 / B2**：先查「函数里漏写 `令` 的赋值」——必须**在展开之前**。
    #
    # 为什么在展开之前：`localpkg.expand` 会把**包的源码包进一个外壳函数**
    # （`__本地包_X__()`）。包源码里的顶层裸赋值本来完全正当（模块级），
    # 包进函数之后就变成「函数里漏写 `令`」了 —— 那是**我们的展开**造成的，
    # 不是用户写错了。树遍历那边看不到展开后的 AST，两边口径也就对不上。
    # ⇒ 判据只认**用户写下来的那份源码**。
    from . import declcheck

    declcheck.检查(program, filename)

    # M145：先把「本地包」展开进来（`导入 图片格式转换 从 本地包` →
    # `图片格式转换 = $造模块("图片格式转换", __本地包_图片格式转换__())`）。**放在基石库层之前** ——
    # 包的源码里如果又写了 `导入 统计`，下一行就会连它一起展开。
    from . import localpkg

    program = localpkg.expand(program, filename)

    # M52：先把「用基石写的标准库」展开进本程序（`导入 统计` →
    # `统计 = __基石库_统计__()`）。放在最前面，改写后的 AST 才参与
    # 作用域分析与报错行列。详细设计见 `jishilib.py` 的模块文档。
    from . import jishilib

    program = jishilib.expand(program)

    cmod = O.CompiledModule(filename=filename)
    main = O.Code(name="<模块>", firstlineno=1)
    cmod.codes.append(main)

    func_scopes: dict[int, _Scope] = {}
    root = _Scope(MODULE_SCOPE, "<模块>")
    _collect_stmts(program.body, root, func_scopes)
    # M210 / A2：`全局` 声明的名字**不进局部**（函数作用域才需要摘；
    # 模块作用域摘不摘都一样 —— 那里的 bound 本来就是「全局」）。
    for sc in _walk_scopes(root):
        if sc.globals:
            sc.bound -= sc.globals
            # 它们既不是局部也不是闭包单元：万一被外层同名捕获过，也摘掉
            sc.cellvars.difference_update(sc.globals)
    _resolve(root)

    # 🔴 **M231**：模块级的 code 也要记单元表 —— 顶层循环体里被闭包捕获的名字
    # （D1 的原例就是顶层循环）在这边是**单元**，不是全局。
    # 以前这里不设（模块级默认全走 LOAD_GLOBAL），所以顶层闭包必然晚绑定。
    main.cellvars = sorted(root.cellvars)
    main.freevars = sorted(root.freevars)

    emit = _Emitter(cmod, func_scopes, root, program=program)
    emit.source_lines = source_lines or []
    emit.code = main
    emit.compile_body(program.body)
    emit.emit(O.Op.HALT, None)
    cmod.main = 0
    # 🔴 **M247（P1 超指令）**：最后一步做**窥孔融合**。
    # 编译完全部 code 之后才做 —— 那时跳转目标都已 patch 好，只需一次重映射。
    if 启用超指令:
        _融合超指令(cmod)
        # M295：设值超指令要看**融合后**的指令（值那一条常是 BIN_GC）
        for _code in cmod.codes:
            _融合设值(_code)
        # M322：无参方法调用 `LOAD_x + GET_ATTR + CALL 0` 合一
        for _code in cmod.codes:
            _融合方法调用(_code)
    return cmod


#: **M247 超指令总开关**（默认关）。
#:
#: 🔴 为什么默认关：**JIT 认的是指令白名单**（`jit.rs` 的 `认循环` / `认函数` /
#: `可内联` 三处，末尾都是 `_ => Err("JIT 不认识的指令")`）。`BIN_FF`/`BIN_FC`
#: 一进字节码，那几个循环就不再被 JIT 编译 —— 性能**反而退**（`test_m180` 三条红）。
#:
#: ⇒ 打开它需要**同时**做完：
#:   ① JIT 的三处识别都认这两条（等价展开成 `LOAD_x + LOAD_x + BIN_OP`）；
#:   ② `bench/` 实测确认净收益（只做 `BIN_FF` 时实测 0~4.3%，做 `BIN_FC` 才有意义）。
#: 这两件是 **M248（P2 JIT 扩覆盖）** 之后的事 —— 见 D136。
#:
#: ⚠️ C VM 上那个 bug **已经修好**了（`binop_fast` 返回 `-1` 表示「已报过错」，
#: 原来漏判这一支，`out` 未初始化就压栈 ⇒ `值 / 0` 得出 1）。修好之后
#: `check_engines` 190 语料 0 失败，所以开关打开时 C 是可信的。
启用超指令 = True


#: **M295**：「压一条值、不弹」的指令（`SETITEM_*` 融合时看它是哪一种）。
#:
#: 只收**一定产出正好一个值**的：`LOAD_CONST` 与四条 `BIN_*`（那四条自己就是
#: 融合出来的，产出确定）。`LOAD_FAST` / `LOAD_GLOBAL` 也收 —— 但要另外判
#: 「一定已绑定」（见融合那段），否则未绑定时的报错列会挪位置。
_压一条值的指令 = frozenset((
    O.Op.LOAD_CONST, O.Op.LOAD_FAST, O.Op.LOAD_GLOBAL,
    O.Op.BIN_FF, O.Op.BIN_FC, O.Op.BIN_GG, O.Op.BIN_GC,
))

#: 字段是「代码下标」的指令 —— 融合后要按映射表改。
#: ⚠️ **漏一个就跳错地方**，而且这种错是**静默的**（跑到别处、或者干脆不跳）。
_跳转字段 = {
    O.Op.JUMP: ("a",),
    O.Op.POP_JUMP_IF_FALSE: ("a",),
    O.Op.POP_JUMP_IF_TRUE: ("a",),
    O.Op.JUMP_IF_FALSE_OR_POP: ("a",),
    O.Op.FOR_ITER: ("a",),
    # M371：`CHECK_SIGNAL` 的 a 是「信号重抛入口」的代码下标（也是跳转目标）——
    # 漏了它，窥孔融合把前面指令缩短后信号会被送到**旧下标**（错位 1–2 条）。
    # 磐石 P0「尝试块里 中断 破坏后续名字绑定」的根因就在这里。
    O.Op.CHECK_SIGNAL: ("a",),
    # M371：`LOOP_SETUP` 的 a 是**局部槽号**（不是跳转目标），原来误列在这里：
    # 融合后槽号会被改写成指令下标，槽号就错了。
    O.Op.SETUP_LOOP: ("a", "b"),
    O.Op.SETUP_TRY: ("a", "b"),
}


def _查已绑定(code: O.Code, 指令们: list, 位置: int, 种类, 下标: int) -> bool:
    """按操作数种类分派到「局部槽」或「全局名」的已绑定判断（M247）。"""
    if 种类 == O.Op.LOAD_GLOBAL:
        return _全局一定已绑定(指令们, 位置, 下标)
    return _一定已绑定(code, 指令们, 位置, 下标)


def _全局一定已绑定(指令们: list, 位置: int, 名字: int) -> bool:
    """顶层名字在 `位置` 之前**一定**有值了吗（M247）。

    ⚠️ **保守**：只认「前面出现过 `STORE_GLOBAL` 同名」。
    内置名（`打印`/`长度`…）也走 `LOAD_GLOBAL`，这里判断不出来 ⇒ 它们**不融合**
    —— 少融合几条（性能略降），但语义绝不改变。这是有意的取舍：
    顶层名字可能在别的模块里定义，编译期看不全。
    """
    if 名字 < 0:
        return False
    for j in range(位置 - 1, -1, -1):
        ins = 指令们[j]
        if ins.op == O.Op.STORE_GLOBAL and ins.a == 名字:
            return True
    return False


def _一定已绑定(code: O.Code, 指令们: list, 位置: int, 槽: int) -> bool:
    """`槽` 号那一格，在 `位置` 之前**一定**已经有值了吗（M247）。

    两种情况算「一定」：
      ① 它是**形参**（进场就有值）；
      ② 前面出现过 `STORE_FAST` 写同一个槽，路径上没跨进新的块。

    ⚠️ ②只扫**线性前缀**，不建控制流图 —— 保守一点没关系：
    判错了只会**少融合几条**（性能略降），不会改变语义。
    """
    if 槽 < 0:
        return False
    # ① 形参：`param_local` / `param_cell` 里出现过这个槽号
    if 槽 in getattr(code, "param_local", []) or 槽 in getattr(code, "param_cell", []):
        return True
    # ② 前面有写同一个槽的 `STORE_FAST`
    for j in range(位置 - 1, -1, -1):
        ins = 指令们[j]
        if ins.op == O.Op.STORE_FAST and ins.a == 槽:
            return True
    return False


def _融合设值(code: O.Code) -> None:
    """**M295**：`LOAD_x a + LOAD_x b + <压一条值> + SET_ITEM` ⇒ 一条。

    ⚠️ **必须跑在 `_融合超指令` 之后**：那条值指令常常是 `BIN_GC`
    （`字[i] = i * 2` 的 `i * 2`），而 BIN 融合是**另一遍**。放在同一遍里
    就只能看到裸 `BIN_OP` —— 而裸 `BIN_OP` 会**从前面的栈**弹两个操作数，
    窗口根本对不上（第一版就是这么写的，一条都没融合上）。

    保守三条（任一不满足就不融合，语义零变化）：
    ① 容器与键**一定已绑定**（否则未绑定报错的位置会挪）；
    ② 值指令若也是取值的（`LOAD_FAST`/`LOAD_GLOBAL`），同样要已绑定；
    ③ 四条**同一行**（跨行会让报错行号变粗）。
    """
    old = code.instrs
    if len(old) < 4:
        return
    # 🔴 **窗口里任何一条都不能是跳转目标**（M295 踩过）。
    #
    # 条件分支会「跳到 SETITEM 那一条」—— 比如 `如果` 两个分支各算一个值、
    # 汇合在设值上。融合之后值那条被挪到前面，跳过来就**没有值**在主栈上，
    # 于是 SET_ITEM 多弹一个（症状：迭代器被吃掉，`遍历` 里 panic / IndexError）。
    # 保守判据：只要有任何跳转落在 i..i+3 上，这段就不融合。
    目标集 = set()
    for ins0 in old:
        for f in _跳转字段.get(ins0.op, ()):
            x = getattr(ins0, f)
            if x is not None and x >= 0:
                目标集.add(x)
    新: list[O.Instr] = []
    映: list[int] = [0] * len(old)
    i = 0
    while i < len(old):
        if i + 3 < len(old):
            a, b, v, s4 = old[i], old[i + 1], old[i + 2], old[i + 3]
            if (s4.op == O.Op.SET_ITEM
                    and not (i in 目标集 or i + 1 in 目标集
                             or i + 2 in 目标集 or i + 3 in 目标集)
                    and a.op in (O.Op.LOAD_FAST, O.Op.LOAD_GLOBAL)
                    and b.op == a.op
                    and a.line == b.line == v.line == s4.line
                    and v.op in _压一条值的指令):
                值已绑 = (v.op not in (O.Op.LOAD_FAST, O.Op.LOAD_GLOBAL)
                          or _查已绑定(code, old, i, v.op, v.a))
                if (值已绑
                        and _查已绑定(code, old, i, a.op, a.a)
                        and _查已绑定(code, old, i, b.op, b.a)):
                    # 🔴 **值那条要原样留在前面**，不能吞掉 —— 它自己会取数
                    #    （`LOAD_*` 读槽 / `BIN_*` 读槽与常量），不消费栈。
                    #    所以顺序是「先算值，再 SETITEM 从槽里取容器与键」：
                    #    4 条变成 2 条，栈效果不变（值压一、SETITEM 弹一）。
                    局 = a.op == O.Op.LOAD_FAST
                    新.append(v)
                    映[i + 2] = len(新) - 1
                    映[i] = 映[i + 1] = 映[i + 3] = len(新)
                    新.append(O.Instr(
                        O.Op.SETITEM_FF if 局 else O.Op.SETITEM_GG,
                        # 行列取 `SET_ITEM` 那条（`不能按下标赋值` 要指方括号）
                        a.a, b.a, 0, s4.line, s4.col, stmt_line=a.stmt_line))
                    i += 4
                    continue
        映[i] = len(新)
        新.append(old[i])
        i += 1
    if len(新) == len(old):
        return

    def _映(x: int) -> int:
        if x < 0:
            return x
        if x >= len(old):
            return len(新)
        return 映[x]

    for ins in 新:
        for f in _跳转字段.get(ins.op, ()):
            setattr(ins, f, _映(getattr(ins, f)))
    code.instrs = 新


def _融合方法调用(code: O.Code) -> None:
    """**M322**：`LOAD_x a + GET_ATTR b + CALL 0` ⇒ 一条 `CALLM_FF/GG`。

    只认「**无参、无关键字**」的方法调用（`CALL a=0 b=-1`）；有实参的不融合。
    语义与原来三条**完全等价**（结果压一个值）：

    - 取属性出错 → 位置仍是原来 `GET_ATTR` 的（行, 列）—— 所以 `c` 存
      原 `GET_ATTR` 的列，`line/col` 取 `CALL` 的（调用点）；
    - 调用出错 / 新帧调用点 → 仍是原来 `CALL` 的（行, 列）；
    - 接收者「一定已绑定」才融合（与 `_融合超指令` 同口径，未绑定报错不挪位）；
    - 窗口里任何一条都不能是**跳转目标**（M295 踩过的坑，同样由绝对下标引起）；
    - 三条必须同一行（否则报错行号会变粗）；`stmt_line` 继承第一条（调试器断点）。
    """
    old = code.instrs
    if len(old) < 3:
        return
    目标集 = set()
    for ins0 in old:
        for f in _跳转字段.get(ins0.op, ()):
            x = getattr(ins0, f)
            if x is not None and x >= 0:
                目标集.add(x)
    新: list[O.Instr] = []
    映: list[int] = [0] * len(old)
    i = 0
    while i < len(old):
        if i + 2 < len(old):
            a, b, c = old[i], old[i + 1], old[i + 2]
            if ((a.op == O.Op.LOAD_FAST or a.op == O.Op.LOAD_GLOBAL)
                    and b.op == O.Op.GET_ATTR
                    and c.op == O.Op.CALL and c.a == 0 and c.b == -1
                    and a.line == b.line == c.line
                    and not (i in 目标集 or i + 1 in 目标集 or i + 2 in 目标集)
                    and _查已绑定(code, old, i, a.op, a.a)):
                映[i] = 映[i + 1] = 映[i + 2] = len(新)
                新.append(O.Instr(
                    O.Op.CALLM_FF if a.op == O.Op.LOAD_FAST else O.Op.CALLM_GG,
                    a.a, b.a,
                    # c 存原 GET_ATTR 的列（取属性报错定位用）
                    b.col,
                    # line/col 取 CALL 的（调用点：缺参 / 不能调用都指这里）
                    c.line, c.col,
                    stmt_line=a.stmt_line))
                i += 3
                continue
        映[i] = len(新)
        新.append(old[i])
        i += 1
    if len(新) == len(old):
        return

    def _映(x: int) -> int:
        if x < 0:
            return x
        if x >= len(old):
            return len(新)
        return 映[x]

    for ins in 新:
        for f in _跳转字段.get(ins.op, ()):
            setattr(ins, f, _映(getattr(ins, f)))
    code.instrs = 新


def _融合超指令(cmod: O.CompiledModule) -> None:
    """同一行上的 `LOAD_FAST+LOAD_FAST+BIN_OP` / `LOAD_FAST+LOAD_CONST+BIN_OP` 各合一。

    栈效果完全等价：三条压 2 弹 1 → 一条压 1。

    🔴 **跳转必须重映射**：融合让指令**变少**，而跳转目标是**绝对下标**。
    不做这一步的症状特别难查 —— 程序不报错，只是**跳到了错的地方**。

    ⚠️ 只融合**同一行**的三连：跨行会让报错行号变粗。
    """
    for code in cmod.codes:
        old = code.instrs
        if len(old) < 3:
            continue
        新: list[O.Instr] = []
        映: list[int] = [0] * len(old)
        i = 0
        while i < len(old):
            if i + 2 < len(old):
                a, b, c = old[i], old[i + 1], old[i + 2]
                if (c.op == O.Op.BIN_OP
                        and a.op in (O.Op.LOAD_FAST, O.Op.LOAD_GLOBAL)
                        and a.line == b.line == c.line):
                    双局 = b.op == O.Op.LOAD_FAST or (
                        b.op == O.Op.LOAD_GLOBAL and a.op == O.Op.LOAD_GLOBAL)
                    局常 = b.op == O.Op.LOAD_CONST
                    # 🔴 **只在「左操作数一定已绑定」时融合**。
                    #
                    # 为什么：`Instr` 只有一套 `line/col`。融合之后
                    #   · `BIN_OP` 的报错（除零 / 类型错）要指**运算符**（`c.col`）；
                    #   · `LOAD_FAST` 的报错（未绑定）要指**变量**（`a.col`）——
                    # 两个位置没法同时存在。而 `apply_binop` 那类报错**远比**
                    # 未绑定常见（190 语料里只有 1 条），所以优先保证前者。
                    #
                    # ⇒ **可能未绑定的就不融合**（保持原样，零副作用）。
                    # 「一定已绑定」= 它是形参，或者前面已经 `STORE_FAST` 过。
                    # 📌 这比「加一个字段存第二个位置」便宜得多 —— 那要动
                    #    C 的 `JsInstr` / Rust 的 `Instr` / JSON 序列化三处。
                    同类 = (a.op == O.Op.LOAD_FAST and b.op == O.Op.LOAD_FAST) or (
                        a.op == O.Op.LOAD_GLOBAL and b.op == O.Op.LOAD_GLOBAL)
                    if 同类 or 局常:
                        右已绑 = (not 双局) or _查已绑定(code, old, i, b.op, b.a)
                        左已绑 = _查已绑定(code, old, i, a.op, a.a)
                    else:
                        右已绑 = 左已绑 = False
                    if (双局 or 局常) and 左已绑 and 右已绑:
                        映[i] = 映[i + 1] = 映[i + 2] = len(新)
                        # 🔴 **`stmt_line` 必须继承第一条**：调试器的断点就靠它。
                        #    漏了（默认 0）⇒ 「第 2 行的断点一次都不停」，
                        #    `test_m39`/`test_m40` 51 条判据全红 —— M247 踩过。
                        局 = a.op == O.Op.LOAD_FAST
                        选 = (O.Op.BIN_FF if 局 else O.Op.BIN_GG) if 双局 \
                            else (O.Op.BIN_FC if 局 else O.Op.BIN_GC)
                        新.append(O.Instr(
                            选,
                            # 🔴 **行列取 `BIN_OP`（`c`）的**，与原来三条分开时**完全一致** ——
                            #    否则 `值 / 0` 的报错列会从 10 变成 8（指到 `值` 而不是 `/`），
                            #    190 语料的 `check_engines` 当场红。
                            # ⚠️ 代价：**未绑定变量**的报错也会指向运算符（差几列）。
                            #    `Instr` 只有一套 `line/col`，两个场景要不同的列，
                            #    而 `a/b/c` 已经塞满（`c` 得放运算码）—— 只能二选一。
                            #    选运算符是因为「除零 / 类型错」远比「未绑定」常见。
                            a.a, b.a, c.a, c.line, c.col,
                            stmt_line=a.stmt_line))
                        i += 3
                        continue
            映[i] = len(新)
            新.append(old[i])
            i += 1
        if len(新) == len(old):
            continue

        def _映(x: int) -> int:
            if x < 0:
                return x                    # -1 是「没有」，别动
            if x >= len(old):
                return len(新)              # 指向代码末尾（`循环` 的跳出目标）
            return 映[x]

        for ins in 新:
            for f in _跳转字段.get(ins.op, ()):
                setattr(ins, f, _映(getattr(ins, f)))
        code.instrs = 新


def _rust_core():
    """Rust 扩展模块（拿不到会**明确报错**，不静默回落）。"""
    from . import tokenizer as _T
    return _T._core()


def _rust_lib_dir() -> Optional[str]:
    """基石库目录；`JISHI_NO_JISHILIB=1` 时传 `None`（整层关掉）。"""
    import os
    from . import jishilib
    if os.environ.get("JISHI_NO_JISHILIB") == "1":
        return None
    return jishilib.lib_dir()


def _rust_call(name: str, source: str, filename: str):
    """调扩展的 R5 入口，并把**词法/语法错**还原成 `JishiError`。

    ⚠️ 扩展的 `compile*` 自己就要解析源码，所以解析错会以 `_core.ParseError`
    （或 `LexError`）冒出来 —— 必须从 `errors.from_extension` **同一个出口**
    还原（R4 立的规矩：报错只认一个出口）。不还原的话，调用方拿到的是扩展
    自己的异常类，`except JishiError` 接不住，而 Python 前端下接得住 ——
    同一个错在两个前端下**类型都不一样**。
    """
    from . import errors
    mod = _rust_core()
    try:
        return getattr(mod, name)(source, filename, _rust_lib_dir())
    except (mod.LexError, mod.ParseError) as exc:
        lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        raise errors.from_extension(exc, filename=filename, lines=lines) from None


def compile_to_json(source: str, filename: str = "<输入>") -> str:
    """源码 → **字节码 JSON 文本**（跨语言中间格式）。

    ⚠️ 这是 R5 的契约产物，也是**唯一能兑现「端到端 ≥5x」的那条路**：
    rust 前端下全程原生（Rust 解析 + Rust 编译 + Rust 拼 JSON），**一个 Python
    对象都不造**。而 `compile_source()` 要把产物变成 `CompiledModule`（一堆
    Code/Instr 对象）交给调用方 —— 那正是 R2/R3 天花板（「把对象交回 Python」）
    的来源。**产物是文本，就没有这个地板。**

    Python 前端下当然是「先编译成对象、再序列化」。
    """
    from .tokenizer import frontend
    if frontend() == "rust":
        return _rust_call("compile", source, filename)
    from .serialize import dumps
    return dumps(compile_source(source, filename))


def compile_source(source: str, filename: str = "<输入>") -> O.CompiledModule:
    """源码 → CompiledModule（含词法/语法分析）。"""
    from .tokenizer import frontend
    from .parser import parse_source

    if frontend() == "rust":
        # Rust 侧也**同时**给一份真对象（而不是从 JSON 反序列化回来）：
        # `local_hints` 不在字节码 JSON 里，而字节码执行器报错要用它 ——
        # 从 JSON 还原会让那句提示静默消失，两个前端就有语义差异了。
        return _rust_call("compile_module", source, filename)

    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    program = parse_source(source, filename)
    return compile_program(program, filename, lines)


def compile_debug_expr(cmod: O.CompiledModule, frame_code: O.Code,
                       text: str) -> O.Code:
    """把一句调试命令里的表达式编译成**能在当前帧上跑**的小代码对象（B5）。

    「查看 单价 * 数量」要看见的是**暂停那一刻**的值，所以不能另起一个环境去
    求值：这段代码与所在帧**共用局部槽与闭包单元**（VM 侧 `eval_in_frame`），
    因此名字解析必须与该帧一致——局部名走 `LOAD_FAST`、单元名走 `LOAD_DEREF`、
    其余走 `LOAD_GLOBAL`（内建、导入的模块、模块级变量都在全局表里）。

    返回的小代码对象会**追加进同一个 `cmod.codes`**：常量表、名字表也跟着
    复用同一份，于是它在运行中的 VM 上直接可执行（VM 的 `self.codes` 就是
    这个 list）。
    """
    from .parser import parse_expression

    node = parse_expression(text, "<调试>")
    scope = _Scope(FUNC_SCOPE, "<查看>")
    # 与所在帧同名同槽：局部槽表整体复用（LOAD_FAST 的下标必须对得上）
    scope.bound = set(frame_code.local_names) | set(frame_code.params)
    scope.cellvars = set(frame_code.cellvars)
    scope.freevars = set(frame_code.freevars)
    func_scopes: dict[int, _Scope] = {}
    _collect_expr(node, scope, func_scopes)
    _resolve(scope)

    code = O.Code(name="<查看>",
                  nlocals=frame_code.nlocals,
                  local_names=list(frame_code.local_names),
                  cellvars=list(frame_code.cellvars),
                  freevars=list(frame_code.freevars),
                  firstlineno=0)
    emit = _Emitter(cmod, func_scopes, scope)
    emit.code = code
    try:
        emit.compile_expr(node)
    except KeyError:                   # pragma: no cover - 兜底，别甩英文 KeyError
        raise JishiError("「查看」里不能定义函数或类，只能看一个表达式",
                         line=1, col=1)
    emit.emit(O.Op.RETURN)
    cmod.codes.append(code)
    return code


def main(argv: Optional[list[str]] = None) -> int:
    """``python -m oracle.jishi.compiler 文件.jsh``：打印反汇编。"""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("用法：python -m oracle.jishi.compiler 文件.jsh")
        return 2
    from pathlib import Path
    src = Path(argv[0]).read_text(encoding="utf-8")
    cmod = compile_source(src, argv[0])
    print(O.disassemble(cmod))
    return 0


if __name__ == "__main__":
    sys.exit(main())
