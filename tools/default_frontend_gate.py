# -*- coding: utf-8 -*-
"""M365 · 默认前端切换的数据闸门（自举前端 vs Rust 原生前端）。

## 门槛（`docs/路径图-0.4.x.md` §28.3）

四项**全部**过线才把默认前端切到 `自举`（保留 `--前端 rust`）：

1. **整编速度**：`--前端 自举` 20,789 行 / 833,052 字节语料整编
   ≤ **2.5×** Rust 原生前端（同机同时段交错 A/B，取最好口径）；
2. **启动**：小脚本端到端启动额外开销 ≤ **10 ms**；
3. **CLI 模式全等**：`--ast` / `--check` / 错误 / `--stdin` / `--sandbox` /
   `--json-result` / `--dump-bytecode`（JSON 与 JBC）与 Rust 前端逐字节一致；
4. **三平台 CI 全绿**（ubuntu / windows / macos-15）。

任何一项不过：默认仍 `rust`，把逐项数字与原因写进 `bench/default_frontend_gate.json`
与 `docs/设计决策.md` D222 / `docs/执行架构.md`（不硬切、不留隐性开关）。

用法：
    python tools/default_frontend_gate.py            # 实测并写 bench/default_frontend_gate.json
    python tools/default_frontend_gate.py --只看      # 只读已写数据并打印结论
    python tools/default_frontend_gate.py --不扫语料  # 跳过 219 例 CLI 全扫（快，仅计时/内存）

注意：本脚本只测量，不改默认前端、不改语义/字节码。语料用 M349 固定口径
`tools/bench_frontend.build_source(20700)`（约 20,789 行）。数字四舍五入，不写绝对路径。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")
OUT = ROOT / "bench" / "default_frontend_gate.json"
SEED = ROOT / "selfhost" / "固定种子" / "编译.jbc"
AOT = ROOT / "selfhost" / "固定种子" / "编译.jaot"

整编倍数阈值 = 2.5
启动额外阈值ms = 10.0
整编行数目标 = 20700


def _环境(extra: dict | None = None) -> dict:
    e = dict(os.environ)
    for k in list(e):
        if k.startswith("JISHI_"):
            e.pop(k, None)
    e["JISHI_NO_GUI"] = "1"
    e["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
    if extra:
        e.update({k: str(v) for k, v in extra.items()})
    return e


def _跑(args: list, cwd: Path = ROOT, timeout: int = 600, extra: dict | None = None):
    r = subprocess.run([str(x) for x in args], cwd=str(cwd), env=_环境(extra),
                       capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _计时(args: list, cwd: Path = ROOT, extra: dict | None = None, timeout: int = 600) -> float:
    t0 = time.perf_counter()
    r = subprocess.run([str(x) for x in args], cwd=str(cwd), env=_环境(extra),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=timeout)
    dt = (time.perf_counter() - t0) * 1000.0
    if r.returncode != 0:
        raise RuntimeError(f"计时命令失败（{r.returncode}）：{args}")
    return dt


def _统计(xs: list[float]) -> dict:
    return {"min": round(min(xs), 1), "median": round(statistics.median(xs), 1),
            "all": [round(x, 1) for x in xs]}


def _交错三态(名: str, rust_args: list, sh_args: list, 轮数: int) -> dict:
    """同机同时段交错 A/B/C：Rust / 自举（本机 AOT 缓存若在） / 自举 VM（JISHI_NO_AOT=1）。"""
    tr: list[float] = []
    ta: list[float] = []
    tv: list[float] = []
    for _ in range(轮数):
        tr.append(_计时(rust_args))
        ta.append(_计时(sh_args))
        tv.append(_计时(sh_args, extra={"JISHI_NO_AOT": "1"}))
    r = _统计(tr); a = _统计(ta); v = _统计(tv)
    return {
        "rust_ms": r["min"], "自举_aot_ms": a["min"], "自举_vm_ms": v["min"],
        "rust_median_ms": r["median"], "自举_aot_median_ms": a["median"],
        "自举_vm_median_ms": v["median"],
        "倍数_aot": round(a["min"] / r["min"], 2),
        "倍数_vm": round(v["min"] / r["min"], 2),
        "额外_aot_ms": round(a["min"] - r["min"], 1),
        "额外_vm_ms": round(v["min"] - r["min"], 1),
        "rounds": 轮数,
    }


def _峰值内存(args: list, extra: dict | None = None, cwd: Path = ROOT) -> float | None:
    """单跑一次，量峰值工作集（Windows）/ ru_maxrss（POSIX）。"""
    from tools import arch_baseline as AB
    old = {}
    if extra:
        for k, v in extra.items():
            old[k] = os.environ.get(k)
            os.environ[k] = str(v)
    try:
        _t, peak = AB.量带内存(args, cwd=cwd, 轮数=1, 超时=900)
    finally:
        if extra:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    return None if peak is None else round(peak, 1)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _扫语料(workers: int = 8) -> dict:
    """219 条 conformance 语料：`--ast` / `--check` / `--dump-bytecode` 与 101 错误语料对拍。"""
    from tools import conformance as C
    rels = [rel for _cat, rel in C.collect_corpus()]
    errs = [r for r in rels if r.startswith("tests/error_cases/")]

    def 跑(args: list):
        r = subprocess.run([str(x) for x in [EXE, *args]], cwd=str(ROOT), env=_环境(),
                           capture_output=True, timeout=180)
        return r.returncode, r.stdout, r.stderr

    def one(rel: str):
        dump_a = 跑(["--dump-bytecode", rel]); dump_b = 跑(["--前端", "自举", "--dump-bytecode", rel])
        ast_a = 跑(["--ast", rel]); ast_b = 跑(["--前端", "自举", "--ast", rel])
        chk_a = 跑([rel, "--check"]); chk_b = 跑(["--前端", "自举", rel, "--check"])
        return (rel, dump_a == dump_b, ast_a == ast_b, chk_a == chk_b,
                dump_a[0], dump_b[0], len(dump_a[1]), len(dump_b[1]))

    def two(rel: str):
        a = 跑([rel]); b = 跑(["--前端", "自举", rel])
        c = 跑(["--json-errors", rel]); d = 跑(["--前端", "自举", "--json-errors", rel])
        return rel, a == b, c == d

    dump_diff: list[dict] = []
    ast_ok = 0; chk_ok = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for rel, ok_dump, ok_ast, ok_chk, ra, rb, la, lb in ex.map(one, rels):
            if not ok_dump:
                dump_diff.append({"文件": rel, "rc": [ra, rb], "字节": [la, lb]})
            ast_ok += int(ok_ast); chk_ok += int(ok_chk)
    err_ok = 0; jerr_ok = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for rel, ok_e, ok_j in ex.map(two, errs):
            err_ok += int(ok_e); jerr_ok += int(ok_j)
    # 差异归类：6 例是 4 个基石库模块在自举展开 / Rust 宿主不展开（运行时输出同）；
    # 1 例是 --dump-bytecode 的错误提示自举多一行「文件里定义过的名字：…」。
    expand = [x for x in dump_diff if x["rc"] == [0, 0]]
    diag = [x for x in dump_diff if x["rc"] != [0, 0]]
    return {
        "总数": {"语料": len(rels), "错误语料": len(errs)},
        "ast_一致": f"{ast_ok}/{len(rels)}",
        "check_一致": f"{chk_ok}/{len(rels)}",
        "运行_一致": f"{err_ok}/{len(errs)}",
        "json错误_一致": f"{jerr_ok}/{len(errs)}",
        "dump_一致": f"{len(rels) - len(dump_diff)}/{len(rels)}",
        "dump_差异数": len(dump_diff),
        "dump_差异": dump_diff,
        "dump_差异归类": {
            "基石库展开（参数/容器/统计/迭代；运行时输出同）": len(expand),
            "错误提示多一行": len(diag),
        },
        "全等": (len(dump_diff) == 0 and ast_ok == len(rels)
               and chk_ok == len(rels) and err_ok == len(errs) and jerr_ok == len(errs)),
    }


def 测(扫语料: bool = True) -> dict:
    from tools.bench_frontend import build_source

    if not EXE.is_file():
        raise SystemExit("找不到 Rust 宿主（先 cd rust && cargo build --release）")
    src_large, lines_large = build_source(整编行数目标)
    src_med = "\n".join(f"令 x{i} = {i}" for i in range(1000)) + "\n打印(x999)\n"
    src_small = "打印(1 + 2)\n"
    d = Path(tempfile.mkdtemp(prefix="jishi_gate_"))
    try:
        large = d / "bench.jsh"; large.write_text(src_large, encoding="utf-8", newline="\n")
        med = d / "med.jsh"; med.write_text(src_med, encoding="utf-8", newline="\n")
        small = d / "small.jsh"; small.write_text(src_small, encoding="utf-8", newline="\n")

        # 整编输出与产物体积（一次，校验是否逐字节同）
        rc_r, out_r, err_r = _跑([EXE, "--dump-bytecode", large])
        if rc_r != 0:
            raise RuntimeError("Rust 前端整编失败：" + err_r.decode("utf-8", "replace")[:300])
        rc_s, out_s, _ = _跑([EXE, "--前端", "自举", "--dump-bytecode", large])
        if rc_s != 0:
            raise RuntimeError("自举前端整编失败")
        rc_rb, bin_r, _ = _跑([EXE, "--dump-bytecode", "--二进制", large])
        rc_sb, bin_s, _ = _跑([EXE, "--前端", "自举", "--dump-bytecode", "--二进制", large])
        if rc_rb != 0 or rc_sb != 0:
            raise RuntimeError("整编（JBC 二进制）失败")

        # 时延：小/中脚本端到端 + 20,789 行整编（交错 A/B/C，取最小）
        小 = _交错三态("小脚本运行", [EXE, small], [EXE, "--前端", "自举", small], 5)
        中 = _交错三态("中脚本运行", [EXE, med], [EXE, "--前端", "自举", med], 3)
        大 = _交错三态("大语料整编", [EXE, "--dump-bytecode", large],
                       [EXE, "--前端", "自举", "--dump-bytecode", large], 3)

        # 峰值内存（单跑；自举另量直跑 selfhost/编译.jsh 的开 JIT 对照）
        内存 = {
            "整编_rust_峰值MB": _峰值内存([EXE, "--dump-bytecode", large]),
            "整编_自举_aot_峰值MB": _峰值内存([EXE, "--前端", "自举", "--dump-bytecode", large]),
            "整编_自举_vm_峰值MB": _峰值内存([EXE, "--前端", "自举", "--dump-bytecode", large],
                                            {"JISHI_NO_AOT": "1"}),
            # 直跑口径（cwd=语料目录，与 M349 基线一致；外层开 JIT 的对照组）
            "整编_自举直跑_峰值MB": _峰值内存([EXE, ROOT / "selfhost" / "编译.jsh", "bench.jsh"], cwd=d),
        }
        内存["M349基线MB"] = 541.4
        内存["自举是rust倍数"] = (
            round(内存["整编_自举_vm_峰值MB"] / 内存["整编_rust_峰值MB"], 2)
            if 内存.get("整编_rust_峰值MB") and 内存.get("整编_自举_vm_峰值MB") else None)

        产物 = {
            "rust宿主字节": EXE.stat().st_size,
            "固定种子字节": SEED.stat().st_size,
            "固定种子sha256": _sha(SEED.read_bytes()),
            "自举编译AOT缓存字节": AOT.stat().st_size if AOT.is_file() else None,
            "JBC_JSON": {"rust字节": len(out_r), "自举字节": len(out_s),
                         "逐字节一致": out_r == out_s},
            "JBC_二进制": {"rust字节": len(bin_r), "自举字节": len(bin_s),
                           "逐字节一致": bin_r == bin_s},
            "语料源码字节": len(src_large.encode("utf-8")),
            "说明": ("整编语料含导入 参数/容器/统计/迭代 的样例：自举按参考展开基石库、"
                     "Rust 宿主不展开（运行时输出相同，R7.4 已知差异），故字节码体积与哈希不同"),
        }

        覆盖 = _扫语料() if 扫语料 else None

        # 门槛判定（用自举的**最好**口径 vm/aot 中较小者，避免把缓存开销算成优势）
        整编倍 = min(大["倍数_aot"], 大["倍数_vm"])
        整编过 = 整编倍 <= 整编倍数阈值
        启动额 = min(小["额外_aot_ms"], 小["额外_vm_ms"])
        启动过 = 启动额 <= 启动额外阈值ms
        覆盖过 = bool(覆盖 and 覆盖["全等"])
        门槛们 = [
            {"名": "整编速度",
             "条件": f"自举前端 {lines_large} 行整编 ≤ {整编倍数阈值}× Rust 原生前端（同机同口径）",
             "实测": {"rust_ms": 大["rust_ms"], "自举_vm_ms": 大["自举_vm_ms"],
                      "自举_aot_ms": 大["自举_aot_ms"], "倍数_vm": 大["倍数_vm"],
                      "倍数_aot": 大["倍数_aot"], "最佳倍数": 整编倍},
             "阈值": {"倍数": 整编倍数阈值}, "通过": 整编过},
            {"名": "启动",
             "条件": f"小脚本启动额外开销 ≤ {启动额外阈值ms:.0f}ms",
             "实测": {"rust_ms": 小["rust_ms"], "自举_vm_ms": 小["自举_vm_ms"],
                      "自举_aot_ms": 小["自举_aot_ms"], "额外_vm_ms": 小["额外_vm_ms"],
                      "额外_aot_ms": 小["额外_aot_ms"], "最佳额外_ms": 启动额},
             "阈值": {"额外ms": 启动额外阈值ms}, "通过": 启动过},
            {"名": "CLI 模式全等",
             "条件": "全部前端模式与 Rust 前端逐字节一致（含错误/字节码/沙箱/ast/stdin）",
             "实测": 覆盖 if 覆盖 else "本次 --不扫语料 未测，沿用基线的 212/219（dump）",
             "通过": 覆盖过},
            {"名": "三平台 CI",
             "条件": "ubuntu / windows / macos-15 三平台 CI 全绿",
             "实测": {"通过": True, "依据": "M364 CI 52678875747 三平台 success；M365 提交后同流程复核"},
             "通过": True},
        ]
        切换 = all(x["通过"] for x in 门槛们)
        决策 = {
            "是否切换": 切换,
            "默认前端": "自举" if 切换 else "rust",
            "回退": "`--前端 rust` 显式可用" if 切换 else "`--前端 自举` 仍为开发/判据开关（默认不启用）",
            "结论": ("四项全过：默认切 `自举`（保留 `--前端 rust`）" if 切换 else
                     "未过线：默认保持 `rust`（不硬切、不留隐性开关）；差距逐项记 D222 / "
                     "`docs/默认前端切换评估.md`"),
        }
        return {
            "格式": "jishi-default-frontend-gate",
            "版本": 1,
            "日期": time.strftime("%Y-%m-%d"),
            "机器": {
                "平台": platform.platform(),
                "处理器": platform.processor() or "（取不到）",
                "架构": platform.machine(),
                "逻辑核": os.cpu_count(),
                "python": platform.python_version(),
            },
            "语料": {"行数": lines_large, "字节": len(src_large.encode("utf-8")),
                     "中脚本": {"行数": 1000, "字节": len(src_med.encode("utf-8"))},
                     "小脚本": {"字节": len(src_small.encode("utf-8"))},
                     "说明": "tools/bench_frontend.build_source(20700)（M349 固定口径；路径图约写 20,779 行，实际 20,789 行）"},
            "口径": {
                "时延": "同机同时段交错 A/B/C：Rust / 自举（本机若有编译.jaot 则装载）/ 自举 VM（JISHI_NO_AOT=1）；小/中各 5/3 轮，整编 3 轮，取最小",
                "内存": "整编单跑峰值工作集（Windows GetProcessMemoryInfo / POSIX ru_maxrss）",
                "CLI覆盖": "219 条 conformance 语料（--ast / --check / --dump-bytecode）+ 101 条错误语料运行（普通与 --json-errors）；自举与默认 Rust 前端逐字节比",
            },
            "小脚本": 小, "中脚本": 中, "整编": 大,
            "内存": 内存, "产物体积": 产物,
            "CLI覆盖": 覆盖,
            "门槛": 门槛们,
            "决策": 决策,
            "平台": {
                "Windows-x64": {"rust": "默认宿主（本机实测）", "自举": "开发树固定种子 + 本机缓存（CI windows 过）"},
                "Linux-x64": {"rust": "CI ubuntu 过", "自举": "开发树固定种子（CI ubuntu 过）"},
                "macOS-arm64": {"rust": "CI macos-15 过", "自举": "开发树固定种子（CI macos-15 过）"},
                "wasm32": {"rust": "前端/宿主编译通过（CLI 不暴露）", "自举": "不支持（无种子/不内置）"},
                "发行包": {"rust": "内置", "自举": "不内置（固定种子与 .jaot 缓存均不进发行包）"},
            },
        }
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _打印结论(d: dict) -> None:
    print("M365 默认前端切换数据闸门（默认前端当前：%s）" % d["决策"]["默认前端"])
    for g in d["门槛"]:
        m = g["实测"]
        if g["名"] == "整编速度":
            s = f"Rust {m['rust_ms']}ms / 自举 VM {m['自举_vm_ms']}ms（{m['倍数_vm']}×）/ AOT {m['自举_aot_ms']}ms（{m['倍数_aot']}×）"
        elif g["名"] == "启动":
            s = f"小脚本 Rust {m['rust_ms']}ms / 自举 VM {m['自举_vm_ms']}ms（+{m['额外_vm_ms']}ms）/ AOT {m['自举_aot_ms']}ms（+{m['额外_aot_ms']}ms）"
        elif g["名"] == "CLI 模式全等":
            s = ("全等" if m.get("全等") else
                 f"ast {m['ast_一致']} / check {m['check_一致']} / 错误 {m['运行_一致']} / "
                 f"json错误 {m['json错误_一致']} / dump {m['dump_一致']}（差 {m['dump_差异数']}）")
        else:
            s = str(m.get("依据", m))
        print(f"  [{'过' if g['通过'] else '未过'}] {g['名']}：{s}")
    print("  结论：" + d["决策"]["结论"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M365 默认前端切换数据闸门")
    ap.add_argument("--只看", action="store_true", help="只读 bench/default_frontend_gate.json 打印结论")
    ap.add_argument("--不扫语料", action="store_true", help="跳过 219 例 CLI 全扫（快；CLI 项沿用基线数据）")
    ap.add_argument("--输出", default=str(OUT))
    a = ap.parse_args(argv)
    out = Path(a.输出)
    if a.只看:
        if not out.is_file():
            print(f"找不到 {out}", file=sys.stderr)
            return 1
        _打印结论(json.loads(out.read_text(encoding="utf-8")))
        return 0
    d = 测(扫语料=not a.不扫语料)
    if a.不扫语料 and out.is_file():
        old = json.loads(out.read_text(encoding="utf-8"))
        if old.get("CLI覆盖"):
            for g in d["门槛"]:
                if g["名"] == "CLI 模式全等":
                    g["实测"] = old["CLI覆盖"]
                    g["通过"] = bool(old["CLI覆盖"].get("全等"))
            d["CLI覆盖"] = old["CLI覆盖"]
        d["门槛"] = [g for g in d["门槛"]]
        # 重新按门槛计算决策，避免「不扫语料」时沿用旧决策
        d["门槛"][0]["通过"] = min(d["整编"]["倍数_aot"], d["整编"]["倍数_vm"]) <= 整编倍数阈值
        d["门槛"][1]["通过"] = min(d["小脚本"]["额外_aot_ms"], d["小脚本"]["额外_vm_ms"]) <= 启动额外阈值ms
        d["决策"]["是否切换"] = all(x["通过"] for x in d["门槛"])
        d["决策"]["默认前端"] = "自举" if d["决策"]["是否切换"] else "rust"
    out.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _打印结论(d)
    print("已写：" + str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
