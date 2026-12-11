# -*- coding: utf-8 -*-
"""M286 · 显示名 = 基石（`名字` 仍是 `jishi`，两个字段分工）。

## 为什么不能只把 `名字` 改成「基石」

`名字` 在发版链路里有**三个身份**：

1. 安装目录（`%LOCALAPPDATA%\\Programs\\<名字>`）—— 改了 ⇒ 老用户升级时
   在新目录**装第二份**（M283 实测踩过）；
2. 产物的基名（`jishi-0.3.12-windows-x64-setup.exe`）—— 改了 ⇒ 发布脚本、
   `check_mirrors`、官网链接全找不到；
3. 注册表键名（`...\\Uninstall\\<名字>`）—— 改了 ⇒ 升级时找不到旧卸载项。

所以拆成两个字段：

| 字段 | 值 | 谁读 |
|---|---|---|
| `名字` | `jishi` | 安装目录 / 产物名 / 注册表键 / ProgID |
| `显示名` | `基石` | 开始菜单与桌面的 `.lnk` 文件名、`.lnk` 说明、`DisplayName`、任务栏标题 |

## 这里钉什么

1. **清单里带 `显示名`**，且 Python / Rust 两个宿主算出来的 `清单.json` **逐字相同**；
2. **没有 `显示名` 时清单一个字节都不多** —— 老包 / 老 `打包.json` 不受影响
   （这是「可复现打包」与存量包哈希的前提）；
3. （Windows）真装一遍：`.lnk` 叫「基石…」、`DisplayName` 是显示名、
   **安装目录仍是 `名字`**；
4. （Windows）升级时把旧名字那份 `.lnk` **收掉**，卸载时两份都收干净。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402
from oracle.jishi.stdlib import 打包 as 打包py  # noqa: E402

只有win = pytest.mark.skipif(
    not sys.platform.startswith("win"),
    reason="真装一遍要写注册表卸载项与开始菜单 .lnk，非 Windows 上是空实现")


def _清单文本(包) -> str:
    with zipfile.ZipFile(包) as zf:
        return zf.read("清单.json").decode("utf-8")


def _源(tmp: Path, 名字: str = "程序.jsh") -> Path:
    源 = tmp / "源"
    源.mkdir(parents=True, exist_ok=True)
    (源 / 名字).write_text("打印(1)\n", encoding="utf-8", newline="\n")
    return 源


def _跑(命令, 环境=None, 超时=600):
    r = subprocess.run([str(x) for x in 命令], capture_output=True, timeout=超时,
                       input=b"", env=环境)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 一、清单（三平台都跑）
# ---------------------------------------------------------------------------

def test_清单里有显示名_位置在入口之后(tmp_path):
    """`显示名` 落在 `入口` 与 `文件数` 之间 —— **顺序是契约**（三宿主逐字一致靠它）。"""
    源 = _源(tmp_path)
    包 = 打包py.生成(str(源), str(tmp_path / "出"),
                     {"名字": "jishi", "显示名": "基石", "版本": "1.0.0",
                      "入口": "程序.jsh"})
    文 = _清单文本(包)
    assert '"显示名": "基石"' in 文, 文
    assert 文.index('"名字"') < 文.index('"入口"') < 文.index('"显示名"') \
        < 文.index('"文件数"'), 文


def test_没有显示名时清单一个字节都不多(tmp_path):
    """老选项（没有 `显示名`）⇒ 清单里**不该出现这个键**。

    🔴 这条不是为了好看：清单是「可复现打包」的契约，多一个键会让**所有存量包
    的字节都变**，哈希与判据一起红（M222 加 `关联` 时定下的同一条口径）。
    """
    源 = _源(tmp_path)
    包 = 打包py.生成(str(源), str(tmp_path / "出"),
                     {"名字": "jishi", "版本": "1.0.0", "入口": "程序.jsh"})
    文 = _清单文本(包)
    assert "显示名" not in 文, 文


def test_两个宿主算出来的清单逐字相同(tmp_path):
    """Python `打包.生成` 与 `jishi 打包`（Rust）对同一份来源给出**同样**的清单。"""
    源 = _源(tmp_path)
    py包 = 打包py.生成(str(源), str(tmp_path / "出py"),
                      {"名字": "jishi", "显示名": "基石", "版本": "1.0.0",
                       "入口": "程序.jsh", "平台": ""})
    py文 = _清单文本(py包)

    (源 / "打包.json").write_text(
        '{"名字": "jishi", "显示名": "基石", "版本": "1.0.0", "入口": "程序.jsh"}',
        encoding="utf-8", newline="\n")
    出 = tmp_path / "出rs"
    码, 出文 = _跑([rust_exe_path(), "打包", str(源), "--出", str(出),
                   "--目标", "便携", "--不用inno"])
    assert 码 == 0, 出文[-800:]
    候 = sorted(出.glob("*.zip"))
    assert 候, f"没打出便携包：{出文[-500:]}"
    assert _清单文本(候[0]) == py文, "Python 与 Rust 的清单不在一个字节上"


def test_发行配置里的显示名是基石():
    """发版脚本必须给 `显示名: 基石` —— 否则装上还是 `jishi`（M284 用户报的就是这个）。

    只读源码文本：这条不是「实现测试」，是**防手滑**（有人删了那行，判据立刻红）。
    """
    文 = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    assert '"显示名": "基石"' in 文
    # `名字` 必须还是 jishi：改成中文会让老用户升级时装第二份
    assert '"名字": "jishi"' in 文


# ---------------------------------------------------------------------------
# 二、真装一遍（Windows）
# ---------------------------------------------------------------------------

def _键(名字: str) -> str:
    return f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{名字}"


def _读卸载项(名字: str):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _键(名字)) as k:
            出 = {}
            i = 0
            while True:
                try:
                    名, 值, _类 = winreg.EnumValue(k, i)
                except OSError:
                    break
                出[名] = 值
                i += 1
            return 出
    except FileNotFoundError:
        return None


def _删卸载项(名字: str):
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _键(名字))
    except OSError:
        pass


def _开始菜单(名: str) -> Path:
    return (Path(os.environ["APPDATA"]) / "Microsoft" / "Windows"
            / "Start Menu" / "Programs" / f"{名}.lnk")


def _桌面目录() -> Path:
    """与安装器同一套规则（OneDrive 会把桌面重定向，不能自己猜）。"""
    import winreg

    v = ""
    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer"
                "\\User Shell Folders") as k:
            v = winreg.QueryValueEx(k, "Desktop")[0]
    except OSError:
        return Path.home() / "Desktop"
    return Path(os.path.expandvars(v))


@pytest.fixture
def 演练目录(tmp_path):
    """名字 / 显示名都用**本次进程唯一**的值 —— 绝不能碰用户真的那个「基石.lnk」。"""
    名字 = f"M286自检{os.getpid()}"
    显示名 = f"基石自检{os.getpid()}"
    目录 = ROOT / "build" / "m286_test" / f"{名字}-{tmp_path.name}"
    shutil.rmtree(目录, ignore_errors=True)
    _删卸载项(名字)
    yield 名字, 显示名, 目录
    shutil.rmtree(目录, ignore_errors=True)
    _删卸载项(名字)
    for p in (_开始菜单(显示名), _开始菜单(名字),
              _桌面目录() / f"{显示名}.lnk", _桌面目录() / f"{名字}.lnk"):
        try:
            p.unlink()
        except (FileNotFoundError, PermissionError, IsADirectoryError):
            pass


def _造包(tmp: Path, 名字: str, 显示名: str = "") -> Path:
    """用真的 `jishi 打包` 造安装包（不手搓 zip：那会绕开被测链路）。"""
    源 = _源(tmp)
    配置 = {"名字": 名字, "版本": "1.0.0", "入口": "程序.jsh"}
    if 显示名:
        配置["显示名"] = 显示名
    import json
    (源 / "打包.json").write_text(json.dumps(配置, ensure_ascii=False),
                                  encoding="utf-8", newline="\n")
    出 = tmp / "出"
    码, 文 = _跑([rust_exe_path(), "打包", str(源), "--出", str(出),
                 "--目标", "安装包", "--不用inno"])
    assert 码 == 0, 文[-800:]
    候 = sorted(出.glob("*setup*"))
    assert 候, f"没打出安装包：{文[-500:]}"
    return 候[0]


@只有win
def test_真装一遍_快捷方式与卸载项用显示名_目录用名字(tmp_path, 演练目录):
    名字, 显示名, 目录 = 演练目录
    包 = _造包(tmp_path, 名字, 显示名)

    码, 文 = _跑([包, "--目标", 目录, "--桌面"])
    assert 码 == 0, 文[-800:]

    assert 目录.is_dir(), "没装到指定目录"
    assert (目录 / "清单.json").is_file()

    开始 = _开始菜单(显示名)
    assert 开始.is_file(), f"开始菜单里没有「{显示名}.lnk」（{开始}）"
    assert not _开始菜单(名字).exists(), "旧名字那份 .lnk 不该再出现"
    桌面 = _桌面目录() / f"{显示名}.lnk"
    assert 桌面.is_file(), f"勾了桌面却没建「{显示名}.lnk」（{桌面}）"

    项 = _读卸载项(名字)
    assert 项 is not None, "卸载项没写"
    assert 项["DisplayName"] == 显示名, (
        f"「应用和功能」里显示的是 {项['DisplayName']}，不是 {显示名}")
    # 🔴 安装位置仍按 `名字` —— 这是「不装第二份」的全部依据
    assert str(项["InstallLocation"]).lower() == str(目录).lower()


@只有win
def test_升级时收掉旧名字的快捷方式(tmp_path, 演练目录):
    """0.3.x 建的是 `jishi.lnk`；0.4 起叫「基石.lnk」—— 升级不能两份都留着。"""
    名字, 显示名, 目录 = 演练目录

    老包 = _造包(tmp_path / "老", 名字)          # 没有显示名 ⇒ .lnk 叫 `名字`
    码, 文 = _跑([老包, "--目标", 目录])
    assert 码 == 0, 文[-600:]
    assert _开始菜单(名字).is_file(), "先装的那一版没有建出 .lnk，后面的判断没意义"

    新包 = _造包(tmp_path / "新", 名字, 显示名)
    码, 文 = _跑([新包, "--目标", 目录, "--重装"])
    assert 码 == 0, 文[-800:]

    assert _开始菜单(显示名).is_file(), "升级后没有「基石…」那份 .lnk"
    assert not _开始菜单(名字).exists(), "升级后旧名字那份还留着 —— 开始菜单里会出现两个"


@只有win
def test_卸载把两份快捷方式都收干净(tmp_path, 演练目录):
    名字, 显示名, 目录 = 演练目录
    包 = _造包(tmp_path, 名字, 显示名)
    码, 文 = _跑([包, "--目标", 目录])
    assert 码 == 0, 文[-600:]

    # 造一份「旧名字」的 .lnk（模拟从 0.3.x 升级过来的残留）
    旧 = _开始菜单(名字)
    旧.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_开始菜单(显示名), 旧)

    卸载器 = 目录 / "uninstall.exe"
    assert 卸载器.is_file(), "没写卸载器"
    码, 文 = _跑([卸载器, "--卸载"])
    assert 码 == 0, 文[-600:]

    assert not _开始菜单(显示名).exists()
    assert not _开始菜单(名字).exists(), "旧名字那份 .lnk 卸载后还留着"
    assert _读卸载项(名字) is None, "卸载项没删掉"
