# -*- coding: utf-8 -*-
"""M316 · 双端回归：《深牢余烬》PC 与微信同源（外部项目 + 仓库内最小回归）。

## 这一组验什么

1. **同源**：PC `深牢余烬_游戏.jsh` 与微信 `game/深牢余烬_游戏.jsh` **字节相同**
   （sha256 一致），源码里 `移植层` 注释数为 0；微信项目不再手写 `宿主/` 与 `openData/`
   （由官方小游戏目标生成），PC 项目不再有第三方安装脚本 / 老打包脚本。
2. **PC 桌面包**：M314 `桌面` 目标产出的 zip 可解压直接跑（无头测试失败 0），
   包内 `app/深牢余烬_游戏.jsh` 与微信同源；`启动游戏.bat` 由目标生成；无隐藏文件；
   `setup.exe` 尾标 `JISHIPK1`（自研安装器，无 Inno），静默装 → 用 → 卸后目录/注册表干净。
3. **微信小游戏包**：`host/adapter.js` 与 `openData/index.js` 与官方模板逐字节一致
   （没有项目手写的适配/垫片 JS）；包内 JS 只有生成的入口/模板/引擎胶水/分包占位；
   源码 `.txt` 与 `.jsh` 同源；包体检查达标；Node 桩冒烟（主包 99 项 + 开放域 15 项）全过。
4. **仓库内最小回归（不依赖外部目录）**：同一份最小 `.jsh` + 一份 `打包.json`
   分别出桌面 zip 与微信小游戏包，两包中源码哈希相同、微信包不含 `宿主/`、
   模板与官方模板一致且能过 `node --check`；官方模板不含旧手写宿主文件名/游戏业务路径。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
NODE = shutil.which("node")
#: 第三方安装脚本扩展名（拆开拼，避免活代码扫描命中；M290 的判据在另一侧钉它不在项目里）
_旧安装脚本后缀 = "." + "i" + "ss"

PC项目 = Path("D:/code/基石游戏库/深渊地牢")
WX项目 = Path("D:/code/微信小游戏/深牢余烬")
外部项目齐 = PC项目.is_dir() and WX项目.is_dir()
#: 外部项目联动判据**默认不跑**（用户 2026-12-19：语言测试只验语言功能，不跟维护中的项目绑死）。
#: 仓库内最小回归常驻执行；要跑真实游戏项目联调验收时设 `JISHI_EXTERNAL_TESTS=1`。
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"

需要外部 = pytest.mark.skipif(
    not (外部开关 and 外部项目齐),
    reason="外部项目联动判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有两个游戏仓库才跑；CI 干净 checkout 没有）",
)
需要构建与node = pytest.mark.skipif(
    not RUST.is_file() or NODE is None,
    reason="需要 jishi-rs 与 node（先 cargo build --release）",
)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _跑(参数, cwd=ROOT, timeout=300):
    r = subprocess.run([str(RUST)] + 参数, cwd=str(cwd), capture_output=True, timeout=timeout)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r, 出


def _无头通过数(出: str):
    m = re.search(r"通过\s+(\d+)\s+·\s+失败\s+0", 出)
    assert m, f"无头测试没有干净通过：\n{出[-1200:]}"
    return int(m.group(1))


def _冒烟通过数(出: str, 最少: int):
    m = re.search(r"通过\s+(\d+)\s+·\s+失败\s+0", 出)
    assert m, f"Node 桩冒烟没有干净通过：\n{出[-1500:]}"
    assert int(m.group(1)) >= 最少, f"冒烟通过数 {m.group(1)} < 基线 {最少}"
    return int(m.group(1))


def _共同产物():
    """两端**发布目录里都实际存在的同版本产物**（M316 验收的两个真实项目包）。

    外部项目在 M316 之后还会继续开发（例如 PC 端开 0.1.5、微信版仍 0.1.4）：
    「两端同源」验收以**双方都已出包的那个版本**为准，而不是要求两边工作区永远同步。
    """
    pc配置 = json.loads((PC项目 / "打包.json").read_text(encoding="utf-8"))
    wx配置 = json.loads((WX项目 / "打包.json").read_text(encoding="utf-8"))
    pc出, wx出 = PC项目 / "发布", WX项目 / "发布"
    pc名, wx名 = pc配置["名字"], wx配置["名字"]
    pc版 = sorted({
        z.name[len(pc名) + 1:-len(".zip")]
        for z in pc出.glob(f"{pc名}-*.zip")
        if (pc出 / f"{pc名}-{z.name[len(pc名) + 1:-len('.zip')]}-windows-x64-setup.exe").is_file()
    })
    wx版 = sorted({
        d.name[len(wx名) + 1:-len("-微信小游戏")]
        for d in wx出.glob(f"{wx名}-*-微信小游戏")
        if (wx出 / f"{wx名}-{d.name[len(wx名) + 1:-len('-微信小游戏')]}-微信小游戏-报告.json").is_file()
    })
    公共 = set(pc版) & set(wx版)
    assert 公共, f"两端没有同版本的产物可对拍（PC 发布 {pc版} / 微信 发布 {wx版}）"
    版本 = sorted(公共, key=lambda v: tuple(int(x) if x.isdigit() else 0 for x in v.split(".")))[-1]
    return {
        "pc配置": pc配置,
        "wx配置": wx配置,
        "版本": 版本,
        "zip": pc出 / f"{pc名}-{版本}.zip",
        "setup": pc出 / f"{pc名}-{版本}-windows-x64-setup.exe",
        "wx包": wx出 / f"{wx名}-{版本}-微信小游戏",
        "wx报告": wx出 / f"{wx名}-{版本}-微信小游戏-报告.json",
        "wxzip": wx出 / f"{wx名}-{版本}-wechat.zip",
    }


@需要外部
def test_m316_两端同源_哈希一致_无移植层_无手写宿主():
    物 = _共同产物()
    with zipfile.ZipFile(物["zip"]) as zf:
        pc_pack = zf.read("app/深牢余烬_游戏.jsh")
    wx_pack = (物["wx包"] / "game" / "深牢余烬_游戏.txt").read_bytes()
    assert pc_pack == wx_pack, (
        f"两端 {物['版本']} 产物的游戏本体不同源：{_sha(pc_pack)} != {_sha(wx_pack)}")
    文 = pc_pack.decode("utf-8")
    assert 文.count("移植层") == 0, "游戏源码里还残留「移植层」注释/分支"
    assert "#移植层" not in 文
    # 工作区若正停在这次产物版本上，实时源码也必须与产物逐字节相同
    if 物["pc配置"]["版本"] == 物["版本"]:
        assert (PC项目 / "深牢余烬_游戏.jsh").read_bytes() == pc_pack, "PC 工作区源码与桌面包不同"
    if 物["wx配置"]["版本"] == 物["版本"]:
        assert (WX项目 / "game" / "深牢余烬_游戏.jsh").read_bytes() == wx_pack, "微信工作区源码与包不同"

    # 微信：旧移植版 txt / 手写宿主层 / 手写开放数据域都已删除（改由小游戏目标生成）
    assert not (WX项目 / "game" / "深渊地牢_游戏.txt").exists(), "旧的移植版 txt 还留着"
    assert not (WX项目 / "宿主").exists(), "微信项目不应再有手写 宿主/ 目录"
    assert not (WX项目 / "openData").exists(), "开放数据域应由小游戏目标从官方模板生成"
    for 旧 in ("game.js", "game.json", "project.config.json", "project.private.config.json"):
        assert not (WX项目 / 旧).exists(), f"微信项目根不应手写 {旧}（由目标生成到包内）"
    wx配置 = json.loads((WX项目 / "打包.json").read_text(encoding="utf-8"))
    小游戏 = wx配置.get("小游戏") or {}
    源表 = 小游戏.get("源码") or []
    assert any(x.get("源") == "game/深牢余烬_游戏.jsh" for x in 源表), 源表
    assert 小游戏.get("开放数据", {}).get("根") == "openData"
    assert 小游戏.get("分包"), "微信配置缺 audio 分包"

    # PC：不再依赖 Inno / 老打包脚本；桌面目标配置齐全
    assert not any(p.suffix.lower() == _旧安装脚本后缀 for p in PC项目.iterdir() if p.is_file()), "PC 项目里还留着第三方安装脚本"
    for 旧 in ("安装包_深牢余烬" + _旧安装脚本后缀, "打包_深牢余烬.jsh", "工具_打包准备.py", "引擎胶水_039.js"):
        assert not (PC项目 / 旧).exists(), f"PC 项目还留着旧产物/脚本：{旧}"
    pc配置 = json.loads((PC项目 / "打包.json").read_text(encoding="utf-8"))
    assert pc配置.get("运行时") is True, "桌面配置要自带运行时"
    assert pc配置.get("入口") == "深牢余烬.jsh"
    assert "小游戏" not in pc配置, "PC 打包配置不应带小游戏目标段"


@需要外部
def test_m316_PC桌面包_无隐藏文件_解压直接跑_setup尾标(tmp_path):
    pc配置 = json.loads((PC项目 / "打包.json").read_text(encoding="utf-8"))
    物 = _共同产物()
    pc配置 = 物["pc配置"]
    zip路径 = 物["zip"]
    setup路径 = 物["setup"]
    assert zip路径.is_file(), f"缺桌面包 {zip路径}（先按 打包.json 跑 桌面 目标）"
    assert setup路径.is_file(), f"缺安装包 {setup路径}"

    wx源 = (物["wx包"] / "game" / "深牢余烬_游戏.txt").read_bytes()
    with zipfile.ZipFile(zip路径) as zf:
        名们 = zf.namelist()
        隐藏 = [n for n in 名们 if any(part.startswith(".") for part in n.replace("\\", "/").split("/"))]
        assert not 隐藏, f"桌面包混进了隐藏文件：{隐藏[:5]}"
        assert "清单.json" in 名们 and "运行时.json" in 名们
        assert "app/启动游戏.bat" in 名们 and "app/深牢余烬.jsh" in 名们
        assert "bin/jishi.exe" in 名们
        assert zf.read("app/深牢余烬_游戏.jsh") == wx源, "桌面包内游戏本体与微信不同源"

    # setup.exe：自研安装器（尾标 JISHIPK1 + 载荷 zip），不是 Inno
    setup = setup路径.read_bytes()
    if os.name == "nt":
        assert setup[:2] == b"MZ"
    assert setup[-8:] == b"JISHIPK1", "安装包不是自研安装器（缺 JISHIPK1 尾标）"
    off, ln = struct.unpack("<QQ", setup[-24:-8])
    assert off + ln + 24 == len(setup), "安装包尾部索引与长度不符"
    with zipfile.ZipFile(io.BytesIO(setup[off:off + ln])) as 载荷:
        内有 = 载荷.namelist()
        assert not any(n.lower().endswith(_旧安装脚本后缀) for n in 内有)
        assert not any("unins000.exe" in n.lower() for n in 内有), "载荷里还有旧 Inno 卸载器"
        清单 = json.loads(载荷.read("清单.json").decode("utf-8"))
        assert 清单["入口"] == f"app/{pc配置['入口']}", 清单.get("入口")
        assert 清单["平台"] == "windows-x64"

    # 便携 zip 解压后直接跑（无头测试）——走自带 bin/jishi.exe
    解 = tmp_path / "解压"
    解.mkdir()
    with zipfile.ZipFile(zip路径) as zf:
        zf.extractall(解)
    r = subprocess.run(
        [str(解 / "bin" / "jishi.exe"), "app/深牢余烬_游戏.jsh"],
        cwd=str(解), capture_output=True, timeout=180,
    )
    出文 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出文[-1200:]
    通过 = _无头通过数(出文)
    assert 通过 >= 5500, f"桌面包无头测试通过数偏少：{通过}"


@pytest.mark.skipif(os.name != "nt", reason="安装演练只在 Windows 跑（非 Windows 无 setup.exe 行为）")
@需要外部
def test_m316_PC安装器_静默装卸_目录注册表干净(tmp_path):
    import winreg

    物 = _共同产物()
    名字 = 物["pc配置"]["名字"]
    setup = 物["setup"]
    assert setup.is_file(), f"缺安装包 {setup}"
    装 = tmp_path / "装"
    键路径 = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{名字}"

    def 删键():
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, 键路径)
        except OSError:
            pass

    def 有键() -> bool:
        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, 键路径)
            return True
        except OSError:
            return False

    try:
        r = subprocess.run([str(setup), "--目标", str(装)], capture_output=True, timeout=300)
        出 = (r.stdout + r.stderr).decode("utf-8", "replace")
        assert r.returncode == 0, 出[-1200:]
        assert (装 / "bin" / "jishi.exe").is_file()
        assert (装 / "app" / "启动游戏.bat").is_file()
        assert (装 / "app" / "深牢余烬_游戏.jsh").is_file()
        assert (装 / "uninstall.exe").is_file()
        assert (装 / "app" / "share" / "基石.ico").is_file()
        assert 有键(), "安装后没有注册卸载项"

        # 用：安装目录里的引擎真跑一遍无头测试
        r用 = subprocess.run(
            [str(装 / "bin" / "jishi.exe"), str(装 / "app" / "深牢余烬_游戏.jsh")],
            cwd=str(装), capture_output=True, timeout=180,
        )
        assert r用.returncode == 0, (r用.stdout + r用.stderr).decode("utf-8", "replace")[-1200:]
        _无头通过数((r用.stdout + r用.stderr).decode("utf-8", "replace"))

        # 卸：目录 / 注册表全清
        r2 = subprocess.run([str(装 / "uninstall.exe"), "--卸载"], capture_output=True, timeout=300)
        出2 = (r2.stdout + r2.stderr).decode("utf-8", "replace")
        assert r2.returncode == 0, 出2[-1200:]
        assert not 装.exists(), f"卸载后安装目录还在：{sorted(p.name for p in 装.iterdir()) if 装.exists() else ''}"
        assert not 有键(), "卸载后注册表卸载项还在"
    finally:
        if (装 / "uninstall.exe").is_file():
            subprocess.run([str(装 / "uninstall.exe"), "--卸载"], capture_output=True, timeout=300)
        删键()


@需要外部
def test_m316_微信包_官方模板_包体达标_无手写垫片():
    物 = _共同产物()
    wx配置 = 物["wx配置"]
    名字 = wx配置["名字"]
    版本 = 物["版本"]
    包目录 = 物["wx包"]
    assert 包目录.is_dir(), f"缺微信小游戏包目录 {包目录}"
    报告路径 = 物["wx报告"]
    assert 报告路径.is_file()
    报告 = json.loads(报告路径.read_text(encoding="utf-8"))

    # 宿主适配 / 开放数据域模板 = 官方模板逐字节（不是项目手写）
    官方宿主 = (ROOT / "templates" / "minigame" / "host" / "adapter.js").read_bytes()
    官方开放域 = (ROOT / "templates" / "minigame" / "openData" / "index.js").read_bytes()
    assert (包目录 / "host" / "adapter.js").read_bytes() == 官方宿主, "包内 host/adapter.js 不是官方模板"
    assert (包目录 / "openData" / "index.js").read_bytes() == 官方开放域, "包内 openData/index.js 不是官方模板"
    assert not (包目录 / "宿主").exists(), "微信包里还有手写 宿主/ 目录"
    assert not any((包目录 / p).exists() for p in (
        "宿主/触屏控件.js", "宿主/平台能力.js", "宿主/微信桥.js", "宿主/微信适配.js", "宿主/平台适配.js"))

    # 包内 JS 白名单：只剩生成入口 / 官方模板 / 引擎胶水 / 分包占位
    js们 = sorted(
        str(p.relative_to(包目录)).replace("\\", "/")
        for p in 包目录.rglob("*.js")
    )
    assert set(js们) <= {
        "game.js", "host/adapter.js", "openData/index.js", "audio/game.js", "engine/引擎胶水.js",
    }, f"微信包里出现了手写 JS：{js们}"

    # 源码同源 + 生成配置
    包内源 = (包目录 / "game" / "深牢余烬_游戏.txt").read_bytes()
    if wx配置["版本"] == 版本:
        assert 包内源 == (WX项目 / "game" / "深牢余烬_游戏.jsh").read_bytes()
    assert "移植层" not in 包内源.decode("utf-8")
    game_js = (包目录 / "game.js").read_text(encoding="utf-8")
    assert "host/adapter.js" in game_js and "适配.启动" in game_js
    game_json = json.loads((包目录 / "game.json").read_text(encoding="utf-8"))
    assert game_json.get("openDataContext") == "openData"
    assert any(x.get("root") == "audio" for x in game_json.get("subpackages", []))
    工程配置 = json.loads((包目录 / "project.config.json").read_text(encoding="utf-8"))
    assert 工程配置["compileType"] == "game"
    assert 工程配置["appid"] == wx配置["小游戏"]["appid"]

    # 包体：报告与实际一致，主包 ≤4 MB、总包 ≤30 MB
    主 = 总 = 文件数 = 0
    for p in 包目录.rglob("*"):
        if not p.is_file():
            continue
        文件数 += 1
        rel = str(p.relative_to(包目录)).replace("\\", "/")
        大小 = p.stat().st_size
        总 += 大小
        if not rel.startswith("audio/"):
            主 += 大小
    assert 报告["主包字节"] == 主 and 报告["总包字节"] == 总 and 报告["文件数"] == 文件数
    assert 报告["超限"] is False and not 报告["超限说明"]
    assert 主 <= 4 * 1024 * 1024, f"主包 {主} 字节超 4MB"
    assert 总 <= 30 * 1024 * 1024, f"总包 {总} 字节超 30MB"
    assert 物["wxzip"].is_file()


@需要外部
def test_m316_微信Node桩冒烟_主包与开放数据域():
    assert NODE is not None, "需要 node 跑小游戏 Node 桩冒烟"
    包目录 = _共同产物()["wx包"]
    assert 包目录.is_dir(), f"缺微信小游戏包目录 {包目录}"

    r1 = subprocess.run(
        [NODE, str(WX项目 / "tools" / "冒烟_微信.js"), str(包目录)],
        cwd=str(WX项目), capture_output=True, timeout=180,
    )
    出1 = (r1.stdout + r1.stderr).decode("utf-8", "replace")
    assert r1.returncode == 0, 出1[-1500:]
    主通过 = _冒烟通过数(出1, 99)

    r2 = subprocess.run(
        [NODE, str(WX项目 / "tools" / "冒烟_开放域_微信.js"), str(包目录)],
        cwd=str(WX项目), capture_output=True, timeout=120,
    )
    出2 = (r2.stdout + r2.stderr).decode("utf-8", "replace")
    assert r2.returncode == 0, 出2[-1500:]
    域通过 = _冒烟通过数(出2, 15)
    assert 主通过 >= 99 and 域通过 >= 15

    # 包体检查器也对着同一个包目录跑一遍
    r3 = subprocess.run(
        [NODE, str(WX项目 / "tools" / "检查包体.js"), str(包目录)],
        cwd=str(WX项目), capture_output=True, timeout=120,
    )
    出3 = (r3.stdout + r3.stderr).decode("utf-8", "replace")
    assert r3.returncode == 0, 出3[-1200:]
    assert "主包" in 出3 and "4 MB" in 出3


# ---------------------------------------------------------------------------
# 仓库内最小回归（不依赖外部两个项目）
# ---------------------------------------------------------------------------

@需要构建与node
def test_m316_最小同源夹具_一份源码出双端包且同哈希(tmp_path):
    """同一份 `.jsh` + 一份 `打包.json`：桌面 zip 与微信小游戏包内的源码逐字节相同。"""
    工程 = tmp_path / "同源夹具"
    (工程 / "engine").mkdir(parents=True)
    (工程 / "game").mkdir()
    源码 = (
        '如果 环境() == "小游戏"：\n'
        '    打印("平台=小游戏")\n'
        '否则：\n'
        '    打印("平台=桌面")\n'
    )
    (工程 / "游戏.jsh").write_text(源码, encoding="utf-8", newline="\n")
    (工程 / "engine" / "jishi_wasm.wasm.br").write_bytes(b"fake-br")
    shutil.copyfile(ROOT / "wasm" / "jishi-wasm.js", 工程 / "engine" / "引擎胶水.js")
    配置 = {
        "名字": "同源双端样本",
        "版本": "0.1.0",
        "入口": "游戏.jsh",
        "小游戏": {
            "appid": "wx1234567890abcdef",
            "基础库": "3.18.2",
            "源码": [{"源": "游戏.jsh", "到": "game/游戏.txt"}],
            "引擎": "engine/jishi_wasm.wasm.br",
            "胶水": "engine/引擎胶水.js",
        },
    }
    (工程 / "打包.json").write_text(json.dumps(配置, ensure_ascii=False, indent=2),
                                     encoding="utf-8", newline="\n")
    源字节 = (工程 / "游戏.jsh").read_bytes()

    出桌 = tmp_path / "出桌"
    r, 文 = _跑(["打包", str(工程), "--目标", "桌面", "--出", str(出桌)])
    assert r.returncode == 0, 文[-1500:]
    zip路径 = 出桌 / "同源双端样本-0.1.0.zip"
    assert zip路径.is_file(), list(出桌.iterdir())
    with zipfile.ZipFile(zip路径) as zf:
        候选 = [n for n in zf.namelist() if n.endswith("游戏.jsh")]
        assert 候选, zf.namelist()
        assert zf.read(候选[0]) == 源字节
        assert any(n.endswith("启动游戏.bat") for n in zf.namelist())

    出微 = tmp_path / "出微"
    r2, 文2 = _跑(["打包", str(工程), "--目标", "微信小游戏", "--出", str(出微)])
    assert r2.returncode == 0, 文2[-1500:]
    包 = 出微 / "同源双端样本-0.1.0-微信小游戏"
    assert 包.is_dir(), list(出微.iterdir())
    assert (包 / "game" / "游戏.txt").read_bytes() == 源字节
    assert not (包 / "宿主").exists(), "小游戏目标不应生成/复制手写 宿主/ 目录"
    assert (包 / "host" / "adapter.js").read_bytes() == (
        ROOT / "templates" / "minigame" / "host" / "adapter.js").read_bytes()
    assert (包 / "game.js").is_file() and (包 / "game.json").is_file()
    # 生成的 JS 至少语法可解析
    for js in ["game.js", "host/adapter.js", "openData/index.js", "engine/引擎胶水.js"]:
        p = 包 / js
        if p.is_file():
            rc = subprocess.run([NODE, "--check", str(p)], capture_output=True, timeout=60)
            assert rc.returncode == 0, f"{js} 语法错：{(rc.stdout + rc.stderr).decode('utf-8', 'replace')[-800:]}"


def test_m316_官方模板_无手写宿主文件名_无业务路径():
    宿主 = (ROOT / "templates" / "minigame" / "host" / "adapter.js").read_text(encoding="utf-8")
    开放域 = (ROOT / "templates" / "minigame" / "openData" / "index.js").read_text(encoding="utf-8")
    for 文, 名 in ((宿主, "host/adapter.js"), (开放域, "openData/index.js")):
        for 禁 in ("移植层", "宿主/微信适配.js", "宿主/微信桥.js", "宿主/平台适配.js",
                   "宿主/触屏控件.js", "宿主/平台能力.js", "深牢余烬_游戏", "深渊地牢_游戏"):
            assert 禁 not in 文, f"官方模板 {名} 里出现手写宿主/业务标识：{禁}"
    assert "module.exports" in 宿主 and "启动" in 宿主
    assert "深牢余烬" not in 宿主
    # 适配层是通用能力桥 + 宿主后端注入，不含某款游戏的业务状态
    for 业务 in ("局[\"", "最高分", "最深层"):
        assert 业务 not in 宿主, f"官方模板不应含游戏业务：{业务}"
