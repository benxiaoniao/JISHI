# -*- coding: utf-8 -*-
"""基石标准库：字体（M299）。TrueType（`glyf`）解析 + 光栅化，零依赖。

**为什么需要**：`中文字形数据集` 的第一步「字 → 位图」现在靠 PowerShell + GDI+（全项目唯一
外挂点）。这一站把「解析 + 光栅化」搬进语言本身 —— 于是「用基石做字形数据集」这件事
在命令行里就能闭环（`图像` 负责存取，本模块负责出图）。

## 解析范围（只做这些，别扩）

| 表 | 用途 |
|---|---|
| `head` / `maxp` / `hhea` / `hmtx` | em、ascent/descent/行距、字形数、字形前进 |
| `loca` / `glyf` | TrueType **二次**轮廓（简单 + 复合，含位移与三种缩放） |
| `cmap` | format 4（BMP）+ format 12（增补平面）；format 6 顺带 |

**明确不做**：CFF/CFF2（M300；打开时会**明确报错**，不会静默画错）、彩色字体、
TrueType hinting（`fpgm`/`prep`/`cvt`）、字距、竖排、`gvar` 轴变形（只读默认实例）。

## 光栅化口径

* **字身框（em 方框）等比映射**到 `尺寸 - 2*边距` 的方块，四周留边距（默认
  `round(尺寸*0.03)`）—— 🔴 **不是**「裁墨迹包围盒再拉满」（那会把「。」放大成圆圈，
  相对大小本身是识别信息）。
* **非零环绕 + 扫描线**，每像素 **4×4 超采样**（17 级灰度）；`抗锯齿=假` 时取像素中心。
* 坐标全用 `f64`（与 Rust 宿主同一个 IEEE 双精度、同一串运算顺序 ⇒ 像素逐字节相同）。
"""

from __future__ import annotations

import struct as _struct

from ..errors import RunFileError, RunTypeError, RunValueError
from ..runtime import jishi_repr, type_name

__all__ = ["打开", "度量", "包含", "字形前进", "栅格化"]

_ADAM7 = None  # 占位（本模块不用）

#: 轮廓来源（M299 只做 glyf；CFF 在 `打开` 时就明确报错）
_GLYF = "glyf"
_CFF = "cff"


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
                 "hmetrics", "长loca", "轮廓", "_cmap4", "_cmap6", "_cmap12")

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
    def 前进(self, gid: int) -> int:
        if b"hmtx" not in self.表:
            return 0
        off = self.表[b"hmtx"][0]
        if self.hmetrics == 0:
            i = 0
        elif gid < self.hmetrics:
            i = gid
        else:
            i = self.hmetrics - 1
        return self._u16(off + i * 4)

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

    def 轮廓们(self, gid: int):
        """取一个字形的轮廓（复合递归展开）：`[[_点, …], …]`。"""
        出 = []
        self._收轮廓(gid, 0, 0.0, 0.0, 出, None)
        return 出

    def _收轮廓(self, gid, 深度, 平移x, 平移y, 出, 变换):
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
                局部 = [
                    变[0] * m[0] + 变[2] * m[1],
                    变[1] * m[0] + 变[3] * m[1],
                    变[0] * m[2] + 变[2] * m[3],
                    变[1] * m[2] + 变[3] * m[3],
                    变[0] * tx + 变[2] * ty + 变[4],
                    变[1] * tx + 变[3] * ty + 变[5],
                ]
                self._收轮廓(gi, 深度 + 1, 0.0, 0.0, 出, 局部)
                if f & 0x0020 == 0:
                    break


def _signed8(v: int) -> int:
    return v - 256 if v >= 128 else v


# ---------------------------------------------------------------------------
# 摊平 + 光栅化（与 Rust `font.rs` 同一套算法）
# ---------------------------------------------------------------------------

def _摊平(轮廓们, em: float, 边: float, 边距: float, 容差: float):
    比 = 边 / em

    def 换(p):
        return (边距 + p.x * 比, 边距 + (em - p.y) * 比)

    出 = []
    for 段 in 轮廓们:
        if not 段:
            continue
        点们 = []
        n = len(段)
        for i in range(n):
            当 = 段[i]
            下 = 段[(i + 1) % n]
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
        折线 = [换(点们[0])]
        cur = 折线[0]
        i = 1
        while i <= n:
            p = 点们[i % n]
            if p.连:
                q = 换(p)
                折线.append(q)
                cur = q
                i += 1
            else:
                控 = 换(p)
                终 = 换(点们[(i + 1) % n])
                dx = cur[0] - 2.0 * 控[0] + 终[0]
                dy = cur[1] - 2.0 * 控[1] + 终[1]
                d = (dx * dx + dy * dy) ** 0.5
                段数 = int(-(-((d / max(4.0 * 容差, 1e-9)) ** 0.5) // 1))  # ceil
                段数 = max(1, min(64, 段数))
                for k in range(1, 段数 + 1):
                    t = k / 段数
                    u = 1.0 - t
                    x = u * u * cur[0] + 2.0 * u * t * 控[0] + t * t * 终[0]
                    y = u * u * cur[1] + 2.0 * u * t * 控[1] + t * t * 终[1]
                    折线.append((x, y))
                cur = 终
                i += 2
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
    """打开一个 TrueType 字体（`.ttf` 的 `glyf` 轮廓）。

    ⚠️ CFF 轮廓的 `.otf`（思源黑/宋那种）这一版**明确报错** —— 那是 M300 的活。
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
    if 字体.轮廓 == _CFF:
        raise RunValueError(
            f"「{路径}」是 CFF 轮廓的字体（思源黑/宋那种 .otf）—— 这个版本只做 TrueType",
            hint="TrueType（.ttf，`glyf` 表）已经支持；CFF 的 Type 2 charstring 留到 M300")
    return _句柄(路径, 字体)


def 度量(句柄) -> dict:
    """字体的度量：`{em, ascent, descent, 行距}`（font units）。"""
    f = _取字体("度量", [句柄], 0)
    return {"em": f.em, "ascent": f.ascent, "descent": f.descent, "行距": f.行距}


def 包含(句柄, 字) -> bool:
    """这个字在不在字体的 cmap 里（缺字给「假」，不报错 —— 批处理要先问这一句）。"""
    f = _取字体("包含", [句柄, 字], 0)
    c = _取一字("包含", [句柄, 字], 1)
    return f.字形号(c) != 0


def 字形前进(句柄, 字) -> int:
    """`hmtx` 里的 advance（font units；`em` 就是 unitsPerEm）。缺字报错。"""
    f = _取字体("字形前进", [句柄, 字], 0)
    c = _取一字("字形前进", [句柄, 字], 1)
    gid = f.字形号(c)
    if gid == 0:
        raise RunValueError(
            f"字「{c}」不在这个字体里",
            hint="先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果")
    return f.前进(gid)


def 栅格化(句柄, 字, 尺寸: int = 64, 选项=None):
    """把一个字栅格化成**1 通道灰度图**（`尺寸 × 尺寸`）。

    口径：**字身框（em 方框）等比映射**到 `尺寸 - 2*边距` 的方块，四周留边距
    （默认 `round(尺寸*0.03)`）；非零环绕 + 4×4 超采样。
    `选项`：`{"边距": 2, "抗锯齿": 真}`。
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
        if k not in ("边距", "抗锯齿"):
            raise RunValueError(
                f"「栅格化」不认识的选项「{k}」（只有 `边距` 与 `抗锯齿`）")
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
    gid = f.字形号(c)
    if gid == 0:
        raise RunValueError(
            f"字「{c}」不在这个字体里",
            hint="先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果")
    try:
        轮廓们 = f.轮廓们(gid)
    except ValueError as e:
        raise RunValueError(str(e))
    em = float(f.em)
    满 = float(尺寸) - 2.0 * float(边距)
    线们 = _摊平(轮廓们, em, 满, float(边距), 0.1)
    像素 = _光栅化(线们, 尺寸, 抗锯齿)
    return JishiImage(尺寸, 尺寸, 1, 像素)
