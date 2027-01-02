# -*- coding: utf-8 -*-
"""真实负载可脚本化清单（M380）：**重复次数 / 取最小 / 输出等价校验**。

0.4.2 的「真实负载」只有自举整编 / 对拍 / 批跑三样仓库内脚本；用户关心的
数据库、字形构建/校验、模板/框架循环没有统一的对比入口。本工具把能脚本化的
真实负载收成一份清单：

| 名字 | 脚本 | 依赖 | 重复 | 输出等价判据 |
|---|---|---|---|---|
| 数据库子集 | `bench/真实负载/数据库子集.jsh` | 仅本仓（内置 `数据库`） | 3 | 各轮 stdout sha256 逐字节同 |
| 模板渲染 | `bench/真实负载/模板渲染.jsh` | 仅本仓 | 3 | 各轮 stdout sha256 逐字节同 |
| 框架循环 | `bench/真实负载/框架循环.jsh` | 仅本仓 | 3 | 各轮 stdout sha256 逐字节同 |
| 字形构建 | `中文字形数据集/工具/构建数据集.jsh` | 兄弟项目（本地缓存副本） | 2 | stdout 含约定串 + 8 份产物 sha256 各轮同 |
| 字形校验 | `中文字形数据集/工具/校验判定.jsh` | 兄弟项目（本地缓存副本） | 2 | stdout 含「准确率 93.3%」+ 2 份产物 sha256 各轮同 |

口径：
- **计时包含进程启动**（同 `arch_baseline.py` 的真实负载口径）；每轮用
  `time.perf_counter()` 墙钟，取 **N 轮最小值**（`最小ms` 与逐轮 `轮ms` 都记）。
- **输出等价**：每轮 stdout 的 sha256 必须一致；外部字形项目另算关键产物
  sha256（运行前删旧产物，防陈旧文件冒充），任一轮不一致 → 该项 `等价=False`
  工具退出码 1。
- 外部项目**只读源码**：复制到 `build/真实负载/<项目名>` 缓存目录里跑，
  不碰兄弟仓库源码目录；兄弟项目不存在时该项记「跳过：缺外部项目」，不算失败。
- 引擎只用本仓 release 宿主（`JISHI_BIN` 可覆盖），**不用系统装的 jishi**。

用法：
    python tools/真实负载.py                          # 全部可用项（自包含 3 + 外部 2）
    python tools/真实负载.py --只 模板渲染 --轮数 1   # 冒烟/判据用
    python tools/真实负载.py --刷新缓存
    python tools/真实负载.py --输出 build/真实负载.json --并入 bench/arch_m380.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

EXE = ROOT / "rust" / "target" / "release" / (
    "jishi-rs.exe" if os.name == "nt" else "jishi-rs")
缓存根 = ROOT / "build" / "真实负载"

# 自包含负载（只依赖本仓；CI 也能跑）
自包含项 = [
    {"名字": "数据库子集", "脚本": "bench/真实负载/数据库子集.jsh", "重复": 3},
    {"名字": "模板渲染", "脚本": "bench/真实负载/模板渲染.jsh", "重复": 3},
    {"名字": "框架循环", "脚本": "bench/真实负载/框架循环.jsh", "重复": 3},
]

# 外部项目负载（兄弟项目存在才跑；源码只读，复制到缓存目录运行）
字形项目 = "中文字形数据集"
字形产物 = {
    "字形构建": [
        "数据集/字符特征.csv", "数据集/判定规则.json", "数据集/增广特征.csv",
        "数据集/字重增广.json", "数据集/厚薄增广特征.csv", "数据集/厚薄增广.json",
        "数据集/倾斜特征.csv", "报告/构建报告.md",
    ],
    "字形校验": ["报告/校验报告.md", "数据集/校验明细.csv"],
}
外部项 = [
    {"名字": "字形构建", "脚本": "工具/构建数据集.jsh", "重复": 2,
     "必须串": "完成。下一步：jishi 工具/校验判定.jsh", "产物": 字形产物["字形构建"]},
    {"名字": "字形校验", "脚本": "工具/校验判定.jsh", "重复": 2,
     "必须串": "准确率 93.3%", "产物": 字形产物["字形校验"]},
]


def _引擎(env_bin: str = "") -> Path:
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    if not EXE.is_file():
        raise SystemExit(f"找不到基石引擎：{EXE}\n先 `cd rust && cargo build --release`")
    return EXE


def _sha256(数据: bytes) -> str:
    return hashlib.sha256(数据).hexdigest()


def _文件sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for 块 in iter(lambda: f.read(1 << 20), b""):
            h.update(块)
    return h.hexdigest()


def 等价判定(输出sha们: list[str], 产物sha们: list[dict] | None = None) -> bool:
    """纯函数：各轮 stdout sha 全同（且若给了产物，各产物跨轮 sha 全同）。"""
    if not 输出sha们 or len(set(输出sha们)) != 1:
        return False
    if 产物sha们:
        名们 = set(产物sha们[0])
        if any(set(d) != 名们 for d in 产物sha们):
            return False
        for k in 名们:
            if len({d[k] for d in 产物sha们}) != 1:
                return False
    return True


def _环境() -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def 准备字形缓存(刷新: bool = False) -> tuple[Path | None, str]:
    """把兄弟项目 `中文字形数据集` 复制到缓存目录（不碰源码）；返回 (目录, 说明)。"""
    源 = ROOT.parent / 字形项目
    if not 源.is_dir():
        return None, f"缺外部项目：{源}"
    目标 = 缓存根 / 字形项目
    if 刷新 and 目标.is_dir():
        shutil.rmtree(目标)
    if not 目标.is_dir():
        目标.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(源, 目标, ignore=shutil.ignore_patterns(".tmp", ".git"))
    return 目标, ""


def 跑一项(项: dict, 轮数: int, 引擎: Path, cwd: Path) -> dict:
    """跑一项真实负载：`轮数` 轮取最小，校验 stdout/产物 sha 等价。"""
    轮ms: list[float] = []
    输出sha们: list[str] = []
    产物sha们: list[dict] = []
    末次输出 = ""
    失败 = ""
    产物 = 项.get("产物") or []
    for 轮 in range(max(1, 轮数)):
        for 相对 in 产物:
            p = cwd / 相对
            if p.is_file():
                p.unlink()
        t0 = time.perf_counter()
        r = subprocess.run(
            [str(引擎), 项["脚本"]], cwd=str(cwd), env=_环境(),
            capture_output=True, timeout=900)
        用时 = (time.perf_counter() - t0) * 1000.0
        轮ms.append(round(用时, 1))
        文 = r.stdout or b""
        输出sha们.append(_sha256(文))
        末次输出 = 文.decode("utf-8", "replace").strip()
        if r.returncode != 0:
            失败 = f"第 {轮 + 1} 轮退出码 {r.returncode}：{(r.stderr or b'').decode('utf-8', 'replace')[:200]}"
            break
        必须 = 项.get("必须串")
        if 必须 and 必须 not in 末次输出:
            失败 = f"第 {轮 + 1} 轮输出里没有约定串「{必须}」"
            break
        if 产物:
            哈希表 = {}
            for 相对 in 产物:
                p = cwd / 相对
                if not p.is_file():
                    失败 = f"第 {轮 + 1} 轮缺产物：{相对}"
                    break
                哈希表[相对] = _文件sha(p)
            if 失败:
                break
            产物sha们.append(哈希表)

    结果: dict = {
        "名字": 项["名字"],
        "类型": 项.get("类型", "自包含"),
        "脚本": 项["脚本"],
        "重复": max(1, 轮数),
        "轮ms": 轮ms,
        "最小ms": round(min(轮ms), 1) if 轮ms else None,
        "输出sha256": 输出sha们[0] if 输出sha们 else "",
        "输出等价": False,
        "失败": 失败,
    }
    if 产物:
        结果["产物sha256"] = 产物sha们[0] if 产物sha们 else {}
    结果["输出等价"] = (not 失败) and 等价判定(输出sha们, 产物sha们 if 产物 else None)
    摘要 = 末次输出.splitlines()[0] if 末次输出 else ""
    结果["摘要"] = 摘要[:200]
    return 结果


def 跑全部(只: set[str] | None, 轮数: int | None, 刷新缓存: bool,
           含外部: bool, 引擎: Path) -> dict:
    工作项: list[dict] = []
    for 基 in 自包含项:
        if 只 and 基["名字"] not in 只:
            continue
        项 = dict(基, 类型="自包含")
        n = 轮数 if 轮数 else 项["重复"]
        print(f"▶ {项['名字']}（{n} 轮，自包含）…", flush=True, file=sys.stderr)
        工作项.append(跑一项(项, n, 引擎, ROOT))
    if 含外部:
        缓存, 因 = 准备字形缓存(刷新缓存)
        for 基 in 外部项:
            if 只 and 基["名字"] not in 只:
                continue
            if 缓存 is None:
                工作项.append({
                    "名字": 基["名字"], "类型": "外部项目", "脚本": 基["脚本"],
                    "重复": 0, "轮ms": [], "最小ms": None, "输出sha256": "",
                    "输出等价": False, "跳过": 因,
                })
                print(f"⏭ {基['名字']}：{因}", flush=True, file=sys.stderr)
                continue
            项 = dict(基, 类型="外部项目")
            n = 轮数 if 轮数 else 项["重复"]
            print(f"▶ {项['名字']}（{n} 轮，外部项目缓存副本）…", flush=True, file=sys.stderr)
            工作项.append(跑一项(项, n, 引擎, 缓存))

    版本 = ""
    try:
        r = subprocess.run([str(引擎), "--version"], capture_output=True, input=b"", timeout=30)
        版本 = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    except Exception:                                      # noqa: BLE001
        pass
    return {
        "格式": "jishi-real-workloads",
        "版本": 1,
        "日期": datetime.now().strftime("%Y-%m-%d"),
        "引擎": 版本,
        "口径": "每项 N 轮取最小（墙钟，含进程启动）；各轮 stdout sha256 与关键产物 sha256 必须一致（输出等价）；外部字形项目在 build/真实负载 缓存副本里跑，不碰源码目录",
        "工作项": 工作项,
    }


def 摘要打印(结果: dict) -> None:
    print("\n== 真实负载（M380）==")
    for x in 结果["工作项"]:
        if x.get("跳过"):
            print(f"  ⏭ {x['名字']:<8} 跳过：{x['跳过']}")
            continue
        print(f"  {x['名字']:<8} 最小 {x['最小ms']:>8} ms（{x['重复']} 轮 {x['轮ms']}）"
              f" · 输出等价 {'✅' if x['输出等价'] else '❌'}"
              + (f" · {x['失败']}" if x.get("失败") else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="真实负载",
                                 description="M380 真实负载可脚本化清单（重复/取最小/输出等价）")
    ap.add_argument("--只", default="", help="只跑这些名字（逗号分隔：数据库子集,模板渲染,框架循环,字形构建,字形校验）")
    ap.add_argument("--轮数", type=int, default=0, help="覆盖每项默认重复次数（判据/冒烟用）")
    ap.add_argument("--刷新缓存", action="store_true", help="重新复制兄弟项目到缓存目录")
    ap.add_argument("--不含外部", action="store_true", help="只跑自包含 3 项（CI/判据用）")
    ap.add_argument("--引擎", default=os.environ.get("JISHI_BIN", ""), help="引擎路径（默认本仓 release 宿主）")
    ap.add_argument("--输出", default="", help="写结果 JSON 到这个路径")
    ap.add_argument("--并入", default="", help="把结果写进这份基线 JSON 的「真实负载脚本」节")
    ap.add_argument("--json", action="store_true", help="stdout 只打印 JSON")
    a = ap.parse_args(argv)

    引擎 = _引擎(a.引擎)
    只 = {x.strip() for x in a.只.split(",") if x.strip()} or None
    结果 = 跑全部(只, a.轮数 or None, a.刷新缓存, not a.不含外部, 引擎)

    if a.输出:
        p = Path(a.输出)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(结果, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写真实负载结果：{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}")
    if a.并入:
        p = Path(a.并入)
        if not p.is_absolute():
            p = ROOT / p
        基线 = json.loads(p.read_text(encoding="utf-8"))
        基线["真实负载脚本"] = 结果
        p.write_text(json.dumps(基线, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已并入基线：{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}（真实负载脚本）")
    if a.json:
        print(json.dumps(结果, ensure_ascii=False, indent=2))
    else:
        摘要打印(结果)
    坏 = [x for x in 结果["工作项"] if not x.get("跳过") and not x.get("输出等价")]
    return 0 if not 坏 else 1


if __name__ == "__main__":
    raise SystemExit(main())
