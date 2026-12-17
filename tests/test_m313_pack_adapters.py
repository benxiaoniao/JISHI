# -*- coding: utf-8 -*-
"""M313 · 开放打包契约：规范、目标适配器与第三方可扩展。

## 这一组验什么

1. **旧四产物金标准不变**：重构为「官方适配器」后，同引擎内四类产物的文件名、
   清单与字节与 M312（M290 之后）一致（Rust 侧 stored zip / tar.gz / `.app`
   逐文件哈希钉死；setup.exe 只验尾部索引与载荷）。
2. **自定义 `.jsh` 适配器**：仓库示例 `examples/pack/归档目标/` 能出专用布局包，
   `打包.校验` 通过、第三方只读 `清单.json` 也能校验；同引擎两次产物逐字节一致。
3. **外部命令适配器 + 本地注册**：`--适配器` / 环境变量 `JISHI_PACK_ADAPTERS`
   注册的外部 Python 命令（只用标准库、不导入打包代码）能产出可校验的包。
4. **协议守门**：越界写盘、修改源目录、结果路径逃逸、无清单产物、坏 zip、
   适配器失败 —— 一律拒绝且真正的 `--出` 不留半成品。
5. **第三方读者**：只按规范 §2.1 读 `清单.json` + 文件字节即可校验 /
   发现四类篡改（缺文件 / 大小 / 内容 / 多出）。
6. **文档与边界**：`docs/打包规范.md`、D166、CHANGELOG、路径图、工具链齐全；
   通用打包代码 / 规范 / 示例里不出现语言发行安装策略的字样。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
PY = Path(sys.executable)

sys.path.insert(0, str(ROOT))

from oracle.jishi.stdlib import 打包 as 打包模块  # noqa: E402


def _跑(参数, cwd, kind="rust", env=None):
    命令 = ([str(RUST)] if kind == "rust" else [str(PY), "-m", "oracle.jishi.cli"]) + 参数
    环境 = os.environ.copy()
    if env:
        环境.update(env)
    r = subprocess.run(命令, cwd=str(cwd), capture_output=True, timeout=300, env=环境)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    return r, 出


def _造源(tmp_path, 名="app"):
    源 = tmp_path / 名
    (源 / "bin").mkdir(parents=True)
    (源 / "share").mkdir()
    (源 / "bin" / "演示.exe").write_bytes(b"MZ fake")
    (源 / "share" / "读我.txt").write_text("用法：演示", encoding="utf-8")
    return 源


def _摘(目录: Path) -> dict:
    出 = {}
    for dp, _, fns in os.walk(目录):
        for fn in sorted(fns):
            p = Path(dp) / fn
            出[str(p.relative_to(目录)).replace("\\", "/")] = hashlib.sha256(p.read_bytes()).hexdigest()
    return dict(sorted(出.items()))


# ---------------------------------------------------------------------------
# 规范 §2.1 的独立实现：只读 zip 与 清单.json，不调用任何打包代码
# ---------------------------------------------------------------------------

def _独立校验(zip路径: Path):
    问题们 = []
    try:
        with zipfile.ZipFile(zip路径) as zf:
            names = zf.namelist()
            if "清单.json" not in names:
                return False, ["缺少 清单.json"]
            try:
                m = json.loads(zf.read("清单.json").decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return False, ["清单.json 读不出来"]
            应有 = {}
            for f in m.get("文件们", []):
                应有[str(f["路径"])] = f
            实测 = {}
            for n in names:
                if n == "清单.json" or n.endswith("/"):
                    continue
                实测[n] = zf.read(n)
            for 名, f in 应有.items():
                if 名 not in 实测:
                    问题们.append(f"缺文件：{名}")
                    continue
                data = 实测[名]
                if len(data) != f.get("大小"):
                    问题们.append(f"大小不对：{名}")
                elif hashlib.sha256(data).hexdigest() != f.get("sha256"):
                    问题们.append(f"内容不对：{名}")
            for 名 in sorted(实测):
                if 名 not in 应有:
                    问题们.append(f"清单外多出：{名}")
    except zipfile.BadZipFile:
        return False, ["打不开 zip"]
    return len(问题们) == 0, 问题们


# ---------------------------------------------------------------------------
# 一、旧四产物金标准（重构前后同引擎逐字节一致）
# ---------------------------------------------------------------------------

#: 重构（M312）前用同一固定样本跑出来的 Rust 产物哈希（stored zip / tar.gz / .app）
_金标准 = {
    "演示-1.0.0.zip": "335691c314942792908970a6d5cdb1b11a45276c417a4d8cdf61ec066c0830e4",
    "演示-1.0.0-linux-x64.tar.gz": "090f332277fbe5ea478696864481331c30738845dae397ab5844e4818d9be4fb",
    "演示-1.0.0-macos-arm64.tar.gz": "60ac3b9052faf16350ed5e2d3bb5b91a43d1e718f8f2a34f1dc2f9e85b081834",
    "演示.app/Contents/Info.plist": "a230d30f8631fb5a3e208b44f1f3e54d84a25a5b31d2766b3779d25d7f3d6005",
    "演示.app/Contents/MacOS/bin/演示.exe": "25b2d486f51a7d2d20b56f9b959b1aab4aa2e47ea5befa48d938f7d8e8fc8082",
    "演示.app/Contents/MacOS/share/读我.txt": "f4965e25432e1d3c8e20d8f47c33eb4a4aa1c0f3cee6dbba8722b383082b27c7",
    "演示.app/Contents/MacOS/清单.json": "346bd853826b0be67f7dbf68e28a8c4becb5c42bdf6dfd48f9e5481dc715bd7d",
    "演示.app/Contents/PkgInfo": "82502191c9484b04d685374f9879a0066069c49b8acae7a04b01d38d07e8eca0",
}


@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
def test_旧四产物_金标准不变(tmp_path):
    源 = _造源(tmp_path)
    参数 = ["打包", str(源), "--名字", "演示", "--版本", "1.0.0",
            "--入口", "bin/演示.exe", "--出", str(tmp_path / "出")]
    r, 文 = _跑(参数, ROOT)
    assert r.returncode == 0, 文[-1200:]
    out = tmp_path / "出"
    assert sorted(os.listdir(out)) == sorted([
        "演示-1.0.0.zip", "演示-1.0.0-windows-x64-setup.exe", "演示.app",
        "演示-1.0.0-macos-arm64.tar.gz", "演示-1.0.0-linux-x64.tar.gz"]), os.listdir(out)
    for 键 in ("便携", "安装包", "应用", "压缩包"):
        assert 键 in 文, 文[:500]
    摘 = _摘(out)
    for k, v in _金标准.items():
        assert 摘.get(k) == v, f"{k} 与金标准不一致（打包产物字节变了？）"
    # setup.exe：尾部索引在（哈希因存根二进制重编会变，不钉）
    setup = (out / "演示-1.0.0-windows-x64-setup.exe").read_bytes()
    assert setup[-8:] == b"JISHIPK1"
    assert len(setup) > 10000

    # Python 侧：文件名相同、.app 逐文件哈希与金标准一致、清单文本两端一致
    r2, 文2 = _跑(参数[:-1] + [str(tmp_path / "出_py")], ROOT, kind="py")
    assert r2.returncode == 0, 文2[-1200:]
    out_py = tmp_path / "出_py"
    assert sorted(os.listdir(out_py)) == sorted(os.listdir(out))
    for k in [k for k in _金标准 if k.startswith("演示.app/")]:
        assert hashlib.sha256((out_py / k).read_bytes()).hexdigest() == _金标准[k], k
    with zipfile.ZipFile(out / "演示-1.0.0.zip") as a, zipfile.ZipFile(out_py / "演示-1.0.0.zip") as b:
        assert a.read("清单.json") == b.read("清单.json")
        assert a.namelist() == b.namelist()


# ---------------------------------------------------------------------------
# 二、自定义 .jsh 适配器（仓库示例）+ 独立校验 + 可复现
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
def test_自定义jsh适配器_专用布局_校验_可复现(tmp_path):
    例子 = ROOT / "examples" / "pack" / "归档目标"
    assert (例子 / "打包.json").is_file()
    assert (例子 / "工具" / "归档目标.jsh").is_file()

    out1 = tmp_path / "出1"
    r, 文 = _跑(["打包", str(例子), "--目标", "归档", "--出", str(out1)], ROOT)
    assert r.returncode == 0, 文[-1500:]
    assert "归档" in 文 and "示例程序-1.0.0-归档.zip" in 文, 文
    名们 = sorted(os.listdir(out1))
    assert 名们 == ["示例程序-1.0.0-归档.zip"], 名们
    包 = out1 / "示例程序-1.0.0-归档.zip"

    # 第三方只读 清单.json 校验（不调用打包代码）
    过, 问题们 = _独立校验(包)
    assert 过, 问题们
    # 官方 打包.校验 也过
    r验 = 打包模块.校验(str(包))
    assert r验["通过"] is True, r验["问题们"]
    with zipfile.ZipFile(包) as zf:
        清单 = json.loads(zf.read("清单.json").decode("utf-8"))
        assert 清单["名字"] == "示例程序" and 清单["版本"] == "1.0.0"
        assert 清单["平台"] == "归档"
        assert 清单["入口"] == "程序/hello.jsh"
        names = zf.namelist()
        assert "程序/hello.jsh" in names, names
        assert any(n.startswith("程序/工具/") for n in names), names
        assert names[0] == "清单.json"
    清单文_rust = zipfile.ZipFile(包).read("清单.json")

    # 同引擎重复构建：产物逐字节一致
    out2 = tmp_path / "出2"
    r2, 文2 = _跑(["打包", str(例子), "--目标", "归档", "--出", str(out2)], ROOT)
    assert r2.returncode == 0, 文2[-1200:]
    assert (out1 / "示例程序-1.0.0-归档.zip").read_bytes() == \
        (out2 / "示例程序-1.0.0-归档.zip").read_bytes()

    # Python 侧同一示例也能跑，清单文本与 Rust 逐字一致
    out3 = tmp_path / "出3"
    r3, 文3 = _跑(["打包", str(例子), "--目标", "归档", "--出", str(out3)], ROOT, kind="py")
    assert r3.returncode == 0, 文3[-1500:]
    包3 = out3 / "示例程序-1.0.0-归档.zip"
    assert 包3.is_file()
    过3, 问题们3 = _独立校验(包3)
    assert 过3, 问题们3
    with zipfile.ZipFile(包3) as zf:
        assert zf.read("清单.json") == 清单文_rust


# ---------------------------------------------------------------------------
# 三、外部命令适配器 + 本地注册表（环境变量 / --适配器）
# ---------------------------------------------------------------------------

_外部适配器 = r'''
import hashlib, json, os, sys, zipfile

def 取值(参, 名):
    return 参[参.index(名) + 1]

参 = sys.argv[1:]
暂存 = 取值(参, "--暂存")
选项 = json.loads(open(取值(参, "--选项"), encoding="utf-8").read())
出 = 取值(参, "--出")
结果 = 取值(参, "--结果")

文件们 = []
for dp, dns, fns in os.walk(暂存):
    dns.sort()
    for fn in sorted(fns):
        全 = os.path.join(dp, fn)
        相对 = os.path.relpath(全, 暂存).replace(os.sep, "/")
        文件们.append((相对, open(全, "rb").read()))
文件们.sort(key=lambda x: x[0].encode("utf-8"))
m = {
    "名字": 选项["名字"], "版本": 选项["版本"], "平台": "外部", "入口": 选项["入口"],
    "文件数": len(文件们), "字节数": sum(len(d) for _, d in 文件们),
    "文件们": [{"路径": r, "大小": len(d), "sha256": hashlib.sha256(d).hexdigest()}
              for r, d in 文件们],
}
文件名 = "%s-%s-外部.zip" % (选项["名字"], 选项["版本"])
with zipfile.ZipFile(os.path.join(出, 文件名), "w", zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("清单.json", json.dumps(m, ensure_ascii=False, indent=2) + "\n")
    for r, d in 文件们:
        zf.writestr(r, d)
with open(结果, "w", encoding="utf-8") as f:
    json.dump({"产物": [文件名]}, f, ensure_ascii=False)
'''


@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
def test_外部命令适配器_本地注册表_第三方实现(tmp_path):
    工程 = tmp_path / "外部工程"
    工程.mkdir()
    (工程 / "hello.jsh").write_text('打印("外部目标")\n', encoding="utf-8", newline="\n")
    (工程 / "打包.json").write_text(json.dumps(
        {"名字": "外部演示", "版本": "0.2.0", "入口": "hello.jsh"}, ensure_ascii=False),
        encoding="utf-8")
    外部脚本 = tmp_path / "外部适配器.py"
    外部脚本.write_text(_外部适配器, encoding="utf-8", newline="\n")

    注册表 = tmp_path / "本地适配器.json"
    注册表.write_text(json.dumps(
        {"外部": {"命令": [str(PY), str(外部脚本)], "说明": "只用标准库的第三方适配器"}},
        ensure_ascii=False), encoding="utf-8")

    # 环境变量注册 → Rust 驱动
    out1 = tmp_path / "出1"
    r, 文 = _跑(["打包", str(工程), "--目标", "外部", "--出", str(out1)], ROOT,
               env={"JISHI_PACK_ADAPTERS": str(注册表)})
    assert r.returncode == 0, 文[-1500:]
    包 = out1 / "外部演示-0.2.0-外部.zip"
    assert 包.is_file(), os.listdir(out1)
    过, 问题们 = _独立校验(包)
    assert 过, 问题们
    assert 打包模块.校验(str(包))["通过"] is True
    with zipfile.ZipFile(包) as zf:
        清单 = json.loads(zf.read("清单.json").decode("utf-8"))
        assert 清单["平台"] == "外部" and 清单["文件数"] == 1
        assert 清单["文件们"][0]["路径"] == "hello.jsh"

    # --适配器 显式文件（注册另一个目标名）→ Python 驱动
    注册表2 = tmp_path / "本地适配器2.json"
    注册表2.write_text(json.dumps(
        {"外部副本": {"命令": [str(PY), str(外部脚本)]}}, ensure_ascii=False),
        encoding="utf-8")
    out2 = tmp_path / "出2"
    r2, 文2 = _跑(["打包", str(工程), "--目标", "外部副本", "--出", str(out2),
                  "--适配器", str(注册表2)], ROOT, kind="py")
    assert r2.returncode == 0, 文2[-1500:]
    assert (out2 / "外部演示-0.2.0-外部.zip").is_file()

    # 显式指定的注册表文件不存在 → 退出码 2 且说清楚
    r3, 文3 = _跑(["打包", str(工程), "--目标", "外部", "--适配器", str(tmp_path / "没有.json")],
                  ROOT)
    assert r3.returncode == 2 and "找不到适配器配置文件" in 文3, 文3


# ---------------------------------------------------------------------------
# 四、协议守门：越界 / 改源 / 逃逸 / 无清单 / 坏包 / 失败
# ---------------------------------------------------------------------------

_适配器模板 = r'''导入 系统
导入 文件
导入 路径
导入 json
导入 压缩

函数 参数值(参, 名)：
    令 i = 0
    当 i < 长度(参)：
        如果 参[i] == 名 与 i + 1 < 长度(参)：
            返回 参[i + 1]
        i = i + 1
    返回 ""

令 参 = 系统.参数()
令 暂存 = 参数值(参, "--暂存")
令 选项路径 = 参数值(参, "--选项")
令 出 = 参数值(参, "--出")
令 结果路径 = 参数值(参, "--结果")
{脚本}
'''


def _造适配器工程(tmp_path, 目标名, 脚本体):
    工程 = tmp_path / f"工程_{目标名}"
    (工程 / "工具").mkdir(parents=True)
    (工程 / "hello.jsh").write_text('打印("守卫")\n', encoding="utf-8", newline="\n")
    (工程 / "工具" / f"{目标名}.jsh").write_text(
        _适配器模板.replace("{脚本}", 脚本体), encoding="utf-8", newline="\n")
    (工程 / "打包.json").write_text(json.dumps({
        "名字": "守卫演示", "版本": "1.0.0", "入口": "hello.jsh",
        "适配器": {目标名: {"脚本": f"工具/{目标名}.jsh"}},
    }, ensure_ascii=False), encoding="utf-8")
    return 工程


@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
@pytest.mark.parametrize("目标名,脚本,期望", [
    ("越界",
     '文件.写文本(路径.连接(出, "..", "越界.txt"), "x")\n',
     "越界写盘"),
    ("改源",
     '令 选 = json.读文件(选项路径)\n文件.写文本(路径.连接(选["项目"], "源被改.txt"), "x")\n',
     "修改了源目录"),
    ("逃逸",
     'json.写文件(结果路径, {"产物": ["../逃逸.zip"]})\n',
     "不合法"),
    ("无清单",
     '文件.写文本(路径.连接(出, "说明.txt"), "x")\njson.写文件(结果路径, {"产物": ["说明.txt"]})\n',
     "无清单产物被拒"),
    ("坏包",
     '文件.写文本(路径.连接(出, "读我.txt"), "x")\n'
     '压缩.打包(路径.连接(出, "坏.zip"), 路径.连接(出, "读我.txt"))\n'
     'json.写文件(结果路径, {"产物": ["坏.zip"]})\n',
     "清单.json"),
    ("失败",
     '文件.写文本(路径.连接(出, "半成品.txt"), "只写了一半")\n令 炸 = 1 / 0\n',
     "失败（退出码"),
])
def test_协议守门_违规与失败被拒_不留半成品(tmp_path, 目标名, 脚本, 期望):
    工程 = _造适配器工程(tmp_path, 目标名, 脚本)
    原文件们 = sorted(str(p.relative_to(工程)) for p in 工程.rglob("*"))
    out = tmp_path / f"出_{目标名}"
    r, 文 = _跑(["打包", str(工程), "--目标", 目标名, "--出", str(out)], ROOT)
    assert r.returncode == 1, 文[-1200:]
    assert 期望 in 文, 文[-1200:]
    # 真正的 --出 里不落任何半成品
    if out.exists():
        assert list(out.iterdir()) == [], list(out.iterdir())
    if 目标名 != "改源":
        assert sorted(str(p.relative_to(工程)) for p in 工程.rglob("*")) == 原文件们
    else:
        # 改源被检测并拒绝；测试临时目录里的这次越界由测试自己清掉
        assert (工程 / "源被改.txt").exists()


# ---------------------------------------------------------------------------
# 五、配置错误与未知目标
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
def test_配置错误_保留内置目标_未知目标列出自定义(tmp_path):
    工程 = tmp_path / "配置"
    (工程 / "工具").mkdir(parents=True)
    (工程 / "hello.jsh").write_text('打印("x")\n', encoding="utf-8", newline="\n")
    (工程 / "工具" / "好.jsh").write_text("打印(1)\n", encoding="utf-8", newline="\n")

    # 重定义内置目标
    (工程 / "打包.json").write_text(json.dumps(
        {"名字": "配置演示", "入口": "hello.jsh",
         "适配器": {"便携": {"脚本": "工具/好.jsh"}}}, ensure_ascii=False), encoding="utf-8")
    r, 文 = _跑(["打包", str(工程), "--目标", "便携"], ROOT)
    assert r.returncode == 2 and "内置目标" in 文 and "重定义" in 文, 文

    # 描述不合法
    (工程 / "打包.json").write_text(json.dumps(
        {"名字": "配置演示", "入口": "hello.jsh",
         "适配器": {"坏": {"脚本": 123}}}, ensure_ascii=False), encoding="utf-8")
    r, 文 = _跑(["打包", str(工程), "--目标", "坏"], ROOT)
    assert r.returncode == 2 and "脚本" in 文 and "文本" in 文, 文

    # 未知目标：错误里列出内置 + 自定义
    (工程 / "打包.json").write_text(json.dumps(
        {"名字": "配置演示", "入口": "hello.jsh",
         "适配器": {"好": {"脚本": "工具/好.jsh"}}}, ensure_ascii=False), encoding="utf-8")
    r, 文 = _跑(["打包", str(工程), "--目标", "不存在"], ROOT)
    assert r.returncode == 2 and "不存在" in 文 and "认：" in 文, 文
    for 名 in ("便携", "安装包", "应用", "压缩包", "好"):
        assert 名 in 文, 文

    # 脚本跳项目目录（../ 到外面）→ 拒绝
    外 = tmp_path / "户外.jsh"
    外.write_text('json.写文件("x", {})\n', encoding="utf-8", newline="\n")
    (工程 / "打包.json").write_text(json.dumps(
        {"名字": "配置演示", "入口": "hello.jsh",
         "适配器": {"外": {"脚本": "../户外.jsh"}}}, ensure_ascii=False), encoding="utf-8")
    r, 文 = _跑(["打包", str(工程), "--目标", "外", "--出", str(tmp_path / "出")], ROOT)
    assert r.returncode == 1 and "不在项目目录" in 文, 文


# ---------------------------------------------------------------------------
# 六、第三方只看 清单.json 就能校验（四类篡改都红）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not RUST.is_file(), reason="没编 jishi-rs")
def test_第三方只读清单即可校验_四类篡改(tmp_path):
    源 = _造源(tmp_path)
    r, 文 = _跑(["打包", str(源), "--名字", "演示", "--版本", "1.0.0",
                "--入口", "bin/演示.exe", "--目标", "便携",
                "--出", str(tmp_path / "出")], ROOT)
    assert r.returncode == 0, 文[-800:]
    好包 = tmp_path / "出" / "演示-1.0.0.zip"
    assert _独立校验(好包) == (True, [])

    with zipfile.ZipFile(好包) as zf:
        条目 = {n: zf.read(n) for n in zf.namelist()}

    def 造(改):
        路径 = tmp_path / f"篡改_{改.__name__}.zip"
        新 = dict(条目)
        改(新)
        with zipfile.ZipFile(路径, "w") as zf:
            for n, d in 新.items():
                zf.writestr(n, d)
        return 路径

    def 缺文件(新):
        del 新["bin/演示.exe"]

    def 大小不对(新):
        新["share/读我.txt"] = "改了内容".encode("utf-8")

    def 内容不对(新):
        # 同长度不同字节
        d = bytearray(新["bin/演示.exe"])
        d[0] ^= 0xFF
        新["bin/演示.exe"] = bytes(d)

    def 多出文件(新):
        新["多余.txt"] = "不在清单里".encode("utf-8")

    for 改, 关键词 in [(缺文件, "缺文件"), (大小不对, "大小不对"),
                      (内容不对, "内容不对"), (多出文件, "清单外多出")]:
        坏 = 造(改)
        过, 问题们 = _独立校验(坏)
        assert not 过 and any(关键词 in p for p in 问题们), (改.__name__, 问题们)
        # 官方 打包.校验 与第三方读者结论一致
        assert 打包模块.校验(str(坏))["通过"] is False, 改.__name__

    # 没有 清单.json 的 zip：第三方与官方都判失败
    无清单 = tmp_path / "无清单.zip"
    with zipfile.ZipFile(无清单, "w") as zf:
        zf.writestr("a.txt", b"x")
    过, 问题们 = _独立校验(无清单)
    assert not 过 and any("清单.json" in p for p in 问题们)
    assert 打包模块.校验(str(无清单))["通过"] is False


# ---------------------------------------------------------------------------
# 七、文档与边界
# ---------------------------------------------------------------------------

def test_文档齐全_且不混入语言发行安装策略():
    spec = (ROOT / "docs" / "打包规范.md").read_text(encoding="utf-8")
    for 词 in ["规范版本：1", "打包.json", "清单.json", "适配器", "--暂存",
               "--清单", "--选项", "--出", "--结果", "无清单产物被拒",
               "第三方", "越界", "源目录", "确定性"]:
        assert 词 in spec, f"打包规范里缺：{词}"
    指南 = (ROOT / "docs" / "打包指南.md").read_text(encoding="utf-8")
    assert "docs/打包规范.md" in 指南 and "适配器" in 指南 and "归档" in 指南
    工具链 = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "打包规范" in 工具链 or "目标适配器" in 工具链
    变更 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### M313" in 变更 and "适配器" in 变更
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "D166 · M313" in 决策 and "打包规范" in 决策
    路径图 = (ROOT / "docs" / "路径图-平台与开放打包.md").read_text(encoding="utf-8")
    assert "M313" in 路径图 and "适配器" in 路径图

    # 边界：通用打包代码 / 规范 / 示例不写语言发行安装策略
    禁词 = ["自更新", "语言安装", "安装器目录", "jishi 自身安装"]
    检们 = [
        ROOT / "docs" / "打包规范.md",
        ROOT / "docs" / "打包指南.md",
        ROOT / "rust" / "src" / "packcmd.rs",
        ROOT / "oracle" / "jishi" / "packcmd.py",
        ROOT / "examples" / "pack" / "归档目标" / "工具" / "归档目标.jsh",
        ROOT / "examples" / "pack" / "README.md",
    ]
    for p in 检们:
        文 = p.read_text(encoding="utf-8")
        for 词 in 禁词:
            assert 词 not in 文, f"{p.relative_to(ROOT)} 里出现了语言发行策略字样「{词}」"
    文档 = 打包模块.__doc__ or ""
    for 词 in 禁词:
        assert 词 not in 文档, f"打包模块文档里出现了「{词}」"
    assert "docs/打包规范.md" in 文档

    # CLI 帮助把打包与语言安装分开：只讲打包选项与目标适配器
    if RUST.is_file():
        r = subprocess.run([str(RUST), "打包", "--help"], capture_output=True, timeout=60)
        帮助 = (r.stdout + r.stderr).decode("utf-8", "replace")
        assert r.returncode == 0
        for 词 in ["--目标", "--适配器", "内置目标", "便携", "安装包", "应用", "压缩包"]:
            assert 词 in 帮助, 帮助[:400]
        for 词 in 禁词:
            assert 词 not in 帮助, 帮助[:400]
