# -*- coding: utf-8 -*-
"""M314 · 开放打包 ②：小游戏目标（微信/抖音）、桌面目标、静态站点目标。

## 这一组验什么

1. **桌面目标**：`--目标 桌面` 一条命令出便携 zip + 自研 `setup.exe`（无 Inno）；
   入口探测（没给入口时找 `.jsh`）并生成 `启动游戏.bat`；`图标` → 包内 `share/基石.ico`
   供快捷方式 / DisplayIcon 使用；许可 / 组件 / 开始菜单组照旧写进清单；跨宿主清单一致。
2. **桌面安装演练（Windows）**：静默装到指定目录 → 文件 / 启动入口 / 卸载项图标 /
   开始菜单快捷方式指向可用入口 → 卸载后目录、注册表、快捷方式全清。
3. **微信小游戏目标主验收**：最小《深牢余烬》式样例一条命令产出
   `game.js / game.json / project.config.json / 源码.txt / .wasm.br / 胶水 /
   分包(game.js 占位) / 开放数据域模板 / 宿主适配模板`；包体检查（白名单扩展名、
   目录名 ASCII、主包 ≤4MB、总包 ≤30MB）与报告；zip 可被 `打包.校验` 通过；
   Node 桩按小游戏方式加载 `.wasm.br` 并真把源码跑起来。
4. **抖音小游戏 / 同项目双端**：`--目标 抖音小游戏`（或 `--平台 抖音`）产出结构正确
   的档案包（真机待人工清单如实标注）；同一份源码 + 配置同时出桌面与微信包互不污染。
5. **负例**：白名单扩展名、非 ASCII 目录名、缺开放数据域模板、缺源码/引擎、主包超限
   各有明确报错（不是静默丢弃）。
6. **站点目标**：`站点` 配置用 `站点.写站` 渲染（默认布局 / 指纹样式 / sitemap）后
   打成 `-web.zip`，也支持已构建目录；两宿主输出一致。
7. **文档与手工清单 / 边界**：打包规范 / 指南 / 工具链 / D167 / CHANGELOG / 路径图 /
   手工清单齐全；通用打包代码不调用第三方安装器编译器/模板。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
PY = Path(sys.executable)
NODE = shutil.which("node")

sys.path.insert(0, str(ROOT))

from oracle.jishi.stdlib import 打包 as 打包模块  # noqa: E402

需要构建 = pytest.mark.skipif(
    not RUST.is_file() or NODE is None,
    reason="需要 jishi-rs 与 node（先 cargo build --release）")

#: 与 packcmd 平台档案一致的白名单（测试侧独立复核）
_白名单_wechat = {
    "js", "json", "png", "jpg", "jpeg", "gif", "webp", "mp3", "wav", "ogg", "silk",
    "mp4", "wasm", "br", "txt", "atlas", "fnt", "ttf", "otf", "bin", "ico",
}
_白名单_douyin = {
    "js", "json", "png", "jpg", "jpeg", "gif", "webp", "mp3", "wav", "ogg",
    "mp4", "wasm", "br", "txt", "ttf", "otf", "bin", "ico",
}


def _跑(参数, cwd=ROOT, kind="rust", env=None, timeout=300):
    命令 = ([str(RUST)] if kind == "rust" else [str(PY), "-m", "oracle.jishi.cli"]) + 参数
    环境 = os.environ.copy()
    if env:
        环境.update(env)
    r = subprocess.run(命令, cwd=str(cwd), capture_output=True, timeout=timeout, env=环境)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r, 出


@pytest.fixture(scope="session")
def 引擎字节(tmp_path_factory):
    """把 `site/jishi_wasm.wasm` 压成 `.wasm.br`（一次会话只压一次；CI 会先建 wasm）。"""
    wasm = ROOT / "site" / "jishi_wasm.wasm"
    if not wasm.is_file() or NODE is None:
        pytest.skip("没有 site/jishi_wasm.wasm（先跑 python tools/build_wasm.py）或没有 node")
    出 = tmp_path_factory.mktemp("m314引擎") / "jishi_wasm.wasm.br"
    脚本 = (
        "const fs=require('fs'),z=require('zlib');"
        "const b=fs.readFileSync(process.argv[1]);"
        "process.stdout.write(z.brotliCompressSync(b,{params:{[z.constants.BROTLI_PARAM_QUALITY]:5}}));"
    )
    r = subprocess.run([NODE, "-e", 脚本, str(wasm)], capture_output=True, timeout=180)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-400:]
    出.write_bytes(r.stdout)
    return 出.read_bytes()


# ---------------------------------------------------------------------------
# 小游戏项目夹具 + 包体检查器
# ---------------------------------------------------------------------------

def _造小游戏项目(tmp_path, 引擎bytes, 带桌面=False, 改=None, 名="小游样本"):
    工程 = Path(tempfile.mkdtemp(dir=str(tmp_path), prefix="工程"))
    (工程 / "game").mkdir()
    (工程 / "assets").mkdir()
    (工程 / "audio").mkdir()
    (工程 / "engine").mkdir()
    (工程 / "模板" / "openData").mkdir(parents=True)
    (工程 / "game" / "游戏.jsh").write_text(
        '导入 宿主\n宿主.接入({"平台": "小游戏"})\n打印("小游戏引擎启动", 环境())\n',
        encoding="utf-8", newline="\n")
    (工程 / "assets" / "图.png").write_bytes(b"PNGDATA")
    (工程 / "audio" / "音效.wav").write_bytes(b"WAVDATA")
    (工程 / "engine" / "jishi_wasm.wasm.br").write_bytes(引擎bytes)
    shutil.copyfile(ROOT / "wasm" / "jishi-wasm.js", 工程 / "engine" / "引擎胶水.js")
    shutil.copyfile(ROOT / "templates" / "minigame" / "openData" / "index.js",
                    工程 / "模板" / "openData" / "index.js")
    配置 = {
        "名字": 名,
        "版本": "0.1.0",
        "小游戏": {
            "appid": "wx1234567890abcdef",
            "基础库": "3.0.0",
            "源码": ["game/游戏.jsh"],
            "引擎": "engine/jishi_wasm.wasm.br",
            "胶水": "engine/引擎胶水.js",
            "素材": [{"源": "assets", "到": "assets"}],
            "分包": [{"name": "audio", "root": "audio", "源": "audio"}],
            "开放数据": {"根": "openData", "模板": "模板/openData"},
        },
    }
    if 带桌面:
        (工程 / "应用.ico").write_bytes(b"ICO\x00\x01fake")
        (工程 / "许可.txt").write_text("MIT 许可\n", encoding="utf-8")
        配置.update({
            "图标": "应用.ico",
            "许可": "许可.txt",
            "开始菜单组": "样本组",
            "组件": [{"名字": "文档", "说明": "说明", "默认": True, "前缀": "docs"}],
        })
    if 改:
        改(工程, 配置)
    (工程 / "打包.json").write_text(json.dumps(配置, ensure_ascii=False, indent=2),
                                    encoding="utf-8", newline="\n")
    return 工程


def _查小游戏包(包目录: Path, 档案="wechat"):
    允许 = _白名单_wechat if 档案 == "wechat" else _白名单_douyin
    for 必 in ["game.js", "game.json", "project.config.json", "host/adapter.js",
              "engine/引擎胶水.js", "engine/jishi_wasm.wasm.br"]:
        assert (包目录 / 必).is_file(), f"缺 {必}"
    game_json = json.loads((包目录 / "game.json").read_text(encoding="utf-8"))
    assert game_json["deviceOrientation"] == "landscape"
    assert game_json.get("openDataContext") == "openData"
    subs = game_json.get("subpackages") or []
    assert any(x.get("name") == "audio" and x.get("root") == "audio" for x in subs), subs
    assert (包目录 / "audio" / "game.js").is_file(), "分包 root 缺 game.js 占位"
    assert (包目录 / "openData" / "index.js").is_file(), "缺开放数据域模板"
    pc = json.loads((包目录 / "project.config.json").read_text(encoding="utf-8"))
    assert pc["compileType"] == "game"
    assert pc["appid"] and pc["projectname"] and pc["libVersion"]
    assert "jishi 打包" in (包目录 / "game.js").read_text(encoding="utf-8")

    总 = 0
    主 = 0
    文件们 = []
    for dp, dns, fns in os.walk(包目录):
        for d in dns:
            assert d.isascii(), f"非 ASCII 目录名：{d}"
        for fn in sorted(fns):
            p = Path(dp) / fn
            rel = str(p.relative_to(包目录)).replace("\\", "/")
            扩 = p.suffix.lower().lstrip(".")
            assert 扩 in 允许, f"白名单外扩展名 .{扩}：{rel}"
            大小 = p.stat().st_size
            总 += 大小
            文件们.append((rel, 大小))
            if not rel.startswith("audio/"):
                主 += 大小
    assert 主 <= 4 * 1024 * 1024, f"主包 {主} 字节超 4MB"
    assert 总 <= 30 * 1024 * 1024, f"总包 {总} 字节超 30MB"
    return 主, 总, 文件们


_桩脚本 = r'''
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const 根 = process.cwd();
globalThis.wx = {
  getSystemInfoSync: () => ({ screenWidth: 844, screenHeight: 390, pixelRatio: 2 }),
  getFileSystemManager: () => ({
    readFileSync: (p, enc) => {
      const b = fs.readFileSync(path.join(根, String(p)));
      return enc ? b.toString('utf8') : b;
    },
  }),
};
globalThis.TTWebAssembly = {
  instantiate: async (p, imports) => {
    const 字节 = zlib.brotliDecompressSync(fs.readFileSync(path.join(根, String(p))));
    const r = await WebAssembly.instantiate(字节, imports);
    return r.instance || r;
  },
};
const 日志 = [];
const 原log = console.log;
console.log = (...a) => { 日志.push(a.join(' ')); 原log(...a); };
require(path.join(根, 'game.js'));
setTimeout(() => { console.log('RESULT:' + JSON.stringify(日志)); }, 900);
'''


def _node跑小游戏包(包目录: Path, tmp_path: Path):
    桩 = tmp_path / "小游戏桩.js"
    桩.write_text(_桩脚本, encoding="utf-8", newline="\n")
    r = subprocess.run([NODE, str(桩)], cwd=str(包目录), capture_output=True, timeout=60)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-1500:]
    行 = [ln for ln in 出.splitlines() if ln.startswith("RESULT:")]
    assert 行, f"Node 桩没跑到结果：\n{出[-1500:]}"
    return json.loads(行[-1][len("RESULT:"):])


# ---------------------------------------------------------------------------
# 一、桌面目标：zip + setup + 入口探测 + 图标 + 清单
# ---------------------------------------------------------------------------

@需要构建
def test_桌面目标_zip与安装包_入口探测_图标(tmp_path):
    工程 = tmp_path / "pc"
    工程.mkdir()
    (工程 / "游戏.jsh").write_text('打印("桌面示例")\n', encoding="utf-8", newline="\n")
    (工程 / "应用.ico").write_bytes(b"ICO\x00\x01fake")
    (工程 / "许可.txt").write_text("MIT\n", encoding="utf-8")
    (工程 / "打包.json").write_text(json.dumps({
        "名字": "桌面演示", "版本": "1.0.0", "图标": "应用.ico", "许可": "许可.txt",
        "开始菜单组": "演示组",
        "组件": [{"名字": "文档", "说明": "说明", "默认": True, "前缀": "docs"}],
    }, ensure_ascii=False), encoding="utf-8")

    出 = tmp_path / "出"
    r, 文 = _跑(["打包", str(工程), "--目标", "桌面", "--出", str(出)])
    assert r.returncode == 0, 文[-1500:]
    assert sorted(os.listdir(出)) == sorted([
        "桌面演示-1.0.0.zip", "桌面演示-1.0.0-windows-x64-setup.exe"]), os.listdir(出)
    z路径 = 出 / "桌面演示-1.0.0.zip"
    过 = 打包模块.校验(str(z路径))
    assert 过["通过"] is True, 过["问题们"]
    with zipfile.ZipFile(z路径) as zf:
        名们 = zf.namelist()
        assert "清单.json" in 名们 and "启动游戏.bat" in 名们
        assert "share/基石.ico" in 名们, "图标要进包 share/基石.ico（快捷方式/DisplayIcon 用）"
        assert "游戏.jsh" in 名们
        m = json.loads(zf.read("清单.json").decode("utf-8"))
        assert m["入口"] == "启动游戏.bat", m["入口"]
        assert m["许可"] == "许可.txt"
        assert m["开始菜单组"] == "演示组"
        assert m["组件"][0]["前缀"] == "docs/"
        bat = zf.read("启动游戏.bat").decode("utf-8")
        assert "游戏.jsh" in bat and "chcp 65001" in bat
        assert zf.read("share/基石.ico") == b"ICO\x00\x01fake"

    # setup.exe：尾部索引 + 载荷清单入口一致
    setup = (出 / "桌面演示-1.0.0-windows-x64-setup.exe").read_bytes()
    if os.name == "nt":
        assert setup[:2] == b"MZ"
    assert setup[-8:] == b"JISHIPK1"
    off, ln = struct.unpack("<QQ", setup[-24:-8])
    assert off + ln + 24 == len(setup)
    载荷 = zipfile.ZipFile(io.BytesIO(setup[off:off + ln]))
    m2 = json.loads(载荷.read("清单.json").decode("utf-8"))
    assert m2["入口"] == "启动游戏.bat" and m2["平台"] == "windows-x64"
    assert "share/基石.ico" in 载荷.namelist()

    # 显式入口（.exe）不生成 启动游戏.bat
    工程2 = tmp_path / "pc2"
    工程2.mkdir()
    (工程2 / "程序.exe").write_bytes(b"MZ fake")
    (工程2 / "打包.json").write_text(json.dumps({
        "名字": "桌面显式", "版本": "2.0.0", "入口": "程序.exe"}, ensure_ascii=False),
        encoding="utf-8")
    出2 = tmp_path / "出2"
    r2, 文2 = _跑(["打包", str(工程2), "--目标", "桌面", "--出", str(出2)])
    assert r2.returncode == 0, 文2[-1200:]
    with zipfile.ZipFile(出2 / "桌面显式-2.0.0.zip") as zf:
        assert "启动游戏.bat" not in zf.namelist()
        assert json.loads(zf.read("清单.json"))["入口"] == "程序.exe"

    # Python 参考实现：产物同名、清单逐字一致
    出py = tmp_path / "出py"
    r3, 文3 = _跑(["打包", str(工程), "--目标", "桌面", "--出", str(出py)], kind="py")
    assert r3.returncode == 0, 文3[-1500:]
    assert sorted(os.listdir(出py)) == sorted(os.listdir(出))
    with zipfile.ZipFile(出 / "桌面演示-1.0.0.zip") as a, \
            zipfile.ZipFile(出py / "桌面演示-1.0.0.zip") as b:
        assert a.read("清单.json") == b.read("清单.json")
        assert a.namelist() == b.namelist()


@pytest.mark.skipif(os.name != "nt", reason="安装演练只有 Windows 有（Linux/macOS 跑不到 setup.exe）")
@需要构建
def test_桌面安装演练_图标快捷方式静默装卸(tmp_path):
    import winreg

    名字 = "桌面演练自检"
    工程 = tmp_path / "pc"
    工程.mkdir()
    (工程 / "游戏.jsh").write_text('打印("演练")\n', encoding="utf-8", newline="\n")
    (工程 / "应用.ico").write_bytes(b"ICO\x00\x01fake")
    (工程 / "打包.json").write_text(json.dumps({
        "名字": 名字, "版本": "1.0.0", "图标": "应用.ico", "许可": "许可.txt",
        "开始菜单组": "演练组",
    }, ensure_ascii=False), encoding="utf-8")
    (工程 / "许可.txt").write_text("MIT\n", encoding="utf-8")
    出 = tmp_path / "出"
    r, 文 = _跑(["打包", str(工程), "--目标", "桌面", "--出", str(出)])
    assert r.returncode == 0, 文[-1200:]
    setup = 出 / f"{名字}-1.0.0-windows-x64-setup.exe"
    assert setup.is_file()

    装 = tmp_path / "装"
    lnk = (Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
           / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "演练组" / f"{名字}.lnk")

    def 删注册表():
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER,
                             rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}")
        except OSError:
            pass

    try:
        r1 = subprocess.run([str(setup), "--目标", str(装)], capture_output=True, timeout=300)
        出1 = (r1.stdout + r1.stderr).decode("utf-8", "replace")
        assert r1.returncode == 0, 出1[-800:]
        assert (装 / "启动游戏.bat").is_file(), sorted(p.name for p in 装.iterdir())
        assert (装 / "share" / "基石.ico").read_bytes() == b"ICO\x00\x01fake"
        assert (装 / "清单.json").is_file() and (装 / "uninstall.exe").is_file()
        # 注册表卸载项：DisplayIcon 指向包里的图标（不是白板）
        键 = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}")
        try:
            图标, _ = winreg.QueryValueEx(键, "DisplayIcon")
        finally:
            winreg.CloseKey(键)
        assert str(图标).lower().endswith("share\\基石.ico"), 图标
        # 快捷方式指向可用入口（启动游戏.bat）
        assert lnk.is_file(), f"没建开始菜单快捷方式：{lnk}"
        r2 = subprocess.run([str(setup), "--解析快捷方式", str(lnk)],
                            capture_output=True, timeout=120)
        读回 = (r2.stdout + r2.stderr).decode("utf-8", "replace")
        assert r2.returncode == 0, 读回[-400:]
        目标 = Path(读回.split("目标：")[-1].strip())
        assert 目标 == 装 / "启动游戏.bat", 读回
        # 卸载：目录 / 注册表 / 快捷方式全清
        r3 = subprocess.run([str(装 / "uninstall.exe"), "--卸载"],
                            capture_output=True, timeout=300)
        assert r3.returncode == 0, (r3.stdout + r3.stderr).decode("utf-8", "replace")[-600:]
        assert not 装.exists(), "卸载后目录还在"
        assert not lnk.exists(), "卸载后开始菜单快捷方式还在"
        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}")
            raise AssertionError("卸载项还在")
        except OSError:
            pass
    finally:
        删注册表()
        try:
            lnk.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 二、微信小游戏目标主验收（Node 桩 + 包体检查 + zip 校验）
# ---------------------------------------------------------------------------

@需要构建
def test_微信小游戏主验收_结构_包体_Node桩(tmp_path, 引擎字节):
    工程 = _造小游戏项目(tmp_path, 引擎字节)
    out = tmp_path / "出"
    r, 文 = _跑(["打包", str(工程), "--目标", "微信小游戏", "--出", str(out)])
    assert r.returncode == 0, 文[-2000:]
    包目录 = out / "小游样本-0.1.0-微信小游戏"
    assert 包目录.is_dir(), list(out.iterdir())
    assert (包目录 / "game/游戏.txt").read_text(encoding="utf-8") == \
        (工程 / "game/游戏.jsh").read_text(encoding="utf-8")
    主, 总, 文件们 = _查小游戏包(包目录, "wechat")
    assert 主 < 4 * 1024 * 1024 and 总 >= 主
    # 报告
    报 = json.loads((out / "小游样本-0.1.0-微信小游戏-报告.json").read_text(encoding="utf-8"))
    assert 报["平台"] == "微信小游戏" and 报["档案"] == "wechat"
    assert 报["主包字节"] == 主 and 报["总包字节"] == 总
    assert 报["分包们"]["audio"]["字节"] > 0
    assert 报["主包上限MB"] == 4 and 报["总包上限MB"] == 30 and 报["超限"] is False
    # zip 可被 打包.校验 通过，内容与目录一致
    z = out / "小游样本-0.1.0-wechat.zip"
    过 = 打包模块.校验(str(z))
    assert 过["通过"] is True, 过["问题们"]
    with zipfile.ZipFile(z) as zf:
        assert "game/游戏.txt" in zf.namelist() and "清单.json" in zf.namelist()
        assert json.loads(zf.read("清单.json"))["平台"] == "wechat"
    # Node 桩：按小游戏方式加载 .wasm.br 并跑起源码
    logs = _node跑小游戏包(包目录, tmp_path)
    assert any("小游戏引擎启动 小游戏" in ln for ln in logs), logs

    # Python 参考实现：结构 / zip 校验 / 清单一致
    outpy = tmp_path / "出py"
    r2, 文2 = _跑(["打包", str(工程), "--目标", "微信小游戏", "--出", str(outpy)], kind="py")
    assert r2.returncode == 0, 文2[-2000:]
    包py = outpy / "小游样本-0.1.0-微信小游戏"
    _查小游戏包(包py, "wechat")
    assert 打包模块.校验(str(outpy / "小游样本-0.1.0-wechat.zip"))["通过"] is True
    with zipfile.ZipFile(z) as a, zipfile.ZipFile(outpy / "小游样本-0.1.0-wechat.zip") as b:
        assert a.read("清单.json") == b.read("清单.json")


# ---------------------------------------------------------------------------
# 三、抖音档案 + 同项目双端产出互不污染
# ---------------------------------------------------------------------------

@需要构建
def test_抖音小游戏与同项目双端产出(tmp_path, 引擎字节):
    工程 = _造小游戏项目(tmp_path, 引擎字节, 带桌面=True, 名="双端样本")
    out = tmp_path / "双端出"
    r, 文 = _跑(["打包", str(工程), "--目标", "桌面,微信小游戏", "--出", str(out)])
    assert r.returncode == 0, 文[-2000:]
    名们 = sorted(os.listdir(out))
    for 必 in ["双端样本-0.1.0.zip", "双端样本-0.1.0-windows-x64-setup.exe",
              "双端样本-0.1.0-wechat.zip", "双端样本-0.1.0-微信小游戏",
              "双端样本-0.1.0-微信小游戏-报告.json"]:
        assert 必 in 名们, (必, 名们)
    # 桌面 zip 的清单与微信清单互不影响
    with zipfile.ZipFile(out / "双端样本-0.1.0.zip") as zf:
        assert json.loads(zf.read("清单.json"))["入口"] == "启动游戏.bat"
    _查小游戏包(out / "双端样本-0.1.0-微信小游戏", "wechat")
    assert 打包模块.校验(str(out / "双端样本-0.1.0-wechat.zip"))["通过"] is True

    # 抖音档案（目标别名 + --平台 覆盖两条路）
    for 参数, 出子 in [
        (["--目标", "抖音小游戏"], "抖音出1"),
        (["--目标", "微信小游戏", "--平台", "抖音"], "抖音出2"),
    ]:
        out2 = tmp_path / 出子
        r2, 文2 = _跑(["打包", str(工程)] + 参数 + ["--出", str(out2)])
        assert r2.returncode == 0, 文2[-1800:]
        目录 = out2 / "双端样本-0.1.0-抖音小游戏"
        _查小游戏包(目录, "douyin")
        assert "抖音小游戏" in (目录 / "game.js").read_text(encoding="utf-8")
        报 = json.loads((out2 / "双端样本-0.1.0-抖音小游戏-报告.json").read_text(encoding="utf-8"))
        assert 报["平台"] == "抖音小游戏" and 报["档案"] == "douyin"
        assert 打包模块.校验(str(out2 / "双端样本-0.1.0-douyin.zip"))["通过"] is True


# ---------------------------------------------------------------------------
# 四、小游戏负例：白名单 / ASCII 目录 / 缺模板 / 缺文件 / 超限
# ---------------------------------------------------------------------------

def _改动(改):
    def f(工程, 配置):
        改(工程, 配置)
    return f


@需要构建
@pytest.mark.parametrize("改名,改,期望", [
    ("白名单扩展名", _改动(lambda 工程, 配置: (工程 / "assets" / "可执行.exe").write_bytes(b"MZ")),
     ("白名单", ".exe")),
    ("非ASCII目录",
     _改动(lambda 工程, 配置: ((工程 / "assets" / "中文目录").mkdir(),
                               (工程 / "assets" / "中文目录" / "a.png").write_bytes(b"P"))),
     ("非 ASCII 目录名", "中文目录")),
    ("缺开放数据模板", _改动(lambda 工程, 配置: 配置["小游戏"]["开放数据"].__setitem__("模板", "没有这个模板")),
     ("找不到开放数据域模板", "没有这个模板")),
    ("缺源码", _改动(lambda 工程, 配置: (工程 / "game" / "游戏.jsh").unlink()),
     ("找不到小游戏源码", "game/游戏.jsh")),
    ("缺引擎", _改动(lambda 工程, 配置: (工程 / "engine" / "jishi_wasm.wasm.br").unlink()),
     ("找不到小游戏引擎", "jishi_wasm.wasm.br")),
    ("主包超限", _改动(lambda 工程, 配置: 配置["小游戏"].__setitem__("上限", {"主包": 0.001})),
     ("主包超限", "平台档案 wechat")),
])
def test_小游戏负例_各有明确报错(tmp_path, 引擎字节, 改名, 改, 期望):
    工程 = _造小游戏项目(tmp_path, 引擎字节, 改=改)
    out = tmp_path / "出"
    r, 文 = _跑(["打包", str(工程), "--目标", "微信小游戏", "--出", str(out)])
    assert r.returncode == 1, f"{改名} 应该失败：{文[-1200:]}"
    for 词 in 期望:
        assert 词 in 文, f"{改名} 报错缺「{词}」：{文[-1500:]}"
    # 失败不留半成品
    if out.exists():
        assert list(out.iterdir()) == [], list(out.iterdir())


@需要构建
def test_小游戏配置错误_平台与分包名(tmp_path, 引擎字节):
    def 坏分包(工程, 配置):
        配置["小游戏"]["分包"] = [{"name": "音频", "root": "audio", "源": "audio"}]

    r, 文 = _跑(["打包", str(_造小游戏项目(tmp_path, 引擎字节, 改=坏分包)),
                "--目标", "微信小游戏", "--出", str(tmp_path / "o1")])
    assert r.returncode == 1 and "ASCII" in 文 and "name" in 文, 文[-800:]

    def 坏平台(工程, 配置):
        配置["小游戏"]["平台"] = "不存在"

    r, 文 = _跑(["打包", str(_造小游戏项目(tmp_path, 引擎字节, 改=坏平台)),
                "--目标", "微信小游戏", "--出", str(tmp_path / "o2")])
    assert r.returncode == 1 and "不认识的小游戏平台" in 文, 文[-800:]

    # 跳过配置 → 缺「小游戏」配置明确报错
    工程 = tmp_path / "无配置"
    工程.mkdir()
    (工程 / "a.jsh").write_text("打印(1)\n", encoding="utf-8")
    (工程 / "打包.json").write_text('{"名字": "无配置"}', encoding="utf-8")
    r, 文 = _跑(["打包", str(工程), "--目标", "微信小游戏", "--出", str(tmp_path / "o3")])
    assert r.returncode == 1 and "「小游戏」配置" in 文, 文[-800:]


# ---------------------------------------------------------------------------
# 五、静态站点目标（复用 站点 模块）
# ---------------------------------------------------------------------------

@需要构建
def test_站点目标_渲染与目录模式_两宿主一致(tmp_path):
    工程 = tmp_path / "sitesrc"
    工程.mkdir()
    (工程 / "打包.json").write_text(json.dumps({
        "名字": "演示站", "版本": "0.2.0",
        "站点": {
            "布局": {"品牌": "演示站", "标题后缀": "演示站",
                     "导航项": [["index.html", "首页"], ["关于.html", "关于"]],
                     "脚注": "由基石生成"},
            "页": [
                {"路径": "index.html", "标题": "首页", "正文": "<h1>首页正文</h1>"},
                {"路径": "关于.html", "标题": "关于", "正文": "<h1>关于本站</h1>"},
            ],
        },
    }, ensure_ascii=False), encoding="utf-8")
    出 = tmp_path / "出"
    r, 文 = _跑(["打包", str(工程), "--目标", "站点", "--出", str(出)])
    assert r.returncode == 0, 文[-1500:]
    包 = 出 / "演示站-0.2.0-web.zip"
    assert 包.is_file()
    过 = 打包模块.校验(str(包))
    assert 过["通过"] is True, 过["问题们"]
    with zipfile.ZipFile(包) as zf:
        名们 = zf.namelist()
        assert "index.html" in 名们 and "关于.html" in 名们 and "sitemap.xml" in 名们
        assert any(n.startswith("style.") and n.endswith(".css") for n in 名们), 名们
        assert "首页正文" in zf.read("index.html").decode("utf-8")
        m = json.loads(zf.read("清单.json"))
        assert m["平台"] == "web" and m["入口"] == "index.html"
        rust内容 = {n: zf.read(n) for n in 名们}

    # Python 侧渲染逐字节一致（站点.写站 可复现）
    出py = tmp_path / "出py"
    r2, 文2 = _跑(["打包", str(工程), "--目标", "站点", "--出", str(出py)], kind="py")
    assert r2.returncode == 0, 文2[-1500:]
    with zipfile.ZipFile(出py / "演示站-0.2.0-web.zip") as zf:
        py内容 = {n: zf.read(n) for n in zf.namelist()}
    assert py内容 == rust内容

    # 已构建目录模式
    工程2 = tmp_path / "sites"
    工程2.mkdir()
    (工程2 / "站点").mkdir()
    (工程2 / "站点" / "index.html").write_text("<h1>手写站</h1>", encoding="utf-8")
    (工程2 / "打包.json").write_text(json.dumps({
        "名字": "手写站", "版本": "1.0.0",
        "站点": {"目录": "站点", "入口": "index.html"},
    }, ensure_ascii=False), encoding="utf-8")
    出2 = tmp_path / "出2"
    r3, 文3 = _跑(["打包", str(工程2), "--目标", "站点", "--出", str(出2)])
    assert r3.returncode == 0, 文3[-1200:]
    with zipfile.ZipFile(出2 / "手写站-1.0.0-web.zip") as zf:
        assert zf.read("index.html") == "<h1>手写站</h1>".encode("utf-8")

    # 没配置 → 明确报错
    工程3 = tmp_path / "nos"
    工程3.mkdir()
    (工程3 / "a.jsh").write_text("打印(1)\n", encoding="utf-8")
    (工程3 / "打包.json").write_text('{"名字": "无站点"}', encoding="utf-8")
    r4, 文4 = _跑(["打包", str(工程3), "--目标", "站点", "--出", str(tmp_path / "出3")])
    assert r4.returncode == 1 and "「站点」配置" in 文4, 文4[-800:]


# ---------------------------------------------------------------------------
# 六、文档、手工清单与边界
# ---------------------------------------------------------------------------

def test_文档与手工清单齐全_无第三方安装器调用():
    spec = (ROOT / "docs" / "打包规范.md").read_text(encoding="utf-8")
    for 词 in ["桌面", "微信小游戏", "抖音小游戏", "站点", "小游戏", "白名单",
               "ASCII", "开放数据", "4 MB", "30 MB", "宿主模板", "启动游戏.bat"]:
        assert 词 in spec, f"打包规范里缺：{词}"
    指南 = (ROOT / "docs" / "打包指南.md").read_text(encoding="utf-8")
    for 词 in ["桌面", "微信小游戏", "抖音小游戏", "站点", "小游戏", "启动游戏.bat"]:
        assert 词 in 指南, f"打包指南里缺：{词}"
    工具链 = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "微信小游戏" in 工具链 or "小游戏目标" in 工具链
    变更 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### M314" in 变更 and "微信小游戏" in 变更
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "D167 · M314" in 决策
    路径图 = (ROOT / "docs" / "路径图-平台与开放打包.md").read_text(encoding="utf-8")
    assert "M314" in 路径图 and "微信小游戏" in 路径图
    手工 = (ROOT / "docs" / "打包手工清单.md").read_text(encoding="utf-8")
    for 词 in ["微信开发者工具", "真机", "抖音", "待真机", "安装演练", "静默", "卸载"]:
        assert 词 in 手工, f"手工清单里缺：{词}"

    # 边界：通用打包不调用第三方安装器编译器/模板（只留旧开关报错与历史注释）
    编译器标记 = re.compile(r"\b" + "is" + r"cc(?:\.exe)?\b")
    模板后缀 = "." + "is" + "s"
    for p in [ROOT / "rust" / "src" / "packcmd.rs",
              ROOT / "oracle" / "jishi" / "packcmd.py"]:
        low = p.read_text(encoding="utf-8").lower()
        assert not 编译器标记.search(low), f"{p.relative_to(ROOT)} 里出现了第三方安装器编译器调用"
        assert 模板后缀 not in low, f"{p.relative_to(ROOT)} 里引用了第三方安装器模板"
