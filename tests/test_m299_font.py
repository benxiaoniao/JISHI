# -*- coding: utf-8 -*-
"""M299 · `字体`：TrueType（`glyf`）解析 + 光栅化。

## 判据分五层

1. **解析**：`度量` / `字形前进` / `包含` 与**测试里独立写的 struct 解析**对得上
   （不是拿实现自己比自己）；
2. **光栅化正确**：与 `tests/fixtures/font/lxgw64.json` 的参考位图逐像素比 ——
   参考由 **PIL/FreeType** 渲染（`tools/gen_font_fixtures.py` 生成，进仓库），
   口径与 `字体.栅格化` 相同（em 方框 → 64-2×2=60px，边距 2，阈值 128）；
3. **两宿主逐字节相同**：同一字、同一尺寸，Python 与 Rust 出的灰度像素**一模一样**；
4. **边界**：空字形（空格）全白、缺字报错并给「先判 `包含`」的提示、CFF 的 `.otf`
   **明确报错**（M300 才做）、`.ttc` / 非字体 / 不存在各有各的话；
5. **口径**：`边距` / `抗锯齿` 选项真的起作用；性能 100 次渲染 ≤ 5 秒。

## 🔴 关于「与 GDI+ 的 1168 条位图对拍」

路径图 §7.4 原来写的是「与 GDI+ 产出的 1168 条位图对拍（一致率 ≥99% / 平均 IoU ≥0.98）」。
落地时**实测发现两个前提不成立**（记在 D151 §6）：

* 金标准用的 4 个字体里，两个 `.otf` 是 **CFF 轮廓**（M300 的活）；
* 两个 Noto 是**可变字体**，`fvar` 的默认实例是 **wght=100（Thin）**，而 GDI+ 渲染的是
  **Regular（wght=400）** —— 那要走 `gvar` 增量，明确不在 M299 范围。用默认实例渲染出来的
  笔画只有 30/1000 em（约 1.8px），与金标准（约 5px）差得远。

⇒ 这一站改用 **FreeType（PIL）在同一张非可变 TTF（LXGW WenKai）上生成的参考位图**，
并**如实记录实测值**（路径图要求的「阈值先用第一版实测再写死实测值」）：
平均一致率 **0.988**、平均 IoU **0.92**、逐条最差一致率 **0.974**、最差 IoU **0.855**，
墨迹包围盒逐条差 **≤1px**（这是「几何对」的硬证据）。GDI+ 那 1168 条的对比随 M300（CFF）
与可变字体实例一起做。

## ⚠️ 字体文件不进仓库

字体有许可与体积问题（LXGW 25 MB、Noto 17–25 MB）⇒ 判据**找不到字体就 skip**，
CI 上这部分是空白（CHANGELOG 里记着）。能进仓库的只有「参考位图」这份纯数据。
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
夹具 = ROOT / "tests" / "fixtures" / "font" / "lxgw64.json"
数据集 = Path(r"D:\code\中文字形数据集")
#: 外部字体/数据集判据默认不跑（语言自身判据用仓库内夹具或系统字体即可）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"

sys.path.insert(0, str(ROOT))

需要exe = pytest.mark.skipif(
    not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）"
)

#: 系统自带的 TrueType（CI 上也有）：用来测解析/光栅化的**基础行为**。
_系统字体候选 = [
    r"C:\WINDOWS\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
]
系统字体 = next((p for p in _系统字体候选 if Path(p).is_file()), None)

lxgw = 数据集 / "数据来源" / "字体" / "LXGWWenKai-Regular.ttf"
noto无衬线 = Path(r"C:\WINDOWS\Fonts\NotoSansSC-VF.ttf")
noto衬线 = Path(r"C:\WINDOWS\Fonts\NotoSerifSC-VF.ttf")
思源黑 = Path(r"C:\Users\benxi\AppData\Local\Microsoft\Windows\Fonts\SourceHanSansSC-Regular.otf")

需要系统字体 = pytest.mark.skipif(系统字体 is None, reason="没有可用的系统 TrueType 字体")
需要lxgw = pytest.mark.skipif(
    not (外部开关 and lxgw.is_file()),
    reason=f"外部字体判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有 {lxgw} 才跑）")
需要noto = pytest.mark.skipif(not noto无衬线.is_file(), reason=f"没有字体：{noto无衬线}")
需要cff = pytest.mark.skipif(not 思源黑.is_file(), reason=f"没有 CFF 字体：{思源黑}")


def _路(p) -> str:
    return str(p).replace("\\", "/")


def _临时(源码: str) -> Path:
    import hashlib
    import tempfile

    p = Path(tempfile.gettempdir()) / (
        f"jishi_m299_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:12]}.jsh")
    p.write_text(源码, encoding="utf-8", newline="\n")
    return p


def _跑py(源码: str):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(_临时(源码))],
                       capture_output=True, env=env, cwd=str(ROOT), timeout=600)
    return (r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


def _跑rs(源码: str):
    r = subprocess.run([str(EXE), str(_临时(源码))], capture_output=True,
                       cwd=str(ROOT), timeout=600)
    return (r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


# ---------------------------------------------------------------------------
# 测试自己写的 struct 解析（独立于实现）
# ---------------------------------------------------------------------------

def _读表(路径: Path) -> dict:
    b = 路径.read_bytes()
    n = struct.unpack(">H", b[4:6])[0]
    表 = {}
    for i in range(n):
        o = 12 + i * 16
        tag = b[o:o + 4].decode("latin-1")
        off, ln = struct.unpack(">II", b[o + 8:o + 16])
        表[tag] = (off, ln)
    return {"数据": b, "表": 表}


def _度量(路径: Path) -> dict:
    t = _读表(路径)
    b, 表 = t["数据"], t["表"]
    head, hhea = 表["head"][0], 表["hhea"][0]
    return {
        "em": struct.unpack(">H", b[head + 18:head + 20])[0],
        "ascent": struct.unpack(">h", b[hhea + 4:hhea + 6])[0],
        "descent": struct.unpack(">h", b[hhea + 6:hhea + 8])[0],
        "行距": struct.unpack(">h", b[hhea + 8:hhea + 10])[0],
    }


def _前进(路径: Path, gid: int) -> int:
    t = _读表(路径)
    b, 表 = t["数据"], t["表"]
    hhea = 表["hhea"][0]
    nh = struct.unpack(">H", b[hhea + 34:hhea + 36])[0]
    i = gid if gid < nh else nh - 1
    return struct.unpack(">H", b[表["hmtx"][0] + i * 4: 表["hmtx"][0] + i * 4 + 2])[0]


def _字形号(路径: Path, 字: str) -> int:
    """cmap format 4 查一遍（测试独立实现，只支持 BMP）—— 用来核对 `包含`/`前进`。"""
    t = _读表(路径)
    b, 表 = t["数据"], t["表"]
    c = 表["cmap"][0]
    n = struct.unpack(">H", b[c + 2:c + 4])[0]
    sub = None
    for i in range(n):
        o = c + 4 + i * 8
        pid, eid, off = struct.unpack(">HHI", b[o:o + 8])
        if struct.unpack(">H", b[c + off:c + off + 2])[0] == 4 and (pid, eid) in ((3, 1), (0, 3)):
            sub = c + off
    assert sub, "测试自己的解析器也要找到 format 4"
    cp = ord(字)
    segx2 = struct.unpack(">H", b[sub + 6:sub + 8])[0]
    seg = segx2 // 2
    末端, 起点 = sub + 14, sub + 14 + segx2 + 2
    差值, 范围 = 起点 + segx2, 起点 + segx2 * 2
    for i in range(seg):
        if struct.unpack(">H", b[末端 + i * 2:末端 + i * 2 + 2])[0] >= cp:
            s = struct.unpack(">H", b[起点 + i * 2:起点 + i * 2 + 2])[0]
            if cp < s:
                return 0
            d = struct.unpack(">h", b[差值 + i * 2:差值 + i * 2 + 2])[0] & 0xFFFF
            ro = struct.unpack(">H", b[范围 + i * 2:范围 + i * 2 + 2])[0]
            if ro == 0:
                return (cp + d) & 0xFFFF
            址 = 范围 + i * 2 + ro + (cp - s) * 2
            g = struct.unpack(">H", b[址:址 + 2])[0]
            return 0 if g == 0 else (g + d) & 0xFFFF
    return 0


# ===========================================================================
# ① 解析：度量 / 前进 / 包含
# ===========================================================================

@需要系统字体
def test_度量与独立解析一致():
    期望 = _度量(Path(系统字体))
    码, 出, 错 = _跑py(f'导入 字体\n令 f = 字体.打开("{_路(系统字体)}")\n打印(字体.度量(f))\n')
    assert 码 == 0, 错
    got = eval(出.strip())                                   # noqa: S307 —— 就是本测试自己打的字典
    for k in ("em", "ascent", "descent", "行距"):
        assert got[k] == 期望[k], (k, got, 期望)


@需要系统字体
def test_包含与字形前进与独立解析一致():
    字们 = ["A", "g", "0", " "]
    源 = [f'导入 字体', f'令 f = 字体.打开("{_路(系统字体)}")']
    for c in 字们:
        源.append(f'打印(字体.包含(f, "{c}"), 字体.字形前进(f, "{c}"))')
    码, 出, 错 = _跑py("\n".join(源) + "\n")
    assert 码 == 0, 错
    for c, 行 in zip(字们, 出.strip().splitlines()):
        gid = _字形号(Path(系统字体), c)
        assert 行 == f"真 {_前进(Path(系统字体), gid)}", (c, gid, 行)


@需要noto
def test_可增补平面用cmap12_可变字体读默认实例():
    """Noto 是可变字体：`fvar` 默认实例 wght=100。这一站**只读默认实例**（不做 gvar）。"""
    码, 出, 错 = _跑py(f'导入 字体\n令 f = 字体.打开("{_路(noto无衬线)}")\n'
                     f'打印(字体.度量(f))\n打印(字体.包含(f, "未"))\n')
    assert 码 == 0, 错
    行 = 出.strip().splitlines()
    assert eval(行[0])["em"] == 1000, 行
    assert 行[1] == "真", 行


# ===========================================================================
# ② 光栅化：与参考位图（PIL/FreeType）对拍
# ===========================================================================

def _解位图(hexs: str, n: int = 64) -> list:
    bits = []
    for y in range(n):
        for ch in hexs[y * n // 4:(y + 1) * n // 4]:
            v = int(ch, 16)
            bits.extend([(v >> (3 - k)) & 1 for k in range(4)])
    return bits


def _包围盒(bits, n=64):
    xs = [x for y in range(n) for x in range(n) if bits[y * n + x]]
    ys = [y for y in range(n) for x in range(n) if bits[y * n + x]]
    return None if not xs else (min(xs), min(ys), max(xs), max(ys))


@需要lxgw
@需要exe
def test_与FreeType参考位图对拍_两宿主逐字节相同(tmp_path):
    """17 个字的灰度像素：① 两宿主**逐字节相同**；② 与参考位图的一致率 / IoU / 包围盒。

    ⚠️ 阈值是**实测后写死的**（见文件头与 D151 §6）：平均一致率 0.988、平均 IoU 0.92。
    这里留一点余量：平均一致率 ≥0.98、每条 ≥0.96、平均 IoU ≥0.90、包围盒差 ≤1px。
    """
    样本 = json.loads(夹具.read_text(encoding="utf-8"))["样本"]
    字们 = [x["字"] for x in 样本]
    出目录 = tmp_path / f"m299_{os.getpid()}"
    出目录.mkdir()

    def 跑(exe, 子目录):
        子目录.mkdir(exist_ok=True)
        源 = ["导入 字体", "导入 图像", "导入 文件", f'令 f = 字体.打开("{_路(lxgw)}")']
        for i, c in enumerate(字们):
            源.append(f'令 t{i} = 字体.栅格化(f, "{c}", 64)')
            源.append(f'文件.写字节("{_路(子目录)}/{i}.bin", 图像.像素字节(t{i}))')
        源.append('打印("ok")')
        if exe == "py":
            码, 出, 错 = _跑py("\n".join(源) + "\n")
        else:
            码, 出, 错 = _跑rs("\n".join(源) + "\n")
        assert 码 == 0, 错
        return [(子目录 / f"{i}.bin").read_bytes() for i in range(len(字们))]

    py = 跑("py", 出目录 / "py")
    rs = 跑("rs", 出目录 / "rs")

    一致率们, iou们, 盒差们 = [], [], []
    for hexs, r, p in zip(样本, rs, py):
        assert p == r, f"{hexs['字']}：两宿主像素不一致"
        ref = _解位图(hexs["位图"])
        mine = [1 if v >= 128 else 0 for v in r]
        一致率们.append(sum(1 for a, b in zip(ref, mine) if a == b) / len(ref))
        交 = sum(1 for a, b in zip(ref, mine) if a and b)
        并 = sum(1 for a, b in zip(ref, mine) if a or b)
        iou们.append(交 / 并 if 并 else 1.0)
        br, bm = _包围盒(ref), _包围盒(mine)
        if br and bm:
            盒差们.append(max(abs(a - b) for a, b in zip(br, bm)))

    assert min(一致率们) >= 0.96, ("逐条最差一致率", min(一致率们))
    assert sum(一致率们) / len(一致率们) >= 0.98, ("平均一致率", sum(一致率们) / len(一致率们))
    assert sum(iou们) / len(iou们) >= 0.90, ("平均 IoU", sum(iou们) / len(iou们))
    assert max(盒差们) <= 1, ("墨迹包围盒最大偏差（px）", max(盒差们))


# ===========================================================================
# ③ 边界：空字形 / 缺字 / 选项 / 坏文件 / CFF
# ===========================================================================

@需要系统字体
def test_空字形给出全白图():
    """空格这类「有字形号但没有轮廓」的字：给一张全 0 的图，不报错。"""
    码, 出, 错 = _跑py(
        f'导入 字体\n导入 图像\n令 f = 字体.打开("{_路(系统字体)}")\n'
        '令 t = 字体.栅格化(f, " ", 16)\n'
        '令 b = 图像.像素字节(t)\n'
        '令 s = 0\n'
        '遍历 v 在 b：\n    s = s + v\n'
        '打印(长度(b), s, 字体.包含(f, " "))\n')
    assert 码 == 0, 错
    assert 出.strip() == "256 0 真", 出


@需要系统字体
def test_缺字报错并提示先判包含():
    码, _, 错 = _跑py(f'导入 字体\n令 f = 字体.打开("{_路(系统字体)}")\n'
                    '打印(字体.栅格化(f, "🦄", 16))\n')
    assert 码 == 1, 错
    assert "不在这个字体里" in 错, 错
    assert "字体.包含" in 错, 错


@需要系统字体
def test_边距与抗锯齿选项真的起作用(tmp_path):
    源 = (f'导入 字体\n导入 图像\n令 f = 字体.打开("{_路(系统字体)}")\n'
          '函数 墨(t)：\n'
          '    令 s = 0\n'
          '    遍历 v 在 图像.像素字节(t)：\n'
          '        如果 v > 0：\n'
          '            s = s + 1\n'
          '    返回 s\n'
          '函数 只有极值(t)：\n'
          '    遍历 v 在 图像.像素字节(t)：\n'
          '        如果 (v != 0) 与 (v != 255)：\n'
          '            返回 假\n'
          '    返回 真\n'
          '令 a = 字体.栅格化(f, "A", 32, {"边距": 0})\n'
          '令 b = 字体.栅格化(f, "A", 32, {"边距": 4})\n'
          '令 c = 字体.栅格化(f, "A", 32, {"抗锯齿": 假})\n'
          '打印(墨(a) > 墨(b), 墨(b) > 0)\n'
          '打印(只有极值(c), 只有极值(a))\n')
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    assert 出.splitlines() == ["真 真", "真 假"], 出


@需要系统字体
def test_选项与尺寸的错法():
    头 = f'导入 字体\n令 f = 字体.打开("{_路(系统字体)}")\n'
    错们 = [
        ('打印(字体.栅格化(f, "A", 32, {"边柜": 2}))', "不认识的选项「边柜」"),
        ('打印(字体.栅格化(f, "A", 8, {"边距": 4}))', "边距要在 0 到 尺寸/2 之间"),
        ('打印(字体.栅格化(f, "A", 0))', "尺寸要在 1–4096 之间"),
        ('打印(字体.栅格化(f, "AB", 16))', "要**一个**字符"),
        ('打印(字体.栅格化(f, "", 16))', "收到空文本"),
        ('打印(字体.度量(3))', "要一个字体句柄"),
    ]
    for 句, 期望 in 错们:
        码, _, 错 = _跑py(头 + 句 + "\n")
        assert 码 == 1, (句, 错)
        assert 期望 in 错, (句, 错)


def test_坏文件各有各的话(tmp_path):
    (tmp_path / "假.ttf").write_bytes(b"not a font at all, just text")
    码, _, 错 = _跑py(f'导入 字体\n字体.打开("{_路(tmp_path / "假.ttf")}")\n')
    assert 码 == 1 and "不是 TrueType/OpenType 字体" in 错, 错
    码, _, 错 = _跑py('导入 字体\n字体.打开("D:/没有这个目录/x.ttf")\n')
    assert 码 == 1 and "找不到文件" in 错, 错
    # .ttc（字体集合）要明确拒绝，而不是当成单个字体乱读
    ttc = Path(r"C:\WINDOWS\Fonts\msyh.ttc")
    if ttc.is_file():
        码, _, 错 = _跑py(f'导入 字体\n字体.打开("{_路(ttc)}")\n')
        assert 码 == 1 and "字体集合" in 错, 错


@需要cff
def test_CFF字体现在能打开_轮廓报CFF():
    """M299 时 `打开` 对 CFF 明确报错；**M300 起支持了**（这里改成正向判据）。"""
    码, 出, 错 = _跑py(
        f'导入 字体\n令 f = 字体.打开("{_路(思源黑)}")\n'
        f'打印(字体.度量(f)["轮廓"], 字体.包含(f, "未"))\n')
    assert 码 == 0, 错
    assert 出.strip() == "CFF 真", 出


# ===========================================================================
# ④ 性能：100 次 64px 栅格化 ≤ 5 秒（整表 1168 条的外推）
# ===========================================================================

@需要系统字体
@需要exe
@pytest.mark.计时
def test_性能_一百次渲染不超过五秒():
    字们 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    源 = [f'导入 字体', f'令 f = 字体.打开("{_路(系统字体)}")', '令 t = 0']
    for i in range(100):
        源.append(f'令 g{i} = 字体.栅格化(f, "{字们[i % len(字们)]}", 64)')
        源.append(f't = t + 图像.宽(g{i})')
    源.append('打印(t)')
    # 图像.宽 要导入
    源.insert(1, '导入 图像')
    开始 = time.perf_counter()
    码, 出, 错 = _跑rs("\n".join(源) + "\n")
    用时 = time.perf_counter() - 开始
    assert 码 == 0, 错
    assert 出.strip() == "6400", 出
    assert 用时 <= 5.0, f"100 次 64px 渲染用了 {用时:.1f} 秒（> 5 秒）"


# ===========================================================================
# ⑤ 语言卡
# ===========================================================================

def test_语言卡里有字体这一节():
    from oracle.jishi.ai import build_lang_spec, render_ai_card

    规格 = build_lang_spec()
    模块 = {m["module"]: m for m in 规格["stdlib"]}
    assert "字体" in 模块
    # M311：`载入`（给图形文字注册字族）
    assert [f["name"] for f in 模块["字体"]["functions"]] == [
        "打开", "度量", "包含", "字形前进", "栅格化", "载入"]
    for f in 模块["字体"]["functions"]:
        assert f["doc"].strip(), f"「字体.{f['name']}」没有说明"
    卡 = render_ai_card(模块="字体")
    assert "### `字体`" in 卡
    assert "字体.栅格化" in 卡
    assert "CFF" in 卡
