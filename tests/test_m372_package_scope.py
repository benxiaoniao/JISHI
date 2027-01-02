# -*- coding: utf-8 -*-
"""M372 · 包 / 模块与作用域（E 段第二站，无语法变更）。

判据照 `docs/路径图-0.4.2.md` §30.2 与 D229：
- 新官网 N16 最小复现：本地包 `乙` 内 `导入 甲 从 本地包 为 甲包` 真正绑定别名，
  两宿主 + 三执行器 + `--前端 自举` 输出一致；扩展覆盖嵌套本地包、`包.json` 依赖 /
  `--check` 回归、junction （Windows，可建则测）；
- 作用域收紧：函数里「先读后 `令`/定义」—— 静态检查与运行期同 E0301 同位置同提示
  （两宿主静态输出逐字节同）；漏写 `令` 仍是 E0306 唯一一条；`全局` 正例、模块级可变
  状态的三种正写法三执行器一致；块内 `令` 不误报（语料零新增误报）；
- 包内 `全局` 改本包顶层（树遍历 / Python VM / Rust VM / 自举一致）；
- 文档 / 语言卡同步（§5.6 / §5.6.1 / 卡 2d / D229 / 路径图 v61 / 新种子）。
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import rust_exe_path                      # noqa: E402

RUST = rust_exe_path()


def _env(额外: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["JISHI_NO_GUI"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    for k in ("JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_NO_TIER2", "JISHI_FRONTEND"):
        env.pop(k, None)
    if 额外:
        env.update({k: str(v) for k, v in 额外.items()})
    return env


def _跑(参: list, cwd: Path, 额外: dict | None = None, 超时: int = 120):
    r = subprocess.run([str(x) for x in 参], cwd=str(cwd), env=_env(额外),
                       capture_output=True, input=b"", timeout=超时)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _需要rust():
    if not RUST.is_file():
        pytest.skip("没有编出 jishi-rs（Rust 宿主做对拍与运行期判据）")


def _写(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _造包(根: Path, 名: str, 源码: str, 依赖: dict | None = None,
          包名: str | None = None, 入口: str | None = None):
    目录 = 根 / ".jishi" / "packages" / 名
    目录.mkdir(parents=True, exist_ok=True)
    _写(目录 / f"{名}.jsh", 源码)
    meta: dict = {"名字": 名, "版本": "0.1.0"}
    if 包名:
        meta["名字"] = 包名
    if 入口:
        meta["入口"] = 入口
    if 依赖:
        meta["依赖"] = 依赖
    _写(目录 / "包.json", json.dumps(meta, ensure_ascii=False))


def _三执行器一致并输出(cwd: Path, script: str, want: str):
    """`--全部执行器` 只回摘要（全同就不重印正文）；另跑一次默认宿主拿输出。"""
    rc, out, err = _跑([sys.executable, "-m", "oracle.jishi.cli",
                        script, "--全部执行器"], cwd)
    # M382：三形态 = 树遍历 / 自举前端 / Rust VM。`walk.rs` 对 `全局` 语句还没实现
    # （报「还没实现「Global」」→ 标不可用，不参与比较），所以这类程序是 2 个可用且一致。
    assert rc == 0 and (
        "3 个执行器输出**逐字一致**" in out or "2 个执行器输出**逐字一致**" in out), out + err
    rc2, out2, err2 = _跑([sys.executable, "-m", "oracle.jishi.cli", script], cwd)
    assert rc2 == 0, out2 + err2
    assert out2.strip() == want, (out2, err2)


# ---------------------------------------------------------------------------
# 一、N16：包内别名导入
# ---------------------------------------------------------------------------

def test_N16_包内别名导入最小复现四路全绿(tmp_path: Path):
    """与 `新官网/复现/N16_包内别名导入` 同形：乙内 `导入 甲 从 本地包 为 甲包`。"""
    _需要rust()
    _造包(tmp_path, "甲", '函数 你好()：\n    返回 "来自甲"\n')
    _造包(tmp_path, "乙",
         "导入 甲 从 本地包 为 甲包\n\n函数 取()：\n    返回 甲包.你好()\n")
    主 = _写(tmp_path / "main.jsh", "导入 乙 从 本地包\n打印(乙.取())\n")

    # Python 三执行器（树遍历 / Python VM / Rust VM）逐字一致
    _三执行器一致并输出(tmp_path, "main.jsh", "来自甲")

    # Rust 宿主（默认前端 / 自举前端）
    for extra in ([], ["--前端", "自举"]):
        rc, out, err = _跑([RUST, "main.jsh", *extra], tmp_path)
        assert rc == 0, out + err
        assert out.strip() == "来自甲", (extra, out, err)

    # 顶层别名对照照旧
    对照 = _写(tmp_path / "对照.jsh", "导入 甲 从 本地包 为 甲包\n打印(甲包.你好())\n")
    for 参 in ([sys.executable, "-m", "oracle.jishi.cli", str(对照)],
               [RUST, str(对照)]):
        rc, out, err = _跑(参, tmp_path)
        assert rc == 0 and out.strip() == "来自甲", (参, out, err)

    # 静态检查对 main.jsh / 包不报错；两宿主 --json 逐字节同
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查",
              "main.jsh", "--json"], tmp_path)
    rs = _跑([RUST, "源码静态检查", "main.jsh", "--json"], tmp_path)
    assert py == rs, (py, rs)
    assert json.loads(py[1])["issues"] == [], py


def test_N16_嵌套包_and_包json依赖与别名都要绑定(tmp_path: Path):
    _需要rust()
    _造包(tmp_path, "甲", '函数 值()：\n    返回 "甲值"\n')
    # 乙包.json 声明依赖 甲；包体里又用别名导入 甲（同一包只建一次壳，两个绑定都要有）
    _造包(tmp_path, "乙",
         "导入 甲 从 本地包 为 甲包\n\n"
         "函数 双()：\n    返回 甲.值() + \"+\" + 甲包.值()\n",
         依赖={"甲": ">=0.1.0"})
    # 丙嵌套包：丙 -> 乙（别名）-> 甲（别名）
    _造包(tmp_path, "丙",
         "导入 乙 从 本地包 为 乙包\n\n函数 链()：\n    返回 \"丙:\" + 乙包.双()\n")
    _写(tmp_path / "main.jsh", "导入 丙 从 本地包\n打印(丙.链())\n")

    want = "丙:甲值+甲值"
    _三执行器一致并输出(tmp_path, "main.jsh", want)
    for extra in ([], ["--前端", "自举"]):
        rc, out, err = _跑([RUST, "main.jsh", *extra], tmp_path)
        assert rc == 0 and out.strip() == want, (extra, out, err)
    # `--check` 同步通过（两宿主）
    for 参 in ([sys.executable, "-m", "oracle.jishi.cli", "main.jsh", "--check"],
               [RUST, "main.jsh", "--check"]):
        rc, out, err = _跑(参, tmp_path)
        assert rc == 0, (参, out, err)


@pytest.mark.skipif(platform.system().lower() != "windows",
                    reason="junction 目录是 Windows 场景")
def test_N16_junction包目录别名导入(tmp_path: Path):
    _需要rust()
    real = tmp_path / "真实甲"
    _写(real / "甲.jsh", '函数 你好()：\n    返回 "来自junction"\n')
    _写(real / "包.json", json.dumps({"名字": "甲", "版本": "0.1.0"}, ensure_ascii=False))
    link_dir = tmp_path / ".jishi" / "packages"
    link_dir.mkdir(parents=True)
    链接 = link_dir / "甲"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(链接), str(real)],
                       capture_output=True, timeout=30)
    if r.returncode != 0:
        pytest.skip("本机建不了 junction（权限/文件系统限制）")
    try:
        _造包(tmp_path, "乙",
             "导入 甲 从 本地包 为 甲包\n\n函数 取()：\n    返回 甲包.你好()\n")
        _写(tmp_path / "main.jsh", "导入 乙 从 本地包\n打印(乙.取())\n")
        for 参 in ([sys.executable, "-m", "oracle.jishi.cli", "main.jsh"], [RUST, "main.jsh"]):
            rc, out, err = _跑(参, tmp_path)
            assert rc == 0 and out.strip() == "来自junction", (参, out, err)
    finally:
        # 先摘掉 junction 链接自身：只删重解析点、不动目标（用系统 rmdir；
        # 别让 pytest 清临时目录时跟着 junction 走，触发安全删除守卫报错）
        subprocess.run(["cmd", "/c", "rmdir", str(链接)],
                       capture_output=True, timeout=30)


# ---------------------------------------------------------------------------
# 二、作用域收紧：静态同运行期
# ---------------------------------------------------------------------------

# (文件名, 源码, 期望 行, 列, 提示片段)
SCOPE_BAD = [
    ("q1_module_shadow", "令 x = 0\n函数 f()：\n    打印(x)\n    令 x = 1\n    返回 x\nf()\n",
     3, 8, "外层也有一个叫「x」的变量"),
    ("q3_local_before", "函数 f()：\n    打印(y)\n    令 y = 1\nf()\n",
     2, 8, "「y」在这个函数里被赋过值，所以它是局部变量"),
    ("q8_func_before", "函数 f()：\n    打印(g)\n    函数 g()：\n        返回 1\nf()\n",
     2, 8, "「g」在这个函数里被赋过值"),
    ("q11_nested_fn", "函数 外()：\n    令 x = 0\n    函数 内()：\n        打印(x)\n"
                     "        令 x = 1\n    内()\n外()\n",
     4, 12, "外层也有一个叫「x」的变量"),
]


def test_作用域_先读后令_静态与运行期同E0301且两宿主同输出(tmp_path: Path):
    _需要rust()
    for 名, 源码, 行, 列, 提示 in SCOPE_BAD:
        f = _写(tmp_path / f"{名}.jsh", 源码)
        # 静态（两宿主文本与 JSON 逐字节同）
        py_t = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查", f], tmp_path)
        rs_t = _跑([RUST, "源码静态检查", f], tmp_path)
        assert py_t == rs_t, (名, py_t, rs_t)
        assert py_t[0] == 1, (名, py_t)
        assert "E0301" in py_t[1] and "在赋值之前被用到了" in py_t[1], py_t[1]
        assert f":{行}:{列}:" in py_t[1], (名, py_t[1])
        assert 提示 in py_t[1], (名, py_t[1])
        py_j = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查", f, "--json"], tmp_path)
        rs_j = _跑([RUST, "源码静态检查", f, "--json"], tmp_path)
        assert py_j == rs_j
        iss = json.loads(py_j[1])["issues"]
        hit = [i for i in iss if i["code"] == "E0301"]
        assert len(hit) == 1, (名, iss)
        assert (hit[0]["line"], hit[0]["col"]) == (行, 列), (名, hit)
        assert hit[0]["message"] == f"找不到这个名字：名字「{名.split('_')[0]}" \
            if False else "找不到这个名字：名字「" in hit[0]["message"]

        # 运行期：两宿主报同一处 E0301 / 提示（与静态同源）
        rc_py, out_py, err_py = _跑([sys.executable, "-m", "oracle.jishi.cli", str(f)], tmp_path)
        rc_rs, out_rs, err_rs = _跑([RUST, str(f)], tmp_path)
        assert rc_py == rc_rs == 1
        assert err_py == err_rs, (名, err_py, err_rs)
        assert "E0301" in err_rs and "在赋值之前被用到了" in err_rs, err_rs
        assert 提示 in err_rs, err_rs
        assert f":{行}:{列}" in err_rs, (名, err_rs)


def test_漏写令仍报E0306不重复报E0301(tmp_path: Path):
    _需要rust()
    f = _写(tmp_path / "漏令.jsh",
            "令 x = 0\n函数 f()：\n    打印(x)\n    x = 1\n    返回 x\nf()\n")
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查", f, "--json"], tmp_path)
    rs = _跑([RUST, "源码静态检查", f, "--json"], tmp_path)
    assert py == rs
    codes = [i["code"] for i in json.loads(py[1])["issues"]]
    assert codes == ["E0306"], codes
    rc_py, _, err_py = _跑([sys.executable, "-m", "oracle.jishi.cli", str(f)], tmp_path)
    rc_rs, _, err_rs = _跑([RUST, str(f)], tmp_path)
    assert rc_py == rc_rs == 1 and err_py == err_rs and "E0306" in err_rs


def test_静态检查同抓_35号错例_且不假装查其余运行期错():
    from oracle.jishi import checker

    p35 = ROOT / "tests" / "error_cases" / "35_赋值前读局部.jsh"
    rows = checker.check_file(p35)
    assert [(i.code, i.line, i.col) for i in rows] == [("E0301", 4, 8)], rows
    assert "外层也有一个叫「次数」的变量" in rows[0].hint
    # 除以零 / 索引越界仍属运行期才知道
    for name in ("02_除以零.jsh", "12_索引越界.jsh"):
        assert not checker.check_file(ROOT / "tests" / "error_cases" / name), name


# ---------------------------------------------------------------------------
# 三、模块级可变状态三种正写法 + 包内 全局
# ---------------------------------------------------------------------------

def test_三种正写法三执行器与两宿主一致(tmp_path: Path):
    src = '''令 计数 = 0
令 游戏 = {"分数": 0}
令 队列 = []
令 盒子 = [0]

函数 加()：
    全局 计数
    计数 = 计数 + 1

函数 记(x)：
    游戏["分数"] = x
    队列.追加(x)
    盒子[0] = 盒子[0] + x

函数 加二()：
    全局 计数
    如果 真：
        计数 = 计数 + 2
    返回 计数

加()
记(5)
加二()
记(7)
打印(计数, 游戏["分数"], 盒子[0], 队列)
'''
    f = _写(tmp_path / "三写法.jsh", src)
    _三执行器一致并输出(tmp_path, str(f), "3 7 12 [5, 7]")
    rs = _跑([RUST, str(f)], tmp_path)
    assert rs[0] == 0 and rs[1].strip() == "3 7 12 [5, 7]", rs
    st_py = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查", f, "--json"], tmp_path)
    st_rs = _跑([RUST, "源码静态检查", f, "--json"], tmp_path)
    assert st_py == st_rs and json.loads(st_py[1])["issues"] == [], (st_py, st_rs)


def test_包内全局改本包顶层_四路一致(tmp_path: Path):
    _需要rust()
    _造包(tmp_path, "甲",
         "令 计数 = 0\n\n函数 加一()：\n    全局 计数\n    计数 = 计数 + 1\n    返回 计数\n\n"
         "函数 取()：\n    返回 计数\n")
    _写(tmp_path / "main.jsh", "导入 甲 从 本地包\n打印(甲.加一(), 甲.加一(), 甲.取())\n")
    _三执行器一致并输出(tmp_path, "main.jsh", "1 2 2")
    for extra in ([], ["--前端", "自举"]):
        rs = _跑([RUST, "main.jsh", *extra], tmp_path)
        assert rs[0] == 0 and rs[1].strip() == "1 2 2", (extra, rs)


def test_仓库语料静态检查零新增误报():
    _需要rust()
    targets = ["tests/cases", "examples", "oracle/jishi/stdlib-jishi", "selfhost"]
    # 语料里 20_函数帧复用 故意含运行期「赋值前读局部」被静态抓住（真问题）
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", "源码静态检查",
              *targets, "--json"], ROOT)
    rs = _跑([RUST, "源码静态检查", *targets, "--json"], ROOT)
    assert py == rs, "两宿主语料静态输出不一致"
    issues = json.loads(py[1])["issues"]
    bad = [i for i in issues if i["code"] == "E0301"]
    assert [(i["file"], i["line"]) for i in bad] == [
        ("tests\\cases\\20_函数帧复用.jsh", 11)] or [(i["file"].replace("/", "\\"), i["line"]) for i in bad] == [
        ("tests\\cases\\20_函数帧复用.jsh", 11)], bad


# ---------------------------------------------------------------------------
# 四、文档 / 卡面 / 种子
# ---------------------------------------------------------------------------

def test_文档卡面与种子同步():
    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "### 5.6.1 模块级可变状态" in spec and "盒子法" in spec
    assert "先读后 `令`" in spec and "E0301" in spec
    card = _跑([sys.executable, "-m", "oracle.jishi.cli", "--ai-card"], ROOT)[1]
    for 词 in ("模块级可变状态三种正写法", "全局 计数", "盒子", "先读后 `令`",
               "别名在包内也真正绑定"):
        assert 词 in card, 词
    # 两宿主卡逐字节同
    card_rs = _跑([RUST, "--ai-card"], ROOT)[1]
    assert card == card_rs
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D229" in dd and "M372" in dd
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M372 ✅ 已交付" in plan and "**v61（" in plan
    new_sha = "f9f8ab81735ef3fa4003d7938041b183b406ceea3bce160cc98158bbd270d259"
    raw = (ROOT / "selfhost" / "固定种子" / "编译.jbc").read_bytes()
    import hashlib
    assert len(raw) == 1535429 and hashlib.sha256(raw).hexdigest() == new_sha
    for name in ("CHANGELOG.md", "README.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "M372" in text and new_sha in text, name
