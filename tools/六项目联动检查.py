# -*- coding: utf-8 -*-
"""六项目联动回归里「一条命令说不完」的复合检查（M378）。

`docs/下游清单.toml` 里的每一步都要是一条命令 + 期望输出；新官网的「迁移 / HEAD /
Range / 登录」、营造框架的「全部冒烟」是若干子进程与 HTTP 请求的组合，所以放这里
由清单一步步调它（cwd = 对应项目目录；引擎由 `JISHI_BIN` 指过来，没有就退回本仓
`rust/target/release/jishi-rs(.exe)`）。

子命令：

    python tools/六项目联动检查.py 新官网迁移
    python tools/六项目联动检查.py 新官网HEADRange
    python tools/六项目联动检查.py 营造框架冒烟

退出码 0 = 全过；1 = 有失败（输出说清哪一步）。
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _引擎() -> str:
    env = os.environ.get("JISHI_BIN", "").strip()
    if env and Path(env).is_file():
        return env
    cand = ROOT / "rust" / "target" / "release" / (
        "jishi-rs.exe" if os.name == "nt" else "jishi-rs")
    if cand.is_file():
        return str(cand)
    raise SystemExit("找不到基石引擎：设 JISHI_BIN 或先 cargo build --release")


def _环境(额外: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        e.pop(k, None)
    e.setdefault("JISHI_NO_GUI", "1")
    e.setdefault("PYTHONUTF8", "1")
    e.setdefault("PYTHONIOENCODING", "utf-8")
    e["NO_PROXY"] = "127.0.0.1,localhost"
    if 额外:
        e.update(额外)
    return e


def _跑(args, cwd: Path, env: dict | None = None, timeout: float = 300):
    return subprocess.run([str(x) for x in args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=_环境(env))


# ---------------------------------------------------------------------------
# 新官网：旧包索引迁移
# ---------------------------------------------------------------------------

def 新官网迁移() -> int:
    cwd = Path.cwd()
    索引 = cwd.parent / "packages" / "索引.json"
    下载 = cwd.parent / "packages" / "下载"
    if not 索引.is_file():
        print(f"❌ 找不到旧包索引：{索引}（需要 基石官网/packages/ 在原位）")
        return 1
    with tempfile.TemporaryDirectory(prefix="jl_mig_") as d:
        r = _跑([_引擎(), "工具/迁移包站.jsh", str(索引), str(下载), "static-import"],
                cwd, {"PKG_DATA_DIR": d}, timeout=180)
        文 = (r.stdout + r.stderr).replace("\r\n", "\n")
        print(文.strip()[-800:])
        if r.returncode != 0:
            print(f"❌ 迁移脚本退出码 {r.returncode}")
            return 1
        if "迁移完成" not in 文 or "失败 0" not in 文:
            print("❌ 迁移输出里没有「迁移完成…失败 0」")
            return 1
        if "导入 3" not in 文:
            print("❌ 迁移条数不是 3（旧索引应有三只包）")
            return 1
        dbf = Path(d) / "registry.db"
        if not dbf.is_file():
            print("❌ 迁移后没生成 registry.db")
            return 1
    print("新官网迁移检查：导入 3 / 失败 0 ✅")
    return 0


# ---------------------------------------------------------------------------
# 新官网：HEAD / Range / 登录
# ---------------------------------------------------------------------------

def _空闲端口() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def 新官网HEADRange() -> int:
    cwd = Path.cwd()
    if not (cwd / "应用" / "manage.jsh").is_file():
        print(f"❌ 当前目录不像新官网：{cwd}")
        return 1
    if not (cwd.parent / "packages" / "下载" / "基础库-1.0.0.zip").is_file():
        print(f"❌ 缺少旧包 zip：{cwd.parent / 'packages' / '下载'}")
        return 1
    data = tempfile.mkdtemp(prefix="jl_head_")
    port = _空闲端口()
    env = _环境({"PKG_DATA_DIR": data, "PKG_PORT": str(port),
                "PKG_ADMIN_SECRET": "t",
                "PKG_BASE_URL": f"http://127.0.0.1:{port}"})
    logf = open(Path(data) / "srv.log", "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([_引擎(), "应用/manage.jsh"], cwd=str(cwd), env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    Q = urllib.parse.quote
    try:
        就绪 = False
        for _ in range(120):
            if proc.poll() is not None:
                break
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                c.request("GET", Q("/索引.json"))
                r = c.getresponse()
                r.read()
                c.close()
                就绪 = True
                break
            except Exception:
                time.sleep(0.1)
        if not 就绪:
            try:
                tail = (Path(data) / "srv.log").read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError:
                tail = ""
            print(f"❌ 新官网服务没起来（端口 {port}）：\n{tail}")
            return 1

        def 请求(method: str, path: str, headers: dict | None = None, body: bytes | None = None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            c.request(method, Q(path), body=body, headers=headers or {})
            r = c.getresponse()
            b = r.read()
            hs = {k.lower(): v for k, v in r.getheaders()}
            c.close()
            return r.status, hs, b

        失败: list[str] = []

        def 查(条件: bool, 说明: str):
            if not 条件:
                失败.append(说明)

        # 1) 首页：HEAD 长度 = GET 长度、无正文、类型头在
        st_g, h_g, b_g = 请求("GET", "/")
        查(st_g == 200 and len(b_g) > 1000, f"GET / 应 200（实际 {st_g} / {len(b_g)} 字节）")
        st_h, h_h, b_h = 请求("HEAD", "/")
        查(st_h == 200 and b_h == b"", "HEAD / 应 200 且无正文")
        查(h_h.get("content-length") == str(len(b_g)) == h_g.get("content-length"),
           f"HEAD / Content-Length 应等于 GET 的 {len(b_g)}，实际 {h_h.get('content-length')}")

        # 2) 包下载：GET / HEAD / Range / HEAD+Range
        pkg = "/download/packages/基础库-1.0.0.zip"
        st, h, b = 请求("GET", pkg)
        查(st == 200 and len(b) == 444, f"GET 包应 200/444，实际 {st}/{len(b)}")
        查(h.get("accept-ranges") == "bytes", "GET 包应带 Accept-Ranges: bytes")
        查(bool(h.get("etag")), "GET 包应带 ETag")
        st, h2, b2 = 请求("HEAD", pkg)
        查(st == 200 and b2 == b"", "HEAD 包应 200 且无正文")
        查(h2.get("content-length") == str(len(b)) == h.get("content-length"),
           f"HEAD 包 Content-Length 应为 {len(b)}，实际 {h2.get('content-length')}")
        查(h2.get("etag") == h.get("etag") and h2.get("accept-ranges") == "bytes",
           "HEAD 包应保留 ETag / Accept-Ranges")
        st, h3, b3 = 请求("GET", pkg, {"Range": "bytes=0-9"})
        查(st == 206 and b3 == b[:10], f"Range 0-9 应 206 且等于前 10 字节（实际 {st}/{len(b3)}）")
        查(h3.get("content-range") == f"bytes 0-9/{len(b)}",
           f"Range Content-Range 不对：{h3.get('content-range')}")
        查(h3.get("content-length") == "10", f"Range Content-Length 应为 10，实际 {h3.get('content-length')}")
        st, h4, b4 = 请求("HEAD", pkg, {"Range": "bytes=0-9"})
        查(st == 206 and b4 == b"" and h4.get("content-length") == "10"
           and h4.get("content-range") == f"bytes 0-9/{len(b)}",
           "HEAD+Range 应 206 / 无正文 / 段长")

        # 3) 发行清单（data/发行清单.json）：HEAD 真长度
        st, hr_g, br_g = 请求("GET", "/download/jishi-release.json")
        st2, hr_h, br_h = 请求("HEAD", "/download/jishi-release.json")
        查(st == 200 and st2 == 200 and br_h == b"", "发行清单 GET/HEAD 应 200 且 HEAD 无正文")
        查(hr_h.get("content-length") == str(len(br_g)) == hr_g.get("content-length"),
           f"发行清单 HEAD Content-Length 应为 {len(br_g)}，实际 {hr_h.get('content-length')}")

        # 4) 登录（注册 → 登录 → 会话 Cookie whoami）
        js = {"Content-Type": "application/json"}
        st, _, body = 请求("POST", "/api/v1/register",
                          {**js, "Content-Type": "application/json"},
                          json.dumps({"登录": "联动回归", "密码": "passw0rd123"}).encode())
        查(st == 201, f"注册应 201，实际 {st} {body[:120]!r}")
        st, hd, body = 请求("POST", "/api/v1/login",
                           {**js, "Content-Type": "application/json"},
                           json.dumps({"登录": "联动回归", "密码": "passw0rd123"}).encode())
        cookie = (hd.get("set-cookie") or "").split(";")[0]
        查(st == 200 and cookie.startswith("jishi_session="), f"登录应 200 且种 Cookie（实际 {st}）")
        st, _, body = 请求("GET", "/api/v1/whoami", {"Cookie": cookie})
        try:
            who = json.loads(body.decode("utf-8"))
        except Exception:
            who = {}
        查(st == 200 and who.get("登录") == "联动回归", f"会话 whoami 应认出登录名：{who}")

        if 失败:
            print("❌ 新官网 HEAD/Range/登录 失败：")
            for x in 失败:
                print("   ·", x)
            return 1
        print(f"新官网 HEAD/Range/登录 通过：HEAD 真长度（首页 {len(b_g)} / 包 {len(b)} / 清单 {len(br_g)}）· "
              f"Range 206 · 登录 Cookie ✅")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        logf.close()
        shutil.rmtree(data, ignore_errors=True)


# ---------------------------------------------------------------------------
# 营造框架：全部冒烟
# ---------------------------------------------------------------------------

def 营造框架冒烟() -> int:
    cwd = Path.cwd()
    files = sorted((cwd / "tests").glob("冒烟_*.jsh"))
    if not files:
        print(f"❌ 找不到冒烟脚本：{cwd / 'tests'}")
        return 1
    exe = _引擎()
    失败: list[tuple[str, str]] = []
    for f in files:
        try:
            r = _跑([exe, str(f.relative_to(cwd))], cwd, timeout=180)
        except subprocess.TimeoutExpired:
            失败.append((f.name, "超时（180 秒）"))
            continue
        if r.returncode != 0:
            尾 = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-3:]
            失败.append((f.name, " | ".join(尾)))
    总 = len(files)
    if 失败:
        print(f"❌ 营造框架冒烟：{总 - len(失败)}/{总} 通过，失败 {len(失败)}：")
        for 名, 因 in 失败:
            print(f"   · {名}：{因[:240]}")
        return 1
    print(f"营造框架冒烟：{总}/{总} 通过 ✅")
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print("用法：python tools/六项目联动检查.py <新官网迁移|新官网HEADRange|营造框架冒烟>")
        return 2
    table = {
        "新官网迁移": 新官网迁移,
        "新官网HEADRange": 新官网HEADRange,
        "营造框架冒烟": 营造框架冒烟,
    }
    fn = table.get(argv[0])
    if fn is None:
        print(f"不认识的子命令：{argv[0]}")
        return 2
    return fn()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
