# -*- coding: utf-8 -*-
"""M310 · 平台能力桥、生命周期与宿主↔游戏双向钩子。

## 这一站验什么

1. **跨宿主（Python / Rust 逐字相同）**：
   - `系统.平台()`：桌面 / 网页 / 小游戏 / 能力覆写里的 `平台名`（微信小游戏 / 抖音小游戏）；
   - `平台.有 / 能力 / 调用 / 贴共享` 在命令行（无平台桥）给假 / `{}` / 假 / 假，参数校验逐字一致；
   - `平台.绑定` / `系统.出口` / `系统.进口` / `系统.当`（错误 / 显示 / 隐藏 / 内存告警）校验与
     退出入口触发在命令行就能对拍。
2. **Node 桩（无 DOM / 无全局 fetch）**：
   - 宿主平台桥 `opts.host.平台`：`名称 / 能力 / 有 / 调用 / 取共享画布`；
   - `平台.调用` 返回 Promise 时在**帧边界**只派发一次 `调用完成`；宿主 `引擎.平台事件` / `引擎.进口`
     同样只在帧边界派发、不在帧内重入；
   - 激励视频回调 → `平台.绑定("广告结束")` → `系统.进口("领奖励")` → 游戏出口回调改状态；
   - 生命周期 `隐藏` 停帧、`显示` 续帧、`内存告警` 收 `{事件, 等级}`；
   - `平台.贴共享` 把共享画布画到引擎画布（宿主画布 2d `drawImage` 收到它）。
3. **微信版《深牢余烬》**：`宿主/平台能力.js` 已删；分享 / 朋友圈 / 好友榜 / 群榜 / 对局回放 /
   激励视频 / 战绩上报全从 `.jsh` 调 `平台`；适配层只剩通用平台桥模板；冒烟全过；
   开放数据域协议文档在。
4. **文档**：语言规格 / 语言卡 / 宿主契约 / 路径图 / 设计决策 / CHANGELOG。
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


def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    p = tmp_path / f"m310_{os.getpid()}.jsh"
    p.write_text(源, encoding="utf-8", newline="\n")
    if 引擎 == "Rust":
        命令 = [str(rust_exe_path()), str(p)]
    else:
        命令 = [sys.executable, "-m", "oracle.jishi.cli", str(p)]
    r = subprocess.run(命令, cwd=str(tmp_path), capture_output=True, timeout=120, input=b"")
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def _两宿主(源: str, tmp_path: Path) -> str:
    出 = {名: _跑(源, tmp_path, 名) for 名 in ("Python", "Rust")}
    assert 出["Python"] == 出["Rust"], (
        f"两宿主输出不一致：\n--- Python ---\n{出['Python']}\n--- Rust ---\n{出['Rust']}")
    return 出["Python"]


# ---------------------------------------------------------------------------
# 一、跨宿主：系统.平台 / 平台桥缺省 / 校验 / 出口进口
# ---------------------------------------------------------------------------

def test_系统平台与平台桥缺省_两宿主逐字相同(tmp_path):
    源 = '''导入 系统
导入 宿主
导入 平台

打印("默认", 系统.平台())
宿主.接入({"平台": "页面"})
打印("页面", 系统.平台())
宿主.接入({"平台": "小游戏"})
打印("小游戏", 系统.平台())
宿主.接入({"平台": "小游戏", "能力": {"平台名": "微信小游戏"}})
打印("微信", 系统.平台())
宿主.接入({"平台": "小游戏", "能力": {"平台名": "抖音小游戏"}})
打印("抖音", 系统.平台())
宿主.接入({"平台": "命令行", "能力": {"平台名": ""}})
打印("命令行", 系统.平台())
函数 回调(d)：
    返回 真
打印("缺省", 平台.有("分享"), 平台.能力() == {}, 平台.调用("分享", {"标题": "x"}),
     平台.贴共享(0, 0, 10, 10), 平台.绑定("广告结束", 回调))
打印("空取消", 平台.绑定("广告结束", 空), 平台.绑定("调用完成", 空))
'''
    出 = _两宿主(源, tmp_path)
    assert 出.splitlines() == [
        "默认 桌面",
        "页面 网页",
        "小游戏 小游戏",
        "微信 微信小游戏",
        "抖音 抖音小游戏",
        "命令行 桌面",
        "缺省 假 真 假 假 真",
        "空取消 真 真",
    ], 出


def test_平台与系统新接口校验_两宿主逐字相同(tmp_path):
    源 = '''导入 系统
导入 平台

函数 回调(d)：
    返回 真
尝试：
    平台.有("")
捕获 异常 为 e：
    打印("有空", e.类型, e.消息)
尝试：
    平台.有(1)
捕获 异常 为 e：
    打印("有类型", e.类型, e.消息)
尝试：
    平台.调用("")
捕获 异常 为 e：
    打印("调空", e.类型, e.消息)
尝试：
    平台.调用("x", 1)
捕获 异常 为 e：
    打印("调参", e.类型, e.消息)
尝试：
    平台.绑定("", 回调)
捕获 异常 为 e：
    打印("绑空", e.类型, e.消息)
尝试：
    平台.绑定("事件", 1)
捕获 异常 为 e：
    打印("绑类型", e.类型, e.消息)
尝试：
    平台.贴共享(0, 0, 0, 10)
捕获 异常 为 e：
    打印("贴零", e.类型, e.消息)
尝试：
    平台.贴共享("a", 0, 1, 1)
捕获 异常 为 e：
    打印("贴类型", e.类型, e.消息)
尝试：
    系统.当("不认识", 回调)
捕获 异常 为 e：
    打印("当坏", e.类型, e.消息)
尝试：
    系统.出口("", 回调)
捕获 异常 为 e：
    打印("出空", e.类型, e.消息)
尝试：
    系统.出口("名", 1)
捕获 异常 为 e：
    打印("出类型", e.类型, e.消息)
尝试：
    系统.进口("", {})
捕获 异常 为 e：
    打印("进空", e.类型, e.消息)
打印("没登记", 系统.进口("名", {}))
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    assert 行[0] == "有空 值错误 「平台.有」的「能力」不能是空文本", 行
    assert 行[1] == "有类型 类型错误 「平台.有」的「能力」要文本，给的是整数", 行
    assert 行[2] == "调空 值错误 「平台.调用」的「能力」不能是空文本", 行
    assert 行[3] == "调参 类型错误 「平台.调用」的「参数」要字典或空，给的是整数", 行
    assert 行[4] == "绑空 值错误 「平台.绑定」的「事件」不能是空文本", 行
    assert 行[5] == "绑类型 类型错误 「平台.绑定」的「回调」要函数或空，给的是整数", 行
    assert 行[6] == "贴零 值错误 「平台.贴共享」的宽和高要大于 0，现在是 0 × 10", 行
    assert 行[7] == "贴类型 类型错误 「平台.贴共享」的「x」要数字，给的是文本", 行
    assert 行[8] == "当坏 值错误 「系统.当」认不出事件「不认识」，现在只有：错误 / 显示 / 隐藏 / 内存告警", 行
    assert 行[9] == "出空 值错误 「系统.出口」的「名」不能是空文本", 行
    assert 行[10] == "出类型 类型错误 「系统.出口」的「函数」要函数或空，给的是整数", 行
    assert 行[11] == "进空 值错误 「系统.进口」的「名」不能是空文本", 行
    assert 行[12] == "没登记 假", 行[12]


def test_系统出入口与生命周期登记_两宿主逐字相同(tmp_path):
    源 = '''导入 系统

令 记 = []
函数 领(数据)：
    令 奖 = 数据.获取("奖", 0)
    记.追加(奖)
    打印("领", 奖)
    返回 奖 * 2
打印("登记", 系统.出口("领奖励", 领))
打印("触发", 系统.进口("领奖励", {"奖": 5}), 记)
打印("无默认", 系统.进口("领奖励"))
打印("没登记", 系统.进口("没有的", {"奖": 1}))
打印("取消", 系统.出口("领奖励", 空), 系统.进口("领奖励", {"奖": 9}))
函数 显(数据)：
    打印("显", 数据["事件"])
打印("当", 系统.当("显示", 显), 系统.当("隐藏", 显), 系统.当("内存告警", 显), 系统.当("错误", 显))
打印("当空", 系统.当("显示", 空), 系统.当("错误", 空))
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    assert 行[0] == "登记 真", 行
    assert 行[1] == "领 5", 行
    assert 行[2] == "触发 10 [5]", 行
    assert 行[3] == "领 0", 行
    assert 行[4] == "无默认 0", 行
    assert 行[5] == "没登记 假", 行
    assert 行[6] == "取消 真 假", 行
    assert 行[7] == "当 真 真 真 真", 行
    assert 行[8] == "当空 真 真", 行


# ---------------------------------------------------------------------------
# 二、Node 桩：平台桥 / 帧边界回调 / 生命周期 / 出口进口 / 共享画布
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
function 收(值) { console.log(JSON.stringify(值)); }
'''


def _跑js(tmp_path: Path, js: str) -> dict:
    p = tmp_path / f"m310_{os.getpid()}.js"
    p.write_text(_桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_平台桥_异步回调只在帧边界派发一次_广告事件走系统进口(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const 记 = [];
  const j = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: { 平台: {
      名称: function () { return "微信小游戏"; },
      能力: function () { return { 分享: true, 广告: true, 榜单: true }; },
      有: function (k) { return !!({ 分享: true, 广告: true, 榜单: true })[k]; },
      调用: function (能力, 参) {
        记.push(能力);
        if (能力 === "延迟") return new Promise(function (res) { setTimeout(function () { res({ 值: 参["值"] * 2 }); }, 0); });
        if (能力 === "立即") return "好";
        if (能力 === "同步假") return false;
        if (能力 === "榜单") return true;
        return false;
      },
      取共享画布: function () { return null; },
    } },
  });
  const 源 = `导入 平台
导入 系统
导入 图形
令 结果 = []
函数 领奖(d)：
    结果.追加(d["奖"])
    打印("领奖", d["奖"], 长度(结果))
    返回 长度(结果)
函数 当完(d)：
    打印("调用完成", d["能力"], d["成功"], d["结果"]["值"])
函数 当广(d)：
    打印("广告事件", d["看完"], d["用途"])
    系统.进口("领奖励", {"奖": d["用途"]})
函数 当榜(d)：
    打印("榜事件", d["数"])
系统.出口("领奖励", 领奖)
平台.绑定("调用完成", 当完)
平台.绑定("广告结束", 当广)
平台.绑定("榜单刷新", 当榜)
打印("平台名", 系统.平台())
打印("能力", 平台.有("分享"), 平台.有("没有的"))
打印("立即", 平台.调用("立即", 空), 平台.调用("同步假", 空), 平台.调用("没有", 空))
打印("发起", 平台.调用("延迟", {"值": 21}))
函数 开始()：
    空
函数 每帧(号, 间隔)：
    打印("帧", 号)
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  const 帧前 = [];
  await new Promise(z => setTimeout(z, 20));   // Promise 已 resolve，但还没到帧边界
  const f0 = j.frame(16);
  const f1 = j.frame(32);
  j.平台事件("广告结束", { 看完: true, 用途: "复活" });
  j.平台事件("榜单刷新", { 数: 7 });
  j.进口("领奖励", { 奖: "直" });
  const 帧前2 = j.frame(48);
  const f3 = j.frame(64);
  收({
    ok: r.ok, err: r.ok ? null : r.error,
    out: r.stdout, f0: f0.out, f1: f1.out, f2: 帧前2.out, f3: f3.out,
    code: [f0.code, f1.code, 帧前2.code, f3.code],
    记: 记,
  });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    行 = 结果["out"].splitlines()
    assert 行[:4] == ["平台名 微信小游戏", "能力 真 假", "立即 好 假 假", "发起 真"], 行[:6]
    # 帧前（Promise 已 resolve）没有任何回调输出
    assert "调用完成" not in 结果["out"] and "帧" not in 结果["out"], 结果["out"]
    # 第 0 帧：先派发调用完成，再跑 每帧（各一次）
    f0 = [x.strip() for x in 结果["f0"].splitlines() if x.strip()]
    assert f0[-2:] == ["调用完成 延迟 真 42", "帧 0"], f0
    assert f0.count("调用完成 延迟 真 42") == 1, f0
    # 第 1 帧：不重复派发
    f1 = [x.strip() for x in 结果["f1"].splitlines() if x.strip()]
    assert f1 == ["帧 1"], f1
    # 第 2 帧：广告事件 → 系统.进口 → 领奖；榜事件；宿主直接进口「领奖励」
    f2 = [x.strip() for x in 结果["f2"].splitlines() if x.strip()]
    assert f2 == ["广告事件 真 复活", "领奖 复活 1", "榜事件 7", "领奖 直 2", "帧 2"], f2
    # 第 3 帧：什么都不重复
    f3 = [x.strip() for x in 结果["f3"].splitlines() if x.strip()]
    assert f3 == ["帧 3"], f3
    assert 结果["记"] == ["立即", "同步假", "没有", "延迟"], 结果["记"]
    assert 结果["code"] == [0, 0, 0, 0], 结果["code"]


@需要node
@需要wasm
def test_生命周期_隐藏停帧_显示续帧_内存告警(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const j = await JishiWasm.load(BYTES, { doc: null, store: null, raf: () => 0 });
  const 源 = `导入 系统
导入 图形
打印("平台", 系统.平台())
函数 显(数)：
    打印("显", 数["事件"])
函数 隐(数)：
    打印("隐", 数["事件"])
函数 警(数)：
    打印("警", 数["事件"], 数["等级"])
系统.当("显示", 显)
系统.当("隐藏", 隐)
系统.当("内存告警", 警)
函数 开始()：
    空
函数 每帧(号, 间隔)：
    打印("帧", 号)
图形.运行(开始, 每帧)
`;
  const r = j.run(源);
  const 步 = function (动作) {
    if (动作) 动作();
    const f = j.frame(16 * (++序号));
    return (f.out || "").split("\n").filter(function (x) { return x.trim(); });
  };
  let 序号 = 0;
  const 一 = 步(null);
  j.通知隐藏();
  const 二 = 步(null);
  const 三 = 步(null);
  j.通知内存告警({ 等级: 3 });
  const 四 = 步(null);
  j.通知显示();
  const 五 = 步(null);
  const 六 = 步(null);
  收({ ok: r.ok, err: r.ok ? null : r.error, 平台: r.stdout.trim(), 一, 二, 三, 四, 五, 六 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["平台"] == "平台 网页", 结果["平台"]
    assert 结果["一"][-1] == "帧 0", 结果["一"]
    assert 结果["一"][-1].startswith("帧 ")
    assert 结果["二"][-1] == "隐 隐藏", 结果["二"]          # 隐藏当帧只派发钩子，不跑 每帧
    assert 结果["三"] == [], 结果["三"]                    # 隐藏期间停帧（没有新输出）
    assert 结果["四"][-1] == "警 内存告警 3", 结果["四"]    # 内存告警照常收，仍停帧
    assert 结果["五"][0] == "显 显示" and 结果["五"][1].startswith("帧 "), 结果["五"]
    assert len(结果["六"]) == 1 and 结果["六"][0].startswith("帧 "), 结果["六"]


@需要node
@需要wasm
def test_平台贴共享与无平台桥降级(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const 画 = [];
  function 假上下文() {
    return {
      fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", textAlign: "", globalAlpha: 1,
      save: function () {}, restore: function () {}, setTransform: function () {}, translate: function () {},
      rotate: function () {}, scale: function () {}, fillRect: function () {}, drawImage: function () { 画.push(arguments.length >= 9 ? "9" : "5"); },
      beginPath: function () {}, closePath: function () {}, moveTo: function () {}, lineTo: function () {}, fill: function () {},
      stroke: function () {}, clearRect: function () {}, strokeRect: function () {}, arc: function () {}, ellipse: function () {},
      fillText: function () {}, measureText: function () { return { width: 10 }; },
      getImageData: function () { return { data: [0, 0, 0, 0] }; },
    };
  }
  const 主画布 = { width: 320, height: 240, clientWidth: 320, clientHeight: 240, style: {}, getContext: function () { return 假上下文(); } };
  const 共享 = { 是共享画布: true, width: 160, height: 120 };
  // ① 有平台桥：贴共享返回真，drawImage 收到共享画布
  const j = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: {
      图形: { 取画布: function () { return 主画布; }, 建画布: function () { return null; }, 建图片: function () { return null; } },
      平台: { 名称: function () { return "微信小游戏"; }, 能力: function () { return { 榜单: true }; },
              调用: function () { return true; }, 取共享画布: function () { return 共享; } },
    },
  });
  const r1 = j.run(`导入 宿主
导入 图形
导入 平台
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
打印("贴", 平台.贴共享(0, 0, 320, 240))
`);
  // ② 没有平台桥（页面环境）：平台.有 假 / 调用 假 / 贴共享 假，不崩
  const j2 = await JishiWasm.load(BYTES, { doc: null, store: null, raf: () => 0 });
  const r2 = j2.run(`导入 平台
打印("无", 平台.有("分享"), 平台.调用("分享", {"标题": "x"}), 平台.贴共享(0, 0, 10, 10))
`);
  // ③ 有画布但没有共享画布：贴共享给假
  const j3 = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: {
      图形: { 取画布: function () { return 主画布; }, 建画布: function () { return null; }, 建图片: function () { return null; } },
      平台: { 调用: function () { return true; } },
    },
  });
  const r3 = j3.run(`导入 宿主
导入 图形
导入 平台
宿主.接入({"平台": "小游戏", "图形": 真})
图形.准备({"宽": 320, "高": 240})
打印("无共享", 平台.贴共享(0, 0, 320, 240))
`);
  收({ ok: r1.ok && r2.ok && r3.ok, out1: r1.stdout, out2: r2.stdout, out3: r3.stdout,
        err: (r1.error || r2.error || r3.error || {}).message || null, 画 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["out1"].strip() == "贴 真", 结果["out1"]
    assert 结果["画"] == ["5"], 结果["画"]
    assert 结果["out2"].strip() == "无 假 假 假", 结果["out2"]
    assert 结果["out3"].strip() == "无共享 假", 结果["out3"]


# ---------------------------------------------------------------------------
# 三、微信版《深牢余烬》：平台业务全部进 .jsh，适配层只剩通用模板
# ---------------------------------------------------------------------------

微信小游戏 = Path(r"D:/code/微信小游戏/深牢余烬")
#: 外部项目联动判据默认不跑（语言测试与维护中的项目解耦）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"


@pytest.mark.skipif(not (外部开关 and 微信小游戏.is_dir()) or shutil.which("node") is None,
                    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有微信小游戏工程与 node 才跑）")
def test_微信版深牢余烬_平台业务进jsh且冒烟通过():
    assert not (微信小游戏 / "宿主" / "平台能力.js").exists(), "旧 宿主/平台能力.js 应已删除"
    适配 = (Path(__file__).resolve().parents[1] / "templates" / "minigame" / "host" / "adapter.js").read_text(encoding="utf-8")
    游戏 = (微信小游戏 / "game" / "深牢余烬_游戏.jsh").read_text(encoding="utf-8")
    assert "选项.名称 || '小游戏'" in 适配 and "case '榜单':" in 适配 and "case '看广告':" in 适配
    assert "平台: 平台适配" in 适配  # opts.host.平台 注入通用平台桥
    for 调 in ('平台.调用("分享配置"', '平台.调用("朋友圈"', '平台.调用("分享"',
               '平台.调用("榜单"', '平台.调用("录屏"', '平台.调用("分享回放"',
               '平台.调用("看广告"', '平台.调用("上报"', '平台.调用("来源"',
               '平台.贴共享(', '系统.进口("领奖励"', '系统.出口("领奖励"',
               '平台.绑定("广告结束"', '平台.绑定("录制结束"', '存档.当("外部写入"'):
        assert 调 in 游戏, f"游戏 .jsh 里没有 {调}"
    包 = sorted((微信小游戏 / "发布").glob("*微信小游戏"), key=lambda p: p.stat().st_mtime, reverse=True)
    assert 包, "缺微信打包产物"
    r = subprocess.run(["node", "tools/冒烟_微信.js", str(包[0])], cwd=str(微信小游戏),
                       capture_output=True, timeout=300)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2500:]
    assert "失败 0" in 出, 出[-1500:]
    行 = [x for x in 出.splitlines() if "通过 " in x and "失败 0" in x]
    assert 行, 出[-800:]
    数 = int(行[-1].strip().split()[1])
    assert 数 >= 97, 行[-1]
    for 词 in ("平台桥模板装上了", "广告看完 → 平台事件 → 系统.进口", "外部写存档", "回放分享标题带游戏名"):
        assert 词 in 出, f"冒烟缺断言：{词}"


# ---------------------------------------------------------------------------
# 四、文档与语言卡
# ---------------------------------------------------------------------------

def test_文档与语言卡登记齐全():
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("平台", "有(能力)", "绑定(事件", "贴共享", "系统.平台", "系统.出口", "系统.进口",
               "显示", "隐藏", "内存告警"):
        assert 词 in 规格, f"语言规格缺「{词}」"
    卡 = (ROOT / "oracle" / "jishi" / "ai.py").read_text(encoding="utf-8")
    for 词 in ("平台.有", "平台.能力", "平台.调用", "平台.绑定", "平台.贴共享",
               "系统.平台", "系统.出口", "系统.进口", "内存告警"):
        assert 词 in 卡, f"语言卡缺「{词}」"
    契约 = (ROOT / "docs" / "宿主契约.md").read_text(encoding="utf-8")
    for 词 in ("M310", "opts.host.平台", "取共享画布", "生命周期", "平台事件"):
        assert 词 in 契约, f"宿主契约缺「{词}」"
    assert (ROOT / "docs" / "开放数据域契约.md").is_file()
    od = (ROOT / "docs" / "开放数据域契约.md").read_text(encoding="utf-8")
    for 词 in ("show", "hide", "sharedCanvas", "postMessage", "战"):
        assert 词 in od, f"开放数据域契约缺「{词}」"
    路径 = (ROOT / "docs" / "路径图-平台与开放打包.md").read_text(encoding="utf-8")
    assert "✅ **平台能力桥" in 路径, "路径图 M310 没标交付"
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "D163" in 决策 and "M310" in 决策, "设计决策缺 D163"
    日志 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### M310 · 平台能力桥" in 日志, "CHANGELOG 缺 M310"
