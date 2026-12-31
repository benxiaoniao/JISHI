# -*- coding: utf-8 -*-
"""M371 · 语义缺陷与「静默错误」治理（E 段首站，无语法变更）。

判据照 `docs/路径图-0.4.x.md` §30.1 与 D228：
1. `文件.原子写` 收字节/文本；错类型（整数/列表/…）明确 E2002，绝不静默字符串化；
   `写文本` / `追加文本` / `写行` / `追加行们` 拒绝字节（同族复核）；两宿主逐字节一致。
2. `尝试` 内 `中断 / 继续 / 返回`：根因是窥孔融合的跳转重映射漏了 `CHECK_SIGNAL`
   （又把 `LOOP_SETUP` 的局部槽号误当跳转）—— 三前端同修；两 VM 也不再让
   无 `最终` 的 try 处理器拦截循环信号。三执行器 + 三前端逐字一致，含 `进程.启动` 场景。
3. 静态检查：`call.discard` 覆盖列表/字典/集合「返回新容器」方法（warning，不挡 CI）；
   遮蔽内建给可操作修法（`内建.名字(…)` / 改名 / 别名导入），语言卡列全不可遮蔽内建；
   模块级先用后定义 `--check` 与静态检查/运行期同码同位置（Rust `--check` 补齐）。
4. `表格.读字典表格` 空单元格/短行缺列补空串 `""`（两宿主同；表头每列都有键）。
5. 卡面/规格勘误：`精确(…).舍入` 与 `数学.四舍五入`；`排序按比较` 必须返回数；
   `文本.是数字` 与实现对齐；`路径.列出`（没有 `路径.列出目录`）；`时间.睡眠` 单位秒。
6. 自举种子重冻 + AOT 缓存绑定新种子；文档 D228/路径图 v60/CHANGELOG/README/AGENTS 同步。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(),
                           reason="没有 Rust 宿主（先 cd rust && cargo build --release）")

_清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK",
    "JISHI_FEEDBACK_OUT", "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC",
    "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG", "JISHI_HOME", "JISHI_JIT_DUMP",
    "JISHI_SELFHOST_SEED", "JISHI_SELFHOST_AOT", "JISHI_FRONTEND",
)


def _env() -> dict:
    e = dict(os.environ)
    for k in _清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    return e


def _跑(args: list, timeout: int = 120):
    r = subprocess.run([str(x) for x in args], cwd=str(ROOT), env=_env(),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _py(*args):
    return _跑([sys.executable, "-m", "oracle.jishi.cli", *args])


def _rs(*args):
    return _跑([EXE, *args])


def _写(tmp_path: Path, name: str, src: str) -> Path:
    p = tmp_path / name
    p.write_text(src, encoding="utf-8", newline="\n")
    return p


def _树跑(src: str):
    from oracle.jishi.errors import JishiError
    from oracle.jishi.interpreter import Interpreter
    from oracle.jishi.parser import parse_source

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            Interpreter(filename="t").run(parse_source(src, "t"))
        return ("ok", buf.getvalue())
    except JishiError as e:
        return ("err", e.code, e.message, e.hint or "", e.line, e.col)


def _虚机跑(src: str):
    from oracle.jishi import vm as vm_mod
    from oracle.jishi.compiler import compile_source
    from oracle.jishi.errors import JishiError

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            vm_mod.VM(compile_source(src, "t"), "t").run()
        return ("ok", buf.getvalue())
    except JishiError as e:
        return ("err", e.code, e.message, e.hint or "", e.line, e.col)


def _rust_json_错(path: Path):
    rc, out, err = _rs(path, "--json-errors")
    assert rc != 0
    lines = [x for x in err.decode("utf-8").splitlines() if x.strip()]
    data = json.loads(lines[-1])
    return data["errors"][0]


# ---------------------------------------------------------------------------
# 一、文件.原子写 收字节 + 文本写族拒绝字节
# ---------------------------------------------------------------------------


@无宿主
def test_原子写收字节且文本写族拒绝静默字符串化(tmp_path: Path):
    target = tmp_path / "输出.bin"
    src = (
        '导入 文件\n导入 编码\n'
        f'令 p = {str(target)!r}\n'
        '令 数据 = 编码.十六进制解码("89504E470D0A1A0A")\n'
        '文件.原子写(p, 数据)\n'
        '令 回 = 文件.读字节(p)\n'
        '打印(类型(回), 长度(回), 编码.十六进制编码(回))\n'
        '文件.原子写(p, "你好")\n'
        '打印(文件.读文本(p))\n'
    )
    f = _写(tmp_path, "原子写字节.jsh", src)
    py = _py(f)
    rs = _rs(f)
    assert py == rs, (py, rs)
    assert py[0] == 0
    assert py[1].decode("utf-8") == "字节 8 89504e470d0a1a0a\n你好\n", py[1]

    # 错类型：原子写只收文本/字节；文本写族拒绝字节/非文本 —— 绝不静默写坏
    before = target.read_bytes()
    bad = {
        "atom_int": ('文件.原子写(p, 123)\n', "E2002", "「原子写」的内容要文本或字节"),
        "atom_list": ('文件.原子写(p, [1, 2])\n', "E2002", "「原子写」的内容要文本或字节"),
        "write_text_bytes": ('文件.写文本(p, 文件.读字节(p))\n', "E2002", "「写文本」要文本"),
        "append_text_bytes": ('文件.追加文本(p, 文件.读字节(p))\n', "E2002", "「追加文本」要文本"),
        "write_text_int": ('文件.写文本(p, 123)\n', "E2002", "「写文本」要文本"),
        "write_lines_bytes": ('文件.写行(p, [文件.读字节(p)])\n', "E2002", "「写行」的每一行不能是字节"),
        "write_lines_list_bytes": ('文件.写行(p, 文件.读字节(p))\n', "E2002", "「写行」要列表"),
        "append_lines_bytes": ('文件.追加行们(p, [文件.读字节(p)])\n', "E2002", "「追加行们」的每一行不能是字节"),
        "write_bytes_text": ('文件.写字节(p, "文本")\n', "E2007", "「写字节」要传字节"),
    }
    for name, (line, code, msg) in bad.items():
        s = f'导入 文件\n令 p = {str(target)!r}\n{line}'
        fb = _写(tmp_path, f"{name}.jsh", s)
        py_b = _py(fb, "--json-errors")
        rs_b = _rs(fb, "--json-errors")
        assert py_b == rs_b, f"{name} 两宿主不一致\npy={py_b}\nrs={rs_b}"
        assert py_b[0] == 1, (name, py_b)
        e = _rust_json_错(fb)
        assert e["code"] == code and msg in e["message"], (name, e)
        # 错类型绝不能改到目标文件
        assert target.read_bytes() == before, f"{name} 竟然写动了目标文件"

    # 原子写错类型不能创建目标或留下目录（先校验再落盘）
    missing = tmp_path / "不该出现" / "x.bin"
    fm = _写(tmp_path, "原子写错类型不建目录.jsh",
             f'导入 文件\n文件.原子写({str(missing)!r}, 123)\n')
    assert _rs(fm, "--json-errors")[0] == 1
    assert not missing.exists() and not missing.parent.exists()


@无宿主
def test_原子写字节不被类型检查误报(tmp_path: Path):
    data = tmp_path / "a.bin"
    data.write_bytes(b"\x89PNG")
    src = (
        '导入 文件\n'
        f'令 p = {str(data)!r}\n'
        '文件.原子写(p, 文件.读字节(p))\n'
        '文件.原子写(p, "文本")\n'
    )
    f = _写(tmp_path, "原子写类型检查.jsh", src)
    # 只检查不运行；`原子写` 的内容没写文本标注（收文本/字节），--类型检查 不该误报
    py = _py(f, "--check", "--类型检查")
    rs = _rs(f, "--check", "--类型检查")
    assert py == rs and py[0] == 0, (py, rs)
    assert b"E04" not in py[1] + py[2]


# ---------------------------------------------------------------------------
# 二、尝试 内 中断 / 继续 / 返回（三执行器 + 三前端）
# ---------------------------------------------------------------------------


_TRY_BREAK_OK = '''函数 找():
    令 轮 = 0
    当 轮 < 5：
        尝试：
            轮 = 轮 + 1
            如果 轮 == 2：
                中断
        捕获 异常 为 e：
            打印("错", e)
        打印("轮后", 轮)
    返回 轮
打印(找())
'''

_TRY_FINALLY_OK = '''函数 f():
    令 日志 = []
    令 i = 0
    当 i < 5：
        i = i + 1
        尝试：
            如果 i == 2：
                继续
            如果 i == 4：
                中断
            日志.追加("体" + 文本(i))
        捕获 异常 为 e：
            日志.追加("错")
        最终：
            日志.追加("终" + 文本(i))
        日志.追加("后" + 文本(i))
    返回 日志
打印(f())
'''

_TRY_RETURN_OK = '''函数 f():
    令 日志 = []
    当 真：
        尝试：
            日志.追加("体")
            返回 日志
        最终：
            日志.追加("终")
打印(f())
'''

_TRY_PROC_OK = '''导入 进程
函数 找():
    令 轮 = 0
    当 轮 < 2：
        轮 = 轮 + 1
        令 h = 进程.启动(进程.可执行文件(), ["--version"], {"合并错误": 真})
        尝试：
            令 行 = 进程.读行(h, 5)
            进程.等待(h)
            如果 行 != 空：
                中断
        捕获 异常 为 e：
            打印("错", e.消息)
        最终：
            打印("终", 轮)
    返回 轮
打印(找())
'''


@无宿主
def test_尝试内中断继续返回三执行器与三前端一致(tmp_path: Path):
    expect = {
        _TRY_BREAK_OK: "轮后 1\n2\n",
        _TRY_FINALLY_OK: "['体1', '终1', '后1', '终2', '体3', '终3', '后3', '终4']\n",
        _TRY_RETURN_OK: "['体', '终']\n",
        _TRY_PROC_OK: "终 1\n1\n",
    }
    for i, (src, want) in enumerate(expect.items()):
        f = _写(tmp_path, f"尝试控制_{i}.jsh", src)
        t = _树跑(src)
        v = _虚机跑(src)
        r = _rs(f)
        assert t == ("ok", want), (i, t)
        assert v == ("ok", want), (i, v)
        assert r[0] == 0 and r[1].decode("utf-8") == want, (i, r)
        # 自举前端运行同一份（Rust 宿主：默认 rust 前端 vs 自举前端）
        sh = _rs(f, "--前端", "自举")
        assert sh == r, (i, sh, r)
        # 自举前端字节码必须与 Python / Rust 前端逐字节相同
        if i == 1:
            pyj = _py(f, "--dump-bytecode")
            rsj = _rs(f, "--dump-bytecode")
            shj = _rs(f, "--前端", "自举", "--dump-bytecode")
            assert pyj == rsj == shj, (i, len(pyj[1]), len(rsj[1]), len(shj[1]))


# ---------------------------------------------------------------------------
# 三、静态检查：丢弃返回值 / 遮蔽内建 / 先用后定义
# ---------------------------------------------------------------------------


@无宿主
def test_静态检查丢弃新容器返回值警告不挡CI(tmp_path: Path):
    src = (
        '函数 f():\n'
        '    令 甲 = [1, 2]\n'
        '    甲.切片(0, 1)\n'
        '    令 乙 = {"a": 1}\n'
        '    乙.合并({"b": 2})\n'
        '    令 丙 = 集合([1])\n'
        '    丙.并集(集合([2]))\n'
        '    甲.映射(函数(x)：x)\n'
        '    返回 [甲, 乙, 丙]\n'
        '打印(f())\n'
    )
    f = _写(tmp_path, "丢弃返回值.jsh", src)
    py = _py("源码静态检查", f, "--json")
    rs = _rs("源码静态检查", f, "--json")
    assert py == rs and py[0] == 0, (py, rs)      # 只有警告 ⇒ 默认退 0（不挡 CI）
    data = json.loads(py[1].decode("utf-8"))
    warns = [x for x in data["issues"] if x["code"] == "call.discard"]
    assert len(warns) == 4, warns
    assert all(x["level"] == "warning" for x in warns)
    assert [x["name"] for x in warns] == ["切片", "合并", "并集", "映射"]
    assert "新列表" in warns[0]["message"] and "新字典" in warns[1]["message"]
    assert "新集合" in warns[2]["message"]
    # --严格警告 才把警告当失败
    assert _py("源码静态检查", f, "--严格警告")[0] == 1
    assert _rs("源码静态检查", f, "--严格警告")[0] == 1
    # 直接 --check 只编译，不被警告挡住
    assert _py(f, "--check")[0] == 0 and _rs(f, "--check")[0] == 0


@无宿主
def test_遮蔽内建提示可操作且卡面名单完整():
    src = "令 类型 = 1\n打印(内建.类型(1))\n"
    f = _写(Path(__import__("tempfile").gettempdir()), f"_m371_shadow_{os.getpid()}.jsh", src)
    try:
        py = _py("源码静态检查", f, "--json")
        rs = _rs("源码静态检查", f, "--json")
        assert py == rs, (py, rs)
        data = json.loads(py[1].decode("utf-8"))
        hit = [x for x in data["issues"] if x["code"] == "name.shadow"]
        assert hit and hit[0]["level"] == "warning"
        assert "内建.类型" in hit[0]["hint"] and "换个名字" in hit[0]["hint"]
    finally:
        f.unlink(missing_ok=True)

    # 运行期可用 `内建.类型(…)` 绕过遮蔽；三执行器一致
    assert _树跑(src) == _虚机跑(src) == ("ok", "整数\n")

    # 卡面列全不可遮蔽内建（所有公开内建 + 异常类型都在卡里），两宿主卡逐字节同
    pcard, rcard = _py("--ai-card"), _rs("--ai-card")
    assert pcard == rcard
    card = pcard[1].decode("utf-8")
    from oracle.jishi.ai import build_lang_spec
    spec = build_lang_spec()
    missing = [b["name"] for b in spec["builtins"] if b["name"] not in card]
    missing += [e for e in spec["exceptions"] if e not in card]
    assert not missing, f"语言卡缺不可遮蔽名单：{missing}"
    assert "不能遮蔽的名字" in card and "内建.名字" in card


@无宿主
def test_先用后定义静态check与运行同一套名字解析(tmp_path: Path):
    src = (
        '如果 真：\n'
        '    处理()\n'
        '函数 处理()：\n'
        '    打印("甲")\n'
    )
    f = _写(tmp_path, "先用后定义.jsh", src)
    st_py = _py("源码静态检查", f, "--json")
    st_rs = _rs("源码静态检查", f, "--json")
    assert st_py == st_rs and st_py[0] == 1
    issue = json.loads(st_py[1].decode("utf-8"))["issues"][0]
    assert issue["code"] == "E0301" and issue["line"] == 2 and issue["col"] == 5
    assert "不会提升" in issue["hint"]

    # --check 两宿主同样抓住（以前 Rust --check 退 0）
    chk_py = _py(f, "--check", "--json-errors")
    chk_rs = _rs(f, "--check", "--json-errors")
    assert chk_py == chk_rs and chk_py[0] == 1, (chk_py, chk_rs)
    e = json.loads(chk_py[1].decode("utf-8"))["errors"][0]
    assert e["code"] == "E0301" and (e["line"], e["col"]) == (2, 5)

    # 运行期同码同位置（文本渲染）
    run_py = _py(f)
    run_rs = _rs(f)
    assert run_py == run_rs and run_py[0] == 1
    assert "E0301" in run_py[2].decode("utf-8")
    assert "先用后定义.jsh:2:5" in run_py[2].decode("utf-8")


# ---------------------------------------------------------------------------
# 四、CSV 空单元格键补齐（B6）
# ---------------------------------------------------------------------------


@无宿主
def test_表格读字典表格空单元格补空串键两宿主一致(tmp_path: Path):
    csv_path = tmp_path / "表.csv"
    csv_path.write_text(
        "组,数,备注\r\n甲,1,\r\n乙\r\n丙,,\r\n\"\",5,好\r\n",
        encoding="utf-8", newline="",
    )
    src = (
        '导入 表格\n'
        f'令 路径 = {str(csv_path)!r}\n'
        '令 行们 = 表格.读字典表格(路径)\n'
        '遍历 r 在 行们：\n'
        '    打印(r.包含("组"), r.包含("数"), r.包含("备注"), r["组"], r["数"], r["备注"])\n'
    )
    f = _写(tmp_path, "读表空值.jsh", src)
    py = _py(f)
    rs = _rs(f)
    assert py == rs and py[0] == 0, (py, rs)
    lines = py[1].decode("utf-8").splitlines()
    assert len(lines) == 4, lines
    for ln in lines:
        assert ln.startswith("真 真 真 "), ln      # 表头每列都有键
    # 空单元格是空串 `""`（不是缺键/空值）；短行缺的列也补 ""
    assert lines[0].endswith("' '1' ''") or lines[0].endswith("甲 1 "), lines[0]
    assert "乙  " in lines[1]
    assert "丙  " in lines[2]


# ---------------------------------------------------------------------------
# 五、卡面 / 规格勘误项
# ---------------------------------------------------------------------------


@无宿主
def test_卡面勘误与文本是数字对齐():
    pcard, rcard = _py("--ai-card"), _rs("--ai-card")
    assert pcard == rcard
    card = pcard[1].decode("utf-8")
    for 词 in ("普通数字/小数没有 `.舍入`", "数学.四舍五入(x, 位数)",
               "**比较函数必须返回数**", "返回 真/假 会报 E2002",
               "单位是秒，不是毫秒", "**没有** `路径.列出目录`"):
        assert 词 in card, f"卡面缺：{词}"

    # 文本.是数字：两宿主/树遍历一致（含空串、全角数字、上标数字等）
    src = (
        '导入 文本\n'
        '遍历 s 在 ["123", "", "１２３", "²", "一", "12.3", " 12", "12 "]:\n'
        '    打印(文本.是数字(s))\n'
    )
    f = _写(Path(__import__("tempfile").gettempdir()),
            f"_m371_digit_{os.getpid()}.jsh", src)
    try:
        py = _py(f)
        rs = _rs(f)
        assert py == rs and py[0] == 0, (py, rs)
        assert py[1].decode("utf-8") == "真\n假\n真\n真\n假\n假\n假\n假\n"
        assert _树跑(src) == _虚机跑(src) == ("ok", py[1].decode("utf-8"))
    finally:
        f.unlink(missing_ok=True)

    # 路径.列出 真名可用；路径.列出目录 明确报错并指路（不静默/不造假别名）
    f2 = _写(Path(__import__("tempfile").gettempdir()),
             f"_m371_path_{os.getpid()}.jsh",
             '导入 路径\n打印(类型(路径.列出(".")))\n')
    try:
        assert _py(f2)[0] == 0 and _rs(f2)[0] == 0
        assert _py(f2)[1] == _rs(f2)[1]
    finally:
        f2.unlink(missing_ok=True)
    f3 = _写(Path(__import__("tempfile").gettempdir()),
             f"_m371_path2_{os.getpid()}.jsh",
             '导入 路径\n路径.列出目录(".")\n')
    try:
        a, b = _py(f3), _rs(f3)
        assert a == b and a[0] == 1
        assert "列出目录" in a[2].decode("utf-8")
    finally:
        f3.unlink(missing_ok=True)

    # 精确(…).舍入 与 数学.四舍五入 口径（普通数字没有 .舍入）
    assert _树跑('导入 数学\n打印(精确("2.5").舍入(0), 数学.四舍五入(2.5, 0))\n') == \
        ("ok", "3 3\n")
    f4 = _写(Path(__import__("tempfile").gettempdir()),
             f"_m371_round_{os.getpid()}.jsh", "令 x = 2.5\n打印(x.舍入(0))\n")
    try:
        a, b = _py(f4), _rs(f4)
        assert a[0] == b[0] == 1
        for out in (a[2], b[2]):
            assert "「小数」没有属性「舍入」" in out.decode("utf-8")
        # 普通小数没有 .舍入（提示/细节在两宿主措辞可不同；卡面已定向到 数学.四舍五入）
        assert "数学.四舍五入" in card
    finally:
        f4.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 六、文档与种子同步
# ---------------------------------------------------------------------------


def test_文档与种子同步():
    seed = ROOT / "selfhost" / "固定种子" / "编译.jbc"
    raw = seed.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    assert len(raw) == 1533430 and sha == (
        "476c1fcf90557987062f7d7d97d39fd05a9dabd24df861df482545be7e971191")
    assert (ROOT / "selfhost" / "固定种子" / "编译.jaot").is_file()

    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D228" in dd and "M371" in dd
    d228 = dd.split("## D228", 1)[1]
    for 词 in ("M371", "原子写", "CHECK_SIGNAL", "LOOP_SETUP", "name.shadow",
               "读字典表格", "test_m371_silent_errors.py", "476c1fcf", "M372"):
        assert 词 in d228, f"D228 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M371 ✅" in plan and "**v60（" in plan and "476c1fcf" in plan
    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("原子写", "字节", "内建.类型", "读字典表格", "数学.四舍五入"):
        assert 词 in spec, f"语言规格缺：{词}"
    for name in ("CHANGELOG.md", "README.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "M371" in text and "476c1fcf" in text, name
    # conformance 计数不变（226）；种子 S1==S2==S3 由固定点判据另盯
    import tools.conformance as C
    assert len([r for _cat, r in C.collect_corpus()]) == 226
