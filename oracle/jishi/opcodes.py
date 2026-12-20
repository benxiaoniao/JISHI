# -*- coding: utf-8 -*-
"""基石字节码指令集 —— **唯一事实来源**。

（C 侧的 ``cvm/include/opcodes.h`` 曾由本模块自动生成；C VM 已在 M287 退役，
那份头文件随 `cvm/` 一起删了。）

指令格式：每条 6 个字段 ``(op, a, b, c, line, col)``。
- ``a/b/c``：操作数，最多三个（``IMPORT`` 需要 名字/是否来自python/别名 三个）
- ``line/col``：源码位置，报错时原样回传宿主，保证中文报错行列准确
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# ---------------------------------------------------------------------------
# 值标签（JVal.tag），与 cvm/include/jval.h 保持一致
# ---------------------------------------------------------------------------

T_UNSET = 0
T_NULL = 1
T_FALSE = 2
T_TRUE = 3
T_INT = 4
T_FLOAT = 5
T_HOST = 6
T_CELL = 7
T_FUNC = 8
T_ITER = 9
T_STR = 10

TAG_NAMES = {
    T_UNSET: "UNSET", T_NULL: "NULL", T_FALSE: "FALSE", T_TRUE: "TRUE",
    T_INT: "INT", T_FLOAT: "FLOAT", T_HOST: "HOST", T_CELL: "CELL",
    T_FUNC: "FUNC", T_ITER: "ITER", T_STR: "STR",
}


# ---------------------------------------------------------------------------
# 指令
# ---------------------------------------------------------------------------

class Op:
    """指令号。用类属性而非 IntEnum：C 头生成与调试都要按名字取号。"""

    HALT = 0
    LOAD_CONST = 1
    LOAD_GLOBAL = 2
    STORE_GLOBAL = 3
    LOAD_FAST = 4
    STORE_FAST = 5
    LOAD_DEREF = 6
    STORE_DEREF = 7
    LOAD_CELL = 8
    POP_TOP = 9
    DUP_TOP = 10
    ROT_TWO = 11
    ROT_THREE = 12
    BIN_OP = 13
    UNARY_OP = 14
    COMPARE = 15
    JUMP = 16
    POP_JUMP_IF_FALSE = 17
    POP_JUMP_IF_TRUE = 18
    JUMP_IF_FALSE_OR_POP = 19
    CALL = 20
    RETURN = 21
    MAKE_FUNCTION = 22
    BUILD_LIST = 23
    BUILD_DICT = 24
    GET_ATTR = 25
    SET_ATTR = 26
    GET_ITEM = 27
    SET_ITEM = 28
    GET_ITER = 29
    FOR_ITER = 30
    IMPORT = 31
    DUP_TWO = 32           # 复制栈顶两个（复合下标赋值用）
    LOOP_SETUP = 33        # 「循环 n 次」取次数并转成整数
    SETUP_LOOP = 34        # 登记循环处理器：a=继续目标 b=中断目标
    POP_BLOCK = 35         # 注销循环处理器
    BREAK_LOOP = 36        # 中断（跨函数传播，与树遍历一致）
    CONTINUE_LOOP = 37     # 继续（跨函数传播，与树遍历一致）
    STORE_LAST = 38        # 顶层表达式语句：弹出并存为「最近的值」（REPL 回显）
    # -- M5a 异常处理 --
    SETUP_TRY = 39         # 登记异常处理器：a=捕获入口 b=finally入口（-1 无）
    POP_TRY = 40           # 注销异常处理器（正常离开 try 块）
    THROW = 41             # 弹出值，规范化成异常后抛出
    CHECK_SIGNAL = 42      # 栈顶是循环信号(中断/继续)则弹出并跳 a（进入未匹配路径）
    MATCH_EXC = 43         # [err,err,cond]→[err,布尔]；信号一律不匹配
    END_FINALLY = 44       # finally 末尾：有挂起返回则继续返回，否则继续执行
    # -- M5b 面向对象 --
    BUILD_CLASS = 45       # 栈 [基类?, 方法...] → 类；a=方法数 b=是否有基类
    # -- M7 表达力 --
    UNPACK = 46            # 解包：弹出栈顶可迭代，压 a 个元素（第一个在栈顶）
    # -- M11 性能 --
    LIST_APPEND = 47       # 列表追加：[obj, val] → obj.追加(val)，弹 2 压 0
    # -- M18 表达力 --
    BUILD_SLICE = 48       # 切片：按 a 的位标志从栈上取分量构造 slice，压 1
    # -- M48 性能 · **M287 已退役** --
    #: 🔴 **编号保留，永不再用**（M287 退 C VM 时定）：这条是 C VM 专属的
    #: 方法调用融合指令（栈 [obj, 实参...] → 结果，a=实参数、b=方法名下标）。
    #: C VM 退役后**没有任何执行器产出或认识它**，`X.方法(实参)` 一律编译成
    #: `GET_ATTR` + `CALL`（语义相同，本来 Python VM / Rust VM 走的就是这条路）。
    #:
    #: 为什么还留着这个常量：
    #: ① `OP_NAMES` 是**按号排序从枚举生成的**，删掉 49 会让 50+ 的**名字下标整体
    #:    前移** ⇒ 端上 `opcode_names` 与宿主对不上（M237 的教训：绝不重写下标）；
    #: ② 老字节码（`--load-bytecode`）读到 49 时，宿主能报「METHOD_CALL 已退役」
    #:    而不是含糊的「未知指令」。
    METHOD_CALL = 49
    #: **M231（块级作用域）**：把单元表里第  格换成一个**新单元**（空）。
    #:
    #: 为什么需要它：闭包抓的是**单元**（ 的 Rc）。要让「每一轮循环造出来的
    #: 闭包抓到各自那一轮的值」，就得在这一轮开头把那个单元换新 —— 之前创建的
    #: 闭包仍握着旧单元（值留在里面），互不干扰。
    #: 只有**被闭包捕获的**变量才发这条（没被捕获的在槽位里每轮覆盖，本来就对）。
    NEW_CELL = 50
    #: **M247（P1 超指令）**：`LOAD_FAST a + LOAD_FAST b + BIN_OP c` 合成一条。
    #:
    #: 循环体里最常见的形状 —— `甲 = 甲 + i` 就是三条变一条，派发次数砍掉 2/3。
    #: 栈效果与那三条**完全等价**（压一个结果）。
    #:
    #: 🔴 **兼容策略**（M247 / D136）：**不需要「字节码格式版本」** ——
    #: `Op` 显式赋号（只增不改）+ `cache.py` 的键已含基石版本与 `FORMAT` +
    #: 两个前端本就产同一份（conformance 的 `bytecode.checksum` 逐字盯着）。
    BIN_FF = 51
    #: **M247**：`LOAD_FAST a + LOAD_CONST b + BIN_OP c` 合成一条。
    #: 📌 这个形状（`x + 1` / `s * 2`）**比 `BIN_FF` 常见得多，才是收益主力**。
    BIN_FC = 52
    #: **M247 扩展**：`LOAD_GLOBAL a + LOAD_GLOBAL b + BIN_OP c`。
    #:
    #: 为什么需要这一对：**顶层代码的变量是全局的**（走 `LOAD_GLOBAL`），
    #: 而 `BIN_FF`/`BIN_FC` 只认 `LOAD_FAST` ⇒ 脚本级的循环一条都吃不到。
    #: 教程和示例大量是顶层循环，所以这一对才是「示例也能变快」的关键。
    BIN_GG = 53
    #: **M247 扩展**：`LOAD_GLOBAL a + LOAD_CONST b + BIN_OP c`（`总 = 总 + 1` 最常见）。
    BIN_GC = 54
    #: **M295**：`LOAD_FAST a + LOAD_FAST b + <一条压值的指令> + SET_ITEM` 合成一条。
    #:
    #: `字典[i] = 表达式` 是最热的三类语句之一（另两类是 `d[i]` 读、`列表.追加`）。
    #: 拆开是 4 条指令（两个 LOAD + 算值 + SET_ITEM），派发占了大半成本；
    #: 合成一条之后 `a` / `b` 直接给「容器槽」与「键槽」，值仍从**栈顶**取
    #: —— 那条压值的指令原样留着（`BIN_GC` 之类已经是被融合过的）。
    #:
    #: 语义与那四条**完全等价**，包括报错位置：行列取 `SET_ITEM` 的
    #: （`「文本」不能按下标赋值` 这类错要指方括号那一列）。
    SETITEM_FF = 55
    #: **M295**：同上，但容器与键都是**全局名**（顶层循环里最常见）。
    SETITEM_GG = 56
    #: **M320（记录类型）**：栈 [记录名, 字段名×a, 默认值×(a-b)] → 记录类型。
    #: `a` = 字段总数，`b` = 必填字段数（带默认值的字段连续排在后面）。
    BUILD_RECORD = 57
    #: **M322（无参方法调用融合）**：`LOAD_FAST a + GET_ATTR b + CALL 0` 合成一条。
    #:
    #: `a` = 接收者局部槽，`b` = 方法名下标，`c` = 原 `GET_ATTR` 的列（报错定位用；
    #: 调用点列仍在 `line/col` 上）。语义与那三条**完全等价**（结果压一个值）。
    CALLM_FF = 58
    #: **M322**：同上，但接收者是全局名（`a` = 全局名下标）。
    CALLM_GG = 59


#: 指令号 → 名字（按号排序，C 头生成依赖此顺序）
OP_NAMES: list[str] = [
    name for name, _ in sorted(
        ((k, v) for k, v in vars(Op).items() if not k.startswith("_")),
        key=lambda kv: kv[1])
]

#: 名字 → 指令号
OP_BY_NAME: dict[str, int] = {name: i for i, name in enumerate(OP_NAMES)}

#: 每条指令的操作数个数（反汇编用）
OP_ARITY = {
    Op.HALT: 0,
    Op.LOAD_CONST: 1,
    Op.LOAD_GLOBAL: 1,
    Op.STORE_GLOBAL: 1,
    Op.LOAD_FAST: 1,
    Op.STORE_FAST: 1,
    Op.LOAD_DEREF: 1,
    Op.STORE_DEREF: 1,
    Op.LOAD_CELL: 1,
    Op.NEW_CELL: 1,
    Op.BIN_FF: 3,      # M247：a=局部槽1 b=局部槽2 c=二元运算
    Op.BIN_FC: 3,
    Op.BIN_GG: 3,      # M247：a=全局名1 b=全局名2 c=二元运算
    Op.BIN_GC: 3,      # M247：a=全局名 b=常量下标 c=二元运算      # M247：a=局部槽 b=常量下标 c=二元运算
    Op.SETITEM_FF: 2,  # M295：a=容器槽 b=键槽（值在栈顶）
    Op.SETITEM_GG: 2,  # M295：a=容器名 b=键名
    Op.CALLM_FF: 2,    # M322：a=接收者槽 b=方法名（c 存取属性列，仅报错定位）
    Op.CALLM_GG: 2,    # M322：a=接收者名 b=方法名
    Op.POP_TOP: 0,
    Op.DUP_TOP: 0,
    Op.ROT_TWO: 0,
    Op.ROT_THREE: 0,
    Op.BIN_OP: 1,
    Op.UNARY_OP: 1,
    Op.COMPARE: 1,
    Op.JUMP: 1,
    Op.POP_JUMP_IF_FALSE: 1,
    Op.POP_JUMP_IF_TRUE: 1,
    Op.JUMP_IF_FALSE_OR_POP: 1,
    Op.CALL: 2,
    Op.RETURN: 0,
    Op.MAKE_FUNCTION: 2,
    Op.BUILD_LIST: 1,
    Op.BUILD_DICT: 1,
    Op.GET_ATTR: 1,
    Op.SET_ATTR: 1,
    Op.GET_ITEM: 0,
    Op.SET_ITEM: 0,
    Op.GET_ITER: 0,
    Op.FOR_ITER: 1,
    Op.IMPORT: 3,
    Op.DUP_TWO: 0,
    Op.LOOP_SETUP: 1,
    Op.SETUP_LOOP: 2,
    Op.POP_BLOCK: 0,
    Op.BREAK_LOOP: 0,
    Op.CONTINUE_LOOP: 0,
    Op.STORE_LAST: 0,
    Op.SETUP_TRY: 2,
    Op.POP_TRY: 0,
    Op.THROW: 0,
    Op.CHECK_SIGNAL: 1,
    Op.MATCH_EXC: 0,
    Op.END_FINALLY: 0,
    Op.BUILD_CLASS: 2,
    Op.BUILD_RECORD: 2,
    Op.UNPACK: 1,
    Op.LIST_APPEND: 0,
    Op.BUILD_SLICE: 1,
    Op.METHOD_CALL: 2,     # 退役（M287）：只为反汇编老字节码保留
}


# --- 子操作码 ---------------------------------------------------------------

class BinOp:
    ADD = 0
    SUB = 1
    MUL = 2
    DIV = 3
    FLOORDIV = 4
    MOD = 5
    POW = 6
    # M318：位运算（字节码契约，必须与 frontend/src/opcodes.rs、walk.rs 一致）
    BITAND = 7
    BITOR = 8
    BITXOR = 9
    SHL = 10
    SHR = 11


SYMBOL_TO_BINOP = {
    "+": BinOp.ADD, "-": BinOp.SUB, "*": BinOp.MUL, "/": BinOp.DIV,
    "//": BinOp.FLOORDIV, "%": BinOp.MOD, "**": BinOp.POW,
    "&": BinOp.BITAND, "|": BinOp.BITOR, "^": BinOp.BITXOR,
    "<<": BinOp.SHL, ">>": BinOp.SHR,
}
BINOP_TO_SYMBOL = {v: k for k, v in SYMBOL_TO_BINOP.items()}


class UnOp:
    NEG = 0
    NOT = 1


SYMBOL_TO_UNOP = {"-": UnOp.NEG, "非": UnOp.NOT}


class CmpOp:
    """比较运算码。

    0–5 是 **C VM 认识的快路径**（见 cvm/include/opcodes.h 的 JS_CMP_*），
    6–9 是 M23.2 新增的语义比较：C 侧 ``compare_fast`` 只处理 0–5，
    其余一律回落宿主回调 ``host->compare``，因此新增它们**不需要改 C 代码**。
    若将来要在 C 里加速这几个码，必须同步 cvm/include/opcodes.h。
    """

    EQ = 0
    NE = 1
    LT = 2
    GT = 3
    LE = 4
    GE = 5
    #: 成员测试（M23.2）：`x 在 列表` / `x 不在 列表`
    IN = 6
    NOT_IN = 7
    #: 同一性判断（M23.2）：`x 是 空` / `x 不是 空`
    IS = 8
    IS_NOT = 9


SYMBOL_TO_CMPOP = {
    "==": CmpOp.EQ, "!=": CmpOp.NE, "<": CmpOp.LT,
    ">": CmpOp.GT, "<=": CmpOp.LE, ">=": CmpOp.GE,
    "在": CmpOp.IN, "不在": CmpOp.NOT_IN,
    "是": CmpOp.IS, "不是": CmpOp.IS_NOT,
}


class ParamKind:
    """形参种类（M25）：决定 C 侧 `bind_args` 谁负责收集多余实参。

    生成到 `cvm/include/opcodes.h` 的 `JS_PARAM_*`。
    """

    #: 普通参数：位置与关键字都能绑
    NORMAL = 0
    #: `*参数`：多余的位置实参打包成列表
    VARARGS = 1
    #: `**选项`：未匹配的关键字打包成字典
    VARKW = 2
CMPOP_TO_SYMBOL = {v: k for k, v in SYMBOL_TO_CMPOP.items()}


# ---------------------------------------------------------------------------
# 指令 / 代码对象 / 编译结果
# ---------------------------------------------------------------------------

@dataclass
class Instr:
    op: int
    a: int = 0
    b: int = 0
    c: int = 0
    line: int = 0
    col: int = 0
    #: 若这条指令是**某个语句的第一条指令**，这里是那个语句的行号，否则 0。
    #: 调试器（B5）靠它认出「语句边界」：栈机没有这种事件，但编译器知道。
    #: 放在指令上而不是另开一张表，是为了让 VM 主循环里的一次判断就够了
    #: （实测：+15% → 更低；挂调试器才有这个开销，不挂时只多一次属性读取）。
    #: 注意 `as_tuple()` 仍是 6 元组——C 侧与跨语言宿主的布局不受影响。
    stmt_line: int = 0

    def as_tuple(self) -> tuple[int, int, int, int, int, int]:
        return (self.op, self.a, self.b, self.c, self.line, self.col)


@dataclass
class Code:
    """一个函数（或模块主代码）的字节码。"""

    name: str = "<模块>"
    params: list[str] = field(default_factory=list)
    param_idx: list[int] = field(default_factory=list)  # 参数名在 names[] 的下标
    #: 每个参数分到哪个位置：二选一，另一个为 -1。
    #: 被内层函数捕获的参数（单元变量）不在局部槽里，
    #: 因此「第 i 个参数 → 第 i 个局部槽」并不成立，必须显式记录。
    param_local: list[int] = field(default_factory=list)
    #: 每个参数分到哪个单元（freevars/cellvars 部分）；非单元参数为 -1。
    param_cell: list[int] = field(default_factory=list)
    #: 形参种类（M25）：ParamKind.NORMAL / VARARGS / VARKW，与 params 对齐
    param_kind: list[int] = field(default_factory=list)
    instrs: list[Instr] = field(default_factory=list)
    nlocals: int = 0
    local_names: list[str] = field(default_factory=list)
    cellvars: list[str] = field(default_factory=list)   # 有序
    freevars: list[str] = field(default_factory=list)   # 有序
    #: 局部槽号 → 提示文本。仅给「本函数赋过值、外层也有同名变量」的槽位，
    #: 用于把「找不到名字」升级成一句说得清原因的中文提示。
    local_hints: dict[int, str] = field(default_factory=dict)
    firstlineno: int = 1
    #: 这段代码**来自哪个源文件**（M199 / E5）。空 = 模块入口文件。
    #: 只有「本地包展开进来的函数」才有值 —— 报错要显示包里那个文件，
    #: 不是入口脚本（否则行号在入口里根本不存在）。
    src_file: str = ""
    #: 该文件在「包内拼接源码」里的起始行（1 起）；0 = 不换算。
    src_start: int = 0
    #: **表基址**（M237）：这段代码所属模块的 `consts` / `names` / `kw_names` /
    #: `codes` 在**合并后**的总表里的起点。单模块时全是 0（行为与以前逐字节相同）。
    #:
    #: 🔴 为什么用「基址」而不是「重写指令里的下标」：运行期加载包时要把新模块的
    #: 四张表**追加**到当前执行器的表后面，如果重写指令就得知道「每条指令的
    #: a/b/c 里哪个是下标」—— 那张语义表没人维护，改错一个就是静默取错常量。
    #: 记基址只在**取表的那几处**加一次加法，指令一个字节都不用动，
    #: 字节码格式（跨语言契约）也不用变。
    consts_base: int = 0
    names_base: int = 0
    kw_base: int = 0
    codes_base: int = 0

    @property
    def stmt_marks(self) -> list[int]:
        """**语句起始表**：与 `instrs` 等长，第 i 项是「第 i 条指令对应的语句行号」。

        0 表示这条指令不是语句的第一条。这就是给 C 侧（与跨语言宿主）用的形态——
        Python VM 直接读 `Instr.stmt_line` 更快，但 C 侧的指令是扁平 int32 数组，
        再塞一个字段就要动指令宽度（6→7），而**跨语言字节码格式**是公开契约，
        为一个调试功能改它不划算。所以另发一张平行的 int32 表（M40）。

        长度不足的位置按 0 处理，所以旧产物/缺表也不会出错。
        """
        return [ins.stmt_line for ins in self.instrs]

    @property
    def ncells(self) -> int:
        return len(self.cellvars) + len(self.freevars)


@dataclass
class CompiledModule:
    """一个模块编译后的全部产物；C 侧只需这几张扁平数组。"""

    consts: list[Any] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    kw_names: list[list[str]] = field(default_factory=list)
    codes: list[Code] = field(default_factory=list)
    main: int = 0
    filename: str = "<输入>"


def 合并模块(主: "CompiledModule", 新: "CompiledModule") -> int:
    """把 `新` 的四张表**追加**到 `主` 后面，返回 `新` 的 main 在合并后的下标（M237）。

    这是「运行期加载包」的地基：一个执行器的全局作用域只能有一份主代码，
    但可以持有**多份**模块的表 —— 只要每份 `Code` 记得自己的表从哪开始
    （`consts_base` 等四个字段），取值时加上基址就取对了。

    🔴 为什么**不重写指令里的下标**：那需要一张「每条指令的 a/b/c 里哪个是
    常量/名字/代码下标」的语义表，而那张表没有任何东西在维护它 —— 漏一个就是
    **静默取到别的常量**（不报错、结果错）。记基址只在取表处加一次加法，
    指令一个字节都不动，跨语言字节码格式（公开契约）也不用变。

    ⚠️ 合并后 `主.filename` / `主.main` 保持原样：主程序的入口不变，
    新模块的入口由返回值给出（调用方拿它建一个帧跑）。
    """
    consts_base = len(主.consts)
    主.consts.extend(新.consts)
    names_base = len(主.names)
    主.names.extend(新.names)
    kw_base = len(主.kw_names)
    主.kw_names.extend(新.kw_names)
    codes_base = len(主.codes)
    for 码 in 新.codes:
        码.consts_base = consts_base
        码.names_base = names_base
        码.kw_base = kw_base
        码.codes_base = codes_base
    主.codes.extend(新.codes)
    return codes_base + 新.main


# ---------------------------------------------------------------------------
# 反汇编（调试用）
# ---------------------------------------------------------------------------

def disassemble(cmod: CompiledModule) -> str:
    out: list[str] = []
    for ci, code in enumerate(cmod.codes):
        head = f"── 代码对象 #{ci} {code.name}"
        if code.params:
            head += f"（参数：{'、'.join(code.params)}）"
        out.append(head)
        if code.local_names:
            out.append(f"   局部变量：{'、'.join(code.local_names)}")
        if code.cellvars:
            out.append(f"   单元变量：{'、'.join(code.cellvars)}")
        if code.freevars:
            out.append(f"   自由变量：{'、'.join(code.freevars)}")
        for i, ins in enumerate(code.instrs):
            name = OP_NAMES[ins.op]
            arity = OP_ARITY[ins.op]
            parts = []
            if arity >= 1:
                parts.append(_operand_text(cmod, ins.op, ins.a, 0))
            if arity >= 2:
                parts.append(_operand_text(cmod, ins.op, ins.b, 1))
            if arity >= 3:
                parts.append(_operand_text(cmod, ins.op, ins.c, 2))
            out.append(f"   {i:>4} {name:<20}{' '.join(parts)}"
                       f"   @{ins.line}:{ins.col}")
        out.append("")
    return "\n".join(out)


def _operand_text(cmod: CompiledModule, op: int, value: int,
                  which: int) -> str:
    if op == Op.LOAD_CONST:
        return f"const[{value}]={cmod.consts[value]!r}"
    if op in (Op.LOAD_GLOBAL, Op.STORE_GLOBAL, Op.GET_ATTR, Op.SET_ATTR):
        return f"name[{value}]={_name(cmod, value)!r}"
    if op == Op.IMPORT:
        if which == 0:
            return f"name[{value}]={_name(cmod, value)!r}"
        if which == 1:
            return "从python" if value else "标准库"
        return "无别名" if value < 0 else f"别名={_name(cmod, value)!r}"
    if op == Op.LOAD_FAST or op == Op.STORE_FAST:
        code = _owner_code(cmod, op)
        return f"local[{value}]"
    if op in (Op.LOAD_DEREF, Op.STORE_DEREF, Op.LOAD_CELL):
        return f"cell[{value}]"
    if op == Op.BIN_OP:
        return BINOP_TO_SYMBOL.get(value, str(value))
    if op == Op.UNARY_OP:
        return "取负" if value == UnOp.NEG else "非"
    if op == Op.COMPARE:
        return {v: k for k, v in SYMBOL_TO_CMPOP.items()}.get(value, str(value))
    if op in (Op.JUMP, Op.POP_JUMP_IF_FALSE, Op.POP_JUMP_IF_TRUE,
              Op.JUMP_IF_FALSE_OR_POP, Op.FOR_ITER):
        return f"→{value}"
    if op == Op.CALL:
        if which == 0:
            return f"args={value}"
        return "无关键字" if value < 0 else f"kw={cmod.kw_names[value]}"
    if op in (Op.CALLM_FF, Op.CALLM_GG):
        if which == 0:
            if op == Op.CALLM_FF:
                return f"local[{value}]"
            return f"name[{value}]={_name(cmod, value)!r}"
        return f"name[{value}]={_name(cmod, value)!r}"
    if op == Op.MAKE_FUNCTION:
        if which == 0:
            return f"code#{value}"
        return f"cells={value}"
    if op == Op.BUILD_LIST:
        return f"n={value}"
    if op == Op.BUILD_RECORD:
        return f"fields={value}" if which == 0 else f"required={value}"
    if op == Op.BUILD_DICT:
        return f"pairs={value}"
    return str(value)


def _name(cmod: CompiledModule, idx: int) -> str:
    if 0 <= idx < len(cmod.names):
        return cmod.names[idx]
    return f"?{idx}"


def _owner_code(cmod: CompiledModule, op: int) -> Optional[Code]:
    """反汇编时用于把局部槽号解析成名字（尽力而为）。"""
    for code in cmod.codes:
        for ins in code.instrs:
            if ins.op == op:
                return code
    return None
