# -*- coding: utf-8 -*-
"""M307 · 触摸/指针、手势与屏幕文本输入。

## 这一站验什么

1. **跨宿主口径（Python / Rust 命令行）**：`区域` / `手势` 登记 / `当按下` 是纯登记，
   参数校验报错两宿主逐字相同；`触摸点` / `手势(名)` 查询报同一句平台错；
   `震动` 没能力给 `假`、`文本输入` 命令行直接取消；`文本输入` 选项校验。
2. **Node 桩（wasm + 胶水）主验收**：
   - 同帧 down+up 下一次采样 `按过` 为真（边沿留在队列里），再下一帧为假；
   - 滑动过阈值给出方向、按住为真、换向再发边沿、抬手立刻松开；
   - 没滑过阈值抬手是「轻点」（回调解调收 `x/y`），长按到时触发「长按」，`重复` 按间隔发边沿；
   - 多指编号互不串：按着 A 的手指松开不影响按着 B 的手指；
   - 物理画布 2688×1244（1344×622 设计 × 2 倍）喂物理坐标 → 区域命中逐像素正确；
   - `当按下` 回调只在该帧触发一次；`手势(名)` 查询得到当前状态；
   - `震动(毫秒)` 走宿主输入后端；`文本输入` 跨「挂起 → 完成/取消」与同步返回两条路。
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

_无输入 = "这个平台没有键盘 / 手柄：「操控」模块只在网页 / 窗口里有（命令行和 Node 上没有输入设备）。"
_无触摸 = ("这个平台没有触摸屏：「操控」的触摸接口只在页面 / 窗口 / 小游戏里有"
           "（命令行上没有触摸设备）。")


def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    # M345：文件名带源码摘要 —— 并发跑多个用例时不能共用同一个文件
    import hashlib
    签 = hashlib.md5(源.encode("utf-8")).hexdigest()[:8]
    p = tmp_path / f"m307_{引擎}_{os.getpid()}_{签}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    if 引擎 == "Rust":
        命令 = [str(rust_exe_path()), str(p)]
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, timeout=120, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def _两宿主(源: str, tmp_path: Path) -> str:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as 池:      # M345：两宿主并行
        f_py = 池.submit(_跑, 源, tmp_path, "Python")
        f_rs = 池.submit(_跑, 源, tmp_path, "Rust")
        出 = {"Python": f_py.result(), "Rust": f_rs.result()}
    assert 出["Python"] == 出["Rust"], (
        f"两宿主输出不一致：\n--- Python ---\n{出['Python']}\n--- Rust ---\n{出['Rust']}")
    return 出["Python"]


# ---------------------------------------------------------------------------
# 一、跨宿主（Python / Rust）：登记是纯逻辑；校验与平台错逐字相同
# ---------------------------------------------------------------------------

def test_区域与手势登记_两宿主逐字相同(tmp_path):
    源 = '''导入 操控

打印(操控.区域("确认", {"x": 10, "y": 20, "宽": 100, "高": 40}))
打印(操控.区域("圆钮", {"x": 300, "y": 200, "半径": 60}))
打印(操控.区域("确认", {"x": 11, "y": 21, "宽": 101, "高": 41}))
打印(操控.区域("确认", 空))
打印(操控.区域("确认", 空))
打印(操控.手势("滑动", {"阈值": 14, "长按": 300, "重复": 165, "动作": {"上": "上"}}, 函数(a)：空))
打印(操控.手势("按住", {"阈值": 8}))
打印(操控.当按下("确认", 函数(d)：空))
打印(操控.当按下("确认", 空))
打印(操控.当按下("确认", 空))
操控.绑定("左", ["a"])
尝试：
    操控.按过("没绑也没区域的")
捕获 异常 为 e：
    打印(e.消息)
'''
    出 = _两宿主(源, tmp_path).splitlines()
    assert 出[0] == "真" and 出[1] == "真", 出
    assert 出[2] == "真", "同名区域再登记应当成功（覆盖）"
    assert 出[3] == "真" and 出[4] == "假", "删区域：第一次真，再删假（幂等）"
    assert 出[5] == "真" and 出[6] == "真", 出
    assert 出[7] == "真" and 出[8] == "真" and 出[9] == "假", "当按下：登记真、取消真、再取消假"
    assert 出[10] == _无输入, 出[10]


def test_触摸接口参数校验_两宿主逐字相同(tmp_path):
    用例 = [
        '操控.区域(123, {"x": 0, "y": 0, "宽": 1, "高": 1})',
        '操控.区域("  ", {"x": 0, "y": 0, "宽": 1, "高": 1})',
        '操控.区域("甲", 123)',
        '操控.区域("甲", {"y": 0, "宽": 1, "高": 1})',
        '操控.区域("甲", {"x": "0", "y": 0, "宽": 1, "高": 1})',
        '操控.区域("甲", {"x": 0, "y": 0})',
        '操控.区域("甲", {"x": 0, "y": 0, "宽": -1, "高": 1})',
        '操控.区域("甲", {"x": 0, "y": 0, "半径": -5})',
        '操控.手势(1, {})',
        '操控.手势("滑动", 123)',
        '操控.手势("滑动", {"没有这项": 1})',
        '操控.手势("滑动", {"阈值": "大"})',
        '操控.手势("滑动", {"阈值": -1})',
        '操控.手势("滑动", {"长按": -5})',
        '操控.手势("滑动", {"动作": 123})',
        '操控.手势("滑动", {"动作": {"左上": "左"}})',
        '操控.手势("滑动", {"动作": {"上": 1}})',
        '操控.手势("滑动", {"动作": {"上": "  "}})',
        '操控.手势("滑动", {}, 123)',
        '操控.当按下(123, 函数(d)：空)',
        '操控.当按下("确认", 123)',
        '操控.震动("长")',
        '操控.震动(-1)',
        '操控.文本输入(123)',
        '操控.文本输入({"没有这项": 1})',
        '操控.文本输入({"提示": 1})',
        '操控.文本输入({"最多": "十"})',
        '操控.文本输入({"最多": -3})',
    ]
    from concurrent.futures import ThreadPoolExecutor

    def 查一个(项):
        i, 句 = 项
        源 = f'导入 操控\n尝试：\n    {句}\n捕获 异常 为 e：\n    打印(e.类型 + "|" + e.消息)\n'
        出 = _两宿主(源, tmp_path).strip()
        return 句, 出

    with ThreadPoolExecutor(max_workers=4 if (os.cpu_count() or 4) >= 8 else 2) as 池:
        结果们 = list(池.map(查一个, enumerate(用例)))
    for 句, 出 in 结果们:
        assert "|" in 出, f"`{句}` 没抛出：{出[:200]}"
        assert "类型错误" in 出 or "值错误" in 出, f"`{句}` 类型不对：{出[:200]}"


def test_触摸查询命令行报平台错_能力缺给假(tmp_path):
    源 = '''导入 操控

打印(操控.震动(50))
打印(操控.震动(0))
令 a = 操控.文本输入({"提示": "守灯人的名字", "默认": "甲", "最多": 10})
打印(a["完成"], a["取消"], a["文本"])
打印(操控.文本输入())
操控.手势("滑动", {})
尝试：
    操控.触摸点()
捕获 异常 为 e：
    打印(e.消息)
'''
    出 = _两宿主(源, tmp_path).splitlines()
    assert 出[0] == "假" and 出[1] == "假", 出[:3]
    assert 出[2] == "真 真 ", "命令行文本输入：直接取消、文本为空"
    assert 出[3] == "空", 出
    assert 出[4] == _无触摸, 出[4]

    # 读设备（触摸 / 手势查状态）与键位查状态同一条边界
    for 句, 期望 in [
        ('操控.绑定("左", ["a"])\n操控.按过("左")', _无输入),
        ('操控.绑定("左", ["a"])\n操控.按下("左")', _无输入),
        ('操控.绑定("左", ["a"])\n操控.轴("左", "右")', _无输入),
        ('操控.手势("滑动", {})\n操控.手势("滑动")', _无触摸),
    ]:
        行们 = 句.splitlines()
        源2 = ("导入 操控\n" + "\n".join(行们[:-1]) + "\n尝试：\n    " + 行们[-1]
              + "\n捕获 异常 为 e：\n    打印(e.消息)\n")
        出2 = _两宿主(源2, tmp_path).strip()
        assert 出2 == 期望, f"`{句}`：{出2[:200]}"


# ---------------------------------------------------------------------------
# 二、Node 桩（wasm）：触摸序列 / 手势 / 缩放 / 多指 / 震动 / 文本输入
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

function 造画布(w, h) {
  const ctx = {
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "", textBaseline: "",
    globalAlpha: 1, globalCompositeOperation: "source-over",
    save() {}, restore() {}, setTransform() {}, translate() {}, rotate() {}, scale() {},
    fillRect() {}, drawImage() {}, clearRect() {}, strokeRect() {},
    beginPath() {}, closePath() {}, moveTo() {}, lineTo() {}, fill() {}, stroke() {},
    arc() {}, ellipse() {}, fillText() {}, strokeText() {},
    quadraticCurveTo() {}, bezierCurveTo() {},
    getImageData() { return { data: new Uint8ClampedArray(4), width: 1, height: 1 }; },
    measureText(t) { return { width: String(t).length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 }; },
  };
  return { width: w, height: h, style: {}, getContext() { return ctx; } };
}

function 桩引擎(opts) {
  opts = opts || {};
  const cv = 造画布(opts.w || 320, opts.h || 240);
  const host = {
    图形: {
      取画布: () => cv,
      建画布: (w, h) => 造画布(w, h),
      建图片: () => ({ 就绪: false, set src(v) { this._src = v; if (this.onload) this.onload(); }, get src() { return this._src; } }),
    },
  };
  if (opts.输入) host.输入 = opts.输入;
  return JishiWasm.load(BYTES, { host, doc: null, store: null, raf: () => 0 }).then(j => ({ j, cv }));
}

function 跑帧(j, n, 号们) {
  const 出 = [];
  for (let i = 0; i < n; i++) {
    const f = j.frame((号们 ? 号们[i] : i) || 0);
    出.push({ code: f.code, out: f.out || "", err: f.err || null });
  }
  return 出;
}

function 结束(结果) {
  console.log(JSON.stringify(结果));
}
'''


def _跑js(tmp_path: Path, js: str) -> dict:
    p = tmp_path / f"m307_{os.getpid()}.js"
    p.write_text(_桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_同帧按下抬起留下按过边沿_当按下回调(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { j } = await 桩引擎();
  const 源 = `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
操控.区域("按钮", {"x": 10, "y": 20, "宽": 40, "高": 20})
令 回调们 = []
函数 按了(d)：
    回调们.追加(文本(d["名"]) + "@" + 文本(整数(d["x"])) + "," + 文本(整数(d["y"])) + "#" + 文本(d["编号"]))
操控.当按下("按钮", 按了)
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 按过 = 操控.按过("按钮")
    令 按下 = 操控.按下("按钮")
    令 点们 = 操控.触摸点()
    令 串 = ""
    遍历 p 在 点们：
        串 = 串 + p["状态"] + 文本(p["编号"]) + ":" + 文本(整数(p["x"])) + "," + 文本(整数(p["y"])) + ";"
    打印("F" + 文本(号), 按过, 按下, 串, 长度(回调们))
    如果 长度(回调们) > 0：
        打印("C", 回调们[0])
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) return 结束({ ok: false, err: r.error });
  const outs = [];
  outs.push(...跑帧(j, 1, [0]).map(f => f.out));
  // 同一帧里按下 + 抬起（都在下一次采样之前）
  j.触摸开始(7, 30, 30, 100);
  j.触摸结束(7, 30, 30, 110);
  outs.push(...跑帧(j, 2, [16, 32]).map(f => f.out));
  // 点在区域外：不应触发
  j.触摸开始(8, 200, 200, 200);
  j.触摸结束(8, 200, 200, 210);
  outs.push(...跑帧(j, 1, [48]).map(f => f.out));
  // 按住不放两帧：按下为真，按过只在第一帧
  j.触摸开始(9, 25, 25, 300);
  outs.push(...跑帧(j, 2, [64, 80]).map(f => f.out));
  j.触摸结束(9, 25, 25, 400);
  outs.push(...跑帧(j, 1, [96]).map(f => f.out));
  结束({ ok: true, outs });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    出 = 结果["outs"]
    assert 出[0].strip().startswith("F0 假 假"), 出[0]
    # 同帧 down+up：下一次采样 按过 真、按下 假
    第1帧 = 出[1]
    assert "F1 真 假" in 第1帧, 第1帧
    assert "按下7:30,30;抬起7:30,30;" in 第1帧.replace(" ", ""), 第1帧
    assert "C 按钮@30,30#7" in 第1帧, 第1帧
    assert "F2 假 假" in 出[2], 出[2]
    # 区域外不触发
    assert "F3 假 假" in 出[3] and "长度" not in 出[3], 出[3]
    # 按住：第一帧 按过=真 按下=真，第二帧 按过=假 按下=真
    assert "F4 真 真" in 出[4], 出[4]
    assert "F5 假 真" in 出[5], 出[5]
    # 松开
    assert "F6 假 假" in 出[6], 出[6]


@需要node
@需要wasm
def test_滑动手势_方向_换向_轻点_长按_重复(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { j } = await 桩引擎();
  const 源 = `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
令 事件们 = []
令 已印 = [0]
函数 记(g)：
    事件们.追加(g["阶段"] + ":" + g["方向"] + "#" + 文本(g["编号"]) + "@" + 文本(整数(g["x"])) + "," + 文本(整数(g["y"])))
操控.手势("滑动", {"阈值": 14, "长按": 300, "重复": 165, "动作": {"上": "上", "下": "下", "左": "左", "右": "右"}}, 记)
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 q = 操控.手势("滑动")
    打印("F" + 文本(号), 操控.按过("上"), 操控.按下("上"), 操控.按过("右"), 操控.按下("右"), 操控.轴("左", "右"), q["按着"], q["已滑"], q["方向"])
    如果 长度(事件们) > 已印[0]：
        遍历 i 在 范围(已印[0], 长度(事件们))：
            打印("E", 事件们[i])
        已印[0] = 长度(事件们)
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) return 结束({ ok: false, err: r.error });
  const outs = [];
  const step = (t) => { outs.push(...跑帧(j, 1, [t]).map(f => f.out)); };

  // 帧 0：阈值内移动（不动）：按着真、已滑假
  j.触摸开始(1, 100, 100, 1000);
  j.触摸移动(1, 105, 104, 1000);
  step(0);
  // 帧 1：抬手 = 轻点
  j.触摸结束(1, 105, 104, 1010);
  step(16);
  // 帧 2：向上滑过阈值 → 上按过真、上按下真
  j.触摸开始(2, 100, 150, 1100);
  j.触摸移动(2, 100, 130, 1110);
  step(32);
  step(48);                                   // 帧 3：按住中
  // 帧 4：相对起点的 dx 变大 → 换向到右
  j.触摸移动(2, 140, 150, 1150);
  step(64);
  step(80);                                   // 帧 5
  j.触摸结束(2, 140, 150, 1200);
  step(96);                                   // 帧 6：抬手
  // 帧 7..10：长按（不动满 300ms → 一次「长按」，抬手不算轻点）
  j.触摸开始(3, 60, 60, 2000);
  step(112);
  j.触摸移动(3, 60, 60, 2310);
  step(128);
  j.触摸移动(3, 60, 60, 2400);
  step(144);
  j.触摸结束(3, 60, 60, 2450);
  step(160);
  // 帧 11..14：重复（向上滑 → 300ms 后每 165ms 再发一次「上」边沿）
  j.触摸开始(4, 100, 150, 3000);
  j.触摸移动(4, 100, 100, 3010);
  step(176);
  j.触摸移动(4, 100, 100, 3330);
  step(192);
  j.触摸移动(4, 100, 100, 3500);
  step(208);
  j.触摸结束(4, 100, 100, 3510);
  step(224);

  结束({ ok: true, outs });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    出 = [行.strip() for 块 in 结果["outs"] for 行 in 块.splitlines() if 行.strip()]

    def 帧行(帧号: int) -> str:
        hit = [x for x in 出 if x.startswith(f"F{帧号} ")]
        assert hit, f"没有帧 {帧号}：{出[:8]}"
        return hit[0]

    # F 行格式：F<帧号> 上按过 上按下 右按过 右按下 轴 按着 已滑 方向
    assert 帧行(0) == "F0 假 假 假 假 0 真 假", 帧行(0)
    assert "E 轻点:#1@105,104" in 出, 出[:8]
    assert 帧行(1) == "F1 假 假 假 假 0 假 假", 帧行(1)
    assert 帧行(2).startswith("F2 真 真 假 假 0 真 真 上"), 帧行(2)
    assert 帧行(3).startswith("F3 假 真 假 假 0 真 真 上"), 帧行(3)
    assert "E 滑动:上#2@100,130" in 出, 出
    assert 帧行(4).startswith("F4 假 假 真 真 1 真 真 右"), 帧行(4)
    assert "E 换向:右#2@140,150" in 出, 出
    assert 帧行(5).startswith("F5 假 假 假 真 1 真 真 右"), 帧行(5)
    assert 帧行(6).startswith("F6 假 假 假 假 0 假 假"), 帧行(6)
    assert "E 结束:右#2@140,150" in 出, 出
    # 长按：第 8 帧（2310ms）触发一次；之后第 9、10 帧不再触发；抬手不是轻点
    assert 帧行(7).startswith("F7 假 假 假 假 0 真 假"), 帧行(7)
    assert 帧行(8).startswith("F8 假 假 假 假 0 真 假"), 帧行(8)
    assert [x for x in 出 if x.startswith("E 长按:#3")] == ["E 长按:#3@60,60"], [x for x in 出 if "长按" in x]
    assert not any("轻点:#3" in x for x in 出), "长按之后抬手不该再算轻点"
    # 重复：第 11 帧滑上（真）→ 12 帧（3330 ≥ 3010+300）发边沿、13 帧（3500 ≥ 3475）再发一次
    assert 帧行(11).startswith("F11 真 真 假 假 0 真 真 上"), 帧行(11)
    assert 帧行(12).startswith("F12 真 真 假 假 0 真 真 上"), "到 300ms 应发重复边沿：" + 帧行(12)
    assert 帧行(13).startswith("F13 真 真 假 假 0 真 真 上"), "再过 165ms 再发一次：" + 帧行(13)
    assert [x for x in 出 if x.startswith("E 重复:上#4")] == [
        "E 重复:上#4@100,100", "E 重复:上#4@100,100"], [x for x in 出 if "重复" in x]
    assert 帧行(14).startswith("F14 假 假 假 假 0 假 假"), 帧行(14)


@需要node
@需要wasm
def test_多指不串_区域叠加_物理缩放逐像素(tmp_path):
    """2688×1244 物理画布（1344×622 设计 ×2 倍）：喂物理坐标，区域命中按设计坐标算。"""
    结果 = _跑js(tmp_path, r'''
(async () => {
  const 记录震 = [];
  const { j } = await 桩引擎({
    w: 2688, h: 1244,
    // 这里故意不给 换算：让引擎按「物理画布 ÷ 逻辑尺寸」自己算（2688/1344 = 2）
    输入: { 震动: (ms) => { 记录震.push(ms); return ms < 1000; } },
  });
  globalThis.devicePixelRatio = 2;
  const 源 = `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 1344, "高": 622})
操控.区域("整屏", {"x": 0, "y": 0, "宽": 1344, "高": 622})
操控.区域("甲", {"x": 100, "y": 50, "宽": 20, "高": 10})
操控.区域("乙", {"x": 100, "y": 50, "半径": 30})
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 串 = ""
    令 点们 = 操控.触摸点()
    遍历 p 在 点们：
        串 = 串 + p["状态"] + 文本(p["编号"]) + ":" + 文本(整数(p["x"])) + "," + 文本(整数(p["y"])) + ";"
    打印("F" + 文本(号), 操控.按过("甲"), 操控.按下("甲"), 操控.按过("乙"), 操控.按下("乙"), 操控.按过("整屏"), 操控.按下("整屏"), 串)
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) return 结束({ ok: false, err: r.error });
  const outs = [];
  const step = (t) => { outs.push(...跑帧(j, 1, [t]).map(f => f.out)); };
  // 画面准备后画布应是 1344×622 × 2 = 2688×1244
  const 画布尺寸 = [j._画布.width, j._画布.height, j._宽, j._高];

  // 甲 区域设计 (100..120, 50..60) → 物理 (200..240, 100..120)
  // 边界：设计 (100,50) 物理 (200,100) 命中；设计 (99,50) 物理 (198,100) 不命中甲
  step(0);
  j.触摸开始(1, 200, 100, 1000);
  step(16);
  // 第二指按在 乙 圆（中心 100,50 半径 30）里的右侧：设计 (125,50) → 物理 (250,100)
  // ⚠️ 「乙」登记在「甲」后面（更上层）——点在甲范围内也会先命中乙（后登记压上面）；这里先换独立点
  j.触摸结束(1, 200, 100, 1010);
  step(32);
  j.触摸开始(2, 250, 100, 1100);
  step(48);
  // 整屏边界：设计 (1343,621) → 物理 (2686,1242)
  j.触摸开始(3, 2686, 1242, 1200);
  step(64);
  // 画面外：(2688, 1244) 物理 = 设计 1344 → 整屏不命中（宽 0..1344 含端点? 1344 在矩形外：x<=0+1344 为真！）
  // 换成更外面的点：(2690, 1250) → 设计 1345,625 在外
  j.触摸开始(4, 2690, 1250, 1300);
  step(80);
  // 两指同时：松开 2 不影响 3
  j.触摸结束(2, 250, 100, 1400);
  step(96);
  结束({ ok: true, outs, 画布尺寸, 记录震, 震1: j.run("导入 操控\n打印(操控.震动(30), 操控.震动(5000))").stdout });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["画布尺寸"] == [2688, 1244, 1344, 622], 结果["画布尺寸"]
    出 = 结果["outs"]
    def 行(帧):
        hit = [x for x in 出 if x.startswith(f"F{帧} ")]
        assert hit, (帧, 出[:6])
        return hit[0].strip()
    # 字段：甲按过 甲按下 乙按过 乙按下 整屏按过 整屏按下 串
    # 1) 设计 (100,50)：甲 & 乙 都在这一点（后登记的乙压上面）→ 只有乙 被按
    f1 = 行(1)
    assert f1.startswith("F1 假 假 真 真 假 假"), f1
    assert "按下1:100,50;" in f1.replace(" ", ""), f1
    # 2) 设计 (125,50)：只在 乙 圆里
    f3 = 行(3)
    assert f3.startswith("F3 假 假 真 真 假 假"), f3
    assert "按下2:125,50;" in f3.replace(" ", ""), f3
    # 3) 整屏边界设计 (1343,621)：整屏命中；此刻 2 号指还按着 乙
    f4 = 行(4)
    assert f4.startswith("F4 假 假 假 真 真 真"), f4
    assert "按下3:1343,621;" in f4.replace(" ", ""), f4
    # 4) 画布外（物理 2690,1250 → 设计 1345,625）：开始被丢、不进触摸点；整屏还按着
    f5 = 行(5)
    assert f5.startswith("F5 假 假 假 真 假 真"), f5
    assert "按下4:" not in f5.replace(" ", ""), f5
    # 5) 松开 2：整屏的 3 还按着（两指互不串）；触摸点记 抬起2
    f6 = 行(6)
    assert f6.startswith("F6 假 假 假 假 假 真"), f6
    assert "抬起2:125,50;" in f6.replace(" ", ""), f6
    # 震动：宿主后端有 → 真；异段源码 30 真、5000 假（后端返回 false）
    assert 结果["记录震"] == [30, 5000], 结果["记录震"]
    assert 结果["震1"].strip() == "真 假", 结果["震1"]


@需要node
@需要wasm
def test_文本输入_挂起完成取消与宿主同步返回(tmp_path):
    结果2 = _跑js(tmp_path, r'''
(async () => {
  const 请求们 = [];
  let 模式 = "挂起";
  const { j } = await 桩引擎({
    输入: {
      文本输入: (配置, 引擎) => {
        请求们.push(配置);
        if (模式 === "同步") return "直接给的";
        if (模式 === "取消") return null;
        return undefined;
      },
    },
  });
  const 源 = `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
函数 开始()：
    空
函数 每帧(号, 间隔)：
    如果 号 == 0：
        令 r = 操控.文本输入({"提示": "守灯人的名字", "默认": "旧名", "最多": 10})
        打印("S0", r["完成"], r["取消"], r["文本"])
    否则：
        令 r = 操控.文本输入()
        如果 r == 空：
            打印("F" + 文本(号), "空")
        否则如果 r["完成"]：
            打印("F" + 文本(号), "完成", r["取消"], r["文本"])
        否则：
            打印("F" + 文本(号), "等")
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) return 结束({ ok: false, err: r.error });
  const outs = [];
  const 步 = (i) => { const f = j.frame(i); outs.push(f.out || ""); };
  步(0);                 // 发起 → 挂起
  步(16);                // 还在等
  j.完成文本输入("断灯人");
  步(32);                // 完成
  步(48);                // 已被取走 → 空
  // 再次发起：轮 2 靠号==0 不会再走 ⇒ 用第二段源码来测取消与同步
  结束({ ok: true, outs, 请求们 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果2["ok"], 结果2
    assert 结果2["请求们"][0] == {"提示": "守灯人的名字", "默认": "旧名", "最多": 10}, 结果2["请求们"]
    o = 结果2["outs"]
    assert o[0].strip() == "S0 假 假", o[0]
    assert o[1].strip() == "F1 等", o[1]
    assert o[2].strip() == "F2 完成 假 断灯人", o[2]
    assert o[3].strip() == "F3 空", o[3]

    # 取消（括号里：宿主返回 null / 完成时给 null）与同步返回 / 无宿主 DOM 时直接取消
    结果3 = _跑js(tmp_path, r'''
(async () => {
  function 源() {
    return `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
令 已发 = [假]
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 r = 空
    如果 已发[0]：
        r = 操控.文本输入()
    否则：
        已发[0] = 真
        r = 操控.文本输入({"提示": "名", "默认": "", "最多": 5})
    如果 r == 空：
        打印("空")
    否则：
        打印(r["完成"], r["取消"], r["文本"])
图形.运行(开始, 每帧)
`;
  }
  // A. 宿主返回 null → 立即取消
  const a = await 桩引擎({ 输入: { 文本输入: () => null } });
  const ra = a.j.run(源());
  const fa = a.j.frame(0);
  // B. 宿主同步返回文本 → 立即完成
  const b = await 桩引擎({ 输入: { 文本输入: () => "同步名" } });
  const rb = b.j.run(源());
  const fb = b.j.frame(0);
  // C. 宿主挂起，外面调 完成文本输入(null) → 下一帧取消
  const c = await 桩引擎({ 输入: { 文本输入: () => undefined } });
  const rc = c.j.run(源());
  const fc1 = c.j.frame(0);
  c.j.完成文本输入(null);
  const fc2 = c.j.frame(16);
  // D. 没有 输入 后端、doc 也是 null → 直接取消（不挂）
  const d = await 桩引擎({});
  const rd = d.j.run(源());
  const fd = d.j.frame(0);
  结束({
    a: [ra.ok, fa.out], b: [rb.ok, fb.out], c: [rc.ok, fc1.out, fc2.out], d: [rd.ok, fd.out],
  });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果3["a"][0] and 结果3["a"][1].strip() == "真 真", 结果3
    assert 结果3["b"][0] and 结果3["b"][1].strip() == "真 假 同步名", 结果3
    assert 结果3["c"][0] and 结果3["c"][1].strip() == "假 假", 结果3["c"]
    assert 结果3["c"][2].strip() == "真 真", 结果3["c"]
    assert 结果3["d"][0] and 结果3["d"][1].strip() == "真 真", 结果3["d"]


@需要node
@需要wasm
def test_手势查询状态与未登记报错(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const { j } = await 桩引擎();
  const 源 = `导入 操控
导入 图形
导入 宿主
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
操控.手势("滑动", {"阈值": 14})
函数 开始()：
    空
函数 每帧(号, 间隔)：
    令 q = 操控.手势("滑动")
    打印("F" + 文本(号), q["名"], q["按着"], q["已滑"], q["方向"], q["长按"], q["编号"], 整数(q["x"]), 整数(q["y"]))
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  if (!r.ok) return 结束({ ok: false, err: r.error });
  const outs = [];
  outs.push(j.frame(0).out || "");
  j.触摸开始(5, 50, 80, 100);
  outs.push(j.frame(16).out || "");
  j.触摸移动(5, 50, 50, 110);
  outs.push(j.frame(32).out || "");
  j.触摸结束(5, 50, 50, 120);
  outs.push(j.frame(48).out || "");
  // 未登记的手势名查询（新一段源码，查询会报名称错误）
  const r2 = j.run('导入 操控\n操控.手势("没有这个")\n');
  结束({ ok: true, outs, 错: r2.ok ? null : r2.error });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    o = 结果["outs"]
    assert o[0].strip() == "F0 滑动 假 假  假 0 0 0", o[0]
    assert o[1].strip() == "F1 滑动 真 假  假 5 50 80", o[1]
    assert o[2].strip() == "F2 滑动 真 真 上 假 5 50 50", o[2]
    assert o[3].strip() == "F3 滑动 假 假  假 0 0 0", o[3]
    assert 结果["错"] and "还没登记" in 结果["错"]["message"], 结果["错"]


微信小游戏 = Path(r"D://code//微信小游戏//深牢余烬")
#: 外部项目联动判据默认不跑（语言测试与维护中的项目解耦）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"


@pytest.mark.skipif(not (外部开关 and 微信小游戏.is_dir()) or shutil.which("node") is None,
                    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有微信小游戏工程与 node 才跑）")
def test_微信版深牢余烬_触屏走标准API且冒烟通过():
    """M307 验收：删掉 宿主/触屏控件.js，游戏用 操控.区域/手势/文本输入 + 冒烟全绿。"""
    assert not (微信小游戏 / "宿主" / "触屏控件.js").exists(), "触屏控件.js 应已删除"
    源 = (微信小游戏 / "game" / "深牢余烬_游戏.jsh").read_text(encoding="utf-8")
    for 标 in ("操控.区域(", "操控.手势(", "操控.文本输入(", "函数 触控画()"):
        assert 标 in 源, f"游戏源码里没有 {标}"
    assert '浏览器.设值("#名字' not in 源 and '浏览器.取值("#名字' not in 源
    适配 = (Path(__file__).resolve().parents[1] / "templates" / "minigame" / "host" / "adapter.js").read_text(encoding="utf-8")
    assert "const 名输入" not in 适配 and "名确认.value" not in 适配 and "名层" not in 适配
    assert "文本输入: 弹键盘" in 适配 and "换算: function" in 适配
    包 = sorted((微信小游戏 / "发布").glob("*微信小游戏"), key=lambda p: p.stat().st_mtime, reverse=True)
    assert 包, "缺微信打包产物（先 jishi 打包 --目标 微信小游戏）"
    r = subprocess.run(["node", "tools/冒烟_微信.js", str(包[0])], cwd=str(微信小游戏),
                       capture_output=True, timeout=300)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2500:]
    assert "通过 " in 出 and "失败 0" in 出, 出[-1500:]
