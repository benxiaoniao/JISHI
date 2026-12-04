# -*- coding: utf-8 -*-
"""编 Godot 的 GDExtension 桥（M252）。

## 它做三件事

1. 用本机的 Godot 导 `gdextension_interface.h`（**版本要对上**）
2. `gcc -shared` 编 `examples/embed/godot/src/jishi_gdext.c` → `jishi_godot.dll`
3. 把 `jishi_embed.dll`（M251 的产物）+ 头文件拷到 `examples/embed/godot/`

## 为什么用「本机 Godot 导头文件」而不是提交一份

GDExtension 的 ABI 会随版本变（4.1 → 4.2 就换过 `classdb_register_extension_class`
→ `..._class6`；4.7 又给 `ClassMethodInfo` 换了字段名）。**提交一份头文件等于
把某个版本冻结进仓库**，别人用 4.5 打开就编不过、而且报错难懂。

⇒ 每次编之前从**你自己的 Godot** 导一份，头文件不进 git（`.gitignore` 掉）。

## 用法

```bash
python tools/build_godot_gdext.py                      # 自动找 Godot
python tools/build_godot_gdext.py --godot F:/Godot/Godot_v4.7.2-stable_win64_console.exe
```

⚠️ **dll 编出来不等于能用** —— Godot 第一次要 `--import` 才会认 `.gdextension`。
脚本末尾会打印怎么验（`--headless --path ... --script`）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
例子 = ROOT / "examples" / "embed" / "godot"
C头 = ROOT / "examples" / "embed" / "c"
构建 = ROOT / "build" / "gdext"


def _找godot(指定: str | None) -> Path | None:
    if 指定:
        p = Path(指定)
        return p if p.is_file() else None
    # 常见位置（⚠️ 不写死某台机器 —— 只按文件名模式找）
    for 候选 in ("F:/Godot", "C:/Godot", os.path.expanduser("~/Godot")):
        d = Path(候选)
        if not d.is_dir():
            continue
        控制台 = sorted(d.glob("Godot_v*_console.exe"))
        if 控制台:
            return 控制台[-1]
        普通 = sorted(d.glob("Godot_v*_win64.exe")) or sorted(d.glob("Godot_v*"))
        if 普通:
            return 普通[-1]
    # PATH 里（`godot` / `godot4`）
    for 名 in ("godot", "godot4", "Godot"):
        p = shutil.which(名)
        if p:
            return Path(p)
    return None


def _跑(cmd: list[str], **kw) -> int:
    print("  $", " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], **kw).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="编 Godot GDExtension 桥（M252）")
    ap.add_argument("--godot", default=None, help="Godot 可执行文件（默认自动找）")
    ap.add_argument("--dll", default=None,
                    help="jishi_embed 动态库（默认找 dist/embed/ 下那个）")
    args = ap.parse_args()

    godot = _找godot(args.godot)
    if not godot:
        print("❌ 找不到 Godot。用 --godot <路径> 指定。", file=sys.stderr)
        return 2
    print(f"Godot：{godot}")

    # 嵌入层 dll（M251 的产物）—— 没有就先编
    库 = Path(args.dll) if args.dll else next(
        (p for p in (ROOT / "dist" / "embed" / "jishi_embed.dll",
                     ROOT / "dist" / "embed" / "libjishi_embed.so",
                     ROOT / "dist" / "embed" / "libjishi_embed.dylib") if p.is_file()),
        None)
    if not 库 or not 库.is_file():
        print("先编嵌入层：python tools/build_embed.py", file=sys.stderr)
        return 2

    cc = next((c for c in ("gcc", "cc", "clang") if shutil.which(c)), None)
    if not cc:
        print("❌ 没有 C 编译器（gcc / cc / clang）", file=sys.stderr)
        return 2

    构建.mkdir(parents=True, exist_ok=True)

    # ① 导头文件（**每次现导** —— 见文件头「为什么不提交一份」）
    print("[1/3] 从 Godot 导 gdextension_interface.h")
    if _跑([godot, "--headless", "--dump-gdextension-interface"], cwd=构建) != 0:
        print("❌ 导头文件失败", file=sys.stderr)
        return 1
    头 = 构建 / "gdextension_interface.h"
    if not 头.is_file():
        print(f"❌ {头} 没生成", file=sys.stderr)
        return 1

    # ② 编
    print("[2/3] 编 GDExtension 桥")
    名 = "jishi_godot.dll" if os.name == "nt" else (
        "libjishi_godot.dylib" if sys.platform == "darwin" else "libjishi_godot.so")
    shutil.copy2(库, 构建 / 库.name)
    shutil.copy2(C头 / "jishi_embed.h", 构建 / "jishi_embed.h")
    链接 = 库.stem.replace("lib", "").replace("jishi_embed", "jishi_embed")
    cmd = [cc, "-shared", "-O2", "-I", str(构建),
           str(例子 / "src" / "jishi_gdext.c"),
           "-L", str(构建), f"-l{链接}", "-o", str(构建 / 名)]
    if os.name == "nt":
        cmd.insert(2, "-DGDE_EXPORT=__declspec(dllexport)")
    if _跑(cmd) != 0:
        print("❌ 编 C 桥失败（看上面的 error）", file=sys.stderr)
        return 1

    # ③ 拷到示例目录（Godot 打开那个目录就能加载）
    print("[3/3] 拷到 examples/embed/godot/")
    for f in (名, 库.name):
        shutil.copy2(构建 / f, 例子 / f)
        print(f"  ✓ {例子 / f}")
    # 头文件也拷一份 —— 别人想重新编时不用再找 Godot 导
    shutil.copy2(头, 例子 / "src" / "gdextension_interface.h")
    print(f"  ✓ {例子 / 'src' / 'gdextension_interface.h'}（本机 Godot 版本导出的）")

    print("\n下一步（**必须**，否则 Godot 不认 .gdextension）：")
    print(f'  "{godot}" --headless --path "{例子}" --import')
    print(f'  "{godot}" --headless --path "{例子}" --script res://main.gd')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
