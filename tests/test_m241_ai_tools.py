# -*- coding: utf-8 -*-
"""M241 · AI 基础三件：`--check` / 结构化 `fix` / `--fmt`。

这三件不是「锦上添花」，是**用基石训练/驱动 AI** 的三块地基：

| 件 | 为什么非有不可 |
|---|---|
| `--check` | 模型生成代码后**必须能先验**。以前只能「跑一下看崩不崩」——有副作用的代码（写文件、发请求、开窗口）根本不敢跑，也不该在别人的机器上跑。 |
| `fix` 带位置 | 以前是 `{"old","new"}` 文本对，`old` 出现两次就 **apply 错** —— 这是自愈闭环的最后一公里。 |
| `--fmt` | 模型输出的方差很大（tab/空格、行尾空格、末尾无换行），会污染**逐字节对拍**（语料基线）。先收敛这一层，剩下的差异才是真差异。 |
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from tests.conftest import rust_exe_path  # noqa: E402

RUST_EXE = str(rust_exe_path())


def _跑(源: str, tmp: Path, 名: str, *参数: str) -> subprocess.CompletedProcess:
    文件 = tmp / f"{名}-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件), *参数],
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=180, cwd=str(tmp))


def _跑_rust(源: str, tmp: Path, 名: str, *参数: str) -> subprocess.CompletedProcess:
    文件 = tmp / f"{名}-rust-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    return subprocess.run([RUST_EXE, str(文件), *参数],
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=180, cwd=str(tmp))


# ---------------------------------------------------------------------------
# 一、--check：只编译不跑
# ---------------------------------------------------------------------------

def test_check_拦住语法错(tmp_path):
    r = _跑("如果 甲 > 1\n    打印(1)\n", tmp_path, "chk1", "--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "E0203" in (r.stdout + r.stderr)


def test_check_拦住语义错(tmp_path):
    """块外读块里 `令` 的名字 —— 编译期就该拦。"""
    r = _跑("如果 真：\n    令 x = 1\n打印(x)\n", tmp_path, "chk2", "--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "E0301" in (r.stdout + r.stderr)


def test_check_不执行有副作用的程序(tmp_path):
    """🔴 这条是 `check` 存在的理由：**正确但不该跑**的程序，`check` 给 0 且不产生副作用。"""
    目标 = tmp_path / "副作用.txt"
    r = _跑(f'导入 文件\n文件.写文本("{目标}", "x")\n', tmp_path, "chk3", "--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not 目标.exists(), "`--check` 竟然把文件写出来了 —— 它不该执行任何东西"


def test_check_正常程序给0(tmp_path):
    r = _跑('打印("hello")\n', tmp_path, "chk4", "--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "hello" not in r.stdout, "`--check` 不该产生程序输出"


def test_check_JSON输出(tmp_path):
    r = _跑('打印(1)\n', tmp_path, "chk5", "--check", "--json-errors")
    assert r.returncode == 0
    assert json.loads(r.stdout.strip())["ok"] is True


def test_check_Rust侧同一口径(tmp_path):
    """Rust 侧 `--check` 与 Python 侧必须同口径（同一段代码、同样的 rc）。"""
    源 = "如果 真：\n    令 x = 1\n打印(x)\n"
    等 = _跑(源, tmp_path, "chk6", "--check")
    实 = _跑_rust(源, tmp_path, "chk6", "--check")
    assert 等.returncode == 实.returncode == 1
    assert "E0301" in (等.stdout + 等.stderr)
    assert "E0301" in (实.stdout + 实.stderr)


# ---------------------------------------------------------------------------
# 二、fix 带位置（自愈闭环的最后一公里）
# ---------------------------------------------------------------------------

def test_fix带行列长度(tmp_path):
    """`--json-errors` 里的 `fix` 必须有 `line` / `col` / `length`。

    🔴 **为什么**：只有 `{"old","new"}` 时，模型只能**猜**改哪一处 ——
    `old` 在文件里出现两次就 apply 错。带上位置才能做精确区间替换。
    """
    r = _跑("令 甲 = 1\nif 甲 == 1：\n    打印(1)\n", tmp_path, "fix1", "--json-errors")
    文 = r.stdout or r.stderr  # `--json-errors` 走 stderr
    doc = json.loads(文.strip().splitlines()[0])
    fix = doc["errors"][0]["fix"]
    assert fix, f"这条错该带 fix：{doc}"
    assert fix["old"] == "if" and fix["new"] == "如果", fix
    assert fix["line"] == 2, fix
    assert fix["col"] == 1, fix
    assert fix["length"] == 2, fix


# ---------------------------------------------------------------------------
# 三、--fmt：文本层规范化（并**如实**标注它不做什么）
# ---------------------------------------------------------------------------

def test_fmt规范化(tmp_path):
    """M270 起走**真 printer**（AST → 源码），所以期望变了：

    · **空行不再保留** —— 以前文本层会留一个，现在按 AST 结构重新排版
      （`令 甲 = 1` 和 `打印(甲)` 是两条独立语句，不留空行）；
    · 行尾空白、tab 缩进照旧被规整掉。

    ⚠️ 旧期望是 `'令 甲 = 1\n\n打印(甲)\n'` —— 那是**文本层**的行为。
    M270 有意改了它，这条判据跟着改，不是「放宽」。
    """
    原 = '令 甲 = 1\t\n\n\n\n打印(甲)   \n'
    r = _跑(原, tmp_path, "fmt1", "--fmt")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == '令 甲 = 1\n打印(甲)\n', repr(r.stdout)


def test_fmt不碰行内tab(tmp_path):
    """字符串里的 tab 是**内容**，不能被换成空格，也不能被吃掉。

    ⚠️ M270 起 printer 会把它写成**转义形式** `'甲\\t乙'`（`repr` 的选择）——
    屏幕上看到的是两个字符 `\\` + `t`，但**值还是那个 tab 字符**。
    所以这条判据验的是「tab 还在」，两种形态都算：
      · 真 tab：`"\t" in 输出`（文本层的老行为）
      · 转义：`"\\\\t" in 输出`（printer 的行为）
    """
    r = _跑('打印("甲\t乙")\n', tmp_path, "fmt2", "--fmt")
    assert r.returncode == 0
    assert "\t" in r.stdout or "\\t" in r.stdout, repr(r.stdout)
    # 但**绝不能**变成空格（那才是真丢内容）
    assert "甲 乙" not in r.stdout, repr(r.stdout)


def test_fmt写回(tmp_path):
    文件 = tmp_path / f"fmt3-{os.getpid()}.jsh"
    文件.write_text("  打印(1)   \n\n\n", encoding="utf-8", newline="\n")
    r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(文件), "--fmt-写回"],
                       capture_output=True, text=True, encoding="utf-8",
                       timeout=180, cwd=str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert 文件.read_text(encoding="utf-8") == "  打印(1)\n", repr(文件.read_text(encoding="utf-8"))


def test_fmt后的程序行为不变(tmp_path):
    """格式化**不该改语义**：同一段程序，格式化前后输出一致。"""
    import subprocess as sp  # noqa: PLC0415

    原 = '令 甲 = 1\n\n\n\n如果 甲 > 0：\n\t打印("正")\n'
    文件 = tmp_path / f"fmt4-{os.getpid()}.jsh"
    文件.write_text(原, encoding="utf-8", newline="\n")
    前 = sp.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(tmp_path))
    sp.run([sys.executable, "-m", "oracle.jishi.cli", str(文件), "--fmt-写回"],
           capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(tmp_path))
    后 = sp.run([sys.executable, "-m", "oracle.jishi.cli", str(文件)],
                capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(tmp_path))
    assert 前.stdout == 后.stdout == "正\n", (前.stdout, 后.stdout)
