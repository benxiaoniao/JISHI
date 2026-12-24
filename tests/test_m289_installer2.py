# -*- coding: utf-8 -*-
"""M289 · 安装器补强②：修改 / 修复 · 运行中检测 · 磁盘预检 · 日志诊断 · 清单式回滚 · 降级确认。

## 这一站钉的是「出错那半边」

M288 把安装**成功**那条路做全了（多页向导 / 两种语言 / 两档）。但用户真正会
骂人的时刻是**出错的时候**：装到一半失败、程序开着装不上、盘满了、点了「修改」
没反应。这一站的每一条判据都对着一种「会让人以为程序坏了」的情形。

## 六条，各自钉什么

1. **清单式回滚**：`注册表 / PATH / 快捷方式 / 目录` 四处，失败后**倒着撤干净**。
   🔴 用 `JISHI_SETUP_DRILL=1` 把失败点钉在「所有副作用都做完之后」——
   真装砸往往砸在解包阶段（那时注册表还没写），等于什么都没测到。
2. **运行中检测**：目标目录里有程序在跑就**拒绝**并说清是哪几个；`--强制` 才照装。
   不拒绝的后果是「装完了但 exe 还是旧的」，用户只会看到版本号没变。
3. **磁盘预检**：盘不够就报「需要多少 / 还剩多少」，**一个文件都不写**。
   （判据没法真把盘塞满，用 `JISHI_SETUP_FAKE_FREE` 把可用空间压小。）
4. **诊断**：`--诊断` 一页说清现状（版本 / 档 / 注册表 / PATH / 在跑的进程 /
   磁盘 / 最近日志）；`--导出诊断` 写进文件并打印路径。
5. **修改 / 修复**：修改只能由**原安装包**做（卸载器没有载荷），原包不在就照实说；
   修复用当前包的载荷把**缺失 / 被改坏**的文件补回来。
6. **降级确认**：往低版本装时向导多一页，默认停在「不装」；页面里那行
   「2.0.0 → 1.0.0」是从注册表读出来的真实情况。

⚠️ 与 M288 同一条口径：真开窗口的那条（点「仍然安装」）不在这里，要桌面与
WebView2；这里验的是**页面里有没有那一页**（`--打印页面`）与静默那条路。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

只有win = pytest.mark.skipif(
    not sys.platform.startswith("win"),
    reason="真装一遍要写注册表卸载项 / PATH / 开始菜单 .lnk，非 Windows 上是空实现")

#: 判据里用到的名字**一律 ASCII**：注册表键名、快捷方式名都拿它，
#: 中文名在不同代码页下会引出与本事无关的噪音（M288 的教训）。
基名 = f"m289{os.getpid()}"


def _跑(命令, 环境=None, 超时=300):
    r = subprocess.run([str(x) for x in 命令], capture_output=True, timeout=超时,
                       input=b"", env=环境)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def _造包(tmp: Path, 版本: str, 名字: str, 文件们: dict | None = None) -> Path:
    """用**真的** `jishi 打包` 造安装包（不手搓 zip：那会绕开被测链路）。"""
    源 = tmp / f"源{版本}"
    源.mkdir(parents=True, exist_ok=True)
    for 名, 内容 in (文件们 or {"程序.jsh": "打印(1)\n"}).items():
        (源 / 名).write_text(内容, encoding="utf-8", newline="\n")
    出 = tmp / f"出{版本}"
    码, 文 = _跑([rust_exe_path(), "打包", 源, "--出", 出, "--名字", 名字,
                 "--显示名", 名字, "--版本", 版本, "--入口", "程序.jsh",
                 "--目标", "安装包", "--安静"])
    assert 码 == 0, 文[-600:]
    候 = sorted(出.glob("*setup*"))
    assert 候, f"没打出安装包：{文[-400:]}"
    包 = 候[0]
    if os.name != "nt":
        os.chmod(包, 0o755)
    return 包


def _装(包: Path, 目录: Path, *额外, 环境=None):
    """装一次（默认带系统集成 —— 这几条要验的正是注册表 / PATH / 快捷方式）。"""
    return _跑([包, "--语言", "zh", "--目标", 目录, "--静默", *额外], 环境=环境)


def _卸(目录: Path, *额外):
    return _跑([目录 / "uninstall.exe", "--语言", "zh", "--卸载", "--目标", 目录,
                "--静默", *额外])


def _键名(名字: str) -> str:
    return rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}"


def _读值(名字: str, 值: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _键名(名字)) as k:
            return winreg.QueryValueEx(k, 值)[0]
    except FileNotFoundError:
        return None


def _键在(名字: str) -> bool:
    import winreg
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, _键名(名字)).Close()
        return True
    except FileNotFoundError:
        return False


def _path项() -> list[str]:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            v = winreg.QueryValueEx(k, "Path")[0]
    except FileNotFoundError:
        return []
    return [p for p in v.split(";") if p.strip()]


def _桌面(名字: str) -> Path:
    return Path(os.environ["USERPROFILE"]) / "Desktop" / f"{名字}.lnk"


def _清单(目录: Path) -> dict:
    return json.loads((目录 / "清单.json").read_text(encoding="utf-8"))


@pytest.fixture()
def 装处(tmp_path):
    """装到 `build/` 下（**不是** tmp_path：注册表会指向它，判据要能自己收尾）。"""
    目录 = ROOT / "build" / f"m289装{os.getpid()}"

    def _给(名字: str) -> Path:
        shutil.rmtree(目录, ignore_errors=True)
        (Path(os.environ["USERPROFILE"]) / "Desktop" / f"{名字}.lnk").unlink(
            missing_ok=True)
        return 目录

    yield _给

    # 收尾：先让它自己卸（清注册表 / PATH / 快捷方式），再硬删
    if (目录 / "uninstall.exe").is_file():
        _卸(目录, "--强制")
    shutil.rmtree(目录, ignore_errors=True)


# ---------------------------------------------------------------------------
# 一、清单式回滚（JISHI_SETUP_DRILL=1 把失败点钉在「副作用都做完」之后）
# ---------------------------------------------------------------------------

@只有win
def test_装砸演练_全新装也要四处干净(tmp_path, 装处):
    """全新装 + 演练失败 ⇒ 目录 / 卸载项 / PATH / 桌面**四处一个不留**。

    🔴 只验「目录删掉了」是不够的：注册表项、PATH 里那一行、桌面 `.lnk`
    都是**装到后面才写**的，正是回滚清单要撤的东西。
    """
    名字 = f"{基名}roll1"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)

    码, 文 = _装(包, 目录, "--桌面", "--加PATH",
                 环境=dict(os.environ, JISHI_SETUP_DRILL="1"))
    assert 码 != 0, f"演练应当失败：{文[-500:]}"
    assert "演练" in 文, 文[-400:]

    assert not 目录.exists(), f"目录没删干净：{sorted(p.name for p in 目录.iterdir()) if 目录.exists() else ''}"
    assert not _键在(名字), "卸载项还留着"
    assert not _桌面(名字).exists(), "桌面快捷方式还留着"
    assert not any("m289装" in p for p in _path项()), f"PATH 里还有：{_path项()}"


@只有win
def test_装砸演练_升级失败回到旧版本(tmp_path, 装处):
    """已经装 1.0.0，往 2.0.0 升的时候演练失败 ⇒ **回到 1.0.0 的样子**。

    这条比上一条更狠：`DisplayVersion` 这类值已经被改成新的了，回滚要把它写回
    「原来那个数」；只删键（而不是还原值）的写法在这里会当场露馅。
    """
    名字 = f"{基名}roll2"
    旧包 = _造包(tmp_path / "旧", "1.0.0", 名字)
    新包 = _造包(tmp_path / "新", "2.0.0", 名字,
                 {"程序.jsh": "打印(1)\n", "新功能.jsh": "打印(2)\n"})
    目录 = 装处(名字)

    码, 文 = _装(旧包, 目录, "--加PATH")
    assert 码 == 0, 文[-500:]
    assert _读值(名字, "DisplayVersion") == "1.0.0"

    码, 文 = _装(新包, 目录, "--加PATH",
                 环境=dict(os.environ, JISHI_SETUP_DRILL="1"))
    assert 码 != 0, f"演练应当失败：{文[-500:]}"

    assert (目录 / "清单.json").is_file(), "回滚把整个目录删了"
    assert _清单(目录)["版本"] == "1.0.0", "清单没退回旧版本"
    assert (目录 / "程序.jsh").is_file(), "旧版本的文件没回来"
    assert not (目录 / "新功能.jsh").exists(), "新版本的文件留着"
    assert _读值(名字, "DisplayVersion") == "1.0.0", "注册表里还是新版本号"
    assert any("m289装" in p for p in _path项()), "PATH 被撤过头了（旧安装的那条没了）"


# ---------------------------------------------------------------------------
# 二、运行中检测
# ---------------------------------------------------------------------------

@只有win
def test_目标程序在跑要说清楚_但照装(tmp_path, 装处):
    """目录里有程序在跑 ⇒ **说出是哪几个、装完要重开**，然后照装。

    🔴 为什么不拦：M283 已经把「开着程序升级」这条路走通了（改名让路 +
    重启后删）。拦下来等于把用户天天在做的事变成不可能 —— 那是退回 M283 之前。
    这里要防的是**误会**（以为程序已经换新了），所以必须把「要重开」说出来。
    """
    名字 = f"{基名}run"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)
    码, 文 = _装(包, 目录)
    assert 码 == 0, 文[-500:]

    # 往安装目录里放一个「会赖着不走」的程序：jishi 本体 + 一个睡 20 秒的脚本
    睡 = 目录 / "sleeper.exe"
    shutil.copy2(rust_exe_path(), 睡)
    (目录 / "睡.jsh").write_text("导入 时间\n时间.睡眠(20)\n", encoding="utf-8")
    进程 = subprocess.Popen([str(睡), str(目录 / "睡.jsh")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # 等它真的起来（进程起来和开始跑脚本之间有一小段）
        for _ in range(50):
            if 进程.poll() is not None:
                break
            import time as _t
            _t.sleep(0.1)
        assert 进程.poll() is None, "sleeper 没起来（这条判据就白测了）"

        码, 文 = _装(包, 目录, "--重装")
        assert 码 == 0, f"开着程序也应当照装（M283 的让路）：{文[-500:]}"
        assert "正在运行" in 文 and "sleeper.exe" in 文, 文[-400:]
        assert "重开" in 文, f"没说清「要重开才用上新版本」：{文[-400:]}"
        # 装是照装了（清单在、版本对）；那个「用户自己放进去的」跑着的 exe
        # 不在清单里，所以**一个字节都不该动**（升级保留用户数据的同一条规矩）
        assert (目录 / "清单.json").is_file()
        assert (目录 / "sleeper.exe").is_file(), "用户自己的文件被动了"
    finally:
        进程.kill()
        进程.wait(timeout=30)


# ---------------------------------------------------------------------------
# 三、磁盘预检
# ---------------------------------------------------------------------------

@只有win
def test_磁盘不够就一个文件都不写(tmp_path, 装处):
    """`JISHI_SETUP_FAKE_FREE` 把可用空间压到 100KB ⇒ 明确拒绝、目录都不建。

    「先写一半才发现没空间」是最难查的一类失败：回滚要再写一份备份，
    而备份同样没地方放。
    """
    名字 = f"{基名}disk"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)

    码, 文 = _装(包, 目录, 环境=dict(os.environ, JISHI_SETUP_FAKE_FREE="100000"))
    assert 码 != 0, f"盘不够还装上了：{文[-400:]}"
    assert "磁盘空间不够" in 文, 文[-400:]
    assert "需要约" in 文 and "只剩" in 文, f"没说清「要多少 / 还剩多少」：{文[-400:]}"
    assert not 目录.exists(), "拒绝了却还把目录建出来了"


# ---------------------------------------------------------------------------
# 四、诊断 / 日志
# ---------------------------------------------------------------------------

@只有win
def test_诊断一页说清现状_导出诊断写文件(tmp_path, 装处):
    名字 = f"{基名}diag"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)
    码, 文 = _装(包, 目录)
    assert 码 == 0, 文[-500:]

    码, 文 = _跑([包, "--语言", "zh", "--诊断", "--目标", 目录])
    assert 码 == 0, 文[-400:]
    for 该有 in ["[基石 安装器诊断]", "安装目录：", "目录里已装：", "注册表（每用户）",
                 "PATH（用户）", "目标目录里在跑的程序：", "磁盘：", "最近日志"]:
        assert 该有 in 文, f"诊断里少了「{该有}」：\n{文[:600]}"
    assert "1.0.0" in 文, "诊断里没有已装版本"

    码, 文 = _跑([包, "--语言", "zh", "--导出诊断", "--目标", 目录])
    assert 码 == 0, 文[-300:]
    路径 = Path(文.strip().splitlines()[-1])
    try:
        assert 路径.is_file(), f"没写出来：{文[-300:]}"
        内容 = 路径.read_text(encoding="utf-8")
        assert 内容.startswith("[基石 安装器诊断]"), 内容[:200]
        assert "安装目录：" in 内容
    finally:
        路径.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 五、修改 / 修复
# ---------------------------------------------------------------------------

@只有win
def test_卸载项里有修改入口(tmp_path, 装处):
    """`ModifyPath` 指向卸载器、`SetupPath` 记着原安装包，**`NoModify` 必须没有**。

    🔴 老版本写过 `NoModify=1`（那时确实没有修改模式）。升级上来的机器上如果
    不把它删掉，「设置 → 应用」里的「修改」按钮永远不出现 —— 代码改了、注册表
    还压着的坑最难查。
    """
    名字 = f"{基名}mod1"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)
    码, 文 = _装(包, 目录, "--桌面")
    assert 码 == 0, 文[-500:]

    assert (_读值(名字, "ModifyPath") or "").endswith("--修改"), _读值(名字, "ModifyPath")
    原包 = _读值(名字, "SetupPath")
    assert 原包 and Path(原包).is_file(), f"SetupPath 不对：{原包!r}"
    assert Path(原包).resolve() == 包.resolve(), f"记的不是这次用的包：{原包}"
    assert _读值(名字, "TaskDesktop") == "1", "上次勾了桌面却没记下来"
    assert _读值(名字, "TaskStartMenu") == "1"
    assert _读值(名字, "NoModify") is None, "NoModify 还在，修改按钮不会出现"
    assert _读值(名字, "NoRepair") is None, "NoRepair 还在"


@只有win
def test_修改由原安装包完成_原包不在就照实说(tmp_path, 装处):
    名字 = f"{基名}mod2"
    包 = _造包(tmp_path, "1.0.0", 名字)
    目录 = 装处(名字)
    码, 文 = _装(包, 目录)
    assert 码 == 0, 文[-500:]

    # 弄丢一个文件，再点「修改」——原安装包会被拉起来重装一遍
    (目录 / "程序.jsh").unlink()
    码, 文 = _跑([目录 / "uninstall.exe", "--语言", "zh", "--修改", "--静默"])
    assert 码 == 0, f"修改失败：{文[-600:]}"
    assert (目录 / "程序.jsh").is_file(), "修改之后文件还没回来"

    # 原包被用户删了：要**说清楚**去找它，不能点了没反应
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _键名(名字), 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "SetupPath", 0, winreg.REG_SZ,
                          str(tmp_path / "已经不存在了.exe"))
    码, 文 = _跑([目录 / "uninstall.exe", "--语言", "zh", "--修改", "--静默"])
    assert 码 != 0, f"原包不在居然还成功了：{文[-400:]}"
    assert "找不到当初那个安装包" in 文, 文[-400:]


@只有win
def test_修复把缺失和改坏的文件补回来(tmp_path, 装处):
    名字 = f"{基名}fix"
    包 = _造包(tmp_path, "1.0.0", 名字,
               {"程序.jsh": "打印(1)\n", "资料.txt": "原始内容\n"})
    目录 = 装处(名字)
    码, 文 = _装(包, 目录)
    assert 码 == 0, 文[-500:]

    (目录 / "程序.jsh").unlink()                      # 缺失
    (目录 / "资料.txt").write_text("被人改过\n", encoding="utf-8")  # 改坏

    码, 文 = _跑([包, "--语言", "zh", "--修复", "--目标", 目录])
    assert 码 == 0, f"修复失败：{文[-600:]}"
    assert "1 个缺失" in 文 and "1 个被改过" in 文, f"报告不对：{文[-500:]}"
    assert (目录 / "程序.jsh").read_text(encoding="utf-8") == "打印(1)\n"
    assert (目录 / "资料.txt").read_text(encoding="utf-8") == "原始内容\n"
    assert "已修好" in 文, f"修完了没说修了什么：{文[-300:]}"

    # 全好的时候要说「不用修」，而不是白重装一遍
    码, 文 = _跑([包, "--语言", "zh", "--修复", "--目标", 目录])
    assert 码 == 0 and "不用修" in 文, 文[-300:]


# ---------------------------------------------------------------------------
# 六、降级确认（只看页面；真开窗口那条不在这里）
# ---------------------------------------------------------------------------

@只有win
def test_降级页只在往低版本装时出现(tmp_path, 装处):
    名字 = f"{基名}down"
    新包 = _造包(tmp_path / "新", "2.0.0", 名字)
    旧包 = _造包(tmp_path / "旧", "1.0.0", 名字)
    目录 = 装处(名字)
    码, 文 = _装(新包, 目录)
    assert 码 == 0, 文[-500:]

    码, 文 = _跑([旧包, "--语言", "zh", "--打印页面"])
    assert 码 == 0, 文[-400:]
    assert 'data-pane="downgrade"' in 文, "往低版本装却没有确认页"
    assert "HAS_DOWNGRADE = true" in 文
    assert '"2.0.0"' in 文 and '"1.0.0"' in 文, "确认页没把「现在装着什么」写出来"
    assert "仍然安装" in 文 and "确认降级安装" in 文

    # 同版本的页面不该有这一页（否则正常升级也要多点一次）
    码, 文 = _跑([新包, "--语言", "zh", "--打印页面"])
    assert 码 == 0 and "HAS_DOWNGRADE = false" in 文, 文[-400:]

    # 英文页：这一页的文案也得是英文（整页一个中文字都没有）
    #
    # ⚠️ M337（D24）起页面默认目录会预填「已装原处」（这里是 `build/m289装<pid>`
    #    —— 用户数据，路径里有中文不算法案文漏译），扫之前要求先把用户目录剔掉。
    码, 文 = _跑([旧包, "--语言", "en", "--打印页面"])
    assert 码 == 0
    扫 = 文.replace(str(目录), "")
    漏 = "".join(c for c in 扫 if "\u4e00" <= c <= "\u9fff")
    assert not 漏, f"英文页里混进了中文：{漏}"


# ---------------------------------------------------------------------------
# 七、用法（三平台都跑：不需要注册表）
# ---------------------------------------------------------------------------

def test_用法里列出了新入口(tmp_path):
    包 = _造包(tmp_path, "1.0.0", f"{基名}usage")
    码, 文 = _跑([包, "--语言", "zh", "-h"])
    assert 码 == 0, 文[-300:]
    for 项 in ["--修改", "--修复", "--诊断", "--导出诊断"]:
        assert 项 in 文, f"用法里没有 {项}：\n{文[:800]}"
