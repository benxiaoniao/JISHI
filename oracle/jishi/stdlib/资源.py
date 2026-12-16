# -*- coding: utf-8 -*-
"""基石标准库：资源（M306）—— 读文本 / 读字节。

与 `文件.读文本/读字节` 的分工：`资源` 的路径是**资源标识**（页面 / 小游戏里走
宿主资源后端，M309 起还有资源根 / 分包前缀），命令行宿主直接读当前目录下的
文件。两个函数的参数 / 返回值 / 报错文案与 `文件` 同名函数逐字一致。
"""

from __future__ import annotations

from ..errors import RunFileError, RunTypeError
from ..runtime import JishiBytes, type_name

__all__ = ["读文本", "读字节"]


def _要文本(v, 键: str) -> str:
    if not isinstance(v, str):
        raise RunTypeError(f"「资源.读文本」的「{键}」要文本，给的是{type_name(v)}")
    return v


def 读文本(路径) -> str:
    """读一个文本资源（UTF-8）。命令行宿主读文件；页面 / 小游戏走宿主资源后端。"""
    p = _要文本(路径, "路径")
    import os
    if not os.path.isfile(p):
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
    if not isinstance(路径, str):
        raise RunTypeError(f"「资源.读字节」的「路径」要文本，给的是{type_name(路径)}")
    p = 路径
    import os
    if not os.path.isfile(p):
        raise RunFileError(f"找不到文件「{p}」，没法读取")
    try:
        with open(p, "rb") as f:
            return JishiBytes(f.read())
    except OSError as e:
        raise RunFileError(f"读文件「{p}」失败：{e}")
