# -*- coding: utf-8 -*-
"""基石语言的错误体系：错误码、中文消息模板、源码片段渲染。

错误码分段：
    E01xx  词法错误
    E02xx  语法错误
    E03xx  语义错误
    E2xxx  运行期错误
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# 调用帧（M17.2 调用栈回溯）
# ---------------------------------------------------------------------------

#: 基石库层的**行号保留带**起点（M170）。
#:
#: 库层（`stdlib-jishi/*.jsh`）在编译期被展开进主程序，节点上带的是**库文件**
#: 的行号。抬进这个带之后，「这个位置在库内部」就是**结构性可判定**的：
#: `行号 >= 库层行号带` ⇒ 库层；渲染前换成用户的调用点（见
#: `JishiError._把库层位置换成调用点`）。
#:
#: ⚠️ 这个常量**各引擎必须一致**（Python / Rust 的渲染都按它判），
#: 改它对 Rust 侧 `rust/src/errors.rs` 也要同步。
#: 📌 0.3.7 M226：Node 宿主退役，那份 `oracle/node/index.js` 已删。
库层行号带 = 1_000_000


@dataclass
class Frame:
    """调用栈里的一帧：当前正在执行的函数，以及「它在第几行被调用」。"""

    func: str                 # 函数名
    line: Optional[int] = None   # 调用点行号（1 起）
    col: Optional[int] = None    # 调用点列号（1 起）


def _safe_text(s: str) -> str:
    """把文本里无法编码的码位（如孤立代理字符）换成 U+FFFD。

    源码含非法字节时（例如按错误编码读进来的内容），错误信息本身不该再
    抛 ``UnicodeEncodeError``——那会让用户看到英文堆栈，与我们「中文报错」
    的承诺相悖。宁可把那个字显示成 ``?``（U+FFFD），也要把中文解释送出来。
    """
    if not isinstance(s, str):
        return str(s)
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-8", "replace").decode("utf-8")


# ---------------------------------------------------------------------------
# 基础错误类
# ---------------------------------------------------------------------------

#: 少数错误码是**运行期临时挂上**的（没有独立异常类）。在这里登记，
#: 好让语言规格的错误码表（`ai.build_lang_spec()["error_codes"]`）一并报出来，
#: 不漏；使用时直接引用常量，改码只改这一处，不会两边漂移。
#: 「起因」链最多摊几层（M148）。再深的只印一句，避免「捕获里包捕获」刷屏。
#: ⚠️ 三个宿主必须用**同一个数**，否则同一个错误的渲染长度就不一样了。
MAX_CAUSE_DEPTH = 5

CODE_INPUT_END = "E2010"
CODE_INPUT_ENCODING = "E2011"
CODE_INTERRUPTED = "E2100"

EXTRA_CODES = {
    CODE_INPUT_END: "输入结束",
    CODE_INTERRUPTED: "程序被中断",
}
# ⚠️ E2011（编码错误）**不在这里**：它有自己的错误类 `RunInputEncodingError`，
# 而 EXTRA_CODES 是给「没有独立类、只在运行时临时挂码」的那些准备的口袋。
# 两边都登记的话，`gen_langdata_rs.py` 会把它生成两遍（实测过：表里一次带类名、
# 一次空描述）。判据 `test_m56_errcodes.py` 会报「同一个码出现两次」。


class JishiError(Exception):
    """所有基石错误的基类。携带错误码、中文标题、行列位置与修正建议。"""
    code = "E0000"
    title = "未知错误"
    def __init__(
        self,
        message: str = "",
        *,
        line: Optional[int] = None,
        col: Optional[int] = None,
        source_line: Optional[str] = None,
        filename: str = "<输入>",
        hint: Optional[str] = None,
        underline: Optional[tuple[int, int]] = None,  # (起, 止) 列区间（1 起）
        fix: Optional[dict] = None,
        trace: Optional[list["Frame"]] = None,
        cause: Optional["JishiError"] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col
        self.source_line = source_line
        self.filename = filename
        self.hint = hint
        self.underline = underline
        #: 机器可读的修复建议（M8.3，M241 起**带位置**）：
        #: `{"old": str, "new": str, "line": int, "col": int, "length": int}`。
        #:
        #: 🔴 **为什么必须带位置**：「`old` 出现两次就 apply 错」是自愈闭环的最后一公里。
        #: 模型拿到 `{"old": "==", "new": "是"}` 只能**猜**改哪一处；带上
        #: `line/col/length` 就能做**精确**的区间替换，不用文本匹配。
        #: ⚠️ 位置由**错误自身**的 line/col 补（产生 fix 的地方未必都填），
        #: `length` 默认等于 `len(old)` —— 两者都可被调用方覆盖。
        if fix:
            fix = dict(fix)
            fix.setdefault("line", line)
            fix.setdefault("col", col)
            if "old" in fix and "length" not in fix:
                fix.setdefault("length", len(str(fix["old"])))
        self.fix = fix
        #: 调用栈回溯（M17.2）：从外到内的调用帧列表；None 表示无回溯。
        self.trace = trace
        #: 「起因」链（M148）：**正在处理某个异常时又抛出的新异常**，
        #: 会把被处理的那个挂在这里。真实痛点：`文件读不了 → 解析失败 →
        #: 业务报错` 三层各自换过一次说法，只留最外层就等于把根子丢了。
        #: 见 `render`（链会一起印出来）与 `原因` / `根因`（给程序读）。
        self.cause = cause

    # ------------------------------------------------------------------
    # 🔴 **M267：给「语言里能拿到的属性」取中文名**
    #
    # 以前脚本里只能 `文本(e)` 拿到渲染好的**字符串**，想取「第几行」就得
    # 正则解析「文件:行:列」那一串 —— 调试错误页做不成可点击的源码定位。
    #
    # 命名跟 `--json-errors` 的键对齐（file/line/col/trace/fix 的中文），
    # 于是「拿 `e.行` 直接填进页面」与「解析 JSON」得到的是同一件事。
    #
    # ⚠️ 与 Rust 侧 `Val::Exc(e) => match attr` 的五个名字**必须逐字一致**。
    # ------------------------------------------------------------------
    @property
    def 行(self):
        """出错行号（1 起）；没有位置时给 `空`。"""
        return self.line

    @property
    def 列(self):
        """出错列号（1 起）；没有位置时给 `空`。"""
        return self.col

    @property
    def 文件(self):
        """出错所在文件名。"""
        return self.filename

    @property
    def 调用链(self):
        """从外到内的调用帧列表：每项 `{"函数": …, "行": …, "列": …}`。

        ⚠️ 没有链时给**空列表**（不是 `空`）—— `遍历 f 在 e.调用链` 直接能用，
        少一次「先判空」的分支。与 Rust 侧同口径。
        """
        return [
            {"函数": f.func, "行": f.line, "列": f.col}
            for f in (self.trace or [])
        ]

    @property
    def 修正(self):
        """机器可读的修法建议 `{"旧": …, "新": …}`；没有时给 `空`。"""
        if not self.fix:
            return None
        return {"旧": self.fix.get("old"), "新": self.fix.get("new")}

    def render(self, *, color: bool = False) -> str:
        """把错误渲染成带源码行与 ``^`` 指示的多行文本，**带上整条「起因」链**（M148）。

        每一层都用自己的 `render_one()` 渲染（各带自己的源码行、调用链、提示），
        层与层之间只隔一行 ``起因：``：既好读，也好 grep（`grep -A3 起因：`）。

        ⚠️ 三个宿主（Python / Rust / Node）必须**逐字一致** ——
        段落顺序是「本层 → 调用链 → 提示 → 起因：→ 下一层」。
        """
        parts = [self.render_one(trace=True)]
        cause = self.cause
        seen = {id(self)}
        depth = 0
        while cause is not None:
            if id(cause) in seen:
                # 自环（`抛出 e` 把 e 自己挂成原因那种）理论上在挂的时候就挡掉了，
                # 但异常对象是可以被程序直接改的 —— 渲染这一侧也留一道，别死循环。
                parts.append("起因：（这条链绕回来了，就此打住）")
                break
            seen.add(id(cause))
            if depth >= MAX_CAUSE_DEPTH:
                parts.append(f"起因：（还更深，只摊到这里）")
                break
            depth += 1
            parts.append("起因：")
            # 只有**最外层**印调用链：起因层印位置就够了，四层链各带一遍
            # 「从外到内」会淹没真正的信息（三个宿主都这么办）。
            parts.append(cause.render_one(trace=False))
            cause = cause.cause
        # 统一兜底：标题/消息/提示/回溯里任何一段混进非法码位，都不能让
        # 渲染本身抛异常（见 _safe_text 说明）。
        return _safe_text("\n".join(parts))

    def render_one(self, *, trace: bool = True) -> str:
        """只渲染**这一层**（不带起因链）；`render` 拿它拼整条链。

        `trace=False` 时不印调用链 —— 起因层只用位置说话。

        ⚠️ **这里也要做一次库层位置规整**（M170）：`with_source` 只在 CLI 出口被
        调用，而程序里 `打印(e)` 走的是**渲染**这条路 —— 少了这一步，用户会在
        自己的输出里看到 `1000236` 这种行号。
        """
        self._把库层位置换成调用点()
        head = f"错误 {self.code}：{self.title}"
        if self.message:
            head += f"（{self.message}）"
        if self.line is None:
            body = head
        else:
            loc = f"  ┌─ {self.filename}:{self.line}:{self.col or 1}"
            lines = [head, loc, "  │"]
            if self.source_line:
                src = _safe_text(
                    self.source_line.rstrip("\n").rstrip("\r"))
                lines.append(f"{self.line:>3} │ {src}")
                # 构造 ^ 指示行
                start, end = self.underline or (self.col, self.col)
                if start is None:
                    start = self.col
                if end is None:
                    end = start
                caret_col = max(1, start)
                width = max(1, end - start + 1)
                pad = " " * (caret_col - 1)
                marker = "~" * max(0, width - 1) + "^"
                lines.append(f"    │ {pad}{marker}")
            lines.append("  │")
            body = "\n".join(lines)
        # 调用栈回溯（M17.2）
        trace_block = self._render_trace() if trace else ""
        parts = [body]
        if trace_block:
            parts.append(trace_block)
        if self.hint:
            parts.append(f"  提示：{self.hint}")
        # 统一兜底：标题/消息/提示/回溯里任何一段混进非法码位，都不能让
        # 渲染本身抛异常（见 _safe_text 说明）。
        return _safe_text("\n".join(parts))

    def _render_trace(self) -> str:
        """把调用链渲染成「从外到内」的文本块；无回溯返回空串。

        ⚠️ **跳过调用点落在库层带里的帧**（M170）：那是库函数之间的内部调用
        （`参数.解析` → `_逐项解析`），对用户没有意义，而且它会把
        `第 1000241 行` 这种数字直接印出来。链的意义是「**你的**调用路径」。
        """
        if not self.trace:
            return ""
        # 取最近若干帧（从外到内，限制长度防刷屏）
        frames = self.trace[-20:] if len(self.trace) > 20 else self.trace
        lines = ["调用链（从外到内）："]
        for fr in frames:
            if fr.line is not None and fr.line >= 库层行号带:
                continue
            where = f"第 {fr.line} 行" if fr.line is not None else "未知位置"
            lines.append(f"  {fr.func} ← {where}")
        return "\n".join(lines) if len(lines) > 1 else ""

    def __str__(self) -> str:
        return self.render()

    # -- 作为「异常对象」被基石代码读取的属性 ---------------------------------
    # `捕获 值错误 为 e` 之后可以读 `e.消息` / `e.类型`；
    # 用属性而非方法，让 runtime.get_attr 的 getattr 回落直接命中。

    #: 异常类型名（`捕获 值错误` 的匹配依据，也是 `e.类型` 的值）。
    #: 与渲染标题 title 分离：title 是「数值不对」这类对用户更友好的
    #: 描述，exc_name 是「值错误」这类规范的分类名。默认回落到 title。
    exc_name: Optional[str] = None

    @property
    def 消息(self) -> str:
        """异常的中文说明（`e.消息`）。

        🔴 **N1（0.3.9 修）：空的时候退回 `title`。**

        内建运行期错误（`除零错误` / `索引错误` 这类）以前是 `message=""`
        —— 因为「标题已经说了不能除以零，消息就不用重复」。用户那边就变成
        `e.消息` 拿到空串，日志里只剩 `[]`，诊断信息全在 `文本(e)` 的渲染里
        拿不出来。

        ⇒ 现在空就退回标题（`不能除以零` / `索引越界`…）。这样：
        · `e.消息` 总有东西可写进日志；
        · `文本(e)` 的渲染**一个字不变**（它走 `render()`，不看这个属性）。
        """
        return self.message or self.title

    @property
    def 类型(self) -> str:
        """异常的类型名，如「值错误」（`e.类型`）。"""
        return self.exc_name or self.title

    @property
    def 原因(self):
        """上一层异常（`e.原因`）；没有就是 `空`（M148）。

        什么时候会有：**正在处理某个异常的时候又抛出一个新的**。典型是
        「读文件失败 → 换成自己的话再抛」这种包装：

        ```python
        尝试:
            内容 = 文件.读文本(路径)
        捕获 文件错误 为 e:
            抛出 值错误("配置读不了")     # 这条的 `原因` 就是刚才那个文件错误
        ```

        串起来看，才看得出「业务层那句话」底下到底是什么。
        """
        return self.cause

    @property
    def 根因(self):
        """链**最底下**那一层（`e.根因`）；没有原因时返回自己（M148）。

        写日志时常用：`日志.错误("启动失败", e.消息, "根因：", e.根因.消息)`。
        """
        cur = self
        seen = {id(self)}
        while cur.cause is not None and id(cur.cause) not in seen:
            cur = cur.cause
            seen.add(id(cur))
        return cur

    def with_source(self, source_lines: list[str]) -> "JishiError":
        """补充源码行上下文后返回自身（就地补全，方便链式使用）。

        ⚠️ **要顺着「起因」链一路补**（M148）：只补最外层的话，链上每一层
        都只剩「错误 E2007：…”」这一行、没有源码行和 `^` —— 而链的价值
        恰恰是「看到根子发生在**哪一行**」。

        📌 **M170 起先做一次「库层位置 → 调用点」的规整**（见
        `_把库层位置换成调用点`）：基石库层的代码是在**编译期展开**进来的，
        它带着**自己文件**的行号；不做这一步，用户写两行的文件会被告知
        「第 237 行出错」—— 而这项目里报错定位是立身之本。
        """
        cur, seen = self, set()
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            cur._把库层位置换成调用点()
            if cur.line is not None and 1 <= cur.line <= len(source_lines):
                cur.source_line = source_lines[cur.line - 1]
            cur = cur.cause
        return self

    def _把库层位置换成调用点(self) -> None:
        """行号落在「库层带」里 ⇒ 换成**调用点**（M170）。

        背景：`参数` / `容器` / `统计` / `迭代` 四个模块的实现就在
        `stdlib-jishi/*.jsh` 里，编译期被展开进主程序（见 `jishilib`）。
        展开时把它们的行号整体抬进一个**保留带**（`库层行号带` 起），于是
        「这个位置来自库内部」变成**结构性可判定**的事，不用靠猜。
        用户看到的必须是**自己文件的那一行** —— 也就是 `trace` 里
        「最后一个不在库层带里的调用点」。

        为什么取「最后一个不在带里的」而不是最内层：库函数可能**互相调用**
        （`参数.解析` → `_逐项解析`），最内层帧的调用点在**库文件**里，
        拿它等于又指回库。
        """
        if self.line is None or self.line < 库层行号带:
            return
        for fr in reversed(self.trace or []):
            if fr.line and fr.line < 库层行号带:
                self.line, self.col = fr.line, fr.col or 1
                return
        # 连调用点都没有（比如在库的**顶层**就炸了）：宁可不指，也别指错。
        self.line, self.col = None, None


# ---------------------------------------------------------------------------
# 词法错误 E01xx
# ---------------------------------------------------------------------------

class LexError(JishiError):
    code = "E0100"
    title = "词法错误"


class LexIndentError(LexError):
    code = "E0101"
    title = "缩进错误"


class LexTabError(LexError):
    code = "E0102"
    title = "缩进混用了 Tab 和空格"


class LexFullWidthSpaceError(LexError):
    code = "E0103"
    title = "缩进中出现了全角空格"


class LexStringError(LexError):
    code = "E0104"
    title = "字符串没有正常结束"


class LexCharError(LexError):
    code = "E0105"
    title = "无法识别的字符"


class LexKeywordGlueError(LexError):
    code = "E0106"
    title = "关键字与后面的内容粘连了"


# ---------------------------------------------------------------------------
# 语法错误 E02xx
# ---------------------------------------------------------------------------

class ParseError(JishiError):
    code = "E0200"
    title = "语法错误"


class ParseUnexpectedError(ParseError):
    code = "E0201"
    title = "这里出现了意外的内容"


class ParseBlockError(ParseError):
    code = "E0202"
    title = "这个语句需要一个代码块"


class ParseMissingColonError(ParseError):
    code = "E0203"
    title = "这里少了冒号「：」"


class ParseMissingNameError(ParseError):
    code = "E0204"
    title = "这里需要一个名字"


class ParseUnclosedError(ParseError):
    code = "E0205"
    title = "括号没有闭合"


# ---------------------------------------------------------------------------
# 语义错误 E03xx
# ---------------------------------------------------------------------------

class SemanticError(JishiError):
    code = "E0300"
    title = "语义错误"


class SemanticNameError(SemanticError):
    code = "E0301"
    title = "找不到这个名字"


class SemanticFuncError(SemanticError):
    code = "E0302"
    title = "找不到这个函数"


class SemanticTypeError(SemanticError):
    code = "E0303"
    title = "类型不匹配"


class SemanticRedefineError(SemanticError):
    code = "E0304"
    title = "这个名字不能重复定义"


class SemanticNotCallableError(SemanticError):
    code = "E0305"
    title = "这个东西不能调用"


class SemanticDeclError(SemanticError):
    """**M296 / B2**：函数里给一个还没 `令` 过的名字赋值。

    为什么它是**错误**而不是警告：漏写 `令` 时程序**照常跑完**，只是外层那个
    变量一个字节都没变（`中文字形数据集` 的解码函数因此返回整幅全 0 的位图，
    一直到「所有距离都变成到空白图的距离」才被发现）。静默算错比报错贵得多。
    """

    code = "E0306"
    title = "函数里漏写 `令`"


# ---------------------------------------------------------------------------
# 静态类型检查 E04xx（M369，可选 `--类型检查`）
# ---------------------------------------------------------------------------

class TypeCheckParamError(SemanticError):
    """调用已标注函数 / 标准库函数时，实参已知类型与参数标注不符（E0401）。"""
    code = "E0401"
    title = "参数类型不符"


class TypeCheckReturnError(SemanticError):
    """`返回` 的值与函数返回标注不符（E0402）。"""
    code = "E0402"
    title = "返回值类型不符"


class TypeCheckFieldError(SemanticError):
    """已知类型的字段/方法访问不对：记录没有该字段、容器没有该方法等（E0403）。"""
    code = "E0403"
    title = "字段或方法类型不符"


class TypeCheckOperandError(SemanticError):
    """明显不可满足的操作数类型（E0404）。"""
    code = "E0404"
    title = "操作数类型不符"


class TypeCheckStdlibError(SemanticError):
    """标准库函数调用的实参类型与签名不符（E0405）。"""
    code = "E0405"
    title = "标准库参数类型不符"


# ---------------------------------------------------------------------------
# 运行期错误 E2xxx
# ---------------------------------------------------------------------------

class RunError(JishiError):
    code = "E2000"
    title = "运行期错误"


#: **输入结束**该怎么说（M151）：以前只有一句「输入已经结束」，用户在交互程序里
#: 看到它就是一头雾水（「我没让它结束啊」）。现在带一句**修法**。
#: ⚠️ 文案在三个宿主里**逐字一致**（Python / Rust / Node 各写一遍，判据逐字比）。
INPUT_END_MESSAGE = "输入已经结束，程序没有更多内容可读了"
INPUT_END_HINT = ("交互程序要用 `尝试` + `捕获 异常 为 e` 包住输入循环，"
                  "靠 e.类型 == \"输入结束\" 判断正常退出；"
                  "手动结束时 Windows 按 Ctrl+Z 再回车、macOS/Linux 按 Ctrl+D")

#: **标准输入不是 UTF-8**（M151）。Windows 控制台默认代码页是 936（GBK），
#: 中文输入到 `输入()` 里就是这样一串解不开的字节 —— 以前 Python 报的是
#: 「数值不对」（还把 Python 的英文 codec 原文塞在括号里），Rust 干脆报
#: 「输入结束」，Node 直接变成乱码。三个说法都不是用户能自己修的样子。
INPUT_ENCODING_MESSAGE = "标准输入不是合法的 UTF-8 文本"
INPUT_ENCODING_HINT = ("Windows 控制台默认是 GBK（代码页 936）：先 `chcp 65001` "
                       "再运行；或者改用命令行参数 / UTF-8 文件传中文")

#: 「遍历时改了容器的大小」——Python 侧的原生异常是 `RuntimeError`（英文、无码、无行列），
#: 各引擎都要把它换成**同一条**基石错误（D77 §二）：带码、带行列、带修法。
#: ⚠️ 文案在这里**只有一份**，四个执行器逐字引用（对拍盯得住）。
ITER_SIZE_CHANGED = "遍历的过程中改了容器的大小（这次遍历没法继续了）"
ITER_SIZE_CHANGED_HINT = "要边遍历边改，就先把元素取出来（或复制一份）再遍历"


def iter_size_changed(line=None, col=None, filename: str = "<输入>",
                      source_line=None) -> "RunError":
    """把「遍历中改容器大小」造成的那条 RuntimeError 转成基石错误。"""
    return RunError(ITER_SIZE_CHANGED, line=line, col=col,
                    source_line=source_line, filename=filename,
                    hint=ITER_SIZE_CHANGED_HINT)


class RunZeroDivisionError(RunError):
    code = "E2001"
    exc_name = "除零错误"
    title = "不能除以零"


class RunTypeError(RunError):
    code = "E2002"
    exc_name = "类型错误"
    title = "类型错误"


class RunIndexError(RunError):
    code = "E2003"
    exc_name = "索引错误"
    title = "索引越界"


class RunKeyError(RunError):
    code = "E2004"
    exc_name = "键错误"
    title = "找不到这个键"


class RunNotCallableError(RunError):
    code = "E2006"
    title = "这个东西不能调用"


class RunValueError(RunError):
    code = "E2005"
    exc_name = "值错误"
    title = "数值不对"


class RunFileError(RunError):
    code = "E2007"
    exc_name = "文件错误"
    title = "文件错误"


class RunAssertionError(RunError):
    """`断言` 没通过（M23.1）。可被 `捕获 断言错误 为 e` 接住。"""

    code = "E2008"
    exc_name = "断言错误"
    title = "断言没通过"


class RunInputEncodingError(RunError):
    """`输入()` 读到的字节不是合法 UTF-8（M151）。

    ⚠️ **不进 `EXCEPTION_TYPES`**：与「输入结束」同一档 —— 它说的是**输入流**
    的事，不是程序里的某个值错了，所以不提供 `捕获 编码错误`（要接就
    `捕获 异常 为 e` 再看 `e.类型`）。这样也不用扩语言的异常类型表。
    """

    code = "E2011"
    exc_name = "编码错误"
    # ⚠️ 标题与类型名**必须一样**：Rust 侧只有一个 `type_name` 字段（渲染时当标题用），
    # 所以「类型名 ≠ 标题」在那里表达不出来。标题写成「输入不是 UTF-8」会让同一份
    # 坏输入在两个宿主上报出两个不同的头（实测撞过一次），细节放 message 里。
    title = "编码错误"


class RunStopIteration(RunError):
    """内部信号：循环耗尽，不应直接展示给用户。"""

    code = "E2998"
    title = "（内部）迭代结束"


class RunCustomError(RunError):
    """`抛出 值` 抛出的非异常值会被包装成这一类，类型名就是「异常」。"""

    # M44 修：这里原本也是 E2008，与 `RunAssertionError`（断言没通过）**重码**。
    # 是给 M44 做机器可读错误码表时才发现的——同一份表里出现两个 E2008，
    # 谁也没法用它定位问题。`E2008` 归「断言错误」（那是既有文档与测试的用法），
    # 这条改用空着的 E2009。
    code = "E2009"
    title = "异常"


class RunBreak(RunError):
    """内部信号：中断循环。"""

    code = "E2999"
    title = "（内部）中断"


class RunContinue(RunError):
    """内部信号：继续下一轮循环。"""

    code = "E2997"
    title = "（内部）继续"


class DebugQuit(BaseException):
    """调试器要求「立刻结束会话」（M37）。

    刻意**不继承 `JishiError`**：用户在调试时按「退出」是想马上停，而不是
    让程序里的 `尝试/捕获` 接住它——若它是 JishiError，一句 `捕获：` 就能把
    「退出」吞掉，用户会觉得调试器失灵（一个很隐蔽的坑）。

    但 `_do_try` 里那段是 `except BaseException`（为的是把 Python 异常翻译成
    中文），所以**那边要显式放行**——与 `RunBreak`/`RunContinue` 同一处理方式。
    另外 `UserFunction.__call__`、`_eval_call` 都只捕获 JishiError，会自然放过它。
    """


# ---------------------------------------------------------------------------
# 异常类型注册表（M5a）
# ---------------------------------------------------------------------------

#: 基石异常类型名 → 异常类。既是内建构造器的来源（`值错误("…")`），
#: 也是 `捕获 值错误` 的匹配依据（用 isinstance，因此基类能抓子类）。
EXCEPTION_TYPES: dict[str, type] = {
    "异常": JishiError,
    "运行期错误": RunError,
    "类型错误": RunTypeError,
    "值错误": RunValueError,
    "索引错误": RunIndexError,
    "键错误": RunKeyError,
    "除零错误": RunZeroDivisionError,
    "文件错误": RunFileError,
    "断言错误": RunAssertionError,
}


# ---------------------------------------------------------------------------
# Python 异常 → 基石中文错误 翻译
# ---------------------------------------------------------------------------

#: Python 类型名 → 基石类型名（翻译错误消息用）
_PY_TYPE_ZH = {
    "int": "整数", "float": "小数", "str": "文本", "bool": "布尔",
    "list": "列表", "dict": "字典", "tuple": "元组", "set": "集合",
    "JishiSet": "集合", "JishiDecimal": "精确小数", "JishiInstance": "对象",
    "JishiFile": "文件", "NoneType": "空",
}


def _type_error_zh(msg: str) -> str:
    """把常见的 Python 二元运算类型错误翻成中文（M30）。

    这些消息原来**漏成英文**（`can only concatenate list (not "int") to list`），
    对中文教学语言来说读起来费劲。认不出的模式返回空串、保留原文——
    宁可不翻，也不要翻错。
    """
    m = re.search(r"can only concatenate (\w+) \(not \"(\w+)\"\) to \w+", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(1), m.group(1))
        b = _PY_TYPE_ZH.get(m.group(2), m.group(2))
        return f"「{a}」只能和「{a}」相加，不能和「{b}」相加"
    # ⚠️ `**` 的原文是**另一个格式**（R6.4 补）：
    # `unsupported operand type(s) for ** or pow(): 'int' and 'str'` ——
    # 运算符后面跟着 ` or pow()`，所以下面那条 `(\S+):` 匹配不到，
    # 于是 `1 ** "a"` 一直漏英文。**先试这一条，再试通用那条。**
    m = re.search(
        r"unsupported operand type\(s\) for (\S+) or \w+\(\): '(\w+)' and '(\w+)'", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(2), m.group(2))
        b = _PY_TYPE_ZH.get(m.group(3), m.group(3))
        return f"「{a}」和「{b}」不能做「{m.group(1)}」运算"
    m = re.search(
        r"unsupported operand type\(s\) for (\S+): '(\w+)' and '(\w+)'", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(2), m.group(2))
        b = _PY_TYPE_ZH.get(m.group(3), m.group(3))
        return f"「{a}」和「{b}」不能做「{m.group(1)}」运算"
    # 标准库函数的**参数个数**错（R6.4 补）。原文两种：
    #   `属性文本() takes 1 positional argument but 2 were given`（多给）
    #   `写表格() missing 1 required positional argument: '行列表'`（少给）
    # ⚠️ 标准库函数是**真 Python 函数**，靠 Python 自己抛 TypeError —— 于是
    # 这两句**一直漏成英文**（内建那条路 M55 已经改成 `check_arity` 了，
    # 标准库这条路没人管）。文案与 Rust 的 `need` / `need_range` 对齐。
    # ⚠️ **有默认值的函数**（`图像.二值(图, 阈值=128)` 这种）Python 说的是
    #   `二值() takes from 1 to 2 positional arguments but 3 were given` ——
    #   以前这条**漏成英文**（M301 写 `张量` 时顺手补上，它 20 个函数里
    #   一半带默认值，不补就整片漏）。
    m = re.search(
        r"(\w+)\(\) takes from (\d+) to (\d+) positional arguments? but (\d+) (?:were|was) given",
        msg)
    if m:
        return (f"函数「{m.group(1)}」需要 {m.group(2)} 到 {m.group(3)} 个参数，"
                f"但传了 {m.group(4)} 个")
    m = re.search(
        r"(\w+)\(\) takes (\d+) positional arguments? but (\d+) (?:were|was) given",
        msg)
    if m:
        return f"函数「{m.group(1)}」需要 {m.group(2)} 个参数，但传了 {m.group(3)} 个"
    m = re.search(r"(\w+)\(\) missing (\d+) required positional arguments?", msg)
    if m:
        # ⚠️ 「少给」时 Python 只说**缺几个**、不说「一共传了几个」——
        # 所以这句只能给到「缺少 N 个必填参数」（宿主能给出更全的说法）。
        return f"函数「{m.group(1)}」缺少 {m.group(2)} 个必填参数"
    m = re.search(r"can't multiply sequence by non-int of type '(\w+)'", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(1), m.group(1))
        return f"序列只能乘整数，不能乘「{a}」"
    m = re.search(r"'(\w+)' object does not support item assignment", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(1), m.group(1))
        return f"「{a}」不能按下标赋值"
    # R6.2：`整数[0]` 这类原来整个漏成英文（`'int' object is not subscriptable`）
    m = re.search(r"'(\w+)' object is not subscriptable", msg)
    if m:
        a = _PY_TYPE_ZH.get(m.group(1), m.group(1))
        return f"「{a}」不能取下标"
    return ""


#: Python 的越界消息 → 中文。「认不出就保留原文」——与 `_type_error_zh` 同一条规矩。
_INDEX_ZH = {
    "list index out of range": "列表下标越界",
    "list assignment index out of range": "列表下标越界",
    "string index out of range": "文本下标越界",
    "tuple index out of range": "元组下标越界",
}


def _index_error_zh(msg: str) -> str:
    """`IndexError` 的消息 → 中文（认不出就原样返回）。"""
    return _INDEX_ZH.get(msg.strip(), msg)


def _key_error_zh(exc: KeyError) -> str:
    """`KeyError` → `字典里没有键「乙」`。

    ⚠️ 不能直接用 `str(exc)`：那是**键的 repr**（文本键会带一层引号：
    `'乙'`），而 repr 的转义规则又是「另一门语言要整套复刻」的那种东西
    （与 R3 那个「插值字符串把分段表泄出来」同一个家族）。
    """
    if not exc.args:
        return "字典里没有这个键"
    k = exc.args[0]
    if isinstance(k, str):
        return f"字典里没有键「{k}」"
    if k is True:
        return "字典里没有键「真」"
    if k is False:
        return "字典里没有键「假」"
    if k is None:
        return "字典里没有键「空」"
    if isinstance(k, (int, float)):
        return f"字典里没有键「{k}」"
    return "字典里没有这个键"


def translate_python_exception(
    exc: BaseException,
    *,
    line: Optional[int] = None,
    col: Optional[int] = None,
    filename: str = "<输入>",
) -> JishiError:
    """把 Python 侧抛出的异常翻译成基石的中文错误。"""

    def wrap(cls, msg: str) -> JishiError:
        return cls(msg, line=line, col=col, filename=filename)

    if isinstance(exc, ZeroDivisionError):
        return wrap(RunZeroDivisionError, "")
    if isinstance(exc, FileNotFoundError):
        # 只留路径，不带 Python 的英文 strerror（中英混排读起来更费劲，
        # 而路径本身才是排错要的信息）
        target = f"：{exc.filename}" if exc.filename else ""
        return wrap(RunFileError, f"找不到文件或目录{target}")
    if isinstance(exc, PermissionError):
        target = f"：{exc.filename}" if exc.filename else ""
        return wrap(RunFileError, f"没有权限，访问被拒绝{target}")
    if isinstance(exc, OSError):
        return wrap(RunFileError, f"文件或系统操作出错（{exc}）")
    if isinstance(exc, RecursionError):
        return RunError(
            "递归层数太深了",
            line=line, col=col, filename=filename,
            hint="函数反复调用自己没有停下来——是不是忘了写结束条件（比如 如果 n <= 0：返回 …）？")
    if isinstance(exc, OverflowError):
        return wrap(RunValueError, f"数字太大，超出可表示范围（{exc}）")
    if isinstance(exc, (TypeError, AttributeError)):
        detail = str(exc) if str(exc) else ""
        # 二元运算的类型不匹配：Python 的原文是英文，这里翻成人话（M30）
        return wrap(RunTypeError, _type_error_zh(detail) or detail)
    if isinstance(exc, IndexError):
        # ⚠️ **R6.2 起翻成中文**：以前直接把 Python 的英文往上传，
        # 于是 `e.消息` 是 `list index out of range` —— 一门中文教学语言里漏
        # 英文，正是 `_type_error_zh` 上面那段注释说的「中英混排读起来更费劲」。
        # 认不出的模式仍然保留原文（**宁可不翻，也不要翻错**）。
        return wrap(RunIndexError, _index_error_zh(str(exc)))
    if isinstance(exc, KeyError):
        # KeyError 的 `str()` 是**键的 repr**（`'乙'`，带引号），所以不能沿用
        # 原文，要自己拼。与宿主侧 `字典里没有键「乙」` 逐字对齐。
        return wrap(RunKeyError, _key_error_zh(exc))
    if isinstance(exc, ValueError):
        msg = str(exc) or ""
        # 切片赋值长度不匹配：Python 的原文是英文，这里翻成人话（M24.2）
        m2 = re.search(r"size (\d+) to extended slice of size (\d+)", msg)
        if m2:
            # 带上具体个数，比 Python 原文的英文更好用（M30）
            return wrap(
                RunValueError,
                f"切片赋值长度不匹配：目标有 {m2.group(2)} 个位置，"
                f"却给了 {m2.group(1)} 个值")
        if "extended slice" in msg:
            return wrap(
                RunValueError,
                "切片赋值时两边的长度对不上（带步长的切片要求个数正好相等）",
                )
        return wrap(RunValueError, msg)
    if isinstance(exc, EOFError):
        e = JishiError(
            INPUT_END_MESSAGE,
            line=line, col=col, filename=filename,
            hint=INPUT_END_HINT)
        e.code = CODE_INPUT_END
        e.title = "输入结束"
        return e
    if isinstance(exc, KeyboardInterrupt):
        return JishiError("用户按下了 Ctrl+C 中断程序", code=CODE_INTERRUPTED,
                          title="程序被中断", line=line, col=col, filename=filename)
    if isinstance(exc, JishiError):
        return exc
    return wrap(RunError, f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# 修正建议（供 suggest.py 使用）
# ---------------------------------------------------------------------------

def render_suggestion(candidates: list[str], limit: int = 3) -> str:
    """把候选词渲染成「你是不是想写…」提示文本。"""
    if not candidates:
        return ""
    top = candidates[:limit]
    return "你是不是想写「" + "」或「".join(top) + "」？"


# ---------------------------------------------------------------------------
# 全角字符工具
# ---------------------------------------------------------------------------

_FULLWIDTH_MAP = {
    "　": " ",  # U+3000 全角空格
    "：": ":",
    "；": ";",
    "，": ",",
    "（": "(",
    "）": ")",
    "［": "[",
    "］": "]",
    "｛": "{",
    "｝": "}",
    "＂": '"',
    "＇": "'",
    "！": "!",
    "？": "?",
    "＝": "=",
    "＋": "+",
    "－": "-",
    "＊": "*",
    "／": "/",
    "％": "%",
    "＜": "<",
    "＞": ">",
    "＆": "&",
    "｜": "|",
    "＾": "^",
    "～": "~",
    "＠": "@",
    "＃": "#",
    "＿": "_",
    "￥": "$",
    "《": "<",
    "》": ">",
    "【": "[",
    "】": "]",
    "「": '"',
    "」": '"',
    "『": "'",
    "』": "'",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "．": ".",
    "、": ",",
}


def normalize_fullwidth(ch: str) -> str:
    """把单个全角标点/空白字符归一化为半角（在字符串与注释之外使用）。"""
    if ch in _FULLWIDTH_MAP:
        return _FULLWIDTH_MAP[ch]
    # 其他全角字符（如全角数字字母）不做归一化，避免语义混淆
    return ch


def char_display_width(ch: str) -> int:
    """字符显示宽度：CJK 及全角字符按 2 格计，用于 ^ 指示对齐。"""
    if unicodedata.east_asian_width(ch) in ("F", "W"):
        return 2
    return 1


# ---------------------------------------------------------------------------
# 错误码 → 异常类（R 线用）
# ---------------------------------------------------------------------------

_ERROR_BY_CODE: "dict[str, type]" = {}


def error_class(code: str, default: "type | None" = None) -> type:
    """按错误码查异常类。

    **R 线（前端换 Rust）的接口约定**：扩展只回传「码 / 消息 / 行 / 列 / 提示 /
    下划线 / 修正」这些**事实**，类由 Python 侧按码现查 —— 于是 Rust 那边**没有**
    「码 → 类」的映射表，也就不会与这里漂移。

    惰性建表；同码取先注册的那个（正常情况错误码不重复，M44 修过一次重码）。
    """
    if not _ERROR_BY_CODE:
        for obj in list(globals().values()):
            if (isinstance(obj, type) and issubclass(obj, JishiError)
                    and obj is not JishiError):
                _ERROR_BY_CODE.setdefault(obj.code, obj)
    return _ERROR_BY_CODE.get(code, default or JishiError)


#: Rust 前端扩展回传的**事实字段**（前端契约的一部分）。
#:
#: ⚠️ 这张表是「有哪些事实」的**单一来源**：`from_extension` 就照它解析，
#: `tests/test_m61_frontend_errors.py` 还会拿它做一次「往返测试」——
#: 往扩展异常上摆满这些字段，过一遍还原，断言一个都没丢。
#:
#: 「为什么要这么做」（R4 踩出来的）：R2/R3 时词法与语法**各抄了一份字段清单**，
#: 而词法那份漏了「修正」。当时恰好**没有一个词法错误带 `fix`**，所以怎么测都是绿的
#: —— 哪天有人给词法错误加个修复建议（比如全角标点→半角），两个前端就会静默分岔。
#: 教训：**两份清单并存时，「恰好没用到」不等于「没问题」。**
EXTENSION_FIELDS: tuple[str, ...] = (
    "码", "消息", "行", "列", "提示", "下划线", "修正",
)


def from_extension(exc: BaseException, *, filename: str,
                   lines: "list[str]", default_cls: "type | None" = None
                   ) -> JishiError:
    """把扩展回传的「事实」还原成一个 `JishiError` —— **唯一的还原出口**。

    两条前端路径（`tokenizer._rust_tokenize` 与 `parser._make_parse_error`）
    **都必须走这里**：多一个出口就多一份「谁忘了补」的机会（R3 已经栽过两次）。

    * `码` → 异常类由 `error_class` 现查（Rust 侧没有那张表，也就漂不了）；
    * `default_cls` 是「码查不到时兜底用谁」：词法那条传 `LexError`、语法那条传
      `ParseError` —— **保留「词法错误必是词法类」这层家族保证**（码查得到时它不生效）；
    * 源码行不跟着传，由 `with_source(lines)` 按 `行` 现取 —— 少传一份少一份漂移；
    * `修正` 在扩展侧是 `(old, new)` 元组，到这里变成契约里的 `{"old","new"}`。
    """
    cls = error_class(getattr(exc, "码", ""), default_cls)
    fix = getattr(exc, "修正", None)
    err = cls(
        getattr(exc, "消息", ""),
        line=getattr(exc, "行", None),
        col=getattr(exc, "列", None),
        filename=filename,
        hint=getattr(exc, "提示", None),
        underline=getattr(exc, "下划线", None),
        fix=({"old": fix[0], "new": fix[1]} if fix else None),
    )
    return err.with_source(list(lines))


# ---------------------------------------------------------------------------
# 包管理（E40xx，M131）
# ---------------------------------------------------------------------------
# ⚠️ 这些**不是语言错误**，是工具链的错。但同样给码，理由和后面对 `--json-errors`
#    的支持一样：**用户遇到的每一堵墙都该有名字**，而不是只看到一句 ValueError。
#
# ⚠️ 它们**没有行列位置**（`render()` 在 `line is None` 时只打标题+消息）——
#    装包失败要说的是「你该动什么」，不是「第 3 行第 5 列」。

class PackageError(JishiError, ValueError):
    """包管理错误的基类（装包 / 发版 / 锁定文件）。

    ⚠️ 单独一个基类的意义：CLI 里可以 `except PackageError` 一把接住，
    而不是去数「我到底 raise 了哪几种 ValueError」—— 后者迟早漏一个，
    而漏掉的那个会以**裸 ValueError 冒到用户面前**（`安装失败：` 后面一句什么都没说）。

    ⚠️ **同时继承 `ValueError`**（M131）：`packages.py` 原来所有失败都是
    `raise ValueError(...)`，调用方到处 `except ValueError`。加码时若只继承
    `JishiError`，那些 `except` 会**全部接不住** —— 错误会冒到顶层变成 traceback。
    多继承一个，等于「加了码，但不破坏任何现有的接法」。
    """
    code = "E4000"
    title = "包管理错误"


class PackageNotFoundError(PackageError):
    code = "E4001"
    title = "索引里没有这个包"


class PackageMetaError(PackageError):
    code = "E4002"
    title = "包的自述文件不合格"


class PackageConflictError(PackageError):
    code = "E4003"
    title = "依赖冲突"


class PackageMissingDepError(PackageError):
    code = "E4004"
    title = "依赖在索引里找不到"


class PackageCycleError(PackageError):
    code = "E4005"
    title = "依赖成环"


class PackageChecksumError(PackageError):
    code = "E4006"
    title = "包内容和校验和对不上"


class PackageIndexError(PackageError):
    code = "E4007"
    title = "读不到索引源"


class PackageLockError(PackageError):
    code = "E4008"
    title = "锁定文件对不上"


class PackageBuildError(PackageError):
    code = "E4009"
    title = "打包失败"


class PackageVersionError(PackageError):
    """包要求的**基石版本**比现在高（M145，E4010）。

    为什么要单独的码：这条的修法与别的包错误**完全不同** ——
    不是「换个源」「重下一次」，而是「**升级语言本体**」。混进 E4002
    （自述文件不合格）会让人去改 包.json，方向就错了。
    """
    code = "E4010"
    title = "基石版本不够"


# ---------------------------------------------------------------------------
# M242 / I3：`jishi 解释 <错误码>` —— 错误码的完整说明
# ---------------------------------------------------------------------------
#
# 📌 **为什么要这个**：报错现场的 `message` 只说「这一次错在哪」，但人和模型
# 常常需要「这个码**一般**意味着什么、什么写法会撞上、怎么绕」。47 个码全写详解
# 不现实，所以**挑最常撞的写透**，其余的给 `title` + 一句「还没写详细说明」——
# 不假装都写全了。
#
# 每条四个键（都可缺，缺了就不印那段）：
#   · why  —— 为什么会撞上（语义上到底哪里不对）
#   · 正例 —— 一段**能跑**的代码（判据会真跑一遍，确保它真能跑）
#   · 反例 —— 一段会撞这个码的代码
#   · 修法 —— 一句话怎么改
错误码详解: dict[str, dict[str, str]] = {
    "E0203": {
        "why": "`如果` / `遍历` / `函数` / `类` 这些**带代码块的语句**，行末必须有"
               "全角冒号「：」，下一行缩进写块内容。这是中文书写习惯"
               "（「如果…：」读起来就是「如果…，那么」）。",
        "正例": "令 分数 = 80\n如果 分数 >= 60：\n    打印(\"及格\")\n",
        "反例": "令 分数 = 80\n如果 分数 >= 60\n    打印(\"及格\")\n",
        "修法": "在那一行末尾补上全角冒号「：」（不是英文的 `:`）。",
    },
    "E0301": {
        "why": "这个名字**在当前作用域里找不到**。常见三种：① 名字拼错了；"
               "② 它在**别的块**里 `令` 的（块级作用域，出块就没了）；"
               "③ 要改全局变量但没在函数体里声明 `全局`。",
        "正例": "令 总和 = 0\n函数 累加(甲)：\n    全局 总和\n    总和 = 总和 + 甲\n    返回 总和\n打印(累加(3))\n",
        "反例": "如果 真：\n    令 x = 1\n打印(x)\n",
        "修法": "先看「你是不是想写…」的提示；块内 `令` 的名字要在块**之前**声明；"
                "改全局要在函数体里写 `全局 名字`。",
    },
    "E2002": {
        "why": "值的**类型**和这一步要求的不一致。基石**不做隐式类型转换** ——"
               "`\"abc\" + 1` 不会自动把 1 变成 `\"1\"`，那会让人猜「到底加成了什么」。",
        "正例": "打印(\"abc\" + 文本(1))\n打印(1 + 2)\n",
        "反例": "令 甲 = \"abc\"\n打印(甲 + 1)\n",
        "修法": "看报错里的「实际是 …，期望 …」，两边显式转成同一类型。",
    },
    "E2005": {
        "why": "值的**内容**不合法 —— 类型对了但取值/形态不对"
               "（要正数给了 0、要非空文本给了空串、要能转数字的文本给了 `abc`）。",
        "正例": "打印(整数(\"123\"))\n",
        "反例": "打印(整数(\"abc\"))\n",
        "修法": "看 `hint` 给的合法范围；先用 `类型()` / `是实例` 确认值真的对。",
    },
    "E0102": {
        "why": "同一份代码里**混用了 tab 和空格**缩进。两者宽度不同，混用会让"
               "「这一块到底属于哪一层」变得不可判定 —— 所以直接报错，不去猜。",
        "正例": "如果 真：\n    打印(1)\n    打印(2)\n",
        "反例": "如果 真：\n\t打印(1)\n    打印(2)\n",
        "修法": "统一用 4 个空格（`jishi 文件.jsh --fmt-写回` 会替你统一）。",
    },
    "E0104": {
        "why": "字符串开了引号却没有收尾引号。中文引号「」也算分隔符，"
               "但要**前后配对**（「…」或 \"…\"，别一边一个）。",
        "正例": "打印(\"你好\")\n打印(\"你好，世界\")\n",
        "反例": "打印(\"你好)\n",
        "修法": "找到那一行把引号配对。",
    },
    "E0201": {
        "why": "这里出现了语法上不该出现的东西 —— 最常见的是**写了英文关键字**"
               "（`if` / `def` / `print` / `True`），基石用中文。",
        "正例": "如果 真：\n    打印(1)\n",
        "反例": "if 真：\n    打印(1)\n",
        "修法": "按提示换成中文关键字（这一步 `--fmt` 不会替你做，要手改）。",
    },
    "E2000": {
        "why": "运行期错误的总类 —— 具体原因看 `title` 和 `message`，"
               "通常落在「I/O / 类型 / 越界」这几类里。",
        "修法": "先看 `message` 说的是哪个操作、哪个值，再按提示改。",
    },
    "E2001": {
        # 🔴 **这颗码是「不能除以零」**（`RunZeroDivisionError`）。
        # 它原来错放了「下标越界」那条说明 —— 越界是 `E2003`。
        # 症状：`jishi 解释 E2001` 会教人去查列表边界，而用户明明是 `x / 0`。
        # M242 的初衷就是「解释要教对人」，这一处正是它没做到的地方。
        "why": "除数是 0。基石的 `/` 是**真除法**（`7 / 2` 得 `3.5`），"
               "`//` 是向下取整、`%` 是取余 —— 三种除法**都不能除以零**。",
        "正例": "令 甲 = 10\n令 乙 = 0\n如果 乙 != 0：\n    打印(甲 / 乙)\n否则：\n    打印(\"除数是零，跳过\")\n",
        "反例": "令 甲 = 10\n令 乙 = 0\n打印(甲 / 乙)\n",
        "修法": "除之前先判 `如果 除数 != 0：`。累加求平均时要单独处理「一个都没有」的情况。",
    },
    "E2003": {
        "why": "下标 / 键不在容器里，或下标越界。基石的负下标**从末尾算**"
               "（`-1` 是最后一个），但超出范围就报这个。",
        "正例": "令 列 = [1, 2, 3]\n打印(列[0], 列[-1])\n",
        "反例": "令 列 = [1, 2, 3]\n打印(列[5])\n",
        "修法": "先用 `长度(列)` 确认边界；不确定就先 `如果 下标 < 长度(列)：`。",
    },
    "E2004": {
        "why": "用下标读字典时，那个键**不在**字典里。"
               "注意这与「读到 `空`」不同 —— 空是合法值，键不在是本错误。",
        "正例": "令 表 = {\"甲\": 1}\n如果 表.包含(\"乙\")：\n    打印(表[\"乙\"])\n否则：\n    打印(表.获取(\"乙\", 0))\n",
        "反例": "令 表 = {\"甲\": 1}\n打印(表[\"乙\"])\n",
        "修法": "不确定在不在就用 `表.获取(键, 默认值)`；只想判断存在就用 `表.包含(键)`。",
    },
}


def 解释错误码(code: str) -> dict:
    """M242 / I3：`jishi 解释 E2002` 的数据源。

    返回 `{"code", "title", "known": bool, "why"?, "正例"?, "反例"?, "修法"?}`。
    未知码给 `known: False`（CLI 据此说「没有这个码」并列出相近的）。
    """
    from .ai import build_lang_spec  # 惰性导入：`ai` 依赖 `errors`，顶层会成环

    码表 = {e["code"]: e for e in build_lang_spec().get("error_codes", [])}
    码 = code.strip().upper()
    条目 = 码表.get(码)
    详情 = 错误码详解.get(码, {})
    出: dict = {"code": 码, "known": 条目 is not None,
                "title": (条目 or {}).get("title")}
    出["why"] = 详情.get("why")
    出["正例"] = 详情.get("正例")
    出["反例"] = 详情.get("反例")
    出["修法"] = 详情.get("修法")
    return 出
