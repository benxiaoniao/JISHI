# -*- coding: utf-8 -*-
"""M270 · AST → 源码的 printer（`jishi 格式化` 的真实现）。

## 为什么要有它（而不是继续做文本层）

M241 的 `--fmt` 只做文本层（tab→4空格、去行尾空白、压空行）。那**治不了**
「模型/人写出来的结构差异」：多余括号、该换行没换行、运算符两侧空格不一。
要让**逐字节对拍**稳定（语料基线、自测、AI 语料），必须走到 **AST 这一层**。

## 硬闸门

🔴 **格式化前后编译出的字节码必须逐字节相同** —— 这是这一站的安全带。
`conformance` 的 `bytecode` 阶段已经冻好了基线，直接在判据里用它。

⇒ 换句话说：**这个 printer 允许难看，不允许改语义**。

## 括号策略（这一版是「保守」的）

优先级表照抄 `parser.py` 的 `_BIN_PREC`：

| 优先级 | 运算符 |
|---|---|
| 1 | `或` |
| 2 | `与` |
| 3 | `==` `!=` `<` `>` `<=` `>=` `在` `不在` `是` `不是`（及单目 `非`） |
| 4 | `+` `-` |
| 5 | `*` `/` `//` `%` |
| 6 | `**` |

**保守的意思是**：同行同级的右操作数也加括号（`a - b - c` 输出 `(a - b) - c`）。
**这一定不会改语义**，代价是输出比理想状态多几个括号。
⚠️ 等闸门全绿之后再收紧 —— 先保正确，再谈好看。

## 还没做的（明说）

**注释不回填**。AST 里本来就不存注释（tokenizer 里就被丢了）。
这一版的做法是**让 `jishi 格式化` 只有在「原文没有注释」时才走 printer**，
有注释就退回文本层 —— **宁可不动，也不删用户的注释**。
注释回填是第二阶段（要 tokenizer 先把注释收集起来）。
"""

from __future__ import annotations

from typing import Any, Optional

from . import ast_nodes as A

#: 缩进单位（4 空格，与 M241 的文本层一致）
缩进 = "    "
#: 语句块结尾的中文冒号
冒号 = "："

#: 二元运算符优先级 —— **照抄 `parser._BIN_PREC`**（改了那边这里也得改）
优先级表 = {
    "或": 1,
    "与": 2,
    "==": 3, "!=": 3, "<": 3, ">": 3, "<=": 3, ">=": 3,
    "在": 3, "不在": 3, "是": 3, "不是": 3,
    "|": 4,
    "^": 5,
    "&": 6,
    "<<": 7, ">>": 7,
    "+": 8, "-": 8,
    "*": 9, "/": 9, "//": 9, "%": 9,
    "**": 10,
}

#: 单目 `非` 的优先级（同比较级，见 parser._NOT_PREC）
非优先级 = 3
#: 单目负号：比 `**` 松、比 `*` 紧（`-2 ** 2` = `-(2**2)`，与旧表 5 同口径）
负号优先级 = 9
#: 原子（名字/常量/调用/下标/属性/列表/字典…）—— 永远不用加括号
原子 = 100

#: 形参种类 → 前缀（与 compiler 的 `ParamKind` 一致）
#: 0 = 普通，1 = `*参数`，2 = `**选项`
_形参前缀 = {1: "*", 2: "**"}


class _打印:
    def __init__(self) -> None:
        self.行们: list[str] = []

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------
    def 程序(self, p: A.Program) -> str:
        self.块(p.body, 0)
        return "\n".join(self.行们) + "\n" if self.行们 else ""

    # ------------------------------------------------------------------
    # 语句块
    # ------------------------------------------------------------------
    def 块(self, 语句们: list[Any], 层级: int) -> None:
        if not 语句们:
            # 🔴 空块的写法**只有一个**：单独一个全角冒号 `：`（parser 里
            #    `t.value == ":" → A.Pass`）。`占位` **不是关键字** —— 写它会
            #    被当成普通表达式（`ExprStmt(Name("占位"))`），字节码就多一条。
            #    闸门第一次跑 `17_尝试块作用域.jsh` 就是被这个卡住的。
            self.行们.append(缩进 * 层级 + "：")
            return
        for 句 in 语句们:
            self.语句(句, 层级)

    def 语句(self, n: Any, 层级: int) -> None:
        前 = 缩进 * 层级
        方法 = getattr(self, "_" + type(n).__name__, None)
        if 方法 is None:
            raise NotImplementedError(f"printer 还不认识语句 {type(n).__name__}")
        方法(n, 层级, 前)

    # ------------------------------------------------------------------
    # 各类语句
    # ------------------------------------------------------------------
    def _Assign(self, n: A.Assign, 层级: int, 前: str) -> None:
        # 🔴 **M368：带载荷枚举的还原** —— `枚举 表达式：` 在 parser 里**脱糖**成
        #    `表达式 = $造枚举("表达式", [["数字", ["值"]], …])`，`$造枚举` 是
        #    内部保留名（`$` 词法器判非法）。printer 不还原就会输出带 `$` 的源码，
        #    重新解析直接 E0105。认法：目标 Name + 值是对 `$造枚举` 的调用、
        #    恰好两个参数（枚举名、变体表）。变体表每项是 `[变体名, [字段名…]]`。
        if (isinstance(n.target, A.Name) and isinstance(n.value, A.Call)
                and isinstance(n.value.func, A.Name)
                and n.value.func.id == "$造枚举"
                and len(n.value.args) == 2 and not n.value.keywords
                and isinstance(n.value.args[0], A.Str)
                and isinstance(n.value.args[1], A.List)):
            变体们 = []
            认得出 = True
            for 项 in n.value.args[1].elements:
                if (not isinstance(项, A.List) or len(项.elements) != 2
                        or not isinstance(项.elements[0], A.Str)
                        or not isinstance(项.elements[1], A.List)
                        or not all(isinstance(f, A.Str)
                                   for f in 项.elements[1].elements)):
                    认得出 = False
                    break
                名 = 项.elements[0].value
                字段 = [f.value for f in 项.elements[1].elements]
                变体们.append(名 if not 字段 else f"{名}({', '.join(字段)})")
            if 认得出:
                self.行们.append(f"{前}枚举 {n.value.args[0].value}{冒号}")
                for 行 in 变体们:
                    self.行们.append(f"{前}{缩进}{行}")
                return
        # 🔴 **只有「声明新名字」才带 `令`**。
        #    `字典["k"] = 1` / `对象.字段 = 1` 是**对已有东西赋值**，写 `令` 是错的
        #    （解析回来会报「需要赋值符号」—— 闸门第一次跑就撞上了这条）。
        声明 = isinstance(n.target, A.Name) or (
            isinstance(n.target, A.TargetList)
            and all(isinstance(m, A.Name) for m in n.target.names))
        前缀 = "令 " if 声明 else ""
        self.行们.append(
            f"{前}{前缀}{self.表达式(n.target)} {n.op} {self.表达式(n.value)}")

    def _ExprStmt(self, n: A.ExprStmt, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}{self.表达式(n.expr)}")

    def _If(self, n: A.If, 层级: int, 前: str) -> None:
        for i, (条件, 块) in enumerate(n.branches):
            关键字 = "如果" if i == 0 else "否则如果"
            self.行们.append(f"{前}{关键字} {self.表达式(条件)}{冒号}")
            self.块(块, 层级 + 1)
        if n.orelse is not None:
            self.行们.append(f"{前}否则{冒号}")
            self.块(n.orelse, 层级 + 1)

    def _For(self, n: A.For, 层级: int, 前: str) -> None:
        self.行们.append(
            f"{前}遍历 {self.表达式(n.target)} 在 {self.表达式(n.iter)}{冒号}")
        self.块(n.body, 层级 + 1)

    def _Loop(self, n: A.Loop, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}循环 {self.表达式(n.times)}{冒号}")
        self.块(n.body, 层级 + 1)

    def _While(self, n: A.While, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}当 {self.表达式(n.test)}{冒号}")
        self.块(n.body, 层级 + 1)

    def _Break(self, n: A.Break, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}中断")

    def _Continue(self, n: A.Continue, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}继续")

    def _Pass(self, n: A.Pass, 层级: int, 前: str) -> None:
        # 空块占位 —— 写法只有 `：`（见 `块()` 里的说明）
        self.行们.append(f"{前}：")

    def _Return(self, n: A.Return, 层级: int, 前: str) -> None:
        if n.value is None:
            self.行们.append(f"{前}返回")
        else:
            self.行们.append(f"{前}返回 {self.表达式(n.value)}")

    def _Raise(self, n: A.Raise, 层级: int, 前: str) -> None:
        if n.value is None:
            self.行们.append(f"{前}抛出")
        else:
            self.行们.append(f"{前}抛出 {self.表达式(n.value)}")

    def _Global(self, n: A.Global, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}全局 {', '.join(n.names)}")

    def _Import(self, n: A.Import, 层级: int, 前: str) -> None:
        文 = f"{前}导入 {n.name}"
        if n.from_python:
            文 += " 从 python"
        elif n.from_local:
            文 += " 从 本地包"
        if n.alias:
            文 += f" 为 {n.alias}"
        self.行们.append(文)

    def _FuncDef(self, n: A.FuncDef, 层级: int, 前: str) -> None:
        签名 = f"{前}函数 {n.name}({self._形参(n.params, n.defaults, n.annotations, n.param_kind)})"
        if n.returns:
            签名 += f" -> {n.returns}"
        self.行们.append(签名 + 冒号)
        self.块(n.body, 层级 + 1)

    def _ClassDef(self, n: A.ClassDef, 层级: int, 前: str) -> None:
        头 = f"{前}类 {n.name}"
        if n.base:
            头 += f" 继承 {n.base}"
        self.行们.append(头 + 冒号)
        self.块(n.body, 层级 + 1)

    def _RecordDef(self, n: A.RecordDef, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}记录 {n.name}{冒号}")
        for fname, default in n.fields:
            行 = 缩进 * (层级 + 1) + fname
            if default is not None:
                行 += f" = {self.表达式(default)}"
            self.行们.append(行)

    def _Try(self, n: A.Try, 层级: int, 前: str) -> None:
        self.行们.append(f"{前}尝试{冒号}")
        self.块(n.body, 层级 + 1)
        for h in n.handlers:
            头 = f"{前}捕获"
            if h.type is not None:
                头 += f" {self.表达式(h.type)}"
            if h.name:
                头 += f" 为 {h.name}"
            self.行们.append(头 + 冒号)
            self.块(h.body, 层级 + 1)
        if n.finalbody is not None:
            self.行们.append(f"{前}最终{冒号}")
            self.块(n.finalbody, 层级 + 1)

    # ------------------------------------------------------------------
    # 形参（defaults / annotations / param_kind 与 params **等长对齐**）
    # ------------------------------------------------------------------
    def _形参(self, params: list[str], defaults: list, annotations: list,
              kinds: list) -> str:
        段 = []
        for i, 名 in enumerate(params):
            前缀 = ""
            if kinds and i < len(kinds):
                前缀 = _形参前缀.get(kinds[i], "") or ""
            文 = 前缀 + 名
            if annotations and i < len(annotations) and annotations[i]:
                文 += f": {annotations[i]}"
            if defaults and i < len(defaults) and defaults[i] is not None:
                文 += f" = {self.表达式(defaults[i])}"
            段.append(文)
        return ", ".join(段)

    # ------------------------------------------------------------------
    # 表达式（需要时加括号）
    # ------------------------------------------------------------------
    def 表达式(self, n: Any, 需要高于: Optional[int] = None) -> str:
        方法 = getattr(self, "_e_" + type(n).__name__, None)
        if 方法 is None:
            raise NotImplementedError(f"printer 还不认识表达式 {type(n).__name__}")
        文本, 自级 = 方法(n)
        if 需要高于 is not None and 自级 <= 需要高于:
            return f"({文本})"
        return 文本

    # 原子 -------------------------------------------------------------
    def _e_Num(self, n: A.Num):
        v = n.value
        # 🔴 **布尔也走 Num**（parser 把 `真` / `假` 存成 True / False）。
        #    `repr(True)` 是 `True` —— 那不是基石语法，闸门会当场炸。
        #    ⚠️ 必须先判 bool：`isinstance(True, int)` 是 True。
        if isinstance(v, bool):
            return ("真" if v else "假", 原子)
        return (repr(v), 原子)

    def _e_Str(self, n: A.Str):
        r"""字符串字面量 —— 🔴 **不能用 `repr`**（M273 踩到的）。

        `repr` 会按 Python 的规矩转义「非打印字符」，其中就包括**全角空格**：

        ```python
        repr("甲　乙")   # -> "'甲\\u3000乙'"   ← 六个字面字符
        ```

        而**基石不认 `\u` 转义**（`长度("\u3000")` 是 6，不是 1）。于是
        `jishi 格式化` 会把一个全角空格变成六个字符 —— **字符串内容被改了**。

        ⚠️ M270 的硬闸门没抓到，因为**语料里的字符串里没有全角空格**。
        这就是「闸门覆盖不到的地方还得靠人来想」的例子。

        ⇒ 只转义**语法上必须转义的**（反斜杠、引号、换行、回车、Tab），
        其余**一律原样**（全角空格、中文引号、emoji 都原样留着）。
        """
        文 = n.value
        if "'" not in 文 and '"' in 文:
            引 = "'"          # 里面有双引号 ⇒ 用单引号包，省得转义
        else:
            引 = '"'
        出 = []
        for ch in 文:
            if ch == "\\":
                出.append("\\\\")
            elif ch == 引:
                出.append("\\" + 引)
            elif ch == "\n":
                出.append("\\n")
            elif ch == "\r":
                出.append("\\r")
            elif ch == "\t":
                出.append("\\t")
            else:
                出.append(ch)
        return (引 + "".join(出) + 引, 原子)

    def _e_Name(self, n: A.Name):
        return (n.id, 原子)

    def _e_List(self, n: A.List):
        return ("[" + ", ".join(self.表达式(e) for e in n.elements) + "]", 原子)

    def _e_Dict(self, n: A.Dict):
        对 = [f"{self.表达式(k)}: {self.表达式(v)}"
              for k, v in zip(n.keys, n.values)]
        return ("{" + ", ".join(对) + "}", 原子)

    def _e_Attr(self, n: A.Attr):
        return (f"{self.表达式(n.obj, 原子 - 1)}.{n.attr}", 原子)

    def _e_Subscript(self, n: A.Subscript):
        return (f"{self.表达式(n.obj, 原子 - 1)}[{self.表达式(n.index)}]", 原子)

    def _e_Slice(self, n: A.Slice):
        起 = self.表达式(n.start) if n.start is not None else ""
        止 = self.表达式(n.stop) if n.stop is not None else ""
        文 = f"{起}:{止}"
        if n.step is not None:
            文 += f":{self.表达式(n.step)}"
        return (文, 原子)

    def _e_TargetList(self, n: A.TargetList):
        名们 = [m.id if isinstance(m, A.Name) else self.表达式(m)
                for m in n.names]
        if n.star_index is not None and 0 <= n.star_index < len(名们):
            名们[n.star_index] = "*" + 名们[n.star_index]
        return (", ".join(名们), 原子)

    def _e_Call(self, n: A.Call):
        # 🔴 **M270：插值字符串的还原** —— 反引号 `` `…{expr}…` `` 在 parser 里
        # **脱糖**成 `"字面" + $文本(expr) + "字面"`，其中 `$文本` 是**内部保留名**
        # （`$` 词法器判为非法字符，用户写不出来）。所以 printer **必须把它变回去**，
        # 否则输出里会带一个非法的 `$`，闸门当场炸（E0105「无法识别的字符」）。
        #
        # ⚠️ **这一版不合并相邻片段**：`"你好" + $文本(谁) + "！"` 输出成
        #    `'你好' + \`{谁}\` + '！'`，而不是一个完整的 `` `你好{谁}！` ``。
        #    难看，但**语义与字节码完全相同**（后者又会脱糖成同一棵树）。
        #    合并是「好看」的活，等闸门全绿之后再做。
        if (isinstance(n.func, A.Name) and n.func.id == "$文本"
                and len(n.args) == 1 and not n.keywords):
            return (f"`{{{self.表达式(n.args[0])}}}`", 原子)
        # 🔴 **M270：`超()` 的还原** —— 源码写 `超().方法(参数)`，parser 把它
        # **脱糖**成 `超(自身, '类名').方法(参数)`（把 `self` 和当前类显式传进去，
        # 好让运行期能定位基类）。printer 不还原就会输出那个脱糖形态 ——
        # 而 `超(x, y)` 在语法上**只允许在类方法里**、且**不收参数**，
        # 于是「格式化一次就编译不过」。闸门第一次跑到 `24_类.jsh` 就炸了。
        #
        # 认法：`func` 是 `超`、**恰好两个参数**（自身 + 类名）。
        if (isinstance(n.func, A.Name) and n.func.id == "超"
                and len(n.args) == 2 and not n.keywords):
            return ("超()", 原子)
        # 🔴 **M270：中文三元表达式** —— `值1 如果 条件 否则 值2`。
        #
        # parser 把它**脱糖**成 `Call(func=Lambda(params=[], body=[If(...)]), args=[])`
        # （立即调用一个无参匿名函数）。所以这里要**认回来**，否则会输出
        # `函数(): …()` —— 那不是合法语法，闸门当场就炸。
        #
        # 怎么认：`func` 是 Lambda、**没有任何参数**、body 恰好是单个 `If`。
        # ⚠️ 三个条件都得满足：`函数(a)：…(1)` 那种是**真的在调用**匿名函数。
        if (isinstance(n.func, A.Lambda) and not n.args and not n.keywords
                and not n.func.params
                and len(n.func.body) == 1
                and isinstance(n.func.body[0], A.If)):
            三元 = n.func.body[0]
            if (len(三元.branches) == 1 and 三元.orelse
                    and len(三元.branches[0][1]) == 1
                    and len(三元.orelse) == 1):
                条件, 真块 = 三元.branches[0]
                真 = self._取值(真块[0])
                假 = self._取值(三元.orelse[0])
                # 三元的优先级**比 `或` 还低** ⇒ 用 0，任何上下文都要加括号
                return (f"{真} 如果 {self.表达式(条件)} 否则 {假}", 0)
        部 = [self.表达式(a) for a in n.args]
        for 名, 值 in n.keywords:
            部.append(f"{名}={self.表达式(值)}")
        return (f"{self.表达式(n.func, 原子 - 1)}({', '.join(部)})", 原子)

    def _e_Lambda(self, n: A.Lambda):
        参 = self._形参(n.params, n.defaults, n.annotations, n.param_kind)
        # ⚠️ 单表达式形式的 `Lambda.body` 是 `[Return(value=…)]` —— parser 统一
        #    包了一层 Return（好让编译器复用 `_make_code`）。
        # M319：多语句匿名函数体是语句块 —— AST printer 不做跨行排版，
        # 交给文本层（`格式化` 会捕获 NotImplementedError 退回文本层，
        # 与「有注释时退回」同一条路）。
        if (len(n.body) == 1 and isinstance(n.body[0], A.Return)
                and n.body[0].value is not None):
            体 = self.表达式(n.body[0].value)
            return (f"函数({参}){冒号} {体}", 原子)
        raise NotImplementedError("多语句匿名函数（M319）：AST printer 暂不排版")

    def _e_Comprehension(self, n: A.Comprehension):
        条件 = f" 如果 {self.表达式(n.condition)}" if n.condition is not None else ""
        尾 = f" 遍历 {self.表达式(n.target)} 在 {self.表达式(n.iter)}{条件}"
        if getattr(n, "kind", "list") == "dict":
            return ("{" + f"{self.表达式(n.key)}: {self.表达式(n.value)}" + 尾 + "}", 原子)
        return ("[" + self.表达式(n.elt) + 尾 + "]", 原子)

    # 运算 -------------------------------------------------------------
    def _取值(self, 句: Any) -> str:
        """`Return(值)` → 值；其它语句原样当表达式（三元脱糖时的容错）。"""
        if isinstance(句, A.Return):
            return self.表达式(句.value) if 句.value is not None else "空"
        return self.表达式(句)

    def _e_BinOp(self, n: A.BinOp):
        级 = 优先级表.get(n.op, 4)
        if n.op == "**":
            左 = self.表达式(n.left, 级)
            右 = self.表达式(n.right, 级 - 1)
        else:
            左 = self.表达式(n.left, 级 - 1)
            右 = self.表达式(n.right, 级)
        return (f"{左} {n.op} {右}", 级)

    def _e_UnaryOp(self, n: A.UnaryOp):
        if n.op == "非":
            return (f"非 {self.表达式(n.operand, 非优先级)}", 非优先级)
        return (f"{n.op}{self.表达式(n.operand, 负号优先级)}", 负号优先级)

    def _e_BoolOp(self, n: A.BoolOp):
        级 = 优先级表.get(n.op, 2)
        return (f" {n.op} ".join(self.表达式(v, 级) for v in n.values), 级)

    def _e_Compare(self, n: A.Compare):
        部 = [self.表达式(n.left, 3)]
        for op, cmp in zip(n.ops, n.comparators):
            部.append(op)
            部.append(self.表达式(cmp, 3))
        return (" ".join(部), 3)


def 打印程序(p: A.Program) -> str:
    """AST → 源码。块结尾是中文冒号，缩进 4 空格，末尾恰好一个换行。"""
    return _打印().程序(p)


def 有注释(源码: str) -> bool:
    """原文里有没有 `#` 注释（字符串里的不算）。

    这一版 printer 不回填注释，所以有注释的源码不走 printer —— 退回文本层。
    宁可不动，也不删用户的注释。

    为什么自己扫而不是问 tokenizer：tokenizer 把注释直接跳过（不发 COMMENT
    token），所以「有没有注释」这个信息它那边拿不到。这里做一遍最小词法就够：
    认出引号、跳过转义、认出多行字符串。
    """
    串引号 = None      # 当前在哪个引号里（None = 不在字符串里）
    i = 0
    n = len(源码)
    while i < n:
        ch = 源码[i]
        if 串引号 is not None:
            if ch == "\\":
                i += 2           # 转义字符跳两格
                continue
            if 源码.startswith(串引号, i):
                i += len(串引号)
                串引号 = None
                continue
            i += 1
            continue
        if ch == "#":
            return True
        if ch in ("'", '"'):
            # 三引号优先（三个相同引号连写）
            if 源码.startswith(ch * 3, i):
                串引号 = ch * 3
                i += 3
            else:
                串引号 = ch
                i += 1
            continue
        i += 1
    return False

def 去注释(源码: str) -> str:
    """把 `#` 注释**去掉**（字符串里的 `#` 保留）。

    🔴 **这是给「硬闸门」用的，不是给用户用的**。

    为什么需要它：语料里 **57/58 都带注释**，而这一版 printer 不回填注释
    （遇到注释会退回文本层）—— 于是「格式化前后字节码相同」这条判据
    几乎没有语料可测。去掉注释之后，printer 的正确性才有东西可验。

    ⚠️ **它会让语义变吗**：不会。注释本来就不参与编译。
    但**行号会变** ⇒ 所以判据比的是**字节码**（含行号表）—— 那就要小心：
    去掉注释后行号变了，前后两版的**行号表当然也不同**。
    ⇒ 判据的做法是：**去注释版** 与 **去注释版格式化一次** 比 —— 两边都从
    同一份「去注释源码」出发，行号就对得上了。
    """
    行们 = 源码.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    出 = []
    for 行 in 行们:
        出.append(_去注释一行(行))
    return "\n".join(出)


def _去注释一行(行: str) -> str:
    """去掉**一行里**的注释部分（`#` 在字符串里就不动）。"""
    串引号 = None
    i = 0
    n = len(行)
    while i < n:
        ch = 行[i]
        if 串引号 is not None:
            if ch == "\\":
                i += 2
                continue
            if 行.startswith(串引号, i):
                i += len(串引号)
                串引号 = None
                continue
            i += 1
            continue
        if ch == "#":
            return 行[:i].rstrip()
        if ch in ("'", '"'):
            if 行.startswith(ch * 3, i):
                串引号 = ch * 3
                i += 3
            else:
                串引号 = ch
                i += 1
            continue
        i += 1
    return 行
