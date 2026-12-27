# -*- coding: utf-8 -*-
"""执行架构开工底账（M349）：**三把尺子 + 剖面**统一测量/落盘/对比。

## 三把尺子（同一份 `bench/arch_baseline.json`）

| 尺子 | 量什么 | 谁在量 |
|---|---|---|
| **编译** | 同一 20,789 行 / 813 KB 语料的词法 / 语法 / 编译耗时与规模，Python 参考 / Rust 原生 / 自举前端三实现 | `tools/bench_frontend.py --stage all --自举 --json` |
| **运行** | `bench_vs_python.py` 19 场景（vs CPython）与 `bench_vs_rust.py` 8 对（重新量；0.3.2 的 7.8× 已过期） | 两个脚本各自 `--json` / `--存` |
| **启动** | `--version`、空脚本墙钟（5 次取最小）与峰值内存（RSS/工作集） | 本脚本 |
| 真实负载 | 自举前端整编（同一语料）、`tools/对拍.jsh`、`tools/批跑.jsh --看排班` | 本脚本 + 前端结果 |
| 剖面 | VM 指令直方图 / 函数级采样热点 / IC 命中 / 分配计数 | `tools/arch_profile.py`（`vmprofile` 构建） |

## 用法

```bash
python tools/arch_baseline.py 测 --写            # 重新量全部并写 bench/arch_baseline.json
python tools/arch_baseline.py 测 --只 启动        # 只量启动（冒烟/噪声核对）
python tools/arch_baseline.py 测 --快速 --只 启动 --输出 build/a.json
python tools/arch_baseline.py 对比 旧.json 新.json [--噪声 15]
```

- **不改任何运行语义**：只跑现成的基准脚本/宿主，不碰 `oracle/`、`frontend/`、
  `rust/` 的默认构建（剖面用单独的 `--features vmprofile` 构建）。
- 剖面宿主没编时，`测` 的「剖面」节会给出提示并跳过（不冒充有数据）；要全量
  先 `python tools/arch_profile.py --要建` 或按提示 `cargo build --features vmprofile`。
- 数字全部**四舍五入**（毫秒 1 位 / 比值 2–3 位 / 内存 1 位），不写绝对路径与用户名，
  可安全进版本库（发布终检的隐私扫描不会误伤）。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

PY = sys.executable
EXE = ROOT / "rust" / "target" / "release" / (
    "jishi-rs.exe" if os.name == "nt" else "jishi-rs")
DEFAULT_OUT = ROOT / "bench" / "arch_baseline.json"
语料行数目标 = 20700       # build_source 拼出来约 20,789 行 / 813 KB

#: M349 固定规模表（落盘进基线，后续站按同一规模复跑；**不要按负载动态改**）。
#: 为什么不用 `bench_vs_python.py` 的动态标定：它按「单次冷跑净耗时」估重复次数，
#: 本机实测会把 19 场景估到 40–90ms（启动占 30–60%），而 `-S` 的 CPython 启动
#: 比基石慢三十多毫秒 —— 会系统性地把比值抬高（M322 的 1.04x 就是这么量出来的）。
#: 这里固定到「净耗时 ≈ 300–400ms / 档」（启动 <15%，并让 CPython 的自适应特化
#: 在每档都吃透），`bench_vs_python.py --用基线` 与 `bench_vs_rust.py --用基线`
#: 按同一规模复跑；场景名与两个脚本里的表一致。
CPYTHON固定重复 = {
    "整数循环累加": 601, "递归斐波那契": 1088, "当循环倒计数": 2236,
    "列表构建与遍历": 762, "浮点列表遍历": 1323, "文本列表遍历": 752,
    "字典写入密集": 713, "字典查找密集": 477, "内建调用密集": 1381,
    "布尔列表遍历": 701, "字符串拼接": 950, "文本比较": 800,
    "文本下标": 472, "文本切片": 700, "遍历文本": 265,
    "函数调用密集": 614, "双参数函数调用": 542, "方法调用密集": 520,
    "算术混合运算": 636,
}
RUST固定重复 = {
    "整数循环累加": 6, "递归斐波那契": 182, "列表构建与遍历": 16,
    "字典写入密集": 3, "字典查找密集": 4, "函数调用密集": 28,
    "文本遍历": 14, "文本拼接": 8,
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def 几何平均(值们: list[float]) -> float:
    vals = [float(v) for v in 值们 if v and v > 0]
    if not vals:
        return 0.0
    p = 1.0
    for v in vals:
        p *= v
    return p ** (1.0 / len(vals))


def _round(x, n=1):
    return None if x is None else round(float(x), n)


def _机器指纹() -> dict:
    版本 = ""
    try:
        r = subprocess.run([str(EXE), "--version"], capture_output=True,
                           timeout=30, input=b"")
        版本 = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    except Exception:                                      # noqa: BLE001
        pass
    return {
        "平台": platform.platform(),
        "处理器": platform.processor() or "（取不到）",
        "架构": platform.machine(),
        "逻辑核": os.cpu_count(),
        "python": platform.python_version(),
        "jishi": 版本,
    }


def _子环境() -> dict:
    env = dict(os.environ)
    if not env.get("JISHI_PKG_ROOTS"):
        env["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    # rustc 常在 ~/.cargo/bin（bash 里 export PATH 才有；直接跑脚本时补上）
    cargo_bin = Path.home() / ".cargo" / "bin"
    if cargo_bin.is_dir():
        env["PATH"] = str(cargo_bin) + os.pathsep + env.get("PATH", "")
    return env


def _跑(命令, cwd=None, 超时=1800, 取输出=True) -> tuple[int, str, str]:
    r = subprocess.run([str(x) for x in 命令], cwd=str(cwd or ROOT),
                       capture_output=取输出, text=True, encoding="utf-8",
                       errors="replace", timeout=超时, env=_子环境(),
                       input="" if 取输出 else None)
    return r.returncode, r.stdout or "", r.stderr or ""


def _min_ms(命令, cwd=None, 轮数=5, 超时=300) -> float:
    best = float("inf")
    for _ in range(max(1, 轮数)):
        t0 = time.perf_counter()
        rc, _out, err = _跑(命令, cwd, 超时, 取输出=True)
        if rc != 0:
            raise RuntimeError(f"命令失败（{rc}）：{命令}\n{err[:400]}")
        best = min(best, (time.perf_counter() - t0) * 1000.0)
    return best


# ---------------------------------------------------------------------------
# 峰值内存（Windows: GetProcessMemoryInfo 轮询；POSIX: ru_maxrss）
# ---------------------------------------------------------------------------

def _win_峰值MB(pid: int, 句柄) -> float | None:
    class PMC(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(
        句柄, ctypes.byref(pmc), ctypes.sizeof(PMC))
    if not ok:
        return None
    return pmc.PeakWorkingSetSize / (1024.0 * 1024.0)


def 量带内存(命令, cwd=None, 轮数=1, 超时=900) -> tuple[float, float | None]:
    """跑 `轮数` 遍，返回（最小毫秒, 本机峰值内存 MB 或 None）。"""
    最小 = float("inf")
    峰值 = None
    env = _子环境()
    for _ in range(max(1, 轮数)):
        if os.name == "nt":
            import ctypes.wintypes as wt
            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            PROCESS_QUERY_INFORMATION = 0x0400
            PROCESS_VM_READ = 0x0010

            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            t0 = time.perf_counter()
            p = subprocess.Popen([str(x) for x in 命令], cwd=str(cwd or ROOT),
                                 env=env, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
                                False, p.pid)
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            try:
                while p.poll() is None:
                    if h and psapi.GetProcessMemoryInfo(
                            h, ctypes.byref(pmc), ctypes.sizeof(PMC)):
                        mb = pmc.PeakWorkingSetSize / (1024.0 * 1024.0)
                        峰值 = mb if 峰值 is None else max(峰值, mb)
                    time.sleep(0.01)
            finally:
                if h:
                    k32.CloseHandle(h)
            rc = p.wait(timeout=超时)
            用时 = (time.perf_counter() - t0) * 1000.0
            if rc != 0:
                raise RuntimeError(f"带内存测量失败（{rc}）：{命令}")
        else:
            try:
                import resource
                before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
            except Exception:                              # noqa: BLE001
                resource = None                                  # type: ignore[assignment]
                before = 0
            t0 = time.perf_counter()
            rc, _o, err = _跑(命令, cwd, 超时)
            用时 = (time.perf_counter() - t0) * 1000.0
            if rc != 0:
                raise RuntimeError(f"带内存测量失败（{rc}）：{命令}\n{err[:400]}")
            if resource is not None:
                after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
                if after > before:
                    # Linux 是 KB；macOS 是字节。用平台大概区分。
                    mb = after / (1024.0 * 1024.0) if sys.platform == "darwin" else after / 1024.0
                    峰值 = mb if 峰值 is None else max(峰值, mb)
        最小 = min(最小, 用时)
    return 最小, 峰值


# ---------------------------------------------------------------------------
# 五个测量节
# ---------------------------------------------------------------------------

def 测前端(轮数: int = 3) -> dict:
    fd, tmp = tempfile.mkstemp(prefix="arch_fe_", suffix=".json")
    os.close(fd)
    try:
        rc, out, err = _跑([PY, ROOT / "tools" / "bench_frontend.py",
                            "--stage", "all", "--rounds", str(轮数),
                            "--自举", "--json", tmp], 超时=1800)
        if rc != 0:
            raise RuntimeError(f"bench_frontend 失败（{rc}）：\n{(out + err)[-1200:]}")
        raw = json.loads(Path(tmp).read_text(encoding="utf-8"))
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass

    fe = {
        "语料": {"行数": raw.get("lines"), "字节": raw.get("bytes"),
               "轮数": raw.get("rounds")},
        "词法": {},
        "语法": {},
        "编译": {},
    }
    t = raw.get("tokens") or {}
    a = raw.get("ast") or {}
    b = raw.get("bytecode") or {}
    sh = raw.get("selfhost") or {}
    sh_t = sh.get("tokens") or {}
    sh_a = sh.get("ast") or {}
    sh_c = sh.get("compile") or {}

    fe["语料"]["token"] = t.get("n") if t else sh_t.get("n")
    fe["语料"]["ast节点"] = a.get("n") if a else sh_a.get("n")
    fe["语料"]["代码对象"] = b.get("codes")
    fe["语料"]["指令数"] = b.get("instrs")

    if t:
        fe["词法"] = {
            "python_ms": _round(t.get("python_ms"), 2),
            "rust_ms": _round(t.get("rust_ms"), 2),
            "rust_core_ms": _round(t.get("rust_core_ms"), 2),
        }
    if a:
        fe["语法"] = {
            "python_ms": _round(a.get("python_ms"), 2),
            "rust_ms": _round(a.get("rust_ms"), 2),
            "rust_core_ms": _round(a.get("rust_core_ms"), 2),
        }
    if b:
        fe["编译"] = {
            "python_ms": _round(b.get("python_ms"), 2),
            "rust_ms": _round(b.get("rust_ms"), 2),
            "rust_objects_ms": _round(b.get("rust_objects_ms"), 2),
        }
    if sh_t:
        fe["词法"].update({
            "自举_cli_ms": _round(sh_t.get("json_ms"), 2),
            "自举_计数_ms": _round(sh_t.get("count_ms"), 2),
        })
    if sh_a:
        fe["语法"].update({
            "自举_cli_ms": _round(sh_a.get("json_ms"), 2),
            "自举_计数_ms": _round(sh_a.get("count_ms"), 2),
        })
    if sh_c:
        fe["编译"]["自举_cli_ms"] = _round(sh_c.get("json_ms"), 2)

    # 倍数（Python 参考 ÷ 实现；越大越快）
    for 阶段, 基 in (("词法", "python_ms"), ("语法", "python_ms"), ("编译", "python_ms")):
        d = fe[阶段]
        py = d.get(基)
        if py:
            if d.get("rust_ms"):
                d["rust_倍数"] = _round(py / d["rust_ms"], 2)
            if d.get("自举_计数_ms"):
                d["自举_倍数"] = _round(py / d["自举_计数_ms"], 2)
            elif d.get("自举_cli_ms"):
                d["自举_倍数"] = _round(py / d["自举_cli_ms"], 2)
    return fe


def 测对比CPython(轮数: int = 3, 旧重复: dict | None = None) -> dict:
    fd, tmp = tempfile.mkstemp(prefix="arch_cpy_", suffix=".json")
    os.close(fd)
    重复表 = dict(CPYTHON固定重复)
    if 旧重复:
        for k, v in 旧重复.items():
            if v:
                重复表[k] = v
    旧路 = None
    try:
        cmd = [PY, ROOT / "tools" / "bench_vs_python.py", "--轮数", str(轮数),
               "--json", tmp]
        fd2, 旧路 = tempfile.mkstemp(prefix="arch_cpy_base_", suffix=".json")
        os.close(fd2)
        Path(旧路).write_text(json.dumps(
            {"场景": [{"名字": k, "重复": v} for k, v in 重复表.items()]},
            ensure_ascii=False), encoding="utf-8")
        cmd += ["--用基线", 旧路]
        rc, out, err = _跑(cmd, 超时=2400)
        if rc != 0:
            raise RuntimeError(f"bench_vs_python 失败（{rc}）：\n{(out + err)[-1200:]}")
        snap = json.loads(Path(tmp).read_text(encoding="utf-8"))
    finally:
        for p in (tmp, 旧路):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass

    场景 = []
    for r in snap.get("场景", []):
        if r.get("不等价"):
            场景.append({"名字": r["名字"], "重复": r.get("重复"), "不等价": True})
        else:
            场景.append({
                "名字": r["名字"], "重复": r.get("重复"),
                "基石ms": _round(r.get("基石ms"), 1),
                "cpython_ms": _round(r.get("cpython ms"), 1),
                "倍数": _round(r.get("倍数"), 3),
            })
    有效 = [r for r in 场景 if r.get("倍数")]
    return {
        "轮数": snap.get("轮数", 轮数),
        "目标单轮ms": snap.get("目标单轮ms"),
        "启动ms": {k: _round(v, 1) for k, v in (snap.get("启动ms") or {}).items()},
        "几何": _round(snap.get("几何平均") or 几何平均([r["倍数"] for r in 有效]), 3),
        "最慢": snap.get("更慢的", []),
        "场景": 场景,
    }


def 测对比Rust(轮数: int = 3, 旧重复: dict | None = None) -> dict:
    fd, tmp = tempfile.mkstemp(prefix="arch_rs_", suffix=".json")
    os.close(fd)
    重复表 = dict(RUST固定重复)
    if 旧重复:
        for k, v in 旧重复.items():
            if v:
                重复表[k] = v
    旧路 = None
    try:
        cmd = [PY, ROOT / "tools" / "bench_vs_rust.py", "--轮数", str(轮数),
               "--存", tmp]
        fd2, 旧路 = tempfile.mkstemp(prefix="arch_rs_base_", suffix=".json")
        os.close(fd2)
        Path(旧路).write_text(json.dumps(
            {"场景": [{"名字": k, "重复": v} for k, v in 重复表.items()]},
            ensure_ascii=False), encoding="utf-8")
        cmd += ["--用基线", 旧路]
        rc, out, err = _跑(cmd, 超时=2400)
        if rc != 0:
            raise RuntimeError(f"bench_vs_rust 失败（{rc}）：\n{(out + err)[-1200:]}")
        if not Path(tmp).is_file():
            # 没 rustc 时脚本会正常打印「量不了」并 return 0，但不会写文件
            return {"不可用": "本机没有 rustc（或 bench_vs_rust 未写出快照）"}
        snap = json.loads(Path(tmp).read_text(encoding="utf-8"))
    finally:
        for p in (tmp, 旧路):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass

    场景 = []
    for r in snap.get("场景", []):
        if r.get("不等价"):
            场景.append({"名字": r["名字"], "重复": r.get("重复"), "不等价": True})
        else:
            场景.append({
                "名字": r["名字"], "重复": r.get("重复"),
                "基石ms": _round(r.get("基石ms"), 1),
                "rust_ms": _round(r.get("rust_ms"), 1),
                "差几倍": _round(r.get("差几倍"), 2),
            })
    有效 = [r for r in 场景 if r.get("差几倍")]
    倍们 = [r["差几倍"] for r in 有效]
    return {
        "轮数": 轮数,
        "几何": _round(几何平均(倍们), 2),
        "算术": _round(statistics.fmean(倍们), 2) if 倍们 else None,
        "说明": "「差几倍」= 基石耗时 ÷ Rust 耗时；越大越慢（JIT 要补的缺口）",
        "场景": 场景,
    }


def 测启动与内存() -> tuple[dict, dict]:
    空目录 = Path(tempfile.mkdtemp(prefix="arch_start_"))
    try:
        (空目录 / "空.jsh").write_text("", encoding="utf-8")
        ver_ms = _min_ms([EXE, "--version"], 空目录, 5, 60)
        空_ms = _min_ms([EXE, "空.jsh"], 空目录, 5, 60)
    finally:
        import shutil
        shutil.rmtree(空目录, ignore_errors=True)
    return {"version_ms": _round(ver_ms, 1), "空脚本_ms": _round(空_ms, 1)}, {}


def 测真实负载(轮数: int = 2) -> tuple[dict, dict]:
    """真实脚本负载 + 峰值内存（自举整编 / 对拍 / 批跑看排班）。"""
    from tools.bench_frontend import build_source
    import shutil

    结果 = {}
    内存 = {}

    # 1) 对拍.jsh（全语料三执行器对拍；真实工具负载）
    用时, 峰 = 量带内存([EXE, ROOT / "tools" / "对拍.jsh"], ROOT, max(1, 轮数), 900)
    结果["对拍_jsh_ms"] = _round(用时, 1)
    if 峰 is not None:
        内存["对拍_jsh_峰值MB"] = _round(峰, 1)

    # 2) 批跑.jsh --看排班（扫测试文件 + 派活计划；轻量真实脚本）
    用时 = _min_ms([EXE, ROOT / "tools" / "批跑.jsh", "--看排班"], ROOT,
                   max(1, 轮数 // 2), 300)
    结果["批跑_jsh_看排班_ms"] = _round(用时, 1)

    # 3) 自举整编（同一语料；单跑量峰值内存，时间口径同前端自举编译）
    src, lines = build_source(语料行数目标)
    d = Path(tempfile.mkdtemp(prefix="arch_selfhost_"))
    try:
        (d / "bench.jsh").write_text(src, encoding="utf-8", newline="\n")
        用时, 峰 = 量带内存(
            [EXE, ROOT / "selfhost" / "编译.jsh", "bench.jsh"], d, 1, 900)
        结果["自举整编_ms"] = _round(用时, 1)
        结果["自举整编_行数"] = lines
        if 峰 is not None:
            内存["自举整编_峰值MB"] = _round(峰, 1)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return 结果, 内存


def 测剖面(行数: int = 语料行数目标, 前: int = 20) -> dict | None:
    try:
        import tools.arch_profile as AP
    except Exception as e:                                 # noqa: BLE001
        return {"不可用": f"导入 arch_profile 失败：{e}"}
    if not AP.有剖面宿主():
        return {"不可用": "剖面宿主未构建（rust/target/profile；先跑 "
                         "`python tools/arch_profile.py --要建`）"}
    fd, tmp = tempfile.mkstemp(prefix="arch_prof_", suffix=".json")
    os.close(fd)
    try:
        data = AP.跑自举剖面(Path(tmp), 行数)
    except Exception as e:                                 # noqa: BLE001
        return {"不可用": str(e)}
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    热点 = []
    for h in (data.get("热点") or [])[:前]:
        热点.append({
            "函数": h.get("函数"),
            "指令数": h.get("指令数"),
            "调用次数": h.get("调用次数"),
            "采样数": h.get("采样数"),
            "采样占比": round(float(h.get("采样占比", 0)), 4),
            "采样ms": h.get("采样ms"),
        })
    指令序 = sorted((data.get("指令") or {}).items(), key=lambda kv: -kv[1])[:16]
    全堆 = (data.get("分配") or {}).get("全堆") or {}
    类别 = (data.get("分配") or {}).get("类别") or {}
    return {
        "工作负载": "自举前端整编（selfhost/编译.jsh + 同一语料）",
        "语料行数": (data.get("_运行") or {}).get("语料行数"),
        "语料字节": (data.get("_运行") or {}).get("语料字节"),
        "墙钟ms": (data.get("_运行") or {}).get("墙钟ms"),
        "指令总数": data.get("指令总数"),
        "采样间隔": data.get("采样间隔"),
        "指令Top": [{"指令": k, "次数": v} for k, v in 指令序],
        "热点": 热点,
        "内联缓存": data.get("内联缓存"),
        "调用": data.get("调用"),
        "分配": {
            "全堆": {k: 全堆.get(k) for k in
                   ("分配次数", "分配字节", "重分配次数", "重分配字节",
                    "释放次数", "释放字节") if k in 全堆} | {"大小档": 全堆.get("大小档", {})},
            "类别": 类别,
        },
    }


# ---------------------------------------------------------------------------
# 对比 / 摘要
# ---------------------------------------------------------------------------

def 取数(基线: dict) -> dict[str, float]:
    """把基线压成「指标名 → 数」，供 `对比` 用。"""
    出 = {}
    fe = 基线.get("前端") or {}
    for 阶段 in ("词法", "语法", "编译"):
        d = fe.get(阶段) or {}
        for k in ("python_ms", "rust_ms", "rust_core_ms", "自举_cli_ms",
                  "自举_计数_ms", "rust_倍数", "自举_倍数"):
            if isinstance(d.get(k), (int, float)):
                出[f"前端/{阶段}/{k}"] = float(d[k])
    run = 基线.get("运行") or {}
    if isinstance((run.get("vs_cpython") or {}).get("几何"), (int, float)):
        出["运行/vs_cpython/几何"] = float(run["vs_cpython"]["几何"])
    if isinstance((run.get("vs_rust") or {}).get("几何"), (int, float)):
        出["运行/vs_rust/几何"] = float(run["vs_rust"]["几何"])
    st = 基线.get("启动") or {}
    for k in ("version_ms", "空脚本_ms"):
        if isinstance(st.get(k), (int, float)):
            出[f"启动/{k}"] = float(st[k])
    real = 基线.get("真实负载") or {}
    for k, v in real.items():
        if isinstance(v, (int, float)):
            出[f"真实/{k}"] = float(v)
    mem = 基线.get("内存") or {}
    for k, v in mem.items():
        if isinstance(v, (int, float)):
            出[f"内存/{k}"] = float(v)
    return 出


def 对比(旧: dict, 新: dict, 噪声: float = 15.0) -> dict:
    """比较两份基线：返回逐指标百分比变化、超噪声清单、回归清单（纯函数）。"""
    甲, 乙 = 取数(旧), 取数(新)
    行, 超噪声, 回归 = [], [], []
    for k in sorted(set(甲) & set(乙)):
        a, b = 甲[k], 乙[k]
        if a == 0:
            continue
        pct = (b - a) / a * 100.0
        行.append({"指标": k, "旧": round(a, 2), "新": round(b, 2),
                  "变化%": round(pct, 1)})
        if abs(pct) > 噪声:
            超噪声.append({"指标": k, "变化%": round(pct, 1)})
            # 耗时类变慢 / 倍数类变小 = 回归；启动/内存/真实耗时都不该涨太多
            if k.endswith("_ms") or k.startswith("启动/") or k.startswith("内存/"):
                if pct > 噪声:
                    回归.append({"指标": k, "变化%": round(pct, 1)})
            elif k.endswith("_倍数") or k.endswith("/几何"):
                if pct < -噪声:
                    回归.append({"指标": k, "变化%": round(pct, 1)})
    return {"行": 行, "超噪声": 超噪声, "回归": 回归, "噪声阈值%": 噪声}


# ---------------------------------------------------------------------------
# 写 / 读 / 主入口
# ---------------------------------------------------------------------------

def 组装(只: set[str] | None = None, 快速: bool = False,
         旧: dict | None = None) -> dict:
    轮数 = 1 if 快速 else 3
    只 = 只 or {"前端", "运行", "启动", "真实负载", "剖面"}
    旧 = 旧 or {}

    日期 = datetime.now().strftime("%Y-%m-%d")
    基线 = {
        "格式": "jishi-arch-baseline",
        "版本": 1,
        "日期": 日期,
        "机器": _机器指纹(),
        "口径": {
            "语料": "tools/bench_frontend.build_source(20700) → 约 20,789 行 / 813 KB（真实语料拼接）",
            "前端": "同一语料；Python 参考 / Rust 原生 / 自举前端三实现，每项多轮取最优（交错）；自举 CLI 含进程启动与 JSON，另给 `--计数`（只算不序列化）",
            "运行": "bench_vs_python.py 19 场景 + bench_vs_rust.py 8 对（重新量）；同机同时段交错、每档多轮取最小；**固定重复表**（见本文件 `CPYTHON固定重复` / `RUST固定重复` 与各场景 `重复`，目标净耗时 300–400ms、启动占比 <15%）；不用动态标定（会把重复估小、启动抬高比值）",
            "启动": "`--version` 与空脚本各 5 次取最小（含进程启动）；内存在本机取峰值工作集 / ru_maxrss（仅真实长负载）",
            "剖面": "rust/target/profile 的 `--features vmprofile` 构建 + `JISHI_PROFILE_OUT`；跑自举前端整编；只写文件不改 stdout/退出码",
            "不改语义": "本基线只测量，不动 oracle/frontend/rust 默认构建、conformance、字节码",
        },
    }

    if "前端" in 只:
        print("[1/5] 前端三实现（Python / Rust / 自举，同一语料）…", flush=True)
        基线["前端"] = 测前端(轮数)
    elif isinstance(旧.get("前端"), dict):
        基线["前端"] = 旧["前端"]

    运行 = {}
    if "运行" in 只:
        print("[2/5] 运行：19 场景 vs CPython + 8 对 vs 原生 Rust（重新量）…", flush=True)
        旧c: dict = {}
        旧r: dict = {}
        if isinstance(旧.get("运行"), dict):
            for r in (旧["运行"].get("vs_cpython") or {}).get("场景", []):
                if r.get("重复") and not r.get("不等价"):
                    旧c[r["名字"]] = r["重复"]
            for r in (旧["运行"].get("vs_rust") or {}).get("场景", []):
                if r.get("重复") and not r.get("不等价"):
                    旧r[r["名字"]] = r["重复"]
        运行["vs_cpython"] = 测对比CPython(轮数, None)
        运行["vs_rust"] = 测对比Rust(轮数, None)
        if isinstance(旧.get("运行"), dict):
            for k in ("真实负载_note",):
                if k in 旧["运行"]:
                    运行[k] = 旧["运行"][k]
    基线["运行"] = 运行 if 运行 else 旧.get("运行", {})

    if "启动" in 只:
        print("[3/5] 启动（--version / 空脚本，各 5 次取最小）…", flush=True)
        基线["启动"], _ = 测启动与内存()
    elif isinstance(旧.get("启动"), dict):
        基线["启动"] = 旧["启动"]

    内存 = dict(旧.get("内存") or {})
    if "真实负载" in 只:
        print("[4/5] 真实负载（对拍.jsh / 批跑.jsh 看排班 / 自举整编 + 峰值内存）…", flush=True)
        real, mem = 测真实负载(轮数=1 if 快速 else 2)
        基线["真实负载"] = real
        内存.update(mem)
    elif isinstance(旧.get("真实负载"), dict):
        基线["真实负载"] = 旧["真实负载"]
    if 内存:
        基线["内存"] = 内存

    if "剖面" in 只:
        print("[5/5] 剖面（vmprofile 宿主跑自举前端整编）…", flush=True)
        基线["剖面"] = 测剖面() or {"不可用": "未产出"}
    elif isinstance(旧.get("剖面"), dict):
        基线["剖面"] = 旧["剖面"]

    return 基线


def 读基线(路径: Path) -> dict:
    try:
        return json.loads(Path(路径).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arch_baseline",
                                 description="M349 执行架构开工底账：三把尺子 + 剖面")
    sub = ap.add_subparsers(dest="命令")
    p测 = sub.add_parser("测", help="测量并（可选）写基线")
    p测.add_argument("--快速", action="store_true", help="每项 1 轮（冒烟用）")
    p测.add_argument("--只", default="", help="只测这些节（逗号分隔：前端,运行,启动,真实负载,剖面）")
    p测.add_argument("--输出", default="", help="写到这份路径（默认 bench/arch_baseline.json）")
    p测.add_argument("--写", action="store_true", help="写回默认基线路径 bench/arch_baseline.json")
    p测.add_argument("--用基线", default="", help="沿用这份基线的重复次数/未测节")
    p对 = sub.add_parser("对比", help="比较两份基线")
    p对.add_argument("旧", help="旧基线 JSON")
    p对.add_argument("新", help="新基线 JSON")
    p对.add_argument("--噪声", type=float, default=15.0)
    a = ap.parse_args(argv)

    if a.命令 == "对比":
        旧 = 读基线(Path(a.旧))
        新 = 读基线(Path(a.新))
        if not 旧 or not 新:
            print("❌ 读不到基线文件", file=sys.stderr)
            return 1
        r = 对比(旧, 新, a.噪声)
        for x in r["行"]:
            print(f"  {x['指标']:<34} {x['旧']:>10} → {x['新']:>10}  {x['变化%']:+6.1f}%")
        print(f"\n超噪声（>{a.噪声:g}%）{len(r['超噪声'])} 项；回归倾向 {len(r['回归'])} 项")
        for x in r["回归"]:
            print(f"  ⚠️ {x['指标']} {x['变化%']:+6.1f}%")
        return 0 if not r["回归"] else 2

    if a.命令 != "测":
        ap.print_help()
        return 0

    if not EXE.is_file():
        print(f"❌ 先构建宿主：cd rust && cargo build --release --locked（缺 {EXE}）",
              file=sys.stderr)
        return 1
    旧路 = Path(a.用基线) if a.用基线 else Path(a.输出 or DEFAULT_OUT)
    if not 旧路.is_absolute():
        旧路 = ROOT / 旧路
    旧 = 读基线(旧路) if 旧路.is_file() else {}
    只 = {x.strip() for x in a.只.split(",") if x.strip()} or None
    if 只:
        允许 = {"前端", "运行", "启动", "真实负载", "剖面"}
        if not 只 <= 允许:
            print(f"❌ --只 里认不得的节：{sorted(只 - 允许)}", file=sys.stderr)
            return 1

    基线 = 组装(只, a.快速, 旧)
    输出 = Path(a.输出) if a.输出 else (DEFAULT_OUT if a.写 else None)
    if 输出:
        if not 输出.is_absolute():
            输出 = ROOT / 输出
        输出.parent.mkdir(parents=True, exist_ok=True)
        输出.write_text(json.dumps(基线, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        print(f"\n已写基线：{输出.relative_to(ROOT) if 输出.is_relative_to(ROOT) else 输出}")
    摘要打印(基线)
    return 0


def 摘要打印(b: dict) -> None:
    fe = b.get("前端") or {}
    if fe:
        print(f"\n前端（{fe.get('语料', {}).get('行数')} 行 / "
              f"{fe.get('语料', {}).get('字节')} 字节 · "
              f"{fe.get('语料', {}).get('token')} token / "
              f"{fe.get('语料', {}).get('ast节点')} AST 节点）")
        for 阶段 in ("词法", "语法", "编译"):
            d = fe.get(阶段) or {}
            if d:
                print(f"  {阶段}: Python {d.get('python_ms')} ms · Rust {d.get('rust_ms')} ms"
                      f" · 自举 {d.get('自举_计数_ms', d.get('自举_cli_ms'))} ms"
                      f" · 自举/Python {d.get('自举_倍数', '—')}x")
    run = b.get("运行") or {}
    cp = run.get("vs_cpython") or {}
    if cp:
        print(f"\n运行 vs CPython：{len(cp.get('场景', []))} 场景 · 几何 {cp.get('几何')}x"
              f" · 最慢 {cp.get('最慢') or '无'}")
    rs = run.get("vs_rust") or {}
    if rs and not rs.get("不可用"):
        print(f"运行 vs 原生 Rust：{len(rs.get('场景', []))} 对 · 几何差 {rs.get('几何')}x"
              f"（越大越慢）")
    elif rs:
        print(f"运行 vs 原生 Rust：{rs.get('不可用')}")
    st = b.get("启动") or {}
    if st:
        print(f"\n启动：--version {st.get('version_ms')} ms · 空脚本 {st.get('空脚本_ms')} ms")
    real = b.get("真实负载") or {}
    if real:
        print("真实负载：" + " · ".join(f"{k}={v}" for k, v in real.items()))
    mem = b.get("内存") or {}
    if mem:
        print("峰值内存： " + " · ".join(f"{k}={v} MB" for k, v in mem.items()))
    prof = b.get("剖面") or {}
    if prof.get("不可用"):
        print(f"剖面：{prof['不可用']}")
    elif prof:
        print(f"剖面：自举整编 {prof.get('墙钟ms')} ms · 指令 {prof.get('指令总数')} · "
              f"热点 Top1={((prof.get('热点') or [{}])[0]).get('函数')}"
              f"（{((prof.get('热点') or [{}])[0]).get('采样占比', 0) * 100:.1f}%）")


if __name__ == "__main__":
    raise SystemExit(main())
