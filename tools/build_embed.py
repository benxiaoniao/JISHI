# -*- coding: utf-8 -*-
"""编嵌入层的动态库（M251）—— 并**自动绕过中文路径**。

## 为什么需要这个脚本（不能直接 `cargo build`）

本机项目路径是 `D:\\code\\基石`（**中文**）。gnu 工具链编 `cdylib` 时，
rustc 会生成 `list.def` / `symbols.o` 这类临时文件，把**完整路径**交给 gcc：

    ld.exe: cannot find ...\\rustcFdSKt3\\list.def: No such file or directory

同一个 crate 在 **ASCII** 的 target-dir 下编得过 ⇒ 不是代码问题，是路径编码问题。
（把 `CARGO_TARGET_DIR` 指到一个纯 ASCII 的目录，同一个 crate 就能编。）

而这个脚本要做的就是把 target-dir 定到**保证 ASCII** 的地方，然后：

1. `cargo build --release`（在 `rust-embed/`）
2. 把 `.dll` / `.so` / `.dylib` 拷到 `dist/embed/`
3. 把 `examples/embed/c/jishi_embed.h` 也拷过去（编译示例只要这两样）

## 输出

```
dist/embed/
  jishi_embed.dll        （Windows）
  libjishi_embed.so      （Linux）
  libjishi_embed.dylib   （macOS）
  jishi_embed.h
  libjishi_embed.a       （静态库，可选）
```

## 用法

```bash
python tools/build_embed.py              # 编 + 拷到 dist/embed/
python tools/build_embed.py --target-dir <某个纯 ASCII 目录>
```

⚠️ **这个产物不进 git**（`dist/` 在 `.gitignore` 里）—— 它是构建产物，
别人装了基石自己要编才有。判据里编它时**先看能不能编**（`skipif` 没工具链）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / "rust-embed"
示例 = ROOT / "examples" / "embed" / "c"
输出 = ROOT / "dist" / "embed"


def _是ascii(p: str) -> bool:
    try:
        p.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _选target(指定: str | None) -> Path:
    """挑一个**保证 ASCII** 的 target-dir。

    🔴 这是整个脚本存在的理由：项目路径是中文，而 gnu 的 cdylib 链接
    处理不了中文路径。优先用调用方给的；否则用系统临时目录下的固定名字。
    """
    if 指定:
        p = Path(指定)
        if not _是ascii(str(p)):
            raise SystemExit(f"--target-dir 必须是 ASCII 路径（现在是 {p}）："
                             "gnu 的 cdylib 链接处理不了中文路径")
        return p
    # 系统临时目录 —— Windows 上是 `C:\Users\...\AppData\Local\Temp`，
    # 用户名是英文就是 ASCII；万一是中文，再退到系统盘根下的临时目录。
    候选 = [Path(tempfile.gettempdir()) / "jishi-embed-build",
            Path(os.environ.get("SystemDrive", "C:") + "/tmp/jishi-embed-build")
            if os.name == "nt"
            else Path("/tmp/jishi-embed-build")]
    for c in 候选:
        if _是ascii(str(c)):
            return c
    raise SystemExit("找不到 ASCII 的临时目录 —— 请用 --target-dir 指定一个")


def _跑(cmd: list[str], **kw) -> int:
    print("  $", " ".join(cmd))
    return subprocess.run(cmd, cwd=str(CRATE), **kw).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="编嵌入层动态库（M251）")
    ap.add_argument("--target-dir", default=None,
                    help="ASCII 的 target 目录（默认用系统临时目录）")
    ap.add_argument("--不拷", action="store_true", help="只编，不拷到 dist/embed/")
    args = ap.parse_args()

    target = _选target(args.target_dir)
    print(f"目标目录（必须 ASCII）：{target}")
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(target)

    # Windows 上 gnu 工具链的 `dlltool` 常常不在 PATH（它在 mingw 发行版的 bin 下）。
    # 找不到就提示 —— 不猜路径（猜错更难查）。
    if os.name == "nt" and shutil.which("dlltool") is None:
        print("⚠️  PATH 里没有 dlltool —— gnu 工具链编 cdylib 需要它。")
        print("   它在 mingw 发行版的 bin 目录下（MSYS2 / 自带 mingw 的工具链都有）。")
        print("   把它加进 PATH 再跑。")
        return 2

    print("[1/2] 编 rust-embed（cdylib + staticlib + rlib）")
    if _跑(["cargo", "build", "--release"], env=env) != 0:
        print("❌ 编译失败（看上面的 error）", file=sys.stderr)
        return 1

    rel = target / "release"
    候选 = [("jishi_embed.dll", "jishi_embed.dll"),
            ("libjishi_embed.so", "libjishi_embed.so"),
            ("libjishi_embed.dylib", "libjishi_embed.dylib")]
    产物 = [(rel / a, b) for a, b in 候选 if (rel / a).is_file()]
    if not 产物:
        print(f"❌ {rel} 里没有动态库（这个平台编不出来？）", file=sys.stderr)
        return 1

    if args.不拷:
        for 源, _ in 产物:
            print(f"  ✓ {源}")
        return 0

    print("[2/2] 拷到 dist/embed/")
    输出.mkdir(parents=True, exist_ok=True)
    for 源, 名 in 产物:
        shutil.copy2(源, 输出 / 名)
        print(f"  ✓ {输出 / 名}  ({源.stat().st_size:,} 字节)")
    # 静态库（有就带上；嵌入式风格的链接要用）
    for a in ("libjishi_embed.a", "jishi_embed.lib"):
        if (rel / a).is_file():
            shutil.copy2(rel / a, 输出 / a)
            print(f"  ✓ {输出 / a}")
    # 头文件 —— 编译示例只要「动态库 + 这一个头」
    h = 示例 / "jishi_embed.h"
    if h.is_file():
        shutil.copy2(h, 输出 / h.name)
        print(f"  ✓ {输出 / h.name}")
    print("\n下一步：看 examples/embed/c/main.c（那里有个能跑的最小宿主）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
