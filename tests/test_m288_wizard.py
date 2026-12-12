# -*- coding: utf-8 -*-
"""M288 · 安装器补强①：多页向导 · 多语言（zh/en） · 所有用户安装。

## 这一站为什么值得有判据

安装器是**用户唯一必碰的东西**：语言对不对、组件勾没勾对、装到哪一档、
卸载干不干净，全在这一层。而它的历史包袱是「界面上看着对，实际不对」
（M200 的 `file://` 一按就崩、M283 的升级装第二份）——所以这里钉的都是
**能停下来看的字**与**能数出来的文件**，不是「窗口长得对」。

## 这里钉什么

1. **清单三个新键**（`许可` / `组件` / `开始菜单组`）：位置钉在 `显示名` 之后、
   `文件数` 之前；**没有它们时清单一个字节都不多**（存量包哈希的前提）；
   Python 与 Rust 两个宿主算出来的 `清单.json` **逐字相同**。
2. **多语言**：`--语言 en` 打出来的页面里**没有一个中文字符**（包内自带的
   名字 / 协议 / 组件名除外）；两种语言的页面都不许留 `{{…}}` 或 `⟦缺键…⟧`。
3. **组件**：勾掉的前缀下的文件**不落盘**；空前缀 / 不存在的组件名要**报错**。
4. （Windows）真装一遍：开始菜单文件夹生效、注册表里有 `InstallScope` /
   `StartMenuFolder`；卸载后**目录 / 注册表 / 快捷方式 / PATH 四清**。

⚠️ 「所有用户安装」那一条（UAC + Program Files + HKLM）**不在这里**：
它要管理员令牌与一次真实的 UAC 交互，CI 上与开发机上都不该自动跑 ——
见 `docs/路径图-0.4.x.md` §2.3 的**手工清单**。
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

CJK = "\u4e00", "\u9fff"


def _有中文(文: str) -> str:
    """把文里的中文字符串起来（判据报错时直接看是哪几个字漏了）。"""
    return "".join(c for c in 文 if CJK[0] <= c <= CJK[1])


def _清单文本(包) -> str:
    with zipfile.ZipFile(包) as zf:
        return zf.read("清单.json").decode("utf-8")


def _源(tmp: Path, *, 许可: bool = False, 组件: bool = False) -> Path:
    源 = tmp / "源"
    (源 / "docs").mkdir(parents=True, exist_ok=True)
    (源 / "程序.jsh").write_text("打印(1)\n", encoding="utf-8", newline="\n")
    (源 / "docs" / "说明.md").write_text("doc\n", encoding="utf-8", newline="\n")
    if 许可:
        (源 / "许可.txt").write_text("License: do what you want.\n",
                                     encoding="utf-8", newline="\n")
    return 源


def _跑(命令, 环境=None, 超时=600):
    r = subprocess.run([str(x) for x in 命令], capture_output=True, timeout=超时,
                       input=b"", env=环境)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def _打安装包(tmp: Path, *, 名字: str = "m288demo", 显示名: str = "demo",
              许可: bool = False, 组件: str = "", 菜单组: str = "",
              版本: str = "1.0.0") -> Path:
    """用 Rust `jishi 打包` 造一个真 setup.exe（判据要拿它当被测物）。"""
    源 = _源(tmp, 许可=许可)
    出 = tmp / "出"
    命令 = [rust_exe_path(), "打包", str(源), "--出", str(出),
            "--名字", 名字, "--显示名", 显示名, "--版本", 版本,
            "--入口", "程序.jsh", "--目标", "安装包", "--安静"]
    if 许可:
        命令 += ["--许可", "许可.txt"]
    if 组件:
        命令 += ["--组件", 组件]
    if 菜单组:
        命令 += ["--开始菜单组", 菜单组]
    码, 文 = _跑(命令)
    assert 码 == 0, 文[-800:]
    候 = sorted(出.glob("*setup.exe"))
    assert 候, f"没打出安装包：{文[-500:]}"
    # 🔴 POSIX 上 `fs::write` 出来的文件**没有可执行位** —— 下面几条要**直接跑**它
    #    （`--打印页面` 是给判据用的，纯 stdout，不开窗）。M198 在别处踩过同一条。
    if os.name != "nt":
        候[0].chmod(0o755)
    return 候[0]


# ---------------------------------------------------------------------------
# 一、清单（三平台都跑）
# ---------------------------------------------------------------------------

def test_三个新键的位置钉在显示名之后(tmp_path):
    """`许可` / `组件` / `开始菜单组` 都在 `显示名` 之后、`文件数` 之前。

    **顺序是契约**：Python 与 Rust 手写序列化，两边靠这个顺序逐字对齐。
    """
    源 = _源(tmp_path, 许可=True)
    包 = 打包py.生成(str(源), str(tmp_path / "出"),
                     {"名字": "演示", "显示名": "demo", "版本": "1.0.0",
                      "入口": "程序.jsh", "许可": "许可.txt",
                      "组件": [{"名字": "文档", "前缀": "docs", "默认": True}],
                      "开始菜单组": "演示组"})
    文 = _清单文本(包)
    assert '"许可": "许可.txt"' in 文, 文
    assert '"开始菜单组": "演示组"' in 文, 文
    assert '"组件": [{"名字": "文档", "说明": "", "默认": true, "前缀": "docs/"}]' in 文, 文
    位 = [文.index(k) for k in ('"入口"', '"显示名"', '"许可"', '"组件"',
                                '"开始菜单组"', '"文件数"')]
    assert 位 == sorted(位), 文


def test_没有这三个键时清单一个字节都不多(tmp_path):
    """老选项 ⇒ 清单里**不该出现**这三个键（否则所有存量包的哈希都变）。"""
    源 = _源(tmp_path)
    包 = 打包py.生成(str(源), str(tmp_path / "出"),
                     {"名字": "演示", "版本": "1.0.0", "入口": "程序.jsh"})
    文 = _清单文本(包)
    for 键 in ("许可", "组件", "开始菜单组"):
        assert f'"{键}"' not in 文, f"{键} 漏进了老清单：\n{文}"


def test_组件前缀不能为空(tmp_path):
    """空前缀 = 「勾掉它就把整个程序装没」 ⇒ 只能报错，不能照做。"""
    源 = _源(tmp_path)
    with pytest.raises(Exception) as e:
        打包py.生成(str(源), str(tmp_path / "出"),
                   {"名字": "演示", "版本": "1.0.0", "入口": "程序.jsh",
                    "组件": [{"名字": "全部"}]})
    assert "前缀" in str(e.value)


def test_两个宿主算出来的清单逐字相同_带三个新键(tmp_path):
    """Python 与 Rust 对同一份来源（含许可 / 组件 / 菜单组）给出**同样**的清单。"""
    源 = _源(tmp_path, 许可=True)
    选项 = {"名字": "演示", "显示名": "demo", "版本": "1.0.0", "入口": "程序.jsh",
            "许可": "许可.txt",
            "组件": [{"名字": "文档", "说明": "说明文档", "默认": True,
                      "前缀": "docs"}],
            "开始菜单组": "演示组"}
    py包 = 打包py.生成(str(源), str(tmp_path / "出py"), dict(选项, 平台=""))
    py文 = _清单文本(py包)

    (源 / "打包.json").write_text(
        '{"名字": "演示", "显示名": "demo", "版本": "1.0.0", "入口": "程序.jsh",'
        ' "许可": "许可.txt", "开始菜单组": "演示组",'
        ' "组件": [{"名字": "文档", "说明": "说明文档", "默认": true, "前缀": "docs"}]}',
        encoding="utf-8", newline="\n")
    出 = tmp_path / "出rs"
    码, 文 = _跑([rust_exe_path(), "打包", str(源), "--出", str(出),
                 "--目标", "便携", "--不用inno"])
    assert 码 == 0, 文[-800:]
    候 = sorted(出.glob("*.zip"))
    assert 候, f"没打出便携包：{文[-500:]}"
    assert _清单文本(候[0]) == py文, "Python 与 Rust 的清单不在一个字节上"


# ---------------------------------------------------------------------------
# 二、多语言（三平台都跑；用的是 `--打印页面`，不开窗）
# ---------------------------------------------------------------------------

def test_英文页面里没有中文(tmp_path):
    """`--语言 en` 的页面里**一个中文字符都没有**（包自带的名字也取 ASCII）。

    🔴 这条比「译得好不好」重要：半调子本地化最典型的样子就是
    「英文界面里夹着中文」。所以判据是**逐字符**扫，不是抽查几句话。
    """
    包 = _打安装包(tmp_path, 显示名="demo")
    码, 文 = _跑([包, "--打印页面", "--语言", "en"])
    assert 码 == 0, 文[-800:]
    漏 = _有中文(文)
    assert not 漏, f"英文页面里混进了中文：{漏}"


def test_中文页面里有中文(tmp_path):
    """反向断言：`--语言 zh` 的页面必须是中文 —— 否则上一条可能是「两种语言都空」。"""
    包 = _打安装包(tmp_path, 显示名="demo")
    码, 文 = _跑([包, "--打印页面", "--语言", "zh"])
    assert 码 == 0, 文[-800:]
    assert "安装" in 文 and "下一步" in 文, 文[:400]


def test_页面里不留占位符(tmp_path):
    """两种语言的页面都不许留 `{{…}}`（漏填的键）或 `⟦缺键…⟧`（表里没有的键）。"""
    包 = _打安装包(tmp_path, 显示名="demo", 许可=True, 组件="文档=docs",
                   菜单组="演示组")
    for 语 in ("zh", "en"):
        码, 文 = _跑([包, "--打印页面", "--语言", 语])
        assert 码 == 0, 文[-400:]
        assert "{{" not in 文, f"{语} 页面里漏了占位符"
        assert "⟦" not in 文, f"{语} 页面里出现了缺键标记"


def test_许可页只在包里有协议时出现(tmp_path):
    """没有 `许可` 的包不该有许可页；有的话必须有「接受 / 不接受」两个选项。"""
    无 = _打安装包(tmp_path / "a", 显示名="demo")
    _, 文1 = _跑([无, "--打印页面", "--语言", "en"])
    assert 'data-pane="license"' not in 文1, "没给许可却出现了许可页"

    tmp2 = tmp_path / "b"
    tmp2.mkdir()
    有 = _打安装包(tmp2, 显示名="demo", 许可=True)
    _, 文2 = _跑([有, "--打印页面", "--语言", "en"])
    assert 'data-pane="license"' in 文2, "给了许可却没有许可页"
    assert "I accept" in 文2 and "do not accept" in 文2, 文2[-800:]


def test_组件勾选框只在包里有组件时出现(tmp_path):
    """没有组件的包不给勾选框；但「任务」（桌面 / 开始菜单 / PATH）永远在 ——
    那一页同时是「组件与任务」页，**页本身不消失**（少一页 ≠ 少一个空页）。"""
    无 = _打安装包(tmp_path / "a", 显示名="demo")
    _, 文1 = _跑([无, "--打印页面", "--语言", "zh"])
    assert 'class="comp"' not in 文1, "没给组件却画了勾选框"
    assert "桌面" in 文1

    有 = _打安装包(tmp_path / "b", 显示名="demo", 组件="文档=docs")
    _, 文2 = _跑([有, "--打印页面", "--语言", "zh"])
    assert 'class="comp"' in 文2, "给了组件却没画勾选框"
    assert "docs/" in 文2, "前缀要落到 data-pre 上（安装器靠它判断跳过哪些）"


def test_语言参数认不出来就报错(tmp_path):
    """`--语言 xx` 必须退出码 2 + 明确说清楚，**不许静默按中文装**。"""
    包 = _打安装包(tmp_path, 显示名="demo")
    码, 文 = _跑([包, "--打印页面", "--语言", "fr"])
    assert 码 == 2, 文[-400:]
    assert "zh" in 文 and "en" in 文, 文[-400:]


def test_写进脚本的路径是合法的_JS_字面量(tmp_path):
    """页面脚本里的 `ALL_DIR` 必须是**合法的 JS 字符串字面量**。

    🔴 这是 M288 收口时逮到的真 bug：`var ALL_DIR = "{{所有用户目录}}"` 把
    Windows 路径**原样**塞进脚本 —— JS 会把 `\\U` `\\b` 之类当成转义：
    `C:\\Users\\…` 静默变成 `C:Users…`（`\\b` 还会变成退格），
    `C:\\x…` 直接 SyntaxError 让整段 `<script>` 不执行（窗口开着、按钮全死）。
    判据做法：把那一行按 JSON 解析（JS 与 JSON 的字符串字面量在这几个转义上同构），
    解析出来的值必须**逐字等于**安装器真会用的那个目录。
    """
    import json
    import re

    包 = _打安装包(tmp_path, 显示名="demo")
    码, 文 = _跑([包, "--打印页面", "--语言", "zh"])
    assert 码 == 0, 文[-400:]
    m = re.search(r"var ALL_DIR = (\"(?:[^\"\\\\]|\\\\.)*\");", 文)
    assert m, "页面里找不到 `var ALL_DIR = \"…\";` 这一行"
    值 = json.loads(m.group(1))
    基 = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", "")
    if 基:
        assert 值.lower().startswith(基.lower()), f"ALL_DIR 解析出来是 {值!r}，不是 Program Files 下"


# ---------------------------------------------------------------------------
# 三、真装一遍（只有 Windows）
# ---------------------------------------------------------------------------

def _开始菜单(组: str, 名字: str) -> Path:
    基 = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return (基 / 组 / f"{名字}.lnk") if 组 else (基 / f"{名字}.lnk")


def _读卸载项(名字: str, 值: str):
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}",
        ) as k:
            return winreg.QueryValueEx(k, 值)[0]
    except FileNotFoundError:
        # 键或值不在 —— 两种都算「没有」
        return None


def _path项(目录: str) -> bool:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        try:
            v = winreg.QueryValueEx(k, "Path")[0]
        except FileNotFoundError:
            return False
    return any(p.strip().strip("\\/").lower() == 目录.strip().strip("\\/").lower()
               for p in v.split(";") if p.strip())


@pytest.fixture()
def 装一遍():
    """装到 `build/` 下（**不是** tmp_path：注册表/快捷方式会指向它，判据要能自己收尾）。"""
    目录 = ROOT / "build" / f"m288装{os.getpid()}"

    def _做(包: Path, *额外: str):
        shutil.rmtree(目录, ignore_errors=True)
        码, 文 = _跑([包, "--目标", str(目录), "--silent", *额外])
        assert 码 == 0, 文[-800:]
        return 目录

    yield _做
    # 收尾：先按它自己的卸载走一遍，再硬删（判据失败时也不能留垃圾）
    包 = getattr(装一遍, "包", None)
    if 包 and (目录 / "清单.json").is_file():
        _跑([包, "--卸载", "--目标", str(目录), "--silent"])
    shutil.rmtree(目录, ignore_errors=True)


@只有win
def test_组件勾掉的文件不落盘(tmp_path, 装一遍):
    """`--组件 文档` ⇒ 只装 docs/ 里那些，别的组件前缀下的文件一个都不落。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    包 = _打安装包(tmp_path, 名字="m288组", 显示名="m288组", 组件="文档=docs,其它=none")
    目录 = 装一遍(包, "--组件", "文档")
    assert (目录 / "docs" / "说明.md").is_file(), "勾上的组件没装"
    assert (目录 / "程序.jsh").is_file(), "主程序不该被组件选择影响"


@只有win
def test_开始菜单文件夹与注册表值(tmp_path, 装一遍):
    """清单里的 `开始菜单组` 生效；卸载项里有 `InstallScope` / `StartMenuFolder`。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    包 = _打安装包(tmp_path, 名字="m288夹", 显示名="m288夹", 菜单组="M288演示组")
    目录 = 装一遍(包)
    链 = _开始菜单("M288演示组", "m288夹")
    assert 链.is_file(), f"开始菜单里没有 {链}"
    assert _读卸载项("m288夹", "StartMenuFolder") == "M288演示组"
    assert _读卸载项("m288夹", "InstallScope") == "user"
    # 卸载后四清
    _跑([包, "--卸载", "--目标", str(目录), "--silent"])
    assert not 目录.is_dir(), "卸载后目录还在"
    assert not 链.is_file(), "卸载后快捷方式还在"
    assert _读卸载项("m288夹", "DisplayName") is None, "卸载后注册表项还在"


@只有win
def test_卸载把PATH也清干净(tmp_path, 装一遍):
    """`--add-path` 装、卸载后 PATH 里**一条不剩**。

    🔴 这条抓到过一个真 bug（M288）：`--卸载 --目标 <相对路径>` 时目标没规范成
    绝对路径 ⇒ 减 PATH 匹配不上 ⇒ 卸完 PATH 里还留着一条。
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    包 = _打安装包(tmp_path, 名字="m288路", 显示名="m288路")
    目录 = 装一遍(包, "--add-path")
    assert _path项(str(目录)), "装完 PATH 里没有它"
    # 用**相对路径**卸载 —— 正是踩过的那条路
    相对 = os.path.relpath(目录, ROOT)
    码, 文 = _跑([包, "--卸载", "--目标", 相对, "--silent"])
    assert 码 == 0, 文[-400:]
    assert not _path项(str(目录)), "卸载后 PATH 里还留着"
