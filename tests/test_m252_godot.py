# -*- coding: utf-8 -*-
"""M252 · Godot 4 的 GDExtension 示例（骨架阶段）。

## 这一站现在的状态（**诚实版**）

| 件 | 状态 |
|---|---|
| `project.godot` / `main.tscn` / `main.gd` | ✅ |
| `jishi.gdextension` | ✅ |
| 嵌入层 dll（M251） | ✅ 已能用 |
| **GDExtension 的 C 桥** | ❌ **还没写**（README 里留了核对清单） |

⇒ 这组判据只验**已经成立的事**：配置文件齐、`entry_symbol` 和文档说的一致、
README 把「没做完」写清楚了。**不假装 GDExtension 能用**。

⚠️ **为什么没有「真在 Godot 里跑一遍」的判据**：CI 上没有 Godot，
本机有也不该让判据去启动 GUI（`JISHI_NO_GUI` 那条线）。真要验，是作者在
有 Godot 的机器上手动跑 —— 这属于「CI 上是空白」的那类，诚实记在 CHANGELOG 里。
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
例子 = ROOT / "examples" / "embed" / "godot"
GODOT = Path("F:/Godot")


def test_项目文件齐全():
    """Godot 打开一个项目要这几样，少一样就打不开。"""
    必需 = ["project.godot", "main.tscn", "main.gd", "jishi.gdextension", "README.md"]
    缺 = [f for f in 必需 if not (例子 / f).is_file()]
    assert not 缺, f"examples/embed/godot/ 少了：{缺}"


def test_gdextension的entry_symbol是具体名字():
    """`entry_symbol` 必须是**具体函数名**，不能留占位符。

    ⚠️ Godot 加载失败时只报「找不到入口」，不告诉你哪里写错 —— 所以这条要钉住。
    """
    文 = (例子 / "jishi.gdextension").read_text(encoding="utf-8")
    m = re.search(r"^entry_symbol\s*=\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", 文, re.M)
    assert m, "jishi.gdextension 里没有 entry_symbol"
    assert m.group(1) == "jishi_godot_library_init", (
        f"entry_symbol 是 {m.group(1)}，但 C 侧的约定名是 jishi_godot_library_init")
    # 兼容版本不能低于 4.2（`classdb_register_extension_class6` 是 4.2 才有）
    最低 = re.search(r'compatibility_minimum\s*=\s*"([\d.]+)"', 文)
    assert 最低 and tuple(map(int, 最低.group(1).split(".")[:2])) >= (4, 2), (
        "compatibility_minimum 低于 4.2 —— 那个版本没有 `..._class6`")


def test_main_gd_会先检查类在不在():
    """`main.gd` 必须先 `ClassDB.class_exists("Jishi")` 再 `new()`。

    否则用户拿到的是一个**含糊的 null 报错**（「Invalid call. Nonexistent function
    'new' in base 'Nil'」），看不出是「GDExtension 没加载」。
    """
    文 = (例子 / "main.gd").read_text(encoding="utf-8")
    assert 'class_exists("Jishi")' in 文, "没检查类存在就 `Jishi.new()` —— 报错会看不懂"
    assert "push_error" in 文, "没加载时该给一句能照做的提示"


def test_README_把没做完的写清楚了():
    """🔴 这条是这一站最重要的一条判据。

    如果 README 只写「已完成」，下一个人（或三个月后的我）会以为 GDExtension
    能用、去调 `Jishi.new()`、然后困惑为什么崩。**必须写明「C 桥还没写」**。
    """
    文 = (例子 / "README.md").read_text(encoding="utf-8")
    assert "还没写" in 文 or "待办" in 文, "README 没写「哪部分没做完」"
    assert "jishi_godot_library_init" in 文, "README 没留下 C 桥的约定名"
    # 我踩过的错要留在里面（不然下一轮会再踩一遍）
    assert "没有 `String`" in 文 or "没有 String" in 文, (
        "README 没提醒「GDExtension 里没有 String 结构体」—— 这是个必踩的坑")
    assert "print_line" in 文, "README 没提醒「GDExtension 没有 print_line」"
    assert "initialize" in 文, "README 没写「注册要在 initialize 回调里」"


def test_没留下编译不过的c代码():
    """仓库里**不许**有「我知道它编不过」的 C 文件。

    我这一轮试的那版删了 —— 留着比不留更糟：下一个人会以为它只是有点小问题，
    去改几行，然后浪费半天。核对清单留在 README 里就够了。
    """
    for p in 例子.rglob("*.c"):
        pytest.fail(f"examples/embed/godot/{p.relative_to(例子)} 是没验证过的 C —— "
                    "要么写完验过再放，要么把清单写进 README（见那里）")


# ---------------------------------------------------------------------------
# 一条**删掉**的判据（记在这里，免得下次又想加）
# ---------------------------------------------------------------------------
#
# 我原来写了一条：`skipif 有 F:/Godot` 就启动 `Godot --version` 查版本 ≥ 4.2。
# **删了**，因为它**代价远大于价值**：
#
# · 启动 Godot 会初始化 Vulkan / 显卡驱动，在本机实测要好几秒；
# · 它在**并行节**里一跑，第 1 节从 490 秒涨到 **693 秒**，
#   然后 `test_m111` / `test_m138` 开始偶发红、**worker 直接硬崩**（「node down」）。
# · 而它验证的东西（「Godot 够不够新」）**不是代码的事** —— README 里一句话就够。
#
# ⇒ 判据该验**代码行为**，不该验**机器装了什么**。真要在 Godot 里跑一遍，
#   那是有 Godot 的人手动做的事（CHANGELOG 里写清了「CI 上是空白」）。
