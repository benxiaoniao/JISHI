# -*- coding: utf-8 -*-
"""M339 · 窗口 / 页面 API 补齐与语义（桌面营造 D15-2/D16/D17/D18 + 磐石 0.4.0 窗口项）。

| 组 | 补了什么 | 怎么验 |
|---|---|---|
| 宿主事件口（D16） | 宿主脚本 `窗口.当("菜单"\\|"拖放"\\|"托盘"\\|…, 函数(载荷)：…)` 直接接原生事件（函数值、收文本；页面登记过两边都通知） | Rust 无窗口注册/报错 + 结构守卫（真事件派发进手工清单） |
| 窗口控制（D17） | `强制关闭(句柄)`（跳过询问+托盘真关单窗）、`还原(句柄?)`、页面 `窗口.拖动()`、`打开` 的 x/y 生效、`关闭` 语义写清；顺带修单参句柄函数误读第 2 参 | 选项校验可自动验；其余结构守卫 + 手工清单 |
| 派发契约（D18/D20） | 空载荷也传 `""`（必填形参不报缺参；零参处理函数兼容）；`调用页面` 无「调用」登记返回假；未接住事件报 stderr；`评估JS(句柄, 脚本, 回调)` 返回值/异常；纯 JS `__jishiWin` 契约写卡 | Node + 真 wasm 探针（D18 / 页面拖动）+ 结构守卫 |
| 对话框与进度 | `类型`/`默认名`/`多选` 写清；`进度` COM 起不来返回假不抛错 | 结构 + 卡片/规格 |

⚠️ 真开窗口的项（宿主事件真派发、`评估JS` 真回调、`调用页面` 真页面探针）在本机
自动化环境开不了 WebView2，进 `docs/打包手工清单.md` 第七节；这里钉的是**不靠窗口
就能验的**行为 + 源码结构。**跳过不等于验过**。
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

RS = rust_exe_path()
NODE = shutil.which("node")
SHIM = ROOT / "site" / "jishi-wasm.js"
WASM = ROOT / "site" / "jishi_wasm.wasm"
原生 = ROOT / "rust" / "src" / "native_window.rs"
窗口源 = ROOT / "rust" / "src" / "stdlib" / "window.rs"
shim源 = ROOT / "wasm" / "jishi-wasm.js"


def _跑(命令, cwd, timeout=120):
    r = subprocess.run([str(x) for x in 命令], cwd=str(cwd), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _跑Rust(tmp_path: Path, 正文: str, 名: str = "程序.jsh"):
    if not RS.is_file():
        pytest.skip("没有 Rust 宿主（先 cargo build --release）")
    (tmp_path / 名).write_text(正文, encoding="utf-8", newline="\n")
    return _跑([RS, 名], tmp_path)


def _跑Py(tmp_path: Path, 正文: str, 名: str = "程序.jsh"):
    (tmp_path / 名).write_text(正文, encoding="utf-8", newline="\n")
    # cwd = tmp_path（与既有测试同口径）：oracle 包已可编辑安装；脚本用相对名
    return _跑([sys.executable, "-m", "oracle.jishi.cli", 名], tmp_path)


def _源(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 一、语言面：新函数三宿主 + 语言卡
# ---------------------------------------------------------------------------

def test_新函数三宿主与语言卡():
    py = importlib.import_module("oracle.jishi.stdlib.窗口")
    有 = set(getattr(py, "__all__", []))
    for 名 in ("强制关闭", "还原", "评估JS"):
        assert 名 in 有, f"Python 侧缺「窗口.{名}」"
        assert callable(getattr(py, 名)), f"Python 侧「窗口.{名}」不是函数"

    from oracle.jishi.ai import build_lang_spec

    卡 = build_lang_spec()
    窗 = next(m for m in 卡["stdlib"] if m["module"] == "窗口")
    名字 = [f["name"] for f in 窗["functions"]]
    for 名 in ("强制关闭", "还原", "评估JS"):
        assert 名 in 名字, f"语言卡缺「窗口.{名}」"
    assert len(名字) == 41, f"窗口模块应当是 41 个函数（M339 +3），实际 {len(名字)}"

    s = _源(窗口源)
    for 名 in ("强制关闭", "还原", "评估JS"):
        assert f'"{名}" =>' in s, f"Rust 侧缺「窗口.{名}」的处理分支"

    if RS.is_file():
        码, 出 = _跑([RS, "--dump-stdlib"], ROOT)
        assert 码 == 0, 出[:400]
        for 名 in ("强制关闭", "还原", "评估JS"):
            assert f'"{名}"' in 出, f"Rust `--dump-stdlib` 里没有「{名}」"


def test_Python宿主新函数行为(tmp_path):
    """Python 只有浏览器应用模式：强制关闭能真关（= 关闭），还原/评估JS 明确报做不到。"""
    码, 出 = _跑Py(tmp_path, '''导入 窗口
打印("强制99:", 窗口.强制关闭(99))
尝试：
    窗口.还原()
捕获 异常 为 e：
    打印("还原:", 文本(e))
尝试：
    窗口.评估JS(1, "1+1")
捕获 异常 为 e：
    打印("评估:", 文本(e))
尝试：
    窗口.强制关闭("x")
捕获 异常 为 e：
    打印("类型:", 文本(e))
''')
    assert 码 == 0, 出[:800]
    assert "强制99: 假" in 出, 出[:800]
    assert "还原:" in 出 and "没有原生窗口能力" in 出, 出[:800]
    assert "评估:" in 出 and "这个宿主做不到" in 出, 出[:800]
    assert "类型:" in 出 and "窗口句柄" in 出, 出[:800]


# ---------------------------------------------------------------------------
# 二、宿主事件口（D16）：无窗口也能验注册与参数校验
# ---------------------------------------------------------------------------

def test_宿主当原生事件能注册且报错清楚(tmp_path):
    """宿主 `窗口.当(事件, 函数值)`：合法事件注册返回真；给字符串/写错事件名都要可操作。"""
    码, 出 = _跑Rust(tmp_path, '''导入 窗口
函数 收(动作)：
    打印("不该到这里:", 动作)
打印("菜单:", 窗口.当("菜单", 收))
打印("关闭前零参:", 窗口.当("关闭前", 函数()：打印("关")))
打印("拖放:", 窗口.当("拖放", 收))
打印("再次启动:", 窗口.当("再次启动", 收))
尝试：
    窗口.当("菜单", "收")
捕获 异常 为 e：
    打印("串:", 文本(e))
尝试：
    窗口.当("没有这个事件", 收)
捕获 异常 为 e：
    打印("错名:", 文本(e))
''')
    assert 码 == 0, 出[:900]
    for 行 in ("菜单: 真", "关闭前零参: 真", "拖放: 真", "再次启动: 真"):
        assert 行 in 出, f"缺「{行}」：{出[:900]}"
    assert "串:" in 出 and "函数值" in 出 and "提示：" in 出, 出[:900]
    assert "错名:" in 出 and "没有「没有这个事件」这个宿主事件" in 出, 出[:900]
    for 事件 in ("菜单", "拖放", "托盘", "关闭前", "再次启动", "通知点击", "调用"):
        assert 事件 in 出, f"事件名报错没列出「{事件}」：{出[:900]}"


# ---------------------------------------------------------------------------
# 三、窗口控制（D17）：x/y 成对校验 + 新 API 的错误路径
# ---------------------------------------------------------------------------

def test_打开xy要成对给且收数(tmp_path):
    """`窗口.打开` 的 x / y：只给一个报「要一起给」；不是数报「要传数」。"""
    码, 出 = _跑Rust(tmp_path, '''导入 窗口
尝试：
    窗口.打开({"页面": "没有这个文件.html", "x": 10})
捕获 异常 为 e：
    打印("缺y:", 文本(e))
尝试：
    窗口.打开({"页面": "没有这个文件.html", "x": "十", "y": 2})
捕获 异常 为 e：
    打印("非数:", 文本(e))
''')
    assert "缺y:" in 出 and "要一起给" in 出, 出[:800]
    assert "非数:" in 出 and "要传数" in 出, 出[:800]

    码2, 出2 = _跑Py(tmp_path, '''导入 窗口
尝试：
    窗口.打开({"页面": "没有这个文件.html", "y": 10})
捕获 异常 为 e：
    打印("缺x:", 文本(e))
尝试：
    窗口.打开({"页面": "没有这个文件.html", "x": "十", "y": 2})
捕获 异常 为 e：
    打印("非数:", 文本(e))
''', 名="py打开.jsh")
    assert "缺x:" in 出2 and "要一起给" in 出2, 出2[:800]
    assert "非数:" in 出2 and "要传数" in 出2, 出2[:800]


def test_Rust宿主新API错误路径(tmp_path):
    码, 出 = _跑Rust(tmp_path, '''导入 窗口
打印("强制99:", 窗口.强制关闭(99))
尝试：
    窗口.评估JS(99, "1+1", 123)
捕获 异常 为 e：
    打印("回调类型:", 文本(e))
尝试：
    窗口.评估JS(99, "1+1")
捕获 异常 为 e：
    打印("无窗口:", 文本(e))
尝试：
    窗口.还原(99)
捕获 异常 为 e：
    打印("还原99:", 文本(e))
''')
    assert 码 == 0, 出[:900]
    assert "强制99: 假" in 出, 出[:900]
    assert "回调类型:" in 出 and "回调要给函数" in 出, 出[:900]
    assert "无窗口:" in 出 and "窗口句柄" in 出, 出[:900]
    assert "还原99:" in 出 and "窗口句柄" in 出, 出[:900]


# ---------------------------------------------------------------------------
# 四、派发契约（D18 / D20）：Node + 真 wasm 探针
# ---------------------------------------------------------------------------

_空载荷探针 = r'''
const fs = require("fs");
globalThis.self = globalThis;
const JishiWasm = require(process.argv[2]);
const els = new Map();
function makeEl() {
  return { textContent: "", value: "", style: {}, classList: {
    add() {}, remove() {}, toggle() {}, has() { return false; } },
    addEventListener() {} };
}
const doc = { querySelector: (s) => { if (!els.has(s)) els.set(s, makeEl()); return els.get(s); } };
const 发出 = [];
globalThis.ipc = { postMessage: (t) => 发出.push(JSON.parse(t)) };
const root = { document: doc, location: { href: "http://127.0.0.1/" } };
// 必填形参（D18 以前空载荷直接报缺参）+ 零参老写法（兼容）
const SRC = `导入 窗口
函数 收关闭(动作)：
    窗口.送宿主("关闭前[" + 动作 + "]")
函数 收重启()：
    窗口.送宿主("重启()")
窗口.当("关闭前", 收关闭)
窗口.当("再次启动", 收重启)
`;
(async () => {
  const j = await JishiWasm.load(fs.readFileSync(process.argv[3]), { doc, store: null, root });
  const 跑 = j.run(SRC);
  if (!跑.ok) { console.error("程序报错：" + JSON.stringify(跑.error)); process.exit(2); }
  const 入口 = globalThis.__jishiWin;
  const 出 = {};
  出.r空 = 入口("关闭前", "");
  出.r有 = 入口("关闭前", "有内容");
  出.r零参 = 入口("再次启动", "");
  出.r未登记 = 入口("没登记的事件", "x");
  出.发出 = 发出.slice();
  console.log(JSON.stringify(出));
})();
'''


@pytest.mark.skipif(NODE is None, reason="没有 node")
@pytest.mark.skipif(not (WASM.is_file() and SHIM.is_file()),
                    reason="还没构建 wasm（tools/build_wasm.py）")
def test_空载荷保持调用形状_必填与零参都兼容(tmp_path):
    """D18：`关闭前` 空载荷派发，必填形参收到 `""`（不再缺参）；零参老处理函数照样跑。

    直接走 `__jishiWin(事件, "")`（宿主 `派发` 调的就是它）→ 页面 `窗口.当`
    处理函数 → `窗口.送宿主` 把收到的值送回来（假 ipc 捕获）。
    """
    脚本 = tmp_path / f"探-{os.getpid()}.js"
    脚本.write_text(_空载荷探针, encoding="utf-8", newline="\n")
    r = subprocess.run([NODE, str(脚本), str(SHIM), str(WASM)],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=180, cwd=str(ROOT))
    assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    出 = json.loads(r.stdout.strip().splitlines()[-1])
    assert 出["r空"] is True and 出["r有"] is True, 出
    assert 出["r零参"] is True, 出
    assert 出["r未登记"] is False, "没登记的事件 __jishiWin 应当返回 false，好让宿主报未接住"
    消息 = [m for m in 出["发出"] if m.get("op") == "页面消息"]
    assert {"op": "页面消息", "arg": "关闭前[]"} in 消息, f"必填处理函数没收到空串：{消息}"
    assert {"op": "页面消息", "arg": "关闭前[有内容]"} in 消息, f"非空载荷没原样传到：{消息}"
    assert {"op": "页面消息", "arg": "重启()"} in 消息, f"零参老处理函数被空载荷弄挂了：{消息}"
    assert {"op": "登记事件", "arg": "关闭前"} in 出["发出"], 出["发出"]
    assert {"op": "宿主事件就绪"} in 出["发出"], 出["发出"]
    assert not any(m.get("op") == "引擎失败" for m in 出["发出"]), 出["发出"]


_拖动探针 = r'''
const fs = require("fs");
globalThis.self = globalThis;
const JishiWasm = require(process.argv[2]);
const els = new Map();
const doc = { querySelector: (s) => { if (!els.has(s)) els.set(s, { textContent: "", value: "", style: {},
  classList: { add() {}, remove() {}, toggle() {}, has() { return false; } },
  addEventListener() {} }); return els.get(s); } };
const 发出 = [];
globalThis.ipc = { postMessage: (t) => 发出.push(JSON.parse(t)) };
const root = { document: doc, location: { href: "http://127.0.0.1/" } };
const SRC = `导入 窗口
尝试：
    窗口.拖动(1)
捕获 异常 为 e：
    打印("带句柄:", e.消息)
打印("拖动:", 窗口.拖动())
`;
(async () => {
  const j = await JishiWasm.load(fs.readFileSync(process.argv[3]), { doc, store: null, root });
  const r = j.run(SRC);
  console.log(JSON.stringify({ ok: r.ok, stdout: r.stdout || "", error: r.error, 发出 }));
})();
'''


@pytest.mark.skipif(NODE is None, reason="没有 node")
@pytest.mark.skipif(not (WASM.is_file() and SHIM.is_file()),
                    reason="还没构建 wasm（tools/build_wasm.py）")
def test_页面里窗口拖动发IPC且带句柄报错(tmp_path):
    """D17：页面（wasm）里 `窗口.拖动()` 走 IPC 让宿主拖窗；页面里没有句柄，传 1 要报错。"""
    脚本 = tmp_path / f"拖-{os.getpid()}.js"
    脚本.write_text(_拖动探针, encoding="utf-8", newline="\n")
    r = subprocess.run([NODE, str(脚本), str(SHIM), str(WASM)],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=180, cwd=str(ROOT))
    assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    出 = json.loads(r.stdout.strip().splitlines()[-1])
    assert 出["ok"] is True, 出
    assert "拖动: 真" in 出["stdout"], 出
    assert "带句柄:" in 出["stdout"] and "窗口" in 出["stdout"], 出
    assert {"op": "拖动"} in 出["发出"], 出["发出"]


# ---------------------------------------------------------------------------
# 五、源码结构守卫（真窗口项在手工清单第七节）
# ---------------------------------------------------------------------------

def test_结构_宿主事件口():
    s = _源(原生)
    assert "static 宿主事件: RefCell<HashMap<String, crate::Val>>" in s
    assert "pub fn 设宿主事件(事件: &str, f: crate::Val)" in s
    assert "fn 触发宿主事件" in s
    assert "触发宿主事件(&名, &参" in s, "事件派发时没通知宿主侧回调"
    assert '触发宿主事件("关闭前", "", vm)' in s, "询问关闭没通知宿主侧「关闭前」回调"
    # 页面就绪 + 宿主登记 任一边能接就问（不能只认页面）
    assert "let 宿主可接 = 宿主事件.with(" in s
    w = _源(窗口源)
    assert "fn 当宿主事件" in w and "设宿主事件(事件, f)" in w
    assert "当宿主事件(&事件, args[1].clone())" in w


def test_结构_关窗三档与在运行及时变假():
    s = _源(原生)
    assert "enum 关法" in s and "正常," in s and "同意," in s and "强制," in s
    assert "法 != 关法::强制 && 关到托盘" in s, "强制关（强制关闭/全部关闭）不该被托盘拦下"
    assert "fn 关窗中集()" in s
    assert "关窗中集().lock().map(|g| g.contains(&窗号))" in s
    assert "g.insert(实号)" in s, "请求关闭没立刻标记「关窗中」"
    assert "Some(事件::页面关窗(窗号))" in s and "g.insert(窗号)" in s
    assert "尝试关(号, 关法::同意, vm.as_deref_mut())" in s
    # 单参句柄函数要读第 0 个实参（以前误读 args[1]，多窗口下句柄被忽略）
    w = _源(窗口源)
    for 名 in ("显示", "隐藏", "可见", "读标题", "拖动", "最小化到托盘"):
        assert f'取末尾句柄(args, 0, "{名}")' in w, f"「{名}」的单参句柄还在误读第 2 个参数"


def test_结构_派发契约与评估JS():
    s = _源(原生)
    assert "typeof window.__jishiWin !== 'function'" in s, "派发没检查页面入口"
    assert "op:'未接住'" in s, "页面没接住时没上报宿主（仍静默）"
    assert '"未接住" =>' in s and "eprintln!" in s
    assert '"登记事件" =>' in s and "static 已登记事件" in s
    assert "let 没登记调用 = 已登记事件.with(" in s, "调用页面没检查「调用」登记"
    assert "pub fn 评估JS" in s and "evaluate_script_with_callback" in s
    assert "评估结果(u64, u64, String)" in s and "static 评估回调" in s
    assert "\\\"成功\\\"" in s or '"成功"' in s
    assert "pub fn 还原(" in s
    w = _源(窗口源)
    assert "fn 评估JS(" in w and "回调要给函数" in w
    sh = _源(shim源)
    assert 'op: "登记事件"' in sh
    assert "if (!名) return false;" in sh, "__jishiWin 没登记处理函数要返回 false"
    assert '_ex.jishi_call(m1.ptr, m1.len, m2.ptr, m2.len, m3.ptr, m3.len, 必传 ? 1 : 0)' in sh
    assert 'case "拖动":' in sh


def test_结构_打开位置_还原_进度返回假():
    s = _源(原生)
    assert "pub 位置: Option<(f64, f64)>" in s
    assert "建 = 建.with_position(" in s, "窗口.打开 的 x/y 没传给建窗"
    assert "pub fn 还原(" in s and "窗.is_minimized()" in s and "窗.set_maximized(false)" in s
    w = _源(窗口源)
    assert "fn 取坐标(" in w and "窗口.打开」的「x」和「y」要一起给" in w
    assert "几何操作::还原 => Ok(Val::Bool(原::还原(窗)))" in w
    # 进度：COM 起不来返回假 + stderr，不再抛错
    段 = w[w.index("fn 进度("):]
    段 = 段[:段.index("\nfn 提示(")]
    assert "Ok(Val::Bool(false))" in 段 and "返回假" in 段, "进度失败应当返回假（不抛错）"
    assert "任务栏进度设不上（COM 的 ITaskbarList3 没起来）" not in 段 or "eprintln!" in 段


def test_文件对话框选项形状写进卡与规格():
    s = _源(原生)
    段 = s[s.index("fn 建对话框("):]
    段 = 段[:段.index("pub fn 选文件(")]
    for 键 in ('"标题"', '"目录"', '"默认名"', '"类型"'):
        assert 键 in 段, f"建对话框没读选项键 {键}"
    assert '值.get("多选")' in s, "选文件没读「多选」键"
    卡 = _源(ROOT / "oracle" / "jishi" / "ai.py")
    for 词 in ("类型", "默认名", "多选", "评估JS", "强制关闭", "还原", "__jishiWin", "信封"):
        assert 词 in 卡, f"语言卡没写「{词}」"
    规格 = _源(ROOT / "docs" / "语言规格.md")
    窗口行 = next(l for l in 规格.splitlines() if l.startswith("| `窗口` |"))
    for 词 in ("强制关闭", "还原", "评估JS", "默认名", "x`/`y", "未接住"):
        assert 词 in 窗口行, f"语言规格「窗口」行没写「{词}」"
    py = _源(ROOT / "oracle" / "jishi" / "stdlib" / "窗口.py")
    for 词 in ("类型", "默认名", "多选"):
        assert 词 in py, f"Python 窗口.py 文档没写「{词}」"
