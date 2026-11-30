# -*- coding: utf-8 -*-
"""M242 · I3：`jishi 解释 <错误码>` —— 错误码的完整说明。

📌 **为什么值得单做一条**：报错现场的 `message` 只说「这一次错在哪」，
但人和模型常常还要问「这个码**一般**意味着什么、什么写法会撞上、怎么绕」。
47 个码全写详解不现实，所以**挑最常撞的写透**，其余的给 `title` 明细表里没有的
明确说「还没写详细说明」—— **不假装都写全了**。
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _解释(码: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", "解释", 码],
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=120, cwd=str(ROOT))


def test_解释_常见错误码(tmp_path):
    出 = _解释("E2002")
    assert 出.returncode == 0, 出.stderr
    文 = 出.stdout
    assert "E2002" in 文 and "类型错误" in 文, 文
    for 段 in ("【为什么】", "【正例】", "【反例】", "【修法】"):
        assert 段 in 文, f"少了 {段}：\n{文}"


def test_解释_小写也认(tmp_path):
    assert _解释("e0301").returncode == 0
    assert "找不到这个名字" in _解释("e0301").stdout


def test_解释_未知码给1(tmp_path):
    出 = _解释("E9999")
    assert 出.returncode == 1, 出.stdout
    assert "没有错误码" in 出.stderr


def test_解释_没写详解的码也说得诚实(tmp_path):
    """明细表里没写的码：给 `title` + 一句「还没写详细说明」，**不编内容**。"""
    # E0100（词法错误）是有 title 但没写详解的
    出 = _解释("E0100")
    assert 出.returncode == 0, 出.stderr
    assert "词法错误" in 出.stdout
    assert "还没有写详细说明" in 出.stdout, 出.stdout


def test_解释里的正例真能跑(tmp_path):
    """🔴 判据自己的判据：说明里给的**正例必须真能跑** —— 不然就是教错人。"""
    from oracle.jishi.errors import 错误码详解  # noqa: PLC0415

    试过 = 0
    for 码, 条 in 错误码详解.items():
        源 = 条.get("正例")
        if not 源:
            continue
        试过 += 1
        文件 = tmp_path / f"pos-{码}-{os.getpid()}.jsh"
        文件.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=str(tmp_path))
        assert r.returncode == 0, (
            f"{码} 的【正例】跑不过 —— 这等于在文档里教错东西：\n{源}\n"
            f"{r.stdout}{r.stderr}")
    assert 试过 >= 8, f"只验了 {试过} 条正例，太少了"


def test_解释里的反例真会撞那个码(tmp_path):
    """反例要**真的撞出那个码**（不是随便一段错代码）。"""
    from oracle.jishi.errors import 错误码详解  # noqa: PLC0415

    试过 = 0
    for 码, 条 in 错误码详解.items():
        源 = 条.get("反例")
        if not 源 or 码 not in ("E0203", "E0301", "E2002", "E0201"):
            continue
        试过 += 1
        文件 = tmp_path / f"neg-{码}-{os.getpid()}.jsh"
        文件.write_text(源, encoding="utf-8", newline="\n")
        r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=str(tmp_path))
        全 = r.stdout + r.stderr
        assert r.returncode != 0, f"{码} 的反例居然能跑过：\n{源}"
        assert 码 in 全, f"{码} 的反例撞出来的是别的码：\n{源}\n{全[:300]}"
    # ⚠️ E0102（tab/空格混用）不在里面：它的「反例」很难写得确定会撞
    #    （tab 恰好 4 宽时与 4 空格同级，不报错）—— 宁可少验，不留假红。
    assert 试过 >= 4, f"只验了 {试过} 条反例"


# ---------------------------------------------------------------------------
# I2-① 值快照 · I4 最小复现
# ---------------------------------------------------------------------------

def _跑(源: str, tmp: Path, 名: str, *参数: str) -> subprocess.CompletedProcess:
    文件 = tmp / f"{名}-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件), *参数],
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=180, cwd=str(tmp))


def test_值快照_类型错误带上实际值(tmp_path):
    """🔴 M242 / I2-①：`E2002` 不只说类型名，要带**这一次**的值。

    「「文本」和「整数」不能相加」是**类型层面**的话；
    「'abc' 和 1 不能做「+」运算」才让人（和模型）一眼看出该改哪边。
    """
    r = _跑('令 甲 = "abc"\n打印(甲 + 1)\n', tmp_path, "snap1")
    全 = r.stdout + r.stderr
    assert "abc" in 全 and "1" in 全, f"没有带值：\n{全}"
    assert "文本" not in 全.split("\n")[0] or "abc" in 全.split("\n")[0], 全


def test_值快照_Rust侧同一句(tmp_path):
    """两宿主的文案必须**逐字相同**（Rust 侧 `add_type_msg` 也改了）。"""
    from tests.conftest import rust_exe_path  # noqa: PLC0415

    源 = '令 甲 = "abc"\n打印(甲 + 1)\n'
    文件 = tmp_path / f"snap2-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    等 = _跑(源, tmp_path, "snap2")
    实 = subprocess.run([str(rust_exe_path()), str(文件)], capture_output=True,
                        text=True, encoding="utf-8", timeout=180, cwd=str(tmp_path))
    首 = lambda p: (p.stdout + p.stderr).strip().splitlines()[0]  # noqa: E731
    assert 首(等) == 首(实), (首(等), 首(实))


def test_最小复现_只留相关的行(tmp_path):
    """M242 / I4：300 行的程序报错，只吐出「可能相关的那几行」。"""
    源 = ('导入 文件\n'
          '令 配置 = 文件.读文本("cnf.txt")\n'
          '令 甲 = 1\n'
          '令 乙 = 2\n'
          '打印("开始")\n'
          '打印(甲 + 乙)\n'
          '打印("后面还有一堆无关的")\n')
    出 = _跑(源, tmp_path, "min1", "--最小复现")
    文 = 出.stdout + 出.stderr
    assert "最小复现" in 文, 文
    # 报错那一行和它依赖的 `导入 文件` 要在；无关的 `打印(甲 + 乙)` 不要
    段 = 文.split("最小复现", 1)[1]
    assert "文件.读文本" in 段, 段
    assert "导入 文件" in 段, 段
    assert "甲 + 乙" not in 段, f"把无关行也裁进来了：\n{段}"


def test_最小复现_保留块头(tmp_path):
    """报错在 `如果` 块里时，块头那几行要一起留着（不然裁出来是孤立的缩进行）。"""
    源 = ('令 数 = 5\n'
          '如果 数 > 0：\n'
          '    打印("正数")\n'
          '    打印(数 + "文本")\n'
          '打印("完")\n')
    出 = _跑(源, tmp_path, "min2", "--最小复现")
    段 = (出.stdout + 出.stderr).split("最小复现", 1)[1]
    assert "如果 数 > 0：" in 段, 段
    assert '数 + "文本"' in 段, 段
    assert '打印("正数")' not in 段, f"把无关行也裁进来了：\n{段}"


def test_作用域清单_文件里定义过的名字(tmp_path):
    """🔴 M242 / I2-③：`E0301` 时列「文件里定义过的名字」。

    **换了个实现思路**：原本想用编译器的 `bound`（「当前可见的名字」），但那个
    在两个前端上不一致（`遍历 f 在 …` 的 `f` 一边有一边没有）⇒ 必然红。
    改成**两边都扫 AST 的顶层**（`令`/`函数`/`类`）—— AST 两端逐字一致
    （conformance 已对拍 188/188），所以扫出来必然相同。

    目的也对得上：用户困惑的是「我明明定义过啊」，他想看的就是
    「**这个文件里定义过哪些名字**」。
    """
    源 = ('令 甲 = 1\n令 乙 = 2\n函数 算(x)：\n    返回 x\n'
          '如果 真：\n    令 内部 = 1\n打印(内部)\n')
    出 = _跑(源, tmp_path, "scope1")
    全 = 出.stdout + 出.stderr
    assert "文件里定义过的名字" in 全, 全
    段 = 全.split("文件里定义过的名字：", 1)[1].splitlines()[0]
    assert "甲" in 段 and "乙" in 段 and "算" in 段, 段
    # 块里的 `内部` **不该出现** —— 扫的是顶层
    assert "内部" not in 段, f"块里的名字不该算「顶层定义」：{段}"


def test_作用域清单_Rust侧同一句(tmp_path):
    """两宿主的清单必须**逐字相同**（这是这条功能能上来的前提）。"""
    from tests.conftest import rust_exe_path  # noqa: PLC0415

    源 = ('令 甲 = 1\n令 乙 = 2\n函数 算(x)：\n    返回 x\n'
          '如果 真：\n    令 内部 = 1\n打印(内部)\n')
    文件 = tmp_path / f"scope2-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    等 = _跑(源, tmp_path, "scope2")
    实 = subprocess.run([str(rust_exe_path()), str(文件)], capture_output=True,
                        text=True, encoding="utf-8", timeout=180, cwd=str(tmp_path))
    取 = lambda p: [l.strip() for l in (p.stdout + p.stderr).splitlines()  # noqa: E731
                   if "定义过的名字" in l]
    assert 取(等) == 取(实), (取(等), 取(实))
    assert 取(等), "两边都没列出来"
