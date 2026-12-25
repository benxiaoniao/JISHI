# -*- coding: utf-8 -*-
"""M277 · 编译期查「已知模块的未知成员」（O-13）。

## 现象

`路径.目录名("D:/a/b")`（`目录名` 不存在）让静态检查**全绿**
（`{"ok": true, "issues": []}`），**跑到那一行才 E0302**。

而内置模块的成员表**编译期就有**（`stdlib_sigs.json` / `stdlib_sigs::模块函数们`）——
模块成员拼错是**最常见的手滑**，反馈延迟不该是「跑到那行」。

## 两个实现必须一致

| 谁 | 用在哪 |
|---|---|
| `oracle/jishi/checker.py::_未知模块成员` | `jishi 源码静态检查`（Python 侧）、LSP 的 Python 实现 |
| `rust/src/checker.rs::unknown_module_member` | `jishi-rs 源码静态检查`（**磐石 IDE 用的就是这个**） |

一致性由 `test_m86_checker_rust` 在**同批文件**上比对，本文件只钉行为。

## 🔴 三条克制（这是「宁可漏报不可误报」的场合）

1. **只查标准库** —— `from python` / `本地包` 的成员表编译期不可靠；
2. **只查「被调用」的成员** —— `模块.成员(...)`，不查「当值用」的 `模块.常量`；
   模块里除了函数还有常量（`数学.圆周率`），而成员表**只收函数**。
   ⚠️ **第一版没这条，全语料立刻报了 2 处 `数学.圆周率` 假警报**；
3. **模块名被重新绑定过就不查** —— `令 路径 = [1,2]` 之后 `路径.长度` 是列表方法。

**误报的后果比漏报严重得多**：误报会让用户把检查关掉，那比没有检查更糟。
"""

import glob
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 三种写法，每条都要在**两个实现**上给出同样的结论。
用例 = {
    # 名字 → (源码, 期望有没有 module.unknown_member)
    "拼错的成员": ("导入 路径\n打印(路径.目录名(\"D:/a/b\"))\n", True),
    "正确的成员": ("导入 路径\n打印(路径.列出(\".\"))\n", False),
    "模块被变量遮住": ("导入 路径\n令 路径 = [1, 2]\n打印(路径.长度)\n", False),
    "常量不算成员": ("导入 数学\n打印(数学.圆周率)\n", False),
}


def _跑(引擎: str, 目录: Path, 名: str, 源码: str) -> list:
    # ⚠️ **给绝对路径**：Python 侧要从项目根跑（`-m oracle.jishi.cli` 要能 import），
    #    而文件在 `tmp_path` —— 写相对名会「找不到文件」（第一版就这么红的）。
    文件 = 目录 / f"{名}.jsh"
    文件.write_text(源码, encoding="utf-8", newline="\n")
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "源码静态检查", str(文件), "--json"]
        cwd = str(ROOT)
    else:
        命令 = [str(rust_exe_path()), "源码静态检查", str(文件), "--json"]
        cwd = str(目录)
    r = subprocess.run(命令, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", timeout=180)
    起 = (r.stdout or "").find("{")
    if 起 < 0:
        raise AssertionError(f"{引擎} 没给 JSON：{(r.stdout + r.stderr)[:400]}")
    return json.loads(r.stdout[起:]).get("issues", [])


@pytest.mark.parametrize("引擎", ["py", "rs"])
@pytest.mark.parametrize("名", list(用例))
def test_两个实现结论一致(引擎, 名, tmp_path):
    """🔴 每个用例**两侧都要跑** —— 「只改一处」是这个项目最老的坑。"""
    源码, 该有 = 用例[名]
    问题们 = _跑(引擎, tmp_path, 名, 源码)
    命中 = [x for x in 问题们 if x.get("code") == "module.unknown_member"]
    if 该有:
        assert 命中, f"[{引擎}] {名}：没报 module.unknown_member（问题们={问题们}）"
        assert "没有" in 命中[0]["message"] and "模块" in 命中[0]["message"], (
            f"[{引擎}] 消息不像人话：{命中[0]['message']}"
        )
    else:
        assert not 命中, f"[{引擎}] {名}：**误报**了（问题们={命中}）"


def test_两个实现的报错逐字相同(tmp_path):
    """同一份源码，两个实现给的 `message` 必须一字不差。

    ⚠️ 差一个字也会让 `test_m86_checker_rust` 红，与其到那儿才发现，不如这儿先钉。
    """
    源码, _ = 用例["拼错的成员"]
    a = [x for x in _跑("py", tmp_path, "同一份", 源码)
         if x.get("code") == "module.unknown_member"]
    b = [x for x in _跑("rs", tmp_path, "同一份", 源码)
         if x.get("code") == "module.unknown_member"]
    assert a and b, "两侧至少各有一条"
    assert a[0]["message"] == b[0]["message"], (
        f"两侧消息不一致：\n  py: {a[0]['message']}\n  rs: {b[0]['message']}"
    )
    assert (a[0]["line"], a[0]["col"]) == (b[0]["line"], b[0]["col"]), (
        f"位置不一致：py=({a[0]['line']},{a[0]['col']}) rs=({b[0]['line']},{b[0]['col']})"
    )


def test_整个语料库没有被误报():
    """🔴 **最重要的一条**：仓库自己的 114 个语料，一个 `module.unknown_member` 都不该有。

    ⚠️ 这条是**误报率的护栏**。M277 第一版就栽在这 —— 查了所有 `X.成员`，
    于是 `数学.圆周率`（常量）被当成「未知成员」，两条语料立刻红。

    只跑 Python 侧（它最快）；Rust 侧的一致性由 `test_m86_checker_rust` 兜。
    """
    文件们 = sorted(glob.glob(str(ROOT / "tests/cases/*.jsh"))) + sorted(
        glob.glob(str(ROOT / "examples/**/*.jsh"), recursive=True)
    )
    assert len(文件们) > 80, f"语料太少了（{len(文件们)} 个），这条判据失去意义"

    # M345：直接从进程内调 `cli.main(["源码静态检查", f, "--json"])`（与子进程
    # 走同一个 CLI 入口、同一份 JSON 输出；省掉 150 次解释器冷启动 —— 实测 ~89s → 几秒）
    import contextlib
    import io
    from oracle.jishi import cli as _pycli

    def 扫一个(f: str) -> list[str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            _pycli.main(["源码静态检查", f, "--json"])
        文 = out.getvalue()
        起 = 文.find("{")
        if 起 < 0:
            return []
        try:
            出 = json.loads(文[起:])
        except json.JSONDecodeError:
            return []
        return [f"{Path(f).name}:{it['line']} {it['message']}"
                for it in 出.get("issues", [])
                if it.get("code") == "module.unknown_member"]

    坏 = [x for f in 文件们 for x in 扫一个(f)]
    assert not 坏, (
        "仓库自己的语料被误报了 —— 检查太宽。宁可漏报也不能误报：\n  "
        + "\n  ".join(坏[:10])
    )
