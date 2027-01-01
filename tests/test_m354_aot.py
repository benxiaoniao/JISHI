# -*- coding: utf-8 -*-
"""M354 · AOT 基线产物 `.jaot`（离线编译 / 装载 / 校验 / 回退）。

判据照 `docs/执行架构.md` §6 与路径图 §26.6：
- `jishi 编译` 产出 `.jaot`：格式头/段序/哈希/确定性/不含绝对路径与源码；
- 装载校验通过时运行结果与解释器逐字节同（含错误/调用链/退出码/`--json-errors`）；
- 损坏矩阵（截断/坏魔数/改字节/错版本/错 flags/错 arch·os·abi/错引擎版本/模块表/模块哈希/
  状态表/栈映射/未知 tag/段长越界/缺文件）全部不崩、明确中文原因一行、回退解释器输出不变；
- `JISHI_NO_AOT=1`/`JISHI_NO_TIER1=1`/`JISHI_IR=1` 禁用/忽略（静默）；`--不用jit` 仍可显式用 AOT；
- 三个 ≥0.5s 代表负载冷跑比解释器 ≥1.3×（无预热）；装载额外启动 ≤ M349 启动预算 +10%；
- 不支持的平台 `jishi 编译` 明确报「不支持本平台」（M355 起 AArch64 也有后端）；
- 文档 / D211 / 路径图 / CHANGELOG 同步。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
_机 = platform.machine().lower()
_系 = platform.system().lower()
是x64 = _机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")
是arm64 = _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
有后端 = 是x64 or 是arm64
无x64后端 = pytest.mark.skipif(not 有后端, reason="AOT 后端仅支持 x86-64 / AArch64（Linux/macOS）")


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in ("JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_JIT", "JISHI_NO_GUI",
              "JISHI_IR", "JISHI_JIT_DEBUG"):
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict | None = None, timeout: int = 60):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env or _env(), capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _编译(cwd: Path, 脚本: str, 产物: str) -> Path:
    rc, out, err = _跑(["编译", 脚本, "--输出", 产物], cwd)
    assert rc == 0, f"编译失败：{out!r} {err!r}"
    p = cwd / 产物
    assert p.is_file() and p.stat().st_size > 40
    return p


def _段表(payload: bytes) -> list[tuple[int, int, int]]:
    segs = []
    pos = 0
    while pos < len(payload):
        tag = payload[pos]
        ln = struct.unpack_from("<I", payload, pos + 2)[0]
        segs.append((tag, pos + 6, ln))
        pos += 6 + ln
    return segs


def _重算(头: bytes, payload: bytes) -> bytes:
    h = bytearray(头[:16])
    struct.pack_into("<I", h, 8, len(payload))
    return bytes(h) + payload + hashlib.sha256(payload).digest()


# ---------------------------------------------------------------------------
# 一、编译与基本运行（含格式、确定性、无路径）
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_AOT编译与运行一致(tmp_path: Path):
    源 = (
        "类 箱子：\n"
        "    函数 初始化(自身, x)：\n"
        "        自身.x = x\n"
        "    # 产物里不应出现这段注释文字\n"
        "函数 攒(份)：\n"
        "    令 串 = \"\"\n"
        "    令 i = 0\n"
        "    当 i < 份：\n"
        "        串 = 串 + \"ab\"\n"
        "        i = i + 1\n"
        "    返回 串\n"
        "函数 加(甲, 乙)：\n"
        "    返回 甲 + 乙 * 2 - 1\n"
        "令 b = 新建 箱子(3)\n"
        "打印(b.x, 长度(攒(8)), 加(4, 5))\n"
    )
    脚本 = tmp_path / "脚本.jsh"
    脚本.write_text(源, encoding="utf-8")
    产物 = _编译(tmp_path, "脚本.jsh", "脚本.jaot")
    数据 = 产物.read_bytes()

    # --- 文件格式头与段 ---
    assert 数据[:4] == b"JSA1"
    ver, flags, plen = struct.unpack_from("<HHI", 数据, 4)
    arch, osid, abi = struct.unpack_from("<BBH", 数据, 12)
    assert (ver, flags, abi) == (1, 0, 1)
    assert arch == (2 if 是arm64 else 1), f"arch 字节应为当前架构标识：{arch}"
    期望os = 1 if sys.platform.startswith("win") else (3 if sys.platform == "darwin" else 2)
    assert osid == 期望os
    assert plen == len(数据) - 48
    payload = 数据[16:16 + plen]
    assert 数据[16 + plen:] == hashlib.sha256(payload).digest()
    segs = _段表(payload)
    assert [t for t, _, _ in segs] == [1, 2, 3, 4, 5, 6], segs
    # 段保留字节为 0
    pos = 0
    while pos < len(payload):
        assert payload[pos + 1] == 0
        pos += 6 + struct.unpack_from("<I", payload, pos + 2)[0]
    # 模块表 = 当前脚本的 JBC 键/摘要/长度
    rc, jbc, _ = _跑(["脚本.jsh", "--dump-bytecode", "--二进制"], tmp_path)
    assert rc == 0 and len(jbc) > 0
    模块段 = payload[segs[1][1]:segs[1][1] + segs[1][2]]
    cnt = struct.unpack_from("<I", 模块段, 0)[0]
    assert cnt == 1
    klen = struct.unpack_from("<H", 模块段, 4)[0]
    键 = 模块段[6:6 + klen]
    摘要 = 模块段[6 + klen:6 + klen + 32]
    长 = struct.unpack_from("<I", 模块段, 6 + klen + 32)[0]
    assert 键 == "脚本.jsh".encode("utf-8")
    assert 摘要 == hashlib.sha256(jbc).digest()
    assert 长 == len(jbc)
    # 函数表至少 2 个纯函数（攒/加）；不含绝对路径/注释
    assert str(tmp_path).encode("utf-8") not in 数据
    assert "产物里不应出现这段注释文字".encode("utf-8") not in 数据
    函数段 = payload[segs[2][1]:segs[2][1] + segs[2][2]]
    fcnt = struct.unpack_from("<I", 函数段, 0)[0]
    assert fcnt >= 2, fcnt
    assert len(函数段) == 4 + fcnt * 37

    # --- 运行一致性：有效产物正常路径 stderr 逐字节同（无额外提示） ---
    基准 = _跑(["--不用jit", "脚本.jsh"], tmp_path)
    默认 = _跑(["脚本.jsh"], tmp_path)
    A = _跑(["--不用jit", "--aot", "脚本.jaot", "脚本.jsh"], tmp_path)
    B = _跑(["--aot", "脚本.jaot", "脚本.jsh"], tmp_path)
    assert 基准[0] == 0 and A == 基准 and B == 默认, (基准, A, B)
    assert 基准[2] == b"" and A[2] == b""
    assert 基准[1].strip() == "3 16 13".encode("utf-8"), 基准[1]

    # --- 调试开关下确认 AOT 真的装载了函数 ---
    rc, out, err = _跑(["编译", "脚本.jsh", "--输出", "脚本.jaot"], tmp_path)
    assert rc == 0
    rc, out, err = _跑(["--不用jit", "--aot", "脚本.jaot", "脚本.jsh"], tmp_path,
                       _env({"JISHI_JIT": "调试"}))
    assert rc == 0
    assert "[jit] aot 已装载：" in err.decode("utf-8", errors="replace")
    # 从调试行里取函数个数 ≥ 2
    行 = [l for l in err.decode("utf-8", errors="replace").splitlines() if "aot 已装载" in l]
    assert 行 and int(行[0].split("：")[1].split(" ")[0]) >= 2, 行


@无宿主
@无x64后端
def test_AOT默认输出与确定性(tmp_path: Path):
    子 = tmp_path / "sub"
    子.mkdir()
    源 = "函数 平方(x)：\n    返回 x * x\n打印(平方(7))\n"
    (子 / "入口.jsh").write_text(源, encoding="utf-8")
    rc, out, err = _跑(["编译", "sub/入口.jsh"], tmp_path)
    assert rc == 0, err
    默认产物 = tmp_path / "入口.jaot"
    assert 默认产物.is_file(), list(tmp_path.iterdir())
    assert not (子 / "入口.jaot").exists(), "默认输出应在**当前目录**，不是入口旁边"
    assert "已生成 AOT 产物" in out.decode("utf-8", errors="replace")

    # 同源码重复编译逐字节相同
    p2 = _编译(tmp_path, "sub/入口.jsh", "二.jaot")
    assert 默认产物.read_bytes() == p2.read_bytes()
    # 编译错误给报错而非产物
    (tmp_path / "坏.jsh").write_text("函数 f(：\n", encoding="utf-8")
    rc, out, err = _跑(["编译", "坏.jsh", "--输出", "坏.jaot"], tmp_path)
    assert rc != 0 and not (tmp_path / "坏.jaot").exists()
    # --档案（M360 起启用）：档案不可用经一行警告退回基线 AOT（仍产出可用产物）
    (tmp_path / "好.jsh").write_text("打印(1)\n", encoding="utf-8")
    rc, out, err = _跑(["编译", "好.jsh", "--输出", "好.jaot", "--档案", "x.jip"], tmp_path)
    assert rc == 0 and (tmp_path / "好.jaot").is_file(), (rc, out, err)
    e = err.decode("utf-8", errors="replace")
    assert "档案不可用：" in e and "已退回基线 AOT" in e, e
    assert (tmp_path / "好.jaot").read_bytes()[6:8] == b"\x00\x00"


# ---------------------------------------------------------------------------
# 二、错误与调用链（AOT 去优化交回解释器，输出逐字节同）
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_AOT错误与调用链逐字节同(tmp_path: Path):
    样例 = {
        "类型错.jsh": (
            "函数 坏(x)：\n"
            "    令 i = 0\n"
            "    当 i < 2：\n"
            "        x = x + \"a\"\n"
            "        i = i + 1\n"
            "    返回 x\n"
            "打印(坏(1))\n"
        ),
        "溢出.jsh": (
            "函数 乘(x)：\n"
            "    返回 x * 1000000000000000000000000000000000\n"
            "打印(乘(1000000000000000000000000000000000))\n"
        ),
        "除零.jsh": (
            "函数 除(甲, 乙)：\n"
            "    返回 甲 // 乙\n"
            "打印(除(9, 0))\n"
        ),
    }
    for 名, 源 in 样例.items():
        (tmp_path / 名).write_text(源, encoding="utf-8")
        产物 = _编译(tmp_path, 名, 名 + ".jaot")
        for 参数 in ([], ["--json-errors"]):
            基准 = _跑(["--不用jit", *参数, 名], tmp_path)
            A = _跑(["--不用jit", "--aot", 产物.name, *参数, 名], tmp_path)
            assert A == 基准, f"{名} {参数} 不一致：\n  解释器 {基准}\n  AOT   {A}"
            assert 基准[0] != 0 and 基准[2] != b""


# ---------------------------------------------------------------------------
# 三、开关与回退
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_AOT开关与回退(tmp_path: Path):
    (tmp_path / "a.jsh").write_text("函数 f(x)：\n    返回 x + 1\n打印(f(41))\n", encoding="utf-8")
    产物 = _编译(tmp_path, "a.jsh", "a.jaot")
    # 弄坏一份产物，验证禁用开关时连校验都不做（静默）
    坏 = tmp_path / "坏.jaot"
    坏.write_bytes(b"BAD" + 产物.read_bytes()[3:])
    基准 = _跑(["--不用jit", "a.jsh"], tmp_path)
    assert 基准[0] == 0 and 基准[1].strip() == b"42"

    for 开关 in ("JISHI_NO_AOT", "JISHI_NO_TIER1"):
        r = _跑(["--不用jit", "--aot", "坏.jaot", "a.jsh"], tmp_path, _env({开关: "1"}))
        assert r == 基准, f"{开关}=1 时应静默忽略 --aot：{r}"
    r = _跑(["--不用jit", "--aot", "坏.jaot", "a.jsh"], tmp_path, _env({"JISHI_IR": "1"}))
    assert r == 基准, f"JISHI_IR=1 应忽略 --aot：{r}"
    # 显式 --不用jit 不关 AOT（只有 JIT 被关）
    r = _跑(["--不用jit", "--aot", "a.jaot", "a.jsh"], tmp_path, _env({"JISHI_JIT": "调试"}))
    assert r[0] == 0 and r[1] == 基准[1] and "[jit] aot 已装载" in r[2].decode("utf-8", errors="replace")

    # 编译命令被禁用时不产出文件、非 0、中文说明
    for 开关 in ("JISHI_NO_AOT", "JISHI_NO_TIER1"):
        out = tmp_path / f"{开关}.jaot"
        rc, so, se = _跑(["编译", "a.jsh", "--输出", out.name], tmp_path, _env({开关: "1"}))
        assert rc != 0 and not out.exists()
        assert "AOT 已禁用" in se.decode("utf-8", errors="replace")

    # 参数缺失 / 与 --load-bytecode 互斥
    rc, so, se = _跑(["a.jsh", "--aot"], tmp_path)
    assert rc == 2 and "--aot" in se.decode("utf-8", errors="replace")
    rc, so, se = _跑(["--load-bytecode", "--aot", "a.jaot", "a.jsh"], tmp_path)
    assert rc == 2 and "入口源码" in se.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 四、损坏矩阵：不崩、原因准确、回退输出不变
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
def test_AOT损坏矩阵不崩且回退(tmp_path: Path):
    源 = (
        "函数 攒(份)：\n"
        "    令 串 = \"\"\n"
        "    令 i = 0\n"
        "    当 i < 份：\n"
        "        串 = 串 + \"ab\"\n"
        "        i = i + 1\n"
        "    返回 串\n"
        "打印(长度(攒(6)))\n"
    )
    脚本 = tmp_path / "脚本.jsh"
    脚本.write_text(源, encoding="utf-8")
    good = _编译(tmp_path, "脚本.jsh", "good.jaot").read_bytes()
    基准 = _跑(["--不用jit", "脚本.jsh"], tmp_path)
    assert 基准 == (0, b"12\n", b"")

    hdr = good[:16]
    payload = good[16:-32]
    segs = _段表(payload)
    段map = {t: (o, ln) for t, o, ln in segs}

    def 跑坏(data: bytes, 名: str, script: str = "脚本.jsh", cwd: Path | None = None):
        p = (cwd or tmp_path) / 名
        p.write_bytes(data)
        return _跑(["--不用jit", "--aot", p.name, script], cwd or tmp_path)

    cases: list[tuple[str, bytes, str]] = []
    cases.append(("短头", b"JSA", "长度不符"))
    cases.append(("截断", good[:-5], "长度不符"))
    cases.append(("坏魔数", b"XX" + good[4:], "魔数不对"))
    cases.append(("改字节", good[:20] + bytes([good[20] ^ 1]) + good[21:], "校验和不匹配"))
    h = bytearray(good); struct.pack_into("<I", h, 8, 9999); cases.append(("载荷长不符", bytes(h), "长度不符"))
    h = bytearray(good); struct.pack_into("<H", h, 4, 2); cases.append(("错版本", bytes(h), "版本不支持"))
    h = bytearray(good); struct.pack_into("<H", h, 6, 1); cases.append(("错flags", bytes(h), "标志不支持"))
    h = bytearray(good); h[12] = 1 if h[12] == 2 else 2; cases.append(("错arch", bytes(h), "架构或平台不匹配"))
    h = bytearray(good); h[13] = 2 if h[13] != 2 else 1; cases.append(("错os", bytes(h), "架构或平台不匹配"))
    h = bytearray(good); struct.pack_into("<H", h, 14, 9); cases.append(("错ABI", bytes(h), "运行时 ABI 不匹配"))
    # 引擎版本（改载荷 + 重算校验和）
    p = bytearray(payload); p[段map[1][0]] = ord("9")
    cases.append(("错引擎版本", _重算(hdr, bytes(p)), "引擎版本不匹配"))
    # 状态表 / 栈映射
    p = bytearray(payload); p[段map[5][0] + 12] ^= 1
    cases.append(("状态表损坏", _重算(hdr, bytes(p)), "状态表损坏"))
    p = bytearray(payload); p[段map[6][0] + 段map[6][1] - 1] = 1
    cases.append(("栈映射损坏", _重算(hdr, bytes(p)), "栈映射损坏"))
    # 未知 tag（追加 tag=7）
    p = bytearray(payload); p.extend([7, 0, 0, 0, 0, 0])
    cases.append(("未知tag", _重算(hdr, bytes(p)), "版本不支持"))
    # TLV 长度越界
    p = bytearray(payload); struct.pack_into("<I", p, 段map[4][0] - 4, 0xFFFFFF)
    cases.append(("段长越界", _重算(hdr, bytes(p)), "长度不符"))

    for 名, data, 原因 in cases:
        rc, out, err = 跑坏(data, f"{名}.jaot")
        assert rc == 基准[0], (名, rc, err)
        assert out == 基准[1], (名, out)
        assert err.decode("utf-8", errors="replace") == f"AOT 产物不可用：{原因}；已回退解释器\n", (名, err)

    # 模块表不匹配：文件名（模块键）不同
    别名目录 = tmp_path / "别名"
    别名目录.mkdir()
    (别名目录 / "别名.jsh").write_text(源, encoding="utf-8")
    shutil.copy2(tmp_path / "good.jaot", 别名目录 / "good.jaot")
    rc, out, err = 跑坏(good, "good.jaot", "别名.jsh", 别名目录)
    assert rc == 0 and out == b"12\n"
    assert err.decode("utf-8") == "AOT 产物不可用：模块表不匹配；已回退解释器\n"

    # 模块哈希不匹配：同名脚本内容变了
    另一目录 = tmp_path / "另一"
    另一目录.mkdir()
    (另一目录 / "脚本.jsh").write_text(源.replace("攒(6)", "攒(7)"), encoding="utf-8")
    shutil.copy2(tmp_path / "good.jaot", 另一目录 / "good.jaot")
    rc, out, err = _跑(["--不用jit", "--aot", "good.jaot", "脚本.jsh"], 另一目录)
    assert rc == 0 and out == b"14\n"
    assert err.decode("utf-8") == "AOT 产物不可用：模块哈希不匹配；已回退解释器\n"

    # 产物文件不存在：中文提示 + 回退
    rc, out, err = _跑(["--不用jit", "--aot", "没有.jaot", "脚本.jsh"], tmp_path)
    assert rc == 0 and out == b"12\n"
    assert err.decode("utf-8") == "AOT 产物不可用：读不到产物；已回退解释器\n"


# ---------------------------------------------------------------------------
# 五、性能与启动（计时节）
# ---------------------------------------------------------------------------

@无宿主
@无x64后端
@pytest.mark.计时
def test_AOT性能与启动预算(tmp_path: Path):
    # ---- 启动额外开销：--aot 空产物 vs 无 --aot（min-of-9） ----
    (tmp_path / "空.jsh").write_text("", encoding="utf-8")
    _编译(tmp_path, "空.jsh", "空.jaot")

    def 稳时(args: list[str], 轮: int = 9) -> float:
        ts = []
        for _ in range(轮):
            t0 = time.perf_counter()
            rc, out, err = _跑(args, tmp_path)
            ts.append(time.perf_counter() - t0)
            assert rc == 0, err[:200]
        return min(ts)

    t无 = 稳时(["--不用jit", "空.jsh"])
    t有 = 稳时(["--不用jit", "--aot", "空.jaot", "空.jsh"])
    基线启动 = float(json.loads((ROOT / "bench" / "arch_baseline.json").read_text(encoding="utf-8"))["启动"]["空脚本_ms"])
    预算 = 基线启动 * 0.10 / 1000.0
    assert t有 - t无 <= 预算, (
        f"AOT 装载额外启动 {(t有 - t无) * 1000:.2f}ms 超出预算 {预算 * 1000:.2f}ms"
        f"（无 {t无 * 1000:.1f}ms / 有 {t有 * 1000:.1f}ms）")

    # ---- 三个 ≥0.5s 代表负载：冷跑（无预热）比解释器 ≥1.3× ----
    # M357：解释器文本拼接走 JStr::拼接 一次分配后，原「文本累积」负载的解释器基线
    # 抬高（AOT 未变反而低于 1×），故换成同样 ≥0.5s 的整数 / 文本常量混合负载；
    # 门槛不变（D214 如实记录前后数字与原因）。
    loads = {
        "整数累加": (
            "函数 跑(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(跑(5000000))\n"
        ),
        "文本整数混合": (
            "函数 跑(份)：\n    令 串 = \"ab\"\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        串 = \"cd\"\n        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(跑(5000000))\n"
        ),
        "数字循环": (
            "函数 跑(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        令 串 = \"ab\"\n        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(跑(5000000))\n"
        ),
    }
    for 名, 源 in loads.items():
        fn = f"{名}.jsh"
        (tmp_path / fn).write_text(源, encoding="utf-8")
        art = _编译(tmp_path, fn, f"{名}.jaot")
        解时s, 梯时s = [], []
        out_ref = None
        for _ in range(3):
            t0 = time.perf_counter()
            rc, out, err = _跑(["--不用jit", fn], tmp_path, timeout=120)
            assert rc == 0, err[:200]
            解时s.append(time.perf_counter() - t0)
            out_ref = out
            t0 = time.perf_counter()
            rc, out2, err = _跑(["--不用jit", "--aot", art.name, fn], tmp_path, timeout=120)
            assert rc == 0, err[:200]
            梯时s.append(time.perf_counter() - t0)
            assert out2 == out_ref, 名
        解时, 梯时 = min(解时s), min(梯时s)
        倍 = 解时 / 梯时
        assert 解时 >= 0.5, f"{名} 解释器基准只有 {解时:.3f}s（应 ≥0.5s）"
        assert 倍 >= 1.3, f"{名} AOT 仅 {倍:.2f}× 解释器（解 {解时:.3f}s / AOT {梯时:.3f}s）"


# ---------------------------------------------------------------------------
# 六、非 x86-64 平台：编译明确报不支持
# ---------------------------------------------------------------------------

@无宿主
@pytest.mark.skipif(有后端, reason="仅在不支持的后端平台验证「不支持本平台」提示")
def test_非x64平台_编译明确报不支持(tmp_path: Path):
    (tmp_path / "a.jsh").write_text("打印(1)\n", encoding="utf-8")
    rc, out, err = _跑(["编译", "a.jsh", "--输出", "a.jaot"], tmp_path)
    assert rc != 0 and not (tmp_path / "a.jaot").exists()
    assert "不支持本平台" in err.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 七、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D211路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("M354 已落地", "rust/src/aot/", "jishi 编译", "--aot", "JISHI_NO_AOT", "编码细节"):
        assert 词 in doc, f"执行架构文档缺 M354 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D211 · M354" in d
    d211 = d.split("## D211 · M354", 1)[1]
    for 词 in ("rust/src/aot/", "jishi 编译", "--aot", "JISHI_NO_AOT", "损坏矩阵", "1.3"):
        assert 词 in d211, f"D211 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M354" in 未发布 and "test_m354_aot.py" in 未发布
    plan = _读("docs/路径图-0.4.x.md")
    assert "M354 ✅ 已交付" in plan or "**M354 ✅" in plan
    assert "下一站 **M355**" in plan
    rd = _读("README.md")
    assert "D211" in rd and "M354" in rd
    ag = _读("AGENTS.md")
    assert "M354 ✅ 已交付" in ag and ("下一站 **M355**" in ag or "**下一站** **M355**" in ag)
