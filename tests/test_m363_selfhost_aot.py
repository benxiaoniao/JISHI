# -*- coding: utf-8 -*-
"""M363 · 自举前端上 AOT（旗舰验收）+ 本机缓存 / 校验 / 回退 / PGO。

判据照 `docs/路径图-0.4.2.md` §28.1 与 D220：
- `tools/自举固定点.py --原生` 生成三份本机 AOT 缓存（编译/词法/语法 `.jaot`），
  生成可重复（同输入同哈希）、记录字节/耗时/sha；`编译.jaot` 绑定固定种子；
- `--前端 自举` 从固定种子同目录 `编译.jaot`（或 `JISHI_SELFHOST_AOT`）装载缓存：
  各已支持模式（字节码 JSON / JBC / `--check` / 运行 / 报错与 `--json-errors`）与
  默认 Rust 前端**逐字节一致**；带缓存与 `JISHI_NO_AOT=1` 结果一致；
- 缓存缺失 / 被改 / 截断 / 坏魔数 / 错架构 / 错系统 / 错版本 / 错绑定 ⇒ 一行中文
  `自举 AOT 缓存不可用：…；已回退虚拟机执行`，退出码与输出不变（慢但可用）；
- PGO：`JISHI_FEEDBACK_OUT` 采 `.jip` → `--原生 --档案` 生成 flags=0x0100 的编译缓存，
  可重复且与基线产物等价运行；
- 文档同步（执行架构 / D220 / 路径图 / CHANGELOG / README / AGENTS / gitignore 忽略缓存）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

SEED = ROOT / "selfhost" / "固定种子" / "编译.jbc"
MANIFEST = ROOT / "selfhost" / "固定种子" / "种子.json"
TOOL = ROOT / "tools" / "自举固定点.py"

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG",
    "JISHI_HOME", "JISHI_JIT_DUMP", "JISHI_JIT_DUMP_ARM", "JISHI_SELFHOST_SEED",
    "JISHI_SELFHOST_AOT",
)


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, extra: dict | None = None, cwd: Path = ROOT, timeout: int = 180):
    r = subprocess.run([str(x) for x in args], cwd=str(cwd), env=_env(extra),
                       capture_output=True, input=b"", timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _生成原生(输出目录: Path, 档案: Path | None = None):
    args = [sys.executable, str(TOOL), "--原生", "--输出目录", str(输出目录)]
    if 档案 is not None:
        args += ["--档案", str(档案)]
    return _跑(args, cwd=ROOT, timeout=300)


def _临时种子(tmp: Path, 带缓存: bytes | None = None) -> Path:
    """临时种子目录（只放 编译.jbc + 种子.json [+ 编译.jaot]）；返回种子文件路径。"""
    d = tmp / "seed"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    shutil.copy2(SEED, d / "编译.jbc")
    shutil.copy2(MANIFEST, d / "种子.json")
    if 带缓存 is not None:
        (d / "编译.jaot").write_bytes(带缓存)
    return d / "编译.jbc"


# ---------------------------------------------------------------------------
# 一、`--原生` 生成三份缓存：可重复、绑定固定种子、记录体积/耗时
# ---------------------------------------------------------------------------

@无宿主
def test_原生缓存生成可重复_三产物齐且绑定种子(tmp_path: Path):
    a = tmp_path / "a1"
    rc, out, err = _生成原生(a)
    assert rc == 0, (out, err)
    文 = out.decode("utf-8", "replace")
    assert "自举前端本机 AOT 缓存已生成" in 文
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    种子sha = m["种子"]["sha256"]
    assert f"固定种子绑定：{种子sha}" in 文
    for 名 in ("编译.jaot", "词法.jaot", "语法.jaot"):
        p = a / 名
        assert p.is_file(), f"缺产物 {名}"
        b = p.read_bytes()
        assert b.startswith(b"JSA1"), (名, b[:4])
        assert 名 in 文 and "字节" in 文 and "ms" in 文 and "sha256" in 文
    # 编译.jaot 必须比空产物（词法/语法头 145 字节）大，且确实绑定了固定种子哈希
    编译 = (a / "编译.jaot").read_bytes()
    assert len(编译) > 145
    # 头：arch=当前（非 0）、os=当前（非 0）、abi=1；引擎版本段有内容
    assert 编译[12] in (1, 2) and 编译[13] in (1, 2, 3)
    assert struct.unpack_from("<H", 编译, 14)[0] == 1

    # 再生成一次：同输入同哈希（逐字节相同）
    b路径 = tmp_path / "a2"
    rc2, out2, err2 = _生成原生(b路径)
    assert rc2 == 0, (out2, err2)
    for 名 in ("编译.jaot", "词法.jaot", "语法.jaot"):
        assert (a / 名).read_bytes() == (b路径 / 名).read_bytes(), f"{名} 两次生成不一致"


# ---------------------------------------------------------------------------
# 二、`--前端 自举` 缓存装载：各模式与 Rust 前端逐字节一致
# ---------------------------------------------------------------------------

@无宿主
def test_前端自举装载AOT_各支持模式与Rust前端逐字节一致(tmp_path: Path):
    a = tmp_path / "aot"
    rc, out, err = _生成原生(a)
    assert rc == 0, (out, err)
    编译 = (a / "编译.jaot").read_bytes()
    种子 = _临时种子(tmp_path, 带缓存=编译)
    # 不设 JISHI_SELFHOST_AOT：走固定种子同目录的默认缓存发现
    env带 = {"JISHI_SELFHOST_SEED": str(种子), "JISHI_JIT": "调试"}
    基准人 = {"JISHI_SELFHOST_SEED": str(种子), "JISHI_NO_AOT": "1"}

    for rel in ("tests/cases/01_算术.jsh", "tests/cases/04_函数.jsh", "examples/13_面向对象.jsh"):
        ref = _跑([EXE, "--dump-bytecode", rel])
        with_aot = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], env带)
        no_aot = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], 基准人)
        assert ref[0] == with_aot[0] == no_aot[0] == 0, (rel, ref[2][-200:], with_aot[2][-200:])
        assert with_aot[1] == ref[1] and no_aot[1] == ref[1], f"{rel} JSON 字节码不一致"
        assert "自举 AOT 已装载" in with_aot[2].decode("utf-8", "replace"), with_aot[2][-300:]

        ref = _跑([EXE, "--dump-bytecode", "--二进制", rel])
        with_aot = _跑([EXE, "--前端", "自举", "--dump-bytecode", "--二进制", rel], env带)
        no_aot = _跑([EXE, "--前端", "自举", "--dump-bytecode", "--二进制", rel], 基准人)
        assert ref[0] == with_aot[0] == no_aot[0] == 0
        assert with_aot[1] == ref[1] == no_aot[1], f"{rel} JBC 不一致"

        ref = _跑([EXE, rel])
        with_aot = _跑([EXE, "--前端", "自举", rel], 基准人)
        assert ref[0] == with_aot[0] == 0, (rel, with_aot[2][-200:])
        assert with_aot[1] == ref[1], f"{rel} 运行输出不一致"

    # `--check` 与报错（普通 + --json-errors）逐字节一致
    r = _跑([EXE, "--前端", "自举", "tests/cases/01_算术.jsh", "--check"], 基准人)
    assert r[0] == 0 and r[1] == b"" and r[2] == b""
    env无调试 = {"JISHI_SELFHOST_SEED": str(种子)}
    for extra in ([], ["--json-errors"]):
        ref = _跑([EXE, *extra, "tests/error_cases/82_循环体作用域.jsh"])
        got = _跑([EXE, "--前端", "自举", *extra, "tests/error_cases/82_循环体作用域.jsh"], env无调试)
        assert ref[0] == got[0] == 1, (extra, got[2][-300:])
        assert got[1] == ref[1] and got[2] == ref[2], (extra, "报错输出不一致")


@无宿主
def test_JISHI_SELFHOST_AOT显式指定与环境关闭(tmp_path: Path):
    a = tmp_path / "aot"
    rc, _, err = _生成原生(a)
    assert rc == 0, err
    种子 = _临时种子(tmp_path)  # 默认目录里没有 编译.jaot
    rel = "tests/cases/01_算术.jsh"
    ref = _跑([EXE, "--dump-bytecode", rel])
    # 显式环境变量指向外部缓存：装载成功（调试日志可见）
    rc1, out1, err1 = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
        "JISHI_SELFHOST_SEED": str(种子),
        "JISHI_SELFHOST_AOT": str(a / "编译.jaot"),
        "JISHI_JIT": "调试",
    })
    assert rc1 == 0 and out1 == ref[1], err1[-300:]
    assert "自举 AOT 已装载" in err1.decode("utf-8", "replace")
    # JISHI_NO_AOT=1：即使缓存可用也不装载，结果不变
    rc2, out2, err2 = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
        "JISHI_SELFHOST_SEED": str(种子),
        "JISHI_SELFHOST_AOT": str(a / "编译.jaot"),
        "JISHI_NO_AOT": "1",
        "JISHI_JIT": "调试",
    })
    assert rc2 == 0 and out2 == ref[1]
    assert "自举 AOT 已装载" not in err2.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 三、缺失 / 损坏 / 过期 / 错绑定：明确警告并回退虚拟机
# ---------------------------------------------------------------------------

@无宿主
def test_缓存缺失与显式缺失回退(tmp_path: Path):
    rel = "tests/cases/01_算术.jsh"
    ref = _跑([EXE, "--dump-bytecode", rel])
    # 默认位置缺失：静默回退（调试日志提示），行为正常
    种子 = _临时种子(tmp_path)
    rc, out, err = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
        "JISHI_SELFHOST_SEED": str(种子),
        "JISHI_JIT": "调试",
    })
    assert rc == 0 and out == ref[1], err[-300:]
    assert "自举 AOT 缓存：无（按虚拟机执行）" in err.decode("utf-8", "replace")
    # 显式 JISHI_SELFHOST_AOT 指向不存在文件：一行警告 + 回退，结果不变
    rc2, out2, err2 = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
        "JISHI_SELFHOST_SEED": str(种子),
        "JISHI_SELFHOST_AOT": str(tmp_path / "没有.jaot"),
    })
    assert rc2 == 0 and out2 == ref[1]
    文2 = err2.decode("utf-8", "replace")
    assert "自举 AOT 缓存不可用：" in 文2 and "已回退虚拟机执行" in 文2, 文2[:300]


@无宿主
def test_缓存损坏与过期明确警告并回退(tmp_path: Path):
    a = tmp_path / "aot"
    rc, _, err = _生成原生(a)
    assert rc == 0, err
    rel = "tests/cases/01_算术.jsh"
    ref = _跑([EXE, "--dump-bytecode", rel])
    good = (a / "编译.jaot").read_bytes()
    词法 = (a / "词法.jaot").read_bytes()
    变体: list[tuple[str, bytes, str]] = []

    bad = bytearray(good)
    bad[200] ^= 0xFF
    变体.append(("篡改字节", bytes(bad), "校验和不匹配"))
    变体.append(("截断", good[:20], "长度不符"))
    bad = bytearray(good)
    bad[:4] = b"XXXX"
    变体.append(("坏魔数", bytes(bad), "魔数不对"))
    bad = bytearray(good)
    bad[12] = 2 if bad[12] != 2 else 1
    变体.append(("错架构", bytes(bad), "架构或平台不匹配"))
    bad = bytearray(good)
    bad[13] = 1 if bad[13] != 1 else 2
    变体.append(("错系统", bytes(bad), "架构或平台不匹配"))
    bad = bytearray(good)
    struct.pack_into("<H", bad, 4, 2)
    变体.append(("错版本", bytes(bad), "版本不支持"))
    变体.append(("错绑定", 词法, "模块表不匹配"))

    for 名, blob, 原因 in 变体:
        种子 = _临时种子(tmp_path / 名, 带缓存=blob)
        rc, out, err = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
            "JISHI_SELFHOST_SEED": str(种子),
        })
        assert rc == 0, (名, rc, err[-300:])
        assert out == ref[1], f"{名}：回退后输出不一致"
        文 = err.decode("utf-8", "replace")
        assert "自举 AOT 缓存不可用：" in 文 and 原因 in 文 and "已回退虚拟机执行" in 文, (名, 文[:400])


# ---------------------------------------------------------------------------
# 四、PGO 档案 → `--原生 --档案` 产物（flags=0x0100，等价可运行）
# ---------------------------------------------------------------------------

@无宿主
def test_PGO档案产物可生成且与基线等价(tmp_path: Path):
    # 用自举前端跑一个小脚本采 .jip（feedback 摘要绑定固定种子字节码）
    种子目录 = _临时种子(tmp_path)
    jip = tmp_path / "编译.jip"
    rc, out, err = _跑([EXE, "--前端", "自举", "--dump-bytecode", "tests/cases/01_算术.jsh"], {
        "JISHI_SELFHOST_SEED": str(种子目录),
        "JISHI_FEEDBACK_OUT": str(jip),
        "JISHI_NO_AOT": "1",
    })
    assert rc == 0 and out and jip.is_file(), (rc, out[:100], err[-300:])
    档 = json.loads(jip.read_text(encoding="utf-8"))
    assert 档["format"] == "jishi-profile"
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert 档["bytecode_sha256"] == m["种子"]["sha256"], "档案未绑定固定种子字节码"
    assert any(x["key"] == "编译.jsh" for x in 档["modules"]), 档["modules"]

    base = tmp_path / "base"
    pgo1 = tmp_path / "pgo1"
    pgo2 = tmp_path / "pgo2"
    assert _生成原生(base)[0] == 0
    rc1, out1, err1 = _生成原生(pgo1, 档案=jip)
    rc2, out2, err2 = _生成原生(pgo2, 档案=jip)
    assert rc1 == 0 and rc2 == 0, (out1, err1, out2, err2)
    b_pgo = (pgo1 / "编译.jaot").read_bytes()
    b_base = (base / "编译.jaot").read_bytes()
    assert b_pgo.startswith(b"JSA1")
    assert b_pgo == (pgo2 / "编译.jaot").read_bytes(), "PGO 产物两次生成不一致"
    assert struct.unpack_from("<H", b_base, 6)[0] == 0, "基线产物不应带 PGO 标志"
    assert struct.unpack_from("<H", b_pgo, 6)[0] & 0x0100, "PGO 产物应带 0x0100 标志"
    assert b_pgo != b_base
    # 词法/语法缓存不受档案影响（仍为基线）
    for 名 in ("词法.jaot", "语法.jaot"):
        assert (pgo1 / 名).read_bytes() == (base / 名).read_bytes()

    # 运行等价：PGO 缓存装载成功，输出与无缓存/Rust 前端逐字节一致
    种子 = _临时种子(tmp_path / "use", 带缓存=b_pgo)
    rel = "tests/cases/01_算术.jsh"
    ref = _跑([EXE, "--dump-bytecode", rel])
    rc, out, err = _跑([EXE, "--前端", "自举", "--dump-bytecode", rel], {
        "JISHI_SELFHOST_SEED": str(种子),
        "JISHI_JIT": "调试",
    })
    assert rc == 0 and out == ref[1], err[-300:]
    assert "自举 AOT 已装载" in err.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 五、固定种子定义未变 + 文档同步
# ---------------------------------------------------------------------------

@无宿主
def test_固定种子仍是定义_忽略本机缓存():
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    seed = SEED.read_bytes()
    assert _sha(seed) == m["种子"]["sha256"]
    r = _跑([EXE, "--dump-bytecode", "--二进制", "selfhost/编译.jsh"])
    assert r[0] == 0 and r[1] == seed, "Rust 前端重编 selfhost/编译.jsh 不再等于固定种子"
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for 词 in ("selfhost/词法.jaot", "selfhost/语法.jaot", "selfhost/固定种子/编译.jaot"):
        assert 词 in gi, f".gitignore 未忽略本机缓存：{词}"


@无宿主
def test_文档同步():
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D220 · M363" in dd
    d220 = dd.split("## D220 · M363", 1)[1]
    for 词 in ("test_m363_selfhost_aot.py", "--原生", "编译.jaot", "JISHI_SELFHOST_AOT",
               "回退", "PGO", "2.5", "差距"):
        assert 词 in d220, f"D220 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M363 ✅ 已交付" in plan or "M363 已交付" in plan
    assert "下一站 **M364**" in plan
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    for 词 in ("M363 已落地", "自举", "编译.jaot", "JISHI_SELFHOST_AOT", "回退"):
        assert 词 in a, f"执行架构缺：{词}"
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M363" in 未发布 and "自举" in 未发布 and "test_m363_selfhost_aot.py" in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D220" in r and "M363" in r
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M363 ✅" in ag or "M363 已交付" in ag
