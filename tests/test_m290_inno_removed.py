# -*- coding: utf-8 -*-
"""M290 · Inno 清除：安装器只剩「自研」这一条，读老安装的能力一个都不能少。

## 为什么这一站必须做

0.3.x 有过**两套**安装器：自研的（`jishi-pack-stub` + 自带向导）与第三方的
（Inno Setup 编 `.iss`）。两套只差「谁来编」，但**装到哪、卸载删什么、升级怎么判
全是各自实现的** —— 迟早漂，而且**只有一套被测过**（M272 起正式发版就走自研）。

M290 把第三方那套连根拔掉：模板、消息文件、编译器探测、`--安装器 inno`、
`--保留iss`、整份 504 行的判据。

## 🔴 但「拆旧安装器」≠「拆旧安装」

`0.3.8` 及更早的用户装的就是第三方向导版：卸载器叫 `unins000.exe`、载荷里是
`__installer__.exe`、升级命令甩过来的是 `/VERYSILENT`。**这些要认**，否则那批
用户既升不上来也卸不掉（M283 的现场就是这么炸的）。所以这一站的判据有两半：

| 半 | 钉什么 |
|---|---|
| **拆干净** | 模板/消息文件/旧判据不在；代码里没有 `ISCC`/`.iss`/`.isl`；`--安装器 inno` **明确报错**；`--保留iss` 不再是参数 |
| **留得住** | `unins000.exe` / `__installer__.exe` 的识别还在；`test_m283` 仍钉着「从 Inno 版升级」 |

## 为什么允许文档里出现「Inno」

历史不能改写：CHANGELOG / 路线图 / 版本历史里那些记录必须留着（否则「为什么
没有第三方安装器了」就查不到）。所以判据只盯**活代码与用户文档里的指令**。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

#: 历史文档：这些文件**允许**留着「当年怎么用第三方安装器」的记录。
历史文档 = {
    "CHANGELOG.md",
    "PROGRESS.md",
    "docs/设计决策.md",
    "docs/路线图.md",
    "docs/路线图-0.3.x.md",
    "docs/路径图-0.4.x.md",
    "docs/内部运维.md",
}
#: 整个目录都是历史
历史目录 = ("docs/版本历史/",)

#: 活代码要扫的目录（不含 `target/` 这类产物）
代码目录 = ["rust/src", "oracle", "tools", "tests", ".github/workflows", "frontend", "cvm"]
代码后缀 = {".rs", ".py", ".js", ".mjs", ".yml", ".yaml", ".sh", ".ps1", ".toml", ".json"}

#: 🔴 这几个字**一次都不许出现**在活代码里（大小写不敏感）：
#:   · `ISCC` / `innosetup` —— 编译器与安装包名（有它 = 又在调第三方编译器）
#:   · `installer_user` —— 模板文件名
#:   · `.iss` / `.isl` —— 模板与消息文件的扩展名
硬标记 = re.compile(r"iscc|innosetup|installer_user|\.iss\b|\.isl\b", re.IGNORECASE)

#: `--安装器 inno` 在代码里只允许出现在**报错**这一侧
#: （「应当退出码 2」也算 —— 那是判据在断言它被拒绝）
拒绝上下文 = ("不再支持", "报错", "0.4", "M290", "退出码 2")


#: 🔴 **这条判据自己**要跳过：它必须写出「不许出现什么」，否则没法检查。
#: （自称例外是判据常见的坑 —— 只给这一个文件开，别的都不开。）
_自身 = "tests/test_m290_inno_removed.py"


def _源码文件():
    for 目录 in 代码目录:
        根 = ROOT / 目录
        if not 根.is_dir():
            continue
        for p in 根.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in 代码后缀:
                continue
            # 产物与缓存一律不看（它们不是「我们写的代码」）
            if any(x in p.parts for x in ("target", "__pycache__", "node_modules", "build")):
                continue
            if _相对(p) == _自身:
                continue
            yield p


def _相对(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


# ---------------------------------------------------------------------------
# 一、拆干净
# ---------------------------------------------------------------------------

def test_模板与消息文件都不在了():
    """第三方安装器的模板（260 行）与简体中文消息文件（417 行）**必须不在**。"""
    assert not (ROOT / "tools" / "installer_user.iss").exists(), \
        "模板还在 —— 它被 `include_str!` 编进二进制，留着就会被谁再拿来用"
    assert not (ROOT / "tools" / "inno").exists(), "`tools/inno/` 还在"
    assert not (ROOT / "tools" / "installer.iss").exists(), "老的整份脚本还在"
    # 整个仓库不该再有任何 `.iss` / `.isl`
    残留 = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
            if p.suffix.lower() in (".iss", ".isl")
            and not any(x in p.parts for x in ("target", "build", "node_modules"))]
    assert not 残留, f"仓库里还有安装脚本模板：{残留}"


def test_旧判据文件已删():
    """`test_m198_installer.py`（504 行，整份是第三方安装器）—— 删。

    留着它的后果不是「多跑几条」，而是**它测的东西已经不存在**：
    模板没了、`--保留iss` 没了，它会以「文件找不到」红掉，然后有人
    「顺手把它 skip 掉」—— 一条永远绿的判据比没有更糟。
    """
    assert not (ROOT / "tests" / "test_m198_installer.py").exists()


def test_活代码里没有编译器与模板的痕迹():
    """`ISCC` / `innosetup` / `installer_user` / `.iss` / `.isl` —— 一次都不许出现。

    📌 注释里说「第三方编译器」可以，但不能写出**怎么调它**：那样下次有人
    「照注释加回来」就顺理成章了。
    """
    坏 = []
    for p in _源码文件():
        for 号, 行 in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if 硬标记.search(行):
                坏.append(f"{_相对(p)}:{号}: {行.strip()[:120]}")
    assert not 坏, "活代码里还有第三方安装器的痕迹：\n" + "\n".join(坏[:15])


def test_inno_开关只出现在报错那一侧():
    """`--安装器 inno` 允许出现 —— 但它必须是**拒绝**，不是「另一条路」。"""
    坏 = []
    for p in _源码文件():
        for 号, 行 in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "安装器 inno" not in 行 and "installer inno" not in 行.lower():
                continue
            if not any(k in 行 for k in 拒绝上下文):
                坏.append(f"{_相对(p)}:{号}: {行.strip()[:120]}")
    assert not 坏, "`--安装器 inno` 出现在了非报错的语境里：\n" + "\n".join(坏[:10])


def test_保留iss_彻底消失():
    """`--保留iss` 只在历史文档里留着（记录当年有这么个开关）。"""
    坏 = []
    for p in _源码文件():
        if p.suffix.lower() in (".json",):
            continue
        for 号, 行 in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "保留iss" in 行 or "keep-iss" in 行:
                坏.append(f"{_相对(p)}:{号}: {行.strip()[:120]}")
    assert not 坏, "`--保留iss` 还在：\n" + "\n".join(坏[:10])


def test_用户文档不再教人用第三方安装器():
    """README / 打包指南 / 冒烟清单 / 跳过说明 / AGENTS —— 这些是**用户会照着做**的。

    判据：不许出现安装指令（`choco install innosetup` / `winget install …Inno`），
    也不许把 `--安装器 inno` 写成可用开关。历史记录（CHANGELOG 等）不算。
    """
    文档 = ["README.md", "AGENTS.md", "docs/打包指南.md", "docs/冒烟清单.md",
            "docs/测试跳过说明.md"]
    指令 = re.compile(r"choco install innosetup|winget install .*inno|--保留iss", re.I)
    #: 说「删掉了 / 不用了」的句子是**解释**，不是指令
    解释语境 = ("删", "不再", "以前", "已经在 0.4", "拆")
    坏 = []
    for 名 in 文档:
        p = ROOT / 名
        assert p.is_file(), f"文档没了：{名}"
        for 号, 行 in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if 指令.search(行) and not any(k in 行 for k in 解释语境):
                坏.append(f"{名}:{号}: {行.strip()[:120]}")
            if 名 == "docs/打包指南.md" and 硬标记.search(行):
                # 打包指南要一个字都不提模板/编译器（它是「怎么做」的那份）
                坏.append(f"{名}:{号}: {行.strip()[:120]}")
    assert not 坏, "用户文档里还有第三方安装器的指令：\n" + "\n".join(坏[:10])


def test_CI里没有装第三方安装器():
    """CI 上不该再出现 `choco install innosetup` 之类（M272 就删过，别漏回来）。"""
    工作流 = sorted((ROOT / ".github" / "workflows").glob("*.yml")) + \
        sorted((ROOT / ".github" / "workflows").glob("*.yaml"))
    assert 工作流, "找不到 workflow（路径变了吗）"
    坏 = []
    for p in 工作流:
        for 号, 行 in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if 硬标记.search(行) or re.search(r"choco install", 行, re.I):
                坏.append(f"{p.name}:{号}: {行.strip()[:100]}")
    assert not 坏, "CI 里还在装第三方安装器：\n" + "\n".join(坏[:10])


# ---------------------------------------------------------------------------
# 二、行为：拒绝得清楚，默认那条路照常
# ---------------------------------------------------------------------------

def _小工程(tmp: Path) -> Path:
    源 = tmp / "源"
    源.mkdir(parents=True, exist_ok=True)
    (源 / "程序.jsh").write_text('打印("m290")\n', encoding="utf-8", newline="\n")
    return 源


def _跑(命令, 超时=300):
    r = subprocess.run([str(x) for x in 命令], capture_output=True, timeout=超时, input=b"")
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
def test_安装器_inno_明确报错且不出产物(tmp_path):
    """🔴 **绝不静默换成自研产物**。

    静默换的代价是「作者以为拿到的是向导版、装出来却是另一套」——M198 为它写过
    一整段说明，查起来要一整天。所以：退出码 2、说清「0.4 起不再支持」、
    给出替代（去掉开关）、**输出目录里一个文件都没有**。
    """
    源 = _小工程(tmp_path)
    出 = tmp_path / "出"
    码, 文 = _跑([rust_exe_path(), "打包", 源, "--出", 出, "--名字", "m290x",
                 "--版本", "1.0.0", "--入口", "程序.jsh", "--目标", "安装包",
                 "--安装器", "inno"])
    assert 码 == 2, f"`--安装器 inno` 应当退出码 2：{文[-400:]}"
    assert "不再支持" in 文, f"没说清为什么不行：{文[-400:]}"
    产物 = list(出.glob("*setup*")) if 出.is_dir() else []
    assert not 产物, "报错了却还是出了安装包 —— 那就是静默换产物"


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 Rust 宿主")
def test_保留iss_已经不是参数(tmp_path):
    源 = _小工程(tmp_path)
    码, 文 = _跑([rust_exe_path(), "打包", 源, "--出", tmp_path / "出",
                 "--名字", "m290y", "--版本", "1.0.0", "--入口", "程序.jsh",
                 "--目标", "安装包", "--保留iss"])
    assert 码 == 2, 文[-300:]
    assert "不认识这个参数" in 文 and "保留iss" in 文, 文[-300:]


@pytest.mark.skipif(not rust_exe_path().is_file(), reason="没有 Rust 宿主")
def test_默认这条路照常出安装包_载荷是我们的(tmp_path):
    """`--安装器 自研`（= 默认）照常出安装包，载荷是**我们的 zip**（不是别人的 exe）。"""
    源 = _小工程(tmp_path)
    出 = tmp_path / "出"
    码, 文 = _跑([rust_exe_path(), "打包", 源, "--出", 出, "--名字", "m290z",
                 "--版本", "1.0.0", "--入口", "程序.jsh", "--目标", "安装包",
                 "--安装器", "自研", "--安静"])
    assert 码 == 0, 文[-400:]
    包 = 出 / "m290z-1.0.0-windows-x64-setup.exe"
    assert 包.is_file(), f"没出安装包：{list(出.iterdir())}"
    # POSIX 上 `fs::write` 写出来的文件没有可执行位 ⇒ 直接跑会 PermissionError
    # （M198 / M288 在别处踩过同一条）。这里要**真跑它**问「装的是什么」。
    if os.name != "nt":
        os.chmod(包, 0o755)

    # 尾部索引：`[存根][载荷][偏移 u64][长度 u64]["JISHIPK1"]`
    尾 = 包.read_bytes()[-8:]
    assert 尾 == b"JISHIPK1", f"尾部魔数不对：{尾!r}"

    # 壳自己会说清「装的是什么」—— 而且**不是**别人的安装器
    码, 文 = _跑([包, "--查看", "--语言", "zh"])
    assert 码 == 0, 文[-400:]
    assert "子安装器" not in 文 and "Inno Setup 向导安装器" not in 文, 文[-400:]
    assert "程序.jsh" in 文, f"清单里没看到我们的文件：{文[:400]}"


def test_Python侧也拒绝_inno(tmp_path):
    """两个宿主同一条口径（否则判据基准会替「已经拆掉的路」说话）。"""
    from oracle.jishi.packcmd import 打包命令

    源 = _小工程(tmp_path)
    码 = 打包命令([str(源), "--出", str(tmp_path / "出py"), "--名字", "m290p",
                 "--版本", "1.0.0", "--入口", "程序.jsh", "--目标", "安装包",
                 "--安装器", "inno"])
    assert 码 == 2
    assert not (tmp_path / "出py").is_dir() or not list((tmp_path / "出py").glob("*setup*"))


# ---------------------------------------------------------------------------
# 三、留得住：读旧安装的能力
# ---------------------------------------------------------------------------

def test_老安装形态的识别还在():
    """`unins000.exe`（老卸载器）与 `__installer__.exe`（老载荷条目）必须认。

    🔴 它们是「**读**旧安装」，不是「**用**旧安装器」。删掉它们的后果是
    0.3.8 及更早的用户既升不上来（升级命令甩 `/VERYSILENT` 会「不认识」）
    也卸不掉（目录里只有 `unins000.exe`，我们没写 `uninstall.exe`）。
    """
    源 = (ROOT / "rust" / "src" / "bin" / "packstub.rs").read_text(encoding="utf-8")
    assert "unins000.exe" in 源, "老卸载器的名字没了 —— 老用户卸不掉"
    assert "__installer__.exe" in 源, "老载荷条目名没了 —— 老包装不了"
    # 老参数（`/VERYSILENT` `/D=`）也得能翻译
    assert "/VERYSILENT" in 源 and '"/D="' in 源, "老参数不认了 —— 升级命令会直接失败"


def test_从Inno版升级的判据还钉着():
    """M283 的现场（0.3.8 → 0.3.10 第一次升级就炸）由 `test_m283` 钉着，不许删。"""
    p = ROOT / "tests" / "test_m283_upgrade_installer.py"
    assert p.is_file(), "test_m283 被删了 —— 「从 Inno 版升级」就没人管了"
    文 = p.read_text(encoding="utf-8")
    assert "unins000.exe" in 文, "判据不再造「Inno 装的旧版本」形态了"
    assert "从Inno版升级" in 文 or "从 Inno 版升级" in 文
