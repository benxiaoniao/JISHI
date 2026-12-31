# -*- coding: utf-8 -*-
"""M369 · 可选静态类型检查（`--类型检查`）。

## 定位（先说不做什么）

**不是把基石变成静态类型系统**：默认关闭、不改运行语义、不动字节码；只在
`jishi 源码静态检查 --类型检查` / `jishi --check --类型检查` 时，对**写了标注**
的地方做保守检查。对没写标注的代码**不推导、不猜**（局部变量也不传播类型），
宁可漏报，不可误报 —— 静态检查一误报，用户就会学会忽略它。

## 检查点（每条正/反例见 `tests/test_m369_typecheck.py`）

| 码 | 检查点 |
|---|---|
| `E0401` | 调用已标注函数时，实参的已知类型与参数标注不符；参数默认值与标注不符 |
| `E0402` | 函数标注了返回类型，`返回` 的值（或裸 `返回` 的 `空`）与标注不符 |
| `E0403` | 已知类型的属性/方法访问：记录字段（读/构造字段名）、列表/文本/字典/集合方法名、标量乱读属性 |
| `E0404` | 明显不可满足的操作数类型：二元/一元运算、比较、`在/不在`、下标、`长度` 参数、调用已知非函数值 |
| `E0405` | 标准库函数调用：实参已知类型与标准库签名类型不符（签名类型与 `stdlib_sigs` 同源，不手抄） |

## 已知类型从哪来（都不是「猜」）

- 字面量：`1`→整数、`1.5`→小数、`"x"`→文本、`真/假`→布尔、`空`→空、`[]`→列表、`{}`→字典；
- 参数标注（`runtime._TYPE_PREDICATES` 认识的：整数/小数/文本/列表/字典/集合/布尔/空/函数/任意），
  以及本文件 `记录` / `枚举` 声明的名义类型名；
- 函数返回标注、标准库返回标注、几个确定返回类型的内建（`长度`→整数、`类型`→文本…）；
- 表达式组合（`1 + 2`→整数、`"a" + "b"`→文本、比较→布尔）—— 只由已知类型合成。

认不出的标注名（`订单`、`字节`、`图像`…）一律跳过（文档用途，运行期也不校验）；
参数没写标注 / 局部变量改写后一律当未知，不展开类型推导、不做控制流分析、不查穷尽性。
"""

from __future__ import annotations

from typing import Any, Optional

from . import ast_nodes as A
from .stdtype import normalize_jishi_type

#: 简单类型集合（`runtime._TYPE_PREDICATES` 同一张表；`任意` 含 `值`）
_SIMPLE_TYPES = frozenset({
    "整数", "小数", "文本", "列表", "字典", "集合", "布尔", "空", "函数", "任意",
})
_NUMERIC = frozenset({"整数", "小数"})
_ANY = "任意"
_CONTAINER_METHOD_TYPES = ("列表", "字典", "文本", "集合")

#: 确定返回类型的内建（做返回标注/实参检查时的已知事实；不含猜的）
_BUILTIN_RET = {
    "整数": "整数", "小数": "小数", "文本": "文本", "类型": "文本",
    "序数": "整数", "字符": "文本", "转储": "文本", "是实例": "布尔",
    "打印": "空", "断言": "空", "输入": "文本", "集合": "集合", "长度": "整数",
}


def _container_methods() -> dict[str, set[str]]:
    """内建容器的方法名表 —— 直接读 `runtime` 同一张表（不另抄）。"""
    from . import runtime as R

    return {
        "列表": set(R.LIST_METHODS.keys()),
        "字典": set(R.DICT_METHODS.keys()),
        "文本": set(R.STR_METHODS.keys()),
        "集合": set(R.SET_METHODS.keys()),
    }


def _stdlib_types() -> dict:
    from . import ai
    from .stdtype import scan
    table = ai.读类型表()
    if table is None:
        table = scan()
    return table


class _FuncSig:
    __slots__ = ("name", "params", "anns", "returns", "defaults")

    def __init__(self, node: A.FuncDef, records: dict[str, list[str]]):
        self.name = node.name
        self.params = list(node.params)
        raw_anns = list(getattr(node, "annotations", []) or [])
        self.anns: list[Optional[str]] = []
        for i in range(len(self.params)):
            raw = raw_anns[i] if i < len(raw_anns) else None
            self.anns.append(_norm_ann(raw, records))
        self.returns = _norm_ann(getattr(node, "returns", None), records)
        self.defaults = list(getattr(node, "defaults", []) or [])


def _norm_ann(raw: Optional[str], records: dict[str, list[str]]) -> Optional[str]:
    if not raw:
        return None
    t = normalize_jishi_type(raw)
    if t is not None:
        return t
    if raw in records:
        return raw
    return None


def _compatible(expected: Optional[str], actual: Optional[str],
                nullable: bool = False) -> bool:
    if expected is None or actual is None:
        return True
    if expected == _ANY or actual == _ANY:
        return True
    if nullable and actual == "空":
        return True
    return expected == actual


def _is_numeric(t: Optional[str]) -> bool:
    return t in _NUMERIC


def _compatible_stdlib(expected: Optional[str], actual: Optional[str],
                       nullable: bool = False) -> bool:
    """标准库参数兼容：Python 侧标注比实际实现窄（常见 `str(…)` / `int(…)` 兜底、
    整数传给 float 参数）——按「可接受」处理，宁可不报也不误报。"""
    if _compatible(expected, actual, nullable):
        return True
    if expected is None or actual is None or expected == _ANY or actual == _ANY:
        return True
    if _is_numeric(expected) and _is_numeric(actual):
        return True
    if expected == "文本" and actual in ("整数", "小数", "布尔"):
        return True
    return False


class _Ctx:
    def __init__(self, program: A.Program):
        self.records: dict[str, list[str]] = {}
        self.funcs: dict[str, _FuncSig] = {}
        self.module_shadow: set[str] = set()
        self.modules: dict[str, str] = {}
        self.issues: list[Any] = []
        self.methods = _container_methods()
        self.std_types = _stdlib_types()
        self._collect(program)

    def _collect(self, program: A.Program) -> None:
        for st in program.body:
            if isinstance(st, A.RecordDef):
                self.records[st.name] = [f for f, _ in st.fields]
        for st in program.body:
            if isinstance(st, A.Assign):
                for n in _target_names(st.target):
                    self.module_shadow.add(n)
            elif isinstance(st, A.For):
                for n in _target_names(st.target):
                    self.module_shadow.add(n)
        for st in program.body:
            if isinstance(st, A.Import) and not st.from_python and not st.from_local:
                alias = st.alias or st.name
                if alias not in self.module_shadow:
                    self.modules[alias] = st.name
        for st in program.body:
            if isinstance(st, A.FuncDef):
                self.funcs[st.name] = _FuncSig(st, self.records)

    # -- 问题 -----------------------------------------------------------------
    def _add(self, code: str, node: Any, message: str, hint: str, name: str,
             line: Optional[int] = None, col: Optional[int] = None) -> None:
        from .checker import Issue, LEVEL_ERROR
        self.issues.append(Issue(
            code=code, level=LEVEL_ERROR,
            line=getattr(node, "line", 1) if line is None else line,
            col=getattr(node, "col", 1) if col is None else col,
            message=message, hint=hint, name=name))

    # -- 类型计算（同时做操作数检查） ------------------------------------------
    def expr(self, node: Any, env: dict[str, Optional[str]]) -> Optional[str]:
        if node is None:
            return None
        if isinstance(node, A.Num):
            v = node.value
            if isinstance(v, bool):
                return "布尔"
            if isinstance(v, float):
                return "小数"
            return "整数"
        if isinstance(node, A.Str):
            return "文本"
        if isinstance(node, A.Name):
            if node.id in env:
                return env[node.id]
            if node.id == "空":
                return "空"
            if node.id in ("真", "假"):
                return "布尔"
            return None
        if isinstance(node, A.List):
            for e in node.elements:
                self.expr(e, env)
            return "列表"
        if isinstance(node, A.Dict):
            for k, v in zip(node.keys, node.values):
                self.expr(k, env)
                self.expr(v, env)
            return "字典"
        if isinstance(node, A.Lambda):
            self._check_lambda(node, env)
            return "函数"
        if isinstance(node, A.Comprehension):
            self.expr(node.iter, env)
            sub = dict(env)
            for n in _target_names(node.target):
                sub[n] = None
            if getattr(node, "condition", None) is not None:
                self.expr(node.condition, sub)
            if getattr(node, "kind", "list") == "dict":
                if getattr(node, "key", None) is not None:
                    self.expr(node.key, sub)
                if getattr(node, "value", None) is not None:
                    self.expr(node.value, sub)
                return "字典"
            self.expr(node.elt, sub)
            return "列表"
        if isinstance(node, A.BinOp):
            return self._binop(node, env)
        if isinstance(node, A.UnaryOp):
            return self._unary(node, env)
        if isinstance(node, A.BoolOp):
            for v in node.values:
                self.expr(v, env)
            return "布尔"
        if isinstance(node, A.Compare):
            return self._compare(node, env)
        if isinstance(node, A.Call):
            return self._call(node, env)
        if isinstance(node, A.Attr):
            return self._attr(node, env)
        if isinstance(node, A.Subscript):
            bt = self.expr(node.obj, env)
            self.expr(node.index, env)
            if bt is not None and bt != _ANY and bt not in ("列表", "字典", "文本"):
                self._add(
                    "E0404", node, f"「{bt}」不能用下标访问",
                    "下标只能用于 列表 / 字典 / 文本", bt)
            return None
        if isinstance(node, A.Slice):
            if node.start is not None:
                self.expr(node.start, env)
            if node.stop is not None:
                self.expr(node.stop, env)
            if node.step is not None:
                self.expr(node.step, env)
            return None
        if isinstance(node, A.TargetList):
            for n in node.names:
                self.expr(n, env)
            return None
        # 兜底：不认识的表达式节点也把子表达式走一遍（语法错不该出现）
        for child in _children(node):
            self.expr(child, env)
        return None

    def _binop(self, node: A.BinOp, env: dict[str, Optional[str]]) -> Optional[str]:
        lt = self.expr(node.left, env)
        rt = self.expr(node.right, env)
        op = node.op
        if op in ("+", "-", "*", "/", "//", "%", "**"):
            if lt is None or rt is None or lt == _ANY or rt == _ANY:
                return None
            if op == "+":
                if _is_numeric(lt) and _is_numeric(rt):
                    return "小数" if "小数" in (lt, rt) else "整数"
                if lt == rt == "文本":
                    return "文本"
                if lt == rt == "列表":
                    return "列表"
            else:
                if op == "*" and ((lt == "文本" and rt == "整数")
                                  or (lt == "整数" and rt == "文本")):
                    return "文本"
                if _is_numeric(lt) and _is_numeric(rt):
                    if op == "/" or "小数" in (lt, rt):
                        return "小数"
                    return "整数"
            self._add(
                "E0404", node, f"运算符「{op}」不能用于「{lt}」和「{rt}」",
                "检查两边操作数的类型；需要拼接或转换时先显式转成同一种类型"
                "（如 `文本(...)` / `整数(...)`）", op)
            return None
        if op in ("&", "|", "^", "<<", ">>"):
            if lt is None or rt is None or lt == _ANY or rt == _ANY:
                return None
            if lt == "整数" and rt == "整数":
                return "整数"
            self._add(
                "E0404", node, f"运算符「{op}」不能用于「{lt}」和「{rt}」",
                "位运算只收整数；先确认两边都是整数", op)
            return None
        return None

    def _unary(self, node: A.UnaryOp, env: dict[str, Optional[str]]) -> Optional[str]:
        t = self.expr(node.operand, env)
        op = node.op
        if op == "-":
            if t is None or t == _ANY:
                return None
            if _is_numeric(t):
                return t
            if t == "布尔":
                return "整数"          # 与运行期一致：`-真` → -1
            self._add(
                "E0404", node, f"运算符「-」不能用于「{t}」",
                "取负号只能用于数字（整数 / 小数）", "-")
            return None
        if op == "非":
            return "布尔"
        return None

    def _compare(self, node: A.Compare, env: dict[str, Optional[str]]) -> Optional[str]:
        lt = self.expr(node.left, env)
        for op, right in zip(node.ops, node.comparators):
            rt = self.expr(right, env)
            if lt is not None and rt is not None and lt != _ANY and rt != _ANY:
                if op in ("<", ">", "<=", ">="):
                    ok = (_is_numeric(lt) and _is_numeric(rt)) or (
                        lt == "文本" and rt == "文本")
                    bad = False
                    if not ok:
                        if _is_numeric(lt) or _is_numeric(rt):
                            bad = True
                        elif lt == "文本" or rt == "文本":
                            bad = True
                    if bad:
                        self._add(
                            "E0404", node,
                            f"运算符「{op}」不能比较「{lt}」和「{rt}」",
                            "`< > <= >=` 只能比较两边都是数字、或两边都是文本", op)
                elif op in ("在", "不在"):
                    if rt not in ("列表", "字典", "集合", "文本"):
                        self._add(
                            "E0404", node,
                            f"「{op}」的右边要能装东西（列表 / 字典 / 集合 / 文本），"
                            f"但这里是「{rt}」",
                            "「在 / 不在」用于列表、字典、集合、文本", op)
                    elif rt == "文本" and lt != "文本":
                        self._add(
                            "E0404", node,
                            f"「{op}」的左边要求是「文本」，但这里是「{lt}」",
                            "在文本里找子串时两边都必须是文本", op)
            lt = rt
        return "布尔"

    def _call(self, node: A.Call, env: dict[str, Optional[str]]) -> Optional[str]:
        fn = node.func
        if isinstance(fn, A.Name):
            name = fn.id
            # `集合(...)` 内建
            if name == "集合" and "集合" not in env:
                for a in node.args:
                    self.expr(a, env)
                for _, v in node.keywords:
                    self.expr(v, env)
                return "集合"
            if name in self.records and name not in env and name not in self.module_shadow:
                self._check_record_ctor(name, node, env)
                return name
            if name in self.funcs and name not in env and name not in self.module_shadow:
                sig = self.funcs[name]
                self._check_user_call(sig, node, env)
                return sig.returns
            if name in _BUILTIN_RET and name not in env:
                arg_types = [self.expr(a, env) for a in node.args]
                for _, v in node.keywords:
                    self.expr(v, env)
                if name == "长度" and arg_types:
                    t = arg_types[0]
                    if t is not None and t != _ANY and t not in (
                            "列表", "文本", "字典", "集合"):
                        self._add(
                            "E0404", node.args[0],
                            f"「长度」需要列表 / 文本 / 字典 / 集合，"
                            f"但这里给的是「{t}」",
                            "把参数换成列表 / 文本 / 字典 / 集合，或先转换", "长度")
                return _BUILTIN_RET[name]
            # 已知不是函数的标注值被调用
            if name in env and env[name] is not None and env[name] != "函数" \
                    and env[name] != _ANY:
                t = env[name]
                self._add(
                    "E0404", node, f"「{t}」不能调用",
                    "只有函数 / 类 / 可调用对象才能加括号调用", name)
            for a in node.args:
                self.expr(a, env)
            for _, v in node.keywords:
                self.expr(v, env)
            return None
        if isinstance(fn, A.Attr):
            mod = self._module_of(fn.obj, env)
            if mod is not None and mod in self.std_types \
                    and fn.attr in self.std_types[mod]:
                return self._check_stdlib_call(mod, fn.attr, node, env)
            # 方法调用：先查属性/方法名，再走实参
            self._attr(fn, env)
            for a in node.args:
                self.expr(a, env)
            for _, v in node.keywords:
                self.expr(v, env)
            return None
        self.expr(fn, env)
        for a in node.args:
            self.expr(a, env)
        for _, v in node.keywords:
            self.expr(v, env)
        return None

    def _module_of(self, obj: Any, env: dict[str, Optional[str]]) -> Optional[str]:
        if isinstance(obj, A.Name) and obj.id not in env:
            return self.modules.get(obj.id)
        return None

    def _arg_type(self, node: Any, env: dict[str, Optional[str]]) -> Optional[str]:
        return self.expr(node, env)

    def _check_user_call(self, sig: _FuncSig, node: A.Call,
                         env: dict[str, Optional[str]]) -> None:
        for i, arg in enumerate(node.args):
            at = self._arg_type(arg, env)
            if i < len(sig.params):
                expected = sig.anns[i]
                if expected is not None and not _compatible(expected, at):
                    pname = sig.params[i]
                    self._add(
                        "E0401", arg,
                        f"调用「{sig.name}」时参数「{pname}」要求是「{expected}」，"
                        f"但这里给的是「{at}」",
                        f"把传给「{pname}」的值改成「{expected}」类型，"
                        f"或把「{sig.name}」的参数标注改成「{at}」", pname)
        for k, v in node.keywords:
            at = self._arg_type(v, env)
            if k in sig.params:
                idx = sig.params.index(k)
                expected = sig.anns[idx]
                if expected is not None and not _compatible(expected, at):
                    self._add(
                        "E0401", v,
                        f"调用「{sig.name}」时参数「{k}」要求是「{expected}」，"
                        f"但这里给的是「{at}」",
                        f"把传给「{k}」的值改成「{expected}」类型，"
                        f"或把「{sig.name}」的参数标注改成「{at}」", k)

    def _check_record_ctor(self, rec: str, node: A.Call,
                           env: dict[str, Optional[str]]) -> None:
        fields = self.records[rec]
        for a in node.args:
            self.expr(a, env)
        for k, v in node.keywords:
            self.expr(v, env)
            if k not in fields:
                self._add(
                    "E0403", node, f"记录「{rec}」没有字段「{k}」",
                    f"可用字段：{'、'.join(fields)}；改字段请用「值.改(字段 = 新值)」", k)

    def _check_stdlib_call(self, mod: str, func: str, node: A.Call,
                           env: dict[str, Optional[str]]) -> Optional[str]:
        entry = self.std_types[mod][func]
        params = entry.get("params", [])
        ret = entry.get("returns")
        mapped: dict[int, tuple[str, Optional[str], bool]] = {}
        for i, p in enumerate(params):
            pname, ptype, nullable = p[0], p[1], bool(p[2])
            if i < len(node.args):
                at = self.expr(node.args[i], env)
                if ptype and not _compatible_stdlib(ptype, at, nullable):
                    self._add(
                        "E0405", node.args[i],
                        f"标准库函数「{mod}.{func}」的参数「{pname}」要求是"
                        f"「{ptype}」，但这里给的是「{at}」",
                        f"按「{mod}.{func}」的签名改这个参数（需要「{ptype}」），"
                        f"或把值显式转成「{ptype}」", pname)
        # 多余的位置实参只求值、不校验（表里的 params 只覆盖已声明形参）
        for a in node.args[len(params):]:
            self.expr(a, env)
        by_name = {p[0]: p for p in params}
        for k, v in node.keywords:
            at = self.expr(v, env)
            p = by_name.get(k)
            if p is not None:
                ptype, nullable = p[1], bool(p[2])
                if ptype and not _compatible_stdlib(ptype, at, nullable):
                    self._add(
                        "E0405", v,
                        f"标准库函数「{mod}.{func}」的参数「{k}」要求是"
                        f"「{ptype}」，但这里给的是「{at}」",
                        f"按「{mod}.{func}」的签名改这个参数（需要「{ptype}」），"
                        f"或把值显式转成「{ptype}」", k)
        return ret

    def _attr(self, node: A.Attr, env: dict[str, Optional[str]]) -> Optional[str]:
        if isinstance(node.obj, A.Name) and node.obj.id not in env \
                and node.obj.id in self.modules:
            return None
        rt = self.expr(node.obj, env)
        if rt is None or rt == _ANY:
            return None
        attr = node.attr
        line = getattr(node, "attr_line", None) or node.line
        col = getattr(node, "attr_col", None) or node.col
        if rt in self.records:
            fields = self.records[rt]
            if attr in fields:
                return None
            if attr == "改":
                return rt
            self._add(
                "E0403", node, f"记录「{rt}」没有字段「{attr}」",
                f"可用字段：{'、'.join(fields)}；改字段请用「值.改(字段 = 新值)」",
                attr, line=line, col=col)
            return None
        if rt in self.methods:
            meths = self.methods[rt]
            if attr in meths:
                return None
            self._add(
                "E0403", node, f"「{rt}」没有方法「{attr}」",
                f"可用的方法：{'、'.join(sorted(meths))}", attr,
                line=line, col=col)
            return None
        self._add(
            "E0403", node, f"「{rt}」没有属性或方法「{attr}」",
            f"「{rt}」没有可读字段或方法；检查名字，或先确认值的类型",
            attr, line=line, col=col)
        return None

    def _check_lambda(self, node: A.Lambda, env: dict[str, Optional[str]]) -> None:
        raw_anns = list(getattr(node, "annotations", []) or [])
        sub = dict(env)
        for i, p in enumerate(node.params):
            ann = _norm_ann(raw_anns[i] if i < len(raw_anns) else None, self.records)
            sub[p] = ann
        defaults = list(getattr(node, "defaults", []) or [])
        for i, d in enumerate(defaults):
            if d is None:
                continue
            dt = self.expr(d, env)
            if i < len(node.params):
                expected = sub.get(node.params[i])
                if expected is not None and not _compatible(expected, dt):
                    pname = node.params[i]
                    self._add(
                        "E0401", d,
                        f"参数「{pname}」的默认值要求是「{expected}」，"
                        f"但默认值是「{dt}」",
                        f"把默认值改成「{expected}」类型，"
                        f"或把「{pname}」的标注改成「{dt}」", pname)
        self._walk_body(node.body, sub, None)

    # -- 语句遍历 ----------------------------------------------------------------
    def check_program(self, program: A.Program) -> None:
        self._walk_body(program.body, {}, None)

    def _walk_body(self, stmts: list, env: dict[str, Optional[str]],
                   ret_ann: Optional[str]) -> None:
        for st in stmts or []:
            self._walk_stmt(st, env, ret_ann)

    def _walk_stmt(self, st: Any, env: dict[str, Optional[str]],
                   ret_ann: Optional[str]) -> None:
        if isinstance(st, A.FuncDef):
            self._check_func(st, env)
            return
        if isinstance(st, A.ClassDef):
            for m in st.body:
                if isinstance(m, A.FuncDef):
                    self._check_func(m, {})
                else:
                    self._walk_stmt(m, env, None)
            return
        if isinstance(st, A.RecordDef):
            for _, d in st.fields:
                if d is not None:
                    self.expr(d, env)
            return
        if isinstance(st, A.Assign):
            self.expr(st.value, env)
            if isinstance(st.target, A.Name):
                env[st.target.id] = None
            elif isinstance(st.target, A.TargetList):
                for n in st.target.names:
                    if isinstance(n, A.Name):
                        env[n.id] = None
                    else:
                        self.expr(n, env)
            else:
                self.expr(st.target, env)
            return
        if isinstance(st, A.ExprStmt):
            self.expr(st.expr, env)
            return
        if isinstance(st, A.Return):
            if st.value is None:
                actual: Optional[str] = "空"
                loc = st
            else:
                actual = self.expr(st.value, env)
                loc = st.value
            if ret_ann is not None and not _compatible(ret_ann, actual):
                self._add(
                    "E0402", loc,
                    f"函数「{self._cur_func}」标注返回「{ret_ann}」，"
                    f"但这里的返回值是「{actual}」",
                    f"让返回值符合「{ret_ann}」，或把「{self._cur_func}」的返回标注"
                    f"改成「{actual}」", self._cur_func)
            return
        if isinstance(st, A.Raise):
            if st.value is not None:
                self.expr(st.value, env)
            return
        if isinstance(st, A.If):
            for cond, body in st.branches:
                self.expr(cond, env)
                self._walk_body(body, env, ret_ann)
            if st.orelse is not None:
                self._walk_body(st.orelse, env, ret_ann)
            return
        if isinstance(st, A.For):
            self.expr(st.iter, env)
            for n in _target_names(st.target):
                env[n] = None
            self._walk_body(st.body, env, ret_ann)
            return
        if isinstance(st, A.Loop):
            self.expr(st.times, env)
            self._walk_body(st.body, env, ret_ann)
            return
        if isinstance(st, A.While):
            self.expr(st.test, env)
            self._walk_body(st.body, env, ret_ann)
            return
        if isinstance(st, A.Try):
            self._walk_body(st.body, env, ret_ann)
            for h in st.handlers:
                if h.name:
                    env[h.name] = None
                self._walk_body(h.body, env, ret_ann)
            if st.finalbody is not None:
                self._walk_body(st.finalbody, env, ret_ann)
            return
        if isinstance(st, A.Global):
            return
        if isinstance(st, A.Import):
            return
        if isinstance(st, (A.Break, A.Continue, A.Pass)):
            return
        # 兜底：走子表达式
        for child in _children(st):
            if isinstance(child, A.Node):
                self.expr(child, env)

    _cur_func = ""

    def _check_func(self, node: A.FuncDef, outer_env: dict[str, Optional[str]]) -> None:
        raw_anns = list(getattr(node, "annotations", []) or [])
        params = list(node.params)
        sub = dict(outer_env)
        anns: list[Optional[str]] = []
        for i in range(len(params)):
            ann = _norm_ann(raw_anns[i] if i < len(raw_anns) else None,
                            self.records)
            anns.append(ann)
            sub[params[i]] = ann
        returns = _norm_ann(getattr(node, "returns", None), self.records)
        defaults = list(getattr(node, "defaults", []) or [])
        for i, d in enumerate(defaults):
            if d is None:
                continue
            dt = self.expr(d, outer_env)
            if i < len(anns) and anns[i] is not None:
                expected = anns[i]
                pname = params[i]
                if not _compatible(expected, dt):
                    self._add(
                        "E0401", d,
                        f"参数「{pname}」的默认值要求是「{expected}」，"
                        f"但默认值是「{dt}」",
                        f"把默认值改成「{expected}」类型，"
                        f"或把「{pname}」的标注改成「{dt}」", pname)
        old = self._cur_func
        self._cur_func = node.name
        self._walk_body(node.body, sub, returns)
        self._cur_func = old


def _target_names(target: Any):
    if isinstance(target, A.Name):
        return [target.id]
    if isinstance(target, A.TargetList):
        return [n.id for n in target.names if isinstance(n, A.Name)]
    return []


def _children(node: Any):
    if not isinstance(node, A.Node):
        return []
    out = []
    for f in node.__dataclass_fields__ if hasattr(node, "__dataclass_fields__") else ():
        v = getattr(node, f)
        if isinstance(v, A.Node):
            out.append(v)
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, A.Node):
                    out.append(x)
                elif isinstance(x, tuple):
                    for y in x:
                        if isinstance(y, A.Node):
                            out.append(y)
    return out


def check_program(program: A.Program) -> list:
    """对一棵已解析 AST 做可选类型检查，返回 `checker.Issue` 列表（按位置排序）。"""
    ctx = _Ctx(program)
    ctx.check_program(program)
    ctx.issues.sort(key=lambda i: (i.line, i.col, i.code))
    return ctx.issues
