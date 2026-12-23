# -*- coding: utf-8 -*-
"""M324：在本机（x86-64）用 unicorn 模拟执行 aarch64 后端生成的机器码。

## 为什么要有这个工具

ARM64 后端的正确性最终由 CI 的 `macos-latest`（`macos-26-arm64`）真跑验收；
开发机是 Windows x86-64，跑不了 ARM 码 —— 但 `JISHI_JIT_DUMP_ARM=1` 能在
x86-64 上也把 ARM 机器码编出来（M184 起就有的探针）。这个工具把那份字节
丢进 unicorn（纯 Python 的 CPU 模拟器）里**真跑一遍**：栈、寄存器、帮手
调用（`blr x17`）全按 AAPCS64 走，七个 Rust 帮手（M336 加读元素浮点）在 Python 侧用同一套语义
装桩。这样本地也能在 push 前把编码/寄存器/栈错抓出来，不必等 13 分钟的 CI。

⚠️ 它是**本地对拍工具**，不是判据的唯一来源：CI 上是真 ARM 硬件跑。
没有 unicorn 时 `tests/test_m324_arm_jit.py` 里用它的那几条自动跳过。

## 数据从哪来

运行 `jishi-rs <源>`（带三个环境变量）：

- `JISHI_JIT_DUMP_ARM=1` → `[jit-arm] N 字节：…`（ARM 字节）与
  `[jit-arm-id]\\t代码号\\t抬头\\t名字`（对应哪段代码）、
  `[jit-arm-助]\\t读元素整数=0x…\\t…`（七个帮手的地址，用来认 `blr x17` 的落点）；
- `JISHI_JIT_EMU_TRACE=1` → 每次进 JIT 前打 `[jit-emu] RUN\\t…`（槽型 / 槽缓冲 /
  元素缓冲 / 引用表 / 列表初值），跑完打 `[jit-emu] RESULT\\t…`（返回码 / 槽缓冲 /
  列表终值）。工具拿 RUN 的状态起模拟器，跑完与 RESULT 逐项比。
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / (
    "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
)

# ---- unicorn 是可选依赖（本地 venv 有；CI 不需要）---------------------------
try:  # pragma: no cover - 取决于环境
    import unicorn
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_PC, UC_ARM64_REG_X30
    _有unicorn = True
except Exception:  # pragma: no cover
    unicorn = None  # type: ignore[assignment]
    _有unicorn = False

# ---- 内存布局（模拟器里自己定的，不与宿主地址混）------------------------------
代码址 = 0x10_0000
数据址 = 0x1000_0000
值址 = 数据址
# 元素缓冲最多 6 万项（0x80000 字节）；引用表放在它后面，各自不重叠
元素址 = 数据址 + 0x1_0000
引表址 = 数据址 + 0x8_0000
栈址 = 0x2000_0000
栈顶 = 0x200F_0000
哨兵 = 0x30_0000


def 有unicorn() -> bool:
    return _有unicorn


@dataclass
class 对拍结果:
    返回码: int = 0
    标准输出: str = ""
    标准错误: str = ""
    运行次数: int = 0
    失败: list = field(default_factory=list)  # [(序号, 说明)]
    明细: list = field(default_factory=list)  # 每次 RUN/RESULT 的摘要


def _s64(v: int) -> int:
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= (1 << 63) else v


def _u64(v: int) -> int:
    return v & ((1 << 64) - 1)


def _位转浮(bits: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", _u64(bits)))[0]


def _浮转位(f: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", f))[0]


def _值文本(v) -> str:
    """与 Rust `py_repr` 对本题材（整数 / 浮点）同形。"""
    if isinstance(v, bool):
        return "真" if v else "假"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def _列表文本(列) -> str:
    return "[" + ", ".join(_值文本(x) for x in 列) + "]"


def _解析列表(text: str):
    if not text:
        return []
    return list(ast.literal_eval(text))


# ---------------------------------------------------------------------------
# 六 个 帮 手 的 桩（与 rust/src/jit.rs 里同名函数逐条对齐）
# ---------------------------------------------------------------------------

def _助手语义(名: str, 句柄: int, 参: list, 列表们: dict):
    """返回 `(返回值, 被改的列表/写出的整数)`；写 `出` 由调用方处理。"""
    列 = 列表们.get(句柄)
    if 列 is None:
        raise AssertionError(f"句柄 {句柄:#x} 不在引用表里（引用表取错了？）")

    def 值(位: int, 浮: int):
        return _位转浮(位) if 浮 else _s64(位)

    if 名 == "读元素整数":
        索引 = 参[0]
        n = len(列)
        j = n + 索引 if 索引 < 0 else 索引
        if j < 0 or j >= n:
            return 1, None
        v = 列[j]
        if isinstance(v, bool) or not isinstance(v, int):
            return 1, None
        return 0, _u64(v)
    if 名 == "读元素浮点":
        索引 = 参[0]
        n = len(列)
        j = n + 索引 if 索引 < 0 else 索引
        if j < 0 or j >= n:
            return 1, None
        v = 列[j]
        if isinstance(v, bool) or not isinstance(v, float):
            return 1, None
        return 0, _浮转位(v)
    if 名 == "追加元素":
        位, 浮 = 参[0], 参[1]
        列.append(值(位, 浮))
        return 0, None
    if 名 == "写元素":
        索引, 位, 浮 = 参[0], 参[1], 参[2]
        n = len(列)
        j = n + 索引 if 索引 < 0 else 索引
        if j < 0 or j >= n:
            return 1, None
        列[j] = 值(位, 浮)
        return 0, None
    if 名 == "取长度列表":
        return len(列), None
    # Val::eq（Rust 侧）：`1 == 1.0` 为真 —— 整数 / 浮点按数值比，不要求同型
    def 数值等(x) -> bool:
        return (isinstance(x, (int, float)) and not isinstance(x, bool)
                and x == 目标)

    if 名 == "计数元素":
        位, 浮 = 参[0], 参[1]
        目标 = 值(位, 浮)
        return sum(1 for x in 列 if 数值等(x)), None
    if 名 == "索引元素":
        位, 浮 = 参[0], 参[1]
        目标 = 值(位, 浮)
        for i, x in enumerate(列):
            if 数值等(x):
                return 0, i
        return 1, None
    raise AssertionError(f"不认识的帮手：{名}")


def _取寄存器(uc, n: int):
    return getattr(unicorn.arm64_const, f"UC_ARM64_REG_X{n}")


def _模拟一次(码: bytes, 型: str, 初值: list, 元素: list, 句柄们: list,
              初始列表: list, 帮手: dict, 超时_us: int = 10_000_000):
    """跑一份 ARM 机器码一次 → `(返回码, 终值, 终列表文本们)`。"""
    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    # 1) 代码
    代码长 = ((len(码) + 0xFFF) // 0x1000) * 0x1000
    mu.mem_map(代码址, 代码长 + 0x1000)
    mu.mem_write(代码址, 码)
    # 2) 数据缓冲
    mu.mem_map(数据址, 0x9_0000)
    for i, v in enumerate(初值):
        mu.mem_write(值址 + i * 8, struct.pack("<q", _s64(v)))
    for i, v in enumerate(元素):
        mu.mem_write(元素址 + i * 8, struct.pack("<q", _s64(v)))
    for i, h in enumerate(句柄们):
        mu.mem_write(引表址 + i * 8, struct.pack("<Q", h & ((1 << 64) - 1)))
    # 3) 栈
    mu.mem_map(栈址, 0x100000)
    # 4) 哨兵（正常返回后停这里）
    mu.mem_map(哨兵, 0x1000)
    mu.mem_write(哨兵, (0x1400_0000).to_bytes(4, "little"))  # b .
    # 5) 列表模型
    列表们 = {h: list(列) for h, 列 in zip(句柄们, 初始列表)}
    址到名 = {a: n for n, a in 帮手.items()}
    状态 = {"错": None}

    def 钩(uc, address, size, ud):
        if 状态["错"] is not None:
            return
        try:
            w = int.from_bytes(uc.mem_read(address, 4), "little")
            # BLR Xn：0xD63F_0000 | n<<5
            if (w & 0xFFFF_FC1F) != 0xD63F_0000:
                return
            n = (w >> 5) & 31
            落点 = uc.reg_read(_取寄存器(uc, n))
            名 = 址到名.get(落点)
            if 名 is None:
                raise AssertionError(f"blr 到一个不认识的地址 {落点:#x}")
            x = [uc.reg_read(_取寄存器(uc, i)) for i in range(4)]
            句柄 = x[0]
            if 名 == "读元素整数" or 名 == "读元素浮点":
                参 = [_s64(x[1])]
                出 = x[2]
            elif 名 == "追加元素":
                参 = [x[1], _s64(x[2])]
                出 = None
            elif 名 == "写元素":
                参 = [_s64(x[1]), x[2], _s64(x[3])]
                出 = None
            elif 名 == "取长度列表":
                参 = []
                出 = None
            elif 名 == "计数元素":
                参 = [x[1], _s64(x[2])]
                出 = None
            elif 名 == "索引元素":
                参 = [x[1], _s64(x[2])]
                出 = x[3]
            else:  # pragma: no cover
                raise AssertionError(名)
            返, 写 = _助手语义(名, 句柄, 参, 列表们)
            if 出 is not None and 写 is not None:
                uc.mem_write(出, struct.pack("<Q", 写))
            uc.reg_write(_取寄存器(uc, 0), 返 & ((1 << 64) - 1))
            # 相当于「执行完 blr + 帮手 ret」：LR = 下一条，PC 跳到下一条
            下条 = address + 4
            uc.reg_write(UC_ARM64_REG_X30, 下条)
            uc.reg_write(UC_ARM64_REG_PC, 下条)
        except Exception as e:  # 钩子里抛异常会让 emu_start 直接抛，这里记下来
            状态["错"] = e

    mu.hook_add(UC_HOOK_CODE, 钩, begin=代码址, end=代码址 + len(码) - 1)
    mu.reg_write(_取寄存器(mu, 0), 值址)
    mu.reg_write(_取寄存器(mu, 1), 元素址)
    mu.reg_write(_取寄存器(mu, 2), 引表址)
    mu.reg_write(UC_ARM64_REG_SP, 栈顶)
    mu.reg_write(UC_ARM64_REG_X30, 哨兵)
    错 = None
    try:
        mu.emu_start(代码址, 哨兵, timeout=超时_us)
    except Exception as e:  # noqa: BLE001
        错 = e
    if 状态["错"] is not None:
        错 = 状态["错"]
    if 错 is not None:
        raise 错
    返回码 = mu.reg_read(_取寄存器(mu, 0)) & 0xFFFF_FFFF
    终值 = []
    for i in range(len(初值)):
        b = bytes(mu.mem_read(值址 + i * 8, 8))
        终值.append(struct.unpack("<q", b)[0])
    终列 = [_列表文本(列表们[h]) for h in 句柄们]
    return 返回码, 终值, 终列


def 对拍(源码: str, 超时: int = 120) -> 对拍结果:
    """跑真实二进制、拿 ARM 码与轨迹、用 unicorn 逐次模拟并比对。"""
    if not _有unicorn:
        raise RuntimeError("没有 unicorn —— 本地模拟对拍跳过")
    路径 = Path(tempfile.gettempdir()) / (
        f"jishi_m324emu_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:12]}.jsh"
    )
    路径.write_text(源码, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "JISHI_JIT": "1",
        "JISHI_JIT_DUMP_ARM": "1",
        "JISHI_JIT_EMU_TRACE": "1",
    })
    env.pop("JISHI_JIT_DEBUG", None)
    r = subprocess.run([str(EXE), str(路径)], capture_output=True, env=env, timeout=超时)
    结果 = 对拍结果(
        返回码=r.returncode,
        标准输出=r.stdout.decode("utf-8", "replace"),
        标准错误=r.stderr.decode("utf-8", "replace"),
    )
    # ---- 解析 stderr ----
    帮手: dict = {}
    码表: dict = {}
    待定码 = None
    事件: list = []  # [("RUN", 字段..) / ("RESULT", 字段..)]
    for 行 in r.stderr.decode("utf-8", "replace").splitlines():
        if 行.startswith("[jit-arm-助]"):
            for 段 in 行.split("\t")[1:]:
                k, _, v = 段.partition("=")
                帮手[k] = int(v, 16)
        elif 行.startswith("[jit-arm] "):
            m = re.match(r"\[jit-arm\] (\d+) 字节：(.+)$", 行)
            assert m, 行[:100]
            十六 = m.group(2).split()
            assert int(m.group(1)) == len(十六)
            待定码 = bytes(int(x, 16) for x in 十六)
        elif 行.startswith("[jit-arm-id]"):
            段 = 行.split("\t")
            码表[(int(段[1]), int(段[2]))] = (段[3] if len(段) > 3 else "", 待定码)
            待定码 = None
        elif 行.startswith("[jit-emu] RUN\t"):
            事件.append(("RUN", 行.split("\t")))
        elif 行.startswith("[jit-emu] RESULT\t"):
            事件.append(("RESULT", 行.split("\t")))
    if not 事件:
        return 结果
    # ---- 逐对模拟 ----
    序号 = 0
    待 = None
    for 种, 段 in 事件:
        if 种 == "RUN":
            待 = 段
            continue
        if 待 is None:
            结果.失败.append((序号, "RESULT 前面没有 RUN"))
            序号 += 1
            continue
        # RUN: ["[jit-emu] RUN", code_idx, 抬头, 型, 值, 元素, 引用, 列1, 列2 ...]
        代码号, 抬头 = int(待[1]), int(待[2])
        型 = 待[3]
        初值 = [int(x) for x in 待[4].split(",") if x != ""]
        元素 = [int(x) for x in 待[5].split(",") if x != ""]
        句柄们 = [int(x) for x in 待[6].split(",") if x != ""]
        列们 = 待[7:]
        while 列们 and 列们[-1] == "":
            列们.pop()
        初列 = [_解析列表(t) for t in 列们]
        项 = 码表.get((代码号, 抬头))
        if 项 is None:
            结果.失败.append((序号, f"找不到 ({代码号},{抬头}) 的 ARM 码"))
            待 = None
            序号 += 1
            continue
        名, 码 = 项
        # RESULT: ["[jit-emu] RESULT", 果, 值, 列1, 列2 ...]
        望码 = int(段[1])
        望值 = [int(x) for x in 段[2].split(",") if x != ""]
        望列 = 段[3:]
        while 望列 and 望列[-1] == "":
            望列.pop()
        结果.运行次数 += 1
        try:
            得码, 得值, 得列 = _模拟一次(码, 型, 初值, 元素, 句柄们, 初列, 帮手)
        except Exception as e:  # noqa: BLE001
            结果.失败.append((序号, f"模拟异常：{type(e).__name__}: {e}"))
            待 = None
            序号 += 1
            continue
        问题 = []
        if 得码 != 望码:
            问题.append(f"返回码 {得码} != {望码}")
        if 得值 != 望值:
            问题.append(f"槽缓冲 {得值} != {望值}")
        if 得列 != 望列:
            问题.append(f"列表 {得列} != {望列}")
        if 问题:
            结果.失败.append((序号, f"[{名}] " + "；".join(问题)))
        结果.明细.append((序号, 名, 型, 得码, 得值, 得列))
        待 = None
        序号 += 1
    return 结果


def main(argv: list) -> int:
    if len(argv) < 2:
        print("用法：python tools/arm_jit_emu.py <文件.jsh> [更多.jsh…]", file=sys.stderr)
        return 2
    if not _有unicorn:
        print("本机没有 unicorn（pip install unicorn 才能本地模拟 ARM 码）", file=sys.stderr)
        return 3
    总败 = 0
    for 路 in argv[1:]:
        源 = Path(路).read_text(encoding="utf-8")
        结 = 对拍(源)
        print(f"== {路}：退出码 {结.返回码}，跑 JIT {结.运行次数} 次，失败 {len(结.失败)} 条")
        for i, 名, 型, 码, 值, 列 in 结.明细:
            print(f"   [{i}] {名}（{型}）→ 码 {码} 值 {值} 列 {列}")
        for i, 说 in 结.失败:
            print(f"   ❌ [{i}] {说}")
        总败 += len(结.失败)
    return 1 if 总败 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
