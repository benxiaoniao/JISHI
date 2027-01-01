# -*- coding: utf-8 -*-
"""基石运行时语义 —— **单一事实来源**。

三个执行器共用这里的实现，保证语义严格一致：

- ``interpreter.py``  树遍历解释器（M0，阶段一参考实现）
- ``vm.py``           Python 字节码虚拟机（M4a，调试基线）
- （C VM 的宿主回调桥接 `cvm_bind.py` 已在 M287 随 C VM 一起删除）

凡是「语义」都放这里：对象方法表、内建函数、属性/下标/调用/导入、
错误翻译。执行器只负责「怎么走」，不负责「走出来是什么」。
"""

from __future__ import annotations

import decimal
import functools
import importlib
import sys
from typing import Any, Optional

from .errors import (
    EXCEPTION_TYPES,
    INPUT_ENCODING_HINT,
    INPUT_ENCODING_MESSAGE,
    JishiError,
    RunAssertionError,
    RunCustomError,
    RunError,
    RunFileError,
    RunIndexError,
    RunInputEncodingError,
    RunKeyError,
    RunNotCallableError,
    RunTypeError,
    RunValueError,
    RunZeroDivisionError,
    SemanticFuncError,
    SemanticNameError,
    translate_python_exception,
)

# 从 Python 代码抄过来时容易直接写英文常量，给出中文写法的提示
PY_NAME_HINT = {
    "True": "基石里布尔值写「真」，不是 Python 的 True",
    "False": "基石里布尔值写「假」，不是 Python 的 False",
    "None": "基石里空值写「空」，不是 Python 的 None",
    "null": "基石里空值写「空」，不是 null",
}


def unbound_local_error(name: str, *, line=None, col=None,
                        filename="<输入>", hint: Optional[str] = None):
    """「局部变量还没赋过值就被读」的报错（M40）——**三个执行器共用的单一来源**。

    这条消息不能各写各的：对拍测试比的是 `(输出, 报错全文)` 整对，文案差一个字
    就判成「执行器不一致」。所以树遍历（`interpreter._lookup`）、字节码 VM
    （`vm._unbound`）也调这里 —— 只有一处口径，才不会一边报一边不报。

    `hint` 由调用方给「外层确实有同名变量」时的更具体说法（编译器把它按槽位存进
    `Code.local_hints`，树遍历侧则由 `_Unbound` 随身带着）；给不出就用通用说法。
    """
    return SemanticNameError(
        f"名字「{name}」在赋值之前被用到了", line=line, col=col,
        filename=filename,
        hint=hint or (f"「{name}」在这个函数里被赋过值，所以它是局部变量；"
                      "函数一进来它还没值。想读外层同名的那个，就换个名字。"))


#: 「外层也有同名变量」时的那句提示。**编译器与树遍历共用这一份文本**——
#: 两边各写一遍迟早会漂，而漂了就是「同一个错误在两个执行器里提示不同」。
UNBOUND_SHADOW_HINT = (
    "外层也有一个叫「{name}」的变量。在这个函数里给它赋过值，"
    "它就成了这个函数的局部变量，赋值之前不能读取")


# ---------------------------------------------------------------------------
# 基础对象
# ---------------------------------------------------------------------------

class Module:
    """标准库模块或 Python 模块在基石里的包装。"""

    __slots__ = ("name", "attrs")

    def __init__(self, name: str, attrs: dict[str, Any]):
        self.name = name
        self.attrs = attrs

    def __repr__(self):
        return f"<模块 {self.name}>"


class _Builtin:
    """基石内建函数（带中文名称与说明）。"""

    __slots__ = ("name", "fn", "doc", "_arity")

    def __init__(self, name, fn, doc=""):
        self.name = name
        self.fn = fn
        self.doc = doc
        self._arity = _fn_arity(fn)

    def check_arity(self, n: int) -> None:
        """参数个数不对就报中文错（M55）。

        ⚠️ 单独抽出来是因为**有两个入口**：`__call__`（直接调）与
        `call_value`（三个执行器都走它，那里会把 `_Builtin` 拆成裸函数、
        绕过 `__call__`）。检查只写一份，两处共用 —— 写在 `__call__` 里
        是抓不到后者的（M55 实测踩过：改了 `__call__` 却毫无效果）。
        """
        lo, hi = self._arity
        if n < lo or (hi is not None and n > hi):
            span = f"{lo} 个参数" if hi == lo else (
                f"{lo} 个参数以上" if hi is None else f"{lo} 到 {hi} 个参数")
            raise RunTypeError(f"「{self.name}」需要 {span}，但传了 {n} 个")

    def __call__(self, *args, **kwargs):
        # 参数个数不对就**在这里**报中文错（M55）。
        #
        # 以前是直接 `self.fn(*args)` —— 少给一个参数就漏出 Python 自己的
        # `TypeError: _b_len() missing 1 required positional argument: 'v'`：
        # 英文、带 Python 内部函数名，对用户和模型都是天书（违反设计核心二的
        # 「报错必须可操作」）。而且这是**所有 30 个内建**的共同毛病 ——
        # 在共用点统一收口，比每个内建自己写一遍可靠。
        #
        # M370：内建不支持命名参数（Rust 宿主一律明确拒绝）。以前这里把 kwargs
        # 直接转给 `_b_xxx`，漏出英文 `_b_range() got an unexpected keyword...`
        # 或误报成「传了 2 个」。
        if kwargs:
            raise RunTypeError(
                f"「{self.name}」暂不支持命名参数（{'、'.join(kwargs)}）—— 请改用位置参数")
        self.check_arity(len(args))
        return self.fn(*args)

    def __repr__(self):
        return f"<内建 {self.name}>"


def _fn_arity(fn) -> tuple:
    """从函数签名推出 `(最少参数, 最多参数或 None)`（M55）。

    `None` 表示「不限」——对应 `*参数` 这种变参内建（`范围` / `最大` / `打印`…）。
    取不到签名就返回 `(0, None)`（**宁可放过，不要误伤**）：内建表里还有
    `空` 这类不是函数的值，它们根本不会走到 `__call__`。
    """
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):      # pragma: no cover - 防御
        return (0, None)
    lo = hi = 0
    variadic = False
    for p in sig.parameters.values():
        if p.kind == p.VAR_POSITIONAL:
            variadic = True
            continue
        if p.kind == p.VAR_KEYWORD:
            continue
        hi += 1
        if p.default is p.empty:
            lo += 1
    return (lo, None if variadic else hi)


class ExcType:
    """基石异常类型（内建名字：`值错误`、`类型错误`…）。

    既可调用构造异常实例（`值错误("折扣不对")`），也可作为 `捕获` 的
    匹配条件（`捕获 值错误 为 e:`）。
    """

    __slots__ = ("name", "cls")

    def __init__(self, name: str, cls: type):
        self.name = name
        self.cls = cls

    def __call__(self, message: str = ""):
        return self.cls(message)

    def __repr__(self):
        return f"<异常类型 {self.name}>"


def type_name(v) -> str:
    """基石类型名（中文）。"""
    if v is None:
        return "空"
    if type(v) is bool:
        return "布尔"
    if isinstance(v, int):
        return "整数"
    if isinstance(v, float):
        return "小数"
    if isinstance(v, str):
        return "文本"
    if isinstance(v, JishiBytes):
        return "字节"
    if isinstance(v, list):
        return "列表"
    if isinstance(v, dict):
        return "字典"
    if isinstance(v, JishiSet):
        return "集合"
    if isinstance(v, JishiDecimal):
        return "精确小数"
    if isinstance(v, JishiFile):
        return "文件"
    if isinstance(v, Module):
        return "模块"
    if isinstance(v, _Builtin):
        return "内建函数"
    if isinstance(v, ExcType):
        return "异常类型"
    if isinstance(v, JishiClass):
        return f"类 {v.name}"
    if isinstance(v, JishiInstance):
        return f"{v.cls.name} 实例"
    if isinstance(v, JishiRecord):
        return v.cls.name
    if isinstance(v, JishiRecordClass):
        return "记录类型"
    if isinstance(v, JishiEnumClass):
        return f"枚举 {v.name}"
    if isinstance(v, JishiVariantCtor):
        return "变体构造器"
    if isinstance(v, JishiVariant):
        return f"{v.enum.name} 实例"
    if isinstance(v, JishiError):
        return "异常"
    # 标准库内部类型可以自带中文名（M33）：`表格._Table` 不然会漏成
    # 英文类名 `_Table`，与另外两个宿主（都显示「表格」）对不上
    alias = getattr(v, "_jishi_type_name", None)
    if isinstance(alias, str):
        return alias
    name = type(v).__name__
    # ⚠️ **三个执行器各有自己的「函数」包装类，这一行必须三个都列上。**
    # 漏一个的症状：`类型(某函数)` 打出**内部类名**（比如 `VmFunction`）——
    # 不报错、只是与另外四个执行器不一致。C VM 那条一直是漏的，
    # 直到 R6 主体做树遍历参考执行器、`23_函数与闭包.jsh` 第一次拿
    # `类型()` 去问一个函数，四执行器体检当场报红。
    # （这是「靠一份手写清单对齐」的典型风险；加新执行器时别忘了这里。）
    if name in ("UserFunction", "VmFunction"):
        return "函数"
    return name


def truthy(v) -> bool:
    if v is None:
        return False
    return bool(v)


# ---------------------------------------------------------------------------
# 集合（M24.1）
# ---------------------------------------------------------------------------

class JishiDecimal:
    """精确十进制小数（M26.3）：`精确("19.99")` 的返回值。

    存在的理由只有一个：二进制浮点表示不了 0.1，于是 `0.1 + 0.2 == 0.3`
    是假——金额、对账场景里这种「差一分钱」最让人头大。十进制的 0.1
    就是 0.1，能算准。

    实现借用 Python 的 `decimal`（默认 28 位有效数字），但**只**在用户
    显式写 `精确(…)` 时才启用：普通 `0.1` 仍是二进制浮点，与 Python
    一致。不偷偷改小数的语义——对教学语言来说「可预期」比「聪明」重要。
    """

    __slots__ = ("value",)

    def __init__(self, value: decimal.Decimal):
        self.value = value

    def __bool__(self):
        return bool(self.value)

    def __int__(self):
        return int(self.value)

    def __float__(self):
        return float(self.value)

    def __eq__(self, other):
        # 与普通数字比较时按「十进制写法」对齐，否则 `精确("0.3") == 0.3`
        # 会是假（0.3 的二进制真值并非 0.3）——那正是用户最想不通的地方。
        if isinstance(other, JishiDecimal):
            return self.value == other.value
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            try:
                return self.value == _to_decimal(other)
            except JishiError:
                return NotImplemented
        return NotImplemented

    #: 定义了 __eq__ 就没有默认 __hash__ 了（和集合元素不可哈希一致）
    __hash__ = None

    # 下面几个 Python 侧比较运算符，是给「基石自己的工具」用的：
    # 最大/最小/列表.排序 都走 Python 的 max/sorted，没有它们会直接 TypeError。
    # 基石语言里的比较仍走宿主 apply_compare（三个执行器同一套），不受影响。
    def _other(self, other):
        """把对面的数转成 Decimal；不是数字则返回 None。"""
        if isinstance(other, JishiDecimal):
            return other.value
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            try:
                return _to_decimal(other)
            except JishiError:
                return None
        return None

    def __lt__(self, other):
        o = self._other(other)
        return NotImplemented if o is None else self.value < o

    def __le__(self, other):
        o = self._other(other)
        return NotImplemented if o is None else self.value <= o

    def __gt__(self, other):
        o = self._other(other)
        return NotImplemented if o is None else self.value > o

    def __ge__(self, other):
        o = self._other(other)
        return NotImplemented if o is None else self.value >= o

    # 算术运算符同理：基石的 `+` 走宿主 apply_binop，这几个是给 Python 侧
    # 用的（总和/归约 内部会用 Python 的 `+`）。两边语义一致：都是十进制算。
    def _op(self, other, fn):
        o = self._other(other)
        if o is None:
            return NotImplemented
        return JishiDecimal(fn(self.value, o))

    def __add__(self, other):
        return self._op(other, lambda a, b: a + b)

    def __radd__(self, other):
        return self._op(other, lambda a, b: b + a)

    def __sub__(self, other):
        return self._op(other, lambda a, b: a - b)

    def __rsub__(self, other):
        return self._op(other, lambda a, b: b - a)

    def __mul__(self, other):
        return self._op(other, lambda a, b: a * b)

    def __rmul__(self, other):
        return self._op(other, lambda a, b: b * a)

    def __truediv__(self, other):
        return self._op(other, lambda a, b: a / b)

    def __rtruediv__(self, other):
        return self._op(other, lambda a, b: b / a)

    def __neg__(self):
        return JishiDecimal(-self.value)

    def __abs__(self):
        return JishiDecimal(abs(self.value))

    def __repr__(self):
        return str(self.value)


def _to_decimal(v, *, line=None, col=None, filename="<输入>"):
    """把值转成 ``decimal.Decimal``（精确小数的内部表示）。

    小数（float）**先转 str 再转**：`Decimal(0.1)` 会把二进制尾巴原样带进来
    （0.1000000000000000055511151231257827…），`Decimal(str(0.1))` 才是用户
    眼里的 0.1——这一步是「精确」能不能名副其实的关键。
    """
    if isinstance(v, JishiDecimal):
        return v.value
    if isinstance(v, bool):
        raise RunTypeError(
            f"布尔值「{'真' if v else '假'}」不能当精确小数",
            line=line, col=col, filename=filename)
    if isinstance(v, int):
        return decimal.Decimal(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise RunTypeError(f"「{v}」不能变成精确小数（不是有限数）",
                               line=line, col=col, filename=filename)
        return decimal.Decimal(str(v))
    if isinstance(v, str):
        try:
            return decimal.Decimal(v.strip())
        except decimal.InvalidOperation:
            raise RunTypeError(
                f"不能把「{v}」当作精确小数",
                line=line, col=col, filename=filename,
                hint="要写数字，例如 精确(\"19.99\")；"
                     "要和文本拼一起就写 文本(精确值) + \"元\"")
    raise RunTypeError(f"不能把「{type_name(v)}」转成精确小数",
                       line=line, col=col, filename=filename)


#: 字节显示时最多列几个（D79 §二）。超过就只列前这么多个、再标总数。
字节显示上限 = 16


class JishiBytes:
    """字节（M113）：**不可变的字节串**（0-255 的一串整数）。

    **为什么要有它**：以前二进制一律拿「0-255 的整数列表」凑合 ——
    `编码.base64解码` 返列表、`加密.安全随机字节` 干脆返十六进制文本。
    拿列表当字节有三个毛病：`类型()` 说是「列表」；几十万字节时慢几十倍；
    而且 `[13, 10]` 与「两个整数的列表」长得一模一样，读代码的人分不清。

    **故意不加字节字面量**（源码里不写 `b"…"`）：那要同时改四种序列化实现
    与常量池，还会碰 M36 的语法冻结。要造字节就写 `编码.文本字节("甲")`、
    `编码.十六进制解码("0CFF00")`、`文件.读字节(路径)`。
    完整取舍见 `docs/设计决策.md` D79。

    ⚠️ **不加 `.方法`**：编解码仍走 `编码` 模块（一个模块一处实现，
    四个执行器只有一份语义可对）。
    """

    __slots__ = ("value",)

    def __init__(self, value=b""):
        if isinstance(value, bool):
            raise RunTypeError("字节不能从布尔值构造")
        if isinstance(value, int):
            raise RunTypeError(
                f"「{value}」是一个整数，不是一串字节",
                hint="要一个字节的字节串，写 编码.十六进制解码(两位十六进制)")
        try:
            raw = bytes(value)
        except (TypeError, ValueError):
            raise RunTypeError(f"不能把「{type_name(value)}」当成字节串")
        self.value: bytes = raw

    # ------------------------------------------------------------------
    # 显示：一个值只有一种写法（§7.15）—— 顶层、容器内、REPL 回显全一样。
    # `字节(0C FF 00)` / `字节()` / 超过 16 个 → `字节(0C FF 01 … 共 1024 个字节)`
    # ------------------------------------------------------------------
    def __str__(self):
        return self.__repr__()

    def __repr__(self):
        n = len(self.value)
        if n == 0:
            return "字节()"
        if n <= 字节显示上限:
            内容 = " ".join(f"{b:02X}" for b in self.value)
        else:
            内容 = (" ".join(f"{b:02X}" for b in self.value[:字节显示上限])
                    + f" … 共 {n} 个字节")
        return f"字节({内容})"

    # ------------------------------------------------------------------
    # 长度 / 下标 / 切片 / 遍历
    # ------------------------------------------------------------------
    def __len__(self):
        return len(self.value)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return JishiBytes(self.value[i])
        if isinstance(i, bool) or not isinstance(i, int):
            raise RunTypeError(
                f"字节的下标要是整数，不能是「{type_name(i)}」")
        try:
            return self.value[i]              # 整数 0-255
        except IndexError:
            raise IndexError("字节下标越界") from None

    def __iter__(self):
        # 与 Python 的 `bytes` 一致：逐个给**整数**（不是再切出一堆单字节串）
        return iter(self.value)

    # ------------------------------------------------------------------
    # 拼接 / 重复
    # ------------------------------------------------------------------
    def __add__(self, other):
        if isinstance(other, JishiBytes):
            return JishiBytes(self.value + other.value)
        if isinstance(other, (bytes, bytearray, memoryview)):
            return JishiBytes(self.value + bytes(other))
        raise RunTypeError(
            f"字节不能和「{type_name(other)}」拼接",
            hint="字节只能和字节拼；要接文本先 编码.字节文本(字节) 转过来")

    def __radd__(self, other):
        if isinstance(other, (bytes, bytearray, memoryview)):
            return JishiBytes(bytes(other) + self.value)
        raise RunTypeError(
            f"「{type_name(other)}」不能和字节拼接",
            hint="字节只能和字节拼；要接文本先 编码.文本字节(文本) 转过去")

    def _n倍(self, n):
        if isinstance(n, bool) or not isinstance(n, int):
            raise RunTypeError(
                f"字节只能乘整数（表示重复几遍），不能乘「{type_name(n)}」")
        return JishiBytes(self.value * max(n, 0))       # 与 `文本 * n` 同口径

    def __mul__(self, n):
        return self._n倍(n)

    def __rmul__(self, n):
        return self._n倍(n)

    # ------------------------------------------------------------------
    # 比较：相等逐字节、跨类型给假；比大小只在字节之间（字典序）
    # ------------------------------------------------------------------
    def __eq__(self, other):
        if isinstance(other, JishiBytes):
            return self.value == other.value
        if isinstance(other, (bytes, bytearray, memoryview)):
            return self.value == bytes(other)
        return NotImplemented                  # 跨类型 → 假，不报错（D79）

    def __ne__(self, other):
        r = self.__eq__(other)
        return r if r is NotImplemented else not r

    # 比大小：跨类型返回 NotImplemented → Python 抛 TypeError → apply_compare 翻成
    # 「不能比较「…」和「…」」（与 Rust / Node 的 cmp_type_msg 同一条，D79 §三）。
    def __lt__(self, other):
        if isinstance(other, JishiBytes):
            return self.value < other.value
        return NotImplemented

    def __le__(self, other):
        if isinstance(other, JishiBytes):
            return self.value <= other.value
        return NotImplemented

    def __gt__(self, other):
        if isinstance(other, JishiBytes):
            return self.value > other.value
        return NotImplemented

    def __ge__(self, other):
        if isinstance(other, JishiBytes):
            return self.value >= other.value
        return NotImplemented

    def __hash__(self):
        # 不可变 ⇒ 可以当字典键 / 集合成员（D79）
        return hash(self.value)

    # ------------------------------------------------------------------
    # 成员测试：`整数 在 字节` 判「有没有这个字节值」，`字节 在 字节` 判子串
    # ------------------------------------------------------------------
    def __contains__(self, item):
        if isinstance(item, JishiBytes):
            return item.value in self.value
        if isinstance(item, bool) or not isinstance(item, int):
            raise RunTypeError(
                f"不能在字节里找「{type_name(item)}」",
                hint="只能找「某个字节值」（整数 0-255）或另一串字节")
        return item in self.value

    # ------------------------------------------------------------------
    # 真值：空为假（与 Python 的 `bool(b"")` 一致）
    # ------------------------------------------------------------------
    def __bool__(self):
        return len(self.value) > 0

    # `数值 → 字节` 的转换**不提供**：要显式走 `编码` 模块（D79 §三）


class JishiSet:
    """基石集合：**按插入顺序**去重的集合。

    内部用 dict 当有序哈希表，而不是内建 `set`。原因：内建 set 的迭代顺序
    依赖字符串哈希种子（每个进程不同），会让同一个程序两次运行输出不同，
    也会破坏三执行器的逐字节对拍。有序还有一个好处：打印结果稳定可读。

    代价与 Python 一致：元素必须是不可变的（数字、文本、元组…），
    列表/字典/集合本身不能放进来。
    """

    __slots__ = ("_d",)

    def __init__(self, items=None):
        self._d: dict[Any, None] = {}
        if items is not None:
            for it in items:
                self._add(it)

    def _add(self, v) -> None:
        try:
            self._d[v] = None
        except TypeError:
            raise RunTypeError(
                f"「{v}」不能放进集合",
                hint="集合的元素要是不可变的（数字、文本…）；"
                     "列表和字典放不进去")

    def __contains__(self, v) -> bool:
        try:
            return v in self._d
        except TypeError:
            return False

    def __len__(self) -> int:
        return len(self._d)

    def __iter__(self):
        return iter(self._d)

    def __eq__(self, other):
        if isinstance(other, JishiSet):
            # 集合相等与顺序无关（与 Python 一致）
            return len(self._d) == len(other._d) and all(
                k in other._d for k in self._d)
        return NotImplemented

    #: 定义了 __eq__ 就没有默认 __hash__ 了，这与 Python 的 set 不可哈希一致
    __hash__ = None

    def __repr__(self):
        if not self._d:
            return "集合()"          # 空集合不用 {}，那是空字典
        return "{" + ", ".join(jishi_repr(k) for k in self._d) + "}"


def _as_iterable(v, what: str, *, line=None, col=None, filename="<输入>"):
    """把一个值当成可迭代对象取元素；不行就给中文错。"""
    if isinstance(v, (list, tuple, JishiSet)):
        return list(v)
    if isinstance(v, str):
        return list(v)
    if isinstance(v, dict):
        return list(v.keys())
    try:
        return list(v)
    except TypeError:
        raise RunTypeError(
            f"「{v}」不能当{what}用",
            line=line, col=col, filename=filename,
            hint="需要列表、文本、集合或字典")


# ---------------------------------------------------------------------------
# 内建函数
# ---------------------------------------------------------------------------

def _b_print(*args):
    """输出到屏幕。走 `jishi_repr(top=True)`，所以 空/真/假 显示为中文，
    与 REPL 回显、`文本()`、字符串插值用的是同一套规则（M27）。

    ⚠️ **每次写完就刷**（M150）：不刷的话，`打印("请输入")` 后面接 `输入()`
    在管道/重定向下会一直卡在 8KB 缓冲里 —— 用户看到的是一个不动的屏幕。
    这一层刷比「靠 CLI 开行缓冲」更彻底：**C VM 与库调用方也要一样**
    （它们不走 CLI 入口，拿不到那个设置）。代价实测在噪声里（20 万次 print
    开不开刷 0.65~0.84 秒）。
    """
    import sys

    print(*[jishi_repr(a, top=True) for a in args])
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    return None


def _b_input(prompt: str = ""):
    """`输入(提示语="")` 读一行。

    ⚠️ **提示语要自己写、自己刷**（M150）：`input(prompt)` 把提示语写进
    `sys.stdout` 后**不会**冲刷（它不带换行，行缓冲也不管），于是
    「先 `打印("请输入")`、再 `输入("> ")`」的程序在管道/重定向下会一直
    卡在缓冲区里 —— 用户看到的是一个没有任何提示的静止屏幕，与「死机」
    没法区分。这正是真实项目里那条「交互程序像卡死」的第二半原因。

    M151 又补了两件事（都是 Windows 上真撞到的）：

    - **行首的 `U+FEFF` 去掉**：PowerShell 5.1 通过管道喂中文时会带一个 BOM，
      它不可见、却会参与字符串比较 —— `三加五` 其实读成 `\\ufeff三加五`，
      于是 `如果 行 == "三加五"` 静默不成立、`整数(行)` 直接报错。
    - **不是 UTF-8 时给专门的说法**：以前 Python 报「数值不对（'utf-8' codec
      can't decode…）」，Rust 报「输入结束」，Node 变成乱码 —— 三个都不像
      用户能自己修的样子。
    """
    import sys

    if prompt:
        sys.stdout.write(prompt)
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    try:
        # 不带提示语地读 —— 提示语上面已经写出去了（再传一次会重复）。
        line = input()
    except UnicodeDecodeError:
        raise RunInputEncodingError(INPUT_ENCODING_MESSAGE,
                                    hint=INPUT_ENCODING_HINT)
    if line.startswith("\ufeff"):
        line = line[1:]
    return line


def _b_int(v):
    """`整数(值)`：转成整数。

    文本转不动时抛**值错误**（不是类型错误）——与 Python 的 `int("abc")`
    给 `ValueError` 一致，也与本项目的 `"abc".转整数()` 一致（M41 统一）。
    传进来的东西**类型**就不对（比如列表）才是类型错误。
    """
    if isinstance(v, (list, dict, JishiSet)):
        raise RunTypeError(f"「{jishi_repr(v, top=True)}」不能转成整数")
    try:
        return int(v)
    except ValueError:
        raise RunValueError(f"「{v}」不能转成整数")
    except TypeError:
        raise RunTypeError(f"「{jishi_repr(v, top=True)}」不能转成整数")


def _b_float(v):
    """`小数(值)`：转成小数。归类规则同 `整数`（M41）。"""
    if isinstance(v, (list, dict, JishiSet)):
        raise RunTypeError(f"「{jishi_repr(v, top=True)}」不能转成小数")
    try:
        return float(v)
    except ValueError:
        raise RunValueError(f"「{v}」不能转成小数")
    except TypeError:
        raise RunTypeError(f"「{jishi_repr(v, top=True)}」不能转成小数")


def _b_str(v):
    """`文本(值)`：转成文本。与 `打印` 同一套规则（M27），所以
    `文本(空)` 给「空」而不是 `None`；插值 `` `值：{空}` `` 也因此一致。
    """
    return jishi_repr(v, top=True)


def _b_exact(v):
    """`精确(值)`（M26.3）：把数字或数字文本变成精确小数。

    金额/统计场景用它避开浮点误差：`精确(0.1) + 精确(0.2) == 精确(0.3)`
    为真，而 `0.1 + 0.2 == 0.3` 为假。
    """
    return JishiDecimal(_to_decimal(v))


# -- 字符与码点（M55）------------------------------------------------------

#: Unicode 码点上限（`字符(1114111)` 是最后一个合法值）
_MAX_CODEPOINT = 0x10FFFF


def _b_ordinal(v):
    """`序数(字符)`：取一个字符的码点（M55）。

    `序数("中")` 给 20013、`序数("A")` 给 65。

    ⚠️ **「一个字符」= 一个 Unicode 码点**，不是「一个字节」也不是
    「一个 UTF-16 码元」：`序数("😀")` 给 128512。
    这条口径与 M47 给 C VM 定的文本模型一致（文本是**码点序列**），
    也是 5 个引擎必须完全一致的那条线。
    """
    if not isinstance(v, str):
        raise RunTypeError(
            f"「序数」要一个字符，得到了「{type_name(v)}」",
            hint='例如 序数("中") 给 20013')
    if len(v) != 1:
        if v == "":
            raise RunValueError("「序数」要一个字符，但给的是空文本")
        raise RunValueError(
            f"「序数」要**正好一个**字符，但给的是 {len(v)} 个："
            f"「{v}」",
            hint="想取第几个字符的码点，就先用下标取出来：序数(文本[0])")
    return ord(v)


def _b_char(v):
    """`字符(码点)`：由一个码点造出一个字符（M55）。

    `字符(20013)` 给 `"中"`、`字符(65)` 给 `"A"` —— 与 `序数` 互为反函数。
    `编码` 的 UTF-8 编解码就是靠这一对用基石写出来的。
    """
    # ⚠️ **不收布尔**：基石把布尔当独立类型（与 `位与` 等位运算内建同一取舍），
    # 而 Python 里 `True` 是 `1`、`chr(True)` 会静默给出 `"\x01"` —— 那太意外了。
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunTypeError(
            f"「字符」要一个整数码点，得到了「{type_name(v)}」",
            hint="例如 字符(20013) 给「中」；要转换文本用 整数(…)，别用 字符(…)")
    if not (0 <= v <= _MAX_CODEPOINT):
        raise RunValueError(
            f"码点 {v} 超出范围，合法范围是 0 到 {_MAX_CODEPOINT}",
            hint="Unicode 的码点上限是 1114111（0x10FFFF）")
    return chr(v)


# -- 上下文管理器（M26.2）--------------------------------------------------

def _ctx_lookup(obj, name: str):
    """找对象上名为 ``name`` 的方法，返回「无参可调用」；没有则返回 None。

    自定义对象的方法存在类的方法表里（调用时把实例塞进首参），内建类型的
    方法存在各自的 ``*_METHODS`` 表里（调用约定是 ``impl(obj, args, node)``）。
    这里把两种约定统一成一种，「进入上下文 / 退出上下文」就不必关心对象
    到底是什么类型。

    ⚠️ **第三条路：宿主对象**（M50 修）。**标准库返回的对象**（比如
    `时间.计时()` 给的计时器）既不是 `JishiInstance`，`method_table` 也不认
    它们——于是即使类里写了 `进入` / `退出`，`用 … 为 …：` 也会报
    「不能当上下文管理器用」。修法是再兜一层：宿主对象有同名可调用属性就用它
    （调用约定是普通 Python 方法，无参）。
    三个执行器共用本函数，所以**改这一处就够**。
    """
    if isinstance(obj, JishiInstance):
        fn = obj.cls.methods.get(name)
        if fn is not None:
            return lambda: fn(obj)
        return None
    table = method_table(obj)
    if table is not None and name in table:
        impl = table[name]
        return lambda: _BoundMethod(impl, obj, name, None, None, "<输入>")()
    fn = getattr(obj, name, None)
    if callable(fn):
        return fn
    return None


def _b_enter_context(obj):
    """`用 <表达式> 为 名字：` 脱糖后的第一步（M26.2）。

    有 `进入` 方法就调用它、用返回值绑定名字（对应 Python 的 ``__enter__``）；
    否则若对象能自己收拾（有 `退出` 或 `关闭`），就绑定对象本身——文件、
    锁这类「进入即自身」的写法不必硬写一个 `进入`。
    两样都没有就在**这里**报错：比等到 finally 里才报，位置准得多。
    """
    enter = _ctx_lookup(obj, "进入")
    if enter is not None:
        return enter()
    if (_ctx_lookup(obj, "退出") is not None
            or _ctx_lookup(obj, "关闭") is not None):
        return obj
    name = type_name(obj)
    if isinstance(obj, (list, dict)):
        hint = (f"「{name}」用完不需要收拾，所以不能这样写；"
                f"只是想在块里用一下的话，直接写普通语句就行")
    else:
        hint = ("上下文管理器要有「退出」或「关闭」方法（离开时自动调用），"
                "也可以再定义「进入」来决定绑定什么值。"
                "最常见的用法：用 打开(\"数据.txt\") 为 f：")
    raise RunTypeError(f"「{name}」不能当上下文管理器用", hint=hint)


def _b_exit_context(obj):
    """离开 `用 … 为` 代码块时调用（M26.2）：优先 `退出`，其次 `关闭`。

    调用时机由脱糖后的 `尝试/最终` 保证——正常结束、`返回`、`中断`、
    `抛出` 都会走到这里。返回值忽略（不像 Python 那样能吞异常：
    吞异常会让「出问题快速找到」变难，有意不做）。
    """
    for name in ("退出", "关闭"):
        fn = _ctx_lookup(obj, name)
        if fn is not None:
            fn()
            return None
    return None


def _b_make_enum(name, variants):
    """内部用（M368）：`$造枚举("表达式", [["数字", ["值"]], …])` → 枚举类型对象。

    由解析期脱糖 `枚举`（带载荷变体）发射；用户写不出 `$造枚举`。
    `variants` 每项是 `[变体名, [字段名…]]`（保持声明顺序）。
    """
    if not isinstance(name, str) or not isinstance(variants, list):
        raise RunTypeError("$造枚举 的参数不对（内部生成，不该出错）")
    out = []
    seen_v = set()
    for item in variants:
        if (not isinstance(item, list) or len(item) != 2
                or not isinstance(item[0], str)
                or not isinstance(item[1], list)):
            raise RunTypeError("$造枚举 的变体格式不对（内部生成，不该出错）")
        vname, fields = item
        if vname in seen_v:
            raise RunTypeError(f"「{name}」里变体「{vname}」写重了")
        seen_v.add(vname)
        seen_f = set()
        fnames = []
        for f in fields:
            if not isinstance(f, str):
                raise RunTypeError("$造枚举 的字段名不对（内部生成，不该出错）")
            if f in seen_f:
                raise RunTypeError(f"变体「{vname}」里字段「{f}」写了两次")
            seen_f.add(f)
            fnames.append(f)
        out.append((vname, tuple(fnames)))
    return JishiEnumClass(name, out)


def _b_make_module(name, attrs):
    """内部用（M52）：`$造模块("统计", {…})` → 模块对象。

    `jishilib` 把「用基石写的标准库」展开成「调用外壳函数、拿到一个导出字典」，
    这一步再把它包成**真正的模块对象**——于是 `导入 统计` 之后 `统计.求和(...)`
    照旧能用，用户看到的语法**一个字都没变**，`打印(统计)` 也还是
    `<模块 统计>`（而不是一坨字典）。

    🔴 **M335**：同一次执行里**同一个基石库模块只造一份实例**（按名字缓存在
    执行器上）。包内 `导入 数据库` 与脚本里 `导入 数据库` 共用同一张句柄表
    （营造 N13）；`参数` 的 `_解析器表` 之类模块级状态也一并统一。
    ⚠️ 只在「基石库模块名」且不存在同名本地包时缓存 —— `$造模块` 也被
    本地包展开用（`甲 = $造模块("甲", …)`），两者不能混。缓存随执行器（VM /
    Interpreter）生灭：**每次运行一份新状态**（同进程连跑两段不会串）。

    只在编译器发射的代码里出现，用户写不出这个内建名（`$` 开头）。
    """
    名 = str(name)
    if _是基石库模块名(名):
        缓存 = _当前缓存("_基石库模块缓存")
        if 缓存 is not None and not _有同名本地包(名):
            hit = 缓存.get(名)
            if hit is not None:
                return hit
            m = Module(名, dict(attrs))
            缓存[名] = m
            return m
    return Module(名, dict(attrs))


# -- 文件（M26.2）----------------------------------------------------------

#: 「打开」的中文模式名 → Python 模式串
_FILE_MODES = {
    "读": "r",
    "写": "w",
    "追加": "a",
    "读写": "r+",
}
#: 也认英文模式，照顾从别的语言过来的习惯
_FILE_MODES_EN = ("r", "w", "a", "r+", "w+", "a+")


def _b_open(path, mode="读"):
    """打开文件，返回文件对象（M26.2）。

    模式用中文：读 / 写 / 追加 / 读写（也认 r/w/a/r+/w+/a+）。
    一律按 UTF-8 读写——Windows 上默认编码是 GBK，中文会乱码。
    """
    if not isinstance(path, str):
        raise RunTypeError(
            f"「打开」的第一个参数要是文件路径，得到了「{type_name(path)}」",
            hint="例如：打开(\"数据.txt\")")
    if not isinstance(mode, str):
        raise RunTypeError(
            f"「打开」的第二个参数（模式）要是文本，得到了「{type_name(mode)}」")
    py_mode = _FILE_MODES.get(mode)
    if py_mode is None and mode in _FILE_MODES_EN:
        py_mode = mode
    if py_mode is None:
        raise RunTypeError(
            f"不认识的打开模式「{mode}」",
            hint="可用的模式：读、写、追加、读写（也认 r/w/a/r+/w+/a+）")
    try:
        # ⚠️ `newline="\n"`（M56）：**读写都原样，且只认 `\n` 为行尾**。
        #
        # 三种取值别搞混（Python 的文档写得很绕）：
        #   `None`（默认）—— 读时 universal（`\r\n`/`\r`/`\n` 都算行尾并**翻译**
        #                   成 `\n`）、写时把 `\n` 变成 `os.linesep`；
        #   `""`          —— universal 仍然**开着**（孤立 `\r` 也算行尾），只是不翻译；
        #   `"\n"`        —— **只认 `\n`**，且不翻译（正是这里要的）。
        #
        # 为什么必须统一：Windows 上同一段程序，Python 原来写出 `\r\n`、两个宿主
        # 写出 `\n` —— **同一台机器上四个引擎产出的文件字节都不一样**。
        # 现在三侧都「只认 `\n`、原样读写」，`\r\n` 的行尾由 `读行`/`读所有行`
        # 的 `rstrip("\r\n")` 去掉，所以常见场景读到的行照样干净。
        # 代价如实记：**单独的 `\r`（老 Mac 换行）不再算行尾**（与两个宿主一致）。
        handle = open(path, py_mode, encoding="utf-8", newline="\n")
    except Exception as e:
        raise translate_python_exception(e)
    return JishiFile(handle, path, mode)


def _b_len(v):
    try:
        return len(v)
    except TypeError:
        # 定义了「迭代」的自定义对象也能求长度（M24.1）：既然能遍历，
        # 数一数有几个元素是自然的事，不必再要求作者额外写一个方法。
        if isinstance(v, JishiInstance) and "迭代" in v.cls.methods:
            return sum(1 for _ in v)
        # M155：用**基石的显示**（`真/假` 而不是 Python 的 `True/False`）——
        # 以前 `长度(真)` 报「「True」没有长度」，而 Node 报「「真」没有长度」。
        raise RunTypeError(f"「{jishi_repr(v, top=True)}」没有长度")


def _b_range(*args):
    try:
        if len(args) == 1:
            return list(range(args[0]))
        if len(args) == 2:
            return list(range(args[0], args[1]))
        if len(args) == 3:
            return list(range(args[0], args[1], args[2]))
    except (TypeError, ValueError):
        raise RunTypeError(
            f"「范围」需要 1 到 3 个整数参数，例如 范围(5)、范围(1, 5)、范围(1, 5, 2)")
    raise RunTypeError("「范围」最多接受 3 个参数")


def _二分参数(name, args):
    """`二分查找` / `二分插入点` 的实参摊成 `(列表, 目标, 起点, 终点, 键)`（M211 / M228）。

    📌 M228（N5）：第 5 个参数 `键` 是**取键函数**（`键(元素)` → 可比较的值），
    列表必须按**这个键**升序。不写或给 `空` = 拿元素本身比（老行为）。
    """
    if not 2 <= len(args) <= 5:
        raise RunTypeError(
            f"「{name}」需要 2 到 5 个参数"
            f"（有序列表, 目标, 起点=0, 终点=空, 键=空），实际给了 {len(args)} 个")
    seq = args[0]
    if not isinstance(seq, list):
        raise RunTypeError(
            f"「{name}」的第一个参数要是有序列表，得到了「{type_name(seq)}」")
    n = len(seq)

    def 夹(v):
        # ⚠️ 负数是**从末尾算**（与 Python 的 `bisect` 一致），再夹到 [0, n]
        if type(v) is bool or not isinstance(v, int):
            raise RunTypeError(
                f"「{name}」的起点 / 终点要是整数，得到了「{type_name(v)}」")
        x = n + v if v < 0 else v
        return max(0, min(n, x))

    起 = 夹(args[2]) if len(args) >= 3 else 0
    终 = n if len(args) < 4 or args[3] is None else 夹(args[3])
    键 = args[4] if len(args) >= 5 and args[4] is not None else None
    # 🔴 **M240 / W7**：第 5 参是**取键函数**（收 1 个元素），不是比较器。
    # 清单里常写成「比较函数」⇒ 用户传 `比较(a, b)`，报的是
    # 「函数「比较」缺少参数：b」，看着像函数自己缺参数。这里把话说在前面。
    # ⚠️ 文案与 Rust 侧 `检查取键函数` **逐字一致**（四执行器对拍）。
    # ⚠️ 四个执行器的函数对象长得不一样：树遍历/Python VM 是 `params` 列表，
    #    （C VM 的 `CvmFunction` 那条已随 M287 一起删了。）
    形参 = getattr(键, "params", None)
    if 形参 is None:
        形参 = getattr(键, "nparams", None)
    n形参 = (len(形参) if isinstance(形参, (list, tuple)) else 形参)
    if isinstance(n形参, int) and n形参 >= 0 and n形参 != 1:
        raise RunTypeError(
            f"「{name}」的第 5 个参数「键」要的是**取键函数**（收 1 个元素、"
            f"返回可比较的值），不是比较器 —— 给的函数有 {n形参} 个形参",
            hint=('按某个字段查，写 `键 = 函数(元素)：返回 元素["字段"]`；'
                  '要比较两个值那是排序比较器，这里用不上'))
    return seq, args[1], 起, 终, 键


def _二分左界(seq, 目标键, 起, 终, 键=None):
    """`[起, 终)` 里「键不小于目标键的第一项」的下标（`bisect_left` 语义）。

    ⚠️ 收的是**目标的键**而不是目标本身 —— 目标键在调用方算一次就够
    （二分里目标不变，每步都重算纯浪费）。
    """
    lo, hi = 起, 终
    while lo < hi:
        mid = lo + (hi - lo) // 2
        try:
            元素键 = 键(seq[mid]) if 键 is not None else seq[mid]
        except Exception:                                          # noqa: BLE001
            raise
        try:
            less = 元素键 < 目标键
        except TypeError:
            raise RunTypeError(
                f"不能比较「{jishi_repr(元素键, top=True)}」"
                f"和「{jishi_repr(目标键, top=True)}」")
        if less:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _b_bisect(*args):
    """`二分查找(有序列表, 目标, 起点=0, 终点=空, 键=空)` → 下标，找不到给 -1。

    🔴 列表**必须已经升序**（给了键就按那个键升序）。这里**不检查**是否有序：
    查一遍是 O(n)，二分的意义（O(log n)）当场就没了。要保险就先 `列表.排序()`。
    """
    seq, 目标, 起, 终, 键 = _二分参数("二分查找", args)
    # ⚠️ **目标不取键**：目标本身就是「键值」（`bisect(key=…)` 的口径）——
    # 按「分」查就传 20，不是传一条记录
    目标键 = 目标
    i = _二分左界(seq, 目标键, 起, 终, 键)
    if i < 终:
        命中 = (键(seq[i]) if 键 is not None else seq[i]) == 目标键
        return i if 命中 else -1
    return -1


def _b_bisect_left(*args):
    """`二分插入点(有序列表, 目标, 起点=0, 终点=空, 键=空)` → 该插在第几个位置。

    相等时给**最左**那个的位置（先来先排），配合 `列表.插入` 就是维护有序表。
    """
    seq, 目标, 起, 终, 键 = _二分参数("二分插入点", args)
    目标键 = 目标          # 同上：目标是键值，不取键
    return _二分左界(seq, 目标键, 起, 终, 键)


def _b_enumerate(*args):
    """`带下标(可迭代, 起始=0)`：造 [下标, 元素] 对。

    与 Python 的 `enumerate` 同语义，但**立刻返回列表**而不是惰性迭代器——
    本项目的迭代协议允许惰性，可惰性对象在调试器「看变量」、跨宿主对拍、
    `文本()` 渲染时都得额外照顾；而它几乎总是直接进 `遍历`，先算出来
    反而更简单（与 `范围` 的做法一致）。
    """
    if not 1 <= len(args) <= 2:
        raise RunTypeError(
            "「带下标」需要 1 到 2 个参数，例如 带下标(列表)、带下标(列表, 1)")
    seq = _as_iterable(args[0], "「带下标」的内容")
    try:
        start = int(args[1]) if len(args) == 2 else 0
    except (TypeError, ValueError):
        raise RunTypeError(f"「带下标」的起始值要是整数，得到了「{args[1]}」")
    return [[start + i, v] for i, v in enumerate(seq)]


def _b_zip(*args):
    """`配对(甲, 乙, …)`：把多个可迭代按位置配成 [甲[i], 乙[i], …]。

    与 Python 的 `zip` 同语义（**取最短**，多余的丢弃）。零参数报错
    （Python 的 `zip()` 给空迭代器，那多半是写错了）。
    """
    if not args:
        raise RunTypeError("「配对」至少要给一个可迭代对象")
    seqs = [_as_iterable(a, "「配对」的内容") for a in args]
    return [list(t) for t in zip(*seqs)]


def _single_iterable_arg(v):
    """单参数调用 最大/最小 时，判断这个参数是不是「一整个序列」。

    是序列就按元素求最值；不是（数字、文本、布尔…）就当成「唯一的一个值」，
    与 Python 的 max(序列) / max(a) 语义一致。文本刻意当标量处理，保持既有行为。
    """
    if isinstance(v, (list, tuple, JishiSet)):
        return v
    if isinstance(v, dict):
        return v.keys()
    if isinstance(v, JishiInstance) and "迭代" in v.cls.methods:
        return v
    return None


def _b_max(*args):
    # M18.3：单参数且是列表/元组 → max(序列)；多参数 → max(参数们)。
    # M24.1 扩展：集合、字典（按键）、定义了「迭代」的自定义对象同样按序列处理。
    # M55：0 个参数单独报「至少要 1 个」——对齐 Rust 侧 `need_at_least_args`，
    # 否则这里会走到 `max(())` 再被兜底成「()不能求最大值」，文案对不上。
    if not args:
        raise RunTypeError("「最大」至少要 1 个参数，但传了 0 个")
    if len(args) == 1:
        _拒绝单字节当序列(args[0], "最大")
    try:
        if len(args) == 1:
            seq = _single_iterable_arg(args[0])
            if seq is not None:
                return max(seq)
        return max(args)
    except (TypeError, ValueError):
        # ⚠️ **别把 `args` 这个元组直接插进文案**（R6.3 修）：`f"「{args}」"` 会
        # 走元组的 `repr`，于是用户看到的是 `「([],)」` —— 既有 Python 的括号，
        # 又有个莫名其妙的多余逗号（单元素元组的特征）。这就是
        # 「内部表示落到用户眼前」那一类（同 R3 的分段表 / R4 的 `None`）。
        shown = (_display(args[0]) if len(args) == 1
                 else "、".join(_display(a) for a in args))
        raise RunTypeError(f"「{shown}」不能求最大值，需要一个非空列表或若干数字")


def _b_min(*args):
    if not args:
        raise RunTypeError("「最小」至少要 1 个参数，但传了 0 个")
    if len(args) == 1:
        _拒绝单字节当序列(args[0], "最小")
    try:
        if len(args) == 1:
            seq = _single_iterable_arg(args[0])
            if seq is not None:
                return min(seq)
        return min(args)
    except (TypeError, ValueError):
        raise RunTypeError(f"「{args}」不能求最小值，需要一个非空列表或若干数字")


def _拒绝字节当数字(v, 名字: str):
    """`总和` / `最大` / `最小` / 统计这一族**不许**吃字节（D79 §三）。

    ⚠️ 为什么非要显式拦：字节**是可迭代的**，而它逐个给的是整数 ——
    不拦的话 `总和(字节)` 会**静默**给出「所有字节值之和」（Python 的
    `sum(b"abc")` 就是 294），`最大(字节)` 会给出那个字节值最大的数。
    那不是用户在问的东西，而且**一点报错都没有**。宁可明确说不。
    """
    if isinstance(v, JishiBytes):
        raise RunTypeError(
            f"「{名字}」不能用在字节上（字节不是数字）",
            hint="要字节个数用 长度(字节)；要看内容用 编码.十六进制编码(字节)")


def _拒绝单字节当序列(v, 名字: str):
    """`最大` / `最小` 单独收到**一个字节参数**时也要拦（D79 §三）。

    与 `_拒绝字节当数字` 分开，是因为这里的道理不同：`最大(字节)` 会把它当成
    「一个序列」来……其实不会（字节不在 `_single_iterable_arg` 的白名单里），
    于是退化成「返回它自己」—— **输入什么就吐什么**，最难发现的那种错。
    ⚠️ 只拦「单个字节参数」这一种：`最大(字节甲, 字节乙)` 或
    `最大([字节甲, 字节乙])` 是**按字典序比大小**（`<` 本来就允许），照常放行。
    """
    if isinstance(v, JishiBytes):
        raise RunTypeError(
            f"「{名字}」不能直接用在字节上",
            hint="要在一串字节里比大小，把字节放进一个列表再求；"
                 "要看内容用 编码.十六进制编码(字节)")


def _b_sum(v):
    """求列表所有元素的和。

    精确小数列表要显式给十进制起点：Python 的 `sum` 默认从整数 0 开始，
    而 `0 + Decimal` 会 TypeError——`总和([精确("0.1"), …])` 不该因此失败。
    """
    _拒绝字节当数字(v, "总和")
    try:
        items = list(v)
    except TypeError:
        raise RunTypeError(f"「{v}」不能求和，需要一个全是数字的列表")
    start = 0
    for it in items:
        if isinstance(it, JishiDecimal):
            start = JishiDecimal(decimal.Decimal(0))
            break
    try:
        return sum(items, start)
    except (TypeError, ValueError):
        raise RunTypeError(f"「{v}」不能求和，需要一个全是数字的列表")


def _as_bit_int(v, func: str) -> int:
    """位运算的参数必须是**整数**。

    为什么不收 `真`/`假`：Python 里 `True & 1` 给 1，但那会让「标志位」和
    「逻辑值」混在一起；基石把布尔当**独立类型**（`类型(真)` 是「布尔」），
    位运算只对整数有意义——明确报错比静默按 1/0 算清楚。
    """
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunTypeError(
            f"「{func}」需要整数，但收到「{jishi_repr(v, top=True)}」"
            f"（{type_name(v)}）")
    return v


def _as_shift_count(v, func: str) -> int:
    """位移位数：非负整数，且**不能大到把内存撑爆**。

    `1 << 10**9` 在 Python 里会真的去申请 125 MB——所以给个上限（100 万位，
    约 125 KB），超过就报错说明。这不算限制正常用法：基石整数本身在 C VM /
    Rust 侧到 64 位 / 128 位就界了，真要移一百万位请用标准库的大数运算。
    """
    n = _as_bit_int(v, func)
    if n < 0:
        raise RunTypeError(f"「{func}」的位数不能是负数（收到 {n}）")
    if n > 1_000_000:
        raise RunTypeError(f"「{func}」的位数太大（收到 {n}，上限 1000000）")
    return n


def _b_bit_and(a, b):
    """按位与。用于标志位、掩码这类场合（日常业务代码很少见）。"""
    return _as_bit_int(a, "位与") & _as_bit_int(b, "位与")


def _b_bit_or(a, b):
    """按位或。"""
    return _as_bit_int(a, "位或") | _as_bit_int(b, "位或")


def _b_bit_xor(a, b):
    """按位异或。"""
    return _as_bit_int(a, "位异或") ^ _as_bit_int(b, "位异或")


def _b_bit_not(a):
    """按位取反（`~x`，Python 语义：`~x == -x - 1`）。"""
    return ~_as_bit_int(a, "位取反")


def _b_shl(a, n):
    """左移：`左移(1, 4)` 给 16。"""
    return _as_bit_int(a, "左移") << _as_shift_count(n, "左移")


def _as_count_bits(v, func: str) -> int:
    """`位数` 的自变量：**非负**整数。

    🔴 **为什么不收负数**（M297 / A6）：负数的「有几个 1」没有唯一答案 ——
    按 Python 的 `abs(x).bit_count()` 算，`位数(-1)` 是 1；按 128 位补码算，
    `位数(-1)` 是 128。两个都对，所以这条**必须挑一个口径**，而挑错方向
    只会让「汉明距算成 128」这种错静默发生。像 `位图/签名/掩码` 这类真实用途
    全是非负数，负数是**上游算错了**——报错比给个假答案便宜。
    """
    n = _as_bit_int(v, func)
    if n < 0:
        raise RunValueError(
            f"「{func}」只接受非负整数，收到 {n}",
            hint="负数的「有几个 1」有两种算法（绝对值 / 补码），说不清就无法保证"
                 "结果一致；先 `位与(值, 掩码)` 把范围收住，或确认上游算错了")
    return n


def _b_popcount(v):
    """`位数(整数)`：二进制里有几个 1（popcount）。A6 的缺口就这一条。

    以前数 1024 位签名的汉明距要预生成 256 项位表再逐字节查表；有了它
    就是 `位数(位异或(甲, 乙))`。
    """
    return bin(_as_count_bits(v, "位数")).count("1")


def _b_xor_popcount(a, b):
    """`异或位数(甲, 乙)`：两位串有多少位不同 —— 汉明距的直接写法。

    单独给这一条不是为了快（`位数(位异或(甲, 乙))` 一样），而是为了让
    「算汉明距」这件事在代码里**一眼看得出来**，不必先想到「先异或再数」。
    """
    x = _as_count_bits(a, "异或位数") ^ _as_count_bits(b, "异或位数")
    return bin(x).count("1")


def _b_shr(a, n):
    """右移：`右移(16, 4)` 给 1。"""
    return _as_bit_int(a, "右移") >> _as_shift_count(n, "右移")


def _b_type(v):
    return type_name(v)


def _b_env():
    """M224：`"页面"` 还是 `"命令行"`；M306 多一个 `"小游戏"`。

    Python 宿主是 CLI 宿主 —— 默认 `"命令行"`；脚本用 `宿主.接入({"平台": ...})`
    声明过就按声明的（与 Rust / wasm 同一套判据）。
    """
    m = sys.modules.get("oracle.jishi.stdlib.宿主")
    if m is not None:
        p = m._当前平台()
        if p:
            return p
    return "命令行"


def _b_reverse(v):
    try:
        if isinstance(v, str):
            return v[::-1]
        return list(reversed(v))
    except TypeError:
        raise RunTypeError(f"「{v}」不能反转，需要列表或文本")


def _b_assert(condition, message=None):
    """断言（M23.1）：条件为假就抛「断言错误」。

    故意用 `RunAssertionError` 而不是 `SemanticFuncError`，这样它能被
    `捕获 断言错误 为 e` 接住，也能被 `捕获 运行期错误` 兜住。
    """
    if truthy(condition):
        return None
    # 标题（「断言没通过」）由 RunAssertionError 提供，这里只放用户的消息，
    # 否则渲染出来会是「断言没通过（断言没通过：…）」。
    # M55：消息走 `jishi_repr`（M27 的「值→文本唯一实现」）而不是 Python 的
    # `str()` —— 后者对 `断言(假, 空)` 会给「None」，与基石里 `空` 的文本
    # 表示（「空」）不一致；Node / Rust 侧也跟着这一条。
    raise RunAssertionError(
        jishi_repr(message, top=True) if message is not None else "条件不成立")


def _dump_text(v, 深度: int, 缩进: int = 0) -> str:
    """`转储` 的渲染：**多行、缩进**，专门为「看一眼整个结构」而生。

    ⚠️ 与 `jishi_repr` 的分工：那个是**一行**、要能塞进 `打印(…)` 和插值里；
    这个是**多行**，只在调试时看。所以两者**共用**标量渲染（都调 `jishi_repr`），
    容器怎么分行则各自决定 —— 一致性靠标量那部分兜住，容器分行本来就没有
    「正确写法」，只有「好读」。
    """
    空 = " " * 缩进
    内 = " " * (缩进 + 2)
    if isinstance(v, list):
        if not v:
            return "[]"
        if 深度 <= 0:
            return "[…]"
        items = [内 + _dump_text(x, 深度 - 1, 缩进 + 2) for x in v]
        return "[\n" + ",\n".join(items) + "\n" + 空 + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        if 深度 <= 0:
            return "{…}"
        items = [
            内 + jishi_repr(k) + ": " + _dump_text(x, 深度 - 1, 缩进 + 2)
            for k, x in v.items()
        ]
        return "{\n" + ",\n".join(items) + "\n" + 空 + "}"
    if isinstance(v, tuple):
        if not v:
            return "()"
        if 深度 <= 0:
            return "(…)"
        items = [内 + _dump_text(x, 深度 - 1, 缩进 + 2) for x in v]
        return "(\n" + ",\n".join(items) + "\n" + 空 + ")"
    if isinstance(v, JishiRecord):
        if not v.values:
            return f"{v.cls.name}()"
        if 深度 <= 0:
            return f"{v.cls.name}(…)"
        items = [
            内 + f"{name}: " + _dump_text(x, 深度 - 1, 缩进 + 2)
            for name, x in zip(v.cls.fields, v.values)
        ]
        return (f"{v.cls.name}(\n" + ",\n".join(items) + "\n" + 空 + ")")
    if isinstance(v, JishiVariant):
        label = v.label()
        if not v.values:
            return f"{label}()"
        if 深度 <= 0:
            return f"{label}(…)"
        fields = v.fields()
        items = [
            内 + f"{name}: " + _dump_text(x, 深度 - 1, 缩进 + 2)
            for name, x in zip(fields, v.values)
        ]
        return (f"{label}(\n" + ",\n".join(items) + "\n" + 空 + ")")
    return jishi_repr(v)


def _b_dump(v, 深度=None):
    """`转储(值, 深度=3)`：把这个值**摊开**成多行文本，返回文本（不打印）。

    B15 的原话是「没有断点、没有『看当前作用域所有变量』—— 排查『这段为什么
    算出 0』只能加打印二分」。所以它要解决的是**看得见**：一行 `打印(甲)` 遇到
    嵌套字典只会给你一整行，眼睛要自己找括号。

    返回文本而不是自己打印，是因为**返回更灵活**：`打印(转储(甲))`、
    `写文件("a.txt", 转储(甲))`、`断言(假, 转储(甲))` 都能用；自己打印就只能看。

    `深度` 是容器**展开几层**（默认 3）：默认值不想让人被一万行长列表刷屏。
    超出的层显示 `[…]` / `{…}`，一眼能看出「这里还有东西，没展开」。
    """
    if 深度 is None:
        # 默认 **3**：常见结构是「记录列表 → 记录字典 → 某个字段的列表」，
        # 默认 2 会让第三层全是 `[…]` —— 调试时恰恰要看那一层。
        深度 = 3
    if isinstance(深度, bool) or not isinstance(深度, int):
        raise RunTypeError(
            f"「转储」的深度要整数，但收到「{jishi_repr(深度, top=True)}」")
    if 深度 < 0:
        raise RunValueError(f"「转储」的深度不能是负数（收到 {深度}）")
    return _dump_text(v, 深度)


#: 内建类型名（用于 `类型(值)` 比较，也用于「是实例」误用时给提示）
_TYPE_NAMES = frozenset(
    {"整数", "小数", "文本", "列表", "字典", "布尔", "空", "函数"})

#: `类型()` 可能给出的**全部内建类型名**（M220，给 `是实例(x, "字典")` 校验用）。
#: ⚠️ 与 Rust `内建类型名()` / Node `BUILTIN_TYPE_NAMES` **逐字一致** ——
#: 判据会把整张表跑一遍（每个名字都得被认），少一个就红。
#:
#: 📌 不含 `类 甲` / `甲 实例` / 宿主对象名（`计时器`）：那些是**动态**的。
_BUILTIN_TYPE_NAMES = frozenset({
    "空", "布尔", "整数", "小数", "文本", "字节", "图像", "精确小数", "datetime",
    "表格", "切片", "原样片段", "列表", "字典", "集合", "文件", "函数",
    "方法", "内建函数", "模块", "异常类型", "异常", "内建方法", "其他",
})


def _b_super(instance, class_name):
    """超（M23.4）：解析期被脱糖成 `超(自身, "定义类名")`，这里实现语义。

    普通用户不需要直接调用它，写 `超().方法(...)` 即可。
    """
    if not isinstance(instance, JishiInstance):
        raise RunTypeError(
            f"「超()」只能用在自己的方法里（第一参数该是实例，"
            f"现在拿到的是「{type_name(instance)}」）",
            hint="在方法里写 超().方法名(参数)，例如 超().初始化(名字)")
    defining = None
    cls = instance.cls
    seen = 0
    while cls is not None and seen < 64:
        if cls.name == class_name:
            defining = cls
            break
        cls = cls.base
        seen += 1
    if defining is None:
        raise RunTypeError(
            f"「超()」找不到定义类「{class_name}」——"
            f"它不在「{instance.cls.name}」的继承链上",
            hint="这通常说明类的继承关系被改过，检查一下「继承」写的基类")
    return JishiSuper(instance, defining)


def _b_set_ctor(*args):
    """集合（M24.1）：`集合()` 造空集合，`集合(可迭代)` 去重造集合。

    去重后保持**首次出现**的顺序，例如 `集合([3, 1, 3, 2])` → `{3, 1, 2}`。
    """
    if len(args) > 1:
        raise RunTypeError(
            f"「集合」最多接受 1 个参数，但传了 {len(args)} 个",
            hint="用法：集合() 造空集合，集合([1, 2, 2]) 去重")
    if not args:
        return JishiSet()
    return JishiSet(_as_iterable(args[0], "集合的初始内容"))


#: 类型标注里认识的类型名 → 判定函数（M24.3）。
#: **只检查认识的名字**：不认识的一律跳过（例如作者自定义的 `商品`、`订单`），
#: 这样标注既能当文档用，又不会因为名字不在表里就误报。
_TYPE_PREDICATES = {
    "整数": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "小数": lambda v: isinstance(v, float),
    "文本": lambda v: isinstance(v, str),
    "列表": lambda v: isinstance(v, list),
    "字典": lambda v: isinstance(v, dict),
    "集合": lambda v: isinstance(v, JishiSet),
    "布尔": lambda v: isinstance(v, bool),
    "空": lambda v: v is None,
    "函数": callable,
    "任意": lambda v: True,
    "值": lambda v: True,
}


def _b_check_args(desc, values, func_name):
    """按类型标注校验实参（M24.3，给编译器发射的函数前导调用）。

    参数：
      desc      扁平描述 `[参数名, 类型名, 参数名, 类型名, …]`
      values    实参值列表（与 desc 里的参数一一对应）
      func_name 函数名（只为拼出好读的报错）

    只在类型名**认识**时校验；不认识的当作纯文档跳过。
    """
    for i in range(0, len(desc) - 1, 2):
        pname = desc[i]
        tname = desc[i + 1]
        pred = _TYPE_PREDICATES.get(tname)
        if pred is None:
            continue                        # 不认识的标注：只作文档
        if i // 2 >= len(values):
            continue
        value = values[i // 2]
        if not pred(value):
            raise RunTypeError(
                f"函数「{func_name}」的参数「{pname}」要求是「{tname}」，"
                f"但传进来的是「{type_name(value)}」",
                hint=f"检查一下调用处传的第 {i // 2 + 1} 个参数，"
                     f"或者把标注改成实际要传的类型")


def _instance_of(actual: "JishiClass", target: "JishiClass") -> bool:
    """沿基类链判断 actual 是不是 target 的（子）类。"""
    seen = 0
    while actual is not None and seen < 64:
        if actual is target:
            return True
        actual = actual.base
        seen += 1
    return False


def _b_isinstance(value, cls):
    """是实例（M23.1）：判断值是不是某个类（或其子类）的实例。

    M220：第二个参数也可以给**类型名文本**（`是实例(x, "字典")`）——
    等价于 `类型(x) == "字典"`。`营造框架`（W8）里大家写的是
    `是实例(x, 字典)`（不带引号）⇒ 那是名字、基石没有这个变量 ⇒ E0301。
    """
    if isinstance(cls, str):
        if cls not in _BUILTIN_TYPE_NAMES:
            raise RunValueError(
                f"「{cls}」不是内建类型名",
                hint='判断内建类型写 `是实例(值, "字典")`（名字加引号），'
                     '或 `类型(值) == "字典"`；判断**类**直接写类名：`是实例(对象, 甲)`')
        return type_name(value) == cls
    if isinstance(cls, JishiRecordClass):
        return isinstance(value, JishiRecord) and value.cls is cls
    if isinstance(cls, JishiEnumClass):
        return isinstance(value, JishiVariant) and value.enum is cls
    if isinstance(cls, JishiVariantCtor):
        return (isinstance(value, JishiVariant)
                and value.enum is cls.enum and value.idx == cls.idx)
    if not isinstance(cls, JishiClass):
        hint = "用法：是实例(对象, 类名)"
        # 常见误用：第二参数写成内建转换函数（整数/文本…），想判断内建类型。
        # 基线语言里内建类型用 `类型(值) == "整数"` 判断，直接给出来省得试错。
        if isinstance(cls, _Builtin) and cls.name in _TYPE_NAMES:
            hint = (f"「{cls.name}」是转换函数，不是类。"
                    f"判断内建类型请写：类型(值) == \"{cls.name}\"")
        raise RunTypeError(
            f"「是实例」的第二个参数要是一个类或类型名（文本），但给的是「{type_name(cls)}」",
            hint=hint)
    if not isinstance(value, JishiInstance):
        return False
    return _instance_of(value.cls, cls)


def is_internal_builtin(name: str, b: Any = None) -> bool:
    """这个内建名是不是**内部用**的（不该出现在用户可见的语言规格 / 补全里）。

    判据两条（M40 统一）：

    - 名字以 `$` 开头：用户**写不出来**（词法器把 `$` 判成无法识别的字符），
      例如文本插值脱糖出的 `$文本`；
    - 说明以「内部用」开头：靠编译器发射、用户不需要知道的，例如 `检查实参`。

    这类名字一旦漏进 `ai.build_lang_spec()`，AI 提示词与编辑器补全就会把
    `$文本` 当成可写的函数推荐出去——「内部的东西不该出现在用户的选项里」。
    """
    if name.startswith("$"):
        return True
    doc = getattr(b, "doc", "") or ""
    return doc.startswith("内部用")


def _重置模块状态():
    """每起一份新运行时（新一次执行）清掉标准库里「跨执行」的模块状态。

    M306：`宿主.接入` 声明的平台 / 能力与 `系统.当("错误")` 钩子不该从上一段
    源码漏到下一段（同进程多次执行是判据常态）。
    M307：`操控` 的触摸登记（区域 / 手势 / 当按下）与绑定表同理。
    """
    for 名 in ("宿主", "系统", "操控", "资源", "存档", "声音", "平台"):
        m = sys.modules.get(f"oracle.jishi.stdlib.{名}")
        if m is not None and hasattr(m, "_重置"):
            m._重置()


def new_builtins() -> dict[str, Any]:
    _重置模块状态()
    """返回一份全新的内建函数表（每个执行器实例一份）。"""
    return _装内建逃生口({
        "打印": _Builtin("打印", _b_print, "输出内容到屏幕"),
        "输入": _Builtin("输入", _b_input, "读取用户输入的一行文本"),
        "整数": _Builtin("整数", _b_int, "把值转成整数"),
        "小数": _Builtin("小数", _b_float, "把值转成小数"),
        "文本": _Builtin("文本", _b_str, "把值转成文本"),
        "精确": _Builtin(
            "精确", _b_exact,
            "精确(\"19.99\")：转成精确小数，金额/对账用它避开浮点误差"),
        "序数": _Builtin(
            "序数", _b_ordinal,
            '序数(字符)：取一个字符的 Unicode 码点，序数("中") 给 20013'),
        "字符": _Builtin(
            "字符", _b_char,
            "字符(码点)：由一个码点造出字符，字符(20013) 给「中」"
            "（与「序数」互为反函数）"),
        "打开": _Builtin(
            "打开", _b_open,
            "打开(路径, 模式=读)：返回文件对象，常配「用 … 为 f：」自动关闭"),
        "进入上下文": _Builtin(
            "进入上下文", _b_enter_context,
            "供「用 … 为」脱糖使用：有 进入 就调用，否则返回对象自身"),
        "退出上下文": _Builtin(
            "退出上下文", _b_exit_context,
            "供「用 … 为」脱糖使用：离开代码块时调用 退出 或 关闭"),
        "$造模块": _Builtin(
            "$造模块", _b_make_module,
            "内部用：把「用基石写的标准库」的导出字典包成模块对象（M52）"),
        "$造枚举": _Builtin(
            "$造枚举", _b_make_enum,
            "内部用：解析期脱糖出的带载荷枚举类型定义（M368）"),
        "长度": _Builtin("长度", _b_len, "取列表、文本等的长度"),
        "范围": _Builtin(
            "范围", _b_range,
            "生成一段整数序列（范围(5)、范围(1, 5)、范围(1, 5, 2)）"),
        "带下标": _Builtin(
            "带下标", _b_enumerate,
            "带下标(可迭代, 起始=0)：造 [下标, 元素] 对，"
            "遍历时想同时拿到序号就用它"),
        "配对": _Builtin(
            "配对", _b_zip,
            "配对(甲, 乙, …)：按位置把多个列表配成 [甲[i], 乙[i], …]，"
            "长度取最短的那个"),
        "二分查找": _Builtin(
            "二分查找", _b_bisect,
            "二分查找(有序列表, 目标, 起点=0, 终点=空, 键=空)：给下标，找不到给 -1"
            "（列表**必须已升序**，不检查；给了键就按**那个键**升序，键只作用于元素）"),
        "二分插入点": _Builtin(
            "二分插入点", _b_bisect_left,
            "二分插入点(有序列表, 目标, 起点=0, 终点=空, 键=空)：该插在第几个位置"
            "（相等取最左；配 列表.插入 维护有序表；键同 二分查找）"),
        "最大": _Builtin("最大", _b_max, "取列表中的最大值"),
        "最小": _Builtin("最小", _b_min, "取列表中的最小值"),
        "总和": _Builtin("总和", _b_sum, "求列表中所有数的和"),
        "类型": _Builtin("类型", _b_type, "查看值的类型"),
        # M224：`环境()` —— 跑在命令行还是页面（沙箱里 `导入 系统` 是被拒的，
        # 而这段代码可能在页面里跑；零副作用，所以做成全局内建）
        "环境": _Builtin("环境", _b_env, "环境()：\"命令行\" / \"页面\" / \"小游戏\"（M306 起第三值）"),
        # 位运算内建（M36）：0.4.1 M318 起已有 `& | ^ << >>` 运算符；
        # 内建仍保留（名字自解释、老代码不破、函数式写法 `位与(甲, 乙)` 照旧）
        "位与": _Builtin("位与", _b_bit_and, "位与(甲, 乙)：按位与，标志位/掩码用"),
        "位或": _Builtin("位或", _b_bit_or, "位或(甲, 乙)：按位或"),
        "位异或": _Builtin("位异或", _b_bit_xor, "位异或(甲, 乙)：按位异或"),
        "位取反": _Builtin("位取反", _b_bit_not, "位取反(甲)：按位取反，等价于 -甲 - 1"),
        "左移": _Builtin("左移", _b_shl, "左移(值, 位数)：值 × 2^位数"),
        "右移": _Builtin("右移", _b_shr, "右移(值, 位数)：值 ÷ 2^位数（向下取整）"),
        # M297 / A6：数「二进制里有几个 1」。以前 1024 位汉明距要预生成
        # 256 项位表再逐字节查表（见 D149）
        "位数": _Builtin(
            "位数", _b_popcount,
            "位数(整数)：二进制里有几个 1（popcount），只收非负整数"),
        "异或位数": _Builtin(
            "异或位数", _b_xor_popcount,
            "异或位数(甲, 乙)：两个整数的二进制有多少位不同（汉明距离）"),
        "反转": _Builtin("反转", _b_reverse, "反转列表或文本"),
        "断言": _Builtin(
            "断言", _b_assert,
            "断言(条件, 消息?)：条件不成立就报错，用来尽早发现「不该发生」"),
        # M297 / B15：调试时把值摊开看（`断言` 早就有，缺的是「看清结构」）
        "转储": _Builtin(
            "转储", _b_dump,
            "转储(值, 深度=3)：把值摊成多行文本（返回文本，不打印），"
            "嵌套容器按层缩进，超出深度显示 […]"),
        "是实例": _Builtin(
            "是实例", _b_isinstance,
            "是实例(值, 类)：判断值是不是这个类（或其子类）造出来的"),
        "超": _Builtin(
            "超", _b_super,
            "超()：在方法里调基类的同名方法，例如 超().初始化(名字)"),
        "集合": _Builtin(
            "集合", _b_set_ctor,
            "集合(可迭代)：去重造集合（保持首次出现的顺序）；集合() 造空集合"),
        "检查实参": _Builtin(
            "检查实参", _b_check_args,
            "内部用：按类型标注校验函数实参（由编译器在函数前导发射）"),
        # 文本插值脱糖的目标（M40）：**内部保留名**，不是给用户调的。
        # 名字带 `$` 是因为词法器不认这个字符、用户写不出来，因此永远不会被
        # `导入 文本` 这类用户代码遮蔽（原先脱糖成内建 `文本`，一句导入就打断
        # 所有 f-string）。与 parser.INTERP_TO_TEXT 是同一个名字。
        "$文本": _Builtin("$文本", _b_str, "内部用：文本插值里的值→文本"),
        "空": None,
        # 异常类型：既可 `抛出 值错误("…")`，也可 `捕获 值错误 为 e`
        **{name: ExcType(name, cls) for name, cls in EXCEPTION_TYPES.items()},
    })


def _装内建逃生口(d: dict) -> dict:
    """加上 `内建` 这个模块对象（M210 / F1）—— `内建.打开(...)` 直指内建。

    场景（磐石 IDE / 基石数据库 都撞过）：包的门面导出一个和**内建同名**的东西
    （`基石数据库` 导出 `打开`），于是 `打开("a.txt")` 拿到的是包的那个；想开文件
    就没词了。这里把内建表整份再包成一个模块对象：`内建.打开("a.txt")`。

    为什么包遮不住它：`内建` 只在**这里**装一次，包能遮蔽的是普通名字。
    ⚠️ 与 Rust 的 `lib.rs` 同名段、Node 的 `BUILTIN_ESCAPE` 同一套（判据盯着）。
    """
    表 = {k: v for k, v in d.items() if not k.startswith("$")}
    d["内建"] = Module("内建", 表)
    return d


# ---------------------------------------------------------------------------
# 异常：`抛出` 的规范化与 `捕获` 的匹配（M5a）
# ---------------------------------------------------------------------------

def make_exception(value: Any, *, line: Optional[int] = None,
                   col: Optional[int] = None,
                   filename: str = "<输入>",
                   cause: Optional[JishiError] = None) -> JishiError:
    """把 `抛出` 的值规范化成异常对象。

    - 已经是异常对象 → 原样抛出；
    - 异常类型（`值错误` 这类内建名）→ 造一个不带消息的实例；
    - 其他任意值 → 包装成「异常」，原值留在 `e.消息` 里。

    抛出点才补行列号，因此异常即使被捕获再抛出，位置也指向最新的抛出点。

    `cause`（M148）是**当前正在处理的异常**（没有就是 None）—— 由执行器在
    `抛出` 的那一刻查出来传进来。`make_exception` 只负责挂上去，并在两种
    情况下**不挂**：

    1. `cause is exc`：`捕获 为 e: 抛出 e`（原样重抛）不该把自己挂成自己的原因；
    2. 已经挂过了：`抛出 e` 之后再被包一层时，保留 e 原来的原因 ——
       否则「中间那层」会被自己盖掉，链就断了。
    """
    if isinstance(value, JishiError):
        exc = value
    elif isinstance(value, ExcType):
        exc = value.cls()
    else:
        exc = RunCustomError(_display(value))

    if exc.line is None:
        exc.line = line
        exc.col = col
    if not exc.filename or exc.filename == "<输入>":
        exc.filename = filename
    if cause is not None and cause is not exc and exc.cause is None:
        exc.cause = cause
    return exc


def exception_matches(exc: BaseException, cond: Any, *,
                      line: Optional[int] = None,
                      col: Optional[int] = None,
                      filename: str = "<输入>") -> bool:
    """`捕获 …` 是否接得住这个异常。

    - 不写条件（裸 `捕获:`）→ 全接；
    - 写异常类型 → 按 isinstance 匹配，基类抓得住子类
      （`异常` 最宽，`值错误` 只接值错误）。
    """
    if cond is None:
        return True
    if isinstance(cond, ExcType):
        return isinstance(exc, cond.cls)
    raise RunTypeError(
        f"「捕获」后面只能写异常类型（比如 类型错误、值错误），"
        f"不能写{type_name(cond)}",
        line=line, col=col, filename=filename)


def _display(v: Any) -> str:
    """值的中文显示（与 `打印` 一致的格式，用于包装抛出值的消息）。"""
    if v is None:
        return "空"
    if v is True:
        return "真"
    if v is False:
        return "假"
    if isinstance(v, str):
        return v
    return str(v)


# ---------------------------------------------------------------------------
# 名字查找（未定义时给中文报错与"你是不是想写"建议）
# ---------------------------------------------------------------------------

def lookup_name(name: str, pool, *, line=None, col=None,
                filename="<输入>"):
    """在名字池（可迭代对象）里查名字；查不到抛中文错误。"""
    if name in pool:
        return pool[name]
    hint = PY_NAME_HINT.get(name)
    if hint:
        raise SemanticNameError(f"找不到名字「{name}」", line=line, col=col,
                                filename=filename, hint=hint)
    import difflib
    matches = difflib.get_close_matches(name, list(pool), n=3, cutoff=0.5)
    if matches:
        hint = "你是不是想写「" + "」或「".join(matches) + "」？"
    raise SemanticNameError(f"找不到名字「{name}」", line=line, col=col,
                            filename=filename, hint=hint)


# ---------------------------------------------------------------------------
# 运算
# ---------------------------------------------------------------------------

#: 精确小数支持的二元运算（与普通数字一致）
_DECIMAL_OPS = ("+", "-", "*", "/", "//", "%", "**")


def _decimal_binop(op, left, right, *, line=None, col=None, filename="<输入>"):
    """至少一边是精确小数的二元运算：两边先转 Decimal，算完还是精确小数。"""
    if op not in _DECIMAL_OPS:
        raise RunTypeError(f"精确小数不支持「{op}」运算",
                           line=line, col=col, filename=filename)
    a = _to_decimal(left, line=line, col=col, filename=filename)
    b = _to_decimal(right, line=line, col=col, filename=filename)
    try:
        if op == "/" and b == 0:
            raise RunZeroDivisionError("", line=line, col=col,
                                       filename=filename)
        if op in ("//", "%") and b == 0:
            raise RunZeroDivisionError("", line=line, col=col,
                                       filename=filename)
        return JishiDecimal({
            "+": lambda: a + b,
            "-": lambda: a - b,
            "*": lambda: a * b,
            "/": lambda: a / b,
            "//": lambda: a // b,
            "%": lambda: a % b,
            "**": lambda: a ** b,
        }[op]())
    except JishiError:
        raise
    except Exception as e:
        raise translate_python_exception(e, line=line, col=col,
                                         filename=filename)


def _decimal_compare(op, left, right, *, line=None, col=None,
                     filename="<输入>"):
    """精确小数参与的比较：两边转 Decimal 再比（0.3 就是 0.3）。"""
    a = _to_decimal(left, line=line, col=col, filename=filename)
    b = _to_decimal(right, line=line, col=col, filename=filename)
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == "<":
        return a < b
    if op == ">":
        return a > b
    if op == "<=":
        return a <= b
    if op == ">=":
        return a >= b
    raise RunTypeError(f"精确小数不能做「{op}」比较",
                       line=line, col=col, filename=filename)


def apply_binop(op: str, left, right, *, line=None, col=None,
                filename="<输入>"):
    """二元运算（+ - * / // % ** 与 M318 的 & | ^ << >>）。"""
    # M318 位运算：只收整数（与内建 位与/左移 同一口径），负数按二补码。
    # ⚠️ 先于精确小数分支：精确小数做位运算应是「需要整数」，不该说
    #    「精确小数不支持「&」运算」—— 与内建 `位与(精确(1), 2)` 同口径。
    if op in ("&", "|", "^", "<<", ">>"):
        # 报错要带**运算符所在的行列**（与 Rust 宿主、内置报错渲染同形）；
        # `_as_bit_int` 自己不知道调用点，这里补上（缺了会丢源码行与 `^` 指示）。
        try:
            if op in ("&", "|", "^"):
                a = _as_bit_int(left, op)
                b = _as_bit_int(right, op)
                if op == "&":
                    return a & b
                if op == "|":
                    return a | b
                return a ^ b
            a = _as_bit_int(left, op)
            n = _as_shift_count(right, op)
            if op == "<<":
                return a << n
            return a >> n
        except JishiError as e:
            if e.line is None:
                e.line = line
                e.col = col
                e.filename = filename
            raise
    # 精确小数（M26.3）：任一边是它就走十进制运算。C VM 的整数/浮点快路径
    # 不认识这个宿主类型，会自动回落到这里，所以三执行器仍然一致。
    if isinstance(left, JishiDecimal) or isinstance(right, JishiDecimal):
        return _decimal_binop(op, left, right, line=line, col=col,
                              filename=filename)
    try:
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            if right == 0:
                raise RunZeroDivisionError("", line=line, col=col,
                                           filename=filename)
            return left / right
        if op == "//":
            if right == 0:
                raise RunZeroDivisionError("", line=line, col=col,
                                           filename=filename)
            return left // right
        if op == "%":
            if right == 0:
                raise RunZeroDivisionError("", line=line, col=col,
                                           filename=filename)
            return left % right
        if op == "**":
            return left ** right
    except JishiError:
        raise
    except Exception as e:
        # 🔴 **M242 / I2-①「值快照」**：类型错误的报错只说类型名（「文本」和「整数」
        # 不能相加），但人和模型更需要知道**这一次**是哪两个值。这里带上值。
        #
        # ⚠️ 为什么必须在这个位置：`_type_error_zh` 只收到 Python 的**异常消息字符串**
        # （里面只有类型名、没有值），拿不到 `left`/`right` —— 要带值只能在这里，
        # 我们手里正好有两个操作数。
        # ⚠️ **只对 `+` 做**：Rust 侧每个运算符是独立分支（`numeric_sub` /
        # `numeric_mul` …），只有 `+` 的兜底走 `add_type_msg`。全改要动七八个
        # 分支，而 `+` 恰恰是最常撞的那条 —— 先把这一条做齐，其余保持旧文案
        # （两边都旧，仍然一致）。
        if isinstance(e, TypeError) and op == "+":
            raise RunTypeError(
                f"{jishi_repr(left, top=False)} 和 {jishi_repr(right, top=False)} "
                f"不能做「{op}」运算",
                line=line, col=col, filename=filename,
                hint=f"左边是 {type_name(left)}、右边是 {type_name(right)}；"
                     f"基石不做隐式类型转换，要显式转成同一类型"
                     f"（`jishi 解释 E2002` 有完整说明）")
        raise translate_python_exception(e, line=line, col=col,
                                         filename=filename)
    raise RunError(f"不支持的运算符「{op}」", line=line, col=col,
                   filename=filename)


def apply_unary(op: str, v, *, line=None, col=None, filename="<输入>"):
    if op == "-":
        if isinstance(v, JishiDecimal):
            return JishiDecimal(-v.value)
        try:
            return -v
        except TypeError:
            raise RunTypeError(f"「{v}」不能取负号", line=line, col=col,
                               filename=filename)
    if op == "非":
        return not truthy(v)
    raise RunError(f"不支持的一元运算符「{op}」", line=line, col=col,
                   filename=filename)


def contains(container, item, *, line=None, col=None, filename="<输入>"):
    """成员测试（M23.2）：``item 在 container`` 的语义。

    支持列表（按值）、字典（按键）、文本（找子串），与 `列表.包含()`、
    `字典.包含()`、`文本.包含()` 完全一致——三者本来就是同一个 ``in``。
    其他类型给中文报错，并说清「什么才能做成员测试」。
    """
    try:
        return item in container
    except TypeError:
        raise RunTypeError(
            f"「{item}」不能在「{type_name(container)}」里找",
            line=line, col=col, filename=filename,
            hint="「在」只能用于列表、字典（按「键」找）、文本（找子串）")


def _identity_snapshot(value):
    """给「是/不是」用的同一性指纹。

    基石里 `是` 的语义定为**同一性判断**，与 Python 的 ``is`` 一致：
    - 空、真、假 是单例，只和自己同一；
    - 数字/文本按值比较（Python 对 int/str 有小整数缓存与驻留，
      若严格按 ``is`` 会给用户「有时真有时假」的随机感，故按值统一）；
    - 列表/字典/实例按对象身份（两个内容相同的列表不是同一个东西）。
    """
    if value is None or type(value) is bool:
        return ("单例", value)
    if isinstance(value, (int, float, str)):
        return ("值", type(value).__name__, value)
    if isinstance(value, (JishiBytes, JishiDecimal)):
        # 不可变的标量按值比：两串内容相同的字节就是「同一个」（M113）。
        # 与上面 数字/文本 同一条规矩；列表/字典/实例仍按对象身份。
        return ("值", type(value).__name__, value)
    return ("身份", id(value))


def apply_compare(op: str, left, right, *, line=None, col=None,
                  filename="<输入>"):
    # 精确小数（M26.3）：算术比较交给十进制做（混合 0.3 也能相等）。
    # 成员测试/同一性（在·不在·是·不是）不走这里——`精确("1") 在 [1]`
    # 应该按元素比较，而不是让「精确」拒绝参加。
    if op in ("==", "!=", "<", ">", "<=", ">=") and (
            isinstance(left, JishiDecimal) or isinstance(right,
                                                         JishiDecimal)):
        return _decimal_compare(op, left, right, line=line, col=col,
                                filename=filename)
    try:
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == "<":
            return left < right
        if op == ">":
            return left > right
        if op == "<=":
            return left <= right
        if op == ">=":
            return left >= right
        # 成员测试（M23.2）
        if op == "在":
            return contains(right, left, line=line, col=col, filename=filename)
        if op == "不在":
            return not contains(right, left, line=line, col=col,
                                filename=filename)
        # 同一性（M23.2）
        if op == "是":
            return _identity_snapshot(left) == _identity_snapshot(right)
        if op == "不是":
            return _identity_snapshot(left) != _identity_snapshot(right)
    except TypeError:
        # ⚠️ 用 `jishi_repr(top=True)` 而不是裸 f-string（R6.4）：裸的会漏出
        # `None`（英文！）—— 中文语言里的报错不该混英文；而且嵌套容器里的
        # 字符串会**丢掉引号**（`[['a']]` 显示成 `[[a]]`），与 `打印` 的
        # 口径也不一致。宿主侧（Node/Rust）照这个口径对齐。
        raise RunTypeError(
            f"不能比较「{jishi_repr(left, top=True)}」"
            f"和「{jishi_repr(right, top=True)}」",
            line=line, col=col, filename=filename)
    raise RunError(f"不支持的比较「{op}」", line=line, col=col,
                   filename=filename)


# ---------------------------------------------------------------------------
# 类与实例（M5b）
# ---------------------------------------------------------------------------

class JishiClass:
    """基石类（`类 狗:` 定义产生的对象）。

    methods 是「方法名 → 函数」；继承时复制基类方法表，子类可覆盖。
    class_vars 是类变量（M23.3）：写在类体里、所有实例共享的名字。
    """

    __slots__ = ("name", "methods", "base", "class_vars")

    def __init__(self, name: str, methods: dict[str, Any],
                 base: Optional["JishiClass"] = None,
                 class_vars: Optional[dict[str, Any]] = None):
        self.name = name
        self.base = base
        # 继承：合并基类方法表，子类同名方法覆盖
        merged: dict[str, Any] = {}
        if base is not None:
            merged.update(base.methods)
        merged.update(methods)
        self.methods = merged

        # 类变量同样合并基类的（浅拷贝，与方法的处理保持一致）。
        # 查找顺序与 Python 一致：实例字段 → 类变量（含基类）→ 方法。
        merged_vars: dict[str, Any] = {}
        if base is not None:
            merged_vars.update(base.class_vars)
        merged_vars.update(class_vars or {})
        self.class_vars = merged_vars

    def __repr__(self):
        return f"<类 {self.name}>"


class JishiSuper:
    """`超()` 的返回值（M23.4）：从**定义类**的基类起查方法，并绑定实例。

    查找从「定义类的基类」开始，而不是从实例的类开始——这是 Python
    `super()` 的关键语义：在 `狗` 的方法里写 `超()`，只会往 `动物` 及更上层
    找，不会又回到 `狗` 自己（否则就是自递归）。
    """

    __slots__ = ("instance", "defining", "line", "col", "filename")

    def __init__(self, instance: "JishiInstance", defining: "JishiClass",
                 line=None, col=None, filename="<输入>"):
        self.instance = instance
        self.defining = defining
        self.line = line
        self.col = col
        self.filename = filename

    def __repr__(self):
        return f"<超 {self.defining.name}>"


class JishiInstance:
    """基石类的实例（`新建 狗(...)` 产生）。

    fields 是「字段名 → 值」；方法从类里查（绑定实例作为「自身」首参）。
    """

    __slots__ = ("cls", "fields")

    def __init__(self, cls: JishiClass):
        self.cls = cls
        self.fields: dict[str, Any] = {}

    def __repr__(self):
        """自定义打印（M26.1）：类里定义了 ``文本(自身)`` 就用它的返回值。

        `打印(对象)` 与 `文本(对象)` 在三个执行器里都是走宿主的 `str()`，
        C VM 调内建也落在同一个 Python 内建上，所以只改这一处就三处一致。

        没定义 ``文本`` 时回落到 ``<类名 实例>``（保持既有行为）。
        """
        fn = self.cls.methods.get("文本")
        if fn is None:
            return f"<{self.cls.name} 实例>"
        result = fn(self)
        if not isinstance(result, str):
            raise RunTypeError(
                f"类「{self.cls.name}」的「文本」方法返回了"
                f"「{type_name(result)}」，要返回文本",
                hint="「文本」方法的返回值会被 打印/文本() 直接使用，"
                     "所以必须是文本，例如 返回 \"甲(\" + 文本(自身.x) + \")\"")
        return result

    def __iter__(self):
        """迭代协议（M24.1）：让自定义对象能直接用于 `遍历`。

        约定：类里定义 ``迭代(自身)``，返回一个可遍历的东西（列表、文本、
        集合、字典…）。三个执行器都走 Python 的 ``iter()``（C VM 的迭代
        封装 `_Iter` 也是 `iter(obj)`），所以只在这里实现一处即可。

        取不到迭代器时抛 ``TypeError``，由外层翻译成中文报错并提示
        「可以定义 迭代() 方法」；返回自身会无限递归，单独拦下。
        """
        fn = self.cls.methods.get("迭代")
        if fn is None:
            raise TypeError("not iterable")
        result = fn(self)
        if result is self:
            raise RunTypeError(
                f"类「{self.cls.name}」的「迭代」方法返回了实例自己，"
                f"这样会无限循环",
                hint="「迭代」应返回一个列表、文本或集合，不是自身")
        return iter(result)


# ---------------------------------------------------------------------------
# 记录类型（M320）
# ---------------------------------------------------------------------------

class JishiRecordClass:
    """记录类型（`记录 点：` 定义产生的对象，M320）。

    固定字段、值语义。字段顺序即声明顺序；`defaults` 与 `fields[n_required:]`
    对齐（默认值在定义处求值一次，和函数默认参数同一条规矩）。
    """

    __slots__ = ("name", "fields", "index", "n_required", "defaults")
    _jishi_type_name = "记录类型"

    def __init__(self, name: str, fields, n_required: int, defaults):
        self.name = name
        self.fields = tuple(fields)
        self.index = {f: i for i, f in enumerate(self.fields)}
        self.n_required = n_required
        self.defaults = tuple(defaults)

    def __repr__(self):
        return f"<记录类型 {self.name}>"


class JishiRecord:
    """记录值（不可变）。`==` 按类 + 字段值比；`是` 按对象身份。

    `values` 与 `cls.fields` 等长对齐。字段只读——要改就 `甲.改(字段 = 新值)`
    得到一个新记录。
    """

    __slots__ = ("cls", "values")

    def __init__(self, cls: JishiRecordClass, values):
        self.cls = cls
        self.values = tuple(values)

    def __repr__(self):
        parts = [f"{name}={jishi_repr(v)}"
                 for name, v in zip(self.cls.fields, self.values)]
        return f"{self.cls.name}({', '.join(parts)})"

    __str__ = __repr__

    def __eq__(self, other):
        if not isinstance(other, JishiRecord) or self.cls is not other.cls:
            return NotImplemented
        return all(a == b for a, b in zip(self.values, other.values))

    def __hash__(self):
        return hash((self.cls.name, self.cls.fields,
                     tuple(_record_field_hash(v) for v in self.values)))


def _record_field_hash(v) -> int:
    """记录做字典键时的字段哈希（与 `==` 一致；算不动的类型给常量 0）。

    ⚠️ 数字统一折算成 `Decimal` 再哈希：基石的 `==` 里 `精确("0.3") == 0.3`
    为真，若一边哈希原值、一边哈希 Decimal，相等的两个记录会落进不同桶。
    列表/字典这些可变字段参与 `==` 但不参与哈希（常量 0），保证"相等必同哈希"。
    """
    if isinstance(v, JishiRecord):
        return hash(v)
    if isinstance(v, JishiVariant):
        return hash(v)
    if v is None:
        return hash(("空",))
    if isinstance(v, bool):
        return hash(("数", decimal.Decimal(int(v))))
    if isinstance(v, int):
        return hash(("数", decimal.Decimal(v)))
    if isinstance(v, (float, JishiDecimal)):
        try:
            return hash(("数", _to_decimal(v)))
        except JishiError:
            # inf / nan：nan 不等于自己，给常量；inf 用自身的哈希
            return hash(("特", v)) if isinstance(v, float) and v == v else 0
    if isinstance(v, str):
        return hash(("文", v))
    if isinstance(v, JishiBytes):
        return hash(("字节", bytes(v.value)))
    if isinstance(v, bytes):
        return hash(("字节", v))
    return 0


class _RecordUpdater:
    """`甲.改(字段 = 新值)` 的绑定结果（M320）。"""

    __slots__ = ("record", "line", "col", "filename")
    _jishi_type_name = "方法"

    def __init__(self, record, line, col, filename):
        self.record = record
        self.line = line
        self.col = col
        self.filename = filename

    def __call__(self, *args, **kwargs):
        try:
            return record_update(self.record, list(args), kwargs,
                                 line=self.line, col=self.col,
                                 filename=self.filename)
        except JishiError as e:
            if e.filename == "<输入>" and self.filename:
                e.filename = self.filename
            if e.line is None and self.line is not None:
                e.line, e.col = self.line, self.col
            raise

    def __repr__(self):
        return "<方法 改>"


def _记录字段列表(cls: JishiRecordClass) -> str:
    return "、".join(cls.fields)


def make_record(cls: JishiRecordClass, args: list, kwargs: dict, *,
                line=None, col=None, filename="<输入>") -> JishiRecord:
    """构造记录值（位置参数按声明顺序 + 命名参数，可混用）。"""
    n = len(cls.fields)
    if len(args) > n:
        raise RunTypeError(
            f"记录「{cls.name}」只有 {n} 个字段，但传了 {len(args)} 个位置参数",
            line=line, col=col, filename=filename,
            hint=f"记录「{cls.name}」的字段：{_记录字段列表(cls)}")
    missing = object()
    values: list = list(args) + [missing] * (n - len(args))
    for k, v in kwargs.items():
        i = cls.index.get(k)
        if i is None:
            raise RunTypeError(
                f"记录「{cls.name}」没有字段「{k}」",
                line=line, col=col, filename=filename,
                hint=f"记录「{cls.name}」的字段：{_记录字段列表(cls)}")
        if values[i] is not missing:
            raise RunTypeError(
                f"字段「{k}」传了两次（位置参数和命名参数）",
                line=line, col=col, filename=filename,
                hint="每个字段只传一次：按顺序传位置参数，或者写 字段名 = 值")
        values[i] = v
    miss = [cls.fields[i] for i in range(cls.n_required)
            if values[i] is missing]
    if miss:
        raise RunTypeError(
            f"记录「{cls.name}」缺少必填字段：{'、'.join(miss)}",
            line=line, col=col, filename=filename,
            hint="没有默认值的字段必须传值（按顺序传，或写 字段名 = 值）")
    for i in range(cls.n_required, n):
        if values[i] is missing:
            values[i] = cls.defaults[i - cls.n_required]
    return JishiRecord(cls, values)


def record_update(rec: JishiRecord, args: list, kwargs: dict, *,
                  line=None, col=None, filename="<输入>") -> JishiRecord:
    """`甲.改(字段 = 新值)`：返回换了指定字段的新记录（原记录不动）。"""
    if args:
        raise RunTypeError(
            "「改」不收位置参数，要改哪个字段就写 字段名 = 新值",
            line=line, col=col, filename=filename,
            hint="例如：甲.改(行 = 2)")
    if not kwargs:
        raise RunTypeError(
            "「改」至少要写一个字段",
            line=line, col=col, filename=filename,
            hint="例如：甲.改(行 = 2)")
    cls = rec.cls
    values = list(rec.values)
    for k, v in kwargs.items():
        i = cls.index.get(k)
        if i is None:
            raise RunTypeError(
                f"记录「{cls.name}」没有字段「{k}」",
                line=line, col=col, filename=filename,
                hint=f"记录「{cls.name}」的字段：{_记录字段列表(cls)}")
        values[i] = v
    return JishiRecord(cls, values)


# ---------------------------------------------------------------------------
# 带载荷枚举（M368）：枚举类型 / 变体构造器 / 变体值
# ---------------------------------------------------------------------------

class JishiEnumClass:
    """带载荷枚举类型（`枚举 表达式：` 脱糖出的 `$造枚举(...)` 返回值）。

    `variants` 是 `[(变体名, (字段名…), {字段名: 下标}), …]`，顺序即声明顺序。
    `名字.变体` 取到构造器 `JishiVariantCtor`（可调用，造变体值）。
    """

    __slots__ = ("name", "variants", "index", "_ctors")
    _jishi_type_name = "枚举类型"

    def __init__(self, name, variants):
        self.name = name
        vs = []
        index = {}
        for i, (vname, fields) in enumerate(variants):
            findex = {f: j for j, f in enumerate(fields)}
            vs.append((vname, tuple(fields), findex))
            index[vname] = i
        self.variants = tuple(vs)
        self.index = index
        self._ctors = tuple(JishiVariantCtor(self, i) for i in range(len(vs)))

    def __repr__(self):
        return f"<枚举 {self.name}>"


class JishiVariantCtor:
    """`表达式.数字`：变体构造器（可调用，也是 `是实例(x, 表达式.数字)` 的判据）。"""

    __slots__ = ("enum", "idx")
    _jishi_type_name = "变体构造器"

    def __init__(self, enum, idx):
        self.enum = enum
        self.idx = idx

    @property
    def vname(self):
        return self.enum.variants[self.idx][0]

    @property
    def fields(self):
        return self.enum.variants[self.idx][1]

    def label(self):
        return f"{self.enum.name}.{self.vname}"

    def __repr__(self):
        return self.label()


def _变体字段提示(label, fields):
    if fields:
        return f"「{label}」的字段：{'、'.join(fields)}"
    return f"「{label}」没有字段（构造写 {label}()）"


class JishiVariant:
    """带载荷枚举的变体值：不可变、值语义（`==` 按枚举+变体+字段值比）。"""

    __slots__ = ("enum", "idx", "values")
    _jishi_type_name = "实例"

    def __init__(self, enum, idx, values):
        self.enum = enum
        self.idx = idx
        self.values = tuple(values)

    def label(self):
        return f"{self.enum.name}.{self.enum.variants[self.idx][0]}"

    def fields(self):
        return self.enum.variants[self.idx][1]

    def display(self):
        label = self.label()
        if not self.values:
            return f"{label}()"
        parts = ", ".join(jishi_repr(v) for v in self.values)
        return f"{label}({parts})"

    def __repr__(self):
        return self.display()

    __str__ = __repr__

    def __eq__(self, other):
        if not isinstance(other, JishiVariant):
            return NotImplemented
        if self.enum is not other.enum or self.idx != other.idx:
            return False
        return all(a == b for a, b in zip(self.values, other.values))

    def __hash__(self):
        fields = self.enum.variants[self.idx][1]
        return hash((self.enum.name, self.enum.variants[self.idx][0], fields,
                     tuple(_record_field_hash(v) for v in self.values)))


class _VariantUpdater:
    """`甲.改(字段 = 新值)` 的绑定结果（M368，与记录同名同风格）。"""

    __slots__ = ("variant", "line", "col", "filename")
    _jishi_type_name = "方法"

    def __init__(self, variant, line, col, filename):
        self.variant = variant
        self.line = line
        self.col = col
        self.filename = filename

    def __call__(self, *args, **kwargs):
        try:
            return variant_update(self.variant, list(args), kwargs,
                                  line=self.line, col=self.col,
                                  filename=self.filename)
        except JishiError as e:
            if e.filename == "<输入>" and self.filename:
                e.filename = self.filename
            if e.line is None and self.line is not None:
                e.line, e.col = self.line, self.col
            raise

    def __repr__(self):
        return "<方法 改>"


def make_variant(ctor: JishiVariantCtor, args: list, kwargs: dict, *,
                 line=None, col=None, filename="<输入>") -> JishiVariant:
    """构造枚举变体值（位置参数按声明顺序 + 命名参数，可混用）。"""
    enum = ctor.enum
    vname, fields, findex = enum.variants[ctor.idx]
    label = f"{enum.name}.{vname}"
    n = len(fields)
    if len(args) > n:
        raise RunTypeError(
            f"枚举变体「{label}」只有 {n} 个字段，但传了 {len(args)} 个位置参数",
            line=line, col=col, filename=filename,
            hint=_变体字段提示(label, fields))
    missing = object()
    values: list = list(args) + [missing] * (n - len(args))
    for k, v in kwargs.items():
        i = findex.get(k)
        if i is None:
            raise RunTypeError(
                f"枚举变体「{label}」没有字段「{k}」",
                line=line, col=col, filename=filename,
                hint=_变体字段提示(label, fields))
        if values[i] is not missing:
            raise RunTypeError(
                f"字段「{k}」传了两次（位置参数和命名参数）",
                line=line, col=col, filename=filename,
                hint="每个字段只传一次：按顺序传位置参数，或者写 字段名 = 值")
        values[i] = v
    miss = [fields[i] for i in range(n) if values[i] is missing]
    if miss:
        raise RunTypeError(
            f"枚举变体「{label}」缺少字段：{'、'.join(miss)}",
            line=line, col=col, filename=filename,
            hint="按声明顺序传值，或者写 字段名 = 值")
    return JishiVariant(enum, ctor.idx, values)


def variant_update(var: JishiVariant, args: list, kwargs: dict, *,
                   line=None, col=None, filename="<输入>") -> JishiVariant:
    """`甲.改(字段 = 新值)`：返回换了指定字段的新变体值（原值不动）。"""
    if args:
        raise RunTypeError(
            "「改」不收位置参数，要改哪个字段就写 字段名 = 新值",
            line=line, col=col, filename=filename,
            hint="例如：甲.改(行 = 2)")
    if not kwargs:
        raise RunTypeError(
            "「改」至少要写一个字段",
            line=line, col=col, filename=filename,
            hint="例如：甲.改(行 = 2)")
    enum = var.enum
    vname, fields, findex = enum.variants[var.idx]
    label = f"{enum.name}.{vname}"
    values = list(var.values)
    for k, v in kwargs.items():
        i = findex.get(k)
        if i is None:
            raise RunTypeError(
                f"枚举变体「{label}」没有字段「{k}」",
                line=line, col=col, filename=filename,
                hint=_变体字段提示(label, fields))
        values[i] = v
    return JishiVariant(enum, var.idx, values)


class _BoundUserMethod:
    """绑定到实例的方法：调用时把实例塞进第一个参数（「自身」）。"""

    __slots__ = ("fn", "instance", "name", "line", "col", "filename")

    #: 给 `类型()` 用的中文名（见 type_name 的钩子）。不写的话会漏出
    #: 内部类名 `_BoundUserMethod`，与另外两个宿主也不一致（M34）
    _jishi_type_name = "方法"

    def __init__(self, fn, instance, name, line, col, filename):
        self.fn = fn
        self.instance = instance
        self.name = name
        self.line = line
        self.col = col
        self.filename = filename

    def __call__(self, *args, **kwargs):
        try:
            return self.fn(self.instance, *args, **kwargs)
        except JishiError:
            raise
        except Exception as e:
            raise translate_python_exception(
                e, line=self.line, col=self.col, filename=self.filename)

    def __repr__(self):
        return f"<方法 {self.name}>"


# ---------------------------------------------------------------------------
# 属性 / 下标
# ---------------------------------------------------------------------------


#: 方法名 → 它属于哪个类型（M121）。首次用到时建好，之后直接查。
_方法归属表: dict | None = None

#: ⚠️ 顺序**固定**：同一个名字可能在多处出现，三个宿主必须给出同一个答案。
_方法归属顺序 = (
    ("列表", "LIST_METHODS"),
    ("字典", "DICT_METHODS"),
    ("文本", "STR_METHODS"),
    ("集合", "SET_METHODS"),
    ("文件", "FILE_METHODS"),
    ("小数", "DECIMAL_METHODS"),
)


def _找方法归属(名: str) -> str:
    """这个名字是不是某个对象类型的方法？是就返回类型名，否则空串。"""
    global _方法归属表
    if _方法归属表 is None:
        表: dict = {}
        for 类型, 变量名 in _方法归属顺序:
            for 方法 in globals()[变量名]:
                表.setdefault(方法, 类型)
        _方法归属表 = 表
    return _方法归属表.get(名, "")


#: M344（O-14）：`{模块: [函数名…]}` —— 报错提示要查「这个名字其实是**别的模块**
#: 的函数」（`路径.列出目录` ⇒ 它在 `文件` 里）。只读签名表，按需加载一次。
_模块函数表: Optional[dict[str, list[str]]] = None


def _跨模块归属(模块名: str, 名: str) -> str:
    """`名` 是不是**别的模块**的函数？是就返回那个模块名（按名字排序取第一个）。"""
    global _模块函数表
    if _模块函数表 is None:
        try:
            import json as _json
            from pathlib import Path as _P
            文件 = _P(__file__).with_name("data") / "stdlib_sigs.json"
            数据 = _json.loads(文件.read_text(encoding="utf-8"))
            _模块函数表 = {
                m["module"]: [f["name"] for f in m["functions"]]
                for m in 数据["stdlib"]
            }
        except Exception:                              # noqa: BLE001
            _模块函数表 = {}
    for 模块 in sorted(_模块函数表):
        if 模块 != 模块名 and 名 in _模块函数表[模块]:
            return 模块
    return ""


def _模块没有这个的提示(模块名: str, 函数们, 名: str) -> str:
    """`模块.名字` 找不到时，给一句**能照做**的话（M121 / M344）。

    三种情况，按优先级：

    1. 这个名字其实是某个类型的方法（`文本.去空白` / `容器.追加`）⇒ **点出来**。
       这是最坑的一类错：函数确实「存在」，只是不能这么调；
    2. **M344（O-14）**：它是**别的模块**的函数（`路径.列出目录` 实际在 `文件` 里）
       ⇒ 直接指路 `文件.列出目录(...)`，并列出本模块里名字相近的；
    3. 真的没有 ⇒ 有相近的就点出来，最后把模块里**有的**列出来
       （排好序，三宿主才逐字一致）。
    """
    归属 = _找方法归属(名)
    if 归属:
        # ⚠️ 这里**不用 `**粗体**`**：报错是打到终端的，Markdown 语法会原样显示成星号。
        return (f"「{名}」是{归属}的方法，不是模块函数 —— "
                f"要写在值后面：`你的{归属}.{名}(...)`")
    全部 = sorted(x for x in 函数们 if not str(x).startswith("_"))
    if not 全部:
        return ""
    相近 = [x for x in 全部 if x != 名 and (x in 名 or 名 in x)][:5]
    他模块 = _跨模块归属(模块名, 名)
    if 他模块:
        句 = f"「{名}」是模块「{他模块}」的函数：`{他模块}.{名}(...)`"
        if 相近:
            句 += f"；模块「{模块名}」里有相近的：{'、'.join(相近)}"
        return 句
    头 = "、".join(全部[:20])
    尾 = f" 等 {len(全部)} 个" if len(全部) > 20 else ""
    基 = f"模块「{模块名}」里有：{头}{尾}"
    if 相近:
        return f"{基}；相近的有：{'、'.join(相近)}"
    return 基


def get_attr(obj, attr, *, line=None, col=None, filename="<输入>"):
    """属性/方法访问：模块 → 基石中文方法 → Python 公开属性。"""
    if isinstance(obj, JishiSuper):
        # 超()（M23.4）：从定义类的**基类**起找，方法绑定实例。
        base = obj.defining.base
        if base is None:
            raise RunTypeError(
                f"类「{obj.defining.name}」没有基类，"
                f"用不了「超()」——它用来调基类的方法",
                line=line or obj.line, col=col or obj.col,
                filename=filename)
        if attr in base.methods:
            return _BoundUserMethod(base.methods[attr], obj.instance, attr,
                                    line or obj.line, col or obj.col, filename)
        if attr in base.class_vars:
            return base.class_vars[attr]
        raise RunTypeError(
            f"基类「{base.name}」里没有「{attr}」",
            line=line or obj.line, col=col or obj.col, filename=filename,
            hint=f"基类「{base.name}」的方法：{'、'.join(sorted(base.methods))}")
    if isinstance(obj, Module):
        if attr in obj.attrs:
            v = obj.attrs[attr]
            # 给标准库函数打个「模块.函数」标记（R6.4）：`call_value` 里拿到的
            # 只是一个**裸函数**，没有模块信息，没法查签名做参数个数检查。
            # ⚠️ 同一个函数可能被两个模块共用（`时间.星期名` 与 `日期.星期名`）——
            # 那也无妨：报错只用**短名**（`rsplit(".")[-1]`），第一个标记就够。
            if callable(v) and not hasattr(v, "_jishi_qualified"):
                try:
                    v._jishi_qualified = f"{obj.name}.{attr}"
                except (AttributeError, TypeError):   # 有些内建不支持设属性
                    pass
            return v
        raise SemanticFuncError(
            f"模块「{obj.name}」里没有「{attr}」", line=line, col=col,
            filename=filename,
            hint=_模块没有这个的提示(obj.name, obj.attrs.keys(), attr))
    if isinstance(obj, JishiInstance):
        # 实例字段优先，其次类变量（含基类），最后类方法（绑定实例）
        if attr in obj.fields:
            return obj.fields[attr]
        if attr in obj.cls.class_vars:
            return obj.cls.class_vars[attr]
        if attr in obj.cls.methods:
            return _BoundUserMethod(obj.cls.methods[attr], obj, attr,
                                    line, col, filename)
        hint = f"类「{obj.cls.name}」没有字段或方法「{attr}」"
        raise RunTypeError(f"「{type_name(obj)}」没有属性「{attr}」",
                           line=line, col=col, filename=filename, hint=hint)
    if isinstance(obj, JishiClass):
        if attr in obj.class_vars:
            return obj.class_vars[attr]        # 类变量（M23.3）
        if attr in obj.methods:
            return obj.methods[attr]   # 类上的方法（未绑定，调用时需传实例）
        hint = f"类「{obj.name}」的方法：{'、'.join(sorted(obj.methods))}"
        raise RunTypeError(f"「类 {obj.name}」没有方法「{attr}」",
                           line=line, col=col, filename=filename, hint=hint)
    if isinstance(obj, JishiRecord):
        idx = obj.cls.index.get(attr)
        if idx is not None:
            return obj.values[idx]
        if attr == "改":
            return _RecordUpdater(obj, line, col, filename)
        raise RunTypeError(
            f"记录「{obj.cls.name}」没有字段「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"记录「{obj.cls.name}」的字段：{_记录字段列表(obj.cls)}")
    if isinstance(obj, JishiRecordClass):
        raise RunTypeError(
            f"记录类型「{obj.name}」没有属性「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"造一个记录：{obj.name}(…)，字段在记录值上读（甲.字段名）")
    if isinstance(obj, JishiEnumClass):
        idx = obj.index.get(attr)
        if idx is not None:
            return obj._ctors[idx]
        names = "、".join(v[0] for v in obj.variants)
        raise RunTypeError(
            f"枚举「{obj.name}」没有变体「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"枚举「{obj.name}」的变体：{names}")
    if isinstance(obj, JishiVariant):
        fields = obj.fields()
        idx = fields.index(attr) if attr in fields else -1
        if idx >= 0:
            return obj.values[idx]
        if attr == "改":
            return _VariantUpdater(obj, line, col, filename)
        label = obj.label()
        raise RunTypeError(
            f"枚举变体「{label}」没有字段「{attr}」",
            line=line, col=col, filename=filename,
            hint=_变体字段提示(label, fields))
    if isinstance(obj, JishiVariantCtor):
        raise RunTypeError(
            f"变体构造器「{obj.label()}」没有属性「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"构造变体值：{obj.label()}(…)，字段在变体值上读（甲.字段名）")
    table = method_table(obj)
    if table is not None and attr in table:
        impl = table[attr]
        return _BoundMethod(impl, obj, attr, line, col, filename)
    if not attr.startswith("_"):
        try:
            return getattr(obj, attr)
        except AttributeError:
            pass
    if table is not None:
        hint = f"可用的方法：{'、'.join(sorted(table))}"
        title = f"「{type_name(obj)}」没有方法「{attr}」"
        # 🔴 M235（D10）：`.` 在基石里是**方法引用**，不是属性读取 —— 所以
        # `字典.甲` 一定落到这条报错。不补这句提示的话，用户（写框架的尤其多）
        # 只会看到「没有方法「甲」」，以为是拼写问题，永远想不到该用下标。
        # ⚠️ 与 Rust 侧 `dict_method` 的 hint **逐字相同**（`test_m235` 对拍盯着）。
        if isinstance(obj, dict):
            hint += ("。`.` 在这里是方法不是字段：读字段用下标 `字典[\"键\"]`；"
                     "不确定键在不在就用 `字典.获取(键, 默认值)`（读）或 `.包含(键)`（判）")
    else:
        hint = _attr_hint(obj, attr)
        title = f"「{type_name(obj)}」没有属性「{attr}」"
    raise RunTypeError(title, line=line, col=col, filename=filename, hint=hint)


def 遮蔽模块提示(名字: str, 属性: str, 类型: str) -> str:
    """M334：局部变量遮住同名标准库模块时，给 E2002 追的一句点名提示。

    `导入 字体` 之后 `遍历 字体 在 字体们：字体.打开(...)` 里 `字体` 是局部
    文本值 —— 原来只报「「文本」没有方法「打开」」。三个执行器与 Rust 树遍历
    用**同一句话**（逐字对齐）。
    """
    return (f"局部变量「{名字}」遮住了模块「{名字}」：这里 `{名字}.{属性}` "
            f"访问的是局部变量（{类型}），不是模块。给局部换个名字（如「项」），"
            f"或给模块起别名：`导入 {名字} 为 {名字}库`")


def _追加阴影提示(e: JishiError, 名字: str, 属性: str, 类型: str) -> None:
    """把遮蔽提示接到已有 hint 后面（不改消息正文；渲染两行提示）。"""
    新 = 遮蔽模块提示(名字, 属性, 类型)
    if e.hint:
        e.hint = f"{e.hint}\n{新}"
    else:
        e.hint = 新


def set_attr(obj, attr, value, *, line=None, col=None,
             filename="<输入>"):
    if isinstance(obj, Module):
        obj.attrs[attr] = value
        return
    if isinstance(obj, JishiInstance):
        obj.fields[attr] = value
        return
    if isinstance(obj, JishiClass):
        # 类变量（M23.3）：`类名.计数 = 5`。写在类自己的类变量表里，
        # 不影响已造出来的实例字段。
        obj.class_vars[attr] = value
        return
    if isinstance(obj, JishiRecord):
        raise RunTypeError(
            f"记录「{obj.cls.name}」不可变，不能改字段「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"要改字段用 甲.改({attr} = 新值) 生成一个新记录")
    if isinstance(obj, JishiVariant):
        raise RunTypeError(
            f"枚举值「{obj.label()}」不可变，不能改字段「{attr}」",
            line=line, col=col, filename=filename,
            hint=f"要改字段用 甲.改({attr} = 新值) 生成一个新值")
    if isinstance(obj, JishiEnumClass):
        raise RunTypeError(
            f"枚举类型「{obj.name}」不可改，不能给变体「{attr}」赋值",
            line=line, col=col, filename=filename,
            hint=f"变体由声明固定，构造写 名字.变体(…)")
    raise RunTypeError(f"不能给「{obj}」的属性「{attr}」赋值",
                       line=line, col=col, filename=filename)


def get_item(obj, index, *, line=None, col=None, filename="<输入>"):
    if isinstance(index, slice) and not isinstance(obj, (list, tuple, str,
                                                        JishiBytes)):
        # 字典等类型不支持切片：报清楚「什么才能切片」，别漏出
        # `unhashable type: 'slice'` 这种英文（M30，与两个宿主一致）
        raise RunTypeError(
            f"「{type_name(obj)}」不能切片，切片需要列表、文本或字节",
            line=line, col=col, filename=filename)
    try:
        return obj[index]
    except (IndexError, KeyError, TypeError) as e:
        raise translate_python_exception(e, line=line, col=col,
                                         filename=filename)


def make_slice(start, stop, step, *, line=None, col=None,
               filename="<输入>"):
    """构造切片（M18.1）：`列表[起:止:步长]` 的三个分量转成 Python slice。

    分量可以是 None（省略），也可以是整数或空（表示不指定）。
    """
    def _norm(v):
        # 空/None → None；其它值原样（整数、表达式结果）
        if v is None:
            return None
        return v
    step = _norm(step)
    if step == 0:
        # 先拦下：Python 的原文是英文 `slice step cannot be zero`（M30）
        raise RunValueError("切片的步长不能为 0",
                            line=line, col=col, filename=filename)
    return slice(_norm(start), _norm(stop), step)


def set_item(obj, index, value, *, line=None, col=None,
             filename="<输入>"):
    try:
        obj[index] = value
    except (IndexError, KeyError, TypeError, ValueError) as e:
        # ValueError：切片赋值长度不匹配（`d[::2] = [1,2]` 而目标有 3 个位置），
        # 不接住的话会漏成英文报错。
        raise translate_python_exception(e, line=line, col=col,
                                         filename=filename)


def _attr_hint(obj: Any, attr: str) -> str:
    names = [n for n in dir(obj) if not n.startswith("_") and n.isidentifier()]
    if not names:
        return ""
    shown = "、".join(names[:8]) + ("…" if len(names) > 8 else "")
    return f"可用的属性或方法：{shown}"


class _BoundMethod:
    """基石对象方法的绑定结果（如「列表.追加」）。

    记录取属性时的行列，报错位置与树遍历解释器保持一致。
    """

    __slots__ = ("impl", "obj", "name", "line", "col", "filename")

    #: 同上：别把 `_BoundMethod` 漏给用户（M34）
    _jishi_type_name = "内建方法"

    def __init__(self, impl, obj, name, line, col, filename):
        self.impl = impl
        self.obj = obj
        self.name = name
        self.line = line
        self.col = col
        self.filename = filename

    def __call__(self, *args, **kwargs):
        # M370：内建方法不支持命名参数（与 Rust `reject_kwargs("这个方法", …)` 同句）。
        # 以前这里没有 `**kwargs`，直接漏出 Python 的
        # `_BoundMethod.__call__() got an unexpected keyword argument '值'`。
        if kwargs:
            raise RunTypeError(
                f"这个方法暂不支持命名参数（{'、'.join(kwargs)}）—— 请改用位置参数")
        try:
            return self.impl(self.obj, list(args), self)
        except JishiError as e:
            # ⚠️ **补上文件名与位置**（R6.3）：方法实现（`_m_*`）是在
            # `_need_args` 那种小工具里直接造错误的，它们手里只有 `node`，
            # **没有 filename** —— 于是 `a.追加()` 这种报错的方框里印的是
            # `<输入>` 而不是真实文件名（同一个错误在 CLI 上看着莫名其妙）。
            # 位置同理：绑定时记下的行列（`self.line/col`）比 node 里的更全。
            # 只补**默认值**，已经给过的不动。
            if e.filename == "<输入>" and self.filename:
                e.filename = self.filename
            if e.line is None and self.line is not None:
                e.line = self.line
                e.col = self.col
            raise
        except Exception as e:
            raise translate_python_exception(
                e, line=self.line, col=self.col, filename=self.filename)

    def __repr__(self):
        return f"<方法 {self.name}>"


# ---------------------------------------------------------------------------
# 调用
# ---------------------------------------------------------------------------

def _stdlib_arity(fn):
    """标准库函数的 `(位置参数名, 必填个数, 是否变参)`（R6.4）。

    ⚠️ Python 侧的标准库就是**真 Python 函数**，所以这里直接反射签名 ——
    **不需要**那份由 `tools/gen_stdlib_sigs.py` 生成的表（两个宿主没有反射，
    才需要生成物）。**事实源仍然是函数本身**，两边不会漂。
    """
    import inspect
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    pos_names: list[str] = []
    n_req = 0
    star = False
    for p in sig.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            pos_names.append(p.name)
            if p.default is p.empty:
                n_req += 1
        elif p.kind is p.VAR_POSITIONAL:
            star = True
    return pos_names, n_req, star


def check_stdlib_arity(qualified: str, fn, args, kwargs=None, *, line=None,
                       col=None, filename: str = "<输入>") -> None:
    """标准库函数的**参数个数**检查 —— 文案与两个宿主**逐字对齐**（R6.4）。

    ⚠️ 为什么要有它：标准库是真 Python 函数，原先靠 Python 自己抛 `TypeError`、
    再由 `_type_error_zh` 翻译。但 Python 的「少给」原文只说了缺几个
    （`missing 1 required positional argument`）—— **拿不到「一共传了几个」**，
    于是同一件事在三个 Python 执行器上给「缺少 1 个必填参数」、
    在两个宿主上给「需要 1 个参数，但传了 0 个」。**改成主动检查之后三处一致。**

    ⚠️ **命名参数要分情况算**（这条踩过两次，被 `test_bridge.py` /
    `test_m25_varargs.py` / `test_m51_consistency.py` 各抓一次）：

    * `文本.截断("很长的话", 宽度=6)` —— `宽度` 是 **positional-or-keyword**，
      按名字传**等价于**按位置传 ⇒ **算进个数**（否则会误报「只传了 1 个」）；
    * `json.dumps(对象, 缩进=2)` —— `缩进` 是 **keyword-only**，
      **落不到位置参数上** ⇒ **不算**（算进去就成「传了 2 个、只要 1 个」）。

    所以判据是「这个命名参数的名字**在不在位置参数表里**」。

    ⚠️ 变参函数（`路径.连接(*部分)`）**没有上限** —— 这条要认，否则会把
    合法的调用拦下来（比不检查更糟）。
    """
    info = _stdlib_arity(fn)
    if info is None:
        return
    pos_names, n_req, star = info
    n_pos = len(pos_names)
    nargs = len(args) + sum(1 for k in (kwargs or {}) if k in pos_names)
    if nargs >= n_req and (star or nargs <= n_pos):
        return
    short = qualified.rsplit(".", 1)[-1]
    want = f"{n_req} 个" if n_req == n_pos else f"{n_req} 到 {n_pos} 个"
    raise RunTypeError(
        f"函数「{short}」需要 {want}参数，但传了 {nargs} 个",
        line=line, col=col, filename=filename)


def _map_stdlib_kwargs(qualified: str, fn, args, kwargs, *, line=None,
                       col=None, filename: str = "<输入>"):
    """把标准库函数的命名参数映射回位置参数（M370，与 Rust `map_kwargs` 同算法）。

    以前 Python 宿主把 kwargs 直接转给真 Python 函数 —— 未知参数名/重复给值/
    跳过中间可选参数漏出的是英文 `TypeError`，与 Rust 宿主的中文文案对不上。
    这里按函数自己的签名（与 Rust 的 `stdlib_sigs` 同一事实源）映射，四种错误
    逐字照 Rust；返回 `(位置实参, 仅关键字实参)`。
    """
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        # 拿不到签名：不猜，原样传（宁可漏报也不误拦）
        return args, kwargs
    pos_params = []
    kwonly = []
    vararg = False
    has_varkw = False
    for p in sig.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            pos_params.append(p)
        elif p.kind is p.KEYWORD_ONLY:
            kwonly.append(p)
        elif p.kind is p.VAR_POSITIONAL:
            vararg = True
        elif p.kind is p.VAR_KEYWORD:
            has_varkw = True
    all_names = [p.name for p in pos_params] + [p.name for p in kwonly]
    # 必填：位置段里没有默认值的（与 `tools/gen_stdlib_sigs.py` 的 required 同口径）
    required = 0
    for p in pos_params:
        if p.default is p.empty:
            required += 1
    if not vararg and len(args) > len(pos_params):
        raise RunTypeError(
            f"函数「{qualified}」最多接受 {len(pos_params)} 个参数，但传了 {len(args)} 个",
            line=line, col=col, filename=filename)
    slots = [None] * len(pos_params)
    for i, v in enumerate(args):
        if i >= len(slots):
            break
        slots[i] = v
    kw_slots = {}
    for k, v in (kwargs or {}).items():
        if k in all_names:
            if k in kw_slots:
                raise RunTypeError(
                    f"函数「{qualified}」的参数「{k}」被给了两次",
                    line=line, col=col, filename=filename)
            kw_slots[k] = v
            if k in [p.name for p in pos_params]:
                i = [p.name for p in pos_params].index(k)
                if slots[i] is not None:
                    raise RunTypeError(
                        f"函数「{qualified}」的参数「{k}」被给了两次",
                        line=line, col=col, filename=filename)
                slots[i] = v
        elif has_varkw:
            kw_slots[k] = v
        else:
            raise RunTypeError(
                f"函数「{qualified}」没有名为「{k}」的参数（可用："
                f"{'、'.join(all_names) if all_names else '无'}）",
                line=line, col=col, filename=filename)
    for i in range(required):
        if slots[i] is None:
            raise RunTypeError(
                f"函数「{qualified}」缺少必填参数「{pos_params[i].name}」",
                line=line, col=col, filename=filename)
    # 尾部空缺截掉（让 Python 实现自己的默认值生效）；中间有洞 ⇒ 明确报错
    n = len(slots)
    while n > 0 and slots[n - 1] is None:
        n -= 1
    for i in range(n):
        if slots[i] is None:
            nm = pos_params[i].name
            raise RunTypeError(
                f"函数「{qualified}」的命名参数跳过了「{nm}」（它没有给值），"
                f"而宿主是按位置调用的、中间不能留空 —— 请把「{nm}」也补上，"
                f"或全部改用位置参数",
                line=line, col=col, filename=filename)
    extra_pos = list(args[len(pos_params):]) if vararg else []
    out_kw = {p.name: kw_slots[p.name] for p in kwonly if p.name in kw_slots}
    if has_varkw:
        for k, v in kw_slots.items():
            if k not in all_names:
                out_kw[k] = v
    return list(slots[:n]) + extra_pos, out_kw


def call_value(fn, args, kwargs=None, *, line=None, col=None,
               filename="<输入>"):
    """调用一个非基石函数的可调用对象（内建 / 标准库 / Python 桥接）。"""
    if isinstance(fn, _Builtin):
        # ⚠️ 参数个数**先在这里查**：下面立刻把 `_Builtin` 拆成裸函数，拆完就
        # 绕过 `_Builtin.__call__` 了（M55：只改 `__call__` 会毫无效果）。
        # M370：内建拒绝命名参数（与 Rust 同句；不静默丢、不翻英文）。
        if kwargs:
            raise RunTypeError(
                f"「{fn.name}」暂不支持命名参数（{'、'.join(kwargs)}）—— 请改用位置参数",
                line=line, col=col, filename=filename)
        fn.check_arity(len(args))
        fn = fn.fn
    if isinstance(fn, Module):
        raise SemanticFuncError(
            f"模块「{fn.name}」不能直接调用，要用「{fn.name}.函数名(...)」",
            line=line, col=col, filename=filename,
            # M152：光说「不能直接调用」还不够 —— `导入 文本` 之后写 `文本(123)`
            # 的人其实是想用**内建转换函数**，得告诉他别名导入这条路。
            hint=f"模块名后面要接 `.函数名`；如果这个模块名原本是个内建函数"
                 f"（比如 `文本`），用别名导入：导入 文本 为 文本库")
    if isinstance(fn, JishiClass):
        # 实例化：新建 类(...) → 造实例，若定义了「初始化」则调用构造方法
        return make_instance(fn, args, kwargs or {}, line=line, col=col,
                             filename=filename)
    if isinstance(fn, JishiRecordClass):
        # 记录构造（M320）：位置参数按声明顺序 + 命名参数
        return make_record(fn, args, kwargs or {}, line=line, col=col,
                           filename=filename)
    if isinstance(fn, JishiVariantCtor):
        # 枚举变体构造（M368）
        return make_variant(fn, args, kwargs or {}, line=line, col=col,
                            filename=filename)
    if callable(fn):
        # ⚠️ **标准库函数的参数个数先在这里查**（R6.4）：标准库是真 Python 函数，
        # 光靠 Python 的 `TypeError` 翻不出「一共传了几个」（见 `check_stdlib_arity`）。
        # 标记是取属性时打的（`get_attr` 的模块分支）。
        qualified = getattr(fn, "_jishi_qualified", None)
        if qualified is not None:
            if kwargs:
                args, kwargs = _map_stdlib_kwargs(
                    qualified, fn, args, kwargs,
                    line=line, col=col, filename=filename)
            else:
                check_stdlib_arity(qualified, fn, args, None,
                                   line=line, col=col, filename=filename)
        try:
            return fn(*args, **(kwargs or {}))
        except JishiError as e:
            # 内建/标准库抛的中文错误常常不带行列（它们不知道调用点在哪），
            # 这里补上调用位置，报错才能指回用户写的那一行（M23.1）。
            if e.line is None and line is not None:
                e.line = line
                e.col = col
                if not e.filename or e.filename == "<输入>":
                    e.filename = filename
            raise
        except Exception as e:
            raise translate_python_exception(e, line=line, col=col,
                                             filename=filename)
    raise RunNotCallableError(f"「{fn}」不能调用", line=line, col=col,
                              filename=filename,
                              hint="只有函数或带括号的对象才能调用")


def make_instance(cls: JishiClass, args: list, kwargs: dict, *,
                  line=None, col=None, filename="<输入>") -> JishiInstance:
    """造一个类实例，并调用「初始化」构造方法（若定义了）。"""
    inst = JishiInstance(cls)
    init = cls.methods.get("初始化")
    if init is not None:
        try:
            init(inst, *args, **kwargs)
        except JishiError as e:
            # ⚠️ **参数绑定的错要带「调用点」**（R6.7）：`甲()` 写在哪一行，
            # 与 VM / C VM / 两个宿主报的**是同一处**。
            #
            # 树遍历的类构造走这条共享路径，而下面那个 `init` 是普通函数对象、
            # 拿不到「谁在调用它」——所以位置只能由这里补。
            # ⚠️ 只补**还没填的**：VM / C VM 那条路上 `init` 是字节码函数，
            # 它自己已经带了更准的位置，不许被覆盖。
            # M370：文件名也补上 —— 以前构造参数错报 `<输入>:4:8`，而 Rust 宿主
            # 报真实文件名（同一个错两宿主看起来像两个来源）。
            if e.line is None and line:
                e.line, e.col = line, col
            if (not e.filename or e.filename == "<输入>") and filename:
                e.filename = filename
            raise
    elif args or kwargs:
        raise RunTypeError(
            f"类「{cls.name}」没有构造方法「初始化」，不能传参数",
            line=line, col=col, filename=filename)
    return inst


# ---------------------------------------------------------------------------
# 容器构造
# ---------------------------------------------------------------------------

def unpack_values(value, n: int, star_index=None, *, line=None, col=None,
                  filename="<输入>"):
    """解包赋值的共享语义（树遍历 / 字节码 VM / C 宿主回调三处共用）。

    右值必须是列表、元组、集合或文本（含 Python 桥接返回的 tuple）。

    - 无星号（`star_index is None`）：长度必须**精确匹配** n；
    - 有星号（M25，`令 甲, *余 = …`）：位置 ``star_index`` 收集「其余」成
      列表（可以为空），其余 n-1 个位置取首尾对应的单个元素，
      因此要求长度 >= n - 1。

    返回长度为 n 的列表，第 ``star_index`` 项是列表。
    """
    if not isinstance(value, (list, tuple, str, JishiSet)):
        raise RunTypeError(
            f"解包赋值需要列表，得到了「{type_name(value)}」",
            line=line, col=col, filename=filename,
            hint="列表、文本、集合都能解包（字典解出来的是键）")
    if isinstance(value, dict):
        seq = list(value.keys())
    else:
        seq = list(value)
    if star_index is None:
        if len(seq) != n:
            raise RunValueError(
                f"解包需要 {n} 个值，实际有 {len(seq)} 个",
                line=line, col=col, filename=filename,
                hint="想「收剩下的」可以写「*余」，例如 令 甲, *余 = 列表")
        return seq

    # 带星号：星号前有 star_index 个固定元素，星号后有 n-1-star_index 个
    nhead = star_index
    ntail = n - 1 - star_index
    if len(seq) < nhead + ntail:
        raise RunValueError(
            f"解包至少需要 {nhead + ntail} 个值，实际有 {len(seq)} 个",
            line=line, col=col, filename=filename)
    head = seq[:nhead]
    tail = seq[len(seq) - ntail:] if ntail > 0 else []
    middle = seq[nhead:len(seq) - ntail] if ntail > 0 else seq[nhead:]
    return head + [middle] + tail


def build_dict(pairs, *, line=None, col=None, filename="<输入>"):
    """pairs 为 [(键, 值), ...]。"""
    out = {}
    for k, v in pairs:
        try:
            hash(k)
        except TypeError:
            raise RunTypeError(f"「{k}」不能作为字典的键", line=line, col=col,
                               filename=filename)
        out[k] = v
    return out


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 导入守卫（M9.1 沙箱）：沙箱运行器设置此回调，do_import 在真正导入前先询问。
# 回调签名 guard(name, from_python, line, col, filename) -> None；
# 拒绝时自行 raise（JishiError）。
# ---------------------------------------------------------------------------

_IMPORT_GUARD = None


def do_import(name: str, from_python: bool = False, from_local: bool = False,
              *, line=None, col=None, filename="<输入>",
              alias: Optional[str] = None) -> Module:
    if _IMPORT_GUARD is not None:
        _IMPORT_GUARD(name, from_python, from_local, line, col, filename)
    if from_local:
        return _import_local_package(name, line=line, col=col,
                                     filename=filename)
    if from_python:
        return _import_python(name, line=line, col=col, filename=filename)
    # M52：「用基石写的」标准库模块**不在这里加载** —— 它们在编译期就被
    # `jishilib.expand` 展开成了普通的函数调用（见那个模块的文档）。
    # 走到这里只有两种情况：该模块还没搬进基石库层，或者是动态拼出来的导入
    # （`执行("导入 统计")` 那种）—— 那就照旧回落宿主层的 Python 实现。
    # 🔴 **M335**：同一次执行里 `导入 X` 返回**同一个模块对象**（按名字缓存在
    #    执行器上：`_基石库模块缓存` / `_宿主模块缓存` 分开，免得本地包 /
    #    宿主层 / 基石库层撞名混成一份）。此前每次 `导入 数据库` 都会跑一遍
    #    外壳函数、拿到一张新的句柄表 —— 包内与脚本的 `数据库` 互不相认（N13）。
    基石库缓存 = _当前缓存("_基石库模块缓存")
    if 基石库缓存 is not None and name in 基石库缓存:
        mod = 基石库缓存[name]
        if alias is None:
            _warn_shadow_builtin(name)
        return mod
    宿主缓存 = _当前缓存("_宿主模块缓存")
    if 宿主缓存 is not None and name in 宿主缓存:
        mod = 宿主缓存[name]
        if alias is None:
            _warn_shadow_builtin(name)
        return mod
    try:
        mod = importlib.import_module(f"oracle.jishi.stdlib.{name}")
    except ImportError:
        # 🔴 M202b：宿主层没有这份 `.py`，但**基石库层有 `.jsh`** ⇒ 在这里现加载。
        #
        # 正常路径上 `.jsh` 模块是**编译期展开**的（`jishilib.expand`），走不到这里。
        # 但**树遍历不编译**（它是 AST 解释器），所以 `导入 数据库` 会落到这里 ——
        # 而 `数据库.py` 在 M202b 删了。没有这一段，参考实现（语义基准！）连
        # `导入 数据库` 都跑不了，四引擎对拍里树遍历那一栏直接是红的。
        载入 = _import_jishilib(name, line=line, col=col, filename=filename)
        if 载入 is not None:
            if alias is None:
                _warn_shadow_builtin(name)
            if 基石库缓存 is not None:
                基石库缓存[name] = 载入
            return 载入
        # 📌 本地包与标准库是**两种导入语法**（本地包要写 `导入 X 从 本地包`），
        # 所以「装了包却只写 `导入 X`」是很容易踩的一脚 —— 这时只说
        # 「试试 导入 随机/数学」是**误导**（指向了完全不相干的模块）。
        # 装了同名包，就直接把正确写法给他（M49a：提示要可操作）。
        hint = "试试：导入 随机 / 导入 数学 / 导入 时间 / 导入 文本"
        if _find_pkg_dir(name) is not None:
            hint = (f"本地装了同名的包「{name}」；包要用这条语法："
                    f"导入 {name} 从 本地包")
        raise SemanticFuncError(
            f"没有找到标准库模块「{name}」", line=line, col=col,
            filename=filename,
            hint=hint)
    # 🔴 **优先用 `__all__`**（2026-10-18 修）：以前是「`vars(mod)` 去掉下划线开头」，
    #    结果模块里 `import` 进来的实现细节**全都成了模块成员** —— 实测 28 个模块
    #    **无一例外**都漏：`文本.RunTypeError`、`json.annotations`、`表格.显示宽度`、
    #    `加密.PBKDF2_默认迭代`、`HTTP服务端.socket`… 用户真能访问到它们。
    #    ⇒ 两处后果：① `--lang-spec` / `--ai-card`（读 `__all__`）说 21 个函数、
    #    运行期能拿到 24 个 —— **投影与实现不一致**；② 报错时「模块里有哪些函数」
    #    会列出 `annotations` 这种垃圾（M121 加提示时当场看到）。
    #    有 `__all__` 就按它来；没有的（不该有，写了断言守）退回老行为。
    导出 = getattr(mod, "__all__", None)
    if 导出 is None:
        attrs = {k: v for k, v in vars(mod).items() if not k.startswith("_")}
    else:
        attrs = {k: vars(mod)[k] for k in 导出 if k in vars(mod)}
    # 有状态模块（`日志` / `测试`）声明这个钩子：**每次导入造一份新状态**。
    # 否则状态挂在模块级全局上，同一进程里跑第二个执行器（对拍、测试、
    # REPL 里连跑两段）会串——M41 的五路对拍测试就是这么发现的。
    hook = getattr(mod, "__基石新建__", None)
    if hook is not None:
        attrs = hook()
    # 用了别名就不会遮蔽内建，不提示（M18.4）
    if alias is None:
        _warn_shadow_builtin(name)
    m = Module(name, attrs)
    if 宿主缓存 is not None:
        宿主缓存[name] = m
    return m


#: 已提示过「模块名遮蔽内建」的名字（M18.4，避免重复刷屏）
_warned_shadow: set = set()


def _warn_shadow_builtin(name: str) -> None:
    """标准库模块名与内建函数同名时，打印一次中文提示（M18.4）。

    例如 `导入 文本` 会遮蔽内建转换函数 `文本(...)`——模块「文本」被绑定到
    名字「文本」，之后 `文本(123)` 会报「模块不能直接调用」。
    """
    if name in _warned_shadow:
        return
    builtin_names = set(new_builtins().keys())
    if name in builtin_names:
        _warned_shadow.add(name)
        import sys as _sys
        print(
            f"提示：「{name}」既是标准库模块名，又是内建函数名。"
            f"导入后，内建的 {name}(...) 会被模块「{name}」遮蔽。"
            f"如需两者都用，建议用别名导入：导入 {name} 为 别的名字",
            file=_sys.stderr)


# ---------------------------------------------------------------------------
# 本地包（M10.2）：`导入 名字 从 本地包`，从 .jishi/packages/ 加载
# ---------------------------------------------------------------------------

def _package_dirs() -> list[str]:
    """本地包搜索目录（额外根 → 项目 → 全局）。

    🔴 **只认 `localpkg.package_dirs()` 这一处**（M147）：编译期展开在
    `localpkg` 里找包、运行时导入在这里找包 —— **两边必须是同一批目录**。
    各写一份的话，「跑包自带测试」那种临时加进来的根只会进一边，
    结果就是「编译过了、运行时说找不到」，而且只在特定命令下复现。
    """
    from . import localpkg

    return localpkg.package_dirs()


def _脚本级包根(脚本目录: Optional[str]) -> Optional[str]:
    """`<脚本目录>/.jishi/packages`；没有脚本目录就是 None。"""
    import os

    if not 脚本目录:
        return None
    return os.path.join(脚本目录, ".jishi", "packages")


def _找过目录(脚本目录: Optional[str] = None) -> list[str]:
    """**这次实际找过的**目录（给报错提示用）。

    ⚠️ 不把「脚本目录」塞进 `_package_dirs` 的参数里：那个函数被大量测试
    用 `monkeypatch.setattr(runtime, "_package_dirs", lambda: [...])` 替身成
    **无参**版本 —— 给它加参数会让十几条老判据一起 `TypeError`
    （M199 实测，全量一跑就露）。所以这里用「先拿老列表、再往最前面插一条」。
    """
    from . import localpkg

    dirs = list(_package_dirs())
    # M335 / W16：脚本目录**及向上**各级 `.jishi/packages`（近的在前）。
    # 仍只往前面插，不传参数给 `_package_dirs`（monkeypatch 成无参的老测试不会炸）。
    for 根 in reversed(localpkg.脚本包根们(脚本目录)):
        if 根 and 根 not in dirs:
            dirs.insert(0, 根)
    return dirs


def _find_pkg_dir(name: str, 脚本目录: Optional[str] = None) -> Optional[str]:
    """在本地包搜索目录里找包目录，找不到返回 None。

    M199 / B2：**先看脚本自己所在的目录**（`<脚本>/​.jishi/packages/<包>`）。
    """
    import os
    for base in _找过目录(脚本目录):
        cand = os.path.join(base, name)
        if os.path.isdir(cand):
            return cand
    return None


def _read_pkg_meta(pkg_dir: str, name: str, *, line=None, col=None,
                   filename="<输入>") -> dict:
    """读某包目录里的 包.json 并校验「名字」一致，返回元信息 dict。"""
    import json
    import os

    meta = {}
    meta_path = os.path.join(pkg_dir, "包.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            raise SemanticFuncError(
                f"本地包「{name}」的 包.json 读不了：{e}",
                line=line, col=col, filename=filename)
    if meta.get("名字") and meta["名字"] != name:
        raise SemanticFuncError(
            f"包目录「{name}」里的 包.json 声明名字为「{meta['名字']}」，不一致",
            line=line, col=col, filename=filename)
    # M201：与 `localpkg._read_meta` 同一条（本地包也要认「基石版本」）
    from .packages import PackageVersionError, check_base_version

    try:
        check_base_version(meta, name)
    except PackageVersionError as e:
        raise SemanticFuncError(str(e), line=line, col=col, filename=filename)
    return meta


# 正在导入的包栈（检测循环依赖，如「甲 依赖 乙，乙 依赖 甲」）
_IMPORT_STACK: list[str] = []


def _import_jishilib(name: str, *, line=None, col=None, filename="<输入>"):
    """把 `stdlib-jishi/<name>.jsh` 当模块**在运行时**加载（M202b）。

    ## 为什么需要它

    `.jsh` 标准库的正常路径是**编译期展开**（`jishilib.expand` 把整个模块包成
    一个外壳函数，再就地替换 `导入`）。但**树遍历不编译** —— 它是 AST 解释器，
    `导入` 直接进 `do_import`，走宿主层的 `stdlib/*.py`。

    `参数 / 容器 / 统计 / 迭代` 一直有 `.py` 兜底，所以这条路没人发现有问题。
    M202b 把 `数据库` 整份搬进 `.jsh` 并删掉了 `.py` ⇒ 树遍历当场
    「没有找到标准库模块「数据库」」。而树遍历是**语义基准**，它跑不了的东西
    不能算「支持」——所以在这里补一条**按同一份源码**加载的路。

    导出规则与编译期完全一致（`jishilib._export_names`：`__X` → `X`、`_X` 不导出）。
    返回 `None` = 没有这个 `.jsh`（调用方照旧报「没有找到标准库模块」）。
    """
    import os

    from . import jishilib

    path = jishilib.module_path(name)
    if path is None:
        return None
    基石库缓存 = _当前缓存("_基石库模块缓存")
    if 基石库缓存 is not None and name in 基石库缓存:
        return 基石库缓存[name]
    with open(path, encoding="utf-8") as f:
        源码 = f.read().replace("\r\n", "\n").replace("\r", "\n")
    program = parse_source(源码, os.path.basename(path))
    interp = Interpreter(filename=path)
    # M335：子解释器与调用方共用模块缓存（模块里再 `导入` 其它标准库时同一份实例）
    for 属性 in ("_基石库模块缓存", "_宿主模块缓存"):
        共享 = _当前缓存(属性)
        if 共享 is not None:
            setattr(interp, 属性, 共享)
    interp.run(program)
    exports = {}
    for 出, 源 in jishilib._export_names(program):
        if 源 in interp.globals.vars:
            exports[出] = interp.globals.vars[源]
    m = Module(name, exports)
    if 基石库缓存 is not None:
        基石库缓存[name] = m
    return m


def _import_local_package(name: str, *, line=None, col=None,
                          filename="<输入>") -> Module:
    """从本地包缓存目录加载一个基石包（含依赖解析，M10.2）。

    包结构：`.jishi/packages/名字/` 下含 `包.json`（名字/版本/依赖/入口/描述/
    许可）与若干 `.jsh` 模块。执行后把「顶层定义的名字」作为包成员导出。

    入口（包.json 的「入口」字段，M14.1）：若声明了入口模块，则只执行该
    模块（便于把「内部实现模块」与「对外主模块」分开）；否则向后兼容地
    执行包内所有 .jsh 模块。

    依赖（包.json 的「依赖」字段，名字 → 版本约束）：先递归加载依赖包，
    校验其版本满足约束，再把依赖包对象注入到本包模块的全局命名空间，
    本包的 .jsh 模块里可直接用 `依赖名.成员` 而无需重复导入。
    """
    import os

    # M199 / B2：解释执行这条路**不经过编译期展开**（`Interpreter.run` 只展开
    # 基石库），本地包全靠这里的运行时导入 ⇒ 搜索根必须也带上脚本目录，
    # 否则「`jishi 脚本.jsh` 从仓库根跑」与「cd 到脚本目录再跑」结论不同。
    from . import localpkg as _lp

    脚本目录 = _lp._脚本目录(filename)
    pkg_dir = _find_pkg_dir(name, 脚本目录)
    if pkg_dir is None:
        找过 = "\n".join("  · " + d for d in sorted(_找过目录(脚本目录)))
        raise SemanticFuncError(
            f"没有找到本地包「{name}」", line=line, col=col,
            filename=filename,
            hint=f"找过这些目录（放 <目录>/{name}/，含 包.json 与 .jsh 模块）：\n{找过}")

    if name in _IMPORT_STACK:
        chain = " → ".join(_IMPORT_STACK + [name])
        raise SemanticFuncError(
            f"检测到循环依赖：{chain}", line=line, col=col, filename=filename)

    meta = _read_pkg_meta(pkg_dir, name, line=line, col=col, filename=filename)

    # 递归解析依赖，并做版本约束校验
    from .packages import version_satisfies

    deps: dict[str, Any] = {}
    for dep_name, constraint in (meta.get("依赖") or {}).items():
        _IMPORT_STACK.append(name)
        try:
            dep_mod = _import_local_package(
                dep_name, line=line, col=col, filename=filename)
        finally:
            _IMPORT_STACK.pop()
        dep_dir = _find_pkg_dir(dep_name, 脚本目录)
        dep_meta = _read_pkg_meta(dep_dir, dep_name, line=line, col=col,
                                  filename=filename) if dep_dir else {}
        dep_version = dep_meta.get("版本") or "0.0.0"
        if not version_satisfies(dep_version, constraint):
            raise SemanticFuncError(
                f"包「{name}」依赖「{dep_name}」的版本要满足 {constraint!r}，"
                f"但装的是 {dep_version}",
                line=line, col=col, filename=filename,
                hint=(f"装个符合要求的版本重新试试；如果多个包对「{dep_name}」"
                      f"的要求互相打架（钻石依赖），跑 `jishi 检查` 能看到完整链条"))
        deps[dep_name] = dep_mod

    # 决定要执行的模块：有「入口」只跑入口，否则跑全部 .jsh
    from .interpreter import Interpreter
    from .parser import parse_source

    entry = (meta.get("入口") or "").strip()
    jsh_files = sorted(f for f in os.listdir(pkg_dir) if f.endswith(".jsh"))
    if entry:
        # 入口可带或不带 .jsh 后缀
        if not entry.endswith(".jsh"):
            entry += ".jsh"
        if entry not in jsh_files:
            raise SemanticFuncError(
                f"本地包「{name}」的 包.json 声明入口「{meta.get('入口')}」，"
                f"但包里没有这个模块文件",
                line=line, col=col, filename=filename)
        jsh_files = [entry]
    if not jsh_files:
        raise SemanticFuncError(
            f"本地包「{name}」里没有 .jsh 模块文件",
            line=line, col=col, filename=filename)

    # 🔴 M201：**所有模块拼成一个源码，用一个 Interpreter 跑**。
    #
    # 以前是「每个 .jsh 各自一个 Interpreter」，于是两个真问题：
    #
    # ① **跨文件引用解析不到**：`兼容.jsh` 里的 `函数 打开()：返回 引擎_打开(路径)`
    #    在定义时不求值，所以「跑起来了」看着没问题；一调用就「找不到名字 引擎_打开」
    #    —— 而那个函数就在隔壁 `引擎.jsh` 里。编译期展开（`localpkg.shell_def`）
    #    本来就是拼接，两条路各走一套，下游一跑就分叉。
    #
    # ② **与内建同名的导出被静默丢掉**：导出规则原来是「globals 里不是内建名」，
    #    而包里的 `打开` / `关闭` / `插入` / `查询` / `删除` / `执行` 恰好与内建
    #    同名 ⇒ 全被过滤掉。`jishi-rs`（编译期展开，按 `_export_names` 导）没问题，
    #    Python 这条路报「模块里没有 打开」。
    #
    # 现在导出也按 `_export_names`（编译期那条路的同一套规则：`__X` → `X`、
    # `_X` 不导出），两条路彻底一致。
    from .jishilib import _export_names

    片段: list[tuple[str, str]] = []
    for fn in jsh_files:
        path = os.path.join(pkg_dir, fn)
        with open(path, encoding="utf-8") as f:
            片段.append((path, f.read()))
    # 🔴 M235 / D8：**按顶层依赖重排**（与 `localpkg._按依赖排序` 同一套规则）。
    # 原来这里是纯 `sorted(os.listdir)` —— 于是「文件名序 = 依赖序」成了隐含要求：
    # `乙.jsh`（U+4E59）排在 `甲.jsh`（U+7532）前面，`乙` 顶层用 `甲` 的常量就报
    # 「找不到这个名字」，而提示（「被赋过值所以它是局部变量」）指向完全错误的方向。
    # ⚠️ 这里与 `localpkg` 那条路必须**同一口径**，否则「解释执行」与「编译执行」
    # 对同一个包给出不同结果 —— 那正是 M199 之前两条路分叉的老毛病。
    片段 = _lp._按依赖排序(片段)
    源码 = "".join(
        t.replace("\r\n", "\n").replace("\r", "\n") + "\n" for _, t in 片段
    )
    program = parse_source(源码, 片段[0][0])
    interp = Interpreter(filename=片段[0][0])
    # M335：包内 `导入 数据库` 之类与主程序共用同一次执行的模块缓存
    # （N13：包内打开的库，句柄交给脚本的 `数据库.*` 能认）
    for 属性 in ("_基石库模块缓存", "_宿主模块缓存"):
        共享 = _当前缓存(属性)
        if 共享 is not None:
            setattr(interp, 属性, 共享)
    # 注入依赖包，供本包模块直接引用（`依赖名.成员`）
    for dep_name, dep_mod in deps.items():
        interp.globals.set(dep_name, dep_mod)
    interp.run(program)
    exports: dict[str, Any] = {}
    for out, src in _export_names(program):
        if src in interp.globals.vars:
            exports[out] = interp.globals.vars[src]
    return Module(name, exports)


def _import_python(name: str, *, line=None, col=None,
                   filename="<输入>") -> Module:
    try:
        mod = importlib.import_module(name)
    except ModuleNotFoundError:
        raise SemanticFuncError(
            f"Python 里没有模块「{name}」", line=line, col=col,
            filename=filename,
            hint="先确认模块名拼写正确；第三方库需要先在 Python 环境里安装"
                 "（pip 安装后即可直接导入）")
    except ImportError as e:
        raise RunError(f"模块「{name}」导入失败：{e}", line=line, col=col,
                       filename=filename)
    attrs = {k: v for k, v in vars(mod).items() if not k.startswith("_")}
    return Module(name, attrs)


# ---------------------------------------------------------------------------
# 对象方法系统（M1）：列表 / 字典 / 字符串
# 方法统一签名：impl(obj, args, node) -> Any
# ---------------------------------------------------------------------------

def _need_args(name: str, args: list, node, lo: int, hi: int):
    if not (lo <= len(args) <= hi):
        need = f"{lo} 个" if lo == hi else f"{lo} 到 {hi} 个"
        raise RunTypeError(f"方法「{name}」需要 {need}参数，但传了 {len(args)} 个",
                           line=node.line, col=node.col)


# -- 列表方法 --------------------------------------------------------------

def _m_list_append(obj, args, node):
    _need_args("追加", args, node, 1, 1)
    obj.append(args[0])


def _m_list_insert(obj, args, node):
    _need_args("插入", args, node, 2, 2)
    obj.insert(args[0], args[1])


def _m_list_remove(obj, args, node):
    _need_args("移除", args, node, 1, 1)
    try:
        obj.remove(args[0])
    except ValueError:
        raise RunValueError(f"列表里没有「{args[0]}」，没法移除",
                            line=node.line, col=node.col)


def _m_list_pop(obj, args, node):
    _need_args("弹出", args, node, 0, 1)
    try:
        if args:
            return obj.pop(args[0])
        return obj.pop()
    except IndexError:
        # ⚠️ **R6.2 分开了两种**：以前不管哪种都报「列表是空的」—— 而
        # `[1].弹出(9)` 里列表**并不空**，那句话是错的（也会让人往错的方向查）。
        # 现在：空列表 → 值错误（保持原话）；下标越界 → 索引错误 + 越界文案。
        if not obj:
            raise RunValueError("列表是空的，没有东西可以弹出",
                                line=node.line, col=node.col)
        raise RunIndexError("列表下标越界",
                            line=node.line, col=node.col)


def _m_list_sort(obj, args, node):
    _need_args("排序", args, node, 0, 0)
    try:
        obj.sort()
    except TypeError:
        raise RunTypeError("列表里的元素类型不同，没法排序",
                           line=node.line, col=node.col)


def _m_list_reverse(obj, args, node):
    _need_args("反转", args, node, 0, 0)
    obj.reverse()


def _m_list_clear(obj, args, node):
    _need_args("清空", args, node, 0, 0)
    obj.clear()


def _m_list_index(obj, args, node):
    _need_args("索引", args, node, 1, 1)
    try:
        return obj.index(args[0])
    except ValueError:
        raise RunValueError(f"列表里没有「{args[0]}」，找不到它的位置",
                            line=node.line, col=node.col)


def _m_list_count(obj, args, node):
    _need_args("计数", args, node, 1, 1)
    return obj.count(args[0])


def _as_func(fn, name, node):
    """检查一个参数确实是可调用的，并返回它（报错说清是哪个方法的参数）。"""
    if not callable(fn):
        raise RunTypeError(
            f"「{name}」需要一个函数作为参数，但给的是「{type_name(fn)}」",
            line=node.line, col=node.col,
            hint="可以传具名函数（函数 加倍(x)：…），"
                 "或匿名函数（函数(x)：x * 2）")
    return fn


def _m_list_map(obj, args, node):
    """映射（M24.4）：把每个元素过一遍函数，返回新列表。"""
    _need_args("映射", args, node, 1, 1)
    f = _as_func(args[0], "映射", node)
    return [call_value(f, [x], line=node.line, col=node.col)
            for x in obj]


def _m_list_filter(obj, args, node):
    """过滤（M24.4）：保留函数返回「真」的元素，返回新列表。"""
    _need_args("过滤", args, node, 1, 1)
    f = _as_func(args[0], "过滤", node)
    return [x for x in obj
            if truthy(call_value(f, [x], line=node.line, col=node.col))]


def _m_list_sort_by(obj, args, node):
    """排序按（M24.4 / M344 W10）：按函数算出的「排序键」排，返回新列表。

    第二个参数 `降序`（可选，默认 假）：给 `真` 就从大到小；返回新列表、原列表不动；
    **稳定**（键相等的项保持原顺序，降序也一样 —— 不是排完再整体倒过来）。
    """
    _need_args("排序按", args, node, 1, 2)
    f = _as_func(args[0], "排序按", node)
    降序 = False
    if len(args) == 2:
        if not isinstance(args[1], bool):
            raise RunTypeError(
                f"「排序按」的「降序」要 真/假，但收到「{type_name(args[1])}」",
                line=node.line, col=node.col)
        降序 = args[1]
    try:
        return sorted(obj, key=lambda x: call_value(
            f, [x], line=node.line, col=node.col), reverse=降序)
    except TypeError:
        raise RunTypeError(
            "「排序按」算出来的排序键没法互相比较",
            line=node.line, col=node.col,
            hint="排序键要都是数字，或都是文本，不能混着来")


def _比较符号(v):
    """`排序按比较` 的比较函数返回值 → -1 / 0 / 1（M211）。

    约定与 C 的 `qsort`、Python 的 `cmp_to_key` 一致：**负数 = 甲排在前、
    0 = 平（保持原来的先后）、正数 = 乙排在前**。

    🔴 **布尔明确拒绝**：`函数(甲, 乙)：甲 < 乙` 看着很自然，但真假会被当 0/1 用，
    「1」读成「甲更大」—— 用户想说的「甲在前」正好反过来，**而且排得出来、
    不报错**。静默反序比报错难查得多（M211 取舍，见 D117）。
    """
    if type(v) is bool:                      # 先判 bool：`isinstance(True, int)` 为真
        raise RunTypeError(
            "「排序按比较」的比较函数要返回一个数（负数排前面、0 相等、正数排后面），"
            f"实际返回了「{type_name(v)}」")
    if isinstance(v, JishiDecimal):
        return -1 if v.value < 0 else (0 if v.value == 0 else 1)
    if isinstance(v, float):
        if v != v:                            # NaN 自己不等于自己
            raise RunValueError(
                "「排序按比较」的比较函数返回了 NaN —— 排不出顺序")
        return -1 if v < 0 else (0 if v == 0 else 1)
    if isinstance(v, int):
        return -1 if v < 0 else (0 if v == 0 else 1)
    raise RunTypeError(
        "「排序按比较」的比较函数要返回一个数（负数排前面、0 相等、正数排后面），"
        f"实际返回了「{type_name(v)}」")


def _m_list_sort_by_cmp(obj, args, node):
    """排序按比较（M211）：按**比较函数**排，返回新列表。

    `排序按` 是「算一个键再比」，想「先按甲、甲相同再按乙」得拼复合键；
    有了比较函数就照直写两段判断（多键排序）。
    """
    _need_args("排序按比较", args, node, 1, 1)
    f = _as_func(args[0], "排序按比较", node)

    def 比(甲, 乙):
        return _比较符号(call_value(f, [甲, 乙], line=node.line, col=node.col))

    # `sorted` 是**稳定**排序：比较函数说「平」的项保持原来的先后 ——
    # 与 `排序按`（Python 的 `sorted` 也稳定）同一条承诺，多键排序靠它兜底。
    return sorted(obj, key=functools.cmp_to_key(比))


def _m_list_slice(obj, args, node):
    """`列表.切片(起, 止)`：取一段，**返回新列表**（原列表不动）。

    B10 的原话：「`向量.切片` 有，`列表` 没有；取前 N 个只能写循环或
    `迭代.取前`」。这是一个纯粹「应该顺手就有」的缺口。

    口径与 `甲[起:止]` 完全一致（含负数下标、越界自动夹到边界），因为
    同一个含义在语言里**不该有两种算法** —— 用户写过 `甲[1:3]`，就该能猜到
    `甲.切片(1, 3)` 是什么意思。
    """
    _need_args("切片", args, node, 0, 2)
    起 = args[0] if len(args) >= 1 else None
    止 = args[1] if len(args) >= 2 else None
    if 起 is not None and (isinstance(起, bool) or not isinstance(起, int)):
        raise RunTypeError("「切片」的起点要整数")
    if 止 is not None and (isinstance(止, bool) or not isinstance(止, int)):
        raise RunTypeError("「切片」的止点要整数（不写到末尾就写 `空`）")
    return obj[起:止]


def _m_list_safe_get(obj, args, node):
    """`列表.安全取(下标, 默认=空)`（M321）：与下标读同口径，越界给默认值。

    - 支持负下标（-1 是最后一个）；越界（太大 / 太小 / 空列表）**不报错**，给默认值；
    - 非整数下标报类型错误（`真`/`假` 不算整数）；
    - 默认值省略时是 `空`。字典对应的容错读是 `字典.获取(键, 默认)`。
    """
    _need_args("安全取", args, node, 1, 2)
    idx = args[0]
    if isinstance(idx, bool) or not isinstance(idx, int):
        raise RunTypeError(
            f"「安全取」的下标要整数，但传了「{type_name(idx)}」",
            line=node.line, col=node.col,
            hint="下标从 0 开始，负数从末尾数（-1 是最后一个）；越界时返回默认值")
    default = args[1] if len(args) == 2 else None
    n = len(obj)
    j = idx + n if idx < 0 else idx
    if 0 <= j < n:
        return obj[j]
    return default


def _m_list_reduce(obj, args, node):
    """归约（M24.4）：把列表收敛成一个值。归约(函数(累计, 元素)：…, 初值)。"""
    _need_args("归约", args, node, 2, 2)
    f = _as_func(args[0], "归约", node)
    acc = args[1]
    for x in obj:
        acc = call_value(f, [acc, x], line=node.line, col=node.col)
    return acc


def _m_list_contains(obj, args, node):
    _need_args("包含", args, node, 1, 1)
    return args[0] in obj


# -- 字典方法 --------------------------------------------------------------

def _m_dict_get(obj, args, node):
    _need_args("获取", args, node, 1, 2)
    default = args[1] if len(args) == 2 else None
    return obj.get(args[0], default)


def _m_dict_keys(obj, args, node):
    _need_args("键", args, node, 0, 0)
    return list(obj.keys())


def _m_dict_values(obj, args, node):
    _need_args("值", args, node, 0, 0)
    return list(obj.values())


def _m_dict_items(obj, args, node):
    """`字典.项目()`（M376 / 新官网 G3）：键值对列表 `[[键, 值], …]`。

    顺序与 `键()` 一致（插入顺序）；每一项是**新列表**，改它不动字典。
    遍历写成 `遍历 名, 数 在 库存.项目():`（多变量解包）或
    `遍历 对 在 库存.项目():` 再取 `对[0]` / `对[1]`。
    """
    _need_args("项目", args, node, 0, 0)
    return [[k, v] for k, v in obj.items()]


def _m_dict_contains(obj, args, node):
    _need_args("包含", args, node, 1, 1)
    return args[0] in obj


def _m_dict_update(obj, args, node):
    _need_args("更新", args, node, 1, 1)
    if not isinstance(args[0], dict):
        raise RunTypeError(f"「更新」需要一个字典参数，但传了「{args[0]}」",
                           line=node.line, col=node.col)
    obj.update(args[0])


def _m_dict_merge(obj, args, node):
    """返回**新字典**：先放自己、再放参数（同名键以参数为准）。

    与「更新」的分工：`更新` 就地改自己（返回空），`合并` 双方都不动、
    返回一个新字典——写数据流水线（`令 全 = 默认配置.合并(用户配置)`）时更顺手。
    """
    _need_args("合并", args, node, 1, 1)
    if not isinstance(args[0], dict):
        raise RunTypeError(
            f"「合并」需要一个字典参数，但传了「{args[0]}」（{type_name(args[0])}）",
            line=node.line, col=node.col)
    merged = dict(obj)
    merged.update(args[0])
    return merged


def _m_dict_pop(obj, args, node):
    _need_args("弹出", args, node, 1, 2)
    if len(args) == 2:
        return obj.pop(args[0], args[1])
    try:
        return obj.pop(args[0])
    except KeyError:
        raise RunKeyError(f"字典里没有键「{args[0]}」",
                          line=node.line, col=node.col)


def _m_dict_clear(obj, args, node):
    _need_args("清空", args, node, 0, 0)
    obj.clear()


# -- 字符串方法 ------------------------------------------------------------

def _m_str_split(obj, args, node):
    _need_args("拆分", args, node, 0, 1)
    sep = args[0] if args else None
    return obj.split(sep)


def _m_str_replace(obj, args, node):
    _need_args("替换", args, node, 2, 2)
    return obj.replace(args[0], args[1])


def _m_str_find(obj, args, node):
    _need_args("查找", args, node, 1, 1)
    return obj.find(args[0])


def _m_str_upper(obj, args, node):
    _need_args("大写", args, node, 0, 0)
    return obj.upper()


def _m_str_lower(obj, args, node):
    _need_args("小写", args, node, 0, 0)
    return obj.lower()


def _m_str_strip(obj, args, node):
    _need_args("去空白", args, node, 0, 0)
    return obj.strip()


def _m_str_startswith(obj, args, node):
    _need_args("开头是", args, node, 1, 1)
    return obj.startswith(args[0])


def _m_str_endswith(obj, args, node):
    _need_args("结尾是", args, node, 1, 1)
    return obj.endswith(args[0])


def _m_str_contains(obj, args, node):
    _need_args("包含", args, node, 1, 1)
    return args[0] in obj


def _m_str_to_int(obj, args, node):
    _need_args("转整数", args, node, 0, 0)
    try:
        return int(obj)
    except ValueError:
        raise RunValueError(f"「{obj}」不能转成整数",
                            line=node.line, col=node.col)


def _m_str_to_float(obj, args, node):
    _need_args("转小数", args, node, 0, 0)
    try:
        return float(obj)
    except ValueError:
        raise RunValueError(f"「{obj}」不能转成小数",
                            line=node.line, col=node.col)


LIST_METHODS = {
    "追加": _m_list_append,
    "插入": _m_list_insert,
    "移除": _m_list_remove,
    "弹出": _m_list_pop,
    "排序": _m_list_sort,
    "反转": _m_list_reverse,
    "清空": _m_list_clear,
    "索引": _m_list_index,
    "计数": _m_list_count,
    "包含": _m_list_contains,
    "映射": _m_list_map,
    "过滤": _m_list_filter,
    "排序按": _m_list_sort_by,
    "排序按比较": _m_list_sort_by_cmp,
    "归约": _m_list_reduce,
    "切片": _m_list_slice,
    "安全取": _m_list_safe_get,
}

# -- 集合方法（M24.1）-----------------------------------------------------

def _m_set_add(obj, args, node):
    _need_args("添加", args, node, 1, 1)
    obj._add(args[0])


def _m_set_remove(obj, args, node):
    _need_args("移除", args, node, 1, 1)
    if args[0] not in obj:
        raise RunValueError(f"集合里没有「{args[0]}」，没法移除",
                            line=node.line, col=node.col,
                            hint="不确定有没有时用「丢弃」，它不会报错")
    obj._d.pop(args[0], None)


def _m_set_discard(obj, args, node):
    _need_args("丢弃", args, node, 1, 1)
    try:
        obj._d.pop(args[0], None)
    except TypeError:
        pass


def _m_set_contains(obj, args, node):
    _need_args("包含", args, node, 1, 1)
    return args[0] in obj


def _set_pair(op_name, fn):
    """生成「并集/交集/差集/对称差」四个方法的实现（参数接受任意可迭代）。"""
    def impl(obj, args, node):
        _need_args(op_name, args, node, 1, 1)
        other = _as_iterable(args[0], f"「{op_name}」的另一个集合",
                             line=node.line, col=node.col)
        return fn(obj, other)
    return impl


def _m_set_clear(obj, args, node):
    _need_args("清空", args, node, 0, 0)
    obj._d.clear()


def _m_set_to_list(obj, args, node):
    _need_args("转列表", args, node, 0, 0)
    return list(obj)


def _m_set_copy(obj, args, node):
    _need_args("复制", args, node, 0, 0)
    return JishiSet(obj)


SET_METHODS = {
    "添加": _m_set_add,
    "移除": _m_set_remove,
    "丢弃": _m_set_discard,
    "包含": _m_set_contains,
    "并集": _set_pair("并集", lambda a, b: JishiSet(list(a) + list(b))),
    "交集": _set_pair("交集", lambda a, b: JishiSet([x for x in a if x in b])),
    "差集": _set_pair("差集", lambda a, b: JishiSet([x for x in a if x not in b])),
    "对称差": _set_pair(
        "对称差",
        lambda a, b: JishiSet([x for x in a if x not in b]
                              + [x for x in b if x not in a])),
    "清空": _m_set_clear,
    "转列表": _m_set_to_list,
    "复制": _m_set_copy,
}


# -- 文件（M26.2）----------------------------------------------------------

class JishiFile:
    """文件对象：`打开(路径, 模式)` 的返回值。

    刻意做成「真句柄」而不是一次读进内存：大文件能按行遍历、不必整个装进
    列表，而且「用完要关」这件事才有意义——这正是上下文管理器存在的理由。

    它自带 `关闭`（所以能当上下文管理器）与迭代器协议
    （所以能 `遍历 行 在 f`）。打印时显示路径与状态，便于排错。
    """

    __slots__ = ("handle", "path", "mode", "closed", "cpos")

    def __init__(self, handle, path: str, mode: str):
        self.handle = handle
        self.path = path
        self.mode = mode
        self.closed = False
        #: 已消费的**字符**数（M56）—— `位置`/`定位` 的口径。
        self.cpos = 0

    # -- 文件位置的口径：字符数，不是字节（M56）--------------------------------
    #
    # 为什么不能直接用 `handle.tell()`：文本模式下它给的是**不透明的字节 cookie**
    # ——`读(4)` 读到 "abc中" 之后 `tell()` 给 6（3 个 ASCII + 3 字节的汉字），
    # 不是 4。非 ASCII 上三侧各给各的（M54 记的账）。
    #
    # 而 M54 在 Node 侧已经把口径定成「字符数」：`tests/test_m26_lang.py::
    # test_file_position_and_seek` 写的就是「读 2 个字符 → 位置 = 2」。
    # 这里把 Python 对齐过去（Rust 同样对齐）。`读(n)` 读 n 个字符、位置数到 n，
    # 两件事自洽，也和 M55 定的「一个字符 = 一个 Unicode 码点」一致。
    def 读(self, n: int = -1) -> str:
        got = self.handle.read(n)
        self.cpos += len(got)
        return got

    def 读行(self) -> str:
        line = self.handle.readline()
        if line != "":
            self.cpos += len(line)
        return line

    def 写(self, text: str) -> None:
        self.handle.write(text)
        self.cpos += len(text)

    def 位置(self) -> int:
        return self.cpos

    def 定位(self, n: int) -> None:
        """挪到第 n 个**字符**位置。

        越界不报错（后续读自然给空）—— 与 Node 侧 `seek` 同一取舍。
        文本模式不能用 `seek(n)` 按字符跳（那只认 `tell()` 给的 cookie），
        所以「回到开头再按字符走 n 步」。
        """
        self.handle.seek(0)
        if n > 0:
            self.handle.read(n)
        self.cpos = n

    def __iter__(self):
        return self

    def __next__(self):
        line = self.读行()
        if line == "":
            raise StopIteration
        return line.rstrip("\r\n")

    def __repr__(self):
        state = "已关闭" if self.closed else self.mode
        return f"<文件 {self.path}（{state}）>"


def _file_handle(obj, node, name: str):
    """取底层句柄；文件已关闭时给中文报错（而不是漏出 Python 的 ValueError）。"""
    if obj.closed:
        raise RunValueError(
            f"文件「{obj.path}」已经关闭了，不能再「{name}」",
            line=node.line, col=node.col,
            hint="「用 打开(…) 为 f：」的块一结束，文件就自动关了；"
                 "该读该写的要在块里做完")
    return obj.handle


def _m_file_read(obj, args, node):
    _need_args("读", args, node, 0, 1)
    _file_handle(obj, node, "读")           # 关闭检查
    return obj.读(args[0] if args else -1)


def _m_file_read_line(obj, args, node):
    _need_args("读行", args, node, 0, 0)
    _file_handle(obj, node, "读行")
    line = obj.读行()
    if line == "":
        return None                     # 读到末尾：给「空」，便于判断
    return line.rstrip("\r\n")


def _m_file_read_lines(obj, args, node):
    _need_args("读所有行", args, node, 0, 0)
    _file_handle(obj, node, "读所有行")
    return [ln.rstrip("\r\n") for ln in obj]


def _m_file_write(obj, args, node):
    _need_args("写", args, node, 1, 1)
    _file_handle(obj, node, "写")
    text = args[0]
    if not isinstance(text, str):
        raise RunTypeError(
            f"「写」需要文本，得到了「{type_name(text)}」",
            line=node.line, col=node.col,
            hint="先用 文本(…) 转一下，例如 f.写(文本(42))")
    obj.写(text)
    return None


def _m_file_write_line(obj, args, node):
    _need_args("写行", args, node, 1, 1)
    _file_handle(obj, node, "写行")
    text = args[0]
    if not isinstance(text, str):
        raise RunTypeError(
            f"「写行」需要文本，得到了「{type_name(text)}」",
            line=node.line, col=node.col,
            hint="先用 文本(…) 转一下")
    obj.写(text + "\n")
    return None


def _m_file_close(obj, args, node):
    _need_args("关闭", args, node, 0, 0)
    if not obj.closed:                  # 重复关闭不报错，幂等更省心
        obj.handle.close()
        obj.closed = True
    return None


def _m_file_flush(obj, args, node):
    _need_args("刷新", args, node, 0, 0)
    _file_handle(obj, node, "刷新").flush()
    return None


def _m_file_tell(obj, args, node):
    _need_args("位置", args, node, 0, 0)
    _file_handle(obj, node, "位置")
    return obj.位置()


def _m_file_seek(obj, args, node):
    _need_args("定位", args, node, 1, 1)
    _file_handle(obj, node, "定位")
    obj.定位(args[0])
    return None


FILE_METHODS = {
    "读": _m_file_read,
    "读行": _m_file_read_line,
    "读所有行": _m_file_read_lines,
    "写": _m_file_write,
    "写行": _m_file_write_line,
    "关闭": _m_file_close,
    "刷新": _m_file_flush,
    "位置": _m_file_tell,
    "定位": _m_file_seek,
}


# -- 精确小数方法（M26.3）--------------------------------------------------

def _m_dec_round(obj, args, node):
    _need_args("舍入", args, node, 0, 1)
    digits = args[0] if args else 2
    if isinstance(digits, bool) or not isinstance(digits, int):
        raise RunTypeError(
            f"「舍入」的位数要是整数，得到了「{type_name(digits)}」",
            line=node.line, col=node.col,
            hint="例如 钱.舍入(2) 保留两位；负数表示舍到十位、百位")
    # 金额场景用「四舍五入」（ROUND_HALF_UP），而不是 Python 默认的
    # 银行家舍入（0.5 舍到偶数）——后者更「标准」但不合用户直觉
    q = decimal.Decimal(1).scaleb(-digits)
    rounded = obj.value.quantize(q, rounding=decimal.ROUND_HALF_UP)
    # 舍到十位/百位（digits 为负）时 Decimal 会写成 1.2E+3，
    # 换回普通写法（1200）——科学计数法在金额场景里没人想看
    return JishiDecimal(decimal.Decimal(format(rounded, "f")))


def _m_dec_abs(obj, args, node):
    _need_args("绝对值", args, node, 0, 0)
    return JishiDecimal(abs(obj.value))


def _m_dec_str(obj, args, node):
    _need_args("转文本", args, node, 0, 0)
    return str(obj.value)


DECIMAL_METHODS = {
    "舍入": _m_dec_round,
    "绝对值": _m_dec_abs,
    "转文本": _m_dec_str,
}

DICT_METHODS = {
    "获取": _m_dict_get,
    "键": _m_dict_keys,
    "值": _m_dict_values,
    "项目": _m_dict_items,
    "包含": _m_dict_contains,
    "更新": _m_dict_update,
    "合并": _m_dict_merge,
    "弹出": _m_dict_pop,
    "清空": _m_dict_clear,
}

STR_METHODS = {
    "拆分": _m_str_split,
    "替换": _m_str_replace,
    "查找": _m_str_find,
    "大写": _m_str_upper,
    "小写": _m_str_lower,
    "去空白": _m_str_strip,
    "开头是": _m_str_startswith,
    "结尾是": _m_str_endswith,
    "包含": _m_str_contains,
    "转整数": _m_str_to_int,
    "转小数": _m_str_to_float,
}


def method_table(obj) -> Optional[dict]:
    if isinstance(obj, list):
        return LIST_METHODS
    if isinstance(obj, JishiSet):
        return SET_METHODS
    if isinstance(obj, JishiFile):
        return FILE_METHODS
    if isinstance(obj, JishiDecimal):
        return DECIMAL_METHODS
    if isinstance(obj, dict):
        return DICT_METHODS
    if isinstance(obj, str):
        return STR_METHODS
    return None


# ---------------------------------------------------------------------------
# 十进制字符串上的舍入 / 移位 / 千分位（M153）
# ---------------------------------------------------------------------------
#
# 为什么要**另写一套**，而不是直接用 Python 的 `round` / `Decimal`：
#
# 1. `round(2.5)` 给 2（银行家舍入），用户写「四舍五入」期待的是 3；
#    `round(1.005, 2)` 给 1.0（因为 1.005 的二进制实际是 1.00499999…），
#    而用户按**十进制写法**数，期待 1.01。
# 2. 更麻烦的是**跨宿主**：Rust / Node 各自用 f64 做同样的事，
#    三边在任何一处用了不同的十进制库，`1.005`、`2.675` 这种边界就会各说各话。
# 3. 所以统一成「**在十进制字符串上做整数运算**」：先取最短往返写法
#    （Python `repr` / Rust `{:?}` / JS `String`，三者在数值上等价），
#    再按位取舍。规则只有一条：**半入（远离零）**。
#
# ⚠️ 三个宿主的三份实现必须**逐字对齐**（`tests/test_m153_numbers.py` 盯四引擎）。

def 十进制_展开(s: str) -> str:
    """把科学计数法展开成纯小数写法：`1e-07` → `0.0000001`。

    ⚠️ 三个宿主的「最短往返」写法**都可能带指数**（Python `repr(1e16)` 是
    `1e+16`、JS `String(1e21)` 是 `1e+21`），而指数写法的形式各家不同
    （`e+300` / `e300` / `E+300`）—— 展开成纯数字之后才谈得上逐字一致。
    """
    import re

    t = (s or "").strip()
    if "e" not in t and "E" not in t:
        return t
    负 = t.startswith("-")
    if t[:1] in ("-", "+"):
        t = t[1:]
    底, 指文 = re.split("[eE]", t)
    指 = int(指文)
    整, _, 小 = 底.partition(".")
    数字 = 整 + 小
    点位置 = len(整) + 指
    if 点位置 <= 0:
        结果 = "0." + "0" * (-点位置) + 数字
    elif 点位置 >= len(数字):
        结果 = 数字 + "0" * (点位置 - len(数字))
    else:
        结果 = 数字[:点位置] + "." + 数字[点位置:]
    return ("-" if 负 else "") + 结果


def 最短十进制(x) -> str:
    """数值 → **最短往返**的十进制写法（`2.675` 就是 `2.675`，不是 `2.67499…`）。

    - 整数（含布尔）直接 `str`；
    - 精确小数（`decimal.Decimal`）本来就是十进制，直接 `str`；
    - 其它按 `repr(float)` 取最短往返，再把可能出现的指数**展开**。

    ⚠️ 三个宿主取「最短往返」的手段不同（Python `repr` / Rust `{:?}` / JS `String`），
    但**展开之后数字必须一模一样** —— 这是 M153 舍入能对拍的前提。
    """
    if isinstance(x, bool):
        x = 1 if x else 0
    if isinstance(x, int):
        return str(x)
    if isinstance(x, decimal.Decimal):
        return str(x)
    return _去尾零(十进制_展开(repr(float(x))))


def _去尾零(s: str) -> str:
    """`2.0` → `2`、`3.500` → `3.5`（只动小数部分，不动整数里的 0）。

    三个宿主的「最短往返」写法在这一点上不同：Python `repr(2.0)` 是 `2.0`、
    Rust `{:?}` 也是 `2.0`、而 JS `String(2.0)` 是 `2` —— 归一之后才谈得上逐字一致。
    """
    if "." not in s:
        return s
    整, _, 小 = s.partition(".")
    小 = 小.rstrip("0")
    return f"{整}.{小}" if 小 else 整


def 十进制_解析(s: str):
    """`'-1.005'` → `(True, '1005', 3)`，表示 `-1005 × 10⁻³`。

    前导零全部吃掉（`0.0001` → 数字 `1`、小数位 4），这样进位只跟有效数字打交道。
    """
    负 = s.startswith("-")
    if s[:1] in ("-", "+"):
        s = s[1:]
    整, _, 小 = s.partition(".")
    数字 = (整 + 小).lstrip("0")
    return 负, (数字 or "0"), len(小)


def 十进制_乘(s: str, k: int) -> str:
    """十进制字符串 × 10^k（`百分比` 用；**不经过浮点**，0.07×100 才是 7）。"""
    负, 数字, 位 = 十进制_解析(s)
    位 -= k
    return ("-" if 负 else "") + _十进制_拼(数字, 位)


def _十进制_拼(数字: str, 小数位: int) -> str:
    """把「有效数字 + 小数位数」拼回文本（`1005, 3` → `1.005`）。"""
    if 小数位 <= 0:
        结果 = 数字 + "0" * (-小数位)
        return 结果 if 结果 else "0"
    if len(数字) <= 小数位:
        结果 = "0." + "0" * (小数位 - len(数字)) + 数字
    else:
        结果 = 数字[:-小数位] + "." + 数字[-小数位:]
    return 结果


def 十进制_进一(数字: str) -> str:
    """有效数字串 +1（`999` → `1000`）。"""
    位们 = list(数字)
    i = len(位们) - 1
    while i >= 0:
        if 位们[i] == "9":
            位们[i] = "0"
            i -= 1
            continue
        位们[i] = chr(ord(位们[i]) + 1)
        return "".join(位们)
    return "1" + "".join(位们)


def 十进制_舍入(s: str, 小数位: int) -> str:
    """把十进制字符串按**半入（远离零）**舍到 `小数位` 位；负数位＝往整数高位舍。

    `2.5`→`3`、`-2.5`→`-3`、`1.005` 舍 2 位→`1.01`、`1250` 舍到百位（-2）→`1300`。
    """
    负, 数字, 位 = 十进制_解析(十进制_展开(s))
    if 位 < 小数位:                       # 小数不够 → 补零（不涉及取舍）
        数字 += "0" * (小数位 - 位)
        位 = 小数位
    elif 位 > 小数位:                     # 小数太多 → 丢掉多余的，看丢掉的最高位
        丢 = 位 - 小数位
        if 丢 >= len(数字):
            看 = 数字.rjust(丢, "0")[0]
            数字 = "0"
        else:
            看 = 数字[len(数字) - 丢]
            数字 = 数字[:len(数字) - 丢]
        if 看 >= "5":
            数字 = 十进制_进一(数字)
            位 = 小数位
            # 进一可能多一位（9.99 → 10.0）：`_十进制_拼` 按小数位拼，自然处理
    文本 = _十进制_拼(数字, 小数位)
    if 文本.strip("0.") == "":          # 全零不要挂负号（-0.4 舍成 0，不该是 -0）
        return 文本
    return ("-" if 负 else "") + 文本


def 十进制_千分位(s: str) -> str:
    """整数部分每三位插一个逗号：`1234567.891` → `1,234,567.891`。

    小数部分**原样不动**（千分位只解决「大整数读不出来」这件事）。
    科学计数法先展开（`1e+21` → 21 个零，分组才有意义）。
    """
    t = 十进制_展开(s)
    负 = t.startswith("-")
    if t[:1] in ("-", "+"):
        t = t[1:]
    整, 点, 小 = t.partition(".")
    组 = []
    while len(整) > 3:
        组.insert(0, 整[-3:])
        整 = 整[:-3]
    组.insert(0, 整 or "0")
    结果 = ",".join(组) + (("." + 小) if 点 else "")
    return ("-" if 负 else "") + 结果


# ---------------------------------------------------------------------------
# 值的中文显示（REPL 回显用）
# ---------------------------------------------------------------------------

def jishi_repr(v, *, top: bool = False) -> str:
    """把基石的值格式化成可读文本 —— **值→文本的唯一实现**（M27）。

    以前这件事有两份几乎一样的代码（这里的 `jishi_repr` 与 REPL 里的
    `_repr_jishi`），于是慢慢漂移：`打印(空)` 走 Python 的 `str()` 给出
    `None`、布尔给出 `True`/`False`，而 REPL 回显与 `类型()` 用的是中文
    「空/真/假」。同一个值有两种写法，用户得猜哪个算数。

    现在只有一个函数、一个语义：

    - ``top=True``：直接展示这个值（`打印(值)`、`文本(值)`、插值 `{值}`）。
      文本**不加引号**，因为用户要的就是那串字。
    - ``top=False``：嵌套在容器里或 REPL 回显。文本**加引号**，这样
      `打印(["甲", 甲变量])` 能看出哪个是文本；与 Python 的 `print` /
      `repr` 分工一致。
    - 空 / 真 / 假 一律中文化，与源码里的写法一致。
    - 字典用半角 `: ` 分隔：打印出来的形式要能**直接抄回源码**
      （基石源码写 `{"甲": 1}`），对教学语言这点比好看更重要。
    """
    if v is None:
        return "空"
    if v is True:                       # 必须用 is：True == 1，先判布尔
        return "真"
    if v is False:
        return "假"
    if isinstance(v, str):
        return v if top else repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(jishi_repr(x) for x in v) + "]"
    if isinstance(v, tuple):
        # 元组只可能来自 Python 桥接的返回值（基石源码没有元组字面量）
        return "(" + ", ".join(jishi_repr(x) for x in v) + ")"
    if isinstance(v, dict):
        return "{" + ", ".join(
            f"{jishi_repr(k)}: {jishi_repr(x)}" for k, x in v.items()) + "}"
    # 其余（自定义对象、文件、精确小数、函数、类、模块…）都有自己的
    # __repr__/__str__：自定义对象在这里会走到用户定义的「文本」方法。
    return str(v)


# ---------------------------------------------------------------------------
# 当前执行器（M237）
# ---------------------------------------------------------------------------

#: 正在跑的那个执行器（树遍历 `Interpreter` 或字节码 `VM`）。
#:
#: 🔴 **只有「运行期加载包」需要它**，理由很硬：包的导出是**函数**，而函数
#: 绑定在创建它的执行器上（它的常量表/名字表索引都是相对本模块的）。
#: 所以 `包.加载` 必须把包编进**调用者自己的**表里 —— 换一个执行器代劳
#: 就会「拿到错误的常量表」（M145 踩过，`localpkg.rs` 文件头记着）。
#:
#: 用栈而不是单个变量：加载过程中包里的代码可能又 `包.加载`（嵌套），
#: 也可能是「内建回调 Python → 再回调基石」那种重入。
_执行器栈: list = []


def 进入执行器(执行器) -> None:
    _执行器栈.append(执行器)


def 离开执行器() -> None:
    if _执行器栈:
        _执行器栈.pop()


def 当前执行器():
    """正在跑的执行器；没有（比如纯 Python 侧直接调内建）就是 `None`。"""
    return _执行器栈[-1] if _执行器栈 else None


# ---------------------------------------------------------------------------
# M335：每次执行一份的「模块实例缓存」
# ---------------------------------------------------------------------------

def _当前缓存(属性: str):
    """正在跑的执行器上的那份缓存字典（没有执行器 → `None`，不缓存）。

    `属性` 是 `_基石库模块缓存`（`$造模块` / `.jsh` 标准库）或
    `_宿主模块缓存`（宿主层 `.py` 标准库）；两份分开，避免同名包/模块撞车。
    """
    执行器 = 当前执行器()
    if 执行器 is None:
        return None
    c = getattr(执行器, 属性, None)
    if c is None:
        c = {}
        try:
            setattr(执行器, 属性, c)
        except Exception:                                     # noqa: BLE001
            return None
    return c


def _是基石库模块名(name: str) -> bool:
    """`name` 是不是用基石写的标准库模块（`stdlib-jishi/<name>.jsh`）。"""
    from . import jishilib

    return jishilib.module_path(name) is not None


def _有同名本地包(name: str) -> bool:
    """搜索目录里有没有同名本地包（防 `$造模块` 把包与基石库模块混成一份）。"""
    from . import localpkg

    执行器 = 当前执行器()
    fn = getattr(执行器, "filename", None) or ""
    脚本目录 = localpkg._脚本目录(fn)
    return localpkg.find_pkg_dir(name, 脚本目录) is not None
