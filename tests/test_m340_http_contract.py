# -*- coding: utf-8 -*-
"""M340 · HTTP 服务端与请求对象（营造 N10 / 磐石 O-21 / O-25 / P-1）。

## 这一站定死的三条契约（D195）

1. **正文 / 正文字节统一**
   - 真实服务端（`启动` / `启动非阻塞`）：`请求["正文字节"]` 恒为**原始字节**；
     `请求["正文"]` 是**能严格按 UTF-8 解码时的文本**，非法 UTF-8 / 二进制给 `""`
     —— `json.解析(请求["正文"])` 在真实 POST 可用（O-21 修好）。
   - 纯函数 `解析请求(请求文本, 正文字节?)` 同一口径：给了第二参则以字节为准
     （`正文` 严格解码、失败给 `""`；字典带 `正文字节`）；不给第二参保持老行为
     （`正文` 取文本空行后的部分、字典里没有 `正文字节` 键）。
2. **请求行只认 ASCII**（O-25）：请求行里的非 ASCII 原始字节在解析阶段就报错 ——
   纯函数抛值错误、服务端回 `400 Bad Request` 并关连接；后续请求照常（不卡死）。
3. **`处理一轮(最多=1, 等待毫秒=0)` 真阻塞**（P-1）：Windows `WSAPoll` / POSIX `poll`
   （不再 1ms sleep 轮询）；有请求立刻醒、空闲 CPU 归零。`等待毫秒` 只收整数。

## 判据为什么这么写

| 组 | 抓的是 |
|---|---|
| 纯函数 | 两宿主同一套正文口径（给字节 / 不给字节 / 非法字节）；中文请求行报错文案一致 |
| 真 socket | 真发 POST JSON 与二进制：`正文` 文本可 `json.解析`、`正文字节` 原样；非 ASCII 请求行回 400 且下一请求正常 |
| 等待 | 墙钟（标 `计时`）+ 源码结构（真 poll 而非 sleep 轮询）+ 参数类型统一 |
| 文档 | 语言卡 / 语言规格写明 `处理一轮(最多=1, 等待毫秒=0)` 与正文口径 |
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import ROOT, rust_exe_path  # noqa: E402

RUST = rust_exe_path()

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")

PY = sys.executable

#: 两宿主命令。Python 宿主在仓库根跑 `-m oracle.jishi.cli`（与既有测试一致）。
_宿主 = {"py": [PY, "-m", "oracle.jishi.cli"], "rs": [str(RUST)]}


def _跑纯(引擎: str, tmp_path: Path, 源码: str, 名: str = "程序.jsh"):
    """跑一段纯函数脚本，返回 `(退出码, 合并输出)`。"""
    脚本 = tmp_path / 名
    脚本.write_text(源码, encoding="utf-8", newline="\n")
    r = subprocess.run(_宿主[引擎] + [名], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    return r.returncode, (r.stdout + r.stderr).replace("\r\n", "\n")


# ---------------------------------------------------------------------------
# 一、纯函数：正文口径 + 请求行校验
# ---------------------------------------------------------------------------

def test_纯函数给字节时正文按严格解码_两宿主一致(tmp_path):
    """给了第二参：正文以**字节**为准（合法 UTF-8 → 文本，否则 ""），`正文字节` 原样。"""
    源 = '''导入 HTTP服务端
导入 编码
令 头 = "POST /x HTTP/1.1\\r\\nContent-Length: 3\\r\\n\\r\\n"
令 r1 = HTTP服务端.解析请求(头 + "abc", 编码.文本字节("abc"))
打印("r1类型=" + 类型(r1["正文"]))
打印("r1正文=" + r1["正文"])
打印("r1字节=" + 类型(r1["正文字节"]) + ":" + 文本(长度(r1["正文字节"])))
令 r2 = HTTP服务端.解析请求(头, 编码.文本字节("你"))
打印("r2正文=" + r2["正文"])
打印("r2字节长=" + 文本(长度(r2["正文字节"])))
# 文本当第二参也收（按 UTF-8 转字节，与 Rust 侧一致）
令 r3 = HTTP服务端.解析请求(头, "你")
打印("r3正文=" + r3["正文"] + ":" + 文本(长度(r3["正文字节"])))
# 非法 UTF-8 字节：正文给空串（不出现 U+FFFD），正文字节原样保留
令 r4 = HTTP服务端.解析请求(头, 编码.十六进制解码("89504e4700ff"))
打印("r4正文=[" + r4["正文"] + "]:" + 类型(r4["正文"]))
打印("r4十六=" + 编码.十六进制编码(r4["正文字节"]))
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:600]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:\n{出['py']}\nrs:\n{出['rs']}"
    文 = 出["py"]
    for 期望 in (
        "r1类型=文本", "r1正文=abc", "r1字节=字节:3",
        "r2正文=你", "r2字节长=3",
        "r3正文=你:3",
        "r4正文=[]:文本",
        "r4十六=89504e4700ff",
    ):
        assert 期望 in 文, f"缺「{期望}」：\n{文}"


def test_纯函数不给字节保持老行为(tmp_path):
    """不给第二参：字典没有 `正文字节` 键、正文取文本空行后部分（M263 契约）。"""
    源 = '''导入 HTTP服务端
令 r = HTTP服务端.解析请求("POST /x HTTP/1.1\\r\\nContent-Length: 6\\r\\n\\r\\n你好")
打印("有键=" + 文本("正文字节" 在 r))
打印("键数=" + 文本(长度(r)))
打印("正文=" + r["正文"])
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:600]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\n{出}"
    # M374：多了 `原始方法` ⇒ 键数 7→8（老键行为不变）
    assert "有键=假" in 出["py"] and "键数=8" in 出["py"] and "正文=你好" in 出["py"], 出["py"]


def test_纯函数请求行非ASCII报错_两宿主一致(tmp_path):
    """请求行只认 ASCII：中文原样进请求行 → 值错误 + 提示百分号编码（两宿主同一句）。"""
    源 = '''导入 HTTP服务端
尝试：
    HTTP服务端.解析请求("GET /文档 HTTP/1.1\\r\\nHost: h\\r\\n\\r\\n")
    打印("没报错")
捕获 异常 为 e：
    打印("文本=" + 文本(e))
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 捕获后不该失败，退出码 {码}：{文[:600]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:\n{出['py']}\nrs:\n{出['rs']}"
    assert "请求行里有非 ASCII 字节" in 出["py"], 出["py"]
    assert "没报错" not in 出["py"], "中文请求行居然没报错"

    # 不捕获时：渲染里带提示（可操作）
    源2 = '''导入 HTTP服务端
打印(HTTP服务端.解析请求("GET /文档 HTTP/1.1\\r\\n\\r\\n"))
'''
    码, 文 = _跑纯("rs", tmp_path, 源2, 名="不捕获.jsh")
    assert 码 != 0, "没报错却退出 0"
    assert "提示：路径里的中文先做百分号编码" in 文, 文[:600]


# ---------------------------------------------------------------------------
# 二、真 socket：POST JSON / 二进制 / 非 ASCII 请求行
# ---------------------------------------------------------------------------

def _服务脚本(端口文件: Path, 次数: int, 处理体: str) -> str:
    """非阻塞服务脚本：先写端口文件，再循环 `处理一轮(1, 5000)`。"""
    端口路径 = str(端口文件).replace("\\", "/")
    return (
        "导入 HTTP服务端\n"
        "导入 文件\n"
        + 处理体
        + "令 服 = HTTP服务端.启动非阻塞(0, 处理)\n"
        + f'文件.写文本("{端口路径}", 文本(服.端口()))\n'
        + f"循环 {次数} 次：\n"
        + "    服.处理一轮(1, 5000)\n"
        + "服.关闭()\n"
    )


def _起服务(引擎: str, tmp_path: Path, 脚本源: str, 端口文件: Path):
    """起服务脚本，等端口文件出现 → 返回 `(进程, 端口)`。"""
    脚本 = tmp_path / f"服务_{引擎}_{os.getpid()}.jsh"
    脚本.write_text(脚本源, encoding="utf-8", newline="\n")
    p = subprocess.Popen(_宿主[引擎] + [脚本.name], cwd=str(tmp_path), stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    期限 = time.time() + 15
    while time.time() < 期限:
        if 端口文件.is_file() and 端口文件.read_text(encoding="utf-8").strip():
            return p, int(端口文件.read_text(encoding="utf-8").strip())
        if p.poll() is not None:
            断 = (p.stdout.read() or "") + (p.stderr.read() or "")
            raise AssertionError(f"[{引擎}] 服务没起来就退了：{断[:600]}")
        time.sleep(0.05)
    p.kill()
    raise AssertionError(f"[{引擎}] 服务 15 秒内没写出端口文件")


def _发(端口: int, 原始: bytes) -> bytes:
    """发一条原始请求，读到连接关闭（服务端 `Connection: close`）。"""
    s = socket.create_connection(("127.0.0.1", 端口), timeout=5)
    s.settimeout(6)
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


_正文处理 = '''导入 json
导入 编码
函数 处理(请求)：
    令 值 = 请求["正文"]
    打印("正文类型=" + 类型(值))
    打印("正文=" + 值)
    打印("字节长度=" + 文本(长度(请求["正文字节"])))
    打印("十六进制=" + 编码.十六进制编码(请求["正文字节"]))
    尝试：
        令 对象 = json.解析(值)
        打印("json=a:" + 文本(对象["a"]))
    捕获 异常 为 e：
        打印("json=爆")
    返回 HTTP服务端.构造响应(200, "好")
'''


def test_真服务_POST_JSON与二进制正文_两宿主一致(tmp_path):
    """O-21 / N10 的核心：真实 socket 上 `json.解析(请求["正文"])` 可用；二进制正文给 "" + 原样字节。"""
    出 = {}
    for 引擎 in ("py", "rs"):
        端口文件 = tmp_path / f"port_{os.getpid()}_{引擎}_body.txt"
        if 端口文件.exists():
            端口文件.unlink()
        源 = _服务脚本(端口文件, 2, _正文处理)
        p, 端口 = _起服务(引擎, tmp_path, 源, 端口文件)
        try:
            js = b'{"a":1}'
            响1 = _发(端口, b"POST /x HTTP/1.1\r\nHost: h\r\nContent-Length: "
                       + str(len(js)).encode() + b"\r\n\r\n" + js)
            assert 响1.split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", 响1[:120]
            二进 = bytes([0x89, 0x50, 0x4E, 0x47, 0x00, 0xFF])
            响2 = _发(端口, b"POST /bin HTTP/1.1\r\nHost: h\r\nContent-Length: 6\r\n\r\n" + 二进)
            assert 响2.split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", 响2[:120]
            输出, 错 = p.communicate(timeout=20)
            assert p.returncode == 0, f"[{引擎}] 服务退出 {p.returncode}：{错[:400]}"
            出[引擎] = (输出 or "").replace("\r\n", "\n")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:\n{出['py']}\nrs:\n{出['rs']}"
    文 = 出["py"]
    # JSON 那条：正文是文本、可直接 json.解析
    assert "正文类型=文本\n正文={\"a\":1}\n字节长度=7\n十六进制=7b2261223a317d\njson=a:1" in 文, 文
    # 二进制那条：正文空串（不是 U+FFFD）、字节原样 6 字节、json 解析失败但 500 之外照常 200
    assert "正文类型=文本\n正文=\n字节长度=6\n十六进制=89504e4700ff\njson=爆" in 文, 文


def test_真服务_非ASCII请求行回400且不卡死_两宿主(tmp_path):
    """O-25：非 ASCII 原始请求行（中文 UTF-8 / 0xFF 非法字节）→ 400 + 关连接；下一请求照常 200。"""
    处理体 = '''函数 处理(请求)：
    打印("收到=" + 请求["方法"] + " " + 请求["路径"])
    返回 HTTP服务端.构造响应(200, "ok")
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        端口文件 = tmp_path / f"port_{os.getpid()}_{引擎}_bad.txt"
        if 端口文件.exists():
            端口文件.unlink()
        源 = _服务脚本(端口文件, 4, 处理体)
        p, 端口 = _起服务(引擎, tmp_path, 源, 端口文件)
        try:
            码文 = []
            响1 = _发(端口, "GET /文档 HTTP/1.1\r\nHost: h\r\n\r\n".encode("utf-8"))
            码文.append(响1)
            响2 = _发(端口, b"GET /ok1 HTTP/1.1\r\nHost: h\r\n\r\n")
            码文.append(响2)
            响3 = _发(端口, b"GET /\xff\xfe HTTP/1.1\r\nHost: h\r\n\r\n")
            码文.append(响3)
            响4 = _发(端口, b"GET /ok2 HTTP/1.1\r\nHost: h\r\n\r\n")
            码文.append(响4)
            输出, 错 = p.communicate(timeout=20)
            assert p.returncode == 0, f"[{引擎}] 服务退出 {p.returncode}：{错[:400]}"
            出[引擎] = (输出 or "").replace("\r\n", "\n")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
        # ① 中文原始请求行 → 400，正文说清原因
        assert 码文[0].split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request", 码文[0][:120]
        assert "请求行里有非 ASCII 字节".encode("utf-8") in 码文[0], 码文[0][:300]
        # ② 后续正常请求没被拖住
        assert 码文[1].split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", 码文[1][:120]
        # ③ 原始非法字节同样 400
        assert 码文[2].split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request", 码文[2][:120]
        assert 码文[3].split(b"\r\n", 1)[0] == b"HTTP/1.1 200 OK", 码文[3][:120]
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:\n{出['py']}\nrs:\n{出['rs']}"
    assert "收到=GET /ok1" in 出["py"] and "收到=GET /ok2" in 出["py"], 出["py"]
    assert "收到=GET /文档" not in 出["py"] and "/\ufffd" not in 出["py"], 出["py"]


# ---------------------------------------------------------------------------
# 三、处理一轮：真阻塞（poll）+ 等待参数口径
# ---------------------------------------------------------------------------

def test_等待参数只收整数_两宿主一致(tmp_path):
    """`等待毫秒` 只收整数（与 `最多` 同口径）；负数/小数同一句人话。"""
    源 = '''导入 HTTP服务端
导入 文本 为 文本库
函数 处理(请求)：
    返回 HTTP服务端.构造响应(200, "ok")
令 服 = HTTP服务端.启动非阻塞(0, 处理)
尝试：
    服.处理一轮(1, 1.5)
    打印("小数没报错")
捕获 异常 为 e：
    打印("小数=" + 文本库.按行拆分(文本(e))[0])
尝试：
    服.处理一轮(1, -1)
    打印("负数没报错")
捕获 异常 为 e：
    打印("负数=" + 文本库.按行拆分(文本(e))[0])
服.关闭()
'''
    出 = {}
    for 引擎 in ("py", "rs"):
        码, 文 = _跑纯(引擎, tmp_path, 源)
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:600]}"
        出[引擎] = 文
    assert 出["py"] == 出["rs"], f"两宿主不一致：\npy:\n{出['py']}\nrs:\n{出['rs']}"
    assert "小数=错误 E2002" in 出["py"] and "要给整数" in 出["py"], 出["py"]
    assert "负数=错误 E2005" in 出["py"] and "不能是负数" in 出["py"], 出["py"]
    assert "没报错" not in 出["py"], 出["py"]


@pytest.mark.计时
@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_处理一轮真阻塞等待墙钟(引擎, tmp_path):
    """真阻塞（poll/select）的墙钟：等 40ms 真等、等 250ms 更长（不是固定睡、也不是不等）。"""
    骨架 = '''导入 HTTP服务端
导入 时间
导入 文本 为 文本库
函数 处理(请求)：
    返回 HTTP服务端.构造响应(200, "ok")
令 服 = HTTP服务端.启动非阻塞(0, 处理)
令 起 = 时间.高精度时间()
令 个数 = 服.处理一轮(1, __等待__)
令 耗 = 时间.高精度时间() - 起
打印("耗=" + 文本库.小数位(耗, 3) + " 次=" + 文本(个数))
服.关闭()
'''
    结果 = {}
    for 等待 in (40, 250):
        码, 文 = _跑纯(引擎, tmp_path, 骨架.replace("__等待__", str(等待)), 名=f"等{等待}.jsh")
        assert 码 == 0, f"[{引擎}] 退出码 {码}：{文[:600]}"
        assert "次=0" in 文, f"[{引擎}] 没请求却处理了：{文[:300]}"
        for 片 in 文.split():
            if 片.startswith("耗="):
                结果[等待] = float(片.split("=", 1)[1])
    assert 40 in 结果 and 250 in 结果, f"[{引擎}] 没拿到耗时：{结果}"
    assert 0.03 <= 结果[40] < 0.35, f"[{引擎}] 等 40ms 实际 {结果[40]}s"
    assert 结果[250] > 结果[40] * 2, f"[{引擎}] 250ms（{结果[250]}s）没明显比 40ms（{结果[40]}s）长"


def test_真阻塞用_poll_而不是轮询():
    """结构守卫：Rust/Python 都是真阻塞等待（不是 1ms sleep 轮询）；Python 用 select。"""
    rs = (ROOT / "rust" / "src" / "stdlib" / "server.rs").read_text(encoding="utf-8")
    assert "fn 等可读(监听: &std::net::TcpListener, 毫秒: u64) -> bool" in rs
    assert "WSAPoll" in rs and "POLLRDNORM" in rs, "Windows 侧没有真阻塞 WSAPoll"
    assert "fn poll(fds: *mut Pollfd" in rs and "POLLIN" in rs, "Unix 侧没有真阻塞 poll"
    assert "等可读(&st.监听, 等毫秒)" in rs, "处理一轮没调真阻塞等待"
    # 旧实现是 sleep(1ms) 逐次减预算的轮询 —— 必须已经不在
    assert "sleep(std::time::Duration::from_millis(1))" not in rs, "还在用 1ms sleep 轮询"

    py = (ROOT / "oracle" / "jishi" / "stdlib" / "HTTP服务端.py").read_text(encoding="utf-8")
    assert "_py_select.select([self._监听], [], [], 等到)" in py, "Python 侧不是 select 真阻塞"


# ---------------------------------------------------------------------------
# 四、卡与规格同步
# ---------------------------------------------------------------------------

def test_语言卡与规格写明契约(tmp_path):
    """语言卡（Python/Rust 两宿主）与 `docs/语言规格.md` 都写清句柄参数顺序与正文口径。"""
    r = subprocess.run([PY, "-m", "oracle.jishi.cli", "--ai-card"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr[:300]
    卡 = r.stdout
    for 片段 in (
        "处理一轮(最多=1, 等待毫秒=0)",
        "第一个参数是「最多」，第二个才是「等待毫秒」",
        "请求[\"正文字节\"]",
        "请求行（第一行）**只认 ASCII**",
        "直接回 `400` 并关连接",
    ):
        assert 片段 in 卡, f"语言卡缺「{片段}」"

    r2 = subprocess.run([str(RUST), "--ai-card"], cwd=str(ROOT),
                        capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r2.returncode == 0:
        assert "处理一轮(最多=1, 等待毫秒=0)" in r2.stdout, "Rust 卡没同步"
        assert "请求行（第一行）**只认 ASCII**" in r2.stdout, "Rust 卡没同步"

    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 片段 in ("处理一轮(最多=1, 等待毫秒=0)", "请求行只认 ASCII", "可严格 UTF-8 解码时的文本"):
        assert 片段 in 规格, f"语言规格缺「{片段}」"
