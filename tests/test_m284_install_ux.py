# -*- coding: utf-8 -*-
"""M284 · 装完之后「像不像基石」（PATH / 图标 / 名称 / 横幅）。

## 现场（用户升级到 0.3.11 之后）

1. **`jishi` 在 PowerShell 里敲不出来了** —— 0.3.8 是 Inno 装的，它默认把
   `{app}\\bin` 加进 PATH（`addtopath` 任务默认勾选）；自研安装器默认**不动 PATH**，
   而且 M284 之前它把「安装目录根」写进 PATH —— 那个目录里**没有 exe**。
2. **没有 logo 了** —— `bin/jishi.exe` 是 cargo 编的，**没有图标资源**；
   快捷方式也指向这个没图标的 exe。Inno 那一版是 `IconFilename: share\\基石.ico`。
3. **不显示「基石」这个名字** —— exe 没有 VERSIONINFO，任务栏/属性里只有 `jishi`。

## 修法

| 症状 | 修法 |
|---|---|
| `jishi` 敲不出来 | `加path` 按**入口所在目录**算（`bin/`），并在升级时把「原来 PATH 里有它」这件事接过来 |
| 没有 logo | `build.rs` 用 windres 把 `assets/基石.ico` + VERSIONINFO 嵌进 exe；快捷方式图标指 `share/基石.ico` |
| 名称不显示 | VERSIONINFO 的 `FileDescription` / `ProductName` = `基石`（M286 前是 `基石 jishi`）；REPL 把控制台标题也设成它 |

⚠️ **windres 打不开中文路径**（实测 `can't open icon file ... Invalid argument`）：
先把图标复制成 OUT_DIR 里的 `logo.ico`，`.rc` 只写相对名、`current_dir(OUT_DIR)`。
⚠️ `.rc` 是 UTF-8 而 windres 默认按系统 ANSI（GBK）读 ⇒ 必须 `--codepage=65001`，
否则资源里的中文变成「鍩虹煶 jishi」。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RUST_EXE = rust_exe_path()
ICO = ROOT / "assets" / "基石.ico"


def _跑(args, timeout=300, env_extra=None):
    env = dict(os.environ)
    env["JISHI_NO_PATH"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run([str(a) for a in args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=timeout)


def _造应用(根: Path) -> Path:
    应用 = 根 / "应用"
    (应用 / "bin").mkdir(parents=True)
    (应用 / "share").mkdir(parents=True)
    (应用 / "bin" / "jishi.exe").write_bytes(RUST_EXE.read_bytes())
    (应用 / "bin" / "占位.jsh").write_text("打印(1)\n", encoding="utf-8", newline="\n")
    if ICO.is_file():
        (应用 / "share" / "基石.ico").write_bytes(ICO.read_bytes())
    return 应用


def _造安装器(应用: Path, 出: Path) -> Path:
    出.mkdir(parents=True, exist_ok=True)
    (应用 / "打包.json").write_text(
        json.dumps({"名字": "M284自检", "版本": "1.0.0", "入口": "bin/jishi.exe"},
                   ensure_ascii=False),
        encoding="utf-8")
    r = _跑([RUST_EXE, "打包", 应用, "--出", 出, "--目标", "安装包"])
    assert r.returncode == 0, r.stdout + r.stderr
    产物 = list(出.glob("M284自检-1.0.0*-setup.exe"))
    assert 产物, f"没造出安装程序：{r.stdout}"
    return 产物[0]


def _读用户PATH() -> tuple:
    """`(原文, 类型, 项列表)` —— 走 **`winreg`**，不走外部命令。

    ⚠️ 第一版用 `powershell -Command "[Environment]::…"` 读：它的**标准输出编码**
    是控制台代码页（简体中文是 GBK），而 `subprocess` 按 UTF-8 解 ⇒ 路径里的中文
    变成「`test_??PATH…`」，判据假红（实测就这么红的）。注册表 API 在本进程直接
    调 Win32，没有这一层。
    """
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        原文, 类型 = winreg.QueryValueEx(k, "Path")
    return 原文, 类型, [x for x in 原文.split(";") if x.strip()]


def _去PATH项(片段: str) -> None:
    """把用户 PATH 里含 `片段` 的项删掉（测试清理；不依赖安装器）。"""
    if not sys.platform.startswith("win"):
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        原文, 类型 = winreg.QueryValueEx(k, "Path")
    留下 = [x for x in 原文.split(";") if x.strip() and 片段 not in x]
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Path", 0, 类型, ";".join(留下))


# ---------------------------------------------------------------------------
# 一、PATH：加的是「能敲出程序名的那个目录」
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not sys.platform.startswith("win"), reason="安装程序只有 Windows 有")
def test_加PATH加的是入口所在目录(tmp_path):
    """🔴 **M284 的核心**：`--加PATH` 写进 PATH 的必须是**有 exe 的那个目录**。

    以前 `打包.json` 只给 `入口`（`bin/jishi.exe`）、不给 `引擎`，代码退回
    「安装目录根」——那个目录里没有 `jishi.exe`，于是 PATH 加了等于没加。
    """
    家 = tmp_path / "装"
    安装器 = _造安装器(_造应用(tmp_path), tmp_path / "出")
    try:
        r = _跑([安装器, "--静默", "--目标", 家, "--加PATH"])
        assert r.returncode == 0, r.stdout + r.stderr
        assert (家 / "bin" / "jishi.exe").is_file()

        _, _, 项们 = _读用户PATH()
        assert any(str(家 / "bin").lower() == x.lower() for x in 项们), (
            f"PATH 里没有 {家 / 'bin'}：{项们}")
        assert not any(str(家).lower() == x.lower() for x in 项们), (
            f"PATH 里多了个**没有 exe 的**安装目录根：{项们}")
    finally:
        _去PATH项(str(tmp_path.name))   # 兜底：万一安装器那步挂了，别把 PATH 留在机器上


# ---------------------------------------------------------------------------
# 二、图标与名称
# ---------------------------------------------------------------------------

def test_exe带图标与版本说明():
    """exe 里要有 `基石` 的 VERSIONINFO —— 任务栏/属性里靠它显示名字。

    M286 起 `FileDescription` / `ProductName` 是**干净的「基石」**
    （0.3.12 是「基石 jishi」）。这里把**以 NUL 结尾**的那一串找出来，
    免得只匹配到「基石」两个字（图标路径里也有它）。

    ⚠️ 没有 windres 的构建会退化成「无图标」（build.rs 只警告），这里就会红 ——
    那正是我们要知道的（发版机 / CI 都得有 mingw）。
    """
    if not sys.platform.startswith("win"):
        pytest.skip("只有 Windows 的 exe 带资源")
    if not RUST_EXE.is_file():
        pytest.skip("没有 cargo 产物")
    数据 = RUST_EXE.read_bytes()
    assert "基石".encode("utf-16-le") + b"\x00\x00" in 数据, (
        "exe 里没有「基石」的 VERSIONINFO（任务栏会显示 jishi）")
    assert "jishi.exe".encode("utf-16-le") in 数据, "VERSIONINFO 里该有 OriginalFilename"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="安装程序只有 Windows 有")
def test_快捷方式图标指到ico(tmp_path):
    """快捷方式要把 `share\\基石.ico` 设成图标（不然开始菜单是个通用窗口图标）。"""
    if not ICO.is_file():
        pytest.skip("仓库里没有 assets/基石.ico")
    家 = tmp_path / "装"
    安装器 = _造安装器(_造应用(tmp_path), tmp_path / "出")
    r = _跑([安装器, "--静默", "--目标", 家])
    assert r.returncode == 0, r.stdout + r.stderr

    lnk = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "M284自检.lnk"
    assert lnk.is_file(), f"没建快捷方式：{lnk}"
    数据 = lnk.read_bytes()
    assert "基石.ico".encode("utf-16-le") in 数据, "快捷方式没指向 share\\基石.ico"


# ---------------------------------------------------------------------------
# 三、横幅文案
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_横幅不再提_Python(引擎, tmp_path):
    """用户要求：横幅改成「一门简单易用的中文编程语言」（不再「像 Python 一样」）。"""
    (tmp_path / "空.jsh").write_text("", encoding="utf-8")
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "--repl"]
    else:
        if not RUST_EXE.is_file():
            pytest.skip("没有 cargo 产物")
        命令 = [RUST_EXE, "--repl"]
    r = subprocess.run(命令, cwd=str(tmp_path), input="退出\n", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    出 = (r.stdout or "") + (r.stderr or "")
    assert "一门简单易用的中文编程语言" in 出, 出[:400]
    assert "像 Python 一样" not in 出, f"文案没改干净：{出[:200]}"
