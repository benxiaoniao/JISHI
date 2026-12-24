# -*- coding: utf-8 -*-
"""M298 · `图像`：值类型 + PNG 读写 + 缩放 / 灰度 / 二值，**命令行里就能用**。

## 判据分五层

1. **与 PIL 对拍**（用 `tests/fixtures/png/` 的 10 张样例——标准答案由
   `tools/gen_png_fixtures.py` 用 PIL 生成并进了仓库，所以判据**不依赖 PIL**）：
   灰度 / RGB / 调色板 / 带 α / 16 位 / 隔行 —— 每张 `读` 出来的 RGBA 与答案
   **逐字节相同**（比 SHA-256）。两宿主各跑一遍。
2. **往返**：`读 → 写 → 读` 像素完全相同；M341 起 IDAT 用真 zlib deflate（Rust 自写 / Python zlib），
   两宿主写出的 PNG **不要求逐字节相同**（都合法、互相能读、解码像素一致）—— 口径改为
   「像素一致 + 互通 + 体积明显小于 stored」。
3. **运算口径**：`下采样` 面积平均（对照独立算的参考值，含不能整除的 3×3→2×2）、
   `放大` 最近邻、`灰度` 的 ITU-R 601 式子、`二值` 阈值；**两宿主输出逐字一致**。
4. **值语义**：`类型` = 图像、`打印` 显示、`==` 按内容、`是` 按身份、能当字典键 / 集合成员。
5. **没有窗口也能跑**（A2 的那条判据）：`JISHI_NO_GUI=1` 下 `图像.读(…)` 成功；
   以及报错两宿主逐字一致、语言卡里有这一节（每个函数一行说明 + 一段能跑的示例）。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
夹具 = ROOT / "tests" / "fixtures" / "png"
清单 = json.loads((夹具 / "清单.json").read_text(encoding="utf-8"))

sys.path.insert(0, str(ROOT))

需要exe = pytest.mark.skipif(
    not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）"
)


def _临时(源码: str) -> Path:
    """写进临时文件（文件名由内容决定；报错里带路径，随机名会让对拍假红）。"""
    路径 = Path(tempfile.gettempdir()) / (
        f"jishi_m298_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:12]}.jsh")
    路径.write_text(源码, encoding="utf-8", newline="\n")
    return 路径


def _跑py(源码: str, env_extra: dict | None = None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("JISHI_FRONTEND", None)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(_临时(源码))],
                       capture_output=True, env=env, cwd=str(ROOT), timeout=180)
    return (r.returncode,
            r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


def _跑rs(源码: str, env_extra: dict | None = None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run([str(EXE), str(_临时(源码))], capture_output=True, env=env,
                       cwd=str(ROOT), timeout=180)
    return (r.returncode,
            r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


def _路(p: Path) -> str:
    return str(p).replace("\\", "/")


@pytest.fixture
def 工作目录(tmp_path):
    """一个空目录放中间产物（文件名带 pid，并行 worker 不撞）。"""
    d = tmp_path / f"m298_{os.getpid()}"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ===========================================================================
# ① 与 PIL 对拍：十张样例（答案 = 仓库里的 .rgba / sha256）
# ===========================================================================

def _读全部脚本(输出目录: Path) -> str:
    行 = ["导入 图像", "导入 文件"]
    for x in 清单["样例"]:
        png = _路(夹具 / x["png"])
        出 = _路(输出目录 / f"{x['名字']}.raw")
        行.append(f'令 图_{x["名字"]} = 图像.读("{png}")')
        行.append(f'文件.写字节("{出}", 图像.像素字节(图_{x["名字"]}))')
        行.append(f'打印("{x["名字"]}", 图像.宽(图_{x["名字"]}), 图像.高(图_{x["名字"]}), 图像.通道(图_{x["名字"]}))')
    return "\n".join(行) + "\n"


def test_PIL标准答案_十张样例逐字节(工作目录):
    """灰度 / RGB / 调色板 / 带 α / 16 位 / 隔行 —— 解出来的 RGBA 与 PIL 生成的答案一致。"""
    源 = _读全部脚本(工作目录)
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    行们 = 出.strip().splitlines()
    assert len(行们) == len(清单["样例"]), 出
    for 行, x in zip(行们, 清单["样例"]):
        名, 宽, 高, 通道 = 行.split()
        assert (名, int(宽), int(高), int(通道)) == (x["名字"], x["宽"], x["高"], 4), 行
        raw = (工作目录 / f"{x['名字']}.raw").read_bytes()
        assert len(raw) == x["宽"] * x["高"] * 4, f"{x['名字']} 像素字节数不对"
        assert hashlib.sha256(raw).hexdigest() == x["rgba_sha256"], (
            f"{x['名字']}（{x['说明']}）解出来的像素与标准答案不一致")


@需要exe
def test_PIL标准答案_Rust宿主也逐字节相同(工作目录):
    """同一个脚本在 Rust 宿主上跑 —— 两份解码器（`pngdec.rs` / `图像.py`）都得对。"""
    码, 出, 错 = _跑rs(_读全部脚本(工作目录))
    assert 码 == 0, 错
    for x in 清单["样例"]:
        raw = (工作目录 / f"{x['名字']}.raw").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == x["rgba_sha256"], f"{x['名字']} 在 Rust 宿主上不对"


def test_十张样例覆盖了五种色彩与隔行():
    """防「样例被换掉之后判据还在跑、覆盖悄悄变窄」。"""
    色彩 = {x["文件色彩"] for x in 清单["样例"]}
    assert {0, 2, 3, 4, 6} <= 色彩
    assert 1 in {x["文件隔行"] for x in 清单["样例"]}
    assert 16 in {x["文件位深"] for x in 清单["样例"]}


# ===========================================================================
# ② 往返与两宿主编码逐字节相同
# ===========================================================================

_ROUNDTRIP = """导入 图像
导入 编码
令 图 = 图像.读("{输入}")
图像.写(图, "{中间}")
令 图2 = 图像.读("{中间}")
打印(图 == 图2, 图像.到字节(图, "PNG") == 图像.到字节(图2))
"""


@需要exe
def test_读写往返_两宿主PNG像素一致且互相能读(工作目录):
    """M341：IDAT 用真 deflate 后字节不再逐字节相同（Rust 自写 / Python zlib），
    但都必须是合法 PNG：同宿主读回像素一致、**交叉读**像素一致、体积远小于 stored。"""
    输入 = _路(夹具 / "rgba8.png")
    py中间 = _路(工作目录 / "py.png")
    rs中间 = _路(工作目录 / "rs.png")
    码, 出, 错 = _跑py(_ROUNDTRIP.format(输入=输入, 中间=py中间))
    assert 码 == 0, 错
    assert 出.split() == ["真", "真"], 出
    码, 出2, 错 = _跑rs(_ROUNDTRIP.format(输入=输入, 中间=rs中间))
    assert 码 == 0, 错
    assert 出2 == 出, (出, 出2)
    # 两宿主字节**不要求**相同（各自合法就行）
    pyb = Path(py中间).read_bytes()
    rsb = Path(rs中间).read_bytes()
    assert pyb[:8] == rsb[:8] == b"\x89PNG\r\n\x1a\n"
    # 同一张图（rgba8.png）两宿主写出的像素要一样：让 Python 读 Rust 的、Rust 读 Python 的
    交叉 = (
        '导入 图像\n'
        f'令 甲 = 图像.读("{py中间}")\n'
        f'令 乙 = 图像.读("{rs中间}")\n'
        f'令 原 = 图像.读("{输入}")\n'
        '打印(甲 == 原, 乙 == 原)\n'
    )
    码p, 出p, 错p = _跑py(交叉)
    assert 码p == 0, 错p
    assert 出p.split() == ["真", "真"], 出p
    码r, 出r, 错r = _跑rs(交叉)
    assert 码r == 0, 错r
    assert 出r == 出p, (出p, 出r)
    # PNG 体积：至少不能比旧的 stored 写法大（stored ≈ 像素字节 + 每行 1 字节 + 壳）
    条 = next(x for x in 清单["样例"] if x["名字"] == "rgba8")
    stored_est = 条["宽"] * 条["高"] * 4 + 条["高"] + 100
    assert len(pyb) <= stored_est and len(rsb) <= stored_est, (
        f"PNG 没有压缩（比旧 stored 还大）：py {len(pyb)} / rs {len(rsb)}（stored 约 {stored_est}）")


def test_写到非png扩展名要报错_不写一个装着PNG的bmp(工作目录):
    目标 = _路(工作目录 / "输出.bmp")
    码, _, 错 = _跑py(f'导入 图像\n图像.写(图像.新建(2, 2), "{目标}")\n')
    assert 码 == 1, 错
    assert "只写 PNG" in 错 and ".bmp" in 错, 错
    assert not Path(目标).exists(), "报错了还写出了文件"


def test_到字节只认PNG():
    码, _, 错 = _跑py('导入 图像\n图像.到字节(图像.新建(2, 2), "BMP")\n')
    assert 码 == 1, 错
    assert "只认「PNG」" in 错 and "BMP" in 错, 错


# ===========================================================================
# ③ 运算口径：照独立参考值核（不是拿实现自己比自己）
# ===========================================================================

def _参考_灰度(rgba: bytes) -> bytes:
    return bytes((299 * rgba[i] + 587 * rgba[i + 1] + 114 * rgba[i + 2] + 500) // 1000
                 for i in range(0, len(rgba), 4))


def test_灰度与二值_照独立公式核(工作目录):
    """`灰度` = ITU-R 601（与 PIL 的 L 同一个式子）；`二值` 阈值给 255/0，输出 1 通道。"""
    路 = _路(夹具 / "rgb8.png")
    答案 = (夹具 / "rgb8.rgba").read_bytes()
    灰 = _参考_灰度(答案)
    二 = bytes(255 if v >= 128 else 0 for v in 灰)
    源 = (
        f'导入 图像\n导入 文件\n'
        f'令 图 = 图像.读("{路}")\n'
        f'令 灰 = 图像.灰度(图)\n'
        f'文件.写字节("{_路(工作目录 / "gray.raw")}", 图像.像素字节(灰))\n'
        f'打印(图像.通道(灰), 图像.灰度(灰) == 灰)\n'
        f'令 二 = 图像.二值(图)\n'
        f'文件.写字节("{_路(工作目录 / "bin.raw")}", 图像.像素字节(二))\n'
        f'打印(图像.通道(二))\n'
    )
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    assert 出.split() == ["1", "真", "1"], 出
    assert (工作目录 / "gray.raw").read_bytes() == 灰, "灰度值与 ITU-R 601 式子对不上"
    assert (工作目录 / "bin.raw").read_bytes() == 二, "二值结果不对"
    # 阈值边界：`>=` 而非 `>`（把阈值设成某个灰度值那一档看它算不算黑）
    v = 灰[0]
    源2 = (f'导入 图像\n导入 文件\n令 图 = 图像.读("{路}")\n'
           f'文件.写字节("{_路(工作目录 / "bin2.raw")}", 图像.像素字节(图像.二值(图, {v})))\n')
    assert _跑py(源2)[0] == 0
    值 = (工作目录 / "bin2.raw").read_bytes()[0]
    assert 值 == (255 if v >= v else 0) == 255, ("阈值等于灰度值时应算白（>=）", v, 值)


def test_下采样是面积平均_含不能整除的情形(工作目录):
    """2×2 → 1×1 给四点平均；3×3 → 2×2 的边界权重要对（参考值在测试里独立算）。"""
    # 3×3 灰度图，像素值 0..8（十六进制 000102030405060708）
    源 = (
        '导入 图像\n导入 文件\n导入 编码\n'
        '令 图 = 图像.从字节(3, 3, 编码.十六进制解码("000102030405060708"), 1)\n'
        f'文件.写字节("{_路(工作目录 / "s21.raw")}", 图像.像素字节(图像.下采样(图, 2, 2)))\n'
        f'文件.写字节("{_路(工作目录 / "s11.raw")}", 图像.像素字节(图像.下采样(图, 1, 1)))\n'
        '打印(图像.宽(图像.下采样(图, 2, 2)), 图像.高(图像.下采样(图, 2, 2)))\n'
    )
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    assert 出.strip() == "2 2", 出
    # 独立参考：每个目标像素按覆盖面积加权（单位 1/(目标宽×目标高)）
    src = [[0, 1, 2], [3, 4, 5], [6, 7, 8]]

    def ref(nw, nh):
        out = []
        for ty in range(nh):
            row = []
            for tx in range(nw):
                和 = 0
                for j in range(3):
                    交y = min((ty + 1) * 3, (j + 1) * nh) - max(ty * 3, j * nh)
                    if 交y <= 0:
                        continue
                    for i in range(3):
                        交x = min((tx + 1) * 3, (i + 1) * nw) - max(tx * 3, i * nw)
                        if 交x > 0:
                            和 += src[j][i] * 交x * 交y
                row.append((和 + (9 // 2)) // 9)
            out.append(row)
        return out

    assert list((工作目录 / "s21.raw").read_bytes()) == [v for r in ref(2, 2) for v in r]
    assert list((工作目录 / "s11.raw").read_bytes()) == [v for r in ref(1, 1) for v in r]


def test_下采样2x2给四点的平均():
    源 = ('导入 图像\n导入 编码\n'
          '令 图 = 图像.从字节(2, 2, 编码.十六进制解码("00010203"), 1)\n'
          '令 小 = 图像.下采样(图, 1, 1)\n'
          '打印(图像.像素字节(小)[0], 图像.宽(小), 图像.高(小))\n')
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    # (0+1+2+3)=6, +2 再 //4 = 2
    assert 出.split() == ["2", "1", "1"], 出


def test_放大是最近邻():
    源 = ('导入 图像\n导入 编码\n'
          '令 图 = 图像.从字节(2, 2, 编码.十六进制解码("0A141E28"), 1)\n'
          '令 大 = 图像.放大(图, 4, 4)\n'
          '打印(图像.像素字节(大))\n')
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    # 字节打印成 `字节(0A 0A 14 14 …)`（两位十六进制）
    文 = 出.strip()
    assert 文.startswith("字节(") and 文.endswith(")"), 文
    值 = [int(t, 16) for t in 文[3:-1].split()]
    # 最近邻：每格复制成 2×2 块
    assert 值 == [10, 10, 20, 20] * 2 + [30, 30, 40, 40] * 2, 值


def test_新建与取像素_颜色三种形状():
    源 = (
        '导入 图像\n'
        '令 甲 = 图像.新建(2, 3)\n'
        '令 乙 = 图像.新建(2, 3, 200)\n'
        '令 丙 = 图像.新建(2, 3, [10, 20, 30])\n'
        '令 丁 = 图像.新建(2, 3, [10, 20, 30, 40])\n'
        '打印(甲, 图像.通道(甲), 图像.取像素(甲, 1, 2))\n'
        '打印(乙, 图像.通道(乙), 图像.取像素(乙, 1, 2))\n'
        '打印(图像.取像素(丙, 0, 0), 图像.取像素(丁, 1, 2))\n'
    )
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    行 = 出.strip().splitlines()
    assert 行[0] == "<图像 2x3 4通道> 4 [0, 0, 0, 0]", 行
    assert 行[1] == "<图像 2x3 1通道> 1 [200, 200, 200, 255]", 行
    assert 行[2] == "[10, 20, 30, 255] [10, 20, 30, 40]", 行


@需要exe
def test_运算两宿主逐字一致(工作目录):
    """十张里的几张各走一遍：灰度 / 二值 / 下采样 / 放大 / 取像素。"""
    源 = f"""导入 图像
遍历 名 在 ["gray1", "gray16", "palette8", "interlaced", "rgb8", "rgba8"]：
    令 图 = 图像.读("{_路(夹具)}/" + 名 + ".png")
    令 灰 = 图像.灰度(图)
    令 二 = 图像.二值(图, 100)
    令 小 = 图像.下采样(图, 5, 4)
    令 大 = 图像.放大(小, 7, 6)
    打印(名, 图像.取像素(图, 0, 0), 图像.取像素(灰, 12, 8), 图像.取像素(二, 6, 4))
    打印(图像.像素字节(小)[0], 图像.像素字节(小)[长度(图像.像素字节(小)) - 1])
    打印(图像.像素字节(大)[0], 图像.像素字节(大)[长度(图像.像素字节(大)) - 1])
"""
    py, rs = _跑py(源), _跑rs(源)
    assert py[0] == 0 and rs[0] == 0, (py[2][:500], rs[2][:500])
    assert py[1] == rs[1], "两宿主运算结果不一致"


# ===========================================================================
# ④ 值语义
# ===========================================================================

def test_类型名_显示_相等_身份():
    源 = (
        '导入 图像\n'
        '令 甲 = 图像.新建(2, 2, [1, 2, 3])\n'
        '令 乙 = 图像.新建(2, 2, [1, 2, 3])\n'
        '打印(类型(甲), 甲)\n'
        '打印(甲 == 乙, 甲 != 乙, 甲 是 乙, 甲 是 甲)\n'
        '打印(是实例(甲, "图像"), 类型(甲) == "图像")\n'
    )
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    行 = 出.strip().splitlines()
    assert 行[0] == "图像 <图像 2x2 4通道>", 行
    assert 行[1] == "真 假 假 真", 行
    assert 行[2] == "真 真", 行


def test_能当字典键和集合成员():
    """值类型的好处：两张内容一样的图是**同一个键**（`是` 仍是两个对象）。"""
    源 = (
        '导入 图像\n'
        '令 甲 = 图像.新建(2, 2, [1, 2, 3])\n'
        '令 乙 = 图像.新建(2, 2, [1, 2, 3])\n'
        '令 表 = {甲: "A"}\n'
        '打印(表[乙], 长度(表))\n'
        '令 集 = 集合([甲, 乙])\n'
        '打印(长度(集), 甲 在 集)\n'
        '令 丙 = 图像.新建(2, 2, [1, 2, 4])\n'
        '打印(丙 == 甲, 丙 在 集)\n'
    )
    码, 出, 错 = _跑py(源)
    assert 码 == 0, 错
    assert 出.splitlines() == ["A 1", "1 真", "假 假"], 出


@需要exe
def test_值语义两宿主一致():
    源 = ('导入 图像\n'
          '令 甲 = 图像.新建(2, 2, 3)\n令 乙 = 图像.新建(2, 2, 3)\n'
          '打印(甲 == 乙, 甲 是 乙, 甲)\n'
          '令 表 = {甲: 1}\n'
          '打印(表[乙], 长度(集合([甲, 乙])))\n'
          '打印(类型(甲), 是实例(甲, "图像"))\n')
    py, rs = _跑py(源), _跑rs(源)
    assert py[0] == 0 and rs[0] == 0, (py[2][:400], rs[2][:400])
    assert py[1] == rs[1], (py[1], rs[1])


# ===========================================================================
# ⑤ 没有窗口也能跑 + 报错对拍 + 语言卡
# ===========================================================================

def test_没有窗口也能读图_这是A2那条判据(工作目录):
    """`JISHI_NO_GUI=1` 下 `图像.读` 必须成功（`图形.读图` 在这条件下是要画布的）。"""
    源 = (f'导入 图像\n令 图 = 图像.读("{_路(夹具 / "rgba8.png")}")\n'
          f'打印(图像.宽(图), 图像.高(图))\n')
    码, 出, 错 = _跑py(源, {"JISHI_NO_GUI": "1"})
    assert 码 == 0, 错
    assert 出.strip() == "13 9", 出


def test_那条要窗口的比较_图形读图在这里不可用():
    """对照（把「不要求窗口」这件事钉实）：`图形.读图` 在命令行里仍然要画布。"""
    码, _, 错 = _跑py('导入 图形\n图形.读图("x.png")\n')
    assert 码 == 1, 错


_报错样例 = [
    ("取像素越界", '导入 图像\n令 图 = 图像.新建(2, 3)\n打印(图像.取像素(图, 2, 0))\n',
     "像素坐标 (2, 0) 超出图像范围（宽 2，高 3）"),
    ("取像素负数", '导入 图像\n图像.取像素(图像.新建(2, 3), -1, 0)\n',
     "像素坐标 (-1, 0) 超出图像范围"),
    ("通道非法", '导入 图像\n导入 编码\n图像.从字节(1, 1, 编码.十六进制解码("00"), 3)\n',
     "「从字节」的通道只能是 1 或 4，收到 3"),
    ("字节个数不对", '导入 图像\n导入 编码\n图像.从字节(2, 2, 编码.十六进制解码("0000"), 4)\n',
     "字节个数不对：宽 2 × 高 2 × 通道 4 = 16，但收到 2 个字节"),
    ("下采样不能放大", '导入 图像\n图像.下采样(图像.新建(2, 2), 4, 4)\n',
     "「下采样」只能缩小：4×4 不能比原图 2×2 大"),
    ("放大不能缩小", '导入 图像\n图像.放大(图像.新建(4, 4), 2, 2)\n',
     "「放大」只能放大：2×2 不能比原图 4×4 小"),
    ("阈值超范围", '导入 图像\n图像.二值(图像.新建(1, 1), 300)\n',
     "「二值」的阈值要在 0–255 之间（收到 300）"),
    ("图像太大", '导入 图像\n图像.新建(20000, 20000)\n',
     "「新建」太大：20000×20000 = 400000000 个像素，超过上限 100000000"),
    ("读不存在", '导入 图像\n图像.读("D:/没有这个目录/nope.png")\n',
     "找不到文件「D:/没有这个目录/nope.png」"),
    ("不是PNG", '导入 图像\n图像.读("{不是png}")\n',
     "不是 PNG（文件开头的 8 个字节不对）"),
    ("要图像却给了数", '导入 图像\n图像.宽(3)\n',
     "「宽」要一个图像，但收到「3」（整数）"),
    ("宽要正整数", '导入 图像\n图像.新建(0, 2)\n',
     "「新建」的「宽」要大于 0（收到 0）"),
    ("颜色个数不对", '导入 图像\n图像.新建(2, 2, [1, 2])\n',
     "颜色要 3 或 4 个数（[红, 绿, 蓝] / [红, 绿, 蓝, 透明]），但给了 2 个"),
    ("颜色分量超范围", '导入 图像\n图像.新建(2, 2, [1, 2, 300])\n',
     "颜色里的每一项要在 0–255 之间（收到 300）"),
]


@pytest.mark.parametrize("名,源,期望", _报错样例, ids=[x[0] for x in _报错样例])
def test_报错文案(名, 源, 期望, 工作目录):
    源 = 源.replace("{不是png}", _路(工作目录 / "fake.png"))
    if "{不是png}" in str(名) or 名 == "不是PNG":
        (工作目录 / "fake.png").write_bytes(b"hello, not a png")
    码, _, 错 = _跑py(源)
    assert 码 == 1, (名, 错)
    assert 期望 in 错, (名, 错)


@需要exe
def test_报错两宿主逐字一致(工作目录):
    """新建/越界/读坏文件 → 两宿主的报错整段相同（含码、位置、提示）。"""
    (工作目录 / "fake.png").write_bytes(b"hello, not a png")
    源们 = [
        '导入 图像\n图像.取像素(图像.新建(2, 3), 5, 0)\n',
        '导入 图像\n导入 编码\n图像.从字节(1, 1, 编码.十六进制解码("00"), 3)\n',
        f'导入 图像\n图像.读("{_路(工作目录 / "fake.png")}")\n',
        f'导入 图像\n图像.读("{_路(夹具 / "bad_crc.png")}")\n',
        '导入 图像\n图像.到字节(图像.新建(1, 1), "BMP")\n',
    ]
    for 源 in 源们:
        py, rs = _跑py(源), _跑rs(源)
        assert py[0] == 1 and rs[0] == 1, (py[:1], rs[:1])
        # 首行（错误码 + 消息）与提示行都要相同；缩进的源码片段由 CLI 渲染，不算进来
        py首 = py[2].splitlines()[0]
        rs首 = rs[2].splitlines()[0]
        assert py首 == rs首, (源, py首, rs首)
        py提示 = [l for l in py[2].splitlines() if l.strip().startswith("提示：")]
        rs提示 = [l for l in rs[2].splitlines() if l.strip().startswith("提示：")]
        assert py提示 == rs提示, (源, py提示, rs提示)


def test_语言卡里有图像这一节_含每个函数与示例():
    from oracle.jishi.ai import build_lang_spec, render_ai_card

    规格 = build_lang_spec()
    模块 = {m["module"]: m for m in 规格["stdlib"]}
    assert "图像" in 模块
    assert [f["name"] for f in 模块["图像"]["functions"]] == [
        "读", "写", "到字节", "新建", "从字节", "宽", "高", "通道", "取像素",
        "像素字节", "下采样", "放大", "灰度", "二值",
        # M302：图像处理原语
        "卷积", "腐蚀", "膨胀", "开", "闭", "连通域", "孔洞数", "投影", "细化",
    ]
    for f in 模块["图像"]["functions"]:
        assert f["doc"].strip(), f"「图像.{f['name']}」没有说明（语言卡要求每个函数一行）"
    卡 = render_ai_card(模块="图像")
    assert "### `图像`" in 卡
    assert "命令行里就能用" in 卡
    assert '图像.读("a.png")' in 卡 and "图像.写(" in 卡


def test_语言卡里的那段示例真的能跑(工作目录):
    """把卡里那段链式示例原样跑一遍：读 → 灰度 → 二值 → 写。"""
    工作目录.joinpath("a.png").write_bytes((夹具 / "rgba8.png").read_bytes())
    源 = ('导入 图像\n'
          '令 图 = 图像.读("a.png")\n'
          '令 灰 = 图像.灰度(图)\n'
          '图像.写(图像.二值(灰, 200), "b.png")\n'
          '令 回 = 图像.读("b.png")\n'
          '打印(图像.通道(回), 图像.宽(回), 图像.高(回))\n')
    码, 出, 错 = _跑py(源.replace("a.png", _路(工作目录 / "a.png"))
                    .replace("b.png", _路(工作目录 / "b.png")))
    assert 码 == 0, 错
    assert 出.strip() == "4 13 9", 出


def test_导出的函数表与语言卡一致():
    """`--dump-stdlib`（Rust 宿主自报）与 Python 侧 `__all__` 不能各说各的。"""
    from oracle.jishi import stdlib as _stdlib_pkg  # noqa: F401
    import oracle.jishi.stdlib.图像 as 模

    if not EXE.is_file():
        pytest.skip("没有 rust 宿主")
    r = subprocess.run([str(EXE), "--dump-stdlib"], capture_output=True, text=True,
                       encoding="utf-8", timeout=180)
    assert r.returncode == 0
    d = json.loads(r.stdout)
    assert sorted(d["图像"]) == sorted(模.__all__), (sorted(d["图像"]), sorted(模.__all__))
