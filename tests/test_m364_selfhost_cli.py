# -*- coding: utf-8 -*-
"""M364 · 自举前端 CLI 面补齐：`--ast` / `--stdin` / `--sandbox` / `--json-result` 等。

判据照 `docs/路径图-0.4.2.md` §28.2 与 D221：
- `--前端 自举 --ast`：与默认 Rust 前端**逐字节一致**（含复杂节点顺序：ClassDef/FuncDef/
  `Raise` 裸抛/`超()` 的 `_super_ok`、语法错误普通与 `--json-errors`）；
- `--前端 自举 --stdin`：run / `--check` / `--dump-bytecode`（JSON 与 JBC）/ `--ast` /
  错误与 `--json-errors` 与 Rust 前端逐字节一致（含 CRLF 输入）；
- `--前端 自举 --sandbox` / `--json-result`：协议 JSON 与 Rust 前端一致（`duration_ms`
  归一后），覆盖成功、运行期错、编译错、沙箱禁导入、超时；退出码一致；
- `--check` / `--dump-bytecode` 既有模式回归逐字节一致；固定种子重冻后 S1==S2==S3
  由 `test_m331_fixedpoint.py` 覆盖，本文件核对清单/种子/缓存绑定新种子；
- 文档同步（D221 / 执行架构 / 路径图 / CHANGELOG / README / AGENTS / 帮助）。
"""

from __future__ import annotations

import hashlib
import json
import os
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
新种子SHA256 = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"  # M368 重冻
新种子字节 = 1535429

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
    e["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, inp: bytes = b"", extra: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(extra),
                       input=inp, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _双跑(args: list, inp: bytes = b"", extra: dict | None = None, timeout: int = 120):
    """Rust 前端 vs `--前端 自举` 同参数同输入各跑一遍。"""
    return (_跑([EXE, *args], inp, extra, timeout),
            _跑([EXE, "--前端", "自举", *args], inp, extra, timeout))


def _规范化协议(out: bytes):
    """协议 JSON 去掉 `duration_ms`（墙上时间不可逐字节比）后解析。"""
    d = json.loads(out.decode("utf-8"))
    assert "duration_ms" in d, d
    del d["duration_ms"]
    return d


# ---------------------------------------------------------------------------
# 一、`--ast`
# ---------------------------------------------------------------------------

@无宿主
def test_ast与Rust前端逐字节一致():
    样例 = [
        "tests/cases/01_算术.jsh",
        "tests/cases/04_函数.jsh",
        "tests/cases/24_类.jsh",          # ClassDef/FuncDef 字段顺序 + 超() 的 _super_ok
        "tests/cases/56_语言小账.jsh",      # 裸 抛出（Raise 无 value 字段）
        "examples/13_面向对象.jsh",
        "tests/error_cases/26_抛出无值.jsh",  # 裸 抛出
    ]
    for rel in 样例:
        a, b = _双跑(["--ast", rel])
        assert a == b, f"{rel}：--ast 输出与 Rust 前端不一致\nR={a}\nS={b}"

    错们 = ["tests/error_cases/04_少了冒号.jsh", "tests/error_cases/82_循环体作用域.jsh"]
    for rel in 错们:
        for extra in ([], ["--json-errors"]):
            a, b = _双跑(["--ast", *extra, rel])
            assert a == b, (rel, extra, a[0], b[0], a[2][-300:], b[2][-300:])

    # 无 AOT 缓存（JISHI_NO_AOT=1）同样一致
    a, b = _双跑(["--ast", "tests/cases/24_类.jsh"], extra={"JISHI_NO_AOT": "1"})
    assert a == b


# ---------------------------------------------------------------------------
# 二、`--stdin`
# ---------------------------------------------------------------------------

@无宿主
def test_stdin各模式与Rust前端逐字节一致():
    好源 = "打印(1 + 2)\n令 x = [1, 2]\n".encode("utf-8")
    错源 = "令 x = \n".encode("utf-8")
    运行错源 = "打印(1 // 0)\n".encode("utf-8")
    模式 = [
        ["--stdin"],
        ["--stdin", "--check"],
        ["--stdin", "--dump-bytecode"],
        ["--stdin", "--dump-bytecode", "--二进制"],
        ["--stdin", "--ast"],
        ["--stdin", "--json-errors"],
    ]
    for args in 模式:
        for 源 in (好源, 错源, 运行错源):
            a, b = _双跑(args, 源)
            assert a == b, f"{args} 源={源!r} 不一致\nR={a[:2]}\nS={b[:2]}\nERR R={a[2][-300:]}\nS={b[2][-300:]}"
    # CRLF 输入：与 Rust 前端同口径
    for args in (["--stdin"], ["--stdin", "--dump-bytecode"], ["--stdin", "--ast"]):
        a, b = _双跑(args, b"\xe6\x89\x93\xe5\x8d\xb0(1+2)\r\n")
        assert a == b, f"CRLF {args} 不一致"
    # 标准输入为空：两者同报（不崩）
    for args in (["--stdin"], ["--stdin", "--ast"]):
        a, b = _双跑(args, b"")
        assert a == b, f"空 stdin {args} 不一致"


# ---------------------------------------------------------------------------
# 三、`--sandbox` / `--json-result`
# ---------------------------------------------------------------------------

@无宿主
def test_sandbox与json_result协议一致(tmp_path: Path):
    源们 = [
        ("成功", '打印("你好")\n令 x = 1 + 2\n'.encode("utf-8")),
        ("运行错", "令 a = [1]\n打印(a[5])\n".encode("utf-8")),
        ("编译错", "令 x = \n".encode("utf-8")),
        ("禁导入", "导入 文件\n".encode("utf-8")),
        ("语法错", "如果 真\n    打印(1)\n".encode("utf-8")),
    ]
    for 名, 源 in 源们:
        for flags in (["--sandbox"], ["--json-result"], ["--sandbox", "--json-result"]):
            a, b = _双跑(["--stdin", *flags], 源)
            assert a[0] == b[0], (名, flags, a[0], b[0])
            assert a[2] == b[2] == b"", (名, flags, "stderr 应为空", a[2], b[2])
            da, db = _规范化协议(a[1]), _规范化协议(b[1])
            assert da == db, f"{名} {flags}：协议 JSON 不一致\nR={da}\nS={db}"
            if 名 in ("成功",):
                assert da["ok"] is True
            else:
                assert da["ok"] is False and "error" in da

    # 文件路径（非 stdin）也支持
    p = tmp_path / "沙箱.jsh"
    p.write_text('打印("文件路")\n', encoding="utf-8", newline="\n")
    a, b = _双跑([str(p), "--sandbox"])
    assert a[0] == b[0] == 0 and a[2] == b[2] == b""
    assert _规范化协议(a[1]) == _规范化协议(b[1])

    # 超时：两边都报「执行超时」协议 JSON（duration_ms 归一），退出码 1
    死循环 = "当 真：\n    令 x = 1\n".encode("utf-8")
    a, b = _双跑(["--stdin", "--sandbox", "--timeout", "0.4"], 死循环, timeout=60)
    assert a[0] == b[0] == 1, (a[0], b[0], a[2], b[2])
    assert a[2] == b[2] == b""
    da, db = _规范化协议(a[1]), _规范化协议(b[1])
    assert da == db, f"超时协议不一致\nR={da}\nS={db}"
    assert da["ok"] is False and "超时" in da["error"]["message"], da


# ---------------------------------------------------------------------------
# 四、既有模式回归 + 新种子/缓存绑定
# ---------------------------------------------------------------------------

@无宿主
def test_既有模式回归逐字节一致():
    for rel in ("tests/cases/01_算术.jsh", "tests/cases/04_函数.jsh", "examples/13_面向对象.jsh"):
        for extra in (["--dump-bytecode"], ["--dump-bytecode", "--二进制"]):
            a, b = _双跑([*extra, rel])
            assert a == b, (rel, extra, a[0], b[0])
        # `--check` 放在文件后面（与 m331 同口径，走 run_file 的只编译不跑）
        a, b = _双跑([rel, "--check"])
        assert a == b and a[0] == 0 and a[1] == b"" and a[2] == b"", (rel, "check", a, b)
        a, b = _双跑([rel])
        assert a == b, (rel, "运行输出不一致")
    for extra in ([], ["--json-errors"]):
        a, b = _双跑([*extra, "tests/error_cases/82_循环体作用域.jsh"])
        assert a == b, (extra, a[0], b[0], a[2][-300:], b[2][-300:])


@无宿主
def test_固定种子重冻与缓存绑定新种子(tmp_path: Path):
    seed = SEED.read_bytes()
    assert len(seed) == 新种子字节
    assert hashlib.sha256(seed).hexdigest() == 新种子SHA256
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert m["种子"]["sha256"] == 新种子SHA256 and m["种子"]["字节"] == 新种子字节
    for rel in ("selfhost/编译.jsh", "selfhost/词法.jsh", "selfhost/语法.jsh"):
        b = (ROOT / rel).read_bytes().replace(b"\r\n", b"\n")
        assert m["自举源"][rel]["sha256"] == hashlib.sha256(b).hexdigest(), rel
    # 当前 Rust 前端重编 selfhost/编译.jsh 仍等于新种子（S1 定义）
    rc, out, err = _跑([EXE, "--dump-bytecode", "--二进制", "selfhost/编译.jsh"])
    assert rc == 0 and out == seed, err[-300:]
    # AOT 缓存能从新种子重新生成并绑定新种子哈希
    outdir = tmp_path / "aot"
    rc, out, err = _跑([sys.executable, str(TOOL), "--原生", "--输出目录", str(outdir)], timeout=300)
    assert rc == 0, (out, err)
    文 = out.decode("utf-8", "replace")
    assert f"固定种子绑定：{新种子SHA256}" in 文
    assert (outdir / "编译.jaot").read_bytes().startswith(b"JSA1")


# ---------------------------------------------------------------------------
# 五、文档同步
# ---------------------------------------------------------------------------

@无宿主
def test_文档与帮助同步():
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D221 · M364" in dd
    d221 = dd.split("## D221 · M364", 1)[1]
    for 词 in ("test_m364_selfhost_cli.py", "--ast", "--stdin", "--sandbox", "--json-result",
               "重冻", "4b86cfba"):
        assert 词 in d221, f"D221 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M364 ✅ 已交付" in plan or "M364 已交付" in plan
    assert "下一站 **M365**" in plan
    assert 新种子SHA256 in plan
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    for 词 in ("M364 已落地", "--ast", "--stdin", "run_sandboxed_precompiled", "parse_有序"):
        assert 词 in a, f"执行架构缺：{词}"
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M364" in 未发布 and "test_m364_selfhost_cli.py" in 未发布 and 新种子SHA256 in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D221" in r and "M364" in r
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M364 ✅" in ag or "M364 已交付" in ag
    # `--help` 写明自举前端支持的模式
    rc, out, err = _跑([EXE, "--help"])
    文 = (out + err).decode("utf-8", "replace")
    assert "--前端" in 文 and "--ast" in 文 and "--stdin" in 文 and "--sandbox" in 文, 文[:600]
    # 代码里不再有「自举暂不支持 --ast/--stdin/--sandbox」的旧拒绝文案
    src = (ROOT / "rust" / "src" / "run.rs").read_text(encoding="utf-8")
    for 旧 in ("暂不支持 --stdin", "暂不支持 --ast", "暂不支持 --sandbox"):
        assert 旧 not in src, f"run.rs 还留着旧拒绝：{旧}"
