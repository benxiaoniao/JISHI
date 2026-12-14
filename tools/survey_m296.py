"""M296 普查：仓库里有几处「函数内漏写 `令` 的赋值」（B2）。

用法：`.venv/Scripts/python.exe tools/survey_m296.py [--全部]`

判据口径与 `declcheck` 完全一致（**同一个实现**，不是另写一份统计）——
普查出来的数字就是打开开关之后会报错的那些行。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from oracle.jishi import declcheck                                    # noqa: E402
from oracle.jishi.parser import parse_source                          # noqa: E402

#: 扫**整个仓库**的 `.jsh`（不从 `check_engines.SOURCES` 抄 —— 普查要覆盖
#: 仓库里每一份基石源码，包括 `tests/` 下没进语料的那几个、`tools/` 里的自测）。
目标 = (".",)
#: 跳过的：构建产物 / 依赖缓存 / 包示例（包的源码由 `localpkg` **展开进外壳函数**，
#: 它的顶层裸赋值在展开后才是函数体 —— 那不是用户写错，见 `declcheck` 文档）
跳过 = ("/.venv/", "/rust/target/", "/node_modules/", "/site/", "/dist/",
        "/build/", "/__pycache__/", "/examples/packages/", "/examples/desktop/")


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    全部 = "--全部" in argv
    文件们: list[Path] = []
    for d in 目标:
        p = ROOT / d
        if not p.exists():
            continue
        文件们 += sorted(p.rglob("*.jsh"))
    文件们 = [f for f in 文件们
              if not any(rel in f.as_posix() for rel in 跳过)]

    总数 = 0
    有问题的: list[tuple[Path, list]] = []
    解析不了 = 0
    for f in 文件们:
        try:
            prog = parse_source(f.read_text(encoding="utf-8"), str(f))
        except Exception:                                        # noqa: BLE001
            解析不了 += 1
            continue
        违规 = declcheck.扫描(prog)
        if 违规:
            有问题的.append((f, 违规))
            总数 += len(违规)

    print(f"扫了 {len(文件们)} 个 .jsh（{解析不了} 个解析不了，跳过）")
    print(f"「函数内漏写 令」共 **{总数}** 处，落在 **{len(有问题的)}** 个文件里")
    for f, 违规 in 有问题的:
        rel = f.relative_to(ROOT).as_posix()
        print(f"  {rel}  ({len(违规)})")
        if 全部:
            for v in 违规:
                print(f"      {v.line}:{v.col}  {v.name}  ← {v.外层}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
