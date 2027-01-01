# -*- coding: utf-8 -*-
"""M377 · 发行形态：Linux headless / server 构建 + 安装器 / 打包小修（E 段第七站，无语法变更）。

判据照 `docs/路径图-0.4.x.md` §30.7 与 D234：

1. **headless / server 构建（--no-default-features --features jit）**：
   - 不编 `native-window`（不链接 WebKit / GTK；CI 在没装桌面库的干净 Ubuntu 上编 + ldd 核对）；
   - CLI / 脚本 / HTTP 服务 / 数据库 / 并发齐全（本文件真跑 headless 二进制的这些能力）；
   - `窗口.打开`（含 `原生:假`）明确中文报「这个构建没有窗口能力」；`窗口.*` 报「没有原生窗口能力」；
     `图形.准备` 报「这个平台没有画布」——不静默崩、不卡死；
   - `build_release.py --headless` 产 `jishi-<版本>-<平台>-headless.<zip|tar.gz>`：不带 wasm 素材 /
     桌面项 / WebView2Loader / 安装器，README 写明能力边界；CI 与 Release 工作流都有 headless 任务；
   - 发行说明写清「桌面包 vs headless 包」能力边界与体积账（本机 Windows 实测数字，Linux 实测由
     CI headless 任务记录）。
2. **安装器 / 打包小修复核（桌面营造 D19/D23/D24/D25）**：
   - M337 已修；本站用当前 0.4.2 引擎做一次**真装真启 → 自定义目录升级 → 卸载无残留**复核：
     `--自带运行时` + 单文件应用两种启动路（`bin/jishi app/应用.exe` 与直接跑 `app/应用.exe`）；
     升级不给 `--目标` 装回自定义目录（不产生第二份）；卸载后 `运行时.json` 与目录/卸载项干净；
   - PATH 策略文档（每用户/所有用户两档、`JISHI_NO_PATH`、默认不加）。

> 说明：headless 二进制默认找 `rust/target/headless/release/jishi-rs(.exe)`（本地已编）或
> `JISHI_HEADLESS_BIN`（CI headless 任务设）；常规 CI 测试 job 不编 headless 时这 4 项跳过，
> 由独立 headless job 真跑（见 `docs/测试跳过说明.md`）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, ".")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from conftest import ROOT, rust_exe_path  # noqa: E402

RS = rust_exe_path()
STUB = ROOT / "rust" / "target" / "release" / (
    "jishi-pack-stub.exe" if os.name == "nt" else "jishi-pack-stub")
只有win = pytest.mark.skipif(not sys.platform.startswith("win"),
                             reason="安装器真装/注册表/快捷方式只有 Windows 有")
# ⚠️ 不能全模块 skipif(not RS)：CI 的 headless 任务**不构建桌面版**（无桌面库），只编 headless；
#    前 4 项只依赖 headless 二进制（由 `_需headless` 找 JISHI_HEADLESS_BIN），必须真跑。


def _找headless() -> Path | None:
    env = os.environ.get("JISHI_HEADLESS_BIN", "").strip()
    cands = []
    if env:
        cands.append(Path(env))
    cands.append(ROOT / "rust" / "target" / "headless" / "release" /
                 ("jishi-rs.exe" if sys.platform.startswith("win") else "jishi-rs"))
    for c in cands:
        if c.is_file():
            return c
    return None


def _跑(args, cwd, env=None, timeout=180):
    e = dict(os.environ)
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        e.pop(k, None)
    if env:
        e.update(env)
    e.setdefault("PYTHONUTF8", "1")
    e.setdefault("JISHI_NO_GUI", "1")
    return subprocess.run([str(x) for x in args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=e)


def _需headless() -> Path:
    h = _找headless()
    if h is None:
        pytest.skip("没有 headless 构建（跑 `CARGO_TARGET_DIR=rust/target/headless cargo build "
                    "--release --locked --no-default-features --features jit` 或设 JISHI_HEADLESS_BIN）")
    return h


# ---------------------------------------------------------------------------
# 一、headless 能力：CLI / 脚本 / HTTP 服务 / 数据库 / 并发齐全
# ---------------------------------------------------------------------------

def test_headless_CLI脚本数据库并发齐全(tmp_path):
    """headless 包不是「砍到只剩打印」：脚本 / 数据库 / 并发 / 标准库都得在。"""
    h = _需headless()
    r0 = _跑([h, "--version"], tmp_path)
    assert r0.returncode == 0 and "基石 jishi" in r0.stdout, r0.stdout + r0.stderr
    源 = '''导入 数据库
导入 并发
导入 文件
导入 加密
导入 文本 为 文本库
导入 系统
文件.写文本("甲.txt", "你好")
文件.写文本("乙.txt", "世界")
打印(长度(并发.批量读(["甲.txt", "乙.txt"])))
打印(加密.摘要("abc", "sha256"))
令 库 = 数据库.打开("m.db")
数据库.建表(库, "账", ["名"])
数据库.插入(库, "账", {"名": "甲"})
打印(数据库.条数(库, "账"))
数据库.关闭(库)
打印(文本库.切片("你好世界", 1, 3))
令 d = {"a": 1, "b": 2}
打印(d.项目())
打印(长度(系统.系统名()) > 0)
'''
    f = tmp_path / "能力.jsh"
    f.write_text(源, encoding="utf-8", newline="\n")
    r = _跑([h, f], tmp_path)
    assert r.returncode == 0, f"headless 跑不通基础能力：\n{r.stdout}\n{r.stderr}"
    行 = r.stdout.strip().splitlines()
    assert 行[0] == "2"
    assert 行[1] == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert 行[2] == "1"
    assert 行[3] == "好世"
    assert 行[4] == "[['a', 1], ['b', 2]]"
    assert 行[5] == "真"


def test_headless_HTTP服务端可用(tmp_path):
    """干净服务器上的主用途：起 HTTP 服务、处理请求。"""
    h = _需headless()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    源 = f'''导入 HTTP服务端
令 端口 = {port}
函数 处理(请求):
    如果 请求["路径"] == "/ping":
        返回 HTTP服务端.构造响应(200, "pong", "text/plain; charset=utf-8")
    返回 HTTP服务端.构造响应(404, "无")
HTTP服务端.启动(端口, 处理)
'''
    f = tmp_path / "服务.jsh"
    f.write_text(源, encoding="utf-8", newline="\n")
    p = subprocess.Popen([str(h), str(f)], cwd=str(tmp_path), stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    就绪 = False
    try:
        截 = time.time() + 15
        while time.time() < 截:
            if p.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    就绪 = True
                    break
            except OSError:
                time.sleep(0.1)
        assert 就绪, f"headless HTTP 服务没起来：rc={p.poll()} out={p.stdout.read() if p.poll() is not None else ''} err={p.stderr.read() if p.poll() is not None else ''}"
        开 = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with 开.open(f"http://127.0.0.1:{port}/ping", timeout=10) as r:
            assert r.status == 200 and r.read().decode("utf-8") == "pong"
        with pytest.raises(urllib.error.HTTPError) as ei:
            开.open(f"http://127.0.0.1:{port}/nope", timeout=10)
        assert ei.value.code == 404
    finally:
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)


def test_headless_窗口图形能力明确中文报错(tmp_path):
    """不能静默崩 / 卡死：窗口 / 图形能力在 headless 构建下明确中文报错。"""
    h = _需headless()
    (tmp_path / "页.html").write_text("<h1>x</h1>", encoding="utf-8")
    cases = [
        ('导入 窗口\n窗口.打开({"页面":"页.html"})\n',
         ("这个构建没有窗口能力", "headless", "CLI / 脚本 / HTTP 服务 / 数据库 / 并发")),
        ('导入 窗口\n窗口.打开({"页面":"页.html","原生":假})\n',
         ("这个构建没有窗口能力", "headless", "要开窗请用桌面发行版")),
        ('导入 窗口\n窗口.设标题("x")\n', ("这个构建没有原生窗口能力", "窗口.设标题")),
        ('导入 窗口\n窗口.设托盘({})\n', ("这个构建没有原生窗口能力", "窗口.设托盘")),
        ('导入 窗口\n窗口.常驻(函数()：空, 100)\n', ("这个构建没有原生窗口能力", "窗口.常驻")),
        ('导入 图形\n图形.准备({})\n', ("这个平台没有画布", "图形")),
    ]
    for i, (源, 要们) in enumerate(cases):
        f = tmp_path / f"案{i}.jsh"
        f.write_text(源, encoding="utf-8", newline="\n")
        r = _跑([h, f], tmp_path, timeout=30)
        文 = r.stdout + r.stderr
        assert r.returncode == 1, f"case {i} 应明确报错退 1（不是静默/崩）：rc={r.returncode}\n{文}"
        for 要 in 要们:
            assert 要 in 文, f"case {i} 缺「{要}」：\n{文}"
        assert "panicked" not in 文 and "thread 'main'" not in 文, f"case {i} 崩了：\n{文}"


def test_headless_构建与包结构_文档体积账():
    """build_release --headless / CI / Release / 文档：单一结构 + 能力边界 + 体积账。"""
    import build_release as br

    args = br._make_parser().parse_args(["--headless"])
    assert args.headless is True
    assert br._make_parser().parse_args([]).headless is False
    src = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    for 要 in ("--no-default-features", '"--features", "jit"', "-headless",
               "jishi-wasm", "不带 wasm", "headless / server"):
        assert 要 in src, f"build_release.py 缺「{要}」"
    # 构建脚本名字/屏显
    assert "headless" in (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8")

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for 要 in ("headless:", "--no-default-features --features jit", "ldd", "webkit", "gtk",
               "headless 发行包冒烟"):
        assert 要 in ci, f"ci.yml 缺 headless 构建校验「{要}」"
    for 要 in ("headless:", "--headless", "ldd", "release-linux-x64-headless",
               "needs: [build, headless]"):
        assert 要 in rel, f"release.yml 缺 headless 发布项「{要}」"

    安装 = (ROOT / "docs" / "安装与升级.md").read_text(encoding="utf-8")
    for 要 in ("headless", "-headless", "窗口.打开", "不链接 WebKit", "体积", "jishi-release.json",
               "桌面版", "JISHI_NO_PATH", "无桌面库", "卸载无残留"):
        assert 要 in 安装, f"docs/安装与升级.md 缺「{要}」"
    指南 = (ROOT / "docs" / "打包指南.md").read_text(encoding="utf-8")
    for 要 in ("PATH 策略", "所有用户", "默认不加 PATH", "HKCU", "HKLM"):
        assert 要 in 指南, f"docs/打包指南.md 缺 PATH 策略「{要}」"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "headless" in readme and "-headless" in readme, "README 没写 headless 发行包"


# ---------------------------------------------------------------------------
# 二、安装器 / 打包小修复核：自带运行时真装真启 → 自定义目录升级 → 卸载无残留
# ---------------------------------------------------------------------------

素材 = ("jishi-wasm.js", "jishi_wasm.wasm")


def _造单文件(目录: Path, 源码: str, 名: str) -> Path:
    jsh = 目录 / f"{名}.jsh"
    jsh.write_text(源码, encoding="utf-8", newline="\n")
    exe = 目录 / f"{名}.exe"
    r = _跑([RS, "单文件", jsh, "-o", exe, "--覆盖"], 目录)
    assert r.returncode == 0, (r.stdout + r.stderr)[-600:]
    return exe


def _引擎目录(tmp: Path) -> Path:
    d = tmp / "引擎"
    d.mkdir(exist_ok=True)
    shutil.copy2(RS, d / "jishi.exe")
    for 名 in 素材:
        shutil.copy2(ROOT / "site" / 名, d / 名)
    dll = ROOT / "rust" / "target" / "release" / "WebView2Loader.dll"
    if dll.is_file():
        shutil.copy2(dll, d / "WebView2Loader.dll")
    return d


@只有win
def test_自带运行时真装真启_自定义目录升级单实例_卸载无残留(tmp_path):
    """D23/D24/D25 复核（当前引擎、真注册表、真装真启）：

    - `--自带运行时` + 单文件 exe：`bin\\jishi.exe app\\应用.exe` 与直接跑 `app\\应用.exe` 两条路都通；
    - 装到自定义目录 → 升级**不给 `--目标`** 装回原处（默认目录不出现第二份），`--查看`/向导预填原处；
    - 卸载后 `运行时.json` 不残留、安装目录与卸载项清干净。
    """
    if not RS.is_file():
        pytest.skip("没有 Rust 宿主（先 cargo build --release）")
    if not (ROOT / "site" / "jishi_wasm.wasm").is_file() or not STUB.is_file():
        pytest.skip("需要先构建 wasm 素材与 jishi-pack-stub")
    import winreg

    引擎 = _引擎目录(tmp_path)
    程序 = tmp_path / "程序"
    程序.mkdir()
    源 = ('导入 系统\n'
          '令 ps = 系统.参数()\n'
          '打印("参数=" + 文本(长度(ps)))\n'
          '遍历 p 在 ps：\n'
          '    打印("<" + p + ">")\n')
    _造单文件(程序, 源, "应用")

    名字 = f"m377复{os.getpid()}"
    出 = tmp_path / "出"
    安装 = tmp_path / "自定义安装目录"
    默认 = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / 名字
    键 = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}"

    def 打包(版本: str) -> Path:
        r = _跑([RS, "打包", 程序, "--目标", "桌面", "--自带运行时",
                "--引擎", 引擎, "--名字", 名字, "--版本", 版本,
                "--出", 出, "--入口", "应用.exe", "--安静"], tmp_path, timeout=300)
        assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
        候 = sorted(出.glob(f"{名字}-{版本}*setup*.exe"))
        assert 候, f"没打出 {版本} 安装包：{list(出.iterdir())}"
        return 候[0]

    def 卸载清理():
        if (安装 / "uninstall.exe").is_file():
            _跑([安装 / "uninstall.exe", "--卸载", "--目标", 安装, "--静默", "--语言", "zh"],
                tmp_path, timeout=180)
        shutil.rmtree(安装, ignore_errors=True)
        shutil.rmtree(默认, ignore_errors=True)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, 键)
        except OSError:
            pass

    try:
        shutil.rmtree(安装, ignore_errors=True)
        shutil.rmtree(默认, ignore_errors=True)
        包1 = 打包("1.0.0")
        包2 = 打包("2.0.0")

        # ① 真装 v1 到自定义目录（写注册表）
        r = _跑([包1, "--目标", 安装, "--静默", "--语言", "zh"], tmp_path, timeout=300)
        assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
        assert (安装 / "app" / "应用.exe").is_file()
        assert (安装 / "bin" / "jishi.exe").is_file()
        assert (安装 / "运行时.json").is_file()
        rt = json.loads((安装 / "运行时.json").read_text(encoding="utf-8"))
        assert rt["入口"] == "app/应用.exe" and rt["引擎"] == "bin/jishi.exe", rt
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 键) as k:
            loc = winreg.QueryValueEx(k, "InstallLocation")[0]
        assert os.path.normcase(str(Path(loc))) == os.path.normcase(str(安装)), loc

        # ② 两条启动路：快捷方式式 / 直接双击 app\应用.exe（cwd 在别处）
        r1 = _跑([安装 / "bin" / "jishi.exe", 安装 / "app" / "应用.exe", "甲", "乙 丙"], 安装)
        assert r1.returncode == 0 and r1.stdout == "参数=2\n<甲>\n<乙 丙>\n", r1.stdout + r1.stderr
        r2 = _跑([安装 / "app" / "应用.exe", "甲"], tmp_path)
        assert r2.returncode == 0 and r2.stdout == "参数=1\n<甲>\n", r2.stdout + r2.stderr

        # ③ D24：升级前 `--查看` 不给 --目标 认得原处；升级装回原处，默认目录不出现第二份
        r = _跑([包2, "--查看", "--语言", "zh"], tmp_path)
        assert r.returncode == 0 and "已装：1.0.0" in r.stdout, r.stdout + r.stderr
        assert os.path.normcase(str(安装)) in os.path.normcase(r.stdout), r.stdout
        r = _跑([包2, "--静默", "--语言", "zh"], tmp_path, timeout=300)
        assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
        清单 = json.loads((安装 / "清单.json").read_text(encoding="utf-8"))
        assert 清单["版本"] == "2.0.0", 清单.get("版本")
        assert not 默认.exists(), "不给 --目标 升级却装到默认目录（出现第二份）"
        r = _跑([包2, "--打印页面", "--语言", "zh"], tmp_path)
        assert r.returncode == 0, (r.stdout + r.stderr)[-400:]
        m = re.search(r'id="dir"[^>]*value="([^"]*)"', r.stdout)
        assert m and os.path.normcase(m.group(1)) == os.path.normcase(str(安装)), (m.group(1) if m else r.stdout[:400])

        # ④ D23：卸载后 运行时.json 不残留、目录与卸载项清干净
        r = _跑([安装 / "uninstall.exe", "--卸载", "--目标", 安装, "--静默", "--语言", "zh"],
                tmp_path, timeout=300)
        assert r.returncode == 0, (r.stdout + r.stderr)[-600:]
        assert not (安装 / "运行时.json").exists(), f"卸载后剩 运行时.json：{list(安装.iterdir()) if 安装.exists() else '（目录已删）'}"
        assert not 安装.exists(), f"卸载后目录还在：{list(安装.iterdir())}"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 键):
                残留 = True
        except FileNotFoundError:
            残留 = False
        assert not 残留, "卸载后注册表卸载项还在"
    finally:
        卸载清理()
