# -*- coding: utf-8 -*-
"""M249 · `包.安装` / `包.列出`（语言级的包管理，**只认本地来源**）。

## 这一站划的线（有意，不是没做完）

| 能力 | Python 宿主 | Rust 宿主 | C VM |
|---|---|---|---|
| `包.加载` | ✅ | ✅（M237） | ❌ 明确报错 |
| `包.列出` | ✅ | ✅ | ❌ 明确报错 |
| `包.安装` | ✅（目录 + zip） | ❌ 指向 `jishi 安装` | ❌ 同 |

**为什么 Rust 不做 `包.安装`**：`install_package_zip` 要解压 zip，而本项目
**零第三方依赖** —— 自己写 inflate 是一整站的工作量，只为一条和命令行等价的能力。
装包本来就该走 `jishi 安装`（它还带索引解析、依赖闭包、`jishi.lock`）。
⇒ Rust 侧给**能照做**的话，不是「还不支持」四个字。

⚠️ 这是「另一个宿主暂时没有就把话说清楚」的口径（与 `串口` / `路径.监视` 在
Python 侧的处理同一个原则），**不是**「因为沙箱所以不做」。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")


def _跑(代码: str, *, 后端: str = "py", cwd=None):
    """跑一段基石程序（临时文件带 pid，避免并行撞车）。"""
    目 = Path(cwd or os.getcwd()) / f"_m249_{os.getpid()}.jsh"
    目.write_text(代码, encoding="utf-8", newline="\n")
    try:
        if 后端 == "rust":
            r = subprocess.run([str(RUST), str(目)], capture_output=True, text=True,
                               encoding="utf-8", timeout=120, cwd=cwd)
        else:
            r = subprocess.run([PY, "-m", "oracle.jishi.cli", str(目)],
                               capture_output=True, text=True, encoding="utf-8",
                               timeout=120, cwd=cwd)
        return r.stdout, r.stderr, r.returncode
    finally:
        目.unlink(missing_ok=True)


@pytest.fixture()
def 一个包(tmp_path):
    """造一个临时包（目录 + 包.json + 入口），返回目录路径。"""
    名 = "M249探针包"
    目录 = tmp_path / 名
    目录.mkdir()
    (目录 / "包.json").write_text(
        json.dumps({"名字": 名, "版本": "1.2.3", "描述": "M249 判据用的临时包"},
                   ensure_ascii=False), encoding="utf-8")
    (目录 / "入口.jsh").write_text("函数 打招呼(名)：\n    返回 \"你好，\" + 名\n",
                                 encoding="utf-8")
    return 目录, 名


def test_列出_在干净环境也不崩():
    """没装任何包时 `包.列出()` 给空列表（不是报错）。"""
    出, 错, 码 = _跑("导入 包\n令 xs = 包.列出()\n打印(长度(xs) >= 0)\n")
    assert 码 == 0, 错[:300]
    assert "真" in 出


def test_安装目录_然后列得出(一个包):
    目录, 名 = 一个包
    # ⚠️ 用**位置参数**：Rust 侧的命名参数要先过 `stdlib_sigs` 的映射，
    #    而它本来就不支持 `安装` —— 那条路会先报「暂不支持命名参数」，
    #    把真正的提示挡住。位置参数直接进函数体，拿到的是那句能照做的话。
    出, 错, 码 = _跑(f'导入 包\n令 名 = 包.安装("{目录.as_posix()}")\n'
                   f'打印(名)\n', cwd=str(目录.parent))
    assert 码 == 0, (出 + 错)[:400]
    assert 名 in 出


def test_版本约束不满足就报错(一个包):
    目录, _ = 一个包
    出, 错, 码 = _跑(f'导入 包\n包.安装("{目录.as_posix()}")\n'
                   f'包.安装("{目录.as_posix()}", ">=9.0", 真)\n',
                   cwd=str(目录.parent))
    assert 码 != 0
    assert "不满足" in (出 + 错)


def test_路径不存在时指向命令行(一个包):
    出, 错, 码 = _跑('导入 包\n包.安装("没有这个目录")\n')
    assert 码 != 0
    文 = 出 + 错
    assert "不存在" in 文
    assert "jishi\", \"安装" in 文 or "jishi 安装" in 文, "没指向命令行那条路"


@pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")
def test_Rust_列出也能用():
    出, 错, 码 = _跑('导入 包\n打印(长度(包.列出()) >= 0)\n', 后端="rust")
    assert 码 == 0, (出 + 错)[:300]
    assert "真" in 出


@pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")
def test_Rust_安装给的是能照做的话():
    """Rust 宿主不做 `包.安装`（zip 要 inflate，零依赖下不划算）——
    但必须给**能照做**的话，而不是「还不支持」四个字。"""
    出, 错, 码 = _跑('导入 包\n包.安装("随便什么")\n', 后端="rust")
    assert 码 != 0
    文 = 出 + 错
    assert "jishi 安装" in 文, f"没指向命令行：{文[:300]}"
