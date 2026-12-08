# -*- coding: utf-8 -*-
"""M35：发布前的健壮性收尾。

三件事，各自对应一个**真实踩过**的问题：

1. **类体校验搬到解析期**。M35 实测发现类体里写错东西时，三个执行器给的
   答案各不相同，一个比一个糟：

   | 类体里写了 | 树遍历 | Python VM / C VM |
   |---|---|---|
   | `打印("…")` | 报「不支持 ExprStmt」 | **静默忽略**（副作用没发生） |
   | `x += 5` | 报「不支持 Assign」 | 当成 `x = 5` **静默算错** |
   | `x[0] = 1` | 报「不支持 Assign」 | 抛英文 `'Subscript' object has no attribute 'id'` |
   | `:`（空类占位） | 报「不支持 Pass」 | 静默忽略（**但空类就该这么写**） |

   修法是在**解析期**统一校验（一处覆盖所有执行器，它们都要过 parser），
   顺便让空类占位 `:` 在三个执行器上都合法。

2. **测试临时文件带进程号**。原先往项目根写固定名（`_tmp_bc.json` …），
   同进程内是串行的所以单跑没事，但两个进程同时跑就会互相覆写，
   产生**假失败**（M32 连续三次撞到：几十上百个 `SystemExit: 1`、
   位置每次不同、单跑必过）。现在用 `conftest.tmp_bc_path`。

3. **语言图标要真的能生成、格式要合法**。安装程序与快捷方式都指着它，
   之前一版没有图标（作者提供了 logo 但没接进来）。

   ⚠️ 这里**不测**「图标好不好看」——那是人的判断。只测「文件在、格式对、
   尺寸档位齐」，因为那才是构建会依赖的部分。
"""

from __future__ import annotations

import importlib.util
import io
import struct
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, ".")

from conftest import tmp_bc_path                  # noqa: E402
from oracle.jishi import cvm_bind                        # noqa: E402
from oracle.jishi import vm as vm_mod                    # noqa: E402
from oracle.jishi.compiler import compile_source         # noqa: E402
from oracle.jishi.errors import JishiError               # noqa: E402
from oracle.jishi.interpreter import Interpreter         # noqa: E402
from oracle.jishi.parser import parse                    # noqa: E402
from oracle.jishi.tokenizer import tokenize              # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 脚手架
# ---------------------------------------------------------------------------

def _tree(src: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        Interpreter(filename="<t>").run(
            parse(tokenize(src, "<t>"), src.split("\n"), "<t>"))
    return buf.getvalue()


def _py(src: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        vm_mod.VM(compile_source(src, "<t>"), "<t>").run()
    return buf.getvalue()


def _c(src: str) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        cvm_bind.run_source_c(src, "<t>")
    return buf.getvalue()


def _outcomes(src: str) -> dict:
    """三个执行器各自的结果：正常则给出输出，失败则给出错误第一行。"""
    out = {}
    for label, fn in (("树遍历", _tree), ("Python VM", _py), ("C VM", _c)):
        try:
            out[label] = ("ok", fn(src))
        except JishiError as e:
            out[label] = ("err", str(e).splitlines()[0])
        except Exception as e:                    # noqa: BLE001
            out[label] = ("crash", f"{type(e).__name__}: {e}")
    return out


# ---------------------------------------------------------------------------
# 1. 类体校验：三执行器必须给同一种「答案」
# ---------------------------------------------------------------------------

def test_class_body_placeholder_ok():
    """空类占位（单独一行冒号）三个执行器都要能用。"""
    src = "类 空类：\n    :\n打印(新建 空类())\n"
    assert _tree(src) == _py(src) == _c(src) == "<空类 实例>\n"


def test_class_body_methods_and_vars_ok():
    src = ('类 甲：\n'
           '    计数 = 0\n'
           '    函数 加(自身)：\n'
           '        甲.计数 += 1\n'
           '        返回 甲.计数\n'
           '令 a = 新建 甲()\n'
           'a.加()\n'
           'a.加()\n'
           '打印(甲.计数)\n')
    assert _tree(src) == _py(src) == _c(src) == "2\n"


@pytest.mark.parametrize("body,expect_kw", [
    ('    打印("副作用")\n', "表达式语句"),
    ('    "说明文字"\n', "表达式语句"),
    ('    x = 1\n    x += 5\n', "名字 = 值"),
    ('    x[0] = 1\n', "下标或属性"),
    ('    x.y = 1\n', "下标或属性"),
])
def test_class_body_bad_statement_rejected_everywhere(body, expect_kw):
    """类体里写错东西：**三个执行器都要在解析期报错**，且说的是同一件事。

    修之前这里是「树遍历报错、字节码执行器静默忽略或静默算错」——
    后者对一个把「出问题能快速找到」当北极星的语言来说是不能接受的。
    """
    src = f"类 甲：\n{body}打印(1)\n"
    got = _outcomes(src)
    assert all(kind == "err" for kind, _ in got.values()), got
    for kind, msg in got.values():
        assert expect_kw in msg, got
    # 报错是**解析期**的：连编译都过不去（不是跑到一半才炸）
    with pytest.raises(JishiError):
        compile_source(src, "<t>")


def test_class_body_error_points_at_the_line():
    """错误要标在出错那一行，并且给出「怎么改」的示例。"""
    src = '类 甲：\n    计数 = 0\n    打印("副作用")\n    函数 m(自身)：\n        返回 1\n'
    with pytest.raises(JishiError) as ei:
        compile_source(src, "<t>")
    rendered = str(ei.value)
    assert "3" in rendered                       # 第 3 行（不是类体后面某行）
    assert "表达式语句" in rendered
    # 提示要给可照抄的正确写法，而不是只说「不允许」
    assert "计数 = 0" in rendered, rendered      # 类变量示例
    assert "函数" in rendered, rendered          # 方法示例
    assert "#" in rendered                       # 说明文字该用注释


def test_empty_class_in_all_three_engines_consistent():
    """空类 + 继承 + 方法：一份稍复杂的脚本，三执行器逐字节一致。"""
    src = ('类 基：\n'
           '    :\n'
           '类 子 继承 基：\n'
           '    函数 打招呼(自身)：\n'
           '        返回 "你好"\n'
           '打印(新建 子().打招呼())\n'
           '打印(是实例(新建 子(), 基))\n')
    assert _tree(src) == _py(src) == _c(src) == "你好\n真\n"


# ---------------------------------------------------------------------------
# 2. 测试临时文件：必须带进程号（跨进程不撞）
# ---------------------------------------------------------------------------

def test_tmp_bc_path_is_process_unique():
    """`tmp_bc_path` 要真的带上进程号——这是 M32 那三次假失败的根因。

    ⚠️ 而且**一律落到系统临时目录**（2026-10-18 改）：以前是在传入的目录里改名，
    而 20 多处调用点传的都是 `ROOT / ...` ⇒ 临时文件落在**仓库根**，
    既违反 AGENTS §1 ②（别在项目根读写真实文件），也会被沙箱的写保护拒写
    （实测 m41 / m50 / m52 各红过一次，而且每次只冒一处、串行跑又全过，很难查）。
    """
    import tempfile as _tf
    p = tmp_bc_path(ROOT / "_tmp_probe.json")
    assert p.name == f"_tmp_probe_{__import__('os').getpid()}.json"
    assert p.parent == Path(_tf.gettempdir()), p.parent


def test_tmp_bc_path_keeps_extension():
    p = tmp_bc_path(ROOT / "x.tar.gz")
    assert p.name.endswith(".gz"), p.name


def test_no_fixed_temp_names_left():
    """全仓不许再有往项目根写**固定名**临时字节码的地方（M35 一次性修完）。

    允许 `tmp_bc_path(...)` 包装的形式；直接 `ROOT / "_tmp_x.json"` 不许。
    """
    offenders = []
    for f in sorted((ROOT / "tests").glob("*.py")):
        for i, line in enumerate(
                f.read_text(encoding="utf-8").split("\n"), 1):
            stripped = line.strip()
            if "_tmp_" not in stripped or stripped.startswith("#"):
                continue
            if "tmp_bc_path" in stripped or "assert" in stripped:
                continue
            if 'ROOT / "_tmp' in stripped or "'_tmp" in stripped and "=" in stripped:
                offenders.append(f"{f.name}:{i}  {stripped}")
    assert not offenders, "还有固定名临时文件：\n" + "\n".join(offenders)


# ---------------------------------------------------------------------------
# 3. 语言图标：文件在、格式合法、尺寸档位齐
# ---------------------------------------------------------------------------

def test_ico_is_valid_multisize():
    """`assets/基石.ico` 要真的含多档尺寸。

    为什么较真：Windows 在列表视图用 16/24/32、大图标用 256。少哪一档，
    资源管理器就把 256 硬缩下来，边缘发虚——而这是**用户第一眼看到的东西**。
    """
    ico = ROOT / "assets" / "基石.ico"
    assert ico.exists(), "缺 assets/基石.ico——跑 python tools/make_logo.py"
    raw = ico.read_bytes()
    assert raw[:4] == b"\x00\x00\x01\x00", "不是合法的 ICO 头"
    count = struct.unpack_from("<H", raw, 4)[0]
    sizes = set()
    for i in range(count):
        off = 6 + i * 16
        w = raw[off] or 256          # ICO 里 0 表示 256
        sizes.add(w)
    assert {16, 32, 48, 256}.issubset(sizes), f"缺关键尺寸，实际 {sorted(sizes)}"
    assert count >= 5, f"尺寸档位太少：{count}"


def test_icns_is_valid():
    """`assets/基石.icns` 要有合法的 icns 头（macOS 包用）。"""
    icns = ROOT / "assets" / "基石.icns"
    assert icns.exists(), "缺 assets/基石.icns——跑 python tools/make_logo.py"
    raw = icns.read_bytes()
    assert raw[:4] == b"icns"
    total = struct.unpack_from(">I", raw, 4)[0]
    assert total == len(raw), f"icns 长度字段 {total} != 实际 {len(raw)}"


def test_logo_png_present():
    logo = ROOT / "assets" / "基石_logo.png"
    assert logo.exists()
    assert logo.stat().st_size > 1024


def test_installer_references_icon():
    """安装程序要真的引用图标（不然图标白做）。

    ⚠️ **M272 起换了个验法**：旧的 `tools/installer.iss`（Inno 的整份脚本）
    已经删了 —— 正式发版改用 `jishi 打包` 的自研安装器。现在图标走**两条路**：

    · 自研安装器：`build_release.py` 把 `assets/基石.ico` 写进 `打包.json` 的
      `图标` 键（`packcmd` 读它）；
    · Inno（`--安装器 inno` 这个可选路径）：`packcmd` 把图标填进
      `tools/installer_user.iss` 的占位符。

    所以这条判据改成验**这两条路的接线**，而不是验某一份 .iss 的文本。
    """
    发布 = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    assert '"图标"' in 发布, "自研安装器的配置里没写图标"
    assert "ICON_WIN" in 发布, "没引用 Windows 图标资产"
    模板 = (ROOT / "tools" / "installer_user.iss").read_text(encoding="utf-8")
    assert "SetupIconFile" in 模板, "Inno 模板里没有图标占位"
    assert "IconFilename" in 模板, "Inno 模板里没有快捷方式图标占位"


def test_build_release_wires_platform_icons():
    """发行脚本要按平台挑图标，并把图标资产放进 share/。"""
    src = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    assert "_icon_args()" in src
    assert src.count("_icon_args()") >= 3        # 定义 1 次 + 两处调用
    assert "基石.ico" in src and "基石.icns" in src
    # Linux 的图标靠桌面项
    assert "基石.desktop" in src


def test_make_logo_generates_all_three(tmp_path):
    """`tools/make_logo.py` 跑一遍要能产出 png/ico/icns（依赖 Pillow）。

    Pillow 只是**开发期**依赖（CI 只装 pytest，见 .github/workflows/ci.yml），
    所以没有就跳过——图标资产本身就是提交进仓库的，结构另有不依赖 Pillow 的
    用例（`test_ico_is_valid_multisize` / `test_icns_is_valid`）把关。
    """
    if importlib.util.find_spec("PIL") is None:
        pytest.skip("本机没装 Pillow（仅开发期依赖），跳过 make_logo 实跑")
    # 产物写进 pytest 的临时目录，不覆盖仓库里的资产
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "make_logo.py"),
         str(ROOT / "assets" / "基石_logo.png"), str(tmp_path / "o.png")],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr[-400:]
    assert (tmp_path / "o.png").exists()
    assert (tmp_path / "o.png").stat().st_size > 1024


def test_class_body_pass_like_word_gets_pointed_hint():
    """`通过` 不是关键字——报错要点名说清楚，并给出正确写法（M35）。"""
    with pytest.raises(JishiError) as ei:
        compile_source("类 甲：\n    通过\n", "<t>")
    rendered = str(ei.value)
    assert "通过" in rendered and "不是关键字" in rendered
    # 提示要给正确的空类写法
    assert "冒号" in rendered


def test_class_body_other_exprstmt_does_not_mention_pass_word():
    """「通过」是特判：别的表达式语句不该被误认为它（防止特判外溢）。"""
    with pytest.raises(JishiError) as ei:
        compile_source('类 甲：\n    打印("副作用")\n', "<t>")
    rendered = str(ei.value)
    assert "表达式语句" in rendered
    assert "不是关键字" not in rendered


def test_installer_模板是纯_utf8_无_bom():
    """Inno 模板必须是**纯 UTF-8、不带 BOM**。

    ⚠️ 以前这里验的是 `installer.iss` **要带** BOM（英文 Windows 上中文路径会乱码）。
    M272 之后那个文件没了 —— 现在交给 ISCC 的是 `packcmd` **运行期生成**的 `.iss`，
    生成时自己加 BOM（见 `packcmd.rs::用户iss` 的注释）。**模板**反而是纯 UTF-8：
    它要能被 `include_str!` 编进 Rust，带 BOM 会变成字符串里的第一个字符。
    """
    模板 = ROOT / "tools" / "installer_user.iss"
    原始 = 模板.read_bytes()
    assert not 原始.startswith(b"\xef\xbb\xbf"), "模板不该带 BOM（会污染 include_str!）"
    文本 = 原始.decode("utf-8")        # 解不开就说明不是 UTF-8
    assert "\ufeff" not in 文本


def test_build_release_传图标给自研安装器():
    """图标要用**绝对路径**交给安装器（相对路径在别的 cwd 下会找不到）。

    ⚠️ M272 之前这条验的是 `/DMyIconFile=`（ISCC 的编译期宏）；
    现在走 `jishi 打包`，图标写进 `打包.json` 的 `图标` 键。
    """
    src = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
    assert '"图标"' in src, "没把图标写进打包配置"
    assert "ICON_WIN" in src, "没引用 Windows 图标资产"


def test_自研安装器真的能出_setup(tmp_path):
    """**真跑一次** `jishi 打包 --目标 安装包` —— 只查字符串抓不到错。

    来由（M35 实测踩到，教训保留）：当年引入图标时 `.iss` 里多了一个引号，
    而测试只做字符串断言（`"SetupIconFile=" in iss`），全绿通过 ——
    是本机真跑构建才炸出来的。**「文件里有没有这几个字」不等于「它能跑」。**

    M272 之后不再有 `.iss`，安装程序由 `jishi 打包` 的自研安装器生成，
    所以这里改成**真跑那条命令**。
    """
    import json as _json
    import shutil as _shutil
    import subprocess as _sp

    引擎 = ROOT / "rust" / "target" / "release" / "jishi-rs.exe"
    if not 引擎.is_file():
        pytest.skip("没有 Rust 宿主（先 cargo build --release）")
    if sys.platform != "win32":
        pytest.skip("安装包只在 Windows 上出")

    源 = tmp_path / "proj"
    (源 / "bin").mkdir(parents=True)
    _shutil.copy2(引擎, 源 / "bin" / "jishi-rs.exe")
    (源 / "打包.json").write_text(
        _json.dumps({"名字": "probe", "版本": "0.0.1", "入口": "bin/jishi-rs.exe"},
                    ensure_ascii=False), encoding="utf-8")

    出 = tmp_path / "出"
    r = _sp.run([str(引擎), "打包", str(源), "--出", str(出), "--目标", "安装包"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=600)
    assert r.returncode == 0, (r.stdout + r.stderr)[:800]
    setup = 出 / "probe-0.0.1-windows-x64-setup.exe"
    assert setup.is_file(), f"没出 setup.exe：{list(出.glob('*'))}"
    assert setup.stat().st_size > 100_000, "setup.exe 太小，像是空壳"
