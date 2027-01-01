# -*- coding: utf-8 -*-
"""基石标准库：打包。把「一个程序」打成**一个带清单的包**，并能验回来。

**为什么需要**：Windows 安装包早先靠第三方安装器手写脚本，用户要给自己写的
程序打包时**一个工具都没有**。这一层只管三件「事实与规则」：
清单（里头有什么）、生成（装进一个 zip）、校验（解开后还是不是原来那些字节）。

## 三条硬规矩

1. **可复现**：同一个目录、两次 `生成`，**字节完全相同**（与 `压缩.打包确定`
   同一套：时间固定 1980-01-01、条目排序、权限固定）。
2. **清单是唯一事实**：`生成` 把 `清单.json` 放在包**根上**，`校验` 只认它 ——
   安装器（自解压 stub）解完之后照这份清单逐份核对，对不上就报错，不是「大概齐」。
3. **三宿主逐字一致**：`清单.json` 的**文本本身**也定死了格式（键序、缩进、
   转义规则），否则同一个目录在 Python / Rust / Node 下算出的包不通用。

## 数据长什么样

```jsh
导入 打包
令 选项 = {"名字": "记账", "版本": "1.0.0", "平台": "windows-x64", "入口": "记账.exe"}
令 包 = 打包.生成("发布/", "_出", 选项)     # → _出/记账-1.0.0-windows-x64.zip
令 结果 = 打包.校验(包)
如果 非 结果["通过"]：
    打印(结果["问题们"])
```

`清单(来源, 选项)` 返回的字典就是 `清单.json` 的内容：

```
{
  "名字": "记账",
  "版本": "1.0.0",
  "平台": "windows-x64",
  "入口": "记账.exe",
  "文件数": 3,
  "字节数": 12345,
  "文件们": [
    {"路径": "记账.exe", "大小": 1234, "sha256": "…"},
    {"路径": "share/样式.css", "大小": 567, "sha256": "…"}
  ]
}
```

## 与 `压缩` 的分工

`压缩` 管**怎么装进 zip**（压缩、解压、路径安全），`打包` 管**装进去的东西
该长什么样、装完怎么验**。`生成` 内部用的就是 `压缩` 那套可复现写法。
⚠️ `打包.解压` 不存在（解压/列目录在 `压缩`）；`打包.清单` / `生成` 的 `选项`
认 `排除`（按路径段匹配的前缀列表，例如 `{"排除": ["密钥.json", ".git"]}`，
不会误伤同前缀的 `bin/`）。

`打包.json` / `清单.json` / 目标适配器协议是公开规范（M313，见 `docs/打包规范.md`）；
`校验` 只读包里的 `清单.json`，不依赖任何适配器或打包工具。
"""

import hashlib
import json
import os
import struct
import zipfile

from ..errors import RunError, RunValueError
from ..runtime import type_name

__all__ = ["清单", "生成", "校验", "安装包"]

#: 包里那份清单的文件名。**必须放在包根上** —— 安装器解完第一件事就是找它。
清单名 = "清单.json"

#: 可复现打包的统一条目时间（与 `压缩.打包确定` 同一条）。
_确定时间 = (1980, 1, 1, 0, 0, 0)

#: 自解压包的**尾部索引**魔数（M171）。8 字节，正好贴在文件最末尾。
#:
#: ```text
#: [ 存根二进制 ][ zip 包 ][ zip 起始偏移 u64 ][ zip 长度 u64 ][ JISHIPK1 ]
#: ```
#:
#: 为什么不靠「在文件里搜 zip 魔数」：用户程序里随便一段数据都可能是 `PK\x03\x04`，
#: 从末尾倒着搜会搜错。尾部固定 24 字节索引，读一次就定位得到。
安装包魔数 = b"JISHIPK1"


# ---------------------------------------------------------------------------
# 收集
# ---------------------------------------------------------------------------

def _条目名(full: str, base: str) -> str:
    """`full` 相对 `base` 的条目名（用 `/` 分隔）。

    **纯字符串前缀**，不做 `os.path.relpath`：跨引擎要逐字一致，而 relpath
    在三个宿主上对「相对/绝对混着给」的处理各家不同。给的时候统一着给即可
    （目录式收录天然一致）。算不出就报错 —— 猜一个出来比报错糟。
    """
    f = str(full).replace("\\", "/")
    b = str(base).replace("\\", "/").rstrip("/")
    if f == b:
        return ""
    pre = b + "/"
    if not f.startswith(pre):
        raise RunValueError(
            f"「{full}」不在基础目录「{base}」里面 —— 算不出包里的条目名")
    return f[len(pre):]


def _摊开(来源, 基础: str):
    """把「来源」摊成 `[(条目名, 磁盘路径)]`。口径与 `压缩.打包确定` 相同。"""
    if isinstance(来源, (list, tuple)):
        if not 基础:
            raise RunValueError(
                "传文件列表时必须给「基础」目录 —— 否则算不出包里的条目名",
                hint='例如 打包.清单([\"发布/记账.exe\"], {\"名字\": \"记账\", \"基础\": \"发布\"})')
        项们 = [(_条目名(one, 基础), str(one)) for one in 来源]
    else:
        root = str(来源)
        if not os.path.isdir(root):
            raise RunValueError(
                f"「{root}」既不是目录也不是列表，无法确定要打包什么")
        base = str(基础) if 基础 else root
        项们 = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                项们.append((_条目名(full, base), full))
    for arc, _ in 项们:
        if not arc or arc.endswith("/"):
            raise RunValueError(f"「{arc}」不是有效的包内路径")
    return 项们


def _文件摘要(路径: str) -> str:
    h = hashlib.sha256()
    try:
        with open(路径, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        raise RunError(f"读「{路径}」失败：{e}") from None
    return h.hexdigest()


def _取文本(选项, 键: str, 默认: str = "") -> str:
    v = 选项.get(键) if 选项 else None
    if v is None:
        return 默认
    if not isinstance(v, str):
        raise RunValueError(f"选项「{键}」要传文本，给的是 {type(v).__name__}")
    return v


def _取布尔(选项, 键: str, 默认: bool = False) -> bool:
    """选项里的真/假（M177：`运行时` 用它）。

    只认**真的布尔**。传 "真"/"是" 这种字符串会报错 —— 与 `窗口.打开` 的
    `原生` 三态同一个口径：宁可当场说清楚，也别猜。
    """
    v = 选项.get(键) if 选项 else None
    if v is None:
        return 默认
    if isinstance(v, bool):
        return v
    raise RunValueError(
        f"选项「{键}」要传 真 或 假，给的是 {type(v).__name__}",
        hint=f'例如 {{"名字": "记账", "{键}": 真}}')


def _取排除(选项):
    """`排除`：路径前缀列表。**每一项要么等于某文件的相对路径，要么是它的一段前缀。**

    ⚠️ **按「路径段」匹配，不是按字符串前缀**：`["b"]` 排除 `b/` 与 `b.txt`，
    **不会**误伤 `bin/`（那是另一段）。写成纯字符串前缀的话，`["b"]` 会把 `bin/` 也排掉
    —— 那是最容易出错的地方。
    """
    值 = 选项.get("排除")
    if 值 is None:
        return []
    if isinstance(值, str):
        值 = [值]
    if not isinstance(值, (list, tuple)):
        raise RunValueError(
            f"「排除」要给文本列表（例如 {{\"排除\": [\"设置.json\"]}}），"
            f"给的是{type_name(值)}")
    出 = []
    for x in 值:
        if not isinstance(x, str):
            raise RunValueError(
                f"「排除」的每一项要是文本，但有一项是{type_name(x)}")
        t = x.strip().replace("\\", "/").strip("/")
        if t:
            出.append(t)
    return 出


def _取关联(选项) -> list:
    """M222：`关联` → `[(扩展名, 说明)]`，扩展名统一小写、带点、去重保序。

    收两种写法：
    * 字典：`{".jishi": "基石脚本", ".jsh": "基石脚本"}`
    * 列表：`[".jishi", ".jsh"]`（说明默认「基石程序」）

    ⚠️ 扩展名必须**带点**（`.jishi`）：不带点的注册表键不叫 `.jishi`
    而是 `jishi`，那会抢掉所有叫 `xxxjishi` 的后缀 —— 用户想不到是这个原因。
    """
    原 = 选项.get("关联") if isinstance(选项, dict) else None
    if 原 is None:
        return []
    对们 = []
    if isinstance(原, dict):
        对们 = [(str(k), str(v)) for k, v in 原.items()]
    elif isinstance(原, (list, tuple)):
        for 一 in 原:
            if isinstance(一, dict):
                对们.append((str(一.get("扩展名", "")), str(一.get("说明", ""))))
            else:
                对们.append((str(一), ""))
    else:
        raise RunValueError(
            "「关联」要传字典或列表，例如 {\".jishi\": \"基石脚本\"}")
    出 = []
    见 = set()
    for 扩展名, 说明 in 对们:
        名 = 扩展名.strip().lower()
        if not 名:
            continue
        if not 名.startswith("."):
            名 = "." + 名
        if 名 in 见:
            continue
        见.add(名)
        出.append((名, 说明 or "基石程序"))
    return 出


def _取组件(选项) -> list:
    """把 `组件` 归一成 `[{名字, 说明, 默认, 前缀}]`。

    🔴 **三个字段都得有人味**：`名字` 是界面上那一行字，`前缀` 是「不装就不落盘
    的那些文件」，`默认` 决定第一眼是不是勾上的。**前缀不能是空串** ——
    那等于「勾掉它就把整个程序装没了」，只能报错而不是照做。
    """
    原 = 选项.get("组件")
    if 原 in (None, ""):
        return []
    if not isinstance(原, list):
        raise RunValueError("「组件」要传列表，例如 "
                            "[{\"名字\": \"文档\", \"前缀\": \"docs/\"}]")
    出 = []
    for i, x in enumerate(原):
        if not isinstance(x, dict):
            raise RunValueError(f"「组件」第 {i + 1} 项要是字典")
        名 = str(x.get("名字") or "").strip()
        前 = str(x.get("前缀") or "").strip().replace("\\", "/").strip("/")
        if not 名:
            raise RunValueError(f"「组件」第 {i + 1} 项没有「名字」")
        if not 前:
            raise RunValueError(
                f"组件「{名}」没有「前缀」—— 勾掉它会把整个程序装没，不能这么建")
        出.append({"名字": 名,
                  "说明": str(x.get("说明") or "").strip(),
                  "默认": bool(x.get("默认", True)),
                  "前缀": 前 + "/"})
    return 出


def _选项(选项):
    if 选项 is None:
        return {"名字": "", "显示名": "", "版本": "", "平台": "", "入口": "",
                "基础": "", "运行时": False, "引擎": "", "关联": [], "排除": [],
                "许可": "", "组件": [], "开始菜单组": ""}
    if not isinstance(选项, dict):
        raise RunValueError(
            "「选项」要传字典，例如 {\"名字\": \"记账\", \"版本\": \"1.0.0\"}")
    return {
        "名字": _取文本(选项, "名字"),
        # M286：**显示名**（开始菜单 / 「应用和功能」/ 任务栏读的那一个）。
        # 空 = 用「名字」。为什么要单独一个字段：`名字` 同时是**安装目录**
        # （`%LOCALAPPDATA%\Programs\<名字>`）与产物文件名，改成中文会让老用户
        # 升级时在新目录装**第二份**（M283 同款坑）—— 所以两个字段分开。
        "显示名": _取文本(选项, "显示名"),
        "版本": _取文本(选项, "版本"),
        "平台": _取文本(选项, "平台"),
        "入口": _取文本(选项, "入口"),
        "基础": _取文本(选项, "基础"),
        # M177：自带运行时。「引擎」是 jishi 可执行文件所在的目录。
        "运行时": _取布尔(选项, "运行时"),
        "引擎": _取文本(选项, "引擎"),
        # M222：文件关联。**字典**形态最稳（`{".jishi": "基石脚本"}`），
        # 也收列表（`[".jishi", ".jsh"]`，说明用默认）。
        "关联": _取关联(选项),
        # 🔴 **M281 / P-7**：`排除` —— 这些路径**不进包**。
        #
        # 为什么值得有：打包是「**给出去**」的动作，**能少一次复制就少一次泄密面**
        # （磐石 IDE 的 `.panshi/设置.json` 存着明文密钥，它不该跟着包跑）。
        # 以前传 `{"排除": [...]}` 是**静默无效**的 —— 用户以为排掉了，其实没有。
        "排除": _取排除(选项),
        # ---- M288：安装向导用得上的三个键 ----
        #
        # `许可`：包内那份协议文本的路径（例如 `许可.txt`）。有它向导才多一页
        #   「许可协议」并且**不接受就不许装**；没有就整页不显示。
        # `组件`：可选装的部分 —— `[{"名字": "文档", "说明": "…", "默认": 真,
        #   "前缀": "docs/"}]`。勾掉哪个，那个前缀下的文件就不落盘。
        #   ⚠️ 前缀是**路径前缀**（不是通配符），按段比：`docs` 不匹配 `docsx`。
        # `开始菜单组`：开始菜单里建的文件夹名（空 = 直接放在「所有程序」下）。
        "许可": _取文本(选项, "许可"),
        "组件": _取组件(选项),
        "开始菜单组": _取文本(选项, "开始菜单组"),
    }


# ---------------------------------------------------------------------------
# 清单
# ---------------------------------------------------------------------------

def _排序键(路径: str) -> bytes:
    """按 **UTF-8 字节序**排 —— Python 默认按码点、JS 按 UTF-16 单元，
    遇到 emoji 文件名三个宿主会各排各的（M168 的教训）。"""
    return str(路径).encode("utf-8")


def _建清单(项们, 选) -> dict:
    文件们 = []
    总 = 0
    for arc, full in 项们:
        try:
            大小 = os.path.getsize(full)
        except OSError as e:
            raise RunError(f"读「{full}」的大小失败：{e}") from None
        总 += 大小
        文件们.append({"路径": arc, "大小": 大小, "sha256": _文件摘要(full)})
    文件们.sort(key=lambda x: _排序键(x["路径"]))
    # 🔴 **键序也是契约**：这里按「名字 / 版本 / 平台 / 入口 / 显示名 / 文件数 /
    #    字节数 / 文件们 / 关联」逐个插 —— 与 Rust `清单成值` 一字不差，
    #    否则 `--查看` 打印出来的字典顺序两边不同。
    m = {"名字": 选["名字"], "版本": 选["版本"], "平台": 选["平台"],
         "入口": 选["入口"]}
    # M286：有显示名才写这个键 —— 老包（没有它）的清单**字节完全不变**，
    # 否则存量包的哈希与「可复现打包」判据一起红（M222 的 `关联` 同一条口径）。
    if 选["显示名"]:
        m["显示名"] = 选["显示名"]
    # M288：三个向导键，**同样「有才写」** —— 老包的清单字节一个都不变。
    if 选["许可"]:
        m["许可"] = 选["许可"].replace("\\", "/")
    if 选["组件"]:
        m["组件"] = [dict(x) for x in 选["组件"]]
    if 选["开始菜单组"]:
        m["开始菜单组"] = 选["开始菜单组"]
    m.update({"文件数": len(文件们), "字节数": 总, "文件们": 文件们})
    # M222：有关联才写这个键 —— 老包（没有关联）的清单**字节完全不变**，
    # 否则所有存量包的哈希与「可复现打包」判据一起红。
    if 选["关联"]:
        m["关联"] = [{"扩展名": e, "说明": d} for e, d in 选["关联"]]
    return m


def 清单(来源, 选项=None) -> dict:
    """算这份来源的**清单**（不落盘）：每份文件的大小 + sha256 + 版本/平台/入口。

    `来源` 给目录就递归收录；给文件列表就必须同时给 `选项["基础"]`。
    `选项["排除"]` 是**路径段前缀**列表：`["b"]` 排除 `b/` 与 `b.txt`，不误伤 `bin/`；
    被排除的文件既不进清单也不进包（全被排空会明确报错）。

    M177 起它也认 `运行时` / `引擎` —— 与 `生成` 走**同一处** `_准备`，
    所以「预览的清单」和「真打的包」不会在带不带运行时上各说各话。
    """
    选 = _选项(选项)
    项们, 选, _ = _准备(来源, 选)
    return _建清单(项们, 选)


# ---------------------------------------------------------------------------
# 清单.json 的**文本格式**（三宿主逐字一致，所以手写序列化，不用 json.dumps）
# ---------------------------------------------------------------------------

def _转义(s: str) -> str:
    out = []
    for ch in str(s):
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif o < 0x20:
            out.append("\\u%04x" % o)
        else:
            out.append(ch)
    return "".join(out)


def _清单文本(m: dict) -> str:
    """清单 → `清单.json` 的文本。**格式是契约**，改它等于换包格式。"""
    L = ["{"]
    L.append('  "名字": "%s",' % _转义(m["名字"]))
    L.append('  "版本": "%s",' % _转义(m["版本"]))
    L.append('  "平台": "%s",' % _转义(m["平台"]))
    L.append('  "入口": "%s",' % _转义(m["入口"]))
    # M286：同样「有才写」，且位置钉在 `入口` 之后 —— 三个宿主逐字一致靠这个顺序
    if m.get("显示名"):
        L.append('  "显示名": "%s",' % _转义(m["显示名"]))
    # M288：向导用的三个键，位置钉在 `显示名` 之后、`关联` 之前 ——
    # 与 Rust `清单文本` 一字不差靠这个顺序。
    if m.get("许可"):
        L.append('  "许可": "%s",' % _转义(m["许可"]))
    if m.get("组件"):
        项 = ", ".join(
            '{"名字": "%s", "说明": "%s", "默认": %s, "前缀": "%s"}'
            % (_转义(x["名字"]), _转义(x["说明"]),
               "true" if x["默认"] else "false", _转义(x["前缀"]))
            for x in m["组件"])
        L.append('  "组件": [%s],' % 项)
    if m.get("开始菜单组"):
        L.append('  "开始菜单组": "%s",' % _转义(m["开始菜单组"]))
    if m.get("关联"):
        项 = ", ".join('{"扩展名": "%s", "说明": "%s"}'
                      % (_转义(e), _转义(d)) for e, d in
                      ((x["扩展名"], x["说明"]) for x in m["关联"]))
        L.append('  "关联": [%s],' % 项)
    L.append('  "文件数": %d,' % m["文件数"])
    L.append('  "字节数": %d,' % m["字节数"])
    if not m["文件们"]:
        L.append('  "文件们": []')
    else:
        L.append('  "文件们": [')
        末 = len(m["文件们"]) - 1
        for i, f in enumerate(m["文件们"]):
            L.append('    {"路径": "%s", "大小": %d, "sha256": "%s"}%s'
                     % (_转义(f["路径"]), f["大小"], f["sha256"],
                        "," if i < 末 else ""))
        L.append("  ]")
    L.append("}")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------

def _包文件名(m: dict) -> str:
    名, 版本, 平台 = m["名字"], m["版本"], m["平台"]
    if not 名:
        raise RunValueError(
            "「名字」不能空 —— 它是产物的文件名，也是安装后在开始菜单里显示的名字")
    for 段, 键 in ((名, "名字"), (版本, "版本"), (平台, "平台")):
        for bad in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
            if bad in 段:
                raise RunValueError(
                    f"选项「{键}」里不能有「{bad}」—— 它要当文件名用")
    部分 = [名] + ([版本] if 版本 else []) + ([平台] if 平台 else [])
    return "-".join(部分) + ".zip"


# ---------------------------------------------------------------------------
# M177：自带运行时（包里带引擎，装到没装过基石的机器上也能跑）
# ---------------------------------------------------------------------------

#: 包里那份「怎么启动」的说明。**只有带运行时的包才有它。**
运行名 = "运行时.json"

#: 带运行时时的包内布局：用户文件进 `app/`，引擎进 `bin/`。
#:
#: 为什么分两层：`bin/` 是「装进来就能执行的东西」，`app/` 是「用户的程序」。
#: 卸载、查问题、以后想「多个程序共用一份引擎」时，一眼就能分清谁是谁。
用户前缀 = "app/"
引擎前缀 = "bin/"


def _引擎文件(路径: str):
    """从 `路径` 收「引擎四件套」→ `[(文件名, 磁盘路径)]`，**可执行排第一**。

    `路径` 给**目录**（发行版解压开就是那个）或**可执行文件本身**都行 ——
    开发树里它叫 `jishi-rs.exe`，发行版里叫 `jishi.exe`，逼用户改名太蠢。
    包内**保留原文件名**：装完之后名字叫什么由 `运行时.json` 说了算，不靠猜。

    🔴 **缺一件就报错，不许出包**（M176 的教训）：发行包少带 `jishi_wasm.wasm`
    时窗口是**白的、一行报错都没有** —— 那种「看起来开了、其实什么都没跑」
    是最难查的故障，不能在**打包**这一层再造一次。
    """
    if not 路径:
        raise RunValueError(
            "「运行时: 真」还要给「引擎」—— jishi 可执行文件（或它所在的目录）",
            hint="在 Rust 发行版里跑打包可以不给（默认用它自己）；"
                 "Python / Node 宿主自己不是引擎，必须指定")
    if os.path.isfile(路径):
        目录, 可执行 = os.path.dirname(路径) or ".", os.path.basename(路径)
    elif os.path.isdir(路径):
        目录 = 路径
        可执行 = ""
        for 名 in ("jishi.exe", "jishi"):
            if os.path.isfile(os.path.join(目录, 名)):
                可执行 = 名
                break
        if not 可执行:
            raise RunValueError(
                f"「{目录}」里没有 jishi 可执行文件（jishi.exe 或 jishi）",
                hint="要么指向可执行文件本身，要么指向装好基石的那个目录")
    else:
        raise RunValueError(f"「引擎」指的「{路径}」不存在")
    要的 = [可执行]
    for 名 in ("jishi-wasm.js", "jishi_wasm.wasm"):
        if not os.path.isfile(os.path.join(目录, 名)):
            raise RunValueError(
                f"「{目录}」里少了引擎素材「{名}」—— 少了它窗口是白屏，还不报错",
                hint="这两份与 jishi 可执行文件在同一个目录（发行版自带）")
        要的.append(名)
    # Windows 上这个必须跟 exe 放一起，否则 WebView2 根本起不来。别的平台没有它。
    if os.path.isfile(os.path.join(目录, "WebView2Loader.dll")):
        要的.append("WebView2Loader.dll")
    return [(名, os.path.join(目录, 名)) for 名 in 要的]


def _运行文本(引擎名: str, 入口: str, 随行) -> str:
    """`运行时.json` 的文本。**格式也是契约**（三宿主逐字一致），手写序列化。

    它回答一个问题：**这个包装完之后，双击时到底该执行什么？**
    `清单.json` 只说「包里有哪些文件」，它不含「怎么启动」—— 两件事分开，
    清单的格式就不用动（那是三个宿主都在守的契约）。
    """
    L = ["{"]
    L.append('  "引擎": "%s",' % _转义(引擎前缀 + 引擎名))
    L.append('  "入口": "%s",' % _转义(入口))
    if not 随行:
        L.append('  "随行": []')
    else:
        L.append('  "随行": [')
        for i, 名 in enumerate(随行):
            尾 = "," if i + 1 < len(随行) else ""
            L.append('    "%s"%s' % (_转义(引擎前缀 + 名), 尾))
        L.append("  ]")
    L.append("}")
    return "\n".join(L) + "\n"


def _准备(来源, 选):
    """把「来源」摊成最终要进包的条目 → `(项们, 选, 运行文本或 None)`。

    `清单` 与 `生成` **都走这一处** —— 否则「预览的清单」和「真打的包」
    会在带不带运行时这件事上各说各话。
    """
    项们 = _摊开(来源, 选["基础"])
    # 🔴 **M281 / P-7**：`排除` —— 在这里过滤（`清单` 与 `生成` 都走这儿，
    #    所以「预览的清单」和「真打的包」排除的是同一批 —— 不会各说各话）。
    if 选["排除"]:
        前缀们 = 选["排除"]

        def _该排(arc: str) -> bool:
            a = arc.replace("\\", "/")
            for p in 前缀们:
                # 按路径段比：等于它，或以 `它/` 开头
                if a == p or a.startswith(p + "/"):
                    return True
            return False

        项们 = [(arc, full) for arc, full in 项们 if not _该排(arc)]
        if not 项们:
            raise RunValueError(
                f"「{来源}」里的文件**全被 `排除` 排掉了**，打出来的包会是空的",
                hint="看看 `排除` 是不是写宽了（它是**路径前缀**，不是文件名子串）")
    if not 项们:
        raise RunValueError(f"「{来源}」里没有文件，打出来的包会是空的")
    for arc, _ in 项们:
        if arc == 清单名:
            raise RunValueError(
                f"「{清单名}」是打包自己用的名字，不能当程序文件",
                hint="改个名（例如 说明.json）；包根上那份是清单，会被覆盖")
        if 选["运行时"] and arc == 运行名:
            raise RunValueError(
                f"「{运行名}」是自带运行时自己写的名字，不能当程序文件",
                hint="改个名（例如 启动说明.json）")

    if not 选["运行时"]:
        return 项们, 选, None

    # M177：用户文件进 app/，引擎进 bin/，另写一份「怎么启动」的说明。
    项们 = [(用户前缀 + arc, full) for arc, full in 项们]
    引擎 = _引擎文件(选["引擎"])
    项们 += [(引擎前缀 + 名, full) for 名, full in 引擎]
    if 选["入口"]:
        选 = dict(选, 入口=用户前缀 + 选["入口"])
    运行文本 = _运行文本(引擎[0][0], 选["入口"], [名 for 名, _ in 引擎[1:]])
    return 项们, 选, 运行文本


def 生成(来源, 输出目录, 选项=None) -> str:
    """把「来源」打成一个带 `清单.json` 的 zip，返回**包路径**。

    同一个目录、同样的选项，跑两次**字节完全相同** —— 发版流程靠这个判断
    「这次到底改了什么」。
    选项里的 `排除` 是路径段前缀列表（同 `清单`），两宿主行为一致。
    """
    选 = _选项(选项)
    项们, 选, 运行文本 = _准备(来源, 选)
    m = _建清单(项们, 选)
    名 = _包文件名(m)
    输出目录 = str(输出目录)
    try:
        os.makedirs(输出目录, exist_ok=True)
    except OSError as e:
        raise RunError(f"建输出目录「{输出目录}」失败：{e}") from None
    包 = os.path.join(输出目录, 名)

    # 条目按「清单顺序」写：清单.json 在**第一个**，之后是排好序的文件。
    # 顺序定死是包字节可复现的一半（另一半是时间/权限）。
    顺序 = {f["路径"]: i for i, f in enumerate(m["文件们"])}
    项们.sort(key=lambda x: 顺序[x[0]])

    try:
        with zipfile.ZipFile(包, "w", zipfile.ZIP_DEFLATED) as zf:
            _写一条(zf, 清单名, _清单文本(m).encode("utf-8"))
            # 运行时.json 排在清单后面（**顺序定死**是可复现的一半）
            if 运行文本 is not None:
                _写一条(zf, 运行名, 运行文本.encode("utf-8"))
            for arc, full in 项们:
                with open(full, "rb") as f:
                    _写一条(zf, arc, f.read())
    except OSError as e:
        raise RunError(f"写包「{包}」失败：{e}") from None
    return 包


def _写一条(zf, arc: str, 数据: bytes) -> None:
    info = zipfile.ZipInfo(arc, date_time=_确定时间)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    # ⚠️ 制作系统也要定死：默认值跟着平台走（Unix=3 / Windows=0）
    info.create_system = 0
    zf.writestr(info, 数据)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def 校验(包路径) -> dict:
    """按包里的 `清单.json` 逐份核对，返回 `{通过, 问题们, 清单}`。

    核对四件事：**缺文件** / **大小不对** / **内容不对（sha256）** /
    **清单外多出文件**。四个都会让 `通过` 为假 —— 只比名字不比内容，
    等于没验。
    """
    路径 = str(包路径)
    结果 = {"通过": False, "问题们": [], "清单": {}}
    try:
        zf = zipfile.ZipFile(路径)
    except (OSError, zipfile.BadZipFile) as e:
        return dict(结果, 问题们=[f"打不开包「{路径}」：{e}"])
    with zf:
        names = zf.namelist()
        if 清单名 not in names:
            return dict(结果, 问题们=[
                f"包里没有「{清单名}」—— 这不是「打包.生成」造的包（或者是老包）"])
        try:
            m = json.loads(zf.read(清单名).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            return dict(结果, 问题们=[f"「{清单名}」读不出来：{e}"])
        if not isinstance(m, dict) or not isinstance(m.get("文件们"), list):
            return dict(结果, 问题们=[f"「{清单名}」格式不对：缺「文件们」那一项"])

        应有 = {}
        for f in m["文件们"]:
            if not isinstance(f, dict) or "路径" not in f:
                return dict(结果, 问题们=[f"「{清单名}」里有一条不认识：{f}"])
            应有[str(f["路径"])] = f

        问题们 = []
        实测 = {}
        for n in names:
            if n == 清单名 or n.endswith("/"):
                continue
            实测[n] = zf.read(n)

        for 名 in sorted(应有, key=_排序键):
            if 名 not in 实测:
                问题们.append(f"缺文件：{名}")
                continue
            数据 = 实测[名]
            应该大小 = 应有[名].get("大小")
            if isinstance(应该大小, int) and len(数据) != 应该大小:
                问题们.append(f"大小不对：{名}（清单 {应该大小}，实际 {len(数据)}）")
                continue
            应该摘要 = 应有[名].get("sha256")
            if isinstance(应该摘要, str) and hashlib.sha256(数据).hexdigest() != 应该摘要:
                问题们.append(f"内容不对：{名}（sha256 与清单不符）")
        for 名 in sorted(实测, key=_排序键):
            if 名 not in 应有:
                问题们.append(f"清单外多出：{名}")

    结果["通过"] = not 问题们
    结果["问题们"] = 问题们
    结果["清单"] = m
    return 结果


# ---------------------------------------------------------------------------
# 安装包（自解压）
# ---------------------------------------------------------------------------

def 安装包(包路径, 存根路径, 输出路径="") -> str:
    """把「包」接到「自解压存根」后面，做成**一个能双击的 `setup.exe`**。

    - `存根路径`：`jishi-pack-stub.exe`（Rust 编的原生小程序，**不依赖基石**，
      所以用户还没装基石时它也能跑）。它不在这里生成 —— 模块只负责**拼**。
    - `输出路径`：不给就放在包旁边，叫 `<名字>-<版本>-<平台>-setup.exe`。

    拼法（见 `安装包魔数`）：`[存根][包][偏移 u64][长度 u64][魔数]`。
    存根从自己末尾读那 24 字节，就知道包在哪、多长。
    """
    包 = str(包路径)
    存根 = str(存根路径)
    原始 = _读文件(包, "包")
    try:
        with zipfile.ZipFile(包) as zf:
            m = json.loads(zf.read(清单名).decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise RunValueError(
            f"「{包}」不是「打包.生成」造的包，接不成安装包：{e}") from None
    if not isinstance(m, dict):
        raise RunValueError(f"「{包}」里的清单不是字典，接不成安装包")
    存根字节 = _读文件(存根, "存根")

    if not 输出路径:
        部 = [str(m.get("名字") or "程序")] + [
            str(m[k]) for k in ("版本", "平台") if m.get(k)]
        输出路径 = os.path.join(os.path.dirname(包) or ".", "-".join(部) + "-setup.exe")
    输出路径 = str(输出路径)
    尾部 = struct.pack("<QQ", len(存根字节), len(原始)) + 安装包魔数
    try:
        目录 = os.path.dirname(输出路径)
        if 目录:
            os.makedirs(目录, exist_ok=True)
        with open(输出路径, "wb") as f:
            f.write(存根字节)
            f.write(原始)
            f.write(尾部)
    except OSError as e:
        raise RunError(f"写安装包「{输出路径}」失败：{e}") from None
    return 输出路径


def _读文件(路径: str, 叫什么: str) -> bytes:
    try:
        with open(路径, "rb") as f:
            return f.read()
    except OSError as e:
        raise RunError(f"读{叫什么}「{路径}」失败：{e}") from None
