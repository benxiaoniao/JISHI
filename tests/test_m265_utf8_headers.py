# -*- coding: utf-8 -*-
"""M265 · 响应头的「名 vs 值」两套规则 + 中文文件名的 RFC 6266 写法。

## 背景

`营造框架` 的 **W18** 说「`构造响应` 的头值仍只认 ASCII」。0.3.7 的 M235 已经把
头值放开到 UTF-8（并堵了 `\r\n` 注入洞），头名按 RFC token 收窄。**功能早就在了**，
但**语言卡/文档没说清** —— 于是下游（框架的 `文件下载`）不知道中文文件名该怎么写，
自己绕、或者干脆不写 `filename`。

⇒ M265 这一站的性质是「**把已有的行为钉住 + 说清怎么用**」，不是加功能。

## 三条规则（这张表是这一站的核心产出）

| | 允许 | 为什么 |
|---|---|---|
| **头名** | 只能是 RFC 7230 **token**（ASCII 字母数字 + `!#$%&'*+-.^_`|~`） | 中文头名浏览器/代理都不认 |
| **头值** | **可以是 UTF-8**，但不许换行/控制字符 | 换行会**注入新头**（响应拆分） |
| **中文文件名** | 走 RFC 6266 双写：`filename="a.txt"; filename*=UTF-8''%E6%8A%A5...` | 老浏览器用 `filename`，新的优先 `filename*` |
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(源: str, tmp_path) -> tuple[str, str, int]:
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    r = subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=90, cwd=str(tmp_path))
    return r.stdout, r.stderr, r.returncode


# ---------------------------------------------------------------------------
# ① 头值：UTF-8 放行
# ---------------------------------------------------------------------------

def test_头值可以是中文(tmp_path):
    """M235 就放开了；这条钉住它别再收回去。"""
    源 = (
        '导入 HTTP服务端\n'
        '令 应 = HTTP服务端.构造响应(200, "ok", "text/plain; charset=utf-8", {"X-Name": "中文值"})\n'
        '打印(应)\n'
    )
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    assert "X-Name: 中文值" in 出, 出[:400]


# ---------------------------------------------------------------------------
# ② 头名：仍然只能是 ASCII token
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("头名", ["X-名字", "中文", "X Name"])
def test_头名必须是ASCII_token(头名, tmp_path):
    """🔴 中文头名**不该**放行 —— 写了浏览器也不认，只会让人以为发了。

    这条与 ① 是一对：**值放 UTF-8、名不放**。混在一起就会有人以为「头都是文本」。
    """
    源 = (
        '导入 HTTP服务端\n'
        f'令 应 = HTTP服务端.构造响应(200, "ok", "text/plain", {{"{头名}": "v"}})\n'
        '打印("没报错（错）")\n'
    )
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 != 0, f"「{头名}」这种头名不该放行：{出[:200]}"
    assert "头名" in (出 + 错), (出 + 错)[:400]


# ---------------------------------------------------------------------------
# ③ 注入：头值里的换行必须挡
# ---------------------------------------------------------------------------

def test_头值里的换行被挡(tmp_path):
    """🔴 响应拆分攻击：`X-A: 1\\r\\nX-B: 2` 会**凭空多出一个头**。

    这条比「中文能不能写」重要得多 —— 它是安全边界，不是体验问题。
    """
    源 = (
        '导入 HTTP服务端\n'
        '令 应 = HTTP服务端.构造响应(200, "ok", "text/plain", {"X-A": "1\\r\\nX-B: 2"})\n'
        '打印("没被挡（错）：" + 应)\n'
    )
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 != 0, f"注入没被挡：{出[:300]}"
    assert "换行" in (出 + 错) or "控制字符" in (出 + 错), (出 + 错)[:400]


# ---------------------------------------------------------------------------
# ④ 中文文件名：RFC 6266 双写（文档里给的就是这个写法，得真能跑）
# ---------------------------------------------------------------------------

def test_中文文件名走RFC6266双写(tmp_path):
    """这条同时是**文档示例的可执行版本** —— 文档里的代码必须跑得通。

    📌 文档改动容易烂（M41 的教训：48 段示例里躺着 4 段真错），
    所以 `构造响应` doc 里那段 `filename*=UTF-8''` 的写法在这里跑一遍。
    """
    源 = r"""导入 HTTP服务端
导入 编码

令 处置 = "attachment; filename=\"report.txt\"; " + "filename*=UTF-8''" + 编码.url编码("报告.txt", 假)
令 应 = 编码.字节文本(HTTP服务端.构造响应(200, 编码.文本字节("x"), "application/octet-stream", {"Content-Disposition": 处置}))
打印(应)
"""
    出, 错, 码 = _跑(源, tmp_path)
    assert 码 == 0, 错[:600]
    # 两个都得在：ASCII 兜底 + UTF-8 真名
    assert 'filename="report.txt"' in 出, 出[:400]
    assert "filename*=UTF-8''%E6%8A%A5%E5%91%8A.txt" in 出, 出[:400]
