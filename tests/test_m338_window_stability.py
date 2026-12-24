# -*- coding: utf-8 -*-
"""M338 · 桌面窗口宿主稳定性（桌面营造 D20 / D21 / D27 / D28 / D29）。

| 编号 | 症状 | 修法 |
|---|---|---|
| **D28** | 单实例：第二份**不带参数**启动时头一份收不到「再次启动」 | 接监听线程不再用 `if !收.is_empty()` 吞掉空正文，空正文也回调（要不要理是页面的决定） |
| **D27** | 挂原生菜单栏的窗口关窗偶发崩（3~4/100，exit 127） | 根因是 `muda::Menu` 的裸指针（`dwrefdata`）被 `HashMap::insert` **搬家**后悬空。菜单改 `Box<muda::Menu>` 存（地址稳定）；同窗换菜单先 `remove_for_hwnd` + 手动 `detach_menu_subclass_from_hwnd`（muda 的 Drop 漏解绑子类） |
| **D29** | 单按 Alt → 窗口进系统菜单模态循环（事件延迟/重复） | `SetWindowSubclass` 套一层窗口子类，吃掉 `WM_SYSKEYUP(VK_MENU)` 且 context 位为 0（单按）的消息，不交 `DefWindowProc` |
| **D21** | 事件循环一个进程只跑一次（返回后不能再开窗口/再进循环） | Windows 上 `run_return` 后把 `EventLoop` 还回 `循环槽`（tao `reset_runner` 支持重入）——`等/常驻`返回后可再 `窗口.打开` 再 `等`；macOS/Linux 保持明确契约并给可照做的提示；运行中禁止开窗的提示说清替代出路 |
| **D20** | `图形.准备` 键盘挂整页（吃掉输入框空格/方向键/Tab）；一页只认一块 `#画布` | 键盘钩子默认**限定到画布**（自动 `tabindex=0` + 聚焦），可选 `键盘: "页面"`（全页但输入框/可编辑元素里不理不拦）或 `"关"`；Tab 不再拦截；`画布` 选项给 CSS 选择器，一页多画布可切换 |

## 判据分三层

- **不靠窗口/桌面的硬判据**（三平台）：D28 双进程实测（真实监听线程 + 空参数回调，
  `JISHI_WINDOW_DEBUG=1` 看到「另一个实例来了」）；D20 Node + wasm 实测（默认画布范围、
  输入框不抢键、Tab 不拦、页面/关模式、多画布选择器）；D27/D29/D21 源码结构守卫。
- **真开窗口**（`JISHI_NO_GUI=1` 跳过，CI/全量默认跳过）：D27 300 轮关窗压力、D21
  两轮事件循环、菜单结构回归——在 `docs/打包手工清单.md` 标「待人工」。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

RS = rust_exe_path()
NODE = shutil.which("node")
SHIM = ROOT / "wasm" / "jishi-wasm.js"
WASM = ROOT / "site" / "jishi_wasm.wasm"
无界面 = bool(os.environ.get("JISHI_NO_GUI"))
需要桌面 = pytest.mark.skipif(
    无界面 or not sys.platform.startswith("win"),
    reason="真开原生窗口要桌面环境（CI/全量设 JISHI_NO_GUI=1 跳过）",
)

pytestmark = pytest.mark.skipif(not RS.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")


def _杀进程树(p: subprocess.Popen):
    """杀进程和它的子进程（WebView2 子进程不跟着死，会拖住数据目录/留在后台）。"""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       capture_output=True, timeout=60)
    else:
        p.kill()
    try:
        p.wait(timeout=30)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 一、D28 单实例：空参数也要叫醒头一份
# ---------------------------------------------------------------------------

def _实例文件(名: str) -> Path:
    印 = hashlib.sha256(名.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"jishi-{印}.instance"


def test_单实例空参数也回调再次启动(tmp_path):
    """🔴 D28：第二份**不带任何参数**启动，头一份也必须收到「再次启动」。

    以前接收线程写 `if !收.is_empty() { 回调(收) }` —— 再点一次图标（没参数）正文
    是空串，被整个吞掉，头一份永远叫不醒。修法是空正文也调回调；这里用真监听
    线程 + 两个真进程验证：头一份在 `JISHI_WINDOW_DEBUG=1` 下会打一行
    「另一个实例来了，参数：…」。
    """
    名 = f"m338单实例{os.getpid()}"
    实例 = _实例文件(名)

    头 = tmp_path / "头.jsh"
    头.write_text(
        "导入 窗口\n"
        "导入 时间\n"
        f'打印("我是头一份：", 窗口.单实例("{名}"))\n'
        "时间.睡眠(1.6)\n",
        encoding="utf-8", newline="\n",
    )
    二 = tmp_path / "二.jsh"
    二.write_text(
        "导入 窗口\n"
        f'打印("第二份：", 窗口.单实例("{名}"))\n',
        encoding="utf-8", newline="\n",
    )

    环境 = dict(os.environ, JISHI_WINDOW_DEBUG="1")
    try:
        Popen = subprocess.Popen
        首 = Popen([str(RS), str(头)], cwd=str(tmp_path), stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, text=True, encoding="utf-8",
                   errors="replace", env=环境)
        try:
            # 等头一份真正拿到实例（输出「我是头一份： 真」再发第二份）
            截止 = time.time() + 10
            行们 = []
            while time.time() < 截止:
                行 = 首.stdout.readline()
                if 行:
                    行们.append(行)
                    if "我是头一份： 真" in 行:
                        break
                elif 首.poll() is not None:
                    break
            assert any("我是头一份： 真" in l for l in 行们), \
                f"头一份没抢到单实例身份：{''.join(行们)}{首.stderr.read()}"
            # 第二份：不带任何参数（除了脚本名本身）
            次 = subprocess.run([str(RS), str(二)], cwd=str(tmp_path),
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=30, env=环境)
            assert 次.returncode == 0, (次.stdout + 次.stderr)[:400]
            assert "第二份： 假" in 次.stdout, (次.stdout + 次.stderr)[:400]
            余 = 首.communicate(timeout=30)
            全文 = "".join(行们) + (余[0] or "") + (余[1] or "")
        finally:
            _杀进程树(首)
        assert "另一个实例来了，参数：" in 全文, \
            f"头一份没收到空参数唤醒（D28 回归）：\n{全文[-800:]}"
    finally:
        try:
            实例.unlink()
        except OSError:
            pass


def test_单实例带参数也回调并带出参数(tmp_path):
    """对照：带参数时正文原样交给回调（参数在「另一个实例来了，参数：X」里）。"""
    名 = f"m338单实例参{os.getpid()}"
    实例 = _实例文件(名)
    头 = tmp_path / "头.jsh"
    头.write_text(
        "导入 窗口\n导入 时间\n"
        f'打印("头：", 窗口.单实例("{名}"))\n时间.睡眠(1.6)\n',
        encoding="utf-8", newline="\n",
    )
    二 = tmp_path / "二.jsh"
    二.write_text(
        "导入 窗口\n" f'打印("二：", 窗口.单实例("{名}"))\n',
        encoding="utf-8", newline="\n",
    )
    环境 = dict(os.environ, JISHI_WINDOW_DEBUG="1")
    try:
        首 = subprocess.Popen([str(RS), str(头)], cwd=str(tmp_path),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace", env=环境)
        try:
            行们 = []
            截止 = time.time() + 10
            while time.time() < 截止:
                行 = 首.stdout.readline()
                if 行:
                    行们.append(行)
                    if "头： 真" in 行:
                        break
            assert any("头： 真" in l for l in 行们), "头一份没抢到单实例"
            次 = subprocess.run([str(RS), str(二), "甲", "乙 丙"], cwd=str(tmp_path),
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=30, env=环境)
            assert 次.returncode == 0, (次.stdout + 次.stderr)[:400]
            余 = 首.communicate(timeout=30)
            全文 = "".join(行们) + (余[0] or "") + (余[1] or "")
        finally:
            _杀进程树(首)
        assert "另一个实例来了，参数：甲\n乙 丙" in 全文, 全文[-800:]
    finally:
        try:
            实例.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 二、D20 图形键盘作用域 / 输入框保护 / 多画布选择器（Node + wasm 实测）
# ---------------------------------------------------------------------------

JS_探针 = r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const BYTES = fs.readFileSync(process.argv[3]);
const 模式 = process.argv[4];

function 造画布(id) {
  const 监听 = {};
  const cv = {
    id, width: 0, height: 0, style: {}, clientWidth: 320, clientHeight: 240,
    tabIndex: -1,
    getContext: () => ({
      setTransform() {}, fillRect() {}, fillStyle: "", save() {}, restore() {},
      globalAlpha: 1, lineWidth: 1, font: "", textAlign: "", strokeStyle: "",
    }),
    addEventListener(ev, fn) { (监听[ev] = 监听[ev] || []).push(fn); },
    removeEventListener(ev, fn) { 监听[ev] = (监听[ev] || []).filter((f) => f !== fn); },
    派(ev, e) { for (const fn of (监听[ev] || []).slice()) fn(e); },
    数(ev) { return (监听[ev] || []).length; },
  };
  return cv;
}

async function main() {
  const 甲 = 造画布("甲");
  const 乙 = 造画布("乙");
  const 输入框 = { tagName: "INPUT", isContentEditable: false };
  const 窗监听 = {};
  const 窗 = {
    addEventListener(ev, fn) { (窗监听[ev] = 窗监听[ev] || []).push(fn); },
    removeEventListener(ev, fn) { 窗监听[ev] = (窗监听[ev] || []).filter((f) => f !== fn); },
    派(ev, e) { for (const fn of (窗监听[ev] || []).slice()) fn(e); },
    数(ev) { return (窗监听[ev] || []).length; },
  };
  globalThis.addEventListener = 窗.addEventListener;
  globalThis.removeEventListener = 窗.removeEventListener;
  const doc = {
    querySelector: (s) => ({ "#画布": 甲, "#甲": 甲, "#乙": 乙 }[s] || null),
    querySelectorAll: () => [],
    createElement: () => 造画布("自建"),
    body: { appendChild() {} },
    activeElement: null,
    title: "",
  };
  甲.focus = () => { doc.activeElement = 甲; };
  乙.focus = () => { doc.activeElement = 乙; };

  const j = await JishiWasm.load(BYTES, { doc, raf: () => 0 });
  function 跑(源) {
    const r = j.run(源);
    if (!r.ok) return { ok: false, err: (r.error.title || "") + " " + (r.error.message || "") };
    return { ok: true, out: (r.stdout || "").trim() };
  }
  const 事件 = (键, 目标) => {
    const 拦 = { 值: false };
    return { key: 键, repeat: false, target: 目标, preventDefault() { 拦.值 = true; }, _拦: 拦 };
  };
  const 出 = { 模式 };

  if (模式 === "默认画布") {
    出.首跑 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100})\n打印(图形.按着("a"))\n');
    出.窗键盘监听 = 窗.数("keydown");
    出.甲键盘监听 = 甲.数("keydown");
    出.甲tabIndex = 甲.tabIndex;
    出.焦点在甲 = doc.activeElement === 甲;
    // 在 window 上敲 a：不该进「按着」（键盘限定在画布）
    窗.派("keydown", 事件("a", 窗));
    出.窗敲a = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100})\n打印(图形.按着("a"))\n');
    // 在画布上敲 a：收
    甲.派("keydown", 事件("a", 甲));
    出.甲敲a = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100})\n打印(图形.按着("a"))\n');
    // Tab 不再被拦截（能离开画布）
    doc.activeElement = 甲;
    const 空格 = 事件(" ", 甲); 甲.派("keydown", 空格);
    出.画布空格被拦 = 空格._拦.值;
    const Tab = 事件("Tab", 甲); 甲.派("keydown", Tab);
    出.画布Tab被拦 = Tab._拦.值;
  } else if (模式 === "页面与关") {
    出.页面 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100, "键盘": "页面"})\n打印(图形.按着(" "))\n');
    出.窗键盘监听 = 窗.数("keydown");
    出.甲键盘监听 = 甲.数("keydown");
    // 焦点在输入框：不理、不拦（空格还给页面）
    doc.activeElement = 输入框;
    const 框键 = 事件(" ", 输入框); 窗.派("keydown", 框键);
    出.输入框后 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100, "键盘": "页面"})\n打印(图形.按着(" "))\n');
    出.输入框空格被拦 = 框键._拦.值;
    // 焦点不在输入框：收键并吃掉方向键/空格默认行为
    doc.activeElement = null;
    const 正常 = 事件(" ", 窗); 窗.派("keydown", 正常);
    出.正常后 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100, "键盘": "页面"})\n打印(图形.按着(" "))\n');
    出.正常空格被拦 = 正常._拦.值;
    const Tab = 事件("Tab", 窗); 窗.派("keydown", Tab);
    出.Tab被拦 = Tab._拦.值;
    // 键盘 = 关：解绑，且按键状态清掉
    出.关 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100, "键盘": "关"})\n打印(图形.按着(" "))\n');
    出.关后窗监听 = 窗.数("keydown");
    出.关后甲监听 = 甲.数("keydown");
    const 关后键 = 事件(" ", 窗); 窗.派("keydown", 关后键);
    出.关后按着 = 跑('导入 图形\n图形.准备({"宽": 200, "高": 100, "键盘": "关"})\n打印(图形.按着(" "))\n');
  } else if (模式 === "多画布") {
    出.乙准备 = 跑('导入 图形\n图形.准备({"宽": 111, "高": 77, "画布": "#乙", "键盘": "画布"})\n');
    出.乙宽 = 乙.width; 出.乙高 = 乙.height;
    出.甲宽 = 甲.width;
    出.焦点在乙 = doc.activeElement === 乙;
    出.乙监听 = 乙.数("keydown"); 出.甲监听 = 甲.数("keydown");
    乙.派("keydown", 事件("a", 乙));
    出.乙敲a = 跑('导入 图形\n图形.准备({"宽": 111, "高": 77, "画布": "#乙", "键盘": "画布"})\n打印(图形.按着("a"))\n');
    // 换到 #甲：监听也从乙搬到甲
    出.甲准备 = 跑('导入 图形\n图形.准备({"宽": 90, "高": 60, "画布": "#甲", "键盘": "画布"})\n');
    出.换后甲监听 = 甲.数("keydown"); 出.换后乙监听 = 乙.数("keydown");
    出.换后甲宽 = 甲.width;
    甲.派("keydown", 事件("b", 甲));
    出.甲敲b = 跑('导入 图形\n图形.准备({"宽": 90, "高": 60, "画布": "#甲", "键盘": "画布"})\n打印(图形.按着("b"))\n');
    // 找不到的画布：明确报错（含选择器）
    出.缺 = 跑('导入 图形\n图形.准备({"宽": 90, "高": 60, "画布": "#没有这块"})\n');
  }
  console.log(JSON.stringify(出));
}
main().catch((e) => { console.error(String((e && e.stack) || e)); process.exit(1); });
'''


def _跑探针(tmp_path: Path, 模式: str):
    if not NODE:
        pytest.skip("没有 node")
    if not WASM.is_file():
        pytest.skip("还没构建 wasm（tools/build_wasm.py）")
    探 = tmp_path / "探.js"
    探.write_text(JS_探针, encoding="utf-8", newline="\n")
    r = subprocess.run([NODE, str(探), str(SHIM), str(WASM), 模式],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[:1200]
    行 = [l for l in r.stdout.splitlines() if l.strip().startswith("{")]
    assert 行, (r.stdout + r.stderr)[:800]
    return json.loads(行[-1])


def test_图形键盘默认限定画布_不吃输入框且Tab可离开(tmp_path):
    """D20 核心：默认键盘挂在画布上（自动 tabindex=0 + 聚焦），window 上敲不响应；
    空格在画布上被吃掉默认行为，但 Tab **不再**被拦（能离开画布）。"""
    出 = _跑探针(tmp_path, "默认画布")
    assert 出["首跑"]["ok"] and 出["首跑"]["out"] == "假", 出
    assert 出["窗键盘监听"] == 0, f"默认还挂在 window 上：{出}"
    assert 出["甲键盘监听"] == 1, f"画布上没挂 keydown：{出}"
    assert 出["甲tabIndex"] == 0, f"画布没有 tabindex=0，收不到键盘：{出}"
    assert 出["焦点在甲"], f"准备后画布没拿到焦点：{出}"
    assert 出["窗敲a"]["out"] == "假", f"window 上敲键不该被画布收到：{出['窗敲a']}"
    assert 出["甲敲a"]["out"] == "真", f"画布上敲键该收到：{出['甲敲a']}"
    assert 出["画布空格被拦"] is True, "空格在画布上应 preventDefault（不滚页面）"
    assert 出["画布Tab被拦"] is False, "Tab 不该被拦（键盘用户要能离开画布）"


def test_图形键盘页面模式不抢输入框_可关(tmp_path):
    """键盘=页面（兼容旧全页收键）：焦点在 INPUT/TEXTAREA/SELECT/可编辑元素上时
    **不收键也不 preventDefault**；不留输入框时照旧拦方向键/空格；键盘=关全摘。"""
    出 = _跑探针(tmp_path, "页面与关")
    assert 出["页面"]["ok"], 出
    assert 出["窗键盘监听"] == 1 and 出["甲键盘监听"] == 0, 出
    assert 出["输入框后"]["out"] == "假", f"输入框里敲空格被当成游戏键：{出['输入框后']}"
    assert 出["输入框空格被拦"] is False, "输入框里空格被 preventDefault（吃输入）"
    assert 出["正常后"]["out"] == "真", f"非输入框时页面模式该收键：{出['正常后']}"
    assert 出["正常空格被拦"] is True, "非输入框时空格应 preventDefault"
    assert 出["Tab被拦"] is False, "Tab 不该被拦"
    assert 出["关"]["out"] == "假", f"键盘=关 应清掉按键状态：{出['关']}"
    assert 出["关后窗监听"] == 0 and 出["关后甲监听"] == 0, "键盘=关 没解绑监听"
    assert 出["关后按着"]["out"] == "假"


def test_图形多画布选择器与切换(tmp_path):
    """D20 后半：`画布` 选项给 CSS 选择器 —— 一页多块画布可指定/切换；换画布时
    键盘监听跟着搬；找不到画布要报出「哪个选择器」。"""
    出 = _跑探针(tmp_path, "多画布")
    assert 出["乙准备"]["ok"], 出
    assert [出["乙宽"], 出["乙高"]] == [111, 77], 出
    assert 出["甲宽"] == 0, f"没指定的 #甲 不该被画：{出}"
    assert 出["焦点在乙"], 出
    assert 出["乙监听"] == 1 and 出["甲监听"] == 0, 出
    assert 出["乙敲a"]["out"] == "真", f"#乙 上敲键应收到：{出['乙敲a']}"
    assert 出["甲准备"]["ok"], 出
    assert [出["换后甲监听"], 出["换后乙监听"]] == [1, 0], f"换画布后键盘监听没搬：{出}"
    assert 出["换后甲宽"] == 90, f"切到 #甲 后没画它：{出}"
    assert 出["甲敲b"]["out"] == "真", f"#甲 上敲键应收到：{出['甲敲b']}"
    assert not 出["缺"]["ok"], "不存在的画布选择器居然没报错"
    assert "#没有这块" in 出["缺"]["err"] and "找不到画布" in 出["缺"]["err"], 出["缺"]


# ---------------------------------------------------------------------------
# 三、D27 / D29 / D21 源码结构守卫（真窗口在真机手工清单里验）
# ---------------------------------------------------------------------------

def test_D27_菜单存Box且替换时干净解绑():
    """D27 根因守卫：`muda::Menu` 的裸指针（dwrefdata）不能被 HashMap 搬家。

    - `桌面件.菜单栏/右键` 必须存 `Box<muda::Menu>`（地址稳定）；
    - `设菜单` 替换旧菜单前必须 `卸菜单栏`（remove_for_hwnd + 手动摘子类）；
    - `卸菜单栏` 必须调 `detach_menu_subclass_from_hwnd`（muda 的 Drop 漏了它）。
    """
    src = (ROOT / "rust" / "src" / "native_window.rs").read_text(encoding="utf-8")
    assert "菜单栏: HashMap<u64, Box<muda::Menu>>" in src
    assert "右键: HashMap<u64, Box<muda::Menu>>" in src
    assert "detach_menu_subclass_from_hwnd" in src, "没手动解绑 muda 漏掉的窗口子类"
    assert "fn 卸菜单栏(窗号: u64, mut 菜单: Box<muda::Menu>)" in src
    段 = src[src.index("pub fn 设菜单(窗号: u64"):src.index("/// 把菜单从还在的窗口上")]
    assert "Box::new(建菜单" in 段 and "卸菜单栏(号, 旧)" in 段 and "insert(号, 菜单)" in 段
    # init_for_hwnd 在 Box 上调用（指针是堆地址，搬 HashMap 不影响）
    assert "fn 挂菜单栏(窗号: u64, 菜单: &mut muda::Menu)" in src
    # tao 的 Window::drop 只是 PostMessage 销毁消息 ⇒ 关窗时不能当场 drop 菜单：
    # 先摘子类、放进「退休区」，等 收尾 窗口真销毁后再 drop（D27 的第二层根因）
    assert "static 退休菜单: RefCell<Vec<Box<muda::Menu>>>" in src
    assert "fn 摘菜单(窗号: u64)" in src and "摘菜单(窗号);" in src
    assert "退休菜单.with(|v| v.borrow_mut().clear());" in src


def test_D29_单按Alt拦截存在且只在松键context零():
    """D29 守卫：窗口子类拦截「单按 Alt 的 WM_SYSKEYUP」且只在 context 位为 0 时吃。

    组合键（Alt+F4 / Alt+Tab / 助记符）的按键消息（context=1 或非 VK_MENU）必须放行。
    """
    src = (ROOT / "rust" / "src" / "native_window.rs").read_text(encoding="utf-8")
    assert "mod 单按alt" in src
    段 = src[src.index("mod 单按alt"):src.index("mod 单按alt") + 2600]
    assert "SetWindowSubclass" in 段 and "DefSubclassProc" in 段
    assert "RemoveWindowSubclass" in 段
    assert "msg == WM_SYSKEYUP && wparam == VK_MENU" in 段
    assert "(1 << 29)" in 段, "没看 context 位（会把 Alt+F4 之类组合键的松键也吃掉）"
    assert "单按alt::装(窗口.hwnd())" in src, "建窗口后没装 Alt 拦截子类"
    assert "单按alt::卸(窗.hwnd())" in src, "关窗时没摘子类"
    # 子窗口（WebView2）收到的那条也要拦：消息钩子安装在 EventLoop 上
    assert "with_msg_hook" in src and "单按alt::消息要吃掉" in src, \
        "没装 EventLoop 消息钩子（只套顶层子类拦不到有焦点的 WebView2 子窗口）"


def test_D21_Windows事件循环可重入且非Windows保持明确契约():
    """D21 守卫：Windows 上 `等` 返回后把 EventLoop 放回 `循环槽`（并清 跑过/运行中）；
    `借循环` 区分「正在运行」与「已跑过不能再开」两句人话；其它平台不放回（老契约）。"""
    src = (ROOT / "rust" / "src" / "native_window.rs").read_text(encoding="utf-8")
    assert "运行中: bool" in src
    assert "循环件 { 循环: Some(循环), 跑过: false, 运行中: false }" in src
    assert "事件循环正在运行：不能在事件循环回调" in src
    assert "这个平台上事件循环一个进程只跑一次" in src
    # 等 的收尾：Windows 分支放回循环并清标记
    段 = src[src.index("M338（D21）：Windows 上把事件循环"):]
    段 = 段[:段.index("0\n}", 0)] if False else 段[:1600]
    assert '#[cfg(target_os = "windows")]' in 段
    assert "件.循环 = Some(循环);" in 段
    assert "件.跑过 = false;" in 段
    assert "件.运行中 = false;" in 段
    assert '#[cfg(not(target_os = "windows"))]' in 段 and "drop(循环)" in 段


# ---------------------------------------------------------------------------
# 四、真窗口项（JISHI_NO_GUI=1 跳过；有桌面机器上单独跑 / 手工清单）
# ---------------------------------------------------------------------------

def _写压力页(tmp_path: Path):
    (tmp_path / "页.html").write_text(
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>m338</title></head>"
        "<body>m338</body></html>", encoding="utf-8", newline="\n")


@需要桌面
def test_带原生菜单窗口关窗_压力300轮不崩(tmp_path):
    """D27 压力：带原生菜单栏的窗口「开 → 关」300 轮，退出码只许 0/1（旧 3~4/100
    会 exit 127 / 崩进程）。修复前判据本机无法复现（WebView2 建窗挂住），
    留真桌面环境跑——见 `docs/打包手工清单.md`。"""
    _写压力页(tmp_path)
    脚本 = tmp_path / "压.jsh"
    脚本.write_text(
        "导入 窗口\n"
        '令 窗 = 窗口.打开({"页面": "页.html", "标题": "m338压", "宽": 200, "高": 150})\n'
        '窗口.设菜单([{"标签": "文件", "子项": [{"标签": "退出", "动作": "退出"}]}])\n'
        "令 拍 = [0]\n"
        "函数 每拍()：\n"
        "    拍[0] = 拍[0] + 1\n"
        "    如果 拍[0] >= 2：\n"
        "        窗口.全部关闭()\n"
        "窗口.常驻(每拍, 20)\n",
        encoding="utf-8", newline="\n",
    )
    环境 = dict(os.environ, JISHI_WINDOW_DEBUG="1")
    坏 = []
    for 轮 in range(300):
        p = subprocess.Popen([str(RS), str(脚本)], cwd=str(tmp_path),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", env=环境)
        全文 = ""
        try:
            码 = p.wait(timeout=30)
            全文 = p.stdout.read() if p.stdout else ""
        except subprocess.TimeoutExpired:
            _杀进程树(p)
            坏.append((轮, "超时", 全文[-300:]))
            break
        finally:
            _杀进程树(p)
        if 码 not in (0, 1):
            坏.append((轮, 码, 全文[-500:]))
            if len(坏) >= 3:
                break
    assert not 坏, f"带原生菜单栏关窗崩了（D27）：{坏}"


@需要桌面
def test_事件循环返回后能再开窗再进循环(tmp_path):
    """D21 真机验收：`窗口.常驻` 返回后再 `窗口.打开` 第二扇窗、再进一次循环。"""
    _写压力页(tmp_path)
    脚本 = tmp_path / "两轮.jsh"
    脚本.write_text(
        "导入 窗口\n"
        '令 一 = 窗口.打开({"页面": "页.html", "标题": "m338一"})\n'
        "令 拍一 = [0]\n"
        "函数 一每拍()：\n"
        "    拍一[0] = 拍一[0] + 1\n"
        "    如果 拍一[0] >= 2：\n"
        "        窗口.全部关闭()\n"
        "窗口.常驻(一每拍, 20)\n"
        '打印("第一轮返回")\n'
        '令 二 = 窗口.打开({"页面": "页.html", "标题": "m338二"})\n'
        "令 拍二 = [0]\n"
        "函数 二每拍()：\n"
        "    拍二[0] = 拍二[0] + 1\n"
        "    如果 拍二[0] >= 2：\n"
        "        窗口.全部关闭()\n"
        "窗口.常驻(二每拍, 20)\n"
        '打印("第二轮返回")\n',
        encoding="utf-8", newline="\n",
    )
    p = subprocess.Popen([str(RS), str(脚本)], cwd=str(tmp_path),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    try:
        出, _ = p.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        _杀进程树(p)
        pytest.fail("两轮事件循环超时（D21 回归）")
    finally:
        _杀进程树(p)
    assert p.returncode == 0, 出[:800]
    assert "第一轮返回" in 出 and "第二轮返回" in 出, 出[:800]
