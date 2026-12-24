# -*- coding: utf-8 -*-
"""M342 · 字体可变实例：`fvar` / `gvar` 字重轴（中文字形 #2）。

## 判据分五层

1. **合成可变字体（仓库内手造，CI 也跑）**：最小 TrueType（cmap4 + glyf 简单/复合 +
   fvar + avar + gvar + 可选 HVAR）在测试里按字节拼出来，覆盖：
   - 默认实例不变（不传 `字重` 与显式传默认值 400 像素逐字节同）；
   - `字重` 按 `fvar` 归一化 → `avar` 分段线性映射 → gvar 元组标量（含内嵌峰 /
     中段 region / 共享点号 / 私有点号 / **IUP** 插值 / 复合字形组件位移）；
   - 前进：无 HVAR 走 gvar phantom point[1]，有 HVAR 走 HVAR（直映 + DeltaSetIndexMap）；
   - 两宿主（Python / Rust）输出的像素哈希、前进值与报错文案**逐字节相同**。
2. **Noto 真字体（字体文件不进仓库 ⇒ 缺文件 skip，CI 上登记）**：
   `tests/fixtures/font/noto_vf_gdi64.json` 是 0.3.9 GDI+ 对 Noto Sans/Serif SC
   Regular 的 64px 参考位图（取自中文字形数据集，纯数据进仓库）。实测（本机 17 字）：
   - Noto Sans SC：默认 Thin(100) 一致率 0.9053 / IoU 0.4097 → **400 实例 0.9597 /
     IoU 0.7767**（包围盒差 ≤2px）；
   - Noto Serif SC：默认 ExtraLight(200) 0.9517 / IoU 0.6000 → **400 实例 0.9591 /
     IoU 0.6784**（包围盒差 ≤3px）。
   与 GDI+ 仍差 ~4% 是 hinting（GDI+ 把笔画吸到整像素；本引擎明确不做 hinting）。
   阈值写死实测值留余量：400 平均一致率 ≥0.95、每条 ≥0.93、平均 IoU ≥0.65、盒差 ≤3px；
   Sans 的 400 比默认 IoU 提升 ≥0.25、Serif ≥0.05。
3. **`载入` 的字重选项（wasm/Node 探针）**：宿主钩子收到第 5 参字重、`ctx.font` 带
   `700 16px "族"` 前缀、越界/类型错两宿主文案同（Node 里走 Rust wasm）。
4. **坏表边界**：`fvar` 轴取值非法在 `打开` 就报文件错误；`gvar` 坏偏移在栅格化报
   值错误；两宿主逐字同。
5. **语言卡 / 规格 / 性能**：卡与规格写明 `字重` 与可变实例口径；100 次合成字形
   400 实例 64px 渲染 ≤ 5 秒（`计时`）。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import ROOT, rust_exe_path  # noqa: E402

EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
WASM = ROOT / "site" / "jishi_wasm.wasm"
SHIM = ROOT / "wasm" / "jishi-wasm.js"
夹具 = ROOT / "tests" / "fixtures" / "font" / "noto_vf_gdi64.json"

需要exe = pytest.mark.skipif(not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）")
需要node = pytest.mark.skipif(shutil.which("node") is None, reason="没有 node")
需要wasm = pytest.mark.skipif(not WASM.is_file(), reason="没构建 wasm（python tools/build_wasm.py）")


def _跑(引擎: str, 源码: str):
    import tempfile

    # 两宿主写同一个临时文件：报错里的文件路径与行号才会逐字相同
    p = Path(tempfile.gettempdir()) / f"jishi_m342_{os.getpid()}.jsh"
    p.write_text(源码, encoding="utf-8", newline="\n")
    if 引擎 == "rs":
        cmd = [str(EXE), str(p)]
    else:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(cmd, capture_output=True, env=None if 引擎 == "rs" else env,
                       cwd=str(ROOT), timeout=300)
    return (r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"))


# ===========================================================================
# 合成可变字体生成器（测试独立手写字节，不依赖 fontTools）
# ===========================================================================

def _f2(x: float) -> int:
    return int(round(x * 16384.0)) & 0xFFFF


def _f16(x: float) -> int:
    return int(round(x * 65536.0)) & 0xFFFFFFFF


def _简单字形():
    pts = [(100, 0), (500, 0), (500, 700), (100, 700)]
    b = bytearray()
    b += struct.pack(">hhhhh", 1, 100, 0, 500, 700)
    b += struct.pack(">H", 3) + struct.pack(">H", 0)
    b += bytes([0x01, 0x01, 0x01, 0x01])
    px = py = 0
    for x, y in pts:
        b += struct.pack(">h", x - px)
        px = x
    for x, y in pts:
        b += struct.pack(">h", y - py)
        py = y
    return bytes(b)


def _复合字形():
    b = bytearray()
    b += struct.pack(">hhhhh", -1, 150, 20, 550, 720)
    b += struct.pack(">HH", 0x0002, 1)
    b += struct.pack(">bb", 50, 20)
    return bytes(b)


def _cmap4():
    seg = 2
    sub = struct.pack(">HHHHHHH", 4, 0, 0, seg * 2, 2, 0, 0)
    sub += struct.pack(">2H", 0x42, 0xFFFF) + struct.pack(">H", 0)
    sub += struct.pack(">2H", 0x41, 0xFFFF)
    sub += struct.pack(">2H", (1 - 0x41) & 0xFFFF, 1) + struct.pack(">2H", 0, 0)
    sub = sub[:2] + struct.pack(">H", len(sub)) + sub[4:]
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + sub


def 造可变字体(*, avar: bool = True, hvar: bool = False, hvar_map: bool = False,
               bad_fvar: bool = False, bad_gvar_off: bool = False) -> bytes:
    """最小可变 TTF：'A'(gid1) 方块 + 'B'(gid2) 复合；fvar wght 100/400/900。"""
    g1, g2 = _简单字形(), _复合字形()
    offs = [0, 0, len(g1), len(g1) + len(g2)]
    loca = b"".join(struct.pack(">H", o // 2) for o in offs)
    glyf = g1 + g2
    hmtx = struct.pack(">HhHhHh", 0, 0, 600, 100, 600, 150)
    head = bytearray(54)
    struct.pack_into(">IIII", head, 0, 0x00010000, 0x00010000, 0, 0)
    struct.pack_into(">I", head, 12, 0x5F0F3CF5)
    struct.pack_into(">HH", head, 16, 0, 1000)
    struct.pack_into(">hhhh", head, 36, 0, 0, 600, 720)
    struct.pack_into(">H", head, 46, 8)
    struct.pack_into(">hhh", head, 48, 2, 0, 0)
    hhea = bytearray(36)
    struct.pack_into(">I", hhea, 0, 0x00010000)
    struct.pack_into(">hhh", hhea, 4, 800, -200, 0)
    struct.pack_into(">H", hhea, 10, 600)
    struct.pack_into(">H", hhea, 34, 3)
    maxp = struct.pack(">IH", 0x00010000, 3) + bytes(26)
    fvar_min = _f16(1000) if bad_fvar else _f16(100)
    fvar = struct.pack(">HHHHHHHH", 1, 0, 16, 0, 1, 20, 0, 8)
    fvar += b"wght" + struct.pack(">iiiHH", fvar_min, _f16(400), _f16(900), 0, 256)
    avar_t = None
    if avar:
        pairs = [(-1.0, -1.0), (0.0, 0.0), (0.5, 0.25), (1.0, 1.0)]
        avar_t = struct.pack(">HHHH", 1, 0, 0, 1) + struct.pack(">H", len(pairs))
        for a, b in pairs:
            avar_t += struct.pack(">HH", _f2(a), _f2(b))
    # gvar：字形 1 两个元组（共享点号 + 共享峰 1.0；内嵌峰 0.5 中段 + 私有点 [1]）
    shared_pts = bytes([3, 0x02, 0, 2, 3])
    t0_data = bytes([0x42]) + struct.pack(">hhh", -100, 100, 200) + bytes([0x82])
    t1_data = bytes([1, 0x00, 1]) + bytes([0x00, 40]) + bytes([0x00, 20])
    hdr0 = struct.pack(">HH", len(t0_data), 0x0000)
    hdr1 = struct.pack(">HH", len(t1_data), 0xE000) + struct.pack(">HHH", _f2(0.5), _f2(0.25), _f2(0.75))
    g1v = struct.pack(">HH", 0x8002, 4 + len(hdr0) + len(hdr1)) + hdr0 + hdr1 + shared_pts + t0_data + t1_data
    t2_data = bytes([0x00, 60]) + bytes([0x83]) + bytes([0x00, 30]) + bytes([0x83])
    hdr2 = struct.pack(">HH", len(t2_data), 0x0000)
    g2v = struct.pack(">HH", 1, 0xFFFF if bad_gvar_off else 4 + len(hdr2)) + hdr2 + t2_data
    gc = 3
    data_start = 20 + (gc + 1) * 4 + 2
    gvar_t = struct.pack(">HHHHIHHI", 1, 0, 1, 1, 20 + (gc + 1) * 4, gc, 1, data_start)
    gvar_t += struct.pack(">IIII", 0, 0, len(g1v), len(g1v) + len(g2v))
    gvar_t += struct.pack(">H", _f2(1.0)) + g1v + g2v
    hvar_t = None
    if hvar:
        if not hvar_map:
            region_list = struct.pack(">HH", 1, 1) + struct.pack(">HHH", _f2(0.0), _f2(1.0), _f2(1.0))
            ivd = struct.pack(">HHH", 3, 1, 1) + struct.pack(">H", 0) + struct.pack(">hhh", 0, 300, 100)
            rlo = 12
            doff = rlo + len(region_list)
            ivs = struct.pack(">HIHI", 1, rlo, 1, doff) + region_list + ivd
            hvar_t = struct.pack(">HHIIII", 1, 0, 20, 0, 0, 0) + ivs
        else:
            rows0 = struct.pack(">bb", 10, 20)
            ivd0 = struct.pack(">HHH", 2, 0, 1) + struct.pack(">H", 0) + rows0
            rows1 = struct.pack(">h", 300)
            ivd1 = struct.pack(">HHH", 1, 1, 1) + struct.pack(">H", 0) + rows1
            region_list = struct.pack(">HH", 1, 1) + struct.pack(">HHH", _f2(0.0), _f2(1.0), _f2(1.0))
            rlo = 16
            doff0 = rlo + len(region_list)
            doff1 = doff0 + len(ivd0)
            ivs = struct.pack(">HIH", 1, rlo, 2) + struct.pack(">II", doff0, doff1) + region_list + ivd0 + ivd1
            amap = struct.pack(">BBH", 0, 0x13, 3) + struct.pack(">HHH", 0x00, 0x10, 0x01)
            hvar_t = struct.pack(">HHIIII", 1, 0, 20, 20 + len(ivs), 0, 0) + ivs + amap
    tables = {
        "head": bytes(head), "hhea": bytes(hhea), "maxp": maxp, "hmtx": hmtx,
        "loca": loca, "glyf": glyf, "cmap": _cmap4(), "fvar": fvar, "gvar": gvar_t,
    }
    if avar_t is not None:
        tables["avar"] = avar_t
    if hvar_t is not None:
        tables["HVAR"] = hvar_t
    n = len(tables)
    sr = 1
    es = 0
    while sr * 2 <= n:
        sr *= 2
        es += 1
    sr *= 16
    out = bytearray(struct.pack(">IHHHH", 0x00010000, n, sr, es, n * 16 - sr))
    data = bytearray()
    for tag, b in tables.items():
        off = 12 + 16 * n + len(data)
        out += tag.encode("ascii") + struct.pack(">III", 0, off, len(b))
        data += b
        if len(data) % 4:
            data += bytes(4 - len(data) % 4)
    return bytes(out + data)


def _写字体(tmp_path: Path, 名: str, **kw) -> Path:
    p = tmp_path / 名
    p.write_bytes(造可变字体(**kw))
    return p


def _路(p) -> str:
    return str(p).replace("\\", "/")


_哈希函数 = '''导入 图像
函数 哈希(t)：
    令 s = 0
    遍历 v 在 图像.像素字节(t)：
        s = (s * 131 + v) % 1000000007
    返回 s
'''


# ===========================================================================
# ① 合成可变字体：默认实例 / 字重实例 / 两宿主逐字节同
# ===========================================================================

def test_合成可变字体_默认与400实例相同_700与900按gvar变化(tmp_path):
    f = _写字体(tmp_path, "base.ttf")
    源 = f'''导入 字体
{_哈希函数}
令 f = 字体.打开("{_路(f)}")
打印(字体.字形前进(f, "A"), 字体.字形前进(f, "A", {{"字重": 400}}), 字体.字形前进(f, "A", {{"字重": 700}}), 字体.字形前进(f, "A", {{"字重": 900}}))
打印(字体.字形前进(f, "B"), 字体.字形前进(f, "B", {{"字重": 900}}))
令 h0 = 哈希(字体.栅格化(f, "A", 64))
令 h1 = 哈希(字体.栅格化(f, "A", 64, {{"字重": 400}}))
令 h2 = 哈希(字体.栅格化(f, "A", 64, {{"字重": 700}}))
令 h3 = 哈希(字体.栅格化(f, "A", 64, {{"字重": 900}}))
打印(h0 == h1, h0 != h2, h2 != h3)
'''
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 0 and b[0] == 0, (a[2], b[2])
    assert a[1] == b[1], (a[1], b[1])
    行 = a[1].strip().splitlines()
    # wght 400 归一 0；700 → (700-400)/(900-400)=0.6 → avar 0.4 → 600+200*0.4=680；900 → 800
    assert 行[0] == "600 600 680 800", 行
    # 复合字形 B 没有 phantom 增量（也没 HVAR）→ 前进不变；像素另有组件位移
    assert 行[1] == "600 600", 行
    assert 行[2] == "真 真 真", 行


def test_复合字形_组件位移随字重变化(tmp_path):
    f = _写字体(tmp_path, "base.ttf")
    源 = f'''导入 字体
{_哈希函数}
令 f = 字体.打开("{_路(f)}")
令 hb0 = 哈希(字体.栅格化(f, "B", 64))
令 hb9 = 哈希(字体.栅格化(f, "B", 64, {{"字重": 900}}))
令 ha0 = 哈希(字体.栅格化(f, "A", 64))
令 ha9 = 哈希(字体.栅格化(f, "A", 64, {{"字重": 900}}))
打印(hb0 != hb9, ha0 != ha9, hb0 != ha0)
'''
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 0 and b[0] == 0, (a[2], b[2])
    assert a[1] == b[1]
    assert a[1].strip() == "真 真 真", a[1]


def test_合成可变字体_轮廓与IUP手算一致(tmp_path):
    """直接查 Python 实现算出的轮廓点：700 实例应为
    T0(-100/+100 @ 0.4 → ∓40) + IUP(p3 得 -40、p1 被 T1 触 = +24) + T1(峰 0.5 中段 0.25..0.75 @0.4 → 0.6)。"""
    from oracle.jishi.stdlib import 字体 as Z

    f = _写字体(tmp_path, "base.ttf")
    h = Z.打开(_路(f))
    zf = h.字体
    坐标 = zf._实例坐标(700.0)
    assert abs(坐标[0] - 0.4) < 1e-12, 坐标
    pts = [(round(p.x, 6), round(p.y, 6)) for seg in zf.轮廓们(1, 坐标) for p in seg]
    assert pts == [(60.0, 0.0), (524.0, 12.0), (540.0, 700.0), (60.0, 700.0)], pts
    坐标9 = zf._实例坐标(900.0)
    pts9 = [(round(p.x, 6), round(p.y, 6)) for seg in zf.轮廓们(1, 坐标9) for p in seg]
    assert pts9 == [(0.0, 0.0), (600.0, 0.0), (600.0, 700.0), (0.0, 700.0)], pts9


def test_HVAR_直映与映射表决定前进(tmp_path):
    f1 = _写字体(tmp_path, "hvar.ttf", hvar=True)
    f2 = _写字体(tmp_path, "hvar_map.ttf", hvar=True, hvar_map=True)
    源 = f'''导入 字体
令 f = 字体.打开("{_路(f1)}")
令 g = 字体.打开("{_路(f2)}")
打印(字体.字形前进(f, "A", {{"字重": 700}}), 字体.字形前进(f, "A", {{"字重": 900}}), 字体.字形前进(f, "B", {{"字重": 900}}))
打印(字体.字形前进(g, "A", {{"字重": 700}}), 字体.字形前进(g, "A", {{"字重": 900}}), 字体.字形前进(g, "B", {{"字重": 700}}), 字体.字形前进(g, "B", {{"字重": 900}}))
'''
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 0 and b[0] == 0, (a[2], b[2])
    assert a[1] == b[1]
    行 = a[1].strip().splitlines()
    # 直映：gid1=+300、gid2=+100；700 → 0.4
    assert 行[0] == "720 900 700", 行
    # 映射：gid1→(块1,项0)=+300；gid2→(块0,项1)=+20
    assert 行[1] == "720 900 608 620", 行


def test_合成可变字体_错误文案两宿主逐字同(tmp_path):
    f = _写字体(tmp_path, "base.ttf")
    错们 = [
        ('字体.栅格化(f, "A", 32, {"字重": "400"})', "要数字，但收到「400」"),
        ('字体.栅格化(f, "A", 32, {"字重": 真})', "要数字，但收到「真」"),
        ('字体.栅格化(f, "A", 32, {"字重": 50})', "要在 100 到 900 之间（收到 50）"),
        ('字体.栅格化(f, "A", 32, {"字重": 999})', "要在 100 到 900 之间（收到 999）"),
        ('字体.栅格化(f, "A", 32, {"字重": 400, "边柜": 1})', "不认识的选项「边柜」"),
        ('字体.字形前进(f, "A", {"字重": 50})', "要在 100 到 900 之间（收到 50）"),
        ('字体.字形前进(f, "A", {"字重": "x"})', "要数字，但收到「x」"),
        ('字体.字形前进(f, "A", {"其它": 1})', "不认识的选项「其它」"),
        ('字体.字形前进(f, "A", 5)', "选项要字典（或省略）"),
    ]
    for 句, 期望 in 错们:
        源 = f'导入 字体\n令 f = 字体.打开("{_路(f)}")\n打印({句})\n'
        a, b = _跑("py", 源), _跑("rs", 源)
        assert a[0] == 1 and b[0] == 1, (句, a, b)
        assert a[2] == b[2], (句, a[2], b[2])
        assert 期望 in a[2], (句, a[2])


def test_非可变字体给字重报用不了(tmp_path):
    # 合成字体去掉 fvar / gvar 也不是必须的：系统字体（CI 也有）最简单
    sys_font = next((p for p in [
        r"C:\WINDOWS\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ] if Path(p).is_file()), None)
    if sys_font is None:
        pytest.skip("没有可用的系统 TrueType 字体")
    源 = f'''导入 字体
令 f = 字体.打开("{_路(sys_font)}")
尝试：
    字体.栅格化(f, "A", 16, {{"字重": 400}})
捕获 异常 为 e：
    打印(e.类型, e.消息)
尝试：
    字体.字形前进(f, "A", {{"字重": 400}})
捕获 异常 为 e：
    打印(e.类型, e.消息)
'''
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 0 and b[0] == 0, (a[2], b[2])
    assert a[1] == b[1], (a[1], b[1])
    assert a[1].count("这个字体不是可变字体") == 2, a[1]


# ===========================================================================
# ② 坏表边界
# ===========================================================================

def test_坏fvar在打开时报文件错误_两宿主同(tmp_path):
    f = _写字体(tmp_path, "bad_fvar.ttf", bad_fvar=True)
    源 = f'导入 字体\n字体.打开("{_路(f)}")\n'
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 1 and b[0] == 1
    assert a[2] == b[2], (a[2], b[2])
    assert "文件错误" in a[2] and "fvar 轴「wght」的取值不合法" in a[2], a[2]


def test_坏gvar偏移在栅格化时报值错误_两宿主同(tmp_path):
    f = _写字体(tmp_path, "bad_gvar.ttf", bad_gvar_off=True)
    源 = f'导入 字体\n令 f = 字体.打开("{_路(f)}")\n打印(字体.栅格化(f, "B", 16, {{"字重": 900}}))\n'
    a, b = _跑("py", 源), _跑("rs", 源)
    assert a[0] == 1 and b[0] == 1
    assert a[2] == b[2], (a[2], b[2])
    assert "E2005" in a[2] and "gvar 的数据偏移不合法" in a[2], a[2]


# ===========================================================================
# ③ Noto 真字体：400 实例 vs 0.3.9 GDI+ 参考位图（字体不进仓库 ⇒ 缺文件 skip）
# ===========================================================================

def _解位图(hexs: str, n: int = 64):
    bits = []
    for y in range(n):
        for ch in hexs[y * n // 4:(y + 1) * n // 4]:
            v = int(ch, 16)
            bits.extend([(v >> (3 - k)) & 1 for k in range(4)])
    return bits


def _包围盒(bits, n=64):
    xs = [i % n for i, b in enumerate(bits) if b]
    ys = [i // n for i, b in enumerate(bits) if b]
    return None if not xs else (min(xs), min(ys), max(xs), max(ys))


def _比(ref_bits, 灰度):
    mine = [1 if v >= 128 else 0 for v in 灰度]
    rate = sum(1 for a, b in zip(mine, ref_bits) if a == b) / len(ref_bits)
    inter = sum(1 for a, b in zip(mine, ref_bits) if a and b)
    union = sum(1 for a, b in zip(mine, ref_bits) if a or b)
    iou = inter / union if union else 1.0
    br, bm = _包围盒(ref_bits), _包围盒(mine)
    bd = max(abs(a - b) for a, b in zip(br, bm)) if (br and bm) else 0
    return rate, iou, bd


def _出图(句柄, 字, 字重=None):
    from oracle.jishi.stdlib import 字体 as Z

    return Z.栅格化(句柄, 字, 64, None if 字重 is None else {"字重": 字重}).像素


def test_Noto_400实例对GDI参考显著改善_两宿主像素逐字节同():
    from oracle.jishi.stdlib import 字体 as Z

    数据 = json.loads(夹具.read_text(encoding="utf-8"))
    if not all(Path(v["文件"]).is_file() for v in 数据["字体"].values()):
        pytest.skip("本机没有 Noto Sans/Serif SC 可变字体（字体不进仓库，CI 跳过）")
    if not EXE.is_file():
        pytest.skip("没有 rust/target/release")
    实测 = {}
    for key, info in 数据["字体"].items():
        路径 = info["文件"]
        h = Z.打开(路径)
        默认字重 = {"sans": 100, "serif": 200}[key]
        refs = {s["字"]: _解位图(s["位图"]) for s in info["样本"]}
        字们 = [s["字"] for s in info["样本"]]
        # Python 直接出图做指标 + 两宿主哈希对拍
        py_hashes = {}
        for c in 字们:
            for w in (None, 默认字重, 400):
                px = _出图(h, c, w)
                s = 0
                for v in px:
                    s = (s * 131 + v) % 1000000007
                py_hashes[(c, w)] = s
        # 默认无选项 == 显式默认字重（默认实例不变）
        for c in 字们:
            assert py_hashes[(c, None)] == py_hashes[(c, 默认字重)], c
        # Rust 出同样的哈希
        源 = [f'导入 字体', f'导入 图像', f'令 f = 字体.打开("{路径}")',
              '函数 哈希(t)：', '    令 s = 0', '    遍历 v 在 图像.像素字节(t)：',
              '        s = (s * 131 + v) % 1000000007', '    返回 s']
        for i, c in enumerate(字们):
            源.append(f'令 a{i} = 字体.栅格化(f, "{c}", 64)')
            源.append(f'打印(哈希(a{i}))')
            源.append(f'打印(哈希(字体.栅格化(f, "{c}", 64, {{"字重": 400}})))')
        r = _跑("rs", "\n".join(源) + "\n")
        assert r[0] == 0, r[2]
        got = r[1].strip().splitlines()
        for i, c in enumerate(字们):
            assert int(got[2 * i]) == py_hashes[(c, None)], (key, c, "默认实例两宿主不一致")
            assert int(got[2 * i + 1]) == py_hashes[(c, 400)], (key, c, "400 实例两宿主不一致")
        # 指标
        for w in (None, 400):
            rates, ious, bds = [], [], []
            for c in 字们:
                rt, iu, bd = _比(refs[c], _出图(h, c, w))
                rates.append(rt)
                ious.append(iu)
                bds.append(bd)
            实测.setdefault(key, {})[w] = {
                "avg": sum(rates) / len(rates), "min": min(rates),
                "iou": sum(ious) / len(ious), "maxbox": max(bds),
            }
    # 阈值（实测留余量）：400 平均一致率 ≥0.95、每条 ≥0.93、平均 IoU ≥0.65、盒差 ≤3px
    for key in ("sans", "serif"):
        m400 = 实测[key][400]
        m0 = 实测[key][None]
        assert m400["avg"] >= 0.95, (key, m400)
        assert m400["min"] >= 0.93, (key, m400)
        assert m400["iou"] >= 0.65, (key, m400)
        assert m400["maxbox"] <= 3, (key, m400)
        # 400 比默认实例显著改善（Sans 默认是 Thin，改善大；Serif 默认 ExtraLight，改善小）
        assert m400["avg"] > m0["avg"] + 0.005, (key, m0, m400)
        需要 = 0.25 if key == "sans" else 0.05
        assert m400["iou"] > m0["iou"] + 需要, (key, m0, m400)


# ===========================================================================
# ④ 载入 字重选项（wasm / Node 探针）
# ===========================================================================

_节点桩 = r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const BYTES = fs.readFileSync(process.argv[3]);
const TTF = Buffer.from(process.argv[4], "base64");
globalThis.fetch = undefined;
globalThis.document = undefined;
globalThis.Image = undefined;
globalThis.AudioContext = undefined;
globalThis.localStorage = undefined;

function 造环境() {
  const 记录 = { 文字: [], 载入: [], 已装: [] };
  const ctx = {
    fillStyle: "#000", strokeStyle: "#000", lineWidth: 1, font: "10px sans-serif",
    textAlign: "left", textBaseline: "alphabetic", globalAlpha: 1,
    save() {}, restore() {}, setTransform() {}, translate() {}, scale() {}, rotate() {},
    fillRect() {}, clearRect() {}, strokeRect() {}, beginPath() {}, closePath() {},
    moveTo() {}, lineTo() {}, arc() {}, ellipse() {}, rect() {}, clip() {}, fill() {},
    stroke() {}, drawImage() {}, strokeText() {},
    fillText(t, x, y) { 记录.文字.push([String(t), x, y, ctx.font]); },
    measureText(t) { return { width: 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }; },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    getImageData(x, y, w, h) { return { data: new Uint8ClampedArray(w * h * 4), width: w, height: h }; },
  };
  function 造画布(w, h) {
    const cv = { width: w || 0, height: h || 0, style: {}, clientWidth: w || 0, clientHeight: h || 0 };
    cv.getContext = () => ctx;
    return cv;
  }
  const 主 = 造画布(200, 100);
  const doc = {
    querySelector: (s) => (s === "#画布" ? 主 : null),
    createElement: (tag) => (String(tag) === "canvas" ? 造画布(0, 0) : null),
    body: { appendChild() {}, removeChild() {} },
    fonts: { add(f) { 记录.已装.push(String(f.family)); } },
    title: "",
  };
  globalThis.FontFace = function (name, src, desc) {
    记录.载入.push([name, src.slice(0, 24), desc ? desc.weight : null]);
    this.family = name; this.src = src; this.desc = desc;
  };
  globalThis.FontFace.prototype.load = function () { return Promise.resolve(this); };
  return { doc, 记录 };
}

(async () => {
  // ① 浏览器路径：字重进 FontFace 描述符 + ctx.font 前缀
  const { doc, 记录 } = 造环境();
  const host = { 资源: { 读字节: () => TTF } };
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0, host });
  const r1 = j.run(`导入 字体
导入 图形
导入 宿主
导入 资源
宿主.接入({"资源": 真})
图形.准备({"宽": 200, "高": 100})
令 名 = 字体.载入(资源.读字节("x.ttf"), {"名": "重字", "字重": 700})
打印(名)
图形.文本("A", 5, 20)
`);
  // ② 宿主钩子路径：第 5 参是字重；错误文案
  const 收到 = [];
  const host2 = {
    图形: { 取画布: () => ({ width: 0, height: 0, style: {}, getContext: () => ({}), clientWidth: 0, clientHeight: 0 }),
           载字体: (族, 回退, dataUrl, b64, 字重) => 收到.push([族, 回退, b64.length, 字重]) },
    资源: { 读字节: () => TTF },
  };
  const j2 = await JishiWasm.load(BYTES, { doc: null, raf: () => 0, host: host2 });
  const r2 = j2.run(`导入 字体
导入 宿主
导入 资源
宿主.接入({"平台": "页面", "图形": 真, "资源": 真})
令 n = 字体.载入("x.ttf", {"名": "钩字", "字重": 400})
打印(n)
尝试：
    字体.载入("x.ttf", {"字重": 50})
捕获 异常 为 e：
    打印(e.类型, e.消息)
尝试：
    字体.载入("x.ttf", {"字重": "700"})
捕获 异常 为 e：
    打印(e.类型, e.消息)
`);
  console.log(JSON.stringify({ ok1: r1.ok, err1: r1.ok ? null : r1.error, out1: r1.stdout || "",
    记录, ok2: r2.ok, err2: r2.ok ? null : r2.error, out2: r2.stdout || "", 收到 }));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
'''


@需要node
@需要wasm
def test_载入字重选项_wasm探针(tmp_path):
    p = tmp_path / f"m342_node_{os.getpid()}.js"
    p.write_text(_节点桩, encoding="utf-8", newline="\n")
    vf = base64.b64encode(造可变字体()).decode("ascii")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM), vf],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    结果 = json.loads(出.strip().splitlines()[-1])
    assert 结果["ok1"], 结果["err1"]
    assert 结果["out1"].strip() == "重字", 结果["out1"]
    # ctx.font 带字重前缀（CSS 简写：700 16px "重字", sans-serif）
    assert 结果["记录"]["文字"][0][3] == '700 16px "重字", sans-serif', 结果["记录"]["文字"]
    # FontFace 描述符带 weight
    assert 结果["记录"]["载入"][0][2] == "700", 结果["记录"]["载入"]
    # 宿主钩子第 5 参
    assert 结果["ok2"], 结果["err2"]
    行 = 结果["out2"].strip().splitlines()
    assert 行[0] == "钩字", 行
    assert len(结果["收到"]) == 1, 结果["收到"]
    assert 结果["收到"][0][0] == "钩字" and 结果["收到"][0][1] == "sans-serif", 结果["收到"]
    assert 结果["收到"][0][2] == len(base64.b64encode(造可变字体())), 结果["收到"]
    assert 结果["收到"][0][3] == 400, 结果["收到"]
    # 越界 / 类型错误
    assert "值错误" in 行[1] and "要在 100 到 900 之间（收到 50）" in 行[1], 行
    assert "类型错误" in 行[2] and "要数字，但收到「700」" in 行[2], 行


# ===========================================================================
# ⑤ 语言卡 / 规格 / 性能
# ===========================================================================

def test_语言卡与规格写明可变实例字重():
    from oracle.jishi.ai import build_lang_spec, render_ai_card

    规格 = build_lang_spec()
    模块 = {m["module"]: m for m in 规格["stdlib"]}
    字体模块 = 模块["字体"]
    assert [f["name"] for f in 字体模块["functions"]] == [
        "打开", "度量", "包含", "字形前进", "栅格化", "载入"]
    模块说明 = "\n".join(规格["module_docs"]["字体"])
    assert "字重" in 模块说明 and "gvar" in 模块说明, 模块说明
    卡 = render_ai_card(模块="字体")
    assert "字重" in 卡 and "gvar" in 卡, 卡
    规格文 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "字重" in 规格文 and "fvar" in 规格文, "语言规格没写可变实例"

    # 111 卡文档里也有
    ai = (ROOT / "oracle" / "jishi" / "ai.py").read_text(encoding="utf-8")
    assert "字重" in ai and "gvar" in ai


@需要exe
@pytest.mark.计时
def test_性能_合成400实例一百次渲染不超过五秒(tmp_path):
    f = _写字体(tmp_path, "base.ttf")
    源 = [f'导入 字体', f'导入 图像', f'令 f = 字体.打开("{_路(f)}")', '令 t = 0']
    for i in range(100):
        源.append(f'令 g{i} = 字体.栅格化(f, "A", 64, {{"字重": 400}})')
        源.append(f't = t + 图像.宽(g{i})')
    源.append('打印(t)')
    p = tmp_path / "perf.jsh"
    p.write_text("\n".join(源) + "\n", encoding="utf-8", newline="\n")
    开始 = time.perf_counter()
    r = subprocess.run([str(EXE), str(p)], capture_output=True, cwd=str(ROOT), timeout=120)
    用时 = time.perf_counter() - 开始
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert r.stdout.decode().strip() == "6400"
    assert 用时 <= 5.0, f"100 次 64px 400 实例渲染用了 {用时:.1f} 秒（> 5 秒）"
