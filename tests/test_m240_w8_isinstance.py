# -*- coding: utf-8 -*-
"""M240 / W8：`是实例(值, 字典)` —— 类型名可以不写引号。

**背景**：`营造框架`（W8）里大家写 `是实例(x, 字典)`（不带引号），报的是
`E0301 找不到名字「字典」`。`runtime._b_isinstance` 早就支持**字符串形式**
（M220 做的运行期），问题是那个名字在**编译期**就被当成变量了，走不到运行期。

**修法（三处，缺一处就有一个执行器报 E0301）**：
  1. `oracle/jishi/compiler.py::_c_call` —— 编成 `LOAD_CONST "字典"`
  2. `oracle/jishi/interpreter.py::_eval_call` —— 树遍历不走编译器，单独处理
  3. `frontend/src/compiler.rs::c_call` —— Rust 前端同第 1 条

**规则**：第二实参是 `Name`、该名字**当前未绑定**、且属于内建类型名表 ⇒ 当字符串。
已绑定的照旧（用户真写了 `令 字典 = …` 就以变量为准）。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

from tests.conftest import rust_exe_path  # noqa: E402  （与 test_m237_pkgload 同一口径）

RUST_EXE = str(rust_exe_path())


def _rust_exe() -> str:
    return RUST_EXE


def _跑(源: str, tmp: Path, 名: str, 法: str) -> str:
    """跑一个执行器，返回「首行有效输出」（有错就给错误首行）。"""
    文件 = tmp / f"{名}-{os.getpid()}.jsh"
    文件.write_text(源, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env.pop("JISHI_FRONTEND", None)
    if 法 == "树遍历":
        cmd = [sys.executable, "-m", "oracle.jishi.cli", str(文件)]
    elif 法 == "Rust 前端":
        env["JISHI_FRONTEND"] = "rust"
        cmd = [sys.executable, "-m", "oracle.jishi.cli", str(文件)]
    elif 法 == "Rust VM":
        cmd = [_rust_exe(), str(文件)]
    else:  # C VM：走内部 API（没有 CLI 开关）
        脚本 = tmp / f"cvm-{os.getpid()}.py"
        脚本.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from oracle.jishi.cvm_bind import run_source_c\n"
            "try:\n"
            "    run_source_c(open(sys.argv[1], encoding='utf-8').read(), 't')\n"
            "except Exception as e:\n"
            "    print(str(e).splitlines()[0])\n",
            encoding="utf-8")
        cmd = [sys.executable, str(脚本), str(文件)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       timeout=180, cwd=str(ROOT), env=env)
    行们 = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
    return 行们[0] if 行们 else ""


def _四者一致(源: str, tmp: Path, 名: str) -> str:
    """四个执行器都必须给同一个结果，返回那个结果。"""
    结果 = {}
    for 法 in ("树遍历", "Rust 前端", "Rust VM", "C VM"):
        try:
            结果[法] = _跑(源, tmp, 名, 法)
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"{法} 跑不起来：{e}")
    assert len(set(结果.values())) == 1, f"四个执行器不一致：{结果}"
    return 结果["树遍历"]


def test_是实例_类型名不写引号(tmp_path):
    """`是实例({}, 字典)` → 真；`是实例([], 字典)` → 假（W8 的核心诉求）。"""
    assert _四者一致('打印(是实例({}, 字典))\n', tmp_path, "w8-dict") == "真"
    assert _四者一致('打印(是实例([], 字典))\n', tmp_path, "w8-dict2") == "假"


def test_是实例_其它类型名(tmp_path):
    """`列表` / `文本` 这些同样可以不带引号。"""
    assert _四者一致('令 甲 = [1, 2]\n打印(是实例(甲, 列表))\n',
                     tmp_path, "w8-list") == "真"
    assert _四者一致('打印(是实例("abc", 文本))\n', tmp_path, "w8-str") == "真"


def test_是实例_用户定义了同名变量时用变量(tmp_path):
    """🔴 **反向守卫**：用户真写了 `令 字典 = "自定义"`，那 `字典` 就是变量，
    不能被当成类型名 —— 会报「「自定义」不是内建类型名」（因为传进去的是字符串
    `"自定义"`，不是合法类型名）。这条防止「一律当类型名」把用户变量吃掉。"""
    出 = _四者一致('令 字典 = "自定义"\n打印(是实例({}, 字典))\n', tmp_path, "w8-shadow")
    assert "不是内建类型名" in 出, 出


def test_是实例_定义类照旧(tmp_path):
    """真正的类参数不受影响（这条规则只碰「内建类型名 + 未绑定」）。"""
    源 = ('类 甲：\n'
          '    令 名字 = "甲"\n'
          '令 实例 = 甲()\n'
          '打印(是实例(实例, 甲))\n')
    assert _四者一致(源, tmp_path, "w8-cls") == "真"


def test_两份类型名表逐字一致():
    """🔴 静态判据：`compiler.py::_内建类型名` 与 `compiler.rs::内建类型名们`
    必须**完全相同** —— 漂了就是「同一个程序两个前端不同结果」。"""
    import re  # noqa: PLC0415

    py = (ROOT / "oracle" / "jishi" / "compiler.py").read_text(encoding="utf-8")
    m = re.search(r"_内建类型名 = frozenset\(\{(.*?)\}\)", py, re.S)
    assert m, "compiler.py 里找不到 _内建类型名"
    py名 = set(re.findall(r'"([^"]+)"', m.group(1)))

    rs = (ROOT / "frontend" / "src" / "compiler.rs").read_text(encoding="utf-8")
    m2 = re.search(r"const 内建类型名们: &\[&str\] = &\[(.*?)\];", rs, re.S)
    assert m2, "compiler.rs 里找不到 内建类型名们"
    rs名 = set(re.findall(r'"([^"]+)"', m2.group(1)))

    assert py名 == rs名, {
        "只在 Python": sorted(py名 - rs名),
        "只在 Rust": sorted(rs名 - py名),
    }
