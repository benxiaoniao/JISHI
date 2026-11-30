# -*- coding: utf-8 -*-
"""`jishi doc` —— 从 `.jsh` 源码生成 API 文档（M245 / F）。

📌 **为什么不另造一套事实**：doc 的原料和语言卡**是同一份** ——
「函数体第一条字符串就是它的文档」（约定见 `stdlib-jishi/统计.jsh` 头），
`ai.py::_基石文档` 早就在用。这里只是把它**完整**（多行，不只首行）印出来，
再补上类与方法。

🔴 **单一来源**（J2）：「改代码 → 卡/补全/文档同时变」靠的就是这条 ——
谁都不许自己维护一份「函数清单」，全从 AST 抽。

⚠️ 导出规则跟 `jishilib._export_names` 一致：`_` 开头的**不导出**
（那是内部依赖，比如 `导入 数学 为 _数学` 的 `_数学`）。
"""

from __future__ import annotations

from typing import Any, Optional

from . import ast_nodes as A


def _文档全文(node: Any) -> str:
    """函数的完整文档（多行）。`ai.py::_基石文档` 只取首行，文档要全文。"""
    if node.body:
        第一 = node.body[0]
        if isinstance(第一, A.ExprStmt) and isinstance(第一.expr, A.Str):
            return 第一.expr.value.strip()
    return ""


def _签名(node: Any, 名: str) -> str:
    # 🔴 **J2 / 单一来源**：默认值的写法**复用** `ai.py::_基石默认文本`
    # （语言卡那份）。自己再写一遍就会漂 —— 第一版写的是 `说明=""`，
    # 而卡里是 `说明=``` `，判据当场就抓到两边不一样。
    from .ai import _基石默认文本

    参数们 = []
    for i, p in enumerate(node.params):
        默认 = node.defaults[i] if i < len(node.defaults) else None
        参数们.append(p if 默认 is None else f"{p}={_基石默认文本(默认)}")
    return f"{名}({', '.join(参数们)})"


def _是导出(名: str) -> bool:
    return bool(名) and not 名.startswith("_")


def 抽取(program: A.Program) -> dict:
    """把 AST 抽成 `{类们, 函数们, 常量们}`（只含导出的）。"""
    类们: list[dict] = []
    函数们: list[dict] = []
    常量们: list[str] = []

    for st in program.body:
        if isinstance(st, A.FuncDef):
            if not _是导出(st.name):
                continue
            函数们.append({
                "name": st.name,
                "sig": _签名(st, st.name),
                "doc": _文档全文(st),
                "line": getattr(st, "line", 0),
            })
        elif isinstance(st, A.ClassDef):
            if not _是导出(st.name):
                continue
            方法们 = []
            for m in st.body:
                if isinstance(m, A.FuncDef) and _是导出(m.name):
                    方法们.append({
                        "name": m.name,
                        "sig": _签名(m, m.name),
                        "doc": _文档全文(m),
                        "line": getattr(m, "line", 0),
                    })
            类们.append({
                "name": st.name,
                "base": st.base,
                "doc": _文档全文(st) if st.body and isinstance(st.body[0], A.ExprStmt) else "",
                "methods": 方法们,
                "line": getattr(st, "line", 0),
            })
        elif isinstance(st, A.Assign) and isinstance(st.target, A.Name):
            if _是导出(st.target.id):
                常量们.append(st.target.id)

    return {"classes": 类们, "functions": 函数们, "constants": sorted(常量们)}


def 渲染_markdown(信息: dict, 标题: str, 源码头注释: str = "") -> str:
    """Markdown 版：`# 模块名` → 类 → 函数 → 常量。

    📌 函数段落用 `### 名字` + 代码围栏放签名 + 文档原文 —— 这样在 GitHub /
    VS Code 预览里都能直接读，也能被爬成索引。
    """
    行: list[str] = [f"# {标题}", ""]
    if 源码头注释.strip():
        行 += [源码头注释.strip(), ""]

    if 信息["classes"]:
        行 += ["## 类", ""]
        for c in 信息["classes"]:
            基 = f"（继承 `{c['base']}`）" if c.get("base") else ""
            行 += [f"### `{c['name']}`{基}", ""]
            if c["doc"]:
                行 += [c["doc"], ""]
            for m in c["methods"]:
                行 += [f"#### `{m['sig']}`", ""]
                if m["doc"]:
                    行 += [m["doc"], ""]

    if 信息["functions"]:
        行 += ["## 函数", ""]
        for f in 信息["functions"]:
            行 += [f"### `{f['name']}`", "", "```jishi", f["sig"], "```", ""]
            if f["doc"]:
                行 += [f["doc"], ""]

    if 信息["constants"]:
        行 += ["## 常量", ""]
        行 += [f"- `{c}`" for c in 信息["constants"]]
        行 += [""]

    if not (信息["classes"] or 信息["functions"] or 信息["constants"]):
        行 += ["（这个文件没有导出的函数、类或常量）", ""]
    return "\n".join(行).rstrip() + "\n"


def _头注释(source: str) -> str:
    """文件开头连续的 `#` 注释块（模块级文档）。遇到第一个非注释/非空行就停。"""
    出: list[str] = []
    for 行 in source.split("\n"):
        s = 行.strip()
        if s.startswith("#"):
            出.append(s.lstrip("#").strip())
        elif s == "" and 出:
            continue          # 注释块中间的空行：跳过后继续看
        else:
            break
    while 出 and not 出[-1]:
        出.pop()
    return "\n".join(出)


def 生成(source: str, filename: str, 格式: str = "md") -> str:
    """主入口：源码 → 文档文本（`md` 或 `json`）。"""
    import json

    from .parser import parse_source

    program = parse_source(source, filename)
    信息 = 抽取(program)
    if 格式 == "json":
        return json.dumps({"file": filename, **信息}, ensure_ascii=False, indent=2) + "\n"
    模块名 = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if 模块名.endswith(".jsh"):
        模块名 = 模块名[:-4]
    return 渲染_markdown(信息, 模块名, _头注释(source))
