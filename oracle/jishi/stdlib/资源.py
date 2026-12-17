# -*- coding: utf-8 -*-
"""基石标准库：资源（M306 读文本/读字节；M309 资源根 / 分包 / 解析）。

与 `文件.读文本/读字节` 的分工：`资源` 的路径是**资源标识**（页面 / 小游戏里走
宿主资源后端；M309 起支持资源根 / 分包前缀），命令行宿主直接读当前目录下的
文件。两个读函数的参数 / 返回值 / 报错文案与 `文件` 同名函数逐字一致。

## M309：路径解析

- `资源.设根(前缀)`：所有相对路径前面拼这个前缀（空文本 = 不设）。
- `资源.设分包(名, 前缀)`：路径以 `名/` 开头（或就是 `名`）的，前面拼 `前缀/`；
  `前缀` 给空文本 / `空` = 删掉这个分包。最长名优先。
- `资源.解析(路径)`：把路径按上面的规则解析成最终路径（不查文件是否存在）。
- 反斜杠与 `/` 等价；`.` 段忽略；含跳出根的 `..` 报值错误；**大小写按原样（区分）**。
"""

from __future__ import annotations

import os

from ..errors import RunFileError, RunTypeError, RunValueError
from ..runtime import JishiBytes, type_name

__all__ = ["读文本", "读字节", "设根", "设分包", "解析"]

_状态 = {"根": "", "分包": []}


def _重置() -> None:
    """每跑一段程序重置（`runtime.new_builtins()` 调）。"""
    _状态["根"] = ""
    _状态["分包"] = []


def _要文本(v, 谁: str, 键: str) -> str:
    if not isinstance(v, str):
        raise RunTypeError(f"「{谁}」的「{键}」要文本，给的是{type_name(v)}")
    return v


def _规范路径(原: str, 谁: str, 键: str) -> str:
    if 原 == "":
        raise RunValueError(f"「{谁}」的「{键}」不能是空文本")
    s = 原.replace("\\", "/")
    绝对 = s.startswith("/") or (len(s) >= 2 and s[1] == ":" and s[0].isascii() and s[0].isalpha())
    段: list[str] = []
    for p in s.split("/"):
        if p == "" or p == ".":
            continue
        if p == "..":
            只能弹盘符 = len(段) == 1 and len(s) >= 2 and s[1] == ":"
            if not 段 or 只能弹盘符:
                raise RunValueError(f"「{谁}」的「{键}」不能含跳出根目录的「..」：{原}")
            段.pop()
        else:
            段.append(p)
    if not 段:
        raise RunValueError(f"「{谁}」的「{键}」里没有文件名：{原}")
    if 绝对:
        if s.startswith("/"):
            return "/" + "/".join(段)
        return "/".join(段)
    return "/".join(段)


def _规范前缀串(原: str, 谁: str, 键: str) -> str:
    t = 原.strip()
    if t == "":
        return ""
    n = _规范路径(t, 谁, 键)
    return n.rstrip("/")


def _拼前缀(前: str, 后: str) -> str:
    if not 前:
        return 后
    if 前.endswith("/"):
        return 前 + 后
    return 前 + "/" + 后


def _解析(路径: str, 谁: str) -> str:
    规 = _规范路径(路径, 谁, "路径")
    绝对 = 规.startswith("/") or (len(规) >= 2 and 规[1] == ":" and 规[0].isascii() and 规[0].isalpha())
    if 绝对:
        return 规
    出 = 规
    候选 = []
    for 名, 前 in _状态["分包"]:
        if 出 == 名 or (len(出) > len(名) and 出.startswith(名) and 出[len(名)] == "/"):
            候选.append((len(名), 名, 前))
    候选.sort(key=lambda x: -x[0])
    if 候选 and 候选[0][2]:
        出 = _拼前缀(候选[0][2], 出)
    if _状态["根"]:
        出 = _拼前缀(_状态["根"], 出)
    return 出


def 设根(前缀) -> bool:
    """M309：设资源根（相对路径前拼它；空文本 = 不设）。"""
    前 = _要文本(前缀, "资源.设根", "前缀")
    规 = _规范前缀串(前, "资源.设根", "前缀")
    _状态["根"] = 规
    return True


def 设分包(名, 前缀) -> bool:
    """M309：给分包登记前缀（路径以 `名/` 开头的前拼 `前缀/`；前缀空/空 = 删掉）。"""
    名原 = _要文本(名, "资源.设分包", "名")
    名 = 名原.strip()
    if not 名:
        raise RunValueError("「资源.设分包」的分包名不能是空文本")
    if "/" in 名 or "\\" in 名:
        raise RunValueError(f"「资源.设分包」的分包名不能带路径分隔符：{名}")
    if 前缀 is None:
        前 = ""
    elif isinstance(前缀, str):
        前 = 前缀
    else:
        raise RunTypeError(f"「资源.设分包」的「前缀」要文本或空，给的是{type_name(前缀)}")
    规 = _规范前缀串(前, "资源.设分包", "前缀")
    _状态["分包"] = [(n, p) for (n, p) in _状态["分包"] if n != 名]
    if 前.strip() != "":
        _状态["分包"].append((名, 规))
    return True


def 解析(路径) -> str:
    """M309：把资源路径解析成最终路径（分包前缀 → 资源根；不查文件是否存在）。"""
    路 = _要文本(路径, "资源.解析", "路径")
    return _解析(路, "资源.解析")


def _存在且大小写一致(p: str) -> bool:
    """文件存在且每一级路径大小写与磁盘一致（Windows 默认不区分大小写，小游戏包 / Unix 区分 ——
    这里统一成「按原样、区分大小写」）。"""
    if not os.path.isfile(p):
        return False
    原 = p.replace("\\", "/")
    # 拆成盘符 / 绝对根起逐级核对
    import os as _os
    if len(原) >= 2 and 原[1] == ":" and 原[0].isalpha():
        前缀 = 原[:2] + "/"
        其余 = 原[3:].split("/") if len(原) > 3 else []
        当前 = 前缀
    elif 原.startswith("/"):
        前缀 = "/"
        其余 = [x for x in 原.split("/") if x]
        当前 = "/"
    else:
        其余 = [x for x in 原.split("/") if x]
        当前 = "."
    for 段 in 其余:
        try:
            项们 = _os.listdir(当前)
        except OSError:
            return False
        if 段 not in 项们:
            return False
        当前 = _os.path.join(当前, 段)
    return True


def 读文本(路径) -> str:
    """读一个文本资源（UTF-8）。命令行宿主读文件；页面 / 小游戏走宿主资源后端。"""
    p = _要文本(路径, "资源.读文本", "路径")
    p = _解析(p, "资源.读文本")
    if not _存在且大小写一致(p):
        raise RunFileError(f"找不到文件「{p}」，没法读取")
    try:
        with open(p, encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError:
        raise RunFileError(f"文件「{p}」不是 UTF-8 编码，没法按文本读取")
    except OSError as e:
        raise RunFileError(f"读文件「{p}」失败：{e}")


def 读字节(路径):
    """读一个字节资源（不做编码转换）。返回 `字节`。"""
    p = _要文本(路径, "资源.读字节", "路径")
    p = _解析(p, "资源.读字节")
    if not _存在且大小写一致(p):
        raise RunFileError(f"找不到文件「{p}」，没法读取")
    try:
        with open(p, "rb") as f:
            return JishiBytes(f.read())
    except OSError as e:
        raise RunFileError(f"读文件「{p}」失败：{e}")
