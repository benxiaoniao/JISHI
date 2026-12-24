# -*- coding: utf-8 -*-
"""基石标准库：字体（M299 glyf / M300 CFF / M342 可变实例）。TrueType 与 CFF 解析 + 光栅化，零依赖。

**为什么需要**：`中文字形数据集` 的第一步「字 → 位图」现在靠 PowerShell + GDI+（全项目唯一
外挂点）。这一站把「解析 + 光栅化」搬进语言本身 —— 于是「用基石做字形数据集」这件事
在命令行里就能闭环（`图像` 负责存取，本模块负责出图）。

## 解析范围（只做这些，别扩）

| 表 | 用途 |
|---|---|
| `head` / `maxp` / `hhea` / `hmtx` | em、ascent/descent/行距、字形数、字形前进 |
| `loca` / `glyf` | TrueType **二次**轮廓（简单 + 复合，含位移与三种缩放） |
| `cmap` | format 4（BMP）+ format 12（增补平面）；format 6 顺带 |
| `fvar` / `gvar` / `avar` / `HVAR` | 可变实例（M342）：wght 轴、glyph 点增量（含 IUP）、轴映射、前进映射 |

M300 补上 **CFF / Type 2 charstring**（`.otf`，思源黑/宋那种 CID 键字体）：
CFF 表结构（Header / Name / Top DICT / String / Global Subrs / CharStrings /
Private + Local Subrs / FDArray + FDSelect / FontMatrix）+ Type 2 算子
（moveto/lineto/curveto 家族 / callsubr / callgsubr / return / endchar / stem /
hintmask / flex 家族）。CFF2 不做。

M342 补上 **可变字体普通实例**：`字体.栅格化(f, 字, 尺寸, {"字重": 400})`（`字形前进`
第三参 `{"字重": …}`、`载入` 选项同），只做 `wght` 轴（`glyf` + `gvar`；含共享/私有
点号、IUP 插值、复合字形组件位移、`avar` 映射；前进优先 `HVAR`、无 HVAR 走 phantom）。
不传 `字重` = 默认实例，行为与 M299 逐字节相同；**不做** CFF2 可变 / hinting / 竖排 / 彩色。

**明确不做**：彩色字体、TrueType hinting（`fpgm`/`prep`/`cvt`；CFF 的 stem/hintmask
**只用来算掩码长度，不真的调坐标**）、字距、竖排、CFF2 可变字体（`gvar` 只做 `wght` 普通实例）。

## 光栅化口径

* **字身框（em 方框）等比映射**到 `尺寸 - 2*边距` 的方块，四周留边距（默认
  `round(尺寸*0.03)`）—— 🔴 **不是**「裁墨迹包围盒再拉满」（那会把「。」放大成圆圈，
  相对大小本身是识别信息）。
* **非零环绕 + 扫描线**，每像素 **4×4 超采样**（17 级灰度）；`抗锯齿=假` 时取像素中心。
* 坐标全用 `f64`（与 Rust 宿主同一个 IEEE 双精度、同一串运算顺序 ⇒ 像素逐字节相同）。
"""


from __future__ import annotations

import math as _math
import struct as _struct

from ..errors import RunFileError, RunTypeError, RunValueError
from ..runtime import jishi_repr, type_name

__all__ = ["打开", "度量", "包含", "字形前进", "栅格化", "载入"]

_ADAM7 = None  # 占位（本模块不用）

#: 轮廓来源（M299 只做 glyf；CFF 在 `打开` 时就明确报错）
_GLYF = "glyf"
_CFF = "cff"


def _ot取整(x: float) -> int:
    """OpenType 的取整（四舍五入到最近整数，.5 向 +∞）：`floor(x + 0.5)`。"""
    return _math.floor(x + 0.5)


def _f2(b, o):
    """F2Dot14（有符号 16 位 / 16384）。"""
    v = (_u8(b, o) << 8) | _u8(b, o + 1)
    return (v - 0x10000 if v & 0x8000 else v) / 16384.0


def _数文本(x) -> str:
    """数字 → 报错文案里的写法（整数值不带 `.0`，两宿主一致）。"""
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float) and _math.isnan(x):
        return "nan"
    if isinstance(x, float) and _math.isfinite(x) and x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return str(x)


# ---------------------------------------------------------------------------
# CFF / Type 2 charstring（M300）：`.otf`（思源黑/宋这类 CID 键字体）的轮廓
# ---------------------------------------------------------------------------
#
# 与 Rust `rust/src/cff.rs` 逐函数镜像。范围：Header / Name / Top DICT / String /
# Global Subrs / CharStrings / Private（含 Local Subrs）/ FDArray + FDSelect / FontMatrix；
# 算子：moveto/lineto/curveto 家族 + callsubr/callgsubr/return/endchar +
# stem/hintmask（**只数数量、跳过掩码**）+ flex 家族。
# 🔴 不做 hinting、不做 `12 x` 的其他算子（遇到明确报错，不静默画错）。


def _u8(b, p):
    return b[p] if p < len(b) else 0


def _u16(b, p):
    return (_u8(b, p) << 8) | _u8(b, p + 1)


def _i16(b, p):
    v = _u16(b, p)
    return v - 0x10000 if v & 0x8000 else v


def _u32(b, p):
    return (_u8(b, p) << 24) | (_u8(b, p + 1) << 16) | (_u8(b, p + 2) << 8) | _u8(b, p + 3)


def _i32(b, p):
    v = _u32(b, p)
    return v - 0x100000000 if v & 0x80000000 else v


def _读index(b, off):
    """INDEX → `([(起点, 长度), …], 表末尾位置)`。"""
    count = _u16(b, off)
    if count == 0:
        return [], off + 2
    osz = _u8(b, off + 2)
    if osz == 0 or osz > 4:
        return [], off + 2
    bp = off + 3
    offs = []
    for i in range(count + 1):
        v = 0
        for k in range(osz):
            v = (v << 8) | _u8(b, bp + i * osz + k)
        offs.append(v)
    base = bp + (count + 1) * osz - 1
    return [(base + offs[i], offs[i + 1] - offs[i]) for i in range(count)], base + offs[count]


def _读dict(b, 起, 长):
    """DICT → `[(算子, [操作数…]), …]`；算子 `12 x` 记成 `1200 + x`。"""
    out = []
    ops = []
    i = 起
    止 = 起 + 长
    while i < 止:
        v = b[i]
        if v <= 21:
            if v == 12:
                out.append((1200 + _u8(b, i + 1), ops)); ops = []
                i += 2
            else:
                out.append((v, ops)); ops = []
                i += 1
        elif v == 28:
            ops.append(_i16(b, i + 1)); i += 3
        elif v == 29:
            val = _u32(b, i + 1)
            ops.append(val - 0x100000000 if val & 0x80000000 else val)
            i += 5
        elif v == 30:
            i += 1
            s = ""
            完 = False
            while i < 止 and not 完:
                byte = b[i]; i += 1
                for nib in (byte >> 4, byte & 15):
                    if nib == 15:
                        完 = True
                        break
                    if nib <= 9:
                        s += "0123456789"[nib]
                    elif nib == 10:
                        s += "."
                    elif nib == 11:
                        s += "E"
                    elif nib == 12:
                        s += "E-"
                    elif nib == 14:
                        s += "-"
            try:
                ops.append(float(s))
            except ValueError:
                ops.append(0.0)
        elif 32 <= v <= 246:
            ops.append(v - 139); i += 1
        elif 247 <= v <= 250:
            ops.append((v - 247) * 256 + _u8(b, i + 1) + 108); i += 2
        elif 251 <= v <= 254:
            ops.append(-(v - 251) * 256 - _u8(b, i + 1) - 108); i += 2
        else:
            ops.append(_i16(b, i + 1) / 65536.0); i += 3
    return out


def _取笔(d, key):
    for k, v in d:
        if k == key:
            return v
    return None


def _取首(d, key, 默认=0.0):
    v = _取笔(d, key)
    return v[0] if v else 默认


class _CFF表:
    """解析好的 CFF 表（只存偏移，不复制字形数据）。"""

    __slots__ = ("charstrings", "gsubrs", "fds", "fdselect", "fontmatrix", "cid")

    @classmethod
    def 解析(cls, 数据: bytes, cff: int) -> "_CFF表":
        if len(数据) < cff + 4:
            raise ValueError("CFF 表被截断了")
        版本 = 数据[cff]
        if 版本 != 1:
            raise ValueError(f"CFF 版本 {版本} 不支持（只做 1）")
        hsz = 数据[cff + 2]
        _names, a = _读index(数据, cff + hsz)
        tops, a = _读index(数据, a)
        _strings, a = _读index(数据, a)
        gsubrs, _a = _读index(数据, a)
        if not tops:
            raise ValueError("CFF 里没有 Top DICT")
        top = _读dict(数据, tops[0][0], tops[0][1])
        cid = _取笔(top, 1230) is not None
        cs_off = _取首(top, 17)
        if cs_off <= 0:
            raise ValueError("CFF 里没有 CharStrings")
        charstrings, _ = _读index(数据, cff + int(cs_off))
        if not charstrings:
            raise ValueError("CFF 的 CharStrings 是空的")
        fm = _取笔(top, 1207)
        fontmatrix = [float(x) for x in fm[:6]] if fm and len(fm) >= 6 else [0.001, 0.0, 0.0, 0.001, 0.0, 0.0]

        f = cls()
        f.charstrings = charstrings
        f.gsubrs = gsubrs
        f.fds = []
        f.fdselect = ("全", 0)
        f.fontmatrix = fontmatrix
        f.cid = cid
        if cid:
            fda = _取首(top, 1236)
            if fda > 0:
                dicts, _ = _读index(数据, cff + int(fda))
                for 起, 长 in dicts:
                    f.fds.append(cls._读private(数据, cff, _读dict(数据, 起, 长)))
            fds_off = _取首(top, 1237)
            if fds_off > 0:
                f.fdselect = cls._读fdselect(数据, cff + int(fds_off))
        else:
            f.fds.append(cls._读private(数据, cff, top))
        if not f.fds:
            f.fds.append({"subrs": [], "defaultWidth": 0.0, "nominalWidth": 0.0})
        return f

    @staticmethod
    def _读private(数据, cff, d):
        priv = _取笔(d, 18)
        if not priv or len(priv) < 2:
            return {"subrs": [], "defaultWidth": 0.0, "nominalWidth": 0.0}
        size, off = int(priv[0]), int(priv[1])
        pd = _读dict(数据, cff + off, size)
        subrs = []
        if 19 in [k for k, _ in pd]:
            s_off = _取首(pd, 19)
            if s_off > 0:
                subrs, _ = _读index(数据, cff + off + int(s_off))
        return {"subrs": subrs,
                "defaultWidth": _取首(pd, 20),
                "nominalWidth": _取首(pd, 21)}

    @staticmethod
    def _读fdselect(数据, s):
        fmt = _u8(数据, s)
        if fmt == 0:
            return ("全", _u8(数据, s + 1))
        if fmt == 3:
            n = _u16(数据, s + 1)
            区 = [(_u16(数据, s + 3 + i * 3), _u8(数据, s + 5 + i * 3)) for i in range(n)]
            return ("区", 区)
        return ("全", 0)

    def fd号(self, gid: int) -> int:
        种类, 值 = self.fdselect
        if 种类 == "全":
            return int(值)
        区 = 值
        for i, (起, fd) in enumerate(区):
            止 = 区[i + 1][0] if i + 1 < len(区) else 0xFFFF
            if 起 <= gid < 止:
                return fd
        return 区[-1][1] if 区 else 0


def _bias(n: int) -> int:
    return 107 if n < 1240 else (1131 if n < 33900 else 32768)


def _type2路径(cff: "_CFF表", 数据: bytes, gid: int):
    """跑一遍 Type 2 → `[(起点, [(段, …)]), …]`（font units，y 向上）。"""
    fd = cff.fds[cff.fd号(gid)] if cff.fds else {"subrs": []}
    gsubrs, lsubrs = cff.gsubrs, fd["subrs"]
    if gid >= len(cff.charstrings):
        raise ValueError(f"字形号 {gid} 超出 CFF 的 CharStrings")
    起0, 长0 = cff.charstrings[gid]

    st = []
    路径们 = []
    当 = []
    状态 = {"x": 0.0, "y": 0.0, "起": (0.0, 0.0), "nstems": 0, "完": False}

    def moveto(dx, dy):
        状态["x"] += dx
        状态["y"] += dy
        if 当:
            路径们.append((状态["起"], list(当)))
            当.clear()
        状态["起"] = (状态["x"], 状态["y"])

    def 曲线(c1x, c1y, c2x, c2y, ex, ey):
        当.append(("c", c1x, c1y, c2x, c2y, ex, ey))
        状态["x"], 状态["y"] = ex, ey

    def 直线(dx, dy):
        状态["x"] += dx
        状态["y"] += dy
        当.append(("l", 状态["x"], 状态["y"]))

    def 数(b, i):
        v = b[i]
        if v == 28:
            return _i16(b, i + 1), i + 3
        if v == 255:
            # Type 2 的 255 是 **32 位** 16.16 定点（1+4 字节，不是 1+2）——
            # 只读 2 字节会把后一半当算子读（思源宋体 41 个字报「不认识的算子 0」）。
            return _i32(b, i + 1) / 65536.0, i + 5
        if 32 <= v <= 246:
            return v - 139, i + 1
        if 247 <= v <= 250:
            return (v - 247) * 256 + b[i + 1] + 108, i + 2
        if 251 <= v <= 254:
            return -(v - 251) * 256 - b[i + 1] - 108, i + 2
        return None, i

    def 跑(code, depth):
        if depth > 12:
            raise ValueError("charstring 的 subr 递归太深（可能是坏字体）")
        i = 0
        n = len(code)
        while i < n and not 状态["完"]:
            v, ni = 数(code, i)
            if v is not None:
                st.append(v); i = ni
                continue
            op = code[i]; i += 1
            op2 = -1
            if op == 12:
                if i >= n:
                    break
                op2 = code[i]; i += 1
            if op in (1, 3, 18, 23):
                状态["nstems"] += len(st) // 2
                st.clear()
            elif op in (19, 20):
                if st:
                    状态["nstems"] += len(st) // 2
                    st.clear()
                i += (状态["nstems"] + 7) // 8
            elif op == 21:
                if len(st) > 2:
                    st.pop(0)
                if len(st) < 2:
                    raise ValueError("rmoveto 参数不够")
                moveto(st[-2], st[-1]); st.clear()
            elif op == 22:
                if len(st) > 1:
                    st.pop(0)
                moveto(st[-1] if st else 0.0, 0.0); st.clear()
            elif op == 4:
                if len(st) > 1:
                    st.pop(0)
                moveto(0.0, st[-1] if st else 0.0); st.clear()
            elif op == 5:
                k = 0
                while k + 1 < len(st):
                    直线(st[k], st[k + 1]); k += 2
                st.clear()
            elif op in (6, 7):
                horiz = op == 6
                for v2 in st:
                    直线(v2, 0.0) if horiz else 直线(0.0, v2)
                    horiz = not horiz
                st.clear()
            elif op == 8:
                k = 0
                while k + 5 < len(st):
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + st[k], y0 + st[k + 1])
                    c2 = (c1[0] + st[k + 2], c1[1] + st[k + 3])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + st[k + 4], c2[1] + st[k + 5])
                    k += 6
                st.clear()
            elif op == 24:
                n2 = len(st); k = 0
                while k + 5 < max(0, n2 - 2):
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + st[k], y0 + st[k + 1])
                    c2 = (c1[0] + st[k + 2], c1[1] + st[k + 3])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + st[k + 4], c2[1] + st[k + 5])
                    k += 6
                if k + 1 < n2:
                    直线(st[k], st[k + 1])
                st.clear()
            elif op == 25:
                n2 = len(st); k = 0
                while k + 1 < max(0, n2 - 6):
                    直线(st[k], st[k + 1]); k += 2
                if k + 5 < n2:
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + st[k], y0 + st[k + 1])
                    c2 = (c1[0] + st[k + 2], c1[1] + st[k + 3])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + st[k + 4], c2[1] + st[k + 5])
                st.clear()
            elif op == 26:
                n2 = len(st); k = 0; dx1 = 0.0
                if n2 % 4 == 1:
                    dx1 = st[0]; k = 1
                while k + 3 < n2:
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + dx1, y0 + st[k])
                    c2 = (c1[0] + st[k + 1], c1[1] + st[k + 2])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0], c2[1] + st[k + 3])
                    dx1 = 0.0; k += 4
                st.clear()
            elif op == 27:
                n2 = len(st); k = 0; dy1 = 0.0
                if n2 % 4 == 1:
                    dy1 = st[0]; k = 1
                while k + 3 < n2:
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + st[k], y0 + dy1)
                    c2 = (c1[0] + st[k + 1], c1[1] + st[k + 2])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + st[k + 3], c2[1])
                    dy1 = 0.0; k += 4
                st.clear()
            elif op in (30, 31):
                n2 = len(st)
                n组 = n2 // 4
                余 = n2 % 4
                horiz = op == 31
                for gi in range(n组):
                    k = gi * 4
                    x0, y0 = 状态["x"], 状态["y"]
                    if horiz:
                        c1 = (x0 + st[k], y0)
                        c2 = (c1[0] + st[k + 1], c1[1] + st[k + 2])
                        ex = c2[0] + st[4 * n组] if (gi == n组 - 1 and 余 == 1) else c2[0]
                        ey = c2[1] + st[k + 3]
                    else:
                        c1 = (x0, y0 + st[k])
                        c2 = (c1[0] + st[k + 1], c1[1] + st[k + 2])
                        ex = c2[0] + st[k + 3]
                        ey = c2[1] + st[4 * n组] if (gi == n组 - 1 and 余 == 1) else c2[1]
                    曲线(c1[0], c1[1], c2[0], c2[1], ex, ey)
                    horiz = not horiz
                st.clear()
            elif op in (10, 29):
                if not st:
                    raise ValueError("callsubr 没有下标")
                sub = int(st.pop())
                arr = lsubrs if op == 10 else gsubrs
                idx = sub + _bias(len(arr))
                if idx < 0 or idx >= len(arr):
                    raise ValueError(f"subr 下标越界（{sub} → {idx}，共 {len(arr)} 个）")
                跑(数据[arr[idx][0]:arr[idx][0] + arr[idx][1]], depth + 1)
            elif op == 11:
                return
            elif op == 14:
                st.clear()
                状态["完"] = True
                return
            elif op == 12:
                s = list(st)
                if op2 == 34:
                    if len(s) < 7:
                        raise ValueError("hflex 参数不够")
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + s[0], y0); c2 = (c1[0] + s[1], c1[1] + s[2])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + s[3], c2[1])
                    e = (状态["x"], 状态["y"])
                    c1 = (e[0] + s[4], e[1]); c2 = (c1[0] + s[5], c1[1] + s[2])
                    曲线(c1[0], c1[1], c2[0], c2[1], c2[0] + s[6], y0)
                elif op2 == 35:
                    if len(s) < 14:
                        raise ValueError("flex 参数不够")
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + s[0], y0 + s[1]); c2 = (x0 + s[2], y0 + s[3])
                    曲线(c1[0], c1[1], c2[0], c2[1], x0 + s[4], y0 + s[5])
                    e = (状态["x"], 状态["y"])
                    c1 = (e[0] + s[6], e[1] + s[7]); c2 = (e[0] + s[8], e[1] + s[9])
                    曲线(c1[0], c1[1], c2[0], c2[1], e[0] + s[10], e[1] + s[11])
                    直线(s[12], s[13])
                elif op2 == 36:
                    if len(s) < 10:
                        raise ValueError("hflex1 参数不够")
                    x0, y0 = 状态["x"], 状态["y"]
                    c1 = (x0 + s[0], y0 + s[1]); c2 = (x0 + s[2], y0 + s[3])
                    曲线(c1[0], c1[1], c2[0], c2[1], x0 + s[4], y0)
                    e = (状态["x"], 状态["y"])
                    c1 = (e[0] + s[5], e[1] + s[6]); c2 = (e[0] + s[7], e[1] + s[8])
                    曲线(c1[0], c1[1], c2[0], c2[1], e[0] + s[9], y0)
                elif op2 == 37:
                    if len(s) < 11:
                        raise ValueError("flex1 参数不够")
                    x0, y0 = 状态["x"], 状态["y"]
                    dx = s[0] + s[2] + s[4] + s[6] + s[8]
                    dy = s[1] + s[3] + s[5] + s[7] + s[9]
                    c1 = (x0 + s[0], y0 + s[1]); c2 = (x0 + s[2], y0 + s[3])
                    曲线(c1[0], c1[1], c2[0], c2[1], x0 + s[4], y0 + s[5])
                    e = (状态["x"], 状态["y"])
                    c1 = (e[0] + s[6], e[1] + s[7]); c2 = (e[0] + s[8], e[1] + s[9])
                    if abs(dx) > abs(dy):
                        曲线(c1[0], c1[1], c2[0], c2[1], e[0] + s[10], y0)
                    else:
                        曲线(c1[0], c1[1], c2[0], c2[1], x0, e[1] + s[10])
                else:
                    raise ValueError(f"不支持的 Type 2 算子 12 {op2}（算术/逻辑算子这一版不做）")
                st.clear()
            else:
                raise ValueError(f"不认识的 Type 2 算子 {op}")

    跑(数据[起0:起0 + 长0], 0)
    if 当:
        路径们.append((状态["起"], list(当)))
    return 路径们


class _点:
    """一个字形点：`连=True` 在曲线上，否则是二次贝塞尔的控制点。"""

    __slots__ = ("x", "y", "连")

    def __init__(self, x, y, 连):
        self.x = x
        self.y = y
        self.连 = 连


class _字体:
    """解析好的字体（`打开` 的返回值就是它包在一个句柄里）。"""

    __slots__ = ("数据", "表", "em", "字形数", "ascent", "descent", "行距",
                 "hmetrics", "长loca", "轮廓", "cff", "_cmap4", "_cmap6", "_cmap12",
                 "fvar轴们", "avar图", "gvar信息", "hvar信息")

    # -- 基础读取 -----------------------------------------------------------
    def _u16(self, o):
        b = self.数据
        return (b[o] << 8) | b[o + 1]

    def _i16(self, o):
        v = self._u16(o)
        return v - 0x10000 if v & 0x8000 else v

    def _u32(self, o):
        b = self.数据
        return (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]

    # -- 打开 ---------------------------------------------------------------
    @classmethod
    def 打开(cls, 数据: bytes, 标签: str) -> "_字体":
        if len(数据) < 12:
            raise ValueError(f"「{标签}」不是字体文件（太短了）")
        版本 = int.from_bytes(数据[0:4], "big")
        表数 = int.from_bytes(数据[4:6], "big")
        if 版本 == 0x74746366:
            raise ValueError(f"「{标签}」是字体集合（.ttc），请用其中一个单独的 .ttf/.otf")
        if 版本 not in (0x00010000, 0x4F54544F):
            raise ValueError(f"「{标签}」不是 TrueType/OpenType 字体（文件头不对）")
        表 = {}
        for i in range(表数):
            o = 12 + i * 16
            if o + 16 > len(数据):
                raise ValueError(f"「{标签}」的表目录被截断了")
            tag = bytes(数据[o:o + 4])
            off = int.from_bytes(数据[o + 8:o + 12], "big")
            ln = int.from_bytes(数据[o + 12:o + 16], "big")
            if off + ln > len(数据):
                raise ValueError(
                    f"「{标签}」的表 {tag.decode('latin-1')} 越界"
                    f"（偏移 {off} + 长度 {ln} > 文件 {len(数据)} 字节）")
            表[tag] = (off, ln)
        for 必需, 说明 in ((b"head", "head"), (b"maxp", "maxp"), (b"hhea", "hhea")):
            if 必需 not in 表:
                if 必需 == b"head":
                    raise ValueError(f"「{标签}」缺少 head 表，不是可用的 TrueType 字体")
                raise ValueError(f"「{标签}」缺少 {说明} 表")
        f = cls()
        f.数据 = 数据
        f.表 = 表
        head = 表[b"head"][0]
        maxp = 表[b"maxp"][0]
        hhea = 表[b"hhea"][0]
        f.em = int.from_bytes(数据[head + 18:head + 20], "big")
        if f.em == 0:
            raise ValueError(f"「{标签}」的 unitsPerEm 是 0，不合法")
        f.长loca = int.from_bytes(数据[head + 50:head + 52], "big", signed=True) == 1
        if b"glyf" in 表 and b"loca" in 表:
            f.轮廓 = _GLYF
        elif b"CFF " in 表 or b"CFF2" in 表:
            f.轮廓 = _CFF
        else:
            raise ValueError(f"「{标签}」既没有 glyf 也没有 CFF 轮廓表，不支持的字体")
        if f.轮廓 == _CFF:
            f.cff = _CFF表.解析(数据, 表[b"CFF "][0] if b"CFF " in 表 else 0)
        else:
            f.cff = None
        f._cmap4 = f._cmap6 = f._cmap12 = None
        if b"cmap" in 表:
            c = 表[b"cmap"][0]
            n = int.from_bytes(数据[c + 2:c + 4], "big")
            for i in range(n):
                o = c + 4 + i * 8
                pid = int.from_bytes(数据[o:o + 2], "big")
                eid = int.from_bytes(数据[o + 2:o + 4], "big")
                sub = c + int.from_bytes(数据[o + 4:o + 8], "big")
                格式 = int.from_bytes(数据[sub:sub + 2], "big")
                if 格式 == 12 and (pid, eid) in ((3, 10), (0, 4)):
                    f._cmap12 = sub
                elif 格式 == 4 and (pid, eid) in ((3, 1), (0, 3)):
                    f._cmap4 = sub
                elif 格式 == 6 and (pid, eid) in ((3, 1), (0, 3)):
                    f._cmap6 = sub
        if f._cmap4 is None and f._cmap6 is None and f._cmap12 is None:
            raise ValueError(f"「{标签}」没有可用的 cmap（需要 format 4 或 12）")
        f.字形数 = int.from_bytes(数据[maxp + 4:maxp + 6], "big")
        f.ascent = int.from_bytes(数据[hhea + 4:hhea + 6], "big", signed=True)
        f.descent = int.from_bytes(数据[hhea + 6:hhea + 8], "big", signed=True)
        f.行距 = int.from_bytes(数据[hhea + 8:hhea + 10], "big", signed=True)
        f.hmetrics = int.from_bytes(数据[hhea + 34:hhea + 36], "big")
        f._读可变表()
        return f

    # -- cmap ---------------------------------------------------------------
    def 字形号(self, 字: str) -> int:
        cp = ord(字)
        if self._cmap12 is not None:
            g = self._查12(self._cmap12, cp)
            if g:
                return g
        if cp <= 0xFFFF:
            if self._cmap4 is not None:
                return self._查4(self._cmap4, cp)
            if self._cmap6 is not None:
                return self._查6(self._cmap6, cp)
        return 0

    def _查12(self, sub, cp):
        b = self.数据
        n = self._u32(sub + 12)
        lo, hi = 0, n
        while lo < hi:
            mid = (lo + hi) // 2
            o = sub + 16 + mid * 12
            s = self._u32(o)
            e = self._u32(o + 4)
            if cp < s:
                hi = mid
            elif cp > e:
                lo = mid + 1
            else:
                g = self._u32(o + 8) + (cp - s)
                return 0 if g == 0 else g
        return 0

    def _查4(self, sub, cp):
        u16, i16 = self._u16, self._i16
        segx2 = u16(sub + 6)
        seg = segx2 // 2
        末端 = sub + 14
        起点 = 末端 + segx2 + 2
        差值 = 起点 + segx2
        范围 = 差值 + segx2
        i = 0
        while i < seg:
            if u16(末端 + i * 2) >= cp:
                break
            i += 1
        if i >= seg:
            return 0
        s = u16(起点 + i * 2)
        if cp < s:
            return 0
        delta = i16(差值 + i * 2) & 0xFFFF
        ro = u16(范围 + i * 2)
        if ro == 0:
            return (cp + delta) & 0xFFFF
        址 = 范围 + i * 2 + ro + (cp - s) * 2
        g = u16(址)
        return 0 if g == 0 else (g + delta) & 0xFFFF

    def _查6(self, sub, cp):
        u16 = self._u16
        first = u16(sub + 6)
        count = u16(sub + 8)
        if cp < first or cp >= first + count:
            return 0
        return u16(sub + 10 + (cp - first) * 2)

    # -- 前进 ---------------------------------------------------------------
    def 前进(self, gid: int, 坐标们=None) -> int:
        if b"hmtx" not in self.表:
            基 = 0
        else:
            off = self.表[b"hmtx"][0]
            if self.hmetrics == 0:
                i = 0
            elif gid < self.hmetrics:
                i = gid
            else:
                i = self.hmetrics - 1
            基 = self._u16(off + i * 4)
        if 坐标们 is None:
            return 基
        if self.hvar信息 is not None:
            return _ot取整(基 + self._hvar增量(gid, 坐标们))
        if self.gvar信息 is not None:
            # 没有 HVAR：前进增量在 gvar 的 phantom point[1].x 上
            n = self._字形点数(gid)
            if n is not None:
                dxs, _dys = self._gvar增量(gid, [0.0] * n, [0.0] * n, None, True, 坐标们)
                if n + 1 < len(dxs):
                    return _ot取整(基 + dxs[n + 1])
        return 基

    # -- 可变字体（M342：fvar / gvar / avar / HVAR）--------------------------
    def _读可变表(self):
        b = self.数据
        self.fvar轴们 = None
        self.avar图 = []
        self.gvar信息 = None
        self.hvar信息 = None
        if b"fvar" not in self.表:
            return
        off, ln = self.表[b"fvar"]
        if ln < 16:
            raise ValueError("fvar 表被截断了")
        _maj, _min, axoff, _res, acount, asz, _ic, _isz = _struct.unpack_from(">HHHHHHHH", b, off)
        if axoff < 16 or asz < 20 or off + axoff + acount * asz > len(b):
            raise ValueError("fvar 表的轴记录不合法")
        轴们 = []
        for i in range(acount):
            q = off + axoff + i * asz
            tag_b = bytes(b[q:q + 4])
            try:
                tag = tag_b.decode("ascii")
            except UnicodeDecodeError:
                tag = tag_b.decode("latin-1")
            mn = _i32(b, q + 4) / 65536.0
            df = _i32(b, q + 8) / 65536.0
            mx = _i32(b, q + 12) / 65536.0
            if not (mn <= df <= mx):
                raise ValueError(
                    f"fvar 轴「{tag}」的取值不合法（最小 {_数文本(mn)} / 默认 {_数文本(df)} / 最大 {_数文本(mx)}）")
            轴们.append((tag, mn, df, mx))
        self.fvar轴们 = 轴们
        if b"avar" in self.表:
            aoff, alen = self.表[b"avar"]
            if alen >= 8:
                _amaj, _amin, _ares, ac = _struct.unpack_from(">HHHH", b, aoff)
                q = aoff + 8
                maps = []
                for _i in range(ac):
                    if q + 2 > aoff + alen:
                        raise ValueError("avar 表被截断了")
                    cnt = _u16(b, q)
                    q += 2
                    if q + cnt * 4 > aoff + alen:
                        raise ValueError("avar 表被截断了")
                    ps = []
                    for j in range(cnt):
                        ps.append((_f2(b, q + j * 4), _f2(b, q + j * 4 + 2)))
                    maps.append(ps)
                    q += cnt * 4
                if ac == len(轴们):
                    self.avar图 = maps
        if b"gvar" in self.表:
            goff, glen = self.表[b"gvar"]
            if glen < 20:
                raise ValueError("gvar 表被截断了")
            _gmaj, _gmin, axc, stc, sto, gc, flags, gvdo = _struct.unpack_from(">HHHHIHHI", b, goff)
            if axc != len(轴们):
                raise ValueError("gvar 的轴数与 fvar 不一致")
            offsize = 4 if (flags & 1) else 2
            if goff + 20 + (gc + 1) * offsize > len(b):
                raise ValueError("gvar 表的偏移表被截断了")
            self.gvar信息 = {
                "off": goff, "axc": axc, "stc": stc, "sto": sto,
                "gc": gc, "offsize": offsize, "gvdo": gvdo, "len": glen,
            }
        if b"HVAR" in self.表:
            hoff, hlen = self.表[b"HVAR"]
            if hlen < 20:
                raise ValueError("HVAR 表被截断了")
            _hmaj, _hmin, ivs_off, awm_off, _lsb, _rsb = _struct.unpack_from(">HHIIII", b, hoff)
            if ivs_off <= 0 or ivs_off + 8 > hlen:
                raise ValueError("HVAR 表被截断了")
            ivs = hoff + ivs_off
            fmt = _u16(b, ivs)
            if fmt != 1:
                raise ValueError("HVAR 的 ItemVariationStore 格式不支持")
            rlo = self._u32(ivs + 2)
            dcnt = _u16(b, ivs + 6)
            rl = ivs + rlo
            if rl + 4 > hoff + hlen:
                raise ValueError("HVAR 表被截断了")
            ac = _u16(b, rl)
            rc = _u16(b, rl + 2)
            if rl + 4 + rc * ac * 6 > hoff + hlen:
                raise ValueError("HVAR 表被截断了")
            区们 = []
            for r in range(rc):
                q = rl + 4 + r * ac * 6
                区们.append([
                    (_f2(b, q + a * 6), _f2(b, q + a * 6 + 2), _f2(b, q + a * 6 + 4))
                    for a in range(ac)
                ])
            块们 = []
            for k in range(dcnt):
                do = self._u32(ivs + 8 + k * 4)
                dq = ivs + do
                if dq + 6 > hoff + hlen:
                    raise ValueError("HVAR 表被截断了")
                items = _u16(b, dq)
                wdc = _u16(b, dq + 2)
                ric = _u16(b, dq + 4)
                if dq + 6 + ric * 2 > hoff + hlen:
                    raise ValueError("HVAR 表被截断了")
                ris = [_u16(b, dq + 6 + j * 2) for j in range(ric)]
                start = dq + 6 + ric * 2
                longw = bool(wdc & 0x8000)
                wc = wdc & 0x7FFF
                if wc > ric:
                    raise ValueError("HVAR 的 wordDeltaCount 不合法")
                row = (wc * 4 + (ric - wc) * 2) if longw else (wc * 2 + (ric - wc))
                if start + items * row > hoff + hlen:
                    raise ValueError("HVAR 表被截断了")
                块们.append({"items": items, "long": longw, "wc": wc,
                            "ris": ris, "start": start, "row": row})
            amap = None
            if awm_off:
                q = hoff + awm_off
                if q + 4 > hoff + hlen:
                    raise ValueError("HVAR 表被截断了")
                afmt = b[q]
                ef = b[q + 1]
                if afmt == 0:
                    mc = _u16(b, q + 2)
                    q += 4
                elif afmt == 1:
                    if q + 6 > hoff + hlen:
                        raise ValueError("HVAR 表被截断了")
                    mc = self._u32(q + 2)
                    q += 6
                else:
                    raise ValueError("HVAR 的 DeltaSetIndexMap 格式不支持")
                esz = ((ef & 0x30) >> 4) + 1
                inside = (ef & 0x0F) + 1
                if q + mc * esz > hoff + hlen:
                    raise ValueError("HVAR 表被截断了")
                amap = {"mc": mc, "q": q, "esz": esz, "inside": inside}
            self.hvar信息 = {"ac": ac, "区们": 区们, "块们": 块们, "amap": amap}

    def _wght轴(self):
        if self.fvar轴们 is None:
            return None
        for a in self.fvar轴们:
            if a[0] == "wght":
                return a
        return None

    def _实例坐标(self, 字重: float):
        """用户字重 → 各轴归一化坐标（已过 avar）；只认 wght，其余轴取默认 0。"""
        轴们 = self.fvar轴们
        widx = -1
        for i, a in enumerate(轴们):
            if a[0] == "wght":
                widx = i
                break
        if widx < 0:
            raise ValueError("这个可变字体没有 wght 轴")
        mn, df, mx = 轴们[widx][1], 轴们[widx][2], 轴们[widx][3]
        v = float(字重)
        if v < df:
            n = (v - df) / (df - mn)
        elif v > df:
            n = (v - df) / (mx - df)
        else:
            n = 0.0
        坐标们 = [0.0] * len(轴们)
        坐标们[widx] = n
        for i in range(len(坐标们)):
            m = self.avar图[i] if i < len(self.avar图) else None
            if m:
                坐标们[i] = _avar映(m, 坐标们[i])
        return 坐标们

    def _hvar增量(self, gid: int, 坐标们) -> float:
        h = self.hvar信息
        outer, inner = 0, gid
        amap = h["amap"]
        if amap is not None and amap["mc"] > 0:
            idx = gid if gid < amap["mc"] else amap["mc"] - 1
            q = amap["q"] + idx * amap["esz"]
            b = self.数据
            val = 0
            for k in range(amap["esz"]):
                val = (val << 8) | b[q + k]
            inner = val & ((1 << amap["inside"]) - 1)
            outer = val >> amap["inside"]
        if outer >= len(h["块们"]):
            return 0.0
        d = h["块们"][outer]
        if inner >= d["items"]:
            return 0.0
        b = self.数据
        pos = d["start"] + inner * d["row"]
        total = 0.0
        for c, ri in enumerate(d["ris"]):
            if d["long"]:
                if c < d["wc"]:
                    val = _i32(b, pos)
                    pos += 4
                else:
                    val = _i16(b, pos)
                    pos += 2
            else:
                if c < d["wc"]:
                    val = _i16(b, pos)
                    pos += 2
                else:
                    v = b[pos]
                    val = v - 256 if v >= 128 else v
                    pos += 1
            if ri >= len(h["区们"]):
                continue
            sc = _区域标量(h["区们"][ri], 坐标们)
            if sc != 0.0:
                total += val * sc
        return total

    def _字形点数(self, gid: int):
        """字形本身的点数（不含 4 个 phantom）：空字形 0；复合字形 = 组件数。"""
        界 = self._字形区间(gid)
        if 界 is None:
            return 0
        起, 止 = 界
        n = self._i16(起)
        if n >= 0:
            if n == 0:
                return 0
            return self._u16(起 + 10 + (n - 1) * 2) + 1
        p = 起 + 10
        cnt = 0
        while p + 4 <= 止:
            f = self._u16(p)
            p += 4
            p += 4 if f & 0x0001 else 2
            if f & 0x0008:
                p += 2
            elif f & 0x0040:
                p += 4
            elif f & 0x0080:
                p += 8
            cnt += 1
            if f & 0x0020 == 0:
                break
        return cnt

    def _gvar增量(self, gid, 原x, 原y, 端们, 复合, 坐标们):
        """gvar 对 `gid` 的点增量（含 4 个 phantom 点位置）；返回 `(dx列表, dy列表)`。"""
        信息 = self.gvar信息
        n0 = len(原x)
        总 = n0 + 4
        dx = [0.0] * 总
        dy = [0.0] * 总
        if 信息 is None or gid >= 信息["gc"]:
            return dx, dy
        b = self.数据
        goff = 信息["off"]
        if 信息["offsize"] == 4:
            a = self._u32(goff + 20 + gid * 4)
            z = self._u32(goff + 20 + gid * 4 + 4)
        else:
            a = self._u16(goff + 20 + gid * 2) * 2
            z = self._u16(goff + 20 + gid * 2 + 2) * 2
        if z <= a or z - a < 4:
            return dx, dy
        起 = goff + 信息["gvdo"] + a
        止 = goff + 信息["gvdo"] + z
        if 止 > len(b):
            止 = len(b)
        tvc = self._u16(起)
        元数 = tvc & 0x0FFF
        共享点 = (tvc & 0x8000) != 0
        数据起 = self._u16(起 + 2)
        if 数据起 < 4 or 起 + 数据起 > 止:
            raise ValueError("gvar 的数据偏移不合法")
        axc = 信息["axc"]
        p = 起 + 4
        头止 = 起 + 数据起
        元们 = []
        for _k in range(元数):
            if p + 4 > 头止:
                raise ValueError("gvar 的元组头被截断了")
            vsize = self._u16(p)
            ti = self._u16(p + 2)
            p += 4
            if ti & 0x8000:
                if p + 2 * axc > 头止:
                    raise ValueError("gvar 的元组头被截断了")
                peak = [_f2(b, p + j * 2) for j in range(axc)]
                p += 2 * axc
            else:
                idx = ti & 0x0FFF
                if idx >= 信息["stc"]:
                    raise ValueError("gvar 引用了不存在的共享元组")
                sq = goff + 信息["sto"] + idx * 2 * axc
                peak = [_f2(b, sq + j * 2) for j in range(axc)]
            if ti & 0x4000:
                if p + 4 * axc > 头止:
                    raise ValueError("gvar 的元组头被截断了")
                lo = [_f2(b, p + j * 2) for j in range(axc)]
                hi = [_f2(b, p + 2 * axc + j * 2) for j in range(axc)]
                p += 4 * axc
            else:
                lo = [min(0.0, x) for x in peak]
                hi = [max(0.0, x) for x in peak]
            元们.append((vsize, ti, lo, peak, hi))
        q = 起 + 数据起

        def 读点列(qq):
            if qq >= 止:
                raise ValueError("gvar 的点号被截断了")
            b0 = b[qq]
            qq += 1
            总数 = b0
            if b0 & 0x80:
                if qq >= 止:
                    raise ValueError("gvar 的点号被截断了")
                总数 = ((b0 & 0x7F) << 8) | b[qq]
                qq += 1
            if 总数 == 0:
                return None, qq
            pts = []
            while len(pts) < 总数:
                if qq >= 止:
                    raise ValueError("gvar 的点号被截断了")
                hdr = b[qq]
                qq += 1
                n = (hdr & 0x7F) + 1
                字 = bool(hdr & 0x80)
                if len(pts) + n > 总数:
                    raise ValueError("gvar 的点号不合法")
                for _i in range(n):
                    if 字:
                        if qq + 2 > 止:
                            raise ValueError("gvar 的点号被截断了")
                        v = (b[qq] << 8) | b[qq + 1]
                        qq += 2
                    else:
                        if qq >= 止:
                            raise ValueError("gvar 的点号被截断了")
                        v = b[qq]
                        qq += 1
                    pts.append(v)
            出 = []
            cur = 0
            for v in pts:
                cur += v
                出.append(cur)
            return 出, qq

        def 读增量列(qq, n):
            出 = []
            while len(出) < n:
                if qq >= 止:
                    raise ValueError("gvar 的增量数据被截断了")
                ctl = b[qq]
                qq += 1
                cnt = (ctl & 0x3F) + 1
                种 = ctl & 0xC0
                if len(出) + cnt > n:
                    raise ValueError("gvar 的增量数据不合法")
                if 种 == 0x80:
                    出.extend([0] * cnt)
                elif 种 == 0x40:
                    if qq + cnt * 2 > 止:
                        raise ValueError("gvar 的增量数据被截断了")
                    for _j in range(cnt):
                        v = (b[qq] << 8) | b[qq + 1]
                        qq += 2
                        if v & 0x8000:
                            v -= 0x10000
                        出.append(v)
                elif 种 == 0xC0:
                    if qq + cnt * 4 > 止:
                        raise ValueError("gvar 的增量数据被截断了")
                    for _j in range(cnt):
                        v = (b[qq] << 24) | (b[qq + 1] << 16) | (b[qq + 2] << 8) | b[qq + 3]
                        qq += 4
                        if v & 0x80000000:
                            v -= 0x100000000
                        出.append(v)
                else:
                    if qq + cnt > 止:
                        raise ValueError("gvar 的增量数据被截断了")
                    for _j in range(cnt):
                        v = b[qq]
                        qq += 1
                        if v >= 128:
                            v -= 256
                        出.append(v)
            return 出, qq

        共享列 = None
        if 共享点:
            共享列, q = 读点列(q)

        已触 = [False] * 总
        for (vsize, ti, lo, peak, hi) in 元们:
            tq0 = q
            if ti & 0x2000:
                列, tq = 读点列(q)
            else:
                列 = 共享列
                tq = q
            npt = 总 if 列 is None else len(列)
            xd, tq = 读增量列(tq, npt)
            yd, tq = 读增量列(tq, npt)
            q = tq0 + vsize
            if q > 止:
                raise ValueError("gvar 的元组数据越界")
            sc = _区域标量(list(zip(lo, peak, hi)), 坐标们)
            if sc == 0.0:
                continue
            if 列 is None:
                for i in range(总):
                    dx[i] += xd[i] * sc
                    dy[i] += yd[i] * sc
                    已触[i] = True
            else:
                for j, pi in enumerate(列):
                    if 0 <= pi < 总:
                        dx[pi] += xd[j] * sc
                        dy[pi] += yd[j] * sc
                        已触[pi] = True

        if not 复合:
            start = 0
            for k in range(len(端们)):
                end = 端们[k]
                if end < start or end >= n0:
                    break
                inds = [i for i in range(start, end + 1) if 已触[i]]
                if inds:
                    if len(inds) == 1:
                        di = inds[0]
                        for i in range(start, end + 1):
                            if not 已触[i]:
                                dx[i] = dx[di]
                                dy[i] = dy[di]
                    else:
                        解法 = []
                        m = len(inds)
                        for a_i in range(m):
                            p_i = inds[a_i]
                            q_i = inds[(a_i + 1) % m]
                            if p_i < q_i:
                                rng = range(p_i + 1, q_i)
                            else:
                                rng = list(range(p_i + 1, end + 1)) + list(range(start, q_i))
                            for i in rng:
                                if not 已触[i]:
                                    dx[i] = _iup插(原x, dx, i, p_i, q_i)
                                    dy[i] = _iup插(原y, dy, i, p_i, q_i)
                start = end + 1
        return dx, dy

    # -- 轮廓 ---------------------------------------------------------------
    def _字形区间(self, gid):
        if b"loca" not in self.表 or b"glyf" not in self.表:
            return None
        loca = self.表[b"loca"][0]
        glyf, glyf_len = self.表[b"glyf"]
        b = self.数据
        if self.长loca:
            a = self._u32(loca + gid * 4)
            z = self._u32(loca + gid * 4 + 4)
        else:
            a = self._u16(loca + gid * 2) * 2
            z = self._u16(loca + gid * 2 + 2) * 2
        if z <= a:
            return None
        if a > glyf_len:
            return None
        return glyf + a, glyf + min(z, glyf_len)

    def 路径们(self, gid: int, 坐标们=None):
        """通用路径：glyf 走二次贝塞尔、CFF 走三次（光栅化只用这一个入口）。"""
        if self.轮廓 == _GLYF:
            return _glyf路径(self.轮廓们(gid, 坐标们))
        if 坐标们 is not None:
            raise ValueError("这个字体是 CFF 轮廓，不支持可变实例（只做 glyf + gvar）")
        if self.cff is None:
            raise ValueError("这个字体标着 CFF，却没解出 CFF 表")
        return _type2路径(self.cff, self.数据, gid)

    def 轮廓们(self, gid: int, 坐标们=None):
        """取一个字形的轮廓（复合递归展开）：`[[_点, …], …]`。"""
        出 = []
        self._收轮廓(gid, 0, 0.0, 0.0, 出, None, 坐标们)
        return 出

    def _收轮廓(self, gid, 深度, 平移x, 平移y, 出, 变换, 坐标们=None):
        if 深度 > 8:
            raise ValueError("字形的复合嵌套太深（可能是坏字体）")
        变 = 变换 if 变换 is not None else [1.0, 0.0, 0.0, 1.0, 平移x, 平移y]
        界 = self._字形区间(gid)
        if 界 is None:
            return
        起, 止 = 界
        b = self.数据
        u16, i16 = self._u16, self._i16
        轮廓数 = i16(起)
        if 轮廓数 >= 0:
            n = 轮廓数
            末端们 = 起 + 10
            p = 末端们 + n * 2
            指令长 = u16(p)
            p += 2 + 指令长
            点数 = 0 if n == 0 else u16(末端们 + (n - 1) * 2) + 1
            flags = []
            while len(flags) < 点数 and p < 止:
                f = b[p]
                p += 1
                flags.append(f)
                if f & 0x08:
                    rep = b[p]
                    p += 1
                    flags.extend([f] * rep)
            xs = []
            x = 0
            for f in flags[:点数]:
                if f & 0x02:
                    d = b[p]
                    p += 1
                    x += d if f & 0x10 else -d
                elif not (f & 0x10):
                    x += i16(p)
                    p += 2
                xs.append(x)
            ys = []
            y = 0
            for f in flags[:点数]:
                if f & 0x04:
                    d = b[p]
                    p += 1
                    y += d if f & 0x20 else -d
                elif not (f & 0x20):
                    y += i16(p)
                    p += 2
                ys.append(y)
            if 坐标们 is not None and self.gvar信息 is not None and 点数 > 0:
                端们 = [u16(末端们 + k * 2) for k in range(n)]
                dxs, dys = self._gvar增量(
                    gid, [float(v) for v in xs], [float(v) for v in ys], 端们, False, 坐标们)
                xs2 = []
                ys2 = []
                for i in range(点数):
                    xs2.append(float(xs[i]) + dxs[i])
                    ys2.append(float(ys[i]) + dys[i])
                xs, ys = xs2, ys2
            起i = 0
            for k in range(n):
                末 = u16(末端们 + k * 2)
                段 = []
                for i in range(起i, 末 + 1):
                    if i >= 点数:
                        break
                    fx, fy = float(xs[i]), float(ys[i])
                    段.append(_点(变[0] * fx + 变[2] * fy + 变[4],
                                  变[1] * fx + 变[3] * fy + 变[5],
                                  (flags[i] & 0x01) != 0))
                if 段:
                    出.append(段)
                起i = 末 + 1
        else:
            p = 起 + 10
            组件们 = []
            while True:
                if p + 4 > 止:
                    break
                f = u16(p)
                gi = u16(p + 2)
                p += 4
                if f & 0x0001:
                    a1 = float(i16(p))
                    a2 = float(i16(p + 2))
                    p += 4
                else:
                    a1 = float(_signed8(b[p]))
                    a2 = float(_signed8(b[p + 1]))
                    p += 2
                m = [1.0, 0.0, 0.0, 1.0]
                if f & 0x0008:
                    s = i16(p) / 16384.0
                    p += 2
                    m = [s, 0.0, 0.0, s]
                elif f & 0x0040:
                    sx = i16(p) / 16384.0
                    sy = i16(p + 2) / 16384.0
                    p += 4
                    m = [sx, 0.0, 0.0, sy]
                elif f & 0x0080:
                    a = i16(p) / 16384.0
                    bb = i16(p + 2) / 16384.0
                    c = i16(p + 4) / 16384.0
                    d = i16(p + 6) / 16384.0
                    p += 8
                    m = [a, bb, c, d]
                if f & 0x0002:
                    tx, ty = a1, a2      # ARGS_ARE_XY_VALUES：参数就是位移
                else:
                    tx, ty = 0.0, 0.0    # 点对齐（罕见）：忽略位移，只保留缩放
                组件们.append((f, gi, tx, ty, m))
                if f & 0x0020 == 0:
                    break
            if 坐标们 is not None and self.gvar信息 is not None and 组件们:
                ncomp = len(组件们)
                dxs, dys = self._gvar增量(
                    gid, [0.0] * ncomp, [0.0] * ncomp, None, True, 坐标们)
                新 = []
                for ci, (f, gi, tx, ty, m) in enumerate(组件们):
                    if f & 0x0002:
                        tx = tx + dxs[ci]
                        ty = ty + dys[ci]
                    新.append((f, gi, tx, ty, m))
                组件们 = 新
            for (f, gi, tx, ty, m) in 组件们:
                局部 = [
                    变[0] * m[0] + 变[2] * m[1],
                    变[1] * m[0] + 变[3] * m[1],
                    变[0] * m[2] + 变[2] * m[3],
                    变[1] * m[2] + 变[3] * m[3],
                    变[0] * tx + 变[2] * ty + 变[4],
                    变[1] * tx + 变[3] * ty + 变[5],
                ]
                self._收轮廓(gi, 深度 + 1, 0.0, 0.0, 出, 局部, 坐标们)


def _signed8(v: int) -> int:
    return v - 256 if v >= 128 else v


# ---------------------------------------------------------------------------
# 可变字体帮手（M342）
# ---------------------------------------------------------------------------

def _avar映(图, n: float) -> float:
    """avar 的分段线性映射（`图` = [(from, to), …]，按 from 递增）。"""
    if not 图:
        return n
    if n <= 图[0][0]:
        return 图[0][1]
    if n >= 图[-1][0]:
        return 图[-1][1]
    for i in range(len(图) - 1):
        a0, t0 = 图[i]
        a1, t1 = 图[i + 1]
        if n <= a1:
            if a1 == a0:
                return t1
            t = (n - a0) / (a1 - a0)
            return t0 + t * (t1 - t0)
    return 图[-1][1]


def _区域标量(区, 坐标们) -> float:
    """一个 variation region 在给定归一化坐标上的标量（OpenType 口径）。"""
    sc = 1.0
    for ai in range(len(区)):
        lo, pk, hi = 区[ai]
        if pk == 0.0:
            continue
        if lo > pk or pk > hi:
            continue
        if lo < 0.0 and hi > 0.0:
            continue
        v = 坐标们[ai] if ai < len(坐标们) else 0.0
        if v == pk:
            continue
        if v <= lo or hi <= v:
            return 0.0
        if v < pk:
            sc *= (v - lo) / (pk - lo)
        else:
            sc *= (v - hi) / (pk - hi)
    return sc


def _iup插(原, 增量, i: int, p: int, q: int) -> float:
    """IUP：单个未触点在前后两个已触点之间插值（与 fontTools `iup_segment` 同式）。"""
    x1, x2 = 原[p], 原[q]
    d1, d2 = 增量[p], 增量[q]
    if x1 == x2:
        return d1 if d1 == d2 else 0.0
    if x1 > x2:
        x1, x2 = x2, x1
        d1, d2 = d2, d1
    scale = (d2 - d1) / (x2 - x1)
    x = 原[i]
    if x <= x1:
        return d1
    if x >= x2:
        return d2
    nudge = (x - x1) * scale
    return d1 + nudge


# ---------------------------------------------------------------------------
# 摊平 + 光栅化（与 Rust `font.rs` 同一套算法）
# ---------------------------------------------------------------------------

def _glyf路径(轮廓们):
    """glyf 的二次轮廓点列 → 通用路径 `[(起点, [(段, …)])]`（font units）。"""
    出 = []
    for 段 in 轮廓们:
        if not 段:
            continue
        点们 = []
        n0 = len(段)
        for i in range(n0):
            当 = 段[i]
            下 = 段[(i + 1) % n0]
            点们.append(当)
            if not 当.连 and not 下.连:
                点们.append(_点((当.x + 下.x) / 2.0, (当.y + 下.y) / 2.0, True))
        起点i = next((i for i, p in enumerate(点们) if p.连), None)
        if 起点i is not None:
            点们 = 点们[起点i:] + 点们[:起点i]
        else:
            a, z = 点们[0], 点们[-1]
            点们 = [_点((a.x + z.x) / 2.0, (a.y + z.y) / 2.0, True)] + 点们
        n = len(点们)
        段们 = []
        i = 1
        while i <= n:
            p = 点们[i % n]
            if p.连:
                段们.append(("l", p.x, p.y))
                i += 1
            else:
                终 = 点们[(i + 1) % n]
                段们.append(("q", p.x, p.y, 终.x, 终.y))
                i += 2
        出.append(((点们[0].x, 点们[0].y), 段们))
    return 出


def _摊平路径(路径们, em: float, 边: float, 边距: float, 容差: float):
    """路径 → 设备坐标折线（二次/三次贝塞尔都按**弦高**自适应分割）。"""
    比 = 边 / em

    def 换(x, y):
        return (边距 + x * 比, 边距 + (em - y) * 比)

    出 = []
    for 起, 段们 in 路径们:
        p0 = 换(起[0], 起[1])
        折线 = [p0]
        cur = p0
        for 段 in 段们:
            种 = 段[0]
            if 种 == "l":
                q = 换(段[1], 段[2])
                折线.append(q)
                cur = q
            elif 种 == "q":
                _, cx, cy, x, y = 段
                控 = 换(cx, cy)
                终 = 换(x, y)
                dx = cur[0] - 2.0 * 控[0] + 终[0]
                dy = cur[1] - 2.0 * 控[1] + 终[1]
                d = (dx * dx + dy * dy) ** 0.5
                段数 = max(1, min(64, _math.ceil((d / max(4.0 * 容差, 1e-9)) ** 0.5)))
                for k in range(1, 段数 + 1):
                    t = k / 段数
                    u = 1.0 - t
                    折线.append((u * u * cur[0] + 2.0 * u * t * 控[0] + t * t * 终[0],
                                 u * u * cur[1] + 2.0 * u * t * 控[1] + t * t * 终[1]))
                cur = 终
            else:
                _, c1x, c1y, c2x, c2y, x, y = 段
                p1 = 换(c1x, c1y)
                p2 = 换(c2x, c2y)
                p3 = 换(x, y)
                dx1 = cur[0] - 2.0 * p1[0] + p2[0]
                dy1 = cur[1] - 2.0 * p1[1] + p2[1]
                d1 = (dx1 * dx1 + dy1 * dy1) ** 0.5
                dx2 = p1[0] - 2.0 * p2[0] + p3[0]
                dy2 = p1[1] - 2.0 * p2[1] + p3[1]
                d2 = (dx2 * dx2 + dy2 * dy2) ** 0.5
                d = max(d1, d2)
                段数 = max(1, min(64, _math.ceil((3.0 * d / max(4.0 * 容差, 1e-9)) ** 0.5)))
                for k in range(1, 段数 + 1):
                    t = k / 段数
                    u = 1.0 - t
                    折线.append((u * u * u * cur[0] + 3.0 * u * u * t * p1[0]
                                 + 3.0 * u * t * t * p2[0] + t * t * t * p3[0],
                                 u * u * u * cur[1] + 3.0 * u * u * t * p1[1]
                                 + 3.0 * u * t * t * p2[1] + t * t * t * p3[1]))
                cur = p3
        出.append(折线)
    return 出


def _光栅化(线们, 尺寸: int, 抗锯齿: bool) -> bytes:
    n = 尺寸
    cov = [0] * (n * n)
    子 = 4 if 抗锯齿 else 1
    满 = 子 * 子
    边们 = []
    for 线 in 线们:
        m = len(线)
        if m < 2:
            continue
        for i in range(m):
            x0, y0 = 线[i]
            x1, y1 = 线[(i + 1) % m]
            if y0 == y1:
                continue
            边们.append((x0, y0, x1, y1))
    if not 边们:
        return bytes(n * n)
    for row in range(n * 子):
        y = (row + 0.5) / 子
        交 = []
        for (x0, y0, x1, y1) in 边们:
            lo, hi = (y0, y1) if y0 < y1 else (y1, y0)
            if y < lo or y >= hi:
                continue
            t = (y - y0) / (y1 - y0)
            交.append((x0 + t * (x1 - x0), 1 if y1 < y0 else -1))
        if not 交:
            continue
        交.sort(key=lambda t: t[0])
        前缀 = []
        w = 0
        for (_, d) in 交:
            前缀.append(w)
            w += d
        py = row // 子
        基 = py * n
        for px in range(n):
            记 = 0
            for k in range(子):
                sx = px + (k + 0.5) / 子
                lo, hi = 0, len(交)
                while lo < hi:
                    mid = (lo + hi) // 2
                    if 交[mid][0] <= sx:
                        lo = mid + 1
                    else:
                        hi = mid
                if lo > 0:
                    if 前缀[lo - 1] + 交[lo - 1][1] != 0:
                        记 += 1
            cov[基 + px] += 记
    出 = bytearray(n * n)
    for i in range(n * n):
        c = cov[i]
        if c == 0:
            出[i] = 0
        elif c >= 满:
            出[i] = 255
        else:
            出[i] = (c * 255 + 满 // 2) // 满
    return bytes(出)


# ---------------------------------------------------------------------------
# 句柄 + 公开函数
# ---------------------------------------------------------------------------

class _句柄:
    """`字体.打开` 的返回值：包一层，让 `类型()` 给「字体」。"""

    __slots__ = ("路径", "字体")
    _jishi_type_name = "字体"

    def __init__(self, 路径: str, 字体: _字体):
        self.路径 = 路径
        self.字体 = 字体

    def __repr__(self):
        # 与 Rust 的 `display(Val::Native)` 逐字一致
        return "<字体 对象>"


def _display(v) -> str:
    return jishi_repr(v, top=True)


def _取字体(名: str, args, i: int) -> _字体:
    if i >= len(args):
        raise RunTypeError(f"「{名}」要一个字体句柄，但没给")
    v = args[i]
    if isinstance(v, _句柄):
        return v.字体
    if getattr(v, "_jishi_type_name", None) is not None:
        raise RunTypeError(
            f"「{名}」要一个字体句柄，但收到「{_display(v)}」（{type_name(v)}）")
    raise RunTypeError(
        f"「{名}」要一个字体句柄，但收到「{_display(v)}」（{type_name(v)}）")


def _取一字(名: str, args, i: int) -> str:
    if i >= len(args):
        raise RunTypeError(f"「{名}」要一个字符，但没给")
    v = args[i]
    if not isinstance(v, str):
        raise RunTypeError(
            f"「{名}」要一个字符（文本），但收到「{_display(v)}」（{type_name(v)}）")
    if v == "":
        raise RunValueError(f"「{名}」要一个字符，但收到空文本")
    if len(v) != 1:
        raise RunValueError(
            f"「{名}」要**一个**字符，但收到「{v}」（{len(v)} 个字符）")
    return v


def 打开(路径) -> _句柄:
    """打开一个字体：`.ttf`（`glyf` 二次轮廓）或 `.otf`（CFF / Type 2 三次轮廓）都行。

    `.ttc`（字体集合）明确拒绝；CFF 版本不是 1 也明确报错（不静默画错）。
    """
    if not isinstance(路径, str):
        raise RunTypeError(
            f"「打开」的路径要文本，但收到「{_display(路径)}」（{type_name(路径)}）")
    try:
        with open(路径, "rb") as f:
            数据 = f.read()
    except FileNotFoundError:
        raise RunFileError(f"找不到文件「{路径}」")
    except OSError:
        raise RunFileError(f"文件「{路径}」读不出来")
    try:
        字体 = _字体.打开(数据, 路径)
    except ValueError as e:
        raise RunFileError(str(e))
    return _句柄(路径, 字体)


def 度量(句柄) -> dict:
    """字体的度量：`{em, ascent, descent, 行距}`（font units）。"""
    f = _取字体("度量", [句柄], 0)
    return {"em": f.em, "ascent": f.ascent, "descent": f.descent, "行距": f.行距,
            "轮廓": "TrueType" if f.轮廓 == _GLYF else "CFF"}


def 包含(句柄, 字) -> bool:
    """这个字在不在字体的 cmap 里（缺字给「假」，不报错 —— 批处理要先问这一句）。"""
    f = _取字体("包含", [句柄, 字], 0)
    c = _取一字("包含", [句柄, 字], 1)
    return f.字形号(c) != 0


def _取字重选项(名: str, f, 选):
    """选项里的 `字重`（M342）：没给给 `None`（不取实例，旧行为）；给了校验并返回浮点。"""
    if "字重" not in 选:
        return None
    v = 选["字重"]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RunTypeError(
            f"「{名}」的选项「字重」要数字，但收到「{_display(v)}」")
    x = float(v)
    if not _math.isfinite(x):
        raise RunValueError(
            f"「{名}」的选项「字重」要有限数字（收到 {_数文本(x)}）")
    if f.fvar轴们 is None:
        raise RunValueError(
            f"「{名}」的选项「字重」用不了：这个字体不是可变字体")
    ax = f._wght轴()
    if ax is None:
        raise RunValueError(
            f"「{名}」的选项「字重」用不了：这个可变字体没有 wght 轴")
    if f.轮廓 != _GLYF:
        raise RunValueError(
            f"「{名}」的选项「字重」用不了：这个字体是 CFF 轮廓，只支持 glyf + gvar")
    mn, _df, mx = ax[1], ax[2], ax[3]
    if x < mn or x > mx:
        raise RunValueError(
            f"「{名}」的选项「字重」要在 {_数文本(mn)} 到 {_数文本(mx)} 之间（收到 {_数文本(v)}）")
    return x


def 字形前进(句柄, 字, 选项=None) -> int:
    """`hmtx` 里的 advance（font units；`em` 就是 unitsPerEm）。缺字报错。

    可变字体（M342）可给第三个参数 `选项` = `{"字重": 400}`（有 HVAR 走 HVAR，
    否则走 gvar 的 phantom point[1]；不传就是默认实例）。
    """
    f = _取字体("字形前进", [句柄, 字, 选项], 0)
    c = _取一字("字形前进", [句柄, 字, 选项], 1)
    if 选项 is None:
        选 = {}
    elif isinstance(选项, dict):
        选 = dict(选项)
    else:
        raise RunTypeError(
            f"「字形前进」的选项要字典（或省略），但收到「{_display(选项)}」")
    for k in 选:
        if k != "字重":
            raise RunValueError(
                f"「字形前进」不认识的选项「{k}」（只有 `字重`）")
    字重 = _取字重选项("字形前进", f, 选)
    gid = f.字形号(c)
    if gid == 0:
        raise RunValueError(
            f"字「{c}」不在这个字体里",
            hint="先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果")
    坐标们 = None if 字重 is None else f._实例坐标(字重)
    return f.前进(gid, 坐标们)


def 栅格化(句柄, 字, 尺寸: int = 64, 选项=None):
    """把一个字栅格化成**1 通道灰度图**（`尺寸 × 尺寸`）。

    口径：**字身框（em 方框）等比映射**到 `尺寸 - 2*边距` 的方块，四周留边距
    （默认 `round(尺寸*0.03)`）；非零环绕 + 4×4 超采样。
    `选项`：`{"边距": 2, "抗锯齿": 真, "字重": 400}`。
    `字重` 只对可变字体（`fvar` 的 wght 轴 + `gvar`，M342）有效：按实例取字形
    （例如 Noto Sans/Serif SC 默认 Thin，可栅格化到 Regular 400）；不传 = 默认实例。
    """
    from .图像 import JishiImage

    f = _取字体("栅格化", [句柄, 字, 尺寸, 选项], 0)
    c = _取一字("栅格化", [句柄, 字, 尺寸, 选项], 1)
    if 尺寸 is None:
        尺寸 = 64
    elif isinstance(尺寸, bool) or not isinstance(尺寸, int):
        raise RunTypeError(
            f"「栅格化」的尺寸要整数，但收到「{_display(尺寸)}」")
    if 尺寸 < 1 or 尺寸 > 4096:
        raise RunValueError(f"「栅格化」的尺寸要在 1–4096 之间（收到 {尺寸}）")
    if 选项 is None:
        选 = {}
    elif isinstance(选项, dict):
        选 = dict(选项)
    else:
        raise RunTypeError(
            f"「栅格化」的选项要字典（或省略），但收到「{_display(选项)}」")
    for k in 选:
        if k not in ("边距", "抗锯齿", "字重"):
            raise RunValueError(
                f"「栅格化」不认识的选项「{k}」（只有 `边距`、`抗锯齿` 与 `字重`）")
    默认边距 = round(尺寸 * 0.03)
    if "边距" in 选:
        边距 = 选["边距"]
        if isinstance(边距, bool) or not isinstance(边距, int):
            raise RunTypeError(
                f"「栅格化」的选项「边距」要整数，但收到「{_display(边距)}」")
    else:
        边距 = 默认边距
    if 边距 < 0 or 边距 * 2 >= 尺寸:
        raise RunValueError(
            f"「栅格化」的边距要在 0 到 尺寸/2 之间（收到 {边距}，尺寸 {尺寸}）")
    if "抗锯齿" in 选:
        抗锯齿 = 选["抗锯齿"]
        if not isinstance(抗锯齿, bool):
            raise RunTypeError(
                f"「栅格化」的选项「抗锯齿」要真/假，但收到「{_display(抗锯齿)}」")
    else:
        抗锯齿 = True
    字重 = _取字重选项("栅格化", f, 选)
    gid = f.字形号(c)
    if gid == 0:
        raise RunValueError(
            f"字「{c}」不在这个字体里",
            hint="先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果")
    try:
        坐标们 = None if 字重 is None else f._实例坐标(字重)
        路径们 = f.路径们(gid, 坐标们)
    except ValueError as e:
        raise RunValueError(str(e))
    em = float(f.em)
    满 = float(尺寸) - 2.0 * float(边距)
    线们 = _摊平路径(路径们, em, 满, float(边距), 0.1)
    像素 = _光栅化(线们, 尺寸, 抗锯齿)
    return JishiImage(尺寸, 尺寸, 1, 像素)


def 载入(源, 选项=None) -> str:
    """M311：把字体载入「图形」的文字系统（返回字族名，之后 `图形.文本` 默认用它）。

    `源` = 字体文件路径（走 `资源` 统一解析）或字体字节（`.ttf`/`.otf`）；
    `选项` = `{"名": "标题字", "回退": "serif", "字重": 400}`（都可省；名字缺省按字节
    算一个稳定名；`字重` 只对可变字体的 wght 轴有效，M342）。
    坏文件明确报错（与 `字体.打开` 同一套文案）。**只在页面 / 窗口 / 小游戏里有。**
    """
    from ..errors import RunError
    from .图形 import _无画布

    del 源, 选项
    raise RunError(_无画布)
