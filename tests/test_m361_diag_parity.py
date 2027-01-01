# -*- coding: utf-8 -*-
"""M361 · 优化码下的可诊断性（错误 / 调用链 / 崩溃 / 调试）。

判据照 `docs/路径图-0.4.x.md` §27.6 与 `docs/执行架构.md` §5.5 / §11：
- `tests/error_cases` 全部：解释器 / 默认 JIT / 强开 Tier 1 / 强开 Tier 2 / AOT（可编时）
  的 stdout + stderr + 退出码逐字节相同（含 `--json-errors` 样例）；
- 新增样例：嵌套调用里的 Tier 2/AOT-PGO 守卫失败、Tier 1 纯函数类型错/大整数、
  旧 loop JIT 内联 + OSR 后的异常、异常穿过优化帧——各形态输出逐字节同、调用链同字；
- 栈映射 / 状态表定位：`--diag-selftest` 校验块入口安全点与 IR 状态号都能还原到源码行/列；
  调试口径（`JISHI_JIT=调试`）的 Tier 2 / AOT-PGO「去优化」行给出正确源行/列；
- 崩溃日志 / `JISHI_TEST_PANIC` / `JISHI_TEST_SIGNAL` 在 Tier1/Tier2/AOT 开时同样成立
  （退出码 101 / 130 / 143）；POSIX 真信号打断原生优化循环仍 130；
- 调试器（`jishi 调试` / `jishi dap`）只跑解释器，不会单步优化码（强开 JIT 开关时会话
  逐字相同，循环里的断点每次都命中）；`docs/调试器.md` 与语言卡写明；
- 关键字实参调用不走 JIT/AOT 快路径（`error_cases/23_未知关键字参数` 回归，M361 修）；
- 文档 / D218 / 路径图 / 执行架构 / CHANGELOG / README / AGENTS 同步。
"""

from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")
_机 = platform.machine().lower()
_系 = platform.system().lower()
是x64 = _机 in ("amd64", "x86_64") and _系 in ("windows", "linux", "darwin")
是arm64 = _机 in ("arm64", "aarch64") and _系 in ("linux", "darwin")
有后端 = 是x64 or 是arm64
无后端 = pytest.mark.skipif(not 有后端, reason="AOT 后端仅支持 x86-64 / AArch64（Linux/macOS）")

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG",
    "JISHI_HOME", "JISHI_JIT_DUMP", "JISHI_JIT_DUMP_ARM",
)


def _env(extra: dict | None = None, tmp: Path | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if tmp is not None:
        e["JISHI_CRASH_LOG"] = str(tmp / "crash.log")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list[str], cwd: Path = ROOT, extra: dict | None = None,
        tmp: Path | None = None, timeout: int = 120):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=_env(extra, tmp),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写(tmp: Path, 名: str, 源: str) -> Path:
    p = tmp / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return p


# 四种运行时形态（外加按需的 AOT 形态）
形态表: dict[str, tuple[list[str], dict]] = {
    "解释器": (["--不用jit"], {}),
    "默认JIT": ([], {}),
    # ⚠️ 不能设 `JISHI_NO_OLD_JIT=1`：那会把 `jit.开着()` 关掉，Tier 1 也一起停
    # （见 codegen::状态::试tier1）；Tier 1 对旧 JIT 形状本来就让位（`旧jit优先`）。
    "Tier1强开": ([], {
        "JISHI_NO_TIER2": "1", "JISHI_TIER1_THRESHOLD": "1",
    }),
    "Tier2强开": ([], {
        "JISHI_NO_OLD_JIT": "1", "JISHI_TIER1_THRESHOLD": "99999999",
        "JISHI_TIER2_THRESHOLD": "1",
    }),
}


def _四形态(args_before: list[str], 脚本: str, cwd: Path, extra: dict | None = None,
           args_after: list[str] | None = None):
    out = {}
    for 名, (预, 环) in 形态表.items():
        e = dict(环)
        if extra:
            e.update(extra)
        out[名] = _跑([*预, *args_before, 脚本, *(args_after or [])], cwd, e)
    return out


def _同一(结果: dict, 说明: str):
    基 = 结果["解释器"]
    for 名, r in 结果.items():
        assert r == 基, f"{说明}：{名} 与解释器不一致\n  解释器={基}\n  {名}={r}"


# ---------------------------------------------------------------------------
# 一、错误语料全量：四形态输出逐字节同
# ---------------------------------------------------------------------------

@无宿主
def test_错误语料全部_四形态逐字节同():
    文件们 = sorted((ROOT / "tests" / "error_cases").glob("*.jsh"))
    assert len(文件们) >= 100, f"error_cases 数量不对：{len(文件们)}"
    for f in 文件们:
        rel = f.relative_to(ROOT).as_posix()
        结果 = _四形态([], rel, ROOT)
        _同一(结果, rel)
    # 运行期错误代表再对一遍 `--json-errors`（前端错误在编译期就停，同样覆盖）
    for rel in (
        "tests/error_cases/02_除以零.jsh",
        "tests/error_cases/08_类型错误.jsh",
        "tests/error_cases/23_未知关键字参数.jsh",
        "tests/error_cases/12_索引越界.jsh",
    ):
        if not (ROOT / rel).is_file():
            continue
        结果 = _四形态(["--json-errors"], rel, ROOT)
        _同一(结果, rel + " --json-errors")


@无宿主
def test_关键字实参调用不被优化快路径吞掉(tmp_path: Path):
    # M361 修：带关键字实参的调用不能走 JIT/AOT 快路径（它们只拿位置实参）
    _写(tmp_path, "kw_err.jsh", "函数 求和(a, b)：\n    返回 a + b\n打印(求和(1, 2, 多余=9))\n")
    结果 = _四形态([], "kw_err.jsh", tmp_path)
    _同一(结果, "未知关键字参数")
    assert 结果["解释器"][0] == 1
    assert "没有叫「多余」的参数" in 结果["解释器"][2].decode("utf-8", "replace")

    # 合法的关键字实参（含默认参数）各形态结果一致
    _写(tmp_path, "kw_ok.jsh",
        "函数 求和(a, b = 10)：\n    返回 a + b\n"
        "打印(求和(1, 2), 求和(3), 求和(a=4, b=5), 求和(b=6, a=7))\n")
    结果 = _四形态([], "kw_ok.jsh", tmp_path)
    _同一(结果, "关键字实参")
    assert 结果["解释器"] == (0, b"3 13 9 13\n", b""), 结果["解释器"]


# ---------------------------------------------------------------------------
# 二、新增样例：嵌套 / 内联 / 异常穿过优化帧
# ---------------------------------------------------------------------------

嵌套源 = '''导入 系统
函数 内(n)：
    令 和 = 0
    令 i = 0
    当 i < n：
        和 = 和 + i
        i = i + 1
    返回 和 // n
函数 中(n)：
    返回 内(n)
函数 外(n)：
    返回 中(n)
打印(外(整数(系统.环境变量("M361_N"))))
'''


@无宿主
@无后端
def test_嵌套调用数值守卫失败_全形态与PGO_AOT同字(tmp_path: Path):
    _写(tmp_path, "嵌套.jsh", 嵌套源)
    # 采集档案（小参数成功）→ 编译基线 AOT 与 PGO AOT
    jip = tmp_path / "嵌套.jip"
    rc, out, err = _跑(["嵌套.jsh"], tmp_path, {"M361_N": "300", "JISHI_FEEDBACK_OUT": str(jip)})
    assert rc == 0 and out.strip() == b"149", (out, err)
    rc, _, err = _跑(["编译", "嵌套.jsh", "--输出", "基.jaot"], tmp_path,
                     {"M361_N": "300"})
    assert rc == 0, err
    rc, _, err = _跑(["编译", "嵌套.jsh", "--输出", "优.jaot", "--档案", str(jip)], tmp_path,
                     {"M361_N": "300"})
    assert rc == 0, err

    跑参 = {"M361_N": "0"}
    结果 = _四形态([], "嵌套.jsh", tmp_path, 跑参)
    # AOT 基线 / PGO 也补进来
    for 名, args in (("AOT基线", ["--不用jit", "--aot", "基.jaot", "嵌套.jsh"]),
                     ("AOT-PGO", ["--不用jit", "--aot", "优.jaot", "嵌套.jsh"])):
        结果[名] = _跑(args, tmp_path, 跑参)
    _同一(结果, "嵌套守卫除零")
    文 = 结果["解释器"][2].decode("utf-8", "replace")
    assert 结果["解释器"][0] == 1 and "不能除以零" in 文, 文
    for 关键词 in ("外 ← 第 13 行", "中 ← 第 12 行", "内 ← 第 10 行"):
        assert 关键词 in 文, (关键词, 文)
    # `--json-errors` 同样逐字节同
    for 名, (预, 环) in 形态表.items():
        e = dict(环); e.update(跑参)
        a = _跑([*预, "--json-errors", "嵌套.jsh"], tmp_path, e)
        assert a == _跑(["--不用jit", "--json-errors", "嵌套.jsh"], tmp_path, 跑参), 名
    assert _跑(["--不用jit", "--json-errors", "--aot", "优.jaot", "嵌套.jsh"], tmp_path, 跑参) == \
        _跑(["--不用jit", "--json-errors", "嵌套.jsh"], tmp_path, 跑参)

    # 调试口径：Tier 2 与 AOT-PGO 的「去优化」行经状态表还原到第 8 行 10 列
    rc, _, err = _跑(["嵌套.jsh"], tmp_path,
                     {"M361_N": "0", "JISHI_NO_OLD_JIT": "1",
                      "JISHI_TIER1_THRESHOLD": "99999999", "JISHI_TIER2_THRESHOLD": "1",
                      "JISHI_JIT": "调试"})
    log = err.decode("utf-8", "replace")
    assert "tier2 代码 1（内）" in log and "去优化" in log, log[:500]
    assert "种类=整数除零/溢出" in log and "行=8 列=10" in log, log[:500]
    rc, _, err = _跑(["--不用jit", "--aot", "优.jaot", "嵌套.jsh"], tmp_path,
                     {"M361_N": "0", "JISHI_JIT": "调试"})
    log = err.decode("utf-8", "replace")
    assert "[jit] aot 数值特化：1 个函数" in log and "aot 数值特化 去优化" in log, log[:500]
    assert "种类=整数除零/溢出" in log and "行=8 列=10" in log, log[:500]


@无宿主
def test_Tier1纯函数类型错与大整数_各形态同(tmp_path: Path):
    # 含文本常量的纯函数：旧函数级 JIT（`认函数`）不认文本常量，Tier 1 基线子集能编
    _写(tmp_path, "类型错.jsh", '函数 拼(甲)：\n    返回 甲 + "乙"\n打印(拼(1))\n')
    _写(tmp_path, "大整数.jsh", "函数 乘(n)：\n    返回 n * 5000000000\n打印(乘(5000000000))\n")
    结果 = _四形态([], "类型错.jsh", tmp_path)
    _同一(结果, "Tier1 类型错")
    assert 结果["解释器"][0] == 1 and "类型错误" in 结果["解释器"][2].decode("utf-8", "replace")
    结果 = _四形态([], "大整数.jsh", tmp_path)
    _同一(结果, "Tier1 大整数")
    assert 结果["解释器"] == (0, b"25000000000000000000\n", b"")

    # 确认 Tier1 强开时确实编了「加」（否则这条对拍不证明 Tier1 路径）
    rc, _, err = _跑(["类型错.jsh"], tmp_path,
                     {"JISHI_NO_TIER2": "1", "JISHI_TIER1_THRESHOLD": "1",
                      "JISHI_JIT": "调试"})
    log = err.decode("utf-8", "replace")
    assert "tier1 代码 1（拼）" in log and "去优化" in log, log[:600]


旧JIT内联源 = '''函数 折算(x)：
    令 乙 = x - 70
    返回 100 // 乙
函数 跑(份)：
    令 和 = 0
    令 i = 0
    当 i < 份：
        和 = 和 + 折算(i)
        i = i + 1
    返回 和
打印(跑(100))
'''

OSR源 = '''函数 内(n)：
    令 列 = []
    令 k = 0
    当 k < 100：
        列.追加(k)
        k = k + 1
    令 和 = 0
    令 i = 0
    当 i < n：
        和 = 和 + 列[i]
        i = i + 1
    返回 和
函数 外(n)：
    返回 内(n)
打印(外(105))
'''


@无宿主
def test_旧JIT内联与OSR异常_全形态逐字节同(tmp_path: Path):
    _写(tmp_path, "内联除零.jsh", 旧JIT内联源)
    _写(tmp_path, "越界.jsh", OSR源)
    for 名 in ("内联除零.jsh", "越界.jsh"):
        结果 = _四形态([], 名, tmp_path)
        _同一(结果, 名)
    # 基线 AOT 也跑一遍（内联除零的 折算 是纯数值子集，AOT 能编；越界产物空也照跑）
    rc, _, err = _跑(["编译", "内联除零.jsh", "--输出", "内联.jaot"], tmp_path)
    assert rc == 0, err
    assert _跑(["--不用jit", "--aot", "内联.jaot", "内联除零.jsh"], tmp_path) == \
        _跑(["--不用jit", "内联除零.jsh"], tmp_path)

    # 确认默认形态真的走了「内联 → 中途去优化 → 交回解释器」
    rc, _, err = _跑(["内联除零.jsh"], tmp_path, {"JISHI_JIT": "调试"})
    log = err.decode("utf-8", "replace")
    assert "内联 `折算`" in log and "中途去优化" in log, log[:800]
    文 = err.decode("utf-8", "replace")
    assert "不能除以零" in 文 and "折算 ← 第 8 行" in 文 and "跑 ← 第 11 行" in 文, 文
    # OSR 去优化后的调用链与 `--json-errors`
    r = _跑(["越界.jsh"], tmp_path)
    assert r[0] == 1 and "索引越界" in r[2].decode("utf-8", "replace")
    assert _跑(["--json-errors", "越界.jsh"], tmp_path) == \
        _跑(["--不用jit", "--json-errors", "越界.jsh"], tmp_path)
    assert _跑(["--json-errors", "内联除零.jsh"], tmp_path) == \
        _跑(["--不用jit", "--json-errors", "内联除零.jsh"], tmp_path)


@无宿主
@无后端
def test_栈深递归边界_各形态同(tmp_path: Path):
    源 = ("函数 是偶(n)：\n    如果 n == 0：\n        返回 真\n"
          "    返回 非 是偶(n - 1)\n")
    for n in (900, 901, 1100):
        _写(tmp_path, f"深{n}.jsh", 源 + f"打印(是偶({n}))\n")
    rc, _, err = _跑(["编译", "深1100.jsh", "--输出", "深.jaot"], tmp_path)
    assert rc == 0, err
    for n in (900, 901, 1100):
        结果 = _四形态([], f"深{n}.jsh", tmp_path)
        结果["AOT"] = _跑(["--不用jit", "--aot", "深.jaot", f"深{n}.jsh"], tmp_path)
        基 = 结果["解释器"]
        for 名, r in 结果.items():
            if n != 1100 and 名 == "AOT":
                # 文件名不同 / 模块哈希不匹配 → 回退解释器，仍须与解释器一致
                assert r[0] == 基[0] and r[1] == 基[1], (n, r, 基)
                assert "AOT 产物不可用：模块表不匹配" in r[2].decode("utf-8", "replace"), r[2]
            else:
                assert r == 基, (n, 名, r, 基)
    # 900 正常返回真；1100 必须报 E2000（与各形态同文案，已在上面逐形态比对）
    a = _跑(["--不用jit", "深900.jsh"], tmp_path)
    b = _跑(["--不用jit", "深900.jsh"], tmp_path)
    assert a == b and a[0] == 0 and a[1].strip() == "真".encode("utf-8"), a
    c = _跑(["--不用jit", "深1100.jsh"], tmp_path)
    assert c[0] == 1 and "递归层数太深了" in c[2].decode("utf-8", "replace"), c
    # 改成小深度能成功的样例
    _写(tmp_path, "浅.jsh", 源 + "打印(是偶(10), 是偶(11))\n")
    结果 = _四形态([], "浅.jsh", tmp_path)
    _同一(结果, "浅递归")
    assert 结果["解释器"] == (0, "真 假\n".encode("utf-8"), b""), 结果["解释器"]


# ---------------------------------------------------------------------------
# 三、崩溃日志 / panic / 信号在优化形态下成立
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_panic与模拟信号在优化形态下成立(tmp_path: Path):
    源 = ("函数 跑(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n"
          "        和 = 和 + i\n        i = i + 1\n    返回 和\n"
          '打印("完成", 跑(2000))\n')
    _写(tmp_path, "跑.jsh", 源)

    # 默认 / Tier1 / Tier2 / AOT 各跑一次 JISHI_TEST_PANIC
    for 名, (预, 环) in 形态表.items():
        log = tmp_path / f"crash_{名}.log"
        e = dict(环); e["JISHI_TEST_PANIC"] = "M361 优化形态崩溃"
        rc, out, err = _跑([*预, "跑.jsh"], tmp_path, e)
        文 = err.decode("utf-8", "replace")
        assert rc == 101, (名, rc, 文[:300])
        assert out.decode("utf-8") == "完成 1999000\n", (名, out)
        for 关键词 in ("基石：程序内部异常（panic）", "退出码 101",
                       "消息：M361 优化形态崩溃", "位置：", "回溯（短）："):
            assert 关键词 in 文, (名, 关键词, 文[:500])
        # 崩溃日志落在默认路径（未设 JISHI_CRASH_LOG 时用 HOME/crash.log —— 这里设临时路径）
        assert "崩溃日志：" in 文, 文[:500]

    # 崩溃日志：显式临时路径（每个形态独立）
    for 名, (预, 环) in 形态表.items():
        log = tmp_path / f"log_{名}.log"
        e = dict(环); e["JISHI_TEST_PANIC"] = "M361 日志"; e["JISHI_CRASH_LOG"] = str(log)
        rc, out, err = _跑([*预, "跑.jsh"], tmp_path, e)
        assert rc == 101 and log.is_file(), (名, rc, err[:200])
        文 = log.read_text(encoding="utf-8")
        assert "类型：panic" in 文 and "M361 日志" in 文, (名, 文)

    # 模拟信号（映射与退出码与 M343 同一条响应）
    for 名, (预, 环) in 形态表.items():
        for 信号名, 码 in (("SIGINT", 130), ("SIGTERM", 143), ("CTRL_C_EVENT", 130)):
            log = tmp_path / f"sig_{名}_{信号名}.log"
            e = dict(环); e["JISHI_TEST_SIGNAL"] = 信号名; e["JISHI_CRASH_LOG"] = str(log)
            rc, out, err = _跑([*预, "跑.jsh"], tmp_path, e)
            文 = err.decode("utf-8", "replace")
            assert rc == 码, (名, 信号名, rc, 文[:300])
            assert "收到终止信号" in 文 and f"退出码 {码}" in 文, (名, 信号名, 文[:400])
            assert "类型：signal" in log.read_text(encoding="utf-8"), (名, 信号名)


# ---------------------------------------------------------------------------
# 四、诊断定位（栈映射 / 状态表）与调试器回退
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_诊断自检_栈映射与状态表定位():
    rc, out, err = _跑(["--diag-selftest"])
    assert rc == 0, (out, err)
    文 = out.decode("utf-8", "replace")
    assert "诊断定位自检通过：4 项" in 文, 文
    assert "诊断定位自检通过：0 项" not in 文, 文


@无宿主
def test_调试器只跑解释器_强开优化开关会话逐字同(tmp_path: Path):
    源 = ("函数 算(n)：\n    令 和 = 0\n    令 i = 0\n    当 i < n：\n"
          "        和 = 和 + i\n        i = i + 1\n    返回 和\n"
          "打印(算(100))\n")
    _写(tmp_path, "调.jsh", 源)
    args = ["调试", "调.jsh", "--断点", "5", "--命令", "继续;继续;变量"]
    a = _跑(args, tmp_path)
    b = _跑(args, tmp_path, {"JISHI_NO_OLD_JIT": "1", "JISHI_NO_TIER2": "1",
                              "JISHI_TIER1_THRESHOLD": "1", "JISHI_JIT": "调试"})
    assert a[0] == 0 and b[0] == 0, (a, b)
    assert a == b, "调试器会话在强开 JIT 开关后变了（说明调试器会去碰优化码）"
    文 = a[1].decode("utf-8", "replace")
    # 循环里同一行断点应命中多次（100 轮都停；优化码会跳过它）
    assert 文.count("暂停（命中第 5 行的断点）") >= 3, 文[:600]
    assert "当前帧（函数「算」）的变量：" in 文 and "变量" in 文, 文[:800]

    # DAP 入口同样只认解释器：`--执行器 vm` 明确拒绝，不静默降级
    r = subprocess.run([str(EXE), "dap", "--执行器", "vm"], cwd=str(tmp_path),
                       env=_env(), input=b"", capture_output=True, timeout=30)
    assert r.returncode == 2 and "树遍历" in r.stderr.decode("utf-8", "replace")


@无宿主
@无后端
def test_语言卡与文档写明调试器不跑优化码():
    from oracle.jishi.ai import render_ai_card
    卡 = render_ai_card()
    for 词 in ("调试会话", "DAP", "不跑优化码", "树遍历", "--不用jit"):
        assert 词 in 卡, f"语言卡缺：{词}"
    rc, out, err = _跑(["--ai-card"])
    assert rc == 0, err
    卡二 = out.decode("utf-8", "replace")
    # CLI `println!` 会多补一个换行；按行尾归一化比较正文
    assert 卡.rstrip("\n") == 卡二.rstrip("\n"), "两宿主语言卡不一致"
    d = (ROOT / "docs" / "调试器.md").read_text(encoding="utf-8")
    for 词 in ("M361", "优化码", "解释器", "DAP", "--不用jit", "单步"):
        assert 词 in d, f"docs/调试器.md 缺：{词}"
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "M361 已落地" in a and "--diag-selftest" in a and "栈映射" in a
    plan = (ROOT / "docs" / "路径图-0.4.x.md").read_text(encoding="utf-8")
    assert "M361 已交付" in plan or "M361 ✅" in plan
    assert "下一站 **M362**" in plan
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D218 · M361" in dd
    d218 = dd.split("## D218 · M361", 1)[1]
    for 词 in ("关键字实参", "test_m361_diag_parity.py", "diag-selftest", "调试器", "栈映射", "130"):
        assert 词 in d218, f"D218 缺：{词}"
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M361" in 未发布 and "test_m361_diag_parity.py" in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D218" in r and "M361" in r
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M361 ✅" in ag or "M361 ✅ 已交付" in ag
    tl = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "M361" in tl and "优化码" in tl


# ---------------------------------------------------------------------------
# 五、POSIX 真信号打断原生优化循环（真实等待 ⇒ 计时）
# ---------------------------------------------------------------------------

@无宿主
@无后端
def test_真实信号_POSIX_优化循环仍退出130(tmp_path: Path):
    if os.name == "nt":
        # Windows 自动判据环境不能定向发 Ctrl+C（真控制台手工项）；模拟信号与
        # 优化形态组合已在 `test_panic与模拟信号在优化形态下成立` 覆盖。
        return
    源 = ('导入 系统\n函数 跑(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n'
          '        和 = 和 + i\n        i = i + 1\n    返回 和\n'
          '打印(跑(整数(系统.环境变量("M361_N"))))\n')
    _写(tmp_path, "长.jsh", 源)
    jip = tmp_path / "长.jip"
    rc, _, err = _跑(["长.jsh"], tmp_path, {"M361_N": "10", "JISHI_FEEDBACK_OUT": str(jip)})
    assert rc == 0 and jip.is_file(), err
    rc, _, err = _跑(["编译", "长.jsh", "--输出", "长.jaot", "--档案", str(jip)], tmp_path,
                     {"M361_N": "10"})
    assert rc == 0, err

    跑参 = {"M361_N": "3000000000"}
    模式们 = [
        ("默认JIT", ["长.jsh"], {}),
        ("Tier2强开", ["长.jsh"], {
            "JISHI_NO_OLD_JIT": "1", "JISHI_TIER1_THRESHOLD": "99999999",
            "JISHI_TIER2_THRESHOLD": "1",
        }),
        ("AOT-PGO", ["--不用jit", "--aot", "长.jaot", "长.jsh"], {}),
    ]
    for 名, args, 环 in 模式们:
        log = tmp_path / f"sig_{名}.log"
        e = _env({**环, **跑参, "JISHI_CRASH_LOG": str(log)}, tmp_path)
        p = subprocess.Popen([str(EXE), *args], cwd=str(tmp_path), env=e,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            time.sleep(0.5)
            assert p.poll() is None, f"{名}：还没发信号就结束了（rc={p.returncode}）"
            p.send_signal(signal.SIGINT)
            out, err = p.communicate(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
                try:
                    p.communicate(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
        assert p.returncode == 130, (名, p.returncode, out, err[:300])
        文 = err.decode("utf-8", "replace")
        assert "收到终止信号 SIGINT" in 文 and "退出码 130" in 文, (名, 文[:400])
        assert "类型：signal" in log.read_text(encoding="utf-8"), (名, log)
