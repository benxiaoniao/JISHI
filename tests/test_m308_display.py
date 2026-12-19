# -*- coding: utf-8 -*-
"""M308 · 显示适配：适配模式 / 视图 / 镜头层次 / 贴图 / 锚点 / 帧率 / 截图。

## 这一站验什么

1. **跨宿主**：M308 新函数在命令行都报同一句平台错（Python / Rust 逐字相同）。
2. **视图与适配模式**（Node 桩 + 像素画布）：`原始 / 拉伸 / 适配宽 / 适配高 / 裁切` 在多种
   屏幕尺寸 / 像素比下的 `视图()` 精确值；像素比上限生效；画布物理尺寸对得上。
3. **像素夹具**：同一场景在两种宽度下渲染后采样像素一致；黑边用 `边` 色填；裁剪正确。
4. **镜头 / 层次**：世界↔屏幕换算往返；世界层吃镜头变换、屏幕层 1:1；`镜头跟随` 夹边界。
5. **离屏 / 子图 / 贴图**：`画子图` / `画图` / `九宫格` 收离屏画布句柄（不再静默 null）；
   `贴图` 按源框→目标框缩放绘制；`贴到` 支持缩放；`裁剪` 字典与四元列表都收。
6. **锚点 / 帧率 / 截图**：`居中` / `右缘` / `分栏`；`设帧率` 调宿主（没有则假）；`截图` 出真 PNG（`--png信息` 读回，像素逐位对上）。
7. **微信版《深牢余烬》**：删掉 世开/世关/贴镜/放大/每帧离屏合成 等移植补丁，改 `图形.设镜头/镜头跟随/层次/适配裁切`，
   冒烟全过。
"""

from __future__ import annotations

import json
import os
import shutil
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
    reason="没构建 wasm / jishi-rs")


# ---------------------------------------------------------------------------
# 一、命令行（Python / Rust）：M308 新函数都报同一句平台错
# ---------------------------------------------------------------------------

def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    p = tmp_path / f"m308_{引擎}_{os.getpid()}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    if 引擎 == "Rust":
        命令 = [str(rust_exe_path()), str(p)]
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, timeout=120, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def test_显示适配新函数命令行报同一句平台错(tmp_path):
    句们 = [
        "图形.视图()",
        '图形.设镜头({"x": 0, "y": 0})',
        "图形.镜头()",
        '图形.镜头跟随({"x": 10, "y": 20})',
        '图形.层次("屏幕")',
        "图形.世界到屏幕(1, 2)",
        "图形.屏幕到世界(1, 2)",
        '图形.贴图(1, 空, {"x": 0, "y": 0, "宽": 10, "高": 10})',
        '图形.裁剪({"x": 0, "y": 0, "宽": 10, "高": 10})',
        "图形.居中(100)",
        "图形.右缘(10)",
        "图形.分栏(3)",
        "图形.设帧率(30)",
    ]
    for 句 in 句们:
        源 = f"导入 图形\n尝试：\n    {句}\n捕获 异常 为 e：\n    打印(e.消息)\n"
        出 = {}
        for 名 in ("Python", "Rust"):
            出[名] = _跑(源, tmp_path, 名).strip()
        assert 出["Python"] == 出["Rust"], f"两宿主不一致 `{句}`：{出}"
        assert 出["Python"] == 无画布, f"`{句}` 没报平台错：{出['Python'][:200]}"


# ---------------------------------------------------------------------------
# 二、Node 桩（软件像素画布）
# ---------------------------------------------------------------------------

_桩头 = r'''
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

/** 软件像素画布：只实现判据用得到的 fillRect / clip / drawImage / getImageData（轴对齐变换）。 */
function 造画布(w, h, 有屏尺寸) {
  const cv = {
    _w: 0, _h: 0, _buf: new Uint8ClampedArray(4),
    style: {},
    clientWidth: 有屏尺寸 ? (w || 800) : 0,
    clientHeight: 有屏尺寸 ? (h || 600) : 0,
  };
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
    globalAlpha: 1, globalCompositeOperation: "source-over",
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
    clearRect() {},
    strokeRect() {}, beginPath() { this._pathRect = null; }, closePath() {},
    moveTo() {}, lineTo() {}, arc() {}, ellipse() {}, fill() {}, stroke() {},
    arcTo() {}, quadraticCurveTo() {}, bezierCurveTo() {}, roundRect() {},
    rect(x, y, w, h) { this._pathRect = [x, y, w, h]; },
    clip() {
      if (!this._pathRect) return;
      const [x,y,w,h] = this._pathRect;
      const a=st.a,b=st.b,c=st.c,d=st.d,e=st.e,f=st.f;
      const X0 = Math.round(e + a*x + c*y), Y0 = Math.round(f + b*x + d*y);
      const X1 = Math.round(e + a*(x+w) + c*(y+h)), Y1 = Math.round(f + b*(x+w) + d*(y+h));
      let r = [Math.min(X0,X1), Math.min(Y0,Y1), Math.max(X0,X1), Math.max(Y0,Y1)];
      if (st.clip) r = [Math.max(r[0],st.clip[0]), Math.max(r[1],st.clip[1]), Math.min(r[2],st.clip[2]), Math.min(r[3],st.clip[3])];
      st.clip = r;
    },
    fillText() {}, strokeText() {},
    measureText(t) { return { width: String(t).length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }; },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    setLineDash() {}, getLineDash() { return []; }, createPattern() { return null; },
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
  cv._ctx = ctx;
  return cv;
}

function 造环境(w, h, dpr) {
  const 主页 = 造画布(w || 800, h || 600, true);
  const doc = {
    querySelector: (s) => (s === "#画布" ? 主页 : null),
    createElement: (tag) => (String(tag) === "canvas" ? 造画布(0, 0, false) : null),
    body: { appendChild() {}, removeChild() {} },
    title: "",
  };
  if (dpr !== undefined) globalThis.devicePixelRatio = dpr;
  return { doc, 主页 };
}

function 收(结果) { console.log(JSON.stringify(结果)); }
'''


def _跑js(tmp_path: Path, js: str) -> dict:
    p = tmp_path / f"m308_{os.getpid()}.js"
    p.write_text(_桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_适配模式与视图精确值(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { doc, 主页 } = 造环境(800, 600, 1);
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  // [屏宽, 屏高, dpr, 适配, 设计宽, 设计高, 像素比上限]
  const 场景 = [
    [800, 600, 1, "原始", 800, 600, null],
    [1000, 800, 1, "适配宽", 800, 600, null],
    [1000, 800, 1, "适配高", 800, 600, null],
    [1000, 800, 1, "裁切", 800, 600, null],
    [1000, 800, 1, "拉伸", 800, 600, null],
    [1000, 800, 3, "裁切", 800, 600, 2],
    [1000, 800, 2, "适配高", 800, 600, null],
  ];
  const 出 = [];
  for (const s of 场景) {
    const [sw, sh, dpr, 模, dw, dh, 上限] = s;
    主页.clientWidth = sw; 主页.clientHeight = sh;
    globalThis.devicePixelRatio = dpr;
    const 配 = '{"宽": ' + dw + ', "高": ' + dh + ', "适配": "' + 模 + '"'
      + (上限 ? ', "像素比": ' + 上限 : '') + '}';
    const r = j.run('导入 图形\n导入 json\n图形.准备(' + 配 + ')\n打印(json.转文本(图形.视图()))\n');
    if (!r.ok) { 出.push({ 错: r.error }); continue; }
    const v = JSON.parse(r.stdout.trim());
    出.push({ 模, sw, sh, dpr, 上限, v, 画布: [主页.width, 主页.height] });
  }
  收({ ok: true, 出 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    for x in 结果["出"]:
        assert "错" not in x, x
    d = {(x["模"], x["sw"], x["dpr"], x["上限"]): x for x in 结果["出"]}

    def 近(a, b):
        return abs(a - b) < 1e-9

    # 原始：1:1
    x = d[("原始", 800, 1, None)]
    assert 近(x["v"]["缩放"], 1) and 近(x["v"]["缩放y"], 1) and near0(x["v"]["左"]) and near0(x["v"]["上"]), x
    assert x["v"]["宽"] == 800 and x["v"]["高"] == 600 and x["画布"] == [800, 600], x
    # 适配宽：1000/800 = 1.25；内容高 750；上 = (800-750)/2 = 25
    x = d[("适配宽", 1000, 1, None)]
    assert 近(x["v"]["缩放"], 1.25) and 近(x["v"]["缩放y"], 1.25), x
    assert near0(x["v"]["左"]) and 近(x["v"]["上"], 25), x
    # 适配高：800/600 = 4/3；内容宽 1066.67；左 = (1000-1066.67)/2 = -33.33
    x = d[("适配高", 1000, 1, None)]
    assert 近(x["v"]["缩放"], 800 / 600) and 近(x["v"]["缩放y"], 800 / 600), x
    assert 近(x["v"]["左"], (1000 - 800 * 800 / 600) / 2) and near0(x["v"]["上"]), x
    # 裁切：max(1000/800, 800/600) = 4/3；左 -33.33 上 0
    x = d[("裁切", 1000, 1, None)]
    assert 近(x["v"]["缩放"], 4 / 3) and 近(x["v"]["左"], (1000 - 800 * 4 / 3) / 2) and near0(x["v"]["上"]), x
    # 拉伸：x 1.25 / y 4/3
    x = d[("拉伸", 1000, 1, None)]
    assert 近(x["v"]["缩放"], 1.25) and 近(x["v"]["缩放y"], 800 / 600), x
    assert near0(x["v"]["左"]) and near0(x["v"]["上"]), x
    # 像素比上限 2：dpr 3 → 画布 2000×1600；视图缩放不变
    x = d[("裁切", 1000, 3, 2)]
    assert x["画布"] == [2000, 1600], x
    assert 近(x["v"]["缩放"], 4 / 3), x
    # dpr 2：画布 2000×1600
    x = d[("适配高", 1000, 2, None)]
    assert x["画布"] == [2000, 1600], x


def near0(v):
    return abs(v) < 1e-9


@需要node
@需要wasm
def test_像素夹具_两种屏宽与黑边裁剪(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { doc, 主页 } = 造环境(600, 800, 1);
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  function 场景(w, h) {
    主页.clientWidth = w; 主页.clientHeight = h;
    const 源 = `导入 图形
图形.准备({"宽": 800, "高": 600, "适配": "适配宽", "边": "#00ff00"})
图形.清屏("#102030")
图形.矩形(100, 100, 200, 100, {"填充": "#ff0000"})
令 红 = 图形.取像素(200, 150)
令 底 = 图形.取像素(10, 10)
令 边 = 图形.取像素(10, -1)
令 外 = 图形.取像素(350, 150)
打印(红[0], 红[1], 红[2], 底[0], 底[1], 底[2], 边[0], 边[1], 边[2], 外[0], 外[1], 外[2])
`;
    const r = j.run(源);
    return r.ok ? r.stdout.trim() : ("ERR " + JSON.stringify(r.error));
  }
  const a = 场景(1000, 800);   // 适配宽：上 = 25，无黑边处 (10,0) → 边
  const b = 场景(600, 800);    // 适配宽：缩放 0.75，上 = 175 → (10,0) 也在黑边里
  收({ ok: true, a, b });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    for k in ("a", "b"):
        assert not 结果[k].startswith("ERR"), 结果
        行 = 结果[k].split()
        assert 行[:3] == ["255", "0", "0"], 结果[k]        # (200,150) 红
        assert 行[3:6] == ["16", "32", "48"], 结果[k]      # (10,10) 背景 #102030
        assert 行[6:9] == ["0", "255", "0"], 结果[k]       # (10,0) 黑边「边」色 #00ff00
        assert 行[9:12] == ["16", "32", "48"], 结果[k]     # 矩形外背景


@需要node
@需要wasm
def test_镜头层次与坐标换算_裁剪(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { doc } = 造环境(800, 600, 1);
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  const 源 = `导入 图形
图形.准备({"宽": 800, "高": 600})
图形.设镜头({"x": 10, "y": 20, "宽": 200, "高": 100, "缩放": 2, "左": 50, "上": 30})
令 镜 = 图形.镜头()
打印("镜", 镜["x"], 镜["y"], 镜["宽"], 镜["高"], 镜["缩放"], 镜["左"], 镜["上"])
令 s1 = 图形.世界到屏幕(110, 70)
令 w1 = 图形.屏幕到世界(250, 130)
打印("换算", s1["x"], s1["y"], w1["x"], w1["y"])
图形.清屏("#000")
图形.层次("世界")
图形.矩形(10, 20, 40, 20, {"填充": "#ff0000"})
令 a = 图形.取像素(60, 40)
令 b = 图形.取像素(40, 40)
图形.层次("屏幕")
图形.矩形(0, 0, 10, 10, {"填充": "#00ff00"})
令 c = 图形.取像素(5, 5)
打印("层", a[0], a[1], b[0], b[1], c[0], c[1])
图形.设镜头({"x": 0, "y": 0, "宽": 200, "高": 100, "缩放": 1})
图形.镜头跟随({"x": 500, "y": 500}, {"夹在": [0, 0, 100, 50]})
令 镜2 = 图形.镜头()
打印("跟", 镜2["x"], 镜2["y"])
图形.设镜头({"x": 0, "y": 0, "宽": 200, "高": 100, "缩放": 1})
图形.镜头跟随([40, 30])
令 镜3 = 图形.镜头()
打印("跟2", 镜3["x"], 镜3["y"])
图形.清屏("#000")
图形.层次("屏幕")
图形.设裁剪({"x": 100, "y": 100, "宽": 50, "高": 50})
图形.矩形(90, 90, 100, 100, {"填充": "#ff0000"})
图形.清裁剪()
令 p1 = 图形.取像素(110, 110)
令 p2 = 图形.取像素(90, 90)
图形.裁剪([200, 200, 20, 20])
图形.矩形(190, 190, 100, 100, {"填充": "#ff0000"})
图形.清裁剪()
令 p3 = 图形.取像素(210, 210)
令 p4 = 图形.取像素(190, 190)
打印("裁", p1[0], p2[0], p3[0], p4[0])
`;
  const r = j.run(源);
  收({ ok: r.ok, out: r.stdout, err: r.ok ? null : r.error });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    行 = 结果["out"].strip().splitlines()
    assert 行[0] == "镜 10 20 200 100 2 50 30", 行[0]
    # 世界 (110,70) → (110-10)*2+50=250, (70-20)*2+30=130
    assert 行[1] == "换算 250 130 110 70", 行[1]
    assert 行[2] == "层 255 0 0 0 0 255", 行[2]
    assert 行[3] == "跟 100 50", 行[3]
    assert 行[4] == "跟2 -60 -20", 行[4]
    # 裁剪：里面红、外面黑；列表形式也生效
    assert 行[5] == "裁 255 0 255 0", 行[5]


@需要node
@需要wasm
def test_贴图离屏句柄与画子图缩放(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { doc } = 造环境(400, 300, 1);
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  const 源 = `导入 图形
图形.准备({"宽": 400, "高": 300})
令 层 = 图形.离屏(40, 20)
图形.用画布(层)
图形.清屏("#0000ff")
图形.矩形(0, 0, 10, 20, {"填充": "#ff0000"})
图形.用画布(空)
令 o1 = 图形.离屏像素(层, 5, 5)
令 o2 = 图形.离屏像素(层, 15, 5)
打印("离屏", o1[0], o1[1], o1[2], o2[0], o2[1], o2[2])
图形.清屏("#000000")
图形.贴图(层, {"x": 0, "y": 0, "宽": 20, "高": 20}, {"x": 50, "y": 60, "宽": 40, "高": 40})
令 t1 = 图形.取像素(60, 70)
令 t2 = 图形.取像素(80, 70)
打印("贴图", t1[0], t1[1], t1[2], t2[0], t2[1], t2[2])
图形.贴到(层, 100, 10, {"缩放": 2})
令 u1 = 图形.取像素(105, 15)
令 u2 = 图形.取像素(120, 15)
打印("贴到", u1[0], u1[1], u1[2], u2[0], u2[1], u2[2])
图形.画子图(层, 0, 0, 10, 20, 200, 10, 20, 40)
令 v1 = 图形.取像素(205, 15)
令 v2 = 图形.取像素(215, 15)
打印("子图", v1[0], v1[1], v1[2], v2[0], v2[1], v2[2])
图形.清屏("#000000")
图形.贴图(层, 空, {"x": 10, "y": 10, "宽": 40, "高": 20})
令 w1 = 图形.取像素(15, 15)
令 w2 = 图形.取像素(45, 15)
打印("整张", w1[0], w1[1], w1[2], w2[0], w2[1], w2[2])
尝试：
    图形.贴图(999, 空, {"x": 0, "y": 0, "宽": 5, "高": 5})
捕获 异常 为 e：
    打印("错", e.消息)
`;
  const r = j.run(源);
  收({ ok: r.ok, out: r.stdout, err: r.ok ? null : r.error });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    行 = 结果["out"].strip().splitlines()
    assert 行[0] == "离屏 255 0 0 0 0 255", 行[0]
    assert 行[1] == "贴图 255 0 0 0 0 255", 行[1]
    # 贴到 缩放 2：100,10 起 80×40；105,15 红；120,15 → 源 x=10 蓝
    assert 行[2] == "贴到 255 0 0 0 0 255", 行[2]
    # 画子图 收离屏句柄：源 0..10 全红 → 目标 20 宽都红
    assert 行[3] == "子图 255 0 0 255 0 0", 行[3]
    assert 行[4] == "整张 255 0 0 0 0 255", 行[4]
    assert "没有句柄为 999" in 行[5], 行[5]


@需要node
@需要wasm
def test_锚点_设帧率_截图(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { doc } = 造环境(1344, 622, 1);
  globalThis.setPreferredFramesPerSecond = function (n) { globalThis.__帧率 = n; };
  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  const 源 = `导入 图形
导入 编码
图形.准备({"宽": 1344, "高": 622})
打印("锚", 图形.居中(800), 图形.右缘(10))
令 栏 = 图形.分栏(3)
打印("栏", 栏["列数"], 栏["列宽"], 栏["列们"][0]["x"], 栏["列们"][1]["x"], 栏["列们"][2]["x"])
令 栏2 = 图形.分栏(4, 10, 20)
打印("栏2", 栏2["列宽"], 栏2["列们"][0]["x"], 栏2["列们"][3]["x"])
打印("帧率", 图形.设帧率(30))
图形.准备({"宽": 16, "高": 12})
图形.清屏("#112233")
图形.矩形(2, 2, 6, 4, {"填充": "#ff0000"})
令 png = 图形.截图()
打印("png", 类型(png), 长度(png) > 8)
打印("b64", 编码.base64编码(png))
尝试：
    图形.准备({"宽": 100, "高": 100, "适配": "不认识"})
捕获 异常 为 e：
    打印("错1", e.类型)
尝试：
    图形.准备({"宽": 100, "高": 100, "像素比": 0})
捕获 异常 为 e：
    打印("错2", e.类型)
尝试：
    图形.层次("天上")
捕获 异常 为 e：
    打印("错3", e.类型)
尝试：
    图形.设帧率(0)
捕获 异常 为 e：
    打印("错4", e.类型)
`;
  const r = j.run(源);
  收({ ok: r.ok, out: r.stdout, err: r.ok ? null : r.error, 帧率: globalThis.__帧率 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    行 = 结果["out"].strip().splitlines()
    assert 行[0] == "锚 272.0 1334.0", 行[0]
    assert 行[1] == "栏 3 448.0 0.0 448.0 896.0", 行[1]
    # 分栏(4,10,20): 可用=1344-40-30=1274, 列宽=318.5, x=20 + i*328.5 → 20,348.5,677,1005.5
    assert 行[2] == "栏2 318.5 20.0 1005.5", 行[2]
    assert 行[3] == "帧率 真", 行[3]
    assert 结果["帧率"] == 30, 结果
    assert 行[4] == "png 字节 真", 行[4]
    import base64, hashlib
    png = base64.b64decode(行[5].split(" ", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 20, png[:20]
    文件 = tmp_path / "截图_308.png"
    文件.write_bytes(png)
    r = subprocess.run([str(rust_exe_path()), "--png信息", str(文件)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    info = json.loads(r.stdout)
    assert (info["宽"], info["高"]) == (16, 12), info
    期望 = bytearray()
    for y in range(12):
        for x in range(16):
            期望 += bytes([255, 0, 0, 255]) if (2 <= x < 8 and 2 <= y < 6) else bytes([17, 34, 51, 255])
    assert info["rgba_sha256"] == hashlib.sha256(bytes(期望)).hexdigest(), info
    assert 行[6] == "错1 值错误", 行[6]
    assert 行[7] == "错2 值错误", 行[7]
    assert 行[8] == "错3 值错误", 行[8]
    assert 行[9] == "错4 值错误", 行[9]


# ---------------------------------------------------------------------------
# 三、微信版《深牢余烬》：删掉移植补丁、冒烟通过
# ---------------------------------------------------------------------------

微信游戏 = Path(r"D:\code\微信小游戏\深牢余烬")
#: 外部项目联动判据默认不跑（语言测试与维护中的项目解耦）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"


@pytest.mark.skipif(not (外部开关 and 微信游戏.is_dir()) or shutil.which("node") is None,
                    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有微信小游戏工程与 node 才跑）")
def test_微信版深牢余烬_显示适配走标准API且冒烟通过():
    for 文件, 忌 in [
        ("game/深牢余烬_游戏.jsh", ["世开(", "世关(", "贴镜(", "令 放大", "令 画面倍", "物理宽", "物理高"]),
    ]:
        s = (微信游戏 / 文件).read_text(encoding="utf-8")
        for 词 in 忌:
            assert 词 not in s, f"{文件} 里还残留 M308 前的移植补丁：{词}"
    源 = (微信游戏 / "game" / "深牢余烬_游戏.jsh").read_text(encoding="utf-8")
    for 标 in ("图形.设镜头(", "图形.镜头跟随(", '图形.层次("世界")', '图形.层次("屏幕")',
               '"适配": "裁切"', "图形.设帧率("):
        assert 标 in 源, f"游戏源码里没有 {标}"
    适 = (Path(__file__).resolve().parents[1] / "templates" / "minigame" / "host" / "adapter.js").read_text(encoding="utf-8")
    assert "function 叠层" in 适 and "引擎.视图()" in 适 and "屏幕尺寸" in 适
    包 = sorted((微信游戏 / "发布").glob("*微信小游戏"), key=lambda p: p.stat().st_mtime, reverse=True)
    assert 包, "缺微信打包产物"
    r = subprocess.run(["node", "tools/冒烟_微信.js", str(包[0])], cwd=str(微信游戏),
                       capture_output=True, timeout=300)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2500:]
    assert "通过 " in 出 and "失败 0" in 出, 出[-1500:]
