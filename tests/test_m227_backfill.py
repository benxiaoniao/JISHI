# -*- coding: utf-8 -*-
"""M227：Node 退役后的「功能回填核查」—— 用一份**快照**证明能力一格没少。

## 为什么要有这条

「删了 16.6k 行」听着像减法，但用户对这次退役的硬要求是「**千万别影响到语言本身
的功能**」。光说「测试全绿」不够：测试可能恰好没覆盖到被删掉的那一块。

所以做法是**退役前后各拍一张照**：

1. 退役**之前**，从 `oracle/node/` 跑一次 `--dump-stdlib`，把「Node 当年暴露的
   模块 × 函数」固化成 `tests/data/node_stdlib_snapshot.json`（纯数据）；
2. 退役**之后**，拿它与今天的 `jishi --dump-stdlib` 逐模块逐函数对账。

两边都是 **52 模块 / 601 函数** —— 这就是「一格没少」的硬证据。

📌 **M229 起这条判据多了一件事**：新加的函数必须**在这里签字**（`新增` 那张表）。
这样它同时管两头 —— 「一格没少」和「没悄悄多出来」。

⚠️ 快照是**纯数据**，判据只读它（不依赖 git 历史、不依赖 node）—— 符合
AGENTS 的红线「判据只许依赖被 git 跟踪的文件」。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RUST = ROOT / "rust" / "target" / "release" / (
    "jishi-rs.exe" if __import__("os").name == "nt" else "jishi-rs")
快照 = ROOT / "tests" / "data" / "node_stdlib_snapshot.json"


def _今天() -> dict[str, list[str]]:
    """今天的标准库清单（`jishi-rs --dump-stdlib`）。"""
    r = subprocess.run([str(RUST), "--dump-stdlib"], capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[:400]
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def 今天() -> dict[str, list[str]]:
    if not RUST.is_file():
        pytest.skip("没编 jishi-rs（先 cargo build --release）")
    return _今天()


def test_Node快照里的模块一个不少(今天):
    """Node 当年有的**模块**，今天一个都不许少。"""
    旧 = json.loads(快照.read_text(encoding="utf-8"))
    缺 = [m for m in 旧 if m not in 今天]
    assert not 缺, f"这些模块随 Node 一起消失了：{缺}"


def test_Node快照里的函数一个不少(今天):
    """逐模块逐函数对账 —— 这条是「功能回填」的主判据。"""
    旧 = json.loads(快照.read_text(encoding="utf-8"))
    缺: dict[str, list[str]] = {}
    for 模块, 函数们 in 旧.items():
        少 = [f for f in 函数们 if f not in 今天.get(模块, [])]
        if 少:
            缺[模块] = 少
    assert not 缺, f"这些函数在 Node 退役后没了落点：{缺}"


#: Node 退役**之后**新增的函数 —— 加一个就要在这里签个字。
#:
#: ⚠️ 为什么要有这张表：`test_Node快照里的函数一个不少` 只管「不许少」，
#: 少了会红；但「悄悄多出来一个谁也不知道的函数」它管不着。加了这张表，
#: 函数数才是**可解释的**（今天的 = Node 时代 + 这里登记的）。
新增: dict[str, list[str]] = {
    # M229：桌面营造要的「Qt 式控页」
    "浏览器": ["有元素", "取们", "取属性", "设属性", "焦点"],
    "窗口": ["送宿主"],
    # M230：LSP / DAP 的字节级读；M278 补 stderr 那一条
    "进程": ["读块", "读可用", "读错误块"],
    # M232：串口（Windows 裸 Win32）
    "串口": ["列出", "打开"],
    # M233：路径上的文件监视（三平台原生 API）
    "路径": ["监视", "等事件", "停止监视"],
    # M236：`外部`（LoadLibrary/GetProcAddress 与 dlopen/dlsym）
    "外部": ["加载", "调用", "释放", "分配", "写整数", "读整数", "释放块"],
    # M237：`包`（运行期加载本地包；本轮 Python 侧可用）
    # M237：`加载`；M249 补 `列出` / `安装`（语言级包管理，只认本地来源）
    "包": ["加载", "列出", "安装"],
    # M246：`中文`（中文数字互转 + 金额大写；纯 .jsh 实现，四个执行器共用）
    "中文": ["中文数字", "读中文数字", "金额大写"],
    # M269：内存侧两件 —— 压缩不落文件、表格从行列表造（都省掉一次文件往返）
    "压缩": ["压缩字节", "解压字节"],
    "表格": ["从行列表"],
    # M281：文档站 —— Markdown 转 HTML（IDE 为这件事自己写了 90 行）
    "站点": ["从Markdown"],
    # M291：`字节` —— 打包 / 解包整数与小数 + 可变缓冲（替掉 O(n²) 的 `块 = 块 + …`）
    # M292：查找 / 包含 / 拆分 / 替换（二进制分帧不转文本）
    "字节": ["连接", "整数", "无符号整数", "读整数", "读无符号整数",
             "小数", "读小数", "查找", "包含", "拆分", "替换", "缓冲"],
    # M298：`图像` —— 值类型 + PNG 读写 + 缩放 / 灰度 / 二值（命令行可用）
    "图像": ["读", "写", "到字节", "新建", "从字节", "宽", "高", "通道",
             "取像素", "像素字节", "下采样", "放大", "灰度", "二值",
             # M302：图像处理原语
             "卷积", "腐蚀", "膨胀", "开", "闭", "连通域", "孔洞数", "投影", "细化"],
    # M299：`字体` —— TrueType glyf 解析 + 光栅化（CFF 明确报错，M300 再做）
    "字体": ["打开", "度量", "包含", "字形前进", "栅格化"],
    # M301：`张量` —— 引用语义的数值容器 + 原生矩阵乘 + 自带 PRNG
    "张量": ["新建", "从列表", "到列表", "形状", "元素数", "复制", "取", "置",
             "加", "减", "乘", "除", "开方", "加自", "减自", "矩阵乘", "归约", "激活",
             "随机", "洗牌", "切片"],
    # M303：`训练` —— 层（全连接/卷积/池化/展平/丢弃/激活）+ 前向 + 交叉熵 + 优化器
    "训练": ["全连接", "卷积", "池化", "展平", "丢弃", "激活", "序列",
             "前向", "交叉熵", "参数", "优化器", "更新",
             # M304：反向 / 训练循环 / 评估 / 权重存取（字节打包）
             "梯度", "编译", "跑", "评估", "存", "载"],
    # M304：`加密.摘要字节` —— 原始字节的 sha256（`训练.存/载` 校验模型文件用）
    "加密": ["摘要字节"],
    # M306：`宿主`（宿主后端契约 / 平台能力表）
    "宿主": ["接入", "能力"],
    # M306：`资源`（读文本 / 读字节）；M309：资源根 / 分包 / 解析
    "资源": ["读文本", "读字节", "设根", "设分包", "解析"],
    # M306：`系统.当("错误", 函数)`；M310：系统.平台 / 出口 / 进口
    "系统": ["当", "平台", "出口", "进口"],
    # M307：`操控` 触摸层（区域 / 手势 / 当按下 / 触摸点 / 震动 / 文本输入）
    "操控": ["区域", "手势", "当按下", "触摸点", "震动", "文本输入"],
    # M308：`图形` 显示适配（视图 / 镜头 / 层次 / 贴图 / 裁剪 / 锚点 / 帧率）
    "图形": ["视图", "设镜头", "镜头", "镜头跟随", "层次", "世界到屏幕", "屏幕到世界",
             "贴图", "裁剪", "居中", "右缘", "分栏", "设帧率"],
    # M309：声音后端 / 错误；存档配额 / 导出导入 / 外部写入 / 错误 / 设后端
    "声音": ["设后端", "错误"],
    "存档": ["配额", "导出", "导入", "当", "错误", "设后端"],
    # M310：平台能力桥（有 / 能力 / 调用 / 绑定 / 贴共享）
    "平台": ["有", "能力", "调用", "绑定", "贴共享"],
}


def test_总数与三处口径一致(今天):
    """52 模块 / 601 + 登记的新增 函数 —— 与 `lang-spec` 和 Python 侧三处对得上。

    ⚠️ 数字**写死**是有意的：退役不该改能力表，改了就得有人在这里签字。
    """
    旧 = json.loads(快照.read_text(encoding="utf-8"))
    #: Node 时代**没有**的模块 —— 同样是「在 `新增` 里签字」：键不在快照里就算新模块。
    #: M232 的 `串口` 是第一个（Node 时代当然没有串口能力）。
    新增模块 = set(新增) - set(旧)
    assert len(今天) == 52 + len(新增模块), (
        f"模块数变了：{len(今天)}（应为 {52 + len(新增模块)}；"
        f"加了模块就往 `新增` 里登记一笔）")
    应得 = 601 + sum(len(v) for v in 新增.values())
    assert sum(len(v) for v in 今天.values()) == 应得, \
        f"函数数变了：{sum(len(v) for v in 今天.values())}（应为 {应得}；" \
        f"加了函数就往 `新增` 里登记一笔）"
    # 模块集合 = Node 时代的 ∪ 登记过的新模块（**多一个少一个都红**）
    assert set(今天) == set(旧) | 新增模块, (
        f"模块集合与「Node 时代 + 登记的新模块」对不上：\n"
        f"  多出来的：{sorted(set(今天) - set(旧) - 新增模块)}\n"
        f"  少了　　：{sorted(set(旧) - set(今天))}")
    # 新模块的函数必须**逐字**等于台账（多一个少一个都红）
    for 模块 in 新增模块:
        assert sorted(今天[模块]) == sorted(新增[模块]), (
            f"新模块 `{模块}` 的函数与台账对不上：\n"
            f"  今天：{sorted(今天[模块])}\n  台账：{sorted(新增[模块])}")
    # 每个模块 = Node 时代的函数 ∪ 该模块登记的新增（**多一个少一个都红**）
    for 模块 in 旧:
        该新增 = set(新增.get(模块, []))
        assert sorted(今天[模块]) == sorted(set(旧[模块]) | 该新增), \
            f"`{模块}` 的函数与「Node 时代 + 登记的新增」对不上：\n" \
            f"  多出来的：{sorted(set(今天[模块]) - set(旧[模块]) - 该新增)}\n" \
            f"  少了　　：{sorted(set(旧[模块]) - set(今天[模块]))}"


def test_Python侧也还在():
    """Python 是判据基准：它的 `__all__` 不许因为删 Node 而缩水。

    ⚠️ 只看**函数名**（`def` 与 `__all__`），不跑代码 —— 这是静态对账。
    """
    import importlib

    旧 = json.loads(快照.read_text(encoding="utf-8"))
    缺: dict[str, list[str]] = {}
    for 模块, 函数们 in 旧.items():
        try:
            m = importlib.import_module(f"oracle.jishi.stdlib.{模块}")
        except ImportError:
            continue                       # 内嵌库（`数据库`）在 stdlib-jishi，另算
        有 = set(getattr(m, "__all__", [])) | {
            n for n in dir(m) if not n.startswith("_") and callable(getattr(m, n, None))
        }
        少 = [f for f in 函数们 if f not in 有]
        if 少:
            缺[模块] = 少
    assert not 缺, f"Python 侧缺了这些（Node 走之前是有的）：{缺}"


def test_Node走得最深的三块都有正式实现():
    """`进程` / `网络.获取流` / `HTTP服务端.启动非阻塞` —— Node 侧是三套 Worker 才撑住的，
    退役后必须由 Rust 与 Python 双双接住（不然就是「功能真丢了」）。"""
    # ⚠️ 模块不都在 `stdlib/` 下：`网络` 的主体在 `rust/src/http.rs`（`stdlib` 那里只有壳）
    rs = "\n".join(p.read_text(encoding="utf-8")
                   for p in (ROOT / "rust" / "src").rglob("*.rs"))
    # 📌 `进程.读块`（字节级读）是 M230 才加的 —— 这里只钉**退役时已经有的**
    for 名 in ("启动", "读行", "读错误行", "等待", "终止", "退出码",
               "启动非阻塞", "获取流", "SSE"):
        assert f'"{名}" =>' in rs, f"Rust 侧缺 `{名}`"

    py = (ROOT / "oracle" / "jishi" / "stdlib")
    for 文件, 名们 in (
        ("进程.py", ("读行", "写行", "在运行", "终止", "等待", "退出码")),
        ("网络.py", ("获取流", "SSE")),
        ("HTTP服务端.py", ("启动非阻塞", "处理一轮")),
    ):
        文 = (py / 文件).read_text(encoding="utf-8")
        for 名 in 名们:
            assert f"def {名}(" in 文 or f'"{名}"' in 文, f"Python 侧 `{文件}` 缺 `{名}`"
