# -*- coding: utf-8 -*-
"""M267 · 异常对象的结构化字段：`e.行 / e.列 / e.文件 / e.调用链 / e.修正`。

## 问题（`营造框架` 清单第 8 条）

以前脚本里只能 `文本(e)` 拿到**渲染好的字符串** —— 想取「第几行」就得**正则解析**
「┌─ 文件:行:列」那一串。于是「调试错误页做成可点击的源码定位」这件事做不了，
只能把整段渲染文本贴出去。

字段其实**宿主里早就有**（`JishiError.line/col/filename/trace/fix`），只是
**语言里访问不到** —— 所以这一站也是「**把已有的东西打开**」，不是造新数据。

## 命名口径

跟 `--json-errors` 的键对齐（`file` / `line` / `col` / `trace` / `fix` 的中文）：

| 属性 | 给什么 |
|---|---|
| `e.行` / `e.列` | 整数，1 起；没有位置 ⇒ `空` |
| `e.文件` | 文件名文本 |
| `e.调用链` | 列表，每项 `{"函数": …, "行": …, "列": …}`；**空链给空列表**（不是 `空`） |
| `e.修正` | `{"旧": …, "新": …}`；没有建议 ⇒ `空` |

⚠️ **与 Rust 侧 `Val::Exc(e) => match attr` 的五个名字必须逐字一致** ——
这条由最后一条判据（四执行器对拍）盯着。
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")

_脚本 = '''\
尝试：
    令 甲 = 1/0
捕获 异常 为 e：
    打印("行=" + 文本(e.行))
    打印("列=" + 文本(e.列))
    打印("文件=" + 文本(e.文件))
    打印("链=" + 文本(长度(e.调用链)))
    打印("修正=" + 文本(e.修正 == 空))
'''


def _两边跑(源: str, tmp_path):
    """宿主 与 树遍历 各跑一遍，返回两段输出（对拍用）。"""
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    宿 = subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=90, cwd=str(tmp_path))
    树 = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(p)],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=120, cwd=str(ROOT))
    return 宿, 树


def test_五个属性都能读(tmp_path):
    宿, _ = _两边跑(_脚本, tmp_path)
    assert 宿.returncode == 0, (宿.stdout + 宿.stderr)[:600]
    出 = 宿.stdout
    # ⚠️ 脚本第 1 行是 `尝试：`，`1/0` 在**第 2 行** —— 这个数字自己就是
    #    「位置对不对」的关键，写错了整条判据就白测。
    assert "行=2" in 出, f"行号不对（`1/0` 在第 2 行）：{出[:400]}"
    # ⚠️ `e.文件` 给的是**完整路径**（`文本(e)` 那个框里是短名）——
    #    可点击定位要的正是全路径，所以这里只断言「以 t.jsh 结尾」。
    assert "文件=" in 出 and "t.jsh" in 出, 出[:400]
    assert "链=0" in 出, f"空链应是空列表：{出[:400]}"
    assert "修正=真" in 出, f"除零没有修法建议，`e.修正` 应给空：{出[:400]}"


def test_宿主与树遍历同口径(tmp_path):
    """🔴 五个名字两边必须逐字一样（Rust 的属性表与 Python 的 property 各写一份）。"""
    宿, 树 = _两边跑(_脚本, tmp_path)
    assert 宿.returncode == 0 and 树.returncode == 0, (
        (宿.stdout + 宿.stderr)[:400], (树.stdout + 树.stderr)[:400])
    # 去掉树遍历的「提示：」噪音行（导入名冲突那一句，跟本判据无关）
    树出 = "\n".join(x for x in 树.stdout.splitlines() if not x.startswith("提示："))
    assert 宿.stdout.strip() == 树出.strip(), (
        f"两侧不一致：\n宿主：{宿.stdout[:400]}\n树遍历：{树出[:400]}")


def test_调用链有帧时带函数名与行列(tmp_path):
    """嵌套调用 ⇒ 链里能看到内层函数名 + 调用点行号。"""
    源 = '''\
函数 内层():
    令 甲 = 1/0

函数 外层():
    内层()

尝试：
    外层()
捕获 异常 为 e：
    遍历 帧 在 e.调用链：
        打印(帧["函数"] + "@" + 文本(帧["行"]))
'''
    宿, _ = _两边跑(源, tmp_path)
    assert 宿.returncode == 0, (宿.stdout + 宿.stderr)[:600]
    assert "内层@" in 宿.stdout, f"链里没有内层：{宿.stdout[:400]}"


def test_与json_errors的位置一致(tmp_path):
    """🔴 两条路一个口径：**同一份源码、同一行**，`--json-errors` 的 `line`
    和 `e.行` 必须是同一个数。

    做法：写**两份内容等价**的脚本 ——
    - `直抛.jsh`：第 1 行就是 `1/0` ⇒ JSON 的 `line` 应为 1；
    - `捕获.jsh`：第 1 行是 `尝试：`、第 2 行是 `1/0` ⇒ `e.行` 应为 2。

    ⇒ 断言 **JSON == 1 且 e.行 == 2**。两个都是真值，且「差一行」这件事
    有明确解释（`尝试：` 占了一行），不是含糊的容差。

    ⚠️ 第一版判据就是拿这两份**不同**的源码直接比相等，读到「JSON 说 1、
    `e.行` 说 2」 —— 那不是代码错，是判据错。记在这里。
    """
    直抛 = tmp_path / "直抛.jsh"
    直抛.write_text("令 甲 = 1/0\n", encoding="utf-8")
    r = subprocess.run([str(RUST), "--json-errors", str(直抛)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       timeout=90, cwd=str(tmp_path))
    文 = r.stdout.strip() or r.stderr.strip()
    起 = 文.find("{")
    assert 起 >= 0, f"没有 JSON：{文[:400]}"
    数据 = json.loads(文[起:])
    # ⚠️ 形状是 `{"ok": false, "errors": [{…, "line": N}]}` —— **不是**顶层 line
    assert 数据["errors"][0]["line"] == 1, f"JSON 行号不对：{数据['errors'][0]}"

    捕获 = tmp_path / "捕获.jsh"
    捕获.write_text('尝试：\n    令 甲 = 1/0\n捕获 异常 为 e：\n'
                   '    打印("行=" + 文本(e.行))\n', encoding="utf-8")
    r2 = subprocess.run([str(RUST), str(捕获)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=90, cwd=str(tmp_path))
    # `尝试：` 占第 1 行 ⇒ `1/0` 在第 2 行
    assert "行=2" in r2.stdout, f"`e.行` 不对：{r2.stdout[:200]}"
