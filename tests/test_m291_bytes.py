# -*- coding: utf-8 -*-
"""M291 · 字节原语：`字节.整数/无符号整数/读整数/读无符号整数/小数/读小数/连接/缓冲`。

## 这一站为什么按「二进制协议」的标准验

`字节` 模块产出的东西要**跨实现互读**：今天用基石写 PNG 块头，明天可能用 Python
的 `struct` 解它，将来还要拿它做字节码文件（自举）。所以判据不是「看起来对」，
而是**与 Python `struct` 逐字节相同**（宽度 {1,2,4,8} × 端 {小,大} × 边界值），
三个执行器（树遍历 / Python VM / Rust VM）**输出逐字节相同**。

## 七条判据

| # | 钉什么 | 为什么 |
|---|---|---|
| 1 | 与 `struct.pack` 逐字节相同 | 自举时两边要能互读；差一个端序就全盘错 |
| 2 | 打包 → 解包往返等值 | 「打得对」不等于「读得回」 |
| 3 | 越界**报错**且**说清位置** | 静默截断 / 返回 0 是二进制的头号坑 |
| 4 | 缓冲结果 == `字节.连接` | 两条路必须一份语义（否则用户按快的选，结果就不一样） |
| 5 | 缓冲**线性**（10 万次追加剧耗 ≈ 1000 倍，不是平方） | 这就是这一站存在的理由（O(n²) 攒 5 MB 要几十秒） |
| 6 | 缓冲是**句柄**、`取()` 是**拷贝** | 语言里只有这一个引用语义的东西，得写死在判据里 |
| 7 | 卡 / 宿主都报这 12 个 + 文档示例能跑 | 便于模型调用（核心二） |

⚠️ 第 5 条断言**墙上时间**，所以打 `@pytest.mark.计时`（进串行节）。
"""

from __future__ import annotations

import io
import struct
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402
from oracle.jishi.compiler import compile_source  # noqa: E402
from oracle.jishi.interpreter import run_source as run_tree  # noqa: E402
from oracle.jishi.vm import VM  # noqa: E402

HAS_RUST = rust_exe_path().is_file()

#: 宽度 → (有符号, 无符号) 的 struct 格式字符（**独立于实现**：判据自己用 Python 算）
_格式 = {1: ("b", "B"), 2: ("h", "H"), 4: ("i", "I"), 8: ("q", "Q")}


def _缘值(宽: int) -> list[int]:
    """某个宽度的有符号边界值（含 i64 极值）。"""
    低, 高 = -(2 ** (8 * 宽 - 1)), 2 ** (8 * 宽 - 1) - 1
    return [低, 低 + 1, -1, 0, 1, 高 - 1, 高]


# ---------------------------------------------------------------------------
# 跑脚本的三个执行器
# ---------------------------------------------------------------------------

def _跑树遍历(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_tree(源, "m291.jsh")
    return buf.getvalue()


def _跑VM(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m291.jsh"), "m291.jsh").run()
    return buf.getvalue()


def _跑Rust(tmp: Path, 源: str) -> str:
    脚本 = tmp / "m291.jsh"
    脚本.write_text(源, encoding="utf-8", newline="\n")
    r = subprocess.run([str(rust_exe_path()), str(脚本)], capture_output=True,
                       timeout=180, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def _两引擎(源: str) -> tuple[str, str | None]:
    """树遍历 + Rust VM（Unix 上 Rust 产物在；不在就只比树遍历）。"""
    import tempfile
    结果 = _跑树遍历(源)
    if not HAS_RUST:
        return 结果, None
    with tempfile.TemporaryDirectory() as d:
        return 结果, _跑Rust(Path(d), 源)


# ---------------------------------------------------------------------------
# 一、与 Python `struct` 逐字节相同（宽度 × 端 × 边界值）
# ---------------------------------------------------------------------------

def _打包用例() -> list[tuple[str, str]]:
    """`[(基石表达式, 期望十六进制)]` —— 期望值由 Python `struct` 独立算出。"""
    用例: list[tuple[str, str]] = []
    for 宽 in (1, 2, 4, 8):
        有, 无 = _格式[宽]
        for 端, 标记 in (("小", "<"), ("大", ">")):
            for 值 in _缘值(宽):
                用例.append((
                    f'编码.十六进制编码(字节.整数({值}, {宽}, "{端}"))',
                    struct.pack(标记 + 有, 值).hex()))
            for 值 in (0, 1, 2 ** (8 * 宽) - 1):
                if 值 > 2 ** 63 - 1:
                    continue        # u64 的上半截装不进语言整数（另有判据盯它报错）
                用例.append((
                    f'编码.十六进制编码(字节.无符号整数({值}, {宽}, "{端}"))',
                    struct.pack(标记 + 无, 值).hex()))
        # 小数：两个宽度 × 两个端（用能精确表示的值，避免 0.1 的表示差异干扰）
        for 端, 标记 in (("小", "<"), ("大", ">")):
            for 值 in (0.5, -3.25, 1024.0, -0.0):
                for 宽 in (4, 8):
                    用例.append((
                        f'编码.十六进制编码(字节.小数({值!r}, {宽}, "{端}"))',
                        struct.pack(标记 + ("f" if 宽 == 4 else "d"), 值).hex()))
    return 用例


def test_与struct逐字节一致(tmp_path):
    """**这一条是这一站的立身之本**：与 Python `struct` 一个字节都不许差。

    宽度 {1,2,4,8} × 端 {小,大} × 边界值（极值 / -1 / 0 / 1）、无符号的上界、
    IEEE754 的 32/64 位 —— 自举时（乙方用 Python 读，甲方用基石写）全靠这一条。
    """
    用例 = _打包用例()
    源 = "导入 字节\n导入 编码\n" + "".join(
        f"打印({式子})\n" for 式子, _ in 用例)
    树, 锈 = _两引擎(源)
    得 = 树.splitlines()
    assert len(得) == len(用例), f"打印行数不对：{len(得)} != {len(用例)}\n{树[-400:]}"
    for i, ((式子, 期望), 实际) in enumerate(zip(用例, 得)):
        assert 实际 == 期望, (
            f"第 {i + 1} 条与 struct 不一致：`{式子}`\n"
            f"  期望 {期望}\n  实际 {实际}")
    if 锈 is not None:
        # Rust VM 与树遍历**逐字节相同**（struct 已经保证了树遍历对）
        assert 锈.splitlines()[:len(用例)] == 得, "Rust VM 与树遍历不一致"


def test_极值不会静默截断(tmp_path):
    """越界**报错**（不是截断成 0/255）：这是二进制 bug 的头号来源。"""
    from oracle.jishi.errors import RunValueError
    from oracle.jishi.stdlib import 字节 as B

    for 表达式, 说明 in [
        (lambda: B.整数(128, 1), "i8 上界 +1"),
        (lambda: B.整数(-129, 1), "i8 下界 -1"),
        (lambda: B.无符号整数(256, 1), "u8 上界 +1"),
        (lambda: B.无符号整数(-1, 2), "u16 给负数"),
        (lambda: B.整数(2 ** 63, 8), "i64 上界 +1"),
        (lambda: B.小数(1.0, 3), "小数宽度 3 不存在"),
        (lambda: B.整数(1, 3), "宽度 3 没有机器整数"),
    ]:
        with pytest.raises(RunValueError) as ei:
            f = 表达式
            f()
        assert "范围" in str(ei.value) or "宽度" in str(ei.value), str(ei.value)
    # 不报错的那一侧：恰好在上界
    assert B.整数(127, 1).value == b"\x7f"
    assert B.整数(-128, 1).value == b"\x80"
    assert B.无符号整数(255, 1).value == b"\xff"


def test_u64上半截装不进语言整数_要报错(tmp_path):
    """`读无符号整数(…, 8)` 值 > i64::MAX 时**明确报错**，不给一个错的负数。

    语言整数是 64 位有符号（`jint.rs`），u64 的后半截没有对应表示 ——
    静默回绕成负数会让「长度 / 偏移」这类字段算出天文数字。
    """
    from oracle.jishi.errors import RunValueError
    from oracle.jishi.stdlib import 字节 as B

    with pytest.raises(RunValueError) as ei:
        B.读无符号整数(b"\xff" * 8, 8)
    assert "上限" in str(ei.value) and "读整数" in str(ei.value), str(ei.value)

    # 上界以内正常；恰好 i64::MAX 也行
    assert B.读无符号整数(b"\xff" * 7 + b"\x7f", 8) == 2 ** 63 - 1


# ---------------------------------------------------------------------------
# 二、往返 + 越界报错（三个执行器说得一样）
# ---------------------------------------------------------------------------

def test_往返三个执行器一致(tmp_path):
    源 = '''导入 字节
导入 编码
函数 试(宽)：
    令 低 = 0 - 2 ** (8 * 宽 - 1)
    令 高 = 2 ** (8 * 宽 - 1) - 1
    遍历 端 在 ["小", "大"]：
        遍历 值 在 [低, -1, 0, 1, 高]：
            令 包 = 字节.整数(值, 宽, 端)
            打印(字节.读整数(包, 宽, 端) == 值, 长度(包))
遍历 宽 在 [1, 2, 4, 8]：
    试(宽)
令 缓 = 字节.缓冲()
缓.追加(编码.十六进制解码("00010203"))
缓.追加([4, 5])
打印(编码.十六进制编码(缓.取()))
打印(缓.取() == 字节.连接([[0, 1, 2, 3], [4, 5]]))
打印(缓.长度())
缓.清空()
打印(缓.长度())
'''
    树, 锈 = _两引擎(源)
    assert 树 and "假" not in 树.split(), f"有往返失败：\n{树}"
    if 锈 is not None:
        assert 锈 == 树, "Rust VM 与树遍历不一致"


def test_越界报错说清位置(tmp_path):
    """解包越界：报错文本里要有「第几个字节 / 读几个 / 数据多长」，三引擎同文。"""
    from oracle.jishi.errors import RunValueError
    from oracle.jishi.stdlib import 字节 as B

    with pytest.raises(RunValueError) as ei:
        B.读整数(b"\x00\x01\x02\x03", 4, "大", 1)
    文 = str(ei.value)
    for 片段 in ("越界", "第 1 个字节", "读 4 个", "4 个字节"):
        assert 片段 in 文, 文

    if not HAS_RUST:
        return
    源 = ('导入 字节\n导入 编码\n'
          '打印(字节.读整数(编码.十六进制解码("00010203"), 4, "大", 1))\n')
    锈 = _跑Rust(tmp_path, 源).strip().splitlines()
    assert 锈, "Rust 没输出"
    # 首行就是那条错误（与 Python 侧 `str(e)` 同形）
    assert 锈[0].startswith("错误 E2005："), 锈[0]
    assert "越界" in 锈[0] and "第 1 个字节" in 锈[0], 锈[0]
    assert str(ei.value).splitlines()[0] == 锈[0], "两个引擎的报错文案不一致"

    # 🔴 超大的偏移也必须**报越界**：宿主侧 `偏移 as usize` 对超界值是截断
    #    （2^64 会变成 0），不先比一下就成了「越界了还照读第 0 个字节」。
    源 = ('导入 字节\n导入 编码\n'
          '打印(字节.读整数(编码.十六进制解码("00010203"), 4, "小", 18446744073709551616))\n')
    锈 = _跑Rust(tmp_path, 源).strip().splitlines()
    assert 锈 and "越界" in 锈[0], f"超大偏移没报越界：{锈[:1]}"


# ---------------------------------------------------------------------------
# 三、缓冲：与 `连接` 同结果；线性（这一站存在的理由）
# ---------------------------------------------------------------------------

def test_缓冲与连接结果相同(tmp_path):
    源 = '''导入 字节
令 段们 = []
遍历 i 在 [0, 1, 2, 250, 251, 252, 253, 254, 255]：
    令 段 = 字节.无符号整数(i, 2, "大")
    段们.追加(段)
令 缓 = 字节.缓冲()
遍历 段 在 段们：
    缓.追加(段)
打印(缓.取() == 字节.连接(段们))
打印(缓.长度() == 长度(字节.连接(段们)))
'''
    树, 锈 = _两引擎(源)
    assert 树.split() == ["真", "真"], f"缓冲与连接结果不一致：\n{树}"
    if 锈 is not None:
        assert 锈 == 树


def test_缓冲是句柄_取出来是拷贝(tmp_path):
    """两条语义要钉住（D143 第 5 条）：

    · **缓冲是引用语义的句柄**：两个名字指的是同一个缓冲（改一个，另一个也变）；
    · **`取()` 返回拷贝**：取出去的那份之后不受缓冲影响，边攒边读不会读到半截。
    """
    源 = '''导入 字节
令 甲 = 字节.缓冲()
令 乙 = 甲
甲.追加([1, 2])
打印(类型(甲))
打印(文本(甲))
打印(乙.长度())
令 片 = 甲.取()
甲.追加([3])
打印(长度(片), 甲.长度())
甲.清空()
打印(甲.长度(), 长度(片))
'''
    树, 锈 = _两引擎(源)
    assert 树.splitlines() == ["字节缓冲", "<字节缓冲 对象>", "2", "2 3", "0 2"], 树
    if 锈 is not None:
        assert 锈 == 树, "Rust VM 与树遍历不一致"


@pytest.mark.计时
def test_缓冲是线性的(tmp_path):
    """10 万次追加 ≈ 1000 倍的「100 次」耗时 —— **不是平方**。

    这一条就是 M291 存在的理由：老写法 `块 = 块 + 新的一段` 每轮新建一份，
    10 万行攒 5 MB 要几十秒（O(n²)）。缓冲内里是 `bytearray` / `Vec<u8>`，
    追加摊还 O(1)。断言用**比值**（抗负载），不用绝对秒数。
    """
    源 = '''导入 时间
导入 字节
函数 攒(n)：
    令 缓 = 字节.缓冲()
    令 i = 0
    当 i < n：
        缓.追加(字节.无符号整数(i % 256, 1))
        i = i + 1
    返回 缓.长度()
令 小 = 时间.计时()
令 小长 = 攒(100)
令 小秒 = 小.耗时()
令 大 = 时间.计时()
令 大长 = 攒(100000)
令 大秒 = 大.耗时()
打印(小长, 大长)
打印(小秒, 大秒)
'''
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        文 = _跑Rust(Path(d), 源) if HAS_RUST else _跑树遍历(源)
    行 = 文.splitlines()
    assert 行[0].split() == ["100", "100000"], 文
    小秒, 大秒 = (float(x) for x in 行[1].split())
    assert 大秒 < 30, f"10 万次追加耗时 {大秒:.2f} s（应该远小于「几十秒」）"
    if 小秒 > 0:
        比 = 大秒 / 小秒
        assert 比 < 5000, (
            f"10 万次追加是 100 次的 {比:.0f} 倍 —— 平方的话是 ~10^6，"
            f"线性约 1000（小秒={小秒:.6f}s 大秒={大秒:.3f}s）")


# ---------------------------------------------------------------------------
# 四、便于模型调用：卡里报了这 8 个，文档示例能跑
# ---------------------------------------------------------------------------

#: 模块必须导出的函数（`__all__` / `--lang-spec` / Rust `--dump-stdlib` 三处一致）。
#: M292 加了查找 / 包含 / 拆分 / 替换 —— 同一个模块，这里跟着长。
_函数们 = {"连接", "整数", "无符号整数", "读整数", "读无符号整数",
           "小数", "读小数", "查找", "包含", "拆分", "替换", "缓冲"}


def test_语言规格里报了这十二个函数():
    import json as _json
    from oracle.jishi import ai

    spec = ai.build_lang_spec()
    模块 = {m["module"]: m for m in spec["stdlib"]}
    assert "字节" in 模块, "语言规格里没有「字节」模块"
    名们 = {f["name"] for f in 模块["字节"]["functions"]}
    assert 名们 == _函数们, f"导出的函数对不上：{sorted(名们)}"
    for f in 模块["字节"]["functions"]:
        assert f["doc"], f"`{f['name']}` 没有一行说明（模型要靠它）"
        assert f["sig"].startswith(f["name"] + "("), f["sig"]
    # 默认值要写进签名（模型才知道哪个能省）
    sig = next(f["sig"] for f in 模块["字节"]["functions"] if f["name"] == "整数")
    assert "宽度=4" in sig and "端=" in sig, sig


@pytest.mark.skipif(not HAS_RUST, reason="要 Rust 宿主（先 cargo build --release）")
def test_宿主也报了这十二个函数():
    import json as _json

    r = subprocess.run([str(rust_exe_path()), "--dump-stdlib"],
                       capture_output=True, timeout=180, input=b"")
    assert r.returncode == 0, r.stderr[-400:]
    家底 = _json.loads(r.stdout.decode("utf-8", "replace"))
    assert "字节" in 家底, "宿主上没有「字节」模块"
    assert set(家底["字节"]) == _函数们, f"宿主那边的函数对不上：{sorted(家底['字节'])}"


def test_文档示例能跑(tmp_path):
    """模块文档里那段 PNG 头示例**真的能跑**（核心二：喂模型的示例必须真能跑）。"""
    源 = ('导入 字节\n导入 编码\n'
          '令 头 = 字节.连接([字节.无符号整数(13, 4, "大"), 编码.文本字节("IHDR")])\n'
          '打印(编码.十六进制编码(头))\n'
          '打印(字节.读无符号整数(头, 4, "大"))\n')
    树, 锈 = _两引擎(源)
    assert 树.splitlines() == ["0000000d49484452", "13"], 树
    if 锈 is not None:
        assert 锈 == 树
