# -*- coding: utf-8 -*-
"""M263 · 请求侧二进制：`解析请求` 的正文不再被 UTF-8 重编码。

## 问题（`营造框架` 的 W5 请求侧）

`解析请求` 的 `正文` 字段是**文本**，而 HTTP 正文本来可以是任意字节
（上传的图片、压缩包）。以前整段 `String::from_utf8_lossy` / `decode("utf-8", "replace")`，
**二进制在第一道关就被替换成 U+FFFD** —— 用户「传上去了」，打开却是坏的。

## 修法

`解析请求(请求文本, 正文字节=空)`：给了第二参就在字典里多一个 `"正文字节"`
（真字节）。`启动` / `启动非阻塞` 起的服务**自动传**，所以处理函数拿到的请求里
一定有它。

🔴 **第二参不传时返回的字典与以前逐字节相同**（不多那个键）—— 老代码不受影响。

## 三条判据的分工

1. **旧调用一个字节都不变** —— 「改了但没改坏」的底线；
2. **给了字节就有 `正文字节`** —— 函数层接得住；
3. **真起服务、真发二进制** —— 真正的丢字节发生在**读 socket** 那一层
   （`读原始请求` / `_读原始请求` 都做过 `from_utf8_lossy`），只测函数抓不到它。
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

#: 一段**真二进制**：`\\x89PNG\\x00\\xff` —— 含 0x00 和 0xFF，
#: UTF-8 解不活（会被换成 U+FFFD），所以「长度对」不算数，必须逐字节比。
二进制 = bytes([0x89, 0x50, 0x4E, 0x47, 0x00, 0xFF])


def _跑(源: str, tmp_path) -> tuple[str, str, int]:
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    r = subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=90, cwd=str(tmp_path))
    return r.stdout, r.stderr, r.returncode


# ---------------------------------------------------------------------------
# ① 纯函数层
# ---------------------------------------------------------------------------

def test_解析请求给字节就有正文字节(tmp_path):
    源 = (
        '导入 HTTP服务端\n'
        '导入 编码\n'
        '令 头 = "POST /a HTTP/1.1\\r\\nHost: x\\r\\nContent-Length: 3\\r\\n\\r\\n"\n'
        '令 r = HTTP服务端.解析请求(头 + "abc", 编码.文本字节("abc"))\n'
        '打印("有:", "正文字节" 在 r)\n'
        '打印("长度:", 长度(r["正文字节"]))\n'
        '打印("内容:", 编码.字节文本(r["正文字节"]))\n'
    )
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert "有: 真" in 出, 出[:300]
    assert "长度: 3" in 出, 出[:300]
    assert "内容: abc" in 出, 出[:300]


def test_解析请求不给字节时字典与以前一致(tmp_path):
    """🔴 **不破坏**：老调用（只给一个参数）拿到的字典**不能多那个键**。

    处理函数里若有 `遍历 键 在 请求` 或按 `长度(请求)` 判断的逻辑，多一个键就会变。
    """
    源 = (
        '导入 HTTP服务端\n'
        '令 r = HTTP服务端.解析请求("GET /a HTTP/1.1\\r\\nHost: x\\r\\n\\r\\n")\n'
        '打印("有:", "正文字节" 在 r)\n'
        '打印("键数:", 长度(r))\n'
    )
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert "有: 假" in 出, 出[:300]
    # ⚠️ **M268 起是 7 不是 6**：`解析请求` 多了 `查询多值`（同名键的全部值）；
    #    **M374 起是 8**：多了 `原始方法`（框架可能把 HEAD 改成 GET，要看真正的方法）。
    #    这是**有意的**新增 —— 老键的行为一个都没变。
    #    这条判据的本意是「别偷偷**改**已有的键」，不是「永远不许加键」。
    assert "键数: 8" in 出, f"解析请求的键集合变了：{出[:300]}"


# ---------------------------------------------------------------------------
# ② 真起服务、真发请求：二进制要**逐字节**回来
# ---------------------------------------------------------------------------

def test_起服务收到二进制正文(tmp_path):
    """🔴 这一条才是 M263 的目的。

    ⚠️ **`启动非阻塞` 不会自己处理请求** —— 它把监听设成非阻塞、返回句柄，
    要你自己在循环里调 `处理一轮()`（M218 的设计：单 VM 单线程，处理函数
    必须跑在用户脚本的线程上）。所以脚本里那个 `当` 循环不是「等」，是**干活**。
    """
    源 = '''\
导入 HTTP服务端
导入 时间
导入 编码

函数 处理(请求):
    令 体 = 请求["正文字节"]
    打印("LEN=" + 文本(长度(体)))
    打印("HEX=" + 编码.十六进制编码(体))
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
        行们 = []
        for _ in range(60):
            行 = 进程.stdout.readline()
            if not 行:
                break
            行们.append(行)
            m = re.search(r"端口=(\d+)", 行)
            if m:
                端口 = int(m.group(1))
                break
        assert 端口, f"没拿到端口，启动输出：{''.join(行们)[:400]}"

        连 = http.client.HTTPConnection("127.0.0.1", 端口, timeout=15)
        # ⚠️ 路径用 ASCII：`http.client` 的请求行按 latin-1 编，
        #    中文路径会 `UnicodeEncodeError`（那是客户端的事，不是服务端的）。
        连.request("POST", "/upload", body=二进制,
                   headers={"Content-Type": "application/octet-stream"})
        应答 = 连.getresponse()
        assert 应答.status == 200, f"状态 {应答.status}"
        应答.read()
        连.close()

        期望 = "".join(f"{b:02x}" for b in 二进制)
        全文 = ""
        for _ in range(60):
            行 = 进程.stdout.readline()
            if not 行:
                break
            全文 += 行
            if 行.startswith("HEX="):
                break
        assert f"LEN={len(二进制)}" in 全文, f"长度不对：{全文[:400]}"
        assert f"HEX={期望}" in 全文, f"字节被改了：期望 {期望}\n实际 {全文[:600]}"
    finally:
        进程.kill()
        进程.communicate(timeout=30)
