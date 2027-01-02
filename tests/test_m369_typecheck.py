# -*- coding: utf-8 -*-
"""M369 · 可选静态类型检查（`--类型检查`，无语法变更）。

判据照 `docs/路径图-0.4.2.md` §29.3 与 D226：
- 正例：全部检查点通过（记录/返回/标准库/操作数/可空/未知标注/未标注跳过）；
- 注入错误样本库：每个检查点（E0401–E0405）正反例全部命中，消息/提示可操作；
- 两宿主（Python CLI / Rust）文本与 `--json` 输出逐字节一致；`--check`/直接运行/
  `--json-errors` 一致；自举前端对 `--类型检查` 明确报「该模式不支持」；
- 默认关闭：既有程序零影响、输出不变；conformance 226 / 三执行器语义不变；
- 仓库现有 `.jsh` 语料零 E04xx 误报（含 examples/stdlib-jishi/selfhost）；
- 标准库类型表与签名表同源（`stdlib_sigs.json` 的 `types` 与 `gen_stdlib_sigs`
  生成物）；错误码 E0401–E0405 进错误表且两宿主可查；
- AOT 接口：无档案的全标注数值函数用标注选形（段 7 / flags=0x0200），守卫失败
  精确回落解释器（输出/报错/退出码与不带 AOT 相同）；未标注/非数值标注仍是基线；
- 文档同步：语言规格 §7.9（返回标注默认只作文档、`--类型检查` 可开启）、执行架构、
  D226、路径图 v58、CHANGELOG/README/AGENTS、语言卡。
"""

from __future__ import annotations

import io
import json
import os
import platform
import struct
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

_机 = platform.machine().lower()
_系 = platform.system().lower()
是x64 = _机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")
是arm64 = _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
无后端 = pytest.mark.skipif(not (是x64 or 是arm64),
                           reason="AOT 后端仅支持 x86-64 / AArch64（Linux/macOS）")

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG",
    "JISHI_HOME", "JISHI_JIT_DUMP", "JISHI_JIT_DUMP_ARM", "JISHI_SELFHOST_SEED",
    "JISHI_SELFHOST_AOT", "JISHI_FRONTEND",
)


def _env(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, extra: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(extra),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _py(*args, extra: dict | None = None):
    return _跑([sys.executable, "-m", "oracle.jishi.cli", *args], extra)


def _rs(*args, extra: dict | None = None):
    return _跑([EXE, *args], extra)


def _写(tmp_path: Path, name: str, src: str) -> Path:
    p = tmp_path / name
    p.write_text(src, encoding="utf-8", newline="\n")
    return p


def _tree(src: str) -> str:
    from oracle.jishi.interpreter import Interpreter
    from oracle.jishi.parser import parse
    from oracle.jishi.tokenizer import tokenize

    buf = io.StringIO()
    with redirect_stdout(buf):
        Interpreter(filename="<t>").run(parse(tokenize(src, "<t>"), src.split("\n"), "<t>"))
    return buf.getvalue()


def _pvm(src: str) -> str:
    from oracle.jishi import vm as vm_mod
    from oracle.jishi.compiler import compile_source

    buf = io.StringIO()
    with redirect_stdout(buf):
        vm_mod.VM(compile_source(src, "<t>"), "<t>").run()
    return buf.getvalue()


# 正例：覆盖每个检查点的「通过」路径（正确标注、未知标注跳过、未标注跳过、可空、文本*整数、-真）
GOOD = '''导入 json

记录 点：
    横 = 0
    纵 = 0

函数 距离(p: 点) -> 整数：
    返回 p.横 + p.纵

函数 折扣(价格: 小数, 比例: 小数 = 1.0) -> 小数：
    返回 价格 * 比例

函数 转(值: 整数) -> 文本：
    返回 json.转文本(值, 缩进 = 空)

函数 拼接(名: 文本) -> 文本：
    返回 名 + 文本(1) + "-" * 3

函数 未知标注(订单: 订单, 数量: 整数) -> 整数：
    返回 数量 + 1

函数 未标注(甲, 乙)：
    返回 甲 + 乙

函数 三元(旗: 布尔) -> 整数：
    返回 -旗

令 甲 = 点(1, 2)
令 乙 = 点(横 = 3, 纵 = 4)
打印(距离(甲) + 距离(乙))
打印(折扣(100.0, 0.8))
打印(转(3))
打印(拼接("甲"))
打印(未知标注("任何东西", 2))
打印(三元(真))
'''

# 注入错误样本库：每条（代码、关键消息片段、关键提示片段）
ERROR_CASES = [
    ("E0401_arg", '函数 f(x: 整数)：\n    返回 x\n打印(f("a"))\n',
     "E0401", "参数「x」要求是「整数」", "把传给「x」的值改成「整数」"),
    ("E0401_kw", '函数 f(x: 整数)：\n    返回 x\n打印(f(x = 1.5))\n',
     "E0401", "参数「x」要求是「整数」", "参数标注改成「小数」"),
    ("E0401_default", '函数 f(x: 整数 = "a")：\n    返回 x\n',
     "E0401", "默认值要求是「整数」", "把默认值改成「整数」"),
    ("E0402_return", '函数 f() -> 小数：\n    返回 "贵"\n',
     "E0402", "函数「f」标注返回「小数」", "返回标注改成「文本」"),
    ("E0402_bare", '函数 f() -> 整数：\n    返回\n',
     "E0402", "这里的返回值是「空」", "让返回值符合「整数」"),
    ("E0403_record_field", '记录 点：\n    横 = 0\n函数 f(p: 点) -> 整数：\n    返回 p.高\n',
     "E0403", "记录「点」没有字段「高」", "可用字段：横"),
    ("E0403_record_ctor", '记录 点：\n    横 = 0\n令 a = 点(高 = 1)\n',
     "E0403", "记录「点」没有字段「高」", "可用字段：横"),
    ("E0403_container_method", '函数 f(s: 文本)：\n    返回 s.追加(1)\n',
     "E0403", "「文本」没有方法「追加」", "可用的方法："),
    ("E0403_scalar_attr", '函数 f(x: 整数)：\n    返回 x.横\n',
     "E0403", "「整数」没有属性或方法「横」", "检查名字"),
    ("E0404_binop", '函数 f(x: 整数) -> 文本：\n    返回 x + "a"\n',
     "E0404", "运算符「+」不能用于「整数」和「文本」", "显式转成同一种类型"),
    ("E0404_unary", '函数 f(x: 文本)：\n    返回 -x\n',
     "E0404", "运算符「-」不能用于「文本」", "取负号只能用于数字"),
    ("E0404_compare", '函数 f(x: 文本) -> 布尔：\n    返回 x < 1\n',
     "E0404", "运算符「<」不能比较「文本」和「整数」", "两边都是数字、或两边都是文本"),
    ("E0404_member_right", '函数 f(x: 整数) -> 布尔：\n    返回 x 在 1\n',
     "E0404", "「在」的右边要能装东西", "用于列表、字典、集合、文本"),
    ("E0404_member_left", '函数 f(x: 整数) -> 布尔：\n    返回 x 在 "abc"\n',
     "E0404", "「在」的左边要求是「文本」", "两边都必须是文本"),
    ("E0404_subscript", '函数 f(x: 整数)：\n    返回 x[0]\n',
     "E0404", "「整数」不能用下标访问", "下标只能用于 列表 / 字典 / 文本"),
    ("E0404_length", '函数 f(x: 整数) -> 整数：\n    返回 长度(x)\n',
     "E0404", "「长度」需要列表 / 文本 / 字典 / 集合", "把参数换成列表"),
    ("E0404_callnon", '函数 f(x: 整数) -> 整数：\n    返回 x(1)\n',
     "E0404", "「整数」不能调用", "只有函数 / 类 / 可调用对象"),
    ("E0405_stdlib", '导入 json\n函数 f(x: 整数) -> 文本：\n    返回 json.转文本(x, 缩进 = "2")\n',
     "E0405", "标准库函数「json.转文本」的参数「缩进」要求是「整数」", "按「json.转文本」的签名"),
]


def test_正例_全部检查点通过且三执行器一致(tmp_path: Path):
    f = _写(tmp_path, "正例.jsh", GOOD)
    py = _py("源码静态检查", str(f), "--类型检查", "--json")
    rs = _rs("源码静态检查", str(f), "--类型检查", "--json")
    assert py[0] == 0 and rs[0] == 0, (py, rs)
    assert py == rs, "两宿主正例输出不一致"
    data = json.loads(py[1].decode("utf-8"))
    assert data["ok"] is True and data["issues"] == [], data

    # 运行期语义不变：三执行器逐字节一致
    out_tree = _tree(GOOD)
    out_pvm = _pvm(GOOD)
    rc, out_rs, err_rs = _rs(str(f))
    assert rc == 0, err_rs
    assert out_tree == out_pvm == out_rs.decode("utf-8")
    assert out_tree.splitlines()[0] == "10"
    assert out_tree.splitlines()[1] == "80.0"


def test_错误样本库每个检查点命中且两宿主同输出(tmp_path: Path):
    for name, src, code, msg_part, hint_part in ERROR_CASES:
        f = _写(tmp_path, f"{name}.jsh", src)
        py = _py("源码静态检查", str(f), "--类型检查", "--json")
        rs = _rs("源码静态检查", str(f), "--类型检查", "--json")
        assert py == rs, f"{name}：两宿主输出不一致\n{py}\n{rs}"
        assert py[0] == 1, f"{name}：应退码 1，得到 {py[0]}"
        data = json.loads(py[1].decode("utf-8"))
        hits = [i for i in data["issues"] if i["code"] == code]
        assert hits, f"{name}：没命中 {code}，得到 {data}"
        hit = hits[0]
        assert msg_part in hit["message"], f"{name}：消息不对 {hit}"
        assert hint_part in hit["hint"], f"{name}：提示不可操作 {hit}"
        assert hit["line"] >= 1 and hit["col"] >= 1
        # 文本输出同形（含路径/行列/提示）
        py_t = _py("源码静态检查", str(f), "--类型检查")
        rs_t = _rs("源码静态检查", str(f), "--类型检查")
        assert py_t == rs_t, f"{name}：文本输出不一致"
        assert f"{code}：" in py_t[1].decode("utf-8")
        assert "提示：" in py_t[1].decode("utf-8")


def test_默认关闭与既有行为零影响(tmp_path: Path):
    f = _写(tmp_path, "坏.jsh",
            '函数 f(x: 整数) -> 整数：\n    返回 "a"\n打印(f("b"))\n')
    # 不开 --类型检查：静态检查不报 E04xx；直接运行照旧报运行期 E2002
    py0 = _py("源码静态检查", str(f), "--json")
    rs0 = _rs("源码静态检查", str(f), "--json")
    assert py0 == rs0
    codes0 = [i["code"] for i in json.loads(py0[1].decode("utf-8"))["issues"]]
    assert not [c for c in codes0 if c.startswith("E04")], codes0
    rc, out, err = _rs(str(f))
    assert rc == 1 and "E2002" in err.decode("utf-8")
    # `--check` 不开类型检查也照旧通过（编译层能过）
    rc2, _, _ = _rs(str(f), "--check")
    assert rc2 == 0
    # conformance/三执行器语义零变化：语料数仍 226
    import tools.conformance as C
    assert len([r for _c, r in C.collect_corpus()]) == 226


def test_直接检查与json_errors两宿主一致(tmp_path: Path):
    f = _写(tmp_path, "坏.jsh",
            '函数 f(x: 整数) -> 整数：\n    返回 "a"\n打印(f("b"))\n')
    # `--check --类型检查 --json-errors`：两边 stdout / stderr / 退出码逐字节同
    for args in (["--check", "--类型检查", "--json-errors"],
                 ["--类型检查", "--json-errors"],
                 ["--check", "--类型检查"]):
        py = _py(str(f), *args)
        rs = _rs(str(f), *args)
        assert py == rs, f"{args} 不一致\nPY={py}\nRS={rs}"
        assert py[0] == 1
    rc, out, err = _rs(str(f), "--类型检查", "--json-errors")
    data = json.loads(err.decode("utf-8").strip().splitlines()[-1])
    assert data["ok"] is False and data["errors"]
    e = data["errors"][0]
    for key in ("code", "title", "message", "line", "col", "hint", "name"):
        assert key in e, e
    assert e["code"].startswith("E04") and e["title"]
    # 干净文件：`--类型检查` 直接跑照常运行
    ok = _写(tmp_path, "好.jsh", '函数 f(x: 整数) -> 整数：\n    返回 x + 1\n打印(f(2))\n')
    py_ok = _py(str(ok), "--类型检查")
    rs_ok = _rs(str(ok), "--类型检查")
    assert py_ok == rs_ok and py_ok[0] == 0 and py_ok[1] == b"3\n"


def test_仓库现有语料零E04误报():
    targets = ["tests/cases", "examples", "oracle/jishi/stdlib-jishi", "selfhost"]
    py = _py("源码静态检查", *targets, "--类型检查", "--json")
    rs = _rs("源码静态检查", *targets, "--类型检查", "--json")
    assert py == rs, "两宿主在真实语料上的 --json 输出不一致"
    data = json.loads(py[1].decode("utf-8"))
    bad = [x for x in data["issues"] if x["code"].startswith("E04")]
    assert not bad, f"在现有语料上报了 E04xx：{bad[:5]}"


def test_错误表语言卡与签名类型表同步():
    # 错误码进错误表（两宿主可查、带三段说明）
    for code, title in (("E0401", "参数类型不符"), ("E0402", "返回值类型不符"),
                        ("E0403", "字段或方法类型不符"), ("E0404", "操作数类型不符"),
                        ("E0405", "标准库参数类型不符")):
        py = _py("错误", code)
        rs = _rs("错误", code)
        assert py == rs and py[0] == 0, code
        out = py[1].decode("utf-8")
        assert f"{code}  {title}" in out
        for sec in ("什么意思", "常见成因", "怎么改"):
            assert sec in out, (code, sec)
    # --lang-spec 的 error_codes 两宿主含新码
    for r in (_py("--lang-spec"), _rs("--lang-spec")):
        spec = json.loads(r[1].decode("utf-8"))
        codes = {e["code"]: e for e in spec["error_codes"]}
        for c in ("E0401", "E0402", "E0403", "E0404", "E0405"):
            assert c in codes, c
    # 类型表与签名缓存同源、函数名来自同一批标准库函数
    from oracle.jishi import ai
    assert ai.读类型表() == ai._类型表_现算()
    types = ai.读类型表()
    api = {m["module"]: {f["name"] for f in m["functions"]} for m in ai.读签名表()}
    assert sum(len(v) for v in types.values()) >= 400
    for mod, funcs in types.items():
        assert mod in api, f"类型表模块不在签名表：{mod}"
        for fn in funcs:
            assert fn in api[mod], f"类型表函数不在签名表：{mod}.{fn}"
    # 生成物（Rust 侧类型签名表）与源码同步
    r = _跑([sys.executable, "tools/gen_stdlib_sigs.py", "--check"])
    assert r[0] == 0, r[2].decode("utf-8", "replace")
    # 语言卡含 M369 说明
    card = _py("--ai-card")[1].decode("utf-8")
    assert "--类型检查" in card and "M369" in card


@无宿主
def test_自举前端明确报该模式不支持(tmp_path: Path):
    f = _写(tmp_path, "好.jsh", "打印(1)\n")
    py = _py(str(f), "--前端", "自举", "--类型检查")
    rs = _rs(str(f), "--前端", "自举", "--类型检查")
    assert py == rs, (py, rs)
    assert py[0] == 2
    err = py[2].decode("utf-8")
    assert "该模式不支持" in err and "--类型检查" in err
    assert "自举前端" in err


@无宿主
@无后端
def test_AOT标注提示_守卫回退与旧基线不变(tmp_path: Path):
    ann = (
        "函数 加(甲: 整数, 乙: 整数) -> 整数：\n"
        "    令 和 = 0\n"
        "    令 i = 0\n"
        "    当 i < 甲：\n"
        "        和 = 和 + i + 乙\n"
        "        i = i + 1\n"
        "    返回 和\n"
        "打印(加(100, 3))\n"
    )
    _写(tmp_path, "ann.jsh", ann)
    rc, out, err = _跑([EXE, "编译", str(tmp_path / "ann.jsh"),
                        "--输出", str(tmp_path / "ann.jaot")])
    assert rc == 0, err
    b = (tmp_path / "ann.jaot").read_bytes()
    ver, flags = struct.unpack_from("<HH", b, 4)
    assert (ver, flags) == (1, 0x0200), (ver, hex(flags))
    p = b[16:-32]
    pos = 0
    tags = []
    while pos < len(p):
        tag = p[pos]
        ln = struct.unpack_from("<I", p, pos + 2)[0]
        tags.append(tag)
        pos += 6 + ln
    assert tags == [1, 2, 3, 4, 5, 6, 7], tags
    # 正确调用：AOT 与解释器输出一致
    r_plain = _跑([EXE, str(tmp_path / "ann.jsh")])
    r_aot = _跑([EXE, "--aot", str(tmp_path / "ann.jaot"), str(tmp_path / "ann.jsh")])
    assert r_aot == r_plain and r_plain[0] == 0 and r_plain[1] == b"5250\n"

    # 错误类型：守卫失败 → 回落解释器；输出/报错/退出码与不带 AOT 相同，且不是「产物不可用」
    bad = ann.replace("打印(加(100, 3))", "打印(加(2.5, 3))")
    _写(tmp_path, "bad.jsh", bad)
    rc, _, err = _跑([EXE, "编译", str(tmp_path / "bad.jsh"),
                      "--输出", str(tmp_path / "bad.jaot")])
    assert rc == 0, err
    p_plain = _跑([EXE, str(tmp_path / "bad.jsh")])
    p_aot = _跑([EXE, "--aot", str(tmp_path / "bad.jaot"), str(tmp_path / "bad.jsh")])
    assert p_plain[0] == p_aot[0] == 1
    assert p_plain[1] == p_aot[1] and p_plain[2] == p_aot[2]
    assert "E2002" in p_aot[2].decode("utf-8")
    assert "AOT 产物不可用" not in p_aot[2].decode("utf-8")
    # 调试模式下能看到去优化事件（证明真的走了数值特化 + 守卫失败）
    p_dbg = _跑([EXE, "--aot", str(tmp_path / "bad.jaot"), str(tmp_path / "bad.jsh")],
                {"JISHI_JIT": "调试"})
    assert "aot 数值特化 去优化" in p_dbg[2].decode("utf-8")

    # 未标注 / 非数值标注：仍是基线产物（flags=0、六段）
    _写(tmp_path, "plain.jsh", "函数 加(甲, 乙)：\n    返回 甲 + 乙\n打印(加(2, 3))\n")
    _写(tmp_path, "textann.jsh",
        '函数 加(甲: 整数, 乙: 整数) -> 文本：\n    返回 "x"\n打印(加(2, 3))\n')
    for name in ("plain", "textann"):
        rc, _, err = _跑([EXE, "编译", str(tmp_path / f"{name}.jsh"),
                          "--输出", str(tmp_path / f"{name}.jaot")])
        assert rc == 0, err
        bb = (tmp_path / f"{name}.jaot").read_bytes()
        v, f = struct.unpack_from("<HH", bb, 4)
        assert (v, f) == (1, 0), (name, hex(f))
        pp = bb[16:-32]
        pos = 0
        ts = []
        while pos < len(pp):
            tag = pp[pos]
            ln = struct.unpack_from("<I", pp, pos + 2)[0]
            ts.append(tag)
            pos += 6 + ln
        assert ts == [1, 2, 3, 4, 5, 6], (name, ts)


def test_文档与规格同步():
    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    i = spec.index("## 7.9 类型标注")
    sec = spec[i:i + 3500]
    assert "--类型检查" in sec
    assert "默认仍只作文档" in sec
    for c in ("E0401", "E0402", "E0403", "E0404", "E0405"):
        assert c in sec, c
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D226" in dd and "M369" in dd
    d226 = dd.split("## D226", 1)[1]
    for word in ("--类型检查", "E0401", "E0405", "0x0200", "test_m369_typecheck.py",
                 "M370"):
        assert word in d226, word
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M369 ✅ 已交付" in plan and "**v58（" in plan
    ea = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "0x0200" in ea and "标注" in ea
    for name in ("CHANGELOG.md", "README.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "M369" in text and "--类型检查" in text, name
