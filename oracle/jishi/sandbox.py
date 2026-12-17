# -*- coding: utf-8 -*-
"""M9.1 沙箱运行器：给基石脚本加资源上限与危险操作拦截。

面向「被大模型调用」的场景——LLM 生成的代码可能死循环、刷屏、写文件、
连网络，沙箱把这些都挡在安全边界内。

- 超时（默认 5 秒，threading 实现；超时后返回错误，泄漏线程随进程回收）
- stdout 上限（默认 10KB，超限报错）
- 模块白名单：标准库默认只放行无副作用的 随机/数学/文本/时间；
  文件/表格 需 allow_write；Python 桥接默认禁，开启后仍禁网络/危险模块
- 递归深度：依赖 Python 默认 RecursionError（已翻译成中文错误）
"""

from __future__ import annotations

import io
import sys
import threading
import time
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from typing import Any, Optional

from . import runtime
from .errors import JishiError, RunError, translate_python_exception
from .protocol import failure, success


@dataclass
class SandboxOpts:
    """沙箱选项。"""
    timeout: float = 5.0                 # 执行超时（秒）
    max_stdout: int = 10_000             # stdout 上限（字符）
    allow_write: bool = False            # 允许文件写（导入 文件/表格）
    allow_network: bool = False          # 允许网络（Python 桥接的网络模块）
    allow_python_import: bool = False    # 允许 Python 桥接导入
    allow_modules: frozenset = field(    # 标准库白名单（无副作用模块恒允许）
        default_factory=lambda: frozenset(
            # M167 补：原来只有 8 个，于是 `html` / `表格` / `向量` 这些**纯计算**
            # 模块在 playground 里一律「沙箱不允许导入」—— M166 刚做的页面构件
            # 在网页上一个都用不了。这里只加**无副作用**的；
            # ⚠️ `表格` 的 `读表格(路径)` 确实碰文件（那是既有问题，见路线图待办）。
            {"随机", "数学", "文本", "时间", "json", "日期", "正则", "加密",
             "html", "表格", "向量", "矩阵", "统计", "字节", "编码", "迭代", "容器",
             "对比", "参数", "标识",
             # M298：`图像` 的纯计算部分页面里能用；`读`/`写` 在 wasm 上明确报错
             "图像",
             # M299：`字体` 的栅格化是纯计算（`打开` 要文件，wasm 上会明确报错）
             "字体",
             # M301：`张量` 全是纯计算（页面里也能跑）
             "张量",
             # M303：`训练` 是纯 .jsh 实现（层 / 前向 / 交叉熵 / 优化器）
             "训练",
             # M306：`宿主`（声明平台/能力）与 `资源`（读文本/字节）
             "宿主", "资源", "平台",
             # M168：`站点` 除 `写站` 外全是纯运算，网页里拼页面用得上；
             # `写站` 在 wasm 上没有文件系统，会明确报错（不是静默失败）。
             "站点",
             # M174：`窗口` 在页面里只有两条路有用 —— `设标题` 与 `关闭()`
             # （走 ABI 3 的 `jishi_native`，浏览器里退化成 document.title /
             # window.close）。**其余函数在 wasm 里会明确报错**：
             # `打开` 说「你已经在窗口里了」，`等/在运行/关闭(句柄)` 说
             # 「页面里没有窗口句柄」—— 不是静默返回假。
             "窗口"}))
    extra_stdlib: frozenset = field(default_factory=frozenset)


#: Python 桥接中禁止的「网络/危险」模块（沙箱默认拦截）
_BLOCKED_PYTHON_MODULES = frozenset({
    "socket", "urllib", "urllib2", "urllib3", "http", "requests",
    "httplib", "httplib2", "ftplib", "smtplib", "telnetlib",
    "subprocess", "os", "sys", "shutil", "ctypes", "pathlib",
    "email", "imaplib", "poplib",
})


class _LimitedStringIO(io.StringIO):
    """带上限的 stdout buffer，超出上限即抛错。"""

    def __init__(self, limit: int):
        super().__init__()
        self.limit = limit

    def write(self, s: str) -> int:
        if self.tell() + len(s) > self.limit:
            raise RunError(f"输出超过上限（{self.limit} 字符）")
        return super().write(s)


def _make_guard(opts: SandboxOpts):
    """构造导入守卫回调：按 opts 放行/拦截模块。"""
    def guard(name, from_python, from_local, line, col, filename):
        if from_local:
            # 本地包导入涉及文件系统读取，沙箱默认拦截
            if not opts.allow_write:
                raise RunError(
                    f"沙箱禁止「从 本地包」导入（涉及文件访问）",
                    line=line, col=col, filename=filename,
                    hint="如需本地包，请显式开启 allow_write")
            return
        if from_python:
            if not opts.allow_python_import:
                raise RunError(
                    "沙箱禁止「从 python」导入模块",
                    line=line, col=col, filename=filename,
                    hint="如需 Python 桥接，请显式开启 allow_python_import")
            root = name.split(".")[0]
            if root in _BLOCKED_PYTHON_MODULES and not opts.allow_network:
                raise RunError(
                    f"沙箱禁止导入模块「{name}」（网络/系统访问被拦截）",
                    line=line, col=col, filename=filename)
        else:
            if name in ("文件", "表格"):
                if not opts.allow_write:
                    raise RunError(
                        f"沙箱禁止导入「{name}」（涉及文件读写）",
                        line=line, col=col, filename=filename,
                        hint="如需文件读写，请显式开启 allow_write")
                return   # 允许文件读写
            if name in ("路径", "压缩"):
                if not opts.allow_write:
                    raise RunError(
                        f"沙箱禁止导入「{name}」（涉及文件系统访问）",
                        line=line, col=col, filename=filename,
                        hint="如需文件系统访问，请显式开启 allow_write")
                return
            if name == "网络":
                if not opts.allow_network:
                    raise RunError(
                        "沙箱禁止导入「网络」（涉及网络访问）",
                        line=line, col=col, filename=filename,
                        hint="如需网络访问，请显式开启 allow_network")
                return
            if name == "系统":
                if not opts.allow_network:
                    raise RunError(
                        "沙箱禁止导入「系统」（涉及执行外部命令/系统访问）",
                        line=line, col=col, filename=filename,
                        hint="如需系统访问，请显式开启 allow_network")
                return
            if name == "外部":
                # 🔴 M236：**永远拒**，没有开关能放行 —— FFI 能调任意动态库，
                # 那是「绕过沙箱一切限制」的总闸（读文件/连网/执行命令都能绕）。
                # 所以它不属于「给个开关」那一类，而是「这条路径上不存在」。
                raise RunError(
                    "沙箱禁止导入「外部」（能调用任意动态库，绕过沙箱的全部限制）",
                    line=line, col=col, filename=filename,
                    hint="`外部` 只在主路径（命令行 / 桌面 / 服务）可用；"
                         "沙箱里要调原生能力请走宿主提供的具体模块")
            if name in ("浏览器", "图形", "声音", "精灵", "瓦片", "地图", "存档", "场景",
                        "操控", "粒子", "物理", "宿主", "平台"):
                # 🔴 M167：**沙箱不该拦它** —— 拦了 playground 就永远用不了交互
                # （那正是这个模块存在的理由）。真实现只在 wasm 里；命令行 / Node
                # 上「导入」成功、**调用时**报平台错（比「找不到模块」准确）。
                # M208 补了「操控 / 粒子 / 物理」—— 与 M167/M186 同一条理由：
                # playground 里的游戏要能读键、放粒子、算物理。
                # ⚠️ 与 Rust 侧 `sandbox.rs` 的 `"浏览器" | … => return Ok(())` 是同一处。
                return
            if (name not in opts.allow_modules
                    and name not in opts.extra_stdlib):
                raise RunError(
                    f"沙箱不允许导入模块「{name}」",
                    line=line, col=col, filename=filename)
    return guard


def run_sandboxed(source: str, opts: Optional[SandboxOpts] = None,
                  filename: str = "<输入>") -> dict:
    """在沙箱里执行基石源码，返回 protocol 结果 dict。

    每次调用独立执行（无状态残留）；导入守卫/超时/stdout 上限均在此生效。
    """
    from .interpreter import run_source

    opts = opts or SandboxOpts()
    start = time.perf_counter()
    buf = _LimitedStringIO(opts.max_stdout)
    outcome: dict = {}

    # 🔴 超时**必须真能停下来**（2026-10-20 修）：
    #    以前的写法是 `t.join(timeout)` 到点就返回，**线程继续在后台跑**
    #    （注释还写着「无法强制终止，靠进程回收」）。后果是很实在的：
    #    一个死循环线程会一直烧 CPU、**抢 GIL**，把同进程里其他测试拖慢 2–3 倍 ——
    #    实测 `-n 8` 跑全量从 7 分钟变成 22 分钟，查了半天以为是新代码慢。
    #
    #    ⇒ 用 `sys.settrace` 给**这个线程**装一个「到点就抛」的钩子：
    #      主线程 `join` 超时后置位 `超时`，被监视线程在**下一条语句**就抛出来退出。
    #      `settrace` 只影响当前线程 ⇒ 不影响别的测试；也只用在**沙箱**里，
    #      而沙箱本来就是「跑不受信任代码」，慢一点完全可以接受。
    超时 = threading.Event()

    def target():
        def 看门(frame, event, arg):
            if 超时.is_set():
                raise RunError(
                    f"执行超时（{opts.timeout} 秒）",
                    hint="可能是有死循环，检查循环条件或递归结束条件")
            return 看门

        old_trace = sys.gettrace()
        sys.settrace(看门)
        try:
            with redirect_stdout(buf):
                run_source(source, filename)
            outcome["stdout"] = buf.getvalue()
        except BaseException as e:  # noqa: BLE001 —— 捕获一切，交给主线程判断
            outcome["error"] = e
        finally:
            sys.settrace(old_trace)

    prev_guard = runtime._IMPORT_GUARD
    runtime._IMPORT_GUARD = _make_guard(opts)
    try:
        t = threading.Thread(target=target, daemon=True)
        t.start()
        t.join(opts.timeout)
        duration = (time.perf_counter() - start) * 1000.0

        if t.is_alive():
            # 超时：置位让被监视的线程**自己**退出（见上面 `target` 里的说明），
            # 再给它 1 秒收尾。收不了也不阻塞主流程 —— 这只是尽力而为。
            超时.set()
            t.join(1.0)
            return failure(
                RunError(
                    f"执行超时（{opts.timeout} 秒）",
                    hint="可能是有死循环，检查循环条件或递归结束条件"),
                duration)

        if "error" in outcome:
            err = outcome["error"]
            if isinstance(err, JishiError):
                return failure(err, duration)
            # 非基石错误（如 RecursionError）→ 走中文翻译（M17.1）
            return failure(translate_python_exception(err, filename=filename),
                           duration)

        return success(stdout=outcome.get("stdout", ""),
                       duration_ms=duration)
    finally:
        runtime._IMPORT_GUARD = prev_guard


def eval_sandboxed(expr: str, opts: Optional[SandboxOpts] = None,
                   filename: str = "<输入>") -> dict:
    """在沙箱里求值一个表达式，返回 protocol 结果（value 为表达式结果）。"""
    from .interpreter import Interpreter, _NO_VALUE
    from .parser import parse_source

    opts = opts or SandboxOpts()
    start = time.perf_counter()
    buf = _LimitedStringIO(opts.max_stdout)
    outcome: dict = {}

    def target():
        try:
            with redirect_stdout(buf):
                program = parse_source(expr, filename)
                interp = Interpreter(filename=filename)
                value = None
                for stmt in program.body:
                    value = interp.exec_stmt(stmt, interp.globals)
                # 表达式语句的值在 _last_value；这里取最后一个表达式值。
                # `_NO_VALUE` 表示「没出现过表达式语句」——不能拿 None 判断，
                # 因为表达式的值本身可能就是「空」（M27）
                lv = getattr(interp, "_last_value", _NO_VALUE)
                outcome["value"] = value if lv is _NO_VALUE else lv
            outcome["stdout"] = buf.getvalue()
        except BaseException as e:
            outcome["error"] = e

    prev_guard = runtime._IMPORT_GUARD
    runtime._IMPORT_GUARD = _make_guard(opts)
    try:
        t = threading.Thread(target=target, daemon=True)
        t.start()
        t.join(opts.timeout)
        duration = (time.perf_counter() - start) * 1000.0

        if t.is_alive():
            return failure(
                RunError(f"执行超时（{opts.timeout} 秒）",
                         hint="可能是有死循环，检查循环条件或递归结束条件"),
                duration)
        if "error" in outcome:
            err = outcome["error"]
            if isinstance(err, JishiError):
                return failure(err, duration)
            return failure(translate_python_exception(err, filename=filename),
                           duration)

        return success(stdout=outcome.get("stdout", ""),
                       value=outcome.get("value"),
                       duration_ms=duration)
    finally:
        runtime._IMPORT_GUARD = prev_guard
