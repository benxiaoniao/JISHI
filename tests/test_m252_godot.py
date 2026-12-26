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


def test_README_写了已知限制():
    """🔴 这一站最重要的一条判据：**把不完美的地方写清楚**。

    M252 现在是「能跑」了，但**有三处已知限制**（输出走 print_error 显示红色 /
    参数表没填 / 退出时报 ObjectDB 泄漏）。如果 README 只写「成功」，下一个人
    会以为这些都正常，然后在生产里撞上。

    ⇒ 判据盯的不是「有没有做完」，是「**有没有说实话**」。
    """
    文 = (例子 / "README.md").read_text(encoding="utf-8")
    for 要点 in ("print_error", "arguments_info", "ObjectDB"):
        assert 要点 in 文, f"README 没写「{要点}」这条已知限制"

    # 我踩过的坑必须留在里面（不然下一轮会再记错一遍）
    assert "没有这个类型" in 文 or "godot-cpp" in 文, (
        "README 没提醒「GDExtension 里没有 String 结构体」—— 这是个必踩的坑")
    assert "print_line" in 文, "README 没提醒「GDExtension 没有 print_line」"
    assert "initialize" in 文, "README 没写「注册要在 initialize 回调里」"
    assert "ClassDB.instantiate" in 文, (
        "README 没写「GDScript 要用 ClassDB.instantiate，不能 Jishi.new()」")


def test_c桥文件在且没被掏空():
    """C 桥必须**真写在仓库里**（不是只有文档）。

    ⚠️ 这条以前是反的（「不许留编译不过的 C」）—— 那时 C 桥没写。
    现在它写完了、能编、有判据真跑过 ⇒ 判据改成「**在，且不是空壳**」。
    """
    桥 = 例子 / "src" / "jishi_gdext.c"
    assert 桥.is_file(), "src/jishi_gdext.c 不在 —— C 桥被删了？"
    文 = 桥.read_text(encoding="utf-8")
    assert "jishi_godot_library_init" in 文, "没找到入口函数"
    assert "initialize" in 文, "没挂 initialize 回调（注册不会生效）"
    assert "object_set_instance" in 文, "没绑实例（p_instance 会是垃圾）"
    assert "jishi_embed_run_source" in 文, "没调嵌入层 —— 那它跑什么？"
    # 至少要有点体量（防「只剩个 shell」）
    assert len(文.splitlines()) > 200, f"C 桥只有 {len(文.splitlines())} 行，像被掏空了"


# ---------------------------------------------------------------------------
# 真在 Godot 里跑一遍（有 Godot 才跑；⚠️ 打「计时」= 进串行节）
# ---------------------------------------------------------------------------

import os
import shutil
import subprocess

_有godot = any((Path(p) / "Godot_v4.7.2-stable_win64_console.exe").is_file()
               for p in ("F:/Godot", "C:/Godot"))


def _找godot():
    for d in ("F:/Godot", "C:/Godot"):
        p = Path(d)
        if not p.is_dir():
            continue
        xs = sorted(p.glob("Godot_v*_console.exe")) or sorted(p.glob("Godot_v*_win64.exe"))
        if xs:
            return xs[-1]
    return None


@pytest.mark.重活   # M346：要 `--import` + 启引擎，纯重活（不断言墙上时间）—— 进第 3 节「重活节」
@pytest.mark.skipif(not _有godot, reason="本机没有 Godot（CI 上是空白）")
def test_在Godot里真跑一段基石代码(tmp_path):
    """**这是 M252 唯一一条「真跑」判据**。

    它做的事：把示例项目复制到临时目录 → 编 dll → `--import` → 跑主场景 →
    检查输出里有基石算出来的值。

    ⚠️ 这条在 **CI 上是空白**（runner 没 Godot）。「跳过不等于验过」——
    CHANGELOG 里写清了哪台机器验过。

    M347：这是不断言墙上时间的重活 —— 输入（示例源码/C 桥/构建脚本/嵌入层源码/
    Godot 可执行文件）没变就复用上次的**输出快照**（`conftest.只读结果缓存`；
    输出缺任何一条期望就不缓存；`JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制真跑）；
    下面的断言仍逐条对快照 grep，一条不少。
    """
    godot = _找godot()
    if godot is None:
        pytest.skip("找不到 Godot 可执行文件")

    from conftest import 只读结果缓存

    期望 = ("总分 259", "平均 86.3", "返回码 = 0", "不能除以零", "2 │", "^")
    键文件们 = [
        ROOT / "tools" / "build_embed.py", ROOT / "tools" / "build_godot_gdext.py",
        ROOT / "examples" / "embed" / "c" / "jishi_embed.h",
        ROOT / "rust" / "Cargo.toml", ROOT / "rust" / "Cargo.lock",
        ROOT / "rust" / "build.rs",
        *sorted((ROOT / "rust" / "src").rglob("*.rs")),
        *sorted((ROOT / "rust-embed").glob("Cargo.*")),
        *sorted((ROOT / "rust-embed" / "src").rglob("*.rs")),
        *sorted(p for p in 例子.rglob("*") if p.is_file()
                and ".godot" not in p.parts
                and p.suffix in (".gd", ".tscn", ".godot", ".gdextension", ".md", ".c", ".h")),
    ]
    键文本 = (f"{godot}\n{godot.stat().st_size}:{int(godot.stat().st_mtime)}\n"
              f"{sys.executable}\n{sys.version}")

    def 生成():
        # ① 编（符号 + 拷贝）—— 用正式脚本，不自己拼命令
        env = dict(os.environ)
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_embed.py")],
                           capture_output=True, text=True, encoding="utf-8", timeout=1200)
        if r.returncode != 0:
            pytest.skip(f"编不出嵌入层（缺工具链）：{r.stderr[-200:]}")
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_godot_gdext.py"),
                            "--godot", str(godot)],
                           capture_output=True, text=True, encoding="utf-8", timeout=1200, env=env)
        assert r.returncode == 0, f"编 GDExtension 失败：\n{r.stdout[-1200:]}\n{r.stderr[-1200:]}"

        # ② 复制整个示例目录到临时位置（别污染仓库）
        项目 = tmp_path / "proj"
        shutil.copytree(例子, 项目, ignore=shutil.ignore_patterns(".godot"))

        # ③ `--import`（**必须**，否则 Godot 不认 .gdextension —— 实测过）
        subprocess.run([str(godot), "--headless", "--path", str(项目), "--import"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=600)

        # ④ 跑主场景几帧
        r = subprocess.run([str(godot), "--headless", "--path", str(项目),
                            "--quit-after", "60"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
        return {"出": r.stdout + r.stderr}

    结果 = 只读结果缓存("m252_godot真跑", 键文本, 键文件们, 生成,
                        可缓存=lambda r: all(x in r.get("出", "") for x in 期望))
    出 = 结果["出"]
    # 基石算出来的值真的出来了（`总分 259` / `平均 86.3` 来自 main.gd 里那段）
    assert "总分 259" in 出, f"没看到基石算出的总分：\n{出[-1500:]}"
    assert "平均 86.3" in 出, f"没看到基石算出的平均分：\n{出[-1500:]}"
    assert "返回码 = 0" in 出, f"跑失败（返回码非 0）：\n{出[-1500:]}"
    # 报错那条也要成立（带源码行 + ^）
    assert "不能除以零" in 出
    assert "2 │" in 出 and "^" in 出, f"错误显示没带源码行/指针：\n{出[-1500:]}"
