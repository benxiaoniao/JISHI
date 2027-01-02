# -*- coding: utf-8 -*-
"""M370 · 真实缺口补丁包（工具行为 / 诊断文案 / 参数绑定；无语法变更）。

逐条复现并钉住的缺口（来源：M321 格式化器绕道、M365 CLI 差异、M349–M369 自举与
真实项目反馈，均在 D227 记账）：

1. `源码静态检查` 对不存在的路径静默全绿（CI 形同虚设）→ 两宿主报 `check.read` 错；
2. Rust `--dump-bytecode` / `--sandbox` / `--json-result` 的编译期 E0301 提示少了
   「文件里定义过的名字」一行（与 Python / 直接运行不一致）→ 补齐；
3. 格式化器在 `正则.匹配(` 这类「`.` 后关键字方法名」的括号前多打空格 → 两宿主紧贴；
4. Rust 类构造不支持命名参数（Python 宿主支持）→ 补齐；Python 构造参数错报
   `<输入>` 而非真实文件名 → 补上；
5. Python 宿主的命名参数错误漏英文（`_BoundMethod.__call__() got an unexpected
   keyword argument` / `_b_range()…` / `转文本() got multiple values…`）→ 与 Rust
   同句中文；内建/内建方法/标准库未知/重复/跳过中间可选参数全部对齐；
6. Rust 子命令 `--help` 被当路径/文件名/进 REPL → 四个子命令正常打印用法退 0；
7. 文档同步（语言规格 §7、§12；工具链 B4；D227；路径图 v59；CHANGELOG/README/AGENTS）。

未做并写清理由：重复关键字名（`f(x=1, x=2)`）在 Python 前端 AST→kwargs 字典时
合并（两宿主用户函数都是后者覆盖），Rust 标准库映射另报「参数被给了两次」；
要彻底统一需改 Python 侧调用协议传成对列表，收益极小、影响面大，保留现状并记账。
"""

from __future__ import annotations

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
    """树遍历执行器：返回 ('ok', 输出) 或 ('err', dict)。"""
    from oracle.jishi.errors import JishiError
    from oracle.jishi.interpreter import Interpreter
    from oracle.jishi.parser import parse_source

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            Interpreter(filename="t").run(parse_source(src, "t"))
        return ("ok", buf.getvalue())
    except JishiError as e:
        return ("err", {"code": e.code, "message": e.message,
                        "hint": e.hint or "", "line": e.line, "col": e.col})


def _虚机跑(src: str):
    """Python VM：返回 ('ok', 输出) 或 ('err', dict)。"""
    from oracle.jishi import vm as vm_mod
    from oracle.jishi.compiler import compile_source
    from oracle.jishi.errors import JishiError

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            vm_mod.VM(compile_source(src, "t"), "t").run()
        return ("ok", buf.getvalue())
    except JishiError as e:
        return ("err", {"code": e.code, "message": e.message,
                        "hint": e.hint or "", "line": e.line, "col": e.col})


def _rust_json_错(path: Path):
    rc, out, err = _rs(path, "--json-errors")
    assert rc != 0
    # --json-errors 走 stderr（可能前面有提示行）；取最后一行 JSON
    lines = [x for x in err.decode("utf-8").splitlines() if x.strip()]
    data = json.loads(lines[-1])
    e = data["errors"][0]
    return {"code": e["code"], "message": e["message"],
            "hint": e.get("hint") or "", "line": e["line"], "col": e["col"]}


def _rust_跑(src_path: Path):
    rc, out, err = _rs(src_path)
    if rc == 0:
        return ("ok", out.decode("utf-8"))
    return ("err", _rust_json_错(src_path))


# ---------------------------------------------------------------------------
# 一、静态检查：不存在的路径不再静默全绿
# ---------------------------------------------------------------------------


@无宿主
def test_静态检查不存在路径明确报错且两宿主一致(tmp_path: Path):
    missing = tmp_path / "这里没有这个文件.jsh"
    # 两宿主文本 + JSON + --类型检查 全一致，退码 1
    for extra in ((), ("--json",), ("--类型检查", "--json")):
        py = _py("源码静态检查", str(missing), *extra)
        rs = _rs("源码静态检查", str(missing), *extra)
        assert py == rs, f"{extra} 两宿主不一致\npy={py}\nrs={rs}"
        assert py[0] == 1, (extra, py)
        if "--json" in extra:
            data = json.loads(py[1].decode("utf-8"))
            assert data["ok"] is False and len(data["issues"]) == 1, data
            it = data["issues"][0]
            assert it["code"] == "check.read" and it["level"] == "error", it
            assert "找不到路径" in it["message"] and "这里没有这个文件.jsh" in it["message"]
            assert "检查路径是否写对" in it["hint"]
        else:
            out = py[1].decode("utf-8")
            assert "check.read" in out and "找不到路径" in out
            assert "检查了 1 个路径，没发现问题" not in out

    # 目录存在但没有 .jsh：不算错（空目录照旧绿）；真实文件照旧
    empty = tmp_path / "空目录"
    empty.mkdir()
    assert _py("源码静态检查", str(empty))[0] == 0
    assert _rs("源码静态检查", str(empty))[0] == 0
    ok = _写(tmp_path, "好.jsh", "打印(1)\n")
    py_ok = _py("源码静态检查", str(ok), "--json")
    rs_ok = _rs("源码静态检查", str(ok), "--json")
    assert py_ok == rs_ok and py_ok[0] == 0
    assert json.loads(py_ok[1].decode("utf-8"))["ok"] is True


# ---------------------------------------------------------------------------
# 二、Rust 三种离线/沙箱模式的编译期 E0301 提示与 Python 一致
# ---------------------------------------------------------------------------


@无宿主
def test_Rust三种模式编译提示补齐定义名且与Python一致(tmp_path: Path):
    # 复用仓库既有错误语料（E0301 块作用域）：hint 末尾应有「文件里定义过的名字：和」
    src = ROOT / "tests" / "error_cases" / "82_循环体作用域.jsh"
    py_dump = _py(str(src), "--dump-bytecode")
    rs_dump = _rs(str(src), "--dump-bytecode")
    assert py_dump == rs_dump, (py_dump, rs_dump)
    assert py_dump[0] == 1
    assert "文件里定义过的名字：和" in py_dump[2].decode("utf-8")

    # --sandbox / --json-result：只比 error 对象（duration_ms 天然不同）
    for mode in ("--sandbox", "--json-result"):
        py_r = _py(str(src), mode)
        rs_r = _rs(str(src), mode)
        py_j = json.loads(py_r[1].decode("utf-8"))
        rs_j = json.loads(rs_r[1].decode("utf-8"))
        assert py_j["ok"] is False and rs_j["ok"] is False
        assert py_j["error"] == rs_j["error"], (mode, py_j["error"], rs_j["error"])
        assert "文件里定义过的名字：和" in rs_j["error"]["hint"]


# ---------------------------------------------------------------------------
# 三、格式化器：`.` 后关键字方法名的括号紧贴（两宿主）
# ---------------------------------------------------------------------------


@无宿主
def test_格式化点后关键字方法括号紧贴且两宿主一致(tmp_path: Path):
    src = ('导入 正则\n'
           '令 甲 = 正则.匹配 ("a", "a")\n'
           '打印(甲)\n')
    f = _写(tmp_path, "关键字方法.jsh", src)
    expected = ('导入 正则\n'
                '令 甲 = 正则.匹配("a", "a")\n'
                '打印(甲)\n')
    py = _py("格式化", str(f))
    rs = _rs("格式化", str(f))
    assert py[0] == 0 and rs[0] == 0
    assert py[1].decode("utf-8") == expected, py
    assert rs[1].decode("utf-8") == expected, rs
    # --check：带空格的未格式化退 1；格式化后一致且 --check 过
    assert _py("格式化", "--check", str(f))[0] == 1
    assert _rs("格式化", "--check", str(f))[0] == 1
    _写(tmp_path, "关键字方法.jsh", expected)
    assert _py("格式化", "--check", str(f))[0] == 0
    assert _rs("格式化", "--check", str(f))[0] == 0
    # 幂等：再格式化一次不变；且语义/token 不变（树遍历照跑）
    assert _py("格式化", str(f))[1] == rs[1]
    assert _树跑(expected)[0] == "ok" and _树跑(src)[0] == "ok"
    assert _树跑(expected)[1] == _树跑(src)[1]


# ---------------------------------------------------------------------------
# 四、类构造命名参数（Rust 补齐）+ Python 构造错误真实文件名
# ---------------------------------------------------------------------------


@无宿主
def test_类构造命名参数三执行器与两宿主一致(tmp_path: Path):
    good = ('类 甲：\n'
            '    函数 初始化(自身, x, y = 2)：\n'
            '        自身.x = x\n'
            '        自身.y = y\n'
            '令 a = 甲(x = 1, y = 5)\n'
            '令 b = 甲(3, y = 4)\n'
            '打印(a.x, a.y, b.x, b.y)\n')
    fg = _写(tmp_path, "类构造_好.jsh", good)
    assert _树跑(good) == ("ok", "1 5 3 4\n")
    assert _虚机跑(good) == ("ok", "1 5 3 4\n")
    rs_ok = _rs(fg)
    assert rs_ok[0] == 0 and rs_ok[1].decode("utf-8") == "1 5 3 4\n"
    assert _py(fg) == rs_ok

    bad = {
        "unknown": ('类 甲：\n'
                    '    函数 初始化(自身, x)：\n'
                    '        自身.x = x\n'
                    '令 a = 甲(无名 = 1)\n'),
        "missing": ('类 甲：\n'
                    '    函数 初始化(自身, x)：\n'
                    '        自身.x = x\n'
                    '令 a = 甲()\n'),
        "noinit": ('类 甲：\n'
                   '    函数 f(自身)：\n'
                   '        返回 1\n'
                   '令 a = 甲(1)\n'),
    }
    for name, src in bad.items():
        fb = _写(tmp_path, f"类构造_{name}.jsh", src)
        t = _树跑(src)
        v = _虚机跑(src)
        r = _rust_json_错(fb)
        assert t[0] == "err" and v[0] == "err", (name, t, v)
        assert v[1] == r, f"{name}：Python VM / Rust 错误不一致\n{v[1]}\n{r}"
        # 树遍历与 Python VM 同码/同消息/同行列（hint 也同）
        assert t[1] == v[1], (name, t, v)
        # Python CLI 文本里的文件名不能是 `<输入>`
        py_err = _py(fb)[2].decode("utf-8")
        assert "<输入>" not in py_err, py_err
        assert str(fb.name) in py_err
    # noinit 的文案两宿主逐字同（含「初始化」「不能传参数」）
    fb = tmp_path / "类构造_noinit.jsh"
    assert "没有构造方法「初始化」，不能传参数" in _poly(fb)


def _poly(path: Path) -> str:
    return _rs(path)[2].decode("utf-8")


# ---------------------------------------------------------------------------
# 五、命名参数错误文案统一（内建 / 内建方法 / 标准库）
# ---------------------------------------------------------------------------


@无宿主
def test_命名参数错误文案三执行器与两宿主统一(tmp_path: Path):
    cases = {
        "builtin_kw": "打印(长度([1, 2], 随便 = 1))\n",
        "builtin_range": "打印(范围(0, 5, 步长 = 2))\n",
        "method_kw": "令 a = [1]\n打印(a.追加(值 = 2))\n",
        "std_unknown": "导入 json\n打印(json.转文本([1], 不存在的参数 = 2))\n",
        "std_missing": "导入 文本\n打印(文本.居中(\"a\", 填充 = \"-\"))\n",
        "std_dup_pos": "导入 json\n打印(json.转文本([1], 2, 对象 = [2]))\n",
    }
    expect = {
        "builtin_kw": "「长度」暂不支持命名参数（随便）—— 请改用位置参数",
        "builtin_range": "「范围」暂不支持命名参数（步长）—— 请改用位置参数",
        "method_kw": "这个方法暂不支持命名参数（值）—— 请改用位置参数",
        "std_unknown": "函数「json.转文本」没有名为「不存在的参数」的参数（可用：对象、缩进）",
        "std_missing": "函数「文本.居中」缺少必填参数「宽度」",
        "std_dup_pos": "函数「json.转文本」的参数「对象」被给了两次",
    }
    for name, src in cases.items():
        f = _写(tmp_path, f"命名_{name}.jsh", src)
        t = _树跑(src)
        v = _虚机跑(src)
        r = _rust_json_错(f)
        assert t[0] == "err" and v[0] == "err" and r["code"] == "E2002", name
        assert t[1] == v[1] == r, f"{name} 三处不一致\n{t}\n{v}\n{r}"
        assert expect[name] in v[1]["message"], (name, v[1]["message"])
        # 不得漏英文内部名/原文
        out = _py(f)[2].decode("utf-8") + _rs(f)[2].decode("utf-8")
        for eng in ("unexpected keyword", "got multiple values", "_BoundMethod",
                    "_b_range", "_b_len", "required positional"):
            assert eng not in out, f"{name} 漏英文 {eng}: {out[:300]}"


# ---------------------------------------------------------------------------
# 六、Rust 子命令 `--help` 行为
# ---------------------------------------------------------------------------


@无宿主
def test_Rust子命令帮助可用且不落进REPL():
    cases = {
        "格式化": ["用法：jishi 格式化"],
        "编译": ["用法：jishi 编译"],
        "剖析": ["用法：jishi 剖析"],
        "源码静态检查": ["用法：jishi 源码静态检查"],
    }
    for cmd, needles in cases.items():
        for flag in ("--help", "-h"):
            rc, out, err = _rs(cmd, flag)
            text = out.decode("utf-8") + err.decode("utf-8")
            assert rc == 0, (cmd, flag, rc, text)
            for n in needles:
                assert n in text, (cmd, flag, text)
            assert "找不到文件" not in text and "不认识" not in text
            assert "检查了" not in text and "输入「退出」" not in text, (cmd, text)


# ---------------------------------------------------------------------------
# 七、文档与规格同步
# ---------------------------------------------------------------------------


def test_文档与规格同步():
    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    # §12 过时矛盾说法删除；§7 关键字参数补类构造 / 内建与方法限制
    assert "已知 bug，0.3.8 M240 修" not in spec
    sec = spec[spec.index("### 关键字参数（M3）"):]
    sec = sec[: sec.index("### 8.9")]
    assert "类构造" in sec and "初始化" in sec
    assert "内建" in sec and "不支持命名参数" in sec
    tool = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "M370" in tool and "正则.匹配" in tool
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D227" in dd and "M370" in dd
    d227 = dd.split("## D227", 1)[1]
    for word in ("M370", "check.read", "文件里定义过的名字", "正则.匹配",
                 "类构造", "test_m370_gaps.py", "M371"):
        assert word in d227, word
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M370 ✅" in plan and "**v59（" in plan
    for name in ("CHANGELOG.md", "README.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "M370" in text, name
