# -*- coding: utf-8 -*-
"""M275 · 窗口收尾：退出时别再刷 `Failed to unregister class … Error = 1411`。

## 症状

程序**正常**退出（窗口都关了）时，stderr 多一行：

```
[1209/211546.353:ERROR:ui\\gfx\\win\\window_impl.cc:172]
Failed to unregister class Chrome_WidgetWin_0. Error = 1411
```

`1411` = `ERROR_CLASS_DOES_NOT_EXIST` —— **WebView2 要注销自己的窗口类，但类已经没了**。

## 根因

`wry` 的 `WebView` drop 只**发起**关闭：Windows 上它调的是
`ICoreWebView2Controller::Close()`，**异步**。真正收尾要靠**消息循环继续转**。

而我们的循环是这么退的：

```rust
if 尝试关(窗号, 强制) && !有窗口() {
    *控制 = ControlFlow::Exit;      // ← 循环当场停
}
```

`ControlFlow::Exit` 让 `run_return` 立刻返回，消息循环停住 ⇒ WebView2 的收尾
只能拖到**进程退出**时做 —— 那时 Chromium 的类注册表已经失效 ⇒ 注销失败。

⚠️ 这不是「谁忘了 `UnregisterClass`」：**我们自己从来没注册过那个类**
（`native_window.rs` 里只有 `RegisterClassW` 给通知窗用），
`Chrome_WidgetWin_*` 是 WebView2 内部的。

## 修法

关掉**最后一个**窗口后不立刻 `Exit`，让循环再转**最多 150 ms**（`ControlFlow::Poll`），
把 WebView2 的收尾消息派发掉，然后才退。

三条保险：
1. **只在最后一个窗口**关掉时启动收尾（还有窗口就照常转）；
2. 收尾期间**又开了窗口** ⇒ 取消退出（「所有窗口关掉才退」不能被收尾机制带偏）；
3. 150 ms 是**上限**，不是固定等待。

## ⚠️ 这一条**没法在本地验**

真开原生窗口要桌面 + WebView2。CI 上 `JISHI_NO_GUI=1` 跳过（`test_m174` 那批）。
本地这台机器上 `test_原生窗口能开能自动关` 也是 **180 秒超时**（WebView2 起不来）。

⇒ 判据只能钉**结构**（这份文件），行为要**在有桌面的机器上人工验一次**：
开一个原生窗口、让它自己关掉、看 stderr 里还有没有那行 ERROR。

**跳过不等于验过** —— 这一点写在 CHANGELOG 里。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
源 = ROOT / "rust" / "src" / "native_window.rs"


def _源码() -> str:
    return 源.read_text(encoding="utf-8")


def _函数体(名: str) -> str:
    """取 `pub fn <名>` 到**下一个 `pub fn` / 文件末尾**之间的那一段。

    ⚠️ **不能按花括号配对**：Rust 的 `format!("…{}…")` 里有 `{}`，
    按括号数会当场错位（第一版就这么错的，5 条判据全红）。
    这些判据只关心「这段区域里有没有某个写法」，按函数边界切就够。
    """
    文 = _源码()
    # ⚠️ 必须带 `(`：`pub fn 等` 是 `pub fn 等简` 的**前缀**，不带括号会取错函数
    #    （第一版就这么错的：判据去看 `等简` 的函数体，当然找不到 `收尾期限`）。
    起 = 文.index(f"fn {名}(")
    下一个 = 文.find("\nfn ", 起 + 5)
    下个pub = 文.find("\npub fn ", 起 + 5)
    if 下个pub > 0 and (下一个 < 0 or 下个pub < 下一个):
        下一个 = 下个pub
    return 文[起:下一个 if 下一个 > 0 else len(文)]


# ---------------------------------------------------------------------------
# 结构
# ---------------------------------------------------------------------------

def test_关窗分支不再直接退出循环():
    """🔴 **核心**：`ControlFlow::Exit` **只能在收尾到期那一支**。

    以前是「关掉最后一个窗口 ⇒ 当场 Exit」，那正是 1411 的成因。
    谁要是把直接 Exit 加回来，这条会红 —— 这就是它存在的意义。
    """
    # ⚠️ **注释里也提了这个名字**（讲成因时当然要提）—— 判据只看**代码**。
    #    第一版没排除注释，数出来 2 次，差点把正确的代码判成错的。
    文 = "\n".join(
        行 for 行 in _源码().split("\n")
        if not 行.lstrip().startswith("//")
    )
    出现 = [i for i in range(len(文)) if 文.startswith("ControlFlow::Exit", i)]
    assert len(出现) == 1, (
        f"`ControlFlow::Exit` 应该只出现 1 次（收尾到期那一支），实际 {len(出现)} 次：\n"
        + "\n".join(文[max(0, i - 120):i + 40] for i in 出现)
    )
    # 它必须在 MainEventsCleared 分支里
    前 = 文[:出现[0]]
    assert "Event::MainEventsCleared" in 前[前.rindex("match 事件"):], \
        "`ControlFlow::Exit` 跑到 `match 事件` 之外了（或不在 MainEventsCleared 里）"


def test_有收尾期限机制():
    """关窗时要设「再转 150ms」的期限，而不是立刻退。"""
    体 = _函数体("等")
    assert "收尾期限" in 体, "没有 `收尾期限` —— 收尾延时机制被删了？"
    assert "from_millis(150)" in 体, "收尾上限不是 150ms（改了要同步改注释与 CHANGELOG）"
    # 两处关窗分支都要设它
    assert 体.count("收尾期限 = Some(") >= 2, (
        "应有两处设收尾期限（`窗口.关闭()` 那条 / 点 × 那条），"
        f"实际 {体.count('收尾期限 = Some(')} 处"
    )


def test_收尾期间用_Poll_让循环转起来():
    """`Wait` 会把循环挂起 ⇒ WebView2 的收尾消息等不到。收尾期间必须 `Poll`。"""
    体 = _函数体("等")
    assert "ControlFlow::Poll" in 体, "收尾期间没用 Poll，消息循环转不起来"
    # 而且要和收尾期限挂钩（不是在别处无条件 Poll —— 那会空转烧 CPU）
    i = 体.index("ControlFlow::Poll")
    片段 = 体[max(0, i - 200):i + 60]
    assert "收尾期限.is_some()" in 片段, \
        f"`Poll` 没挂在收尾期限上（会无条件空转）：\n{片段}"


def test_收尾期间又开窗就取消退出():
    """「所有窗口都关掉才退出」这条契约不能被收尾机制带偏。"""
    体 = _函数体("等")
    i = 体.index("if let Some(期限) = 收尾期限")
    片段 = 体[i:i + 700]
    assert "有窗口()" in 片段 and "收尾期限 = None" in 片段, (
        "收尾期间没检查「又开了窗口」—— 那样会把新窗口的进程一起退掉"
    )


def test_关掉的顺序仍然是先页面后窗口():
    """`网们.remove` 必须在 `窗们.remove` 之前。

    WebView 握着 WebView2 的控制器，**比窗口活得久会崩**（模块头注里写了）。
    收尾顺序一乱就是这个下场，所以钉住。
    """
    体 = _函数体("关掉")
    i页 = 体.index("网们.with")
    i窗 = 体.index("窗们.with")
    assert i页 < i窗, "顺序反了：必须先 drop WebView，再 drop 窗口"


def test_注释里写清了为什么():
    """这条修复的「为什么」不能只活在提交信息里。

    半年后有人看见「关窗后干等 150ms」，第一反应是「删掉这个傻等」——
    所以成因（WebView2 的 Close 是异步的 + Exit 会停掉消息循环）
    必须留在代码旁边。
    """
    文 = _源码()
    for 关键词 in ("1411", "ERROR_CLASS_DOES_NOT_EXIST", "异步"):
        assert 关键词 in 文, f"注释里没提「{关键词}」—— 成因记不全，容易被误删"
