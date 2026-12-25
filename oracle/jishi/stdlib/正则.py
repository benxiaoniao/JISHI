# -*- coding: utf-8 -*-
"""基石标准库：正则。薄封装 Python 的 re，中文友好 API。"""

from __future__ import annotations

import re as _py_re

from ..errors import RunValueError

__all__ = ["匹配", "搜索", "查找全部", "替换", "拆分", "分组"]


def _compile(模式):
    try:
        return _py_re.compile(模式)
    except _py_re.error as e:
        msg = str(e)
        # M321：内联标志相关的错，与 Rust 自有引擎的文案**逐字一致**
        # （两个宿主都写 `(?i)` / `(?m)`，报错不应该一个中文一个英文）。
        if "global flags not at the start" in msg:
            raise RunValueError(
                "正则表达式写错了：全局标志（如 (?i)）只能写在表达式最开头；"
                "只想作用一小段请写 (?i:...)")
        if "missing -, : or )" in msg:
            raise RunValueError("正则表达式写错了：标志组写错了：`(?i)` 或 `(?i:...)`")
        if "missing ), unterminated subpattern" in msg:
            raise RunValueError("正则表达式写错了：括号没有配对")
        m = _py_re.match(r"unknown extension \?(\w)", msg)
        if m:
            raise RunValueError(
                f"正则表达式写错了：不支持的标志或分组「{m.group(1)}」"
                "（只支持标志 i、m；分组支持 `(?:`、`(?=`、`(?!`、`(?P<名>`）")
        raise RunValueError(f"正则表达式写错了：{e}")


def 匹配(模式, 文本) -> bool:
    """从头匹配：文本开头是否符合模式，返回布尔。"""
    return _compile(模式).match(文本) is not None


def 搜索(模式, 文本) -> str:
    """在文本中搜索第一个符合模式的内容，返回匹配文本（找不到返回空文本）。"""
    m = _compile(模式).search(文本)
    return m.group(0) if m else ""


def 查找全部(模式, 文本) -> list:
    """找出文本中所有符合模式的内容，返回匹配文本列表。

    - 模式里没有分组 → 每项是「整个匹配」；
    - 一个分组 → 每项是那个分组的内容；
    - 两个以上分组 → 每项是「各分组的列表」。

    注：`re.findall` 在多分组时给的是**元组**，而基石没有元组类型
    （用户看到 `('a', '1')` 也没法自己构造出来）——统一转成列表，
    与 Node / Rust 宿主一致（M33）。
    """
    return [list(m) if isinstance(m, tuple) else m
            for m in _compile(模式).findall(文本)]


def _全数字(s: str) -> bool:
    return bool(s) and all("0" <= c <= "9" for c in s)


def _展开替换(模板: str, m, 组数: int) -> str:
    """M344（O-15）：把替换模板展开成文本 —— **与 Rust `regex.rs::expand` 逐条镜像**。

    认的写法（两宿主完全一样）：
    - 组引用：`$1` / `${1}`（PCRE / JS / Rust `regex` 风格）与 `\\1` / `\\g<1>`；
    - 字面量：`\\$` 与 `$$` 都是 `$`；`\\n` `\\t` `\\r` `\\\\` 照旧；
    - 不存在的分组报同一句中文错（`E2005`）；`\\g<名>` 不支持（只认数字）。
    """
    t = 模板
    n = len(t)
    out: list[str] = []
    i = 0

    def 组(k: int) -> str:
        s = m.group(k)
        return "" if s is None else s

    while i < n:
        c = t[i]
        if c == "$":
            if i + 1 < n and t[i + 1] == "$":
                out.append("$")
                i += 2
                continue
            if i + 1 < n and t[i + 1] == "{":
                j = i + 2
                while j < n and "0" <= t[j] <= "9":
                    j += 1
                if j > i + 2 and j < n and t[j] == "}":
                    num = t[i + 2:j]
                    k = int(num)
                    if k >= 组数:
                        raise RunValueError(f"替换模板引用了不存在的分组 `${{{num}}}`")
                    out.append(组(k))
                    i = j + 1
                    continue
                out.append("$")
                i += 1
                continue
            if i + 1 < n and "0" <= t[i + 1] <= "9":
                j = i + 1
                while j < n and "0" <= t[j] <= "9":
                    j += 1
                num = t[i + 1:j]
                k = int(num)
                if k >= 组数:
                    raise RunValueError(f"替换模板引用了不存在的分组 `${num}`")
                out.append(组(k))
                i = j
                continue
            out.append("$")
            i += 1
            continue
        if c != "\\":
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            raise RunValueError("替换模板不该以反斜杠结尾")
        e = t[i]
        i += 1
        if "0" <= e <= "9":
            k = int(e)
            if k >= 组数:
                raise RunValueError(f"替换模板引用了不存在的分组 `\\{k}`")
            out.append(组(k))
            continue
        if e == "g":
            if i >= n or t[i] != "<":
                raise RunValueError("替换模板里 `\\g` 后面要跟 `<组号>`")
            i += 1
            j = i
            while j < n and t[j] != ">":
                j += 1
            if j >= n:
                raise RunValueError("替换模板里的 `\\g<` 没有收尾的 `>`")
            num = t[i:j]
            i = j + 1
            s = num.strip()
            if _全数字(s) and int(s) < 组数:
                out.append(组(int(s)))
            else:
                raise RunValueError(
                    f"替换模板里的 `\\g<{num}>` 不是有效的分组号（本宿主不支持按名字引用分组）")
            continue
        if e == "n":
            out.append("\n")
            continue
        if e == "t":
            out.append("\t")
            continue
        if e == "r":
            out.append("\r")
            continue
        if e == "\\":
            out.append("\\")
            continue
        if e == "$":
            out.append("$")
            continue
        raise RunValueError(
            f"替换模板里的 `\\{e}` 不是有效的转义（想输反斜杠就写 `\\\\`）")
    return "".join(out)


def 替换(模式, 替换为, 文本) -> str:
    """把文本中所有符合模式的部分替换成新内容（模板认 `$1`/`${1}`/`\\1`/`\\g<1>`；字面 `$` 写 `$$` 或 `\\$`）。

    **组引用两种写法都认**：`$1` / `${1}`（PCRE 风格）和 `\\1` / `\\g<1>`：

    ```
    正则.替换("(\\d+)-(\\d+)", "$2 年 $1 月", "2026-12")   → "12 年 2026 月"
    正则.替换("(\\d+)-(\\d+)", "\\2 年 \\1 月", "2026-12")   → 同上
    ```

    ⚠️ **要字面 `$`**：写 `$$` 或 `\\$`（不然 `$1` 会被当成组引用）。
    **引用了不存在的分组**两宿主都报 `E2005` 同一句中文（M344 起不再漏英文 `PatternError`）。
    """
    rx = _compile(模式)
    模板 = str(替换为)
    组数 = rx.groups + 1
    out: list[str] = []
    last = 0
    for m in rx.finditer(文本):
        out.append(文本[last:m.start()])
        out.append(_展开替换(模板, m, 组数))
        last = m.end()
    out.append(文本[last:])
    return "".join(out)


def 拆分(模式, 文本) -> list:
    """按模式把文本拆分成列表。"""
    return _compile(模式).split(文本)


def 分组(模式, 文本) -> list:
    """搜索并返回所有**捕获组**（不含第 0 组完整匹配；要完整匹配请用 `查找` 的返回值）。找不到返回空列表。"""
    m = _compile(模式).search(文本)
    return list(m.groups()) if m else []
