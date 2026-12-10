# -*- coding: utf-8 -*-
"""M279 · 可阻塞的服务轮询（P-1 / P-2）。

## 现象（磐石 IDE 实测）

宿主是**单线程**的：`当 真：服.处理一轮()` 而每轮立刻返回时，只有两条路

| 做法 | 后果 |
|---|---|
| 不停空转 | CPU 100% |
| `处理一轮()` + `时间.睡眠(30)` | 每个请求都要等最多一个间隔 ⇒ **p50 30.4ms / p95 60.8ms** |

IDE 实测：8ms 拍 ⇒ p50 10.5ms 但**空闲 CPU 2.8%**。延迟和功耗只能二选一。

## 修法

`HTTP服务端.处理一轮(最多=1, 等待毫秒=0)`：

- `0`（默认）= 现在的行为（立刻返回），**存量代码一个字都不用改**；
- `>0` = **没有连接时最多等这么久**。

```
服.处理一轮(1, 50)   ⇒   有请求立刻醒（延迟 1ms 级），没请求睡着（CPU ≈ 0）
```

⚠️ **只等第一个连接**：拿到一个之后立刻回到非阻塞模式，把这一轮该收的收完。
否则 `最多=10` 又只来了 1 个，会白等到超时。

## ⚠️ 这个文件里断言**墙上时间**的用例必须打 `@pytest.mark.计时`

移进串行节（`-m 计时`）是 AGENTS §1 第 3 条的规矩：

> `计时` 断言的是**墙上时间**，共享 runner 的负载能把同一份代码抬到 2~3 倍 ——
> 绝对耗时阈值**在 CI 上没有判别力**，只会假红挡发版。
> **墙上护栏的判据是「本机串行跑」**。

实测（M279 第一次 CI）：本机 `等 50ms` = 0.079 秒，CI Windows 上是 **0.421 秒**；
`30ms vs 200ms` 在 CI 上被抬成 `0.162 vs 0.219`，比例判据直接失效。
⇒ 这几条**只能本机跑**，CI 上是空白（这一点在 CHANGELOG 里写了）。

## ⚠️ Rust 侧为什么用 sleep 轮询而不是 select

`std` 没有 `select`/`poll`；引 `libc` / `socket2` 只为了这一处**不值** ——
本项目第三方依赖只剩 GUI 那几件（D115）。1ms 粒度对「交互式服务」够用：
实测 p50 < 2ms，空闲 10 秒的 CPU 也远低于 0.1s。
"""

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 起服务 + 报「等了多少秒」的骨架。`等待` 由各用例替换。
骨架 = '''导入 HTTP服务端
导入 时间
导入 文本 为 文本库
函数 处理(请求)：
    返回 HTTP服务端.构造响应(200, "ok")
令 服 = HTTP服务端.启动非阻塞({端口}, 处理)
令 起 = 时间.高精度时间()
令 个数 = 服.处理一轮(1, {等待})
令 耗 = 时间.高精度时间() - 起
打印("耗=" + 文本库.小数位(耗, 3) + " 次=" + 文本(个数) + " 口=" + 文本(服.端口()))
服.关闭()
'''


def _跑(引擎: str, tmp: Path, 源码: str, 超时=120) -> tuple:
    (tmp / "程序.jsh").write_text(源码, encoding="utf-8", newline="\n")
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"]
    else:
        命令 = [str(rust_exe_path()), "程序.jsh"]
    起 = time.time()
    r = subprocess.run(命令, cwd=str(tmp), capture_output=True, text=True,
                       encoding="utf-8", timeout=超时)
    墙 = time.time() - 起
    出 = [x for x in (r.stdout + r.stderr).replace("\r\n", "\n").splitlines() if x.strip()]
    结 = {}
    for x in 出:
        if x.startswith("耗="):
            for 片 in x.split():
                if "=" in 片:
                    k, v = 片.split("=", 1)
                    结[k] = v
    return 结, 出, 墙


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_不等待时立刻返回(引擎, tmp_path):
    """**回归护栏**：`处理一轮()` 不传第二个参数 ⇒ 立刻返回（与 M279 之前逐字相同）。

    ⚠️ 改默认行为是**破坏性**的，必须钉住。这条也是「存量代码一个字都不用改」的保证。
    """
    结, 出, _ = _跑(引擎, tmp_path, 骨架.format(端口=0, 等待=0))
    assert "耗" in 结, f"[{引擎}] 没有结果：{出[:6]}"
    assert float(结["耗"]) < 0.05, f"[{引擎}] 不等待却花了 {结['耗']} 秒：{出[:4]}"


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_等50毫秒真的等(引擎, tmp_path):
    """🔴 **核心**：`处理一轮(1, 50)` 在没有请求时要**等满 50ms**，然后返回 0。

    上限给 300ms 是因为 Windows 的 sleep 粒度可能到 15ms、CI 又是共享 runner。
    """
    结, 出, _ = _跑(引擎, tmp_path, 骨架.format(端口=0, 等待=50))
    assert "耗" in 结, f"[{引擎}] 没有结果：{出[:6]}"
    耗 = float(结["耗"])
    assert 0.04 <= 耗 < 0.3, f"[{引擎}] 等 50ms 实际花了 {耗} 秒：{出[:4]}"
    assert 结.get("次") == "0", f"[{引擎}] 没请求却处理了 {结.get('次')} 个：{出[:4]}"


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_等待按比例生效_不是碰巧(引擎, tmp_path):
    """两条不同的等待，耗时必须**跟着变** —— 这才说明参数真的被读了。

    ⚠️ 只测 50ms 的话，万一哪天变成「固定睡 50ms」，那条判据照样绿。
    """
    结短, _, _ = _跑(引擎, tmp_path, 骨架.format(端口=0, 等待=30))
    结长, _, _ = _跑(引擎, tmp_path, 骨架.format(端口=0, 等待=200))
    assert "耗" in 结短 and "耗" in 结长, "两侧都要有结果"
    短, 长 = float(结短["耗"]), float(结长["耗"])
    assert 长 > 短 * 2, f"[{引擎}] 200ms（{长}s）没明显比 30ms（{短}s）长"


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_有请求时立刻醒_不等到超时(引擎, tmp_path):
    """🔴 **这才是这一站的价值**：给了 1000ms 的等待，但请求在 200ms 时就到了
    ⇒ 必须**立刻醒**，不能傻等到 1000ms。

    做法：脚本先 `睡眠(300)`（让客户端连上），再 `处理一轮(1, 1000)`。
    醒得快 ⇒ 总耗时 ≈ 0.3~0.7 秒；傻等 ⇒ ≈ 1.3 秒。

    ⚠️ **端口由 Python 先占一个空闲的**，不从子进程 stdout 读 ——
    基石的 `打印` 在管道下是**缓冲**的，`readline()` 会一直等（第一版就这么卡的）。
    """
    # 先要一个空闲端口（绑 0 → 读号 → 立刻关）
    s0 = socket.socket()
    s0.bind(("127.0.0.1", 0))
    端口 = s0.getsockname()[1]
    s0.close()

    (tmp_path / "程序.jsh").write_text(
        "导入 HTTP服务端" + chr(10)
        + "导入 时间" + chr(10)
        + "导入 文本 为 文本库" + chr(10)
        + "函数 处理(请求)：" + chr(10)
        + '    返回 HTTP服务端.构造响应(200, "ok")' + chr(10)
        + f"令 服 = HTTP服务端.启动非阻塞({端口}, 处理)" + chr(10)
        + "时间.睡眠(0.3)" + chr(10)
        + "令 起 = 时间.高精度时间()" + chr(10)
        + "令 个数 = 服.处理一轮(1, 1000)" + chr(10)
        + "令 耗 = 时间.高精度时间() - 起" + chr(10)
        + '打印("等=" + 文本库.小数位(耗, 3) + " 次=" + 文本(个数))' + chr(10)
        + "服.关闭()" + chr(10),
        encoding="utf-8", newline="\n",
    )
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"]
    else:
        命令 = [str(rust_exe_path()), "程序.jsh"]

    # 隔 150ms 发一个请求（脚本那边 300ms 后才 `处理一轮`）
    def 发():
        time.sleep(0.15)
        for _ in range(3):                 # 端口刚关、服务还没起时可能被拒，重试几次
            try:
                c = socket.create_connection(("127.0.0.1", 端口), timeout=2)
                c.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                c.recv(4096)
                c.close()
                return
            except OSError:
                time.sleep(0.1)

    threading.Thread(target=发, daemon=True).start()
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", timeout=25)
    文 = (r.stdout + r.stderr).replace("\r\n", "\n")
    等 = None
    for x in 文.splitlines():
        for 片 in x.split():
            if 片.startswith("等="):
                等 = float(片.split("=", 1)[1])
    assert 等 is not None, f"[{引擎}] 没有结果：{文[:300]}"
    assert 等 < 0.8, (
        f"[{引擎}] 请求早就到了，却等了 {等}s —— 说明没有立刻醒（死等到 1000ms 了）"
    )


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_等待给负数要报错(引擎, tmp_path):
    """负数 ⇒ 当场报错，不能默默当 0。"""
    _, 出, _ = _跑(引擎, tmp_path, 骨架.format(端口=0, 等待=-1))
    assert not any("耗=" in x for x in 出), f"[{引擎}] 负数没报错：{出[:6]}"
    assert any("等待毫秒" in x or "E2005" in x or "E2002" in x for x in 出), (
        f"[{引擎}] 报错没提「等待毫秒」：{出[:6]}"
    )


@pytest.mark.计时
@pytest.mark.skipif(sys.platform.startswith("win"),
                    reason="Windows 没有 resource.RUSAGE_CHILDREN")
def test_空闲时的CPU远低于空转(tmp_path):
    """**空闲 CPU**：`处理一轮(1, 50)` 循环 5 秒，CPU 时间必须远低于 5 秒。

    ⚠️ **只验 Unix**（`RUSAGE_CHILDREN` 在 Windows 上不存在）。
    Windows 上这条是**空白** —— 但 macOS / Ubuntu 两个 job 覆盖了它。

    ⚠️ 阈值给得很松（5 秒墙上 < 0.5 秒 CPU）：空转会是 ≈ 5 秒，
    差一个数量级，不需要精确到 0.1。
    """
    (tmp_path / "程序.jsh").write_text(
        "导入 HTTP服务端" + chr(10)
        + "导入 时间" + chr(10)
        + "函数 处理(请求)：" + chr(10)
        + '    返回 HTTP服务端.构造响应(200, "ok")' + chr(10)
        + "令 服 = HTTP服务端.启动非阻塞(0, 处理)" + chr(10)
        + "令 终 = 时间.高精度时间() + 5.0" + chr(10)
        + "当 时间.高精度时间() < 终：" + chr(10)
        + "    服.处理一轮(1, 50)" + chr(10)
        + "服.关闭()" + chr(10),
        encoding="utf-8", newline="\n",
    )
    # ⚠️ **延迟导入**：`resource` 在 Windows 上根本不存在，顶层 import 会让
    #    整个文件 collection 失败（第一版就这么红的）。
    import resource

    前 = resource.getrusage(resource.RUSAGE_CHILDREN)
    subprocess.run([str(rust_exe_path()), "程序.jsh"], cwd=str(tmp_path),
                   capture_output=True, text=True, encoding="utf-8", timeout=120)
    后 = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (后.ru_utime - 前.ru_utime) + (后.ru_stime - 前.ru_stime)
    assert cpu < 0.5, f"空闲 5 秒花了 {cpu:.2f} 秒 CPU —— 像是在空转"
