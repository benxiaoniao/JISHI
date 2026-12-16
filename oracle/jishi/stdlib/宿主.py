# -*- coding: utf-8 -*-
"""基石标准库：宿主（M306）—— 宿主后端契约 + 平台能力表。

这是 `docs/宿主契约.md` 的 Python 侧实现（Rust 侧在 `rust/src/stdlib/host.rs`，
wasm 里还有 `wasm/jishi-wasm.js` 的宿主对象注入）。

`宿主.接入(配置)` 收一个字典：

- `平台`：`"命令行"` / `"页面"` / `"小游戏"`（`环境()` 随之改变）；
- `能力`：能力覆写表（`触摸` / `键盘` / `鼠标` / `音频` / `存储` / `屏幕` / `像素比` …）；
- `图形` / `声音` / `存档` / `资源`：后端函数表（字典），或 `"宿主"` / `真` / `假`
  （`真` / `"宿主"` = 用 JS 宿主对象注入的后端；只在 wasm 上生效）。

⚠️ **命令行宿主上 `图形` / `声音` / `存档` 仍然是平台错** —— 宿主专有能力不为
CLI 伪造实现；`平台` / `能力()` / `资源.读文本/读字节` 三个宿主口径一致。
"""

from __future__ import annotations

from ..errors import RunTypeError, RunValueError
from ..runtime import type_name, jishi_repr

__all__ = ["接入", "能力"]

_平台们 = ("命令行", "页面", "小游戏")
_类们 = ("图形", "声音", "存档", "资源")


def _初始():
    return {"平台": None, "能力": [], "图形": None, "声音": None, "存档": None, "资源": None}


_状态 = _初始()


def _重置() -> None:
    """每跑一段程序重置（`runtime.new_builtins()` 调）。"""
    _状态.clear()
    _状态.update(_初始())


def _当前平台():
    """脚本用 `宿主.接入` 声明过的平台（没声明给 `None`）。"""
    return _状态["平台"]


def _显示(值) -> str:
    return jishi_repr(值, top=True)


def _要文本(v, 键: str) -> str:
    if not isinstance(v, str):
        raise RunTypeError(f"「宿主.接入」的「{键}」要文本，给的是{type_name(v)}")
    return v


def 接入(配置) -> bool:
    """`宿主.接入(配置)`：声明平台 / 能力 / 四个后端（详见模块说明与 `docs/宿主契约.md`）。"""
    if not isinstance(配置, dict):
        raise RunTypeError(f"「宿主.接入」的「配置」要字典，给的是{type_name(配置)}")
    for 键, 值 in 配置.items():
        k = _显示(键)
        if k == "平台":
            p = _要文本(值, "平台")
            if p not in _平台们:
                raise RunValueError(
                    f"「宿主.接入」的「平台」认不出「{p}」，只有：命令行 / 页面 / 小游戏")
            _状态["平台"] = p
        elif k == "能力":
            if not isinstance(值, dict):
                raise RunTypeError(f"「宿主.接入」的「能力」要字典，给的是{type_name(值)}")
            for ck, cv in 值.items():
                名 = _要文本(ck, "能力键")
                if not (isinstance(cv, bool) or isinstance(cv, str)
                        or isinstance(cv, (int, float))):
                    raise RunTypeError(
                        f"「宿主.接入」的「能力.{名}」要布尔 / 文本 / 数字，给的是{type_name(cv)}")
                _状态["能力"] = [x for x in _状态["能力"] if x[0] != 名] + [(名, cv)]
        elif k in _类们:
            if isinstance(值, dict):
                for mk, mv in 值.items():
                    if not callable(mv):
                        raise RunTypeError(
                            f"「宿主.接入」的「{k}.{_显示(mk)}」要函数，给的是{type_name(mv)}")
                _状态[k] = 值
            elif 值 is True:
                _状态[k] = "宿主"
            elif 值 is False or 值 is None:
                _状态[k] = None
            elif isinstance(值, str):
                if 值 == "宿主":
                    _状态[k] = "宿主"
                else:
                    raise RunValueError(
                        f"「宿主.接入」的「{k}」认不出后端名「{值}」（只有：\"宿主\"，或者给后端函数表）")
            else:
                raise RunTypeError(
                    f"「宿主.接入」的「{k}」要后端函数表（字典），或者 \"宿主\" / 真 / 假，"
                    f"给的是{type_name(值)}")
        else:
            raise RunValueError(
                f"「宿主.接入」的配置里没有「{k}」这一项")
    return True


def _默认能力(平台: str):
    if 平台 == "小游戏":
        return [("触摸", True), ("键盘", False), ("鼠标", False), ("音频", True),
                ("存储", True), ("屏幕", "横屏"), ("像素比", 2)]
    if 平台 == "页面":
        return [("触摸", False), ("键盘", True), ("鼠标", True), ("音频", True),
                ("存储", True), ("屏幕", "窗口"), ("像素比", 1)]
    return [("触摸", False), ("键盘", True), ("鼠标", False), ("音频", False),
            ("存储", False), ("屏幕", "无"), ("像素比", 1)]


def 能力() -> dict:
    """`宿主.能力()` → 能力表（固定键序：平台 / 触摸 / 键盘 / 鼠标 / 音频 / 存储 / 屏幕 / 像素比，
    之后是 `宿主.接入` 里 `能力` 给的新键，按给的顺序）。"""
    平台 = _状态["平台"] or "命令行"
    表 = [("平台", 平台)]
    表.extend(_默认能力(平台))
    for 名, 值 in _状态["能力"]:
        if 名 == "平台":
            continue
        hit = False
        for i, (ek, _) in enumerate(表):
            if ek == 名:
                表[i] = (名, 值)
                hit = True
                break
        if not hit:
            表.append((名, 值))
    return {k: v for k, v in 表}
