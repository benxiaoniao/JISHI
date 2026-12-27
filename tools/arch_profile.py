# -*- coding: utf-8 -*-
"""架构开工剖面探针入口（M349）：**用 `vmprofile` 特性构建的宿主跑自举前端整编**，
把 VM 指令直方图 / 函数级采样热点 / 内联缓存命中 / 分配计数落成 JSON。

## 为什么单独构建一份

默认 release 宿主**不带** `vmprofile` 特性 —— 指令循环每步多一次判断会拖慢真实
性能（参考 `budget_tick` 的 +6%）。剖面用另编的一份：

```bash
cd rust
cargo build --release --locked --features vmprofile --target-dir target/profile
# 产物：rust/target/profile/release/jishi-rs(.exe)
python tools/arch_profile.py 自举 --输出 build/arch_profile_selfhost.json
```

`rust/target/profile/` 在 `rust/target/` 之下，已被 `.gitignore` 挡住，不进仓库。

## 做什么

默认目标 `自举`：
1. 用 `tools/bench_frontend.py` 的 `build_source()` 拼出与三把尺子**同一份**语料
   （默认 20,700 → 实际约 20,789 行 / 813 KB）；
2. 在临时目录里用剖面宿主跑 `selfhost/编译.jsh bench.jsh`（整条 CLI，含读文件、
   词法、语法、语义、字节码、JSON 输出），`JISHI_PKG_ROOTS` 默认指向
   `<仓库>/examples/packages`（临时根可复现）；
3. 读剖面 JSON，打印热点摘要；`--输出` 写原始 JSON。

只写文件：剖面本身不改程序 stdout / 退出码；本脚本正常退出码 0（剖面缺失/宿主
未建时给中文提示 + 非零，或 `--要建` 时自动编）。
"""
from __future__ import annotations

import argparse
import json
import os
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

PROFILE_EXE = ROOT / "rust" / "target" / "profile" / "release" / (
    "jishi-rs.exe" if os.name == "nt" else "jishi-rs")


def 有剖面宿主() -> bool:
    return PROFILE_EXE.is_file()


def 建剖面宿主(超时: int = 1800) -> bool:
    """编 `vmprofile` 档宿主（首次编译较久；之后增量）。"""
    cargo = os.environ.get("CARGO") or "cargo"
    env = dict(os.environ)
    if os.name == "nt":
        p = Path.home() / ".cargo" / "bin" / "cargo.exe"
    else:
        p = Path.home() / ".cargo" / "bin" / "cargo"
    if p.is_file():
        env["PATH"] = str(p.parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run(
        [cargo, "build", "--release", "--locked", "--features", "vmprofile",
         "--target-dir", "target/profile"],
        cwd=str(ROOT / "rust"), env=env, timeout=超时)
    return r.returncode == 0


def 摘要(剖面: dict, 前: int = 15) -> str:
    """把剖面 JSON 变成几行可读摘要（纯函数，判据可直接测）。"""
    指令 = 剖面.get("指令", {})
    热点 = 剖面.get("热点", [])
    缓存 = 剖面.get("内联缓存", {})
    调用 = 剖面.get("调用", {})
    分配 = 剖面.get("分配", {})
    全堆 = 分配.get("全堆", {})
    类别 = 分配.get("类别", {})
    行 = [f"指令总数 {剖面.get('指令总数', 0)} · 最大帧深 {调用.get('最大帧深', 0)}"
          f" · 调用 {调用.get('总次数', 0)}"]
    if 缓存:
        行.append(f"内联缓存：命中 {缓存.get('命中', 0)} / 未命中 {缓存.get('未命中', 0)}"
                  f"（{缓存.get('命中率', 0) * 100:.1f}%）")
    if 指令:
        前几 = sorted(指令.items(), key=lambda kv: -kv[1])[:8]
        行.append("指令 Top8：" + " · ".join(f"{k} {v}" for k, v in 前几))
    if 热点:
        行.append(f"函数热点 Top{min(前, len(热点))}（按墙钟采样）：")
        for h in 热点[:前]:
            行.append(f"  {h.get('采样占比', 0) * 100:5.1f}%  指令 {h.get('指令数', 0):>10}  "
                     f"调用 {h.get('调用次数', 0):>7}  {h.get('函数', '?')}")
    if 全堆:
        行.append(f"全堆分配：{全堆.get('分配次数', 0)} 次 / {全堆.get('分配字节', 0)} 字节"
                  f" · 重分配 {全堆.get('重分配次数', 0)} · 释放 {全堆.get('释放次数', 0)}")
    if 类别:
        有数 = [f"{k} {v.get('次数', 0)}" for k, v in 类别.items() if v.get("次数", 0)]
        行.append("类别分配：" + " · ".join(有数))
    return "\n".join(行)


def 跑自举剖面(输出: Path, 行数: int = 20700, 间隔: int = 512,
              超时: int = 600) -> dict:
    """跑一次「自举前端整编」剖面，写原始 JSON 并返回解析后的 dict。"""
    if not 有剖面宿主():
        raise FileNotFoundError(
            f"没有剖面宿主：{PROFILE_EXE.relative_to(ROOT)}；"
            "先 `cd rust && cargo build --release --locked --features vmprofile "
            "--target-dir target/profile`（或本脚本加 `--要建`）")
    from tools.bench_frontend import build_source

    src, lines = build_source(行数)
    out = Path(输出)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    env = dict(os.environ)
    env["JISHI_PROFILE_OUT"] = str(out)
    env["JISHI_PROFILE_INTERVAL"] = str(max(1, 间隔))
    if not env.get("JISHI_PKG_ROOTS"):
        env["JISHI_PKG_ROOTS"] = str(ROOT / "examples" / "packages")

    d = Path(tempfile.mkdtemp(prefix="jishi_arch_profile_"))
    try:
        p = d / "bench.jsh"
        p.write_text(src, encoding="utf-8", newline="\n")
        t0 = time.perf_counter()
        r = subprocess.run(
            [str(PROFILE_EXE), str(ROOT / "selfhost" / "编译.jsh"), "bench.jsh"],
            cwd=str(d), env=env, capture_output=True, timeout=超时)
        用时 = (time.perf_counter() - t0) * 1000.0
        if r.returncode != 0:
            raise RuntimeError(
                f"自举前端整编失败（退出码 {r.returncode}）："
                f"{(r.stderr or b'').decode('utf-8', 'replace')[:400]}")
        try:
            body = json.loads(r.stdout.decode("utf-8"))
        except Exception as e:                             # noqa: BLE001
            raise RuntimeError(f"自举编译输出不是 JSON：{e}") from e
        if not body.get("bytecode"):
            raise RuntimeError("自举编译输出里 bytecode 为空")
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)

    if not out.is_file():
        raise RuntimeError(f"剖面没写出文件：{out}")
    data = json.loads(out.read_text(encoding="utf-8"))
    data["_运行"] = {"语料行数": lines, "语料字节": len(src.encode("utf-8")),
                     "墙钟ms": round(用时, 1), "采样间隔": max(1, 间隔)}
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arch_profile",
                                 description="M349 VM 剖面探针（自举前端整编）")
    ap.add_argument("目标", nargs="?", default="自举", choices=["自举"],
                    help="工作负载（默认 自举前端整编）")
    ap.add_argument("--输出", default="build/arch_profile_selfhost.json")
    ap.add_argument("--行数", type=int, default=20700)
    ap.add_argument("--间隔", type=int, default=512,
                    help="每多少条指令采样一次（默认 512）")
    ap.add_argument("--要建", action="store_true",
                    help="没有剖面宿主时先自动编一份（首次较久）")
    ap.add_argument("--前", type=int, default=15, help="热点打印前几名")
    a = ap.parse_args(argv)

    if not 有剖面宿主() and a.要建:
        print("正在编剖面宿主（--features vmprofile，首次约 2–5 分钟）……", flush=True)
        if not 建剖面宿主():
            print("❌ 剖面宿主编译失败", file=sys.stderr)
            return 1
    if not 有剖面宿主():
        print("❌ 还没有剖面宿主。先：\n"
              "   cd rust && cargo build --release --locked --features vmprofile "
              "--target-dir target/profile\n"
              "   或加 `--要建` 让本脚本代编。", file=sys.stderr)
        return 1
    try:
        data = 跑自举剖面(Path(a.输出), a.行数, a.间隔)
    except Exception as e:                                 # noqa: BLE001
        print(f"❌ {e}", file=sys.stderr)
        return 1
    print(f"已写剖面：{a.输出}（语料 {data['_运行']['语料行数']} 行 / "
          f"{data['_运行']['语料字节']} 字节，墙钟 {data['_运行']['墙钟ms']} ms）")
    print(摘要(data, a.前))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
