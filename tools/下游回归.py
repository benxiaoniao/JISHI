"""下游回归（M201，M378 扩到六项目）：**拿真实下游项目跑一遍**当前这版语言。

## 为什么不能只靠语言自己的判据

语言仓库里的判据只测语言自己。真实项目是用**上一版**语言写的 —— 改一点语义、
改一句报错文案、删一个别名，它可能悄悄坏掉，而本地全量依旧全绿。**唯一能发现的是
「拿它跑一遍」**。

所以：清单（`docs/下游清单.toml`）+ 一条命令 + 一份报告。发版前跑，CI 也跑。

## 三条必须守住的规矩

1. **用当前仓库的引擎，不用系统装的**。清单里的 `jishi` 会被替换成本仓库的
   `rust/target/release/jishi-rs.exe`（或 `--引擎 python`）。拿系统那个跑，
   测的是「用户装的上一版」，正好什么都没测到。
   🔴 M378 起：Rust 引擎还会在 `build/下游/_engine/` 垫一份 `jishi(.exe)` + 页面素材，
   并把垫片目录放到 PATH 最前、设 `JISHI_BIN` / `JISHI_ENGINE` —— 因为真实项目里
   `进程.启动("jishi", …)`、`发布_找引擎()`、`包站自测.py` 都是按名字找引擎的，
   不垫就会悄悄跑成系统安装的旧版。
2. **克隆只做一次**（`build/下游/<名字>`）。每次重新 clone 要几十秒且依赖网络，
   跑一次就够 —— 要最新代码加 `--更新`。
   M378：清单可写 `local_path`（相对本仓库根）—— 本机有六个真实项目的目录就直接用
   那边的源码；没有就退回 `url` 克隆。`copy_local = true` 的项目（中文字形数据集
   会写产物、又不是 git 仓库）先复制到缓存目录再跑，不碰源码目录。
3. **期望输出写出来**。只看退出码不够：`对拍_test.jsh` 那种「100/100 一致」
   比「没崩」有用得多；而「跑完打印 50/100 又正常退出」这种半红，只有比对
   期望串才看得见。步骤级 `env_skip` 可声明「命中这些串 = 本机环境受限」（例如
   沙箱挡住 reg.exe），工具会明说「环境受限」而不是悄悄当通过。

## 用法

    python tools/下游回归.py                 # 默认条目（CI 用：只跑默认下游，如 基石数据库）
    JISHI_EXTERNAL_TESTS=1 python tools/下游回归.py   # 六项目全跑（本机/发版前）
    python tools/下游回归.py --更新          # 强制重新 clone / 重新复制本地副本
    python tools/下游回归.py --只 基石数据库
    python tools/下游回归.py --引擎 python   # 用 Python 前端跑（验两条前端都行）
    python tools/下游回归.py --清单          # 只校验清单结构，不联网（判据用这个）

退出码：0 = 全部通过（或只有环境受限项）；1 = 有失败 / 清单写错。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
清单路径 = ROOT / "docs" / "下游清单.toml"
缓存根 = ROOT / "build" / "下游"
垫片目录 = 缓存根 / "_engine"


# ---------------------------------------------------------------------------
# 清单
# ---------------------------------------------------------------------------


def 读清单(路径: Path = None):
    """解析清单；结构不对就抛 `ValueError`（带位置说明）。"""
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        raise SystemExit(
            "这个工具要 Python 3.11+（`tomllib`）。当前是 "
            f"{sys.version_info.major}.{sys.version_info.minor}"
        )
    路径 = 路径 or 清单路径
    if not 路径.is_file():
        raise ValueError(f"少了清单文件：{路径}")
    with 路径.open("rb") as f:
        数据 = tomllib.load(f)
    下游们 = 数据.get("downstream") or []
    if not isinstance(下游们, list):
        raise ValueError("清单里 `[[downstream]]` 要写成数组表")

    见过: set[str] = set()
    out = []
    for i, 项 in enumerate(下游们, 1):
        名 = str(项.get("name") or "").strip()
        if not 名:
            raise ValueError(f"第 {i} 个下游没写 `name`")
        if 名 in 见过:
            raise ValueError(f"下游名字重复：「{名}」（报告里分不清谁是谁）")
        见过.add(名)
        地址 = str(项.get("url") or "").strip()
        本地 = str(项.get("local_path") or "").strip()
        if not 地址 and not 本地:
            raise ValueError(
                f"下游「{名}」没写 `url`（也没有 `local_path` —— 两者至少给一个，否则不知道怎么拿到项目）")
        步骤 = 项.get("steps") or []
        if not isinstance(步骤, list) or not 步骤:
            raise ValueError(f"下游「{名}」一个步骤都没有 —— 那跑它做什么？")
        步骤们 = []
        for j, s in enumerate(步骤, 1):
            步骤名 = str(s.get("name") or "").strip()
            if not 步骤名:
                raise ValueError(f"下游「{名}」第 {j} 个步骤没写 `name`")
            命令 = s.get("cmd")
            if not isinstance(命令, list) or not 命令:
                raise ValueError(f"下游「{名}」的步骤「{步骤名}」没写 `cmd`（要数组）")
            if not isinstance(命令[0], str) or not 命令[0].strip():
                raise ValueError(f"下游「{名}」的步骤「{步骤名}」cmd 第 1 项要是脚本路径")
            环境 = s.get("env") or {}
            if not isinstance(环境, dict):
                raise ValueError(f"下游「{名}」的步骤「{步骤名}」的 `env` 要写成表（键=值）")
            环境跳过 = s.get("env_skip") or []
            if not isinstance(环境跳过, list) or any(not isinstance(x, str) for x in 环境跳过):
                raise ValueError(f"下游「{名}」的步骤「{步骤名}」的 `env_skip` 要写成文本数组")
            步骤们.append(
                {
                    "名": 步骤名,
                    "命令": [str(x) for x in 命令],
                    "期望": str(s.get("expect") or ""),
                    "超时秒": int(s.get("timeout") or 项.get("timeout") or 300),
                    "环境": {str(k): str(v) for k, v in 环境.items()},
                    "环境跳过": [str(x) for x in 环境跳过],
                }
            )
        out.append(
            {
                "名字": 名,
                "地址": 地址,
                "本地路径": 本地,
                "复制本地": bool(项.get("copy_local", False)),
                "默认": bool(项.get("default", False)),
                "说明": str(项.get("note") or ""),
                "本地包": [str(x) for x in (项.get("local_packages") or [])],
                "步骤": 步骤们,
            }
        )
    return out


# ---------------------------------------------------------------------------
# 引擎与垫片
# ---------------------------------------------------------------------------


def 找引擎(选: str):
    """返回 `(显示名, [命令前缀], 垫片信息)`。**只用本仓库的产物。**"""
    if 选 == "python":
        return "Python 前端", [sys.executable, "-m", "oracle.jishi.cli"], None
    exe = ROOT / "rust" / "target" / "release" / (
        "jishi-rs.exe" if sys.platform.startswith("win") else "jishi-rs"
    )
    if not exe.is_file():
        raise SystemExit(
            f"找不到 Rust 引擎：{exe}\n"
            "先编一个：`cd rust && cargo build --release`（或用 `--引擎 python`）"
        )
    return "Rust 宿主", [str(exe)], exe


def 准备垫片(源引擎: Path) -> tuple[list[str], dict]:
    """把当前引擎复制成叫 `jishi(.exe)` 的垫片并备齐素材；返回 (命令前缀, 环境增量)。"""
    垫片目录.mkdir(parents=True, exist_ok=True)
    名 = "jishi.exe" if sys.platform.startswith("win") else "jishi"
    垫片 = 垫片目录 / 名
    shutil.copy2(源引擎, 垫片)
    if not sys.platform.startswith("win"):
        try:
            垫片.chmod(0o755)
        except OSError:
            pass
    for 候选 in (ROOT / "site" / "jishi-wasm.js", ROOT / "site" / "jishi_wasm.wasm",
                 ROOT / "wasm" / "jishi-wasm.json",
                 ROOT / "rust" / "target" / "release" / "WebView2Loader.dll",
                 ROOT / "rust" / "target" / "release" / (
                     "jishi-pack-stub.exe" if sys.platform.startswith("win") else "jishi-pack-stub")):
        if 候选.is_file():
            shutil.copy2(候选, 垫片目录 / 候选.name)
    环境 = {
        "PATH": str(垫片目录) + os.pathsep + os.environ.get("PATH", ""),
        "JISHI_BIN": str(垫片),
        "JISHI_ENGINE": str(垫片目录),
        "JISHI_NO_GUI": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        环境[k] = ""
    return [str(垫片)], 环境


# ---------------------------------------------------------------------------
# 克隆、本地路径与本地包
# ---------------------------------------------------------------------------


def 准备(项, 更新: bool) -> Path:
    """把下游仓库弄到可用目录（本地路径 / 缓存克隆），返回它的路径。"""
    本地 = 项["本地路径"]
    if 本地:
        源 = Path(本地)
        if not 源.is_absolute():
            源 = (ROOT / 源).resolve()
        if 源.is_dir():
            if 项["复制本地"]:
                目标 = 缓存根 / 项["名字"]
                if 更新 and 目标.is_dir():
                    shutil.rmtree(目标)
                if not 目标.is_dir():
                    目标.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(源, 目标, symlinks=False)
                return 目标
            return 源
        if not 项["地址"]:
            raise RuntimeError(f"本地路径不存在且没有 url：{源}")
        # 本地没有 → 退回克隆

    目录 = 缓存根 / 项["名字"]
    if 更新 and 目录.is_dir():
        shutil.rmtree(目录)
    if not 目录.is_dir():
        if not 项["地址"]:
            raise RuntimeError(f"本地路径不存在且没有 url：{本地}")
        目录.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            ["git", "clone", "--depth", "1", 项["地址"], str(目录)],
            capture_output=True,
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"clone 失败（{项['地址']}）：\n"
                + (r.stderr or r.stdout).decode("utf-8", "replace")[-800:]
            )

    for 包 in 项["本地包"]:
        源 = 目录 / 包
        if not 源.is_dir():
            raise RuntimeError(f"清单里声明了本地包「{包}」，但仓库里没有这个目录：{源}")
        目标 = 目录 / ".jishi" / "packages" / 包
        if 目标.is_dir():
            shutil.rmtree(目标)
        目标.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(源, 目标)
    return 目录


# ---------------------------------------------------------------------------
# 跑
# ---------------------------------------------------------------------------


def _构造命令(步: dict, 引擎: list[str]) -> list[str]:
    原 = 步["命令"]
    if 原[0] == "jishi":
        return list(引擎) + 原[1:]
    if 原[0] == "python":
        return [sys.executable] + 原[1:]
    return [str(ROOT / x) if x == "{根}" else x for x in 原]


def _展开参数(步: dict, 引擎: list[str]) -> list[str]:
    原 = 步["命令"]
    if 原[0] == "jishi":
        return list(引擎) + [x.replace("{根}", str(ROOT)) for x in 原[1:]]
    if 原[0] == "python":
        return [sys.executable] + [x.replace("{根}", str(ROOT)) for x in 原[1:]]
    return [x.replace("{根}", str(ROOT)) for x in 原]


def 跑一步(项名: str, 目录: Path, 步: dict, 引擎: list, 显示名: str, 基础环境: dict | None):
    """返回 `(状态, 用时秒, 输出)`；状态 ∈ {"通过", "失败", "环境受限"}。"""
    命令 = _展开参数(步, 引擎)
    环境 = dict(os.environ)
    if 基础环境:
        for k, v in 基础环境.items():
            if v == "":
                环境.pop(k, None)
            else:
                环境[k] = v
    for k, v in 步.get("环境", {}).items():
        环境[k] = v
    环境.setdefault("JISHI_NO_GUI", "1")
    环境.setdefault("PYTHONUTF8", "1")
    环境.setdefault("PYTHONIOENCODING", "utf-8")
    起 = time.time()
    try:
        r = subprocess.run(命令, cwd=str(目录), capture_output=True, env=环境, timeout=步["超时秒"])
    except subprocess.TimeoutExpired:
        return "失败", time.time() - 起, f"⏱ 超过 {步['超时秒']} 秒没跑完（死循环？）"
    用时 = time.time() - 起
    文 = (r.stdout + r.stderr).decode("utf-8", "replace")
    期望 = 步["期望"].strip()
    if r.returncode == 0:
        if 期望:
            if 期望.startswith("re:"):
                if not re.search(期望[3:], 文):
                    return "失败", 用时, f"输出里没有匹配「{期望[3:]}」的行\n{文}"
            elif 期望 not in 文:
                return "失败", 用时, f"输出里没有「{期望}」\n{文}"
        return "通过", 用时, 文
    # 本机环境受限（例如沙箱挡了某个系统程序）→ 明确说「环境受限」，不当悄悄通过
    跳过记号 = 步.get("环境跳过") or []
    if any(x in 文 for x in 跳过记号):
        return "环境受限", 用时, f"退出码 {r.returncode}（命中 env_skip）\n{文}"
    return "失败", 用时, f"退出码 {r.returncode}\n{文}"


def 尾(文: str, 行数: int = 20) -> str:
    """失败的输出只留最后几行 —— 报告要能一眼看出问题在哪。"""
    行 = [x for x in 文.strip().splitlines() if x.strip()]
    if len(行) <= 行数:
        return "\n".join(行)
    return "…（前略）\n" + "\n".join(行[-行数:])


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="下游回归（M201，M378 六项目）")
    ap.add_argument("--更新", action="store_true", help="强制重新 clone / 重新复制本地副本")
    ap.add_argument("--只", default="", help="只跑某个下游（按名字）")
    ap.add_argument("--引擎", choices=["rust", "python"], default="rust")
    ap.add_argument("--清单", action="store_true", help="只校验清单结构，不联网")
    ap.add_argument("--报告", default="", help="把 markdown 报告写到这个路径")
    ap.add_argument("--清单路径", default="", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    try:
        下游们 = 读清单(Path(args.清单路径) if args.清单路径 else None)
    except ValueError as e:
        print(f"错误：清单有问题 —— {e}", file=sys.stderr)
        return 1

    if args.清单:
        if not 下游们:
            print("清单里一个下游都没有（这不算错，但回归就没东西可跑了）")
            return 0
        print(f"清单 OK：{len(下游们)} 个下游")
        for 项 in 下游们:
            标 = "默认" if 项["默认"] else "外部"
            本地 = f"  本地={项['本地路径']}" if 项["本地路径"] else ""
            print(f"  · {项['名字']}  [{标}] {len(项['步骤'])} 步{本地}  {项['地址']}")
            for s in 项["步骤"]:
                print(f"      - {s['名']}：{s['命令']}")
        return 0

    外部 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"
    跳过们 = []
    if args.只:
        下游们 = [x for x in 下游们 if x["名字"] == args.只]
        if not 下游们:
            print(f"错误：清单里没有叫「{args.只}」的下游", file=sys.stderr)
            return 1
    elif not 外部:
        # 不设 JISHI_EXTERNAL_TESTS=1 ⇒ 只跑默认条目（CI 用：基石数据库），六项目显式开启
        保留 = []
        for x in 下游们:
            if x["默认"]:
                保留.append(x)
            else:
                跳过们.append(x["名字"])
        下游们 = 保留
    if not 下游们:
        if 跳过们:
            print(f"跳过 {len(跳过们)} 个外部下游：{('、'.join(跳过们))}")
            print("要跑六项目联动回归：设 JISHI_EXTERNAL_TESTS=1 再运行本工具")
        else:
            print("清单里一个下游都没有 —— 没什么可跑的")
        return 0

    try:
        显示名, 引擎, 源引擎 = 找引擎(args.引擎)
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        return 1

    基础环境 = None
    if 源引擎 is not None:
        引擎, 基础环境 = 准备垫片(源引擎)

    print(f"引擎：{显示名}（{(基础环境 or {}).get('JISHI_BIN', 引擎[0])}）")
    extra = f"（六项目，跳过 {len(跳过们)} 个）" if 跳过们 else ""
    print(f"下游：{len(下游们)} 个{extra}" + ("，强制更新" if args.更新 else ""))
    报告 = ["# 下游回归报告", "", f"- 引擎：{显示名}",
            f"- 条目：{len(下游们)}" + (f"（未跑 {len(跳过们)} 个外部条目：{'、'.join(跳过们)}）" if 跳过们 else ""), ""]
    if 跳过们:
        报告 += [f"> 跳过外部条目（设 `JISHI_EXTERNAL_TESTS=1` 才跑）：{'、'.join(跳过们)}", ""]
    失败数 = 0
    环境受限数 = 0
    总起 = time.time()
    for 项 in 下游们:
        print(f"\n== {项['名字']} ==")
        报告 += [f"## {项['名字']}", ""]
        try:
            目录 = 准备(项, args.更新)
        except RuntimeError as e:
            print(f"  ❌ 准备失败：{e}")
            报告 += [f"❌ 准备失败：{e}", ""]
            失败数 += 1
            continue
        报告 += ["| 步骤 | 结果 | 用时 |", "|---|---|---|"]
        for 步 in 项["步骤"]:
            状态, 用时, 文 = 跑一步(项["名字"], 目录, 步, 引擎, 显示名, 基础环境)
            标记 = {"通过": "✅", "失败": "❌", "环境受限": "⚠️"}[状态]
            期望 = f"（期望含「{步['期望']}」）" if 步["期望"] else ""
            print(f"  {标记} {步['名']}  {用时:.1f}s" + (f"  [{状态}]" if 状态 != "通过" else ""))
            if 状态 == "通过":
                报告 += [f"| {步['名']} | ✅{期望} | {用时:.1f}s |"]
            elif 状态 == "环境受限":
                环境受限数 += 1
                print("    环境受限（不计失败，需人工/换环境复核）：" + 尾(文, 3).replace("\n", " | ")[:200])
                报告 += [f"| {步['名']} | ⚠️ 环境受限（env_skip） | {用时:.1f}s |", ""]
                报告 += ["```", 尾(文, 12), "```", ""]
            else:
                失败数 += 1
                print(尾(文, 12))
                报告 += [f"| {步['名']} | ❌ 失败 | {用时:.1f}s |", ""]
                报告 += ["```", 尾(文, 30), "```", ""]
        报告.append("")

    总 = time.time() - 总起
    print(f"\n{'=' * 60}")
    if 失败数:
        print(f"❌ {失败数} 步失败（{总:.1f} 秒）—— 下游被这一版语言弄坏了，先别发")
        报告 = ["", f"**❌ {失败数} 步失败**（{总:.1f} 秒）"] + 报告
    else:
        尾注 = f"，⚠️ {环境受限数} 步环境受限（需人工/换环境复核）" if 环境受限数 else ""
        print(f"✅ 全部通过（{总:.1f} 秒）{尾注}")
        报告 = ["", f"**✅ 全部通过**（{总:.1f} 秒）{尾注}"] + 报告

    if args.报告:
        出 = Path(args.报告)
        出.parent.mkdir(parents=True, exist_ok=True)
        出.write_text("\n".join(报告), encoding="utf-8", newline="\n")
        print(f"报告：{出}")
    return 1 if 失败数 else 0


if __name__ == "__main__":
    raise SystemExit(main())
