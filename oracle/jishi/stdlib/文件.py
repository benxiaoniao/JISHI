# -*- coding: utf-8 -*-
"""基石标准库：文件。薄封装 Python 的 pathlib / shutil。"""

from __future__ import annotations

import os as _py_os
import time as _py_time
import shutil as _py_shutil
import tempfile as _py_tempfile
from pathlib import Path as _py_Path, PurePosixPath as _py_PurePosixPath

from ..errors import RunFileError, RunTypeError
from ..runtime import jishi_repr, JishiBytes, type_name

__all__ = [
    "写文本", "读文本", "追加文本", "追加行们", "写行", "按行读",
    "读字节", "写字节",
    "文件存在", "是文件", "是目录", "列出目录",
    "创建目录", "删除文件", "复制", "复制目录", "文件大小", "原子写",
    "追加字节",
    "路径拼接", "文件名", "扩展名",
]


def _path(路径) -> _py_Path:
    return _py_Path(str(路径))


# 读写都显式 `newline=""`：**不做换行转换**。
#
# Python 的文本模式在 Windows 上会把 `\n` 自动写成 `\r\n`，读的时候又转回来。
# 这会让「同一份程序在不同平台产出的文件字节不同」，也会与其它语言的宿主
# （Node 的 `fs` 不转换）对不上。基石的定位是「同一份程序到哪都一样」，
# 所以标准库统一按字节保真来（M31）。`按行读` 用 splitlines，两种换行都认。


def _要文本值(值, 谁: str) -> str:
    """文本写接口只收文本（M371 / 中文字形 B6 同族的静默字符串化治理）。

    以前 `写文本(path, 字节)` 会把字节按显示形式写成 `字节(89 50 …)` —— 内容
    悄悄坏了还不报错。现在明确 E2002：字节要走 `写字节/追加字节/原子写`；
    其他类型先用 `文本(…)` 显式转。
    """
    if isinstance(值, str):
        return 值
    if isinstance(值, JishiBytes):
        raise RunTypeError(
            f"「{谁}」要文本，得到的是「字节」",
            hint="写字节请用 文件.写字节 / 追加字节 / 原子写（不要传给文本写接口）")
    raise RunTypeError(
        f"「{谁}」要文本，得到的是「{type_name(值)}」",
        hint="先用 文本(…) 显式转成文本；基石不做隐式转换")


def _要原子内容(值) -> bytes:
    """`原子写` 收文本（UTF-8）或字节（M371）：别的类型明确 E2002，绝不静默字符串化。"""
    if isinstance(值, str):
        return 值.encode("utf-8")
    if isinstance(值, JishiBytes):
        return bytes(值.value)
    raise RunTypeError(
        f"「原子写」的内容要文本或字节，得到的是「{type_name(值)}」",
        hint="文本直接传；字节用 文件.读字节/编码 得到；其他类型先用 文本(…) 转成文本")


def 写文本(路径, 内容: str) -> None:
    """把内容写进文件（覆盖原有内容）。只收文本；字节请用 `写字节`/`原子写`。"""
    值 = _要文本值(内容, "写文本")
    with open(_path(路径), "w", encoding="utf-8", newline="") as f:
        f.write(值)


def 读文本(路径) -> str:
    """读取整个文本文件的内容。"""
    p = _path(路径)
    if not p.is_file():
        raise RunFileError(f"找不到文件「{路径}」，没法读取")
    try:
        with open(p, encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError:
        raise RunFileError(f"文件「{路径}」不是 UTF-8 编码，没法按文本读取")


def 读字节(路径) -> JishiBytes:
    """把整个文件读成**字节**（不做任何编码转换）。

    图片、压缩包、可执行文件这些二进制就得用它；文本才用 `读文本`。
    """
    p = _path(路径)
    if not p.is_file():
        raise RunFileError(f"找不到文件「{路径}」，没法读取")
    try:
        with open(p, "rb") as f:
            return JishiBytes(f.read())
    except OSError as e:
        raise RunFileError(f"读文件「{路径}」失败：{e}")


def _要字节值(值, 谁: str) -> bytes:
    """「字节」这个参数收什么（M220）。

    两种都收：**真字节**（`编码.十六进制解码(...)` / `文件.读字节(...)` 给的），
    以及**0–255 的整数列表**。

    为什么加后一种：`营造框架` 那边（W6）手里常常就是一串整数（`字节[i]` 攒出来的、
    或者协议里算出来的），以前必须先 `编码.十六进制解码(编码.十六进制编码(...))`
    绕一圈 —— 既是绕道，又容易在内联 `FF` / `00` 上出错。

    ⚠️ **越界/非整数逐项点名**（第几项、值是什么）：静默截断成 `&0xFF`
    是本项目最恨的那类「不报错的错答案」。
    """
    if isinstance(值, JishiBytes):
        return bytes(值.value)
    if isinstance(值, (list, tuple)):
        # ⚠️ bool 是 int 的子类：`[真, 假]` 不该被当成 [1, 0]
        出 = bytearray()
        for i, 项 in enumerate(值):
            if isinstance(项, bool) or not isinstance(项, int) or not 0 <= 项 <= 255:
                raise RunFileError(
                    f"「{谁}」的列表里第 {i + 1} 项不是 0–255 的整数："
                    f"{jishi_repr(项, top=True)}")
            出.append(项)
        return bytes(出)
    文本用 = "写文本" if 谁 == "写字节" else "追加文本"
    raise RunFileError(
        f"「{谁}」要传字节或 0–255 的整数列表，得到的是「{type_name(值)}」；"
        f"文本请用 `{文本用}`")


def 写字节(路径, 字节) -> None:
    """把字节写进文件（覆盖原有内容）。

    `字节` 也可以是 **0–255 的整数列表**（M220）。
    """
    数据 = _要字节值(字节, "写字节")
    try:
        with open(_path(路径), "wb") as f:
            f.write(数据)
    except OSError as e:
        raise RunFileError(f"写文件「{路径}」失败：{e}")


def 追加文本(路径, 内容: str) -> None:
    """把内容追加到文件末尾（文件不存在则创建）。

    ⚠️ **每次调用都开关一次文件** —— 那是它的语义（「追加这一次」）。
    写日志这类**高频小追加**别在循环里调它：

    ```jishi
    # ❌ 1 万次要 10 秒左右（每次 open + write + close）
    遍历 i 在 范围(10000)：
        文件.追加文本(路径, "第" + 文本(i) + "行\n")

    # ✅ 打开一次，循环里写 —— 1 万次约 0.04 秒（实测 **279 倍**）
    令 f = 打开(路径, "追加")
    遍历 i 在 范围(10000)：
        f.写行("第" + 文本(i) + "行")
    f.关闭()
    ```

    📌 这条是 `D://code//基石数据库` 的作者在写日志时实测出来的
    （它的 `语言问题清单.md` 里叫 B1）。不是 bug —— 但**不说清楚就有人踩**。
    """
    值 = _要文本值(内容, "追加文本")
    with open(_path(路径), "a", encoding="utf-8", newline="") as f:
        f.write(值)


def 追加行们(路径, 行列表: list) -> None:
    """把每一行**追加**到文件末尾（自动补换行；文件不存在则创建）。

    🔴 为什么要有（M199 / B1，`基石数据库` 的 WAL 与日志）：逐行 `追加文本`
       每行都要**开关一次文件** —— 1 万行就是 1 万次 `open/write/close`。
       那个项目实测 **0.2 ms/次**，写 WAL 与建索引时是主要开销。
       这个接口一次打开、批量写，语义与 `写行` 对称（只差开头是 `a` 不是 `w`）。

    ⚠️ 与 `写行` 一样**不替你补分隔符之外的东西**；行里的换行会被原样写下去。
    """
    行们 = _要行列表(行列表, "追加行们")
    with open(_path(路径), "a", encoding="utf-8", newline="") as f:
        f.write("".join(jishi_repr(行, top=True) + "\n" for 行 in 行们))


def _要行列表(行列表, 谁: str) -> list:
    if isinstance(行列表, JishiBytes):
        raise RunTypeError(
            f"「{谁}」要列表，得到的是「字节」",
            hint="逐行写文本传列表；写字节请用 文件.写字节 / 追加字节")
    行们 = list(行列表)
    for 行 in 行们:
        if isinstance(行, JishiBytes):
            raise RunTypeError(
                f"「{谁}」的每一行不能是字节",
                hint="写字节请用 文件.写字节 / 追加字节")
    return 行们


def 写行(路径, 行列表: list) -> None:
    """把列表里的每一行写进文件（自动加换行，覆盖原内容）。"""
    行们 = _要行列表(行列表, "写行")
    with open(_path(路径), "w", encoding="utf-8", newline="") as f:
        for 行 in 行们:
            f.write(jishi_repr(行, top=True) + "\n")


def 按行读(路径) -> list:
    """按行读取文件，返回每行内容的列表（不含换行符）。"""
    return 读文本(路径).splitlines()


def 文件存在(路径) -> bool:
    """判断文件或目录是否存在。"""
    return _path(路径).exists()


def 是文件(路径) -> bool:
    """判断路径是不是一个文件。"""
    return _path(路径).is_file()


def 是目录(路径) -> bool:
    """判断路径是不是一个目录。"""
    return _path(路径).is_dir()


def 列出目录(路径: str = ".") -> list:
    """列出目录里的所有文件和子目录名字，返回列表。"""
    p = _path(路径)
    if not p.is_dir():
        raise RunFileError(f"目录「{路径}」不存在，没法列出内容")
    return sorted(item.name for item in p.iterdir())


def 创建目录(路径) -> None:
    """创建目录（自动创建中间层级，已存在则不报错）。"""
    _path(路径).mkdir(parents=True, exist_ok=True)


def 删除文件(路径) -> None:
    """删除文件。**文件不存在会报错**（「必须删掉」的语义）。

    📌 与 `路径.删除` 的区别（M240 / N2）：那个在「不存在」时**返回假**，
    适合幂等清理；这个报错，适合「删用户指定的文件，删不掉要让人知道」。
    """
    p = _path(路径)
    if p.is_file():
        p.unlink()
    elif p.is_dir():
        raise RunFileError(f"「{路径}」是目录，请先清空再删里面的文件；删目录的功能暂未提供")
    else:
        raise RunFileError(f"找不到文件「{路径}」，没法删除")


def 复制(源路径, 目标路径) -> None:
    """复制文件。"""
    try:
        _py_shutil.copyfile(str(源路径), str(目标路径))
    except OSError:
        raise RunFileError(f"无法把「{源路径}」复制到「{目标路径}」")


def 文件大小(路径) -> int:
    """返回文件的字节数。"""
    p = _path(路径)
    if not p.is_file():
        raise RunFileError(f"找不到文件「{路径}」，没法获取大小")
    return p.stat().st_size


def 原子写(路径, 内容) -> None:
    """**原子写入**：先写同目录下的临时文件，再改名覆盖目标。

    直接覆盖写有个隐患：写到一半程序崩了（或断电），目标文件就变成半截内容
    —— 账本、索引、配置这类「坏了就麻烦」的文件最怕这个。原子写保证
    **要么是完整的旧内容、要么是完整的新内容**，不会出现半截。

    做法：临时文件与目标**同目录**（保证改名是同盘操作，`os.replace` 才是
    原子的），写完再改名。任何一步出错都会清掉临时文件并把错误抛出来。

    M371：`内容` 收**文本**（按 UTF-8 写）或**字节**（原样写）—— 中文字形项目
    传 `文件.读字节(...)` 曾被静默字符串化成 `字节(89 50 …)` 写坏 2040 张位图；
    其他类型明确报 E2002，绝不静默转换。文本写接口（写文本/追加文本/写行）
    也拒绝字节（字节走 `写字节`/`追加字节`/`原子写`）。
    """
    p = _path(路径)
    目录 = p.parent if str(p.parent) else _py_Path(".")
    数据 = _要原子内容(内容)
    try:
        目录.mkdir(parents=True, exist_ok=True)
        fd, 临时 = _py_tempfile.mkstemp(
            dir=str(目录), prefix=p.name + ".", suffix=".tmp")
    except OSError as e:
        raise RunFileError(f"写「{路径}」失败：建不了临时文件（{e}）")
    try:
        with _py_os.fdopen(fd, "wb") as f:
            f.write(数据)
        # 🔴 **`os.replace` 在 Windows 上会偶发 `[WinError 5] Access is denied`**
        #    （M274 实测：`关闭(库)` 里把日志临时文件 rename 成 `.log` 时踩到，
        #    CI 的 windows-latest 上一样）。
        #
        #    原因是**另一个句柄还没释放完**（Windows 删/改名要等所有句柄关掉，
        #    而 POSIX 不要求）。典型场景：刚刚 `.关闭()` 过这个文件，
        #    或者杀毒/索引服务正短暂持有它。
        #
        #    ⇒ **退避重试几次**。这是「等对方松手」，不是「掩盖错误」：
        #    真没权限时重试完照样抛。
        #    ⚠️ 只对 `PermissionError`（WinError 5/32）重试 —— 别的 OSError
        #    （路径不存在、磁盘满）重试也没用，直接抛。
        #
        #    📌 **M297 更正**：2026-12-14 CI 上 `test_m217` 连红两轮，当时
        #    以为是预算不够（试到 2 秒还失败），把预算排到了 2 秒 —— **判错了**。
        #    真凶是 `数据库.关闭` 自己漏关日志柄（`.db.log` 被本进程占着，见
        #    `数据库.jsh` 的 `_引擎_关闭`），自己占的，重试到天亮也没用。
        #    bug 已修，这里的预算**退回原值**（累计 0.67 秒）：等的是真的
        #    外部占用，多等只是让用户多等。
        上次 = None
        for 等 in (0.0, 0.02, 0.05, 0.1, 0.2, 0.3):
            if 等:
                _py_time.sleep(等)
            try:
                _py_os.replace(临时, str(p))
                上次 = None
                break
            except PermissionError as e:
                上次 = e
        if 上次 is not None:
            raise 上次
    except OSError as e:
        try:
            _py_os.unlink(临时)
        except OSError:
            pass
        if isinstance(e, PermissionError):
            raise RunFileError(
                f"写「{路径}」失败：{e}",
                hint="这个文件正被别的程序占着（杀毒/同步网盘/编辑器预览都可能）。"
                     "关掉它再试，或换个路径")
        raise RunFileError(f"写「{路径}」失败：{e}")


def 路径拼接(*部分) -> str:
    """把几段路径拼在一起，用 / 分隔。"""
    return str(_py_PurePosixPath(*[str(p) for p in 部分]))


def 文件名(路径) -> str:
    """取出路径里的文件名部分。"""
    return _py_Path(str(路径).replace("\\", "/")).name


def 扩展名(路径) -> str:
    """取出文件的扩展名（带点），例如 a.jsh → .jsh。"""
    return _py_Path(str(路径).replace("\\", "/")).suffix


def 追加字节(路径, 内容) -> int:
    """把字节**追加到文件末尾**（文件不存在就新建），返回写进了多少字节。

    与 `写字节` 的分工：`写字节` 是整份覆盖，这个是往后接 —— 分片下载、
    边跑边写日志流都用它。
    """
    # ⚠️ 基石里的字节是 `JishiBytes`（不是 Python 的 `bytes`）—— 与 `写字节` 同一个判据；
    #    M220 起同样收 0–255 的整数列表。
    内容 = _要字节值(内容, "追加字节")
    p = _path(路径)
    try:
        with open(p, "ab") as f:
            n = f.write(内容)
    except OSError as e:
        raise RunFileError(f"往「{路径}」追加失败：{e}")
    return n


def 复制目录(源目录, 目标目录) -> str:
    """把**整棵目录树**复制到目标位置（源目录下的层级原样保留），返回目标路径。

    ⚠️ **目标已存在就报错** —— 自动合并/覆盖太容易把东西搞乱（`shutil.copytree`
    也是这个规矩）。要覆盖就先 `路径.递归删除(目标目录)`。
    """
    源 = _path(源目录)
    目标 = _path(目标目录)
    if not 源.is_dir():
        raise RunFileError(f"「{源目录}」不是目录，没法复制")
    if 目标.exists():
        raise RunFileError(
            f"「{目标目录}」已经存在，没法复制目录过去（先 `路径.递归删除` 它）")
    try:
        _py_shutil.copytree(str(源), str(目标))
    except OSError as e:
        raise RunFileError(f"复制目录「{源目录}」到「{目标目录}」失败：{e}")
    return str(目标)
