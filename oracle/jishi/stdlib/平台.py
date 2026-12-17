# -*- coding: utf-8 -*-
"""基石标准库：平台（M310）—— 平台能力桥 / 平台事件绑定 / 共享画布贴图。

宿主（小游戏适配层）通过 `JishiWasm.load(…, {host: {平台: {名称, 能力, 调用, 取共享画布}}})`
提供平台桥。命令行 / 桌面没有平台桥：`平台.有` 给假、`平台.能力()` 给空字典、
`平台.调用` 给假、`平台.贴共享` 给假（业务可分支，不崩）。
"""

from __future__ import annotations

from ..errors import RunTypeError, RunValueError
from ..runtime import type_name

__all__ = ["有", "能力", "调用", "绑定", "贴共享"]

_绑定表: dict = {}


def _重置() -> None:
    _绑定表.clear()


def _要能力(v, 谁: str) -> str:
    if not isinstance(v, str):
        raise RunTypeError(f"「{谁}」的「能力」要文本，给的是{type_name(v)}")
    if v.strip() == "":
        raise RunValueError(f"「{谁}」的「能力」不能是空文本")
    return v


def _数(v, 谁: str, 参: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RunTypeError(f"「{谁}」的「{参}」要数字，给的是{type_name(v)}")
    return float(v)


def _数文(x: float) -> str:
    return f"{x:g}"


def 有(能力) -> bool:
    """M310：这个平台有没有 `能力`（没有平台桥 / 能力缺失给假）。"""
    _要能力(能力, "平台.有")
    return False


def 能力() -> dict:
    """M310：宿主报的平台能力表（没有平台桥给 `{}`）。"""
    return {}


def 调用(能力, 参数=None):
    """M310：调一个平台能力（`平台.调用("分享", {"标题": …})`）；没有平台桥给假。
    异步能力（Promise）的结果在帧边界以 `平台.绑定("调用完成", 回调)` 派发。"""
    _要能力(能力, "平台.调用")
    if 参数 is not None and not isinstance(参数, dict):
        raise RunTypeError(f"「平台.调用」的「参数」要字典或空，给的是{type_name(参数)}")
    return False


def 绑定(事件, 回调) -> bool:
    """M310：登记平台事件回调（`回调(数据)`）；`回调` 给 `空` 取消登记。"""
    if not isinstance(事件, str):
        raise RunTypeError(f"「平台.绑定」的「事件」要文本，给的是{type_name(事件)}")
    if 事件.strip() == "":
        raise RunValueError("「平台.绑定」的「事件」不能是空文本")
    if 回调 is None:
        _绑定表.pop(事件, None)
        return True
    if not callable(回调):
        raise RunTypeError(f"「平台.绑定」的「回调」要函数或空，给的是{type_name(回调)}")
    _绑定表[事件] = 回调
    return True


def 贴共享(x, y, 宽, 高) -> bool:
    """M310：把开放数据域的共享画布贴到引擎画布（矩形 x, y, 宽, 高）；没有平台桥给假。"""
    x = _数(x, "平台.贴共享", "x")
    y = _数(y, "平台.贴共享", "y")
    w = _数(宽, "平台.贴共享", "宽")
    h = _数(高, "平台.贴共享", "高")
    if not (w > 0) or not (h > 0):
        raise RunValueError(
            f"「平台.贴共享」的宽和高要大于 0，现在是 {_数文(w)} × {_数文(h)}")
    return False
