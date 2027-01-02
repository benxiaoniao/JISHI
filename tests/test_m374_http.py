# -*- coding: utf-8 -*-
"""M374 · HTTP 服务端协议健壮性与流式 / Range（E 段第四站，无语法变更）。

判据照 `docs/路径图-0.4.2.md` §30.4 与 D231：

1. **HEAD 语义**：内置服务保留 GET 的 `Content-Length` / `ETag` / `Content-Type` 等头
   但**不发正文**（普通响应 / 流式 / 文件应答都如此）；`请求` 暴露 `原始方法`
   （框架把 `方法` 改成 GET 去匹配路由时看它）。
2. **畸形请求行防御**：非 ASCII / 控制字符 / 段数不是 2–3 / 方法不是 token /
   目标不以 `/` 开头 / 版本不像 `HTTP/1.1` → `400` 并关连接；读请求 2 秒超时、
   不完整请求头/正文也 `400`；半个连接拖不死整台单线程服务。
3. **流式 / 分块与 Range**：`HTTP服务端.流响应(...)`（chunked / SSE，两宿主阻塞与
   非阻塞都支持）；`HTTP服务端.文件响应(...)` 按 64 KiB 块发（不整文件进内存），
   自动 `ETag` / `If-None-Match` → 304、`Accept-Ranges: bytes`、`Range` → 206 +
   `Content-Range`（分段拼接与整文件一致；多段暂按整文件 200；不可满足 416）、
   文件不存在 404；`HEAD` 不移交正文。
4. **内存峰值有界**：32 MiB 文件下载过程服务器工作集增量 < 8 MiB（实测 Rust ≈0.3
   MiB / Python ≈0 MiB；整文件读入会 ≥32 MiB）。

⚠️ 判据自己起本地服务（`127.0.0.1`），不连外网；端口全部 `启动非阻塞(0)` 由系统分配
（阻塞版用 `空闲端口()` 先问一个）。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import ROOT, rust_exe_path  # noqa: E402

RUST = rust_exe_path()
PY = sys.executable
_宿主 = {"py": [PY, "-m", "oracle.jishi.cli"], "rs": [str(RUST)]}

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑纯(引擎: str, tmp_path: Path, 源: str, 名: str = "程序.jsh"):
    f = tmp_path / f"{os.getpid()}_{名}"
    f.write_text(源, encoding="utf-8", newline="\n")
    r = subprocess.run(_宿主[引擎] + [str(f)], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    return r.returncode, (r.stdout + r.stderr).replace("\r\n", "\n")


def _起服务(引擎: str, tmp_path: Path, 脚本源: str, 端口文件: Path, 超时=20):
    """起一个非阻塞/阻塞服务脚本，等端口文件出现 → 返回 `(进程, 端口)`。"""
    脚本 = tmp_path / f"服务_{os.getpid()}_{引擎}.jsh"
    脚本.write_text(脚本源, encoding="utf-8", newline="\n")
    p = subprocess.Popen(_宿主[引擎] + [str(脚本)], cwd=str(tmp_path),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace")
    期限 = time.time() + 超时
    while time.time() < 期限:
        if 端口文件.is_file():
            t = 端口文件.read_text(encoding="utf-8").strip()
            if t:
                return p, int(t)
        if p.poll() is not None:
            断 = (p.stdout.read() or "") + (p.stderr.read() or "")
            raise AssertionError(f"[{引擎}] 服务没起来就退了：{断[:800]}")
        time.sleep(0.03)
    p.kill()
    raise AssertionError(f"[{引擎}] 服务 {超时} 秒内没写出端口文件")


def _发(端口: int, 原始: bytes, 超时: float = 8.0) -> bytes:
    """发一条原始请求，读到连接关闭（服务端 `Connection: close`）。"""
    s = socket.create_connection(("127.0.0.1", 端口), timeout=5)
    s.settimeout(超时)
    try:
        s.sendall(原始)
        块们 = []
        while True:
            try:
                块 = s.recv(65536)
            except socket.timeout:
                break
            if not 块:
                break
            块们.append(块)
        return b"".join(块们)
    finally:
        s.close()


def _分头(响应: bytes):
    """完整响应字节 → `(头文本, 体字节)`。"""
    h, sep, b = 响应.partition(b"\r\n\r\n")
    assert sep, f"响应没有头结束空行：{响应[:200]!r}"
    return h.decode("utf-8", "replace"), b


def _头字典(头文本: str) -> dict:
    d = {}
    for 行 in 头文本.split("\r\n")[1:]:
        if ":" in 行:
            k, _, v = 行.partition(":")
            d[k.strip().lower()] = v.strip()
    return d


def _解块(体: bytes):
    """chunked 正文 → `(拼接后正文, 块列表)`（并校验帧格式）。"""
    出 = b""
    块们 = []
    i = 0
    while True:
        j = 体.find(b"\r\n", i)
        assert j >= 0, f"chunked 缺长度行：{体[i:i + 40]!r}"
        长 = int(体[i:j].decode("ascii"), 16)
        i = j + 2
        if 长 == 0:
            assert 体[i:i + 2] == b"\r\n", f"结束块后不是空行：{体[i:i + 8]!r}"
            i += 2
            break
        块 = 体[i:i + 长]
        assert len(块) == 长
        块们.append(块)
        出 += 块
        i += 长
        assert 体[i:i + 2] == b"\r\n", f"块后不是 CRLF：{体[i:i + 8]!r}"
        i += 2
    return 出, 块们, i


def _循环骨架(处理体: str, 请求数: int, 端口文件: Path, 尾段: str = "") -> str:
    """非阻塞服务骨架：写端口文件 → 循环到收够 `请求数` 个请求 → 打印尾段 → 关闭。"""
    端口路径 = str(端口文件).replace("\\", "/")
    return (
        "导入 HTTP服务端\n"
        "导入 文件\n"
        + 处理体
        + "令 服 = HTTP服务端.启动非阻塞(0, 处理)\n"
        + f'文件.写文本("{端口路径}", 文本(服.端口()))\n'
        + "令 右 = 0\n"
        + f"当 服.请求数() < {请求数} 与 右 < 4000：\n"
        + "    服.处理一轮(1, 20)\n"
        + "    右 += 1\n"
        + "服.关闭()\n"
        + 尾段
        + f'打印("完成", 服.请求数())\n'
    )


# ---------------------------------------------------------------------------
# 一、纯函数：原始方法 + 畸形请求行（两宿主同文案）
# ---------------------------------------------------------------------------

def test_解析请求原始方法与畸形请求行两宿主一致(tmp_path: Path):
    源 = r'''导入 HTTP服务端
令 正 = HTTP服务端.解析请求("HEAD /a HTTP/1.1\r\nHost: h\r\n\r\n")
打印("正=" + 正["方法"] + "/" + 正["原始方法"] + " 键数=" + 文本(长度(正)))
令 两段 = HTTP服务端.解析请求("GET /\r\n\r\n")
打印("两段=" + 两段["方法"] + "/" + 两段["原始方法"] + " 版本=" + 两段["版本"])
函数 试(名, 文):
    尝试：
        HTTP服务端.解析请求(文)
        打印(名 + "=没报错")
    捕获 异常 为 e：
        打印(名 + "=" + 文本(e))
试("四段", "GET /a b HTTP/1.1\r\n\r\n")
试("控制", "GET /a" + 字符(1) + " HTTP/1.1\r\n\r\n")
试("空字节", "GET /a" + 字符(0) + "b HTTP/1.1\r\n\r\n")
试("坏方法", "G@T /a HTTP/1.1\r\n\r\n")
试("坏目标", "GET abc HTTP/1.1\r\n\r\n")
试("坏版本", "GET / HTTP/1\r\n\r\n")
试("坏版本2", "GET / HTTP/1.1.1\r\n\r\n")
试("一段", "GET\r\n\r\n")
试("中文路径", "GET /文档 HTTP/1.1\r\n\r\n")
试("绝对形", "GET http://本机/a HTTP/1.1\r\n\r\n")
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:800]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:/n{出['py']}\nrs:/n{出['rs']}"
    行 = {x.split("=", 1)[0]: x.split("=", 1)[1] for x in 出["py"].splitlines() if "=" in x}
    assert 行["正"] == "HEAD/HEAD 键数=8"
    assert 行["两段"] == "GET/GET 版本=HTTP/1.1"
    for 名, 关键 in (
        ("四段", "第一行该是「方法 路径 版本」"),
        ("控制", "请求行里有控制字符"),
        ("空字节", "请求行里有控制字符"),
        ("坏方法", "请求方法「G@T」不合法"),
        ("坏目标", "请求目标「abc」不合法"),
        ("坏版本", "HTTP 版本「HTTP/1」不合法"),
        ("坏版本2", "HTTP 版本「HTTP/1.1.1」不合法"),
        ("一段", "第一行该是「方法 路径 版本」"),
        ("中文路径", "请求行里有非 ASCII 字节"),
        ("绝对形", "请求行里有非 ASCII 字节"),
    ):
        e = 行[名]
        assert "E2005" in e, (名, e)
        assert 关键 in e, (名, e)
        assert "没报错" not in e, (名, e)


def test_文件响应流响应构造器两宿主一致(tmp_path: Path):
    源 = r'''导入 HTTP服务端
令 f = HTTP服务端.文件响应("甲/乙.bin")
打印("f=" + f["文件"] + "|" + f["内容类型"] + "|" + 文本(f["状态"]) + "|" + 文本("头" 在 f))
令 g = HTTP服务端.文件响应("甲.bin", "text/plain", {"X-A": "1"}, 206)
打印("g=" + g["内容类型"] + "|" + 文本(g["状态"]) + "|" + g["头"]["X-A"])
函数 恒():
    返回 空
令 s = HTTP服务端.流响应(恒)
打印("s=" + 文本(s["状态"]) + "|" + s["内容类型"] + "|" + 文本("流" 在 s) + "|" + 文本("头" 在 s))
令 s2 = HTTP服务端.流响应(恒, 201, "text/event-stream", [["Cache-Control", "no-cache"]])
打印("s2=" + 文本(s2["状态"]) + "|" + s2["内容类型"] + "|" + s2["头"][0][0])
函数 试(名, 体):
    尝试：
        体()
        打印(名 + "=没报错")
    捕获 异常 为 e：
        打印(名 + "=" + 文本(e))
试("空路径", 函数()：HTTP服务端.文件响应(""))
试("类型", 函数()：HTTP服务端.文件响应(1))
试("自填头", 函数()：HTTP服务端.文件响应("a", "text/plain", {"Content-Length": "1"}))
试("状态小", 函数()：HTTP服务端.文件响应("a", "text/plain", 空, 99))
试("流非函数", 函数()：HTTP服务端.流响应(1))
试("流状态", 函数()：HTTP服务端.流响应(恒, 600))
试("流坏头", 函数()：HTTP服务端.流响应(恒, 200, "text/plain", {"Connection": "x"}))
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:800]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:/n{出['py']}\nrs:/n{出['rs']}"
    文 = 出["py"]
    assert "f=甲/乙.bin|application/octet-stream|200|假" in 文, 文
    assert "g=text/plain|206|1" in 文, 文
    assert "s=200|text/plain; charset=utf-8|真|假" in 文, 文
    assert "s2=201|text/event-stream|Cache-Control" in 文, 文
    for 关键 in ("文件路径不能是空串", "文件路径要是文本", "由框架自己填",
                 "状态码要在 100–599 之间，现在是 99", "要给一个**函数**",
                 "状态码要在 100–599 之间，现在是 600", "由框架自己填"):
        assert 关键 in 文, (关键, 文)
    assert "没报错" not in 文, 文


# ---------------------------------------------------------------------------
# 二、HEAD 语义（两宿主、真服务）
# ---------------------------------------------------------------------------

def test_HEAD保留头不发正文_两宿主(tmp_path: Path):
    数据 = b"0123456789"
    (tmp_path / "f.bin").write_bytes(数据)
    fpath = str(tmp_path / "f.bin").replace("\\", "/")
    pf = tmp_path / f"port_{os.getpid()}_head.txt"
    处理体 = f'''令 文件路径 = "{fpath}"
令 生成次数 = 0
函数 下一块():
    全局 生成次数
    生成次数 += 1
    如果 生成次数 > 3：
        返回 空
    返回 "块" + 文本(生成次数)
函数 处理(请求):
    令 p = 请求["路径"]
    如果 p == "/h":
        返回 HTTP服务端.构造响应(200, "0123456789", "text/plain; charset=utf-8")
    如果 p == "/f":
        返回 HTTP服务端.文件响应(文件路径, "application/octet-stream")
    如果 p == "/s":
        返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")
    返回 HTTP服务端.构造响应(404, "no")
'''
    # 请求：HEAD /h, GET /h, HEAD /f, GET /f, HEAD /s, HEAD /nope = 6
    源 = _循环骨架(处理体, 6, pf, '打印("生成次数", 生成次数)\n')
    结果 = {}
    for 引擎 in ("py", "rs"):
        if pf.exists():
            pf.unlink()
        p, 端口 = _起服务(引擎, tmp_path, 源, pf)
        try:
            响 = [_发(端口, b"HEAD /h HTTP/1.1\r\nHost: h\r\n\r\n"),
                  _发(端口, b"GET /h HTTP/1.1\r\nHost: h\r\n\r\n"),
                  _发(端口, b"HEAD /f HTTP/1.1\r\nHost: h\r\n\r\n"),
                  _发(端口, b"GET /f HTTP/1.1\r\nHost: h\r\n\r\n"),
                  _发(端口, b"HEAD /s HTTP/1.1\r\nHost: h\r\n\r\n"),
                  _发(端口, b"HEAD /nope HTTP/1.1\r\nHost: h\r\n\r\n")]
            出, 错 = p.communicate(timeout=30)
            assert p.returncode == 0, f"[{引擎}] 退出 {p.returncode}：{错[:600]}"
            结果[引擎] = (响, (出 or "").replace("\r\n", "\n"))
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
    assert 结果["py"] == 结果["rs"], "两宿主 HEAD 响应不一致"
    响, 出 = 结果["py"]
    # HEAD /h：头齐全、无正文
    h, b = _分头(响[0])
    assert h.splitlines()[0] == "HTTP/1.1 200 OK", h
    d = _头字典(h)
    assert d["content-length"] == "10" and d["content-type"] == "text/plain; charset=utf-8", d
    assert b == b"", f"HEAD 居然发了正文：{b!r}"
    # GET /h：正文照旧
    h2, b2 = _分头(响[1])
    assert b2 == 数据, b2
    # HEAD /f：真实长度 + ETag + Accept-Ranges，无正文
    hf, bf = _分头(响[2])
    df = _头字典(hf)
    assert hf.splitlines()[0] == "HTTP/1.1 200 OK", hf
    assert df["content-length"] == "10" and df["content-type"] == "application/octet-stream", df
    assert df["etag"].startswith('"') and df["etag"].endswith('"'), df
    assert df["accept-ranges"] == "bytes", df
    assert bf == b"", bf
    # GET /f：字节一致
    _, bg = _分头(响[3])
    assert bg == 数据, bg
    # HEAD /s：chunked 头、无正文（也不该调生成函数）
    hs, bs = _分头(响[4])
    assert "Transfer-Encoding: chunked" in hs, hs
    assert "content-length" not in _头字典(hs), hs
    assert bs == b"", bs
    # HEAD /nope：404 头保留长度、无正文
    hn, bn = _分头(响[5])
    assert hn.splitlines()[0] == "HTTP/1.1 404 Not Found", hn
    assert _头字典(hn)["content-length"] == "2", hn
    assert bn == b"", bn
    assert "生成次数 0" in 出, f"HEAD 流式调了生成函数：{出!r}"
    assert "完成 6" in 出, 出


# ---------------------------------------------------------------------------
# 三、畸形请求行防御（400 + 关连接 + 后续照常）
# ---------------------------------------------------------------------------

def _发并半闭(端口: int, 原始: bytes, 超时: float = 8.0) -> bytes:
    s = socket.create_connection(("127.0.0.1", 端口), timeout=5)
    s.settimeout(超时)
    try:
        s.sendall(原始)
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        块们 = []
        while True:
            try:
                块 = s.recv(65536)
            except socket.timeout:
                break
            if not 块:
                break
            块们.append(块)
        return b"".join(块们)
    finally:
        s.close()


def test_畸形请求行400且服务继续响应_两宿主(tmp_path: Path):
    pf = tmp_path / f"port_{os.getpid()}_bad.txt"
    处理体 = '''函数 处理(请求):
    返回 HTTP服务端.构造响应(200, "ready")
'''
    请求们 = [
        ("中文运行", "GET /文档 HTTP/1.1\r\nHost: h\r\n\r\n".encode("utf-8")),
        ("ready1", b"GET /ready HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("控制符", b"GET /a\x01 HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("ready2", b"GET /ready HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("四段", b"GET /a b HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("坏方法", b"G@T /a HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("坏目标", b"GET abc HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("坏版本", b"GET / HTTP/1\r\nHost: h\r\n\r\n"),
        ("ready3", b"GET /ready HTTP/1.1\r\nHost: h\r\n\r\n"),
    ]
    # 9 条普通请求 + 1 条半闭不完整头 = 10 个请求（400 也算请求）
    源 = _循环骨架(处理体, 10, pf)
    结果 = {}
    for 引擎 in ("py", "rs"):
        if pf.exists():
            pf.unlink()
        p, 端口 = _起服务(引擎, tmp_path, 源, pf)
        try:
            响们 = [_发(端口, 原) for _, 原 in 请求们]
            # 半闭：请求头没收完就断 → 400「请求头不完整」，且不影响下一个
            pf2 = tmp_path / f"port_{os.getpid()}_bad2.txt"
            # 再起一个只用一次的服务测半闭（避免请求数档位对不上）
            p.kill(); p.wait(timeout=10)
            if pf2.exists():
                pf2.unlink()
            源2 = _循环骨架(处理体, 1, pf2)
            p2, 端口2 = _起服务(引擎, tmp_path, 源2, pf2, 超时=20)
            try:
                半 = _发并半闭(端口2, b"GET /a HTTP/1.1\r\nHost: h\r\n")
                出2, 错2 = p2.communicate(timeout=30)
                assert p2.returncode == 0, f"[{引擎}] 半闭服务退出 {p2.returncode}：{错2[:400]}"
                结果[引擎] = (响们, 半)
            finally:
                if p2.poll() is None:
                    p2.kill(); p2.wait(timeout=10)
        finally:
            if p.poll() is None:
                p.kill(); p.wait(timeout=10)
    assert 结果["py"] == 结果["rs"], "两宿主畸形请求行响应不一致"
    响们, 半 = 结果["py"]
    for i, (名, _) in enumerate(请求们):
        码行 = 响们[i].split(b"\r\n", 1)[0]
        if 名.startswith("ready"):
            assert 码行 == b"HTTP/1.1 200 OK", (名, 响们[i][:160])
            assert _分头(响们[i])[1] == b"ready", (名, 响们[i][:200])
        else:
            assert 码行 == b"HTTP/1.1 400 Bad Request", (名, 响们[i][:160])
    for 名, 关键 in (("中文运行", "请求行里有非 ASCII 字节"), ("控制符", "请求行里有控制字符"),
                    ("四段", "第一行该是「方法 路径 版本」"), ("坏方法", "请求方法「G@T」不合法"),
                    ("坏目标", "请求目标「abc」不合法"), ("坏版本", "HTTP 版本「HTTP/1」不合法")):
        i = [x[0] for x in 请求们].index(名)
        体 = _分头(响们[i])[1].decode("utf-8", "replace")
        assert 关键 in 体, (名, 体)
    # 半闭：400 + 明确说请求头不完整
    assert 半.split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request", 半[:160]
    半体 = _分头(半)[1].decode("utf-8", "replace")
    assert "请求头不完整" in 半体, 半体


# ---------------------------------------------------------------------------
# 四、文件应答 + Range / ETag / 304 / 416 / 404（两宿主逐字节同）
# ---------------------------------------------------------------------------

def _文件序列(引擎: str, tmp_path: Path, 数据: bytes):
    fpath = str(tmp_path / "f.bin").replace("\\", "/")
    pf = tmp_path / f"port_{os.getpid()}_file.txt"
    处理体 = f'''令 文件路径 = "{fpath}"
函数 处理(请求):
    令 p = 请求["路径"]
    如果 p == "/f":
        返回 HTTP服务端.文件响应(文件路径, "application/octet-stream", {{"Cache-Control": "no-cache"}})
    如果 p == "/fe":
        返回 HTTP服务端.文件响应(文件路径, "application/octet-stream", {{"ETag": "\\"自定义\\""}})
    如果 p == "/missing":
        返回 HTTP服务端.文件响应(文件路径 + ".没有", "text/plain")
    返回 HTTP服务端.构造响应(404, "no")
'''
    n = len(数据)
    # 先把不用 etag 的都排出来；etag 相关的两条运行时补
    固定请求 = [
        ("全量", b"GET /f HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("头", b"HEAD /f HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("段1", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=0-99\r\n\r\n"),
        ("段中", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=100-999\r\n\r\n"),
        ("段2", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=1000-1999\r\n\r\n"),
        ("后缀", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=2000-\r\n\r\n"),
        ("末N", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=-256\r\n\r\n"),
        ("后缀超长", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=-99999999\r\n\r\n"),
        ("截尾", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=99990-9999999\r\n\r\n"),
        ("越界", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=100000-\r\n\r\n"),
        ("零后缀", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=-0\r\n\r\n"),
        ("多段", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=0-1,3-4\r\n\r\n"),
        ("乱写", b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=abc\r\n\r\n"),
        ("头段", b"HEAD /f HTTP/1.1\r\nHost: h\r\nRange: bytes=0-9\r\n\r\n"),
        ("用户etag", b"GET /fe HTTP/1.1\r\nHost: h\r\n\r\n"),
        ("用户304", 'GET /fe HTTP/1.1\r\nHost: h\r\nIf-None-Match: "自定义"\r\n\r\n'.encode("utf-8")),
        ("用户星304", b'GET /fe HTTP/1.1\r\nHost: h\r\nIf-None-Match: *\r\n\r\n'),
        ("缺文件", b"GET /missing HTTP/1.1\r\nHost: h\r\n\r\n"),
    ]
    总请求 = len(固定请求) + 3   # + 全量后拿 etag 的两条 304/不匹配 + 签名自洽校验
    源 = _循环骨架(处理体, 总请求, pf)
    if pf.exists():
        pf.unlink()
    p, 端口 = _起服务(引擎, tmp_path, 源, pf)
    try:
        响 = {}
        for 名, 原 in 固定请求:
            响[名] = _发(端口, 原)
        etag = _头字典(_分头(响["全量"])[0])["etag"]
        etag_raw = etag.encode("utf-8")
        响["etag304"] = _发(端口, b"GET /f HTTP/1.1\r\nHost: h\r\nIf-None-Match: " + etag_raw + b"\r\n\r\n")
        响["etag不中"] = _发(端口, 'GET /f HTTP/1.1\r\nHost: h\r\nIf-None-Match: "别的"\r\n\r\n'.encode("utf-8"))
        响["etag星"] = _发(端口, b"GET /f HTTP/1.1\r\nHost: h\r\nIf-None-Match: *\r\n\r\n")
        出, 错 = p.communicate(timeout=30)
        assert p.returncode == 0, f"[{引擎}] 退出 {p.returncode}：{错[:600]}"
        assert f"完成 {总请求}" in (出 or ""), (引擎, 出)
        return 响
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


def test_文件响应Range两宿主逐字节一致(tmp_path: Path):
    数据 = bytes((i * 37 + 11) % 256 for i in range(100_000))
    # 文件只写一次：两宿主分别跑时 mtime 不变 ⇒ ETag 逐字节相同
    (tmp_path / "f.bin").write_bytes(数据)
    出 = {}
    for 引擎 in ("py", "rs"):
        出[引擎] = _文件序列(引擎, tmp_path, 数据)
    assert 出["py"] == 出["rs"], "两宿主文件应答响应不一致"
    响 = 出["py"]
    n = len(数据)
    # 全量
    h, b = _分头(响["全量"])
    d = _头字典(h)
    assert h.splitlines()[0] == "HTTP/1.1 200 OK", h
    assert b == 数据
    assert d["content-type"] == "application/octet-stream", d
    assert d["content-length"] == str(n) and d["accept-ranges"] == "bytes", d
    assert d["etag"] == f'"{n}-' + d["etag"].split("-", 1)[1], d       # 形式 "大小-修改秒"
    assert d["cache-control"] == "no-cache", d
    # HEAD：同一套头、无正文
    hh, hb = _分头(响["头"])
    assert _头字典(hh) == d, (hh, d)
    assert hb == b"", hb
    # 分段拼接 == 整文件（curl -r 多段下回来拼起来）
    拼 = b""
    拼 += _分头(响["段1"])[1]; assert 拼 == 数据[0:100]
    拼 += _分头(响["段中"])[1]; assert 拼 == 数据[0:1000]
    拼 += _分头(响["段2"])[1]; assert 拼 == 数据[0:2000]
    拼 += _分头(响["后缀"])[1]
    assert 拼 == 数据, "分几段下回来拼起来与整文件不一致"
    # 206 的头
    h1, b1 = _分头(响["段1"])
    dd = _头字典(h1)
    assert h1.splitlines()[0] == "HTTP/1.1 206 Partial Content", h1
    assert dd["content-range"] == f"bytes 0-99/{n}", dd
    assert dd["content-length"] == "100" and dd["accept-ranges"] == "bytes", dd
    assert b1 == 数据[0:100]
    # 后缀
    h2, b2 = _分头(响["末N"])
    assert h2.splitlines()[0] == "HTTP/1.1 206 Partial Content", h2
    assert _头字典(h2)["content-range"] == f"bytes {n - 256}-{n - 1}/{n}", h2
    assert b2 == 数据[-256:]
    # 后缀超长：整个文件（206 还是 200 都合规范？本实现回 206 0-(n-1)）
    h3, b3 = _分头(响["后缀超长"])
    assert h3.splitlines()[0] == "HTTP/1.1 206 Partial Content", h3
    assert _头字典(h3)["content-range"] == f"bytes 0-{n - 1}/{n}", h3
    assert b3 == 数据
    # 截尾
    h4, b4 = _分头(响["截尾"])
    assert h4.splitlines()[0] == "HTTP/1.1 206 Partial Content", h4
    assert _头字典(h4)["content-range"] == f"bytes 99990-{n - 1}/{n}", h4
    assert b4 == 数据[99990:]
    # 416
    for 名 in ("越界", "零后缀"):
        h5, b5 = _分头(响[名])
        assert h5.splitlines()[0] == "HTTP/1.1 416 Range Not Satisfiable", (名, h5)
        d5 = _头字典(h5)
        assert d5["content-range"] == f"bytes */{n}", (名, d5)
        assert b5.decode("utf-8") == f"请求范围不可满足（文件大小 {n} 字节）", (名, b5)
    # 多段 / 乱写：忽略 Range，整文件 200
    for 名 in ("多段", "乱写"):
        h6, b6 = _分头(响[名])
        assert h6.splitlines()[0] == "HTTP/1.1 200 OK", (名, h6)
        assert b6 == 数据, 名
        assert "content-range" not in _头字典(h6), (名, h6)
    # HEAD + Range：206 头、长度是段长、无正文
    h7, b7 = _分头(响["头段"])
    assert h7.splitlines()[0] == "HTTP/1.1 206 Partial Content", h7
    assert _头字典(h7)["content-length"] == "10", h7
    assert b7 == b"", b7
    # If-None-Match → 304
    for 名 in ("etag304", "etag星"):
        h8, b8 = _分头(响[名])
        assert h8.splitlines()[0] == "HTTP/1.1 304 Not Modified", (名, h8)
        assert b8 == b"", (名, b8)
        assert _头字典(h8)["etag"] == d["etag"], (名, h8)
    # 不匹配 → 200 全量
    h9, b9 = _分头(响["etag不中"])
    assert h9.splitlines()[0] == "HTTP/1.1 200 OK" and b9 == 数据, h9
    # 用户 ETag 优先；用用户的 etag 命中 304（自动 etag 不同）
    hu, bu = _分头(响["用户etag"])
    du = _头字典(hu)
    assert du["etag"] == '"自定义"', du
    assert '"自定义"' != d["etag"], "自动 ETag 恰好与自定义相同？"
    h10, b10 = _分头(响["用户304"])
    assert h10.splitlines()[0] == "HTTP/1.1 304 Not Modified", h10
    assert b10 == b"" and _头字典(h10)["etag"] == '"自定义"', h10
    h11, b11 = _分头(响["用户星304"])
    assert h11.splitlines()[0] == "HTTP/1.1 304 Not Modified", h11
    # 缺文件 404
    h12, b12 = _分头(响["缺文件"])
    assert h12.splitlines()[0] == "HTTP/1.1 404 Not Found", h12
    assert b12.decode("utf-8") == ("文件不存在：" + str(tmp_path / "f.bin").replace("\\", "/") + ".没有"), b12


# ---------------------------------------------------------------------------
# 五、流式 chunked（两宿主一致；流响应 / 裸 {"流"} / 生成函数抛错 / 非法流）
# ---------------------------------------------------------------------------

def test_流式chunked两宿主一致(tmp_path: Path):
    pf = tmp_path / f"port_{os.getpid()}_sse.txt"
    处理体 = '''令 序 = 0
函数 下一块():
    全局 序
    序 += 1
    如果 序 > 3：
        返回 空
    返回 "data: 第" + 文本(序) + "条\\n\\n"
函数 炸下一块():
    全局 序
    序 += 1
    如果 序 == 1：
        返回 "先来一块"
    抛出 "生成器炸了"
函数 处理(请求):
    全局 序
    令 p = 请求["路径"]
    如果 p == "/sse":
        序 = 0
        返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")
    如果 p == "/raw":
        序 = 0
        返回 {"状态": 201, "内容类型": "text/plain; charset=utf-8", "流": 下一块,
              "头": [["X-A", "1"]]}
    如果 p == "/boom":
        序 = 0
        返回 HTTP服务端.流响应(炸下一块, 200, "text/plain")
    如果 p == "/bad":
        返回 {"流": 1}
    如果 p == "/noh":
        返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")
    返回 HTTP服务端.构造响应(404, "no")
'''
    # 请求：GET /sse, GET /raw, GET /boom, GET /bad, HEAD /noh = 5（/noh 前序=0 不会调）
    源 = _循环骨架(处理体, 5, pf)
    结果 = {}
    for 引擎 in ("py", "rs"):
        if pf.exists():
            pf.unlink()
        p, 端口 = _起服务(引擎, tmp_path, 源, pf)
        try:
            响 = [
                _发(端口, b"GET /sse HTTP/1.1\r\nHost: h\r\n\r\n"),
                _发(端口, b"GET /raw HTTP/1.1\r\nHost: h\r\n\r\n"),
                _发(端口, b"GET /boom HTTP/1.1\r\nHost: h\r\n\r\n"),
                _发(端口, b"GET /bad HTTP/1.1\r\nHost: h\r\n\r\n"),
                _发(端口, b"HEAD /noh HTTP/1.1\r\nHost: h\r\n\r\n"),
            ]
            出, 错 = p.communicate(timeout=30)
            assert p.returncode == 0, f"[{引擎}] 退出 {p.returncode}：{错[:600]}"
            结果[引擎] = 响
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
    assert 结果["py"] == 结果["rs"], "两宿主流式响应不一致"
    响 = 结果["py"]
    # /sse
    h, b = _分头(响[0])
    d = _头字典(h)
    assert h.splitlines()[0] == "HTTP/1.1 200 OK", h
    assert d["transfer-encoding"] == "chunked" and "content-length" not in d, d
    assert d["content-type"] == "text/event-stream" and d["cache-control"] == "no-cache", d
    全, 块们, 用 = _解块(b)
    assert 用 == len(b), (用, len(b))
    assert 全 == "data: 第1条\n\ndata: 第2条\n\ndata: 第3条\n\n".encode("utf-8")
    assert len(块们) == 3 and all(x.startswith(b"data:") for x in 块们)
    # /raw：手写 {"流": …} 也走同一条路（201 + 自定义头）
    h, b = _分头(响[1])
    d = _头字典(h)
    assert h.splitlines()[0] == "HTTP/1.1 201 Created", h
    assert d["transfer-encoding"] == "chunked" and d["x-a"] == "1", d
    全, 块们, _ = _解块(b)
    assert 全.count(b"data:") == 3
    # /boom：生成函数抛错 → 已发的不收回，收尾（结束块）
    h, b = _分头(响[2])
    assert h.splitlines()[0] == "HTTP/1.1 200 OK", h
    全, 块们, _ = _解块(b)
    assert 块们 == ["先来一块".encode("utf-8")], 块们
    # /bad：流不是函数 → 500（没写头之前还能回 500）
    h, b = _分头(响[3])
    assert h.splitlines()[0] == "HTTP/1.1 500 Internal Server Error", h
    assert "要给一个**函数**" in b.decode("utf-8", "replace"), b
    # HEAD /noh：只有头（chunked 标记），没有块、没有正文
    h, b = _分头(响[4])
    assert "Transfer-Encoding: chunked" in h and b == b"", (h, b)


# ---------------------------------------------------------------------------
# 六、阻塞 `启动` 也走同一套（HEAD / 文件 / 流式 / Range）
# ---------------------------------------------------------------------------

def test_阻塞启动支持HEAD文件流式与Range_两宿主(tmp_path: Path):
    (tmp_path / "f.bin").write_bytes(b"ABCDEFGHIJ" * 10)
    fpath = str(tmp_path / "f.bin").replace("\\", "/")
    pf = tmp_path / f"port_{os.getpid()}_blk.txt"
    源 = f'''导入 HTTP服务端
导入 文件
令 文件路径 = "{fpath}"
令 序 = 0
函数 下一块():
    全局 序
    序 += 1
    如果 序 > 2：
        返回 空
    返回 "块" + 文本(序)
函数 处理(请求):
    全局 序
    令 p = 请求["路径"]
    如果 p == "/h":
        返回 HTTP服务端.构造响应(200, "hello")
    如果 p == "/f":
        返回 HTTP服务端.文件响应(文件路径, "application/octet-stream")
    如果 p == "/s":
        序 = 0
        返回 HTTP服务端.流响应(下一块, 200, "text/event-stream")
    返回 HTTP服务端.构造响应(404, "no")
令 口 = HTTP服务端.空闲端口()
文件.写文本("{str(pf).replace(chr(92), "/")}", 文本(口))
令 结果 = HTTP服务端.启动(口, 处理, 最多请求数=6)
打印("完", 结果["请求数"])
'''
    结果 = {}
    for 引擎 in ("py", "rs"):
        if pf.exists():
            pf.unlink()
        p, 端口 = _起服务(引擎, tmp_path, 源, pf)
        try:
            # 端口刚写进文件时 accept 可能还没就绪：重试连接（空连接不算请求）
            最后 = None
            for _ in range(100):
                try:
                    响们 = [
                        _发(端口, b"HEAD /h HTTP/1.1\r\nHost: h\r\n\r\n"),
                        _发(端口, b"GET /h HTTP/1.1\r\nHost: h\r\n\r\n"),
                        _发(端口, b"GET /f HTTP/1.1\r\nHost: h\r\nRange: bytes=10-19\r\n\r\n"),
                        _发(端口, b"HEAD /s HTTP/1.1\r\nHost: h\r\n\r\n"),
                        _发(端口, b"GET /s HTTP/1.1\r\nHost: h\r\n\r\n"),
                        _发(端口, b"GET /no HTTP/1.1\r\nHost: h\r\n\r\n"),
                    ]
                    最后 = 响们
                    break
                except OSError as e:
                    最后 = e
                    time.sleep(0.05)
            assert isinstance(最后, list), f"[{引擎}] 阻塞服务连不上：{最后}"
            出, 错 = p.communicate(timeout=30)
            assert p.returncode == 0, f"[{引擎}] 退出 {p.returncode}：{错[:600]}"
            assert "完 6" in (出 or ""), (引擎, 出)
            结果[引擎] = 响们
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
    assert 结果["py"] == 结果["rs"], "阻塞启动两宿主响应不一致"
    响 = 结果["py"]
    h, b = _分头(响[0]); assert h.splitlines()[0] == "HTTP/1.1 200 OK" and b == b"" and _头字典(h)["content-length"] == "5", (h, b)
    _, b = _分头(响[1]); assert b == b"hello", b
    h, b = _分头(响[2]); assert h.splitlines()[0] == "HTTP/1.1 206 Partial Content", h
    assert _头字典(h)["content-range"].startswith("bytes 10-19/100"), h
    assert b == b"ABCDEFGHIJ", b        # 数据 = "ABCDEFGHIJ" * 10，[10:20] 恰好又一轮
    h, b = _分头(响[3]); assert "Transfer-Encoding: chunked" in h and b == b"", (h, b)
    h, b = _分头(响[4]); 全, 块们, _ = _解块(b); assert 块们 == ["块1".encode("utf-8"), "块2".encode("utf-8")], 块们
    h, b = _分头(响[5]); assert h.splitlines()[0] == "HTTP/1.1 404 Not Found" and b == b"no", (h, b)


# ---------------------------------------------------------------------------
# 七、半开连接超时（计时节：真等 2 秒超时后才恢复）
# ---------------------------------------------------------------------------

@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_半开连接超时后阻塞服务恢复_两宿主(引擎, tmp_path: Path):
    """磐石 O-25 的另一面：半个请求（没发完头就挂着）不许把单线程服务永久占住。

    阻塞 `启动` 读请求 2 秒超时 ⇒ 回 400 并关连接 ⇒ 下一个请求（`/ready`）正常 200。
    """
    pf = tmp_path / f"port_{os.getpid()}_{引擎}_hold.txt"
    源 = f'''导入 HTTP服务端
导入 文件
函数 处理(请求):
    如果 请求["路径"] == "/ready":
        返回 HTTP服务端.构造响应(200, "ready")
    返回 HTTP服务端.构造响应(200, "slow")
令 口 = HTTP服务端.空闲端口()
文件.写文本("{str(pf).replace(chr(92), "/")}", 文本(口))
令 结果 = HTTP服务端.启动(口, 处理, 最多请求数=3)
打印("完", 结果["请求数"])
'''
    if pf.exists():
        pf.unlink()
    p, 端口 = _起服务(引擎, tmp_path, 源, pf)
    try:
        # 空连接（连上就断）：不算请求、不报错、不拖住
        for _ in range(3):
            try:
                s0 = socket.create_connection(("127.0.0.1", 端口), timeout=2)
            except OSError:
                time.sleep(0.05)
                continue
            s0.close()
        # 半开连接：请求头没收完就挂着
        hold = socket.create_connection(("127.0.0.1", 端口), timeout=5)
        hold.settimeout(6)
        hold.sendall(b"GET /slow HTTP/1.1\r\nHost: h\r\n")
        time.sleep(0.25)
        起 = time.time()
        got = _发(端口, b"GET /ready HTTP/1.1\r\nHost: h\r\n\r\n", 超时=8)
        耗 = time.time() - 起
        assert got.split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", got[:160]
        assert _分头(got)[1] == b"ready", got[:200]
        # 从半开连接发完算起 ~2 秒超时才轮到 /ready：既不能立刻被卡死、也不能永远卡住
        assert 0.8 <= 耗 <= 6.0, f"半开连接恢复耗时 {耗:.2f}s（预期约 2 秒超时后恢复）"
        # 第三请求：确认服务还在（前两个 = 半开超时的 400 + /ready）
        got2 = _发(端口, b"GET /ready HTTP/1.1\r\nHost: h\r\n\r\n")
        assert got2.split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", got2[:160]
        出, 错 = p.communicate(timeout=30)
        assert p.returncode == 0, f"退出 {p.returncode}：{错[:500]}"
        assert "完 3" in (出 or ""), 出
        try:
            hold.close()
        except OSError:
            pass
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


# ---------------------------------------------------------------------------
# 八、大文件流式下载内存峰值有界（基准记录，计时节）
# ---------------------------------------------------------------------------

def _进程内存MB(pid: int):
    """采样进程当前工作集 / RSS（MB）。取不到返回 None。"""
    if os.name == "nt":
        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0010, False, pid)
        if not h:
            return None
        try:
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
            return pmc.WorkingSetSize / 1048576.0 if ok else None
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    if sys.platform.startswith("linux"):
        try:
            for 行 in open(f"/proc/{pid}/status", encoding="utf-8"):
                if 行.startswith("VmRSS:"):
                    return int(行.split()[1]) / 1024.0
        except OSError:
            return None
        return None
    try:
        r = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
        return int(r.stdout.strip()) / 1024.0
    except Exception:                                    # noqa: BLE001
        return None


def _测内存(引擎: str, tmp_path: Path, 文件: Path):
    pf = tmp_path / f"port_{os.getpid()}_{引擎}_mem.txt"
    fpath = str(文件).replace("\\", "/")
    处理体 = f'''令 文件路径 = "{fpath}"
函数 处理(请求):
    返回 HTTP服务端.文件响应(文件路径, "application/octet-stream")
'''
    源 = _循环骨架(处理体, 1, pf)
    if pf.exists():
        pf.unlink()
    p, 端口 = _起服务(引擎, tmp_path, 源, pf)
    try:
        基 = _进程内存MB(p.pid) or 0.0
        峰 = [基]
        停 = [False]

        def 采样():
            间隔 = 0.05 if sys.platform == "darwin" else 0.004
            while not 停[0]:
                m = _进程内存MB(p.pid)
                if m is not None and m > 峰[0]:
                    峰[0] = m
                time.sleep(间隔)

        t = threading.Thread(target=采样, daemon=True)
        t.start()
        s = socket.create_connection(("127.0.0.1", 端口), timeout=10)
        s.settimeout(10)
        try:
            s.sendall(b"GET /big HTTP/1.1\r\nHost: h\r\n\r\n")
            buf = b""
            while b"\r\n\r\n" not in buf:
                b = s.recv(4096)
                assert b, "服务端提前断开"
                buf += b
            hdr, rest = buf.split(b"\r\n\r\n", 1)
            码行 = hdr.splitlines()[0]
            h = hashlib.sha256()
            h.update(rest)
            总 = len(rest)
            while True:
                b = s.recv(262144)
                if not b:
                    break
                h.update(b)
                总 += len(b)
                time.sleep(0.008)       # 限速：给采样线程时间看服务器内存
        finally:
            s.close()
        停[0] = True
        t.join(timeout=5)
        出, 错 = p.communicate(timeout=30)
        assert p.returncode == 0, f"[{引擎}] 退出 {p.returncode}：{错[:500]}"
        assert "完成 1" in (出 or ""), (引擎, 出)
        return 码行, 总, h.hexdigest(), 基, 峰[0]
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_大文件流式下载内存峰值有界_两宿主(引擎, tmp_path: Path):
    """32 MiB 文件按块流式发：服务器工作集增量 < 8 MiB（整文件读入会 ≥32 MiB）。"""
    大小 = 32 * 1024 * 1024
    文件 = tmp_path / "big32.bin"
    块 = b"Z" * (1024 * 1024)
    期望 = hashlib.sha256()
    with open(文件, "wb") as f:
        for _ in range(32):
            f.write(块)
            期望.update(块)
    码行, 总, 摘要, 基, 峰 = _测内存(引擎, tmp_path, 文件)
    assert 码行 == b"HTTP/1.1 200 OK", 码行
    assert 总 == 大小, 总
    assert 摘要 == 期望.hexdigest(), "下载内容与文件不一致"
    增量 = 峰 - 基
    assert 基 > 0, f"没量到基线内存（{引擎}）"
    assert 增量 < 8.0, f"{引擎} 下载 32MiB 文件内存涨了 {增量:.1f} MiB（基线 {基:.1f}/峰 {峰:.1f}）—— 是不是整文件进内存了？"


# ---------------------------------------------------------------------------
# 九、卡面 / 规格 / 源码守卫
# ---------------------------------------------------------------------------

def test_卡面规格与源码守卫():
    卡 = subprocess.run([PY, "-m", "oracle.jishi.cli", "--ai-card"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert 卡.returncode == 0, 卡.stderr[:300]
    文 = 卡.stdout
    for 片段 in (
        "M374（HTTP 协议健壮性与流式）",
        "请求[\"原始方法\"]",
        "内置服务自动处理 `HEAD`",
        "文件响应(文件路径, 内容类型=\"application/octet-stream\", 头=空, 状态=200)",
        "流响应(下一块, 状态=200, 内容类型=\"text/event-stream\", 头=空)",
        "Range: bytes=起-止",
        "Accept-Ranges",
        "Content-Range",
        "不整文件进内存",
    ):
        assert 片段 in 文, f"语言卡缺「{片段}」"
    卡rs = subprocess.run([str(RUST), "--ai-card"], cwd=str(ROOT),
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    if 卡rs.returncode == 0:
        assert "M374（HTTP 协议健壮性与流式）" in 卡rs.stdout, "Rust 卡没同步"
        assert "文件响应(文件路径" in 卡rs.stdout, "Rust 卡没同步"

    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 片段 in (
        "M374（HTTP 协议健壮性与流式）",
        "原始方法",
        "流响应(下一块, 状态=200, 内容类型=\"text/plain; charset=utf-8\", 头=空)",
        "文件响应(文件路径, 内容类型=\"application/octet-stream\", 头=空, 状态=200)",
        "64 KiB", "bytes */", "416",
    ):
        assert 片段 in 规格, f"语言规格缺「{片段}」"

    rs = (ROOT / "rust" / "src" / "stdlib" / "server.rs").read_text(encoding="utf-8")
    for 关键 in (
        "struct 请求上下文", "fn 去正文(", "fn 解析范围(", "fn 尝试文件(",
        "fn 尝试特殊应答(", "fn 发送一个请求(",
        "vec![0u8; 65536]", "std::time::Duration::from_secs(2)",
        "from_secs(2)", "\"原始方法\"", "\"文件响应\"", "\"流响应\"",
        "\"请求行里有控制字符（不是合法的 HTTP 请求行）\"",
        "\"请求头不完整：2 秒内没收到空行结束",
        "Transfer-Encoding: chunked", "Range Not Satisfiable", "Partial Content",
    ):
        assert 关键 in rs, f"Rust server.rs 缺「{关键}」"
    py = (ROOT / "oracle" / "jishi" / "stdlib" / "HTTP服务端.py").read_text(encoding="utf-8")
    for 关键 in (
        "_文件块大小 = 65536", "def _解析范围(", "def _写文件(", "def _写流式(",
        "def _服务一条(", "def 文件响应(", "def 流响应(",
        "\"原始方法\"", "请求行里有控制字符（不是合法的 HTTP 请求行）",
        "请求头不完整：2 秒内没收到空行结束", "http.server", "setblocking",
        "Transfer-Encoding: chunked", "Range Not Satisfiable", "Partial Content",
    ):
        if 关键 == "http.server":
            # M374 起阻塞启动不再借 http.server（只可能在注释里出现）
            assert "import http.server" not in py, "阻塞启动还在用 http.server"
            continue
        assert 关键 in py, f"Python HTTP服务端.py 缺「{关键}」"

    码 = subprocess.run([PY, "-m", "oracle.jishi.cli", "--lang-spec"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert 码.returncode == 0, 码.stderr[:300]
    import json
    d = json.loads(码.stdout)
    模 = {m["module"]: [f["name"] for f in m["functions"]] for m in d["stdlib"]}
    assert sorted(模["HTTP服务端"]) == sorted(
        ["解析请求", "构造响应", "启动", "启动非阻塞", "空闲端口", "文件响应", "流响应"])
