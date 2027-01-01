# -*- coding: utf-8 -*-
"""M274 · 把 `基石数据库` 包的 9 个文件**拼**成内置标准库的单文件。

## 为什么要拼（而不是整体替换）

标准库的模块是**单文件**（`oracle/jishi/stdlib-jishi/<名>.jsh`），而那个包是 9 个文件。
0.3.9 的决策文档（`docs/决策-为什么不合并基石数据库.md`）把「形态不合」当理由，
M274 复核对下来：**拼接是机械活，能做**（路线图 §19.5.5）。

## 拼接规则（三条，都很死）

1. **导入收到文件头**，保序去重（9 个文件里 `导入 json` 出现了 5 次）。
2. **内部名加一个 `_` 前缀**：包里是 `引擎_打开`，内置版约定是 `_引擎_打开`
   （下划线开头 ⇒ 不导出）。**定义和调用同名替换**，所以一次全局替换就够。
3. **`兼容.jsh` 的对外函数保持原名** —— 那 21 个（`打开` / `查询` / `执行` …）
   是**用户看得见的 API**，名字和参数必须与 0.1.0 逐字一致。

## 用法

```bash
python tools/gen_db_from_package.py --源 D:/code/基石数据库/基石数据库
```

⚠️ **不要手改生成出来的 `数据库.jsh`** —— 下次重新生成会丢掉。
改实现请改那个仓库（那边有它自己的 139 项对拍）。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
目标 = ROOT / "oracle" / "jishi" / "stdlib-jishi" / "数据库.jsh"

#: 拼接顺序 = 依赖序（值库最先被别处用，兼容是门面放最后）
顺序 = ["值库", "存储器", "索引", "条件", "排序", "引擎", "SQL子集", "事务", "兼容"]

#: 这些前缀代表「内部实现」—— 加一个 `_` 就不导出
前缀们 = ["值库", "存储器", "索引", "条件", "排序", "引擎", "SQL子集", "事务", "兼容"]

头 = '''# 基石标准库 · 数据库（**用基石自己写的库**）
#
# 实现来自 <https://github.com/benxiaoniao/jishi-db>，**版本 __版本__**
# （M274 把 0.1.0 换成 0.7.0；M375 起随包同步到 __版本__，快照格式 2、仍读 v1）。
#
# 纯基石实现 ⇒ **本项目没有任何第三方依赖**；`rusqlite` 早在 M202b 就删了。
#
# ## 文件格式（与 SQLite 不同，别混）
#
# 「快照 + 追加日志」：`<路径>`（快照，首行 `#基石数据库 快照 格式=1`）+
# `<路径>.log`（还没并进快照的改动）。用 sqlite3 / DB Browser **打不开** ——
# 反过来也一样：拿 SQLite 文件调 `打开` 会报「这是 SQLite 库，先用迁移工具转换」。
# ⚠️ **删库要两个文件一起删**（只删 `.db` 也行 —— 打开时会把孤儿日志清掉）。
#
# ## 内部命名
#
# `_引擎_*` / `_存储器_*` / `_SQL子集_*` / `_值库_*` / `_索引_*` / `_条件_*` /
# `_排序_*` / `_事务_*` / `_兼容_*` 全是内部实现：**下划线开头 ⇒ 不导出**。
# 对外只有本文件末尾那 21 个函数（`打开` / `查询` / `执行` …），
# 名字与参数**和 0.1.0 逐字一致** —— 用户代码不用改一行。
#
# ## 🔴 怎么改这个文件
#
# **不要手改**。它由 `tools/gen_db_from_package.py` 从
# `基石数据库/基石数据库/` 那 9 个文件**拼**出来：
#
# ```bash
# python tools/gen_db_from_package.py --源 <基石数据库仓库>/基石数据库
# ```
#
# 手工改会在下次重新生成时丢掉。**改实现请改那个仓库**，那边有它自己的 139 项对拍。
#
# ## 每个导入都别删
#
# `json`（快照与日志）、`文件`（原子写 / 追加 / 按行读）、`标识`（锁文件属主）、
# `时间`（迁移记录跑的时间）、`文本`（拼接 / 小写）、`路径`（绝对路径 / 连接）、
# `编码`（字节编排）、`正则`（SQL 词法）、`表格`（`查询到表格`）、
# `进程`（陈旧锁回收）、`系统`（环境判断）。

'''



#: 旧版（0.1.0）在哪 —— 拼的时候从它继承对外函数的文档。
#: ⚠️ 找不到就**照常输出**（没有文档总比没有实现好），但要提示一句。
旧版路径 = ROOT / "tools" / "数据库_0.1.0_备份.jsh"


def _读旧文档() -> dict[str, str]:
    """从旧版源码里抽 `函数名 -> 单行 docstring`。"""
    if not 旧版路径.is_file():
        return {}
    文 = 旧版路径.read_text(encoding="utf-8")
    出: dict[str, str] = {}
    # 🔴 **必须锚在「行首缩进的 `"""`」**：docstring 里的内容可能**自带双引号**
    #    （`打开` 那句就有 `":memory:"`），用 `.*?"""` 去收会在那里提前截断 ——
    #    结果 `打开` 的文档整个没继承到，语言卡里它的 `doc` 是空串。
    for m in re.finditer(
            r'^函数\s+([^\s(]+)\([^\n]*\n    """(.*?)"""',
            文, re.S | re.M):
        名 = m.group(1)
        文句 = " ".join(x.strip() for x in m.group(2).strip().split("\n") if x.strip())
        if 文句:
            出[名] = 文句
    return 出


def _继承旧文档(正文: str) -> str:
    """给**没有 docstring 的对外函数**补上旧版那句。"""
    旧文档 = _读旧文档()
    if not 旧文档:
        print("  ⚠️ 找不到旧版备份，对外函数不会有文档（语言卡会降级）")
        return 正文
    补了 = 0

    def 换(m: re.Match) -> str:
        nonlocal 补了
        名 = m.group(1)
        整个 = m.group(0)
        if '"""' in 整个.split("\n", 1)[1]:
            return 整个            # 包里已经写了文档 ⇒ 优先，不动
        句 = 旧文档.get(名)
        if not 句:
            return 整个
        补了 += 1
        首行 = 整个.split("\n", 1)[0]
        return 首行 + f'\n    """{句}"""\n'

    # 只处理**顶层**函数（`^函数`），且只在「签名行后面紧跟语句」时补
    正文 = re.sub(r'^函数\s+([^\s(]+)\([^\n]*\n(?!\s+""")', 换, 正文, flags=re.M)
    if 补了:
        print(f"  从旧版继承了 {补了} 个对外函数的文档")
    return 正文


def 拼(源目录: Path) -> str:
    """把 9 个文件拼成一份单文件源码。"""
    导入集: list[str] = []
    片段们: list[str] = []

    for 名 in 顺序:
        文件 = 源目录 / f"{名}.jsh"
        if not 文件.is_file():
            raise SystemExit(f"找不到 {文件} —— `--源` 指到 `基石数据库/基石数据库/` 了吗？")
        文 = 文件.read_text(encoding="utf-8")

        # ① 收起 `导入` / `从` 行（统一放文件头去重）
        留 = []
        for 行 in 文.split("\n"):
            if re.match(r"^(导入|从)\s", 行):
                键 = 行.strip()
                if 键 not in 导入集:
                    导入集.append(键)
                continue
            留.append(行)
        文 = "\n".join(留)

        # ② 内部名加 `_` —— 定义与调用同名，一次替换两处都到
        for 前 in 前缀们:
            文 = 文.replace(f"{前}_", f"_{前}_")

        # ③ 去掉该文件自己的开头注释块（内容汇总到总头部了）
        行们 = 文.split("\n")
        while 行们 and (行们[0].startswith("#") or not 行们[0].strip()):
            行们.pop(0)
        文 = "\n".join(行们).strip("\n")
        片段们.append(f"# ===== 来自 {名}.jsh =====\n{文}")

    正文 = "\n".join(片段们)
    # ④ **对外函数没写 docstring 就继承旧版（0.1.0）的**
    #
    # 为什么：那个包的 `兼容.jsh` 是**薄壳**（21 个函数都只有 `返回 _引擎_xxx(...)`），
    # 一条文档都没写。而**语言卡（`--ai-card`）靠 docstring** 给模型看「这函数干什么」，
    # 没有就等于降级。
    #
    # ⇒ 从备份的 0.1.0 里**按函数名继承**：同名同参（0.7.0 承诺过），
    #    所以旧文档说的仍然是同一件事。谁哪天在包里写了新文档，那**优先**（不覆盖）。
    正文 = _继承旧文档(正文)
    # 版本号从包的 包.json 读（源目录或它上一级）
    版本 = "?"
    for 候选 in (源目录 / "包.json", 源目录.parent / "包.json"):
        if 候选.is_file():
            try:
                版本 = json.loads(候选.read_text(encoding="utf-8")).get("版本", "?")
            except Exception:                        # noqa: BLE001
                版本 = "?"
            break
    return 头.replace("__版本__", 版本) + "\n".join(导入集) + "\n\n\n" + 正文 + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="把基石数据库包拼成内置单文件")
    ap.add_argument("--源", default="D:/code/基石数据库/基石数据库",
                    help="那个包的源码目录（含 9 个 .jsh）")
    ap.add_argument("--出", default=str(目标), help="写到哪里")
    ap.add_argument("--检查", action="store_true",
                    help="只比对，不写盘（CI / 判据用）")
    a = ap.parse_args()

    文 = 拼(Path(a.源))
    出 = Path(a.出)
    if a.检查:
        现在 = 出.read_text(encoding="utf-8") if 出.is_file() else ""
        if 现在 != 文:
            print(f"❌ {出.name} 与包不一致 —— 跑 `python tools/gen_db_from_package.py` 重新生成")
            return 1
        print(f"✅ {出.name} 与包一致（{len(文.splitlines())} 行）")
        return 0
    出.write_text(文, encoding="utf-8", newline="\n")
    print(f"✅ 已写出 {出}（{len(文.splitlines())} 行 · {len(导入集) if False else ''}"
          f"已收到文件头）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
