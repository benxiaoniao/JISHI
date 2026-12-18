# -*- coding: utf-8 -*-
"""`jishi 打包` —— 把一个目录打成**四类可交付产物**（M172）。

## 为什么要一条命令出四样

「打包」在不同平台上是四件不同的事：

| 类型 | 产物 | 谁认 |
|---|---|---|
| `便携` | `<名字>-<版本>.zip` | 哪儿都能解，解压即用 |
| `安装包` | `<名字>-<版本>-windows-x64-setup.exe` | Windows：双击装、应用设置里能卸 |
| `应用` | `<名字>.app/` + `<名字>-<版本>-macos-arm64.tar.gz` | macOS：`.app` 是**目录**，双击就开 |
| `压缩包` | `<名字>-<版本>-linux-x64.tar.gz`（内含 `install.sh`） | Linux：解开跑 `./install.sh` |

一句 `jishi 打包` 全出 —— 不是为了「四样显得全」，而是**同一个程序本来就该
在哪都能装上**。用户写完一个计算器，不该再去学四套打包工具。

## 三条规矩

1. **可复现**：同样的输入、两次打包，**字节完全相同**（沿用 `打包.生成` 那套：
   时间/顺序/权限全定死；tar.gz 的 gzip 头也 `mtime=0`、不留文件名）。
2. **产物名从清单来**：`名字`/`版本`/`平台` 都写在包里的 `清单.json` 上，
   产物名照着它取 —— 而不是命令行说一套、包里写另一套。
3. **不碰源目录**：中间包全在系统临时目录里做，最后只把成品拷进 `--出`。

## 配置

目录里放一个 `打包.json` 就不用每次敲参数（命令行优先）：

```json
{"名字": "记账", "版本": "1.0.0", "入口": "记账.exe"}
```

`打包.json` 与 `--出` 目录**不进包**（它们是打包的输入，不是程序的一部分）。

## M313：目标适配器（开放打包）

内置四类（便携 / 安装包 / 应用 / 压缩包）与自定义目标走同一套契约（见
`docs/打包规范.md`）：驱动先造「规范化暂存目录」+ 基线清单，适配器在临时
「候选出」里产出并声明产物，全部校验通过才落进真正的 `--出`。
自定义目标在 `打包.json` 的「适配器」或本地适配器文件里注册：可以是
项目里的 `.jsh` 脚本（`{"脚本": "工具/我的目标.jsh"}`），也可以是外部命令
（`{"命令": ["python", "工具/我的目标.py"]}`）。
"""

import gzip
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from .stdlib import 打包 as 打包模块
from .stdlib import 站点 as 站点模块

#: 默认四类产物（`--目标` 省略时全出；顺序 = 打印顺序）。
全部类型 = ("便携", "安装包", "应用", "压缩包")

#: 内置目标名（M314 增加 桌面 / 微信小游戏 / 抖音小游戏 / 站点）；不能被自定义适配器重定义。
内置类型 = ("便携", "安装包", "应用", "压缩包", "桌面", "微信小游戏", "抖音小游戏", "站点")

#: 各类型在清单里的「平台」值。**产物名与清单必须对得上**。
平台表 = {
    "便携": "",
    "安装包": "windows-x64",
    "应用": "macos-arm64",
    "压缩包": "linux-x64",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _fnv1a32(文本: str) -> str:
    """FNV-1a 32 位（与 `站点.资源指纹` 同一个算法）。

    `CFBundleIdentifier` 只认 ASCII 反向域名，而名字多半是中文 ⇒ 拿指纹当后缀，
    同一个名字两次得到同一个 id（别用随机数：那会让两次打包的 `Info.plist` 不同）。
    """
    h = 0x811C9DC5
    for b in 文本.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return "%08x" % h


def _收集(源: str, 排除) -> list:
    """列出要进包的文件（跳过 `--出` 与 `打包.json`）。返回 `(绝对路径列表)`。"""
    排除 = {os.path.normcase(os.path.abspath(p)) for p in 排除}
    出 = []
    for dirpath, dirnames, filenames in os.walk(源):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".")
            and os.path.normcase(os.path.abspath(os.path.join(dirpath, d))) not in 排除)
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            if os.path.normcase(os.path.abspath(full)) in 排除:
                continue
            if fn == "打包.json" and os.path.normcase(os.path.abspath(dirpath)) == \
                    os.path.normcase(os.path.abspath(源)):
                continue
            出.append(full)
    return 出


def _解析组件(文: str) -> list:
    """命令行简写 → `[{名字, 前缀, 默认}]`。

    `名[=前缀][@默认]`，逗号分隔；`默认` 写 `真/假` 或 `yes/no`。
    不写前缀 ⇒ 用与名字同名的目录（`文档` → `docs`？不行，中文名推不出目录名）。
    ⇒ **不写前缀就用名字本身**：`--组件 docs` 表示「`docs/` 这个目录可选」，
    名字与目录名同一个词，这是唯一不猜的写法。
    """
    出 = []
    for 段 in (文 or "").split(","):
        段 = 段.strip()
        if not 段:
            continue
        默认 = True
        if "@" in 段:
            段, 后 = 段.split("@", 1)
            默认 = 后.strip().lower() in ("真", "yes", "true", "1", "是")
        名, 前 = (段.split("=", 1) + [段])[:2] if "=" in 段 else (段, 段)
        名, 前 = 名.strip(), 前.strip()
        if not 名:
            continue
        出.append({"名字": 名, "前缀": 前 or 名, "默认": 默认})
    return 出


def _读配置(源: str) -> dict:
    路径 = os.path.join(源, "打包.json")
    if not os.path.isfile(路径):
        return {}
    try:
        with open(路径, "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f"错误：读不了「{路径}」：{e}") from None
    if not isinstance(d, dict):
        raise SystemExit(f"错误：「{路径}」要是一个字典")
    return d


# ---------------------------------------------------------------------------
# 三份「平台专属的文本」—— 两边命令行必须逐字相同
# ---------------------------------------------------------------------------

def 安装脚本(名字: str, 入口: str) -> str:
    """Linux 的 `install.sh`。

    ⚠️ **变量名一律 ASCII**：POSIX sh 的标识符不保证认非 ASCII，中文只放注释和
    提示里。这是「跨平台复刻」最容易栽的地方。
    """
    入口名 = os.path.basename(入口.replace("\\", "/")) if 入口 else ""
    if 入口:
        链 = f'''if ln -sf "$DEST/{入口}" "$PREFIX/bin/{入口名}" 2>/dev/null; then
  :
else
  # 有些文件系统不让建软链（FAT / 受限账号 / Windows 上的 sh）——
  # 那就退化成一个两行的启动脚本，效果一样。装不上比装歪了好。
  printf '#!/bin/sh\\nexec "%s" "$@"\\n' "$DEST/{入口}" > "$PREFIX/bin/{入口名}"
  chmod +x "$PREFIX/bin/{入口名}"
fi'''
    else:
        链 = 'echo "这个包没标「入口」，没有建命令"'
    return f"""#!/bin/sh
# 由 `jishi 打包` 生成 —— 把一个程序装到 $PREFIX/opt/{名字}，入口软链到 $PREFIX/bin。
#
#   ./install.sh                    装到 ~/.local
#   ./install.sh --前缀 /usr/local   装到别处（要写权限）
#   ./install.sh --卸载              卸掉（只删自己装的那份）
set -eu
PREFIX="${{JISHI_PREFIX:-$HOME/.local}}"
UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --前缀|--prefix) PREFIX="$2"; shift 2 ;;
    --卸载|--uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "看不懂这个参数：$1" >&2; exit 2 ;;
  esac
done
APP="{名字}"
HERE=$(cd "$(dirname "$0")" && pwd)
DEST="$PREFIX/opt/$APP"
if [ "$UNINSTALL" = 1 ]; then
  rm -f "$PREFIX/bin/{入口名}"
  rm -rf "$DEST"
  echo "已卸载：$DEST"
  exit 0
fi
mkdir -p "$DEST" "$PREFIX/bin"
for f in "$HERE"/*; do
  base=$(basename "$f")
  [ "$base" = "install.sh" ] && continue
  cp -R "$f" "$DEST/"
done
{链}
echo "已安装：$DEST"
"""


def 应用清单(名字: str, 版本: str, 入口: str) -> str:
    """macOS 的 `Contents/Info.plist`。

    `.app` 之所以「双击能开」，全靠这份 plist 里的 `CFBundleExecutable` 指向
    真正要跑的那个文件 —— 所以「入口」必须标，标不了就别出 `.app`。
    """
    可执行 = os.path.basename(入口.replace("\\", "/"))
    标识 = "cn.jishi." + _fnv1a32(名字)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleExecutable</key>
    <string>{可执行}</string>
    <key>CFBundleIdentifier</key>
    <string>{标识}</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>{名字}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>{版本}</string>
    <key>CFBundleVersion</key>
    <string>{版本}</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
"""


# ---------------------------------------------------------------------------
# tar.gz（可复现）
# ---------------------------------------------------------------------------

def _写tar_gz(目录: str, 顶层名: str, 输出: str) -> None:
    """把 `目录` 打成 `顶层名/...` 的 tar.gz。

    **三样定死**才不会漂：条目按名字排序 / mtime 全 0 / uid.gid 与 uname.gname 全空。
    gzip 头也定死（`mtime=0` 且 `filename=""`）—— 否则同一次打两遍，字节都不一样。
    """
    项们 = []
    for dirpath, dirnames, filenames in os.walk(目录):
        dirnames.sort()
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            相对 = os.path.relpath(full, 目录).replace(os.sep, "/")
            项们.append((相对, full))
    项们.sort(key=lambda x: x[0].encode("utf-8"))

    with open(输出, "wb") as 原始:
        with gzip.GzipFile(filename="", mode="wb", fileobj=原始, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                目录信息 = tarfile.TarInfo(顶层名)
                目录信息.type = tarfile.DIRTYPE
                目录信息.mode = 0o755
                目录信息.mtime = 0
                目录信息.uid = 目录信息.gid = 0
                目录信息.uname = 目录信息.gname = ""
                tf.addfile(目录信息)
                for 相对, full in 项们:
                    数据 = open(full, "rb").read()
                    信息 = tarfile.TarInfo(f"{顶层名}/{相对}")
                    信息.size = len(数据)
                    信息.mtime = 0
                    信息.uid = 信息.gid = 0
                    信息.uname = 信息.gname = ""
                    信息.mode = 0o755 if (相对.endswith(".sh")) else 0o644
                    tf.addfile(信息, io.BytesIO(数据))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _找存根() -> str:
    """`jishi-pack-stub` 在哪。

    顺序：装好的发行布局 → 开发时的 `rust/target/release/`。找不到就返回空，
    由调用方决定「提示跳过」还是「报错」。
    """
    名 = "jishi-pack-stub.exe" if os.name == "nt" else "jishi-pack-stub"
    候选 = [os.path.join(os.path.dirname(sys.executable), 名)]
    这里 = os.path.dirname(os.path.abspath(__file__))
    仓库 = os.path.abspath(os.path.join(这里, "..", ".."))
    候选.append(os.path.join(仓库, "rust", "target", "release", 名))
    for p in 候选:
        if os.path.isfile(p):
            return p
    return ""


def _解压到(zip路径: str, 目录: str) -> None:
    os.makedirs(目录, exist_ok=True)
    with zipfile.ZipFile(zip路径) as zf:
        for 名 in zf.namelist():
            if 名.endswith("/"):
                continue
            全 = os.path.join(目录, 名.replace("/", os.sep))
            os.makedirs(os.path.dirname(全) or 目录, exist_ok=True)
            with open(全, "wb") as f:
                f.write(zf.read(名))


# ---------------------------------------------------------------------------
# M290：第三方安装器这条路已经拆掉
# ---------------------------------------------------------------------------
#
# 0.3.x 有过两套安装器：一套自研，一套靠第三方安装器编译器把模板编成
# setup.exe 再塞进存根壳。两套并存只会「两套都不全」，M290 把第三方那条路
# 连模板 / 开关一起删了，只剩自研向导。
#
# 🔴 **读老包的能力保留**：历史版本里有第三方安装器产出的包（载荷里是
#    `__installer__.exe`、卸载器叫 `unins000.exe`）。`rust/src/bin/packstub.rs`
#    认这两种形态的代码不动 —— 那是「读旧安装」，不是「用那个安装器」。

#: 基名 —— 与存根版**同名**（升级/替换时不能变）。
def 安装包名(名字: str, 版本: str) -> str:
    return f"{名字}-{版本}-windows-x64-setup.exe"


# ---------------------------------------------------------------------------
# M313：目标适配器（开放打包契约；与 Rust `packcmd.rs` 同口径）
# ---------------------------------------------------------------------------

class _适配失败(Exception):
    """适配器 / 配置错误（CLI 打印 `错误：…` 后以退出码 1 结束）。"""


class _适配配置错(Exception):
    """配置错误（退出码 2）。"""


def _解析适配器表(表, 出处: str, 出: dict) -> None:
    if not isinstance(表, dict):
        raise _适配配置错(f"「{出处}」里的「适配器」要是一个对象（目标名 → 适配器描述）")
    for 原名, 描 in 表.items():
        名 = str(原名).strip()
        if not 名:
            raise _适配配置错(f"「{出处}」的「适配器」里有空的目标名")
        if 名 in 内置类型:
            raise _适配配置错(
                f"「{名}」是内置目标（{'、'.join(内置类型)}），不能在「{出处}」里重定义")
        if not isinstance(描, dict):
            raise _适配配置错(
                f"「{出处}」的适配器「{名}」要是一个对象（例如 {{\"脚本\": \"工具/我的目标.jsh\"}}）")
        脚本 = 描.get("脚本")
        if 脚本 is not None and not isinstance(脚本, str):
            raise _适配配置错(f"「{出处}」的适配器「{名}」的「脚本」要是一个文本（.jsh 相对路径）")
        命令 = 描.get("命令")
        if 命令 is not None:
            if not isinstance(命令, list) or not all(isinstance(x, str) for x in 命令):
                raise _适配配置错(
                    f"「{出处}」的适配器「{名}」的「命令」要是一个字符串列表（例如 [\"python\", \"工具/x.py\"]）")
        if 脚本 is not None and 命令 is not None:
            raise _适配配置错(f"「{出处}」的适配器「{名}」不能同时写「脚本」和「命令」")
        if 脚本 is not None:
            脚 = 脚本.strip()
            if not 脚:
                raise _适配配置错(
                    f"「{出处}」的适配器「{名}」要么写「脚本」（.jsh 相对路径），要么写「命令」（字符串列表）")
        elif 命令 is not None:
            if not 命令:
                raise _适配配置错(
                    f"「{出处}」的适配器「{名}」要么写「脚本」（.jsh 相对路径），要么写「命令」（字符串列表）")
            脚 = None
        else:
            raise _适配配置错(
                f"「{出处}」的适配器「{名}」要么写「脚本」（.jsh 相对路径），要么写「命令」（字符串列表）")
        出[名] = {"名字": 名, "脚本": 脚, "命令": 命令, "说明": str(描.get("说明") or "")}


def _读适配器文件(路径: str, 出: dict) -> None:
    try:
        with open(路径, "r", encoding="utf-8") as f:
            文 = f.read()
    except OSError as e:
        raise _适配配置错(f"读适配器配置「{路径}」失败：{e}") from None
    try:
        表 = json.loads(文)
    except ValueError as e:
        raise _适配配置错(f"适配器配置「{路径}」不是有效 JSON：{e}") from None
    if not isinstance(表, dict):
        raise _适配配置错(f"适配器配置「{路径}」要是一个对象（目标名 → 适配器描述）")
    _解析适配器表(表, 路径, 出)


def _默认本地适配器路径() -> str:
    home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
    if not home:
        return ""
    p = os.path.join(home, ".jishi-pack", "适配器.json")
    return p if os.path.isfile(p) else ""


def _造暂存(源: str, 文件们: list, 暂存: str) -> list:
    源规范 = os.path.abspath(源)
    出 = []
    for f in 文件们:
        相对 = os.path.relpath(f, 源规范)
        目标 = os.path.join(暂存, 相对)
        父 = os.path.dirname(目标)
        if 父:
            os.makedirs(父, exist_ok=True)
        try:
            shutil.copyfile(f, 目标)
        except OSError as e:
            raise _适配失败(f"复制「{f}」到暂存失败：{e}") from None
        出.append(目标)
    return 出


def _树快照(根: str) -> dict:
    出 = {}
    for dp, dns, fns in os.walk(根):
        dns.sort()
        for d in dns:
            p = os.path.join(dp, d)
            rel = os.path.relpath(p, 根).replace(os.sep, "/")
            出[rel] = (True, 0, 0)
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, 根).replace(os.sep, "/")
            try:
                st = os.stat(p)
                出[rel] = (False, st.st_size, st.st_mtime_ns)
            except OSError:
                pass
    return 出


def _快照差异(a: dict, b: dict):
    for k, va in a.items():
        if k not in b:
            return f"删除了「{k}」"
        if b[k] != va:
            return f"改动了「{k}」"
    for k in b:
        if k not in a:
            return f"新增了「{k}」"
    return None


def _写选项json(路径: str, 目标: str, 项目: str, 暂存: str, 清单: str,
                出: str, 结果: str, 名字: str, 显示名: str, 版本: str, 入口: str) -> None:
    对 = {
        "名字": 名字, "显示名": 显示名, "版本": 版本, "入口": 入口,
        "平台": "", "目标": 目标, "项目": 项目, "暂存": 暂存,
        "清单": 清单, "出": 出, "结果": 结果,
    }
    try:
        with open(路径, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(对, ensure_ascii=False, indent=2) + "\n")
    except OSError as e:
        raise _适配失败(f"写适配器选项失败：{e}") from None


def _跑自定义适配器(适配: dict, 源: str, 协议参: list, 工作: str) -> None:
    名 = 适配["名字"]
    if 适配["脚本"] is not None:
        相 = 适配["脚本"]
        if not 相 or os.path.isabs(相):
            raise _适配失败(f"适配器「{名}」的脚本要写项目目录里的相对路径：{相}")
        源规范 = os.path.realpath(源)
        规范 = os.path.realpath(os.path.join(源规范, 相))
        if not (规范 == 源规范 or 规范.startswith(源规范 + os.sep)):
            raise _适配失败(f"适配器「{名}」的脚本「{相}」不在项目目录里")
        if not os.path.isfile(规范):
            raise _适配失败(f"适配器「{名}」的脚本「{相}」找不到")
        if getattr(sys, "frozen", False):
            命令 = [sys.executable, 规范]
        else:
            命令 = [sys.executable, "-m", "oracle.jishi.cli", 规范]
        命令 = 命令 + list(协议参)
    else:
        命令们 = list(适配["命令"])
        程序 = 命令们[0]
        if not os.path.isabs(程序) and ("/" in 程序 or "\\" in 程序):
            程序 = os.path.join(源, 程序)
        命令 = [程序] + 命令们[1:] + list(协议参)
    try:
        r = subprocess.run(命令, cwd=工作, capture_output=True, timeout=600)
    except OSError as e:
        raise _适配失败(f"适配器「{名}」起动失败：{e}") from None
    if r.returncode != 0:
        错文 = r.stderr.decode("utf-8", "replace").strip() or r.stdout.decode("utf-8", "replace")
        摘 = 错文[:400]
        raise _适配失败(f"适配器「{名}」失败（退出码 {r.returncode}）：{摘}")


def _查越界写盘(工作根: str, 允许: tuple, 名: str) -> None:
    try:
        项们 = sorted(os.listdir(工作根))
    except OSError as e:
        raise _适配失败(f"读工作目录失败：{e}") from None
    多出 = [x for x in 项们 if x not in 允许]
    if 多出:
        raise _适配失败(
            f"适配器「{名}」越界写盘：在「--出」之外写了「{'、'.join(多出)}」—— 产物只能落在 --出 里")


def _规范化相对输出路径(p: str) -> str:
    s = str(p).strip().replace("\\", "/")
    if not s:
        raise _适配失败("路径是空的")
    if s.startswith("/") or ":" in s:
        raise _适配失败("必须是相对 --出 的路径（不能是绝对路径或带盘符）")
    for 段 in s.split("/"):
        if 段 == "" or 段 == "." or 段 == "..":
            raise _适配失败("不能包含「..」「.」或空路径段")
    return s


def _读适配器结果(名: str, 结果路径: str, 候选出: str) -> list:
    if not os.path.isfile(结果路径):
        raise _适配失败(
            f"适配器「{名}」没有写结果文件「{结果路径}」（要按协议用 --结果 写 {{\"产物\": [...]}}）")
    try:
        with open(结果路径, "r", encoding="utf-8") as f:
            文 = f.read()
    except OSError as e:
        raise _适配失败(f"读适配器结果失败：{e}") from None
    try:
        j = json.loads(文)
    except ValueError as e:
        raise _适配失败(f"适配器「{名}」的结果文件不是有效 JSON：{e}") from None
    if not isinstance(j, dict) or not isinstance(j.get("产物"), list):
        raise _适配失败(f"适配器「{名}」的结果要写成 {{\"产物\": [\"相对路径\", ...]}}")
    项们 = j["产物"]
    if not 项们:
        raise _适配失败(f"适配器「{名}」没有产出任何产物（「产物」是空的）")
    根规范 = os.path.realpath(候选出)
    出 = []
    通过包数 = 0
    for it in 项们:
        if isinstance(it, str):
            路径文, 类 = it, 名
        elif isinstance(it, dict):
            路径文 = it.get("路径")
            if not isinstance(路径文, str):
                raise _适配失败(f"适配器「{名}」的结果里有一条缺「路径」")
            类 = it.get("类") if isinstance(it.get("类"), str) else 名
        else:
            raise _适配失败(
                f"适配器「{名}」的结果里有一条不认识（要相对路径文本，或 {{\"路径\": ..., \"类\": ...}}）")
        try:
            相对 = _规范化相对输出路径(路径文)
        except _适配失败 as e:
            raise _适配失败(f"适配器「{名}」的产物路径「{路径文}」不合法：{e}") from None
        全 = os.path.join(候选出, 相对.replace("/", os.sep))
        if not os.path.exists(全):
            raise _适配失败(f"适配器「{名}」报告了产物「{相对}」，但「--出」里没有这个文件")
        实 = os.path.realpath(全)
        if not (实 == 根规范 or 实.startswith(根规范 + os.sep)):
            raise _适配失败(f"适配器「{名}」的产物「{相对}」跑到了「--出」之外")
        if os.path.isfile(全) and 相对.lower().endswith(".zip"):
            r = 打包模块.校验(全)
            if not r.get("通过"):
                问题们 = r.get("问题们") or []
                raise _适配失败(
                    f"适配器「{名}」的包「{相对}」没通过打包校验：{'；'.join(str(x) for x in 问题们)}")
            通过包数 += 1
        出.append((类, 相对, 全))
    if 通过包数 == 0:
        raise _适配失败(
            f"适配器「{名}」没有产出带「清单.json」的合法包（无清单产物被拒）—— 自定义目标至少要产出一个 打包.校验 能过的 zip 包")
    return 出


# ---------------------------------------------------------------------------
# M314：官方目标 —— 桌面 / 小游戏（微信·抖音）/ 站点
# ---------------------------------------------------------------------------

def _找源树路径(相对: str) -> str:
    env = (os.environ.get("JISHI_SRC") or "").strip()
    if env:
        p = os.path.join(env, 相对)
        if os.path.exists(p):
            return p
    仓库 = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    for 基 in (仓库,):
        p = os.path.join(基, 相对)
        if os.path.exists(p):
            return p
    return ""


def _探测桌面入口(暂存文件们: list, 暂存: str, 名字: str) -> str:
    候选 = []
    for f in 暂存文件们:
        相对 = os.path.relpath(f, 暂存).replace(os.sep, "/")
        if 相对.lower().endswith(".jsh"):
            候选.append(相对)
    候选.sort()
    if not 候选:
        raise _适配失败("「桌面」目标需要入口（--入口 或 打包.json 的「入口」），项目里也没找到 .jsh 可探测")
    优先 = f"{名字}.jsh"
    for c in 候选:
        if c.rsplit("/", 1)[-1] == 优先:
            return c
    if len(候选) == 1:
        return 候选[0]
    raise _适配失败(
        f"「桌面」目标没给入口，项目里有多个 .jsh：{'、'.join(候选)} —— 用 --入口 或 打包.json 的「入口」指定")


def _桌面启动脚本(入口: str) -> str:
    入口窗 = 入口.replace("/", "\\")
    return (
        "@echo off\r\nchcp 65001 >nul\r\ncd /d \"%~dp0\"\r\n"
        "if exist \"..\\bin\\jishi.exe\" (\r\n"
        f"  start \"\" /d \"%~dp0\" \"..\\bin\\jishi.exe\" \"{入口窗}\"\r\n"
        "  exit /b\r\n)\r\n"
        "if exist \"运行时\\bin\\jishi.exe\" (\r\n"
        f"  start \"\" /d \"%~dp0\" \"运行时\\bin\\jishi.exe\" \"{入口窗}\"\r\n"
        "  exit /b\r\n)\r\n"
        "where jishi >nul 2>nul\r\nif %errorlevel%==0 (\r\n"
        f"  start \"\" jishi \"{入口窗}\"\r\n  exit /b\r\n)\r\n"
        "echo 没找到基石运行时 —— 请用 --自带运行时 打包，或先安装 jishi。\r\npause\r\n"
    )


def _小游戏允许(档案: str) -> tuple:
    if 档案 == "douyin":
        return ("js", "json", "png", "jpg", "jpeg", "gif", "webp", "mp3", "wav", "ogg",
                "mp4", "wasm", "br", "txt", "ttf", "otf", "bin", "ico")
    return ("js", "json", "png", "jpg", "jpeg", "gif", "webp", "mp3", "wav", "ogg",
            "silk", "mp4", "wasm", "br", "txt", "atlas", "fnt", "ttf", "otf",
            "bin", "ico")


def _查小游戏目录(相对: str, 档案: str, 谁: str) -> str:
    try:
        相 = _规范化相对输出路径(相对)
    except _适配失败 as e:
        raise _适配失败(f"小游戏{谁}目录「{相对}」不合法：{e}") from None
    for seg in 相.split("/"):
        if not seg.isascii():
            raise _适配失败(
                f"小游戏不允许非 ASCII 目录名：{谁}「{相对}」（段「{seg}」）—— 平台档案 {档案}")
    return 相


def _查小游戏路径(相对: str, 档案: str, 谁: str) -> str:
    try:
        相 = _规范化相对输出路径(相对)
    except _适配失败 as e:
        raise _适配失败(f"小游戏{谁}「{相对}」不合法：{e}") from None
    段们 = 相.split("/")
    for seg in 段们[:-1]:
        if not seg.isascii():
            raise _适配失败(
                f"小游戏不允许非 ASCII 目录名：{谁}「{相}」（段「{seg}」）—— 平台档案 {档案}")
    名 = 段们[-1]
    扩 = 名.rsplit(".", 1)[1].lower() if "." in 名 else ""
    if 扩 not in _小游戏允许(档案):
        raise _适配失败(
            f"小游戏白名单不许扩展名「{'.' + 扩 if 扩 else '（无扩展名）'}」：{谁}「{相}」（平台档案 {档案}）—— 不是静默丢弃，构建时报错")
    return 相


def _小游戏拷文件(暂存: str, 源相对: str, 目标相对: str, 布局: str, 档案: str, 谁: str) -> str:
    源根 = os.path.join(暂存, 源相对.replace("/", os.sep))
    if not os.path.isfile(源根):
        raise _适配失败(f"找不到小游戏{谁}「{源相对}」")
    目标 = _查小游戏路径(目标相对, 档案, 谁)
    全 = os.path.join(布局, 目标.replace("/", os.sep))
    父 = os.path.dirname(全)
    if 父:
        os.makedirs(父, exist_ok=True)
    try:
        shutil.copyfile(源根, 全)
    except OSError as e:
        raise _适配失败(f"复制小游戏{谁}「{源相对}」失败：{e}") from None
    return 目标


def _小游戏拷树(暂存: str, 源目录相对: str, 目标目录相对: str, 布局: str, 档案: str, 谁: str) -> list:
    源根 = os.path.join(暂存, 源目录相对.replace("/", os.sep))
    if not os.path.isdir(源根):
        raise _适配失败(f"找不到小游戏{谁}目录「{源目录相对}」")
    目标根 = _查小游戏目录(目标目录相对, 档案, 谁)
    出 = []

    def 走(当前, 前缀):
        for 名 in sorted(os.listdir(当前)):
            if 名.startswith(".") or 名 == "node_modules":
                continue
            p = os.path.join(当前, 名)
            相对 = 名 if not 前缀 else f"{前缀}/{名}"
            if os.path.isdir(p):
                走(p, 相对)
            elif os.path.isfile(p):
                目标相对 = f"{目标根}/{相对}"
                目标 = _查小游戏路径(目标相对, 档案, 谁)
                全 = os.path.join(布局, 目标.replace("/", os.sep))
                父 = os.path.dirname(全)
                if 父:
                    os.makedirs(父, exist_ok=True)
                try:
                    shutil.copyfile(p, 全)
                except OSError as e:
                    raise _适配失败(f"复制小游戏{谁}「{相对}」失败：{e}") from None
                出.append(目标)

    走(源根, "")
    return 出


def _小游戏写(布局: str, 相对: str, 内容: bytes, 档案: str, 谁: str) -> str:
    目标 = _查小游戏路径(相对, 档案, 谁)
    全 = os.path.join(布局, 目标.replace("/", os.sep))
    父 = os.path.dirname(全)
    if 父:
        os.makedirs(父, exist_ok=True)
    try:
        with open(全, "wb") as f:
            f.write(内容)
    except OSError as e:
        raise _适配失败(f"写小游戏{谁}「{目标}」失败：{e}") from None
    return 目标


def _压brotli(字节: bytes) -> bytes:
    try:
        import brotli  # type: ignore
        return brotli.compress(字节)
    except Exception:
        pass
    if not shutil.which("node"):
        raise _适配失败(
            "Python 侧把 .wasm 压成 .wasm.br 需要 node（zlib.brotliCompressSync）或 brotli 模块；"
            "也可以直接用 `jishi 构建wasm` 产出的 .wasm.br")
    r = subprocess.run(
        ["node", "-e", "const fs=require('fs'),z=require('zlib');process.stdin.on('data',()=>{});const b=fs.readFileSync(0);process.stdout.write(z.brotliCompressSync(b));"],
        input=字节, capture_output=True, timeout=180)
    if r.returncode != 0:
        raise _适配失败("压 .wasm.br 失败：" + r.stderr.decode("utf-8", "replace")[:200])
    return r.stdout


def _解析小游戏配置(值, 目标平台覆盖: str, appid覆盖: str, 基础库覆盖: str) -> dict:
    if not isinstance(值, dict):
        raise _适配失败("打包.json 的「小游戏」要是一个对象")
    平台原 = 目标平台覆盖 or str(值.get("平台") or "").strip() or "微信"
    低 = 平台原.lower()
    if 低 in ("微信", "wechat", "微信小游戏"):
        档案, 平台名 = "wechat", "微信小游戏"
    elif 低 in ("抖音", "douyin", "抖音小游戏"):
        档案, 平台名 = "douyin", "抖音小游戏"
    else:
        raise _适配失败(f"不认识的小游戏平台「{平台原}」（认：微信、抖音；也可写 wechat / douyin）")
    appid = appid覆盖 or str(值.get("appid") or "").strip() or "touristappid"
    基础库 = 基础库覆盖 or str(值.get("基础库") or "").strip() or "3.0.0"
    横屏 = bool(值.get("横屏", True))

    源列 = 值.get("源码")
    if not isinstance(源列, list):
        raise _适配失败("「小游戏」要配置「源码」（数组：字符串或 {源,到}）")
    if not 源列:
        raise _适配失败("「小游戏」的「源码」不能是空数组")
    源码 = []
    for it in 源列:
        if isinstance(it, str):
            源路径, 到路径 = it.strip(), ""
        elif isinstance(it, dict):
            源路径 = str(it.get("源") or it.get("入口") or "").strip()
            if not 源路径:
                raise _适配失败("「小游戏.源码」的对象缺少「源」")
            到路径 = str(it.get("到") or it.get("输出") or "").strip()
        else:
            raise _适配失败("「小游戏.源码」的每一项要是文本或 {源, 到} 对象")
        if not 源路径:
            raise _适配失败("「小游戏.源码」里有空路径")
        if not 到路径:
            if 源路径.lower().endswith(".jsh"):
                到路径 = 源路径[:-4] + ".txt"
            else:
                到路径 = 源路径
        源码.append((源路径, 到路径))
    入口 = str(值.get("入口") or "").strip() or 源码[0][1]
    引擎 = str(值.get("引擎") or "").strip() or "engine/jishi_wasm.wasm.br"
    胶水 = str(值.get("胶水") or "").strip() or "engine/引擎胶水.js"

    素材 = []
    素材列 = 值.get("素材") or []
    if not isinstance(素材列, list):
        raise _适配失败("「小游戏.素材」要是一个数组")
    for it in 素材列:
        if isinstance(it, str):
            源 = 到 = it.strip()
        elif isinstance(it, dict):
            源 = str(it.get("源") or "").strip()
            if not 源:
                raise _适配失败("「小游戏.素材」的对象缺少「源」")
            到 = str(it.get("到") or "").strip() or 源
        else:
            raise _适配失败("「小游戏.素材」的每一项要是文本或 {源, 到} 对象")
        if not 源 or not 到:
            raise _适配失败("「小游戏.素材」里有空路径")
        素材.append((源, 到))

    分包 = []
    分包列 = 值.get("分包") or []
    if not isinstance(分包列, list):
        raise _适配失败("「小游戏.分包」要是一个数组")
    for it in 分包列:
        if not isinstance(it, dict):
            raise _适配失败("「小游戏.分包」的每一项要是一个对象 {name, root, 源?}")
        名 = str(it.get("name") or "").strip()
        root = str(it.get("root") or "").strip().replace("\\", "/").strip("/")
        if not 名 or not all(c.isascii() and (c.isalnum() or c in "_.-") for c in 名):
            raise _适配失败(f"小游戏分包 name 必须是 ASCII 字母数字/._-：{名}")
        if not root:
            raise _适配失败(f"小游戏分包「{名}」的 root 不能为空")
        root = _查小游戏目录(root, 档案, "分包 root")
        源 = str(it.get("源") or "").strip() or root
        独立 = bool(it.get("独立", False))
        分包.append((名, root, 源, 独立))

    开放数据 = None
    if "开放数据" in 值:
        od = 值.get("开放数据")
        if od is False or od is None:
            开放数据 = None
        elif od is True:
            开放数据 = ("openData", None)
        elif isinstance(od, dict):
            root = str(od.get("根") or "").strip() or "openData"
            root = _查小游戏目录(root, 档案, "开放数据域根目录")
            模板 = str(od.get("模板") or "").strip() or None
            开放数据 = (root, 模板)
        else:
            raise _适配失败("「小游戏.开放数据」要是一个对象（{根, 模板}）或 真/假")
    宿主模板 = str(值.get("宿主模板") or "").strip() or None

    主包上限, 总包上限, 超限警告 = 4.0, 30.0, False
    上 = 值.get("上限")
    if isinstance(上, dict):
        try:
            if 上.get("主包") is not None:
                v = float(上["主包"])
                if v <= 0:
                    raise ValueError
                主包上限 = v
            if 上.get("总包") is not None:
                v = float(上["总包"])
                if v <= 0:
                    raise ValueError
                总包上限 = v
        except (TypeError, ValueError):
            raise _适配失败("小游戏「上限.主包 / 总包」要大于 0（单位 MB）") from None
        if 上.get("超限") is not None:
            s = str(上.get("超限")).strip()
            if s in ("警告", "warn"):
                超限警告 = True
            elif s in ("报错", "error", ""):
                超限警告 = False
            else:
                raise _适配失败(f"小游戏「上限.超限」只认 报错 / 警告，收到「{s}」")

    return {
        "档案": 档案, "平台名": 平台名, "appid": appid, "基础库": 基础库, "横屏": 横屏,
        "源码": 源码, "入口": 入口, "引擎": 引擎, "胶水": 胶水, "素材": 素材,
        "分包": 分包, "开放数据": 开放数据, "宿主模板": 宿主模板,
        "主包上限": 主包上限, "总包上限": 总包上限, "超限警告": 超限警告,
    }


def _小游戏编辑(名, 版本, appid, 基础库, 横屏, 分包表, 开放根, 入口, 平台名):
    方向 = "landscape" if 横屏 else "portrait"
    esc = lambda x: json.dumps(x, ensure_ascii=False)
    gj_parts = ["{\n", f"  \"deviceOrientation\": {esc(方向)},\n", "  \"showStatusBar\": false,\n"]
    if 开放根:
        gj_parts.append(f"  \"openDataContext\": {esc(开放根)},\n")
    gj_parts.append("  \"networkTimeout\": {\n    \"request\": 5000,\n    \"downloadFile\": 5000\n  }")
    if 分包表:
        gj_parts.append(",\n  \"subpackages\": [\n")
        for i, (n, r, ind) in enumerate(分包表):
            尾 = "," if i + 1 < len(分包表) else ""
            if ind:
                gj_parts.append(f"    {{\"name\": {esc(n)}, \"root\": {esc(r)}, \"independent\": true}}{尾}\n")
            else:
                gj_parts.append(f"    {{\"name\": {esc(n)}, \"root\": {esc(r)}}}{尾}\n")
        gj_parts.append("  ]")
    gj_parts.append("\n}\n")
    gj = "".join(gj_parts)
    pc = {
        "appid": appid,
        "projectname": 名,
        "description": f"{名} {版本} · 基石小游戏包（{平台名}）",
        "setting": {
            "es6": True, "minified": False, "urlCheck": False,
            "postcss": False, "minifyWXSS": True, "minifyWXML": True,
        },
        "compileType": "game",
        "libVersion": 基础库,
        "packOptions": {"ignore": [], "include": []},
        "isGameTourist": False,
        "editorSetting": {},
    }
    game_js = (
        f"// 由 `jishi 打包 --目标 {平台名}` 生成（M314/M316）—— 入口/加载器，业务全在源码里。\n"
        "'use strict';\n"
        "// 平台桥（wx→tt / TTWebAssembly 等）由官方宿主适配层 host/adapter.js 装；\n"
        "// 这里不预先把 wx 直接当 tt，免得绕过适配层的 API 差异。\n"
        "const 胶水 = require('./engine/引擎胶水.js');\n"
        "const 适配 = require('./host/adapter.js');\n"
        "适配.启动({\n"
        "  胶水: 胶水,\n"
        f"  平台名: {json.dumps(平台名, ensure_ascii=False)},\n"
        f"  源码: {json.dumps(入口, ensure_ascii=False)},\n"
        "  引擎: 'engine/jishi_wasm.wasm.br',\n"
        "}).catch(function (错) {\n"
        "  console.error('[小游戏] 启动失败：' + ((错 && 错.stack) || 错));\n"
        "});\n"
    )
    return (gj,
            json.dumps(pc, ensure_ascii=False, indent=2) + "\n", game_js)


def _跑小游戏目标(配置值, 暂存, 工作, 候选出, 名字, 版本, 目标平台覆盖, appid覆盖, 基础库覆盖):
    配置 = _解析小游戏配置(配置值, 目标平台覆盖, appid覆盖, 基础库覆盖)
    档案 = 配置["档案"]
    布局 = os.path.join(工作, "布局")
    if os.path.exists(布局):
        shutil.rmtree(布局)
    os.makedirs(布局, exist_ok=True)
    产物记录 = []

    for 源, 到 in 配置["源码"]:
        _小游戏拷文件(暂存, 源, 到, 布局, 档案, "源码")

    引擎源 = os.path.join(暂存, 配置["引擎"].replace("/", os.sep))
    if not os.path.isfile(引擎源):
        raise _适配失败(
            f"找不到小游戏引擎「{配置['引擎']}」—— 先跑 `jishi 构建wasm . --出 …` 产 .wasm.br，并在 打包.json 的「小游戏.引擎」指过去")
    低 = 配置["引擎"].lower()
    try:
        with open(引擎源, "rb") as f:
            原 = f.read()
    except OSError as e:
        raise _适配失败(f"读小游戏引擎失败：{e}") from None
    if 低.endswith(".wasm.br"):
        引擎字节 = 原
    elif 低.endswith(".wasm"):
        引擎字节 = _压brotli(原)
    else:
        raise _适配失败(f"小游戏引擎要 .wasm.br（M312 裁剪产物）或 .wasm：{配置['引擎']}")
    _小游戏写(布局, "engine/jishi_wasm.wasm.br", 引擎字节, 档案, "引擎")

    _小游戏拷文件(暂存, 配置["胶水"], "engine/引擎胶水.js", 布局, 档案, "胶水")

    for 源, 到 in 配置["素材"]:
        _小游戏拷树(暂存, 源, 到, 布局, 档案, "素材")

    分包表 = []
    for 名, root, 源, 独立 in 配置["分包"]:
        _小游戏拷树(暂存, 源, root, 布局, 档案, "分包")
        占位全 = os.path.join(布局, root.replace("/", os.sep), "game.js")
        if not os.path.isfile(占位全):
            _小游戏写(布局, f"{root}/game.js",
                      (f"// 由 jishi 打包生成：分包「{名}」入口占位（M314；业务代码在主包 / 源码里）\n"
                       "module.exports = {};\n").encode("utf-8"), 档案, "分包占位")
        分包表.append((名, root, 独立))

    开放根 = None
    if 配置["开放数据"]:
        root, 模板 = 配置["开放数据"]
        if 模板:
            模板路径 = os.path.join(暂存, 模板.replace("/", os.sep))
            if not os.path.exists(模板路径):
                raise _适配失败(f"找不到开放数据域模板「{模板}」—— 检查 打包.json 的「小游戏.开放数据.模板」")
        else:
            模板路径 = _找源树路径("templates/minigame/openData")
            if not 模板路径:
                raise _适配失败(
                    "找不到官方开放数据域模板（templates/minigame/openData）；请在 打包.json 的「小游戏.开放数据.模板」里指定")
        if os.path.isdir(模板路径):
            for dp, dns, fns in os.walk(模板路径):
                dns[:] = sorted(d for d in dns if not d.startswith("."))
                for fn in sorted(fns):
                    if fn.startswith("."):
                        continue
                    p = os.path.join(dp, fn)
                    rel = os.path.relpath(p, 模板路径).replace(os.sep, "/")
                    with open(p, "rb") as f:
                        _小游戏写(布局, f"{root}/{rel}", f.read(), 档案, "开放数据")
        elif os.path.isfile(模板路径):
            with open(模板路径, "rb") as f:
                _小游戏写(布局, f"{root}/index.js", f.read(), 档案, "开放数据")
        if not os.path.isfile(os.path.join(布局, root.replace("/", os.sep), "index.js")):
            raise _适配失败(f"开放数据域模板缺少 index.js：{模板路径}")
        开放根 = root

    if 配置["宿主模板"]:
        宿主模板路径 = os.path.join(暂存, 配置["宿主模板"].replace("/", os.sep))
        if not os.path.isfile(宿主模板路径):
            raise _适配失败(f"找不到宿主适配模板「{配置['宿主模板']}」—— 检查 打包.json 的「小游戏.宿主模板」")
    else:
        宿主模板路径 = _找源树路径("templates/minigame/host/adapter.js")
        if not 宿主模板路径 or not os.path.isfile(宿主模板路径):
            raise _适配失败(
                "找不到官方宿主适配模板（templates/minigame/host/adapter.js）；请在 打包.json 的「小游戏.宿主模板」里指定")
    with open(宿主模板路径, "rb") as f:
        _小游戏写(布局, "host/adapter.js", f.read(), 档案, "宿主适配模板")

    入口相对 = _查小游戏路径(配置["入口"], 档案, "入口")
    if not os.path.isfile(os.path.join(布局, 入口相对.replace("/", os.sep))):
        raise _适配失败(f"小游戏入口「{配置['入口']}」不在包内（检查「小游戏.源码」的输出路径 /「入口」）")

    gj, pc, game_js = _小游戏编辑(
        名字, 版本, 配置["appid"], 配置["基础库"], 配置["横屏"], 分包表, 开放根, 入口相对, 配置["平台名"])
    _小游戏写(布局, "game.js", game_js.encode("utf-8"), 档案, "game.js")
    _小游戏写(布局, "game.json", gj.encode("utf-8"), 档案, "game.json")
    _小游戏写(布局, "project.config.json", pc.encode("utf-8"), 档案, "project.config.json")

    项们 = []
    for dp, dns, fns in os.walk(布局):
        dns.sort()
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, 布局).replace(os.sep, "/")
            项们.append((rel, os.path.getsize(p)))
    项们.sort()
    主包字节 = 总包字节 = 0
    分包字节 = {r: 0 for _, r, _ in 分包表}
    for 相对, 大小 in 项们:
        总包字节 += 大小
        归 = None
        for _, root, _ in 分包表:
            if 相对.startswith(root + "/"):
                归 = root
                break
        if 归:
            分包字节[归] += 大小
        else:
            主包字节 += 大小
    超限们 = []
    if 主包字节 > 配置["主包上限"] * 1024 * 1024:
        超限们.append(f"主包超限：{主包字节 / 1048576:.2f} MB，上限 {配置['主包上限']:g} MB（平台档案 {档案}）")
    if 总包字节 > 配置["总包上限"] * 1024 * 1024:
        超限们.append(f"总包超限：{总包字节 / 1048576:.2f} MB，上限 {配置['总包上限']:g} MB（平台档案 {档案}）")
    for 名, root, 独立 in 分包表:
        if 独立 and 分包字节[root] > 4 * 1024 * 1024:
            超限们.append(f"独立分包「{名}」超限：{分包字节[root] / 1048576:.2f} MB，上限 4 MB（平台档案 {档案}）")
    有超限 = bool(超限们)
    if 有超限:
        if 配置["超限警告"]:
            for w in 超限们:
                print(f"⚠️  {w}", file=sys.stderr)
        else:
            raise _适配失败("；".join(超限们) + " —— 精简资源/分包，或在「小游戏.上限.超限」写「警告」")

    报 = {
        "平台": 配置["平台名"], "档案": 档案, "名字": 名字, "版本": 版本,
        "主包字节": 主包字节, "主包上限MB": 配置["主包上限"],
        "分包们": {n: {"字节": 分包字节[r], "独立": bool(ind)} for n, r, ind in 分包表},
        "总包字节": 总包字节, "总包上限MB": 配置["总包上限"],
        "文件数": len(项们), "超限": 有超限, "超限说明": 超限们,
    }
    报文件名 = f"{名字}-{版本}-{配置['平台名']}-报告.json"
    报路径 = os.path.join(候选出, 报文件名)
    with open(报路径, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(报, ensure_ascii=False, indent=2) + "\n")
    产物记录.append((f"{配置['平台名']}报告", 报文件名, 报路径))

    包 = 打包模块.生成(布局, 候选出, {"名字": 名字, "版本": 版本, "平台": 档案,
                                     "入口": 入口相对, "基础": 布局})
    r验 = 打包模块.校验(包)
    if not r验.get("通过"):
        raise _适配失败("小游戏 zip 自检没通过：" + "；".join(str(x) for x in r验.get("问题们") or []))
    包名 = os.path.basename(包)
    产物记录.append((配置["平台名"], 包名, 包))

    目录名 = f"{名字}-{版本}-{配置['平台名']}"
    目录全 = os.path.join(候选出, 目录名)
    if os.path.isdir(目录全):
        shutil.rmtree(目录全)
    shutil.copytree(布局, 目录全)
    产物记录.append((配置["平台名"], 目录名, 目录全))
    return 产物记录


def _跑站点目标(配置值, 暂存, 工作, 候选出, 名字, 版本, 显示名):
    if not isinstance(配置值, dict):
        raise _适配失败(
            "「站点」目标要 打包.json 的「站点」配置：给「页」+「布局」（用 站点.写站 渲染）或给「目录」（已构建的静态站目录）")
    入口 = str(配置值.get("入口") or "").strip() or "index.html"
    try:
        入口 = _规范化相对输出路径(入口)
    except _适配失败 as e:
        raise _适配失败(f"「站点.入口」不合法：{e}") from None
    目录 = str(配置值.get("目录") or "").strip()
    if 目录:
        站点目录 = os.path.join(暂存, 目录.replace("/", os.sep))
        if not os.path.isdir(站点目录):
            raise _适配失败(f"「站点.目录」找不到：「{目录}」")
    elif isinstance(配置值.get("页"), list) and 配置值.get("页"):
        站点目录 = os.path.join(工作, "站点")
        if os.path.exists(站点目录):
            shutil.rmtree(站点目录)
        os.makedirs(站点目录, exist_ok=True)
        布局原 = 配置值.get("布局") if isinstance(配置值.get("布局"), dict) else {}
        try:
            布局 = 站点模块.布局(布局原)
            站点模块.写站(站点目录, 配置值["页"], 布局)
        except Exception as e:
            raise _适配失败(f"站点.写站 失败：{getattr(e, 'message', str(e))}") from None
    else:
        raise _适配失败(
            "「站点」目标要「页」+「布局」（用 站点.写站 渲染）或「目录」（已构建的静态站目录）")
    if not os.path.isfile(os.path.join(站点目录, 入口.replace("/", os.sep))):
        raise _适配失败(f"站点入口「{入口}」不在站点目录里（检查 打包.json 的「站点.入口」或生成页的「路径」）")
    选项 = {"名字": 名字, "版本": 版本, "平台": "web", "入口": 入口, "基础": 站点目录}
    if 显示名:
        选项["显示名"] = 显示名
    包 = 打包模块.生成(站点目录, 候选出, 选项)
    r验 = 打包模块.校验(包)
    if not r验.get("通过"):
        raise _适配失败("站点 zip 自检没通过：" + "；".join(str(x) for x in r验.get("问题们") or []))
    return [("站点", os.path.basename(包), 包)]


def 打包命令(argv: list) -> int:
    """`jishi 打包 [目录] [--出 目录] [--名字 X] [--版本 X] [--入口 X] [--存根 路径]
    [--目标 列表] [--适配器 本地文件] [--安静]`。

    返回退出码；成品路径打印出来让用户能直接点；`--安静` 只打印路径。
    """
    目录 = "."
    出 = ""
    名字 = ""
    显示名 = ""
    许可 = ""
    组件 = ""
    开始菜单组 = ""
    版本 = ""
    入口 = ""
    存根 = ""
    目标们 = ""
    本地适配器 = ""
    平台覆盖 = ""
    appid覆盖 = ""
    基础库覆盖 = ""
    图标路径 = ""
    安静 = False
    安装器 = "自研"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--出", "--out"):
            i += 1
            出 = argv[i] if i < len(argv) else ""
        elif a in ("--名字", "--name"):
            i += 1
            名字 = argv[i] if i < len(argv) else ""
        elif a in ("--显示名", "--display-name"):
            i += 1
            显示名 = argv[i] if i < len(argv) else ""
        elif a in ("--许可", "--license"):
            i += 1
            许可 = argv[i] if i < len(argv) else ""
        elif a in ("--组件", "--components"):
            i += 1
            组件 = argv[i] if i < len(argv) else ""
        elif a in ("--开始菜单组", "--start-menu"):
            i += 1
            开始菜单组 = argv[i] if i < len(argv) else ""
        elif a in ("--版本", "--version"):
            i += 1
            版本 = argv[i] if i < len(argv) else ""
        elif a in ("--入口", "--entry"):
            i += 1
            入口 = argv[i] if i < len(argv) else ""
        elif a in ("--存根", "--stub"):
            i += 1
            存根 = argv[i] if i < len(argv) else ""
        elif a in ("--目标", "--targets"):
            i += 1
            目标们 = argv[i] if i < len(argv) else ""
        elif a in ("--适配器", "--adapter"):
            i += 1
            本地适配器 = argv[i] if i < len(argv) else ""
        elif a in ("--平台", "--platform"):
            i += 1
            平台覆盖 = argv[i] if i < len(argv) else ""
        elif a == "--appid":
            i += 1
            appid覆盖 = argv[i] if i < len(argv) else ""
        elif a in ("--基础库", "--lib-version"):
            i += 1
            基础库覆盖 = argv[i] if i < len(argv) else ""
        elif a in ("--图标", "--icon"):
            i += 1
            图标路径 = argv[i] if i < len(argv) else ""
        elif a in ("--安静", "-q", "--quiet"):
            安静 = True
        elif a in ("--安装器", "--installer"):
            i += 1
            安装器 = argv[i] if i < len(argv) else ""
        elif a in ("-h", "--help"):
            print("用法：jishi 打包 [目录] [--出 目录] [--名字 X] [--显示名 X] [--版本 X] "
                  "[--入口 X] [--存根 路径] [--目标 便携,安装包,应用,压缩包,桌面,微信小游戏,抖音小游戏,站点,自定义目标] "
                  "[--许可 路径] [--组件 名=前缀[@默认]] [--开始菜单组 名] [--图标 图标.ico] "
                  "[--平台 微信|抖音] [--appid X] [--基础库 3.x] "
                  "[--适配器 本地适配器文件] [--安装器 自研] [--安静]")
            print()
            print("内置目标：便携、安装包、应用、压缩包（缺省四类）、桌面、微信小游戏、抖音小游戏、站点；")
            print("自定义目标在 打包.json 的「适配器」或本地适配器文件（--适配器 / JISHI_PACK_ADAPTERS / ~/.jishi-pack/适配器.json）里注册。")
            print()
            print(__doc__.split("## 三条规矩")[0].split("\n", 1)[1].strip())
            return 0
        elif a.startswith("-"):
            print(f"错误：不认识这个参数「{a}」", file=sys.stderr)
            return 2
        else:
            目录 = a
        i += 1

    源 = os.path.abspath(目录)
    if not os.path.isdir(源):
        print(f"错误：「{目录}」不是目录", file=sys.stderr)
        return 2

    配置 = _读配置(源)
    名字 = 名字 or str(配置.get("名字") or "").strip() or os.path.basename(源)
    显示名 = 显示名 or str(配置.get("显示名") or "").strip()
    许可 = 许可 or str(配置.get("许可") or "").strip()
    开始菜单组 = 开始菜单组 or str(配置.get("开始菜单组") or "").strip()
    组件表 = _解析组件(组件) if 组件 else 配置.get("组件") or []
    版本 = 版本 or str(配置.get("版本") or "").strip() or "0.0.0"
    入口 = 入口 or str(配置.get("入口") or "").strip()
    图标路径 = 图标路径 or str(配置.get("图标") or "").strip()
    小游戏配置 = 配置.get("小游戏")
    站点配置 = 配置.get("站点")
    出 = os.path.abspath(出 or os.path.join(源, "_出"))

    项目适配器 = {}
    if "适配器" in 配置:
        try:
            _解析适配器表(配置["适配器"], f"{源}/打包.json", 项目适配器)
        except _适配配置错 as e:
            print(f"错误：{e}", file=sys.stderr)
            return 2

    if 存根:
        if not os.path.isfile(存根):
            print(f"错误：找不到自解压存根「{存根}」", file=sys.stderr)
            return 2
    else:
        存根 = _找存根()

    # M313：自定义目标注册表（项目覆盖本地；本地优先级：--适配器 > 环境变量 > 用户默认文件）
    适配器们 = {}
    try:
        加载了 = False
        if 本地适配器:
            文件 = 本地适配器
            if not os.path.isfile(文件):
                raise _适配配置错(f"找不到适配器配置文件「{文件}」")
            _读适配器文件(文件, 适配器们)
            加载了 = True
        if not 加载了:
            环境p = (os.environ.get("JISHI_PACK_ADAPTERS") or "").strip()
            if 环境p:
                if not os.path.isfile(环境p):
                    raise _适配配置错(f"找不到适配器配置文件「{环境p}」")
                _读适配器文件(环境p, 适配器们)
                加载了 = True
        if not 加载了:
            默认p = _默认本地适配器路径()
            if 默认p:
                _读适配器文件(默认p, 适配器们)
    except _适配配置错 as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    适配器们.update(项目适配器)

    # M290：`--安装器 inno` **明确报错**（退出码 2），绝不静默换成自研产物。
    if 安装器 == "自研":
        pass
    elif 安装器 == "inno":
        print("错误：0.4 起不再支持 Inno Setup（`--安装器 inno`）——"
              "自研安装器已经自带向导（选目录 / 加 PATH / 升级 / 修改 / 修复），"
              "去掉这个开关就是它。", file=sys.stderr)
        return 2
    else:
        print(f"错误：不认识的安装器「{安装器}」（只有「自研」一种）", file=sys.stderr)
        return 2

    要哪些 = [x.strip() for x in 目标们.split(",") if x.strip()] if 目标们 else list(全部类型)
    已知们 = list(内置类型) + list(适配器们.keys())
    for t in 要哪些:
        if t not in 已知们:
            print(f"错误：不认识的产物类型「{t}」（认：{'、'.join(已知们)}）",
                  file=sys.stderr)
            return 2
    if any(t in ("安装包", "桌面") for t in 要哪些) and not 存根:
        print("错误：出 Windows 安装包要 `jishi-pack-stub`（可选依赖：只有「安装包」/「桌面」目标用到），没找到。"
              "用 --存根 指给它，或者 `--目标` 里去掉「安装包」/「桌面」；其它目标不受影响。", file=sys.stderr)
        return 2
    警告 = []
    if "应用" in 要哪些 and not 入口:
        要哪些.remove("应用")
        警告.append("没有「入口」，出不了 .app（macOS 靠 Info.plist 里的入口启动）")

    文件们 = _收集(源, [出])
    站点可空 = ("站点" in 要哪些 and isinstance(站点配置, dict)
                and isinstance(站点配置.get("页"), list) and bool(站点配置.get("页")))
    if not 文件们 and not 站点可空:
        print(f"错误：「{源}」里没有文件", file=sys.stderr)
        return 2
    if 入口 and not os.path.isfile(os.path.join(源, 入口)):
        文 = ("错误：入口「" + 入口 + "」不在「" + 源 + "」里 —— 装上之后双击会「找不到文件」。"
              + chr(10) + "　　 要么把它放进这个目录，要么把 --入口 写成目录里真有的那个文件。")
        print(文, file=sys.stderr)
        return 2
    os.makedirs(出, exist_ok=True)

    临时 = tempfile.mkdtemp(prefix="jishi-pack-")
    暂存 = os.path.join(临时, "暂存")
    内置 = os.path.join(临时, "内置")
    内置出 = os.path.join(内置, "出")
    输入 = os.path.join(临时, "输入")
    产记录 = []          # [(类, 相对出路径, 暂存产物路径)]
    try:
        for d in (暂存, 内置出, 输入):
            os.makedirs(d, exist_ok=True)
        暂存文件们 = _造暂存(源, 文件们, 暂存)
        # M314：图标（桌面目标/官方包共用）→ 包内 share/基石.ico
        if 图标路径:
            图标源 = 图标路径 if os.path.isabs(图标路径) else os.path.join(源, 图标路径)
            if not os.path.isfile(图标源):
                raise _适配配置错(f"找不到图标文件「{图标路径}」（相对项目目录，或写绝对路径）")
            if not 图标路径.lower().endswith(".ico"):
                raise _适配配置错(f"图标要 .ico 文件（Windows 快捷方式 / 卸载项图标）：{图标路径}")
            图标目标 = os.path.join(暂存, "share", "基石.ico")
            os.makedirs(os.path.dirname(图标目标), exist_ok=True)
            shutil.copyfile(图标源, 图标目标)
            暂存文件们.append(图标目标)

        def 打一个包(平台: str, 入口值=None, 文件们值=None) -> str:
            实际入口 = 入口 if 入口值 is None else 入口值
            列表 = 暂存文件们 if 文件们值 is None else 文件们值
            选项 = {"名字": 名字, "版本": 版本, "平台": 平台,
                    "入口": 实际入口, "基础": 暂存}
            if 显示名:
                选项["显示名"] = 显示名
            if 许可:
                选项["许可"] = 许可
            if 组件表:
                选项["组件"] = 组件表
            if 开始菜单组:
                选项["开始菜单组"] = 开始菜单组
            return 打包模块.生成(列表, 内置, 选项)

        基准选项 = {"名字": 名字, "版本": 版本, "平台": "", "入口": 入口, "基础": 暂存}
        if 显示名:
            基准选项["显示名"] = 显示名
        if 许可:
            基准选项["许可"] = 许可
        if 组件表:
            基准选项["组件"] = 组件表
        if 开始菜单组:
            基准选项["开始菜单组"] = 开始菜单组
        清单路径 = os.path.join(输入, "清单.json")
        if 暂存文件们:
            基准清单文 = 打包模块._清单文本(打包模块.清单(暂存文件们, 基准选项))
        else:
            基准清单文 = json.dumps({
                "名字": 名字, "版本": 版本, "平台": "", "入口": "",
                "文件数": 0, "字节数": 0, "文件们": [],
            }, ensure_ascii=False, indent=2) + "\n"
        with open(清单路径, "w", encoding="utf-8", newline="\n") as f:
            f.write(基准清单文)
        源快照 = _树快照(源)

        for idx, t in enumerate(要哪些):
            if t == "便携":
                包 = 打一个包("")
                名 = os.path.basename(包)
                目标 = os.path.join(内置出, 名)
                shutil.copyfile(包, 目标)
                产记录.append(("便携", 名, 目标))
            elif t == "安装包":
                包 = 打一个包(平台表["安装包"])
                名 = 安装包名(名字, 版本)
                目标 = os.path.join(内置出, 名)
                打包模块.安装包(包, 存根, 目标)
                产记录.append(("安装包", 名, 目标))
            elif t == "应用":
                包 = 打一个包(平台表["应用"])
                束 = os.path.join(内置, f"{名字}.app")
                内容 = os.path.join(束, "Contents")
                _解压到(包, os.path.join(内容, "MacOS"))
                with open(os.path.join(内容, "Info.plist"), "w",
                          encoding="utf-8", newline="\n") as f:
                    f.write(应用清单(名字, 版本, 入口))
                with open(os.path.join(内容, "PkgInfo"), "w",
                          encoding="utf-8", newline="\n") as f:
                    f.write("APPL????")
                成品束 = os.path.join(内置出, f"{名字}.app")
                if os.path.isdir(成品束):
                    shutil.rmtree(成品束)
                shutil.copytree(束, 成品束)
                tar名 = f"{名字}-{版本}-macos-arm64.tar.gz"
                tar = os.path.join(内置出, tar名)
                _写tar_gz(成品束, f"{名字}.app", tar)
                产记录.append(("应用", f"{名字}.app", 成品束))
                产记录.append(("应用", tar名, tar))
            elif t == "压缩包":
                包 = 打一个包(平台表["压缩包"])
                顶层 = f"{名字}-{版本}-linux-x64"
                暂存2 = os.path.join(内置, 顶层)
                _解压到(包, 暂存2)
                with open(os.path.join(暂存2, "install.sh"), "w",
                          encoding="utf-8", newline="\n") as f:
                    f.write(安装脚本(名字, 入口))
                os.chmod(os.path.join(暂存2, "install.sh"), 0o755)
                tar名 = f"{顶层}.tar.gz"
                tar = os.path.join(内置出, tar名)
                _写tar_gz(暂存2, 顶层, tar)
                产记录.append(("压缩包", tar名, tar))
            elif t == "桌面":
                # 官方桌面目标：便携 zip + 自研 Windows 安装包（无 Inno 依赖）
                文件们2 = list(暂存文件们)
                脚本入口 = 入口 if 入口 else _探测桌面入口(暂存文件们, 暂存, 名字)
                清单入口 = 脚本入口
                if 脚本入口.lower().endswith(".jsh"):
                    bat相对 = "启动游戏.bat"
                    bat全 = os.path.join(暂存, bat相对)
                    if not os.path.isfile(bat全):
                        with open(bat全, "w", encoding="utf-8", newline="") as f:
                            f.write(_桌面启动脚本(脚本入口))
                        文件们2.append(bat全)
                if 脚本入口.lower().endswith(".jsh"):
                    清单入口 = "启动游戏.bat"
                桌面夹 = os.path.join(内置, "桌面")
                os.makedirs(桌面夹, exist_ok=True)
                包 = 打一个包("", 清单入口, 文件们2)
                名 = os.path.basename(包)
                目标 = os.path.join(内置出, 名)
                shutil.copyfile(包, 目标)
                产记录.append(("桌面", 名, 目标))
                包2 = 打一个包(平台表["安装包"], 清单入口, 文件们2)
                名2 = 安装包名(名字, 版本)
                目标2 = os.path.join(内置出, 名2)
                打包模块.安装包(包2, 存根, 目标2)
                产记录.append(("桌面", 名2, 目标2))
            elif t in ("微信小游戏", "抖音小游戏"):
                if not isinstance(小游戏配置, dict):
                    raise _适配失败(f"「{t}」目标要 打包.json 里的「小游戏」配置（源码/引擎/胶水/开放数据模板…）")
                工作 = os.path.join(内置, f"小游戏-{idx}")
                候选出 = os.path.join(工作, "出")
                os.makedirs(候选出, exist_ok=True)
                目标平台 = 平台覆盖 if 平台覆盖 else ("抖音" if t == "抖音小游戏" else "")
                产记录.extend(_跑小游戏目标(小游戏配置, 暂存, 工作, 候选出, 名字, 版本,
                                             目标平台, appid覆盖, 基础库覆盖))
            elif t == "站点":
                工作 = os.path.join(内置, f"站点-{idx}")
                候选出 = os.path.join(工作, "出")
                os.makedirs(候选出, exist_ok=True)
                产记录.extend(_跑站点目标(站点配置, 暂存, 工作, 候选出, 名字, 版本, 显示名))
            else:
                适配 = 适配器们[t]
                工作根 = os.path.join(临时, f"自定义-{idx}")
                工作 = os.path.join(工作根, "工作")
                候选出 = os.path.join(工作根, "候选出")
                结果路径 = os.path.join(工作根, "结果.json")
                选项路径 = os.path.join(工作根, "选项.json")
                os.makedirs(工作, exist_ok=True)
                os.makedirs(候选出, exist_ok=True)
                _写选项json(选项路径, 适配["名字"], 源, 暂存, 清单路径, 候选出,
                            结果路径, 名字, 显示名, 版本, 入口)
                协议参 = ["--暂存", 暂存, "--清单", 清单路径, "--选项", 选项路径,
                          "--出", 候选出, "--结果", 结果路径]
                _跑自定义适配器(适配, 源, 协议参, 工作)
                新快照 = _树快照(源)
                差 = _快照差异(源快照, 新快照)
                if 差:
                    raise _适配失败(
                        f"适配器「{适配['名字']}」修改了源目录（{差}）—— 打包禁止动源目录")
                _查越界写盘(工作根, ("候选出", "工作", "结果.json", "选项.json"), 适配["名字"])
                产记录.extend(_读适配器结果(适配["名字"], 结果路径, 候选出))

        成品 = []
        for 类, 相对, 源路径 in 产记录:
            目标 = os.path.join(出, 相对.replace("/", os.sep))
            父 = os.path.dirname(目标)
            if 父:
                os.makedirs(父, exist_ok=True)
            if os.path.isdir(源路径):
                if os.path.isdir(目标):
                    shutil.rmtree(目标)
                elif os.path.exists(目标):
                    os.remove(目标)
                shutil.copytree(源路径, 目标)
            else:
                if os.path.isdir(目标):
                    shutil.rmtree(目标)
                shutil.copyfile(源路径, 目标)
            成品.append((类, 目标))
    except _适配配置错 as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    except _适配失败 as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(临时, ignore_errors=True)

    if not 安静:
        for w in 警告:
            print(f"⚠️  {w}", file=sys.stderr)
        print(f"打包「{名字} {版本}」→ {出}")
        for 类, 路径 in 成品:
            print(f"  {类}：{路径}")
    else:
        for _, 路径 in 成品:
            print(路径)
    return 0
