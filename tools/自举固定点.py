#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M331 自举固定点：固定种子快照 + S1 == S2 == S3 + `--前端 自举` 的判据工具。

## 固定种子是什么

自举不能「新版编新版」。M330 收工时（D186）由 **Rust 前端 + 宿主**把
`selfhost/编译.jsh` 编成的一枚 JBC v1 字节码（S1），连同「冻结时的自举源码和
Rust 前端源码摘要」一起冻结在 `selfhost/固定种子/`：

- `编译.jbc`：固定种子本体（JBC v1；跨平台逐字节相同）；
- `种子.json`：清单（种子 sha256/字节数、`selfhost/*.jsh` 哈希、`frontend/src`
  哈希、生成宿主摘要）。**不随之后的提交漂移** —— 自举源码或 Rust 前端变了而
  种子没重冻时，本工具与 `--前端 自举` 都会**明确报「已过期」**，不静默跳过。

## 固定点验证链（路径图 §17.7）

1. **S1** = 固定种子（由 Rust 前端编译 `selfhost/` 前端源码得到的 JBC）；
2. **S2** = 用 Rust VM 运行 S1，编译 `selfhost/编译.jsh` → JBC；
3. **S3** = 用 Rust VM 运行 S2，编译 `selfhost/编译.jsh` → JBC；
4. 断言 **S1 == S2 == S3 逐字节相同**（固定点），且当前 Rust 前端重编
   `selfhost/编译.jsh` 仍等于 S1；`--全语料` 再用种子编译器跑 219 条 conformance
   语料，与冻结基线（Rust 前端输出）逐字段比对。

## 用法

    python tools/自举固定点.py                 # 校验固定点链
    python tools/自举固定点.py --全语料         # 追加：种子编译器跑 219 语料对比基线
    python tools/自举固定点.py --冻结           # 重新冻结固定种子（仅取种时手动跑）
    python tools/自举固定点.py --差异 A.jbc B.jbc   # 定位第一处指令级差异
    python tools/自举固定点.py --帮助

⚠️ `--冻结` 会改写 `selfhost/固定种子/`（正常情况下**不需要**跑）：只有在
`selfhost/` 或 Rust 前端**有意**变更、且按最终口径重新验收固定点时才执行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from oracle.jishi import jbc as JBC                            # noqa: E402
from oracle.jishi import opcodes as O                          # noqa: E402

种子目录 = Path("selfhost") / "固定种子"
种子文件名 = "编译.jbc"
清单文件名 = "种子.json"
源码文件 = ["selfhost/编译.jsh", "selfhost/词法.jsh", "selfhost/语法.jsh"]
前端文件 = "frontend"


class 固定点错误(RuntimeError):
    """固定点校验失败（中文可操作；CLI 打出来退 1）。"""


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha256文件(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _sha256源文件(path: Path) -> tuple[str, int]:
    """文本源码哈希：**先把 CRLF 归一成 LF** 再算（跨平台检出换行不同，内容才算数）。"""
    b = path.read_bytes().replace(b"\r\n", b"\n")
    return _sha256_bytes(b), len(b)


def _宿主路径() -> Path:
    """Rust 宿主可执行文件（`rust/target/release/jishi-rs[.exe]`）。"""
    env = os.environ.get("JISHI_RS", "").strip()
    if env:
        return Path(env)
    name = "jishi-rs.exe" if os.name == "nt" else "jishi-rs"
    return ROOT / "rust" / "target" / "release" / name


def _运行(参: list[str], cwd: Path = ROOT, timeout: int = 600) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["JISHI_NO_GUI"] = "1"
    return subprocess.run(
        [str(x) for x in 参], cwd=str(cwd), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def _前端文件表(root: Path) -> dict[str, str]:
    """Rust 前端源码快照表：`frontend/Cargo.toml` + `frontend/src/*.rs`。"""
    base = root / 前端文件
    out: dict[str, str] = {}
    cargo = base / "Cargo.toml"
    if cargo.is_file():
        out["frontend/Cargo.toml"] = _sha256源文件(cargo)[0]
    src = base / "src"
    if src.is_dir():
        for p in sorted(src.glob("*.rs")):
            out[p.relative_to(root).as_posix()] = _sha256源文件(p)[0]
    return out


def _前端聚合(file_map: dict[str, str]) -> str:
    """前端源码聚合摘要：按路径排序的 `路径\\t哈希\\n` 的 sha256。"""
    text = "".join(f"{k}\t{v}\n" for k, v in sorted(file_map.items()))
    return _sha256_bytes(text.encode("utf-8"))


def _自举源表(root: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for rel in 源码文件:
        p = root / rel
        if not p.is_file():
            raise 固定点错误(f"固定种子校验失败：找不到自举源码「{rel}」")
        值, 长 = _sha256源文件(p)
        out[rel] = {"sha256": 值, "字节": 长}
    return out


def 读种子清单(root: Path = ROOT) -> tuple[dict[str, Any], bytes]:
    """读取并校验固定种子清单 + 种子文件（缺失/过期 → 明确报错）。"""
    目录 = root / 种子目录
    seed_path = 目录 / 种子文件名
    manifest_path = 目录 / 清单文件名
    if not seed_path.is_file():
        raise 固定点错误(
            f"固定种子缺失：找不到「{种子目录.as_posix()}/{种子文件名}」。"
            "这是 M331 冻结的开发树快照；请勿删。需要重建时跑 "
            "`python tools/自举固定点.py --冻结`（并核对 S1==S2==S3）。")
    if not manifest_path.is_file():
        raise 固定点错误(
            f"固定种子清单缺失：找不到「{种子目录.as_posix()}/{清单文件名}」。"
            "没有清单就无法判定种子是否过期（不能静默跳过）。")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise 固定点错误(f"固定种子清单读不了（不是合法 JSON）：{e}") from e
    if not isinstance(manifest, dict) or manifest.get("格式") != "jishi-selfhost-seed":
        raise 固定点错误("固定种子清单格式不对（`格式` 应为 `jishi-selfhost-seed`）")
    seed = seed_path.read_bytes()
    项 = manifest.get("种子")
    if not isinstance(项, dict) or not isinstance(项.get("sha256"), str):
        raise 固定点错误("固定种子清单缺少 `种子.sha256` 字段")
    实际 = _sha256_bytes(seed)
    if 实际 != 项["sha256"]:
        raise 固定点错误(
            f"固定种子已过期或被改过：`{种子目录.as_posix()}/{种子文件名}` 的 sha256 "
            f"实际 {实际}，清单记录 {项['sha256']}。"
            "（种子不随提交漂移；若有意改动请重冻并重新核对固定点）")
    if "字节" in 项 and 项["字节"] != len(seed):
        raise 固定点错误(
            f"固定种子已过期或被改过：字节数期望 {项['字节']}，实际 {len(seed)}")
    if not seed.startswith(b"JBC1"):
        raise 固定点错误("固定种子不是 JBC v1 字节码（魔数不是 JBC1）")
    # 自举源码（冻结后改过 = 种子过期，不能静默继续）
    源表 = manifest.get("自举源")
    if not isinstance(源表, dict):
        raise 固定点错误("固定种子清单缺少 `自举源` 字段")
    for rel in 源码文件:
        项 = 源表.get(rel)
        if not isinstance(项, dict) or not isinstance(项.get("sha256"), str):
            raise 固定点错误(f"固定种子清单缺少自举源「{rel}」的哈希")
        p = root / rel
        if not p.is_file():
            raise 固定点错误(f"自举源缺失：找不到「{rel}」")
        实际 = _sha256源文件(p)[0]
        if 实际 != 项["sha256"]:
            raise 固定点错误(
                f"固定种子已过期：`{rel}` 与冻结时不一致（清单 {项['sha256']}，实际 {实际}）。"
                "自举源码变了就要按最终口径重新验收固定点并重冻种子。")
    # Rust 前端源码（快照摘要；变化 → 种子过期）
    前端 = manifest.get("Rust前端")
    if not isinstance(前端, dict) or not isinstance(前端.get("聚合sha256"), str):
        raise 固定点错误("固定种子清单缺少 `Rust前端.聚合sha256` 字段")
    现在前端 = _前端文件表(root)
    现在聚合 = _前端聚合(现在前端)
    if 现在聚合 != 前端["聚合sha256"]:
        差异 = next(
            (k for k in sorted(set(现在前端) | set(前端.get("文件") or {}))
             if 现在前端.get(k) != (前端.get("文件") or {}).get(k)),
            "（文件清单不同）")
        raise 固定点错误(
            f"固定种子已过期：Rust 前端源码在冻结后发生变化（第一处：`{差异}`；"
            f"清单聚合 {前端['聚合sha256']}，实际 {现在聚合}）。"
            "固定点验收须在最终语法/字节码/诊断口径下重做并重冻种子。")
    return manifest, seed


def _解码描述(b: bytes) -> Any:
    try:
        return JBC.loads_jbc(b)
    except Exception:                                            # noqa: BLE001
        return None


def _指令字段名(i: int) -> str:
    return ("op", "a", "b", "c", "line", "col")[i]


def 定位差异(a: bytes, b: bytes) -> str:
    """定位两份字节码产物的**第一处差异到指令级**（不是只说「不一样」）。"""
    if a == b:
        return "相同（逐字节一致）"
    头 = ""
    if len(a) != len(b):
        头 = f"字节数不同：左 {len(a)}，右 {len(b)}；"
    ma, mb = _解码描述(a), _解码描述(b)
    if ma is None or mb is None:
        n = min(len(a), len(b))
        off = next((i for i in range(n) if a[i] != b[i]), n)
        va = a[off] if off < len(a) else None
        vb = b[off] if off < len(b) else None
        fa = f"0x{va:02x}" if va is not None else "<缺>"
        fb = f"0x{vb:02x}" if vb is not None else "<缺>"
        return f"{头}第一处字节差：偏移 {off}（左 {fa} / 右 {fb}）"
    段: list[str] = []
    for 名 in ("filename", "main", "names", "kw_names", "consts"):
        va, vb = getattr(ma, 名), getattr(mb, 名)
        if va != vb:
            if isinstance(va, list) and isinstance(vb, list):
                n = min(len(va), len(vb))
                i = next((i for i in range(n) if va[i] != vb[i]), n)
                段.append(f"`{名}` 第 {i} 项不同（左 {va[i] if i < len(va) else '<缺>'} / "
                         f"右 {vb[i] if i < len(vb) else '<缺>'}）")
            else:
                段.append(f"`{名}` 不同（左 {va!r} / 右 {vb!r}）")
    if len(ma.codes) != len(mb.codes):
        段.append(f"代码对象个数不同（左 {len(ma.codes)} / 右 {len(mb.codes)}）")
    代码字段 = ("name", "params", "param_idx", "param_local", "param_cell",
                "param_kind", "nlocals", "local_names", "cellvars", "freevars",
                "firstlineno", "local_hints", "src_file", "src_start")
    for ci in range(min(len(ma.codes), len(mb.codes))):
        ca, cb = ma.codes[ci], mb.codes[ci]
        头标 = f"代码 #{ci}「{ca.name}」"
        for 名 in 代码字段:
            va, vb = getattr(ca, 名), getattr(cb, 名)
            if va != vb:
                段.append(f"{头标} 的 `{名}` 不同（左 {va!r} / 右 {vb!r}）")
        if len(ca.instrs) != len(cb.instrs):
            段.append(f"{头标} 的指令条数不同（左 {len(ca.instrs)} / 右 {len(cb.instrs)}）")
        for ii in range(min(len(ca.instrs), len(cb.instrs))):
            ia, ib = ca.instrs[ii], cb.instrs[ii]
            ta = (ia.op, ia.a, ia.b, ia.c, ia.line, ia.col)
            tb = (ib.op, ib.a, ib.b, ib.c, ib.line, ib.col)
            if ta != tb:
                for fi, (va, vb) in enumerate(zip(ta, tb)):
                    if va != vb:
                        名 = _指令字段名(fi)
                        opa = O.OP_NAMES[ia.op] if 0 <= ia.op < len(O.OP_NAMES) else str(ia.op)
                        opb = O.OP_NAMES[ib.op] if 0 <= ib.op < len(O.OP_NAMES) else str(ib.op)
                        if fi == 0:
                            左, 右 = f"{opa}({va})", f"{opb}({vb})"
                        else:
                            左 = f"{va}（指令 {opa} #{ii}）"
                            右 = f"{vb}（指令 {opb} #{ii}）"
                        段.append(f"{头标} 第 {ii} 条指令的 `{名}` 不同：左 {左} / 右 {右}")
                        break
                break
        if 段:
            break
    if not 段:
        段.append("JBC 解码字段相同，但原始字节不同（编码/字节序/保留位差异）")
    return "；".join(段)


def _跑种子编译(exe: Path, 编译器: Path, 源: str, 出: Path, root: Path) -> bytes:
    """用 Rust VM 运行 `编译器`（JBC）编译 `源` → 产出 JBC 字节。"""
    r = _运行([str(exe), "--load-bytecode", str(编译器), "--jbc文件", str(出), 源],
             cwd=root)
    if r.returncode != 0:
        raise 固定点错误(
            f"固定点链失败：运行 {编译器.name} 编译 `{源}` 退出码 {r.returncode}：\n"
            + r.stderr.decode("utf-8", "replace")[-800:])
    if not 出.is_file():
        raise 固定点错误(f"固定点链失败：编译器没有写出「{出}」")
    return 出.read_bytes()


def 校验固定点(root: Path = ROOT, 全语料: bool = False) -> dict[str, Any]:
    """跑完整固定点链；成功返回 {S1, S2, S3, 种子, ...}，失败抛 固定点错误。"""
    exe = _宿主路径()
    if not exe.is_file():
        raise 固定点错误(
            f"找不到 Rust 宿主「{exe}」：先构建（cd rust && cargo build --release）。")
    manifest, s1 = 读种子清单(root)
    seed_path = root / 种子目录 / 种子文件名
    # S1 的可复现性：当前 Rust 前端重编 selfhost/编译.jsh 应等于种子
    r = _运行([str(exe), "--dump-bytecode", "--二进制", "selfhost/编译.jsh"], cwd=root)
    if r.returncode != 0:
        raise 固定点错误(
            "固定点校验失败：Rust 前端编译 `selfhost/编译.jsh` 失败：\n"
            + r.stderr.decode("utf-8", "replace")[-800:])
    重编 = r.stdout
    if 重编 != s1:
        raise 固定点错误(
            "固定点校验失败：Rust 前端重编 `selfhost/编译.jsh` 与固定种子不一致\n  定位："
            + 定位差异(s1, 重编))
    s1_sha = _sha256_bytes(s1)
    with tempfile.TemporaryDirectory(prefix="jishi_fixedpoint_") as td:
        t = Path(td)
        s2 = _跑种子编译(exe, seed_path, "selfhost/编译.jsh", t / "s2.jbc", root)
        s2_sha = _sha256_bytes(s2)
        if s2 != s1:
            raise 固定点错误(
                f"固定点校验失败：S1 != S2\n  S1 {s1_sha}\n  S2 {s2_sha}\n  定位："
                + 定位差异(s1, s2))
        s2_path = t / "s2.jbc"
        s3 = _跑种子编译(exe, s2_path, "selfhost/编译.jsh", t / "s3.jbc", root)
        s3_sha = _sha256_bytes(s3)
        if s3 != s2:
            raise 固定点错误(
                f"固定点校验失败：S2 != S3\n  S2 {s2_sha}\n  S3 {s3_sha}\n  定位："
                + 定位差异(s2, s3))
        if 全语料:
            _校验全语料(exe, seed_path, s2_path, root)
    return {
        "S1": s1_sha, "S2": s2_sha, "S3": s3_sha,
        "种子": seed_path, "字节": len(s1), "清单": manifest,
    }


def _语料列表(root: Path) -> list[str]:
    sys.path.insert(0, str(root / "tools"))
    import conformance as C                                      # noqa: PLC0415
    return [rel for _cat, rel in C.collect_corpus()]


def _校验全语料(exe: Path, 编译器1: Path, 编译器2: Path, root: Path) -> None:
    """种子编译器（S1/S2）对 219 条 conformance 语料的输出 == 冻结基线。"""
    sys.path.insert(0, str(root / "tools"))
    import conformance as C                                      # noqa: PLC0415
    rels = _语料列表(root)
    for 标, 编译器 in (("S1", 编译器1), ("S2", 编译器2)):
        with tempfile.TemporaryDirectory(prefix=f"jishi_fp_corpus_{标}_") as td:
            r = _运行([str(exe), "--load-bytecode", str(编译器), "--出", td, *rels],
                      cwd=root, timeout=900)
            if r.returncode != 0:
                raise 固定点错误(
                    f"全语料校验失败（{标}）退出码 {r.returncode}：\n"
                    + r.stderr.decode("utf-8", "replace")[-800:])
            for rel in rels:
                cid = C.corpus_id(rel)
                got = json.loads((Path(td) / f"{cid}.json").read_text(encoding="utf-8"))
                base = json.loads(
                    (C.BASELINE_DIR / f"{cid}.json").read_text(encoding="utf-8"))
                for st in ("bytecode", "diagnostics"):
                    d = C.first_diff(base.get(st), got.get(st), st)
                    if d:
                        路径, 期望, 实得 = d
                        raise 固定点错误(
                            f"全语料校验失败（{标}）：{rel} 在 `{路径}` 与基线不一致\n"
                            f"  基线：{repr(期望)[:300]}\n  自举：{repr(实得)[:300]}")


def 冻结种子(root: Path = ROOT) -> dict[str, Any]:
    """用当前 Rust 前端重新冻结固定种子（仅取种时手动执行）。"""
    exe = _宿主路径()
    if not exe.is_file():
        raise 固定点错误(f"找不到 Rust 宿主「{exe}」：先构建（cd rust && cargo build --release）。")
    r = _运行([str(exe), "--dump-bytecode", "--二进制", "selfhost/编译.jsh"], cwd=root)
    if r.returncode != 0:
        raise 固定点错误(
            "取种失败：Rust 前端编译 `selfhost/编译.jsh` 出错：\n"
            + r.stderr.decode("utf-8", "replace")[-800:])
    seed = r.stdout
    if not seed.startswith(b"JBC1"):
        raise 固定点错误("取种失败：Rust 前端输出的不是 JBC v1（魔数不是 JBC1）")
    目录 = root / 种子目录
    目录.mkdir(parents=True, exist_ok=True)
    (目录 / 种子文件名).write_bytes(seed)
    源表 = _自举源表(root)
    前端表 = _前端文件表(root)
    if not 前端表:
        raise 固定点错误("取种失败：找不到 Rust 前端源码（frontend/src/*.rs）")
    ver = _运行([str(exe), "--version"], cwd=root)
    版本 = ver.stdout.decode("utf-8", "replace").strip() if ver.returncode == 0 else ""
    manifest = {
        "格式": "jishi-selfhost-seed",
        "版本": 1,
        "说明": "M330 收工时由 Rust 前端 + 宿主编译 selfhost/编译.jsh 得到的 JBC（S1）。"
                "固定后不随之后的提交漂移；源码或 Rust 前端变化时须按最终口径重验并重冻。",
        "冻结于": "2026-12-23",
        "种子": {
            "文件": 种子文件名,
            "sha256": _sha256_bytes(seed),
            "字节": len(seed),
        },
        "自举源": 源表,
        "Rust前端": {
            "目录": 前端文件,
            "聚合sha256": _前端聚合(前端表),
            "文件": 前端表,
        },
        "生成宿主": {
            "名": "jishi-rs",
            "平台": f"{sys.platform}-{platform.machine()}",
            "版本": 版本,
            "sha256": _sha256文件(exe),
            "说明": "仅记录生成时本机宿主摘要（跨平台重建不逐字节相同，不作为 CI 闸门）。",
        },
    }
    (目录 / 清单文件名).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8", newline="\n")
    return 校验固定点(root)


# ---------------------------------------------------------------------------
# M363：自举前端本机 AOT 缓存（`--原生`）
# ---------------------------------------------------------------------------

#: 三个旗舰脚本 → 默认本机缓存位置（与源/种子同目录；`.gitignore` 忽略，不随仓库分发）
原生目标们 = [
    ("selfhost/编译.jsh", "selfhost/固定种子/编译.jaot"),
    ("selfhost/词法.jsh", "selfhost/词法.jaot"),
    ("selfhost/语法.jsh", "selfhost/语法.jaot"),
]


def 生成原生(root: Path = ROOT, 输出目录: Path | None = None,
           档案: Path | None = None) -> list[dict[str, Any]]:
    """生成自举前端本机 AOT 缓存（M363）：编译/词法/语法三个 `.jaot`。

    * 只做**执行加速**：`编译.jaot` 绑定固定种子（模块键 `编译.jsh` + 规范 JBC 摘要/长度
      + 引擎版本 + 平台），生成前后都核对当前 Rust 前端重编 `selfhost/编译.jsh` 仍等于种子；
    * `--档案 <file.jip>` 只给 `编译.jaot`（M360 PGO；缺失/不匹配由 `jishi 编译` 一行警告退基线）；
    * 输出确定性：同源码 + 同档案 + 同引擎/平台 → 逐字节相同；返回每项的路径/字节/sha256/耗时ms。
    """
    exe = _宿主路径()
    if not exe.is_file():
        raise 固定点错误(
            f"找不到 Rust 宿主「{exe}」：先构建（cd rust && cargo build --release）。")
    manifest, _seed = 读种子清单(root)
    种子摘要 = manifest["种子"]["sha256"]
    # 绑定核对：当前 Rust 前端重编 selfhost/编译.jsh 必须仍等于固定种子
    r = _运行([str(exe), "--dump-bytecode", "--二进制", "selfhost/编译.jsh"], cwd=root)
    if r.returncode != 0:
        raise 固定点错误(
            "原生生成失败：Rust 前端编译 `selfhost/编译.jsh` 出错：\n"
            + r.stderr.decode("utf-8", "replace")[-800:])
    if _sha256_bytes(r.stdout) != 种子摘要:
        raise 固定点错误(
            "原生生成失败：当前 Rust 前端重编 `selfhost/编译.jsh` 与固定种子不一致"
            "（先重验/重冻固定点，M363 AOT 缓存必须绑定固定种子）。")
    if 档案 is not None and not 档案.is_file():
        raise 固定点错误(f"原生生成失败：找不到档案「{档案}」")
    结果们: list[dict[str, Any]] = []
    for 源, 默认目标 in 原生目标们:
        目标 = (输出目录 / Path(默认目标).name) if 输出目录 is not None else (root / 默认目标)
        目标.parent.mkdir(parents=True, exist_ok=True)
        参数 = [str(exe), "编译", 源, "--输出", str(目标)]
        if 源 == "selfhost/编译.jsh" and 档案 is not None:
            参数 += ["--档案", str(档案)]
        t0 = time.perf_counter()
        r = _运行(参数, cwd=root, timeout=300)
        耗时ms = (time.perf_counter() - t0) * 1000.0
        if r.returncode != 0:
            raise 固定点错误(
                f"原生生成失败（{源}）退出码 {r.returncode}：\n"
                + r.stderr.decode("utf-8", "replace")[-800:])
        if not 目标.is_file():
            raise 固定点错误(f"原生生成失败：没有写出「{目标}」")
        字节 = 目标.read_bytes()
        if not 字节.startswith(b"JSA1"):
            raise 固定点错误(f"原生生成失败：「{目标}」不是 .jaot（魔数不是 JSA1）")
        结果们.append({
            "源": 源, "产物": str(目标), "相对": (目标.relative_to(root).as_posix()
                                                if 目标.is_relative_to(root) else str(目标)),
            "字节": len(字节), "sha256": _sha256_bytes(字节), "耗时ms": round(耗时ms, 1),
            "绑定种子": 种子摘要 if 源 == "selfhost/编译.jsh" else None,
            "档案": str(档案) if (源 == "selfhost/编译.jsh" and 档案 is not None) else None,
        })
    return 结果们


def _用法() -> str:
    return (
        "用法：python tools/自举固定点.py [选项]\n"
        "      python tools/自举固定点.py                  # 校验固定点链（S1==S2==S3）\n"
        "      python tools/自举固定点.py --全语料          # 追加：种子编译器跑 219 语料 vs 基线\n"
        "      python tools/自举固定点.py --冻结            # 重新冻结固定种子（仅取种时手动跑）\n"
        "      python tools/自举固定点.py --原生            # M363：生成自举前端本机 AOT 缓存（编译/词法/语法 .jaot）\n"
        "      python tools/自举固定点.py --原生 --档案 档.jip   # PGO 版编译缓存（词法/语法仍基线）\n"
        "      python tools/自举固定点.py --原生 --输出目录 目录 # 写到指定目录（测试隔离用）\n"
        "      python tools/自举固定点.py --差异 A B       # 定位两份 JBC 的第一处指令级差异\n"
        "      --根 <目录>  指定仓库根（默认本仓库；测试用）\n"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="自举固定点", add_help=False)
    ap.add_argument("--冻结", action="store_true")
    ap.add_argument("--全语料", action="store_true")
    ap.add_argument("--原生", action="store_true",
                    help="M363：生成自举前端本机 AOT 缓存（编译/词法/语法 .jaot）")
    ap.add_argument("--档案", default="", help="配 --原生：编译缓存的 .jip PGO 档案")
    ap.add_argument("--输出目录", default="", help="配 --原生：写到指定目录（默认源/种子同目录）")
    ap.add_argument("--差异", nargs=2, metavar=("A", "B"))
    ap.add_argument("--根", default=str(ROOT))
    ap.add_argument("--帮助", "-h", action="store_true")
    args = ap.parse_args(argv)
    if args.帮助:
        print(_用法())
        return 0
    root = Path(args.根).resolve()
    try:
        if args.差异:
            a = Path(args.差异[0]).read_bytes()
            b = Path(args.差异[1]).read_bytes()
            d = 定位差异(a, b)
            print(d)
            return 0 if a == b else 1
        if args.原生 and args.冻结:
            raise 固定点错误("--原生 与 --冻结 不能同时使用（原生只生成 AOT 缓存，不改固定种子）")
        if args.原生:
            档案 = Path(args.档案).resolve() if args.档案 else None
            目录 = Path(args.输出目录).resolve() if args.输出目录 else None
            rs = 生成原生(root, 输出目录=目录, 档案=档案)
            print("✅ 自举前端本机 AOT 缓存已生成（M363）")
            for 项 in rs:
                print(f"   {项['相对']}：{项['字节']} 字节 · {项['耗时ms']:.1f} ms · sha256 {项['sha256']}")
            print(f"   固定种子绑定：{rs[0]['绑定种子']}（编译.jaot 与种子同源）")
            if 档案 is not None:
                print(f"   档案（PGO，仅编译.jaot）：{档案}")
            return 0
        if args.冻结:
            r = 冻结种子(root)
            print(f"✅ 固定种子已冻结 → {(root / 种子目录 / 种子文件名).as_posix()}"
                  f"（{r['字节']} 字节）")
            print(f"   固定点 S1 == S2 == S3  sha256 = {r['S1']}")
            return 0
        r = 校验固定点(root, 全语料=args.全语料)
        print("✅ 固定点校验通过：S1 == S2 == S3")
        print(f"   S1 = {r['S1']}")
        print(f"   S2 = {r['S2']}")
        print(f"   S3 = {r['S3']}")
        print(f"   固定种子：{种子目录.as_posix()}/{种子文件名}（{r['字节']} 字节）")
        if args.全语料:
            print("   全语料：种子 S1/S2 对 219 条 conformance 语料输出与基线逐字段一致")
        return 0
    except 固定点错误 as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
