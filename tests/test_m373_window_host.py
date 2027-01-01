# -*- coding: utf-8 -*-
"""M373 · 窗口宿主稳定性与 IPC 契约（E 段第三站，无语法变更）。

判据照 `docs/路径图-0.4.x.md` §30.3 与 D230：

1. **常驻泵与退出**：`窗口.常驻` 的拍事件合并（`在途` 标志）—— `每拍` 里阻塞的
   `处理一轮(1, 20)` 不再把 `评估JS` 回调 / `调用页面` / 关窗事件压在越来越长的队列后面；
   收尾期不再调 `每拍`；`系统.退出(码)` 两宿主（+ wasm 明确报错）同口径。
2. **`窗口.调用页面` 契约**：页面没就绪就排队（`PageLoadEvent::Finished` 或
   `宿主事件就绪` 后补发）；送达走 `evaluate_script_with_callback`，可选第 4 参 `回调`
   收回执 JSON（`{"成功":真}` / `{"成功":假,"原因":…}`）；没接住打 stderr 警告；
   返回 `假` 口径不变；文档/卡面写清纯 JS `__jishiWin` 契约与注册时机。
3. **状态与构造**：`在运行` 请求关闭后立刻 `假`（`关窗中集` 优先于 `窗们`）；
   `打开` 的 `x`/`y` 初始位置；D27 菜单 Box + 退休区、D28 单实例空参数回调、
   D16/D18 宿主事件口与空载荷实参（M338/M339 回归守卫）。
4. **端口**：`HTTP服务端.空闲端口()` 避开系统保留（<1024）/ Windows 排除端口范围，
   候选实测绑定（两宿主）；文档建议动态端口、不写死 18979/18980。

⚠️ 真开原生窗口的验收（`每拍` 里阻塞 `处理一轮(1, 20)` 时 `评估JS`/`调用页面`/
`窗口.关闭`、自建 HTTP 服务页面、`系统.退出` 退出码、推送延迟 P95 ≤20ms）在
`JISHI_NO_GUI=1`（CI 与全量）时跳过；它们登记在 `docs/打包手工清单.md` 第九节，
由有桌面的机器单独跑（本自动化环境 WebView2 建窗会挂住，**跳过不等于验过**）。
D27 300 轮 0 崩沿用 `tests/test_m338_window_stability.py::test_带原生菜单窗口关窗_压力300轮不崩`
（同受 `JISHI_NO_GUI=1` 跳过）；桌面营造 `冒烟_真窗` / `真窗_发布` / `冒烟_窗口` 回归
与磐石 0.1.1 `推送延迟 P95 ≤20ms` 见手工清单第九节。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

RUST = rust_exe_path()
NODE = shutil.which("node")
WASM = ROOT / "site" / "jishi_wasm.wasm"
SHIM = ROOT / "site" / "jishi-wasm.js"
原生源 = ROOT / "rust" / "src" / "native_window.rs"
窗口源 = ROOT / "rust" / "src" / "stdlib" / "window.rs"
服务端源 = ROOT / "rust" / "src" / "stdlib" / "server.rs"
系统源 = ROOT / "rust" / "src" / "stdlib" / "system.rs"
单实例源 = ROOT / "rust" / "src" / "single_instance.rs"

无界面 = bool(os.environ.get("JISHI_NO_GUI"))
需要桌面 = pytest.mark.skipif(
    无界面 or not sys.platform.startswith("win"),
    reason="真开原生窗口要桌面环境（CI/全量设 JISHI_NO_GUI=1 跳过；手工清单第九节）",
)

pytestmark = pytest.mark.skipif(
    not RUST.is_file(),
    reason="没有 Rust 宿主（先 cd rust && cargo build --release）",
)


def _env() -> dict:
    e = dict(os.environ)
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    e.setdefault("JISHI_NO_GUI", "1")
    return e


def _跑(命令, cwd=None, timeout=120, 环境=None):
    r = subprocess.run([str(x) for x in 命令], cwd=str(cwd) if cwd else str(ROOT),
                       env=环境 or _env(), capture_output=True, timeout=timeout,
                       input=b"")
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _写(tmp_path: Path, 名: str, 源: str) -> Path:
    p = tmp_path / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return p


def _跑两宿主(tmp_path: Path, 源: str, 名: str = "程序.jsh", timeout=120):
    f = _写(tmp_path, 名, 源)
    rs = _跑([RUST, 名], cwd=tmp_path, timeout=timeout)
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", 名], cwd=tmp_path, timeout=timeout)
    return rs, py


def _源(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 一、系统.退出（Rust / Python / wasm）
# ---------------------------------------------------------------------------

def test_系统退出两宿主退出码与缓冲(tmp_path: Path):
    """`系统.退出(码)`：退出码 0–255、默认 0；退出前刷缓冲（刚打印的那行不丢）；
    越界 / 类型错两宿主同句。"""
    rs, py = _跑两宿主(tmp_path, '''导入 系统
打印("退出前")
系统.退出(7)
打印("不该到这")
''')
    assert rs[0] == 7 and rs[1] == "退出前\n" and rs[2] == "", rs
    assert py[0] == 7 and py[1] == "退出前\n" and py[2] == "", py

    # 默认退出码 0
    f = _写(tmp_path, "默认.jsh", "导入 系统\n打印(\"好\")\n系统.退出()\n")
    a = _跑([RUST, f.name], cwd=tmp_path)
    b = _跑([sys.executable, "-m", "oracle.jishi.cli", f.name], cwd=tmp_path)
    assert a[0] == 0 and a[1] == "好\n", a
    assert b[0] == 0 and b[1] == "好\n", b

    # 错误：越界 256 / 负数 / 文本 / 布尔
    f2 = _写(tmp_path, "错.jsh", '''导入 系统
尝试：
    系统.退出(256)
捕获 异常 为 e：
    打印("范围:", 文本(e))
尝试：
    系统.退出(-1)
捕获 异常 为 e：
    打印("负:", 文本(e))
尝试：
    系统.退出("三")
捕获 异常 为 e：
    打印("文:", 文本(e))
尝试：
    系统.退出(真)
捕获 异常 为 e：
    打印("布尔:", 文本(e))
打印("完")
''')
    a2 = _跑([RUST, f2.name], cwd=tmp_path)
    b2 = _跑([sys.executable, "-m", "oracle.jishi.cli", f2.name], cwd=tmp_path)
    assert a2[0] == 0 and b2[0] == 0, (a2, b2)
    for 出 in (a2[1], b2[1]):
        assert "「退出」的退出码要在 0–255 之间，现在是 256" in 出, 出
        assert "「退出」的退出码要在 0–255 之间，现在是 -1" in 出, 出
        assert "「退出」的退出码要给整数（0–255），给的是文本" in 出, 出
        assert "「退出」的退出码要给整数（0–255），给的是布尔" in 出, 出
        assert 出.strip().endswith("完"), 出
    for 出 in (a2[1], b2[1]):
        assert "E2005" in 出 and "E2002" in 出, 出
        assert "错.jsh:3:10" in 出, 出


def test_系统退出_wasm页面明确报错不杀进程(tmp_path: Path):
    """页面（wasm）里 `系统.退出` 不能结束宿主进程：明确报错并指路 `窗口.关闭`。"""
    if not NODE or not WASM.is_file() or not SHIM.is_file():
        pytest.skip("没有 node / wasm 素材（tools/build_wasm.py）")
    探 = _写(tmp_path, "探.js", r'''
const fs = require("fs");
const JishiWasm = require(process.argv[2]);
const BYTES = fs.readFileSync(process.argv[3]);
(async () => {
  const j = await JishiWasm.load(BYTES, { doc: { title: "", body: { innerText: "" } }, raf: () => 0 });
  const r = j.run('导入 系统\n系统.退出(1)\n');
  const er = r.error || {};
  console.log(JSON.stringify({ ok: r.ok, err: ((er.title || "") + " " + (er.message || "")), hint: er.hint || "" }));
})().catch((e) => { console.error(String(e && e.stack || e)); process.exit(1); });
''')
    r = _跑([NODE, str(探), str(SHIM), str(WASM)], timeout=120)
    assert r[0] == 0, (r[1], r[2])[:800]
    行 = [l for l in r[1].splitlines() if l.strip().startswith("{")]
    assert 行, r[1][:800]
    d = json.loads(行[-1])
    assert d["ok"] is False, d
    assert "页面里不能结束宿主进程" in d["err"] or "不能结束" in d["err"], d
    全 = d["err"] + " " + d.get("hint", "")
    assert "窗口.关闭" in 全, d
    assert "系统.退出" in 全, d


# ---------------------------------------------------------------------------
# 二、空闲端口（避开保留 / 排除端口 + 实测绑定）
# ---------------------------------------------------------------------------

def _排除范围():
    if os.name != "nt":
        return []
    try:
        r = subprocess.run(
            ["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=tcp"],
            capture_output=True, timeout=10)
    except Exception:
        return []
    出 = []
    for 行 in r.stdout.decode("utf-8", "replace").splitlines():
        数 = [int(x) for x in 行.split() if x.isdigit()]
        if len(数) >= 2 and 数[0] > 0 and 数[0] <= 65535 and 数[0] <= 数[1] <= 65535:
            出.append((数[0], 数[1]))
    return 出


def test_空闲端口避开保留与排除且可绑定两宿主(tmp_path: Path):
    """`空闲端口()` 给 1024–65535、不在系统排除范围、且真能 `启动非阻塞` 绑上。"""
    源 = '''导入 HTTP服务端
函数 处理(请求):
    返回 HTTP服务端.构造响应(200, "ok", "text/plain")
令 出 = []
遍历 i 在 范围(24)：
    令 p = HTTP服务端.空闲端口()
    令 服 = HTTP服务端.启动非阻塞(p, 处理)
    令 口 = 服.端口()
    服.关闭()
    出.追加([p, 口])
打印(出)
'''
    f = _写(tmp_path, "端口.jsh", 源)
    rs = _跑([RUST, f.name], cwd=tmp_path)
    py = _跑([sys.executable, "-m", "oracle.jishi.cli", f.name], cwd=tmp_path)
    排除 = _排除范围()
    for 名, r in (("Rust", rs), ("Python", py)):
        assert r[0] == 0, (名, r)
        行 = [l for l in r[1].splitlines() if l.strip()]
        assert 行, (名, r)
        对们 = json.loads(行[-1].replace("'", '"'))
        assert len(对们) == 24, (名, 对们)
        for p, 实 in 对们:
            assert isinstance(p, int) and 1024 <= p <= 65535, (名, p)
            assert 实 == p, (名, p, 实)
            for 起, 止 in 排除:
                assert not (起 <= p <= 止), f"{名} 空闲端口落进排除范围 {起}-{止}：{p}"


def test_空闲端口文档建议动态端口且不写死18979_18980():
    from oracle.jishi.ai import build_lang_spec

    卡 = build_lang_spec()
    docs = " ".join(卡.get("module_docs", {}).get("HTTP服务端", []))
    py_doc = _源(ROOT / "oracle" / "jishi" / "stdlib" / "HTTP服务端.py")
    spec = _源(ROOT / "docs" / "语言规格.md")
    assert "空闲端口" in py_doc and "排除" in py_doc and "实测绑定" in py_doc
    assert "18979" in py_doc and "18980" in py_doc
    assert "18979" in spec and "空闲端口" in spec
    assert "端口别写死" in spec
    # 文档/规格都指了动态端口
    assert "空闲端口()" in spec and "启动(0" in spec


# ---------------------------------------------------------------------------
# 三、native_window.rs 结构守卫：拍合并 / 调用页面契约 / 状态与构造
# ---------------------------------------------------------------------------

def test_常驻拍合并防积压守卫():
    src = _源(原生源)
    # M373：拍状态 + 条件变量控制（回调完成之后才允许下一拍）
    assert "struct 拍态 {" in src and "在途: bool" in src and "停: bool" in src
    assert "let 拍控 = std::sync::Arc::new((" in src
    assert "std::sync::Condvar::new()" in src
    assert "等.wait(g)" in src and "等.wait_timeout(g, 下一次 - 现)" in src, \
        "定时线程没有等回调完成（会淹没事件队列，饿死评估JS回调/关窗事件）"
    assert "g.在途 = true;" in src and "g.在途 = false;" in src
    assert "下一次 = std::time::Instant::now() + 隔时;" in src
    # 拍分支：先 call_value 调回调，**之后**才清在途并 notify（窗口消息/回执先走）
    i = src.index("Event::UserEvent(事件::拍) => {")
    段 = src[i:i + 900]
    assert "执行器.call_value(回调.clone(), Vec::new())" in 段
    assert "常驻回调报错" in 段
    assert "g.在途 = false;" in 段 and "等.notify_all();" in 段
    assert 段.index("call_value") < 段.index("g.在途 = false"), "应在回调返回后才清在途"
    assert "if !有窗口()" in 段
    # 收尾停定时线程也要 notify（否则 join 卡住）
    i = src.index("// 停定时线程（幂等：它自己也会因 send 失败退出）。")
    段2 = src[i:i + 400]
    assert "g.停 = true;" in 段2 and "等.notify_all();" in 段2


def test_调用页面就绪排队与回执守卫():
    src = _源(原生源)
    # 页面加载状态跟踪（wry on_page_load + 事件）
    assert ".with_on_page_load_handler(" in src
    assert "wry::PageLoadEvent::Started" in src and "wry::PageLoadEvent::Finished" in src
    assert "事件::页面开始(窗号)" in src and "事件::页面加载完(窗号)" in src
    assert "static 页面已加载: RefCell<std::collections::HashSet<u64>>" in src
    # 调用单独一类事件 + 待发项两类
    assert "调用(u64, String, String, Option<u64>)," in src
    assert "调用结果(u64, Option<u64>, String, String)," in src
    assert "enum 待发项 {" in src and "调用 {" in src
    # 调用页面签名带回调 + 窗口正在关闭返回假
    i = src.index("pub fn 调用页面(")
    段 = src[i:i + 800]
    assert "回调: Option<crate::Val>" in 段
    assert "正在关闭" in 段
    # 发调用：没就绪先排队；就绪走 evaluate_script_with_callback
    i = src.index("fn 发调用(")
    段 = src[i:i + 2600]
    assert "页面还没就绪" in 段 and "待发项::调用" in 段
    assert "evaluate_script_with_callback" in 段
    assert '\\"成功\\": true' in 段 and '\\"原因\\"' in 段, "JS 回执没带 成功/原因 字段"
    assert "页面没有定义 window.__jishiWin" in 段
    assert "window.__jishiWin 返回了假" in 段
    # 回执：警告不静默 + 宿主回调（调一参）
    i = src.index("Event::UserEvent(事件::调用结果(")
    段 = src[i:i + 1200]
    assert "[窗口] 警告：窗口 {窗号} 没接住宿主事件「调用」" in 段
    assert "调用成功判定(&结果)" in 段
    assert "调用回调.with" in 段 and "调一参(" in 段
    # 补发积压：页面加载完只补调用、宿主事件就绪补全部
    assert "fn 补发积压(窗号: u64, 只要调用: bool)" in src
    assert "补发积压(号, true);" in src
    assert "补发积压(窗号, false);" in src
    # 关窗清理页面加载状态 / 调用回调
    i = src.index("fn 关掉(窗号: u64) -> bool {")
    段 = src[i:i + 1600]
    assert "页面已加载.with" in 段 and "调用回调.with" in 段
    # 事件循环收尾也清
    assert "页面已加载.with(|c| c.borrow_mut().clear());" in src
    assert "调用回调.with(|c| c.borrow_mut().clear());" in src
    # 宿主事件口 "调用" 仍触发（D16）
    i = src.index("Event::UserEvent(事件::调用(窗号, 函数名, 信封, 回调号)) => {")
    段 = src[i:i + 500]
    assert '触发宿主事件("调用", &信封' in 段


def test_调用页面两宿主签名与Python文档守卫():
    rs = _源(窗口源)
    assert 'need_range("调用页面", args, 2, 4)?;' in rs
    assert '「调用页面」的回调要给函数（或省略）' in rs
    assert "调用页面(句柄, &事件, &载荷, 回调)" in rs
    assert "fn 调用页面(\n    句柄: i128,\n    事件名: &str,\n    载荷: &str,\n    回调: Option<Val>,\n)" in rs or \
        "fn 调用页面(句柄: i128, 事件名: &str, 载荷: &str, 回调: Option<Val>)" in rs
    py = _源(ROOT / "oracle" / "jishi" / "stdlib" / "窗口.py")
    assert "def 调用页面(句柄, 事件名, 载荷=None, 回调=None) -> bool:" in py
    assert "__jishiWin" in py and "宿主事件就绪" in py and "页面文档加载完" in py
    # 语言卡 / 规格 / 标准库文档都写明 M373 契约
    from oracle.jishi.ai import build_lang_spec, render_ai_card

    卡 = build_lang_spec()
    窗 = next(m for m in 卡["stdlib"] if m["module"] == "窗口")
    名们 = [f["name"] for f in 窗["functions"]]
    assert "调用页面" in 名们 and len(名们) == 41, len(名们)
    卡文 = render_ai_card()
    assert "调用页面(句柄, 事件名, 文本, 回调?)" in 卡文, "语言卡没写第 4 参回调"
    assert "宿主事件就绪" in 卡文 and "页面没就绪" in 卡文
    assert "常驻每拍不饿死窗口事件" in 卡文
    assert "端口别写死" in 卡文 and "空闲端口" in 卡文
    spec = _源(ROOT / "docs" / "语言规格.md")
    assert "调用页面(句柄, 事件名, 文本, 回调?)" in spec
    assert "文档加载完成前" in spec and "宿主事件就绪" in spec


def test_状态与构造回归守卫():
    src = _源(原生源)
    # 在运行：先看关窗中集（请求关闭立刻假），再看窗们
    i = src.index("pub fn 在运行(窗号: u64) -> bool {")
    段 = src[i:i + 500]
    assert "关窗中集()" in 段 and "窗们.with" in 段
    assert 段.index("关窗中集()") < 段.index("窗们.with"), "在运行应先判关窗中集"
    # 请求关闭：先插入关窗中集再 send_event；被托盘拦下后清标记（事件处理里）
    i = src.index("pub fn 请求关闭(窗号: u64, 强制: bool) -> bool {")
    段 = src[i:i + 1700]
    assert "g.insert(实号);" in 段 and "事件::关窗(窗号, 强制)" in 段
    assert 段.index("g.insert(实号);") < 段.index("事件::关窗(窗号, 强制)")
    # 打开 x/y：外观.位置 -> 建窗口 with_position
    assert "pub 位置: Option<(f64, f64)>" in src
    assert ".with_position(tao::dpi::LogicalPosition::new(x, y))" in src
    w = _源(窗口源)
    assert "crate::native_window::外观 { 无边框, 可调整, 最小宽, 最小高, 位置 }" in w
    assert '取坐标(选项, "x")?' in w and '取坐标(选项, "y")?' in w
    # D27 原生菜单生命周期（M338 修复保留）
    assert "菜单栏: HashMap<u64, Box<muda::Menu>>" in src
    assert "static 退休菜单: RefCell<Vec<Box<muda::Menu>>>" in src
    assert "detach_menu_subclass_from_hwnd" in src
    # D28 单实例空正文也回调
    si = _源(单实例源)
    assert "回调(收);" in si and "if !收.is_empty() {" not in si
    # D16 宿主事件白名单与空载荷实参契约（M339）
    for 名 in ("菜单", "拖放", "托盘", "托盘单击", "托盘双击", "再次启动", "调用",
              "关闭前", "通知点击", "页面消息"):
        assert f'"{名}"' in w, 名
    i = src.index("fn 调一参<H: crate::BuiltinHost")
    段 = src[i:i + 700]
    assert "vec![crate::Val::Str(参.into())]" in 段, "空载荷也应传空串实参（不省略）"
    assert "函数形参数(&f)" in 段


def test_系统退出与端口实现三处守卫():
    for 文本, 关键 in (
        (_源(系统源), '"退出" => |args: &[Val]'),
        (_源(系统源), "两条缓冲"),
        (_源(系统源), "std::process::exit(码)"),
        (_源(系统源), "页面里不能结束宿主进程"),
        (_源(服务端源), "fn 挑空闲端口() -> Result<u16, String>"),
        (_源(服务端源), "fn 是排除端口(端口: u16) -> bool"),
        (_源(服务端源), "excludedportrange"),
        (_源(服务端源), "非阻塞"),  # 文档里有说明（别删）
    ):
        assert 关键 in 文本, 关键
    py = _源(ROOT / "oracle" / "jishi" / "stdlib" / "系统.py")
    assert '"退出"' in py and "def 退出(码: int = 0) -> None:" in py
    assert "_os._exit(int(码))" in py
    hp = _源(ROOT / "oracle" / "jishi" / "stdlib" / "HTTP服务端.py")
    assert "def _排除端口范围() -> list:" in hp
    assert "def 空闲端口() -> int:" in hp
    assert "20000 + ((态 >> 8) % 40000)" in hp
    # 生成器产物 / 语言卡含系统.退出与 64/767
    from oracle.jishi.ai import build_lang_spec

    卡 = build_lang_spec()
    系 = next(m for m in 卡["stdlib"] if m["module"] == "系统")
    assert "退出" in [f["name"] for f in 系["functions"]]
    # M374：767→769；M375：769→778（数据库.能打开 + 日志结构化日志 8 个）；规格规模数字仍要同步
    assert "778" in _源(ROOT / "docs" / "语言规格.md")
    rs_sig = _源(ROOT / "rust" / "src" / "stdlib_sigs.rs")
    assert '"退出"' in rs_sig
    ld = _源(ROOT / "rust" / "src" / "langdata.rs")
    assert "退出" in ld


# ---------------------------------------------------------------------------
# 四、真窗口验收（JISHI_NO_GUI=1 跳过；见 docs/打包手工清单.md 第九节）
# ---------------------------------------------------------------------------

@需要桌面
def test_真窗口_常驻阻塞处理一轮时评估JS调用页面与关窗不饿死(tmp_path: Path):
    """磐石 0.4.1 三个 P1 的真窗口回归（一条脚本覆盖）：

    - `每拍` 里 `服.处理一轮(1, 20)` 阻塞 20ms（间隔 8 → 夹到 10ms，旧实现队列只增不减）；
    - 步 30 `评估JS` 的回调必须仍到达（旧：被饿死）；
    - 步 50 `调用页面(..., 回调)` 对**自建 HTTP 服务**托的纯 JS 页面必须送达且回执成功
      （旧：返回真但 `__jishiWin` 从不被调用）；
    - 步 90 `窗口.关闭(句柄)`（正常关闭，非强制）必须让 `常驻` 正常返回（旧：卡死）。
    """
    页 = ("<!doctype html><meta charset=utf-8><script>"
          "window.__events=[];"
          "window.__jishiWin=function(e,p){window.__events.push([e,p]);return true;};"
          "window.addEventListener('load',function(){try{window.ipc.postMessage("
          "JSON.stringify({op:'宿主事件就绪'}));}catch(_){}});"
          "</script><h1>m373</h1>")
    (tmp_path / "页.html").write_text(页, encoding="utf-8", newline="\n")
    脚本 = _写(tmp_path, "探.jsh", '''导入 HTTP服务端
导入 窗口
导入 文件
令 页 = 文件.读文本("页.html")
函数 处理(请求):
    如果 请求["路径"] == "/":
        返回 HTTP服务端.构造响应(200, 页, "text/html; charset=utf-8")
    返回 HTTP服务端.构造响应(404, "no", "text/plain")
令 口 = HTTP服务端.空闲端口()
令 服 = HTTP服务端.启动非阻塞(口, 处理)
令 h = 窗口.打开({"服务": "http://127.0.0.1:" + 文本(口) + "/", "标题": "m373", "宽": 520, "高": 380})
令 状 = {"步": 0, "评估": "未到", "调用": "未到", "关后": -1}
函数 评回(文):
    状["评估"] = 文
函数 调回(回执):
    状["调用"] = 回执
函数 每拍():
    状["步"] = 状["步"] + 1
    服.处理一轮(1, 20)
    如果 状["步"] == 30:
        窗口.评估JS(h, "1+2", 评回)
    如果 状["步"] == 50:
        窗口.调用页面(h, "推送", "载荷甲", 调回)
    如果 状["步"] == 90:
        窗口.关闭(h)
        状["关后"] = 窗口.在运行(h)
    如果 状["步"] > 400:
        窗口.强制关闭(h)
窗口.常驻(每拍, 8)
打印("评估", 状["评估"])
打印("调用", 状["调用"])
打印("关后", 状["关后"])
''')
    r = _跑([RUST, 脚本.name], cwd=tmp_path, timeout=90)
    assert r[0] == 0, (r[1] + r[2])[-1200:]
    评行 = [l for l in r[1].splitlines() if l.startswith("评估 ")]
    调行 = [l for l in r[1].splitlines() if l.startswith("调用 ")]
    assert 评行 and '"成功":true' in 评行[-1].replace(" ", ""), r[1]
    assert 调行 and '"成功":true' in 调行[-1].replace(" ", ""), r[1]
    assert '"成功":false' not in 调行[-1], r[1]
    assert "关后 假" in r[1], r[1]


@需要桌面
def test_真窗口_调用页面无handler回调假且stderr警告(tmp_path: Path):
    """自建 HTTP 服务纯 JS 页**没定义** `__jishiWin`：`调用页面` 回调收到 `{"成功":假,…}`，
    stderr 有 `[窗口] 警告`（不静默）。"""
    页 = "<!doctype html><meta charset=utf-8><h1>无处理函数</h1>"
    (tmp_path / "无.html").write_text(页, encoding="utf-8", newline="\n")
    脚本 = _写(tmp_path, "探.jsh", '''导入 HTTP服务端
导入 窗口
导入 文件
令 页 = 文件.读文本("无.html")
函数 处理(请求):
    返回 HTTP服务端.构造响应(200, 页, "text/html; charset=utf-8")
令 口 = HTTP服务端.空闲端口()
令 服 = HTTP服务端.启动非阻塞(口, 处理)
令 h = 窗口.打开({"服务": "http://127.0.0.1:" + 文本(口) + "/", "标题": "m373无", "宽": 400, "高": 300})
令 状 = {"步": 0, "回": "未到"}
函数 调回(回执):
    状["回"] = 回执
函数 每拍():
    状["步"] = 状["步"] + 1
    服.处理一轮(1, 20)
    如果 状["步"] == 30:
        窗口.调用页面(h, "推送", "x", 调回)
    如果 状["步"] == 90:
        窗口.关闭(h)
    如果 状["步"] > 200:
        窗口.强制关闭(h)
窗口.常驻(每拍, 8)
打印("回", 状["回"])
''')
    r = _跑([RUST, 脚本.name], cwd=tmp_path, timeout=90)
    assert r[0] == 0, (r[1] + r[2])[-800:]
    文 = r[1].strip().splitlines()[-1] if r[1].strip() else ""
    assert "成功" in 文 and "false" in 文 and "原因" in 文, r
    assert "[窗口] 警告" in r[2] and "没接住宿主事件「调用」" in r[2], r[2][-600:]


@需要桌面
def test_真窗口_系统退出码从常驻回调生效(tmp_path: Path):
    """`窗口.常驻(每拍)` 里 `系统.退出(7)`：进程立刻以 7 退出（不靠关窗 / 收尾）。"""
    (tmp_path / "页.html").write_text("<!doctype html><meta charset=utf-8><h1>退</h1>",
                                      encoding="utf-8", newline="\n")
    脚本 = _写(tmp_path, "退.jsh", '''导入 窗口
导入 系统
令 h = 窗口.打开({"页面": "页.html", "标题": "m373退", "宽": 400, "高": 300})
令 步 = [0]
函数 每拍():
    步[0] = 步[0] + 1
    如果 步[0] >= 3:
        系统.退出(7)
窗口.常驻(每拍, 20)
''')
    r = _跑([RUST, 脚本.name], cwd=tmp_path, timeout=60)
    assert r[0] == 7, r


@需要桌面
def test_真窗口_在运行立刻假与打开xy(tmp_path: Path):
    """D17 回归：`窗口.关闭` 后同拍 `在运行` 为假（正常关闭）；`打开` 的 x/y 生效。"""
    (tmp_path / "页.html").write_text("<!doctype html><meta charset=utf-8><h1>x</h1>",
                                      encoding="utf-8", newline="\n")
    脚本 = _写(tmp_path, "位.jsh", '''导入 HTTP服务端
导入 窗口
令 h = 窗口.打开({"页面": "页.html", "标题": "m373位", "宽": 420, "高": 300, "x": 120, "y": 90})
令 几 = 窗口.读几何(h)
打印("位", 几["x"], 几["y"])
令 步 = [0]
函数 每拍():
    步[0] = 步[0] + 1
    如果 步[0] == 5:
        窗口.关闭(h)
        打印("即假", 窗口.在运行(h))
    如果 步[0] > 60:
        窗口.强制关闭(h)
窗口.常驻(每拍, 20)
''')
    r = _跑([RUST, 脚本.name], cwd=tmp_path, timeout=90)
    assert r[0] == 0, (r[1] + r[2])[-800:]
    行 = r[1].splitlines()
    位 = [l for l in 行 if l.startswith("位 ")]
    assert 位, r[1]
    xs = [float(x) for x in 位[-1].split()[1:3]]
    assert abs(xs[0] - 120) <= 24 and abs(xs[1] - 90) <= 24, 位[-1]
    assert "即假 假" in r[1], r[1]
