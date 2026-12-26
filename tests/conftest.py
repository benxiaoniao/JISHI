# -*- coding: utf-8 -*-
"""测试夹具与共用工具。

⚠️ **这里曾经放着 `test_golden` / `test_error_snapshot` 的一份副本**（2026-10-26 删）：
`conftest.py` **不是测试模块**，pytest 根本不收集它 —— 那两条**从来没跑过**，
只是和 `tests/test_golden.py` 里的正本长得一样，看着像「有两把尺子」。
📌 而正本那两条也已按 M138 的规划**搬去 `tools/自测.jsh`**（CI 上跑），
现在 pytest 侧只剩 `test_m138_runner_summary.py` 把整批语料交给运行器 + 对账。
"""

import os
import tempfile
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


ROOT = Path(__file__).resolve().parents[1]

# 项目根下的 build/ 是临时工作目录（被 .gitignore）。CI 是**全新检出**、没有这个
# 目录，而个别用例会往它里面写文件（`打开("build/…", "写")`）→ 在 CI 上报
# 「找不到文件或目录」（M35 定位）。本地因为目录一直在，永远看不到这个失败。
(ROOT / "build").mkdir(exist_ok=True)

#: REPL 历史文件的位置（M38 B3 起 REPL 会把历史落盘）。测试必须指向
#: build/ 下：**别写进用户家目录**——测试跑一遍就把开发机/CI 的
#: `~/.jishi/repl_history.txt` 改了，属于「测试影响机器状态」的坏味道。
os.environ.setdefault("JISHI_HISTORY", str(ROOT / "build" / "_repl_history_test.txt"))


#: 「模块名遮蔽内建」那条提示的特征串（目前只有 `导入 文本` 会命中）
遮蔽提示特征 = "既是标准库模块名，又是内建函数名"


def 去掉遮蔽提示(文本: str) -> str:
    """删掉「`导入 文本` 会遮蔽内建」那条提示的**整行**。

    🔴 **为什么跨引擎比输出前必须剥掉它**（2026-10-26）：

    这条提示按**进程**去重（M18.4：同一个名字一个进程只提醒一次，免得一个程序
    `导入 文本` 十次就刷十行）。于是「打了几次」取决于**这个进程之前跑过什么**——
    **同进程**跑的引擎（树遍历 / Python VM）可能一次都不打，
    **子进程**跑的（Rust / Node）每次都打。两边一比就是「不一致」，但其实
    程序算出来的东西一模一样。

    ⇒ 凡是要**跨引擎比输出**的判据，都先过这一道。
    `tools/check_engines.py` 早就这么做了（那边写着同一句理由：「这条提示的打几次
    本身就是进程模型的副产物，不是语言语义」）——这里是给 pytest 用的那一份。

    ⚠️ 只剥这**一条固定文案**，不做泛化（泛化会把真差异也吃掉）。
    """
    if not 文本 or 遮蔽提示特征 not in 文本:
        return 文本
    return "".join(行 for 行 in 文本.splitlines(keepends=True)
                   if 遮蔽提示特征 not in 行)


def rust_exe_path() -> Path:
    """Rust 宿主可执行文件的路径（**按平台**取名）。

    cargo 在 Windows 上产出 `jishi-rs.exe`，在 Linux/macOS 上产出 `jishi-rs`
    （没有扩展名）。此前四个测试文件都硬编码 `jishi-rs.exe`，于是 **Rust 对拍
    在 Linux/macOS 的 CI 上全线 FileNotFoundError**（M35 定位；本机是 Windows
    所以一直没暴露）。
    """
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


def tmp_bc_path(filename: str) -> Path:
    """本轮专属的临时字节码路径（文件名里带进程号）。

    来由（M32 踩到，M35 修）：这些对拍测试原先往项目根写**固定文件名**
    （`_tmp_bc.json`、`_tmp_m30_bc.json` …）。同一个进程里测试是串行的，
    所以单跑没事；但两个进程同时跑（人工并行、或有人加了 pytest-xdist）
    就会互相覆写，产生**假失败**——表现是几十上百个 `SystemExit: 1`、
    位置每次都不一样、单跑必过。M32 为此查了很久。

    带进程号后跨进程不再撞；同进程内串行执行，所以这一个后缀就够了。
    """
    p = Path(filename)
    # 🔴 **一律落到系统临时目录**（2026-10-18）。以前是「在传进来的目录里改名」
    #    —— 而 20 多处调用点传的都是 `ROOT / "_tmp_xxx.json"`，于是临时文件落在
    #    **仓库根**：① 违反 AGENTS §1 ②「别在 cwd / 项目根读写真实文件」；
    #    ② 沙箱的写保护会直接拒写 ⇒ `PermissionError` 假红（实测 m41 / m50 / m52
    #    三处就是这么红的，而且**每次只冒一处**、串行跑又全过，很难查）。
    #    改在这一个入口，所有调用点一起修好。
    return Path(tempfile.gettempdir()) / f"{p.stem}_{os.getpid()}{p.suffix}"


@pytest.fixture(scope="session", autouse=True)
def _cleanup_tmp_bytecode():
    """测试**全部结束**后，统一清掉 `_tmp_*.json` 临时字节码文件。

    M51 回归提速（2026-09-25）：各跨宿主对拍用例原先在 `finally` 里
    `unlink` 临时字节码文件——每次删除后，下一个用例的 `write_text` 就是
    **新建文件**，在 Windows 上触发实时扫描（实测**写+删 ≈ 0.53s/次**，
    而覆盖写已存在文件只要 0.08s，快 6 倍）。

    于是改成「**运行期间复用不删**」（文件名已带 pid，跨进程不撞、同进程
    串行覆盖写），到这里（session 结束）再统一清一次。文件在项目根，
    但 `.gitignore` 已挡 `_tmp_*.json`。
    """
    yield
    # 🔴 **只清自己这一路的**（文件名尾巴 `_<pid>.json`），M169 修。
    #
    #    原来这里是「把临时目录里所有 `jishi_m*.json` 全删掉」——
    #    单进程跑没问题，但 CI 用 `-n 4`（xdist **多进程**）：某个 worker 先跑完
    #    就执行本夹具，把**别的还在跑的 worker** 正在用的临时字节码删了，
    #    那一路的 Node / Rust 宿主立刻 `ENOENT`（CI 上表现为
    #    `test_m140_vector_speed.py::test_错误路径四引擎也一致` 偶发红，
    #    本地单进程永远复现不了）。
    #    ⇒ 判据：**清理不许有跨进程副作用**。自己那几个（带本进程 pid 的）才删。
    自己 = f"_{os.getpid()}"
    for 目录 in (Path(tempfile.gettempdir()), ROOT):
        for pattern in ("_tmp_*.json", "jishi_m*.json"):
            for f in 目录.glob(pattern):
                if not f.stem.endswith(自己):
                    continue
                try:
                    f.unlink()
                except OSError:
                    pass
    # test_m33 等写进 build/（`.gitignore` 已挡，但也清一下）
    for f in (ROOT / "build").glob("_m33_bc_*.json"):
        if not f.stem.endswith(自己):
            continue
        try:
            f.unlink()
        except OSError:
            pass
    # test_m40 的 _loc_probe.jsh
    for f in (ROOT / "tests").glob("_loc_probe.jsh"):
        try:
            f.unlink()
        except OSError:
            pass

# ---------------------------------------------------------------------------
# M345：只读产物缓存（测速提速用）
# ---------------------------------------------------------------------------

def 只读产物缓存(缓存名: str, 键文本: str, 键文件们, 目标: Path, 生成) -> Path:
    """「输入没变就复用上次产物」的只读缓存（M345，§23.1 允许的提速手段）。

    - 缓存放在 `build/_test_cache/<缓存名>/<内容哈希>/`（`.gitignore` 已挡 `build/`）；
    - 钥匙 = `键文本` + 每个 `键文件们` 的**相对路径与内容**（文件改了 / 二进制重编了
      key 就变 —— 不会拿旧产物糊弄新代码；CI 干净检出没有缓存 ⇒ 真跑一遍）；
    - 命中时把缓存目录内容拷进 `目标`（`目标` 由调用方自己清空或建好）；没命中时调
      `生成(目标)`，**成功后**才把 `目标` 拷进缓存（生成里断言失败不会缓存坏产物）；
    - 设 `JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制不用缓存（排查/测冷启动用）。
    """
    import hashlib
    import os as _os
    import shutil

    h = hashlib.sha256()
    h.update(键文本.encode("utf-8"))
    h.update(b"\0")
    for f in 键文件们:
        路径 = Path(f)
        try:
            数据 = 路径.read_bytes()
        except OSError:
            continue
        try:
            标识 = str(路径.relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            标识 = str(路径)
        h.update(标识.encode("utf-8"))
        h.update(b"\0")
        h.update(数据)
        h.update(b"\0")
    键 = h.hexdigest()[:24]
    缓 = ROOT / "build" / "_test_cache" / 缓存名 / 键
    产物 = 缓 / "产物"
    强制 = _os.environ.get("JISHI_NO_TEST_ARTIFACT_CACHE") == "1"
    目标 = Path(目标)
    if not 强制 and 产物.is_dir():
        if 目标.exists():
            shutil.rmtree(目标)
        shutil.copytree(产物, 目标)
        return 目标
    生成(目标)
    if 目标.is_dir():
        try:
            临时 = ROOT / "build" / "_test_cache" / 缓存名 / f"{键}_{_os.getpid()}.tmp"
            if 临时.exists():
                shutil.rmtree(临时)
            临时.mkdir(parents=True)
            shutil.copytree(目标, 临时 / "产物")
            if 缓.exists():
                shutil.rmtree(缓)
            临时.rename(缓)
        except Exception:                                # noqa: BLE001 — 缓存写失败不影响判据
            pass
    return 目标

# ---------------------------------------------------------------------------
# M346：只读**结果**缓存 + m75–m80 共用的 check_walk 结果
# ---------------------------------------------------------------------------

def 只读结果缓存(缓存名: str, 键文本: str, 键文件们, 生成, 可缓存=None) -> dict:
    """「输入没变就复用上次结果」的只读缓存（M346，与 `只读产物缓存` 同一套规矩）。

    用于**纯输出型**重活（如 `check_walk.py` 的 stdout）：以前 6 条判据各起一遍、
    现在共用一次真实输出，但每条判据自己的断言一条不少（各取所需地 grep 这份输出）。

    - 钥匙 = `键文本` + 每个 `键文件们` 的**相对路径与内容**（文件改了 / 二进制重编了
      钥匙就变，不会拿旧结果糊弄新代码）；
    - 结果落 `build/_test_cache/<缓存名>/<key>/结果.json`（`.gitignore` 已挡 `build/`）；
    - `JISHI_NO_TEST_ARTIFACT_CACHE=1` 强制真跑（CI 干净检出没有缓存 ⇒ 冷跑真验）；
    - `可缓存(结果)` 返回假时不写缓存（例如命令退出码非 0 —— 别把失败缓存下来）。
    """
    import hashlib
    import json
    import os as _os

    h = hashlib.sha256()
    h.update(键文本.encode("utf-8"))
    h.update(b"\0")
    for f in 键文件们:
        路径 = Path(f)
        try:
            数据 = 路径.read_bytes()
        except OSError:
            continue
        try:
            标识 = str(路径.relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            标识 = str(路径)
        h.update(标识.encode("utf-8"))
        h.update(b"\0")
        h.update(数据)
        h.update(b"\0")
    键 = h.hexdigest()[:24]
    文件 = ROOT / "build" / "_test_cache" / 缓存名 / 键 / "结果.json"
    if _os.environ.get("JISHI_NO_TEST_ARTIFACT_CACHE") != "1" and 文件.is_file():
        try:
            旧 = json.loads(文件.read_text(encoding="utf-8"))
            if isinstance(旧, dict):
                return 旧
        except Exception:                                # noqa: BLE001 — 缓存坏了就当作没命中
            pass
    结果 = 生成()
    if isinstance(结果, dict) and (可缓存 is None or 可缓存(结果)):
        try:
            文件.parent.mkdir(parents=True, exist_ok=True)
            临时 = 文件.with_name(f"结果_{_os.getpid()}.tmp")
            临时.write_text(json.dumps(结果, ensure_ascii=False), encoding="utf-8")
            临时.replace(文件)
        except Exception:                                # noqa: BLE001 — 写缓存失败不影响判据
            pass
    return 结果


def 取_check_walk结果() -> dict:
    """m75–m80 共用：`tools/check_walk.py` 真跑**一次**，六条判据各取所需断言（M346）。

    以前 6 个测试文件各起一遍（同一份命令 6 遍、纯重复 CPU 重活）；现在走
    `只读结果缓存`：输入（脚本 / 冻结基线 / 语料源文件 / 宿主二进制）没变就复用
    上次输出；改了任何输入、或 `JISHI_NO_TEST_ARTIFACT_CACHE=1` ⇒ 真重跑。
    返回 `{"rc": int, "out": str, "err": str}`（`out` 就是 check_walk.py 的 stdout）。
    """
    import subprocess
    import sys

    宿主 = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
    键文件们 = [
        ROOT / "tools" / "check_walk.py",
        宿主,
        *sorted((ROOT / "tests" / "conformance" / "baseline").glob("*.json")),
    ]
    for 模式 in ("tests/cases/*.jsh", "tests/error_cases/*.jsh",
                 "tests/frontend_cases/*.jsh", "examples/**/*.jsh",
                 "oracle/jishi/stdlib-jishi/*.jsh"):
        键文件们 += sorted(ROOT.glob(模式))

    def 生成() -> dict:
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "check_walk.py")],
                           capture_output=True, cwd=str(ROOT), timeout=300)
        return {
            "rc": r.returncode,
            "out": r.stdout.decode("utf-8", "replace"),
            "err": r.stderr.decode("utf-8", "replace"),
        }

    return 只读结果缓存("check_walk", "check_walk 全量", 键文件们, 生成,
                      可缓存=lambda r: r.get("rc") == 0)
