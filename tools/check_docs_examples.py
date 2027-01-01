#!/usr/bin/env python3
"""文档示例自检（M376 / 新官网 G7）：见 `tools/docs_examples.py` 的口径。

用法：
    python tools/check_docs_examples.py [--引擎 rust|py] [--可执行 路径] [--详]
                                        [--附加 <文件或目录>]... [--json]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import docs_examples as de  # noqa: E402


def main(argv: list[str]) -> int:
    引擎 = "rust"
    可执行 = None
    详 = "--详" in argv or "--verbose" in argv
    要json = "--json" in argv
    附加: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--引擎" and i + 1 < len(argv):
            引擎 = argv[i + 1]; i += 2
        elif a == "--可执行" and i + 1 < len(argv):
            可执行 = argv[i + 1]; i += 2
        elif a == "--附加" and i + 1 < len(argv):
            附加.append(argv[i + 1]); i += 2
        else:
            i += 1

    try:
        cmd, 实际 = de.找执行器(引擎, 可执行)
    except FileNotFoundError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2

    集 = de.收集全部(附加)
    单元 = 集["单元"]
    跳过 = 集["跳过"]
    失败: list[dict] = []
    通过数 = 0
    放行数 = 0
    旧写法数 = 0

    # 1) 旧写法扫描：所有单元 + 跳过的段都扫
    for u in 单元 + 跳过:
        命中 = de.扫描旧写法(u["代码"])
        if 命中:
            旧写法数 += len(命中)
            失败.append({"来源": u["来源"], "名称": u["名称"], "类别": u.get("类别", ""),
                         "原因": "旧写法：" + "；".join(命中)})
            if 详:
                print(f"  ✗ 旧写法 {u['来源']} · {u['名称']}：{'；'.join(命中)}")

    # 2) 真跑
    for u in 单元:
        rc, out, err = de.跑单元(u, cmd, ROOT)
        ok, why = de.判定(u, rc, out, err)
        if ok:
            if why.startswith("环境缺失"):
                放行数 += 1
                if 详:
                    print(f"  ○ 环境缺失放行 {u['来源']} · {u['名称']}")
            else:
                通过数 += 1
                if 详:
                    print(f"  ✓ {u['来源']} · {u['名称']}")
        else:
            失败.append({"来源": u["来源"], "名称": u["名称"], "类别": u.get("类别", ""),
                         "原因": why})
            if 详:
                print(f"  ✗ {u['来源']} · {u['名称']}：{why}")

    结果 = {
        "引擎": 实际,
        "单元数": len(单元),
        "通过": 通过数,
        "环境缺失放行": 放行数,
        "跳过段": len(跳过),
        "旧写法定": 旧写法数,
        "失败": 失败,
    }
    if 要json:
        print(json.dumps(结果, ensure_ascii=False, indent=2))
    else:
        for f in 失败:
            print(f"✗ {f['来源']} · {f['名称']}：{f['原因']}")
        print(f"文档示例自检（{实际}）：{len(单元)} 个单元，通过 {通过数}，"
              f"环境缺失放行 {放行数}，跳过 {len(跳过)} 段，失败 {len(失败)}")
        if 失败:
            print("❌ 文档示例自检没通过（旧写法 / 跑不通的示例必须修掉或登记到 TUTORIAL_SKIP）")
            return 1
        print("✓ 文档示例自检 0 失效")
    return 1 if 失败 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
