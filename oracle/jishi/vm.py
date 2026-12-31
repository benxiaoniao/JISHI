# -*- coding: utf-8 -*-
"""基石字节码虚拟机（M4a，Python 参考实现）。

职责：执行 ``compiler.py`` 产出的 ``CompiledModule``。
**语义一律委托 ``runtime.py``**，本文件只负责「怎么走指令」，
从而与 ``interpreter.py``（树遍历）、C VM（M4b）严格一致，
由 ``tools/check_engines.py``（全语料 × 全执行器）与 `tests/test_m63_scope_engines.py` 保证。

几个刻意为之的设计：

- **中断/继续用异常穿透**：与树遍历完全一致（那边 ``RunBreak``/
  ``RunContinue`` 就是异常，天然穿透函数调用）。VM 捕获信号后逐层弹帧，
  直到找到带循环处理器的帧；一路没有循环就抛给用户，行为与树遍历一致。
- **未初始化的局部槽/闭包单元**用 ``_UNSET`` 哨兵，读取即报中文错误，
  而不是静默拿到 ``None``。
- **打印等 I/O 一律走 ``runtime.py``**，对拍测试才能用 ``redirect_stdout``
  抓到输出（这一点同样是 C VM 必须遵守的）。
"""

from __future__ import annotations

from typing import Any, Optional

from . import opcodes as O
from . import runtime as R
from .errors import (
    DebugQuit,
    Frame,
    JishiError,
    RunBreak,
    RunContinue,
    RunError,
    iter_size_changed,
    RunTypeError,
    SemanticNameError,
)
from .opcodes import (
    BINOP_TO_SYMBOL,
    CMPOP_TO_SYMBOL,
    SYMBOL_TO_CMPOP,
    BinOp,
    CmpOp,
    Op,
    UnOp,
)

#: 帧深度上限，与 C VM 一致
MAX_FRAMES = 1000

_UNSET: Any = object()

#: 返回值挂起哨兵（None 本身是合法返回值，不能用 None 占位）
_PENDING_NONE: Any = object()

#: 需要穿透帧继续传播的循环控制信号
_LOOP_SIGNALS = (RunBreak, RunContinue)

#: 「卸载类」信号：要一路穿过 `最终` 块，但**不该被 `捕获` 接住**。
#: 循环信号之外，调试器的「退出」（`DebugQuit`）也走这条路——它在 VM 里不是
#: Python 异常直接穿透就能了事的（主循环的 `except BaseException` 会把它当成
#: 用户程序的异常去分发），必须显式交给处理器链，让 `最终` 照跑（M39）。
_UNWIND_SIGNALS = _LOOP_SIGNALS + (DebugQuit,)


# ---------------------------------------------------------------------------
# 闭包单元 / 函数对象
# ---------------------------------------------------------------------------

class Cell:
    """闭包单元（一个可变的盒子），实现「外层改了内层看得到」。"""

    __slots__ = ("value",)

    def __init__(self, value: Any = _UNSET):
        self.value = value

    def __repr__(self):
        return "<单元 未赋值>" if self.value is _UNSET else f"<单元 {self.value!r}>"


class VmFunction:
    """字节码版基石函数。

    带 ``__call__``，因此可直接交给 Python 的高阶函数
    （``sorted(键=f)``、``map`` 等），与树遍历的 ``UserFunction`` 等价。
    """

    __slots__ = ("name", "code", "cells", "vm", "defaults")

    def __init__(self, name: str, code: O.Code, cells: list[Cell], vm: "VM",
                 defaults: Optional[list] = None):
        self.name = name
        self.code = code
        self.cells = cells
        self.vm = vm
        #: 与 code.params 对齐；None 表示无默认（值已在定义处求好，M7）
        self.defaults = defaults

    def __repr__(self):
        return f"<函数 {self.name}>"

    def __call__(self, *args, **kwargs):
        return self.vm.call_function(self, list(args), kwargs)


class _Handler:
    """异常处理器（SETUP_TRY 登记）。

    ``catch_ip``：异常分发入口（栈顶压异常对象后跳转）；
    ``finally_ip``：finally 代码入口（-1 表示纯捕获）；
    ``sp``：登记时的栈深度（分发时截栈用）。
    """

    __slots__ = ("catch_ip", "finally_ip", "region_end", "sp", "seq")

    def __init__(self, catch_ip: int, finally_ip: int, sp: int, seq: int,
                 region_end: int = -1):
        self.catch_ip = catch_ip
        self.finally_ip = finally_ip
        self.sp = sp
        self.seq = seq       # 块栈登记序号：越大越内层（越近）
        #: 捕获区右边界（M148，编译器写在 `SETUP_TRY` 的 c 上）：整条
        #: `尝试` 语句结束的位置。`catch_ip <= ip < region_end` ⇒ 本帧此刻
        #: 正在「处理这次捕获到的异常」，新抛的错误要挂它当「起因」。
        self.region_end = region_end


def _frames_to_trace(frames: list) -> list:
    """把当前帧栈翻成 `errors.Frame` 调用链（从外到内），供报错渲染（M40）。

    口径与树遍历**逐字对齐**，否则同一个错误在两个执行器里回溯长得不一样：

    - 每帧记「函数名 + **它的调用点**」，而不是「当前执行到第几行」——
      `errors.Frame` 的 `line` 语义就是调用点（见其定义），
      `_render_trace` 会印成 `加 ← 第 9 行`；
    - 调用点取自本帧的 `call_line`（`_do_call` 建帧时记的），最外层的模块主帧
      没有调用点、也不该出现在链里（它的「函数名」是 `<模块>`，不是用户写的
      函数）——所以跳过 frames[0]。
    """
    chain = []
    for fr in frames[1:]:
        name = fr.code.name
        # 匿名函数（`函数(x)：…` 脱糖）的 code.name 是编译器给的名字，报错里
        # 显示成「匿名函数」更好认（与树遍历的帧名口径一致）。
        if name.startswith("<"):
            name = "匿名函数"
        chain.append(Frame(name, fr.call_line or None, fr.call_col or None))
    return chain


class _Frame:
    """一个栈帧。所有帧共享 VM 的同一条值栈，帧只记住自己的栈底。

    ``loops`` 是循环处理器栈，元素为 ``(记录时的栈深度, 继续目标, 中断目标)``。
    ``handlers`` 是异常处理器栈；``pending_return`` 是被 finally 挂起的返回值。
    """

    __slots__ = ("code", "ip", "base", "locals", "cells", "loops",
                 "handlers", "handled", "pending_return", "block_seq",
                 "call_line", "call_col")

    def __init__(self, code: O.Code, ip: int, base: int,
                 locals_: list[Any], cells: list[Cell],
                 call_line: int = 0, call_col: int = 0):
        self.code = code
        self.ip = ip
        self.base = base
        self.locals = locals_
        self.cells = cells
        self.loops: list[tuple[int, int, int]] = []
        self.handlers: list[_Handler] = []
        #: 「正在处理的异常」（M148）：元素是 `(异常对象, 捕获区左界, 右界)`。
        #:
        #: 分发到某个 `捕获` 时记一条；**不主动清**，靠 ip 判断还作不作数
        #: （`左界 <= ip < 右界` 才算「还在处理它」）。为什么不显式压/弹：
        #: 弹出需要一个「捕获区结束」的指令，而那要求改字节码；用区间判断
        #: 则**零指令开销**，异常路径才多走几步。
        #: 长度不会长：压之前会把「不包含新捕获入口」的旧条目剪掉（见
        #: `_note_handled`），所以最多等于嵌套深度。
        self.handled: list[tuple[Any, int, int]] = []
        self.pending_return: Any = _PENDING_NONE
        self.block_seq: int = 0
        #: 本帧是**从哪里被调进来的**（调用点，1 基行列）：调试器的调用栈要它。
        #: 模块主帧没有调用点，留 0（与树遍历里「模块顶层」一致）。
        self.call_line = call_line
        self.call_col = call_col


# ---------------------------------------------------------------------------
# 虚拟机
# ---------------------------------------------------------------------------

class VM:
    def __init__(self, cmod: O.CompiledModule, filename: Optional[str] = None):
        self.cmod = cmod
        self.filename = filename or cmod.filename
        self.consts = cmod.consts
        self.names = cmod.names
        self.kw_names = cmod.kw_names
        self.codes = cmod.codes
        self.globals: dict[str, Any] = R.new_builtins()
        #: M335：每次执行一份的模块实例缓存（`导入 X` 返回同一份模块对象）
        self._基石库模块缓存: dict[str, Any] = {}
        self._宿主模块缓存: dict[str, Any] = {}
        self.stack: list[Any] = []
        self.frames: list[_Frame] = []
        #: 最近一次顶层表达式语句的值（REPL 回显用）
        self.last_value: Any = None
        #: 调试器（M39 · B5）：非 None 时**每条指令**都会回调它的 `before_instr`，
        #: 由它按「语句起始标记」决定要不要暂停。不挂调试器时只有一个 `is not None`
        #: 判断，对性能的影响就是这一次判断。
        self.debugger: Optional[Any] = None
        #: 最近一次「非字节码直接调用」的调用点（M39）：绑定方法
        #: （`实例.方法()`）会绕道 `R.call_value` 再进 `VmFunction.__call__`，
        #: 拿它当帧的调用点，调试器的调用栈才显示得对。
        self._pending_call_site: tuple[int, int] = (0, 0)

    # -- 对外入口 -----------------------------------------------------------

    def run(self) -> Any:
        """执行模块主代码，返回最后一个顶层表达式语句的值。"""
        main = self.codes[self.cmod.main]
        frame = _Frame(main, 0, 0, [_UNSET] * main.nlocals,
                       [Cell() for _ in range(main.ncells)])
        self.frames.append(frame)
        R.进入执行器(self)          # M237：`包.加载` 要用它把自己编进**本 VM** 的表
        try:
            self._execute(stop_at=None)
        finally:
            R.离开执行器()
            self.frames.clear()
        return self.last_value

    def 跑子模块(self, 子模块) -> Any:
        """把另一个模块**编进本 VM** 并执行它的主代码（M237 运行期加载包）。

        步骤：`O.合并模块` 把子模块的四张表追加到本模块（并给它的每个 Code
        设基址）→ 拿它的 main 建一个帧 → 跑。

        🔴 为什么必须「编进来」而不是「另起一个 VM 跑完再把函数搬过来」：
        函数对象 `VmFunction` 的 `code` 里的常量/名字下标都是**相对本模块**的，
        搬过去就会取到别的常量 —— 那是**静默算错**，比报错难查得多（M145 老坑）。
        合并之后子模块的 Code 带着基址，取表时加一下就对了。
        """
        main_idx = O.合并模块(self.cmod, 子模块)
        # ⚠️ `self.consts` 等是 `cmod.consts` 的**同一个 list 对象**，
        #    所以 extend 之后这边自动就能取到（不要再赋一次值）。
        code = self.codes[main_idx]
        frame = _Frame(code, 0, 0, [_UNSET] * code.nlocals,
                       [Cell() for _ in range(code.ncells)])
        self.frames.append(frame)
        try:
            self._execute(stop_at=frame)
        finally:
            if self.frames and self.frames[-1] is frame:
                self.frames.pop()
        return self.last_value

    def call_function(self, fn: VmFunction, args: list,
                      kwargs: Optional[dict] = None) -> Any:
        """Python 侧回调基石函数（高阶函数场景），可重入。

        循环控制信号不在此拦截 —— 与树遍历一致，让它穿透回最近的循环。
        """
        code = fn.code
        # ⚠️ **参数绑定的报错位置用「调用点」，不是函数定义处**（R6.7）。
        #
        # `call_function` 是「Python 侧回流」的入口：内建方法回调（`列表.映射(f)`）、
        # 用户类方法（`o.方法()`）都从这里进来。此时 `_pending_call_site` 正是
        # 「谁触发了这次回流」——把它当绑定位置，报错就落在**用户写的那一行**上。
        #
        # 以前写死 `code.firstlineno, col=1`：`o.方法()` 少给参数时，VM 报函数
        # **定义处**（`2:1`），而树遍历与两个宿主报**调用点**（`5:5`）——
        # 同一件事三个执行器给两个答案（R6.6 登记，R6.7 修）。
        bind_line, bind_col = self._pending_call_site
        if not bind_line:
            bind_line, bind_col = code.firstlineno, 1
        locals_, values = self._bind(code, args, kwargs or {},
                                     line=bind_line, col=bind_col,
                                     defaults=fn.defaults)
        frame_cells = [Cell() for _ in code.cellvars] + list(fn.cells)
        self._store_cells(code, frame_cells, values)
        base = len(self.stack)
        self.stack.append(None)                     # 返回值占位
        line, col = bind_line, bind_col
        frame = _Frame(code, 0, base, locals_, frame_cells,
                       call_line=line, call_col=col)
        self.frames.append(frame)
        try:
            self._execute(stop_at=frame)
        finally:
            if self.frames and self.frames[-1] is frame:
                self.frames.pop()
        value = self.stack[base]
        del self.stack[base:]
        return value

    # -- 调试器：「查看 表达式」（M39 · B5）----------------------------------

    def eval_in_frame(self, code: O.Code, frame: "_Frame") -> Any:
        """在 `frame` 的**局部槽与闭包单元上**执行一小段代码，返回它的值。

        调试器「查看 单价 * 数量」要的是**暂停那一刻**的值，所以这里不新建
        环境：小代码对象与所在帧共用同一个 `locals` 列表和同一组 `Cell`，
        `LOAD_FAST` / `LOAD_DEREF` 因此直接读到眼前的值。

        与 `call_function` 的三点不同：① 不绑定参数；② 重入边界是这个小帧，
        于是求值过程中出错只影响求值本身，不会把外层帧带下水；
        ③ 无论成败都把栈恢复原样（求值失败不能污染正在被调试的程序）。
        """
        base = len(self.stack)
        self.stack.append(None)                 # 返回值占位
        sub = _Frame(code, 0, base, frame.locals, frame.cells)
        self.frames.append(sub)
        try:
            self._execute(stop_at=sub)
            return self.stack[base]
        finally:
            if self.frames and self.frames[-1] is sub:
                self.frames.pop()
            del self.stack[base:]

    # -- 参数绑定 -----------------------------------------------------------

    def _bind(self, code: O.Code, args: list, kwargs: dict, *,
              line: int, col: int,
              defaults: Optional[list] = None) -> tuple[list[Any], list[Any]]:
        """把实参绑到形参上，返回 ``(locals, 参数值列表)``。

        报错措辞与树遍历 ``_eval_call`` 逐字一致。
        ``defaults`` 是**紧凑尾部**（只有写了默认值的那些；**不是**与形参对齐
        的占位表）—— 尾部 ``len(defaults)`` 个「普通参数」有默认值，
        按 ``first_def = npos - len(defaults)`` 折算（M7；2026-10-11 改成这种
        表示法，好让「默认值是 `空`」不被误当成「没有默认值」）。
        M25 起支持 `*参数`（收多余位置实参成列表）与 `**选项`（收未匹配关键字成字典）。
        """
        params = code.params
        nparams = len(params)
        kinds = code.param_kind or [O.ParamKind.NORMAL] * nparams
        star_pos = next((i for i, k in enumerate(kinds)
                         if k == O.ParamKind.VARARGS), -1)
        dstar_pos = next((i for i, k in enumerate(kinds)
                          if k == O.ParamKind.VARKW), -1)
        # 能吃普通位置实参的个数 = *参数 之前的那些
        npos = nparams
        if star_pos >= 0:
            npos = star_pos
        elif dstar_pos >= 0:
            npos = dstar_pos

        if len(args) > npos and star_pos < 0:
            raise RunTypeError(
                f"函数「{code.name}」需要 {npos} 个参数，"
                f"但传了 {len(args) + len(kwargs)} 个",
                line=line, col=col, filename=self.filename)

        bound: dict[str, Any] = {}
        for i in range(min(len(args), npos)):
            bound[params[i]] = args[i]
        if star_pos >= 0:
            bound[params[star_pos]] = list(args[npos:])
        for k, v in kwargs.items():
            if k in params[:npos]:
                bound[k] = v
            elif dstar_pos >= 0:
                extra = bound.setdefault(params[dstar_pos], {})
                extra[k] = v
            else:
                raise RunTypeError(
                    f"函数「{code.name}」没有叫「{k}」的参数",
                    line=line, col=col, filename=self.filename,
                    hint=f"它的参数是：{'、'.join(params[:npos])}")
        if dstar_pos >= 0:
            bound.setdefault(params[dstar_pos], {})
        # 默认值：紧凑尾部，按下标补（不能靠 `d is not None` —— 默认值可能就是 `空`）
        ds = defaults or []
        first_def = npos - len(ds)
        for i in range(max(first_def, 0), npos):
            p = params[i]
            if p not in bound:
                bound[p] = ds[i - first_def]
        missing = [p for p in params[:npos] if p not in bound]
        if missing:
            raise RunTypeError(
                f"函数「{code.name}」缺少参数：{'、'.join(missing)}",
                line=line, col=col, filename=self.filename)

        locals_: list[Any] = [_UNSET] * code.nlocals
        values: list[Any] = []
        for i, p in enumerate(params):
            values.append(bound[p])
            slot = code.param_local[i]
            if slot >= 0:
                locals_[slot] = bound[p]
        return locals_, values

    def _store_cells(self, code: O.Code, cells: list[Cell],
                     values: list[Any]) -> None:
        """把落在闭包单元里的参数写进单元（单元变量不在局部槽里）。"""
        for i, v in enumerate(values):
            ci = code.param_cell[i]
            if ci >= 0:
                cells[ci].value = v

    # -- 报错辅助 -----------------------------------------------------------

    def _unbound(self, name: str, line: int, col: int,
                 hint: Optional[str] = None) -> JishiError:
        """局部变量「还没赋过值就被读」的报错（M40）。

        文案走 `runtime.unbound_local_error` 这个**单一来源**（树遍历与 C VM
        也调它）：对拍测试比的是 `(输出, 报错全文)` 整对，同一个程序在两个
        执行器里不但结果要一样，**报错也要逐字一样**。
        """
        return R.unbound_local_error(name, line=line, col=col,
                                     filename=self.filename, hint=hint)
    def _cell_name(self, code: O.Code, idx: int) -> str:
        """单元号 → 名字（单元变量在前、自由变量在后）。"""
        if idx < len(code.cellvars):
            return code.cellvars[idx]
        j = idx - len(code.cellvars)
        if 0 <= j < len(code.freevars):
            return code.freevars[j]
        return f"?单元{idx}"

    # -- 主循环 -------------------------------------------------------------

    def _execute(self, stop_at: Optional[_Frame]) -> None:
        stack = self.stack
        frames = self.frames
        # 🔴 M237：**基址在帧循环里取**（见下），所以这里不再预先绑死三张表。
        consts = self.consts
        names = self.names
        kw_names = self.kw_names
        codes = self.codes
        globs = self.globals
        filename = self.filename
        dbg = self.debugger

        while frames:
            frame = frames[-1]
            code = frame.code
            instrs = code.instrs
            # 🔴 M237：**本帧的四张表基址**。单模块时全是 0（行为与以前相同）；
            # 运行期加载包之后，包里的 Code 基址非 0 —— 所有「取表」的地方都要加它。
            # 放在帧循环里（不是函数头）是必须的：`call` 一条指令就换帧，
            # 换了帧就是换了模块。
            cbase = code.consts_base
            nbase = code.names_base
            kbase = code.kw_base
            gbase = code.codes_base
            frame_locals = frame.locals
            frame_cells = frame.cells
            base = frame.base
            local_names = code.local_names
            ip = frame.ip

            try:
                while True:
                    ins = instrs[ip]
                    if dbg is not None:
                        # 调试钩子（M39 · B5）：只读，不改任何状态。**只在语句
                        # 起始指令上回调**——「是不是语句起始」由编译器标在指令
                        # 上（`Instr.stmt_line`），这里一次属性读取就够。
                        # 实测：挂上（哪怕从不暂停）比不挂慢约 13%；不挂调试器时
                        # 只有这一次 `is not None` 判断，几十纳秒。
                        # 「退出」时回调里会抛 `DebugQuit` 穿透出去。
                        stmt_line = ins.stmt_line
                        if stmt_line:
                            dbg.before_statement(stmt_line, frame)
                    op = ins.op
                    ip += 1

                    # === 最热路径：加载 / 存储 / 算术 / 跳转 ===
                    if op == Op.LOAD_FAST:
                        v = frame_locals[ins.a]
                        if v is _UNSET:
                            frame.ip = ip
                            raise self._unbound(
                                local_names[ins.a]
                                if ins.a < len(local_names) else f"${ins.a}",
                                ins.line, ins.col,
                                hint=code.local_hints.get(ins.a))
                        stack.append(v)
                    elif op == Op.LOAD_CONST:
                        stack.append(consts[cbase + ins.a])
                    elif op == Op.STORE_FAST:
                        frame_locals[ins.a] = stack.pop()
                    elif op == Op.BIN_OP:
                        r = stack.pop()
                        l = stack.pop()
                        stack.append(R.apply_binop(
                            BINOP_TO_SYMBOL[ins.a], l, r,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.BIN_GG or op == Op.BIN_GC:
                        # M247 扩展：顶层变量的超指令。`a` 是**名字下标**（不是槽）。
                        # ⚠️ 未绑定检查走 `lookup_name`（带「是不是漏了 import」那套提示），
                        #    与 `LOAD_GLOBAL` 逐字相同 —— 否则「顶层变量写错名」在
                        #    融合前后报不同的错。
                        n1 = names[nbase + ins.a]
                        try:
                            l = globs[n1]
                        except KeyError:
                            frame.ip = ip
                            raise R.lookup_name(n1, globs, line=ins.line,
                                                col=ins.col, filename=filename)
                        if op == Op.BIN_GG:
                            n2 = names[nbase + ins.b]
                            try:
                                r = globs[n2]
                            except KeyError:
                                frame.ip = ip
                                raise R.lookup_name(n2, globs, line=ins.line,
                                                    col=ins.col, filename=filename)
                        else:
                            r = consts[cbase + ins.b]
                        stack.append(R.apply_binop(
                            BINOP_TO_SYMBOL[ins.c], l, r,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.BIN_FF or op == Op.BIN_FC:
                        # M247：超指令。`a` 是局部槽；`b` 是局部槽（FF）或常量下标（FC）；
                        # `c` 是二元运算。
                        # ⚠️ 局部槽要**未绑定检查** —— 语义必须与分开的三条逐字相同。
                        l = frame_locals[ins.a]
                        if l is _UNSET:
                            frame.ip = ip
                            raise self._unbound(
                                local_names[ins.a]
                                if ins.a < len(local_names) else f"${ins.a}",
                                ins.line, ins.col,
                                hint=code.local_hints.get(ins.a))
                        if op == Op.BIN_FF:
                            r = frame_locals[ins.b]
                            if r is _UNSET:
                                frame.ip = ip
                                raise self._unbound(
                                    local_names[ins.b]
                                    if ins.b < len(local_names) else f"${ins.b}",
                                    ins.line, ins.col,
                                    hint=code.local_hints.get(ins.b))
                        else:
                            r = consts[cbase + ins.b]
                        stack.append(R.apply_binop(
                            BINOP_TO_SYMBOL[ins.c], l, r,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.COMPARE:
                        r = stack.pop()
                        l = stack.pop()
                        stack.append(R.apply_compare(
                            CMPOP_TO_SYMBOL[ins.a], l, r,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.JUMP:
                        ip = ins.a
                    elif op == Op.POP_JUMP_IF_FALSE:
                        if not R.truthy(stack.pop()):
                            ip = ins.a
                    elif op == Op.POP_JUMP_IF_TRUE:
                        if R.truthy(stack.pop()):
                            ip = ins.a
                    elif op == Op.POP_TOP:
                        stack.pop()

                    # === 全局名字 ===
                    elif op == Op.LOAD_GLOBAL:
                        name = names[nbase + ins.a]
                        try:
                            stack.append(globs[name])
                        except KeyError:
                            frame.ip = ip
                            raise R.lookup_name(name, globs, line=ins.line,
                                                col=ins.col,
                                                filename=filename)
                    elif op == Op.STORE_GLOBAL:
                        globs[names[nbase + ins.a]] = stack.pop()

                    # === 闭包 ===
                    elif op == Op.LOAD_DEREF:
                        v = frame_cells[ins.a].value
                        if v is _UNSET:
                            frame.ip = ip
                            raise self._unbound(
                                self._cell_name(code, ins.a),
                                ins.line, ins.col)
                        stack.append(v)
                    elif op == Op.STORE_DEREF:
                        frame_cells[ins.a].value = stack.pop()
                    elif op == Op.LOAD_CELL:
                        stack.append(frame_cells[ins.a])
                    elif op == Op.NEW_CELL:
                        # M231：把这一格换成一个**新单元** —— 这一轮造出来的闭包
                        # 抓新单元，之前那些仍握着旧单元（值留在里面）。
                        # ⚠️ 只能换  那一段（自有的）；自由变量那一段
                        # 是外层的单元，换掉等于把外层的变量割断。
                        frame_cells[ins.a] = Cell()

                    # === 栈操作 ===
                    elif op == Op.DUP_TOP:
                        stack.append(stack[-1])
                    elif op == Op.DUP_TWO:
                        stack.extend(stack[-2:])
                    elif op == Op.ROT_TWO:
                        stack[-1], stack[-2] = stack[-2], stack[-1]
                    elif op == Op.ROT_THREE:
                        stack[-3], stack[-2], stack[-1] = (
                            stack[-1], stack[-3], stack[-2])

                    # === 一元运算与短路 ===
                    elif op == Op.UNARY_OP:
                        v = stack.pop()
                        stack.append(R.apply_unary(
                            "-" if ins.a == UnOp.NEG else "非", v,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.JUMP_IF_FALSE_OR_POP:
                        if R.truthy(stack[-1]):
                            stack.pop()
                        else:
                            ip = ins.a

                    # === 调用与返回 ===
                    elif op == Op.CALL:
                        nargs = ins.a
                        kwi = ins.b
                        if kwi >= 0:
                            knames = kw_names[kbase + kwi]
                        else:
                            knames = ()
                        nkw = len(knames)
                        fn_base = len(stack) - (1 + nargs + nkw)
                        fn = stack[fn_base]
                        ret = self._do_call(
                            frame, fn_base, nargs, knames, nkw, ins)
                        if ret is None:      # 压了新帧：回外层重新同步
                            frame.ip = ip
                            break
                        # 内建 / 标准库 / Python 生态：结果已压栈
                    elif op == Op.CALLM_FF or op == Op.CALLM_GG:
                        # **M322**：`LOAD_x a + GET_ATTR b + CALL 0` 合一的超指令
                        # （无参方法调用）。语义与逐条执行完全等价：
                        #   取属性报错用原 GET_ATTR 的列（ins.c），
                        #   调用点 / 调用报错用 CALL 的列（ins.col）。
                        if op == Op.CALLM_FF:
                            obj = frame_locals[ins.a]
                            if obj is _UNSET:
                                frame.ip = ip
                                raise self._unbound(
                                    local_names[ins.a]
                                    if ins.a < len(local_names) else f"${ins.a}",
                                    ins.line, ins.col,
                                    hint=code.local_hints.get(ins.a))
                        else:
                            n1 = names[nbase + ins.a]
                            try:
                                obj = globs[n1]
                            except KeyError:
                                frame.ip = ip
                                raise R.lookup_name(n1, globs, line=ins.line,
                                                    col=ins.col, filename=filename)
                        try:
                            m = R.get_attr(obj, names[nbase + ins.b],
                                           line=ins.line, col=ins.c,
                                           filename=filename)
                        except JishiError as _e:
                            if op == Op.CALLM_FF:
                                _名 = (local_names[ins.a]
                                       if ins.a < len(local_names) else "")
                                _模 = globs.get(_名)
                                if (isinstance(_模, R.Module)
                                        and obj is not _模):
                                    R._追加阴影提示(
                                        _e, _名, names[nbase + ins.b],
                                        R.type_name(obj))
                            raise
                        stack.append(m)
                        ret = self._do_call(frame, len(stack) - 1, 0, (), 0, ins)
                        if ret is None:      # 压了新帧：回外层重新同步
                            frame.ip = ip
                            break
                    elif op == Op.RETURN:
                        value = stack.pop()
                        nxt = self._return_via_finally(frame, value)
                        if nxt >= 0:
                            ip = nxt           # try 块内：先去执行 finally
                        else:
                            del stack[base:]
                            stack.append(value)
                            frames.pop()
                            if frame is stop_at or not frames:
                                return
                            break             # 回到调用者帧继续执行
                    elif op == Op.MAKE_FUNCTION:
                        ncells = ins.b
                        ndefaults = ins.c
                        if ndefaults:
                            tail_values = stack[-ndefaults:]
                            del stack[-ndefaults:]
                            # 🔴 直接存**紧凑尾部**，**不要**扩成与形参表等长
                            # （以前用 `None` 占位 → 与「默认值是 `空`」撞车，
                            # `f(a, b = 空)` 省略 b 会误报缺少参数；2026-10-11 修）。
                            # 尾部这 `ndefaults` 个「普通参数」有默认值（M25：
                            # `*参数` / `**选项` 不参与默认值），绑定侧按
                            # `first_def = npos - ndefaults` 折算即可。
                            defaults = list(tail_values)
                        else:
                            defaults = None
                        if ncells:
                            cells = stack[-ncells:]
                            del stack[-ncells:]
                        else:
                            cells = []
                        stack.append(VmFunction(codes[gbase + ins.a].name,
                                                codes[gbase + ins.a], cells, self,
                                                defaults=defaults))

                    # === 类定义（M5b）===
                    elif op == Op.BUILD_CLASS:
                        n = ins.a
                        has_base = bool(ins.b)
                        name = stack.pop()
                        methods = {}
                        if n:
                            fns = stack[-n:]
                            del stack[-n:]
                            for fn in fns:
                                methods[fn.name] = fn
                        # ⚠️ **这两个名字曾经就叫 `base` / `has_base`，把帧的栈基址
                        # 覆盖掉了**（R6 开工前查别的 bug 时顺手抓到）：
                        # 外层 `while frames:` 每个帧只 `base = frame.base` 赋一次，
                        # 而 `RETURN` / `END_FINALLY` 用的是那个 `base`
                        # （`del stack[base:]`）。类一建，「基址」就变成了
                        # 「类的基类」（无基类时是 `None`）—— `del stack[None:]`
                        # 等价于 `del stack[0:]`，**把整个求值栈清空**。
                        # 症状：「**在函数里定义类**」这个再普通不过的写法，
                        # 函数返回后调用方拿到的是**上一个值**（错误信息还指着调用行，
                        # 看起来像「打印不能调用」这种莫名其妙的话）。
                        # 为什么一直没暴露：模块帧不收 RETURN（以 HALT 结束），
                        # 所以「模块级定义类」侥幸没事；C VM / Node / Rust 各自实现，
                        # 用的是 `baseCls` 这种不同名字，也都没事 ——
                        # **只有 Python VM 中了**。现在改名叫 `cls_base`。
                        # 守门：`tests/test_m63_vm_scope.py`。
                        cls_base = None
                        if has_base:
                            cls_base = stack.pop()
                        stack.append(R.JishiClass(name, methods, base=cls_base))

                    # === 记录类型（M320）===
                    elif op == Op.BUILD_RECORD:
                        n_fields = ins.a
                        n_required = ins.b
                        dcount = n_fields - n_required
                        if dcount:
                            defaults = stack[-dcount:]
                            del stack[-dcount:]
                        else:
                            defaults = []
                        if n_fields:
                            fnames = stack[-n_fields:]
                            del stack[-n_fields:]
                        else:
                            fnames = []
                        rname = stack.pop()
                        stack.append(R.JishiRecordClass(
                            rname, fnames, n_required, defaults))

                    # === 解包（M7）===
                    elif op == Op.UNPACK:
                        n = ins.a
                        # 编译器恒定发射：-1 表示无星号，>=0 是星号位置（M25）
                        star = ins.b
                        v = stack.pop()
                        items = R.unpack_values(
                            v, n, None if star < 0 else star,
                            line=ins.line, col=ins.col, filename=filename)
                        for item in reversed(items):
                            stack.append(item)

                    # === 容器与属性 ===
                    elif op == Op.BUILD_LIST:
                        n = ins.a
                        if n:
                            items = stack[-n:]
                            del stack[-n:]
                        else:
                            items = []
                        stack.append(items)
                    elif op == Op.BUILD_DICT:
                        n = ins.a
                        if n:
                            flat = stack[-(2 * n):]
                            del stack[-(2 * n):]
                        else:
                            flat = []
                        stack.append(R.build_dict(
                            [(flat[i], flat[i + 1])
                             for i in range(0, len(flat), 2)],
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.GET_ATTR:
                        _obj = stack.pop()
                        try:
                            # M335：名字表要加基址（`包.加载` 合并进来的代码块
                            # `names_base != 0`；漏了会取到主程序同下标的别的名字）
                            stack.append(R.get_attr(
                                _obj, names[nbase + ins.a],
                                line=ins.line, col=ins.col, filename=filename))
                        except JishiError as _e:
                            # M334：局部变量遮住同名模块 → 点名（三条执行器同提示）
                            if ip >= 2 and instrs[ip - 2].op == Op.LOAD_FAST:
                                _槽 = instrs[ip - 2].a
                                _名 = (local_names[_槽]
                                       if _槽 < len(local_names) else "")
                                _模 = globs.get(_名)
                                if (isinstance(_模, R.Module)
                                        and _obj is not _模):
                                    R._追加阴影提示(
                                        _e, _名, names[nbase + ins.a],
                                        R.type_name(_obj))
                            raise
                    elif op == Op.LIST_APPEND:
                        val = stack.pop()
                        obj = stack.pop()
                        m = R.get_attr(obj, "追加", line=ins.line,
                                       col=ins.col, filename=filename)
                        R.call_value(m, [val], {}, line=ins.line,
                                     col=ins.col, filename=filename)
                        stack.append(None)      # 追加返回空，保持 CALL 语义
                    elif op == Op.SET_ATTR:
                        val = stack.pop()
                        R.set_attr(stack.pop(), names[nbase + ins.a], val,
                                   line=ins.line, col=ins.col,
                                   filename=filename)
                    elif op == Op.GET_ITEM:
                        idx = stack.pop()
                        stack.append(R.get_item(
                            stack.pop(), idx,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.BUILD_SLICE:
                        # M18.1：按位标志从栈上取 start/stop/step 构造 slice
                        flags = ins.a
                        step = stack.pop() if (flags & 4) else None
                        stop = stack.pop() if (flags & 2) else None
                        start = stack.pop() if (flags & 1) else None
                        stack.append(R.make_slice(
                            start, stop, step,
                            line=ins.line, col=ins.col, filename=filename))
                    elif op == Op.SET_ITEM:
                        val = stack.pop()
                        idx = stack.pop()
                        R.set_item(stack.pop(), idx, val,
                                   line=ins.line, col=ins.col,
                                   filename=filename)
                    elif op == Op.SETITEM_FF or op == Op.SETITEM_GG:
                        # M295：超指令 —— 容器与键从**槽/名**直接取，值在栈顶。
                        # 语义与 `LOAD_x a; LOAD_x b; …; SET_ITEM` 逐字相同。
                        val = stack.pop()
                        if op == Op.SETITEM_FF:
                            obj = frame_locals[ins.a]
                            if obj is _UNSET:
                                frame.ip = ip
                                raise self._unbound(
                                    local_names[ins.a]
                                    if ins.a < len(local_names) else f"${ins.a}",
                                    ins.line, ins.col,
                                    hint=code.local_hints.get(ins.a))
                            idx = frame_locals[ins.b]
                            if idx is _UNSET:
                                frame.ip = ip
                                raise self._unbound(
                                    local_names[ins.b]
                                    if ins.b < len(local_names) else f"${ins.b}",
                                    ins.line, ins.col,
                                    hint=code.local_hints.get(ins.b))
                        else:
                            n1 = names[nbase + ins.a]
                            n2 = names[nbase + ins.b]
                            try:
                                obj = globs[n1]
                            except KeyError:
                                frame.ip = ip
                                raise R.lookup_name(n1, globs, line=ins.line,
                                                    col=ins.col, filename=filename)
                            try:
                                idx = globs[n2]
                            except KeyError:
                                frame.ip = ip
                                raise R.lookup_name(n2, globs, line=ins.line,
                                                    col=ins.col, filename=filename)
                        R.set_item(obj, idx, val,
                                   line=ins.line, col=ins.col,
                                   filename=filename)

                    # === 循环 ===
                    elif op == Op.GET_ITER:
                        obj = stack.pop()
                        try:
                            stack.append(iter(obj))
                        except TypeError:
                            frame.ip = ip
                            raise RunTypeError(
                                f"「{obj}」不能遍历，遍历需要列表、文本、集合或字典；自定义对象可以定义「迭代()」方法",
                                line=ins.line, col=ins.col,
                                filename=filename)
                    elif op == Op.FOR_ITER:
                        try:
                            stack.append(next(stack[-1]))
                        except StopIteration:
                            stack.pop()       # 耗尽：弹出迭代器
                            ip = ins.a
                        except RuntimeError:
                            # 集合 / 字典遍历中被改大小（同树遍历，D77 §二）
                            raise iter_size_changed(
                                line=ins.line, col=ins.col,
                                filename=filename) from None
                    elif op == Op.SETUP_LOOP:
                        frame.block_seq += 1
                        frame.loops.append(
                            (len(stack), ins.a, ins.b, frame.block_seq))
                    elif op == Op.POP_BLOCK:
                        if frame.loops:
                            frame.loops.pop()
                    elif op == Op.BREAK_LOOP:
                        if self._signal_needs_dispatch(frame):
                            # 「循环内的 try」里中断：走异常分发触发 finally，
                            # CHECK_SIGNAL 引向 finally+重抛，最终仍由循环接住
                            frame.ip = ip
                            raise RunBreak("中断", line=ins.line,
                                           col=ins.col, filename=filename)
                        if not frame.loops:
                            raise RunBreak("中断", line=ins.line, col=ins.col,
                                           filename=filename)
                        depth, _cont, brk, _s = frame.loops[-1]
                        del stack[depth:]
                        ip = brk
                    elif op == Op.CONTINUE_LOOP:
                        if self._signal_needs_dispatch(frame):
                            frame.ip = ip
                            raise RunContinue("继续", line=ins.line,
                                              col=ins.col, filename=filename)
                        if not frame.loops:
                            raise RunContinue("继续", line=ins.line,
                                              col=ins.col, filename=filename)
                        depth, cont, _brk, _s = frame.loops[-1]
                        del stack[depth:]
                        ip = cont
                    elif op == Op.LOOP_SETUP:
                        n = stack.pop()
                        try:
                            n = int(n)
                        except (TypeError, ValueError):
                            frame.ip = ip
                            raise RunTypeError(
                                f"「{n}」不是有效的循环次数",
                                line=ins.line, col=ins.col,
                                filename=filename)
                        frame_locals[ins.a] = n

                    # === 模块 ===
                    elif op == Op.IMPORT:
                        src = ins.b   # 0=标准库 1=python 2=本地包
                        # M335：名字表加基址（合并模块后 `包.加载` 的包体里也会走 IMPORT）
                        alias_name = (names[nbase + ins.c]
                                      if ins.c >= 0 else None)
                        stack.append(R.do_import(
                            names[nbase + ins.a], src == 1, src == 2,
                            line=ins.line, col=ins.col, filename=filename,
                            alias=alias_name))
                    elif op == Op.STORE_LAST:
                        self.last_value = stack.pop()

                    # === 异常处理（M5a） ===
                    elif op == Op.SETUP_TRY:
                        frame.block_seq += 1
                        frame.handlers.append(
                            _Handler(ins.a, ins.b, len(stack),
                                     frame.block_seq, ins.c))
                    elif op == Op.POP_TRY:
                        if frame.handlers:
                            frame.handlers.pop()
                    elif op == Op.THROW:
                        # M220：`ins.a == 1` = 裸 `抛出` ⇒ 重抛当前正在处理的异常
                        # （类型/消息/起因链都由那个异常对象自带）。
                        if ins.a == 1:
                            frame.ip = ip
                            handled = self._find_handled()
                            if handled is None:
                                # ⚠️ 位置要带上（M220 全量撞出来的）：树遍历、C VM
                                #    都带 `┌─ 文件:行:列`，字节码 VM 不带就是三条
                                #    渲染两个样 —— `check_engines` 的逐字对拍就红。
                                raise RunError(
                                    "没有正在处理的异常可以重抛 —— 裸「抛出」只能写在"
                                    "「捕获」或「最终」里；要抛新错误写 抛出 值错误(\"说明\")",
                                    line=ins.line, col=ins.col, filename=filename)
                            raise R.make_exception(
                                handled, line=ins.line, col=ins.col, filename=filename,
                                cause=None)
                        v = stack.pop()
                        frame.ip = ip
                        if isinstance(v, DebugQuit):
                            # 调试器的「退出」穿过 `最终` 之后原样再抛。
                            # **不能走 make_exception**：它不是 JishiError，
                            # 会被包装成「异常」而被用户程序接住（M39）。
                            raise v
                        raise R.make_exception(
                            v, line=ins.line, col=ins.col, filename=filename,
                            cause=self._find_handled())
                    elif op == Op.CHECK_SIGNAL:
                        # 只查看不弹出：未匹配路径末尾的 THROW 统一负责
                        # 弹出并重新抛出（信号原样传播，由外层循环接住）
                        # `退出`（DebugQuit）与循环信号一样**不该被 `捕获` 接住**，
                        # 但要走这条路去穿 `最终` 块（M39）
                        if isinstance(stack[-1], _UNWIND_SIGNALS):
                            ip = ins.a
                    elif op == Op.MATCH_EXC:
                        cond = stack.pop()
                        err = stack[-1]
                        stack.append(R.exception_matches(
                            err, cond, line=ins.line, col=ins.col,
                            filename=filename))
                    elif op == Op.END_FINALLY:
                        pr = frame.pending_return
                        if pr is not _PENDING_NONE:
                            # finally 执行完，继续挂起的返回流程
                            frame.pending_return = _PENDING_NONE
                            nxt = self._return_via_finally(frame, pr)
                            if nxt >= 0:
                                ip = nxt
                            else:
                                del stack[base:]
                                stack.append(pr)
                                frames.pop()
                                if frame is stop_at or not frames:
                                    return
                                break

                    elif op == Op.HALT:
                        frames.pop()
                        return
                    else:  # pragma: no cover
                        frame.ip = ip
                        if op == O.Op.METHOD_CALL:
                            raise RunError(
                                "这条字节码里有 METHOD_CALL（指令 49）—— 它是 C VM "
                                "专属的方法调用融合指令，已在 0.4 随 C VM 退役（M287）。"
                                "请用当前版本重新编译这个脚本（`jishi 打包` / "
                                "`--dump-bytecode` 会产出新字节码）。",
                                line=ins.line, col=ins.col, filename=filename)

            except BaseException as exc:
                # 统一异常分发：处理器（try）优先于循环，循环优先于弹帧 —— 
                # 与树遍历/Python 的传播顺序一致（finally 先于循环接住信号）
                frame.ip = ip
                # 报错第一次冒出来时，**当场**把调用链拍下来（M40）：等到往外抛的
                # 路上再问「现在有哪些帧」，帧早就被弹干净了（树遍历那边 M37 踩过
                # 同一个坑）。只认 JishiError——`中断`/`继续`/`返回`/调试器的`退出`
                # 是内部信号，不是给用户看的错误。
                if isinstance(exc, JishiError) and exc.trace is None:
                    exc.trace = _frames_to_trace(frames)
                if self._dispatch_exception(exc, stop_at):
                    continue          # 处理器/循环接住：重新同步帧
                raise                 # 一路无人处理：冒给用户

            frame.ip = ip

    # -- 调用分派 -----------------------------------------------------------

    def _do_call(self, frame: _Frame, fn_base: int, nargs: int,
                 knames: tuple, nkw: int, ins: O.Instr):
        """执行一次调用。

        基石函数 → 返回 ``None``（已压新帧，调用方需重新同步）；
        其余（内建/标准库/Python 生态）→ 返回 ``True``（结果已压栈）。
        """
        stack = self.stack
        fn = stack[fn_base]
        args = stack[fn_base + 1: fn_base + 1 + nargs]
        kwargs = (dict(zip(knames, stack[fn_base + 1 + nargs:]))
                  if nkw else {})

        if type(fn) is VmFunction:
            sub = fn.code
            locals_, values = self._bind(sub, args, kwargs,
                                         line=ins.line, col=ins.col,
                                         defaults=fn.defaults)
            if len(self.frames) >= MAX_FRAMES:
                raise RunError(
                    "递归层数太深了，是不是函数忘了写结束条件？",
                    line=ins.line, col=ins.col, filename=self.filename)
            del stack[fn_base:]
            sub_cells = [Cell() for _ in sub.cellvars] + list(fn.cells)
            self._store_cells(sub, sub_cells, values)
            self.frames.append(_Frame(sub, 0, fn_base, locals_, sub_cells,
                                      call_line=ins.line, call_col=ins.col))
            return None

        del stack[fn_base:]
        # 只有「接下来可能进基石函数」的调用才记调用点（绑定方法 / 类实例化），
        # 否则回调体里的内建调用会把调用点覆盖成它自己（M39）。
        if isinstance(fn, (R._BoundMethod, R._BoundUserMethod, R.JishiClass)):
            self._pending_call_site = (ins.line, ins.col)
        stack.append(R.call_value(fn, args, kwargs, line=ins.line,
                                  col=ins.col, filename=self.filename))
        return True

    def _dispatch_exception(self, exc: BaseException,
                            stop_at: Optional[_Frame] = None) -> bool:
        """异常/信号分发：从当前帧向外找异常处理器或（信号的）循环。

        找到 → 清栈、放好恢复点，返回 True（主循环重新同步即可）；
        找不到 → 帧全部弹净，返回 False（调用方原样抛出）。

        就近原则（与 Python 块栈一致）：处理器与循环谁登记得更深
        （更内层）谁先接。因此：
        - try 内的循环里「中断」→ 循环接住，try 正常结束后才走最终；
        - 循环内的 try 里「中断」→ 先穿最终、再被外层循环接住。

        stop_at 是重入边界（call_function 的方法帧）：异常传播到这一层
        还没被接住，就停止穿透、返回 False，让调用方重新抛出 ——
        与 Python 的函数调用边界一致。
        """
        frames = self.frames
        stack = self.stack
        while frames:
            frame = frames[-1]
            if frame is stop_at:
                return False      # 到达重入边界，交给调用方处理
            lp = frame.loops[-1] if frame.loops else None
            # M371：循环信号（中断/继续）**不受没有「最终」块的 try 处理器拦截**。
            # 以前把「循环体里的 尝试/捕获（无 最终）」当成要借道 finally 的处理器，
            # 信号被送进捕获入口的 CHECK_SIGNAL/THROW 路径 —— 后续名字绑定被搞坏
            # （磐石 P0：`当 …：尝试：… 如果 …：中断 … 捕获：…` 之后报「打断不能调用」）。
            # 这里把「比最近循环更内层、且 finally_ip < 0」的处理器直接弹掉：
            # 信号不穿捕获、也不用跑收尾（没有收尾可跑），直接交给外层循环。
            if isinstance(exc, _LOOP_SIGNALS):
                while frame.handlers and (
                        lp is None or frame.handlers[-1].seq > lp[3]):
                    if frame.handlers[-1].finally_ip >= 0:
                        break
                    frame.handlers.pop()
            h = frame.handlers[-1] if frame.handlers else None
            # 循环信号优先看**最近的循环**（就近原则）；调试器的「退出」不是
            # 循环信号，跳过这一段直接找处理器（`最终` 照跑，`捕获` 不接）
            if isinstance(exc, _LOOP_SIGNALS) and lp and (
                    h is None or lp[3] > h.seq):
                depth, cont, brk, _s = lp
                del stack[depth:]
                frame.ip = brk if isinstance(exc, RunBreak) else cont
                return True
            if h is not None:
                # 记一笔「本帧正在处理这个异常」（M148），供 THROW 查「起因」。
                # 信号（中断/继续/退出）不算用户的异常，不记 —— 它们只是借道
                # 处理器去穿 `最终`，记下来会让 finally 里的 `抛出` 挂一个
                # 内部信号当原因。
                if not isinstance(exc, _LOOP_SIGNALS) and not isinstance(
                        exc, DebugQuit):
                    self._note_handled(frame, exc, h)
                frame.handlers.pop()
                del stack[h.sp:]
                stack.append(exc)
                frame.ip = h.catch_ip
                return True
            callee = frames.pop()
            del stack[callee.base:]
        return False

    @staticmethod
    def _note_handled(frame: _Frame, exc: Any, h: "_Handler") -> None:
        """记下「本帧正在处理 `exc`」，并限定它的有效区间（M148）。

        区间 = `[catch_ip, region_end)`：编译器把「整条 `尝试` 结束的位置」
        写在 `SETUP_TRY` 的 c 上。判有效性只看 ip，**不需要任何压栈/弹栈指令**。

        压之前先剪：只留「区间包含这次捕获入口」的旧条目 ——
        嵌套的捕获区才会互相包含，兄弟/先后关系的自然被剪掉。
        ⚠️ 同一区间也要剪掉旧的（循环里反复 `尝试/捕获` 时会一直压）：
        判据是「区间相同就替换」，见下面的 `!=`。
        """
        lo, hi = h.catch_ip, h.region_end
        if hi <= 0:
            # 老字节码（`c` 没写，-1）：没有区间信息，宁可不记 ——
            # 行为退化成 M148 之前那样（不挂起因），而不是挂错。
            return
        if frame.handled:
            frame.handled = [e for e in frame.handled
                             if e[1] <= lo < e[2] and (e[1], e[2]) != (lo, hi)]
        frame.handled.append((exc, lo, hi))

    def _find_handled(self) -> Any:
        """`抛出` 的那一刻，「正在被处理的异常」是谁（M148）。

        从**最内层帧**往外找：某个帧的当前 ip 落在它自己的某条捕获区里，
        就说明「它此刻正在处理那次捕获到的异常」—— 包括「本帧在捕获体里
        调用了一个函数、那个函数抛出」这种跨帧情形（调用者的 ip 停在调用点上，
        而调用点就在捕获区里）。

        找不到就返回 `None`（没在处理的异常，与 M148 之前一样）。
        """
        for fr in reversed(self.frames):
            ip = fr.ip
            for exc, lo, hi in reversed(fr.handled):
                if lo <= ip < hi:
                    return exc
        return None

    @staticmethod
    def _signal_needs_dispatch(frame: _Frame) -> bool:
        """中断/继续是否需要走异常分发。

        只有「最近的异常处理器比最近的循环更内层」（循环内嵌 try）
        时才需要；try 包着循环的情形由循环自己接住（就近原则）。
        """
        if not frame.handlers:
            return False
        if not frame.loops:
            return True
        return frame.handlers[-1].seq > frame.loops[-1][3]

    def _return_via_finally(self, frame: _Frame, value: Any) -> int:
        """try 块内的返回：跳去最近的 finally（挂起返回值）。

        返回 finally_ip；没有 finally 则 -1（可直接完成返回流程）。
        """
        stack = self.stack
        while frame.handlers:
            h = frame.handlers.pop()
            if h.finally_ip >= 0:
                del stack[h.sp:]
                frame.pending_return = value
                return h.finally_ip
        return -1


# ---------------------------------------------------------------------------
# 便捷入口
# ---------------------------------------------------------------------------

def run_source(source: str, filename: str = "<输入>") -> Any:
    """源码 → 编译 → 字节码执行。"""
    from .compiler import compile_source

    cmod = compile_source(source, filename)
    return VM(cmod, filename).run()


def run_file(path: str) -> Any:
    from pathlib import Path

    src = Path(path).read_text(encoding="utf-8")
    return run_source(src, path)
