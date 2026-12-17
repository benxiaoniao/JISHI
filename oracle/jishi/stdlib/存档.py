# -*- coding: utf-8 -*-
"""基石标准库：存档（M187 存/读/删/清/槽们/自动存；M309 后端 / 配额 / 导出导入 / 外部写入 / 错误）。

存档是把**值**（数字 / 文本 / 布尔 / 空 / 列表 / 字典）用 JSON 包一层写进
存储（页面 = `localStorage`，小游戏 = 宿主存储，或 `存档.设后端` 注入的函数表），
带**格式版本号**：版本不对 / 解析不出 ⇒ `读` 返回默认值，**不抛错**
（存档坏了不该让游戏起不来）。

## M309：无存储平台（命令行）口径

命令行没有可用的本地存储 —— 不再抛平台错（PC 语言问题 #2/#5）：

| 调用 | 结果 |
|---|---|
| `存档.读(名, 默认)` | 返回 `默认`（不给就是 `空`），**永不抛错** |
| `存档.存(名, 值)` | 返回 `假`，`存档.错误()` 给出原因 |
| `存档.删(名)` / `自动存` | 返回 `假` |
| `存档.清()` | 返回 `0` |
| `存档.槽们()` | 返回 `[]` |
| `存档.配额()` | `{"已用": 0, "上限": 0}`（未知不猜） |
| `存档.导出(名)` | `空` |
| `存档.导入(名, 文本)` | 文本不合格仍报「值错误」；合格但没存储给 `假` |
"""

from __future__ import annotations

import json as _json

from ..errors import RunTypeError, RunValueError
from ..runtime import type_name

__all__ = [
    "存", "读", "删", "清", "槽们", "自动存",
    # M309
    "设后端", "配额", "导出", "导入", "当", "错误",
]

_无存储文案 = ("这个平台没有存档：「存档」要页面 / 窗口 / 小游戏的本地存储"
               "（命令行上没有）。")

_状态 = {"后端": None, "外部回调": None, "错误": ""}


def _重置() -> None:
    """每跑一段程序重置（`runtime.new_builtins()` 调）。"""
    _状态["后端"] = None
    _状态["外部回调"] = None
    _状态["错误"] = ""


def _要文本(v, 谁: str, 键: str) -> str:
    if not isinstance(v, str):
        raise RunTypeError(f"「{谁}」的「{键}」要文本，给的是{type_name(v)}")
    return v


def _记错(msg: str) -> None:
    _状态["错误"] = msg


def _清错() -> None:
    _状态["错误"] = ""


def _查可存(值, 谁: str, 前缀: str) -> None:
    try:
        _json.dumps(值, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise RunTypeError(
            f"{前缀}：值里有这类东西，转不成 JSON（存档只收 数字 / 文本 / 布尔 / 空 / 列表 / 字典）")


def 存(名, 值) -> bool:
    """M309：存一个值（可 JSON 化的）。返回真/假（写失败不抛错；原因看 `存档.错误()`）。"""
    名 = _要文本(名, "存", "名")
    _查可存(值, "存", "存不了")
    _记错(_无存储文案)
    return False


def 读(名, 默认=None):
    """M309：读回来；没存过 / 坏了 / 版本不对 / 无存储平台 ⇒ 返回 `默认`（**永不抛错**）。"""
    _要文本(名, "读", "名")
    return 默认


def 删(名) -> bool:
    """M309：删掉一条存档（无存储返回假）。"""
    _要文本(名, "删", "名")
    _记错(_无存储文案)
    return False


def 清() -> int:
    """M309：清掉**本模块存的全部**存档；无存储返回 0。"""
    _记错(_无存储文案)
    return 0


# ---- M197：槽们 / 自动存 --------------------------------------------------

def 槽们():
    """M197：现在有哪些存档（本模块存的，按名字排序的列表）；无存储返回 `[]`。"""
    return []


def 自动存(值, 间隔毫秒=30000) -> bool:
    """M197：每隔 `间隔毫秒` 把 `值` 写进 `"自动"` 槽；无存储返回 `假`。"""
    if 间隔毫秒 is None:
        间隔毫秒 = 30000
    if isinstance(间隔毫秒, bool) or not isinstance(间隔毫秒, (int, float)):
        raise RunTypeError(f"「自动存」的「间隔毫秒」要数字，给的是{type_name(间隔毫秒)}")
    if 间隔毫秒 < 16:
        raise RunValueError(f"「自动存」的间隔至少 16 毫秒（一帧），现在是 {间隔毫秒}")
    _查可存(值, "自动存", "「自动存」存不了")
    _记错(_无存储文案)
    return False


# ---- M309：配额 / 导出导入 / 外部写入 / 错误 / 后端 -----------------------

def 配额() -> dict:
    """M309：`{"已用": 字节, "上限": 字节}`（未知 / 无存储给 0，不猜）。"""
    return {"已用": 0, "上限": 0}


def 导出(名):
    """M309：把一个槽导出成可搬的文本（没存过 / 无存储给 `空`）。"""
    _要文本(名, "导出", "名")
    return None


def 导入(名, 文本) -> bool:
    """M309：把 `导出` 的文本写到 `名`（名字给空文本 = 用文本里带的「名」）。"""
    名 = _要文本(名, "导入", "名")
    文本 = _要文本(文本, "导入", "文本")
    if "{" not in 文本:
        raise RunValueError(
            '「存档.导入」的文本不是基石存档导出格式（要 {"导出": "基石存档", "版": 1, "名": …, "值": …}）')
    try:
        对象 = _json.loads(文本)
    except Exception:
        raise RunValueError(
            '「存档.导入」的文本不是合法 JSON（要 {"导出": "基石存档", "版": 1, "名": …, "值": …}）')
    if not isinstance(对象, dict):
        raise RunValueError(
            '「存档.导入」的文本不是合法 JSON（要 {"导出": "基石存档", "版": 1, "名": …, "值": …}）')
    if 对象.get("导出") != "基石存档":
        raise RunValueError(
            '「存档.导入」的文本不是基石存档导出格式（缺「导出」: "基石存档"）')
    版 = 对象.get("版")
    if 版 != 1 or isinstance(版, bool):
        if isinstance(版, int) and not isinstance(版, bool):
            raise RunValueError(f"「存档.导入」的导出格式版本「{版}」不认识（只认版本 1）")
        raise RunValueError("「存档.导入」的文本缺「版」或不是整数（只认版本 1）")
    内名 = 对象.get("名")
    if not isinstance(内名, str) or not 内名.strip():
        raise RunValueError("「存档.导入」的文本缺「名」或「名」不是非空文本")
    if "值" not in 对象:
        raise RunValueError("「存档.导入」的文本缺「值」")
    _记错(_无存储文案)
    return False


def 当(事件, 回调) -> bool:
    """M309：`存档.当("外部写入", 函数)` 登记宿主外部写入存档时的回调（收 `{"名", "值"}`）。"""
    事件 = _要文本(事件, "当", "事件")
    if 事件 != "外部写入":
        raise RunValueError(f"「存档.当」只认事件「外部写入」，给的是「{事件}」")
    if 回调 is None:
        _状态["外部回调"] = None
        return True
    if not callable(回调):
        raise RunTypeError(f"「存档.当」的「回调」要函数或空，给的是{type_name(回调)}")
    _状态["外部回调"] = 回调
    return True


def 错误():
    """M309：最近一次写失败的原因（没有给 `空`）。"""
    if not _状态["错误"]:
        return None
    return _状态["错误"]


def 设后端(后端) -> bool:
    """M309：`"默认"` / `"网页"` / `"宿主"` / 后端函数表；校验通过才改。"""
    if isinstance(后端, dict):
        for k, v in 后端.items():
            if not callable(v):
                ks = k if isinstance(k, str) else str(k)
                raise RunTypeError(
                    f"「存档.设后端」的「存档.{ks}」要函数，给的是{type_name(v)}")
        _状态["后端"] = 后端
        return True
    if isinstance(后端, str):
        if 后端 in ("默认", "网页", "宿主"):
            _状态["后端"] = None if 后端 in ("默认", "网页") else "宿主"
            return True
        raise RunValueError(
            f"「存档.设后端」认不出后端名「{后端}」（只有：\"默认\" / \"网页\" / \"宿主\"，或者给后端函数表）")
    raise RunTypeError(
        f"「存档.设后端」要后端名（\"默认\" / \"网页\" / \"宿主\"）或后端函数表（字典），给的是{type_name(后端)}")
