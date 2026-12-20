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


#: `$1` 或 `${1}`（PCRE / .NET / JS / Rust `regex` 的写法）。
_美元组 = _py_re.compile(r"\$(\d+)|\$\{(\d+)\}")


def _换组引用(替: str) -> str:
    """把 `$1` / `${1}` 换成 Python `re` 认的 `\1`。

    🔴 **M277 / 磐石 IDE 的 O-15**：以前只认 `\1`，`$1` 会**原样印在结果里**
    （IDE 的 Markdown 渲染器满屏都是 `$1`，**而且不报错**）。

    **为什么要认 `$1`**：PCRE / .NET / JS / Rust `regex` / Java 全是 `$1`，
    按直觉写必然错；而 `\1` 在基石字符串里还要**再转义一层**（写成 `\\1`），
    更难写对。只写文档不改行为，等于让每个用户踩一遍。

    ⚠️ **`\1` 仍然可用**（存量代码不能废）。两种都认，**`\1` 由 Python 自己处理**，
    这里只动 `$` 那种。

    **字面 `$` 怎么写**（PCRE 的规矩，两种都支持）：
    - 一个反斜杠加 `$`（基石字符串里要写成两个反斜杠加 `$`）
    - `$$`

    实现上先把这两种「要当字面 `$` 的」换成占位符，免得「反斜杠+$1」被当成组引用。
    """
    if "$" not in 替:
        return 替
    # 占位符用 \x00 / \x01 —— 用户几乎不可能在替换串里写控制字符
    保 = 替.replace("\\$", "\x00").replace("$$", "\x01")
    保 = _美元组.sub(lambda m: "\\" + (m.group(1) or m.group(2)), 保)
    return 保.replace("\x00", "$").replace("\x01", "$")


def 替换(模式, 替换为, 文本) -> str:
    """把文本中所有符合模式的部分替换成新内容。

    **组引用两种写法都认**：`$1` / `${1}`（PCRE 风格）和 `\1`（Python 风格）：

    ```
    正则.替换("(\\d+)-(\\d+)", "$2 年 $1 月", "2026-12")   → "12 年 2026 月"
    正则.替换("(\\d+)-(\\d+)", "\\2 年 \\1 月", "2026-12")   → 同上
    ```

    ⚠️ **要字面 `$`**：在 `$` 前面加一个反斜杠，或者写 `$$`
    （不然 `$1` 会被当成组引用）。
    """
    return _compile(模式).sub(_换组引用(str(替换为)), 文本)


def 拆分(模式, 文本) -> list:
    """按模式把文本拆分成列表。"""
    return _compile(模式).split(文本)


def 分组(模式, 文本) -> list:
    """搜索并返回所有**捕获组**（不含第 0 组完整匹配；要完整匹配请用 `查找` 的返回值）。找不到返回空列表。"""
    m = _compile(模式).search(文本)
    return list(m.groups()) if m else []
