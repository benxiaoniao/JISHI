# -*- coding: utf-8 -*-
"""M334 · 名字解析、块作用域与静态检查对齐（五项目反馈站）。

覆盖五项目最小复现（外部项目最小形态做成自包含夹具）：

| 来源 | 现象 | 本文件判据 |
|---|---|---|
| 磐石 IDE **O-20 / P-9** | `尝试` 体 `令 d`、`捕获` 体读 `d`：静态 `ok:true`、运行期 E0301 | 静态与运行期同 E0301/行列/消息/提示 |
| 桌面营造 **D26** | 模块级先用后定义函数/类/变量，静态不报、运行才炸 | 静态 E0301 同位置同消息；函数体延后读取不误报 |
| 磐石 IDE **O-23** · 桌面营造 **D13** | 函数块内裸赋值不遵循外层语义；`全局` 块赋值 | E0306 点名 + `全局` 正向；兄弟分支各自 `令 x` 不误报 |
| 基石数据库 **W12** | 本地包跨模块引用全报 `name.undefined`；`--check` 警告也 rc=1 | 包感知（`包.json` 兄弟模块定义一个作用域）+ 退出码 0/错误才 1/`--严格警告` |
| 中文字形数据集 **#4** | `遍历 字体 在 字体们：字体.打开(...)` 只说「文本没有方法 打开」 | 静态 `name.shadow_module` + 三执行器运行期都点名「局部变量遮住了模块」+ 改法 |
| 中文字形数据集 **#5** | 块级 `令` 出块 E0301；兄弟分支同名是否误报 | 多形状块越界静态/运行同结论；兄弟分支正向合法；语言卡/规格补正反例 |
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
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
    if 额外:
        env.update(额外)
    return env


def _跑(参: list, cwd: Path, 额外: dict | None = None, 超时: int = 120) -> dict:
    r = subprocess.run([str(x) for x in 参], cwd=str(cwd), env=_env(额外),
                       capture_output=True, input=b"", timeout=超时)
    return {
        "rc": r.returncode,
        "out": r.stdout.decode("utf-8", "replace"),
        "err": r.stderr.decode("utf-8", "replace"),
    }


def _需要rust():
    if not RUST.is_file():
        pytest.skip("没有编出 jishi-rs（Rust 宿主做对拍与运行期判据）")


def _写(tmp_path: Path, 名: str, 源码: str) -> Path:
    p = tmp_path / 名
    p.write_text(源码, encoding="utf-8", newline="")
    return p


def _静态(宿主: str, 路径: Path, 额外参: list | None = None, cwd: Path | None = None) -> dict:
    """跑 `源码静态检查 [--json]`：宿主 = "py" / "rs"。"""
    args = ["源码静态检查", str(路径), *(额外参 or [])]
    if 宿主 == "py":
        return _跑([sys.executable, "-m", "oracle.jishi.cli", *args], cwd or ROOT)
    return _跑([RUST, *args], cwd or ROOT)


def _两宿主静态json(路径: Path, 额外参: list | None = None):
    _需要rust()
    a = _静态("py", 路径, ["--json", *(额外参 or [])])
    b = _静态("rs", 路径, ["--json", *(额外参 or [])])
    assert a["out"] == b["out"], (
        f"两宿主 --json 输出不一致：\n  py: {a['out'][:500]}\n  rs: {b['out'][:500]}")
    assert a["rc"] == b["rc"], f"两宿主退出码不一致：{a['rc']} vs {b['rc']}"
    data = json.loads(a["out"])
    return data, a["rc"]


def _运行json(宿主: str, 路径: Path, cwd: Path | None = None) -> dict:
    if 宿主 == "py":
        r = _跑([sys.executable, "-m", "oracle.jishi.cli", "--json-errors",
                 str(路径)], cwd or ROOT)
    else:
        r = _跑([RUST, "--json-errors", str(路径)], cwd or ROOT)
    return r


# ---------------------------------------------------------------------------
# ① 磐石 IDE O-20 / P-9：块作用域跨块 —— 静态与运行期同结论
# ---------------------------------------------------------------------------

def test_O20_尝试捕获跨块_静态与运行期同E0301(tmp_path):
    _需要rust()
    f = _写(tmp_path, "o20.jsh", """\
导入 json

函数 处理(文本):
    尝试:
        令 d = json.解析(文本)
        返回 d
    捕获 值错误 为 e:
        返回 d
""")
    # 运行期（两宿主）
    for 宿主 in ("py", "rs"):
        r = _运行json(宿主, f, tmp_path)
        assert r["rc"] == 1, f"{宿主} 运行期应失败"
        错 = json.loads(r["err"])["errors"][0]
        assert 错["code"] == "E0301"
    # 静态检查（两宿主，逐字节同）
    data, rc = _两宿主静态json(f)
    assert rc == 1
    命中 = [i for i in data["issues"] if i["code"] == "E0301"]
    assert len(命中) == 1, data
    i = 命中[0]
    assert (i["level"], i["line"], i["col"]) == ("error", 8, 12)
    assert i["message"] == "找不到这个名字：找不到名字「d」"
    assert i["hint"] == 错["hint"]
    assert "M231" in i["hint"] and "令 d = …" in i["hint"]


# ---------------------------------------------------------------------------
# ② 桌面营造 D26：模块级先用后定义
# ---------------------------------------------------------------------------

def test_D26_模块级先用后定义_静态同E0301且函数体不误报(tmp_path):
    _需要rust()
    用例 = {
        "函数": ("令 x = 后定义()\n打印(x)\n函数 后定义():\n    返回 1\n",
               "后定义", 1, 7),
        "类": ("令 a = 后类()\n类 后类:\n    函数 初始化(自身):\n        通过\n",
              "后类", 1, 7),
        "变量": ("打印(x)\n令 x = 1\n", "x", 1, 4),
    }
    for 名, (源码, 标识, 行, 列) in 用例.items():
        f = _写(tmp_path, f"d26_{名}.jsh", 源码)
        r = _运行json("rs", f, tmp_path)
        assert r["rc"] == 1
        错 = json.loads(r["err"])["errors"][0]
        assert (错["code"], 错["line"], 错["col"]) == ("E0301", 行, 列)
        data, rc = _两宿主静态json(f)
        assert rc == 1
        命中 = [i for i in data["issues"] if i["code"] == "E0301"]
        assert len(命中) == 1, (名, data)
        i = 命中[0]
        assert (i["line"], i["col"]) == (行, 列)
        assert i["message"] == f"找不到这个名字：找不到名字「{标识}」"
        assert "不会提升" in i["hint"]

    # 函数体延后执行：函数里读后面才定义的函数名是合法的
    f = _写(tmp_path, "d26_ok.jsh", """\
函数 主():
    返回 后定义()
函数 后定义():
    返回 7
打印(主())
""")
    data, rc = _两宿主静态json(f)
    assert rc == 0 and data["issues"] == [], data
    r = _跑([RUST, str(f)], tmp_path)
    assert r["rc"] == 0 and r["out"].strip() == "7", r


# ---------------------------------------------------------------------------
# ③ O-23 / D13：块内裸赋值 E0306；全局 + 块赋值正向；兄弟分支各自 令
# ---------------------------------------------------------------------------

def test_O23_D13_块内裸赋值与全局与兄弟分支(tmp_path):
    _需要rust()
    # 负例：函数块里给模块级变量裸赋值（无令/无全局）→ E0306（不再叠一条 E0301）
    f = _写(tmp_path, "d13_neg.jsh", """\
令 甲 = 0
函数 改它():
    如果 真:
        甲 = 1
    打印(甲)
改它()
""")
    data, rc = _两宿主静态json(f)
    assert rc == 1
    assert [i["code"] for i in data["issues"]] == ["E0306"], data
    assert "全局 甲" in data["issues"][0]["hint"]
    for 宿主 in ("py", "rs"):
        r = _运行json(宿主, f, tmp_path)
        assert r["rc"] == 1
        assert json.loads(r["err"])["errors"][0]["code"] == "E0306"

    # 正例：全局 + 块内赋值（0.3.8 起正确）+ 兄弟分支各自 `令 x` 不冲突
    f2 = _写(tmp_path, "d13_ok.jsh", """\
令 实例 = 空
函数 取():
    全局 实例
    如果 实例 == 空:
        实例 = "建了"
    返回 实例

函数 分支(条件):
    如果 条件:
        令 x = 1
        返回 x
    否则:
        令 x = 2
        返回 x

打印(取())
打印(实例)
打印(分支(真))
打印(分支(假))
""")
    data2, rc2 = _两宿主静态json(f2)
    assert rc2 == 0 and data2["issues"] == [], data2
    for 宿主, 参 in (("py", [sys.executable, "-m", "oracle.jishi.cli"]),
                     ("rs", [RUST])):
        r = _跑([*参, str(f2)], tmp_path)
        assert r["rc"] == 0 and r["out"] == "建了\n建了\n1\n2\n", r


# ---------------------------------------------------------------------------
# ④ 基石数据库 W12：包感知 + 退出码口径 + --严格警告
# ---------------------------------------------------------------------------

def _造包(tmp_path: Path) -> Path:
    """造一个两模块本地包（跨文件引用 + 包.json），返回包目录。"""
    包 = tmp_path / "测试包"
    包.mkdir(parents=True, exist_ok=True)
    (包 / "包.json").write_text(
        json.dumps({"名字": "测试包", "版本": "1.0.0", "描述": "M334 包感知静态检查夹具"},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (包 / "甲.jsh").write_text("函数 甲_调():\n    返回 乙_算(2)\n", encoding="utf-8")
    (包 / "乙.jsh").write_text("函数 乙_算(x):\n    返回 x + 1\n", encoding="utf-8")
    return 包


def test_W12_包感知静态检查_跨模块引用不报假阳性(tmp_path):
    _需要rust()
    包 = _造包(tmp_path)
    data, rc = _两宿主静态json(包 / "甲.jsh")
    assert rc == 0 and data["issues"] == [], data
    # 整个包目录一起查也干净
    for 宿主 in ("py", "rs"):
        r = _静态(宿主, 包)
        assert r["rc"] == 0 and "没发现问题" in r["out"], (宿主, r)
    # 包外的单文件跨模块引用仍是未定义名（提示现在会如实说在包目录里如何）
    孤立 = _写(tmp_path, "孤立.jsh", "函数 甲_调():\n    返回 乙_算(2)\n")
    data2, rc2 = _两宿主静态json(孤立)
    assert rc2 == 0
    assert any(i["code"] == "name.undefined" and i["name"] == "乙_算"
               for i in data2["issues"]), data2


def test_W12_退出码口径_错误才非零_严格警告(tmp_path):
    _需要rust()
    警 = _写(tmp_path, "警告.jsh", "打印(甲)\n")
    for 宿主 in ("py", "rs"):
        r = _静态(宿主, 警)
        assert r["rc"] == 0 and "name.undefined" in r["out"], (宿主, r)
    data, rc = _两宿主静态json(警)
    assert rc == 0 and data["ok"] is False
    r_py = _静态("py", 警, ["--严格警告"])
    r_rs = _静态("rs", 警, ["--严格警告"])
    assert r_py["rc"] == 1 and r_rs["rc"] == 1 and r_py["out"] == r_rs["out"]
    data2, rc2 = _两宿主静态json(警, ["--严格警告"])
    assert rc2 == 1

    错 = _写(tmp_path, "错误.jsh", "函数 甲():\n    乙 = 1\n")
    for 宿主 in ("py", "rs"):
        r = _静态(宿主, 错)
        assert r["rc"] == 1 and "E0306" in r["out"], (宿主, r)
    r = _静态("py", _写(tmp_path, "语法.jsh", "令 甲 = \n"))
    assert r["rc"] == 1
    r = _静态("rs", tmp_path / "语法.jsh")
    assert r["rc"] == 1


# ---------------------------------------------------------------------------
# ⑤ 中文字形 #4：局部变量遮住模块（静态 + 三执行器运行期）
# ---------------------------------------------------------------------------

def test_字形4_局部变量遮住模块_静态与运行期都点名(tmp_path):
    _需要rust()
    源码 = """\
导入 字体
令 字体们 = ["a"]
函数 f():
    遍历 字体 在 字体们:
        字体.打开("x")
f()
"""
    f = _写(tmp_path, "shadow.jsh", 源码)
    data, rc = _两宿主静态json(f)
    assert rc == 0  # 警告级；--严格警告 才拦
    命中 = [i for i in data["issues"] if i["code"] == "name.shadow_module"]
    assert len(命中) == 1, data
    i = 命中[0]
    assert i["level"] == "warning"
    assert i["message"] == "局部变量「字体」遮住了模块「字体」"
    assert "循环变量" in i["hint"] and "导入 字体 为 字体库" in i["hint"]
    assert _静态("py", f, ["--严格警告"])["rc"] == 1

    # 运行期：Python VM 与 Rust VM 错误输出逐字节相同，且都点名遮蔽
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", str(f)], tmp_path)
    rs = _跑([RUST, str(f)], tmp_path)
    assert py["rc"] == 1 and rs["rc"] == 1
    assert py["err"] == rs["err"], (
        f"两宿主运行期不一致：\n  py: {py['err'][:600]}\n  rs: {rs['err'][:600]}")
    assert "局部变量「字体」遮住了模块「字体」" in rs["err"]
    assert "导入 字体 为 字体库" in rs["err"]
    assert "「文本」没有方法「打开」" in rs["err"]

    # 无参方法调用（CALLM_FF 超指令路径）也要点名
    f2 = _写(tmp_path, "shadow2.jsh", """\
导入 字体
令 字体们 = ["a"]
函数 g():
    遍历 字体 在 字体们:
        字体.键()
g()
""")
    py2 = _跑([sys.executable, "-m", "oracle.jishi.cli", str(f2)], tmp_path)
    rs2 = _跑([RUST, str(f2)], tmp_path)
    assert py2["rc"] == 1 and rs2["rc"] == 1
    assert py2["err"] == rs2["err"], (
        f"两宿主运行期不一致：\n  py: {py2['err'][:600]}\n  rs: {rs2['err'][:600]}")
    assert "遮住了模块" in rs2["err"]

    # 不遮蔽模块的正常用法不报 shadow_module
    f3 = _写(tmp_path, "shadow_ok.jsh", """\
导入 字体
打印(类型(字体))
""")
    d3, rc3 = _两宿主静态json(f3)
    assert rc3 == 0 and not [x for x in d3["issues"]
                             if x["code"] == "name.shadow_module"]


# ---------------------------------------------------------------------------
# ⑥ 块越界多种形状：静态/运行同结论（含模块层与循环变量）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("名,源码,标识,行,列", [
    ("if分支", "如果 真:\n    令 甲 = 1\n打印(甲)\n", "甲", 3, 4),
    ("模块层分支", "如果 真:\n    令 块甲 = 1\n打印(块甲)\n", "块甲", 3, 4),
    ("函数内循环", "函数 f():\n    遍历 i 在 [1, 2]:\n        令 和 = i\n    返回 和\n", "和", 4, 8),
    ("尝试捕获", "尝试:\n    令 d = 1\n捕获 异常 为 e:\n    打印(d)\n", "d", 4, 8),
    ("捕获名出块", "尝试:\n    通过\n捕获 异常 为 e:\n    打印(e)\n打印(e)\n", "e", 5, 4),
])
def test_块越界多形状_静态与运行期同E0301(tmp_path, 名, 源码, 标识, 行, 列):
    _需要rust()
    f = _写(tmp_path, f"block_{名}.jsh", 源码)
    r = _运行json("rs", f, tmp_path)
    assert r["rc"] == 1
    错 = json.loads(r["err"])["errors"][0]
    assert 错["code"] == "E0301"
    data, rc = _两宿主静态json(f)
    assert rc == 1
    命中 = [i for i in data["issues"] if i["code"] == "E0301"]
    assert len(命中) == 1, (名, data)
    i = 命中[0]
    assert (i["line"], i["col"]) == (行, 列), (名, i)
    assert (i["line"], i["col"]) == (错["line"], 错["col"])
    assert i["message"] == f"找不到这个名字：找不到名字「{标识}」"
    assert i["hint"] == 错["hint"]


# ---------------------------------------------------------------------------
# ⑦ 两宿主静态检查对齐：E0306 / call.discard 也补进 Rust
# ---------------------------------------------------------------------------

def test_两宿主E0306与call_discard对齐(tmp_path):
    _需要rust()
    f = _写(tmp_path, "extra.jsh", """\
函数 f():
    候选.排序按(函数(x): x)
    乙 = 1
    返回 乙
""")
    data, rc = _两宿主静态json(f)
    assert rc == 1
    码 = sorted(i["code"] for i in data["issues"])
    assert 码 == ["E0306", "call.discard"], data
    # 文本输出也要逐字节一致
    a = _静态("py", f)
    b = _静态("rs", f)
    assert a["out"] == b["out"], f"文本不一致：\n{a['out']}\n---\n{b['out']}"
    assert a["rc"] == b["rc"] == 1


# ---------------------------------------------------------------------------
# ⑧ 语言卡 / 语言规格 / 检查码表同步
# ---------------------------------------------------------------------------

def test_语言卡与检查码表同步():
    from oracle.jishi import ai, checker

    codes = [row["code"] for row in ai.build_lang_spec()["check_codes"]]
    assert "E0301" in codes and "name.shadow_module" in codes
    assert [row["code"] for row in checker.CHECK_CATALOG] == codes
    card = ai.render_ai_card()
    assert "兄弟分支各自 `令 x` 互不冲突" in card
    assert "E0306" in card and "name.shadow_module" in card
    spec = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    assert "兄弟分支各自 `令 x` 互不冲突" in spec
    assert "name.shadow_module" in spec
