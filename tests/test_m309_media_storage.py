# -*- coding: utf-8 -*-
"""M309 · 资源、声音、存档：后端、降级、配额与可携带。

## 这一站验什么

1. **跨宿主（Python / Rust 逐字相同）**：
   - `资源.设根 / 设分包 / 解析` 的路径规范化（反斜杠、`.` 段、`..` 报错、最长分包名优先）
     与命令行读文件（含根 + 分包拼接、文件名大小写精确）；
   - 无存储平台（命令行）的存档口径：`读` 给默认、`存` / `删` / `自动存` 给 `假`、
     `清` 给 `0`、`槽们` 给 `[]`、`配额` 给 `{已用: 0, 上限: 0}`、`导出` 给 `空`，
     `错误()` 给出可读原因；`导入` 的格式校验仍报「值错误」；
   - `存档.当` / `设后端` / `声音.设后端` 的参数校验两宿主逐字一致；
     `声音.错误` 命令行仍报同一条平台错。
2. **Node 桩（无 DOM / 无全局 fetch / 无 localStorage）**：
   - 资源根 + 分包前缀解析后传给宿主后端 / 图形.读图 / 声音.载入；每段源码重置；
     缺文件明确报错（带平台前缀）；
   - 存档：配额满返回 `假` + `错误()` 文案、旧档不被静默覆盖；`导出 → 导入` 往返
     数据逐字段相等（含《深牢余烬》结构版 3 的嵌套结构）；旧结构版 3 存档直读；
     `存档.当("外部写入")` 在下一帧 / 下一次存档入口派发 `{名, 值}`；
     `存档.设后端(函数表)` 在 wasm 上真注入；
   - 声音：`.wav` 解码失败自动回落 `.mp3`；都失败只静音并留 `错误(句柄)` 文案、
     不连累别的句柄；只有 `createGain` 子集的宿主自动回落到元素（innerAudio）后端，
     三轨通道音量用乘法生效；元素后端也走格式回落。
3. **微信版《深牢余烬》**：`宿主.接入` 启用资源 / 存档 JS 后端、`资源.设分包("音效","audio")`
   统一解析（`fetch` 垫片不再改前缀）、冒烟全过。
4. **文档与语言卡**：新函数在语言规格 / 语言卡 / 宿主契约 / 路径图 / 设计决策里都有登记。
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


def _基石值(v) -> str:
    """Python 值 → 基石字面量（dict 用 ASCII 冒号 + 真/假/空）。"""
    if v is True:
        return "真"
    if v is False:
        return "假"
    if v is None:
        return "空"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_基石值(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(
            json.dumps(k, ensure_ascii=False) + ": " + _基石值(x) for k, x in v.items()) + "}"
    raise TypeError(type(v))


#: 《深牢余烬》结构版 3 存档的嵌套结构（M309 导出/导入与旧档直读的夹具）
V3 = {
    "元": {"版": 3, "游": "0.14.0", "建": "2026-12-01", "写": "2026-12-17",
            "迁": [{"版": 0, "到": 3, "时": "2026-12-01", "由": "旧键合档"}], "槽": "深渊档"},
    "数": {"最高分": 1234, "最深层": 5, "总杀": 88, "无尽解锁": True,
            "祝福": {"攻": 2, "防": 1},
            "藏品图鉴": {"灯": {"次": 2, "层": 5, "日": "2026-12-17"}},
            "榜": {"普通": {"分": 1234, "层": 5, "杀": 88, "胜": 1}},
            "角色": {"名": "守灯人", "职": "渊语者"},
            "周榜": [{"周": "2026W50", "名": "守灯人", "分": 9}],
            "挑战": {}, "皮": False},
}


def _跑(源: str, tmp_path: Path, 引擎: str) -> str:
    p = tmp_path / f"m309_{os.getpid()}.jsh"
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
# 一、跨宿主：资源根 / 分包 / 解析 + 读文件
# ---------------------------------------------------------------------------

def test_资源根分包与解析_两宿主逐字相同(tmp_path):
    (tmp_path / "素材").mkdir()
    (tmp_path / "素材" / "说明.txt").write_text("根文本\n", encoding="utf-8")
    (tmp_path / "素材" / "大小写.txt").write_text("大小写内容", encoding="utf-8")
    (tmp_path / "素材" / "资源包" / "audio" / "音效").mkdir(parents=True)
    (tmp_path / "素材" / "资源包" / "audio" / "音效" / "点.wav").write_bytes(b"RIFF1234")
    源 = '''导入 资源

打印("原始", 资源.解析("a/b.txt"))
打印("点段", 资源.解析("a/./b/../c.txt"))
打印("斜杠", 资源.解析("a\\b\\c.txt"))
资源.设根("素材")
打印("根后", 资源.解析("说明.txt"))
打印("根读", 资源.读文本("说明.txt").去空白())
资源.设分包("音效", "资源包/audio")
打印("分包", 资源.解析("音效/点.wav"))
打印("分包斜杠", 资源.解析("音效\\\\点.wav"))
令 b = 资源.读字节("音效/点.wav")
打印("字节", 类型(b), 长度(b))
打印("不误配", 资源.解析("音效x/点.wav"))
尝试：
    资源.读文本("不存在.txt")
捕获 异常 为 e：
    打印("缺文件", e.类型, e.消息)
尝试：
    资源.读文本("大小写.TXT")
捕获 异常 为 e：
    打印("大小写", e.类型, e.消息)
尝试：
    资源.解析("../跳出去.txt")
捕获 异常 为 e：
    打印("上跳", e.类型, e.消息)
尝试：
    资源.解析("")
捕获 异常 为 e：
    打印("空路径", e.类型, e.消息)
资源.设分包("音效", 空)
打印("删分包", 资源.解析("音效/点.wav"))
资源.设根("")
打印("清根", 资源.解析("音效/点.wav"))
打印("绝对", 资源.解析("/tmp/x.txt") == "/tmp/x.txt")
尝试：
    资源.设根(123)
捕获 异常 为 e：
    打印("根类型", e.类型, e.消息)
尝试：
    资源.设分包("", "x")
捕获 异常 为 e：
    打印("空名", e.类型, e.消息)
尝试：
    资源.设分包("a/b", "x")
捕获 异常 为 e：
    打印("名带斜杠", e.类型, e.消息)
尝试：
    资源.设分包("音效", 123)
捕获 异常 为 e：
    打印("前缀类型", e.类型, e.消息)
'''
    出 = _两宿主(源, tmp_path)
    行 = [x.strip() for x in 出.splitlines()]
    assert 行[0] == "原始 a/b.txt", 行
    assert 行[1] == "点段 a/c.txt", 行
    assert 行[2] == "斜杠 a/b/c.txt", 行
    assert 行[3] == "根后 素材/说明.txt", 行
    assert 行[4] == "根读 根文本", 行
    assert 行[5] == "分包 素材/资源包/audio/音效/点.wav", 行
    assert 行[6] == "分包斜杠 素材/资源包/audio/音效/点.wav", 行
    assert 行[7] == "字节 字节 8", 行
    assert 行[8] == "不误配 素材/音效x/点.wav", 行
    assert 行[9] == "缺文件 文件错误 找不到文件「素材/不存在.txt」，没法读取", 行
    assert 行[10] == "大小写 文件错误 找不到文件「素材/大小写.TXT」，没法读取", 行
    assert 行[11] == "上跳 值错误 「资源.解析」的「路径」不能含跳出根目录的「..」：../跳出去.txt", 行
    assert 行[12] == "空路径 值错误 「资源.解析」的「路径」不能是空文本", 行
    assert 行[13] == "删分包 素材/音效/点.wav", 行
    assert 行[14] == "清根 音效/点.wav", 行
    assert 行[15] == "绝对 真", 行
    assert 行[16] == "根类型 类型错误 「资源.设根」的「前缀」要文本，给的是整数", 行
    assert 行[17] == "空名 值错误 「资源.设分包」的分包名不能是空文本", 行
    assert 行[18] == "名带斜杠 值错误 「资源.设分包」的分包名不能带路径分隔符：a/b", 行
    assert 行[19] == "前缀类型 类型错误 「资源.设分包」的「前缀」要文本或空，给的是整数", 行


def test_资源分包重登记与删除_两宿主逐字相同(tmp_path):
    源 = '''导入 资源

资源.设分包("音效", "短")
打印(资源.解析("音效/a.wav"))
资源.设分包("音效", "长")
打印(资源.解析("音效/a.wav"))
资源.设分包("音效", 空)
打印(资源.解析("音效/a.wav"))
资源.设分包("音效", "")
打印(资源.解析("音效/a.wav"))
'''
    出 = _两宿主(源, tmp_path)
    assert 出.splitlines() == [
        "短/音效/a.wav", "长/音效/a.wav", "音效/a.wav", "音效/a.wav"], 出


# ---------------------------------------------------------------------------
# 二、跨宿主：存档无存储口径与参数校验；声音新接口校验
# ---------------------------------------------------------------------------

def test_存档无存储口径与校验_两宿主逐字相同(tmp_path):
    源 = '''导入 存档

令 q = 存档.配额()
打印("配额", q["已用"], q["上限"])
打印("读默认", 存档.读("进度", "默认值"), 存档.读("进度") == 空)
打印("存", 存档.存("进度", {"关": 3}), 存档.错误())
打印("删", 存档.删("进度"))
打印("清", 存档.清())
打印("槽们", 存档.槽们())
打印("自动存", 存档.自动存({"a": 1}))
打印("导出", 存档.导出("进度") == 空)
打印("导入", 存档.导入("进度", "{\\"导出\\": \\"基石存档\\", \\"版\\": 1, \\"名\\": \\"进度\\", \\"值\\": 1}"))
打印("导入后读", 存档.读("进度", "没写进"))
尝试：
    存档.导入("进度", "不是 JSON")
捕获 异常 为 e：
    打印("坏文本", e.类型, e.消息)
尝试：
    存档.导入("进度", "{\\"导出\\":\\"别的\\",\\"版\\":1,\\"名\\":\\"a\\",\\"值\\":1}")
捕获 异常 为 e：
    打印("坏格式", e.类型, e.消息)
尝试：
    存档.导入("进度", "{\\"导出\\":\\"基石存档\\",\\"版\\":2,\\"名\\":\\"a\\",\\"值\\":1}")
捕获 异常 为 e：
    打印("坏版", e.类型, e.消息)
尝试：
    存档.导入("进度", "{\\"导出\\":\\"基石存档\\",\\"版\\":1,\\"名\\":\\"\\",\\"值\\":1}")
捕获 异常 为 e：
    打印("缺名", e.类型, e.消息)
尝试：
    存档.导入("进度", "{\\"导出\\":\\"基石存档\\",\\"版\\":1,\\"名\\":\\"a\\"}")
捕获 异常 为 e：
    打印("缺值", e.类型, e.消息)
尝试：
    存档.当("乱写", 空)
捕获 异常 为 e：
    打印("当坏事件", e.类型, e.消息)
尝试：
    存档.当("外部写入", 1)
捕获 异常 为 e：
    打印("当坏回调", e.类型, e.消息)
打印("当", 存档.当("外部写入", 空), 存档.当("外部写入", 空))
尝试：
    存档.设后端("乱写")
捕获 异常 为 e：
    打印("后端坏名", e.类型, e.消息)
尝试：
    存档.设后端(123)
捕获 异常 为 e：
    打印("后端类型", e.类型, e.消息)
尝试：
    存档.设后端({"存": 1})
捕获 异常 为 e：
    打印("后端表", e.类型, e.消息)
打印("设后端", 存档.设后端("默认"), 存档.设后端("网页"))
打印("错误空", 存档.错误() == 空, 存档.删("没这槽"), 存档.错误() != 空)
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    无存储 = "这个平台没有存档：「存档」要页面 / 窗口 / 小游戏的本地存储（命令行上没有）。"
    assert 行[0] == "配额 0 0", 行[:3]
    assert 行[1] == "读默认 默认值 真", 行[:4]
    assert 行[2] == f"存 假 {无存储}", 行[:5]
    assert 行[3] == "删 假", 行
    assert 行[4] == "清 0", 行
    assert 行[5] == "槽们 []", 行
    assert 行[6] == "自动存 假", 行
    assert 行[7] == "导出 真", 行
    assert 行[8] == "导入 假", 行
    assert 行[9] == "导入后读 没写进", 行
    assert 行[10] == "坏文本 值错误 「存档.导入」的文本不是基石存档导出格式（要 {\"导出\": \"基石存档\", \"版\": 1, \"名\": …, \"值\": …}）", 行[10]
    assert 行[11] == "坏格式 值错误 「存档.导入」的文本不是基石存档导出格式（缺「导出」: \"基石存档\"）", 行[11]
    assert 行[12] == "坏版 值错误 「存档.导入」的导出格式版本「2」不认识（只认版本 1）", 行[12]
    assert 行[13] == "缺名 值错误 「存档.导入」的文本缺「名」或「名」不是非空文本", 行[13]
    assert 行[14] == "缺值 值错误 「存档.导入」的文本缺「值」", 行[14]
    assert 行[15] == "当坏事件 值错误 「存档.当」只认事件「外部写入」，给的是「乱写」", 行[15]
    assert 行[16] == "当坏回调 类型错误 「存档.当」的「回调」要函数或空，给的是整数", 行[16]
    assert 行[17] == "当 真 真", 行[17]
    assert 行[18] == '后端坏名 值错误 「存档.设后端」认不出后端名「乱写」（只有："默认" / "网页" / "宿主"，或者给后端函数表）', 行[18]
    assert 行[19] == '后端类型 类型错误 「存档.设后端」要后端名（"默认" / "网页" / "宿主"）或后端函数表（字典），给的是整数', 行[19]
    assert 行[20] == "后端表 类型错误 「存档.设后端」的「存档.存」要函数，给的是整数", 行[20]
    assert 行[21] == "设后端 真 真", 行[21]
    assert 行[22] == "错误空 假 假 真", 行[22]


def test_声音新接口校验_两宿主逐字相同(tmp_path):
    源 = '''导入 声音

尝试：
    声音.设后端("乱写")
捕获 异常 为 e：
    打印("坏名", e.类型, e.消息)
尝试：
    声音.设后端(123)
捕获 异常 为 e：
    打印("类型", e.类型, e.消息)
尝试：
    声音.设后端({"载入": 1})
捕获 异常 为 e：
    打印("表", e.类型, e.消息)
打印("设后端", 声音.设后端("自动"), 声音.设后端("网页"), 声音.设后端("元素"))
尝试：
    声音.错误(1)
捕获 异常 为 e：
    打印("错误", e.类型, e.消息)
'''
    出 = _两宿主(源, tmp_path)
    行 = 出.splitlines()
    无声音 = "这个平台没有声音：「声音」模块只在网页 / 窗口里有（命令行和 Node 上没有音频输出）。"
    assert 行[0] == '坏名 值错误 「声音.设后端」认不出后端名「乱写」（只有："自动" / "网页" / "元素" / "宿主"，或者给后端函数表）', 行
    assert 行[1] == '类型 类型错误 「声音.设后端」要后端名（"自动" / "网页" / "元素" / "宿主"）或后端函数表（字典），给的是整数', 行
    assert 行[2] == "表 类型错误 「声音.设后端」的「声音.载入」要函数，给的是整数", 行
    assert 行[3] == "设后端 真 真 真", 行
    assert 行[4] == f"错误 运行期错误 {无声音}", 行


# ---------------------------------------------------------------------------
# 三、Node 桩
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
function 造存储(上限字节) {
  const 内存 = {};
  const 存 = {
    内存,
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(内存, k) ? 内存[k] : null; },
    setItem: function (k, v) {
      const 新 = String(v);
      if (上限字节) {
        let 总 = k.length * 2 + 新.length * 2;
        for (const x in 内存) { if (x !== k) 总 += x.length * 2 + String(内存[x]).length * 2; }
        if (总 > 上限字节) throw new Error("存储配额已满（上限 " + 上限字节 + " 字节）");
      }
      内存[k] = 新;
    },
    removeItem: function (k) { delete 内存[k]; },
  };
  return 存;
}
'''


def _跑js(tmp_path: Path, js: str, timeout: int = 120) -> dict:
    p = tmp_path / f"m309_{os.getpid()}.js"
    p.write_text(_桩头 + js, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(p), str(SHIM), str(WASM)],
                       capture_output=True, timeout=timeout, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-3000:]
    return json.loads(出.strip().splitlines()[-1])


@需要node
@需要wasm
def test_资源解析进宿主后端与每段重置(tmp_path):
    结果 = _跑js(tmp_path, r"""
(async () => {
  const 记录 = [];
  function 假上下文() {
    return {
      state: "running", destination: {}, currentTime: 0,
      createBuffer: function () { return {}; },
      createGain: function () { return { gain: { value: 1, connect: function () {} }, connect: function () {} }; },
      createBufferSource: function () { return { connect: function () {}, start: function () {}, stop: function () {} }; },
      decodeAudioData: function (ab, 成, 败) { setTimeout(function () { 败 && 败(new Error("解不了音频")); }, 0); },
    };
  }
  const j = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: {
      图形: {
        建图片: function () {
          const 像 = { onload: null, onerror: null };
          Object.defineProperty(像, "src", {
            configurable: true, get: function () { return ""; },
            set: function (v) { 记录.push("图:" + v); },
          });
          return 像;
        },
        取画布: function () { return null; },
        建画布: function () { return null; },
      },
      声音: { 建上下文: function () { return 假上下文(); } },
      资源: {
        读文本: function (p) { 记录.push("文:" + p); if (String(p).indexOf("缺") >= 0) throw new Error("包内没有这个文件：" + p); return "文[" + p + "]"; },
        读字节: function (p) { 记录.push("字节:" + p); return new Uint8Array([65, 66]); },
        取: function (p) { 记录.push("取:" + p); return Promise.reject(new Error("解不了音频：" + p)); },
      },
    },
  });
  const 源 = `导入 宿主
导入 资源
导入 图形
导入 声音
宿主.接入({"平台": "小游戏", "图形": 真, "声音": 真, "资源": 真})
资源.设根("res")
资源.设分包("音效", "audio")
图形.读图("音效/图.png")
声音.载入("音效/声.wav")
打印("读文", 资源.读文本("音效/a.txt"))
令 b = 资源.读字节("音效/b.bin")
打印("读字节", 长度(b))
尝试：
    资源.读文本("缺.txt")
捕获 异常 为 e：
    打印("缺", e.消息)
`;
  const r = j.run(源);
  await new Promise(z => setTimeout(z, 20));
  // 第二段：资源根 / 分包要重置（与 Rust host::重置 同一个时机）
  const r2 = j.run('导入 资源\n打印("重置", 资源.解析("音效/a.txt"), 资源.解析("res/a.txt"))\n');
  收({ ok: r.ok && r2.ok, out: r.stdout, out2: r2.stdout, err: r.ok ? r2.error && r2.error.message : r.error && r.error.message, 记录 });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
""")
    assert 结果["ok"], 结果
    录 = 结果["记录"]
    assert 录[0] == "图:res/audio/音效/图.png", 录
    assert set(录[1:]) == {"取:res/audio/音效/声.wav", "取:res/audio/音效/声.mp3",
                          "文:res/audio/音效/a.txt", "字节:res/audio/音效/b.bin",
                          "文:res/缺.txt"}, 录
    行 = 结果["out"].splitlines()
    assert 行[0] == "读文 文[res/audio/音效/a.txt]", 行
    assert 行[1] == "读字节 2", 行
    assert 行[2] == "缺 平台（小游戏）：包内没有这个文件：res/缺.txt", 行
    assert 结果["out2"].strip() == "重置 音效/a.txt res/a.txt", 结果["out2"]


@需要node
@需要wasm
def test_存档_配额满_导出导入_旧结构3_外部写入_设后端(tmp_path):
    结果 = _跑js(tmp_path, r"""
(async () => {
  const 出 = {};
  // ---- ① 正常存 / 配额 / 导出 ----
  const 存A = 造存储(0);
  const j = await JishiWasm.load(BYTES, { doc: null, store: 存A, raf: () => 0 });
  const r1 = j.run('导入 存档\n令 档 = @档@\n打印("存", 存档.存("深渊档", 档))\n' +
    '令 q = 存档.配额()\n打印("配额", q["已用"] > 0, q["上限"])\n' +
    '打印("导出=" + 存档.导出("深渊档"))\n打印("错", 存档.错误() == 空)\n');
  出.r1 = { ok: r1.ok, out: r1.stdout || "", err: r1.error && r1.error.message };
  const 行 = 出.r1.out.split("\n");
  出.配额行 = 行.find(x => x.startsWith("配额")) || "";
  const 导 = (行.find(x => x.startsWith("导出=")) || "导出=").slice(3);
  出.导 = 导;

  // ---- ② 导入到另一个存储（模拟另一台设备 / 另一端）+ 旧结构版 3 直读 ----
  const 存B = 造存储(0);
  存B.setItem("基石存档/旧档", @旧档键@);
  const j2 = await JishiWasm.load(BYTES, { doc: null, store: 存B, raf: () => 0 });
  const r2 = j2.run('导入 存档\n导入 json\n打印("导入", 存档.导入("新槽", ' + JSON.stringify(导) + '))\n' +
    '打印("新=" + json.转文本(存档.读("新槽", 空)))\n' +
    '打印("旧=" + json.转文本(存档.读("旧档", 空)))\n' +
    '打印("空名", 存档.导入("", ' + JSON.stringify(导) + '))\n' +
    '打印("原名=" + json.转文本(存档.读("深渊档", 空)))\n');
  出.r2 = { ok: r2.ok, out: r2.stdout || "", err: r2.error && r2.error.message };
  const 行2 = 出.r2.out.split("\n");
  const 段 = function (前, 行们) { const x = 行们.find(function (s) { return s.startsWith(前); }); return x ? x.slice(前.length) : ""; };
  出.新 = JSON.parse(段("新=", 行2) || "null");
  出.旧 = JSON.parse(段("旧=", 行2) || "null");
  出.原名 = JSON.parse(段("原名=", 行2) || "null");

  // ---- ③ 配额满：写失败返回假 + 错误() 有文案，旧档保留 ----
  const 存C = 造存储(220);
  const j3 = await JishiWasm.load(BYTES, { doc: null, store: 存C, raf: () => 0 });
  const r3 = j3.run('导入 存档\n令 大 = "x"\n遍历 i 在 范围(12)：\n    大 = 大 + 大\n' +
    '打印("小", 存档.存("小档", {"关": 3}))\n' +
    '打印("大", 存档.存("大档", 大), 存档.错误())\n' +
    '打印("读大", 存档.读("大档", "没写进去"))\n' +
    '打印("读小", 存档.读("小档", 空)["关"])\n' +
    '打印("删大", 存档.删("大档"))\n');
  出.r3 = { ok: r3.ok, out: r3.stdout || "", err: r3.error && r3.error.message };

  // ---- ④ 外部写入回调：下一帧派发 {名, 值} ----
  const 存D = 造存储(0);
  const j4 = await JishiWasm.load(BYTES, { doc: null, store: 存D, raf: () => 0 });
  const r4 = j4.run(`导入 存档
导入 图形
函数 f(号, 间隔)：
    存档.读("x", 0)
函数 收到(d)：
    打印("外写", d["名"], d["值"]["关"])
存档.当("外部写入", 收到)
图形.运行(空, f)
`);
  j4.通知存档外部写入("进度", { 关: 9 });
  const 帧 = j4.frame(16);
  出.r4 = { ok: r4.ok && 帧.code === 0, out: (r4.stdout || "") + (帧.out || ""), err: (r4.error || 帧.error || {}).message || null };

  // ---- ⑤ 存档.设后端(函数表)：wasm 上真注入，不碰 store ----
  const 存E = 造存储(0);
  const j5 = await JishiWasm.load(BYTES, { doc: null, store: 存E, raf: () => 0 });
  const r5 = j5.run(`导入 宿主
导入 存档
令 表 = {}
函数 后存(名, 值)：
    表[名] = 值
    返回 真
函数 后读(名, 默认)：
    如果 名 在 表：
        返回 表[名]
    返回 默认
函数 后删(名)：
    表[名] = 空
    返回 真
函数 后槽们()：
    返回 表.键()
宿主.接入({"存档": {"存": 后存, "读": 后读, "删": 后删, "槽们": 后槽们}})
打印("注入", 存档.存("a", 7), 存档.读("a", 0), 存档.读("没", 5), 存档.槽们())
`);
  出.r5 = { ok: r5.ok, out: r5.stdout || "", err: r5.error && r5.error.message, 宿主键: Object.keys(存E.内存) };
  收(出);
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
""".replace("@档@", _基石值(V3)).replace(
        "@旧档键@",
        json.dumps('{"版本":1,"值":' + json.dumps(V3, ensure_ascii=False) + '}', ensure_ascii=False)))
    assert 结果["r1"]["ok"], 结果["r1"]
    assert "存 真" in 结果["r1"]["out"], 结果["r1"]["out"]
    assert 结果["配额行"].startswith("配额 真 "), 结果["配额行"]
    assert "错 真" in 结果["r1"]["out"], 结果["r1"]["out"]

    assert 结果["r2"]["ok"], 结果["r2"]
    assert "导入 真" in 结果["r2"]["out"], 结果["r2"]["out"]
    assert "空名 真" in 结果["r2"]["out"], 结果["r2"]["out"]
    v3 = V3
    assert 结果["新"] == v3, 结果["新"]
    assert 结果["旧"] == v3, 结果["旧"]
    assert 结果["原名"] == v3, 结果["原名"]

    assert 结果["r3"]["ok"], 结果["r3"]
    r3 = 结果["r3"]["out"]
    assert "小 真" in r3, r3
    assert "大 假 写存档「大档」失败：" in r3 and "存储配额已满（上限 220 字节）" in r3, r3
    assert "读大 没写进去" in r3, r3
    assert "读小 3" in r3, r3
    assert "删大 真" in r3, r3

    assert 结果["r4"]["ok"], 结果["r4"]
    assert "外写 进度 9" in 结果["r4"]["out"], 结果["r4"]

    assert 结果["r5"]["ok"], 结果["r5"]
    assert 结果["r5"]["out"].strip() == "注入 真 7 5 ['a']", 结果["r5"]
    assert 结果["r5"]["宿主键"] == [], 结果["r5"]["宿主键"]


@需要node
@需要wasm
def test_声音_格式回落与错误隔离(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const 取的 = [];
  const started = [];
  function ctx() {
    return {
      state: "running", destination: {}, currentTime: 0,
      createBuffer: function () { return {}; },
      createGain: function () {
        return { gain: { value: 1, cancelScheduledValues(){}, setValueAtTime(){}, linearRampToValueAtTime(){} }, connect() {} };
      },
      createBufferSource: function () {
        return { buffer: null, loop: false, playbackRate: { value: 1 }, connect() {},
                 start: function () { started.push(this.buffer && this.buffer.字节数); },
                 stop: function () {}, onended: null };
      },
      decodeAudioData: function (ab, 成, 败) {
        let 大 = ab.byteLength;
        if (大 === 3) setTimeout(function () { 败 && 败(new Error("解不了 wav")); }, 0);
        else if (大 === 2) setTimeout(function () { 败 && 败(new Error("解不了 ogg")); }, 0);
        else setTimeout(function () { 成({ 字节数: 大 }); }, 0);
      },
    };
  }
  const j = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: {
      声音: { 建上下文: function () { return ctx(); } },
      资源: {
        取: function (p) {
          取的.push(p);
          let 大 = 6;
          if (String(p).endsWith(".wav")) 大 = String(p).indexOf("坏") >= 0 ? 2 : 3;
          else if (String(p).endsWith(".mp3")) 大 = 6;
          else if (String(p).endsWith(".ogg")) 大 = 2;
          return Promise.resolve(new ArrayBuffer(大));
        },
      },
    },
  });
  const r1 = j.run(`导入 宿主
导入 声音
宿主.接入({"声音": 真, "资源": 真})
令 攻 = 声音.载入("音效/攻击.wav")
令 坏 = 声音.载入("坏.ogg")
打印("载入后错", 声音.错误(攻) == 空, 声音.错误(坏) == 空)
`);
  await new Promise(z => setTimeout(z, 80));
  const r2 = j.run(`导入 宿主
导入 声音
宿主.接入({"声音": 真, "资源": 真})
令 攻 = 1
令 坏 = 2
打印("攻错", 声音.错误(攻) == 空)
打印("攻播", 声音.播放(攻), 声音.在放(攻))
令 坏错 = 声音.错误(坏)
打印("坏错", 坏错 != 空, 坏错)
打印("坏播", 声音.播放(坏))
声音.停止(攻)
`);
  收({
    ok: r1.ok && r2.ok,
    err: (r1.error || r2.error || {}).message || null,
    out: r1.stdout + r2.stdout,
    取的: 取的,
    started: started,
    路径1: j._声 && j._声.表 && j._声.表["1"] ? j._声.表["1"].路径 : null,
  });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["out"].splitlines()[0] == "载入后错 真 真", 结果["out"]
    assert sorted(结果["取的"]) == sorted(["音效/攻击.wav", "音效/攻击.mp3", "坏.ogg"]), 结果["取的"]
    assert 结果["路径1"] == "音效/攻击.mp3", 结果["路径1"]
    assert 结果["started"] == [6], 结果["started"]
    行 = 结果["out"].splitlines()
    assert "攻错 真" in 行, 行
    assert "攻播 真 真" in 行, 行
    坏错行 = [x for x in 行 if x.startswith("坏错 ")][0]
    assert "坏错 真 " in 坏错行 and "音频加载/解码失败" in 坏错行 and "解不了 ogg" in 坏错行, 坏错行
    assert "坏播 假" in 行, 行


@需要node
@需要wasm
def test_声音_元素后端回落与三轨通道(tmp_path):
    结果 = _跑js(tmp_path, r'''
(async () => {
  const 造的 = [];
  function 造元素() {
    const el = {
      _src: "", volume: 1, loop: false, paused: true,
      set src(v) {
        this._src = String(v);
        if (String(v).indexOf("坏") >= 0 && String(v).endsWith(".wav")) {
          setTimeout(function () { if (el.onerror) el.onerror({ errMsg: "解不了 wav" }); }, 0);
        }
      },
      get src() { return this._src; },
      play: function () { this.paused = false; return undefined; },
      pause: function () { this.paused = true; },
      stop: function () { this.paused = true; },
      onEnded: function (f) { this.onended = f; },
      onError: function (f) { this.onerror = f; },
    };
    造的.push(el);
    return el;
  }
  const j = await JishiWasm.load(BYTES, {
    doc: null, store: null, raf: () => 0,
    host: {
      声音: {
        建上下文: function () { return { createGain: function () { return { gain: { value: 1 }, connect() {} }; } }; },
        建元素: 造元素,
      },
    },
  });
  const r1 = j.run(`导入 宿主
导入 声音
宿主.接入({"声音": 真})
打印("自动", 声音.设后端("自动"))
声音.建通道("乐", 0.5)
声音.建通道("效", 0.8)
声音.建通道("境", 0.4)
令 乐 = 声音.载入("音效/乐.wav")
令 效 = 声音.载入("音效/效.wav")
令 坏 = 声音.载入("音效/坏.wav")
打印("通道", 声音.通道们())
打印("播", 声音.播到("乐", 乐), 声音.播到("效", 效), 声音.播到("境", 坏))
打印("在放", 声音.在放(乐), 声音.在放(效), 声音.在放(坏))
声音.通道音量("乐", 0.25)
`);
  const 一后 = 造的.map(e => [e._src, Math.round(e.volume * 1000) / 1000, e.paused]);
  await new Promise(z => setTimeout(z, 40));
  const r2 = j.run(`导入 宿主
导入 声音
宿主.接入({"声音": 真})
令 乐 = 1
令 效 = 2
令 坏 = 3
打印("坏错", 声音.错误(坏) == 空)
打印("坏播", 声音.播放(坏))
声音.主音量(0.5)
声音.静音(真)
声音.静音(假)
声音.停止(效)
`);
  const 二后 = 造的.map(e => [e._src, Math.round(e.volume * 1000) / 1000, e.paused]);
  // 显式选「网页」而上下文只有 createGain：明确报不完整（不静默）
  const r3 = j.run(`导入 宿主
导入 声音
宿主.接入({"声音": 真})
声音.设后端("网页")
尝试：
    声音.建通道("乐", 1)
捕获 异常 为 e：
    打印("网页", e.类型, e.消息)
`);
  收({
    ok: r1.ok && r2.ok && r3.ok,
    err: (r1.error || r2.error || r3.error || {}).message || null,
    out1: r1.stdout, out2: r2.stdout, out3: r3.stdout,
    一后: 一后, 二后: 二后,
  });
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
''')
    assert 结果["ok"], 结果
    assert 结果["out1"].splitlines() == [
        "自动 真", "通道 ['乐', '效', '境']", "播 真 真 真", "在放 真 真 真"], 结果["out1"]
    # 只有 createGain 子集 → 自动回落元素后端；三轨通道用乘法生效
    assert 结果["一后"] == [
        ["音效/乐.wav", 0.25, False],
        ["音效/效.wav", 0.8, False],
        ["音效/坏.wav", 0.4, False],
    ], 结果["一后"]
    # 坏.wav 元素报错 → 回落坏.mp3；主音量 0.5 / 静音还原 / 效号停止
    assert 结果["二后"][2] == ["音效/坏.mp3", 0.5, False], 结果["二后"]
    assert 结果["二后"][0] == ["音效/乐.wav", 0.125, False], 结果["二后"]
    assert 结果["二后"][1] == ["音效/效.wav", 0.4, True], 结果["二后"]
    assert 结果["out2"].splitlines()[:2] == ["坏错 真", "坏播 真"], 结果["out2"]
    行3 = 结果["out3"].strip()
    assert 行3.startswith("网页 运行期错误 平台（页面）：声音的 WebAudio 后端不完整"), 行3


# ---------------------------------------------------------------------------
# 四、微信版《深牢余烬》：资源分包走标准解析、配额 / 存档后端启用、冒烟全过
# ---------------------------------------------------------------------------

微信小游戏 = Path(r"D:\code\微信小游戏\深牢余烬")
#: 外部项目联动判据默认不跑（语言测试与维护中的项目解耦）
外部开关 = os.environ.get("JISHI_EXTERNAL_TESTS") == "1"


@pytest.mark.skipif(not (外部开关 and 微信小游戏.is_dir()) or shutil.which("node") is None,
                    reason="外部项目判据默认跳过（设 JISHI_EXTERNAL_TESTS=1 且本机有微信小游戏工程与 node 才跑）")
def test_微信版深牢余烬_资源分包与存档后端接好且冒烟通过():
    适配 = (Path(__file__).resolve().parents[1] / "templates" / "minigame" / "host" / "adapter.js").read_text(encoding="utf-8")
    游戏 = (微信小游戏 / "game" / "深牢余烬_游戏.jsh").read_text(encoding="utf-8")
    assert '资源.设分包("sfx", "audio")' in 游戏, "游戏没登记音效分包"
    assert '宿主.接入({"平台": "小游戏"' in 游戏 and '"资源": 真' in 游戏 and '"存档": 真' in 游戏, "游戏没启用资源/存档后端"
    assert "实际.indexOf('音效/') === 0" not in 适配, "fetch 垫片不该再改写分包前缀"
    assert "读文本: function" in 适配 and "取: function" in 适配, "适配层缺资源后端"
    assert "配额: function" in 适配 and "建元素: function" in 适配, "适配层缺存档配额 / 声音元素工厂"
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
    assert 数 >= 85, 行[-1]
    assert "audio/sfx/" in 出 and "存档.配额()" in 出, 出[-2000:]


# ---------------------------------------------------------------------------
# 五、文档与语言卡
# ---------------------------------------------------------------------------

def test_文档与语言卡登记齐全():
    规格 = (ROOT / "docs" / "语言规格.md").read_text(encoding="utf-8")
    for 词 in ("设根", "设分包", "解析", "配额", "导出", "导入", "外部写入", "设后端", "建元素"):
        assert 词 in 规格, f"语言规格缺「{词}」"
    卡 = (ROOT / "oracle" / "jishi" / "ai.py").read_text(encoding="utf-8")
    for 词 in ("资源.设根", "资源.设分包", "存档.配额", "存档.导出", "存档.导入", "存档.当",
               "存档.设后端", "声音.设后端", "声音.错误", "OOM"):
        if 词 == "OOM":
            continue
        assert 词 in 卡, f"语言卡缺「{词}」"
    契约 = (ROOT / "docs" / "宿主契约.md").read_text(encoding="utf-8")
    for 词 in ("M309", "设根", "配额", "建元素", "外部写入"):
        assert 词 in 契约, f"宿主契约缺「{词}」"
    路径 = (ROOT / "docs" / "路径图-平台与开放打包.md").read_text(encoding="utf-8")
    assert "M309" in 路径 and "✅ **资源、声音、存档" in 路径, "路径图 M309 没标交付"
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "D162" in 决策 and "M309" in 决策, "设计决策缺 D162"
    日志 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### M309 · 资源、声音、存档" in 日志, "CHANGELOG 缺 M309"
