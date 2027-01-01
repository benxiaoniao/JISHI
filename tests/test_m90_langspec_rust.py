# -*- coding: utf-8 -*-
"""R7.2：语言元数据搬进 Rust —— `jishi-rs --lang-spec` / `--ai-card`。

两半（用户 2026-10-05 定的纪律：**Rust 最终要替代 Python，判据不能只押在对拍上**）：

* **对拍**（§一~§二）：与 `jishi --lang-spec` / `jishi --ai-card` **逐字节一致**，
  外加一条**不经过 CLI 包装**的结构化对比（直接比 `oracle.jishi.ai.build_lang_spec()`）；
* **独立判据**（§三）：不 import oracle.jishi、不 spawn Python 的**写死期望** ——
  R8 之后 Python 退场，这一半仍要绿。

R7.2 的验收原文就是「**JSON 逐字节一致 + 漂移检测**」（拍板①：Rust 侧显式表 +
两侧各 `--dump` 自报家底来比）。
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _rust() -> Path:
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


def _need_rust(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not _rust().exists():
            pytest.skip("Rust 宿主未构建（cd rust && cargo build --release）")
        return fn(*args, **kwargs)
    return wrapper


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    return env


def _rust_run(*argv: str) -> tuple[str, str, int]:
    r = subprocess.run([str(_rust()), *argv], capture_output=True, input=b"",
                       env=_env(), cwd=str(ROOT))
    return (r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"), r.returncode)


def _py_run(*argv: str) -> tuple[str, str, int]:
    r = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", *argv],
                       capture_output=True, input=b"", env=_env(), cwd=str(ROOT))
    return (r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"), r.returncode)


def _first_diff(a: str, b: str) -> str:
    la, lb = a.split("\n"), b.split("\n")
    for i in range(max(len(la), len(lb))):
        x = la[i] if i < len(la) else "<无>"
        y = lb[i] if i < len(lb) else "<无>"
        if x != y:
            return f"第 {i + 1} 行不同：\n  rust: {x!r}\n  py  : {y!r}"
    return f"行数相同但整体不同：rust {len(a)} 字符 / py {len(b)} 字符"


# ---------------------------------------------------------------------------
# 一、`--lang-spec` 与 `--ai-card` 逐字节一致
# ---------------------------------------------------------------------------


@_need_rust
def test_lang_spec逐字节一致():
    a = _rust_run("--lang-spec")
    b = _py_run("--lang-spec")
    assert a[2] == 0 and b[2] == 0, (a[2], b[2], a[1][:200], b[1][:200])
    assert a[0] == b[0], _first_diff(a[0], b[0])
    assert a[0].startswith('{\n  "version": "'), a[0][:80]


@_need_rust
def test_ai_card逐字节一致():
    a = _rust_run("--ai-card")
    b = _py_run("--ai-card")
    assert a[2] == 0 and b[2] == 0, (a[2], b[2], a[1][:200], b[1][:200])
    assert a[0] == b[0], _first_diff(a[0], b[0])


# ---------------------------------------------------------------------------
# 二、漂移检测：不经过 CLI 包装，直接比 Python 侧的事实源
# ---------------------------------------------------------------------------


@_need_rust
def test_漂移检测_与build_lang_spec逐字段相等():
    """`jishi-rs --lang-spec` 解析出来必须**整份等于**
    `build_lang_spec() + content_hash`（含 `content_hash` 的算法）。

    比字符串那两条更强的一点：它不依赖 CLI 的包装形式 —— 就算哪天两边**都**改成了
    另一种排版，内容对不对仍然查得出来。

    ⚠️ Python 侧**起子进程**取（不在这里 import）：整轮测试跑下来，同进程里
    前面的用例会留下状态（注册了内建、改过 `stdlib` 表…），`build_lang_spec()`
    在**脏进程**里读出来的东西和干净 CLI 不一样 —— M203 收口时就这么红过一次
    （Python 侧哈希对不上 Rust，单跑必过）。判据要问的是「CLI 对不对」，
    那就去问 CLI。
    """
    out = _py_run("--lang-spec")
    assert out[2] == 0, out[1]
    spec = json.loads(out[0])

    r = _rust_run("--lang-spec")
    assert r[2] == 0, r[1]
    got = json.loads(r[0])
    assert got == spec, _diff_json(got, spec)


def _diff_json(got, want) -> str:
    """找出第一处不同的字段（便于定位，而不是甩一整份 JSON）。"""
    if isinstance(got, dict) and isinstance(want, dict):
        if list(got) != list(want):
            return f"键顺序不同：\n  rust: {list(got)}\n  py  : {list(want)}"
        for k in want:
            if got[k] != want[k]:
                return f"「{k}」不同：\n  rust: {str(got[k])[:200]}\n  py  : {str(want[k])[:200]}"
        return "（无差异）"
    if isinstance(got, list) and isinstance(want, list):
        if len(got) != len(want):
            return f"长度不同：{len(got)} vs {len(want)}"
        for i, (x, y) in enumerate(zip(got, want)):
            if x != y:
                return f"[{i}] 不同：\n  rust: {str(x)[:200]}\n  py  : {str(y)[:200]}"
        return "（无差异）"
    return f"不同：{str(got)[:200]} vs {str(want)[:200]}"


# ---------------------------------------------------------------------------
# 三、独立判据（**不 import oracle.jishi、不 spawn Python** —— R8 之后仍要绿）
# ---------------------------------------------------------------------------

#: 顶层键的**顺序**也是内容的一部分（Python 的 dict 保序）。
_TOP_KEYS = ["version", "keywords", "operators", "builtins", "methods", "stdlib",
             "module_docs", "exceptions", "error_codes", "check_codes",
             "python_equiv", "content_hash"]

#: 内建函数表（注册顺序 —— 顺序会进语言卡）。
_BUILTINS = ["打印", "输入", "整数", "小数", "文本", "精确", "序数", "字符", "打开",
             "进入上下文", "退出上下文", "长度", "范围", "带下标", "配对",
             "二分查找", "二分插入点",
             "最大",
             "最小", "总和", "类型",
             # M224：`环境()` —— 在 Python 内建表里紧跟 `类型`（插入序即 lang-spec 序）
             "环境",
             "位与", "位或", "位异或", "位取反", "左移",
             # M297 / A6：popcount 两条紧跟位移（注册顺序即 lang-spec 序）
             "右移", "位数", "异或位数",
             "反转",
             # M297 / B15：调试用的「摊开看」，紧跟 `断言`
             "断言", "转储", "是实例", "超", "集合"]

_METHOD_CATS = ["列表", "字典", "文本", "集合", "文件", "小数"]

#: 模块清单。**按 Unicode 码位排**（不是拼音、不是笔画）—— 所以
#: 「剪贴板」排在 `json` 与「加密」之间、「托盘」排在「打包」与「数学」之间。
#: M185 加两个模块时第一次直接追加到末尾，这条判据立刻红了（顺序不对）。
_STDLIB_MODULES = [
    # M246 加了 `中文`
    # M194 加了 `Word`（排在 Excel 后面，因为 `--lang-spec` 按 ASCII 排）
    # M195 加了 `PDF`（ASCII 在 HTTP 之后、Word 之前）
    # M208 加了 `操控` / `物理` / `粒子`（顺序由 `--lang-spec` 的排序决定：
    # 操控在「托盘」后、物理在「浏览器」后、粒子在「站点」后）
    # M232 加了 `串口`（`--lang-spec` 按 JSON 里的排序：在 `json` 之后、`剪贴板` 之前）
    # M236 加了 `外部`（码点 5916，排在「声音」58F0 与「存档」5B58 之间）
    "Excel", "HTTP服务端", "HTTP路由", "PDF", "Word", "html", "json", "中文", "串口", "剪贴板", "加密",
    # M237 加了 `包`（码点 5305，排在「加密」52A0 与「压缩」538B 之间）
    "包", "压缩", "参数", "向量",
    # M298 加了 `图像`（码点 56FE，排在「向量」5411 之后、「图形」56FE 5F62 之前）
    "图像", "图形", "地图", "场景", "声音", "外部",
    # M299 加了 `字体`（码点 5B57 4F53，「字节」5B57 8282 之前 ⇒ 也排在「存档」前）
    "字体",
    # M291 加了 `字节`（码点 5B57，排在「外部」5916 之后、「存档」5B58 之前）
    "字节", "存档",
    # M301 加了 `张量`（码点 5F20，排在「并发」5E76 与「打包」6253 之间）
    # M306 加了 `宿主`（码点 5BBF，排在「容器」5BB9 与「对比」5BF9 之间）
    # M310 加了 `平台`（码点 5E73，排在「对比」5BF9 与「并发」5E76 之间）
    "容器", "宿主", "对比", "平台", "并发", "张量", "打包", "托盘", "操控",
    "数学", "数据库", "文件", "文本", "日志", "日期",
    "时间", "标识", "正则", "测试", "浏览器", "物理", "瓦片", "矩阵", "窗口", "站点",
    # M217 加了 `进程`（码点 8FDB，排在「路径」8DEF 与「迭代」8FED 之间）
    "粒子", "精灵", "系统", "统计", "编码", "网络", "表格",
    # M303 加了 `训练`（码点 8BAD，排在「表格」8868 之后、「路径」8DEF 之前）
    # M306 加了 `资源`（码点 8D44，排在「训练」8BAD 与「路径」8DEF 之间）
    "训练", "资源", "路径", "进程", "迭代",
    # M221 加了 `通知`（码点 901A，排在「迭代」8FED 与「配置」914D 之间）
    "通知", "配置", "随机",
]

_EXCEPTIONS = ["异常", "运行期错误", "类型错误", "值错误", "索引错误", "键错误",
               "除零错误", "文件错误", "断言错误"]

_CHECK_CODES = ["name.undefined", "name.shadow", "name.unused", "compare.self",
                "check.read", "E0306", "call.discard", "E0301",
                "name.shadow_module"]


@_need_rust
def test_独立判据_lang_spec结构与关键事实():
    r = _rust_run("--lang-spec")
    assert r[2] == 0 and r[1] == "", (r[2], r[1][:200])
    d = json.loads(r[0])

    assert list(d) == _TOP_KEYS, f"顶层键或顺序变了：{list(d)}"
    assert d["version"] == "0.4.1", d["version"]
    # M210 加了 `全局`（A2）：36 → **37**。
    assert len(d["keywords"]) == 37 and list(d["keywords"])[0] == "令"
    assert d["keywords"]["令"] == "声明/赋值变量"
    assert [b["name"] for b in d["builtins"]] == _BUILTINS
    assert d["builtins"][0]["doc"] == "输出内容到屏幕"
    assert list(d["methods"]) == _METHOD_CATS
    assert [m["module"] for m in d["stdlib"]] == _STDLIB_MODULES
    # M133/M134 加了 系统.执行详细 / 系统.并行执行 ⇒ 307 → 309；
    # M136 给 `测试` 加了 用例们 / 跳过 / 每例前 / 每例后 ⇒ 309 → 313。
    # ⚠️ 这个数是**故意写死**的：它抓「宿主侧少搬了函数」（那时会红，而不是悄悄跟着变）。
    # M139 新增模块 `向量`（11 个函数）⇒ 313 → 324。
    # M141 新增模块 `矩阵`（8 个函数）⇒ 324 → 332。
    # M142 给 `文本` 加了 `对齐表` ⇒ 332 → 333。
    # M143 给 `数学` 加了 `反余弦` ⇒ 333 → 334。
    # M153 给 `文本` 加了 `小数位` / `百分比` / `千分位` ⇒ 334 → 337。
    # M166 给 `html` 加了 10 个页面构件（输入框/多行文本/下拉/多选/按钮/表单/
    # 由表格/页面/卡片/提示）⇒ 337 → 347。
    # M167 加 `浏览器` 模块 13 个函数（只在 wasm 里真能用，命令行/Node 报平台错）
    # ⇒ 347 → 360，模块 32 → 33。
    # M168 加 `站点` 模块 7 个函数（布局/导航/页面/资源指纹/渲染/sitemap/写站）
    # ⇒ 360 → 367，模块 33 → 34。等一下，实测是 368 ——
    # `站点` 是 7 个函数（前面 `360` 那次统计里 `浏览器` 是 14 个）：
    # 361 + 7 = 368。数字以实测为准，别照着「计划」写。
    # M171 加 `打包` 模块 4 个函数（清单/生成/校验/安装包）⇒ 369 → 373，
    # 模块 34 → 35。
    # M173 加 `窗口` 模块 5 个函数（打开/关闭/等/在运行/全部关闭）⇒ 373 → 378，
    # 模块 35 → 36。
    # M174 加 `设标题`（ABI 3 的落地）⇒ 378 → 379。
    # M175 加 `窗口` 的八个桌面集成函数（设菜单/设右键菜单/设托盘/关托盘/
    # 单实例/选文件/存文件/当）⇒ 379 → 387。
    # M185 桌面深化：`窗口` 加 11 个（几何 8 + 图标 + 进度 + 提示）⇒ 398；
    # 新模块 `托盘`(2) / `剪贴板`(2) ⇒ 402；`系统.打开` 其实 Python 侧早就有、
    # Rust 侧一直缺（同宽检测只比函数名集合），补上后总数就是 **402**、
    # 模块 **38**。
    # M186：新模块 `图形`（26 个：画布 3 / 绘制 8 / 图像 4 / 像素 1 / 相机 2 /
    # 输入 4 / 碰撞 3 / 帧循环 2）⇒ 38 模块 / 402 函数 → **39 / 428**。
    # M187：游戏工具箱六个模块（声音 6 / 精灵 7 / 瓦片 4 / 地图 2 / 存档 4 / 场景 3）
    # ⇒ 39/428 → **45 / 454**。
    # M192：`表格` 加 12 个（透视 / 按列分组 / 融化 / 展开列 / 填充缺失 / 丢弃缺失 /
    # 取列 / 切片行 / 去重 / 转换列 / 合并 / 按时间重采样）、
    # `统计` 加 8 个（相关 / 回归 / 标准化 / 移动平均 / 直方图 / 秩 / 百分位 / 协方差）
    # ⇒ 45 / 474。
    # M193：`数据库` 加 6 个（开始 / 提交 / 回滚 / 用事务 / 迁移 / 查询到表格）
    # ⇒ 45 / 480。
    # M194：新模块 `Word`（读文档 / 新建 / 加标题 / 加段落 / 加表格 / 加分页 /
    # 保存 / 填充模板）⇒ 46 / 488。
    # M195：新模块 `PDF`（新建 / 加页 / 写文本 / 画线 / 画矩形 / 保存 / 页数 /
    # 读文本）⇒ **47 / 496**。
    # M196：`图形` 26 → 45（离屏 4 / 裁剪 2 / 排版 2 / 路径 7 / 渐变 2 / 混合 2）
    # ⇒ 47 / 515。
    # M197：游戏工具深化六模块 +19（瓦片 6 / 精灵 3 / 地图 2 / 场景 2 / 声音 4 /
    # 存档 2）⇒ **47 / 534**。
    # M199：`文件.追加行们`（批量追加，B1）⇒ **47 / 535**。
    # M207：`图形` 45 → 53（虚线 / 圆角矩形 / 九宫格 / 借画布 / 还画布 / 池信息 /
    # 批量 / 截图）⇒ **47 / 543**。
    # M208：`操控`(7) + `粒子`(6) + `物理`(3) + `地图.寻路` + `瓦片`动画 3 个
    # + `声音` 通道 4 个 + `图形` 帧统计 2 个 ⇒ 543 → **569**。
    # M217：新模块 `进程`（启动 / 写文本 / 写行 / 读行 / 读错误行 / 在运行 /
    # 终止 / 等待 / 退出码）+ `进程号` / `存在`（W13 的陈旧锁回收要用）
    # ⇒ **51 模块 / 580 函数**。
    # M220：诊断修口不加函数 ⇒ 584 不变。
    # M221：新模块 `通知`（发/关闭/当）+ `窗口` 7 个（显示/隐藏/可见/读标题/
    # 关闭到托盘/最小化到托盘/常驻）+ `托盘.当` ⇒ 52 模块 / 595 函数。
    # M222：`窗口.最近文件` / `窗口.徽标` ⇒ 52 模块 / 597 函数。
    # M223：`窗口.拖动` / `窗口.设主题` / `浏览器.匹配` ⇒ 52 模块 / 600 函数。
    # M229：`浏览器` 加 5 个元素查询、`窗口` 加 `送宿主` ⇒ **52 模块 / 607 函数**。
    # M236：新增 `外部`（7 个函数）⇒ 54 / 621；M237 新增 `包`（1 个）⇒ 55 / 622。
    # M246：新增 `中文`（3 个：中文数字 / 读中文数字 / 金额大写）⇒ **56 / 625**。
    # M249：`包` 补 `列出` / `安装`（+2）⇒ 627；M269：`压缩字节`/`解压字节`/`表格.从行列表`
    # 各 +1 ⇒ **630**。
    # M291：新增 `字节`（8 个：连接 / 整数 / 无符号整数 / 读整数 / 读无符号整数 /
    # 小数 / 读小数 / 缓冲）；M292 再补 4 个（查找 / 包含 / 拆分 / 替换）
    # M298：新增 `图像`（14 个）⇒ **58 模块 / 658 函数**。
    # M299：新增 `字体`（5 个）⇒ **59 模块 / 663 函数**。
    # M301：新增 `张量`（20 个）⇒ **60 模块 / 683 函数**。
    # M302：`图像` 加 9 个原语（模块数不变）⇒ **60 模块 / 692 函数**。
    # M303：`张量.开方` +1；新增 `训练`（12 个）⇒ **61 模块 / 705 函数**。
    # M304：`训练` 加 6 个（梯度/评估/编译/跑/存/载）；`加密` 加 `摘要字节` ⇒ **61 模块 / 712 函数**。
    # M306：新增 `宿主`（接入/能力）+ `资源`（读文本/读字节）⇒ **63 模块 / 717 函数**。
    # M307：`操控` +6 ⇒ **723**；M308：`图形` +13 ⇒ **736**；M309：`资源` +3（设根/设分包/解析）、`声音` +2（设后端/错误）、`存档` +6（配额/导出/导入/当/错误/设后端）⇒ **63 模块 / 747 函数**；M310：新模块 `平台`（有/能力/调用/绑定/贴共享 5）+ `系统` +3（平台/出口/进口）⇒ **64 模块 / 755 函数**。
    # M311：`字体.载入` +1、`图形` +3（字库/设字库/设字体）⇒ 64 模块 / 759 函数。
    # M339：`窗口` +3（强制关闭 / 还原 / 评估JS）⇒ 762。
    # M344：`文本.去空白` + `时间.时间戳毫秒` + `路径.修改时间戳` + `进程.可执行文件` ⇒ 766。
    # M373：`系统.退出` +1 ⇒ 767；M374：`文件响应` / `流响应` +2 ⇒ 769；
    # M375：`数据库.能打开` +1、`日志` 结构化日志 +8 ⇒ **778**；
    # M376：`文本.切片` +1 ⇒ **779**。
    assert sum(len(m["functions"]) for m in d["stdlib"]) == 779
    assert d["exceptions"] == _EXCEPTIONS
    assert [c["code"] for c in d["check_codes"]] == _CHECK_CODES
    # M131：包管理加了 E4000–E4009 共 10 个码 ⇒ 35 → 45。
    # M145：加 E4010（基石版本不够）⇒ 45 → 46。
    # M151：加 E2011（输入不是 UTF-8）⇒ 46 → 47。
    # M296：加 E0306（函数里漏写 `令`）⇒ 47 → 48。
    # M369：加 E0401–E0405（可选 --类型检查）⇒ **48 → 53**。
    # ⚠️ 这个数是「码表的总数」，加一段码就要跟着改 —— 它是**故意写死**的，
    #    因为「Rust 侧少搬了一段」正是这个测试要抓的东西。
    # 📌 它比 `jishi 错误` 的总览多 1：这里含基类的兜底码 `E0000`，总览不列
    #    （给用户看的清单里放一个查不到的码没意义）。**差 1 是有意的。**
    assert len(d["error_codes"]) == 53
    assert d["error_codes"] == sorted(d["error_codes"], key=lambda e: e["code"])
    # content_hash 是 8 位小写十六进制（值本身随元数据变化，不写死 —— 写死了每次
    # 改文案都要回来改它，而它在这里起不到判据作用）。
    assert len(d["content_hash"]) == 8
    assert all(c in "0123456789abcdef" for c in d["content_hash"])


@_need_rust
def test_独立判据_lang_spec的content_hash对得上():
    """`content_hash` = `sha256(紧凑 + 键排序的 JSON)` 前 8 位 —— **在这里独立重算一遍**。

    ⚠️ 这条不 import oracle.jishi：用的是 Python 标准库的 `json` + `hashlib`（R8 之后
    Python 退场了，这个测试文件也就退休了；但在那之前它能独立验证摘要算法）。
    """
    import hashlib

    d = json.loads(_rust_run("--lang-spec")[0])
    got = d.pop("content_hash")
    blob = json.dumps(d, ensure_ascii=False, sort_keys=True)
    want = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]
    assert got == want, f"content_hash 对不上：{got} vs {want}"


@_need_rust
def test_独立判据_ai_card关键段():
    r = _rust_run("--ai-card")
    assert r[2] == 0 and r[1] == "", (r[2], r[1][:200])
    out = r[0]
    assert out.startswith("# 基石（jishi）语言卡 v0.4.1（"), out[:60]
    for seg in ["## 关键字（全部）", "## 内建函数", "## 标准库（先 `导入 模块名`，再用 `模块.函数(参数)`；",
                "## 对象方法", "## 运算符", "## 语法速览", "## 惯用法示例",
                "## 常见错误对照（写中文，别写英文）", "## 报错怎么读、怎么查（M56）"]:
        assert seg in out, f"语言卡缺了「{seg}」"
    assert "- `打印`：输出内容到屏幕" in out
    # M116：标准库段从「只列函数名」变成「模块标题 + 每个函数带签名」。
    # 这条**独立判据**（不看 Python 侧任何东西）要跟着改口径 —— 改完这里再看 diff。
    assert "### `数学`" in out
    assert "- `开方(x)`" in out
    # M154：对象方法**带一句话说明**了（只给「光看名字猜不出」的那些）——
    # `追加（在末尾加一个）` 就是新的形状；这一段同样是**独立判据**，
    # 改口径就得跟着改，别让它在 Rust 侧悄悄漂。
    assert "- 列表：追加（在末尾加一个）、插入（按位置插）、" in out
    # M154：坑段（全量卡带）。五条里最要紧的两条各钉一句。
    assert "## 容易踩的坑" in out
    assert "关键字不能当名字" in out
    # 模板自带的收尾换行 + `print` 那次换行 → 末尾是两个 `\n`（与 Python 侧同）。
    assert out.endswith("（含码、行列、修法建议）。\n\n"), repr(out[-40:])


@_need_rust
def test_独立判据_没有PATH也能跑():
    """清空环境也要能出元数据 —— 全靠二进制自己，不 shell out。"""
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")} \
        if os.name == "nt" else {}
    r = subprocess.run([str(_rust()), "--lang-spec"], capture_output=True,
                       input=b"", env=env, cwd=str(ROOT))
    assert r.returncode == 0
    d = json.loads(r.stdout.decode("utf-8"))
    assert d["version"] and d["exceptions"] == _EXCEPTIONS
