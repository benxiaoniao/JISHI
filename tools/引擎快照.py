# -*- coding: utf-8 -*-
"""执行器快照：把**每个语料在真 CLI 下的可观察行为**存成一份可以 diff 的档案。

用途有两个，都是「换执行器不改行为」这件事的证据：

1. **拆除前拍一张**（M287 退 C VM）：`--出 build/cvm退役前`；
2. **拆除后再拍一张**，`--对拍 旧 新` —— **逐语料比 stdout / stderr / 退出码**。

为什么不直接看 `check_engines`：那个工具比的是「各执行器互相一致」，
**它绿不说明行为没变**（一起变也能绿）。这里的基准是**用户真正跑出来的那份**：
Rust 宿主 `jishi-rs <脚本>`（正式 CLI）的 stdout + stderr + 退出码。
（M382 起从 `python -m oracle.jishi.cli` 改为 Rust 宿主——Python 执行器退场。）

## 三条口径（照 `check_engines` 抄，别自己另立一套）

1. **每个语料一个私有 cwd**：教程类语料会读写 `账本.csv` / `成绩.csv` 之类，
   在仓库根里跑会互相污染（第一台引擎读到翻倍数据 → 假红）。源文件按**同名相对路径**
   复制进私有目录，所以报错里的文件名与平时一模一样。
2. **`JISHI_NO_GUI=1`**：开窗口的语料在无人值守下必卡。
3. **stdin 钉成空**：有示例会 `输入()`，不钉就挂在终端上读输入。

## 允许出现的差异（写在报告里，不是「忽略」）

- **语料增删**：M287 之后 `frontend_cases/01_超范围整数.jsh` 归历史 —— 那是**事先列清单**
  的差异，报告会把它单独列出来（`只在旧` / `只在新`）。

用法：
    python tools/引擎快照.py --出 build/cvm退役前
    python tools/引擎快照.py --出 build/cvm退役后
    python tools/引擎快照.py --对拍 build/cvm退役前 build/cvm退役后
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

#: 语料来源。与 `tools/check_engines.py` 的 `SOURCES` **同一份口径** ——
#: 直接借它的 `_corpora()`，免得两处名单漂移（那边删掉 C VM 之后仍然可用）。
SOURCES = [
    "examples/tutorial/*.jsh",
    "examples/**/*.jsh",
    "tests/error_cases/*.jsh",
    "tests/frontend_cases/*.jsh",
    "tools/自测.jsh",
]


def _corpora() -> list[str]:
    import check_engines as CE          # noqa: E402  —— 只在函数里借，避免顶层耦合

    return CE._corpora()


def _宿主() -> Path:
    """Rust 宿主（正式 CLI）：`rust/target/release/jishi-rs[.exe]`。"""
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


def _跑一个(path: str, rel: str, 根: Path) -> dict:
    d = 根 / rel.replace("/", "__")
    (d / Path(rel).parent).mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, d / rel)
    环境 = dict(os.environ, JISHI_NO_GUI="1", PYTHONIOENCODING="utf-8")
    环境.pop("JISHI_FRONTEND", None)    # 别让外部环境把前端换了
    宿主 = _宿主()
    try:
        r = subprocess.run(
            [str(宿主), rel],
            cwd=str(d), env=环境, input=b"", capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        # 有的语料本来就是**服务器 / 死循环**（`examples/projects/小网站`）：
        # 记成「超时」而不是让整张快照崩掉 —— 两边都超时就是「行为没变」。
        return {"码": None, "超时": True, "stdout": "", "stderr": ""}
    return {
        "码": r.returncode,
        "stdout": r.stdout.decode("utf-8", "replace"),
        "stderr": r.stderr.decode("utf-8", "replace"),
    }


def 拍(出: Path) -> int:
    出.mkdir(parents=True, exist_ok=True)
    结果: dict[str, dict] = {}
    临时根 = Path(tempfile.mkdtemp(prefix="jishi_snapshot_"))
    try:
        for path in _corpora():
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            结果[rel] = _跑一个(path, rel, 临时根)
    finally:
        shutil.rmtree(临时根, ignore_errors=True)

    (出 / "语料快照.json").write_text(
        json.dumps(结果, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8", newline="\n")

    行们 = []
    for rel, v in sorted(结果.items()):
        摘要 = hashlib.sha256(
            (str(v["码"]) + "\x00" + v["stdout"] + "\x00" + v["stderr"])
            .encode("utf-8")).hexdigest()[:16]
        码 = "超" if v["码"] is None else f"{v['码']:>2}"
        行们.append(f"{摘要}  {码}  {rel}")
    (出 / "语料摘要.txt").write_text("\n".join(行们) + "\n",
                                   encoding="utf-8", newline="\n")
    print(f"✅ 拍了 {len(结果)} 个语料 → {出}（语料快照.json / 语料摘要.txt）")
    return 0


def 对拍(旧: Path, 新: Path) -> int:
    a = json.loads((旧 / "语料快照.json").read_text(encoding="utf-8"))
    b = json.loads((新 / "语料快照.json").read_text(encoding="utf-8"))
    只在旧 = sorted(set(a) - set(b))
    只在新 = sorted(set(b) - set(a))
    不同 = [rel for rel in sorted(set(a) & set(b)) if a[rel] != b[rel]]

    print(f"旧 {len(a)} 个 / 新 {len(b)} 个 / 共有 {len(set(a) & set(b))} 个")
    if 只在旧:
        print(f"\n只在旧（{len(只在旧)}）—— 事先列过清单吗？")
        for rel in 只在旧:
            print(f"  - {rel}")
    if 只在新:
        print(f"\n只在新（{len(只在新)}）")
        for rel in 只在新:
            print(f"  + {rel}")
    if 不同:
        print(f"\n❌ 行为不同 {len(不同)} 个：")
        for rel in 不同[:20]:
            va, vb = a[rel], b[rel]
            print(f"  ✗ {rel}  退出码 {va['码']} → {vb['码']}")
            for 段 in ("stdout", "stderr"):
                if va[段] != vb[段]:
                    甲 = va[段].splitlines()
                    乙 = vb[段].splitlines()
                    for i in range(max(len(甲), len(乙))):
                        x = 甲[i] if i < len(甲) else "<无>"
                        y = 乙[i] if i < len(乙) else "<无>"
                        if x != y:
                            print(f"      {段} 第 {i + 1} 行：{x!r} → {y!r}")
                            break
        if len(不同) > 20:
            print(f"  … 还有 {len(不同) - 20} 个")
        return 1
    print("\n✅ 共有语料的 stdout / stderr / 退出码**逐字相同**")
    return 0


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="语料行为快照 / 对拍")
    ap.add_argument("--出", help="拍一张快照到这个目录")
    ap.add_argument("--对拍", nargs=2, metavar=("旧", "新"), help="比较两份快照")
    args = ap.parse_args(argv)
    if args.对拍:
        return 对拍(Path(args.对拍[0]), Path(args.对拍[1]))
    if args.出:
        return 拍(Path(args.出))
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
