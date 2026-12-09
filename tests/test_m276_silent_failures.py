# -*- coding: utf-8 -*-
"""M276 · 静默故障：不报「你写错了」，而是安静地给一个错的结果。

这一站收三条（磐石 IDE 报的）。本文件覆盖 ① 和 ②。

---

## ① L-2 · `窗口.调用页面` 的「就绪门」

**现象**：宿主推的每一条消息都进队列、**永远不出队、永远不报错**。
IDE 看到的是「文件树不刷新、诊断不推、文件打不开」。

**真因**（`native_window.rs::派发`）：

```rust
let 已就绪 = 就绪们.with(|c| c.borrow().contains(&号));
if !已就绪 {
    待发们...push(...);      // ← 排队
    return;                  // ← 不发、不报错
}
```

`就绪们` 只在页面发 IPC `{"op": "宿主事件就绪"}` 时才置位 ——
而那条 IPC 是**基石自己的 wasm shim** 在第一次 `窗口.当` 时发的
（`wasm/jishi-wasm.js:318`）。**纯 JS 页面（Monaco 那种）没有这层 shim**
⇒ 没人替它发 ⇒ 门永远不开。

**修法**：`调用` 这条**不等就绪门**。理由是它和菜单/拖放不同：
- 菜单 / 拖放 / 托盘 / 再次启动 / 关闭前：页面必须先 `窗口.当` **登记**才知道怎么处理
  ⇒ 那道门对它们是**对的**（错字当场报错，M175 的价值）；
- `调用`：**宿主点名要叫页面里的某个函数**，页面有 `window.__jishiWin` 就能接
  ⇒ **不需要登记**。

⚠️ 只放行这一条，**不是把整个门拆掉**（有判据钉着）。

**顺带**：`调用页面` 现在检查窗口是否存在，不在了返回 `假`。
（不过上层 `窗口.py` 更早就会报「没有窗口句柄 N」—— 那个更可操作，所以这里是兜底。）

---

## ② O-12 · `进程.读块` 的超时读错了参数位置

**现象**：`读块(句柄, 65536, 0.05)` 在管道无数据、子进程还活着时**死等到 EOF**。
实测子进程睡 3 秒 ⇒ 读块耗时 **3.17 秒**。

IDE 记的成因是「0.05 被截断成 0」—— **现象对了，成因错了**。

**真因**：

```rust
fn 超时(args: &[Val], 名: &str) -> Result<Option<f64>, JishiError> {
    match args.get(1) {        // ← 硬编码读第 2 个参数
```

而 `读块(句柄, 最多, 超时)` 的第 2 个参数是**「最多几个字节」**：

```
读块(p, 4096, 0.05)   ⇒   超时被当成 4096 秒
```

⚠️ `读行` / `读错误行` / `等待` 一直是好的（它们都是 `(句柄, 超时)`，`args[1]` 正好对）。

**修法**：`超时()` 加**显式的参数下标**，`读块` 传 2，其余传 1。**不给默认值** ——
让编译器逼着每个调用点写清楚；这次的坑就是「默认读 1」造成的。

---

## 为什么 ① 的判据大多只能钉结构

真开原生窗口要桌面 + WebView2。**这台机器上 `test_原生窗口能开能自动关` 是 180 秒超时**
（WebView2 起不来）；CI 上 `JISHI_NO_GUI=1` 跳过。

⇒ ① 的行为**没有**被自动验证，只能靠结构判据 + 人工验一次。
**跳过不等于验过** —— 这句在 CHANGELOG 里也写了。
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
源文件 = ROOT / "rust" / "src" / "native_window.rs"

#: 子进程用的解释器 —— 用当前 Python（CI 一定有），反斜杠换 `/` 免转义。
PY = sys.executable.replace("\\", "/")

#: 一个「活着但一句话不说」的子进程。⚠️ **不能往 stdout 写任何东西**：
#: 有数据的话读块会立刻返回，就测不出超时了。
开头 = (
    "导入 进程\n"
    "导入 时间\n"
    "导入 文本 为 文本库\n"
    f'令 p = 进程.启动("{PY}", ["-c", "import time; time.sleep(20)"])\n'
)


def _跑(tmp: Path, 正文: str, 超时=90) -> list:
    (tmp / "程序.jsh").write_text(开头 + 正文, encoding="utf-8", newline="\n")
    r = subprocess.run(
        [str(rust_exe_path()), "程序.jsh"],
        cwd=str(tmp), capture_output=True, text=True, encoding="utf-8", timeout=超时,
    )
    出 = (r.stdout + r.stderr).replace("\r\n", "\n").strip()
    return [x for x in 出.splitlines() if x.strip()]


# ---------------------------------------------------------------------------
# ② O-12：读块的超时
# ---------------------------------------------------------------------------

def test_读块的小数超时真的生效(tmp_path):
    """🔴 **核心**：0.05 秒的超时，实际耗时必须在 0.02~0.5 秒之间。

    修之前是 **3.17 秒**（子进程睡 3 秒、EOF 才返回）—— 因为超时被当成了 4096 秒。
    """
    行 = _跑(tmp_path, (
        "令 起 = 时间.高精度时间()\n"
        "令 块 = 进程.读块(p, 4096, 0.05)\n"
        "令 耗 = 时间.高精度时间() - 起\n"
        "打印(文本库.小数位(耗, 3))\n"
        "打印(长度(块))\n"
        "进程.终止(p)\n"
    ))
    assert len(行) >= 2, f"输出不够：{行}"
    耗 = float(行[0])
    assert 耗 < 0.5, (
        f"读块 0.05 秒超时，实际等了 {耗} 秒 —— 超时没生效"
        f"（很可能又读错了参数位置）。输出：{行}"
    )
    assert 耗 >= 0.02, f"0.05 秒超时只用了 {耗} 秒？太短了，像没等就返回：{行}"
    assert 行[1] == "0", f"沉默子进程应该读到 0 字节，实际「{行[1]}」：{行}"


def test_超时按比例生效_不是碰巧(tmp_path):
    """两条不同的超时，耗时必须**跟着变** —— 这才说明参数真的被读了。

    ⚠️ 只测 0.05 的话，万一哪天 `读块` 变成「固定 50ms 返回」，那条判据照样绿。
    """
    行 = _跑(tmp_path, (
        "令 起 = 时间.高精度时间()\n"
        "进程.读块(p, 4096, 0.05)\n"
        "令 短 = 时间.高精度时间() - 起\n"
        "令 起2 = 时间.高精度时间()\n"
        "进程.读块(p, 4096, 0.6)\n"
        "令 长 = 时间.高精度时间() - 起2\n"
        "打印(文本库.小数位(短, 3))\n"
        "打印(文本库.小数位(长, 3))\n"
        "进程.终止(p)\n"
    ))
    assert len(行) >= 2, f"输出不够：{行}"
    短, 长 = float(行[0]), float(行[1])
    assert 长 > 短 * 3, (
        f"0.6 秒超时（{长}s）没明显比 0.05 秒（{短}s）长 —— 超时值可能没参与计算：{行}"
    )
    assert 长 < 3.0, f"0.6 秒超时等了 {长} 秒，太长了：{行}"


def test_读行没被改坏(tmp_path):
    """`读行` 是 `(句柄, 超时)`，`args[1]` 本来就对 —— 改签名时别把它带偏。

    M276 给 `超时()` 加了第三个参数，每个调用点都得显式给下标；
    给错了（比如 `读行` 也写 2）就会读到一个不存在的参数 ⇒ 变成「一直等」。
    """
    行 = _跑(tmp_path, (
        "令 起 = 时间.高精度时间()\n"
        "令 行 = 进程.读行(p, 0.05)\n"
        "令 耗 = 时间.高精度时间() - 起\n"
        "打印(文本库.小数位(耗, 3))\n"
        "打印(行 == 空)\n"
        "进程.终止(p)\n"
    ))
    assert len(行) >= 2, f"输出不够：{行}"
    耗 = float(行[0])
    assert 耗 < 0.5, f"读行 0.05 秒超时等了 {耗} 秒 —— 它的超时参数位置也被改坏了：{行}"
    assert 行[1] == "真", f"沉默子进程的读行该给空，实际「{行[1]}」：{行}"


# ---------------------------------------------------------------------------
# ① L-2：`调用` 不等就绪门
# ---------------------------------------------------------------------------

def _派发段() -> str:
    """取 `fn 派发(` 到下一个顶层 `fn` 之间的那一段。

    ⚠️ 不能按花括号配对：Rust 的 `format!("…{}…")` 里有 `{}`，按括号数会错位
    （M275 用崩溃换来的一课）。
    """
    文 = 源文件.read_text(encoding="utf-8")
    起 = 文.index("fn 派发(")
    下个 = 文.find("\nfn ", 起 + 5)
    return 文[起:下个 if 下个 > 0 else len(文)]


def test_调用事件不走就绪门():
    """🔴 **核心结构判据**：`派发` 里 `调用` 必须被单独放行。

    ⚠️ 这条**只能钉结构**：真开窗口要桌面 + WebView2。
    行为要**在有桌面的机器上人工验**：一扇纯 JS 窗口（不发 `宿主事件就绪`）
    能不能收到 `窗口.调用页面` 推的消息。
    """
    段 = _派发段()
    assert '事件名 != "调用"' in 段, (
        "`派发` 里没有给 `调用` 放行 —— 纯 JS 页面又会收不到消息（L-2 复发）。\n"
        '正确写法：`let 要等就绪 = 事件名 != "调用";`'
    )
    assert "要等就绪" in 段, "放行逻辑写成了别的形式？这里预期一个 `要等就绪` 变量"


def test_菜单拖放仍然要等就绪():
    """别把「没登记就别发」这条保护一起拆了 —— 那是 M175 的价值。

    `调用` 放行是**定点**的，不是「整个门都不要了」。
    """
    段 = _派发段()
    assert "就绪们" in 段, "`派发` 里连 `就绪们` 都不查了 —— 门被整个拆掉了"
    assert "待发们" in 段, "`派发` 里不再排队了？那「页面还没起来就推」会直接丢"


def test_关窗前的询问仍然要等就绪():
    """`关闭前` 这条**必须**等就绪 —— 它要页面回话，没人回就永远不关。

    ⚠️ M221 为此专门加过注释（页面没就绪就问 ⇒ 卡死到超时）。
    """
    文 = 源文件.read_text(encoding="utf-8")
    i = 文.index('派发(窗号, "关闭前", "")')
    assert "不等就绪" not in 文[i - 200:i + 100], (
        "`关闭前` 被改成了不等就绪 —— 那会让「询问关闭」永远等不到回话（M221 的坑）"
    )


def test_调用页面的返回值能反映窗口不在():
    """窗口没了 ⇒ 不能还返回「成功」。"""
    文 = 源文件.read_text(encoding="utf-8")
    i = 文.index("pub fn 调用页面(")
    段 = 文[i:文.index("\n///", i + 10)]
    assert "有窗" in 段 and "return false" in 段, (
        "`调用页面` 没检查窗口是否存在 —— 窗口关了也返回「成功」，"
        "磐石 IDE 报过「推了没反应但返回值说成功了」"
    )


def test_没窗口时调用页面给出可操作的错(tmp_path):
    """行为判据（**这条能真跑**，不需要桌面）。

    没开过任何窗口就 `窗口.调用页面(1, …)` ⇒ **必须报错**，而且消息要能照着查
    （「没有窗口句柄 1（可能已经关掉了）」那种），不能静默、不能 panic。

    ⚠️ 「报错」比「返回假」更符合 §0.5 核心二：**报错必须可操作**。
    """
    (tmp_path / "程序.jsh").write_text(
        "导入 窗口\n"
        "尝试：\n"
        '    窗口.调用页面(1, "测试", "内容")\n'
        '    打印("没报错")\n'
        "捕获 异常 为 e：\n"
        '    打印("抓到:", e.消息)\n',
        encoding="utf-8", newline="\n",
    )
    r = subprocess.run(
        [str(rust_exe_path()), "程序.jsh"],
        cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    出 = (r.stdout + r.stderr).replace("\r\n", "\n")
    assert "没报错" not in 出, f"没有窗口时 `调用页面` 静默成功了：{出[:400]}"
    assert "抓到:" in 出, f"异常没被 `捕获 异常` 接住（可能是 panic）：{出[:400]}"
    assert "窗口" in 出 and "句柄" in 出, (
        f"报错消息没指出「窗口句柄」这个具体原因，用户没法照着查：{出[:400]}"
    )


# ---------------------------------------------------------------------------
# ③ O-18：`网络.获取` 抓二进制会静默损坏
# ---------------------------------------------------------------------------

def test_获取二进制要报错并指路(tmp_path):
    """🔴 **M276 / IDE 的 O-18**：抓二进制**不能**静默给一段坏文本。

    实测（修之前）：`网络.获取("…/bytes/32")` 返回**文本**、`长度` 是 **30** ——
    32 个字节里有 2 个不是合法 UTF-8，被 `errors="replace"` 换掉了。
    用户写 `文件.写文本(落, 网络.获取(址))` 得到的**不是原包**，
    **而且不报错**，直到解压/校验才炸。

    ⚠️ **本地起服务**，不依赖外网（CI 上外网可能不通，判据不能靠它）。
    """
    import http.server
    import threading

    #: 一段**确定不是合法 UTF-8** 的字节（含 NUL 和孤立的 0xFF）
    二进制 = bytes([0x89, 0x50, 0x4E, 0x47, 0x00, 0xFF, 0xFE, 0x00, 0x01, 0x02])

    class 手(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                      # noqa: N802
            self.send_response(200)
            # 故意标成 octet-stream（真实 CDN 就是这样）
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(二进制)))
            self.end_headers()
            self.wfile.write(二进制)

        def log_message(self, *a):              # 别往 stderr 刷
            pass

    服 = http.server.HTTPServer(("127.0.0.1", 0), 手)
    端口 = 服.server_address[1]
    t = threading.Thread(target=服.serve_forever, daemon=True)
    t.start()
    try:
        (tmp_path / "程序.jsh").write_text(
            "导入 网络\n"
            "尝试：\n"
            f'    令 文 = 网络.获取("http://127.0.0.1:{端口}/x.png")\n'
            '    打印("拿到了:", 长度(文))\n'
            "捕获 异常 为 e：\n"
            '    打印("报错:", e.消息)\n',
            encoding="utf-8", newline="\n",
        )
        r = subprocess.run(
            [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"],
            cwd=str(tmp_path), capture_output=True, text=True,
            encoding="utf-8", timeout=120,
        )
        出 = (r.stdout + r.stderr).replace("\r\n", "\n")
        assert "拿到了" not in 出, (
            f"二进制被当成文本静默返回了（O-18 复发）：{出[:500]}"
        )
        assert "报错:" in 出, f"没有报错（可能 panic 了）：{出[:500]}"
        # 报错要给下一步 —— 这是 §0.5 核心二「报错必须可操作」
        assert "下载" in 出, f"报错没指出路（该提「网络.下载」）：{出[:500]}"
        assert "二进制" in 出, f"报错没说是二进制：{出[:500]}"
    finally:
        服.shutdown()
        服.server_close()


def test_获取纯文本照旧能用(tmp_path):
    """**误报**比漏报更糟 —— 正常的文本接口必须照旧能取。

    ⚠️ 判据宽松的底线在这条：`text/plain` + 纯 ASCII 必须放行。
    """
    import http.server
    import threading

    正文 = "你好，世界\n第二行\n".encode("utf-8")

    class 手(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                      # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(正文)))
            self.end_headers()
            self.wfile.write(正文)

        def log_message(self, *a):
            pass

    服 = http.server.HTTPServer(("127.0.0.1", 0), 手)
    端口 = 服.server_address[1]
    threading.Thread(target=服.serve_forever, daemon=True).start()
    try:
        (tmp_path / "程序.jsh").write_text(
            "导入 网络\n"
            f'打印(网络.获取("http://127.0.0.1:{端口}/t.txt"))\n',
            encoding="utf-8", newline="\n",
        )
        r = subprocess.run(
            [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"],
            cwd=str(tmp_path), capture_output=True, text=True,
            encoding="utf-8", timeout=120,
        )
        出 = (r.stdout + r.stderr).replace("\r\n", "\n")
        assert "你好，世界" in 出, f"正常文本接口被误伤了：{出[:500]}"
        assert "二进制" not in 出, f"纯文本被当成了二进制：{出[:500]}"
    finally:
        服.shutdown()
        服.server_close()
