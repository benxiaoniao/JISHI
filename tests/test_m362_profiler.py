# -*- coding: utf-8 -*-
"""M362 · `jishi 剖析`：热点 / 去优化 / 内联缓存 / 分配 / 内联决策 的可观测工具。

判据照 `docs/路径图-0.4.2.md` §27.7 与 D219：
- `jishi 剖析 <入口.jsh>` / `jishi --剖析 …` 输出文本摘要，`--json` 输出可解析 JSON，
  `--输出 <文件>` 写文件（否则写 stderr）；`stdout` 与退出码保持程序原样；
- 报告字段：函数热点（自身/含子耗时估计、调用、指令）、热点行 Top、指令 Top、
  内联缓存命中、去优化次数/原因/行列、分配七类计数、内联决策、反馈档案摘要；
- 默认关闭（不传 `剖析`/`--剖析` 时 stderr 为空，不影响程序输出）；
- 开关校验（`--间隔` 正整数、`--输出` 有值、裸 `剖析` 给用法退 2）；
- Tier 2 守卫失败去优化：原因与源行列（经 M361 状态表定位）；旧 JIT 内联决策；
- `JISHI_FEEDBACK_IN` 复用 M352/M360 `.jip` 档案：报告出现「反馈档案」摘要，
  坏档案一行警告、按无档案处理、退出码不变；
- 文档同步（工具链 / D219 / 路径图 / 执行架构 / CHANGELOG / README / AGENTS）；
- 采集开销有界（解释器 + `--间隔 128` ≤ 2× 无剖面的同脚本；真实耗时 ⇒ 计时节）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from conftest import rust_exe_path  # noqa: E402

EXE = rust_exe_path()
无宿主 = pytest.mark.skipif(not EXE.is_file(), reason="没有 Rust 宿主（先 cargo build --release）")

清环境 = (
    "JISHI_NO_AOT", "JISHI_NO_TIER1", "JISHI_TIER1_THRESHOLD", "JISHI_NO_TIER2",
    "JISHI_TIER2_THRESHOLD", "JISHI_NO_OLD_JIT", "JISHI_FORCE_DEOPT", "JISHI_JIT",
    "JISHI_JIT_DEBUG", "JISHI_NO_GUI", "JISHI_IR", "JISHI_FEEDBACK", "JISHI_FEEDBACK_OUT",
    "JISHI_FEEDBACK_IN", "JISHI_TEST_PANIC", "JISHI_TEST_SIGNAL", "JISHI_CRASH_LOG",
    "JISHI_HOME", "JISHI_JIT_DUMP", "JISHI_JIT_DUMP_ARM",
)


def _env(extra: dict | None = None, tmp: Path | None = None) -> dict:
    e = dict(os.environ)
    for k in 清环境:
        e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    if tmp is not None:
        e["JISHI_CRASH_LOG"] = str(tmp / "crash.log")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list[str], cwd: Path, extra: dict | None = None, timeout: int = 120):
    r = subprocess.run([str(EXE), *args], cwd=str(cwd), env=_env(extra, cwd),
                       capture_output=True, timeout=timeout, input=b"")
    return r.returncode, r.stdout, r.stderr


def _写(tmp: Path, 名: str, 源: str) -> Path:
    p = tmp / 名
    p.write_text(源, encoding="utf-8", newline="\n")
    return p


SMOKE = """函数 内层(x)：
    令 和 = 0
    令 i = 0
    当 i < 40：
        令 盒 = [i, i + 1]
        和 = 和 + 盒[0] + x
        i = i + 1
    返回 和
函数 外层(n)：
    令 总 = 0
    令 k = 0
    当 k < n：
        总 = 总 + 内层(k)
        k = k + 1
    返回 总
类 盒类：
    函数 初始化(自己, v)：
        自己.v = v
    函数 取(自己)：
        返回 自己.v
令 h = 盒类(7)
令 d = {"a": 1, "b": 2}
令 l = [1, 2]
遍历 i 在 范围(80)：
    l.追加(d.获取("a", 0) + h.取())
打印(外层(30), 长度(l))
"""

INLINE = """函数 小(x)：
    返回 x + 1
令 s = 0
令 i = 0
当 i < 200：
    s = s + 小(i)
    i = i + 1
打印(s)
"""

DEOPT = """函数 加(x)：
    令 s = 0
    令 i = 0
    当 i < x：
        s = s + i
        i = i + 1
    返回 s
令 总 = 0
遍历 k 在 范围(4)：
    令 x = 30
    如果 k == 3：
        x = "甲"
    总 = 总 + 加(x)
打印(总)
"""


# ---------------------------------------------------------------------------
# 一、文本 / JSON 报告与「不改被测程序」
# ---------------------------------------------------------------------------

@无宿主
def test_剖析文本报告_字段齐且不改输出(tmp_path: Path):
    脚本 = _写(tmp_path, "冒烟.jsh", SMOKE)
    rc0, out0, err0 = _跑([str(脚本), "--不用jit"], tmp_path)
    assert rc0 == 0 and out0 == b"40800 82\n" and err0 == b"", (rc0, out0, err0)

    rc1, out1, err1 = _跑(["剖析", str(脚本), "--不用jit"], tmp_path)
    assert rc1 == rc0 and out1 == out0, "剖析模式改了 stdout 或退出码"
    文 = err1.decode("utf-8", "replace")
    for 词 in (
        "== 基石剖析报告（jishi-profiler v1）==",
        "脚本:",
        "墙钟:",
        "内联缓存:",
        "反馈档案:",
        "函数热点",
        "热点行 Top:",
        "指令 Top:",
        "去优化:",
        "分配:",
        "内联决策:",
        "说明:",
    ):
        assert 词 in 文, f"文本报告缺「{词}」：\n{文[:800]}"
    assert "内层" in 文 and "采样间隔: 128" in 文, 文[:600]

    # `--剖析` 前导旗标形态与 `剖析` 子命令同口径
    rc2, out2, err2 = _跑(["--剖析", str(脚本), "--不用jit"], tmp_path)
    assert rc2 == rc0 and out2 == out0, "`--剖析` 改了 stdout / 退出码"
    assert "== 基石剖析报告" in err2.decode("utf-8", "replace")


@无宿主
def test_剖析JSON可解析_字段与口径(tmp_path: Path):
    脚本 = _写(tmp_path, "冒烟.jsh", SMOKE)
    rc0, out0, _ = _跑([str(脚本), "--不用jit"], tmp_path)
    报 = tmp_path / "报.json"
    rc, out, err = _跑(
        ["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报), "--间隔", "16"],
        tmp_path,
    )
    assert rc == 0 and out == out0 and err == b"", (rc, out, err)
    d = json.loads(报.read_text(encoding="utf-8"))
    assert d["格式"] == "jishi-profiler" and d["版本"] == 1
    assert d["脚本"].endswith("冒烟.jsh") and d["采样间隔"] == 16
    assert d["总指令数"] > 1000 and d["调用总次数"] >= 111 and d["最大帧深"] >= 2
    # 函数热点：字段齐、排序按自耗时降序、指令占比合计 ≈ 1
    热点 = d["函数热点"]
    assert 热点 and any(f["函数"] == "内层" for f in 热点), 热点[:3]
    # 自耗时是采样估计（短脚本/JIT 边界下模块帧可能与内层在噪声内互换）——
    # 「谁是热点」用确定的指令数判，排序契约只断言自耗时单调不增。
    assert max(热点, key=lambda f: f["自身指令数"])["函数"] == "内层", 热点[:3]
    for f in 热点:
        for k in ("函数", "调用次数", "自身指令数", "指令占比", "自耗时ms",
                  "自耗时占比", "含子耗时ms", "含子耗时占比", "采样数"):
            assert k in f, (k, f)
    assert abs(sum(f["指令占比"] for f in 热点) - 1.0) < 1e-3
    assert [f["自耗时ms"] for f in 热点] == sorted(
        [f["自耗时ms"] for f in 热点], reverse=True
    )
    assert d["热点行"] and all(x["占比"] > 0 for x in d["热点行"])
    assert d["热点行"][0]["函数"] == "内层" and d["热点行"][0]["行"] == 6, d["热点行"][0]
    assert sum(d["指令"].values()) == d["总指令数"], "指令直方图与总指令数不一致"
    assert d["指令"]["LOAD_FAST"] > d["指令"]["CALL"]
    assert set(d["去优化"]) == {"总次数", "明细"} and d["去优化"]["总次数"] == 0
    assert set(d["分配"]) == {"列表", "字典", "集合", "单元", "闭包", "实例", "记录"}
    assert set(d["内联缓存"]) == {"命中", "未命中", "命中率"}
    assert d["反馈档案"] is None and d["内联决策"] == []

    # `--json` 不带 `--输出` ⇒ 报告（JSON）走 stderr，stdout 仍是程序原样
    rc3, out3, err3 = _跑(["剖析", str(脚本), "--不用jit", "--json"], tmp_path)
    assert rc3 == 0 and out3 == out0, (rc3, out3)
    d2 = json.loads(err3.decode("utf-8"))
    assert d2["格式"] == "jishi-profiler" and d2["总指令数"] == d["总指令数"]


@无宿主
def test_内联缓存与分配计数(tmp_path: Path):
    脚本 = _写(tmp_path, "冒烟.jsh", SMOKE)
    报 = tmp_path / "报.json"
    rc, _, err = _跑(["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报)], tmp_path)
    assert rc == 0 and err == b""
    d = json.loads(报.read_text(encoding="utf-8"))
    ic = d["内联缓存"]
    assert ic["命中"] > 0 and ic["未命中"] >= 1, ic
    assert abs(ic["命中率"] - ic["命中"] / (ic["命中"] + ic["未命中"])) < 1e-3
    a = d["分配"]
    assert a["列表"] >= 1200 and a["字典"] == 1 and a["实例"] == 1 and a["闭包"] >= 1, a
    assert a["记录"] == 0 and a["集合"] == 0 and a["单元"] == 0, a


@无宿主
def test_剖析不改退出码_错误脚本仍写报告(tmp_path: Path):
    脚本 = _写(tmp_path, "错.jsh", '打印("前")\n令 a = [1, 2]\n打印(a[5])\n')
    rc0, out0, err0 = _跑([str(脚本), "--不用jit"], tmp_path)
    assert rc0 != 0 and out0 == "前\n".encode("utf-8") and b"E20" in err0, (rc0, out0, err0)
    报 = tmp_path / "错.json"
    rc1, out1, err1 = _跑(
        ["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报)], tmp_path
    )
    assert rc1 == rc0 and out1 == out0, (rc1, rc0, out1, out0)
    assert err1 == err0, "剖析模式改了错误输出"
    d = json.loads(报.read_text(encoding="utf-8"))
    assert d["总指令数"] > 0 and d["去优化"]["总次数"] == 0


# ---------------------------------------------------------------------------
# 二、去优化 / 内联决策
# ---------------------------------------------------------------------------

@无宿主
def test_Tier2守卫失败去优化_原因与源行列(tmp_path: Path):
    脚本 = _写(tmp_path, "退.jsh", DEOPT)
    环 = {"JISHI_NO_OLD_JIT": "1", "JISHI_TIER1_THRESHOLD": "99999999",
          "JISHI_TIER2_THRESHOLD": "2"}
    报 = tmp_path / "退.json"
    rc, out, _ = _跑(
        ["剖析", str(脚本), "--json", "--输出", str(报)], tmp_path, 环
    )
    assert rc != 0, (rc, out)
    d = json.loads(报.read_text(encoding="utf-8"))
    去 = d["去优化"]
    assert 去["总次数"] >= 1, 去
    明 = [x for x in 去["明细"] if x["函数"] == "加"]
    assert 明, 去
    assert 明[0]["原因"] == "入参类型", 明
    assert 明[0]["行"] == 4 and 明[0]["列"] is not None and 明[0]["列"] >= 1, 明
    assert 明[0]["次数"] >= 1

    # 文本报告里同样列出原因与行列
    报文 = tmp_path / "退.txt"
    rc2, _, _ = _跑(["剖析", str(脚本), "--输出", str(报文)], tmp_path, 环)
    assert rc2 != 0
    文 = 报文.read_text(encoding="utf-8")
    assert "去优化: 共 " in 文 and "入参类型" in 文 and "行=4" in 文, 文[:800]


@无宿主
def test_旧JIT内联决策记录(tmp_path: Path):
    脚本 = _写(tmp_path, "内联.jsh", INLINE)
    rc0, out0, _ = _跑([str(脚本)], tmp_path)
    assert rc0 == 0 and out0 == b"20100\n", (rc0, out0)
    报 = tmp_path / "内联.json"
    rc, out, err = _跑(["剖析", str(脚本), "--json", "--输出", str(报)], tmp_path)
    assert rc == 0 and out == out0 and err == b"", (rc, out, err)
    d = json.loads(报.read_text(encoding="utf-8"))
    决 = d["内联决策"]
    assert 决, "旧 JIT 编译循环后应有内联决策记录"
    项 = [x for x in 决 if x["被调"] == "小" and x["决定"] == "内联"]
    assert 项, 决
    assert "小函数" in 项[0]["说明"] and 项[0]["次数"] >= 1, 项
    # JIT 接管的循环不再逐条解释 ⇒ 解释器指令数明显少于 --不用jit
    报2 = tmp_path / "内联2.json"
    rc2, _, _ = _跑(["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报2)], tmp_path)
    d2 = json.loads(报2.read_text(encoding="utf-8"))
    assert d2["总指令数"] > d["总指令数"] * 2, (d["总指令数"], d2["总指令数"])
    assert d2["总指令数"] > 2000


# ---------------------------------------------------------------------------
# 三、开关与参数校验
# ---------------------------------------------------------------------------

@无宿主
def test_开关_默认关与间隔与参数校验(tmp_path: Path):
    脚本 = _写(tmp_path, "冒烟.jsh", SMOKE)
    # 默认关：不传剖析开关时 stderr 必须为空（不能默默打报告）
    rc, out, err = _跑([str(脚本), "--不用jit"], tmp_path)
    assert rc == 0 and out == b"40800 82\n" and err == b""

    # 间隔越小采样数越多
    报小 = tmp_path / "小.json"
    报大 = tmp_path / "大.json"
    rc1, _, _ = _跑(["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报小),
                     "--间隔", "1"], tmp_path)
    rc2, _, _ = _跑(["剖析", str(脚本), "--不用jit", "--json", "--输出", str(报大),
                     "--间隔", "1000000"], tmp_path)
    assert rc1 == 0 and rc2 == 0
    d小 = json.loads(报小.read_text(encoding="utf-8"))
    d大 = json.loads(报大.read_text(encoding="utf-8"))
    assert d小["采样间隔"] == 1 and d大["采样间隔"] == 1000000
    采小 = sum(f["采样数"] for f in d小["函数热点"])
    采大 = sum(f["采样数"] for f in d大["函数热点"])
    assert 采小 >= d小["总指令数"] - 1 and 采大 <= 2, (采小, 采大)

    # 非法 / 缺值参数：退 2 + 中文提示，不跑脚本
    for 参数, 关键词 in (
        (["剖析", str(脚本), "--间隔", "0"], "正整数"),
        (["剖析", str(脚本), "--间隔"], "正整数"),
        (["剖析", str(脚本), "--输出"], "路径"),
        (["剖析"], "用法"),
    ):
        rc3, out3, err3 = _跑(参数, tmp_path)
        assert rc3 == 2, (参数, rc3, err3)
        assert 关键词.encode("utf-8") in err3, (参数, err3)
        assert out3 == b"", (参数, out3)


# ---------------------------------------------------------------------------
# 四、与 M352/M360 `.jip` 档案同源复用
# ---------------------------------------------------------------------------

@无宿主
def test_反馈档案同源_剖析报告带档案摘要(tmp_path: Path):
    脚本 = _写(tmp_path, "内联.jsh", INLINE)
    jip = tmp_path / "内联.jip"
    rc, out, err = _跑([str(脚本)], tmp_path, {"JISHI_FEEDBACK_OUT": str(jip)})
    assert rc == 0 and out == b"20100\n" and jip.is_file(), (rc, out, err)

    报 = tmp_path / "带档.json"
    rc1, out1, err1 = _跑(
        ["剖析", str(脚本), "--json", "--输出", str(报)],
        tmp_path,
        {"JISHI_FEEDBACK_IN": str(jip)},
    )
    assert rc1 == 0 and out1 == out and err1 == b"", (rc1, out1, err1)
    d = json.loads(报.read_text(encoding="utf-8"))
    档 = d["反馈档案"]
    assert isinstance(档, dict), d.get("反馈档案")
    assert 档["模块数"] == 1 and 档["站点数"] >= 10, 档
    assert 档["类型站"] >= 8 and 档["调用站"] >= 1 and 档["单态调用"] >= 1, 档
    assert 档["截断"] is False

    # 文本报告也带摘要行
    rc2, _, err2 = _跑(["剖析", str(脚本), "--不用jit"], tmp_path, {"JISHI_FEEDBACK_IN": str(jip)})
    assert rc2 == 0
    文 = err2.decode("utf-8", "replace")
    assert "反馈档案: 站点 " in 文 and "type " in 文 and "单态" in 文, 文[:600]

    # 坏档案：一行警告 + 按无档案处理，退出码与输出不变
    坏 = tmp_path / "坏.jip"
    坏.write_text("不是档案", encoding="utf-8")
    报坏 = tmp_path / "坏.json"
    rc3, out3, err3 = _跑(
        ["剖析", str(脚本), "--json", "--输出", str(报坏)],
        tmp_path,
        {"JISHI_FEEDBACK_IN": str(坏)},
    )
    assert rc3 == 0 and out3 == out
    assert "反馈档案不可用" in err3.decode("utf-8", "replace"), err3
    d3 = json.loads(报坏.read_text(encoding="utf-8"))
    assert d3["反馈档案"] is None


# ---------------------------------------------------------------------------
# 五、文档同步
# ---------------------------------------------------------------------------

@无宿主
def test_文档同步():
    tl = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    for 词 in ("M362", "jishi 剖析", "采样间隔", "去优化", "反馈档案", "--输出", "--间隔"):
        assert 词 in tl, f"docs/工具链.md 缺：{词}"
    dd = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "## D219 · M362" in dd
    d219 = dd.split("## D219 · M362", 1)[1]
    for 词 in ("profiler.rs", "test_m362_profiler.py", "--剖析", "采样", "去优化",
               "内联缓存", "分配", "反馈档案", "开销"):
        assert 词 in d219, f"D219 缺：{词}"
    plan = (ROOT / "docs" / "路径图-0.4.2.md").read_text(encoding="utf-8")
    assert "M362 ✅ 已交付" in plan or "M362 已交付" in plan
    assert "下一站 **M363**" in plan
    assert "#### 27.7 M362" in plan
    a = (ROOT / "docs" / "执行架构.md").read_text(encoding="utf-8")
    assert "M362 已落地" in a and "jishi 剖析" in a and "profiler" in a
    c = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    未发布 = c.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M362" in 未发布 and "jishi 剖析" in 未发布 and "test_m362_profiler.py" in 未发布
    r = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "D219" in r and "M362" in r
    ag = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "M362 ✅" in ag or "M362 ✅ 已交付" in ag


# ---------------------------------------------------------------------------
# 六、采集开销有界（真实等待 ⇒ 计时节）
# ---------------------------------------------------------------------------

@无宿主
@pytest.mark.计时
def test_剖析开销有界_解释器间隔128不超2倍(tmp_path: Path):
    脚本 = _写(
        tmp_path,
        "热.jsh",
        "函数 算(n)：\n    令 s = 0\n    令 i = 0\n    当 i < n：\n"
        "        s = s + i\n        i = i + 1\n    返回 s\n"
        "令 t = 0\n遍历 k 在 范围(10)：\n    t = t + 算(50000)\n打印(t)\n",
    )
    报 = tmp_path / "热.txt"

    def 计时(args: list[str]) -> float:
        最好 = 9e9
        for _ in range(3):
            t0 = time.perf_counter()
            rc, out, _ = _跑(args, tmp_path)
            dt = time.perf_counter() - t0
            assert rc == 0 and out == b"12499750000\n", (rc, out)
            最好 = min(最好, dt)
        return 最好

    基 = 计时([str(脚本), "--不用jit"])
    带 = 计时(["剖析", str(脚本), "--不用jit", "--输出", str(报), "--间隔", "128"])
    assert 报.is_file() and "函数热点" in 报.read_text(encoding="utf-8")
    assert 带 <= 基 * 2.0, f"剖析开销过大：无剖面 {基:.3f}s，带剖面 {带:.3f}s（{带 / 基:.2f}×）"
