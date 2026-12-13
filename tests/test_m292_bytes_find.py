# -*- coding: utf-8 -*-
"""M292 · 字节的「找东西」：`查找` / `包含` / `拆分` / `替换`。

## 为什么这一批必须存在（路径图 §3.4 缺口 ③）

二进制里**必有非法 UTF-8**（PNG 的 IDAT 是真压缩数据，任意协议帧更是）。想在里面
找魔数，过去只有一条路：`编码.字节文本(数据)` 转文本再 `文本.查找` —— 那是**直接报错**。

所以这一批的判据里有一条是「**非法 UTF-8 也能找、也能切**」，还有一条反向的：
证明 `编码.字节文本` 在同一段数据上确实会报错（说明这不是「多此一举」）。

## 六条判据

| # | 钉什么 | 为什么 |
|---|---|---|
| 1 | 与 Python `bytes.find` / `in` 逐一相同（含空目标、起点越界） | 口径要有一个独立参照 |
| 2 | `拆分` / `替换` 与 Python `bytes.split` / `bytes.replace` 相同 | 连续分隔符 → 空段、不递归替换 |
| 3 | 三条错误**说清原因**（空分隔符 / 空旧 / 负起点），两宿主同文 | 「静默给出怪结果」是二进制头号坑 |
| 4 | 两个 Python 执行器（树遍历 / VM）逐字一致 | 语义一致是硬约束 |
| 5 | 卡里那段示例**真能跑**（不是编的） | 核心二：喂给模型的示例必须可执行 |
| 6 | **非法 UTF-8 也能找/切**；而 `字节文本` 在同段数据上报错 | 这一站存在的理由 |
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402
from oracle.jishi.compiler import compile_source  # noqa: E402
from oracle.jishi.interpreter import run_source as run_tree  # noqa: E402
from oracle.jishi.vm import VM  # noqa: E402

HAS_RUST = rust_exe_path().is_file()


def _跑树遍历(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_tree(源, "m292.jsh")
    return buf.getvalue()


def _跑树遍历_带错误(源: str) -> str:
    """跑到报错为止，返回**报错文本**（已打印的内容不要，判据只看那句话）。"""
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            run_tree(源, "m292.jsh")
        except Exception as e:                       # noqa: BLE001 —— 要的就是它
            return str(e)
    raise AssertionError("本该报错却跑完了")


def _跑VM(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m292.jsh"), "m292.jsh").run()
    return buf.getvalue()


def _跑Rust(tmp: Path, 源: str) -> str:
    脚本 = tmp / "m292.jsh"
    脚本.write_text(源, encoding="utf-8", newline="\n")
    r = subprocess.run([str(rust_exe_path()), str(脚本)], capture_output=True,
                       timeout=180, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def _两引擎(源: str) -> tuple[str, str | None]:
    结果 = _跑树遍历(源)
    if not HAS_RUST:
        return 结果, None
    with tempfile.TemporaryDirectory() as d:
        return 结果, _跑Rust(Path(d), 源)


# ---------------------------------------------------------------------------
# 一、查找 / 包含：与 Python bytes API 逐一比
# ---------------------------------------------------------------------------

#: (数据, 目标, 起点或 None) —— 期望值由 Python 自己算，不抄实现
_查找用例 = [
    (b"", b"", None),
    (b"", b"a", None),
    (b"abc", b"", None),
    (b"abc", b"a", None),
    (b"abc", b"c", None),
    (b"abc", b"bc", None),
    (b"abc", b"abcd", None),
    (b"abcabc", b"bc", 0),
    (b"abcabc", b"bc", 1),
    (b"abcabc", b"bc", 2),
    (b"abcabc", b"bc", 5),
    (b"abcabc", b"bc", 6),
    (b"abcabc", b"bc", 7),              # 起点越界 ⇒ -1
    (b"aaaaaaaa", b"a", 7),
    (b"\x00\x00\x00\x0dIHDR", b"IHDR", None),
    (b"\x00\x00\x00\x0dIHDR", b"\x0d", 4),
    (b"\xff\xfe\xfd", b"\xfe", None),   # 非法 UTF-8 照样能找
]


def _py_repr(数据: bytes) -> str:
    """Python 的 `bytes` repr 在基石的源码里也是合法的字节字面量吗？"""
    # 基石没有字节字面量 ⇒ 用 `编码.十六进制解码("<hex>")` 表达
    return f'编码.十六进制解码("{数据.hex()}")'


def test_查找与包含与Python一致():
    行: list[tuple[str, str]] = []
    for 数据, 目标, 起点 in _查找用例:
        起点文 = "" if 起点 is None else f", {起点}"
        期望 = 数据.find(目标) if 起点 is None else 数据.find(目标, 起点)
        行.append((f"字节.查找({_py_repr(数据)}, {_py_repr(目标)}{起点文})", str(期望)))
        行.append((f"字节.包含({_py_repr(数据)}, {_py_repr(目标)})",
                   "真" if 目标 in 数据 else "假"))
    源 = "导入 字节\n导入 编码\n" + "".join(f"打印({式})\n" for 式, _ in 行)
    树, 锈 = _两引擎(源)
    得 = 树.splitlines()
    assert len(得) == len(行), f"打印行数不对：{len(得)} != {len(行)}\n{树[-400:]}"
    for (式, 期望), 实际 in zip(行, 得):
        assert 实际 == 期望, f"`{式}`：期望 {期望}，实际 {实际}"
    if 锈 is not None:
        assert 锈 == 树, "Rust VM 与树遍历不一致"


# ---------------------------------------------------------------------------
# 二、拆分 / 替换：与 Python bytes API 比
# ---------------------------------------------------------------------------

_拆用例 = [
    (b"", b"|"),
    (b"|", b"|"),
    (b"||", b"|"),
    (b"a|b", b"|"),
    (b"a||b", b"|"),
    (b"|a|b|", b"|"),
    (b"abc", b"|"),
    (b"abc", b"abcd"),            # 分隔符比数据长
    (b"a\r\nb\r\n", b"\r\n"),     # 多字节分隔符
    (b"\xff\xfe|\xfd", b"|"),     # 非法 UTF-8
    (b"aaa", b"aa"),              # 不重叠地切
]

_换用例 = [
    (b"", b"a", b"b"),
    (b"abc", b"a", b"b"),
    (b"aaa", b"aa", b"b"),        # 不递归：从左到右不回头
    (b"abc", b"z", b"y"),         # 无匹配 ⇒ 原样
    (b"a|b|c", b"|", b"\n"),
    (b"\xff\xfe|", b"|", b"\x00"),
    (b"aaaa", b"aa", b"a"),
]


def test_拆分与替换与Python一致():
    # 拆分的每一段各打一行，用例之间打 `--` 分隔；替换每条打一行
    源 = "导入 字节\n导入 编码\n"
    for 数据, 分隔 in _拆用例:
        源 += (f"遍历 段 在 字节.拆分({_py_repr(数据)}, {_py_repr(分隔)})：\n"
               "    打印(编码.十六进制编码(段))\n"
               '打印("--")\n')
    for 数据, 旧, 新 in _换用例:
        源 += f"打印(编码.十六进制编码(字节.替换({_py_repr(数据)}, {_py_repr(旧)}, {_py_repr(新)})))\n"

    期望: list[str] = []
    for 数据, 分隔 in _拆用例:
        期望 += [x.hex() for x in 数据.split(分隔)] + ["--"]
    for 数据, 旧, 新 in _换用例:
        期望.append(数据.replace(旧, 新).hex())

    树, 锈 = _两引擎(源)
    得 = 树.splitlines()
    assert len(得) == len(期望), f"行数不对：{len(得)} != {len(期望)}\n{树[-400:]}"
    for i, (a, b) in enumerate(zip(期望, 得)):
        assert a == b, f"第 {i + 1} 行与 Python bytes API 不一致：期望 {a}，实际 {b}"
    if 锈 is not None:
        assert 锈 == 树, "Rust VM 与树遍历不一致"


# ---------------------------------------------------------------------------
# 三、三条错误：说清原因，两宿主同文
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("脚本, 关键词, 说明", [
    ('导入 字节\n导入 编码\n'
     '令 无段 = 编码.文本字节("")\n'
     '打印(字节.拆分(编码.文本字节("ab"), 无段))\n',
     "分隔符」不能为空", "空分隔符"),
    ('导入 字节\n导入 编码\n'
     '令 无段 = 编码.文本字节("")\n'
     '打印(字节.替换(编码.文本字节("ab"), 无段, 编码.文本字节("x")))\n',
     "「旧」不能为空", "空旧"),
    ('导入 字节\n导入 编码\n'
     '打印(字节.查找(编码.文本字节("ab"), 编码.文本字节("a"), 0 - 1))\n',
     "不能是负数", "负起点"),
])
def test_三条错误说清原因(tmp_path, 脚本, 关键词, 说明):
    """报错要带错误码，还要**说清该怎么办**（否则用户只能试）。"""
    树 = _跑树遍历_带错误(脚本)
    assert "E2005" in 树, 树[:300]
    assert 关键词 in 树, f"{说明}：报错没说原因\n{树[:300]}"
    if HAS_RUST:
        锈 = _跑Rust(tmp_path, 脚本).strip().splitlines()
        assert 锈, "Rust 没输出"
        assert 锈[0] == 树.splitlines()[0], (
            f"{说明}：两宿主文案不一致\n  树 {树.splitlines()[0]}\n  锈 {锈[0]}")


# ---------------------------------------------------------------------------
# 四、两个 Python 执行器逐字一致
# ---------------------------------------------------------------------------

def test_两个Python执行器逐字一致():
    源 = ('导入 字节\n导入 编码\n'
          '令 流 = 字节.连接([编码.文本字节("甲|乙||丙"), 编码.十六进制解码("00ff")])\n'
          '打印(字节.查找(流, 编码.十六进制解码("00ff")))\n'
          '打印(字节.包含(流, 编码.文本字节("丙")))\n'
          '遍历 段 在 字节.拆分(流, 编码.文本字节("|"))：\n'
          '    打印(长度(段))\n'
          '打印(编码.十六进制编码(字节.替换(流, 编码.文本字节("|"), 编码.十六进制解码("0a"))))\n')
    assert _跑VM(源) == _跑树遍历(源)


# ---------------------------------------------------------------------------
# 五、卡里那段示例**真能跑**（核心二：喂给模型的示例不许是编的）
# ---------------------------------------------------------------------------

def test_卡里的字节示例能跑():
    import re

    from oracle.jishi.ai import render_ai_card

    卡 = render_ai_card(模块="字节")
    for 要 in ("缓冲", "无符号整数", "起点", "字节文本", "拆分"):
        assert 要 in 卡, f"字节卡里没有「{要}」"
    块 = re.search(r"```jishi\n(.*?)```", 卡, re.S)
    assert 块, "卡里没有可跑的例子"
    出 = _跑树遍历(块.group(1))
    assert 出.splitlines() == ["13 4", "11"], 出


# ---------------------------------------------------------------------------
# 六、这一站存在的理由：非法 UTF-8
# ---------------------------------------------------------------------------

def test_非法UTF8也能找和切_而转文本会报错(tmp_path):
    """同一段非法 UTF-8：

    · `字节.查找` / `字节.拆分` 正常工作（它们只看字节）；
    · `编码.字节文本` **报错** —— 这就是过去「只能先转文本」的死路。
    """
    源 = ('导入 字节\n导入 编码\n'
          '令 坏 = 编码.十六进制解码("fffe41ff")\n'
          '打印(字节.查找(坏, 编码.十六进制解码("41")))\n'
          '打印(字节.包含(坏, 编码.十六进制解码("ff")))\n'
          '遍历 段 在 字节.拆分(坏, 编码.十六进制解码("41"))：\n'
          '    打印(编码.十六进制编码(段))\n')
    树, 锈 = _两引擎(源)
    assert 树.splitlines() == ["2", "真", "fffe", "ff"], 树
    if 锈 is not None:
        assert 锈 == 树

    # 反向证明：转文本在同一段数据上**报错**（不是「也能用，只是慢」）
    坏源 = '导入 编码\n打印(编码.字节文本(编码.十六进制解码("fffe41ff")))\n'
    出 = _跑树遍历_带错误(坏源)
    assert "错误" in 出 and ("UTF" in 出 or "解码" in 出 or "编" in 出), 出[:300]
