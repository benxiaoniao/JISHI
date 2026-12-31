# -*- coding: utf-8 -*-
"""基石标准库：HTTP 服务端（M115）。起一个**只监听本机**的小服务。

分两半，边界如实说：

| 一半 | 函数 | 哪些平台能跑 |
|---|---|---|
| **纯协议核心**（只是文本处理） | `解析请求` / `构造响应` | **四个引擎都能跑** ⇒ 进语料、逐字节对拍 |
| **真服务端**（要 socket） | `启动` / `空闲端口` | **Python / Rust / C VM** 能起；<br>**Node 宿主**与**浏览器试玩页（wasm）明确报错** |

⚠️ 为什么 Node 起不了：`node:http` 是**异步 + 事件循环**，而基石的 VM 是**同步**的
—— 没有「同步泵事件循环」的 API，阻塞住了事件循环就跑不动（除非把服务端塞到子进程里，
那又调不到你的基石函数了）。取舍见 `docs/设计决策.md` **D81**。

## 三条约定（跨引擎一致的前提）

1. **只监听 `127.0.0.1`** —— 局域网里的手机连不上，这是**安全默认**。
2. **一问一答就关**（`Connection: close`，不做 keep-alive）—— 本地小服务够用，
   而且「一个请求 = 一次 `处理函数` 调用」，行为最好推理。
3. **正文按 UTF-8**：不是合法 UTF-8 的字节会被替换成 `` （本地小服务面向文本；
   要传二进制用 `编码.base64编码` 转一道）。

## 典型用法

```python
导入 HTTP服务端

函数 处理(请求):
    如果 请求["路径"] == "/":
        返回 {"正文": "<h1>你好</h1>", "内容类型": "text/html; charset=utf-8"}
    返回 {"状态": 404, "正文": "没有这一页"}

HTTP服务端.启动(8000, 处理, 最多请求数=1)   # 收 1 个请求就**干净退出**
```
"""

from __future__ import annotations

import os as _os
import select as _py_select
import socket
from urllib.parse import unquote_to_bytes

from ..errors import RunTypeError, RunValueError
from ..runtime import type_name, JishiBytes

__all__ = ["解析请求", "构造响应", "启动", "启动非阻塞", "空闲端口", "服务句柄",
           "文件响应", "流响应"]

#: 状态码 → 原因短语。**认不得的状态码就留空**（不硬编一个假的英文短语）。
_原因 = {
    200: "OK", 201: "Created", 202: "Accepted", 204: "No Content",
    206: "Partial Content",
    301: "Moved Permanently", 302: "Found", 303: "See Other",
    304: "Not Modified", 307: "Temporary Redirect", 308: "Permanent Redirect",
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
    404: "Not Found", 405: "Method Not Allowed", 408: "Request Timeout",
    409: "Conflict", 413: "Content Too Large", 415: "Unsupported Media Type",
    416: "Range Not Satisfiable",
    429: "Too Many Requests",
    500: "Internal Server Error", 501: "Not Implemented",
    502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout",
}

_默认内容类型 = "text/plain; charset=utf-8"

#: 响应的**头名字**里不许用户自己写的（框架自己填，再写一遍会打架）。
#: ⚠️ 与 `网络` 模块那条对称：**头名与头值都只能是 ASCII / latin-1**。
_自填 = {"content-length", "content-type", "connection"}


def _要整数(值, 谁: str) -> int:
    """**只收整数**（布尔、浮点、文本都不收）—— 三宿主同一句文案。

    ⚠️ 不能用 `int(值)`：它会把 `200.5` 悄悄截成 `200`、把 `"8000"` 也认了，
    那样 Python 收、Rust / Node 不收，同一段程序换个引擎就报错。
    """
    if isinstance(值, bool) or not isinstance(值, int):
        raise RunTypeError(f"{谁}要是整数")
    return 值


def _要文本(值, 谁: str) -> str:
    if isinstance(值, str):
        return 值
    raise RunTypeError(f"{谁}要是文本，得到了「{type_name(值)}」")


def _要字典(值, 谁: str) -> dict:
    if 值 is None:
        return {}
    if isinstance(值, dict):
        return 值
    raise RunTypeError(f"{谁}要是一个字典，得到了「{type_name(值)}」")


def _解百分号(片段: str) -> str:
    """`%XX` 解码（UTF-8）。⚠️ **`+` 不当作空格** —— 与 `编码.url解码` 一个口径。"""
    return unquote_to_bytes(片段).decode("utf-8", "replace")


def _去空白(文本: str) -> str:
    """去两端空白 —— **只去空格与制表符**。

    ⚠️ 不能用 `str.strip()`：它按**全 Unicode 空白**去，各语言那张表**对不齐**
    （M107 `html` 那条教训同族：`isspace` / `\\s` 在 U+001C–1F、U+0085 上不一样）。
    """
    return 文本.strip(" \t")


def _切段(文本: str) -> list:
    """按**空格 / 制表符**切（丢掉空段）。请求行用它，同样是为了跨语言对齐。"""
    清洗 = _去空白(文本).replace("\t", " ")
    return [p for p in 清洗.split(" ") if p]


def 解析请求(请求文本, 正文字节=None) -> dict:
    """把一段**原始 HTTP 请求**文本解析成字典。纯函数，不碰 socket。

    🔴 **M263：第二参 `正文字节`（可选）** —— 给了就在返回字典里多一个
    `"正文字节"` 字段（真正的字节，**不经过 UTF-8**）。

    **为什么需要**：`正文` 那个字段是**文本**，而 HTTP 的正文本来可以是任意字节
    （上传的图片、压缩包）。以前 `解析请求` 只收文本、内部又按 UTF-8 解一遍，
    **二进制在第一道关就被替换成 U+FFFD 了** —— 用户「传上去了」，打开却是坏的。

    ⚠️ **第二参不传时，返回的字典与以前逐字节相同**（不多那个键）——
    所以老代码一个字都不用改。`启动` / `启动非阻塞` 起的服务**会自动传**，
    所以处理函数拿到的请求里**一定有 `正文字节`**。

    返回 `{"方法", "路径", "查询", "版本", "请求头", "正文"}`：

    - `请求头` 的名字**统一成小写**（HTTP 头名本来就不区分大小写）；
    - `查询` 是 `?a=1&b=2` 解出来的字典（值做过 `%XX` 解码）；
    - 头与正文按 `\\r\\n\\r\\n` 分开；正文按 UTF-8 解（不合法就替换）。
    """
    原始 = _要文本(请求文本, "「解析请求」的参数")
    if "\r\n\r\n" in 原始:
        头部, 文本正文 = 原始.split("\r\n\r\n", 1)
    else:
        头部, 文本正文 = 原始, ""
    行们 = 头部.split("\r\n")
    if not 行们 or not _去空白(行们[0]):
        raise RunValueError("这不是一个 HTTP 请求：第一行是空的")
    # M340（D195）：**请求行只认 ASCII**（HTTP 规范）。原始非 ASCII 字节（中文原样进
    # 请求行、或 0xFF 这类非法字节）在解析阶段就报错 —— 纯函数抛值错误、服务端回 400
    # 并关连接（磐石 O-25：以前整台单线程服务会被一行非法字节拖住）。与 Rust 侧同文案。
    if any(ord(c) > 0x7F for c in 行们[0]):
        raise RunValueError(
            "请求行里有非 ASCII 字节（HTTP 请求行只认 ASCII）",
            hint="路径里的中文先做百分号编码（编码.url编码）再拼请求行；浏览器会自动编码",
        )
    # M374：请求行有控制字符 / 格式不对 / 方法或版本不合法 → 一律值错误
    # （服务端回 400 并关连接，不拖住单线程服务）。与 Rust 侧同一套句文案。
    if any((ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F for c in 行们[0]):
        raise RunValueError(
            "请求行里有控制字符（不是合法的 HTTP 请求行）",
            hint="第一行该是「方法 路径 版本」，用空格分隔，以回车换行结束",
        )
    # M340（D195）：**`正文` / `正文字节` 两路统一**（与 Rust 侧同口径）：
    # - 给了 `正文字节`（真实 socket 恒给；纯函数给了第二参）：`正文字节` = 原样字节，
    #   `正文` = **能按严格 UTF-8 解码时给文本，否则给空串**（不把二进制替换成 U+FFFD
    #   混进文本；二进制请读 `正文字节`）。正文来源以字节为准。
    # - 没给（纯函数老调用）：`正文` 取请求文本里空行后的部分，**不加 `正文字节` 键**。
    体值 = None
    if 正文字节 is not None:
        if isinstance(正文字节, JishiBytes):
            体值 = 正文字节.value
        elif isinstance(正文字节, (bytes, bytearray)):
            体值 = bytes(正文字节)
        elif isinstance(正文字节, str):
            体值 = 正文字节.encode("utf-8")
        else:
            raise RunTypeError(
                "「解析请求」的第二参要是文本或字节，"
                f"得到了「{type_name(正文字节)}」")
        try:
            正文 = 体值.decode("utf-8")
        except UnicodeDecodeError:
            正文 = ""
    else:
        正文 = 文本正文
    首行 = _切段(行们[0])
    if len(首行) < 2 or len(首行) > 3:
        raise RunValueError(
            f"这不是一个 HTTP 请求：第一行该是「方法 路径 版本」，现在是「{行们[0]}」")
    方法 = 首行[0]
    if not _是头名(方法):
        raise RunValueError(
            "请求方法「" + 方法 + "」不合法（只能是 ASCII 字母数字与 `!#$%&'*+-.^_`|~`）")
    目标 = 首行[1]
    if not (目标.startswith("/") or 目标 == "*"
            or 目标.startswith("http://") or 目标.startswith("https://")):
        raise RunValueError(
            "请求目标「" + 目标 + "」不合法（路径要以 / 开头，像 GET /路径 HTTP/1.1）")
    版本 = 首行[2] if len(首行) > 2 else "HTTP/1.1"
    if len(首行) > 2 and not _合法版本(版本):
        raise RunValueError(f"HTTP 版本「{版本}」不合法（要像 HTTP/1.1）")
    if "?" in 目标:
        路径, 查询串 = 目标.split("?", 1)
    else:
        路径, 查询串 = 目标, ""
    查询 = {}
    # 🔴 **M268：`?a=1&a=2` 的两个值都要能拿到**。
    # 以前同名键只留**最后一个**（字典覆盖）—— 多选复选框/多标签筛选直接丢数据，
    # 而且丢得很安静（不报错，只是少了一个）。
    #
    # 口径：`查询` 保持老行为（后值覆盖）；`查询多值` 是新键，每个键都在。
    查询多值 = {}
    for 片段 in 查询串.split("&"):
        if not 片段:
            continue
        键, _, 值 = 片段.partition("=")
        键 = _解百分号(键)
        值 = _解百分号(值)
        查询[键] = 值
        查询多值.setdefault(键, []).append(值)
    请求头 = {}
    for 行 in 行们[1:]:
        行 = _去空白(行)
        if not 行:
            continue
        if ":" not in 行:
            raise RunValueError(f"请求头这一行没有冒号：「{行}」")
        名字, _, 值 = 行.partition(":")
        请求头[_去空白(名字).lower()] = _去空白(值)
    结果 = {
        "方法": 方法,
        # M374：原始 HTTP 方法（框架可能把 HEAD 改成 GET 去匹配路由——要看真正的方法读这个）
        "原始方法": 方法,
        "路径": _解百分号(路径),
        "查询": 查询,
        # 🔴 M268：同名键的**全部**值（`查询` 是「后值覆盖」的老行为）。
        "查询多值": 查询多值,
        "版本": 版本,
        "请求头": 请求头,
        "正文": 正文,
    }
    # 🔴 M263：**只在调用方给了字节时才加这个键** —— 老调用方的返回逐字节不变。
    if 体值 is not None:
        结果["正文字节"] = JishiBytes(体值)
    return 结果


def 文件响应(文件路径, 内容类型: str = "application/octet-stream",
             头=None, 状态: int = 200) -> dict:
    """**流式文件应答**（M374）：返回一个「文件应答」字典，直接 `返回` 即可。

    服务端拿到它以后**按 64 KiB 块从磁盘读出来发**（不把整文件读进内存），并且
    自动处理这几件事（两宿主同口径）：

    - **HEAD**：保留 `Content-Length` / `ETag` / `Content-Type` 等头，**不发正文**；
    - **Range**：`Range: bytes=起-止` / `bytes=起-` / `bytes=-后N字节` → `206` +
      `Content-Range` + `Accept-Ranges: bytes`（只发那一段；多段 Range 暂按整文件 `200` 回）；
      范围不可满足 → `416` + `Content-Range: bytes */大小`；
    - **ETag / 304**：自动按「大小-修改秒」生成 `ETag`（`头` 里自己给了就用你的）；
      `If-None-Match` 命中 → `304`（无正文）；
    - 文件不存在 / 不是普通文件 → `404`（正文 `文件不存在：<路径>`）。

    `文件路径` 要给文本；`内容类型` 默认 `application/octet-stream`；`头` 与
    `构造响应` 同口径（字典或 `[名字, 值]` 对列表，不许写 Content-Length /
    Content-Type / Connection）；`状态` 默认 200（100–599）。

    例：`返回 HTTP服务端.文件响应(路径.连接("发布包", 名), "application/octet-stream")`。
    """
    路径文本 = _要文本(文件路径, "「文件响应」的文件路径")
    if not 路径文本:
        raise RunValueError("「文件响应」的文件路径不能是空串")
    类型文本 = _要文本(内容类型, "「文件响应」的内容类型")
    _头对们(头)                                   # 当场校验（与 构造响应 同口径）
    码 = _要整数(状态, "状态码")
    if not 100 <= 码 <= 599:
        raise RunValueError(f"状态码要在 100–599 之间，现在是 {码}")
    结果 = {"文件": 路径文本, "内容类型": 类型文本, "状态": 码}
    if 头 is not None:
        结果["头"] = 头
    return 结果


def 流响应(下一块, 状态: int = 200,
           内容类型: str = "text/plain; charset=utf-8", 头=None) -> dict:
    """**分块流式应答**（M374，chunked / SSE）：返回 `{"状态", "内容类型", "流"}`。

    `下一块` 要给一个**函数**：服务端反复调它，每次要一块（文本或字节）；
    返回 `空`（或空块）表示结束。服务端用 `Transfer-Encoding: chunked` 边到边发
    （没有 `Content-Length`），两宿主（Rust / Python，阻塞与非阻塞）一致。
    `HEAD` 请求保留响应头但不调 `下一块`、不发正文。

    等价于手写 `{"状态": …, "内容类型": …, "流": 下一块}`；用这个函数能**当场**
    校验参数（`下一块` 不是函数、状态码越界、头不合法都会立刻报中文错）。

    例：

    ```jishi
    令 i = 0
    函数 下一块():
        全局 i
        i += 1
        如果 i > 3：返回 空
        返回 "data: 第" + 文本(i) + "条\n\n"
    返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")
    ```
    """
    if not callable(下一块):
        raise RunTypeError(
            "「流响应」的 `下一块` 要给一个**函数**：每次调它产一块，返回 空 表示结束")
    码 = _要整数(状态, "状态码")
    if not 100 <= 码 <= 599:
        raise RunValueError(f"状态码要在 100–599 之间，现在是 {码}")
    类型文本 = _要文本(内容类型, "「流响应」的内容类型")
    _头对们(头)
    结果 = {"状态": 码, "内容类型": 类型文本}
    if 头 is not None:
        结果["头"] = 头
    结果["流"] = 下一块
    return 结果


# ⚠️ 默认值写**字面量**而不是 `_默认内容类型` 那个常量：语言卡的签名是
#    从 AST 反解的，常量名会原样漏进卡片（模型看到「内容类型=_默认内容类型」
#    只会一脸问号）。
def _头对们(头) -> list:
    """`头` → 「名字, 值」对的列表。**两种写法**（M219）：

    ```jishi
    {"X-A": "1"}                                    # 字典：同名字不能重复
    [["Set-Cookie", "a=1"], ["Set-Cookie", "b=2"]]  # 对列表：同名可重复、顺序即写入顺序
    ```

    🔴 为什么非要对列表：**两个 `Set-Cookie` 塞不进字典**（键相同就覆盖一个），
    而多 Cookie 是登录会话的常规做法。
    """
    if 头 is None:
        return []
    对们 = []
    if isinstance(头, dict):
        for 名字, 值 in 头.items():
            对们.append((str(名字), str(值)))
    elif isinstance(头, (list, tuple)):
        for 项 in 头:
            if not isinstance(项, (list, tuple)):
                raise RunTypeError(
                    "「头」列表里每一项都要是 `[名字, 值]`，"
                    f"得到了「{type_name(项)}」")
            if len(项) != 2:
                # ⚠️ 「项数不对」是**值**的问题（结构对了、数量错了），
                # 与另外两个宿主同一口径（`类型错误` 留给「压根不是列表」）
                raise RunValueError("「头」列表里每一项都要是 `[名字, 值]`（两项）")
            对们.append((str(项[0]), str(项[1])))
    else:
        raise RunTypeError(
            "「头」要是一个字典或 `[名字, 值]` 的列表，"
            f"得到了「{type_name(头)}」")
    for 键, 值 in 对们:
        if 键.lower() in _自填:
            raise RunValueError(
                f"「{键}」由框架自己填，不要在「头」里再写一遍")
        # 🔴 M235（W18）：头名仍限 ASCII token，**头值放开成 UTF-8**。
        # 原来这里是 `键.isascii() and 值.isascii()`，两个问题：
        #   ① 中文头值报 E2002（真实项目要回中文提示头，绕不过）；
        #   ② `isascii()` 拦不住 `\r\n`（它们本身是 ASCII）⇒ 头值注入。
        # 详细理由见 `rust/src/stdlib/server.rs` 同名注释（两侧必须同一口径）。
        if not _是头名(键):
            raise RunValueError(
                f"响应头名「{键}」不合法",
                hint="头名只能是 ASCII 字母数字与 `!#$%&'*+-.^_`|~`（不能有空格/冒号/中文）；"
                     "中文请放在头值里",
            )
        if not _是头值(值):
            raise RunValueError(
                f"响应头「{键}」的值里有换行或控制字符",
                hint="头值可以是中文（按 UTF-8 发），但不能含 `\\r` / `\\n` / NUL —— "
                     "那会造出额外的响应头",
            )
    return 对们


def _是头名(s: str) -> bool:
    """头名是不是合法的 RFC 7230 token（`tchar`）。"""
    if not s:
        return False
    允 = set("!#$%&'*+-.^_`|~")
    return all(c.isascii() and (c.isalnum() or c in 允) for c in s)


def _是头值(s: str) -> bool:
    """头值是否安全：允许任意 UTF-8，但**不许控制字符**（`\\t` 除外）。"""
    return all(c == "\t" or (ord(c) >= 0x20 and ord(c) != 0x7F) for c in s)


def _合法版本(s: str) -> bool:
    """HTTP 版本号：`HTTP/主.次`（主次都是 ASCII 数字，如 `HTTP/1.1`）。"""
    if not s.startswith("HTTP/"):
        return False
    余 = s[5:]
    if "." not in 余:
        return False
    大, 小 = 余.split(".", 1)
    return (bool(大) and bool(小)
            and 大.isascii() and 大.isdigit() and 小.isascii() and 小.isdigit())


def 构造响应(状态: int = 200, 正文="",
             内容类型: str = "text/plain; charset=utf-8", 头=None):
    """把「状态 + 正文 + 头」拼成一段**完整的 HTTP 响应**。纯函数。

    `Content-Length` 按**字节**算（不是字符数）—— 中文正文才不会截断。

    `正文` 可以是**字节**（M219：PNG / wasm / 字体这类二进制资产），
    这时返回值也是**字节** —— 二进制数据用文本装不下。给了文本就回文本。

    `头` 里**不许**再写 `Content-Type` / `Content-Length` / `Connection`
    （框架自己填），写了会明确报错。

    🔴 **头名与头值不是一套规则**（M235 定的，M265 补的说明）：

    | | 允许 | 为什么 |
    |---|---|---|
    | **头名** | 只能是 RFC 7230 的 **token**（ASCII 字母数字 + `!#$%&'*+-.^_`|~`） | 中文头名浏览器/代理都不认，写了也没用 |
    | **头值** | **可以是 UTF-8**（中文能写），但不许有换行/控制字符 | 换行会**注入新头**（响应拆分攻击），必须挡 |

    ⚠️ **中文「文件名」不能直接塞进 `filename=`** —— HTTP 头是字节，
    浏览器按 latin-1 解，直接写中文在部分浏览器上会变成乱码。**按 RFC 6266 双写**：

    ```jishi
    导入 编码
    # 中文名要 URL 编码（这里是「报告.txt」），再前面缩一个 ASCII 名兜底
    令 处置 = "attachment; filename=\"report.txt\"; " +
               "filename*=UTF-8''" + 编码.url编码("报告.txt", 假)
    令 应 = HTTP服务端.构造响应(200, 文件字节, "application/octet-stream",
                                {"Content-Disposition": 处置})
    ```

    ⇒ 老浏览器用 `filename=`（ASCII），新浏览器优先用 `filename*=`（UTF-8）。
    两边都能下到东西，不会出现「文件名变成一串 %E6%8A%A5」那种。
    """
    码 = _要整数(状态, "状态码")
    if not 100 <= 码 <= 599:
        raise RunValueError(f"状态码要在 100–599 之间，现在是 {码}")
    字节正文 = isinstance(正文, (bytes, bytearray, JishiBytes))
    if isinstance(正文, JishiBytes):
        数据 = 正文.value
    elif 字节正文:
        数据 = bytes(正文)
    elif 正文 is None:
        数据 = b""
    elif isinstance(正文, str):
        数据 = 正文.encode("utf-8")
    else:
        raise RunTypeError(
            f"「构造响应」的正文要是文本或字节，得到了「{type_name(正文)}」")
    类型 = _要文本(内容类型, "「构造响应」的内容类型")
    自定义 = _头对们(头)
    短语 = _原因.get(码, "")
    行们 = [f"HTTP/1.1 {码}" + (f" {短语}" if 短语 else "")]
    行们.append(f"Content-Type: {类型}")
    行们.extend(f"{键}: {值}" for 键, 值 in 自定义)
    行们.append(f"Content-Length: {len(数据)}")
    行们.append("Connection: close")
    头字节 = ("\r\n".join(行们) + "\r\n\r\n").encode("utf-8")
    出 = 头字节 + 数据
    return JishiBytes(出) if 字节正文 else 出.decode("utf-8", "replace")


def _要可调用(值):
    if 值 is None or not callable(值):
        raise RunTypeError(
            "「启动」要一个**处理函数**：它收一个「请求」字典，返回响应"
            "（文本，或 {状态, 正文, 内容类型, 头} 字典）")
    return 值


def _错误首行(错) -> str:
    """错误的第一行，形状与 `打印(e)` 一致：`错误 E2001：不能除以零`。"""
    标题 = getattr(错, "title", "") or "错误"
    码 = getattr(错, "code", "") or ""
    头 = f"错误 {码}：{标题}" if 码 else f"错误：{标题}"
    正文 = str(错.message or "")
    if not 正文 or 正文 == 标题:
        return 头
    return f"{头}（{正文}）"


def _主机(值) -> str:
    """`主机` 参数 → 绑定地址。`空` / 不给 ⇒ `127.0.0.1`（**安全默认**）。

    🔴 **M266**：以前写死 `127.0.0.1` —— 「局域网演示 / 手机调试」第一步就卡住，
    而服务端**一切正常**（最难查的那类）。

    - 不给 / `空` ⇒ `127.0.0.1`（只有本机能连，**默认不变**）
    - `"0.0.0.0"` ⇒ 监听全部 IPv4（局域网/手机能连）
    - `"::"` ⇒ 监听全部 IPv6
    - 其他 ⇒ 原样交给系统（写错会得到「地址不可用」）
    """
    if 值 is None:
        return "127.0.0.1"
    t = str(值).strip()
    return t or "127.0.0.1"


def _把应答变成字节(应答):
    """处理函数的返回值 → 完整响应**字节**。三种写法都收：

    - **文本** —— 你自己拼好的完整响应（用 `构造响应`）；
    - **字节** —— 同上，只是二进制（`构造响应(…, 字节正文)` 给的）；
    - **字典** —— `{状态, 正文, 内容类型, 头}`，框架替你拼（日常用这种）。

    📌 文本与字节**同一个意思**（都是整个响应）：同一个位置按类型换意思正是
    D89 禁的那种，人（和模型）一定会猜错一次。

    🔴 **M264：写到 socket 之前先验「它真的像响应」。**

    以前不管返回什么都原样写回：`返回 "HELLO"` / `返回 编码.文本字节(...)` 时，
    客户端收到的是一段**没有状态行**的字节 —— 浏览器与 `http.client` 解析不了，
    表现是「连接被重置」。**比断连更难查**：服务端一行日志都没有。

    现在开头不是 `HTTP/` 就**报错说出来**（走 500 那条路，客户端能看到）。

    ⚠️ 为什么不「字节自动当正文包一层」：那会让**同一个返回值位置按类型换意思**
    （文本=完整响应、字节=正文），正是 D89 禁的那种。想发正文就用字典
    `{"正文": 字节, "内容类型": "…"}` 或 `构造响应(…)`。

    ⚠️ **M374**：流式应答（`{"流": …}` / `流响应(...)`）与文件应答
    （`{"文件": …}` / `文件响应(...)`）**不走这里** —— 它们由服务端循环直接写
    socket（chunked / 按块读文件）。直接调这个函数会报错说明。
    """
    出 = _把应答变成字节_内(应答)
    # ⚠️ `_内` 可能给 `str`（`构造响应` 就是给文本）—— 检查前统一成字节。
    if isinstance(出, str):
        出 = 出.encode("utf-8")
    # 🔴 **只对「字节」检查**（文本的直通是**既有契约**：M218 的
    #    `test_阻塞启动照旧` 就是 `返回 "旧写法还在"` 直通给客户端的）。
    if isinstance(应答, JishiBytes) and 出 and not 出.startswith(b"HTTP/"):
        raise RunValueError(
            "处理函数返回的是「完整响应」，但它没有以 `HTTP/` 开头 —— "
            "想发正文请返回字典 {\"正文\": …, \"内容类型\": …}，"
            "或者用 构造响应(200, 正文)")
    return 出


def _把应答变成字节_内(应答):
    if isinstance(应答, JishiBytes):
        return 应答.value
    if isinstance(应答, (bytes, bytearray)):
        return bytes(应答)
    if isinstance(应答, str):
        return 应答.encode("utf-8")
    if isinstance(应答, dict) and ("流" in 应答 or "文件" in 应答):
        # M374：流式 / 文件应答要交给服务端发送（chunked / 按块读文件），
        # 不能当普通字节响应一次性变成字节。走到这里说明有人绕过了服务端直接调。
        raise RunValueError(
            "流式 / 文件应答（`流` / `文件` 字典）要交给 `HTTP服务端.启动` / `启动非阻塞` 发送，"
            "不能直接变成一段字节")
    if isinstance(应答, dict):
        return 构造响应(
            状态=应答.get("状态", 200),
            正文=应答.get("正文", ""),
            内容类型=应答.get("内容类型", _默认内容类型),
            头=应答.get("头"),
        )
    if 应答 is None:
        return 构造响应()
    raise RunTypeError(
        f"处理函数要返回文本、字节或字典，得到了「{type_name(应答)}」")


def _为字节(值) -> bytes:
    if isinstance(值, (bytes, bytearray)):
        return bytes(值)
    if isinstance(值, str):
        return 值.encode("utf-8")
    return str(值).encode("utf-8")


def _请求方法(请求字典) -> str:
    """请求字典里的「方法」（不是 HEAD 就按普通请求发正文）。"""
    if isinstance(请求字典, dict):
        v = 请求字典.get("方法")
        if isinstance(v, str):
            return v
    return ""


def _去正文_若HEAD(字节: bytes, 请求字典) -> bytes:
    """**HEAD 语义**（M374）：保留 GET 那套响应头（含 `Content-Length`），但不发正文。"""
    if _请求方法(请求字典) != "HEAD":
        return 字节
    if 字节.startswith(b"HTTP/"):
        i = 字节.find(b"\r\n\r\n")
        if i >= 0:
            return 字节[: i + 4]
    return 字节


def _是流式应答(应答) -> bool:
    return isinstance(应答, dict) and "流" in 应答


def _是文件应答(应答) -> bool:
    return isinstance(应答, dict) and "文件" in 应答


def _写头字节(行们: list) -> bytes:
    return ("\r\n".join(行们) + "\r\n\r\n").encode("utf-8")


def _试发(发送, 数据: bytes) -> bool:
    try:
        发送(数据)
        return True
    except OSError:
        return False


#: 文件应答按块读出来发的块大小（64 KiB）—— 大文件下载内存有界（不整文件进内存）。
_文件块大小 = 65536


def _解析范围(值: str, 大小: int):
    """解析单段 `Range: bytes=…`。

    返回：`None` = 忽略（不是单段 bytes= 或语法不对，按整文件 200 回）；
    `"416"` = 语法合法但不可满足；`(起, 止)` = 可满足（闭区间）。
    """
    v = 值.strip()
    if not v.lower().startswith("bytes="):
        return None
    段 = v[6:].strip()
    if not 段 or "," in 段 or "-" not in 段:
        return None
    甲, _, 乙 = 段.partition("-")
    甲 = 甲.strip()
    乙 = 乙.strip()
    if 甲 == "":
        if not (乙 and 乙.isascii() and 乙.isdigit()):
            return None
        n = int(乙)
        if n == 0 or 大小 == 0:
            return "416"
        n = min(n, 大小)
        return (大小 - n, 大小 - 1)
    if not (甲.isascii() and 甲.isdigit()):
        return None
    start = int(甲)
    if 乙 == "":
        end = 大小 - 1
    else:
        if not (乙.isascii() and 乙.isdigit()):
            return None
        end = int(乙)
        if end < start:
            return None
    if 大小 == 0 or start >= 大小:
        return "416"
    if end >= 大小:
        end = 大小 - 1
    return (start, end)


def _写流式(发送, 应答, 请求字典):
    """chunked / SSE：边到边发（M374 起 Python 侧也支持）。

    验证阶段（流不是函数 / 状态码越界 / 头不合法）抛 `JishiError` —— 还没写头，
    调用方能回 500；写头之后出错（生成函数抛错 / 客户端断开）自己收尾不抛。
    """
    生成 = 应答.get("流")
    if not callable(生成):
        raise RunTypeError(
            "「流」要给一个**函数**：每次调它产一块，返回 空 表示结束")
    码 = _要整数(应答.get("状态", 200), "状态码")
    if not 100 <= 码 <= 599:
        raise RunValueError(f"状态码要在 100–599 之间，现在是 {码}")
    类型 = _要文本(应答.get("内容类型", _默认内容类型), "「内容类型」")
    额外 = _头对们(应答.get("头"))
    短语 = _原因.get(码, "")
    行们 = [f"HTTP/1.1 {码} {短语}"]
    行们.append(f"Content-Type: {类型}")
    行们.append("Transfer-Encoding: chunked")
    行们.append("Cache-Control: no-cache")
    行们.append("Connection: close")
    行们.extend(f"{名}: {值}" for 名, 值 in 额外)
    if not _试发(发送, _写头字节(行们)):
        return
    if _请求方法(请求字典) == "HEAD":
        return                                # HEAD：保留头，不调生成函数、不发正文
    for _ in range(100000):
        try:
            块 = 生成()
        except Exception:                     # noqa: BLE001 — 生成函数抛错：头已发，只能收尾
            break
        if 块 is None:
            break
        if isinstance(块, JishiBytes):
            内容 = 块.value
        elif isinstance(块, (bytes, bytearray)):
            内容 = bytes(块)
        elif isinstance(块, str):
            内容 = 块.encode("utf-8")
        else:
            break
        if not 内容:
            break
        if not _试发(发送, f"{len(内容):x}\r\n".encode("ascii")):
            return
        if not _试发(发送, 内容):
            return
        if not _试发(发送, b"\r\n"):
            return
    _试发(发送, b"0\r\n\r\n")


def _写文件(发送, 应答, 请求字典):
    """文件应答：按块流式发送 + ETag/304 + Range 206/416 + HEAD（M374，两宿主同口径）。"""
    路径 = _要文本(应答.get("文件"), "「文件响应」的文件路径")
    if not 路径:
        raise RunValueError("「文件响应」的文件路径不能是空串")
    码 = _要整数(应答.get("状态", 200), "状态码")
    if not 100 <= 码 <= 599:
        raise RunValueError(f"状态码要在 100–599 之间，现在是 {码}")
    类型 = _要文本(应答.get("内容类型", "application/octet-stream"),
                   "「文件响应」的内容类型")
    用户头 = _头对们(应答.get("头"))

    def 发缺文件():
        响 = _为字节(构造响应(404, "文件不存在：" + 路径))
        _试发(发送, 响)

    try:
        import stat as _stat
        st = _os.stat(路径)
        if not _stat.S_ISREG(st.st_mode):
            发缺文件()
            return
    except OSError:
        发缺文件()
        return
    try:
        文件 = open(路径, "rb")
    except OSError:
        发缺文件()
        return
    try:
        大小 = int(st.st_size)
        修改秒 = int(st.st_mtime)
        用户名 = {名.lower(): 值 for 名, 值 in 用户头}
        有用户etag = "etag" in 用户名
        有用户ar = "accept-ranges" in 用户名
        etag = 用户名.get("etag") or ('"' + f"{大小}-{修改秒}" + '"')
        方法 = _请求方法(请求字典)
        请求头 = 请求字典.get("请求头") if isinstance(请求字典, dict) else None
        if not isinstance(请求头, dict):
            请求头 = {}
        是读写方法 = 方法 in ("GET", "HEAD")
        状态码 = 码
        起始 = 0
        结束 = 大小 - 1
        总长 = 大小
        体 = b""
        附加头 = []
        若304 = False
        if 码 == 200 and 是读写方法:
            inm = 请求头.get("if-none-match")
            if isinstance(inm, str) and inm.strip():
                v = inm.strip()
                if v == "*" or v == etag or etag in [x.strip() for x in v.split(",")]:
                    若304 = True
        if 若304:
            状态码 = 304
            总长 = 0
        elif 码 == 200 and 是读写方法:
            rng = 请求头.get("range")
            if isinstance(rng, str):
                范围 = _解析范围(rng, 大小)
                if 范围 == "416":
                    状态码 = 416
                    体 = f"请求范围不可满足（文件大小 {大小} 字节）".encode("utf-8")
                    总长 = len(体)
                    附加头.append(("Content-Range", f"bytes */{大小}"))
                elif 范围 is not None:
                    状态码 = 206
                    起始, 结束 = 范围
                    总长 = 结束 - 起始 + 1
                    附加头.append(("Content-Range", f"bytes {起始}-{结束}/{大小}"))
        短语 = _原因.get(状态码, "")
        行们 = [f"HTTP/1.1 {状态码}" + (f" {短语}" if 短语 else "")]
        类型输出 = _默认内容类型 if 状态码 == 416 else 类型
        行们.append(f"Content-Type: {类型输出}")
        行们.extend(f"{名}: {值}" for 名, 值 in 用户头)
        if not 有用户etag:
            行们.append(f"ETag: {etag}")
        if not 有用户ar:
            行们.append("Accept-Ranges: bytes")
        行们.extend(f"{名}: {值}" for 名, 值 in 附加头)
        行们.append(f"Content-Length: {总长}")
        行们.append("Connection: close")
        if not _试发(发送, _写头字节(行们)):
            return
        if 方法 == "HEAD" or 状态码 == 304:
            return
        if 状态码 == 416:
            _试发(发送, 体)
            return
        要发 = 总长
        已 = 0
        try:
            if 起始:
                文件.seek(起始)
            while 已 < 要发:
                块 = 文件.read(min(_文件块大小, 要发 - 已))
                if not 块:
                    break
                if not _试发(发送, 块):
                    return
                已 += len(块)
        except OSError:
            return
    finally:
        try:
            文件.close()
        except OSError:
            pass


def _回500(连接, 错) -> None:
    from ..errors import JishiError
    文 = _错误首行(错) if isinstance(错, JishiError) else str(错)
    _试发(连接.sendall, _为字节(构造响应(500, 文)))


def _服务一条(处理函数, 连接) -> bool:
    """处理**一个**连接：读请求 → 调处理函数 → 写回响应。

    返回 `True` = **算一个请求**（含回 400 的坏请求）；`False` = 空连接（连上就断 /
    半个字节都没发就超时）**不算**。阻塞 `启动` 与非阻塞句柄的 `处理一轮` 都走这一条
    （M374 起 Python 阻塞版也走裸 socket 循环，不再借 `http.server`）。
    """
    from ..errors import JishiError

    try:
        连接.settimeout(2.0)                 # 半个连接不许把整轮拖住
    except OSError:
        return False
    try:
        头文本, 体字节 = _读一条原始请求(连接)
    except JishiError as 错:
        _试发(连接.sendall, _为字节(构造响应(400, str(错.message))))
        return True
    except OSError:
        return False
    if not 头文本:
        return False
    try:
        请求 = 解析请求(头文本, 体字节)
        try:
            请求["远端"] = 连接.getpeername()[0]
        except OSError:
            请求["远端"] = "未知"
    except JishiError as 错:
        _试发(连接.sendall, _为字节(构造响应(400, str(错.message))))
        return True
    try:
        应答 = 处理函数(请求)
    except JishiError as 错:
        应答 = 构造响应(500, _错误首行(错))
    except Exception as 错:                      # noqa: BLE001
        应答 = 构造响应(500, str(错))
    try:
        if _是流式应答(应答):
            try:
                _写流式(连接.sendall, 应答, 请求)
            except JishiError as 错:
                _回500(连接, 错)
        elif _是文件应答(应答):
            try:
                _写文件(连接.sendall, 应答, 请求)
            except JishiError as 错:
                _回500(连接, 错)
        else:
            字节 = _把应答变成字节(应答)
            字节 = _去正文_若HEAD(字节, 请求)
            _试发(连接.sendall, 字节)
    except JishiError as 错:
        _回500(连接, 错)
    except OSError:
        pass
    return True


_排除端口范围缓存 = None


def _排除端口范围() -> list:
    """Windows 的 TCP 排除端口范围（`netsh` 查一次缓存；读不到返回空表）。"""
    global _排除端口范围缓存
    if _排除端口范围缓存 is not None:
        return _排除端口范围缓存
    表 = []
    if _os.name == "nt":
        try:
            import subprocess as _sp

            r = _sp.run(
                ["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=tcp"],
                capture_output=True, timeout=5)
            for 行 in r.stdout.decode("utf-8", "replace").splitlines():
                数们 = [int(x) for x in 行.split() if x.isdigit() and int(x) <= 65535]
                if len(数们) >= 2 and 数们[0] > 0 and 数们[1] >= 数们[0]:
                    表.append((数们[0], 数们[1]))
        except Exception:                            # noqa: BLE001
            表 = []
    _排除端口范围缓存 = 表
    return 表


def 空闲端口() -> int:
    """问系统要一个**当前空闲的端口**，返回它的号（M373 起避开保留 / 排除端口）。

    - 先让系统分配（`bind 127.0.0.1:0`），拒掉 `<1024` 的系统保留端口与
      Windows 排除端口范围（`netsh … excludedportrange` 缓存一次）；
    - 不合就改在 20000–60000 里随机候选**逐个实测绑定**（真绑上监听才算数）。

    ⚠️ **有竞态**：问完到你真去 `启动`，中间可能被别的程序抢走。
    本地小服务够用；要绝对可靠就直接 `启动(0, …)`（由系统分配，返回值里有实际端口）。

    📌 **不要把端口写死**（如 18979 / 18980）：可能撞本机排除端口或残留占用，
    WebView 页面会加载到一半停住。窗口 / 本地服务一律用 `空闲端口()` 或 `启动(0, …)`。
    """
    import random
    import time

    def 排除(p: int) -> bool:
        return any(a <= p <= b for a, b in _排除端口范围())

    for _ in range(16):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            p = int(s.getsockname()[1])
            if p >= 1024 and not 排除(p):
                return p
        finally:
            s.close()
    态 = (int(time.time_ns()) ^ random.getrandbits(32)) & 0xFFFFFFFF
    for _ in range(64):
        态 = (态 * 1664525 + 1013904223) & 0xFFFFFFFF
        p = 20000 + ((态 >> 8) % 40000)
        if 排除(p):
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            pass
        finally:
            s.close()
    raise RunError("问不到空闲端口：试了很多候选端口都绑不上")


def _新建监听(端口号: int, 主机: str, 非阻塞: bool = False):
    """建一个本地监听 socket（`SO_REUSEADDR`：刚关掉又起同一端口不报占用）。"""
    import socket as _socket

    监听 = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    # Windows 上 `SO_REUSEADDR` 的语义与 POSIX 不同（会允许抢占），但本地小服务
    # 反复起停很常见 —— 不设它的话「刚关掉又起」会报端口被占用。只监听 127.0.0.1，
    # 抢占风险可以接受。
    try:
        监听.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    except OSError:
        pass
    try:
        监听.bind((主机, 端口号))
        监听.listen(64)
    except OSError as 错:
        try:
            监听.close()
        except OSError:
            pass
        raise RunValueError(f"起不了服务：{错}")
    if 非阻塞:
        监听.setblocking(False)
    return 监听


def 启动(端口: int = 8000, 处理函数=None, 最多请求数: int = 0,
       非阻塞: bool = False, 主机=None):
    """起一个 HTTP 服务，**阻塞**着收请求，每个请求调一次 `处理函数`。

    返回 `{"端口": 实际端口, "请求数": 收到几个}`。

    - `端口 = 0` ⇒ 由系统分配一个空闲端口（**实际端口在返回值里**）；
    - `最多请求数 = 0`（默认）⇒ **一直跑**，直到 `Ctrl-C`；
      给个正数 ⇒ **处理够那么多请求**就干净退出（判据与自测靠它）。
      ⚠️ 数的是**真正被 `处理函数` 处理过的**请求 —— 连上就断的空连接
      （端口探测、健康检查）**不算**。
    - `非阻塞 = 真` ⇒ 等价于 `启动非阻塞(...)`，返回服务句柄。

    **M374**：阻塞版与 Rust 侧一样走裸 socket 循环（不再借 `http.server`）——
    `HEAD` 自动去正文、畸形请求行回 400 并关连接、读请求 2 秒超时（半个连接
    拖不死整台服务）、`文件响应` / `流响应` 两宿主同一条发送路径。
    """
    处理函数 = _要可调用(处理函数)
    端口号 = _要整数(端口, "端口")
    if not 0 <= 端口号 <= 65535:
        raise RunValueError(f"端口要在 0–65535 之间，现在是 {端口号}")
    上限 = _要整数(最多请求数, "最多请求数")
    if 上限 < 0:
        raise RunValueError(f"最多请求数不能是负数，现在是 {上限}")
    主机文本 = _主机(主机)
    if 非阻塞:
        return _起非阻塞(端口号, 处理函数, 上限, 主机文本)

    监听 = _新建监听(端口号, 主机文本)
    实际 = int(监听.getsockname()[1])
    收到 = 0
    try:
        # ⚠️ **按「处理过的请求数」判停，不是按「接受过的连接数」**：
        #    连上就断（端口探测、健康检查）不算请求，否则配额会被白白吃掉
        #    （M115 自己踩到）。计数只在 `_服务一条` 返回真时加。
        while 上限 == 0 or 收到 < 上限:
            try:
                连接, _ = 监听.accept()
            except OSError:
                continue
            try:
                if _服务一条(处理函数, 连接):
                    收到 += 1
            finally:
                try:
                    连接.close()
                except OSError:
                    pass
    finally:
        try:
            监听.close()
        except OSError:
            pass
    return {"端口": 实际, "请求数": 收到}


# ---------------------------------------------------------------------------
# 非阻塞（M218）：`启动(…, 非阻塞=真)` → 句柄，自己循环里 `处理一轮`
# ---------------------------------------------------------------------------
#
# 为什么需要：阻塞的服务循环会把**同一进程里的窗口消息泵**饿死
# （磐石 IDE 实测：窗口白着、页面永远加载不出来，见 L-3 / L-10）。
# 现在把「收一个请求」拆成一拍：用户在自己的循环里（`每帧` / `当` 循环）
# 调一次 `处理一轮`，收完就返回。
#
# 🔴 **不开线程**：单 VM 单线程，处理函数要跑在用户脚本的线程上
# （否则「处理函数里改全局」就不是同一个世界了）。所以这里是
# 「把 accept 设成非阻塞 + 一次只收这么多」，不是后台线程。

def _要等待秒(值) -> float:
    """`处理一轮` 的 `等待毫秒` → 秒（不许负数）。"""
    if isinstance(值, bool) or not isinstance(值, int):
        raise RunTypeError(f"「处理一轮」的 `等待毫秒` 要给整数，给的是「{type_name(值)}」")
    if 值 < 0:
        raise RunValueError(f"「处理一轮」的 `等待毫秒` 不能是负数，现在是 {值}")
    return 值 / 1000.0


class 服务句柄:
    """非阻塞服务的句柄。方法见模块文档：`处理一轮` / `端口` / `请求数` / `关闭`。"""

    _jishi_type_name = "服务"

    def __init__(self, 监听, 处理函数, 上限):
        self._监听 = 监听
        self._处理函数 = 处理函数
        self._上限 = 上限
        self._收到 = 0
        self._关 = False
        监听.setblocking(False)
        self._端口 = int(监听.getsockname()[1])

    def __repr__(self):                      # pragma: no cover - 显示用
        return "<服务 对象>"

    def 处理一轮(self, 最多: int = 1, 等待毫秒: int = 0) -> int:
        """收几个请求就回来（默认 1 个）。返回**这一轮真处理了几个**。

        - 没有连接在等 ⇒ 立刻返回 `0`（不阻塞、不睡）；
        - `最多` 只是这一轮的上限，不是总数；
        - 达到 `启动` 时给的 `最多请求数` 之后，这里永远返回 0（不再收）。

        🔴 **`等待毫秒`（M279 / P-1）**：没有连接时**最多等这么久**。

        为什么值得有：宿主是单线程的，`当 真：处理一轮()` 而每轮立刻返回时，
        你要么**不停地空转**（CPU 100%），要么**睡一下**（`时间.睡眠(30)`）——
        后者每个请求都要等最多一个间隔（磐石 IDE 实测 **p50 30.4ms**）。

        ```
        服.处理一轮(50)   ⇒   有请求就立刻醒（延迟 1ms 级），没请求就睡着（CPU 0）
        ```

        ⚠️ **只等第一个连接**：拿到一个之后立刻回到非阻塞模式，把这一轮该收的收完。
        否则 `最多=10` 又只来了 1 个，会白等到超时。

        ⚠️ **`0` = 现在的行为**（立刻返回），默认值就是它 —— 存量代码一个字都不用改。
        """
        if self._关:
            return 0
        最多 = _要整数(最多, "最多")
        if 最多 < 0:
            raise RunValueError(f"「处理一轮」的最多不能是负数，现在是 {最多}")
        if 最多 == 0:
            最多 = 1
        等到 = _要等待秒(等待毫秒)
        做了 = 0
        while 做了 < 最多:
            if self._上限 > 0 and self._收到 >= self._上限:
                break
            try:
                连接, _ = self._监听.accept()
            except BlockingIOError:
                # 🔴 **M279**：这一轮**一个都还没收到**、又让等 ⇒ 等第一个连接。
                #    拿到了就 `等到 = 0`（后面照旧非阻塞，别白等到超时）。
                if 做了 == 0 and 等到 > 0:
                    可读, _, _ = _py_select.select([self._监听], [], [], 等到)
                    等到 = 0.0
                    if 可读:
                        continue
                break
            except OSError:
                break
            try:
                # M374：与阻塞版共用 `_服务一条`（HEAD / 畸形请求行 400 / 流式 / 文件应答）
                if not _服务一条(self._处理函数, 连接):
                    continue
                self._收到 += 1
                做了 += 1
            finally:
                try:
                    连接.close()
                except OSError:
                    pass
        return 做了

    def 端口(self) -> int:
        """这个服务实际监听在哪个端口（`启动(0, …)` 时用它拿系统分配的号）。"""
        return self._端口

    def 请求数(self) -> int:
        """到现在为止**真处理过**多少个请求（空连接不算）。"""
        return self._收到

    def 关闭(self) -> bool:
        """关掉监听。已经关过 ⇒ 假（幂等）。"""
        if self._关:
            return False
        self._关 = True
        try:
            self._监听.close()
        except OSError:
            pass
        return True

    #: 🔴 **M266：`停止()` 是 `关闭()` 的别名**。
    #:
    #: 为什么两个名字都收：`关闭` 是 0.3.x 就在用的（M218 的判据里写着），
    #: 而**用户/框架那头很自然会说「停止」**（营造框架的清单第 5 条原话就是
    #: 「服务句柄没有 `停止`」）。两个都留，成本为零，省掉一次「明明有却不叫这个」。
    def 停止(self) -> bool:
        """同 `关闭()` —— 关掉监听，已经关过给假（幂等）。"""
        return self.关闭()


def 启动非阻塞(端口: int = 8000, 处理函数=None, 最多请求数: int = 0,
              主机=None) -> 服务句柄:
    """起一个**非阻塞**的 HTTP 服务，返回句柄 —— 你在自己的循环里调 `处理一轮`。

    ```jishi
    导入 HTTP服务端
    令 服 = HTTP服务端.启动非阻塞(0, 处理)
    当 还在跑：
        服.处理一轮(8)        # 收完就返回，没连接就立刻返回 0
    ```

    ## 为什么非要它（而不是 `启动(…, 非阻塞=真)`）

    两件事叠在一起：

    1. 阻塞的 `启动` 会把**同一进程里的窗口消息泵**饿死 —— 磐石 IDE 实测：
       窗口白着、页面永远加载不出来（路线图 L-3 / L-10）；
    2. `启动` 的第三个位置参数是 `最多请求数`（教程里就写着
       `启动(端口, 处理, 10)`），所以 `非阻塞` 只能排在第四位；而命名参数
       **不许跳过中间的可选参数**（三宿主一致）—— 于是
       `启动(0, 处理, 非阻塞=真)` 会报「跳过了最多请求数」。

    ⇒ 与其让人写 `启动(0, 处理, 空, 非阻塞=真)`，不如给一个读起来顺的名字。

    ⚠️ **不开线程**：处理函数跑在**你自己的**线程上（单 VM 单线程），
    所以「处理函数里改全局」和脚本里其它地方是同一个世界。
    """
    return 启动(端口, 处理函数, 最多请求数, True, 主机)


def _起非阻塞(端口号: int, 处理函数, 上限: int, 主机: str = "127.0.0.1") -> 服务句柄:
    监听 = _新建监听(端口号, 主机, 非阻塞=True)
    return 服务句柄(监听, 处理函数, 上限)


def _读一条原始请求(连接):
    """从**裸 socket** 读一条完整请求（读到头结束，再按 Content-Length 读正文）。

    M374：读超时 / 不完整头 / 不完整正文都明确报错（上层回 400 并关连接）——
    空连接（一个字节没发就断 / 超时）返回 `("", b"")` 不算请求。
    返回值是 `(头文本, 体字节)`；最后都交给 `解析请求`（**只有一份解析实现**）。
    """
    缓冲 = b""
    while b"\r\n\r\n" not in 缓冲:
        try:
            块 = 连接.recv(4096)
        except TimeoutError:
            if not 缓冲:
                return "", b""               # 空连接 / 超时：不算请求
            raise RunValueError("请求头不完整：2 秒内没收到空行结束（\\r\\n\\r\\n）")
        except OSError:
            if not 缓冲:
                return "", b""
            raise
        if not 块:
            if not 缓冲:
                return "", b""               # 连上就断：空连接
            raise RunValueError("请求头不完整：连接提前关闭（没有空行结束 \\r\\n\\r\\n）")
        缓冲 += 块
        if len(缓冲) > 1024 * 1024:          # 防御：头不许超过 1 MB（与 Rust 侧同）
            raise RunValueError("请求头超过 1 MB —— 这不是本地小服务的用法")
    头, 体 = 缓冲.split(b"\r\n\r\n", 1)
    长度 = 0
    for 行 in 头.split(b"\r\n")[1:]:
        名, _, 值 = 行.partition(b":")
        if 名.strip().lower() == b"content-length":
            try:
                长度 = int(值.strip() or b"0")
            except ValueError:
                长度 = 0
    while len(体) < 长度:
        try:
            块 = 连接.recv(65536)
        except TimeoutError:
            raise RunValueError(
                f"请求正文不完整（2 秒内没收齐 Content-Length 要的 {长度} 字节）")
        except OSError:
            raise
        if not 块:
            raise RunValueError(
                f"请求正文不完整（Content-Length 说要 {长度} 字节，实际收到 {len(体)} 字节）")
        体 += 块
    # 🔴 M263：**正文留字节**。头部按 UTF-8 解（非法字节变 U+FFFD —— 解析请求
    #    看到非 ASCII 会按「请求行只认 ASCII」回 400，与 Rust 的 lossy 同口径）。
    return 头.decode("utf-8", "replace"), 体[:长度]
