# -*- coding: utf-8 -*-
"""本地包的**编译期展开**（M145）—— 让 `导入 图片格式转换 从 本地包` 在四个引擎上都能跑。

## 为什么不是「运行时加载」

M145 一开始是照 Python 参考实现那样**运行时**加载的（读 `包.json`、跑包里的
`.jsh`、把顶层名字收成模块对象）。在 Rust 宿主上它**当场崩了**：

    thread 'main' panicked at: index out of bounds: the len is 1 but the index is 19

原因：字节码里 `Val::Func` 只记「代码在**本模块**代码表的第几段」，而包的代码
在另一个模块里 —— 一调用就按主程序的代码表去取，越界。这正是
`jishilib.py` 模块文档里早就写着的那句话：

    运行时加载库字节码…以及「跨 VM 调用」这个大坑（字节码的全局表是每个
    VM 一份，函数跨 VM 调用会拿到错误的常量表 —— 本层第一版就是这么撞上的）

而且 `Node` 与 C VM **连编译器都没有**：它们只会跑字节码，读不了 `.jsh`
源码。所以「运行时加载」这条路对它们根本不通。

⇒ 走**同一条已经验证过的路**：编译期把包展开成一个函数（与基石库层一模一样），
于是包里的函数就是**普通函数**，四个引擎跑的是同一份东西，跨 VM 不存在了。

## 展开成什么

```jishi
导入 图片格式转换 从 本地包
图片格式转换.空图(64, 64)
```

编译期变成：

```jishi
函数 __本地包_图片格式转换__():
    <图片格式转换.jsh 的源码，整体缩进一级>
    返回 {"空图": 空图, "尺寸": 尺寸, …}

图片格式转换 = $造模块("图片格式转换", __本地包_图片格式转换__())
图片格式转换.空图(64, 64)
```

`$造模块` 把导出字典包成**模块对象** —— 所以 `打印(图片格式转换)` 仍然是 `<模块 图片格式转换>`，
不是一坨字典（这点比基石库层早年的做法更好，见 `jishilib.py` 的「已知代价」）。

依赖（`包.json` 的「依赖」）也展开：先在程序顶部放依赖的外壳函数，再在包函数
体里注入一行 `基础库 = $造模块("基础库", __本地包_基础库__())` —— 于是包里
可以直接写 `基础库.某某(...)`，与 Python 参考实现的「依赖注入」同义。

## 三条取舍（写下来，免得以后反复讨论）

1. **「运行时才拼出来的」导入不行**（与基石库层同一限制）：展开发生在编译期。
   不过语言现在**没有动态执行那种内建**，所以这条代价目前为零 ——
   宿主的 `IMPORT` 分支留着兜底，真走到那儿会给一句可操作的错。
2. **一个包有多份 `.jsh` 且没声明「入口」时，展开后它们共享一个作用域**
   （源码按文件名排序拼在一个函数里）。Python 的运行时加载是「每个文件
   一个独立环境」，这里更简单也更可预测 —— 但确实是差别，写在文档里。
   📌 规范写法是**声明「入口」**（包只对外一个模块），那样就没有这个问题。
3. **改了包要重编译**（与基石库层一样）：包是编进程序的，不是运行时读的。
"""

from __future__ import annotations

import copy
import json
import os
from typing import Optional

from . import ast_nodes as A
from .errors import SemanticFuncError

#: 外壳函数名前缀（与基石库层区分开，方便看报错时一眼认出是哪一层）。
_SHELL_PREFIX = "__本地包_"


def shell_name(name: str) -> str:
    """包名 → 外壳函数名（`图片格式转换` → `__本地包_图片格式转换__`）。"""
    return f"{_SHELL_PREFIX}{name}__"


# ---------------------------------------------------------------------------
# 找包（与 runtime._package_dirs 同一顺序：先项目后全局）
# ---------------------------------------------------------------------------

#: 追加包根的**环境变量名**（`os.pathsep` 分隔）。
#:
#: 给 `jishi 测试 <包目录>` 用的（M147）：包自带的测试里写着
#: `导入 自己 从 本地包`，而**跑包的测试**这件事本身不该要求「先把包装一遍」。
#: 于是跑测试时把这个包的**父目录**塞进来，它就能当作包根被找到。
#:
#: 🔴 **为什么用环境变量、而不是内存里的全局变量**：这个「额外包根」要被
#: **四处**同时看到 —— Python 编译期展开（本文件）、Python 运行时导入
#: （`runtime._package_dirs`）、Rust 宿主（`packages::package_dirs`）、
#: Rust 前端 / pyo3（`frontend/src/localpkg.rs`）。四处各塞一个全局变量既难对，
#: 也漏 pyo3 那条（Python 侧设不到 pyd 里）。环境变量一次设好，四边都读得到。
PKG_ROOTS_ENV = "JISHI_PKG_ROOTS"


def _环境包根() -> list:
    raw = (os.environ.get(PKG_ROOTS_ENV) or "").strip()
    if not raw:
        return []
    return [d for d in raw.split(os.pathsep) if d]


def _脚本目录(filename: str) -> Optional[str]:
    """从「脚本文件名」推出它所在的目录，用作本地包的**第一个**搜索根（M199 / B2）。

    推不出来就返回 None —— 那时行为与以前完全一样：
    · `<输入>` / `<stdin>` 这类虚拟名（REPL、`--eval`）；
    · **纯文件名**（`a.jsh`）：它的目录就是 cwd，搜索链里本来就有。
    ⚠️ 与 Rust `localpkg::脚本目录` **同样三条规则**（判据盯着两边同一结果）。
    """
    f = (filename or "").strip()
    if not f or f.startswith("<"):
        return None
    return os.path.dirname(f) or None


def 脚本包根们(脚本目录: Optional[str] = None) -> list:
    """**脚本所在目录及向上**各层的 `.jishi/packages`（M199 / B2 + M335 / W16）。

    顺序 = 脚本目录本身 → 它的父目录 → ……（只收**存在**的祖先 `.jishi/packages`，
    脚本目录那一层始终列出来 —— 报错提示要能点名「脚本旁边找过」）。

    🔴 为什么向上找（基石数据库 W16）：从 `C:////` 跑
       `jishi d:////...////tools////自检.jsh`，包在仓库根 `.jishi/packages/` ——
       原来只看脚本目录与 cwd，于是必须 `cd` 到仓库根才能跑。向上找与 `.git` /
       `node_modules` 的直觉一致；最具体的那层先赢。
    ⚠️ 与 Rust `jishi_frontend::localpkg::package_roots_at(Some(脚本目录))`
       **同一口径、同一顺序**（`test_m335` 对拍）。
    """
    if not 脚本目录:
        return []
    out: list = [os.path.join(脚本目录, ".jishi", "packages")]
    d = 脚本目录
    while True:
        parent = os.path.dirname(d)
        if not parent or parent == d:
            break
        cand = os.path.join(parent, ".jishi", "packages")
        if os.path.isdir(cand) and cand not in out:
            out.append(cand)
        d = parent
    return out


def package_dirs(脚本目录: Optional[str] = None) -> list:
    """包搜索目录：**脚本目录及向上 → 额外根（`JISHI_PKG_ROOTS`）→ cwd → 用户目录**。

    🔴 脚本目录排最前（M199 / B2）：原来只看 cwd，于是「把库放在脚本旁边」不成立 ——
       同一份文件换个目录跑就报「没有找到本地包」。最具体的那一层先找，跟
       `.git` / `node_modules` 逐级往上的直觉一致；cwd 与用户目录留作兜底。
    M335 / W16 起从脚本目录**逐级向上**找 `.jishi/packages`（项目根有
       `.jishi/packages` 时，从任意 cwd 跑仓库里的脚本也能找到）。
    """
    dirs = []
    for d in (脚本包根们(脚本目录) + _环境包根()
              + [os.path.join(os.getcwd(), ".jishi", "packages"),
                 os.path.join(os.path.expanduser("~"), ".jishi", "packages")]):
        if d and d not in dirs:
            dirs.append(d)
    return dirs


def find_pkg_dir(name: str, 脚本目录: Optional[str] = None) -> Optional[str]:
    for base in package_dirs(脚本目录):
        cand = os.path.join(base, name)
        if os.path.isdir(cand):
            return cand
    return None


def _fail(msg: str, node, filename: str, hint: Optional[str] = None):
    """包相关的编译期报错：**类型码与运行时那条一致**（E0302）。"""
    raise SemanticFuncError(
        msg, line=getattr(node, "line", None), col=getattr(node, "col", None),
        filename=filename, hint=hint)


def _read_meta(pkg_dir: str, name: str, node, filename: str) -> dict:
    """读 `包.json`。**容忍不存在**（当空表），但「存在却读不懂」要报出来。

    ⚠️ 这里**不复用 `packages.read_package_meta`**：那个会校验字段白名单，
    比参考实现的运行时加载**更严** —— 于是会出现「Python 能跑、宿主报错」。
    包管理的校验仍在安装时做，这里只管「怎么把它编进来」。
    """
    path = os.path.join(pkg_dir, "包.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        _fail(f"本地包「{name}」的 包.json 读不了：{e}", node, filename)
    if not isinstance(meta, dict):
        _fail(f"本地包「{name}」的 包.json 读不了：顶层要是 JSON 对象", node, filename)
    声明 = str(meta.get("名字") or "").strip()
    if 声明 and 声明 != name:
        _fail(f"包目录「{name}」里的 包.json 声明名字为「{声明}」，不一致", node, filename)

    # M201：**本地包也要认「基石版本」**。
    # 以前只在 `jishi 安装`（包管理）那条路上校验 —— 而「clone 下来直接放进
    # `.jishi/packages/`」这种用法完全绕过它，声明等于没写：用户拿旧语言跑，
    # 报的是「没有找到名字 X」，看代码看半天也想不到是版本问题。
    from .packages import PackageVersionError, check_base_version

    try:
        check_base_version(meta, name)
    except PackageVersionError as e:
        _fail(str(e), node, filename)
    return meta


def module_files(pkg_dir: str, name: str, meta: dict, node, filename: str) -> list:
    """要编进来的 `.jsh`：有「入口」只编入口，否则按文件名排序全编。

    ⚠️ 这里的顺序只是**起点**：真正的拼接顺序由 `_按依赖排序` 决定（M235 / D8）——
    按文件名序拼会让「文件名序 = 依赖序」变成隐含要求（`乙.jsh` 在码点序上
    排在 `甲.jsh` 前面，于是 `乙` 顶层用 `甲` 的常量就断）。
    """
    files = sorted(f for f in os.listdir(pkg_dir) if f.endswith(".jsh"))
    entry = str(meta.get("入口") or "").strip()
    if entry:
        if not entry.endswith(".jsh"):
            entry += ".jsh"
        if entry not in files:
            _fail(f"本地包「{name}」的 包.json 声明入口「{meta.get('入口')}」，"
                  f"但包里没有这个模块文件", node, filename)
        return [entry]
    if not files:
        _fail(f"本地包「{name}」里没有 .jsh 模块文件", node, filename)
    return files


def _顶层名字(程序) -> tuple:
    """(这个文件**定义**的名字, 这个文件**顶层语句**引用到的名字)。

    🔴 关键口径（M235 / D8）：**不深入函数体 / 类体**。
    函数体是**延迟求值**的 —— `乙.jsh` 里 `函数 丁()：返回 丙()` 不要求
    `丙` 的定义文件排在前面（调用点永远在包加载之后）。只有「顶层就要求值」的
    引用（`令 加倍 = 基数 * 2`）才真的构成跨文件顺序约束。

    保守地把函数体也算进来会**平白造出环**（两个文件互相调用函数），
    于是拓扑排序失败、退回文件名序 —— 那等于什么都没改。所以必须精确。

    ⚠️ `如果` / `循环` / `尝试` 里的语句**仍是**顶层（都是立即求值的），
    所以递归时**保持**上下文；唯一的边界是 `函数` / `类` 的**体**。
    """
    import dataclasses

    定义: set = set()
    引用: set = set()

    def 扫(节点) -> None:
        if isinstance(节点, A.FuncDef):
            定义.add(节点.name)
            # ⚠️ **默认值是定义时求值的**，所以要扫；函数体不扫
            for d in (节点.defaults or []):
                if isinstance(d, A.Node):
                    扫(d)
            return
        if isinstance(节点, A.RecordDef):
            定义.add(节点.name)
            for _fn, d in 节点.fields:
                if isinstance(d, A.Node):
                    扫(d)
            return
        if isinstance(节点, A.ClassDef):
            定义.add(节点.name)
            # 🔴 **D14（0.3.10 修）：基类名是「顶层立刻求值」的引用。**
            # `类 乙类 继承 基类：` 在拼接时就要求 `基类` 已经存在 ——
            # 以前这里直接 `return`，于是**纯继承依赖**仍按文件名序，
            # 文件名序与依赖序相反时（`0_子.jsh` 依赖 `10_基.jsh`）报
            # 「名字「基类」在赋值之前被用到了」。
            if 节点.base:
                引用.add(节点.base)
            return
        if isinstance(节点, A.Import):
            定义.add(节点.alias or 节点.name)
            return
        if isinstance(节点, A.Assign):
            # 写入目标不算「引用」——`令 甲 = 1` 不依赖别人的 `甲`
            if isinstance(节点.target, A.Name):
                定义.add(节点.target.id)
            else:
                扫(节点.target)          # `甲[0] = …` 里的 `甲` 是读
            扫(节点.value)
            return
        if isinstance(节点, A.Name):
            引用.add(节点.id)
            return
        for f in dataclasses.fields(节点):
            v = getattr(节点, f.name, None)
            if isinstance(v, A.Node):
                扫(v)
            elif isinstance(v, list):
                for x in v:
                    if isinstance(x, A.Node):
                        扫(x)

    扫(程序)
    return 定义, 引用


def _按依赖排序(片段: list) -> list:
    """按「顶层跨文件引用」重排模块，让定义文件排在用到它的文件前面（M235 / D8）。

    原来的顺序是纯**文件名码点序**，于是「文件名序 = 依赖序」成了隐含要求 ——
    `乙.jsh`（U+4E59）排在 `甲.jsh`（U+7532）**前面**，`乙` 顶层用 `甲` 的常量
    就报「找不到这个名字」；而那个报错的提示（「被赋过值所以是局部变量」）
    会把用户带到完全错误的方向。

    - **稳定**：同一层里仍按文件名序（输入序），所以没依赖关系的包顺序不变；
    - **环**（顶层互相引用）⇒ **原样返回**，不报错：那本来就是错的，交给
      编译/运行期报具体位置，比在这里猜一句「有循环依赖」有用。
    """
    if len(片段) <= 1:
        return 片段
    from .parser import parse_source

    定义们, 引用们 = [], []
    for 路径, 内容 in 片段:
        d, r = _顶层名字(parse_source(内容, 路径))
        定义们.append(d)
        引用们.append(r)

    n = len(片段)
    边 = [set() for _ in range(n)]          # 边[i] = 「必须排在我前面」的文件下标
    for i in range(n):
        for j in range(n):
            if i != j and (引用们[i] & 定义们[j]):
                边[i].add(j)

    剩余 = list(range(n))
    顺序: list = []
    while 剩余:
        就绪 = [i for i in 剩余 if not 边[i]]
        if not 就绪:
            return 片段                     # 环：原样返回（见 docstring）
        i = 就绪[0]                          # 输入序里最靠前的那个（稳定）
        顺序.append(i)
        剩余.remove(i)
        for k in 剩余:
            边[k].discard(i)
    return [片段[i] for i in 顺序]


# ---------------------------------------------------------------------------
# 包 → 外壳函数
# ---------------------------------------------------------------------------

def _shift(node, delta: int) -> None:
    from .jishilib import _shift_lines

    _shift_lines(node, delta)


def _吸掉包内本地包导入(源码: str, defs: list, 依赖项: list, stack: list,
                        脚本目录, node, filename: str):
    """把包源码里的 `导入 X 从 本地包` 变成「隐式依赖 + 空行」（M210 / F1）。

    以前只有 `包.json` 的 `依赖` 一条路：包体里写 `导入 甲包 从 本地包` 会原样
    留在源码里，运行时那条 IMPORT 找不到本地包展开的入口 ⇒ 报「运行时动态导入
    不支持『从 本地包』」—— **整条包依赖链断在包内部**。

    现在：扫一遍包源码里的本地包导入，它们就是**隐式依赖**（`包.json` 里不必
    再写一遍）；先各自建壳（依赖在前），再把那几行**清空**（保留行号 —— 包里
    的报错拿这个行号换算回文件，删行会让所有报错整体偏移）。

    ⚠️ 与 Rust 侧 `吸掉包内本地包导入` **同一条规则、同一个顺序**（判据
    `test_m210_pkg` 拿同两个包在宿主与 Python 上各跑一遍对拍）。
    """
    from .errors import JishiError  # noqa: F401  （只为类型注释可读）
    from .jishilib import _export_names  # noqa: F401
    from .parser import parse_source

    预 = parse_source(源码, filename)
    导入们 = []
    _扫本地包导入(预, 导入们)
    if not 导入们:
        return 源码, defs, 依赖项

    # M372 / N16：包内 `导入 X 从 本地包 为 别名` 以前只建了壳、往外壳函数体
    # 注入的却永远是 `X = $造模块(...)` —— 别名不绑定，使用即 E0301。
    # 现在每条导入记「(包名, 绑定名, 行, 列)」：壳按包名建一次，绑定按
    # `别名 or 包名` 注入（同名导入重复只注一次；同包不同别名各自绑定）。
    已建壳 = {p for p, _ in 依赖项}
    for 名, 绑定, 行, 列 in 导入们:
        if 名 not in 已建壳:
            defs += shell_def(名, node, filename, stack, 脚本目录)
            已建壳.add(名)
        if not any(p == 名 and b == 绑定 for p, b in 依赖项):
            依赖项.append((名, 绑定))

    行们 = 源码.split("\n")
    for _, _, 行, _ in 导入们:
        i = max(0, 行 - 1)
        if i < len(行们):
            行们[i] = ""
    return "\n".join(行们), defs, 依赖项


def _扫本地包导入(program, 出: list) -> None:
    """收集 `(包名, 绑定名, 行, 列)`：深度优先，块体也进（与 `_collect` 同一套下探）。

    绑定名 = `别名 or 包名`（M372 / N16：包内别名导入要真正绑定别名）。
    """
    import dataclasses

    def walk(v):
        if isinstance(v, A.Node):
            if _is_local_import(v):
                出.append((v.name, v.alias or v.name,
                           getattr(v, "line", 1) or 1, getattr(v, "col", 1) or 1))
                return
            for f in dataclasses.fields(v):
                walk(getattr(v, f.name))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    for n in program.body:
        walk(n)


def shell_def(name: str, node, filename: str, stack: Optional[list] = None,
              脚本目录: Optional[str] = None) -> list:
    """生成 `[依赖的外壳函数…, 本包的外壳函数]`（依赖在前，可直接插进程序顶部）。

    `node` 是**那条 `导入` 语句** —— 报错位置用它（行列要落在用户写的那一行）。
    """
    stack = list(stack or [])
    if name in stack:
        chain = " → ".join(stack + [name])
        _fail(f"检测到循环依赖：{chain}", node, filename)
    stack.append(name)

    pkg_dir = find_pkg_dir(name, 脚本目录)
    if pkg_dir is None:
        # 把**找过的目录列出来**（M199 / B2）：原来只说「放到 .jishi/packages/」，
        # 而实际会找四处；用户放在脚本旁边却被判「没找到」时看不到这条最关键线索。
        找过 = "\n".join("  · " + d for d in sorted(package_dirs(脚本目录)))
        _fail(f"没有找到本地包「{name}」", node, filename,
              hint=f"找过这些目录（放 <目录>/{name}/，含 包.json 与 .jsh 模块）：\n{找过}")

    meta = _read_meta(pkg_dir, name, node, filename)

    # ---- 依赖：先各自的壳，再在本包体里注入 ----
    from .packages import version_satisfies

    defs: list = []
    依赖项: list = []
    for dep_name, constraint in (meta.get("依赖") or {}).items():
        defs += shell_def(dep_name, node, filename, stack, 脚本目录)
        dep_dir = find_pkg_dir(dep_name, 脚本目录)
        dep_meta = _read_meta(dep_dir, dep_name, node, filename) if dep_dir else {}
        dep_version = str(dep_meta.get("版本") or "") or "0.0.0"
        if not version_satisfies(dep_version, str(constraint)):
            _fail(f"包「{name}」依赖「{dep_name}」的版本要满足 {constraint!r}，"
                  f"但装的是 {dep_version}", node, filename,
                  hint=(f"装个符合要求的版本重新试试；如果多个包对「{dep_name}」"
                        f"的要求互相打架（钻石依赖），跑 `jishi 检查` 能看到完整链条"))
        if not any(p == dep_name and b == dep_name for p, b in 依赖项):
            依赖项.append((dep_name, dep_name))

    # ---- 源码拼起来（多文件共享一个作用域，见模块文档第 2 条取舍）----
    片段 = []
    for fn in module_files(pkg_dir, name, meta, node, filename):
        path = os.path.join(pkg_dir, fn)
        try:
            with open(path, encoding="utf-8") as f:
                片段.append((path, f.read()))
        except OSError as e:
            _fail(f"本地包「{name}」的模块「{fn}」读不了：{e}", node, filename)

    # M235 / D8：**按顶层依赖重排**，别让「文件名序 = 依赖序」成为隐含要求
    片段 = _按依赖排序([(p, c) for p, c in 片段])

    from .parser import parse_source
    from .jishilib import _export_names

    # M199 / E5：**段表** —— 每个模块在拼接源码里的起始行 → 真实路径。
    # 报错要显示「乙.jsh:4」就靠它（原来是「入口.jsh:7」，第 7 行还是拼出来的）。
    源码 = ""
    段表: list = []
    for 路径, 内容 in 片段:
        # 路径归一成绝对：Rust 侧也这么做，否则两边显示成两串不同的字
        段表.append((源码.count("\n") + 1, os.path.abspath(路径)))
        源码 += 内容.replace("\r\n", "\n").replace("\r", "\n") + "\n"
    源码, defs, 依赖项 = _吸掉包内本地包导入(
        源码, defs, 依赖项, stack, 脚本目录, node, filename)
    导出 = _export_names(parse_source(源码, 片段[0][0]))
    正文 = [("    " + line) if line.strip() else ""
            for line in 源码.split("\n")]
    pairs = ", ".join(f'"{out}": {src}' for out, src in 导出)
    壳源码 = (f"函数 {shell_name(name)}()：\n"
              + "\n".join(正文)
              + f"\n    返回 {{{pairs}}}\n")

    程序 = parse_source(壳源码, 片段[0][0])
    for 节点 in 程序.body:
        if isinstance(节点, A.FuncDef) and 节点.name == shell_name(name):
            # 行号整体减掉「函数头 1 行」
            _shift(节点, -1)
            # M199 / E5：给包里**每个函数**打「来自哪个文件、从第几行起」。
            # 必须在 `_shift` 之后 —— 标记是按「拼接源码行」查的。
            _标记来源(节点, 段表)
            # 依赖注入**用 AST 节点插**，不写进源码：`$造模块` 在宿主的词法器里
            # 写不出来（`$` 不是合法字符），写进源码只有 Python 能解析。
            节点.body = ([_dep_assign(包, 节点.line, 绑定)
                          for 包, 绑定 in 依赖项] + 节点.body)
            # 🔴 **M296**：包体原本是**模块顶层**，包进外壳函数之后看着像
            # 「函数里漏写 `令`」—— 但那是这个包自己的绑定，不是用户写错。
            # 与 `jishilib.标模块体为声明` 同口径（宿主的 `localpkg.rs` 同步）。
            from .jishilib import 标模块体为声明

            标模块体为声明(节点.body)
            defs.append(节点)
            return defs
    raise AssertionError(f"外壳函数没生成出来：{name}")     # pragma: no cover


# ---------------------------------------------------------------------------
# AST 改写：`导入 图片格式转换 从 本地包` → `图片格式转换 = $造模块("图片格式转换", __本地包_图片格式转换__())`
# ---------------------------------------------------------------------------

def _标记来源(node, 段表: list) -> None:
    """给包里每个**函数节点**打「来源文件 + 起始行」（M199 / E5）。

    只标 `FuncDef`：只有函数会变成独立的 `Code`，报错的文件名与行号挂在它上面。
    规则与 Rust `localpkg::标记来源` 同一套（两边产物要对得上）。
    """
    import dataclasses

    if isinstance(node, A.FuncDef):
        for 起, 文件 in 段表:
            if 起 > (node.line or 0):
                break
            node.__src_file = 文件
            node.__src_start = 起
    for f in dataclasses.fields(node):
        v = getattr(node, f.name, None)
        if isinstance(v, A.Node):
            _标记来源(v, 段表)
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, A.Node):
                    _标记来源(x, 段表)


def _dep_assign(dep_name: str, line: int, binding: Optional[str] = None):
    """`绑定名 = $造模块("依赖名", __本地包_依赖名__())` —— 一个赋值节点。

    `binding` 缺省 = 包名；包内 `导入 X 从 本地包 为 别名` 时传别名（M372）。
    ⚠️ 一定要造**节点**而不是拼源码：`$造模块` 是内部名字（`$` 不是合法字符），
    Python 词法器恰好放行，宿主的词法器不放行 —— 拼源码就只有一边能跑。
    """
    def call(fn_id, args):
        return A.Call(line=line, col=1,
                      func=A.Name(line=line, col=1, id=fn_id),
                      args=args, keywords=[])

    return A.Assign(
        line=line, col=1,
        target=A.Name(line=line, col=1, id=binding or dep_name),
        op="=",
        value=call("$造模块", [
            A.Str(line=line, col=1, value=dep_name),
            call(shell_name(dep_name), []),
        ]),
    )


def _is_local_import(node) -> bool:
    return isinstance(node, A.Import) and bool(getattr(node, "from_local", False))


# ---------------------------------------------------------------- 扫描与改写
#
# 🔴 **这里与 `jishilib.py` 有意不同：展开下探到「所有块体」。**
#    基石库层那套 `_collect` / `_rewrite` 只认「列表里的节点」，`如果 的 branches`
#    （列表套元组）里的块体**不进去** —— 于是 `如果 真：导入 统计` 不会被展开，
#    运行时回落到宿主层（那边有原生实现，所以看不出来）。
#    但本地包**没有宿主层兜底**：Python 会回落到运行时加载（能跑），
#    宿主只能报错（跑不了）—— 同一段代码两个结果，正是最该避免的那种分叉。
#    `localpkg` 是新写的一层、没有历史字节码要保，所以**下探到底**：
#    函数体、分支体、循环体、`尝试/捕获` 体里的导入都会被展开。


def _collect(program) -> list:
    """先探一遍有哪些本地包导入（没用到就省掉深拷贝）。"""
    found: list = []

    def walk(v):
        if isinstance(v, A.Node):
            if _is_local_import(v):
                if v.name not in found:
                    found.append(v.name)
                return
            for f in dataclasses.fields(v):
                walk(getattr(v, f.name))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    import dataclasses

    for node in program.body:
        walk(node)
    return found


def _rewrite(node, fn):
    """深度优先重写：**所有字段**都下探（含 `branches` 的块体、元组里的节点）。"""
    import dataclasses

    for f in dataclasses.fields(node):
        setattr(node, f.name, _map(getattr(node, f.name), fn))
    return fn(node)


def _map(v, fn):
    if isinstance(v, A.Node):
        return _rewrite(v, fn)
    if isinstance(v, list):
        return [_map(x, fn) for x in v]
    if isinstance(v, tuple):
        return tuple(_map(x, fn) for x in v)
    return v


def expand(program, filename: str = "<输入>"):
    """把所有 `导入 … 从 本地包` 就地改写成「调外壳函数」。

    返回**新的** `Program`（先深拷贝再改，不动调用方给的 AST）。
    没有本地包导入时原样返回 —— 开销就是一次浅扫。
    """
    if not _collect(program):
        return program

    # M199 / B2：本地包**先从脚本所在目录**找（`脚本/.jishi/packages/<包>/`）
    脚本所在 = _脚本目录(filename)
    新程序 = copy.deepcopy(program)
    壳们: dict = {}

    def visit(node):
        if not _is_local_import(node):
            return node
        name = node.name
        if name not in 壳们:
            壳们[name] = shell_def(name, node, filename, 脚本目录=脚本所在)
        binding = node.alias or name
        调用 = A.Call(
            line=node.line, col=node.col,
            func=A.Name(line=node.line, col=node.col, id=shell_name(name)),
            args=[], keywords=[],
        )
        return A.Assign(
            line=node.line, col=node.col,
            target=A.Name(line=node.line, col=node.col, id=binding),
            op="=",
            value=A.Call(
                line=node.line, col=node.col,
                func=A.Name(line=node.line, col=node.col, id="$造模块"),
                args=[A.Str(line=node.line, col=node.col, value=name), 调用],
                keywords=[],
            ),
        )

    新程序.body = [_rewrite(node, visit) for node in 新程序.body]

    # 壳函数插在最前面（依赖的在各自的前面，`shell_def` 已排好序）
    头部: list = []
    已放: set = set()
    for name in 壳们:
        for d in 壳们[name]:
            if d.name not in 已放:
                已放.add(d.name)
                头部.append(d)
    新程序.body = 头部 + 新程序.body
    return 新程序


# ---------------------------------------------------------------------------
# 运行期加载（M237）：同一套规则，产物是**源码**
# ---------------------------------------------------------------------------

def 运行期外壳源码(名字: str, 脚本目录: Optional[str] = None,
                   filename: str = "<输入>") -> tuple:
    """把包拼成「一个外壳函数」的**源码**，返回 `(源码, 外壳函数名)`。

    与编译期展开（`shell_def`）**同一套规则**：同一份 `module_files`、
    同一个 `_按依赖排序`、同样包在一个函数里（⇒ 包内顶层名字**隔离**，
    与 `导入 X 从 本地包` 一致）。区别只有产物形态：那边给 AST，这边给源码 ——
    因为运行期要靠**当前执行器**自己编译它（不能用别的执行器代劳，那会
    「拿到错误的常量表」，M145 的老坑）。

    ⚠️ **两条暂不支持的**（都明确报错，不静默）：
    ① 包在 `包.json` 里声明了 `依赖` —— 依赖注入靠 AST 里插 `$造模块`，
       源码形态写不出那个内部名；
    ② 包体里写了 `导入 X 从 本地包` —— 同上。
    这两种情况请用编译期的 `导入 名字 从 本地包`（那条路全支持）。
    """
    from .errors import RunValueError

    def 失败(消息: str, 提示: str):
        raise RunValueError(消息, filename=filename, hint=提示)

    pkg_dir = find_pkg_dir(名字, 脚本目录)
    if pkg_dir is None:
        找过 = "\n".join("  · " + d for d in sorted(package_dirs(脚本目录)))
        失败(f"没有找到本地包「{名字}」",
             f"找过这些目录（放 <目录>/{名字}/，含 包.json 与 .jsh 模块）：\n{找过}")

    import json as _json
    try:
        with open(os.path.join(pkg_dir, "包.json"), encoding="utf-8") as f:
            元 = _json.load(f)
    except (OSError, ValueError) as e:
        失败(f"本地包「{名字}」的 包.json 读不了：{e}", "修好那个文件再试")

    if 元.get("依赖"):
        失败(f"运行期加载暂不支持带「依赖」的包（「{名字}」声明了 "
             f"{'、'.join(元['依赖'])}）",
             "改用编译期的 `导入 " + 名字 + " 从 本地包` —— 那条路支持依赖链")

    files = module_files(pkg_dir, 名字, 元, None, filename)
    片段 = []
    for fn in files:
        路径 = os.path.join(pkg_dir, fn)
        try:
            with open(路径, encoding="utf-8") as f:
                片段.append((路径, f.read()))
        except OSError as e:
            失败(f"本地包「{名字}」的模块「{fn}」读不了：{e}", "检查文件权限")
    片段 = _按依赖排序(片段)

    源码 = "".join(内容.replace("\r\n", "\n").replace("\r", "\n") + "\n"
                   for _, 内容 in 片段)
    if "从 本地包" in 源码:
        失败(f"包「{名字}」里又写了 `导入 … 从 本地包`，运行期加载暂不支持",
             "改用编译期的 `导入 " + 名字 + " 从 本地包`；或者在包体里只引用包.json 的依赖")

    from .jishilib import _export_names
    from .parser import parse_source
    导出 = _export_names(parse_source(源码, 片段[0][0]))
    正文 = [("    " + line) if line.strip() else "" for line in 源码.split("\n")]
    pairs = ", ".join(f'"{out}": {src}' for out, src in 导出)
    壳名 = f"__运行期包_{名字}__"
    # 跑完**直接调一次**，把门面落到一个内部全局名上 —— 调用方取那个名字就行。
    # 为什么不去「取函数再调」：那要按执行器各自的调用 API 走一遍（树遍历用
    # `call_function`、VM 用 `call_function`），而让**源码自己调用**只有一条路。
    # 名字带两层下划线，用户不会撞上；它也不进导出（`_export_names` 跳过 `_` 开头）。
    结果名 = f"__运行期门面_{名字}__"
    壳源码 = (f"函数 {壳名}()：\n" + "\n".join(正文)
              + f"\n    返回 {{{pairs}}}\n"
              + f"{结果名} = {壳名}()\n")
    return 壳源码, 结果名
