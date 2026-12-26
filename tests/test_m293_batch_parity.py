# -*- coding: utf-8 -*-
"""M293 · **批跑·基石版**：用基石自己写测试运行器（自举的第一步）。

## 这一站到底验什么

`tools/批跑.py`（Python，基准）与 `tools/批跑.jsh`（基石）**是同一件事的两份实现**。
路线图 §4.4 定的判据就三条，全在这一个文件里：

① **派活顺序逐字相同**（同样的台账、同样的排序）；
② **失败清单逐字相同**；
③ **墙钟差 ≤5%**。

「逐字」在这里有个必要的口径：Python 在 Windows 上把 `\\n` 写成 `\\r\\n`，基石宿主
统一 LF —— 所以比之前先归一行尾（`_归一`）。除此之外一个字符都不许差。

## 为什么先把 junit XML 换掉

原来每个单元传 `--junitxml=…`，回来解析 XML。基石里**没有 XML 解析器**（`html`
模块是手写子集），所以两边一起换成 pytest 自己的文本输出。换的时候踩到四个坑
（都写进 `tools/批跑.py` 文件头了，这里各配一条判据）：

| 坑 | 症状 | 判据 |
|---|---|---|
| `-r` 只认最后一个（`action="store"`） | `-rfE -rs` 让**失败清单整个消失** | `test_协议参数只留一个r` |
| `--durations=0` 在 verbosity<2 时藏掉 <5ms 的 | 台账全是 0.00，派活全按条数估 | 同上（要 `-vv`） |
| 进度行里 `SKIPPED (原因) [ 75%]` 有**原因那一截** | 「跳过 0」、总数少一截，而失败清单照常 | `test_解析报告_真实日志` |
| 收集错误只在短摘要里留一行 `ERROR tests/x.py` | 整个文件没导进来却「没有失败」 | `test_解析报告_收集错误` |

后两个的护栏是**计数核对**：把「我们数出来的条数」和「pytest 自己报的条数」对一遍，
对不上就红 —— 解析漏一类行时，这条立刻响（`"计数不符": []` 是空的才算过）。

## 两个宿主都要跑

`tools/批跑.jsh` 在 **Rust 发行宿主**和 **Python 树遍历宿主**上都要能跑出同一份结果。
这不是形式主义：M293 开发时就撞到「Rust 宿主自己的正则引擎**不认 `(?m)`**」——
只有 Python 宿主认，于是同一段基石代码一个宿主能跑、另一个报 E2005。
这类分歧 `check_engines` 的语料看不见（语料里没人写 `(?m)`），只能靠这里钉。

⚠️ 墙钟那条**只在 Rust 宿主上判**：树遍历宿主慢是解释器本身慢（实测同一轮
比 Python 版慢 14%），不是批跑逻辑的问题。它那一路只判「结论一致」。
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

from conftest import rust_exe_path, tmp_bc_path  # noqa: E402

批跑PY = ROOT / "tools" / "批跑.py"
批跑JSH = ROOT / "tools" / "批跑.jsh"

#: 对拍用的夹具（文件名故意不叫 `test_*.py`，主套件不收集，见各自文件头）
夹具们 = [
    "tests/_批跑对拍/对拍_有红.py",
    "tests/_批跑对拍/对拍_全绿.py",
]

#: 真文件：既有「条数多、会被切块」的，也有「轻、会被合并」的。
#: ⚠️ 里面特意放了两三个**真有活干**的（`m40` 7 秒、`m166` 3 秒）：
#: 墙钟判据要有判别力，子集不能全是「0.3 秒起来就完」的文件 ——
#: 那样整轮都是 pytest 启动开销，5% 就落在噪声里了。
真文件们 = [
    "tests/test_m1_builtins.py",
    "tests/test_m13_serialize.py",
    "tests/test_m121_err_hints.py",
    "tests/test_m122_router.py",
    "tests/test_m130_deps_lock.py",
    "tests/test_m162_perf_baseline.py",
    "tests/test_m5_classes.py",
    "tests/test_parser.py",
    "tests/test_m166_html_page.py",
    "tests/test_m40_projects.py",
]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _归一(s: str) -> str:
    """行尾归一（`\\r\\n` → `\\n`）。理由见文件头「逐字的口径」。"""
    return s.replace("\r\n", "\n")


def _基石() -> list[str]:
    """跑 `tools/批跑.jsh` 的命令前缀 —— **优先发行宿主（Rust）**。

    没有 Rust 产物（没编过）就退回树遍历宿主：结论一样，只是那一路不判墙钟。

    🔴 **必须显式 `--python sys.executable`**：脚本自己的兜底是「先找 `.venv/…`，
    再退回 PATH 上的 `python`」—— CI 上 venv 的位置跟本机不一定一样，
    而「pytest 装在哪个解释器里」这件事只有当前进程知道。别让它去猜。
    """
    产物 = rust_exe_path()
    前缀 = ([str(产物)] if 产物.is_file()
            else [sys.executable, "-m", "oracle.jishi.cli"])
    return [*前缀, str(批跑JSH), "--python", sys.executable]


def _树遍历() -> list[str]:
    return [sys.executable, "-m", "oracle.jishi.cli",
            str(批跑JSH), "--python", sys.executable]


def _有发行宿主() -> bool:
    return rust_exe_path().is_file()


def _跑(命令: list[str], 超时: int = 600, 额外环境: dict | None = None
        ) -> subprocess.CompletedProcess:
    环境 = dict(os.environ)
    环境["PYTHONIOENCODING"] = "utf-8"
    环境.pop("JISHI_NO_GUI", None)   # 批跑自己会设默认值，别让外层串进来
    环境.pop("PY_COLORS", None)      # 颜色要显式给（见 test_颜色不会打乱解析）
    环境.pop("FORCE_COLOR", None)
    if 额外环境:
        环境.update(额外环境)
    return subprocess.run(命令, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=超时, env=环境)


def _读json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _造台账(文件们: list[str], 厚文件: str, 标签: str) -> Path:
    """造一份台账：**一个大文件 + 一堆小文件**。

    - 大文件超过切块阈值 ⇒ 走 `建单元` 的切块那支（节点名带 `·1/7` 那种）；
    - 小文件低于合并阈值 ⇒ 走「合并成一批」那支（节点名 `批N个`）。
    两条分支都别落空 —— 只比「文件原样派活」是比不出实现差异的。

    🔴 **每跑一次要一份新台账**（所以带 `标签`）：批跑跑完会把测出来的耗时**写回**
    台账，两版共用一份的话，后跑那版读到的是**前一次改过的**台账 ——
    于是「同一条台账 ⇒ 同一份排班」这个前提自己就没了（实测：单位数从 8 变成 4，
    墙钟差被放大到 75%，而那根本不是实现差异）。
    """
    文件 = {}
    for f in 文件们:
        文件[f] = 120.0 if f == 厚文件 else 0.2
    p = tmp_bc_path(f"台账_{标签}.json")
    p.write_text(json.dumps({"说明": "M293 对拍用（钉住切块 + 合并两条分支）",
                             "版本": 2, "文件": 文件}, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# ① 协议本身：参数不许退化
# ---------------------------------------------------------------------------

def test_协议参数只留一个r():
    """`-r` **只能出现一次**，且必须带 `-vv` 和 `--durations=0`。

    `-r` 是 `action="store"`：写 `-rfE -rs` 时**后者覆盖前者**，失败清单会
    整个消失（而「没有失败」看起来像全绿）。这条判据就是钉它的。
    """
    sys.path.insert(0, str(ROOT / "tools"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("批跑", 批跑PY)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)

    单元 = {"参数": ["tests/test_m1_builtins.py"]}
    命令 = m.单元参数(单元, [])
    r类 = [a for a in 命令 if a.startswith("-r")]
    assert len(r类) == 1, f"`-r` 只能有一个（多个会互相覆盖）：{r类}"
    assert r类[0] == "-rfEs", f"要 f/E/s 合在一个里：{r类[0]}"
    assert "-vv" in 命令, "`--durations=0` 没有 -vv 会藏掉 <5ms 的耗时"
    assert "--durations=0" in 命令
    assert "-q" not in 命令, "-q 会压掉进度行（每用例状态就没了）"

    # 基石那份也要是同一个形状：**单元参数这个函数里** `-r` 只许出现一次
    # （第 2 节 `跑串行` 里还有一个 `-rfEs`，那是另一条命令，不算）
    源码 = 批跑JSH.read_text(encoding="utf-8")
    起 = 源码.index("函数 单元参数")
    止 = 源码.index("\n函数 ", 起 + 1)
    片段 = 源码[起:止]
    assert 片段.count('命令.追加("-r') == 1, f"基石版也只能有一个 `-r`：\n{片段}"
    assert 片段.count('命令.追加("-vv")') == 1
    assert 片段.count('命令.追加("--durations=0")') == 1


# ---------------------------------------------------------------------------
# ② 解析口径：两版对同一份日志必须给同一个答案
# ---------------------------------------------------------------------------

def test_解析报告_真实日志() -> None:
    """拿**真 pytest 输出**喂给两版的 `--解析`，比结构化结果。

    这条同时钉住「`SKIPPED (原因)` 那一截」：夹具里有 skip / xfail / xpass 各一条，
    漏了原因那一截就会少三条、`跳过` 变 0 —— 而失败清单照样对得上。
    """
    日志 = tmp_bc_path("解析样本.log")
    r = _跑([sys.executable, "-m", "pytest", *夹具们[0:1], "-vv", "--tb=line",
             "-rfEs", "--durations=0", "-p", "no:cacheprovider"])
    assert "short test summary info" in r.stdout, r.stdout[-800:]
    日志.write_text(r.stdout, encoding="utf-8")

    py = _跑([sys.executable, str(批跑PY), "--解析", str(日志)])
    assert py.returncode == 0, py.stderr[-800:]
    基 = _跑(_基石() + ["--解析", str(日志)])
    assert 基.returncode == 0, 基.stderr[-800:]

    a = json.loads(py.stdout)
    b = json.loads(基.stdout)
    assert a == b, "两版解析结果不一致"

    # 🔴 M346 附带修复：参数化用例的节点名以 `]` 结尾，耗时行本身就是
    #    「结尾是 ] 且含 ::」—— 基石版曾走成进度行分支把耗时吞掉（用时 0.0，
    #    两版偶发不一致，CI 红过）。这里用固定样本钉住（不靠真 pytest 的耗时运气）。
    固定 = tmp_bc_path("解析_参数化.log")
    固定.write_text(
        "tests/x.py::test_参数化[1] PASSED                      [ 37%]\n"
        "tests/x.py::test_参数化[2] PASSED                      [ 50%]\n"
        "\n"
        "0.01s setup    tests/x.py::test_参数化[1]\n"
        "0.01s call     tests/x.py::test_参数化[1]\n"
        "0.02s call     tests/x.py::test_参数化[2]\n"
        "\n"
        "2 passed in 0.05s\n", encoding="utf-8")
    py2 = _跑([sys.executable, str(批跑PY), "--解析", str(固定)])
    assert py2.returncode == 0, py2.stderr[-800:]
    基2 = _跑(_基石() + ["--解析", str(固定)])
    assert 基2.returncode == 0, 基2.stderr[-800:]
    a2, b2 = json.loads(py2.stdout), json.loads(基2.stdout)
    assert a2 == b2, "参数化用例耗时行被吞（两版解析不一致）"
    用时2 = {u["节点"]: u["用时"] for u in b2["用例"]}
    assert 用时2["tests/x.py::test_参数化[1]"] == 0.02, 用时2
    assert 用时2["tests/x.py::test_参数化[2]"] == 0.02, 用时2

    # —— 内容本身也得对（不然「两边一样地错」也算过）——
    状态 = {}
    for u in a["用例"]:
        状态[u["节点"]] = u["状态"]
    前缀 = 夹具们[0] + "::test_"
    assert 状态[前缀 + "乙_会红"] == "失败"
    assert 状态[前缀 + "丙_夹具会炸"] == "错误"
    assert 状态[前缀 + "丁_跳过"] == "跳过"
    assert 状态[前缀 + "戊_xfail"] == "跳过"
    assert 状态[前缀 + "己_xpass"] == "通过", "xpass 记「通过」是 junit 时代的口径"
    assert len(a["用例"]) == 8, f"夹具一共 8 条，少了就是漏行：{sorted(状态)}"
    assert a["结束"] is True
    assert a["失败"] == [前缀 + "乙_会红", 前缀 + "丙_夹具会炸"]


def test_解析报告_收集错误() -> None:
    """整个文件收集失败（语法错）也要进失败清单。

    这种**没有进度行**，只在短摘要里留一行 `ERROR tests/x.py`（连 `::` 都没有）。
    只认进度行的话，「整个文件没导进来」会被报成「没有失败」—— 最坏的假绿。

    样本是**真实 pytest 输出**（2026-12-13 在 Windows 上抓的，只把绝对路径改成
    `tests/…`）：不现场造语法错文件，免得仓库里躺一份编不过的 `.py`。
    """
    样本 = """============================= test session starts =============================
collecting ... collected 0 items / 1 error

=================================== ERRORS ====================================
_______________________ ERROR collecting tests/坏文件.py ________________________
E     File "tests/坏文件.py", line 4
E       def 坏函数(
E              ^
E   SyntaxError: '(' was never closed
=========================== short test summary info ===========================
ERROR tests/坏文件.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
============================== 1 error in 3.77s ===============================
"""
    日志 = tmp_bc_path("解析_收集错误.log")
    日志.write_text(样本, encoding="utf-8")

    py = _跑([sys.executable, str(批跑PY), "--解析", str(日志)])
    基 = _跑(_基石() + ["--解析", str(日志)])
    assert py.returncode == 0, py.stderr[-800:]
    assert 基.returncode == 0, 基.stderr[-800:]
    a, b = json.loads(py.stdout), json.loads(基.stdout)
    assert a == b, "收集错误这块两版不一致"
    assert a["失败"] == ["tests/坏文件.py"], a["失败"]
    assert a["结束"] is True, "收尾行 `1 error in 3.77s` 要认出来"
    assert [u["状态"] for u in a["用例"]] == ["错误"], "收集错误该记「错误」"
    assert a["计数"] == {"通过": 0, "失败": 1, "跳过": 0}, a["计数"]


def test_解析报告_超过一分钟() -> None:
    """跑满 60 秒的轮次，收尾行后面会多挂一个括号 —— 别把它当成「没跑完」。

    pytest 的形状是两条：
        `563 passed, 5 skipped in 281.02s`            （< 60 秒）
        `563 passed, 5 skipped in 281.02s (0:04:41)`  （≥ 60 秒）

    🔴 漏了括号那一截，**每个慢单元都会被判成「没跑到收尾」**，于是逐个串行补跑 ——
    实测一次全量白跑 30 秒起。这个坑是 M293 跑全量才撞出来的（小样本永远碰不到）。
    """
    样本 = """============================= test session starts =============================
collecting ... collected 3 items

tests/x.py::test_甲 PASSED                                              [ 33%]
tests/x.py::test_乙 SKIPPED (故意跳过)                                   [ 66%]
tests/x.py::test_丙 PASSED                                              [100%]

============================== slowest durations ==============================
0.10s call     tests/x.py::test_丙
0.05s call     tests/x.py::test_甲

=========================== short test summary info ===========================
SKIPPED [1] tests/x.py:7: 故意跳过
==================== 2 passed, 1 skipped in 281.02s (0:04:41) ====================
"""
    日志 = tmp_bc_path("解析_超一分钟.log")
    日志.write_text(样本, encoding="utf-8")
    py = _跑([sys.executable, str(批跑PY), "--解析", str(日志)])
    基 = _跑(_基石() + ["--解析", str(日志)])
    assert py.returncode == 0, py.stderr[-800:]
    assert 基.returncode == 0, 基.stderr[-800:]
    a, b = json.loads(py.stdout), json.loads(基.stdout)
    assert a == b, "带 `(0:04:41)` 的收尾行两版不一致"
    assert a["结束"] is True, "60 秒以上的收尾行没认出来"
    assert a["计数"] == {"通过": 2, "失败": 0, "跳过": 1}, a["计数"]
    assert [u["状态"] for u in a["用例"]] == ["通过", "跳过", "通过"]
    assert a["用例"][2]["用时"] == 0.1, "耗时行要对到节点上"


def test_解析报告_带空格与换行的节点名() -> None:
    """🔴 两种「看着不像会出事」的节点名，实测各吃掉一批用例（M293 跑全量才撞出来）。

    1. **节点名里有空格**：参数化 id 是**实参的文本**，
       `test_x[    x = 1\n    x += 5\n-名字 = 值]` —— 用 `\\S*` 卡到第一个空格就停。
       实测 4854 行里 **648 行**（13% 的用例）匹配不上，而失败清单照样对得上。
    2. **原因里有换行**：`SKIPPED (要 Windows` 换行 `桌面…)`，进度行被劈成两行。
       实测 124 行是这种。

    两条都是靠「计数核对」才现形的 —— 所以这里连 `计数不符` 一起钉。
    """
    样本 = (
        "============================= test session starts =============================\n"
        "collecting ... collected 3 items\n"
        "\n"
        "tests/x.py::test_参数[    x = 1\\n    x += 5\\n-名字 = 值] PASSED [ 33%]\n"
        "tests/x.py::test_长原因 SKIPPED (要 Windows\n"
        "桌面（CI 上是空白，见 CHANGELOG）)                       [ 66%]\n"
        "tests/x.py::test_普通 PASSED [100%]\n"
        "\n"
        "============================== slowest durations ==============================\n"
        "0.07s call     tests/x.py::test_普通\n"
        "\n"
        "=========================== short test summary info ===========================\n"
        "SKIPPED [1] tests/x.py:7: 要 Windows 桌面\n"
        "======================= 2 passed, 1 skipped in 0.31s =========================\n"
    )
    日志 = tmp_bc_path("解析_怪节点名.log")
    日志.write_text(样本, encoding="utf-8")

    py = _跑([sys.executable, str(批跑PY), "--解析", str(日志)])
    基 = _跑(_基石() + ["--解析", str(日志)])
    assert py.returncode == 0, py.stderr[-800:]
    assert 基.returncode == 0, 基.stderr[-800:]
    a, b = json.loads(py.stdout), json.loads(基.stdout)
    assert a == b, "怪节点名这块两版不一致"
    assert len(a["用例"]) == 3, f"三条都应该数出来：{[u['节点'] for u in a['用例']]}"
    assert [u["状态"] for u in a["用例"]] == ["通过", "跳过", "通过"]
    assert a["计数"] == {"通过": 2, "失败": 0, "跳过": 1}, a["计数"]
    assert a["用例"][2]["用时"] == 0.07, "耗时行要对到节点上"


# ---------------------------------------------------------------------------
# ③ 排班逐字相同（切块 + 合并两条分支都要走到）
# ---------------------------------------------------------------------------

def test_排班逐字相同() -> None:
    """同一条台账 ⇒ 同一份排班（打印的文本 + 对拍 JSON 的「计划」）。"""
    文件们 = 真文件们 + 夹具们
    参数 = ["--看排班", "-n", "4", "--只这些", *文件们]

    py计划 = tmp_bc_path("计划_py.json")
    基计划 = tmp_bc_path("计划_js.json")
    台账py = _造台账(文件们, 厚文件=文件们[0], 标签="排班py")
    台账基 = _造台账(文件们, 厚文件=文件们[0], 标签="排班js")
    a = _跑([sys.executable, str(批跑PY), *参数, "--台账", str(台账py),
             "--对拍", str(py计划)])
    assert a.returncode == 0, a.stderr[-1500:]
    b = _跑(_基石() + [*参数, "--台账", str(台账基), "--对拍", str(基计划)])
    assert b.returncode == 0, b.stderr[-1500:] + b.stdout[-1500:]

    assert _归一(a.stdout) == _归一(b.stdout), "排班打印不一致"

    ja, jb = _读json(py计划), _读json(基计划)
    assert ja["计划"] == jb["计划"], "派活顺序不一致"
    assert ja["成本"] == jb["成本"], "成本（浮点位模式）不一致"
    assert (ja["项数"], ja["文件数"], ja["单元数"]) == \
           (jb["项数"], jb["文件数"], jb["单元数"])

    # 两条分支真的都走到了 —— 否则「排班相同」是句空话
    名们 = ja["计划"]
    assert any("·1/" in 名 for 名 in 名们), f"没走到切块那支：{名们}"
    assert any(名.startswith("批") for 名 in 名们), f"没走到合并那支：{名们}"


# ---------------------------------------------------------------------------
# ④ 失败清单逐字相同（真跑一轮）
# ---------------------------------------------------------------------------

#: 最近一轮的原始输出（诊断用：CI 上出问题时，报错里要看得见批跑自己说了什么）
最近: dict[str, subprocess.CompletedProcess] = {}


def _诊断(标签: str) -> str:
    r = 最近.get(标签)
    if r is None:
        return "（没有记录）"
    return (f"\n--- {标签} 退出码 {r.returncode} ---\n"
            f"{r.stdout[-1800:]}\n--- stderr ---\n{r.stderr[-800:]}")


def _跑一轮(命令: list[str], 标签: str, 额外环境: dict | None = None) -> dict:
    台账 = _造台账(夹具们, 厚文件=夹具们[0], 标签=f"跑_{标签}")
    对拍 = tmp_bc_path(f"结果_{标签}.json")
    r = _跑(命令 + ["--只并行", "-n", "2", "--台账", str(台账),
                    "--对拍", str(对拍), "--只这些", *夹具们], 额外环境=额外环境)
    最近[标签] = r
    assert r.returncode in (0, 1), f"{标签} 退出码 {r.returncode}：\n" + _诊断(标签)
    assert 对拍.is_file(), f"{标签} 没产出对拍文件" + _诊断(标签)
    return _读json(对拍)


def test_失败清单逐字相同() -> None:
    """同一批夹具、同一批失败的用例 ⇒ 两版的失败清单一条不差、顺序也一样。"""
    # M345：两版互不依赖（各自台账标签不同），并行起省一半墙钟、结论不变
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as 池:
        f_基 = 池.submit(_跑一轮, _基石(), "js")
        f_参 = 池.submit(_跑一轮, [sys.executable, str(批跑PY)], "py")
        基, 参考 = f_基.result(), f_参.result()

    assert 参考["用例"] > 0, "批跑一条用例都没跑到 —— " + _诊断("py")
    for 键 in ("失败", "用例", "通过", "跳过", "计数不符"):
        assert 基[键] == 参考[键], f"「{键}」不一致：{参考[键]} vs {基[键]}" + _诊断("py")
    assert 参考["失败"] == [
        "tests/_批跑对拍/对拍_有红.py::test_丙_夹具会炸",
        "tests/_批跑对拍/对拍_有红.py::test_乙_会红",
    ], "失败清单本身就不对（排序按节点，与完成先后无关）"
    assert 参考["计数不符"] == [], "解析漏了行、条数对不上"


def test_树遍历宿主也一致() -> None:
    """同一份脚本在**树遍历宿主**上也要给出同一份结果。

    🔴 别省这条：`tools/批跑.jsh` 的第一版用了 `(?m)` 内联标志 —— Python 宿主认，
    Rust 宿主（自己的正则引擎）报 E2005。这种分歧语料看不见，只有真跑一遍才知道。
    """
    if not _有发行宿主():
        pytest.skip("没有 Rust 发行宿主，两路一样，没得比")
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as 池:
        f_发 = 池.submit(_跑一轮, _基石(), "js2")
        f_树 = 池.submit(_跑一轮, _树遍历(), "walk")
        发行, 树 = f_发.result(), f_树.result()
    for 键 in ("失败", "用例", "通过", "跳过", "计数不符"):
        assert 树[键] == 发行[键], f"树遍历与发行宿主「{键}」不一致"


def test_颜色不会打乱解析() -> None:
    """🔴 环境逼出彩色输出时，批跑照样要数得对（M293 在 CI 上被打红才补的这条）。

    GitHub Actions 的环境会让**子进程**输出带 ANSI 转义：
    `… <ESC>[32mPASSED`、`<ESC>[31mFAILED …` —— 于是进度行和短摘要**一条都认不出来**，
    用例数变 0、失败清单变空，而**本机永远复现不了**（没有 tty 就不上色）。
    修法是给「要解析的日志」一律 `--color=no`（命令行优先于环境变量）。

    这条判据就是把 `PY_COLORS=1` 塞进环境，要求**结果与没颜色时逐字相同**。
    """
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as 池:
        f_干 = 池.submit(_跑一轮, [sys.executable, str(批跑PY)], "无色")
        f_彩 = 池.submit(_跑一轮, [sys.executable, str(批跑PY)], "有色",
                         额外环境={"PY_COLORS": "1", "FORCE_COLOR": "1"})
        干, 彩 = f_干.result(), f_彩.result()
    for 键 in ("失败", "用例", "通过", "跳过"):
        assert 彩[键] == 干[键], f"上色之后「{键}」就变了：{彩[键]} vs {干[键]}"
    assert 彩["用例"] > 0, "上色那轮一条用例都没跑到 —— " + _诊断("有色")
    assert 彩["失败"] == [
        "tests/_批跑对拍/对拍_有红.py::test_丙_夹具会炸",
        "tests/_批跑对拍/对拍_有红.py::test_乙_会红",
    ], "上色之后失败清单空了 —— 多半是 `--color=no` 被谁拿掉了"


def test_缺pytest_timeout要说人话() -> None:
    """子 pytest 不认 `--timeout` 时，批跑要**指名道姓**说「多半没装 pytest-timeout」。

    来由（真事，M293 连红两轮 CI）：CI 的 `pip install pytest pytest-xdist` 里**没有**
    `pytest-timeout`，于是每个单元一启动就退码 4、一行收尾都没有 ——
    症状是「用例 0、失败清单空」，看着像解析坏了，其实是**参数都不认**。
    本机 venv 里装着那个包，所以本地永远复现不了。

    这里用 `PYTEST_ADDOPTS=-p no:timeout` 把插件在**子进程里**关掉来复现（不碰本机环境）。
    """
    台账 = _造台账(夹具们, 厚文件=夹具们[0], 标签="缺插件")
    对拍 = tmp_bc_path("缺插件.json")
    r = _跑([sys.executable, str(批跑PY), "--只并行", "-n", "1",
             "--台账", str(台账), "--对拍", str(对拍), "--只这些", *夹具们],
            额外环境={"PYTEST_ADDOPTS": "-p no:timeout"})
    assert "pytest-timeout" in r.stdout, "没给出「多半没装 pytest-timeout」这句人话：\n" \
        + r.stdout[-1500:]


# ---------------------------------------------------------------------------
# ⑤ 墙钟差 ≤5%（这条断言的是墙上时间 ⇒ 串行节）
# ---------------------------------------------------------------------------

@pytest.mark.计时
def test_墙钟差不超过五个百分点() -> None:
    """同一台机器、同一个子集：基石版（发行宿主）不许比 Python 版慢 5% 以上。

    ⚠️ 比的是**两版自己报的「墙钟」**（都从派活前开始计时，不含解释器启动），
    不是外面掐的表 —— 那样子集只有几秒，启动开销就把差别淹了。

    ⚠️ **只用发行宿主判**：树遍历宿主慢是解释器本身慢（实测同一轮 8.5 → 9.7 秒，
    +14%），那不是批跑逻辑的问题；`test_树遍历宿主也一致` 已经管住那一路的结论。
    """
    if not _有发行宿主():
        pytest.skip("没有 Rust 发行宿主 —— 墙钟这条只在发行宿主上判")
    参数 = ["--只并行", "-n", "4", "--只这些", *真文件们]

    def 跑一个(命令: list[str], 标签: str) -> float:
        台账 = _造台账(真文件们, 厚文件=真文件们[0], 标签=f"墙钟_{标签}")
        对拍 = tmp_bc_path(f"墙钟_{标签}.json")
        r = _跑(命令 + 参数 + ["--台账", str(台账), "--对拍", str(对拍)])
        assert r.returncode in (0, 1), r.stderr[-1500:]
        assert 对拍.is_file(), f"{标签} 没产出对拍文件：\n{r.stdout[-1500:]}"
        return _读json(对拍)["墙钟"]

    # 交错取样 + 每档取 min：中途一阵负载只会抬高某一档，取 min 才稳
    # （AGENTS §1 第 3 条那条「比值判据被负载抬成假红」的教训）
    py秒 = min(跑一个([sys.executable, str(批跑PY)], f"py{i}") for i in (1, 2))
    基秒 = min(跑一个(_基石(), f"js{i}") for i in (1, 2))
    assert py秒 > 1.0, f"子集太小（{py秒:.1f} 秒），5% 没有判别力"
    差 = (基秒 - py秒) / py秒
    assert 差 <= 0.05, (f"基石版比 Python 版慢 {差 * 100:.1f}%"
                        f"（{py秒:.2f}s → {基秒:.2f}s），超出 5%")
