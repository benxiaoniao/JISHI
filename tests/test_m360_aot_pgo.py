# -*- coding: utf-8 -*-
"""M360 · AOT 特化 + PGO：档案驱动的离线产物。

判据照 `docs/路径图-0.4.x.md` §27.5 与 `docs/执行架构.md` §6：
- 工作流：跑一遍采集 `.jip`（M352 格式不改）→ `jishi 编译 --档案` 产出带段 7 的
  `.jaot`（header flags = 0x0100）；无档案仍是基线产物（flags = 0、六段不变）；
- 产物与解释器 / JIT 输出逐字节同（含错误 / `--json-errors` / 退出码）；
- 同源码 + 同档案 ⇒ 产物逐字节相同；体积 / 编译耗时登记并有硬上限；
- 损坏 / 版本 / 标志 / 数值表不匹配全部不崩、明确中文原因一行、回退解释器输出不变；
- 单文件应用内嵌 AOT（`单文件 --aot [--档案]`）真跑通过，`--查看` 可见，坏产物回退；
- 无预热冷跑 ≤ JIT 热态 1.2×（3 个代表负载取中位）；数值热路径比 M354 基线 AOT
  明显快（实测倍数写进 D217）；
- 文档 / D217 / 路径图 / 执行架构 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import hashlib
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
无后端 = pytest.mark.skipif(not 有后端, reason="AOT 后端仅支持 x86-64 / AArch64（Linux/macOS）")

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN",
)


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update(extra)
    return e


def _跑(args: list[str], cwd: Path, env: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env or _env(),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写(路径: Path, 源: str) -> Path:
    路径.write_text(源, encoding="utf-8", newline="\n")
    return 路径


def _采集(tmp: Path, 脚本名: str, jip名: str, extra: dict | None = None) -> Path:
    jip = tmp / jip名
    e = {"JISHI_FEEDBACK_OUT": str(jip)}
    if extra:
        e.update(extra)
    rc, out, err = _跑([脚本名], tmp, _env(e))
    assert rc == 0, (out, err)
    assert jip.is_file() and jip.stat().st_size > 100, f"没产出档案：{jip}"
    return jip


def _编译(tmp: Path, 脚本名: str, 产物名: str, 档案: str | None = None):
    args = ["编译", 脚本名, "--输出", 产物名]
    if 档案 is not None:
        args += ["--档案", 档案]
    return _跑(args, tmp)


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


整数源 = (
    "函数 算(份)：\n"
    "    令 和 = 0\n"
    "    令 i = 0\n"
    "    当 i < 份：\n"
    "        和 = 和 + i\n"
    "        i = i + 1\n"
    "    返回 和\n"
    "打印(算(3000))\n"
)


# ---------------------------------------------------------------------------
# 一、PGO 工作流、格式、可复现、硬上限
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_PGO编译格式与可复现(tmp_path: Path):
    _写(tmp_path / "算.jsh", 整数源)
    jip = _采集(tmp_path, "算.jsh", "算.jip")

    # 无档案：仍是基线产物（flags=0、六段）
    rc, out, err = _编译(tmp_path, "算.jsh", "基.jaot")
    assert rc == 0, err
    基 = (tmp_path / "基.jaot").read_bytes()
    assert struct.unpack_from("<HH", 基, 4) == (1, 0)
    基payload = 基[16:-32]
    assert [t for t, _, _ in _段表(基payload)] == [1, 2, 3, 4, 5, 6]

    # 带档案：flags=0x0100、七段（段 7 数值表）
    rc, out, err = _编译(tmp_path, "算.jsh", "优.jaot", "算.jip")
    assert rc == 0, (out, err)
    优 = (tmp_path / "优.jaot").read_bytes()
    ver, flags, plen = struct.unpack_from("<HHI", 优, 4)
    assert (ver, flags) == (1, 0x0100), (ver, hex(flags))
    assert plen == len(优) - 48
    payload = 优[16:16 + plen]
    assert 优[16 + plen:] == hashlib.sha256(payload).digest()
    segs = _段表(payload)
    assert [t for t, _, _ in segs] == [1, 2, 3, 4, 5, 6, 7], segs
    段7 = payload[segs[6][1]:segs[6][1] + segs[6][2]]
    数量 = struct.unpack_from("<I", 段7, 0)[0]
    assert 数量 >= 1, f"档案里明明有纯数值函数 算，段 7 却是空的：{数量}"
    # 模块键/摘要绑定仍按 JBC（与基线同）
    rcj, jbc, _ = _跑(["算.jsh", "--dump-bytecode", "--二进制"], tmp_path)
    assert rcj == 0 and jbc.startswith(b"JBC")
    模块段 = payload[segs[1][1]:segs[1][1] + segs[1][2]]
    klen = struct.unpack_from("<H", 模块段, 4)[0]
    assert 模块段[6:6 + klen] == "算.jsh".encode("utf-8")
    assert 模块段[6 + klen:6 + klen + 32] == hashlib.sha256(jbc).digest()

    # 同源码 + 同档案两次编译逐字节相同
    rc, _, err = _编译(tmp_path, "算.jsh", "优2.jaot", "算.jip")
    assert rc == 0, err
    assert (tmp_path / "优2.jaot").read_bytes() == 优
    # 产物里没有绝对路径 / 源码注释 / 档案路径
    assert str(tmp_path).encode("utf-8") not in 优
    assert b"JISHI" not in 优[:4]  # 魔数是 JSA1

    # 体积 / 编译耗时硬上限（站内真负载口径；见 D217）
    上限_产物字节 = 32 * 1024
    assert len(优) <= 上限_产物字节, f"PGO 产物 {len(优)} 字节超过硬上限 {上限_产物字节}"
    assert len(优) <= len(基) + 16 * 1024, (len(优), len(基))
    t0 = time.perf_counter()
    rc, _, err = _编译(tmp_path, "算.jsh", "优3.jaot", "算.jip")
    dt = time.perf_counter() - t0
    assert rc == 0 and dt <= 5.0, f"PGO 编译 {dt:.2f}s 超过硬上限 5.0s：(out={err[:200]})"

    # 调试口径确认数值特化真的装了
    rc, out, err = _跑(["--不用jit", "--aot", "优.jaot", "算.jsh"], tmp_path,
                       _env({"JISHI_JIT": "调试"}))
    log = err.decode("utf-8", "replace")
    assert rc == 0 and "[jit] aot 已装载" in log and "[jit] aot 数值特化：" in log, log[:400]


@无宿主
@无后端
def test_档案不可用警告并退回基线产物(tmp_path: Path):
    _写(tmp_path / "甲.jsh", 整数源)
    _采集(tmp_path, "甲.jsh", "甲.jip")
    _写(tmp_path / "乙.jsh", 整数源.replace("算(3000)", "算(3001)"))
    _采集(tmp_path, "乙.jsh", "乙.jip")
    import json as _json
    d = _json.loads((tmp_path / "甲.jip").read_text(encoding="utf-8"))
    d["version"] = 99
    _写(tmp_path / "旧.jip", _json.dumps(d, ensure_ascii=False))
    _写(tmp_path / "烂.jip", "{不是 json")

    # 档案不可用（缺失 / 烂 JSON / 摘要不匹配 / 旧版本）：一行警告 + 退回基线产物
    for 标签, 档案 in (("缺", "没有.jip"), ("烂", "烂.jip"),
                      ("不匹配", "乙.jip"), ("旧版本", "旧.jip")):
        产物 = f"基_{标签}.jaot"
        rc, out, err = _编译(tmp_path, "甲.jsh", 产物, 档案)
        assert rc == 0, (标签, out, err)
        e = err.decode("utf-8", "replace")
        assert "档案不可用：" in e and "已退回基线 AOT" in e, (标签, e)
        data = (tmp_path / 产物).read_bytes()
        # 退回的是基线产物：flags=0、六段、不含段 7
        assert struct.unpack_from("<HH", data, 4) == (1, 0), 标签
        payload = data[16:-32]
        assert [t for t, _, _ in _段表(payload)] == [1, 2, 3, 4, 5, 6], 标签
        # 基线产物仍可用、输出与解释器一致
        r = _跑(["--不用jit", "--aot", 产物, "甲.jsh"], tmp_path)
        解 = _跑(["--不用jit", "甲.jsh"], tmp_path)
        assert r == 解 and r[0] == 0, (标签, r, 解)


# ---------------------------------------------------------------------------
# 二、正确性：PGO AOT vs 解释器 / JIT 逐字节同（含错误与守卫回退）
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_PGO产物与解释器输出逐字节同(tmp_path: Path):
    样例 = {
        "整数循环.jsh": (
            "函数 算(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(算(5000))\n"
        ),
        "浮点循环.jsh": (
            "函数 积(份)：\n    令 和 = 0.0\n    令 i = 0.0\n    当 i < 份：\n"
            "        和 = 和 + i * 0.25\n        i = i + 1.0\n    返回 和\n"
            "打印(积(2000.0))\n"
        ),
        "多参分支.jsh": (
            "函数 选(甲, 乙)：\n    如果 甲 < 乙：\n        返回 乙 * 2 + 甲\n"
            "    否则：\n        返回 甲 * 2 - 乙\n"
            "打印(选(3, 7), 选(9, 2), 选(4, 4))\n"
        ),
        "布尔谓词.jsh": (
            "函数 是偶(n)：\n    如果 n % 2 == 0：\n        返回 真\n    返回 假\n"
            "打印(是偶(8), 是偶(7))\n"
        ),
        "除法模.jsh": (
            "函数 算(甲, 乙)：\n    令 商 = 甲 // 乙\n    令 余 = 甲 % 7\n"
            "    返回 商 * 100 + 余\n打印(算(100, 3))\n"
        ),
    }
    for 名, 源 in 样例.items():
        _写(tmp_path / 名, 源)
        jip = _采集(tmp_path, 名, 名 + ".jip")
        rc, out, err = _编译(tmp_path, 名, 名 + ".jaot", str(jip))
        assert rc == 0, (名, out, err)
        产物 = 名 + ".jaot"

        解 = _跑(["--不用jit", 名], tmp_path)
        优 = _跑(["--不用jit", "--aot", 产物, 名], tmp_path)
        assert 解[0] == 0, (名, 解)
        assert 优 == 解, f"{名} PGO AOT 与解释器不一致：\n解={解}\n优={优}"
        默认 = _跑([名], tmp_path)
        assert 默认 == 解, f"{名} 默认 JIT 与解释器不一致：\n{默认}\n{解}"
        # 调试下确认确实有数值特化（数值样例）
        rc2, _, err2 = _跑(["--不用jit", "--aot", 产物, 名], tmp_path,
                           _env({"JISHI_JIT": "调试"}))
        assert rc2 == 0
        assert "[jit] aot 数值特化：" in err2.decode("utf-8", "replace"), (
            名, err2[:400])


@无宿主
@无后端
def test_PGO守卫回退与错误调用链逐字节同(tmp_path: Path):
    # 同一个脚本：先用小参数/非零除数采集档案并编译 PGO；再用会触发守卫的
    # 环境变量值运行（入参过大 / 乘法溢出 / 除零），走「守卫失败 → 基线 AOT /
    # 解释器」重跑，结果 / 报错 / 行号 / --json-errors 必须与纯解释器逐字节同。
    样例 = {
        "溢出.jsh": (
            '导入 系统\n函数 乘(n)：\n    返回 n * 5000000000\n'
            '打印(乘(整数(系统.环境变量("M360_N"))))\n',
            {"M360_N": "2"},
            {"M360_N": "5000000000"},
        ),
        "除零.jsh": (
            '导入 系统\n函数 除(甲, 乙)：\n    返回 甲 // 乙\n'
            '打印(除(9, 整数(系统.环境变量("M360_DIV"))))\n',
            {"M360_DIV": "3"},
            {"M360_DIV": "0"},
        ),
        "大数.jsh": (
            '导入 系统\n函数 加一(n)：\n    返回 n + 1\n'
            '打印(加一(整数(系统.环境变量("M360_N"))))\n',
            {"M360_N": "5"},
            {"M360_N": "1000000000000000000000000000000000"},
        ),
    }
    for 名, (源, 采集参, 跑参) in 样例.items():
        _写(tmp_path / 名, 源)
        jip = _采集(tmp_path, 名, 名 + ".jip", 采集参)
        rc, out, err = _编译(tmp_path, 名, 名 + ".jaot", str(jip))
        assert rc == 0, (名, out, err)
        产物 = 名 + ".jaot"
        for 参数 in ([], ["--json-errors"]):
            解 = _跑(["--不用jit", *参数, 名], tmp_path, _env(跑参))
            if 名 == "除零.jsh":
                assert 解[0] != 0 and 解[2] != b"", (名, 参数, 解)
            优 = _跑(["--不用jit", "--aot", 产物, *参数, 名], tmp_path, _env(跑参))
            assert 优 == 解, f"{名} {参数} 守卫回退后不一致：\n解={解}\n优={优}"


# ---------------------------------------------------------------------------
# 三、损坏矩阵：PGO 产物坏掉不崩、原因中文一行、回退输出不变
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_PGO损坏矩阵不崩且回退(tmp_path: Path):
    _写(tmp_path / "算.jsh", 整数源)
    jip = _采集(tmp_path, "算.jsh", "算.jip")
    rc, _, err = _编译(tmp_path, "算.jsh", "好.jaot", str(jip))
    assert rc == 0, err
    good = (tmp_path / "好.jaot").read_bytes()
    hdr = good[:16]
    payload = good[16:-32]
    segs = _段表(payload)
    段map = {t: (o, ln) for t, o, ln in segs}
    assert 7 in 段map
    基准 = _跑(["--不用jit", "算.jsh"], tmp_path)
    assert 基准 == (0, b"4498500\n", b"")

    def 跑坏(data: bytes, 名: str, script: str = "算.jsh"):
        p = tmp_path / 名
        p.write_bytes(data)
        r = _跑(["--不用jit", "--aot", 名, script], tmp_path)
        return r

    cases: list[tuple[str, bytes, str]] = []
    cases.append(("截断", good[:-6], "长度不符"))
    cases.append(("改字节", good[:20] + bytes([good[20] ^ 1]) + good[21:], "校验和不匹配"))
    h = bytearray(good)
    struct.pack_into("<H", h, 6, 1)
    cases.append(("错flags", bytes(h), "标志不支持"))
    # 多一段 tag=8
    p = bytearray(payload)
    p.extend([8, 0, 0, 0, 0, 0])
    cases.append(("未知tag", _重算(hdr, bytes(p)), "版本不支持"))
    # 去掉段 7（flags 仍是 PGO）
    p = bytearray(payload[:段map[7][0] - 6])
    cases.append(("缺数值段", _重算(hdr, bytes(p)), "数值表损坏"))
    # 段 7 里各项破坏：形状码 / 守卫种类 / code_idx / entry_off / guard_base
    s7 = 段map[7][0]
    # count(4) + code_idx(4) + entry_off(8) + code_len(4) + n_vals(4) + n_locals(4)
    # + param_count(4) + guard_base(4) = 36 → shapes 从 36 起
    assert struct.unpack_from("<I", payload, s7 + 28)[0] == 1  # param_count = 1
    p = bytearray(payload)
    p[s7 + 36] = 9
    cases.append(("形状码非法", _重算(hdr, bytes(p)), "数值表损坏"))
    p = bytearray(payload)
    struct.pack_into("<I", p, s7 + 4, 999)
    cases.append(("code_idx越界", _重算(hdr, bytes(p)), "数值表损坏"))
    p = bytearray(payload)
    struct.pack_into("<Q", p, s7 + 8, 0xFFFFFF)
    cases.append(("entry_off越界", _重算(hdr, bytes(p)), "数值表损坏"))
    p = bytearray(payload)
    struct.pack_into("<I", p, s7 + 32, 7)
    cases.append(("guard_base错", _重算(hdr, bytes(p)), "数值表损坏"))
    # 守卫种类字节（shape 1 字节后：guard_count u32 的 4 字节，再 state u32 + kind）
    守卫种类at = s7 + 36 + 1 + 4 + 4
    p = bytearray(payload)
    p[守卫种类at] = 99
    cases.append(("守卫种类非法", _重算(hdr, bytes(p)), "数值表损坏"))
    # 守卫数量改大
    p = bytearray(payload)
    struct.pack_into("<I", p, s7 + 37, 99)
    cases.append(("守卫数量不符", _重算(hdr, bytes(p)), "数值表损坏"))
    # 段 7 尾多加一字节
    p = bytearray(payload)
    p.extend([0])
    # 这会破坏 TLV：段 7 长度之外多 1 字节 → 解析段「长度不符」或版本不支持；不做精确断言
    r = 跑坏(_重算(hdr, bytes(p)), "尾加字节.jaot")
    assert r[0] == 基准[0] and r[1] == 基准[1] and r[2].startswith(b"AOT ")

    for 名, data, 原因 in cases:
        rc, out, err = 跑坏(data, f"{名}.jaot")
        assert rc == 基准[0], (名, rc, err)
        assert out == 基准[1], (名, out)
        assert err.decode("utf-8", "replace") == f"AOT 产物不可用：{原因}；已回退解释器\n", (名, err)


# ---------------------------------------------------------------------------
# 四、单文件应用内嵌 AOT（含 PGO）真跑通过
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_单文件内嵌AOT真跑与查看解包(tmp_path: Path):
    源 = (
        "函数 算(份)：\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < 份：\n"
        "        和 = 和 + i\n"
        "        i = i + 1\n"
        "    返回 和\n"
        '打印("和=", 算(4000))\n'
    )
    _写(tmp_path / "应用.jsh", 源)
    jip = _采集(tmp_path, "应用.jsh", "应用.jip")
    扩展 = ".exe" if os.name == "nt" else ""
    出 = tmp_path / f"应用{扩展}"

    # 打包（内嵌 PGO AOT）
    r = _跑(["单文件", "应用.jsh", "-o", str(出), "--aot", "--档案", str(jip)], tmp_path)
    assert r[0] == 0, (r[1], r[2])
    # 直接跑 exe
    rr = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True, timeout=120)
    assert rr.returncode == 0, rr.stderr[:400]
    assert rr.stdout.strip() == "和= 7998000".encode("utf-8"), rr.stdout
    # --查看 能看到 AOT 产物字节数
    rv = subprocess.run([str(出), "--查看"], cwd=str(tmp_path), capture_output=True,
                        timeout=60)
    assert rv.returncode == 0
    文 = rv.stdout.decode("utf-8", "replace")
    assert "AOT 产物：" in 文 and "无" not in 文.split("AOT 产物：")[1].splitlines()[0], 文
    # --解包 仍拿回源码
    ru = subprocess.run([str(出), "--解包"], cwd=str(tmp_path), capture_output=True,
                        timeout=60)
    assert ru.returncode == 0 and "函数 算(份)：" in ru.stdout.decode("utf-8", "replace")

    # 无 --aot 的旧单文件（V1 载荷）仍可跑、--查看 显示无 AOT
    出2 = tmp_path / f"旧{扩展}"
    r = _跑(["单文件", "应用.jsh", "-o", str(出2)], tmp_path)
    assert r[0] == 0, (r[1], r[2])
    rr2 = subprocess.run([str(出2)], cwd=str(tmp_path), capture_output=True, timeout=120)
    assert rr2.returncode == 0 and rr2.stdout == rr.stdout
    rv2 = subprocess.run([str(出2), "--查看"], cwd=str(tmp_path), capture_output=True,
                         timeout=60)
    assert "AOT 产物：无" in rv2.stdout.decode("utf-8", "replace")

    # 内嵌 AOT 被改坏一个字节：明确一行提示 + 回退，程序输出仍同
    # （先 copy2 保留可执行位，再原地覆写字节 —— Unix 上新建文件默认 0644 跑不了）
    坏出 = tmp_path / f"坏{扩展}"
    shutil.copy2(出, 坏出)
    数据 = bytearray(坏出.read_bytes())
    idx = 数据.rfind(b"JSA1")
    assert idx > 0, "exe 载荷里找不到 AOT 魔数"
    数据[idx + 20] ^= 0x01
    坏出.write_bytes(bytes(数据))
    rb = subprocess.run([str(坏出)], cwd=str(tmp_path), capture_output=True, timeout=120)
    assert rb.returncode == 0 and rb.stdout == rr.stdout, rb.stderr[:400]
    assert "AOT 产物不可用：" in rb.stderr.decode("utf-8", "replace"), rb.stderr[:400]


@无宿主
@无后端
def test_单文件档案缺失警告并退回基线AOT(tmp_path: Path):
    _写(tmp_path / "a.jsh", 整数源)
    出 = tmp_path / ("a" + (".exe" if os.name == "nt" else ""))
    r = _跑(["单文件", "a.jsh", "-o", str(出), "--档案", "没有.jip"], tmp_path)
    assert r[0] == 0, (r[1], r[2])
    e = r[2].decode("utf-8", "replace")
    assert "档案不可用：" in e and "已退回基线 AOT" in e, e
    rr = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True, timeout=120)
    assert rr.returncode == 0 and rr.stdout.strip() == b"4498500", rr.stdout
    rv = subprocess.run([str(出), "--查看"], cwd=str(tmp_path), capture_output=True, timeout=60)
    assert "AOT 产物：" in rv.stdout.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 五、文档同步
# ---------------------------------------------------------------------------

def test_文档与D217路径图同步():
    def 读(p: str) -> str:
        return (ROOT / p).read_text(encoding="utf-8")

    d = 读("docs/设计决策.md")
    assert "## D217 · M360" in d, "设计决策缺 D217"
    d217 = d.split("## D217 · M360", 1)[1]
    for 词 in ("旧", "PGO", "段 7", "0x0100", "test_m360_aot_pgo.py", "1.2", "单文件", "32 KiB"):
        assert 词 in d217, f"D217 缺：{词}"
    plan = 读("docs/路径图-0.4.x.md")
    assert "M360 已交付" in plan or "M360 ✅" in plan, "路径图未标记 M360 交付"
    assert "下一站 **M361**" in plan
    a = 读("docs/执行架构.md")
    assert "M360 已落地" in a and "段 7" in a and "PGO" in a
    c = 读("CHANGELOG.md")
    未发布 = c.split("## [未发布]", 1)[1].split("\n## [", 1)[0]
    assert "M360" in 未发布 and "test_m360_aot_pgo.py" in 未发布
    r = 读("README.md")
    assert "D217" in r and "M360" in r
    g = 读("AGENTS.md")
    assert "M360 ✅ 已交付" in g or "M360 ✅" in g


# ---------------------------------------------------------------------------
# 六、性能：冷跑 ≤ JIT 热态 1.2×（3 负载中位）+ 比基线 AOT 明显快 + 体积/耗时上限
# ---------------------------------------------------------------------------

@无宿主
@无后端
@pytest.mark.计时
def test_性能_AOT_PGO冷跑与加速(tmp_path: Path):
    loads = {
        "整数累加": (
            "函数 跑(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(跑(5000000))\n"
        ),
        "浮点积分": (
            "函数 跑(份)：\n    令 和 = 0.0\n    令 i = 0.0\n    当 i < 份：\n"
            "        和 = 和 + i * 0.5\n        i = i + 1.0\n    返回 和\n"
            "打印(跑(2000000.0))\n"
        ),
        "文本整数混合": (
            "函数 跑(份)：\n    令 串 = \"ab\"\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
            "        串 = \"cd\"\n        和 = 和 + i\n        i = i + 1\n    返回 和\n"
            "打印(跑(5000000))\n"
        ),
    }
    上限_产物字节 = 64 * 1024
    上限_编译秒 = 5.0
    上限_冷跑比 = 1.2
    比值们 = []
    记录 = []
    for 名, 源 in loads.items():
        脚本 = f"{名}.jsh"
        _写(tmp_path / 脚本, 源)
        jip = _采集(tmp_path, 脚本, f"{名}.jip")
        rc, _, err = _编译(tmp_path, 脚本, f"{名}_基.jaot")
        assert rc == 0, err
        t0 = time.perf_counter()
        rc, _, err = _编译(tmp_path, 脚本, f"{名}_优.jaot", str(jip))
        编时 = time.perf_counter() - t0
        assert rc == 0, err
        assert 编时 <= 上限_编译秒, f"{名} PGO 编译 {编时:.2f}s 超过硬上限 {上限_编译秒}s"
        基大小 = (tmp_path / f"{名}_基.jaot").stat().st_size
        优大小 = (tmp_path / f"{名}_优.jaot").stat().st_size
        assert 优大小 <= 上限_产物字节, f"{名} PGO 产物 {优大小} 字节超过硬上限 {上限_产物字节}"
        assert 优大小 <= 基大小 + 16 * 1024, (名, 优大小, 基大小)

        # 输出与解释器逐字节同
        解 = _跑(["--不用jit", 脚本], tmp_path)
        assert 解[0] == 0
        for _ in range(2):
            优 = _跑(["--不用jit", "--aot", f"{名}_优.jaot", 脚本], tmp_path, timeout=180)
            assert 优 == 解, f"{名} PGO AOT 与解释器不一致"

        def 计时(args: list[str], 轮: int = 3) -> float:
            ts = []
            for _ in range(轮):
                t0 = time.perf_counter()
                rc, _, err = _跑(args, tmp_path, timeout=180)
                ts.append(time.perf_counter() - t0)
                assert rc == 0, err[:200]
            return min(ts)

        优时 = 计时(["--不用jit", "--aot", f"{名}_优.jaot", 脚本])
        基时 = 计时(["--不用jit", "--aot", f"{名}_基.jaot", 脚本])
        jit时 = 计时([脚本])
        比 = 优时 / jit时
        比值们.append(比)
        加速 = 基时 / 优时
        记录.append(f"{名}: 优={优时*1000:.1f}ms 基={基时*1000:.1f}ms JIT热={jit时*1000:.1f}ms "
                  f"冷/JIT={比:.2f} 基/优={加速:.2f} 体积={优大小}B 编译={编时*1000:.0f}ms")
        if 名 in ("整数累加", "浮点积分"):
            assert 加速 >= 2.0, f"{名} 比 M354 基线 AOT 只快 {加速:.2f}×（应 ≥2.0×）"
        else:
            assert 加速 >= 0.85, f"{名} 比基线 AOT 退步：{加速:.2f}×"
    for l in 记录:
        print(l)
    比值们.sort()
    中位 = 比值们[len(比值们) // 2]
    print(f"3 个代表负载冷跑/JIT热态比值 {['%.2f' % x for x in 比值们]}，中位 {中位:.2f}")
    assert 中位 <= 上限_冷跑比, f"中位冷跑/JIT热态 {中位:.2f} > {上限_冷跑比}：{记录}"
