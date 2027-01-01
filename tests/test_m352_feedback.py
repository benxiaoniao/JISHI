# -*- coding: utf-8 -*-
"""M352 · 类型反馈与内联缓存档案（`.jip`，`docs/执行架构.md` §4，D209）。

判据照路径图 §26.4 与执行架构 §4：
- 档案读写往返 / 损坏矩阵（截断、坏 JSON、坏格式名、旧版本、错 ABI、哈希/模块哈希不符、超大）；
- 固定语料上档案稳定可复现（两次采集逐字节同；规范排序、无时标/绝对路径）；
- 默认不落盘、不因档案改变语义（默认 / `JISHI_FEEDBACK_OUT` / `JISHI_FEEDBACK=1` / `=0` /
  合法 `JISHI_FEEDBACK_IN` 的 stdout/stderr/退出码逐字节同）；
- 单态 / 多态 / 超多态、属性形状、元素类型、分支/回边热度都能采到；
- 自举前端热点档案能产出 M356–M358 需要的分布（类型标签、调用目标、形状、计数）；
- 采集上界/饱和/往返/坏档案自检（`--feedback-selftest`）与文档同步。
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

混合脚本 = """\
类 点：
    函数 初始化(自身, x, y)：
        自身.x = x
        自身.y = y
    函数 和(自身)：
        返回 自身.x + 自身.y

函数 加一(x)：
    返回 x + 1
函数 减一(x)：
    返回 x - 1

函数 主()：
    令 总 = 0
    令 表 = [1, 2, 3, 4, 5]
    遍历 i 在 表：
        如果 i % 2 == 0：
            总 += 加一(i)
        否则：
            总 += 减一(i)
    令 对 = [加一, 减一]
    令 k = 0
    当 k < 20：
        令 f = 对[k % 2]
        总 += f(k)
        k += 1
    令 甲 = 新建 点(1, 2)
    令 乙 = 新建 点(3, 4)
    令 对象 = 甲
    如果 总 > 0：
        对象 = 乙
    打印(对象.和(), 甲.x, 总)
主()
"""

分布脚本 = """\
函数 f0(x)：
    返回 x + 0
函数 f1(x)：
    返回 x + 1
函数 f2(x)：
    返回 x + 2
函数 f3(x)：
    返回 x + 3
函数 f4(x)：
    返回 x + 4
函数 f5(x)：
    返回 x + 5
函数 f6(x)：
    返回 x + 6
函数 f7(x)：
    返回 x + 7
函数 f8(x)：
    返回 x + 8
函数 f9(x)：
    返回 x + 9

类 甲：
    函数 初始化(自身, v)：
        自身.v = v
    函数 取(自身)：
        返回 自身.v

类 乙：
    函数 初始化(自身, v)：
        自身.v = v
    函数 取(自身)：
        返回 自身.v * 2

函数 跑()：
    令 总 = 0
    令 i = 0
    当 i < 30：
        总 += f0(i)
        i += 1
    令 表 = [f0, f1, f2, f3, f4, f5, f6, f7, f8, f9]
    令 j = 0
    当 j < 40：
        总 += 表[j % 10](j)
        j += 1
    令 对 = [f0, f1]
    令 k = 0
    当 k < 20：
        总 += 对[k % 2](k)
        k += 1
    令 a = 新建 甲(1)
    令 b = 新建 乙(2)
    令 序 = [a, b]
    遍历 o 在 序：
        总 += o.取()
    返回 总
打印(跑())
"""


def _env(去掉: bool = True, **kw: str) -> dict:
    e = dict(os.environ)
    if 去掉:
        for k in ("JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN",
                  "JISHI_PROFILE_OUT", "JISHI_IR", "JISHI_IR_DUMP"):
            e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e.update(kw)
    return e


def _跑(args: list[str], cwd: Path, env: dict, timeout: int = 90):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=env,
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写(cwd: Path, 名: str, 文本: str) -> Path:
    p = cwd / 名
    p.write_text(文本, encoding="utf-8")
    return p


def _档案(cwd: Path, 名: str) -> dict:
    return json.loads((cwd / 名).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 一、自检入口：上界、饱和、往返、损坏矩阵（不依赖外部环境）
# ---------------------------------------------------------------------------

@无宿主
def test_反馈自检入口():
    r = subprocess.run([str(EXE), "--feedback-selftest"], cwd=str(ROOT),
                       capture_output=True, timeout=30)
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    assert r.returncode == 0, f"自检失败：{err}"
    assert "反馈自检通过：8 项" in out, out
    assert err.strip() == "", err


# ---------------------------------------------------------------------------
# 二、往返 / 确定性 / 默认不落盘 / 键绑定 JBC 摘要
# ---------------------------------------------------------------------------

@无宿主
def test_采集往返确定性且默认不落盘(tmp_path: Path):
    _写(tmp_path, "混合.jsh", 混合脚本)
    rc0, out0, err0 = _跑(["混合.jsh"], tmp_path, _env())
    assert rc0 == 0 and err0 == b"", (rc0, out0, err0)

    rc, out, err = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT="一.jip"))
    assert (rc, out, err) == (rc0, out0, b""), (rc, out, err)
    p1 = tmp_path / "一.jip"
    assert p1.is_file() and p1.stat().st_size > 1000
    d = _档案(tmp_path, "一.jip")
    assert d["format"] == "jishi-profile"
    assert d["version"] == 1 and d["engine_abi"] == 1
    assert len(d["bytecode_sha256"]) == 64 and all(c in "0123456789abcdef" for c in d["bytecode_sha256"])
    assert d["modules"] == [{
        "key": "混合.jsh",
        "sha256": d["bytecode_sha256"],
        "site_count": len(d["sites"]),
    }]
    assert d["meta"] == {"collector": 1, "truncated": False}
    assert d["deopt"] == {}
    # 站点规范排序且键唯一
    秩 = {"type": 0, "call": 1, "attr": 2, "element": 3, "branch": 4, "backedge": 5}
    keys = [(s["code"], s["pc"], 秩[s["kind"]]) for s in d["sites"]]
    assert keys == sorted(keys) and len(keys) == len(set(keys)), "站点未按 (code, pc, kind) 升序去重"
    kinds = {s["kind"] for s in d["sites"]}
    assert {"type", "call", "attr", "element", "branch", "backedge"} <= kinds, kinds
    # 键绑定：bytecode_sha256 = 规范 JBC 字节的 sha256（与 --dump-bytecode --二进制 同源）
    rcj, outj, errj = _跑(["混合.jsh", "--dump-bytecode", "--二进制"], tmp_path, _env())
    assert rcj == 0 and outj.startswith(b"JBC"), (rcj, errj)
    assert d["bytecode_sha256"] == hashlib.sha256(outj).hexdigest()
    # 不含绝对路径 / 时标 / 主机名
    raw = p1.read_text(encoding="utf-8")
    assert str(tmp_path) not in raw and "2026-" not in raw

    # 同程序同输入两次采集逐字节相同
    rc2, out2, err2 = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT="二.jip"))
    assert (rc2, out2, err2) == (rc0, out0, b"")
    assert (tmp_path / "二.jip").read_bytes() == p1.read_bytes()

    # JISHI_FEEDBACK=0 优先于 OUT：不写文件、行为不变
    rc3, out3, err3 = _跑(["混合.jsh"], tmp_path,
                          _env(JISHI_FEEDBACK="0", JISHI_FEEDBACK_OUT="三.jip"))
    assert (rc3, out3, err3) == (rc0, out0, b"")
    assert not (tmp_path / "三.jip").exists()

    # JISHI_FEEDBACK=1 只在内存采集、不落盘
    before = sorted(x.name for x in tmp_path.iterdir())
    rc4, out4, err4 = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK="1"))
    assert (rc4, out4, err4) == (rc0, out0, b"")
    assert sorted(x.name for x in tmp_path.iterdir()) == before

    # 默认路径不产生任何 .jip
    rc5, out5, err5 = _跑(["混合.jsh"], tmp_path, _env())
    assert (rc5, out5, err5) == (rc0, out0, b"")
    assert sorted(x.name for x in tmp_path.iterdir()) == before


# ---------------------------------------------------------------------------
# 三、单态 / 多态 / 超多态 / 属性形状 / 元素类型 / 分支热度
# ---------------------------------------------------------------------------

@无宿主
def test_单态多态超多态与形状元素分支分布(tmp_path: Path):
    _写(tmp_path, "分布.jsh", 分布脚本)
    rc, out, err = _跑(["分布.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT="分布.jip"))
    assert rc == 0 and err == b"", (rc, out, err)
    d = _档案(tmp_path, "分布.jip")
    calls = [s for s in d["sites"] if s["kind"] == "call"]
    # 单态：f0(i) 同一调用点 30 次、1 个目标
    mono = [s for s in calls if len(s["calls"]) == 1 and s["calls"][0]["count"] == 30]
    assert mono, "缺单态调用点（30 次同一目标）"
    # 多态：对[k%2](k) 同一调用点 20 次、2 个目标
    poly = [s for s in calls if len(s["calls"]) == 2 and sum(c["count"] for c in s["calls"]) == 20]
    assert poly, "缺多态调用点（2 个目标各 10 次）"
    # 超多态：表[j%10](j) 同一调用点 40 次、10 个目标 → 只留 8 个 + mega
    mega = [s for s in calls if s["mega"]]
    assert mega, "缺超多态标志"
    assert all(len(s["calls"]) == 8 for s in mega)
    assert sum(c["count"] for c in mega[0]["calls"]) == 32  # 前 8 个目标各 4 次
    # 属性形状：o.取() 同一指令点见到 甲 / 乙 两种实例形状
    attrs = [s for s in d["sites"] if s["kind"] == "attr"]
    two = [s for s in attrs if {"实例:甲", "实例:乙"} <= set(s["shapes"].keys())]
    assert two, f"缺双形状属性站点：{[s['shapes'] for s in attrs if s['shapes']]}"
    assert two[0]["types"].get("实例") == 2
    # 元素类型：表迭代 / 列表取项看到函数类型
    elems = [s for s in d["sites"] if s["kind"] == "element"]
    assert elems and any(s["types"].get("函数", 0) >= 20 for s in elems)
    # 分支 + 回边热度
    branches = [s for s in d["sites"] if s["kind"] == "branch"]
    backs = [s for s in d["sites"] if s["kind"] == "backedge"]
    assert branches and any(s["branch"][0] > 0 and s["branch"][1] > 0 for s in branches)
    assert backs and any(s["branch"][0] >= 10 for s in backs)
    # 类型标签里整数 / 布尔 / 实例都能出现
    type_labels = {k for s in d["sites"] if s["kind"] == "type" for k in s["types"]}
    assert {"整数", "布尔", "实例"} <= type_labels, type_labels


# ---------------------------------------------------------------------------
# 四、合法输入不改行为；损坏/过期/不匹配矩阵一行警告后按无档案处理
# ---------------------------------------------------------------------------

@无宿主
def test_合法档案输入不改行为与损坏矩阵(tmp_path: Path):
    _写(tmp_path, "混合.jsh", 混合脚本)
    rc0, out0, err0 = _跑(["混合.jsh"], tmp_path, _env())
    assert rc0 == 0 and err0 == b""
    rc, out, err = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT="好.jip"))
    assert (rc, out, err) == (rc0, out0, b"")
    good = (tmp_path / "好.jip").read_text(encoding="utf-8")
    d = json.loads(good)

    # 合法输入：无 stderr、输出/退出码不变
    rcv, outv, errv = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_IN="好.jip"))
    assert (rcv, outv, errv) == (rc0, out0, b"")

    def 改(变动):
        x = json.loads(good)
        变动(x)
        return json.dumps(x, ensure_ascii=False, indent=2)

    例 = {
        "截断": good.encode("utf-8")[: len(good.encode("utf-8")) // 2],
        "坏JSON": b"{",
        "坏格式名": 改(lambda x: x.__setitem__("format", "jishi-profilx")).encode("utf-8"),
        "旧版本": 改(lambda x: x.__setitem__("version", 2)).encode("utf-8"),
        "错ABI": 改(lambda x: x.__setitem__("engine_abi", 2)).encode("utf-8"),
        "哈希不符": 改(lambda x: x.__setitem__("bytecode_sha256", "0" * 64)).encode("utf-8"),
        "模块哈希不符": 改(lambda x: x["modules"][0].__setitem__("sha256", "1" * 64)).encode("utf-8"),
        "缺模块": 改(lambda x: x.__setitem__("modules", [])).encode("utf-8"),
        "站点损坏": 改(lambda x: x["sites"][0].__setitem__("code", -1)).encode("utf-8"),
        "未知类别": 改(lambda x: x["sites"][0].__setitem__("kind", "未知")).encode("utf-8"),
        "超大": b" " * (16 * 1024 * 1024 + 1),
    }
    for 名, 数据 in 例.items():
        p = tmp_path / f"坏_{名}.jip"
        p.write_bytes(数据)
        rc, out, err = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_IN=p.name))
        assert rc == rc0 and out == out0, f"{名} 改变了输出/退出码：{rc} {out[:80]!r} {err[:120]!r}"
        s = err.decode("utf-8", errors="replace")
        lines = s.strip().splitlines()
        assert len(lines) == 1, f"{名} 应只打一行提示：{s!r}"
        assert "反馈档案不可用：" in s and "按无档案处理" in s, f"{名} 提示不对：{s!r}"
        assert "panic" not in s.lower() and "thread '" not in s, f"{名} 崩了：{s!r}"
        # 不改变退出码、不产生档案
        assert not (tmp_path / "坏_out.jip").exists()

    # 另一份程序的档案（哈希/模块键不匹配）也按无档案处理
    _写(tmp_path, "别的.jsh", "打印(1)\n")
    out2 = tmp_path / "别的.out"
    r, o, e = _跑(["别的.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT=str(out2)))
    assert r == 0 and e == b""
    rc, out, err = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_IN=str(out2)))
    assert (rc, out) == (rc0, out0)
    assert "反馈档案不可用：" in err.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 五、写失败不改退出码；错误退出不写半截档案
# ---------------------------------------------------------------------------

@无宿主
def test_写失败与错误退出不写档案(tmp_path: Path):
    _写(tmp_path, "混合.jsh", 混合脚本)
    rc0, out0, err0 = _跑(["混合.jsh"], tmp_path, _env())
    坏路径 = tmp_path / "不存在目录" / "x.jip"
    rc, out, err = _跑(["混合.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT=str(坏路径)))
    assert (rc, out) == (rc0, out0)
    s = err.decode("utf-8", errors="replace")
    assert "反馈档案写入失败：" in s and len(s.strip().splitlines()) == 1, s
    assert not 坏路径.exists()

    _写(tmp_path, "错.jsh", '打印("先打")\n抛出 值错误("坏了")\n')
    rce0, oute0, erre0 = _跑(["错.jsh"], tmp_path, _env())
    assert rce0 != 0 and oute0
    rc, out, err = _跑(["错.jsh"], tmp_path, _env(JISHI_FEEDBACK_OUT="错.jip"))
    assert (rc, out, err) == (rce0, oute0, erre0)
    assert not (tmp_path / "错.jip").exists(), "错误退出不应写半截档案"


# ---------------------------------------------------------------------------
# 六、采集不改语义：多类语料在 默认 / OUT / FEEDBACK=1 下逐字节同
# ---------------------------------------------------------------------------

@无宿主
def test_默认与采集模式在多类语料上逐字节相同(tmp_path: Path):
    样例 = [
        ("tests/cases/01_算术.jsh", "算术.jsh"),
        ("tests/cases/17_尝试块作用域.jsh", "尝试.jsh"),
        ("tests/cases/24_类.jsh", "类.jsh"),
        ("examples/12_异常处理.jsh", "异常.jsh"),
        ("tests/error_cases/01_未定义名字.jsh", "未定义.jsh"),
    ]
    for 源, 名 in 样例:
        工作 = tmp_path / 名.replace(".jsh", "")
        工作.mkdir()
        shutil.copy2(ROOT / 源, 工作 / 名)
        base = _跑([名], 工作, _env())
        with_out = _跑([名], 工作, _env(JISHI_FEEDBACK_OUT="p.jip"))
        in_mem = _跑([名], 工作, _env(JISHI_FEEDBACK="1"))
        assert with_out == base and in_mem == base, (源, base[0], with_out[0], in_mem[0])
        if base[0] == 0:
            assert (工作 / "p.jip").is_file(), 源
            d = json.loads((工作 / "p.jip").read_text(encoding="utf-8"))
            assert d["meta"]["truncated"] is False and d["sites"], 源


# ---------------------------------------------------------------------------
# 七、自举前端热点档案：分布可供 M356–M358 排序
# ---------------------------------------------------------------------------

@无宿主
def test_自举前端热点档案产出分布(tmp_path: Path):
    输入 = tmp_path / "小.jsh"
    输入.write_text("函数 加(a, b)：\n    返回 a + b\n打印(加(1, 2))\n", encoding="utf-8")
    out = tmp_path / "自举.jip"
    rc, o, err = _跑(["--不用jit", "selfhost/编译.jsh", str(输入)], ROOT,
                     _env(JISHI_FEEDBACK_OUT=str(out)), timeout=120)
    assert rc == 0 and err == b"", (rc, err[:300])
    assert b'"bytecode"' in o
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["meta"]["truncated"] is False
    assert d["modules"][0]["key"] == "编译.jsh"
    assert len(d["sites"]) >= 3000
    calls = [s for s in d["sites"] if s["kind"] == "call"]
    assert len(calls) >= 100
    assert all(len(s["calls"]) == 1 for s in calls if s["calls"])  # 自举前端按类分派：单态为主
    assert max(c["count"] for s in calls for c in s["calls"]) >= 5
    attrs = [s for s in d["sites"] if s["kind"] == "attr" and s["shapes"]]
    assert len(attrs) >= 50
    形状 = {k for s in attrs for k in s["shapes"]}
    assert len(形状) >= 5 and "实例:语法器" in 形状 and "实例:发射器" in 形状, 形状
    类型 = {k for s in d["sites"] if s["kind"] == "type" for k in s["types"]}
    assert {"列表", "文本", "整数", "布尔", "字典", "实例"} <= 类型, 类型
    assert any(s["kind"] == "element" for s in d["sites"])
    assert any(s["kind"] == "backedge" for s in d["sites"])


# ---------------------------------------------------------------------------
# 八、文档 / 决策 / 路径图 / CHANGELOG / README / AGENTS 同步
# ---------------------------------------------------------------------------

def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def test_文档与D209路径图同步():
    doc = _读("docs/执行架构.md")
    for 词 in ("M352 已落地", "rust/src/feedback.rs", "JISHI_FEEDBACK_IN", "JISHI_FEEDBACK=1",
               "shapes", "mega", "deopt", "--feedback-selftest", "按需开启"):
        assert 词 in doc, f"执行架构文档缺 M352 落地说明：{词}"
    d = _读("docs/设计决策.md")
    assert "## D209 · M352" in d
    d209 = d.split("## D209 · M352", 1)[1]
    for 词 in ("rust/src/feedback.rs", "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK=0", "JISHI_FEEDBACK_IN",
               "jishi-profile", "bytecode_sha256", "--feedback-selftest", "按需开启", "开销"):
        assert 词 in d209, f"D209 缺：{词}"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M352" in 未发布 and "test_m352_feedback.py" in 未发布
    plan = _读("docs/路径图-0.4.x.md")
    assert "M352 ✅ 已交付" in plan
    assert "下一站 **M353**" in plan
    rd = _读("README.md")
    assert "D209" in rd and "M352" in rd
    ag = _读("AGENTS.md")
    assert "M352 ✅ 已交付" in ag and "下一站 **M353**" in ag
