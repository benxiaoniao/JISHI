# -*- coding: utf-8 -*-
"""M376 · 标准库补缺 / wasm 元数据 / 文档示例自检（E 段第六站，无语法变更）。

判据照 `docs/路径图-0.4.2.md` §30.6 与 D233：

1. **标准库 / API 小补**：
   - `字典.项目()`：键值对列表 `[[键, 值], …]`（顺序与 `键()` 一致、每项是新列表）；
   - `文本.切片(s, 起, 止)`：按字符切（中文算一个位置），与 `s[起:止]` 同口径；
   - `打包` 的 `排除` 选项 **Rust 与 Python 两宿主一致**（按路径段、不误伤 `bin/`）；
   - `网络.获取` 抓二进制**两宿主都明确报 E2002** 并指路 `网络.下载`；
   - 多变量遍历复用上一循环变量名：Python 树遍历的块作用域预检不再把
     `TargetList` 目标名当「读」（三处一致：树遍历 / Rust VM / 静态检查）。
2. **wasm 元数据（新官网 G10）**：`wasm/jishi-wasm.json` 单一来源生成；
   `jishi --wasm-info` 两宿主逐字节同、与清单/源码一致；JS 胶水带清单加载校验
   （缺字段 / ABI 不符 / 导出接口不符 / 清单 404 都是明确中文报错）；
   `build_wasm.py` / `build_release.py` 携带清单。
3. **发布元数据 + 文档示例自检（新官网 G7+G9）**：`docs/发布元数据/<版本>.json`
   可复算、`release_meta.py --check` 一致；`check_docs_examples.py` 抽语言卡 /
   few-shot / 教程 / 附加页代码块真跑 0 失效；旧写法扫描（`${...}` / `路径.列出目录`）在
   合成样本上真能抓到；卡面/规格/工具链文档同步。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, ".")
sys.path.insert(0, "tools")

from conftest import ROOT, rust_exe_path  # noqa: E402

RUST = rust_exe_path()
PY = sys.executable
_宿主 = {"py": [PY, "-m", "oracle.jishi.cli"], "rs": [str(RUST)]}
pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _环境():
    env = dict(os.environ)
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["JISHI_NO_GUI"] = "1"
    return env


def _跑(引擎: str, tmp_path: Path, 源: str, 名: str = "程序.jsh"):
    f = tmp_path / f"{os.getpid()}_{名}"
    f.write_text(源, encoding="utf-8", newline="\n")
    r = subprocess.run(_宿主[引擎] + [str(f)], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120,
                       env=_环境())
    return r.returncode, r.stdout.replace("\r\n", "\n"), r.stderr.replace("\r\n", "\n")


def _同两宿主(tmp_path: Path, 源: str) -> str:
    甲 = _跑("py", tmp_path, 源)
    乙 = _跑("rs", tmp_path, 源)
    assert 甲 == 乙, f"两宿主不一致：\n--- py rc={甲[0]} ---\n{甲[1]}{甲[2]}\n--- rs rc={乙[0]} ---\n{乙[1]}{乙[2]}"
    return 甲[1] + 甲[2]


# ---------------------------------------------------------------------------
# 1. 标准库 / API 小补
# ---------------------------------------------------------------------------

def test_字典项目_两宿主一致_顺序与隔离(tmp_path):
    """`字典.项目()`：`[[键, 值], …]`，顺序与 `键()` 一致；每项是新列表。"""
    源 = '''令 d = {"甲": 1, "乙": 2, "丙": 3}
打印(d.项目())
打印(d.键())
打印({}.项目())
令 对们 = d.项目()
对们[0][1] = 99
打印(d["甲"])
遍历 名 在 d.键():
    打印("键", 名)
遍历 名, 数 在 d.项目():
    打印("项", 名, 数)
'''
    出 = _同两宿主(tmp_path, 源)
    assert "错误" not in 出, 出
    行 = 出.strip().splitlines()
    assert 行[0] == "[['甲', 1], ['乙', 2], ['丙', 3]]"
    assert 行[1] == "['甲', '乙', '丙']"
    assert 行[2] == "[]"
    assert 行[3] == "1", "改返回的键值对列表不应改到原字典"
    assert 行[-3:] == ["项 甲 1", "项 乙 2", "项 丙 3"]
    # 参数个数错：两宿主同一句
    错 = _同两宿主(tmp_path, '令 d = {"甲": 1}\nd.项目(1)\n')
    assert "E2002" in 错 and "「项目」" in 错, 错
    # 静态类型检查认 `项目`、不报 E0403
    r = subprocess.run([str(RUST), "源码静态检查", "--类型检查",
                        str(tmp_path / f"{os.getpid()}_程序.jsh")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, env=_环境())
    assert r.returncode == 0, r.stdout + r.stderr


def test_文本切片_两宿主一致_口径同下标(tmp_path):
    源 = '''导入 文本 为 文本库
令 s = "你好世界abc"
打印(文本库.切片(s, 1, 3))
打印(文本库.切片(s, -3, 空))
打印(文本库.切片(s))
打印(文本库.切片(s, 2))
打印(文本库.切片(s, 空, 2))
打印(文本库.切片(s, 100, 200))
打印(s[1:3], s[-3:], s[2:])
打印(文本库.切片("甲😀乙", 1, 2))
打印(文本库.切片(12345, 1, 3))
'''
    出 = _同两宿主(tmp_path, 源)
    assert "错误 E2002" not in 出, 出
    行 = 出.strip().splitlines()
    assert 行[0] == "好世"
    assert 行[1] == "abc"
    assert 行[2] == "你好世界abc"
    assert 行[3] == "世界abc"
    assert 行[4] == "你好"
    assert 行[5] == ""
    assert 行[6] == "好世 abc 世界abc"
    assert 行[7] == "😀", "按 Unicode 字符切，emoji 算一个位置"
    assert 行[8] == "23"
    # 起/止 非整数：同一句
    错 = _同两宿主(tmp_path, '导入 文本 为 文本库\n文本库.切片("abc", "x")\n')
    assert "E2002" in 错 and "起点要整数" in 错 and "文本.切片" in 错, 错
    错2 = _同两宿主(tmp_path, '导入 文本 为 文本库\n文本库.切片("abc", 1, 真)\n')
    assert "E2002" in 错2 and "止点要整数" in 错2, 错2


def test_打包排除_两宿主一致_路径段与生成(tmp_path):
    """P-7 两宿主对齐：Rust 以前 `排除` 静默无效（只有 Python 实现了）。"""
    def 造(根: Path):
        src = 根 / "src"
        (src / "b").mkdir(parents=True)
        (src / "bin").mkdir()
        (src / "a.txt").write_text("a", encoding="utf-8")
        (src / "密钥.json").write_text("secret", encoding="utf-8")
        (src / "b" / "x.txt").write_text("x", encoding="utf-8")
        (src / "bin" / "y.txt").write_text("y", encoding="utf-8")

    源 = ('导入 打包\n'
          '令 m = 打包.清单("src", {"名字": "测试", "排除": ["密钥.json", "b"]})\n'
          '遍历 项 在 m["文件们"]：\n'
          '    打印(项["路径"])\n'
          '令 p = 打包.生成("src", ".", {"名字": "测试", "排除": ["密钥.json", "b"]})\n'
          '打印("已生成")\n')
    名单 = {}
    for 引擎 in ("py", "rs"):
        根 = tmp_path / f"根_{引擎}_{os.getpid()}"
        根.mkdir()
        造(根)
        rc, out, err = _跑(引擎, 根, 源)
        assert rc == 0 and "错误" not in out, f"{引擎}: {out}{err}"
        行 = out.strip().splitlines()
        assert 行[0] == "a.txt" and 行[1] == "bin/y.txt", f"{引擎} 清单不对：{行}"
        assert 行[2] == "已生成"
        assert not any("密钥" in x or "b/x.txt" in x for x in 行), f"{引擎} 排除没生效：{行}"
        z = 根 / "测试.zip"
        assert z.is_file(), f"{引擎} 没打出包：{list(根.iterdir())}"
        with zipfile.ZipFile(z) as zf:
            名单[引擎] = sorted(zf.namelist())
    assert 名单["py"] == 名单["rs"], f"两宿主包条目不同：{名单}"
    assert any(x.endswith("a.txt") for x in 名单["py"]) and not any("b/x.txt" in x or "密钥" in x for x in 名单["py"])
    # 排除后为空 / 类型不对 → 两宿主同一句（在真有 src 的目录里跑）
    根错 = tmp_path / f"错_{os.getpid()}"
    根错.mkdir()
    造(根错)
    错 = _同两宿主(根错, '导入 打包\n打包.清单("src", {"名字": "测试", "排除": ["a.txt", "bin", "密钥.json", "b"]})\n')
    assert "全被 `排除` 排掉了" in 错 and "打出来的包会是空的" in 错, 错
    错2 = _同两宿主(根错, '导入 打包\n打包.清单("src", {"名字": "测试", "排除": 3})\n')
    assert "「排除」要给文本列表" in 错2 and "整数" in 错2, 错2
    错3 = _同两宿主(根错, '导入 打包\n打包.清单("src", {"名字": "测试", "排除": [1]})\n')
    assert "「排除」的每一项要是文本" in 错3 and "整数" in 错3, 错3


class _二进制网(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/img":
            body, ct = b"\x89PNG\r\n\x1a\nxxxx", "image/png"
        elif self.path == "/nul":
            body, ct = b"abc\x00def", "text/plain; charset=utf-8"
        elif self.path == "/svg":
            body, ct = b"<svg></svg>", "image/svg+xml"
        elif self.path == "/octet":
            body, ct = b"hello-octet", "application/octet-stream"
        else:
            body, ct = "你好，世界".encode("utf-8"), "text/plain; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_网络获取二进制_两宿主同句报错(tmp_path):
    """O-18 两宿主对齐：`网络.获取` 拿到二进制要报 E2002 并指路 `网络.下载`。"""
    httpd = HTTPServer(("127.0.0.1", 0), _二进制网)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        源 = f'''导入 网络
函数 取(路)：
    尝试：
        打印("成功", 网络.获取("http://127.0.0.1:{port}" + 路))
    捕获 异常 为 e：
        打印("错", e.类型)
        打印(e.消息)
取("/文本")
取("/svg")
取("/octet")
取("/img")
取("/nul")
'''
        出 = _同两宿主(tmp_path, 源)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert 出.count("成功") == 3, f"文本 / svg / octet（无 NUL）应放行：\n{出}"
    assert 出.count("错 类型错误") == 2, f"/img 与 /nul 应报二进制：\n{出}"
    assert "拿到的是**二进制**，不是文本" in 出
    assert "共" in 出 and "字节" in 出
    assert "网络.下载(网址, 路径)" in 出
    assert "Content-Type 是「image/png」" in 出
    assert "NUL 字节" in 出


def test_多变量遍历复用循环变量名_三处一致(tmp_path):
    """树遍历块作用域预检不再把 TargetList 目标名误当「读」（M376 顺带修）。"""
    源 = '''令 d = {"a": 1, "b": 2}
遍历 k 在 d.键():
    打印(k)
遍历 k, v 在 d.项目():
    打印(k, v)
'''
    甲 = _跑("py", tmp_path, 源)
    乙 = _跑("rs", tmp_path, 源)
    assert 甲[0] == 0 and 乙[0] == 0, f"py={甲}\nrs={乙}"
    assert 甲[1] == 乙[1] == "a\nb\na 1\nb 2\n"
    # 静态检查也不应误报
    r = subprocess.run([str(RUST), "源码静态检查", str(tmp_path / f"{os.getpid()}_程序.jsh")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, env=_环境())
    assert r.returncode == 0 and "没发现问题" in r.stdout, r.stdout + r.stderr


# ---------------------------------------------------------------------------
# 2. wasm 元数据 / --wasm-info / JS 清单加载校验
# ---------------------------------------------------------------------------

def _wasm_info(命令: list[str]) -> str:
    r = subprocess.run(命令 + ["--wasm-info"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, env=_环境())
    assert r.returncode == 0, f"{命令} --wasm-info 失败：{r.stderr}"
    return r.stdout


def test_wasm_info两宿主与清单源码一致():
    from oracle.jishi.version import VERSION
    import gen_wasm_manifest as gm

    清单文件 = ROOT / "wasm" / "jishi-wasm.json"
    assert 清单文件.is_file()
    原 = 清单文件.read_text(encoding="utf-8")
    甲 = _wasm_info([str(RUST)])
    乙 = _wasm_info([PY, "-m", "oracle.jishi.cli"])
    assert 甲 == 乙 == 原, "Rust / Python --wasm-info 与 wasm/jishi-wasm.json 必须逐字节同"
    d = json.loads(原)
    assert d["格式"] == "jishi-wasm-manifest" and d["格式版本"] == 1
    assert d["语言版本"] == VERSION
    abi, 导出 = gm.读源()
    assert d["abi版本"] == abi
    assert sorted(d["导出接口"]) == sorted(n for n, _ in 导出)
    assert len(d["导出接口"]) == 16, f"wasm 导出接口数变了？{d['导出接口']}"
    assert d["导出接口哈希"] == gm.导出接口哈希(导出)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", d["导出接口哈希"])
    # 生成器 --check 同时核对胶水 ABI 与源码 ABI
    r = subprocess.run([PY, str(ROOT / "tools" / "gen_wasm_manifest.py"), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, env=_环境())
    assert r.returncode == 0, r.stdout + r.stderr
    # 清单校验器对缺字段的合成清单给中文报错
    from oracle.jishi.wasm_info import 校验清单
    for 坏, 关键词 in [({"格式": "x"}, "格式"),
                       ({**d, "语言版本": ""}, "语言版本"),
                       ({**d, "导出接口": []}, "导出接口"),
                       ({**d, "导出接口哈希": "nope"}, "导出接口哈希")]:
        with pytest.raises(ValueError) as ei:
            shot = 校验清单(坏)
        assert 关键词 in str(ei.value)


def test_js胶水按清单加载校验_缺与不匹配明确中文报错(tmp_path):
    """新官网 G10：JS 胶水读清单做加载校验；缺 / 不匹配明确中文报错。"""
    node = shutil.which("node")
    wasm = ROOT / "site" / "jishi_wasm.wasm"
    if not node or not wasm.is_file():
        pytest.skip(f"需要 node 且先构建 wasm 素材（site/jishi_wasm.wasm）：node={node} wasm={wasm.is_file()}")
    脚本 = tmp_path / "验.js"
    js = r'''
const fs = require("fs");
const shim = process.argv[2];
const wasmPath = process.argv[3];
const manPath = process.argv[4];
const J = require(shim);
const wasm = fs.readFileSync(wasmPath);
const manText = fs.readFileSync(manPath, "utf8");
const man = JSON.parse(manText);
(async () => {
  const ok = await J.load(wasm, {manifest: manText});
  const out = {语言版本: ok.languageVersion, abi: ok.abiVersion,
               跑: ok.run("打印(6 * 7)").stdout.trim()};
  const 试 = async (fn) => { try { await fn(); return "NO_ERROR"; } catch (e) { return String(e.message); } };
  out.缺AC = await 试(() => J.load(wasm, {manifest: {...man, "abi版本": 99}}));
  out.缺接口 = await 试(() => J.load(wasm, {manifest: {...man, "导出接口": [...man["导出接口"], "jishi_不存在"]}}));
  out.缺字段 = await 试(() => { const m = {...man}; delete m["语言版本"]; return J.load(wasm, {manifest: m}); });
  out.坏格式 = await 试(() => J.load(wasm, {manifest: "{不是 JSON"}));
  out["404"] = await 试(() => J.load(wasm, {manifestUrl: "jishi-wasm.json",
    fetch: async () => ({ok: false, status: 404, text: async () => ""})}));
  out.URL成功 = (await J.load(wasm, {manifestUrl: "jishi-wasm.json",
    fetch: async () => ({ok: true, status: 200, text: async () => manText})})).languageVersion;
  out.无清单照旧 = (await J.load(wasm)).run("打印(1 + 1)").stdout.trim();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(String(e && e.stack || e)); process.exit(1); });
'''
    脚本.write_text(js, encoding="utf-8", newline="\n")
    r = subprocess.run([node, str(脚本), str(ROOT / "wasm" / "jishi-wasm.js"), str(wasm),
                        str(ROOT / "wasm" / "jishi-wasm.json")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, env=_环境())
    assert r.returncode == 0, r.stdout + r.stderr
    出 = json.loads(r.stdout.strip().splitlines()[-1])
    assert 出["语言版本"] == json.loads((ROOT / "wasm" / "jishi-wasm.json").read_text(encoding="utf-8"))["语言版本"]
    assert 出["abi"] == 4 and 出["跑"] == "42"
    assert "ABI" in 出["缺AC"] and "对不上" in 出["缺AC"]
    assert "导出接口与清单对不上" in 出["缺接口"] and "jishi_不存在" in 出["缺接口"]
    assert "语言版本" in 出["缺字段"]
    assert "清单不是有效的 JSON" in 出["坏格式"]
    assert "读不到 wasm 清单" in 出["404"] and "404" in 出["404"]
    assert 出["URL成功"] == 出["语言版本"]
    assert 出["无清单照旧"] == "2"


def test_wasm清单被构建脚本带到站点与发行包():
    bw = (ROOT / "tools" / "build_wasm.py").read_text(encoding="utf-8")
    br = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    assert "jishi-wasm.json" in bw and "MANIFEST_SRC" in bw
    assert '"jishi-wasm.json"' in br
    # 产物在就必须一致（site/ 是构建产物，干净检出可以不在）
    site = ROOT / "site" / "jishi-wasm.json"
    if site.is_file():
        assert site.read_bytes() == (ROOT / "wasm" / "jishi-wasm.json").read_bytes()


# ---------------------------------------------------------------------------
# 3. 发布元数据 + 文档示例自检
# ---------------------------------------------------------------------------

def test_发布元数据_字段与独立复算():
    import release_meta as rm
    from oracle.jishi.ai import build_lang_spec

    r = subprocess.run([PY, str(ROOT / "tools" / "release_meta.py"), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, env=_环境())
    assert r.returncode == 0, r.stdout + r.stderr
    表 = rm.读版本表()
    最新 = max(表, key=rm.版本键)
    p = ROOT / "docs" / "发布元数据" / f"{最新}.json"
    assert p.is_file(), f"最新正式版 {最新} 缺少发布元数据"
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["格式"] == "jishi-release-meta" and d["格式版本"] == 1
    assert d["版本"] == 最新 and d["日期"] == 表[最新]["日期"]
    assert d["一句话"] and "**" not in d["一句话"]
    # M379：最新正式版是 0.4.2（总览在首条；历史 0.4.1 元数据仍保留在同目录）
    assert len(d["变更摘要"]) >= 20 and d["变更摘要"][0] == f"{最新} 总览"
    assert any("M379" in x for x in d["变更摘要"])
    assert (ROOT / "docs" / "发布元数据" / "0.4.1.json").is_file()
    assert d["示例数"] == len(d["示例清单"]) >= 60
    for x in d["示例清单"]:
        assert set(x) == {"来源", "名称", "类型", "哈希"}
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", x["哈希"])
    # 契约哈希独立复算（口径写死在 release_meta.py 模块头）
    规格 = build_lang_spec()
    对象 = {
        "语言规格": {k: v for k, v in 规格.items() if k != "content_hash"},
        "示例清单": [{"来源": x["来源"], "名称": x["名称"], "哈希": x["哈希"]}
                     for x in d["示例清单"]],
    }
    正文 = json.dumps(对象, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    期望 = "sha256:" + hashlib.sha256(正文.encode("utf-8")).hexdigest()
    assert d["契约哈希"] == 期望, "契约哈希口径与独立复算不一致"
    # 生成器是确定的（再生成一次逐字节同）
    assert rm.文本(rm.生成(最新)) == p.read_text(encoding="utf-8")
    assert (ROOT / "docs" / "发布元数据" / "README.md").is_file()


def test_文档示例自检_当前仓0失效且能抓旧写法(tmp_path):
    import docs_examples as de

    # 旧写法扫描：合成样本必须红
    assert de.扫描旧写法('打印("你好，${名字}！")\n')
    assert de.扫描旧写法('路径.列出目录(".")\n')
    assert not de.扫描旧写法('导入 文本 为 文本库\n文本库.切片("abcd", 1, 3)\n')
    # 哈希稳定
    assert de.代码哈希("打印(1)\n") == de.代码哈希("打印(1)   \r\n")

    r = subprocess.run([PY, str(ROOT / "tools" / "check_docs_examples.py"),
                        "--引擎", "rust", "--可执行", str(RUST), "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300, env=_环境())
    assert r.returncode == 0, f"文档示例自检失败：\n{r.stdout[-2000:]}\n{r.stderr[-1000:]}"
    d = json.loads(r.stdout[r.stdout.index("{"):])
    assert d["引擎"] == "rust" and d["失败"] == [], f"有失效示例：{d['失败'][:5]}"
    assert d["旧写法定"] == 0
    assert d["单元数"] >= 60, f"示例单元太少：{d['单元数']}"
    assert d["跳过段"] >= 20, "教程跳过段应有原因地登记（不能悄悄全跳过）"
    # 语言卡 / few-shot / 教程都在清单里
    r2 = subprocess.run([PY, str(ROOT / "tools" / "check_docs_examples.py"),
                         "--引擎", "rust", "--可执行", str(RUST), "--详"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=300, env=_环境())
    assert r2.returncode == 0
    assert "语言卡" in r2.stdout and "examples/ai/few-shot.md" in r2.stdout
    assert "docs/tutorial/" in r2.stdout
    # 附加页：临时造一份带旧写法的站点页 → 必红
    bad = tmp_path / "站点页.md"
    bad.write_text("# 旧示例\n\n```jsh\n打印(\"你好，${名字}！\")\n```\n", encoding="utf-8")
    r3 = subprocess.run([PY, str(ROOT / "tools" / "check_docs_examples.py"),
                         "--引擎", "rust", "--可执行", str(RUST), "--附加", str(bad)],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=120, env=_环境())
    assert r3.returncode != 0 and "旧写法" in r3.stdout, r3.stdout + r3.stderr


# ---------------------------------------------------------------------------
# 4. 卡面 / 规格 / 工具链文档同步
# ---------------------------------------------------------------------------

def test_卡面规格与API事实():
    from oracle.jishi.ai import build_lang_spec, render_ai_card

    规格 = build_lang_spec()
    assert "项目" in 规格["methods"]["字典"]
    文本函数 = next(m for m in 规格["stdlib"] if m["module"] == "文本")
    assert "切片" in [f["name"] for f in 文本函数["functions"]]
    总数 = sum(len(m["functions"]) for m in 规格["stdlib"])
    assert 总数 == 779, f"标准库函数总数应为 779（M375 778 + 文本.切片 1）：{总数}"
    卡 = render_ai_card()
    for 要 in ("项目", "切片(文本", "二进制", "排除"):
        assert 要 in 卡, f"语言卡缺「{要}」"
    assert "文本.切片" in render_ai_card(任务="文本")
    assert "网络.下载" in render_ai_card(任务="网络")
    规格文 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 要 in ("`项目()`", "`文本.切片", "`切片(起, 止)`", "修改时间（固定文本", "单选回路径文本",
               "--wasm-info"):
        assert 要 in 规格文, f"语言规格文档缺「{要}」"
    工具链 = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    for 要 in ("--wasm-info", "check_docs_examples.py", "release_meta.py", "gen_wasm_manifest.py"):
        assert 要 in 工具链, f"工具链文档缺「{要}」"
    # 卡面是生成物：langdata.rs / 签名缓存都要跟上（--check 由 m90 / m212 继续盯）
