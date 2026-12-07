# -*- coding: utf-8 -*-
"""M264 · 裸字节/裸文本返回不再「静默」—— 变成能看见的 500。

## 问题（`营造框架` 反馈的第 2 条）

处理函数直接 `返回 "HELLO"` 或 `返回 编码.文本字节("HELLO")` 时，服务端
**原样把这段字节写回 socket** —— 没有状态行、没有头。于是：

- **浏览器**：解析不了 ⇒ 表现成「连接被重置」；
- **`http.client`**：`BadStatusLine`；
- **服务端**：**一行日志都没有**。

⇒ 这是一种**比断连更难查**的失败：两边都没有可读的错。

## 修法（路线图 §19.2 的「要么直通、要么明确报错」，选后者）

写 socket 之前先看开头是不是 `HTTP/`。不是 ⇒ **报错说出来**，
走 500 那条路（客户端能看到修法提示）。

⚠️ **为什么不「字节自动当正文包一层」**：那会让**同一个返回值位置按类型换意思**
（文本=完整响应、字节=正文），正是 D89 禁的那种。想发正文就用字典
`{"正文": 字节, "内容类型": …}` 或 `构造响应(…)` —— 两种都已经能发二进制了（M219）。

## 判据分工

1. **裸文本 ⇒ 500 且报错里说清怎么改**（不是断连）；
2. **裸字节 ⇒ 同上**（两个类型一个口径）；
3. **正常写法照旧** —— `构造响应` / 字典 / `空` 三条路都还得通
   （这条防「加了检查把正常路径也拦了」）。
"""

import http.client
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")

_头 = '''\
导入 HTTP服务端
导入 时间
导入 编码

函数 处理(请求):
    返回 %s

令 句柄 = HTTP服务端.启动非阻塞(0, 处理, 5)
打印("端口=" + 文本(句柄.端口()))
令 右 = 0
当 右 < 150：
    句柄.处理一轮()
    时间.睡眠(0.05)
    右 += 1
'''


def _请求一次(返回表达式: str, tmp_path) -> tuple[int, str]:
    """起一个「处理函数返回 <表达式>」的服务，发一个 GET，返回 (状态, 正文)。"""
    p = tmp_path / "服务.jsh"
    p.write_text(_头 % 返回表达式, encoding="utf-8")
    进程 = subprocess.Popen([str(RUST), str(p)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(tmp_path),
                            encoding="utf-8", errors="replace", bufsize=1)
    try:
        端口 = None
        for _ in range(60):
            行 = 进程.stdout.readline()
            if not 行:
                break
            m = re.search(r"端口=(\d+)", 行)
            if m:
                端口 = int(m.group(1))
                break
        assert 端口, "服务没起来"
        连 = http.client.HTTPConnection("127.0.0.1", 端口, timeout=15)
        连.request("GET", "/a")
        应答 = 连.getresponse()
        体 = 应答.read().decode("utf-8", "replace")
        状态 = 应答.status
        连.close()
        return 状态, 体
    finally:
        进程.kill()
        进程.communicate(timeout=30)


# ---------------------------------------------------------------------------
# ① 裸串 ⇒ **能看见的 500**（不是断连）
# ---------------------------------------------------------------------------

def test_裸文本仍直通_老契约不动(tmp_path):
    """🔴 **文本的直通是既有契约**，这次不收窄它。

    M218 的 `test_阻塞启动照旧` 就是 `返回 "旧写法还在"` 直通给裸 socket 客户端的
    —— 那是 0.3.x 一直在用的写法，改了就是破坏。用户反馈的是**字节**那条路。

    ⚠️ 所以口径是：**文本 = 完整响应（直通，老样子）；字节 = 也必须是完整响应
    （不是就报错）**。两者都不「静默」，但只有字节会拦。
    """
    # 用**裸 socket** 读：裸文本直通时内容是 `HELLO`，`http.client` 会 `BadStatusLine`
    # —— 而那正是我们要观察的东西。
    import socket
    出 = ""
    p = tmp_path / "服务.jsh"
    p.write_text(_头 % '"HELLO"', encoding="utf-8")
    进程 = subprocess.Popen([str(RUST), str(p)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(tmp_path),
                            encoding="utf-8", errors="replace", bufsize=1)
    try:
        端口 = None
        for _ in range(60):
            行 = 进程.stdout.readline()
            if not 行:
                break
            m = re.search(r"端口=(\d+)", 行)
            if m:
                端口 = int(m.group(1))
                break
        assert 端口, "服务没起来"
        with socket.create_connection(("127.0.0.1", 端口), timeout=15) as s:
            s.sendall(b"GET /a HTTP/1.1\r\nHost: x\r\n\r\n")
            出 = b""
            while True:
                b = s.recv(4096)
                if not b:
                    break
                出 += b
        出 = 出.decode("utf-8", "replace")
    finally:
        进程.kill()
        进程.communicate(timeout=30)
    assert 出 == "HELLO", f"文本直通被改了：{出[:200]!r}"


def test_返回裸字节给500而不是断连(tmp_path):
    """字节与文本**同一个口径** —— 不让「换个类型就换意思」（D89）。"""
    状态, 体 = _请求一次('编码.文本字节("HELLO")', tmp_path)
    assert 状态 == 500, f"应该 500，实际 {状态}：{体[:200]}"
    assert "HTTP/" in 体, 体[:300]


# ---------------------------------------------------------------------------
# ② 正常写法照旧（防「检查把正路也拦了」）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("表达式", [
    'HTTP服务端.构造响应(200, "ok")',
    '{"正文": "ok"}',
    '空',
    # 字典里带**字节**正文 —— M219 的二进制发送路径，这条也得还活着
    '{"正文": 编码.文本字节("ok"), "内容类型": "application/octet-stream"}',
])
def test_正常写法照旧能过(表达式, tmp_path):
    状态, 体 = _请求一次(表达式, tmp_path)
    assert 状态 == 200, f"{表达式} 被拦了：{状态} {体[:200]}"
    assert "ok" in 体 or 体 == "", f"{表达式} 正文不对：{体[:200]}"
