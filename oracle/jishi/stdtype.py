# -*- coding: utf-8 -*-
"""标准库**类型签名**（M369）：从与 `stdlib_sigs` 相同的源码抽取参数/返回标注。

## 为什么单独一份

`stdlib_sigs.json` 只存「参数名 + 默认值 + 文档首行」——语言卡与命名参数映射
只需要那些。`--类型检查` 还需要「这个参数要什么类型、返回什么类型」，而这些事实
**已经在标准库源码的 Python 类型标注里**（`oracle/jishi/stdlib/*.py` 有 527 个
函数带标注），不该在检查器里手抄一份（手抄必漂）。

所以事实源仍然是同一批文件：`tools/gen_signature_cache.py` 把它写进
`stdlib_sigs.json` 的顶层 `"types"`，`tools/gen_stdlib_sigs.py` 把它生成进
`rust/src/stdlib_sigs.rs` 的 `类型签名` 表 —— 两个宿主读同一份来源、同一套映射。

## 口径（宁可漏报，不可误报）

- 只映射**基石类型标注里认识的**名字：`int→整数` / `float→小数` / `str→文本` /
  `list→列表` / `dict→字典` / `set→集合` / `bool→布尔` / `None→空` /
  `object/Any→任意`。
- 认不出的类型（`_Table` / `JishiImage` / `bytes` / 自定义句柄……）一律留空
  （`None`），检查器跳过 —— 不猜。
- `X | None` / `Optional[X]` / 默认值是 `None` ⇒ 标 `可空`（允许传 `空`）。
- 导出函数集合与 `stdlib_sigs` 一致：`.py` 用 `_收集函数` 同款规则（含钻进
  `__基石新建__`）；`.jsh` 用 `jishilib._export_names`。`stdlib-jishi` 里已搬过去
  的模块（参数/容器/统计/迭代）若 `.jsh` 没写标注，仍沿用同名 `.py` 契约里的
  标注（同一函数、同一公开契约）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Optional

#: Python 标注名 → 基石类型名（与 `runtime._TYPE_PREDICATES` 的键一致）
PY_TYPE_MAP: dict[str, str] = {
    "int": "整数",
    "float": "小数",
    "str": "文本",
    "list": "列表",
    "dict": "字典",
    "set": "集合",
    "bool": "布尔",
    "None": "空",
    "object": "任意",
    "Any": "任意",
}

#: 基石里认识的简单类型名（`runtime._TYPE_PREDICATES` 同一张表；`任意`/`值` 归一成 `任意`）
JISHI_TYPES: frozenset[str] = frozenset({
    "整数", "小数", "文本", "列表", "字典", "集合", "布尔", "空", "函数", "任意", "值",
})


def normalize_jishi_type(name: Optional[str]) -> Optional[str]:
    """基石标注名归一：认识返回规范名（`值`→`任意`），不认识返回 `None`。"""
    if not name:
        return None
    if name in ("任意", "值"):
        return "任意"
    if name in JISHI_TYPES:
        return name
    return None


def _map_py_annotation(node: Any) -> tuple[Optional[str], bool]:
    """Python 类型标注 AST → (基石类型名或 None, 是否可空)。"""
    if node is None:
        return (None, False)
    # 字符串字面量标注：`'str | None'` 这种，按 Python 表达式再解析一次
    if isinstance(node, ast.Constant):
        if node.value is None:
            return ("空", False)
        if isinstance(node.value, str):
            try:
                inner = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return (None, False)
            return _map_py_annotation(inner)
        return (None, False)
    if isinstance(node, ast.Name):
        if node.id == "None":
            return ("空", False)
        mapped = PY_TYPE_MAP.get(node.id)
        return (mapped, False)
    if isinstance(node, ast.Attribute):
        mapped = PY_TYPE_MAP.get(node.attr)
        return (mapped, False)
    if isinstance(node, ast.Subscript):
        base = node.value
        base_name = base.id if isinstance(base, ast.Name) else (
            base.attr if isinstance(base, ast.Attribute) else "")
        if base_name == "Optional":
            sl = node.slice
            inner = sl.elts[0] if isinstance(sl, ast.Tuple) and sl.elts else sl
            t, _ = _map_py_annotation(inner)
            return (t, True)
        mapped = PY_TYPE_MAP.get(base_name)
        if mapped in ("列表", "字典", "集合"):
            return (mapped, False)
        return (None, False)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        # `str | None`：拆开看是不是「一个类型 + None」
        parts: list[Any] = []
        def flatten(n: Any) -> None:
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                flatten(n.left)
                flatten(n.right)
            else:
                parts.append(n)
        flatten(node)
        has_none = False
        others: list[str] = []
        for p in parts:
            t, nl = _map_py_annotation(p)
            if t == "空":
                has_none = True
            elif t is not None:
                others.append(t)
        if len(set(others)) == 1 and (has_none or not others):
            return (others[0], has_none)
        if not others and has_none:
            return ("空", False)
        if len(set(others)) > 1:
            return (None, False)
        return (None, False)
    return (None, False)


def _default_is_none(node: Any) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _py_func_entry(node: ast.FunctionDef) -> dict:
    """一个 Python 标准库函数的类型条目（params 与位置参数顺序对齐）。"""
    a = node.args
    positional = list(a.args)
    names = [x.arg for x in positional]
    # defaults 对齐到 positional 尾部
    defaults: list[Any] = [None] * len(positional)
    if a.defaults:
        start = len(positional) - len(a.defaults)
        for i, d in enumerate(a.defaults):
            defaults[start + i] = d
    params: list[list] = []
    for i, arg in enumerate(positional):
        t, nl = _map_py_annotation(arg.annotation)
        if _default_is_none(defaults[i]):
            nl = True
        params.append([arg.arg, t, nl])
    ret, ret_nl = _map_py_annotation(node.returns)
    if ret == "空":
        ret = None if ret_nl else "空"
    return {"params": params, "returns": ret}


def _py_collect(nodes: list, out: dict[str, dict]) -> None:
    """与 `ai._收集函数` 同规则：公开函数 + 钻进 `__基石新建__`。"""
    for node in nodes:
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name == "__基石新建__":
            _py_collect(node.body, out)
        elif not node.name.startswith("_"):
            out[node.name] = _py_func_entry(node)


def _jsh_func_entry(node: Any) -> dict:
    params = []
    anns = list(getattr(node, "annotations", []) or [])
    for i, name in enumerate(node.params):
        raw = anns[i] if i < len(anns) else None
        params.append([name, normalize_jishi_type(raw), False])
    ret = normalize_jishi_type(getattr(node, "returns", None))
    return {"params": params, "returns": ret}


def _jsh_collect() -> dict[str, dict[str, dict]]:
    from . import ast_nodes as A
    from . import parser as jparser
    from .jishilib import _export_names, lib_dir

    out: dict[str, dict[str, dict]] = {}
    d = lib_dir()
    if d is None or not Path(d).is_dir():
        return out
    for fn in sorted(Path(d).glob("*.jsh")):
        mod = fn.stem
        try:
            prog = jparser.parse_source(fn.read_text(encoding="utf-8"), fn.name)
        except Exception:                                   # noqa: BLE001
            continue
        defs = {n.name: n for n in prog.body if isinstance(n, A.FuncDef)}
        funcs: dict[str, dict] = {}
        for export, source_name in _export_names(prog):
            node = defs.get(source_name)
            if node is None:
                continue
            funcs[export] = _jsh_func_entry(node)
        if funcs:
            out[mod] = funcs
    return out


def scan() -> dict[str, dict[str, dict]]:
    """现算整张类型表：`{模块: {函数: {"params": [...], "returns": ...}}}`。

    只收「至少有一个参数类型或返回类型被认出」的函数（没有类型的条目查表时
    与「表里没有」同效，省体积）。顺序按模块名、函数名排序（Rust 生成物稳定）。
    """
    from . import ai

    pkg_dir = Path(ai._stdlib_dir())
    py_mods: dict[str, dict[str, dict]] = {}
    for fn in sorted(pkg_dir.glob("*.py")):
        if fn.name.startswith("_"):
            continue
        try:
            tree = ast.parse(fn.read_text(encoding="utf-8"))
        except SyntaxError:                                 # pragma: no cover
            continue
        funcs: dict[str, dict] = {}
        _py_collect(tree.body, funcs)
        if funcs:
            py_mods[fn.stem] = funcs

    # `.jsh` 优先：同名模块以 `.jsh` 导出的函数表为准；`.jsh` 没标注的函数
    # 沿用 `.py` 同名函数的标注（同一公开契约）。
    jsh_mods = _jsh_collect()
    merged: dict[str, dict[str, dict]] = {}
    for mod, funcs in py_mods.items():
        if mod not in jsh_mods:
            merged[mod] = funcs
        else:
            out_funcs: dict[str, dict] = {}
            for name, entry in jsh_mods[mod].items():
                out_funcs[name] = entry
                py_entry = funcs.get(name)
                if py_entry is not None:
                    # 逐参数：`.jsh` 没写类型而 `.py` 有 ⇒ 用 `.py` 的
                    for i, p in enumerate(out_funcs[name]["params"]):
                        if p[1] is None and i < len(py_entry["params"]):
                            py_p = py_entry["params"][i]
                            if py_p[1] is not None:
                                p[1] = py_p[1]
                                p[2] = py_p[2]
                    if out_funcs[name]["returns"] is None:
                        out_funcs[name]["returns"] = py_entry["returns"]
            merged[mod] = out_funcs
    for mod, funcs in jsh_mods.items():
        if mod not in merged:
            merged[mod] = funcs

    # 只留「有可检查类型」的函数，并排序
    result: dict[str, dict[str, dict]] = {}
    for mod in sorted(merged):
        funcs_out: dict[str, dict] = {}
        for name in sorted(merged[mod]):
            entry = merged[mod][name]
            has_type = entry.get("returns") is not None or any(
                p[1] is not None for p in entry.get("params", []))
            if has_type:
                funcs_out[name] = entry
        if funcs_out:
            result[mod] = funcs_out
    return result
