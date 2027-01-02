# -*- coding: utf-8 -*-
"""M351 · 执行 IR：字节码提升 + 验证器 + IR 解释器（`JISHI_IR=1`）。

判据照 `docs/执行架构.md` §3 与路径图 §26.3：
- 全部 221 条 `check_engines` 语料（含 219 条 conformance 语料）在 `JISHI_IR=1`
  与现 Rust VM 下 stdout / stderr / 退出码逐字节相同（含错误渲染位置）；
- 验证器接受合法 IR、逐类拒绝被破坏的 IR 且不 panic（`--ir-selftest`）；
- 提升对同一模块确定性输出（`JISHI_IR_DUMP` 两次逐字节同）；
- 默认路径不变（未设 / `=0` / 只设 dump 均与原来一致）；`JISHI_IR=1` 只测试/自检用；
- 文档 / D208 / 路径图 / CHANGELOG 同步。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")


def _env(ir: bool | None = None) -> dict:
    e = dict(os.environ)
    e.pop("JISHI_IR", None)
    e.pop("JISHI_IR_DUMP", None)
    if ir is True:
        e["JISHI_IR"] = "1"
    elif ir is False:
        e["JISHI_IR"] = "0"
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 30):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env, capture_output=True,
                       timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


# ---------------------------------------------------------------------------
# 一、自检入口：验证器接受合法 IR、拒绝被破坏的 IR 且不 panic
# ---------------------------------------------------------------------------

@无宿主
def test_IR自检入口():
    r = subprocess.run([str(EXE), "--ir-selftest"], cwd=str(ROOT), capture_output=True,
                       timeout=30)
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    assert r.returncode == 0, f"自检失败：{err}"
    assert "IR 自检通过：9 项" in out, out
    assert err.strip() == "", err


# ---------------------------------------------------------------------------
# 二、全语料对拍：219 conformance + 221 check_engines 语料逐字节同
# ---------------------------------------------------------------------------

@无宿主
def test_全语料IR与现VM逐字节相同():
    import check_engines as E
    import conformance as C

    conf = {p for _, p in C.collect_corpus()}
    assert len(conf) == 226, f"conformance 语料数变了：{len(conf)}"
    corpora = [os.path.relpath(p, ROOT).replace("\\", "/") for p in E._corpora()]
    assert len(corpora) == 228, f"check_engines 语料数变了：{len(corpora)}"
    assert conf <= set(corpora), "conformance 语料应是 check_engines 语料的子集"
    # 豁免：时间输出（排序.jsh）与常驻 HTTP 示例（起服务不退出）——两边都不参与逐字比
    skip = set(E.EXEMPT.keys()) | {"examples/projects/排序跑分/排序.jsh"}
    todo = [rel for rel in corpora if rel not in skip]
    assert len(todo) >= 216

    tmp = Path(tempfile.mkdtemp(prefix="jishi_m351_"))
    try:
        # **每条语料 × 每个执行器一个私有 cwd**（与 check_engines 同法）：源按相对路径复制进去
        # —— 既让报错渲染的文件名保持 rel 不变，也把 `账目.db` 这类真实文件 I/O 互相隔离。
        dirs: dict[tuple[str, str], Path] = {}
        for i, rel in enumerate(todo):
            for mode in ("n", "i"):
                d = tmp / mode / f"{i:03d}_" / rel.replace("/", "__")
                dst = d / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
                dirs[(mode, rel)] = d

        def 一条(rel: str):
            a = _跑([rel], dirs[("n", rel)], _env(None), timeout=30)
            b = _跑([rel], dirs[("i", rel)], _env(True), timeout=30)
            return (rel, a, b) if a != b else None

        bad = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for r in pool.map(一条, todo):
                if r:
                    bad.append(r)
        assert not bad, "\n".join(
            f"{rel}\n  默认: {a[0]} {a[1][:80]!r} {a[2][:160]!r}\n  IR  : {b[0]} {b[1][:80]!r} {b[2][:160]!r}"
            for rel, a, b in bad[:5]
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@无宿主
def test_错误渲染与json_errors逐字节同(tmp_path: Path):
    脚本 = tmp_path / "错.jsh"
    脚本.write_text(
        "函数 内(x)：\n"
        "    如果 x > 0：\n"
        "        返回 甲 + 1\n"
        "    返回 x\n"
        "函数 外()：\n"
        "    返回 内(1)\n"
        "打印(外())\n",
        encoding="utf-8",
    )
    a = _跑([脚本.name, "--json-errors"], tmp_path, _env(None))
    b = _跑([脚本.name, "--json-errors"], tmp_path, _env(True))
    assert a == b, (a, b)
    c = _跑([脚本.name], tmp_path, _env(None))
    d = _跑([脚本.name], tmp_path, _env(True))
    assert c == d and c[0] == 1, (c, d)
    assert "找不到名字「甲」" in c[2].decode("utf-8", errors="replace")


@无宿主
def test_字节码加载路径的IR执行也一致(tmp_path: Path):
    脚本 = tmp_path / "小.jsh"
    脚本.write_text("令 x = 0\n遍历 i 在 范围(10)：\n    x += i\n打印(x)\n", encoding="utf-8")
    jbc = tmp_path / "小.jbc"
    comp = subprocess.run([str(EXE), 脚本.name, "--dump-bytecode", "--二进制"], cwd=str(tmp_path),
                          capture_output=True, timeout=30)
    assert comp.returncode == 0, comp.stderr
    jbc.write_bytes(comp.stdout)
    a = _跑(["--load-bytecode", jbc.name], tmp_path, _env(None))
    b = _跑(["--load-bytecode", jbc.name], tmp_path, _env(True))
    assert a == b and a[0] == 0 and a[1].strip() == b"45", (a, b)


# ---------------------------------------------------------------------------
# 三、提升确定性 dump 与旁路语义
# ---------------------------------------------------------------------------

@无宿主
def test_提升dump确定性且不改行为(tmp_path: Path):
    脚本 = tmp_path / "混合.jsh"
    脚本.write_text(
        "类 箱子：\n"
        "    函数 初始化(自身, 值)：\n"
        "        自身.值 = 值\n"
        "函数 算(基数)：\n"
        "    令 和 = 0\n"
        "    遍历 i 在 范围(5)：\n"
        "        尝试：\n"
        "            如果 i == 3：\n"
        "                继续\n"
        "            和 += i * 基数\n"
        "        捕获 e：\n"
        "            打印(\"错\", e)\n"
        "        最终：\n"
        "            和 += 1\n"
        "    返回 和\n"
        "令 b = 新建 箱子(2)\n"
        "打印(b.值, 算(3), [x * 2 遍历 x 在 [1, 2, 3]])\n",
        encoding="utf-8",
    )
    d1 = tmp_path / "一.ir"
    d2 = tmp_path / "二.ir"
    d3 = tmp_path / "三.ir"
    normal = _跑([脚本.name], tmp_path, {**_env(None), "JISHI_IR_DUMP": str(d1)})
    again = _跑([脚本.name], tmp_path, {**_env(False), "JISHI_IR_DUMP": str(d2)})
    ir = _跑([脚本.name], tmp_path, {**_env(True), "JISHI_IR_DUMP": str(d3)})
    assert normal == again == ir, (normal, again, ir)
    s1, s2, s3 = d1.read_bytes(), d2.read_bytes(), d3.read_bytes()
    assert s1 == s2 == s3, "同一模块两次提升 dump 不逐字节相同"
    text = s1.decode("utf-8")
    assert len(text.splitlines()) > 40
    for 必 in ("模块 ", "函数 #", "块 B", "合并", "终结：", "状态 S", "进入异常块",
               "检查信号", "进入循环块", "二元", "读槽", "调用", "迭代下一个"):
        assert 必 in text, f"IR dump 缺「{必}」"
    # 确定性：同一次编程语言里再跑一遍也一致
    d4 = tmp_path / "四.ir"
    _跑([脚本.name], tmp_path, {**_env(None), "JISHI_IR_DUMP": str(d4)})
    assert d4.read_bytes() == s1


@无宿主
def test_默认路径不变且开关只走旁路(tmp_path: Path):
    脚本 = tmp_path / "默认.jsh"
    脚本.write_text("打印(1 + 2)\n打印([x 遍历 x 在 范围(3)])\n", encoding="utf-8")
    基准 = _跑([脚本.name], tmp_path, _env(None))
    关 = _跑([脚本.name], tmp_path, _env(False))
    dump = tmp_path / "x.ir"
    旁路 = _跑([脚本.name], tmp_path, {**_env(None), "JISHI_IR_DUMP": str(dump)})
    ir = _跑([脚本.name], tmp_path, _env(True))
    assert 基准 == 关 == 旁路 == ir, (基准, 关, 旁路, ir)
    assert 基准[0] == 0 and b"3" in 基准[1] and dump.is_file() and dump.stat().st_size > 0


# ---------------------------------------------------------------------------
# 四、文档与决策同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D208路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("rust/src/ir/", "--ir-selftest", "VM::ir单步", "M351 已落地"):
        assert 词 in doc, f"执行架构文档缺 M351 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D208 · M351" in d
    d208 = d.split("## D208 · M351", 1)[1]
    for 词 in ("rust/src/ir/", "JISHI_IR", "JISHI_IR_DUMP", "--ir-selftest", "221", "219"):
        assert 词 in d208, f"D208 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M351" in 未发布 and "test_m351_ir.py" in 未发布
    plan = _读("docs/路径图-0.4.2.md")
    assert "M351 ✅ 已交付" in plan or "**M351 ✅" in plan
    assert "下一站 **M352**" in plan
    rd = _读("README.md")
    assert "D208" in rd and "M351" in rd
    ag = _读("AGENTS.md")
    assert "M351 ✅ 已交付" in ag and ("下一站 **M352**" in ag or "**下一站** **M352**" in ag)
