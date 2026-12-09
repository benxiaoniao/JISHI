# -*- coding: utf-8 -*-
"""卡与运行时对账：语言卡里提到的函数名，运行时**必须真有**（反过来也查）。

## 为什么要有这个工具（M277 / 磐石 IDE 的 O-14）

IDE 报的是「语言卡写 `路径.列出目录`，运行时叫 `列出`」——**实测发现他们看混了**
（`列出目录` 是 `文件` 模块的）。但这条**不能白跑**：卡是人手写的，
而运行时是代码生出来的，**两边漂移是必然的**，只是这次恰好没漂。

⇒ 把它做成**工具 + 判据**，而不是「修一条就完事」。

## 两个方向都查

| 方向 | 含义 | 严重度 |
|---|---|---|
| **卡有、运行时没有** | 用户照着卡写，**必然报「没有这个函数」** | 🔴 高（教错人） |
| **运行时有、卡没有** | 模型不知道有这个函数 ⇒ 绕道写 | 🟡 中（能力被埋） |

⚠️ 两个方向的**过滤**都不一样，见下面。

## 用法

```
python tools/audit_card_vs_runtime.py            # 报告
python tools/audit_card_vs_runtime.py --json     # 机器可读
python tools/audit_card_vs_runtime.py --check    # 有差异就返回 1（判据用）
```
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: `- \`名字(` 或 `- \`名字()\`` —— 卡里列函数用的格式
_卡函数 = re.compile(r"^-\s+`([^\s`(（]+)\s*[（(]", re.M)

#: 卡里**明确不是模块函数**的那些段（对象方法 / 惯用法 / 错误码 …）
_非模块段 = ("## 对象方法", "## 惯用法", "## 错误", "## 容易踩的坑", "## 包")


def _跑(*参数: str) -> str:
    """跑 rust 发行版（卡与 dump 都从它出）。找不到就让调用方跳过。"""
    for 名 in ("rust/target/release/jishi-rs.exe", "rust/target/release/jishi-rs"):
        exe = ROOT / 名
        if exe.is_file():
            break
    else:
        raise SystemExit("没有 jishi-rs（先 cargo build --release）")
    r = subprocess.run([str(exe), *参数], capture_output=True, text=True,
                       encoding="utf-8", timeout=180)
    return r.stdout + r.stderr


def 运行时表() -> dict:
    """`--dump-stdlib` 的 JSON：`{模块: [函数名, …]}`。"""
    原 = _跑("--dump-stdlib")
    起 = 原.find("{")
    if 起 < 0:
        raise SystemExit(f"`--dump-stdlib` 没给 JSON：{原[:300]}")
    return json.loads(原[起:])


def _内建名们() -> set:
    """`--lang-spec` 的 `builtins` 键里的名字（`打印` / `长度` / `范围` …）。

    ⚠️ **必须用它来区分**：分片卡里「内建函数」和「本模块的函数」用的是
    **同一种行格式**（都是「短横线 + 反引号 + 名字 + 括号」那种），中间没有小标题。
    第一版按"内建那节结束在哪"去切，切错了 ⇒ 56 个模块全部报「630 个函数卡里都没提」，
    等于把整张卡判成空的。
    """
    原 = _跑("--lang-spec")
    起 = 原.find("{")
    if 起 < 0:
        return set()
    try:
        规 = json.loads(原[起:])
    except json.JSONDecodeError:
        return set()
    项们 = 规.get("builtins") or []
    # ⚠️ 是 `[{"name": …, "doc": …}]` 的**列表**，不是 `{名字: 说明}` 的字典
    return {d["name"] for d in 项们 if isinstance(d, dict) and "name" in d}


def 卡里提过的函数(模块: str) -> list:
    """从 `--ai-card <模块>` 里抠出**这个模块**说的是哪些函数名。

    做法：把卡里所有「短横线 + 反引号 + 名字 + 括号」抓出来，
    **减掉内建名**，**减掉对象方法那节**。
    """
    文 = _跑("--ai-card", 模块)
    # 对象方法那一节讲的是「列表.追加」这种，**不是模块函数** ⇒ 先砍掉
    段 = 文.split("## 对象方法")[0]
    名们 = _卡函数.findall(段)

    # 内建那节固定在最前面，**个数 = `--lang-spec` 的 builtins 个数**。
    # ⚠️ 按位置切，不能按名字减：
    #    `系统.打开` / `数据库.打开` / `窗口.打开` 和**内建 `打开`** 同名，
    #    按名字减会把模块函数一起减掉（第一版就报「系统缺 打开」这种假警报）。
    起 = 段.find("## 内建函数")
    if 起 >= 0:
        前 = 段[:起]
        后 = 段[起:]
        建数 = len(_内建名们())
        # 从「## 内建函数」那行之后数 `- \` 开头的行，前 建数 个是内建
        行们 = 后.splitlines()
        已数 = 0
        cut = len(行们)
        for i, 行 in enumerate(行们):
            if 行.startswith("- `"):
                已数 += 1
                if 已数 >= 建数:
                    cut = i + 1
                    break
        段 = 前 + "\n".join(行们[cut:])

    def _正名(n: str) -> str:
        # 卡里可能写成 `包.加载`（带模块前缀）⇒ 只留最后一段
        return n.rsplit(".", 1)[-1]

    return [_正名(n) for n in _卡函数.findall(段)]


def 对账() -> dict:
    """返回 `{模块: {"卡有运行时没有": [...], "运行时有卡没有": [...]}}`（只含非空）。"""
    时 = 运行时表()
    出 = {}
    for 模块, 函数们 in sorted(时.items()):
        卡 = set(卡里提过的函数(模块))
        实 = set(函数们)
        缺 = sorted(卡 - 实)          # 🔴 教错人
        漏 = sorted(实 - 卡)          # 🟡 能力被埋
        if 缺 or 漏:
            出[模块] = {"卡有运行时没有": 缺, "运行时有卡没有": 漏}
    return 出


def main() -> int:
    只报告 = "--check" not in sys.argv
    差 = 对账()

    if "--json" in sys.argv:
        print(json.dumps(差, ensure_ascii=False, indent=2))
        return 0 if not 差 else 1

    总缺 = sum(len(v["卡有运行时没有"]) for v in 差.values())
    总漏 = sum(len(v["运行时有卡没有"]) for v in 差.values())
    if not 差:
        print("✅ 卡与运行时一致（每个模块的函数名集合相同）")
        return 0

    print(f"⚠️ 有 {len(差)} 个模块对不上："
          f"卡有运行时没有 {总缺} 个（🔴 教错人）/ 运行时有卡没有 {总漏} 个（🟡 能力被埋）\n")
    for 模块, v in 差.items():
        if v["卡有运行时没有"]:
            print(f"  🔴 {模块}：卡里提了但运行时没有 → {'、'.join(v['卡有运行时没有'])}")
        if v["运行时有卡没有"]:
            # 漏报太多时只列前几个（否则刷屏，反而没人看）
            露 = v["运行时有卡没有"]
            尾巴 = f" 等 {len(露)} 个" if len(露) > 8 else ""
            print(f"  🟡 {模块}：运行时有的卡没提 → {'、'.join(露[:8])}{尾巴}")
    if 只报告:
        print("\n（报告模式；判据用 `--check`）")
    return 0 if not 只报告 else 0


if __name__ == "__main__":
    sys.exit(main())
