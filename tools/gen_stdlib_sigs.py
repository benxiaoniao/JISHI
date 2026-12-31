# -*- coding: utf-8 -*-
"""标准库函数签名表生成器（M51）。

## 为什么要有它

宿主要支持**命名参数**调用（`加密.摘要("abc", 算法="md5")`），就必须知道
「这个函数的第几个参数叫什么名字」。Node / Rust 两宿主都做不到运行时反射
（JS 拿得到形参名，但那是**宿主自己写的** `s` / `width`，与 Python 侧
的 `文本` / `宽度` 对不上；Rust 的函数指针根本没有参数名）。

三条路：

1. 在两宿主源码里**手抄**一张参数名表 —— 那就成了「同一件事写三遍」，
   正是 M51–M53 要消灭的东西，而且会漂移。
2. 让语言侧把签名编进字节码 —— 要改字节码格式，工程量远超「一致性止血」。
3. **从 Python 侧的标准库源码生成**两张表（本脚本）—— 事实源仍然是
   `oracle/jishi/stdlib/*.py`（与 `jishi --lang-spec` 同源），两宿主只是消费生成物。
   **零手抄、零漂移**。

选 3。

## 键为什么是「模块.函数」而不是「函数」

全库有 19 组**跨模块同名函数**（`解析` 在 json / 参数 / 日期 都有，
`计数` 在 容器 / 文本 / 迭代 都有……）。只按函数名查会歧义，
所以生成物一律用 `模块.函数` 限定。

## 产物

- `rust/src/stdlib_sigs.rs`  → `pub fn sigof("模块.函数") -> Option<(usize, &'static [&'static str])>`

📌 **M225（0.3.7）**：`oracle/node/stdlib_sigs.js` 那份产物**已删**（Node 宿主退役）。
宿主要接命名参数就照 `stdlib_sigs.rs` 这张表来 —— 表是事实源，实现可以少，口径不能分。

宿主在收到命名参数时按同一张表把名字映射回位置参数，
**各引擎因此给出同一结果**（而不是像以前那样静默丢掉 kwargs）。

## 用法

    python tools/gen_stdlib_sigs.py            # 重新生成两个产物
    python tools/gen_stdlib_sigs.py --check    # 只校验产物是否与源码同步（不写盘）

`--check` 供 `tests/test_m51_consistency.py` 使用：改了 Python 侧标准库
却忘了重新生成，测试会直接报红 —— 这就是「漂移检测」的一部分。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: Python 侧有、但**宿主侧故意没有**的模块。
#:
#: `测试` 是 Python 侧的测试框架自身（`导入 测试` 用来写测试用例），
#: 它依赖宿主的进程模型，跨语言宿主没有对应物，属**显式豁免**。
#: 豁免必须写在这里，不许让检测测试静默略过 —— 新增模块忘了做宿主时，
#: 报红才是对的（M50 第一批就是这么翻车的）。
HOST_EXEMPT: frozenset[str] = frozenset({"测试"})

RUST_OUT = ROOT / "rust" / "src" / "stdlib_sigs.rs"


def collect() -> dict[str, dict[str, list]]:
    """扫描 `oracle/jishi/stdlib/*.py`，返回 `{模块: {函数: [必填数, [参数名…]]}}`。"""
    from oracle.jishi import ai  # 延迟导入：保证 sys.path 已就绪

    pkg_dir = Path(ai._stdlib_dir())
    out: dict[str, dict[str, list]] = {}
    for fn in sorted(pkg_dir.glob("*.py")):
        if fn.name.startswith("_"):
            continue
        mod = fn.stem
        try:
            tree = ast.parse(fn.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - 源码坏了自然有别的测试报
            continue
        funcs: dict[str, list] = {}
        # 复用 ai._收集函数：它会往 `__基石新建__` 里再看一层
        # （日志 / 测试 把函数定义在那个工厂函数内部）。签名事实源必须
        # 与 `jishi --lang-spec` 完全一致，所以不另写一套 AST 遍历。
        for f in _collect_sigs(tree.body):
            funcs[f.name] = f.as_entry()
        if funcs:
            out[mod] = funcs

    # M202b：**只存在于基石库层（`.jsh`）的模块**也要有签名。
    # 判断规则与 `ai._stdlib_api` 一致：`.py` 有就以 `.py` 为准（它是契约），
    # 没有才从 `.jsh` 抽。写在 `.jsh` 里的函数**同样是标准库**，宿主做命名参数
    # 映射时必须认识它们 —— 否则 `数据库.查询(库, "t", 排序="金额")` 会因为
    # 「表里没有这个签名」被拦下来，而它明明是个合法调用。
    for mod, funcs in _jsh_sigs().items():
        if mod not in out:
            out[mod] = funcs
    return out


def _jsh_sigs() -> dict[str, dict[str, list]]:
    """扫 `oracle/jishi/stdlib-jishi/*.jsh`，返回与 `.py` 那边**同形状**的签名。

    为什么不能只靠 `.py`：M202b 把 `数据库` 整个搬成了 `.jsh`（不再有 .py 兜底），
    从那天起「事实源」里就少了一个模块 —— 签名表与语言卡会一起缺它。
    """
    from oracle.jishi import jishilib
    from oracle.jishi import parser as jparser
    from oracle.jishi import ast_nodes as A

    d = Path(jishilib.lib_dir())
    出: dict[str, dict[str, list]] = {}
    if not d.is_dir():
        return 出
    for fn in sorted(d.glob("*.jsh")):
        mod = fn.stem
        try:
            prog = jparser.parse_source(fn.read_text(encoding="utf-8"), fn.name)
        except Exception:  # noqa: BLE001 —— 库文件坏了不该让整张表生成失败
            continue
        定义 = {n.name: n for n in prog.body if isinstance(n, A.FuncDef)}
        函数们: dict[str, list] = {}
        for 导出, 源名 in jishilib._export_names(prog):
            node = 定义.get(源名)
            if node is None:
                continue
            必填 = len(node.params) - len(node.defaults)
            函数们[导出] = [必填, list(node.params), None]
        if 函数们:
            出[mod] = 函数们
    return 出


class _Sig:
    """一个公开函数的签名要点。"""

    __slots__ = ("name", "required", "params", "vararg")

    def __init__(self, node: ast.FunctionDef) -> None:
        a = node.args
        # 位置参数 + 仅关键字参数，顺序即调用时的位置顺序
        names = [x.arg for x in a.args] + [x.arg for x in a.kwonlyargs]
        # 只统计**位置参数里的必填段**：宿主是按位置调用的，而「跳过前面的
        # 可选参数、只给后面的」不能靠补 None 糊弄（`None` 未必等价于「不给」），
        # 映射时会单独报错（见 vm.js / lib.rs）。
        n_req = len(a.args) - len(a.defaults)
        self.name = node.name
        self.required = n_req
        self.params = names
        # ⚠️ `*参数`（R6.4 补）：`压缩.打包(zip路径, *文件或目录)`、
        # `文本.格式化(模板, *参数)`、`路径.连接(*部分)`… —— 这类函数
        # **位置参数的个数没有上限**。以前这张表不记它，于是「上限 =
        # 参数名个数」这条规则**会把合法的变参调用拦下来**（比不检查更糟）。
        self.vararg = a.vararg.arg if a.vararg is not None else None

    def as_entry(self) -> list:
        return [self.required, self.params, self.vararg]


def _collect_sigs(nodes: list) -> list[_Sig]:
    """与 `ai._收集函数` 同规则：非下划线开头 + 钻进 `__基石新建__`。"""
    out: list[_Sig] = []
    for node in nodes:
        if not isinstance(node, ast.FunctionDef):
            continue
        # 顺序要紧：`__基石新建__` 也以下划线开头，必须先认它
        if node.name == "__基石新建__":
            out.extend(_collect_sigs(node.body))
        elif not node.name.startswith("_"):
            out.append(_Sig(node))
    return out


# ---------------------------------------------------------------------------
# 产出：Rust
# ---------------------------------------------------------------------------
#
# 📌 **M225（0.3.7）**：`oracle/node/stdlib_sigs.js` 那份产物**已删** ——
# Node 宿主退役，它的 kwargs 映射表不需要了。现在只剩 Rust 这一份
# （Python 侧读的是同一份事实源生成的 `data/stdlib_sigs.json`）。

RUST_HEAD = """\
//! 标准库函数签名表（**自动生成，请勿手改** —— `python tools/gen_stdlib_sigs.py`）。
//!
//! 用途：宿主收到**命名参数**时（`加密.摘要("abc", 算法="md5")`），按
//! 「模块.函数」查这张表把名字映射回位置参数 —— 各引擎因此给出同一结果。
//! 以前 `Val::Builtin` 只是把 kwargs 丢掉（`算法="md5"` 会悄悄用默认的 sha256）。
//!
//! 键带模块前缀是必须的：全库有 19 组跨模块同名函数（`解析` 在 json / 参数 /
//! 日期 都有），只按函数名查会歧义。
//!
//! 值 = (必填参数个数, 参数名切片, `*参数` 的名字)；参数名顺序即位置参数顺序。
//! 第三项是 `Some("名")` 时说明这个函数**位置参数个数没有上限**
//! （`压缩.打包(zip路径, *文件或目录)`）—— 检查参数个数时**别拦它**。

/// 查「模块.函数」的签名。返回 `(必填参数个数, 参数名, 变参名)`，没收录则 `None`
/// （没收录 = 该函数不存在；宿主会在有命名参数时报错，不会静默丢）。
pub(crate) fn sigof(
    qualified: &str,
) -> Option<(usize, &'static [&'static str], Option<&'static str>)> {
    Some(match qualified {
"""


def render_rust(table: dict[str, dict[str, list]],
                types: dict | None = None) -> str:
    lines = [RUST_HEAD]
    for mod in sorted(table):
        for name in sorted(table[mod]):
            req, params, vararg = table[mod][name]
            plist = ", ".join('"' + p + '"' for p in params)
            va = f'Some("{vararg}")' if vararg else "None"
            lines.append(f'        "{mod}.{name}" => ({req}, &[{plist}], {va}),\n')
    lines.append("        _ => return None,\n")
    lines.append("    })\n}\n")
    # M224：`模块 → 函数名列表`（给 `--dump-stdlib` 补**内嵌库模块**用）。
    #
    # 为什么需要：`数据库`（M202b）是 `oracle/jishi/stdlib-jishi/数据库.jsh`
    # 编译进二进制的，不在 `all_modules()` 里 —— 于是 `--dump-stdlib` 少报
    # 一个模块（用户看到「50 模块 569 函数」，以为那就是全量）。
    lines.append("\n/// 某模块的全部函数名（给 `dump()` 补内嵌库模块）。\n")
    lines.append("pub(crate) fn 模块函数们(模块: &str) -> Option<&'static [&'static str]> {\n")
    lines.append("    Some(match 模块 {\n")
    for mod in sorted(table):
        names = ", ".join('"' + n + '"' for n in sorted(table[mod]))
        lines.append(f'        "{mod}" => &[{names}],\n')
    lines.append("        _ => return None,\n")
    lines.append("    })\n}\n")
    # M369：标准库类型签名（参数名/类型/是否可空 + 返回类型），给 `--类型检查` 用。
    # 来源与 `sigof` 完全相同（`oracle/jishi/stdlib/*.py` 的标注），不手抄。
    lines.append("\n/// 标准库函数类型签名：`(参数 [(名字, 类型, 可空)], 返回类型)`。\n")
    lines.append("/// 空串 = 未标注/未识别的类型（检查器跳过）；来源同 `sigof`。\n")
    lines.append("pub(crate) fn type_sigof(\n")
    lines.append("    qualified: &str,\n")
    lines.append(") -> Option<(&'static [(&'static str, &'static str, bool)], &'static str)> {\n")
    lines.append("    Some(match qualified {\n")
    for mod in sorted(types or {}):
        for name in sorted(types[mod]):
            entry = types[mod][name]
            ps = []
            for pname, ptype, nullable in entry.get("params", []):
                ps.append("(%s, %s, %s)" % (
                    '"' + str(pname).replace('\\', '\\\\').replace('"', '\\"') + '"',
                    '"' + (str(ptype) if ptype else "").replace('\\', '\\\\').replace('"', '\\"') + '"',
                    "true" if nullable else "false"))
            ret = str(entry.get("returns") or "")
            ret_s = '"' + ret.replace('\\', '\\\\').replace('"', '\\"') + '"'
            lines.append('        "%s.%s" => (&[%s], %s),\n' % (
                mod, name, ", ".join(ps), ret_s))
    lines.append("        _ => return None,\n")
    lines.append("    })\n}\n")
    return "".join(lines)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main(argv: list[str]) -> int:
    check = "--check" in argv
    table = collect()
    from oracle.jishi.stdtype import scan as scan_types

    generated = {RUST_OUT: render_rust(table, scan_types())}

    n_mod = len(table)
    n_fn = sum(len(v) for v in table.values())
    n_opt = sum(1 for m in table.values() for _, (req, p, _va) in m.items() if req < len(p))
    n_va = sum(1 for m in table.values() for _, (_r, _p, va) in m.items() if va)

    if check:
        stale = []
        for path, text in generated.items():
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(path.relative_to(ROOT).as_posix())
        if stale:
            print("签名表与 oracle/jishi/stdlib/*.py 不同步：")
            for s in stale:
                print(f"  - {s}")
            print("跑 `python tools/gen_stdlib_sigs.py` 重新生成。")
            return 1
        print(f"标准库签名表已同步（{n_mod} 模块 / {n_fn} 函数，其中 {n_opt} 个带可选参数、"
              f"{n_va} 个变参）")
        return 0

    for path, text in generated.items():
        path.write_text(text, encoding="utf-8")
        print(f"写出 {path.relative_to(ROOT).as_posix()}（{len(text.splitlines())} 行）")
    print(f"共 {n_mod} 模块 / {n_fn} 函数，其中 {n_opt} 个带可选参数可被命名调用，"
          f"{n_va} 个是变参（`*参数`）")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1:]))
