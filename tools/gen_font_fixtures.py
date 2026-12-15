# -*- coding: utf-8 -*-
"""生成 `tests/fixtures/font/lxgw64.json`（M299 的字体参考位图）。

⚠️ **判据不依赖 PIL**：参考位图与答案都进仓库，测试只读那份 JSON。
这个脚本只在「参考要重新生成」时才用（换字体、换尺寸、换归一化口径）。

口径**必须与 `字体.栅格化` 一致**（见 `docs/设计决策.md` D151）：
    em 方框 → `尺寸 - 2*边距` 的方块，边距 = round(尺寸*0.03)，阈值 128。

用法：
    python tools/gen_font_fixtures.py [字体路径]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
默认字体 = Path(r"D:\code\中文字形数据集\数据来源\字体\LXGWWenKai-Regular.ttf")
默认CFF字体 = Path("C:/Users/benxi/AppData/Local/Microsoft/Windows/Fonts/SourceHanSansSC-Regular.otf")
字们 = list("永未口日人大天一二三十木本末禾米朱")
尺寸 = 64
边距 = round(尺寸 * 0.03)
阈值 = 128


def main(argv: list[str]) -> int:
    全部 = len(argv) > 1 and argv[1] == "--全部"
    字体 = Path(argv[1]) if (len(argv) > 1 and not 全部) else 默认字体
    输出目标 = ROOT / "tests" / "fixtures" / "font" / ("shs64.json" if "--cff" in argv else "lxgw64.json")
    if "--cff" in argv:
        字体 = 默认CFF字体
    if not 字体.is_file():
        print(f"找不到字体：{字体}", file=sys.stderr)
        return 2
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("要装 Pillow（只是生成参考图时需要，判据不需要）", file=sys.stderr)
        return 2
    满 = 尺寸 - 2 * 边距
    font = ImageFont.truetype(str(字体), 满)
    样本 = []
    for c in 字们:
        img = Image.new("L", (尺寸, 尺寸), 0)
        ImageDraw.Draw(img).text((边距, 边距 + 满), c, font=font, fill=255, anchor="ls")
        位 = [1 if img.getpixel((x, y)) >= 阈值 else 0 for y in range(尺寸) for x in range(尺寸)]
        十六 = []
        for y in range(尺寸):
            for x in range(0, 尺寸, 4):
                v = 0
                for k in range(4):
                    if y * 尺寸 + x + k < len(位) and 位[y * 尺寸 + x + k]:
                        v |= 1 << (3 - k)
                十六.append("0123456789abcdef"[v])
        样本.append({"字": c, "位图": "".join(十六)})
    文档 = {
        "说明": "M299 字体栅格化的参考位图：由 PIL/FreeType 渲染（口径与 `字体.栅格化` 相同："
                "em 方框 → 尺寸-2*边距，边距 = round(尺寸*0.03)，阈值 128）。"
                "由 `tools/gen_font_fixtures.py` 生成；判据不依赖 PIL。",
        "字体": 字体.name,
        "尺寸": 尺寸,
        "边距": 边距,
        "阈值": 阈值,
        "样本": 样本,
    }
    输出目标.parent.mkdir(parents=True, exist_ok=True)
    输出目标.write_text(json.dumps(文档, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写出 {输出目标}（{len(样本)} 个样本）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
