# -*- coding: utf-8 -*-
"""基石标准库：系统。薄封装 Python 的 os/subprocess，中文 API。

提供环境变量、执行外部命令、系统信息。零第三方依赖。
注意：涉及系统访问，沙箱默认拦截（见 sandbox.py 白名单）。
"""

from __future__ import annotations

import os as _os
import platform as _py_platform
import subprocess as _py_subprocess

from ..errors import RunError, RunValueError, RunTypeError
from ..runtime import type_name

__all__ = [
    "系统名", "系统版本", "机器架构", "处理器",
    "当前目录", "改目录", "环境变量", "设环境变量",
    "执行", "执行详细", "并行执行", "退出码", "打开", "主机名", "参数",
    "CPU核数", "当", "平台", "出口", "进口", "退出",
]

#: M306：`系统.当("错误", 函数)` 登记的钩子（命令行没有帧循环，登记了也不会触发）。
_错误钩子 = None
#: M310：生命周期钩子（显示 / 隐藏 / 内存告警）—— 命令行不会触发，只做校验与登记。
_生命周期: dict = {}
#: M310：`系统.出口(名, 函数)` 登记的入口（宿主/`系统.进口` 触发）。
_出口表: dict = {}


def _重置() -> None:
    global _错误钩子
    _错误钩子 = None
    _生命周期.clear()
    _出口表.clear()


def 当(事件, 函数) -> bool:
    """M306 + M310：登记事件钩子 —— `错误`（帧循环抛错时调一次，收 {类型, 信息, 完整}）/
    `显示` / `隐藏` / `内存告警`（收 {事件, …}）。函数给 `空` = 取消登记。"""
    if not isinstance(事件, str):
        raise RunTypeError(f"「系统.当」的「事件」要文本，给的是{type_name(事件)}")
    if 事件 not in ("错误", "显示", "隐藏", "内存告警"):
        raise RunValueError(
            f"「系统.当」认不出事件「{事件}」，现在只有：错误 / 显示 / 隐藏 / 内存告警")
    if 函数 is None:
        if 事件 == "错误":
            global _错误钩子
            _错误钩子 = None
        else:
            _生命周期.pop(事件, None)
        return True
    if not callable(函数):
        raise RunTypeError(f"「系统.当」的「函数」要函数或空，给的是{type_name(函数)}")
    if 事件 == "错误":
        _错误钩子 = 函数
    else:
        _生命周期[事件] = 函数
    return True


def 平台() -> str:
    """M310：当前平台名 —— `"桌面"` / `"网页"` / `"微信小游戏"` / `"抖音小游戏"`。"""
    from . import 宿主
    c = 宿主.能力()
    名 = c.get("平台名")
    if isinstance(名, str) and 名.strip():
        return 名
    env = c.get("平台", "命令行")
    if env == "页面":
        return "网页"
    if env == "小游戏":
        return "小游戏"
    return "桌面"


def 出口(名, 函数) -> bool:
    """M310：`系统.出口(名, 函数)` —— 游戏注册可被宿主 / `系统.进口` 触发的入口（`空` 取消）。"""
    if not isinstance(名, str):
        raise RunTypeError(f"「系统.出口」的「名」要文本，给的是{type_name(名)}")
    if 名.strip() == "":
        raise RunValueError("「系统.出口」的「名」不能是空文本")
    if 函数 is None:
        _出口表.pop(名, None)
        return True
    if not callable(函数):
        raise RunTypeError(f"「系统.出口」的「函数」要函数或空，给的是{type_name(函数)}")
    _出口表[名] = 函数
    return True


def 进口(名, 数据=None):
    """M310：`系统.进口(名, 数据)` —— 触发同名出口回调（没登记给 `假`）。"""
    if not isinstance(名, str):
        raise RunTypeError(f"「系统.进口」的「名」要文本，给的是{type_name(名)}")
    if 名.strip() == "":
        raise RunValueError("「系统.进口」的「名」不能是空文本")
    fn = _出口表.get(名)
    if fn is None:
        return False
    return fn({} if 数据 is None else 数据)


def 系统名() -> str:
    """返回操作系统名：Windows / Linux / Darwin。"""
    return _py_platform.system()


def 系统版本() -> str:
    """返回操作系统版本描述。"""
    return _py_platform.version()


def 机器架构() -> str:
    """返回机器架构，如 AMD64。"""
    return _py_platform.machine()


def 处理器() -> str:
    """返回处理器描述。"""
    return _py_platform.processor() or "未知"


def 当前目录() -> str:
    """返回当前工作目录。"""
    return _os.getcwd()


def 改目录(路径) -> str:
    """切换当前工作目录，返回切换后的目录。"""
    p = str(路径)
    if not _os.path.isdir(p):
        raise RunValueError(f"「{p}」不是目录")
    _os.chdir(p)
    return _os.getcwd()


def 环境变量(名字, 默认: str = "") -> str:
    """读取环境变量；不存在时返回默认值。"""
    return _os.environ.get(str(名字), 默认)


def 设环境变量(名字, 值) -> None:
    """设置一个环境变量。"""
    _os.environ[str(名字)] = str(值)


def 执行(命令, 超时: float = 10.0) -> str:
    """执行一条外部命令，返回标准输出（合并 stdout+stderr）。

    超时（秒）内未结束会抛中文错误。命令建议用列表传入（如 ["dir"]），
    也可用文本（按 shell 解析，注意跨平台差异）。

    📌 M219 起**和 `执行详细` 走同一条解码**（`自动`：先 UTF-8、不合法再按本机
    代码页）。以前这里自己写了一份 `utf-8/replace`，于是同一个 `echo 你好`
    在 Python 宿主上是三个问号、在 Rust 宿主上是「你好」—— 同一份程序两个结果。
    """
    出, 错, _码 = _跑一次(命令, 超时)
    return 出 + 错


def 退出码(命令, 超时: float = 10.0) -> int:
    """执行命令并只返回退出码（0 表示成功）。"""
    实超时 = max(0.1, float(超时))
    try:
        if isinstance(命令, (list, tuple)):
            r = _py_subprocess.run(
                [str(x) for x in 命令], capture_output=True, timeout=实超时)
        else:
            r = _py_subprocess.run(
                str(命令), capture_output=True, shell=True, timeout=实超时)
    except _py_subprocess.TimeoutExpired:
        raise RunError(f"命令执行超过 {实超时:g} 秒，已终止")
    except OSError as e:
        raise RunError(f"执行命令失败：{e}")
    return r.returncode


def 执行详细(命令, 超时: float = 10.0, 输出编码: str = "自动") -> dict:
    """执行一条外部命令，返回 `{"输出", "错误", "退出码"}` —— **两条流分开**。

    ## 为什么不直接用 `执行`

    `执行` 返回的是 **stdout 和 stderr 拼在一起**的一段文本（老接口，为了兼容）。
    但对拍/测试场景那不够用：**「用户看到什么」是两条流加起来，而比较时往往要分开**
    （比如「正常输出必须一字不差，但告警只要求包含某句」）。
    合并之后就只能比一半 —— 那正是 M128 修过的病。

    ## 三个字段

    - `输出`：stdout（原样，**不做换行转换**，见下面 M33 那条注释）；
    - `错误`：stderr（同上）；
    - `退出码`：进程退出码（`0` 表示成功）。

    ## `输出编码`（M219）

    `自动`（默认）/ `utf-8` / `gbk`。外部命令吐的是**字节**，Windows 控制台程序
    （`cmd` / `dir` / 老式 `.exe`）默认按本机代码页（简体中文 = GBK）写 stdout；
    按 UTF-8 硬解是一片 `����`。`自动` 先试 UTF-8，不合法再按本机代码页解。

    ⚠️ **「命令跑不起来」（超时 / 找不到可执行文件）仍然抛错**，不塞进返回值：
    那是**程序写错**，不是「命令失败」。命令**跑了但失败**才算正常返回（退出码非 0）。
    """
    出, 错, 码 = _跑一次(命令, 超时, 输出编码)
    return {"输出": 出, "错误": 错, "退出码": 码}


#: M344（P-13）：`并行执行` 里**单项失败**的退出码约定（与 GNU `timeout` / shell 同习惯）。
_码_超时 = 124        # 超时被杀（对应 `命令执行超过 N 秒，已终止`）
_码_启动失败 = 127    # 找不到程序 / 起不来（对应 `执行命令失败：…`）


def _并行一项(命令, 超时: float) -> dict:
    """`并行执行` 的单项跑法：**绝不抛错** —— 起不来 / 超时折成 `{输出, 错误, 退出码}`。

    M344（磐石 P-13）：以前一项不存在就整批抛错（结果全丢）；现在按项返回：
    找不到程序/启动失败 ⇒ 退出码 127；超时 ⇒ 124；`错误` 里放原因。
    """
    实超时 = max(0.1, float(超时))
    try:
        if isinstance(命令, (list, tuple)):
            r = _py_subprocess.run(
                [str(x) for x in 命令], capture_output=True, timeout=实超时)
        else:
            r = _py_subprocess.run(
                str(命令), capture_output=True, shell=True, timeout=实超时)
    except _py_subprocess.TimeoutExpired:
        return {"输出": "", "错误": f"命令执行超过 {实超时:g} 秒，已终止",
                "退出码": _码_超时}
    except OSError as e:
        return {"输出": "", "错误": f"执行命令失败：{e}",
                "退出码": _码_启动失败}
    return {"输出": _解码输出(r.stdout or b"", "自动"),
            "错误": _解码输出(r.stderr or b"", "自动"),
            "退出码": r.returncode}


def 并行执行(命令们, 路数=4, 超时: float = 10.0) -> list:
    """**同时**执行一批命令，返回 `[{输出, 错误, 退出码}, …]`，**顺序与输入一致**。

    ## 顺序为什么必须与输入一致

    与 `并发.批量读` / `批量摘要` 一条规矩（M114 定）：**结果顺序 = 输入顺序**。
    不然「第 3 条命令的结果」到底是哪一条，用户得自己数 —— 那比串行还糟。

    ## 路数

    `路数` 是**同时跑几条**（不是「一次跑完」）。`<= 1` 或平台没线程时**顺序执行**，
    结果一模一样，只是不重叠等待。上限 32（护栏：传 100000 会当场把机器打死）。

    ## 超时

    `超时` 是**每条命令各自**的上限，不是整批的总时长。

    ## 单项失败不整体抛错（M344 / P-13）

    某一项**程序不存在 / 起不来** ⇒ 该项 `退出码 = 127`、`错误` 一句「执行命令失败：…」；
    **超时** ⇒ 该项 `退出码 = 124`、`错误` 一句「命令执行超过 N 秒，已终止」。其它项照常返回。
    （`系统.执行` / `执行详细` 仍是「一条命令、失败就抛错」，口径不变。）
    """
    # 借用 `并发` 的两个校验：**文案三宿主已经对齐过**，自己再写一份必然分岔
    from .并发 import _列出 as _校验列表, _线程数 as _校验路数

    路数n = _校验路数(路数)
    项们 = _校验列表(命令们, "「并行执行」的第一个参数（命令们）")

    if 路数n <= 1 or len(项们) <= 1:
        return [_并行一项(命令, 超时) for 命令 in 项们]

    from concurrent.futures import ThreadPoolExecutor

    # `executor.map` **按提交顺序返回**（不是按完成顺序）—— 正是要的语义
    with ThreadPoolExecutor(max_workers=路数n) as 池:
        return list(池.map(lambda c: _并行一项(c, 超时), 项们))


def _解码输出(数据: bytes, 编码: str) -> str:
    """外部命令的输出字节 → 文本（M219）。

    🔴 为什么需要它：**外部命令吐的是字节，不是文本**。Windows 控制台程序
    （`cmd` / `dir` / 老式 `.exe`）默认按**本机代码页**（简体中文 = GBK / 936）
    写 stdout —— 按 UTF-8 硬解出来就是一片 `����`，而用户看到的控制台里明明是中文。

    - `自动`（默认）：先按 UTF-8 严格解；不合法再按**本机代码页**解；
    - `utf-8`：UTF-8，坏字节换 `U+FFFD`；
    - `gbk`：GBK（含 gb18030 的常用部分），坏字节换 `U+FFFD`。
    """
    名 = str(编码 or "自动").strip().lower()
    if 名 in ("gbk", "936", "cp936", "gb2312", "gb18030"):
        return 数据.decode("gbk", "replace")
    if 名 in ("utf-8", "utf8"):
        return 数据.decode("utf-8", "replace")
    if 名 not in ("", "自动", "auto"):
        raise RunValueError(
            f"不认识的输出编码「{编码}」—— 能写的是：自动 / utf-8 / gbk")
    try:
        return 数据.decode("utf-8")
    except UnicodeDecodeError:
        pass
    本机 = "utf-8"
    try:
        import locale

        # 🔴 用 `getencoding()`（3.11+）而不是 `getpreferredencoding()`：
        # 后者会被 **UTF-8 模式**（`PYTHONUTF8=1` / 某些 venv）带成 'utf-8'，
        # 于是这条回落等于没做（M219 实测：本机 ACP=936，但这里读到 utf-8）。
        # `getencoding()` 返回的是**真正的本机 ANSI 码页**（中文 Windows = cp936）。
        取 = getattr(locale, "getencoding", None) or locale.getpreferredencoding
        本机 = (取() or "utf-8").lower()
    except Exception:                                    # noqa: BLE001
        本机 = "utf-8"
    # 🔴 **只认 GBK（936）**：别的代码页（英文 Windows 1252 / 日文 932…）没有码表，
    #    三个宿主一律按 UTF-8 替换 —— Rust 那边也只有 GBK 表，统一才可能逐字一致。
    if 本机 in ("cp936", "gbk", "gb2312", "gb18030", "936"):
        return 数据.decode("gbk", "replace")
    return 数据.decode("utf-8", "replace")


def _跑一次(命令, 超时: float, 编码: str = "自动"):
    """跑一条命令，返回 `(输出, 错误, 退出码)` —— `执行` 和 `执行详细` 共用。

    ⚠️ **按字节收再显式解码**（M33）：`text=True` 会做通用换行转换，
    把命令输出里的 `\r\n` 悄悄改成 `\n` —— 而 Node / Rust 宿主不转，
    于是同一份程序在三个宿主上输出不同。这里只做解码，不碰换行。
    """
    实超时 = max(0.1, float(超时))
    try:
        if isinstance(命令, (list, tuple)):
            r = _py_subprocess.run(
                [str(x) for x in 命令], capture_output=True, timeout=实超时)
        else:
            r = _py_subprocess.run(
                str(命令), capture_output=True, shell=True, timeout=实超时)
    except _py_subprocess.TimeoutExpired:
        # M344：超时文案用**夹紧后的**秒数（与 Rust 侧 `timeout_of().max(0.1)` 同一口径）
        raise RunError(f"命令执行超过 {实超时:g} 秒，已终止")
    except OSError as e:
        raise RunError(f"执行命令失败：{e}")
    出 = _解码输出(r.stdout or b"", 编码)
    错 = _解码输出(r.stderr or b"", 编码)
    return 出, 错, r.returncode


def 打开(路径) -> bool:
    """用系统的**默认程序**打开一个文件（或网址），成功返回真、失败返回假。

    想「生成完报告自动打开」时用它，不必自己按系统拼 `start` / `open` /
    `xdg-open`——三平台差异替你吸收了。**不抛异常**：没有图形界面 / 找不到
    默认程序时返回假，让调用方自己决定怎么办（打印一行提示、或者干脆不管）。

    ⚠️ **目标不存在（且不是网址）时直接返回假、什么都不启动** —— 这条规矩五
    个执行器一致，既能挡掉「路径打错却弹出个空白窗口」，也让行为可判。
    含 `://` 的一律当网址交给系统（`https://…`、`file://…`）。

    注意「成功」只代表**已经交给了系统去打开**，不代表窗口真的弹出来了
    —— 异步启动，不等着那程序退出。
    """
    目标 = str(路径)
    if "://" not in 目标 and not _os.path.exists(目标):
        return False
    try:
        if _os.name == "nt":
            _os.startfile(目标)                      # noqa: S606
            return True
        程序 = "open" if _py_platform.system() == "Darwin" else "xdg-open"
        _py_subprocess.Popen(
            [程序, 目标],
            stdout=_py_subprocess.DEVNULL, stderr=_py_subprocess.DEVNULL)
        return True
    except Exception:                                # noqa: BLE001
        return False


def 主机名() -> str:
    """返回当前机器的主机名。"""
    import socket
    return socket.gethostname()


def 退出(码: int = 0) -> None:
    """**立即结束整个程序**，把退出码 `码` 交还给操作系统（默认 `0`）。

    M373：给常驻 / 窗口程序用的显式出口 —— `窗口.常驻(每拍)` 要等**所有**窗口关掉
    才返回；想「从回调里直接退出、不管窗口 / 托盘 / 子进程」就调 `系统.退出(码)`。

    - `码` 要给整数（`0`–`255`）；不给按 `0`。越界或给别的类型当场报中文错。
    - 退出前先把 stdout / stderr 缓冲刷掉（刚 `打印` 的那行不会丢）。
    - 三宿主同口径：Rust `std::process::exit`、Python `os._exit` ——
      **不走**析构 / `最终` 块（这是「立刻退出」，要正常收尾请先自己关窗口）。
    - 浏览器页面（wasm）里不能结束宿主的浏览器进程：明确报错并给替代写法。

    例：`如果 致命错误：系统.退出(2)`；`窗口.常驻` 里处理「退出」菜单直接 `系统.退出(0)`。
    """
    import sys as _sys

    from ..runtime import type_name as _type_name

    if isinstance(码, bool) or not isinstance(码, int):
        raise RunTypeError(
            f"「退出」的退出码要给整数（0–255），给的是{_type_name(码)}")
    if 码 < 0 or 码 > 255:
        raise RunValueError(
            f"「退出」的退出码要在 0–255 之间，现在是 {码}")
    try:
        _sys.stdout.flush()
    except Exception:                                # noqa: BLE001
        pass
    try:
        _sys.stderr.flush()
    except Exception:                                # noqa: BLE001
        pass
    _os._exit(int(码))


# ---------------------------------------------------------------------------
# 命令行参数（M18.2）
# ---------------------------------------------------------------------------

#: 脚本收到的命令行参数（jishi 脚本.jsh 参数1 参数2），由 CLI 在运行前设置。
#: 存为「参数列表的副本」，避免调用方后续修改影响。
_参数: list = []


def 参数() -> list:
    """返回脚本收到的命令行参数（不含脚本名本身）。

    例如 `jishi 分析.jsh 成绩.csv --排序 分数`，脚本里 `系统.参数()`
    返回 `["成绩.csv", "--排序", "分数"]`。
    """
    return list(_参数)


def _设参数(args) -> None:
    """内部：CLI 在运行脚本前设置命令行参数（M18.2）。"""
    global _参数
    _参数 = list(args)


def CPU核数() -> int:
    """返回这台机器**能并行干活的 CPU 核数**（决定「开几路并行」时用）。

    ⚠️ 这是**逻辑核数**（含超线程），不是物理核数。容器里可能比宿主机少
    —— 采集到多少就报多少，不猜。
    """
    return _os.cpu_count() or 1
