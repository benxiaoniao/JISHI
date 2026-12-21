# -*- coding: utf-8 -*-
"""M324 · AArch64 引用槽 JIT：ARM 后端补齐「槽 7 个 + 引用槽」，与 x86-64 同语义。

## 这一站做了什么（D180）

M294/M323 把引用槽 JIT 做到了「槽 7 个（`r8`–`r11`+`r13`–`r15`）· 下标读/追加/
下标写 · `长度(列表)` · 白名单方法 `列表.计数/索引`」，但只做了 **x86-64 后端**：
`aarch64::生成` 对 `有引用` 与 `槽型.len() > 4` 直接 `return None`。Release 的
`macos-arm64` 产物在 Apple Silicon 上让这些循环全落回解释器 —— 同一份代码两个平台
差 6–40 倍。

这一站把 ARM 后端补到同口径：

| 项 | x86-64（M323） | AArch64（M324） |
|---|---|---|
| 整数 / 引用槽 7 个 | `r8`–`r11` + `r13`–`r15`（callee-saved） | `x9`–`x12` + `x22`–`x24`（callee-saved） |
| 浮点槽 4 个 | `xmm0`–`xmm3` | `d0`–`d3` |
| 引用表指针 | `r12` | `x25` |
| 帮手调用 | `mov rax, 址; call rax` | `movz/movk x17, 址; blr x17` |
| caller-saved 槽暂存 | `[rbp-24…-48]` | `[x29-8…-32]`（`stur`/`ldur`） |
| 草稿区 | `[rbp-16]/[rbp-80]/[rbp-88]` | `[x29-72]/[x29-80]/[x29-88]`（`sub sp,#96`） |

语义守卫与 x86-64 完全同一套（在 `jit.rs` 的共享前端里，与后端无关）：引用槽只读、
`遍历` 的列表不能同时是引用槽、内建 `长度` 的单态守卫、去优化的快照/回滚、越界 /
`索引` 找不到 ⇒ 去优化交给解释器报错。

## 判据怎么分三层（与 M184 的思路一致）

1. **字节结构**（x86-64 开发机也能验）：`JISHI_JIT_DUMP_ARM=1` 让 `编译()` 顺手把
   ARM 码也编一遍 —— 序言/尾声保存哪些寄存器、帮手走 `blr x17`、全量指令白名单、
   四槽以内非引用循环**机器码一个字节不变**。
2. **本地模拟执行**（有 `unicorn` 时）：`tools/arm_jit_emu.py` 把 ARM 字节丢进
   unicorn 真跑（栈/寄存器/六个帮手的桩全按 AAPCS64），与 x86 真跑出来的状态对拍。
   CI 没装 unicorn ⇒ 这几条在 CI 上 skip（真正的一锤定音是第 3 层）。
3. **arm64 真机**（CI 的 `macos-latest` = `macos-26-arm64`）：`test_m294_refslots.py`
   与 `test_m323_jit_slots2.py` 里那批「真的编了」判据现在在 arm64 上也全跑；
   本文件第 3 节的 `@需要arm` 用例专门断言「ARM 后端真的编了」。
   性能闸门 `tools/bench_jit_slots.py --轮数 2 --闸门 15 --要求arm64` 由 CI 的
   macOS step 真跑（`ci.yml`）。
"""

import hashlib
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

是已知架构 = platform.machine().lower() in ("amd64", "x86_64", "arm64", "aarch64")
是arm = platform.machine().lower() in ("arm64", "aarch64")
需要jit = pytest.mark.skipif(
    not 是已知架构 or not EXE.is_file(),
    reason="要在 x86-64 或 aarch64 上先 cargo build --release",
)
需要arm = pytest.mark.skipif(
    not 是arm or not EXE.is_file(),
    reason="真跑 AArch64 机器码只有 arm64 机器（CI 的 macos-latest）",
)


# ---------------------------------------------------------------------------
# 跑与拿字节（与 test_m184 同一套手法：落盘、不用管道）
# ---------------------------------------------------------------------------

def _跑(源码: str, 环境: dict, 超时=180):
    路径 = str(
        Path(tempfile.gettempdir())
        / f"jishi_m324_{os.getpid()}_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:10]}"
          f"_{os.urandom(4).hex()}.jsh"
    )
    Path(路径).write_text(源码, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(环境)
    出 = 路径 + ".out"
    错 = 路径 + ".err"
    with open(出, "wb") as fo, open(错, "wb") as fe:
        r = subprocess.run([str(EXE), 路径], stdout=fo, stderr=fe, env=env, timeout=超时)
    r.stdout = Path(出).read_bytes().decode("utf-8", "replace")
    r.stderr = Path(错).read_bytes().decode("utf-8", "replace")
    return r


def _arm们(源码: str):
    """返回这次运行里 `编译()` 顺手编出来的所有 AArch64 机器码（按编译顺序）。"""
    r = _跑(源码, {"JISHI_JIT_DUMP_ARM": "1", "JISHI_JIT": "调试"})
    码们 = []
    for 行 in r.stderr.splitlines():
        m = re.match(r"\[jit-arm\] (\d+) 字节：(.+)$", 行)
        if m:
            十六 = m.group(2).split()
            assert int(m.group(1)) == len(十六), f"字节数和列表长度对不上：{行[:80]}"
            码们.append(bytes(int(x, 16) for x in 十六))
    return 码们


def _arm(源码: str):
    码们 = _arm们(源码)
    assert 码们, (
        f"这个循环应当能编成 ARM 码，却没有探针输出：\n{源码[:400]}"
    )
    return 码们[0]


def _字(码: bytes):
    assert len(码) % 4 == 0, f"ARM64 指令必须是 4 字节定长，长度却是 {len(码)}"
    return [int.from_bytes(码[i:i + 4], "little") for i in range(0, len(码), 4)]


# ---------------------------------------------------------------------------
# ARM64 指令白名单（M184 那张表 + M324 的引用槽/多槽指令）
# ---------------------------------------------------------------------------

固定 = [
    (0xD65F03C0, "ret"),
    (0xA9BF53F3, "stp x19,x20,[sp,#-16]!"),
    (0xF81F0FF5, "str x21,[sp,#-16]!"),
    (0xA9BF7BFD, "stp x29,x30,[sp,#-16]!"),
    (0x910003FD, "mov x29,sp"),
    (0xF9400BB5, "ldr x21,[x29,#16]"),
    (0xA94253B3, "ldp x19,x20,[x29,#32]"),
    (0x910003BF, "mov sp,x29"),
    (0xA8C17BFD, "ldp x29,x30,[sp],#16"),
    # M324：多槽 / 引用表指针的成对压弹（x22..x25）
    (0xA9BF5FF6, "stp x22,x23,[sp,#-16]!"),
    (0xA8C15FF6, "ldp x22,x23,[sp],#16"),
    (0xF81F0FF9, "str x25,[sp,#-16]!"),
    (0xF84107F9, "ldr x25,[sp],#16"),
    (0xF81F0FF8, "str x24,[sp,#-16]!"),
    (0xF84107F8, "ldr x24,[sp],#16"),
]

模式 = [
    # ---- 栈式求值（Rt 可变）----
    (0xFFFFFFE0, 0xF81F0FE0, "str xn,[sp,#-16]!（压栈）"),
    (0xFFFFFFE0, 0xF84107E0, "ldr xn,[sp],#16（弹栈）"),
    # ---- 槽读写（偏移在 bits[21:10]，Rt 可变）----
    (0xFFC00000, 0xF9400000, "ldr x?, [x21,#off]"),
    (0xFFC00000, 0xF9000000, "str x?, [x21,#off]"),
    (0xFFC00000, 0xFD400000, "ldr d?, [x21,#off]"),
    (0xFFC00000, 0xFD000000, "str d?, [x21,#off]"),
    (0xFFE00C00, 0xF8400000, "ldur（遍历的个数）"),
    (0xFFE00C00, 0xF8600800, "ldr x?,[x20,x19,lsl#3]（取元素）"),
    # ---- M324：引用槽 / 帮手（要在更宽的模式之前认）----
    (0xFFE00FE0, 0xF80003A0, "stur x?,[x29,#imm]（暂存槽 0–3）"),
    (0xFFE00FE0, 0xF84003A0, "ldur x?,[x29,#imm]（取回暂存槽 / 草稿）"),
    (0xFFE00FE0, 0xFC0003A0, "stur d?,[x29,#imm]（暂存浮点槽）"),
    (0xFFE00FE0, 0xFC4003A0, "ldur d?,[x29,#imm]"),
    (0xFFE0FC00, 0x8B000C00, "add xd,xn,xm,lsl #3（引用表寻址）"),
    (0xFFFFFC00, 0xF9400000, "ldr x?,[xn]（取句柄）"),
    (0xFFFFFC1F, 0xD63F0000, "blr x?（调 Rust 帮手）"),
    # ---- 立即数 ----
    (0xFFE0001F, 0x52800000, "mov w0,#码"),
    (0xFF800000, 0xD2800000, "movz"),
    (0xFF800000, 0xF2800000, "movk"),
    # ---- 乘除（比 add/sub 更具体，必须排在它们前面）----
    (0xFFE0FC00, 0x9B007C00, "mul"),
    (0xFFE08000, 0x9B008000, "msub"),
    (0xFFE0FC00, 0x9B407C00, "smulh"),
    (0xFFE0FC00, 0x9AC00C00, "sdiv"),
    (0xFFE0FC1F, 0xEB80FC1F, "cmp xn, xm, asr #63"),
    (0xFFE0FC00, 0x1E602800, "fadd"),
    (0xFFE0FC00, 0x1E603800, "fsub"),
    (0xFFE0FC00, 0x1E600800, "fmul"),
    (0xFFE0FC00, 0x1E601800, "fdiv"),
    (0xFFFFFC00, 0x9E670000, "fmov d,x"),
    (0xFFFFFC00, 0x9E660000, "fmov x,d"),
    (0xFFFFFC00, 0x9E620000, "scvtf"),
    (0xFFFFFC00, 0x1E614000, "fneg"),
    (0xFFE0FC1F, 0x1E602000, "fcmp d,d"),
    (0xFFFFFC1F, 0x1E602008, "fcmp d,#0.0"),
    # ---- 条件与三操作数 ----
    (0xFFFF0FE0, 0x9A9F07E0, "cset"),
    (0xFFE0FFE0, 0xCB0003E0, "neg"),
    (0xFFE0FFE0, 0xEB0003E0, "negs"),
    (0xFFE0FC1F, 0xEB00001F, "cmp xn, xm"),
    (0xFFFFFC1F, 0xF100001F, "cmp xn, #0"),
    (0xFFC0001F, 0xB100001F, "cmn（问除数是不是 -1）"),
    (0xFF200000, 0xCA000000, "eor"),
    (0xFFE0FFE0, 0xAA0003E0, "mov（orr）"),
    (0xFF200000, 0x8B000000, "add"),
    (0xFF200000, 0xCB000000, "sub"),
    (0xFF200000, 0xAB000000, "adds"),
    (0xFF200000, 0xEB000000, "subs"),
    (0xFF800000, 0x91000000, "add #imm"),
    (0xFF800000, 0xD1000000, "sub #imm"),
    # ---- 控制流 ----
    (0xFF000010, 0x54000000, "b.cond"),
    (0xFC000000, 0x14000000, "b"),
    (0x7F000000, 0x34000000, "cbz"),
    (0x7F000000, 0x35000000, "cbnz"),
]


def _类(w: int):
    for 值, 名 in 固定:
        if w == 值:
            return 名
    for mask, 值, 名 in 模式:
        if (w & mask) == 值:
            return 名
    return None


# ---------------------------------------------------------------------------
# 程序们
# ---------------------------------------------------------------------------

_头 = """
函数 主(n, 数们):
    令 i = 0
"""

程序们 = {
    "下标累加": _头 + """    令 s = 0
    当 i < n:
        s = s + 数们[i % 5]
        i = i + 1
    返回 s
令 数们 = [10, 20, 30, 40, 50]
打印(主(3000, 数们))
""",
    "下标写通用": _头 + """    当 i < n:
        数们[i % 5] = i * 2
        i = i + 1
    返回 长度(数们)
令 数们 = [0, 0, 0, 0, 0]
打印(主(3000, 数们), 数们)
""",
    "下标写超指令": _头 + """    令 x = 0
    当 i < n:
        令 索引 = i % 100
        数们[索引] = x + 1
        x = x + 1
        i = i + 1
    返回 长度(数们)
令 数们 = []
遍历 k 在 范围(100):
    数们.追加(0)
打印(主(3000, 数们), 数们[0], 数们[99])
""",
    "追加": """
函数 主(n, 数们):
    令 i = 0
    当 i < n:
        数们.追加(i * 2)
        i = i + 1
    返回 长度(数们)
令 数们 = [1, 2]
打印(主(3000, 数们))
打印(数们[0], 数们[3001])
""",
    "长度": _头 + """    令 s = 0
    当 i < n:
        s = s + 长度(数们)
        i = i + 1
    返回 s
令 数们 = [1, 2, 3, 4, 5]
打印(主(3000, 数们))
""",
    "计数与索引": _头 + """    令 s = 0
    当 i < n:
        s = s + 数们.计数(1) + 数们.索引(4)
        i = i + 1
    返回 s
打印(主(3000, [1, 2, 1, 4, 1]))
""",
    "遍历写别的": """函数 主(源):
    令 累 = [0, 0, 0, 0, 0]
    令 i = 0
    遍历 x 在 源:
        累[i % 5] = 累[i % 5] + x
        i = i + 1
    返回 累
令 源 = []
令 k = 0
当 k < 3000:
    源.追加(k)
    k = k + 1
打印(主(源))
""",
    "七槽": """函数 七(n, 数们):
    令 i = 0
    令 a = 1
    令 b = 2
    令 c = 3
    令 和 = 0
    当 i < n:
        和 = 和 + a + b + c + 数们[i % 5]
        i = i + 1
    返回 和
令 列 = [10, 20, 30, 40, 50]
打印(七(3000, 列))
""",
    "浮点混合": _头 + """    令 s = 0.0
    当 i < n:
        s = s + 数们[i % 5] * 1.5
        i = i + 1
    返回 s
令 数们 = [1, 2, 3, 4, 5]
打印(主(3000, 数们))
""",
    "写后去优化回滚": """
函数 主(n, 数们, 混):
    令 i = 0
    令 s = 0.0
    当 i < n:
        数们[i % 3] = 数们[i % 3] + 1
        s = s + 混[i % 3]
        i = i + 1
    返回 s
令 数们 = [0, 0, 0]
令 混 = [0, 0, 1.5]
打印(主(3000, 数们, 混), 数们)
""",
    "多槽帮手中断": _头 + """    令 s = 0
    令 t = 1
    当 i < n:
        s = s + 数们.计数(1) + 长度(数们) + t
        数们[i % 5] = t
        如果 s > 999999999:
            中断
        t = t + 1
        i = i + 1
    返回 [s, t, i, 数们]
打印(主(3000, [1, 2, 1, 3, 1]))
""",
    "第六槽引用": """函数 主(n, 数们, 甲, 乙):
    令 i = 0
    令 s = 0
    令 c = 1
    当 i < n:
        s = s + 甲 + 乙 + c + 数们[i % 5]
        数们[i % 5] = s % 7
        i = i + 1
    返回 s
令 数们 = [1, 2, 3, 4, 5]
打印(主(3000, 数们, 10, 20), 数们)
""",
}

_测试沙漏 = """
函数 主(n):
    令 i = 0
    令 s = 0
    当 i < n:
        s = s + i * 3
        i = i + 1
    返回 s
打印(主(200000))
"""


# ---------------------------------------------------------------------------
# 一、字节结构（x86-64 开发机也能验）
# ---------------------------------------------------------------------------

@需要jit
def test_引用循环序言保存引用表指针_尾声弹回():
    """有引用槽时：`str x25,[sp,#-16]!` 在基本帧外面；`mov x25,x2` 搬引用表指针；
    三个出口的最后都要 `ldr x25,[sp],#16` 把 sp 补回原样。"""
    字 = _字(_arm(程序们["下标累加"]))
    assert 字[0] == 0xF81F0FF9, f"第一条应当是 `str x25,[sp,#-16]!`，实际 {字[0]:08X}"
    assert 0xAA0203F9 in 字, "没有 `mov x25, x2`（引用表指针没搬进来）"
    # 三个出口（0 / 2 / 1）各有一条 `ldr x25,[sp],#16`
    assert 字.count(0xF84107F9) == 3, f"弹出 x25 的次数应当是 3（三个出口），实际 {字.count(0xF84107F9)}"
    # 三个返回码都在末尾
    码们 = [((w >> 5) & 0xFFFF) for w in 字 if (w & 0xFFE0001F) == 0x52800000]
    assert 码们[-3:] == [0, 2, 1], f"三个出口的返回码应当是 [0, 2, 1]，实际 {码们[-3:]}"


@需要jit
def test_七槽序言压弹_x22_x23_x24():
    """槽 5–7 用 callee-saved 的 `x22`–`x24`：用了才压（`stp x22,x23` / `str x24`），
    三个出口都要按逆序弹回；**四槽以内非引用循环一个字节都不该变**。"""
    字 = _字(_arm(程序们["七槽"]))
    # 这个程序**有引用槽**（`数们`）又用了 7 个槽 ⇒ 先压 x25，再压 x22,x23，再压 x24
    assert 字[0] == 0xF81F0FF9, f"第一条应当是 `str x25,[sp,#-16]!`，实际 {字[0]:08X}"
    assert 字[1] == 0xA9BF5FF6, f"第二条应当是 `stp x22,x23,[sp,#-16]!`，实际 {字[1]:08X}"
    assert 字[2] == 0xF81F0FF8, f"第三条应当是 `str x24,[sp,#-16]!`，实际 {字[2]:08X}"
    assert 字.count(0xA8C15FF6) == 3, "三个出口都要 `ldp x22,x23,[sp],#16`"
    assert 字.count(0xF84107F8) == 3, "三个出口都要 `ldr x24,[sp],#16`"

    # 回归：四槽以内、没有引用的老循环机器码**逐字不变**（M184 的序言/尾声）
    旧 = _字(_arm(_测试沙漏))
    序言 = [0xA9BF53F3, 0xF81F0FF5, 0xA9BF7BFD, 0x910003FD, 0xAA0003F5]
    assert 旧[:5] == 序言, "四槽非引用循环的序言变了：" + " ".join(f"{w:08X}" for w in 旧[:5])
    尾声 = [0xF9400BB5, 0xA94253B3, 0x910003BF, 0xA8C17BFD, 0x910083FF]
    assert 旧[-7:-2] == 尾声, "四槽非引用循环的尾声变了"
    assert 0xF81F0FF9 not in 旧 and 0xA9BF5FF6 not in 旧, "老循环不该压 x25 / x22,x23"


@需要jit
def test_引用循环每条指令都在白名单里():
    """全量白名单：所有引用槽 / 多槽 / 浮点混合程序里的每个 32 位字都认得出来。"""
    未知 = []
    for 名 in ("下标累加", "下标写通用", "下标写超指令", "追加", "长度",
              "计数与索引", "遍历写别的", "七槽", "浮点混合", "多槽帮手中断", "第六槽引用"):
        码们 = _arm们(程序们[名])
        assert 码们, f"「{名}」没编出 ARM 码"
        for k, w in enumerate(_字(码们[0])):
            if _类(w) is None:
                未知.append(f"{名} 第 {k} 条：{w:08X}")
    assert not 未知, "出现了不认识的指令（位段写错 / imm 没补？）：\n" + "\n".join(未知)


@需要jit
def test_帮手走_blr_x17_不走_bl():
    """ARM 的 `bl` 只有 ±128MB（机器码在堆上、帮手在二进制里，够不到）⇒ 必须
    `movz/movk x17, 址` + `blr x17`。同时确认代码里没有误发的 `bl`。"""
    字 = _字(_arm(程序们["多槽帮手中断"]))
    blr = [w for w in 字 if (w & 0xFFFFFC1F) == 0xD63F0000]
    assert blr, "没有 blr（帮手怎么调）"
    assert all(w == 0xD63F0220 for w in blr), "blr 用的不是 x17：" + " ".join(f"{w:08X}" for w in blr)
    bl = [w for w in 字 if (w & 0xFC000000) == 0x94000000]
    assert not bl, "不该出现 `bl`（±128MB 够不到二进制里的帮手）"
    movz17 = [w for w in 字 if (w & 0xFFE0_001F) == 0xD280_0011
              or (w & 0xFFE0_001F) == 0xF280_0011]
    assert len(movz17) >= len(blr), "每个 blr 前都要先用 movz/movk 把地址装进 x17"


# ---------------------------------------------------------------------------
# 二、语义：开关 JIT 两次逐字节相同（x86-64 与 arm64 都跑）
# ---------------------------------------------------------------------------

@需要jit
@pytest.mark.parametrize("名", list(程序们))
def test_语义矩阵两版逐字节相同(名: str) -> None:
    源码 = 程序们[名]
    关 = _跑(源码, {"JISHI_JIT": "0"})
    开 = _跑(源码, {"JISHI_JIT": "1"})
    assert 开.returncode == 关.returncode, (
        f"退出码不同：{关.returncode} vs {开.returncode}\n{开.stderr[-1500:]}"
    )
    assert 开.stdout == 关.stdout, f"标准输出不同：\n关={关.stdout!r}\n开={开.stdout!r}"
    assert 开.stderr == 关.stderr, f"标准错误不同：\n关={关.stderr!r}\n开={开.stderr!r}"


@需要jit
def test_引用循环真的编了且带引用槽():
    for 名 in ("下标累加", "下标写通用", "追加", "长度", "计数与索引",
              "遍历写别的", "七槽", "浮点混合"):
        r = _跑(程序们[名], {"JISHI_JIT": "调试"})
        assert r.returncode == 0, f"「{名}」退出码 {r.returncode}\n{r.stderr[-1000:]}"
        assert "编好了" in r.stderr, f"「{名}」没进 JIT：\n{r.stderr[-1200:]}"
        assert "引用" in r.stderr, f"「{名}」编好的方案里没有引用槽：\n{r.stderr[-1200:]}"


# ---------------------------------------------------------------------------
# 三、arm64 真机（CI 的 macos-latest 才跑这一组）
# ---------------------------------------------------------------------------

@需要arm
@pytest.mark.parametrize("名", ["下标累加", "下标写通用", "下标写超指令", "追加",
                               "长度", "计数与索引", "遍历写别的", "七槽",
                               "浮点混合", "写后去优化回滚", "多槽帮手中断"])
def test_arm64真机_AArch64后端真的编了(名: str) -> None:
    """在 Apple Silicon 上走的是**真的 ARM 机器码**：调试行必须说编好了且带引用。"""
    r = _跑(程序们[名], {"JISHI_JIT": "调试"})
    assert r.returncode == 0, f"「{名}」退出码 {r.returncode}\n{r.stderr[-1500:]}"
    assert "引用" in r.stderr and "编好了" in r.stderr, (
        f"「{名}」在 arm64 上没编成引用槽机器码：\n{r.stderr[-1500:]}"
    )


# ---------------------------------------------------------------------------
# 四、本地模拟执行（需要 unicorn；CI 不装 ⇒ 自动 skip，真机在 CI）
# ---------------------------------------------------------------------------

def _有模拟器() -> bool:
    try:
        sys.path.insert(0, str(ROOT))
        import tools.arm_jit_emu as E
        return E.有unicorn() and EXE.is_file()
    except Exception:
        return False


@pytest.mark.skipif(not _有模拟器(), reason="本地要有 unicorn 与 release 构建（CI 没装 ⇒ 真机在 macos-arm64）")
@pytest.mark.parametrize("名", ["下标累加", "下标写通用", "下标写超指令", "追加",
                               "长度", "计数与索引", "遍历写别的", "七槽", "浮点混合",
                               "第六槽引用"])
def test_unicorn模拟运行ARM机器码与真跑对拍(名: str) -> None:
    """把 ARM 字节放进 unicorn 真跑，槽缓冲 / 列表终值 / 返回码与 x86 真跑逐项比。

    ⚠️ **每条用例起一个子进程**去跑模拟器：unicorn 2.1.4 的 Windows 轮子在
    同进程反复建 `Uc` 时偶发 `mem_map` 访问冲突（原生崩溃，Python 拦不住）——
    隔到子进程里崩只影响这一条，不至于把整轮 pytest 带走。
    """
    路径 = Path(tempfile.gettempdir()) / (
        f"jishi_m324emu_{os.getpid()}_{hashlib.md5(程序们[名].encode('utf-8')).hexdigest()[:10]}.jsh"
    )
    路径.write_text(程序们[名], encoding="utf-8", newline="\n")
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "arm_jit_emu.py"), str(路径)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
    )
    assert r.returncode == 0, (
        f"「{名}」模拟对拍没过（退出码 {r.returncode}）：\n{r.stdout[-1500:]}\n{r.stderr[-800:]}"
    )
    assert "失败 0 条" in r.stdout, f"「{名}」模拟有差异：\n{r.stdout[-1500:]}"
    assert "跑 JIT 0 次" not in r.stdout, f"「{名}」没有进 JIT（模拟器没数据可对）"
    for 行 in r.stdout.splitlines():
        if 行.strip().startswith("❌"):
            raise AssertionError(f"「{名}」：{行}")
