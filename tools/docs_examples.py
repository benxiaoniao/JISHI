# -*- coding: utf-8 -*-
"""文档示例抽取与自检核心（M376 / 新官网 G7+G9）。

把**语言卡**（`--ai-card` 的 ```jsh 块）、`examples/ai/few-shot.md`、
`docs/tutorial/*.md` 的代码块抽出来，到临时目录真跑；旧写法 / 不存在的 API
（例如 `${名字}` 插值、`路径.列出目录`）当场变红。

## 口径

- **语言卡 / few-shot**：每段独立跑（各一个临时目录）。
  few-shot 与附加站点页允许「环境缺失」类错误（找不到名字 / 文件 / 输入结束 /
  平台不支持 —— 与 `tests/test_m41_stdlib.py` 同一套标志）；其余错误一律红。
- **教程**：按章**累积**跑（同一章各段之间有上下文，如先 `令 电话簿` 再查它）；
  只跑「可运行段」，不跑的是**片段/示意/交互/外部依赖**，逐条登记在
  `TUTORIAL_SKIP` 并写明原因（`--详` 会列出来）。可运行段要求**真的退出 0**
  （不放行「找不到名字」—— 教程里的名字应该由上下文定义）。
- **旧写法扫描**（所有抽到的块，含跳过的）：`${...}` 插值旧写法、
  `路径.列出目录`（真名 `路径.列出` / `文件.列出目录`）→ 直接红。
- 附加站点页：`--附加 <文件或目录>`（可多次），抽 ```jsh 块独立跑。

用法：
    python tools/check_docs_examples.py                 # 默认：有 Rust 宿主就真跑
    python tools/check_docs_examples.py --引擎 py
    python tools/check_docs_examples.py --详
    python tools/check_docs_examples.py --附加 站点/语言特性.md
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: 旧写法 → (正则, 说明)。命中即红（哪怕那段示例被登记为不可运行）。
STALE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\$\{[^}\n]+\}"),
     "旧插值写法 `${...}` 在基石里不生效：双引号字符串不会插值，请用反引号模板 `` `你好 {名字}` ``"),
    (re.compile(r"路径\.列出目录\b"),
     "`路径.列出目录` 不存在：列目录用 `文件.列出目录(目录)` 或 `路径.列出(目录)`"),
]

#: 教程中**不可运行**的段（片段 / 示意 / 交互输入 / 外部依赖 / 故意报错演示）。
#: 键是 (相对仓库根的路径, 块序号从 0 起)，值是原因（给人看的，输出会列）。
TUTORIAL_SKIP: dict[tuple[str, int], str] = {
    # 02：交互式输入（要从键盘读）
    ("docs/tutorial/02_数与文本.md", 5): "交互：输入名字（要从 stdin 读）",
    ("docs/tutorial/02_数与文本.md", 6): "交互：输入年龄",
    ("docs/tutorial/02_数与文本.md", 7): "交互：输入小数",
    # 03：猜数字交互
    ("docs/tutorial/03_判断与循环.md", 11): "交互：猜数字循环读输入",
    # 04：故意演示「函数内的局部变量外面看不到」的报错
    ("docs/tutorial/04_函数.md", 3): "故意演示 E0301（局部变量出函数就没了）",
    # 09：沙箱 / 跨语言示意
    ("docs/tutorial/09_沙箱与MCP.md", 0): "沙箱 + 跨语言导入示意（正常跑 Rust 宿主不支持 从 python 导入）",
    # 10：本地包（工具会临时装好 examples/packages 的两个包）
    # 11：数据库
    ("docs/tutorial/11_数据库.md", 1): "示意：重复建表 + 建索引（同章 0 已建过表）",
    ("docs/tutorial/11_数据库.md", 3): "签名示意（表名/条件/排序是占位符）",
    ("docs/tutorial/11_数据库.md", 6): "输出示意（不是代码）",
    # 12：Excel
    ("docs/tutorial/12_Excel.md", 1): "片段：`统计们` 在别处定义（写多表示意）",
    ("docs/tutorial/12_Excel.md", 3): "片段：`带总分的表` 未定义（汇总/排行示意）",
    ("docs/tutorial/12_Excel.md", 4): "片段：`读回来的` 未定义（清洗表头示意）",
    # 13：HTTP 服务端
    ("docs/tutorial/13_HTTP服务端.md", 0): "片段：依赖上文导入 HTTP服务端 / 结果示意",
    ("docs/tutorial/13_HTTP服务端.md", 1): "片段：处理函数（依赖成绩们和 json）",
    ("docs/tutorial/13_HTTP服务端.md", 2): "片段：路由表（首页/排行/查某人在别处）",
    ("docs/tutorial/13_HTTP服务端.md", 3): "片段：走一遍（依赖上文路由与处理函数）",
    ("docs/tutorial/13_HTTP服务端.md", 4): "会真启动 8000 端口阻塞服务（不能自动跑）",
    ("docs/tutorial/13_HTTP服务端.md", 5): "片段：`还在跑` 未定义（非阻塞循环示意）",
    ("docs/tutorial/13_HTTP服务端.md", 6): "片段：`页` 未定义（构造响应示意）",
    # 14：网页
    ("docs/tutorial/14_网页.md", 3): "片段：缺 `导入 表格`（表格转 HTML 示意）",
    ("docs/tutorial/14_网页.md", 4): "片段：`标题/表单/表格片段` 未定义",
    ("docs/tutorial/14_网页.md", 5): "片段：`页` 来自上一段（写文件示意）",
    # 15：建站
    ("docs/tutorial/15_建站.md", 1): "片段：`首页正文/文章正文` 未定义",
    ("docs/tutorial/15_建站.md", 2): "片段：依赖页们（渲染/写站示意）",
    ("docs/tutorial/15_建站.md", 3): "片段：`统计` 来自上一段",
    # 16：桌面程序
    ("docs/tutorial/16_桌面程序.md", 0): "窗口程序：会开原生窗口并阻塞",
    ("docs/tutorial/16_桌面程序.md", 2): "页面侧脚本（浏览器.读本地 只在页面/wasm 有）",
    ("docs/tutorial/16_桌面程序.md", 3): "片段：窗口.设菜单([...]) 是占位示意",
    ("docs/tutorial/16_桌面程序.md", 4): "页面侧窗口事件脚本（按键/窗口.关闭 只在页面里）",
    # 17：游戏
    ("docs/tutorial/17_游戏.md", 0): "图形.运行 要画布（命令行没有画布）",
    ("docs/tutorial/17_游戏.md", 1): "片段：`球` 未定义（碰撞示意）",
    ("docs/tutorial/17_游戏.md", 2): "片段：`秒/移x/移y` 未定义（分步示意）",
    ("docs/tutorial/17_游戏.md", 3): "故意演示局部赋值（❌ 那一行会报错）",
}

#: 环境缺失标志（few-shot / 附加站点页允许；教程与语言卡不放行）。
环境缺失标志 = ("找不到名字", "找不到文件", "文件错误", "运行期错误",
                "不存在", "没法读取", "输入结束")


def _抽块(text: str, 语言们: tuple[str, ...] = ("jsh", "python")) -> list[str]:
    """按 ```语言 抽块（只认列出来的语言标记；未标记的围栏不算代码）。"""
    lang_alt = "|".join(re.escape(x) for x in 语言们)
    pat = re.compile(r"^```(?:" + lang_alt + r")\n(.*?)^```", re.S | re.M)
    return [m.group(1) for m in pat.finditer(text) if m.group(1).strip()]


def 收集语言卡() -> list[dict]:
    from oracle.jishi.ai import render_ai_card
    卡 = render_ai_card()
    块们 = _抽块(卡, ("jsh", "jishi"))
    return [{"类别": "语言卡", "来源": "语言卡 --ai-card", "名称": f"语言卡示例 {i + 1}",
             "代码": b, "序号": i, "严格": True}
            for i, b in enumerate(块们)]


def 收集fewshot() -> list[dict]:
    md = ROOT / "examples" / "ai" / "few-shot.md"
    text = md.read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r"^## (示例 \d+：[^\n]*)\n(.*?)(?=^## |\Z)", text, re.S | re.M):
        title, body = m.group(1), m.group(2)
        for i, b in enumerate(_抽块(body, ("jsh",))):
            out.append({"类别": "few-shot", "来源": "examples/ai/few-shot.md",
                        "名称": title if i == 0 else f"{title} #{i + 1}",
                        "代码": b, "序号": i, "严格": False})
    return out


def 收集教程() -> tuple[list[dict], list[dict]]:
    """教程：返回 (可运行单元（每章一个，跳过段已剔除）, 跳过清单（含所有原块））。"""
    单元: list[dict] = []
    跳过: list[dict] = []
    for p in sorted((ROOT / "docs" / "tutorial").glob("*.md")):
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        text = p.read_text(encoding="utf-8")
        块们 = _抽块(text, ("jsh", "python"))
        if not 块们:
            continue
        keep: list[tuple[int, str]] = []
        for i, b in enumerate(块们):
            理 = TUTORIAL_SKIP.get((rel, i))
            if 理:
                跳过.append({"类别": "教程跳过", "来源": rel, "名称": f"{p.stem} #{i}",
                             "代码": b, "序号": i, "原因": 理})
            else:
                keep.append((i, b))
        if not keep:
            continue
        代码 = "\n\n".join(b for _, b in keep)
        单元.append({"类别": "教程", "来源": rel, "名称": p.stem,
                     "代码": 代码, "序号": 0, "严格": True,
                     "块号们": [i for i, _ in keep]})
    return 单元, 跳过


def 收集附加(路径们: list[str]) -> list[dict]:
    """附加站点页 / 文档：按路径抽 ```jsh 块，每块独立跑（允许环境缺失）。"""
    out: list[dict] = []
    for raw in 路径们:
        p = Path(raw)
        if not p.is_absolute():
            p = (ROOT / p)
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*.md") if x.is_file())
        for f in files:
            try:
                rel = str(f.resolve().relative_to(ROOT)).replace("\\", "/")
            except ValueError:
                rel = str(f)
            text = f.read_text(encoding="utf-8")
            for i, b in enumerate(_抽块(text, ("jsh",))):
                out.append({"类别": "附加", "来源": rel, "名称": f"{f.stem} #{i + 1}",
                            "代码": b, "序号": i, "严格": False})
    return out


def 收集全部(附加路径们: list[str] | None = None) -> dict:
    教程单元, 跳过 = 收集教程()
    全部块 = 收集语言卡() + 收集fewshot() + 教程单元
    if 附加路径们:
        全部块 += 收集附加(附加路径们)
    return {"单元": 全部块, "跳过": 跳过}


def 代码哈希(code: str) -> str:
    归一 = "\n".join(line.rstrip() for line in code.replace("\r\n", "\n").split("\n")).strip() + "\n"
    return "sha256:" + hashlib.sha256(归一.encode("utf-8")).hexdigest()


def 扫描旧写法(code: str) -> list[str]:
    out = []
    for pat, msg in STALE_PATTERNS:
        if pat.search(code):
            out.append(msg)
    return out


def 找执行器(引擎: str, 可执行: str | None = None) -> tuple[list[str], str]:
    if 引擎 == "rust":
        if 可执行:
            exe = Path(可执行)
        else:
            exe = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
        if not exe.is_file():
            raise FileNotFoundError(f"找不到 Rust 宿主 {exe}（先 cargo build --release，或改用 --引擎 py）")
        return [str(exe)], "rust"
    return [sys.executable, "-m", "oracle.jishi.cli"], "py"


def 跑单元(unit: dict, cmd: list[str], 工作根: Path, 超时: float = 30.0) -> tuple[int, str, str]:
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="jishi_docs_") as d:
        dpath = Path(d)
        # 教程 10 章要本地包：把 examples/packages 里的两个包装进临时 .jishi/packages
        if unit["类别"] == "教程":
            src = ROOT / "examples" / "packages"
            for name in ("基础库", "数学工具"):
                s = src / name
                if s.is_dir():
                    dst = dpath / ".jishi" / "packages" / name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    import shutil
                    shutil.copytree(s, dst, dirs_exist_ok=True)
        f = dpath / "示例.jsh"
        f.write_text(unit["代码"], encoding="utf-8", newline="\n")
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["JISHI_NO_GUI"] = "1"
        try:
            r = subprocess.run(cmd + [str(f)], cwd=str(dpath), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=超时,
                               stdin=subprocess.DEVNULL, env=env)
            return r.returncode, r.stdout or "", r.stderr or ""
        except subprocess.TimeoutExpired:
            return 124, "", f"超时（>{超时:.0f} 秒）"


def 判定(unit: dict, rc: int, out: str, err: str) -> tuple[bool, str]:
    """返回 (是否通过, 原因)。严格单元必须退出 0；宽松单元放行环境缺失。"""
    if rc == 0:
        return True, ""
    text = (err or "") + (out or "")
    if not unit.get("严格", True):
        if any(k in text for k in 环境缺失标志):
            return True, "环境缺失放行"
    # 取错误首行（中文「错误 Exxxx：…」）作为原因
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), f"退出码 {rc}")
    return False, first[:240]
