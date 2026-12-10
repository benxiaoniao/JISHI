# -*- coding: utf-8 -*-
"""M281 · 文档站少写 90 行（P-5 / P-6 / P-7）。

## P-5 `站点.从Markdown`

磐石 IDE 为了写文档站**自己写了 90 行** Markdown 转换。
「用基石写文档站」要成为常见路径，这个该内建。

**范围划死**（不做脚注 / HTML 内嵌 / 数学公式 —— 理由在函数文档里）：
标题 / 段落 / 代码块 / 行内代码 / 粗斜体 / 列表 / 链接 / 表格 / 引用 / 分隔线。

🔴 **输出一律经过转义**，代码块里的也转义 —— Markdown 的语义是
「代码里的东西原样**显示**」，不是「当 HTML 执行」。

## P-6 卡里给字段与例子

`站点.布局` 的签名是 `布局(选项=空)`，卡里只有一句「补齐一份布局」——
**看不出 11 个键叫什么**。`导航项` 给成 `{"标题","路径"}` 就报错，
正确的形态是**二元组列表**。⇒ `卡_模块补充` 补一张字段表 + 一个最小可跑例子。

## P-7 `打包` 认 `排除`

`打包.生成(来源, 出, {"排除": ["b"]})` 以前**静默无效**。
打包是「**给出去**」的动作，能少一次复制就少一次泄密面
（IDE 的 `.panshi/设置.json` 存着明文密钥）。
"""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import rust_exe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RUST_EXE = rust_exe_path()

#: 一份**真实的** README 摘要：有表格、有代码块、有嵌套列表、有引用、有链接。
样本 = """# 记账

一个记账工具。**纯文本**存储，*不用数据库*。

## 安装

```bash
pip install 记账
```

或者用 `精石 安装 记账`。

- 快速开始
- 进阶
  - 多账户
  - 分类预算
- 常见问题

| 命令 | 作用 |
|---|---|
| `记账 加` | 记一笔 |
| `记账 看` | 看报表 |

> 提示：先跑 `记账 初始化`。

详见 [文档](https://例子.cn/doc)。

---

结束。
"""


def _跑(引擎: str, tmp: Path, 源码: str) -> str:
    (tmp / "程序.jsh").write_text(源码, encoding="utf-8", newline="\n")
    if 引擎 == "py":
        命令 = [sys.executable, "-m", "oracle.jishi.cli", "程序.jsh"]
        cwd = str(tmp)
    else:
        命令 = [str(RUST_EXE), "程序.jsh"]
        cwd = str(tmp)
    r = subprocess.run(命令, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", timeout=180)
    assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")[-600:]
    return (r.stdout or "").replace("\r\n", "\n")


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_Markdown_关键结构都在(引擎, tmp_path):
    """**用真实 README** 跑，检查关键结构（不是「随便造一段」）。

    只验「结构在不在」，不验整段 HTML —— 那会把判据变成「我写对了」的复印件。
    """
    if 引擎 == "rs" and not RUST_EXE.is_file():
        pytest.skip("没有 Rust 发行版")
    源 = ("导入 站点\n"
          + "令 正文 = 站点.从Markdown(" + json.dumps(样本, ensure_ascii=False) + ")\n"
          + "打印(正文)\n")
    出 = _跑(引擎, tmp_path, 源)

    要验 = [
        ("<h1>记账</h1>", "一级标题"),
        ("<h2>安装</h2>", "二级标题"),
        ("<strong>纯文本</strong>", "粗体"),
        ("<em>不用数据库</em>", "斜体"),
        ('<pre><code class="bash">', "围栏代码块（带语言）"),
        ("<code>精石 安装 记账</code>", "行内代码"),
        ("<ul>", "无序列表"),
        ("<ul><li>多账户</li>", "嵌套列表（第二层）"),
        ("<table>", "表格"),
        ("<th>命令</th>", "表头"),
        ("<td>记一笔</td>", "单元格"),
        ("<blockquote>", "引用"),
        ('<a href="https://例子.cn/doc">文档</a>', "链接"),
        ("<hr>", "分隔线"),
    ]
    for 片, 说明 in 要验:
        assert 片 in 出, f"[{引擎}] 少了{说明}：{片}\n--- 实际 ---\n{出[:900]}"


@pytest.mark.parametrize("引擎", ["py", "rs"])
def test_Markdown_会转义_不执行标签(引擎, tmp_path):
    """🔴 **安全**：代码块里的 `<b>` 必须**显示**成 `&lt;b&gt;`，不能变成真标签。

    这是「Markdown 里的东西原样显示」的底线。放宽了就是 XSS 的口子。
    """
    if 引擎 == "rs" and not RUST_EXE.is_file():
        pytest.skip("没有 Rust 发行版")
    源 = ("导入 站点\n"
          + "打印(站点.从Markdown(" + json.dumps(
              '```\n<script>alert(1)</script>\n```\n\n正文里的 <b> 也要转义。\n',
              ensure_ascii=False) + "))\n")
    出 = _跑(引擎, tmp_path, 源)
    assert "<script>" not in 出, f"[{引擎}] 脚本标签没被转义！\n{出}"
    assert "&lt;script&gt;" in 出, f"[{引擎}] 代码块里该显示成转义后的形式：\n{出}"
    assert "&lt;b&gt;" in 出, f"[{引擎}] 正文里的 <b> 没转义：\n{出}"


def test_两个执行器逐字一致(tmp_path):
    """`从Markdown` 是**两份实现**（`.py` 与 `rust/site.rs`），必须同一结果。

    ⚠️ 差一个空格会让 `conformance` 红 —— 与其到那儿才发现，不如这儿先钉。
    """
    if not RUST_EXE.is_file():
        pytest.skip("没有 Rust 发行版")
    源 = ("导入 站点\n"
          + "打印(站点.从Markdown(" + json.dumps(样本, ensure_ascii=False) + "))\n")
    甲 = _跑("py", tmp_path, 源)
    乙 = _跑("rs", tmp_path, 源)
    assert 甲 == 乙, f"两个执行器不一致：\n--- py ---\n{甲[:600]}\n--- rs ---\n{乙[:600]}"


def test_卡里有站点的字段与例子():
    """**P-6**：卡里要能看到 `导航项` 是二元组、`页` 三个键、以及一个可跑的例子。

    只验 Python 侧（Rust 侧由 `test_m90` 的逐字节比兜着）。
    """
    from oracle.jishi.ai import render_ai_card

    卡 = render_ai_card(模块="站点")
    for 要 in ("导航项", "二元组", "标题", "路径", "正文", "从Markdown"):
        assert 要 in 卡, f"站点卡里没有「{要}」"
    assert "```jishi" in 卡, "站点卡里没有可跑的例子"
    assert "布局表" in 卡 and "页面" in 卡, "例子里没体现 布局 + 页面"


def test_打包排除真的不进包(tmp_path):
    """**P-7**：`排除` 之后包里**确实没有**那些文件（不是「清单里没有」）。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "src" / "密钥.json").write_text("secret", encoding="utf-8")
    (tmp_path / "src" / "bin").mkdir()
    (tmp_path / "src" / "bin" / "x.txt").write_text("x", encoding="utf-8")

    源 = ("导入 打包\n"
          "打包.生成(\"src\", \".\", {\"名字\": \"测试\", \"排除\": [\"密钥.json\"]})\n"
          "打印(\"ok\")\n")
    _跑("py", tmp_path, 源)

    包们 = list(tmp_path.glob("*.zip"))
    assert 包们, f"没打出包：{list(tmp_path.iterdir())}"
    with zipfile.ZipFile(包们[0]) as z:
        名们 = z.namelist()
    assert not any("密钥" in n for n in 名们), f"排除没生效，包里还有密钥：{名们}"
    assert any(n.endswith("a.txt") for n in 名们), f"该留的没留下：{名们}"


def test_排除按路径段_不误伤同前缀(tmp_path):
    """🔴 **最容易写错的地方**：`排除: ["b"]` 不该把 `bin/` 也排掉。

    纯字符串前缀匹配会把 `bin/` 排掉 —— 那是「按路径段」与「按前缀」的区别。
    """
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "src" / "b").mkdir()
    (tmp_path / "src" / "b" / "x.txt").write_text("x", encoding="utf-8")
    (tmp_path / "src" / "bin").mkdir()
    (tmp_path / "src" / "bin" / "y.txt").write_text("y", encoding="utf-8")

    源 = ("导入 打包\n"
          "令 m = 打包.清单(\"src\", {\"名字\": \"测试\", \"排除\": [\"b\"]})\n"
          "遍历 项 在 m[\"文件们\"]：\n"
          "    打印(项[\"路径\"])\n")
    出 = _跑("py", tmp_path, 源)
    assert "bin/y.txt" in 出, f"`排除: [\"b\"]` 误伤了 bin/：{出}"
    assert "b/x.txt" not in 出, f"`排除: [\"b\"]` 没排掉 b/：{出}"
