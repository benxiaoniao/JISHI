# -*- coding: utf-8 -*-
"""M335 · 本地包搜索路径 + 内置模块跨包实例统一（五项目反馈站）。

| 来源 | 现象 | 本文件判据 |
|---|---|---|
| 基石数据库 **W16** | 从任意 cwd 跑 `jishi d:/.../tools/自检.jsh` 只搜 cwd，找不到仓库根 `.jishi/packages` | 脚本目录及向上找 `.jishi/packages`；任一 cwd 两宿主三执行器跑通；最近一层先赢；cwd / `JISHI_PKG_ROOTS` 回落不回归 |
| 营造框架 **N13** | 包内 `导入 数据库` 与脚本里的 `数据库` 不是同一实例/句柄表（句柄传过去报「库还没打开」） | 同一次执行里模块实例按名缓存（每次执行一份）：包开脚本用 / 脚本开包用 / `包.加载` 动态加载双向共享句柄表，关库两边一致；参数/日志/数据库重复导入与别名共享；跨次运行不串 |
| 同名本地包 | 本地包与基石库模块同名时不能混成一份实例 | 本地包 `统计` 与基石库 `统计` 同次执行共存，各自函数正确 |
| 七个基石库模块 | 别名导入必须拿到同一份模块对象（`是` 为真） | `统计/容器/迭代/参数/中文/训练/数据库` 全部身份一致 |

📌 夹具在 `tests/fixtures/m335_工程/`（`package_src/` + `scripts/`）；每个用例
   都拷进 `tmp_path` 再跑，不碰仓库目录。cwd 一律放到无关目录，专考「向上找」。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import rust_exe_path                      # noqa: E402

RUST = rust_exe_path()
FIX = ROOT / "tests" / "fixtures" / "m335_工程"


def _需要rust():
    if not RUST.is_file():
        pytest.skip("没有编出 jishi-rs（Rust 宿主做对拍与运行期判据）")


def _环境(家: Path | None = None, 额外: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["JISHI_NO_GUI"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("JISHI_PKG_ROOTS", None)
    env.pop("JISHI_NO_JISHILIB", None)
    if 家 is not None:
        env["HOME"] = str(家)
        env["USERPROFILE"] = str(家)
    if 额外:
        env.update(额外)
    return env


def _跑(参: list, cwd: Path, 家: Path, 额外: dict | None = None,
       超时: int = 180) -> dict:
    r = subprocess.run([str(x) for x in 参], cwd=str(cwd),
                       env=_环境(家, 额外), capture_output=True, input=b"",
                       timeout=超时)
    return {
        "rc": r.returncode,
        "out": r.stdout.decode("utf-8", "replace").replace("\r\n", "\n"),
        "err": r.stderr.decode("utf-8", "replace").replace("\r\n", "\n"),
    }


def _py(脚本: Path, cwd: Path, 家: Path, 参: tuple = (),
        额外: dict | None = None) -> dict:
    return _跑([sys.executable, "-m", "oracle.jishi.cli", str(脚本), *参],
              cwd, 家, 额外)


def _rs(脚本: Path, cwd: Path, 家: Path, 额外: dict | None = None) -> dict:
    return _跑([RUST, str(脚本)], cwd, 家, 额外)


def _三执行器一致(脚本: Path, cwd: Path, 家: Path) -> None:
    r = _py(脚本, cwd, 家, ("--全部执行器",))
    assert r["rc"] == 0, f"全部执行器 rc={r['rc']}\n{r['out']}\n{r['err']}"
    assert "3 个（全部可用）" in r["out"], r["out"][:800]
    assert "✅ 3 个执行器输出**逐字一致**" in r["out"], r["out"][:1200]


def _两宿主一致(脚本: Path, cwd: Path, 家: Path,
                额外: dict | None = None) -> str:
    # M345：两宿主互不依赖（脚本只读夹具/各写各的临时库），并行起
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as 池:
        f_a = 池.submit(_py, 脚本, cwd, 家, (), 额外)
        f_b = 池.submit(_rs, 脚本, cwd, 家, 额外)
        a, b = f_a.result(), f_b.result()
    assert a["rc"] == 0, f"Python 宿主 rc={a['rc']}：\n{a['out']}\n{a['err']}"
    assert b["rc"] == 0, f"Rust 宿主 rc={b['rc']}：\n{b['out']}\n{b['err']}"
    assert a["out"] == b["out"], (
        f"两宿主输出不同：\n--- Python ---\n{a['out']}\n--- Rust ---\n{b['out']}")
    return a["out"]


def _建工程(tmp: Path) -> tuple[Path, Path, Path]:
    """把 `m335_工程` 夹具拷成临时工程：`.jishi/packages/` + `tools/`。"""
    工程 = tmp / "工程"
    (工程 / ".jishi" / "packages").mkdir(parents=True)
    (工程 / "tools").mkdir(parents=True)
    for d in FIX.joinpath("package_src").iterdir():
        shutil.copytree(d, 工程 / ".jishi" / "packages" / d.name)
    for f in FIX.joinpath("scripts").iterdir():
        shutil.copy(f, 工程 / "tools" / f.name)
    别处 = tmp / "别处"
    别处.mkdir()
    家 = tmp / "空家"
    家.mkdir()
    return 工程, 别处, 家


def _写包(包目录: Path, 名: str, 版本: str, 源码: str) -> None:
    包目录.mkdir(parents=True, exist_ok=True)
    import json
    (包目录 / "包.json").write_text(
        json.dumps({"名字": 名, "版本": 版本, "描述": "M335 临时夹具"},
                   ensure_ascii=False),
        encoding="utf-8", newline="\n")
    (包目录 / f"{名}.jsh").write_text(源码, encoding="utf-8", newline="\n")


# ---------------------------------------------------------------------------
# W16：本地包搜索路径 —— 脚本目录及向上
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("脚本,期望", [
    ("用包.jsh", ["用包: 42", "版本: 小包-0.1.0"]),
    ("包加载.jsh", ["包加载: 42", "门面版本: 小包-0.1.0"]),
])
def test_W16_任意cwd找工程根包_两宿主三执行器(tmp_path, 脚本, 期望):
    """基石数据库 W16：从无关目录跑 `工程/tools/脚本.jsh`，包在工程根。

    `用包.jsh` 走编译期 `导入 小包 从 本地包`；`包加载.jsh` 走运行期
    `包.加载("小包")` —— 两条路都要按「脚本目录及向上」找，同一口径。
    """
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    脚本路径 = 工程 / "tools" / 脚本
    _三执行器一致(脚本路径, 别处, 家)
    出 = _两宿主一致(脚本路径, 别处, 家)
    assert 出 == "\n".join(期望) + "\n", 出


def test_W16_深层子目录逐级向上(tmp_path):
    """脚本在 `工程/a/b/c/`：要沿父目录一路爬到工程根的 `.jishi/packages`。"""
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    深 = 工程 / "a" / "b" / "c"
    深.mkdir(parents=True)
    脚本 = 深 / "用包.jsh"
    shutil.copy(工程 / "tools" / "用包.jsh", 脚本)
    _三执行器一致(脚本, 别处, 家)
    出 = _两宿主一致(脚本, 别处, 家)
    assert "用包: 42" in 出 and "版本: 小包-0.1.0" in 出, 出


def test_W16_最近一层先赢(tmp_path):
    """脚本目录往上有多层 `.jishi/packages` 时，离脚本最近的那层先赢。"""
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    子 = 工程 / "子"
    _写包(子 / ".jishi" / "packages" / "小包", "小包", "9.9.9",
         "函数 加一(x)：\n    返回 x + 100\n\n函数 版本()：\n    返回 \"近层\"\n")
    脚本 = 子 / "用.jsh"
    脚本.write_text(
        "导入 小包 从 本地包\n打印(小包.加一(1), 小包.版本())\n",
        encoding="utf-8", newline="\n")
    _三执行器一致(脚本, 别处, 家)
    assert _两宿主一致(脚本, 别处, 家) == "101 近层\n"

    # 工程根 tools/ 的脚本离根近 —— 仍拿根上的小包（0.1.0）
    根脚本 = 工程 / "tools" / "用包.jsh"
    assert _两宿主一致(根脚本, 别处, 家) == "用包: 42\n版本: 小包-0.1.0\n"


def test_W16_cwd与额外根回落不回归(tmp_path):
    """向上找是**新增**，不能把原来的 cwd / `JISHI_PKG_ROOTS` 回落弄坏。"""
    _需要rust()
    家 = tmp_path / "空家"
    家.mkdir()
    别处 = tmp_path / "别处"
    别处.mkdir()

    源 = "函数 加一(x)：\n    返回 x + 1\n\n函数 版本()：\n    返回 \"回落\"\n"
    脚本 = 别处 / "用.jsh"
    脚本.write_text(
        "导入 小包 从 本地包\n打印(小包.加一(41), 小包.版本())\n",
        encoding="utf-8", newline="\n")

    # ① cwd 下有 .jishi/packages
    工作区 = tmp_path / "工作区"
    _写包(工作区 / ".jishi" / "packages" / "小包", "小包", "0.1.0", 源)
    assert _两宿主一致(脚本, 工作区, 家) == "42 回落\n"

    # ② 只有 JISHI_PKG_ROOTS 指着的额外根有包（cwd/脚本链上都没有）
    额外根 = tmp_path / "额外根"
    _写包(额外根 / "小包", "小包", "0.1.0", 源)
    a = _py(脚本, 别处, 家, 额外={"JISHI_PKG_ROOTS": str(额外根)})
    b = _rs(脚本, 别处, 家, 额外={"JISHI_PKG_ROOTS": str(额外根)})
    assert a["rc"] == 0 and b["rc"] == 0, (a, b)
    assert a["out"] == b["out"] == "42 回落\n"


def test_W16_同名本地包不与基石库模块混用(tmp_path):
    """本地包与基石库模块同名（`统计`）时，`$造模块` 缓存不能把两者混成一份。"""
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    _写包(工程 / ".jishi" / "packages" / "统计", "统计", "0.1.0",
         "函数 求和(列)：\n    返回 99\n")
    两种顺序 = {
        "先本地后基石库": (
            "导入 统计 从 本地包\n导入 统计 为 统\n"
            "打印(统计.求和([1, 2]), 统.求和([1, 2]))\n"),
        "先基石库后本地": (
            "导入 统计 为 统\n导入 统计 从 本地包\n"
            "打印(统计.求和([1, 2]), 统.求和([1, 2]))\n"),
    }
    for 名, 源 in 两种顺序.items():
        脚本 = 工程 / "tools" / f"同名_{名}.jsh"
        脚本.write_text(源, encoding="utf-8", newline="\n")
        _三执行器一致(脚本, 别处, 家)
        assert _两宿主一致(脚本, 别处, 家) == "99 3\n", 名


# ---------------------------------------------------------------------------
# N13：内置模块跨包实例统一（同一次执行一份实例）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("脚本,期望", [
    ("包开脚本用.jsh",
     "表: ['账']\n脚本插入: 2\n包查条数: 2\n脚本查询: 2\n关闭后: 已不可用\n"),
    ("脚本开包用.jsh",
     "包插入: 1\n包表们: ['单']\n脚本条数: 1\n包关后脚本: 已不可用\n"),
    ("包加载跨包库.jsh",
     "动态加载表: ['表甲']\n脚本看表: ['表甲']\n动态关后: 已不可用\n"),
])
def test_N13_包与脚本数据库句柄双向共享(tmp_path, 脚本, 期望):
    """营造框架 N13：包内与脚本的 `数据库` 必须共用同一张句柄表。

    - 包开库、脚本查/插/关；
    - 脚本开库、包插/查/关；
    - `包.加载` 动态加载的包同样共享；
    关库后两边都立刻「已不可用」（不是一边还拿着旧句柄）。
    """
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    p = 工程 / "tools" / 脚本
    _三执行器一致(p, 别处, 家)
    assert _两宿主一致(p, 别处, 家) == 期望


def test_N13_重复导入与别名共享模块状态(tmp_path):
    """同一脚本里 `导入 X` + `导入 X 为 别名`：同一模块实例，状态互通。"""
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    库 = (tmp_path / "状态.db").as_posix()
    脚本 = 工程 / "tools" / "状态共享.jsh"
    脚本.write_text(f"""\
导入 参数
导入 参数 为 参2
导入 日志
导入 日志 为 日志2
导入 数据库
导入 数据库 为 库2
导入 路径
导入 文件

打印("同一模块:", 参数 是 参2, 日志 是 日志2, 数据库 是 库2)
令 p = 参数.新建("工具")
参数.选项(p, "名字", "默认")
令 r = 参2.解析(p, ["--名字", "甲"])
打印("参数:", r["名字"])

日志.设级别("静默")
打印("日志:", 日志2.取级别())
日志2.设前缀("[X]")
日志.设级别("信息")
日志.信息("带前缀")

令 db = "{库}"
如果 文件.文件存在(db)：
    文件.删除文件(db)
令 h = 数据库.打开(db)
数据库.建表(h, "表", ["甲"])
打印("库2:", 库2.表们(h))
数据库.关闭(h)
""", encoding="utf-8", newline="\n")
    _三执行器一致(脚本, 别处, 家)
    期望 = ("同一模块: 真 真 真\n参数: 甲\n日志: 静默\n"
            "[X] [信息] 带前缀\n库2: ['表']\n")
    assert _两宿主一致(脚本, 别处, 家) == 期望


def test_N13_七个基石库模块别名身份一致(tmp_path):
    """七个用基石写的标准库模块：别名导入拿到同一份实例（`是` 为真）。

    这条专门钉住 Rust `是基石库模块` 的名单（不只是编进二进制的三个，
    还有 `参数`/`容器`/`统计`/`迭代` —— Python 前端会把它们展开成 `$造模块`）。
    """
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    脚本 = 工程 / "tools" / "模块身份.jsh"
    脚本.write_text("""\
导入 统计
导入 统计 为 统2
导入 容器
导入 容器 为 容2
导入 迭代
导入 迭代 为 迭2
导入 参数
导入 参数 为 参2
导入 中文
导入 中文 为 中2
导入 训练
导入 训练 为 训2
导入 数据库
导入 数据库 为 库2
打印(统计 是 统2, 容器 是 容2, 迭代 是 迭2, 参数 是 参2, 中文 是 中2, 训练 是 训2, 数据库 是 库2)
""", encoding="utf-8", newline="\n")
    _三执行器一致(脚本, 别处, 家)
    assert _两宿主一致(脚本, 别处, 家) == "真 真 真 真 真 真 真\n"


def test_每次执行一份_同进程连跑两段不串(tmp_path):
    """模块缓存挂在执行器上：**每次执行一份**，同进程先跑一段再跑一段不串。"""
    _需要rust()
    工程, 别处, 家 = _建工程(tmp_path)
    库 = (tmp_path / "隔离.db").as_posix()
    脚本 = 工程 / "tools" / "隔离.jsh"
    脚本.write_text(f"""\
导入 日志
导入 日志 为 日志2
导入 参数
导入 参数 为 参2
导入 数据库
导入 数据库 为 库2
导入 文件

日志.设级别("静默")
打印("级别:", 日志.取级别(), 日志2.取级别())
令 p = 参数.新建("工具")
参数.选项(p, "名字", "默认")
打印("参数:", 参2.解析(p, ["--名字", "甲"])["名字"])
令 db = "{库}"
如果 文件.文件存在(db)：
    文件.删除文件(db)
令 h = 数据库.打开(db)
数据库.建表(h, "表", ["甲"])
打印("库:", 库2.表们(h))
数据库.关闭(h)
""", encoding="utf-8", newline="\n")
    码 = "\n".join([
        "import sys",
        f"sys.path.insert(0, {str(ROOT)!r})",
        "from oracle.jishi import engines",
        f"src = open({str(脚本)!r}, encoding='utf-8').read()",
        f"路径 = {str(脚本)!r}",
        "树1 = engines.跑树遍历(src, 路径)",
        "树2 = engines.跑树遍历(src, 路径)",
        "虚1 = engines.跑_python_vm(src, 路径)",
        "虚2 = engines.跑_python_vm(src, 路径)",
        "print('树一致:', 树1 == 树2, '虚一致:', 虚1 == 虚2)",
        "print(树2[0])",
        "assert 树1 == 树2 == 虚1 == 虚2",
        "assert 树2[0] == '级别: 静默 静默\\n参数: 甲\\n库: [\\'表\\']\\n'",
    ])
    r = _跑([sys.executable, "-c", 码], 别处, 家)
    assert r["rc"] == 0, f"{r['out']}\n{r['err']}"
    assert "树一致: True 虚一致: True" in r["out"], r["out"]
