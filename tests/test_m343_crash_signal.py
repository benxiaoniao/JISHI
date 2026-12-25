# -*- coding: utf-8 -*-
"""M343 · 进程终止 / 崩溃可诊断性（中文字形 #1 + 基石数据库 N7）。

## 判据分四层

1. **正常程序零变化**：正常脚本输出/退出码 0、语言错误退出码 1，stderr 正常、**不写崩溃日志**。
2. **panic 可诊断（Rust 宿主）**：未捕获 panic → stderr 有「消息 + 位置 + 短回溯 + 日志路径」，
   崩溃日志追加落盘（默认 `$JISHI_HOME/crash.log` / `~/.jishi/crash.log`，`JISHI_CRASH_LOG` 可改），
   **panic 之前的输出不丢**，退出码 101；日志写不进去时只在 stderr 说明，不二次崩。
   自检口：`JISHI_TEST_PANIC=<消息>`（脚本正常跑完后主动 panic，只给判据/排查用）。
3. **可捕获终止信号**：
   - 映射（全平台、同一条 `信号响应`）：`SIGINT` / `Ctrl+C` / `Ctrl+Break` → 130；
     `SIGTERM` / 控制台关闭 / 关机 → 143；stderr 一行原因 + 日志记 `类型：signal`。
     自检口：`JISHI_TEST_SIGNAL=<事件名>`（模拟入口走同一 handler 映射）。
   - 真信号：POSIX 下真发 `SIGINT` / `SIGTERM`（Rust + Python 宿主）；Windows 自动判据环境
     没有可定向发 Ctrl+Break 的控制台，**真 Ctrl+C/Break/Close/Shutdown 走手工项**，自动化用
     模拟入口覆盖映射与退出码（如实登记在 `docs/测试跳过说明.md`）。
4. **N7 复查 / 文档**：DB `tools/对比基准.jsh` 探针（外部项目默认 skip，本机 opt-in 跑）；
   `docs/工具链.md` 与 README 写清退出码表、崩溃日志位置、可捕获/不可捕获边界。
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"
DB对比基准 = Path(r"D:\code\基石数据库\tools\对比基准.jsh")

需要exe = pytest.mark.skipif(not EXE.is_file(), reason="没有 rust/target/release（先 cargo build --release）")


def _路(p) -> str:
    return str(p).replace("\\", "/")


def _写(tmp_path: Path, 名: str, 源码: str) -> Path:
    p = tmp_path / 名
    p.write_text(源码, encoding="utf-8", newline="\n")
    return p


def _环境(tmp_path: Path, **加) -> dict:
    env = dict(os.environ)
    for k in ("JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG", "JISHI_HOME"):
        env.pop(k, None)
    env["JISHI_CRASH_LOG"] = str(tmp_path / "crash.log")
    env["PYTHONIOENCODING"] = "utf-8"
    env.update({k: str(v) for k, v in 加.items()})
    return env


def _跑rs(脚本: Path, env: dict, timeout: float = 30):
    r = subprocess.run([str(EXE), str(脚本)], capture_output=True, env=env,
                       cwd=str(ROOT), timeout=timeout)
    return (r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"))


# ===========================================================================
# ① 正常程序零变化
# ===========================================================================

@需要exe
def test_正常程序输出与退出码不变_不写崩溃日志(tmp_path):
    log = tmp_path / "crash.log"
    s = _写(tmp_path, "ok.jsh", '打印("你好")\n打印(1 + 2)\n')
    rc, out, err = _跑rs(s, _环境(tmp_path))
    assert rc == 0, err
    assert out == "你好\n3\n", out
    assert err == "", err
    assert not log.exists(), "正常程序不该写崩溃日志"

    # 语言错误（退出码 1）也不进崩溃日志链路
    s2 = _写(tmp_path, "bad.jsh", "打印(不存在的名字)\n")
    rc2, out2, err2 = _跑rs(s2, _环境(tmp_path))
    assert rc2 == 1, (rc2, err2)
    assert err2 and "错误" in err2, err2
    assert not log.exists(), "普通语言错误不该写崩溃日志"


# ===========================================================================
# ② panic 诊断
# ===========================================================================

@需要exe
def test_未捕获panic_stderr与日志_输出不丢且追加(tmp_path):
    log = tmp_path / "crash.log"
    s = _写(tmp_path, "p.jsh", '打印("崩前输出")\n打印("第二行")\n')
    env = _环境(tmp_path, JISHI_TEST_PANIC="M343 模拟崩溃：磁盘写满")
    rc, out, err = _跑rs(s, env)
    assert rc == 101, (rc, err)
    assert out == "崩前输出\n第二行\n", f"panic 之前的输出丢了：{out!r}"
    for 关键 in ("基石：程序内部异常（panic）", "退出码 101",
                 "消息：M343 模拟崩溃：磁盘写满", "位置：", "回溯（短）：",
                 f"崩溃日志：{log}"):
        assert 关键 in err, (关键, err)
    assert log.is_file(), "崩溃日志没落盘"
    文 = log.read_text(encoding="utf-8")
    for 关键 in ("==== 基石崩溃日志", "pid=", "程序=", "类型：panic",
                 "消息：M343 模拟崩溃：磁盘写满", "位置：", "回溯（短）："):
        assert 关键 in 文, (关键, 文)
    assert "Traceback" not in err and "panicked at" not in err, err

    # 再崩一次：追加写，旧记录不覆盖
    rc2, _, err2 = _跑rs(s, _环境(tmp_path, JISHI_TEST_PANIC="M343 第二条崩溃"))
    assert rc2 == 101, (rc2, err2)
    文2 = log.read_text(encoding="utf-8")
    assert 文2.count("类型：panic") == 2, 文2
    assert "M343 模拟崩溃：磁盘写满" in 文2 and "M343 第二条崩溃" in 文2, 文2


@需要exe
def test_panic日志路径_默认JISHI_HOME与JISHI_CRASH_LOG优先(tmp_path):
    s = _写(tmp_path, "p.jsh", '打印("跑完了")\n')
    # 没设 JISHI_CRASH_LOG：落 $JISHI_HOME/crash.log
    home = tmp_path / "home"
    env = _环境(tmp_path, JISHI_HOME=home, JISHI_TEST_PANIC="默认路径崩溃")
    env.pop("JISHI_CRASH_LOG")
    rc, out, err = _跑rs(s, env)
    assert rc == 101, (rc, err)
    默认日志 = home / "crash.log"
    assert 默认日志.is_file(), err
    assert "类型：panic" in 默认日志.read_text(encoding="utf-8")
    assert f"崩溃日志：{默认日志}" in err, err

    # JISHI_CRASH_LOG 优先于 JISHI_HOME
    指定 = tmp_path / "指定.log"
    home2 = tmp_path / "home2"
    env2 = _环境(tmp_path, JISHI_HOME=home2, JISHI_CRASH_LOG=指定, JISHI_TEST_PANIC="指定路径崩溃")
    rc2, _, err2 = _跑rs(s, env2)
    assert rc2 == 101, (rc2, err2)
    assert 指定.is_file() and "类型：panic" in 指定.read_text(encoding="utf-8")
    assert not (home2 / "crash.log").exists(), "JISHI_CRASH_LOG 优先时不该再写默认路径"


@需要exe
def test_panic日志写不进去_只提示不二次崩(tmp_path):
    堵 = tmp_path / "block"
    堵.write_text("这是文件不是目录", encoding="utf-8")
    日志 = 堵 / "crash.log"        # 父路径是文件 → 打不开
    s = _写(tmp_path, "p.jsh", '打印("照常输出")\n')
    env = _环境(tmp_path, JISHI_CRASH_LOG=日志, JISHI_TEST_PANIC="日志写不进")
    rc, out, err = _跑rs(s, env)
    assert rc == 101, (rc, err)
    assert out == "照常输出\n", out
    for 关键 in ("消息：日志写不进", "位置：", "回溯（短）：", "崩溃日志写入失败"):
        assert 关键 in err, (关键, err)
    assert not 日志.exists()


# ===========================================================================
# ③ 可捕获终止信号
# ===========================================================================

@需要exe
def test_模拟信号_映射与退出码日志_同一条信号响应(tmp_path):
    log = tmp_path / "crash.log"
    s = _写(tmp_path, "ok.jsh", '打印("不该跑到这里")\n')
    用例 = [
        ("SIGINT", 130, "SIGINT"),
        ("SIGTERM", 143, "SIGTERM"),
        ("CTRL_C_EVENT", 130, "Ctrl+C"),
        ("CTRL_BREAK_EVENT", 130, "Ctrl+Break"),
        ("CTRL_CLOSE_EVENT", 143, "控制台关闭"),
        ("CTRL_SHUTDOWN_EVENT", 143, "系统关机"),
    ]
    for 名, 码, 显示 in 用例:
        rc, out, err = _跑rs(s, _环境(tmp_path, JISHI_TEST_SIGNAL=名))
        assert rc == 码, (名, rc, err)
        assert out == "", (名, out)
        assert f"收到终止信号 {显示}" in err, (名, err)
        assert f"退出码 {码}" in err, (名, err)
        assert f"崩溃日志：{log}" in err, (名, err)
        assert "Traceback" not in err, (名, err)
    文 = log.read_text(encoding="utf-8")
    assert 文.count("类型：signal") == len(用例), 文
    for 名, 码, 显示 in 用例:
        assert f"收到终止信号 {显示}" in 文 and f"退出码 {码}" in 文, (名, 文)

    # 认不出的模拟名：明确报参数错，不默默当成功
    rc, _, err = _跑rs(s, _环境(tmp_path, JISHI_TEST_SIGNAL="没有这个信号"))
    assert rc == 2 and "认不出 JISHI_TEST_SIGNAL" in err, (rc, err)


def _等文件(p: subprocess.Popen, 标记: Path, 秒: float = 10.0) -> bool:
    截止 = time.time() + 秒
    while time.time() < 截止:
        if 标记.is_file():
            return True
        if p.poll() is not None:
            break
        time.sleep(0.02)
    return 标记.is_file()


def _杀干净(p: subprocess.Popen) -> None:
    if p.poll() is None:
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        p.communicate(timeout=5)
    except Exception:  # noqa: BLE001
        pass


@pytest.mark.skipif(os.name == "nt",
                    reason="Windows 自动判据环境没有可定向发 Ctrl+C/Break 的控制台；控制台事件用 JISHI_TEST_SIGNAL 模拟（真控制台手工验）")
@需要exe
def test_真实信号_POSIX_Rust_SIGINT与SIGTERM(tmp_path):
    for 信号, 码, 名 in ((signal.SIGINT, 130, "SIGINT"), (signal.SIGTERM, 143, "SIGTERM")):
        标记 = tmp_path / f"ready_{名}"
        log = tmp_path / f"crash_{名}.log"
        s = _写(tmp_path, f"{名}.jsh",
                f'导入 文件\n导入 时间\n文件.写文本("{_路(标记)}", "ok")\n时间.睡眠(30)\n')
        p = subprocess.Popen([str(EXE), str(s)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=_环境(tmp_path, JISHI_CRASH_LOG=log),
                             cwd=str(ROOT))
        try:
            assert _等文件(p, 标记), f"{名}：脚本没跑到就绪（rc={p.poll()}）"
            p.send_signal(信号)
            out, err = p.communicate(timeout=10)
        finally:
            _杀干净(p)
        assert p.returncode == 码, (名, p.returncode, out, err)
        err文 = err.decode("utf-8", "replace")
        assert f"收到终止信号 {名}" in err文 and f"退出码 {码}" in err文, err文
        assert f"崩溃日志：{log}" in err文, err文
        日志文 = log.read_text(encoding="utf-8")
        assert "类型：signal" in 日志文 and 名 in 日志文 and f"退出码 {码}" in 日志文, 日志文


@pytest.mark.skipif(os.name == "nt",
                    reason="Windows 上 Python 的 SIGTERM 走 TerminateProcess 不可捕获；Ctrl+C 需真控制台（手工验）")
def test_真实信号_POSIX_Python_SIGINT与SIGTERM(tmp_path):
    for 信号, 码, 名 in ((signal.SIGINT, 130, "SIGINT"), (signal.SIGTERM, 143, "SIGTERM")):
        标记 = tmp_path / f"py_ready_{名}"
        log = tmp_path / f"py_crash_{名}.log"
        s = _写(tmp_path, f"py_{名}.jsh",
                f'导入 文件\n导入 时间\n文件.写文本("{_路(标记)}", "ok")\n时间.睡眠(30)\n')
        p = subprocess.Popen([sys.executable, "-m", "oracle.jishi.cli", str(s)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=_环境(tmp_path, JISHI_CRASH_LOG=log), cwd=str(ROOT))
        try:
            assert _等文件(p, 标记), f"{名}：Python 脚本没跑到就绪（rc={p.poll()}）"
            p.send_signal(信号)
            out, err = p.communicate(timeout=10)
        finally:
            _杀干净(p)
        assert p.returncode == 码, (名, p.returncode, out, err)
        err文 = err.decode("utf-8", "replace")
        assert f"收到终止信号 {名}" in err文 and f"退出码 {码}" in err文, err文
        assert f"崩溃日志：{log}" in err文, err文
        日志文 = log.read_text(encoding="utf-8")
        assert "类型：signal" in 日志文 and 名 in 日志文 and f"退出码 {码}" in 日志文, 日志文


# ===========================================================================
# ④ N7 复查 / 文档与结构守卫
# ===========================================================================

@pytest.mark.skipif(
    not (外部开关 and DB对比基准.is_file()),
    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有基石数据库 tools/对比基准.jsh 才跑）")
@需要exe
def test_N7复现器_对比基准不静默退出(tmp_path):
    log = tmp_path / "crash.log"
    env = _环境(tmp_path, JISHI_CRASH_LOG=log)
    r = subprocess.run([str(EXE), str(DB对比基准)], capture_output=True, env=env,
                       cwd=str(DB对比基准.parent.parent), timeout=600)
    err = r.stderr.decode("utf-8", "replace")
    assert r.returncode == 0, (r.returncode, err[-1500:])
    assert "Traceback" not in err and "panicked" not in err.lower(), err[-1500:]
    assert "基石：程序内部异常" not in err, err[-1500:]
    assert not log.exists(), "N7 探针不该产生崩溃日志"


def test_结构守卫_崩溃钩子入口与文档口径():
    crash = (ROOT / "rust" / "src" / "crash.rs").read_text(encoding="utf-8")
    for 词 in ("JISHI_CRASH_LOG", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL",
               "SetConsoleCtrlHandler", "SIGTERM", "panic", "101", "130", "143"):
        assert 词 in crash, f"crash.rs 少了 {词}"
    main = (ROOT / "rust" / "src" / "main.rs").read_text(encoding="utf-8")
    assert "crash::初始化()" in main
    # 钩子必须装在单文件应用分支之前（单文件跑起来也带诊断）
    assert main.index("crash::初始化()") < main.index("读自载荷"), "崩溃钩子装得太晚"
    run = (ROOT / "rust" / "src" / "run.rs").read_text(encoding="utf-8")
    assert "触发测试恐慌" in run
    cli = (ROOT / "oracle" / "jishi" / "cli.py").read_text(encoding="utf-8")
    for 词 in ("JISHI_CRASH_LOG", "_装终止信号", "_信号响应", "_记内部错误"):
        assert 词 in cli, f"cli.py 少了 {词}"

    工具链 = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    for 词 in ("M343", "crash.log", "JISHI_CRASH_LOG", "101", "130", "143",
               "TerminateProcess", "阶段日志", "断点续跑"):
        assert 词 in 工具链, f"docs/工具链.md 没写清 {词}"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for 词 in ("崩溃日志", "crash.log", "JISHI_CRASH_LOG", "130", "143", "TerminateProcess"):
        assert 词 in readme, f"README 故障排查没写清 {词}"
