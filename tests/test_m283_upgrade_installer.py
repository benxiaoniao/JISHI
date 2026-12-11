# -*- coding: utf-8 -*-
"""M283 · 安装程序版的升级（0.3.10 发出去以后，用户第一次升级就炸）。

## 现场（0.3.8 Inno 版 → 0.3.10）

```
运行静默升级（Inno 会自己先卸旧再装新）…
错误：不认识这个参数「/VERYSILENT」
升级失败：安装程序退出码 2
```

## 三层的成因

1. **参数传错了**。0.3.4 起正式发版的安装程序已经换成**自研安装器**
   （`jishi 打包 --目标 安装包`，M272），它认 `--静默` / `--目标`；
   升级命令里**写死**的还是 Inno 那套 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`。
2. **参数改对了也装不上**：要换的 `bin/jishi.exe` **正是 `jishi 升级` 自己的映像**，
   Windows 上正在运行的 exe 写不进（os error 32）。
3. **连回滚都会失败**：`备份::还原` 用 `remove_dir_all` 清目录，它会在运行中的
   exe 上「删一半然后报错」—— 用户手里是半个旧版 + 半个新版，外加一个没人管的备份。

## 修法

| 层 | 修法 |
|---|---|
| 参数 | 看 setup.exe 尾部有没有 `JISHIPK1` 魔数，按安装器种类给参数；**顺便显式给安装目录**（不给就在默认位置装**第二份**） |
| 写入 | `installer::写文件`：撞上占用就**改名让路**（`*.jishi-旧`）再写 |
| 回滚 | 逐文件清 + 让路，不再 `remove_dir_all` |
| 残留 | 安装完 / `jishi 升级` 退出前各清一次 `*.jishi-旧` |

⚠️ 这条判据走的是**真路径**：真造两个安装包、真装、真让 exe 跑起来占着、
真跑 `jishi 升级` —— 只测「参数函数返回什么」是挡不住这个 bug 的
（它当初就是「函数写得对、调用处写死」）。
"""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, ".")
sys.path.insert(0, "tools")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RUST_EXE = rust_exe_path()

#: 安装程序只有 Windows 有（macOS / Linux 走 tar.gz + install.sh，另一条路）
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("win") or not RUST_EXE.is_file(),
    reason="安装程序版升级只在 Windows 上存在（且要有 cargo 产物）",
)

#: 假应用的版本号（升级判据只看「比本机大」，与语言版本无关）
旧版 = "1.0.0"
新版 = "9.9.9"

#: 装进假应用里的「占着自己」的脚本：让 `bin/jishi.exe` 真跑起来，锁住自己
占位脚本 = "导入 时间\n时间.睡眠(30)\n"


def _跑(args, env_extra=None, timeout=300, cwd=None):
    env = dict(os.environ)
    env["JISHI_NO_PATH"] = "1"
    env.pop("JISHI_RELEASE_INDEX", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run([str(a) for a in args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env,
                          timeout=timeout, cwd=cwd)


def _造应用(根: Path) -> Path:
    """一个最小可安装的「应用」：`bin/jishi.exe`（引擎）+ 一个脚本。"""
    应用 = 根 / "应用"
    (应用 / "bin").mkdir(parents=True)
    (应用 / "bin" / "jishi.exe").write_bytes(RUST_EXE.read_bytes())
    (应用 / "bin" / "占位.jsh").write_text(占位脚本, encoding="utf-8", newline="\n")
    return 应用


def _造安装器(应用: Path, 出: Path, 版本: str) -> Path:
    """用**用户那条路**（`jishi 打包 --目标 安装包`）造一个安装程序。"""
    出.mkdir(parents=True, exist_ok=True)
    (应用 / "打包.json").write_text(
        json.dumps({"名字": "演练", "版本": 版本, "入口": "bin/jishi.exe"},
                   ensure_ascii=False),
        encoding="utf-8")
    r = _跑([RUST_EXE, "打包", 应用, "--出", 出, "--目标", "安装包"])
    assert r.returncode == 0, r.stdout + r.stderr
    产物 = list(出.glob(f"演练-{版本}*-setup.exe"))
    assert 产物, f"没造出安装程序：{r.stdout}\n{list(出.iterdir())}"
    # 清单工具只认 `jishi-<版本>-windows-x64-setup.exe` 这个名字
    规范 = 出 / f"jishi-{版本}-windows-x64-setup.exe"
    os.replace(产物[0], 规范)
    return 规范


def _造镜像(目录: Path, 版本: str, 应用: Path) -> Path:
    """镜像目录：`jishi-<版本>-windows-x64.zip` + setup.exe + 清单。

    ⚠️ zip 是**必需的**（升级命令会先下它、校对 SHA256），虽然安装程序版
    最后并不用它 —— 这是既有流程，不在这一站改。
    """
    目录.mkdir(parents=True, exist_ok=True)
    _造安装器(应用, 目录, 版本)
    with zipfile.ZipFile(目录 / f"jishi-{版本}-windows-x64.zip", "w") as z:
        z.write(应用 / "bin" / "jishi.exe", "jishi-1/bin/jishi.exe")
    r = _跑([sys.executable, str(ROOT / "tools" / "build_version_manifest.py"),
             str(目录), "--版本", 版本])
    assert r.returncode == 0, r.stdout + r.stderr
    return 目录 / "jishi-release.json"


def _file_url(p: Path) -> str:
    return "file:///" + str(p).replace("\\", "/").lstrip("/")


def _装(安装器: Path, 家: Path) -> None:
    """静默装到指定目录 —— 参数与 `selfupdate::安装参数` 给自研安装器的那套一致。"""
    r = _跑([安装器, "--静默", "--目标", 家])
    assert r.returncode == 0, r.stdout + r.stderr
    assert (家 / "清单.json").is_file(), f"没装上：{list(家.iterdir()) if 家.exists() else '目录都没建'}"


def _版本(家: Path) -> str:
    j = json.loads((家 / "清单.json").read_text(encoding="utf-8"))
    return j.get("版本", "")


# ---------------------------------------------------------------------------
# 一、真·升级：自己正在跑的时候换掉自己
# ---------------------------------------------------------------------------

def test_升级_安装程序版_自己跑着也能升(tmp_path):
    """🔴 **这一站的核心**：假应用**真跑起来占着自己** ⇒ `jishi 升级` 仍然成功。

    三层都在这条里：
    * 参数错了 ⇒ 安装程序退出 2，stdout 里有「不认识这个参数」；
    * 写入不让路 ⇒ `写「…\\bin\\jishi.exe」失败：另一个程序正在使用此文件`；
    * 回滚不健壮 ⇒ 「没能自动还原」，目录里半个旧版半个新版。
    """
    家 = tmp_path / "家"
    应用 = _造应用(tmp_path)
    装旧 = _造安装器(应用, tmp_path / "出旧", 旧版)
    _装(装旧, 家)
    assert _版本(家) == 旧版

    镜像 = _造镜像(tmp_path / "镜像", 新版, 应用)

    # 让装好的 exe **真跑起来**（30 秒），它此刻锁着自己的映像
    进程 = subprocess.Popen([str(家 / "bin" / "jishi.exe"), str(家 / "bin" / "占位.jsh")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        r = _跑([家 / "bin" / "jishi.exe", "升级", "--源", _file_url(镜像)],
                {"JISHI_HOME": str(家)})
        出 = (r.stdout or "") + (r.stderr or "")
        assert r.returncode == 0, 出
        assert "已升级到" in 出 and 新版 in 出, 出
        assert "不认识这个参数" not in 出, f"还在传 Inno 的参数：\n{出}"
        assert "另一个程序正在使用此文件" not in 出, f"没给运行中的 exe 让路：\n{出}"
        assert "没能自动还原" not in 出, f"回滚也炸了：\n{出}"
    finally:
        if 进程.poll() is None:
            进程.kill()
        进程.wait(timeout=20)

    assert _版本(家) == 新版, f"清单还是旧版：{_版本(家)}"

    # 🔴 换下来的旧 exe 一定**还在**：它是升级命令自己的映像，那一趟删不掉
    #    （Windows 不允许删正在映射的映像，只允许改名让路）。
    #    ⇒ 清它的时刻是**下一次启动**，那里才「不属于任何进程」。
    残留 = list((家 / "bin").glob("*" + ".jishi-旧"))
    assert 残留, "旧 exe 既不在了又没留残留 —— 与预期不符（改名让路这条路没走？）"

    r = _跑([家 / "bin" / "jishi.exe", "--version"], {"JISHI_HOME": str(家)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert not list((家 / "bin").glob("*" + ".jishi-旧")), (
        f"下一次启动该清掉让路残留，还留着：{list((家 / 'bin').iterdir())}")
    # 新的那个 exe 还得能跑
    assert _版本(家) == 新版


def test_装到的是同一份_不是第二份(tmp_path):
    """安装目录**必须显式传**：用户装在非默认位置时，不能悄悄装出第二份。"""
    家 = tmp_path / "我自己的位置"
    应用 = _造应用(tmp_path)
    装旧 = _造安装器(应用, tmp_path / "出旧", 旧版)
    _装(装旧, 家)
    镜像 = _造镜像(tmp_path / "镜像", 新版, 应用)

    r = _跑([家 / "bin" / "jishi.exe", "升级", "--源", _file_url(镜像)],
            {"JISHI_HOME": str(家)})
    出 = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, 出
    assert _版本(家) == 新版

    # 默认位置（%LOCALAPPDATA%\Programs\演练）不该多出一份
    默认 = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "演练"
    assert not 默认.exists(), f"在默认位置又装了一份：{默认}"


# ---------------------------------------------------------------------------
# 二、形态识别：自研安装器写的是 `uninstall.exe`，不是 `unins000.exe`
# ---------------------------------------------------------------------------

def test_形态_自研安装器算安装程序版(tmp_path):
    """只认 `unins000.exe` 的话，自研安装器装出来的会被当成**便携版** ——
    于是 `升级` 去解 zip 就地替换、`卸载` 去找不存在的 `uninstall.sh`。
    """
    家 = tmp_path / "家"
    应用 = _造应用(tmp_path)
    _装(_造安装器(应用, tmp_path / "出", 旧版), 家)
    assert (家 / "uninstall.exe").is_file(), "自研安装器该写 uninstall.exe"
    assert not (家 / "unins000.exe").exists()

    r = _跑([家 / "bin" / "jishi.exe", "卸载", "--自身", "--演练"],
            {"JISHI_HOME": str(家)})
    出 = (r.stdout or "") + (r.stderr or "")
    assert "安装程序版" in 出 and "自研" in 出, f"形态认错了：\n{出}"
    assert "便携" not in 出, f"认成便携版了：\n{出}"
    # 演练必须什么都不动
    assert (家 / "清单.json").is_file()


# ---------------------------------------------------------------------------
# 三、用户那一刻的真实形态：**Inno 装的老版本** + **自研的新安装程序**
# ---------------------------------------------------------------------------

def test_从Inno版升级_按新安装器给参数(tmp_path):
    """0.3.8 是 Inno 装的（`unins000.exe`、没有 `清单.json`），
    而 0.3.10 的 setup.exe 是**自研**的 —— 参数该按**要跑的那个安装程序**给，
    不是按「本机现在是什么形态」给。

    顺便钉住：旧 Inno 卸载器要被**删掉** —— 「应用和功能」里那条旧记录指向它，
    点一下会按**旧清单**删掉刚装好的文件（用户会以为「升级把我搞坏了」）。
    """
    家 = tmp_path / "家"
    (家 / "bin").mkdir(parents=True)
    (家 / "bin" / "jishi.exe").write_bytes(RUST_EXE.read_bytes())
    (家 / "unins000.exe").write_bytes(b"stub-inno-uninstaller")   # 假装是 Inno 装的
    assert not (家 / "清单.json").exists()                        # Inno 版没有我们的清单

    应用 = _造应用(tmp_path)
    镜像 = _造镜像(tmp_path / "镜像", 新版, 应用)

    r = _跑([家 / "bin" / "jishi.exe", "升级", "--源", _file_url(镜像)],
            {"JISHI_HOME": str(家)})
    出 = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, 出
    assert "不认识这个参数" not in 出, f"参数给错了（Inno 那套甩给了自研安装器）：\n{出}"
    assert "Inno Setup" in 出, f"形态该认得是 Inno 版：\n{出}"

    # 自研安装器接上了：清单 + uninstall.exe 都在
    assert _版本(家) == 新版
    assert (家 / "uninstall.exe").is_file()

    # 旧 Inno 卸载器必须**没了**（留着一条点得动的旧记录 = 点一下删掉新装的文件）
    assert not (家 / "unins000.exe").exists(), "旧 Inno 卸载器还在 —— 那条旧记录点得动"
    assert "旧版 Inno" in 出, f"该告诉用户旧卸载器怎么处理了：\n{出}"


# ---------------------------------------------------------------------------
# 四、卸载：`jishi 卸载 --自身` 就是从要删的那个 exe 里跑起来的
# ---------------------------------------------------------------------------

def test_卸载_自己跑着也不撒谎(tmp_path):
    """以前这里**打印「✅ 已卸载」而目录还在**（`if let Ok(..)` 静默跳过删不掉的文件）。

    卸载器是**静默**跑的，所以「还有文件被占用」这句话必须由 `jishi 卸载` 自己说 ——
    而且得说清楚它是**挂了重启时删**，不是「装好了」。
    """
    家 = tmp_path / "家"
    应用 = _造应用(tmp_path)
    _装(_造安装器(应用, tmp_path / "出", 旧版), 家)

    进程 = subprocess.Popen([str(家 / "bin" / "jishi.exe"), str(家 / "bin" / "占位.jsh")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        r = _跑([家 / "bin" / "jishi.exe", "卸载", "--自身", "--是"],
                {"JISHI_HOME": str(家)})
        出 = (r.stdout or "") + (r.stderr or "")
        assert r.returncode == 0, 出
        assert "已卸载" in 出, 出
        # 正在跑的那个 exe 一定删不掉 ⇒ 必须如实说「重启时清掉」
        assert "重启" in 出, f"目录没删干净却没说，等于骗人：\n{出}"
        # 它至少得**让开名字**（不然「重启时删」也没法安排）
        assert not (家 / "bin" / "jishi.exe").exists(), (
            f"运行中的 exe 应该改名让路：{list((家 / 'bin').iterdir())}")
    finally:
        if 进程.poll() is None:
            进程.kill()
        进程.wait(timeout=20)
