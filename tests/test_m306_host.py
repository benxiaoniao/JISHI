# -*- coding: utf-8 -*-
"""M306 · 宿主契约、环境与能力、wasm 装载注入、帧循环健壮。

## 这一站验什么

1. **跨宿主口径**：`宿主.接入` / `宿主.能力()` / `环境()` 三值 / `资源.读文本/读字节`
   / `系统.当("错误")` / `图形.帧统计` 零值 —— Python 与 Rust 输出逐字相同；
2. **Node 桩主验收**（无 `document/image/AudioContext/localStorage`、`globalThis.fetch`
   故意设 undefined）：
   - 只 `宿主.接入(四个基石后端)` + `JishiWasm.load(引擎, {fetch: 自备, loader: 自备})`
     就能跑「取源码、读图、出声、读写存档」；
   - `环境() == "小游戏"`、`宿主.能力()` 与接入配置逐键相符、`globalThis.fetch` 始终 undefined；
3. **`JishiWasm.load` 注入**：`opts.fetch` 真用于取 wasm；`opts.loader(路径, 导入对象)`
   接管实例化（不再碰 fetch / WebAssembly.instantiate）；
4. **JS 宿主对象**：`opts.host` 的四类工厂（取画布 / 建画布 / 建图片 / 建上下文 / 取存储 / 资源）
   + `宿主.接入({"图形": 真, …})` 真走；`图形.读图(字节)` 包成 `data:image/png;base64,…`；
   音频上下文缺 `state` 视为可播；错误文案带平台名；
5. **帧循环健壮**：`图形.帧统计()` 空样本给零值且下一帧继续；`系统.当("错误")` 收到
   `{类型, 信息, 完整}`、只收一次、原错误仍进 `图形.帧错误()`（不吞错）。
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

需要node = pytest.mark.skipif(shutil.which("node") is None, reason="没有 node")
需要wasm = pytest.mark.skipif(
    not WASM.is_file() or not (ROOT / "rust" / "target" / "release" /
                               ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")).is_file(),
    reason="没构建 wasm / jishi-rs（先 cargo build --release；python tools/build_wasm.py）")


# ---------------------------------------------------------------------------
# 一、跨宿主（Python / Rust）口径
# ---------------------------------------------------------------------------

def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    p = tmp_path / f"程序_{os.getpid()}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    if 引擎 == "Rust":
        命令 = [str(rust_exe_path()), str(p)]
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True,
                       timeout=120, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def _两宿主(源: str, tmp_path: Path) -> str:
    出 = {}
    for 名 in ("Python", "Rust"):
        出[名] = _跑(源, tmp_path, 名)
    assert 出["Python"] == 出["Rust"], (
        f"两宿主输出不一致：\n--- Python ---\n{出['Python']}\n--- Rust ---\n{出['Rust']}")
    return 出["Python"]


def test_宿主接入与能力_两宿主逐字相同(tmp_path):
    源 = '''导入 宿主

打印(环境(), 宿主.能力()["平台"], 宿主.能力()["触摸"], 宿主.能力()["音频"])
宿主.接入({"平台": "小游戏", "能力": {"触摸": 真, "键盘": 假, "音频": "tt",
    "存储": "tt", "屏幕": "横屏", "像素比": 3, "震动": 假}})
打印(环境())
令 c = 宿主.能力()
打印(c["平台"], c["触摸"], c["键盘"], c["鼠标"], c["音频"], c["存储"], c["屏幕"], c["像素比"], c["震动"])
令 键们 = []
遍历 k 在 c.键()：
    键们.追加(k)
打印(键们)
宿主.接入({"平台": "命令行"})
打印(环境(), 宿主.能力()["触摸"], 宿主.能力()["音频"])
宿主.接入({"能力": {"触摸": 真}})
打印(环境(), 宿主.能力()["触摸"])
'''
    出 = _两宿主(源, tmp_path)
    assert 出.splitlines()[0] == "命令行 命令行 假 假", 出
    assert 出.splitlines()[1] == "小游戏", 出
    assert 出.splitlines()[2] == "小游戏 真 假 假 tt tt 横屏 3 假", 出
    assert 出.splitlines()[3] == "['平台', '触摸', '键盘', '鼠标', '音频', '存储', '屏幕', '像素比', '震动']", 出
    # 改平台不丢已给的 能力 覆写（只有显式给的新值才覆盖）
    assert 出.splitlines()[4] == "命令行 真 tt", 出
    assert 出.splitlines()[5] == "命令行 真", 出


def test_宿主接入校验报错_两宿主逐字相同(tmp_path):
    用例 = [
        '宿主.接入(123)',
        '宿主.接入({"平台": 1})',
        '宿主.接入({"平台": "不认识"})',
        '宿主.接入({"没有这一项": 1})',
        '宿主.接入({"能力": 1})',
        '宿主.接入({"能力": {1: 真}})',
        '宿主.接入({"能力": {"触摸": [1]}})',
        '宿主.接入({"图形": 123})',
        '宿主.接入({"图形": "不认识的后端"})',
        '宿主.接入({"图形": {"准备": 1}})',
        '宿主.接入({"声音": {"载入": "不是函数"}})',
    ]
    for i, 句 in enumerate(用例):
        源 = f'导入 宿主\n尝试：\n    {句}\n捕获 异常 为 e：\n    打印(e.消息)\n'
        出 = _两宿主(源, tmp_path)
        assert "「宿主.接入」" in 出, f"`{句}` 没报预期中文错：{出[:200]}"


def test_资源读文本与字节_两宿主逐字相同(tmp_path):
    素材 = tmp_path / "数据.txt"
    素材.write_text("甲\n乙", encoding="utf-8", newline="\n")
    二进 = tmp_path / "二进制.bin"
    二进.write_bytes(bytes([0, 1, 255, 65]))
    源 = f'''导入 资源
打印(资源.读文本({json.dumps(str(素材), ensure_ascii=False)}))
令 b = 资源.读字节({json.dumps(str(二进), ensure_ascii=False)})
打印(类型(b), 长度(b), b[0], b[2])
尝试：
    资源.读文本({json.dumps(str(二进), ensure_ascii=False)})
捕获 异常 为 e：
    打印(e.类型)
尝试：
    资源.读文本(123)
捕获 异常 为 e：
    打印(e.类型)
尝试：
    资源.读字节({json.dumps(str(tmp_path / "没有这个文件.bin"), ensure_ascii=False)})
捕获 异常 为 e：
    打印(e.类型)
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    assert 行[0] == "甲" and 行[1] == "乙", 出
    assert 行[2] == "字节 4 0 255", 出
    assert 行[3] == "文件错误", 出
    assert 行[4] == "类型错误", 出
    assert 行[5] == "文件错误", 出


def test_帧统计空样本零值_两宿主逐字相同(tmp_path):
    源 = '''导入 图形
令 s = 图形.帧统计()
打印(s["帧数"], s["平均"], s["最小"], s["最大"], s["p95"], s["卡顿"])
令 桶数 = []
遍历 b 在 s["桶们"]：
    桶数.追加(b["数"])
打印(桶数)
令 s2 = 图形.帧统计(20)
打印(s2["阈值"])
尝试：
    图形.帧统计(0)
捕获 异常 为 e：
    打印(e.类型)
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    assert 行[0] == "0 0.0 0.0 0.0 0.0 0", 出
    assert 行[1] == "[0, 0, 0, 0, 0, 0]", 出
    assert 行[2] == "20.0", 出
    assert 行[3] == "值错误", 出


def test_系统当错误_参数校验_两宿主逐字相同(tmp_path):
    源 = '''导入 系统
函数 钩(错)：
    空
打印(系统.当("错误", 钩))
尝试：
    系统.当("不认识", 钩)
捕获 异常 为 e：
    打印(e.消息)
尝试：
    系统.当(1, 钩)
捕获 异常 为 e：
    打印(e.消息)
尝试：
    系统.当("错误", 1)
捕获 异常 为 e：
    打印(e.消息)
'''
    出 = _两宿主(源, tmp_path)
    assert "真" in 出 and "现在只有：错误" in 出 and "「事件」要文本" in 出 and "「函数」要函数" in 出, 出


# ---------------------------------------------------------------------------
# 二、Node 桩（wasm）：load 注入 / 宿主接入 / JS 宿主对象 / 帧循环
# ---------------------------------------------------------------------------

_桩头 = r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const WASM = process.argv[3];
const BYTES = fs.readFileSync(WASM);
// 🔴 故意清空全局对象：宿主层只要偷偷碰一个就会当场炸
globalThis.fetch = undefined;
globalThis.document = undefined;
globalThis.Image = undefined;
globalThis.AudioContext = undefined;
globalThis.localStorage = undefined;
'''


def _跑js(tmp_path: Path, js: str) -> dict:
    d = tmp_path
    p = d / f"m306_{os.getpid()}.js"
    p.write_text(_桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=120, cwd=str(d))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_wasm装载_opts_fetch取wasm_不碰全局fetch(tmp_path):
    """B-1 真 bug：`load(path, {fetch})` 以前走全局 fetch（给了注入也等于没给）。"""
    结果 = _跑js(tmp_path, r'''
(async () => {
  let 调了 = [];
  const 自备 = (p) => {
    调了.push(String(p));
    return Promise.resolve({ ok: true, arrayBuffer: () => Promise.resolve(BYTES) });
  };
  const j = await JishiWasm.load("engine/jishi_wasm.wasm", { fetch: 自备, doc: null });
  const r = j.run('打印(环境())');
  console.log(JSON.stringify({ ok: r.ok, out: r.stdout, 调了 }));
})().catch(e => { console.error(e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["调了"] == ["engine/jishi_wasm.wasm"], 结果
    assert 结果["out"].strip() == "页面", 结果


@需要node
@需要wasm
def test_wasm装载_opts_loader接管实例化(tmp_path):
    """`opts.loader(路径, 导入对象)` 直接接管（小游戏的 WXWebAssembly / TTWebAssembly）。"""
    结果 = _跑js(tmp_path, r'''
(async () => {
  let 见到 = null;
  let fetch次 = 0;
  const loader = async (路径, 导入) => {
    见到 = {
      路径: String(路径),
      hasHostCall: !!(导入 && 导入.jishi && typeof 导入.jishi.jishi_host_call === "function"),
      hasNative: !!(导入 && 导入.jishi && typeof 导入.jishi.jishi_native === "function"),
    };
    const r = await WebAssembly.instantiate(BYTES, 导入);
    return r.instance;          // 直接给 Instance 也收
  };
  const j = await JishiWasm.load("engine/jishi_wasm.wasm.br", {
    loader,
    fetch: () => { fetch次 += 1; throw new Error("有 loader 不该调 fetch"); },
    doc: null,
  });
  const r = j.run('打印(1 + 2)');
  console.log(JSON.stringify({ ok: r.ok, out: r.stdout, 见到, fetch次 }));
})().catch(e => { console.error(e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["out"].strip() == "3", 结果
    assert 结果["见到"] == {
        "路径": "engine/jishi_wasm.wasm.br", "hasHostCall": True, "hasNative": True,
    }, 结果
    assert 结果["fetch次"] == 0, 结果


_主验收源 = r'''
导入 宿主
导入 图形
导入 声音
导入 存档
导入 资源
导入 编码
导入 json

令 记录 = []

函数 图准备(配置)：
    记录.追加("图形.准备:" + 文本(配置["宽"]) + "x" + 文本(配置["高"]))
    返回 {"宽": 配置["宽"], "高": 配置["高"]}

函数 图清屏(颜色)：
    记录.追加("图形.清屏:" + 颜色)

函数 图矩形(x, y, 宽, 高, 样式)：
    记录.追加("图形.矩形:" + 文本(x) + "," + 文本(y) + "," + 文本(宽) + "," + 文本(高))

函数 图文本(内容, x, y, 样式)：
    记录.追加("图形.文本:" + 内容)

函数 图测文本(内容, 样式)：
    返回 {"宽": 长度(内容) * 10, "高": 16}

函数 图读图(源)：
    记录.追加("图形.读图:" + 类型(源))
    返回 7

函数 图画图(句柄, x, y, 选项)：
    记录.追加("图形.画图:" + 文本(句柄) + "@" + 文本(x) + "," + 文本(y))

函数 图取像素(x, y)：
    返回 [10, 20, 30, 255]

函数 音载入(路径)：
    记录.追加("声音.载入:" + 路径)
    返回 1

函数 音播放(句柄, 选项)：
    记录.追加("声音.播放:" + 文本(句柄))
    返回 真

函数 音在放(句柄)：
    返回 真

令 存档表 = {}
函数 存存(名, 值)：
    存档表[名] = 值
    记录.追加("存档.存:" + 名)
    返回 真

函数 存读(名, 默认)：
    如果 名 在 存档表：
        令 v = 存档表[名]
        如果 v == 空：
            返回 默认
        返回 v
    返回 默认

函数 存删(名)：
    存档表[名] = 空
    返回 真

函数 存槽们()：
    返回 存档表.键()

函数 资源读文本(路径)：
    返回 "源码内容:" + 路径

函数 资源读字节(路径)：
    返回 编码.十六进制解码("616263")

宿主.接入({
    "平台": "小游戏",
    "能力": {"触摸": 真, "键盘": 假, "鼠标": 假, "音频": "tt", "存储": "tt",
             "屏幕": "横屏", "像素比": 3},
    "图形": {"准备": 图准备, "清屏": 图清屏, "矩形": 图矩形, "文本": 图文本,
             "测文本": 图测文本, "读图": 图读图, "画图": 图画图, "取像素": 图取像素},
    "声音": {"载入": 音载入, "播放": 音播放, "在放": 音在放},
    "存档": {"存": 存存, "读": 存读, "删": 存删, "槽们": 存槽们},
    "资源": {"读文本": 资源读文本, "读字节": 资源读字节}
})

打印(环境())
令 c = 宿主.能力()
打印(json.转文本({"平台": c["平台"], "触摸": c["触摸"], "键盘": c["键盘"],
    "音频": c["音频"], "存储": c["存储"], "屏幕": c["屏幕"], "像素比": c["像素比"]}))

图形.准备({"宽": 320, "高": 240})
打印("尺寸", 整数(图形.宽度()), 整数(图形.高度()))
令 图 = 图形.读图(编码.十六进制解码("89504E470D0A1A0A"))
图形.画图(图, 10, 20, 空)
图形.清屏("#102030")
图形.矩形(1, 2, 30, 40, {"填充": "#fff"})
图形.文本("你好", 5, 6, 空)
打印("测文本", 图形.测文本("你好", 空)["宽"])
打印("像素", 图形.取像素(1, 2))

令 音 = 声音.载入("音效/确认.wav")
打印("播放", 声音.播放(音, 空), "在放", 声音.在放(音))

存档.存("进度", {"关": 3})
打印("关卡", 存档.读("进度", 空)["关"])
打印("默认", 存档.读("没存过", "默认值"))
打印("槽", 存档.槽们())
存档.删("进度")
打印("删后", 存档.读("进度", "已删"))

打印("源码", 资源.读文本("游戏.jsh"))
打印("字节", 资源.读字节("素材/a.bin"))
打印("记录", json.转文本(记录))
'''


@需要node
@需要wasm
def test_宿主接入四个基石后端_主验收(tmp_path):
    """无 DOM / 无全局 fetch：`宿主.接入` 四后端 + `load(…, {loader, fetch})` 全通。"""
    源字面 = json.dumps(_主验收源, ensure_ascii=False)
    结果 = _跑js(tmp_path, r'''
(async () => {
  let loader调 = 0, fetch调 = 0;
  const j = await JishiWasm.load("engine/jishi_wasm.wasm", {
    loader: async (路径, 导入) => {
      loader调 += 1;
      return WebAssembly.instantiate(BYTES, 导入);   // 返回 {module, instance}
    },
    fetch: () => { fetch调 += 1; throw new Error("有 loader 不该调 fetch"); },
    doc: null, store: null, raf: null,
  });
  const r = j.run(源);
  console.log(JSON.stringify({
    ok: r.ok, out: r.stdout, err: r.ok ? null : r.error,
    loader调, fetch调,
    全局fetch: typeof globalThis.fetch,
    全局document: typeof globalThis.document,
  }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
'''.replace("const j = await JishiWasm.load", "const 源 = " + 源字面 + ";\n  const j = await JishiWasm.load"))
    assert 结果["ok"], 结果
    assert 结果["loader调"] == 1 and 结果["fetch调"] == 0, 结果
    assert 结果["全局fetch"] == "undefined" and 结果["全局document"] == "undefined", 结果
    行 = 结果["out"].splitlines()
    assert 行[0] == "小游戏", 行[:4]
    能力 = json.loads(行[1])
    assert 能力 == {"平台": "小游戏", "触摸": True, "键盘": False, "音频": "tt",
                  "存储": "tt", "屏幕": "横屏", "像素比": 3}, 能力
    assert 行[2] == "尺寸 320 240", 行
    assert 行[3] == "测文本 20", 行
    assert 行[4] == "像素 [10, 20, 30, 255]", 行
    assert 行[5] == "播放 真 在放 真", 行
    assert 行[6] == "关卡 3", 行
    assert 行[7] == "默认 默认值", 行
    assert 行[8] == "槽 ['进度']", 行
    assert 行[9] == "删后 已删", 行
    assert 行[10] == "源码 源码内容:游戏.jsh", 行
    assert 行[11] == "字节 字节(61 62 63)", 行
    记录 = json.loads(行[12].split(" ", 1)[1])
    assert 记录 == [
        "图形.准备:320x240", "图形.读图:字节", "图形.画图:7@10,20", "图形.清屏:#102030",
        "图形.矩形:1,2,30,40", "图形.文本:你好", "声音.载入:音效/确认.wav",
        "声音.播放:1", "存档.存:进度",
    ], 记录


# ---------------------------------------------------------------------------
# 三、JS 宿主对象（`opts.host` 四类工厂）
# ---------------------------------------------------------------------------

_宿主对象js = r'''
(async () => {
  const mem = {};
  const calls = [];
  const store = {
    getItem: k => (k in mem ? mem[k] : null),
    setItem: (k, v) => { mem[k] = String(v); },
    removeItem: k => { delete mem[k]; },
  };
  function ctx() {
    return {
      fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "", globalAlpha: 1,
      fillRect(...a) { calls.push(["fillRect", a[0]]); },
      drawImage() { calls.push(["drawImage"]); },
      save() {}, restore() {}, setTransform() {}, translate() {}, rotate() {}, scale() {},
      beginPath() {}, closePath() {}, moveTo() {}, lineTo() {}, fill() {}, stroke() {},
      clearRect() {}, strokeRect() {}, arc() {}, ellipse() {}, fillText() {},
      getImageData() { return { data: [1, 2, 3, 4] }; },
      measureText() { return { width: 12 }; },
    };
  }
  const cv = { width: 320, height: 240, clientWidth: 320, clientHeight: 240,
               style: {}, getContext: () => ctx() };
  let lastImg = null;
  const host = {
    图形: {
      取画布: () => cv,
      建画布: (w, h) => ({ width: w, height: h, getContext: () => ctx() }),
      建图片: () => {
        const im = {
          就绪: false,
          set src(v) { this._src = v; if (this.onload) this.onload(); },
          get src() { return this._src; },
        };
        lastImg = im;
        return im;
      },
    },
    声音: {
      建上下文: () => ({
        // 故意没有 state（微信 / 抖音的 AudioContext 就没有）—— M306 起视为可播
        destination: {}, currentTime: 0,
        createGain: () => ({
          gain: { value: 1, setValueAtTime() {}, linearRampToValueAtTime() {},
                  cancelScheduledValues() {} },
          connect() {},
        }),
        createBufferSource: () => ({
          buffer: null, loop: false, playbackRate: { value: 1 },
          connect() {}, start() { calls.push(["源.start"]); }, stop() {},
        }),
        decodeAudioData(_ab, ok) { ok({ 时长: 1 }); },
      }),
    },
    存档: { 取存储: () => store },
    资源: {
      取: () => new Uint8Array([1, 2, 3, 4]),
      读文本: (p) => "资源:" + p,
      读字节: () => new Uint8Array([65, 66, 67]),
    },
  };
  const j = await JishiWasm.load(BYTES, { host, doc: null, store: null, raf: null });
  const 源1 = `导入 宿主
导入 图形
导入 声音
导入 存档
导入 资源
导入 编码
宿主.接入({"平台": "小游戏", "图形": 真, "声音": 真, "存档": 真, "资源": 真})
图形.准备({"宽": 320, "高": 240})
令 图 = 图形.读图(编码.十六进制解码("89504E470D0A1A0A"))
图形.画图(图, 10, 20, 空)
令 离 = 图形.离屏(16, 16)
图形.用画布(离)
图形.清屏("#000000")
图形.用画布(空)
打印(图形.取像素(0, 0))
声音.载入("音效/确认.wav")
存档.存("档", {"关": 2})
打印(存档.读("档", 空)["关"])
打印(资源.读文本("剧情.txt"))
打印(资源.读字节("素材/x.bin"))
`;
  const r1 = j.run(源1);
  await new Promise(r => setTimeout(r, 30));
  const r2 = j.run('导入 声音\n打印("播放", 声音.播放(1, 空), "在放", 声音.在放(1))\n');
  // 错误文案带平台名：没有 DOM 又没有换成 JS 宿主对象（启用被清空）
  const r3 = j.run('导入 宿主\n导入 图形\n宿主.接入({"平台": "小游戏"})\n图形.准备()\n');
  console.log(JSON.stringify({
    r1: { ok: r1.ok, out: r1.stdout, err: r1.ok ? null : r1.error },
    r2: { ok: r2.ok, out: r2.stdout, err: r2.ok ? null : r2.error },
    r3: { ok: r3.ok, err: r3.ok ? null : r3.error },
    imgSrc: lastImg ? lastImg._src : null,
    calls, mem,
  }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
'''


@需要node
@需要wasm
def test_JS宿主对象_读图字节与音频缺state(tmp_path):
    结果 = _跑js(tmp_path, _宿主对象js)
    assert 结果["r1"]["ok"], 结果["r1"]
    行 = 结果["r1"]["out"].splitlines()
    assert 行[0] == "[1, 2, 3, 4]", 行
    assert 行[1] == "2", 行
    assert 行[2] == "资源:剧情.txt", 行
    assert 行[3] == "字节(41 42 43)", 行
    # 字节读图 → data URL 交给 建图片() 返回的图片对象（微信认这个）
    assert 结果["imgSrc"] and 结果["imgSrc"].startswith("data:image/png;base64,"), 结果["imgSrc"]
    assert any(c[0] == "drawImage" for c in 结果["calls"]), 结果["calls"]
    # 音频上下文没有 state ⇒ 视为可播（原来永远静默）
    assert 结果["r2"]["ok"], 结果["r2"]
    assert 结果["r2"]["out"].strip() == "播放 真 在放 真", 结果["r2"]["out"]
    assert any(c[0] == "源.start" for c in 结果["calls"]), 结果["calls"]
    # 存档走注入的存储对象（localStorage 语义，带 版本/值 包）
    assert "基石存档/档" in 结果["mem"], 结果["mem"]
    包 = json.loads(结果["mem"]["基石存档/档"])
    assert 包 == {"版本": 1, "值": {"关": 2}}, 包
    # 错误文案带平台名
    assert not 结果["r3"]["ok"], 结果["r3"]
    错文 = 结果["r3"]["err"]["message"]
    assert "平台（小游戏）" in 错文 and "没有 DOM" in 错文, 错文


# ---------------------------------------------------------------------------
# 四、帧循环健壮：空样本零值不终止循环；系统.当("错误") 钩子只收一次
# ---------------------------------------------------------------------------

@需要node
@需要wasm
def test_帧统计空样本不终止帧循环(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const j = await JishiWasm.load(BYTES, { doc: null, store: null, raf: () => 0 });
  const 源 = `导入 图形
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 s = 图形.帧统计()
    打印("帧", 号, "样本", s["帧数"], "平均", s["平均"], "桶0", s["桶们"][0]["数"])
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) { console.log(JSON.stringify({ ok: false, err: r.error })); return; }
  const 码们 = [], 出们 = [];
  for (let i = 0; i < 4; i++) {
    const f = j.frame(i * 16);
    码们.push(f.code);
    出们.push(f.out || "");
  }
  console.log(JSON.stringify({ ok: true, 码们, 出们, 还在跑: j.framesActive() }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["码们"] == [0, 0, 0, 0], 结果
    assert 结果["还在跑"] is True, 结果
    assert "帧 0 样本 0 平均 0.0 桶0 0" in 结果["出们"][0], 结果["出们"][0]
    assert "帧 1 样本 1" in 结果["出们"][1], 结果["出们"][1]
    assert 结果["出们"][3] == "" or "帧 3" in 结果["出们"][3], 结果["出们"]


@需要node
@需要wasm
def test_系统当错误_钩子只收一次且不吞错(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const mem = {};
  const store = {
    getItem: k => (k in mem ? mem[k] : null),
    setItem: (k, v) => { mem[k] = String(v); },
    removeItem: k => { delete mem[k]; },
  };
  const j = await JishiWasm.load(BYTES, { doc: null, store, raf: () => 0 });
  const 源 = `导入 图形
导入 系统
导入 存档
函数 当错(错)：
    令 旧 = 存档.读("钩子次数", 0)
    存档.存("钩子次数", 旧 + 1)
    存档.存("钩子类型", 错["类型"])
    存档.存("钩子完整", 错["完整"])
函数 开始()：
    空
函数 每帧(号, 间隔)：
    如果 号 == 2：
        令 坏 = 1 / 0
系统.当("错误", 当错)
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) { console.log(JSON.stringify({ ok: false, err: r.error })); return; }
  const 码们 = [];
  let 错帧出 = "";
  for (let i = 0; i < 4; i++) {
    const f = j.frame(i * 16);
    码们.push(f.code);
    if (f.code === 2) 错帧出 = f.out || "";
  }
  // 帧循环停了之后再读 `图形.帧错误()`（新一段源码：最后错误保留）
  const r2 = j.run('导入 图形\n打印(图形.帧错误())\n');
  console.log(JSON.stringify({ ok: true, 码们, 错帧出, mem, r2out: r2.ok ? r2.stdout : r2.error }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["码们"] == [0, 0, 2, 3], 结果
    assert "不能除以零" in 结果["错帧出"], 结果["错帧出"]
    # 钩子只收一次
    次数包 = json.loads(结果["mem"]["基石存档/钩子次数"])
    assert 次数包["值"] == 1, 结果["mem"]
    完整包 = json.loads(结果["mem"]["基石存档/钩子完整"])
    assert "不能除以零" in 完整包["值"], 完整包
    类型包 = json.loads(结果["mem"]["基石存档/钩子类型"])
    assert 类型包["值"] == "除零错误", 类型包
    # 不吞错：图形.帧错误() 仍能读到原错误 JSON（含错误码/消息）
    assert "不能除以零" in 结果["r2out"], 结果["r2out"]


@需要node
@需要wasm
def test_多段源码之间宿主声明会重置(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const j = await JishiWasm.load(BYTES, { doc: null, store: null, raf: () => 0 });
  const r1 = j.run('导入 宿主\n宿主.接入({"平台": "小游戏"})\n打印(环境())\n');
  const r2 = j.run('打印(环境())\n');
  const r3 = j.run('导入 宿主\n打印(宿主.能力()["平台"])\n');
  console.log(JSON.stringify({
    out1: r1.ok ? r1.stdout.trim() : r1.error,
    out2: r2.ok ? r2.stdout.trim() : r2.error,
    out3: r3.ok ? r3.stdout.trim() : r3.error,
  }));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["out1"] == "小游戏", 结果
    assert 结果["out2"] == "页面", 结果
    assert 结果["out3"] == "页面", 结果


def test_文档与模块清单齐全():
    """`docs/宿主契约.md` 在，两个新模块在 `--dump-stdlib` 里，语言卡有说明。"""
    assert (ROOT / "docs" / "宿主契约.md").is_file()
    from oracle.jishi.ai import build_lang_spec
    s = build_lang_spec()
    mods = {m["module"]: [f["name"] for f in m["functions"]] for m in s["stdlib"]}
    assert mods["宿主"] == ["接入", "能力"], mods["宿主"]
    assert mods["资源"] == ["设根", "设分包", "解析", "读文本", "读字节"], mods["资源"]
    assert "当" in mods["系统"], mods["系统"]
    assert len(s["stdlib"]) == 64, len(s["stdlib"])
    # M307：+6 ⇒ 723；M308：+13 ⇒ 736；M309：+11 ⇒ 747；M310：平台 +5 + 系统 +3 ⇒ 755；M311：字体 +1 + 图形 +3 ⇒ 759；M339：窗口 +3 ⇒ 762
    # M344：文本.去空白 + 时间.时间戳毫秒 + 路径.修改时间戳 + 进程.可执行文件 ⇒ 766
    # M373：系统.退出 +1 ⇒ 767；M374：HTTP服务端.文件响应/流响应 +2 ⇒ 769；
    # M375：数据库.能打开 +1、日志 结构化日志 +8 ⇒ 778；M376：文本.切片 +1 ⇒ 779
    assert sum(len(v) for v in mods.values()) == 779
    docs = " ".join(s["module_docs"].get("宿主", []))
    assert "宿主.接入" in docs and "宿主.能力" in docs
    docs2 = " ".join(s["module_docs"].get("资源", []))
    assert "资源.读文本" in docs2
