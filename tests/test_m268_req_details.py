# -*- coding: utf-8 -*-
"""M268 · 请求细节：查询多值 / 远端地址。

来源：`营造框架` 清单里那两处「拿不到」。

## ① 查询多值

`?x=1&x=2` 以前**只剩 `x=2`**（字典同名覆盖）。丢得很安静：不报错，只是少一个。
多选复选框、多标签筛选这类表单直接丢数据。

口径：
- `查询` **保持老行为**（后值覆盖）—— 不破坏已有代码；
- `查询多值` 是**新键**：`{"x": ["1", "2"], "y": ["3"]}`，每个键都在。

## ② 远端地址

以前只有 `X-Forwarded-For` 一条路 —— **直连时那个头根本不存在**，
于是「谁在访问我的服务」对本地小服务来说是空的。

现在请求字典里有 `"远端"`（客户端 IP），拿不到时给 `"未知"`（不报错、不静默）。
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


def _跑(源: str, tmp_path, 引擎="rust"):
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    if 引擎 == "rust":
        命令 = [str(RUST), str(p)]
        cwd = str(tmp_path)
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
        cwd = str(ROOT)
    return subprocess.run(命令, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120, cwd=cwd)


# ---------------------------------------------------------------------------
# ① 查询多值
# ---------------------------------------------------------------------------

def test_查询多值两个值都在(tmp_path):
    """🔴 老行为（`查询` 后值覆盖）与新键（`查询多值`）要**同时**成立。

    只测「多值拿到了」不够 —— 还得确认老键没被改（改了就是破坏）。
    """
    源 = ('导入 HTTP服务端\n'
          '令 r = HTTP服务端.解析请求("GET /a?x=1&x=2&y=3 HTTP/1.1\\r\\nHost: h\\r\\n\\r\\n")\n'
          '打印("老:", r["查询"]["x"])\n'
          '打印("多:", 长度(r["查询多值"]["x"]))\n'
          '打印("首:", r["查询多值"]["x"][0])\n'
          '打印("尾:", r["查询多值"]["x"][1])\n'
          '打印("单键:", 长度(r["查询多值"]["y"]))\n')
    r = _跑(源, tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:600]
    出 = r.stdout
    assert "老: 2" in 出, f"`查询` 的老行为被改了：{出[:300]}"
    assert "多: 2" in 出, 出[:300]
    assert "首: 1" in 出, f"顺序不对（先来的应在前面）：{出[:300]}"
    assert "尾: 2" in 出, 出[:300]
    assert "单键: 1" in 出, 出[:300]


def test_查询多值两侧一致(tmp_path):
    """树遍历与宿主同口径（两份实现各写一份）。"""
    源 = ('导入 HTTP服务端\n'
          '令 r = HTTP服务端.解析请求("GET /a?x=1&x=2 HTTP/1.1\\r\\nHost: h\\r\\n\\r\\n")\n'
          '打印(文本(r["查询多值"]["x"]))\n')
    宿 = _跑(源, tmp_path, "rust")
    树 = _跑(源, tmp_path, "tree")
    assert 宿.returncode == 0 and 树.returncode == 0
    树出 = "\n".join(x for x in 树.stdout.splitlines() if not x.startswith("提示："))
    assert 宿.stdout.strip() == 树出.strip(), (
        f"两侧不一致：宿主 {宿.stdout[:200]} / 树遍历 {树出[:200]}")


# ---------------------------------------------------------------------------
# ② 远端地址
# ---------------------------------------------------------------------------

def test_真请求能拿到远端地址(tmp_path):
    """🔴 真起服务、真发请求 —— `解析请求` 是纯函数，**拿不到 socket 地址**，
    远端是在服务端那层补的，只测函数发现不了。"""
    源 = '''\
导入 HTTP服务端
导入 时间

函数 处理(请求):
    打印("远端=" + 文本(请求["远端"]))
    返回 HTTP服务端.构造响应(200, "ok")

令 句柄 = HTTP服务端.启动非阻塞(0, 处理, 5)
打印("端口=" + 文本(句柄.端口()))
令 右 = 0
当 右 < 200：
    句柄.处理一轮()
    时间.睡眠(0.05)
    右 += 1
'''
    p = tmp_path / "服务.jsh"
    p.write_text(源, encoding="utf-8")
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
        assert 连.getresponse().status == 200
        连.close()

        全文 = ""
        for _ in range(60):
            行 = 进程.stdout.readline()
            if not 行:
                break
            全文 += 行
            if 行.startswith("远端="):
                break
        assert "远端=127.0.0.1" in 全文, f"远端地址不对：{全文[:400]}"
    finally:
        进程.kill()
        进程.communicate(timeout=30)
