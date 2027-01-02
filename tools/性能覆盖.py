# -*- coding: utf-8 -*-
"""性能覆盖尺子（M380）：按 `jishi 剖析` 的**指令权重**算各执行层可编占比。

## 为什么需要它

0.4.2 的性能闸门只量「跑得多快」，没量「引擎**能覆盖多少**」——于是 Tier 1 只编
纯函数子集、AOT 只覆盖 4 个函数，自举前端 9.5 秒的账一直没人能拆开看。
0.4.3 的 B 段（M384–M387）把「覆盖率」变成硬数字：

| 层 | 口径 | 目标（路径图 §6） |
|---|---|---|
| Tier 1 基线 | 静态落在 `rt.rs::校验子集` 里的函数，按剖析后的**解释器指令数**加权 | 自举前端 ≥60% → ≥85% 权重 |
| Tier 2 数值 | 结构上只含数值指令的函数（**上界**：未判常量值/反馈形） | 记账 |
| AOT 缓存 | 现有 `.jaot`（`selfhost/固定种子/编译.jaot`）函数表里的 code_idx，按同权重查 | 覆盖自举热点 ≥85% 权重 |

## 怎么算

1. 用 `tools/bench_frontend.build_source(20700)` 拼同一份 20,725 行语料；
2. 用 release 宿主跑 `jishi-rs 剖析 selfhost/编译.jsh bench.jsh --不用jit --json`
   （环境：`JISHI_PROFILE_FULL=1` 取全部函数 + `代码号`、`JISHI_IR_DUMP=<文件>`
   取规范 IR、`JISHI_NO_AOT=1` 确保全程走解释器计数）；
3. 对 IR dump 逐函数跑**与 `codegen/rt.rs::校验子集` 同口径**的静态判定
   （允许的 op / op 参数范围 / 终结符；不含猜测——猜测留给 Tier 2）；
4. 按剖析 JSON 的 `自身指令数` 加权，输出占比与前几大未覆盖原因；
5. 若 `.jaot` 存在，解析其函数表（tag 3：`code_idx` 列表）算 AOT 已覆盖权重。

⚠️ 口径边界：
- `--不用jit` 让全部执行都是解释器指令（JIT/AOT 原生码内不逐条计数）；权重对
  后续各处（JIT 已上后）仍是「同一份程序在解释器下的指令分布」——是**静态覆盖
  尺子**，不是「JIT 开了还差多少」。
- 顶层 `<模块>`（代码号 0）是一次性初始化代码，含 `停机`、本来不进 Tier 1 函数
  编译；报告同时给「含顶层」与「排除顶层（函数部分）」两个占比。
- Tier 2 数字是**结构上界**（只判 op 与终结符，没判常量值/形/数据流），只用于
  记账与定方向，不当成「已能特化」的承诺。

用法：
    python tools/性能覆盖.py                      # 摘要打印
    python tools/性能覆盖.py --输出 build/覆盖.json
    python tools/性能覆盖.py --并入 bench/arch_m380.json   # 写进基线「性能覆盖」节
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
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

EXE = ROOT / "rust" / "target" / "release" / (
    "jishi-rs.exe" if os.name == "nt" else "jishi-rs")

# ---------------------------------------------------------------------------
# Tier 1 子集（与 rust/src/codegen/rt.rs::校验子集 同口径，改 Rust 时两边一起看）
# ---------------------------------------------------------------------------

_T1二元 = range(0, 7)      # 0..=6
_T1一元 = range(0, 2)      # 0..=1
_T1比较 = range(0, 6)      # 0..=5


def _arg整数(s: str | None) -> int | None:
    if s is None:
        return None
    try:
        return int(s.strip())
    except ValueError:
        return None


def Tier1判定(函数: dict) -> tuple[bool, str]:
    """按 `校验子集` 的同口径静态判定。返回（可编, 不可编原因）。"""
    if not 函数["块数"]:
        return False, "函数没有任何基本块"
    for 指令 in 函数["指令们"]:
        op, args = 指令
        if op == "常量":
            a = _arg整数(args[0] if args else None)
            if a is None or a < 0:
                return False, "常量签名不符"
        elif op in ("读槽", "写槽"):
            a = _arg整数(args[0] if args else None)
            if a is None or a < 0 or a >= 函数["局部槽数"]:
                return False, f"局部槽越界（{op}）"
        elif op == "读全局":
            a = _arg整数(args[0] if args else None)
            if a is None or a < 0:
                return False, "全局槽号为负"
        elif op == "二元":
            a = _arg整数(args[0] if args else None)
            if a is None or a not in _T1二元:
                return False, "二元运算码不在基线子集"
        elif op == "一元":
            a = _arg整数(args[0] if args else None)
            if a is None or a not in _T1一元:
                return False, "一元运算码不在基线子集"
        elif op == "比较":
            a = _arg整数(args[0] if args else None)
            if a is None or a not in _T1比较:
                return False, "比较码不在基线子集"
        elif op == "真值":
            pass
        elif op in ("进入循环块", "退出块"):
            pass
        else:
            return False, f"操作「{op}」不在 Tier 1 基线子集"
    for 终 in 函数["终结们"]:
        if 终.startswith("停机"):
            return False, "函数含停机"
        if 终.startswith("异常转交"):
            return False, "函数含异常转交"
        if not (终.startswith("跳(") or 终.startswith("条件跳(") or 终.startswith("返回(")):
            return False, f"未知终结符：{终[:12]}"
    return True, ""


def Tier2结构候选(函数: dict) -> bool:
    """Tier 2 的**结构上界**：只看 op 集合与终结符，不判常量值/形/数据流。"""
    for op, args in 函数["指令们"]:
        if op == "常量":
            a = _arg整数(args[0] if args else None)
            if a is None or a < 0:
                return False
        elif op in ("读槽", "写槽"):
            pass
        elif op == "二元":
            a = _arg整数(args[0] if args else None)
            if a is None or not (0 <= a <= 5):
                return False
        elif op == "一元":
            a = _arg整数(args[0] if args else None)
            if a is None or a not in (0, 1):
                return False
        elif op == "比较":
            a = _arg整数(args[0] if args else None)
            if a is None or a not in _T1比较:
                return False
        elif op in ("真值", "进入循环块", "退出块"):
            pass
        else:
            return False
    for 终 in 函数["终结们"]:
        if 终.startswith("跳(") or 终.startswith("条件跳("):
            continue
        if 终.startswith("返回(") and "无" not in 终:
            continue
        return False
    return True


# ---------------------------------------------------------------------------
# IR dump 解析
# ---------------------------------------------------------------------------

_函数行 = re.compile(r"^函数 #(\d+) (.+?) 参数=(\d+) 局部=(\d+) 单元=(\d+) 自由=(\d+) 源PC=(\d+)")
_指令行 = re.compile(r"^(?:.*? = )?([^\s(]+)(?:\(([^)]*)\))? 使用=")


def 解析IR(文本: str) -> list[dict]:
    """把规范 IR 文本解析成函数列表（代码号/名称/op 序列/终结符）。"""
    函数们: list[dict] = []
    当前: dict | None = None
    for 行 in 文本.splitlines():
        m = _函数行.match(行)
        if m:
            当前 = {
                "代码号": int(m.group(1)),
                "名称": m.group(2),
                "参数数": int(m.group(3)),
                "局部槽数": int(m.group(4)),
                "单元数": int(m.group(5)),
                "自由数": int(m.group(6)),
                "块数": 0,
                "指令们": [],
                "终结们": [],
            }
            函数们.append(当前)
            continue
        if 当前 is None:
            continue
        s = 行.strip()
        if s.startswith("块 "):
            当前["块数"] += 1
        elif s.startswith("终结："):
            当前["终结们"].append(s[len("终结："):].strip())
        elif s.startswith("状态 "):
            continue
        elif " 使用=" in 行:
            s2 = 行.strip()
            mm = _指令行.match(s2)
            if mm:
                args = mm.group(2)
                当前["指令们"].append(
                    (mm.group(1), [x.strip() for x in args.split(",")] if args else []))
            else:
                # 兜底：取第一个中文/ASCII 词
                op = re.split(r"[\s(]", s2, maxsplit=1)[0]
                当前["指令们"].append((op, []))
    return 函数们


# ---------------------------------------------------------------------------
# .jaot 函数表解析（tag 3）
# ---------------------------------------------------------------------------

def 读_jaot函数(路径: Path) -> dict:
    """读 `.jaot` 头与函数表：返回 `{"可用": bool, "函数数": n, "代码号们": [...]}`。"""
    try:
        数据 = 路径.read_bytes()
    except OSError as e:
        return {"可用": False, "说明": f"读不到产物：{e}"}
    if len(数据) < 16 + 32 or 数据[:4] != b"JSA1":
        return {"可用": False, "说明": "不是 JSA1 产物"}
    版本, flags, payload_len = struct.unpack_from("<HHI", 数据, 4)
    payload = 数据[16:16 + payload_len]
    if len(payload) != payload_len:
        return {"可用": False, "说明": "载荷长度不符"}
    pos = 0
    段: dict[int, bytes] = {}
    while pos < len(payload):
        if pos + 6 > len(payload):
            return {"可用": False, "说明": "段头截断"}
        tag, res, ln = struct.unpack_from("<BBI", payload, pos)
        if res != 0 or pos + 6 + ln > len(payload):
            return {"可用": False, "说明": "段格式错误"}
        段[tag] = payload[pos + 6:pos + 6 + ln]
        pos += 6 + ln
    if 3 not in 段:
        return {"可用": False, "说明": "缺函数表段"}
    seg = 段[3]
    if len(seg) < 4:
        return {"可用": False, "说明": "函数表截断"}
    n = struct.unpack_from("<I", seg, 0)[0]
    if len(seg) != 4 + n * 37:
        return {"可用": False, "说明": f"函数表长度不符（{len(seg)} vs {4 + n * 37}）"}
    code_idx们 = []
    for i in range(n):
        ci = struct.unpack_from("<I", seg, 4 + i * 37 + 4)[0]
        code_idx们.append(ci)
    return {
        "可用": True,
        "版本": 版本,
        "flags": flags,
        "字节": len(数据),
        "函数数": n,
        "代码号们": code_idx们,
    }


# ---------------------------------------------------------------------------
# 采集与统计
# ---------------------------------------------------------------------------

def _比例(部: int, 总: int) -> float:
    return round(部 / 总 * 100.0, 2) if 总 else 0.0


def 统计(prof: dict, 函数们: list[dict], jaot: dict | None) -> dict:
    """纯函数：由剖析 JSON + IR 函数表 + AOT 信息算出覆盖摘要（可单测）。"""
    ir_by_idx = {f["代码号"]: f for f in 函数们}
    热点 = prof.get("函数热点") or []
    total = int(prof.get("总指令数") or 0)
    热_by_idx = {}
    for h in 热点:
        if "代码号" in h:
            热_by_idx[int(h["代码号"])] = h
    名称一致 = sum(
        1 for i, h in 热_by_idx.items()
        if i in ir_by_idx and ir_by_idx[i]["名称"] == h.get("函数")
    )
    热点指令和 = sum(int(h.get("自身指令数") or 0) for h in 热点)

    t1_ok = {i for i, f in ir_by_idx.items() if Tier1判定(f)[0]}
    t2_ok = {i for i, f in ir_by_idx.items() if Tier2结构候选(f)}

    顶层 = 热_by_idx.get(0)
    顶层指令 = int(顶层["自身指令数"]) if 顶层 else 0
    函数热 = {i: int(h.get("自身指令数") or 0) for i, h in 热_by_idx.items() if i != 0}
    函数总 = sum(函数热.values())

    t1_热 = sum(v for i, v in 函数热.items() if i in t1_ok)
    t2_热 = sum(v for i, v in 函数热.items() if i in t2_ok)
    有指令函数 = set(函数热)
    t1_函数 = sorted(i for i in 函数热 if i in t1_ok)
    t2_函数 = sorted(i for i in 函数热 if i in t2_ok)

    # 未可编原因（按第一处原因归并；每条函数权重相加）
    原因表: dict[str, dict] = {}
    for i, w in 函数热.items():
        f = ir_by_idx.get(i)
        if not f:
            continue
        ok, 因 = Tier1判定(f)
        if ok:
            continue
        d = 原因表.setdefault(因, {"原因": 因, "函数数": 0, "指令数": 0})
        d["函数数"] += 1
        d["指令数"] += w
    原因们 = sorted(原因表.values(), key=lambda x: -x["指令数"])
    for d in 原因们:
        d["权重占比%"] = _比例(d["指令数"], total)

    jaot_out: dict = {"可用": False, "说明": "未指定 .jaot"}
    if jaot is not None:
        jaot_out = dict(jaot)
        if jaot.get("可用"):
            cis = [c for c in jaot["代码号们"] if c in 热_by_idx]
            w = sum(函数热.get(c, 0) for c in cis)
            jaot_out.update({
                "有效代码号们": [c for c in jaot["代码号们"] if c in 热_by_idx],
                "函数名们": [
                    (ir_by_idx.get(c) or {}).get("名称", hot_name(热_by_idx.get(c)))
                    for c in jaot["代码号们"]
                ],
                "指令数": w,
                "权重占比_全程序%": _比例(w, total),
                "权重占比_函数部分%": _比例(w, 函数总),
            })

    return {
        "格式": "jishi-perf-coverage",
        "版本": 1,
        "日期": datetime.now().strftime("%Y-%m-%d"),
        "工作负载": "自举前端整编（selfhost/编译.jsh + bench_frontend 同一份 20,725 行语料，--不用jit 解释器指令权重）",
        "口径": {
            "权重": "`jishi 剖析` 的 `自身指令数`（每函数解释器指令数；JISHI_PROFILE_FULL=1 全量）",
            "Tier1": "静态落在 `codegen/rt.rs::校验子集`（op 集合+参数范围+终结符）的函数，按指令权重加权",
            "Tier2": "结构上界：只判 op 集合与终结符（不判常量值/形/数据流），只记账不承诺",
            "AOT": "`.jaot` 函数表（tag 3）里的 code_idx 按同权重查已覆盖占比",
            "顶层模块": "代码号 0 的 `<模块>` 为一次性初始化，含 `停机` 不进 Tier1 函数编译；另给排除顶层口径",
            "不改语义": "只读剖析/IR/产物，不改引擎行为、字节码或依赖",
        },
        "总指令数": total,
        "热点指令和": 热点指令和,
        "热点头数与总指令一致": 热点指令和 == total,
        "IR函数数": len(函数们),
        "有指令函数数": len(有指令函数),
        "剖析热点头数": len(热点),
        "热点头名称与IR一致数": 名称一致,
        "顶层模块": {
            "代码号": 0,
            "名称": (顶层 or {}).get("函数", "<模块>"),
            "指令数": 顶层指令,
            "权重占比%": _比例(顶层指令, total),
            "含停机不可编": 0 in ir_by_idx and not Tier1判定(ir_by_idx[0])[0],
        },
        "Tier1": {
            "可编函数数": len(t1_函数),
            "有指令函数数": len(有指令函数),
            "静态可编函数数_全部IR": len(t1_ok),
            "指令数": t1_热,
            "权重占比%": _比例(t1_热, total),
            "函数部分权重占比%": _比例(t1_热, 函数总),
            "函数名们": [(ir_by_idx[i]["名称"]) for i in t1_函数],
        },
        "Tier2结构候选": {
            "函数数": len(t2_函数),
            "指令数": t2_热,
            "权重占比%": _比例(t2_热, total),
            "说明": "静态结构上界（未判常量值/形/数据流），仅记账",
        },
        "AOT": jaot_out,
        "未覆盖原因Top": 原因们[:12],
    }


def hot_name(h: dict | None) -> str:
    return (h or {}).get("函数", "?")


def 采集(行数: int = 20700, jaot路径: Path | None = None,
         超时: int = 300) -> tuple[dict, dict]:
    """跑一次剖析 + IR dump，返回（原始 prof、统计）。"""
    if not EXE.is_file():
        raise FileNotFoundError(f"缺 Rust 宿主：{EXE}（先 cd rust && cargo build --release）")
    from tools.bench_frontend import build_source

    src, lines = build_source(行数)
    d = Path(tempfile.mkdtemp(prefix="jishi_cov_"))
    try:
        (d / "bench.jsh").write_text(src, encoding="utf-8", newline="\n")
        env = dict(os.environ)
        env["JISHI_PROFILE_FULL"] = "1"
        env["JISHI_NO_AOT"] = "1"
        env["JISHI_IR_DUMP"] = str(d / "ir.txt")
        if not env.get("JISHI_PKG_ROOTS"):
            env["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")
        t0 = time.perf_counter()
        r = subprocess.run(
            [str(EXE), "剖析", str(ROOT / "selfhost" / "编译.jsh"), "bench.jsh",
             "--不用jit", "--json", "--输出", str(d / "prof.json")],
            cwd=str(d), env=env, capture_output=True, timeout=超时)
        墙钟ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if r.returncode != 0:
            raise RuntimeError(
                f"剖析运行失败（{r.returncode}）：{r.stderr.decode('utf-8', 'replace')[:400]}")
        prof = json.loads((d / "prof.json").read_text(encoding="utf-8"))
        ir文 = (d / "ir.txt").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(d, ignore_errors=True)

    函数们 = 解析IR(ir文)
    jaot = None
    if jaot路径 is not None:
        jaot = 读_jaot函数(jaot路径)
    结果 = 统计(prof, 函数们, jaot)
    结果["语料行数"] = lines
    结果["剖析墙钟ms"] = 墙钟ms
    return prof, 结果


def 摘要打印(结果: dict) -> None:
    print(f"性能覆盖尺子 · {结果['工作负载']}")
    print(f"  语料 {结果['语料行数']} 行 · 剖析墙钟 {结果['剖析墙钟ms']} ms · "
          f"总指令 {结果['总指令数']} · 有指令函数 {结果['有指令函数数']} / IR 函数 {结果['IR函数数']}")
    if not 结果["热点头数与总指令一致"]:
        print(f"  ⚠️ 热点指令和 {结果['热点指令和']} ≠ 总指令数 {结果['总指令数']}"
              "（JISHI_PROFILE_FULL 没生效？）")
    顶 = 结果["顶层模块"]
    print(f"  顶层 <模块>：{顶['指令数']} 条（{顶['权重占比%']}%）")
    t1 = 结果["Tier1"]
    print(f"  Tier 1 可编：{t1['可编函数数']} 个函数 · {t1['指令数']} 条 · "
          f"权重 {t1['权重占比%']}%（排除顶层 {t1['函数部分权重占比%']}%）")
    t2 = 结果["Tier2结构候选"]
    print(f"  Tier 2 结构候选（上界）：{t2['函数数']} 个函数 · {t2['指令数']} 条 · 权重 {t2['权重占比%']}%")
    a = 结果.get("AOT") or {}
    if a.get("可用"):
        print(f"  AOT 缓存：{a['函数名们']} · {a['指令数']} 条 · "
              f"权重 {a['权重占比_全程序%']}%（排除顶层 {a['权重占比_函数部分%']}%）")
    elif a:
        print(f"  AOT 缓存：{a.get('说明', '不可用')}")
    print("  未可编原因 Top：")
    for x in 结果["未覆盖原因Top"][:8]:
        print(f"    {x['权重占比%']:5.2f}%  {x['函数数']:3} 函数  {x['指令数']:>10}  {x['原因']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="性能覆盖",
                                 description="M380 性能覆盖尺子：按剖析指令权重算 Tier1/Tier2/AOT 可编占比")
    ap.add_argument("--行数", type=int, default=20700, help="语料目标行数（默认 20700 → 约 20,725 行）")
    ap.add_argument("--jaot", default=str(ROOT / "selfhost" / "固定种子" / "编译.jaot"),
                    help="AOT 缓存产物路径（默认自举编译缓存）")
    ap.add_argument("--输出", default="", help="把结果 JSON 写到这个路径")
    ap.add_argument("--并入", default="", help="把结果写进这份基线 JSON 的「性能覆盖」节（如 bench/arch_m380.json）")
    ap.add_argument("--json", action="store_true", help="stdout 直接打印 JSON（不打印摘要）")
    a = ap.parse_args(argv)

    jaot = Path(a.jaot)
    if not jaot.is_absolute():
        jaot = ROOT / jaot
    try:
        _prof, 结果 = 采集(a.行数, jaot)
    except Exception as e:                                 # noqa: BLE001
        print(f"❌ {e}", file=sys.stderr)
        return 1

    if a.输出:
        p = Path(a.输出)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(结果, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写覆盖结果：{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}")
    if a.并入:
        p = Path(a.并入)
        if not p.is_absolute():
            p = ROOT / p
        基线 = json.loads(p.read_text(encoding="utf-8"))
        基线["性能覆盖"] = 结果
        p.write_text(json.dumps(基线, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已并入基线：{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}（性能覆盖）")
    if a.json:
        print(json.dumps(结果, ensure_ascii=False, indent=2))
    else:
        摘要打印(结果)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
