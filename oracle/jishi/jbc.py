# -*- coding: utf-8 -*-
"""JBC v1 —— 基石二进制字节码（M325 · 自举地基）。

JSON 字节码（`serialize.py`，M13.1）是**文本**中间格式：好读、好调试，但
自举前端每编译一次就要拼一大段 JSON 再让宿主解析。二进制格式把同一份
`CompiledModule` **只换编码、不换语义**：字段一一对应，便于自举编译器直接
用 `字节` 原语（M291/M292）写出、宿主直接读入。

格式规范见 `docs/字节码格式.md`，这里只记实现要点：

- 小端；头部 16 字节（魔数 `JBC1` + 版本 u16 + flags u16 + 载荷长度 u32 +
  保留 u32），载荷之后是 32 字节 `sha256(载荷)`；
- 字符串 = u32 字节长 + UTF-8；列表 = u32 个数 + 元素；
- **读写用 `字节` 标准库的打包/解包原语**（与自举编译器以后要走的同一条路）；
- **两宿主逐字节一致**：本文件与 `frontend/src/jbc.rs` 是一对镜像，任何
  字段顺序/编码/报错文案的改动都要两边一起改（`tests/test_m325_jbc.py`
  逐字节对拍、损坏矩阵逐条对报错）；
- 🔴 **解码绝不 panic / 不抛英文异常**：越界、未知版本/标志/标签/操作码、
  非法 UTF-8、计数离谱都抛 `JBCError`（中文可操作），由 CLI 统一包成
  「字节码加载失败：…」。
"""

from __future__ import annotations

import hashlib
from typing import Any

from . import opcodes as O
from .opcodes import Code, CompiledModule, Instr
from .stdlib.字节 import (
    缓冲,
    连接,
    小数,
    无符号整数,
    整数,
    读小数,
    读无符号整数,
    读整数,
)

#: 魔数（4 字节 ASCII）。
MAGIC = b"JBC1"
#: 格式版本（u16）。与 JSON 的 `FORMAT_VERSION` 各管各的：JSON 是 4，JBC 是 1。
VERSION = 1
HEADER_LEN = 16
CHECKSUM_LEN = 32

#: 常量池的类型标签（u8）。
TAG_NONE = 0
TAG_FALSE = 1
TAG_TRUE = 2
TAG_INT = 3
TAG_FLOAT = 4
TAG_STR = 5
TAG_BIGINT = 6

#: 一条指令的字节数：op u16 + a/b/c/line/col 五个 i64。
INSTR_LEN = 2 + 5 * 8

_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


class JBCError(ValueError):
    """JBC 编/解码错误（继承 `ValueError`，CLI 的 `except ValueError` 接得住）。"""


def looks_like_jbc(data: bytes) -> bool:
    """按魔数前缀判断是不是 JBC（只认前 3 字节 `JBC`）。

    留 1 个字节的容错：`JBC9` 这种「魔数写错」也走 JBC 解码器，才能给出
    「魔数不对」的明确报错，而不是掉进 JSON 解析器报一句英文语法错。
    """
    return isinstance(data, (bytes, bytearray)) and bytes(data[:3]) == b"JBC"


# ---------------------------------------------------------------------------
# 编码：CompiledModule → bytes
# ---------------------------------------------------------------------------

def _u8(n: int) -> bytes:
    return bytes([n & 0xFF])


def _u16(n: int) -> bytes:
    return 无符号整数(n, 2, "小").value


def _u32(n: int) -> bytes:
    return 无符号整数(n, 4, "小").value


def _i64(n: int, what: str = "") -> bytes:
    if isinstance(n, bool) or not isinstance(n, int) or not (_I64_MIN <= n <= _I64_MAX):
        raise JBCError(
            f"JBC 生成失败：{what or '整数字段'} 的值 {n!r} 超出 64 位有符号整数范围")
    return 整数(n, 8, "小").value


def _f64(x: float) -> bytes:
    return 小数(float(x), 8, "小").value


def _串(s: str) -> bytes:
    raw = s.encode("utf-8")
    return _u32(len(raw)) + raw


def _串表(items) -> bytes:
    out = 缓冲()
    out.追加(_u32(len(items)))
    for s in items:
        out.追加(_串(s))
    return out.取()


def _整数表(items, what: str) -> bytes:
    out = 缓冲()
    out.追加(_u32(len(items)))
    for v in items:
        out.追加(_i64(v, what))
    return out.取()


def _写常量(out, i: int, c: Any) -> None:
    if c is None:
        out.追加(_u8(TAG_NONE))
    elif c is True:
        out.追加(_u8(TAG_TRUE))
    elif c is False:
        out.追加(_u8(TAG_FALSE))
    elif isinstance(c, int):
        if _I64_MIN <= c <= _I64_MAX:
            out.追加(_u8(TAG_INT))
            out.追加(_i64(c, f"常量 #{i}"))
        else:
            # 超出 i64 的整数：与 JSON 的 `{"t":"int","v":"十进制串"}` 同口径
            out.追加(_u8(TAG_BIGINT))
            out.追加(_串(str(c)))
    elif isinstance(c, float):
        out.追加(_u8(TAG_FLOAT))
        out.追加(_f64(c))
    elif isinstance(c, str):
        out.追加(_u8(TAG_STR))
        out.追加(_串(c))
    else:
        raise JBCError(
            f"JBC 生成失败：常量 #{i} 不是标量（类型 {type(c).__name__}）")


def _写代码(out, i: int, code: Code) -> None:
    out.追加(_串(code.name))
    out.追加(_串表(code.params))
    out.追加(_整数表(code.param_idx, f"代码 #{i} 的 param_idx"))
    out.追加(_整数表(code.param_local, f"代码 #{i} 的 param_local"))
    out.追加(_整数表(code.param_cell, f"代码 #{i} 的 param_cell"))
    out.追加(_整数表(code.param_kind, f"代码 #{i} 的 param_kind"))
    out.追加(_i64(code.nlocals, f"代码 #{i} 的 nlocals"))
    out.追加(_串表(code.local_names))
    out.追加(_串表(code.cellvars))
    out.追加(_串表(code.freevars))
    out.追加(_i64(code.firstlineno, f"代码 #{i} 的 firstlineno"))
    # local_hints：**按槽位升序**写（两宿主必须同字节；JSON 也是 sorted 输出）
    提示 = sorted((code.local_hints or {}).items())
    out.追加(_u32(len(提示)))
    for slot, text in 提示:
        out.追加(_i64(slot, f"代码 #{i} 的 local_hints 槽位"))
        out.追加(_串(text))
    # 指令流：op u16 + a/b/c/line/col 五个 i64
    out.追加(_u32(len(code.instrs)))
    for j, ins in enumerate(code.instrs):
        op = ins.op
        if isinstance(op, bool) or not isinstance(op, int) or not (0 <= op <= 0xFFFF):
            raise JBCError(
                f"JBC 生成失败：代码 #{i} 第 {j} 条指令的操作码 {op!r} 超出 u16 范围")
        out.追加(_u16(op))
        out.追加(_i64(ins.a, f"代码 #{i} 第 {j} 条指令的 a"))
        out.追加(_i64(ins.b, f"代码 #{i} 第 {j} 条指令的 b"))
        out.追加(_i64(ins.c, f"代码 #{i} 第 {j} 条指令的 c"))
        out.追加(_i64(ins.line, f"代码 #{i} 第 {j} 条指令的 line"))
        out.追加(_i64(ins.col, f"代码 #{i} 第 {j} 条指令的 col"))
    out.追加(_串(getattr(code, "src_file", "") or ""))
    out.追加(_i64(getattr(code, "src_start", 0) or 0, f"代码 #{i} 的 src_start"))


def dump_jbc(cmod: CompiledModule) -> bytes:
    """把编译产物编成 JBC v1 字节（与 Rust `jbc::dump_jbc` 逐字节相同）。"""
    body = 缓冲()
    body.追加(_u32(len(cmod.consts)))
    for i, c in enumerate(cmod.consts):
        _写常量(body, i, c)
    body.追加(_串表(cmod.names))
    body.追加(_u32(len(cmod.kw_names)))
    for kw in cmod.kw_names:
        body.追加(_串表(kw))
    body.追加(_u32(len(cmod.codes)))
    for i, code in enumerate(cmod.codes):
        _写代码(body, i, code)
    body.追加(_i64(cmod.main, "main"))
    body.追加(_串(cmod.filename or ""))
    payload = body.取().value
    digest = hashlib.sha256(payload).digest()
    header = 连接([MAGIC, _u16(VERSION), _u16(0), _u32(len(payload)), _u32(0)]).value
    return header + payload + digest


# ---------------------------------------------------------------------------
# 解码：bytes → CompiledModule
# ---------------------------------------------------------------------------

class _读器:
    """带界检查的小端读取器（用 `字节` 的解包原语读数值）。"""

    __slots__ = ("d", "p", "end")

    def __init__(self, data: bytes):
        self.d = data
        self.p = 0
        self.end = len(data)

    def 要(self, n: int, what: str) -> None:
        rem = self.end - self.p
        if n < 0 or n > rem:
            raise JBCError(
                f"JBC 载荷不完整：读{what}需要 {n} 字节，只剩 {rem} 字节"
                f"（偏移 {self.p}）—— 文件被截断")

    def u8(self, what: str) -> int:
        self.要(1, what)
        v = self.d[self.p]
        self.p += 1
        return v

    def u16(self, what: str) -> int:
        self.要(2, what)
        v = 读无符号整数(self.d, 2, "小", self.p)
        self.p += 2
        return v

    def u32(self, what: str) -> int:
        self.要(4, what)
        v = 读无符号整数(self.d, 4, "小", self.p)
        self.p += 4
        return v

    def i64(self, what: str) -> int:
        self.要(8, what)
        v = 读整数(self.d, 8, "小", self.p)
        self.p += 8
        return v

    def f64(self, what: str) -> float:
        self.要(8, what)
        v = 读小数(self.d, 8, "小", self.p)
        self.p += 8
        return v

    def 计数(self, what: str, 最小: int = 1) -> int:
        n = self.u32(what)
        rem = self.end - self.p
        最小 = 最小 if 最小 > 1 else 1
        if n > rem // 最小:
            raise JBCError(
                f"JBC 计数异常：{what} = {n}（剩余 {rem} 字节装不下）—— 文件被改过")
        return n

    def 串(self, what: str) -> str:
        n = self.u32(f"{what}的长度")
        self.要(n, what)
        起点 = self.p
        raw = self.d[self.p:self.p + n]
        self.p += n
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise JBCError(
                f"JBC 的{what}不是合法 UTF-8（第 {起点 + e.start} 字节起）")

    def 串表(self, what: str) -> list[str]:
        n = self.计数(f"{what}的个数", 4)
        return [self.串(f"{what}第 {i + 1} 项") for i in range(n)]

    def 整数表(self, what: str) -> list[int]:
        n = self.计数(f"{what}的个数", 8)
        return [self.i64(f"{what}第 {i + 1} 项") for i in range(n)]


#: 合法十进制整数的形状（与 Rust `jbc.rs` 同一条规则）。
def _是十进制整数(s: str) -> bool:
    if not s:
        return False
    i = 1 if s[0] in "+-" else 0
    if i >= len(s):
        return False
    return all("0" <= ch <= "9" for ch in s[i:])


def _读常量(r: _读器, i: int) -> Any:
    tag = r.u8(f"常量 #{i} 的类型标签")
    if tag == TAG_NONE:
        return None
    if tag == TAG_FALSE:
        return False
    if tag == TAG_TRUE:
        return True
    if tag == TAG_INT:
        return r.i64(f"常量 #{i} 的值")
    if tag == TAG_FLOAT:
        return r.f64(f"常量 #{i} 的值")
    if tag == TAG_STR:
        return r.串(f"常量 #{i} 的文本")
    if tag == TAG_BIGINT:
        s = r.串(f"常量 #{i} 的大整数字符串")
        if not _是十进制整数(s):
            raise JBCError(f"JBC 常量 #{i} 的大整数字符串不是十进制整数：{s}")
        return int(s)
    raise JBCError(f"JBC 常量 #{i} 的类型标签 {tag} 未知")


_名利 = len(O.OP_NAMES)


def _读代码(r: _读器, i: int) -> Code:
    name = r.串(f"代码 #{i} 的名字")
    params = r.串表(f"代码 #{i} 的形参名")
    param_idx = r.整数表(f"代码 #{i} 的 param_idx")
    param_local = r.整数表(f"代码 #{i} 的 param_local")
    param_cell = r.整数表(f"代码 #{i} 的 param_cell")
    param_kind = r.整数表(f"代码 #{i} 的 param_kind")
    nlocals = r.i64(f"代码 #{i} 的 nlocals")
    local_names = r.串表(f"代码 #{i} 的 local_names")
    cellvars = r.串表(f"代码 #{i} 的 cellvars")
    freevars = r.串表(f"代码 #{i} 的 freevars")
    firstlineno = r.i64(f"代码 #{i} 的 firstlineno")
    提示数 = r.计数(f"代码 #{i} 的 local_hints 个数", 12)
    local_hints: dict[int, str] = {}
    for j in range(提示数):
        slot = r.i64(f"代码 #{i} 的 local_hints 第 {j + 1} 项槽位")
        text = r.串(f"代码 #{i} 的 local_hints 第 {j + 1} 项文本")
        local_hints[slot] = text
    ins数 = r.计数(f"代码 #{i} 的指令个数", INSTR_LEN)
    instrs: list[Instr] = []
    for j in range(ins数):
        op = r.u16(f"代码 #{i} 第 {j + 1} 条指令的操作码")
        a = r.i64(f"代码 #{i} 第 {j + 1} 条指令的 a")
        b = r.i64(f"代码 #{i} 第 {j + 1} 条指令的 b")
        c = r.i64(f"代码 #{i} 第 {j + 1} 条指令的 c")
        line = r.i64(f"代码 #{i} 第 {j + 1} 条指令的 line")
        col = r.i64(f"代码 #{i} 第 {j + 1} 条指令的 col")
        if op == O.Op.METHOD_CALL:
            raise JBCError(
                f"JBC 代码 #{i} 第 {j + 1} 条指令的操作码 49（METHOD_CALL）已退役，"
                f"当前引擎不再支持")
        if op >= _名利:
            raise JBCError(
                f"JBC 代码 #{i} 第 {j + 1} 条指令的操作码 {op} 未知"
                f"（当前指令集共 {_名利} 条：0..{_名利 - 1}）")
        instrs.append(Instr(op, a, b, c, line, col))
    src_file = r.串(f"代码 #{i} 的 src_file")
    src_start = r.i64(f"代码 #{i} 的 src_start")
    return Code(
        name=name, params=params, param_idx=param_idx,
        param_local=param_local, param_cell=param_cell,
        param_kind=param_kind, instrs=instrs, nlocals=nlocals,
        local_names=local_names, cellvars=cellvars, freevars=freevars,
        local_hints=local_hints, firstlineno=firstlineno,
        src_file=src_file, src_start=src_start,
    )


def loads_jbc(data: bytes) -> CompiledModule:
    """把 JBC v1 字节解成 `CompiledModule`（校验长度/校验和/UTF-8/操作码）。"""
    data = bytes(data)
    n = len(data)
    if n < HEADER_LEN:
        raise JBCError(
            f"JBC 字节码太短（至少 {HEADER_LEN} 字节，实际 {n} 字节）—— 文件被截断")
    if data[:4] != MAGIC:
        actual = data[:4].decode("utf-8", "replace")
        raise JBCError(
            f'JBC 魔数不对（应为 "JBC1"，实际 "{actual}"）—— 这不是 JBC 字节码')
    version = 读无符号整数(data, 2, "小", 4)
    if version != VERSION:
        raise JBCError(
            f"JBC 版本 v{version} 不兼容（本引擎只支持 v{VERSION}）—— "
            f"请用配套版本重新编译")
    flags = 读无符号整数(data, 2, "小", 6)
    if flags != 0:
        raise JBCError(
            f"JBC 头部 flags 不为 0（实际 {flags}）—— 这个版本不认这些标志，"
            f"文件可能来自更新的引擎")
    payload_len = 读无符号整数(data, 4, "小", 8)
    reserved = 读无符号整数(data, 4, "小", 12)
    if reserved != 0:
        raise JBCError(
            f"JBC 头部保留字段不为 0（实际 {reserved}）—— 文件损坏或被改过")
    expected = HEADER_LEN + payload_len + CHECKSUM_LEN
    if n != expected:
        raise JBCError(
            f"JBC 长度不符：头部写载荷 {payload_len} 字节（整包应为 {expected} 字节），"
            f"实际文件 {n} 字节 —— 文件被截断或被改过")
    payload = data[HEADER_LEN:HEADER_LEN + payload_len]
    sum_bytes = data[HEADER_LEN + payload_len:]
    if hashlib.sha256(payload).digest() != sum_bytes:
        raise JBCError("JBC 校验和不匹配（文件已损坏）")

    r = _读器(payload)
    常量数 = r.计数("常量池的个数", 1)
    consts = [_读常量(r, i) for i in range(常量数)]
    names = r.串表("名字表")
    kw数 = r.计数("关键字名表的个数", 4)
    kw_names = [r.串表(f"关键字名表第 {i + 1} 组") for i in range(kw数)]
    码数 = r.计数("代码段的个数", 1)
    codes = [_读代码(r, i) for i in range(码数)]
    main = r.i64("入口代码块编号")
    filename = r.串("文件名")
    if r.p != r.end:
        raise JBCError(
            f"JBC 载荷末尾还有 {r.end - r.p} 字节没读完（偏移 {r.p}）"
            f"—— 文件被改过")
    if not codes:
        raise JBCError("字节码里没有任何代码块（文件损坏或被改过）")
    if main < 0 or main >= len(codes):
        raise JBCError(
            f"字节码的入口代码块编号 {main} 越界（一共 {len(codes)} 个代码块）"
            f"—— 文件损坏或被改过")
    return CompiledModule(
        consts=consts, names=names, kw_names=kw_names, codes=codes,
        main=main, filename=filename,
    )
