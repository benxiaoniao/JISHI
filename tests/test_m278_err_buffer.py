# -*- coding: utf-8 -*-
"""M278 · 子进程的 stderr 不再拖死服务（L-14 / P-4）。

## 现象（磐石 IDE 实测）

接 `rust-analyzer` 这种日志量大的服务时，语言侧「每拍读 20 行 stderr」
**永远追不上**：队列涨到几万行、内存一直涨，表现是
**「服务活着（`在运行` 真）、`initialize` 早回过，但此后永远不回任何请求」**，
而且**没有任何错误**。

## 真因

泵线程（`起读线程` / `_泵`）**一直在读**（所以管道不会满、子进程不会阻塞），
但 `行们` / `队列` **没有上限** —— 日志洪峰时它只是「一直涨」。
语言侧按拍读，读得比写得慢 ⇒ **永远在追旧日志**。

⚠️ IDE 记的成因是「管道 64KB 满了子进程阻塞」—— **不是**。泵线程一直在抽。
真正的问题是**没有上限**，不是**没有抽干**。

## 修法

`进程.启动(…, {"错误缓冲": N})` —— stderr 最多留最近 **N 行**，旧行自动丢。
`0`（默认）= 不限，**与以前逐字相同**。

配套 `进程.读错误块(句柄, 最多, 超时)`：有些程序往 stderr 打的是**半行**
（回车符原地刷新进度条）或者**没有换行**的日志尾巴，`读错误行` 会一直等那个换行。

## ⚠️ 两个实现都要（四执行器一致）

| 谁 | 实现 |
|---|---|
| Rust | `rust/src/stdlib/process.rs`（`上限行: AtomicUsize` + push 时 pop_front） |
| Python | `oracle/jishi/stdlib/进程.py`（`qsize() >= 上限` 就 `get_nowait()`） |

⚠️ Python 侧**故意不用 `Queue(maxsize=)`**：满了 `put` 会**阻塞**，
泵线程一停管道就满、子进程跟着卡 —— 那正是这一站要修的病。
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable.replace("\\", "/")

#: 往 stderr 打 N 行然后活 1.5 秒（活着的意义：让「泵有没有抽干」看得出来）。
#: ⚠️ 用 `chr(10)` 而不是 `\\n`：这段要**原样塞进基石源码的字符串里**，
#:    而 Python 这一层先会把 `\n` 变成真换行 ⇒ 基石源码被截断（第一版就这么红的）。
#: ⚠️ 这里写 `\\n`（Python 里是「反斜杠 + n」两个字符），**不是** `\n`（真换行）：
#:    这段要原样塞进**基石的字符串字面量**，由基石的解析器把 `\n` 变成换行。
#:    写成真换行就把源码截断了（第一版、第二版都栽在这）。
打行 = (
    "import sys,time\\n"
    "for i in range({n}): sys.stderr.write('L' + str(i) + chr(10))\\n"
    "sys.stderr.flush()\\n"
    "time.sleep(1.5)"
)


def _跑(引擎: str, tmp: Path, 正文: str, 超时=120) -> list:
    (tmp / "程序.jsh").write_text(正文, encoding="utf-8", newline="\n")
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"]
        cwd = str(tmp)
    else:
        命令 = [str(rust_exe_path()), "程序.jsh"]
        cwd = str(tmp)
    r = subprocess.run(命令, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", timeout=超时)
    return [x for x in (r.stdout + r.stderr).replace("\r\n", "\n").splitlines() if x.strip()]


def _脚本(选项: str, 行数=100) -> str:
    return (
        "导入 进程\n"
        "导入 时间\n"
        f'令 p = 进程.启动("{PY}", ["-c", "{打行.format(n=行数)}"]{选项})\n'
        "时间.睡眠(0.8)\n"
        "令 行们 = []\n"
        "当 真：\n"
        "    令 行 = 进程.读错误行(p, 0.05)\n"
        "    如果 行 == 空：\n"
        "        中断\n"
        "    行们.追加(行)\n"
        '打印("数=" + 文本(长度(行们)) + " 首=" + 行们[0] + " 尾=" + 行们[-1])\n'
        "进程.终止(p)\n"
    )


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_错误缓冲只留最近N行(引擎, tmp_path):
    """🔴 **核心**：`{"错误缓冲": 3}` ⇒ 只留**最后 3 行**（`L97 L98 L99`）。

    这是「日志」该有的语义 —— 没人要 10 分钟前的 stderr，要的是「它刚才说了什么」。
    """
    行 = _跑(引擎, tmp_path, _脚本(', {"错误缓冲": 3}'))
    出 = [x for x in 行 if x.startswith("数=")]
    assert 出, f"[{引擎}] 没有结果行：{行[:6]}"
    assert "数=3" in 出[0], f"[{引擎}] 该只留 3 行，实际：{出[0]}"
    assert "尾=L99" in 出[0], f"[{引擎}] 留的不是**最后**几行：{出[0]}"


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_不设缓冲时行为不变(引擎, tmp_path):
    """**回归护栏**：不设 `错误缓冲` ⇒ 100 行全拿到（与 M278 之前逐字相同）。

    ⚠️ 这条比上面那条更重要：改默认行为是**破坏性**的，必须钉住。
    """
    行 = _跑(引擎, tmp_path, _脚本(""))
    出 = [x for x in 行 if x.startswith("数=")]
    assert 出, f"[{引擎}] 没有结果行：{行[:6]}"
    assert "数=100" in 出[0], f"[{引擎}] 不设缓冲该拿全部 100 行，实际：{出[0]}"
    assert "首=L0" in 出[0], f"[{引擎}] 首行不对：{出[0]}"


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_缓冲给0等于不限(引擎, tmp_path):
    """`0` = 不限（与省略等价）。文档里写的是这个口径，钉住它。"""
    行 = _跑(引擎, tmp_path, _脚本(', {"错误缓冲": 0}'))
    出 = [x for x in 行 if x.startswith("数=")]
    assert 出 and "数=100" in 出[0], f"[{引擎}] `错误缓冲: 0` 该等于不限：{出}"


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_读错误块能拿到没有换行的半行(引擎, tmp_path):
    """`读错误块`：进度条那种**没有换行**的输出也能拿到。

    `读错误行` 会一直等那个换行 ⇒ 拿不到（这就是要按字节读的理由）。
    """
    (tmp_path / "程序.jsh").write_text(
        "导入 进程\n"
        "导入 时间\n"
        "导入 编码\n"
        f'令 p = 进程.启动("{PY}", ["-c", "import sys,time\\n'
        "sys.stderr.write('progress: 50%')\\nsys.stderr.flush()\\ntime.sleep(1.5)\"])\n"
        "时间.睡眠(0.8)\n"
        "令 块 = 进程.读错误块(p, 4096, 0.3)\n"
        '打印("长=" + 文本(长度(块)) + " 文=" + 编码.字节文本(块))\n'
        "进程.终止(p)\n",
        encoding="utf-8", newline="\n",
    )
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"]
    else:
        命令 = [str(rust_exe_path()), "程序.jsh"]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    出 = [x for x in (r.stdout + r.stderr).replace("\r\n", "\n").splitlines() if x.strip()]
    结 = [x for x in 出 if x.startswith("长=")]
    assert 结, f"[{引擎}] 没有结果：{出[:6]}"
    assert "progress: 50%" in 结[0], f"[{引擎}] 没拿到那半行：{结[0]}"


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_缓冲给负数要报错(引擎, tmp_path):
    """负数 ⇒ **当场报错**，不能默默当成「不限」或「0」。"""
    行 = _跑(引擎, tmp_path,
            "导入 进程\n"
            f'进程.启动("{PY}", ["-c", "pass"], {{"错误缓冲": -1}})\n'
            '打印("没报错")\n')
    assert not any("没报错" in x for x in 行), f"[{引擎}] 负数没报错：{行[:4]}"
    assert any(("错误缓冲" in x) or ("E2005" in x) or ("E2002" in x) for x in 行), (
        f"[{引擎}] 报错没提「错误缓冲」：{行[:6]}"
    )


def test_日志洪峰时子进程能正常跑完(tmp_path):
    """🔴 **L-14 的核心**：**10 万行** stderr，语言侧一行都不读，子进程也要能跑完。

    ⚠️ 这条验的是「泵线程一直在抽」—— 如果哪天有人把 `_泵` 改成「按需读」，
    管道 64KB 一满子进程就卡死，这条会超时。

    ⚠️ 子进程那段代码用 `chr(10)` 拼，不用 `\\n`：Python 这一层会先把 `\n`
    变成真换行，塞进基石字符串就截断了。
    """
    子码 = (
        "import sys\\n"
        "for i in range(100000): sys.stderr.write('x' * 80 + chr(10))\\n"
        "sys.stderr.flush()"
    )
    (tmp_path / "程序.jsh").write_text(
        "导入 进程" + chr(10)
        + "导入 时间" + chr(10)
        + "令 起 = 时间.高精度时间()" + chr(10)
        + '令 p = 进程.启动("' + PY + '", ["-c", "' + 子码.replace('"', '\\"') + '"], {"错误缓冲": 200})' + chr(10)
        + "令 码 = 进程.等待(p, 60)" + chr(10)
        + "令 耗 = 时间.高精度时间() - 起" + chr(10)
        + '打印("退出码=" + 文本(码) + " 耗时=" + 文本(整数(耗)))' + chr(10),
        encoding="utf-8", newline="\n",
    )
    r = subprocess.run(
        [str(rust_exe_path()), "程序.jsh"], cwd=str(tmp_path),
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    出 = [x for x in (r.stdout + r.stderr).replace("\r\n", "\n").splitlines() if x.strip()]
    结 = [x for x in 出 if x.startswith("退出码=")]
    assert 结, f"没跑完（很可能是管道满、子进程卡死）：{出[:6]}"
    assert "退出码=0" in 结[0], f"子进程没正常退出：{结[0]}"
