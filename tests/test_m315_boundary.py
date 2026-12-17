# -*- coding: utf-8 -*-
"""M315 · 基石语言自身安装程序与开放打包解耦（边界判据）。

## 两套系统，各管各的

| | 通用打包（开放能力） | 语言自身安装/升级 |
|---|---|---|
| 代码 | `packcmd.rs` / `packcmd.py` / `pack.rs` / `打包.py` / 官方目标适配器；安装器存根（向导/内核）作为官方 `安装包`/`桌面` 目标的**可选依赖** | `tools/build_release.py` / `build_version_manifest.py`、`selfupdate.rs`、`install*.sh/ps1` |
| 文档 | `docs/打包指南.md` / `docs/打包规范.md` / `docs/打包手工清单.md` | `docs/安装与升级.md` |
| 依赖方向 | **不引用**语言安装、自更新、发行配置 | 可以 dogfood 打包能力（单向：语言发行 → 打包） |

## 这里钉什么

1. 通用打包源码（含安装器存根/内核）与通用打包文档里没有语言发行链标识符/链接；
2. 语言发行链可以引用打包能力（单向），且发行脚本仍把自解压存根放进 `bin/`（M181）；
3. **移走语言发行存根后**，用户项目的 `便携`/`压缩包`/自定义目标仍能构建并校验；
   `安装包` 目标明确说这是可选依赖（退出码 2、不出半成品），两宿主一致；
4. 两套文档各自完整、互不混：`docs/安装与升级.md` 讲清装/升/修/卸/自更新且不复述
   打包协议；通用文档不指向它；
5. 通用目标的判据不直接读/调语言发行脚本；
6. 老安装器判据（M288/M289/M290 等）与「读旧安装」能力仍在。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

RUST = rust_exe_path()

#: 通用打包链路（代码 + 安装器存根/内核）。这些文件里**不许出现**语言发行链的
#: 标识符 / 文档链接 / 自更新策略。
通用代码们 = [
    "rust/src/packcmd.rs",
    "rust/src/stdlib/pack.rs",
    "rust/src/bin/packstub.rs",
    "rust/src/bin/packstub/向导.rs",
    "rust/src/bin/packstub/语言.rs",
    "rust/src/bin/packstub/形态.rs",
    "rust/src/installer.rs",
    "oracle/jishi/packcmd.py",
    "oracle/jishi/stdlib/打包.py",
]

通用文档们 = [
    "docs/打包规范.md",
    "docs/打包指南.md",
    "docs/打包手工清单.md",
]

#: 通用示例也归通用打包一边（不依赖语言发行配置）。
通用示例们 = [
    "examples/pack/README.md",
    "examples/pack/归档目标/工具/归档目标.jsh",
    "examples/pack/归档目标/打包.json",
]

#: 通用目标的判据：不直接读/调语言发行脚本。
通用打包判据们 = [
    "tests/test_m171_pack.py",
    "tests/test_m171_pack_zip.py",
    "tests/test_m172_pack_cmd.py",
    "tests/test_m177_runtime_pack.py",
    "tests/test_m271_docs.py",
    "tests/test_m313_pack_adapters.py",
    "tests/test_m314_targets.py",
]

#: 语言发行链的标识符（出现在通用打包链路里 = 边界破了）。
发行链禁词 = [
    r"\bselfupdate\b",
    r"jishi\s*升级",
    r"卸载\s*--自身",
    r"\bJISHI_HOME\b",
    r"\bJISHI_RELEASE_INDEX\b",
    r"\bJISHI_NO_PATH\b",
    r"jishi-release\.json",
    r"\bbuild_release\b",
    r"\bbuild_version_manifest\b",
    r"sync-to-cnb",
    r"release\.yml",
    r"install\.ps1",
    r"uninstall\.ps1",
    r"安装与升级",
    r"自更新",
    r"语言安装",
]


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _命中(文: str, 禁词们: list[str]) -> list[str]:
    坏 = []
    for pat in 禁词们:
        for m in re.finditer(pat, 文):
            行号 = 文.count("\n", 0, m.start()) + 1
            行 = 文.splitlines()[行号 - 1].strip()
            坏.append(f"第 {行号} 行：{行[:120]}")
            break
    return 坏


# ---------------------------------------------------------------------------
# 一、静态边界：通用打包不引用语言发行链
# ---------------------------------------------------------------------------

def test_通用打包源码不引用语言发行链():
    """`packcmd.rs` / `packcmd.py` / `pack.rs` / `打包.py` / 安装器存根与内核——
    不许出现 `selfupdate`、`jishi 升级`、`build_release`、`JISHI_HOME`、
    `jishi-release.json` 等语言发行链标识符。

    说明：`jishi-pack-stub` 是官方 `安装包`/`桌面` 目标的可选依赖（存根二进制的
    名字），不是语言发行配置，所以不在禁词里；`share/基石.ico` 是 M314 起的
    官方图标约定，同样不算。
    """
    坏 = []
    for 相对 in 通用代码们:
        assert (ROOT / 相对).is_file(), f"文件不见了：{相对}"
        坏 += [f"{相对} {x}" for x in _命中(_读(相对), 发行链禁词)]
    assert not 坏, "通用打包链路里出现了语言发行链标识符：\n" + "\n".join(坏[:20])


def test_通用打包文档与示例不定义语言安装_也不指向它():
    """通用打包文档（规范/指南/手工清单）与示例里没有语言发行链标识符，也没有
    指向 `docs/安装与升级.md` 的链接 —— 两套文档互相不定义对方。"""
    坏 = []
    for 相对 in 通用文档们 + 通用示例们:
        assert (ROOT / 相对).is_file(), f"文件不见了：{相对}"
        坏 += [f"{相对} {x}" for x in _命中(_读(相对), 发行链禁词)]
    assert not 坏, "通用打包文档/示例混入了语言发行内容：\n" + "\n".join(坏[:20])

    # 规范里必须有明确的排除声明（语言自身的发行安装不属于打包规范）
    规范 = _读("docs/打包规范.md")
    assert "语言自身的发行安装" in 规范 and "不属于打包规范" in 规范, \
        "docs/打包规范.md 里没有「语言自身发行安装不属于打包规范」的边界声明"


# ---------------------------------------------------------------------------
# 二、两套文档各自读得清
# ---------------------------------------------------------------------------

def test_安装与升级文档存在_只讲语言本体():
    """`docs/安装与升级.md` 必须在，讲全装/升/修/卸/自更新，且不复述打包协议。"""
    p = ROOT / "docs" / "安装与升级.md"
    assert p.is_file(), "缺 docs/安装与升级.md（M315 要两套文档）"
    文 = p.read_text(encoding="utf-8")
    assert len(文) > 2000, "docs/安装与升级.md 太短，像占位"
    for 词 in ["安装", "升级", "修复", "卸载", "自更新", "jishi 升级",
               "jishi 卸载 --自身", "unins000.exe", "jishi-release.json",
               "install.sh", "版本清单", "回滚", "JISHI_HOME"]:
        assert 词 in 文, f"docs/安装与升级.md 里缺「{词}」"

    # 语言安装文档可以单向指向打包能力（dogfood），但不定义打包协议本身
    for 词 in ["打包.json", "清单.json", "--暂存", "--结果", "目标适配器", "适配器"]:
        assert 词 not in 文, f"docs/安装与升级.md 里混进了打包协议细节「{词}」"

    # 指南与安装文档的两套口径不混：指南没有安装升级步骤
    指南 = _读("docs/打包指南.md")
    assert "jishi 升级" not in 指南 and "卸载 --自身" not in 指南
    assert "安装与升级" not in 指南


def test_语言发行链可以单向引用打包能力():
    """发行脚本（消费者）可以调用/读取打包能力 —— 方向只能这一侧。

    M181：发行包的 `bin/` 里必须带 `jishi-pack-stub.exe`（M315 迁到这里：
    它是发行链断言，不该混在通用目标的判据里）。
    """
    发行 = _读("tools/build_release.py")
    assert '"打包"' in 发行 and '"安装包"' in 发行, \
        "build_release.py 应该以消费者身份调用 `jishi 打包 --目标 安装包`（dogfood）"
    assert "jishi-pack-stub" in 发行, (
        "build_release.py 里没提 `jishi-pack-stub` —— 发行包会缺它，"
        "用户就没法给自己的程序打安装包")
    assert 'bin_dir / "jishi-pack-stub.exe"' in 发行, (
        "存根没被**拷进 `bin/`**（只在注释里提一句不算）—— `找存根()` 找的就是"
        "「和 jishi 放在一起」")
    assert "jishi-release" in _读("tools/build_version_manifest.py")

    自更新 = _读("rust/src/selfupdate.rs")
    for 词 in ["crate::installer", "JISHIPK1", "/VERYSILENT", "/DIR=",
               "unins000.exe", "uninstall.exe"]:
        assert 词 in 自更新, f"selfupdate.rs 少了「{词}」（老安装升级/读旧安装能力）"

    # 反向：通用核心打包代码里没有 use crate::selfupdate / import selfupdate
    for 相对 in 通用代码们:
        文 = _读(相对)
        assert "crate::selfupdate" not in 文, f"{相对} 反向依赖了 selfupdate"
        assert "oracle.jishi.selfupdate" not in 文, f"{相对} 反向依赖了 selfupdate"


# ---------------------------------------------------------------------------
# 三、删掉/移走语言发行存根，用户打包仍可用；安装包目标明确说可选依赖
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")
def test_移走存根后_Rust侧用户目标仍可构建与校验_安装包明确可选依赖():
    """把 `jishi-rs.exe` 拷到一个**没有 `jishi-pack-stub` 的孤立目录**再跑：
    `便携`/`压缩包` 照常产出且 `打包.校验` 通过；`安装包` 退出码 2 且说明是
    可选依赖（不产半成品）。
    """
    孤根 = Path(tempfile.mkdtemp(prefix="m315孤-"))
    try:
        孤目录 = 孤根 / "bin"
        孤目录.mkdir()
        孤引擎 = 孤目录 / RUST.name
        shutil.copy2(RUST, 孤引擎)
        源 = 孤根 / "项目"
        源.mkdir()
        (源 / "程序.jsh").write_text('打印("m315")\n', encoding="utf-8", newline="\n")
        出 = 孤根 / "出"
        环境 = os.environ.copy()
        环境.pop("JISHI_PACK_ADAPTERS", None)

        def 跑(*额外):
            return subprocess.run(
                [str(孤引擎), "打包", str(源), "--出", str(出),
                 "--名字", "隔离Demo", "--版本", "1.0.0", "--入口", "程序.jsh",
                 *额外],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=300, env=环境, cwd=str(孤根))

        # 1) 不需要存根的目标照常工作
        r = 跑("--目标", "便携,压缩包", "--安静")
        assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
        zip_p = 出 / "隔离Demo-1.0.0.zip"
        tar_p = 出 / "隔离Demo-1.0.0-linux-x64.tar.gz"
        assert zip_p.is_file() and tar_p.is_file(), list(出.iterdir())
        from oracle.jishi.stdlib import 打包 as 打包模块
        验 = 打包模块.校验(str(zip_p))
        assert 验["通过"] is True, 验.get("问题们")
        with tarfile.open(tar_p, "r:gz") as tf:
            名们 = tf.getnames()
        assert any(n.endswith("install.sh") for n in 名们) and \
            any(n.endswith("程序.jsh") for n in 名们), 名们[:10]

        # 2) 只有安装包相关目标要求存根，并且明确说是可选依赖
        出2 = 孤根 / "出2"
        r2 = subprocess.run(
            [str(孤引擎), "打包", str(源), "--出", str(出2),
             "--名字", "隔离Demo", "--版本", "1.0.0", "--入口", "程序.jsh",
             "--目标", "安装包"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300, env=环境, cwd=str(孤根))
        文 = r2.stdout + r2.stderr
        assert r2.returncode == 2, f"缺存根应退出码 2：{文[-500:]}"
        assert "jishi-pack-stub" in 文 and "可选依赖" in 文 and "其它目标不受影响" in 文, 文[-600:]
        assert not 出2.exists() or not any(p.is_file() for p in 出2.rglob("*")), \
            "缺存根报错却留下了半成品"
    finally:
        shutil.rmtree(孤根, ignore_errors=True)


def test_移走存根后_Python侧单文件仍可_安装包明确可选依赖(monkeypatch, capsys, tmp_path):
    """Python 参考侧同口径：把 `_找存根()` 换成空，`便携` 仍出可校验 zip；
    `安装包` 退出码 2 + 同一句可选依赖提示。"""
    from oracle.jishi import packcmd
    from oracle.jishi.stdlib import 打包 as 打包模块

    源 = tmp_path / "项目"
    源.mkdir()
    (源 / "程序.jsh").write_text("打印(1)\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(packcmd, "_找存根", lambda: "")

    出 = tmp_path / "出"
    码 = packcmd.打包命令([str(源), "--出", str(出), "--名字", "Py无存根",
                         "--版本", "1.0.0", "--入口", "程序.jsh",
                         "--目标", "便携", "--安静"])
    assert 码 == 0
    zip_p = 出 / "Py无存根-1.0.0.zip"
    assert zip_p.is_file()
    assert 打包模块.校验(str(zip_p))["通过"] is True

    capsys.readouterr()
    出2 = tmp_path / "出2"
    码2 = packcmd.打包命令([str(源), "--出", str(出2), "--名字", "Py无存根",
                          "--版本", "1.0.0", "--入口", "程序.jsh",
                          "--目标", "安装包"])
    捕获 = capsys.readouterr()
    文 = 捕获.out + 捕获.err
    assert 码2 == 2, 文[-500:]
    assert "jishi-pack-stub" in 文 and "可选依赖" in 文 and "其它目标不受影响" in 文, 文[-600:]
    assert not 出2.exists() or not any(p.is_file() for p in 出2.rglob("*"))


# ---------------------------------------------------------------------------
# 四、通用打包的判据不调用语言发行脚本
# ---------------------------------------------------------------------------

def test_通用打包判据不调用语言发行脚本():
    """通用目标的测试不许 `import build_release` / 读发行脚本 / 调发行命令；
    发行链相关的断言集中在 `test_m315_boundary.py`（本节）。"""
    禁 = ["build_release", "build_version_manifest", "selfupdate",
          "docs/安装与升级", "jishi 升级", "tools/install.sh", "install.ps1",
          "uninstall.ps1"]
    坏 = []
    for 相对 in 通用打包判据们:
        assert (ROOT / 相对).is_file(), f"判据文件不见了：{相对}"
        坏 += [f"{相对} {x}" for x in _命中(_读(相对), 禁)]
    assert not 坏, "通用打包判据里出现了语言发行脚本引用：\n" + "\n".join(坏[:20])


# ---------------------------------------------------------------------------
# 五、语言安装器判据与「读旧安装」能力仍在
# ---------------------------------------------------------------------------

def test_语言安装器判据与读旧安装能力仍登记():
    """M110/M200/M283/M288/M289/M290 的判据文件与关键标记必须在；
    `unins000.exe` / 老参数 / 演练钩子一个都不能少。"""
    for 相对 in [
        "tests/test_m110_selfupdate.py",
        "tests/test_m200_installer_upgrade.py",
        "tests/test_m283_upgrade_installer.py",
        "tests/test_m288_wizard.py",
        "tests/test_m289_installer2.py",
        "tests/test_m290_inno_removed.py",
    ]:
        p = ROOT / 相对
        assert p.is_file(), f"语言安装器判据不见了：{相对}"
        assert p.stat().st_size > 1000, f"{相对} 太短，像被清空"

    存根 = _读("rust/src/bin/packstub.rs")
    for 词 in ["unins000.exe", "__installer__.exe", "/VERYSILENT", '"/D="',
               "uninstall.exe", "--档", "--组件", "--修复", "--诊断",
               "JISHI_SETUP_DRILL"]:
        assert 词 in 存根, f"packstub.rs 少了「{词}」（M288/M289/M290 的旧安装/向导能力）"

    内核 = _读("rust/src/installer.rs")
    assert "JISHI_SETUP_DRILL" in 内核 or "JISHI_SETUP_DRILL" in 存根
    # 老第三方安装器的识别是「读旧安装」，不是「用旧安装器」：
    # `test_m290` 自己会扫活代码里不得出现编译器/模板痕迹；这里只钉行为面。
    assert "从旧安装" in 存根 or "没有清单的旧安装" in 存根
