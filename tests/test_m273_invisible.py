# -*- coding: utf-8 -*-
"""M273 · 不可见字符可见化。

来源：用户 2026-12-08 提的「全角空格能不能当缩进」—— 中文输入时切半角麻烦。

## 为什么**不做**「编译期静默等价」

实测（路线图 19.7 有完整论证）：

```
    打印("A")      ← 4 个半角空格，视觉 4 宽
　　打印("B")      ← 2 个全角空格，视觉 4 宽 —— 看起来完全对齐
```

1:1 归一之后，第二行变 2 个空格 ⇒ **不同层级** ⇒ `打印("B")` 悄悄跑到 `如果`
外面去了，而用户看到的是「两行左边距一模一样」。

按视觉宽度 1:2 **也不行**：只对「纯全角」有效，一旦混用（`　 ` 全角+半角）
就没有规则能救 —— **全角空格的「视觉宽度」与「语义层级」是多对一**。

⇒ 这一站做的是「**让它看得见 + 一键修**」，不是「让编译器装作没看见」。

## 三件事

| # | 在哪 | 做什么 |
|---|---|---|
| ① | VSCode 扩展 | 行首缩进的全角空格 / 零宽字符 **编辑时**标出来（红框 / 橙底） |
| ② | VSCode 扩展 | **保存时自动转半角**（1 全角 → 2 半角，按视觉宽度） |
| ③ | `E0103` | 文案点出「多半是输入法开了全角模式」+ 指向 `jishi 格式化` |
| ④ | `jishi 格式化` | 文本层也转（**解析不了的文件也能修** —— 这才是最需要它的时候） |
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")
扩展 = ROOT / "editors" / "vscode-jishi"


def _py(*args, cwd=None):
    return subprocess.run([sys.executable, "-m", "oracle.jishi.cli", *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180,
                          cwd=str(cwd) if cwd else str(ROOT))


# ---------------------------------------------------------------------------
# ④ jishi 格式化：全角空格 → 半角（1 → 2）
# ---------------------------------------------------------------------------

def test_格式化把全角空格缩进转成半角(tmp_path):
    """🔴 **1 个全角 → 2 个半角**（按视觉宽度，不是 1:1）。

    ⚠️ 这条**必须走全角空格的文件**：它**编译不过**，所以 printer 用不上，
    走的是文本层。而「编译不过的文件」恰恰是最需要 `--fmt` 的时候。
    """
    p = tmp_path / "全角.jsh"
    p.write_text('如果 真：\n　　打印("x")\n', encoding="utf-8", newline="\n")
    r = _py("--fmt", str(p))
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    行 = r.stdout.splitlines()
    assert 行[1] == '    打印("x")', f"没转成 4 个半角：{行[1]!r}"


def test_格式化之后就能跑了(tmp_path):
    """转完必须真的能执行 —— 只验文本变了不够。"""
    p = tmp_path / "转完.jsh"
    p.write_text('如果 真：\n　　打印("x")\n', encoding="utf-8", newline="\n")
    格式 = _py("--fmt", str(p)).stdout
    p2 = tmp_path / "转完2.jsh"
    p2.write_text(格式, encoding="utf-8", newline="\n")
    r = _py(str(p2))
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    assert "x" in r.stdout, r.stdout[:200]


def test_格式化不碰正文和字符串里的全角空格(tmp_path):
    """🔴 **只转「行首缩进」**。字符串里的 `　` 是**内容**，动了就是改语义。"""
    源 = '打印("甲　乙")\n令 甲 = "　"\n'
    p = tmp_path / "正文.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    r = _py("--fmt", str(p))
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    assert "甲　乙" in r.stdout, f"字符串里的全角空格被改了：{r.stdout!r}"
    assert '"　"' in r.stdout or "'　'" in r.stdout, r.stdout[:300]


def test_格式化不碰混用里的半角(tmp_path):
    """本来就是半角的部分一个字节都不能动。"""
    源 = "如果 真：\n    打印(1)\n"
    p = tmp_path / "半角.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    r = _py("--fmt", str(p))
    assert r.returncode == 0
    assert "    打印(1)" in r.stdout, r.stdout[:200]


# ---------------------------------------------------------------------------
# ③ E0103 文案
# ---------------------------------------------------------------------------

def test_E0103_点出输入法全角模式(tmp_path):
    """报错要说清「为什么会有全角空格」—— 用户最常见的成因是输入法开了全角模式。

    只说「不能用全角空格」的话，用户会觉得「我按的就是空格啊」，然后**原样重敲一遍**。
    """
    p = tmp_path / "报错.jsh"
    p.write_text('如果 真：\n　　打印("x")\n', encoding="utf-8", newline="\n")
    r = _py(str(p))
    assert r.returncode != 0
    文 = r.stdout + r.stderr
    assert "E0103" in 文, 文[:400]
    assert "全角模式" in 文, f"没点出输入法：{文[:500]}"
    assert "格式化" in 文, f"没给修法：{文[:500]}"


def test_E0103_的错误码字典也说明了输入法():
    """`jishi 解释 E0103` 读的是 `errcodes.INFO`，两份文案要对得上。"""
    sys.path.insert(0, str(ROOT))
    from oracle.jishi.errcodes import INFO
    条目 = INFO.get("E0103")
    assert 条目, "errcodes.INFO 里没有 E0103"
    文 = json.dumps(条目, ensure_ascii=False)
    assert "全角" in 文, 文[:300]
    assert "全角模式" in 文, f"why 里没点出输入法全角模式：{文[:400]}"


# ---------------------------------------------------------------------------
# ① ② VSCode 扩展
# ---------------------------------------------------------------------------

def test_扩展有不可见字符装饰器():
    """① 编辑时标出来：要有装饰类型 + 只扫行首缩进的正则。"""
    src = (扩展 / "extension.js").read_text(encoding="utf-8")
    assert "createTextEditorDecorationType" in src
    assert "registerInvisibleChars" in src, "没注册"
    assert "\\u3000" in src, "没认全角空格"
    assert "\\u200b" in src, "没认零宽字符"
    # 挂进 activate
    活 = src[src.index("async function activate"):]
    assert "registerInvisibleChars(context)" in 活, "没在 activate 里挂上"


def test_扩展的_on_save_只改行首缩进():
    """② 保存时自动转 —— 但**只碰行首缩进**（字符串里的全角空格是内容）。"""
    src = (扩展 / "extension.js").read_text(encoding="utf-8")
    assert "onWillSaveTextDocument" in src, "没挂保存钩子"
    assert "行首空白" in src, "没有「只取前导空白」的逻辑"
    # 1 个全角换 2 个半角
    assert "replace(/\\u3000/g, '  ')" in src or 'replace(/\\u3000/g, "  ")' in src, \
        "全角→半角的替换不是 1:2"


def test_扩展的配置项都在_package_json_里():
    """扩展里读了 `jishi.invisible.*`，`package.json` 就必须声明它们 ——
    否则设置页里看不到，用户没法关。"""
    cfg = json.loads((扩展 / "package.json").read_text(encoding="utf-8"))
    属性 = cfg["contributes"]["configuration"]["properties"]
    for 键 in ["jishi.invisible.标出全角空格", "jishi.invisible.标出零宽字符",
               "jishi.invisible.保存时转半角"]:
        assert 键 in 属性, f"package.json 里没有 {键}"
        assert 属性[键].get("description"), f"{键} 没有说明文字"
