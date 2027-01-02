# -*- coding: utf-8 -*-
"""M331 · 自编译固定点 S1 == S2 == S3 + `--前端 自举`。

## 这一站做了什么（D187）

- **固定种子**（`selfhost/固定种子/`）：M330 收工时由 Rust 前端 + 宿主把
  `selfhost/编译.jsh` 编成的 JBC v1（`编译.jbc`，sha256 记死在判据里）+ 清单
  `种子.json`（自举源码 / `frontend/src` 摘要 / 生成宿主摘要）。固定后不随之后
  的提交漂移；源码或 Rust 前端变了、种子被改过或缺失时**明确报错**。
- **固定点链**（`tools/自举固定点.py`）：S1 = 固定种子（Rust 前端产出）；
  S2 = Rust VM 运行 S1 编译 `selfhost/编译.jsh`；S3 = Rust VM 运行 S2 编译同一
  源码；断言三者逐字节相同；`--全语料` 再用种子编译器跑 219 语料对基线。
  `--差异` 把第一处不同定位到「代码 #i / 第 j 条指令 / 字段」。
- **`--前端 rust|自举`**：默认仍 `rust`；`自举` 从开发树 `selfhost/固定种子/`
  读前端字节码来编译/诊断（发行包默认不内置；缺种子明确报错不回落）。
  Rust 宿主与 Python CLI 都可入口（Python 侧整条转交 Rust 宿主执行）。

## 判据

1. 固定种子 sha256 = `f9f8ab81...`（M372 重冻；旧 `476c1fcf...`/`b1eb4a87...`/`32df539a...`/`4b86cfba...`/`18442aca...`）且与清单、自举源、Rust 前端快照一致；
2. S1 == S2 == S3（sha256 写进 CHANGELOG/路径图）；
3. 种子编译器（S1/S2）对 219 conformance 语料输出 == 冻结基线；
4. `--前端 自举` 的字节码/诊断/运行与默认 Rust 前端逐字节一致；默认仍 rust；
5. 固定种子缺失/被改/过期（源码或 Rust 前端变化）明确报错；差异可定位到指令级。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path                            # noqa: E402
import conformance as C                                       # noqa: E402
from oracle.jishi import jbc as JBC                          # noqa: E402
import 自举固定点 as FP                                       # noqa: E402

RUST = rust_exe_path()
种子目录 = ROOT / "selfhost" / "固定种子"
种子文件 = 种子目录 / "编译.jbc"
清单文件 = 种子目录 / "种子.json"
工具 = ROOT / "tools" / "自举固定点.py"
#: M330 收工时 Rust 前端 + 宿主编出的自举前端 JBC（固定点哈希；记进 CHANGELOG / 路径图）
固定种子SHA256 = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"  # M368 重冻（带载荷枚举）
固定种子字节 = 1535429

need_rust = pytest.mark.skipif(
    not RUST.is_file(), reason="M331 固定点链要 rust/target/release/jishi-rs")


def _环境(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["JISHI_NO_GUI"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    if extra:
        env.update(extra)
    return env


def _跑(参: list, cwd: Path = ROOT, env_extra: dict | None = None, timeout: int = 900):
    r = subprocess.run(
        [str(x) for x in 参], cwd=str(cwd), env=_环境(env_extra),
        capture_output=True, input=b"", timeout=timeout)
    return {
        "rc": r.returncode,
        "out": r.stdout.decode("utf-8", "replace"),
        "err": r.stderr.decode("utf-8", "replace"),
        "raw": r.stdout,
    }


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _对比基线(got_dir: Path, rel: str):
    cid = C.corpus_id(rel)
    got = json.loads((got_dir / f"{cid}.json").read_text(encoding="utf-8"))
    base = json.loads((C.BASELINE_DIR / f"{cid}.json").read_text(encoding="utf-8"))
    for st in ("bytecode", "diagnostics"):
        d = C.first_diff(base.get(st), got.get(st), st)
        if d:
            路径, 期望, 实得 = d
            return f"{rel} 在 `{路径}` 与基线不一致：基线 {期望!r} / 自举 {实得!r}"
    return None


# ---------------------------------------------------------------------------
# ① 固定种子 + 清单（sha256 记死；缺失/过期有明确报错）
# ---------------------------------------------------------------------------

def test_固定种子清单与源码快照一致():
    assert 种子文件.is_file(), "缺少 selfhost/固定种子/编译.jbc"
    assert 清单文件.is_file(), "缺少 selfhost/固定种子/种子.json"
    seed = 种子文件.read_bytes()
    assert len(seed) == 固定种子字节, len(seed)
    assert _sha(seed) == 固定种子SHA256, _sha(seed)
    assert seed[:4] == b"JBC1"
    JBC.loads_jbc(seed)          # 能解成模块（固定种子是合法 JBC v1）

    m = json.loads(清单文件.read_text(encoding="utf-8"))
    assert m["格式"] == "jishi-selfhost-seed"
    assert m["版本"] == 1
    assert m["种子"]["文件"] == "编译.jbc"
    assert m["种子"]["sha256"] == 固定种子SHA256
    assert m["种子"]["字节"] == 固定种子字节

    for rel in ("selfhost/编译.jsh", "selfhost/词法.jsh", "selfhost/语法.jsh"):
        b = (ROOT / rel).read_bytes().replace(b"\r\n", b"\n")
        assert m["自举源"][rel]["sha256"] == _sha(b), rel
        assert m["自举源"][rel]["字节"] == len(b), rel

    assert FP._前端聚合(FP._前端文件表(ROOT)) == m["Rust前端"]["聚合sha256"]
    assert isinstance(m["生成宿主"].get("sha256"), str) and m["生成宿主"]["sha256"]
    # 「三哈希相等记进 CHANGELOG / 路径图」
    assert 固定种子SHA256 in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert 固定种子SHA256 in (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")  # 当前 sha 记在最新卷（2027-01-02 分卷）


# ---------------------------------------------------------------------------
# ② 固定点链：S1 == S2 == S3（且当前 Rust 前端重编仍等于种子）
# ---------------------------------------------------------------------------

@need_rust
def test_固定点S1等于S2等于S3():
    r = _跑([sys.executable, str(工具)])
    assert r["rc"] == 0, r["out"] + r["err"]
    assert "S1 == S2 == S3" in r["out"]
    行们 = [l for l in r["out"].splitlines() if l.strip().startswith(("S1 =", "S2 =", "S3 ="))]
    assert len(行们) == 3, r["out"]
    for l in 行们:
        assert 固定种子SHA256 in l, l


# ---------------------------------------------------------------------------
# ③ 种子编译器对全语料输出 == 冻结基线（Rust 前端输出）
# ---------------------------------------------------------------------------

@need_rust
def test_种子编译器全语料输出等于基线(tmp_path):
    rels = [rel for _cat, rel in C.collect_corpus()]
    assert len(rels) == 226
    # M345：种子编译器产物做只读缓存（钥匙 = 种子字节 + 宿主二进制 + 语料内容；改了任何
    # 一个就重跑；CI 干净检出没有缓存 ⇒ 真跑）。产物仍逐条与冻结基线比，不跳过断言。
    from conftest import 只读产物缓存

    根 = tmp_path / "缓存产物"
    键文件们 = [种子文件, RUST] + [ROOT / rel for rel in rels]
    sub = ["tests/cases/01_算术.jsh", "tests/error_cases/82_循环体作用域.jsh",
           "examples/13_面向对象.jsh"]

    def 生成(目标):
        目标.mkdir(parents=True, exist_ok=True)
        out = 目标 / "out"
        out.mkdir()
        r = _跑([str(RUST), "--load-bytecode", str(种子文件), "--出", str(out), *rels],
                 timeout=900)
        assert r["rc"] == 0, r["err"][-1200:]
        s2 = 目标 / "s2.jbc"
        r = _跑([str(RUST), "--load-bytecode", str(种子文件), "--jbc文件", str(s2),
                 "selfhost/编译.jsh"], timeout=300)
        assert r["rc"] == 0, r["err"][-800:]
        out2 = 目标 / "out2"
        out2.mkdir()
        r = _跑([str(RUST), "--load-bytecode", str(s2), "--出", str(out2), *sub], timeout=300)
        assert r["rc"] == 0, r["err"][-800:]

    只读产物缓存("m331_固定点全语料", "\n".join(rels) + "\n" + "\n".join(sub),
                键文件们, 根, 生成)
    out, out2, s2 = 根 / "out", 根 / "out2", 根 / "s2.jbc"
    for rel in rels:
        d = _对比基线(out, rel)
        assert d is None, d

    # S2 与 S1 逐字节相同：抽 3 条核对输出（成功/编译错/示例各一）
    assert s2.read_bytes() == 种子文件.read_bytes()
    for rel in sub:
        d = _对比基线(out2, rel)
        assert d is None, d


# ---------------------------------------------------------------------------
# ④ `--前端 自举`：编译 / 诊断 / 运行与默认 Rust 前端逐字节一致
# ---------------------------------------------------------------------------

@need_rust
def test_前端自举与Rust前端逐字节一致():
    好们 = ["tests/cases/01_算术.jsh", "tests/cases/04_函数.jsh",
            "examples/13_面向对象.jsh"]
    for rel in 好们:
        a = _跑([str(RUST), "--dump-bytecode", rel])
        b = _跑([str(RUST), "--前端", "自举", "--dump-bytecode", rel])
        assert a["rc"] == 0 and b["rc"] == 0, (rel, b["err"][-500:])
        assert a["raw"] == b["raw"], f"{rel} JSON 字节码不一致"

        a = _跑([str(RUST), "--dump-bytecode", "--二进制", rel])
        b = _跑([str(RUST), "--前端", "自举", "--dump-bytecode", "--二进制", rel])
        assert a["rc"] == 0 and b["rc"] == 0, (rel, b["err"][-500:])
        assert a["raw"] == b["raw"], f"{rel} JBC 不一致"

        a = _跑([str(RUST), rel])
        b = _跑([str(RUST), "--前端", "自举", rel])
        assert a["rc"] == b["rc"] == 0, (rel, b["err"][-500:])
        assert a["raw"] == b["raw"], f"{rel} 运行输出不一致"

    错误们 = ["tests/error_cases/04_少了冒号.jsh",
             "tests/error_cases/82_循环体作用域.jsh"]
    for rel in 错误们:
        for extra in ([], ["--json-errors"]):
            a = _跑([str(RUST), *extra, rel])
            b = _跑([str(RUST), "--前端", "自举", *extra, rel])
            assert a["rc"] == b["rc"] == 1, (rel, extra)
            assert a["raw"] == b["raw"], (rel, extra)
            assert a["err"] == b["err"], (rel, extra, a["err"][-300:], b["err"][-300:])


# ---------------------------------------------------------------------------
# ⑤ 默认仍 rust + 不支持项/非法值明确报错
# ---------------------------------------------------------------------------

@need_rust
def test_默认前端仍rust与选项报错():
    rel = "tests/cases/01_算术.jsh"
    a = _跑([str(RUST), "--dump-bytecode", rel])
    b = _跑([str(RUST), "--前端", "rust", "--dump-bytecode", rel])
    assert a["rc"] == b["rc"] == 0 and a["raw"] == b["raw"]

    r = _跑([str(RUST), "--前端", "python", rel])
    assert r["rc"] == 2 and "只认 rust 或 自举" in r["err"]

    # M364：`--ast` 等模式已补齐（原先暂不支持）；此处只复核基本一致
    r = _跑([str(RUST), "--前端", "自举", "--ast", rel])
    a = _跑([str(RUST), "--ast", rel])
    assert r["rc"] == 0 and r["raw"] == a["raw"], r["err"][-200:]

    r = _跑([str(RUST), "--前端", "自举", rel, "--check"])
    assert r["rc"] == 0 and r["out"] == ""
    r = _跑([str(RUST), "--前端", "自举", "tests/error_cases/82_循环体作用域.jsh", "--check"])
    assert r["rc"] == 1 and "E0301" in r["err"]


# ---------------------------------------------------------------------------
# ⑥ 固定种子缺失/被改/清单缺失 → 明确报错不静默回落
# ---------------------------------------------------------------------------

@need_rust
def test_固定种子缺失与损坏明确报错(tmp_path):
    rel = "tests/cases/01_算术.jsh"
    missing = tmp_path / "没有.jbc"
    r = _跑([str(RUST), "--前端", "自举", rel],
             env_extra={"JISHI_SELFHOST_SEED": str(missing)})
    assert r["rc"] != 0 and "固定种子缺失" in r["err"], r["err"]

    bad = tmp_path / "bad"
    bad.mkdir()
    shutil.copy(种子文件, bad / "编译.jbc")
    shutil.copy(清单文件, bad / "种子.json")
    data = bytearray((bad / "编译.jbc").read_bytes())
    data[200] ^= 0xFF
    (bad / "编译.jbc").write_bytes(bytes(data))
    r = _跑([str(RUST), "--前端", "自举", rel],
             env_extra={"JISHI_SELFHOST_SEED": str(bad / "编译.jbc")})
    assert r["rc"] != 0 and "固定种子已过期或被改过" in r["err"] and "sha256" in r["err"], r["err"]

    only = tmp_path / "only"
    only.mkdir()
    shutil.copy(种子文件, only / "编译.jbc")
    r = _跑([str(RUST), "--前端", "自举", rel],
             env_extra={"JISHI_SELFHOST_SEED": str(only / "编译.jbc")})
    assert r["rc"] != 0 and "清单缺失" in r["err"], r["err"]


# ---------------------------------------------------------------------------
# ⑦ 工具端：种子缺失 / 源码过期 / Rust 前端变化过期 / 指令级差异定位
# ---------------------------------------------------------------------------

def test_固定点工具缺失过期与差异定位(tmp_path):
    # 种子缺失
    根1 = tmp_path / "根1"
    shutil.copytree(ROOT / "selfhost", 根1 / "selfhost")
    (根1 / "selfhost" / "固定种子" / "编译.jbc").unlink()
    r = _跑([sys.executable, str(工具), "--根", str(根1)])
    assert r["rc"] == 1 and "固定种子缺失" in r["err"], r["err"]

    # 清单缺失
    根2 = tmp_path / "根2"
    shutil.copytree(ROOT / "selfhost", 根2 / "selfhost")
    (根2 / "selfhost" / "固定种子" / "种子.json").unlink()
    r = _跑([sys.executable, str(工具), "--根", str(根2)])
    assert r["rc"] == 1 and "清单缺失" in r["err"], r["err"]

    # 自举源码在冻结后改过 → 过期
    根3 = tmp_path / "根3"
    shutil.copytree(ROOT / "selfhost", 根3 / "selfhost")
    shutil.copytree(ROOT / "frontend" / "src", 根3 / "frontend" / "src")
    shutil.copy(ROOT / "frontend" / "Cargo.toml", 根3 / "frontend" / "Cargo.toml")
    p = 根3 / "selfhost" / "编译.jsh"
    p.write_text(p.read_text(encoding="utf-8") + "\n# M331 过期测试：改过源码\n",
                 encoding="utf-8", newline="\n")
    r = _跑([sys.executable, str(工具), "--根", str(根3)])
    assert r["rc"] == 1 and "固定种子已过期" in r["err"] and "编译.jsh" in r["err"], r["err"]

    # Rust 前端在冻结后变过 → 过期
    根4 = tmp_path / "根4"
    shutil.copytree(ROOT / "selfhost", 根4 / "selfhost")
    shutil.copytree(ROOT / "frontend" / "src", 根4 / "frontend" / "src")
    shutil.copy(ROOT / "frontend" / "Cargo.toml", 根4 / "frontend" / "Cargo.toml")
    q = 根4 / "frontend" / "src" / "compiler.rs"
    q.write_text(q.read_text(encoding="utf-8") + "\n// M331 过期测试\n",
                 encoding="utf-8", newline="\n")
    r = _跑([sys.executable, str(工具), "--根", str(根4)])
    assert r["rc"] == 1 and "固定种子已过期" in r["err"] and "Rust 前端" in r["err"], r["err"]

    # 指令级差异定位：改种子 JBC 代码 #0 第 0 条指令的 `a`
    原 = 种子文件.read_bytes()
    m1 = JBC.loads_jbc(原)
    m2 = JBC.loads_jbc(原)
    m2.codes[0].instrs[0].a += 1
    改 = JBC.dump_jbc(m2)
    assert 改 != 原
    a_path, b_path = tmp_path / "a.jbc", tmp_path / "b.jbc"
    a_path.write_bytes(原)
    b_path.write_bytes(改)
    r = _跑([sys.executable, str(工具), "--差异", str(a_path), str(b_path)])
    assert r["rc"] == 1
    assert "代码 #0" in r["out"] and "第 0 条指令" in r["out"] and "`a`" in r["out"], r["out"]
    r = _跑([sys.executable, str(工具), "--差异", str(a_path), str(a_path)])
    assert r["rc"] == 0 and "相同" in r["out"]
    # 不是合法 JBC：退到第一处字节差
    (tmp_path / "x.bin").write_bytes(b"abc")
    (tmp_path / "y.bin").write_bytes(b"abd")
    r = _跑([sys.executable, str(工具), "--差异",
             str(tmp_path / "x.bin"), str(tmp_path / "y.bin")])
    assert r["rc"] == 1 and "第一处字节差：偏移 2" in r["out"], r["out"]


# ---------------------------------------------------------------------------
# ⑧ Python CLI 的 `--前端 自举`（整条转交 Rust 宿主，行为一致）
# ---------------------------------------------------------------------------

@need_rust
def test_Python_CLI前端自举():
    rel = "tests/cases/01_算术.jsh"
    a = _跑([sys.executable, "-m", "oracle.jishi.cli", "--dump-bytecode", "--二进制", rel])
    b = _跑([sys.executable, "-m", "oracle.jishi.cli", "--前端", "自举",
             "--dump-bytecode", "--二进制", rel])
    c = _跑([str(RUST), "--dump-bytecode", "--二进制", rel])
    assert a["rc"] == b["rc"] == c["rc"] == 0, (a["err"][-300:], b["err"][-300:])
    assert a["raw"] == b["raw"] == c["raw"]

    a = _跑([sys.executable, "-m", "oracle.jishi.cli", rel])
    b = _跑([sys.executable, "-m", "oracle.jishi.cli", "--前端", "自举", rel])
    assert a["rc"] == b["rc"] == 0 and a["raw"] == b["raw"]
