# -*- coding: utf-8 -*-
"""M341 · 真压缩：`压缩` deflate + `图像.写` PNG deflate（N11 / O-19 / 字形 #3）。

## 以前是什么样

`压缩.压缩字节/压缩文件` 写 gzip 的 **stored 块**（合法、但 48000 → 48023 字节，
营造 N11 / 磐石 O-19）；`压缩.打包/打包确定` 的 ZIP 条目也是 stored；`图像.写/到字节`
的 PNG IDAT 是全 stored（中文字形 #3：1752 张 64×64 PNG 共 27.6 MB）。解压器
（`inflate.rs`）早就有，缺的是**压缩器**。

## 这一站做了什么（D196）

- `rust/src/deflate.rs`：**纯 Rust 零依赖 deflate 压缩**（LZ77 + 固定/动态 Huffman，
  stored/fixed/dynamic 按位数取最小；码长限制 15 / 码长码 7；`zlib_压缩` 给 PNG）。
- `压缩.压缩文件/压缩字节` → 真 gzip deflate（旧 stored `.gz` 仍能解——inflate
  本来就支持 stored 块）；`压缩.打包/打包确定` → ZIP 条目 method 8（deflate）。
  内部发布包/安装器用的 `build_stored`/`gzip_stored` 保持 stored（M129/M313 金标准）。
- `图像.写/到字节`：IDAT 用真 zlib deflate（Python 侧 `zlib.compress(…, 9)`）。
  两宿主 PNG **字节不再逐字节相同**（口径改为：都合法、解码像素一致、互相能读）。
- **不要求两宿主压缩字节相同**：判据是「双向互通 + 解压内容逐字节相同」。

## 判据分组

| 组 | 抓的是 |
|---|---|
| gzip | Rust 压 → Python `gzip` 解开；Python 压 → Rust 解开；真变小；确定性；旧 stored `.gz`、随机、空、短、跨块大文本 |
| ZIP | Rust `打包/打包确定` 条目 `ZIP_DEFLATED`、`testzip` 通过、体积小、`打包确定` 两次相同、两宿主 zip 互相能解 |
| PNG | 两宿主 IDAT 能被 Python `zlib` 解开、像素一致、交叉读、字形级图体积远小于 stored |
| 结构/文档 | 源码结构（真 deflate、金标准路径保持 stored、Python 用 zlib）与文档口径同步 |
"""

from __future__ import annotations

import gzip
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import ROOT, rust_exe_path  # noqa: E402

RUST = rust_exe_path()

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")

PY = sys.executable


def _跑(引擎: str, tmp_path: Path, 源码: str, 名: str = "程序.jsh"):
    (tmp_path / 名).write_text(源码, encoding="utf-8", newline="\n")
    命令 = ([PY, "-m", "oracle.jishi.cli", 名] if 引擎 == "py" else [str(RUST), 名])
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, timeout=240)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n")


def _文本(行数: int = 2000) -> bytes:
    """一段 48KB 级、有重复也有变化的中英混合文本（能压，但不是纯重复）。"""
    行 = []
    for i in range(行数):
        行.append(f"第 {i} 行：基石中文编程语言 · deflate/gzip/zip/PNG 压缩测试 payload={i * 37 % 1009} key={i % 97}")
    return ("\n".join(行) + "\n").encode("utf-8")


def _存块_gz(数据: bytes) -> bytes:
    """旧 Rust `gzip_stored` 的产物（stored 块）—— 验证「旧 `.gz` 仍能解」。"""
    出 = bytearray([0x1F, 0x8B, 8, 0, 0, 0, 0, 0, 0, 0xFF])
    if not 数据:
        出 += b"\x01\x00\x00\xff\xff"
    else:
        i = 0
        while i < len(数据):
            n = min(65535, len(数据) - i)
            末 = i + n >= len(数据)
            出.append(1 if 末 else 0)
            出 += n.to_bytes(2, "little")
            出 += (n ^ 0xFFFF).to_bytes(2, "little")
            出 += 数据[i:i + n]
            i += n
    出 += (zlib.crc32(数据) & 0xFFFFFFFF).to_bytes(4, "little")
    出 += len(数据).to_bytes(4, "little")
    return bytes(出)


def _灰度_png(宽: int, 高: int, 函数) -> bytes:
    """造一张 8 位灰度 PNG（当输入素材；不依赖 PIL）。"""
    def 块(t: bytes, b: bytes) -> bytes:
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)
    原始 = bytearray()
    for y in range(高):
        原始.append(0)
        for x in range(宽):
            原始.append(函数(x, y) & 0xFF)
    ihdr = struct.pack(">IIBBBBB", 宽, 高, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + 块(b"IHDR", ihdr)
            + 块(b"IDAT", zlib.compress(bytes(原始), 9)) + 块(b"IEND", b""))


def _png_IDAT(字节: bytes) -> bytes:
    i = 8
    数据 = b""
    while i + 8 <= len(字节):
        n = struct.unpack(">I", 字节[i:i + 4])[0]
        t = 字节[i + 4:i + 8]
        body = 字节[i + 8:i + 8 + n]
        校验 = struct.unpack(">I", 字节[i + 8 + n:i + 12 + n])[0]
        assert 校验 == (zlib.crc32(t + body) & 0xFFFFFFFF), "PNG 块 CRC 不对"
        if t == b"IDAT":
            数据 += body
        i += 12 + n
    return 数据


# ---------------------------------------------------------------------------
# 一、gzip：真压缩 + 双向互通 + 确定性 + 边界
# ---------------------------------------------------------------------------

def test_gzip压缩字节_真压缩双向互通(tmp_path):
    原文 = _文本()
    (tmp_path / "原文.txt").write_bytes(原文)
    随机 = bytes((i * 73 + (i // 13) * 19) & 0xFF for i in range(4096))
    (tmp_path / "随机.bin").write_bytes(随机)
    (tmp_path / "旧式.gz").write_bytes(_存块_gz(原文))

    源 = '''导入 压缩
导入 文件
令 原 = 文件.读字节("原文.txt")
令 一 = 压缩.压缩字节(原)
令 二 = 压缩.压缩字节(原)
文件.写字节("rs.gz", 一)
打印("确定:", 一 == 二)
打印("往返:", 压缩.解压字节(一) == 原)
打印("变小:", 长度(一) < 长度(原) // 3)
令 随 = 文件.读字节("随机.bin")
令 压随 = 压缩.压缩字节(随)
文件.写字节("rs_random.gz", 压随)
打印("随机往返:", 压缩.解压字节(压随) == 随)
打印("随机不暴涨:", 长度(压随) <= 长度(随) + 64)
令 旧 = 文件.读字节("旧式.gz")
打印("解旧式:", 压缩.解压字节(旧) == 原)
令 空压 = 压缩.压缩字节("")
文件.写字节("rs_empty.gz", 空压)
打印("空往返:", 长度(压缩.解压字节(空压)) == 0)
0
'''
    码, 文 = _跑("rs", tmp_path, 源)
    assert 码 == 0, 文[:800]
    for 期望 in ("确定: 真", "往返: 真", "变小: 真", "随机往返: 真", "随机不暴涨: 真", "解旧式: 真", "空往返: 真"):
        assert 期望 in 文, f"缺「{期望}」：\n{文}"

    gz = (tmp_path / "rs.gz").read_bytes()
    assert gzip.decompress(gz) == 原文, "Rust 压的 gzip Python 解不开/内容不对"
    assert len(gz) < len(原文) // 3, f"文本没压下去：{len(gz)} vs {len(原文)}"
    assert gzip.decompress((tmp_path / "rs_random.gz").read_bytes()) == 随机
    assert gzip.decompress((tmp_path / "rs_empty.gz").read_bytes()) == b""
    assert (tmp_path / "rs_random.gz").stat().st_size <= len(随机) + 64


def test_gzip_两宿主互解与可复现(tmp_path):
    """Python 压（gzip 真 deflate）→ Rust `解压字节/解压文件` 读；Rust `压缩文件` → Python gzip 读。"""
    文本 = "中文内容测试\n" + "压缩压缩压缩\n" * 2000
    (tmp_path / "原.txt").write_text(文本, encoding="utf-8", newline="\n")

    py源 = '''导入 压缩
导入 文件
导入 编码
令 原 = 文件.读文本("原.txt")
令 压 = 压缩.压缩字节(原)
文件.写字节("py.gz", 压)
压缩.压缩文件("py_file.gz", 原)
打印("py解回:", 压缩.解压字节(压) == 编码.文本字节(原))
'''
    码, 文 = _跑("py", tmp_path, py源)
    assert 码 == 0, 文[:800]
    assert "py解回: 真" in 文, 文

    rs源 = '''导入 压缩
导入 文件
导入 编码
令 原 = 文件.读文本("原.txt")
令 压 = 压缩.压缩字节(原)
文件.写字节("rs.gz", 压)
压缩.压缩文件("rs_file.gz", 原)
压缩.压缩文件("rs_file2.gz", 原)
打印("解py字节:", 编码.字节文本(压缩.解压字节(文件.读字节("py.gz"))) == 原)
打印("解py文件:", 压缩.解压文件("py_file.gz") == 原)
打印("文件确定:", 文件.读字节("rs_file.gz") == 文件.读字节("rs_file2.gz"))
'''
    码, 文 = _跑("rs", tmp_path, rs源)
    assert 码 == 0, 文[:800]
    for 期望 in ("解py字节: 真", "解py文件: 真", "文件确定: 真"):
        assert 期望 in 文, f"缺「{期望}」：\n{文}"

    assert gzip.decompress((tmp_path / "py.gz").read_bytes()) == 文本.encode("utf-8")
    assert gzip.open(tmp_path / "rs_file.gz", "rb").read() == 文本.encode("utf-8")
    assert (tmp_path / "rs_file.gz").stat().st_size < len(文本.encode("utf-8")) // 4


def test_gzip边界_短串空串跨块与全部字节(tmp_path):
    """LZ77/Huffman 的边角：短于 3 字节、空、256 字节全值、跨 65535 块边界的大文本。"""
    (tmp_path / "全字节.bin").write_bytes(bytes(range(256)) * 50)
    (tmp_path / "大文本.txt").write_bytes((("甲" * 200 + "abc123XYZ" + "🚀" * 30 + "\n") * 1200).encode("utf-8"))
    (tmp_path / "abc.bin").write_bytes(b"abc")

    源 = '''导入 压缩
导入 文件
函数 验(名, 原):
    令 压 = 压缩.压缩字节(原)
    令 回 = 压缩.解压字节(压)
    打印(名 + ":", 回 == 原, 长度(压))
验("空", 编码.文本字节(""))
验("一", 编码.文本字节("a"))
验("二", 编码.文本字节("ab"))
验("三", 编码.文本字节("abc"))
验("四同", 编码.文本字节("aaaa"))
令 全 = 文件.读字节("全字节.bin")
验("全字节", 全)
令 大 = 文件.读字节("大文本.txt")
令 大压 = 压缩.压缩字节(大)
打印("大文本:", 压缩.解压字节(大压) == 大, 长度(大) > 100000, 长度(大压) < 长度(大) // 10)
'''
    源 = 源.replace("导入 文件\n", "导入 文件\n导入 编码\n")
    码, 文 = _跑("rs", tmp_path, 源)
    assert 码 == 0, 文[:800]
    assert "空: 真" in 文 and "一: 真" in 文 and "二: 真" in 文 and "三: 真" in 文 and "四同: 真" in 文, 文
    assert "全字节: 真" in 文, 文
    assert "大文本: 真 真 真" in 文, 文


# ---------------------------------------------------------------------------
# 二、ZIP：打包 / 打包确定 用 deflate，两宿主互通
# ---------------------------------------------------------------------------

def _造目录(tmp_path: Path) -> Path:
    源 = tmp_path / "源"
    (源 / "子").mkdir(parents=True)
    (源 / "大.txt").write_bytes(_文本(1200))
    (源 / "子" / "说明.txt").write_text("中文内容 · zip deflate\n" * 40, encoding="utf-8", newline="\n")
    (源 / "随机.bin").write_bytes(bytes((i * 53 + 7) & 0xFF for i in range(600)))
    return 源


def test_zip打包确定_条目deflate且两宿主互通(tmp_path):
    源 = _造目录(tmp_path)
    原大 = (源 / "大.txt").read_bytes()
    rust源 = '''导入 压缩
导入 文件
压缩.打包确定("rs3.zip", "源")
压缩.打包确定("rs4.zip", "源")
压缩.打包("rs.zip", "源")
压缩.解压("rs3.zip", "出")
文件.写字节("成员.bin", 压缩.解压成员("rs.zip", "源/大.txt"))
打印("列表:", 压缩.列出内容("rs3.zip"))
打印("解出:", 文件.读文本("出/子/说明.txt") == 文件.读文本("源/子/说明.txt"))
'''
    码, 文 = _跑("rs", tmp_path, rust源)
    assert 码 == 0, 文[:800]
    assert "列表: ['大.txt', '子/说明.txt', '随机.bin']" in 文, 文
    assert "解出: 真" in 文, 文
    assert (tmp_path / "rs3.zip").read_bytes() == (tmp_path / "rs4.zip").read_bytes(), "打包确定两次字节不同"
    assert (tmp_path / "成员.bin").read_bytes() == 原大, "解压成员内容不对"

    py源 = '导入 压缩\n压缩.打包确定("py.zip", "源")\n打印(压缩.列出内容("py.zip"))\n'
    码, 文 = _跑("py", tmp_path, py源)
    assert 码 == 0, 文[:400]

    import zipfile

    for 名 in ("rs3.zip", "rs.zip", "py.zip"):
        with zipfile.ZipFile(tmp_path / 名) as zf:
            assert zf.testzip() is None, f"{名} CRC 校验失败"
            信息 = zf.infolist()
            assert 信息, f"{名} 是空包"
            if 名 != "rs.zip":
                assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in 信息), (
                    f"{名} 有非 deflate 条目：{[(i.filename, i.compress_type) for i in 信息]}")
            else:
                assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in 信息), (
                    f"{名} 有非 deflate 条目：{[(i.filename, i.compress_type) for i in 信息]}")
            内容 = {i.filename: zf.read(i.filename) for i in 信息}
        if 名 != "rs.zip":
            assert 内容["大.txt"] == 原大, f"{名} 条目内容不对（{list(内容)}）"
            assert 内容["子/说明.txt"].decode("utf-8") == (源 / "子" / "说明.txt").read_text(encoding="utf-8")
        assert len((tmp_path / 名).read_bytes()) < len(原大) // 2 + 4000, (
            f"{名} 没压小：{len((tmp_path / 名).read_bytes())} vs 原 {len(原大)}")

    # Python 打包的 zip（deflate）Rust 也能解
    rs解 = '''导入 压缩
导入 文件
压缩.解压("py.zip", "py解")
打印("py解出:", 文件.读文本("py解/子/说明.txt") == 文件.读文本("源/子/说明.txt"))
'''
    码, 文 = _跑("rs", tmp_path, rs解)
    assert 码 == 0 and "py解出: 真" in 文, 文[:600]


# ---------------------------------------------------------------------------
# 三、PNG：真 zlib deflate、像素一致、交叉读、明显变小
# ---------------------------------------------------------------------------

def _字形(宽: int, 高: int):
    def f(x: int, y: int) -> int:
        cx, cy = x - 宽 // 2, y - 高 // 2
        if abs(cx) < 3 and abs(cy) < 高 // 3:
            return 255
        if abs(cy) < 3 and -宽 // 3 < cx < 宽 // 3:
            return 255
        if y in (高 // 4, 高 * 3 // 4) and 宽 // 5 < x < 宽 * 4 // 5:
            return 255
        if cx * cx + cy * cy < (宽 // 7) ** 2:
            return 255
        return 0
    return f


def _噪声(宽: int, 高: int):
    def f(x: int, y: int) -> int:
        return (x * 3 + y * 2 + ((x * 31 + y * 17) % 29) - 14) & 0xFF
    return f


def test_PNG编码_真压缩与两宿主互通(tmp_path):
    (tmp_path / "glyph64.png").write_bytes(_灰度_png(64, 64, _字形(64, 64)))
    (tmp_path / "noise80.png").write_bytes(_灰度_png(80, 80, _噪声(80, 80)))

    # ① 两宿主各自读入 → 写 PNG（不依赖对方产物）
    单脚本 = '''导入 图像
导入 文件
令 图 = 图像.读("glyph64.png")
图像.写(图, "__P__glyph.png")
文件.写字节("__P__glyph.rgba", 图像.像素字节(图))
令 字 = 图像.到字节(图, "PNG")
打印("到字节同:", 文件.读字节("__P__glyph.png") == 字)
令 图2 = 图像.读("noise80.png")
图像.写(图2, "__P__noise.png")
文件.写字节("__P__noise.rgba", 图像.像素字节(图2))
'''
    for 引擎, 前 in (("py", "py_"), ("rs", "rs_")):
        码, 文 = _跑(引擎, tmp_path, 单脚本.replace("__P__", 前))
        assert 码 == 0 and "到字节同: 真" in 文, f"[{引擎}] {文[:800]}"

    # ② 像素：两宿主读同一张图 → 像素字节一样
    assert (tmp_path / "py_glyph.rgba").read_bytes() == (tmp_path / "rs_glyph.rgba").read_bytes()
    assert (tmp_path / "py_noise.rgba").read_bytes() == (tmp_path / "rs_noise.rgba").read_bytes()

    # ③ 合法性：IDAT 是合法 zlib 流，解出来 = 行数×(1+宽×4)
    for 名, 宽, 高 in (("py_glyph.png", 64, 64), ("rs_glyph.png", 64, 64),
                      ("py_noise.png", 80, 80), ("rs_noise.png", 80, 80)):
        字节 = (tmp_path / 名).read_bytes()
        raw = zlib.decompress(_png_IDAT(字节))
        assert len(raw) == (宽 * 4 + 1) * 高, f"{名} 解出的像素行数不对"

    # ④ 交叉读：Python 图像.读 Rust 的 PNG、Rust 图像.读 Python 的 PNG → 像素与原图一致
    交叉 = '''导入 图像
导入 文件
令 交 = 图像.读("__Q___glyph.png")
令 原 = 图像.读("glyph64.png")
文件.写字节("__P___cross.rgba", 图像.像素字节(交))
打印("交叉:", 交 == 原)
'''
    for 引擎, 前, 另 in (("py", "py", "rs"), ("rs", "rs", "py")):
        码, 文 = _跑(引擎, tmp_path, 交叉.replace("__Q__", 另).replace("__P__", 前))
        assert 码 == 0 and "交叉: 真" in 文, f"[{引擎}] {文[:600]}"
        assert (tmp_path / f"{前}_cross.rgba").read_bytes() == (tmp_path / f"{前}_glyph.rgba").read_bytes()

    # ⑤ 体积：远小于旧的「全 stored」量级（= 宽×高×4 + 每行 1 + 壳）
    字形旧 = 64 * 64 * 4 + 64 + 80      # ≈ 16528
    噪声旧 = 80 * 80 * 4 + 80 + 80      # ≈ 25760
    for 前 in ("py", "rs"):
        g = (tmp_path / f"{前}_glyph.png").stat().st_size
        n = (tmp_path / f"{前}_noise.png").stat().st_size
        assert g < 字形旧 * 0.25, f"[{前}] 字形图 PNG 没压小：{g}（stored {字形旧}）"
        assert n < 噪声旧 * 0.6, f"[{前}] 噪声图 PNG 太夸张：{n}（stored {噪声旧}）"


# ---------------------------------------------------------------------------
# 四、结构与文档口径
# ---------------------------------------------------------------------------

def test_结构与文档口径():
    df = (ROOT / "rust" / "src" / "deflate.rs").read_text(encoding="utf-8")
    for 片段 in ("pub(crate) fn deflate_raw", "pub(crate) fn zlib_压缩", "fn 码长(", "fn 找匹配", "fn 写动态"):
        assert 片段 in df, f"deflate.rs 缺「{片段}」"

    ziprs = (ROOT / "rust" / "src" / "zip.rs").read_text(encoding="utf-8")
    assert "pub(crate) fn gzip_deflate" in ziprs, "没有真 gzip"
    assert ziprs.count("out.add_deflated(arc, &data);") >= 2, "打包/打包确定 没用 deflate 条目"
    # 内部发布包/安装器的金标准（M129/M313）仍走 stored —— 别被这次改动带跑
    pc = (ROOT / "rust" / "src" / "packcmd.rs").read_text(encoding="utf-8")
    assert "gzip_stored" in pc, "packcmd 的 .tar.gz 金标准被改了？"
    assert "pub(crate) fn build_stored" in ziprs, "build_stored 被删了？"

    py = (ROOT / "oracle" / "jishi" / "stdlib" / "图像.py").read_text(encoding="utf-8")
    assert "_zlib.compress(数据, 9)" in py and "_zlib存块" not in py, "Python PNG 没换真 zlib"

    emb = (ROOT / "docs" / "embed.md").read_text(encoding="utf-8")
    assert "deflate" in emb and "stored" in emb, "embed.md 没说明新的压缩口径"

    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "真 deflate" in spec or "真 gzip" in spec, "语言规格没写 M341 压缩口径"
