# -*- coding: utf-8 -*-
"""M255 · 脚手架三层：`新项目` / `新包` / `新服务`。

## 这一站的核心规矩

**每个模板都要能在 CI 里真跑通**（M41 的教训：48 段示例里躺着 4 段真错）。
所以每条判据都做两件事：
① 生成之后**文件齐全**；
② **真跑一遍**（`jishi 测试 .` 得通过 / `jishi 入口.jsh` 得跑出东西）。

## 这一站自己被这些判据抓到三次

模板第一版就有三个真错，全是「真跑」抓出来的，不是我读出来的：

1. **`新包` 的测试直接调 `求和(...)`** —— 测试文件是独立程序，看不到另一个文件的函数
   ⇒ 「找不到名字「求和」」。
2. 改成 `导入 {名}` ⇒ 「没有找到标准库模块」—— 本地包要写全 `从 本地包`。
3. 再改 ⇒ 「没有找到本地包」—— **Rust 版的 `测试` 没有** Python 那套
   「把包父目录当包根」的逻辑（`_包根候选`）。⇒ 测试改成**自包含**。
4. **`新服务` 的测试按字典取 `响应["状态"]`** ⇒ 「文本不能取下标」——
   `构造响应` 返回的是**拼好的 HTTP 报文**（文本）。
5. 改 `文本.包含(...)` ⇒ 「模块「文本」里没有「包含」」—— 它是**方法**（`串.包含(x)`）。

📌 这五条就是「模板必须真跑」的全部理由。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(args, cwd, timeout=180):
    return subprocess.run([str(RUST)] + args, cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def _生成(cmd, 名, tmp_path):
    r = _跑([cmd, 名], tmp_path)
    assert r.returncode == 0, f"{cmd} 失败了：{(r.stdout + r.stderr)[:600]}"
    目录 = tmp_path / 名
    assert 目录.is_dir(), f"{cmd} 没建出目录"
    return 目录


# ---------------------------------------------------------------------------
# 一、新项目（应用）
# ---------------------------------------------------------------------------

def test_新项目_文件齐全且测试通过(tmp_path):
    """应用脚手架：入口 + 测试 + 打包配置 + 说明，四样缺一不可。

    ⚠️ 「四样」不是凑数：老版只有 `hello.jsh` + `说明.md`，用户不知道
    **怎么写测试**、**怎么打包** —— 那两个缺口正是这三个文件补的。
    """
    目录 = _生成("新项目", "演示", tmp_path)
    for f in ("hello.jsh", "hello_test.jsh", "打包.json", "说明.md"):
        assert (目录 / f).is_file(), f"缺 {f}"

    # ① 入口能跑
    r = _跑(["hello.jsh"], 目录)
    assert r.returncode == 0, (r.stdout + r.stderr)[:600]
    assert "你好，世界！" in r.stdout, f"输出不对：{r.stdout[:400]}"

    # ② 测试能过（这是「用户知道怎么写测试」的示范）
    r2 = _跑(["测试", "."], 目录)
    文 = r2.stdout + r2.stderr
    assert r2.returncode == 0, f"测试没过：{文[:800]}"
    assert "1/1" in 文, f"测试文件没跑到：{文[:400]}"


def test_新项目的打包json能被读(tmp_path):
    """`打包.json` 要真能被 `jishi 打包` 读（不是摆着看的）。"""
    import json
    目录 = _生成("新项目", "打包测", tmp_path)
    文 = json.loads((目录 / "打包.json").read_text(encoding="utf-8"))
    # 字段名要与 `packcmd._读配置` 认的那几个一致
    assert 文["名字"] == "打包测"
    assert "版本" in 文 and "入口" in 文
    assert 文["入口"].endswith(".exe"), "入口应当是最终产物名"


# ---------------------------------------------------------------------------
# 二、新包（库）
# ---------------------------------------------------------------------------

def test_新包_文件齐全且测试通过(tmp_path):
    """库脚手架：`包.json` + 实现 + 测试 + README。

    ⚠️ **实现文件不该有输出** —— 它是库，不是程序。判据顺手钉这条：
    如果 `jishi 名字.jsh` 打印了东西，说明模板把「演示代码」混进库里了。
    """
    目录 = _生成("新包", "我的工具", tmp_path)
    for f in ("包.json", "我的工具.jsh", "我的工具_test.jsh", "README.md"):
        assert (目录 / f).is_file(), f"缺 {f}"

    import json
    元 = json.loads((目录 / "包.json").read_text(encoding="utf-8"))
    assert 元["名字"] == "我的工具"
    assert 元["入口"] == "我的工具.jsh"
    # 这些字段都在 `packages.ALLOWED_META_KEYS` 里（拼错会被发布时拦下）
    assert set(元) <= {"名字", "版本", "描述", "依赖", "入口", "许可", "作者",
                       "主页", "关键字", "基石版本"}, f"有拼错的字段：{set(元)}"

    # ① 库文件本身**不该**打印（跑了也不报错）
    r = _跑(["我的工具.jsh"], 目录)
    assert r.returncode == 0, (r.stdout + r.stderr)[:400]
    assert r.stdout.strip() == "", f"库文件打印了东西（它不该是程序）：{r.stdout[:200]}"

    # ② 测试能过
    r2 = _跑(["测试", "."], 目录)
    文 = r2.stdout + r2.stderr
    assert r2.returncode == 0, f"测试没过：{文[:800]}"
    assert "1/1" in 文


# ---------------------------------------------------------------------------
# 三、新服务（HTTP）
# ---------------------------------------------------------------------------

def test_新服务_文件齐全且测试通过(tmp_path):
    """服务脚手架：入口 + 测试 + 说明。

    ⚠️ **测试不起真服务** —— 只测「响应构造」和「路由匹配」两件纯逻辑。
    起真服务要端口、要等、要关，在测试里只会不稳定（M115 的教训）。
    「真能起服务」由人验（README 写了 `curl` 怎么试）—— 我本机验过：
    首页 / 路径参数 / 404 都对。
    """
    目录 = _生成("新服务", "我的站点", tmp_path)
    for f in ("服务.jsh", "服务_test.jsh", "说明.md"):
        assert (目录 / f).is_file(), f"缺 {f}"

    r = _跑(["测试", "."], 目录)
    文 = r.stdout + r.stderr
    assert r.returncode == 0, f"测试没过：{文[:900]}"
    assert "1/1" in 文

    # 入口里必须真的在监听（而不是只有注释）
    src = (目录 / "服务.jsh").read_text(encoding="utf-8")
    assert "HTTP服务端.启动" in src, "服务入口没真的起服务"
    assert "127.0.0.1" in src or "8000" in src
    # ⚠️ 默认只监听本机 —— 这是安全默认，模板不该悄悄开 0.0.0.0
    assert "0.0.0.0" not in src, "模板默认监听了所有网卡 —— 不安全"


def test_三个命令都会拒绝已存在的目录(tmp_path):
    """三个都要在「目录已存在」时明确拒绝，不能覆盖用户的东西。"""
    for cmd, 名 in (("新项目", "重复"), ("新包", "重复"), ("新服务", "重复")):
        (tmp_path / 名).mkdir(exist_ok=True)
        r = _跑([cmd, 名], tmp_path)
        assert r.returncode != 0, f"{cmd} 居然覆盖了已存在的目录"
        assert "已存在" in (r.stdout + r.stderr), (r.stdout + r.stderr)[:300]
        (tmp_path / 名).rmdir()
