# -*- coding: utf-8 -*-
"""M326 · 工具自举②：`tools/对拍.jsh`（三执行器对拍 + 引擎行为快照，基石写）。

## 这一站做了什么（D182）

`tools/对拍.jsh` 把 `tools/check_engines.py` 与 `tools/引擎快照.py` 的**核心循环**
用基石重写：

- 收集语料（来源顺序、包自带测试排除、`examples/desktop/` 排除与基准同序）；
- 按 `tools/对拍名单.json`（= `check_engines.EXEMPT` / `HOST_KNOWN_GAPS`，判据逐项核对）
  分流豁免 → 分块并行起子进程（`系统.并行执行`）→ 逐字比 stdout / 报错文本；
- 摘要、命中登记、豁免清单、失败清单与 `check_engines.py` **逐字一致**；
- `--出 <目录>` / `--对拍 <旧> <新>` 对应 `引擎快照.py` 的两个模式，产物同形；
- 包里只有 `tools/对拍_子进程.py` 一层薄适配（复用 `check_engines._run` /
  `_run_rust_vm`，在私有 cwd 里跑 Python 执行器；判定/豁免/汇总都在 `.jsh`）。

## 判据

1. **同结论**：全量跑 `check_engines.py` 与 `对拍.jsh`（M382 新口径：Rust VM vs Rust 树遍历），
   归一换行后 stdout 逐字相同、退出码 0；语料 228 / 对拍 225 / 豁免 3 / 不一致 0 /
   命中树遍历已知缺口 0 条；`--含自举` 再加自举列（命中自举缺口 6 条）；
2. **墙钟不慢于 Python 版**（同机、同并发条件、3 轮取最小；`计时` 串行节，只在
   Rust 发行宿主上判 —— 与 `test_m293` 同规矩）；
3. **两宿主同结论**（Rust 发行宿主 + Python 树遍历宿主，含已知缺口与豁免样本）；
4. **快照模式**：`--出` 的 `语料快照.json` / `语料摘要.txt` 与 `引擎快照.py` 的口径
   逐字节相同；`--对拍` 的报告与退出码同基准（新增/删除/行为不同/超时记录）。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from conftest import rust_exe_path                            # noqa: E402
import check_engines as CE                                    # noqa: E402

RUST = rust_exe_path()
对拍JSH = ROOT / "tools" / "对拍.jsh"
对拍PY = ROOT / "tools" / "check_engines.py"
快照PY = ROOT / "tools" / "引擎快照.py"
名单JSON = ROOT / "tools" / "对拍名单.json"

#: 小样本（两宿主同结论/参数/快照用；含普通、报错、已知缺口、豁免各一）
样本 = [
    "tests/cases/01_算术.jsh",
    "tests/error_cases/13_从python导入.jsh",
    "tests/cases/32_标准库_M113.jsh",
    "examples/tutorial/13_HTTP服务.jsh",      # 豁免（服务端示例，不会被起进程）
]


def _环境() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["JISHI_NO_GUI"] = "1"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _归一(文: str) -> str:
    return 文.replace("\r\n", "\n")


def _基石前缀() -> list[str]:
    """优先 Rust 发行宿主；没构建就退回 Python 树遍历宿主（结论一样）。"""
    if RUST.is_file():
        return [str(RUST)]
    return [sys.executable, "-m", "oracle.jishi.cli"]


def _跑(命令: list[str], 超时: int = 600, cwd: Path = ROOT):
    t0 = time.monotonic()
    r = subprocess.run([str(x) for x in 命令], cwd=str(cwd), env=_环境(),
                       capture_output=True, input=b"", timeout=超时)
    return {
        "rc": r.returncode,
        "out": r.stdout.decode("utf-8", "replace"),
        "err": r.stderr.decode("utf-8", "replace"),
        "秒": time.monotonic() - t0,
    }


def _对拍(参: list[str]) -> dict:
    return _跑(_基石前缀() + [str(对拍JSH), "--python", sys.executable, *参])


_全量缓存: dict = {}


def _全量一次() -> dict:
    """全量跑两版各一次（结果与耗时缓存；`计时` 判据复用第一轮）。

    ⚠️ 保持**顺序、原参数**（`对拍.jsh` 默认路数）：`test_墙钟不慢于Python版` 拿
    这里的「秒」和后面两轮比 —— 不能并发跑、也不能改路数，否则计时口径不再是
    「同机同并发条件」。M345 给并行节的对拍断言单独加只读产物缓存（见下）。
    """
    if not _全量缓存:
        _全量缓存["py"] = _跑([sys.executable, str(对拍PY)])
        _全量缓存["js"] = _对拍([])
    return _全量缓存


# ---------------------------------------------------------------------------
# ① 名单 / 语料清单 / 全量结论逐字一致
# ---------------------------------------------------------------------------

def test_名单文件与基准字典同源():
    名单 = json.loads(名单JSON.read_text(encoding="utf-8"))
    assert 名单 == {"豁免": CE.EXEMPT, "树遍历已知缺口": CE.WALK_GAPS,
                   "自举前端已知缺口": CE.SELFHOST_GAPS}
    assert (len(名单["豁免"]) == 3 and len(名单["树遍历已知缺口"]) == 0
            and len(名单["自举前端已知缺口"]) == 6)
    # 名单里的每一条都必须能在语料清单里找到（否则「名单一致」是句空话）
    rels = {str(Path(p).resolve().relative_to(CE.ROOT)).replace("\\", "/")
            for p in CE._corpora()}
    for 键 in 名单:
        assert set(名单[键]) <= rels, 键


def test_列出语料与基准收集顺序逐字一致():
    r = _跑(_基石前缀() + [str(对拍JSH), "--列出语料"])
    assert r["rc"] == 0, r["err"][-800:]
    got = _归一(r["out"]).splitlines()
    exp = [str(Path(p).resolve().relative_to(CE.ROOT)).replace("\\", "/")
           for p in CE._corpora()]
    assert got == exp
    assert len(got) == 228


def test_全量对拍结论与check_engines逐字一致(tmp_path):
    # M345：并行节里这条要真跑两套全量工具（~35s CPU，且与 xdist 其他 worker 抢核）。
    # 输入（工具源码 + 语料 + 宿主二进制）没变就复用上次结果（只读缓存）；改了任何
    # 输入 / CI 干净检出没有缓存 ⇒ 仍然真跑。存的是「输出/报错/退出码」，断言一条不少。
    from conftest import 只读产物缓存

    键文件们 = [对拍PY, 对拍JSH, 名单JSON,
               ROOT / "tools" / "对拍_子进程.py",
               ROOT / "tools" / "引擎快照.py", RUST]
    for 模式 in CE.SOURCES:
        键文件们 += sorted(ROOT.glob(模式))
    键文件们 += sorted((ROOT / "oracle" / "jishi").rglob("*.py"))

    产物 = tmp_path / "缓存产物"

    def 生成(目标):
        目标.mkdir(parents=True, exist_ok=True)
        全0 = _全量一次()
        d = {k: {"rc": v["rc"], "out": v["out"], "err": v["err"]} for k, v in 全0.items()}
        (目标 / "结果.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

    只读产物缓存("m326_全量对拍", "全量", 键文件们, 产物, 生成)
    存 = json.loads((产物 / "结果.json").read_text(encoding="utf-8"))
    全 = {k: {**v, "秒": 0.0} for k, v in 存.items()}
    py, js = 全["py"], 全["js"]
    assert py["rc"] == 0, py["err"][-800:]
    assert js["rc"] == 0, js["err"][-800:]
    assert _归一(py["out"]) == _归一(js["out"]), (
        f"全量摘要不一致\n--- check_engines.py ---\n{_归一(py['out'])[-1200:]}"
        f"\n--- 对拍.jsh ---\n{_归一(js['out'])[-1200:]}")
    assert py["err"] == "" and js["err"] == ""
    文 = _归一(js["out"])
    assert ("语料 228 个 · 对拍 225 个 · 豁免 3 个 · **不一致 0 个**"
            "（Rust VM vs Rust 树遍历）") in 文
    assert "命中「树遍历已知缺口」登记：**0** 个（共登记 0 条）" in 文
    assert "登记过期" not in 文


def test_含自举列小样本结论一致():
    """小样本（含普通 / 从 python 导入 / 自举缺口 / 豁免各一）跑 `--含自举`。

    自举前端不展开基石库层 `数据库`（`32_标准库_M113.jsh` 在自举缺口登记里）——
    这条同时验证「自举缺口登记命中 → 不算不一致」与「豁免不进对拍」。
    """
    if not RUST.is_file():
        pytest.skip("没有 Rust 发行宿主")
    r = _对拍(["--含自举", "--只这些", *样本])
    assert r["rc"] == 0, (r["out"][-800:], r["err"][-500:])
    文 = _归一(r["out"])
    assert "语料 4 个 · 对拍 3 个 · 豁免 1 个 · **不一致 0 个**（Rust VM vs Rust 树遍历 + 自举前端）" in 文
    assert "命中「树遍历已知缺口」登记：**0** 个（共登记 0 条）" in 文
    assert "自举前端不一致：**0** 个（命中「自举前端已知缺口」登记：**1** 个 / 共登记 6 条）" in 文
    assert "（豁免）" not in 文          # 没 -v 不列豁免明细


# ---------------------------------------------------------------------------
# ② 选项与边界（-v / --no-rust-vm / --只这些 / 错误参数）
# ---------------------------------------------------------------------------

def test_verbose逐语料与豁免明细():
    # ⚠️ 用 `--verbose` 而不用 `-v`：`-v` 会被宿主 CLI 当成「打印版本号」吃掉
    r = _对拍(["--verbose", "--只这些", "tests/cases/01_算术.jsh",
               "examples/tutorial/13_HTTP服务.jsh"])
    assert r["rc"] == 0, r["err"][-800:]
    文 = _归一(r["out"])
    assert "✅ tests/cases/01_算术.jsh" in 文
    assert "（豁免）\n   · examples/tutorial/13_HTTP服务.jsh —— **服务端示例**" in 文
    assert "语料 2 个 · 对拍 1 个 · 豁免 1 个 · **不一致 0 个**（Rust VM vs Rust 树遍历）" in 文


def test_含自举开关与旧开关退役():
    r = _对拍(["--含自举", "--只这些", "tests/cases/01_算术.jsh"])
    assert r["rc"] == 0, r["err"][-800:]
    文 = _归一(r["out"])
    assert "（Rust VM vs Rust 树遍历 + 自举前端）" in 文
    assert "自举前端不一致：**0** 个" in 文
    # 旧开关（Python 执行器列）已退役：不认识的参数明确报错，不静默吞
    for 旧 in ("--no-rust-vm", "--frontend"):
        b = _对拍([旧, "python"])
        assert b["rc"] != 0
        assert "不认识的参数" in b["err"]


def test_路数不影响结论():
    出们 = []
    for 路 in ("1", "3"):
        r = _对拍(["--路数", 路, "--只这些",
                   "tests/cases/01_算术.jsh", "tests/error_cases/13_从python导入.jsh"])
        assert r["rc"] == 0, r["err"][-800:]
        出们.append(_归一(r["out"]))
    assert 出们[0] == 出们[1]


def test_参数错误与帮助():
    h = _跑(_基石前缀() + [str(对拍JSH), "--帮助"])
    assert h["rc"] == 0 and "用法：jishi tools/对拍.jsh" in h["out"]
    b = _跑(_基石前缀() + [str(对拍JSH), "--没这个参数"])
    assert b["rc"] != 0 and "不认识的参数" in b["err"]
    g = _对拍(["--只这些", "tests/cases/不存在.jsh"])
    assert g["rc"] != 0 and "一个都不在语料清单里" in g["err"]


# ---------------------------------------------------------------------------
# ③ 快照模式：--出 与 --对拍
# ---------------------------------------------------------------------------

def _载入快照工具():
    spec = importlib.util.spec_from_file_location("m326_snap_base", str(快照PY))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_快照出_与引擎快照口径逐字节相同(tmp_path):
    SN = _载入快照工具()
    rels = ["tests/cases/01_算术.jsh", "tests/error_cases/13_从python导入.jsh"]
    基线根 = tmp_path / "基线工作"
    基线根.mkdir()
    期望 = {}
    for rel in rels:
        期望[rel] = SN._跑一个(str(ROOT / rel), rel, 基线根)
    期望json = json.dumps(期望, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    行们 = []
    for rel, v in sorted(期望.items()):
        摘要 = hashlib.sha256(
            (str(v["码"]) + "\x00" + v["stdout"] + "\x00" + v["stderr"]).encode("utf-8")
        ).hexdigest()[:16]
        码 = "超" if v["码"] is None else f"{v['码']:>2}"
        行们.append(f"{摘要}  {码}  {rel}")
    期望摘要 = "\n".join(行们) + "\n"

    出 = tmp_path / "对拍快照"
    r = _对拍(["--出", str(出), "--只这些", *rels, "--路数", "2"])
    assert r["rc"] == 0, r["err"][-1000:]
    assert (出 / "语料快照.json").read_text(encoding="utf-8") == 期望json
    assert (出 / "语料摘要.txt").read_text(encoding="utf-8") == 期望摘要
    assert _归一(r["out"]).strip() == (
        f"✅ 拍了 2 个语料 → {出}（语料快照.json / 语料摘要.txt）")


def _写快照(目录: Path, 表: dict) -> None:
    目录.mkdir(parents=True, exist_ok=True)
    (目录 / "语料快照.json").write_text(
        json.dumps(表, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")


def _记录(码, 出, 错=""):
    return {"stderr": 错, "stdout": 出, "码": 码}


def test_快照对拍报告与基准逐字一致且退出码相同(tmp_path):
    旧 = tmp_path / "旧"
    新 = tmp_path / "新"
    同 = tmp_path / "同"
    甲 = {
        "x/a.jsh": _记录(0, "same\n"),
        "x/b.jsh": _记录(0, "old\nline2\n"),
        "x/c.jsh": _记录(1, "", "old err \"q\"\n"),
        "x/only_old.jsh": _记录(0, ""),
        "x/超时.jsh": {"stderr": "", "stdout": "", "超时": True, "码": None},
    }
    乙 = {
        "x/a.jsh": _记录(0, "same\n"),
        "x/b.jsh": _记录(1, "new\nline2\n"),
        "x/c.jsh": _记录(1, "", "new err\n"),
        "x/only_new.jsh": _记录(0, ""),
        "x/超时.jsh": {"stderr": "", "stdout": "", "超时": True, "码": None},
    }
    _写快照(旧, 甲)
    _写快照(新, 乙)
    _写快照(同, 甲)

    参 = ["--对拍", str(旧), str(新)]
    py = _跑([sys.executable, str(快照PY), *参])
    js = _对拍(参)
    assert py["rc"] == 1 and js["rc"] == 1
    assert _归一(py["out"]) == _归一(js["out"])
    文 = _归一(js["out"])
    assert "只在旧（1）—— 事先列过清单吗？" in 文
    assert "只在新（1）" in 文
    assert "❌ 行为不同 2 个：" in 文
    assert "退出码 0 → 1" in 文
    assert "stdout 第 1 行：'old' → 'new'" in 文
    assert "stderr 第 1 行：'old err \"q\"' → 'new err'" in 文

    同参 = ["--对拍", str(旧), str(同)]
    a = _跑([sys.executable, str(快照PY), *同参])
    b = _对拍(同参)
    assert a["rc"] == 0 and b["rc"] == 0
    assert _归一(a["out"]) == _归一(b["out"])
    assert "✅ 共有语料的 stdout / stderr / 退出码**逐字相同**" in b["out"]


# ---------------------------------------------------------------------------
# ④ 墙钟不慢于 Python 版（3 轮取最小；计时 ⇒ 串行节，只在发行宿主上判）
# ---------------------------------------------------------------------------

@pytest.mark.计时
def test_墙钟不慢于Python版_三轮取最小():
    if not RUST.is_file():
        pytest.skip("没有 Rust 发行宿主 —— 墙钟这条只在发行宿主上判")
    py秒 = [_全量一次()["py"]["秒"]]
    js秒 = [_全量一次()["js"]["秒"]]
    for _ in range(2):
        py秒.append(_跑([sys.executable, str(对拍PY)])["秒"])
        js秒.append(_对拍([])["秒"])
    最少py, 最少js = min(py秒), min(js秒)
    assert 最少js <= 最少py, (
        f"对拍.jsh 慢了：3 轮 {js秒}（最小 {最少js:.2f}s）"
        f" vs check_engines.py {py秒}（最小 {最少py:.2f}s）")
