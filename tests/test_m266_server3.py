# -*- coding: utf-8 -*-
"""M266 · 服务端三件：`主机` 参数 / 句柄 `停止()` / chunked+SSE。

来源：`营造框架` 清单的第 4、5、6 条。

## ① `主机` 参数

以前 `TcpListener::bind(("127.0.0.1", 端口))` **写死** —— 框架的 `配置["主机"]`
设了也不生效。局域网演示、手机调试第一步就卡住，而**服务端一切正常**（最难查的那类）。

现在 `启动(端口, 处理函数, 最多请求数, 非阻塞, 主机)` /
`启动非阻塞(端口, 处理函数, 最多请求数, 主机)` —— `主机` **加在最后**，
不破坏 `启动(端口, 处理, 10)` 这种位置写法。

## ② `停止()`

非阻塞服务以前只能靠 Ctrl+C 或外部 kill —— **测试收尾/优雅退出没有出口**。

`关闭()` 在 0.3.x 就有（M218 判据里写着），M266 加 `停止()` 作**别名**
（两个名字都收，成本为零）。

## ③ chunked / SSE

`{"状态": 200, "内容类型": "text/event-stream", "流": 生成函数}` ——
服务端**反复调用**生成函数，每次要一块；返回 `空` 就结束。

⚠️ **只在 Rust 宿主实现**。Python 侧走 `http.server`，它要 `Content-Length`
才能结束响应；chunked 得自己写裸 socket 收发循环，那是另一份实现。
所以 Python 侧**明确报错**（不静默）—— 见最后一条判据。
"""

import http.client
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(源: str, tmp_path, 超时=90):
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    return subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=超时, cwd=str(tmp_path))


def _起(源: str, tmp_path):
    """起一个打印端口的服务脚本，返回 (进程, 端口)。"""
    p = tmp_path / "服务.jsh"
    p.write_text(源, encoding="utf-8")
    进程 = subprocess.Popen([str(RUST), str(p)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(tmp_path),
                            encoding="utf-8", errors="replace", bufsize=1)
    for _ in range(80):
        行 = 进程.stdout.readline()
        if not 行:
            break
        m = re.search(r"端口=(\d+)", 行)
        if m:
            return 进程, int(m.group(1))
    进程.kill()
    进程.communicate(timeout=30)
    raise AssertionError("服务没起来")


_骨架 = '''\
导入 HTTP服务端
导入 时间

函数 处理(请求):
    返回 HTTP服务端.构造响应(200, "ok")

令 句柄 = HTTP服务端.启动非阻塞(0, 处理, 5, %s)
打印("端口=" + 文本(句柄.端口()))
令 右 = 0
当 右 < 200：
    句柄.处理一轮()
    时间.睡眠(0.05)
    右 += 1
'''


# ---------------------------------------------------------------------------
# ① 主机参数
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("主机, 该能连", [
    ("空", True),        # 默认 127.0.0.1
    ('"127.0.0.1"', True),
    ('"0.0.0.0"', True),
])
def test_主机参数能起服务(主机, 该能连, tmp_path):
    进程, 端口 = _起(_骨架 % 主机, tmp_path)
    try:
        连 = http.client.HTTPConnection("127.0.0.1", 端口, timeout=10)
        连.request("GET", "/a")
        assert 连.getresponse().status == 200
        连.close()
    finally:
        进程.kill()
        进程.communicate(timeout=30)


def test_主机写错要明确报错(tmp_path):
    """🔴 不能静默退回 127.0.0.1 —— 用户以为开了 `0.0.0.0`、实际只有本机，
    那是最难查的一种（手机连不上，服务端一切正常）。"""
    r = _跑('导入 HTTP服务端\n'
            '函数 处理(请求):\n'
            '    返回 HTTP服务端.构造响应(200, "ok")\n'
            'HTTP服务端.启动非阻塞(0, 处理, 1, "不是地址")\n', tmp_path)
    文 = r.stdout + r.stderr
    assert r.returncode != 0, f"写错地址居然起来了：{文[:300]}"
    assert "起不了服务" in 文, 文[:400]


# ---------------------------------------------------------------------------
# ② 停止 / 端口复用
# ---------------------------------------------------------------------------

def test_停止能关且端口立刻能复用(tmp_path):
    """🔴 「关了之后端口要立刻能复用」是用户的真实期待，也是测试收尾的前提。

    Windows 上 `close()` 之后立刻 `bind` 同一端口会 `EADDRINUSE` ——
    所以 `服务_关闭` 里显式 `drop` 了 listener。
    """
    r = _跑('导入 HTTP服务端\n'
            '导入 时间\n'
            '函数 处理(请求):\n'
            '    返回 HTTP服务端.构造响应(200, "ok")\n'
            '令 端口 = HTTP服务端.空闲端口()\n'
            '令 a = HTTP服务端.启动非阻塞(端口, 处理, 1)\n'
            '打印("停1:", a.停止())\n'
            '打印("停2:", a.停止())\n'
            '时间.睡眠(0.2)\n'
            '令 b = HTTP服务端.启动非阻塞(端口, 处理, 1)\n'
            '打印("复用:", b.端口() == 端口)\n'
            'b.停止()\n', tmp_path)
    出 = r.stdout
    assert r.returncode == 0, (r.stdout + r.stderr)[:600]
    assert "停1: 真" in 出, 出[:300]
    assert "停2: 假" in 出, f"不幂等：{出[:300]}"
    assert "复用: 真" in 出, f"端口没释放：{出[:300]}"


# ---------------------------------------------------------------------------
# ③ chunked / SSE
# ---------------------------------------------------------------------------

def test_SSE_走chunked(tmp_path):
    """🔴 真发 chunked：每块 `{长度:x}\\r\\n{内容}\\r\\n`，最后 `0\\r\\n\\r\\n`。

    断言的是**协议形状**，不是「有没有 data:」—— 后者不 chunked 也能有。
    """
    源 = '''\
导入 HTTP服务端
导入 时间

令 计数 = 0
函数 下一块():
    全局 计数
    计数 += 1
    如果 计数 > 3：
        返回 空
    返回 "data: 第" + 文本(计数) + "条\\n\\n"

函数 处理(请求):
    返回 {"状态": 200, "内容类型": "text/event-stream", "流": 下一块}

令 句柄 = HTTP服务端.启动非阻塞(0, 处理, 5)
打印("端口=" + 文本(句柄.端口()))
令 右 = 0
当 右 < 200：
    句柄.处理一轮()
    时间.睡眠(0.05)
    右 += 1
'''
    进程, 端口 = _起(源, tmp_path)
    try:
        with socket.create_connection(("127.0.0.1", 端口), timeout=15) as s:
            s.sendall(b"GET /sse HTTP/1.1\r\nHost: x\r\n\r\n")
            原 = b""
            while True:
                b = s.recv(4096)
                if not b:
                    break
                原 += b
        文 = 原.decode("utf-8", "replace")
        assert "Transfer-Encoding: chunked" in 文, 文[:400]
        assert "Content-Length" not in 文, f"chunked 不该有 Content-Length：{文[:400]}"
        assert "text/event-stream" in 文, 文[:400]
        # 三块 data + 结束块 0
        assert 文.count("data: 第") == 3, 文[:600]
        assert 文.rstrip().endswith("0"), f"没有结束块：{文[-80:]!r}"
    finally:
        进程.kill()
        进程.communicate(timeout=30)


def test_Python侧也支持chunked流式(tmp_path):
    """M374：Python 侧补齐 chunked / SSE（阻塞与非阻塞同 Rust 一致）——
    以前「只在 Rust 宿主实现」的边界已经消掉。

    这里用非阻塞服务 + 裸 socket 验**协议形状**：每块 `{长度:x}\r\n{内容}\r\n`，
    最后 `0\r\n\r\n`，没有 `Content-Length`；`HEAD` 只有头没有块。
    """
    def 跑(引擎):
        if 引擎 == "rust":
            命令 = [str(RUST)]
            cwd = str(tmp_path)
        else:
            命令 = [sys.executable, "-m", "oracle.jishi.cli"]
            cwd = str(ROOT)
        源 = '''\
导入 HTTP服务端
导入 时间
导入 文件

令 计数 = 0
函数 下一块():
    全局 计数
    计数 += 1
    如果 计数 > 3：
        返回 空
    返回 "data: 第" + 文本(计数) + "条\\n\\n"

函数 处理(请求):
    返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")

令 句柄 = HTTP服务端.启动非阻塞(0, 处理, 5)
文件.写文本("__端口__", 文本(句柄.端口()))
令 右 = 0
当 右 < 300：
    句柄.处理一轮(1, 50)
    右 += 1
'''
        端口文件 = tmp_path / f"port_{os.getpid()}_{引擎}.txt"
        if 端口文件.exists():
            端口文件.unlink()
        脚本 = tmp_path / f"sse-{os.getpid()}-{引擎}.jsh"
        脚本.write_text(源.replace("__端口__", str(端口文件).replace("\\", "/")),
                        encoding="utf-8", newline="\n")
        进程 = subprocess.Popen(命令 + [str(脚本)], cwd=cwd, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            import time as _t
            截 = _t.time() + 15
            while _t.time() < 截:
                if 端口文件.is_file() and 端口文件.read_text(encoding="utf-8").strip():
                    break
                _t.sleep(0.05)
            端口 = int(端口文件.read_text(encoding="utf-8").strip())
            with socket.create_connection(("127.0.0.1", 端口), timeout=15) as s:
                s.sendall(b"GET /sse HTTP/1.1\r\nHost: x\r\n\r\n")
                原 = b""
                while True:
                    b = s.recv(4096)
                    if not b:
                        break
                    原 += b
            with socket.create_connection(("127.0.0.1", 端口), timeout=15) as s:
                s.sendall(b"HEAD /sse HTTP/1.1\r\nHost: x\r\n\r\n")
                头 = b""
                while True:
                    b = s.recv(4096)
                    if not b:
                        break
                    头 += b
            return 原.decode("utf-8", "replace"), 头.decode("utf-8", "replace")
        finally:
            if 进程.poll() is None:
                进程.kill()
                进程.communicate(timeout=30)

    出 = {}
    for 引擎 in ("rust", "python"):
        出[引擎] = 跑(引擎)
    for 引擎, (文, 头) in 出.items():
        assert "Transfer-Encoding: chunked" in 文, (引擎, 文[:400])
        assert "Content-Length" not in 文, (引擎, 文[:400])
        assert "text/event-stream" in 文, (引擎, 文[:400])
        assert 文.count("data: 第") == 3, (引擎, 文[:600])
        assert 文.rstrip().endswith("0"), (引擎, 文[-80:])
        # HEAD：有响应头（含 chunked 标记）但没有正文、没有块
        assert "Transfer-Encoding: chunked" in 头, (引擎, 头[:300])
        assert "data: 第" not in 头 and not 头.rstrip().endswith("0"), (引擎, 头[-120:])
    # 两宿主同一个响应头形状（ETag 之类没有；纯文本状态行比对）
    assert 出["rust"][0].split("\r\n\r\n", 1)[1] == 出["python"][0].split("\r\n\r\n", 1)[1]
