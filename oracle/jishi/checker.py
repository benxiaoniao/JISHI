# -*- coding: utf-8 -*-
"""源码静态检查（M44 目标三）—— 不运行程序，只看源码能看出什么问题。

四个检查：

| 问题码 | 名字 | 说明 |
|---|---|---|
| `name.undefined` | 未定义名 | 与编辑器实时诊断**同一条规则**（共用 `scope.py`，不另写一份） |
| `name.shadow` | 遮蔽内建 | 模块级的绑定撞上**内建函数 / 异常类型** |
| `name.unused` | 未使用变量 | 函数里绑定过、全文件从未读取 |
| `compare.self` | 可疑相等 | `甲 == 甲`、`甲 是 甲` 这类恒真（或恒假）比较 |
| `E0306` | 函数里漏写 `令` | **M296 / B2**：函数里给一个还没 `令` 过的名字赋值（**错误**） |
| `call.discard` | 丢弃返回值 | **M296 / B1**：`表.排序按(…)` 那类「返回新列表」的方法丢了返回值 |
| `E0301` | 找不到这个名字 | **M334**：块越界引用 / 模块级先用后定义（与运行期同码/位置/消息） |
| `name.shadow_module` | 遮蔽模块 | **M334**：局部变量与导入的标准库模块同名（属性访问实际读局部值） |

## 为什么一切都取「保守口径」

静态检查一旦误报，用户就会学会忽略它——那还不如不检查。所以每个检查都刻意
留出余量，宁可漏报：

- **未定义名**：任一作用域绑定过就不报；作为属性基址出现（`基础库.平方`）也不报
  （包依赖是运行时注入命名空间，静态看不到）；`$` 开头的内部保留名跳过。
  唯一实现是 LSP 那条 `_undefined_warnings`，本模块调的是同一份 `scope.py`。
- **未使用变量**：只查**函数体内**的绑定。模块级不查——它很可能是给别的文件
  用的（导出语义静态看不出来）。而且只要这个名字在文件里被**读过任何一次**就不报。
  判断「读过」时**只排除绑定位置、不排除属性基址**：`表.追加(1)` 里的 `表`
  是属性基址但显然是使用（M44 实现时踩到：照抄 LSP 的口径会把这种读漏掉，
  于是满屏误报「未使用」）。
- **遮蔽内建**：只认**内建函数与异常类型**，只报**模块级**绑定，且跳过导入名 /
  形参 / 循环变量 / 推导式变量 / 捕获名。第一版把标准库模块名也算进来、也不区分
  作用域，在仓库自己的语料上误报 33 条（`导入 随机`、形参叫「路径」全中招），
  逐条判定后全部判为误报，于是收窄成现在这样。名字对照的是语言规格
  （`ai.build_lang_spec()`，不另抄一份）。
- **可疑相等**：只报**同一个名字**在两边，别的比较一律不管。

## 已知边界（不粉饰）

- **单文件分析**：不解析 `导入` 进来的其他文件。所以「A 文件定义、B 文件使用」
  的情况在 B 里会被报成未定义名——这与编辑器实时诊断的口径一致（它也只分析
  当前文档）。
- **不做控制流分析**：`如果 假: 令 甲 = 1` 里的 `甲` 一样算「绑定过」。
  静态检查不做可达性判断，报「未使用」也只看「有没有被读过」。
- **不检查未使用的形参**：回调、接口实现里不用的形参很常见，报了纯属噪音。
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from . import ast_nodes as A
from . import scope
from .errors import JishiError
from .langdata import LangData
from .parser import parse_source as _parse_source

__all__ = [
    "Issue", "LEVEL_ERROR", "LEVEL_WARNING", "CHECK_CATALOG",
    "check_program", "check_source", "check_file", "check_paths",
    "iter_jsh_files", "parse_source",
]

#: 问题级别（与 LSP 诊断的两级一致）
LEVEL_ERROR = "error"
LEVEL_WARNING = "warning"

#: 与编辑器一致的「值关键字」——任何文件都可能用，不算未定义
LITERAL_KEYWORDS = ("真", "假", "空")

#: 检查项目录（机器可读）。`ai.build_lang_spec()["check_codes"]` 直接投影这里，
#: **不另抄一份**——加了新检查项却忘了登记时，`tests/test_m44_ai_contract.py` 会红。
CHECK_CATALOG: tuple[dict, ...] = (
    {"code": "name.undefined", "level": LEVEL_WARNING, "name": "未定义名",
     "doc": "名字在这份文件里没有定义过（单文件分析，与编辑器实时诊断同一口径）"},
    {"code": "name.shadow", "level": LEVEL_WARNING, "name": "遮蔽内建",
     "doc": "模块级的绑定撞上内建函数或异常类型"},
    {"code": "name.unused", "level": LEVEL_WARNING, "name": "未使用变量",
     "doc": "函数体内绑定过、全文件从未读取"},
    {"code": "compare.self", "level": LEVEL_WARNING, "name": "可疑相等",
     "doc": "同一个名字出现在比较两边，结果恒定"},
    {"code": "check.read", "level": LEVEL_ERROR, "name": "读不了文件",
     "doc": "检查时文件读不出来（路径或权限问题）"},
    # 🔴 **M296 / B2**：码就是 E0306 —— 与**运行期**报的那条**同一个码**。
    #    其余检查码用点号名（`name.undefined`），这条为什么破例：它不是「风格建议」，
    #    而是一次**会静默算错**的漏写，跑起来直接编译失败；用户在 `--check` 与
    #    `jishi 文件.jsh` 下看到的应该是同一个码，`jishi 错误 E0306` 也查得到修法。
    {"code": "E0306", "level": LEVEL_ERROR, "name": "函数里漏写 `令`",
     "doc": "函数里给一个还没 `令` 过的名字赋值：它会悄悄变成局部变量，"
            "外层那个一个字节都不会变（编译期就报，不是警告）"},
    # 🔴 **M296 / B1**：`候选.排序按(键)` 丢掉返回值 —— 实测因此拿过 14% 准确率，
    #    没有任何报错。只提醒、不改语义（换个写法代价是零，静默算错代价很大）。
    {"code": "call.discard", "level": LEVEL_WARNING, "name": "丢弃返回值",
     "doc": "调用了「返回新容器、不就地改」的方法（列表 映射 / 过滤 / 排序按 / "
            "排序按比较 / 切片；字典 合并；集合 并集 / 交集 / 差集 / 对称差），"
            "却没接住返回值：原容器一个元素都不会动"},
    # 🔴 **M334 / 磐石 IDE O-20/P-9 · 桌面营造 D26**：块作用域越界引用 / 模块级
    #    「先用后定义」—— 与运行期**同一个码 E0301**、同一个位置与消息。
    {"code": "E0301", "level": LEVEL_ERROR, "name": "找不到这个名字",
     "doc": "名字是在块里（循环体/如果分支/尝试体…）`令` 的、出块引用；或模块级语句用了"
            "后面才定义的函数/类/变量（定义不提升）。与运行期同一个码 E0301"},
    # 🔴 **M334 / 中文字形数据集 #4**：局部变量与导入的标准库模块同名 ——
    #    后面的 `字体.打开(...)` 访问的是局部值，不是模块。
    {"code": "name.shadow_module", "level": LEVEL_WARNING, "name": "遮蔽模块",
     "doc": "局部变量与导入的标准库模块同名：再写 `模块.函数(...)` 实际访问的是局部值，"
            "不是那个模块（报错会变成「文本没有方法…」）"},
)

#: 恒真/恒假的比较运算符：同一名字在两边时一定是写错了
_SELF_COMPARE_OPS = ("==", "!=", "是", "不是")

#: **B1（M296）**：**返回新列表、不就地改**的方法 —— 丢弃返回值等于什么都没做。
#:
#: 🔴 **名单为什么写死在这里，而不是从文档里猜**：
#: 语言卡（`ai._方法说明`）里写着「返回新列表」的不止这几个 —— `打乱` 的说明是
#: 「返回新列表（不修改原列表）」，可它**同时**就地打乱了一个副本吗？不，它是
#: 「就地改 + 返回它自己」，丢弃返回值**没坏处**。照文字自动提取就会把 `打乱`
#: 也算进来 ⇒ 误报 ⇒ 用户关掉检查。所以名单**人工核定**，并用
#: `test_m296_missing_decl::test_丢弃返回值名单对得上语言卡` 钉住
#: 「每一个都真的是列表方法、且说明里确实写着返回新列表」——名单与卡不会各说各的。
_返回新列表的方法 = ("映射", "过滤", "排序按", "排序按比较", "切片")

#: 「遮蔽内建」只对照这两类名字。**标准库模块名故意不在此列**——
#: `导入 随机` 就是在导入那个模块（正常用法），形参叫「路径」「日志」也太自然了。
#: 第一版把标准库模块也算进来，在仓库自己的语料上误报 33 条，全部判为误报。
_RESERVED_KINDS = ("内建函数", "异常类型")

#: 「遮蔽内建」不看这些绑定来源
#: - 导入名：`导入 随机` / `导入 文本 为 文本库` 都是设计好的模块导入方式；
#: - 形参 / 循环变量 / 推导式变量 / 捕获名：作用域极小，且中文里撞名太正常
#:   （`函数 读文件(路径)`）。
# M224：「导入名」不再跳过 —— `导入 文本` 会把内建 文本() 遮掉（用户实测撞到）。
# 不撞内建的导入（`导入 随机`）不会触发（`_RESERVED_KINDS` 里没有它）。
_SHADOW_SKIP_KINDS = ("形参", "循环变量", "推导式变量", "捕获名")


def _是内部名(name: str) -> bool:
    """编译器/解析器发射的内部名，用户写不出来，也不该报给用户。

    两类都在这里挡掉：
    - `$` 开头：f-string 脱糖的目标（`$文本`，M40）；
    - `__` 开头：解包与 `用 … 为` 的临时变量（`__遍历项_57_5__`、`__用_1__`）。
      判据与 `debugger.py` 的显示过滤保持一致（`name.startswith("__")`）。

    第一版只挡了 `$`，于是在语料上报了 5 条「`__遍历项_57_5__` 从未被读取」
    ——全是我自己生成的隐藏变量。
    """
    return name.startswith("__") or name.startswith("$")


def _定义体内的节点(program: A.Program) -> set[int]:
    """所有位于某个函数/类**体内部**的节点 id（顶层语句本身不算）。

    `遮蔽内建` 用它把「模块级变量」和「函数里的局部变量」分开：模块级的变量会
    整份文件挡住内建，值得报；函数里的临时变量（`令 类型 = "A"`）只在这个函数里
    有效，报了纯属噪音。
    """
    ids: set[int] = set()

    def descend(node: Any, inside: bool) -> None:
        for child in scope.child_nodes(node):
            if inside:
                ids.add(id(child))
            nested = inside or isinstance(child, (A.FuncDef, A.ClassDef, A.Lambda))
            descend(child, nested)

    descend(program, False)
    return ids


@dataclasses.dataclass
class Issue:
    """一条检查结果。字段刻意与 `--json-errors` 的输出对齐，便于脚本统一消费。"""

    code: str                 # 问题码，如 name.undefined
    level: str                # error / warning
    line: int
    col: int
    message: str
    hint: str = ""
    name: str = ""            # 涉及的名字（没有就是空串）

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "level": self.level,
            "line": self.line,
            "col": self.col,
            "message": self.message,
            "hint": self.hint,
            "name": self.name,
        }

    def format(self, path: str = "") -> str:
        """人类可读的一行（外加缩进的提示行）。"""
        loc = f"{path}:{self.line}:{self.col}" if path else f"{self.line}:{self.col}"
        out = f"{loc}: [{self.level}] {self.code}：{self.message}"
        if self.hint:
            out += f"\n    提示：{self.hint}"
        return out


# ---------------------------------------------------------------------------
# 解析入口（错误按「问题」返回，不往外抛——检查器不该因为一个语法错就崩）
# ---------------------------------------------------------------------------

def parse_source(text: str, filename: str = "<检查>") -> A.Program:
    """把源码文本解析成 AST（词法 + 语法）。"""
    return _parse_source(text, filename)


# ---------------------------------------------------------------------------
# 四类检查
# ---------------------------------------------------------------------------

def _分块节点(body: Iterable[Any]) -> Iterator[Any]:
    """遍历一段语句块里的节点，但**不进入嵌套的函数/类**。

    嵌套定义的局部是它自己的事，算在外层函数头上会张冠李戴。
    """
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (A.FuncDef, A.ClassDef, A.Lambda)):
            continue
        if not isinstance(node, A.Node):
            continue
        yield node
        stack.extend(scope.child_nodes(node))


def _绑定(node: Any) -> Iterator[A.Name]:
    """一个「绑定语句」绑定的名字节点（赋值 / 遍历 / 推导式的目标）。"""
    for n in scope.flatten(getattr(node, "target", None)):
        if isinstance(n, A.Name):
            yield n


def _未定义名(program: A.Program, lang: LangData,
              额外已知: Optional[set[str]] = None) -> list[Issue]:
    """名字没定义过（与 LSP 实时诊断同一口径）。

    `额外已知`（M334）：同一**本地包**里兄弟模块的顶层名字 —— 包在编译期展开
    成一个命名空间，单文件静态检查看不到别的模块（会把跨模块引用全报成
    `name.undefined`，W12 实测 10 个模块 40+ 条假阳性）。`check_file` 会按
    最近的 `包.json` 收集兄弟模块的定义传进来。
    """
    known = set(lang.builtins) | set(lang.keywords) | set(lang.exceptions)
    known.update(LITERAL_KEYWORDS)
    known.update(lang.stdlib)
    known.update(scope.defined_names(program))
    if 额外已知:
        known.update(额外已知)
    # 绑定位置不算「使用」；属性基址**也不参与**判断（可能来自包依赖注入）
    marks = scope.binding_marks(program) | scope.attr_base_marks(program)

    out: list[Issue] = []
    seen: set[tuple[str, int]] = set()
    for node in scope.load_names(program, marks):
        if node.id in known or _是内部名(node.id):
            continue
        key = (node.id, node.line)
        if key in seen:
            continue
        seen.add(key)
        out.append(Issue(
            code="name.undefined", level=LEVEL_WARNING,
            line=node.line, col=node.col,
            message=f"名字「{node.id}」在这份文件里没有定义过",
            hint="要么是拼错了，要么它来自别的文件（本命令只做单文件分析）；"
                 "若来自包依赖，那是运行时注入的，静态看不到。",
            name=node.id,
        ))
    return out


def _所有绑定(program: A.Program) -> list[tuple[str, Any, str]]:
    """收集所有「绑定」：(名字, 位置节点, 种类)。"""
    out: list[tuple[str, Any, str]] = []

    def add(name: Optional[str], node: Any, kind: str) -> None:
        if name:
            out.append((name, node, kind))

    for node in scope.walk_nodes(program):
        if isinstance(node, A.Assign):
            for n in _绑定(node):
                add(n.id, n, "变量")
        elif isinstance(node, A.For):
            for n in _绑定(node):
                add(n.id, n, "循环变量")
        elif isinstance(node, A.Comprehension):
            for n in _绑定(node):
                add(n.id, n, "推导式变量")
        elif isinstance(node, A.FuncDef):
            add(node.name, node, "函数名")
            for p in node.params:
                add(p, node, "形参")
        elif isinstance(node, A.ClassDef):
            add(node.name, node, "类名")
        elif isinstance(node, A.RecordDef):
            add(node.name, node, "记录名")
        elif isinstance(node, A.Import):
            add(node.alias or node.name, node, "导入名")
        elif isinstance(node, A.ExceptHandler):
            add(node.name, node, "捕获名")
        elif isinstance(node, A.Lambda):
            for p in node.params:
                add(p, node, "形参")
    return out


def _遮蔽内建(program: A.Program, lang: LangData) -> list[Issue]:
    """绑定的名字撞上**内建函数或异常类型**。

    刻意不开的四扇门（开了就是误报，见 `_RESERVED_KINDS` / `_SHADOW_SKIP_KINDS`
    的注释）：标准库模块名、形参、循环变量、推导式变量、捕获名；
    变量还只在**模块级**报（模块级的变量会整份文件挡住内建，函数里的不会）。

    同一名字只报第一次（重复赋值同一个被遮蔽的名字，报一次就够了）。
    """
    reserved: dict[str, str] = {}
    for name in lang.builtins:
        reserved[name] = "内建函数"
    for name in lang.exceptions:
        reserved.setdefault(name, "异常类型")

    inside = _定义体内的节点(program)
    # M368：**类方法不算模块级函数绑定** —— 方法名只在类里、不会遮住模块内建。
    #   旧枚举 `枚举 颜色：` 脱糖出的类就带一个 `函数 文本(自身)`（显示用），
    #   不挡掉的话用户一写旧枚举就会收到「函数名「文本」遮蔽了内建函数「文本」」。
    类方法: set[int] = set()
    for node in scope.walk_nodes(program):
        if isinstance(node, A.ClassDef):
            for st in node.body:
                if isinstance(st, A.FuncDef):
                    类方法.add(id(st))
    out: list[Issue] = []
    seen: set[str] = set()
    for name, node, kind in _所有绑定(program):
        if name not in reserved or name in seen or _是内部名(name):
            continue
        if kind == "函数名" and id(node) in 类方法:
            continue
        if reserved[name] not in _RESERVED_KINDS or kind in _SHADOW_SKIP_KINDS:
            continue
        if kind == "变量" and id(node) in inside:
            continue            # 函数里的局部变量：只影响那个函数，不报
        seen.add(name)
        line, col = A.loc_from(node)
        out.append(Issue(
            code="name.shadow", level=LEVEL_WARNING,
            line=line, col=col,
            message=f"{kind}「{name}」遮蔽了{reserved[name]}「{name}」",
            hint=(f"两个都要用就**别名导入**：`导入 {name} 为 {name}库`，"
                  f"之后用 `{name}库.…` —— 直接 `{name}()` 会被模块挡住"
                  if kind == "导入名" else
                  f"这个作用域里原来的内建「{name}」就被挡住了（再写 `{name}(…)` "
                  f"会调用你的{kind}，可能报「不能调用」或 E0301）——换个名字（如"
                  f"「我的{name}」）；要用内建就写 `内建.{name}(…)`。"),
            name=name,
        ))
    return out


def _未使用变量(program: A.Program) -> list[Issue]:
    """函数体内绑定过、但全文件从未读取的名字。

    「读取」的口径**只排除绑定位置**（不排除属性基址）：`表.追加(1)` 算使用。
    """
    used = {n.id for n in scope.load_names(program, scope.binding_marks(program))}

    out: list[Issue] = []
    for fn in [n for n in scope.walk_nodes(program) if isinstance(n, A.FuncDef)]:
        seen: set[str] = set()
        for node in _分块节点(fn.body):
            if not isinstance(node, (A.Assign, A.For)):
                continue
            for n in _绑定(node):
                if n.id in seen or n.id in used or _是内部名(n.id):
                    continue
                seen.add(n.id)
                hint = ("只是想把循环跑固定次数的话，用「循环 N 次」可以不引入变量。"
                        if isinstance(node, A.For)
                        else "删掉这个绑定，或确认它是不是本该赋给别的名字。")
                out.append(Issue(
                    code="name.unused", level=LEVEL_WARNING,
                    line=n.line, col=n.col,
                    message=f"变量「{n.id}」在函数「{fn.name}」里绑定后从未被读取",
                    hint=hint, name=n.id,
                ))
    return out


def _丢弃返回值(program: A.Program) -> list[Issue]:
    """**B1（M296）**：`候选.排序按(键)` 这种「方法返回新列表、却把返回值丢了」的写法。

    为什么必须有这条检查：`中文字形数据集` 那边实测因此拿过 **14% 的准确率**，
    而且**没有任何报错** —— 因为「第一个元素」在没排序的列表里也总是存在，
    程序照常跑完，只是结果是错的。静默算错是最贵的一类 bug。

    ## 三条克制（宁可漏报，不可误报）

    1. 只看**语句位置**的调用（`ExprStmt`）。`令 x = 表.排序按(…)`、
       `返回 表.排序按(…)`、`打印(表.排序按(…))` 都不报 —— 返回值都被用了。
    2. 只看**方法名在名单里**的调用，且接收者写成名字（`甲.排序按(…)`）。
       静态拿不到类型，所以同名方法一律当列表方法看待 —— **这是本条唯一的
       误报源**，但概率极低（谁会自己写一个叫 `排序按` 却丢弃返回值的方法？）。
    3. **不报 `列表.排序` / `列表.打乱`**（就地改，丢弃返回值是对的）。
    """
    out: list[Issue] = []

    def 走(stmts) -> None:
        for st in stmts or []:
            if isinstance(st, A.ExprStmt) and isinstance(st.expr, A.Call):
                调 = st.expr
                fn = 调.func
                if (isinstance(fn, A.Attr) and isinstance(fn.obj, A.Name)):
                    名 = fn.attr
                    if 名 in _返回新列表的方法:
                        out.append(Issue(
                            code="call.discard", level=LEVEL_WARNING,
                            line=st.line, col=getattr(fn, "col", 1),
                            message=f"`{名}` 返回的是新列表（原列表不动），"
                                    f"这样丢掉返回值等于什么都没做",
                            hint=(f"接住它：`结果 = {fn.obj.id}.{名}(…)`；"
                                  f"要就地排就用 `列表.排序(…)`"
                                  if 名 in ("排序按", "排序按比较") else
                                  f"接住它：`结果 = {fn.obj.id}.{名}(…)`"),
                            name=名,
                        ))
                    elif 名 == "合并":
                        out.append(Issue(
                            code="call.discard", level=LEVEL_WARNING,
                            line=st.line, col=getattr(fn, "col", 1),
                            message=f"`{名}` 返回的是新字典（原字典不动），"
                                    f"这样丢掉返回值等于什么都没做",
                            hint=f"接住它：`结果 = {fn.obj.id}.{名}(…)`；"
                                 f"要就地改就用 `字典.更新(…)`",
                            name=名,
                        ))
                    elif 名 in ("并集", "交集", "差集", "对称差"):
                        out.append(Issue(
                            code="call.discard", level=LEVEL_WARNING,
                            line=st.line, col=getattr(fn, "col", 1),
                            message=f"`{名}` 返回的是新集合（原集合不动），"
                                    f"这样丢掉返回值等于什么都没做",
                            hint=f"接住它：`结果 = {fn.obj.id}.{名}(…)`",
                            name=名,
                        ))
            # 语句体里再往下走（函数体 / 分支 / 循环体 / 尝试体）
            for child in scope.child_nodes(st):
                走([child])

    走(program.body)
    return out


def _可疑相等(program: A.Program) -> list[Issue]:
    """`甲 == 甲`（`!=` / `是` / `不是` 同理）：同一个名字在两边，结果恒定。"""
    out: list[Issue] = []
    for node in scope.walk_nodes(program):
        if not isinstance(node, A.Compare):
            continue
        prev = node.left
        for op, right in zip(node.ops, node.comparators):
            if (isinstance(prev, A.Name) and isinstance(right, A.Name)
                    and prev.id == right.id and op in _SELF_COMPARE_OPS):
                out.append(Issue(
                    code="compare.self", level=LEVEL_WARNING,
                    line=prev.line, col=prev.col,
                    message=f"「{prev.id} {op} {prev.id}」两边是同一个名字，"
                            f"这个比较的结果是恒定的",
                    hint="是不是该拿另外两个值来比？",
                    name=prev.id,
                ))
            prev = right
    return out


def _未知模块成员(program: A.Program) -> list[Issue]:
    """`模块.成员` 里那个成员不存在（M277 / 磐石 IDE 的 O-13）。

    **以前不查**：`路径.目录名("D:/a/b")`（`目录名` 不存在）能让静态检查全绿
    （`{"ok": true, "issues": []}`），**跑到那一行才 E0302**。
    而内置模块的成员表**编译期就有**（`stdlib_sigs.json`）—— 模块成员拼错是
    最常见的手滑，反馈延迟不该是「跑到那行」。

    ⚠️ **三条克制**（宁可漏报，不可误报；误报会让用户关掉检查）：
    ① **只查标准库模块**（`from python` / `本地包` 的成员表编译期不可靠）；
    ② **只查 `X.成员` 这一段**的形态（`a.b.c` 的中间那截类型编译期不知道）；
    ③ **模块名被重新绑定过就不查**（`令 路径 = [1,2]` 之后 `路径.长度` 是列表方法）。
    """
    # 延迟导入：`checker` 是基础模块，别在 import 期就把编译器/签名表拖进来
    from .compiler import _模块成员表
    from .runtime import _模块没有这个的提示

    表 = _模块成员表()

    # ① 收集「标准库模块名」与「被重新绑定的」
    节点们 = list(scope.walk_nodes(program))
    # ⚠️ **必须分两轮**：`walk_nodes` 的顺序不保证「先父后子」，
    #    写成一轮 `if Import … elif Assign …` 时，赋值可能先被看到
    #    ⇒ 那时 `模块名` 还是空的 ⇒ 不记「被遮」 ⇒ `令 路径 = [1,2]` 之后误报
    #    （M277 实测：c3.jsh 就这么误报的）。
    模块名: set[str] = set()
    for node in 节点们:
        if isinstance(node, A.Import) and not node.from_python and not node.from_local:
            模块名.add(node.alias or node.name)
    被遮: set[str] = set()
    for node in 节点们:
        if isinstance(node, A.Assign):
            # 赋值目标里出现模块名 ⇒ 它不再是模块
            for 目标 in scope.flatten(getattr(node, "target", None)):
                if isinstance(目标, A.Name) and 目标.id in 模块名:
                    被遮.add(目标.id)

    # 🔴 **只查「被调用」的成员**（`模块.成员(...)`），不查「当值用」的（`模块.常量`）。
    #
    # 为什么：模块里除了函数还有**常量**（`数学.圆周率`），而成员表
    # （`stdlib_sigs.json` / `--dump-stdlib`）**只收函数**。
    # 第一版查了所有 `X.成员` ⇒ 全语料立刻报了 2 处 `数学.圆周率` 假警报。
    #
    # ⚠️ 代价：`令 f = 模块.写错的名字`（不调用）查不出来 —— **这是有意的**，
    #    「宁可漏报，不可误报」。
    被调的成员: set[int] = set()
    for node in 节点们:
        if isinstance(node, A.Call) and isinstance(node.func, A.Attr):
            被调的成员.add(id(node.func))

    out: list[Issue] = []
    for node in 节点们:
        # ② 只看 `X.成员`（`obj` 直接是个名字，不是又一个属性访问）**且被调用**
        if not isinstance(node, A.Attr) or not isinstance(node.obj, A.Name):
            continue
        if id(node) not in 被调的成员:
            continue
        名 = node.obj.id
        if 名 not in 模块名 or 名 in 被遮:
            continue
        成员们 = 表.get(名)
        if not 成员们:          # 表里没有这个模块（保守放行）
            continue
        if node.attr in 成员们:
            continue
        out.append(Issue(
            code="module.unknown_member", level=LEVEL_ERROR,
            line=getattr(node, "attr_line", None) or node.line,
            col=getattr(node, "attr_col", None) or node.col,
            message=f"模块「{名}」里没有「{node.attr}」",
            hint=_模块没有这个的提示(名, 成员们, node.attr),
            name=f"{名}.{node.attr}",
        ))
    return out


def _块作用域错误(program: A.Program) -> list[Issue]:
    """**M334**：块级作用域越界引用（O-20/P-9）—— 与运行期同 code/位置/消息。

    规则本体在 `blockscope`（复用编译器的收集器与树遍历的遍历口径，不另写一套）；
    这里只把每条违规翻成 `Issue`（错误级 E0301）。
    """
    from . import blockscope
    from . import declcheck

    # 函数里裸赋值（漏写 `令`）已经由 E0306 报在赋值处；运行期也是先报 E0306、
    # 不会再到 E0301 —— 这里不重复报同一名字的块越界，免得提示说「块里 `令` 的」
    # 而用户根本没写 `令`。
    漏令名 = {v.name for v in declcheck.扫描(program)}
    out: list[Issue] = []
    for 名, 节点 in blockscope.收集(program):
        if 名 in 漏令名:
            continue
        out.append(Issue(
            code="E0301", level=LEVEL_ERROR,
            line=getattr(节点, "line", 1) or 1,
            col=getattr(节点, "col", 1) or 1,
            message=f"找不到这个名字：找不到名字「{名}」",
            hint=blockscope.块提示(名, program),
            name=名,
        ))
    return out


def _未绑定局部(program: A.Program) -> list[Issue]:
    """**M372**：函数里读了之后才 `令`/定义的同名局部（M40「赋值即变局部」）。

    规则本体在 `blockscope.未绑定局部`（与运行期同语义）；这里翻成 E0301
    错误级 Issue —— code/位置/消息/提示与运行期 `unbound_local_error` 同源，
    让 `源码静态检查` 在运行前抓住「赋值即变局部导致读报 E0301」。
    已经报 E0306（漏写 `令`）的名字不重复报 E0301（运行期先报 E0306）。
    """
    from . import blockscope
    from . import declcheck

    漏令名 = {v.name for v in declcheck.扫描(program)}
    out: list[Issue] = []
    见过: set[tuple[str, int, int]] = set()
    for 名, 节点, 外层有 in blockscope.未绑定局部(program):
        if 名 in 漏令名:
            continue
        行 = getattr(节点, "line", 1) or 1
        列 = getattr(节点, "col", 1) or 1
        key = (名, 行, 列)
        if key in 见过:
            continue
        见过.add(key)
        提示 = (blockscope.未绑定遮蔽提示 if 外层有
              else blockscope.未绑定默认提示).format(name=名)
        out.append(Issue(
            code="E0301", level=LEVEL_ERROR,
            line=行, col=列,
            message=f"找不到这个名字：名字「{名}」在赋值之前被用到了",
            hint=提示,
            name=名,
        ))
    return out


def _顶层绑定_本句(st: Any) -> set[str]:
    """一条模块顶层语句**直接**绑定的名字（M334 先用后定义用）。

    只认持久可见的顶层定义：`令 x = …`（含目标列表）、`函数` / `类` / `记录`、
    `导入`。块里的 `令` 归块作用域管（M231），不算这里。
    """
    if isinstance(st, A.Assign):
        return {n.id for n in scope.flatten(getattr(st, "target", None))
                if isinstance(n, A.Name)}
    if isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
        return {st.name}
    if isinstance(st, A.Import):
        return {st.alias or st.name}
    return set()


def _即时读名(st: Any, 出: list[A.Name], 绑定目标: Optional[set] = None) -> None:
    """收集「这条模块级语句**执行时立刻会读**的名字」。

    `FuncDef` / `Lambda` 的函数体是**延后执行**的（跳过），但默认值在定义处求值
    （要收）；`ClassDef` 的基类与类体里 `=` 右边在定义时求值（收），方法体跳过。
    条件 / 循环体 / 尝试体在执行到那一句时也会跑，照样收。
    """
    if st is None:
        return
    if isinstance(st, A.FuncDef):
        for d in (st.defaults or []):
            if d is not None:
                _即时读名(d, 出)
        return
    if isinstance(st, A.ClassDef):
        # `base` 是文本名字（不是 Name 节点）—— 由调用方按位置另判；类体里的
        # 赋值右边 / 其它立即执行语句收，方法跳过。
        for st2 in st.body:
            if isinstance(st2, A.FuncDef):
                continue
            _即时读名(st2, 出)
        return
    if isinstance(st, A.RecordDef):
        for _f, d in st.fields:
            if d is not None:
                _即时读名(d, 出)
        return
    if isinstance(st, A.Lambda):
        for d in (st.defaults or []):
            if d is not None:
                _即时读名(d, 出)
        return
    if isinstance(st, A.Name):
        if 绑定目标 and st.id in 绑定目标:
            return
        出.append(st)
        return
    if isinstance(st, A.Comprehension):
        # 推导式的目标名在方括号里可见；其余表达式立刻求值（iter 先于其它）。
        tgt = getattr(st, "target", None)
        tgt名 = {tgt.id} if isinstance(tgt, A.Name) else set()
        _即时读名(getattr(st, "iter", None), 出)
        _即时读名(getattr(st, "elt", None), 出, tgt名)
        _即时读名(getattr(st, "key", None), 出, tgt名)
        _即时读名(getattr(st, "value", None), 出, tgt名)
        _即时读名(getattr(st, "condition", None), 出, tgt名)
        return
    if isinstance(st, (list, tuple)):
        for x in st:
            _即时读名(x, 出)
        return
    if isinstance(st, A.If):
        for 测, 体 in st.branches:
            _即时读名(测, 出)
            _即时读名(体, 出)
        if st.orelse:
            _即时读名(st.orelse, 出)
        return
    if isinstance(st, A.For):
        目标 = {n.id for n in scope.flatten(getattr(st, "target", None))
                if isinstance(n, A.Name)}
        _即时读名(st.iter, 出)
        体: list[A.Name] = []
        _即时读名(st.body, 体, 目标)
        出.extend(体)
        return
    if isinstance(st, (A.Loop, A.While)):
        _即时读名(getattr(st, "times", None), 出)
        _即时读名(getattr(st, "test", None), 出)
        _即时读名(st.body, 出)
        return
    if isinstance(st, A.Try):
        _即时读名(st.body, 出)
        for h in st.handlers:
            _即时读名(getattr(h, "type", None), 出)
            捕获 = {h.name} if h.name else set()
            捕获读: list[A.Name] = []
            _即时读名(h.body, 捕获读, 捕获)
            出.extend(捕获读)
        if st.finalbody:
            _即时读名(st.finalbody, 出)
        return
    if isinstance(st, A.Assign):
        目标名 = {n.id for n in scope.flatten(getattr(st, "target", None))
                  if isinstance(n, A.Name)}
        if st.op != "=":
            # 复合赋值先读旧值
            for n in scope.flatten(getattr(st, "target", None)):
                if isinstance(n, A.Name):
                    出.append(n)
        # 非名字目标（下标/属性）里的名字是读
        for n in scope.flatten(getattr(st, "target", None)):
            if isinstance(n, A.Name):
                continue
            _即时读名(n, 出)
        _即时读名(st.value, 出)
        return
    if isinstance(st, A.ExprStmt):
        _即时读名(st.expr, 出)
        return
    if isinstance(st, A.Return):
        _即时读名(st.value, 出)
        return
    if isinstance(st, A.Raise):
        _即时读名(st.value, 出)
        return
    if isinstance(st, A.Global):
        return
    # 其余节点：按 dataclass 字段递归（保守收所有表达式）
    import dataclasses

    if not dataclasses.is_dataclass(st):
        return
    for f in dataclasses.fields(st):
        值 = getattr(st, f.name, None)
        if isinstance(值, (A.Node, list)):
            _即时读名(值, 出)


def _先用后定义(program: A.Program) -> list[Issue]:
    """**M334 / 桌面营造 D26**：模块级语句引用了后面才定义的函数/类/变量。

    函数/类定义**不提升**：模块顶层从上往下执行，读到还没绑定的名字运行期报
    E0301。静态检查按顶层语句顺序算：
    · `已定义`：前面语句已经绑定的顶层名字；
    · `后面才有`：后面语句会绑定的名字（倒序累计）。
    读到既不在 `已定义` 又属于 `后面才有` 的名字 → 报 E0301（与运行期同 code/
    位置/消息）。函数体内的读取延后执行，**不算**（只有默认值/类体赋值等定义处
    求值的才看）。
    """
    from . import blockscope

    语句们 = list(program.body)
    后面: list[set[str]] = [set() for _ in 语句们]
    累计: set[str] = set()
    for i in range(len(语句们) - 1, -1, -1):
        后面[i] = set(累计)
        累计 |= _顶层绑定_本句(语句们[i])
    已定义: set[str] = set()
    出: list[Issue] = []
    见过: set[tuple[str, int, int]] = set()
    for i, st in enumerate(语句们):
        读们: list[A.Name] = []
        _即时读名(st, 读们)
        # 类基类名是文本不是 Name：按类头位置另收（同文件后面才定义也报）
        if isinstance(st, A.ClassDef) and st.base and st.base in 后面[i] and st.base not in 已定义:
            key = (st.base, st.line, st.col)
            if key not in 见过:
                见过.add(key)
                出.append(Issue(
                    code="E0301", level=LEVEL_ERROR,
                    line=st.line, col=st.col,
                    message=f"找不到这个名字：找不到名字「{st.base}」",
                    hint=(f"「{st.base}」在这条模块级语句里被先用了，但它要到后面才定义"
                          f"（函数/类定义不会提升）——把「{st.base}」的定义移到前面"),
                    name=st.base,
                ))
        for n in 读们:
            名 = n.id
            if 名 in 已定义 or 名 not in 后面[i]:
                continue
            key = (名, n.line, n.col)
            if key in 见过:
                continue
            见过.add(key)
            出.append(Issue(
                code="E0301", level=LEVEL_ERROR,
                line=n.line, col=n.col,
                message=f"找不到这个名字：找不到名字「{名}」",
                hint=(f"「{名}」在这条模块级语句里被先用了，但它要到后面才定义"
                      f"（函数/类定义不会提升）——把「{名}」的定义移到前面再使用"),
                name=名,
            ))
        已定义 |= _顶层绑定_本句(st)
    return 出


def _遮蔽模块(program: A.Program, lang: LangData) -> list[Issue]:
    """**M334 / 中文字形数据集 #4**：局部变量与导入的标准库模块同名。

    字形数据集的最小复现：`导入 字体` 之后，函数里 `遍历 字体 在 字体们：字体.打开(...)`。
    这里的 `字体` 是局部变量（文本），运行期报 `E2002 「文本」没有方法「打开」`，
    完全不提「你遮住了模块 字体」。静态检查直接点出遮蔽与改法：
    · 只认**标准库模块导入**（`导入 字体` / `导入 字体 为 别名`）；
    · 只报「同名局部确实存在、又拿它当属性基址」的地方（`字体.打开`）—— 正常用
      模块的地方不报；纯粹的局部变量不与模块同名也不报；
    · level 是警告（遮蔽本身不是语法错，跑得通时只是语义变了）。
    """
    # 模块级导入：绑定名 → (模块原名, Import 节点)
    导入们: dict[str, tuple[str, Any]] = {}
    for st in program.body:
        if isinstance(st, A.Import) and not st.from_python and not st.from_local:
            if st.name in lang.stdlib:
                导入们[st.alias or st.name] = (st.name, st)

    if not 导入们:
        return []

    def 边收集(body, 出: set[str]) -> None:
        """收集一层作用域里所有绑定名（不深入嵌套函数/类的函数体；嵌套定义的名字
        本身绑在外层）。"""
        for st in body:
            if isinstance(st, A.Assign):
                for n in scope.flatten(getattr(st, "target", None)):
                    if isinstance(n, A.Name):
                        出.add(n.id)
            elif isinstance(st, A.For):
                for n in scope.flatten(getattr(st, "target", None)):
                    if isinstance(n, A.Name):
                        出.add(n.id)
                边收集(st.body, 出)
            elif isinstance(st, (A.Loop, A.While)):
                边收集(st.body, 出)
            elif isinstance(st, A.If):
                for _测, 体 in st.branches:
                    边收集(体, 出)
                if st.orelse:
                    边收集(st.orelse, 出)
            elif isinstance(st, A.Try):
                边收集(st.body, 出)
                for h in st.handlers:
                    if h.name:
                        出.add(h.name)
                    边收集(h.body, 出)
                if st.finalbody:
                    边收集(st.finalbody, 出)
            elif isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
                出.add(st.name)
            elif isinstance(st, A.Import):
                出.add(st.alias or st.name)

    out: list[Issue] = []
    已报: set[tuple[str, int, int]] = set()

    def 查表达式(e, 遮蔽: dict[str, str]) -> None:
        if e is None:
            return
        if isinstance(e, list):
            for x in e:
                查表达式(x, 遮蔽)
            return
        if isinstance(e, A.Attr) and isinstance(getattr(e, "obj", None), A.Name):
            名字 = e.obj.id
            if 名字 in 遮蔽 and 名字 in 导入们:
                实 = getattr(e, "attr", "")
                行 = getattr(e, "attr_line", None) or e.obj.line
                列 = getattr(e, "attr_col", None) or e.obj.col
                key = (名字, 行, 列)
                if key not in 已报:
                    已报.add(key)
                    模块名 = 导入们[名字][0]
                    out.append(Issue(
                        code="name.shadow_module", level=LEVEL_WARNING,
                        line=行, col=列,
                        message=f"局部变量「{名字}」遮住了模块「{模块名}」",
                        hint=(f"这里 `{名字}.{实}` 访问的是局部变量（{遮蔽[名字]}），"
                              f"不是模块「{模块名}」。给局部换个名字（如「项」），"
                              f"或给模块起别名：`导入 {模块名} 为 {模块名}库`，"
                              f"之后用 `{模块名}库.{实}(…)`"),
                        name=名字,
                    ))
        import dataclasses

        if not dataclasses.is_dataclass(e):
            return
        for f in dataclasses.fields(e):
            值 = getattr(e, f.name, None)
            if isinstance(值, (A.Node, list)):
                查表达式(值, 遮蔽)

    def 走语句们(stmts, 遮蔽: dict[str, str]) -> None:
        for st in stmts:
            走语句(st, 遮蔽)

    def 走语句(st, 遮蔽: dict[str, str]) -> None:
        if isinstance(st, A.FuncDef):
            # 默认值在外层求值（外层遮蔽有效）
            for d in (st.defaults or []):
                if d is not None:
                    查表达式(d, 遮蔽)
            局部: set[str] = set(st.params)
            边收集(st.body, 局部)
            # `全局 x` 声明过的名字不是局部
            for node in scope.walk_nodes(st):
                if isinstance(node, A.Global):
                    局部 -= set(node.names)
            新遮蔽 = dict(遮蔽)
            for 名 in 局部:
                if 名 in 导入们:
                    新遮蔽[名] = "局部变量"
            走语句们(st.body, 新遮蔽)
            return
        if isinstance(st, A.ClassDef):
            局部 = {node.name for node in st.body if isinstance(node, A.FuncDef)}
            方法体跳过 = True
            for node in st.body:
                if isinstance(node, A.FuncDef):
                    continue
                走语句(node, 遮蔽)
            return
        if isinstance(st, A.Lambda):
            for d in (st.defaults or []):
                if d is not None:
                    查表达式(d, 遮蔽)
            局部 = set(st.params)
            边收集(st.body, 局部)
            新遮蔽 = dict(遮蔽)
            for 名 in 局部:
                if 名 in 导入们:
                    新遮蔽[名] = "局部变量"
            走语句们(st.body, 新遮蔽)
            return
        if isinstance(st, A.Assign):
            查表达式(st.value, 遮蔽)
            查表达式(st.target, 遮蔽)
            return
        if isinstance(st, A.ExprStmt):
            查表达式(st.expr, 遮蔽)
            return
        if isinstance(st, A.Return):
            查表达式(st.value, 遮蔽)
            return
        if isinstance(st, A.Raise):
            查表达式(st.value, 遮蔽)
            return
        if isinstance(st, A.If):
            for 测, 体 in st.branches:
                查表达式(测, 遮蔽)
                走语句们(体, 遮蔽)
            if st.orelse:
                走语句们(st.orelse, 遮蔽)
            return
        if isinstance(st, A.For):
            查表达式(st.iter, 遮蔽)
            # 循环变量若遮住模块，在循环体内生效
            局部 = {n.id for n in scope.flatten(getattr(st, "target", None))
                    if isinstance(n, A.Name)}
            新遮蔽 = dict(遮蔽)
            for 名 in 局部:
                if 名 in 导入们:
                    新遮蔽[名] = "循环变量"
            走语句们(st.body, 新遮蔽)
            return
        if isinstance(st, (A.Loop, A.While)):
            查表达式(getattr(st, "times", None), 遮蔽)
            查表达式(getattr(st, "test", None), 遮蔽)
            走语句们(st.body, 遮蔽)
            return
        if isinstance(st, A.Try):
            走语句们(st.body, 遮蔽)
            for h in st.handlers:
                查表达式(getattr(h, "type", None), 遮蔽)
                新遮蔽 = dict(遮蔽)
                if h.name and h.name in 导入们:
                    新遮蔽[h.name] = "捕获变量"
                走语句们(h.body, 新遮蔽)
            if st.finalbody:
                走语句们(st.finalbody, 遮蔽)
            return
        if isinstance(st, A.Import):
            return
        # 其余语句：查字段里的表达式
        import dataclasses

        if not dataclasses.is_dataclass(st):
            return
        for f in dataclasses.fields(st):
            值 = getattr(st, f.name, None)
            if isinstance(值, (A.Node, list)):
                查表达式(值, 遮蔽)

    # 模块级：导入本身不算遮蔽；先收集顶层其它绑定（赋值/函数/类…）
    模块局部: set[str] = set()
    for st in program.body:
        if isinstance(st, (A.Assign, A.For)):
            for n in scope.flatten(getattr(st, "target", None)):
                if isinstance(n, A.Name):
                    模块局部.add(n.id)
        elif isinstance(st, (A.FuncDef, A.ClassDef, A.RecordDef)):
            模块局部.add(st.name)
    模块遮蔽: dict[str, str] = {名: "模块级变量" for 名 in 模块局部 if 名 in 导入们}
    走语句们(program.body, 模块遮蔽)
    return out


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def check_program(program: A.Program,
                  lang: Optional[LangData] = None,
                  extra_known: Optional[set[str]] = None,
                  type_check: bool = False) -> list[Issue]:
    """对一棵已解析的 AST 跑全部检查，按位置排序返回。

    `type_check=True`（M369，可选 `--类型检查`）：追加静态类型检查的 E04xx
    问题（默认 False，既有输出零变化）。
    """
    lang = lang or LangData()
    issues: list[Issue] = []
    issues += _未定义名(program, lang, extra_known)
    issues += _遮蔽内建(program, lang)
    issues += _未使用变量(program)
    issues += _可疑相等(program)
    # M277：模块成员拼错 —— 这条以前**根本不查**，所以静态检查对它是全绿
    issues += _未知模块成员(program)
    # M296 / B2：函数里漏写 `令` 的赋值 —— **错误**级（运行时它会静默算错）
    issues += _漏写令(program)
    # M296 / B1：`表.排序按(…)` 丢掉返回值 —— 警告级（不改语义，只提醒）
    issues += _丢弃返回值(program)
    # M334 / 磐石 IDE O-20/P-9 · 桌面营造 D26：与运行期同码的 E0301 两类
    issues += _块作用域错误(program)
    # M372：函数里先读后 `令`/定义（赋值即变局部 → 运行期 E0301）静态同抓
    issues += _未绑定局部(program)
    issues += _先用后定义(program)
    # M334 / 中文字形数据集 #4：局部变量遮住模块
    issues += _遮蔽模块(program, lang)
    # M369：可选静态类型检查（默认关；不改默认语义）
    if type_check:
        from . import typecheck as _tc
        issues += _tc.check_program(program)
    issues.sort(key=lambda i: (i.line, i.col, i.code))
    return issues


def _漏写令(program: A.Program) -> list[Issue]:
    """**M296 / B2**：函数里给一个还没 `令` 过的名字赋值 → 错误。

    规则本体在 `declcheck`（编译器 / 树遍历 / 这里共用的**唯一实现**）——
    这里只把结果翻成 `Issue`，好让 `jishi --check` 与编辑器诊断看得见。
    """
    from . import declcheck

    return [Issue(code="E0306", level=LEVEL_ERROR,
                  line=v.line, col=v.col,
                  message=f"函数里漏写 `令`：给「{v.name}」赋值前要先 `令` 一个",
                  hint=declcheck.提示(v), name=v.name)
            for v in declcheck.扫描(program)]


def check_source(text: str, filename: str = "<检查>",
                 lang: Optional[LangData] = None,
                 extra_known: Optional[set[str]] = None,
                 type_check: bool = False) -> list[Issue]:
    """检查一段源码文本。**语法错也当一条问题返回**（不往外抛）。"""
    try:
        program = parse_source(text, filename)
    except JishiError as e:
        message = e.title if not e.message else f"{e.title}：{e.message}"
        return [Issue(
            code=e.code, level=LEVEL_ERROR,
            line=e.line or 1, col=e.col or 1,
            message=message, hint=e.hint or "",
        )]
    return check_program(program, lang, extra_known, type_check)


def _找包目录(p: Path) -> Optional[Path]:
    """从文件所在目录往上找最近的 `包.json`（跳过 `.jishi` 安装目录）。"""
    try:
        起 = p.resolve().parent
    except OSError:
        起 = p.parent
    for d in [起, *起.parents]:
        if d.name == ".jishi":
            continue
        if (d / "包.json").is_file():
            return d
    return None


def 包上下文(p: str | Path) -> set[str]:
    """同一本地包里兄弟模块的顶层定义名（M334 包感知静态检查）。

    本地包（目录里有 `包.json`）的 `.jsh` 模块在编译期展开进**同一命名空间**；
    单文件静态检查不知道兄弟模块，跨模块引用全是 `name.undefined` 假阳性
    （基石数据库 W12：10 个模块 40+ 条）。这里读同目录全部 `.jsh` 的顶层定义
    并集作为已知名字；解析不了的兄弟模块跳过（保守）。结果按包目录缓存。
    """
    d = _找包目录(Path(p))
    if d is None:
        return set()
    names: set[str] = set()
    try:
        files = sorted(d.glob("*.jsh"))
    except OSError:
        files = []
    for f in files:
        try:
            prog = parse_source(f.read_text(encoding="utf-8"), str(f))
        except Exception:                                  # noqa: BLE001
            continue
        names |= scope.defined_names(prog)
    return names


def check_file(path: str | Path,
               lang: Optional[LangData] = None,
               type_check: bool = False) -> list[Issue]:
    """检查一个 `.jsh` 文件（M334：自动带上同包兄弟模块的定义名）。"""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return [Issue(code="check.read", level=LEVEL_ERROR, line=1, col=1,
                      message=f"读不了文件：{e}", hint="")]
    return check_source(text, str(p), lang, 包上下文(p), type_check)


#: 目录扫描时跳过的目录名（与工作区符号索引同一口径）
SKIP_DIRS = (".jishi", ".git", ".venv", "build-env", "node_modules", "__pycache__")


def iter_jsh_files(root: str | Path) -> Iterator[Path]:
    """按路径收集待检查的 `.jsh` 文件（是文件就返回它，是目录就递归找）。"""
    p = Path(root)
    if p.is_file():
        yield p
        return
    if not p.is_dir():
        return
    for child in sorted(p.rglob("*.jsh")):
        parts = set(child.parts)
        if parts & set(SKIP_DIRS):
            continue
        if any(part.startswith(".") and part != "." for part in child.parts):
            continue
        yield child


def check_paths(paths: Iterable[str | Path],
                lang: Optional[LangData] = None,
                type_check: bool = False) -> list[tuple[Path, Issue]]:
    """批量检查（文件或目录），返回 [(文件, 问题)]，按文件、位置排序。"""
    lang = lang or LangData()
    out: list[tuple[Path, Issue]] = []
    seen: set[Path] = set()
    for raw in paths:
        # M370：路径不存在以前被 `iter_jsh_files` 悄悄吞掉 —— 路径写错/文件挪走时
        # 「源码静态检查」照样绿（CI 形同虚设）。这里明确报一条 `check.read`
        # 错误（与两宿主同文案；目录存在但没有 .jsh 不算错，空目录仍绿）。
        _p = Path(raw)
        if not _p.exists():
            out.append((_p, Issue(
                code="check.read", level=LEVEL_ERROR, line=1, col=1,
                message=f"找不到路径：{_p}",
                hint="检查路径是否写对（相对当前工作目录）；文件或目录都要存在")))
            continue
        for path in iter_jsh_files(raw):
            key = path.resolve()
            if key in seen:
                continue
            seen.add(key)
            for issue in check_file(path, lang, type_check):
                out.append((path, issue))
    out.sort(key=lambda pair: (str(pair[0]), pair[1].line, pair[1].col, pair[1].code))
    return out
