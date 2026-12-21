# -*- coding: utf-8 -*-
"""基石标准库：编码。base64 / 十六进制 / URL 的编解码。

**为什么需要**：数据交换到处都要编解码，而 `加密` 模块只有摘要（md5/sha…）——
想把图片存成文本、把中文放进 URL、把字节打印出来，之前都得自己手写。

名字里的「编码」两字容易和「字符编码（UTF-8/GBK）」混，所以字符编码相关的
函数单独一组，名字带「文本」前缀，一看就知道是干什么的。

M113 起有了 **`字节`** 类型（见 `docs/设计决策.md` D79），本模块的
**解码方向一律返回字节**（以前返回「0-255 的整数列表」—— 那是没有字节类型时的
凑合）；编码方向的入参同时接受文本、字节与 0-255 的整数列表（老写法不报废）。
"""

from __future__ import annotations

import base64 as _py_b64
import binascii as _py_binascii
import urllib.parse as _py_url

from ..errors import RunValueError
from ..runtime import JishiBytes
from . import _gbk_table as _gbk

__all__ = [
    "base64编码", "base64解码", "十六进制编码", "十六进制解码",
    "url编码", "url解码", "文本字节", "字节文本",
    "GBK文本", "文本GBK",
]


def _to_bytes(值, 名字: str) -> bytes:
    """文本按 UTF-8 转字节；字节原样；0-255 的整数列表逐个收。"""
    if isinstance(值, str):
        return 值.encode("utf-8")
    if isinstance(值, JishiBytes):
        return 值.value
    if isinstance(值, bytes):
        return 值
    if isinstance(值, list):
        out = bytearray()
        for i, v in enumerate(值):
            if isinstance(v, bool) or not isinstance(v, int):
                raise RunValueError(
                    f"「{名字}」里第 {i + 1} 个不是 0-255 的整数：{v}")
            if not 0 <= v <= 255:
                raise RunValueError(
                    f"「{名字}」里第 {i + 1} 个超出范围（要 0-255）：{v}")
            out.append(v)
        return bytes(out)
    raise RunValueError(f"「{名字}」要传文本、字节或 0-255 的整数列表")


def _want_bytes(值, 名字: str) -> bytes:
    """解码类函数**只收**文本/字节——列表也能收，但要说清楚是啥。"""
    if isinstance(值, str):
        # 解码输入必须是 ASCII 可见字符（base64 / hex 都是）；中文会报错，
        # 这里提前给一句人话，而不是让底层抛 UnicodeEncodeError。
        try:
            return 值.encode("ascii")
        except UnicodeEncodeError:
            raise RunValueError(
                f"「{名字}」的内容应当是 base64 / 十六进制字符，"
                f"但里面出现了非 ASCII 字符")
    if isinstance(值, (JishiBytes, bytes)):
        return _to_bytes(值, 名字)
    if isinstance(值, list):
        return _to_bytes(值, 名字)
    raise RunValueError(f"「{名字}」要传文本或字节")


def base64编码(值) -> str:
    """把文本或字节编码成 base64 文本（标准字母表，**带 `=` 填充**）。

    base64 用 64 个可见字符表示任意字节，适合把二进制塞进文本协议
    （JSON / 配置文件 / URL 参数）。代价是体积涨约 1/3。
    """
    return _py_b64.b64encode(_to_bytes(值, "base64编码")).decode("ascii")


def base64解码(值) -> JishiBytes:
    """把 base64 文本还原成**字节**。

    返回字节而不是文本：base64 里装的可能是任意二进制（图片、压缩包…），
    不一定能当文本读。要当文本用就再套一层 `编码.字节文本()`。
    """
    raw = _want_bytes(值, "base64解码")
    原文 = raw.decode("ascii", "replace")
    try:
        return JishiBytes(_py_b64.b64decode(raw, validate=True))
    except (_py_binascii.Error, ValueError):
        # ⚠️ 报错文案**要与 Rust / Node 逐字相同**（四引擎对拍比 stderr）——
        # 所以只报原文，不把底层的异常细节（英文）带出来。
        raise RunValueError(f"这不是合法的 base64 内容：{原文}")


def 十六进制编码(值, 大写: bool = False) -> str:
    """把文本或字节编码成十六进制文本。默认小写。

    要看「字节里到底是些什么」就用它——显示里的 `字节(…)` 是**截断**过的。
    """
    hexed = _to_bytes(值, "十六进制编码").hex()
    return hexed.upper() if 大写 else hexed


def 十六进制解码(值) -> JishiBytes:
    """把十六进制文本还原成**字节**（源码里「写死一串字节」就靠它）。

    允许中间有空格和 `0x` 前缀（从别处抄来的十六进制常常带着这些），
    也允许奇数长度（前面补一个 0，`"abc"` 当成 `0abc`）。
    """
    raw = _want_bytes(值, "十六进制解码")
    原文 = raw.decode("ascii", "replace")
    text = raw.decode("ascii", "strict").replace(" ", "").replace("\t", "")
    text = text.replace("0x", "").replace("0X", "").replace(",", "")
    if not text:
        return JishiBytes()
    if len(text) % 2:
        text = "0" + text
    try:
        return JishiBytes(bytes.fromhex(text))
    except ValueError:
        # 同 `base64解码`：文案要与 Rust / Node 逐字相同，只报原文
        raise RunValueError(f"这不是合法的十六进制内容：{原文}")


def url编码(值, 保留斜杠: bool = True) -> str:
    """把文本编码成可以安全放进 URL 的形式（中文会变成 `%E4%B8%AD` 这样）。

    默认**保留 `/`**（拼路径时常用）；要整段当查询参数传就设 `保留斜杠=假`。
    """
    safe = "/" if 保留斜杠 else ""
    return _py_url.quote(str(值), safe=safe)


def url解码(值) -> str:
    """把 URL 编码的文本还原（`%E4%B8%AD` → `中`）。"""
    if not isinstance(值, str):
        raise RunValueError("「url解码」要传文本")
    try:
        return _py_url.unquote(值, errors="strict")
    except (UnicodeDecodeError, ValueError):
        # 同 base64 / 十六进制：只报原文，不带底层异常细节（三边文案要一致）
        raise RunValueError(f"这不是合法的 URL 编码内容：{值}")


def 文本字节(值) -> JishiBytes:
    """把文本按 UTF-8 转成**字节**。

    想「看一个中文字占几个字节」就 `长度(编码.文本字节("中"))`（给 3）。
    """
    if not isinstance(值, str):
        raise RunValueError("「文本字节」要传文本")
    return JishiBytes(值.encode("utf-8"))


def 字节文本(值, 容错=False) -> str:
    """把字节按 UTF-8 还原成文本。

    默认**严格**：解不出合法 UTF-8（比如截断了一半的中文）时**明确报错**，不返回乱码。
    给 `容错=真` 时把非法字节替换成 `U+FFFD`（`�`，M325）—— 与 Rust 的
    `from_utf8_lossy` 同一口径（按 Unicode「最长合法前缀」逐段替换，两宿主逐字节一致）。
    读源码 / 日志这类「宁可坏一个字也别整份拿不到」的场合用它。
    """
    raw = _to_bytes(值, "字节文本")
    if 容错:
        return raw.decode("utf-8", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        # ⚠️ **不要把 Python 的 codec 细节（英文）带出来** —— 报错文案要与
        # Rust / Node 逐字相同（四引擎对拍比 stderr）。2026-10-15（M113）修：
        # 以前这条会漏出 `'utf-8' codec can't decode byte 0xff …`。
        raise RunValueError(
            "这些字节不是合法的 UTF-8 文本（可能被截断或本来就是二进制）")


def GBK文本(值) -> str:
    """把 **GBK 编码的字节**还原成文本（国内大量老的 CSV / TXT 就是 GBK）。

    解不出来时**明确报错**，不返回乱码 —— 与 `字节文本` 同一个规矩。

    ⚠️ **M204 起不再用 Python 自带的 `gbk` codec**：那是传统 GBK，在 GB18030 的
    少数边缘码位（`A6 D9` → U+FE10 vs PUA、`A3 A0` → U+3000 vs U+E5E5）上与
    WHATWG（= Rust 侧 + 浏览器）不一致。三端统一走 `_gbk_table`（生成物）。
    """
    raw = bytes(_to_bytes(值, "GBK文本"))
    out = []
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        i += 1
        if b < 0x80:
            out.append(chr(b))
            continue
        if b == 0x80:
            out.append("\u20ac")
            continue
        if not (0x81 <= b <= 0xFE) or i >= n:
            raise RunValueError(
                "这些字节不是合法的 GBK 文本（可能有截断，或其实是别的编码）")
        b2 = raw[i]
        i += 1
        if not (0x40 <= b2 <= 0xFE) or b2 == 0x7F:
            raise RunValueError(
                "这些字节不是合法的 GBK 文本（可能有截断，或其实是别的编码）")
        cp = _gbk.码号到码位((b << 8) | b2)
        if cp == 0:
            raise RunValueError(
                "这些字节不是合法的 GBK 文本（可能有截断，或其实是别的编码）")
        out.append(chr(cp))
    return "".join(out)


def 文本GBK(值) -> JishiBytes:
    """把文本按 **GBK** 转成字节（写给只认 GBK 的旧软件用）。

    ⚠️ GBK 装不下的字符（表情符号、生僻字）会**明确报错**，不静默换成 `?`。
    ⚠️ M204 起与 Rust 侧同一张 WHATWG 表（含 `U+20AC → 0x80` 与 18 个 PUA 编码专用项）。
    """
    if not isinstance(值, str):
        raise RunValueError("「文本GBK」要传文本")
    反查 = _gbk.反查表()
    出 = bytearray()
    for ch in 值:
        cp = ord(ch)
        if cp < 0x80:
            出.append(cp)
            continue
        码 = 反查.get(cp)
        if not 码:
            raise RunValueError("这段文本里有 GBK 表示不了的字符（比如表情符号）")
        if 码 < 0x100:
            出.append(码)
        else:
            出.append(码 >> 8)
            出.append(码 & 0xFF)
    return JishiBytes(bytes(出))
