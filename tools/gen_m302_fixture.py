# -*- coding: utf-8 -*-
"""M302：生成图像处理原语的全量金标准夹具 `tests/fixtures/image/m302_golden.json.gz`。

数据来源（仓库外）：`中文字形数据集/数据集/样本位图.json` 与 `字符特征.csv` ——
后者是 0.3.9 跑出来的回归基准。本脚本把两者按 (字, 字体, 字号) 拼成紧凑夹具进仓库，
**判据不依赖外部数据集**（CI 上也能跑）。

用法：

    python tools/gen_m302_fixture.py [数据集目录]

默认数据集目录是 `D:/code/中文字形数据集`。
"""

from __future__ import annotations

import csv
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
默认数据集 = Path("D:/code/中文字形数据集")


def main(argv: list[str]) -> int:
    数据集 = Path(argv[1]) if len(argv) > 1 else 默认数据集
    位图路 = 数据集 / "数据集" / "样本位图.json"
    特征路 = 数据集 / "数据集" / "字符特征.csv"
    if not 位图路.is_file() or not 特征路.is_file():
        print(f"找不到数据集文件：{位图路} / {特征路}", file=sys.stderr)
        return 2
    样本 = json.loads(位图路.read_text(encoding="utf-8"))["样本"]
    行们 = list(csv.DictReader(特征路.open(encoding="utf-8-sig")))
    索引 = {(x["字"], x["字体"], int(x["字号"])): x for x in 样本}
    out = []
    for r in 行们:
        键 = (r["字"], r["字体"], int(r["字号"]))
        x = 索引[键]
        out.append([
            r["字"], r["字体"], int(r["字号"]),
            int(float(r["孔洞"])), int(float(r["连通块"])),
            float(r["横穿"]), float(r["竖穿"]), float(r["两横比"]),
            r["签名"], x["位图"],
        ])
    文档 = {
        "说明": "M302 图像处理原语的全量金标准：由 `中文字形数据集` 的 0.3.9 产出的 "
                "`数据集/字符特征.csv` + `数据集/样本位图.json` 拼成（tools/gen_m302_fixture.py 生成）。"
                "每行 = [字, 字体, 字号, 孔洞, 连通块, 横穿, 竖穿, 两横比, 签名, 位图hex]。"
                "位图一律 64×64（每字节 MSB 在前，4096 位 = 1024 个十六进制字符）。"
                "孔洞/连通块/横穿/竖穿 是整数（CSV 写作 3.0）；两横比 CSV 只存 4 位小数"
                "（对 CSV 容差 5e-5；另与直接算出的精确值核到 1e-12）。",
        "条数": len(out),
        "行": out,
    }
    路径 = ROOT / "tests" / "fixtures" / "image" / "m302_golden.json.gz"
    路径.parent.mkdir(parents=True, exist_ok=True)
    原始 = json.dumps(文档, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    路径.write_bytes(gzip.compress(原始, 9, mtime=0))
    print(f"写出 {路径}（{len(out)} 条，原始 {len(原始)} 字节，压缩 {路径.stat().st_size} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
