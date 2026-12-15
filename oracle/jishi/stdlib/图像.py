# -*- coding: utf-8 -*-
"""基石标准库：图像（M298）。一张位图作为**值类型**：读 / 写 PNG、缩放、灰度、二值。

**为什么需要**：`中文字形数据集` 那边批处理脚本要在命令行里读图、出图，
而 `图形` 模块只在页面/窗口里能用（A2）。本模块**不要求窗口** —— 命令行脚本直接就能用。

## 四条定下来的口径（与 Rust 宿主 `stdlib/image.rs` 逐字一致）

1. **通道只有两种**：`4`（RGBA，8 位）与 `1`（灰度，8 位）。
   `读` 进来的 PNG 一律 4 通道；`灰度` / `二值` / `新建(宽, 高, 灰度值)` 给 1 通道。
2. **`取像素` 一律给 `[红, 绿, 蓝, 透明]` 四个数**（灰度图也给四元 `[v, v, v, 255]`）——
   调用方不用先问「你这张图几个通道」。
3. **`下采样` 是面积平均**（按覆盖面积加权、纯整数算）、**`放大` 是最近邻**。
4. **只写 PNG**（stored 块 + 过滤器 0 —— 两宿主写出的字节**一模一样**）；BMP 没做。

## 值语义

- `类型(图)` 是 `"图像"`；`打印` 显示 `<图像 64x64 4通道>`；
- `==` **按内容比**（宽、高、通道、像素全一样才算同一张图）；可以当字典键 / 集合成员；
- `是` 仍按对象身份（两张内容一样的图不是同一个东西）。
"""

from __future__ import annotations

import zlib as _zlib

from ..errors import RunFileError, RunIndexError, RunTypeError, RunValueError
from ..runtime import jishi_repr, type_name

__all__ = [
    "读", "写", "到字节", "新建", "从字节", "宽", "高", "通道", "取像素",
    "像素字节", "下采样", "放大", "灰度", "二值",
]

#: 宽×高的上限（与 Rust `image.rs` 的 `像素上限` 同一条数）
像素上限 = 100_000_000


class JishiImage:
    """一张图：宽、高、通道（1 灰度 / 4 RGBA）、逐行紧排的像素（`bytes`）。不可变。"""

    __slots__ = ("宽", "高", "通道", "像素")

    #: 给 `类型()` 用的中文名（见 runtime.type_name 的钩子）
    _jishi_type_name = "图像"

    def __init__(self, 宽: int, 高: int, 通道: int, 像素: bytes):
        self.宽 = 宽
        self.高 = 高
        self.通道 = 通道
        self.像素 = 像素

    def __repr__(self):
        return f"<图像 {self.宽}x{self.高} {self.通道}通道>"

    def __eq__(self, other):
        if not isinstance(other, JishiImage):
            return NotImplemented
        return (self.宽 == other.宽 and self.高 == other.高
                and self.通道 == other.通道 and self.像素 == other.像素)

    def __ne__(self, other):
        r = self.__eq__(other)
        return r if r is NotImplemented else not r

    def __hash__(self):
        return hash((self.宽, self.高, self.通道, self.像素))


# ---------------------------------------------------------------------------
# 参数助手（文案与 Rust 侧逐字一致）
# ---------------------------------------------------------------------------

def _display(v) -> str:
    return jishi_repr(v, top=True)


def _取图(名: str, args, i: int):
    if i >= len(args):
        raise RunTypeError(f"「{名}」要一个图像，但没给")
    v = args[i]
    if not isinstance(v, JishiImage):
        raise RunTypeError(
            f"「{名}」要一个图像，但收到「{_display(v)}」（{type_name(v)}）")
    return v


def _取正数(名: str, 参: str, args, i: int) -> int:
    if i >= len(args):
        raise RunTypeError(f"「{名}」缺少参数「{参}」")
    v = args[i]
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunTypeError(
            f"「{名}」的「{参}」要是正整数，但收到「{_display(v)}」（{type_name(v)}）")
    if v <= 0:
        raise RunValueError(f"「{名}」的「{参}」要大于 0（收到 {v}）")
    if v > 0xFFFFFFFF:
        raise RunValueError(f"「{名}」的「{参}」太大（收到 {v}）")
    return v


def _查大小(名: str, 宽: int, 高: int) -> None:
    总 = 宽 * 高
    if 总 > 像素上限:
        raise RunValueError(
            f"「{名}」太大：{宽}×{高} = {总} 个像素，超过上限 {像素上限}")


def _取字节值(名: str, 什么: str, v) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunValueError(f"{什么}要 0–255 的整数，但收到「{_display(v)}」")
    if not (0 <= v <= 255):
        raise RunValueError(f"{什么}要在 0–255 之间（收到 {v}）")
    return v


# ---------------------------------------------------------------------------
# PNG 编码：stored 块 + 过滤器 0（与 Rust `pngenc` 逐字节相同）
# ---------------------------------------------------------------------------

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _块(类: bytes, 体: bytes) -> bytes:
    return (len(体).to_bytes(4, "big") + 类 + 体
            + (_zlib.crc32(类 + 体) & 0xFFFFFFFF).to_bytes(4, "big"))


def _zlib存块(数据: bytes) -> bytes:
    """zlib 包装 + 全 stored 块的 deflate（与 Rust `pngenc::zlib存块` 逐字节相同）。"""
    出 = bytearray([0x78, 0x01])
    if not 数据:
        出 += b"\x01\x00\x00\xff\xff"
    else:
        i = 0
        n = len(数据)
        while i < n:
            长 = min(65535, n - i)
            末 = (i + 长 == n)
            出.append(0x01 if 末 else 0x00)
            出 += 长.to_bytes(2, "little")
            出 += (长 ^ 0xFFFF).to_bytes(2, "little")
            出 += 数据[i:i + 长]
            i += 长
    出 += (_zlib.adler32(数据) & 0xFFFFFFFF).to_bytes(4, "big")
    return bytes(出)


def _编码_png(图: JishiImage) -> bytes:
    宽, 高, 通道 = 图.宽, 图.高, 图.通道
    if 通道 == 4:
        rgba = 图.像素
    else:
        出 = bytearray(len(图.像素) * 4)
        for i, g in enumerate(图.像素):
            o = i * 4
            出[o] = g
            出[o + 1] = g
            出[o + 2] = g
            出[o + 3] = 255
        rgba = bytes(出)
    行字节 = 宽 * 4
    原始 = bytearray()
    for y in range(高):
        原始.append(0)
        原始 += rgba[y * 行字节:(y + 1) * 行字节]
    ihdr = (宽.to_bytes(4, "big") + 高.to_bytes(4, "big")
            + bytes([8, 6, 0, 0, 0]))
    return (_PNG_SIG + _块(b"IHDR", ihdr) + _块(b"IDAT", _zlib存块(bytes(原始)))
            + _块(b"IEND", b""))


# ---------------------------------------------------------------------------
# PNG 解码（纯 Python；与 Rust `pngdec` 的支持面与报错一致）
# ---------------------------------------------------------------------------

_ADAM7 = [
    (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
    (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2),
]
_通道数 = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_色彩名 = {0: "灰度", 2: "RGB", 3: "调色板", 4: "灰度+透明", 6: "RGBA"}


def _位深允许(色彩: int, 位深: int) -> bool:
    if 色彩 == 0:
        return 位深 in (1, 2, 4, 8, 16)
    if 色彩 == 3:
        return 位深 in (1, 2, 4, 8)
    if 色彩 in (2, 4, 6):
        return 位深 in (8, 16)
    return False


def _be32(b: bytes, p: int) -> int:
    return int.from_bytes(b[p:p + 4], "big")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _去过滤(型: int, 行: bytearray, 上一行: bytes, bpp: int, 标签: str) -> None:
    n = len(行)
    if 型 == 0:
        return
    if 型 == 1:
        for i in range(bpp, n):
            行[i] = (行[i] + 行[i - bpp]) & 0xFF
    elif 型 == 2:
        for i in range(n):
            行[i] = (行[i] + 上一行[i]) & 0xFF
    elif 型 == 3:
        for i in range(n):
            左 = 行[i - bpp] if i >= bpp else 0
            行[i] = (行[i] + ((左 + 上一行[i]) // 2)) & 0xFF
    elif 型 == 4:
        for i in range(n):
            左 = 行[i - bpp] if i >= bpp else 0
            左上 = 上一行[i - bpp] if i >= bpp else 0
            行[i] = (行[i] + _paeth(左, 上一行[i], 左上)) & 0xFF
    else:
        raise ValueError(f"「{标签}」里有第 {型} 种行过滤器（PNG 只有 0–4）")


def _取样本(行: bytes, i: int, 位深: int) -> int:
    if 位深 == 8:
        return 行[i]
    if 位深 == 16:
        return (行[i * 2] << 8) | 行[i * 2 + 1]
    位 = i * 位深
    字节 = 行[位 // 8]
    移 = 8 - 位深 - (位 % 8)
    return (字节 >> 移) & ((1 << 位深) - 1)


def _样本到8(v: int, 位深: int) -> int:
    if 位深 == 16:
        return v >> 8
    if 位深 == 8:
        return v
    最大 = (1 << 位深) - 1
    return (v * 255 + 最大 // 2) // 最大


def _解码(数据: bytes, 标签: str):
    """解一张 PNG → `(宽, 高, rgba)`；与 Rust `pngdec::解码` 同一套检查与文案。"""
    if len(数据) < 8 or 数据[:8] != _PNG_SIG:
        raise ValueError(f"「{标签}」不是 PNG（文件开头的 8 个字节不对）")

    头 = None
    调色板 = b""
    透明 = None
    压缩数据 = bytearray()
    见过图像数据 = False
    见过结尾 = False

    p = 8
    while p + 8 <= len(数据):
        长 = _be32(数据, p)
        类 = 数据[p + 4:p + 8]
        起 = p + 8
        止 = 起 + 长
        if 止 + 4 > len(数据):
            raise ValueError(
                f"「{标签}」被截断了（块 {类.decode('latin-1')} 说它有 {长} 字节，文件里不够）")
        体 = 数据[起:止]
        期望 = _be32(数据, 止)
        实得 = _zlib.crc32(类 + 体) & 0xFFFFFFFF
        if 实得 != 期望:
            raise ValueError(
                f"「{标签}」的 {类.decode('latin-1')} 块校验不过（CRC 不一致，文件可能坏了）")
        if 类 == b"IHDR":
            if 头 is not None:
                raise ValueError(f"「{标签}」有两个 IHDR 块（不合规）")
            if 长 != 13:
                raise ValueError(f"「{标签}」的 IHDR 长度是 {长}，应当是 13")
            宽 = _be32(体, 0)
            高 = _be32(体, 4)
            位深, 色彩, 压缩, 过滤, 隔行 = 体[8], 体[9], 体[10], 体[11], 体[12]
            if 宽 == 0 or 高 == 0:
                raise ValueError(f"「{标签}」的尺寸是 {宽}×{高} —— 宽高不能是 0")
            像素 = 宽 * 高
            if 像素 > 100_000_000:
                raise ValueError(
                    f"「{标签}」是 {宽}×{高}（{像素} 像素）—— 太大了，图标不需要这么大")
            if 色彩 not in _通道数:
                raise ValueError(f"「{标签}」的色彩类型 {色彩} 不认识（PNG 只有 0/2/3/4/6）")
            if not _位深允许(色彩, 位深):
                raise ValueError(
                    f"「{标签}」是「{_色彩名[色彩]}」色彩、{位深} 位深 —— 这个组合 PNG 不允许")
            if 压缩 != 0:
                raise ValueError(f"「{标签}」用了压缩方式 {压缩}（PNG 只定义了 0）")
            if 过滤 != 0:
                raise ValueError(f"「{标签}」的行过滤方式是 {过滤}（PNG 只定义了 0）")
            if 隔行 > 1:
                raise ValueError(f"「{标签}」的隔行方式是 {隔行}（PNG 只有 0 和 1）")
            头 = (宽, 高, 位深, 色彩, 隔行 == 1)
        elif 类 == b"PLTE":
            if 长 == 0 or 长 % 3 != 0:
                raise ValueError(f"「{标签}」的调色板长度是 {长}，应当是 3 的倍数")
            if 长 // 3 > 256:
                raise ValueError(f"「{标签}」的调色板有 {长 // 3} 项（最多 256）")
            调色板 = 体
        elif 类 == b"tRNS":
            透明 = 体
        elif 类 == b"IDAT":
            见过图像数据 = True
            压缩数据 += 体
        elif 类 == b"IEND":
            见过结尾 = True
            break
        elif 类[:1].isupper():
            raise ValueError(
                f"「{标签}」里有不认识的必需块「{类.decode('latin-1')}」—— 这个解码器不支持它")
        p = 止 + 4

    if 头 is None:
        raise ValueError(f"「{标签}」没有 IHDR 块，不是完整的 PNG")
    if not 见过结尾:
        raise ValueError(f"「{标签}」没有 IEND 块（文件不完整）")
    if not 见过图像数据:
        raise ValueError(f"「{标签}」没有 IDAT 块（没有像素数据）")
    宽, 高, 位深, 色彩, 隔行 = 头
    if 色彩 == 3 and not 调色板:
        raise ValueError(f"「{标签}」是调色板图片，但没有 PLTE 块")

    if len(压缩数据) < 6:
        raise ValueError(f"「{标签}」的 IDAT 太短（不到 6 字节）")
    cmf, flg = 压缩数据[0], 压缩数据[1]
    if cmf & 0x0F != 8:
        raise ValueError(
            f"「{标签}」的 IDAT 不是 zlib（压缩方法 {cmf & 0x0F}，只认 8 = deflate）")
    if ((cmf << 8) | flg) % 31 != 0:
        raise ValueError(f"「{标签}」的 zlib 头校验不过（CMF/FLG 不合法）")
    if flg & 0x20:
        raise ValueError(f"「{标签}」的 zlib 用了预设字典 —— 不支持")

    每像素位 = _通道数[色彩] * 位深

    def 行字节(w: int) -> int:
        return (w * 每像素位 + 7) // 8

    趟们 = _ADAM7 if 隔行 else [(0, 0, 1, 1)]
    需要 = 0
    for x0, y0, dx, dy in 趟们:
        过宽 = (宽 - x0 + dx - 1) // dx if 宽 > x0 else 0
        过高 = (高 - y0 + dy - 1) // dy if 高 > y0 else 0
        if 过宽 > 0 and 过高 > 0:
            需要 += (行字节(过宽) + 1) * 过高
    try:
        # 我们已经自己验过 zlib 头，所以用 raw deflate（-15）；
        # `最多=需要` 就是解压上限：再往里出的字节直接判「解压出来的数据超过上限」，
        # 与 Rust `inflate_raw_至多` 同一个口径（防解压炸弹）。
        解 = _zlib.decompressobj(-15)
        原 = 解.decompress(bytes(压缩数据[2:]), 需要)
    except _zlib.error as e:
        raise ValueError(f"「{标签}」的像素数据解不开：{e}")
    if len(原) >= 需要 and not 解.eof:
        raise ValueError(f"「{标签}」的像素数据解不开：解压出来的数据超过上限")
    if len(原) != 需要:
        raise ValueError(
            f"「{标签}」的像素数据长度不对（解出 {len(原)} 字节，按 IHDR 应当 {需要} 字节）")

    rgba = bytearray(宽 * 高 * 4)
    bpp = max(1, (每像素位 + 7) // 8)
    位 = 0
    透明v = 透明

    def 取像素(行: bytes, i: int):
        if 色彩 == 0:
            v = _取样本(行, i, 位深)
            g = _样本到8(v, 位深)
            a = 0 if (透明v is not None and len(透明v) >= 2
                      and ((透明v[0] << 8) | 透明v[1]) == v) else 255
            return g, g, g, a
        if 色彩 == 2:
            r = _取样本(行, i * 3, 位深)
            g = _取样本(行, i * 3 + 1, 位深)
            b = _取样本(行, i * 3 + 2, 位深)
            a = 255
            if (透明v is not None and len(透明v) >= 6
                    and ((透明v[0] << 8) | 透明v[1]) == r
                    and ((透明v[2] << 8) | 透明v[3]) == g
                    and ((透明v[4] << 8) | 透明v[5]) == b):
                a = 0
            return _样本到8(r, 位深), _样本到8(g, 位深), _样本到8(b, 位深), a
        if 色彩 == 3:
            索引 = _取样本(行, i, 位深)
            o = 索引 * 3
            if o + 2 >= len(调色板):
                raise ValueError(
                    f"「{标签}」里有个像素的调色板索引是 {索引}，可调色板只有 {len(调色板) // 3} 项")
            a = 透明v[索引] if (透明v is not None and 索引 < len(透明v)) else 255
            return 调色板[o], 调色板[o + 1], 调色板[o + 2], a
        if 色彩 == 4:
            g = _取样本(行, i * 2, 位深)
            a = _取样本(行, i * 2 + 1, 位深)
            g8 = _样本到8(g, 位深)
            return g8, g8, g8, _样本到8(a, 位深)
        r = _取样本(行, i * 4, 位深)
        g = _取样本(行, i * 4 + 1, 位深)
        b = _取样本(行, i * 4 + 2, 位深)
        a = _取样本(行, i * 4 + 3, 位深)
        return (_样本到8(r, 位深), _样本到8(g, 位深),
                _样本到8(b, 位深), _样本到8(a, 位深))

    for x0, y0, dx, dy in 趟们:
        过宽 = (宽 - x0 + dx - 1) // dx if 宽 > x0 else 0
        过高 = (高 - y0 + dy - 1) // dy if 高 > y0 else 0
        if 过宽 == 0 or 过高 == 0:
            continue
        每行 = 行字节(过宽)
        上一行 = bytes(每行)
        for j in range(过高):
            过滤 = 原[位]
            位 += 1
            行 = bytearray(原[位:位 + 每行])
            位 += 每行
            _去过滤(过滤, 行, 上一行, bpp, 标签)
            y = y0 + j * dy
            for i in range(过宽):
                x = x0 + i * dx
                r, g, b, a = 取像素(行, i)
                o = (y * 宽 + x) * 4
                rgba[o] = r
                rgba[o + 1] = g
                rgba[o + 2] = b
                rgba[o + 3] = a
            上一行 = bytes(行)
    return 宽, 高, bytes(rgba)


# ---------------------------------------------------------------------------
# 公开函数
# ---------------------------------------------------------------------------

def 读(路径) -> JishiImage:
    """读取一张 PNG → 图像（4 通道 RGBA）。命令行脚本里就能用，不要求窗口。"""
    if not isinstance(路径, str):
        raise RunTypeError(
            f"「读」的路径要文本，但收到「{_display(路径)}」（{type_name(路径)}）")
    try:
        with open(路径, "rb") as f:
            数据 = f.read()
    except FileNotFoundError:
        raise RunFileError(f"找不到文件「{路径}」")
    except OSError:
        raise RunFileError(f"文件「{路径}」读不出来")
    try:
        宽, 高, rgba = _解码(数据, 路径)
    except ValueError as e:
        raise RunFileError(str(e))
    return JishiImage(宽, 高, 4, rgba)


def 写(图: JishiImage, 路径) -> None:
    """把图像写成 PNG 文件（覆盖）。只写 PNG：扩展名不是 .png 会明确报错。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「写」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    if not isinstance(路径, str):
        raise RunTypeError(
            f"「写」的路径要文本，但收到「{_display(路径)}」（{type_name(路径)}）")
    点 = 路径.rfind(".")
    if 点 >= 0:
        扩展 = 路径[点 + 1:]
        if "/" not in 扩展 and "\\" not in 扩展 and 扩展.lower() != "png":
            raise RunValueError(
                f"「写」只写 PNG；路径「{路径}」的扩展名是「{扩展}」")
    try:
        with open(路径, "wb") as f:
            f.write(_编码_png(图))
    except OSError as e:
        raise RunFileError(f"写「{路径}」失败：{e}")


def 到字节(图: JishiImage, 格式="PNG"):
    """把图像编码成字节（目前只有 PNG）。写文件用 `图像.写`，要自己发出去用这个。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「到字节」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    if 格式 is not None and not isinstance(格式, str):
        raise RunTypeError(
            f"「到字节」的格式要文本，但收到「{_display(格式)}」（{type_name(格式)}）")
    if 格式 is not None and 格式.lower() != "png":
        raise RunValueError(f"「到字节」只认「PNG」（收到「{格式}」）")
    from ..runtime import JishiBytes
    return JishiBytes(_编码_png(图))


def 新建(宽: int, 高: int, 颜色=None) -> JishiImage:
    """造一张纯色图（宽、高都要正整数）。

    `颜色`：不写给全透明 `[0,0,0,0]`（4 通道）；一个 0–255 的整数给灰度图（1 通道）；
    `[红,绿,蓝]` 或 `[红,绿,蓝,透明]` 给 RGBA 图。
    """
    w = _取正数("新建", "宽", [宽, 高], 0)
    h = _取正数("新建", "高", [宽, 高], 1)
    _查大小("新建", w, h)
    if 颜色 is None:
        通道, 分量 = 4, bytes([0, 0, 0, 0])
    elif isinstance(颜色, bool):
        raise RunValueError(
            f"颜色要 [红, 绿, 蓝] / [红, 绿, 蓝, 透明] 或单个 0–255 的整数（灰度），但收到「{_display(颜色)}」")
    elif isinstance(颜色, int):
        通道, 分量 = 1, bytes([_取字节值("新建", "颜色", 颜色)])
    elif isinstance(颜色, list):
        if len(颜色) not in (3, 4):
            raise RunValueError(
                f"颜色要 3 或 4 个数（[红, 绿, 蓝] / [红, 绿, 蓝, 透明]），但给了 {len(颜色)} 个")
        值 = [_取字节值("新建", "颜色里的每一项", v) for v in 颜色]
        if len(值) == 3:
            值.append(255)
        通道, 分量 = 4, bytes(值)
    else:
        raise RunValueError(
            f"颜色要 [红, 绿, 蓝] / [红, 绿, 蓝, 透明] 或单个 0–255 的整数（灰度），但收到「{_display(颜色)}」")
    return JishiImage(w, h, 通道, 分量 * (w * h))


def 从字节(宽: int, 高: int, 字节, 通道: int = 4) -> JishiImage:
    """从**原始像素字节**造一张图（宽、高、通道=1 灰度 或 4 RGBA）。

    字节个数必须正好是 `宽 × 高 × 通道`（不对就报错，不悄悄截断/补零）。
    """
    w = _取正数("从字节", "宽", [宽, 高], 0)
    h = _取正数("从字节", "高", [宽, 高], 1)
    _查大小("从字节", w, h)
    from ..runtime import JishiBytes
    if not isinstance(字节, JishiBytes):
        raise RunTypeError(
            f"「从字节」的第 3 个参数要字节，但收到「{_display(字节)}」（{type_name(字节)}）")
    if 通道 is None:
        通 = 4
    elif isinstance(通道, bool) or not isinstance(通道, int):
        raise RunValueError(
            f"「从字节」的通道只能是 1 或 4，收到「{_display(通道)}」")
    elif 通道 not in (1, 4):
        raise RunValueError(f"「从字节」的通道只能是 1 或 4，收到 {通道}")
    else:
        通 = 通道
    数据 = bytes(字节)
    期望 = w * h * 通
    if len(数据) != 期望:
        raise RunValueError(
            f"字节个数不对：宽 {w} × 高 {h} × 通道 {通} = {期望}，但收到 {len(数据)} 个字节")
    return JishiImage(w, h, 通, 数据)


def 宽(图: JishiImage) -> int:
    """图像的宽度（像素）。"""
    return _取图("宽", [图], 0).宽


def 高(图: JishiImage) -> int:
    """图像的高度（像素）。"""
    return _取图("高", [图], 0).高


def 通道(图: JishiImage) -> int:
    """图像的通道数：`4`（RGBA）或 `1`（灰度）。"""
    return _取图("通道", [图], 0).通道


def 取像素(图: JishiImage, x: int, y: int) -> list:
    """取 `(x, y)` 处的像素，**一律给 `[红, 绿, 蓝, 透明]`**（灰度图给 `[v, v, v, 255]`）。

    坐标从 0 起，左上角是 `(0, 0)`；x 向右、y 向下。越界报「索引错误」。
    """
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「取像素」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    for 名, v in (("x", x), ("y", y)):
        if isinstance(v, bool) or not isinstance(v, int):
            raise RunTypeError(
                f"「取像素」的「{名}」要是整数，但收到「{_display(v)}」（{type_name(v)}）")
    if x < 0 or y < 0 or x >= 图.宽 or y >= 图.高:
        raise RunIndexError(
            f"像素坐标 ({x}, {y}) 超出图像范围（宽 {图.宽}，高 {图.高}）",
            hint="坐标从 0 起，左上角是 (0, 0)；x 向右、y 向下")
    if 图.通道 == 1:
        v = 图.像素[y * 图.宽 + x]
        return [v, v, v, 255]
    i = (y * 图.宽 + x) * 4
    return [图.像素[i], 图.像素[i + 1], 图.像素[i + 2], 图.像素[i + 3]]


def 像素字节(图: JishiImage):
    """把像素原样给成字节（逐行紧排；长度 = 宽 × 高 × 通道）。"""
    from ..runtime import JishiBytes
    return JishiBytes(_取图("像素字节", [图], 0).像素)


def _面积平均(图: JishiImage, 新宽: int, 新高: int) -> JishiImage:
    w, h, c = 图.宽, 图.高, 图.通道
    nw, nh = 新宽, 新高
    列权 = []
    for tx in range(nw):
        起, 止 = tx * w, tx * w + w
        v = []
        for i in range(w):
            a, b = i * nw, i * nw + nw
            交 = min(止, b) - max(起, a)
            if 交 > 0:
                v.append((i, 交))
        列权.append(v)
    行权 = []
    for ty in range(nh):
        起, 止 = ty * h, ty * h + h
        v = []
        for j in range(h):
            a, b = j * nh, j * nh + nh
            交 = min(止, b) - max(起, a)
            if 交 > 0:
                v.append((j, 交))
        行权.append(v)
    总权 = w * h
    半 = 总权 // 2
    源 = 图.像素
    出 = bytearray(nw * nh * c)
    for ty in range(nh):
        for tx in range(nw):
            基 = (ty * nw + tx) * c
            for ch in range(c):
                和 = 0
                for j, wy in 行权[ty]:
                    行基 = j * w * c
                    for i, wx in 列权[tx]:
                        和 += 源[行基 + i * c + ch] * wx * wy
                出[基 + ch] = (和 + 半) // 总权
    return JishiImage(nw, nh, c, bytes(出))


def 下采样(图: JishiImage, 宽: int, 高: int) -> JishiImage:
    """缩小到 `宽×高`：**面积平均**（按覆盖面积加权，不是抽点，不会漏掉细节）。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「下采样」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    nw = _取正数("下采样", "宽", [图, 宽, 高], 1)
    nh = _取正数("下采样", "高", [图, 宽, 高], 2)
    _查大小("下采样", nw, nh)
    if nw > 图.宽 or nh > 图.高:
        raise RunValueError(
            f"「下采样」只能缩小：{nw}×{nh} 不能比原图 {图.宽}×{图.高} 大（要放大用「图像.放大」）")
    return _面积平均(图, nw, nh)


def _最近邻(图: JishiImage, 新宽: int, 新高: int) -> JishiImage:
    w, h, c = 图.宽, 图.高, 图.通道
    nw, nh = 新宽, 新高
    源 = 图.像素
    出 = bytearray(nw * nh * c)
    for ty in range(nh):
        sy = ty * h // nh
        for tx in range(nw):
            sx = tx * w // nw
            源基 = (sy * w + sx) * c
            目标 = (ty * nw + tx) * c
            出[目标:目标 + c] = 源[源基:源基 + c]
    return JishiImage(nw, nh, c, bytes(出))


def 放大(图: JishiImage, 宽: int, 高: int) -> JishiImage:
    """放大到 `宽×高`：**最近邻**（每个像素复制成一块，边界是硬的）。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「放大」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    nw = _取正数("放大", "宽", [图, 宽, 高], 1)
    nh = _取正数("放大", "高", [图, 宽, 高], 2)
    _查大小("放大", nw, nh)
    if nw < 图.宽 or nh < 图.高:
        raise RunValueError(
            f"「放大」只能放大：{nw}×{nh} 不能比原图 {图.宽}×{图.高} 小（要缩小用「图像.下采样」）")
    return _最近邻(图, nw, nh)


def _转灰度(图: JishiImage) -> JishiImage:
    if 图.通道 == 1:
        return JishiImage(图.宽, 图.高, 1, 图.像素)
    源 = 图.像素
    出 = bytearray(图.宽 * 图.高)
    for i in range(图.宽 * 图.高):
        o = i * 4
        r, g, b = 源[o], 源[o + 1], 源[o + 2]
        出[i] = (299 * r + 587 * g + 114 * b + 500) // 1000
    return JishiImage(图.宽, 图.高, 1, bytes(出))


def 灰度(图: JishiImage) -> JishiImage:
    """转成 1 通道灰度图：`(299 红 + 587 绿 + 114 蓝 + 500) / 1000`（与 PIL 的 `L` 同一式子）。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「灰度」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    return _转灰度(图)


def 二值(图: JishiImage, 阈值: int = 128) -> JishiImage:
    """转成 1 通道**黑白图**：灰度值 ≥ `阈值` 给 255，否则 0（`阈值` 默认 128）。"""
    if not isinstance(图, JishiImage):
        raise RunTypeError(
            f"「二值」要一个图像，但收到「{_display(图)}」（{type_name(图)}）")
    if 阈值 is None:
        阈 = 128
    elif isinstance(阈值, bool) or not isinstance(阈值, int):
        raise RunTypeError(
            f"「二值」的阈值要是整数，但收到「{_display(阈值)}」（{type_name(阈值)}）")
    else:
        阈 = 阈值
    if not (0 <= 阈 <= 255):
        raise RunValueError(f"「二值」的阈值要在 0–255 之间（收到 {阈}）")
    灰 = _转灰度(图)
    出 = bytes(255 if v >= 阈 else 0 for v in 灰.像素)
    return JishiImage(灰.宽, 灰.高, 1, 出)
