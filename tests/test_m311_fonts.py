# -*- coding: utf-8 -*-
"""M311 · 字体与位图字库：跨端字形稳定。

## 这一站验什么

1. **跨宿主（Python / Rust 命令行）**：M311 新函数（`图形.字库` / `设字库` / `设字体` /
   `字体.载入`）都报与 `图形` 同一句平台错，两宿主逐字相同。
2. **Node 桩 · 自定义矢量字体**（记录型假 canvas + 假 FontFace）：
   - `字体.载入(路径或字节)` 用自带解析器验字体：坏文件明确报错（`文件错误`），**默认字族不变**；
   - 载入成功后 `图形.文本` / `测文本` 的 `ctx.font` 是 `字号px "族名", 回退`（缺字形由回退字族渲染）；
   - 没起名 → 按字节算稳定名（同一份字体两次载入同名）；`选项 {"名","回退"}` 生效；
   - `图形.设字体(空)` 回到 `sans-serif`；样式 `"字体": 族名` 单条覆盖；
   - `opts.host.图形.载字体(族, 回退, dataUrl, base64)` 宿主钩子能接管注册。
3. **Node 桩 · 位图字库**（软件像素画布）：
   - `图形.字库(图集, 字形表, {"字高","缺省"})`（列表 / 字典两种字形写法；`偏x/偏y`）；
   - `图形.设字库` 后 `文本` / `测文本` / `文字折行` / `写段落` 全走字库度量（整数宽度逐字符对参考表）；
   - 缺字回退到 `缺省` 字形；放大（字号 / 字高 = 2）最近邻整数块；
   - **整块像素夹具**：截图 PNG 经 `jishi --png信息` 读回 `rgba_sha256`，与按字形表手算的期望逐像素相同；
   - 样式 `"字体": 0` 单条强制矢量；`设字库(空)` 复位；参数/句柄错误文案。
4. **微信版《深牢余烬》**：封面标题走位图字库（`图形.字库` + `设字库`），冒烟通过；包体仍 ≤4MB。
5. **文档**：语言规格 / 语言卡 / 宿主契约 / 路径图登记齐全。
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from conftest import ROOT, rust_exe_path  # noqa: E402

WASM = ROOT / "site" / "jishi_wasm.wasm"
SHIM = ROOT / "wasm" / "jishi-wasm.js"
无画布 = ("这个平台没有画布：「图形」模块只在网页 / 窗口里有"
          "（命令行和 Node 上没有画布）。要做图表请用「表格」，要出网页请用「站点」。")

需要node = pytest.mark.skipif(shutil.which("node") is None, reason="没有 node")
需要wasm = pytest.mark.skipif(
    not WASM.is_file() or not (ROOT / "rust" / "target" / "release" /
                               ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")).is_file(),
    reason="没构建 wasm / jishi-rs（先 cargo build --release；python tools/build_wasm.py）")


def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    p = tmp_path / f"m311_{引擎}_{os.getpid()}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    if 引擎 == "Rust":
        命令 = [str(rust_exe_path()), str(p)]
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, timeout=120, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 一、跨宿主：M311 新函数命令行报同一句平台错
# ---------------------------------------------------------------------------

def test_字体与字库新函数命令行报同一句平台错(tmp_path):
    句们 = [
        '图形.字库(0, {"A": [0, 0, 1, 1]})',
        "图形.设字库(1)",
        '图形.设字体("甲")',
        '字体.载入("x.ttf")',
    ]
    for 句 in 句们:
        源 = f"导入 图形\n导入 字体\n尝试：\n    {句}\n捕获 异常 为 e：\n    打印(e.消息)\n"
        出 = {名: _跑(源, tmp_path, 名).strip() for 名 in ("Python", "Rust")}
        assert 出["Python"] == 出["Rust"], f"两宿主不一致 `{句}`：{出}"
        assert 出["Python"] == 无画布, f"`{句}` 没报平台错：{出['Python'][:200]}"


# ---------------------------------------------------------------------------
# 二、Node 桩：最小合法 TTF（只给 head/maxp/hhea/hmtx/loca/glyf/cmap）
# ---------------------------------------------------------------------------

def _最小ttf() -> bytes:
    """造一个能被 `字体.打开` 接受的最小 TrueType：cmap format 6，A/B 有字形、C 缺字。"""

    def u16(n):
        return struct.pack(">H", n)

    def u32(n):
        return struct.pack(">I", n)

    ids = [1, 1, 0]      # 'A'->1, 'B'->1, 'C'->0（缺字）
    sub = u16(6) + u16(10 + 2 * len(ids)) + u16(0) + u16(ord("A")) + u16(len(ids)) + b"".join(
        u16(g) for g in ids)
    cmap = u16(0) + u16(1) + u16(3) + u16(1) + u32(12) + sub
    head = bytearray(54)
    head[0:4] = u32(0x00010000)
    head[12:16] = u32(0x5F0F3CF5)
    head[18:20] = u16(1000)
    head[50:52] = u16(0)
    maxp = u16(0x00005000) + u16(2) + b"\x00" * 26
    hhea = bytearray(36)
    hhea[4:6] = struct.pack(">h", 800)
    hhea[6:8] = struct.pack(">h", -200)
    hhea[8:10] = struct.pack(">h", 0)
    hhea[34:36] = u16(2)
    hmtx = u16(600) + u16(0) + u16(600) + u16(0)
    loca = b"\x00" * 6
    glyf = b""
    tables = sorted([
        (b"cmap", cmap), (b"glyf", glyf), (b"head", bytes(head)), (b"hhea", bytes(hhea)),
        (b"hmtx", hmtx), (b"loca", loca), (b"maxp", maxp),
    ])
    num = len(tables)
    es = int(math.log2(num))
    sr = (2 ** es) * 16
    out = bytearray(u32(0x00010000) + u16(num) + u16(sr) + u16(es) + u16(num * 16 - sr))
    off = 12 + num * 16
    body = bytearray()
    for tag, data in tables:
        out += tag + u32(0) + u32(off + len(body)) + u32(len(data))
        body += data
        while len(body) % 4:
            body += b"\x00"
    return bytes(out + body)


# ---- 记录型假 canvas（看 ctx.font / fillText / measureText / FontFace） ------

_记录桩 = r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const BYTES = fs.readFileSync(process.argv[3]);
globalThis.fetch = undefined;
globalThis.document = undefined;
globalThis.Image = undefined;
globalThis.AudioContext = undefined;
globalThis.localStorage = undefined;
const TTF = Buffer.from(process.argv[4], "base64");

function 收(结果) { console.log(JSON.stringify(结果)); }

function 造记录环境() {
  const 记录 = { 文字: [], 测: [], 载入: [], 已装: [] };
  const ctx = {
    fillStyle: "#000", strokeStyle: "#000", lineWidth: 1, font: "10px sans-serif",
    textAlign: "left", textBaseline: "alphabetic", globalAlpha: 1,
    globalCompositeOperation: "source-over",
    save() {}, restore() {}, setTransform() {}, translate() {}, scale() {}, rotate() {},
    fillRect() {}, clearRect() {}, strokeRect() {},
    beginPath() {}, closePath() {}, moveTo() {}, lineTo() {}, arc() {}, ellipse() {},
    rect() {}, clip() {}, fill() {}, stroke() {}, drawImage() {},
    fillText(t, x, y) { 记录.文字.push([String(t), x, y, ctx.font]); },
    strokeText() {},
    measureText(t) {
      记录.测.push([String(t), ctx.font]);
      return { width: String(t).length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 };
    },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    getImageData(x, y, w, h) { return { data: new Uint8ClampedArray(w * h * 4), width: w, height: h }; },
  };
  function 造画布(w, h) {
    const cv = { width: w || 0, height: h || 0, style: {}, clientWidth: w || 0, clientHeight: h || 0 };
    cv.getContext = () => ctx;
    return cv;
  }
  const 主 = 造画布(200, 100);
  const doc = {
    querySelector: (s) => (s === "#画布" ? 主 : null),
    createElement: (tag) => (String(tag) === "canvas" ? 造画布(0, 0) : null),
    body: { appendChild() {}, removeChild() {} },
    fonts: { add(f) { 记录.已装.push(String(f.family || f.name)); } },
    title: "",
  };
  globalThis.FontFace = function (name, src) { this.family = name; this.src = src; };
  globalThis.FontFace.prototype.load = function () {
    记录.载入.push([this.family, this.src.slice(0, 40), this.src.length]);
    return Promise.resolve(this);
  };
  return { doc, 主, 记录 };
}

(async () => {
  const { doc, 记录 } = 造记录环境();
  const host = {
    资源: {
      读字节: (p) => (String(p).indexOf("坏") >= 0 ? Buffer.from("not a font") : TTF),
    },
  };
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0, host });
  const 源1 = `导入 字体
导入 图形
导入 宿主
导入 资源
宿主.接入({"资源": 真})
图形.准备({"宽": 200, "高": 100})
令 名1 = 字体.载入("素材/字.ttf")
打印("名1", 名1)
令 名2 = 字体.载入(资源.读字节("素材/字.ttf"))
打印("同", 名1 == 名2)
图形.文本("AB", 1, 20)
图形.测文本("ABC", {"字号": 20})
令 名3 = 字体.载入(资源.读字节("素材/字.ttf"), {"名": "标题字", "回退": "serif"})
打印("名3", 名3)
图形.文本("AB", 1, 40)
图形.测文本("AB", {"字号": 12})
图形.设字体(空)
图形.文本("AB", 1, 60)
图形.文本("AB", 1, 80, {"字体": "思源宋体"})
图形.设字体("标题字")
图形.文本("AB", 1, 90, {"字号": 18})
尝试：
    字体.载入(资源.读字节("素材/坏.ttf"))
捕获 异常 为 e：
    打印("坏", e.类型, e.消息)
图形.文本("AB", 1, 10)
尝试：
    字体.载入(资源.读字节("素材/字.ttf"), {"没有": 1})
捕获 异常 为 e：
    打印("选", e.类型, e.消息)
尝试：
    字体.载入(123)
捕获 异常 为 e：
    打印("类", e.类型, e.消息)
尝试：
    字体.载入("../../逃.ttf")
捕获 异常 为 e：
    打印("路", e.类型, e.消息)
`;
  const r1 = j.run(源1);
  await new Promise((成) => setTimeout(成, 0));

  // 宿主钩子接管载字体
  const 收到 = [];
  const 画布2 = { width: 0, height: 0, style: {}, getContext: () => doc && null };
  const host2 = {
    图形: {
      取画布: () => ({ width: 0, height: 0, style: {}, getContext: () => ({}), clientWidth: 0, clientHeight: 0 }),
      载字体: (族, 回退, dataUrl, b64) => 收到.push([族, 回退, dataUrl.slice(0, 26), b64.length]),
    },
    资源: { 读字节: () => TTF },
  };
  const j2 = await JishiWasm.load(BYTES, { doc: null, raf: () => 0, host: host2 });
  const r2 = j2.run(`导入 字体
导入 宿主
导入 资源
宿主.接入({"平台": "页面", "图形": 真, "资源": 真})
令 n = 字体.载入("x.ttf", {"名": "丙字"})
打印(n)
`);

  收({
    ok1: r1.ok, err1: r1.ok ? null : r1.error, out1: r1.stdout || "",
    记录, ok2: r2.ok, err2: r2.ok ? null : r2.error, out2: r2.stdout || "", 收到,
  });
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
'''


def _跑记录桩(tmp_path: Path) -> dict:
    p = tmp_path / f"m311_rec_{os.getpid()}.js"
    p.write_text(_记录桩, encoding="utf-8", newline="\n")
    ttf = base64.b64encode(_最小ttf()).decode("ascii")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM), ttf],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_自定义字体载入_回退链与坏文件(tmp_path):
    结果 = _跑记录桩(tmp_path)
    assert 结果["ok1"], 结果["err1"]
    行 = 结果["out1"].strip().splitlines()
    import re
    m = re.match(r"^名1 基石字-[0-9a-f]{8}$", 行[0])
    assert m, 行[0]
    族 = 行[0].split(" ", 1)[1]
    assert 行[1] == "同 真", 行[1]
    assert 行[2] == "名3 标题字", 行[2]

    # 坏文件：明确报错（自带解析器的「不是字体文件（太短了）」），且默认字族不变
    坏 = [x for x in 行 if x.startswith("坏 ")]
    assert 坏 and "文件错误" in 坏[0] and "不是字体文件（太短了）" in 坏[0], 坏
    选项错 = [x for x in 行 if x.startswith("选 ")]
    assert 选项错 and "值错误" in 选项错[0] and "不认识的选项「没有」" in 选项错[0], 选项错
    类型错 = [x for x in 行 if x.startswith("类 ")]
    assert 类型错 and "类型错误" in 类型错[0] and "要路径（文本）或字节" in 类型错[0], 类型错
    路错 = [x for x in 行 if x.startswith("路 ")]
    assert 路错 and "值错误" in 路错[0] and "跳出根目录" in 路错[0], 路错

    # ctx.font：族名 + 回退链（同一口径贯穿 文本 / 测文本 / 设字体 / 样式覆盖）
    字 = [(x[0], x[3]) for x in 结果["记录"]["文字"]]
    assert 字[0] == ("AB", f'16px "{族}", sans-serif'), 字[0]
    assert 字[1] == ("AB", '16px "标题字", serif'), 字[1]
    assert 字[2] == ("AB", "16px sans-serif"), 字[2]
    assert 字[3] == ("AB", '16px "思源宋体", sans-serif'), 字[3]
    assert 字[4] == ("AB", '18px "标题字", serif'), 字[4]
    # 坏文件载入失败后：默认字族仍是 标题字（回退到上次成功的字体）
    assert 字[-1] == ("AB", '16px "标题字", serif'), 字[-1]

    测 = 结果["记录"]["测"]
    assert 测[0] == ["ABC", f'20px "{族}", sans-serif'], 测[0]
    assert 测[1] == ["AB", '12px "标题字", serif'], 测[1]

    # 浏览器 FontFace 路径收到了 data URL（不是给全局 fetch 塞东西）
    assert 结果["记录"]["载入"], 结果["记录"]
    assert 结果["记录"]["载入"][0][0] == 族
    assert 结果["记录"]["载入"][0][1].startswith("url(data:font/ttf;base64,"), 结果["记录"]["载入"][0]
    assert 族 in 结果["记录"]["已装"], 结果["记录"]["已装"]

    # 宿主钩子：opts.host.图形.载字体(族, 回退, dataUrl, base64)
    assert 结果["ok2"], 结果["err2"]
    assert 结果["out2"].strip() == "丙字", 结果["out2"]
    assert len(结果["收到"]) == 1, 结果["收到"]
    族2, 回退2, 前缀2, 长2 = 结果["收到"][0]
    assert 族2 == "丙字" and 回退2 == "sans-serif", 结果["收到"][0]
    assert 前缀2.startswith("data:font/ttf;base64,"), 结果["收到"][0]
    assert 长2 == len(base64.b64encode(_最小ttf())), 结果["收到"][0]


# ---------------------------------------------------------------------------
# 三、Node 桩：软件像素画布 —— 位图字库像素夹具与度量
# ---------------------------------------------------------------------------

_像素桩头 = r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const BYTES = fs.readFileSync(process.argv[3]);
globalThis.fetch = undefined;
globalThis.document = undefined;
globalThis.Image = undefined;
globalThis.AudioContext = undefined;
globalThis.localStorage = undefined;

function 色(s) {
  s = String(s || "#000").trim();
  if (s[0] === "#") {
    let h = s.slice(1);
    if (h.length === 3) h = h[0]+h[0]+h[1]+h[1]+h[2]+h[2];
    const r = parseInt(h.slice(0,2),16)||0, g = parseInt(h.slice(2,4),16)||0, b = parseInt(h.slice(4,6),16)||0;
    const a = h.length >= 8 ? parseInt(h.slice(6,8),16) : 255;
    return [r,g,b,a];
  }
  const m = /rgba?\(([^)]+)\)/.exec(s);
  if (m) {
    const p = m[1].split(",").map(x => parseFloat(x));
    return [p[0]|0, p[1]|0, p[2]|0, p.length > 3 ? Math.round(p[3]*255) : 255];
  }
  return [0,0,0,255];
}

function 造画布(w, h) {
  const cv = { _w: 0, _h: 0, _buf: new Uint8ClampedArray(4), style: {}, clientWidth: w || 0, clientHeight: h || 0 };
  Object.defineProperty(cv, "width", {
    get() { return this._w; },
    set(v) { this._w = Math.max(0, Math.floor(Number(v) || 0)); this._buf = new Uint8ClampedArray(this._w * this._h * 4); },
  });
  Object.defineProperty(cv, "height", {
    get() { return this._h; },
    set(v) { this._h = Math.max(0, Math.floor(Number(v) || 0)); this._buf = new Uint8ClampedArray(this._w * this._h * 4); },
  });
  cv.width = w || 0; cv.height = h || 0;
  const st = { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0, alpha: 1, fill: "#000", clip: null };
  const stack = [];
  function 混(px, py, col) {
    if (px < 0 || py < 0 || px >= cv._w || py >= cv._h) return;
    if (st.clip) { const c = st.clip; if (px < c[0] || py < c[1] || px >= c[2] || py >= c[3]) return; }
    const i = (py * cv._w + px) * 4;
    const al = (col[3] / 255) * st.alpha;
    const ia = 1 - al;
    cv._buf[i]   = Math.round(col[0] * al + cv._buf[i] * ia);
    cv._buf[i+1] = Math.round(col[1] * al + cv._buf[i+1] * ia);
    cv._buf[i+2] = Math.round(col[2] * al + cv._buf[i+2] * ia);
    cv._buf[i+3] = Math.round(255 * al + cv._buf[i+3] * ia);
  }
  const ctx = {
    get fillStyle() { return st.fill; }, set fillStyle(v) { st.fill = v; },
    strokeStyle: "", lineWidth: 1, font: "", textAlign: "", textBaseline: "",
    globalAlpha: 1, globalCompositeOperation: "source-over", imageSmoothingEnabled: true,
    save() { stack.push(Object.assign({}, st)); if (st.clip) st.clip = st.clip.slice(); },
    restore() { const s = stack.pop(); if (s) { Object.assign(st, s); } },
    setTransform(a, b, c, d, e, f) { st.a = a; st.b = b; st.c = c; st.d = d; st.e = e; st.f = f; },
    translate(x, y) { st.e += st.a * x + st.c * y; st.f += st.b * x + st.d * y; },
    scale(x, y) { st.a *= x; st.b *= x; st.c *= y; st.d *= y; },
    rotate(t) { const a=st.a,b=st.b,c=st.c,d=st.d,co=Math.cos(t),si=Math.sin(t); st.a=a*co+c*si; st.b=b*co+d*si; st.c=c*co-a*si; st.d=d*co-b*si; },
    fillRect(x, y, w, h) {
      const a=st.a,c=st.c,e=st.e,d=st.d,f=st.f;
      const x0 = Math.round(e + a*x + c*y), y0 = Math.round(f + st.b*x + d*y);
      const x1 = Math.round(e + a*(x+w) + c*(y+h)), y1 = Math.round(f + st.b*(x+w) + d*(y+h));
      const col = 色(st.fill);
      for (let py = Math.min(y0,y1); py < Math.max(y0,y1); py++)
        for (let px = Math.min(x0,x1); px < Math.max(x0,x1); px++) 混(px, py, col);
    },
    clearRect() {}, strokeRect() {}, beginPath() {}, closePath() {}, moveTo() {}, lineTo() {},
    arc() {}, ellipse() {}, fill() {}, stroke() {}, arcTo() {}, quadraticCurveTo() {}, bezierCurveTo() {},
    roundRect() {}, rect() {}, clip() {},
    fillText() {}, strokeText() {},
    measureText(t) { return { width: String(t).length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }; },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    setLineDash() {}, getLineDash() { return []; },
    getImageData(x, y, w, h) {
      const out = new Uint8ClampedArray(w * h * 4);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
        const sx = x + i, sy = y + j;
        if (sx >= 0 && sy >= 0 && sx < cv._w && sy < cv._h) {
          const si = (sy * cv._w + sx) * 4, di = (j * w + i) * 4;
          out[di]=cv._buf[si]; out[di+1]=cv._buf[si+1]; out[di+2]=cv._buf[si+2]; out[di+3]=cv._buf[si+3];
        }
      }
      return { data: out, width: w, height: h };
    },
    putImageData() {},
    drawImage(src, ...args) {
      if (!src || !src._buf) return;
      let sx = 0, sy = 0, sw = src._w, sh = src._h, dx = 0, dy = 0, dw = sw, dh = sh;
      if (args.length === 2) { dx = args[0]; dy = args[1]; }
      else if (args.length === 4) { dx = args[0]; dy = args[1]; dw = args[2]; dh = args[3]; }
      else if (args.length === 8) { sx=args[0]; sy=args[1]; sw=args[2]; sh=args[3]; dx=args[4]; dy=args[5]; dw=args[6]; dh=args[7]; }
      const a = st.a, d = st.d, e = st.e, f = st.f;
      const X0 = Math.round(e + a*dx), Y0 = Math.round(f + d*dy);
      const X1 = Math.round(e + a*(dx+dw)), Y1 = Math.round(f + d*(dy+dh));
      const W = Math.abs(X1 - X0), H = Math.abs(Y1 - Y0);
      if (!W || !H || !sw || !sh) return;
      const flx = X1 < X0, fly = Y1 < Y0;
      for (let j = 0; j < H; j++) for (let i = 0; i < W; i++) {
        const u = sx + ((flx ? (W - 1 - i) : i) + 0.5) * sw / W;
        const v = sy + ((fly ? (H - 1 - j) : j) + 0.5) * sh / H;
        const ix = Math.min(src._w - 1, Math.max(0, Math.floor(u)));
        const iy = Math.min(src._h - 1, Math.max(0, Math.floor(v)));
        const si = (iy * src._w + ix) * 4;
        const col = [src._buf[si], src._buf[si+1], src._buf[si+2], src._buf[si+3]];
        if (col[3] > 0) 混((flx ? X1 : X0) + i, (fly ? Y1 : Y0) + j, col);
      }
    },
  };
  cv.getContext = () => ctx;
  return cv;
}

function 收(结果) { console.log(JSON.stringify(结果)); }
'''


def _跑像素(tmp_path: Path, js: str) -> dict:
    p = tmp_path / f"m311_px_{os.getpid()}.js"
    p.write_text(_像素桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


#: 位图字库夹具：字高 4；A=2×4 红绿两列（前进 3）、B=2×2 蓝（前进 2）、空格前进 2、缺省 B。
#: 字形表用列表写（A 五元 + B 四元 + 空格五元）；后面再用字典写法建第二个字库（偏x=1）。
_字库源 = r'''导入 图形
导入 编码
图形.准备({"宽": 24, "高": 24})
图形.清屏("#102030")
令 层 = 图形.离屏(6, 4)
图形.用画布(层)
图形.矩形(0, 0, 1, 4, {"填充": "#ff0000"})
图形.矩形(1, 0, 1, 4, {"填充": "#00ff00"})
图形.矩形(2, 0, 2, 2, {"填充": "#0000ff"})
图形.用画布(空)
令 库 = 图形.字库(层, {"A": [0, 0, 2, 4, 3], "B": [2, 0, 2, 2, 2], " ": [0, 0, 0, 0, 2]},
                 {"字高": 4, "缺省": "B"})
打印("库", 库)
图形.设字库(库)
令 m1 = 图形.测文本("AB")
令 m2 = 图形.测文本("A?B")
令 m3 = 图形.测文本("A", {"字号": 8})
打印("测", m1["宽"], m1["高"], m2["宽"], m2["高"], m3["宽"], m3["高"])
令 行们 = 图形.文字折行("ABABAB", 6)
令 拼 = ""
遍历 行 在 行们：
    拼 = 拼 + "|" + 行
打印("折" + 拼)
图形.文本("AB", 1, 8)
图形.文本("AB", 10, 16, {"对齐": "中"})
图形.文本("A", 14, 8, {"字号": 8})
图形.文本("D", 2, 12, {"字体": 0})
令 库2 = 图形.字库(层, {"E": {"x": 0, "y": 0, "宽": 2, "高": 4, "前进": 3, "偏x": 1}}, {"字高": 4})
图形.设字库(库2)
图形.文本("E", 2, 20)
图形.设字库(空)
令 m4 = 图形.测文本("AB", {"字号": 8})
打印("矢量", m4["宽"], m4["高"])
打印("像素", 图形.取像素(1, 4)[0], 图形.取像素(2, 4)[1], 图形.取像素(4, 4)[2],
      图形.取像素(3, 16)[0], 图形.取像素(14, 0)[0], 图形.取像素(17, 7)[1])
尝试：
    图形.设字库(999)
捕获 异常 为 e：
    打印("错1", e.消息)
尝试：
    图形.字库(999, {"A": [0, 0, 1, 1]})
捕获 异常 为 e：
    打印("错2", e.消息)
尝试：
    图形.字库(层, {})
捕获 异常 为 e：
    打印("错3", e.消息)
尝试：
    图形.字库(层, {"甲乙": [0, 0, 1, 1]})
捕获 异常 为 e：
    打印("错4", e.消息)
尝试：
    图形.字库(层, {"A": [-1, 0, 1, 1]})
捕获 异常 为 e：
    打印("错5", e.消息)
尝试：
    图形.字库(层, {"A": [0, 0, 1, 1]}, {"怪": 1})
捕获 异常 为 e：
    打印("错6", e.消息)
打印("png", 编码.base64编码(图形.截图()))
'''


@需要node
@需要wasm
def test_位图字库_度量_缺字回退与像素夹具(tmp_path):
    # 把字库源码内联进 JS 模板（避免命令行转义）
    js = r'''
(async () => {
  const 主 = 造画布(24, 24);
  const doc = { querySelector: (s) => (s === "#画布" ? 主 : null),
                createElement: (t) => (String(t) === "canvas" ? 造画布(0, 0) : null),
                body: { appendChild() {} }, title: "" };
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  const r = j.run(`''' + _字库源 + r'''`);
  收({ ok: r.ok, out: r.stdout || "", err: r.ok ? null : r.error });
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
'''
    结果 = _跑像素(tmp_path, js)
    assert 结果["ok"], 结果["err"]
    行 = 结果["out"].strip().splitlines()

    # 度量：逐字符宽度表（A=3, B=2, 空格=2；缺字 '?' 回退 B 字形 → 2）
    assert 行[0] == "库 1", 行[0]
    assert 行[1] == "测 5 4 7 4 6 8", 行[1]
    assert 行[2] == "折|AB|AB|AB", 行[2]
    # 设字库(空) 回到矢量：stub measureText 每字 8px、高 8+2=10
    assert 行[3] == "矢量 16 10", 行[3]
    # 抽样像素：A 红/绿、B 蓝、E 偏x=1 后红、A 字号 8 → 红/绿
    assert 行[4] == "像素 255 255 255 255 255 255", 行[4]
    assert "没有句柄为 999" in 行[5] and "位图字库" in 行[5], 行[5]
    assert "没有句柄为 999" in 行[6], 行[6]
    assert "字形表是空的" in 行[7], 行[7]
    assert "键要**单个字**" in 行[8], 行[8]
    assert "不能是负数" in 行[9], 行[9]
    assert "选项里没有「怪」" in 行[10], 行[10]

    # 整块像素夹具：按字形表手算 24×24 RGBA，与截图 PNG 读回的 rgba_sha256 比
    W = H = 24
    底 = (16, 32, 48, 255)
    红 = (255, 0, 0, 255)
    绿 = (0, 255, 0, 255)
    蓝 = (0, 0, 255, 255)
    像素 = [底] * (W * H)

    def 涂(x0, y0, w, h, 色):
        for yy in range(y0, y0 + h):
            for xx in range(x0, x0 + w):
                assert 0 <= xx < W and 0 <= yy < H, (x0, y0, w, h)
                像素[yy * W + xx] = 色

    # 1) 文本("AB", 1, 8)：A 红色列 x=1 / 绿色列 x=2（y 4..7）；B 蓝 2×2（x 4..5, y 4..5）
    涂(1, 4, 1, 4, 红)
    涂(2, 4, 1, 4, 绿)
    涂(4, 4, 2, 2, 蓝)
    # 2) 对齐中 文本("AB", 10, 16)：总宽 5 → 笔 7.5；A dx=round(7.5)=8，B dx=round(10.5)=11
    涂(8, 12, 1, 4, 红)
    涂(9, 12, 1, 4, 绿)
    涂(11, 12, 2, 2, 蓝)
    # 3) 文本("A", 14, 8, {"字号": 8})：2 倍最近邻 → 4×8，红 14..15 / 绿 16..17，y 0..7
    涂(14, 0, 2, 8, 红)
    涂(16, 0, 2, 8, 绿)
    # 4) 文本("D", 2, 12, {"字体": 0})：强制矢量（假 canvas 的 fillText 不落像素）→ 无变化
    # 5) 库2（偏x=1）文本("E", 2, 20)：E 是 2×4 红/绿 → dx=3，dy=16
    涂(3, 16, 1, 4, 红)
    涂(4, 16, 1, 4, 绿)

    b64 = 行[11].split(" ", 1)[1]
    png = base64.b64decode(b64)
    assert png[:8] == b"\x89PNG\r\n\x1a\n", png[:8]
    文件 = tmp_path / f"字库_311_{os.getpid()}.png"
    文件.write_bytes(png)
    r = subprocess.run([str(rust_exe_path()), "--png信息", str(文件)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    info = json.loads(r.stdout)
    assert (info["宽"], info["高"]) == (W, H), info
    期望 = b"".join(bytes(p) for p in 像素)
    assert info["rgba_sha256"] == hashlib.sha256(期望).hexdigest(), (
        f"位图像素夹具不一致：{info}")


# ---------------------------------------------------------------------------
# 四、微信版《深牢余烬》：封面走位图字库，冒烟通过、包体仍达标
# ---------------------------------------------------------------------------

微信游戏 = Path(r"D:/code/微信小游戏/深牢余烬")
#: 外部项目联动判据默认不跑（语言测试与维护中的项目解耦）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"


@pytest.mark.skipif(not (外部开关 and 微信游戏.is_dir()) or shutil.which("node") is None,
                    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有微信小游戏工程与 node 才跑）")
def test_微信版深牢余烬_封面位图字库与包体():
    游戏 = (微信游戏 / "game" / "深牢余烬_游戏.jsh").read_text(encoding="utf-8")
    for 标 in ("图形.字库(", "图形.设字库(", "图形.设字库(空)", "字库_像素"):
        assert 标 in 游戏, f"游戏 .jsh 里没有 {标}"
    assert (微信游戏 / "assets" / "art" / "字库_像素.png").is_file()
    assert (微信游戏 / "assets" / "art" / "字库_像素.json").is_file()
    包 = sorted((微信游戏 / "发布").glob("*微信小游戏"), key=lambda p: p.stat().st_mtime, reverse=True)
    assert 包, "缺微信打包产物"
    r = subprocess.run(["node", "tools/冒烟_微信.js", str(包[0])], cwd=str(微信游戏),
                       capture_output=True, timeout=300)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2500:]
    assert "失败 0" in 出, 出[-1500:]
    行 = [x for x in 出.splitlines() if "通过 " in x and "失败 0" in x]
    assert 行, 出[-800:]
    数 = int(行[-1].strip().split()[1])
    assert 数 >= 99, 行[-1]
    for 词 in ("位图字库", "封面标题"):
        assert 词 in 出, f"冒烟缺断言：{词}"
    # 包体仍达标（主包 ≤4MB）
    r2 = subprocess.run(["node", "tools/检查包体.js", str(包[0])], cwd=str(微信游戏),
                        capture_output=True, timeout=120)
    assert r2.returncode == 0, (r2.stdout + r2.stderr).decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# 五、文档与语言卡
# ---------------------------------------------------------------------------

def test_文档与语言卡登记齐全():
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("字体.载入", "图形.字库", "设字库", "设字体", "位图字库"):
        assert 词 in 规格, f"语言规格缺 {词}"
    from oracle.jishi.ai import build_lang_spec
    s = build_lang_spec()
    mods = {m["module"]: [f["name"] for f in m["functions"]] for m in s["stdlib"]}
    assert "载入" in mods["字体"], mods["字体"]
    for f in ("字库", "设字库", "设字体"):
        assert f in mods["图形"], mods["图形"]
    图形卡 = " ".join(s["module_docs"].get("图形", []))
    字体卡 = " ".join(s["module_docs"].get("字体", []))
    assert "字体.载入" in 图形卡 and "图形.字库" in 图形卡, 图形卡[-200:]
    assert "字体.载入" in 字体卡, 字体卡[-200:]
    契约 = (ROOT / "docs" / "宿主契约.md").read_text(encoding="utf-8")
    for 词 in ("载字体", "M311", "图形.字库"):
        assert 词 in 契约, f"宿主契约缺 {词}"
