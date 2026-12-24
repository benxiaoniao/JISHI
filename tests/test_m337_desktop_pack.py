# -*- coding: utf-8 -*-
"""M337 · 桌面打包、安装器与单文件应用（五项目反馈：DB W15 / 桌面 D19·D22·D23·D24·D25）。

## 这一站修的五件事

| 编号 | 症状 | 修法 |
|---|---|---|
| **W15 / D22** | 单文件 exe 带参数就被当 CLI（`probe.exe 甲 "乙 丙"` 报「找不到文件「甲」」，`系统.参数()` 永远空） | 单文件应用**默认把参数交给应用**（写进 `系统.参数()`）；自有开关 `--查看/--解包/--停顿/--不停` 之外，只有「当引擎用」（已知 CLI 子命令/旗标、现存 `.jsh` 脚本、显式 `--当引擎`）才走 CLI；`--` 之后一律交给应用 |
| **D25** | `--自带运行时` 桌面应用两条启动路都不通：快捷方式 `bin\\jishi.exe "app\\应用.exe"` 被当源码读（不是 UTF-8）；直接双击 `app\\应用.exe` 找不到 `bin\\` 里的 wasm 素材 | 引擎认出「参数文件尾部是 JISHIAPP」→ 跑它的载荷并把后面的参数交给应用；`窗口` 找素材加「祖先的 `bin/`」候选（Rust/Python 同改） |
| **D24** | 安装器不记自定义安装目录：`InstallLocation` 只写不读，升级装出第二份 | 不给 `--目标` 时默认目录**优先读回注册表 `InstallLocation`**（目录里清单还在才算）——向导默认值、静默安装、`--查看`、`--诊断` 同一口径 |
| **D19** | 安装器只给当前用户改 PATH | M288c 起 `path键` 已按档走（每用户 HKCU / 所有用户 HKLM 系统环境）；这里用结构判据钉住，真实提权路径写手工清单 |
| **D23** | 带运行时的包卸载后剩 `运行时.json` | M316 已修；这里加回归（NO_SYSTEM 装到临时目录 → 卸载后不残留） |

## 判据分两层

- **三平台 / 无声环境都跑**：单文件 argv 规则、引擎跑单文件、`--自带运行时` 桌面布局与两条启动路（控制台程序）、安装器记目录（Windows）；
- **真开窗口**（`JISHI_NO_GUI=1` 跳过）：自带运行时布局下 `app\\窗应用.exe` 直接跑 & `bin\\jishi.exe app\\窗应用.exe` 两种起法都要「页面到了」。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

RS = rust_exe_path()
STUB = ROOT / "rust" / "target" / "release" / (
    "jishi-pack-stub.exe" if os.name == "nt" else "jishi-pack-stub")
无界面 = bool(os.environ.get("JISHI_NO_GUI"))
只有win = pytest.mark.skipif(
    not sys.platform.startswith("win"),
    reason="安装器真装/快捷方式/注册表只有 Windows 有")
需要原生 = pytest.mark.skipif(
    无界面 or not sys.platform.startswith("win"),
    reason="真开原生窗口要桌面环境（CI/全量设 JISHI_NO_GUI=1 跳过）")

pytestmark = pytest.mark.skipif(not RS.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")


def _跑(args, cwd, input=None, env=None, timeout=180):
    return subprocess.run([str(x) for x in args], cwd=str(cwd), input=input,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env)


def _码文(r):
    return r.returncode, r.stdout + r.stderr


def _码跑(*args, **kw):
    return _码文(_跑(*args, **kw))


def _造单文件(目录: Path, 源码: str, 名: str = "应用") -> Path:
    """写一个 `.jsh` → `jishi 单文件` → 返回 exe 路径。"""
    jsh = 目录 / f"{名}.jsh"
    jsh.write_text(源码, encoding="utf-8", newline="\n")
    exe = 目录 / f"{名}.exe"
    r = _跑([RS, "单文件", jsh, "-o", exe, "--覆盖"], 目录)
    assert r.returncode == 0, (r.stdout + r.stderr)[-600:]
    return exe


def _杀进程树(p: subprocess.Popen):
    """杀掉进程**和它的子进程**（Windows 上 WebView2 的子进程不跟着死，
    会拖着 `%USERPROFILE%\\.jishi\\webview` 数据目录不放，后面的窗口全白屏）。"""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       capture_output=True, timeout=60)
    else:
        p.kill()
    try:
        p.wait(timeout=30)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 一、单文件应用的命令行参数（W15 / D22）
# ---------------------------------------------------------------------------

参数脚本 = (
    "导入 系统\n"
    "令 ps = 系统.参数()\n"
    '打印("个数=" + 文本(长度(ps)))\n'
    "遍历 p 在 ps：\n"
    '    打印("<" + p + ">")\n'
)


def test_单文件应用把命令行参数交给应用(tmp_path):
    """🔴 W15：`probe.exe 甲 "乙 丙"` 的参数必须原样进 `系统.参数()`。

    以前只要带参数就被当 CLI —— 第一个参数被当 `.jsh` 源码去读，报
    「找不到文件「甲」」；应用里拿到的永远是空列表（DB 只能拿环境变量兜底）。
    """
    exe = _造单文件(tmp_path, 参数脚本, "参")
    r = _跑([exe, "甲", "乙 丙", "--verbose"], tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:600]
    assert r.stdout == "个数=3\n<甲>\n<乙 丙>\n<--verbose>\n", r.stdout

    # 双击（没有参数）也照常跑，参数列表为空
    r0 = _跑([exe], tmp_path)
    assert r0.returncode == 0 and r0.stdout.strip() == "个数=0", r0.stdout

    # 引擎旗标（`--help` / `--version` …）默认也交给应用 —— 要引擎的版本走 `--当引擎`
    rh = _跑([exe, "--help"], tmp_path)
    assert rh.returncode == 0 and rh.stdout == "个数=1\n<--help>\n", rh.stdout

    # `--` 之后一律交给应用：连长得像自有开关的 `--停顿` 也不截走、也不停
    r1 = _跑([exe, "--", "--停顿"], tmp_path)
    assert r1.returncode == 0
    assert r1.stdout == "个数=1\n<--停顿>\n", r1.stdout
    assert "按回车键关闭" not in r1.stdout

    # `--停顿` 是自己开关：不传给应用，且强制等回车（判据喂一行进去）
    r2 = _跑([exe, "甲", "--停顿"], tmp_path, input="\n")
    assert r2.returncode == 0
    assert r2.stdout.startswith("个数=1\n<甲>\n"), r2.stdout
    assert "按回车键关闭" in r2.stdout


def test_单文件应用自有开关与当引擎切换(tmp_path):
    """M337 的切换规则（写进 `docs/嵌入指南.md`）：

    - 第一个参数是 `--查看` / `--解包` → 元信息动作（不跑应用）；
    - 第一个参数是**现存 `.jsh` 文件**（`应用.后台` 拿自己当引擎跑脚本）或
      **已知 CLI 子命令/旗标** → 走 CLI（旧行为）；
    - 显式 `--当引擎` → 一定走 CLI；`--` → 一定跑应用。
    """
    exe = _造单文件(tmp_path, '导入 系统\n打印("参数=" + 文本(系统.参数()))\n', "切")

    r = _跑([exe, "--查看"], tmp_path)
    assert r.returncode == 0 and "单文件应用" in r.stdout, r.stdout[:400]

    解出 = tmp_path / "解出来.jsh"
    r = _跑([exe, "--解包", 解出], tmp_path)
    assert r.returncode == 0 and 解出.read_text(encoding="utf-8").startswith("导入 系统")

    # 显式 `--当引擎`
    r = _跑([exe, "--当引擎", "--version"], tmp_path)
    assert r.returncode == 0 and "基石 jishi" in r.stdout, r.stdout[:400]

    # 第一参是现存 .jsh → 当引擎跑脚本（旧行为；应用.后台 就是这样调自己的）
    别 = tmp_path / "别.jsh"
    别.write_text('导入 系统\n打印("别=" + 文本(系统.参数()))\n', encoding="utf-8", newline="\n")
    r = _跑([exe, 别, "q1", "q 2"], tmp_path)
    assert r.returncode == 0 and "别=['q1', 'q 2']" in r.stdout, (r.stdout + r.stderr)[:600]

    # 第一参是已知子命令（`单文件`）→ 当引擎（旧行为：还能再打包）
    出 = tmp_path / "再打包.exe"
    r = _跑([exe, "单文件", 别, "-o", 出], tmp_path)
    assert r.returncode == 0 and 出.is_file(), (r.stdout + r.stderr)[:600]

    # `--` 挡一下：哪怕第一参长得像自有开关也交给应用
    r = _跑([exe, "--", "--查看"], tmp_path)
    assert r.returncode == 0 and r.stdout.startswith("参数=['--查看']"), r.stdout


def test_引擎把单文件应用当程序跑(tmp_path):
    """D25 第一条启动路的底座：`jishi.exe app\\应用.exe [参数...]`。

    以前引擎把 `应用.exe` 当 `.jsh` 源码读，报「不是 UTF-8」—— `--自带运行时`
    的安装器快捷方式正是 `bin\\jishi.exe "app\\应用.exe"`。
    """
    源 = ('导入 系统\n'
          '令 ps = 系统.参数()\n'
          '打印("个数=" + 文本(长度(ps)))\n'
          '遍历 p 在 ps：\n'
          '    打印("[" + p + "]")\n')
    exe = _造单文件(tmp_path, 源, "探针")
    r = _跑([RS, exe, "甲", "乙 丙"], tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:600]
    assert r.stdout == "个数=2\n[甲]\n[乙 丙]\n", r.stdout

    r0 = _跑([RS, exe], tmp_path)
    assert r0.returncode == 0 and r0.stdout.strip() == "个数=0", r0.stdout

    # 普通 `.jsh` 脚本的引擎路径不受影响（不能误认成单文件）
    别 = tmp_path / "别.jsh"
    别.write_text('导入 系统\n打印("别=" + 文本(系统.参数()))\n', encoding="utf-8", newline="\n")
    r2 = _跑([RS, 别, "q1"], tmp_path)
    assert r2.returncode == 0 and "别=['q1']" in r2.stdout, r2.stdout


# ---------------------------------------------------------------------------
# 二、--自带运行时 桌面应用（D25）与 运行时.json 卸载清理（D23）
# ---------------------------------------------------------------------------

素材 = ("jishi-wasm.js", "jishi_wasm.wasm")


def _真引擎目录(tmp: Path) -> Path:
    目录 = tmp / "真引擎"
    目录.mkdir(parents=True, exist_ok=True)
    shutil.copy2(RS, 目录 / "jishi.exe")
    for 名 in 素材:
        shutil.copy2(ROOT / "site" / 名, 目录 / 名)
    dll = ROOT / "rust" / "target" / "release" / "WebView2Loader.dll"
    if dll.is_file():
        shutil.copy2(dll, 目录 / "WebView2Loader.dll")
    return 目录


@只有win
def test_自带运行时桌面单文件_布局与两条启动路(tmp_path):
    """`--目标 桌面 --自带运行时 --入口 应用.exe`：布局对、两条启动路都能跑。

    - 快捷方式式：`bin\\jishi.exe "app\\应用.exe"`（以前引擎报「不是 UTF-8」）；
    - 直接双击：`app\\应用.exe`（任意 cwd 都行）。
    另含 D23 回归：卸载后 `运行时.json` 不残留。
    """
    引擎 = _真引擎目录(tmp_path)
    程序 = tmp_path / "程序"
    程序.mkdir()
    源 = ('导入 系统\n'
          '令 ps = 系统.参数()\n'
          '打印("个数=" + 文本(长度(ps)))\n'
          '遍历 p 在 ps：\n'
          '    打印("[" + p + "]")\n')
    _造单文件(程序, 源, "应用")

    名字 = f"m337桌{os.getpid()}"
    出 = tmp_path / "出"
    r = _跑([RS, "打包", 程序, "--目标", "桌面", "--自带运行时",
             "--引擎", 引擎, "--名字", 名字, "--版本", "1.0.0",
             "--出", 出, "--入口", "应用.exe", "--安静"], tmp_path, timeout=300)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]

    zip包 = 出 / f"{名字}-1.0.0.zip"
    zf = zipfile.ZipFile(zip包)
    names = zf.namelist()
    assert "app/应用.exe" in names, names
    assert "bin/jishi.exe" in names and all(f"bin/{m}" in names for m in 素材), names
    rt = json.loads(zf.read("运行时.json"))
    assert rt["入口"] == "app/应用.exe" and rt["引擎"] == "bin/jishi.exe", rt
    assert f"bin/{素材[0]}" in rt["随行"]

    装 = tmp_path / "装"
    setup = 出 / f"{名字}-1.0.0-windows-x64-setup.exe"
    env = dict(os.environ, JISHI_SETUP_NO_SYSTEM="1")  # 不写注册表/快捷方式，只验文件与启动
    码, 文 = _码跑([setup, "--目标", 装, "--静默", "--语言", "zh"], tmp_path, env=env)
    assert 码 == 0, 文[-800:]
    assert (装 / "app" / "应用.exe").is_file()
    assert (装 / "bin" / "jishi.exe").is_file() and (装 / "运行时.json").is_file()

    # ① 快捷方式式：bin\jishi.exe "app\应用.exe" 参数...
    r1 = _跑([装 / "bin" / "jishi.exe", 装 / "app" / "应用.exe", "甲", "乙 丙"], 装)
    assert r1.returncode == 0, (r1.stdout + r1.stderr)[:600]
    assert r1.stdout == "个数=2\n[甲]\n[乙 丙]\n", r1.stdout

    # ② 直接双击 app\应用.exe（cwd 在别处）
    r2 = _跑([装 / "app" / "应用.exe", "甲"], tmp_path)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[:600]
    assert r2.stdout == "个数=1\n[甲]\n", r2.stdout

    # ③ D23：卸载后 运行时.json 不残留（不在清单的 文件们 里，得单独删）
    码, 文 = _码跑([装 / "uninstall.exe", "--卸载", "--目标", 装, "--静默", "--语言", "zh"],
                 tmp_path, env=env)
    assert 码 == 0, 文[-400:]
    assert not (装 / "运行时.json").exists(), f"卸载后还留着 运行时.json：{list(装.iterdir())}"


@需要原生
def test_自带运行时单文件窗口_两条启动路都开窗(tmp_path):
    """D25 第二条启动路的真窗口验收：直接跑 `app\\窗应用.exe` 也要起页面。

    以前直接双击 `app\\应用.exe` 找不到上一级 `bin\\` 里的 wasm 素材（白窗口，
    连报错都没有）。这里解压便携包，分别用「直接双击」和「快捷方式式」起，
    两边都要看到页面报「页面到了」且进程不自己退。
    """
    if not (ROOT / "site" / "jishi_wasm.wasm").is_file():
        pytest.skip("还没构建 wasm 素材（tools/build_wasm.py）")
    引擎 = _真引擎目录(tmp_path)
    程序 = tmp_path / "程序"
    程序.mkdir()
    for 名 in ("计算器.jsh", "计算器.html"):
        shutil.copy2(ROOT / "examples" / "desktop" / 名, 程序 / 名)
    _造单文件(程序, (程序 / "计算器.jsh").read_text(encoding="utf-8"), "窗应用")

    名字 = f"m337窗{os.getpid()}"
    出 = tmp_path / "出"
    r = _跑([RS, "打包", 程序, "--目标", "桌面", "--自带运行时",
             "--引擎", 引擎, "--名字", 名字, "--版本", "1.0.0",
             "--出", 出, "--入口", "窗应用.exe", "--安静"], tmp_path, timeout=300)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]

    便携 = tmp_path / "便携"
    zipfile.ZipFile(出 / f"{名字}-1.0.0.zip").extractall(便携)
    assert (便携 / "app" / "窗应用.exe").is_file()
    assert (便携 / "bin" / "jishi_wasm.wasm").is_file()

    起法们 = [
        ("直接双击", [便携 / "app" / "窗应用.exe"]),
        ("快捷方式式", [便携 / "bin" / "jishi.exe", 便携 / "app" / "窗应用.exe"]),
    ]
    for 序, (叫法, 命令) in enumerate(起法们):
        日志 = tmp_path / f"跑{序}.log"
        with open(日志, "w", encoding="utf-8") as f:
            p = subprocess.Popen([str(x) for x in 命令], cwd=str(便携),
                                 stdout=f, stderr=subprocess.STDOUT,
                                 env={**os.environ, "JISHI_WINDOW_DEBUG": "1"})
        到了 = False
        for _ in range(60):
            time.sleep(0.5)
            if p.poll() is not None:
                break
            if "页面到了" in 日志.read_text(encoding="utf-8", errors="replace"):
                到了 = True
                break
        还开着 = p.poll() is None
        _杀进程树(p)
        文 = 日志.read_text(encoding="utf-8", errors="replace")
        assert 还开着, f"{叫法}：进程自己退了（窗口没起来）：{文[:800]}"
        assert 到了, f"{叫法}：页面没跑起来（白窗口）：{文[:800]}"


# ---------------------------------------------------------------------------
# 三、安装器（D24 记目录 / D19 PATH 档位）
# ---------------------------------------------------------------------------

def test_窗口找引擎认_bin_布局():
    """结构判据：`窗口` 找素材的候选目录里必须有「祖先的 `bin/`」。

    D25 的根因就是它没有 —— 直接跑 `app\\应用.exe` 时素材在上一级 `bin/`，
    只能靠候选目录里这一条。Rust 与 Python 两边都要有（真窗口在
    `test_自带运行时单文件窗口_两条启动路都开窗` 里验）。
    """
    rs = (ROOT / "rust" / "src" / "stdlib" / "window.rs").read_text(encoding="utf-8")
    段 = rs[rs.index("fn 找引擎()"):rs.index("fn 找引擎()") + 900]
    assert '上.join("bin")' in 段, "Rust 窗口找素材没认祖先的 bin/"

    py = (ROOT / "oracle" / "jishi" / "stdlib" / "窗口.py").read_text(encoding="utf-8")
    段2 = py[py.index("def _找引擎():"):py.index("def _找引擎():") + 900]
    assert '"bin"' in 段2, "Python 窗口找素材没认 bin/"


def test_窗口素材在自带运行时布局能找到(tmp_path):
    """D25 第二条启动路的**不开窗**版：`--窗口素材` 看素材被认到哪里。

    造一份 `--自带运行时` 的装好布局：`app/jishi.exe` + `bin/` 里两份素材。
    直接跑 `app/` 里的程序时，素材只在上一级 `bin/` —— 认不到就会报
    「找不到 wasm 引擎素材」（真窗口里就是白窗口）。素材挪走必须报错，
    证明这条判据不是在跑真实仓库的 `site/`。
    """
    装 = tmp_path / "装"
    (装 / "app").mkdir(parents=True)
    (装 / "bin").mkdir()
    app_exe = 装 / "app" / ("jishi.exe" if os.name == "nt" else "jishi")
    shutil.copy2(RS, app_exe)
    for 名 in 素材:
        (装 / "bin" / 名).write_bytes(b"// " + 名.encode())

    别处 = tmp_path / "别处"
    别处.mkdir()
    r = _跑([app_exe, "--窗口素材"], 别处)
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    assert os.path.normcase(r.stdout.strip()) == os.path.normcase(str(装 / "bin")), r.stdout

    # 素材挪走 ⇒ 认不到（说明上面那步确实是靠「祖先的 bin/」找到的）
    for 名 in 素材:
        (装 / "bin" / 名).unlink()
    r2 = _跑([app_exe, "--窗口素材"], 别处)
    assert r2.returncode != 0 and "找不到 wasm 引擎素材" in (r2.stdout + r2.stderr), \
        (r2.stdout + r2.stderr)[:400]


def test_python窗口找引擎认_bin_布局(tmp_path, monkeypatch):
    """Python 侧同一口径：程序在 `app/` 下、素材在上一级 `bin/` 时能找到。"""
    from oracle.jishi.stdlib import 窗口

    装 = tmp_path / "装"
    (装 / "app").mkdir(parents=True)
    (装 / "bin").mkdir()
    for 名 in 素材:
        (装 / "bin" / 名).write_bytes(b"// " + 名.encode())
    monkeypatch.setattr(窗口.sys, "executable", str(装 / "app" / "假python.exe"))
    找到 = 窗口._找引擎()
    assert os.path.normcase(找到) == os.path.normcase(str(装 / "bin")), 找到


def test_PATH按安装档位读写():
    """D19：加/减 PATH 必须跟着安装档走（每用户 HKCU；所有用户 HKLM 系统环境）。

    0.3.12 只给当前用户改 PATH；M288c 起 `path键(档)` 两档分开写。提权装
    「所有用户」要管理员令牌 —— 真机验证在 `docs/打包手工清单.md`，这里用
    结构判据钉住别被改回去。
    """
    src = (ROOT / "rust" / "src" / "bin" / "packstub.rs").read_text(encoding="utf-8")
    段 = src[src.index("fn path键(档: 形态::档)"):src.index("fn path键(档: 形态::档)") + 700]
    assert "reg::HKCU" in 段 and "reg::HKLM" in 段, 段
    assert r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment" in 段, 段
    assert "fn 加path(目录: &str, 档: 形态::档)" in src
    assert "fn 减path(目录: &str, 档: 形态::档)" in src
    # 调用点必须把「这次的档」传进去（不许写死每用户）
    assert "加path(&path目录, 档)" in src
    assert "减path(&目标.display().to_string(), 档)" in src


@只有win
def test_安装器记住自定义安装目录(tmp_path):
    """🔴 D24：`InstallLocation` 不能只写不读。

    装到自定义目录以后，升级包**不给 `--目标`** 时必须装回原处（向导默认值、
    静默安装、`--查看` 同一口径）—— 否则升级会默默装出第二份。
    """
    if not STUB.is_file():
        pytest.skip("没有 jishi-pack-stub（先 cargo build --release）")
    import winreg

    名字 = f"m337记{os.getpid()}"
    目录 = ROOT / "build" / f"m337装{os.getpid()}"
    默认 = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / 名字
    键 = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}"

    def 造(版本: str) -> Path:
        源 = tmp_path / f"源{版本}"
        源.mkdir(exist_ok=True)
        (源 / "程序.jsh").write_text(f'打印("{版本}")\n', encoding="utf-8", newline="\n")
        出 = tmp_path / f"出{版本}"
        码, 文 = _码跑([RS, "打包", 源, "--出", 出, "--名字", 名字, "--版本", 版本,
                     "--入口", "程序.jsh", "--目标", "安装包"], tmp_path, timeout=300)
        assert 码 == 0, 文[-600:]
        候 = sorted(出.glob("*setup*"))
        assert 候, f"没打出安装包：{文[-400:]}"
        return 候[0]

    def 读值(名: str):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 键) as k:
                return winreg.QueryValueEx(k, 名)[0]
        except FileNotFoundError:
            return None

    shutil.rmtree(目录, ignore_errors=True)
    shutil.rmtree(默认, ignore_errors=True)
    包1, 包2 = 造("1.0.0"), 造("2.0.0")
    try:
        # ① 装 v1 到自定义目录（真写注册表）
        码, 文 = _码跑([包1, "--目标", 目录, "--静默", "--语言", "zh"], tmp_path, timeout=300)
        assert 码 == 0, 文[-600:]
        装位置 = 读值("InstallLocation")
        assert 装位置 and os.path.normcase(str(Path(装位置))) == os.path.normcase(str(目录)), 装位置

        # ② `--查看` 不给 --目标 也认得原处
        码, 文 = _码跑([包2, "--查看", "--语言", "zh"], tmp_path)
        assert 码 == 0 and "已装：1.0.0" in 文, 文[-500:]
        assert os.path.normcase(str(目录)) in os.path.normcase(文), 文[-500:]

        # ③ 向导页面默认目录预填原处（D24 的界面那一半）
        码, 文 = _码跑([包2, "--打印页面", "--语言", "zh"], tmp_path)
        assert 码 == 0, 文[-400:]
        m = re.search(r'id="dir"[^>]*value="([^"]*)"', 文)
        assert m, "页面里找不到目录输入框"
        assert os.path.normcase(m.group(1)) == os.path.normcase(str(目录)), m.group(1)

        # ④ 升级**不给 --目标** → 装回原处，不产生第二份
        码, 文 = _码跑([包2, "--静默", "--语言", "zh"], tmp_path, timeout=300)
        assert 码 == 0, 文[-600:]
        新清单 = json.loads((目录 / "清单.json").read_text(encoding="utf-8"))
        assert 新清单["版本"] == "2.0.0", 新清单.get("版本")
        assert not 默认.exists(), "没给 --目标 升级却装到了默认目录（装出第二份）"
    finally:
        if (目录 / "uninstall.exe").is_file():
            _跑([目录 / "uninstall.exe", "--卸载", "--目标", 目录, "--静默", "--语言", "zh"],
                tmp_path, timeout=180)
        shutil.rmtree(目录, ignore_errors=True)
        shutil.rmtree(默认, ignore_errors=True)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, 键)
        except OSError:
            pass
