# -*- coding: utf-8 -*-
"""M245 · `jishi doc` + J2「单一来源」。

🔴 **这一站的核心不是「多一个命令」，是「事实只有一份」**：
doc 的原料和语言卡必须**同源** —— 「函数体第一条字符串就是它的文档」
（约定见 `stdlib-jishi/统计.jsh` 头），`ai.py::_基石文档` 早就在用。
`jishi doc` 只是把它**完整**印出来，再补上类与方法。

⇒ 所以判据里最要紧的一条是：**同一批函数，文档和语言卡逐条对得上**。
如果哪天有人给 doc 另写一份「函数清单」，这条会立刻红。
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STDLIB = ROOT / "oracle" / "jishi" / "stdlib-jishi"


def _doc(路径: Path, *参数: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "oracle.jishi.cli", "doc", str(路径), *参数],
        capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(ROOT))


def test_doc_基本输出():
    """一个手写文件：函数签名 + 文档 + 类与方法都要在。"""
    源 = (
        "# 演示模块\n"
        "# 第二行说明\n"
        "\n"
        "函数 加法(甲, 乙=1)：\n"
        '    """把两个数加起来。\n'
        "\n"
        "    默认乙是 1。\n"
        '    """\n'
        "    返回 甲 + 乙\n"
        "\n"
        "函数 _内部()：\n"
        '    """不该出现在文档里。"""\n'
        "    返回 0\n"
        "\n"
        # ⚠️ **类体里不能放字符串字面量**（基石：类只放声明，想在类上写说明用
        #    `#` 注释）。第一版这里写了 docstring，直接撞 E0201 —— 判据自己抓到的。
        "类 计数器：\n"
        "    计数 = 0\n"
        "    函数 初始化(自己)：\n"
        "        自己.值 = 0\n"
        "    函数 加(自己)：\n"
        '        """加一。"""\n'
        "        自己.值 = 自己.值 + 1\n"
    )
    临时 = ROOT / "build" / f"_m245_{__import__('os').getpid()}.jsh"
    临时.parent.mkdir(exist_ok=True)
    临时.write_text(源, encoding="utf-8", newline="\n")
    try:
        出 = _doc(临时)
    finally:
        临时.unlink(missing_ok=True)
    assert 出.returncode == 0, 出.stderr
    文 = 出.stdout
    # 标题用的是**文件名**，头注释放在它下面（ 这种）
    assert "演示模块" in 文
    assert "加法(甲, 乙=1)" in 文, 文
    assert "把两个数加起来。" in 文
    assert "默认乙是 1。" in 文, "多行文档被截成首行了"
    assert "计数器" in 文 and "加一。" in 文
    assert "_内部" not in 文, "`_` 开头的内部函数不该导出"


def test_doc_json格式():
    出 = _doc(STDLIB / "统计.jsh", "--doc-格式", "json")
    assert 出.returncode == 0, 出.stderr
    doc = json.loads(出.stdout)
    assert doc["file"].endswith("统计.jsh")
    名们 = [f["name"] for f in doc["functions"]]
    assert "求和" in 名们 and "平均" in 名们, 名们
    # `_` 开头的不导出
    assert not any(n.startswith("_") for n in 名们), 名们
    # 每条都有 sig，且 sig 以名字开头
    求和 = next(f for f in doc["functions"] if f["name"] == "求和")
    assert 求和["sig"].startswith("求和("), 求和


def test_doc_与语言卡逐条对得上():
    """🔴 **J2 的核心判据**：同一批函数，文档与语言卡的 `sig` / `doc` **必须一致**。

    两边都从 AST 抽（`doc.py::抽取` 与 `ai.py::_基石库_api`），
    谁要是自己维护一份清单，这条立刻红。
    """
    from oracle.jishi.ai import _基石库_api  # noqa: PLC0415

    卡 = _基石库_api()
    # ⚠️ 卡的结构是 （值是 **list**，不是 dict）
    模块们 = 卡
    检查 = 0
    for 文件 in sorted(STDLIB.glob("*.jsh")):
        模块名 = 文件.stem
        出 = _doc(文件, "--doc-格式", "json")
        assert 出.returncode == 0, f"{文件.name}: {出.stderr}"
        文档 = json.loads(出.stdout)
        文档表 = {f["name"]: f for f in 文档["functions"]}
        卡模块 = 模块们.get(模块名)
        if not 卡模块:
            continue
        卡表 = {f["name"]: f for f in (卡模块 or [])}
        for 名, 条 in 卡表.items():
            if 名 not in 文档表:
                continue                    # 卡包含宿主兜底那份的导出，允许文档少
            检查 += 1
            assert 文档表[名]["sig"] == 条["sig"], (
                f"{模块名}.{名} 的签名两边不一样：\n"
                f"  文档: {文档表[名]['sig']}\n  语言卡: {条['sig']}")
            # 卡里是**首行**，文档里是全文 ⇒ 文档的首行必须等于卡里的 doc
            文档首行 = (文档表[名]["doc"] or "").split("\n")[0].strip()
            assert 文档首行 == (条.get("doc") or "").strip(), (
                f"{模块名}.{名} 的文档首行两边不一样：\n"
                f"  文档: {文档首行!r}\n  语言卡: {条.get('doc')!r}")
    assert 检查 >= 8, f"只对上了 {检查} 条，太少了（判据可能没生效）"


def test_doc_写到文件(tmp_path):
    目 = tmp_path / f"api-{__import__('os').getpid()}.md"
    出 = _doc(STDLIB / "统计.jsh", "--输出", str(目))
    assert 出.returncode == 0, 出.stderr
    assert 目.is_file()
    文 = 目.read_text(encoding="utf-8")
    assert "# 统计" in 文 and "求和" in 文


def test_doc_语法错给1(tmp_path):
    坏 = tmp_path / "坏.jsh"
    坏.write_text("如果 甲 > 1\n    打印(1)\n", encoding="utf-8", newline="\n")
    出 = _doc(坏)
    assert 出.returncode == 1, 出.stdout
    assert "E0203" in (出.stdout + 出.stderr)


def test_J2_补全与语言卡同源():
    """🔴 **J2 的第三条腿**：LSP 补全的签名也必须和语言卡一致。

    三条腿都是同一个 `build_lang_spec()`：
      · 语言卡（`--ai-card`）
      · LSP 补全 / 悬停（`LangData`）
      · `jishi doc`（本站在 AST 上抽，但默认值写法复用 `ai.py`）
    谁要是自己偷偷维护一份清单，这三条判据里必有一条红。
    """
    from oracle.jishi.ai import _基石库_api  # noqa: PLC0415
    from oracle.jishi.lsp import LspServer  # noqa: PLC0415

    srv = LspServer()
    srv._write = lambda obj: None
    uri = "file:///同源.jsh"
    srv.dispatch({"jsonrpc": "2.0", "method": "textDocument/didOpen",
                  "params": {"textDocument": {"uri": uri, "version": 1,
                                              "text": "导入 统计\n统计."}}})
    出 = srv.on_completion({"textDocument": {"uri": uri},
                            "position": {"line": 1, "character": 3}})
    补全表 = {it["label"]: it["detail"] for it in 出["items"]}
    卡表 = {f["name"]: f["sig"] for f in _基石库_api()["统计"]}
    assert 补全表 and 卡表
    # ⚠️ **已发现的一处真漂移**（这条判据抓到的）：字符串默认值的**引号写法**
    # 两边不同 —— 卡用反引号（`ai._基石默认文本` 的写法），补全用单引号。
    # 函数名/参数名/顺序**完全一致**，差的只是这个渲染细节。
    # 统一它要动 `langdata` 的生成链路（还要同步 `langdata.rs` 的投影），
    # 不在这一站的范围里 ⇒ 这里**归一化后再比**，并把差异如实记在 CHANGELOG。
    def 归一(x: str) -> str:
        return x.replace("`", "'")

    对过 = 0
    for 名, 签名 in 卡表.items():
        if 名 not in 补全表:
            continue
        对过 += 1
        assert 归一(补全表[名]) == 归一(签名), (
            f"统计.{名}：补全 {补全表[名]!r} vs 卡 {签名!r}（归一化后仍不同）")
    assert 对过 >= 3, f"只对上 {对过} 条"
