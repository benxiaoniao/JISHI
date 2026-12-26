# -*- coding: utf-8 -*-
"""M270 硬闸门：**格式化前后编译出的字节码必须逐字节相同**。

这是这一站唯一真正重要的判据 —— printer 写得难看没关系，**改语义不行**。

做法：扫 `conformance` 用到的全部语料（5 个 glob，见 `tools/conformance.py`
的 `CORPUS_SOURCES`），对每份能正常编译的：
  1. `compile_source(原文)` → 字节码 A
  2. `打印程序(parse_source(原文))` → 格式化后源码
  3. `compile_source(格式化后)` → 字节码 B
  4. **A == B**

⚠️ **有注释的语料跳过**：这一版 printer 不回填注释（第 2 阶段才做），
`jishi 格式化` 遇到注释会退回文本层。这里如实跳过并列出来，不假装验过。
"""

import glob
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from oracle.jishi import fmt_printer                      # noqa: E402
from oracle.jishi import formatter as _格式化器            # noqa: E402
from oracle.jishi import opcodes as _O                     # noqa: E402
from oracle.jishi.compiler import compile_to_json          # noqa: E402
from oracle.jishi.parser import parse_source               # noqa: E402


def _排版(源: str):
    """返回 (格式化后源码, 是否走了文本层回退)。

    M319：AST printer 不认识「多语句匿名函数」（块体跨行）—— 它如实抛
    `NotImplementedError`，与 `jishi 格式化` 一样退回文本层。回退后的结果
    照样进「语义指纹不变 / 幂等」两条闸门，不是跳过。
    """
    try:
        return fmt_printer.打印程序(parse_source(源)), False
    except NotImplementedError:
        return _格式化器.format_source(源), True

#: 与 `tools/conformance.py` 的 `CORPUS_SOURCES` 一致
语料 = []
for _类, _模式 in [
    ("lang", "tests/cases/*.jsh"),
    ("lang", "tests/error_cases/*.jsh"),
    ("frontend", "tests/frontend_cases/*.jsh"),
    ("examples", "examples/**/*.jsh"),
    ("stdlib", "oracle/jishi/stdlib-jishi/*.jsh"),
]:
    语料.extend(sorted(glob.glob(str(ROOT / _模式), recursive=True)))


def _语义指纹(源: str):
    """编译成功 → **不带位置信息的**语义指纹；失败 → None。

    🔴 **为什么要剥掉位置**：格式化会**重排行**（`jishi 格式化` 不保留空行），
    于是每条指令的**行号**必然变。比完整字节码的话，155 个语料会 155 个全红 ——
    而它们其实**语义完全一样**。

    剥掉的是：
    · `instrs` 里每 4 个一组的**第 4 位**（行号）；
    · `firstlineno`（函数起始行）；
    · `checksum` / `opcode_names`（前者随内容变、后者是引擎级常量）。

    ⚠️ **指令序列本身一个字节都不放过** —— 顺序、常量池、名字表、局部变量、
    跳转目标全在指纹里。printer 要是把语句顺序搞错、或者少了个参数，
    这里立刻就能看出来。
    """
    try:
        import json as _json
        body = _json.loads(compile_to_json(源, "<闸门>"))
    except Exception:
        return None
    #: 🔴 **每条指令 6 个 int32**：`(op, a, b, c, line, col)` —— 见
    #: `docs/前端契约.md` 与 `compiler.py` 的 `O.Instr(op, a, b, c, line, col)`。
    #: 我第一版按 4 个一组剥，剥掉的是 `c` 而不是 `line`，于是「行号变了」
    #: 变成了「操作数变了」，154 个语料假红。
    每组 = 6
    for 码 in body.get("payload", {}).get("codes", []):
        原 = 码.get("instrs") or []
        if len(原) % 每组 != 0:
            # 结构变了（不是 6 元组）⇒ 不猜，原样比（会红，提醒有人动了指令格式）
            码["instrs"] = 原
        else:
            # 留前 4 个（op, a, b, c），丢最后 2 个（line, col）
            # M322：`CALLM_FF/GG` 的 `c` 存的是「原 GET_ATTR 的列」（报错定位用），
            # 不是语义操作数 —— 格式化会重排缩进/空白，列必然变（与 line/col 同理），
            # 所以指纹里把它归一成 0；`a`/`b` 与指令序列一个不放过。
            出 = []
            for k in range(0, len(原), 每组):
                op, a, b, c = 原[k:k + 4]
                if op in (_O.Op.CALLM_FF, _O.Op.CALLM_GG):
                    c = 0
                出.extend((op, a, b, c))
            码["instrs"] = 出
        码.pop("firstlineno", None)
    body.pop("checksum", None)
    body.pop("opcode_names", None)
    return _json.dumps(body, ensure_ascii=False, sort_keys=True)


def _字节码(源: str):
    """兼容旧名：现在给的是**语义指纹**（去掉位置信息）。"""
    return _语义指纹(源)


def _可比的():
    """筛出「去注释后仍能编译」的语料。

    🔴 **为什么先去掉注释**：语料里 57/58 都带注释，而这一版 printer 不回填
    注释（`jishi 格式化` 遇到注释会退回文本层）。直接拿原文件，能测的只剩 1 个
    —— 硬闸门就白设了。

    ⚠️ **两边都从同一份「去注释源码」出发**，所以行号表也对得上：
    `去注释(源)` 编译一次，`打印程序(parse(去注释(源)))` 再编译一次，比这两者。
    """
    出 = []
    for p in 语料:
        try:
            源 = Path(p).read_text(encoding="utf-8")
        except Exception:
            continue
        净 = fmt_printer.去注释(源)
        if not 净.strip():
            continue          # 整份都是注释 — 去完就空了，没法测
        if _字节码(净) is None:
            continue          # 本来就是错误语料
        出.append((p, 净))
    return 出


def test_语料够多_否则这条判据是白测():
    """防空跑：语料为 0 时下面那条会「全部通过」。"""
    可 = _可比的()
    assert len(可) >= 50, f"可比语料只有 {len(可)} 个 —— 是不是语料路径变了？"


def test_格式化前后字节码逐字节相同():
    """🔴 M270 的硬闸门。

    逐个语料比对，**失败时把那份语料的路径与前后两版源码都打出来** ——
    只报「有 N 个不一致」等于让人自己去猜是哪个。

    M347：这是纯函数型重活（整份语料格式化+编译 ~35s，不断言墙钟）—— 输入
    （语料 + `oracle/jishi` 的解析/编译/printer/opcodes 源码）没变时复用上次的
    差异报告（`conftest.只读结果缓存`；有失败不缓存；`JISHI_NO_TEST_ARTIFACT_CACHE=1`
    强制真跑）；断言仍逐条在报告上跑。
    """
    from conftest import 只读结果缓存
    键文件们 = [*sorted((ROOT / "oracle" / "jishi").rglob("*.py"))]
    for 模式 in ("tests/cases/*.jsh", "tests/error_cases/*.jsh",
                 "tests/frontend_cases/*.jsh", "examples/**/*.jsh",
                 "oracle/jishi/stdlib-jishi/*.jsh"):
        键文件们 += sorted(ROOT.glob(模式))

    def 生成():
        失败 = []
        回退 = []
        for p, 源 in _可比的():
            甲 = _字节码(源)
            格式, 走文本层 = _排版(源)
            if 走文本层:
                回退.append(Path(p).relative_to(ROOT).as_posix())
            乙 = _字节码(格式)
            if 甲 != 乙:
                失败.append([Path(p).relative_to(ROOT).as_posix(), 源, 格式])
        return {"失败": 失败, "回退": 回退}

    报告 = 只读结果缓存("m270_字节码闸门", "格式化前后字节码逐字节相同", 键文件们, 生成,
                        可缓存=lambda r: not r.get("失败"))
    失败 = [tuple(x) for x in 报告["失败"]]
    回退 = 报告["回退"]
    assert not 失败, (
        f"{len(失败)} 个语料格式化之后字节码变了（printer 改语义了）：\n"
        + "\n".join(f"  · {名}" for 名, _, _ in 失败[:12])
    )
    assert len(回退) <= 3, f"走文本层回退的语料比预期多：{回退}"

def test_幂等_格式化两次等于一次():
    """格式化必须是幂等的 —— 不然每次存盘都会产生 diff。"""
    坏 = []
    for p, 源 in _可比的():
        一, _ = _排版(源)
        二, _ = _排版(一)
        if 一 != 二:
            坏.append(Path(p).relative_to(ROOT).as_posix())
    assert not 坏, f"这些语料格式化两次结果不同：{坏[:10]}"
