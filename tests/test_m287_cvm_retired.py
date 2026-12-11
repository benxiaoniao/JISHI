# -*- coding: utf-8 -*-
"""M287 · C VM 退役：**没了就是没了，而且要说人话**。

## 这一站做了什么

| 东西 | 处置 |
|---|---|
| `cvm/`（2906 行 `jsvm.c` + 头 + `bytecode.md` + `build.py`） | **删** |
| `oracle/jishi/cvm_bind.py`（2173 行宿主桥接） | **删** |
| `tests/test_cvm.py`（1381 行）、`test_m40_cvm_debugger.py`、`test_m84_cvm_live_iter.py`、`test_m9_4_embed.py`、`test_m11_wheel.py` | **删** |
| 其余 60+ 个测试里的「顺带跑 C VM」分支 | 摘掉（不留 skip 遮羞布） |
| `--执行器 cvm` | **明确报「已退役」**（不是 argparse 的 `invalid choice`） |
| 指令 49 `METHOD_CALL` | **编号与名字保留**、前端永不产出；老字节码读到它报「已退役」 |
| `check_engines` / `probe_*` / `ci.py` / `build_wheel` / `build_release` / `benchmark` | 全部改三路；`jsvm.dll` 不再进发行包 |

## 为什么编号 49 不删（与「删干净」看似矛盾，其实是一条更硬的规矩）

`OP_NAMES` 是按号排序**从枚举生成**的，删掉 49 会让 50+ 的**名字下标整体前移**
⇒ 端上 `opcode_names` 与宿主对不上（M237 的教训：**绝不重写指令下标**）。
留着它还有第二个好处：老字节码（`--load-bytecode`）读到 49 时，宿主能报
「METHOD_CALL 已退役」而不是含糊的「未知指令」。

## 判据（这里钉什么）

1. **文件真的不在**（`cvm/`、`cvm_bind.py`、那五个测试文件）；
2. **产物里没有动态库**（发行包/`_native/` 不再有 `jsvm.*`）；
3. `--执行器 cvm` / `dap --执行器 cvm` **退码 2 且说「退役」**；
4. **编译任何方法调用都不再产出指令 49**（`GET_ATTR` + `CALL`）；
5. **老字节码含 49**：Python VM 与 Rust VM 都报「已退役」（不是「未知」）；
6. 仓库里不再有 `import ... cvm_bind`（历史注释/文档除外）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

from oracle.jishi import opcodes as O                     # noqa: E402
from oracle.jishi.compiler import compile_source          # noqa: E402
from oracle.jishi.errors import JishiError                # noqa: E402
from oracle.jishi.vm import VM                            # noqa: E402


def _跑(args, **kw):
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", *args],
                          capture_output=True, text=True, encoding="utf-8",
                          cwd=str(ROOT), timeout=120, **kw)


# ---------------------------------------------------------------------------
# 一、东西真的不在
# ---------------------------------------------------------------------------

def test_C源码与宿主桥接都不在():
    assert not (ROOT / "cvm").exists(), "cvm/ 还在 —— C VM 没删干净"
    assert not (ROOT / "oracle" / "jishi" / "cvm_bind.py").exists()
    for 名 in ("test_cvm.py", "test_m40_cvm_debugger.py",
               "test_m84_cvm_live_iter.py", "test_m9_4_embed.py",
               "test_m11_wheel.py"):
        assert not (ROOT / "tests" / 名).exists(), f"{名} 还在"


def test_仓库里不再有导入cvm_bind():
    """除历史文档与明确写「已退役」的注释外，代码里不许再出现 `cvm_bind`。"""
    坏 = []
    for 目录 in ("oracle", "core/src", "frontend/src", "rust/src", "tools", "tests"):
        for p in (ROOT / 目录).rglob("*"):
            if p.suffix not in (".py", ".rs", ".jsh") or not p.is_file():
                continue
            if p.name == "test_m287_cvm_retired.py":   # 本文件自己会提到它
                continue
            for i, 行 in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if "cvm_bind" in 行 and "已" not in 行 and "历史" not in 行:
                    坏.append(f"{p.relative_to(ROOT)}:{i}: {行.strip()[:80]}")
    assert not 坏, "还引用 cvm_bind：\n" + "\n".join(坏[:10])


def test_发行包里不再有动态库():
    """`_native/` 与 package-data 都不该再有 `jsvm.*`（发行包也不带）。"""
    native = ROOT / "oracle" / "jishi" / "_native"
    if native.is_dir():
        assert not [p for p in native.iterdir()
                    if p.suffix in (".dll", ".so", ".dylib")], "动态库还在"
    文 = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "_native/*.dll" not in 文


# ---------------------------------------------------------------------------
# 二、说人话
# ---------------------------------------------------------------------------

def test_执行器cvm明确报退役():
    出 = _跑(["--执行器", "cvm", "x.jsh"])
    assert 出.returncode == 2, 出.stderr
    assert "退役" in 出.stderr and "M287" in 出.stderr
    # 不能退化成 argparse 的「invalid choice」那种含糊话
    assert "invalid choice" not in 出.stderr


def test_dap执行器cvm明确报退役():
    出 = _跑(["dap", "--执行器", "cvm"])
    assert 出.returncode == 2, 出.stderr
    assert "退役" in 出.stderr


def test_全部执行器只剩三个():
    出 = _跑(["--全部执行器", "--help"])
    文本 = 出.stdout + 出.stderr
    assert "三个执行器" in 文本
    assert "C VM" not in 文本


# ---------------------------------------------------------------------------
# 三、字节码：不产出 49，但老字节码读得懂「已退役」
# ---------------------------------------------------------------------------

def test_方法调用不再编译成METHOD_CALL():
    源码 = '打印(文本(1).长度())\n'
    cmod = compile_source(源码, "融合.jsh")
    ops = [ins.op for cd in cmod.codes for ins in cd.instrs]
    assert O.Op.METHOD_CALL not in ops, "还在产出 METHOD_CALL —— C VM 已退役"
    assert O.Op.GET_ATTR in ops and O.Op.CALL in ops, "方法调用该走 GET_ATTR + CALL"


def test_指令编号49保留_名字表逐位对齐():
    """编号 49 与名字**不删**（删了 50+ 的名字下标会整体前移）。"""
    assert O.OP_NAMES[49] == "METHOD_CALL"
    assert O.Op.METHOD_CALL == 49
    # 50 之后的名字必须还在原位
    assert O.OP_NAMES[50] == "NEW_CELL"


def test_老字节码里的49报已退役():
    """手工造一份含 49 的字节码 —— 报「已退役」，不是「未知指令」。"""
    from oracle.jishi.serialize import dumps, payload_to_cmod

    cmod = compile_source("打印(1)\n", "老.jsh")
    数据 = json.loads(dumps(cmod))
    指令 = 数据["payload"]["codes"][0]["instrs"]
    # 在最前面插一条 METHOD_CALL（op=49, a=0, b=0, c=0, line, col）
    数据["payload"]["codes"][0]["instrs"] = [49, 0, 0, 0, 1, 0] + 指令
    旧 = payload_to_cmod(数据["payload"])
    with pytest.raises(JishiError) as ei:
        VM(旧, "老.jsh").run()
    assert "退役" in str(ei.value) and "METHOD_CALL" in str(ei.value)


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 cargo 产物")
def test_Rust宿主也报已退役(tmp_path):
    数据 = json.loads(__import__("oracle.jishi.serialize", fromlist=["dumps"]).dumps(
        compile_source("打印(1)\n", "老.jsh")))
    数据["payload"]["codes"][0]["instrs"] = [49, 0, 0, 0, 1, 0] + \
        数据["payload"]["codes"][0]["instrs"]
    文件 = tmp_path / "老.json"
    文件.write_text(json.dumps(数据), encoding="utf-8")
    r = subprocess.run([str(rust_exe_path()), "--load-bytecode", str(文件)],
                       capture_output=True, text=True, encoding="utf-8",
                       timeout=120)
    assert r.returncode != 0
    assert "退役" in (r.stdout + r.stderr)
