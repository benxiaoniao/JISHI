# -*- coding: utf-8 -*-
"""M300 · `字体` 的 CFF 分支：Type 2 charstring（`.otf`，思源黑/宋那种 CID 键字体）。

## 这一站补的是 M299 明确留的缺口

M299 只做了 TrueType（`glyf`）；CFF 的 `.otf` 在 `打开` 时就明确报错「留到 M300」。
现在补上：CFF 表结构（Header / Name / Top DICT / String / Global Subrs / CharStrings /
Private + Local Subrs / **FDArray + FDSelect** / FontMatrix）+ Type 2 算子
（moveto / lineto / curveto 家族 / callsubr / callgsubr / return / endchar /
stem / hintmask / flex 家族）。

## 判据分四层

1. **解析**：`度量` / `包含` / `字形前进` 与测试里**独立写的 struct 解析**对得上；
   `度量["轮廓"]` 必须报 `"CFF"`；
2. **光栅化**：与 `tests/fixtures/font/shs64.json` 的参考位图比（PIL/FreeType 渲染，
   口径与 `字体.栅格化` 相同）—— 平均一致率 ≥0.97、每条 ≥0.95、平均 IoU ≥0.88、
   墨迹包围盒差 ≤1px；
3. **两宿主逐字节相同**（17 个字，同一份 CFF 解释器在 Rust / Python 各写一遍）；
4. **边界**：CFF 版本不是 1 明确报错；`.otf` 与 `.ttf` 同一条 `栅格化` 口径（都是
   1 通道灰度、em 方框映射）。

## 🔴 与 GDI+ 金标准的关系（接着 D151 §4 的账）

思源黑/宋是**静态** CFF 字体（不是可变字体），所以 M299 里那条「GDI+ 1168 条」的
CFF 半边这一站能算了：实测前 20 条 **平均一致率 0.954 / 包围盒差 ≤1px**，
剩下的差距是 GDI+ 的 hinting（竖笔吸到整像素）—— 与 glyf 那半边同因。
GDI+ 全量的数字随 M305（数据集迁移）一起出；本判据用 FreeType 参考图（CI 可复现、
不依赖字体安装）。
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
夹具 = ROOT / "tests" / "fixtures" / "font" / "shs64.json"
思源黑 = Path("C:/Users/benxi/AppData/Local/Microsoft/Windows/Fonts/SourceHanSansSC-Regular.otf")
思源宋 = Path("C:/Users/benxi/AppData/Local/Microsoft/Windows/Fonts/SourceHanSerifCN-Regular-1.otf")

sys.path.insert(0, str(ROOT))

需要exe = pytest.mark.skipif(
    not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）")
需要字体 = pytest.mark.skipif(
    not 思源黑.is_file(), reason=f"没有 CFF 字体：{思源黑}（字体不进仓库）")
需要宋 = pytest.mark.skipif(
    not 思源宋.is_file(), reason=f"没有 CFF 字体：{思源宋}（字体不进仓库）")


def _路(p) -> str:
    return str(p).replace("\\", "/")


def _临时(源码: str) -> Path:
    import hashlib
    import tempfile

    p = Path(tempfile.gettempdir()) / (
        f"jishi_m300_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:12]}.jsh")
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

def _表(路径: Path) -> dict:
    b = 路径.read_bytes()
    n = struct.unpack(">H", b[4:6])[0]
    表 = {}
    for i in range(n):
        o = 12 + i * 16
        表[b[o:o + 4].decode("latin-1")] = struct.unpack(">II", b[o + 8:o + 16])
    return {"b": b, "表": 表}


def _度量(路径: Path) -> dict:
    t = _表(路径)
    b = t["b"]
    head, hhea = t["表"]["head"][0], t["表"]["hhea"][0]
    return {"em": struct.unpack(">H", b[head + 18:head + 20])[0],
            "ascent": struct.unpack(">h", b[hhea + 4:hhea + 6])[0],
            "descent": struct.unpack(">h", b[hhea + 6:hhea + 8])[0],
            "行距": struct.unpack(">h", b[hhea + 8:hhea + 10])[0],
            "轮廓": "CFF"}


def _字形号(路径: Path, 字: str) -> int:
    t = _表(路径)
    b = t["b"]
    c = t["表"]["cmap"][0]
    n = struct.unpack(">H", b[c + 2:c + 4])[0]
    sub = None
    for i in range(n):
        o = c + 4 + i * 8
        pid, eid, off = struct.unpack(">HHI", b[o:o + 8])
        if struct.unpack(">H", b[c + off:c + off + 2])[0] == 4 and (pid, eid) in ((3, 1), (0, 3)):
            sub = c + off
    assert sub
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


def _前进(路径: Path, gid: int) -> int:
    t = _表(路径)
    b = t["b"]
    hhea = t["表"]["hhea"][0]
    nh = struct.unpack(">H", b[hhea + 34:hhea + 36])[0]
    i = gid if gid < nh else nh - 1
    off = t["表"]["hmtx"][0]
    return struct.unpack(">H", b[off + i * 4: off + i * 4 + 2])[0]


# ===========================================================================
# ① 解析
# ===========================================================================

@需要字体
def test_CFF的度量与独立解析一致():
    期望 = _度量(思源黑)
    码, 出, 错 = _跑py(f'导入 字体\n令 f = 字体.打开("{_路(思源黑)}")\n打印(字体.度量(f))\n')
    assert 码 == 0, 错
    got = eval(出.strip())                                    # noqa: S307
    for k, v in 期望.items():
        assert got[k] == v, (k, got[k], v)


@需要字体
def test_CFF的包含与前进与独立解析一致():
    字们 = ["未", "口", "A", " "]
    源 = ['导入 字体', f'令 f = 字体.打开("{_路(思源黑)}")']
    for c in 字们:
        源.append(f'打印(字体.包含(f, "{c}"), 字体.字形前进(f, "{c}"))')
    码, 出, 错 = _跑py("\n".join(源) + "\n")
    assert 码 == 0, 错
    for c, 行 in zip(字们, 出.strip().splitlines()):
        gid = _字形号(思源黑, c)
        assert 行 == f"真 {_前进(思源黑, gid)}", (c, gid, 行)


@需要字体
def test_两种轮廓都报对_ttf与otf同一条口径():
    源 = (f'导入 字体\n'
          f'令 a = 字体.打开("C:/WINDOWS/Fonts/arial.ttf")\n'
          f'令 b = 字体.打开("{_路(思源黑)}")\n'
          f'打印(字体.度量(a)["轮廓"], 字体.度量(b)["轮廓"])\n'
          f'打印(类型(字体.栅格化(a, "A", 16)), 类型(字体.栅格化(b, "未", 16)))\n'
          f'打印(字体.包含(b, "🦄"))\n')
    if not Path("C:/WINDOWS/Fonts/arial.ttf").is_file():
        pytest.skip("没有 arial.ttf（这个平台不适用）")
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    assert 出.splitlines() == ["TrueType CFF", "图像 图像", "假"], 出


# ===========================================================================
# ② 光栅化：与 FreeType 参考位图对拍（两宿主逐字节相同）
# ===========================================================================

def _解位图(hexs: str, n: int = 64):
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


@需要字体
@需要exe
def test_与FreeType参考位图对拍_两宿主逐字节相同(tmp_path):
    """17 个字：① 两宿主逐字节相同；② 与参考位图一致率 / IoU / 包围盒（阈值实测后写死）。"""
    样本 = json.loads(夹具.read_text(encoding="utf-8"))["样本"]
    字们 = [x["字"] for x in 样本]
    出目录 = tmp_path / f"m300_{os.getpid()}"
    出目录.mkdir()

    def 跑(host, 子目录):
        子目录.mkdir(exist_ok=True)
        源 = ["导入 字体", "导入 图像", "导入 文件", f'令 f = 字体.打开("{_路(思源黑)}")']
        for i, c in enumerate(字们):
            源.append(f'令 t{i} = 字体.栅格化(f, "{c}", 64)')
            源.append(f'文件.写字节("{_路(子目录)}/{i}.bin", 图像.像素字节(t{i}))')
        源.append('打印("ok")')
        码, 出, 错 = (_跑py if host == "py" else _跑rs)("\n".join(源) + "\n")
        assert 码 == 0, 错
        return [(子目录 / f"{i}.bin").read_bytes() for i in range(len(字们))]

    py = 跑("py", 出目录 / "py")
    rs = 跑("rs", 出目录 / "rs")
    一致率们, iou们, 盒差们 = [], [], []
    for x, p, r in zip(样本, py, rs):
        assert p == r, f"{x['字']}：两宿主像素不一致"
        ref = _解位图(x["位图"])
        mine = [1 if v >= 128 else 0 for v in r]
        一致率们.append(sum(1 for a, b in zip(ref, mine) if a == b) / len(ref))
        交 = sum(1 for a, b in zip(ref, mine) if a and b)
        并 = sum(1 for a, b in zip(ref, mine) if a or b)
        iou们.append(交 / 并 if 并 else 1.0)
        br, bm = _包围盒(ref), _包围盒(mine)
        if br and bm:
            盒差们.append(max(abs(a - b) for a, b in zip(br, bm)))

    assert min(一致率们) >= 0.95, ("逐条最差一致率", min(一致率们))
    assert sum(一致率们) / len(一致率们) >= 0.97, ("平均一致率", sum(一致率们) / len(一致率们))
    assert sum(iou们) / len(iou们) >= 0.88, ("平均 IoU", sum(iou们) / len(iou们))
    assert max(盒差们) <= 1, ("墨迹包围盒最大偏差（px）", max(盒差们))


@需要字体
def test_CFF空字形也给全白图():
    码, 出, 错 = _跑py(
        f'导入 字体\n导入 图像\n令 f = 字体.打开("{_路(思源黑)}")\n'
        '令 t = 字体.栅格化(f, " ", 16)\n'
        '令 s = 0\n'
        '遍历 v 在 图像.像素字节(t)：\n    s = s + v\n'
        '打印(长度(图像.像素字节(t)), s)\n')
    assert 码 == 0, 错
    assert 出.strip() == "256 0", 出


@需要宋
@需要exe
def test_Type2的255定点数是32位_思源宋这八个字两宿主逐字节相同():
    """回归：Type 2 的 `255` 是 **1+4 字节** 16.16 定点（不是 1+2）。

    M305 迁移时踩到：Python 侧旧实现只读 `_i16(i+1)` 且前进 3 字节，
    思源宋体 41/146 个字因此报「不认识的 Type 2 算子 0」（多出的那半个定点数字节被当算子）。
    这里拿当时报错的八个字钉住：两宿主像素逐字节相同、且包含少量灰度（不是全白）。
    """
    源 = ['导入 字体', '导入 图像', '导入 编码',
          f'令 f = 字体.打开("{_路(思源宋)}")',
          '令 字们 = "大犬森学字好你们"']
    for i, c in enumerate("大犬森学字好你们"):
        源.append(f'打印(编码.十六进制编码(图像.像素字节(字体.栅格化(f, "{c}", 64))))')
    码, 出, 错 = _跑py("\n".join(源) + "\n")
    assert 码 == 0, 错
    码2, 出2, 错2 = _跑rs("\n".join(源) + "\n")
    assert 码2 == 0, 错2
    assert 出 == 出2, "思源宋体八字的栅格化两宿主不一致"
    行们 = 出.strip().splitlines()
    assert len(行们) == 8, 行们
    for 行 in 行们:
        assert set(行) != {"0"}, "全白（应该画出墨迹）"


# ===========================================================================
# ③ 坏 CFF：明确报错
# ===========================================================================

@需要字体
def test_CFF版本不是1就明确报错(tmp_path):
    """把 CFF 表的版本字节改成 2 —— 要报「CFF 版本 2 不支持」，而不是乱画。"""
    b = bytearray(思源黑.read_bytes())
    n = struct.unpack(">H", b[4:6])[0]
    cff = None
    for i in range(n):
        o = 12 + i * 16
        if b[o:o + 4] == b"CFF ":
            cff = struct.unpack(">I", b[o + 8:o + 12])[0]
    assert cff is not None, "这个字体没有 CFF 表？"
    b[cff] = 2
    p = tmp_path / f"坏版本-{os.getpid()}.otf"
    p.write_bytes(bytes(b))
    码, _, 错 = _跑py(f'导入 字体\n字体.打开("{_路(p)}")\n')
    assert 码 == 1, 错
    assert "CFF 版本 2 不支持" in 错, 错


# ===========================================================================
# ④ 性能（计时节）
# ===========================================================================

@需要字体
@需要exe
@pytest.mark.计时
def test_性能_CFF一百次渲染不超过五秒():
    字们 = "永未口日人大天一二三十木本末禾米朱"
    源 = ['导入 字体', '导入 图像', f'令 f = 字体.打开("{_路(思源黑)}")', '令 t = 0']
    for i in range(100):
        源.append(f'令 g{i} = 字体.栅格化(f, "{字们[i % len(字们)]}", 64)')
        源.append(f't = t + 图像.宽(g{i})')
    源.append('打印(t)')
    开始 = time.perf_counter()
    码, 出, 错 = _跑rs("\n".join(源) + "\n")
    用时 = time.perf_counter() - 开始
    assert 码 == 0, 错
    assert 出.strip() == "6400", 出
    assert 用时 <= 5.0, f"100 次 CFF 渲染用了 {用时:.1f} 秒（> 5 秒）"


# ===========================================================================
# ⑤ 文档：语言卡把「CFF 支持」说出来
# ===========================================================================

def test_语言卡说清了两种轮廓():
    from oracle.jishi.ai import render_ai_card

    卡 = render_ai_card(模块="字体")
    assert "CFF" in 卡
    assert "TrueType" in 卡
    # 不能还留着 M299 那句「CFF 这一版明确报错」
    assert "明确报错" not in 卡 or "不支持" in 卡
