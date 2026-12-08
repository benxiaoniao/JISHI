# -*- coding: utf-8 -*-
"""M271 · 三篇指南里的命令必须**真能跑**。

项目规矩（AGENTS §0.5 核心二）：「喂给模型的示例必须真能跑」——
文档里的命令同理。`examples/ai/few-shot.md` 的每段都进测试，
这三篇指南的**关键命令**也进。

## 这里验什么

| 指南 | 验的命令 |
|---|---|
| 脚手架指南 | `新项目` → `hello.jsh` → `测试 .` → `单文件` |
| 打包指南 | `打包 --help` 的选项都在（**不真打包** —— 太重，见下） |
| 嵌入指南 | `--json-errors` 的形状、`--dump-bytecode` 能出字节码 |

⚠️ **为什么不真跑 `打包`**：一次打包要生成四类产物（含 setup.exe），
在 CI 的共享 runner 上要几十秒到一分钟，而且**它验的是 packcmd 不是文档**。
`打包` 本身有 `test_m172*` 那一组在验。这里只钉「文档里写的选项真的存在」。

⚠️ **不真跑 `单文件`** 也同理 —— 但它便宜（几百毫秒），所以顺带验了。
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(*args, cwd=None, 超时=180):
    return subprocess.run([str(RUST), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=超时,
                          cwd=str(cwd) if cwd else str(ROOT))


# ---------------------------------------------------------------------------
# 一、三篇文档存在，且互相指路（读者不会走进死胡同）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("名", ["脚手架指南", "打包指南", "嵌入指南"])
def test_三篇都在(名):
    p = ROOT / "docs" / f"{名}.md"
    assert p.is_file(), f"缺 docs/{名}.md"
    assert p.stat().st_size > 2000, f"docs/{名}.md 太短，像是占位"


def test_三篇互相指路():
    """每篇末尾都要能走到另外两篇 —— 否则读者在某一篇里就到头了。"""
    for 名 in ["脚手架指南", "打包指南", "嵌入指南"]:
        文 = (ROOT / "docs" / f"{名}.md").read_text(encoding="utf-8")
        别的 = [x for x in ["脚手架指南", "打包指南", "嵌入指南"] if x != 名]
        for 另 in 别的:
            assert 另 in 文, f"docs/{名}.md 里没有指向「{另}」的链接"


# ---------------------------------------------------------------------------
# 二、脚手架指南的流程（真跑）
# ---------------------------------------------------------------------------

def test_脚手架流程全通(tmp_path):
    """`新项目` → 跑 → 测 —— 指南第 1~3 步。

    🔴 **顺带钉住 `打包.json` 的 `入口` 与 `说明.md` 的说法一致**：
    M271 之前脚手架给的 `入口` 是 `{名}.exe`，而 `说明.md` 让人直接
    `jishi 打包 .` —— 一跑就报「入口不在目录里」。现在说明里先教 `单文件`。
    """
    r = _跑("新项目", "演示", cwd=tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    目录 = tmp_path / "演示"
    for 文件 in ["hello.jsh", "hello_test.jsh", "打包.json", "说明.md"]:
        assert (目录 / 文件).is_file(), f"脚手架没生成 {文件}"

    # 第 2 步：跑
    r2 = _跑("hello.jsh", cwd=目录)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[:400]
    assert "你好" in r2.stdout, r2.stdout[:300]

    # 第 3 步：测
    r3 = _跑("测试", ".", cwd=目录)
    assert r3.returncode == 0, (r3.stdout + r3.stderr)[:400]
    assert "1/1" in r3.stdout or "通过" in r3.stdout, r3.stdout[:400]


def test_脚手架的入口说法与说明一致(tmp_path):
    """`打包.json` 的 `入口` 必须和 `说明.md` 教的**同一个名字**。

    这条防的是「模板 A 写 `.exe`、模板 B 写 `.jsh`」那种对不上。
    """
    _跑("新项目", "对齐", cwd=tmp_path)
    目录 = tmp_path / "对齐"
    配置 = json.loads((目录 / "打包.json").read_text(encoding="utf-8"))
    说明 = (目录 / "说明.md").read_text(encoding="utf-8")
    assert 配置["入口"] == "对齐.exe", 配置
    assert "对齐.exe" in 说明, "说明.md 里没提 `入口` 指向的那个文件"
    # 说明里必须**先教单文件**再教打包（顺序错了用户会撞校验）
    单文件位置 = 说明.find("单文件")
    打包位置 = 说明.find("## 打包")
    assert 单文件位置 != -1, "说明.md 没教 `单文件`"
    assert 打包位置 != -1, "说明.md 没教 `打包`"
    assert 单文件位置 < 打包位置, "说明.md 里 `打包` 排在 `单文件` 前面 —— 顺序反了"


def test_单文件能生成可执行文件(tmp_path):
    """指南第 4 步。⚠️ 它会写一个几百 KB 的 exe —— 但**很便宜**（秒级）。"""
    _跑("新项目", "单体", cwd=tmp_path)
    目录 = tmp_path / "单体"
    r = _跑("单文件", "hello.jsh", "-o", "单体.exe", cwd=目录, 超时=180)
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    产物 = 目录 / "单体.exe"
    assert 产物.is_file() and 产物.stat().st_size > 10000, "单文件产物没生成"


# ---------------------------------------------------------------------------
# 三、打包指南：选项真的存在
# ---------------------------------------------------------------------------

def test_打包指南里写的选项都存在():
    """`--出` / `--名字` / `--版本` / `--入口` / `--目标` / `--安装器` —— 一个都不能少。

    ⚠️ 不真打包（太重），只验**帮助文本里认这些开关**。
    """
    r = _跑("打包", "--help")
    文 = r.stdout + r.stderr
    for 选项 in ["--出", "--名字", "--版本", "--入口", "--目标", "--安装器"]:
        assert 选项 in 文, f"`jishi 打包` 不认识 {选项}：{文[:300]}"
    # 四类产物的名字也要在（指南第 2 节列了它们）
    for 类 in ["便携", "安装包", "应用", "压缩包"]:
        assert 类 in 文, f"帮助里没提「{类}」：{文[:400]}"


# ---------------------------------------------------------------------------
# 四、嵌入指南：三条路各验一条
# ---------------------------------------------------------------------------

def test_命令行路_json错误形状(tmp_path):
    """指南 ① 里的 `--json-errors` —— 形状必须是文档写的那个。"""
    p = tmp_path / "坏.jsh"
    p.write_text("令 甲 = 1/0\n", encoding="utf-8")
    r = _跑("--json-errors", str(p))
    文 = (r.stdout.strip() or r.stderr.strip())
    起 = 文.find("{")
    assert 起 >= 0, f"没有 JSON：{文[:300]}"
    d = json.loads(文[起:])
    assert d["ok"] is False
    错 = d["errors"][0]
    for 键 in ["code", "title", "line", "col"]:
        assert 键 in 错, f"JSON 里缺 `{键}`：{错}"


def test_命令行路_dump_bytecode能出字节码(tmp_path):
    """指南 ③ 里「字节码从哪来」那条命令。"""
    p = tmp_path / "小.jsh"
    p.write_text("令 甲 = 1\n打印(甲)\n", encoding="utf-8")
    r = _跑("--dump-bytecode", str(p))
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    起 = r.stdout.find("{")
    assert 起 >= 0, f"没输出 JSON 字节码：{r.stdout[:300]}"
    d = json.loads(r.stdout[起:])
    assert d.get("format") == "jishi-bytecode", d.get("format")
    assert d.get("checksum"), "字节码没有 checksum（文档说带 sha256）"


def test_嵌入指南引用的文件都在():
    """文档里点名的路径（`jsvm.h` / `hello.c`）必须真的存在。

    ⚠️ 这类「文档指向不存在的文件」最伤：读者照着找，找不到就卡住。
    """
    for 路径 in ["cvm/include/jsvm.h", "examples/embed/hello.c",
                 "examples/embed/README.md"]:
        assert (ROOT / 路径).is_file(), f"文档引用的 {路径} 不存在"
