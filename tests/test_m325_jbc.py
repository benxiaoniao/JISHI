# -*- coding: utf-8 -*-
"""M325 · 自举地基：JBC v1 二进制字节码 + 源码字节 / UTF-8 容错。

## 这一站做了什么（D181）

1. **JBC v1（Jishi ByteCode）**：把只有 JSON 文本的字节码定成二进制格式
   （小端；16 字节头 `JBC1` + 版本 + flags + 载荷长 + 保留；载荷之后 32 字节
   sha256(载荷)）。字段与 JSON `Code` 一一对应、**只换编码不新增语义**；
   格式规范见 `docs/字节码格式.md`。
   - Python `oracle/jishi/jbc.py` 与 Rust `frontend/src/jbc.rs` 各一份镜像；
     **同一份 Module 两宿主写出的字节逐字节相同**；`字节` 标准库原语打包/解包。
   - CLI：`--dump-bytecode` 默认仍出 JSON（兼容），加 `--二进制` 出 JBC；
     `--load-bytecode` 按魔数自动认两种格式（文件与 `--stdin` 都按字节读）。
   - 损坏矩阵（太短 / 坏魔数 / 未知版本 / flags / 保留位 / 长度不符 / 截断 /
     校验和 / 非法 UTF-8 / 未知标签 / 大整数非十进制 / 未知操作码 / 退役操作码 /
     离谱计数 / 末尾多余 / 入口越界 / 没有代码块 / 非 JBC 非 UTF-8）：
     两宿主都报**逐字相同**的中文可操作错，退出码 1，无 traceback / panic。
2. **`编码.字节文本(数据, 容错=假)`**：默认仍是严格报错；`容错=真` 把非法
   UTF-8 换成 `U+FFFD`，口径与 Rust `from_utf8_lossy` 对齐（开工前对拍
   85,792 例：1/2 字节全穷举 + 随机 3–6 字节，**0 差异**）。三执行器同输出。
3. **源码字节链钉住**：`文件.读字节` + `编码.字节文本` 与 `文件.读文本` 在
   BOM / CRLF / 孤立 CR / 末尾无换行 / 空文件上逐字节一致；非法 UTF-8 文件
   在「字节层」「文件层」「CLI 读源码层」各自报固定文案（两宿主一致）。

## 判据怎么分

- **格式**：头部结构 / sha256 自洽；全语料 JSON→JBC→JSON 规范化后逐字节等值；
  两宿主对全部语料（除 3 个已知 jishlib 展开差异语料）与特性覆盖源码写出同字节。
- **运行**：两种格式 `--load-bytecode`（文件与 stdin）输出逐字节相同；
  损坏矩阵两宿主报错逐字相同。
- **容错**：`字节文本(…, 容错=真)` 多组非法字节三执行器一致；文件四边界。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import struct
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path                            # noqa: E402
from oracle.jishi import ai                                   # noqa: E402
from oracle.jishi import jbc                                  # noqa: E402
from oracle.jishi import serialize                            # noqa: E402
from oracle.jishi.compiler import compile_source              # noqa: E402
from oracle.jishi.errors import JishiError                    # noqa: E402
from oracle.jishi.interpreter import run_source               # noqa: E402
from oracle.jishi.vm import VM                                # noqa: E402

RUST = rust_exe_path()
need_rust = pytest.mark.skipif(
    not RUST.is_file(),
    reason="Rust 宿主未构建（cargo build --release）",
)

CORPUS = sorted((ROOT / "tests" / "cases").glob("*.jsh"))

#: Rust `--dump-bytecode` 的**已知差异**（见 `rust/src/run.rs` 顶部注释）：
#: Python 侧编译前会展开「用基石写的标准库」（`stdlib-jishi/*.jsh`），Rust 宿主
#: 不展开（用原生实现）。这 3 个语料用到那些模块，两边 JSON 字节码本就不同 ——
#: 不是 JBC 的差异；它们在下面按「各自往返 / 各自能跑」验。
_已知展开差异 = {"27_标准库新增.jsh", "36_标准库_M117.jsh", "43_科学计算_M143.jsh"}


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _py_cli(*args, input_bytes=b"", cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "oracle.jishi.cli", *[str(a) for a in args]],
        capture_output=True, input=input_bytes, env=_env(),
        cwd=str(cwd) if cwd else None, timeout=180,
    )


def _rs(*args, input_bytes=b"", cwd=None):
    return subprocess.run(
        [str(RUST), *[str(a) for a in args]],
        capture_output=True, input=input_bytes, env=_env(),
        cwd=str(cwd) if cwd else None, timeout=180,
    )


def _树(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        run_source(源, "m325.jsh")
    return buf.getvalue()


def _pyvm(源: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        VM(compile_source(源, "m325.jsh"), "m325.jsh").run()
    return buf.getvalue()


def _三引擎(源: str, tmp_path: Path, 名: str = "m325.jsh") -> str:
    """树遍历 / Python VM / Rust VM（有构建时）三边输出必须一致。"""
    出 = {"树遍历": _树(源), "Python VM": _pyvm(源)}
    if RUST.is_file():
        p = tmp_path / 名
        p.write_text(源, encoding="utf-8", newline="\n")
        r = _rs(p)
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-1500:]
        出["Rust VM"] = r.stdout.decode("utf-8", "replace")
    assert len(set(出.values())) == 1, f"三执行器不一致：{出}"
    return next(iter(出.values()))


def _jbc_of(源: str, 文件名: str = "m325.jsh") -> bytes:
    return jbc.dump_jbc(compile_source(源, 文件名))


# ---------------------------------------------------------------------------
# 一、JBC v1：头部、往返、两宿主同字节
# ---------------------------------------------------------------------------

def test_头部字段与校验和():
    源 = '打印("你好", 1 + 2)\n'
    数据 = _jbc_of(源)
    assert 数据[:4] == b"JBC1"
    版本, 标志, 载荷长, 保留 = struct.unpack("<HHII", 数据[4:16])
    assert (版本, 标志, 保留) == (1, 0, 0)
    assert len(数据) == 16 + 载荷长 + 32
    载荷 = 数据[16:16 + 载荷长]
    assert 数据[16 + 载荷长:] == hashlib.sha256(载荷).digest()
    # 头部解出来就是同一份 Module（JSON 规范文本逐字节相同）
    cmod = compile_source(源, "m325.jsh")
    还原 = jbc.loads_jbc(数据)
    assert serialize.dump_json(还原) == serialize.dump_json(cmod)
    assert jbc.dump_jbc(还原) == 数据


def test_全语料_JSON到JBC到JSON逐字节等值():
    条数 = 0
    for p in CORPUS:
        源 = p.read_text(encoding="utf-8")
        cmod = compile_source(源, str(p))
        j1 = serialize.dump_json(cmod)
        字节 = jbc.dump_jbc(cmod)
        还原 = jbc.loads_jbc(字节)
        assert serialize.dump_json(还原) == j1, p.name
        assert jbc.dump_jbc(还原) == 字节, p.name
        条数 += 1
    assert 条数 >= 60, f"语料数不对：{条数}"


@need_rust
def test_全语料_两宿主JBC逐字节相同():
    比对 = 0
    for p in CORPUS:
        if p.name in _已知展开差异:
            continue
        源 = p.read_text(encoding="utf-8")
        py_bytes = jbc.dump_jbc(compile_source(源, str(p)))
        r = _rs("--dump-bytecode", p, "--二进制")
        assert r.returncode == 0, (p.name, r.stderr.decode("utf-8", "replace")[:500])
        assert r.stdout == py_bytes, f"{p.name}：两宿主 JBC 字节不同"
        比对 += 1
    assert 比对 >= 60, f"实际比对语料数：{比对}"


#: 特性覆盖（两宿主必须同字节）：把 M318–M324 的新语法/指令都编一遍。
特性源 = {
    "基础与容器": '''令 甲 = 1
令 乙 = 2.5
令 丙 = "你好🌍"
令 丁 = [1, 2, 3]
令 戊 = {"键": 甲, "数": 乙}
令 己 = 真
打印(甲 + 乙, 丙, 丁, 戊, 己, 空)
''',
    "函数闭包默认与星号": '''函数 外(甲)：
    令 乙 = 2
    函数 内(丙 = 1, *余, **选)：
        返回 甲 + 乙 + 丙
    返回 内
令 闭 = 外(10)
打印(闭(3), 闭(3, 4, 5, 键=1))
''',
    "类继承与超": '''类 动物：
    函数 初始化(自身, 名)：
        自身.名 = 名
    函数 说(自身)：
        返回 "我是" + 自身.名
类 狗 继承 动物：
    函数 说(自身)：
        返回 超().说() + "汪"
打印(新建 狗("旺财").说())
''',
    "记录类型": '''记录 点：
    横
    纵 = 0
令 甲 = 点(1, 2)
打印(甲, 甲.改(纵 = 9))
''',
    "位运算与多语句匿名": '''令 甲 = (5 & 3) | (1 << 2)
令 乙 = 甲 ^ 7 >> 1
令 列 = [1, 2, 3]
令 映射 = 列.映射(函数(x)：
    令 y = x * 2
    返回 y + 1
)
打印(甲, 乙, 映射)
''',
    "匹配枚举与推导式": '''枚举 色：
    红
    绿
令 乙 = [i * i 遍历 i 在 范围(4) 如果 i > 1]
令 命中 = 0
匹配 色.绿：
    情形 色.红：
        命中 = 1
    情形 其他：
        命中 = 2
打印(乙, 命中)
''',
    "大整数与特殊浮点": '''令 甲 = 9223372036854775808
令 乙 = -123456789012345678901234567890
令 丙 = 0.0
令 丁 = 1e300
令 戊 = "换行\\n与制表\\t还有\\"引号\\""
打印(甲, 乙, 丙, 丁, 戊)
''',
}


@need_rust
@pytest.mark.parametrize("名字", list(特性源))
def test_特性源码_两宿主JBC逐字节相同(名字, tmp_path):
    源 = 特性源[名字]
    p = tmp_path / f"{名字}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    py_bytes = jbc.dump_jbc(compile_source(源, str(p)))
    r = _rs("--dump-bytecode", p, "--二进制")
    assert r.returncode == 0, (名字, r.stderr.decode("utf-8", "replace")[:800])
    assert r.stdout == py_bytes, f"{名字}：两宿主 JBC 字节不同"
    # 各自解码往返：JSON 规范文本一致
    还原 = jbc.loads_jbc(py_bytes)
    assert serialize.dump_json(还原) == serialize.dump_json(compile_source(源, str(p)))


@need_rust
def test_大整数常量_JBC往返与两宿主运行一致(tmp_path):
    源 = ("令 甲 = 9223372036854775808\n"
          "令 乙 = -123456789012345678901234567890\n"
          "打印(甲, 乙)\n")
    p = tmp_path / "大整数.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    py_bytes = jbc.dump_jbc(compile_source(源, str(p)))
    r = _rs("--dump-bytecode", p, "--二进制")
    assert r.returncode == 0 and r.stdout == py_bytes
    jbc_path = tmp_path / "大整数.jbc"
    jbc_path.write_bytes(py_bytes)
    py_out = _py_cli("--load-bytecode", jbc_path)
    rs_out = _rs("--load-bytecode", jbc_path)
    assert py_out.returncode == 0 and rs_out.returncode == 0
    assert py_out.stdout == rs_out.stdout == "9223372036854775808 -123456789012345678901234567890\n".encode()


# ---------------------------------------------------------------------------
# 二、CLI：默认 JSON 不动、--二进制、--load-bytecode 自动识别
# ---------------------------------------------------------------------------

def test_dump_bytecode默认仍是JSON(tmp_path):
    p = tmp_path / "小.jsh"
    p.write_text('打印("甲", 1 + 2)\n', encoding="utf-8", newline="\n")
    r = _py_cli("--dump-bytecode", p)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[:500]
    d = json.loads(r.stdout.decode("utf-8"))
    assert d["format"] == "jishi-bytecode" and d["version"] == 4 and d["checksum"]
    b = _py_cli("--dump-bytecode", p, "--二进制")
    assert b.returncode == 0 and b.stdout[:4] == b"JBC1"
    assert b.stdout == _jbc_of(p.read_text(encoding="utf-8"), str(p))
    if RUST.is_file():
        rr = _rs("--dump-bytecode", p)
        assert rr.returncode == 0
        assert json.loads(rr.stdout.decode("utf-8")) == d
        rb = _rs("--dump-bytecode", p, "--二进制")
        assert rb.returncode == 0 and rb.stdout == b.stdout


def test_load_bytecode_两种格式跑出同一输出(tmp_path):
    源 = ('导入 编码\n'
          '函数 加(a, b = 2)：\n'
          '    返回 a + b\n'
          '令 列 = [加(1), 加(2, 3)]\n'
          '打印(列, 编码.十六进制编码(编码.文本字节("你好")))\n')
    p = tmp_path / "双格式.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    js = tmp_path / "双格式.json"
    jb = tmp_path / "双格式.jbc"
    js.write_bytes(_py_cli("--dump-bytecode", p).stdout)
    jb.write_bytes(_py_cli("--dump-bytecode", p, "--二进制").stdout)
    期望 = _py_cli(p).stdout
    assert 期望.decode("utf-8") == "[3, 5] e4bda0e5a5bd\n"
    结果 = []
    for 字节码 in (js, jb):
        for cmd in ([lambda: _py_cli("--load-bytecode", 字节码)] +
                    ([lambda: _rs("--load-bytecode", 字节码)] if RUST.is_file() else [])):
            r = cmd()
            结果.append((r.returncode, r.stdout, r.stderr))
    assert len(结果) >= 2
    assert len(set(结果)) == 1, f"两种格式/两宿主输出不一致：{结果}"
    assert 结果[0][0] == 0 and 结果[0][1] == 期望


def test_load_bytecode_stdin两种格式(tmp_path):
    源 = '打印("标准输入", 6 * 7)\n'
    p = tmp_path / "输入.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    j = _py_cli("--dump-bytecode", p).stdout
    b = _py_cli("--dump-bytecode", p, "--二进制").stdout
    期望 = "标准输入 42\n".encode()
    命令 = [lambda d: _py_cli("--load-bytecode", "--stdin", input_bytes=d)]
    if RUST.is_file():
        命令.append(lambda d: _rs("--load-bytecode", "--stdin", input_bytes=d))
    for d in (j, b):
        for 跑 in 命令:
            r = 跑(d)
            assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[:500]
            assert r.stdout == 期望


# ---------------------------------------------------------------------------
# 三、损坏矩阵：两宿主都报逐字相同的中文可错、不 panic
# ---------------------------------------------------------------------------

def _定位(payload: bytes) -> dict:
    """按规范走一遍载荷，记下要篡改的偏移（测试自带的小解析器）。"""
    pos = 0

    def u8():
        nonlocal pos
        v = payload[pos]
        pos += 1
        return v

    def u32():
        nonlocal pos
        v = int.from_bytes(payload[pos:pos + 4], "little")
        pos += 4
        return v

    def s():
        nonlocal pos
        n = u32()
        off = pos
        pos += n
        return off

    info = {}
    info["consts_n_off"] = pos
    consts_n = u32()
    tags, texts = [], []
    for _ in range(consts_n):
        tags.append(pos)
        tag = u8()
        if tag in (3, 4):
            pos += 8
        elif tag in (5, 6):
            texts.append((tag, s()))
    names_n = u32()
    for _ in range(names_n):
        s()
    kw_n = u32()
    for _ in range(kw_n):
        k = u32()
        for _ in range(k):
            s()
    info["codes_n_off"] = pos
    codes_n = u32()
    codes = []
    for _ in range(codes_n):
        s()
        n = u32()
        for _ in range(n):
            s()
        for _ in range(4):
            n = u32()
            pos += 8 * n
        pos += 8
        for _ in range(3):
            n = u32()
            for _ in range(n):
                s()
        pos += 8
        h = u32()
        for _ in range(h):
            pos += 8
            s()
        ins_n_off = pos
        ins_n = u32()
        ins_off = pos
        pos += ins_n * 42
        s()
        pos += 8
        codes.append({"ins_n_off": ins_n_off, "ins_off": ins_off, "ins_n": ins_n})
    info["main_off"] = pos
    pos += 8
    info["filename_off"] = s()
    assert pos == len(payload), (pos, len(payload))
    info["tags"] = tags
    info["texts"] = texts
    info["codes"] = codes
    return info


def _重封(payload: bytes, version: int = 1, flags: int = 0, reserved: int = 0) -> bytes:
    head = b"JBC1" + struct.pack("<HHII", version, flags, len(payload), reserved)
    return head + payload + hashlib.sha256(payload).digest()


def _造损坏矩阵() -> dict:
    源 = ('令 大 = 9223372036854775808\n'
          '令 甲 = 1\n'
          '打印("甲", 甲, 大)\n')
    基 = _jbc_of(源, "m325文件名.jsh")
    载荷长 = int.from_bytes(基[8:12], "little")
    载荷 = 基[16:16 + 载荷长]
    位 = _定位(载荷)
    出 = {}
    出["太短"] = (b"JBC1" + b"\x00" * 7, "字节码太短")
    出["坏魔数"] = (b"JBC9" + 基[4:], "魔数不对")
    出["未知版本"] = (_重封(载荷, version=2), "版本 v2 不兼容")
    出["标志非零"] = (_重封(载荷, flags=1), "flags 不为 0")
    出["保留非零"] = (_重封(载荷, reserved=1), "保留字段不为 0")
    出["长度不符"] = (基[:8] + struct.pack("<I", 载荷长 + 1) + 基[12:], "长度不符")
    出["尾部缺一字节"] = (基[:-1], "长度不符")
    出["头中截断"] = (基[:10], "字节码太短")
    出["载荷中截断"] = (基[:40], "长度不符")
    出["载荷内部截断"] = (
        _重封(载荷[:位["filename_off"] + 2]), "载荷不完整")
    出["校验和不匹配"] = (
        基[:16] + bytes([载荷[0] ^ 0xFF]) + 基[17:], "校验和不匹配")
    p = bytearray(载荷)
    p[位["filename_off"]] = 0xFF
    出["非法UTF8"] = (_重封(bytes(p)), "不是合法 UTF-8")
    p = bytearray(载荷)
    p[位["tags"][0]] = 99
    出["未知常量标签"] = (_重封(bytes(p)), "类型标签 99 未知")
    大串偏移 = next(off for tag, off in 位["texts"] if tag == 6)
    p = bytearray(载荷)
    p[大串偏移] = ord("x")
    出["大整数非十进制"] = (_重封(bytes(p)), "不是十进制整数")
    ins_off = 位["codes"][0]["ins_off"]
    p = bytearray(载荷)
    p[ins_off:ins_off + 2] = struct.pack("<H", 200)
    出["未知操作码"] = (_重封(bytes(p)), "操作码 200 未知")
    p = bytearray(载荷)
    p[ins_off:ins_off + 2] = struct.pack("<H", 49)
    出["退役操作码"] = (_重封(bytes(p)), "已退役")
    p = bytearray(载荷)
    p[位["consts_n_off"]:位["consts_n_off"] + 4] = struct.pack("<I", 0xFFFFFFFF)
    出["常量计数离谱"] = (_重封(bytes(p)), "计数异常")
    p = bytearray(载荷)
    n_off = 位["codes"][0]["ins_n_off"]
    p[n_off:n_off + 4] = struct.pack("<I", 100000)
    出["指令计数离谱"] = (_重封(bytes(p)), "计数异常")
    出["载荷末尾多余"] = (_重封(载荷 + b"\x00"), "末尾还有 1 字节")
    p = bytearray(载荷)
    p[位["main_off"]:位["main_off"] + 8] = struct.pack("<q", 9)
    出["入口越界"] = (_重封(bytes(p)), "入口代码块编号 9 越界")
    空载荷 = struct.pack("<IIIIqI", 0, 0, 0, 0, 0, 0)
    出["没有代码块"] = (_重封(空载荷), "没有任何代码块")
    出["非JBC非UTF8"] = (
        b"\xff\xfe\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e",
        "不是 UTF-8 文本，也不是 JBC 字节码",
    )
    return 出


损坏矩阵 = _造损坏矩阵()


@pytest.mark.parametrize("名字", list(损坏矩阵))
def test_损坏矩阵_两宿主逐字报错且不崩(名字, tmp_path):
    数据, 要含 = 损坏矩阵[名字]
    p = tmp_path / "坏.jbc"
    p.write_bytes(数据)
    r = _py_cli("--load-bytecode", p)
    py_err = r.stderr.decode("utf-8", "replace")
    assert r.returncode == 1, (名字, r.returncode, py_err)
    assert py_err.startswith("字节码加载失败："), (名字, py_err)
    assert 要含 in py_err, (名字, py_err)
    assert "Traceback" not in py_err and "panicked" not in py_err.lower(), py_err
    if RUST.is_file():
        rr = _rs("--load-bytecode", p)
        rs_err = rr.stderr.decode("utf-8", "replace")
        assert rr.returncode == 1, (名字, rr.returncode, rs_err)
        assert "panicked" not in rs_err.lower(), rs_err
        assert rs_err == py_err, f"{名字}：两宿主报错不同\nP: {py_err!r}\nR: {rs_err!r}"


# ---------------------------------------------------------------------------
# 四、编码.字节文本(数据, 容错=真) 与源码字节链
# ---------------------------------------------------------------------------

HEX例 = [
    "FF", "E4B8", "E4B8FF", "F09F", "F09F98", "EDA080", "C0AF",
    "E08080", "F4908080", "80BF", "E4B841", "F0908080",
    "414243", "E4B8AD", "E4B8AD41FF",
]


@pytest.mark.parametrize("十六", HEX例)
def test_字节文本_容错真_三执行器逐字节一致(十六, tmp_path):
    源 = (
        "导入 编码\n"
        f'令 数据 = 编码.十六进制解码("{十六}")\n'
        "令 甲 = 编码.字节文本(数据, 容错=真)\n"
        "令 乙 = 编码.字节文本(数据, 真)\n"
        "打印(编码.十六进制编码(编码.文本字节(甲)),\n"
        "     编码.十六进制编码(编码.文本字节(乙)))\n"
    )
    期望 = bytes.fromhex(十六).decode("utf-8", "replace").encode("utf-8").hex()
    assert _三引擎(源, tmp_path) == f"{期望} {期望}\n"


def test_字节文本_严格默认与容错假仍报错_三执行器一致(tmp_path):
    源 = (
        "导入 编码\n"
        '令 数据 = 编码.十六进制解码("E4B8FF")\n'
        "尝试：\n"
        "    编码.字节文本(数据)\n"
        "捕获 异常 为 e：\n"
        '    打印("严格", e.类型, "|", e.消息)\n'
        "尝试：\n"
        "    编码.字节文本(数据, 容错=假)\n"
        "捕获 异常 为 e：\n"
        '    打印("容错假", e.类型, "|", e.消息)\n'
    )
    期望 = (
        "严格 值错误 | 这些字节不是合法的 UTF-8 文本（可能被截断或本来就是二进制）\n"
        "容错假 值错误 | 这些字节不是合法的 UTF-8 文本（可能被截断或本来就是二进制）\n"
    )
    assert _三引擎(源, tmp_path) == 期望


def test_字节文本_未捕获严格错误_两宿主整段渲染一致(tmp_path):
    p = tmp_path / "严格错.jsh"
    源 = '导入 编码\n打印(编码.字节文本(编码.十六进制解码("FF")))\n'
    p.write_text(源, encoding="utf-8", newline="\n")
    r = _py_cli(p)
    assert r.returncode != 0
    err = r.stderr.decode("utf-8", "replace")
    assert "不是合法的 UTF-8 文本" in err
    assert "0xff" not in err and "codec" not in err
    if RUST.is_file():
        rr = _rs(p)
        assert rr.returncode != 0
        assert rr.stderr.decode("utf-8", "replace") == err


def test_读字节加字节文本_与读文本一致_四类文件边界(tmp_path):
    文件们 = {
        "bom.jsh": b"\xef\xbb\xbf" + "打印(1)\r\n".encode(),
        "crlf.jsh": "令 甲 = 1\r\n打印(甲)\r\n".encode(),
        "cr.jsh": "令 甲 = 2\r打印(甲)\r".encode(),
        "无换行.jsh": "打印(3)".encode(),
        "空.jsh": b"",
        "emoji.jsh": '打印("🌍")'.encode(),
    }
    路们 = []
    期望 = []
    for 名, 数据 in 文件们.items():
        p = tmp_path / 名
        p.write_bytes(数据)
        路们.append(p.as_posix())
        文本 = 数据.decode("utf-8")
        期望.append(f"真 真 {len(文本)}\n")
    源 = (
        "导入 文件\n导入 编码\n"
        f"令 路们 = {json.dumps(路们, ensure_ascii=False)}\n"
        "遍历 路 在 路们：\n"
        "    令 原 = 文件.读字节(路)\n"
        "    令 甲 = 编码.字节文本(原)\n"
        "    令 乙 = 文件.读文本(路)\n"
        "    打印(甲 == 乙, 编码.十六进制编码(编码.文本字节(甲)) =="
        " 编码.十六进制编码(原), 长度(乙))\n"
    )
    assert _三引擎(源, tmp_path) == "".join(期望)


def test_非法UTF8文件_字节层与文件层与容错(tmp_path):
    坏 = tmp_path / "坏.jsh"
    坏.write_bytes(b"\xe4\xb8\xff\xe5\x8d\xb0")
    路 = 坏.as_posix()
    源 = (
        "导入 文件\n导入 编码\n"
        f'令 路 = "{路}"\n'
        "尝试：\n"
        "    文件.读文本(路)\n"
        "捕获 异常 为 e：\n"
        '    打印("读文本", e.类型, "|", e.消息)\n'
        "尝试：\n"
        "    编码.字节文本(文件.读字节(路))\n"
        "捕获 异常 为 e：\n"
        '    打印("字节文本", e.类型, "|", e.消息)\n'
        "令 容 = 编码.字节文本(文件.读字节(路), 容错=真)\n"
        '打印("容错", 编码.十六进制编码(编码.文本字节(容)))\n'
    )
    期望 = (
        f"读文本 文件错误 | 文件「{路}」不是 UTF-8 编码，没法按文本读取\n"
        "字节文本 值错误 | 这些字节不是合法的 UTF-8 文本（可能被截断或本来就是二进制）\n"
        "容错 efbfbdefbfbde58db0\n"
    )
    assert _三引擎(源, tmp_path) == 期望


def test_源码文件_BOM_CRLF_无换行_三执行器与两宿主一致(tmp_path):
    变体 = {
        "bom": b"\xef\xbb\xbf" + '打印("甲")\n'.encode(),
        "crlf": '打印("甲")\r\n'.encode(),
        "cr": '打印("甲")\r'.encode(),
        "无换行": '打印("甲")'.encode(),
    }
    for 名, 数据 in 变体.items():
        p = tmp_path / f"源_{名}.jsh"
        p.write_bytes(数据)
        r = _py_cli(p)
        assert (r.returncode, r.stdout) == (0, "甲\n".encode()), (名, r.stderr)
        if RUST.is_file():
            rr = _rs(p)
            assert (rr.returncode, rr.stdout) == (0, "甲\n".encode()), (名, rr.stderr)
        源 = 数据.decode("utf-8")
        assert _三引擎(源, tmp_path, f"内存_{名}.jsh") == "甲\n"


def test_源码文件_非法UTF8_CLI两宿主报错一致(tmp_path):
    p = tmp_path / "坏源码.jsh"
    p.write_bytes(b"\xe4\xb8\xff\xe5\x8d\xb0\n")
    期望 = f"文件「{p.name}」不是 UTF-8 编码，无法读取\n".encode()
    r = _py_cli(p.name, cwd=tmp_path)
    assert (r.returncode, r.stderr) == (1, 期望)
    if RUST.is_file():
        rr = _rs(p.name, cwd=tmp_path)
        assert (rr.returncode, rr.stderr) == (1, 期望)


# ---------------------------------------------------------------------------
# 五、文档 / 语言卡
# ---------------------------------------------------------------------------

def test_语言卡与规格与文档写清JBC与容错():
    卡 = ai.render_ai_card()
    assert "字节文本(值, 容错=假)" in 卡
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "字节文本(值, 容错=假)" in 规格
    格式文档 = ROOT / "docs" / "字节码格式.md"
    assert 格式文档.is_file(), "缺少 docs/字节码格式.md"
    格式文 = 格式文档.read_text(encoding="utf-8")
    for 键 in ["JBC1", "--二进制"]:
        assert 键 in 格式文, f"字节码格式文档没写 {键}"
    嵌入 = (ROOT / "docs" / "embed.md").read_text(encoding="utf-8")
    assert "字节码格式.md" in 嵌入, "docs/embed.md 没链到字节码格式.md"
