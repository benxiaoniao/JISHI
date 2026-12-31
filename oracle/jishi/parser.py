# -*- coding: utf-8 -*-
"""基石语言的语法分析器：递归下降 + 优先级爬升，产出 AST。

M0 支持语法：
    语句：赋值、表达式语句、如果/否则如果/否则、遍历、循环N次、当、
          中断、继续、函数定义、返回、导入、占位（空）
    表达式：算术、比较、逻辑、一元、调用、属性、下标、列表/字典字面量
"""

from __future__ import annotations

import dataclasses
from typing import Optional

from . import ast_nodes as A
from . import errors
from .errors import (
    JishiError,
    LexKeywordGlueError,
    ParseBlockError,
    ParseMissingColonError,
    ParseMissingNameError,
    ParseUnexpectedError,
    ParseUnclosedError,
)
#: 形参种类常量（M25）。从 opcodes 取，保证与 C 侧 JS_PARAM_* 同源；
#: opcodes 是纯数据定义、不反向依赖 parser，没有循环导入风险。
from .opcodes import ParamKind
from .tokenizer import Token, frontend, glue_prefix, tokenize

#: 文本插值脱糖用的**内部保留名**（M40）。见 `_parse_fstring`：
#: 用 `$` 前缀是因为词法器把 `$` 判成「无法识别的字符」，用户**写不出**这个名字，
#: 于是它永远不会被 `导入 文本` 之类的用户代码遮蔽。三个执行器（树遍历 /
#: Python VM / C VM）与两个宿主（Node / Rust）都注册了这个内建。
INTERP_TO_TEXT = "$文本"

# 二元运算符优先级 / 比较 / 赋值表：纯数据放在 `optables.py`（M317 冷启动抽离，
# `--ai-card` 只要这三张表，不必导入整个 parser）；这里照旧 re-export，
# `parser._BIN_PREC` 等仍可访问，事实只有一份。
from .optables import _ASSIGN_OPS, _BIN_PREC, _COMPARE_OPS

# 未来关键字：解析到即报"将在后续版本支持"
_FUTURE_KEYWORDS = {
}

#: 「匹配」的写法提示（M34.1）。报错里反复要用，抽出来免得抄漏。
_MATCH_HINT = """写法是：
匹配 分数：
    情形 90：
        打印("优秀")
    情形 80, 85：
        打印("良好")
    情形 其他：
        打印("继续努力")

「情形」后面可以写多个值（逗号分隔，命中任一个即可）、
可以加守卫（`情形 90 如果 有加分：`），
「情形 其他」是兜底，要放在最后。"""

#: 「类体里只能写什么」的提示（M35）
_CLASS_HINT = """类体里只放两样东西：

类 甲：
    计数 = 0                # 1. 类变量（名字 = 值）
    函数 打招呼(自身)：      # 2. 方法（函数）
        打印("你好")

空类写一个单独的冒号占位：
类 空类：
    :"""

#: 「记录」的写法提示（M320）
_RECORD_HINT = """写法是：
记录 点：
    横 = 0
    纵 = 0

没有默认值的字段不写等号，而且必须排在带默认值的字段前面：
记录 线段：
    起点
    终点
    宽度 = 1

用法：令 甲 = 点(1, 2)，然后 甲.横 读字段；
记录不可变，要改字段用 甲.改(横 = 3) 得到一个新记录。"""

#: 「枚举」的写法提示（M34.2）
_ENUM_HINT = """写法是：
枚举 颜色：
    红 = 1
    绿 = 2

成员也可以不写值，让它自动接着编号：
枚举 方向：
    上
    下
    左
    右

用的时候写 `颜色.红`；取名字和值用 `颜色.红.名字` / `颜色.红.值`；
遍历所有成员用 `遍历 c 在 颜色.全部：`。"""

#: M319：匿名函数多语句块的写法提示（报错里反复要用）
_LAMBDA_BLOCK_HINT = """例如：
令 平方 = 函数(x)：
    返回 x * x

只有一条表达式时也可以写成一行：
令 平方 = 函数(x)：x * x"""
#: M319：匿名函数块不能是空的
_LAMBDA_EMPTY_HINT = ("至少要有一条语句；想返回空就写「返回 空」，"
                      "只有一条表达式也可以写成一行「函数(参数)：表达式」")
#: M319：冒号后同一行直接写了语句关键字
_LAMBDA_INLINE_HINT = """冒号后同一行只能写一个表达式；要写多条语句或「返回」，请在冒号后换行缩进：
令 f = 函数(x)：
    返回 x + 1"""
#: M319：这些关键字只能当语句，出现在匿名函数冒号后同一行要专门提示
_LAMBDA_STMT_KW = ("返回", "令", "如果", "否则", "否则如果", "遍历", "循环",
                   "当", "中断", "继续", "导入", "全局", "尝试", "捕获",
                   "最终", "抛出", "用", "匹配", "情形", "枚举", "类")

# M7.5 容错解析：LLM 写中文代码时 fallback 回英文的高频错误 → 中文建议。
# 英文语句关键字 → 中文对应
_EN_STMT_HINTS = {
    "def": "函数", "if": "如果", "else": "否则", "elif": "否则如果",
    "for": "遍历", "while": "当", "return": "返回", "import": "导入",
    "from": "从", "class": "类", "try": "尝试", "except": "捕获",
    "finally": "最终", "raise": "抛出", "break": "中断", "continue": "继续",
    "with": "用",
}
# 英文值/运算符关键字 → 中文对应
_EN_VALUE_HINTS = {
    "True": "真", "False": "假", "None": "空",
    "and": "与", "or": "或", "not": "非",
    "in": "在", "not in": "不在", "is": "是", "is not": "不是",
}
# 英文内建函数 → 中文对应（基石已有这些内建）
_EN_BUILTIN_HINTS = {
    "print": "打印", "input": "输入", "len": "长度", "range": "范围",
    "int": "整数", "float": "小数", "str": "文本", "type": "类型",
    "min": "最小", "max": "最大", "sum": "总和", "reversed": "反转",
}
# 英文语法基石没有对应 → 直接给说明
_EN_UNSUPPORTED = {
    "pass": "空代码块直接写一个冒号「:」占位，不需要 pass",
    "lambda": "基石没有 `lambda`；匿名函数写成 `函数(参数)：表达式`（单表达式）或用 `函数(参数)：` 换行缩进写代码块",
    "with": "基石暂不支持 with，可用「尝试/最终」管理资源",
    "del": "基石没有 del，变量不需要手动删除",
    "global": "基石没有 global，函数内可直接读写外层变量",
    "yield": "基石暂不支持生成器 yield",
    "async": "基石暂不支持异步 async",
    "await": "基石暂不支持异步 await",
}

#: 关键字形式的比较运算符（M23.2）：`x 在 列表`、`x 不在 列表`、
#: `x 是 空`、`x 不是 空`。与符号比较同级，同样支持链式。
_KEYWORD_CMP_OPS = ("在", "不在", "是", "不是")
#: 全部比较运算符（符号 + 关键字）
_ALL_CMP_OPS = _COMPARE_OPS + _KEYWORD_CMP_OPS

#: 「非」的优先级（M23 修正）：与比较同级 → 它能吃掉右边的比较表达式，
#: 但吃不掉「与/或」。这样 `非 a == b` = `非 (a == b)`（Python 的 not 语义），
#: `非 a 与 b` = `(非 a) 与 b`。
_NOT_PREC = 3

#: `超()` 在 AST 里的名字（M23.4，非关键字，靠解析期脱糖识别）
SUPER_NAME = "超"

#: 有些 token 的 `value` **不是给人看的**：插值字符串（FSTRING）存的是一张
#: 分段表 `[('text', …), ('expr', …)]`。直接 `f"{t.value}"` 会把 Python 的
#: `repr` 泄进中文报错里（实测漏出来过：`「[('text', '导\t!=…')]」`），
#: 用户看不懂；而这个 repr 的转义规则（`\t` / `\u3000` / 引号选择…）要在
#: Rust 侧**逐字复刻**，是个填不满的坑。所以凡是要把 token 值写进文案的地方，
#: 一律先过 `_tok_text`（R3 立的规矩）。
# M224：`NEWLINE` 也要有标签 —— 原来靠 `str(t.value)` 会把**真实换行符**
# 印进报错（「这里需要一个值，但看到了「+换行+」」），用户看到的是一个空行。
_TOK_LABELS = {"FSTRING": "插值字符串", "EOF": "文件末尾", "NEWLINE": "行尾"}

#: 右括号（E0205 认这三样）。左边那个由 `_OPENERS` 反查。
_OPENERS = {")": "(", "]": "[", "}": "{"}


def _续行提示(t: "Token") -> Optional[str]:
    """M224：行首 `+` 续行 / 缩进对不上时，给一句能照着改的提示。

    用户实测：「习惯 Python/JS 续行的话第一天就会撞」，而原来的报错是
    「不知道怎么写这句话：「4」」（缩进宽度被当内容印出来）。
    """
    if t.type == "INDENT":
        return ("这一行的缩进对不上：上一行的表达式可能没写完。长表达式换行要"
                "**整段进括号**（`(` `[` `{` 里随便换行），行首 `+` 续行不支持")
    if t.type == "OP" and t.value in ("+", "-", "*", "/", "%", "//"):
        return ("这一行以运算符开头：上一行的表达式可能没写完。长表达式换行要"
                "**整段进括号**，行首 `+` 续行不支持")
    return None


def _tok_text(t: "Token") -> str:
    """token 的**值** → 给人看的文字（见 `_TOK_LABELS`）。

    ⚠️ **`EOF` 必须在这里有名字**：它的 `value` 是 `None`，不给标签就会把
    Python 的 `None` 印进中文报错（「这里需要一个值，但看到了「None」」）——
    和 R3 那个「插值字符串把分段表泄出来」是同一类毛病。
    凡是「内部表示」都不许直接落到用户眼前（R4）。
    """
    return _TOK_LABELS.get(t.type) or str(t.value)


# ---------------------------------------------------------------------------
# `超()` 脱糖（M23.4）
# ---------------------------------------------------------------------------

def _child_nodes(node: A.Node):
    """产出一个 AST 节点的直接子节点（含嵌套在列表/元组里的）。"""
    if not dataclasses.is_dataclass(node):
        return
    for f in dataclasses.fields(node):
        try:
            value = getattr(node, f.name)
        except AttributeError:
            continue
        if isinstance(value, A.Node):
            yield value
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, A.Node):
                    yield item
                elif isinstance(item, (list, tuple)):
                    for sub in item:
                        if isinstance(sub, A.Node):
                            yield sub


def _desugar_super(root: A.Node, defining: str, self_param: Optional[str],
                   filename: str) -> None:
    """把类方法体里的 `超()` 就地改写成 `超(自身, "定义类名")`（M23.4）。

    为什么要脱糖而不是在运行时靠 `实例.类.基类` 去猜：**多级继承会猜错**。
    若 `狗` 继承 `动物`、`动物` 继承 `生物`，在 `狗` 的方法里写 `超()`，
    运行时拿到的 `实例.类` 是 `狗`，基类恰好是 `动物`，看着对；但若 `动物`
    的方法里也写 `超()`，同一套逻辑又会拿到 `狗` 的基类 `动物`——自递归。
    解析期我们知道「这段代码写在哪个类里」，直接写死定义类名，语义就准确了，
    与 Python 的零参数 `super()` 一致（Python 靠编译器塞 `__class__` 单元）。
    """
    stack: list[A.Node] = list(_child_nodes(root))
    while stack:
        node = stack.pop()

        if isinstance(node, A.ClassDef):
            # 嵌套类由它自己的 _parse_classdef 处理，跳过
            continue

        if (isinstance(node, A.Call) and isinstance(node.func, A.Name)
                and node.func.id == SUPER_NAME
                and not node.args and not node.keywords):
            fn = node.func
            if not self_param:
                raise ParseUnexpectedError(
                    f"「{SUPER_NAME}()」要写在方法里（方法的第一个参数是"
                    f"「自身」），现在这个方法没有参数，取不到实例",
                    line=fn.line, col=fn.col, filename=filename)
            node.args = [
                A.Name(id=self_param, line=fn.line, col=fn.col),
                A.Str(value=defining, line=fn.line, col=fn.col),
            ]
            # 打标记：让收尾的「漏用检查」知道这个 `超` 是合法的
            setattr(fn, "_super_ok", True)

        stack.extend(_child_nodes(node))


def _check_no_stray_super(program: A.Program, filename: str,
                          source_lines: list[str]) -> None:
    """检查有没有漏在类方法外的 `超`，给一句能照着改的提示。

    ⚠️ 这条错**也要 `with_source` + `underline`** —— 它是解析**之后**由本函数
    补的检查，不走 `Parser._err`，所以一开始漏了两样：报错块里没有源码行、
    也没有 `^` 指着那个 `超`。R3 拿两个前端对拍时才露出来（Rust 侧统一走
    「回传事实 → Python 侧 `with_source`」那条路，于是两边渲染不一样）。
    教训：**报错的补全逻辑要认「一个出口」**，别按「谁抛的」分岔。
    """
    stack: list[A.Node] = [program]
    while stack:
        node = stack.pop()
        if (isinstance(node, A.Name) and node.id == SUPER_NAME
                and not getattr(node, "_super_ok", False)):
            col = node.col or 1
            raise ParseUnexpectedError(
                f"「{SUPER_NAME}()」只能在类的方法里用（用它调基类的同名方法）",
                line=node.line, col=node.col, filename=filename,
                underline=(col, col),
                hint="写法：在方法里写 超().方法名(参数)"
                     "——例如 超().初始化(名字)").with_source(source_lines)
        stack.extend(_child_nodes(node))


class Parser:
    def __init__(self, tokens: list[Token], source_lines: list[str],
                 filename: str = "<输入>"):
        self.tokens = tokens
        self.source_lines = source_lines
        self.filename = filename
        self.pos = 0
        #: 「用 … 为」脱糖时给保存上下文对象的临时变量编号（M26.2）
        self._with_seq = 0
        #: 「匹配」脱糖时给保存待匹配值的临时变量编号（M34.1）
        self._match_seq = 0
        #: M367：`令` 记录解构的临时变量编号
        self._record_seq = 0

    # -- 基础工具 ----------------------------------------------------------

    def _peek(self, k: int = 0) -> Token:
        idx = min(self.pos + k, len(self.tokens) - 1)
        return self.tokens[idx]

    def _next(self) -> Token:
        t = self.tokens[self.pos]
        if t.type != "EOF":
            self.pos += 1
        return t

    def _at(self, type_: str, value=None) -> bool:
        t = self._peek()
        return t.type == type_ and (value is None or t.value == value)

    def _at_op(self, op: str) -> bool:
        t = self._peek()
        return t.type == "OP" and t.value == op

    def _at_kw(self, kw: str) -> bool:
        t = self._peek()
        return t.type == "KEYWORD" and t.value == kw

    def _check_en_word(self, t: Token, *, mode: str = "stmt") -> None:
        """容错解析（M7.5）：英文关键字/内建 → 给出中文建议。

        mode 决定检查哪些类别：
        - "stmt"    语句开头：英文语句关键字 / 无对应语法 / 值关键字
        - "atom"    表达式原子：值关键字 + 内建函数（仅调用位置）
        - "newline" 行尾残留：仅值/运算符关键字（and/or/not/in/is/True…）
        """
        w = t.value
        if mode != "newline" and w in _EN_STMT_HINTS:
            self._err(
                ParseUnexpectedError,
                f"「{w}」是英文关键字，基石用中文——你是不是想写「{_EN_STMT_HINTS[w]}」？",
                hint="把英文关键字换成对应的中文关键字即可。\n"
                     f"例如：{w} → {_EN_STMT_HINTS[w]}",
                tok=t, fix={"old": w, "new": _EN_STMT_HINTS[w]})
        if w in _EN_VALUE_HINTS:
            cn = _EN_VALUE_HINTS[w]
            self._err(
                ParseUnexpectedError,
                f"「{w}」是英文写法，基石用中文——你是不是想写「{cn}」？",
                hint=f"把「{w}」换成「{cn}」即可",
                tok=t, fix={"old": w, "new": cn})
        if mode != "newline" and w in _EN_UNSUPPORTED:
            self._err(
                ParseUnexpectedError,
                f"「{w}」是 Python 的写法，基石里没有这个关键字",
                hint=_EN_UNSUPPORTED[w],
                tok=t)
        if mode == "atom" and w in _EN_BUILTIN_HINTS and self._at_op("("):
            self._err(
                ParseUnexpectedError,
                f"「{w}」是 Python 的内建函数，基石里叫「{_EN_BUILTIN_HINTS[w]}」",
                hint=f"把 {w}(…) 改成 {_EN_BUILTIN_HINTS[w]}(…)",
                tok=t, fix={"old": w, "new": _EN_BUILTIN_HINTS[w]})

    def _err(self, exc: type, msg: str = "", hint: Optional[str] = None,
             tok: Optional[Token] = None, fix: Optional[dict] = None,
             underline: Optional[tuple] = None):
        """报错。`underline` 不给就标整个 token —— 想只标一段（比如「粘连」时
        只标关键字那几个字）就传 `(起, 止)`。"""
        t = tok or self._peek()
        raise exc(msg, line=t.line, col=t.col, source_line=t.source_line,
                  filename=self.filename,
                  hint=hint, underline=underline or (t.col, t.end_col), fix=fix
                  ).with_source(self.source_lines)

    def _expect_op(self, op: str):
        if self._at_op(op):
            return self._next()
        t = self._peek()
        # 容错解析（M7.5 扩展）：表达式里冒出英文运算符要先说清（M23 补）。
        # 典型：`1 not in [1]` —— 报「需要「)」」对用户毫无帮助，
        # 直接告诉他中文该写「不在」。
        if t.type == "NAME" and t.value in _EN_VALUE_HINTS:
            # 两词组合（`not in`、`is not`）要整体替换成「不在」「不是」，
            # 只提示「非」是错的——用户照着改还是错的。
            nxt = self._peek(1)
            pair = f"{t.value} {nxt.value}" if nxt.type == "NAME" else None
            if pair in _EN_VALUE_HINTS:
                cn = _EN_VALUE_HINTS[pair]
                self._err(
                    ParseUnexpectedError,
                    f"「{pair}」是英文写法，基石用中文——"
                    f"你是不是想写「{cn}」？",
                    hint=f"把「{pair}」换成「{cn}」即可",
                    tok=t, fix={"old": pair, "new": cn})
            cn = _EN_VALUE_HINTS[t.value]
            self._err(
                ParseUnexpectedError,
                f"「{_tok_text(t)}」是英文运算符，基石用中文——"
                f"你是不是想写「{cn}」？",
                hint=f"把「{_tok_text(t)}」换成「{cn}」即可",
                tok=t, fix={"old": t.value, "new": cn})
        # 期望右括号、而**已经到文件末尾** —— 这就是「括号没有闭合」（E0205）。
        # ⚠️ 只有「走到末尾都没找到」才算：如果中途撞上了别的东西（`[1, 2` 后面
        # 换行写了下一句），那时报 E0201 并说出「看到了什么」对用户更有用，
        # 别为了把码归拢而把那条信息丢掉。
        if op in _OPENERS and t.type == "EOF":
            opener = self._find_unclosed_opener(op)
            if opener is not None:
                self._err(
                    ParseUnclosedError,
                    f"这里需要「{op}」，但已经到文件末尾了",
                    hint=f"给这里这个「{_OPENERS[op]}」补上对应的「{op}」。",
                    tok=opener)
            self._err(ParseUnclosedError,
                      f"这里需要「{op}」，但已经到文件末尾了",
                      hint="往回找最近的那个没闭合的开括号，补上它对应的右括号。",
                      tok=t)
        self._err(ParseUnexpectedError,
                  f"这里需要「{op}」，但看到了「{_tok_text(t)}」")

    def _find_unclosed_opener(self, op: str) -> "Optional[Token]":
        """从当前位置**往回**找最近的那个没闭合的开括号（给 E0205 定位用）。

        为什么非要往回找：EOF 那个 token 的位置是「最后一行第 1 列」、
        `source_line` 还是空的 —— 指着它对用户毫无帮助，连源码行都显示不出来。
        而**没闭合的那个开括号**才是要动手改的地方。
        这是错误路径上的 O(n) 扫描，正常解析走不到。
        """
        opener = _OPENERS[op]
        depth = 0
        for i in range(self.pos - 1, -1, -1):
            t = self.tokens[i]
            if t.type != "OP":
                continue
            if t.value == op:
                depth += 1
            elif t.value == opener:
                if depth == 0:
                    return t
                depth -= 1
        return None

    def _expect_kw(self, kw: str):
        if self._at_kw(kw):
            return self._next()
        self._err(ParseUnexpectedError,
                  f"这里需要关键字「{kw}」，"
                  f"但看到了「{_tok_text(self._peek())}」")

    def _expect_name(self, what: str = "名字") -> Token:
        t = self._peek()
        if t.type == "NAME":
            return self._next()
        if t.type == "KEYWORD":
            # M152：**关键字当名字**是最典型的「报错没指到点子上」——
            # 以前只说「这里需要一个变量名」，用户盯着 `令 类 = 1` 看不出
            # 「类」这个词本身不能用（它长得太像一个普通词了）。
            # 现在直接点名，并给一条能照做的建议。
            self._err(ParseMissingNameError,
                      f"「{t.value}」是关键字，不能当{what}",
                      tok=t,
                      hint="换个说法就行（中文同义词很多，比如「类」→「种类」）；"
                           "全部关键字见 `jishi --ai-card` 的「关键字（全部）」")
        self._err(ParseMissingNameError, f"这里需要一个{what}")

    def _expect_attr_name(self) -> Token:
        """`.` 后面的属性名 —— **允许关键字**（M34）。

        为什么要放开：属性名位置没有歧义（`.` 之后必然是名字），而关键字
        表是会长大的。M34 加 `匹配` 时，`正则.匹配`（M33 刚写的标准库函数、
        真实项目在用）立刻解析不了——「加一个关键字就撞掉一个既有 API」
        这种事不该反复发生。

        变量名、参数名、字典键那些位置**仍然不许**用关键字（与 Python 一致），
        这里只放开最无歧义的一处。

        顺带把属性名走一遍容错解析：写英文关键字时给中文建议。
        """
        t = self._peek()
        if t.type == "NAME":
            return self._next()
        if t.type == "KEYWORD":
            self._next()
            return t
        self._err(ParseMissingNameError, "这里需要一个属性名")

    #: 中文里「逻辑与 / 逻辑或」的常见说法 —— 它们**不是关键字**。
    #:
    #: 📌 为什么不做成 `且` 的别名：项目规矩是「一个能力不造两个名字」。
    #:    但报错**必须点名**（清单原话：「报错却指向别处，1000 行文件里找了一轮」）。
    #: ⚠️ 与 Rust `parser.rs::逻辑近义词` **逐字一致**（报错渲染要三宿主相同）。
    _逻辑近义词 = ("且", "并且", "而且", "或者", "但是", "可是")

    def _逻辑提示(self):
        """当前 token（必要时看**前一个**）是不是「逻辑近义词」。

        M220 补两点：
        ① `不` 也点名 —— 中文语感里「不」就是否定，写 `如果 不 甲` 时
           报错指在冒号/下一行上，人看不出是「不」的问题；
           ⚠️ **不新增关键字**（语法面冻结，M36），只在报错里指路。
        ② 冒号检查时当前 token 可能已经越过了那个词（`如果 不 甲：` 里
           条件只解析出 `不`，届时 cur 是 `甲`）⇒ 回头看一个。
        """
        候选 = [self._peek()]
        if self.pos > 0:
            候选.append(self.tokens[self.pos - 1])
        for t in 候选:
            if t is None or t.type != "NAME":
                continue
            if t.value == "不":
                return ("「不」不是关键字，会被当成名字 —— 逻辑非要写「非」："
                        "`如果 不 甲` 要写成 `如果 非 甲`")
            if t.value in self._逻辑近义词:
                return f"「{t.value}」不是关键字，会被当成名字 —— 逻辑运算符只有 与 / 或 / 非"
        return None

    def _expect_newline(self):
        if self._at("NEWLINE"):
            return self._next()
        # 容错解析（M7.5）：行尾残留英文运算符（and/or/not/in/is）→ 中文建议
        nxt = self._peek()
        if nxt.type == "NAME" and nxt.value in _EN_VALUE_HINTS:
            self._check_en_word(nxt, mode="newline")
        self._err(ParseUnexpectedError,
                  f"这一行没写完，但下一行已经开始了——是不是少了个符号？",
                  hint=self._逻辑提示())

    # -- 程序入口 ----------------------------------------------------------

    def parse(self) -> A.Program:
        body = self._parse_statements(until=("EOF",))
        return A.Program(body=body)

    def _parse_statements(self, until: tuple[str, ...]) -> list[A.Node]:
        stmts: list[A.Node] = []
        while True:
            t = self._peek()
            if t.type in until or t.type == "EOF":
                break
            if t.type == "NEWLINE":
                self._next()
                continue
            if t.type == "DEDENT":
                if "DEDENT" in until:
                    break
                self._err(ParseUnexpectedError, "这里多了一个退格缩进", tok=t)
            stmt = self._parse_statement()
            # 解析期脱糖的语句（如 M26.2 的「用 … 为」）会返回多条语句，
            # 在这里一次性展平：后面的编译器/解释器只看到普通语句。
            if isinstance(stmt, list):
                stmts.extend(stmt)
                continue
            stmts.append(stmt)
            # 块语句（如果/遍历/循环/当/函数/尝试）自带结构，以 DEDENT 结束，
            # 不需要（也没有）行尾 NEWLINE
            if isinstance(stmt, (A.If, A.For, A.Loop, A.While, A.FuncDef,
                                 A.ClassDef, A.RecordDef, A.Try, A.Pass)):
                continue
            # M319：语句里的多语句匿名函数以 DEDENT 收尾 —— 那个 NEWLINE
            # 已经在块体里被消费掉了，此时下一行的第一个 token 直接开始新语句，
            # 不该再要求一条 NEWLINE（否则 `令 f = 函数(x)：…` 后面必报错）。
            if (self.pos > 0
                    and self.tokens[self.pos - 1].type == "DEDENT"):
                continue
            if not self._at("NEWLINE") and self._peek().type != "EOF":
                self._expect_newline()
            elif self._at("NEWLINE"):
                self._next()
        return stmts

    def _parse_global(self) -> A.Node:
        """`全局 甲, 乙`（M210 / A2）。

        名字之间可以用逗号、顿号或空白；**一行读完**（不需要冒号、不跟代码块）。
        """
        t = self._next()                      # 吃掉「全局」
        names: list[str] = []
        while True:
            nt = self._peek()
            if nt.type != "NAME":
                self._err(ParseUnexpectedError,
                          f"「全局」后面要跟变量名，看到的是「{nt.value}」",
                          hint="例如：全局 计数, 缓存", tok=nt)
            names.append(nt.value)
            self._next()
            if self._at_op(",") or self._at_op("、"):
                self._next()
                continue
            break
        if not self._at("NEWLINE") and self._peek().type != "EOF":
            bad = self._peek()
            self._err(ParseUnexpectedError,
                      f"「全局」后面多了「{bad.value}」—— 一行只写名字，用逗号隔开",
                      hint="例如：全局 计数, 缓存", tok=bad)
        return A.Global(line=t.line, col=t.col, names=names)

    # -- 语句 --------------------------------------------------------------

    def _parse_statement(self) -> A.Node:
        t = self._peek()
        if t.type == "KEYWORD":
            kw = t.value
            # 真/假/空/非 作为值开头的表达式语句
            if kw in ("真", "假", "空", "非"):
                return self._parse_expr_stmt()
            if kw == "令":
                return self._parse_assign(decl=True)
            if kw == "全局":
                return self._parse_global()
            if kw == "如果":
                return self._parse_if()
            if kw == "遍历":
                return self._parse_for()
            if kw == "循环":
                return self._parse_loop()
            if kw == "当":
                return self._parse_while()
            if kw == "中断":
                self._next()
                return A.Break(line=t.line, col=t.col)
            if kw == "继续":
                self._next()
                return A.Continue(line=t.line, col=t.col)
            if kw == "函数":
                return self._parse_funcdef()
            if kw == "类":
                return self._parse_classdef()
            if kw == "返回":
                return self._parse_return()
            if kw == "导入":
                return self._parse_import()
            if kw == "尝试":
                return self._parse_try()
            if kw == "用":
                return self._parse_with()
            if kw == "匹配":
                return self._parse_match()
            if kw == "枚举":
                return self._parse_enum()
            if kw == "情形":
                self._err(ParseUnexpectedError,
                          "「情形」只能写在「匹配」的代码块里",
                          hint=_MATCH_HINT, tok=t)
            if kw == "抛出":
                return self._parse_raise()
            if kw in ("捕获", "最终"):
                self._err(ParseUnexpectedError,
                          f"「{kw}」必须跟在「尝试」的代码块后面",
                          hint="写法是：\n尝试：\n    …\n捕获 值错误 为 e：\n    …",
                          tok=t)
            if kw in _FUTURE_KEYWORDS:
                self._err(ParseUnexpectedError,
                          f"「{kw}」是保留关键字，{_FUTURE_KEYWORDS[kw]}"
                          f"功能将在后续版本支持", tok=t)
            self._err(ParseUnexpectedError,
                      f"不能以关键字「{kw}」开头写这句话", tok=t)

        if t.type == "NAME":
            # M228（A3/D9）：**语句开头**的名字若以多字关键字为前缀 ⇒ 粘连。
            #
            # 只在语句开头判：`令 函数值 = 1` 里的「函数值」在 `令` 之后，
            # 走不到这里，所以是合法名字（这是本次放宽的关键）。
            _kw = glue_prefix(str(t.value))
            if _kw:
                self._err(
                    LexKeywordGlueError,
                    f"「{t.value}」被当成了一个名字，但它的开头是关键字「{_kw}」",
                    hint=(f"你是不是想写「{_kw} {str(t.value)[len(_kw):]}」？"
                          f"关键字和后面的内容之间要留空格"),
                    tok=t, underline=(t.col, t.col + len(_kw) - 1))
            # 容错解析（M7.5）：英文关键字/内建 → 中文建议
            self._check_en_word(t, mode="stmt")
            # M320：`记录` 是**软关键字** —— 只在语句开头、后面紧跟一个名字时
            # 才是记录类型声明；`令 记录 = []` / `记录.追加(…)` 照常当普通变量名。
            if t.value == "记录" and self._peek(1).type == "NAME":
                return self._parse_recorddef()
            # 赋值（含 a[0] = v、a.b = v） or 表达式语句
            if self._looks_like_assign():
                return self._parse_assign(decl=False)
            return self._parse_expr_stmt()

        # 直接以值开头的表达式语句：1 + 2、"你好"、[1, 2]、-5、(1+2)、真、非 x
        if (t.type in ("NUMBER", "STRING")
                or (t.type == "OP" and t.value in ("[", "(", "-"))
                or (t.type == "KEYWORD" and t.value in ("真", "假", "空", "非"))):
            return self._parse_expr_stmt()

        if t.type == "OP" and t.value == ":":
            # 空块占位：单独的冒号行表示什么都不做
            self._next()
            return A.Pass(line=t.line, col=t.col)

        self._err(ParseUnexpectedError,
                  f"不知道怎么写这句话：{self._describe(t)}",
                  hint=_续行提示(t), tok=t)

    def _describe(self, t: Token) -> str:
        # M224：缩进类 token 的 value 是**缩进宽度**（数字），直接印出来就是
        # 「不知道怎么写这句话：「4」」—— 用户实测撞到，完全看不懂。
        if t.type == "INDENT":
            return "缩进"
        if t.type == "DEDENT":
            return "反缩进"
        if t.type == "NEWLINE":
            return "行尾"
        if t.type == "KEYWORD":
            return f"关键字「{_tok_text(t)}」"
        if t.type == "NAME":
            return f"名字「{_tok_text(t)}」"
        if t.type == "OP":
            return f"符号「{_tok_text(t)}」"
        return f"「{_tok_text(t)}」"

    # 前瞻：判断从当前位置开始是否是「名字 + 下标/属性 + 赋值符」的赋值语句
    def _looks_like_assign(self) -> bool:
        if self._peek().type != "NAME":
            return False
        i = self.pos + 1
        n = len(self.tokens)
        while i < n:
            t = self.tokens[i]
            if t.type == "OP" and t.value == "[":
                depth = 1
                i += 1
                while i < n and depth > 0:
                    c = self.tokens[i]
                    if c.type == "OP" and c.value == "[":
                        depth += 1
                    elif c.type == "OP" and c.value == "]":
                        depth -= 1
                    i += 1
                continue
            if (t.type == "OP" and t.value == "."
                    and i + 1 < n and self.tokens[i + 1].type == "NAME"):
                i += 2
                continue
            break
        return (i < n and self.tokens[i].type == "OP"
                and self.tokens[i].value in _ASSIGN_OPS)

    # ------------------------------------------------------------------
    # M367：记录解构（令）与记录模式（情形 拆）—— 解析期脱糖
    # ------------------------------------------------------------------
    def _parse_record_pattern(self, mode: str, seen_bindings: Optional[set] = None):
        """解析一条记录模式或枚举变体模式（M367 / M368）。

        记录：`点(横=甲, 纵=乙)`
        变体：`表达式.数字(值=甲)`（`情形 拆` 里可省略括号 `表达式.数字`，只看标签）

        mode = "bind"（`令` 解构）/ "match"（`情形 拆`）。
        返回 {"kind": "record", "type": …, "fields": …} 或
             {"kind": "variant", "enum": …, "variant": …, "fields": …}；
        fields 项 = (字段名, 种类, 值)，种类 ∈ {"bind","wildcard","literal","record"}。
        """
        if seen_bindings is None:
            seen_bindings = set()
        type_tok = self._expect_name("记录类型名")
        kind = "record"
        enum_name = ""
        variant_name = ""
        if self._at_op("."):
            self._next()                               # .
            var_tok = self._expect_name("变体名")
            kind = "variant"
            enum_name = type_tok.value
            variant_name = var_tok.value
            label = f"{enum_name}.{variant_name}"
        else:
            label = type_tok.value
        is_var = kind == "variant"
        fields: list = []
        seen_fields: set = set()

        def parse_fields() -> bool:
            if not self._at_op("("):
                return False
            self._next()                               # (
            if not self._at_op(")"):
                while True:
                    field_tok = self._expect_name("字段名")
                    fname = field_tok.value
                    if fname in seen_fields:
                        where = "枚举模式" if is_var else "记录模式"
                        hint = ("同一枚举模式里每个字段只写一次" if is_var
                                else "同一记录模式里每个字段只写一次")
                        self._err(ParseUnexpectedError,
                                  f"字段「{fname}」在{where}里写了两次",
                                  hint=hint,
                                  tok=field_tok)
                    seen_fields.add(fname)
                    if not self._at_op("="):
                        if mode == "bind":
                            who = "枚举解构" if is_var else "记录解构"
                            msg = f"「令」的{who}要按字段名写：「{fname} = 变量」"
                            if is_var:
                                hint = f"例如：令 {label}({fname} = 甲) = 某值"
                            else:
                                hint = ("例如：令 点(横=甲, 纵=乙) = 某点"
                                        "（不按位置绑定）")
                        else:
                            who = "枚举变体模式" if is_var else "记录模式"
                            msg = f"{who}要按字段名写：「{fname} = 值」"
                            if is_var:
                                hint = f"例如：情形 拆 {label}({fname} = 甲)："
                            else:
                                hint = ("例如：情形 拆 点(横=0, 纵=乙)："
                                        "（不按位置匹配）")
                        self._err(ParseUnexpectedError, msg, hint=hint,
                                  tok=field_tok)
                    self._next()                       # =
                    t = self._peek()
                    if t.type == "NAME":
                        nxt = self._peek(1)
                        nested = (nxt.type == "OP" and nxt.value == "(")
                        if not nested and nxt.type == "OP" and nxt.value == ".":
                            nested = self._peek(2).type == "NAME"
                        if nested:
                            sub = self._parse_record_pattern(mode, seen_bindings)
                            fields.append((fname, "record", sub))
                        else:
                            self._next()
                            if mode == "match" and t.value in ("_", "其他"):
                                fields.append((fname, "wildcard", None))
                            elif t.value == "_":
                                fields.append((fname, "wildcard", None))
                            else:
                                if t.value in seen_bindings:
                                    where = "枚举模式" if is_var else "记录模式"
                                    self._err(
                                        ParseUnexpectedError,
                                        f"变量「{t.value}」在{where}里绑定了两次",
                                        hint="同一个变量名在一条模式里只能绑定一次；"
                                             "不要的字段写 _",
                                        tok=t)
                                seen_bindings.add(t.value)
                                fields.append((fname, "bind", t.value))
                    elif mode == "match" and self._at_pattern_literal():
                        lit = self._parse_pattern_literal()
                        fields.append((fname, "literal", lit))
                    else:
                        if mode == "bind":
                            if is_var:
                                msg = ("「令」的枚举解构里只能绑定变量、写 _ 丢弃，"
                                       "或嵌套模式")
                                hint = f"例如：令 {label}(值 = 甲) = 某值"
                            else:
                                msg = ("「令」解构里只能绑定变量、写 _ 丢弃，"
                                       "或嵌套记录模式")
                                hint = ("要比较字段值请用 匹配 的「情形 拆 …」；"
                                        "例如：令 点(横=甲, 纵=_) = 某点")
                        else:
                            if is_var:
                                msg = ("枚举模式里「字段 = 值」只能写变量名（绑定）、"
                                       "_ / 其他（忽略）、字面量（数字/文本/真/假/空）"
                                       "或嵌套模式")
                                hint = f"例如：情形 拆 {label}(值 = 甲)："
                            else:
                                msg = ("记录模式里「字段 = 值」只能写变量名（绑定）、"
                                       "_ / 其他（忽略）、字面量（数字/文本/真/假/空）"
                                       "或嵌套记录模式")
                                hint = "例如：情形 拆 点(横=0, 纵=乙)："
                        self._err(ParseUnexpectedError, msg, hint=hint, tok=t)
                    if self._at_op(","):
                        self._next()
                        if self._at_op(")"):
                            break
                        continue
                    break
            self._expect_op(")")
            return True

        if not parse_fields():
            if is_var:
                if mode == "bind":
                    self._err(ParseUnexpectedError,
                              f"「令」的枚举解构要写字段：「{label}(字段 = 变量)」",
                              hint=f"例如：令 {label}(值 = 甲) = 某值",
                              tok=type_tok)
                # match 模式允许省略括号：只看变体标签（不拆字段）
            else:
                self._expect_op("(")
        if is_var:
            return {"kind": "variant", "enum": enum_name,
                    "variant": variant_name, "fields": fields}
        return {"kind": "record", "type": type_tok.value, "fields": fields}

    def _pattern_type_expr(self, pat, pos):
        """模式对应的类型表达式：记录 → `点`；变体 → `表达式.数字`。"""
        if pat.get("kind") == "variant":
            return A.Attr(obj=A.Name(id=pat["enum"], **pos),
                          attr=pat["variant"], attr_line=None,
                          attr_col=None, **pos)
        return A.Name(id=pat["type"], **pos)

    def _pattern_label(self, pat) -> str:
        if pat.get("kind") == "variant":
            return f"{pat['enum']}.{pat['variant']}"
        return pat["type"]

    def _pattern_has_variant(self, pat) -> bool:
        if pat is None:
            return False
        if pat.get("kind") == "variant":
            return True
        for _fname, kind, val in pat.get("fields", []):
            if kind == "record" and self._pattern_has_variant(val):
                return True
        return False

    def _at_pattern_literal(self) -> bool:
        t = self._peek()
        if t.type in ("NUMBER", "STRING"):
            return True
        if t.type == "KEYWORD" and t.value in ("真", "假", "空"):
            return True
        if t.type == "OP" and t.value == "-":
            n = self._peek(1)
            return n.type == "NUMBER"
        return False

    def _parse_pattern_literal(self) -> A.Node:
        t = self._peek()
        if t.type == "NUMBER":
            self._next()
            return A.Num(value=t.value, line=t.line, col=t.col)
        if t.type == "STRING":
            self._next()
            return A.Str(value=t.value, line=t.line, col=t.col)
        if t.type == "KEYWORD" and t.value == "真":
            self._next()
            return A.Num(value=True, line=t.line, col=t.col)
        if t.type == "KEYWORD" and t.value == "假":
            self._next()
            return A.Num(value=False, line=t.line, col=t.col)
        if t.type == "KEYWORD" and t.value == "空":
            self._next()
            return A.Name(id="空", line=t.line, col=t.col)
        if t.type == "OP" and t.value == "-":
            minus = self._next()
            nt = self._peek()
            self._next()
            inner = A.Num(value=nt.value, line=nt.line, col=nt.col)
            return A.UnaryOp(op="-", operand=inner, line=minus.line, col=minus.col)
        self._err(ParseUnexpectedError, "这里需要一个字面量", tok=t)

    def _record_pattern_conditions(self, expr, pat, pos, conds, binds):
        """收集记录/变体模式的类型/字面量条件与绑定（深度优先、按书写顺序）。"""
        conds.append(A.Call(
            func=A.Name(id="是实例", **pos),
            args=[expr, self._pattern_type_expr(pat, pos)],
            keywords=[], **pos))
        for fname, kind, val in pat["fields"]:
            fattr = A.Attr(obj=expr, attr=fname, attr_line=None, attr_col=None,
                           **pos)
            if kind == "wildcard":
                continue
            if kind == "literal":
                conds.append(A.Compare(left=fattr, ops=["=="],
                                       comparators=[val], **pos))
            elif kind == "bind":
                binds.append((val, fattr))
            elif kind == "record":
                self._record_pattern_conditions(fattr, val, pos, conds, binds)

    def _record_bind_error_msg(self, pat, expr, pos):
        label = self._pattern_label(pat)
        if pat.get("kind") == "variant":
            prefix = (f"枚举解构「{label}」需要是「{label}」的变体，"
                      f"但拿到「")
        else:
            prefix = (f"记录解构「{label}」需要类型为「{label}」的记录，"
                      f"但拿到「")
        left = A.Str(value=prefix, **pos)
        got = A.Call(func=A.Name(id="类型", **pos), args=[expr],
                     keywords=[], **pos)
        inner = A.BinOp(left=left, op="+", right=got, **pos)
        return A.BinOp(left=inner, op="+", right=A.Str(value="」", **pos), **pos)

    def _desugar_record_binding(self, pat, rhs, start) -> list:
        """`令 点(横=甲, 纵=乙) = 某点`（或变体 `令 表达式.数字(值=甲) = 某值`）脱糖：

            __记录_N__ = <右值>
            如果 非 是实例(__记录_N__, 点):
                抛出 类型错误("记录解构「点」…")
            令 甲 = __记录_N__.横
            令 乙 = __记录_N__.纵
        """
        pos = {"line": start.line, "col": start.col}
        self._record_seq += 1
        tmp = f"__记录_{self._record_seq}__"
        out: list = [A.Assign(target=A.Name(id=tmp, **pos), op="=",
                              value=rhs, decl=True, **pos)]

        def emit(expr, p):
            check = A.UnaryOp(
                op="非",
                operand=A.Call(
                    func=A.Name(id="是实例", **pos),
                    args=[expr, self._pattern_type_expr(p, pos)],
                    keywords=[], **pos),
                **pos)
            raise_stmt = A.Raise(
                value=A.Call(
                    func=A.Name(id="类型错误", **pos),
                    args=[self._record_bind_error_msg(p, expr, pos)],
                    keywords=[], **pos),
                **pos)
            out.append(A.If(branches=[(check, [raise_stmt])], orelse=None, **pos))
            for fname, kind, val in p["fields"]:
                fattr = A.Attr(obj=expr, attr=fname, attr_line=None,
                               attr_col=None, **pos)
                if kind == "wildcard":
                    continue
                if kind == "bind":
                    out.append(A.Assign(target=A.Name(id=val, **pos), op="=",
                                        value=fattr, decl=True, **pos))
                elif kind == "record":
                    emit(fattr, val)

        emit(A.Name(id=tmp, **pos), pat)
        return out

    # 赋值
    def _parse_assign(self, decl: bool) -> A.Node:
        if decl:
            start = self._next()  # 「令」
            if self._at_op("*"):
                # `令 *余 = …`：Python 也要求写成 `*余, = …`。
                # 与其让用户对着「这里需要一个变量名」猜，不如直接说清。
                star_tok = self._peek()
                self._err(
                    ParseUnexpectedError,
                    "「令」后面不能直接写「*」——星号解包至少要有一个固定名字",
                    tok=star_tok,
                    hint="写成 令 甲, *余 = 列表（星号放中间或末尾），"
                         "或只收集全部：令 余 = 列表")
            # M367：`令 点(横=甲, 纵=乙) = 某点` —— 记录解构（解析期脱糖）
            # M368：`令 表达式.数字(值=甲) = 某值` —— 枚举变体解构
            _p1 = self._peek(1)
            _is_destr = (self._peek().type == "NAME"
                         and _p1.type == "OP"
                         and (_p1.value == "("
                              or (_p1.value == "."
                                  and self._peek(2).type == "NAME")))
            if _is_destr:
                pat = self._parse_record_pattern("bind")
                op_tok = self._peek()
                if op_tok.type == "OP" and op_tok.value in _ASSIGN_OPS and op_tok.value != "=":
                    who = "枚举解构" if pat.get("kind") == "variant" else "记录解构"
                    self._err(ParseUnexpectedError,
                              f"{who}只能用「=」，不能用复合赋值", tok=op_tok)
                if not self._at_op("="):
                    self._err(ParseUnexpectedError,
                              f"这里需要一个赋值符号（=、+= 等），但看到了"
                              f"「{_tok_text(op_tok)}」", tok=op_tok)
                self._next()                   # =
                rhs = self._parse_expr()
                return self._desugar_record_binding(pat, rhs, start)
            target_tok = self._expect_name("变量名")
            target: A.Node = A.Name(id=target_tok.value, line=target_tok.line,
                                    col=target_tok.col)
            # 多赋值：令 a, b = ...；M25 起支持星号：令 a, *余 = ...
            if self._at_op(","):
                names = [target]
                star_index: Optional[int] = None
                while self._at_op(","):
                    self._next()
                    if self._at_op("*"):
                        star_tok = self._next()
                        if star_index is not None:
                            self._err(ParseUnexpectedError,
                                      "解包赋值里只能有一个「*」", tok=star_tok)
                        star_index = len(names)
                    elif self._at_op("**"):
                        self._err(ParseUnexpectedError,
                                  "解包赋值里只能用「*」收集剩下的，"
                                  "「**」是收集关键字用的",
                                  tok=self._peek())
                    tok = self._expect_name("变量名")
                    names.append(A.Name(id=tok.value, line=tok.line,
                                        col=tok.col))
                target = A.TargetList(names=names, star_index=star_index,
                                      line=start.line, col=start.col)
        else:
            start = self._peek()
            target = self._parse_postfix()  # 支持 名字[下标] = v、名字.属性 = v
        op_tok = self._next()
        if op_tok.type != "OP" or op_tok.value not in _ASSIGN_OPS:
            self._err(ParseUnexpectedError,
                      f"这里需要一个赋值符号（=、+= 等），但看到了"
                      f"「{_tok_text(op_tok)}」", tok=op_tok)
        if isinstance(target, A.TargetList) and op_tok.value != "=":
            self._err(ParseUnexpectedError,
                      "多赋值（解包）只能用「=」，不能用复合赋值", tok=op_tok)
        value = (self._parse_value_tuple()
                 if isinstance(target, A.TargetList) else self._parse_expr())
        return A.Assign(target=target, op=op_tok.value, value=value,
                        line=start.line, col=start.col, decl=decl)

    # 表达式语句
    def _parse_expr_stmt(self) -> A.Node:
        # 元组赋值 lookahead：名字 , 名字 … = 形式 → 解包赋值
        tup = self._try_parse_tuple_assign()
        if tup is not None:
            return tup
        start = self._peek()
        expr = self._parse_expr()
        return A.ExprStmt(expr=expr, line=start.line, col=start.col)

    def _parse_value_tuple(self) -> A.Node:
        """赋值右值：表达式 (, 表达式)*。多个时包装成列表（多值即列表）。"""
        first = self._parse_expr()
        if not self._at_op(","):
            return first
        start = self._peek()
        elements = [first]
        while self._at_op(","):
            self._next()
            elements.append(self._parse_expr())
        return A.List(elements=elements, line=start.line, col=start.col)

    def _parse_fstring(self, tok: Token) -> A.Node:
        """把 FSTRING 分段组装成字符串拼接（M7 文本插值）。

        「你好 {名字}」→ "你好 " + $文本(名字)（编译期脱糖为 + 链）。

        插值用的是 **`$文本`**（内部保留名）而不是内建 `文本`（M40）：后者是
        用户可见的名字，一句 `导入 文本`（本项目最常用的标准库名）就会把它遮蔽，
        于是**所有 f-string 当场报「模块「文本」不能直接调用」**。`$` 在词法阶段
        就是「无法识别的字符」，用户写不出这个名字，所以永远不会被遮蔽。
        """
        parts: list = tok.value   # [("text", str), ("expr", str), ...]
        nodes: list[A.Node] = []
        for kind, val in parts:
            if kind == "text":
                nodes.append(A.Str(value=val, line=tok.line, col=tok.col))
            else:
                sub_tokens = tokenize(val, self.filename)
                sub = Parser(sub_tokens, [val], self.filename)
                expr = sub._parse_expr()
                nodes.append(A.Call(
                    func=A.Name(id=INTERP_TO_TEXT, line=tok.line, col=tok.col),
                    args=[expr], line=tok.line, col=tok.col))
        if not nodes:
            return A.Str(value="", line=tok.line, col=tok.col)
        result = nodes[0]
        for n in nodes[1:]:
            result = A.BinOp(left=result, op="+", right=n,
                             line=tok.line, col=tok.col)
        return result

    def _parse_comp_tail(self, *, kind: str, elt: Optional[A.Node],                         key: Optional[A.Node] = None,
                         value: Optional[A.Node] = None,
                         line: int, col: int) -> A.Node:
        """解析推导式尾部：遍历 变量 在 可迭代 [如果 条件]（M7）。

        调用时「遍历」关键字尚未消费，当前游标指向它。
        """
        self._expect_kw("遍历")
        target_tok = self._expect_name("循环变量名")
        self._expect_kw("在")
        # 可迭代对象**不认条件表达式**：紧随其后的「如果」是过滤子句
        # （`[x 遍历 x 在 y 如果 条件]`），不能被迭代对象吃掉（M36）
        it = self._parse_expr(allow_ternary=False)
        target = A.Name(id=target_tok.value, line=target_tok.line,
                        col=target_tok.col)
        condition = None
        if self._at_kw("如果"):
            self._next()
            condition = self._parse_expr()
        return A.Comprehension(
            kind=kind, elt=elt, key=key, value=value,
            target=target, iter=it, condition=condition,
            line=line, col=col)

    def _try_parse_tuple_assign(self) -> Optional[A.Node]:
        """探测「目标 , 目标 … = 表达式」；不匹配则返回 None 不消耗 token。

        目标可以是普通变量名，M321 起也可以是下标 / 属性（`结果[0], 结果[1] = …`、
        `对象.甲, 列[0] = …`）；带星号的解包只收普通变量名。
        走试探解析：失败就恢复 `self.pos`，让正常表达式语句路径处理。
        """
        saved = self.pos
        start_tok = self._peek()
        specs: list[tuple[Optional[Token], Token, A.Node]] = []  # (星号 token|None, 目标起点 token, 目标节点)
        saw_comma = False
        while True:
            star_tok: Optional[Token] = None
            if self._at_op("*"):
                star_tok = self._next()
            tgt_tok = self._peek()
            try:
                tgt = self._parse_postfix()
            except JishiError:
                self.pos = saved
                return None
            specs.append((star_tok, tgt_tok, tgt))
            if self._at_op(","):
                self._next()
                saw_comma = True
                continue
            break
        if not saw_comma or len(specs) < 2 or not self._at_op("="):
            self.pos = saved
            return None

        # 确认是解包赋值：校验并真正构造 AST（此时 token 已消耗到 `=`）
        if any(st is not None for st, _tt, _tg in specs) and any(
                not isinstance(tg, A.Name) for _st, _tt, tg in specs):
            star_tok = next(st for st, _tt, _tg in specs if st is not None)
            self._err(ParseUnexpectedError,
                      "带星号「*」的解包只支持普通变量名，不能和下标/属性目标混用",
                      tok=star_tok)
        nodes: list[A.Node] = []
        star_index: Optional[int] = None
        for k, (star_tok, tgt_tok, tgt) in enumerate(specs):
            if star_tok is not None:
                if star_index is not None:
                    self._err(ParseUnexpectedError,
                              "解包赋值里只能有一个「*」", tok=star_tok)
                if not isinstance(tgt, A.Name):
                    self._err(ParseUnexpectedError,
                              "星号「*」只能配普通变量名；下标或属性目标直接写完整目标就行",
                              tok=star_tok)
                star_index = k
            if not isinstance(tgt, (A.Name, A.Subscript, A.Attr)):
                what = ("调用的结果" if isinstance(tgt, A.Call)
                        else "这个表达式")
                self._err(ParseUnexpectedError,
                          f"不能给{what}赋值——赋值目标只能是变量名、下标或属性",
                          hint="例如：结果[0], 结果[1] = 1, 2 或 对象.字段, 列[i] = …",
                          tok=tgt_tok)
            nodes.append(tgt)
        self._next()                           # 消费「=」
        value = self._parse_value_tuple()
        return A.Assign(
            target=A.TargetList(names=nodes, star_index=star_index,
                                line=start_tok.line, col=start_tok.col),
            op="=", value=value, line=start_tok.line, col=start_tok.col,
            # 🔴 **M296**：这条是**裸**解包赋值（用户没写 `令`）——
            # 与 `令 甲, 乙 = …` 走的是两个入口。要标成 `decl=False`，
            # 否则 `declcheck` 认不出「函数里漏写 `令`」。
            decl=False)

    # 如果 / 否则如果 / 否则
    def _parse_if(self) -> A.Node:
        start = self._next()  # 如果
        branches = []
        test = self._parse_expr()
        self._expect_colon("如果")
        body = self._parse_block()
        branches.append((test, body))
        orelse = None
        while self._at_kw("否则") or self._at_kw("否则如果"):
            tok = self._next()
            if tok.value == "否则如果" or self._at_kw("如果"):
                # 「否则如果」整体，或「否则 如果」分开写
                if tok.value == "否则":
                    self._next()  # 消费「如果」
                t2 = self._parse_expr()
                self._expect_colon("否则如果")
                b2 = self._parse_block()
                branches.append((t2, b2))
            else:
                self._expect_colon("否则")
                orelse = self._parse_block()
                break
        return A.If(branches=branches, orelse=orelse,
                    line=start.line, col=start.col)

    # 遍历
    def _parse_for(self) -> A.Node:
        """`遍历 [变量, 变量…] 在 可迭代：`。

        多变量（解包遍历，M41）走**解析期脱糖**：编译器只认单变量循环，
        所以这里改写成「单个临时循环变量 + 循环体开头一句解包赋值」：

            遍历 名字, 年龄 在 对们：
                打印(名字, 年龄)

        脱糖成：

            遍历 __遍历项_N__ 在 对们：
                令 名字, 年龄 = __遍历项_N__
                打印(名字, 年龄)

        好处与 M26.2 的脱糖同一思路：**三个执行器与两个宿主一行都不用改**，
        行为必然一致（`令 a, b = …` 早就支持解包了）。
        """
        start = self._next()
        first_tok = self._expect_name("循环变量名")
        names = [A.Name(id=first_tok.value, line=first_tok.line,
                        col=first_tok.col)]
        star_index: Optional[int] = None
        while self._at_op(","):
            self._next()
            if self._at_op("*"):               # 星号解包：遍历 头, *尾 在 …
                star_tok = self._next()
                if star_index is not None:
                    self._err(ParseUnexpectedError,
                              "解包遍历里只能有一个「*」", tok=star_tok)
                star_index = len(names)
            tok = self._expect_name("循环变量名")
            names.append(A.Name(id=tok.value, line=tok.line, col=tok.col))
        self._expect_kw("在")
        it = self._parse_expr()
        self._expect_colon("遍历")
        body = self._parse_block()
        if len(names) == 1:
            return A.For(target=names[0], iter=it, body=body,
                         line=start.line, col=start.col)
        # 多变量：脱糖（临时名带 `__`，用户写不出来，见 M40 的「内部名」纪律）
        tmp = A.Name(id=f"__遍历项_{start.line}_{start.col}__",
                     line=start.line, col=start.col)
        unpack = A.Assign(target=A.TargetList(names=names,
                                              star_index=star_index,
                                              line=start.line, col=start.col),
                          op="=", value=tmp, line=start.line, col=start.col)
        return A.For(target=tmp, iter=it, body=[unpack] + list(body),
                     line=start.line, col=start.col)

    # 循环 N 次
    def _parse_loop(self) -> A.Node:
        start = self._next()
        times = self._parse_expr()
        if self._at_kw("次"):
            self._next()
        self._expect_colon("循环")
        body = self._parse_block()
        return A.Loop(times=times, body=body, line=start.line, col=start.col)

    # 当
    def _parse_while(self) -> A.Node:
        start = self._next()
        test = self._parse_expr()
        self._expect_colon("当")
        body = self._parse_block()
        return A.While(test=test, body=body, line=start.line, col=start.col)

    # 函数
    def _parse_params(self) -> tuple[list[str], list, list, list]:
        """解析 `( … )` 里的形参表，返回 (params, defaults, annotations, kinds)。

        支持（M25）：普通参数、默认值 `y = 1`、类型标注 `x: 整数`、
        `*参数`（收集多余的位置实参成列表）、`**选项`（收集未匹配的关键字成字典）。

        顺序用一个三态标记约束（与 Python 对齐，都尽早报中文错）：
        ``普通… → *参数? → **选项?``。简化点：`*参数` 之后不允许再有普通参数
        （那属于「只能关键字传参」的进阶写法，暂不开放，直接给中文提示）。
        """
        self._expect_op("(")
        params: list[str] = []
        # `defaults` 与 `params` **等长对齐**，`None` 表示「这个参数没写默认值」。
        # ⚠️ 这一层是**无歧义**的：写成 `空` 的默认值在 AST 里是 Name 节点
        # （不是 `None`），所以「没默认值」与「默认值是 `空`」分得开。
        # 真正会出问题的是**运行期**：那里存的是**值**，`空` 就是 `None`，
        # 拿它当「没默认值」的哨兵就撞车了 ⇒ 运行期一律存**紧凑尾部**
        # （见 `interpreter.py` / `vm.py` / `rust/src/lib.rs` / `node/vm.js`）。
        defaults: list = []
        annotations: list = []
        kinds: list[int] = []
        #: "normal" → 还能接普通参数；"starred" → 只接 **选项；"done" → 收尾
        state = "normal"
        star_tok = None

        if not self._at_op(")"):
            while True:
                kind = ParamKind.NORMAL
                if self._at_op("**") or self._at_op("*"):
                    is_dstar = self._peek().value == "**"
                    tok = self._next()
                    if is_dstar:
                        if state == "done":
                            self._err(ParseUnexpectedError,
                                      "「**选项」只能有一个", tok=tok)
                        state = "done"
                        kind = ParamKind.VARKW
                    else:
                        if state != "normal":
                            self._err(
                                ParseUnexpectedError,
                                "「*参数」只能有一个，而且要写在「**选项」前面",
                                tok=tok)
                        state = "starred"
                        star_tok = tok
                        kind = ParamKind.VARARGS
                else:
                    if state == "starred":
                        self._err(
                            ParseUnexpectedError,
                            "「*参数」后面不能再有普通参数——"
                            "多余的位置实参都归它收了",
                            tok=star_tok,
                            hint="要传更多参数请用关键字，"
                                 "或把普通参数写在「*参数」前面")
                    if state == "done":
                        self._err(ParseUnexpectedError,
                                  "「**选项」必须是最后一个参数",
                                  tok=self._peek())

                p = self._expect_name("参数名")
                params.append(p.value)
                kinds.append(kind)

                ann = self._parse_annotation_opt()
                if kind != ParamKind.NORMAL and ann is not None:
                    self._err(
                        ParseUnexpectedError,
                        f"「{'**' if kind == ParamKind.VARKW else '*'}"
                        f"{_tok_text(p)}」是收集参数，不能写类型标注",
                        tok=p,
                        hint="它收进来的元素类型不固定；"
                             "要检查请在函数体里用 断言")
                annotations.append(ann)

                if self._at_op("="):
                    if kind != ParamKind.NORMAL:
                        self._err(
                            ParseUnexpectedError,
                            f"「{'**' if kind == ParamKind.VARKW else '*'}"
                            f"{_tok_text(p)}」是收集参数，不能有默认值",
                            tok=p,
                            hint="它没收到东西时自然是空列表/空字典")
                    self._next()
                    defaults.append(self._parse_expr())
                else:
                    defaults.append(None)

                if self._at_op(","):
                    self._next()
                    if self._at_op(")"):     # 尾随逗号
                        break
                    continue
                break

        # 有默认值的参数必须排在最后（与 Python 一致）
        seen_default = False
        for i, d in enumerate(defaults):
            if d is not None:
                seen_default = True
            elif seen_default and kinds[i] == ParamKind.NORMAL:
                self._err(ParseUnexpectedError,
                          f"参数「{params[i]}」没有默认值，"
                          f"但它排在有默认值的参数后面——"
                          f"有默认值的参数要放在最后")
        self._expect_op(")")
        return params, defaults, annotations, kinds

    def _parse_funcdef(self) -> A.Node:
        start = self._next()
        name_tok = self._expect_name("函数名")
        params, defaults, annotations, kinds = self._parse_params()
        # 返回类型标注（M24.3）：-> 类型名
        returns = None
        if self._at_op("->"):
            self._next()
            returns = self._parse_annotation_name("返回类型")
        self._expect_colon("函数")
        body = self._parse_block()
        return A.FuncDef(name=name_tok.value, params=params, body=body,
                         defaults=defaults, annotations=annotations,
                         param_kind=kinds, returns=returns,
                         line=start.line, col=start.col)

    def _parse_annotation_name(self, what: str) -> str:
        """读取一个类型标注名（支持 `模块.名字` 这种带点的写法）。

        限定成「名字[.名字]*」而不是任意表达式：标注是给人看的类型名，
        写成表达式只会让人困惑，尽早报错更友好。
        """
        tok = self._expect_name(what)
        text = tok.value
        while self._at_op("."):
            self._next()
            text += "." + self._expect_name(what).value
        return text

    def _parse_annotation_opt(self) -> Optional[str]:
        """可选的 `: 类型名` 参数标注；没写返回 None。"""
        if not self._at_op(":"):
            return None
        self._next()
        return self._parse_annotation_name("类型名")

    # 类
    def _err_at(self, exc: type, msg: str, node: A.Node,
                hint: Optional[str] = None):
        """按 AST 节点位置报错（块解析完之后拿不到 token 时用）。

        块语句（类体、函数体）解析完之后，`self._peek()` 已经指到块后面去了，
        用 `_err` 会把错误标在下一行。这里按节点自带的 line/col 合成一个
        最小 token，让下划线落在**出错那一行**上。
        """
        line = getattr(node, "line", 1) or 1
        col = getattr(node, "col", 1) or 1
        src = (self.source_lines[line - 1]
               if 0 < line <= len(self.source_lines) else "")
        tok = Token("NAME", "", line=line, col=col, end_col=col + 1,
                    source_line=src)
        self._err(exc, msg, hint=hint, tok=tok)

    def _check_class_body(self, body: list[A.Node]) -> None:
        """类体只允许「方法 / 类变量 / 占位」——**解析期**统一校验（M35）。

        为什么要在解析期拦：不拦的话三个执行器给的答案**各不相同**，而且
        一个比一个糟（M35 实测）：

        | 类体里写了 | 树遍历 | Python VM / C VM |
        |---|---|---|
        | `打印("…")` | 报「不支持 ExprStmt」 | **静默忽略**（副作用没发生） |
        | `x += 5` | 报「不支持 Assign」 | 当成 `x = 5` **静默算错** |
        | `x[0] = 1` | 报「不支持 Assign」 | 抛英文 `'Subscript' object has no attribute 'id'` |
        | `"说明"` | 报「不支持 ExprStmt」 | 静默忽略 |
        | `:`（空类占位） | 报「不支持 Pass」 | 静默忽略（**但空类就该这么写**） |

        在解析期拦下来，一处覆盖全部执行器（它们都要过 parser），
        而且把「静默算错 / 英文内部错」统一成一条说得清的中文提示。
        顺便让 `:`（空类占位）在三个执行器上都合法——这是空类的自然写法。

        （注：空块在基石里是**单独一行冒号**，没有 Python 那样的 `pass` 关键字；
        M32 时曾把这条记成「树遍历不支持类体里写 通过」——那是个误判：
        `通过` 从来不是关键字，它是个名字，于是被当成表达式语句。）
        """
        for node in body:
            if isinstance(node, A.FuncDef):
                continue
            if isinstance(node, A.Pass):
                continue                      # 空类占位：单独一行「:」
            if (isinstance(node, A.Assign)
                    and isinstance(node.target, A.Name) and node.op == "="):
                continue                      # 类变量
            kind = type(node).__name__
            if isinstance(node, A.Assign):
                if isinstance(node.target, A.Name):
                    msg = (f"类体里不能用「{node.target.id} {node.op}」——"
                           f"类变量只能在类体里用一次性的「名字 = 值」声明")
                else:
                    msg = ("类体里不能对下标或属性赋值，"
                           "只能用「名字 = 值」定义类变量")
                hint = ("类变量要在类体里用一次性的「=」声明：\n"
                        "类 甲：\n"
                        "    计数 = 0          # 类变量\n"
                        "    函数 加(自身)：    # 方法\n"
                        "        甲.计数 += 1   # 改类变量写在方法里")
            elif isinstance(node, A.ExprStmt):
                if (isinstance(node.expr, A.Name)
                        and node.expr.id == "通过"):
                    # 从 Python 借来的写法，特意点名——否则用户会以为
                    # 「通过」是关键字只是位置不对（M35 实测确实有人这么写）
                    self._err_at(
                        ParseUnexpectedError,
                        "类体里不能写「通过」——它不是关键字，只是个普通名字",
                        node,
                        hint=("空类用「单独一行冒号」占位：\n"
                              "类 空类：\n"
                              "    :\n\n"
                              "（基石没有 Python 的 `pass`；`通过` 在别的地方"
                              "也只是个名字，写了会报「找不到这个名字」。）"))
                    continue
                msg = "类体里不能写「表达式语句」（比如调用函数）"
                hint = ("类体里只放声明，不放会执行的东西：\n"
                        "类 甲：\n"
                        "    计数 = 0\n"
                        "    函数 打招呼(自身)：\n"
                        "        打印(\"你好\")   # 想执行就写进方法里\n\n"
                        "想在类上写说明文字，请用注释（# 开头）。")
            else:
                msg = (f"类体里只能写方法（函数）、类变量（名字 = 值）"
                       f"或空类占位（:），不能写「{kind}」")
                hint = _CLASS_HINT
            self._err_at(ParseUnexpectedError, msg, node, hint=hint)

    def _parse_classdef(self) -> A.Node:
        start = self._next()
        name_tok = self._expect_name("类名")
        base = None
        if self._at_kw("继承"):
            self._next()
            base = self._expect_name("基类名").value
        self._expect_colon("类")
        body = self._parse_block()
        self._check_class_body(body)

        # M23.4：方法体里的 `超()` → `超(自身, "定义类名")`。
        # 解析期就知道「写在哪个类里」，比运行时猜实例的类更准
        #（多级继承时运行时猜会错，见 _desugar_super 的说明）。
        for node in body:
            if isinstance(node, A.FuncDef):
                self_param = node.params[0] if node.params else None
                _desugar_super(node, name_tok.value, self_param, self.filename)

        return A.ClassDef(name=name_tok.value, base=base, body=body,
                          line=start.line, col=start.col)

    # 记录类型（M320）
    def _parse_recorddef(self) -> A.Node:
        """`记录 点：` 换行缩进写固定字段。

        每行一个字段：`字段名`（必填，没有默认值）或 `字段名 = 默认值`。
        带默认值的字段必须排在最后（与函数参数同一条规则）。

        `记录` 是**软关键字**（不是 KEYWORD）：只有走到这里、也就是「语句开头 +
        后面紧跟一个名字」时才当声明；`令 记录 = []`、`记录.追加(…)` 照常是名字。
        """
        start = self._next()                    # 消费「记录」
        name_tok = self._expect_name("记录名")
        self._expect_colon("记录")
        if not self._at("NEWLINE"):
            self._err(ParseBlockError,
                      "「记录」后面必须换行，然后缩进写字段",
                      hint=_RECORD_HINT, tok=start)
        self._next()                            # NEWLINE
        if not self._at("INDENT"):
            self._err(ParseBlockError,
                      "「记录」需要一个代码块：换行缩进，每行写一个字段",
                      hint=_RECORD_HINT, tok=start)
        self._next()                            # INDENT
        fields: list[tuple[str, "Optional[A.Node]"]] = []
        seen: set[str] = set()
        seen_default = False
        while not self._at("DEDENT") and not self._at("EOF"):
            if self._at("NEWLINE"):
                self._next()
                continue
            if self._at_op(":"):
                self._err(ParseBlockError,
                          "「记录」里至少要写一个字段",
                          hint=_RECORD_HINT)
            ftok = self._expect_name("字段名")
            fname = ftok.value
            if fname in seen:
                self._err(ParseUnexpectedError,
                          f"记录「{name_tok.value}」里字段「{fname}」写重了",
                          hint="同一个记录里每个字段只能写一次",
                          tok=ftok)
            seen.add(fname)
            default = None
            if self._at_op("="):
                self._next()
                if self._at("NEWLINE") or self._at("DEDENT") or self._at("EOF"):
                    self._err(ParseUnexpectedError,
                              f"字段「{fname}」的默认值不能空着",
                              hint=f"写成「{fname} = 表达式」，例如 {fname} = 0",
                              tok=ftok)
                default = self._parse_expr()
                seen_default = True
            else:
                if seen_default:
                    self._err(ParseUnexpectedError,
                              f"字段「{fname}」没有默认值，但前面已经有带默认值的字段了",
                              hint="把没有默认值的字段挪到前面（和函数参数一样）",
                              tok=ftok)
            fields.append((fname, default))
            if self._at("NEWLINE"):
                self._next()
            elif not self._at("DEDENT") and not self._at("EOF"):
                bad = self._peek()
                self._err(ParseUnexpectedError,
                          f"字段「{fname}」后面多了「{_tok_text(bad)}」",
                          hint="一行只写一个字段：字段名，或 字段名 = 默认值",
                          tok=bad)
        if self._at("DEDENT"):
            self._next()
        if not fields:
            self._err(ParseBlockError,
                      "「记录」里至少要写一个字段",
                      hint=_RECORD_HINT, tok=start)
        return A.RecordDef(name=name_tok.value, fields=fields,
                           line=start.line, col=start.col)

    # 返回
    def _parse_return(self) -> A.Node:
        start = self._next()
        value = None
        if not self._at("NEWLINE") and self._peek().type != "EOF":
            value = self._parse_expr()
            # 多值返回：返回 a, b → 返回列表（基石的多值即列表）
            if self._at_op(","):
                elements = [value]
                while self._at_op(","):
                    self._next()
                    elements.append(self._parse_expr())
                value = A.List(elements=elements, line=start.line,
                               col=start.col)
        return A.Return(value=value, line=start.line, col=start.col)

    # 导入
    def _parse_import(self) -> A.Node:
        start = self._next()
        name_tok = self._expect_name("模块名")
        from_python = False
        from_local = False
        alias = None
        if self._at_kw("从"):
            self._next()
            src = self._expect_name("来源")
            if src.value == "python":
                from_python = True
            elif src.value == "本地包":
                from_local = True
            else:
                self._err(ParseUnexpectedError,
                          f"只能「从 python」或「从 本地包」导入，"
                          f"看到了「{_tok_text(src)}」", tok=src)
            if self._at_kw("为"):
                self._next()
                alias_tok = self._expect_name("别名")
                alias = alias_tok.value
        elif self._at_kw("为"):
            # M18.4：普通标准库导入也支持别名（导入 文本 为 t），避免遮蔽内建
            self._next()
            alias_tok = self._expect_name("别名")
            alias = alias_tok.value
        return A.Import(name=name_tok.value, from_python=from_python,
                        from_local=from_local, alias=alias,
                        line=start.line, col=start.col)

    # 抛出
    def _parse_raise(self) -> A.Node:
        """`抛出 <值>` / **裸 `抛出`**（M220：重抛当前正在处理的异常）。"""
        start = self._next()
        if self._at("NEWLINE") or self._at("DEDENT") or self._peek().type == "EOF":
            return A.Raise(value=None, line=start.line, col=start.col)
        value = self._parse_expr()
        return A.Raise(value=value, line=start.line, col=start.col)

    # 上下文管理器（M26.2）
    def _parse_with(self):
        """`用 <表达式> 为 <名字>：` —— **解析期脱糖**，不新增 AST 节点。

        脱糖成：

            __用_N__ = <表达式>
            名字 = 进入上下文(__用_N__)
            尝试：
                <原来的代码块>
            最终：
                退出上下文(__用_N__)

        好处是三个执行器一行都不用改（`尝试/最终` 的语义早就对齐了，
        `返回`/`中断` 穿透 finally 也早就处理过），行为必然一致。
        `进入上下文`/`退出上下文` 只是普通内建，而 C VM 调内建本来就走
        宿主 —— 与 M23 的 `超()`、M24 的集合字面量同一手法。

        为什么留一个临时变量：**退出要作用在原来的上下文对象上**，不能
        用绑定后的名字。`进入(自身)` 完全可以返回另一个东西（Python 的
        `__enter__` 也允许），拿返回值去 `退出` 就会找错对象。临时变量名
        带双下划线，用户不会撞上。
        """
        start = self._next()                    # 用
        context = self._parse_expr()
        if not self._at_kw("为"):
            self._err(ParseUnexpectedError,
                      "「用」后面要用「为」接一个名字",
                      hint="写法是：\n用 打开(\"数据.txt\") 为 f：\n    内容 = f.读()",
                      tok=self._peek())
        self._next()                            # 为
        name_tok = self._expect_name("名字")
        self._expect_colon("用")
        body = self._parse_block()

        self._with_seq += 1
        tmp = f"__用_{self._with_seq}__"
        pos = {"line": start.line, "col": start.col}
        hold = A.Assign(
            target=A.Name(id=tmp, **pos), op="=", value=context, **pos)
        bind = A.Assign(
            target=A.Name(id=name_tok.value,
                          line=name_tok.line, col=name_tok.col),
            op="=",
            value=A.Call(func=A.Name(id="进入上下文", **pos),
                         args=[A.Name(id=tmp, **pos)], **pos),
            **pos)
        cleanup = A.Try(
            body=body,
            handlers=[],
            finalbody=[A.ExprStmt(
                expr=A.Call(func=A.Name(id="退出上下文", **pos),
                            args=[A.Name(id=tmp, **pos)],
                            **pos),
                **pos)],
            **pos)
        # 返回三条语句；_parse_statements 会把 list 展平
        return [hold, bind, cleanup]

    # 模式匹配（M34.1）
    def _parse_match(self):
        """`匹配 <表达式>：` —— **解析期脱糖**成 if/elif 链，不新增 AST 节点。

        脱糖成：

            __匹配_N__ = <表达式>
            如果 __匹配_N__ == <值①>：
                …
            否则如果 __匹配_N__ == <值②> 或 __匹配_N__ == <值③>：
                …
            否则：
                …

        「解析期脱糖优先」在本项目已经验证过三次（M23 的 `超()`、M24 的
        集合字面量、M26 的 `用 … 为`），这是第四次：**三个执行器一行都不用
        改**，因为 `如果/否则如果/否则` 与 `==`/`或`/`与` 的语义早就对齐了。

        待匹配值先落到临时变量，所以 `<表达式>` **只求值一次**
        （`匹配 取下一个()` 不会因为分支多就跑多次）。
        """
        start = self._next()                       # 匹配
        subject = self._parse_expr()
        self._expect_colon("匹配")
        cases = self._parse_case_block()
        if not cases:
            self._err(ParseBlockError,
                      "「匹配」里至少要写一个「情形」",
                      hint=_MATCH_HINT, tok=start)
        return self._desugar_match(subject, cases, start)

    def _parse_case_block(self) -> list:
        """解析「匹配」的代码块：里面只能是一串「情形」子块。

        不能用 `_parse_block`——它解析的是普通语句，而这里每一行都必须是
        「情形 …：」开头（出了别的就报错，免得用户把普通语句写进来却不生效）。
        """
        if not self._at("NEWLINE"):
            self._err(ParseBlockError,
                      "「匹配」后面必须换行，然后缩进写「情形」",
                      hint=_MATCH_HINT)
        self._next()                               # NEWLINE
        if not self._at("INDENT"):
            self._err(ParseBlockError,
                      "「匹配」的代码块里要写「情形」",
                      hint=_MATCH_HINT)
        self._next()                               # INDENT
        cases = []
        while not self._at("DEDENT") and not self._at("EOF"):
            if self._at("NEWLINE"):
                self._next()
                continue
            if not self._at_kw("情形"):
                self._err(ParseUnexpectedError,
                          "「匹配」的代码块里只能写「情形」，"
                          f"但看到了{self._describe(self._peek())}",
                          hint=_MATCH_HINT)
            cases.append(self._parse_case())
        if self._at("DEDENT"):
            self._next()
        return cases

    def _parse_case(self) -> tuple:
        """一条「情形」：模式（可多个，逗号分隔）+ 可选守卫「如果 条件」。

        M367：`情形 拆 点(横=甲, 纵=乙) [如果 …]：` 走记录模式（第 6 项带回模式）；
        其它写法（含 `拆` 作普通变量名）完全按旧规则。
        """
        start = self._next()                       # 情形
        t = self._peek()
        # M367：显式模式前缀「拆」——只在 `拆 <记录机>`（NAME 后跟 NAME）时启用
        if (t.type == "NAME" and t.value == "拆"
                and self._peek(1).type == "NAME"):
            self._next()                           # 拆
            pat = self._parse_record_pattern("match")
            guard = None
            if self._at_kw("如果"):
                self._next()
                guard = self._parse_expr()
            self._expect_colon("情形")
            body = self._parse_block()
            return (False, [], guard, body, start, pat)
        wildcard = False
        # 两种「不带值」的写法：
        #   `情形 其他：`        通配，兜底（不带守卫时必须放最后）
        #   `情形 如果 条件：`    只有条件，相当于这一条是普通的 if 分支
        # 后者让「按条件一段段筛」写起来很自然：
        #     匹配 分数：
        #         情形 如果 分数 >= 90：……
        #         情形 如果 分数 >= 60：……
        #         情形 其他：……
        if self._at_kw("如果"):
            wildcard = True
        elif t.type == "NAME" and t.value in ("其他", "_"):
            nxt = self._peek(1)
            if ((nxt.type == "OP" and nxt.value == ":")
                    or (nxt.type == "KEYWORD" and nxt.value == "如果")):
                # 想匹配一个**名叫「其他」的变量**，写 `情形 (其他)：` 即可——
                # 加括号后走普通表达式解析，不会被当成通配。
                self._next()
                wildcard = True
        patterns: list[A.Node] = []
        if not wildcard:
            # 值这一层**不认条件表达式**：紧随其后的「如果」是**守卫**
            # （`情形 90 如果 加分：`），不能被值吃掉（M36）。
            # 想写条件表达式当值就加括号：`情形 (甲 如果 c 否则 乙)：`。
            patterns.append(self._parse_expr(allow_ternary=False))
            while self._at_op(","):
                self._next()
                patterns.append(self._parse_expr(allow_ternary=False))
        guard = None
        if self._at_kw("如果"):
            self._next()
            guard = self._parse_expr()
        self._expect_colon("情形")
        body = self._parse_block()
        return (wildcard, patterns, guard, body, start, None)

    def _desugar_match(self, subject, cases, start) -> list:
        pos = {"line": start.line, "col": start.col}
        self._match_seq += 1
        tmp = f"__匹配_{self._match_seq}__"
        if any(c[5] is not None for c in cases):
            return self._desugar_match_patterns(subject, cases, start, tmp, pos)
        bind = A.Assign(target=A.Name(id=tmp, **pos), op="=",
                        value=subject, **pos)

        branches: list = []
        orelse: Optional[list] = None
        for i, (wildcard, patterns, guard, body, ctok, _pat) in enumerate(cases):
            cpos = {"line": ctok.line, "col": ctok.col}
            if wildcard:
                if guard is None:
                    # 裸兜底：它把剩下的情况全接住，所以必须最后
                    if i != len(cases) - 1:
                        self._err(ParseUnexpectedError,
                                  "「情形 其他」要放在最后一条"
                                  "（它把剩下的情况全接住）",
                                  hint=_MATCH_HINT, tok=ctok)
                    orelse = body
                else:
                    # 带守卫的通配（`情形 其他 如果 条件：`）就是个普通条件分支，
                    # 可以放在中间——不成立时继续往下试
                    branches.append((guard, body))
                continue
            tests = [
                A.Compare(left=A.Name(id=tmp, **cpos), ops=["=="],
                          comparators=[p], **cpos)
                for p in patterns
            ]
            test = tests[0] if len(tests) == 1 else A.BoolOp(
                op="或", values=tests, **cpos)
            if guard is not None:
                # 守卫写成 `模式 如果 条件`，等价于「模式命中**且**条件成立」
                test = A.BoolOp(op="与", values=[test, guard], **cpos)
            branches.append((test, body))

        out: list[A.Node] = [bind]
        if not branches:
            # 只有一条无守卫的「情形 其他」——块体无条件执行，摊平即可
            out.extend(orelse or [])
            return out
        out.append(A.If(branches=branches, orelse=orelse, **pos))
        return out

    def _desugar_match_patterns(self, subject, cases, start, tmp, pos) -> list:
        """M367：含 `情形 拆 …` 的匹配脱糖（顺序判断 + `__匹配已_N__` 标志）。

        旧写法（不带 `拆`）仍走上面那条原样脱糖（AST 逐字节不变）；只有出现 `拆` 时
        才用本路径：每条情形变成独立的 `如果 非 已 与 <条件>：`，命中且守卫通过后
        把 `已` 置真；`其他` 兜底放在最后 `如果 非 已：`。`拆` 的绑定用 `令` 写在
        该分支块里（块级作用域：守卫/分支体可见，块外不可见）。
        """
        flag = f"__匹配已_{self._match_seq}__"
        out: list[A.Node] = [A.Assign(target=A.Name(id=tmp, **pos), op="=",
                                      value=subject, **pos, decl=True),
                             A.Assign(target=A.Name(id=flag, **pos), op="=",
                                      value=A.Num(value=False, **pos), decl=True,
                                      **pos)]
        fallback: Optional[list] = None
        any_variant = False
        n = len(cases)
        for i, (wildcard, patterns, guard, body, ctok, pat) in enumerate(cases):
            cpos = {"line": ctok.line, "col": ctok.col}
            if wildcard and guard is None:
                if i != n - 1:
                    self._err(ParseUnexpectedError,
                              "「情形 其他」要放在最后一条"
                              "（它把剩下的情况全接住）",
                              hint=_MATCH_HINT, tok=ctok)
                fallback = body
                continue
            set_flag = A.Assign(target=A.Name(id=flag, **cpos), op="=",
                                value=A.Num(value=True, **cpos), decl=True,
                                **cpos)
            not_flag = A.UnaryOp(op="非", operand=A.Name(id=flag, **cpos),
                                 **cpos)
            if pat is not None:
                if self._pattern_has_variant(pat):
                    any_variant = True
                conds: list = []
                binds: list = []
                self._record_pattern_conditions(A.Name(id=tmp, **cpos), pat,
                                                cpos, conds, binds)
                cond = A.BoolOp(op="与", values=[not_flag] + conds, **cpos)
                stmts: list = []
                for vname, expr in binds:
                    stmts.append(A.Assign(target=A.Name(id=vname, **cpos),
                                          op="=", value=expr, decl=True,
                                          **cpos))
                if guard is not None:
                    inner = list(body) + [set_flag]
                    stmts.append(A.If(branches=[(guard, inner)],
                                      orelse=None, **cpos))
                else:
                    stmts.extend(body)
                    stmts.append(set_flag)
                out.append(A.If(branches=[(cond, stmts)], orelse=None,
                                **pos))
                continue
            # 旧写法混在同一条匹配里：条件照旧（值比较/或/守卫），外面套「非 已 与」
            if wildcard:
                test = guard
            else:
                tests = [
                    A.Compare(left=A.Name(id=tmp, **cpos), ops=["=="],
                              comparators=[p], **cpos)
                    for p in patterns
                ]
                test = tests[0] if len(tests) == 1 else A.BoolOp(
                    op="或", values=tests, **cpos)
                if guard is not None:
                    test = A.BoolOp(op="与", values=[test, guard], **cpos)
            cond = A.BoolOp(op="与", values=[not_flag, test], **cpos)
            stmts = list(body) + [set_flag]
            out.append(A.If(branches=[(cond, stmts)], orelse=None, **pos))
        if fallback is not None:
            out.append(A.If(
                branches=[(A.UnaryOp(op="非", operand=A.Name(id=flag, **pos),
                                     **pos), fallback)],
                orelse=None, **pos))
        elif any_variant:
            # M368：枚举变体匹配漏兜底且一条都没中 ⇒ 运行期「匹配不到」
            prefix = A.Str(value="匹配不到：", **pos)
            shown = A.Call(func=A.Name(id="$文本", **pos),
                           args=[A.Name(id=tmp, **pos)], keywords=[], **pos)
            suffix = A.Str(
                value=" 没有匹配上任何情形，也没有写「情形 其他」兜底", **pos)
            msg = A.BinOp(
                left=A.BinOp(left=prefix, op="+", right=shown, **pos),
                op="+", right=suffix, **pos)
            raise_stmt = A.Raise(
                value=A.Call(func=A.Name(id="值错误", **pos),
                             args=[msg], keywords=[], **pos),
                **pos)
            out.append(A.If(
                branches=[(A.UnaryOp(op="非",
                                     operand=A.Name(id=flag, **pos), **pos),
                           [raise_stmt])],
                orelse=None, **pos))
        return out

    # 枚举（M34.2；M368 带载荷变体）
    def _parse_enum(self):
        """`枚举 <名字>：` —— 解析期脱糖，不新增 AST 节点/操作码。

        旧写法（成员 `红 = 1` 或自动编号的裸名字）：照旧脱糖成「类 + 成员实例」，
        AST 与行为逐字节不变（M34.2）。

        带载荷写法（M368）：只要有一个成员写成 `变体(字段…)`，整个枚举按
        「变体类型」脱糖成：

            <名字> = $造枚举("<名字>", [["数字", ["值"]], ["加法", ["左", "右"]], ["空", []]])

        `$造枚举` 是内部内建（runtime 里造变体类型对象）；构造写
        `名字.变体(…)`，匹配写 `情形 拆 名字.变体(字段 = 模式)：`。
        """
        start = self._next()                       # 枚举
        name_tok = self._expect_name("枚举名")
        self._expect_colon("枚举")
        entries = self._parse_enum_members()
        if not entries:
            self._err(ParseBlockError,
                      "「枚举」里至少要写一个成员",
                      hint=_ENUM_HINT, tok=start)
        if any(kind == "variant" for kind, _tok, _val in entries):
            return self._desugar_enum_variants(name_tok.value, entries,
                                               start, name_tok)
        # 旧写法：照原来的「自动编号」展开与报错，AST/诊断逐字节不变
        members: list = []
        next_auto: Optional[int] = 1
        for kind, mtok, value in entries:
            if kind == "value":
                v = getattr(value, "value", None)
                if (isinstance(value, A.Num) and isinstance(v, int)
                        and not isinstance(v, bool)):
                    next_auto = v + 1
                else:
                    next_auto = None
                members.append((mtok, value))
            else:                                  # 裸成员：自动编号
                if next_auto is None:
                    self._err(ParseUnexpectedError,
                              f"成员「{_tok_text(mtok)}」要写值",
                              hint="上一个成员的值不是整数，没法自动编号，"
                                   "所以这里要写成「名字 = 值」",
                              tok=mtok)
                members.append((mtok, A.Num(
                    value=next_auto, line=mtok.line, col=mtok.col)))
                next_auto += 1
        return self._desugar_enum(name_tok.value, members, start, name_tok)

    def _parse_enum_members(self) -> list:
        """解析枚举体：返回 [(种类, 名字 token, 载荷), …]。

        种类 = "value"（`成员 = 值`）/ "unit"（裸成员，旧枚举自动编号）/
               "variant"（`成员(字段, …)`，M368 带载荷变体）。
        """
        if not self._at("NEWLINE"):
            self._err(ParseBlockError,
                      "「枚举」后面必须换行，然后缩进写成员",
                      hint=_ENUM_HINT)
        self._next()                               # NEWLINE
        if not self._at("INDENT"):
            self._err(ParseBlockError,
                      "「枚举」需要一个代码块：换行缩进，写「成员 = 值」",
                      hint=_ENUM_HINT)
        self._next()                               # INDENT
        entries: list = []
        while not self._at("DEDENT") and not self._at("EOF"):
            if self._at("NEWLINE"):
                self._next()
                continue
            mtok = self._expect_name("成员名")
            if self._at_op("="):
                self._next()
                entries.append(("value", mtok, self._parse_expr()))
            elif self._at_op("("):
                self._next()                       # (
                fields: list = []
                seen: set = set()
                if not self._at_op(")"):
                    while True:
                        ftok = self._expect_name("字段名")
                        fname = ftok.value
                        if fname in seen:
                            self._err(ParseUnexpectedError,
                                      f"变体「{mtok.value}」里字段「{fname}」写了两次",
                                      hint="同一个变体里每个字段只能声明一次",
                                      tok=ftok)
                        if self._at_op(":"):
                            self._err(ParseUnexpectedError,
                                      "枚举成员字段只写字段名，不写类型标注",
                                      hint="例如：数字(值)",
                                      tok=self._peek())
                        seen.add(fname)
                        fields.append(fname)
                        if self._at_op(","):
                            self._next()
                            if self._at_op(")"):
                                break
                            continue
                        break
                self._expect_op(")")
                entries.append(("variant", mtok, fields))
            else:
                entries.append(("unit", mtok, None))
            if self._at("NEWLINE"):
                self._next()
        if self._at("DEDENT"):
            self._next()
        return entries

    def _desugar_enum_variants(self, name: str, entries: list,
                               start, name_tok) -> list:
        """M368 带载荷枚举脱糖（解析期）：`<名字> = $造枚举("<名字>", [[变体, [字段…]], …])`。"""
        pos = {"line": start.line, "col": start.col}
        seen_vars: set = set()
        variants: list = []
        for kind, mtok, payload in entries:
            if kind == "value":
                self._err(ParseUnexpectedError,
                          "带字段的枚举里成员只写「名字」或「名字(字段…)」，不写「= 值」",
                          hint="例如：\n枚举 表达式：\n    数字(值)\n    空",
                          tok=mtok)
            vname = mtok.value
            if vname in seen_vars:
                self._err(ParseUnexpectedError,
                          f"「{name}」里变体「{vname}」写重了",
                          hint="同一个枚举里每个变体只能声明一次",
                          tok=mtok)
            seen_vars.add(vname)
            flist = payload if kind == "variant" else []
            variants.append(A.List(elements=[
                A.Str(value=vname, **pos),
                A.List(elements=[A.Str(value=f, **pos) for f in flist],
                       **pos),
            ], **pos))
        call = A.Call(
            func=A.Name(id="$造枚举", **pos),
            args=[A.Str(value=name, **pos),
                  A.List(elements=variants, **pos)],
            keywords=[], **pos)
        return [A.Assign(target=A.Name(id=name, **pos), op="=",
                         value=call, decl=True, **pos)]

    def _desugar_enum(self, cls_name: str, members: list, start, name_tok) -> list:
        pos = {"line": start.line, "col": start.col}
        mpos = {"line": name_tok.line, "col": name_tok.col}
        self_name = A.Name(id="自身", **mpos)

        def _field(name: str) -> A.Attr:
            return A.Attr(obj=self_name, attr=name, **mpos)

        init_fn = A.FuncDef(
            name="初始化",
            params=["自身", "名字", "值"],
            body=[
                A.Assign(target=_field("名字"), op="=",
                         value=A.Name(id="名字", **mpos), **mpos),
                A.Assign(target=_field("值"), op="=",
                         value=A.Name(id="值", **mpos), **mpos),
            ],
            **mpos)
        repr_fn = A.FuncDef(
            name="文本",
            params=["自身"],
            body=[A.Return(
                value=A.BinOp(left=A.Str(value=cls_name + ".", **mpos),
                              op="+", right=_field("名字"), **mpos),
                **mpos)],
            **mpos)
        out: list[A.Node] = [A.ClassDef(
            name=cls_name, base=None, body=[init_fn, repr_fn], **pos)]

        refs = []
        for mtok, value in members:
            kpos = {"line": mtok.line, "col": mtok.col}
            attr = A.Attr(obj=A.Name(id=cls_name, **pos), attr=mtok.value,
                          **kpos)
            out.append(A.Assign(
                target=attr, op="=",
                value=A.Call(func=A.Name(id=cls_name, **pos),
                             args=[A.Str(value=mtok.value, **kpos), value],
                             **kpos),
                **kpos))
            refs.append(A.Attr(obj=A.Name(id=cls_name, **pos),
                               attr=mtok.value, **kpos))
        out.append(A.Assign(
            target=A.Attr(obj=A.Name(id=cls_name, **pos), attr="全部", **pos),
            op="=", value=A.List(elements=refs, **pos), **pos))
        return out


    # -- 块 ----------------------------------------------------------------

    def _expect_colon(self, kw: str):
        if self._at_op(":"):
            self._next()
            return
        # 典型：`当 真 且 假：` —— 报「少个冒号」还指在「且」上，用户看不出所以然
        self._err(ParseMissingColonError,
                  f"「{kw}」后面要跟冒号「：」，然后换行缩进写代码块",
                  hint=self._逻辑提示())

    def _parse_block(self) -> list[A.Node]:
        if not self._at("NEWLINE"):
            self._err(ParseBlockError,
                      "冒号后面必须换行，然后缩进写代码块",
                      hint="例如：\n如果 真：\n    打印(1)")
        self._next()  # NEWLINE
        if self._at("INDENT"):
            self._next()
            stmts = self._parse_statements(until=("DEDENT",))
            if self._at("DEDENT"):
                self._next()
            return stmts
        # 无缩进块
        if self._at_op(":"):
            self._next()
            return [A.Pass(line=self._peek().line, col=self._peek().col)]
        self._err(ParseBlockError,
                  "这个语句需要一个代码块：换行后缩进，或写一个冒号表示空块",
                  hint="例如：\n如果 真：\n    打印(1)")

    # 尝试 / 捕获 / 最终
    def _parse_try(self) -> A.Node:
        start = self._next()  # 尝试
        self._expect_colon("尝试")
        body = self._parse_block()

        handlers: list[A.ExceptHandler] = []
        finalbody = None
        while self._at_kw("捕获"):
            h_tok = self._next()  # 捕获
            htype = None
            hname = None
            # 捕获 类型错误 为 e: / 捕获 为 e: / 捕获:
            if self._peek().type == "NAME":
                htype = self._parse_expr()
                if self._at_kw("为"):
                    self._next()
                    n = self._expect_name("异常变量的名字")
                    hname = n.value
            elif self._at_kw("为"):
                self._next()
                n = self._expect_name("异常变量的名字")
                hname = n.value
            self._expect_colon("捕获")
            hbody = self._parse_block()
            handlers.append(A.ExceptHandler(
                type=htype, name=hname, body=hbody,
                line=h_tok.line, col=h_tok.col))

        if self._at_kw("最终"):
            f_tok = self._next()
            self._expect_colon("最终")
            finalbody = self._parse_block()

        if not handlers and finalbody is None:
            self._err(ParseUnexpectedError,
                      "「尝试」后面至少要有一个「捕获」或一个「最终」",
                      tok=start,
                      hint="写法是：\n尝试：\n    …\n捕获 异常 为 e：\n    …")
        return A.Try(body=body, handlers=handlers, finalbody=finalbody,
                     line=start.line, col=start.col)

    # 抛出
    def _binop_of(self, t: Token) -> Optional[str]:
        """把 token 识别成二元运算符名；不是运算符返回 None。

        运算符有两类写法（M23.2 起）：
        - 符号：``+ - * / // % ** == != < > <= >=``（token 类型 OP）
        - 关键字：``与 或 在 不在 是 不是``（token 类型 KEYWORD）

        统一成同一个字符串，让优先级表 ``_BIN_PREC`` 一处生效。
        注意「与/或」不在这里返回——它们由 _parse_expr 里更靠前的分支
        单独处理（要合并同优先级链，形态与 BinOp 不同）。
        """
        if t.type == "OP" and t.value in _BIN_PREC:
            return t.value
        if t.type == "KEYWORD" and t.value in _KEYWORD_CMP_OPS:
            return t.value
        return None

    # -- 表达式：优先级爬升 --------------------------------------------------

    def _parse_expr(self, min_prec: int = 0,
                    allow_ternary: bool = True) -> A.Node:
        # 「非」是**前缀**运算符，但优先级不是「最紧」，而是比比较运算松、
        # 比「与/或」紧 —— 与 Python 的 ``not`` 一致（M23 修正）。
        #
        # 为什么必须这样：`非 年龄 >= 18` 若按「非最紧」解析会变成
        # `(非 年龄) >= 18`，结果是「假 >= 18」恒为假，**静默给出错误答案**
        # （官方教程 docs/tutorial/03 就踩过这个坑，「未成年人」分支永不触发）。
        # 按 Python 语义解析成 `非 (年龄 >= 18)`，才符合所有人的阅读直觉。
        t0 = self._peek()
        if t0.type == "KEYWORD" and t0.value == "非":
            self._next()
            operand = self._parse_expr(_NOT_PREC)
            left: A.Node = A.UnaryOp(op="非", operand=operand,
                                     line=t0.line, col=t0.col)
        else:
            left = self._parse_unary()
        while True:
            t = self._peek()
            if t.type == "KEYWORD" and t.value in ("与", "或"):
                prec = _BIN_PREC[t.value]
                if prec < min_prec:
                    break
                op = t.value
                self._next()
                # 合并同优先级链：a 与 b 与 c
                right = self._parse_expr(prec + 1)
                if isinstance(left, A.BoolOp) and left.op == op:
                    left.values.append(right)
                else:
                    left = A.BoolOp(op=op, values=[left, right],
                                    line=t.line, col=t.col)
                continue
            op = self._binop_of(t)
            if op is not None:
                prec = _BIN_PREC[op]
                if prec < min_prec:
                    break
                self._next()
                if op == "**":
                    # 右结合
                    right = self._parse_expr(prec)
                else:
                    right = self._parse_expr(prec + 1)
                if op in _ALL_CMP_OPS:
                    # 链式比较：1 < x < 5，收集连续的比较运算，中间表达式只求值一次
                    ops = [op]
                    comparators = [right]
                    while True:
                        nxt = self._peek()
                        nxt_op = self._binop_of(nxt)
                        if nxt_op is None or nxt_op not in _ALL_CMP_OPS:
                            break
                        prec2 = _BIN_PREC[nxt_op]
                        if prec2 < min_prec:
                            break
                        self._next()
                        comparators.append(self._parse_expr(prec2 + 1))
                        ops.append(nxt_op)
                    left = A.Compare(left=left, ops=ops,
                                     comparators=comparators,
                                     line=t.line, col=t.col)
                else:
                    left = A.BinOp(left=left, op=op, right=right,
                                   line=t.line, col=t.col)
                continue
            break
        # M36 条件表达式 `甲 如果 条件 否则 乙`：优先级比「与/或」低（与 Python 的
        # conditional_expression 同级），所以只在本层最外面（min_prec == 0）识别。
        #
        # `allow_ternary=False` 专给**推导式的可迭代对象**用：
        # `[x 遍历 x 在 y 如果 条件]` 里的「如果」是**过滤子句**，
        # 迭代对象不能把它吃掉（Python 的 comp_for 也只允许到 or_test 层级，
        # 同一个道理——这是我实现时撞上来的坑）。
        if allow_ternary and min_prec == 0 and self._at_kw("如果"):
            return self._desugar_ternary(left)
        return left

    def _desugar_ternary(self, then_expr: A.Node) -> A.Node:
        """`甲 如果 条件 否则 乙` —— **解析期脱糖**（M36），不新增 AST 节点。

        脱糖成「匿名函数立即调用」：

            甲 如果 条件 否则 乙
            ⇓
            (函数()：
                如果 条件：
                    返回 甲
                返回 乙
            )()

        为什么不做成新的表达式节点：那要在三个执行器 + 两个宿主各写一遍求值
        逻辑（还可能碰字节码格式）。脱糖之后走的是**既有**的函数调用与 if
        语义，三执行器与两宿主零改动、行为必然一致——本项目第六次用这个手法
        （前五次：`超()`、集合字面量、`用 … 为`、模式匹配、枚举）。

        语义要点：

        - **只求值一次**：`甲`/`乙` 只有被选中的那个会求值（`返回` 之后的语句
          不执行），与 Python 一致；把待选值塞进临时变量那种写法反而会两个都算。
        - **右结合**：`a 如果 c1 否则 b 如果 c2 否则 d` 解析成
          `a 如果 c1 否则 (b 如果 c2 否则 d)`——「否则」后面仍按完整表达式解析。
        - **条件位置**用完整的表达式层级，所以 `甲 如果 非 x 否则 乙`、
          `甲 如果 x 在 列表 否则 乙` 都成立。
        """
        kw = self._next()                     # 消费「如果」
        cond = self._parse_expr()
        if not self._at_kw("否则"):
            self._err(ParseUnexpectedError,
                      "条件表达式少了「否则」",
                      tok=self._peek(),
                      hint="写法是「甲 如果 条件 否则 乙」——"
                           "例如：令 等级 = \"成年\" 如果 年龄 >= 18 否则 \"未成年\"")
        self._next()                          # 消费「否则」
        other = self._parse_expr()            # 右结合：这里还会再嵌套
        line, col = kw.line, kw.col
        body = [A.If(
            branches=[(cond, [A.Return(value=then_expr, line=then_expr.line,
                                       col=then_expr.col)])],
            orelse=[A.Return(value=other, line=other.line, col=other.col)],
            line=line, col=col)]
        lam = A.Lambda(params=[], body=body, defaults=[], annotations=[],
                       param_kind=[], line=line, col=col)
        return A.Call(func=lam, args=[], keywords=[], line=line, col=col)

    def _parse_unary(self) -> A.Node:
        t = self._peek()
        if t.type == "OP" and t.value == "-":
            self._next()
            operand = self._parse_unary()
            return A.UnaryOp(op="-", operand=operand, line=t.line, col=t.col)
        if t.type == "KEYWORD" and t.value == "非":
            # 走到这里说明「非」出现在不该出现的位置（正常路径由
            # _parse_expr 的前缀分支处理）。保留兜底以免直接崩。
            self._next()
            operand = self._parse_expr(_NOT_PREC)
            return A.UnaryOp(op="非", operand=operand, line=t.line, col=t.col)
        return self._parse_postfix()

    def _parse_postfix(self) -> A.Node:
        node = self._parse_atom()
        while True:
            t = self._peek()
            if t.type == "OP" and t.value == "(":
                self._next()
                args: list[A.Node] = []
                keywords: list[tuple[str, A.Node]] = []
                if not self._at_op(")"):
                    while True:
                        # 关键字参数：名字 = 值。调用内部没有赋值语义，
                        # 所以「f(a = 1)」里的 a = 1 一律按名字参数处理
                        if (self._peek().type == "NAME"
                                and self._peek(1).type == "OP"
                                and self._peek(1).value == "="):
                            kw_tok = self._next()
                            self._next()  # 消费 =
                            keywords.append((kw_tok.value,
                                             self._parse_expr()))
                        else:
                            args.append(self._parse_expr())
                        if self._at_op(","):
                            self._next()
                            if self._at_op(")"):  # 尾随逗号
                                break
                            continue
                        break
                self._expect_op(")")
                node = A.Call(func=node, args=args, keywords=keywords,
                              line=t.line, col=t.col)
            elif t.type == "OP" and t.value == ".":
                self._next()
                attr_tok = self._expect_attr_name()
                # M246：`attr` 自己也要位置 —— 不然「查找引用」给不出
                # `工具.加倍(3)` 里 `加倍` 在哪儿（它以前只是 attr 字段里的字符串）。
                node = A.Attr(obj=node, attr=attr_tok.value,
                              line=t.line, col=t.col,
                              attr_line=attr_tok.line, attr_col=attr_tok.col)
            elif t.type == "OP" and t.value == "[":
                self._next()
                # M18.1 切片：看是否含冒号（列表[1:3] / [::-1] / [:] / [::2]）
                if self._looks_like_slice():
                    node = self._parse_slice(node, t)
                else:
                    index = self._parse_expr()
                    self._expect_op("]")
                    node = A.Subscript(obj=node, index=index,
                                       line=t.line, col=t.col)
            else:
                break
        return node

    def _looks_like_slice(self) -> bool:
        """向前看：当前下标位置是否是一个切片（含冒号）。

        判断依据：在匹配的 `]` 之前出现一个 `:`（且不在字符串/嵌套括号里）。
        普通下标也可能含冒号吗？字典值/表达式里没有 `:` 运算符，所以
        下标表达式里出现 `:` 只能是切片。
        """
        depth = 0
        i = 0
        while True:
            t = self._peek(i)
            if t.type == "EOF":
                return False
            if t.type == "OP":
                if t.value in ("[", "(", "{"):
                    depth += 1
                elif t.value in ("]", ")", "}"):
                    if t.value == "]" and depth == 0:
                        return False  # 到 ] 了还没见到冒号 → 普通下标
                    depth -= 1
                elif t.value == ":" and depth == 0:
                    return True
            i += 1

    def _parse_slice(self, node: A.Node, open_tok) -> A.Node:
        """解析 `[起:止:步长]`，各分量可省略，产出一个 A.Slice 节点。"""
        start: Optional[A.Node] = None
        stop: Optional[A.Node] = None
        step: Optional[A.Node] = None

        # 第一个分量（可能为空，即 [:...]）
        if not self._at_op(":"):
            start = self._parse_expr()

        if self._at_op(":"):
            self._next()  # 消费第一个 :
            # 第二个分量（可能为空，即 [a:...] 或 [a::step]）
            if not self._at_op(":") and not self._at_op("]"):
                stop = self._parse_expr()
            if self._at_op(":"):
                self._next()  # 消费第二个 :
                if not self._at_op("]"):
                    step = self._parse_expr()

        self._expect_op("]")
        return A.Subscript(obj=node, index=A.Slice(
            start=start, stop=stop, step=step,
            line=open_tok.line, col=open_tok.col),
            line=open_tok.line, col=open_tok.col)

    def _parse_set_literal(self, first: A.Node, open_tok) -> A.Node:
        """解析集合字面量 `{a, b, c}`（M24.1）。

        调用前已消费第一个元素（``first``），且已确认它后面不是「:」。

        **实现方式是解析期脱糖**成 `集合([元素…])`（与 M23 的 `超()` 同一手法）：
        这样树遍历 / Python VM / C VM 都走同一条既有指令路径，三执行器行为
        必然一致，也不需要新增字节码或改 C。集合推导式 `{x 遍历 x 在 it}`
        同样脱糖成 `集合([x 遍历 x 在 it])`。

        注意 `{}` 仍是空字典（与 Python 一致），空集合写 `集合()`。
        """
        line, col = open_tok.line, open_tok.col

        def wrap(inner: A.Node) -> A.Node:
            return A.Call(func=A.Name(id="集合", line=line, col=col),
                          args=[inner], keywords=[], line=line, col=col)

        if self._at_kw("遍历"):
            comp = self._parse_comp_tail(
                kind="list", elt=first, key=None, value=None,
                line=line, col=col)
            self._expect_op("}")
            return wrap(comp)

        elements = [first]
        while self._at_op(","):
            self._next()
            if self._at_op("}"):        # 尾随逗号
                break
            elements.append(self._parse_expr())
        self._expect_op("}")
        return wrap(A.List(elements=elements, line=line, col=col))

    def _parse_lambda(self) -> A.Node:
        """匿名函数：单表达式 `函数(x)：x * 2`，或 M319 多语句块。

        `函数(参数)：` 后换行缩进 = 代码块（与具名函数同一套缩进 / `返回` 规则）；
        冒号后同一行写表达式 = 原来的单表达式形式（完全兼容）。参数部分与具名
        函数完全一致（默认值、类型标注都支持）。
        """
        start = self._next()                    # 消费「函数」
        params, defaults, annotations, kinds = self._parse_params()
        self._expect_colon("函数")
        if self._at("NEWLINE") or self._at("EOF") or self._at("DEDENT"):
            if not self._at("NEWLINE"):
                self._err(ParseBlockError,
                          "匿名函数的代码块要换行缩进写",
                          hint=_LAMBDA_BLOCK_HINT, tok=start)
            self._next()  # NEWLINE
            if not self._at("INDENT"):
                if self._at_op(":"):
                    t = self._next()
                    self._err(ParseBlockError,
                              "匿名函数的代码块不能是空的",
                              hint=_LAMBDA_EMPTY_HINT, tok=t)
                self._err(ParseBlockError,
                          "匿名函数的代码块要换行缩进写",
                          hint=_LAMBDA_BLOCK_HINT)
            self._next()  # INDENT
            body = self._parse_statements(until=("DEDENT",))
            if self._at("DEDENT"):
                self._next()
            if not body or all(isinstance(st, A.Pass) for st in body):
                node = body[0] if body else start
                self._err_at(ParseBlockError,
                             "匿名函数的代码块不能是空的",
                             node, hint=_LAMBDA_EMPTY_HINT)
            return A.Lambda(
                params=params, body=body,
                defaults=defaults, annotations=annotations, param_kind=kinds,
                line=start.line, col=start.col)
        if self._at("KEYWORD") and self._peek().value in _LAMBDA_STMT_KW:
            kw = str(self._peek().value)
            self._err(ParseUnexpectedError,
                      f"匿名函数冒号后不能直接写语句「{kw}」",
                      hint=_LAMBDA_INLINE_HINT)
        body_expr = self._parse_expr()
        return A.Lambda(
            params=params,
            body=[A.Return(value=body_expr, line=body_expr.line,
                           col=body_expr.col)],
            defaults=defaults, annotations=annotations, param_kind=kinds,
            line=start.line, col=start.col)

    def _parse_atom(self) -> A.Node:
        t = self._peek()
        if t.type == "NUMBER":
            self._next()
            return A.Num(value=t.value, line=t.line, col=t.col)
        if t.type == "STRING":
            self._next()
            return A.Str(value=t.value, line=t.line, col=t.col)
        if t.type == "FSTRING":
            self._next()
            return self._parse_fstring(t)
        if t.type == "KEYWORD":
            if t.value == "真":
                self._next()
                return A.Num(value=True, line=t.line, col=t.col)
            if t.value == "假":
                self._next()
                return A.Num(value=False, line=t.line, col=t.col)
            if t.value == "空":
                self._next()
                return A.Name(id="空", line=t.line, col=t.col)
            if t.value == "新建":
                # 新建 类(...) 是语法糖：等价于 类(...)，实例化靠类可调用
                self._next()
                name_tok = self._expect_name("类名")
                return A.Name(id=name_tok.value, line=t.line, col=t.col)
            if t.value == "函数":
                # 匿名函数表达式（M24.4）：函数(x)：x * 2
                return self._parse_lambda()
            self._err(ParseUnexpectedError,
                      f"表达式里不能直接用关键字「{_tok_text(t)}」", tok=t)
        if t.type == "NAME":
            self._next()
            # 容错解析（M7.5）：值关键字（True/False/None）、内建函数、lambda 等
            self._check_en_word(t, mode="atom")
            return A.Name(id=t.value, line=t.line, col=t.col)
        if t.type == "OP" and t.value == "[":
            self._next()
            # 空列表 []
            if self._at_op("]"):
                self._next()
                return A.List(elements=[], line=t.line, col=t.col)
            first = self._parse_expr()
            # 推导式：[elt 遍历 x 在 it 如果 cond]
            if self._at_kw("遍历"):
                comp = self._parse_comp_tail(
                    kind="list", elt=first, line=t.line, col=t.col)
                self._expect_op("]")
                return comp
            elements = [first]
            while self._at_op(","):
                self._next()
                if self._at_op("]"):  # 尾随逗号 [1, 2,]
                    break
                elements.append(self._parse_expr())
            self._expect_op("]")
            return A.List(elements=elements, line=t.line, col=t.col)
        if t.type == "OP" and t.value == "{":
            self._next()
            # 空字典 {}
            if self._at_op("}"):
                self._next()
                return A.Dict(keys=[], values=[], line=t.line, col=t.col)
            k = self._parse_expr()
            if not self._at_op(":"):
                # 集合字面量（M24.1）：第一个元素后面不是「:」就是集合，
                # 例如 {1, 2, 3}。`{}` 仍按空字典处理（与 Python 一致）。
                return self._parse_set_literal(k, t)
            self._expect_op(":")
            v = self._parse_expr()
            # 字典推导式：{k: v 遍历 x 在 it 如果 cond}
            if self._at_kw("遍历"):
                comp = self._parse_comp_tail(
                    kind="dict", elt=None, key=k, value=v,
                    line=t.line, col=t.col)
                self._expect_op("}")
                return comp
            keys = [k]
            values = [v]
            while self._at_op(","):
                self._next()
                if self._at_op("}"):  # 尾随逗号
                    break
                kk = self._parse_expr()
                self._expect_op(":")
                vv = self._parse_expr()
                keys.append(kk)
                values.append(vv)
            self._expect_op("}")
            return A.Dict(keys=keys, values=values, line=t.line, col=t.col)
        if t.type == "OP" and t.value == "(":
            self._next()
            inner = self._parse_expr()
            self._expect_op(")")
            return inner
        self._err(ParseUnexpectedError,
                  f"这里需要一个值，但看到了{self._describe(t)}", tok=t)


def parse(tokens: list[Token], source_lines: list[str],
          filename: str = "<输入>", *, source: "str | None" = None
          ) -> A.Program:
    """语法分析：tokens → AST。

    `JISHI_FRONTEND=rust` 时走 **Rust 解析器**（R 线 · R3，见 `docs/前端契约.md`），
    否则走本文件的 Python 实现。两边由
    `python tools/conformance.py compare --from <目录> --stage ast` 钉住
    **逐字节一致**。

    ⚠️ **`source` 是把原文交给 Rust 前端的正路**（内部调用点都传它）。
    为什么要这么绕：Rust 侧只吃**源码文本**（AST 只由文本决定），而 Python 这个
    入口给的是 `tokens` + `source_lines` —— 后者是**有损**的载体：`split_lines`
    （增量分词那条路）会去掉末尾空行，反拼出来的文本比原文短，于是 **EOF 行号
    偏移、报错行号少一行**。不传 `source` 时按 `"\\n".join(source_lines)` 反拼，
    并用 `_check_rebuild_lossless` **当场核对**有没有丢内容 —— 丢了就报错，不猜。
    """
    if frontend() == "rust":
        程序 = _rust_parse(source_lines, filename, source=source, tokens=tokens)
        # **M231**：把源码行挂到 AST 上 —— 解释器的「块越界预检」要画
        # 「第几行 + `^`」（与字节码宿主的报错同形），而 `run(program)` 拿不到
        # 行。挂在这里，所有调用点**零改动**。
        程序._source_lines = list(source_lines)
        return 程序
    program = Parser(tokens, source_lines, filename).parse()
    # 类方法里的 `超()` 已在 _parse_classdef 里脱糖；剩下还叫 `超` 的
    # 就是写在类外用错了，给一句能照着改的提示（M23.4）。
    _check_no_stray_super(program, filename, source_lines)
    program._source_lines = list(source_lines)      # 同上（M231）
    return program


def parse_expression(text: str, filename: str = "<调试>") -> A.Node:
    """把一段文本解析成**单个表达式**的 AST 节点（M37，调试器「查看」用）。

    与 `parse()` 的分工：`parse()` 要一整段合法程序；调试器里写的是
    「查看 单价 * 数量」这种**随手一写**的片段，不该要求它是个程序，
    所以单独给一个入口，而不是让调用方去碰 `Parser._parse_expr()` 这类内部方法
    （那种「调试器直接伸手进解析器私有方法」的写法，改解析器时就容易漏掉它）。

    多余的内容（`查看 x y`）**明确报错**：静默只看前半截会让人以为整句都算过了。
    """
    source = text.replace("\r\n", "\n").replace("\r", "\n")
    if frontend() == "rust":
        return _rust_parse_expression(source, filename)
    tokens = tokenize(source, filename)
    p = Parser(tokens, source.split("\n"), filename)
    node = p._parse_expr()
    # 词法器会在末尾补一个 NEWLINE（行结束）再补 EOF，所以先吃掉那个 NEWLINE。
    # （M37 实测：漏了这一步，`查看 单价 * 数量` 会报「只能写一个表达式」——
    #  明明写的就是一个表达式，用户只会觉得调试器坏了。）
    if p._peek().type == "NEWLINE":
        p._next()
    if p._peek().type != "EOF":
        p._err(ParseUnexpectedError,
               "「查看」后面只能写一个表达式",
               hint="例如：查看 单价 * 数量 —— 想看多句话请改脚本后重新跑一次")
    return node


# ---------------------------------------------------------------------------
# Rust 前端（R 线 · R3）
# ---------------------------------------------------------------------------

def _make_parse_error(exc, lines: "list[str]", filename: str):
    """把扩展的 `ParseError` 还原成对应的 `JishiError` 子类。

    **薄壳**：真正干活的是 `errors.from_extension` —— 那里是「扩展事实 →
    JishiError」的**唯一出口**（词法那条路也走它）。R4 之前这里是各写一份，
    结果词法那份漏了「修正」，而恰好没有词法错误带 `fix`，一直测不出来。
    """
    return errors.from_extension(exc, filename=filename, lines=list(lines),
                                 default_cls=errors.ParseError)


def parse_source(source: str, filename: str = "<输入>") -> A.Program:
    """源码文本 → AST（**推荐入口**，R3 起新增）。

    为什么要有它，而不是让大家都写 `parse(tokenize(x), x.split("\\n"), f)`：

    * **少一次分词**：Rust 侧的 `parse` 本来就吃文本、自己分词。调用方先
      `tokenize` 再把 tokens 递进来，同一次分词就要跑两遍 —— 而这条路正是
      编译期（CLI / 检查 / LSP / 格式化）的主路，白跑一遍不划算。
    * **没有「行切分口径」这个坑**：`parse()` 要 `source_lines`，而它是个
      **有损**载体（`incremental.split_lines` 会去掉末尾空行）—— 反拼不回原文，
      报错行号会整体偏一位。这个入口内部自己切，口径只有一份。
    """
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if frontend() == "rust":
        程序 = _rust_parse_source(source, lines, filename)
        # **M231**：把源码行挂到 AST 上 —— 解释器的「块越界预检」要画
        # 「第几行 + 下划线」（与字节码宿主的报错同形）。挂在这里，调用点零改动。
        # ⚠️ **两个前端都要挂**：只在 `parse()` 里挂的话，Rust 前端下
        #    `parse_source` 这条主路就没有行，报错渲染会缺源码行与下划线
        #    —— 而判据比的是「两前端 × 三执行器逐字节相同」，一缺就红。
        程序._source_lines = list(lines)
        return 程序
    程序 = parse(tokenize(source, filename), lines, filename)
    if not hasattr(程序, "_source_lines"):
        程序._source_lines = list(lines)
    return 程序


def _rebuild_lines(text: str) -> list[str]:
    """与 `Tokenizer` 一致的行切分（**归一化换行 + 剥开头 BOM + 去掉末尾空行**）
    —— 用来数「原文有几行」。

    ⚠️ 这三步必须与 `Tokenizer.__init__` **逐条对应**，少一步就会误判：
    只做 `split` 的话，`"\\ufeff"` 这种「只有 BOM」的输入会被算成 1 行，
    而词法器剥掉 BOM 后是 0 行 —— 守卫就会对着**合法**输入喊「你丢了内容」。
    误报比不报更糟：它会让走对路的人被拦住，然后大家把守卫关掉。
    """
    src = text.replace("\r\n", "\n").replace("\r", "\n")
    if src.startswith("\ufeff"):
        src = src[1:]
    lines = src.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _check_rebuild_lossless(tokens, text: str, filename: str) -> None:
    """反拼出来的文本必须与「产出 `tokens` 的那份文本」**一样长**，否则报错。

    判据是**精确**的，不是猜的：词法器给 EOF 记的行号恒等于
    `len(原文的行列表)`（末尾空行去掉，见 `Tokenizer.__init__`）——
    而 `_rebuild_lines` 算的是反拼文本的行数。两者不等，就说明**丢了内容**
    （`incremental.split_lines` 会去掉末尾空行，正是这种情形），
    此时 Rust 侧算出来的 EOF 行号与报错行号会**少掉丢掉的那几行**。

    为什么宁可当场炸：R3 实测过，这种偏移不会报错，只会让**编辑器里的红线
    画错一行** —— 「悄悄给错值」比「跑不起来」难查得多（M56 的规矩）。
    """
    eof = tokens[-1] if tokens else None
    if eof is None or getattr(eof, "type", None) != "EOF":
        return
    want = getattr(eof, "line", None)
    got = len(_rebuild_lines(text))
    if want is not None and want != got:
        raise RuntimeError(
            f"Rust 前端的 `parse()` 只能拿到「反拼 / 传入」出来的源码，"
            f"但它与产出 tokens 的那份原文**行数不一致**"
            f"（原文 {want} 行、这份 {got} 行，{'少' if got < want else '多'}了）"
            f"—— 行号会在报错时整体偏移。请把原文用 `source=` 一起传进来"
            f"（{filename}）。")


def _rust_parse_source(source: str, lines: list[str], filename: str
                       ) -> A.Program:
    """`parse_source` 的 Rust 分支：把原文交给扩展即可（行只在报错时用）。"""
    from . import tokenizer as _T
    mod = _T._core()
    try:
        return mod.parse(source, filename)
    except mod.ParseError as exc:
        raise _make_parse_error(exc, lines, filename)


def _rust_parse(source_lines, filename: str, *, source=None, tokens=None
                ) -> A.Program:
    from . import tokenizer as _T
    mod = _T._core()
    text = "\n".join(source_lines) if source is None else source
    _check_rebuild_lossless(tokens, text, filename)
    try:
        # ⚠️ 报错上下文用**调用方给的那份 `source_lines`**（与 Python 实现一致）：
        # 用别的口径会让两个前端在 `source_line` 上产生差异。
        return mod.parse(text, filename)
    except mod.ParseError as exc:
        raise _make_parse_error(exc, list(source_lines), filename)


def _rust_parse_expression(source: str, filename: str) -> A.Node:
    from . import tokenizer as _T
    mod = _T._core()
    # ⚠️ `parse_expression` 不含换行归一化，得在对齐的文本上与 Python 一致：
    # Python 那边先做 `\r\n`/`\r` → `\n`，这里照做。
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    try:
        return mod.parse_expression(text, filename)
    except mod.ParseError as exc:
        raise _make_parse_error(exc, text.split("\n"), filename)
