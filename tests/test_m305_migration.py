# -*- coding: utf-8 -*-
"""M305 · 把 `中文字形数据集` 整体迁到 0.4（**这才是验收**）。

数据集在仓库外（`D:/code/中文字形数据集`，字体文件不进仓库）⇒ 本判据**找不到就 skip**；
在本地机器上它检查迁移后的真实产物（工具 / 位图 / 特征 / 报告）。

## 检查五件事（对应路径图 §8.6 五条判据）

1. **工具**：`工具/` 顶层没有 `.ps1`（三个旧 PowerShell 脚本留档在 `工具/历史/`），
   一条链三个脚本都在（`构建数据集.jsh` → `校验判定.jsh` → `训练.jsh`），另有 `出对照图.jsh`；
2. **位图**：`数据集/位图/<字体>/<字号>/<字>_<码点>.png` 共 **1168** 张，旧的
   `样本位图.json` 已退出数据集（留档在历史），代表 PNG 与 M302 金标准位图逐像素相同；
3. **复算一致**：新的 `数据集/字符特征.csv` 与 0.3.9 旧版（历史存档）**逐列逐格完全相等**
   —— 36 列 × 1168 行，这是 `图像` 原语替换手搓算法后的回归基准；
4. **规则法**：`校验明细.csv` 算出的跨风格准确率与 `校验报告.md` / `训练报告.md` 对得上
   （黑族留出 85.6%、宋族留出 83.6%）；
5. **训练报告如实**：`报告/训练报告.md` 有规则法 vs 训练法并排表、写清结论（当前训练法
   低于规则法：78.5% vs 84.6%）；两个模型文件是 `JTRN` v1 且末尾 SHA-256 对得上。
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
数据集 = Path(r"D:\code\中文字形数据集")

pytestmark = pytest.mark.skipif(
    not 数据集.is_dir(),
    reason=r"没有外部的 中文字形数据集（D:\code\中文字形数据集）——字体/数据集不进仓库，CI 上 skip",
)


def _工具(name: str) -> Path:
    return 数据集 / "工具" / name


def _读csv(p: Path):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def _读字典csv(p: Path):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


# ===========================================================================
# ① 工具：顶层没有 .ps1；链上的三个 .jsh 都在
# ===========================================================================

def test_工具顶层没有ps1_旧脚本留档在历史():
    顶层 = sorted(p.name for p in _工具目录().glob("*.ps1"))
    assert 顶层 == [], f"工具/ 顶层还有 PowerShell 脚本：{顶层}"
    for 名 in ("构建数据集.jsh", "校验判定.jsh", "训练.jsh", "出对照图.jsh"):
        p = _工具(名)
        assert p.is_file(), f"缺工具 {p}"
    历史 = 数据集 / "工具" / "历史"
    for 名 in ("栅格化.ps1", "出对照图.ps1", "查字体许可.ps1"):
        assert (历史 / 名).is_file(), f"历史留档缺 {名}"
    assert (历史 / "0.3.9" / "构建数据集.jsh").is_file()
    assert (历史 / "0.3.9" / "校验判定.jsh").is_file()
    assert (历史 / "0.3.9" / "样本位图.json").is_file()
    assert (历史 / "0.3.9" / "字符特征.csv").is_file()


def _工具目录() -> Path:
    return 数据集 / "工具"


def test_迁移后的脚本真的走0点4原语():
    建 = _工具("构建数据集.jsh").read_text(encoding="utf-8")
    for 词 in ("字体.栅格化", "图像.读", "图像.写", "图像.孔洞数", "图像.连通域",
               "图像.投影", "图像.下采样", "图像.二值"):
        assert 词 in 建, f"构建数据集.jsh 没用上 {词}"
    assert "pwsh" not in 建.lower() and "powershell" not in 建.lower()
    校 = _工具("校验判定.jsh").read_text(encoding="utf-8")
    assert "读字典表格" in 校 and '"字号": "小数"' in 校, "校验判定没有用带类型的读表（B5）"
    assert "r[k] = 小数(r[k])" not in 校, "B5 之后不该再有手工把整列转小数的循环"
    训 = _工具("训练.jsh").read_text(encoding="utf-8")
    for 词 in ("训练.序列", "训练.编译", "训练.跑", "训练.评估", "训练.存", "训练.载"):
        assert 词 in 训, f"训练.jsh 没用上 {词}"


# ===========================================================================
# ② PNG 位图（1168 张），且代表样本与 M302 金标准逐像素相同
# ===========================================================================

def _码点名(字: str) -> str:
    return f"{字}_{ord(字)}.png"


def test_位图是1168张PNG_旧JSON退出数据集():
    根 = 数据集 / "数据集" / "位图"
    pngs = sorted(根.rglob("*.png"))
    assert len(pngs) == 1168, f"PNG 位图应有 1168 张，实际 {len(pngs)}"
    assert not (数据集 / "数据集" / "样本位图.json").exists(), "旧的 样本位图.json 还在（应已归档到 工具/历史/0.3.9/）"
    assert not (数据集 / "数据集" / "字符清单.json").exists(), "字符清单.json 已不再需要"
    # 8 个（字体, 字号）子目录各 146 张，文件名＝字_码点.png
    清单 = [r["字"] for r in _读字典csv(数据集 / "数据集" / "字符清单.csv")]
    assert len(清单) == 146
    字体们 = [p.name for p in sorted(根.iterdir()) if p.is_dir()]
    assert len(字体们) == 4, 字体们
    for 体 in 字体们:
        for 号 in ("64", "256"):
            d = 根 / 体 / 号
            assert d.is_dir(), f"缺位图目录 {d}"
            assert sorted(p.name for p in d.glob("*.png")) == sorted(_码点名(c) for c in 清单)


def test_代表PNG与M302金标准位图逐像素相同():
    from oracle.jishi.stdlib import 图像 as 图模

    with gzip.open(ROOT / "tests" / "fixtures" / "image" / "m302_golden.json.gz",
                   "rt", encoding="utf-8") as f:
        夹具 = json.load(f)
    # 每个 (字体, 字号) 取第一条，覆盖 4 字体 × 2 字号
    选 = {}
    for 行 in 夹具["行"]:
        字, 字体, 字号, _孔, _块, _横, _竖, _两, _签, 位图 = 行
        选.setdefault((字体, 字号), 行)
    assert len(选) == 8
    for (字体, 字号), 行 in 选.items():
        字, 位图 = 行[0], 行[9]
        p = 数据集 / "数据集" / "位图" / 字体 / str(字号) / _码点名(字)
        图 = 图模.读(str(p))
        assert 图.宽 == 64 and 图.高 == 64, p
        像素 = 图.像素
        通道 = 图.通道
        位 = []
        for i in range(64 * 64):
            v = 像素[i * 通道] if 通道 > 1 else 像素[i]
            位.append(1 if v >= 128 else 0)
        # 金标准 hex：每字节 MSB 在前
        原 = bytes.fromhex(位图)
        参 = [1 if (b >> k) & 1 else 0 for b in 原 for k in range(7, -1, -1)]
        assert 位 == 参, (字, 字体, 字号, "PNG 与金标准位图不一致")


# ===========================================================================
# ③ 复算一致：新 字符特征.csv 与 0.3.9 旧版逐列逐格相同
# ===========================================================================

def test_新字符特征CSV与旧版逐列完全相同():
    新路 = 数据集 / "数据集" / "字符特征.csv"
    旧路 = 数据集 / "工具" / "历史" / "0.3.9" / "字符特征.csv"
    新 = _读csv(新路)
    旧 = _读csv(旧路)
    assert len(新) == len(旧) == 1169, (len(新), len(旧))     # 表头 + 1168 行
    assert 新[0] == 旧[0], "表头变了"
    assert len(新[0]) == 36, f"应有 36 列，实际 {len(新[0])}"
    for i, (a, b) in enumerate(zip(新[1:], 旧[1:]), 1):
        assert a == b, f"第 {i + 1} 行与旧版不同：\n新 {a}\n旧 {b}"
    # 文件本身也逐字节相同（表头 BOM 与行尾同一套写法）
    assert 新路.read_bytes() == 旧路.read_bytes(), "字符特征.csv 字节与旧版不同"


# ===========================================================================
# ④ 规则法成绩（从 校验明细.csv 复算，与报告 & 训练报告对得上）
# ===========================================================================

def _规则成绩():
    明 = _读字典csv(数据集 / "数据集" / "校验明细.csv")
    成绩 = {}
    for 关词, 名 in (("黑族", "留出黑族"), ("宋族", "留出宋族")):
        行们 = [r for r in 明 if 关词 in r["验证"]]
        assert len(行们) == 584, (名, len(行们))
        对 = sum(1 for r in 行们 if r["正确"] in ("真", "True", "true"))
        成绩[名] = 对 / len(行们)
    return 成绩


def _百分比(s: str) -> float:
    return float(s.strip().rstrip("%"))


def _训练报告表() -> dict:
    文本 = (数据集 / "报告" / "训练报告.md").read_text(encoding="utf-8")
    行们 = {}
    for 行 in 文本.splitlines():
        if 行.startswith("留出黑族") or 行.startswith("留出宋族") or 行.startswith("平均"):
            格 = 行.split()
            assert len(格) == 5, 行
            名, 样本, 规则, 训练, 差 = 格
            行们[名] = {
                "样本": int(样本),
                "规则": _百分比(规则),
                "训练": _百分比(训练),
                "差": float(差),
            }
    return 行们


def test_校验报告与规则法复算一致():
    成绩 = _规则成绩()
    assert f"{成绩['留出黑族'] * 100:.1f}" == "85.6", 成绩
    assert f"{成绩['留出宋族'] * 100:.1f}" == "83.6", 成绩
    报告 = (数据集 / "报告" / "校验报告.md").read_text(encoding="utf-8")
    assert "85.6%" in 报告 and "83.6%" in 报告 and "99.5%" in 报告


# ===========================================================================
# ⑤ 训练报告：规则法 vs 训练法并排、结论如实、模型文件合法
# ===========================================================================

def test_训练报告并排对照且结论如实():
    路 = 数据集 / "报告" / "训练报告.md"
    assert 路.is_file(), f"缺训练报告 {路}"
    文本 = 路.read_text(encoding="utf-8")
    成绩 = _规则成绩()
    表 = _训练报告表()
    assert set(表) == {"留出黑族", "留出宋族", "平均"}, 表
    assert 表["留出黑族"]["样本"] == 584 and 表["留出宋族"]["样本"] == 584
    assert 表["平均"]["样本"] == 1168
    # 规则法两列与 校验明细.csv 复算一致（85.6 / 83.6 / 84.6）
    assert abs(表["留出黑族"]["规则"] - round(成绩["留出黑族"] * 100, 1)) < 1e-9
    assert abs(表["留出宋族"]["规则"] - round(成绩["留出宋族"] * 100, 1)) < 1e-9
    平均规 = (成绩["留出黑族"] + 成绩["留出宋族"]) / 2 * 100
    assert abs(表["平均"]["规则"] - round(平均规, 1)) < 1e-9
    # 训练法两折的平均要自洽，差列是（训练−规则）
    for 名 in ("留出黑族", "留出宋族"):
        期望差 = round(表[名]["训练"] - 表[名]["规则"], 1)
        assert abs(表[名]["差"] - 期望差) <= 0.11, (名, 表[名], 期望差)
    平均训 = (表["留出黑族"]["训练"] + 表["留出宋族"]["训练"]) / 2
    assert abs(表["平均"]["训练"] - 平均训) <= 0.11
    # 结论必须和真实大小关系一致（赢了写赢、输了写输）
    有输 = "低于规则法" in 文本
    有赢 = ("不低于规则法" in 文本) or ("高于规则法" in 文本)
    assert 有输 or 有赢, "训练报告没有写清胜负结论"
    if 表["平均"]["训练"] < 表["平均"]["规则"]:
        assert 有输 and not 有赢, f"训练法平均低于规则法，报告应如实写「低于」：\n{文本}"
    else:
        assert 有赢 and not 有输, f"训练法平均不低于规则法，报告应如实写「不低于/高于」：\n{文本}"
    assert "每字只有 8 条样本" in 文本 or "每类训练样本只剩 4 条" in 文本


def test_训练模型文件是JTRN且末尾sha256对得上():
    路们 = [数据集 / "报告" / "模型-留出黑族.bin", 数据集 / "报告" / "模型-留出宋族.bin"]
    for 路 in 路们:
        assert 路.is_file(), f"缺模型文件 {路}"
        b = 路.read_bytes()
        assert b[:4] == b"JTRN", 路
        版本, 层数 = struct.unpack("<II", b[4:12])
        assert 版本 == 1 and 层数 >= 3, (版本, 层数)
        体, 摘 = b[:-32], b[-32:]
        assert hashlib.sha256(体).digest() == 摘, f"{路.name} 的 sha256 校验不过"


# ===========================================================================
# ⑥ 出对照图（0.4 用 字体/图像 重画的 PNG）
# ===========================================================================

def test_对照图PNG存在且尺寸可读():
    路 = 数据集 / "报告" / "易混对对照.png"
    assert 路.is_file(), f"缺对照图 {路}"
    b = 路.read_bytes()
    assert b[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    宽, 高 = struct.unpack(">II", b[16:24])
    assert 宽 >= 800 and 高 >= 400, (宽, 高)
