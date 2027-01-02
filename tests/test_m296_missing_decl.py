# -*- coding: utf-8 -*-
"""M296 · 消音 ①：函数里漏写 `令` 的赋值，从此**报错**（B2）。

## 这一站在修什么

`中文字形数据集/基石语言缺口与期望.md` 的 B2，原话：

> 函数内漏写 `令` 的赋值**不报错**，但结果不可靠 —— 解码函数返回整幅全 0 的位图，
> 脚本照常跑完，只是所有距离都变成「到空白图的距离」。

清单自己写着「这是本清单里最值得改的一条」。改之前的样子：

```jishi
令 总 = 0
函数 加(数)：
    总 = 数        # 漏了 `令` —— 悄悄成了这个函数的局部变量
加(5)
打印(总)           # 0，一声不响
```

`令 X = …` 与裸 `X = …` 在语法树上**完全一样**（`decl` 字段是 M296 才加的），
所以收集期根本分不出「这是声明」还是「漏写」—— 于是它静默地变成了局部变量。

## 判据分四类

1. **该报的报**：函数里第一次出现某个名字却没写 `令` ⇒ `E0306`（编译期，不是警告）。
2. **不该报的不报**：`令` 过之后再赋值、形参、遍历变量、`全局` 声明、
   模块顶层、类体、内部脱糖（`$tmp` / `__遍历项_N__` / `用` 的上下文变量）——
   一律不报。**误报比漏报贵**：漏报只是少挡一次，误报会让正确的代码编不过。
3. **四个宿主同一句话**：Python VM / 树遍历 / Rust VM / Rust 前端的报错文本**逐字相同**
   （`check_engines` 比的就是这个）。
4. **仓库语料零违规**：普查（`tools/survey_m296.py`）必须一直是 0 ——
   这条判据的意义是「以后新写的语料也得守规矩」，而不是「当时改干净了就算」。
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

sys.path.insert(0, str(ROOT))

from oracle.jishi import declcheck                                    # noqa: E402
from oracle.jishi import ast_nodes as A                               # noqa: E402
from oracle.jishi.ast_nodes import Assign                             # noqa: E402
from oracle.jishi.parser import parse_source                          # noqa: E402

需要exe = pytest.mark.skipif(
    not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）"
)


def _临时(源码: str) -> Path:
    """写进临时文件（**文件名由内容决定**：报错文本里带路径，随机名会让对拍假红）。"""
    import hashlib

    路径 = Path(tempfile.gettempdir()) / (
        f"jishi_m296_{hashlib.md5(源码.encode('utf-8')).hexdigest()[:12]}.jsh")
    路径.write_text(源码, encoding="utf-8", newline="\n")
    return 路径


def _跑py(源码: str, 前端: "str | None" = None):
    """跑 Python 侧 CLI → `(退出码, stdout, stderr)`。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if 前端:
        env["JISHI_FRONTEND"] = 前端
    else:
        env.pop("JISHI_FRONTEND", None)
    r = subprocess.run(
        [sys.executable, "-m", "oracle.jishi.cli", str(_临时(源码))],
        capture_output=True, env=env, cwd=str(ROOT), timeout=180)
    return (r.returncode,
            r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


def _跑rs(源码: str):
    """跑 Rust 宿主 → `(退出码, stdout, stderr)`。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([str(EXE), str(_临时(源码))],
                       capture_output=True, env=env, timeout=180)
    return (r.returncode,
            r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


# ---------------------------------------------------------------------------
# ① 该报的报
# ---------------------------------------------------------------------------

#: B2 的原形：本意是改外层的 `总`，结果悄悄成了一个局部变量
_漏写 = """令 总 = 0

函数 加(数)：
    总 = 数

加(5)
打印(总)
"""


def test_函数里漏写令报错():
    """B2 的原形 —— 改之前它打出 `0`、一声不响。"""
    码, 出, 错 = _跑py(_漏写)
    assert 码 == 1, (码, 出, 错)
    assert "E0306" in 错
    assert "函数里漏写 `令`" in 错
    assert "给「总」赋值前要先 `令` 一个" in 错
    # 位置指的是**赋值处那个名字**
    assert ":4:5" in 错


def test_提示要说清三种本意():
    """提示按「这个名字在别处是什么」分三档 —— B2 的场景是「模块顶层有同名」。"""
    _, _, 错 = _跑py(_漏写)
    assert "模块顶层已经有一个「总」" in 错
    assert "`全局 总`" in 错


def test_外层函数里的同名_另一种提示():
    源码 = """函数 外()：
    令 甲 = 1

    函数 内()：
        甲 = 2
        返回 甲

    返回 内()

打印(外())
"""
    码, 出, 错 = _跑py(源码)
    assert 码 == 1 and 出 == "", (码, 出, 错)
    assert "外层函数里已经有一个「甲」" in 错
    assert "基石没有「改外层局部变量」的写法" in 错


def test_干净的名字_第三种提示():
    源码 = """函数 f()：
    临时 = 1
    返回 临时

打印(f())
"""
    _, _, 错 = _跑py(源码)
    assert "这是函数里第一次出现「临时」" in 错


def test_裸解包赋值也算漏写():
    """`甲, 乙 = 1, 2` 走的是另一个解析入口（`try_parse_tuple_assign`），
    但它同样是「没写 `令`」—— 只修一个入口等于没修。"""
    源码 = """函数 f()：
    甲, 乙 = 1, 2
    返回 甲 + 乙

打印(f())
"""
    码, _, 错 = _跑py(源码)
    assert 码 == 1 and "E0306" in 错, 错


def test_复合赋值也算漏写():
    """`总 += 1`（函数里第一次出现）以前是**运行期** E0301，
    现在是编译期 E0306 —— 报得更早、说得更准。"""
    源码 = """令 总 = 0

函数 加()：
    总 += 1

加()
打印(总)
"""
    码, _, 错 = _跑py(源码)
    assert 码 == 1 and "E0306" in 错, 错


# ---------------------------------------------------------------------------
# ② 不该报的不报（误报比漏报贵）
# ---------------------------------------------------------------------------

不报们 = {
    "令过之后累加": """函数 累加(项们)：
    令 和 = 0
    遍历 项 在 项们：
        和 = 和 + 项
    返回 和

打印(累加([1, 2, 3]))
""",
    "全局声明": """令 总 = 0

函数 加(数)：
    全局 总
    总 = 总 + 数

加(5)
加(2)
打印(总)
""",
    "形参重新赋值": """函数 f(x)：
    x = x + 1
    返回 x

打印(f(1))
""",
    "遍历变量": """函数 f(表)：
    令 出 = []
    遍历 项 在 表：
        项 = 项 * 2
        出.追加(项)
    返回 出

打印(f([1, 2]))
""",
    "模块顶层裸赋值": """x = 1
y = x + 1
打印(y)
""",
    "类体裸赋值": """类 甲：
    名字 = "甲"
    数 = 1

打印(甲.数)
""",
    "解包遍历": """函数 f()：
    令 出 = []
    遍历 甲, 乙 在 [[1, 2], [3, 4]]：
        出.追加(甲 + 乙)
    返回 出

打印(f())
""",
    "如果分支里改外层": """函数 f(旗)：
    令 值 = 0
    如果 旗：
        值 = 1
    否则：
        值 = 2
    返回 值

打印(f(真), f(假))
""",
    "尝试捕获的名字": """函数 f()：
    尝试：
        抛出 值错误("试")
    捕获 值错误 为 e：
        打印(e.类型)
    返回 1

打印(f())
""",
}


@pytest.mark.parametrize("名字", sorted(不报们))
def test_不该报的不报(名字):
    码, 出, 错 = _跑py(不报们[名字])
    assert 码 == 0, (名字, 码, 出, 错)
    assert "E0306" not in 错, (名字, 错)


def test_内部脱糖的名字不算漏写():
    """解析期脱糖造出来的 `Assign`（`$tmp` / `__遍历项_N__` / `用` 的上下文变量）
    一律 `decl=True` —— 它们不是用户写的，不该被要求补 `令`。

    ⚠️ 这条判据盯的是 `Assign.decl` 的**默认值**：默认必须是 `True`。
    全项目有十几处代码在**造** `Assign` 节点，默认 `False` 会让那些内部名字
    全被判成「漏写 `令`」（用户根本写不出 `$tmp`，报错也看不懂）。
    """
    assert Assign(target=A.Name(id="x", line=1, col=1), op="=",
                  value=A.Num(value=1, line=1, col=1), line=1, col=1).decl is True


def test_解析器记对了decl():
    prog = parse_source("令 a = 1\nb = 2\n", "x.jsh")
    a, b = prog.body
    assert isinstance(a, Assign) and a.decl is True
    assert isinstance(b, Assign) and b.decl is False
    # 遍历的解包脱糖是「声明」——`遍历 甲, 乙 在 …` 本来就是在绑名字
    prog = parse_source("遍历 甲, 乙 在 [[1, 2]]：\n    打印(甲)\n", "x.jsh")
    解包 = prog.body[0].body[0]
    assert isinstance(解包, Assign) and 解包.decl is True


# ---------------------------------------------------------------------------
# ③ 四个宿主同一句话
# ---------------------------------------------------------------------------

@需要exe
def test_Rust宿主逐字一致():
    """Rust 单二进制（发行版那条路）必须报**同样的字**、同样的退出码。"""
    py = _跑py(_漏写)
    rs = _跑rs(_漏写)
    assert py == rs, (py, rs)


@需要exe
def test_Rust前端逐字一致():
    """`JISHI_FRONTEND=rust`：字节码由 Rust 前端产 —— 检查也在那边（`declcheck.rs`）。"""
    py = _跑py(_漏写)
    ru = _跑py(_漏写, 前端="rust")
    assert py == ru, (py, ru)


@需要exe
def test_树遍历与VM一致():
    """树遍历不经过编译器，它调的是同一份 `declcheck`（与 `runtime.unbound_local_error`
    同一个思路：规则只有一份，两边都调）。"""
    码 = _跑py(_漏写)
    assert 码[0] == 1
    r = subprocess.run(
        [sys.executable, "-m", "oracle.jishi.cli", "--全部执行器", str(_临时(_漏写))],
        capture_output=True, cwd=str(ROOT), timeout=180,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    文本 = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    # M382：三形态改名（树遍历 / 自举前端 / Rust VM），不再有 Python VM 列
    for 名 in ("树遍历", "自举前端", "Rust VM"):
        assert 名 in 文本, 文本
    assert "逐字一致" in 文本, 文本


# ---------------------------------------------------------------------------
# ④ 静态检查（`--check` / 编辑器诊断）也看得见
# ---------------------------------------------------------------------------

def test_check也报E0306():
    from oracle.jishi.checker import LEVEL_ERROR, check_source

    issues = [i for i in check_source(_漏写, "x.jsh") if i.code == "E0306"]
    assert len(issues) == 1, issues
    assert issues[0].level == LEVEL_ERROR
    assert issues[0].line == 4 and issues[0].col == 5
    assert "漏写 `令`" in issues[0].message


def test_检查项目录里登记了E0306():
    """`--lang-spec` 的 `check_codes` 是**投影**（不另抄一份）—— 漏登记会被
    `test_m44_ai_contract` 抓到，这里再钉一次「它确实在」。"""
    from oracle.jishi.checker import CHECK_CATALOG

    行 = [row for row in CHECK_CATALOG if row["code"] == "E0306"]
    assert len(行) == 1 and 行[0]["level"] == "error"


# ---------------------------------------------------------------------------
# ⑤ 仓库语料零违规（以后新写的语料也得守规矩）
# ---------------------------------------------------------------------------

#: 普查跳过的目录：构建产物 + **包示例**。
#:
#: ⚠️ 包示例为什么跳过：它们的源码由 `localpkg` **展开进一个外壳函数**，
#: 顶层裸赋值在展开之后才成了函数体 —— 那不是用户写错，是我们的展开造成的。
#: 检查跑在展开**之前**（两处同序），所以包里那些写法本来就不该被查。
_跳过 = ("/.venv/", "/rust/target/", "/node_modules/", "/site/", "/dist/",
         "/build/", "/__pycache__/", "/examples/packages/", "/examples/desktop/",
         "/.jishi/")


def test_仓库语料零违规():
    """**这是普查的判据化**：M296 落地时仓库有 8 处（其中 4 处在被跟踪的源码里，
    已逐个补上 `令`：`tests/cases/53_下标赋值目标.jsh` 2 处、
    `stdlib-jishi/容器.jsh` / `迭代.jsh` 各 1 处）。以后新写的语料**也得守规矩** ——
    不然这条规则就成了「只对老代码生效」。
    """
    坏: list[str] = []
    for p in sorted(ROOT.rglob("*.jsh")):
        路径 = p.as_posix()
        if any(s in 路径 for s in _跳过):
            continue
        try:
            prog = parse_source(p.read_text(encoding="utf-8"), 路径)
        except Exception:                                    # noqa: BLE001
            continue                     # `error_cases/` 里本来就有一堆语法错
        for v in declcheck.扫描(prog):
            坏.append(f"{p.relative_to(ROOT).as_posix()}:{v.line}:{v.col} {v.name}")
    assert 坏 == [], "发现「函数里漏写 令」：\n" + "\n".join(坏)


# ---------------------------------------------------------------------------
# ⑥ B3 / B4 复核：清单里的这两条**现在已经不成立**（判据钉住，别再当缺口）
# ---------------------------------------------------------------------------

#: 缺口清单 B3 的原例（「函数作用域按有没有赋值判定」）—— 它当年报
#: 「名字「列均值」在赋值之前被用到了」。现在必须**正常跑**。
_B3原例 = """函数 主()：
    令 列均值 = {}
    遍历 列 在 [1, 2, 3]：
        列均值[列] = 列 * 2
    返回 列均值

打印(主())
"""

#: 缺口清单 B4 的原例（「模块级变量不能当可变全局用」）。
_B4原例 = """令 配置 = {"模式": "甲"}

函数 改(值)：
    如果 值 == ""：
        返回 假
    配置["模式"] = 值
    返回 真

打印(改("乙"))
打印(配置["模式"])
"""


@pytest.mark.parametrize("名字,源码,要实现", [
    ("B3_函数里建表再填", _B3原例, "{1: 2, 2: 4, 3: 6}"),
    ("B4_模块级字典在函数里写", _B4原例, ""),
])
def test_B3B4_实测已不成立(名字, 源码, 要实现):
    """🔴 **复核结论**（M296 顺手做的，写进 D148 §7）：清单里 B3/B4 这两条
    **现在都不成立** —— 「对已存在容器的下标写入」不再被当成「函数里新赋值」，
    模块级字典在函数里也写得进去。所以这一站**没有**为 B3/B4 改一行代码；
    判据留在这里，防止哪天又退回去。
    """
    码, 出, 错 = _跑py(源码)
    assert 码 == 0, (名字, 码, 出, 错)
    assert "E0301" not in 错 and "E0306" not in 错, (名字, 错)
    if 要实现:
        assert 要实现 in 出, (名字, 出)


def test_丢弃返回值名单对得上语言卡():
    """`checker._返回新列表的方法` 的每一个名字，都必须：

    1. 真的是 `列表` 的方法（语言卡里有它）；
    2. 说明里确实写着「新列表」（不然这条提醒就是猜的）。

    🔴 **为什么名单不自动从文档生成**：卡里写着「返回新列表」的还有 `打乱`
    （「返回新列表（不修改原列表）」），可它**就地**改、丢弃返回值没坏处 ——
    自动提取就会把它算进来 ⇒ 误报 ⇒ 用户关掉检查。所以名单人工核定，
    这条判据钉住「名单与卡不会各说各的」。
    """
    from oracle.jishi.ai import _方法说明
    from oracle.jishi.checker import _返回新列表的方法

    列表方法 = _方法说明["列表"]
    for 名 in _返回新列表的方法:
        assert 名 in 列表方法, f"「{名}」不是列表的方法"
        assert "新列表" in 列表方法[名], f"「{名}」的说明里没写「返回新列表」"
    # 反例：`打乱` 的说明也写着「新列表」，但它**就地**改 —— 不该进名单
    assert "打乱" not in _返回新列表的方法


def test_丢弃返回值只在语句位置报():
    """`令 x = 表.排序按(…)` / `打印(…)` 里返回值被用了，不报。"""
    from oracle.jishi.checker import check_source

    码们 = [i.code for i in check_source(
        "令 表 = [3, 1, 2]\n"
        "令 升 = 表.排序按(函数(x)：x)\n"
        "打印(表.过滤(函数(x)：x > 1))\n"
        "表.排序按(函数(x)：x)\n", "排序.jsh")]
    assert 码们.count("call.discard") == 1, 码们
